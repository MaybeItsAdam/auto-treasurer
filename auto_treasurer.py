import time
import io
import os
import re
from flask import Flask, request, jsonify
from playwright.sync_api import sync_playwright, expect
import pathlib
import threading
import webbrowser
from pydantic import BaseModel, ValidationError, field_validator
import uuid
import concurrent.futures
from PIL import Image
from pillow_heif import register_heif_opener
import json

from dotenv import load_dotenv

from create_auth import create_safari_auth_state

from google.auth.transport.requests import Request
from google.oauth2.credentials import Credentials
from google_auth_oauthlib.flow import InstalledAppFlow
from googleapiclient.discovery import build
from googleapiclient.http import MediaIoBaseDownload
from google.auth.exceptions import RefreshError
import anthropic
import base64

# Load environment variables from .env file
load_dotenv()

auth_lock = threading.Lock()

# GET A CREDENTIALS FROM https://console.cloud.google.com/apis/credentials?hl=en&project=auto-treasurer
# NAME IT credentials.json, delete the token.json

# if not logged into the SU page

class Receipt(BaseModel):
    expenditure: float
    company: str
    description: str
    type: str = ""
    filename: str = ""

    @field_validator("expenditure", mode="before")
    @classmethod
    def parse_expenditure(cls, value):
        """Accept UK/EU/US-style numeric strings (e.g. 5,08 or 1,234.56)."""
        if isinstance(value, (int, float)):
            return float(value)

        if isinstance(value, str):
            cleaned = value.strip().replace(" ", "")
            # Keep only digits, separators and a leading minus sign.
            cleaned = re.sub(r"[^0-9,.\-]", "", cleaned)
            if not cleaned:
                raise ValueError("expenditure cannot be empty")

            comma_count = cleaned.count(",")
            dot_count = cleaned.count(".")

            if comma_count and dot_count:
                # If both separators exist, whichever appears last is likely decimal.
                if cleaned.rfind(",") > cleaned.rfind("."):
                    cleaned = cleaned.replace(".", "").replace(",", ".")
                else:
                    cleaned = cleaned.replace(",", "")
            elif comma_count:
                # If comma appears once and looks like decimal fraction, treat as decimal.
                if comma_count == 1 and len(cleaned.split(",")[-1]) in (1, 2):
                    cleaned = cleaned.replace(",", ".")
                else:
                    cleaned = cleaned.replace(",", "")
            # dot-only values are already parseable

            return float(cleaned)

        raise ValueError("expenditure must be numeric")


# If modifying these scopes, delete the file token.json.
SCOPES = ["https://www.googleapis.com/auth/drive.readonly"]

ALLOWED_EXTENSIONS = {".pdf", ".png", ".jpg", ".jpeg", ".gif"}
IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".gif", ".webp"}
UPLOAD_EXTENSIONS = IMAGE_EXTENSIONS | {".pdf"}
MAX_UPLOAD_BYTES = 10 * 1024 * 1024  # Form rejects uploads larger than 10 MB.
UPLOAD_MAX_RETRIES = 5
UPLOAD_RETRY_BASE_DELAY_SECONDS = 2
ENABLE_SPLIT_SCREEN = False
DEFAULT_CLAUDE_MODEL = "claude-sonnet-4-6"
CLAUDE_MODEL = os.getenv("CLAUDE_MODEL", DEFAULT_CLAUDE_MODEL).strip() or DEFAULT_CLAUDE_MODEL

# Expenditure type assigned to every row when AI matching is skipped.
DEFAULT_EXPENDITURE_TYPE = "Miscellaneous Expenditure"

# Receipt-to-row matching uses Claude by default. Set ENABLE_AI_MATCHING to one of
# 0/false/no/off in the environment to skip the Claude call entirely: receipts are
# then paired to rows in filename order and every row gets DEFAULT_EXPENDITURE_TYPE.
# No ANTHROPIC_API_KEY is needed when AI matching is disabled.
ENABLE_AI_MATCHING = os.getenv("ENABLE_AI_MATCHING", "true").strip().lower() not in ("0", "false", "no", "off")

