import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

import models
from services.subscription_service import activate_subscription_from_request
from routers.admin import verify_payment_order
import cron


class TestPlanDurationHotfix(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
        self.Session = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)
        for tbl in [
            models.User.__table__,
            models.Business.__table__,
            models.QRCode.__table__,
            models.UpgradeRequest.__table__,
            models.Subscription.__table__,
            models.PaymentOrder.__table__,
            models.AdminSettings.__table__,
        ]:
            tbl.create(bind=self.engine)
        self.db = self.Session()

    def tearDown(self):
        self.db.close()

    def _create_user_and_biz(self, idx: int):
        u = models.User(
            email=f"user{idx}@example.com",
            hashed_password="x",
            full_name=f"User {idx}",
            phone="9999999999",
            plan="trial",
            billing_cycle="monthly",
            is_active=True,
        )
        self.db.add(u)
        self.db.commit()
        self.db.refresh(u)
        b = models.Business(owner_id=u.id, name=f"Biz {idx}")
        self.db.add(b)
        self.db.commit()
        self.db.refresh(b)
        return u, b

    @patch("services.subscription_service.send_activation_email")
    def test_activate_subscription_all_five_billing_cycles(self, _mock_email):
        cases = [
            ("2-year", 730),
            ("1-year", 365),
            ("yearly", 365),
            ("quarterly", 90),
            ("monthly", 30),
        ]
        for idx, (cycle, expected_days) in enumerate(cases, start=1):
            u, _ = self._create_user_and_biz(idx)
            req = models.UpgradeRequest(
                user_id=u.id,
                business_name=f"Biz {idx}",
                contact_name=f"User {idx}",
                phone="9999999999",
                email=u.email,
                plan_requested="premium",
                billing_cycle=cycle,
                amount_paid=300000,
                status="pending",
                payment_method="cashfree",
            )
            self.db.add(req)
            self.db.commit()
            self.db.refresh(req)

            expires_at = activate_subscription_from_request(req, self.db)
            actual_days = (expires_at.replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)).days
            self.assertIn(actual_days, (expected_days - 1, expected_days), f"{cycle}: got {actual_days}")

    @patch("routers.admin.send_activation_email")
    def test_admin_verify_payment_order_all_five_cycles(self, _mock_email):
        cases = [
            ("Premium 2-Year", "2-year", 730),
            ("Premium 1-Year", "1-year", 365),
            ("Premium Yearly", "yearly", 365),
            ("Premium Quarterly", "quarterly", 90),
            ("Premium Monthly", "monthly", 30),
        ]
        for idx, (plan_name, expected_cycle, expected_days) in enumerate(cases, start=10):
            u, b = self._create_user_and_biz(idx)
            order = models.PaymentOrder(
                id=f"ord-{idx}",
                business_id=b.id,
                plan_name=plan_name,
                amount=2000,
                status="utr_submitted",
                upi_transaction_note=f"note-{idx}",
                utr_reference=f"UTR{idx}",
            )
            self.db.add(order)
            self.db.commit()

            verify_payment_order(order.id, db=self.db, verified=True)
            self.db.refresh(u)
            self.assertEqual(u.billing_cycle, expected_cycle)
            actual_days = (u.plan_expires_at.replace(tzinfo=timezone.utc) - datetime.now(timezone.utc)).days
            self.assertIn(actual_days, (expected_days - 1, expected_days), f"{plan_name}: got {actual_days}")

    @patch("cron.send_renewal_reminder_alert")
    def test_cron_reminders_all_five_cycles(self, mock_reminder):
        now = datetime.now(timezone.utc)
        # 20 days out: 1-year, 2-year, yearly should trigger (30-day window); quarterly/monthly should NOT (7-day window)
        # 5 days out: quarterly and monthly should trigger
        users_cfg = [
            ("2-year", now + timedelta(days=20), True, "₹3,000"),
            ("1-year", now + timedelta(days=20), True, "₹2,000"),
            ("yearly", now + timedelta(days=20), True, "₹4,799"),
            ("quarterly", now + timedelta(days=20), False, None),
            ("monthly", now + timedelta(days=5), True, "₹499"),
        ]
        for idx, (cycle, exp, _should_send, _amt) in enumerate(users_cfg, start=20):
            u = models.User(
                email=f"cron{idx}@example.com",
                hashed_password="x",
                full_name=f"Cron {idx}",
                plan="premium",
                billing_cycle=cycle,
                plan_expires_at=exp,
                renewal_reminder_sent=False,
                is_active=True,
            )
            self.db.add(u)
        self.db.commit()

        with patch("cron.SessionLocal", return_value=self.db):
            with patch.object(self.db, "close", lambda: None):
                cron.run_daily_renewal_jobs()

        sent_by_email = {call.kwargs["owner_email"]: call.kwargs["amount"] for call in mock_reminder.call_args_list}
        self.assertEqual(sent_by_email.get("cron20@example.com"), "₹3,000")
        self.assertEqual(sent_by_email.get("cron21@example.com"), "₹2,000")
        self.assertEqual(sent_by_email.get("cron22@example.com"), "₹4,799")
        self.assertNotIn("cron23@example.com", sent_by_email)
        self.assertEqual(sent_by_email.get("cron24@example.com"), "₹499")


if __name__ == "__main__":
    unittest.main()
