from sqlalchemy import Column, Integer, String, Boolean, DateTime, ForeignKey, JSON
from sqlalchemy.orm import relationship, validates
from datetime import datetime, timezone
from .database import Base


def normalize_email(value):
    """Emails are stored lowercased. Login lowercases what people type, and phone
    keyboards capitalise the first letter at checkout, so a ticket bought as
    "Fan@x.com" was invisible to the login for "fan@x.com" (code review 2026-11-16,
    finding 7). Lookups also compare with lower() for rows written before this."""
    return value.strip().lower() if isinstance(value, str) else value


class _LowercaseEmail:
    @validates("email")
    def _lowercase_email(self, _key, value):
        return normalize_email(value)


class Event(Base):
    __tablename__ = "events"
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    date = Column(DateTime, nullable=False)
    doors_time = Column(DateTime, nullable=True)
    description = Column(String, default="")
    is_active = Column(Boolean, default=True)
    tiers = relationship("TicketTier", back_populates="event")


class TicketTier(Base):
    __tablename__ = "ticket_tiers"
    id = Column(Integer, primary_key=True)
    event_id = Column(Integer, ForeignKey("events.id"), nullable=False)
    name = Column(String, nullable=False)   # GA, PWYC, VIP, MG
    label = Column(String, nullable=False)  # Display name
    price_cents = Column(Integer, default=0)
    capacity = Column(Integer, nullable=True)  # None = unlimited
    sold = Column(Integer, default=0)
    description = Column(String, default="")
    event = relationship("Event", back_populates="tiers")
    tickets = relationship("Ticket", back_populates="tier")


class MembershipTier(Base):
    __tablename__ = "membership_tiers"
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)    # "season", "vip" — internal key
    label = Column(String, nullable=False)   # Display name, e.g. "Season Pass"
    price_cents = Column(Integer, nullable=False)
    interval = Column(String, default="month")  # "month" or "year"
    stripe_price_id = Column(String, nullable=False)
    stripe_product_id = Column(String, nullable=True)
    description = Column(String, default="")
    is_active = Column(Boolean, default=True)
    memberships = relationship("Membership", back_populates="tier")


class Membership(_LowercaseEmail, Base):
    __tablename__ = "memberships"
    id = Column(Integer, primary_key=True)
    tier_id = Column(Integer, ForeignKey("membership_tiers.id"), nullable=False)
    code = Column(String, unique=True, nullable=False, index=True)
    email = Column(String, nullable=False)
    name = Column(String, default="")
    stripe_customer_id = Column(String, nullable=True, index=True)
    stripe_subscription_id = Column(String, nullable=True, unique=True)
    stripe_session_id = Column(String, nullable=True, unique=True)
    status = Column(String, default="incomplete")  # active, past_due, canceled, incomplete
    current_period_end = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    tier = relationship("MembershipTier", back_populates="memberships")


class CryptoOrder(_LowercaseEmail, Base):
    __tablename__ = "crypto_orders"
    id = Column(Integer, primary_key=True)
    order_id = Column(String, unique=True, nullable=False, index=True)
    kind = Column(String, nullable=False)  # "ticket" or "membership"
    event_id = Column(Integer, ForeignKey("events.id"), nullable=True)
    tier_id = Column(Integer, nullable=False)  # ticket_tiers.id or membership_tiers.id depending on kind
    email = Column(String, nullable=False)
    name = Column(String, default="")
    amount_cents = Column(Integer, default=0)
    nowpayments_payment_id = Column(String, nullable=True, index=True)
    status = Column(String, default="pending")  # pending, finished, failed
    result_code = Column(String, nullable=True)  # ticket/membership code, set once payment finishes
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class Ticket(_LowercaseEmail, Base):
    __tablename__ = "tickets"
    id = Column(Integer, primary_key=True)
    event_id = Column(Integer, ForeignKey("events.id"), nullable=False)
    tier_id = Column(Integer, ForeignKey("ticket_tiers.id"), nullable=False)
    code = Column(String, unique=True, nullable=False, index=True)
    email = Column(String, nullable=False)
    name = Column(String, default="")
    stripe_session_id = Column(String, nullable=True, unique=True)
    amount_paid_cents = Column(Integer, default=0)
    used_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    tier = relationship("TicketTier", back_populates="tickets")


class GateEntry(Base):
    """One row per page load the ticket gate let through (routes/gate.py). Before this a
    ticket holder's arrival was recorded nowhere: `tickets.used_at` belongs to the door
    scanner, which refuses a ticket once it is set, so "did they show up?" meant lining up
    back logs with gate 200s by timestamp. `manage.py entries <event-id>` reads it back."""
    __tablename__ = "gate_entries"
    id = Column(Integer, primary_key=True)
    code = Column(String, nullable=False, index=True)
    kind = Column(String, nullable=False)  # "ticket" or "membership"
    event_id = Column(Integer, ForeignKey("events.id"), nullable=True, index=True)  # tickets only
    path = Column(String, default="")  # page they opened, query dropped: it can carry a login JWT
    user_agent = Column(String, default="")
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class LoginToken(Base):
    __tablename__ = "login_tokens"
    id = Column(Integer, primary_key=True)
    email = Column(String, nullable=False, index=True)
    token_hash = Column(String, unique=True, nullable=False, index=True)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)


class SurveyResponse(Base):
    """Box-office research survey (frontend/survey.html). Answers are one JSON blob
    rather than a column per question: the questionnaire is expected to change between
    rounds, and a migration per edited question isn't worth it — `manage.py
    export-survey` flattens the blobs back into a CSV. Deliberately anonymous: no
    email, no IP, nothing joinable back to a ticket buyer."""
    __tablename__ = "survey_responses"
    id = Column(Integer, primary_key=True)
    answers = Column(JSON, nullable=False)
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))


class AuthCode(Base):
    """OIDC authorization code (see routes/oidc.py). Single-use, 60s TTL, stored
    hashed, and bound to the client + redirect_uri + PKCE challenge it was minted
    for — reuse or a mismatched binding is treated as an attack, not an error."""
    __tablename__ = "auth_codes"
    id = Column(Integer, primary_key=True)
    code_hash = Column(String, unique=True, nullable=False, index=True)
    email = Column(String, nullable=False)
    client_id = Column(String, nullable=False)
    redirect_uri = Column(String, nullable=False)
    code_challenge = Column(String, nullable=False)  # PKCE S256 challenge
    created_at = Column(DateTime, default=lambda: datetime.now(timezone.utc))
    expires_at = Column(DateTime, nullable=False)
    used_at = Column(DateTime, nullable=True)