TYPES_OF_EXPENDITURE_LIST = [
  "Miscellaneous Expenditure",
  "Tour Costs",
  "Kit Expenditure",
  "Publicity Costs",
  "Speakers/Workshops",
  "Coach/Instructor",
  "Equipment Maintenance",
  "Equipment Purchase",
  "Productions Costs",
  "Facility Hire",
  "Transport",
  "Competition Entry",
  "Match Officials",
  "Additional Grant",
  "Friends Trust"
]

app = Flask(__name__)


class ReceiptMatch(BaseModel):
    id: int
    expenditure: float
    company: str
    description: str
    type: str
    filename: str


class ReceiptMatches(BaseModel):
    receipts: list[ReceiptMatch]

def normalize_banking_number(value, length: int, field_name: str) -> str:
    """
    Normalize bank fields to digits-only and preserve/restore leading zeros.
    Accepts strings with spaces/dashes and numeric inputs.
    """
    if value is None:
        return ""

    raw = str(value).strip()
    if not raw:
        return ""

    # Handle common case where numeric JSON values arrive as floats like 1234.0.
    if isinstance(value, float) and value.is_integer():
        raw = str(int(value))

    digits = re.sub(r"\D", "", raw)
    if not digits:
        print(f"⚠️ {field_name}: no digits found in value '{value}'.")
        return ""

    if len(digits) > length:
        print(f"⚠️ {field_name}: got {len(digits)} digits, trimming to last {length}.")
        digits = digits[-length:]

    return digits.zfill(length)

def compress_image_to_max_size(file_path: pathlib.Path, max_bytes: int = MAX_UPLOAD_BYTES) -> pathlib.Path:
    """If file_path is larger than max_bytes, re-encode as JPEG at progressively lower
    quality/scale until it fits. Returns the resulting file path (extension may change to .jpg)."""
    try:
        current_size = file_path.stat().st_size
    except OSError:
        return file_path

    if current_size <= max_bytes:
        return file_path

    print(f"Compressing {file_path.name} ({current_size / (1024*1024):.2f} MB > {max_bytes / (1024*1024):.0f} MB)")

    try:
        img = Image.open(file_path)
    except Exception as e:
        print(f"  Could not open {file_path.name} for compression: {e}")
        return file_path

    if img.mode in ("RGBA", "P", "LA"):
        img = img.convert("RGB")

    original_size = img.size
    quality = 85
    scale = 1.0
    buffer = io.BytesIO()

    while True:
        buffer = io.BytesIO()
        if scale < 1.0:
            new_size = (
                max(int(original_size[0] * scale), 100),
                max(int(original_size[1] * scale), 100),
            )
            working = img.resize(new_size, Image.Resampling.LANCZOS)
        else:
            working = img
        working.save(buffer, format="JPEG", quality=quality, optimize=True)
        size = buffer.tell()

        if size <= max_bytes:
            break

        if quality > 40:
            quality -= 10
        elif scale > 0.25:
            scale *= 0.75
            quality = 75
        else:
            print(f"  ⚠️ Could not compress below target. Final size: {size / (1024*1024):.2f} MB")
            break

    target_path = file_path.with_suffix(".jpg")
    with open(target_path, "wb") as f:
        f.write(buffer.getvalue())

    if target_path != file_path:
        try:
            file_path.unlink()
        except OSError:
            pass

    final_size = target_path.stat().st_size
    print(f"  -> {target_path.name} ({final_size / (1024*1024):.2f} MB)")
    return target_path


def preprocess_receipts_folder():
    """Compress any image over MAX_UPLOAD_BYTES. PDFs are kept as-is so they upload as PDFs."""
    receipts_directory = pathlib.Path("receipts")
    if not receipts_directory.is_dir():
        return

    for file_path in list(receipts_directory.iterdir()):
        if file_path.is_file() and file_path.suffix.lower() in IMAGE_EXTENSIONS:
            compress_image_to_max_size(file_path)


