import os
import socket
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("GROQ_API_KEY", "test-mock-key")
BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from services import groq_service, maps_lookup, places_service  # noqa: E402
from routers import analytics, onboarding, scan  # noqa: E402
import schemas  # noqa: E402


def _mock_groq_response(payload_text: str):
    choice = SimpleNamespace(
        message=SimpleNamespace(content=payload_text),
        finish_reason="stop",
    )
    return SimpleNamespace(choices=[choice], usage=None)


def _public_dns(host, port, type=None):
    return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("142.250.190.14", 443))]


class TestStage2OnboardingAndGroq(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        maps_lookup.reset_lookup_state()

    async def test_unknown_category_prompt_has_no_food_words(self):
        captured = {}

        def fake_create(**kwargs):
            captured["user_prompt"] = kwargs["messages"][1]["content"]
            return _mock_groq_response(
                '["Great grooming care for our dog, very patient staff during Full Bath session.", '
                '"Staff ne kaafi ache se handle kiya aur Full Bath ke baad grooming clean tha.", '
                '"Clean facility and gentle handling throughout our Full Bath appointment here."]'
            )

        with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_create), \
             patch.object(groq_service, "_log_ai_event"):
            result = await groq_service.generate_reviews(
                business_name="Paws & Claws",
                category="other",
                category_label="Pet Grooming",
                business_type="service",
                overall_rating=5,
                selected_items=["Full Bath"],
                plan="basic",
                return_debug=True,
            )

        prompt = captured["user_prompt"].lower()
        self.assertIn("pet grooming", prompt)
        self.assertNotIn("anniversary dinner", prompt)
        self.assertNotIn("team lunch", prompt)
        self.assertNotIn("the food was cold", prompt)
        self.assertIn("food, meal, dinner, dish, order, menu", prompt)
        self.assertEqual(len(result["reviews"]), 3)
        self.assertEqual(set(result["avoid_words"]), {"food", "meal", "dinner", "dish", "order", "menu"})

    async def test_custom_labels_barber_spare_parts_gymnastics_get_generic_context(self):
        for label in ("Barber Shop", "Spare Parts", "Gymnastics Club"):
            ctx = groq_service.get_category_context("other", category_label=label, business_type="service")
            self.assertEqual(ctx["place_word"], "business", msg=label)
            self.assertEqual(set(ctx["avoid_words"]), {"food", "meal", "dinner", "dish", "order", "menu"}, msg=label)

            # Even without category="other", word-boundary matching must not confuse Barber->bar, Spare->spa, Gymnastics->gym
            direct_ctx = groq_service.get_category_context(label, business_type="service")
            self.assertEqual(direct_ctx["place_word"], "business", msg=label)

            captured = {}

            def fake_create(**kwargs):
                captured["user_prompt"] = kwargs["messages"][1]["content"]
                return _mock_groq_response(
                    '["Clean setup and courteous staff throughout our Standard Service visit.", '
                    '"Standard Service kaafi smooth tha aur staff bhi helpful raha.", '
                    '"Good experience overall with Standard Service at this place."]'
                )

            with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_create), \
                 patch.object(groq_service, "_log_ai_event"):
                result = await groq_service.generate_reviews(
                    business_name="Test Co",
                    category="other",
                    category_label=label,
                    business_type="service",
                    overall_rating=5,
                    selected_items=["Standard Service"],
                    plan="basic",
                    return_debug=True,
                )

            self.assertEqual(result["place_word"], "business")
            self.assertIn(label.lower(), captured["user_prompt"].lower())

    async def test_negative_star_nonfood_prompt_has_no_food_words(self):
        for rating in (1, 2):
            captured = {}

            def fake_create(**kwargs):
                captured["user_prompt"] = kwargs["messages"][1]["content"]
                return _mock_groq_response(
                    '["Service was slow and staff seemed unorganized during our Haircut visit today.", '
                    '"Appointment kaafi late hua aur Haircut ke time staff bhi cooperative nahi tha.", '
                    '"Expected much better service quality for Haircut given the pricing here."]'
                )

            with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_create), \
                 patch.object(groq_service, "_log_ai_event"):
                await groq_service.generate_reviews(
                    business_name="Style Studio",
                    category="salon",
                    overall_rating=rating,
                    selected_items=["Haircut"],
                    plan="basic",
                    return_debug=True,
                )

            prompt = captured["user_prompt"].lower()
            self.assertNotIn("the food was cold", prompt)
            self.assertNotIn("cold food", prompt)
            self.assertNotIn("food quality", prompt)
            self.assertNotIn("wrong order", prompt)
            self.assertNotIn("waited way too long for the order", prompt)

    async def test_all_retries_matching_food_re_use_fallback(self):
        calls = 0

        def fake_food_create(**kwargs):
            nonlocal calls
            calls += 1
            return _mock_groq_response(
                '["The food and menu dishes here were amazing, loved the seating ambience.", '
                '"Tasty food options on the menu, great ambience and dishes overall.", '
                '"Really enjoyed the food taste, menu variety, and seating ambience here."]'
            )

        with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_food_create), \
             patch.object(groq_service, "_log_ai_event"), \
             patch.object(groq_service, "_next_fallback_offset", return_value=0):
            reviews = await groq_service.generate_reviews(
                business_name="Paws & Claws",
                category="other",
                category_label="Pet Grooming",
                business_type="service",
                overall_rating=5,
                selected_items=["Full Bath"],
                plan="basic",
            )

        self.assertEqual(calls, 3)
        self.assertEqual(len(reviews), 3)
        expected0 = groq_service.get_fallback_review("Paws & Claws", "english", 0, ["Full Bath"])
        self.assertEqual(reviews[0], expected0)
        for review in reviews:
            self.assertNotRegex(review, r"\b(dishes|menu|seating|ambience|food|taste)\b")

    async def test_null_business_type_keeps_house_of_aadayein_behaviour(self):
        captured = {}

        def fake_create(**kwargs):
            captured["user_prompt"] = kwargs["messages"][1]["content"]
            return _mock_groq_response(
                '["Beautiful Bridal Set designs and patient staff who showed multiple options.", '
                '"Bridal Set ki craftsmanship kaafi achi lagi, staff helpful tha.", '
                '"Picked a Bridal Set for a family function and liked the finishing."]'
            )

        with patch.object(groq_service.client.chat.completions, "create", side_effect=fake_create), \
             patch.object(groq_service, "_log_ai_event"):
            result = await groq_service.generate_reviews(
                business_name="House of Aadayein",
                category="Jewellery & Fashion Accessories",
                category_label=None,
                business_type=None,
                overall_rating=5,
                selected_items=["Bridal Set"],
                plan="basic",
                return_debug=True,
            )

        self.assertEqual(len(result["reviews"]), 3)
        self.assertIn("Jewellery & Fashion Accessories", captured["user_prompt"])
        self.assertNotIn("Specific business type:", captured["user_prompt"])

        fake_qr = SimpleNamespace(business_id=1, is_active=True, slug="house-of-aadayein-a4d823")
        fake_biz = SimpleNamespace(
            id=1,
            owner_id=1,
            name="House of Aadayein",
            tagline="Bridal Jewellery",
            primary_color="#2F5FE0",
            logo_url=None,
            address="Gomti Nagar",
            city="Lucknow",
            website_url="",
            instagram_url="",
            google_review_url="https://g.page/r/test",
            menu_items=[],
            highlighted_dishes="Bridal Set",
            category="Jewellery & Fashion Accessories",
            category_label=None,
            business_type=None,
            negative_filter_enabled=True,
            review_language="english",
            ai_variant_count=3,
            welcome_message="",
            animation_style="glow_float",
            seasonal_theme=None,
            particle_intensity=5,
            menu_data=None,
        )
        fake_owner = SimpleNamespace(id=1, plan="premium", trial_ends_at=None)

        db = MagicMock()
        db.query.return_value.filter.return_value.first.side_effect = [fake_qr, fake_biz, fake_owner]
        qr_payload = scan.get_qr_page_data("house-of-aadayein-a4d823", db=db)
        self.assertEqual(qr_payload["business_category"], "Jewellery & Fashion Accessories")
        self.assertIsNone(qr_payload["business_type"])
        self.assertIsNone(qr_payload["category_label"])

    def test_analytics_ai_insights_uses_business_category_label(self):
        fake_biz = SimpleNamespace(
            id=9,
            name="Zen Flow",
            city="Pune",
            category="other",
            category_label="Yoga Studio",
            business_type="service",
        )
        captured = {}
        fake_client = MagicMock()

        def fake_create(**kwargs):
            captured["prompt"] = kwargs["messages"][0]["content"]
            return _mock_groq_response('{"problems": [], "strengths": []}')

        fake_client.chat.completions.create.side_effect = fake_create

        db = MagicMock()
        db.query.return_value.filter.return_value.first.return_value = None
        db.query.return_value.filter.return_value.all.return_value = []
        db.query.return_value.filter.return_value.limit.return_value.all.return_value = []

        with patch.object(analytics, "get_business", return_value=fake_biz), \
             patch.object(analytics, "get_groq_client", return_value=fake_client):
            res = analytics.ai_insights(user=SimpleNamespace(id=1, plan="premium"), db=db)

        self.assertIn("Yoga Studio", captured["prompt"])
        self.assertNotIn("restaurant business analyst", captured["prompt"].lower())
        self.assertNotIn("avg food rating", captured["prompt"].lower())
        self.assertIn("problems", res)

    def test_lookup_url_validation_ssrf_rules(self):
        bad_urls = [
            "http://maps.app.goo.gl/abc",                 # http rejected (https only)
            "https://evil.com/google.com/maps",           # substring path trick rejected
            "https://google.com.evil.com/maps",           # endswith/suffix host trick rejected
            "https://notmaps.google.com/maps",            # subdomain trick rejected
            "https://user:pass@maps.google.com/maps",     # userinfo rejected
            "https://user@g.page/shop",                   # username rejected
            "https://maps.google.com:8443/maps",          # custom port rejected
            "https://maps.app.goo.gl:443/abc",            # explicit port rejected
            "http://127.0.0.1:8000/maps",                 # IP + http rejected
            "https://google.com/search?q=something",      # non-maps path rejected
            "ftp://maps.google.com/maps",                 # non-https scheme rejected
            "https://search.google.com/search?q=test",    # non-writereview path on search.google.com rejected
            "https://search.google.com/",                 # root path on search.google.com rejected
        ]
        for uid, bad_url in enumerate(bad_urls, start=1):
            with patch.object(maps_lookup.places_service, "text_search_place") as mock_ts:
                called_http = []
                res = maps_lookup.lookup_business_from_maps(
                    user_id=100 + uid,
                    url=bad_url,
                    http_get=lambda *a, **kw: called_http.append(a[0]),
                    dns_resolver=_public_dns,
                )
                self.assertFalse(res["found"], msg=bad_url)
                self.assertEqual(called_http, [], msg=bad_url)
                mock_ts.assert_not_called()

    def test_lookup_blocks_private_loopback_and_link_local_dns_ips(self):
        blocked_ips = [
            ("127.0.0.1", socket.AF_INET),
            ("10.0.0.5", socket.AF_INET),
            ("172.16.0.1", socket.AF_INET),
            ("192.168.1.10", socket.AF_INET),
            ("169.254.169.254", socket.AF_INET),
            ("::1", socket.AF_INET6),
            ("fc00::1", socket.AF_INET6),
            ("fd12:3456::1", socket.AF_INET6),
        ]
        for idx, (ip_val, family) in enumerate(blocked_ips, start=1):
            called_http = []

            def fake_dns(host, port, type=None, _ip=ip_val, _fam=family):
                return [(_fam, socket.SOCK_STREAM, 6, "", (_ip, 443))]

            res = maps_lookup.lookup_business_from_maps(
                user_id=200 + idx,
                url="https://maps.app.goo.gl/test",
                http_get=lambda *a, **kw: called_http.append(a[0]),
                dns_resolver=fake_dns,
            )
            self.assertFalse(res["found"], msg=ip_val)
            self.assertIn("blocked", res["reason"].lower(), msg=ip_val)
            self.assertEqual(called_http, [], msg=ip_val)

    def test_lookup_rejects_untrusted_redirect_and_excess_redirects(self):
        fetched_urls = []

        def fake_redirect_to_evil(url, **kwargs):
            fetched_urls.append(url)
            return SimpleNamespace(status_code=302, headers={"Location": "https://evil.com/steal"}, close=lambda: None)

        res = maps_lookup.lookup_business_from_maps(
            user_id=2,
            url="https://maps.app.goo.gl/abc123",
            http_get=fake_redirect_to_evil,
            dns_resolver=_public_dns,
        )
        self.assertFalse(res["found"])
        self.assertIn("outside", res["reason"].lower())
        self.assertEqual(fetched_urls, ["https://maps.app.goo.gl/abc123"])

        def infinite_google_redirects(url, **kwargs):
            return SimpleNamespace(status_code=302, headers={"Location": "https://maps.app.goo.gl/next"}, close=lambda: None)

        res2 = maps_lookup.lookup_business_from_maps(
            user_id=2,
            url="https://maps.app.goo.gl/loop",
            http_get=infinite_google_redirects,
            dns_resolver=_public_dns,
        )
        self.assertFalse(res2["found"])
        self.assertIn("too many redirects", res2["reason"].lower())

    def test_lookup_caps_content_length_and_allows_large_chunked_response(self):
        def huge_content_length(url, **kwargs):
            return SimpleNamespace(
                status_code=200,
                headers={"Content-Length": str(maps_lookup.MAX_RESPONSE_BYTES + 100)},
                close=lambda: None,
            )

        res = maps_lookup.lookup_business_from_maps(
            user_id=30,
            url="https://www.google.com/maps/place/Test",
            http_get=huge_content_length,
            dns_resolver=_public_dns,
        )
        self.assertFalse(res["found"])
        self.assertIn("size", res["reason"].lower())

        def large_chunked_page(url, **kwargs):
            return SimpleNamespace(
                status_code=200,
                headers={"Transfer-Encoding": "chunked"},
                iter_content=lambda chunk_size=8192: [b"x" * (maps_lookup.MAX_RESPONSE_BYTES + 4096)],
                close=lambda: None,
            )

        resolved_url, err = maps_lookup.resolve_google_maps_url(
            "https://www.google.com/maps/place/Large+Place/@26.85,80.95,17z",
            http_get=large_chunked_page,
            dns_resolver=_public_dns,
        )
        self.assertIsNone(err)
        self.assertEqual(resolved_url, "https://www.google.com/maps/place/Large+Place/@26.85,80.95,17z")

    def test_lookup_writereview_placeid_short_circuit_and_gpage_redirect(self):
        mock_details = {
            "id": "ChIJxxx",
            "displayName": {"text": "Direct Review Business"},
            "rating": 4.8,
            "userRatingCount": 42,
            "formattedAddress": "10 Main St, Lucknow",
            "primaryType": "cafe",
            "types": ["cafe"],
            "addressComponents": [{"longText": "Lucknow", "types": ["locality"]}],
        }
        called_http = []
        called_dns = []

        with patch.object(maps_lookup.places_service, "fetch_place_details", return_value=mock_details) as mock_pd:
            res = maps_lookup.lookup_business_from_maps(
                user_id=40,
                url="https://search.google.com/local/writereview?placeid=ChIJxxx",
                http_get=lambda *a, **kw: called_http.append(a[0]),
                dns_resolver=lambda *a, **kw: called_dns.append(a[0]),
            )
            self.assertTrue(res["found"])
            self.assertEqual(res["place_id"], "ChIJxxx")
            self.assertEqual(res["category"], "cafe")
            self.assertEqual(called_http, [])
            self.assertEqual(called_dns, [])
            mock_pd.assert_called_once_with("ChIJxxx", fields=maps_lookup.LOOKUP_PLACE_FIELDS)

        def gpage_redirect(url, **kwargs):
            if "g.page" in url:
                return SimpleNamespace(
                    status_code=302,
                    headers={"Location": "https://search.google.com/local/writereview?placeid=ChIJgpage123"},
                    close=lambda: None,
                )
            return SimpleNamespace(status_code=200, headers={}, close=lambda: None)

        gpage_details = {**mock_details, "id": "ChIJgpage123"}
        with patch.object(maps_lookup.places_service, "text_search_place") as mock_ts, \
             patch.object(maps_lookup.places_service, "fetch_place_details", return_value=gpage_details) as mock_pd:
            res2 = maps_lookup.lookup_business_from_maps(
                user_id=41,
                url="https://g.page/r/CdEfgHIjkLMn/review",
                http_get=gpage_redirect,
                dns_resolver=_public_dns,
            )
            self.assertTrue(res2["found"])
            self.assertEqual(res2["place_id"], "ChIJgpage123")
            mock_ts.assert_not_called()
            mock_pd.assert_called_once_with("ChIJgpage123", fields=maps_lookup.LOOKUP_PLACE_FIELDS)

    def test_lookup_cache_capped_at_1000_evicts_oldest(self):
        fake_time = [1000.0]

        def fake_details(place_id, fields=None):
            return {
                "id": place_id,
                "displayName": {"text": f"Biz {place_id}"},
                "primaryType": "cafe",
                "types": ["cafe"],
                "addressComponents": [],
            }

        with patch.object(maps_lookup.places_service, "fetch_place_details", side_effect=fake_details), \
             patch.object(maps_lookup.time, "time", side_effect=lambda: fake_time[0]):
            for i in range(maps_lookup.MAX_CACHE_ENTRIES + 5):
                fake_time[0] += 1.0
                res = maps_lookup.lookup_business_from_maps(user_id=500 + i, place_id=f"ChIJ_{i}")
                self.assertTrue(res["found"])

        self.assertEqual(len(maps_lookup._PLACE_CACHE), maps_lookup.MAX_CACHE_ENTRIES)
        for evicted in range(5):
            self.assertNotIn(f"ChIJ_{evicted}", maps_lookup._PLACE_CACHE)
        self.assertIn(f"ChIJ_{maps_lookup.MAX_CACHE_ENTRIES + 4}", maps_lookup._PLACE_CACHE)

    def test_lookup_failure_returns_found_false(self):
        def failing_http(url, **kwargs):
            raise TimeoutError("timed out")

        res = maps_lookup.lookup_business_from_maps(
            user_id=3,
            url="https://maps.app.goo.gl/timeout",
            http_get=failing_http,
            dns_resolver=_public_dns,
        )
        self.assertFalse(res["found"])
        self.assertTrue(res["reason"])

        with patch.object(maps_lookup.places_service, "fetch_place_details", return_value=None):
            res2 = maps_lookup.lookup_business_from_maps(user_id=3, place_id="ChIJmissing123")
        self.assertFalse(res2["found"])

    def test_lookup_success_unknown_type_cache_and_field_mask(self):
        def fake_http(url, **kwargs):
            if "maps.app.goo.gl" in url:
                return SimpleNamespace(
                    status_code=302,
                    headers={"Location": "https://www.google.com/maps/place/Sparkle+Car+Wash/@26.8512,80.9499,17z"},
                    close=lambda: None,
                )
            return SimpleNamespace(status_code=200, headers={}, iter_content=lambda chunk_size=8192: [], close=lambda: None)

        mock_details = {
            "id": "ChIJcarwash999",
            "displayName": {"text": "Sparkle Car Wash"},
            "rating": 4.6,
            "userRatingCount": 88,
            "formattedAddress": "12 Vibhuti Khand, Gomti Nagar, Lucknow",
            "websiteUri": "https://sparklewash.in",
            "nationalPhoneNumber": "09876543210",
            "primaryType": "car_wash",
            "types": ["car_wash", "point_of_interest"],
            "addressComponents": [
                {"longText": "Gomti Nagar", "types": ["sublocality_level_1"]},
                {"longText": "Lucknow", "types": ["locality"]},
            ],
        }

        with patch.object(maps_lookup.places_service, "text_search_place", return_value={"id": "ChIJcarwash999"}) as mock_ts, \
             patch.object(maps_lookup.places_service, "fetch_place_details", return_value=mock_details) as mock_pd:
            res = maps_lookup.lookup_business_from_maps(
                user_id=4,
                url="https://maps.app.goo.gl/shortlink",
                http_get=fake_http,
                dns_resolver=_public_dns,
            )
            self.assertTrue(res["found"])
            self.assertEqual(res["place_id"], "ChIJcarwash999")
            self.assertEqual(res["google_review_url"], "https://search.google.com/local/writereview?placeid=ChIJcarwash999")
            self.assertEqual(res["city"], "Lucknow")
            self.assertEqual(res["area"], "Gomti Nagar")
            self.assertEqual(res["category"], "other")
            self.assertEqual(res["suggested_label"], "Car Wash")
            self.assertEqual(res["suggested_business_type"], "service")
            self.assertFalse(res["cached"])
            mock_ts.assert_called_once_with("Sparkle Car Wash", lat=26.8512, lng=80.9499)
            mock_pd.assert_called_once_with("ChIJcarwash999", fields=maps_lookup.LOOKUP_PLACE_FIELDS)
            self.assertNotIn("reviews", maps_lookup.LOOKUP_PLACE_FIELDS)
            self.assertNotIn("photos", maps_lookup.LOOKUP_PLACE_FIELDS)
            self.assertNotIn("currentOpeningHours", maps_lookup.LOOKUP_PLACE_FIELDS)

            cached_res = maps_lookup.lookup_business_from_maps(user_id=4, place_id="ChIJcarwash999")
            self.assertTrue(cached_res["found"])
            self.assertTrue(cached_res["cached"])
            self.assertEqual(mock_pd.call_count, 1)

    def test_fetch_place_details_preserves_default_mask_when_fields_not_passed(self):
        captured = {}

        def fake_get(url, headers=None, params=None, timeout=None):
            captured["mask"] = headers["X-Goog-FieldMask"]
            return SimpleNamespace(status_code=200, text="{}", json=lambda: {"id": "ChIJ1"}, raise_for_status=lambda: None)

        with patch.dict(os.environ, {"GOOGLE_PLACES_API_KEY": "fake-key"}), \
             patch.object(places_service.requests, "get", side_effect=fake_get):
            places_service.fetch_place_details("ChIJ1")

        self.assertIn("currentOpeningHours", captured["mask"])
        self.assertIn("photos", captured["mask"])
        self.assertIn("reviews", captured["mask"])
        self.assertNotIn("addressComponents", captured["mask"])

    def test_step3_saves_other_category_label_and_business_type(self):
        fake_biz = SimpleNamespace(
            category=None,
            category_label=None,
            business_type=None,
            price_range=None,
            cuisine_speciality=None,
            dietary_options=None,
            onboarding_step=2,
        )
        db = MagicMock()
        db.query.return_value.filter.return_value.first.return_value = fake_biz

        payload = schemas.OnboardingStep3(
            category="other",
            category_label="Pet Grooming",
            business_type="service",
        )
        onboarding.step_3(payload, db=db, current_user=SimpleNamespace(id=7))
        self.assertEqual(fake_biz.category, "other")
        self.assertEqual(fake_biz.category_label, "Pet Grooming")
        self.assertEqual(fake_biz.business_type, "service")


if __name__ == "__main__":
    unittest.main()
