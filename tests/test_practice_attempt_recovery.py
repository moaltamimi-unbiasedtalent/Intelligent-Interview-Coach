"""Black-box recovery, real SQLite session transactions and synthetic generation."""
import hashlib
import json
from datetime import timedelta

import pytest
from sqlalchemy import event, select

from src.interview import creation_attempt_repository as journal

from src.interview.session_repository import utcnow
from src.persistence import (
    AiBudgetEntry, AIOperationEvent, AIUsageFact, InterviewSession, PracticeCreateAttempt,
    UsageQuotaCounter, UsageQuotaReservation,
)
from tests import test_interview_api_durable as f
from tests import test_interview_setup_failure as faults

BASE = "/api/v1/interviews"
REG = BASE + "/creation-attempts"


def payload(c, nonce="1", body=f.CONFIG):
    snapshot = c.get(REG, headers=f.ALICE)
    assert snapshot.status_code == 200 and snapshot.headers["cache-control"] == "no-store"
    raw = json.dumps(body, separators=(",", ":")).encode()
    return dict(revision=snapshot.json()["revision"], request_id="practice-setup:" + nonce * 32,
                origin="practice", fingerprint=hashlib.sha256(raw).hexdigest())


def admit(c, data):
    r = c.post(REG, headers=f.ALICE, json=data)
    assert r.status_code == 200
    return r.json()


def create(c, a, body=f.CONFIG):
    return c.post(BASE, headers={**f.ALICE, "Content-Type": "application/json", "Idempotency-Key": "practice-setup:" + a["attempt_id"]},
                  content=json.dumps(body, separators=(",", ":")).encode())


@pytest.fixture
def env(tmp_path):
    sf = f._store_over("sqlite:///" + str(tmp_path / "practice.db"))
    with f._client(sf, f._FakeRepo()) as c:
        yield sf, c


def test_lost_admission_and_creation_read_only_owner_recovery(env, monkeypatch):
    store, c = env
    calls = []
    original = f._Domain.generate_strategy

    def counted(self, *args):
        calls.append(1)
        return original(self, *args)

    monkeypatch.setattr(f._Domain, "generate_strategy", counted)
    request = payload(c)
    a = admit(c, request)
    assert admit(c, request) == a
    assert c.post(REG, headers=f.ALICE, json={**request, "fingerprint": "0"*64}).status_code == 409
    url = REG + "/" + a["attempt_id"]
    assert c.get(url, headers=f.BOB).status_code == 404
    assert c.get(REG, headers=f.BOB).json()["attempts"] == []
    assert create(c, a, {"configuration": {"target_role": "invalid"}}).status_code >= 400
    result = create(c, a)
    assert result.status_code == 200
    sid = result.json()["session_id"]

    def snapshot():
        with store.session_factory() as db:
            row = db.get(InterviewSession, sid)
            return row.last_accessed_at, row.version, row.active_operation, row.state_payload, list(calls)

    before = snapshot()
    assert create(c, a, {"configuration": {"number_of_questions": -1}}).status_code == 422
    assert create(c, a, {**f.CONFIG, "use_candidate_evidence": True}).status_code == 409
    for _ in range(3):
        found = c.get(url, headers=f.ALICE).json()
        assert found["state"] == "READY" and found["session_id"] == sid
        assert set(found) == {"attempt_id", "state", "version", "allowed_actions", "session_id"}
        assert c.get(REG, headers=f.ALICE).json()["attempts"] == [found]
    assert snapshot() == before and calls == [1]
    assert admit(c, request)["session_id"] == sid
    assert create(c, a).json()["session_id"] == sid and calls == [1]
    assert c.post(REG, headers=f.ALICE, json={**request, "request_id": "practice-setup:" + "2"*32}).status_code == 409
    second = admit(c, payload(c, "2"))
    assert create(c, second).json()["session_id"] != sid and calls == [1, 1]


def test_withdrawal_without_reposting_content_or_reviving_retired_admission(env):
    store, c = env
    request = payload(c)
    a = admit(c, request)
    url = REG + "/" + a["attempt_id"] + "/retire"
    assert c.post(url, headers=f.BOB, json={"version": 1}).status_code == 404
    assert c.post(url, headers=f.ALICE, json={"version": 2}).status_code == 409
    assert c.post(url, headers=f.ALICE, json={"version": 1}).json()["state"] == "RETIRED"
    assert c.post(REG, headers=f.ALICE, json=request).status_code == 409
    assert create(c, a).status_code == 409
    assert create(c, {"attempt_id": "0"*32}).status_code == 409
    with store.session_factory() as db:
        assert db.scalar(select(InterviewSession)) is None
        assert db.scalar(select(PracticeCreateAttempt)).binding is None


