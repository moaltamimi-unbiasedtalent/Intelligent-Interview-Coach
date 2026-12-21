"""Cross-boundary Practice regressions. Real SQLite transactions, synthetic generation."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Event

import pytest
from sqlalchemy import select

from src import persistence as P
from src.application import practice_attempt_service as practice, usage_quota as quota
from src.application.account_deletion_service import AccountDeletionService, DeletionIncomplete
from src.application.history_deletion import delete_completed_interview
from src.application.sharing_service import SharingService
from src.auth_repository import AuditRepository
from src.interview.session_repository import SessionConflictError, SetupOutcomeUncertainError
from src.repository import InterviewRepository
from src.workspace_repository import WorkspaceRepository
from tests import test_erasure_05e as erasure
from tests import test_interview_api_durable as api
from tests.test_practice_attempt_recovery import BASE, REG, _interrupt, admit, create, payload
from tests.test_usage_quota_p4a import SYNTH, Plans


@pytest.fixture
def store(tmp_path):
    return api._store_over(f"sqlite:///{tmp_path / 'reconcile.db'}")


def snapshot(sf):
    with sf() as db:
        return {model.__tablename__: db.execute(select(model.__table__)).all() for model in (
            P.User, P.PracticeCreateAttempt, P.InterviewSession, P.Interview, P.Report,
            P.AIOperationEvent, P.AIUsageFact, P.UsageQuotaCounter, P.UsageQuotaReservation, P.AiBudgetEntry,
        )}


def inject(db, attempt, fault):
    uid, sid = attempt.user_id, attempt.session_id
    key = f"practice:setup:{uid}::practice-setup:{attempt.attempt_id}"
    row = db.get(P.InterviewSession, sid) if sid else None
    if fault.endswith("event"):
        db.add(P.AIOperationEvent(user_id=uid, op_key=key, workflow="practice", operation="setup",
                                  status="failed", calls_failed=1))
    elif fault == "fact":
        db.add(P.AIUsageFact(user_id=uid, usage_key=f"practice:{sid}:0", workflow="practice", operation="setup",
                             model_calls=1, cost_source="reported", cost_usd_micros=11))
    elif fault in ("reserved", "committed", "released"):
        db.add(P.UsageQuotaReservation(user_id=uid, op_key=key, state=fault, feature="practice_session",
                                       period_start=P.utcnow(), expires_at=P.utcnow() + timedelta(days=1), policy_version="test"))
    elif fault == "content":
        row.state_payload = {**row.state_payload, "usage_records": [{"synthetic": True}]}
    elif fault == "lease":
        row.active_operation, row.operation_leased_at = "create:2", P.utcnow() - timedelta(days=3)
    elif fault == "missing":
        db.delete(row)
    elif fault == "wrong_key":
        row.idempotency_key = "practice-setup:" + "6" * 32
    else:
        assert fault == "safe"


@pytest.fixture
def calls(monkeypatch):
    log = []

    def spy(name, fn):
        def run(*args, **kwargs):
            log.append(name)
            return fn(*args, **kwargs)
        return run

    for name in ("generate_strategy", "generate_next_question"):
        monkeypatch.setattr(api._Domain, name, spy(name, getattr(api._Domain, name)))
    return log


@pytest.mark.parametrize("fault", ["admission_event", "event", "fact", "reserved", "committed",
                                   "content", "lease", "released", "safe"])
def test_exact_replay(store, calls, monkeypatch, fault):
    sf = store.session_factory
    with api._client(store, InterviewRepository(sf)) as c:
        data = payload(c)
        a = admit(c, data)
        if fault != "admission_event":
            _interrupt(store, c, a, monkeypatch)
        with sf() as db:
            row = db.get(P.PracticeCreateAttempt, a["attempt_id"])
            uid = row.user_id
            inject(db, row, fault)
            db.commit()
        before = snapshot(sf)
        if fault == "admission_event":
            practice.reject_before_allocation(sf, uid, "practice-setup:" + a["attempt_id"], data["fingerprint"])
            assert snapshot(sf) == before
        if fault in ("released", "safe"):
            assert create(c, a).status_code == 200
            assert calls == ["generate_strategy", "generate_next_question"]
        else:
            assert admit(c, data)["state"] == "HELD"
            assert create(c, a).status_code == 409
            assert calls == [] and snapshot(sf) == before


def test_revalidate_before_dispatch(store, calls, monkeypatch):
    sf = store.session_factory
    dispatch = store._begin_setup_dispatch

    def late_event(*args):
        with sf() as db:
            inject(db, db.scalar(select(P.PracticeCreateAttempt)), "event")
            db.commit()
        return dispatch(*args)

    monkeypatch.setattr(store, "_begin_setup_dispatch", late_event)
    with api._client(store, InterviewRepository(sf)) as c:
        a = admit(c, payload(c))
        assert create(c, a).status_code == 409 and calls == []
        assert c.get(REG, headers=api.ALICE).json()["blocked"]
        with sf() as db:
            assert db.scalar(select(P.PracticeCreateAttempt.state)) == "ALLOCATED"
            assert db.scalar(select(P.InterviewSession.active_operation)) is None
            assert db.scalar(select(P.AIOperationEvent.calls_failed)) == 1


def remove_history(sf, store, uid, rid):
    audit = AuditRepository(sf)
    sharing = SharingService(workspaces=WorkspaceRepository(sf), audit=audit,
                             owner_verifiers={"interview_report": lambda *args: True},
                             owner_loaders={"interview_report": lambda *args: {}})
    return delete_completed_interview(repo=InterviewRepository(sf), store=store, sharing=sharing,
                                      audit=audit, user_id=uid, report_id=rid)


@pytest.mark.parametrize("action", ["discard", "retention", "history", "account"])
@pytest.mark.parametrize("fault", ["event", "fact", "reserved", "committed", "content", "missing", "wrong_key"])
def test_destructive_routes_cannot_clear_a_hold(store, action, fault):
    sf = store.session_factory
    uid = erasure._user(sf)
    erasure._practice_world(sf, uid, "ALLOCATED")
    with sf() as db:
        row = db.scalar(select(P.PracticeCreateAttempt).where(P.PracticeCreateAttempt.open_owner == uid))
        sid, aid = row.session_id, row.attempt_id
        db.get(P.InterviewSession, sid).last_accessed_at = P.utcnow() - timedelta(days=100)
        inject(db, row, fault)
        if action == "history":
            report = P.Interview(user_id=uid, source_session_id=sid)
            db.add(report)
            db.flush()
            rid = report.id
            db.add(P.Report(interview_id=rid, report={"synthetic": True}))
        db.commit()
    before = snapshot(sf)
    if action == "retention":
        assert store.cleanup_stale_sessions(P.utcnow() - timedelta(days=90)) == 0
    elif action == "discard" and fault == "missing":
        store.discard(sid, uid)  # Absent runtime is an idempotent no-op.
    elif action == "account":
        with pytest.raises(DeletionIncomplete, match="practice_reconciliation"):
            AccountDeletionService(sf).delete_account(uid)
    else:
        with pytest.raises(SetupOutcomeUncertainError):
            if action == "history":
                remove_history(sf, store, uid, rid)
            else:
                store.discard(sid, uid)
    assert practice.fetch(sf, uid, aid)["state"] == "HELD"
    body = erasure.PracticeAdmission(origin="practice", request_id="practice-setup:" + "3" * 32,
                                     fingerprint="b" * 64, revision=practice.discover(sf, uid, None)["revision"])
    with pytest.raises(SessionConflictError):
        practice.admit(sf, uid, body)
    assert snapshot(sf) == before


def balance(sf):
    with sf() as db:
        return (db.scalar(select(P.UsageQuotaReservation.state)),
                db.scalar(select(P.UsageQuotaCounter.used)))


@pytest.mark.parametrize("enabled", [False, True])
def test_one_generation_across_interruption_duplicate_ready_and_completed(store, calls, monkeypatch, enabled):
    sf = store.session_factory
    monkeypatch.setattr(quota, "USAGE_QUOTAS_ENFORCED", enabled)
    monkeypatch.setattr(quota, "DEFAULT_POLICY", SYNTH)
    entered, finish = Event(), Event()
    generate = api._Domain.generate_strategy

    def pause(*args):
        entered.set()
        assert finish.wait(15)
        return generate(*args)

    monkeypatch.setattr(api._Domain, "generate_strategy", pause)
    with api._client(store, InterviewRepository(sf)) as c, ThreadPoolExecutor(1) as pool:
        a = admit(c, payload(c))
        _interrupt(store, c, a, monkeypatch)
        assert not calls and balance(sf) == (("released", 0) if enabled else (None, None))
        original = pool.submit(create, c, a)
        try:
            assert entered.wait(10)
            before = snapshot(sf)
            assert balance(sf) == (("reserved", 1) if enabled else (None, None))
            assert create(c, a).status_code == 409
            assert snapshot(sf) == before
        finally:
            finish.set()
        result = original.result()
        assert result.status_code == 200
        sid = result.json()["session_id"]
        url = BASE + "/" + sid
        for state in ("READY", "COMPLETED"):
            if state == "COMPLETED":
                assert c.post(url + "/complete", headers=api.ALICE).status_code == 200
                assert c.post(url + "/report", headers=api.ALICE).status_code == 200
            with sf() as db:
                row = db.get(P.PracticeCreateAttempt, a["attempt_id"])
                assert (row.state, row.open_owner, row.session_id) == (state, None, sid)
                if state == "COMPLETED":
                    assert db.get(P.Interview, row.report_id).source_session_id == sid
            before = snapshot(sf)
            assert create(c, a).json()["session_id"] == sid
            assert calls == ["generate_strategy", "generate_next_question"]
            assert balance(sf) == (("committed", 1) if enabled else (None, None))
            after = snapshot(sf)
            for table in before.keys() - {"interview_sessions"}:
                assert after[table] == before[table]


def test_stale_and_duplicate_claims_cannot_touch_reacquired_unit(store, monkeypatch):
    sf = store.session_factory
    monkeypatch.setattr(quota, "USAGE_QUOTAS_ENFORCED", True)
    now = P.utcnow()
    svc = quota.UsageQuotaService(sf, Plans(), policy=SYNTH, now=lambda: now)
    uid = erasure._user(sf)
    key = f"practice:setup:{uid}::synthetic"
    first, duplicate, current = [quota.SetupClaim(uid, key) for _ in range(3)]
    assert svc.reserve_setup(first)
    assert not svc.reserve_setup(duplicate)
    assert svc.release(key, claim=first)
    assert svc.reserve_setup(current)
    before = snapshot(sf)
    for stale in (first, duplicate):
        assert not svc.renew(key, claim=stale)
        assert not svc.release(key, claim=stale)
        assert not svc.commit(key, claim=stale)
    assert snapshot(sf) == before
    assert svc.renew(key, claim=current)
    assert svc.commit(key, claim=current)
    assert balance(sf) == ("committed", 1)


def test_history_reverse_link_prevents_erasing_evidence(store):
    sf = store.session_factory
    uid = erasure._user(sf)
    erasure._practice_world(sf, uid, "ALLOCATED")
    with sf() as db:
        a = db.scalar(select(P.PracticeCreateAttempt).where(P.PracticeCreateAttempt.open_owner == uid))
        report = P.Interview(user_id=uid, source_session_id=None)
        db.add(report)
        db.flush()
        a.report_id = rid = report.id
        db.add(P.Report(interview_id=rid, report={"synthetic": True}))
        db.commit()
    before = snapshot(sf)
    with pytest.raises(SetupOutcomeUncertainError):
        remove_history(sf, store, uid, rid)
    assert snapshot(sf) == before


def test_retention_skips_unresolved_rows_without_starving_eligible_cleanup(store):
    sf = store.session_factory
    uid = erasure._user(sf)
    erasure._practice_world(sf, uid, "ALLOCATED")
    legacy = store.create(uid)
    with sf() as db:
        a = db.scalar(select(P.PracticeCreateAttempt).where(P.PracticeCreateAttempt.open_owner == uid))
        inject(db, a, "event")
        sid = a.session_id
        for row in db.scalars(select(P.InterviewSession)):
            row.last_accessed_at = P.utcnow() - timedelta(days=100)
        db.commit()
    cutoff = P.utcnow() - timedelta(days=90)
    assert store.count_stale_sessions(cutoff) == 1
    assert store.cleanup_stale_sessions(cutoff) == 1
    assert store.count_stale_sessions(cutoff) == 0
    with sf() as db:
        assert db.get(P.InterviewSession, legacy) is None
        assert db.get(P.InterviewSession, sid).user_id == uid
        assert db.scalar(select(P.AIOperationEvent.calls_failed)) == 1


@pytest.mark.parametrize("state", ["reserved", "committed"])
def test_failed_validation_cannot_reject_or_settle_another_requests_unit(store, monkeypatch, state):
    sf = store.session_factory
    monkeypatch.setattr(quota, "USAGE_QUOTAS_ENFORCED", True)
    monkeypatch.setattr(quota, "DEFAULT_POLICY", SYNTH)
    with api._client(store, InterviewRepository(sf)) as c:
        data = payload(c)
        a = admit(c, data)
        with sf() as db:
            row = db.get(P.PracticeCreateAttempt, a["attempt_id"])
            uid = row.user_id
            inject(db, row, state)
            db.commit()
        before = snapshot(sf)
        practice.reject_before_allocation(sf, uid, "practice-setup:" + a["attempt_id"], data["fingerprint"])
        assert create(c, a).status_code == 409
        assert snapshot(sf) == before


@pytest.mark.parametrize("phase", ["dispatch", "ready"])
def test_monitor_cannot_release_inflight_or_durable_setup(store, calls, monkeypatch, phase):
    from src.interview import session_repository
    from src.ops.monitor import run_monitoring_cycle

    sf = store.session_factory
    clock = P.utcnow()

    def now():
        return clock

    monkeypatch.setattr(quota, "USAGE_QUOTAS_ENFORCED", True)
    monkeypatch.setattr(P, "utcnow", now)
    monkeypatch.setattr(session_repository, "utcnow", now)
    svc = quota.UsageQuotaService(sf, Plans(), policy=SYNTH, now=now)
    monkeypatch.setattr(quota.UsageQuotaService, "from_session_factory", lambda sf: svc)
    observations = []
    target, method = (api._Domain, "generate_strategy") if phase == "dispatch" else (svc, "commit")
    real = getattr(target, method)

    def advance(*args, **kwargs):
        nonlocal clock
        clock += quota.RESERVATION_TTL + timedelta(seconds=1)
        result = run_monitoring_cycle(sf, now=clock, quota_factory=lambda factory: svc)
        observations.append((result.reaped, bool(result.reaper_error), balance(sf)))
        return real(*args, **kwargs)

    monkeypatch.setattr(target, method, advance)
    with api._client(store, InterviewRepository(sf)) as c:
        a = admit(c, payload(c))
        response = create(c, a)
        assert response.status_code == 200
        assert observations == [(0, False, ("reserved" if phase == "dispatch" else "committed", 1))]
        assert balance(sf) == ("committed", 1)
        assert create(c, a).json()["session_id"] == response.json()["session_id"]
        assert calls == ["generate_strategy", "generate_next_question"]
        assert len(observations) == 1
        assert balance(sf) == ("committed", 1)


@pytest.mark.parametrize("failure", [False, True])
def test_heartbeat_commit_without_receipt_does_not_disown_setup(store, monkeypatch, failure):
    from threading import current_thread

    from sqlalchemy import event
    from sqlalchemy.orm import Session

    sf = store.session_factory
    entered, paused, release, finished = Event(), Event(), Event(), Event()
    generate = api._Domain.generate_strategy
    renew = quota.UsageQuotaService.renew

    def strategy(*args):
        entered.set()
        assert paused.wait(7)
        if failure:
            raise RuntimeError("synthetic strategy failure")
        return generate(*args)

    def delay_ack(session):
        if current_thread().name == "lease-heartbeat" and entered.is_set() and not paused.is_set():
            paused.set()
            assert release.wait(12)

    def heartbeat(*args, **kwargs):
        ok = renew(*args, **kwargs)
        if paused.is_set():
            finished.set()
        return ok

    monkeypatch.setattr(quota, "USAGE_QUOTAS_ENFORCED", True)
    monkeypatch.setattr(quota, "DEFAULT_POLICY", SYNTH)
    monkeypatch.setattr(quota, "HEARTBEAT_INTERVAL_SECONDS", 0.1)
    monkeypatch.setattr(quota.UsageQuotaService, "renew", heartbeat)
    monkeypatch.setattr(api._Domain, "generate_strategy", strategy)
    event.listen(Session, "after_commit", delay_ack)
    try:
        with api._client(store, InterviewRepository(sf)) as c:
            a = admit(c, payload(c))
            expected = ("released", 0) if failure else ("committed", 1)
            try:
                result = create(c, a)
                assert paused.is_set() and not finished.is_set()
                assert result.status_code == (409 if failure else 200)
                assert balance(sf) == expected
            finally:
                release.set()
            assert finished.wait(5)
            assert balance(sf) == expected
    finally:
        event.remove(Session, "after_commit", delay_ack)


def test_refused_quota_transition_rolls_back_ready(store, calls, monkeypatch):
    sf = store.session_factory
    monkeypatch.setattr(quota, "USAGE_QUOTAS_ENFORCED", True)
    monkeypatch.setattr(quota, "DEFAULT_POLICY", SYNTH)
    settle = quota.SetupClaim.settle_ready

    def wrong_generation(self, db, uid, now):
        from dataclasses import replace
        settle(replace(self, acquired_at=self.acquired_at - timedelta(seconds=1)), db, uid, now)

    monkeypatch.setattr(quota.SetupClaim, "settle_ready", wrong_generation)
    with api._client(store, InterviewRepository(sf)) as c:
        a = admit(c, payload(c))
        assert create(c, a).status_code == 409
        with sf() as db:
            assert db.get(P.PracticeCreateAttempt, a["attempt_id"]).state == "HELD"
        assert balance(sf) == ("released", 0)
        assert create(c, a).status_code == 409
        assert calls == ["generate_strategy", "generate_next_question"]
        assert balance(sf) == ("released", 0)
