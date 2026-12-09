"""Manual smoke-test script for live review generation (DeepInfra/Groq).

Run locally by hand (NOT run in unit tests or CI):
    python scripts/try_reviews.py
    python scripts/try_reviews.py --groq-only --ratings 5 --runs 2 --pause 15
"""

import argparse
import asyncio
from collections import Counter
import os
import re
import sys
import time

from dotenv import load_dotenv

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO_ROOT not in sys.path:
    sys.path.insert(0, REPO_ROOT)

load_dotenv(os.path.join(REPO_ROOT, ".env"), override=False)

from groq import Groq  # noqa: E402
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
    {
        "business_name": "Sample Coaching Institute",
        "category": "coaching institute",
        "business_type": "service",
        "city": "Kota",
        "area_locality": "Talwandi",
        "selected_items": ["NEET Coaching", "Mock Test Series"],
    },
]

DEFAULT_RATINGS = (5, 4, 2)
DEFAULT_RUNS_PER_RATING = 2


def _parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Manual live review generation smoke test.")
    parser.add_argument(
        "--groq-only",
        action="store_true",
        help="Skip DeepInfra (and Together) entirely; no DEEPINFRA_API_KEY required.",
    )
    parser.add_argument(
        "--ratings",
        default=",".join(str(r) for r in DEFAULT_RATINGS),
        help="Comma-separated star ratings to test per business (default: 5,4,2).",
    )
    parser.add_argument(
        "--runs",
        type=int,
        default=DEFAULT_RUNS_PER_RATING,
        help="Number of runs per business/rating (default: 2).",
    )
    parser.add_argument(
        "--pause",
        type=float,
        default=0.0,
        help="Seconds to pause between runs (default: 0).",
    )
    parser.add_argument(
        "--max-consecutive-429",
        type=int,
        default=3,
        help="Stop immediately after N consecutive Groq 429 errors (default: 3, 0 disables).",
    )
    return parser.parse_args()


def _detect_slot_language(text: str, slot_index: int, scrub_patterns: list) -> tuple[str, int, str]:
    expected = "Hinglish" if slot_index == 1 else "English"
    hi_count = groq_service._count_roman_hindi_tokens(text or "", scrub_patterns=scrub_patterns)
    detected = "Hinglish" if hi_count >= 3 else ("Mixed" if slot_index == 1 and hi_count >= 1 else "English")
    return f"expected={expected}, detected={detected} (hi_tokens={hi_count})", hi_count, detected


