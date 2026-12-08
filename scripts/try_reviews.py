"""Manual smoke-test script for live DeepInfra review generation.

Run locally by hand (NOT run in unit tests or CI):
    python scripts/try_reviews.py
"""

import asyncio
import os
import re
import sys
import time

from dotenv import load_dotenv

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

load_dotenv(os.path.join(REPO_ROOT, ".env"), override=True)

from services import groq_service  # noqa: E402


SAMPLE_BUSINESSES = [
    {
        "business_name": "Kesar Courtyard Kitchen",
        "category": "restaurant",
        "business_type": "food",
        "city": "Lucknow",
        "area_locality": "Gomti Nagar",
        "selected_items": ["Paneer Tikka", "Dal Makhani", "Garlic Naan"],
    },
    {
        "business_name": "Velvet Trim Salon",
        "category": "salon",
        "business_type": "service",
        "city": "Pune",
        "area_locality": "Kothrud",
        "selected_items": ["Haircut", "Beard Styling", "Hair Spa"],
    },
    {
        "business_name": "Arogya Care Clinic",
        "category": "clinic",
        "business_type": "service",
        "city": "Jaipur",
        "area_locality": "Malviya Nagar",
        "selected_items": ["General Consultation", "Health Checkup"],
    },
]

RATINGS = (5, 4, 2)
RUNS_PER_RATING = 2

_HINGLISH_MARKERS_RE = re.compile(
    r"\b(?:aur|bahut|kaafi|accha|acha|achha|badiya|badhiya|sahi|raha|rahi|tha|the|thi|"
    r"hai|hain|yahan|yaha|ke|ki|ka|ko|se|par|pe|mein|bhi|sab|zaroor|thoda|ekdum|"
    r"bilkul|karwaya|kiya|karna|chahiye|pasand|aaya|aya|laga|lagi|milega|hota)\b",
    re.IGNORECASE,
)


def _detect_slot_language(text: str, slot_index: int) -> str:
    expected = "Hinglish" if slot_index == 1 else "English"
    hinglish_hits = _HINGLISH_MARKERS_RE.findall(text or "")
    detected = "Hinglish" if len(hinglish_hits) >= 2 else "English"
    return f"expected={expected}, detected={detected} (hi_tokens={len(hinglish_hits)})"


async def main() -> None:
    deepinfra_key = (os.environ.get("DEEPINFRA_API_KEY") or "").strip()
    if not deepinfra_key:
        raise SystemExit(
            "Error: DEEPINFRA_API_KEY is missing. Add DEEPINFRA_API_KEY=... to .env (loaded via python-dotenv) or export it before running."
        )

    primary_model = (os.environ.get("REVIEW_MODEL_PRIMARY") or groq_service.DEFAULT_REVIEW_MODEL_PRIMARY).strip()
    fallback_model = (os.environ.get("REVIEW_MODEL_FALLBACK") or groq_service.DEFAULT_REVIEW_MODEL_FALLBACK).strip()
    print(f"Primary model (DeepInfra): {primary_model}")
    print(f"Fallback model (Groq):     {fallback_model}")
    print("=" * 80)

    # Avoid requiring a live DB connection just to inspect prompt + validator behavior locally
    groq_service._log_ai_event = lambda *args, **kwargs: None

    for biz_idx, biz in enumerate(SAMPLE_BUSINESSES, start=1):
        for rating in RATINGS:
            prev_reviews = None
            for run_idx in range(1, RUNS_PER_RATING + 1):
                session_id = f"try-{biz_idx}-r{rating}-run{run_idx}"
                t0 = time.perf_counter()
                dbg = await groq_service.generate_reviews(
                    business_name=biz["business_name"],
                    category=biz["category"],
                    business_type=biz["business_type"],
                    overall_rating=rating,
                    selected_items=biz["selected_items"],
                    plan="premium",
                    city=biz["city"],
                    area_locality=biz["area_locality"],
                    session_id=session_id,
                    previous_reviews=prev_reviews,
                    return_debug=True,
                )
                elapsed_s = time.perf_counter() - t0
                reviews = dbg["reviews"]
                prev_reviews = reviews
                rejected_any = dbg.get("rejected_variant_count", 0) > 0 or bool(dbg.get("attempt_reject_reasons"))

                print(
                    f"\n[{biz['category'].upper()}] {biz['business_name']} | "
                    f"Rating={rating}/5 | Run={run_idx}/{RUNS_PER_RATING} | "
                    f"Latency={elapsed_s * 1000:.0f}ms ({elapsed_s:.2f}s)"
                )
                print(
                    f"  Attempts={dbg.get('attempts_used')} | "
                    f"ValidatorRejected={rejected_any} (count={dbg.get('rejected_variant_count', 0)}) | "
                    f"FallbackUsed={dbg.get('fallback_used_count', 0)}"
                )
                if dbg.get("attempt_reject_reasons"):
                    print(f"  AttemptRejectReasons={'; '.join(dbg['attempt_reject_reasons'])}")

                for slot_idx, rev in enumerate(reviews):
                    words = len(rev.split())
                    lines = len([ln for ln in rev.splitlines() if ln.strip()]) or 1
                    lang_info = _detect_slot_language(rev, slot_idx)
                    is_ai = rev in dbg.get("ai_generated_reviews", [])
                    src = "AI" if is_ai else "FALLBACK"
                    print(f"  Slot {slot_idx + 1} [{src}] ({words} words, {lines} lines, {lang_info}):")
                    print(f"    {rev}")


if __name__ == "__main__":
    asyncio.run(main())
