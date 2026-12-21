"""Practice creation journal. All lifecycle writes share the session transaction."""
from __future__ import annotations

from datetime import timedelta, timezone
import hashlib
import re
import secrets

from sqlalchemy import delete, select

from src.constants import INTERVIEW_OPERATION_LEASE_SECONDS
from src.interview.session_codec import SESSION_STATE_SCHEMA_VERSION, encode_session_data
from src.interview.session_repository import (
    SessionConflictError, SetupOutcomeUncertainError, begin_write_transaction,
)
from src.persistence import InterviewSession as Runtime
from src.persistence import PracticeCreateAttempt as Attempt
from src.persistence import AIOperationEvent, AIUsageFact, Interview, UsageQuotaReservation, User, utcnow
from src.session_manager import SessionData

OPEN = {"ADMITTED", "ALLOCATED", "DISPATCHING", "HELD"}
FINAL = {"READY", "COMPLETED", "REJECTED", "RETIRED"}
PREFIXES = ("practice-setup:", "prepare-setup:")


def digest(value: str) -> str:
    return hashlib.sha256(value.encode()).hexdigest()


def lock_owner(db, uid):
    begin_write_transaction(db)
    # PostgreSQL serializes even an empty admission set. SQLite uses BEGIN IMMEDIATE.
    db.scalar(select(User.id).where(User.id == uid).with_for_update())


def rows(db, uid):
    return list(db.scalars(select(Attempt).where(Attempt.user_id == uid).order_by(Attempt.attempt_id)))


def revision(db, uid, attempts):
    epoch = db.scalar(select(User.created_at).where(User.id == uid))
    value = ",".join(f"{a.attempt_id}:{a.version}" for a in attempts)
    return digest(f"practice-v1:{uid}:{epoch}:{value}")


def uncertain(db, uid, except_session=None):
    query = select(Runtime.active_operation).where(Runtime.user_id == uid, Runtime.active_operation.is_not(None))
    if except_session:
        query = query.where(Runtime.session_id != except_session)
    return any(x == "create" or x.endswith((":hold", ":dispatch")) for x in db.scalars(query))


def guard(db, uid, attempts, own=None):
    if uncertain(db, uid, own.session_id if own else None):
        raise SetupOutcomeUncertainError("Reconciliation required.")
    for a in attempts:
        if a is own:
            continue
        if a.state not in FINAL or a.open_owner is not None:
            if a.state in ("ADMITTED", "ALLOCATED", "DISPATCHING"):
                raise SessionConflictError("Another creation is pending.")
            raise SetupOutcomeUncertainError("Reconciliation required.")


def change(a, state):
    a.state = state
    a.version += 1
    a.open_owner = a.user_id if state in OPEN else None
    if state in ("REJECTED", "RETIRED"):
        a.binding = a.opportunity_id = a.session_id = a.report_id = None


def _setup_exposure(db, uid, key, *, creating):
    # Same operation key as ai_operation("practice", "setup"). Only touched
    # scopes persist a provider event. Never release quota or settle usage here.
    from src.ai_protection import current_scope
    from src.application import usage_quota

    scope = current_scope() if creating else None
    op_key = f"practice:setup:{uid}::{key[:48]}" if key else None
    if scope is not None:
        if (scope.user_id, scope.workflow, scope.operation) != (uid, "practice", "setup"):
            return True
        if key and scope.op_key != op_key:
            return True
        op_key = scope.op_key
    if not op_key:
        return True
    if db.scalar(select(AIOperationEvent.id).where(AIOperationEvent.op_key == op_key)) is not None:
        return True
    query = select(UsageQuotaReservation).where(UsageQuotaReservation.op_key == op_key)
    if creating and usage_quota.USAGE_QUOTAS_ENFORCED:
        # A previous reservation is never proof of ownership. Only the request
        # that took this unit may pass the fence, and only while it still owns it.
        claim = scope.setup_claim if scope else None
        return (claim is None or claim.row_id is None or claim.user_id != uid
                or db.scalar(query.where(*claim.conditions(UsageQuotaReservation),
                                         UsageQuotaReservation.expires_at > utcnow()).with_for_update()) is None)
    row = db.scalar(query)
    return row is not None and (row.state != "released" or row.user_id != uid or row.feature != "practice_session")


