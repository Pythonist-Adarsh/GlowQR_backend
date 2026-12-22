from pydantic import BaseModel, EmailStr, Field, field_validator
from typing import Optional, List, Any, Dict, Literal
from datetime import datetime
import re

# --- Auth ---
class UserBase(BaseModel):
    email: EmailStr
    full_name: Optional[str] = None

class UserCreate(UserBase):
    password: str

class UserLogin(BaseModel):
    email: EmailStr
    password: str

class User(UserBase):
    id: int
    is_active: bool
    plan: str
    billing_cycle: str
    trial_ends_at: Optional[datetime] = None
    current_period_end: Optional[datetime] = None
    avatar_url: Optional[str] = None

    class Config:
        from_attributes = True


DEFAULT_EARLY_ACCESS_CONSENT_TEXT = "I agree that GlowQR may contact me on WhatsApp and email about 1-Tap."


def normalize_indian_whatsapp(raw: str) -> str:
    cleaned = re.sub(r"[\s\-\(\)]+", "", (raw or "").strip())
    if cleaned.startswith("+91"):
        cleaned = cleaned[3:]
    elif cleaned.startswith("91") and len(cleaned) == 12:
        cleaned = cleaned[2:]
    if cleaned.startswith("0") and len(cleaned) == 11:
        cleaned = cleaned[1:]
    if not re.fullmatch(r"[6-9]\d{9}", cleaned):
        raise ValueError("Please enter a valid 10-digit Indian WhatsApp number.")
    return cleaned


class WaitlistLeadCreate(BaseModel):
    name: str
    business_name: str
    whatsapp: str
    email: EmailStr
    consent: bool
    consent_text: Optional[str] = None
    source: Optional[str] = "early-access"
    utm_source: Optional[str] = None
    utm_medium: Optional[str] = None
    utm_campaign: Optional[str] = None
    utm_term: Optional[str] = None
    utm_content: Optional[str] = None
    website: Optional[str] = None  # honeypot field

    @field_validator("name", "business_name")
    @classmethod
    def require_non_empty(cls, v: str) -> str:
        val = (v or "").strip()
        if len(val) < 2:
            raise ValueError("Must be at least 2 characters.")
        return val[:150]

    @field_validator("whatsapp")
    @classmethod
    def validate_whatsapp(cls, v: str) -> str:
        return normalize_indian_whatsapp(v)

    @field_validator("consent")
    @classmethod
    def require_consent(cls, v: bool) -> bool:
        if not v:
            raise ValueError("Consent is required to join Early Access.")
        return True


class WaitlistLeadStatusUpdate(BaseModel):
    status: Literal["New", "Contacted", "Converted"]

class UserResponse(BaseModel):
    user: User
    access_token: str
    refresh_token: str
    token_type: str
    onboarding_completed: bool = False