def wipe_receipts_folder():
    """Deletes all files within the 'receipts' sub-directory."""

    # Define the path to the 'receipts' folder relative to the script
    receipts_dir = pathlib.Path("receipts")

    try:
        # Check if the directory exists
        if not receipts_dir.is_dir():
            print(f"Directory '{receipts_dir}' not found. Nothing to delete.")
            return

        print(f"Scanning '{receipts_dir}' for files to delete...")

        # Iterate over all items in the directory
        for item in receipts_dir.iterdir():
            # Check if the item is a file (and not a sub-directory)
            if item.is_file():
                try:
                    item.unlink() # Delete the file
                    print(f"  Deleted: {item.name}")
                except Exception as e:
                    print(f"  Error deleting {item.name}: {e}")

        print("Finished wiping files from the receipts folder.")

    except Exception as e:
        print(f"An unexpected error occurred: {e}")

def assign_receipts_in_order(receipts: list[Receipt], media_files: list[pathlib.Path]) -> list[Receipt]:
    """Deterministic fallback used when AI matching is disabled.

    Pairs receipt files to purchase rows by sorted filename order (row i gets
    media_files[i]) and assigns every row DEFAULT_EXPENDITURE_TYPE. No Claude
    call is made.
    """
    result: list[Receipt] = []
    for i, original in enumerate(receipts):
        rc = original.model_copy()
        rc.type = DEFAULT_EXPENDITURE_TYPE
        rc.filename = media_files[i].name if i < len(media_files) else ""
        result.append(rc)
    return result


