import hmac

from django.conf import settings
from rest_framework import generics, status
from rest_framework.exceptions import PermissionDenied
from rest_framework.pagination import CursorPagination
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from . import services
from .models import Session, User
from .serializers import (RechargeCreateSerializer, RechargeSerializer, RegisterSerializer,
                          SessionSerializer, WebhookSerializer)


class RegisterView(generics.CreateAPIView):
    permission_classes = [AllowAny]
    serializer_class = RegisterSerializer


class WalletView(APIView):
    def get(self, request):
        return Response({
            "balance": services.get_balance(request.user)
        })


class RechargeInitiateView(APIView):
    def post(self, request):
        ser = RechargeCreateSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        r = services.initiate_recharge(request.user, ser.validated_data["amount"])
        return Response(RechargeSerializer(r).data, status=status.HTTP_201_CREATED)


class RechargeWebhookView(APIView):
    """Mock gateway callback. Idempotent; authenticated by shared secret header."""
    authentication_classes = []
    permission_classes = [AllowAny]

    def post(self, request):
        secret = request.headers.get("X-Webhook-Secret", "")
        if not hmac.compare_digest(secret, settings.MOCK_WEBHOOK_SECRET):
            raise PermissionDenied("Invalid webhook secret.")
        ser = WebhookSerializer(data=request.data)
        ser.is_valid(raise_exception=True)
        r, credited = services.complete_recharge(**{"reference": ser.validated_data["reference"],
                                                    "outcome": ser.validated_data["status"]})
        return Response({**RechargeSerializer(r).data, "credited_now": credited})


class SessionPagination(CursorPagination):  # keyset pagination: constant cost at any depth
    page_size = 20
    ordering = ("-created_at", "-id")


class _MySessions:
    serializer_class = SessionSerializer

    def get_queryset(self):
        u = self.request.user
        key = "provider_id" if u.role == User.Role.PROVIDER else "user_id"
        return Session.objects.filter(**{key: u.id})


class SessionListCreateView(_MySessions, generics.ListCreateAPIView):
    pagination_class = SessionPagination

    def create(self, request, *args, **kwargs):
        if request.user.role != User.Role.USER:
            raise PermissionDenied("Only USER accounts can create sessions.")
        s = services.create_session(request.user, request.data.get("provider_id"))
        return Response(SessionSerializer(s).data, status=status.HTTP_201_CREATED)


class SessionDetailView(_MySessions, generics.RetrieveAPIView):
    pass


class SessionActionView(APIView):
    action = None

    def post(self, request, pk):
        fn = getattr(services, f"{self.action}_session")
        args = (pk, request.user)
        if self.action == "assign":
            args += (request.data.get("provider_id"),)
        return Response(SessionSerializer(fn(*args)).data)
