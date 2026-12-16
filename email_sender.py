"""SMTP email sender with template rendering, dry-run mode, and rate limiting."""

from __future__ import annotations

import logging
import smtplib
import ssl
from dataclasses import dataclass, field
from email.message import EmailMessage
from typing import Any, Callable

from rich.panel import Panel
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
)

from config import Settings
from utils import console, human_delay, safe_first_name

logger = logging.getLogger("c2c_automation")


class _SafeFormatDict(dict):
    """Return '{key}' unchanged if a template placeholder is missing."""

    def __missing__(self, key: str) -> str:
        return "{" + key + "}"


@dataclass
class EmailSummary:
    """Summary statistics from an email outreach batch."""

    total_unique_emails: int = 0
    sent_count: int = 0
    failed_count: int = 0
    dry_run_count: int = 0
    sent_recipients: list[str] = field(default_factory=list)
    failed_recipients: list[dict[str, str]] = field(default_factory=list)
    preview_emails: list[dict[str, str]] = field(default_factory=list)


class EmailSender:
    """Sends personalized outreach emails to extracted recruiter addresses."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @staticmethod
    def build_targets(records: list[dict[str, Any]]) -> list[dict[str, str]]:
        """Flatten and deduplicate recruiter records by email address."""
        targets: list[dict[str, str]] = []
        seen_emails: set[str] = set()

        for rec in records:
            emails = rec.get("emails") or []
            if isinstance(emails, str):
                emails = [e.strip() for e in emails.split(",") if e.strip()]

            recruiter_name = rec.get("recruiter_name") or "Recruiter"
            post_url = rec.get("post_url") or "LinkedIn"
            profile_url = rec.get("profile_url") or ""
            post_snippet = rec.get("post_snippet") or ""

            for raw_email in emails:
                email = raw_email.strip().lower()
                if not email or email in seen_emails:
                    continue
                seen_emails.add(email)
                targets.append(
                    {
                        "email": email,
                        "recruiter_name": recruiter_name,
                        "first_name": safe_first_name(recruiter_name),
                        "post_url": post_url,
                        "profile_url": profile_url,
                        "post_snippet": post_snippet,
                    }
                )
        return targets

    def render_email(self, target: dict[str, str]) -> tuple[str, str]:
        """Render subject and body templates using recruiter context."""
        context = _SafeFormatDict(target)
        subject = self.settings.email_subject.format_map(context)
        body = self.settings.email_body_template.format_map(context)
        return subject, body

    def _build_message(self, to_email: str, subject: str, body: str) -> EmailMessage:
        """Construct a standards-compliant MIME EmailMessage."""
        msg = EmailMessage()
        msg["From"] = self.settings.sender_email
        msg["To"] = to_email
        msg["Subject"] = subject
        msg.set_content(body)
        return msg

    def _open_smtp_connection(self) -> smtplib.SMTP:
        """Connect and authenticate to the configured SMTP server."""
        context = ssl.create_default_context()
        if self.settings.smtp_port == 465:
            server: smtplib.SMTP = smtplib.SMTP_SSL(
                self.settings.smtp_host,
                self.settings.smtp_port,
                context=context,
                timeout=30,
            )
            server.ehlo()
        else:
            server = smtplib.SMTP(
                self.settings.smtp_host, self.settings.smtp_port, timeout=30
            )
            server.ehlo()
            server.starttls(context=context)
            server.ehlo()

        server.login(self.settings.sender_email, self.settings.sender_app_password)
        return server

    def send_batch(
        self,
        records: list[dict[str, Any]],
        dry_run: bool = False,
        status_callback: Callable[[str], None] | None = None,
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> EmailSummary:
        """Send (or dry-run) emails for all unique addresses in extracted records."""
        targets = self.build_targets(records)
        summary = EmailSummary(total_unique_emails=len(targets))

        def notify(msg: str) -> None:
            if status_callback:
                status_callback(msg)

        if not targets:
            logger.warning("No valid recruiter email addresses found to send.")
            notify("No valid recruiter email addresses found in extracted posts.")
            return summary

        if dry_run:
            console.print(
                f"\n[bold cyan]DRY RUN MODE:[/bold cyan] Previewing {len(targets)} "
                "email(s) — no actual emails will be sent.\n"
            )
            for idx, target in enumerate(targets, start=1):
                subject, body = self.render_email(target)
                summary.preview_emails.append(
                    {
                        "to": target["email"],
                        "recruiter_name": target["recruiter_name"],
                        "subject": subject,
                        "body": body,
                    }
                )
                preview = (
                    f"[bold]To:[/bold] {target['email']} ({target['recruiter_name']})\n"
                    f"[bold]Subject:[/bold] {subject}\n"
                    f"{'-' * 50}\n"
                    f"{body}"
                )
                console.print(
                    Panel(
                        preview,
                        title=f"Email Preview [{idx}/{len(targets)}]",
                        border_style="cyan",
                    )
                )
                summary.dry_run_count += 1
                if progress_callback:
                    progress_callback(idx, len(targets))
            return summary

        # Live SMTP sending
        try:
            server = self._open_smtp_connection()
        except smtplib.SMTPAuthenticationError as exc:
            logger.error(
                "SMTP authentication failed for %s. Make sure you are using a valid "
                "Gmail App Password (not your regular password). Details: %s",
                self.settings.sender_email,
                exc,
            )
            summary.failed_count = len(targets)
            summary.failed_recipients = [
                {"email": t["email"], "error": "SMTPAuthenticationError"}
                for t in targets
            ]
            return summary
        except Exception as exc:
            logger.error("Failed to connect to SMTP server: %s", exc)
            summary.failed_count = len(targets)
            summary.failed_recipients = [
                {"email": t["email"], "error": str(exc)} for t in targets
            ]
            return summary

        try:
            with Progress(
                SpinnerColumn(),
                TextColumn("[progress.description]{task.description}"),
                BarColumn(),
                TaskProgressColumn(),
                console=console,
            ) as progress:
                task = progress.add_task(
                    f"Sending emails ({len(targets)} recipients)...",
                    total=len(targets),
                )

                for idx, target in enumerate(targets):
                    to_email = target["email"]
                    subject, body = self.render_email(target)
                    msg = self._build_message(to_email, subject, body)

                    try:
                        server.send_message(msg)
                        summary.sent_count += 1
                        summary.sent_recipients.append(to_email)
                        logger.info("Email sent successfully to %s", to_email)
                    except smtplib.SMTPException as exc:
                        summary.failed_count += 1
                        summary.failed_recipients.append(
                            {"email": to_email, "error": str(exc)}
                        )
                        logger.error("Failed to send email to %s: %s", to_email, exc)

                    progress.advance(task, 1)
                    if progress_callback:
                        progress_callback(idx + 1, len(targets))
                    notify(f"Processed email {idx + 1}/{len(targets)}: {to_email}")

                    # Rate limit between emails (skip after the last email)
                    if idx < len(targets) - 1:
                        delay = human_delay(
                            self.settings.email_delay_min,
                            self.settings.email_delay_max,
                        )
                        logger.debug("Rate-limit pause: %.2fs before next email.", delay)
        finally:
            try:
                server.quit()
            except Exception:
                pass

        return summary
