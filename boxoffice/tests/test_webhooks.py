"""Payment webhooks. Code review 2026-11-16, finding 8: they ran on the event
loop, so one waiting on SendGrid froze the whole box office, gate checks too."""
import json
import threading

import pytest
import stripe

import app.routes.webhooks as webhooks
from app.models import Ticket, TicketTier
from tests.conftest import make_event, make_tier


@pytest.fixture
def unsigned_stripe(monkeypatch):
    monkeypatch.setattr(stripe.Webhook, "construct_event", lambda payload, sig, secret: json.loads(payload))


def checkout_completed(tier, session_id="cs_test_1", email="Buyer@Example.com"):
    return {"type": "checkout.session.completed", "data": {"object": {
        "id": session_id, "mode": "payment", "amount_total": 500,
        "metadata": {"event_id": str(tier.event_id), "tier_id": str(tier.id),
                     "name": "Buyer", "email": email}}}}


def test_paid_checkout_issues_one_ticket_even_if_delivered_twice(client, db, unsigned_stripe, monkeypatch):
    sent = []
    monkeypatch.setattr(webhooks, "send_ticket_email", lambda **kw: sent.append(kw))
    tier = make_tier(db, make_event(db))
    body = json.dumps(checkout_completed(tier))
    assert client.post("/api/webhooks/stripe", content=body).status_code == 200
    assert client.post("/api/webhooks/stripe", content=body).status_code == 200
    db.expire_all()
    assert db.query(Ticket).count() == 1
    assert db.query(Ticket).one().email == "buyer@example.com"
    assert db.get(TicketTier, tier.id).sold == 1
    assert len(sent) == 1


def test_bad_signature_is_refused(client):
    res = client.post("/api/webhooks/stripe", content=b"{}", headers={"stripe-signature": "nope"})
    assert res.status_code == 400


def test_a_webhook_waiting_on_email_does_not_freeze_the_box_office(client, db, unsigned_stripe, monkeypatch):
    in_email, release = threading.Event(), threading.Event()

    def slow_email(**kw):
        in_email.set()
        release.wait(15)

    monkeypatch.setattr(webhooks, "send_ticket_email", slow_email)
    tier = make_tier(db, make_event(db))
    hook = threading.Thread(target=lambda: client.post(
        "/api/webhooks/stripe", content=json.dumps(checkout_completed(tier))))
    hook.start()
    try:
        assert in_email.wait(5), "webhook never reached the email step"
        other = {}
        visitor = threading.Thread(target=lambda: other.setdefault(
            "status", client.get("/api/gate/check", follow_redirects=False).status_code))
        visitor.start()
        visitor.join(3)
        assert other.get("status") == 302, "the box office stopped answering while a webhook waited on email"
    finally:
        release.set()
        hook.join(15)


def test_sendgrid_sends_carry_a_timeout(monkeypatch):
    import app.email_client as email_client
    seen = {}

    class FakeClient:
        def __init__(self, key):
            self.client = type("C", (), {"timeout": None})()

        def send(self, message):
            seen["timeout"] = self.client.timeout

    monkeypatch.setattr(email_client, "SendGridAPIClient", FakeClient)
    email_client.send_login_email(to_email="a@example.com", link="https://x.test/l")
    assert seen["timeout"] == email_client.SENDGRID_TIMEOUT_SECONDS
