"""Free claims and checkouts. Code review 2026-11-16, finding 11: a free tier could
be emptied with made-up addresses, and cancelled or past shows still sold."""
from datetime import timedelta

import pytest

import app.routes.tickets as tickets
from app.models import Ticket
from tests.conftest import make_event, make_tier


@pytest.fixture(autouse=True)
def no_mail(monkeypatch):
    monkeypatch.setattr(tickets, "send_ticket_email", lambda **kw: None)


@pytest.fixture
def stripe_sessions(monkeypatch):
    import stripe
    made = []
    monkeypatch.setattr(stripe.checkout.Session, "create",
                        lambda **kw: made.append(kw) or type("S", (), {"url": "https://pay.test/x"})())
    return made


def claim(client, tier, email="fan@example.com"):
    return client.post("/api/tickets/free", json={
        "event_id": tier.event_id, "tier_id": tier.id, "email": email, "name": "Fan"})


def test_one_free_ticket_per_email_per_show(client, db):
    tier = make_tier(db, make_event(db), name="FREE", price_cents=0, capacity=10)
    assert claim(client, tier).status_code == 200
    second = claim(client, tier, email="FAN@example.com")
    assert second.status_code == 409
    assert "already has a free ticket" in second.json()["detail"]
    assert "code" not in second.json()
    assert db.query(Ticket).count() == 1


def test_the_same_email_can_claim_for_another_show(client, db):
    assert claim(client, make_tier(db, make_event(db), name="FREE", price_cents=0)).status_code == 200
    other = make_event(db, name="Next Week", starts_in=timedelta(days=14))
    assert claim(client, make_tier(db, other, name="FREE", price_cents=0)).status_code == 200


def test_claims_during_the_show_still_work(client, db):
    tier = make_tier(db, make_event(db, starts_in=timedelta(hours=-1)), name="FREE", price_cents=0)
    assert claim(client, tier).status_code == 200


def test_no_claims_after_tickets_would_be_dead(client, db):
    tier = make_tier(db, make_event(db, starts_in=timedelta(hours=-5)), name="FREE", price_cents=0)
    res = claim(client, tier)
    assert res.status_code == 400 and res.json()["detail"] == "This show has ended"


def test_no_claims_for_a_deactivated_show(client, db):
    tier = make_tier(db, make_event(db, is_active=False), name="FREE", price_cents=0)
    assert claim(client, tier).status_code == 404


def test_checkout_refuses_a_deactivated_show(client, db, stripe_sessions):
    tier = make_tier(db, make_event(db, is_active=False), name="VIP", price_cents=2000)
    res = client.post("/api/checkout", json={"event_id": tier.event_id, "tier_id": tier.id,
                                             "email": "a@example.com", "name": "A", "amount_cents": 0})
    assert res.status_code == 404
    assert stripe_sessions == []


def test_checkout_still_works_for_a_live_show(client, db, stripe_sessions):
    tier = make_tier(db, make_event(db), name="VIP", price_cents=2000)
    res = client.post("/api/checkout", json={"event_id": tier.event_id, "tier_id": tier.id,
                                             "email": "a@example.com", "name": "A", "amount_cents": 0})
    assert res.status_code == 200 and len(stripe_sessions) == 1


def test_free_claims_are_rate_limited_per_visitor(client, db):
    from app.limiter import limiter
    limiter.enabled = True
    tier = make_tier(db, make_event(db), name="FREE", price_cents=0, capacity=100)
    codes = [claim(client, tier, email=f"made-up-{i}@example.com").status_code for i in range(6)]
    assert codes == [200] * 5 + [429]


def test_crypto_checkout_refuses_a_deactivated_show(client, db, monkeypatch):
    import app.routes.crypto as crypto
    monkeypatch.setattr(crypto, "NOWPAYMENTS_API_KEY", "test")
    tier = make_tier(db, make_event(db, is_active=False), name="VIP", price_cents=2000)
    res = client.post("/api/checkout/crypto", json={"event_id": tier.event_id, "tier_id": tier.id,
                                                    "email": "a@example.com", "name": "A", "amount_cents": 0})
    assert res.status_code == 404
