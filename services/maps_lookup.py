import ipaddress
import re
import socket
import time
from datetime import datetime, timezone
from typing import Any, Callable, Optional
from urllib.parse import parse_qs, unquote_plus, urljoin, urlparse

import requests

from services import places_service

MAX_LOOKUPS_PER_DAY = 10
CACHE_TTL_SECONDS = 24 * 60 * 60
MAX_REDIRECTS = 5
REQUEST_TIMEOUT_SECONDS = 5
MAX_RESPONSE_BYTES = 512 * 1024
MAX_CACHE_ENTRIES = 1000

LOOKUP_PLACE_FIELDS = [
    "id",
    "displayName",
    "rating",
    "userRatingCount",
    "formattedAddress",
    "types",
    "websiteUri",
    "location",
    "nationalPhoneNumber",
    "addressComponents",
    "primaryType",
    "primaryTypeDisplayName",
]

_BLOCKED_IP_NETWORKS = (
    ipaddress.ip_network("127.0.0.0/8"),
    ipaddress.ip_network("10.0.0.0/8"),
    ipaddress.ip_network("172.16.0.0/12"),
    ipaddress.ip_network("192.168.0.0/16"),
    ipaddress.ip_network("169.254.0.0/16"),
    ipaddress.ip_network("::1/128"),
    ipaddress.ip_network("fc00::/7"),
    ipaddress.ip_network("fe80::/10"),
)

_ALLOWED_EXACT_HOSTS = {
    "maps.app.goo.gl",
    "g.page",
    "www.g.page",
    "maps.google.com",
    "maps.google.co.in",
}

_ALLOWED_PATH_HOSTS = {
    "google.com",
    "www.google.com",
    "google.co.in",
    "www.google.co.in",
}

_FOOD_CATEGORIES = {
    "restaurant",
    "cafe",
    "fastfood",
    "bar",
    "bakery",
    "foodcourt",
    "finedining",
    "foodtruck",
    "cloudkitchen",
}

_PLACE_TYPE_MAP = {
    "fast_food_restaurant": "fastfood",
    "sandwich_shop": "fastfood",
    "hamburger_restaurant": "fastfood",
    "meal_takeaway": "fastfood",
    "cafe": "cafe",
    "coffee_shop": "cafe",
    "tea_house": "cafe",
    "bakery": "bakery",
    "pastry_shop": "bakery",
    "dessert_shop": "bakery",
    "ice_cream_shop": "bakery",
    "bar": "bar",
    "pub": "bar",
    "night_club": "bar",
    "wine_bar": "bar",
    "food_court": "foodcourt",
    "fine_dining_restaurant": "finedining",
    "restaurant": "restaurant",
    "indian_restaurant": "restaurant",
    "chinese_restaurant": "restaurant",
    "italian_restaurant": "restaurant",
    "mexican_restaurant": "restaurant",
    "vegetarian_restaurant": "restaurant",
    "seafood_restaurant": "restaurant",
    "thai_restaurant": "restaurant",
    "japanese_restaurant": "restaurant",
    "american_restaurant": "restaurant",
    "pizza_restaurant": "restaurant",
    "meal_delivery": "restaurant",
    "jewelry_store": "jewellery",
    "accounting": "tax / ca firm",
    "tax_preparation": "tax / ca firm",
    "lawyer": "tax / ca firm",
    "financial_planner": "tax / ca firm",
    "school": "education",
    "university": "education",
    "secondary_school": "education",
    "primary_school": "education",
    "preschool": "education",
    "educational_institution": "education",
    "beauty_salon": "salon",
    "hair_salon": "salon",
    "hair_care": "salon",
    "barber_shop": "salon",
    "gym": "gym",
    "fitness_center": "gym",
    "sports_club": "gym",
    "yoga_studio": "gym",
    "real_estate_agency": "real_estate",
    "dentist": "dental clinic",
    "dental_clinic": "dental clinic",
    "doctor": "doctor clinic",
    "medical_clinic": "doctor clinic",
    "physiotherapist": "doctor clinic",
    "hospital": "medical",
    "pharmacy": "medical",
    "drugstore": "medical",
    "medical_lab": "medical",
    "grocery_store": "grocery/general retail",
    "supermarket": "grocery/general retail",
    "convenience_store": "grocery/general retail",
    "department_store": "grocery/general retail",
    "hotel": "hotel",
    "lodging": "hotel",
    "resort_hotel": "hotel",
    "motel": "hotel",
    "bed_and_breakfast": "hotel",
    "spa": "spa",
    "store": "retail",
    "clothing_store": "retail",
    "shoe_store": "retail",
    "electronics_store": "retail",
    "home_goods_store": "retail",
    "furniture_store": "retail",
    "book_store": "retail",
    "shopping_mall": "retail",
    "gift_shop": "retail",
    "hardware_store": "retail",
    "pet_store": "retail",
    "sporting_goods_store": "retail",
}

