"""Send the magic-link email through any provider's SMTP submission port (587 STARTTLS or 465 TLS)."""
from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage

from .settings import Env


def send(env: Env, to: str, subject: str, body: str) -> None:
    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = env.smtp_from, to, subject
    msg.set_content(body)
    ctx = ssl.create_default_context()
    if env.smtp_port == 465:
        with smtplib.SMTP_SSL(env.smtp_host, 465, context=ctx, timeout=20) as s:
            s.login(env.smtp_user, env.smtp_password)
            s.send_message(msg)
    else:
        with smtplib.SMTP(env.smtp_host, env.smtp_port, timeout=20) as s:
            s.starttls(context=ctx)
            s.login(env.smtp_user, env.smtp_password)
            s.send_message(msg)
