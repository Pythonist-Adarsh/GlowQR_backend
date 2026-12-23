import asyncio
import os
import sys
from datetime import datetime, timedelta, timezone

import pytest
from fastapi import HTTPException
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.dialects.sqlite.base import SQLiteTypeCompiler
from sqlalchemy.orm import sessionmaker

sys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))
SQLiteTypeCompiler.visit_ARRAY = lambda self, type_, **kw: "JSON"

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("SECRET_KEY", "test_secret_key_for_trial_guards_only")

import models
import schemas
from database import ensure_schema_columns
from dependencies import get_current_user, require_basic, require_premium
from routers.admin import grant_user_trial
from routers.auth import normalize_email_for_dedup, register_user
from routers.onboarding import complete_onboarding
from routers.scan import get_qr_page_data
import security


def make_test_db():
    engine = create_engine("sqlite:///:memory:", connect_args={"check_same_thread": False})
    for tbl in [
        models.User.__table__,
        models.Business.__table__,
        models.QRCode.__table__,
        models.MenuItem.__table__,
        models.UpgradeRequest.__table__,
        models.PaymentOrder.__table__,
        models.Subscription.__table__,
        models.RefreshToken.__table__,
        models.AdminAuditLog.__table__,
    ]:
        tbl.create(bind=engine)
    return engine, sessionmaker(autocommit=False, autoflush=False, bind=engine)


def create_user_and_biz(
    db,
    email: str,
    plan: str = "trial",
    trial_days: int | None = 3,
    review_url: str = "https://search.google.com/local/writereview?placeid=ChIJ_abc",
    place_id: str = "ChIJ_abc",
    whatsapp: str = "9876543210",
    created_by_admin: bool = False,
    account_status: str = "active",
    deleted_at=None,
):
    now = datetime.now(timezone.utc)
    u = models.User(
        email=email,
        hashed_password="x",
        full_name="Owner",
        plan=plan,
        trial_ends_at=(now + timedelta(days=trial_days)) if trial_days is not None else None,
        account_status=account_status,
        deleted_at=deleted_at,
        is_active=True,
    )
    db.add(u)
    db.commit()
    db.refresh(u)

    slug = f"biz-{u.id}"
    b = models.Business(
        owner_id=u.id,
        name=f"Biz {u.id}",
        slug=slug,
        google_review_url=review_url,
        place_id=place_id,
        whatsapp_number=whatsapp,
        owner_email=email,
        baseline_review_count=10,
        created_by_admin=created_by_admin,
        is_onboarded=False,
    )
    db.add(b)
    db.commit()
    db.refresh(b)

    qr = models.QRCode(business_id=b.id, slug=slug, is_active=True, qr_image_url="https://example.com/qr.png")
    db.add(qr)
    db.commit()
    return u, b, qr


def run_coro(coro):
    try:
        coro.send(None)
    except StopIteration as e:
        return e.value


@pytest.fixture(autouse=True)
def mock_external_onboarding_io(monkeypatch):
    monkeypatch.setattr("routers.onboarding.send_qr_is_live", lambda *a, **kw: None)
    monkeypatch.setattr("routers.onboarding.upload_logo_to_cloudinary", lambda *a, **kw: None)


def test_migration_fresh_and_legacy_sqlite():
    fresh_engine = create_engine("sqlite:///:memory:")
    models.Base.metadata.create_all(bind=fresh_engine)
    ensure_schema_columns(fresh_engine)
    ensure_schema_columns(fresh_engine)  # Safe to run twice
    insp = inspect(fresh_engine)
    assert "trial_blocked" in {c["name"] for c in insp.get_columns("users")}
    assert "duplicate_whatsapp_flag" in {c["name"] for c in insp.get_columns("users")}
    assert "created_by_admin" in {c["name"] for c in insp.get_columns("businesses")}
    assert "admin_audit_logs" in insp.get_table_names()

    # Copy of real table definitions missing the 3 new columns
    legacy_engine = create_engine("sqlite:///:memory:")
    with legacy_engine.begin() as conn:
        conn.execute(text("CREATE TABLE users (id INTEGER PRIMARY KEY, email VARCHAR, plan VARCHAR)"))
        conn.execute(text("CREATE TABLE businesses (id INTEGER PRIMARY KEY, owner_id INTEGER, name VARCHAR)"))
    ensure_schema_columns(legacy_engine)
    ensure_schema_columns(legacy_engine)  # Safe to run twice
    insp2 = inspect(legacy_engine)
    assert {"trial_blocked", "duplicate_whatsapp_flag"}.issubset({c["name"] for c in insp2.get_columns("users")})
    assert "created_by_admin" in {c["name"] for c in insp2.get_columns("businesses")}


