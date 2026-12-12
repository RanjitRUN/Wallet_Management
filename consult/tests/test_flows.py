from datetime import timedelta
from decimal import Decimal
from unittest.mock import patch

from django.test import override_settings
from django.utils import timezone
from rest_framework.test import APIClient, APITestCase

from consult.models import RechargeTransaction, Session, User, Wallet, WalletTransaction

HOOK = {"HTTP_X_WEBHOOK_SECRET": "mock-secret"}


class Clock:
    def __init__(self):
        self.t = timezone.now()

    def __call__(self):
        return self.t

    def advance(self, seconds):
        self.t += timedelta(seconds=seconds)


class BaseCase(APITestCase):
    def setUp(self):
        self.clock = Clock()
        p = patch("consult.services._now", self.clock)
        p.start()
        self.addCleanup(p.stop)
        self.user = User.objects.create_user("alice", password="x" * 8, role="USER")
        self.provider = User.objects.create_user("doc", password="x" * 8, role="PROVIDER",
                                                 per_minute_rate=Decimal("50"))
        Wallet.objects.create(user=self.user)
        self.uc, self.pc = APIClient(), APIClient()
        self.uc.force_authenticate(self.user)
        self.pc.force_authenticate(self.provider)

    # helpers
    def recharge(self, amount):
        ref = self.uc.post("/api/wallet/recharge/", {"amount": str(amount)}).data["reference"]
        r = self.uc.post("/api/wallet/recharge/webhook/", {"reference": ref, "status": "success"},
                         format="json", **HOOK)
        self.assertEqual(r.status_code, 200)
        return ref

    def balance(self):
        return Wallet.objects.get(user=self.user).balance

    def ready_session(self):
        sid = self.uc.post("/api/sessions/", {"provider_id": self.provider.id}, format="json").data["id"]
        self.assertEqual(self.pc.post(f"/api/sessions/{sid}/accept/").status_code, 200)
        return sid

    def act(self, client, sid, action):
        return client.post(f"/api/sessions/{sid}/{action}/")


class SessionBillingTests(BaseCase):
    def test_6a_insufficient_balance_cannot_start(self):
        self.recharge(249)                      # 5 x 50 = 250 required
        sid = self.ready_session()
        r = self.act(self.uc, sid, "start")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(Session.objects.get(pk=sid).status, "accepted_by_provider")
        self.assertEqual(self.balance(), Decimal("249"))

    def test_6b_happy_path(self):
        self.recharge(1000)
        sid = self.ready_session()
        self.assertEqual(self.act(self.uc, sid, "start").status_code, 200)
        self.assertEqual(self.balance(), Decimal("950"))      # minute 1 prepaid
        self.clock.advance(61)
        self.assertEqual(self.act(self.uc, sid, "bill").status_code, 200)
        r = self.act(self.uc, sid, "end")
        self.assertEqual(r.status_code, 200)
        s = Session.objects.get(pk=sid)
        self.assertEqual((s.status, s.billed_minutes, s.billed_amount, s.ended_by),
                         ("completed", 2, Decimal("100"), "user"))
        self.assertEqual(self.balance(), Decimal("900"))

    def test_exact_three_minutes_costs_150(self):
        self.recharge(1000)
        sid = self.ready_session()
        self.act(self.uc, sid, "start")
        self.clock.advance(180)
        self.act(self.pc, sid, "end")
        self.assertEqual(Session.objects.get(pk=sid).billed_amount, Decimal("150"))
        self.assertEqual(Session.objects.get(pk=sid).ended_by, "provider")

    def test_6c_balance_runs_out(self):
        self.recharge(270)
        sid = self.ready_session()
        self.act(self.uc, sid, "start")                      # 220 left
        self.clock.advance(400)                              # minutes 2..7 due, only 4 affordable
        self.assertEqual(self.act(self.pc, sid, "bill").status_code, 200)
        s = Session.objects.get(pk=sid)
        self.assertEqual(s.status, "completed")
        self.assertEqual((s.ended_by, s.end_reason), ("system", "insufficient_balance"))
        self.assertEqual(s.billed_minutes, 5)
        self.assertEqual(s.duration_seconds, 300)            # only paid talk time persisted
        self.assertEqual(self.balance(), Decimal("20"))
        self.assertGreaterEqual(self.balance(), 0)

    def test_6d_invalid_transition_returns_400(self):
        sid = self.uc.post("/api/sessions/").data["id"]
        r = self.act(self.uc, sid, "end")                    # unassigned -> end
        self.assertEqual(r.status_code, 400)
        self.assertIn("Cannot end", r.data["detail"])
        sid2 = self.ready_session()
        self.assertEqual(self.act(self.pc, sid2, "end").status_code, 400)
        self.assertEqual(self.act(self.pc, sid2, "accept").status_code, 400)  # double accept

    def test_6e_duplicate_recharge_callback(self):
        self.recharge(500)
        ref = RechargeTransaction.objects.get().reference
        r = self.uc.post("/api/wallet/recharge/webhook/", {"reference": ref, "status": "success"},
                         format="json", **HOOK)
        self.assertEqual((r.status_code, r.data["credited_now"]), (200, False))
        self.assertEqual(self.balance(), Decimal("500"))
        self.assertEqual(WalletTransaction.objects.filter(kind="credit").count(), 1)

    def test_6f_duplicate_billing_same_minute(self):
        self.recharge(1000)
        sid = self.ready_session()
        self.act(self.uc, sid, "start")
        self.clock.advance(61)
        for _ in range(3):
            self.act(self.uc, sid, "bill")
        s = Session.objects.get(pk=sid)
        self.assertEqual(s.billed_minutes, 2)
        self.assertEqual(self.balance(), Decimal("900"))
        self.assertEqual(s.ledger.count(), 2)

    def test_only_one_active_session(self):
        self.recharge(1000)
        a, b = self.ready_session(), self.ready_session()
        self.assertEqual(self.act(self.uc, a, "start").status_code, 200)
        r = self.act(self.uc, b, "start")
        self.assertEqual(r.status_code, 400)
        self.assertEqual(r.data["detail"].code, "active_session_exists")

    def test_rate_frozen_after_start(self):
        self.recharge(1000)
        sid = self.ready_session()
        self.act(self.uc, sid, "start")
        User.objects.filter(pk=self.provider.pk).update(per_minute_rate=Decimal("500"))
        self.clock.advance(61)
        self.act(self.uc, sid, "bill")
        self.assertEqual(self.balance(), Decimal("900"))     # still 50/min

    def test_periodic_job_bills_only_due_sessions(self):
        from consult.services import bill_due_sessions
        self.recharge(1000)
        sid = self.ready_session()
        self.act(self.uc, sid, "start")
        self.assertEqual(bill_due_sessions(), 0)
        self.clock.advance(61)
        self.assertEqual(bill_due_sessions(), 1)
        self.assertEqual(bill_due_sessions(), 0)             # idempotent
        self.assertEqual(Session.objects.get(pk=sid).billed_minutes, 2)

    def test_webhook_requires_secret_and_wrong_user_forbidden(self):
        r = self.uc.post("/api/wallet/recharge/webhook/", {"reference": "x", "status": "success"},
                         format="json")
        self.assertEqual(r.status_code, 403)
        sid = self.ready_session()
        other = APIClient()
        other.force_authenticate(User.objects.create_user("eve", password="x" * 8))
        self.assertEqual(self.act(other, sid, "start").status_code, 403)
