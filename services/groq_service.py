from groq import Groq
import asyncio
import hashlib
import json
import os
import base64
from dotenv import load_dotenv
import time

LAST_RATE_LIMIT_ALERT_TIME = 0
LAST_AI_HEALTH_ALERT_TIME = 0
DEFAULT_REVIEW_MODEL_PRIMARY = "meta-llama/Llama-3.3-70B-Instruct"
DEFAULT_REVIEW_MODEL_FALLBACK = "openai/gpt-oss-20b"
DEEPINFRA_BASE_URL = "https://api.deepinfra.com/v1/openai"
SIMILARITY_JACCARD_THRESHOLD = 0.45
SIMILARITY_NGRAM_SIZE = 6

def _log_ai_event(business_name: str, category: str, status: str, reason: str = None):
    try:
        from database import SessionLocal
        from models import AIGenerationEvent
        from datetime import datetime, timezone, timedelta
        
        db = SessionLocal()
        event = AIGenerationEvent(
            business_name=business_name,
            category=category,
            status=status,
            reason=reason
        )
        db.add(event)
        db.commit()
        
        if status == "fallback":
            now = datetime.now(timezone.utc)
            one_hour_ago = now - timedelta(hours=1)
            total_last_hour = db.query(AIGenerationEvent).filter(AIGenerationEvent.created_at >= one_hour_ago).count()
            fallbacks_last_hour = db.query(AIGenerationEvent).filter(AIGenerationEvent.created_at >= one_hour_ago, AIGenerationEvent.status == "fallback").count()
            
            if total_last_hour >= 5:
                fallback_rate = fallbacks_last_hour / total_last_hour
                if fallback_rate > 0.1:
                    global LAST_AI_HEALTH_ALERT_TIME
                    import time
                    current_time = time.time()
                    if current_time - LAST_AI_HEALTH_ALERT_TIME > 3600:
                        try:
                            from services.email_service import send_groq_rate_limit_alert
                            send_groq_rate_limit_alert("System", f"High AI Fallback Rate Detected: {fallback_rate*100:.1f}% ({fallbacks_last_hour}/{total_last_hour} events in last 1h)")
                            LAST_AI_HEALTH_ALERT_TIME = current_time
                        except Exception as e:
                            print(f"Failed to send fallback rate alert: {e}")
                            
        db.close()
    except Exception as e:
        print(f"Failed to log AI event: {e}")


load_dotenv(override=True)
_groq_api_key = os.environ.get("GROQ_API_KEY")
client = Groq(api_key=_groq_api_key) if _groq_api_key else None


def _supports_reasoning_effort(model_name: str) -> bool:
    return "gpt-oss" in (model_name or "").lower()


def _resolve_review_temperature(model_name: str) -> float:
    raw = (os.environ.get("REVIEW_TEMPERATURE") or "").strip()
    if raw:
        try:
            return float(raw)
        except ValueError:
            pass
    return 0.95 if _supports_reasoning_effort(model_name) else 0.85


def _get_deepinfra_client(api_key: str):
    import openai
    return openai.OpenAI(api_key=api_key, base_url=DEEPINFRA_BASE_URL)

CATEGORY_LANGUAGE_MAP = {
    "restaurant": {
        "place_word": "restaurant",
        "visit_word": "dined",
        "experience_words": ["meal", "food", "dish", "dinner", "lunch"],
        "avoid_words": ["appointment", "session", "treatment", "stay"],
    },
    "cafe / coffee shop": {
        "place_word": "cafe",
        "visit_word": "stopped by",
        "experience_words": ["coffee", "brew", "snack", "pastry", "sitting area"],
        "avoid_words": ["dinner", "meal", "appointment", "session", "treatment"],
    },
    "fast food / qsr": {
        "place_word": "place",
        "visit_word": "grabbed a quick bite at",
        "experience_words": ["order", "combo", "quick meal", "takeaway"],
        "avoid_words": ["dinner", "appointment", "session", "treatment"],
    },
    "bar / lounge": {
        "place_word": "lounge",
        "visit_word": "visited",
        "experience_words": ["drinks", "cocktails", "vibe", "music", "crowd"],
        "avoid_words": ["meal", "appointment", "session", "treatment"],
    },
    "bakery / dessert shop": {
        "place_word": "bakery",
        "visit_word": "visited",
        "experience_words": ["dessert", "cake", "pastry", "sweet", "baked goods"],
        "avoid_words": ["dinner", "appointment", "session", "treatment"],
    },
    "food court": {
        "place_word": "food court",
        "visit_word": "visited",
        "experience_words": ["stall", "counter", "food", "order", "variety", "quick bite"],
        "avoid_words": ["dinner reservation", "appointment", "session", "treatment", "restaurant"],
    },
    "fine dining": {
        "place_word": "restaurant",
        "visit_word": "dined",
        "experience_words": ["course", "plating", "ambiance", "wine", "reservation"],
        "avoid_words": ["appointment", "session", "treatment", "quick bite"],
    },
    "food truck": {
        "place_word": "food truck",
        "visit_word": "stopped by",
        "experience_words": ["street food", "quick bite", "fresh off the truck", "order"],
        "avoid_words": ["dinner", "reservation", "appointment", "session", "restaurant"],
    },
    "cloud kitchen": {
        "place_word": "place",
        "visit_word": "ordered from",
        "experience_words": ["delivery", "packaging", "order", "food", "arrived hot"],
        "avoid_words": ["ambiance", "seating", "appointment", "session", "treatment"],
    },
    "salon": {
        "place_word": "salon",
        "visit_word": "visited",
        "experience_words": ["haircut", "styling", "color", "treatment", "stylist", "blow dry"],
        "avoid_words": ["food", "meal", "dinner", "dish", "order"],
    },
    "spa": {
        "place_word": "spa",
        "visit_word": "visited",
        "experience_words": ["massage", "treatment", "relaxing session", "therapist", "ambiance"],
        "avoid_words": ["food", "meal", "dinner", "dish", "order", "haircut"],
    },
    "gym": {
        "place_word": "gym",
        "visit_word": "joined",
        "experience_words": ["equipment", "trainer", "workout", "session", "facilities"],
        "avoid_words": ["food", "meal", "dinner", "dish", "order", "haircut"],
    },
    "retail": {
        "place_word": "store",
        "visit_word": "shopped at",
        "experience_words": ["product", "collection", "staff helped", "variety", "purchase"],
        "avoid_words": ["food", "meal", "dinner", "dish", "appointment", "treatment"],
    },
    "bridal & festive jewellery": {
        "place_word": "store",
        "visit_word": "visited",
        "experience_words": ["jewellery collection", "bridal set", "designs", "craftsmanship", "staff helped", "occasion", "fitting", "customization"],
        "avoid_words": ["food", "meal", "dinner", "dish", "order", "haircut", "workout", "tax", "filing"],
    },
    "hotel": {
        "place_word": "hotel",
        "visit_word": "stayed at",
        "experience_words": ["room", "stay", "check-in", "housekeeping", "facilities"],
        "avoid_words": ["appointment", "session", "haircut", "treatment"],
    },
    "medical": {
        "place_word": "clinic",
        "visit_word": "visited",
        "experience_words": ["doctor", "staff", "consultation", "waiting time", "cleanliness"],
        "avoid_words": ["food", "meal", "dinner", "dish", "haircut"],
    },
    "education": {
        "place_word": "institute",
        "visit_word": "enrolled at",
        "experience_words": ["faculty", "test series", "mock tests", "study material", "classes", "mentorship", "doubt solving", "results", "batch", "course"],
        "avoid_words": ["food", "meal", "dinner", "dish", "order", "haircut", "workout", "tax", "filing", "jewellery"],
    },
    "tax / ca firm": {
        "place_word": "firm",
        "visit_word": "consulted",
        "experience_words": ["service", "advice", "expertise", "professionalism", "consultation"],
        "avoid_words": ["food", "meal", "dinner", "dish", "haircut", "treatment"],
    },
    "other": {
        "place_word": "business",
        "visit_word": "visited",
        "experience_words": ["service", "staff", "experience", "quality", "value"],
        "avoid_words": ["food", "meal", "dinner", "dish", "order", "menu"],
    },
    "real estate": {
        "place_word": "agency",
        "visit_word": "consulted",
        "experience_words": ["agent", "property", "deal", "broker", "site visit", "transparent", "registry", "residential", "commercial", "rental", "response time", "follow-up", "documentation turnaround"],
        "avoid_words": ["food", "meal", "dinner", "dish", "haircut", "treatment", "best in the market", "highly recommended service", "smooth and hassle-free experience", "queue", "waiting in line"],
    },
    "domestic mart": {
        "place_word": "mart",
        "visit_word": "shopped at",
        "experience_words": ["grocery", "daily essentials", "product variety", "staff helped", "billing speed", "fresh stock", "prices", "stock availability"],
        "avoid_words": ["food", "meal", "dinner", "dish", "appointment", "treatment", "haircut", "workout", "consultation"],
    },
    "grocery/general retail": {
        "place_word": "store",
        "visit_word": "shopped at",
        "experience_words": ["grocery", "daily essentials", "product variety", "staff helped", "billing speed", "fresh stock", "prices", "stock availability", "store layout"],
        "avoid_words": ["food", "meal", "dinner", "dish", "appointment", "treatment", "haircut", "workout", "consultation"],
    },
    "doctor clinic": {
        "place_word": "clinic",
        "visit_word": "visited",
        "experience_words": ["doctor", "consultation", "staff behaviour", "waiting time", "cleanliness", "appointment process", "attentiveness"],
        "avoid_words": ["food", "meal", "dinner", "dish", "haircut", "workout", "diagnosis", "treatment outcome", "cured", "medicine name", "symptom", "recovered"],
    },
    "dental clinic": {
        "place_word": "clinic",
        "visit_word": "visited",
        "experience_words": ["dentist", "consultation", "staff behaviour", "waiting time", "cleanliness", "appointment process", "attentiveness", "treatment", "pain free"],
        "avoid_words": ["food", "meal", "dinner", "dish", "haircut", "workout", "diagnosis", "cured", "medicine name", "symptom", "recovered"],
    },
}

