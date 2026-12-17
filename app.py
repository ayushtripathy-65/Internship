"""Streamlit web application for LinkedIn C2C Recruiter Scraping & Email Outreach."""

from __future__ import annotations

import asyncio
import os
import queue
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pandas as pd
import streamlit as st


@st.cache_resource
def install_playwright_browsers():
    try:
        subprocess.run(
            ["playwright", "install", "chromium"],
            check=False,
            capture_output=True,
            text=True,
            timeout=300,
        )
    except Exception as e:
        st.warning(f"Playwright install warning: {e}")


install_playwright_browsers()

from config import (
    DEFAULT_EMAIL_BODY_TEMPLATE,
    DEFAULT_EMAIL_SUBJECT,
    SEARCH_KEYWORDS,
    Settings,
)
from email_sender import EmailSender, EmailSummary
from linkedin_scraper import LinkedInAuthError, LinkedInScraper
from utils import save_results, setup_logging


def _env_or_empty(value: str, placeholder_tokens: tuple[str, ...]) -> str:
    """Return value if it is not a placeholder, otherwise empty string."""
    lowered = value.strip().lower()
    if not lowered or any(tok in lowered for tok in placeholder_tokens):
        return ""
    return value.strip()


def _run_scraper_in_worker_thread(
    settings: Settings,
    max_posts: int,
    status_q: queue.Queue[tuple[str, Any]],
) -> list[dict[str, Any]]:
    """Run Playwright sync API in a dedicated thread with Windows Proactor policy."""
    if sys.platform.startswith("win"):
        asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

    scraper = LinkedInScraper(settings)
    return scraper.scrape_posts(
        max_posts=max_posts,
        status_callback=lambda msg: status_q.put(("status", msg)),
        progress_callback=lambda done, total: status_q.put(("progress", (done, total))),
    )


def _records_to_dataframe(records: list[dict[str, Any]]) -> pd.DataFrame:
    """Convert extracted recruiter records into a display-ready DataFrame."""
    rows: list[dict[str, Any]] = []
    for idx, rec in enumerate(records, start=1):
        emails = rec.get("emails") or []
        rows.append(
            {
                "#": idx,
                "Recruiter Name": rec.get("recruiter_name", "Unknown"),
                "Emails": ", ".join(emails) if isinstance(emails, list) else str(emails),
                "Profile URL": rec.get("profile_url", ""),
                "Post URL": rec.get("post_url", ""),
                "Post Snippet": rec.get("post_snippet", ""),
            }
        )
    return pd.DataFrame(rows)


def _render_results_section() -> None:
    """Render saved results, download buttons, email previews, and final summary."""
    results = st.session_state.get("run_results")
    if not results:
        return

    records: list[dict[str, Any]] = results["records"]
    email_summary: EmailSummary = results["email_summary"]
    exported_files: dict[str, Path] = results["exported_files"]
    scrape_only: bool = results["scrape_only"]
    dry_run: bool = results["dry_run"]

    st.divider()
    st.subheader("Final Summary")

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Posts Found", len(records))
    col2.metric("Unique Emails Extracted", email_summary.total_unique_emails)
    if scrape_only:
        col3.metric("Emails Sent", "Skipped")
        col4.metric("Failed", 0)
    elif dry_run:
        col3.metric("Emails Previewed (Dry Run)", email_summary.dry_run_count)
        col4.metric("Failed", 0)
    else:
        col3.metric("Emails Sent", email_summary.sent_count)
        col4.metric("Failed", email_summary.failed_count)

    if not records:
        st.info(
            "No matching LinkedIn posts were extracted. Try increasing Max Posts or "
            "verifying your LinkedIn session."
        )
        return

    st.subheader("Extracted Recruiter Posts")
    df = _records_to_dataframe(records)
    st.dataframe(
        df,
        use_container_width=True,
        hide_index=True,
        column_config={
            "Profile URL": st.column_config.LinkColumn("Profile URL"),
            "Post URL": st.column_config.LinkColumn("Post URL"),
        },
    )

    if exported_files:
        dl_col1, dl_col2 = st.columns(2)
        csv_path = exported_files.get("csv")
        xlsx_path = exported_files.get("xlsx")
        if csv_path and csv_path.exists():
            dl_col1.download_button(
                label="Download CSV",
                data=csv_path.read_bytes(),
                file_name=csv_path.name,
                mime="text/csv",
                use_container_width=True,
            )
        if xlsx_path and xlsx_path.exists():
            dl_col2.download_button(
                label="Download Excel (.xlsx)",
                data=xlsx_path.read_bytes(),
                file_name=xlsx_path.name,
                mime="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                use_container_width=True,
            )

    # Email preview / delivery details
    if not scrape_only:
        if dry_run and email_summary.preview_emails:
            st.subheader(
                f"Dry Run Email Previews ({len(email_summary.preview_emails)})"
            )
            for idx, item in enumerate(email_summary.preview_emails, start=1):
                with st.expander(
                    f"[{idx}] To: {item['to']} ({item['recruiter_name']})",
                    expanded=(idx == 1),
                ):
                    st.markdown(f"**Subject:** {item['subject']}")
                    st.text(item["body"])
        elif not dry_run:
            if email_summary.sent_recipients:
                st.success(
                    "Sent emails to: " + ", ".join(email_summary.sent_recipients)
                )
            if email_summary.failed_recipients:
                st.error(
                    "Failed recipients: "
                    + ", ".join(
                        f"{f['email']} ({f['error']})"
                        for f in email_summary.failed_recipients
                    )
                )


