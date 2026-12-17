"""Playwright-based LinkedIn scraper for C2C/W2/Bench Sales recruiter posts."""

from __future__ import annotations

import logging
import random
import re
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from typing import Any, Callable
from urllib.parse import quote, urlsplit, urlunsplit

from playwright.sync_api import (
    Browser,
    BrowserContext,
    Locator,
    Page,
    TimeoutError as PlaywrightTimeoutError,
    sync_playwright,
)
from rich.progress import (
    BarColumn,
    Progress,
    SpinnerColumn,
    TaskProgressColumn,
    TextColumn,
)

from config import SEARCH_KEYWORDS, Settings
from utils import clean_text, console, extract_emails, human_delay, make_snippet

logger = logging.getLogger("c2c_automation")

LINKEDIN_HOME_URL = "https://www.linkedin.com/feed/"
LINKEDIN_LOGIN_URL = "https://www.linkedin.com/login"


class LinkedInAuthError(RuntimeError):
    """Raised when LinkedIn authentication fails or requires manual intervention."""


class LinkedInScraper:
    """Automates LinkedIn login, filtered post search, and recruiter extraction."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    @staticmethod
    def _clean_linkedin_url(url: str | None) -> str:
        """Strip tracking query parameters from a LinkedIn profile or post URL."""
        if not url:
            return ""
        if url.startswith("/"):
            url = f"https://www.linkedin.com{url}"
        parts = urlsplit(url)
        return urlunsplit((parts.scheme, parts.netloc, parts.path.rstrip("/"), "", ""))

    @staticmethod
    def _is_logged_in(page: Page) -> bool:
        """Check whether the current browser session is authenticated on LinkedIn."""
        current_url = page.url.lower()
        if any(
            token in current_url
            for token in ("/login", "/uas/login", "/checkpoint", "/authwall", "signin")
        ):
            return False

        # Check for authenticated navigation bar or feed elements
        auth_selectors = [
            "nav.global-nav",
            "input.search-global-typeahead__input",
            "div.feed-identity-module",
            "a[href*='/feed/']",
        ]
        for selector in auth_selectors:
            try:
                if page.locator(selector).first.is_visible(timeout=2000):
                    return True
            except PlaywrightTimeoutError:
                continue
        return "/feed" in current_url or "/search/" in current_url

    def _create_context(
        self, browser: Browser, use_saved_session: bool
    ) -> BrowserContext:
        """Create a browser context with realistic fingerprint and optional cookies."""
        context_kwargs: dict[str, Any] = {
            "viewport": {"width": 1366, "height": 820},
            "locale": "en-US",
            "timezone_id": "America/New_York",
            "user_agent": (
                "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                "AppleWebKit/537.36 (KHTML, like Gecko) "
                "Chrome/131.0.0.0 Safari/537.36"
            ),
        }
        if use_saved_session and self.settings.session_file.exists():
            logger.info(
                "Loading saved LinkedIn session from %s", self.settings.session_file
            )
            context_kwargs["storage_state"] = str(self.settings.session_file)

        context = browser.new_context(**context_kwargs)
        context.add_init_script(
            "Object.defineProperty(navigator, 'webdriver', {get: () => undefined});"
        )
        return context

    def _save_session(self, context: BrowserContext) -> None:
        """Persist cookies and storage state for future runs."""
        self.settings.session_file.parent.mkdir(parents=True, exist_ok=True)
        context.storage_state(path=str(self.settings.session_file))
        logger.info("Saved LinkedIn session cookies to %s", self.settings.session_file)

    def _wait_for_2fa_or_checkpoint(self, page: Page, timeout_sec: int = 120) -> bool:
        """Wait for manual 2FA / verification completion in visible browser mode."""
        if self.settings.headless:
            raise LinkedInAuthError(
                "LinkedIn requested 2FA / security verification while running in headless mode. "
                "Re-run with HEADLESS=false (or --no-headless) once to complete verification and save cookies."
            )

        console.print(
            "\n[bold yellow]LinkedIn 2FA / Security Check detected![/bold yellow]\n"
            f"Please complete the verification in the open browser window within {timeout_sec}s..."
        )
        logger.warning("Waiting up to %ds for manual 2FA/checkpoint completion.", timeout_sec)

        deadline = time.monotonic() + timeout_sec
        while time.monotonic() < deadline:
            if self._is_logged_in(page):
                console.print("[bold green]Verification completed![/bold green]")
                return True
            time.sleep(2)
        return False

    def _login(self, page: Page, context: BrowserContext) -> None:
        """Ensure an authenticated LinkedIn session via cookies or credentials."""
        if self.settings.session_file.exists():
            logger.info("Checking if saved LinkedIn session is still valid...")
            page.goto(LINKEDIN_HOME_URL, wait_until="domcontentloaded", timeout=45000)
            human_delay(2.0, 3.5)
            if self._is_logged_in(page):
                logger.info("Logged in using saved session cookies.")
                self._save_session(context)
                return
            logger.warning("Saved session expired or invalid. Falling back to login.")

        if not self.settings.linkedin_email or not self.settings.linkedin_password:
            raise LinkedInAuthError(
                "LinkedIn credentials are missing. Fill LINKEDIN_EMAIL and LINKEDIN_PASSWORD in .env."
            )

        logger.info("Navigating to LinkedIn login page...")
        page.goto(LINKEDIN_LOGIN_URL, wait_until="domcontentloaded", timeout=45000)
        human_delay(1.5, 2.8)

        # Dismiss cookie consent banner if LinkedIn displays one
        try:
            accept_btn = page.locator(
                "button[action-type='ACCEPT'], button:has-text('Accept')"
            ).first
            if accept_btn.is_visible(timeout=1500):
                accept_btn.click()
                human_delay(0.5, 1.0)
        except Exception:
            pass

        if any(
            token in page.url.lower()
            for token in ("/checkpoint", "/challenge", "add-phone", "pin")
        ):
            if not self._wait_for_2fa_or_checkpoint(page):
                raise LinkedInAuthError(
                    "Timed out waiting for LinkedIn 2FA / security verification."
                )

        if not self._is_logged_in(page):
            # Wait briefly for client-side hydration on slower cloud containers
            try:
                page.wait_for_load_state("networkidle", timeout=10000)
            except PlaywrightTimeoutError:
                pass

            email_input = page.locator(
                "#username:visible, input[name='session_key']:visible, "
                "input[autocomplete='username']:visible, input[type='email']:visible"
            ).first
            password_input = page.locator(
                "#password:visible, input[name='session_password']:visible, "
                "input[autocomplete='current-password']:visible, input[type='password']:visible"
            ).first

            try:
                email_input.wait_for(state="visible", timeout=20000)
            except PlaywrightTimeoutError as exc:
                if self._is_logged_in(page):
                    self._save_session(context)
                    return
                page_title = ""
                body_preview = ""
                try:
                    page_title = page.title()
                    body_preview = clean_text(page.locator("body").inner_text())[:220]
                except Exception:
                    pass
                raise LinkedInAuthError(
                    f"LinkedIn login form did not appear (URL: {page.url}, title: '{page_title}', "
                    f"page text: '{body_preview}'). "
                    "LinkedIn often blocks logins or shows a CAPTCHA from cloud server IPs "
                    "(such as Streamlit Cloud). Run locally once (`streamlit run app.py`) to "
                    "save `output/linkedin_session.json`, then upload it in the sidebar."
                ) from exc

            email_input.click()
            email_input.type(self.settings.linkedin_email, delay=random.randint(45, 105))
            human_delay(0.6, 1.4)

            password_input.wait_for(state="visible", timeout=10000)
            password_input.click()
            password_input.type(
                self.settings.linkedin_password, delay=random.randint(50, 115)
            )
            human_delay(0.7, 1.5)

            submit_btn = page.locator(
                "button[data-litms-control-urn='login-submit']:visible, "
                "button[aria-label='Sign in']:visible, "
                "form button[type='submit']:visible, "
                "button.btn__primary--large:visible"
            ).first
            try:
                submit_btn.click(timeout=5000)
            except PlaywrightTimeoutError:
                password_input.press("Enter")

            try:
                page.wait_for_url(
                    lambda url: "/login" not in url.lower(), timeout=12000
                )
            except PlaywrightTimeoutError:
                pass
            human_delay(1.5, 2.5)

        # Check for invalid credentials alert
        error_banner = page.locator("#error-for-password, #error-for-username, .alert-error")
        try:
            if error_banner.first.is_visible(timeout=2000):
                msg = clean_text(error_banner.first.inner_text())
                raise LinkedInAuthError(f"LinkedIn login failed: {msg}")
        except PlaywrightTimeoutError:
            pass

        # Handle 2FA / checkpoint / on-page CAPTCHA if triggered
        if any(
            token in page.url.lower()
            for token in ("/checkpoint", "/challenge", "add-phone", "pin")
        ):
            if not self._wait_for_2fa_or_checkpoint(page):
                raise LinkedInAuthError(
                    "Timed out waiting for LinkedIn 2FA / security verification."
                )

        if not self._is_logged_in(page):
            if not self.settings.headless:
                # In visible browser mode, let the user finish any CAPTCHA/2FA on /login
                if self._wait_for_2fa_or_checkpoint(page, timeout_sec=120):
                    self._save_session(context)
                    logger.info("Successfully logged in to LinkedIn.")
                    return

            body_preview = ""
            try:
                body_preview = clean_text(page.locator("body").inner_text())[:220]
            except Exception:
                pass
            raise LinkedInAuthError(
                f"Unable to confirm LinkedIn login (current URL: {page.url}, "
                f"page text: '{body_preview}'). "
                "Uncheck 'Run Browser Headless' and try again so you can see and complete "
                "any CAPTCHA or 2FA prompt in the browser window."
            )

        self._save_session(context)
        logger.info("Successfully logged in to LinkedIn.")

    def _build_search_url(self) -> str:
        """Build the LinkedIn content search URL with exact keywords and Past 24h filter."""
        encoded_keywords = quote(SEARCH_KEYWORDS, safe="")
        encoded_past_24h = quote('"past-24h"', safe="")
        encoded_sort = quote('"date_posted"', safe="")
        return (
            "https://www.linkedin.com/search/results/content/"
            f"?keywords={encoded_keywords}"
            f"&datePosted={encoded_past_24h}"
            f"&sortBy={encoded_sort}"
            "&origin=FACETED_SEARCH"
        )

    def _apply_search_filters(self, page: Page) -> None:
        """Verify Past 24h filter and apply United States location filter via UI."""
        human_delay(2.0, 3.5)

        # 1. Ensure "Past 24 hours" filter is active if "Date posted" pill exists
        try:
            date_btn = page.locator(
                "button:has-text('Date posted'), button[aria-label*='Date posted']"
            ).first
            if date_btn.is_visible(timeout=2500):
                aria_pressed = date_btn.get_attribute("aria-pressed")
                btn_text = clean_text(date_btn.inner_text()).lower()
                if aria_pressed != "true" and "past 24" not in btn_text:
                    date_btn.click()
                    human_delay(0.8, 1.5)
                    past_24_opt = page.locator(
                        "label:has-text('Past 24 hours'), span:has-text('Past 24 hours')"
                    ).first
                    if past_24_opt.is_visible(timeout=2000):
                        past_24_opt.click()
                        human_delay(0.6, 1.2)
                        show_btn = page.locator(
                            "button:has-text('Show results')"
                        ).last
                        if show_btn.is_visible(timeout=2000):
                            show_btn.click()
                            human_delay(2.0, 3.5)
        except Exception as exc:
            logger.debug("Date posted UI check skipped: %s", exc)

        # 2. Apply United States location filter if available on the search bar / All filters
        location_applied = False
        try:
            loc_btn = page.locator(
                "button:has-text('Location'), button:has-text('Locations'), "
                "button[aria-label*='Location']"
            ).first
            if loc_btn.is_visible(timeout=2500):
                loc_btn.click()
                human_delay(0.8, 1.5)
                location_applied = self._select_united_states_in_filter_panel(page)
        except Exception as exc:
            logger.debug("Direct Location filter button not used: %s", exc)

        if not location_applied:
            try:
                all_filters_btn = page.locator(
                    "button:has-text('All filters'), button[aria-label*='All filters']"
                ).first
                if all_filters_btn.is_visible(timeout=2500):
                    all_filters_btn.click()
                    human_delay(1.0, 1.8)
                    location_applied = self._select_united_states_in_filter_panel(page)
            except Exception as exc:
                logger.debug("All filters modal not used: %s", exc)

        if location_applied:
            logger.info("Applied United States location filter.")
        else:
            logger.info(
                "United States location filter pill was not exposed in this LinkedIn layout; "
                "continuing with Past 24h sorted content search."
            )

    def _select_united_states_in_filter_panel(self, page: Page) -> bool:
        """Select 'United States' inside an open LinkedIn filter dropdown or modal."""
        try:
            # Check if United States checkbox/option is already listed
            us_option = page.locator(
                "label:has-text('United States'), span:has-text('United States')"
            ).first
            if us_option.is_visible(timeout=1500):
                us_option.click()
                human_delay(0.6, 1.2)
            else:
                # Otherwise type into the location input inside the modal/dropdown
                loc_input = page.locator(
                    "input[placeholder*='Add a location'], input[aria-label*='location' i]"
                ).first
                if not loc_input.is_visible(timeout=2000):
                    # Dismiss modal/dropdown cleanly if no location input exists
                    page.keyboard.press("Escape")
                    return False
                loc_input.click()
                loc_input.type("United States", delay=random.randint(45, 95))
                human_delay(1.2, 2.0)
                suggestion = page.locator(
                    "div[role='listbox'] div[role='option']:has-text('United States'), "
                    "li:has-text('United States')"
                ).first
                if suggestion.is_visible(timeout=2500):
                    suggestion.click()
                    human_delay(0.6, 1.2)
                else:
                    page.keyboard.press("Escape")
                    return False

            show_btn = page.locator("button:has-text('Show results')").last
            if show_btn.is_visible(timeout=2500):
                show_btn.click()
                human_delay(2.5, 4.0)
                return True
        except Exception as exc:
            logger.debug("Failed selecting United States in filter panel: %s", exc)
            try:
                page.keyboard.press("Escape")
            except Exception:
                pass
        return False

    def _expand_post_text(self, card: Locator) -> None:
        """Click 'see more' inside a post card so truncated emails become visible."""
        see_more_selectors = [
            "button.feed-shared-inline-show-more-text__see-more-less-toggle",
            "button:has-text('see more')",
            "button:has-text('...more')",
        ]
        for selector in see_more_selectors:
            try:
                btn = card.locator(selector).first
                if btn.is_visible(timeout=300):
                    btn.click(timeout=1000)
                    human_delay(0.2, 0.5)
                    return
            except Exception:
                continue

    def _extract_post_record(self, card: Locator) -> dict[str, Any] | None:
        """Extract recruiter name, profile URL, emails, snippet, and post URL from a card."""
        self._expand_post_text(card)

        # 1. Post content
        post_text = ""
        text_selectors = [
            "div.feed-shared-update-v2__description",
            "div.update-components-text",
            "span.break-words",
        ]
        for selector in text_selectors:
            try:
                loc = card.locator(selector).first
                if loc.is_visible(timeout=400):
                    candidate = clean_text(loc.inner_text())
                    if len(candidate) > len(post_text):
                        post_text = candidate
            except Exception:
                continue

        if not post_text:
            try:
                post_text = clean_text(card.inner_text())
            except Exception:
                return None

        # 2. Recruiter name
        recruiter_name = "Unknown"
        name_selectors = [
            "span.update-components-actor__name span[aria-hidden='true']",
            "span.update-components-actor__title span[aria-hidden='true']",
            "span.update-components-actor__name",
            "a.update-components-actor__meta-link span[dir='ltr']",
        ]
        for selector in name_selectors:
            try:
                loc = card.locator(selector).first
                if loc.is_visible(timeout=300):
                    candidate = clean_text(loc.inner_text())
                    if candidate:
                        recruiter_name = candidate
                        break
            except Exception:
                continue

        # 3. Recruiter LinkedIn profile URL
        profile_url = ""
        profile_selectors = [
            "a.update-components-actor__meta-link",
            "a.update-components-actor__image",
            "a[href*='/in/']",
            "a[href*='/company/']",
        ]
        for selector in profile_selectors:
            try:
                loc = card.locator(selector).first
                href = loc.get_attribute("href", timeout=300)
                if href and ("/in/" in href or "/company/" in href):
                    profile_url = self._clean_linkedin_url(href)
                    break
            except Exception:
                continue

        # 4. Post URL
        post_url = ""
        try:
            urn = card.get_attribute("data-urn", timeout=300) or ""
            if not urn:
                urn_holder = card.locator("[data-urn*='activity']").first
                if urn_holder.count() > 0:
                    urn = urn_holder.get_attribute("data-urn", timeout=300) or ""
            if "urn:li:activity:" in urn:
                match = re.search(r"urn:li:activity:\d+", urn)
                if match:
                    post_url = f"https://www.linkedin.com/feed/update/{match.group(0)}/"
        except Exception:
            pass

        if not post_url:
            for link_sel in ("a[href*='/feed/update/']", "a[href*='/posts/']"):
                try:
                    href = card.locator(link_sel).first.get_attribute("href", timeout=300)
                    if href:
                        post_url = self._clean_linkedin_url(href)
                        break
                except Exception:
                    continue

        # 5. Emails (from post text + any mailto: links)
        emails = extract_emails(post_text)
        try:
            mailto_links = card.locator("a[href^='mailto:']").all()
            for mailto in mailto_links:
                href = mailto.get_attribute("href") or ""
                for em in extract_emails(href.replace("mailto:", "")):
                    if em not in emails:
                        emails.append(em)
        except Exception:
            pass

        return {
            "recruiter_name": recruiter_name,
            "profile_url": profile_url,
            "emails": emails,
            "post_snippet": make_snippet(post_text),
            "post_url": post_url,
            "extracted_at": datetime.now(timezone.utc).isoformat(),
        }

    def _launch_browser(
        self, playwright_instance: Any, notify: Callable[[str], None]
    ) -> Browser:
        """Launch Chromium, auto-installing Playwright browsers on first cloud run."""
        launch_args = [
            "--disable-blink-features=AutomationControlled",
            "--no-sandbox",
            "--disable-dev-shm-usage",
        ]
        try:
            return playwright_instance.chromium.launch(
                headless=self.settings.headless,
                args=launch_args,
            )
        except Exception as first_err:
            err_msg = str(first_err)
            if (
                "Executable doesn't exist" not in err_msg
                and "playwright install" not in err_msg
            ):
                raise

            logger.info("Playwright Chromium not found; installing automatically...")
            notify("Installing Playwright Chromium browser (first-time setup)...")
            try:
                subprocess.run(
                    [sys.executable, "-m", "playwright", "install", "chromium"],
                    check=True,
                    capture_output=True,
                    text=True,
                )
                return playwright_instance.chromium.launch(
                    headless=self.settings.headless,
                    args=launch_args,
                )
            except Exception as install_err:
                system_chrome = (
                    shutil.which("chromium")
                    or shutil.which("chromium-browser")
                    or shutil.which("google-chrome")
                )
                if system_chrome:
                    logger.info("Falling back to system browser: %s", system_chrome)
                    return playwright_instance.chromium.launch(
                        executable_path=system_chrome,
                        headless=self.settings.headless,
                        args=launch_args,
                    )
                raise RuntimeError(
                    f"Failed to install/launch Chromium: {install_err}"
                ) from install_err

    def _navigate_to_search(
        self, page: Page, notify: Callable[[str], None]
    ) -> None:
        """Wait after login, then forcefully navigate to LinkedIn content search."""
        notify("Login successful. Navigating to search page...")
        logger.info("Login successful. Waiting 3-5 seconds before navigating to search...")
        human_delay(3.0, 5.0)

        search_url = self._build_search_url()
        logger.info("Searching LinkedIn posts with query: %s", SEARCH_KEYWORDS)
        logger.info("Target search URL: %s", search_url)
        print(f"Target LinkedIn search URL: {search_url}")

        for attempt in range(1, 3):
            notify(f"Navigating to search page (attempt {attempt}/2): {search_url}")
            try:
                page.goto(search_url, wait_until="domcontentloaded", timeout=45000)
                try:
                    page.wait_for_url("**/search/results/content**", timeout=10000)
                except PlaywrightTimeoutError:
                    pass
                human_delay(2.0, 3.0)

                if "/search/results/content" in page.url:
                    logger.info("Confirmed search page URL: %s", page.url)
                    notify("Reached LinkedIn search results page. Applying filters...")
                    return

                logger.warning(
                    "Attempt %d landed on %s instead of /search/results/content.",
                    attempt,
                    page.url,
                )
            except Exception as exc:
                logger.warning(
                    "Navigation attempt %d to search URL failed: %s", attempt, exc
                )

            if attempt == 1:
                notify("Retrying navigation to LinkedIn search page...")
                try:
                    page.evaluate("url => window.location.assign(url)", search_url)
                    human_delay(2.5, 4.0)
                    if "/search/results/content" in page.url:
                        logger.info("Confirmed search page URL: %s", page.url)
                        notify("Reached LinkedIn search results page. Applying filters...")
                        return
                except Exception:
                    pass

        raise RuntimeError(
            f"Failed to navigate to LinkedIn search results page. Current URL: {page.url}"
        )

    def scrape_posts(
        self,
        max_posts: int,
        status_callback: Callable[[str], None] | None = None,
        progress_callback: Callable[[int, int], None] | None = None,
    ) -> list[dict[str, Any]]:
        """Run the end-to-end LinkedIn scraping workflow and return extracted records."""
        records: list[dict[str, Any]] = []
        seen_keys: set[str] = set()

        def notify(msg: str) -> None:
            if status_callback:
                status_callback(msg)

        with sync_playwright() as p:
            notify("Launching Playwright Chromium browser...")
            browser = self._launch_browser(p, notify)
            context = self._create_context(browser, use_saved_session=True)
            page = context.new_page()

            try:
                notify("Logging in to LinkedIn...")
                self._login(page, context)

                self._navigate_to_search(page, notify)
                notify("Applying filters (Past 24 hours, United States)...")
                self._apply_search_filters(page)

                card_selector = (
                    "div.feed-shared-update-v2, "
                    "div[data-view-name='feed-full-update'], "
                    "div[data-urn*='urn:li:activity'], "
                    "div[data-chameleon-result-urn], "
                    "li.reusable-search__result-container, "
                    "div.occludable-update"
                )

                try:
                    page.locator(card_selector).first.wait_for(
                        state="visible", timeout=20000
                    )
                except PlaywrightTimeoutError:
                    page_title = ""
                    body_preview = ""
                    try:
                        page_title = page.title()
                        body_preview = clean_text(page.locator("body").inner_text())[:220]
                    except Exception:
                        pass
                    logger.warning(
                        "No post cards appeared (URL: %s, title: '%s', text: '%s').",
                        page.url,
                        page_title,
                        body_preview,
                    )
                    notify(
                        f"No post cards matched at {page.url} (title: '{page_title}')."
                    )
                    return []

                stagnant_scrolls = 0
                with Progress(
                    SpinnerColumn(),
                    TextColumn("[progress.description]{task.description}"),
                    BarColumn(),
                    TaskProgressColumn(),
                    console=console,
                ) as progress:
                    task = progress.add_task(
                        f"Scraping LinkedIn posts (target: {max_posts})...",
                        total=max_posts,
                    )

                    while len(records) < max_posts and stagnant_scrolls < 5:
                        cards = page.locator(card_selector)
                        card_count = cards.count()
                        added_this_pass = 0

                        for idx in range(card_count):
                            if len(records) >= max_posts:
                                break
                            card = cards.nth(idx)
                            try:
                                card.scroll_into_view_if_needed(timeout=2000)
                            except Exception:
                                pass

                            record = self._extract_post_record(card)
                            if not record:
                                continue

                            dedup_key = (
                                record["post_url"]
                                or f"{record['recruiter_name']}::{record['post_snippet'][:80]}"
                            )
                            if dedup_key in seen_keys:
                                continue

                            seen_keys.add(dedup_key)
                            records.append(record)
                            added_this_pass += 1
                            progress.update(task, completed=len(records))
                            if progress_callback:
                                progress_callback(len(records), max_posts)
                            notify(
                                f"Extracted {len(records)}/{max_posts} post(s) — latest: {record['recruiter_name']}"
                            )
                            logger.debug(
                                "Extracted [%d/%d] %s | emails=%s",
                                len(records),
                                max_posts,
                                record["recruiter_name"],
                                record["emails"],
                            )

                        if len(records) >= max_posts:
                            break

                        if added_this_pass == 0:
                            stagnant_scrolls += 1
                        else:
                            stagnant_scrolls = 0

                        # Click "Show more results" if LinkedIn renders pagination button
                        try:
                            more_btn = page.locator(
                                "button:has-text('Show more results')"
                            ).first
                            if more_btn.is_visible(timeout=800):
                                more_btn.click()
                                human_delay(2.0, 3.5)
                        except Exception:
                            pass

                        # Human-like scroll down
                        scroll_px = random.randint(900, 1500)
                        page.mouse.wheel(0, scroll_px)
                        human_delay(1.8, 3.8)

                # Refresh saved session cookies at the end of a healthy run
                self._save_session(context)

            finally:
                context.close()
                browser.close()

        return records
