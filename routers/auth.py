from fastapi import APIRouter, Depends, HTTPException, status, Body
from sqlalchemy.orm import Session
from datetime import datetime, timedelta, timezone
import models, schemas, security as security_auth
from database import get_db
from dependencies import get_current_user
import hashlib
import secrets
import os
from jose import jwt, JWTError, ExpiredSignatureError
from services.email_service import send_password_reset_email

router = APIRouter(prefix="/api/auth", tags=["Auth"])

def normalize_email_for_dedup(email: str) -> str:
    """Normalise Gmail (+tag & dots) for duplicate registration checks only."""
    cleaned = (email or "").strip().lower()
    if "@" not in cleaned:
        return cleaned
    local, domain = cleaned.split("@", 1)
    if domain in ("gmail.com", "googlemail.com"):
        local = local.split("+", 1)[0].replace(".", "")
        domain = "gmail.com"
    return f"{local}@{domain}"


@router.post("/register", response_model=schemas.UserResponse)
def register_user(user: schemas.UserCreate, db: Session = Depends(get_db)):
    email_lower = user.email.strip().lower()
    norm_email = normalize_email_for_dedup(email_lower)
    if norm_email.endswith("@gmail.com"):
        candidates = db.query(models.User).filter(
            models.User.email.ilike("%@gmail.com") | models.User.email.ilike("%@googlemail.com")
        ).all()
        db_user = next((u for u in candidates if normalize_email_for_dedup(u.email) == norm_email), None)
    else:
        db_user = db.query(models.User).filter(models.User.email.ilike(email_lower)).first()
    if db_user:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Email already registered")
    
    hashed_password = security_auth.get_password_hash(user.password)
    
    trial_end = datetime.now(timezone.utc) + timedelta(days=3)
    new_user = models.User(
        email=email_lower, 
        hashed_password=hashed_password, 
        full_name=user.full_name,
        plan="trial",
        trial_ends_at=trial_end
    )
    db.add(new_user)
    db.commit()
    db.refresh(new_user)
    
    access_token = security_auth.create_access_token(data={"sub": new_user.email})
    refresh_token = secrets.token_hex(32)
    token_hash = hashlib.sha256(refresh_token.encode()).hexdigest()
    
    new_rt = models.RefreshToken(
        user_id=new_user.id,
        token_hash=token_hash,
        expires_at=datetime.now(timezone.utc) + timedelta(days=30)
    )
    db.add(new_rt)
    db.commit()
    
    return {
        "user": new_user,
        "access_token": access_token,
        "refresh_token": refresh_token,
        "token_type": "bearer",
        "onboarding_completed": False
    }

@router.post("/login", response_model=schemas.Token)
def login_user(user_credentials: schemas.UserLogin, db: Session = Depends(get_db)):
    email_lower = user_credentials.email.lower()
    user = db.query(models.User).filter(models.User.email.ilike(email_lower)).first()
    if not user or not security_auth.verify_password(user_credentials.password, user.hashed_password):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Incorrect email or password")
    
    business = db.query(models.Business).filter(models.Business.owner_id == user.id).first()
    has_business = business is not None and business.is_onboarded
    
    access_token = security_auth.create_access_token(data={"sub": user.email})
    refresh_token = secrets.token_hex(32)
    token_hash = hashlib.sha256(refresh_token.encode()).hexdigest()
    new_rt = models.RefreshToken(
        user_id=user.id,
        token_hash=token_hash,
        expires_at=datetime.now(timezone.utc) + timedelta(days=30)
    )
    db.add(new_rt)
    db.commit()
    
    return {
        "access_token": access_token, 
        "refresh_token": refresh_token,
        "token_type": "bearer", 
        "onboarding_completed": has_business
    }

@router.post("/refresh", response_model=schemas.RefreshTokenResponse)
def refresh_token(request: schemas.RefreshTokenRequest, db: Session = Depends(get_db)):
    token_hash = hashlib.sha256(request.refresh_token.encode()).hexdigest()
    rt_record = db.query(models.RefreshToken).filter(models.RefreshToken.token_hash == token_hash).first()
    
    from services.subscription_service import ensure_utc
    rt_expires = ensure_utc(rt_record.expires_at) if rt_record else None
    if not rt_record or (rt_expires and rt_expires < datetime.now(timezone.utc)):
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Invalid or expired refresh token")
    
    user = db.query(models.User).filter(models.User.id == rt_record.user_id).first()
    if not user or not user.is_active:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="User inactive")
        
    db.delete(rt_record)
    
    access_token = security_auth.create_access_token(data={"sub": user.email})
    new_refresh_token = secrets.token_hex(32)
    new_token_hash = hashlib.sha256(new_refresh_token.encode()).hexdigest()
    
    new_rt = models.RefreshToken(
        user_id=user.id,
        token_hash=new_token_hash,
        expires_at=datetime.now(timezone.utc) + timedelta(days=30)
    )
    db.add(new_rt)
    db.commit()
    
    return {
        "access_token": access_token,
        "refresh_token": new_refresh_token,
        "token_type": "bearer"
    }