def _valid_setup_lease(runtime, lease, *, recover_expired):
    active, stamp = runtime.active_operation, runtime.operation_leased_at
    if active is None:
        return lease is None and stamp is None
    if stamp is None or runtime.version < 2 or active != f"create@{runtime.version}":
        return False
    if lease is not None:
        # Claim and dispatch also compare expiry in their conditional UPDATE.
        return active == lease
    if stamp.tzinfo is None:  # SQLite stores our UTC timestamps without an offset.
        stamp = stamp.replace(tzinfo=timezone.utc)
    return recover_expired and stamp <= utcnow() - timedelta(seconds=INTERVIEW_OPERATION_LEASE_SECONDS)


def safe_pending(db, a, runtime, *, creating=False, lease=None, recover_expired=False):
    """ADMITTED -> ALLOCATED -> DISPATCHING is one-way. The last transition
    commits with dispatch intent, before any provider work can begin. A
    processing lease can advance the runtime fence without advancing this
    journal. Require both records to agree on the original allocation.
    """
    new_admission = a in db.new
    if (a.open_owner != a.user_id or a.report_id is not None
            or not re.fullmatch("[0-9a-f]{32}", a.attempt_id)
            or not re.fullmatch("[0-9a-f]{64}", a.nonce_hash)
            or uncertain(db, a.user_id)):
        return False
    if a.origin == "legacy":
        if runtime is None or a.binding is not None:
            return False
        if runtime.idempotency_key:
            if a.nonce_hash != digest("legacy:" + runtime.idempotency_key):
                return False
        elif not creating:
            return False
    else:
        if a.origin not in ("practice", "prepare") or not re.fullmatch("[0-9a-f]{64}", a.binding or ""):
            return False
        key = a.origin + "-setup:" + a.attempt_id
        if a.state == "ADMITTED":
            return (a.version == 1 and a.session_id is None and runtime is None
                    and (new_admission or not _setup_exposure(db, a.user_id, key, creating=creating))
                    and db.scalar(select(Runtime.session_id).where(
                        Runtime.user_id == a.user_id, Runtime.idempotency_key == key)) is None)
        if runtime is None or runtime.idempotency_key != key:
            return False
    if (a.state != "ALLOCATED" or a.version != 2 or not re.fullmatch("[0-9a-f]{32}", a.session_id or "")
            or runtime.session_id != a.session_id or runtime.user_id != a.user_id
            or runtime.opportunity_id != a.opportunity_id or runtime.status != "SETUP"
            or (lease is not None and not creating)
            or not _valid_setup_lease(runtime, lease, recover_expired=recover_expired)
            or runtime.version < 1 or runtime.state_schema_version != SESSION_STATE_SCHEMA_VERSION
            or runtime.state_payload != encode_session_data(SessionData())):
        return False
    return (not _setup_exposure(db, a.user_id, runtime.idempotency_key, creating=creating)
            and db.scalar(select(Interview.id).where(Interview.source_session_id == a.session_id)) is None
            and db.scalar(select(AIUsageFact.usage_key).where(
                AIUsageFact.usage_key.startswith("practice:" + a.session_id + ":"))) is None)


def retire_pending(db, a, version):
    # Caller holds the owner lock. Match dispatch's runtime -> journal order.
    uid, sid = a.user_id, a.session_id
    runtime = db.get(Runtime, sid, with_for_update=True) if sid else None
    db.refresh(a, with_for_update=True)
    if (a.user_id != uid or a.version != version or a.session_id != sid
            or not safe_pending(db, a, runtime, recover_expired=True)):
        raise SessionConflictError()
    if runtime is not None:
        removed = db.execute(delete(Runtime).where(
            Runtime.session_id == sid, Runtime.user_id == a.user_id, Runtime.version == runtime.version,
            Runtime.status == "SETUP", Runtime.idempotency_key == runtime.idempotency_key,
            Runtime.active_operation == runtime.active_operation,
            Runtime.operation_leased_at == runtime.operation_leased_at))
        if removed.rowcount != 1:
            raise SessionConflictError()
    change(a, "RETIRED")


def by_session(db, uid, sid):
    return db.scalar(select(Attempt).where(
        Attempt.user_id == uid, Attempt.session_id == sid).with_for_update())


def transition(db, uid, sid, state, report_id=None):
    a = by_session(db, uid, sid)
    if a is None:
        return  # Pre-migration runtime. Its lease and hold guards remain authoritative.
    previous = {"DISPATCHING": "ALLOCATED", "HELD": "DISPATCHING",
                "READY": "DISPATCHING", "COMPLETED": "READY"}
    if state == "COMPLETED" and a.state == state and a.report_id == report_id:
        return
    if a.state != previous[state]:
        raise SessionConflictError("Inconsistent creation state.")
    change(a, state)
    a.report_id = report_id


