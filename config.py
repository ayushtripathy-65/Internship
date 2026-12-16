"""Configuration management for the LinkedIn C2C Recruiter Automation project."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"

# Load environment variables from .env if present
load_dotenv(dotenv_path=ENV_PATH)

# Exact search query required by the specification
SEARCH_KEYWORDS = (
    '"Java Developer C2C" OR "Bench" OR "Sales" OR "W2" OR "Full-Time" OR "Hotlist"'
)

DEFAULT_EMAIL_SUBJECT = (
    "Java Developer (C2C / W2) — Available for Immediate Opportunities"
)
DEFAULT_EMAIL_BODY_TEMPLATE = (
    "Hi {first_name},\n\n"
    "I came across your recent LinkedIn post ({post_url}) regarding Java Developer / C2C / W2 opportunities.\n\n"
    "I am Ayush Tripathy, actively available for C2C / W2 / Full-Time Java Developer roles in the United States. "
    "I would be happy to share my updated resume and discuss further.\n\n"
    "Phone: 7894155159\n"
    "LinkedIn: https://www.linkedin.com/in/ayush-tripathy21\n\n"
    "Looking forward to connecting with you.\n\n"
    "Best regards,\n"
    "Ayush Tripathy"
)


def _parse_bool(value: str | None, default: bool = False) -> bool:
    if value is None:
        return default
    return value.strip().lower() in {"1", "true", "yes", "on"}


def _parse_int(value: str | None, default: int) -> int:
    if value is None or not value.strip():
        return default
    try:
        return int(value.strip())
    except ValueError:
        return default


def _unescape_template(text: str) -> str:
    """Convert literal '\\n' sequences from .env into actual newlines."""
    return text.replace("\\r\\n", "\n").replace("\\n", "\n")


@dataclass
class Settings:
    """Application settings loaded from environment variables and CLI overrides."""

    # LinkedIn credentials
    linkedin_email: str = field(
        default_factory=lambda: os.getenv("LINKEDIN_EMAIL", "").strip()
    )
    linkedin_password: str = field(
        default_factory=lambda: os.getenv("LINKEDIN_PASSWORD", "").strip()
    )

    # Email / SMTP credentials
    sender_email: str = field(
        default_factory=lambda: os.getenv("SENDER_EMAIL", "").strip()
    )
    sender_app_password: str = field(
        default_factory=lambda: os.getenv("SENDER_APP_PASSWORD", "").strip()
    )
    smtp_host: str = field(
        default_factory=lambda: os.getenv("SMTP_HOST", "smtp.gmail.com").strip()
    )
    smtp_port: int = field(
        default_factory=lambda: _parse_int(os.getenv("SMTP_PORT"), 587)
    )

    # Email template
    email_subject: str = field(
        default_factory=lambda: os.getenv(
            "EMAIL_SUBJECT", DEFAULT_EMAIL_SUBJECT
        ).strip()
    )
    email_body_template: str = field(
        default_factory=lambda: _unescape_template(
            os.getenv("EMAIL_BODY_TEMPLATE", DEFAULT_EMAIL_BODY_TEMPLATE)
        )
    )

    # Behavior & limits
    headless: bool = field(
        default_factory=lambda: _parse_bool(os.getenv("HEADLESS"), False)
    )
    max_posts: int = field(
        default_factory=lambda: _parse_int(os.getenv("MAX_POSTS"), 50)
    )
    demo_max_posts: int = field(
        default_factory=lambda: _parse_int(os.getenv("DEMO_MAX_POSTS"), 10)
    )
    email_delay_min: int = field(
        default_factory=lambda: _parse_int(os.getenv("EMAIL_DELAY_MIN"), 5)
    )
    email_delay_max: int = field(
        default_factory=lambda: _parse_int(os.getenv("EMAIL_DELAY_MAX"), 12)
    )

    # Paths
    base_dir: Path = BASE_DIR
    output_dir: Path = field(default_factory=lambda: BASE_DIR / "output")
    session_file: Path = field(
        default_factory=lambda: BASE_DIR / "output" / "linkedin_session.json"
    )
    log_file: Path = field(
        default_factory=lambda: BASE_DIR / "output" / "automation.log"
    )

    def __post_init__(self) -> None:
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def validate_linkedin(self) -> list[str]:
        """Return a list of missing/invalid LinkedIn configuration issues."""
        errors: list[str] = []
        has_session = self.session_file.exists()
        if not has_session:
            if (
                not self.linkedin_email
                or self.linkedin_email == "your_linkedin_email@example.com"
            ):
                errors.append(
                    "LINKEDIN_EMAIL is missing or still set to the placeholder value in .env."
                )
            if (
                not self.linkedin_password
                or self.linkedin_password == "your_linkedin_password"
            ):
                errors.append(
                    "LINKEDIN_PASSWORD is missing or still set to the placeholder value in .env."
                )
        return errors

    def validate_email(self) -> list[str]:
        """Return a list of missing/invalid SMTP configuration issues."""
        errors: list[str] = []
        if (
            not self.sender_email
            or self.sender_email == "your_gmail@gmail.com"
        ):
            errors.append(
                "SENDER_EMAIL is missing or still set to the placeholder value in .env."
            )
        if (
            not self.sender_app_password
            or "xxxx" in self.sender_app_password.lower()
        ):
            errors.append(
                "SENDER_APP_PASSWORD is missing or still set to the placeholder value in .env."
            )
        if not self.smtp_host:
            errors.append("SMTP_HOST is empty.")
        if self.smtp_port <= 0:
            errors.append("SMTP_PORT must be a positive integer.")
        return errors
