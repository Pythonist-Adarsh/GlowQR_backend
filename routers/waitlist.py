from datetime import datetime, timezone
from fastapi import APIRouter, Depends, Request
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session
from database import get_db
from middleware.rate_limit import limiter
import models, schemas

router = APIRouter(prefix="/api/waitlist", tags=["Waitlist"])

SUCCESS_MESSAGE = "You're in! We'll message you on WhatsApp soon."


@router.post("")
@limiter.limit("5/minute")
def join_early_access(
    request: Request,
    data: schemas.WaitlistLeadCreate,
    db: Session = Depends(get_db),
):
    # Bot trap: if honeypot field is filled, pretend success without saving
    if (data.website or "").strip():
        return {"status": "ok", "message": SUCCESS_MESSAGE}

    existing = (
        db.query(models.WaitlistLead)
        .filter(models.WaitlistLead.whatsapp == data.whatsapp)
        .first()
    )
    if existing:
        # Duplicate WhatsApp updates nothing and still returns success
        return {"status": "ok", "message": SUCCESS_MESSAGE}

    lead = models.WaitlistLead(
        name=data.name,
        business_name=data.business_name,
        whatsapp=data.whatsapp,
        email=str(data.email).strip().lower(),
        consent=True,
        consent_text=(data.consent_text or schemas.DEFAULT_EARLY_ACCESS_CONSENT_TEXT).strip(),
        consent_at=datetime.now(timezone.utc),
        source=(data.source or "early-access").strip()[:100],
        utm_source=(data.utm_source or "").strip()[:100] or None,
        utm_medium=(data.utm_medium or "").strip()[:100] or None,
        utm_campaign=(data.utm_campaign or "").strip()[:100] or None,
        utm_term=(data.utm_term or "").strip()[:100] or None,
        utm_content=(data.utm_content or "").strip()[:100] or None,
        status="New",
    )
    try:
        db.add(lead)
        db.commit()
    except IntegrityError:
        db.rollback()
        # Concurrent duplicate insert for same normalised whatsapp
        return {"status": "ok", "message": SUCCESS_MESSAGE}

    return {"status": "ok", "message": SUCCESS_MESSAGE}
