import os
import sys
import re
import json
import base64
import urllib.request
from urllib.error import HTTPError, URLError
from datetime import datetime

# ==========================================
# CONFIGURATION
# ==========================================
SCRIPT_DIR = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(SCRIPT_DIR, 'data')

if os.path.exists(DATA_DIR):
    MARKDOWN_PATH = os.path.join(DATA_DIR, 'Time Logging.md')
    KNOWN_TICKETS_PATH = os.path.join(DATA_DIR, 'known_tickets.json')
else:
    MARKDOWN_PATH = os.path.join(SCRIPT_DIR, 'Time Logging.md')
    KNOWN_TICKETS_PATH = os.path.join(SCRIPT_DIR, 'known_tickets.json')

ENV_FILE = os.path.join(SCRIPT_DIR, '.jira-env')


def load_known_tickets():
    if os.path.isfile(KNOWN_TICKETS_PATH):
        try:
            with open(KNOWN_TICKETS_PATH, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_known_tickets(tickets_dict):
    target_dir = os.path.dirname(KNOWN_TICKETS_PATH)
    if target_dir:
        os.makedirs(target_dir, exist_ok=True)
    with open(KNOWN_TICKETS_PATH, 'w', encoding='utf-8') as f:
        json.dump(tickets_dict, f, indent=2, ensure_ascii=False)


# ==========================================
# LOAD ENVIRONMENT VARIABLES
# ==========================================
if not os.path.isfile(ENV_FILE):
    print(f"❌ Error: Jira environment file '{ENV_FILE}' not found!\n")
    print("Create the file with the following content:")
    print("JIRA_DOMAIN=https://your-company.atlassian.net")
    print("JIRA_EMAIL=your-email@example.com")
    print("JIRA_API_TOKEN=your-api-token")
    print("JIRA_BOARDS=Filter for Falcons SCRUM Board, Filter for Meteor SCRUM Board")
    sys.exit(1)

with open(ENV_FILE, 'r', encoding='utf-8') as f:
    for line in f:
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            key, val = line.split('=', 1)
            os.environ[key.strip()] = val.strip()

# ==========================================
# VALIDATE JIRA CONFIGURATION
# ==========================================
jira_domain = os.environ.get('JIRA_DOMAIN', '').strip()
jira_email = os.environ.get('JIRA_EMAIL', '').strip()
jira_api_token = os.environ.get('JIRA_API_TOKEN', '').strip()

if not jira_domain:
    print("❌ Error: JIRA_DOMAIN is not configured.")
    sys.exit(1)
if not jira_email:
    print("❌ Error: JIRA_EMAIL is not configured.")
    sys.exit(1)
if not jira_api_token:
    print("❌ Error: JIRA_API_TOKEN is not configured.")
    sys.exit(1)

jira_domain = jira_domain.rstrip("/")

# ==========================================
# CHECK MARKDOWN FILE
# ==========================================
if not os.path.isfile(MARKDOWN_PATH):
    print(f"❌ Error: Markdown file not found at '{MARKDOWN_PATH}'!")
    sys.exit(1)

# ==========================================
# READ WORKLOG DATE
# ==========================================
with open(MARKDOWN_PATH, 'r', encoding='utf-8') as f:
    lines = f.readlines()

if not lines:
    print("❌ Error: Markdown file is empty.")
    sys.exit(1)

first_line = lines[0].strip()
date_match = re.match(r'^([0-9]{4}-[0-9]{2}-[0-9]{2})$', first_line)

if date_match:
    worklog_date = date_match.group(1)
    try:
        dt = datetime.strptime(f"{worklog_date} 01:00:00", "%Y-%m-%d %H:%M:%S")
        local_tz = datetime.now().astimezone().tzinfo
        dt = dt.replace(tzinfo=local_tz)
        started = dt.strftime("%Y-%m-%dT%H:%M:%S.000%z")

        if not dt.strftime("%z"):
            started = dt.strftime("%Y-%m-%dT%H:%M:%S.000+0000")

        print(f"Using worklog date: {started}")
    except ValueError:
        print(f"❌ Error: Invalid date '{worklog_date}'.")
        sys.exit(1)
else:
    print("❌ First line must contain a date in format YYYY-MM-DD")
    sys.exit(1)

# ==========================================
# CREATE AUTHENTICATION HEADER
# ==========================================
auth_string = f"{jira_email}:{jira_api_token}"
auth_base64 = base64.b64encode(auth_string.encode('utf-8')).decode('utf-8')

headers = {
    "Accept": "application/json",
    "Content-Type": "application/json",
    "Authorization": f"Basic {auth_base64}"
}

# ==========================================
# PARSE ENTRIES
# ==========================================
worklog_entries = []

for line in lines[1:]:
    line = line.strip()
    if not line:
        continue

    if line.startswith('---'):
        print("Reached notes section. Stopping ticket parsing.")
        break

    match = re.match(r'^#*\s*\[([A-Z]+-[0-9]+)\]\s*-\s*([0-9]+[mhd](?:\s*[0-9]+[mhd])*)\s*-\s*(.*)$', line)
    if match:
        worklog_entries.append({
            "ticket": match.group(1),
            "timeSpent": match.group(2),
            "comment": match.group(3)
        })
    else:
        print(f"❌ Syntax Error: Line does not match expected format:\n   '{line}'")
        print("Aborting before validation or logging.")
        sys.exit(1)

if not worklog_entries:
    print("No worklog entries found to process.")
    sys.exit(0)

# ==========================================
# PRE-VALIDATE TICKETS & FETCH SUMMARIES
# ==========================================
unique_tickets = sorted(list({entry['ticket'] for entry in worklog_entries}))
fetched_summaries = {}

print(f"\n🔍 Pre-validating {len(unique_tickets)} unique ticket(s)...")

for ticket in unique_tickets:
    check_url = f"{jira_domain}/rest/api/2/issue/{ticket}?fields=summary"
    req = urllib.request.Request(check_url, headers=headers, method='GET')

    try:
        with urllib.request.urlopen(req) as response:
            if response.getcode() != 200:
                print(f"❌ Ticket validation failed for '{ticket}'. HTTP Status: {response.getcode()}")
                print("⛔ Aborting without logging any work.")
                sys.exit(1)

            issue_data = json.loads(response.read().decode('utf-8'))
            summary = issue_data.get('fields', {}).get('summary', '')
            fetched_summaries[ticket] = summary
    except HTTPError as e:
        if e.code == 404:
            print(f"❌ Ticket '{ticket}' does NOT exist in Jira (HTTP 404).")
        else:
            error_body = e.read().decode('utf-8')
            print(f"❌ Error validating ticket '{ticket}' (HTTP {e.code}): {error_body}")
        print("⛔ Aborting: No time logs were committed.")
        sys.exit(1)
    except URLError as e:
        print(f"❌ Network error while validating ticket '{ticket}': {e.reason}")
        print("⛔ Aborting: No time logs were committed.")
        sys.exit(1)

print("✅ All tickets verified successfully.\n")

# ==========================================
# COMMIT WORKLOGS
# ==========================================
print("🚀 Committing worklogs...")
has_errors = False
known_tickets = load_known_tickets()
cache_updated = False
today_str = datetime.now().strftime("%Y-%m-%d")

for entry in worklog_entries:
    ticket = entry['ticket']
    time_spent = entry['timeSpent']
    comment = entry['comment']

    print(f"Logging {time_spent} to {ticket}: '{comment}'...")

    payload = {
        "timeSpent": time_spent,
        "started": started,
        "comment": comment
    }
    payload_data = json.dumps(payload).encode('utf-8')
    jira_url = f"{jira_domain}/rest/api/2/issue/{ticket}/worklog"
    req = urllib.request.Request(jira_url, data=payload_data, headers=headers, method='POST')

    try:
        with urllib.request.urlopen(req) as response:
            if response.getcode() == 201:
                print(f"✅ Successfully logged work for {ticket}.")

                if ticket not in known_tickets:
                    known_tickets[ticket] = {
                        "summary": fetched_summaries.get(ticket, ""),
                        "url": f"{jira_domain}/browse/{ticket}",
                        "alias": "",
                        "pinned": False,
                        "created_at": today_str,
                        "last_used": worklog_date
                    }
                    print(f"💾 Saved new ticket '{ticket}' to known tickets cache.")
                else:
                    if fetched_summaries.get(ticket):
                        known_tickets[ticket]["summary"] = fetched_summaries[ticket]
                    known_tickets[ticket]["url"] = f"{jira_domain}/browse/{ticket}"
                    if not known_tickets[ticket].get("created_at"):
                        known_tickets[ticket]["created_at"] = today_str
                    known_tickets[ticket]["last_used"] = max(
                        known_tickets[ticket].get("last_used", ""), worklog_date
                    )
                cache_updated = True
            else:
                print(f"❌ Failed to log work for {ticket}. HTTP Status: {response.getcode()}")
                has_errors = True
    except HTTPError as e:
        error_body = e.read().decode('utf-8')
        print(f"❌ Failed to log work for {ticket}. HTTP Status: {e.code}")
        print(f"   Jira Error: {error_body}")
        has_errors = True
    except Exception as e:
        print(f"❌ Failed to log work for {ticket}. Error: {str(e)}")
        has_errors = True

if cache_updated:
    save_known_tickets(known_tickets)

# ==========================================
# FINISH
# ==========================================
if has_errors:
    print("\nCompleted with errors.")
    sys.exit(1)
else:
    print("\nDone. All successful!")
    sys.exit(0)