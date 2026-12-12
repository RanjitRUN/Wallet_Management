"""All business logic. Views stay thin; every mutation runs in one transaction.

Lock order is always  recharge/session row  ->  wallet row, so no deadlocks.
Idempotency is enforced twice: by row locks + counters in code, and by DB
unique constraints (unique_billed_minute_per_session, OneToOne recharge ledger).
"""
import math
import uuid
from datetime import timedelta
from decimal import Decimal

from django.conf import settings
from django.db import IntegrityError, transaction
from django.utils import timezone
from rest_framework.exceptions import NotFound, PermissionDenied, ValidationError

from .exceptions import ActiveSessionExists, Conflict, InsufficientBalance, InvalidTransition
from .models import RechargeTransaction, Session, User, Wallet, WalletTransaction

S = Session.Status

# State machine as an adjacency map: O(1) transition validation.
TRANSITIONS = {
    S.UNASSIGNED: frozenset({S.ASSIGNED, S.CANCELLED}),
    S.ASSIGNED: frozenset({S.ACCEPTED, S.CANCELLED}),
    S.ACCEPTED: frozenset({S.IN_PROGRESS, S.CANCELLED}),
    S.IN_PROGRESS: frozenset({S.COMPLETED}),
    S.COMPLETED: frozenset(),
    S.CANCELLED: frozenset(),
}


def _now():  # single time source => easy to control in tests
    return timezone.now()


def _transition(session, target):
    if target not in TRANSITIONS[session.status]:
        raise InvalidTransition(f"Cannot move session from '{session.status}' to '{target}'.")
    session.status = target


def _load(pk, actor, who):
    """Lock the session row and authorise the actor. Must run inside atomic()."""
    try:
        s = Session.objects.select_for_update().get(pk=pk)
    except Session.DoesNotExist:
        raise NotFound("Session not found.")
    is_user, is_provider = s.user_id == actor.id, s.provider_id == actor.id
    allowed = {"user": is_user, "provider": is_provider, "either": is_user or is_provider}[who]
    if not allowed:
        raise PermissionDenied("You are not allowed to perform this action on this session.")
    return s, ("user" if is_user else "provider")


def _lock_wallet(user_id):
    Wallet.objects.get_or_create(user_id=user_id)
    return Wallet.objects.select_for_update().get(user_id=user_id)


# ----------------------------------------------------------------- wallet / recharge
def get_balance(user):
    return Wallet.objects.get_or_create(user=user)[0].balance


def initiate_recharge(user, amount):
    return RechargeTransaction.objects.create(user=user, amount=amount,
                                              reference=f"rch_{uuid.uuid4().hex}")


@transaction.atomic
def complete_recharge(reference, outcome):
    """Mock gateway callback. Returns (recharge, credited_now). Safe to call repeatedly."""
    try:
        r = RechargeTransaction.objects.select_for_update().get(reference=reference)
    except RechargeTransaction.DoesNotExist:
        raise NotFound("Unknown recharge reference.")
    R = RechargeTransaction.Status
    if r.status == R.SUCCESS:
        return r, False                      # duplicate callback: no-op
    if r.status == R.FAILED:
        if outcome == R.SUCCESS:
            raise Conflict("Recharge already marked failed.")
        return r, False
    r.completed_at = _now()
    if outcome == R.FAILED:
        r.status = R.FAILED
        r.save(update_fields=["status", "completed_at"])
        return r, False
    wallet = _lock_wallet(r.user_id)
    wallet.balance += r.amount
    wallet.save(update_fields=["balance", "updated_at"])
    WalletTransaction.objects.create(wallet=wallet, kind="credit", amount=r.amount,
                                     balance_after=wallet.balance, recharge=r)
    r.status = R.SUCCESS
    r.save(update_fields=["status", "completed_at"])
    return r, True


# ----------------------------------------------------------------- session lifecycle
@transaction.atomic
def create_session(user, provider_id=None):
    s = Session.objects.create(user=user, rate_per_minute=settings.DEFAULT_PER_MINUTE_RATE)
    return assign_session(s.pk, user, provider_id) if provider_id else s


@transaction.atomic
def assign_session(pk, actor, provider_id):
    s, _ = _load(pk, actor, "user")
    try:
        provider = User.objects.only("id", "per_minute_rate").get(
            pk=provider_id, role=User.Role.PROVIDER)
    except (User.DoesNotExist, ValueError, TypeError):
        raise ValidationError({"provider_id": "A valid provider is required."})
    _transition(s, S.ASSIGNED)
    s.provider = provider
    s.rate_per_minute = provider.per_minute_rate or settings.DEFAULT_PER_MINUTE_RATE
    s.save(update_fields=["status", "provider", "rate_per_minute"])
    return s