@pytest.mark.parametrize("stale", [False, True])
def test_deleted_or_expired_session_cannot_be_recreated(env, stale):
    store, c = env
    request = payload(c)
    a = admit(c, request)
    sid = create(c, a).json()["session_id"]
    if stale:
        with store.session_factory() as db:
            db.get(InterviewSession, sid).last_accessed_at = utcnow() - timedelta(days=31)
            db.commit()
        assert store.cleanup_stale_sessions(utcnow() - timedelta(days=30)) == 1
    else:
        assert c.delete(BASE + "/" + sid, headers=f.ALICE).status_code == 200
    assert c.get(REG + "/" + a["attempt_id"], headers=f.ALICE).json()["state"] == "RETIRED"
    assert create(c, a).status_code == 409
    assert c.post(REG, headers=f.ALICE, json=request).status_code == 409


def test_held_operation_blocks_all_entry_points_across_restart(tmp_path):
    url = "sqlite:///" + str(tmp_path / "held.db")
    store = f._store_over(url)
    with faults._client(store, faults._StrategyFailsDomain()) as c:
        a = admit(c, payload(c))
        assert create(c, a).status_code == 409
    store = f._store_over(url)
    with f._client(store, f._FakeRepo()) as c:
        info = c.get(REG, headers=f.ALICE).json()
        assert info["blocked"] and info["attempts"][0]["state"] == "HELD"
        assert create(c, a).status_code == 409
        assert c.post(REG, headers=f.ALICE, json=payload(c, "2")).status_code == 409
        for headers in [f.ALICE, {**f.ALICE, "Idempotency-Key": "different"}]:
            assert c.post(BASE, headers=headers, json=f.CONFIG).status_code == 409
        with store.session_factory() as db:
            assert db.scalars(select(InterviewSession)).one().active_operation.endswith(":hold")


def test_legacy_hold_without_journal_is_still_discovered(env):
    store, c = env
    sid = store.create(1)
    with store.session_factory() as db:
        db.get(InterviewSession, sid).active_operation = "create"
        db.commit()
    assert c.get(REG, headers=f.ALICE).json()["blocked"]
    assert c.post(BASE, headers=f.ALICE, json=f.CONFIG).status_code == 409
    assert c.post(REG, headers=f.ALICE, json=payload(c)).status_code == 409


def test_post_dispatch_crash_cannot_be_retried(env, monkeypatch):
    store, c = env
    request = payload(c)
    a = admit(c, request)

    def interrupted(*args, **kwargs):
        raise RuntimeError("simulated storage fault")

    monkeypatch.setattr(store, "_save", interrupted)
    assert create(c, a).status_code == 409
    assert c.get(REG, headers=f.ALICE).json()["blocked"]
    assert c.post(BASE, headers=f.ALICE, json=f.CONFIG).status_code == 409
    with store.session_factory() as db:
        row = db.scalars(select(InterviewSession)).one()
        assert row.active_operation.endswith(":hold")
        assert db.scalar(select(PracticeCreateAttempt)).state == "HELD"


def test_rejection_and_opportunity_loss_do_not_create(env):
    store, c = env
    bad = {**payload(c), "opportunity_id": 1919}
    assert c.post(REG, headers=f.ALICE, json=bad).status_code == 404
    with store.session_factory() as db:
        assert db.scalar(select(InterviewSession)) is None
        assert db.scalar(select(PracticeCreateAttempt)) is None


def test_reconciliation_does_not_authorize_old_key_or_keyless_replace(env):
    store, c = env
    a = admit(c, payload(c))
    sid = create(c, a).json()["session_id"]
    assert c.delete(BASE + "/" + sid, headers=f.ALICE).status_code == 200
    for key in ["", "legacy", "prepare-setup:" + "f"*32]:
        assert c.post(BASE, headers={**f.ALICE, "Idempotency-Key": key}, json=f.CONFIG).status_code == 409
    with store.session_factory() as db:
        assert db.scalar(select(InterviewSession)) is None


def test_legacy_replay_after_discard_is_not_reallocated(env):
    _, c = env
    headers = {**f.ALICE, "Idempotency-Key": "legacy-operation"}
    sid = c.post(BASE, headers=headers, json=f.CONFIG).json()["session_id"]
    assert c.post(BASE, headers=headers, json=f.CONFIG).json()["session_id"] == sid
    assert c.delete(BASE + "/" + sid, headers=f.ALICE).status_code == 200
    assert c.post(BASE, headers=headers, json=f.CONFIG).status_code == 409


