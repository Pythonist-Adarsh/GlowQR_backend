from sqlalchemy import Column, Integer, String, Text, Boolean, ForeignKey, DateTime, JSON, Float, Index, text, BigInteger
from sqlalchemy.orm import relationship
from sqlalchemy.sql import func
from sqlalchemy.dialects.postgresql import ARRAY
from database import Base
import uuid
class User(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, index=True)
    email = Column(String, unique=True, index=True, nullable=False)
    hashed_password = Column(String, nullable=True) # Nullable for OAuth users
    full_name = Column(String)
    phone = Column(String, nullable=True)
    avatar_url = Column(String, nullable=True)
    google_id = Column(String, unique=True, index=True, nullable=True)
    is_active = Column(Boolean, default=True)
    account_status = Column(String, default="active") # active, trashed
    deleted_at = Column(DateTime(timezone=True), nullable=True)    
    # Subscription / Billing
    plan = Column(String, default="trial")
    billing_cycle = Column(String, default="monthly")
    trial_ends_at = Column(DateTime(timezone=True), nullable=True)
    trial_blocked = Column(Boolean, default=False)
    duplicate_whatsapp_flag = Column(Boolean, default=False)
    razorpay_customer_id = Column(String, nullable=True)
    
    # Auth Extensions
    password_reset_at = Column(DateTime(timezone=True), nullable=True)
    
    # Subscription / Billing Extensions
    plan_expires_at = Column(DateTime(timezone=True), nullable=True)
    renewal_reminder_sent = Column(Boolean, default=False)
    
    # Notifications & Preferences
    notif_new_review = Column(Boolean, default=True)
    notif_negative_alert = Column(Boolean, default=True)
    whatsapp_alerts = Column(Boolean, default=False)
    whatsapp_number = Column(String, nullable=True)
    
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    businesses = relationship("Business", back_populates="owner")
    upgrade_requests = relationship("UpgradeRequest", back_populates="user")
    subscriptions = relationship("Subscription", back_populates="user")
    refresh_tokens = relationship("RefreshToken", back_populates="user")

class Business(Base):
    __tablename__ = "businesses"

    id = Column(Integer, primary_key=True, index=True)
    owner_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"))
    name = Column(String, index=True)
    slug = Column(String, unique=True, index=True)
    category = Column(String, nullable=True)
    category_label = Column(String, nullable=True)
    business_type = Column(String, nullable=True)
    
    # Contact
    phone_number = Column(String, nullable=True)
    whatsapp_number = Column(String, nullable=True)
    owner_email = Column(String, nullable=True)
    
    # Location
    address = Column(String, nullable=True)
    area_locality = Column(String, nullable=True)
    city = Column(String, nullable=True)
    state = Column(String, nullable=True)
    pincode = Column(String, nullable=True)
    
    # Google Integration
    place_id = Column(String, nullable=True)
    google_review_url = Column(String, nullable=True)
    website_url = Column(String, nullable=True)
    instagram_url = Column(String, nullable=True)
    google_rating = Column(Float, nullable=True)
    review_count = Column(Integer, nullable=True)
    baseline_review_count = Column(Integer, nullable=True)
    last_synced_at = Column(DateTime(timezone=True), nullable=True)
    
    # Branding
    logo_url = Column(String, nullable=True)
    primary_color = Column(String, default="#2F5FE0")
    tagline = Column(String, nullable=True)
    welcome_message = Column(String, nullable=True)
    
    # Menu & Details
    menu_data = Column(JSON, nullable=True)
    price_range = Column(String, nullable=True)
    cuisine_speciality = Column(String, nullable=True)
    dietary_options = Column(JSON, nullable=True)
    signature_dish = Column(String, nullable=True)
    highlighted_dishes = Column(String, nullable=True)
    excluded_dishes = Column(String, nullable=True)
    business_hours = Column(JSON, nullable=True)
    
    # Experience Settings
    animation_style = Column(String, default="glow_float")
    particle_intensity = Column(Integer, default=5)
    seasonal_theme = Column(String, nullable=True)
    review_language = Column(String, default="english")
    ai_variant_count = Column(Integer, default=3)
    negative_filter_enabled = Column(Boolean, default=False)
    visibility_queries = Column(JSON, default=list)
    
    # Onboarding State
    nfc_card_id = Column(String(50), nullable=True)
    onboarding_step = Column(Integer, default=0)
    is_onboarded = Column(Boolean, default=False)
    created_by_admin = Column(Boolean, default=False)
    
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

    owner = relationship("User", back_populates="businesses")
    menu_items = relationship("MenuItem", back_populates="business")
    qr_codes = relationship("QRCode", back_populates="business")
    scans = relationship("ScanEvent", back_populates="business")
    feedback = relationship("NegativeFeedback", back_populates="business")

