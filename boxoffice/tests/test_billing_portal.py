"""The billing portal shows a member's card, invoices and cancel button, so it
must need the emailed login (bleu_session), never just the access code
(bleu_pass). Code review 2026-11-16, finding 3."""
import pytest

from tests.conftest import login, make_membership


@pytest.fixture
def portal_calls(monkeypatch):
    import stripe
    calls = []

    def fake_create(**kw):
        calls.append(kw)
        return type("S", (), {"url": "https://billing.stripe.test/session"})()

    monkeypatch.setattr(stripe.billing_portal.Session, "create", fake_create)
    return calls


def test_access_code_alone_does_not_open_the_portal(client, db, portal_calls):
    make_membership(db, code="MEMBER01")
    client.cookies.set("bleu_pass", "MEMBER01")
    assert client.post("/api/membership/portal").status_code == 401
    assert portal_calls == []


def test_logged_in_member_gets_their_own_portal(client, db, portal_calls):
    make_membership(db, email="member@example.com", stripe_customer_id="cus_member")
    login(client, "member@example.com")
    res = client.post("/api/membership/portal")
    assert res.status_code == 200
    assert res.json()["portal_url"] == "https://billing.stripe.test/session"
    assert portal_calls[0]["customer"] == "cus_member"


def test_someone_elses_code_in_the_cookie_does_not_matter(client, db, portal_calls):
    make_membership(db, code="VICTIM01", email="victim@example.com", stripe_customer_id="cus_victim")
    login(client, "attacker@example.com")
    client.cookies.set("bleu_pass", "VICTIM01")
    assert client.post("/api/membership/portal").status_code == 404
    assert portal_calls == []


def test_email_typed_with_capitals_at_checkout_still_matches(client, db, portal_calls):
    # Login lowercases the email; older rows hold whatever the buyer typed.
    make_membership(db, email="Member@Example.com", stripe_customer_id="cus_caps")
    login(client, "member@example.com")
    assert client.post("/api/membership/portal").status_code == 200
    assert portal_calls[0]["customer"] == "cus_caps"


def test_account_page_is_told_whether_to_show_manage_subscription(client, db):
    make_membership(db, email="member@example.com")
    login(client, "member@example.com")
    assert client.get("/api/auth/me").json()["has_billing"] is True
    login(client, "fan@example.com")
    assert client.get("/api/auth/me").json()["has_billing"] is False