def _interrupt(store, c, a, monkeypatch, body=f.CONFIG, repetitions=1):
    original = journal.transition
    fences = []

    def interrupted(db, uid, sid, state, *args, **kwargs):
        original(db, uid, sid, state, *args, **kwargs)

        def stop(tx):
            tx.flush()
            assert tx.scalar(select(PracticeCreateAttempt)).state == "DISPATCHING"
            runtime = tx.get(InterviewSession, sid)
            assert runtime.active_operation.endswith(":dispatch")
            fences.append(runtime.version)
            raise RuntimeError("interrupt before intent commit")

        event.listen(db, "before_commit", stop, once=True)

    with monkeypatch.context() as m:
        m.setattr(journal, "transition", interrupted)
        for _ in range(repetitions):
            assert create(c, a, body).status_code == 500
    assert fences == list(range(2, 2 + repetitions))


def _cancel(c, a, user=f.ALICE):
    return c.post(REG + "/" + a["attempt_id"] + "/retire", headers=user, json={"version": a["version"]})


def _projected(c, a, eligible):
    current = c.get(REG + "/" + a["attempt_id"], headers=f.ALICE).json()
    listing = c.get(REG, headers=f.ALICE).json()
    assert listing["attempts"] == [current]
    assert ("RETIRE" in current["allowed_actions"]) is eligible
    assert "session_id" not in current
    return current


def check_pre_dispatch_recovery(sf, monkeypatch, action):
    """Leave a real committed lease behind, then reopen the API on the same DB."""
    from src.interview.session_repository import DurableInterviewSessionStore, SessionConflictError
    from src.repository import InterviewRepository

    store = DurableInterviewSessionStore(sf)
    claim = store._claim_lease
    strategy = f._Domain.generate_strategy
    calls = []

    def interrupted(*args, **kwargs):
        assert claim(*args, **kwargs) == "create@2"
        raise RuntimeError("worker lost before dispatch")

    def count(*args, **kwargs):
        calls.append("strategy")
        return strategy(*args, **kwargs)

    monkeypatch.setattr(f._Domain, "generate_strategy", count)
    with f._client(store, InterviewRepository(sf)) as c:
        data = payload(c)
        a = admit(c, data)
        with monkeypatch.context() as m:
            m.setattr(store, "_claim_lease", interrupted)
            assert create(c, a).status_code == 500
        live = _projected(c, a, False)
        assert _cancel(c, live).status_code == 409
        assert create(c, a).status_code == 409 and not calls
    with sf() as db:
        attempt = db.get(PracticeCreateAttempt, a["attempt_id"])
        sid, uid = attempt.session_id, attempt.user_id
        row = db.get(InterviewSession, sid)
        assert attempt.state == "ALLOCATED" and row.active_operation == "create@2"
        row.operation_leased_at = utcnow() - timedelta(days=1)
        db.commit()

    reopened = DurableInterviewSessionStore(sf)
    with f._client(reopened, InterviewRepository(sf)) as c:
        current = _projected(c, a, True)
        assert current["state"] == "ALLOCATED" and "CONTINUE" in current["allowed_actions"]
        assert not c.get(REG, headers=f.ALICE).json()["blocked"]
        assert admit(c, data) == current
        assert _cancel(c, current, f.BOB).status_code == 404
        assert c.post(REG, headers=f.ALICE, json=payload(c, "2")).status_code == 409
        assert create(c, a, {**f.CONFIG, "use_candidate_evidence": True}).status_code == 409
        with sf() as db:
            assert db.get(InterviewSession, sid).active_operation == "create@2"
        assert not calls
        if action == "retire":
            assert _cancel(c, current).json()["state"] == "RETIRED"
            assert create(c, a).status_code == 409 and not calls
            with sf() as db:
                assert db.get(InterviewSession, sid) is None
            assert create(c, admit(c, payload(c, "2"))).json()["session_id"] != sid
        else:
            assert create(c, a).json()["session_id"] == sid
            assert create(c, a).json()["session_id"] == sid
            assert _cancel(c, current).status_code == 409
        with pytest.raises(SessionConflictError):
            store._begin_setup_dispatch(sid, uid, "create@2", 2)
        assert calls == ["strategy"]


@pytest.mark.parametrize("action", ["retry", "retire"])
def test_expired_pre_dispatch_customer_recovery(tmp_path, monkeypatch, action):
    store = f._store_over("sqlite:///" + str(tmp_path / "pre-dispatch.db"))
    check_pre_dispatch_recovery(store.session_factory, monkeypatch, action)