@router.post("/logout")
def logout(request: schemas.RefreshTokenRequest, db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    token_hash = hashlib.sha256(request.refresh_token.encode()).hexdigest()
    rt_record = db.query(models.RefreshToken).filter(models.RefreshToken.token_hash == token_hash).first()
    if rt_record:
        db.delete(rt_record)
        db.commit()
    return {"message": "Logged out successfully"}

@router.get("/me", response_model=schemas.AuthMeResponse)
def get_me(db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    sub = db.query(models.Subscription).filter(
        models.Subscription.user_id == current_user.id
    ).order_by(models.Subscription.created_at.desc()).first()

    if current_user.plan in ['basic', 'premium']:
        from services.subscription_service import ensure_utc
        period_end = ensure_utc(sub.current_period_end) if sub else None
        if sub and sub.status == 'active' and period_end and period_end < datetime.now(timezone.utc):
            current_user.plan = 'expired'
            sub.status = 'completed'
            db.commit()

    business = db.query(models.Business).filter(models.Business.owner_id == current_user.id).first()
    
    return {
        "user": {
            "id": current_user.id,
            "email": current_user.email,
            "full_name": current_user.full_name,
            "plan": current_user.plan,
            "billing_cycle": current_user.billing_cycle,
            "trial_ends_at": current_user.trial_ends_at,
            "trial_blocked": bool(getattr(current_user, "trial_blocked", False)),
            "current_period_end": current_user.plan_expires_at if current_user.plan_expires_at else (sub.current_period_end if sub else None),
            "subscription_status": sub.status if sub else None,
            "avatar_url": current_user.avatar_url
        },
        "business": {
            "id": business.id,
            "name": business.name,
            "slug": business.slug,
            "is_onboarded": business.is_onboarded,
            "onboarding_step": business.onboarding_step,
            "logo_url": business.logo_url,
            "primary_color": business.primary_color
        } if business else None
    }

@router.patch("/me")
def update_me(update_data: dict = Body(...), db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    if "full_name" in update_data:
        current_user.full_name = update_data["full_name"]
    email_changed = False
    if "email" in update_data and update_data["email"] != current_user.email:
        current_user.email = update_data["email"]
        email_changed = True
    db.commit()
    
    if email_changed:
        access_token = security_auth.create_access_token(data={"sub": current_user.email})
        return {"status": "ok", "new_token": access_token}
    return {"status": "ok"}

@router.post("/update-password")
def update_password(pw_data: dict = Body(...), db: Session = Depends(get_db), current_user: models.User = Depends(get_current_user)):
    current_pw = pw_data.get("current_password")
    new_pw = pw_data.get("new_password")
    if not security_auth.verify_password(current_pw, current_user.hashed_password):
        raise HTTPException(status_code=400, detail="Incorrect current password")
    current_user.hashed_password = security_auth.get_password_hash(new_pw)
    db.commit()
    return {"status": "ok"}

RESET_TOKEN_SECRET = os.getenv("RESET_TOKEN_SECRET", os.getenv("SECRET_KEY", "supersecret"))
FRONTEND_URL = os.getenv("FRONTEND_URL", "https://glowqr.com")

@router.post("/forgot-password")
def forgot_password(req: schemas.ForgotPasswordRequest, db: Session = Depends(get_db)):
    email_lower = req.email.lower()
    user = db.query(models.User).filter(models.User.email.ilike(email_lower)).first()
    
    if user:
        now = datetime.now(timezone.utc)
        payload = {
            "sub": user.email,
            "user_id": user.id,
            "iat": now,
            "exp": now + timedelta(minutes=15)
        }
        token = jwt.encode(payload, RESET_TOKEN_SECRET, algorithm="HS256")
        reset_link = f"{FRONTEND_URL}/reset-password?token={token}"
        
        send_password_reset_email(user.email, reset_link)
        
    return {"message": "Reset link sent if account exists"}

@router.post("/reset-password")
def reset_password(req: schemas.ResetPasswordRequest, db: Session = Depends(get_db)):
    try:
        payload = jwt.decode(req.token, RESET_TOKEN_SECRET, algorithms=["HS256"])
        email = payload.get("sub")
        iat = payload.get("iat")
        if email is None or iat is None:
            raise HTTPException(status_code=400, detail="Invalid token structure")
    except ExpiredSignatureError:
        raise HTTPException(status_code=400, detail="Token has expired")
    except JWTError:
        raise HTTPException(status_code=400, detail="Invalid token")

    user = db.query(models.User).filter(models.User.email == email).first()
    if not user:
        raise HTTPException(status_code=400, detail="Invalid token")

    token_iat_dt = datetime.fromtimestamp(iat, tz=timezone.utc)
    if user.password_reset_at and user.password_reset_at > token_iat_dt:
        raise HTTPException(status_code=400, detail="Token already used")

    user.hashed_password = security_auth.get_password_hash(req.new_password)
    user.password_reset_at = datetime.now(timezone.utc)
    db.commit()

    return {"message": "Password updated successfully"}