def require_setup(db, runtime, *, lease=None):
    """Called under the owner and runtime locks, before claim and again before dispatch."""
    a = by_session(db, runtime.user_id, runtime.session_id)
    if not a or not safe_pending(db, a, runtime, creating=True, lease=lease, recover_expired=True):
        raise SetupOutcomeUncertainError("Reconciliation required.")


def require_replay(db, runtime):
    """Check durable evidence before decoding or touching a retry's saved state."""
    if runtime.status == "SETUP":
        return require_setup(db, runtime)
    a = by_session(db, runtime.user_id, runtime.session_id)
    if a is None:
        if not missing_link(db, runtime):
            return  # Pre-registry saved result.
    elif a.state in ("READY", "COMPLETED") and consistent_terminal(db, a, runtime):
        return
    raise SetupOutcomeUncertainError("Reconciliation required.")


def safe_to_remove(db, a, runtime):
    """A missing runtime is legitimate only for a terminal marker or saved History."""
    if a.state in ("ADMITTED", "ALLOCATED"):
        return safe_pending(db, a, runtime)
    return consistent_terminal(db, a, runtime)


def consistent_terminal(db, a, runtime):
    if a.open_owner is not None or a.state not in FINAL:
        return False
    if a.state in ("RETIRED", "REJECTED"):
        return not any((a.binding, a.opportunity_id, a.session_id, a.report_id))
    if not a.session_id or (runtime is not None and (
            runtime.user_id != a.user_id or runtime.session_id != a.session_id
            or (runtime.active_operation or "").endswith((":dispatch", ":hold"))
            or runtime.active_operation == "create")):
        return False
    if a.state == "READY":
        return runtime is not None and runtime.status not in ("SETUP", "ERROR", "REPORT_READY") and a.report_id is None
    return db.scalar(select(Interview.id).where(
        Interview.id == a.report_id, Interview.user_id == a.user_id,
        Interview.source_session_id == a.session_id)) is not None


def require_removable(db, uid, sid, runtime, *, report_id=None, lock=True):
    # History may have lost its source pointer. Check the reverse association too.
    link = Attempt.session_id == sid if sid is not None else False
    if report_id is not None:
        link = (Attempt.report_id == report_id) | link
    query = select(Attempt).where(link).order_by(Attempt.attempt_id)
    linked = list(db.scalars(query.with_for_update() if lock else query))
    for a in linked:
        if (a.user_id != uid or a.session_id != sid or not safe_to_remove(db, a, runtime)
                or (report_id is not None and (a.state != "COMPLETED" or a.report_id != report_id))):
            raise SetupOutcomeUncertainError("Reconciliation required.")
    if not linked and runtime and missing_link(db, runtime):
        raise SetupOutcomeUncertainError("Reconciliation required.")


def missing_link(db, runtime):
    # A displaced journal link must not turn a registered setup into a legacy runtime.
    key = runtime.idempotency_key or ""
    if key.startswith(PREFIXES):
        suffix = key.split(":", 1)[1]
        if len(suffix) == 32 and (runtime.status == "SETUP" or owned(db, runtime.user_id, suffix) is not None):
            return True
    if runtime.status != "SETUP":
        return False
    return ((bool(key) and _setup_exposure(db, runtime.user_id, key, creating=False))
            or db.scalar(select(AIUsageFact.usage_key).where(
                AIUsageFact.usage_key.startswith("practice:" + runtime.session_id + ":"))) is not None)


def can_erase_owner(db, uid, *, has_journal=True):
    # Caller holds the owner lock. Lock runtimes before journal rows, as dispatch does.
    runtimes = {r.session_id: r for r in db.scalars(select(Runtime).where(
        Runtime.user_id == uid).order_by(Runtime.session_id).with_for_update())}
    if uncertain(db, uid):
        return False
    if not has_journal:
        # Only on a confirmed pre-0050 recovery target. Still refuse ambiguous
        # SETUP rows, including missing bindings with usage or quota exposure.
        return not any(missing_link(db, r) for r in runtimes.values() if r.status == "SETUP")
    attempts = db.scalars(select(Attempt).where(
        (Attempt.user_id == uid) | (Attempt.session_id.in_(runtimes.keys()))
    ).order_by(Attempt.attempt_id).with_for_update())
    linked = set()
    for a in attempts:
        if a.user_id != uid or not safe_to_remove(db, a, runtimes.get(a.session_id)):
            return False
        linked.add(a.session_id)
    return not any(missing_link(db, r) for sid, r in runtimes.items() if sid not in linked)


