# AutoTreasurer

Automates filling out the [UCL Students' Union payment request form](https://studentsunionucl.org/forms/payment-request-form) from a Google Sheet.

Tick a checkbox next to a row in your spreadsheet and AutoTreasurer will:

1. Download the linked receipts from Google Drive.
2. Use Claude to match each receipt image/PDF to a purchase row and classify the expenditure type.
3. Drive a headed browser (Playwright) to fill the SU payment-request form, including uploading receipts.

The browser pauses before submission so you can review and submit manually.

---

## Architecture

```
Google Sheet ──(Apps Script onEdit)──▶ POST /submit ──▶ Flask server (auto_treasurer.py)
   (checkbox)         via ngrok URL                          │
                                                             ├─ Google Drive API  → download receipts
                                                             ├─ Anthropic API     → match & classify
                                                             └─ Playwright (Chromium) → fill SU form
```

- **`auto_treasurer.py`** — Flask server + automation logic.
- **`create_auth.py`** — one-time helper that opens a browser so you can log into the SU site; saves the session to `auth.json`.
- **`Apps Script/Code.js`** — the Google Apps Script bound to your spreadsheet that POSTs a row when its checkbox is ticked.
- **`start_auto_treasurer.sh`** — starts the Flask server + ngrok and copies the public URL to your clipboard.

---

## Prerequisites

- **Python 3.10+**
- **[ngrok](https://ngrok.com/download)** (to expose the local server to Google Apps Script) — and `jq` (`brew install jq`)
- An **Anthropic API key** — https://console.anthropic.com/settings/keys
- A **Google Cloud project** with the Drive API enabled (setup below)
- A **UCL SU account** with access to the payment-request form

---

## Setup

### 1. Clone and install dependencies

```bash
git clone <your-repo-url>
cd AutoTreasurer

python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
playwright install chromium webkit
```

### 2. Configure environment variables

```bash
cp .env.example .env
```

Edit `.env` and set your `ANTHROPIC_API_KEY`.

| Variable | Default | Purpose |
|----------|---------|---------|
| `ANTHROPIC_API_KEY` | — | Anthropic key. Required **unless** `ENABLE_AI_MATCHING=false`. |
| `CLAUDE_MODEL` | `claude-sonnet-4-6` | Model used for receipt matching. |
| `ENABLE_AI_MATCHING` | `true` | Set to `false`/`0`/`no`/`off` to skip the AI step (see below). |

#### Optional: disabling AI matching

By default, when a submission has more than one receipt row, Claude reads the receipt
images/PDFs and (a) matches each file to the right purchase row and (b) picks an
expenditure type from the allowed list.

Set `ENABLE_AI_MATCHING=false` to skip Claude entirely. The app then:

- pairs receipt files to purchase rows **in filename order** (row 1 ← first file, row 2 ← second file, …), and
- assigns every row the **`Miscellaneous Expenditure`** type.

This needs no `ANTHROPIC_API_KEY` and is faster, but you should make sure your receipt
links are listed in the same order as the rows, and fix expenditure types manually in the
browser before submitting. (A single-receipt submission already skips AI regardless of this flag.)

### 3. Set up your own Google Cloud project

The app reads receipts from Google Drive, so you need OAuth credentials for a Google Cloud project **you own**. The committed code expects two files — `credentials.json` and `token.json` — both of which are gitignored and **must not be committed**.

1. **Create a project**
   - Go to the [Google Cloud Console](https://console.cloud.google.com/).
   - Click the project dropdown → **New Project**. Name it (e.g. `auto-treasurer`) and create it.

2. **Enable the Google Drive API**
   - Navigate to **APIs & Services → Library**.
   - Search for **Google Drive API**, open it, and click **Enable**.

3. **Configure the OAuth consent screen**
   - Go to **APIs & Services → OAuth consent screen**.
   - Choose **External** (unless you have a Google Workspace org), and fill in the required app name and support email.
   - Add your own Google account as a **Test user** (under *Audience* / *Test users*). While the app is in "Testing", only listed test users can authorize it.
   - Scope needed: `https://www.googleapis.com/auth/drive.readonly` (read-only Drive access).

4. **Create OAuth client credentials**
   - Go to **APIs & Services → Credentials → Create Credentials → OAuth client ID**.
   - Application type: **Desktop app**.
   - Download the JSON and save it in the project root as **`credentials.json`**.

5. **Generate the access token**
   - On first run, the app will open a browser window for you to authorize access. After you approve, it writes **`token.json`** automatically.
   - If you change the OAuth scopes later, delete `token.json` and re-authorize.

> ⚠️ `credentials.json` and `token.json` contain secrets. They are listed in `.gitignore` — keep them that way.

### 4. Authenticate with the SU website

The form sits behind a UCL/Microsoft login. Run the helper to log in once and save your session:

```bash
python create_auth.py
```

A browser opens to the SU form — log in. Once detected, your session is saved to **`auth.json`** (gitignored). The main script reuses this; if it expires, the main run will prompt you to log in again and refresh it.

### 5. Set up the Google Sheet + Apps Script

1. Create a Google Sheet with a tab named **`Master`**.
2. Import [`example_sheet.csv`](./example_sheet.csv) (**File → Import → Upload → Replace current sheet**) to get the exact layout, then convert **column C** into checkboxes (**Insert → Tick box**). See the column map below.
3. Paste your ngrok URL into **cell A2** (the script reads it from there on every run).
4. Open **Extensions → Apps Script**, paste in the contents of [`Apps Script/Code.js`](./Apps%20Script/Code.js), and adjust the `sheetName` / column constants if your layout differs.
5. Add an **installable trigger** for `onEditTrigger` (Edit type) so ticking the checkbox fires the POST.

#### Spreadsheet layout

The script reads the server URL from **A2**, fires when the checkbox in **column C** is ticked (`TRUE`), and sends the 26 cells in **E:AD** of that row. Each header in row 1 is stripped of spaces/symbols to form the JSON key the server expects (e.g. `UCL Email` → `UCLEmail`, `Total Expense in £` → `TotalExpensein`).

| Col | Header (row 1)       | JSON key         | Notes |
|-----|----------------------|------------------|-------|
| A   | *(Server URL)*       | —                | ngrok URL goes in **A2** only |
| C   | Submit               | —                | Tick box; ticking it triggers submission |
| E   | Grant                | `Grant`          | `Yes` → grant account code, anything else → non-grant |
| F   | Submitter            | `Submitter`      | |
| G   | Phone number         | `Phonenumber`    | whitespace stripped on form import |
| H   | UCL Email            | `UCLEmail`       | |
| I   | Show                 | `Show`           | |
| J   | Term                 | `Term`           | |
| K   | Account Name         | `AccountName`    | |
| L   | Account Number       | `AccountNumber`  | normalized to 8 digits |
| M   | Sort Code            | `SortCode`       | dashes stripped; normalized to 6 digits |
| N   | Total Expense in £   | `TotalExpensein` | `£` stripped (not used by the server) |
| O   | R1 Expenditure       | `R1Expenditure`  | `£` stripped |
| P   | R1 Company           | `R1Company`      | |
| Q   | R1 Description       | `R1Description`  | a non-empty description marks the row as present |
| R–T | R2 Expenditure/Company/Description | `R2…` | |
| U–W | R3 Expenditure/Company/Description | `R3…` | |
| X–Z | R4 Expenditure/Company/Description | `R4…` | |
| AA–AC | R5 Expenditure/Company/Description | `R5…` | |
| AD  | Receipt Links        | `ReceiptLinks`   | comma-separated Google Drive share links |

Up to 5 receipt rows (R1–R5) are supported. Leave a row's three columns blank to omit it — processing stops at the first row with an empty description.

### 6. Run

```bash
./start_auto_treasurer.sh
```

This starts the Flask server, launches ngrok, and copies the public HTTPS URL to your clipboard. Paste that URL into **cell A2** of your sheet. Now tick a checkbox on a row — the browser will open and fill the form. Review and submit manually.

---

## Security notes

- **Never commit** `.env`, `credentials.json`, `token.json`, or `auth.json` — they hold API keys, OAuth secrets, and live login sessions. They are all gitignored.
- The Flask server runs on `127.0.0.1` and is exposed publicly via ngrok only while `start_auto_treasurer.sh` runs. The `/submit` endpoint is unauthenticated, so **only run it while you need it**, and treat the ngrok URL as a secret. Consider adding a shared-secret header check before relying on this long-term.
- `receipts/` is wiped after each run and is gitignored.

---

## Project layout

```
auto_treasurer.py        Flask server + Playwright automation
create_auth.py           One-time SU login → auth.json
Apps Script/Code.js      Google Sheets trigger script
start_auto_treasurer.sh  Launch Flask + ngrok
requirements.txt         Python dependencies
.env.example             Template for your .env
receipts/                Scratch folder (wiped each run)
```
