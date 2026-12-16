"""Shared utilities for logging, human-like delays, email parsing, and exporting."""

from __future__ import annotations

import json
import logging
import random
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import pandas as pd
from rich.console import Console
from rich.logging import RichHandler

console = Console()

# Matches standard email addresses while avoiding trailing punctuation
EMAIL_REGEX = re.compile(
    r"\b[a-zA-Z0-9._%+\-]+@[a-zA-Z0-9.\-]+\.[a-zA-Z]{2,}\b"
)

# Common non-recruiter or asset false-positive domains/extensions
IGNORED_EMAIL_DOMAINS = {
    "example.com",
    "domain.com",
    "email.com",
    "sentry.io",
    "wixpress.com",
}
IGNORED_TLDS = {"png", "jpg", "jpeg", "gif", "svg", "webp", "css", "js"}


def setup_logging(log_file: Path, verbose: bool = False) -> logging.Logger:
    """Configure root logger with Rich console output and UTF-8 file logging."""
    log_file.parent.mkdir(parents=True, exist_ok=True)
    level = logging.DEBUG if verbose else logging.INFO

    logger = logging.getLogger("c2c_automation")
    logger.setLevel(level)
    logger.handlers.clear()
    logger.propagate = False

    file_handler = logging.FileHandler(log_file, encoding="utf-8")
    file_handler.setLevel(logging.DEBUG)
    file_formatter = logging.Formatter(
        fmt="%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    file_handler.setFormatter(file_formatter)

    rich_handler = RichHandler(
        console=console,
        show_time=True,
        show_path=False,
        rich_tracebacks=True,
        markup=False,
    )
    rich_handler.setLevel(level)

    logger.addHandler(file_handler)
    logger.addHandler(rich_handler)
    return logger


def human_delay(min_seconds: float, max_seconds: float) -> float:
    """Sleep for a randomized duration to mimic natural human pacing."""
    low = max(0.1, min(min_seconds, max_seconds))
    high = max(low, max_seconds)
    duration = random.uniform(low, high)
    time.sleep(duration)
    return duration


def clean_text(text: str | None) -> str:
    """Collapse excessive whitespace and normalize text for clean CSV/JSON storage."""
    if not text:
        return ""
    return re.sub(r"\s+", " ", text).strip()


def make_snippet(text: str, max_length: int = 320) -> str:
    """Return a clean, bounded snippet of the post content."""
    cleaned = clean_text(text)
    if len(cleaned) <= max_length:
        return cleaned
    return cleaned[: max_length - 3].rstrip() + "..."


def extract_emails(text: str | None) -> list[str]:
    """Extract, normalize, and deduplicate valid email addresses from post text."""
    if not text:
        return []

    found: list[str] = []
    seen: set[str] = set()

    for match in EMAIL_REGEX.findall(text):
        email = match.strip().rstrip(".,;:!?)\"'").lower()
        if "@" not in email:
            continue
        local, domain = email.split("@", 1)
        if not local or "." not in domain:
            continue
        tld = domain.rsplit(".", 1)[-1]
        if domain in IGNORED_EMAIL_DOMAINS or tld in IGNORED_TLDS:
            continue
        if email not in seen:
            seen.add(email)
            found.append(email)

    return found


def safe_first_name(full_name: str | None) -> str:
    """Extract a polite first name from a recruiter's full name."""
    cleaned = clean_text(full_name)
    if not cleaned or cleaned.lower() in {"unknown", "linkedin member", "n/a"}:
        return "There"
    first = cleaned.split()[0].strip(",.")
    return first if first else "There"


def save_results(
    records: list[dict[str, Any]],
    output_dir: Path,
    prefix: str = "linkedin_recruiters",
) -> dict[str, Path]:
    """Export extracted recruiter records to CSV, Excel (.xlsx), and JSON."""
    output_dir.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")

    csv_path = output_dir / f"{prefix}_{timestamp}.csv"
    xlsx_path = output_dir / f"{prefix}_{timestamp}.xlsx"
    json_path = output_dir / f"{prefix}_{timestamp}.json"
    latest_json_path = output_dir / "latest_results.json"
    latest_csv_path = output_dir / "latest_results.csv"

    # Normalize list fields for flat tabular exports (CSV / Excel)
    flat_rows: list[dict[str, Any]] = []
    for idx, rec in enumerate(records, start=1):
        emails_list = rec.get("emails", [])
        flat_rows.append(
            {
                "S.No": idx,
                "Recruiter Name": rec.get("recruiter_name", "Unknown"),
                "LinkedIn Profile URL": rec.get("profile_url", ""),
                "Emails": ", ".join(emails_list) if isinstance(emails_list, list) else str(emails_list),
                "Email Count": len(emails_list) if isinstance(emails_list, list) else 0,
                "Post Snippet": rec.get("post_snippet", ""),
                "Post URL": rec.get("post_url", ""),
                "Extracted At": rec.get("extracted_at", ""),
            }
        )

    columns = [
        "S.No",
        "Recruiter Name",
        "LinkedIn Profile URL",
        "Emails",
        "Email Count",
        "Post Snippet",
        "Post URL",
        "Extracted At",
    ]
    df = pd.DataFrame(flat_rows, columns=columns)
    df.to_csv(csv_path, index=False, encoding="utf-8-sig")
    df.to_csv(latest_csv_path, index=False, encoding="utf-8-sig")

    # Export formatted Excel file
    with pd.ExcelWriter(xlsx_path, engine="openpyxl") as writer:
        df.to_excel(writer, index=False, sheet_name="Recruiters")
        worksheet = writer.sheets["Recruiters"]
        for col_cells in worksheet.columns:
            max_len = max(
                (len(str(cell.value)) if cell.value is not None else 0)
                for cell in col_cells
            )
            col_letter = col_cells[0].column_letter
            worksheet.column_dimensions[col_letter].width = min(max(max_len + 4, 12), 60)

    # Export structured JSON
    payload = json.dumps(records, indent=2, ensure_ascii=False)
    json_path.write_text(payload, encoding="utf-8")
    latest_json_path.write_text(payload, encoding="utf-8")

    return {
        "csv": csv_path,
        "xlsx": xlsx_path,
        "json": json_path,
        "latest_json": latest_json_path,
        "latest_csv": latest_csv_path,
    }


def load_results(json_path: Path) -> list[dict[str, Any]]:
    """Load previously scraped recruiter records from a JSON file."""
    if not json_path.exists():
        raise FileNotFoundError(f"Results file not found: {json_path}")
    data = json.loads(json_path.read_text(encoding="utf-8"))
    if not isinstance(data, list):
        raise ValueError(f"Expected a JSON list in {json_path}")
    return data