def test_duplicate_link_with_tracking_params_blocks_trial_and_endpoints():
    _, SessionLocal = make_test_db()
    db = SessionLocal()
    u1, _, _ = create_user_and_biz(
        db, "first@example.com",
        review_url="https://search.google.com/local/writereview?placeid=ChIJ_DUP1",
        place_id="ChIJ_DUP1",
        whatsapp="9111111111",
    )
    u2, b2, qr2 = create_user_and_biz(
        db, "second@example.com",
        review_url="HTTPS://SEARCH.GOOGLE.COM/local/writereview/?placeid=ChIJ_DUP1&utm_source=ig&fbclid=123",
        place_id="chij_dup1",
        whatsapp="9222222222",
    )
    res = run_coro(complete_onboarding(db=db, current_user=u2))
    assert res["trial_blocked"] is True
    assert res["trial_message"] == "A trial was already used for this business. Choose a plan to continue."
    assert res["pricing_url"] == "/pricing"

    db.refresh(u2)
    db.refresh(b2)
    assert b2.is_onboarded is True
    assert u2.trial_blocked is True
    assert u2.plan == "trial"
    assert u2.trial_ends_at is not None

    # Blocked user cannot access Premium/Basic endpoints or serve QR scans
    tok2 = security.create_access_token({"sub": u2.email})
    authed_u2 = run_coro(get_current_user(authorization=f"Bearer {tok2}", db=db))
    with pytest.raises(HTTPException) as exc_prem:
        require_premium(authed_u2)
    assert exc_prem.value.status_code == 403
    assert exc_prem.value.detail["message"] == "A trial was already used for this business. Choose a plan to continue."
    with pytest.raises(HTTPException) as exc_basic:
        require_basic(authed_u2)
    assert exc_basic.value.status_code == 403

    scan_res = get_qr_page_data(qr2.slug, db=db)
    assert scan_res["plan"] == "expired"
    db.close()


def test_whatsapp_only_match_flags_without_blocking():
    _, SessionLocal = make_test_db()
    db = SessionLocal()
    create_user_and_biz(db, "wa1@example.com", review_url="https://g.page/r/111", place_id="P111", whatsapp="9876543210")
    u2, _, _ = create_user_and_biz(db, "wa2@example.com", review_url="https://g.page/r/222", place_id="P222", whatsapp="+91 98765 43210")
    res = run_coro(complete_onboarding(db=db, current_user=u2))
    db.refresh(u2)
    assert res["trial_blocked"] is False
    assert u2.trial_blocked is False
    assert u2.duplicate_whatsapp_flag is True
    assert u2.plan == "trial"
    db.close()


