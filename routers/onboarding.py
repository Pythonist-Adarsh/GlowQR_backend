from fastapi import APIRouter, Depends, HTTPException, status, Form, File, UploadFile
from sqlalchemy.orm import Session
from database import get_db
from dependencies import get_current_user
import models, schemas
import re
import secrets
import json
from datetime import datetime, timezone
from urllib.parse import urlparse, parse_qsl, urlencode, urlunparse
from services.storage_service import upload_logo_to_cloudinary
from services.groq_service import extract_menu_from_image
from services.email_service import send_qr_is_live
from services.maps_lookup import lookup_business_from_maps
from services import places_service
from typing import Optional
import os

router = APIRouter(prefix="/api/onboarding", tags=["Onboarding"])

@router.get("/status")
def get_status(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    business = db.query(models.Business).filter(models.Business.owner_id == current_user.id).first()
    if not business:
        return {"is_onboarded": False, "current_step": 0, "business": None}
    
    plan = "basic"
    subscription = db.query(models.Subscription).filter(
        models.Subscription.user_id == current_user.id,
        models.Subscription.status == 'active'
    ).first()
    
    if subscription:
        from services.subscription_service import ensure_utc
        plan = subscription.plan.lower() if subscription.plan else "basic"
        period_end = ensure_utc(subscription.current_period_end)
        if period_end and period_end < datetime.now(timezone.utc):
            plan = "expired"

    return {
        "is_onboarded": business.is_onboarded,
        "current_step": business.onboarding_step,
        "business": {
            **{c.name: getattr(business, c.name) for c in business.__table__.columns},
            "plan": plan,
            "menu_items": [{"name": i.name} for i in business.menu_items] if hasattr(business, 'menu_items') else []
        }
    }

@router.post("/step/1")
def step_1(data: schemas.OnboardingStep1, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    business = db.query(models.Business).filter(models.Business.owner_id == current_user.id).first()
    
    if not business:
        business = models.Business(owner_id=current_user.id)
        db.add(business)
        db.flush()
        
    slug = business.slug
    if not slug:
        base = re.sub(r'[^a-z0-9]+', '-', data.name.lower()).strip('-')
        slug = f"{base}-{secrets.token_hex(3)}"
        
    business.name = data.name
    business.tagline = data.tagline
    business.google_review_url = data.google_review_url
    business.place_id = data.place_id
    business.google_rating = data.google_rating
    business.review_count = data.review_count
    business.baseline_review_count = data.review_count
    business.slug = slug
    business.onboarding_step = max(business.onboarding_step, 1)
    
    if data.website:
        business.website_url = data.website
    if hasattr(data, 'instagram_url') and data.instagram_url:
        business.instagram_url = data.instagram_url

    qr_code = db.query(models.QRCode).filter(models.QRCode.business_id == business.id).first()
    if not qr_code:
        new_qr = models.QRCode(business_id=business.id, slug=slug, label='Main QR', is_active=True)
        db.add(new_qr)
        
    db.commit()
    db.refresh(business)
    return {"business": business, "qr_slug": slug}

@router.post("/step/2")
async def step_2(
    city: Optional[str] = Form(None),
    area_locality: Optional[str] = Form(None),
    address: Optional[str] = Form(None),
    phone_number: Optional[str] = Form(None),
    whatsapp_number: Optional[str] = Form(None),
    owner_email: Optional[str] = Form(None),
    opening_time: Optional[str] = Form("09:00"),
    closing_time: Optional[str] = Form("22:00"),
    days_open: Optional[str] = Form(None),
    primary_color: Optional[str] = Form(None),
    logo: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user)
):
    business = db.query(models.Business).filter(models.Business.owner_id == current_user.id).first()
    if not business:
        raise HTTPException(status_code=400, detail="Must complete step 1 first")
        
    try:
        days_open_list = json.loads(days_open) if days_open else ["Mon","Tue","Wed","Thu","Fri","Sat"]
    except:
        days_open_list = ["Mon","Tue","Wed","Thu","Fri","Sat"]
        
    business_hours_json = {
        "opening": opening_time,
        "closing": closing_time,
        "days": days_open_list
    }
    
    logo_url = business.logo_url
    if logo:
        contents = await logo.read()
        url = await upload_logo_to_cloudinary(contents, business.id)
        if url:
            logo_url = url
            
    business.city = city
    business.area_locality = area_locality
    business.address = address
    business.phone_number = phone_number
    business.whatsapp_number = whatsapp_number
    business.owner_email = owner_email or current_user.email
    business.business_hours = business_hours_json
    if primary_color:
        business.primary_color = primary_color
    business.logo_url = logo_url
    business.onboarding_step = max(business.onboarding_step, 2)
    
    db.commit()
    db.refresh(business)
    return {"business": business, "logo_url": logo_url}

@router.post("/lookup")
def lookup_place(data: schemas.OnboardingLookupRequest, current_user: models.User = Depends(get_current_user)):
    return lookup_business_from_maps(
        user_id=current_user.id,
        url=data.url,
        place_id=data.place_id,
    )

@router.post("/step/3")
def step_3(data: schemas.OnboardingStep3, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    valid_categories = ['restaurant', 'cafe', 'fastfood', 'bar', 'bakery', 'foodcourt', 'finedining', 'foodtruck', 'cloudkitchen', 'jewellery', 'tax / ca firm', 'education', 'hotel', 'spa', 'salon', 'retail', 'gym', 'medical', 'real_estate', 'doctor clinic', 'grocery/general retail', 'dental clinic', 'other']
    cat_lower = (data.category or '').lower().strip()
    if cat_lower not in valid_categories:
        raise HTTPException(status_code=422, detail="Invalid category")

    norm_btype = None
    if data.business_type is not None and data.business_type.strip():
        norm_btype = data.business_type.lower().strip()
        if norm_btype not in ("food", "service"):
            raise HTTPException(status_code=422, detail="business_type must be 'food' or 'service'")
        
    business = db.query(models.Business).filter(models.Business.owner_id == current_user.id).first()
    if not business:
        raise HTTPException(status_code=400, detail="Please complete Step 1 first")

    business.category = "other" if cat_lower == "other" else data.category
    if data.category_label is not None and data.category_label.strip():
        business.category_label = data.category_label.strip()
    else:
        business.category_label = None
    business.business_type = norm_btype
    business.price_range = data.price_range
    business.cuisine_speciality = data.cuisine_speciality
    business.dietary_options = data.dietary_options
    business.onboarding_step = max(business.onboarding_step, 3)
    db.commit()
    db.refresh(business)
    return {"business": business}

@router.post("/step/4")
def step_4(data: schemas.OnboardingStep4, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    business = db.query(models.Business).filter(models.Business.owner_id == current_user.id).first()
    if not business:
        raise HTTPException(status_code=400, detail="Please complete Step 1 first")
    business.signature_dish = data.signature_dish
    business.highlighted_dishes = data.highlighted_dishes
    business.excluded_dishes = data.excluded_dishes
    
    if data.menu_categories is not None:
        business.menu_data = data.menu_categories
        
        # Sync menu items table
        db.query(models.MenuItem).filter(models.MenuItem.business_id == business.id).delete()
        
        idx = 0
        for category in data.menu_categories:
            items = category.get('items', [])
            for item in items:
                new_item = models.MenuItem(
                    business_id=business.id,
                    name=item.get('name'),
                    is_active=True,
                    sort_order=idx
                )
                db.add(new_item)
                idx += 1
                
    business.onboarding_step = max(business.onboarding_step, 4)
    db.commit()
    db.refresh(business)
    return {"business": business, "menu_items_count": db.query(models.MenuItem).filter(models.MenuItem.business_id == business.id).count()}

@router.post("/step/5")
async def step_5(
    theme: Optional[str] = Form(None),
    primary_color: Optional[str] = Form(None),
    welcome_msg: Optional[str] = Form(None),
    variants: Optional[str] = Form(None),
    language: Optional[str] = Form("English"),
    nfc_card_id: Optional[str] = Form(None),
    logo: Optional[UploadFile] = File(None),
    db: Session = Depends(get_db),
    current_user: models.User = Depends(get_current_user)
):
    if current_user.plan == 'expired':
        raise HTTPException(status_code=403, detail={"error": "plan_expired", "upgrade_url": "/upgrade"})
        
    business = db.query(models.Business).filter(models.Business.owner_id == current_user.id).first()
    if not business:
        raise HTTPException(status_code=400, detail="Please complete Step 1 first")

    if nfc_card_id is not None:
        clean_nfc = nfc_card_id.strip()
        if not clean_nfc:
            business.nfc_card_id = None
        else:
            if len(clean_nfc) > 50 or not re.match(r"^[A-Za-z0-9_-]+$", clean_nfc):
                raise HTTPException(
                    status_code=422,
                    detail="NFC card ID must be 50 characters or fewer using only letters, numbers, hyphens, or underscores.",
                )
            business.nfc_card_id = clean_nfc
    
    animation_style = 'glow_float'
    if current_user.plan == 'basic':
        animation_style = 'glow_float'
    else:
        if theme == 'classic': 
            animation_style = 'particle_burst'
        else:
            animation_style = 'minimal_fade'
        
    ai_variant_count = 3
    if variants:
        try:
            ai_variant_count = min(int(variants.split()[0]), 3)
        except:
            pass
    ai_variant_count = min(max(ai_variant_count, 1), 3)
        
    db_language = language.lower()
    if db_language not in ["english", "hindi", "hinglish"]:
        db_language = "english"
        
    logo_url = business.logo_url
    if logo:
        contents = await logo.read()
        url = await upload_logo_to_cloudinary(contents, business.id)
        if url:
            logo_url = url
            
    business.animation_style = animation_style
    business.primary_color = primary_color or business.primary_color
    business.welcome_message = welcome_msg
    business.ai_variant_count = ai_variant_count
    business.review_language = db_language
    business.logo_url = logo_url
    business.onboarding_step = max(business.onboarding_step, 5)
    
    db.commit()
    db.refresh(business)
    return {
        "business": business,
        "logo_url": logo_url,
        "animation_style": animation_style,
        "ai_variant_count": ai_variant_count
    }

@router.post("/complete")
async def complete_onboarding(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    business = db.query(models.Business).filter(models.Business.owner_id == current_user.id).first()
    
    required = {
        "name": business.name,
        "google_review_url": business.google_review_url,
        "owner_email": business.owner_email
    }
    missing = [k for k,v in required.items() if not v]
    if missing:
        raise HTTPException(status_code=400, detail={"error": "missing_required_fields", "fields": missing, "message": "Please complete steps 1 and 2 first"})
        
    if (
        business.place_id
        and str(business.place_id).strip()
        and not (business.baseline_review_count or 0)
        and not (business.google_rating or 0)
    ):
        try:
            details = places_service.fetch_place_details(
                str(business.place_id).strip(),
                fields=["id", "rating", "userRatingCount"],
            )
            if isinstance(details, dict):
                if details.get("rating") is not None:
                    business.google_rating = float(details["rating"])
                if details.get("userRatingCount") is not None:
                    count_val = int(details["userRatingCount"])
                    business.review_count = count_val
                    business.baseline_review_count = count_val
        except Exception as e:
            print(f"Place baseline lookup skipped on complete: {e}")

    business.is_onboarded = True
    business.onboarding_step = 6

    # Trial abuse & duplicate WhatsApp checks (applied ONLY on onboarding complete)
    def _norm_url(raw_url: Optional[str]) -> str:
        val = (raw_url or "").strip().lower()
        if not val or val == "#":
            return ""
        parsed = urlparse(val)
        tracking_keys = {"utm_source", "utm_medium", "utm_campaign", "utm_term", "utm_content", "fbclid", "gclid", "si", "ref", "mc_cid", "mc_eid"}
        kept_qs = [(k, v) for k, v in parse_qsl(parsed.query, keep_blank_values=True) if k.lower() not in tracking_keys]
        clean_path = parsed.path.rstrip("/")
        return urlunparse((parsed.scheme, parsed.netloc, clean_path, parsed.params, urlencode(kept_qs), ""))

    def _norm_pid(pid: Optional[str]) -> str:
        return (pid or "").strip().lower()

    def _norm_wa(raw: Optional[str]) -> str:
        cleaned = re.sub(r"[\s\-()]+", "", (raw or "").strip())
        if cleaned.startswith("+91"):
            cleaned = cleaned[3:]
        elif cleaned.startswith("91") and len(cleaned) == 12:
            cleaned = cleaned[2:]
        if cleaned.startswith("0") and len(cleaned) == 11:
            cleaned = cleaned[1:]
        return re.sub(r"\D+", "", cleaned)

    def _has_verified_payment(uid: int) -> bool:
        has_ur = db.query(models.UpgradeRequest.id).filter(
            models.UpgradeRequest.user_id == uid,
            models.UpgradeRequest.status == "verified",
            models.UpgradeRequest.is_test == False,
        ).first() is not None
        if has_ur:
            return True
        has_po = (
            db.query(models.PaymentOrder.id)
            .join(models.Business, models.Business.id == models.PaymentOrder.business_id)
            .filter(
                models.Business.owner_id == uid,
                models.PaymentOrder.status == "verified",
                models.PaymentOrder.is_test == False,
            )
            .first()
            is not None
        )
        return has_po

    my_wa = _norm_wa(business.whatsapp_number)
    my_url = _norm_url(business.google_review_url)
    my_pid = _norm_pid(business.place_id)

    other_rows = (
        db.query(models.Business, models.User)
        .join(models.User, models.User.id == models.Business.owner_id)
        .filter(
            models.Business.owner_id != current_user.id,
            models.User.account_status != "trashed",
            models.User.deleted_at.is_(None),
        )
        .all()
    )

    if my_wa:
        for ob, _ in other_rows:
            if _norm_wa(ob.whatsapp_number) == my_wa:
                current_user.duplicate_whatsapp_flag = True
                break

    trial_blocked = False
    is_paying = (current_user.plan or "").lower() in ("basic", "premium") or _has_verified_payment(current_user.id)
    granted_by_admin = db.query(models.AdminAuditLog.id).filter(
        models.AdminAuditLog.target_user_id == current_user.id,
        models.AdminAuditLog.action == "grant_trial",
    ).first() is not None

    if not is_paying and not granted_by_admin and (my_url or my_pid):
        for ob, ou in other_rows:
            other_paid = _has_verified_payment(ou.id) or (ou.plan or "").lower() in ("basic", "premium")
            # Exclude unpaid admin-created demo businesses
            if getattr(ob, "created_by_admin", False) and not other_paid:
                continue
            # Other owner must have had a verified payment or started a trial
            if not (other_paid or ou.trial_ends_at is not None):
                continue
            url_match = bool(my_url and _norm_url(ob.google_review_url) == my_url)
            pid_match = bool(my_pid and _norm_pid(ob.place_id) == my_pid)
            if url_match or pid_match:
                current_user.trial_blocked = True
                current_user.trial_ends_at = datetime.now(timezone.utc)
                trial_blocked = True
                break

    db.commit()
    
    qr_code = db.query(models.QRCode).filter(models.QRCode.business_id == business.id, models.QRCode.is_active == True).first()
    app_url = os.environ.get('FRONTEND_URL', 'https://glowqr.com').rstrip('/')
    scan_url = f"{app_url}/r/{qr_code.slug}" if qr_code else ""
    
    if qr_code and not qr_code.qr_image_url:
        import qrcode
        import io
        qr_img = qrcode.make(scan_url)
        img_byte_arr = io.BytesIO()
        qr_img.save(img_byte_arr, format='PNG')
        img_bytes = img_byte_arr.getvalue()
        url = await upload_logo_to_cloudinary(img_bytes, f"qr_{business.id}_{qr_code.id}")
        if url:
            qr_code.qr_image_url = url
            db.commit()
    
    try:
        send_qr_is_live(business.name, business.owner_email, scan_url)
    except Exception as e:
        print(f"Error sending email: {e}")
        
    return {
        "success": True,
        "trial_blocked": bool(getattr(current_user, "trial_blocked", False)),
        "trial_message": "A trial was already used for this business. Choose a plan to continue." if getattr(current_user, "trial_blocked", False) else None,
        "pricing_url": "/pricing",
        "business": business,
        "qr_code": {
            "id": qr_code.id,
            "slug": qr_code.slug,
            "label": qr_code.label,
            "scan_url": scan_url,
            "is_active": qr_code.is_active,
            "qr_image_url": qr_code.qr_image_url if qr_code else None
        } if qr_code else None
    }

@router.post("/extract-menu")
async def extract_menu(file: UploadFile = File(...)):
    file_bytes = await file.read()
    menu_data = await extract_menu_from_image(file_bytes, file.content_type)
    return menu_data