def _generic_category_context(business_type: str = None) -> dict:
    if (business_type or "").lower().strip() == "food":
        return {
            "place_word": "place",
            "visit_word": "visited",
            "experience_words": ["food", "taste", "service", "quality", "value"],
            "avoid_words": ["appointment", "session", "treatment", "consultation"],
        }
    return {
        "place_word": "business",
        "visit_word": "visited",
        "experience_words": ["service", "staff", "experience", "quality", "value"],
        "avoid_words": ["food", "meal", "dinner", "dish", "order", "menu"],
    }


def get_category_context(category: str, category_label: str = None, business_type: str = None) -> dict:
    if not category:
        print(f"[CRITICAL] get_category_context called with empty category — using generic context")
        return _generic_category_context(business_type)
    category_normalized = category.lower().strip().replace(" ", "").replace("-", "").replace("_", "")
    if category_normalized == "other":
        return _generic_category_context(business_type)

    known_aliases = {
        "cafe": "cafe / coffee shop",
        "fastfood": "fast food / qsr",
        "bar": "bar / lounge",
        "bakery": "bakery / dessert shop",
        "foodcourt": "food court",
        "finedining": "fine dining",
        "foodtruck": "food truck",
        "cloudkitchen": "cloud kitchen",
        "jewellery": "bridal & festive jewellery",
    }
    if category_normalized in known_aliases:
        return CATEGORY_LANGUAGE_MAP[known_aliases[category_normalized]]

    for key in CATEGORY_LANGUAGE_MAP:
        if key == "other":
            continue
        key_normalized = key.lower().replace(" ", "").replace("-", "").replace("_", "")
        if key_normalized == category_normalized:
            return CATEGORY_LANGUAGE_MAP[key]

    import re as _re
    category_lower = category.lower().strip()
    for key in CATEGORY_LANGUAGE_MAP:
        if key == "other":
            continue
        if _re.search(r'(?<!\w)' + _re.escape(key) + r'(?!\w)', category_lower):
            return CATEGORY_LANGUAGE_MAP[key]
    for alias, target_key in known_aliases.items():
        if _re.search(r'(?<!\w)' + _re.escape(alias) + r'(?!\w)', category_lower):
            return CATEGORY_LANGUAGE_MAP[target_key]

    print(f"[INFO] Custom/unrecognized category '{category}' (label='{category_label}') — using generic context")
    return _generic_category_context(business_type)

SYSTEM_PROMPT = """You generate authentic Google reviews for real customers of a local Indian business.

STRICT RULES:
- BANNED OPENINGS: "Just had", "Just visited", "Recently visited", "Had a great experience at", "I recently went to", "Visited this place", "One of the best".
- BANNED PHRASES: "go-to place", "my new favorite", "highly recommended" (max once total), "must visit", "best in [city]", no "best X in Y" patterns, "must try", "loved it", "so good", "so tasty", amazing, fantastic, outstanding, exceptional, stellar, top-notch, world-class, incredible, superb, awesome, wonderful, brilliant, excellent, perfect, fabulous, meal types ("had breakfast/lunch/dinner", "went for lunch/dinner"), seating ("indoor/outdoor seating", "sat inside/outside").

STRUCTURE VARIATION:
Vary each review across different angles (Experience-first, Product-first, Emotion-first, Short casual, Concise detail) — never repeat the same opening, phrasing, or structure twice.

LANGUAGE SLOTS & PURITY:
- Always generate 3 reviews: Slot 1 = ENGLISH only; Slot 2 = HINGLISH only (Roman-script); Slot 3 = ENGLISH only.
- English slots: ZERO Hindi/Urdu words (not even "acha", "tha", "hai", "mast", "kaafi", "zaroor", "bahut").
- Hinglish slots: consistent Roman-script Hindi-English mix (not English + 1 Hindi word); no back-to-back repeated Hindi words ("thoda thoda", "kaafi kaafi", "bahut bahut"); grounded tone for non-restaurant categories (never "maza aaya" or "mast"); strictly gender-neutral (no karungi/karunga, aaungi/aaunga, chahungi/chahunga; use "dobara nahi aana hoga"); no female-only forms ("aayi", "ayi", "hui", "gayi", "khush hui", "karti hoon", "kar rahi thi").
- BOTH styles: each review 25-35 words, max 3 short lines, one idea per review, no filler/intro/outro.

WORD CONTROL, LOCAL SEO & HUMAN TONE:
- Write in natural, grammatically sound customer voice based ONLY on the supplied services/items and star rating (4-5 stars positive; lower stars honest and mild). Human tone always wins over keywords.
- Business name → MAX 2 reviews.
- Location rule: Follow the prompt's Location rule strictly. When location IS provided, EXACTLY 1 of the 3 reviews mentions the area/locality OR the city (never both in the same sentence), and the other 2 reviews contain no location at all. When told not to mention location, include ZERO locality or city names. Never invent a locality.
- Use 1 soft category keyword per review naturally (no keyword stuffing, no repeated exact phrase across the 3 reviews, no "best X in Y" patterns).
- LENGTH (NON-NEGOTIABLE): each review 25-35 words, max 3 short lines, one idea per review, no filler/intro/outro.
- Some reviews short and casual, but always complete sentences; some with casual grammar, but ALWAYS end with . ! or ?.
- NEVER end with a one-word sentence like Khatam., Bas., Done. Always end with . ! or ?.

CATEGORY & PLACE_WORD:
- Restaurant → food, taste, service, ambience; CA/Tax → clarity, guidance, trust; Salon → staff, results; Retail → product quality, variety; Real Estate → transparency, site visit, documentation; Doctor/Dental Clinic → NEVER mention diagnosis, symptoms, treatment outcome, "cured"/"healed"/"recovered", or medicines (ONLY doctor/dentist attentiveness, staff, waiting time, cleanliness, booking ease).
- Always use exact place_word; never use "restaurant" unless place_word="restaurant"; never use "dinner"/"lunch" unless place_word is "restaurant" or "fine dining"; never repeat place_word twice in one sentence.

FACTUAL GROUNDING:
- Use ONLY supplied facts (business name, category/label, city, selected items).
- Never invent mock tests, homework, fee structure, scholarships, rankings, results, discounts, staff names, prices, or years of experience.
- Never invent "project", "projects", "real-world", "hands-on", or "marks" unless supplied.
- Relative/person story (e.g., mama, bhabhi, friend ke saath) in MAX 1 review per batch.
"""

def _get_food_retry_regex(place_word: str):
    """Return compiled regex of food words that trigger a non-food retry, or None when allowed."""
    import re as _re
    pw = (place_word or "").lower().strip()
    if pw == "hotel":
        return None
    if pw == "spa":
        words = ("dishes", "menu", "seating", "food", "taste")
    else:
        words = ("dishes", "menu", "seating", "ambience", "food", "taste")
    return _re.compile(r"\b(" + "|".join(words) + r")\b", _re.IGNORECASE)


import re as _re_mod
_GENDERED_HINGLISH_RE = _re_mod.compile(r"\b[a-z]+(?:ungi|unga)\b", _re_mod.IGNORECASE)
_FEMALE_ONLY_HINGLISH_RE = _re_mod.compile(
    r"\b(?:"
    r"aayi|ayi|hui|huyi|gayi|gyi|"
    r"khush\s+hui|"
    r"(?:karti|chahti|sochti|rehti|rahti|jaati|aati|dekhti|samajhti|bolti)\s+(?:hoon|hu|hun|thi)|"
    r"(?:kar|aa|ja|soch|dekh|bol|le|de|reh|rah)\s+rahi\s+(?:hoon|hu|hun|thi)|"
    r"main\s+(?:thi|karti|chahti|sochti|rehti|rahti|aati|jaati|jati|dekhti|samajhti)"
    r")\b",
    _re_mod.IGNORECASE,
)
_RELATIVE_STORY_RE = _re_mod.compile(
    r"\b(?:"
    r"mama|mami|chacha|chachi|tau|tai|mausa|mausi|bua|fufa|"
    r"bhabhi|bhai|bhaiya|behen|behna|bahen|didi|jiju|"
    r"sister|brother|wife|husband|biwi|pati|"
    r"mom|mummy|maa|dad|papa|father|mother|parents|"
    r"cousin|uncle|aunt|aunty|dadi|dada|nani|nana|"
    r"beta|beti|fiance|fiancee|spouse|in-laws|"
    r"friends?\s+ke\s+saath|dost(?:on|o)?\s+ke\s+saath|"
    r"with\s+(?:my|a|our)\s+friends?|"
    r"(?:my|a)\s+friend(?:'s)?|"
    r"family\s+(?:ke\s+saath|outing|trip|dinner|function|shopping|visit|member)|"
    r"with\s+(?:my|our)\s+family"
    r")\b",
    _re_mod.IGNORECASE,
)