class MenuItem(Base):
    __tablename__ = "menu_items"
    
    id = Column(Integer, primary_key=True, index=True)
    business_id = Column(Integer, ForeignKey("businesses.id", ondelete="CASCADE"))
    name = Column(String)
    is_active = Column(Boolean, default=True)
    sort_order = Column(Integer, default=0)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    
    business = relationship("Business", back_populates="menu_items")

class QRCode(Base):
    __tablename__ = "qr_codes"
    
    id = Column(Integer, primary_key=True, index=True)
    business_id = Column(Integer, ForeignKey("businesses.id", ondelete="CASCADE"))
    label = Column(String)
    slug = Column(String, unique=True, index=True)
    qr_image_url = Column(String, nullable=True)
    is_active = Column(Boolean, default=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    
    business = relationship("Business", back_populates="qr_codes")
    scans = relationship("ScanEvent", back_populates="qr_code")

class ScanEvent(Base):
    __tablename__ = "scan_events"

    id = Column(Integer, primary_key=True, index=True)
    qr_code_id = Column(Integer, ForeignKey("qr_codes.id", ondelete="CASCADE"), nullable=True)
    business_id = Column(Integer, ForeignKey("businesses.id", ondelete="CASCADE"))
    session_id = Column(String, unique=True, index=True, nullable=True)
    stage = Column(String, default="scanned")
    
    # Analytics / Tracking additions
    qr_slug = Column(String, index=True, nullable=True)
    step_logs = Column(JSON, default=dict) # Tracks timestamps of each step
    redirected_to_google = Column(Boolean, default=False)
    time_spent_seconds = Column(Integer, nullable=True)
    
    overall_rating = Column(Integer, nullable=True)
    food_rating = Column(Integer, nullable=True)
    service_rating = Column(Integer, nullable=True)
    atmosphere_rating = Column(Integer, nullable=True)
    
    selected_items = Column(ARRAY(String), nullable=True)
    meal_type = Column(String, nullable=True)
    price_range = Column(String, nullable=True)
    seating_type = Column(String, nullable=True)
    wait_time = Column(String, nullable=True)
    review_variant = Column(Integer, nullable=True)
    review_text = Column(String, nullable=True)
    language = Column(String, nullable=True)
    was_negative = Column(Boolean, default=False)
    
    device_type = Column(String, nullable=True)
    user_agent = Column(String, nullable=True)
    review_language = Column(String, nullable=True, default='english')
    ip_hash = Column(String, nullable=True)
    
    # Extracted by generated columns ideally, or manually populated via db triggers / python logic
    hour_of_day = Column(Integer, nullable=True)
    day_of_week = Column(Integer, nullable=True)
    
    scanned_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    
    business = relationship("Business", back_populates="scans")
    qr_code = relationship("QRCode", back_populates="scans")
    feedback = relationship("NegativeFeedback", back_populates="scan_event")

class NegativeFeedback(Base):
    __tablename__ = "negative_feedback"

    id = Column(Integer, primary_key=True, index=True)
    business_id = Column(Integer, ForeignKey("businesses.id", ondelete="CASCADE"))
    scan_event_id = Column(Integer, ForeignKey("scan_events.id", ondelete="CASCADE"), nullable=True)
    rating = Column(Integer)
    feedback_text = Column(String)
    is_read = Column(Boolean, default=False)
    is_resolved = Column(Boolean, default=False)
    resolved_at = Column(DateTime(timezone=True), nullable=True)
    email_sent = Column(Boolean, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    business = relationship("Business", back_populates="feedback")
    scan_event = relationship("ScanEvent", back_populates="feedback")

class UpgradeRequest(Base):
    __tablename__ = "upgrade_requests"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"))
    business_name = Column(String)
    contact_name = Column(String)
    phone = Column(String)
    email = Column(String)
    plan_requested = Column(String)
    billing_cycle = Column(String, default="monthly")
    amount_paid = Column(Integer) # in paise usually, or whole rupees
    utr_number = Column(String, nullable=True)
    payment_method = Column(String)
    status = Column(String, default="pending") # pending/verified/rejected
    request_type = Column(String, nullable=True) # e.g. renewal
    admin_note = Column(String, nullable=True)
    is_test = Column(Boolean, default=False)
    activated_at = Column(DateTime(timezone=True), nullable=True)
    expires_at = Column(DateTime(timezone=True), nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    
    user = relationship("User", back_populates="upgrade_requests")

class Subscription(Base):
    __tablename__ = "subscriptions"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"))
    plan = Column(String)
    status = Column(String) # active, completed, cancelled
    razorpay_subscription_id = Column(String, nullable=True)
    current_period_start = Column(DateTime(timezone=True))
    current_period_end = Column(DateTime(timezone=True))
    cancel_at_period_end = Column(Boolean, default=False)
    amount_paise = Column(Integer)
    is_test = Column(Boolean, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    
    user = relationship("User", back_populates="subscriptions")

class RefreshToken(Base):
    __tablename__ = "refresh_tokens"
    
    id = Column(Integer, primary_key=True, index=True)
    user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"))
    token_hash = Column(String, unique=True, index=True)
    expires_at = Column(DateTime(timezone=True))
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    
    user = relationship("User", back_populates="refresh_tokens")

class DailyAnalytics(Base):
    __tablename__ = "daily_analytics"
    
    id = Column(Integer, primary_key=True, index=True)
    business_id = Column(Integer, ForeignKey("businesses.id", ondelete="CASCADE"))
    date = Column(DateTime(timezone=True), index=True)
    
    total_scans = Column(Integer, default=0)
    google_redirects = Column(Integer, default=0)
    drop_off_step = Column(String, nullable=True)
    top_dishes = Column(JSON, nullable=True)
    avg_rating_given = Column(Float, nullable=True)
    
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())
    
    business = relationship("Business")

class OnboardingRecord(Base):
    __tablename__ = "onboarding_records"
    
    id = Column(Integer, primary_key=True, index=True)
    business_id = Column(Integer, ForeignKey("businesses.id", ondelete="CASCADE"))
    setup_payload = Column(JSON)
    plan_selected_at_onboarding = Column(String, nullable=True)
    
    completed_at = Column(DateTime(timezone=True), server_default=func.now())
    
    business = relationship("Business")

class AdminSettings(Base):
    __tablename__ = "admin_settings"
    
    id = Column(Integer, primary_key=True, index=True)
    upi_id = Column(String, nullable=True)
    upi_qr_url = Column(String, nullable=True)
    basic_plan_price = Column(Integer, default=199)
    premium_plan_price = Column(Integer, default=499)
    notification_email = Column(String, nullable=True)
    notify_on_upgrade = Column(Boolean, default=True)
    notify_on_negative = Column(Boolean, default=True)
    admin_email = Column(String, nullable=True)
    admin_password_hash = Column(String, nullable=True)
    updated_at = Column(DateTime(timezone=True), onupdate=func.now())

class AIAnalyticsCache(Base):
    __tablename__ = "ai_analytics_cache"
    
    id = Column(Integer, primary_key=True, index=True)
    business_id = Column(Integer, ForeignKey("businesses.id", ondelete="CASCADE"), unique=True)
    insights_data = Column(JSON) # { "problems": [], "strengths": [] }
    sentiment_data = Column(JSON, nullable=True) # { "positive_words": [], "negative_words": [] }
    generated_at = Column(DateTime(timezone=True), server_default=func.now())
    
    business = relationship("Business")


class GoogleRatingHistory(Base):
    __tablename__ = "google_rating_history"
    
    id = Column(Integer, primary_key=True, index=True)
    business_id = Column(Integer, ForeignKey("businesses.id", ondelete="CASCADE"))
    rating = Column(Float, nullable=True)
    review_count = Column(Integer, nullable=True)
    fetched_at = Column(DateTime(timezone=True), server_default=func.now())
    
    business = relationship("Business")

class ScanSession(Base):
    __tablename__ = "scan_sessions"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()), index=True)
    business_id = Column(Integer, ForeignKey("businesses.id", ondelete="CASCADE"))
    session_token = Column(String, unique=True, index=True)
    ip_address = Column(String) # hashed
    device_fingerprint = Column(String) # hashed
    geo_block = Column(String)
    overall_rating = Column(Integer, nullable=True)
    scan_timestamp = Column(DateTime(timezone=True), server_default=func.now())
    time_to_rate_seconds = Column(Integer, nullable=True)
    redirected_to_google = Column(Boolean, default=False)
    is_flagged = Column(Boolean, default=False)
    flag_reason = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    business = relationship("Business", backref="scan_sessions")

class BombAlert(Base):
    __tablename__ = "bomb_alerts"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()), index=True)
    business_id = Column(Integer, ForeignKey("businesses.id", ondelete="CASCADE"))
    triggered_at = Column(DateTime(timezone=True), server_default=func.now())
    risk_score = Column(Integer, default=0)
    verdict = Column(String) # 'organic', 'suspicious', 'coordinated_attack'
    alert_level = Column(String) # 'none', 'yellow', 'red'
    sessions_involved = Column(ARRAY(String), nullable=True)
    reasons = Column(JSON, nullable=True)
    recommended_action = Column(String, nullable=True)
    is_resolved = Column(Boolean, default=False)
    evidence_report_url = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    business = relationship("Business", backref="bomb_alerts")

