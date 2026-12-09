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

        # Food business receives the non-numeric busy-counter waiting time context (never "10 minutes")
        captured_food = {}

        def fake_create_food(**kwargs):
            captured_food["user_prompt"] = kwargs["messages"][1]["content"]
            return _mock_groq_response(
                '["Fresh Paneer Tikka with polite service, though the counter was slightly busy.", '
                '"Paneer Tikka kaafi tasty tha aur service bhi bahut badhiya hai.", '
                '"Good food quality overall and Paneer Tikka came out hot and crisp."]'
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
        self.assertIn("Waiting time context: a slightly busy counter and short wait", captured_food["user_prompt"])
        self.assertNotIn("10 minutes", captured_food["user_prompt"].lower())

    async def test_food_retry_filter_category_aware_hotel_spa_and_salon(self):
        # 1) Hotel allows breakfast / food / dining / taste words
        hotel_reviews = (
            '["Loved the generous breakfast spread, clean rooms, and attentive reception staff during our calm overnight stay at this welcoming city hotel property.", '
            '"Morning breakfast ka taste aur dining service yahan par kaafi acchi thi, aur poora room stay aur check-in process bhi kaafi neat aur smooth laga.", '
            '"Spacious clean rooms, polite housekeeping, and attentive food service throughout our entire comfortable stay kept everything completely effortless from arrival until check-out."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(hotel_reviews),
        ) as mock_hotel, patch.object(groq_service, "_log_ai_event"):
            res_hotel = await groq_service.generate_reviews(
                business_name="Grand Stay",
                category="hotel",
                business_type="service",
                overall_rating=5,
                selected_items=[],
                plan="basic",
            )
        mock_hotel.assert_called_once()
        self.assertEqual(len(res_hotel), 3)
        self.assertIn("breakfast", res_hotel[0].lower())

        # 2) Salon mentioning "food" is rejected and retries
        salon_bad = (
            '["Great Haircut and food options nearby.", '
            '"Haircut aur food dono theek the yahan.", '
            '"Clean salon and nice food service during Haircut."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(salon_bad),
        ) as mock_salon, patch.object(groq_service, "_log_ai_event"), patch.object(
            groq_service, "get_fallback_review", side_effect=lambda *a, **k: "Fallback Haircut review"
        ):
            res_salon = await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="basic",
            )
        self.assertEqual(mock_salon.call_count, 3)
        self.assertTrue(all("food" not in r.lower() for r in res_salon))

        # 3) Spa mentioning "ambience" passes without retry
        spa_reviews = (
            '["Calm ambience, soothing lighting, and a relaxing massage session at this welcoming spa left me feeling genuinely refreshed after a demanding schedule.", '
            '"Yahan ka ambience aur aroma treatment sach mein kaafi soothing raha, aur poore staff team ne bahut polite, patient, aur calm support diya.", '
            '"Friendly therapists, tidy treatment rooms, and refreshing wellness care made the entire spa visit feel unhurried, peaceful, and deeply comfortable right from arrival."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(spa_reviews),
        ) as mock_spa, patch.object(groq_service, "_log_ai_event"):
            res_spa = await groq_service.generate_reviews(
                business_name="Serene Spa",
                category="spa",
                business_type="service",
                overall_rating=5,
                selected_items=[],
                plan="basic",
            )
        mock_spa.assert_called_once()
        self.assertIn("ambience", res_spa[0].lower())

    def test_system_prompt_contains_hinglish_repetition_and_tone_rules(self):
        sys_lower = groq_service.SYSTEM_PROMPT.lower()
        self.assertIn("thoda thoda", sys_lower)
        self.assertIn("back-to-back repeated", sys_lower)
        self.assertIn("non-restaurant", sys_lower)
        self.assertIn("maza aaya", sys_lower)

    async def test_five_star_prompt_has_no_imperfection_or_negative_while_four_star_does(self):
        # 5-star coaching institute (both premium and basic) must have zero imperfection/negative/queue/wait/slightly
        for plan in ("premium", "basic"):
            for i in range(6):
                captured = {}

                def fake_create(**kwargs):
                    captured["user_prompt"] = kwargs["messages"][1]["content"]
                    return _mock_groq_response(
                        '["Clear teaching for NEET batch with helpful faculty.", '
                        '"NEET syllabus kaafi structured way mein cover hua hai.", '
                        '"Supportive teachers and regular guidance for NEET prep.", '
                        '"Concepts clearly explain kiye jate hain NEET classes mein.", '
                        '"Great learning atmosphere for NEET preparation in city."]'
                    )

                with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_create), \
                     patch.object(groq_service, "_log_ai_event"):
                    await groq_service.generate_reviews(
                        business_name="Vernika Academy",
                        category="education",
                        business_type="service",
                        overall_rating=5,
                        selected_items=["NEET"],
                        plan=plan,
                        session_id=f"five-{plan}-{i}",
                    )
                p_low = captured["user_prompt"].lower()
                self.assertNotIn("imperfection", p_low)
                self.assertNotIn("seed 3", p_low)
                self.assertNotIn("queue", p_low)
                self.assertNotIn("wait", p_low)
                self.assertNotIn("slightly more", p_low)
                self.assertNotIn("slightly long", p_low)
                self.assertNotIn("longer than", p_low)
                self.assertNotIn("hassle", p_low)
                self.assertNotIn("disappointed", p_low)

        # 5-star restaurant also has no imperfection/waiting-time line
        captured_food5 = {}

        def fake_food5(**kwargs):
            captured_food5["user_prompt"] = kwargs["messages"][1]["content"]
            return _mock_groq_response(
                '["Fresh Paneer Tikka and warm hospitality at this restaurant.", '
                '"Paneer Tikka kaafi tasty tha aur service bhi smooth thi.", '
                '"Clean seating, prompt service, and delicious Paneer Tikka.", '
                '"Paneer Tikka pasand aaya, family visit kaafi enjoyable raha.", '
                '"Great restaurant for Paneer Tikka with polite and attentive staff."]'
            )

        with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_food5), \
             patch.object(groq_service, "_log_ai_event"):
            await groq_service.generate_reviews(
                business_name="Spice Garden",
                category="restaurant",
                business_type="food",
                overall_rating=5,
                selected_items=["Paneer Tikka"],
                plan="premium",
            )
        p_food5 = captured_food5["user_prompt"].lower()
        self.assertNotIn("imperfection", p_food5)
        self.assertNotIn("seed 3", p_food5)
        self.assertNotIn("waiting time context", p_food5)

        # 4-star prompt includes minor imperfection instruction and Seed 3
        captured_4 = {}

        def fake_four(**kwargs):
            captured_4["user_prompt"] = kwargs["messages"][1]["content"]
            return _mock_groq_response(
                '["Fresh Paneer Tikka and warm hospitality at this restaurant.", '
                '"Paneer Tikka kaafi tasty tha aur service bhi smooth thi.", '
                '"Clean seating, prompt service, and delicious Paneer Tikka.", '
                '"Paneer Tikka pasand aaya, slightly busy evening par sahi tha.", '
                '"Great restaurant for Paneer Tikka with polite and attentive staff."]'
            )

        with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_four), \
             patch.object(groq_service, "_log_ai_event"):
            await groq_service.generate_reviews(
                business_name="Spice Garden",
                category="restaurant",
                business_type="food",
                overall_rating=4,
                selected_items=["Paneer Tikka"],
                plan="premium",
            )
        p_four = captured_4["user_prompt"].lower()
        self.assertIn("minor imperfection", p_four)
        self.assertIn("seed 3", p_four)

    async def test_factual_grounding_rule_and_house_of_aadayein_unchanged(self):
        captured = {}

        def fake_create(**kwargs):
            captured["system_prompt"] = kwargs["messages"][0]["content"]
            captured["user_prompt"] = kwargs["messages"][1]["content"]
            return _mock_groq_response(
                '["Loved the Bridal Set designs and polite staff at this store.", '
                '"Bridal Set ka collection aur craftsmanship kaafi acchi thi.", '
                '"Clean store and helpful guidance when selecting our Bridal Set."]'
            )

        with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_create), \
             patch.object(groq_service, "_log_ai_event"):
            result = await groq_service.generate_reviews(
                business_name="House of Aadayein",
                category="Jewellery & Fashion Accessories",
                overall_rating=5,
                selected_items=["Bridal Set"],
                plan="basic",
                city="Lucknow",
                return_debug=True,
            )

        sys_low = captured["system_prompt"].lower()
        self.assertIn("use only supplied facts", sys_low)
        for forbidden_item in (
            "mock tests",
            "homework",
            "fee structure",
            "scholarships",
            "rankings",
            "results",
            "discounts",
            "staff names",
            "prices",
            "years of experience",
        ):
            self.assertIn(forbidden_item, sys_low)

        # House of Aadayein prompt path unchanged: place_word='store', jewellery avoid_words preserved
        self.assertEqual(result["place_word"], "store")
        self.assertIn('place_word = "store"', captured["user_prompt"])
        self.assertIn("Bridal Set", captured["user_prompt"])
        self.assertIn("jewellery collection", groq_service.CATEGORY_LANGUAGE_MAP["bridal & festive jewellery"]["experience_words"])


if __name__ == "__main__":
    unittest.main()
