import os
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock
from fastapi import HTTPException

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("GROQ_API_KEY", "test-mock-key")
BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import models  # noqa: E402
from routers import onboarding, scan  # noqa: E402


def _make_business(**overrides):
    defaults = {
        "id": 10,
        "owner_id": 1,
        "name": "Test Biz",
        "slug": "test-biz-123456",
        "category": "cafe",
        "category_label": None,
        "business_type": "food",
        "primary_color": "#6C63FF",
        "welcome_message": "",
        "ai_variant_count": 3,
        "review_language": "english",
        "logo_url": None,
        "animation_style": "glow_float",
        "onboarding_step": 4,
        "nfc_card_id": None,
        "address": "MG Road",
        "city": "Lucknow",
        "tagline": "Fresh coffee",
        "website_url": "",
        "instagram_url": "",
        "google_review_url": "https://g.page/r/test",
        "menu_items": [],
        "highlighted_dishes": "",
        "negative_filter_enabled": False,
        "seasonal_theme": None,
        "particle_intensity": 5,
        "menu_data": None,
        "is_onboarded": False,
    }
    defaults.update(overrides)
    return SimpleNamespace(**defaults)


class TestNfcCardId(unittest.IsolatedAsyncioTestCase):
    def test_business_column_is_nullable_without_unique_constraint(self):
        col = models.Business.__table__.columns["nfc_card_id"]
        self.assertTrue(col.nullable)
        self.assertFalse(bool(col.unique))
        self.assertEqual(col.type.length, 50)

    async def test_step5_without_nfc_card_id_keeps_null_default(self):
        biz = _make_business(nfc_card_id=None)
        db = MagicMock()
        db.query.return_value.filter.return_value.first.return_value = biz
        user = SimpleNamespace(id=1, plan="trial")

        await onboarding.step_5(
            theme="free",
            primary_color="#6C63FF",
            welcome_msg="Welcome!",
            variants="3 variants",
            language="English",
            nfc_card_id=None,
            logo=None,
            db=db,
            current_user=user,
        )
        self.assertIsNone(biz.nfc_card_id)
        db.commit.assert_called_once()

    async def test_step5_trims_valid_nfc_card_id_and_clears_whitespace(self):
        biz = _make_business()
        db = MagicMock()
        db.query.return_value.filter.return_value.first.return_value = biz
        user = SimpleNamespace(id=1, plan="premium")

        await onboarding.step_5(
            theme="premium",
            primary_color="#111111",
            welcome_msg="",
            variants="5 variants",
            language="English",
            nfc_card_id="  GLOW_Card-01  ",
            logo=None,
            db=db,
            current_user=user,
        )
        self.assertEqual(biz.nfc_card_id, "GLOW_Card-01")

        # 50-char boundary passes
        fifty_chars = "A1_-" * 12 + "XY"
        self.assertEqual(len(fifty_chars), 50)
        await onboarding.step_5(
            theme="premium",
            primary_color="#111111",
            welcome_msg="",
            variants="5 variants",
            language="English",
            nfc_card_id=fifty_chars,
            logo=None,
            db=db,
            current_user=user,
        )
        self.assertEqual(biz.nfc_card_id, fifty_chars)

        # Empty / whitespace clears to None
        await onboarding.step_5(
            theme="premium",
            primary_color="#111111",
            welcome_msg="",
            variants="5 variants",
            language="English",
            nfc_card_id="   ",
            logo=None,
            db=db,
            current_user=user,
        )
        self.assertIsNone(biz.nfc_card_id)

    async def test_step5_rejects_invalid_nfc_card_id_with_422(self):
        biz = _make_business()
        db = MagicMock()
        db.query.return_value.filter.return_value.first.return_value = biz
        user = SimpleNamespace(id=1, plan="premium")

        for bad_val in ("CARD 01", "card@123", "card/123", "card$!", "A" * 51):
            with self.assertRaises(HTTPException) as ctx:
                await onboarding.step_5(
                    theme="premium",
                    primary_color="#111111",
                    welcome_msg="",
                    variants="5 variants",
                    language="English",
                    nfc_card_id=bad_val,
                    logo=None,
                    db=db,
                    current_user=user,
                )
            self.assertEqual(ctx.exception.status_code, 422, msg=bad_val)
            self.assertIn("nfc card id", ctx.exception.detail.lower())

    def test_status_returns_nfc_card_id_and_public_qr_hides_it(self):
        # Mock SQLAlchemy-like columns via real Business column objects
        fake_row = _make_business(nfc_card_id="NFC_77")
        for col in models.Business.__table__.columns:
            if not hasattr(fake_row, col.name):
                setattr(fake_row, col.name, None)
        fake_row.__table__ = models.Business.__table__

        db = MagicMock()
        db.query.return_value.filter.return_value.first.side_effect = [fake_row, None]
        status_payload = onboarding.get_status(db=db, current_user=SimpleNamespace(id=1))
        self.assertEqual(status_payload["business"]["nfc_card_id"], "NFC_77")

        fake_qr = SimpleNamespace(business_id=10, is_active=True, slug="test-biz-123456")
        fake_owner = SimpleNamespace(id=1, plan="premium", trial_ends_at=None)
        db2 = MagicMock()
        db2.query.return_value.filter.return_value.first.side_effect = [fake_qr, fake_row, fake_owner]
        qr_payload = scan.get_qr_page_data("test-biz-123456", db=db2)
        self.assertNotIn("nfc_card_id", qr_payload)


if __name__ == "__main__":
    unittest.main()
