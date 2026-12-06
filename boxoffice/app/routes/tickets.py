import logging
import os
from datetime import datetime, timedelta, timezone
import stripe
from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, EmailStr
from sqlalchemy import func
from sqlalchemy.orm import Session
from ..database import get_db
from ..limiter import limiter
from ..models import Event, TicketTier, Ticket, normalize_email
from ..venue_time import VENUE_TZ
from .gate import TICKET_VALID_HOURS_AFTER_EVENT
from ..code_gen import unique_code
from ..email_client import send_ticket_email
from ..cookies import set_pass_cookie

router = APIRouter()
logger = logging.getLogger("boxoffice")
stripe.api_key = os.getenv("STRIPE_SECRET_KEY", "")
DOMAIN = os.getenv("BOXOFFICE_DOMAIN", "https://432bleu.com")


def _require_on_sale(event):
    """Refuse a sale for a deactivated show, or one whose tickets would already be
    dead at the door. Sales DURING a show are normal (most tickets are bought after
    doors), so the cut-off is when a ticket would stop working, not the start."""
    if event is None or not event.is_active:
        raise HTTPException(status_code=404, detail="This show isn't on sale")
    ends = event.date.replace(tzinfo=VENUE_TZ) + timedelta(hours=TICKET_VALID_HOURS_AFTER_EVENT)
    if datetime.now(timezone.utc) >= ends:
        raise HTTPException(status_code=400, detail="This show has ended")


class FreeTicketRequest(BaseModel):
    event_id: int
    tier_id: int
    email: EmailStr
    name: str


class CheckoutRequest(BaseModel):
    event_id: int
    tier_id: int
    email: EmailStr
    name: str
    amount_cents: int  # fixed for VIP/MG, user-supplied for PWYC


@router.post("/tickets/free")
@limiter.limit("5/minute")
def claim_free_ticket(request: Request, req: FreeTicketRequest, response: Response, db: Session = Depends(get_db)):
    tier = db.query(TicketTier).filter(
        TicketTier.id == req.tier_id,
        TicketTier.event_id == req.event_id,
    ).with_for_update().first()
    if not tier:
        raise HTTPException(status_code=404, detail="Tier not found")
    if tier.name == "PWYC":
        raise HTTPException(status_code=400, detail="Pay What You Can requires a minimum $2 payment")
    if tier.price_cents > 0:
        raise HTTPException(status_code=400, detail="This tier requires payment")
    event = db.query(Event).filter(Event.id == req.event_id).first()
    _require_on_sale(event)
    if tier.capacity is not None and tier.sold >= tier.capacity:
        raise HTTPException(status_code=400, detail="Sold out")
    # One free ticket per email per show. Without it a 10-seat free tier could be
    # emptied in minutes from one address, and every claim mails our ticket email to
    # whatever was typed (code review 2026-11-16, finding 11). Deliberately no code in
    # the answer: handing back an existing code would give anyone a stranger's ticket.
    already = db.query(Ticket).filter(
        Ticket.event_id == req.event_id,
        Ticket.amount_paid_cents == 0,
        func.lower(Ticket.email) == normalize_email(req.email),
    ).first()
    if already:
        raise HTTPException(status_code=409, detail="This email already has a free ticket for this show. "
                                                    "Check your inbox (and spam) for the code.")

    code = unique_code(db, Ticket)

    ticket = Ticket(
        event_id=req.event_id,
        tier_id=req.tier_id,
        code=code,
        email=req.email,
        name=req.name,
        amount_paid_cents=0,
    )
    db.add(ticket)
    tier.sold += 1
    db.commit()

    try:
        send_ticket_email(
            to_email=req.email,
            name=req.name,
            event_name=event.name,
            event_date=event.date.strftime("%B %d, %Y"),
            tier_label=tier.label,
            code=code,
        )
    except Exception:
        # ticket is created; email failure is non-fatal
        logger.exception("Free ticket email failed for %s (ticket %s)", req.email, code)

    set_pass_cookie(response, code)
    return {"success": True}


@router.post("/checkout")
@limiter.limit("10/minute")
def create_checkout(request: Request, req: CheckoutRequest, db: Session = Depends(get_db)):
    tier = db.query(TicketTier).filter(
        TicketTier.id == req.tier_id,
        TicketTier.event_id == req.event_id,
    ).first()
    if not tier:
        raise HTTPException(status_code=404, detail="Tier not found")
    event = db.query(Event).filter(Event.id == req.event_id).first()
    _require_on_sale(event)
    if tier.capacity is not None and tier.sold >= tier.capacity:
        raise HTTPException(status_code=400, detail="Sold out")

    amount = req.amount_cents if tier.name == "PWYC" else tier.price_cents
    if amount < 200:
        raise HTTPException(status_code=400, detail="Minimum payment is $2.00")

    session = stripe.checkout.Session.create(
        payment_method_types=["card"],
        line_items=[{
            "price_data": {
                "currency": "usd",
                "product_data": {
                    "name": f"{tier.label} — {event.name}",
                    "description": tier.description or "",
                },
                "unit_amount": amount,
            },
            "quantity": 1,
        }],
        mode="payment",
        customer_email=req.email,
        metadata={
            "event_id": str(req.event_id),
            "tier_id": str(req.tier_id),
            "name": req.name,
            "email": req.email,
        },
        success_url=f"{DOMAIN}/success?session_id={{CHECKOUT_SESSION_ID}}",
        cancel_url=f"{DOMAIN}/events/{req.event_id}",
    )

    return {"checkout_url": session.url}


@router.get("/tickets/by-session")
@limiter.limit("20/minute")
def ticket_by_session(request: Request, session_id: str, response: Response, db: Session = Depends(get_db)):
    ticket = db.query(Ticket).filter(Ticket.stripe_session_id == session_id).first()
    if not ticket:
        return {"ready": False}
    set_pass_cookie(response, ticket.code)
    return {"ready": True}