class Token(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str
    onboarding_completed: bool = False

class RefreshTokenRequest(BaseModel):
    refresh_token: str

class RefreshTokenResponse(BaseModel):
    access_token: str
    refresh_token: str
    token_type: str

class AuthMeResponse(BaseModel):
    user: dict
    business: Optional[dict] = None

class ForgotPasswordRequest(BaseModel):
    email: EmailStr

class ResetPasswordRequest(BaseModel):
    token: str
    new_password: str


# --- Business ---
class BusinessBase(BaseModel):
    name: str
    slug: Optional[str] = None
    tagline: Optional[str] = None
    primary_color: str = "#6366F1"
    google_review_url: Optional[str] = None
    website_url: Optional[str] = None
    instagram_url: Optional[str] = None
    phone_number: Optional[str] = None
    whatsapp_number: Optional[str] = None
    address: Optional[str] = None
    city: Optional[str] = None
    area_locality: Optional[str] = None
    state: Optional[str] = None
    pincode: Optional[str] = None
    owner_email: Optional[str] = None
    place_id: Optional[str] = None
    google_rating: Optional[float] = None
    review_count: Optional[int] = None
    category: Optional[str] = None
    price_range: Optional[str] = None
    cuisine_speciality: Optional[str] = None
    dietary_options: Optional[List[str]] = None
    signature_dish: Optional[str] = None
    highlighted_dishes: Optional[str] = None
    excluded_dishes: Optional[str] = None
    welcome_message: Optional[str] = None
    ai_variant_count: Optional[int] = 3
    review_language: str = "english"
    negative_filter_enabled: bool = False
    animation_style: str = "glow_float"
    seasonal_theme: Optional[str] = None
    business_hours: Optional[Any] = None
    menu_data: Optional[Any] = None

class BusinessCreate(BusinessBase):
    pass

class Business(BusinessBase):
    id: int
    owner_id: int
    is_onboarded: bool
    onboarding_step: int
    logo_url: Optional[str] = None

    class Config:
        from_attributes = True


DEFAULT_EARLY_ACCESS_CONSENT_TEXT = "I agree that GlowQR may contact me on WhatsApp and email about 1-Tap."


def normalize_indian_whatsapp(raw: str) -> str:
    cleaned = re.sub(r"[\s\-\(\)]+", "", (raw or "").strip())
    if cleaned.startswith("+91"):
        cleaned = cleaned[3:]
    elif cleaned.startswith("91") and len(cleaned) == 12:
        cleaned = cleaned[2:]
    if cleaned.startswith("0") and len(cleaned) == 11:
        cleaned = cleaned[1:]
    if not re.fullmatch(r"[6-9]\d{9}", cleaned):
        raise ValueError("Please enter a valid 10-digit Indian WhatsApp number.")
    return cleaned


class WaitlistLeadCreate(BaseModel):
    name: str
    business_name: str
    whatsapp: str
    email: EmailStr
    consent: bool
    consent_text: Optional[str] = None
    source: Optional[str] = "early-access"
    utm_source: Optional[str] = None
    utm_medium: Optional[str] = None
    utm_campaign: Optional[str] = None
    utm_term: Optional[str] = None
    utm_content: Optional[str] = None
    website: Optional[str] = None  # honeypot field

    @field_validator("name", "business_name")
    @classmethod
    def require_non_empty(cls, v: str) -> str:
        val = (v or "").strip()
        if len(val) < 2:
            raise ValueError("Must be at least 2 characters.")
        return val[:150]

    @field_validator("whatsapp")
    @classmethod
    def validate_whatsapp(cls, v: str) -> str:
        return normalize_indian_whatsapp(v)

    @field_validator("consent")
    @classmethod
    def require_consent(cls, v: bool) -> bool:
        if not v:
            raise ValueError("Consent is required to join Early Access.")
        return True


class WaitlistLeadStatusUpdate(BaseModel):
    status: Literal["New", "Contacted", "Converted"]

# --- Onboarding ---
class OnboardingStep1(BaseModel):
    name: str = Field(..., min_length=2, max_length=255)
    tagline: Optional[str] = None
    website: Optional[str] = None
    instagram_url: Optional[str] = None
    google_review_url: str
    place_id: Optional[str] = None
    google_rating: Optional[float] = None
    review_count: Optional[int] = None

class OnboardingStep3(BaseModel):
    category: str
    category_label: Optional[str] = None
    business_type: Optional[str] = None
    price_range: Optional[str] = None
    cuisine_speciality: Optional[str] = None
    dietary_options: Optional[List[str]] = None

class OnboardingLookupRequest(BaseModel):
    url: Optional[str] = None
    place_id: Optional[str] = None

class OnboardingStep4(BaseModel):
    signature_dish: Optional[str] = None
    highlighted_dishes: Optional[str] = None
    excluded_dishes: Optional[str] = None
    menu_categories: Optional[List[Any]] = None

# Step 2 and Step 5 handle file uploads, so their schemas will be processed directly in the route via Form() and File()

# --- Scans & Reviews ---
class ScanRecordCreate(BaseModel):
    qr_slug: str
    session_id: Optional[str] = None
    stage: str
    device_type: Optional[str] = None
    overall_rating: Optional[int] = None
    food_rating: Optional[int] = None
    service_rating: Optional[int] = None
    atmosphere_rating: Optional[int] = None
    selected_items: Optional[List[str]] = None
    meal_type: Optional[str] = None
    price_range: Optional[str] = None
    seating_type: Optional[str] = None
    wait_time: Optional[str] = None
    review_variant: Optional[int] = None
    review_text: Optional[str] = None
    was_negative: Optional[bool] = None
    language: Optional[str] = None
    redirected_to_google: Optional[bool] = None

class ScanSessionCreate(BaseModel):
    qr_slug: str
    session_token: str
    device_fingerprint: str
    geo_block: Optional[str] = None
    overall_rating: int
    time_to_rate_seconds: int
    redirected_to_google: bool
class FeedbackSubmitCreate(BaseModel):
    qr_slug: str
    rating: int
    feedback: str
    session_id: Optional[str] = None

class ReviewGenerationRequest(BaseModel):
    qr_slug: str
    business_name: str
    tagline: Optional[str] = None
    category: str
    category_label: Optional[str] = None
    business_type: Optional[str] = None
    overall_rating: int
    food_rating: Optional[int] = None
    service_rating: Optional[int] = None
    atmosphere_rating: Optional[int] = None
    selected_items: List[str] = []
    meal_type: Optional[str] = None
    price_range: Optional[str] = None
    seating_type: Optional[str] = None
    wait_time: Optional[str] = None
    signature_dish: Optional[str] = None
    language: str = "english"
    variant_count: int = 3
    plan: str = "trial"
    city: Optional[str] = None
    area_locality: Optional[str] = None
    session_id: Optional[str] = None
    is_refresh: bool = False
    previous_reviews: List[str] = []

class MenuItemAnalytics(BaseModel):
    name: str
    count: int

class DailyAnalyticsResponse(BaseModel):
    date: str
    scans: int
    redirects: int
    avg_rating: Optional[float]
    top_items: List[MenuItemAnalytics]

class AdminLoginRequest(BaseModel):
    email: str
    password: str

class AdminChangePasswordRequest(BaseModel):
    current_password: str
    new_password: str

class QRCodeCreate(BaseModel):
    label: str

class QRCodeResponse(BaseModel):
    id: int
    slug: str
    label: str
    is_active: bool
    scan_url: str
    qr_image_url: Optional[str] = None
    created_at: datetime

# --- Contact ---
class ContactMessageCreate(BaseModel):
    topic: str
    name: str
    business_name: Optional[str] = None
    phone: Optional[str] = None
    email: str
    current_plan: str
    message: str

# --- Upgrades ---
class UpgradeRequestCreate(BaseModel):
    plan_id: Optional[str] = None
    contact_name: str
    phone: str
    utr_number: Optional[str] = None
    payment_method: str = "upi"

class AdminApprovePlanRequest(BaseModel):
    plan_id: Optional[str] = None

class AdminSettingsUpdate(BaseModel):
    upi_id: Optional[str] = None
    basic_plan_price: Optional[int] = None
    premium_plan_price: Optional[int] = None
    notification_email: Optional[str] = None
    notify_on_upgrade: Optional[bool] = None
    notify_on_negative: Optional[bool] = None

class AdminSettingsResponse(BaseModel):
    upi_id: Optional[str] = None
    upi_qr_url: Optional[str] = None
    basic_plan_price: int
    premium_plan_price: int
    notification_email: Optional[str] = None
    notify_on_upgrade: bool
    notify_on_negative: bool

class AdminUserPlanUpdate(BaseModel):
    plan: str
    expires_at: Optional[datetime] = None
    admin_note: Optional[str] = None

class SubscriptionCreate(BaseModel):
    plan: str

class AlertOwnerRequest(BaseModel):
    qr_slug: str
    session_id: Optional[str] = None
    overall_rating: int
    food_rating: Optional[int] = None
    service_rating: Optional[int] = None
    atmosphere_rating: Optional[int] = None
    selected_items: Optional[List[str]] = None
    meal_type: Optional[str] = None
    price_range: Optional[str] = None
    wait_time: Optional[str] = None
    review_text_copied: Optional[str] = None
    review_text: Optional[str] = None
    action_tip: Optional[str] = None
    weak_category: Optional[str] = None

class UpdateAlertRequest(BaseModel):
    is_read: Optional[bool] = None
    is_resolved: Optional[bool] = None

class ReviewUrlUpdate(BaseModel):
    place_id: str

# --- Payment Orders ---
class PaymentOrderCreate(BaseModel):
    plan_name: str
    amount: int
    billing_cycle: str = "monthly"

class PaymentOrderSubmitUTR(BaseModel):
    order_id: str
    utr_reference: str

class PaymentOrderReject(BaseModel):
    rejection_reason: str

class PaymentOrderResponse(BaseModel):
    id: str
    business_id: int
    plan_name: str
    amount: int
    currency: str
    status: str
    upi_transaction_note: str
    utr_reference: Optional[str] = None
    created_at: datetime
    utr_submitted_at: Optional[datetime] = None
    verified_at: Optional[datetime] = None
    verified_by_admin: Optional[str] = None
    rejection_reason: Optional[str] = None

    class Config:
        from_attributes = True


DEFAULT_EARLY_ACCESS_CONSENT_TEXT = "I agree that GlowQR may contact me on WhatsApp and email about 1-Tap."


def normalize_indian_whatsapp(raw: str) -> str:
    cleaned = re.sub(r"[\s\-\(\)]+", "", (raw or "").strip())
    if cleaned.startswith("+91"):
        cleaned = cleaned[3:]
    elif cleaned.startswith("91") and len(cleaned) == 12:
        cleaned = cleaned[2:]
    if cleaned.startswith("0") and len(cleaned) == 11:
        cleaned = cleaned[1:]
    if not re.fullmatch(r"[6-9]\d{9}", cleaned):
        raise ValueError("Please enter a valid 10-digit Indian WhatsApp number.")
    return cleaned


class WaitlistLeadCreate(BaseModel):
    name: str
    business_name: str
    whatsapp: str
    email: EmailStr
    consent: bool
    consent_text: Optional[str] = None
    source: Optional[str] = "early-access"
    utm_source: Optional[str] = None
    utm_medium: Optional[str] = None
    utm_campaign: Optional[str] = None
    utm_term: Optional[str] = None
    utm_content: Optional[str] = None
    website: Optional[str] = None  # honeypot field

    @field_validator("name", "business_name")
    @classmethod
    def require_non_empty(cls, v: str) -> str:
        val = (v or "").strip()
        if len(val) < 2:
            raise ValueError("Must be at least 2 characters.")
        return val[:150]

    @field_validator("whatsapp")
    @classmethod
    def validate_whatsapp(cls, v: str) -> str:
        return normalize_indian_whatsapp(v)

    @field_validator("consent")
    @classmethod
    def require_consent(cls, v: bool) -> bool:
        if not v:
            raise ValueError("Consent is required to join Early Access.")
        return True


class WaitlistLeadStatusUpdate(BaseModel):
    status: Literal["New", "Contacted", "Converted"]