@pytest.mark.parametrize("fault", ["wrong_generation", "dispatch", "hold", "unstamped", "usage", "reservation"])
def test_expiry_never_overrides_inconsistent_or_exposed_setup(env, monkeypatch, fault):
    store, c = env
    a = admit(c, payload(c))
    _interrupt(store, c, a, monkeypatch)
    with store.session_factory() as db:
        row = db.scalar(select(InterviewSession))
        assert row.version == 2
        row.active_operation = {"wrong_generation": "create@1", "dispatch": "create@2:dispatch",
                                "hold": "create@2:hold"}.get(fault, "create@2")
        if fault != "unstamped":
            row.operation_leased_at = utcnow() - timedelta(days=1)
        if fault == "usage":
            db.add(AIUsageFact(user_id=row.user_id, usage_key=f"practice:{row.session_id}:0",
                               workflow="practice", operation="setup", model_calls=1))
        if fault == "reservation":
            db.add(UsageQuotaReservation(user_id=row.user_id, state="reserved", feature="practice_session",
                                         op_key=f"practice:setup:{row.user_id}::{row.idempotency_key}",
                                         period_start=utcnow(), expires_at=utcnow(), policy_version="test"))
        db.commit()
    current = _projected(c, a, False)
    assert current["state"] == "HELD"
    assert _cancel(c, current).status_code == 409
    assert create(c, a).status_code == 409
    assert _projected(c, a, False) == current


@pytest.mark.parametrize("interruptions", [0, 1, 3])
def test_cancel_after_restart_without_resubmitting_withdrawn_input(tmp_path, monkeypatch, interruptions):
    url = "sqlite:///" + str(tmp_path / "restart.db")
    store = f._store_over(url)
    body = {**f.CONFIG, "configuration": {**f.CONFIG["configuration"], "candidate_background": "withdrawn"}}
    with f._client(store, f._FakeRepo()) as c:
        req = payload(c, body=body)
        a = admit(c, req)
        if interruptions:
            _interrupt(store, c, a, monkeypatch, body, interruptions)
        else:
            def stop_before_claim(*args):
                raise RuntimeError("interrupted after allocation")

            with monkeypatch.context() as m:
                m.setattr(store, "_claim_lease", stop_before_claim)
                assert create(c, a, body).status_code == 500
        with store.session_factory() as db:
            assert db.scalar(select(InterviewSession)).version == 1 + interruptions
            engine = db.get_bind()
    engine.dispose()
    store = f._store_over(url)
    with f._client(store, f._FakeRepo()) as c:
        current = _projected(c, a, True)
        assert current["version"] == 2
        marker = REG + "/retired-" + journal.digest("admit:" + req["request_id"])
        assert c.get(marker, headers=f.ALICE).status_code == 404
        assert _cancel(c, a).status_code == 409
        assert _cancel(c, current, f.BOB).status_code == 404
        assert _cancel(c, current).status_code == 200  # discard acknowledgement
        assert _cancel(c, current).status_code == 409
        evidence = c.get(marker, headers=f.ALICE).json()
        assert evidence == c.get(REG + "/" + a["attempt_id"], headers=f.ALICE).json()
        assert evidence["state"] == "RETIRED" and evidence["allowed_actions"] == []
        assert c.get(marker, headers=f.BOB).status_code == 404
        assert c.post(marker + "/retire", headers=f.ALICE, json={"version": 3}).status_code != 200
        assert c.post(REG, headers=f.ALICE, json=req).status_code == 409
        assert create(c, a).status_code == 409
        assert create(c, admit(c, payload(c, "2"))).status_code == 200
        with store.session_factory() as db:
            assert db.get(PracticeCreateAttempt, a["attempt_id"]).state == "RETIRED"
            assert len(list(db.scalars(select(InterviewSession)))) == 1


