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
        groq_service._reset_primary_circuit_breaker()

    async def test_invented_specifics_coaching_mock_tests_labs_and_time_retried(self):
        # 1) Coaching review with "mock tests" or "practical labs" retries, clean review on retry 2 passes
        bad_mock_tests = (
            '["Great NEET coaching with regular mock tests, patient doubt clearing, supportive faculty members, and steady classroom guidance every single session at this academy.", '
            '"NEET preparation yahan par kaafi helpful rahi aur poore faculty team ki guidance bhi sach mein kaafi acchi, clear, aur supportive hai.", '
            '"Structured teaching methods, calm classroom pacing, and regular doubt clearing for NEET students made the entire study schedule feel smooth and organized."]'
        )
        bad_labs = (
            '["Good NEET classes and practical labs for extra practice alongside patient mentoring, steady faculty feedback, and organized classroom scheduling throughout the batch.", '
            '"NEET preparation yahan par kaafi helpful rahi aur poore faculty team ki guidance bhi sach mein kaafi acchi, clear, aur supportive hai.", '
            '"Structured teaching methods, calm classroom pacing, and regular doubt clearing for NEET students made the entire study schedule feel smooth and organized."]'
        )
        clean_coaching = (
            '["Clear concepts, patient explanations, and supportive teachers for our NEET batch made difficult topics feel straightforward from the very first class at this institute.", '
            '"NEET ka syllabus yahan par kaafi ache se cover hua aur poore faculty members ka support aur guidance sach mein kaafi helpful hai.", '
            '"Structured teaching methods, calm classroom pacing, and regular doubt clearing for NEET students made the entire study schedule feel smooth and organized."]'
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
            '["Loved the Bridal Set and shiny gold chain designs here, along with patient guidance, tidy counter layout, and calm help from staff members.", '
            '"Bridal Set ka design aur poore staff team ka behaviour yahan par sach mein kaafi accha tha, aur unhone har detail aaram se dikhayi.", '
            '"Polite staff helped us pick a lovely Bridal Set today with unhurried attention, clear styling suggestions, and welcoming support across the whole store."]'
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
                "Bridal Set ka design aur poore staff team ka behaviour yahan par sach mein kaafi accha tha, aur unhone har detail aaram se dikhayi.",
                "Polite staff helped us pick a lovely Bridal Set today with unhurried attention, clear styling suggestions, and welcoming support across the whole store.",
            ],
        )

        # Allowed on first attempt when selected_items is "Gold Chain"
        allowed_gold = (
            '["Loved the Gold Chain collection and helpful staff at this store, who explained each piece clearly and gave us plenty of time to compare.", '
            '"Gold Chain ka finish aur poora design kaafi pasand aaya, aur yahan ke staff ka calm guidance poore visit ko kaafi easy banata hai.", '
            '"Polite staff guided us well while picking a Gold Chain, keeping the counter organized and answering practical questions without any rush or pressure."]'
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
            '["Helpful teachers and clear explanation for NEET classes kept doubts sorted early while maintaining calm pacing and steady support for every student present.", '
            '"NEET preparation yahan par kaafi mazedar aur smooth rahi, aur poore faculty team ne bhi har concept ko bahut ache se support kiya.", '
            '"Good faculty support and consistent NEET classes helped everyone stay focused, follow structured explanations comfortably, and review tough topics without confusion in class."]'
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
                "Helpful teachers and clear explanation for NEET classes kept doubts sorted early while maintaining calm pacing and steady support for every student present.",
                "Fallback NEET review",
                "Good faculty support and consistent NEET classes helped everyone stay focused, follow structured explanations comfortably, and review tough topics without confusion in class.",
            ],
        )

        # House of Aadayein exact variants pass on first try
        aadayein_reviews = (
            '["Stopped by, and the friendly staff guided me through a wide range of Hand Bags with patient care and clean styling displays across the counter.", '
            '"Inki designs kaafi achhi hain aur maine ek stylish Hand Bag bhi kharidi, jo daily outfits ke saath kaafi nicely match karti hai.", '
            '"Warm staff and thoughtful collection of Hand Bags for everyday styling made browsing comfortable, relaxed, and easy without feeling pressured at the desk."]'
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
            '["Helpful staff and clear guidance for NEET prep ensured every basic question received an accurate answer without rushing through the admission desk.", '
            '"Agli baar bhi yahan zaroor aaungi NEET batch ke liye kyunki faculty ka support, clear explanation, aur study planning sach mein kaafi accha hai.", '
            '"Consistent classes and good atmosphere for NEET kept our daily study routine steady with attentive teachers and organized communication from the front office."]'
        )
        neutral_ok = (
            '["Helpful staff and clear guidance for NEET prep ensured every basic question received an accurate answer without rushing through the admission desk.", '
            '"NEET preparation ke liye dubara yahan aana pasand hoga kyunki yahan ke teachers ka guidance aur support kaafi accha aur reliable hai.", '
            '"Consistent classes and good atmosphere for NEET kept our daily study routine steady with attentive teachers and organized communication from the front office."]'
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
            '["Staff response stayed slow during NEET enquiry, and poor follow-through at the front desk left simple scheduling questions unresolved despite asking politely.", '
            '"Poor communication ki wajah se dobara yahan admission nahi lena chahunga kyunki front desk staff ki responsiveness aur overall coordination kaafi weak laga.", '
            '"Disorganised scheduling for NEET students caused avoidable confusion at arrival while counter updates remained completely vague, slow, and unhelpful across the entire inquiry."]'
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
                "Staff response stayed slow during NEET enquiry, and poor follow-through at the front desk left simple scheduling questions unresolved despite asking politely.",
                "Fallback neutral review",
                "Disorganised scheduling for NEET students caused avoidable confusion at arrival while counter updates remained completely vague, slow, and unhelpful across the entire inquiry.",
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
        # 1) 1 bad of 3 variants keeps the 2 clean originals and asks for ONLY 1 replacement
        prompts_seen = []
        attempt1_three = (
            '["Original clean NEET review one from student who appreciated clear concept notes, patient doubt resolution, and calm classroom pacing throughout the coaching batch.", '
            '"Agli baar bhi yahan zaroor aaungi NEET batch ke liye kyunki faculty ka support aur study planning sach mein kaafi accha raha.", '
            '"Original clean NEET review three with great clarity, organized doubt support, and attentive teachers who explained tough exam concepts patiently during class."]'
        )
        replacement_one = '["NEET preparation ke liye dubara yahan aana pasand hoga kyunki faculty ki guidance, study clarity, aur regular support kaafi accha aur reliable hai."]'

        def fake_partial(**kwargs):
            prompts_seen.append(kwargs["messages"][1]["content"])
            if len(prompts_seen) == 1:
                return _mock_groq_response(attempt1_three)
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
        self.assertIn("Original clean NEET review one from student", res[0])
        self.assertIn("Original clean NEET review three with great clarity", res[2])
        self.assertIn("NEET preparation ke liye dubara yahan aana pasand hoga", res[1])
        self.assertEqual(len(res), 3)
        self.assertEqual(len(set(res)), 3)

        # 2) If that 1 bad slot keeps failing across 2 extra attempts, ONLY that 1 slot uses fallback
        attempt1_one_bad_mock = (
            '["Original one for NEET coaching here offered steady classroom structure, responsive teachers, patient explanations, and transparent guidance on every topic covered this term.", '
            '"NEET ka syllabus aur notes yahan par kaafi accha tha, aur poore faculty team ne bhi har concept ko bahut aaram se samjhaaya.", '
            '"Original three with mock tests invention plus extra practice worksheets that were never mentioned anywhere in the selected coaching services list here."]'
        )
        still_bad = '["Still inventing mock tests on retry alongside unverified practice sheets, weekly rankings, and extra coaching promises for this entire batch."]'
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
        self.assertEqual(len(res_partial_fb), 3)
        self.assertEqual(len(set(res_partial_fb)), 3)
        self.assertEqual(
            res_partial_fb[0],
            "Original one for NEET coaching here offered steady classroom structure, responsive teachers, patient explanations, and transparent guidance on every topic covered this term.",
        )
        self.assertEqual(
            res_partial_fb[1],
            "NEET ka syllabus aur notes yahan par kaafi accha tha, aur poore faculty team ne bhi har concept ko bahut aaram se samjhaaya.",
        )
        self.assertNotIn("mock tests", res_partial_fb[2].lower())

        # 3) All 3 bad on all 3 attempts still returns 3 valid non-duplicate items
        all_bad_three = (
            '["Invented mock tests one.", '
            '"Invented mock tests two.", '
            '"Invented mock tests three."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(all_bad_three),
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
        self.assertEqual(len(res_all_fb), 3)
        self.assertEqual(len(set(res_all_fb)), 3)

    async def test_jewellery_retail_hard_vs_soft_split(self):
        # Soft hits ("lightweight design", "handcrafted") pass on 1 call and never reject
        soft_only = (
            '["Loved the lightweight design of this Hand Bag at the store, backed by attentive counter staff and tidy shelf presentation across every section.", '
            '"Har handcrafted piece yahan par kaafi pretty aur badhiya hai daily styling ke liye, aur team ne bhi aaram se options dikhaye.", '
            '"Warm staff helped us browse the Hand Bag collection calmly while giving practical styling advice without any unnecessary sales push at the desk."]'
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
            '["Sleek Clutch with shiny metallic trim at this store caught my eye immediately while polite staff kept the display neat and well organized.", '
            '"Yahan par bhi gold chain aur Clutch counter kaafi accha tha, aur poore team ne har design kaafi patience ke saath dikhaya.", '
            '"Helpful staff and neat Clutch display at the store made comparing everyday styles completely comfortable, clear, and unhurried from arrival to final billing."]'
        )
        clean_replacements = (
            '["Sleek Clutch with neat stitching and modern look at this store stood out right away with calm support from the counter team.", '
            '"Clutch ka finish aur warm service yahan par kaafi badhiya hai, aur team har question ka clear jawab deti hai bina rush kiye."]'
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
        self.assertIn(
            "Helpful staff and neat Clutch display at the store made comparing everyday styles completely comfortable, clear, and unhurried from arrival to final billing.",
            res_hard,
        )

        # Gold allowed when selected_items contains "Gold Chain"
        allowed_gold_pair = (
            '["Lovely Gold Chain designs and attentive service at the store made comparing different styles genuinely straightforward without any hurry or counter confusion.", '
            '"Yahan Gold Chain ka design aur staff behaviour sach mein kaafi badhiya hai, aur unhone har piece ko kaafi patience ke saath dikhaya.", '
            '"Clean display and warm guidance while picking a Gold Chain helped keep the entire visit organized, polite, and pleasant at every step."]'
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
            '["Loved the lightweight design of this Tote Bag along with calm assistance from staff members who kept the browsing desk well organized.", '
            '"Sleek gold chain Tote Bag with bright finish aur yahan par counter ka support aur explanation bhi sach mein kaafi helpful aur clear tha.", '
            '"Each handcrafted Tote Bag looked neat at the store, and courteous team members helped answer practical questions patiently right until smooth final checkout."]'
        )
        attempt_bad_retry = '["Still includes gold chain on retry while keeping friendly counter guidance, clean organized shelf display, and smooth checkout assistance at the store."]'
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

    async def test_invented_nonfood_words_project_realworld_handson_marks(self):
        # Negative 1: "projects" and "hands-on" rejected on education when not in selected_items
        bad_edu = (
            '["Good NEET coaching with real-world examples and projects here, alongside calm classroom pacing and patient daily support from instructors during student doubt resolution.", '
            '"NEET preparation ke liye hands-on guidance yahan par kaafi helpful tha, aur teachers ne har student ko bahut acha aur regular practice support diya.", '
            '"Supportive teachers and structured NEET classes for students kept every session focused, clearly organized, and genuinely straightforward to follow right from day one."]'
        )
        clean_edu = (
            '["Clear concepts and supportive teachers for NEET coaching here helped build confidence steadily across every tough topic without rushing through key fundamentals today.", '
            '"NEET preparation yahan par kaafi smooth raha aur teachers kaafi helpful hain, jo har tricky topic ko step by step samjhate hain."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=[_mock_groq_response(bad_edu), _mock_groq_response(clean_edu)],
        ) as mock_edu, patch.object(groq_service, "_log_ai_event"):
            res_edu = await groq_service.generate_reviews(
                business_name="Vernika Academy",
                category="education",
                business_type="service",
                overall_rating=5,
                selected_items=["NEET"],
                plan="basic",
            )
        self.assertEqual(mock_edu.call_count, 2)
        joined = " ".join(res_edu).lower()
        self.assertNotIn("projects", joined)
        self.assertNotIn("hands-on", joined)

        # Negative 2: "marks" and "project" rejected on other non-food (e.g. tax / ca firm)
        bad_marks = (
            '["Clear GST Filing support and high marks for professionalism made our entire compliance discussion orderly, calm, and simple from start to finish.", '
            '"Clean GST Filing project handling aur smooth documentation raha yahan par, aur team ne har filing step ko bahut ache se samjhaaya.", '
            '"Reliable GST Filing guidance and polite staff throughout ensured every compliance question received thoughtful, accurate answers without any needless counter delays at all."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(bad_marks),
        ) as mock_marks, patch.object(groq_service, "_log_ai_event") as mock_log:
            res_marks = await groq_service.generate_reviews(
                business_name="Apex Tax Consultants",
                category="tax / ca firm",
                business_type="service",
                overall_rating=5,
                selected_items=["GST Filing"],
                plan="basic",
            )
        self.assertEqual(mock_marks.call_count, 3)
        self.assertEqual(mock_log.call_args.args[2], "fallback")
        self.assertIn("nonfood_invented_specifics_exhausted", mock_log.call_args.args[3])
        self.assertIn("attempts=3", mock_log.call_args.args[3])
        self.assertEqual(
            res_marks[2],
            "Reliable GST Filing guidance and polite staff throughout ensured every compliance question received thoughtful, accurate answers without any needless counter delays at all.",
        )

        # Positive 1: allowed when present in selected_items / business_name
        allowed_items = (
            '["Practical Real-World Project guidance with attentive mentors here helped students follow tough concepts clearly while maintaining balanced pace across all classroom discussions.", '
            '"Hands-On workshop aur Real-World Project work yahan par kaafi clear raha, aur faculty ne har practical step ko patience ke saath guide kiya.", '
            '"Polite team and smooth Real-World Project coordination overall gave our entire batch reliable structure, transparent feedback, and comfortable learning pacing every single session."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(allowed_items),
        ) as mock_pos1, patch.object(groq_service, "_log_ai_event"):
            res_pos1 = await groq_service.generate_reviews(
                business_name="Skill Lab",
                category="education",
                business_type="service",
                overall_rating=5,
                selected_items=["Real-World Project", "Hands-On"],
                plan="basic",
            )
        mock_pos1.assert_called_once()
        self.assertIn("Real-World Project", res_pos1[0])

        # Positive 2: neutral words like "benchmark" / "mark" do not falsely trigger "marks"
        clean_tax = (
            '["GST Filing met every benchmark for clarity and politeness, keeping our paperwork well structured while explaining compliance steps accurately at the desk.", '
            '"Smooth GST Filing process yahan par kaafi systematic raha aur staff kaafi cooperative tha, jisne har query ko aaram se clear kiya.", '
            '"Timely GST Filing assistance with clear documentation steps made the entire client consultation straightforward, transparent, reliable, and simple for routine annual compliance."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(clean_tax),
        ) as mock_pos2, patch.object(groq_service, "_log_ai_event"):
            res_pos2 = await groq_service.generate_reviews(
                business_name="Apex Tax Consultants",
                category="tax / ca firm",
                business_type="service",
                overall_rating=5,
                selected_items=["GST Filing"],
                plan="basic",
            )
        mock_pos2.assert_called_once()
        self.assertEqual(len(res_pos2), 3)

    async def test_female_only_hinglish_validator(self):
        # Negative 1: "aayi" and "khush hui" rejected with reason female_only_hinglish
        bad_f1 = (
            '["Polite staff and clean salon during my Haircut visit made the entire appointment feel calm, orderly, punctual, and comfortable from greeting through styling.", '
            '"Yahan pehli baar aayi aur Haircut dekh kar bahut khush hui, aur poore team ka behaviour aur grooming assistance bhi kaafi respectful tha.", '
            '"Quick appointment handling and neat Haircut styling today kept everything completely orderly while experienced, friendly stylists listened carefully to every minor preference."]'
        )
        retry_f1 = '["Yahan pehli baar aayi aur Haircut dekh kar bahut khush hui, kyunki poore team ne har choti detail ko bahut aaram se samjha."]'
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=[
                _mock_groq_response(bad_f1),
                _mock_groq_response(retry_f1),
                _mock_groq_response(retry_f1),
            ],
        ) as mock_f1, patch.object(groq_service, "_log_ai_event") as mock_log1:
            res_f1 = await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="basic",
            )
        self.assertEqual(mock_f1.call_count, 3)
        self.assertIn("female_only_hinglish", mock_log1.call_args.args[3])
        self.assertIn("attempts=3", mock_log1.call_args.args[3])
        self.assertNotIn("aayi", res_f1[1].lower())

        # Negative 2: "ayi" and "gayi" / "kar rahi thi" rejected with reason female_only_hinglish
        bad_f2 = (
            '["Good Haircut service with attentive staff at the salon helped keep the entire visit smooth, well paced, and easy from arrival onward.", '
            '"Shaam ko salon ayi aur Haircut ke baad jaldi ghar gayi, lekin yahan ki service aur cleanliness sach mein kaafi badhiya aur smooth thi.", '
            '"Calm atmosphere and clean tools throughout our Haircut made the entire chairside grooming session comfortable while stylists answered preferences clearly without hurry."]'
        )
        retry_f2 = '["Shaam ko salon ayi aur Haircut ke baad jaldi ghar gayi, lekin yahan ka poore staff team aur chairside atmosphere kaafi badhiya tha."]'
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=[
                _mock_groq_response(bad_f2),
                _mock_groq_response(retry_f2),
                _mock_groq_response(retry_f2),
            ],
        ) as mock_f2, patch.object(groq_service, "_log_ai_event") as mock_log2:
            await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="basic",
            )
        self.assertEqual(mock_f2.call_count, 3)
        self.assertIn("female_only_hinglish", mock_log2.call_args.args[3])
        self.assertIn("attempts=3", mock_log2.call_args.args[3])

        # Positive 1: neutral Hinglish ("thi", "rahi", "sahi", "chai") passes cleanly
        ok_neutral = (
            '["Warm hospitality and neat Haircut setup at this welcoming salon gave our visit an unhurried rhythm supported closely by friendly styling guidance.", '
            '"Service achi thi, chai sahi lagi aur Haircut smooth raha, aur yahan par poore team ne bina kisi hurry ke kaam kiya.", '
            '"Helpful staff and tidy stations during our Haircut visit kept everything straightforward while matching all practical, everyday styling requests accurately right away."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(ok_neutral),
        ) as mock_ok1, patch.object(groq_service, "_log_ai_event"):
            res_ok1 = await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="basic",
            )
        mock_ok1.assert_called_once()
        self.assertEqual(len(res_ok1), 3)

        # Positive 2: object-feminine "Hand Bag kharidi ... match karti hai" stays allowed
        ok_aadayein = (
            '["Helpful staff showed a curated Hand Bag selection today, letting me compare several neat finishes patiently without feeling rushed at the counter.", '
            '"Maine ek Hand Bag kharidi, jo daily outfits ke saath match karti hai aur yahan ka behaviour aur collection dono kaafi badhiya bhi hai.", '
            '"Clean display and polite guidance while picking a Hand Bag made comparing everyday pieces smooth, comfortable, and transparent from start to billing."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(ok_aadayein),
        ) as mock_ok2, patch.object(groq_service, "_log_ai_event"):
            res_ok2 = await groq_service.generate_reviews(
                business_name="House of Aadayein",
                category="Jewellery & Fashion Accessories",
                overall_rating=5,
                selected_items=["Hand Bag"],
                plan="basic",
            )
        mock_ok2.assert_called_once()
        self.assertIn("kharidi", res_ok2[1])

    async def test_abrupt_ending_validator(self):
        # Negative 1: no terminal punctuation
        no_punct = (
            '["Polite staff and clean Haircut setup at this salon kept the appointment orderly, comfortable, and punctual from initial greeting to final trim.", '
            '"Haircut kaafi acha tha aur yahan ke poore staff team ka behaviour bhi bahut helpful aur cooperative raha bina kisi rush ke", '
            '"Smooth booking and calm vibe during our Haircut made the whole session genuinely relaxed, well structured, tidy, and pleasant for routine grooming."]'
        )
        retry_np = '["Haircut kaafi acha tha aur yahan ke poore staff team ka behaviour bhi bahut helpful aur cooperative raha bina kisi rush ke"]'
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=[
                _mock_groq_response(no_punct),
                _mock_groq_response(retry_np),
                _mock_groq_response(retry_np),
            ],
        ) as mock_np, patch.object(groq_service, "_log_ai_event") as mock_log_np:
            res_np = await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="basic",
            )
        self.assertEqual(mock_np.call_count, 3)
        self.assertIn("abrupt_ending", mock_log_np.call_args.args[3])
        self.assertIn("attempts=3", mock_log_np.call_args.args[3])
        self.assertTrue(res_np[1].endswith("."))

        # Negative 2: <= 1 word ("Khatam.", "Bas.", "Done.") and blocklisted <= 2 words ("That's it.", "Bas itna.")
        short_end = (
            '["Great Haircut and clean studio space. Done.", '
            '"Haircut acha raha aur staff polite tha. Bas.", '
            '"Clean chairs and calm vibe. Khatam."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(short_end),
        ) as mock_se, patch.object(groq_service, "_log_ai_event") as mock_log_se:
            res_se = await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="basic",
            )
        self.assertEqual(mock_se.call_count, 3)
        self.assertIn("abrupt_ending", mock_log_se.call_args.args[3])
        self.assertIn("attempts=3", mock_log_se.call_args.args[3])
        self.assertEqual(len(res_se), 3)

        # Negative 3: 2-word blocklisted phrases & emoji with no terminal punctuation before it
        blocked_2w_and_emoji_nopunct = (
            '["Clean Haircut setup here. That\'s it.", '
            '"Haircut acha tha yahan. Bas itna!", '
            '"Great Haircut and friendly staff here 😊"]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(blocked_2w_and_emoji_nopunct),
        ) as mock_b2, patch.object(groq_service, "_log_ai_event") as mock_log_b2:
            await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="basic",
            )
        self.assertEqual(mock_b2.call_count, 3)
        self.assertIn("abrupt_ending", mock_log_b2.call_args.args[3])
        self.assertIn("attempts=3", mock_log_b2.call_args.args[3])

        # Positive 1: "Highly recommended.", "Must visit!", "Zaroor aayein!" now pass
        good_2w_endings = (
            '["Great Haircut and polite staff here made our appointment relaxed, organized, and completely smooth from the greeting right through styling. Highly recommended.", '
            '"Haircut kaafi neat tha aur yahan ki poori team aur grooming service bhi bahut hi smooth, calm, aur fast thi. Zaroor aayein!", '
            '"Clean chairs and welcoming vibe for Haircut gave us comfortable chairside pacing alongside steady, courteous guidance at every single step. Must visit!"]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(good_2w_endings),
        ) as mock_g2w, patch.object(groq_service, "_log_ai_event"):
            res_g2w = await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="basic",
            )
        mock_g2w.assert_called_once()
        self.assertEqual(len(res_g2w), 3)

        # Positive 2: trailing emoji after . ! ? passes, plus Dr. abbreviation
        valid_endings = (
            '["Consulted Dr. Mehta for Checkup at this neat clinic where courteous front-desk staff handled arrival smoothly and answered every practical scheduling question calmly. 😊", '
            '"Checkup kaafi smooth tha aur yahan par poori team aur reception staff ne har step ko bahut ache se guide kiya aur wait bhi kam raha! 👍🏻", '
            '"Clean waiting room and helpful reception kept the entire Checkup session orderly, reassuring, and easy to finish without confusion today. Will return again."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(valid_endings),
        ) as mock_ve, patch.object(groq_service, "_log_ai_event"):
            res_ve = await groq_service.generate_reviews(
                business_name="Care Clinic",
                category="doctor clinic",
                business_type="service",
                overall_rating=5,
                selected_items=["Checkup"],
                plan="basic",
            )
        mock_ve.assert_called_once()
        self.assertEqual(len(res_ve), 3)

    async def test_max_one_relative_story_per_batch(self):
        # Negative 1: 2 relative stories ("Mama" + "Friend ke saath") -> keeps 1st, rejects 2nd
        two_stories = (
            '["Mama suggested this salon and the Haircut turned out great thanks to calm communication, steady grooming care, and attentive chairside manners today.", '
            '"Friend ke saath aaya aur Haircut ka experience yahan par kaafi smooth tha, aur team ne har preference ko dhyan se samjha.", '
            '"Clean setup and courteous staff during our Haircut visit kept everything punctual, neat, organized, and comfortable from reception check-in through final trim."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(two_stories),
        ) as mock_rs1, patch.object(groq_service, "_log_ai_event") as mock_log_rs1:
            res_rs1 = await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="basic",
            )
        self.assertEqual(mock_rs1.call_count, 3)
        self.assertIn("relative_story_limit", mock_log_rs1.call_args.args[3])
        self.assertIn("attempts=3", mock_log_rs1.call_args.args[3])
        self.assertIn("Mama", res_rs1[0])
        self.assertNotIn("Friend ke saath", res_rs1[1])

        # Negative 2: 2nd relative story ("Bhabhi" + "Chacha") rejected even across partial retries
        story_attempt1 = (
            '["Picked a Bridal Set for bhabhi and staff were very helpful while showing delicate styling options calmly without rushing anyone at the counter.", '
            '"Chacha ne bhi Bridal Set designs ki yahan par kaafi tareef ki, aur poori team ka guide karne ka tarika bahut acha tha.", '
            '"Warm staff and neat Bridal Set display at the store made comparing several different matching pieces organized, straightforward, and pleasant from start."]'
        )
        story_retry = '["Sister ke saath dobara Bridal Set dekhne aana yahan kaafi accha laga, kyunki staff ne har design ko bahut patience se dikhaya."]'
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=[
                _mock_groq_response(story_attempt1),
                _mock_groq_response(story_retry),
                _mock_groq_response(story_retry),
            ],
        ) as mock_rs2, patch.object(groq_service, "_log_ai_event") as mock_log_rs2:
            res_rs2 = await groq_service.generate_reviews(
                business_name="Shine Store",
                category="jewellery",
                business_type="service",
                overall_rating=5,
                selected_items=["Bridal Set"],
                plan="basic",
            )
        self.assertEqual(mock_rs2.call_count, 3)
        self.assertIn("relative_story_limit", mock_log_rs2.call_args.args[3])
        self.assertIn("attempts=3", mock_log_rs2.call_args.args[3])
        self.assertIn("bhabhi", res_rs2[0].lower())
        self.assertNotIn("sister", res_rs2[1].lower())

        # Negative 3: "bhai" is detected as relative story on 2nd variant (word-boundary safe)
        bhai_stories = (
            '["Mama suggested this salon for a neat Haircut today, and the stylist handled every preference carefully while keeping the session calm and relaxed.", '
            '"Mera bhai bhi Haircut ke liye yahan aaya aur pasand aaya, kyunki poori team ne kaafi clean aur disciplined styling kaam kiya.", '
            '"Clean salon and polite stylists during our Haircut ensured punctual seating, steady chairside pacing, tidy tools, and comfortable grooming care throughout the visit."]'
        )
        bhai_retry = '["Mera bhai bhi Haircut ke liye yahan dobara aana chahega kyunki stylists ka behavior aur grooming finish dono kaafi badhiya aur consistent hai."]'
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=[
                _mock_groq_response(bhai_stories),
                _mock_groq_response(bhai_retry),
                _mock_groq_response(bhai_retry),
            ],
        ) as mock_bhai, patch.object(groq_service, "_log_ai_event") as mock_log_bhai:
            await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="basic",
            )
        self.assertEqual(mock_bhai.call_count, 3)
        self.assertIn("relative_story_limit", mock_log_bhai.call_args.args[3])
        self.assertIn("attempts=3", mock_log_bhai.call_args.args[3])
        self.assertIsNone(groq_service._RELATIVE_STORY_RE.search("Best salon in Mumbai for Haircut."))

        # Positive 1: exactly 1 relative story in batch passes on 1 call
        one_story = (
            '["Visited with my wife for Haircut and really liked the calm setup, attentive styling team, and punctual chairside service throughout our appointment.", '
            '"Haircut ka finish kaafi neat tha aur yahan ke poore staff ne har choti preference ko samajhkar kaafi polite tarike se kaam kiya.", '
            '"Clean stations and smooth appointment flow for Haircut ensured zero confusion at the front counter and comfortable grooming from greeting until checkout."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(one_story),
        ) as mock_one_rs, patch.object(groq_service, "_log_ai_event"):
            res_one_rs = await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="basic",
            )
        mock_one_rs.assert_called_once()
        self.assertEqual(len(res_one_rs), 3)

        # Positive 2: neutral substrings ("moment", "user-friendly", "family-friendly") do not count as relative stories
        neutral_words = (
            '["Every moment during our Haircut visit felt thoroughly relaxed and unhurried while courteous stylists explained each grooming step clearly at the chair.", '
            '"Booking process yahan par kaafi user-friendly tha aur Haircut bhi kaafi neat raha, aur poore staff team ka behaviour kaafi helpful aur supportive tha.", '
            '"Great family-friendly vibe and helpful stylists for Haircut made our entire salon appointment straightforward, calm, tidy, and pleasant from start to billing."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=_mock_groq_response(neutral_words),
        ) as mock_neut, patch.object(groq_service, "_log_ai_event"):
            res_neut = await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="basic",
            )
        mock_neut.assert_called_once()
        self.assertEqual(len(res_neut), 3)

    async def test_fallback_slot_languages_and_system_prompt_rules(self):
        sys_low = groq_service.SYSTEM_PROMPT.lower()
        for snippet in (
            "aayi",
            "khatam.",
            "real-world",
            "hands-on",
            "max 1 review per batch",
            "always end with . ! or ?",
            "some reviews short and casual, but always complete sentences",
            "never end with a one-word sentence like khatam., bas., done. always end with . ! or ?",
        ):
            self.assertIn(snippet, sys_low)
        self.assertNotIn("some without punctuation perfection", sys_low)
        self.assertNotIn("some reviews slightly incomplete", sys_low)

        # All plans (trial, basic, premium) use 3-variant fallback: Hinglish at index 1, English at 0 and 2
        for plan_name in ("trial", "basic", "premium"):
            with patch.object(groq_service.client.chat.completions, "create", return_value=_mock_groq_response("[]")), \
                 patch.object(groq_service, "_log_ai_event"), \
                 patch.object(groq_service, "get_fallback_review", side_effect=lambda b, lang, idx, items=None, rating=None: f"{lang}-{idx}"):
                res3 = await groq_service.generate_reviews(
                    business_name="Glow Salon",
                    category="salon",
                    business_type="service",
                    overall_rating=5,
                    selected_items=["Haircut"],
                    plan=plan_name,
                )
            self.assertEqual(len(res3), 3)
            self.assertEqual(res3[0].split("-")[0], "english")
            self.assertEqual(res3[1].split("-")[0], "hinglish")
            self.assertEqual(res3[2].split("-")[0], "english")

    async def test_email_service_import_and_429_wait_together_and_empty_length_finish_reason(self):
        import io
        from contextlib import redirect_stdout
        from services.email_service import send_groq_rate_limit_alert

        self.assertTrue(callable(send_groq_rate_limit_alert))

        # 1) 429 without TOGETHER_API_KEY: wait min(parsed, 6) on every retryable 429, log GROQ_429 action=wait, send alert on exhaustion
        from unittest.mock import call

        groq_service.LAST_RATE_LIMIT_ALERT_TIME = 0
        captured_kwargs = {}

        def fail_429(**kwargs):
            captured_kwargs.update(kwargs)
            raise RuntimeError("Error code: 429 - Rate limit reached, please try again in 12.5s.")

        buf_wait = io.StringIO()
        with redirect_stdout(buf_wait), \
             patch.dict(os.environ, {"TOGETHER_API_KEY": ""}, clear=False), \
             patch.object(groq_service.client.chat.completions, "create", side_effect=fail_429), \
             patch.object(groq_service.asyncio, "sleep", return_value=None) as mock_sleep, \
             patch.object(groq_service, "_log_ai_event"), \
             patch("services.email_service.send_groq_rate_limit_alert") as mock_alert:
            res_429 = await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=4,
                selected_items=["Haircut"],
                plan="basic",
            )
        self.assertEqual(captured_kwargs.get("max_tokens"), 1400)
        self.assertEqual(mock_sleep.call_count, 2)
        mock_sleep.assert_has_calls([call(6.0), call(6.0)])
        mock_alert.assert_called_once()
        self.assertEqual(len(res_429), 3)
        wait_logs = [ln for ln in buf_wait.getvalue().splitlines() if ln == "[DEBUG] GROQ_429 action=wait"]
        self.assertEqual(len(wait_logs), 3)

        # 2) Two consecutive 429s trigger two sleeps before succeeding on attempt 3
        calls_429_ok = 0

        def fail_twice_then_ok(**kwargs):
            nonlocal calls_429_ok
            calls_429_ok += 1
            if calls_429_ok <= 2:
                raise RuntimeError("429 rate limit: try again in 3.2s")
            return _mock_groq_response(
                '["Polite staff and clean Haircut setup at this salon.", '
                '"Haircut kaafi neat tha aur service fast rahi.", '
                '"Clean chairs and smooth appointment flow for Haircut."]'
            )

        with patch.dict(os.environ, {"TOGETHER_API_KEY": ""}, clear=False), \
             patch.object(groq_service.client.chat.completions, "create", side_effect=fail_twice_then_ok), \
             patch.object(groq_service.asyncio, "sleep", return_value=None) as mock_sleep_short, \
             patch.object(groq_service, "_log_ai_event"):
            res_recover = await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="basic",
            )
        self.assertEqual(mock_sleep_short.call_count, 2)
        mock_sleep_short.assert_has_calls([call(3.2), call(3.2)])
        self.assertEqual(len(res_recover), 3)

        # 3) With TOGETHER_API_KEY set: fails over to Together AI and logs action=together
        import openai as openai_mod

        fake_together = SimpleNamespace(
            chat=SimpleNamespace(
                completions=SimpleNamespace(
                    create=lambda **kw: _mock_groq_response(
                        '["Polite staff and clean Haircut setup at this salon.", '
                        '"Haircut kaafi neat tha aur service fast rahi.", '
                        '"Clean chairs and smooth appointment flow for Haircut."]'
                    )
                )
            )
        )
        buf_tog = io.StringIO()
        with redirect_stdout(buf_tog), \
             patch.dict(os.environ, {"TOGETHER_API_KEY": "tog-test-key"}, clear=False), \
             patch.object(groq_service.client.chat.completions, "create", side_effect=RuntimeError("429 rate limit")), \
             patch.object(openai_mod, "OpenAI", return_value=fake_together), \
             patch.object(groq_service.asyncio, "sleep", return_value=None) as mock_sleep_tog, \
             patch.object(groq_service, "_log_ai_event"):
            res_tog = await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="basic",
            )
        mock_sleep_tog.assert_not_called()
        self.assertIn("[DEBUG] GROQ_429 action=together", buf_tog.getvalue())
        self.assertEqual(len(res_tog), 3)

        # 4) Empty content with finish_reason="length" is treated as failed attempt without crashing
        empty_len_resp = SimpleNamespace(
            choices=[SimpleNamespace(message=SimpleNamespace(content=None), finish_reason="length")],
            usage=None,
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=empty_len_resp,
        ) as mock_len, patch.object(groq_service, "_log_ai_event") as mock_len_log:
            res_len = await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="basic",
            )
        self.assertEqual(mock_len.call_count, 3)
        self.assertEqual(len(res_len), 3)
        self.assertEqual(mock_len_log.call_args.args[2], "fallback")
        self.assertIn("length_limit_empty", mock_len_log.call_args.args[3])
        self.assertIn("attempts=3", mock_len_log.call_args.args[3])

    async def test_fallback_pools_pass_all_validators_and_tiers(self):
        food_re_nonfood = groq_service._get_food_retry_regex("salon")
        items = ["Haircut", "Styling", "Spa"]
        scrub_pats = groq_service._build_supplied_term_scrub_patterns(["Glow Salon", *items])

        for rating in (2, 5):
            for slot_idx in (0, 1, 2):
                lang = "hinglish" if slot_idx == 1 else "english"
                seen_no_item = set()
                seen_with_item = set()
                seen_openings = set()
                for idx in range(9):
                    fb_no_item = groq_service.get_fallback_review(
                        "Glow Salon", lang, idx, selected_items=None, rating=rating, slot_index=slot_idx
                    )
                    fb_with_item = groq_service.get_fallback_review(
                        "Glow Salon", lang, idx, selected_items=items, rating=rating, slot_index=slot_idx
                    )
                    seen_no_item.add(fb_no_item)
                    seen_with_item.add(fb_with_item)
                    seen_openings.add(" ".join(fb_with_item.split()[:2]).lower())

                    for candidate in (fb_no_item, fb_with_item):
                        low = candidate.lower()
                        words = candidate.split()
                        self.assertGreaterEqual(len(words), 25, msg=f"{len(words)}w: {candidate}")
                        self.assertLessEqual(len(words), 32, msg=f"{len(words)}w: {candidate}")
                        self.assertNotIn("smooth experience", low, msg=candidate)
                        self.assertNotIn("welcoming setup", low, msg=candidate)
                        self.assertNotIn("hygiene", low, msg=candidate)
                        self.assertNotIn("cleanly", low, msg=candidate)
                        self.assertNotRegex(candidate, r"\bclean\w*\b", msg=candidate)
                        if rating <= 3:
                            self.assertNotIn("great", low)
                            self.assertNotIn("amazing", low)
                            self.assertNotIn("highly recommend", low)
                        self.assertIsNone(food_re_nonfood.search(candidate), msg=candidate)
                        self.assertEqual(
                            groq_service._find_invented_specific_hits(
                                [candidate],
                                effective_category="salon",
                                place_word="salon",
                                is_nonfood_cat=True,
                                business_name="Glow Salon",
                                category_label="",
                                selected_items=items,
                            ),
                            [],
                            msg=candidate,
                        )
                        self.assertFalse(groq_service._has_invented_time_day_or_event(candidate, "glow salon haircut styling spa"), msg=candidate)
                        self.assertIsNone(groq_service._MENTIONS_RATING_RE.search(candidate), msg=candidate)
                        self.assertIsNone(groq_service._GENDERED_HINGLISH_RE.search(candidate), msg=candidate)
                        self.assertIsNone(groq_service._FEMALE_ONLY_HINGLISH_RE.search(candidate), msg=candidate)
                        self.assertFalse(groq_service._has_abrupt_ending(candidate), msg=candidate)
                        self.assertFalse(groq_service._has_grammar_issue(candidate), msg=candidate)
                        self.assertIsNone(groq_service._RELATIVE_STORY_RE.search(candidate), msg=candidate)
                        hi_cnt = groq_service._count_roman_hindi_tokens(candidate, scrub_patterns=scrub_pats)
                        if slot_idx == 1:
                            self.assertGreaterEqual(hi_cnt, 3, msg=candidate)
                        else:
                            self.assertEqual(hi_cnt, 0, msg=candidate)

                    self.assertNotIn("haircut", fb_no_item.lower())
                    item_cnt = groq_service._count_mentioned_items(fb_with_item, items)
                    self.assertGreaterEqual(item_cnt, 1, msg=fb_with_item)
                    self.assertLessEqual(item_cnt, 2, msg=fb_with_item)

                self.assertEqual(len(seen_no_item), 9)
                self.assertEqual(len(seen_with_item), 9)
                self.assertEqual(len(seen_openings), 9)

            # Pass every template (0..8) end-to-end through generate_reviews's real _validate_candidate pipeline
            for idx in range(9):
                import json as _json
                triple = [
                    groq_service.get_fallback_review("Glow Salon", "english", idx, items, rating=rating, slot_index=0),
                    groq_service.get_fallback_review("Glow Salon", "hinglish", idx, items, rating=rating, slot_index=1),
                    groq_service.get_fallback_review("Glow Salon", "english", idx, items, rating=rating, slot_index=2),
                ]
                with patch.object(
                    groq_service.client.chat.completions,
                    "create",
                    return_value=_mock_groq_response(_json.dumps(triple)),
                ), patch.object(groq_service, "_log_ai_event"):
                    dbg_fb = await groq_service.generate_reviews(
                        business_name="Glow Salon",
                        category="salon",
                        business_type="service",
                        overall_rating=rating,
                        selected_items=items,
                        return_debug=True,
                    )
                self.assertEqual(dbg_fb["attempts_used"], 1, msg=dbg_fb)
                self.assertEqual(dbg_fb["fallback_used_count"], 0, msg=dbg_fb)
                self.assertEqual(len(dbg_fb["ai_generated_reviews"]), 3, msg=dbg_fb)

    def test_root_and_health_support_head_without_db_error(self):
        from fastapi.testclient import TestClient
        import models

        with patch.object(models.Base.metadata, "create_all"):
            import main

        client = TestClient(main.app)
        self.assertEqual(client.get("/").status_code, 200)
        self.assertEqual(client.head("/").status_code, 200)
        self.assertEqual(client.head("/health").status_code, 200)

    async def test_short_reviews_prompt_max_tokens_and_sentence_truncation(self):
        expected_len_rule = "each review 25-35 words, max 3 short lines, one idea per review, no filler/intro/outro"
        sys_low = groq_service.SYSTEM_PROMPT.lower()
        self.assertIn(expected_len_rule, sys_low)
        for stale in ("20-60", "20–60", "60 words", "3-4 lines"):
            self.assertNotIn(stale, sys_low)

        # Verify prompt length rule + 3 variants + max_tokens=660 for ALL plans (trial, basic, premium)
        for plan in ("trial", "basic", "premium"):
            captured = {}

            def fake_create(**kwargs):
                captured["max_tokens"] = kwargs.get("max_tokens")
                captured["user_prompt"] = kwargs["messages"][1]["content"]
                return _mock_groq_response(
                    '["Booked an evening table for Butter Chicken here and appreciated the calm atmosphere alongside attentive, unhurried table hospitality from our friendly dining staff.", '
                    '"Butter Chicken ka taste yahan par kaafi fresh tha aur poore table ke liye service bhi bahut smooth, warm, aur polite rahi.", '
                    '"Clean dining setup and warm staff made choosing dishes simple while every hot plate arrived promptly at the right temperature for us."]'
                )

            with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_create), \
                 patch.object(groq_service, "_log_ai_event"):
                res_plan = await groq_service.generate_reviews(
                    business_name="Spice Garden",
                    category="restaurant",
                    business_type="food",
                    overall_rating=5,
                    selected_items=["Butter Chicken"],
                    plan=plan,
                    city="Lucknow",
                )

            self.assertEqual(len(res_plan), 3)
            self.assertEqual(captured["max_tokens"], 1400)
            up_low = captured["user_prompt"].lower()
            self.assertIn(expected_len_rule, up_low)
            for stale in ("20-60", "20–60", "60 words"):
                self.assertNotIn(stale, up_low)

        # Verify partial regen keeps max_tokens=900 when >38-word reviews reject as too_long before 40-word truncation,
        # while direct _truncate_to_last_sentence still truncates cleanly at last full sentence.
        long_3sent = (
            "Quick haircut and clean styling by the team at Glow Salon. "
            "The staff listened carefully to what I wanted and kept everything comfortable. "
            "Every single corner looked neat and I will surely come back next month with my colleagues for another round of grooming and care very soon."
        )  # > 38 words total; first 2 sentences = 24 words
        single_runon_45w = " ".join(["word"] * 44) + " end."
        partial_calls = []

        def fake_partial(**kwargs):
            partial_calls.append(kwargs.get("max_tokens"))
            if len(partial_calls) == 1:
                return _mock_groq_response(
                    '["' + long_3sent + '", '
                    '"Haircut kaafi neat tha aur yahan ke poore staff team ne har step ko time pe aur bade aaram se complete kiya.", '
                    '"' + single_runon_45w + '"]'
                )
            return _mock_groq_response(
                '["Quick haircut and clean styling by the attentive team at Glow Salon kept everything comfortable while experienced stylists followed every preference carefully.", '
                '"Polite staff and smooth Haircut session at Glow Salon today made routine grooming genuinely straightforward with calm organization, neat chairs, and crisp finish."]'
            )

        with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_partial), \
             patch.object(groq_service, "_log_ai_event"):
            dbg_trunc = await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="basic",
                return_debug=True,
            )
        res_trunc = dbg_trunc["reviews"]

        self.assertEqual(partial_calls, [1400, 900])
        self.assertIn("too_long", dbg_trunc["event_reason"])
        self.assertEqual(len(res_trunc), 3)
        self.assertTrue(
            res_trunc[0].startswith("Quick haircut and clean styling by the attentive team at Glow Salon")
        )
        self.assertLessEqual(len(res_trunc[0].split()), 38)
        self.assertTrue(all(r.strip() for r in res_trunc))

        # Direct helper check: truncates 47-word text at last full sentence <= 40 words, never cuts mid-sentence on run-on
        trunc_kept, trunc_ok = groq_service._truncate_to_last_sentence(long_3sent, max_words=40)
        self.assertTrue(trunc_ok)
        self.assertEqual(
            trunc_kept,
            "Quick haircut and clean styling by the team at Glow Salon. "
            "The staff listened carefully to what I wanted and kept everything comfortable.",
        )
        kept, ok_flag = groq_service._truncate_to_last_sentence(single_runon_45w, max_words=40)
        self.assertFalse(ok_flag)
        self.assertEqual(kept, single_runon_45w)

    async def test_refresh_prompt_dedupe_and_backend_session_cap(self):
        from fastapi import HTTPException
        import schemas
        from routers.scan import generate_review_endpoint

        # 1) previous_reviews passed into user_prompt + exact duplicate rejected
        prev = [
            "Friendly staff and sharp Haircut at Glow Salon.",
            "Glow Salon mein Haircut experience kaafi smooth raha.",
            "Clean setup and helpful stylist for my Haircut.",
        ]
        captured_prompts = []

        def fake_refresh_llm(**kwargs):
            captured_prompts.append(kwargs["messages"][1]["content"])
            if len(captured_prompts) == 1:
                return _mock_groq_response(
                    '["Friendly staff and sharp Haircut at Glow Salon.", '
                    '"Haircut karane ke baad look kaafi fresh laga aur service quick thi.", '
                    '"Polite stylist and calm experience for my Haircut visit."]'
                )
            return _mock_groq_response(
                '["Booked my Haircut easily and loved the attentive service at Glow Salon."]'
            )

        with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_refresh_llm), \
             patch.object(groq_service, "_log_ai_event"):
            refreshed = await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="premium",
                previous_reviews=prev,
            )

        self.assertEqual(len(refreshed), 3)
        self.assertIn("do not repeat these openings, phrasing or structure", captured_prompts[0].lower())
        self.assertIn(prev[0], captured_prompts[0])
        self.assertNotIn(prev[0], refreshed)

        # 2) Server-side session cap on POST /api/scan/generate-review (max 3 refreshes)
        fake_scan = SimpleNamespace(session_id="sess-123", step_logs={})

        class _FakeQuery:
            def __init__(self, target):
                self._target = target

            def filter(self, *args, **kwargs):
                return self

            def with_for_update(self):
                return self

            def first(self):
                return self._target

        class _FakeDB:
            def __init__(self, target):
                self._target = target
                self.commits = 0

            def query(self, *args, **kwargs):
                return _FakeQuery(self._target)

            def commit(self):
                self.commits += 1

        from unittest.mock import AsyncMock
        fake_db = _FakeDB(fake_scan)
        mock_gen = patch(
            "routers.scan.generate_reviews",
            new_callable=AsyncMock,
            return_value=["One.", "Two.", "Three."],
        )

        with mock_gen as m_gen:
            init_req = schemas.ReviewGenerationRequest(
                qr_slug="glow-salon",
                business_name="Glow Salon",
                category="salon",
                overall_rating=5,
                selected_items=["Haircut"],
                session_id="sess-123",
                is_refresh=False,
            )
            r0 = await generate_review_endpoint(init_req, db=fake_db)
            self.assertEqual(r0["refreshes_used"], 0)
            self.assertEqual(r0["refreshes_remaining"], 3)

            for step_num in (1, 2, 3):
                ref_req = schemas.ReviewGenerationRequest(
                    qr_slug="glow-salon",
                    business_name="Glow Salon",
                    category="salon",
                    overall_rating=5,
                    selected_items=["Haircut"],
                    session_id="sess-123",
                    is_refresh=True,
                    previous_reviews=prev,
                )
                r_n = await generate_review_endpoint(ref_req, db=fake_db)
                self.assertEqual(r_n["refreshes_used"], step_num)
                self.assertEqual(r_n["refreshes_remaining"], 3 - step_num)

            self.assertEqual(m_gen.call_count, 4)

            # 4th refresh must fail cleanly without calling generate_reviews
            with self.assertRaises(HTTPException) as cap_ctx:
                await generate_review_endpoint(
                    schemas.ReviewGenerationRequest(
                        qr_slug="glow-salon",
                        business_name="Glow Salon",
                        category="salon",
                        overall_rating=5,
                        selected_items=["Haircut"],
                        session_id="sess-123",
                        is_refresh=True,
                        previous_reviews=prev,
                    ),
                    db=fake_db,
                )
            self.assertEqual(cap_ctx.exception.status_code, 429)
            self.assertIn("maximum 3 refreshes", cap_ctx.exception.detail.lower())
            self.assertEqual(m_gen.call_count, 4)

            # Missing session_id on refresh must be rejected cleanly
            with self.assertRaises(HTTPException) as bad_ctx:
                await generate_review_endpoint(
                    schemas.ReviewGenerationRequest(
                        qr_slug="glow-salon",
                        business_name="Glow Salon",
                        category="salon",
                        overall_rating=5,
                        selected_items=["Haircut"],
                        session_id=None,
                        is_refresh=True,
                    ),
                    db=fake_db,
                )
            self.assertEqual(bad_ctx.exception.status_code, 400)

    async def test_model_env_vars_conditional_reasoning_effort_and_failover(self):
        captured_di = []
        captured_groq = []

        class _FakeDI:
            def __init__(self, handler):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=handler))

        def di_fail(**kwargs):
            captured_di.append(kwargs)
            raise RuntimeError("DeepInfra timeout")

        def groq_ok(**kwargs):
            captured_groq.append(kwargs)
            return _mock_groq_response(
                '["Booked a Haircut slot and loved the attentive team at Glow Salon.", '
                '"Yahan Haircut karwana smooth raha aur staff ne dhyan diya.", '
                '"Clean styling setup and timely Haircut service without rush."]'
            )

        with patch.dict(
            os.environ,
            {
                "DEEPINFRA_API_KEY": "di-test-key",
                "REVIEW_MODEL_PRIMARY": "meta-llama/Llama-3.3-70B-Instruct",
                "REVIEW_MODEL_FALLBACK": "openai/gpt-oss-20b",
            },
            clear=False,
        ), patch.object(groq_service, "_get_deepinfra_client", return_value=_FakeDI(di_fail)), \
             patch.object(groq_service.client.chat.completions, "create", side_effect=groq_ok), \
             patch.object(groq_service, "_log_ai_event"):
            res = await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="premium",
            )

        self.assertEqual(len(res), 3)
        self.assertEqual(captured_di[0]["model"], "meta-llama/Llama-3.3-70B-Instruct")
        self.assertEqual(captured_di[0]["max_tokens"], 660)
        self.assertEqual(captured_di[0]["temperature"], 0.85)
        self.assertNotIn("reasoning_effort", captured_di[0])
        self.assertEqual(captured_groq[0]["model"], "openai/gpt-oss-20b")
        self.assertEqual(captured_groq[0]["reasoning_effort"], "low")
        self.assertEqual(captured_groq[0]["temperature"], 0.95)
        self.assertEqual(captured_groq[0]["max_tokens"], 1400)

        # Custom env overrides: gpt-oss primary gets reasoning_effort, Llama fallback does not
        groq_service._reset_primary_circuit_breaker()
        captured_di2 = []
        captured_groq2 = []

        def di_empty(**kwargs):
            captured_di2.append(kwargs)
            return _mock_groq_response("")

        def groq_llama(**kwargs):
            captured_groq2.append(kwargs)
            return _mock_groq_response(
                '["Polite staff and sharp Haircut finish during my evening visit.", '
                '"Haircut ke liye Glow Salon kaafi badiya raha, wait kam tha.", '
                '"Calm salon atmosphere and neat Haircut styling overall."]'
            )

        with patch.dict(
            os.environ,
            {
                "DEEPINFRA_API_KEY": "di-test-key",
                "REVIEW_MODEL_PRIMARY": "openai/gpt-oss-120b",
                "REVIEW_MODEL_FALLBACK": "llama-3.3-70b-versatile",
            },
            clear=False,
        ), patch.object(groq_service, "_get_deepinfra_client", return_value=_FakeDI(di_empty)), \
             patch.object(groq_service.client.chat.completions, "create", side_effect=groq_llama), \
             patch.object(groq_service, "_log_ai_event"):
            await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="trial",
            )

        self.assertEqual(captured_di2[0]["model"], "openai/gpt-oss-120b")
        self.assertEqual(captured_di2[0]["reasoning_effort"], "low")
        self.assertEqual(captured_di2[0]["temperature"], 0.95)
        self.assertEqual(captured_groq2[0]["model"], "llama-3.3-70b-versatile")
        self.assertEqual(captured_groq2[0]["temperature"], 0.85)
        self.assertNotIn("reasoning_effort", captured_groq2[0])

        # REVIEW_TEMPERATURE env var overrides model defaults for both gpt-oss and non-gpt-oss models
        captured_temp_override = []

        def di_temp(**kwargs):
            captured_temp_override.append(kwargs)
            return _mock_groq_response(
                '["Warm greeting on arrival and tidy Haircut finish at Glow Salon.", '
                '"Yahan Haircut kaafi smooth raha aur staff ne dhyan diya.", '
                '"Clean styling chair and prompt Haircut service overall."]'
            )

        with patch.dict(
            os.environ,
            {
                "DEEPINFRA_API_KEY": "di-test-key",
                "REVIEW_MODEL_PRIMARY": "meta-llama/Llama-3.3-70B-Instruct",
                "REVIEW_TEMPERATURE": "0.72",
            },
            clear=False,
        ), patch.object(groq_service, "_get_deepinfra_client", return_value=_FakeDI(di_temp)), \
             patch.object(groq_service, "_log_ai_event"):
            await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="basic",
            )
        self.assertEqual(captured_temp_override[0]["temperature"], 0.72)

    async def test_jaccard_6word_grammar_local_seo_and_60_history_prune(self):
        from sqlalchemy import create_engine, text
        from sqlalchemy.orm import sessionmaker
        from sqlalchemy.pool import StaticPool
        import models
        import schemas
        from routers.scan import generate_review_endpoint, get_qr_page_data, MAX_BUSINESS_REVIEW_HISTORY
        from routers import onboarding

        # 1) Direct unit tests for stopword Jaccard (>=0.45), 6-word consecutive overlap, and grammar sanity
        a = groq_service.normalize_review_text("The Haircut styling and friendly staff at Glow Salon made everything smooth today.")
        b_jaccard = groq_service.normalize_review_text("Friendly staff and smooth Haircut styling at Glow Salon.")
        self.assertTrue(groq_service._is_too_similar(b_jaccard, [a]))

        # 6 consecutive stopword-removed tokens trigger overlap even with stopwords in between;
        # fewer than 6 stopword-removed tokens with low Jaccard (<0.45) does NOT trigger 6-gram overlap.
        b_6gram = groq_service.normalize_review_text(
            "Stopped after work because warm friendly staff at Glow Salon today greeted everyone nicely."
        )
        c_6gram = groq_service.normalize_review_text(
            "Always glad when warm friendly staff at the Glow Salon today help clients calmly."
        )
        self.assertTrue(groq_service._is_too_similar(c_6gram, [b_6gram]))

        # Only 5 content words match ("friendly staff glow salon team") once stopwords ("and","at","for") are stripped
        b_5only = groq_service.normalize_review_text(
            "Stopped after dinner because friendly staff at Glow Salon for team work delivered fast results."
        )
        c_5only = groq_service.normalize_review_text(
            "Morning session showed friendly staff at Glow Salon for team handle busy clients very calmly."
        )
        self.assertFalse(groq_service._is_too_similar(c_5only, [b_5only]))

        self.assertTrue(groq_service._has_grammar_issue("Very very good Haircut experience here."))
        self.assertTrue(groq_service._has_grammar_issue("Nice Haircut,, fast service."))
        self.assertTrue(groq_service._has_grammar_issue("Nice Haircut (clean setup."))
        self.assertFalse(groq_service._has_grammar_issue("Clean Haircut setup and courteous staff."))

        # 2) Similarity + grammar checks reject ONLY the offending slot and regenerate just that slot
        prompts_seen = []
        history_item = (
            "Calm styling chair and gentle Haircut trimming by polite salon team made the entire appointment feel comfortable, tidy, and properly paced from arrival."
        )

        def fake_selective_regen(**kwargs):
            prompts_seen.append(kwargs["messages"][1]["content"])
            if len(prompts_seen) == 1:
                return _mock_groq_response(
                    '["Calm styling chair and gentle Haircut trimming by polite salon team made the entire appointment feel comfortable, tidy, and properly paced from arrival.", '
                    '"Yahan Haircut aur beard grooming kaafi neat raha aur poore staff team ka behaviour bhi bahut helpful, patient, calm, aur cooperative tha.", '
                    '"Punctual appointment and very very neat Haircut finish accompanied by organized front desk handling, calm environment, clean tools, and attentive guidance throughout."]'
                )
            return _mock_groq_response(
                '["Warm greeting on arrival and clean Haircut finish in Gomti Nagar gave us smooth chairside care without rushing through basic details today.", '
                '"Quick Haircut check-in and steady service from the salon team kept everything predictable, comfortable, calm, and tidy from initial greeting through checkout."]'
            )

        with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_selective_regen), \
             patch.object(groq_service, "_log_ai_event") as mock_retry_log:
            dbg = await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="premium",
                city="Lucknow",
                area_locality="Gomti Nagar",
                business_recent_reviews=[history_item],
                return_debug=True,
            )

        self.assertEqual(len(prompts_seen), 2)
        self.assertIn("only 2 new replacement", prompts_seen[1].lower())
        self.assertIn("Gomti Nagar", prompts_seen[0])
        self.assertIn("Lucknow", prompts_seen[0])
        self.assertIn("human tone always wins", prompts_seen[0].lower())
        self.assertNotIn("very very", " ".join(dbg["reviews"]).lower())
        self.assertNotIn(history_item, dbg["reviews"])
        self.assertEqual(len(dbg["ai_generated_reviews"]), 3)
        self.assertEqual(dbg["attempts_used"], 2)
        self.assertEqual(mock_retry_log.call_args.args[2], "success")
        self.assertIn("attempts=2", mock_retry_log.call_args.args[3])
        self.assertIn("too_similar", mock_retry_log.call_args.args[3])
        self.assertIn("grammar_sanity_failed", mock_retry_log.call_args.args[3])

        # 3) Exhausted similarity retries fall back gracefully without saving fallbacks to DB history
        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        models.Base.metadata.create_all(
            bind=engine,
            tables=[
                models.User.__table__,
                models.Business.__table__,
                models.MenuItem.__table__,
                models.QRCode.__table__,
                models.GeneratedReviewHistory.__table__,
            ],
        )
        with engine.begin() as conn:
            conn.execute(text(
                "CREATE TABLE IF NOT EXISTS scan_events ("
                "id INTEGER PRIMARY KEY, qr_code_id INTEGER, business_id INTEGER, session_id TEXT, "
                "stage TEXT, qr_slug TEXT, step_logs JSON, redirected_to_google BOOLEAN, "
                "time_spent_seconds INTEGER, overall_rating INTEGER, food_rating INTEGER, "
                "service_rating INTEGER, atmosphere_rating INTEGER, selected_items TEXT, "
                "meal_type TEXT, price_range TEXT, seating_type TEXT, wait_time TEXT, "
                "review_variant INTEGER, review_text TEXT, language TEXT, was_negative BOOLEAN, "
                "device_type TEXT, user_agent TEXT, review_language TEXT, ip_hash TEXT, "
                "hour_of_day INTEGER, day_of_week INTEGER, scanned_at DATETIME, updated_at DATETIME)"
            ))
        SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
        db = SessionLocal()
        try:
            owner = models.User(email="owner@glow.com", full_name="Owner", is_active=True, plan="premium")
            db.add(owner)
            db.commit()
            db.refresh(owner)
            biz = models.Business(
                owner_id=owner.id,
                name="Glow Salon",
                slug="glow-salon",
                category="salon",
                business_type="service",
                city="Lucknow",
                area_locality="Gomti Nagar",
                ai_variant_count=5,
            )
            db.add(biz)
            db.commit()
            db.refresh(biz)
            qr = models.QRCode(business_id=biz.id, label="Main", slug="glow-salon", is_active=True)
            db.add(qr)
            # Pre-seed 60 history rows to test pruning at 60
            for idx in range(MAX_BUSINESS_REVIEW_HISTORY):
                txt = (
                    f"Unique seed review number {idx} covering distinct aspect alpha{idx} bravo{idx} "
                    f"alongside polite salon coordination, neat tools, steady pacing, and calm service without any delays."
                )
                db.add(models.GeneratedReviewHistory(
                    business_id=biz.id,
                    normalized_text=txt,
                    text_hash=groq_service.hash_review_text(txt),
                ))
            db.commit()

            # get_qr_page_data clamps ai_variant_count=5 -> 3 and exposes area_locality
            qr_info = get_qr_page_data("glow-salon", db=db)
            self.assertEqual(qr_info["ai_variant_count"], 3)
            self.assertEqual(qr_info["area_locality"], "Gomti Nagar")

            # onboarding.step_5 clamps 5 -> 3 even for premium
            step5_res = await onboarding.step_5(
                theme="premium",
                primary_color="#111111",
                welcome_msg="Hi",
                variants="5 variants",
                language="English",
                nfc_card_id=None,
                logo=None,
                db=db,
                current_user=owner,
            )
            self.assertEqual(step5_res["ai_variant_count"], 3)

            # Similarity exhaustion: Slot 1 AI passes, Slots 2 & 3 fail and use fallback; ONLY Slot 1 AI saved
            seed_dup = (
                "Unique seed review number 59 covering distinct aspect alpha59 bravo59 "
                "alongside polite salon coordination, neat tools, steady pacing, and calm service without any delays."
            )
            calls_hist = 0

            def fake_hist_partial(**kwargs):
                nonlocal calls_hist
                calls_hist += 1
                if calls_hist == 1:
                    return _mock_groq_response(
                        '["Smooth Haircut session near Gomti Nagar with polite staff kept everything relaxed, clean, comfortable, steady, and well paced from greeting to finish.", '
                        '"' + seed_dup + '", '
                        '"' + seed_dup + '"]'
                    )
                return _mock_groq_response('["' + seed_dup + '", "' + seed_dup + '"]')

            with patch.dict(os.environ, {"LOCATION_MENTION_PROBABILITY": "1.0"}, clear=False), \
                 patch.object(groq_service.client.chat.completions, "create", side_effect=fake_hist_partial), \
                 patch.object(groq_service, "_log_ai_event") as mock_hist_log:
                ep_res = await generate_review_endpoint(
                    schemas.ReviewGenerationRequest(
                        qr_slug="glow-salon",
                        business_name="Glow Salon",
                        category="salon",
                        overall_rating=5,
                        selected_items=["Haircut"],
                        plan="premium",
                    ),
                    db=db,
                )

            self.assertEqual(mock_hist_log.call_args.args[2], "fallback")
            self.assertIn("attempts=3", mock_hist_log.call_args.args[3])
            self.assertIn("too_similar", mock_hist_log.call_args.args[3])

            self.assertEqual(len(ep_res["variants"]), 3)
            self.assertTrue(all(v.strip() for v in ep_res["variants"]))
            all_hist = (
                db.query(models.GeneratedReviewHistory)
                .filter(models.GeneratedReviewHistory.business_id == biz.id)
                .order_by(models.GeneratedReviewHistory.id.desc())
                .all()
            )
            # Total capped at 60; newest is the 1 AI review (the 2 fallbacks were NOT saved)
            self.assertEqual(len(all_hist), MAX_BUSINESS_REVIEW_HISTORY)
            self.assertIn("gomti nagar", all_hist[0].normalized_text)
        finally:
            db.close()
            engine.dispose()

    async def test_scan_getattr_when_area_locality_missing_on_business(self):
        from types import SimpleNamespace
        from unittest.mock import MagicMock, AsyncMock
        import schemas
        from routers.scan import generate_review_endpoint

        stub_qr = SimpleNamespace(business_id=99)
        # Business object deliberately omits area_locality attribute
        stub_biz = SimpleNamespace(id=99, category="salon", city="Lucknow")

        def fake_query(model):
            q = MagicMock()
            name = getattr(model, "__name__", "")
            if name == "QRCode":
                q.filter.return_value.first.return_value = stub_qr
            elif name == "ScanEvent":
                q.filter.return_value.first.return_value = None
                q.filter.return_value.all.return_value = []
            else:
                q.filter.return_value.first.return_value = stub_biz
            q.filter.return_value.order_by.return_value.limit.return_value.all.return_value = []
            q.filter.return_value.order_by.return_value.offset.return_value.limit.return_value.all.return_value = []
            return q

        mock_db = MagicMock()
        mock_db.query.side_effect = fake_query

        with patch("routers.scan.generate_reviews", new_callable=AsyncMock) as mock_gen:
            mock_gen.return_value = {"reviews": ["a", "b", "c"], "ai_generated_reviews": ["a", "b", "c"]}
            res = await generate_review_endpoint(
                schemas.ReviewGenerationRequest(
                    qr_slug="missing-area-slug",
                    business_name="Glow Salon",
                    category="salon",
                    overall_rating=5,
                    selected_items=["Haircut"],
                    area_locality="Hazratganj",
                ),
                db=mock_db,
            )

        self.assertEqual(len(res["variants"]), 3)
        self.assertEqual(mock_gen.call_args.kwargs["area_locality"], "Hazratganj")
        self.assertEqual(mock_gen.call_args.kwargs["city"], "Lucknow")

    async def test_asyncio_to_thread_wraps_deepinfra_groq_and_together(self):
        import asyncio
        import openai as openai_mod

        to_thread_targets = []
        orig_to_thread = asyncio.to_thread

        async def spy_to_thread(fn, /, *args, **kwargs):
            to_thread_targets.append(fn)
            return await orig_to_thread(fn, *args, **kwargs)

        class _FakeDI:
            def __init__(self, handler):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=handler))

        ok_payload = _mock_groq_response(
            '["Timely Haircut session and polite stylists throughout the visit.", '
            '"Yahan Haircut kaafi badiya raha aur service fast thi.", '
            '"Clean chairs and steady Haircut grooming without delay."]'
        )
        di_sync_mock = unittest.mock.MagicMock(side_effect=RuntimeError("di down"))
        di_sync_ok = unittest.mock.MagicMock(return_value=ok_payload)
        groq_429_mock = unittest.mock.MagicMock(side_effect=RuntimeError("429 rate limit"))
        together_ok_mock = unittest.mock.MagicMock(return_value=ok_payload)
        fake_together = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=together_ok_mock)))

        # 1) DeepInfra succeeds via asyncio.to_thread
        with patch.dict(os.environ, {"DEEPINFRA_API_KEY": "di-test-key"}, clear=False), \
             patch.object(groq_service, "_get_deepinfra_client", return_value=_FakeDI(di_sync_ok)), \
             patch.object(groq_service.asyncio, "to_thread", side_effect=spy_to_thread), \
             patch.object(groq_service, "_log_ai_event"):
            await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="basic",
            )
        self.assertIn(di_sync_ok, to_thread_targets)

        # 2) DeepInfra -> Groq -> Together failover all execute via asyncio.to_thread
        to_thread_targets.clear()
        with patch.dict(
            os.environ,
            {"DEEPINFRA_API_KEY": "di-test-key", "TOGETHER_API_KEY": "tog-test-key"},
            clear=False,
        ), patch.object(groq_service, "_get_deepinfra_client", return_value=_FakeDI(di_sync_mock)), \
             patch.object(groq_service.client.chat.completions, "create", new=groq_429_mock), \
             patch.object(openai_mod, "OpenAI", return_value=fake_together), \
             patch.object(groq_service.asyncio, "to_thread", side_effect=spy_to_thread), \
             patch.object(groq_service, "_log_ai_event"):
            res = await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                plan="basic",
            )
        self.assertEqual(len(res), 3)
        self.assertIs(to_thread_targets[0], di_sync_mock)
        self.assertIs(to_thread_targets[1], groq_429_mock)
        self.assertIs(to_thread_targets[2], together_ok_mock)

    async def test_location_mention_ist_budget_probability_and_prompt_rules(self):
        from datetime import datetime, timezone
        from sqlalchemy import create_engine, text
        from sqlalchemy.orm import sessionmaker
        from sqlalchemy.pool import StaticPool
        import models
        import schemas
        from routers.scan import generate_review_endpoint, IST_TZ

        # 0) Verify SYSTEM_PROMPT and user_prompt replace old rules with new location rules
        sys_low = groq_service.SYSTEM_PROMPT.lower()
        self.assertNotIn("max 1-2 reviews", sys_low)
        self.assertIn("exactly 1 of the 3 reviews", sys_low)
        self.assertIn("other 2 reviews contain no location at all", sys_low)

        prompts_captured = []

        def capture_prompt(**kwargs):
            prompts_captured.append(kwargs["messages"][1]["content"])
            return _mock_groq_response(
                '["Polite staff and neat Haircut styling with zero rush made our entire salon visit relaxing, transparent, calm, and comfortable from greeting onward.", '
                '"Yahan Haircut service kaafi smooth raha aur wait bilkul kam tha, aur poori team ne har detail ko bahut ache se samjhaaya.", '
                '"Clean salon setup and punctual Haircut appointment overall kept the entire grooming visit well coordinated with clear guidance at the front counter."]'
            )

        with patch.object(groq_service.client.chat.completions, "create", side_effect=capture_prompt), \
             patch.object(groq_service, "_log_ai_event"):
            await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                city="Lucknow",
                area_locality="Gomti Nagar",
                allow_location_mention=False,
            )
            await groq_service.generate_reviews(
                business_name="Glow Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                city="Lucknow",
                area_locality="Gomti Nagar",
                allow_location_mention=True,
            )

        self.assertNotIn("Lucknow", prompts_captured[0])
        self.assertNotIn("Gomti Nagar", prompts_captured[0])
        self.assertIn("do not mention any locality or city name", prompts_captured[0].lower())

        self.assertIn("- City: Lucknow", prompts_captured[1])
        self.assertIn("- Area/locality: Gomti Nagar", prompts_captured[1])
        self.assertIn("exactly 1 of the 3 reviews", prompts_captured[1].lower())
        self.assertNotIn("max 1-2 reviews", prompts_captured[1].lower())

        # 1) DB test for IST calendar day budget, probability, and session persistence in ScanEvent.step_logs
        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        models.Base.metadata.create_all(
            bind=engine,
            tables=[
                models.User.__table__,
                models.Business.__table__,
                models.MenuItem.__table__,
                models.QRCode.__table__,
                models.GeneratedReviewHistory.__table__,
            ],
        )
        with engine.begin() as conn:
            conn.execute(text(
                "CREATE TABLE IF NOT EXISTS scan_events ("
                "id INTEGER PRIMARY KEY, qr_code_id INTEGER, business_id INTEGER, session_id TEXT, "
                "stage TEXT, qr_slug TEXT, step_logs JSON, redirected_to_google BOOLEAN, "
                "time_spent_seconds INTEGER, overall_rating INTEGER, food_rating INTEGER, "
                "service_rating INTEGER, atmosphere_rating INTEGER, selected_items TEXT, "
                "meal_type TEXT, price_range TEXT, seating_type TEXT, wait_time TEXT, "
                "review_variant INTEGER, review_text TEXT, language TEXT, was_negative BOOLEAN, "
                "device_type TEXT, user_agent TEXT, review_language TEXT, ip_hash TEXT, "
                "hour_of_day INTEGER, day_of_week INTEGER, scanned_at DATETIME, updated_at DATETIME)"
            ))
        SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
        db = SessionLocal()
        try:
            owner = models.User(email="ist@glow.com", full_name="IST", is_active=True, plan="premium")
            db.add(owner)
            db.commit()
            db.refresh(owner)

            biz = models.Business(
                owner_id=owner.id,
                name="Glow Salon",
                slug="glow-ist",
                category="salon",
                business_type="service",
                city="Lucknow",
                area_locality="Gomti Nagar",
            )
            db.add(biz)
            db.commit()
            db.refresh(biz)

            qr = models.QRCode(business_id=biz.id, label="Main", slug="glow-ist", is_active=True)
            db.add(qr)

            # Fix "now" to 2026-12-08 01:00 IST (= 2026-12-07 19:30 UTC).
            # Previous IST day: 2026-12-07 23:45 IST (= 2026-12-07 18:15 UTC) -> MUST NOT count today!
            # Same IST day:     2026-12-08 00:15 IST (= 2026-12-07 18:45 UTC) -> COUNTS today (1 of 2)!
            prev_ist_utc = datetime(2026, 12, 7, 18, 15, tzinfo=timezone.utc)
            same_ist_utc = datetime(2026, 12, 7, 18, 45, tzinfo=timezone.utc)
            fake_now_ist = datetime(2026, 12, 8, 1, 0, tzinfo=IST_TZ)

            db.add(models.ScanEvent(
                qr_code_id=qr.id,
                business_id=biz.id,
                session_id="prev-day-yes",
                step_logs={"location_mention": True},
                scanned_at=prev_ist_utc,
            ))
            db.add(models.ScanEvent(
                qr_code_id=qr.id,
                business_id=biz.id,
                session_id="same-day-yes-1",
                step_logs={"location_mention": True},
                scanned_at=same_ist_utc,
            ))
            s_allow = models.ScanEvent(
                qr_code_id=qr.id,
                business_id=biz.id,
                session_id="sess-allow-2",
                step_logs={},
                scanned_at=same_ist_utc,
            )
            s_over = models.ScanEvent(
                qr_code_id=qr.id,
                business_id=biz.id,
                session_id="sess-over-3",
                step_logs={},
                scanned_at=same_ist_utc,
            )
            db.add_all([s_allow, s_over])
            db.commit()

            seen_allow_flags = []

            async def fake_gen_reviews(**kwargs):
                seen_allow_flags.append(kwargs.get("allow_location_mention"))
                return {"reviews": ["r1", "r2", "r3"], "ai_generated_reviews": ["r1", "r2", "r3"]}

            with patch.dict(
                os.environ,
                {"LOCATION_MENTIONS_PER_DAY": "2", "LOCATION_MENTION_PROBABILITY": "1.0"},
                clear=False,
            ), patch("routers.scan._now_ist", return_value=fake_now_ist), \
                 patch("routers.scan.generate_reviews", side_effect=fake_gen_reviews):
                # 1) Budget used today = 1 (< 2) -> allowed! Decision persisted to s_allow.step_logs
                await generate_review_endpoint(
                    schemas.ReviewGenerationRequest(
                        qr_slug="glow-ist",
                        business_name="Glow Salon",
                        category="salon",
                        overall_rating=5,
                        selected_items=["Haircut"],
                        session_id="sess-allow-2",
                        is_refresh=False,
                    ),
                    db=db,
                )
                db.refresh(s_allow)
                self.assertEqual(s_allow.step_logs.get("location_mention"), True)

                # 2) Budget now = 2/2 -> new session sess-over-3 MUST NOT be allowed even with probability 1.0
                await generate_review_endpoint(
                    schemas.ReviewGenerationRequest(
                        qr_slug="glow-ist",
                        business_name="Glow Salon",
                        category="salon",
                        overall_rating=5,
                        selected_items=["Haircut"],
                        session_id="sess-over-3",
                        is_refresh=False,
                    ),
                    db=db,
                )
                db.refresh(s_over)
                self.assertEqual(s_over.step_logs.get("location_mention"), False)

                # 3) Refresh on s_allow KEEPS True even though budget is full and even if prob=0.0
                with patch.dict(os.environ, {"LOCATION_MENTION_PROBABILITY": "0.0"}, clear=False):
                    await generate_review_endpoint(
                        schemas.ReviewGenerationRequest(
                            qr_slug="glow-ist",
                            business_name="Glow Salon",
                            category="salon",
                            overall_rating=5,
                            selected_items=["Haircut"],
                            session_id="sess-allow-2",
                            is_refresh=True,
                        ),
                        db=db,
                    )
                # 4) Refresh on s_over KEEPS False even with prob=1.0
                await generate_review_endpoint(
                    schemas.ReviewGenerationRequest(
                        qr_slug="glow-ist",
                        business_name="Glow Salon",
                        category="salon",
                        overall_rating=5,
                        selected_items=["Haircut"],
                        session_id="sess-over-3",
                        is_refresh=True,
                    ),
                    db=db,
                )

            self.assertEqual(seen_allow_flags, [True, False, True, False])
        finally:
            db.close()
            engine.dispose()

    async def test_location_mention_validators_and_business_name_exemption(self):
        # 1) allow_location_mention=False rejects standalone city/area ("location_not_allowed"),
        #    keeps word-boundary safety ("goals" != "Goa"), and exempts business names containing city/area words.
        resp_not_allowed = _mock_groq_response(
            '["Good Haircut and polite staff at Lucknow Spice Kitchen today kept our entire grooming visit calm, punctual, and comfortable from greeting onward.", '
            '"Yahan Haircut achha tha par Lucknow mein traffic kaafi zyada laga, lekin studio ke andar sab staff kaafi cooperative aur friendly the.", '
            '"Clean chairs and steady Grooming in Gomti Nagar without delay made front counter booking simple and kept expectations transparent until billing today."]'
        )
        retry_not_allowed = _mock_groq_response(
            '["Haircut service yahan par kaafi smooth raha aur poore staff ne har minor requirement pe dhyan diya, jis se poori visit comfortable raha.", '
            '"Calm studio setup and punctual Grooming session for our goals delivered steady everyday quality alongside respectful communication from reception right throughout arrival."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=[resp_not_allowed, retry_not_allowed],
        ), patch.object(groq_service, "_log_ai_event") as mock_log_no_loc:
            dbg_no_loc = await groq_service.generate_reviews(
                business_name="Lucknow Spice Kitchen",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                city="Lucknow",
                area_locality="Gomti Nagar",
                allow_location_mention=False,
                return_debug=True,
            )

        self.assertEqual(len(dbg_no_loc["ai_generated_reviews"]), 3)
        self.assertIn("Lucknow Spice Kitchen", dbg_no_loc["reviews"][0])
        self.assertIn("location_not_allowed", dbg_no_loc["event_reason"])
        self.assertEqual(mock_log_no_loc.call_args.args[2], "success")

        # Word-boundary substring check when city="Goa" -> "goals" is allowed, standalone "Goa" is rejected
        goa_bad = _mock_groq_response(
            '["Focused salon care helped all my Haircut goals turn out really neat while friendly stylists maintained steady pacing throughout our grooming visit.", '
            '"Yahan Haircut achha raha aur goa mein bhi poore staff team kaafi polite tha, aur poore studio ki safai bhi bilkul sahi lagi.", '
            '"Tidy stations and calm Haircut service without any waiting made checking in completely smooth and kept our appointment pleasant right until checkout."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=goa_bad,
        ), patch.object(groq_service, "_log_ai_event") as mock_goa_log:
            dbg_goa = await groq_service.generate_reviews(
                business_name="Velvet Trim Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                city="Goa",
                allow_location_mention=False,
                return_debug=True,
            )
        self.assertIn("Haircut goals", dbg_goa["reviews"][0])
        self.assertEqual(dbg_goa["fallback_used_count"], 1)
        self.assertIn("location_not_allowed", mock_goa_log.call_args.args[3])

        # 2) allow_location_mention=True: rejects BOTH city+area in one review and >1 location in batch ("location_over_limit")
        both_and_extra = _mock_groq_response(
            '["Visited Gomti Nagar in Lucknow for a quick Haircut session where attentive stylists handled preferences calmly from greeting right through final billing.", '
            '"Yahan Gomti Nagar branch mein Haircut kaafi smooth aur fast raha, aur poore team ne har minor styling detail ache se follow ki.", '
            '"Friendly stylists gave a tidy Haircut in Lucknow this afternoon while keeping our entire scheduled grooming session relaxed, calm, orderly, and well paced."]'
        )
        retry_over_limit = _mock_groq_response(
            '["Clean styling chair and polite team for a neat Haircut created a genuinely pleasant routine visit with clear, transparent counter guidance at arrival.", '
            '"Steady Grooming service with calm hospitality throughout ensured our scheduled salon appointment finished right on time without any needless waiting or counter confusion."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=[both_and_extra, retry_over_limit],
        ), patch.object(groq_service, "_log_ai_event") as mock_log_over:
            dbg_over = await groq_service.generate_reviews(
                business_name="Velvet Trim Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                city="Lucknow",
                area_locality="Gomti Nagar",
                allow_location_mention=True,
                return_debug=True,
            )

        # Slot 1 rejected (both city+area), Slot 2 accepted (area only), Slot 3 rejected (2nd location in batch) -> replaced on retry
        self.assertIn("Gomti Nagar", dbg_over["reviews"][1])
        self.assertEqual(dbg_over["attempts_used"], 2)
        self.assertIn("slot1:location_over_limit", dbg_over["event_reason"])
        self.assertIn("slot3:location_over_limit", dbg_over["event_reason"])
        self.assertEqual(mock_log_over.call_args.args[2], "success")

        # 3) Overlapping area/city ("Noida Sector 18" vs "Noida") counts once, not as both city+area
        noida_overlap = _mock_groq_response(
            '["Polite staff and neat Haircut finish near Noida Sector 18 today made the whole visit relaxed, tidy, and easy from greeting onward.", '
            '"Yahan Haircut karwana kaafi smooth raha aur poore staff team ne poora dhyan diya, jis se poori appointment sach mein comfortable rahi.", '
            '"Quiet grooming chairs and quick Haircut session without needless delay delivered solid everyday value supported by thoughtful styling guidance at every step."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=noida_overlap,
        ), patch.object(groq_service, "_log_ai_event"):
            dbg_noida = await groq_service.generate_reviews(
                business_name="Velvet Trim Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                city="Noida",
                area_locality="Noida Sector 18",
                allow_location_mention=True,
                return_debug=True,
            )
        self.assertEqual(dbg_noida["attempts_used"], 1)
        self.assertEqual(dbg_noida["fallback_used_count"], 0)

    async def test_max_tokens_by_model_and_finish_reason_length_logging(self):
        class _FakeDI:
            def __init__(self, handler):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=handler))

        seen_di_max_tokens = []

        def di_gpt_oss_handler(**kwargs):
            seen_di_max_tokens.append(kwargs.get("max_tokens"))
            if len(seen_di_max_tokens) == 1:
                # Truncated partial JSON with finish_reason="length" -> logs finish_reason_length + json_parse_fail
                return SimpleNamespace(
                    choices=[SimpleNamespace(message=SimpleNamespace(content='["Broken truncated'), finish_reason="length")],
                    usage=None,
                )
            return _mock_groq_response(
                '["Polite staff and crisp Haircut grooming without any delay kept the entire salon appointment calm, well paced, tidy, and genuinely straightforward today.", '
                '"Yahan Haircut kaafi smooth raha aur poori team ka behaviour bhi kaafi helpful hai, aur har detail bina rush kiye complete raha.", '
                '"Clean stations and steady Haircut finish at this welcoming salon left a genuine positive impression with courteous front-desk handling throughout our visit."]'
            )

        with patch.dict(
            os.environ,
            {
                "DEEPINFRA_API_KEY": "di-key",
                "REVIEW_MODEL_PRIMARY": "openai/gpt-oss-120b",
            },
            clear=False,
        ), patch.object(groq_service, "_get_deepinfra_client", return_value=_FakeDI(di_gpt_oss_handler)), \
             patch.object(groq_service, "_log_ai_event") as mock_log:
            dbg = await groq_service.generate_reviews(
                business_name="Velvet Trim Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                return_debug=True,
            )

        self.assertEqual(seen_di_max_tokens, [1400, 1400])
        self.assertIn("finish_reason_length", dbg["event_reason"])
        self.assertIn("finish_reason_length", mock_log.call_args.args[3])

        # Partial regeneration on gpt-oss uses max_tokens=900
        seen_partial_tokens = []

        def groq_partial_oss(**kwargs):
            seen_partial_tokens.append(kwargs.get("max_tokens"))
            if len(seen_partial_tokens) == 1:
                return _mock_groq_response(
                    '["Clean Haircut service and polite staff at this salon kept the appointment organized, comfortable, calm, and steady from check-in to final trim.", '
                    '"Yahan Haircut kaafi accha tha aur poore staff team ka behaviour bhi bahut helpful aur cooperative hai poore grooming session ke dauraan.", '
                    '"This 4-star Haircut visit left us very satisfied today thanks to attentive stylists, calm pacing, helpful guidance, clear communication, and tidy grooming chairs."]'  # rejected by mentions_rating
                )
            return _mock_groq_response(
                '["Tidy styling station and courteous Haircut service today delivered steady salon quality while attentive stylists followed every grooming preference carefully and patiently."]'
            )

        with patch.dict(os.environ, {"DEEPINFRA_API_KEY": "", "REVIEW_MODEL_FALLBACK": "openai/gpt-oss-20b"}, clear=False), \
             patch.object(groq_service.client.chat.completions, "create", side_effect=groq_partial_oss), \
             patch.object(groq_service, "_log_ai_event"):
            await groq_service.generate_reviews(
                business_name="Velvet Trim Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
            )
        self.assertEqual(seen_partial_tokens, [1400, 900])

        # Non-reasoning Llama keeps max_tokens=660 on both full and partial calls
        seen_llama_tokens = []

        def groq_llama(**kwargs):
            seen_llama_tokens.append(kwargs.get("max_tokens"))
            if len(seen_llama_tokens) == 1:
                return _mock_groq_response(
                    '["Clean Haircut service and polite staff at this salon kept the appointment organized, comfortable, calm, and steady from check-in to final trim.", '
                    '"Yahan Haircut kaafi accha tha aur poore staff team ka behaviour bhi bahut helpful aur cooperative hai poore grooming session ke dauraan.", '
                    '"Rated 5/5 Haircut appointment at this clean studio with punctual reception support, calm pacing, polite guidance, tidy stations, and attentive chairside grooming care."]'
                )
            return _mock_groq_response(
                '["Prompt Haircut appointment with calm staff support ensured smooth handling from arrival onward while attentive, courteous stylists kept the final finish clean and neat."]'
            )

        with patch.dict(os.environ, {"DEEPINFRA_API_KEY": "", "REVIEW_MODEL_FALLBACK": "llama-3.3-70b-versatile"}, clear=False), \
             patch.object(groq_service.client.chat.completions, "create", side_effect=groq_llama), \
             patch.object(groq_service, "_log_ai_event"):
            await groq_service.generate_reviews(
                business_name="Velvet Trim Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
            )
        self.assertEqual(seen_llama_tokens, [660, 660])

    async def test_language_slot_typography_rating_items_invented_and_time_budget(self):
        # 1) wrong_language_slot: English slot with Hindi ("hai") rejected; English with "the"/"me" allowed;
        #    Hinglish slot with <3 conservative tokens rejected.
        bad_langs = _mock_groq_response(
            '["Good Haircut experience hai with polite staff for the me team who kept everything very calm, organized, and well paced throughout arrival.", '
            '"Haircut thoda quick tha with nice team, friendly greeting, clean tools, tidy chairs, polite staff, smooth checkout, calm pacing, and steady scheduling overall.", '
            '"Clean studio and gentle Haircut for the busy me schedule made routine grooming completely simple while stylists maintained attentive chairside care throughout."]'
        )
        fixed_langs = _mock_groq_response(
            '["Good Haircut care with polite stylists for the whole visit ensured crisp grooming results, smooth arrival handling, calm focus, and steady pacing today.", '
            '"Yahan Haircut kaafi smooth tha aur poore staff team ka supportive guidance bhi sach mein kaafi badhiya, calm, patient, aur polite hai."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=[bad_langs, fixed_langs],
        ), patch.object(groq_service, "_log_ai_event"):
            dbg_lang = await groq_service.generate_reviews(
                business_name="Velvet Trim Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                return_debug=True,
            )
        self.assertEqual(dbg_lang["attempts_used"], 2)
        self.assertIn("slot1:wrong_language_slot", dbg_lang["event_reason"])
        self.assertIn("slot2:wrong_language_slot", dbg_lang["event_reason"])
        self.assertIn("Clean studio and gentle Haircut for the busy me schedule", dbg_lang["reviews"][2])

        # 2) Typography normalization (em-dash -> ", ", en/non-breaking hyphen -> "-", curly quotes -> straight, emoji stripped)
        typo_resp = _mock_groq_response(
            '["It\u2019s a \u201cgreat\u201d Haircut\u2011style \u2014 very\u2013calm and neat 😊 with polite salon stylists guiding every practical step cleanly and smoothly from greeting until billing today.", '
            '"Yahan ka Haircut\u2010session aur staff\u2019s guidance sach mein kaafi badhiya hai 🎉 aur poori team ne har detail ko bahut ache se samjhaaya.", '
            '"Polite team\u2014clear Haircut guidance   without   waiting 👍 kept the whole salon appointment thoroughly relaxed, calm, tidy, comfortable, and well coordinated right through checkout."]'
        )
        with patch.object(groq_service.client.chat.completions, "create", return_value=typo_resp), \
             patch.object(groq_service, "_log_ai_event"):
            res_typo = await groq_service.generate_reviews(
                business_name="Velvet Trim Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
            )
        self.assertEqual(
            res_typo[0],
            'It\'s a "great" Haircut-style, very-calm and neat with polite salon stylists guiding every practical step cleanly and smoothly from greeting until billing today.',
        )
        self.assertEqual(
            res_typo[1],
            "Yahan ka Haircut-session aur staff's guidance sach mein kaafi badhiya hai aur poori team ne har detail ko bahut ache se samjhaaya.",
        )
        self.assertEqual(
            res_typo[2],
            "Polite team, clear Haircut guidance without waiting kept the whole salon appointment thoroughly relaxed, calm, tidy, comfortable, and well coordinated right through checkout.",
        )

        # 3) mentions_rating, too_many_items (>2), invented_specific (10-minute / 2 hours / Monday / birthday unless supplied)
        # Try targeted single rejections to confirm exact reason codes in event_reason
        r_rating = _mock_groq_response(
            '["Clean Haircut setup deserving a solid 4-star note alongside patient stylists, calm pacing, polite manners, and attentive chairside service from greeting onward.", '
            '"Yahan Haircut kaafi smooth tha aur poore staff team ka behaviour bhi bahut badhiya, calm, patient, aur respectful hai poore visit mein.", '
            '"Prompt Haircut care and calm styling room ensured steady pacing, polite front-desk reception support, neat tools, and crisp finishing without unnecessary counter delays."]'
        )
        with patch.object(groq_service.client.chat.completions, "create", return_value=r_rating), \
             patch.object(groq_service, "_log_ai_event") as m_rat:
            await groq_service.generate_reviews("Velvet Trim Salon", "salon", 5, ["Haircut"], business_type="service")
        self.assertIn("slot1:mentions_rating", m_rat.call_args.args[3])

        r_items = _mock_groq_response(
            '["Ordered Paneer Tikka, Dal Makhani, and Garlic Naan for dinner along with prompt table service, neat dining setup, and warm hospitality throughout.", '
            '"Yahan Paneer Tikka aur Dal Makhani kaafi badhiya tha aur poore dining team ki table service bhi kaafi tez, helpful, aur polite hai.", '
            '"Fresh Garlic Naan arrived warm with polite table service, keeping our dining pacing steady, pleasant, and relaxed across the entire evening meal."]'
        )
        with patch.object(groq_service.client.chat.completions, "create", return_value=r_items), \
             patch.object(groq_service, "_log_ai_event") as m_itm:
            await groq_service.generate_reviews(
                "Kesar Kitchen", "restaurant", 5, ["Paneer Tikka", "Dal Makhani", "Garlic Naan"],
                business_type="food", return_debug=True,
            )
        self.assertIn("slot1:too_many_items", m_itm.call_args.args[3])

        r_inv = _mock_groq_response(
            '["Waited in a 10-minute line before Paneer Tikka was served on Monday despite polite front-desk reception, warm greetings, and calm seating inside.", '
            '"Yahan Paneer Tikka kaafi badhiya aur tasty tha aur poore staff ka supportive behaviour poore dining ko kaafi comfortable aur smooth banata hai.", '
            '"Dal Makhani tasted good for an anniversary meal while friendly servers kept warm plates arriving cleanly without any confusion at our table."]'
        )
        with patch.object(groq_service.client.chat.completions, "create", return_value=r_inv), \
             patch.object(groq_service, "_log_ai_event") as m_inv:
            await groq_service.generate_reviews(
                "Kesar Kitchen", "restaurant", 5, ["Paneer Tikka", "Dal Makhani"], business_type="food"
            )
        self.assertIn("slot1:invented_specific", m_inv.call_args.args[3])
        self.assertIn("slot3:invented_specific", m_inv.call_args.args[3])

        # 4) Time budget (~20s): if budget expires after attempt 1 accepts 2 AI slots, return immediately with fallback for slot 3
        budget_calls = 0
        mono_values = iter([100.0, 100.1, 100.2, 125.0])  # > 20s before attempt 2

        def slow_first_attempt(**kwargs):
            nonlocal budget_calls
            budget_calls += 1
            return _mock_groq_response(
                '["Polite staff and crisp Haircut finish at Velvet Trim Salon made our entire visit unhurried, clean, and genuinely comfortable right through checkout.", '
                '"Yahan Haircut kaafi badhiya aur smooth tha aur poore staff team ka behaviour bhi sach mein bahut helpful, calm, aur cooperative hai.", '
                '"Great 5 star Haircut visit here with clean styling chairs, attentive team guidance, polite greetings, and calm scheduling across the appointment."]'  # Slot 3 rejected by mentions_rating
            )

        with patch.object(groq_service.client.chat.completions, "create", side_effect=slow_first_attempt), \
             patch.object(groq_service, "_monotonic_now", side_effect=lambda: next(mono_values, 130.0)), \
             patch.object(groq_service, "_log_ai_event") as m_budget:
            dbg_budget = await groq_service.generate_reviews(
                business_name="Velvet Trim Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                return_debug=True,
            )
        self.assertEqual(budget_calls, 1)
        self.assertEqual(dbg_budget["attempts_used"], 1)
        self.assertEqual(dbg_budget["fallback_used_count"], 1)
        self.assertIn("Polite staff and crisp Haircut finish", dbg_budget["reviews"][0])
        self.assertIn("time_budget_exceeded", m_budget.call_args.args[3])

    async def test_supplied_hindi_names_scrubbed_for_english_slot_and_seeds_clean(self):
        # 1) "Sharma Ji Ka Dhaba" / "Chai Ki Tapri" contain "Ka"/"Ki", which MUST be scrubbed before counting Hindi tokens.
        dhaba_ok = _mock_groq_response(
            '["Visited Sharma Ji Ka Dhaba and ordered Chai Ki Tapri with polite table staff today who served warm plates promptly without rushing us.", '
            '"Yahan Sharma Ji Ka Dhaba par Dal Tadka kaafi badhiya tha aur poore staff ka behaviour bhi sach mein bahut helpful aur polite hai.", '
            '"Prompt service and fresh Chai Ki Tapri kept the whole table satisfied while attentive servers maintained clean counters and steady pacing throughout."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=dhaba_ok,
        ), patch.object(groq_service, "_log_ai_event"):
            dbg_dhaba = await groq_service.generate_reviews(
                business_name="Sharma Ji Ka Dhaba",
                category="restaurant",
                business_type="food",
                overall_rating=5,
                selected_items=["Chai Ki Tapri", "Dal Tadka"],
                city="Kota",
                area_locality="Ki Road",
                return_debug=True,
            )
        self.assertEqual(dbg_dhaba["attempts_used"], 1)
        self.assertEqual(dbg_dhaba["fallback_used_count"], 0)
        self.assertEqual(len(dbg_dhaba["ai_generated_reviews"]), 3)

        # Un-supplied Hindi token in English slot still rejects
        dhaba_bad = _mock_groq_response(
            '["Sharma Ji Ka Dhaba served Chai Ki Tapri aur service was quick with courteous servers, tidy tables, and calm dining pacing throughout arrival.", '
            '"Yahan Sharma Ji Ka Dhaba mein Dal Tadka kaafi badhiya aur tasty tha aur sab log yahan par bahut polite aur attentive hain.", '
            '"Helpful staff and fresh Chai Ki Tapri overall made stopping by comfortable while friendly servers ensured hot plates arrived cleanly without delays."]'
        )
        with patch.object(groq_service.client.chat.completions, "create", return_value=dhaba_bad), \
             patch.object(groq_service, "_log_ai_event") as m_dhaba_bad:
            await groq_service.generate_reviews(
                business_name="Sharma Ji Ka Dhaba",
                category="restaurant",
                business_type="food",
                overall_rating=5,
                selected_items=["Chai Ki Tapri", "Dal Tadka"],
            )
        self.assertIn("slot1:wrong_language_slot", m_dhaba_bad.call_args.args[3])

        # 2) All categories/ratings emit ZERO life-event/day/numeric-time seeds in prompt
        forbidden_seed_terms = (
            "after work", "anniversary", "birthday", "wedding", "engagement",
            "reunion", "date night", "office party", "sunday", "weekend",
            "10 minutes", "10-minute", "team lunch", "family outing", "hectic work week",
        )
        captured_prompts = []

        def grab_prompt(**kwargs):
            captured_prompts.append(kwargs["messages"][1]["content"])
            return _mock_groq_response('["Bad mock tests."]')

        with patch.object(groq_service.client.chat.completions, "create", side_effect=grab_prompt), \
             patch.object(groq_service, "_log_ai_event"):
            for cat in ("restaurant", "salon", "spa", "gym", "hotel", "jewellery", "retail", "clinic", "education", "tax / ca firm"):
                captured_prompts.clear()
                for _ in range(3):
                    await groq_service.generate_reviews("Test Biz", cat, 4, ["Item One"], business_type="food" if cat == "restaurant" else "service")
                for p_txt in captured_prompts:
                    low_p = p_txt.lower()
                    for term in forbidden_seed_terms:
                        self.assertNotIn(term, low_p, msg=f"cat={cat} term={term}")

    async def test_primary_8s_timeout_and_circuit_breaker_policy(self):
        class _FakeDI:
            def __init__(self, handler):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=handler))

        di_calls = []
        groq_calls = []

        def di_402(**kwargs):
            di_calls.append(kwargs)
            err = RuntimeError("Error code: 402 - insufficient balance")
            err.status_code = 402
            raise err

        def groq_ok(**kwargs):
            groq_calls.append(kwargs)
            return _mock_groq_response(
                '["Polite staff and crisp Haircut grooming at Velvet Trim Salon kept our entire visit relaxed, orderly, and transparent from greeting until final checkout.", '
                '"Yahan Haircut kaafi smooth raha aur poore staff team ka behaviour bhi sach mein kaafi badhiya aur respectful hai poore visit mein.", '
                '"Clean styling setup and steady Haircut service without waiting delivered reliable everyday client comfort alongside helpful, calm grooming care at every step."]'
            )

        now_clock = 1000.0
        with patch.dict(os.environ, {"DEEPINFRA_API_KEY": "di-test-key"}, clear=False), \
             patch.object(groq_service, "_get_deepinfra_client", return_value=_FakeDI(di_402)), \
             patch.object(groq_service.client.chat.completions, "create", side_effect=groq_ok), \
             patch.object(groq_service, "_monotonic_now", side_effect=lambda: now_clock), \
             patch("services.email_service.send_groq_rate_limit_alert") as mock_alert, \
             patch.object(groq_service, "_log_ai_event"):
            # Call 1 hits 402 -> 8s timeout verified, opens circuit for 15 min (900s), sends 1 alert with NO key values
            await groq_service.generate_reviews("Velvet Trim Salon", "salon", 5, ["Haircut"], business_type="service")
            self.assertEqual(len(di_calls), 1)
            self.assertEqual(di_calls[0]["timeout"], 8.0)
            self.assertEqual(groq_calls[0]["timeout"], 15.0)
            mock_alert.assert_called_once()
            self.assertNotIn("di-test-key", " ".join(str(a) for a in mock_alert.call_args.args))

            # Call 2 at t+300s (within 900s) -> skips DeepInfra completely (still 1 call), goes directly to Groq
            now_clock = 1300.0
            await groq_service.generate_reviews("Velvet Trim Salon", "salon", 5, ["Haircut"], business_type="service")
            self.assertEqual(len(di_calls), 1)
            self.assertEqual(len(groq_calls), 2)

            # Call 3 at t+905s (after 15m cooldown) -> tries DeepInfra again, still 402, alert throttled (< 1 hour)
            now_clock = 1905.0
            await groq_service.generate_reviews("Velvet Trim Salon", "salon", 5, ["Haircut"], business_type="service")
            self.assertEqual(len(di_calls), 2)
            mock_alert.assert_called_once()

        # Test 2: 429 / 5xx / Timeout opens circuit for 60s (NOT 15m) with no auth alert
        groq_service._reset_primary_circuit_breaker()
        di_calls.clear()
        groq_calls.clear()

        def di_timeout(**kwargs):
            di_calls.append(kwargs)
            raise TimeoutError("Read timed out")

        now_clock = 5000.0
        with patch.dict(os.environ, {"DEEPINFRA_API_KEY": "di-test-key"}, clear=False), \
             patch.object(groq_service, "_get_deepinfra_client", return_value=_FakeDI(di_timeout)), \
             patch.object(groq_service.client.chat.completions, "create", side_effect=groq_ok), \
             patch.object(groq_service, "_monotonic_now", side_effect=lambda: now_clock), \
             patch("services.email_service.send_groq_rate_limit_alert") as mock_alert2, \
             patch.object(groq_service, "_log_ai_event"):
            await groq_service.generate_reviews("Velvet Trim Salon", "salon", 5, ["Haircut"], business_type="service")
            self.assertEqual(len(di_calls), 1)
            mock_alert2.assert_not_called()

            # At t+30s -> skipped
            now_clock = 5030.0
            await groq_service.generate_reviews("Velvet Trim Salon", "salon", 5, ["Haircut"], business_type="service")
            self.assertEqual(len(di_calls), 1)

            # At t+65s -> retried!
            now_clock = 5065.0
            await groq_service.generate_reviews("Velvet Trim Salon", "salon", 5, ["Haircut"], business_type="service")
            self.assertEqual(len(di_calls), 2)

    async def test_fallback_rotation_random_offset_and_no_batch_repeats(self):
        offsets = {groq_service._next_fallback_offset() for _ in range(40)}
        self.assertTrue(all(0 <= o < 9 for o in offsets))
        self.assertGreater(len(offsets), 1)

        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=RuntimeError("offline"),
        ), patch.object(groq_service, "_log_ai_event"), patch.object(
            groq_service, "_next_fallback_offset", side_effect=[1, 4, 7]
        ):
            r_biz1 = await groq_service.generate_reviews(
                "Cafe One", "cafe", 5, ["Espresso", "Croissant"], business_type="food", session_id="s1"
            )
            r_biz2 = await groq_service.generate_reviews(
                "Salon Two", "salon", 5, ["Haircut", "Spa"], business_type="service", session_id="s2"
            )
            r_biz3 = await groq_service.generate_reviews(
                "Clinic Three", "clinic", 5, ["Checkup", "Consult"], business_type="service", session_id="s3"
            )

        # Within each batch, all 3 reviews are unique
        for batch in (r_biz1, r_biz2, r_biz3):
            self.assertEqual(len(batch), 3)
            self.assertEqual(len({groq_service.normalize_review_text(x) for x in batch}), 3)

        # Verify distinct pool indices used within one batch even when starting offset=3
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=RuntimeError("offline"),
        ), patch.object(groq_service, "_log_ai_event"), patch.object(
            groq_service, "_next_fallback_offset", return_value=3
        ), patch.object(
            groq_service, "get_fallback_review", wraps=groq_service.get_fallback_review
        ) as spy_fb:
            await groq_service.generate_reviews(
                "Cafe One", "cafe", 5, ["Espresso", "Croissant"], business_type="food"
            )
        chosen_indices = [c.args[2] for c in spy_fb.call_args_list]
        self.assertEqual(len(chosen_indices), 3)
        self.assertEqual(len(set(chosen_indices)), 3)

        # Across businesses/sessions, different starting offsets yield different slot templates/openings
        openers_slot1 = {
            " ".join(b[0].lower().split()[:3]) for b in (r_biz1, r_biz2, r_biz3)
        }
        openers_slot2 = {
            " ".join(b[1].lower().split()[:3]) for b in (r_biz1, r_biz2, r_biz3)
        }
        openers_slot3 = {
            " ".join(b[2].lower().split()[:3]) for b in (r_biz1, r_biz2, r_biz3)
        }
        self.assertEqual(len(openers_slot1), 3)
        self.assertEqual(len(openers_slot2), 3)
        self.assertEqual(len(openers_slot3), 3)

    async def test_word_bounds_too_short_too_long_and_repeated_closer(self):
        # 1) <22 words -> too_short; >38 words (39-word multi-sentence that would pass <=40 truncation) -> too_long BEFORE truncation
        too_short_15w = "Clean Haircut setup and polite stylists made this short visit comfortable and steady today."
        too_long_39w = (
            "Quick Haircut and calm styling from attentive staff at Velvet Trim Salon. "
            "Every single corner felt clean and organized from arrival onward. "
            "Courteous front desk guidance kept our entire appointment moving smoothly without confusion or unnecessary counter delays today."
        )  # 39 words total (> 38), first 2 sentences = 22 words (< 40)
        good_s1 = (
            "Polite stylists at Velvet Trim Salon handled my Haircut calmly, keeping the chair tidy, tools sanitized, and explaining every styling preference clearly throughout."
        )
        good_s2 = (
            "Yahan Haircut karwana kaafi smooth raha aur poore staff team ka supportive behaviour bhi sach mein kaafi helpful, attentive, aur cooperative hai."
        )
        good_s3 = (
            "Clean studio stations and steady Haircut pacing gave our salon appointment comfortable rhythm with punctual front-desk reception coordination from check-in until final billing."
        )

        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=[
                _mock_groq_response(f'["{too_short_15w}", "{good_s2}", "{too_long_39w}"]'),
                _mock_groq_response(f'["{good_s1}", "{good_s3}"]'),
            ],
        ), patch.object(groq_service, "_log_ai_event") as mock_len_log:
            dbg_bounds = await groq_service.generate_reviews(
                business_name="Velvet Trim Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                return_debug=True,
            )

        self.assertEqual(dbg_bounds["attempts_used"], 2)
        self.assertEqual(dbg_bounds["fallback_used_count"], 0)
        self.assertIn("slot1:too_short", mock_len_log.call_args.args[3])
        self.assertIn("slot3:too_long", mock_len_log.call_args.args[3])
        self.assertTrue(all(22 <= len(r.split()) <= 38 for r in dbg_bounds["reviews"]))

        # 2) Negative stock closer cannot repeat across reviews in a batch (repeated_closer)
        dup_closer_batch = _mock_groq_response(
            '["Slow service during our Haircut visit made waiting feel needlessly endless while front counters stayed disorganized; probably won\'t be coming back after today.", '
            '"Beard Styling mein staff kaafi dheema tha aur coordination bhi poor raha; yahan par experience se kaafi disappoint hue, probably won\'t be coming back.", '
            '"Poor communication around Beard Styling left simple expectations unclear at reception while staff seemed hurried throughout; expected much better honestly from this salon."]'
        )
        distinct_closer_retry = _mock_groq_response(
            '["Beard Styling mein staff kaafi dheema tha aur coordination bhi weak raha; service ki speed aur attention pe serious dhyan dene ki zaroorat hai."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=[dup_closer_batch, distinct_closer_retry],
        ) as mock_closer, patch.object(groq_service, "_log_ai_event") as mock_closer_log:
            dbg_closer = await groq_service.generate_reviews(
                business_name="Velvet Trim Salon",
                category="salon",
                business_type="service",
                overall_rating=2,
                selected_items=["Haircut", "Beard Styling"],
                return_debug=True,
            )

        self.assertEqual(mock_closer.call_count, 2)
        self.assertEqual(dbg_closer["fallback_used_count"], 0)
        self.assertIn("slot2:repeated_closer", mock_closer_log.call_args.args[3])
        self.assertIn("expected much better honestly", dbg_closer["reviews"][2].lower())

    async def test_tone_validators_question_reader_address_brochure_and_scrub_exception(self):
        # 0) Prompt checks in SYSTEM_PROMPT and user_prompt
        sys_low = groq_service.SYSTEM_PROMPT.lower()
        for expected_sys in (
            "first person",
            "past tense",
            "kaam theek se ho gaya",
            "staff ka behaviour achha laga",
            "no questions",
        ):
            self.assertIn(expected_sys, sys_low)

        captured_prompts = []
        good_batch = _mock_groq_response(
            '["I ordered Paneer Tikka at Aap Ka Dhaba and the smoky spices tasted fresh while polite servers brought warm plates quickly to our table.", '
            '"Yahan Aap Ka Dhaba par Dal Makhani aur Aapke Special Thali ka taste achha laga, aur kaam theek se ho gaya bina wait kiye.", '
            '"I finished my meal with Garlic Naan at this dhaba and appreciated how promptly the kitchen team handled our dinner order cleanly."]'
        )

        def capture_good(**kwargs):
            captured_prompts.append(kwargs["messages"][1]["content"])
            return good_batch

        # 1) Scrub exception ("Aap Ka Dhaba", item "Aapke Special Thali") + existing good reviews pass on 1 attempt
        with patch.object(groq_service.client.chat.completions, "create", side_effect=capture_good), \
             patch.object(groq_service, "_log_ai_event"):
            dbg_good = await groq_service.generate_reviews(
                business_name="Aap Ka Dhaba",
                category="restaurant",
                business_type="food",
                overall_rating=5,
                selected_items=["Paneer Tikka", "Dal Makhani", "Aapke Special Thali", "Garlic Naan"],
                return_debug=True,
            )

        self.assertEqual(dbg_good["attempts_used"], 1)
        self.assertEqual(dbg_good["fallback_used_count"], 0)
        self.assertEqual(len(dbg_good["ai_generated_reviews"]), 3)
        up_low = captured_prompts[0].lower()
        self.assertIn("first person past tense", up_low)
        self.assertIn("kaam theek se ho gaya", up_low)
        self.assertIn("staff ka behaviour achha laga", up_low)

        # 2) has_question ("?"), addresses_reader (English "you"/"your" and Hinglish "aap"/"aapko"), brochure_tone rejected
        bad_tone_batch = _mock_groq_response(
            '["Why settle for less when craving Paneer Tikka? I stopped by Aap Ka Dhaba and enjoyed fresh food served calmly at our table.", '
            '"Aapko yahan Dal Makhani zaroor try karni chahiye aur aapke poore family ko bhi yahan ka taste aur service kaafi pasand aaya hoga.", '
            '"Experience unparalleled culinary journey and transformative hospitality that boosts confidence when trying Garlic Naan prepared at this dining counter."]'
        )
        # Verify each distinct reject code isolates on retry as well:
        retry_reader_en = _mock_groq_response(
            '["You will enjoy ordering Paneer Tikka at Aap Ka Dhaba because servers keep warm dishes arriving smoothly without delays at dinner.", '
            '"Yahan Aap Ka Dhaba par Dal Makhani ka taste bahut achha laga aur poore staff ka behaviour bhi poore samay kaafi polite aur helpful raha.", '
            '"I tried Garlic Naan with my dinner order and noticed crisp golden edges, mild butter flavour, and attentive table staff throughout our meal."]'
        )
        final_clean_s1 = _mock_groq_response(
            '["I ordered Paneer Tikka at Aap Ka Dhaba and noticed fresh smoky flavours alongside calm, polite service right from greeting to billing."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=[bad_tone_batch, retry_reader_en, final_clean_s1],
        ), patch.object(groq_service, "_log_ai_event") as mock_tone_log:
            dbg_tone = await groq_service.generate_reviews(
                business_name="Aap Ka Dhaba",
                category="restaurant",
                business_type="food",
                overall_rating=5,
                selected_items=["Paneer Tikka", "Dal Makhani", "Garlic Naan"],
                return_debug=True,
            )

        self.assertEqual(dbg_tone["attempts_used"], 3)
        self.assertEqual(dbg_tone["fallback_used_count"], 0)
        reason_str = mock_tone_log.call_args.args[3]
        self.assertIn("slot1:has_question", reason_str)
        self.assertIn("slot2:addresses_reader", reason_str)
        self.assertIn("slot3:brochure_tone", reason_str)
        self.assertIn("slot1:addresses_reader", reason_str)

        # Verify additional brochure words ("rigorous", "world-class", "purposeful") also trigger brochure_tone
        bad_brochure_words = _mock_groq_response(
            '["I observed rigorous preparation and purposeful plating behind Paneer Tikka while polite servers kept our dinner order running smoothly tonight.", '
            '"Yahan Aap Ka Dhaba par Dal Makhani ka taste sach mein bahut achha laga aur staff ka behaviour bhi bahut calm, helpful, aur respectful tha.", '
            '"I ordered Garlic Naan from this kitchen and experienced world-class dining comfort alongside crisp bread served hot to our table."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=bad_brochure_words,
        ), patch.object(groq_service, "_log_ai_event") as mock_broch_log:
            await groq_service.generate_reviews(
                business_name="Aap Ka Dhaba",
                category="restaurant",
                business_type="food",
                overall_rating=5,
                selected_items=["Paneer Tikka", "Dal Makhani", "Garlic Naan"],
            )
        broch_reason = mock_broch_log.call_args.args[3]
        self.assertIn("slot1:brochure_tone", broch_reason)
        self.assertIn("slot3:brochure_tone", broch_reason)

        # Verify "thank you" / "thanks to you" passes while "You should try this" is rejected
        thanks_ok_batch = _mock_groq_response(
            '["Thank you team, the haircut was neat and the stylist patiently listened to every detail before starting our appointment at the salon.", '
            '"Yahan Haircut karwana kaafi smooth raha aur staff ka behaviour achha laga, aur kaam theek se ho gaya bina kisi wait kiye.", '
            '"Thanks to you guys at the front desk, my Haircut styling session started on time and finished neatly without any unnecessary waiting delays today."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=thanks_ok_batch,
        ) as mock_thanks_ok, patch.object(groq_service, "_log_ai_event"):
            dbg_thanks = await groq_service.generate_reviews(
                business_name="Velvet Trim Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
                return_debug=True,
            )
        mock_thanks_ok.assert_called_once()
        self.assertEqual(dbg_thanks["fallback_used_count"], 0)

        you_should_try = _mock_groq_response(
            '["You should try this place because the haircut was neat and the stylist took steady care throughout the whole appointment here.", '
            '"Yahan Haircut karwana kaafi smooth raha aur staff ka behaviour achha laga, aur kaam theek se ho gaya bina kisi wait kiye.", '
            '"I booked my styling slot early and left happy with the clean scissor trim and calm service from the front desk."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=you_should_try,
        ), patch.object(groq_service, "_log_ai_event") as mock_you_log:
            await groq_service.generate_reviews(
                business_name="Velvet Trim Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut"],
            )
        self.assertIn("slot1:addresses_reader", mock_you_log.call_args.args[3])

    async def test_variety_friction_cap_descriptive_location_flowery_angles_and_hinglish(self):
        from sqlalchemy import create_engine, text
        from sqlalchemy.orm import sessionmaker
        from sqlalchemy.pool import StaticPool
        import models
        import schemas
        from routers.scan import generate_review_endpoint

        # 0) Prompt checks for plain language, Hinglish quality, and non-descriptive location rules
        sys_low = groq_service.SYSTEM_PROMPT.lower()
        for snippet in (
            "staff ne achhe se samjhaya",
            "queue thodi lambi thi",
            "material achha laga",
            "abhi satisfaction hai",
            "staff ki attentiveness ne",
            "located in",
            "impeccable",
        ):
            self.assertIn(snippet, sys_low)

        # 1) too_many_friction on rating 4 (second review mentioning wait/slow/busy/queue/crowded rejected)
        double_friction = _mock_groq_response(
            '["I ordered Paneer Tikka at Spice Garden and the food tasted fresh although the front counter felt slightly busy when we arrived.", '
            '"Yahan Spice Garden mein Dal Makhani achhi lagi lekin queue thodi lambi thi aur wait bhi kaafi der tak karna pada hamko.", '
            '"I had Garlic Naan with dinner and the servers kept everything polite, warm, clean, and timely right at our cozy wooden dining table."]'
        )
        clean_slot2_no_friction = _mock_groq_response(
            '["Yahan Spice Garden mein Dal Makhani ka taste achha laga aur poore staff ne hamare dinner order ko jaldi aur cleanly serve kiya."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=[double_friction, clean_slot2_no_friction],
        ), patch.object(groq_service, "_log_ai_event") as mock_fr_log:
            dbg_fr = await groq_service.generate_reviews(
                business_name="Spice Garden",
                category="restaurant",
                business_type="food",
                overall_rating=4,
                selected_items=["Paneer Tikka", "Dal Makhani", "Garlic Naan"],
                return_debug=True,
            )
        self.assertEqual(dbg_fr["attempts_used"], 2)
        self.assertEqual(dbg_fr["fallback_used_count"], 0)
        self.assertIn("slot2:too_many_friction", mock_fr_log.call_args.args[3])

        # Rating 2 is NOT restricted by too_many_friction (complaints can mention wait/slow across multiple reviews)
        rating2_multi_slow = _mock_groq_response(
            '["I waited a long time for Paneer Tikka because dinner service stayed very slow and servers seemed disorganized at the busy counter.", '
            '"Yahan Spice Garden mein Dal Makhani bahut late aaya kyunki lambi queue aur slow service ne poora dinner mood kharab kar diya.", '
            '"I ordered Garlic Naan and left quite unhappy after slow kitchen pacing delayed our warm dinner plates until everything turned completely cold."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            return_value=rating2_multi_slow,
        ) as mock_r2, patch.object(groq_service, "_log_ai_event"):
            dbg_r2 = await groq_service.generate_reviews(
                business_name="Spice Garden",
                category="restaurant",
                business_type="food",
                overall_rating=2,
                selected_items=["Paneer Tikka", "Dal Makhani", "Garlic Naan"],
                return_debug=True,
            )
        mock_r2.assert_called_once()
        self.assertEqual(dbg_r2["fallback_used_count"], 0)

        # 2) descriptive_location and flowery_words rejections vs customer-visit location acceptance
        bad_loc_flowery = _mock_groq_response(
            '["Located in Kothrud, Velvet Trim Salon gave me a neat Haircut with calm styling support from polite salon staff at arrival.", '
            '"Velvet Trim Salon mein Haircut karwaya aur yahan ka behaviour sach mein achha laga, aur kaam theek se ho gaya bina kisi rush ke.", '
            '"Situated in Kothrud, the Hair Spa service showed impeccable styling precision, calm room care, and effortless service from polite staff members."]'
        )
        bad_third_person_and_more_flowery = _mock_groq_response(
            '["Velvet Trim Salon is located in Kothrud and showcases chic Beard Styling alongside remarkable care during our entire afternoon grooming appointment today.", '
            '"The Hair Spa felt flawless and truly seamless, and it complements my weekly hair care routine at this neighborhood salon studio today."]'
        )
        clean_loc_plain = _mock_groq_response(
            '["I went to Velvet Trim Salon in Kothrud for a neat Haircut and liked how clearly the stylist followed every single instruction.", '
            '"I tried the Hair Spa here and appreciated the calm scalp massage, neat towel service, tidy chair, and steady care from staff."]'
        )
        with patch.object(
            groq_service.client.chat.completions,
            "create",
            side_effect=[bad_loc_flowery, bad_third_person_and_more_flowery, clean_loc_plain],
        ), patch.object(groq_service, "_log_ai_event") as mock_dl_log:
            dbg_dl = await groq_service.generate_reviews(
                business_name="Velvet Trim Salon",
                category="salon",
                business_type="service",
                overall_rating=5,
                selected_items=["Haircut", "Beard Styling", "Hair Spa"],
                city="Pune",
                area_locality="Kothrud",
                allow_location_mention=True,
                return_debug=True,
            )
        dl_reason = mock_dl_log.call_args.args[3]
        self.assertIn("slot1:descriptive_location", dl_reason)
        self.assertIn("slot3:descriptive_location", dl_reason)
        self.assertIn("slot3:flowery_words", dl_reason)
        self.assertEqual(dbg_dl["fallback_used_count"], 0)

        # 3) Distinct 3 angle seeds per category pool + refresh exclusion & friction theme/slot rotation persisted in ScanEvent.step_logs
        for cat, btype in (
            ("retail", "service"),
            ("restaurant", "food"),
            ("salon", "service"),
            ("clinic", "service"),
            ("coaching institute", "service"),
        ):
            seen_prompts = []

            def grab_angle(**kwargs):
                seen_prompts.append(kwargs["messages"][1]["content"])
                return _mock_groq_response(
                    '["I stopped by this business for Service One and noticed helpful staff, clear handling, calm attention, and tidy service right from greeting.", '
                    '"Yahan Service One ka kaam sach mein achha laga, aur staff ne achhe se samjhaya jis se poora kaam sahi aur smooth raha.", '
                    '"I picked Service One on my visit and left happy with the steady pace, fair price, clear guidance, and polite team."]'
                )

            with patch.object(groq_service.client.chat.completions, "create", side_effect=grab_angle), \
                 patch.object(groq_service, "_log_ai_event"):
                dbg_ang = await groq_service.generate_reviews(
                    business_name="Sample Biz",
                    category=cat,
                    business_type=btype,
                    overall_rating=4,
                    selected_items=["Service One"],
                    return_debug=True,
                )
            self.assertEqual(len(dbg_ang["used_aspects"]), 3)
            self.assertEqual(len(set(dbg_ang["used_aspects"])), 3)
            p_txt = seen_prompts[0]
            self.assertIn(f"Review 1 focus: {dbg_ang['used_aspects'][0]}", p_txt)
            self.assertIn(f"Review 2 focus: {dbg_ang['used_aspects'][1]}", p_txt)
            self.assertIn(f"Review 3 focus: {dbg_ang['used_aspects'][2]}", p_txt)

        # DB session test for ScanEvent.step_logs aspect + friction rotation on refresh (no schema change)
        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        models.Base.metadata.create_all(
            bind=engine,
            tables=[
                models.User.__table__,
                models.Business.__table__,
                models.MenuItem.__table__,
                models.QRCode.__table__,
                models.GeneratedReviewHistory.__table__,
            ],
        )
        with engine.begin() as conn:
            conn.execute(text(
                "CREATE TABLE IF NOT EXISTS scan_events ("
                "id INTEGER PRIMARY KEY, qr_code_id INTEGER, business_id INTEGER, session_id TEXT, "
                "stage TEXT, qr_slug TEXT, step_logs JSON, redirected_to_google BOOLEAN, "
                "time_spent_seconds INTEGER, overall_rating INTEGER, food_rating INTEGER, "
                "service_rating INTEGER, atmosphere_rating INTEGER, selected_items TEXT, "
                "meal_type TEXT, price_range TEXT, seating_type TEXT, wait_time TEXT, "
                "review_variant INTEGER, review_text TEXT, language TEXT, was_negative BOOLEAN, "
                "device_type TEXT, user_agent TEXT, review_language TEXT, ip_hash TEXT, "
                "hour_of_day INTEGER, day_of_week INTEGER, scanned_at DATETIME, updated_at DATETIME)"
            ))
        SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
        db = SessionLocal()
        try:
            owner = models.User(email="retail@glow.com", full_name="Retail", is_active=True, plan="premium")
            db.add(owner)
            db.commit()
            db.refresh(owner)
            biz = models.Business(
                owner_id=owner.id, name="Craft Retail Store", slug="craft-retail",
                category="retail", business_type="service", city="Pune", area_locality="FC Road",
            )
            db.add(biz)
            db.commit()
            db.refresh(biz)
            qr = models.QRCode(business_id=biz.id, label="Main", slug="craft-retail", is_active=True)
            db.add(qr)
            scan_row = models.ScanEvent(qr_code_id=qr.id, business_id=biz.id, session_id="retail-sess-1", step_logs={})
            db.add(scan_row)
            db.commit()

            batch_calls = 0

            def fake_retail_batches(**kwargs):
                nonlocal batch_calls
                batch_calls += 1
                if batch_calls == 1:
                    return _mock_groq_response(
                        '["I picked a Cotton Tote at Craft Retail Store and liked the stitching quality, strong handle, and calm help from counter staff.", '
                        '"Yahan Craft Retail Store par Cotton Tote dekha, material achha laga aur staff ne achhe se samjhaya bina kisi rush ke yahan.", '
                        '"I bought two Canvas Bags at the counter and found billing simple, packing neat, colors varied, and prices completely fair and clear today."]'
                    )
                return _mock_groq_response(
                    '["I checked out Canvas Bags at Craft Retail Store and appreciated how clearly polite staff explained durability and everyday bag care details.", '
                    '"Craft Retail Store par Cotton Tote kharida aur design variety bahut achhi lagi, aur yahan ke staff ka behaviour bhi polite aur calm tha.", '
                    '"My purchase of a Canvas Bag went smoothly with quick billing, sturdy neat packing, and polite counter assistance throughout my entire store visit today."]'
                )

            with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_retail_batches), \
                 patch.object(groq_service, "_log_ai_event"):
                await generate_review_endpoint(
                    schemas.ReviewGenerationRequest(
                        qr_slug="craft-retail",
                        business_name="Craft Retail Store",
                        category="retail",
                        overall_rating=4,
                        selected_items=["Cotton Tote", "Canvas Bag"],
                        session_id="retail-sess-1",
                        is_refresh=False,
                    ),
                    db=db,
                )
                db.refresh(scan_row)
                batch1_aspects = list(scan_row.step_logs.get("used_aspects") or [])
                batch1_fr_themes = list(scan_row.step_logs.get("used_friction_themes") or [])
                batch1_fr_slot = scan_row.step_logs.get("last_friction_slot")
                self.assertEqual(len(batch1_aspects), 3)
                self.assertEqual(len(batch1_fr_themes), 1)
                self.assertIn(batch1_fr_slot, (0, 1, 2))

                await generate_review_endpoint(
                    schemas.ReviewGenerationRequest(
                        qr_slug="craft-retail",
                        business_name="Craft Retail Store",
                        category="retail",
                        overall_rating=4,
                        selected_items=["Cotton Tote", "Canvas Bag"],
                        session_id="retail-sess-1",
                        is_refresh=True,
                        previous_reviews=[],
                    ),
                    db=db,
                )
                db.refresh(scan_row)
                all_aspects = list(scan_row.step_logs.get("used_aspects") or [])
                all_fr_themes = list(scan_row.step_logs.get("used_friction_themes") or [])
                batch2_fr_slot = scan_row.step_logs.get("last_friction_slot")

                # Batch 2 aspects are all new and disjoint from Batch 1; friction theme and slot rotated
                self.assertEqual(len(all_aspects), 6)
                self.assertEqual(len(set(all_aspects)), 6)
                self.assertEqual(len(all_fr_themes), 2)
                self.assertEqual(len(set(all_fr_themes)), 2)
                self.assertNotEqual(batch2_fr_slot, batch1_fr_slot)
        finally:
            db.close()
            engine.dispose()

    async def test_aspect_pool_3_refreshes_oldest_reuse_and_no_duplicates_all_pools(self):
        from sqlalchemy import create_engine, text
        from sqlalchemy.orm import sessionmaker
        from sqlalchemy.pool import StaticPool
        import models
        import schemas
        from routers.scan import generate_review_endpoint

        # 1) Direct test: when <3 unused aspects remain (or 0 remain), _select_distinct_aspects reuses oldest excluded first
        sample_pool = ["a0", "a1", "a2", "a3", "a4", "a5", "a6"]
        pick_one_left = groq_service._select_distinct_aspects(sample_pool, excluded_aspects=["a0", "a1", "a2", "a3", "a4", "a5"])
        self.assertEqual(len(pick_one_left), 3)
        self.assertEqual(len(set(pick_one_left)), 3)
        self.assertEqual(pick_one_left, ["a6", "a0", "a1"])

        pick_zero_left = groq_service._select_distinct_aspects(sample_pool, excluded_aspects=["a2", "a3", "a4", "a5", "a6", "a0", "a1"])
        self.assertEqual(pick_zero_left, ["a2", "a3", "a4"])

        # 2) Simulate 1 initial + 3 refreshes in one DB session across EVERY aspect pool
        pool_cases = [
            ("retail", "retail", "service"),
            ("food", "restaurant", "food"),
            ("salon", "salon", "service"),
            ("clinic", "clinic", "service"),
            ("coaching", "coaching institute", "service"),
            ("default", "gym", "service"),
        ]

        engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
        models.Base.metadata.create_all(
            bind=engine,
            tables=[
                models.User.__table__,
                models.Business.__table__,
                models.MenuItem.__table__,
                models.QRCode.__table__,
                models.GeneratedReviewHistory.__table__,
            ],
        )
        with engine.begin() as conn:
            conn.execute(text(
                "CREATE TABLE IF NOT EXISTS scan_events ("
                "id INTEGER PRIMARY KEY, qr_code_id INTEGER, business_id INTEGER, session_id TEXT, "
                "stage TEXT, qr_slug TEXT, step_logs JSON, redirected_to_google BOOLEAN, "
                "time_spent_seconds INTEGER, overall_rating INTEGER, food_rating INTEGER, "
                "service_rating INTEGER, atmosphere_rating INTEGER, selected_items TEXT, "
                "meal_type TEXT, price_range TEXT, seating_type TEXT, wait_time TEXT, "
                "review_variant INTEGER, review_text TEXT, language TEXT, was_negative BOOLEAN, "
                "device_type TEXT, user_agent TEXT, review_language TEXT, ip_hash TEXT, "
                "hour_of_day INTEGER, day_of_week INTEGER, scanned_at DATETIME, updated_at DATETIME)"
            ))
        SessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=engine)
        db = SessionLocal()
        try:
            owner = models.User(email="pools@glow.com", full_name="Owner", is_active=True, plan="premium")
            db.add(owner)
            db.commit()
            db.refresh(owner)

            for idx, (expected_pool_key, cat_name, btype) in enumerate(pool_cases):
                slug = f"pool-{expected_pool_key}-{idx}"
                sess_id = f"sess-{expected_pool_key}-{idx}"
                biz = models.Business(
                    owner_id=owner.id, name=f"Biz {expected_pool_key}", slug=slug,
                    category=cat_name, business_type=btype, city="Pune", area_locality="Kothrud",
                )
                db.add(biz)
                db.commit()
                db.refresh(biz)
                qr = models.QRCode(business_id=biz.id, label="Main", slug=slug, is_active=True)
                db.add(qr)
                scan_row = models.ScanEvent(qr_code_id=qr.id, business_id=biz.id, session_id=sess_id, step_logs={})
                db.add(scan_row)
                db.commit()

                batches_focuses: list[list[str]] = []
                distinct_batches = [
                    (
                        f'["I went to Biz {expected_pool_key} for Service Alpha and appreciated how calm front counter staff explained scheduling details very clearly without hurry today.", '
                        f'"Yahan Service Beta ka poora kaam bahut achha laga, aur poore staff team ne har step ko bahut achhe se aur calmly samjhaya visit mein.", '
                        f'"I selected Service Gamma on arrival and felt really glad about the steady pace, fair price, tidy desk, and helpful reception guidance today."]'
                    ),
                    (
                        f'["Morning appointment for Service Beta worked smoothly because desk coordinators verified every basic record accurately and kept paperwork simple right from start today.", '
                        f'"Maine Service Gamma ke liye slot booking ki, aur poori team ka behaviour kaafi cooperative aur respectful raha bina kisi rush ke yahan.", '
                        f'"Choosing Service Alpha turned out reliable thanks to punctual handling, tidy stations, warm hospitality, and clear billing answers before leaving the front desk today."]'
                    ),
                    (
                        f'["Afternoon check-in around Service Gamma stayed pleasant since polite assistants answered basic questions directly and kept counters very neatly organized from arrival onward.", '
                        f'"Yahan par Service Alpha lena kaafi sahi raha, aur unhone aakhir tak har zaroori instruction bilkul seedhe aur bade aaram se sabko batayi.", '
                        f'"Completing Service Beta felt straightforward as experienced specialists maintained steady attention, transparent timing, clean setup, and patient manners right throughout our scheduled visit."]'
                    ),
                    (
                        f'["Evening trip involving Service Alpha left a calm impression where friendly desk helpers confirmed preferences promptly and delivered tidy outcomes without extra fuss.", '
                        f'"Poore visit ke dauraan Service Beta ke liye unhone bahut dhyan se guide kiya aur saara kaam theek se ho gaya bina confusion ke.", '
                        f'"Opting for Service Gamma brought dependable quality alongside respectful conversation, clean organization, clear updates, and fair value at final billing checkout today."]'
                    ),
                ]

                def fake_prompt_capture(**kwargs):
                    prompt_txt = kwargs["messages"][1]["content"]
                    f1 = next(ln.split("Review 1 focus:", 1)[1].strip() for ln in prompt_txt.splitlines() if ln.startswith("- Review 1 focus:"))
                    f2 = next(ln.split("Review 2 focus:", 1)[1].strip() for ln in prompt_txt.splitlines() if ln.startswith("- Review 2 focus:"))
                    f3 = next(ln.split("Review 3 focus:", 1)[1].strip() for ln in prompt_txt.splitlines() if ln.startswith("- Review 3 focus:"))
                    batches_focuses.append([f1, f2, f3])
                    idx_b = (len(batches_focuses) - 1) % len(distinct_batches)
                    return _mock_groq_response(distinct_batches[idx_b])

                with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_prompt_capture), \
                     patch.object(groq_service, "_log_ai_event"):
                    for step_idx in range(4):  # 1 initial + 3 refreshes
                        await generate_review_endpoint(
                            schemas.ReviewGenerationRequest(
                                qr_slug=slug,
                                business_name=f"Biz {expected_pool_key}",
                                category=cat_name,
                                overall_rating=5,
                                selected_items=["Service Alpha", "Service Beta", "Service Gamma"],
                                session_id=sess_id,
                                is_refresh=(step_idx > 0),
                                previous_reviews=[],
                            ),
                            db=db,
                        )

                self.assertEqual(len(batches_focuses), 4)
                expected_pool = set(groq_service._ASPECT_POOLS[expected_pool_key])
                for b_idx, batch in enumerate(batches_focuses):
                    self.assertEqual(len(batch), 3, msg=f"{expected_pool_key} batch {b_idx}")
                    self.assertTrue(all(a.strip() for a in batch), msg=f"{expected_pool_key} batch {b_idx}")
                    self.assertEqual(len(set(batch)), 3, msg=f"{expected_pool_key} batch {b_idx}")
                    self.assertTrue(set(batch).issubset(expected_pool), msg=f"{expected_pool_key} batch {b_idx}")
                # No aspect repeats in consecutive batches across all 3 refreshes
                for prev_b, next_b in zip(batches_focuses, batches_focuses[1:]):
                    self.assertEqual(set(prev_b) & set(next_b), set(), msg=f"{expected_pool_key}: {prev_b} vs {next_b}")
        finally:
            db.close()
            engine.dispose()


if __name__ == "__main__":
    unittest.main()