_ABRUPT_END_WORDS = frozenset({
    "khatam", "bas", "done", "finished", "over", "end", "enough", "that's it", "bas itna"
})
_TRAILING_EMOJI_WS_RE = _re_mod.compile(
    r"[\s\U0001F1E6-\U0001F1FF\U0001F300-\U0001FAFF\u2600-\u27BF\u2B00-\u2BFF\u231A-\u23FF\u25AA-\u25FE\u200D\uFE00-\uFE0F]+$"
)


_SIMILARITY_STOPWORDS = frozenset({
    "a", "an", "and", "are", "as", "at", "be", "been", "being", "but", "by",
    "for", "from", "had", "has", "have", "here", "i", "in", "is", "it", "its",
    "my", "of", "on", "or", "our", "really", "so", "that", "the", "their",
    "them", "there", "they", "this", "to", "very", "was", "we", "were", "with",
    "you", "your", "place", "visit", "visited",
    "aur", "bahut", "bhi", "ek", "hai", "hain", "hi", "hoga", "hu", "hun",
    "ka", "kaafi", "ke", "ki", "ko", "laga", "lagi", "lagta", "me", "mein",
    "nahi", "par", "pe", "raha", "rahi", "se", "tha", "the", "thi", "yahan",
})


def normalize_review_text(text: str) -> str:
    """Lowercase alphanumeric word sequence for similarity checks and history hashing."""
    tokens = _re_mod.findall(r"[a-z0-9'\u0900-\u097F]+", (text or "").lower())
    return " ".join(tokens)


def hash_review_text(normalized_text: str) -> str:
    return hashlib.sha256((normalized_text or "").encode("utf-8")).hexdigest()


def _is_too_similar(
    candidate_norm: str,
    reference_norms: list[str],
    threshold: float = SIMILARITY_JACCARD_THRESHOLD,
    ngram_size: int = SIMILARITY_NGRAM_SIZE,
) -> bool:
    """Reject exact match, any 6-word stopword-removed overlap, or stopword-filtered Jaccard >= threshold."""
    if not candidate_norm:
        return False
    cand_filtered = [w for w in candidate_norm.split() if w not in _SIMILARITY_STOPWORDS]
    cand_content = set(cand_filtered)
    cand_ngrams = (
        {tuple(cand_filtered[i:i + ngram_size]) for i in range(len(cand_filtered) - ngram_size + 1)}
        if len(cand_filtered) >= ngram_size
        else set()
    )

    for ref_norm in reference_norms:
        if not ref_norm:
            continue
        if candidate_norm == ref_norm:
            return True
        ref_filtered = [w for w in ref_norm.split() if w not in _SIMILARITY_STOPWORDS]
        if cand_ngrams and len(ref_filtered) >= ngram_size:
            if any(
                tuple(ref_filtered[i:i + ngram_size]) in cand_ngrams
                for i in range(len(ref_filtered) - ngram_size + 1)
            ):
                return True
        ref_content = set(ref_filtered)
        if cand_content and ref_content:
            union_len = len(cand_content | ref_content)
            if union_len > 0 and (len(cand_content & ref_content) / union_len) >= threshold:
                return True
    return False


def _has_grammar_issue(text: str) -> bool:
    """Light grammar check: consecutive repeated words or broken punctuation/parentheses."""
    stripped = (text or "").strip()
    if not stripped:
        return True
    if _re_mod.search(r"\b([a-zA-Z]{2,})\s+\1\b", stripped, _re_mod.IGNORECASE):
        return True
    if _re_mod.search(r"(?<!\.)\.\.(?!\.)|,,|,\s*[.!?]|[!?]\s*,", stripped):
        return True
    if stripped.count("(") != stripped.count(")"):
        return True
    return False


def _build_location_regex(phrase: str):
    parts = (phrase or "").strip().split()
    if not parts:
        return None
    pattern = r"\s+".join(_re_mod.escape(p) for p in parts)
    return _re_mod.compile(r"(?<!\w)" + pattern + r"(?!\w)", _re_mod.IGNORECASE)


def _detect_location_mentions(text: str, business_name_re, area_re, city_re) -> tuple[bool, bool]:
    """Return (has_area, has_city) outside business_name occurrences."""
    scrubbed = text or ""
    if business_name_re:
        scrubbed = business_name_re.sub(" ", scrubbed)

    has_area = False
    has_city = False
    if area_re and city_re:
        if len(area_re.pattern) >= len(city_re.pattern):
            if area_re.search(scrubbed):
                has_area = True
                scrubbed = area_re.sub(" ", scrubbed)
            has_city = bool(city_re.search(scrubbed))
        else:
            if city_re.search(scrubbed):
                has_city = True
                scrubbed = city_re.sub(" ", scrubbed)
            has_area = bool(area_re.search(scrubbed))
    elif area_re:
        has_area = bool(area_re.search(scrubbed))
    elif city_re:
        has_city = bool(city_re.search(scrubbed))

    return has_area, has_city


def _truncate_to_last_sentence(text: str, max_words: int = 40) -> tuple[str, bool]:
    """Keep full sentences fitting within max_words; never cut mid-sentence or return empty."""
    src = (text or "").strip()
    if not src:
        return "", False
    if len(src.split()) <= max_words:
        return src, True

    sentence_end_re = _re_mod.compile(
        r"(?<!\bDr)(?<!\bMr)(?<!\bMs)(?<!\bMrs)(?<!\bSt)(?<!\bRs)[.!?…]+[\"'”’\)\]]*(?=\s|$)"
    )
    kept_end = 0
    for m in sentence_end_re.finditer(src):
        candidate_prefix = src[: m.end()].strip()
        if len(candidate_prefix.split()) <= max_words:
            kept_end = m.end()
        else:
            break

    if kept_end > 0:
        return src[:kept_end].strip(), True
    return src, False


def _has_abrupt_ending(text: str) -> bool:
    """Reject reviews missing terminal punctuation (before optional trailing emoji) or ending abruptly."""
    stripped = (text or "").strip()
    if not stripped:
        return True
    core = _TRAILING_EMOJI_WS_RE.sub("", stripped)
    if not core:
        return True
    if not _re_mod.search(r'[.!?…]["\')\]]*$', core):
        return True
    body = _re_mod.sub(r'[.!?…"\')\]]+$', '', core).strip()
    if not body:
        return True
    sentences = [
        seg.strip()
        for seg in _re_mod.split(r'(?<!\bDr)(?<!\bMr)(?<!\bMs)(?<!\bMrs)(?<!\bSt)(?<!\bRs)[.!?…]+\s+', body)
        if seg.strip()
    ]
    last_sentence = sentences[-1] if sentences else body
    words = _re_mod.findall(r"[A-Za-z0-9\u0900-\u097F'\u2019-]+", last_sentence)
    if len(words) <= 1:
        return True
    if len(words) <= 2:
        normalized_last = " ".join(w.replace("\u2019", "'").lower() for w in words)
        if normalized_last in _ABRUPT_END_WORDS:
            return True
    return False


INVENTED_SPECIFICS_CONFIG = {
    "service_other": (
        r"mock tests?",
        r"labs?",
        r"homework",
        r"scholarships?",
        r"rank(?:ing)?s?",
        r"toppers?",
        r"placements?",
        r"refund",
        r"discounts?",
        r"certificates?",
        r"fee structure",
        r"fees?",
        r"results online",
        r"(?:study|course) material",
        r"(?:\d+\s*(?:minutes?|hours?|days?|weeks?)|an\s+hour)",
    ),
    "jewellery_retail_hard": (
        r"diamond-studded",
        r"gold",
        r"diamond",
        r"silver",
        r"platinum",
        r"pearl",
        r"hallmarked?",
        r"certified",
        r"genuine",
        r"22k",
        r"18k",
        r"carat",
        r"kundan",
        r"polki",
        r"metallic",
    ),
    "jewellery_retail_soft": (
        r"lightweight",
        r"handcrafted",
        r"trim",
    ),
    "nonfood_all": (
        r"mazedar",
        r"maza",
        r"mast",
        r"projects?",
        r"real-world",
        r"hands-on",
        r"marks",
    ),
}


def _is_jewellery_retail_context(effective_category: str, place_word: str) -> bool:
    cat_low = (effective_category or "").lower()
    pw = (place_word or "").lower().strip()
    return (
        any(tok in cat_low for tok in ("jewel", "retail", "fashion", "mart", "grocery", "boutique", "handbag"))
        or pw in ("store", "mart")
    )


