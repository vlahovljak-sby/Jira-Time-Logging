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
DATA_DIR = '/app/data' if os.path.exists('/app/data') else os.path.join(SCRIPT_DIR, 'data')
PREVIOUS_LOGS_DIR = os.path.join(DATA_DIR, 'previous_logs')
KNOWN_TICKETS_PATH = os.path.join(DATA_DIR, 'known_tickets.json')
ENV_FILE = '/app/.jira-env' if os.path.isfile('/app/.jira-env') else os.path.join(SCRIPT_DIR, '.jira-env')

# ==========================================
# LOAD JIRA CREDENTIALS
# ==========================================
if not os.path.isfile(ENV_FILE):
    print(f"❌ Error: '{ENV_FILE}' not found.")
    sys.exit(1)

env_vars = {}
with open(ENV_FILE, 'r', encoding='utf-8') as f:
    for line in f:
        line = line.strip()
        if line and not line.startswith('#') and '=' in line:
            k, v = line.split('=', 1)
            env_vars[k.strip()] = v.strip()

jira_domain = env_vars.get('JIRA_DOMAIN', '').rstrip('/')
jira_email = env_vars.get('JIRA_EMAIL', '')
jira_token = env_vars.get('JIRA_API_TOKEN', '')

if not all([jira_domain, jira_email, jira_token]):
    print("❌ Error: Missing JIRA_DOMAIN, JIRA_EMAIL, or JIRA_API_TOKEN in .jira-env")
    sys.exit(1)

auth_b64 = base64.b64encode(f"{jira_email}:{jira_token}".encode('utf-8')).decode('utf-8')
headers = {
    "Accept": "application/json",
    "Authorization": f"Basic {auth_b64}"
}

# ==========================================
# SCAN PREVIOUS LOGS
# ==========================================
if not os.path.isdir(PREVIOUS_LOGS_DIR):
    print(f"❌ Directory not found: {PREVIOUS_LOGS_DIR}")
    sys.exit(1)

md_files = sorted([f for f in os.listdir(PREVIOUS_LOGS_DIR) if f.endswith('.md')])
discovered_tickets = {}  # { "SCRUM-42": "2026-11-28" }

for filename in md_files:
    filepath = os.path.join(PREVIOUS_LOGS_DIR, filename)
    file_date = filename[:-3]

    with open(filepath, 'r', encoding='utf-8') as f:
        lines = f.readlines()

    if lines:
        first_line = lines[0].strip()
        if re.match(r'^\d{4}-\d{2}-\d{2}$', first_line):
            file_date = first_line

    for line in lines[1:]:
        line = line.strip()
        if not line:
            continue
        if line.startswith('---'):
            break

        match = re.match(r'^#*\s*\[([A-Z]+-[0-9]+)\]', line)
        if match:
            ticket_key = match.group(1).upper()
            prev_date = discovered_tickets.get(ticket_key, "")
            if file_date > prev_date:
                discovered_tickets[ticket_key] = file_date

print(f"📂 Scanned {len(md_files)} log file(s). Found {len(discovered_tickets)} unique ticket(s).")

if not discovered_tickets:
    print("Nothing to backfill.")
    sys.exit(0)

# ==========================================
# LOAD EXISTING CACHE & FETCH SUMMARIES
# ==========================================
known_tickets = {}
if os.path.isfile(KNOWN_TICKETS_PATH):
    try:
        with open(KNOWN_TICKETS_PATH, 'r', encoding='utf-8') as f:
            known_tickets = json.load(f)
    except Exception as e:
        print(f"⚠️ Could not parse existing known_tickets.json ({e}). Starting fresh.")

today_str = datetime.now().strftime("%Y-%m-%d")
added_count = 0
updated_count = 0
failed_count = 0

# Ensure any pre-existing tickets in known_tickets.json also have created_at populated
for _, info in known_tickets.items():
    if not info.get("created_at"):
        info["created_at"] = today_str

for ticket_key, last_used_date in sorted(discovered_tickets.items()):
    existing = known_tickets.get(ticket_key)

    if existing and existing.get("summary"):
        changed = False
        if not existing.get("created_at"):
            existing["created_at"] = today_str
            changed = True
        if last_used_date > existing.get("last_used", ""):
            existing["last_used"] = last_used_date
            changed = True
        if changed:
            updated_count += 1
        print(f"⏭️  {ticket_key}: Already cached ('{existing['summary']}').")
        continue

    url = f"{jira_domain}/rest/api/2/issue/{ticket_key}?fields=summary"
    req = urllib.request.Request(url, headers=headers, method='GET')

    try:
        with urllib.request.urlopen(req) as resp:
            data = json.loads(resp.read().decode('utf-8'))
            summary = data.get('fields', {}).get('summary', '')

        if existing:
            existing["summary"] = summary
            existing["url"] = f"{jira_domain}/browse/{ticket_key}"
            if not existing.get("created_at"):
                existing["created_at"] = today_str
            existing["last_used"] = max(existing.get("last_used", ""), last_used_date)
            updated_count += 1
        else:
            known_tickets[ticket_key] = {
                "summary": summary,
                "url": f"{jira_domain}/browse/{ticket_key}",
                "alias": "",
                "pinned": False,
                "created_at": today_str,
                "last_used": last_used_date
            }
            added_count += 1

        print(f"✅ {ticket_key}: {summary} (created_at={today_str})")

    except HTTPError as e:
        print(f"⚠️  {ticket_key}: Skipped (Jira HTTP {e.code})")
        failed_count += 1
    except URLError as e:
        print(f"❌ {ticket_key}: Network error ({e.reason})")
        failed_count += 1

# ==========================================
# SAVE UPDATED CACHE
# ==========================================
os.makedirs(DATA_DIR, exist_ok=True)
with open(KNOWN_TICKETS_PATH, 'w', encoding='utf-8') as f:
    json.dump(known_tickets, f, indent=2, ensure_ascii=False)

print(f"\n🎉 Backfill finished! Added: {added_count} | Updated: {updated_count} | Skipped/Failed: {failed_count}")
print(f"💾 Saved to: {KNOWN_TICKETS_PATH}")