def main() -> None:
    """Render the Streamlit UI and execute the LinkedIn -> Email pipeline."""
    st.set_page_config(
        page_title="LinkedIn C2C Outreach Automation",
        page_icon="💼",
        layout="wide",
    )

    base_settings = Settings()
    setup_logging(base_settings.log_file, verbose=False)

    st.title("LinkedIn C2C Recruiter Outreach Automation")
    st.caption(
        f"Search Query: `{SEARCH_KEYWORDS}`  |  Filters: **Past 24 hours** & **United States**"
    )

    # Session cookie indicator & upload/download in sidebar
    with st.sidebar:
        st.header("Session & Info")
        if base_settings.session_file.exists():
            st.success("Saved LinkedIn session cookies found.")
            st.download_button(
                label="Download Session Cookies",
                data=base_settings.session_file.read_bytes(),
                file_name="linkedin_session.json",
                mime="application/json",
                use_container_width=True,
            )
            if st.button("Clear Saved Session Cookies", use_container_width=True):
                base_settings.session_file.unlink(missing_ok=True)
                st.rerun()
        else:
            st.info(
                "No saved LinkedIn session yet. It will be saved automatically after your first login."
            )

        uploaded_session = st.file_uploader(
            "Upload linkedin_session.json (optional)",
            type=["json"],
            help=(
                "If LinkedIn blocks logins from a cloud IP, log in locally once "
                "and upload output/linkedin_session.json here."
            ),
        )
        if uploaded_session is not None:
            base_settings.session_file.parent.mkdir(parents=True, exist_ok=True)
            base_settings.session_file.write_bytes(uploaded_session.getvalue())
            st.success("Uploaded LinkedIn session cookies!")
        st.markdown("---")
        st.markdown(
            "**Template Placeholders:**\n"
            "- `{first_name}`\n"
            "- `{recruiter_name}`\n"
            "- `{email}`\n"
            "- `{post_url}`\n"
            "- `{profile_url}`\n"
            "- `{post_snippet}`"
        )

    # Credentials & Run Options
    left_col, right_col = st.columns([1.2, 1])

    with left_col:
        st.subheader("Credentials")
        linkedin_email = st.text_input(
            "LinkedIn Email",
            value=_env_or_empty(
                base_settings.linkedin_email, ("your_linkedin_email@example.com",)
            ),
            placeholder="you@example.com",
        )
        linkedin_password = st.text_input(
            "LinkedIn Password",
            value=_env_or_empty(
                base_settings.linkedin_password, ("your_linkedin_password",)
            ),
            type="password",
            placeholder="Enter LinkedIn password",
        )
        gmail_email = st.text_input(
            "Gmail Email",
            value=_env_or_empty(
                base_settings.sender_email, ("your_gmail@gmail.com",)
            ),
            placeholder="your_gmail@gmail.com",
        )
        gmail_app_password = st.text_input(
            "Gmail App Password",
            value=_env_or_empty(base_settings.sender_app_password, ("xxxx",)),
            type="password",
            placeholder="16-character Google App Password",
        )

    with right_col:
        st.subheader("Automation Settings")
        max_posts = int(
            st.number_input(
                "Max number of posts",
                min_value=1,
                max_value=200,
                value=10,
                step=1,
            )
        )
        demo_mode = st.checkbox(
            "Demo Mode",
            value=False,
            help="Caps scraping at 10 posts for quick testing or video demos.",
        )
        dry_run = st.checkbox(
            "Dry Run (recommended)",
            value=True,
            help="Preview personalized emails in the UI without actually sending them.",
        )
        scrape_only = st.checkbox(
            "Scrape Only",
            value=False,
            help="Only scrape LinkedIn posts and export CSV/Excel; skip email sending.",
        )
        headless = st.checkbox(
            "Run Browser Headless",
            value=True,
            help="Recommended for background runs. Uncheck if LinkedIn requests manual 2FA.",
        )

    st.subheader("Email Template")
    email_subject = st.text_input(
        "Email Subject",
        value=DEFAULT_EMAIL_SUBJECT,
    )
    email_body_template = st.text_area(
        "Email Body Template",
        value=DEFAULT_EMAIL_BODY_TEMPLATE,
        height=240,
    )

    start_clicked = st.button(
        "Start Process",
        type="primary",
        use_container_width=True,
    )

    if start_clicked:
        effective_max_posts = min(max_posts, 10) if demo_mode else max_posts
        run_settings = Settings(
            linkedin_email=linkedin_email.strip(),
            linkedin_password=linkedin_password.strip(),
            sender_email=gmail_email.strip(),
            sender_app_password=gmail_app_password.strip(),
            email_subject=email_subject.strip(),
            email_body_template=email_body_template,
            headless=headless,
            max_posts=effective_max_posts,
        )

        # Validate required inputs
        errors: list[str] = []
        if not run_settings.session_file.exists():
            if not run_settings.linkedin_email:
                errors.append("LinkedIn Email is required (no saved session found).")
            if not run_settings.linkedin_password:
                errors.append("LinkedIn Password is required (no saved session found).")
        if not scrape_only and not dry_run:
            if not run_settings.sender_email:
                errors.append("Gmail Email is required when sending live emails.")
            if not run_settings.sender_app_password:
                errors.append(
                    "Gmail App Password is required when sending live emails."
                )

        if errors:
            for err in errors:
                st.error(err)
            return

        status_placeholder = st.empty()
        progress_bar = st.progress(0, text="Starting LinkedIn automation...")
        with st.expander("Live Progress Log", expanded=True):
            log_placeholder = st.empty()
        status_logs: list[str] = []
        status_q: queue.Queue[tuple[str, Any]] = queue.Queue()

        def append_status(msg: str) -> None:
            status_placeholder.info(msg)
            status_logs.append(f"• {msg}")
            log_placeholder.markdown("\n".join(status_logs))

        records: list[dict[str, Any]] = []
        try:
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(
                    _run_scraper_in_worker_thread,
                    run_settings,
                    effective_max_posts,
                    status_q,
                )

                while not future.done():
                    while not status_q.empty():
                        kind, payload = status_q.get_nowait()
                        if kind == "status":
                            append_status(payload)
                        elif kind == "progress":
                            done, total = payload
                            pct = min(int((done / max(total, 1)) * 75), 75)
                            progress_bar.progress(
                                pct,
                                text=f"Scraped {done}/{total} LinkedIn post(s)...",
                            )
                    time.sleep(0.2)

                records = future.result()

            # Drain any remaining status messages
            while not status_q.empty():
                kind, payload = status_q.get_nowait()
                if kind == "status":
                    append_status(payload)

        except LinkedInAuthError as exc:
            progress_bar.empty()
            msg = str(exc)
            if "2FA" in msg or "verification" in msg.lower():
                st.warning(
                    "LinkedIn requested **2FA / Security Verification**.\n\n"
                    "Uncheck **Run Browser Headless**, click **Start Process** again, "
                    "and complete the verification in the browser window. Your session "
                    "cookies will be saved so future runs can stay headless."
                )
            else:
                st.error(f"LinkedIn Authentication Failed: {msg}")
            return
        except Exception as exc:
            progress_bar.empty()
            st.error(f"An error occurred during scraping: {exc}")
            return

        exported_files: dict[str, Path] = {}
        if records:
            exported_files = save_results(records, run_settings.output_dir)

        progress_bar.progress(80, text="Processing email outreach...")
        sender = EmailSender(run_settings)
        email_summary = EmailSummary(
            total_unique_emails=len(sender.build_targets(records))
        )

        if not scrape_only and records:
            email_summary = sender.send_batch(
                records,
                dry_run=dry_run,
                status_callback=append_status,
            )

        progress_bar.progress(100, text="Process complete!")
        status_placeholder.success(
            f"Completed! Found {len(records)} post(s) and {email_summary.total_unique_emails} unique email(s)."
        )

        st.session_state["run_results"] = {
            "records": records,
            "email_summary": email_summary,
            "exported_files": exported_files,
            "scrape_only": scrape_only,
            "dry_run": dry_run,
        }

    _render_results_section()


if __name__ == "__main__":
    main()