def _match_specific_terms(variant: str, patterns: list[str], allowed_blob: str) -> list[str]:
    import re as _re
    if not patterns:
        return []
    spec_re = _re.compile(r"\b(?:" + "|".join(patterns) + r")\b", _re.IGNORECASE)
    matches = []
    for match in spec_re.finditer(variant):
        matched_word = match.group(0).lower().strip()
        singular_word = matched_word[:-1] if matched_word.endswith("s") and len(matched_word) > 3 else matched_word
        if matched_word in allowed_blob or singular_word in allowed_blob:
            continue
        matches.append(matched_word)
    return matches


def _find_invented_specific_hits(
    variants: list[str],
    effective_category: str,
    place_word: str,
    is_nonfood_cat: bool,
    business_name: str,
    category_label: str,
    selected_items: list[str],
) -> list[str]:
    """Return variants mentioning banned hard invented specifics unless supplied in name/label/items."""
    if not is_nonfood_cat:
        return []
    is_jewellery_retail = _is_jewellery_retail_context(effective_category, place_word)
    patterns = list(INVENTED_SPECIFICS_CONFIG["nonfood_all"])
    if is_jewellery_retail:
        patterns.extend(INVENTED_SPECIFICS_CONFIG["jewellery_retail_hard"])
    else:
        patterns.extend(INVENTED_SPECIFICS_CONFIG["service_other"])

    allowed_blob = " ".join(
        [business_name or "", category_label or "", *(selected_items or [])]
    ).lower()

    hits = []
    for variant in variants:
        if _match_specific_terms(variant, patterns, allowed_blob):
            hits.append(variant)
    return hits


def _find_jewellery_soft_hits(
    variant: str,
    effective_category: str,
    place_word: str,
    is_nonfood_cat: bool,
    business_name: str,
    category_label: str,
    selected_items: list[str],
) -> list[str]:
    """Return non-blocking soft jewellery/retail descriptor hits for observability logging only."""
    if not is_nonfood_cat or not _is_jewellery_retail_context(effective_category, place_word):
        return []
    allowed_blob = " ".join(
        [business_name or "", category_label or "", *(selected_items or [])]
    ).lower()
    return _match_specific_terms(
        variant,
        list(INVENTED_SPECIFICS_CONFIG["jewellery_retail_soft"]),
        allowed_blob,
    )


def get_fallback_review(
    business_name: str,
    language: str,
    index: int,
    selected_items: list = None,
    rating: int = None,
) -> str:
    name = business_name or 'this place'
    items_list = [str(x).strip() for x in (selected_items or []) if str(x).strip()]
    items_str = ", ".join(items_list) if items_list else ""

    item1 = items_list[0] if len(items_list) > 0 else items_str
    item2 = items_list[1] if len(items_list) > 1 else items_str
    item3 = items_list[2] if len(items_list) > 2 else items_str

    if rating is not None and rating <= 3:
        fallbacks = {
            'english': [
                f"Visited {name} recently and overall things were decent." + (f" Tried {item1} during the visit." if item1 else " Staff handled basic requests adequately."),
                f"Had an ordinary experience at {name} with fair service speed." + (f" The {item2} was reasonably good overall." if item2 else " Things went fine without major issues."),
                f"Stopped by {name} and found the experience satisfactory overall." + (f" Included {item3} in our session." if item3 else " Staff stayed polite and attentive enough."),
                f"Service at {name} was acceptable though there is room to improve." + (f" Picked {item1} which worked fine for us." if item1 else " Most parts of the visit were steady."),
                f"Overall {name} offered a standard visit with helpful enough staff." + (f" Tried {item2} and the quality was okay." if item2 else " Might consider returning again later."),
            ],
            'hinglish': [
                f"{name} par visit theek raha aur basic kaam bina dikkat ke ho gaya." + (f" {item1} ka experience bhi decent raha." if item1 else " Staff ka behaviour polite aur helpful tha."),
                f"{name} mein service average rahi par staff ne dhyan se handle kiya." + (f" {item2} theek thaak aur kaam ka laga." if item2 else " Overall kaam smoothly complete raha."),
                f"{name} ka experience normal raha aur staff ne politely baat ki." + (f" {item3} try kiya jo okay laga." if item3 else " Thoda aur better ho sakta tha overall."),
                f"{name} par kaam bina zyada problem ke ho gaya aur staff supportive tha." + (f" {item1} average par satisfactory raha." if item1 else " General experience theek aur balanced raha."),
                f"{name} ki service theek lagi par thodi aur speed better ho sakti hai." + (f" {item2} ke liye visit balanced raha." if item2 else " Overall decent aur fair experience raha."),
            ],
        }
    else:
        fallbacks = {
            'english': [
                f"Smooth experience from start to finish at {name}." + (f" Specially liked the {item1} here." if item1 else " Worth visiting again for reliable service."),
                f"Service at {name} was prompt and everything was handled professionally." + (f" Tried the {item2} and really liked it." if item2 else " Staff stayed attentive and polite throughout."),
                f"Welcoming setup at {name} with courteous staff who guided us well." + (f" The {item3} clearly stood out here." if item3 else " Happy with how smoothly things went."),
                f"Well-organized and steady service throughout our visit to {name}." + (f" Loved choosing the {item1} this time." if item1 else " Will gladly visit this place again."),
                f"Polite staff at {name} kept everything comfortable and unhurried." + (f" Checking out the {item2} was worthwhile." if item2 else " Solid quality and attentive care overall."),
            ],
            'hinglish': [
                f"{name} par service kaafi smooth rahi aur staff behaviour bhi acha tha." + (f" {item1} ka experience sach mein pasand aaya." if item1 else " Overall visit kaafi comfortable aur positive raha."),
                f"{name} mein staff kaafi polite aur attentive tha shuru se aakhir tak." + (f" {item2} try kiya jo kaafi badiya laga." if item2 else " Sab kuch aaram se aur smoothly complete raha."),
                f"{name} ka setup calm aur organized laga aur guidance clear thi." + (f" {item3} ke liye yahan aana worthwhile raha." if item3 else " Dobara yahan aana zaroor pasand hoga."),
                f"{name} par service aur guidance dono ache lage aur staff supportive tha." + (f" {item1} ne experience aur bhi better banaya." if item1 else " Bina kisi hassle ke kaam ho gaya."),
                f"{name} ki service fast aur reliable rahi aur staff ne ache se guide kiya." + (f" {item2} dekh kar kaafi acha laga." if item2 else " Overall experience kaafi satisfying aur pleasant raha."),
            ],
        }
    options = fallbacks.get((language or "english").lower(), fallbacks['english'])
    return options[index % len(options)]

