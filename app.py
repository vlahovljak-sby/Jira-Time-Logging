from flask import Flask, request, jsonify, send_file
import os
import subprocess
import re
import json
import base64
import urllib.request
from urllib.error import HTTPError
from datetime import datetime

app = Flask(__name__)

DATA_DIR = '/app/data'
SCRIPT_PATH = '/app/upload_script.py'
ENV_FILE = '/app/.jira-env'
KNOWN_TICKETS_PATH = os.path.join(DATA_DIR, 'known_tickets.json')


def load_known_tickets():
    if os.path.isfile(KNOWN_TICKETS_PATH):
        try:
            with open(KNOWN_TICKETS_PATH, 'r', encoding='utf-8') as f:
                return json.load(f)
        except Exception:
            return {}
    return {}


def save_known_tickets(tickets_dict):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(KNOWN_TICKETS_PATH, 'w', encoding='utf-8') as f:
        json.dump(tickets_dict, f, indent=2, ensure_ascii=False)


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
            "last_used": info.get("last_used", "")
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

    env_vars = load_jira_env()
    jira_domain = env_vars.get('JIRA_DOMAIN', '').rstrip('/')
    jira_email = env_vars.get('JIRA_EMAIL', '')
    jira_token = env_vars.get('JIRA_API_TOKEN', '')

    if not all([jira_domain, jira_email, jira_token]):
        return jsonify({"error": "Jira credentials missing in .jira-env"}), 500

    auth_b64 = base64.b64encode(f"{jira_email}:{jira_token}".encode('utf-8')).decode('utf-8')
    headers = {
        "Accept": "application/json",
        "Authorization": f"Basic {auth_b64}"
    }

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

    tickets_dict[ticket_key] = {
        "summary": summary,
        "url": f"{jira_domain}/browse/{ticket_key}",
        "alias": alias,
        "pinned": False,
        "last_used": datetime.now().strftime("%Y-%m-%d")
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

    def calculate_total(content):
        total_minutes = 0
        for line in content.split('\n'):
            line = line.strip()
            if line.startswith('---'):
                break

            match = re.match(r'^#*\s*\[.*?\]\s*-\s*(.*?)\s*-', line)
            if match:
                time_str = match.group(1).lower()
                h_match = re.search(r'(\d+)h', time_str)
                m_match = re.search(r'(\d+)m', time_str)

                if h_match:
                    total_minutes += int(h_match.group(1)) * 60
                if m_match:
                    total_minutes += int(m_match.group(1))

        hours = total_minutes // 60
        minutes = total_minutes % 60

        time_parts = []
        if hours > 0:
            time_parts.append(f"{hours}h")
        if minutes > 0 or hours == 0:
            time_parts.append(f"{minutes}m")
        return " ".join(time_parts)

    if search_date:
        target_file = f"{search_date}.md"
        if target_file in files:
            with open(os.path.join(previous_logs_dir, target_file), 'r', encoding='utf-8') as f:
                content = f.read()
                results.append({
                    "date": search_date,
                    "total": calculate_total(content),
                    "content": content
                })
    else:
        for f_name in files[:12]:
            date_str = f_name.replace('.md', '')
            with open(os.path.join(previous_logs_dir, f_name), 'r', encoding='utf-8') as f:
                content = f.read()
                results.append({
                    "date": date_str,
                    "total": calculate_total(content),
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