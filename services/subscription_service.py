from datetime import datetime, timedelta, timezone
from fastapi import HTTPException
from sqlalchemy.orm import Session
import models
from services.email_service import send_renewal_confirmed_alert, send_activation_email

PLANS = {
    "1-year": {
        "plan_id": "1-year",
        "plan": "premium",
        "name": "Premium – 1 Year",
        "amount_rs": 2000,
        "amount_paise": 200000,
        "duration_days": 365,
    },
    "2-year": {
        "plan_id": "2-year",
        "plan": "premium",
        "name": "Premium – 2 Years",
        "amount_rs": 3000,
        "amount_paise": 300000,
        "duration_days": 730,
    },
}

LEGACY_BILLING_DAYS = {
    "monthly": 30,
    "quarterly": 90,
    "yearly": 365,
}


def get_plan_config(plan_id: str | None) -> dict:
    """Return server-side pricing config for a valid new plan_id, or raise 400."""
    if not plan_id or plan_id not in PLANS:
        raise HTTPException(
            status_code=400,
            detail="Pricing has been updated. Please refresh the page and try again.",
        )
    return PLANS[plan_id]


def ensure_utc(dt: datetime | None) -> datetime | None:
    """Attach UTC tzinfo if a DB datetime is offset-naive (e.g. from SQLite)."""
    if dt is not None and dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt


def calculate_new_expiry(user: models.User | None, duration_days: int, now: datetime) -> datetime:
    """Extend from current plan_expires_at on early renewal, otherwise from now."""
    base_date = now
    if user and user.plan not in ("trial", "expired", None) and user.plan_expires_at:
        current_expiry = ensure_utc(user.plan_expires_at)
        if current_expiry and current_expiry > now:
            base_date = current_expiry
    return base_date + timedelta(days=duration_days)


def activate_subscription_from_request(req: models.UpgradeRequest, db: Session):
    """
    Activates a subscription based on an UpgradeRequest.
    Sets status to verified, updates user, creates Subscription record, activates QRs, and sends emails.
    """
    if req.billing_cycle in PLANS:
        duration_days = PLANS[req.billing_cycle]["duration_days"]
    elif req.billing_cycle in LEGACY_BILLING_DAYS:
        duration_days = LEGACY_BILLING_DAYS[req.billing_cycle]
    else:
        raise HTTPException(
            status_code=400,
            detail=f"Unsupported billing_cycle '{req.billing_cycle}' on upgrade request.",
        )

    # Atomic conditional claim + activation in a single transaction; rollback on any failure so retry works.
    try:
        claimed_rows = (
            db.query(models.UpgradeRequest)
            .filter(
                models.UpgradeRequest.id == req.id,
                models.UpgradeRequest.status == 'pending',
            )
            .update({"status": 'verified'}, synchronize_session=False)
        )
        if claimed_rows == 0:
            db.refresh(req)
            return req.expires_at

        req.status = 'verified'
        now = datetime.now(timezone.utc)
        req.activated_at = now

        user = db.query(models.User).filter(models.User.id == req.user_id).first()
        req.expires_at = calculate_new_expiry(user, duration_days, now)

        if user:
            user.plan = req.plan_requested
            user.billing_cycle = req.billing_cycle
            user.plan_expires_at = req.expires_at
            user.renewal_reminder_sent = False

            # Activate QR codes
            businesses = db.query(models.Business).filter(models.Business.owner_id == user.id).all()
            for business in businesses:
                qr_codes = db.query(models.QRCode).filter(models.QRCode.business_id == business.id).all()
                for qr in qr_codes:
                    qr.is_active = True

        sub = models.Subscription(
            user_id=req.user_id,
            plan=req.plan_requested,
            status='active',
            current_period_start=now,
            current_period_end=req.expires_at,
            amount_paise=req.amount_paid,
            is_test=getattr(req, 'is_test', False)
        )
        db.add(sub)
        db.commit()
    except Exception:
        db.rollback()
        db.refresh(req)
        raise

    if user:
        if req.request_type == 'renewal':
            send_renewal_confirmed_alert(
                owner_email=user.email,
                owner_name=user.full_name or "User",
                plan=user.plan,
                new_expiry_date=req.expires_at.strftime("%B %d, %Y")
            )
        else:
            send_activation_email(user, req.business_name, req.plan_requested, req.expires_at)

    return req.expires_at