@pytest.mark.parametrize("fault", [
    "missing", "foreign", "key", "binding", "origin", "report", "version", "lifecycle", "schema",
    "stamp", "lease", "payload", "usage", "fact", "provider", "reserved", "committed",
])
def test_inconsistent_allocation_is_neither_offered_nor_removed(env, monkeypatch, fault):
    store, c = env
    a = admit(c, payload(c))
    _interrupt(store, c, a, monkeypatch)
    with store.session_factory() as db:
        row = db.scalar(select(InterviewSession))
        op = db.get(PracticeCreateAttempt, a["attempt_id"])
        key = f"practice:setup:{row.user_id}::{row.idempotency_key}"
        if fault == "missing":
            db.delete(row)
        elif fault == "foreign":
            row.user_id += 1
        elif fault == "key":
            row.idempotency_key = "practice-setup:" + "6"*32
        elif fault == "binding":
            op.binding = None
        elif fault == "origin":
            op.origin = "prepare"
        elif fault == "report":
            op.report_id = 4
        elif fault == "version":
            op.version += 1
        elif fault == "lifecycle":
            row.status = "ERROR"
        elif fault == "schema":
            row.state_schema_version += 1
        elif fault == "stamp":
            row.operation_leased_at = utcnow() - timedelta(days=1)
        elif fault == "lease":
            row.active_operation = "create:hold"
        elif fault in ("payload", "usage"):
            field = "strategy" if fault == "payload" else "usage_records"
            row.state_payload = {**row.state_payload, field: [{"synthetic": True}]}
        elif fault == "fact":
            db.add(AIUsageFact(user_id=row.user_id, usage_key=f"practice:{row.session_id}:0",
                               workflow="practice", operation="setup", model_calls=1))
        elif fault == "provider":
            db.add(AIOperationEvent(user_id=row.user_id, op_key=key, workflow="practice", operation="setup",
                                    status="failed", calls_failed=1))
        else:
            db.add(UsageQuotaReservation(user_id=row.user_id, op_key=key, state=fault, feature="practice_session",
                                         period_start=utcnow(), expires_at=utcnow(), policy_version="test"))
        db.commit()
    current = _projected(c, a, False)
    assert current["state"] == "HELD" and _cancel(c, current).status_code == 409
    assert _projected(c, a, False) == current


def test_retirement_rollback_and_populated_accounting(env, monkeypatch):
    store, c = env
    a = admit(c, payload(c))
    _interrupt(store, c, a, monkeypatch)
    with store.session_factory() as db:
        row = db.scalar(select(InterviewSession))
        uid = row.user_id
        key = f"practice:setup:{uid}::{row.idempotency_key}"
        db.add(UsageQuotaCounter(user_id=uid, feature="practice_session", period_start=utcnow(),
                                 used=2, policy_version="test"))
        db.add(UsageQuotaReservation(user_id=uid, op_key=key, state="released", feature="practice_session",
                                     period_start=utcnow(), expires_at=utcnow(), policy_version="test"))
        db.add(AiBudgetEntry(created_ts=1, budget_class="test", category="practice", operation="setup",
                             model="synthetic", endpoint="chat", fingerprint="a"*64, state="unknown",
                             reserved_micro_usd=123, committed_micro_usd=123))
        db.add(AIUsageFact(user_id=uid, usage_key="practice:other:0", workflow="practice", operation="setup",
                           model_calls=1, cost_source="reported", cost_usd_micros=17))
        db.commit()

    def accounting():
        with store.session_factory() as db:
            return [db.execute(select(model.__table__)).all() for model in
                    (UsageQuotaCounter, UsageQuotaReservation, AiBudgetEntry, AIUsageFact, AIOperationEvent)]

    before = accounting()
    current = _projected(c, a, True)
    failed = []
    original = journal.change

    def abort(op, state):
        original(op, state)
        if state == "RETIRED":
            failed.append(state)
            raise RuntimeError("after runtime removal")

    with monkeypatch.context() as m:
        m.setattr(journal, "change", abort)
        assert _cancel(c, current).status_code == 500
    assert failed == ["RETIRED"] and _projected(c, a, True) == current
    assert _cancel(c, current).json()["state"] == "RETIRED"
    assert c.get(REG, headers=f.ALICE).json()["attempts"] == []
    assert accounting() == before


@pytest.mark.parametrize("outcome", ["lost_intent_ack", "confirmed", "uncertain"])
def test_dispatch_is_irreversible_even_with_missing_ack(env, monkeypatch, outcome):
    store, c = env
    original = store._begin_setup_dispatch
    a = admit(c, payload(c))

    def fail(*args, **kwargs):
        if outcome == "lost_intent_ack":
            original(*args, **kwargs)
        raise RuntimeError("lost confirmation")

    if outcome == "lost_intent_ack":
        monkeypatch.setattr(store, "_begin_setup_dispatch", fail)
    elif outcome == "uncertain":
        monkeypatch.setattr(store, "_save", fail)
    expected = {"lost_intent_ack": (500, "DISPATCHING"), "confirmed": (200, "READY"), "uncertain": (409, "HELD")}
    status, state = expected[outcome]
    assert create(c, a).status_code == status
    current = c.get(REG + "/" + a["attempt_id"], headers=f.ALICE).json()
    assert current["state"] == state and "RETIRE" not in current["allowed_actions"]
    assert _cancel(c, current).status_code == 409
    assert c.get(REG, headers=f.ALICE).json()["attempts"] == [current]
    with store.session_factory() as db:
        assert db.scalar(select(InterviewSession)) is not None
