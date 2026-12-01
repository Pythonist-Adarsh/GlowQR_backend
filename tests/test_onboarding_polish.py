import os
import socket
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("GROQ_API_KEY", "test-mock-key")
BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from services import groq_service, maps_lookup, places_service  # noqa: E402
from routers import onboarding  # noqa: E402


def _mock_groq_response(payload_text: str):
    choice = SimpleNamespace(
        message=SimpleNamespace(content=payload_text),
        finish_reason="stop",
    )
    return SimpleNamespace(choices=[choice], usage=None)


def _public_dns(host, port, type=None):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.190.14", 443))]


class TestOnboardingPolishBackend(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        maps_lookup.reset_lookup_state()

    def test_maps_lookup_normalizes_website_to_scheme_and_host(self):
        self.assertEqual(
            maps_lookup._normalize_website_url("https://vernikaacademy.in/neet-batch?ref=maps#top"),
            "https://vernikaacademy.in",
        )
        self.assertEqual(
            maps_lookup._normalize_website_url("http://WWW.Example.com/contact/"),
            "http://www.example.com",
        )
        self.assertEqual(
            maps_lookup._normalize_website_url("vernikaacademy.in/about"),
            "https://vernikaacademy.in",
        )
        self.assertEqual(maps_lookup._normalize_website_url(""), "")
        self.assertEqual(maps_lookup._normalize_website_url("javascript:alert(1)"), "")

        details = {
            "id": "ChIJNormalizeWeb1",
            "displayName": {"text": "Vernika Academy"},
            "websiteUri": "https://vernikaacademy.in/courses/neet?utm_source=gmb",
            "primaryType": "school",
            "types": ["school"],
            "addressComponents": [],
        }
        with patch.object(places_service, "fetch_place_details", return_value=details):
            res = maps_lookup.lookup_business_from_maps(
                user_id=901,
                place_id="ChIJNormalizeWeb1",
                dns_resolver=_public_dns,
            )
        self.assertTrue(res["found"])
        self.assertEqual(res["website"], "https://vernikaacademy.in")

    async def test_complete_backfills_place_rating_when_zero_or_null(self):
        biz = SimpleNamespace(
            id=11,
            owner_id=1,
            name="Vernika Academy",
            google_review_url="https://search.google.com/local/writereview?placeid=ChIJPlace1",
            owner_email="owner@vernikaacademy.in",
            place_id="ChIJPlace1",
            google_rating=0.0,
            review_count=0,
            baseline_review_count=0,
            is_onboarded=False,
            onboarding_step=5,
        )
        qr = SimpleNamespace(id=5, slug="vernika-123456", label="Main QR", is_active=True, qr_image_url="https://cdn/qr.png")
        db = MagicMock()
        db.query.return_value.filter.return_value.first.side_effect = [biz, qr]
        user = SimpleNamespace(id=1)

        with patch.object(
            places_service,
            "fetch_place_details",
            return_value={"id": "ChIJPlace1", "rating": 4.8, "userRatingCount": 142},
        ) as mock_fetch, patch.object(onboarding, "send_qr_is_live"):
            resp = await onboarding.complete_onboarding(db=db, current_user=user)

        mock_fetch.assert_called_once_with("ChIJPlace1", fields=["id", "rating", "userRatingCount"])
        self.assertEqual(biz.google_rating, 4.8)
        self.assertEqual(biz.review_count, 142)
        self.assertEqual(biz.baseline_review_count, 142)
        self.assertTrue(resp["success"])

    async def test_complete_skips_when_no_place_id_or_already_populated_and_ignores_errors(self):
        # 1) No place_id -> skips
        biz_no_pid = SimpleNamespace(
            id=12, owner_id=1, name="No PID", google_review_url="https://g.page/r/1",
            owner_email="a@b.com", place_id="", google_rating=None, review_count=None,
            baseline_review_count=None, is_onboarded=False, onboarding_step=5,
        )
        qr = SimpleNamespace(id=6, slug="nopid-111", label="Main QR", is_active=True, qr_image_url="https://cdn/qr.png")
        db1 = MagicMock()
        db1.query.return_value.filter.return_value.first.side_effect = [biz_no_pid, qr]
        with patch.object(places_service, "fetch_place_details") as mock_fetch, \
             patch.object(onboarding, "send_qr_is_live"):
            await onboarding.complete_onboarding(db=db1, current_user=SimpleNamespace(id=1))
        mock_fetch.assert_not_called()

        # 2) Already has baseline_review_count / google_rating -> skips
        biz_existing = SimpleNamespace(
            id=13, owner_id=1, name="Has Data", google_review_url="https://g.page/r/2",
            owner_email="a@b.com", place_id="ChIJExists", google_rating=4.5, review_count=20,
            baseline_review_count=20, is_onboarded=False, onboarding_step=5,
        )
        db2 = MagicMock()
        db2.query.return_value.filter.return_value.first.side_effect = [biz_existing, qr]
        with patch.object(places_service, "fetch_place_details") as mock_fetch2, \
             patch.object(onboarding, "send_qr_is_live"):
            await onboarding.complete_onboarding(db=db2, current_user=SimpleNamespace(id=1))
        mock_fetch2.assert_not_called()

        # 3) Places error -> never raises
        biz_err = SimpleNamespace(
            id=14, owner_id=1, name="Err Biz", google_review_url="https://g.page/r/3",
            owner_email="a@b.com", place_id="ChIJErr", google_rating=0, review_count=0,
            baseline_review_count=None, is_onboarded=False, onboarding_step=5,
        )
        db3 = MagicMock()
        db3.query.return_value.filter.return_value.first.side_effect = [biz_err, qr]
        with patch.object(places_service, "fetch_place_details", side_effect=RuntimeError("API down")), \
             patch.object(onboarding, "send_qr_is_live"):
            resp3 = await onboarding.complete_onboarding(db=db3, current_user=SimpleNamespace(id=1))
        self.assertTrue(resp3["success"])
        self.assertTrue(biz_err.is_onboarded)

    async def test_selected_items_preserves_acronyms_and_mixed_case(self):
        captured = {}

        def fake_create(**kwargs):
            captured["user_prompt"] = kwargs["messages"][1]["content"]
            return _mock_groq_response(
                '["Great faculty for NEET and JEE preparation with regular doubt clearing.", '
                '"ITR aur GST filing kaafi smooth tha with clear guidance from staff.", '
                '"Maang Tikka aur Bridal Necklace collection looks very neat at this store.", '
                '"Doubt support for NEET batches is helpful and well structured here.", '
                '"Teachers explain JEE concepts clearly and follow a disciplined schedule."]'
            )

        items = ["  NEET ", "JEE", "ITR", "GST", "Maang Tikka", "bridal necklace"]
        with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_create), \
             patch.object(groq_service, "_log_ai_event"):
            await groq_service.generate_reviews(
                business_name="Vernika Academy",
                category="education",
                business_type="service",
                overall_rating=5,
                selected_items=items,
                plan="premium",
            )

        prompt = captured["user_prompt"]
        self.assertIn("NEET, JEE, ITR, GST, Maang Tikka", prompt)

        # Lowercase-only items get title-cased cleanly
        captured2 = {}

        def fake_create2(**kwargs):
            captured2["user_prompt"] = kwargs["messages"][1]["content"]
            return _mock_groq_response(
                '["Loved the Bridal Necklace craftsmanship and polite staff during our visit.", '
                '"Kundan Set aur Bridal Necklace designs kaafi ache hain yahan.", '
                '"Calm shopping atmosphere and clean display for Bridal Necklace choices."]'
            )

        with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_create2), \
             patch.object(groq_service, "_log_ai_event"):
            await groq_service.generate_reviews(
                business_name="House of Aadayein",
                category="Jewellery & Fashion Accessories",
                overall_rating=5,
                selected_items=["Maang Tikka", "Kundan Set", "bridal necklace"],
                plan="basic",
            )
        self.assertIn("Maang Tikka, Kundan Set, Bridal Necklace", captured2["user_prompt"])

    async def test_coaching_institute_prompt_has_no_wait_time_or_ten_minutes(self):
        # Run multiple seeds to verify none of _minor_issues_nonfood injects "wait time"
        for idx in range(10):
            captured = {}

            def fake_create(**kwargs):
                captured["user_prompt"] = kwargs["messages"][1]["content"]
                return _mock_groq_response(
                    '["Clear concepts and supportive teachers for NEET coaching in this batch.", '
                    '"NEET ka syllabus kaafi ache se cover kiya aur faculty helpful hai.", '
                    '"Regular tests and structured notes helped my NEET preparation a lot.", '
                    '"Doubt sessions ache lage aur study material NEET ke liye useful tha.", '
                    '"Good classroom environment and consistent test series for NEET students."]'
                )

            with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_create), \
                 patch.object(groq_service, "_log_ai_event"):
                await groq_service.generate_reviews(
                    business_name="Vernika Academy",
                    category="education",
                    business_type="service",
                    overall_rating=4,
                    selected_items=["NEET"],
                    plan="premium",
                    session_id=f"coach-{idx}",
                )

            prompt_lower = captured["user_prompt"].lower()
            self.assertNotIn("wait time", prompt_lower)
            self.assertNotIn("ten minutes", prompt_lower)
            self.assertNotIn("10 minutes", prompt_lower)
            self.assertNotIn("waiting time context", prompt_lower)

        # Food business still receives the 10-minute waiting time context
        captured_food = {}

        def fake_create_food(**kwargs):
            captured_food["user_prompt"] = kwargs["messages"][1]["content"]
            return _mock_groq_response(
                '["Fresh Paneer Tikka with warm service, though we waited around ten minutes.", '
                '"Paneer Tikka kaafi tasty tha aur staff polite tha dinner ke time.", '
                '"Good food quality overall and Paneer Tikka came out hot and crisp.", '
                '"Paneer Tikka pasand aaya, weekend rush thoda tha par service sahi thi.", '
                '"Nice family spot for Paneer Tikka with generous portions and clean tables."]'
            )

        with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_create_food), \
             patch.object(groq_service, "_log_ai_event"):
            await groq_service.generate_reviews(
                business_name="Spice Garden",
                category="restaurant",
                business_type="food",
                overall_rating=4,
                selected_items=["Paneer Tikka"],
                plan="premium",
            )
        self.assertIn("Waiting time context: around 10 minutes", captured_food["user_prompt"])


if __name__ == "__main__":
    unittest.main()