async def generate_reviews(
    business_name: str,
    category: str,
    overall_rating: int,
    selected_items: list[str],
    plan: str = 'trial',
    city: str = None,
    session_id: str = None,
    return_debug: bool = False,
    category_label: str = None,
    business_type: str = None,
    previous_reviews: list[str] = None,
    area_locality: str = None,
    business_recent_reviews: list[str] = None,
    allow_location_mention: bool = True,
    **kwargs
):
    selected_items = [
        s.title() if s.islower() else s
        for s in (str(item).strip() for item in selected_items)
        if s
    ] if selected_items else []
    _bad_city = ("your city", "their city", "{", "}", "[", "<")
    business_location = (city or "").strip()
    if any(t in business_location.lower() for t in _bad_city):
        business_location = ""
    business_area = (area_locality or "").strip()
    if any(t in business_area.lower() for t in _bad_city):
        business_area = ""

    location_lines = []
    if allow_location_mention:
        if business_location:
            location_lines.append(f"- City: {business_location}")
        if business_area:
            location_lines.append(f"- Area/locality: {business_area}")
    location_block = ("\n" + "\n".join(location_lines)) if location_lines else ""
    if allow_location_mention and location_lines:
        location_rule_text = (
            "Location rule: Exactly 1 of the 3 reviews mentions the area/locality OR the city "
            "(never both in the same sentence); the other 2 reviews contain no location at all. Never invent a locality."
        )
    else:
        location_rule_text = "Do not mention any locality or city name in any review."

    import random
    import time

    _timestamp = int(time.time())
    _rand_seed = random.randint(1000, 9999)

    _openers = [
        "Walked in without expectations",
        "Heard about this place from a friend",
        "Tried this on a whim",
        "Been meaning to visit for a while",
        "Stopped by after work",
        "Came here after a long time",
        "First time visiting",
        "Was passing by and decided to check it out",
        "My colleague suggested this place",
        "Visited on a lazy Sunday",
    ]
    _storyteller_contexts_food = [
        "anniversary dinner", "birthday celebration", "team lunch",
        "date night", "family outing", "friend's get-together",
        "office party", "cousin's visit", "college reunion", "casual hangout"
    ]
    _storyteller_contexts_nonfood_default = [
        "on a friend's recommendation",
        "after seeing their reviews online",
        "while looking for a reliable place nearby",
        "for a regular requirement",
        "on a colleague's suggestion",
    ]
    _minor_issues_food = [
        "parking was a bit of a hassle",
        "the wait was slightly long",
        "it was quite crowded when we went",
        "the queue was longer than expected",
        "had to wait a bit for the order",
    ]
    _minor_issues_nonfood = [
        "parking was a bit of a hassle",
        "initial response took a little longer than expected",
        "it was quite busy when we visited",
        "took a little longer than usual to be attended to",
        "the queue was longer than expected",
    ]

    _negative_experiences_food = [
        "the food was cold when it arrived",
        "the staff was quite inattentive",
        "waited way too long for the order",
        "the quality was not what I expected",
        "got the wrong order and no one apologized",
        "the place was not clean",
        "very poor value for money",
        "the staff was rude when we complained",
    ]
    _negative_experiences_nonfood = [
        "the service was very slow and unorganized",
        "the staff was quite inattentive",
        "waited way too long to be attended to",
        "the quality was not what I expected",
        "had an issue and no one followed up or apologized",
        "the place was not well maintained",
        "very poor value for money",
        "the staff was rude when we raised a concern",
    ]

    _disappointed_closings = [
        "probably won't be coming back",
        "expected much better honestly",
        "won't recommend this to friends",
        "needs a lot of improvement",
        "was really looking forward to it but left disappointed",
        "hope they fix these issues",
    ]

    cat_ctx = get_category_context(category, category_label=category_label, business_type=business_type)
    effective_category = (category_label or "").strip() or category

    norm_btype = (business_type or "").lower().strip()
    if norm_btype == "service":
        _is_nonfood_cat = True
    elif norm_btype == "food":
        _is_nonfood_cat = False
    else:
        _is_nonfood_cat = cat_ctx["place_word"].lower() not in ["restaurant", "fine dining", "cafe", "food court", "food truck", "bakery"]

    _minor_issues = _minor_issues_nonfood if _is_nonfood_cat else _minor_issues_food
    _negative_experiences = _negative_experiences_nonfood if _is_nonfood_cat else _negative_experiences_food
    _storyteller_contexts = list(_storyteller_contexts_nonfood_default) if _is_nonfood_cat else list(_storyteller_contexts_food)

    if cat_ctx["place_word"] == "firm":
        _storyteller_contexts = [
            "to get my ITR filed",
            "for GST registration for my new business",
            "on a colleague's recommendation",
            "for tax consultation before financial year end",
            "to sort out my company registration",
            "after seeing their reviews online",
            "for my father's income tax matters",
        ]
    elif cat_ctx["place_word"] == "institute":
        _storyteller_contexts = [
            "after joining their batch this semester",
            "on my friend's recommendation",
            "to prepare for competitive exams",
            "after comparing multiple coaching centers",
            "for my younger sibling's admission",
            "to improve my weak subjects",
            "after seeing their results online",
        ]
    elif cat_ctx["place_word"] == "clinic":
        _storyteller_contexts = [
            "on a family member's recommendation",
            "for a routine checkup",
            "after searching online",
            "for a second opinion",
            "on my colleague's suggestion",
        ]
    elif cat_ctx["place_word"] == "agency" and "real estate" in category.lower().replace("_", " "):
        _storyteller_contexts = [
            "to buy a new flat",
            "while looking for a rental property",
            "for a commercial space lease",
            "on a friend's recommendation for property investment",
            "to sell our old property",
            "for a site visit",
            "after seeing their property listings online",
        ]
    elif cat_ctx["place_word"] == "salon":
        _storyteller_contexts = [
            "ahead of a family function this weekend",
            "for my regular grooming session",
            "on a friend's recommendation",
            "after seeing their styling work online",
            "for a haircut and cleanup before an event",
        ]
    elif cat_ctx["place_word"] == "spa":
        _storyteller_contexts = [
            "after a hectic work week",
            "for a weekend relaxation session",
            "on a friend's recommendation",
            "as a relaxing break",
            "after reading good reviews online",
        ]
    elif cat_ctx["place_word"] == "gym":
        _storyteller_contexts = [
            "to restart my fitness routine",
            "on a colleague's recommendation",
            "while looking for a gym near home",
            "to stay consistent with workouts",
            "after trying a trial session",
        ]
    elif cat_ctx["place_word"] == "hotel":
        _storyteller_contexts = [
            "during a weekend family trip",
            "on a business trip to the city",
            "for a short stay",
            "while attending a family event nearby",
            "after reading positive reviews online",
        ]
    elif cat_ctx["place_word"] in ("store", "mart") and "jewellery" not in category.lower():
        _storyteller_contexts = [
            "for weekend shopping",
            "while picking up daily essentials",
            "on a neighbour's recommendation",
            "after spotting the store nearby",
            "for family shopping",
        ]

    if cat_ctx["place_word"] == "store" and "jewellery" in category.lower():
        _storyteller_contexts = [
            "for my sister's wedding shopping",
            "to buy bridal jewellery for my own wedding",
            "for an engagement ceremony",
            "on a family member's recommendation",
            "for festive season shopping",
            "to get a customized jewellery set made",
            "after seeing their designs online",
        ]

    if cat_ctx["place_word"] == "salon":
        _openers = [
            "Finally got the haircut I always wanted...",
            "The stylist really understood what I was looking for...",
            "Such a clean and relaxing atmosphere...",
            "Everyone noticed the change after my visit...",
            "Great quality at a very reasonable price..."
        ]

    if cat_ctx["place_word"] == "gym":
        _openers = [
            "This gym genuinely changed my fitness routine...",
            "The trainers here actually push you in the right way...",
            "Clean equipment, proper AC, no overcrowding...",
            "The energy and crowd here keeps you motivated...",
            "Visible results within weeks of joining..."
        ]

    _r1_opener = random.choice(_openers)
    _r2_context = random.choice(_storyteller_contexts)
    _r3_issue = random.choice(_minor_issues) if overall_rating <= 4 else None

    # Rating ke hisaab se seed pick karo
    if overall_rating <= 2:
        _r1_opener = random.choice(_negative_experiences)
        _r2_context = random.choice(_disappointed_closings)
        _r3_issue = random.choice(_negative_experiences + _disappointed_closings)
    elif overall_rating == 3:
        _r3_issue = random.choice(_minor_issues + _negative_experiences)
        # _r1_opener and _r2_context already randomly picked above — keep them

    place_word = cat_ctx["place_word"]
    avoid_str = ", ".join(cat_ctx["avoid_words"]) if cat_ctx["avoid_words"] else "none"
    items_list = selected_items[:5] if selected_items else []
    services_str = ", ".join(items_list) if items_list else "general experience"
    value_perception = kwargs.get("value_perception", "")
    _quality_focus = "service quality" if _is_nonfood_cat else "food quality"
    _failure_examples = (
        "poor service quality, rude staff, long wait, unaddressed mistakes etc."
        if _is_nonfood_cat
        else "cold food, rude staff, long wait, wrong order etc."
    )

    if overall_rating == 5:
        rating_instruction = "All reviews are positive. Vary tone — not everyone is equally enthusiastic."
    elif overall_rating == 4:
        rating_instruction = "Reviews are mostly positive but at least 1 must mention a minor imperfection naturally."
    elif overall_rating == 3:
        rating_instruction = """Rating is 3/5 — average experience. Reviews must reflect this honestly:
- 1 review: decent but nothing special, would try again maybe
- 1 review: specific thing was good but something else disappointed
- 1 review (if premium): neutral tone — not bad, not great
- Do NOT make these sound positive. Honest, balanced, slightly underwhelmed tone."""
    elif overall_rating == 2:
        rating_instruction = f"""Rating is 2/5 — below average experience. Reviews must reflect genuine disappointment:
- Mention specific issues (slow service, {_quality_focus}, wait time, value for money)
- Tone: disappointed but not aggressive — like a real customer who expected better
- 1 review can say they might give it another chance, others are doubtful
- Do NOT sugarcoat. These must read as genuinely critical reviews."""
    elif overall_rating == 1:
        rating_instruction = f"""Rating is 1/5 — very poor experience. Reviews must be clearly negative:
- Strong disappointment — something went clearly wrong
- Mention specific failures: {_failure_examples}
- Tone: frustrated but still factual — not abusive, just honest and critical
- Do NOT add any positive spin. These are genuine 1-star reviews."""
    else:
        rating_instruction = "Reviews are positive. Vary tone naturally."

    if overall_rating <= 2:
        rating_instruction += (
            "\n- COMPLAINT SCOPE (CRITICAL): Complaints must be generic service level only "
            "(slow response, staff attitude, disorganised, poor communication, no follow-up). "
            "Never include numbers or durations, never make claims about quality of material/instructors/safety/hygiene, "
            "and never allege legal or financial wrongdoing."
        )

    category_detail_line = f"\n- Specific business type: {category_label.strip()}" if category_label and category_label.strip() else ""
    _minor_imperfection_line = ""
    if overall_rating <= 4:
        _minor_imperfection_line = (
            "\n- Waiting time context: around 10 minutes — mention naturally in 1 review as a minor imperfection"
            if not _is_nonfood_cat
            else f"\n- Minor imperfection context: {random.choice(_minor_issues_nonfood)} — mention naturally in 1 review"
        )
    _seed3_line = (
        f'\n- Seed 3 (Use in one review): Mention this minor imperfection "{_r3_issue}"'
        if overall_rating <= 4 and _r3_issue
        else ""
    )

    variant_count = 3
    slots_rule = "Slot 1=English, Slot 2=Hinglish, Slot 3=English"
    json_example = '["review1", "review2", "review3"]'
    prev_list = [str(r).strip() for r in (previous_reviews or []) if str(r).strip()][:9]
    prev_section = (
        "\n\nPREVIOUSLY SHOWN REVIEWS (do not repeat these openings, phrasing or structure):\n"
        + "\n".join(f"- {r}" for r in prev_list)
        if prev_list
        else ""
    )
    user_prompt = f"""Business: {business_name} | Category: {effective_category}{category_detail_line}{location_block}
- Selected services/items (mention at least 1 naturally in EACH review, vary phrasing): {services_str}
- Session (do not output): {session_id} | Rating: {overall_rating}/5
- Value perception: {value_perception if value_perception else "not specified"} (mention in max 1 review if specified)
{rating_instruction}{_minor_imperfection_line}

CATEGORY RULES:
- place_word = "{place_word}" (use this for a {effective_category if category_label and category_label.strip() else place_word}; avoid words: {avoid_str})
- Ban "restaurant" unless place_word="restaurant"; ban "dinner" unless place_word is "restaurant" or "fine dining".

SEEDS ({_timestamp}-{_rand_seed}):
- Seed 1: Start/reference "{_r1_opener}"
- Seed 2: Context "{_r2_context}"{_seed3_line}

RULES:
- Each review 25-35 words, max 3 short lines, one idea per review, no filler/intro/outro.
- {slots_rule} (strict language purity).
- {location_rule_text}
- 1 soft category keyword per review (no stuffing, no repeated exact phrase, no "best X in Y"); human tone always wins.
- Business name max 2; no duplicate starting words or structures.
- Output ONLY a valid JSON array of {variant_count} strings, no markdown:
{json_example}{prev_section}"""

    _place = cat_ctx["place_word"]
    _non_dining = _is_nonfood_cat or _place.lower() not in ["restaurant", "fine dining"]
    print(f"[DEBUG] category={category}, label={category_label}, business_type={business_type}, place_word={_place}, non_dining={_non_dining}")

    max_retries = 3
    final_reviews = []
    # Bug 2 & 7: category-aware food-word retry filter for non-food categories
    _food_re = _get_food_retry_regex(_place) if _is_nonfood_cat else None
    _bad_tokens = ("your city", "their city", "{", "}", "[business", "[city", "[name", "<name>", "<city")
    _biz_name_re = _build_location_regex(business_name)
    _city_re = _build_location_regex(business_location)
    _area_re = _build_location_regex(business_area)

    def _norm_review(text_val: str) -> str:
        return " ".join(text_val.lower().split())

    accepted_slots: list = [None] * variant_count
    ai_generated_indices: set[int] = set()
    slot_soft_hits: list[int] = [0] * variant_count
    prev_sim_norms: list[str] = [normalize_review_text(r) for r in prev_list if normalize_review_text(r)]
    history_sim_norms: list[str] = [
        normalize_review_text(r) for r in (business_recent_reviews or []) if normalize_review_text(r)
    ]
    seen_norms: set[str] = {_norm_review(r) for r in prev_list}
    attempts_used = 0
    rejected_variant_count = 0
    fallback_used_count = 0
    last_reject_reason = None
    attempt_reject_entries: list[str] = []

    def _build_attempt_prompt(attempt_idx: int) -> str:
        missing_idxs = [i for i, v in enumerate(accepted_slots) if v is None]
        if attempt_idx == 0 or len(missing_idxs) == variant_count:
            return user_prompt
        missing_n = len(missing_idxs)
        slots_desc = ", ".join(
            f"Slot {i + 1} ({'Hinglish' if i == 1 else 'English'})"
            for i in missing_idxs
        )
        kept_list = [v for v in accepted_slots if v is not None]
        kept_block = "\n".join(f"- {v}" for v in kept_list)
        needs_item_hint = ""
        if items_list and not any(item.lower() in " ".join(kept_list).lower() for item in items_list):
            needs_item_hint = f"\nYou MUST mention at least one of these items: {', '.join(items_list)}."
        return (
            user_prompt
            + f"\n\nIMPORTANT PARTIAL REGENERATION: Keep previous finalized reviews untouched and generate ONLY {missing_n} new replacement review(s) for {slots_desc}.{needs_item_hint}"
            + (f"\nDo NOT repeat or closely copy these already-accepted reviews:\n{kept_block}" if kept_block else "")
            + f"\nOutput ONLY a valid JSON array of exactly {missing_n} string(s)."
        )

    def _extract_choice_content(resp_obj):
        c0 = resp_obj.choices[0] if getattr(resp_obj, "choices", None) else None
        raw = getattr(getattr(c0, "message", None), "content", None) if c0 else None
        f_reason = getattr(c0, "finish_reason", None) if c0 else None
        return (raw.strip() if isinstance(raw, str) else ""), f_reason

    for attempt in range(max_retries):
        missing_indices = [i for i, v in enumerate(accepted_slots) if v is None]
        if not missing_indices:
            break
        attempts_used += 1
        attempt_reasons: list[str] = []
        attempt_prompt = _build_attempt_prompt(attempt)
        request_max_tokens = 660
        primary_model = (os.environ.get("REVIEW_MODEL_PRIMARY") or DEFAULT_REVIEW_MODEL_PRIMARY).strip()
        fallback_model = (os.environ.get("REVIEW_MODEL_FALLBACK") or DEFAULT_REVIEW_MODEL_FALLBACK).strip()
        deepinfra_key = (os.environ.get("DEEPINFRA_API_KEY") or "").strip()
        messages_payload = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": attempt_prompt},
        ]
        try:
            text = ""
            finish_reason = None
            primary_succeeded = False

            if deepinfra_key:
                try:
                    di_client = _get_deepinfra_client(deepinfra_key)
                    di_kwargs = {
                        "model": primary_model,
                        "messages": messages_payload,
                        "temperature": _resolve_review_temperature(primary_model),
                        "max_tokens": request_max_tokens,
                        "timeout": 15.0,
                    }
                    if _supports_reasoning_effort(primary_model):
                        di_kwargs["reasoning_effort"] = "low"
                    di_resp = await asyncio.to_thread(di_client.chat.completions.create, **di_kwargs)
                    text, finish_reason = _extract_choice_content(di_resp)
                    if text:
                        primary_succeeded = True
                    else:
                        print(f"[DEBUG] Primary model returned empty text (finish_reason={finish_reason}); failing over to {fallback_model}")
                        attempt_reasons.append(f"primary_empty:{finish_reason or 'none'}")
                except Exception as primary_err:
                    print(f"[DEBUG] Primary model failed ({primary_model}): {primary_err}; failing over to {fallback_model}")
                    attempt_reasons.append("primary_error")

            if not primary_succeeded:
                try:
                    if client is None:
                        raise RuntimeError("GROQ_API_KEY is not configured")
                    fb_kwargs = {
                        "model": fallback_model,
                        "messages": messages_payload,
                        "temperature": _resolve_review_temperature(fallback_model),
                        "max_tokens": request_max_tokens,
                        "timeout": 15.0,
                    }
                    if _supports_reasoning_effort(fallback_model):
                        fb_kwargs["reasoning_effort"] = "low"
                    response = await asyncio.to_thread(client.chat.completions.create, **fb_kwargs)
                    text, finish_reason = _extract_choice_content(response)
                    if not text:
                        print(f"[DEBUG] Empty text returned! Finish reason: {finish_reason}, Usage: {getattr(response, 'usage', None)}")
                        empty_reason = "length_limit_empty" if finish_reason == "length" else "empty_response"
                        last_reject_reason = last_reject_reason or empty_reason
                        attempt_reasons.append(empty_reason)
                        continue
                except Exception as groq_err:
                    print(f"[DEBUG] Groq API Failed: {groq_err}")
                    err_str = str(groq_err)
                    is_rate_limit = ("429" in err_str) or ("rate limit" in err_str.lower()) or ("rate_limit" in err_str.lower())
                    together_key = os.environ.get("TOGETHER_API_KEY")
                    if together_key:
                        if is_rate_limit:
                            print("[DEBUG] GROQ_429 action=together")
                        print("[DEBUG] Failing over to Together AI...")
                        import openai
                        together_client = openai.OpenAI(
                            api_key=together_key,
                            base_url="https://api.together.xyz/v1",
                        )
                        together_model = "meta-llama/Llama-3.3-70B-Instruct-Turbo"
                        response = await asyncio.to_thread(
                            together_client.chat.completions.create,
                            model=together_model,
                            messages=messages_payload,
                            temperature=_resolve_review_temperature(together_model),
                            max_tokens=request_max_tokens,
                        )
                        text, _ = _extract_choice_content(response)
                        if not text:
                            last_reject_reason = last_reject_reason or "empty_response"
                            attempt_reasons.append("empty_response")
                            continue
                    else:
                        if is_rate_limit:
                            print("[DEBUG] GROQ_429 action=wait")
                            if attempt < max_retries - 1:
                                m_wait = _re_mod.search(r"try again in\s+(\d+(?:\.\d+)?)\s*s", err_str, _re_mod.IGNORECASE)
                                wait_secs = min(float(m_wait.group(1)), 6.0) if m_wait else 2.0
                                await asyncio.sleep(wait_secs)
                        raise groq_err

            import re
            match = re.search(r'\[.*\]', text, re.DOTALL)
            if match:
                text = match.group(0)

            text = text.replace('```json', '').replace('```', '').strip()

            try:
                parsed = json.loads(text)
                variants = parsed if isinstance(parsed, list) else []
            except Exception as e:
                print(f"Failed to parse JSON from Groq: {e}\nRaw Text: {text}")
                variants = []
                attempt_reasons.append("json_parse_fail")
                last_reject_reason = last_reject_reason or "json_parse_fail"

            cleaned = [v.strip() for v in variants if isinstance(v, str) and len(v.strip()) > 10]

            def _validate_candidate(raw_cand: str):
                fixed_text = re.sub(r'\brestaurant\b', _place, raw_cand, flags=re.IGNORECASE)
                if _non_dining:
                    fixed_text = re.sub(r'\bdinner kiya\b', f'{_place} visit kiya', fixed_text, flags=re.IGNORECASE)
                    fixed_text = re.sub(r'\blunch kiya\b', f'{_place} visit kiya', fixed_text, flags=re.IGNORECASE)
                    fixed_text = re.sub(r'\bdinner\b', 'visit', fixed_text, flags=re.IGNORECASE)
                    fixed_text = re.sub(r'\blunch\b', 'visit', fixed_text, flags=re.IGNORECASE)
                if any(t in fixed_text.lower() for t in _bad_tokens):
                    return None, None, "unresolved_placeholder"
                if _food_re and _food_re.search(fixed_text):
                    return None, None, "nonfood_banned_words_exhausted"
                if _find_invented_specific_hits(
                    [fixed_text],
                    effective_category=effective_category,
                    place_word=_place,
                    is_nonfood_cat=_is_nonfood_cat,
                    business_name=business_name,
                    category_label=category_label,
                    selected_items=items_list,
                ):
                    return None, None, "nonfood_invented_specifics_exhausted"
                if _GENDERED_HINGLISH_RE.search(fixed_text):
                    return None, None, "gendered_hinglish_exhausted"
                if _FEMALE_ONLY_HINGLISH_RE.search(fixed_text):
                    return None, None, "female_only_hinglish"
                fixed_text, within_word_limit = _truncate_to_last_sentence(fixed_text, max_words=40)
                if not within_word_limit:
                    return None, None, "exceeds_word_limit"
                if _has_abrupt_ending(fixed_text):
                    return None, None, "abrupt_ending"
                if _has_grammar_issue(fixed_text):
                    return None, None, "grammar_sanity_failed"
                has_area, has_city = _detect_location_mentions(fixed_text, _biz_name_re, _area_re, _city_re)
                if not allow_location_mention:
                    if has_area or has_city:
                        return None, None, "location_not_allowed"
                else:
                    if has_area and has_city:
                        return None, None, "location_over_limit"
                    if (has_area or has_city) and any(
                        any(_detect_location_mentions(v, _biz_name_re, _area_re, _city_re))
                        for v in accepted_slots
                        if v is not None
                    ):
                        return None, None, "location_over_limit"
                if _RELATIVE_STORY_RE.search(fixed_text) and any(
                    _RELATIVE_STORY_RE.search(v) for v in accepted_slots if v is not None
                ):
                    return None, None, "relative_story_limit"
                cand_norm = _norm_review(fixed_text)
                if cand_norm in seen_norms:
                    return None, None, "duplicate_variant"
                cand_sim_norm = normalize_review_text(fixed_text)
                batch_sim_norms = [normalize_review_text(v) for v in accepted_slots if v is not None]
                if _is_too_similar(cand_sim_norm, batch_sim_norms + prev_sim_norms + history_sim_norms):
                    return None, None, "too_similar"
                return fixed_text, cand_norm, None

            def _accept_into_slot(slot_idx: int, fixed_text: str, cand_norm: str) -> None:
                soft_terms = _find_jewellery_soft_hits(
                    fixed_text,
                    effective_category=effective_category,
                    place_word=_place,
                    is_nonfood_cat=_is_nonfood_cat,
                    business_name=business_name,
                    category_label=category_label,
                    selected_items=items_list,
                )
                if soft_terms:
                    print(f"[DEBUG] JEWELLERY_SOFT_HIT category={category} count={len(soft_terms)}")
                slot_soft_hits[slot_idx] = len(soft_terms)
                accepted_slots[slot_idx] = fixed_text
                ai_generated_indices.add(slot_idx)
                seen_norms.add(cand_norm)

            for slot_idx, candidate in zip(missing_indices, cleaned):
                fixed, norm, reject_reason = _validate_candidate(candidate)
                if reject_reason:
                    rejected_variant_count += 1
                    last_reject_reason = reject_reason
                    attempt_reasons.append(f"slot{slot_idx + 1}:{reject_reason}")
                    continue
                _accept_into_slot(slot_idx, fixed, norm)

            for extra_cand in cleaned[len(missing_indices):]:
                open_idx = next((idx for idx in missing_indices if accepted_slots[idx] is None), None)
                if open_idx is None:
                    break
                fixed, norm, _reject_reason = _validate_candidate(extra_cand)
                if fixed is None:
                    if _reject_reason:
                        rejected_variant_count += 1
                        last_reject_reason = _reject_reason
                        attempt_reasons.append(f"slot{open_idx + 1}:{_reject_reason}")
                    continue
                _accept_into_slot(open_idx, fixed, norm)

            # Ensure at least one accepted review mentions a selected item when retries remain
            accepted_now = [v for v in accepted_slots if v is not None]
            if (
                items_list
                and len(accepted_now) == variant_count
                and not any(item.lower() in " ".join(accepted_now).lower() for item in items_list)
                and attempt < max_retries - 1
            ):
                last_idx = variant_count - 1
                if accepted_slots[last_idx] is not None:
                    seen_norms.discard(_norm_review(accepted_slots[last_idx]))
                    accepted_slots[last_idx] = None
                    ai_generated_indices.discard(last_idx)
                    slot_soft_hits[last_idx] = 0
                    rejected_variant_count += 1
                    last_reject_reason = "missing_selected_item"
                    attempt_reasons.append(f"slot{last_idx + 1}:missing_selected_item")

        except Exception as e:
            print(f"Groq error: {e}")
            err_reason = "api_error" if ("groq_err" in locals() or "429" in str(e)) else "total_failure"
            attempt_reasons.append(err_reason)
            if attempt == max_retries - 1:
                if "429" in str(e) or "rate limit" in str(e).lower():
                    global LAST_RATE_LIMIT_ALERT_TIME
                    current_time = time.time()
                    if current_time - LAST_RATE_LIMIT_ALERT_TIME > 3600: # 1 hour throttle
                        try:
                            from services.email_service import send_groq_rate_limit_alert
                            send_groq_rate_limit_alert(business_name, str(e))
                            LAST_RATE_LIMIT_ALERT_TIME = current_time
                        except Exception as email_e:
                            print(f"Failed to send rate limit alert: {email_e}")
                last_reject_reason = last_reject_reason or err_reason
        finally:
            if attempt_reasons:
                attempt_reject_entries.append(f"attempt{attempts_used}=[{','.join(attempt_reasons)}]")

    fb_offset_base = len(prev_list)
    for idx in range(variant_count):
        if accepted_slots[idx] is None:
            lang = 'hinglish' if idx == 1 else 'english'
            chosen_fb = None
            for offset in range(5):
                candidate_fb = get_fallback_review(business_name, lang, fb_offset_base + idx + offset, selected_items, rating=overall_rating)
                if _norm_review(candidate_fb) not in seen_norms:
                    chosen_fb = candidate_fb
                    break
            if chosen_fb is None:
                chosen_fb = get_fallback_review(business_name, lang, fb_offset_base + idx, selected_items, rating=overall_rating)
            accepted_slots[idx] = chosen_fb
            seen_norms.add(_norm_review(chosen_fb))
            fallback_used_count += 1

    safe_reviews = []
    for idx, rev in enumerate(accepted_slots[:variant_count]):
        lang = 'hinglish' if idx == 1 else 'english'
        trimmed_rev, _ = _truncate_to_last_sentence(rev or "", max_words=40)
        if not trimmed_rev:
            trimmed_rev = get_fallback_review(business_name, lang, idx, selected_items, rating=overall_rating)
        safe_reviews.append(trimmed_rev)
    final_reviews = safe_reviews
    soft_hits = sum(slot_soft_hits)
    attempts_summary = f"attempts={attempts_used}"
    attempts_detail = (
        f"{attempts_summary}; {'; '.join(attempt_reject_entries)}"
        if attempt_reject_entries
        else attempts_summary
    )
    if fallback_used_count > 0:
        event_reason = f"{last_reject_reason or 'partial_generation_fail'} ({attempts_detail})"
        print(f"[DEBUG] GROQ_FALLBACK_USED ({fallback_used_count}/{variant_count}, reason={event_reason})")
        _log_ai_event(business_name, category, "fallback", event_reason)
    else:
        event_reason = attempts_detail
        print(f"[DEBUG] GROQ_SUCCESS ({len(final_reviews)} AI variants generated, {event_reason})")
        _log_ai_event(business_name, category, "success", event_reason)

    print(
        f"[REVIEW_SUMMARY] category={category} overall_rating={overall_rating} "
        f"attempts={attempts_used} rejected_variant_count={rejected_variant_count} "
        f"fallback_used_count={fallback_used_count} soft_hits={soft_hits}"
    )

    if return_debug:
        return {
            "reviews": final_reviews,
            "ai_generated_reviews": [rev for idx, rev in enumerate(final_reviews) if idx in ai_generated_indices],
            "attempts_used": attempts_used,
            "rejected_variant_count": rejected_variant_count,
            "attempt_reject_reasons": list(attempt_reject_entries),
            "fallback_used_count": fallback_used_count,
            "event_reason": event_reason,
            "location_mention": allow_location_mention,
            "place_word": _place,
            "avoid_words": avoid_str.split(", ") if avoid_str else [],
            "storyteller_context": _r2_context,
            "r1_opener": _r1_opener,
            "r3_issue": _r3_issue
        }
        
    return final_reviews