def organise_receipts(receipts: list[Receipt]) -> list[Receipt]:
    """
    Send purchase records and receipt files (images + PDFs) to Claude.
    Claude matches each receipt to a purchase record and picks an expenditure type.
    PDFs are sent natively as document blocks; images are resized + JPEG-compressed.

    If ENABLE_AI_MATCHING is false, the Claude call is skipped entirely and
    receipts are paired to rows in filename order via assign_receipts_in_order.
    """

    image_mime_types = {
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".png": "image/png",
        ".gif": "image/gif",
        ".webp": "image/webp",
    }

    receipts_directory = pathlib.Path('receipts')

    if not receipts_directory.is_dir():
        print(f"Error: Directory '{receipts_directory}' not found.")
        raise Exception(f"Directory '{receipts_directory}' not found.")

    media_files = sorted(
        [f for f in receipts_directory.iterdir()
         if f.is_file() and f.suffix.lower() in (set(image_mime_types) | {".pdf"})],
        key=lambda p: p.name.lower(),
    )

    # If AI matching is disabled, skip Claude entirely and pair by filename order.
    if not ENABLE_AI_MATCHING:
        print("🔕 AI matching disabled (ENABLE_AI_MATCHING) - pairing receipts to rows in filename order.")
        return assign_receipts_in_order(receipts, media_files)

    # SHORTCUT: If there is only 1 receipt row, skip AI matching entirely.
    if len(receipts) == 1:
        print("Single receipt row detected - skipping AI analysis")
        receipt = receipts[0]
        receipt.type = DEFAULT_EXPENDITURE_TYPE
        if media_files:
            receipt.filename = media_files[0].name
        return [receipt]

    file_names: list[str] = []
    content_blocks: list[dict] = []
    MAX_DIMENSION = 1536

    for file_path in media_files:
        suffix = file_path.suffix.lower()
        try:
            if suffix == ".pdf":
                with open(file_path, "rb") as f:
                    pdf_b64 = base64.standard_b64encode(f.read()).decode("utf-8")
                content_blocks.append({
                    "type": "document",
                    "source": {
                        "type": "base64",
                        "media_type": "application/pdf",
                        "data": pdf_b64,
                    },
                })
                content_blocks.append({"type": "text", "text": f"^ Filename: {file_path.name}"})
                file_names.append(file_path.name)
            elif suffix in image_mime_types:
                img = Image.open(file_path)
                if img.mode in ('RGBA', 'P'):
                    img = img.convert('RGB')
                if max(img.size) > MAX_DIMENSION:
                    ratio = MAX_DIMENSION / max(img.size)
                    new_size = (int(img.size[0] * ratio), int(img.size[1] * ratio))
                    img = img.resize(new_size, Image.Resampling.LANCZOS)
                    print(f"  Resized {file_path.name} to {new_size}")
                buffer = io.BytesIO()
                img.save(buffer, format='JPEG', quality=85)
                buffer.seek(0)
                img_b64 = base64.standard_b64encode(buffer.read()).decode('utf-8')
                content_blocks.append({
                    "type": "image",
                    "source": {
                        "type": "base64",
                        "media_type": "image/jpeg",
                        "data": img_b64,
                    },
                })
                content_blocks.append({"type": "text", "text": f"^ Filename: {file_path.name}"})
                file_names.append(file_path.name)
        except Exception as e:
            print(f"  Error processing {file_path.name}: {e}")

    print(receipts)
    purchase_records = [{"id": i, **r.model_dump()} for i, r in enumerate(receipts)]

    prompt = f"""You are analyzing receipts (images and PDFs) to match them with purchase records.

TASK: Match each receipt to its corresponding purchase record based on:
1. The TOTAL AMOUNT on the receipt (match to expenditure field)
2. The STORE/COMPANY NAME visible on the receipt (match to company field)
3. The items purchased (should align with description)

PURCHASE RECORDS TO MATCH:
{json.dumps(purchase_records, indent=2)}

RECEIPT FILENAMES (each file is followed by a "^ Filename: ..." text block):
{file_names}

ALLOWED EXPENDITURE TYPES (pick the most appropriate for each):
{TYPES_OF_EXPENDITURE_LIST}

INSTRUCTIONS:
1. Carefully analyze each receipt
2. Find the total amount and store name
3. Match it to the purchase record with the same expenditure amount and company
4. Assign the correct filename to each matched purchase record (must exactly match one of the filenames above)
5. Choose the most appropriate expenditure type from the allowed list
6. Include the purchase record 'id' in every returned object
7. Return one match for each purchase record"""

    client = anthropic.Anthropic()

    try:
        if not content_blocks:
            print("No receipt files found – classifying expenditure types via text-only AI.")
            text_prompt = (
                f"Classify each purchase record into the most appropriate expenditure type.\n\n"
                f"PURCHASE RECORDS:\n{json.dumps(purchase_records, indent=2)}\n\n"
                f"ALLOWED TYPES: {TYPES_OF_EXPENDITURE_LIST}\n\n"
                f"Return one entry per purchase record with id, expenditure, company, "
                f"description, type (from allowed list), and filename (empty string)."
            )
            response = client.messages.parse(
                model=CLAUDE_MODEL,
                max_tokens=2048,
                messages=[{"role": "user", "content": text_prompt}],
                output_format=ReceiptMatches,
            )
            type_map: dict[int, str] = {}
            for item in response.parsed_output.receipts:
                if 0 <= item.id < len(receipts):
                    type_map[item.id] = item.type if item.type in TYPES_OF_EXPENDITURE_LIST else "Miscellaneous Expenditure"
            result = []
            for i, r in enumerate(receipts):
                rc = r.model_copy()
                rc.type = type_map.get(i, "Miscellaneous Expenditure")
                rc.filename = ""
                result.append(rc)
            return result

        message_content = [{"type": "text", "text": prompt}] + content_blocks
        response = client.messages.parse(
            model=CLAUDE_MODEL,
            max_tokens=4096,
            messages=[{"role": "user", "content": message_content}],
            output_format=ReceiptMatches,
        )

        match_map: dict[int, ReceiptMatch] = {}
        for item in response.parsed_output.receipts:
            if 0 <= item.id < len(receipts) and item.id not in match_map:
                match_map[item.id] = item

        final_receipts: list[Receipt] = []
        matched = 0
        for i, original in enumerate(receipts):
            match = match_map.get(i)
            if match:
                receipt_type = match.type if match.type in TYPES_OF_EXPENDITURE_LIST else "Miscellaneous Expenditure"
                filename = match.filename if match.filename in file_names else ""
                final_receipts.append(Receipt(
                    expenditure=original.expenditure,
                    company=original.company,
                    description=original.description,
                    type=receipt_type,
                    filename=filename,
                ))
                matched += 1
            else:
                fallback = original.model_copy()
                if fallback.type not in TYPES_OF_EXPENDITURE_LIST:
                    fallback.type = "Miscellaneous Expenditure"
                final_receipts.append(fallback)

        print(f"Matched {matched}/{len(receipts)} receipt rows across {len(file_names)} files.")
        return final_receipts

    except Exception as e:
        print(f"Error generating content: {e}")
        return []

