from decimal import Decimal

from django.contrib.auth.models import AbstractUser
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import Q

MONEY = {"max_digits": 12, "decimal_places": 2}


class User(AbstractUser):
    class Role(models.TextChoices):
        USER = "USER"
        PROVIDER = "PROVIDER"

    role = models.CharField(max_length=10, choices=Role.choices, default=Role.USER)
    # Providers' per-minute price (null => settings.DEFAULT_PER_MINUTE_RATE)
    per_minute_rate = models.DecimalField(
        max_digits=10, decimal_places=2, null=True, blank=True,
        validators=[MinValueValidator(Decimal("0.01"))],
    )


class Wallet(models.Model):
    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name="wallet")
    balance = models.DecimalField(default=Decimal("0.00"), **MONEY)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            # Last line of defence: DB refuses a negative balance even if app code has a bug.
            models.CheckConstraint(condition=Q(balance__gte=0), name="wallet_balance_non_negative"),
        ]


class RechargeTransaction(models.Model):
    class Status(models.TextChoices):
        PENDING = "pending"
        SUCCESS = "success"
        FAILED = "failed"

    user = models.ForeignKey(User, on_delete=models.CASCADE, related_name="recharges")
    amount = models.DecimalField(**MONEY)
    reference = models.CharField(max_length=64, unique=True)  # unique => indexed lookup by callback
    status = models.CharField(max_length=10, choices=Status.choices, default=Status.PENDING)
    created_at = models.DateTimeField(auto_now_add=True)
    completed_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        constraints = [models.CheckConstraint(condition=Q(amount__gt=0), name="recharge_amount_positive")]
        indexes = [models.Index(fields=["user", "-created_at"])]


class Session(models.Model):
    class Status(models.TextChoices):
        UNASSIGNED = "unassigned"
        ASSIGNED = "assigned"
        ACCEPTED = "accepted_by_provider"
        IN_PROGRESS = "in_progress"
        COMPLETED = "completed"
        CANCELLED = "cancelled"

    class EndedBy(models.TextChoices):
        USER = "user"
        PROVIDER = "provider"
        SYSTEM = "system"

    class EndReason(models.TextChoices):
        USER_ENDED = "user_ended"
        PROVIDER_ENDED = "provider_ended"
        INSUFFICIENT_BALANCE = "insufficient_balance"

    user = models.ForeignKey(User, on_delete=models.PROTECT, related_name="sessions")
    provider = models.ForeignKey(User, null=True, blank=True, on_delete=models.PROTECT,
                                 related_name="provider_sessions")
    status = models.CharField(max_length=24, choices=Status.choices, default=Status.UNASSIGNED)
    rate_per_minute = models.DecimalField(max_digits=10, decimal_places=2)  # frozen once started

    created_at = models.DateTimeField(auto_now_add=True)
    started_at = models.DateTimeField(null=True, blank=True)
    ended_at = models.DateTimeField(null=True, blank=True)

    # Billing bookkeeping
    billed_minutes = models.PositiveIntegerField(default=0)
    billed_amount = models.DecimalField(default=Decimal("0.00"), **MONEY)
    next_bill_at = models.DateTimeField(null=True, blank=True)  # when minute N+1 begins
    duration_seconds = models.PositiveIntegerField(null=True, blank=True)  # persisted talk time

    ended_by = models.CharField(max_length=10, choices=EndedBy.choices, null=True, blank=True)
    end_reason = models.CharField(max_length=30, choices=EndReason.choices, null=True, blank=True)

    class Meta:
        constraints = [
            # DB-enforced "max one active session per user" (race-proof).
            models.UniqueConstraint(fields=["user"], condition=Q(status="in_progress"),
                                    name="one_active_session_per_user"),
            models.CheckConstraint(condition=Q(rate_per_minute__gt=0), name="session_rate_positive"),
        ]
        indexes = [
            models.Index(fields=["user", "-created_at"]),
            models.Index(fields=["provider", "-created_at"]),
            # Partial index: the periodic biller only scans live sessions that are due.
            models.Index(fields=["next_bill_at"], condition=Q(status="in_progress"),
                         name="session_due_for_billing_idx"),
        ]


class WalletTransaction(models.Model):
    """Append-only ledger. Every balance change has exactly one row."""
    class Kind(models.TextChoices):
        CREDIT = "credit"
        DEBIT = "debit"

    wallet = models.ForeignKey(Wallet, on_delete=models.CASCADE, related_name="transactions")
    kind = models.CharField(max_length=6, choices=Kind.choices)
    amount = models.DecimalField(**MONEY)
    balance_after = models.DecimalField(**MONEY)
    session = models.ForeignKey(Session, null=True, blank=True, on_delete=models.PROTECT,
                                related_name="ledger")
    minute_from = models.PositiveIntegerField(null=True, blank=True)
    minute_to = models.PositiveIntegerField(null=True, blank=True)
    recharge = models.OneToOneField(RechargeTransaction, null=True, blank=True,
                                    on_delete=models.PROTECT, related_name="ledger_entry")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            # Same billed minute can never be written twice, even under races.
            models.UniqueConstraint(fields=["session", "minute_to"],
                                    condition=Q(session__isnull=False),
                                    name="unique_billed_minute_per_session"),
            models.CheckConstraint(condition=Q(amount__gt=0), name="ledger_amount_positive"),
        ]
        indexes = [models.Index(fields=["wallet", "-created_at"])]
