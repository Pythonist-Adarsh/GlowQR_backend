from fastapi import APIRouter, Depends, HTTPException, Request, BackgroundTasks
from sqlalchemy.orm import Session
from database import get_db
import models, schemas
import os
import random
import secrets
import hashlib
from datetime import datetime, timezone, timedelta
from services.groq_service import generate_reviews, normalize_review_text, hash_review_text
from services.email_service import send_negative_feedback_alert, send_low_rating_alert_email
from services.review_bomb_detector import ReviewBombDetector
from sqlalchemy import func

router = APIRouter(tags=["Scan"])

@router.get("/api/qr/{slug}")
def get_qr_page_data(slug: str, db: Session = Depends(get_db)):
    qr_code = db.query(models.QRCode).filter(models.QRCode.slug == slug).first()
    if not qr_code:
        raise HTTPException(status_code=404, detail="QR Code not found")
        
    if not qr_code.is_active:
        return {"status": "paused", "message": "Service temporarily paused"}
        
    business = db.query(models.Business).filter(models.Business.id == qr_code.business_id).first()
    if not business:
        raise HTTPException(status_code=404, detail="Business not found")
        
    owner = db.query(models.User).filter(models.User.id == business.owner_id).first()
    plan = owner.plan if owner else "trial"
    from services.subscription_service import ensure_utc
    trial_ends_at = ensure_utc(owner.trial_ends_at) if owner else None
    if plan == "trial" and (
        getattr(owner, "trial_blocked", False)
        or (trial_ends_at and datetime.now(timezone.utc) > trial_ends_at)
    ):
        plan = "expired"
        
    if plan == "expired":
        return {
            "plan": "expired",
            "business_name": business.name,
            "logo_url": business.logo_url
        }
        
    menu_items = [item.name for item in business.menu_items if item.is_active]
        
    return {
        "business_name": business.name,
        "tagline": business.tagline or "",
        "brand_color": business.primary_color,
        "logo_url": business.logo_url,
        "address": getattr(business, "address", None) or "",
        "city": getattr(business, "city", None) or "",
        "area_locality": getattr(business, "area_locality", None) or "",
        "plan": plan,
        "website": getattr(business, 'website_url', getattr(business, 'website', '')),
        "instagram_url": getattr(business, 'instagram_url', ''),
        "google_review_url": business.google_review_url or "",
        "menu_items": menu_items,
        "highlighted_dishes": business.highlighted_dishes or "",
        "business_category": business.category or "",
        "category_label": getattr(business, "category_label", None),
        "business_type": getattr(business, "business_type", None),
        "negative_filter_enabled": business.negative_filter_enabled,
        "review_language": business.review_language,
        "ai_variant_count": min(business.ai_variant_count or 3, 3),
        "welcome_message": business.welcome_message or "",
        "animation_style": business.animation_style,
        "seasonal_theme": business.seasonal_theme,
        "particle_intensity": business.particle_intensity,
        "menu_data": business.menu_data,
        "qr_slug": slug
    }

@router.post("/api/scan/record")
def record_scan(record: schemas.ScanRecordCreate, request: Request, db: Session = Depends(get_db)):
    qr_code = db.query(models.QRCode).filter(models.QRCode.slug == record.qr_slug).first()
    if not qr_code:
        raise HTTPException(status_code=404, detail="QR Code not found")
        
    if record.stage == 'scanned' and not record.session_id:
        session_id = secrets.token_hex(5)
        ip_hash = hashlib.sha256(request.client.host.encode()).hexdigest() if request.client else None
        user_agent = request.headers.get('user-agent')
        
        new_scan = models.ScanEvent(
            qr_code_id=qr_code.id,
            business_id=qr_code.business_id,
            session_id=session_id,
            stage=record.stage,
            ip_hash=ip_hash,
            user_agent=user_agent,
            device_type=record.device_type
        )
        db.add(new_scan)
        db.commit()
        return {"session_id": session_id, "recorded": True}
    else:
        scan = None
        if record.session_id:
            scan = db.query(models.ScanEvent).filter(models.ScanEvent.session_id == record.session_id).first()
            
        if not scan:
            # Session not found or not provided, create a new record to avoid losing data
            session_id = record.session_id or secrets.token_hex(5)
            ip_hash = hashlib.sha256(request.client.host.encode()).hexdigest() if request.client else None
            user_agent = request.headers.get('user-agent')
            scan = models.ScanEvent(
                qr_code_id=qr_code.id,
                business_id=qr_code.business_id,
                session_id=session_id,
                stage=record.stage,
                ip_hash=ip_hash,
                user_agent=user_agent,
                device_type=record.device_type
            )
            db.add(scan)
            
        scan.stage = record.stage
        if record.overall_rating is not None: scan.overall_rating = record.overall_rating
        if record.food_rating is not None: scan.food_rating = record.food_rating
        if record.service_rating is not None: scan.service_rating = record.service_rating
        if record.atmosphere_rating is not None: scan.atmosphere_rating = record.atmosphere_rating
        if record.selected_items is not None: scan.selected_items = record.selected_items
        if record.meal_type is not None: scan.meal_type = record.meal_type
        if record.price_range is not None: scan.price_range = record.price_range
        if record.seating_type is not None: scan.seating_type = record.seating_type
        if record.wait_time is not None: scan.wait_time = record.wait_time
        if record.review_variant is not None: scan.review_variant = record.review_variant
        if record.review_text is not None: scan.review_text = record.review_text
        if record.was_negative is not None: scan.was_negative = record.was_negative
        if record.language is not None: scan.language = record.language
        if record.redirected_to_google is not None: scan.redirected_to_google = record.redirected_to_google
        
        db.commit()
        return {"session_id": scan.session_id, "recorded": True}

