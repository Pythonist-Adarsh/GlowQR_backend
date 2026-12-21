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
    def _assert_activate_cycle(self, cycle: str, expected_days: int, idx: int, _mock_email):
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

    def test_activate_1_year_365_days(self):
        self._assert_activate_cycle("1-year", 365, 1)

    def test_activate_2_year_730_days(self):
        self._assert_activate_cycle("2-year", 730, 2)

    def test_activate_yearly_365_days(self):
        self._assert_activate_cycle("yearly", 365, 3)

    def test_activate_quarterly_90_days(self):
        self._assert_activate_cycle("quarterly", 90, 4)

    def test_activate_monthly_30_days(self):
        self._assert_activate_cycle("monthly", 30, 5)

    @patch("routers.admin.send_activation_email")
    def _assert_verify_order_cycle(self, plan_name: str, expected_cycle: str, expected_days: int, idx: int, _mock_email):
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

    def test_verify_payment_order_1_year(self):
        self._assert_verify_order_cycle("Premium 1-Year", "1-year", 365, 11)

    def test_verify_payment_order_2_year(self):
        self._assert_verify_order_cycle("Premium 2-Year", "2-year", 730, 12)

    def test_verify_payment_order_yearly(self):
        self._assert_verify_order_cycle("Premium Yearly", "yearly", 365, 13)

    def test_verify_payment_order_quarterly(self):
        self._assert_verify_order_cycle("Premium Quarterly", "quarterly", 90, 14)

    def test_verify_payment_order_monthly(self):
        self._assert_verify_order_cycle("Premium Monthly", "monthly", 30, 15)

    @patch("cron.send_renewal_reminder_alert")
    def _run_cron_for_user(self, cycle: str, days_until_expiry: int, idx: int, mock_reminder):
        now = datetime.now(timezone.utc)
        u = models.User(
            email=f"cron{idx}@example.com",
            hashed_password="x",
            full_name=f"Cron {idx}",
            plan="premium",
            billing_cycle=cycle,
            plan_expires_at=now + timedelta(days=days_until_expiry),
            renewal_reminder_sent=False,
            is_active=True,
        )
        self.db.add(u)
        self.db.commit()

        with patch("cron.SessionLocal", return_value=self.db):
            with patch.object(self.db, "close", lambda: None):
                cron.run_daily_renewal_jobs()

        return [call.kwargs["amount"] for call in mock_reminder.call_args_list if call.kwargs["owner_email"] == u.email]

    def test_cron_reminder_1_year_30_day_window(self):
        self.assertEqual(self._run_cron_for_user("1-year", 20, 21), ["₹2,000"])

    def test_cron_reminder_2_year_30_day_window(self):
        self.assertEqual(self._run_cron_for_user("2-year", 20, 22), ["₹3,000"])

    def test_cron_reminder_yearly_30_day_window(self):
        self.assertEqual(self._run_cron_for_user("yearly", 20, 23), ["₹4,799"])

    def test_cron_reminder_quarterly_7_day_window(self):
        self.assertEqual(self._run_cron_for_user("quarterly", 20, 24), [])
        self.assertEqual(self._run_cron_for_user("quarterly", 5, 25), ["₹499"])

    def test_cron_reminder_monthly_7_day_window(self):
        self.assertEqual(self._run_cron_for_user("monthly", 20, 26), [])
        self.assertEqual(self._run_cron_for_user("monthly", 5, 27), ["₹499"])


if __name__ == "__main__":
    unittest.main()
