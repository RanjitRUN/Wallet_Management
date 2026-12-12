from decimal import Decimal

from rest_framework import serializers
from django.db import transaction
from .models import RechargeTransaction, Session, User, Wallet


class RegisterSerializer(serializers.ModelSerializer):
    password = serializers.CharField(write_only=True, min_length=8)

    class Meta:
        model = User
        fields = ["id", "username", "password", "role", "per_minute_rate"]

    def create(self, data):
        
        with transaction.atomic():
            user = User.objects.create_user(**data)
            Wallet.objects.create(user=user)
        return user


class RechargeCreateSerializer(serializers.Serializer):
    amount = serializers.DecimalField(max_digits=12, decimal_places=2, min_value=Decimal("1.00"))


class WebhookSerializer(serializers.Serializer):
    reference = serializers.CharField(max_length=64)
    status = serializers.ChoiceField(choices=[RechargeTransaction.Status.SUCCESS,
                                              RechargeTransaction.Status.FAILED])


class RechargeSerializer(serializers.ModelSerializer):
    class Meta:
        model = RechargeTransaction
        fields = ["reference", "amount", "status", "created_at", "completed_at"]


class SessionSerializer(serializers.ModelSerializer):
    # *_id fields only => list endpoints need no JOINs
    class Meta:
        model = Session
        fields = ["id", "user_id", "provider_id", "status", "rate_per_minute", "created_at",
                  "started_at", "ended_at", "billed_minutes", "billed_amount",
                  "duration_seconds", "ended_by", "end_reason"]
        read_only_fields = fields