@transaction.atomic
def accept_session(pk, actor):
    s, _ = _load(pk, actor, "provider")
    _transition(s, S.ACCEPTED)
    s.save(update_fields=["status"])
    return s


@transaction.atomic
def cancel_session(pk, actor):
    s, _ = _load(pk, actor, "user")
    _transition(s, S.CANCELLED)
    s.save(update_fields=["status"])
    return s


@transaction.atomic
def start_session(pk, actor):
    s, _ = _load(pk, actor, "user")
    _transition(s, S.IN_PROGRESS)                       # state check first
    wallet = _lock_wallet(s.user_id)
    required = settings.MIN_BALANCE_MULTIPLIER * s.rate_per_minute
    if wallet.balance < required:
        raise InsufficientBalance(
            f"Minimum balance of {required} required to start; current balance is {wallet.balance}.")
    if Session.objects.filter(user_id=s.user_id, status=S.IN_PROGRESS).exists():
        raise ActiveSessionExists("You already have an active session.")
    s.started_at = _now()
    try:
        with transaction.atomic():                      # savepoint for race on the unique index
            s.save(update_fields=["status", "started_at"])
    except IntegrityError:
        raise ActiveSessionExists("You already have an active session.")
    _charge(s, wallet, 1)                               # minute 1 is prepaid at start
    s.save(update_fields=["billed_minutes", "billed_amount", "next_bill_at"])
    return s


def _charge(s, wallet, count):
    """Debit `count` consecutive minutes in ONE ledger row (O(1), not O(minutes))."""
    amount = s.rate_per_minute * count
    wallet.balance -= amount
    wallet.save(update_fields=["balance", "updated_at"])
    WalletTransaction.objects.create(
        wallet=wallet, kind="debit", amount=amount, balance_after=wallet.balance, session=s,
        minute_from=s.billed_minutes + 1, minute_to=s.billed_minutes + count)
    s.billed_minutes += count
    s.billed_amount += amount
    s.next_bill_at = s.started_at + timedelta(minutes=s.billed_minutes)


def _finish(s, ended_by, reason, ended_at):
    s.status = S.COMPLETED
    s.ended_at = ended_at
    s.ended_by, s.end_reason = ended_by, reason
    s.duration_seconds = max(0, int((ended_at - s.started_at).total_seconds()))
    s.next_bill_at = None


def _bill_locked(s, now):
    """Bring billing up to `now`. Caller holds the session lock. Idempotent."""
    if s.status != S.IN_PROGRESS:
        return
    elapsed = max(0.0, (now - s.started_at).total_seconds())
    due_minutes = max(1, math.ceil(elapsed / 60))       # a started minute is a billable minute
    owed = due_minutes - s.billed_minutes
    if owed <= 0:
        return                                          # already billed: duplicate trigger is a no-op
    wallet = _lock_wallet(s.user_id)
    affordable = min(owed, int(wallet.balance // s.rate_per_minute))
    if affordable:
        _charge(s, wallet, affordable)
    if affordable < owed:                               # cannot pay next minute -> system ends it
        paid_until = s.started_at + timedelta(minutes=s.billed_minutes)
        _finish(s, Session.EndedBy.SYSTEM,
                Session.EndReason.INSUFFICIENT_BALANCE, min(now, paid_until))
    s.save()


@transaction.atomic
def bill_session(pk, actor=None):
    """Billing trigger. actor=None => internal/system call (periodic job)."""
    s, _ = _load(pk, actor, "either") if actor else (_load_system(pk), None)
    if s.status != S.IN_PROGRESS:
        raise InvalidTransition(f"Session is '{s.status}', only in_progress sessions can be billed.")
    _bill_locked(s, _now())
    return s


def _load_system(pk):
    try:
        return Session.objects.select_for_update().get(pk=pk)
    except Session.DoesNotExist:
        raise NotFound("Session not found.")


@transaction.atomic
def end_session(pk, actor):
    s, role = _load(pk, actor, "either")
    if s.status != S.IN_PROGRESS:
        raise InvalidTransition(f"Cannot end a session that is '{s.status}'.")
    now = _now()
    _bill_locked(s, now)                                # settle the current minute first
    if s.status == S.IN_PROGRESS:                       # may already be ended by system
        _finish(s, Session.EndedBy(role),
                Session.EndReason.USER_ENDED if role == "user" else Session.EndReason.PROVIDER_ENDED, now)
        s.save()
    return s


def bill_due_sessions(batch_size=500):
    """Periodic job (cron / management command). Uses the partial index on next_bill_at,
    so cost is O(sessions actually due), independent of total session count."""
    ids = list(Session.objects.filter(status=S.IN_PROGRESS, next_bill_at__lt=_now())
               .order_by("next_bill_at").values_list("id", flat=True)[:batch_size])
    for pk in ids:
        try:
            bill_session(pk)
        except InvalidTransition:                       # ended concurrently
            pass
    return len(ids)