async def generate_business_insights(data: dict) -> list[dict]:
    prompt = f"""You are a business advisor for Indian local businesses. Be specific and data-driven.

Business: {data.get('name')} ({data.get('category')}) in {data.get('city', 'India')}
Data: Last 90 days

Rating averages (out of 5):
Overall: {data.get('avg_overall', 0)}, Food: {data.get('avg_food', 0)}, 
Service: {data.get('avg_service', 0)}, Atmosphere: {data.get('avg_atmosphere', 0)}

Worst time slots: {json.dumps(data.get('worst_slots', []))}
Negative keywords: {', '.join(data.get('negative_keywords', []))}
Top items: {', '.join(data.get('top_items', []))}
Funnel: Scan->Open {data.get('scan_to_open', 0)}%, Open->Copy {data.get('open_to_copy', 0)}%

Return ONLY JSON array (3-5 insights). Structure:
[{{"severity":"red|yellow|green","area":"string","problem":"string","evidence":"string","action":"string"}}]"""

    try:
        response = await asyncio.to_thread(
            client.chat.completions.create,
            model="openai/gpt-oss-20b",
            messages=[{"role": "user", "content": prompt}],
            temperature=0.3,
            max_tokens=1500,
            reasoning_effort="low"
        )
        text = response.choices[0].message.content.strip()
        text = text.replace('```json', '').replace('```', '').strip()
        return json.loads(text)
    except Exception as e:
        print(f"Groq insights error: {e}")
        return []

