# ============================================================
# Google Search Console — Query + Page Export (OAuth version)
# Timeout-resistant version using requests transport
# Designed to run in Google Colab
# ============================================================

# ── Step 1: Install dependencies ────────────────────────────
!pip install google-auth-oauthlib google-api-python-client google-auth requests --quiet

# ── Step 2: Imports ─────────────────────────────────────────
import datetime
import logging
import time
import pandas as pd
import requests
from google_auth_oauthlib.flow import InstalledAppFlow
from google.auth.transport.requests import AuthorizedSession

# Suppress noisy warnings
logging.getLogger("google_auth_httplib2").setLevel(logging.ERROR)

# ── Step 3: OAuth Configuration — PASTE YOUR CREDENTIALS ────
CLIENT_CONFIG = {
    "installed": {
        "client_id":     "YOUR_CLIENT_ID.apps.googleusercontent.com",  # ← replace
        "client_secret": "YOUR_CLIENT_SECRET",                          # ← replace
        "redirect_uris": ["urn:ietf:wg:oauth:2.0:oob", "http://localhost"],
        "auth_uri":      "https://accounts.google.com/o/oauth2/auth",
        "token_uri":     "https://oauth2.googleapis.com/token"
    }
}

SCOPES = ["https://www.googleapis.com/auth/webmasters.readonly"]

# ── Step 4: Authenticate via OAuth ──────────────────────────
flow = InstalledAppFlow.from_client_config(CLIENT_CONFIG, SCOPES)
flow.redirect_uri = "urn:ietf:wg:oauth:2.0:oob"
auth_url, _ = flow.authorization_url(prompt="consent")

print("👉 Open this URL in your browser and sign in:\n")
print(auth_url)
print()

auth_code = input("Paste the authorization code here: ")
flow.fetch_token(code=auth_code)
creds = flow.credentials

# Use AuthorizedSession (requests-based) instead of httplib2
# This gives us proper timeout control
session = AuthorizedSession(creds)
print("\n✅ Authentication successful!")

# ── Step 5: Print all accessible GSC properties ─────────────
def gsc_get(session, url, **kwargs):
    """Helper to make authenticated GET requests to GSC API."""
    resp = session.get(url, timeout=60, **kwargs)
    resp.raise_for_status()
    return resp.json()

def gsc_post(session, url, body, timeout=60):
    """Helper to make authenticated POST requests to GSC API."""
    resp = session.post(url, json=body, timeout=timeout)
    resp.raise_for_status()
    return resp.json()

BASE_URL = "https://www.googleapis.com/webmasters/v3"

print("\nAccessible Search Console properties:")
sites_data = gsc_get(session, f"{BASE_URL}/sites")
for site in sites_data.get("siteEntry", []):
    print(f"  {site['siteUrl']}  ({site['permissionLevel']})")

# ── Step 6: Configuration — EDIT THESE ──────────────────────
SITE_URL    = "https://www.example.com/"   # ← replace with exact URL from above
END_DATE    = datetime.date.today() - datetime.timedelta(days=3)
START_DATE  = END_DATE - datetime.timedelta(days=16 * 30)
OUTPUT_FILE = "search_console_export"      # base filename (no extension)

API_BATCH_SIZE = 2500    # rows per API request (lower = less likely to timeout)
CSV_BATCH_SIZE = 10000   # rows per CSV file
MAX_RETRIES    = 5
RETRY_DELAY    = 15      # seconds between retries
REQUEST_TIMEOUT = 90     # seconds before a request times out

# ── Step 7: Fetch with retry logic ──────────────────────────
import urllib.parse

def fetch_page(session, site_url, start_date, end_date, start_row, row_limit, attempt=1):
    """Fetch a single page of results with retry on timeout."""
    encoded_url = urllib.parse.quote(site_url, safe="")
    endpoint    = f"{BASE_URL}/sites/{encoded_url}/searchAnalytics/query"
    body = {
        "startDate":  str(start_date),
        "endDate":    str(end_date),
        "dimensions": ["query", "page"],
        "rowLimit":   row_limit,
        "startRow":   start_row,
    }
    try:
        data = gsc_post(session, endpoint, body, timeout=REQUEST_TIMEOUT)
        return data.get("rows", [])

    except (requests.exceptions.Timeout,
            requests.exceptions.ConnectionError,
            Exception) as e:
        if attempt <= MAX_RETRIES:
            wait = RETRY_DELAY * attempt   # back off longer each retry
            print(f"  ⚠️  Error on row {start_row}: {type(e).__name__}. "
                  f"Retrying in {wait}s (attempt {attempt}/{MAX_RETRIES})...")
            time.sleep(wait)
            return fetch_page(session, site_url, start_date, end_date,
                              start_row, row_limit, attempt + 1)
        else:
            print(f"  ❌ Failed after {MAX_RETRIES} attempts at row {start_row}. Skipping page.")
            return []

# ── Step 8: Fetch all rows and save in CSV batches ──────────
def parse_rows(rows):
    return [{
        "Query":       r["keys"][0],
        "Page":        r["keys"][1],
        "Clicks":      r.get("clicks",      0),
        "Impressions": r.get("impressions",  0),
        "CTR":         round(r.get("ctr",    0) * 100, 2),
        "Position":    round(r.get("position", 0), 1),
    } for r in rows]

def fetch_and_export(session, site_url, start_date, end_date):
    start_row   = 0
    total_rows  = 0
    csv_index   = 1
    buffer      = []
    saved_files = []

    print(f"\nFetching data from {start_date} to {end_date} ...")
    print(f"  API batch size  : {API_BATCH_SIZE:,} rows per request")
    print(f"  CSV batch size  : {CSV_BATCH_SIZE:,} rows per file")
    print(f"  Request timeout : {REQUEST_TIMEOUT}s\n")

    while True:
        rows = fetch_page(session, site_url, start_date, end_date,
                          start_row, API_BATCH_SIZE)
        if not rows:
            break

        buffer.extend(parse_rows(rows))
        total_rows += len(rows)
        print(f"  Fetched {total_rows:,} rows total...")

        # Save a CSV whenever buffer hits CSV_BATCH_SIZE
        while len(buffer) >= CSV_BATCH_SIZE:
            chunk    = buffer[:CSV_BATCH_SIZE]
            buffer   = buffer[CSV_BATCH_SIZE:]
            filename = f"{OUTPUT_FILE}_part{csv_index}.csv"
            pd.DataFrame(chunk).to_csv(filename, index=False)
            print(f"  💾 Saved {filename}  ({len(chunk):,} rows)")
            saved_files.append(filename)
            csv_index += 1

        if len(rows) < API_BATCH_SIZE:
            break   # last page

        start_row += API_BATCH_SIZE
        time.sleep(1)  # pause between requests to avoid rate limiting

    # Save remaining rows
    if buffer:
        filename = f"{OUTPUT_FILE}_part{csv_index}.csv"
        pd.DataFrame(buffer).to_csv(filename, index=False)
        print(f"  💾 Saved {filename}  ({len(buffer):,} rows)")
        saved_files.append(filename)

    return total_rows, saved_files

# ── Step 9: Run ─────────────────────────────────────────────
total, files = fetch_and_export(session, SITE_URL, START_DATE, END_DATE)

if not files:
    print("⚠️  No data returned. Check your SITE_URL matches a property listed above.")
else:
    print(f"\n✅ Done! {total:,} total rows saved across {len(files)} file(s).")

    # ── Step 10: Download all CSV files ─────────────────────
    from google.colab import files as colab_files
    for f in files:
        colab_files.download(f)
        print(f"  ⬇️  Downloading {f}")
