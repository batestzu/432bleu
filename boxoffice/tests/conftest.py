"""Shared fixtures. The app reads its settings at import time, so the environment
is set before anything from `app` is imported."""
import os
import tempfile

_DB = os.path.join(tempfile.mkdtemp(), "boxoffice-test.db")
os.environ["DATABASE_URL"] = f"sqlite:///{_DB}"
os.environ["SESSION_SECRET_KEY"] = "test-only-not-a-secret"
os.environ.setdefault("STRIPE_SECRET_KEY", "sk_test_dummy")
os.environ.setdefault("SENDGRID_API_KEY", "")

from datetime import datetime, timedelta, timezone  # noqa: E402

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.database import Base, SessionLocal, engine  # noqa: E402
from app.limiter import limiter  # noqa: E402
from app.main import app  # noqa: E402
from app.models import Event, Membership, MembershipTier, Ticket, TicketTier  # noqa: E402
from app.session import _serializer  # noqa: E402


@pytest.fixture(autouse=True)
def fresh_db():
    Base.metadata.drop_all(bind=engine)
    Base.metadata.create_all(bind=engine)
    yield


@pytest.fixture(autouse=True)
def no_rate_limits():
    """Limits are keyed on the client address, and every test request comes from
    the same one; tests that check a limit turn it back on themselves."""
    limiter.enabled = False
    limiter.reset()
    yield
    limiter.enabled = True


@pytest.fixture
def db():
    session = SessionLocal()
    yield session
    session.close()


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def login(client, email):
    """Give the client a bleu_session for `email`, as a magic link would."""
    client.cookies.set("bleu_session", _serializer.dumps({"email": email}))


def make_event(db, *, starts_in=timedelta(days=7), **kw):
    """An active event starting `starts_in` from now, in venue-local naive time."""
    from app.venue_time import VENUE_TZ
    start = (datetime.now(timezone.utc) + starts_in).astimezone(VENUE_TZ).replace(tzinfo=None)
    event = Event(name=kw.pop("name", "Test Show"), date=start, is_active=kw.pop("is_active", True), **kw)
    db.add(event)
    db.commit()
    return event


def make_tier(db, event, *, name="GA", price_cents=500, capacity=None, sold=0):
    tier = TicketTier(event_id=event.id, name=name, label=name, price_cents=price_cents,
                      capacity=capacity, sold=sold)
    db.add(tier)
    db.commit()
    return tier


def make_ticket(db, tier, *, code="TICKET01", email="fan@example.com"):
    ticket = Ticket(event_id=tier.event_id, tier_id=tier.id, code=code, email=email)
    db.add(ticket)
    db.commit()
    return ticket


def make_membership(db, *, code="MEMBER01", email="member@example.com", status="active",
                    stripe_customer_id="cus_test", stripe_subscription_id="sub_test",
                    current_period_end=None):
    tier = db.query(MembershipTier).first()
    if tier is None:
        tier = MembershipTier(name="season", label="Season Pass", price_cents=1000,
                              stripe_price_id="price_test")
        db.add(tier)
        db.commit()
    m = Membership(tier_id=tier.id, code=code, email=email, status=status,
                   stripe_customer_id=stripe_customer_id,
                   stripe_subscription_id=stripe_subscription_id,
                   current_period_end=current_period_end)
    db.add(m)
    db.commit()
    return m
