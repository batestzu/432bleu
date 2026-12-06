"""A show stored at midnight locks its audience out at 4 AM on show day.
Code review 2026-11-16, finding 5."""
from datetime import datetime

import manage
from app.models import Event


def test_create_event_refuses_a_date_without_a_time(db, capsys):
    manage.create_event("No Time", "2027-01-20")
    assert "Refusing" in capsys.readouterr().out
    assert db.query(Event).count() == 0


def test_create_event_with_a_time(db):
    manage.create_event("Timed", "2027-01-20 16:00", "", "2027-01-20 15:30")
    e = db.query(Event).one()
    assert e.date == datetime(2027, 1, 20, 16, 0)
    assert e.doors_time == datetime(2027, 1, 20, 15, 30)


def test_set_date_keeps_show_and_doors_clock_times(db, capsys):
    manage.create_event("Moving", "2027-01-20 21:00", "", "2027-01-20 20:30")
    event_id = db.query(Event).one().id
    manage.set_event_date(event_id, "2027-02-03")
    db.expire_all()
    e = db.get(Event, event_id)
    assert e.date == datetime(2027, 2, 3, 21, 0)
    assert e.doors_time == datetime(2027, 2, 3, 20, 30)


def test_set_date_keeps_doors_that_open_the_day_before(db):
    manage.create_event("Late", "2027-01-20 00:15", "", "2027-01-19 23:45")
    event_id = db.query(Event).one().id
    manage.set_event_date(event_id, "2027-03-10")
    db.expire_all()
    e = db.get(Event, event_id)
    assert e.date == datetime(2027, 3, 10, 0, 15)
    assert e.doors_time == datetime(2027, 3, 9, 23, 45)


def test_set_date_refuses_a_time(db, capsys):
    manage.create_event("Moving", "2027-01-20 21:00")
    event_id = db.query(Event).one().id
    manage.set_event_date(event_id, "2027-02-03 18:00")
    assert "Refusing" in capsys.readouterr().out
    db.expire_all()
    assert db.get(Event, event_id).date == datetime(2027, 1, 20, 21, 0)


def test_list_events_flags_a_midnight_show(db, capsys):
    db.add(Event(name="Midnight", date=datetime(2027, 1, 20)))
    db.commit()
    manage.list_events()
    assert "MIDNIGHT" in capsys.readouterr().out
