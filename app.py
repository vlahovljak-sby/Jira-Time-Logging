from flask import Flask, request, jsonify, send_file
from concurrent.futures import ThreadPoolExecutor, as_completed
import os
import subprocess
import re
import json
import csv
import base64
import urllib.request
import urllib.parse
from urllib.error import HTTPError, URLError
from datetime import datetime, timedelta

app = Flask(__name__)

DATA_DIR = '/app/data'
SCRIPT_PATH = '/app/upload_script.py'
ENV_FILE = '/app/.jira-env'
KNOWN_TICKETS_PATH = os.path.join(DATA_DIR, 'known_tickets.json')
SPRINT_TICKETS_PATH = os.path.join(DATA_DIR, 'sprint_tickets.json')

# ==========================================
# SPRINT SYNC EXCLUSION RULES (EDITABLE)
# ==========================================
# Regex patterns matched against issue keys (case-insensitive)
EXCLUDED_SPRINT_KEY_PATTERNS = [
    r'^INC-.+',
]

# Issue type names to exclude (case-insensitive match against fields.issuetype.name)
EXCLUDED_SPRINT_ISSUE_TYPES = [
    'Sub-task',
    'Subtask',
    'Testcase',
    'Test Case',
    'Test',
]

# When True, excludes any issue where fields.issuetype.subtask is True (and via JQL subtaskIssueTypes())
EXCLUDE_ALL_SUBTASKS = True


def is_sprint_issue_excluded(issue):
    key = str(issue.get('key', '')).strip().upper()
    if not key:
        return True

    for pattern in EXCLUDED_SPRINT_KEY_PATTERNS:
        if re.match(pattern, key, re.IGNORECASE):
            return True

    fields = issue.get('fields') or {}
    issuetype = fields.get('issuetype') or {}

    if EXCLUDE_ALL_SUBTASKS and bool(issuetype.get('subtask', False)):
        return True

    type_name = str(issuetype.get('name', '')).strip().lower()
    if type_name and type_name in {t.strip().lower() for t in EXCLUDED_SPRINT_ISSUE_TYPES}:
        return True

    return False