def download_receipt(url):
    """
    Downloads a receipt from a Google Drive URL and saves it
    with a 5-character unique ID as the filename inside the 'receipts' folder.
    """
    # Create the 'receipts' directory if it doesn't exist.
    pathlib.Path("receipts").mkdir(exist_ok=True)

    creds = None
    with auth_lock:
      if os.path.exists("token.json"):
        creds = Credentials.from_authorized_user_file("token.json", SCOPES)

      must_reauth = False
      if not creds or not creds.valid:
        if creds and creds.expired and creds.refresh_token:
            try:
                print("Credentials expired, attempting to refresh...")
                creds.refresh(Request())
            except RefreshError as e:
                print(f"Token refresh failed ({e}). Forcing re-authentication.")
                must_reauth = True
        else:
            must_reauth = True

        if must_reauth:
            print("Running local server for re-authentication...")
            flow = InstalledAppFlow.from_client_secrets_file(
                "credentials.json", SCOPES
            )
            creds = flow.run_local_server(port=0)

        with open("token.json", "w") as token:
            token.write(creds.to_json())

    try:
        service = build("drive", "v3", credentials=creds)

        file_id_match = re.search(r"([a-zA-Z0-9_-]{32,})", url)
        if not file_id_match:
            print("Error: Invalid Google Drive URL.")
            return ""
        file_id = file_id_match.group(1)

        # --- Get metadata to find the original filename's extension ---
        file_metadata = service.files().get(fileId=file_id, fields='name').execute()
        original_filename = file_metadata.get('name', 'file')

        # --- Generate new filename with a 5-character UUID ---
        short_uuid = str(uuid.uuid4())[:5]
        file_extension = pathlib.Path(original_filename).suffix
        new_filename = f"{short_uuid}{file_extension}"

        # Construct the full local file path.
        output_filepath = pathlib.Path("receipts") / new_filename

        # --- Download the file content ---
        request = service.files().get_media(fileId=file_id)
        fh = io.BytesIO()
        downloader = MediaIoBaseDownload(fh, request)

        done = False
        while not done:
            status, done = downloader.next_chunk()
            if status:
                print(f"Download {int(status.progress() * 100)}%.", end='\r')

        fh.seek(0)

        with open(output_filepath, 'wb') as f:
            f.write(fh.read())

        webbrowser.open(url, new=2)
        print(f"\nFile '{output_filepath}' downloaded successfully. ✅")

        # check if ends in .heic
        if output_filepath.suffix.lower() == '.heic':
          register_heif_opener()
          print("File is in .heic format.")
          # Convert .heic to .jpg using PIL
          heic_img = Image.open(output_filepath)
          jpg_path = output_filepath.with_suffix('.jpg')
          heic_img.save(jpg_path, 'JPEG', quality=90)
          print("Converted .heic to .jpg")
          # Delete original HEIC file to avoid duplicates
          output_filepath.unlink()
          output_filepath = jpg_path

        return str(output_filepath)

    except Exception as e:
        print(f"An error occurred: {e}")
        return ""