_GENERIC_PLACE_TYPES = {
    "point_of_interest",
    "establishment",
    "geocode",
    "political",
    "locality",
    "sublocality",
}

_PLACE_CACHE: dict[str, tuple[float, dict[str, Any]]] = {}
_USER_DAILY_LOOKUPS: dict[int, tuple[str, int]] = {}


def reset_lookup_state() -> None:
    """Clear in-memory cache and per-user rate limit counters (for unit tests)."""
    _PLACE_CACHE.clear()
    _USER_DAILY_LOOKUPS.clear()


def is_allowed_google_maps_url(url: str) -> bool:
    """Return True only for HTTPS allowlisted Google Maps / g.page URLs without userinfo or custom ports."""
    if not url or not isinstance(url, str):
        return False
    try:
        parsed = urlparse(url.strip())
        port = parsed.port
    except Exception:
        return False

    if parsed.scheme.lower() != "https":
        return False
    if parsed.username or parsed.password or "@" in (parsed.netloc or ""):
        return False
    if port is not None:
        return False

    host = (parsed.hostname or "").lower().rstrip(".")
    if not host:
        return False

    path = parsed.path or ""
    if host in _ALLOWED_EXACT_HOSTS:
        return True
    if host == "goo.gl" and path.startswith("/maps"):
        return True
    if host == "search.google.com" and path.startswith("/local/writereview"):
        return True
    if host in _ALLOWED_PATH_HOSTS and (path.startswith("/maps") or path.startswith("/local/writereview")):
        return True
    return False


def _is_blocked_ip(ip_str: str) -> bool:
    """Return True if IP falls in loopback, private, link-local, unique-local, reserved, or multicast ranges."""
    try:
        addr = ipaddress.ip_address(ip_str.split("%")[0])
    except ValueError:
        return True

    candidates = [addr]
    if isinstance(addr, ipaddress.IPv6Address) and addr.ipv4_mapped:
        candidates.append(addr.ipv4_mapped)

    for candidate in candidates:
        if (
            candidate.is_private
            or candidate.is_loopback
            or candidate.is_link_local
            or candidate.is_multicast
            or candidate.is_reserved
            or candidate.is_unspecified
        ):
            return True
        if any(candidate in net for net in _BLOCKED_IP_NETWORKS):
            return True
    return False


def validate_public_dns(
    host: str,
    dns_resolver: Optional[Callable[..., Any]] = None,
) -> tuple[bool, Optional[str]]:
    """Resolve host via DNS and reject private/loopback/link-local IPs."""
    resolver = dns_resolver or socket.getaddrinfo
    try:
        infos = resolver(host, 443, type=socket.SOCK_STREAM)
    except Exception:
        return False, "Could not resolve host for Google Maps link"

    if not infos:
        return False, "Could not resolve host for Google Maps link"

    for entry in infos:
        sockaddr = entry[4] if len(entry) > 4 else None
        if not sockaddr:
            return False, "Invalid DNS response for host"
        ip_str = sockaddr[0]
        if _is_blocked_ip(ip_str):
            return False, "Link resolves to a blocked internal IP address"

    return True, None


