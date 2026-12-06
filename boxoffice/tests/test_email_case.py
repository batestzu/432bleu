"""Login lowercases the email; checkout stored it as typed, and phone keyboards
capitalise the first letter. Code review 2026-11-16, finding 7."""
import pytest
from sqlalchemy import text

from app.models import Ticket
from tests.conftest import login, make_event, make_tier


@pytest.fixture(autouse=True)
def no_mail(monkeypatch):
    import app.routes.tickets as tickets
    monkeypatch.setattr(tickets, "send_ticket_email", lambda **kw: None)


def test_free_ticket_typed_with_capitals_is_found_by_login(client, db):
    tier = make_tier(db, make_event(db), name="FREE", price_cents=0, capacity=10)
    res = client.post("/api/tickets/free", json={
        "event_id": tier.event_id, "tier_id": tier.id, "email": "Fan@Example.COM", "name": "Fan"})
    assert res.status_code == 200
    assert db.query(Ticket).one().email == "fan@example.com"

    login(client, "fan@example.com")
    me = client.get("/api/auth/me").json()
    assert me["has_access"] is True and me["access_kind"] == "ticket"


def legacy_ticket(db, email):
    """A row written before emails were lowercased (bypasses the model)."""
    tier = make_tier(db, make_event(db))
    db.execute(text("INSERT INTO tickets (event_id, tier_id, code, email, name, amount_paid_cents, created_at) "
                    "VALUES (:e, :t, 'LEGACY01', :m, 'Old Fan', 0, CURRENT_TIMESTAMP)"),
               {"e": tier.event_id, "t": tier.id, "m": email})
    db.commit()


def test_older_capitalised_rows_still_work(client, db):
    legacy_ticket(db, "Old.Fan@Example.com")
    login(client, "old.fan@example.com")
    assert client.get("/api/auth/me").json()["has_access"] is True
    assert len(client.get("/api/auth/export").json()["tickets"]) == 1


def test_delete_my_data_reaches_capitalised_rows(client, db):
    legacy_ticket(db, "Old.Fan@Example.com")
    login(client, "old.fan@example.com")
    assert client.post("/api/auth/delete-account").status_code == 200
    db.expire_all()
    assert db.query(Ticket).one().email == "deleted@anonymized.invalid"


def test_manage_list_tickets_ignores_case(db, capsys):
    import manage
    legacy_ticket(db, "Old.Fan@Example.com")
    manage.list_tickets("OLD.FAN@example.com")
    assert "LEGACY01" in capsys.readouterr().out
