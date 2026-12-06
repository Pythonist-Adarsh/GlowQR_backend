import os
import sys
import unittest
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse
from unittest.mock import AsyncMock, patch

os.environ.setdefault("DATABASE_URL", "sqlite:///:memory:")
os.environ.setdefault("SECRET_KEY", "test-google-oauth-secret-key")
os.environ.setdefault("GROQ_API_KEY", "test-mock-key")
BACKEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import create_engine  # noqa: E402
from sqlalchemy.orm import sessionmaker  # noqa: E402
from sqlalchemy.pool import StaticPool  # noqa: E402

import models  # noqa: E402

with patch("dotenv.load_dotenv"), patch.object(models.Base.metadata, "create_all"):
    import main  # noqa: E402

if not main.security.SECRET_KEY:
    main.security.SECRET_KEY = "test-google-oauth-secret-key"

from database import get_db  # noqa: E402


class TestGoogleOAuthCallback(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine(
            "sqlite:///:memory:",
            connect_args={"check_same_thread": False},
            poolclass=StaticPool,
        )
        models.Base.metadata.create_all(
            bind=self.engine,
            tables=[models.User.__table__, models.Business.__table__],
        )
        self.TestingSessionLocal = sessionmaker(autocommit=False, autoflush=False, bind=self.engine)

        def override_get_db():
            db = self.TestingSessionLocal()
            try:
                yield db
            finally:
                db.close()

        self._prev_override = main.app.dependency_overrides.get(get_db)
        main.app.dependency_overrides[get_db] = override_get_db
        self.client = TestClient(main.app)

    def tearDown(self):
        if self._prev_override is not None:
            main.app.dependency_overrides[get_db] = self._prev_override
        else:
            main.app.dependency_overrides.pop(get_db, None)
        self.engine.dispose()

    def test_new_user_gets_trial_plan_and_trial_ends_at(self):
        before = datetime.now(timezone.utc)
        mock_token = {
            "userinfo": {
                "email": "  NewUser@Example.COM ",
                "email_verified": True,
                "sub": "google-sub-101",
                "name": "New User",
            }
        }
        with patch.object(main.oauth.google, "authorize_access_token", new=AsyncMock(return_value=mock_token)), \
             patch.dict(os.environ, {"FRONTEND_URL": "https://www.glowqr.com", "SECRET_KEY": "test-google-oauth-secret-key"}):
            res = self.client.get("/auth/google/callback", follow_redirects=False)

        self.assertEqual(res.status_code, 307)
        location = res.headers["location"]
        parsed = urlparse(location)
        self.assertEqual(f"{parsed.scheme}://{parsed.netloc}{parsed.path}", "https://www.glowqr.com/auth/google/callback")
        qs = parse_qs(parsed.query)
        self.assertIn("token", qs)
        self.assertEqual(qs.get("onboarding_completed"), ["false"])

        db = self.TestingSessionLocal()
        try:
            user = db.query(models.User).filter(models.User.google_id == "google-sub-101").first()
            self.assertIsNotNone(user)
            self.assertEqual(user.email, "newuser@example.com")
            self.assertEqual(user.plan, "trial")
            self.assertIsNotNone(user.trial_ends_at)
            trial_end = user.trial_ends_at
            if trial_end.tzinfo is None:
                trial_end = trial_end.replace(tzinfo=timezone.utc)
            delta = trial_end - before
            self.assertGreaterEqual(delta, timedelta(days=2, hours=23, minutes=59))
            self.assertLessEqual(delta, timedelta(days=3, minutes=1))
        finally:
            db.close()

    def test_email_case_mismatch_links_existing_user_without_duplicate(self):
        db = self.TestingSessionLocal()
        try:
            existing = models.User(
                email="MixedCase@Example.com",
                hashed_password="hashed-pw",
                full_name="Existing Owner",
                is_active=True,
                plan="basic",
            )
            db.add(existing)
            db.commit()
            db.refresh(existing)
            existing_id = existing.id
        finally:
            db.close()

        mock_token = {
            "userinfo": {
                "email": "mixedcase@example.com",
                "email_verified": True,
                "sub": "google-sub-202",
                "name": "Existing Owner",
            }
        }
        with patch.object(main.oauth.google, "authorize_access_token", new=AsyncMock(return_value=mock_token)), \
             patch.dict(os.environ, {"FRONTEND_URL": "https://www.glowqr.com", "SECRET_KEY": "test-google-oauth-secret-key"}):
            res = self.client.get("/auth/google/callback", follow_redirects=False)

        self.assertEqual(res.status_code, 307)
        self.assertIn("/auth/google/callback?token=", res.headers["location"])

        db = self.TestingSessionLocal()
        try:
            users = db.query(models.User).all()
            self.assertEqual(len(users), 1)
            self.assertEqual(users[0].id, existing_id)
            self.assertEqual(users[0].email, "MixedCase@Example.com")
            self.assertEqual(users[0].google_id, "google-sub-202")
            self.assertEqual(users[0].plan, "basic")
        finally:
            db.close()

    def test_email_verified_false_redirects_with_error_and_creates_no_user(self):
        mock_token = {
            "userinfo": {
                "email": "unverified@example.com",
                "email_verified": False,
                "sub": "google-sub-303",
                "name": "Unverified",
            }
        }
        with patch.object(main.oauth.google, "authorize_access_token", new=AsyncMock(return_value=mock_token)), \
             patch.dict(os.environ, {"FRONTEND_URL": "https://www.glowqr.com"}):
            res = self.client.get("/auth/google/callback", follow_redirects=False)

        self.assertEqual(res.status_code, 307)
        self.assertEqual(res.headers["location"], "https://www.glowqr.com/sign-in?error=oauth_failed")

        db = self.TestingSessionLocal()
        try:
            self.assertEqual(db.query(models.User).count(), 0)
        finally:
            db.close()

    def test_missing_email_redirects_with_error_and_creates_no_user(self):
        mock_token = {
            "userinfo": {
                "email_verified": True,
                "sub": "google-sub-404",
                "name": "No Email",
            }
        }
        with patch.object(main.oauth.google, "authorize_access_token", new=AsyncMock(return_value=mock_token)), \
             patch.dict(os.environ, {"FRONTEND_URL": "https://www.glowqr.com"}):
            res = self.client.get("/auth/google/callback", follow_redirects=False)

        self.assertEqual(res.status_code, 307)
        self.assertEqual(res.headers["location"], "https://www.glowqr.com/sign-in?error=oauth_failed")

        db = self.TestingSessionLocal()
        try:
            self.assertEqual(db.query(models.User).count(), 0)
        finally:
            db.close()

    def test_inactive_existing_user_redirects_with_error(self):
        db = self.TestingSessionLocal()
        try:
            inactive = models.User(
                email="inactive@example.com",
                hashed_password="pw",
                full_name="Inactive",
                is_active=False,
                plan="trial",
            )
            db.add(inactive)
            db.commit()
        finally:
            db.close()

        mock_token = {
            "userinfo": {
                "email": "inactive@example.com",
                "email_verified": True,
                "sub": "google-sub-505",
                "name": "Inactive",
            }
        }
        with patch.object(main.oauth.google, "authorize_access_token", new=AsyncMock(return_value=mock_token)), \
             patch.dict(os.environ, {"FRONTEND_URL": "https://www.glowqr.com"}):
            res = self.client.get("/auth/google/callback", follow_redirects=False)

        self.assertEqual(res.status_code, 307)
        self.assertEqual(res.headers["location"], "https://www.glowqr.com/sign-in?error=oauth_failed")

        db = self.TestingSessionLocal()
        try:
            user = db.query(models.User).filter(models.User.email == "inactive@example.com").first()
            self.assertIsNone(user.google_id)
        finally:
            db.close()

    def test_oauth_exception_redirects_with_error_no_raw_json(self):
        with patch.object(
            main.oauth.google,
            "authorize_access_token",
            new=AsyncMock(side_effect=RuntimeError("mismatching_state")),
        ), patch.dict(os.environ, {"FRONTEND_URL": "https://www.glowqr.com"}):
            res = self.client.get("/auth/google/callback", follow_redirects=False)

        self.assertEqual(res.status_code, 307)
        self.assertEqual(res.headers["location"], "https://www.glowqr.com/sign-in?error=oauth_failed")


if __name__ == "__main__":
    unittest.main()
