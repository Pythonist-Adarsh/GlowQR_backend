import os
import socket
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("GROQ_API_KEY", "test-mock-key")
BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from services import groq_service, maps_lookup, places_service  # noqa: E402


def _mock_groq_response(payload_text: str):
    choice = SimpleNamespace(
        message=SimpleNamespace(content=payload_text),
        finish_reason="stop",
    )
    return SimpleNamespace(choices=[choice], usage=None)


class TestReviewQualityBackend(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        maps_lookup.reset_lookup_state()

    async def test_invented_specifics_coaching_mock_tests_labs_and_time_retried(self):
        # 1) Coaching review with "mock tests" or "practical labs" retries, clean review on retry 2 passes
        bad_mock_tests = (
            '["Great NEET coaching with regular mock tests and clear concepts.", '
            '"NEET preparation kaafi helpful rahi with supportive faculty.", '
            '"Structured teaching and regular doubt clearing for NEET students."]'
        )
        bad_labs = (
            '["Good NEET classes and practical labs for extra practice.", '
            '"NEET preparation kaafi helpful rahi with supportive faculty.", '
            '"Structured teaching and regular doubt clearing for NEET students."]'
        )
        clean_coaching = (
            '["Clear concepts and supportive teachers for our NEET batch.", '
            '"NEET ka syllabus kaafi ache se cover hua aur faculty helpful hai.", '
            '"Structured teaching and regular doubt clearing for NEET students."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=[_mock_groq_response(bad_mock_tests), _mock_groq_response(clean_coaching)],
        ) as mock_create, patch.object(groq_service, "_log_ai_event"):
            res = await groq_service.generate_reviews(
                business_name="Vernika Academy",
                category="education",
                business_type="service",
                overall_rating=5,
                selected_items=["NEET"],
                plan="basic",
            )
        self.assertEqual(mock_create.call_count, 2)
        self.assertEqual(len(res), 3)
        self.assertNotIn("mock tests", " ".join(res).lower())

        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=[_mock_groq_response(bad_labs), _mock_groq_response(clean_coaching)],
        ) as mock_labs, patch.object(groq_service, "_log_ai_event"):
            res_labs = await groq_service.generate_reviews(
                business_name="Vernika Academy",
                category="education",
                business_type="service",
                overall_rating=5,
                selected_items=["NEET"],
                plan="basic",
            )
        self.assertEqual(mock_labs.call_count, 2)
        self.assertNotIn("labs", " ".join(res_labs).lower())

    async def test_invented_specifics_jewellery_gold_chain_and_selected_item_override(self):
        bad_gold = (
            '["Loved the Bridal Set and shiny gold chain designs here.", '
            '"Bridal Set ka design aur staff behaviour kaafi accha tha.", '
            '"Polite staff helped us pick a lovely Bridal Set today."]'
        )
        # Rejected when selected_items does not include gold
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(bad_gold),
        ) as mock_bad, patch.object(groq_service, "_log_ai_event"), patch.object(
            groq_service, "get_fallback_review", side_effect=lambda *a, **k: "Fallback jewellery review"
        ):
            res_fallback = await groq_service.generate_reviews(
                business_name="Shine Store",
                category="jewellery",
                business_type="service",
                overall_rating=5,
                selected_items=["Bridal Set"],
                plan="basic",
            )
        self.assertEqual(mock_bad.call_count, 3)
        self.assertEqual(
            res_fallback,
            [
                "Fallback jewellery review",
                "Bridal Set ka design aur staff behaviour kaafi accha tha.",
                "Polite staff helped us pick a lovely Bridal Set today.",
            ],
        )

        # Allowed on first attempt when selected_items is "Gold Chain"
        allowed_gold = (
            '["Loved the Gold Chain collection and helpful staff at this store.", '
            '"Gold Chain ka finish aur design pasand aaya.", '
            '"Polite staff guided us well while picking a Gold Chain."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(allowed_gold),
        ) as mock_ok, patch.object(groq_service, "_log_ai_event"):
            res_ok = await groq_service.generate_reviews(
                business_name="Shine Store",
                category="jewellery",
                business_type="service",
                overall_rating=5,
                selected_items=["Gold Chain"],
                plan="basic",
            )
        mock_ok.assert_called_once()
        self.assertIn("Gold Chain", res_ok[0])

    async def test_invented_specifics_nonfood_mazedar_rejected_and_house_of_aadayein_passes(self):
        bad_mazedar = (
            '["Helpful teachers and clear explanation for NEET classes.", '
            '"NEET preparation kaafi mazedar aur smooth rahi yahan.", '
            '"Good faculty support and consistent NEET classes."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(bad_mazedar),
        ) as mock_mazedar, patch.object(groq_service, "_log_ai_event"), patch.object(
            groq_service, "get_fallback_review", side_effect=lambda *a, **k: "Fallback NEET review"
        ):
            res = await groq_service.generate_reviews(
                business_name="Vernika Academy",
                category="education",
                business_type="service",
                overall_rating=5,
                selected_items=["NEET"],
                plan="basic",
            )
        self.assertEqual(mock_mazedar.call_count, 3)
        self.assertEqual(
            res,
            [
                "Helpful teachers and clear explanation for NEET classes.",
                "Fallback NEET review",
                "Good faculty support and consistent NEET classes.",
            ],
        )

        # House of Aadayein exact variants pass on first try
        aadayein_reviews = (
            '["Stopped by after work, I was pleasantly surprised by the friendly staff who guided me through a wide range of Hand Bags.", '
            '"After seeing their designs online, maine ek stylish Hand Bag kharidi, jo perfectly matches my daily outfits.", '
            '"Warm staff and thoughtful collection of Hand Bags for everyday styling."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(aadayein_reviews),
        ) as mock_ho, patch.object(groq_service, "_log_ai_event"):
            res_ho = await groq_service.generate_reviews(
                business_name="House of Aadayein",
                category="Jewellery & Fashion Accessories",
                overall_rating=5,
                selected_items=["Hand Bags"],
                plan="basic",
            )
        mock_ho.assert_called_once()
        self.assertEqual(len(res_ho), 3)

    async def test_gender_neutral_hinglish_rule_and_validator(self):
        sys_low = groq_service.SYSTEM_PROMPT.lower()
        self.assertIn("gender-neutral", sys_low)
        self.assertIn("karungi", sys_low)
        self.assertIn("karunga", sys_low)
        self.assertIn("dobara nahi aana hoga", sys_low)

        bad_gendered = (
            '["Helpful staff and clear guidance for NEET prep.", '
            '"Agli baar bhi yahan zaroor aaungi NEET batch ke liye.", '
            '"Consistent classes and good atmosphere for NEET."]'
        )
        neutral_ok = (
            '["Helpful staff and clear guidance for NEET prep.", '
            '"NEET preparation ke liye dubara yahan aana pasand hoga.", '
            '"Consistent classes and good atmosphere for NEET."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=[_mock_groq_response(bad_gendered), _mock_groq_response(neutral_ok)],
        ) as mock_g, patch.object(groq_service, "_log_ai_event"):
            res = await groq_service.generate_reviews(
                business_name="Vernika Academy",
                category="education",
                business_type="service",
                overall_rating=5,
                selected_items=["NEET"],
                plan="basic",
            )
        self.assertEqual(mock_g.call_count, 2)
        self.assertNotIn("aaungi", " ".join(res).lower())

        # Exhausting all 3 retries with "chahunga" returns fallback
        bad_chahunga = (
            '["Staff response slow raha during NEET enquiry.", '
            '"Poor communication ki wajah se dobara nahi lena chahunga.", '
            '"Disorganised scheduling for NEET students."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(bad_chahunga),
        ) as mock_c, patch.object(groq_service, "_log_ai_event"), patch.object(
            groq_service, "get_fallback_review", side_effect=lambda *a, **k: "Fallback neutral review"
        ):
            res_fb = await groq_service.generate_reviews(
                business_name="Vernika Academy",
                category="education",
                business_type="service",
                overall_rating=2,
                selected_items=["NEET"],
                plan="basic",
            )
        self.assertEqual(mock_c.call_count, 3)
        self.assertEqual(
            res_fb,
            [
                "Staff response slow raha during NEET enquiry.",
                "Fallback neutral review",
                "Disorganised scheduling for NEET students.",
            ],
        )

    async def test_negative_review_scope_rule_in_1_and_2_star_absent_in_5_star(self):
        for rating in (1, 2):
            captured = {}

            def fake_neg(**kwargs):
                captured["user_prompt"] = kwargs["messages"][1]["content"]
                return _mock_groq_response(
                    '["Slow response and disorganised coordination during our Haircut visit.", '
                    '"Poor communication and staff attitude issue during Haircut appointment.", '
                    '"No follow-up from reception after our Haircut session."]'
                )

            with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_neg), \
                 patch.object(groq_service, "_log_ai_event"):
                await groq_service.generate_reviews(
                    business_name="Style Studio",
                    category="salon",
                    business_type="service",
                    overall_rating=rating,
                    selected_items=["Haircut"],
                    plan="basic",
                )
            p_low = captured["user_prompt"].lower()
            self.assertIn("generic service level only", p_low, msg=f"rating={rating}")
            self.assertIn("never include numbers or durations", p_low, msg=f"rating={rating}")
            self.assertIn("material/instructors/safety/hygiene", p_low, msg=f"rating={rating}")
            self.assertIn("legal or financial wrongdoing", p_low, msg=f"rating={rating}")

        captured5 = {}

        def fake_pos(**kwargs):
            captured5["user_prompt"] = kwargs["messages"][1]["content"]
            return _mock_groq_response(
                '["Great Haircut and warm staff behaviour at this salon.", '
                '"Haircut kaafi neat tha aur staff bhi helpful raha.", '
                '"Clean setup and calm atmosphere during our Haircut visit."]'
            )

        with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_pos), \
             patch.object(groq_service, "_log_ai_event"):
            await groq_service.generate_reviews(
                business_name="Style Studio",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="basic",
            )
        p5_low = captured5["user_prompt"].lower()
        self.assertNotIn("generic service level only", p5_low)
        self.assertNotIn("legal or financial wrongdoing", p5_low)

    def test_maps_lookup_primary_type_display_name_and_keyword_fallback(self):
        self.assertIn("primaryTypeDisplayName", maps_lookup.LOOKUP_PLACE_FIELDS)

        def _public_dns(host, port, type=None):
            return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.190.14", 443))]

        # 1) "Coaching center" in primaryTypeDisplayName when primaryType yields 'other' -> education
        coaching_details = {
            "id": "ChIJCoach1",
            "displayName": {"text": "Vernika Study Point"},
            "primaryType": "educational_institution",
            "primaryTypeDisplayName": {"text": "Coaching center", "languageCode": "en"},
            "types": ["point_of_interest"],
            "addressComponents": [],
        }
        with patch.object(places_service, "fetch_place_details", return_value=coaching_details):
            res = maps_lookup.lookup_business_from_maps(
                user_id=701,
                place_id="ChIJCoach1",
                dns_resolver=_public_dns,
            )
        self.assertTrue(res["found"])
        self.assertEqual(res["category"], "education")
        self.assertEqual(res["suggested_business_type"], "service")

        # 2) displayName fallbacks across service categories (and dental before clinic)
        cases = [
            ("Smile Dental Studio", "dental clinic"),
            ("City Care Hospital", "doctor clinic"),
            ("Glamour Parlour", "salon"),
            ("Iron Yoga Studio", "gym"),
            ("Grand Palace Resort", "hotel"),
            ("Kundan Jewels", "jewellery"),
            ("Sharma Chartered Accountants", "tax / ca firm"),
            ("Prime Realty Advisory", "real_estate"),
            ("Fresh Kirana Mart", "grocery/general retail"),
            ("Smart Salon", "salon"),
            ("Martin Tailors", "other"),
            ("Taxi Service", "other"),
            ("Taxcare Lucknow", "tax / ca firm"),
            ("Apex Math Class", "education"),
            ("Classic Tailors", "other"),
        ]
        for idx, (biz_name, expected_cat) in enumerate(cases):
            details = {
                "id": f"ChIJKw{idx}",
                "displayName": {"text": biz_name},
                "primaryType": "establishment",
                "types": ["establishment"],
                "addressComponents": [],
            }
            with patch.object(places_service, "fetch_place_details", return_value=details):
                r = maps_lookup.lookup_business_from_maps(
                    user_id=702 + idx,
                    place_id=f"ChIJKw{idx}",
                    dns_resolver=_public_dns,
                )
            self.assertEqual(r["category"], expected_cat, msg=biz_name)

        # 3) Existing direct Places type match is NOT overridden by keywords
        direct_cafe = {
            "id": "ChIJCafeDirect",
            "displayName": {"text": "Academy Coffee Roasters"},
            "primaryType": "cafe",
            "types": ["cafe"],
            "addressComponents": [],
        }
        with patch.object(places_service, "fetch_place_details", return_value=direct_cafe):
            r_cafe = maps_lookup.lookup_business_from_maps(
                user_id=750,
                place_id="ChIJCafeDirect",
                dns_resolver=_public_dns,
            )
        self.assertEqual(r_cafe["category"], "cafe")

    async def test_per_variant_partial_regeneration_and_no_duplicates(self):
        # 1) 1 bad of 5 variants keeps the 4 clean originals and asks for ONLY 1 replacement
        prompts_seen = []
        attempt1_five = (
            '["Original clean NEET review one from student.", '
            '"Agli baar bhi yahan zaroor aaungi NEET batch ke liye.", '
            '"Original clean NEET review three with great clarity.", '
            '"NEET preparation kaafi smooth rahi aur teachers supportive hain.", '
            '"Original clean NEET review five from happy parent."]'
        )
        replacement_one = '["Replaced second slot NEET review without gendered ending."]'

        def fake_partial(**kwargs):
            prompts_seen.append(kwargs["messages"][1]["content"])
            if len(prompts_seen) == 1:
                return _mock_groq_response(attempt1_five)
            return _mock_groq_response(replacement_one)

        with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_partial), \
             patch.object(groq_service, "_log_ai_event"):
            res = await groq_service.generate_reviews(
                business_name="Vernika Academy",
                category="education",
                business_type="service",
                overall_rating=5,
                selected_items=["NEET"],
                plan="premium",
            )
        self.assertEqual(len(prompts_seen), 2)
        self.assertIn("only 1 new replacement", prompts_seen[1].lower())
        self.assertIn("Original clean NEET review one from student.", res)
        self.assertIn("Original clean NEET review three with great clarity.", res)
        self.assertIn("NEET preparation kaafi smooth rahi aur teachers supportive hain.", res)
        self.assertIn("Original clean NEET review five from happy parent.", res)
        self.assertIn("Replaced second slot NEET review without gendered ending.", res)
        self.assertEqual(len(res), 5)
        self.assertEqual(len(set(res)), 5)

        # 2) If that 1 bad slot keeps failing across 2 extra attempts, ONLY that 1 slot uses fallback
        attempt1_one_bad_mock = (
            '["Original one for NEET coaching here.", '
            '"NEET ka syllabus kaafi accha tha.", '
            '"Original three with mock tests invention.", '
            '"NEET classes kaafi organized rahi yahan.", '
            '"Original five for NEET preparation."]'
        )
        still_bad = '["Still inventing mock tests on retry."]'
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=[
                _mock_groq_response(attempt1_one_bad_mock),
                _mock_groq_response(still_bad),
                _mock_groq_response(still_bad),
            ],
        ) as mock_p3, patch.object(groq_service, "_log_ai_event"):
            res_partial_fb = await groq_service.generate_reviews(
                business_name="Vernika Academy",
                category="education",
                business_type="service",
                overall_rating=5,
                selected_items=["NEET"],
                plan="premium",
            )
        self.assertEqual(mock_p3.call_count, 3)
        self.assertEqual(len(res_partial_fb), 5)
        self.assertEqual(len(set(res_partial_fb)), 5)
        self.assertEqual(res_partial_fb[0], "Original one for NEET coaching here.")
        self.assertEqual(res_partial_fb[1], "NEET ka syllabus kaafi accha tha.")
        self.assertEqual(res_partial_fb[3], "NEET classes kaafi organized rahi yahan.")
        self.assertEqual(res_partial_fb[4], "Original five for NEET preparation.")
        self.assertNotIn("mock tests", res_partial_fb[2].lower())

        # 3) All 5 bad on all 3 attempts still returns 5 valid non-duplicate items
        all_bad_five = (
            '["Invented mock tests one.", '
            '"Invented mock tests two.", '
            '"Invented mock tests three.", '
            '"Invented mock tests four.", '
            '"Invented mock tests five."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(all_bad_five),
        ) as mock_all_bad, patch.object(groq_service, "_log_ai_event"):
            res_all_fb = await groq_service.generate_reviews(
                business_name="Vernika Academy",
                category="education",
                business_type="service",
                overall_rating=5,
                selected_items=["NEET"],
                plan="premium",
            )
        self.assertEqual(mock_all_bad.call_count, 3)
        self.assertEqual(len(res_all_fb), 5)
        self.assertEqual(len(set(res_all_fb)), 5)

    async def test_jewellery_retail_hard_vs_soft_split(self):
        # Soft hits ("lightweight design", "handcrafted") pass on 1 call and never reject
        soft_only = (
            '["Loved the lightweight design of this Hand Bag at the store.", '
            '"Each handcrafted piece looks elegant for daily styling.", '
            '"Warm staff helped us browse the Hand Bag collection."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(soft_only),
        ) as mock_soft, patch.object(groq_service, "_log_ai_event"):
            res_soft = await groq_service.generate_reviews(
                business_name="House of Aadayein",
                category="Jewellery & Fashion Accessories",
                overall_rating=5,
                selected_items=["Hand Bag"],
                plan="basic",
            )
        mock_soft.assert_called_once()
        self.assertEqual(len(res_soft), 3)
        self.assertIn("lightweight design", res_soft[0].lower())
        self.assertIn("handcrafted", res_soft[1].lower())

        # Hard words ("metallic trim" and "gold chain") are rejected unless in selected_items
        hard_attempt = (
            '["Sleek Clutch with shiny metallic trim at this store.", '
            '"Also saw a classic gold chain near the Clutch counter.", '
            '"Helpful staff and neat Clutch display at the store."]'
        )
        clean_replacements = (
            '["Sleek Clutch with neat stitching and modern look at this store.", '
            '"Pretty Clutch finish and warm service at the counter."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=[_mock_groq_response(hard_attempt), _mock_groq_response(clean_replacements)],
        ) as mock_hard, patch.object(groq_service, "_log_ai_event"):
            res_hard = await groq_service.generate_reviews(
                business_name="Shine Store",
                category="jewellery",
                business_type="service",
                overall_rating=5,
                selected_items=["Clutch"],
                plan="basic",
            )
        self.assertEqual(mock_hard.call_count, 2)
        joined_hard = " ".join(res_hard).lower()
        self.assertNotIn("metallic trim", joined_hard)
        self.assertNotIn("gold chain", joined_hard)
        self.assertIn("Helpful staff and neat Clutch display at the store.", res_hard)

        # Gold allowed when selected_items contains "Gold Chain"
        allowed_gold_pair = (
            '["Lovely Gold Chain designs and attentive service at the store.", '
            '"Gold Chain craftsmanship and staff behaviour impressed us.", '
            '"Clean display and warm guidance while picking a Gold Chain."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(allowed_gold_pair),
        ) as mock_gold_ok, patch.object(groq_service, "_log_ai_event"):
            res_gold_ok = await groq_service.generate_reviews(
                business_name="Shine Store",
                category="jewellery",
                business_type="service",
                overall_rating=5,
                selected_items=["Gold Chain"],
                plan="basic",
            )
        mock_gold_ok.assert_called_once()
        self.assertIn("gold chain", res_gold_ok[0].lower())

    async def test_summary_log_line_once_per_call_and_privacy_safe(self):
        import io
        from contextlib import redirect_stdout

        attempt1 = (
            '["Loved the lightweight design of this Tote Bag.", '
            '"Sleek gold chain Tote Bag with bright finish.", '
            '"Each handcrafted Tote Bag looked neat at the store."]'
        )
        attempt_bad_retry = '["Still includes gold chain on retry."]'
        buf = io.StringIO()
        with redirect_stdout(buf), patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=[
                _mock_groq_response(attempt1),
                _mock_groq_response(attempt_bad_retry),
                _mock_groq_response(attempt_bad_retry),
            ],
        ), patch.object(groq_service, "_log_ai_event"):
            await groq_service.generate_reviews(
                business_name="Confidential Jewel Mart",
                category="Jewellery & Fashion Accessories",
                overall_rating=4,
                selected_items=["Tote Bag"],
                plan="basic",
            )

        summary_lines = [ln for ln in buf.getvalue().splitlines() if ln.startswith("[REVIEW_SUMMARY]")]
        self.assertEqual(len(summary_lines), 1)
        line = summary_lines[0]
        self.assertIn("category=Jewellery & Fashion Accessories", line)
        self.assertIn("overall_rating=4", line)
        self.assertIn("attempts=3", line)
        self.assertIn("rejected_variant_count=3", line)
        self.assertIn("fallback_used_count=1", line)
        self.assertIn("soft_hits=2", line)
        self.assertNotIn("Confidential Jewel Mart", line)
        self.assertNotIn("Tote Bag", line)
        self.assertNotIn("lightweight", line)


if __name__ == "__main__":
    unittest.main()
