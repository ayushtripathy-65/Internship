# LinkedIn C2C Recruiter Scraper & Email Outreach Automation

An end-to-end Python automation tool built for the **API C2C Internship** task. It logs into LinkedIn (with session cookie persistence and 2FA handling), searches recent US-based recruiter posts from the **last 24 hours**, extracts recruiter details and email addresses, exports clean **CSV, Excel (`.xlsx`), and JSON** reports, and sends personalized outreach emails via **Gmail / SMTP** using an App Password.

---

## Features

- **Automated LinkedIn Login & Session Reuse**: Logs in with credentials from `.env` and saves cookies to `output/linkedin_session.json` so subsequent runs do not require re-entering your password or 2FA.
- **2FA / Security Checkpoint Support**: Detects verification prompts and pauses up to 120 seconds in visible browser mode so you can approve 2FA manually.
- **Targeted LinkedIn Post Search**:
  - Exact keywords: `"Java Developer C2C" OR "Bench" OR "Sales" OR "W2" OR "Full-Time" OR "Hotlist"`
  - Filters: **Past 24 hours** and **United States** location.
- **Anti-Detection & Rate Limiting**: Human-like typing delays, randomized scroll distances, randomized pauses between actions, and configurable delays between emails.
- **Multi-Format Exports**: Automatically saves timestamped `.csv`, `.xlsx`, and `.json` files in `output/` (plus `latest_results.csv` and `latest_results.json`).
- **Configurable Email Templates**: Customize `EMAIL_SUBJECT` and `EMAIL_BODY_TEMPLATE` in `.env` with placeholders like `{recruiter_name}`, `{first_name}`, `{email}`, `{post_url}`, `{profile_url}`, and `{post_snippet}`.
- **CLI Modes**:
  - `--demo`: Scrape a small batch (default `10` posts) for quick testing and video demos.
  - `--scrape-only`: Scrape and export files without sending emails.
  - `--dry-run`: Scrape and preview rendered emails in the terminal without sending them.
  - `--send-only [JSON_PATH]`: Send emails from previously scraped JSON results.
- **Rich Console Output & Logging**: Live progress bars, formatted tables, and detailed logs in `output/automation.log`.

---

## Project Structure

```text
INTERNSHIP/
├── main.py               # CLI entry point & orchestration
├── linkedin_scraper.py   # Playwright LinkedIn login, search, and extraction
├── email_sender.py       # SMTP / Gmail outreach with template rendering & dry-run
├── config.py             # Environment variable loading & validation
├── utils.py              # Logging, delays, email regex, CSV/Excel/JSON export
├── requirements.txt      # Python dependencies
├── .env.example          # Template for sensitive credentials & email settings
├── .gitignore            # Keeps .env and output/ out of version control
├── README.md             # Setup, usage, and demo recording guide
└── output/               # Auto-created: CSV, XLSX, JSON, session cookies, and logs
```

---

## Step 1: Create a Gmail App Password

Google requires an **App Password** (16 characters) for third-party SMTP scripts when 2-Step Verification is enabled:

