"""Run against synthetic SQLite. PG16 requires a separately isolated database."""
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Event

import pytest
from sqlalchemy import select

from src.application import practice_attempt_service as service
from src.api.schemas.interview import PracticeAdmission
from src.interview.session_repository import SessionConflictError
from src.persistence import PracticeCreateAttempt, InterviewSession
from tests import test_interview_api_durable as f
from tests.test_practice_attempt_recovery import REG, payload, admit, create


def race(sf, uid):
    barrier = Barrier(2)
    revision = service.discover(sf, uid, None)["revision"]

    def enter(char):
        req = PracticeAdmission(origin="practice", request_id="practice-setup:" + char*32,
                                revision=revision, fingerprint="f"*64)
        barrier.wait(timeout=10)
        try:
            return service.admit(sf, uid, req)["state"]
        except SessionConflictError:
            return "conflict"

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(enter, "12")) == ["ADMITTED", "conflict"]


def test_two_independent_admissions(tmp_path):
    race(f._store_over("sqlite:///" + str(tmp_path / "race.db")).session_factory, 1)


def test_lookup_during_paused_allocation(tmp_path, monkeypatch):
    store = f._store_over("sqlite:///" + str(tmp_path / "paused.db"))
    entered, finish = Event(), Event()
    original = store.allocate_creation

    def pause(*args, **kwargs):
        entered.set()
        assert finish.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(store, "allocate_creation", pause)
    with f._client(store, f._FakeRepo()) as c, ThreadPoolExecutor(1) as pool:
        a = admit(c, payload(c))
        future = pool.submit(create, c, a)
        try:
            assert entered.wait(10)
            assert c.get(REG, headers=f.ALICE).json()["attempts"] == [a]
            assert c.post(REG, headers=f.ALICE, json=payload(c, "2")).status_code == 409
        finally:
            finish.set()
        assert future.result().status_code == 200


def test_allocation_rollback_and_crash_before_dispatch(tmp_path, monkeypatch):
    store = f._store_over("sqlite:///" + str(tmp_path / "rollback.db"))
    with f._client(store, f._FakeRepo()) as c:
        req = payload(c)
        a = admit(c, req)

        def fail(*args):
            raise RuntimeError("simulated failure")

        with monkeypatch.context() as m:
            m.setattr(store, "_new_id", fail)
            assert create(c, a).status_code == 500
        with store.session_factory() as db:
            assert db.scalar(select(PracticeCreateAttempt)).state == "ADMITTED"
            assert db.scalar(select(InterviewSession)) is None
        with monkeypatch.context() as m:
            m.setattr(store, "_begin_setup_dispatch", fail)
            assert create(c, a).status_code == 500
        with store.session_factory() as db:
            assert db.scalar(select(PracticeCreateAttempt)).state == "ALLOCATED"
            assert db.scalar(select(InterviewSession)).active_operation is None
        assert create(c, a).status_code == 200


@pytest.mark.parametrize("at", ["before_claim", "after_claim", "after_intent"])
def test_retirement_serializes_with_acquisition_and_intent(tmp_path, monkeypatch, at):
    store = f._store_over("sqlite:///" + str(tmp_path / "fence.db"))
    entered, finish = Event(), Event()
    method = "_claim_lease" if at == "before_claim" else "_begin_setup_dispatch"
    original = getattr(store, method)
    strategy = f._Domain.generate_strategy
    calls = []

    def count(self, *args):
        calls.append("setup")
        return strategy(self, *args)

    def pause(*args, **kwargs):
        if at == "after_intent":
            intent = original(*args, **kwargs)
        entered.set()
        assert finish.wait(10)
        return intent if at == "after_intent" else original(*args, **kwargs)

    monkeypatch.setattr(f._Domain, "generate_strategy", count)
    monkeypatch.setattr(store, method, pause)
    with f._client(store, f._FakeRepo()) as c, ThreadPoolExecutor(1) as pool:
        a = admit(c, payload(c))
        future = pool.submit(create, c, a)
        try:
            assert entered.wait(10)
            current, = c.get(REG, headers=f.ALICE).json()["attempts"]
            won = at == "before_claim"
            assert ("RETIRE" in current["allowed_actions"]) is won
            result = c.post(REG + "/" + a["attempt_id"] + "/retire", headers=f.ALICE,
                            json={"version": current["version"]})
            assert result.status_code == (200 if won else 409)
            assert not calls
        finally:
            finish.set()
        result = future.result()
        if won:
            assert result.status_code == 422 and calls == []
            assert result.json()["error"]["message"] == "Unknown interview session."
        else:
            assert result.status_code == 200 and calls == ["setup"]
        with store.session_factory() as db:
            assert db.get(PracticeCreateAttempt, a["attempt_id"]).state == ("RETIRED" if won else "READY")
            assert (db.scalar(select(InterviewSession)) is None) is won
