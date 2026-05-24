"""
outreach.email_sender — Async SMTP email sender with Jinja2 templating.

Sends HTML emails via aiosmtplib with:
  • Configuration from environment variables
  • Jinja2 template personalisation
  • Delivery tracking via loguru
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

import aiosmtplib
from jinja2 import Environment, FileSystemLoader, BaseLoader
from loguru import logger


# ── Configuration ───────────────────────────────────────────────────
@dataclass
class SmtpConfig:
    """SMTP connection parameters — populated from env vars by default."""
    host: str = ""
    port: int = 587
    username: str = ""
    password: str = ""
    from_name: str = ""
    from_email: str = ""
    use_tls: bool = True

    @classmethod
    def from_env(cls) -> "SmtpConfig":
        """Build config from ``SMTP_*`` environment variables."""
        return cls(
            host=os.getenv("SMTP_HOST", "smtp.gmail.com"),
            port=int(os.getenv("SMTP_PORT", "587")),
            username=os.getenv("SMTP_USER", ""),
            password=os.getenv("SMTP_PASSWORD", ""),
            from_name=os.getenv("SMTP_FROM_NAME", ""),
            from_email=os.getenv("SMTP_FROM_EMAIL", ""),
            use_tls=os.getenv("SMTP_USE_TLS", "true").lower() == "true",
        )


# ── Default HTML template ──────────────────────────────────────────
DEFAULT_HTML_TEMPLATE = """\
<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0" />
  <style>
    body {
      font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif;
      line-height: 1.6;
      color: #333;
      max-width: 600px;
      margin: 0 auto;
      padding: 20px;
    }
    .footer {
      margin-top: 30px;
      padding-top: 15px;
      border-top: 1px solid #eee;
      font-size: 0.85em;
      color: #888;
    }
  </style>
</head>
<body>
  {{ body }}
  <div class="footer">
    <p>Sent by {{ from_name }} &lt;{{ from_email }}&gt;</p>
  </div>
</body>
</html>
"""


class EmailSender:
    """
    Async SMTP email sender.

    Usage::

        sender = EmailSender()  # reads SMTP_* env vars
        ok = await sender.send(
            to="alice@example.com",
            subject="Quick question",
            body="<p>Hi Alice, …</p>",
        )
    """

    def __init__(
        self,
        config: SmtpConfig | None = None,
        template_dir: str | Path | None = None,
    ) -> None:
        self.config = config or SmtpConfig.from_env()

        # Set up Jinja2 environment
        if template_dir and Path(template_dir).is_dir():
            self._jinja_env = Environment(
                loader=FileSystemLoader(str(template_dir)),
                autoescape=True,
            )
        else:
            self._jinja_env = Environment(
                loader=BaseLoader(),
                autoescape=True,
            )

        self._default_template = self._jinja_env.from_string(DEFAULT_HTML_TEMPLATE)

    # ── public API ──────────────────────────────────────────────────
    async def send(
        self,
        to: str,
        subject: str,
        body: str,
        *,
        template_name: str | None = None,
        template_vars: dict[str, Any] | None = None,
    ) -> bool:
        """
        Send an HTML email.

        Args:
            to: Recipient email address.
            subject: Email subject line.
            body: HTML body content (inserted into the template).
            template_name: Optional Jinja2 template file from *template_dir*.
            template_vars: Extra variables passed to the template.

        Returns:
            ``True`` if the message was accepted by the SMTP server.
        """
        html = self._render(body, template_name, template_vars or {})
        message = self._build_message(to, subject, html)

        try:
            logger.info("Sending email to={} subject={!r}", to, subject)
            response = await aiosmtplib.send(
                message,
                hostname=self.config.host,
                port=self.config.port,
                username=self.config.username or None,
                password=self.config.password or None,
                start_tls=self.config.use_tls,
            )
            logger.info(
                "Email delivered to={} response={}",
                to,
                response,
            )
            return True

        except aiosmtplib.SMTPException as exc:
            logger.error("SMTP error sending to={}: {}", to, exc)
            return False
        except Exception as exc:
            logger.error("Unexpected error sending email to={}: {}", to, exc)
            return False

    async def send_templated(
        self,
        to: str,
        subject: str,
        template_name: str,
        variables: dict[str, Any],
    ) -> bool:
        """
        Send an email using a named Jinja2 template.

        The template receives all *variables* plus ``from_name`` and
        ``from_email`` automatically.
        """
        return await self.send(
            to=to,
            subject=subject,
            body="",
            template_name=template_name,
            template_vars=variables,
        )

    # ── private helpers ─────────────────────────────────────────────
    def _render(
        self,
        body: str,
        template_name: str | None,
        extra_vars: dict[str, Any],
    ) -> str:
        """Render the HTML content through Jinja2."""
        base_vars: dict[str, Any] = {
            "body": body,
            "from_name": self.config.from_name,
            "from_email": self.config.from_email,
            **extra_vars,
        }

        if template_name:
            try:
                template = self._jinja_env.get_template(template_name)
                return template.render(**base_vars)
            except Exception as exc:
                logger.warning(
                    "Template '{}' not found, falling back to default: {}",
                    template_name,
                    exc,
                )

        return self._default_template.render(**base_vars)

    @staticmethod
    def _build_message(to: str, subject: str, html_body: str):
        """Build a stdlib ``EmailMessage``."""
        from email.message import EmailMessage

        msg = EmailMessage()
        msg["Subject"] = subject
        msg["To"] = to
        msg.set_content(
            "Your email client doesn't support HTML. "
            "Please view this in a modern client."
        )
        msg.add_alternative(html_body, subtype="html")
        return msg