class PaymentOrder(Base):
    __tablename__ = "payment_orders"

    id = Column(String, primary_key=True, default=lambda: str(uuid.uuid4()), index=True)
    business_id = Column(Integer, ForeignKey("businesses.id", ondelete="CASCADE"))
    plan_name = Column(String)
    amount = Column(Integer)
    currency = Column(String, default="INR")
    status = Column(String, default="pending") # pending, utr_submitted, verified, rejected
    upi_transaction_note = Column(String, unique=True, index=True)
    utr_reference = Column(String, nullable=True)
    is_test = Column(Boolean, default=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    utr_submitted_at = Column(DateTime(timezone=True), nullable=True)
    verified_at = Column(DateTime(timezone=True), nullable=True)
    verified_by_admin = Column(String, nullable=True)
    rejection_reason = Column(String, nullable=True)

    business = relationship("Business", backref="payment_orders")

class HealthCheckScan(Base):
    __tablename__ = "health_check_scans"

    id = Column(Integer, primary_key=True, index=True)
    business_name = Column(String, index=True)
    google_place_id = Column(String, index=True)
    category = Column(String, nullable=True)
    city = Column(String, nullable=True)
    
    headline_score = Column(Integer, nullable=True)
    gmb_score = Column(Integer, nullable=True)
    seo_score = Column(Integer, nullable=True)
    geo_aeo_score = Column(Integer, nullable=True)
    
    competitor_avg_reviews = Column(Integer, nullable=True)
    competitor_top_reviews = Column(Integer, nullable=True)
    
    contact_email = Column(String, nullable=True)
    contact_phone = Column(String, nullable=True)
    
    scanned_at = Column(DateTime(timezone=True), server_default=func.now())

class ContactMessage(Base):
    __tablename__ = "contact_messages"

    id = Column(Integer, primary_key=True, index=True)
    topic = Column(String, index=True)
    name = Column(String)
    business_name = Column(String, nullable=True)
    phone = Column(String, nullable=True)
    email = Column(String)
    current_plan = Column(String, nullable=True)
    message = Column(String)
    created_at = Column(DateTime(timezone=True), server_default=func.now())
    is_read = Column(Boolean, default=False)

class AIGenerationEvent(Base):
    __tablename__ = "ai_generation_events"

    id = Column(Integer, primary_key=True, index=True)
    business_name = Column(String, index=True, nullable=True)
    category = Column(String, index=True, nullable=True)
    status = Column(String, index=True) # 'success' or 'fallback'
    reason = Column(String, nullable=True) # e.g. 'api_error', 'json_parse_fail', 'item_validation_fail'
    created_at = Column(DateTime(timezone=True), server_default=func.now(), index=True)


class GeneratedReviewHistory(Base):
    __tablename__ = "generated_review_history"

    id = Column(Integer, primary_key=True, index=True)
    business_id = Column(Integer, ForeignKey("businesses.id", ondelete="CASCADE"), nullable=False)
    normalized_text = Column(Text, nullable=False)
    text_hash = Column(String(64), nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)

    __table_args__ = (
        Index("ix_generated_review_history_biz_created", "business_id", "created_at"),
        Index("ix_generated_review_history_biz_hash", "business_id", "text_hash"),
    )


class WaitlistLead(Base):
    __tablename__ = "waitlist_leads"

    id = Column(Integer, primary_key=True, index=True)
    name = Column(String, nullable=False)
    business_name = Column(String, nullable=False)
    whatsapp = Column(String, unique=True, index=True, nullable=False)
    email = Column(String, nullable=False)
    consent = Column(Boolean, nullable=False, default=True)
    consent_text = Column(String, nullable=False)
    consent_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
    source = Column(String, nullable=False, default="early-access")
    utm_source = Column(String, nullable=True)
    utm_medium = Column(String, nullable=True)
    utm_campaign = Column(String, nullable=True)
    utm_term = Column(String, nullable=True)
    utm_content = Column(String, nullable=True)
    status = Column(String, nullable=False, default="New")
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)


class AdminAuditLog(Base):
    __tablename__ = "admin_audit_logs"

    id = Column(Integer, primary_key=True, index=True)
    action = Column(String, nullable=False, index=True)
    target_user_id = Column(Integer, ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True)
    admin_actor = Column(String, nullable=False, default="admin")
    note = Column(String, nullable=True)
    created_at = Column(DateTime(timezone=True), server_default=func.now(), nullable=False)