def test_deleted_and_unpaid_admin_demo_excluded_but_paid_admin_matches():
    _, SessionLocal = make_test_db()
    db = SessionLocal()
    # Soft-deleted owner
    create_user_and_biz(db, "del@example.com", review_url="https://g.page/r/del", place_id="PDEL", whatsapp="9333333331", account_status="trashed")
    # Unpaid admin-created demo
    create_user_and_biz(db, "demo@example.com", review_url="https://g.page/r/demo", place_id="PDEMO", whatsapp="9333333332", created_by_admin=True, trial_days=None)
    # Paid admin-created business
    u_paid_admin, _, _ = create_user_and_biz(db, "paidadmin@example.com", plan="premium", review_url="https://g.page/r/paidadmin", place_id="PPAIDADMIN", whatsapp="9333333333", created_by_admin=True)
    db.add(models.UpgradeRequest(user_id=u_paid_admin.id, business_name="Paid Admin", contact_name="O", phone="9", email="paidadmin@example.com", plan_requested="premium", billing_cycle="1-year", amount_paid=200000, status="verified", is_test=False))
    db.commit()

    u_del_check, _, _ = create_user_and_biz(db, "chk1@example.com", review_url="https://g.page/r/del", place_id="PDEL", whatsapp="9444444441")
    assert run_coro(complete_onboarding(db=db, current_user=u_del_check))["trial_blocked"] is False

    u_demo_check, _, _ = create_user_and_biz(db, "chk2@example.com", review_url="https://g.page/r/demo", place_id="PDEMO", whatsapp="9444444442")
    assert run_coro(complete_onboarding(db=db, current_user=u_demo_check))["trial_blocked"] is False

    u_paid_check, _, _ = create_user_and_biz(db, "chk3@example.com", review_url="https://g.page/r/paidadmin", place_id="PPAIDADMIN", whatsapp="9444444443")
    assert run_coro(complete_onboarding(db=db, current_user=u_paid_check))["trial_blocked"] is True
    db.close()


def test_same_user_edit_and_paying_user_untouched():
    _, SessionLocal = make_test_db()
    db = SessionLocal()
    u_same, _, _ = create_user_and_biz(db, "same@example.com", review_url="https://g.page/r/same", place_id="PSAME", whatsapp="9555555551")
    assert run_coro(complete_onboarding(db=db, current_user=u_same))["trial_blocked"] is False
    # Re-completing own business never blocks
    assert run_coro(complete_onboarding(db=db, current_user=u_same))["trial_blocked"] is False

    # Paying user on duplicate link is never blocked
    u_pay, _, _ = create_user_and_biz(db, "pay@example.com", plan="premium", review_url="https://g.page/r/same", place_id="PSAME", whatsapp="9555555552")
    res_pay = run_coro(complete_onboarding(db=db, current_user=u_pay))
    db.refresh(u_pay)
    assert res_pay["trial_blocked"] is False
    assert u_pay.trial_blocked is False
    assert u_pay.plan == "premium"
    db.close()


def test_email_normalisation_gmail_vs_non_gmail():
    _, SessionLocal = make_test_db()
    db = SessionLocal()
    assert normalize_email_for_dedup("First.Last+promo@googlemail.com") == "firstlast@gmail.com"
    assert normalize_email_for_dedup("first.last@company.com") == "first.last@company.com"

    register_user(schemas.UserCreate(email="owner.name@gmail.com", password="Password123!", full_name="G1"), db=db)
    with pytest.raises(HTTPException) as exc:
        register_user(schemas.UserCreate(email="ownername+test@googlemail.com", password="Password123!", full_name="G2"), db=db)
    assert exc.value.status_code == 400

    # Non-Gmail dots are NOT treated as duplicates
    register_user(schemas.UserCreate(email="first.last@company.com", password="Password123!", full_name="C1"), db=db)
    res_c2 = register_user(schemas.UserCreate(email="firstlast@company.com", password="Password123!", full_name="C2"), db=db)
    assert res_c2["user"].email == "firstlast@company.com"
    db.close()


def test_admin_grant_trial_and_recomplete_not_reblocked():
    _, SessionLocal = make_test_db()
    db = SessionLocal()
    create_user_and_biz(db, "orig@example.com", review_url="https://g.page/r/grant", place_id="PGRANT", whatsapp="9666666661")
    u2, _, _ = create_user_and_biz(db, "blocked@example.com", review_url="https://g.page/r/grant", place_id="PGRANT", whatsapp="9666666662")
    assert run_coro(complete_onboarding(db=db, current_user=u2))["trial_blocked"] is True

    grant_res = grant_user_trial(u2.id, db=db, verified=True)
    assert grant_res["trial_blocked"] is False
    db.refresh(u2)
    assert u2.trial_blocked is False
    assert u2.plan == "trial"

    audit = db.query(models.AdminAuditLog).filter(models.AdminAuditLog.target_user_id == u2.id, models.AdminAuditLog.action == "grant_trial").first()
    assert audit is not None

    # Re-completing onboarding after admin grant-trial must NOT re-block
    res_re = run_coro(complete_onboarding(db=db, current_user=u2))
    assert res_re["trial_blocked"] is False
    db.refresh(u2)
    assert u2.trial_blocked is False
    db.close()


