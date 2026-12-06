import html
import os
from sendgrid import SendGridAPIClient
from sendgrid.helpers.mail import Mail

SENDGRID_API_KEY = os.getenv("SENDGRID_API_KEY", "")
FROM_EMAIL = os.getenv("FROM_EMAIL", "tickets@432bleu.com")
PLAY_URL = os.getenv("PLAY_URL", "https://play.432bleu.com")

# A send that hangs must not hold a worker forever. python_http_client has no
# timeout by default; 10 s is far beyond SendGrid's normal answer (well under 1 s).
SENDGRID_TIMEOUT_SECONDS = 10


def _send(message) -> None:
    client = SendGridAPIClient(SENDGRID_API_KEY)
    # Read per request by python_http_client (Client._make_request), so setting it
    # after construction takes effect.
    client.client.timeout = SENDGRID_TIMEOUT_SECONDS
    client.send(message)


# Where a ticket/membership holder is actually sent. PLAY_URL is the bare origin;
# the room itself is a map path (.wam, not .tmj) and landing on the origin drops
# people at the default room instead of the concert.
ROOM_URL = os.getenv("ROOM_URL", f"{PLAY_URL.rstrip('/')}/~/concert.wam")


def send_ticket_email(
    to_email: str,
    name: str,
    event_name: str,
    event_date: str,
    tier_label: str,
    code: str,
) -> None:
    safe_name = html.escape(name)
    safe_event = html.escape(event_name)
    safe_date = html.escape(event_date)
    safe_tier = html.escape(tier_label)
    safe_code = html.escape(code)

    body = f"""
    <div style="background:#02060a;color:#e0f7ff;font-family:monospace;padding:40px;max-width:600px;margin:0 auto;border:1px solid #0a2a35;">
        <h1 style="color:#00e5ff;letter-spacing:6px;margin:0 0 4px;">432 BLEU</h1>
        <p style="color:#555;margin:0 0 32px;letter-spacing:2px;font-size:12px;">VIRTUAL VENUE</p>

        <h2 style="color:#e0f7ff;font-weight:normal;">Your ticket is confirmed.</h2>
        <p>Hey {safe_name},</p>
        <p>You're in for <strong style="color:#00e5ff;">{safe_event}</strong>.</p>
        <p style="color:#556;">{safe_date}</p>

        <div style="background:#040d10;border:1px solid #00e5ff;padding:28px;margin:28px 0;text-align:center;border-radius:4px;">
            <p style="color:#556;margin:0 0 10px;font-size:12px;letter-spacing:3px;">{safe_tier.upper()} ACCESS CODE</p>
            <p style="font-size:36px;letter-spacing:10px;color:#00e5ff;margin:0;font-weight:bold;">{safe_code}</p>
        </div>

        <p>Enter this code at the door:</p>
        <p><a href="{ROOM_URL}" style="color:#00e5ff;">{ROOM_URL}</a></p>

        <p style="color:#333;font-size:11px;margin-top:40px;border-top:1px solid #0a2a35;padding-top:16px;">
            Single-use code. Do not share. See you in there.
        </p>
    </div>
    """

    message = Mail(
        from_email=FROM_EMAIL,
        to_emails=to_email,
        subject=f"Your ticket — {safe_event} | 432 BLEU",
        html_content=body,
    )
    _send(message)


def send_membership_email(
    to_email: str,
    name: str,
    tier_label: str,
    code: str,
) -> None:
    safe_name = html.escape(name)
    safe_tier = html.escape(tier_label)
    safe_code = html.escape(code)

    body = f"""
    <div style="background:#02060a;color:#e0f7ff;font-family:monospace;padding:40px;max-width:600px;margin:0 auto;border:1px solid #0a2a35;">
        <h1 style="color:#00e5ff;letter-spacing:6px;margin:0 0 4px;">432 BLEU</h1>
        <p style="color:#555;margin:0 0 32px;letter-spacing:2px;font-size:12px;">VIRTUAL VENUE</p>

        <h2 style="color:#e0f7ff;font-weight:normal;">Your membership is active.</h2>
        <p>Hey {safe_name},</p>
        <p>You're a <strong style="color:#00e5ff;">{safe_tier}</strong> member.</p>

        <div style="background:#040d10;border:1px solid #00e5ff;padding:28px;margin:28px 0;text-align:center;border-radius:4px;">
            <p style="color:#556;margin:0 0 10px;font-size:12px;letter-spacing:3px;">MEMBER ACCESS CODE</p>
            <p style="font-size:36px;letter-spacing:10px;color:#00e5ff;margin:0;font-weight:bold;">{safe_code}</p>
        </div>

        <p>This code gets you into every show while your membership is active:</p>
        <p><a href="{ROOM_URL}" style="color:#00e5ff;">{ROOM_URL}</a></p>

        <p style="color:#333;font-size:11px;margin-top:40px;border-top:1px solid #0a2a35;padding-top:16px;">
            Your card will be billed automatically each period. Manage or cancel anytime from the
            box office site.
        </p>
    </div>
    """

    message = Mail(
        from_email=FROM_EMAIL,
        to_emails=to_email,
        subject=f"Your membership — 432 BLEU",
        html_content=body,
    )
    _send(message)


def send_login_email(to_email: str, link: str) -> None:
    safe_link = html.escape(link)

    body = f"""
    <div style="background:#02060a;color:#e0f7ff;font-family:monospace;padding:40px;max-width:600px;margin:0 auto;border:1px solid #0a2a35;">
        <h1 style="color:#00e5ff;letter-spacing:6px;margin:0 0 4px;">432 BLEU</h1>
        <p style="color:#555;margin:0 0 32px;letter-spacing:2px;font-size:12px;">VIRTUAL VENUE</p>

        <h2 style="color:#e0f7ff;font-weight:normal;">Log in to your account.</h2>
        <p>Click the button below to log in. This link works once and expires in 15 minutes.</p>

        <div style="text-align:center;margin:28px 0;">
            <a href="{safe_link}" style="display:inline-block;background:#00e5ff;color:#02060a;
                padding:16px 32px;text-decoration:none;font-weight:bold;letter-spacing:2px;
                border-radius:4px;">LOG IN</a>
        </div>

        <p style="color:#556;font-size:12px;">If you didn't request this, you can safely ignore this email.</p>

        <p style="color:#333;font-size:11px;margin-top:40px;border-top:1px solid #0a2a35;padding-top:16px;">
            This link works once and expires in 15 minutes.
        </p>
    </div>
    """

    message = Mail(
        from_email=FROM_EMAIL,
        to_emails=to_email,
        subject="Your login link — 432 BLEU",
        html_content=body,
    )
    _send(message)