async def main() -> None:
    args = _parse_args()
    ratings = tuple(int(r.strip()) for r in args.ratings.split(",") if r.strip())
    if not ratings:
        raise SystemExit("Error: --ratings must specify at least one integer rating.")
    runs_per_rating = max(1, int(args.runs))
    pause_seconds = max(0.0, float(args.pause))
    max_consecutive_429 = max(0, int(args.max_consecutive_429))

    if args.groq_only:
        os.environ.pop("DEEPINFRA_API_KEY", None)
        os.environ.pop("TOGETHER_API_KEY", None)
        groq_key = (os.environ.get("GROQ_API_KEY") or "").strip()
        if not groq_key:
            raise SystemExit(
                "Error: GROQ_API_KEY is missing. Add GROQ_API_KEY=... to .env or export it before running --groq-only."
            )
        if groq_service.client is None:
            groq_service.client = Groq(api_key=groq_key)
    else:
        deepinfra_key = (os.environ.get("DEEPINFRA_API_KEY") or "").strip()
        if not deepinfra_key:
            raise SystemExit(
                "Error: DEEPINFRA_API_KEY is missing. Add DEEPINFRA_API_KEY=... to .env (loaded via python-dotenv) or pass --groq-only."
            )

    primary_model = (os.environ.get("REVIEW_MODEL_PRIMARY") or groq_service.DEFAULT_REVIEW_MODEL_PRIMARY).strip()
    fallback_model = (os.environ.get("REVIEW_MODEL_FALLBACK") or groq_service.DEFAULT_REVIEW_MODEL_FALLBACK).strip()
    if args.groq_only:
        print("Mode:                      Groq-only (DeepInfra skipped)")
        print(f"Groq model:                {fallback_model}")
    else:
        print(f"Primary model (DeepInfra): {primary_model}")
        print(f"Fallback model (Groq):     {fallback_model}")
    print(f"Ratings={ratings} | RunsPerRating={runs_per_rating} | PauseSeconds={pause_seconds}")
    print("=" * 80)

    # Avoid requiring a live DB connection just to inspect prompt + validator behavior locally
    groq_service._log_ai_event = lambda *args, **kwargs: None

    # Count 429 rate-limit exceptions on the Groq client and abort on N consecutive 429s
    run_429_counter = [0]
    consecutive_429 = [0]
    stopped_due_to_429 = [False]
    if groq_service.client is not None:
        _orig_create = groq_service.client.chat.completions.create

        def _counting_create(*c_args, **c_kwargs):
            if stopped_due_to_429[0]:
                raise RuntimeError("Aborted after reaching consecutive 429 threshold")
            try:
                resp = _orig_create(*c_args, **c_kwargs)
                consecutive_429[0] = 0
                return resp
            except Exception as exc:
                status = getattr(exc, "status_code", None)
                err_low = str(exc or "").lower()
                if status == 429 or "429" in err_low or "rate limit" in err_low or "rate_limit" in err_low:
                    run_429_counter[0] += 1
                    consecutive_429[0] += 1
                    if max_consecutive_429 > 0 and consecutive_429[0] >= max_consecutive_429:
                        stopped_due_to_429[0] = True
                else:
                    consecutive_429[0] = 0
                raise

        groq_service.client.chat.completions.create = _counting_create

    total_runs = len(SAMPLE_BUSINESSES) * len(ratings) * runs_per_rating
    completed_runs = 0
    latencies: list[float] = []
    total_429 = 0
    total_slots = 0
    total_fallback_slots = 0
    reject_counter: Counter = Counter()
    word_counts: list[int] = []
    english_with_hindi: list[str] = []
    hinglish_not_hinglish: list[str] = []
    invented_hits: list[str] = []
    questions_found: list[str] = []
    reader_address_found: list[str] = []
    brochure_found: list[str] = []
    opening_map: dict[str, set[str]] = {}
    opening_labels: dict[str, list[str]] = {}

    for biz_idx, biz in enumerate(SAMPLE_BUSINESSES, start=1):
        if stopped_due_to_429[0]:
            break
        scrub_patterns = groq_service._build_supplied_term_scrub_patterns(
            [biz["business_name"], biz["city"], biz["area_locality"], *biz["selected_items"]]
        )
        allowed_blob = " ".join(
            [biz["business_name"], biz["category"], biz["city"], biz["area_locality"], *biz["selected_items"]]
        ).lower()
        for rating in ratings:
            if stopped_due_to_429[0]:
                break
            prev_reviews = None
            for run_idx in range(1, runs_per_rating + 1):
                if stopped_due_to_429[0]:
                    break
                if completed_runs > 0 and pause_seconds > 0:
                    print(f"\n[Pausing {pause_seconds:.0f}s before next run ({completed_runs}/{total_runs})...]")
                    await asyncio.sleep(pause_seconds)

                session_id = f"try-{biz_idx}-r{rating}-run{run_idx}"
                run_429_counter[0] = 0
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
                completed_runs += 1
                latencies.append(elapsed_s)
                run_429 = run_429_counter[0]
                total_429 += run_429

                reviews = dbg["reviews"]
                prev_reviews = reviews
                rejected_any = dbg.get("rejected_variant_count", 0) > 0
                fb_used = dbg.get("fallback_used_count", 0)
                total_slots += len(reviews)
                total_fallback_slots += fb_used

                for entry in dbg.get("attempt_reject_reasons", []):
                    m = re.search(r"\[(.*)\]", entry)
                    items = m.group(1).split(",") if m else [entry]
                    for item in items:
                        tok = item.strip()
                        if not tok:
                            continue
                        reason_key = tok.split(":", 1)[1] if tok.startswith("slot") and ":" in tok else tok
                        reject_counter[reason_key] += 1

                print(
                    f"\n[{biz['category'].upper()}] {biz['business_name']} | "
                    f"Rating={rating}/5 | Run={run_idx}/{runs_per_rating} | "
                    f"Latency={elapsed_s * 1000:.0f}ms ({elapsed_s:.2f}s) | 429s={run_429}"
                )
                print(
                    f"  Attempts={dbg.get('attempts_used')} | "
                    f"ValidatorRejected={rejected_any} (count={dbg.get('rejected_variant_count', 0)}) | "
                    f"FallbackUsed={fb_used}"
                )
                if dbg.get("attempt_reject_reasons"):
                    print(f"  AttemptRejectReasons={'; '.join(dbg['attempt_reject_reasons'])}")

                for slot_idx, rev in enumerate(reviews):
                    words = len(rev.split())
                    word_counts.append(words)
                    lines = len([ln for ln in rev.splitlines() if ln.strip()]) or 1
                    lang_info, hi_count, _ = _detect_slot_language(rev, slot_idx, scrub_patterns)
                    is_ai = rev in dbg.get("ai_generated_reviews", [])
                    src = "AI" if is_ai else "FALLBACK"
                    label = f"{biz['category']}/r{rating}/run{run_idx}/slot{slot_idx + 1}[{src}]"
                    if slot_idx != 1 and hi_count > 0:
                        english_with_hindi.append(f"{label} (hi_tokens={hi_count})")
                    if slot_idx == 1 and hi_count < 3:
                        hinglish_not_hinglish.append(f"{label} (hi_tokens={hi_count})")
                    if groq_service._has_invented_time_day_or_event(rev, allowed_blob):
                        invented_hits.append(f"{label}:time_day_event")
                    if "?" in rev:
                        questions_found.append(label)
                    if groq_service._has_reader_address(rev, scrub_patterns):
                        reader_address_found.append(label)
                    if groq_service._BROCHURE_TONE_RE.search(rev):
                        brochure_found.append(label)
                    if groq_service._find_invented_specific_hits(
                        [rev],
                        effective_category=biz["category"],
                        place_word=biz["category"],
                        is_nonfood_cat=biz["business_type"] != "food",
                        business_name=biz["business_name"],
                        category_label=biz["category"],
                        selected_items=biz["selected_items"],
                    ):
                        invented_hits.append(f"{label}:specifics")
                    opener3 = " ".join(re.findall(r"[a-z']+", rev.lower())[:3])
                    if opener3:
                        opening_map.setdefault(opener3, set()).add(biz["category"])
                        opening_labels.setdefault(opener3, []).append(label)
                    print(f"  Slot {slot_idx + 1} [{src}] ({words} words, {lines} lines, {lang_info}):")
                    print(f"    {rev}")

                if stopped_due_to_429[0]:
                    print(f"\n[STOPPED] Reached {max_consecutive_429} consecutive Groq 429 rate-limit errors.")
                    break

    print("\n" + "=" * 80)
    print("SUMMARY")
    avg_lat = (sum(latencies) / len(latencies)) if latencies else 0.0
    fb_rate = (total_fallback_slots / total_slots * 100.0) if total_slots else 0.0
    outside_wc = [w for w in word_counts if w < 25 or w > 35]
    repeated_cross_biz = {
        k: opening_labels[k] for k, cats in opening_map.items() if len(cats) > 1
    }
    print(f"  Runs completed:          {completed_runs}/{total_runs} (stopped_early_429={stopped_due_to_429[0]})")
    print(f"  Avg latency:             {avg_lat:.2f}s (per run: {', '.join(f'{x:.2f}s' for x in latencies)})")
    print(f"  Total Groq 429 count:    {total_429}")
    print(f"  Fallback rate:           {total_fallback_slots}/{total_slots} ({fb_rate:.1f}%)")
    print(f"  Reject reasons by count: {dict(reject_counter)}")
    print(f"  Word counts (all):       {word_counts} (outside 25-35: {len(outside_wc)} -> {outside_wc})")
    print(f"  English slots w/ Hindi:  {english_with_hindi}")
    print(f"  Hinglish <3 hi tokens:   {hinglish_not_hinglish}")
    print(f"  Invented specifics hits: {invented_hits}")
    print(f"  Questions ('?') found:   {questions_found}")
    print(f"  Reader address found:    {reader_address_found}")
    print(f"  Brochure tone found:     {brochure_found}")
    print(f"  Repeated 3w across biz:  {repeated_cross_biz}")


if __name__ == "__main__":
    asyncio.run(main())
