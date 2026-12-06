"""Who the door lets in: tickets around show time, and memberships (code review
2026-11-16, finding 6: comp memberships never expired)."""
from datetime import datetime, timedelta, timezone

from app.models import GateEntry
from app.routes.gate import find_access_code
from tests.conftest import make_event, make_membership, make_ticket, make_tier

UTC = timezone.utc


def naive_utc(delta):
    return (datetime.now(UTC) + delta).replace(tzinfo=None)


def gate(client, code):
    client.cookies.set("bleu_pass", code)
    return client.get("/api/gate/check", follow_redirects=False).status_code


def test_no_cookie_is_sent_to_enter(client):
    res = client.get("/api/gate/check", follow_redirects=False)
    assert res.status_code == 302 and res.headers["location"].endswith("/enter")


def test_ticket_admits_and_is_logged(client, db):
    make_ticket(db, make_tier(db, make_event(db)), code="TICKET01")
    assert gate(client, "TICKET01") == 200
    assert db.query(GateEntry).count() == 1


def test_ticket_stops_four_hours_after_the_show(client, db):
    still = make_event(db, starts_in=timedelta(hours=-3, minutes=-50))
    over = make_event(db, starts_in=timedelta(hours=-4, minutes=-10))
    make_ticket(db, make_tier(db, still), code="STILLIN1")
    make_ticket(db, make_tier(db, over), code="TOOLATE1")
    assert gate(client, "STILLIN1") == 200
    assert gate(client, "TOOLATE1") == 302


def test_comp_membership_admits_until_its_end_date(client, db):
    make_membership(db, code="COMPLIVE", stripe_subscription_id=None,
                    current_period_end=naive_utc(timedelta(days=30)))
    assert gate(client, "COMPLIVE") == 200


def test_comp_membership_stops_after_its_end_date(client, db):
    make_membership(db, code="COMPDEAD", email="comp@example.com", stripe_subscription_id=None,
                    current_period_end=naive_utc(timedelta(minutes=-1)))
    assert gate(client, "COMPDEAD") == 302
    # ...and a login can't turn it back into a room pass either.
    assert find_access_code(db, "comp@example.com") == (None, None)


def test_stripe_membership_is_governed_by_its_status_not_the_date(client, db):
    # Stripe's webhook keeps status current; the stored period end can lag a renewal.
    make_membership(db, code="STRIPE01", stripe_subscription_id="sub_1",
                    current_period_end=naive_utc(timedelta(days=-1)))
    make_membership(db, code="STRIPE02", email="b@example.com", status="canceled",
                    stripe_subscription_id="sub_2")
    assert gate(client, "STRIPE01") == 200
    assert gate(client, "STRIPE02") == 302


def test_login_skips_an_expired_comp_for_a_live_one(db):
    make_membership(db, code="OLDCOMP1", email="m@example.com", stripe_subscription_id=None,
                    current_period_end=naive_utc(timedelta(days=-1)))
    make_membership(db, code="NEWCOMP1", email="m@example.com", stripe_subscription_id=None,
                    current_period_end=naive_utc(timedelta(days=300)))
    assert find_access_code(db, "m@example.com") == ("NEWCOMP1", "membership")
