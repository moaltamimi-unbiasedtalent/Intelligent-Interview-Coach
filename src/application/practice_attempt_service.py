"""Owner-only Practice admission and side-effect-free status projections."""
from __future__ import annotations

import re
import secrets

from sqlalchemy import select

from src.interview import creation_attempt_repository as journal
from src.interview.session_repository import SessionConflictError, SessionNotFoundError
from src.persistence import Interview, InterviewSession, Opportunity, PracticeCreateAttempt

ACTIONS = {
    "ADMITTED": ["CONTINUE", "RETIRE"],
    "ALLOCATED": ["CONTINUE", "RETIRE"],
    "DISPATCHING": ["CHECK"],
    "HELD": ["SUPPORT"],
    "READY": ["RESUME", "START_ANOTHER"],
    "COMPLETED": ["HISTORY", "START_ANOTHER"],
    "REJECTED": ["RETRY"],
    "RETIRED": [],
}


def project(db, a):
    state = a.state
    session = report = None
    if state not in ACTIONS or a.open_owner != (a.user_id if state in journal.OPEN else None):
        state = "HELD"
    elif state in ("ADMITTED", "ALLOCATED"):
        runtime = db.get(InterviewSession, a.session_id) if a.session_id else None
        if not journal.safe_pending(db, a, runtime, recover_expired=True):
            state = "HELD"
    elif state == "COMPLETED":
        report = db.scalar(select(Interview.id).where(
            Interview.user_id == a.user_id, Interview.id == a.report_id,
            Interview.source_session_id == a.session_id))
        if not report:
            state = "HELD"
    elif state in ("READY", "DISPATCHING"):
        row = db.execute(select(InterviewSession.status, InterviewSession.active_operation,
                                InterviewSession.operation_leased_at).where(
            InterviewSession.user_id == a.user_id, InterviewSession.session_id == a.session_id)).first()
        if row is None:
            state = "HELD"
        elif state == "READY":
            if row.status in ("SETUP", "ERROR", "REPORT_READY") or (row.active_operation or "").endswith((":dispatch", ":hold")):
                state = "HELD"
            else:
                session = a.session_id
        elif state == "DISPATCHING":
            from datetime import timedelta, timezone
            from src.constants import INTERVIEW_OPERATION_LEASE_SECONDS
            from src.persistence import utcnow
            stamp = row.operation_leased_at
            if (not (row.active_operation or "").endswith(":dispatch") or stamp is None
                    or stamp.replace(tzinfo=timezone.utc) <= utcnow() - timedelta(seconds=INTERVIEW_OPERATION_LEASE_SECONDS)):
                state = "HELD"
    return dict(attempt_id=a.attempt_id, version=a.version, state=state,
                allowed_actions=ACTIONS[state], session_id=session, report_id=report)


def discover(sf, uid, opportunity_id):
    with sf() as db:
        attempts = journal.rows(db, uid)
        visible = [project(db, a) for a in attempts if a.state not in ("RETIRED", "REJECTED")
                   and (a.state in journal.OPEN or a.opportunity_id == opportunity_id)]
        held = any(x["state"] == "HELD" for x in visible)
        # Pre-0050 holds have no journal entry and must still block admission.
        if not any(x["state"] == "DISPATCHING" for x in visible):
            held |= journal.uncertain(db, uid)
        return dict(revision=journal.revision(db, uid, attempts), attempts=visible, blocked=held)


def fetch(sf, uid, identity):
    with sf() as db:
        # A browser that lost admission's response knows only its random
        # request key. Accept its one-way lookup handle for tombstones only.
        # Never expose live sessions or use this alias for mutations.
        if re.fullmatch("retired-[0-9a-f]{64}", identity):
            a = db.scalar(select(PracticeCreateAttempt).where(
                PracticeCreateAttempt.user_id == uid, PracticeCreateAttempt.state == "RETIRED",
                PracticeCreateAttempt.origin.in_(("prepare", "practice")),
                PracticeCreateAttempt.nonce_hash == identity[8:],
                PracticeCreateAttempt.session_id.is_(None), PracticeCreateAttempt.report_id.is_(None),
                PracticeCreateAttempt.binding.is_(None), PracticeCreateAttempt.opportunity_id.is_(None)))
        else:
            a = journal.owned(db, uid, identity)
        if a is None:
            raise SessionNotFoundError()
        return project(db, a)


def admit(sf, uid, body):
    with sf() as db:
        journal.lock_owner(db, uid)
        attempts = journal.rows(db, uid)
        nonce = journal.digest("admit:" + body.request_id)
        binding = journal.digest("v1:" + nonce + ":" + body.fingerprint)
        old = next((a for a in attempts if a.nonce_hash == nonce), None)
        if old is not None:
            if old.binding != binding or old.opportunity_id != body.opportunity_id or old.origin != body.origin:
                raise SessionConflictError()
            return project(db, old)
        if body.revision != journal.revision(db, uid, attempts):
            raise SessionConflictError()
        journal.guard(db, uid, attempts)
        if any(project(db, row)["state"] == "HELD" for row in attempts if row.state in {"READY", "COMPLETED"}):
            raise SessionConflictError()
        if body.opportunity_id is not None and not db.scalar(select(Opportunity.id).where(
                Opportunity.id == body.opportunity_id, Opportunity.user_id == uid).with_for_update()):
            raise SessionNotFoundError()
        a = PracticeCreateAttempt(user_id=uid, attempt_id=secrets.token_hex(16),
                                  nonce_hash=nonce, origin=body.origin, binding=binding,
                                  opportunity_id=body.opportunity_id, version=1, state="ADMITTED", open_owner=uid)
        db.add(a)
        result = project(db, a)
        db.commit()
        return result


def retire(sf, uid, identity, version):
    with sf() as db:
        journal.lock_owner(db, uid)
        a = journal.owned(db, uid, identity)
        if a is None:
            raise SessionNotFoundError()
        journal.retire_pending(db, a, version)
        result = project(db, a)
        db.commit()
        return result


def reject_before_allocation(sf, uid, key, fingerprint):
    if not key.startswith(journal.PREFIXES):
        return
    with sf() as db:
        journal.lock_owner(db, uid)
        a = journal.owned(db, uid, key.split(":", 1)[1], lock=True)
        if (a and a.state == "ADMITTED" and not a.session_id
                and a.binding == journal.digest("v1:" + a.nonce_hash + ":" + fingerprint)
                and key == a.origin + "-setup:" + a.attempt_id
                and journal.safe_pending(db, a, None, creating=True)):
            journal.change(a, "REJECTED")
            db.commit()