def test_grant_trial_refuses_paid_and_handles_double_call_and_ended_states():
    _, SessionLocal = make_test_db()
    db = SessionLocal()

    # 1. Refuses active premium and active basic
    u_prem, _, _ = create_user_and_biz(db, "prem@example.com", plan="premium", trial_days=None, review_url="https://g.page/r/p1", place_id="PP1", whatsapp="9700000001")
    with pytest.raises(HTTPException) as exc1:
        grant_user_trial(u_prem.id, db=db, verified=True)
    assert exc1.value.status_code == 400
    assert exc1.value.detail == "This user has paid before. Use the renewal flow instead."

    u_basic, _, _ = create_user_and_biz(db, "basic@example.com", plan="basic", trial_days=None, review_url="https://g.page/r/p2", place_id="PP2", whatsapp="9700000002")
    with pytest.raises(HTTPException) as exc2:
        grant_user_trial(u_basic.id, db=db, verified=True)
    assert exc2.value.status_code == 400
    assert exc2.value.detail == "This user has paid before. Use the renewal flow instead."

    # 2. Refuses expired user who has a verified non-test payment
    u_paid_exp, _, _ = create_user_and_biz(db, "paidexp@example.com", plan="expired", trial_days=-10, review_url="https://g.page/r/p3", place_id="PP3", whatsapp="9700000003")
    db.add(models.UpgradeRequest(user_id=u_paid_exp.id, business_name="Paid Exp", contact_name="O", phone="9", email="paidexp@example.com", plan_requested="premium", billing_cycle="1-year", amount_paid=200000, status="verified", is_test=False))
    db.commit()
    with pytest.raises(HTTPException) as exc3:
        grant_user_trial(u_paid_exp.id, db=db, verified=True)
    assert exc3.value.status_code == 400
    assert exc3.value.detail == "This user has paid before. Use the renewal flow instead."

    # 3. Works for expired & ended trial; double call resets to now + 3 days (never stacks) and logs previous_plan
    u_exp, _, _ = create_user_and_biz(db, "exp@example.com", plan="expired", trial_days=-5, review_url="https://g.page/r/e1", place_id="PE1", whatsapp="9700000004")
    r1 = grant_user_trial(u_exp.id, db=db, verified=True)
    r2 = grant_user_trial(u_exp.id, db=db, verified=True)
    db.refresh(u_exp)
    exp_utc = r2["trial_ends_at"] if r2["trial_ends_at"].tzinfo else r2["trial_ends_at"].replace(tzinfo=timezone.utc)
    days_left = (exp_utc - datetime.now(timezone.utc)).total_seconds() / 86400.0
    assert 2.9 < days_left <= 3.05, f"Double call stacked days: {days_left}"

    audits = db.query(models.AdminAuditLog).filter(models.AdminAuditLog.target_user_id == u_exp.id, models.AdminAuditLog.action == "grant_trial").order_by(models.AdminAuditLog.id.asc()).all()
    assert len(audits) == 2
    assert "previous_plan=expired" in audits[0].note
    assert "previous_plan=trial" in audits[1].note

    u_ended, _, _ = create_user_and_biz(db, "ended@example.com", plan="trial", trial_days=-2, review_url="https://g.page/r/e2", place_id="PE2", whatsapp="9700000005")
    r_end = grant_user_trial(u_ended.id, db=db, verified=True)
    assert r_end["trial_blocked"] is False
    db.close()