def resolve_google_maps_url(
    raw_url: str,
    http_get: Callable[..., Any] = requests.get,
    dns_resolver: Optional[Callable[..., Any]] = None,
) -> tuple[Optional[str], Optional[str]]:
    """
    Follow redirects hop-by-hop only across HTTPS allowlisted Google domains with public DNS IPs.
    Enforces max 5 redirects, 5 s timeout, and MAX_RESPONSE_BYTES cap.
    """
    current_url = (raw_url or "").strip()
    if not is_allowed_google_maps_url(current_url):
        return None, "Please enter a valid Google Maps link"

    for _ in range(MAX_REDIRECTS + 1):
        host = (urlparse(current_url).hostname or "").lower().rstrip(".")
        dns_ok, dns_err = validate_public_dns(host, dns_resolver=dns_resolver)
        if not dns_ok:
            return None, dns_err

        resp = None
        try:
            resp = http_get(
                current_url,
                allow_redirects=False,
                timeout=REQUEST_TIMEOUT_SECONDS,
                stream=True,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            status_code = getattr(resp, "status_code", 200)
            headers = getattr(resp, "headers", {}) or {}
            content_length = headers.get("Content-Length") or headers.get("content-length")
            if content_length is not None:
                try:
                    if int(content_length) > MAX_RESPONSE_BYTES:
                        return None, "Response exceeded maximum allowed size"
                except (TypeError, ValueError):
                    return None, "Invalid response content length"

            if status_code in (301, 302, 303, 307, 308):
                location = headers.get("Location") or headers.get("location")
                if not location:
                    return current_url, None
                next_url = urljoin(current_url, location)
                if not is_allowed_google_maps_url(next_url):
                    return None, "Link redirects outside Google Maps"
                current_url = next_url
                continue

            return current_url, None
        except Exception:
            return None, "Could not reach that Google Maps link"
        finally:
            if resp is not None and hasattr(resp, "close"):
                resp.close()

    return None, "Too many redirects while resolving Google Maps link"


def extract_place_hints(url: str) -> dict[str, Any]:
    """Parse place_id, search query/name, and lat/lng from a resolved Google Maps URL."""
    parsed = urlparse(url)
    qs = parse_qs(parsed.query)

    place_id = None
    for key in ("placeid", "place_id", "query_place_id"):
        vals = qs.get(key)
        if vals and vals[0].strip():
            place_id = vals[0].strip()
            break

    query = None
    for key in ("q", "query"):
        vals = qs.get(key)
        if vals and vals[0].strip():
            val = vals[0].strip()
            if val.startswith("place_id:") and not place_id:
                place_id = val.split("place_id:", 1)[1].strip()
            else:
                query = val
            break

    if not query:
        place_match = re.search(r"/maps/place/([^/]+)", parsed.path or "")
        if place_match:
            decoded = unquote_plus(place_match.group(1)).strip()
            if decoded and not re.match(r"^-?\d+\.\d+,-?\d+\.\d+$", decoded):
                query = decoded

    if not query and (parsed.hostname or "").lower().rstrip(".") in ("g.page", "www.g.page"):
        parts = [p for p in (parsed.path or "").split("/") if p and p.lower() != "review"]
        if len(parts) >= 1 and parts[0].lower() != "r":
            query = unquote_plus(parts[0]).replace("-", " ").strip()

    lat = None
    lng = None
    exact_pin = re.search(r"!3d(-?\d+\.\d+)!4d(-?\d+\.\d+)", url)
    if exact_pin:
        lat = float(exact_pin.group(1))
        lng = float(exact_pin.group(2))
    else:
        viewport = re.search(r"@(-?\d+\.\d+),(-?\d+\.\d+)", url)
        if viewport:
            lat = float(viewport.group(1))
            lng = float(viewport.group(2))

    return {"place_id": place_id, "query": query, "lat": lat, "lng": lng}


def extract_city_and_area(address_components: Optional[list]) -> tuple[str, str]:
    """Extract city and area/locality from Google Places addressComponents."""
    if not address_components or not isinstance(address_components, list):
        return "", ""

    area = ""
    city = ""
    fallback_city = ""
    for comp in address_components:
        if not isinstance(comp, dict):
            continue
        types = comp.get("types") or []
        text = (comp.get("longText") or comp.get("shortText") or "").strip()
        if not text:
            continue
        if not area and any(t in types for t in ("sublocality_level_1", "sublocality", "neighborhood")):
            area = text
        if not city and "locality" in types:
            city = text
        elif not fallback_city and any(t in types for t in ("administrative_area_level_2", "administrative_area_level_3")):
            fallback_city = text

    return city or fallback_city, area


_KEYWORD_CATEGORY_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bdental\b", re.IGNORECASE), "dental clinic"),
    (re.compile(r"\b(?:coaching|tuition|academy|institute|class(?:es)?|school|college|tutor)\b", re.IGNORECASE), "education"),
    (re.compile(r"\b(?:salon|parlour|parlor|beauty|barber)\b", re.IGNORECASE), "salon"),
    (re.compile(r"\b(?:clinic|hospital|doctor)\b", re.IGNORECASE), "doctor clinic"),
    (re.compile(r"\b(?:gym|fitness|yoga)\b", re.IGNORECASE), "gym"),
    (re.compile(r"\b(?:hotel|lodge|resort)\b", re.IGNORECASE), "hotel"),
    (re.compile(r"\bjewel\w*", re.IGNORECASE), "jewellery"),
    (re.compile(r"\b(?:chartered|accountant|tax(?!(?:i|is|icab|icabs|iderm\w*|on\w*)\b)[a-z]*|ca\s+firm)\b", re.IGNORECASE), "tax / ca firm"),
    (re.compile(r"\b(?:real estate|property|realty)\b", re.IGNORECASE), "real_estate"),
    (re.compile(r"\b(?:grocery|kirana|supermarket|mart)\b", re.IGNORECASE), "grocery/general retail"),
)