1. Go to your Google Account: [https://myaccount.google.com/security](https://myaccount.google.com/security)
2. Under **How you sign in to Google**, ensure **2-Step Verification** is turned **ON**.
3. Search for **App passwords** in the top search bar of your Google Account (or visit [https://myaccount.google.com/apppasswords](https://myaccount.google.com/apppasswords)).
4. Enter an app name (e.g., `LinkedIn C2C Automation`) and click **Create**.
5. Copy the 16-character password (e.g., `abcd efgh ijkl mnop`). You will paste this into `SENDER_APP_PASSWORD` in `.env`.

> **Note:** Never use your regular Gmail login password in `.env`—Gmail SMTP will reject it.

---

## Step 2: Install Dependencies

Requires **Python 3.10+**.

1. Open a terminal in the project folder and create a virtual environment:
   ```bash
   python -m venv .venv
   ```
2. Activate the virtual environment:
   - **Windows (PowerShell):**
     ```powershell
     .\.venv\Scripts\Activate.ps1
     ```
   - **macOS / Linux:**
     ```bash
     source .venv/bin/activate
     ```
3. Install Python packages:
   ```bash
   pip install -r requirements.txt
   ```
4. Install the Playwright Chromium browser:
   ```bash
   playwright install chromium
   ```

---

## Step 3: Fill `.env`

1. Copy `.env.example` to `.env`:
   - **Windows (PowerShell):**
     ```powershell
     Copy-Item .env.example .env
     ```
   - **macOS / Linux:**
     ```bash
     cp .env.example .env
     ```
2. Open `.env` and fill in your credentials and customize your email template:
   ```env
   LINKEDIN_EMAIL=your_linkedin_email@example.com
   LINKEDIN_PASSWORD=your_linkedin_password

   SENDER_EMAIL=your_gmail@gmail.com
   SENDER_APP_PASSWORD=abcd efgh ijkl mnop
   SMTP_HOST=smtp.gmail.com
   SMTP_PORT=587

   EMAIL_SUBJECT=Java Developer (C2C / W2) — Following up on your LinkedIn post
   EMAIL_BODY_TEMPLATE=Hi {first_name},\n\nI came across your recent LinkedIn post ({post_url}) regarding Java Developer opportunities.\n\nI am actively available for C2C / W2 / Full-Time roles in the United States and would love to connect.\n\nBest regards,\nYour Name
   ```

---

## Step 4: Run the Project

### 1. First-Time Run (Demo + Dry Run — Recommended)
Run in visible browser mode (`HEADLESS=false`) with `--demo --dry-run` so you can verify LinkedIn login (and complete 2FA if prompted), save session cookies, inspect the exported files, and preview the emails without sending anything:
```bash
python main.py --demo --dry-run
```

### 2. Scrape Only (Export CSV, Excel, and JSON)
```bash
python main.py --scrape-only
```

### 3. Full End-to-End Run (Scrape + Send Emails)
```bash
python main.py
```

### 4. Demo Mode with Live Email Sending (First 10 Posts)
```bash
python main.py --demo
```

### 5. Send Emails Later from Saved JSON
```bash
python main.py --send-only
```
Or specify a particular file:
```bash
python main.py --send-only output/linkedin_recruiters_20261216_120000.json
```

---

## Step 5: Record a Demo Video

To record a clean, fast, and impressive internship submission video:

1. **Pre-authenticate once** before recording by running `python main.py --demo --scrape-only` so `output/linkedin_session.json` is saved (no password typing or 2FA delay on camera).
2. **Keep the browser visible** (`HEADLESS=false` in `.env`) so viewers can see Playwright navigating LinkedIn, applying the 24-hour and United States filters, and scrolling through posts.
3. **Run Demo + Dry Run** (or live Demo if sending to test/real recruiters):
   ```bash
   python main.py --demo --dry-run
   ```
4. **Show the generated outputs** in `output/`:
   - Open `output/latest_results.csv` or the `.xlsx` file to show clean structured columns.
   - Open `output/latest_results.json` to show structured JSON.
   - Show the **Execution Summary** table in the terminal.

---

## Troubleshooting

- **LinkedIn asks for CAPTCHA or 2FA**: Make sure `HEADLESS=false` in `.env` (or pass `--no-headless`). Complete the check in the browser window; the script waits up to 120 seconds and automatically saves your session cookies afterward.
- **Gmail `SMTPAuthenticationError`**: Confirm 2-Step Verification is enabled and `SENDER_APP_PASSWORD` is a 16-character Google App Password.
- **No emails extracted from posts**: Not every LinkedIn post includes an email address in the body text; posts without emails are still saved to CSV/Excel/JSON with their recruiter name, profile URL, snippet, and post URL.
