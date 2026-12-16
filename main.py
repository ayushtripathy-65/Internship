"""CLI entry point for the LinkedIn C2C Recruiter Scraper & Email Outreach Tool."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path
from typing import Any

from rich.panel import Panel
from rich.table import Table

from config import SEARCH_KEYWORDS, Settings
from email_sender import EmailSender, EmailSummary
from linkedin_scraper import LinkedInAuthError, LinkedInScraper
from utils import console, load_results, save_results, setup_logging


def parse_args() -> argparse.Namespace:
    """Parse command-line arguments."""
    parser = argparse.ArgumentParser(
        description=(
            "Automate LinkedIn C2C/W2 recruiter post scraping (Past 24h, US) "
            "and personalized SMTP email outreach."
        )
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="Run in demo mode (limits scraping to DEMO_MAX_POSTS, default 10).",
    )
    parser.add_argument(
        "--max-posts",
        type=int,
        default=None,
        help="Override maximum number of LinkedIn posts to scrape.",
    )
    parser.add_argument(
        "--scrape-only",
        action="store_true",
        help="Scrape and export CSV/Excel/JSON only; do not send any emails.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Render and print emails to the console instead of sending them.",
    )
    parser.add_argument(
        "--send-only",
        nargs="?",
        const="__LATEST__",
        default=None,
        metavar="JSON_PATH",
        help=(
            "Skip LinkedIn scraping and send emails from an existing JSON file "
            "(defaults to output/latest_results.json)."
        ),
    )
    headless_group = parser.add_mutually_exclusive_group()
    headless_group.add_argument(
        "--headless",
        action="store_true",
        help="Run Playwright Chromium in headless mode.",
    )
    headless_group.add_argument(
        "--no-headless",
        action="store_true",
        help="Run Playwright Chromium with a visible browser window.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Enable detailed debug logging in the console.",
    )
    return parser.parse_args()


def print_banner(settings: Settings, max_posts: int, args: argparse.Namespace) -> None:
    """Display startup configuration summary in a Rich panel."""
    mode_parts: list[str] = []
    if args.demo:
        mode_parts.append("DEMO MODE")
    if args.scrape_only:
        mode_parts.append("SCRAPE ONLY")
    elif args.dry_run:
        mode_parts.append("DRY RUN")
    elif args.send_only is not None:
        mode_parts.append("SEND ONLY")
    else:
        mode_parts.append("FULL END-TO-END")

    banner_text = (
        f"[bold cyan]LinkedIn C2C Recruiter Automation[/bold cyan]\n"
        f"[bold]Mode:[/bold] {' | '.join(mode_parts)}\n"
        f"[bold]Search Query:[/bold] {SEARCH_KEYWORDS}\n"
        f"[bold]Filters:[/bold] Past 24 hours | United States\n"
        f"[bold]Target Posts:[/bold] {max_posts if args.send_only is None else 'N/A (send-only)'}"
    )
    console.print(Panel(banner_text, border_style="bright_blue"))


def print_extracted_preview(records: list[dict[str, Any]]) -> None:
    """Display a concise Rich table of extracted recruiter posts."""
    if not records:
        return

    table = Table(
        title="Extracted LinkedIn Recruiter Posts",
        show_lines=True,
        header_style="bold magenta",
    )
    table.add_column("#", justify="right", width=4)
    table.add_column("Recruiter Name", width=22)
    table.add_column("Emails Found", width=30)
    table.add_column("Post Snippet", width=48)

    for idx, rec in enumerate(records[:15], start=1):
        emails = rec.get("emails") or []
        email_str = ", ".join(emails) if emails else "[dim]None[/dim]"
        snippet = rec.get("post_snippet", "")
        if len(snippet) > 110:
            snippet = snippet[:107] + "..."
        table.add_row(
            str(idx),
            rec.get("recruiter_name", "Unknown"),
            email_str,
            snippet,
        )

    console.print(table)
    if len(records) > 15:
        console.print(
            f"[dim]...and {len(records) - 15} more post(s) saved to output files.[/dim]"
        )


def print_final_summary(
    posts_found: int,
    unique_emails: int,
    email_summary: EmailSummary,
    exported_files: dict[str, Path],
    log_file: Path,
    scrape_only: bool,
    dry_run: bool,
) -> None:
    """Print the final run summary table required by the specification."""
    table = Table(
        title="Execution Summary",
        header_style="bold green",
        show_header=True,
    )
    table.add_column("Metric", style="bold")
    table.add_column("Value", justify="right")

    table.add_row("Posts Found", str(posts_found))
    table.add_row("Unique Emails Extracted", str(unique_emails))

    if scrape_only:
        table.add_row("Emails Sent", "Skipped (--scrape-only)")
    elif dry_run:
        table.add_row("Emails Previewed (Dry Run)", str(email_summary.dry_run_count))
    else:
        table.add_row("Emails Sent Successfully", str(email_summary.sent_count))
        table.add_row("Emails Failed", str(email_summary.failed_count))

    console.print()
    console.print(table)

    if exported_files:
        console.print("\n[bold]Saved Output Files:[/bold]")
        console.print(f"  • CSV:   {exported_files['csv']}")
        console.print(f"  • Excel: {exported_files['xlsx']}")
        console.print(f"  • JSON:  {exported_files['json']}")
    console.print(f"  • Log:   {log_file}\n")


def main() -> int:
    """Orchestrate scraping, exporting, and email outreach."""
    args = parse_args()
    settings = Settings()

    if args.headless:
        settings.headless = True
    elif args.no_headless:
        settings.headless = False

    max_posts = (
        args.max_posts
        if args.max_posts is not None
        else (settings.demo_max_posts if args.demo else settings.max_posts)
    )
    if max_posts <= 0:
        console.print("[bold red]Error:[/bold red] --max-posts must be greater than 0.")
        return 1

    logger = setup_logging(settings.log_file, verbose=args.verbose)
    print_banner(settings, max_posts, args)

    # Validate required credentials before launching browser or SMTP
    config_errors: list[str] = []
    if args.send_only is None:
        config_errors.extend(settings.validate_linkedin())
    if not args.scrape_only and not args.dry_run:
        config_errors.extend(settings.validate_email())

    if config_errors:
        console.print("[bold red]Configuration Error(s):[/bold red]")
        for err in config_errors:
            console.print(f"  • {err}")
        console.print(
            "\nCopy [bold].env.example[/bold] to [bold].env[/bold] and fill in your credentials."
        )
        return 1

    records: list[dict[str, Any]] = []
    exported_files: dict[str, Path] = {}

    # Step 1: Scrape LinkedIn or load existing JSON
    try:
        if args.send_only is not None:
            json_path = (
                settings.output_dir / "latest_results.json"
                if args.send_only == "__LATEST__"
                else Path(args.send_only)
            )
            logger.info("Loading previously scraped results from %s", json_path)
            records = load_results(json_path)
        else:
            scraper = LinkedInScraper(settings)
            records = scraper.scrape_posts(max_posts=max_posts)
            if records:
                exported_files = save_results(records, settings.output_dir)
                logger.info("Exported %d post(s) to CSV, Excel, and JSON.", len(records))
            else:
                logger.warning("No matching LinkedIn posts were extracted.")
    except LinkedInAuthError as exc:
        logger.error("Authentication failed: %s", exc)
        console.print(f"\n[bold red]LinkedIn Login Error:[/bold red] {exc}")
        return 1
    except FileNotFoundError as exc:
        logger.error("%s", exc)
        console.print(f"\n[bold red]File Not Found:[/bold red] {exc}")
        return 1
    except KeyboardInterrupt:
        console.print("\n[yellow]Interrupted by user.[/yellow]")
        return 130
    except Exception as exc:
        logger.exception("Unexpected error during scraping/loading: %s", exc)
        console.print(f"\n[bold red]Unexpected Error:[/bold red] {exc}")
        return 1

    print_extracted_preview(records)

    # Step 2: Email outreach (unless --scrape-only)
    sender = EmailSender(settings)
    unique_targets = sender.build_targets(records)
    email_summary = EmailSummary(total_unique_emails=len(unique_targets))

    if not args.scrape_only and records:
        email_summary = sender.send_batch(records, dry_run=args.dry_run)

    print_final_summary(
        posts_found=len(records),
        unique_emails=len(unique_targets),
        email_summary=email_summary,
        exported_files=exported_files,
        log_file=settings.log_file,
        scrape_only=args.scrape_only,
        dry_run=args.dry_run,
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