def _extract_localized_text(value: Any) -> str:
    if isinstance(value, dict):
        return (value.get("text") or "").strip()
    return str(value or "").strip()


def _infer_category_from_keywords(*texts: str) -> Optional[str]:
    for text in texts:
        if not text:
            continue
        for pattern, category in _KEYWORD_CATEGORY_RULES:
            if pattern.search(text):
                return category
    return None


def map_places_types_to_category(
    primary_type: Optional[str],
    types: Optional[list] = None,
    primary_type_display_name: Optional[str] = None,
    display_name: Optional[str] = None,
) -> tuple[str, str, str]:
    """
    Map Places API primaryType / types to (category, suggested_label, suggested_business_type).
    Falls back to keyword matching on primaryTypeDisplayName / displayName when types yield 'other'.
    """
    candidates = []
    if primary_type:
        candidates.append(primary_type.lower().strip())
    if types:
        for t in types:
            if isinstance(t, str) and t.strip():
                t_low = t.lower().strip()
                if t_low not in candidates:
                    candidates.append(t_low)

    for candidate in candidates:
        if candidate in _PLACE_TYPE_MAP:
            cat = _PLACE_TYPE_MAP[candidate]
            btype = "food" if cat in _FOOD_CATEGORIES else "service"
            return cat, "", btype
        if "restaurant" in candidate:
            return "restaurant", "", "food"

    keyword_cat = _infer_category_from_keywords(
        primary_type_display_name or "",
        display_name or "",
    )
    if keyword_cat:
        return keyword_cat, "", "service"

    label_source = ""
    for candidate in candidates:
        if candidate not in _GENERIC_PLACE_TYPES:
            label_source = candidate
            break

    suggested_label = label_source.replace("_", " ").strip().title() if label_source else ""
    inferred_food = any(
        any(tok in c for tok in ("food", "restaurant", "bakery", "cafe", "meal"))
        for c in candidates
    )
    return "other", suggested_label, ("food" if inferred_food else "service")


def _check_and_increment_rate_limit(user_id: int) -> bool:
    """Return True if within daily quota, False if user exceeded MAX_LOOKUPS_PER_DAY."""
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    prev_day, count = _USER_DAILY_LOOKUPS.get(user_id, (today, 0))
    if prev_day != today:
        count = 0
    if count >= MAX_LOOKUPS_PER_DAY:
        return False
    _USER_DAILY_LOOKUPS[user_id] = (today, count + 1)
    return True


def _normalize_website_url(raw_url: Any) -> str:
    """Normalize website URL to scheme + host only (dropping path, query, fragment)."""
    if not raw_url:
        return ""
    raw = str(raw_url).strip()
    if not raw:
        return ""
    parsed = urlparse(raw)
    if not parsed.scheme and not parsed.netloc:
        parsed = urlparse(f"https://{raw}")
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https") or not parsed.hostname:
        return ""
    return f"{scheme}://{parsed.hostname.lower()}"