def run_auto_treasurer(data):
    print(data)

    if not isinstance(data, dict):
        raise ValueError("Input payload must be a JSON object.")

    # 1. Download Receipts
    receipt_links = data.get("ReceiptLinks", "")
    links = [link.strip() for link in receipt_links.split(',') if link.strip()]
    threads = []
    for link in links:
        thread = threading.Thread(target=download_receipt, args=(link,))
        threads.append(thread)
        thread.start()

    # 2. Prepare Auth
    auth_file = 'auth.json'
    has_auth_file = os.path.exists(auth_file) and os.path.getsize(auth_file) > 50

    # 3. Prepare Data Objects
    receipts : list[Receipt] = []
    description = f"Expenses from {data.get('Show', '')} during {data.get('Term', '')}:\n"
    for i in range(1,6):
        row_description = str(data.get(f"R{i}Description", "")).strip()
        row_company = str(data.get(f"R{i}Company", "")).strip()
        row_expenditure = data.get(f"R{i}Expenditure")

        if row_description:
            description += row_description + " from " + row_company + ".\n"
            try:
                receipts.append(Receipt(
                    expenditure=row_expenditure,
                    description=row_description,
                    company=row_company
                ))
            except ValidationError as e:
                print(f"Skipping invalid receipt row R{i}: {e}")
        else:
            break

    for thread in threads:
        thread.join()

    if not receipts:
        raise ValueError("No valid receipt rows were provided.")

    # Convert PDFs to images and compress any file over the form's 10 MB upload limit.
    preprocess_receipts_folder()

    grant_val="N"
    if data.get("Grant", "") == "Yes":
        grant_val = "G"

    # 4. Start Playwright
    try:
        with sync_playwright() as p:
            with concurrent.futures.ThreadPoolExecutor() as executor:
                # Process receipts in background while browser loads
                organised_receipts_future = executor.submit(organise_receipts, receipts)

                # Browser Setup
                if ENABLE_SPLIT_SCREEN:
                    # Keep this path optional; default launch is more reliable on macOS/threaded runs.
                    browser = p.chromium.launch(
                        headless=False,
                        args=['--window-size=900,980', '--window-position=980,20'],
                        timeout=60000
                    )
                else:
                    browser = p.chromium.launch(headless=False, timeout=60000)

                # Load context with cookies if they exist
                if has_auth_file:
                    print("📂 Loading saved session cookies...")
                    context = browser.new_context(storage_state=auth_file, no_viewport=True)
                else:
                    print("⚠️ No auth file found. Starting fresh session.")
                    context = browser.new_context(no_viewport=True)

                page = context.new_page()
                target_url = "https://studentsunionucl.org/forms/payment-request-form"

                print(f"Navigating to: {target_url}")
                page.goto(target_url)
                page.wait_for_load_state("domcontentloaded")

                # --- AGGRESSIVE LOGIN CHECK ---
                # We check if the MAIN form element (Description box) is visible.
                # If NOT, we assume we are logged out.

                is_logged_in = page.locator('textarea[id="edit-description"]').is_visible()

                if not is_logged_in:
                    print("\n🔴 Not logged in (Cookies expired or invalid).")

                    # Try to find the login button and click it automatically
                    # UCL SU usually has "Log in" or "Log in with UCL ID"
                    try:
                        login_button = page.locator('a', has_text=re.compile(r"Log in", re.IGNORECASE)).first
                        if login_button.is_visible():
                            print("🖱️  Clicking 'Log in' button automatically...")
                            login_button.click()
                        else:
                            print("⚠️  Could not find 'Log in' button. Please navigate to login manually.")
                    except Exception as e:
                        print("⚠️  Error clicking login button:", e)

                    print("\n⏳ WAITING FOR USER INPUT: Please complete the Microsoft/UCL Login in the opened window.")
                    print("   The script will resume automatically once it detects the form page.")

                    # Wait indefinitely until the description field appears (signaling successful redirect back to form)
                    page.wait_for_selector('textarea[id="edit-description"]', timeout=0)

                    print("✅ Login Successful! Saving new session cookies for next time...")
                    context.storage_state(path=auth_file)
                else:
                    print("✅ Session Valid. Proceeding automatically.")

                # --- FORM FILLING STARTS HERE ---

                description_input = page.locator('textarea[id="edit-description"]')
                description_input.fill(description)

                payable_to_field = page.locator('[data-drupal-selector="edit-payable-to"]')
                payable_to_field.fill(data.get("AccountName", ""))

                payee_phone_num_field = page.locator('[id="edit-payee-phone-number"]')
                payee_phone_num_field.fill(data.get("Phonenumber", ""))

                payee_email_field = page.locator('[data-drupal-selector="edit-payee-ucl-email-address"]')
                payee_email_field.fill(data.get("UCLEmail", ""))

                acct_num_field = page.locator('[id="edit-account-number"]')
                acct_num_field.click()
                acct_num = normalize_banking_number(data.get("AccountNumber", ""), 8, "AccountNumber")
                if acct_num:
                    acct_num_field.fill("")
                    acct_num_field.press_sequentially(acct_num)

                acct_sort_code_field = page.locator('[id="edit-sort-code"]')
                acct_sort_code_field.click()
                sort_code = normalize_banking_number(data.get("SortCode", ""), 6, "SortCode")
                if sort_code:
                    acct_sort_code_field.fill("")
                    acct_sort_code_field.press_sequentially(sort_code)

                payee_details_changed_field = page.locator('[id="edit-payee-details-changed"]')
                payee_details_changed_field.select_option(value="No")

                # Add form rows based on how many uploadable files we actually have.
                file_count = sum(
                    1 for f in pathlib.Path("receipts").iterdir()
                    if f.is_file() and f.suffix.lower() in UPLOAD_EXTENSIONS
                )
                no_of_receipts = max(file_count, len(receipts), 1)

                if no_of_receipts > 1:
                    num_more = page.locator('[data-drupal-selector="edit-purchases-add-more-items"]')
                    num_more.fill(str(no_of_receipts-1))

                    add_button = page.locator('[id="edit-purchases-add-submit"]')
                    add_button.click()

                    page.wait_for_selector('[data-drupal-selector="edit-purchases-items-1"]')

                organised_receipts = organised_receipts_future.result()

            # go through receipts
            # 1. Get a locator for ALL the purchase rows at once.
            # This selector targets table rows within the tbody of the purchases table.
            # You may need to adjust it slightly if your HTML isn't a table.
            row_selector = '[data-drupal-selector="edit-purchases-items"] tbody tr'
            purchase_rows = page.locator(row_selector)

            # 2. Add a crucial wait to ensure the rows have loaded on the page.
            print(f"Found {purchase_rows.count()} receipt rows to fill.")
            expect(purchase_rows.first).to_be_visible()

            # 3. Loop through your data and fill each row.
            for i, receipt in enumerate(organised_receipts):
                print(f"--> Processing row {i + 1} for receipt: {receipt.filename}")

                # Get the locator for the specific row we are working on.
                row = purchase_rows.nth(i)

                # -- Type of Expenditure (Chosen Dropdown) --
                # Click the visible <a> tag inside the chosen container for this row.
                print("selecting expenditure type")
                expenditure_dropdown = row.locator("div.chosen-container a.chosen-single")
                expenditure_dropdown.click()
                print("finding search input")
                search_input = page.locator("div.chosen-drop .chosen-search-input[aria-expanded='true']")
                search_input.press_sequentially(receipt.type)
                search_input.press("Enter")

                # -- Grant or Non-Grant (Standard Dropdown) --
                # Find the <select> element within the row.
                print("selecting grant type")
                grant_field = row.locator('select[data-drupal-selector*="-account-code-cc"]')
                grant_field.select_option(value=grant_val)

                # -- The Cost --
                # Find the number input within the row.
                print("filling cost")
                cost_field = row.locator('input[data-drupal-selector*="-net"]')
                cost_field.fill(str(receipt.expenditure))

                # -- The Receipt File --
                if not receipt.filename:
                    print(f"  ℹ️ No receipt image for row {i+1}, skipping upload.")
                    continue

                print("uploading receipt")
                file_path = pathlib.Path(f"receipts/{receipt.filename}").resolve()

                # Check if file exists before attempting upload
                if not file_path.exists():
                    print(f"  ⚠️ File not found: {file_path}, skipping upload.")
                    continue

                print(f"  File found: {file_path} ({file_path.stat().st_size} bytes)")

                # Upload file with retries and validation
                print(f"  Uploading file: {receipt.filename}")
                upload_success = False
                for attempt in range(1, UPLOAD_MAX_RETRIES + 1):
                    try:
                        # Re-locate on each attempt in case DOM re-rendered after AJAX.
                        file_input = row.locator('input[type="file"][data-drupal-selector*="-receipt-upload"]')
                        file_input.first.set_input_files(str(file_path))

                        # Wait for async upload work to settle.
                        try:
                            row.locator(".ajax-progress, .throbber").first.wait_for(state="visible", timeout=3000)
                            row.locator(".ajax-progress, .throbber").first.wait_for(state="hidden", timeout=30000)
                        except Exception:
                            # Spinner may not appear on every upload path.
                            pass

                        page.wait_for_load_state("networkidle", timeout=30000)
                        time.sleep(2)

                        # Validate no obvious form error appeared in this row.
                        error_markers = row.locator(".messages--error, .form-item--error-message")
                        if error_markers.count() > 0:
                            raise Exception("Form reported an upload error in the purchase row.")

                        upload_success = True
                        print(f"  Upload complete ✅ (attempt {attempt}/{UPLOAD_MAX_RETRIES})")
                        break
                    except Exception as e:
                        print(f"  ⚠️ Upload attempt {attempt}/{UPLOAD_MAX_RETRIES} failed: {e}")
                        if attempt < UPLOAD_MAX_RETRIES:
                            wait_seconds = UPLOAD_RETRY_BASE_DELAY_SECONDS * attempt
                            print(f"  Retrying in {wait_seconds}s...")
                            time.sleep(wait_seconds)

                if not upload_success:
                    print(f"  ❌ Upload failed after {UPLOAD_MAX_RETRIES} attempts: {receipt.filename}")

            page.pause()

            context.close()
            browser.close()

        print("Automation finished.")
    except Exception as e:
        print(f"An error occurred: {e}")
    finally:
        wipe_receipts_folder()

