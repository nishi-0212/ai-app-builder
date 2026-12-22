"""Sends the app's own emails (confirm your email, reset your password) through Brevo's API.

Brevo's free plan allows 300 emails a day. The API key stays on the server and is never logged.
"""

from __future__ import annotations

import logging
from html import escape

import httpx

from app.core.config import Settings
from app.core.logging import redact

logger = logging.getLogger(__name__)


class EmailError(Exception):
    pass


class EmailSender:
    def __init__(self, settings: Settings, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self.settings = settings
        self._transport = transport

    @property
    def enabled(self) -> bool:
        return self.settings.email_enabled

    async def send(self, to: str, subject: str, text: str, html: str) -> None:
        key = self.settings.brevo_api_key
        if not self.enabled or key is None:
            raise EmailError("Email is not set up on this copy of the app")
        payload = {
            "sender": {"name": self.settings.email_from_name, "email": self.settings.email_from_address.strip()},
            "to": [{"email": to}],
            "subject": subject,
            "textContent": text,
            "htmlContent": html,
        }
        headers = {"api-key": key.get_secret_value(), "accept": "application/json"}
        try:
            async with httpx.AsyncClient(timeout=20, transport=self._transport) as client:
                response = await client.post(self.settings.brevo_api_url, json=payload, headers=headers)
        except httpx.HTTPError as exc:
            raise EmailError(f"could not reach the email service ({type(exc).__name__})") from exc
        if response.status_code >= 300:
            detail = redact(response.text[:300], [key.get_secret_value()])
            logger.warning("Brevo refused an email (HTTP %s): %s", response.status_code, detail)
            raise EmailError(f"the email service refused the email (HTTP {response.status_code})")

    async def send_link(self, to: str, *, subject: str, intro: str, button: str, link: str, outro: str) -> None:
        text = f"{intro}\n\n{button}: {link}\n\n{outro}\n"
        html = (
            '<div style="font-family:system-ui,sans-serif;font-size:15px;line-height:1.5;color:#1f2933">'
            f"<p>{escape(intro)}</p>"
            f'<p><a href="{escape(link)}" style="display:inline-block;background:#F27652;color:#fff;'
            f'padding:10px 18px;border-radius:8px;text-decoration:none;font-weight:600">{escape(button)}</a></p>'
            f'<p style="font-size:13px;color:#52606d">Or open this link: {escape(link)}</p>'
            f'<p style="font-size:13px;color:#52606d">{escape(outro)}</p></div>'
        )
        await self.send(to, subject, text, html)
