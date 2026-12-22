import os
from datetime import datetime, timedelta, timezone
from fastapi import FastAPI, Depends, Request, HTTPException, status
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session
from sqlalchemy import text, func
from dotenv import load_dotenv
from authlib.integrations.starlette_client import OAuth
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import RedirectResponse, JSONResponse
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware
from database import engine, get_db, ensure_schema_columns
import models, security
from middleware.rate_limit import setup_rate_limiting
from apscheduler.schedulers.background import BackgroundScheduler
from jobs.daily_sync import sync_all_businesses

# Import routers
from routers.auth import router as auth_router
from routers.onboarding import router as onboarding_router
from routers.business import router as business_router
from routers.business import api_router as business_api_router
from routers.scan import router as scan_router
from routers.analytics import router as analytics_router
from routers.upgrade import router as upgrade_router
from routers.admin import router as admin_router
from routers.bomb_alerts import router as bomb_alerts_router
from routers.renewal import router as renewal_router
from routers.payment import router as payment_router
from routers.health_check import router as health_check_router
from routers.contact import router as contact_router
from routers.ai_profile import router as ai_profile_router
from routers.ai_visibility import router as ai_visibility_router
from routers.waitlist import router as waitlist_router

load_dotenv(override=True)
models.Base.metadata.create_all(bind=engine)
ensure_schema_columns(engine)

app = FastAPI(title="GlowQR API")

scheduler = BackgroundScheduler()

@app.on_event("startup")
def start_scheduler():
    scheduler.add_job(sync_all_businesses, 'cron', hour=3, minute=0, timezone='Asia/Kolkata')
    from cron import run_daily_renewal_jobs, run_weekly_ai_profile_extraction
    from jobs.ai_visibility_check import run_monthly_ai_visibility_check
    scheduler.add_job(run_daily_renewal_jobs, 'cron', hour=9, minute=0, timezone='Asia/Kolkata')
    scheduler.add_job(run_weekly_ai_profile_extraction, 'cron', day_of_week='sun', hour=4, minute=0, timezone='Asia/Kolkata')
    scheduler.add_job(run_monthly_ai_visibility_check, 'cron', day=1, hour=5, minute=0, timezone='Asia/Kolkata')
    scheduler.start()
    print("Daily sync scheduler, renewal scheduler, weekly AI extraction, and monthly visibility check started")

@app.on_event("shutdown")
def stop_scheduler():
    scheduler.shutdown()

app.add_middleware(ProxyHeadersMiddleware, trusted_hosts="*")

@app.middleware("http")
async def add_forwarded_scheme(request: Request, call_next):
    if request.headers.get("x-forwarded-proto") == "https":
        request.scope["scheme"] = "https"
    response = await call_next(request)
    return response

@app.exception_handler(Exception)
async def global_exception_handler(request: Request, exc: Exception):
    import traceback
    err_msg = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    print(err_msg)
    response = JSONResponse(status_code=500, content={"detail": str(exc), "traceback": err_msg})
    origin = request.headers.get("origin")
    if origin:
        response.headers["Access-Control-Allow-Origin"] = origin
        response.headers["Access-Control-Allow-Credentials"] = "true"
    return response

# Rate Limiting
setup_rate_limiting(app)

# CORS
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:3000",
        "http://127.0.0.1:3000",
        "http://localhost:3001",
        "http://localhost:3050",
        "https://glowqr.com",
        "https://www.glowqr.com",
        "https://glow-qr-frontend.vercel.app",
        "https://glowqr-frontend-git-main-adarshs-projects-c0267937.vercel.app"
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Session Middleware for OAuth
app.add_middleware(SessionMiddleware, secret_key=os.getenv("SECRET_KEY", "supersecret"), same_site='none', https_only=True)

# Include Routers
app.include_router(auth_router)
app.include_router(onboarding_router)
app.include_router(business_router)
app.include_router(business_api_router)
app.include_router(scan_router)
app.include_router(analytics_router)
app.include_router(upgrade_router)
app.include_router(admin_router)
app.include_router(bomb_alerts_router)
app.include_router(renewal_router)
app.include_router(payment_router)
app.include_router(health_check_router)
app.include_router(contact_router)
app.include_router(ai_profile_router)
app.include_router(ai_visibility_router)
app.include_router(waitlist_router)

# Google OAuth Setup
oauth = OAuth()
oauth.register(
    name='google',
    client_id=os.getenv("GOOGLE_CLIENT_ID"),
    client_secret=os.getenv("GOOGLE_CLIENT_SECRET"),
    server_metadata_url='https://accounts.google.com/.well-known/openid-configuration',
    client_kwargs={
        'scope': 'openid email profile'
    }
)

@app.api_route("/", methods=["GET", "HEAD"])
async def root():
    return {"message": "Welcome to GlowQR API"}

@app.head("/health")
def health_head():
    return {"status": "ok"}

@app.get("/health")
def health_check(db: Session = Depends(get_db)):
    try:
        db.execute(text("SELECT 1"))
        return {"status": "healthy", "database": "connected"}
    except Exception as e:
        print(f"Health check failed: {str(e)}")
        return {"status": "unhealthy", "database": str(e)}

@app.get("/auth/google")
async def google_login(request: Request):
    redirect_uri = "https://glowqr.onrender.com/auth/google/callback"
    return await oauth.google.authorize_redirect(request, redirect_uri)

@app.get("/auth/google/callback")
async def google_callback(request: Request, db: Session = Depends(get_db)):
    frontend_url = os.getenv("FRONTEND_URL", "https://www.glowqr.com")
    error_redirect = f"{frontend_url}/sign-in?error=oauth_failed"
    try:
        token = await oauth.google.authorize_access_token(request)
        user_info = token.get('userinfo')
        if not user_info:
            return RedirectResponse(url=error_redirect)

        raw_email = user_info.get('email')
        if not raw_email or not str(raw_email).strip() or user_info.get("email_verified") is not True:
            return RedirectResponse(url=error_redirect)

        email = str(raw_email).strip().lower()
        google_id = user_info.get('sub')
        full_name = user_info.get('name')

        lookup_filter = func.lower(models.User.email) == email
        if google_id:
            lookup_filter = lookup_filter | (models.User.google_id == google_id)
        user = db.query(models.User).filter(lookup_filter).first()

        if user and not user.is_active:
            return RedirectResponse(url=error_redirect)

        if not user:
            trial_end = datetime.now(timezone.utc) + timedelta(days=3)
            user = models.User(
                email=email,
                google_id=google_id,
                full_name=full_name,
                is_active=True,
                plan="trial",
                trial_ends_at=trial_end
            )
            db.add(user)
            db.commit()
            db.refresh(user)
        elif not user.google_id and google_id:
            user.google_id = google_id
            db.commit()
            db.refresh(user)

        business = db.query(models.Business).filter(models.Business.owner_id == user.id).first()
        has_business = business is not None and business.is_onboarded

        access_token = security.create_access_token(data={"sub": user.email})

        return RedirectResponse(url=f"{frontend_url}/auth/google/callback?token={access_token}&onboarding_completed={str(has_business).lower()}")

    except Exception as e:
        import traceback
        trace = traceback.format_exc()
        print(f"OAuth Error: {str(e)}\n{trace}")
        return RedirectResponse(url=error_redirect)