def retire_runtime(db, uid, sid, *, history=False, legacy_key=None):
    a = by_session(db, uid, sid)
    if a is None:
        if legacy_key:
            hashed = digest("legacy:" + legacy_key)
            if not db.scalar(select(Attempt.attempt_id).where(Attempt.user_id == uid, Attempt.nonce_hash == hashed)):
                db.add(Attempt(attempt_id=secrets.token_hex(16), user_id=uid, nonce_hash=hashed,
                               state="RETIRED", origin="legacy"))
        return
    if a.state == "COMPLETED" and not history:
        return  # An exact independent History association survives stale runtime cleanup.
    if a.state not in {"READY", "ALLOCATED", "COMPLETED"}:
        raise SetupOutcomeUncertainError("Reconciliation required.")
    change(a, "RETIRED")


def owned(db, uid, attempt_id, *, lock=False):
    q = select(Attempt).where(Attempt.attempt_id == attempt_id, Attempt.user_id == uid)
    return db.scalar(q.with_for_update() if lock else q)


def check_binding(db, uid, key, opportunity_id, body_hash):
    # The browser protocol reserves 128-bit operation handles. Older arbitrary
    # idempotency strings remain legacy requests under the same owner fence.
    if not key.startswith(PREFIXES) or len(key.split(":", 1)[1]) != 32:
        return None
    suffix = key.split(":", 1)[1]
    # Pre-registry keys can only resume an actual surviving mapping. Never
    # recreate a missing v1 browser identity, including after runtime cleanup.
    a = owned(db, uid, suffix)
    if a is None and db.scalar(select(Runtime.session_id).where(
            Runtime.user_id == uid, Runtime.idempotency_key == key)):
        return None
    if a is None:
        raise SessionConflictError("No current admission.")
    if (key != a.origin + "-setup:" + a.attempt_id or a.opportunity_id != opportunity_id
            or a.state not in OPEN | {"READY", "COMPLETED"}
            or a.binding != digest("v1:" + a.nonce_hash + ":" + body_hash)):
        raise SessionConflictError("Invalid attempt binding.")
    return a


def allocate(db, uid, key, opportunity_id, body_hash, new_session):
    lock_owner(db, uid)
    attempts = rows(db, uid)
    a = check_binding(db, uid, key, opportunity_id, body_hash)
    if key:
        existing = db.scalar(select(Runtime.session_id).where(Runtime.user_id == uid, Runtime.idempotency_key == key))
        if existing:
            runtime = db.get(Runtime, existing, with_for_update=True)
            if runtime is None:
                raise SessionConflictError()
            linked = next((x for x in attempts if x.session_id == existing), None)
            guard(db, uid, attempts, linked)
            if a and a.session_id != existing:
                raise SessionConflictError("Operation mismatch.")
            if runtime.status == "SETUP":
                require_setup(db, runtime)
            return existing, False
    guard(db, uid, attempts, a)
    if a is None:
        if not key.startswith("agent-handoff:") and any(x.origin != "legacy" for x in attempts):
            raise SessionConflictError("An explicit Practice admission is required.")
        hashed = digest("legacy:" + key) if key else secrets.token_hex(32)
        if any(other.nonce_hash == hashed for other in attempts):
            raise SessionConflictError("Retired creation.")
        a = Attempt(user_id=uid, attempt_id=secrets.token_hex(16), origin="legacy", nonce_hash=hashed,
                    opportunity_id=opportunity_id, version=1, state="ADMITTED")
        db.add(a)
    if a.state != "ADMITTED" or a.session_id is not None or (
            a.origin != "legacy" and a.open_owner != uid):
        raise SessionConflictError("Operation cannot be reallocated.")
    if a.origin != "legacy" and not safe_pending(db, a, None, creating=True):
        raise SetupOutcomeUncertainError("Reconciliation required.")
    if opportunity_id is not None:
        from src.persistence import Opportunity
        if not db.scalar(select(Opportunity.id).where(
                Opportunity.id == opportunity_id, Opportunity.user_id == uid).with_for_update()):
            raise SessionConflictError("Opportunity unavailable.")
    runtime = new_session()
    a.session_id = runtime.session_id
    change(a, "ALLOCATED")
    db.add(runtime)
    db.commit()
    return runtime.session_id, True