def load_json_file(path):
    if os.path.isfile(path):
        try:
            with open(path, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_json_file(path, data_dict):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(path, 'w', encoding='utf-8') as f:
        json.dump(data_dict, f, indent=2, ensure_ascii=False)


def load_known_tickets():
    return load_json_file(KNOWN_TICKETS_PATH)


def save_known_tickets(tickets_dict):
    save_json_file(KNOWN_TICKETS_PATH, tickets_dict)


def load_sprint_tickets():
    return load_json_file(SPRINT_TICKETS_PATH)


def save_sprint_tickets(tickets_dict):
    save_json_file(SPRINT_TICKETS_PATH, tickets_dict)


def load_jira_env():
    env_vars = {}
    local_env = os.path.join(os.path.dirname(os.path.abspath(__file__)), '.jira-env')
    env_path = ENV_FILE if os.path.isfile(ENV_FILE) else local_env
    if os.path.isfile(env_path):
        with open(env_path, 'r', encoding='utf-8') as f:
            for line in f:
                line = line.strip()
                if line and not line.startswith('#') and '=' in line:
                    k, v = line.split('=', 1)
                    env_vars[k.strip()] = v.strip()
    return env_vars


def parse_jira_boards(raw_boards):
    if not raw_boards or not raw_boards.strip():
        return []

    raw = raw_boards.strip()
    if raw.startswith('[') and raw.endswith(']'):
        try:
            parsed = json.loads(raw)
            if isinstance(parsed, list):
                return [str(b).strip() for b in parsed if str(b).strip()]
        except Exception:
            pass

    reader = csv.reader([raw], skipinitialspace=True)
    row = next(reader, [])
    boards = []
    for item in row:
        cleaned = item.strip().strip('"').strip("'").strip()
        if cleaned:
            boards.append(cleaned)
    return boards


def get_jira_auth_and_domain():
    env_vars = load_jira_env()
    jira_domain = env_vars.get('JIRA_DOMAIN', '').rstrip('/')
    jira_email = env_vars.get('JIRA_EMAIL', '')
    jira_token = env_vars.get('JIRA_API_TOKEN', '')

    if not all([jira_domain, jira_email, jira_token]):
        return None, None, env_vars

    auth_b64 = base64.b64encode(f"{jira_email}:{jira_token}".encode('utf-8')).decode('utf-8')
    headers = {
        "Accept": "application/json",
        "Authorization": f"Basic {auth_b64}"
    }
    return jira_domain, headers, env_vars


def parse_markdown_minutes(content):
    """Returns total logged minutes in a local markdown log file."""
    total_minutes = 0
    for line in content.split('\n'):
        line = line.strip()
        if line.startswith('---'):
            break

        match = re.match(r'^#*\s*\[.*?\]\s*-\s*(.*?)\s*-', line)
        if match:
            time_str = match.group(1).lower()
            d_match = re.search(r'(\d+)\s*d', time_str)
            h_match = re.search(r'(\d+)\s*h', time_str)
            m_match = re.search(r'(\d+)\s*m', time_str)

            if d_match:
                total_minutes += int(d_match.group(1)) * 8 * 60
            if h_match:
                total_minutes += int(h_match.group(1)) * 60
            if m_match:
                total_minutes += int(m_match.group(1))
    return total_minutes


def format_minutes(total_minutes):
    hours = total_minutes // 60
    minutes = total_minutes % 60
    parts = []
    if hours > 0:
        parts.append(f"{hours}h")
    if minutes > 0 or hours == 0:
        parts.append(f"{minutes}m")
    return " ".join(parts)


@app.route('/')
def index():
    return send_file('index.html')


@app.route('/favicon.svg')
def favicon():
    return send_file('favicon.svg', mimetype='image/svg+xml')


@app.route('/manifest.json')
def manifest():
    return jsonify({
        "name": "Jira Time Logger",
        "short_name": "Jira Logger",
        "start_url": "/",
        "display": "standalone",
        "background_color": "#ffffff",
        "theme_color": "#0052cc",
        "icons": [
            {
                "src": "/favicon.svg",
                "sizes": "192x192 512x512 any",
                "type": "image/svg+xml",
                "purpose": "any maskable"
            }
        ]
    })


# ==========================================
# ACTIVE SPRINT TICKETS ENDPOINTS
# ==========================================
@app.route('/sprint-tickets', methods=['GET'])
def get_sprint_tickets():
    env_vars = load_jira_env()
    configured_boards = parse_jira_boards(env_vars.get('JIRA_BOARDS', ''))

    sprint_dict = load_sprint_tickets()
    ticket_list = []
    for key, info in sprint_dict.items():
        raw_boards = info.get("boards")
        if isinstance(raw_boards, list):
            boards = [str(b) for b in raw_boards if str(b).strip()]
        elif info.get("board"):
            boards = [str(info["board"])]
        else:
            boards = []

        ticket_list.append({
            "key": key,
            "summary": info.get("summary", ""),
            "url": info.get("url", ""),
            "alias": info.get("alias", ""),
            "pinned": bool(info.get("pinned", False)),
            "boards": boards
        })

    pinned = sorted([t for t in ticket_list if t["pinned"]], key=lambda x: x["key"])
    unpinned = sorted([t for t in ticket_list if not t["pinned"]], key=lambda x: x["key"])
    return jsonify({
        "boards": configured_boards,
        "tickets": pinned + unpinned
    })


@app.route('/sprint-tickets/sync', methods=['POST'])
def sync_sprint_tickets():
    jira_domain, headers, env_vars = get_jira_auth_and_domain()
    if not jira_domain or not headers:
        return jsonify({
            "error": "Jira credentials (JIRA_DOMAIN, JIRA_EMAIL, JIRA_API_TOKEN) missing in .jira-env"
        }), 500

    boards = parse_jira_boards(env_vars.get('JIRA_BOARDS', ''))
    if not boards:
        return jsonify({
            "error": "Required field JIRA_BOARDS is missing or empty in .jira-env.\nExample: JIRA_BOARDS=Filter for Falcons SCRUM Board, Filter for Meteor SCRUM Board"
        }), 400

    def fetch_board_issues(board_name):
        safe_board = board_name.replace('"', '\\"')
        jql_clauses = [
            f'filter = "{safe_board}"',
            'sprint in openSprints()',
        ]
        if EXCLUDE_ALL_SUBTASKS:
            jql_clauses.append('issuetype NOT IN subtaskIssueTypes()')

        jql = ' AND '.join(jql_clauses)
        encoded_jql = urllib.parse.quote(jql, safe='')
        search_url = (
            f"{jira_domain}/rest/api/3/search/jql"
            f"?maxResults=200&fields=summary,issuetype&jql={encoded_jql}"
        )
        req = urllib.request.Request(search_url, headers=headers, method='GET')
        with urllib.request.urlopen(req) as resp:
            payload = json.loads(resp.read().decode('utf-8'))
            return board_name, payload.get('issues', [])

    board_results = {}
    max_workers = min(len(boards), 8)

    try:
        with ThreadPoolExecutor(max_workers=max_workers) as executor:
            future_to_board = {executor.submit(fetch_board_issues, b): b for b in boards}
            for future in as_completed(future_to_board):
                b_name = future_to_board[future]
                try:
                    _, issues = future.result()
                    board_results[b_name] = issues
                except HTTPError as e:
                    err_body = e.read().decode('utf-8', errors='replace')
                    return jsonify({
                        "error": f"Jira HTTP {e.code} for board '{b_name}': {err_body}"
                    }), 502
                except URLError as e:
                    return jsonify({
                        "error": f"Network error for board '{b_name}': {e.reason}"
                    }), 502
    except Exception as e:
        return jsonify({"error": str(e)}), 500

    old_sprint = load_sprint_tickets()
    new_sprint = {}

    for board_name in boards:
        issues = board_results.get(board_name, [])
        for issue in issues:
            if is_sprint_issue_excluded(issue):
                continue

            key = str(issue.get('key', '')).strip().upper()
            summary = (issue.get('fields') or {}).get('summary', '')

            if key not in new_sprint:
                prev_entry = old_sprint.get(key, {})
                new_sprint[key] = {
                    "summary": summary,
                    "url": f"{jira_domain}/browse/{key}",
                    "alias": prev_entry.get('alias', ''),
                    "pinned": bool(prev_entry.get('pinned', False)),
                    "boards": [board_name]
                }
            else:
                if board_name not in new_sprint[key]["boards"]:
                    new_sprint[key]["boards"].append(board_name)
                if summary:
                    new_sprint[key]["summary"] = summary

    save_sprint_tickets(new_sprint)
    return jsonify({
        "status": "success",
        "count": len(new_sprint),
        "boards": boards
    })


@app.route('/sprint-tickets/<ticket_key>', methods=['PATCH'])
def update_sprint_ticket(ticket_key):
    ticket_key = ticket_key.strip().upper()
    sprint_dict = load_sprint_tickets()

    if ticket_key not in sprint_dict:
        return jsonify({"error": "Sprint ticket not found"}), 404

    data = request.json or {}
    if 'alias' in data:
        sprint_dict[ticket_key]['alias'] = str(data['alias']).strip()
    if 'pinned' in data:
        sprint_dict[ticket_key]['pinned'] = bool(data['pinned'])

    save_sprint_tickets(sprint_dict)
    return jsonify({"status": "success"})


@app.route('/sprint-tickets/<ticket_key>', methods=['DELETE'])
def delete_sprint_ticket(ticket_key):
    ticket_key = ticket_key.strip().upper()
    sprint_dict = load_sprint_tickets()

    if ticket_key in sprint_dict:
        del sprint_dict[ticket_key]
        save_sprint_tickets(sprint_dict)
        return jsonify({"status": "success"})
    return jsonify({"error": "Sprint ticket not found"}), 404


# ==========================================
# SAVED TICKETS ENDPOINTS
# ==========================================
@app.route('/tickets', methods=['GET'])
def get_tickets():
    tickets_dict = load_known_tickets()
    ticket_list = []
    for key, info in tickets_dict.items():
        ticket_list.append({
            "key": key,
            "summary": info.get("summary", ""),
            "url": info.get("url", ""),
            "alias": info.get("alias", ""),
            "pinned": bool(info.get("pinned", False)),
            "last_used": info.get("last_used", ""),
            "created_at": info.get("created_at", info.get("last_used", ""))
        })

    pinned = sorted(
        [t for t in ticket_list if t["pinned"]],
        key=lambda x: (x["last_used"], x["key"]),
        reverse=True
    )
    unpinned = sorted(
        [t for t in ticket_list if not t["pinned"]],
        key=lambda x: (x["last_used"], x["key"]),
        reverse=True
    )
    return jsonify(pinned + unpinned)


@app.route('/tickets', methods=['POST'])
def add_ticket_manually():
    data = request.json or {}
    ticket_key = data.get('key', '').strip().upper()
    alias = data.get('alias', '').strip()

    if not re.match(r'^[A-Z]+-[0-9]+$', ticket_key):
        return jsonify({"error": "Invalid ticket format (expected e.g. SCRUM-42)."}), 400

    tickets_dict = load_known_tickets()
    if ticket_key in tickets_dict:
        return jsonify({"error": f"{ticket_key} is already saved."}), 400

    jira_domain, headers, _ = get_jira_auth_and_domain()
    if not jira_domain or not headers:
        return jsonify({"error": "Jira credentials missing in .jira-env"}), 500

    check_url = f"{jira_domain}/rest/api/2/issue/{ticket_key}?fields=summary"
    req = urllib.request.Request(check_url, headers=headers, method='GET')

    try:
        with urllib.request.urlopen(req) as resp:
            issue_data = json.loads(resp.read().decode('utf-8'))
            summary = issue_data.get('fields', {}).get('summary', '')
    except HTTPError as e:
        if e.code == 404:
            return jsonify({"error": f"Ticket {ticket_key} not found in Jira."}), 404
        return jsonify({"error": f"Jira HTTP {e.code}"}), 502
    except Exception as e:
        return jsonify({"error": str(e)}), 500

    today_str = datetime.now().strftime("%Y-%m-%d")
    tickets_dict[ticket_key] = {
        "summary": summary,
        "url": f"{jira_domain}/browse/{ticket_key}",
        "alias": alias,
        "pinned": False,
        "created_at": today_str,
        "last_used": today_str
    }
    save_known_tickets(tickets_dict)
    return jsonify({"status": "success"})


@app.route('/tickets/<ticket_key>', methods=['PATCH'])
def update_ticket(ticket_key):
    ticket_key = ticket_key.strip().upper()
    tickets_dict = load_known_tickets()

    if ticket_key not in tickets_dict:
        return jsonify({"error": "Ticket not found"}), 404

    data = request.json or {}
    if 'alias' in data:
        tickets_dict[ticket_key]['alias'] = str(data['alias']).strip()
    if 'pinned' in data:
        tickets_dict[ticket_key]['pinned'] = bool(data['pinned'])

    save_known_tickets(tickets_dict)
    return jsonify({"status": "success"})


@app.route('/tickets/<ticket_key>', methods=['DELETE'])
def delete_ticket(ticket_key):
    ticket_key = ticket_key.strip().upper()
    tickets_dict = load_known_tickets()

    if ticket_key in tickets_dict:
        del tickets_dict[ticket_key]
        save_known_tickets(tickets_dict)
        return jsonify({"status": "success"})
    return jsonify({"error": "Ticket not found"}), 404


# ==========================================
# DATE-RANGE TIME SUMMARY (LOCAL + JIRA FALLBACK)
# ==========================================
@app.route('/time-summary', methods=['GET'])
def time_summary():
    from_str = (request.args.get('from') or '').strip()
    to_str = (request.args.get('to') or '').strip()

    try:
        start_dt = datetime.strptime(from_str, '%Y-%m-%d').date()
        end_dt = datetime.strptime(to_str, '%Y-%m-%d').date()
    except ValueError:
        return jsonify({"error": "Please provide valid 'from' and 'to' dates (YYYY-MM-DD)."}), 400

    if start_dt > end_dt:
        return jsonify({"error": "'From' date must be on or before 'To' date."}), 400

    if (end_dt - start_dt).days > 366:
        return jsonify({"error": "Date range cannot exceed 366 days."}), 400

    previous_logs_dir = os.path.join(DATA_DIR, 'previous_logs')
    all_dates = []
    cur = start_dt
    while cur <= end_dt:
        all_dates.append(cur)
        cur += timedelta(days=1)

    local_minutes_by_date = {}
    missing_dates = []

    for d_obj in all_dates:
        d_str = d_obj.strftime('%Y-%m-%d')
        md_path = os.path.join(previous_logs_dir, f'{d_str}.md')
        if os.path.isfile(md_path):
            with open(md_path, 'r', encoding='utf-8') as f:
                local_minutes_by_date[d_str] = parse_markdown_minutes(f.read())
        else:
            missing_dates.append(d_str)

    jira_minutes_by_date = {}
    used_jira = False

    if missing_dates:
        used_jira = True
        jira_domain, headers, env_vars = get_jira_auth_and_domain()
        if not jira_domain or not headers:
            return jsonify({
                "error": "Some dates are not logged locally and Jira credentials are missing in .jira-env."
            }), 500

        jira_email = env_vars.get('JIRA_EMAIL', '').strip().lower()

        current_account_id = None
        try:
            myself_req = urllib.request.Request(
                f"{jira_domain}/rest/api/3/myself",
                headers=headers,
                method='GET'
            )
            with urllib.request.urlopen(myself_req) as resp:
                myself_data = json.loads(resp.read().decode('utf-8'))
                current_account_id = myself_data.get('accountId')
        except HTTPError as e:
            err_body = e.read().decode('utf-8', errors='replace')
            return jsonify({"error": f"Jira /myself HTTP {e.code}: {err_body}"}), 502
        except URLError as e:
            return jsonify({"error": f"Network error contacting Jira: {e.reason}"}), 502

        query_from = min(missing_dates)
        query_to = max(missing_dates)
        jql = (
            f'worklogAuthor = currentUser() '
            f'AND worklogDate >= "{query_from}" '
            f'AND worklogDate <= "{query_to}"'
        )
        encoded_jql = urllib.parse.quote(jql, safe='')

        issues = []
        next_page_token = None

        try:
            while True:
                search_url = (
                    f"{jira_domain}/rest/api/3/search/jql"
                    f"?maxResults=200&fields=worklog&jql={encoded_jql}"
                )
                if next_page_token:
                    search_url += f"&nextPageToken={urllib.parse.quote(next_page_token, safe='')}"

                req = urllib.request.Request(search_url, headers=headers, method='GET')
                with urllib.request.urlopen(req) as resp:
                    payload = json.loads(resp.read().decode('utf-8'))

                batch = payload.get('issues', [])
                issues.extend(batch)

                next_page_token = payload.get('nextPageToken')
                if not next_page_token or payload.get('isLast', True):
                    break
        except HTTPError as e:
            err_body = e.read().decode('utf-8', errors='replace')
            return jsonify({"error": f"Jira search HTTP {e.code}: {err_body}"}), 502
        except URLError as e:
            return jsonify({"error": f"Network error searching Jira worklogs: {e.reason}"}), 502

        missing_set = set(missing_dates)
        jira_seconds_by_date = {}

        def fetch_full_issue_worklogs(issue_key):
            all_wls = []
            start_at = 0
            while True:
                wl_url = f"{jira_domain}/rest/api/3/issue/{issue_key}/worklog?startAt={start_at}&maxResults=100"
                wl_req = urllib.request.Request(wl_url, headers=headers, method='GET')
                with urllib.request.urlopen(wl_req) as wl_resp:
                    wl_data = json.loads(wl_resp.read().decode('utf-8'))
                page_wls = wl_data.get('worklogs', [])
                all_wls.extend(page_wls)
                total = wl_data.get('total', len(all_wls))
                start_at += len(page_wls)
                if start_at >= total or not page_wls:
                    break
            return all_wls

        for issue in issues:
            issue_key = issue.get('key')
            wl_container = (issue.get('fields') or {}).get('worklog') or {}
            worklogs = wl_container.get('worklogs') or []
            total_wls = wl_container.get('total', len(worklogs))

            if issue_key and total_wls > len(worklogs):
                try:
                    worklogs = fetch_full_issue_worklogs(issue_key)
                except Exception:
                    pass

            for wl in worklogs:
                author = wl.get('author') or {}
                author_id = author.get('accountId')
                author_email = (author.get('emailAddress') or '').strip().lower()

                if current_account_id:
                    if author_id != current_account_id:
                        continue
                elif jira_email and author_email and author_email != jira_email:
                    continue

                started_str = wl.get('started') or ''
                if len(started_str) < 10:
                    continue
                wl_date = started_str[:10]

                if wl_date in missing_set:
                    secs = int(wl.get('timeSpentSeconds') or 0)
                    jira_seconds_by_date[wl_date] = jira_seconds_by_date.get(wl_date, 0) + secs

        for d_str, secs in jira_seconds_by_date.items():
            jira_minutes_by_date[d_str] = round(secs / 60)

    local_total_minutes = sum(local_minutes_by_date.values())
    jira_total_minutes = sum(jira_minutes_by_date.values())
    grand_total_minutes = local_total_minutes + jira_total_minutes

    breakdown = []
    for d_obj in all_dates:
        d_str = d_obj.strftime('%Y-%m-%d')
        if d_str in local_minutes_by_date:
            mins = local_minutes_by_date[d_str]
            breakdown.append({
                "date": d_str,
                "minutes": mins,
                "formatted": format_minutes(mins),
                "source": "local"
            })
        elif d_str in jira_minutes_by_date and jira_minutes_by_date[d_str] > 0:
            mins = jira_minutes_by_date[d_str]
            breakdown.append({
                "date": d_str,
                "minutes": mins,
                "formatted": format_minutes(mins),
                "source": "jira"
            })

    if not used_jira:
        source_mode = "local"
    elif local_minutes_by_date:
        source_mode = "hybrid"
    else:
        source_mode = "jira"

    return jsonify({
        "from": from_str,
        "to": to_str,
        "source": source_mode,
        "total_minutes": grand_total_minutes,
        "total_formatted": format_minutes(grand_total_minutes),
        "total_decimal_hours": round(grand_total_minutes / 60.0, 2),
        "local_formatted": format_minutes(local_total_minutes),
        "jira_formatted": format_minutes(jira_total_minutes),
        "days_with_time": len([b for b in breakdown if b["minutes"] > 0]),
        "breakdown": breakdown
    })


# ==========================================
# CLEANUP OLD LOGS & SAVED TICKETS
# ==========================================
@app.route('/cleanup', methods=['POST'])
def cleanup_old_data():
    data = request.json or {}
    cutoff_date = (data.get('before_date') or '').strip()
    clear_logs = bool(data.get('clear_logs', True))
    clear_tickets = bool(data.get('clear_tickets', True))
    keep_pinned = bool(data.get('keep_pinned', True))

    if not re.match(r'^\d{4}-\d{2}-\d{2}$', cutoff_date):
        return jsonify({"error": "Invalid cutoff date. Expected YYYY-MM-DD."}), 400

    try:
        datetime.strptime(cutoff_date, '%Y-%m-%d')
    except ValueError:
        return jsonify({"error": "Invalid calendar date."}), 400

    deleted_logs = []
    deleted_tickets = []

    if clear_logs:
        previous_logs_dir = os.path.join(DATA_DIR, 'previous_logs')
        if os.path.isdir(previous_logs_dir):
            for fname in sorted(os.listdir(previous_logs_dir)):
                if not fname.endswith('.md'):
                    continue
                file_date = fname[:-3]
                if re.match(r'^\d{4}-\d{2}-\d{2}$', file_date) and file_date < cutoff_date:
                    try:
                        os.remove(os.path.join(previous_logs_dir, fname))
                        deleted_logs.append(file_date)
                    except Exception:
                        pass

    if clear_tickets:
        known_tickets = load_known_tickets()
        keys_to_remove = []

        for key, info in known_tickets.items():
            if keep_pinned and info.get('pinned'):
                continue

            created_date = (info.get('created_at') or info.get('last_used') or '').strip()
            if re.match(r'^\d{4}-\d{2}-\d{2}$', created_date) and created_date < cutoff_date:
                keys_to_remove.append(key)

        for key in keys_to_remove:
            del known_tickets[key]
            deleted_tickets.append(key)

        if keys_to_remove:
            save_known_tickets(known_tickets)

    return jsonify({
        "status": "success",
        "before_date": cutoff_date,
        "deleted_logs_count": len(deleted_logs),
        "deleted_logs": deleted_logs,
        "deleted_tickets_count": len(deleted_tickets),
        "deleted_tickets": deleted_tickets
    })


# ==========================================
# HISTORY & SUBMIT ENDPOINTS
# ==========================================
@app.route('/history', methods=['GET'])
def history():
    search_date = request.args.get('date')
    previous_logs_dir = os.path.join(DATA_DIR, 'previous_logs')

    if not os.path.exists(previous_logs_dir):
        return jsonify([])

    files = [f for f in os.listdir(previous_logs_dir) if f.endswith('.md')]
    files.sort(reverse=True)

    results = []

    if search_date:
        target_file = f"{search_date}.md"
        if target_file in files:
            with open(os.path.join(previous_logs_dir, target_file), 'r', encoding='utf-8') as f:
                content = f.read()
                mins = parse_markdown_minutes(content)
                results.append({
                    "date": search_date,
                    "total": format_minutes(mins),
                    "content": content
                })
    else:
        for f_name in files[:12]:
            date_str = f_name.replace('.md', '')
            with open(os.path.join(previous_logs_dir, f_name), 'r', encoding='utf-8') as f:
                content = f.read()
                mins = parse_markdown_minutes(content)
                results.append({
                    "date": date_str,
                    "total": format_minutes(mins),
                    "content": content
                })

    return jsonify(results)


@app.route('/submit', methods=['POST'])
def submit():
    data = request.json or {}
    date = data.get('date')
    entries = data.get('entries', [])
    notes = data.get('notes', '').strip()

    if not date or not entries:
        return jsonify({"error": "Missing data"}), 400

    previous_logs_dir = os.path.join(DATA_DIR, 'previous_logs')
    os.makedirs(DATA_DIR, exist_ok=True)
    os.makedirs(previous_logs_dir, exist_ok=True)

    content = f"{date}\n\n"
    for entry in entries:
        ticket_clean = entry['ticket'].strip().upper()
        dur_clean = entry['duration'].strip()
        desc_clean = entry['desc'].strip()
        content += f"[{ticket_clean}] - {dur_clean} - {desc_clean}\n"

    if notes:
        content += f"\n---\n\n{notes}\n"

    time_logging_path = os.path.join(DATA_DIR, 'Time Logging.md')
    date_logging_path = os.path.join(previous_logs_dir, f'{date}.md')

    if os.path.exists(date_logging_path):
        return jsonify({
            "status": "error",
            "output": f"❌ Error: A log for {date} already exists.\n\nTo submit again, you must delete {date}.md from the previous_logs folder."
        })

    with open(time_logging_path, 'w', encoding='utf-8') as f:
        f.write(content)

    script_output = "Script not found."
    script_success = False

    if os.path.exists(SCRIPT_PATH):
        try:
            result = subprocess.run(['python', SCRIPT_PATH], capture_output=True, text=True)
            script_output = (result.stdout or '') + (result.stderr or '')
            script_success = (result.returncode == 0)
        except Exception as e:
            script_output = f"Execution error: {str(e)}"
            script_success = False

    if script_success:
        with open(date_logging_path, 'w', encoding='utf-8') as f:
            f.write(content)
        return jsonify({
            "status": "success",
            "output": script_output
        })
    else:
        if os.path.exists(time_logging_path):
            os.remove(time_logging_path)

        return jsonify({
            "status": "error",
            "output": script_output
        })


if __name__ == '__main__':
    app.run(host='0.0.0.0', port=5000)