MAX_REFRESHES_PER_SESSION = 3
MAX_BUSINESS_REVIEW_HISTORY = 60
IST_TZ = timezone(timedelta(hours=5, minutes=30))
DEFAULT_LOCATION_MENTIONS_PER_DAY = 2
DEFAULT_LOCATION_MENTION_PROBABILITY = 0.3


def _get_location_mentions_per_day() -> int:
    raw = (os.getenv("LOCATION_MENTIONS_PER_DAY") or "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            pass
    return DEFAULT_LOCATION_MENTIONS_PER_DAY


def _get_location_mention_probability() -> float:
    raw = (os.getenv("LOCATION_MENTION_PROBABILITY") or "").strip()
    if raw:
        try:
            return min(1.0, max(0.0, float(raw)))
        except ValueError:
            pass
    return DEFAULT_LOCATION_MENTION_PROBABILITY


def _now_ist() -> datetime:
    return datetime.now(IST_TZ)


def _scan_is_on_ist_date(scanned_at, target_ist_date) -> bool:
    if not isinstance(scanned_at, datetime):
        return False
    dt = scanned_at if scanned_at.tzinfo is not None else scanned_at.replace(tzinfo=timezone.utc)
    return dt.astimezone(IST_TZ).date() == target_ist_date


def _decide_location_mention_for_session(db: Session, scan, business_id) -> bool:
    """Decide once per scan session whether location mention is allowed under today's IST budget."""
    if scan is not None:
        logs = dict(getattr(scan, "step_logs", None) or {})
        existing = logs.get("location_mention")
        if isinstance(existing, bool):
            return existing

    mentions_per_day = _get_location_mentions_per_day()
    probability = _get_location_mention_probability()

    used_today = 0
    if business_id is not None and mentions_per_day > 0:
        now_ist = _now_ist()
        today_ist_date = now_ist.date()
        ist_day_start_utc = now_ist.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
        # Prefilter with a 12h buffer in SQL, then match exact IST calendar day & JSON flag in Python.
        query_cutoff = ist_day_start_utc - timedelta(hours=12)
        recent_scans = (
            db.query(models.ScanEvent)
            .filter(
                models.ScanEvent.business_id == business_id,
                models.ScanEvent.scanned_at >= query_cutoff,
            )
            .all()
        )
        for row in recent_scans:
            if not _scan_is_on_ist_date(getattr(row, "scanned_at", None), today_ist_date):
                continue
            row_logs = getattr(row, "step_logs", None)
            if isinstance(row_logs, dict) and row_logs.get("location_mention") is True:
                used_today += 1

    allowed = (random.random() < probability) if used_today < mentions_per_day else False

    if scan is not None:
        updated_logs = dict(getattr(scan, "step_logs", None) or {})
        updated_logs["location_mention"] = allowed
        scan.step_logs = updated_logs
        db.commit()

    return allowed


@router.post("/api/scan/generate-review")
async def generate_review_endpoint(req: schemas.ReviewGenerationRequest, db: Session = Depends(get_db)):
    refresh_count = 0
    scan = None
    used_aspects: list[str] = []
    used_friction_themes: list[str] = []
    last_friction_slot = None
    if req.session_id:
        query = db.query(models.ScanEvent).filter(models.ScanEvent.session_id == req.session_id)
        if req.is_refresh:
            query = query.with_for_update()
        scan = query.first()
        if scan:
            logs = dict(getattr(scan, "step_logs", None) or {})
            refresh_count = int(logs.get("refresh_count", 0) or 0)
            used_aspects = [str(a) for a in (logs.get("used_aspects") or []) if str(a).strip()]
            used_friction_themes = [str(t) for t in (logs.get("used_friction_themes") or []) if str(t).strip()]
            if isinstance(logs.get("last_friction_slot"), int):
                last_friction_slot = logs["last_friction_slot"]

    if req.is_refresh:
        if not req.session_id or not scan:
            raise HTTPException(
                status_code=400,
                detail="Valid scan session is required to refresh suggestions.",
            )
        if refresh_count >= MAX_REFRESHES_PER_SESSION:
            raise HTTPException(
                status_code=429,
                detail=f"Maximum {MAX_REFRESHES_PER_SESSION} refreshes reached for this session.",
            )
        refresh_count += 1
        updated_logs = dict(scan.step_logs or {})
        updated_logs["refresh_count"] = refresh_count
        scan.step_logs = updated_logs
        db.commit()

    business = None
    business_id = None
    business_recent_reviews = []
    qr_code = db.query(models.QRCode).filter(models.QRCode.slug == req.qr_slug).first()
    if qr_code and isinstance(getattr(qr_code, "business_id", None), int):
        business_id = qr_code.business_id
        business = db.query(models.Business).filter(models.Business.id == business_id).first()
        history_rows = (
            db.query(models.GeneratedReviewHistory)
            .filter(models.GeneratedReviewHistory.business_id == business_id)
            .order_by(models.GeneratedReviewHistory.created_at.desc(), models.GeneratedReviewHistory.id.desc())
            .limit(MAX_BUSINESS_REVIEW_HISTORY)
            .all()
        )
        business_recent_reviews = [
            row.normalized_text for row in history_rows if getattr(row, "normalized_text", None)
        ]

    effective_city = (getattr(business, "city", None) if business else None) or req.city
    effective_area = (getattr(business, "area_locality", None) if business else None) or req.area_locality
    effective_category = req.category or (getattr(business, "category", None) if business else "") or ""
    effective_label = req.category_label or (getattr(business, "category_label", None) if business else None)
    effective_btype = req.business_type or (getattr(business, "business_type", None) if business else None)
    budget_business_id = business_id if business_id is not None else getattr(scan, "business_id", None)
    allow_location_mention = _decide_location_mention_for_session(db, scan, budget_business_id)

    gen_result = await generate_reviews(
        business_name=req.business_name,
        category=effective_category,
        overall_rating=req.overall_rating,
        selected_items=req.selected_items,
        plan=req.plan,
        city=effective_city,
        session_id=req.session_id,
        return_debug=True,
        category_label=effective_label,
        business_type=effective_btype,
        previous_reviews=req.previous_reviews if req.is_refresh else None,
        area_locality=effective_area,
        business_recent_reviews=business_recent_reviews,
        allow_location_mention=allow_location_mention,
        excluded_aspects=used_aspects,
        excluded_friction_themes=used_friction_themes,
        last_friction_slot=last_friction_slot,
    )

    if isinstance(gen_result, dict):
        variants = gen_result.get("reviews", [])
        ai_generated = gen_result.get("ai_generated_reviews", [])
        if scan is not None:
            new_aspects = [str(a) for a in (gen_result.get("used_aspects") or []) if str(a).strip()]
            new_friction_theme = gen_result.get("friction_theme")
            new_friction_slot = gen_result.get("friction_slot")
            if new_aspects or new_friction_theme or new_friction_slot is not None:
                step_logs_next = dict(getattr(scan, "step_logs", None) or {})
                merged_aspects = [asp for asp in used_aspects if asp not in new_aspects] + new_aspects
                step_logs_next["used_aspects"] = merged_aspects
                if new_friction_theme:
                    merged_fr = list(used_friction_themes)
                    if new_friction_theme not in merged_fr:
                        merged_fr.append(new_friction_theme)
                    step_logs_next["used_friction_themes"] = merged_fr
                if isinstance(new_friction_slot, int):
                    step_logs_next["last_friction_slot"] = new_friction_slot
                scan.step_logs = step_logs_next
                db.commit()
    else:
        variants = list(gen_result or [])
        ai_generated = []

    if business_id is not None and ai_generated:
        for ai_text in ai_generated:
            norm = normalize_review_text(ai_text)
            if not norm:
                continue
            db.add(
                models.GeneratedReviewHistory(
                    business_id=business_id,
                    normalized_text=norm,
                    text_hash=hash_review_text(norm),
                )
            )
        db.commit()

        keep_ids = [
            row_id
            for (row_id,) in (
                db.query(models.GeneratedReviewHistory.id)
                .filter(models.GeneratedReviewHistory.business_id == business_id)
                .order_by(models.GeneratedReviewHistory.created_at.desc(), models.GeneratedReviewHistory.id.desc())
                .limit(MAX_BUSINESS_REVIEW_HISTORY)
                .all()
            )
        ]
        if len(keep_ids) >= MAX_BUSINESS_REVIEW_HISTORY:
            (
                db.query(models.GeneratedReviewHistory)
                .filter(
                    models.GeneratedReviewHistory.business_id == business_id,
                    ~models.GeneratedReviewHistory.id.in_(keep_ids),
                )
                .delete(synchronize_session=False)
            )
            db.commit()

    return {
        "variants": variants,
        "language": req.language,
        "refreshes_used": refresh_count,
        "refreshes_remaining": max(0, MAX_REFRESHES_PER_SESSION - refresh_count),
    }

@router.post("/api/scan/feedback")
def submit_feedback(feedback: schemas.FeedbackSubmitCreate, db: Session = Depends(get_db)):
    qr_code = db.query(models.QRCode).filter(models.QRCode.slug == feedback.qr_slug).first()
    if not qr_code:
        raise HTTPException(status_code=404, detail="QR not found")
        
    business = db.query(models.Business).filter(models.Business.id == qr_code.business_id).first()
    
    scan_id = None
    if feedback.session_id:
        scan = db.query(models.ScanEvent).filter(models.ScanEvent.session_id == feedback.session_id).first()
        if scan:
            scan.was_negative = True
            scan_id = scan.id
            
    new_feedback = models.NegativeFeedback(
        business_id=business.id,
        scan_event_id=scan_id,
        rating=feedback.rating,
        feedback_text=feedback.feedback
    )
    db.add(new_feedback)
    db.commit()
    
    owner = db.query(models.User).filter(models.User.id == business.owner_id).first()
    plan = owner.plan if owner else "trial"

    alert_email = "professional.adarsh.00@gmail.com" # Force for testing Resend Free Tier
    if alert_email and plan == "premium":
        try:
            send_negative_feedback_alert(business.name, alert_email, feedback.rating, feedback.feedback)
            new_feedback.email_sent = True
        except Exception as e:
            print(f"Failed to send alert email: {e}")
            
    db.commit()
    return {"message": "Thank you for your feedback"}

@router.post("/api/scan/alert-owner")
def alert_owner_endpoint(req: schemas.AlertOwnerRequest, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    qr_code = db.query(models.QRCode).filter(models.QRCode.slug == req.qr_slug).first()
    if not qr_code:
        return {"status": "ignored"}
    business = db.query(models.Business).filter(models.Business.id == qr_code.business_id).first()
    if not business:
        return {"status": "ignored"}
    
    scan_id = None
    scan = db.query(models.ScanEvent).filter(models.ScanEvent.session_id == req.session_id).first()
    if scan:
        scan_id = scan.id
        scan.was_negative = True

    new_feedback = models.NegativeFeedback(
        business_id=business.id,
        scan_event_id=scan_id,
        rating=req.overall_rating,
        feedback_text=req.review_text
    )
    db.add(new_feedback)
    
    owner = db.query(models.User).filter(models.User.id == business.owner_id).first()
    plan = owner.plan if owner else "trial"

    alert_email = "professional.adarsh.00@gmail.com" # Force for testing Resend Free Tier
    if alert_email and plan == "premium":
        from services.email_service import send_low_rating_alert_email
        pattern_dict = {"total_count": 1, "last_seen": None}
        background_tasks.add_task(
            send_low_rating_alert_email,
            alert_email,
            business.name,
            business.google_review_url or "",
            req.overall_rating,
            req.selected_items or [],
            req.meal_type or "",
            req.price_range or "",
            req.wait_time or "",
            req.review_text,
            [(req.weak_category, 1)] if req.weak_category else [],
            pattern_dict,
            req.action_tip,
            datetime.now(timezone.utc)
        )
        new_feedback.email_sent = True
        
    db.commit()
    return {"status": "alert_queued"}

@router.post("/api/scan/session")
def record_scan_session(req: schemas.ScanSessionCreate, request: Request, background_tasks: BackgroundTasks, db: Session = Depends(get_db)):
    qr_code = db.query(models.QRCode).filter(models.QRCode.slug == req.qr_slug).first()
    if not qr_code:
        raise HTTPException(status_code=404, detail="QR Code not found")
        
    business = db.query(models.Business).filter(models.Business.id == qr_code.business_id).first()
    if not business:
        raise HTTPException(status_code=404, detail="Business not found")
        
    owner = db.query(models.User).filter(models.User.id == business.owner_id).first()
    plan = owner.plan if owner else "trial"
    
    ip_hash = hashlib.sha256(request.client.host.encode()).hexdigest() if request.client else None
    
    new_session = models.ScanSession(
        business_id=business.id,
        session_token=req.session_token,
        ip_address=ip_hash,
        device_fingerprint=req.device_fingerprint,
        geo_block=req.geo_block,
        overall_rating=req.overall_rating,
        time_to_rate_seconds=req.time_to_rate_seconds,
        redirected_to_google=req.redirected_to_google
    )
    db.add(new_session)
    db.commit()
    
    if req.overall_rating <= 2 and plan == "premium":
        background_tasks.add_task(ReviewBombDetector.run_detection, business.id)
        
    return {"status": "saved"}