def _format_lookup_payload(details: dict[str, Any], cached: bool = False) -> dict[str, Any]:
    place_id = details.get("id") or ""
    name = _extract_localized_text(details.get("displayName"))
    primary_type_display = _extract_localized_text(details.get("primaryTypeDisplayName"))

    city, area = extract_city_and_area(details.get("addressComponents"))
    category, suggested_label, suggested_btype = map_places_types_to_category(
        details.get("primaryType"),
        details.get("types"),
        primary_type_display_name=primary_type_display,
        display_name=name,
    )

    return {
        "found": True,
        "name": name,
        "place_id": place_id,
        "google_review_url": f"https://search.google.com/local/writereview?placeid={place_id}" if place_id else "",
        "rating": details.get("rating"),
        "review_count": details.get("userRatingCount"),
        "website": _normalize_website_url(details.get("websiteUri")),
        "phone": details.get("nationalPhoneNumber") or "",
        "address": details.get("formattedAddress") or "",
        "city": city,
        "area": area,
        "category": category,
        "suggested_label": suggested_label,
        "suggested_business_type": suggested_btype,
        "cached": cached,
    }


def _store_cache(place_id: str, now: float, payload: dict[str, Any]) -> None:
    if place_id in _PLACE_CACHE:
        _PLACE_CACHE.pop(place_id, None)
    while len(_PLACE_CACHE) >= MAX_CACHE_ENTRIES:
        oldest_key = min(_PLACE_CACHE, key=lambda k: _PLACE_CACHE[k][0])
        _PLACE_CACHE.pop(oldest_key, None)
    _PLACE_CACHE[place_id] = (now, payload)


def lookup_business_from_maps(
    user_id: int,
    url: Optional[str] = None,
    place_id: Optional[str] = None,
    http_get: Callable[..., Any] = requests.get,
    dns_resolver: Optional[Callable[..., Any]] = None,
) -> dict[str, Any]:
    """
    Resolve a Google Maps URL or place_id into business details suggestions.
    Returns {found: False, reason: ...} on any error (never raises).
    """
    if not _check_and_increment_rate_limit(user_id):
        return {"found": False, "reason": "Daily lookup limit reached. Please enter details manually."}

    resolved_place_id = (place_id or "").strip() or None
    hints: dict[str, Any] = {"place_id": resolved_place_id, "query": None, "lat": None, "lng": None}

    if not resolved_place_id:
        raw_input = (url or "").strip()
        if not raw_input:
            return {"found": False, "reason": "Please paste a Google Maps link or Place ID"}
        if raw_input.startswith("ChIJ") and " " not in raw_input and "/" not in raw_input:
            resolved_place_id = raw_input
        else:
            if not is_allowed_google_maps_url(raw_input):
                return {"found": False, "reason": "Please enter a valid Google Maps link"}
            if (urlparse(raw_input).path or "").startswith("/local/writereview"):
                direct_hints = extract_place_hints(raw_input)
                if direct_hints.get("place_id"):
                    resolved_place_id = direct_hints["place_id"]

            if not resolved_place_id:
                resolved_url, err = resolve_google_maps_url(
                    raw_input,
                    http_get=http_get,
                    dns_resolver=dns_resolver,
                )
                if err or not resolved_url:
                    return {"found": False, "reason": err or "Could not resolve that Google Maps link"}
                hints = extract_place_hints(resolved_url)
                resolved_place_id = hints.get("place_id")

    now = time.time()
    if resolved_place_id and resolved_place_id in _PLACE_CACHE:
        cached_at, cached_payload = _PLACE_CACHE[resolved_place_id]
        if now - cached_at < CACHE_TTL_SECONDS:
            return {**cached_payload, "cached": True}

    try:
        if not resolved_place_id:
            query = hints.get("query")
            if not query:
                return {"found": False, "reason": "Could not identify the business from that link. Try a full Google Maps URL or enter details manually."}
            match = places_service.text_search_place(query, lat=hints.get("lat"), lng=hints.get("lng"))
            if not match or not match.get("id"):
                return {"found": False, "reason": "Business not found on Google Places"}
            resolved_place_id = match["id"]

            if resolved_place_id in _PLACE_CACHE:
                cached_at, cached_payload = _PLACE_CACHE[resolved_place_id]
                if now - cached_at < CACHE_TTL_SECONDS:
                    return {**cached_payload, "cached": True}

        details = places_service.fetch_place_details(
            resolved_place_id,
            fields=LOOKUP_PLACE_FIELDS,
        )
        if not details or not details.get("id"):
            return {"found": False, "reason": "Could not fetch business details from Google Places"}

        payload = _format_lookup_payload(details, cached=False)
        _store_cache(resolved_place_id, now, payload)
        return payload
    except Exception:
        return {"found": False, "reason": "Google Places lookup failed. Please fill the fields manually."}