async def extract_menu_from_image(file_bytes: bytes, mime_type: str = "image/jpeg") -> dict:
    import base64
    images_b64 = []
    try:
        is_pdf = bool(mime_type and ('pdf' in mime_type.lower() or 'octet-stream' in mime_type.lower()))
        if is_pdf:
            try:
                import fitz
                doc = fitz.open(stream=file_bytes, filetype="pdf")
                if len(doc) == 0:
                    raise Exception("Empty PDF")
                for page in doc:
                    pix = page.get_pixmap(matrix=fitz.Matrix(2, 2))
                    images_b64.append(base64.b64encode(pix.tobytes("jpeg")).decode('utf-8'))
            except Exception as e:
                print(f"PDF conversion failed: {e}")
                if mime_type and 'pdf' in mime_type.lower():
                    return {
                        "error": "Could not read this PDF — try uploading it as images instead",
                        "menuCategories": [],
                        "highlightDishes": "",
                        "signatureDish": ""
                    }
                else:
                    images_b64 = [base64.b64encode(file_bytes).decode('utf-8')]
        else:
            images_b64 = [base64.b64encode(file_bytes).decode('utf-8')]

        if not images_b64:
            return {"error": "No images found to process", "menuCategories": []}

        base_prompt = """Extract all menu items and return ONLY this JSON, no markdown:
{
  "h": "string (highlight dishes)",
  "s": "string (signature dish)",
  "c": [
    {
      "c": "string (category name)",
      "i": [
        {
          "n": "string (item name)",
          "e": "🍔",
          "p": "string (price or null)"
        }
      ]
    }
  ]
}
Rules: ONLY JSON, no code blocks, clean item names, keep currency symbols."""

        final_categories = []
        final_signature_dishes = []
        final_highlight_dishes = []
        
        def add_unique_str(collection, item_to_add):
            item_str = str(item_to_add).strip()
            if not item_str: return
            if not any(existing.lower() == item_str.lower() for existing in collection):
                collection.append(item_str)

        for b64_image in images_b64:
            fully_extracted_cats = []
            pass_num = 0
            max_passes = 4
            
            while pass_num < max_passes:
                pass_num += 1
                current_prompt = base_prompt
                if fully_extracted_cats:
                    current_prompt += f"\n\nCRITICAL: You already completely extracted these categories: {', '.join(fully_extracted_cats)}. DO NOT output them again. Extract ONLY the remaining categories and items from the image."
                
                messages_payload = [
                    {
                        "role": "user",
                        "content": [
                            {
                                "type": "image_url",
                                "image_url": {
                                    "url": f"data:image/jpeg;base64,{b64_image}"
                                }
                            },
                            {
                                "type": "text",
                                "text": current_prompt
                            }
                        ]
                    }
                ]
                
                try:
                    response = await asyncio.to_thread(
                        client.chat.completions.create,
                        model="qwen/qwen3.8-27b",
                        messages=messages_payload,
                        temperature=0.1,
                        max_tokens=900,
                        response_format={"type": "json_object"},
                        timeout=30.0
                    )
                except Exception as e:
                    print(f"Vision API failed on pass {pass_num}: {e}")
                    break
                
                text = response.choices[0].message.content.strip()
                finish_reason = response.choices[0].finish_reason
                
                import re
                
                h_match = re.search(r'"h"\s*:\s*"([^"]*)"', text)
                if h_match: 
                    for item in h_match.group(1).replace('\\n', '\n').split('\n'):
                        if item.lower() not in ["string (highlight dishes)", ""]:
                            add_unique_str(final_highlight_dishes, item)
                            
                s_match = re.search(r'"s"\s*:\s*"([^"]*)"', text)
                if s_match: 
                    for item in s_match.group(1).replace('\\n', '\n').split('\n'):
                        if item.lower() not in ["string (signature dish)", ""]:
                            add_unique_str(final_signature_dishes, item)

                cat_matches = list(re.finditer(r'"c"\s*:\s*"([^"]+)"', text))
                
                for i, match in enumerate(cat_matches):
                    cat_name = match.group(1).strip()
                    if not cat_name or cat_name == "string (category name)": continue
                    
                    start_idx = match.end()
                    end_idx = cat_matches[i+1].start() if i + 1 < len(cat_matches) else len(text)
                    cat_content = text[start_idx:end_idx]
                    
                    is_fully_extracted = (i < len(cat_matches) - 1) or (finish_reason != "length")
                    if is_fully_extracted and cat_name not in fully_extracted_cats:
                        fully_extracted_cats.append(cat_name)
                    
                    existing_cat = next((c for c in final_categories if c["category"].lower() == cat_name.lower()), None)
                    if not existing_cat:
                        existing_cat = {"category": cat_name, "items": []}
                        final_categories.append(existing_cat)
                    
                    item_blocks = re.finditer(r'\{([^{}]*)(?:\}|\Z)', cat_content)
                    for ib_match in item_blocks:
                        ib_text = ib_match.group(1)
                        
                        name_m = re.search(r'"n"\s*:\s*"([^"]+)"', ib_text)
                        emoji_m = re.search(r'"e"\s*:\s*"([^"]+)"', ib_text)
                        price_m = re.search(r'"p"\s*:\s*("[^"]*"|null|\d+)', ib_text)
                        
                        if name_m:
                            item_name = name_m.group(1).strip()
                            if not item_name or item_name == "string (item name)": continue
                            
                            emoji = emoji_m.group(1) if emoji_m else "🍔"
                            price_raw = price_m.group(1) if price_m else "null"
                            if price_raw == 'null' or price_raw == '"string (price or null)"': 
                                price = None
                            else: 
                                price = price_raw.strip('"')
                                
                            if not any(existing_i.get("name", "").lower() == item_name.lower() for existing_i in existing_cat["items"]):
                                existing_cat["items"].append({
                                    "name": item_name,
                                    "emoji": emoji,
                                    "price": price
                                })
                
                if finish_reason != "length":
                    break

        return {
            "highlightDishes": "\n".join(final_highlight_dishes),
            "signatureDish": "\n".join(final_signature_dishes),
            "menuCategories": final_categories
        }
        
    except Exception as e:
        import traceback
        print(f"Menu Extraction Error: {e}")
        traceback.print_exc()
        return {
            "highlightDishes": "Sample Dish",
            "signatureDish": "Sample Signature",
            "menuCategories": [],
            "error": "Menu scan temporarily unavailable, please try again"
        }