@app.route('/submit', methods=['POST'])
def trigger_script():
    """Receives the request and starts the automation in a new thread."""
    try:
        data = request.get_json(silent=True)
        if not isinstance(data, dict):
            return jsonify({"status": "error", "message": "Invalid JSON payload."}), 400
        thread = threading.Thread(target=run_auto_treasurer, args=(data,))
        thread.start()

        return jsonify({"status": "success", "message": "Playwright script started."}), 200
    except Exception as e:
        return jsonify({"status": "error", "message": str(e)}), 500

def test_form_filling():
    # Dummy payload for local testing. Replace the placeholders with your own
    # test data and Google Drive receipt links. Do NOT commit real names,
    # emails, phone numbers, or bank details.
    data = {
        "Grant": "No",
        "Submitter": "Test Submitter",
        "Phonenumber": "+440000000000",
        "UCLEmail": "test@ucl.ac.uk",
        "Show": "Example Show",
        "Term": "Last Academic Year 24/25",
        "AccountName": "Test Account",
        "AccountNumber": 12345678,
        "SortCode": 123456,
        "TotalExpensein": 527.64,
        "R1Expenditure": 66.52,
        "R1Company": "Example Company 1",
        "R1Description": "Example description 1",
        "R2Expenditure": 100,
        "R2Company": "Example Company 2",
        "R2Description": "Example description 2",
        "R3Expenditure": 252,
        "R3Company": "Example Company 3",
        "R3Description": "Example description 3",
        "R4Expenditure": 80,
        "R4Company": "Example Company 4",
        "R4Description": "Example description 4",
        "R5Expenditure": 29.12,
        "R5Company": "Example Company 5",
        "R5Description": "Example description 5",
        "ReceiptLinks": "https://drive.google.com/open?id=YOUR_FILE_ID_1, https://drive.google.com/open?id=YOUR_FILE_ID_2"
    }
    run_auto_treasurer(data)

if __name__ == '__main__':
    app.run(host='127.0.0.1', port=1893)
    print("Server listening for form submissions")
    # test_form_filling()
