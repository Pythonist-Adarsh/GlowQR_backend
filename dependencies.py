from fastapi import Depends, HTTPException, Header
from jose import jwt, JWTError
from datetime import datetime, timezone
from database import get_db
from sqlalchemy.orm import Session
from models import User
import os
from dotenv import load_dotenv

load_dotenv()
JWT_SECRET = os.getenv("SECRET_KEY", "supersecretkey")

async def get_current_user(authorization: str = Header(...), db: Session = Depends(get_db)):
    if not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="Invalid token format")
    token = authorization.replace("Bearer ", "")
    try:
        payload = jwt.decode(token, JWT_SECRET, algorithms=["HS256"])
        user_email = payload.get("sub")
    except JWTError:
        raise HTTPException(status_code=401, detail="Invalid token")
    
    user = db.query(User).filter(User.email == user_email).first()
    if not user or not user.is_active:
        raise HTTPException(status_code=401, detail="User not found")
    
    from services.subscription_service import ensure_utc
    trial_ends_at = ensure_utc(user.trial_ends_at)
    if (user.plan or 'expired').lower() == 'trial' and (
        getattr(user, 'trial_blocked', False)
        or (trial_ends_at and trial_ends_at < datetime.now(timezone.utc))
    ):
        user.plan = 'expired'
        db.commit()
    
    return user

def _plan_error_detail(current_user: User, required_plan: str) -> dict:
    if getattr(current_user, 'trial_blocked', False):
        return {
            "error": "trial_blocked",
            "required_plan": required_plan,
            "message": "A trial was already used for this business. Choose a plan to continue.",
            "upgrade_url": "/pricing",
        }
    return {
        "error": "plan_required",
        "required_plan": required_plan,
        "message": "Upgrade to Premium (₹2,000/year) to access this feature",
        "upgrade_url": "/dashboard/subscription",
    }

def require_basic(current_user: User = Depends(get_current_user)):
    plan = (current_user.plan or 'expired').lower()
    if plan not in ['trial', 'basic', 'premium']:
        raise HTTPException(
            status_code=403,
            detail=_plan_error_detail(current_user, "basic"),
        )
    return current_user

def require_premium(current_user: User = Depends(get_current_user)):
    plan = (current_user.plan or 'expired').lower()
    if plan not in ['trial', 'premium']:
        raise HTTPException(
            status_code=403,
            detail=_plan_error_detail(current_user, "premium"),
        )
    return current_user
