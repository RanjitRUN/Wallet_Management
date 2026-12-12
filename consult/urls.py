from django.urls import path
from rest_framework_simplejwt.views import TokenObtainPairView, TokenRefreshView
from . import views as v


urlpatterns = [
    path("auth/register/", v.RegisterView.as_view()),
    path("auth/token/", TokenObtainPairView.as_view()),
    path("auth/token/refresh/", TokenRefreshView.as_view()),
    path("wallet/", v.WalletView.as_view()),
    path("wallet/recharge/", v.RechargeInitiateView.as_view()),
    path("wallet/recharge/webhook/", v.RechargeWebhookView.as_view()),
    path("sessions/", v.SessionListCreateView.as_view()),
    path("sessions/<int:pk>/", v.SessionDetailView.as_view()),
    *[
      path(f"sessions/<int:pk>/{a}/", v.SessionActionView.as_view(action=a), name=f"session-{a}")
      for a in ("assign", "accept", "start", "end", "bill", "cancel")
    ],
]
