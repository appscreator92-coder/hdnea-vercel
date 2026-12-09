
import os
import re
import json
import base64
import threading
import requests

from datetime import datetime
from zoneinfo import ZoneInfo
from concurrent.futures import ThreadPoolExecutor, as_completed
from http.server import BaseHTTPRequestHandler

# ==========================================
# CONFIGURATION
# ==========================================

SOURCE_URL = (
    "https://raw.githubusercontent.com/"
    "appscreator92-coder/index/refs/heads/main/jnew7.json"
)

GITHUB_REPO = "appscreator92-coder/jstar"
GITHUB_BRANCH = "main"
GITHUB_FILE = "hdnea_tokens.json"

GITHUB_TOKEN = os.getenv("GITHUB_TOKEN", "")
UPDATE_SECRET = os.getenv("UPDATE_SECRET", "")

MAX_WORKERS = 10
TIMEOUT = 15
RETRIES = 1

IST = ZoneInfo("Asia/Kolkata")

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 Chrome/120.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/json,*/*",
    "Referer": "https://b4uplay.com/"
}

thread_local = threading.local()


# ==========================================
# DIRECT CONNECTION
# ==========================================

def get_session():

    if not hasattr(thread_local, "session"):

        s = requests.Session()

        # Do not use system proxy variables
        s.trust_env = False

        s.headers.update(HEADERS)

        thread_local.session = s

    return thread_local.session


# ==========================================
# TIME
# ==========================================

def timestamp():

    return datetime.now(IST).strftime(
        "%Y-%m-%d %H:%M:%S IST"
    )


# ==========================================
# EXTRACT VARIABLES
# ==========================================

def extract_variable(text, name):

    patterns = [
        rf'\b{re.escape(name)}\s*=\s*"([^"]*)"',
        rf"\b{re.escape(name)}\s*=\s*'([^']*)'",
        rf'\b{re.escape(name)}\s*:\s*"([^"]*)"',
        rf"\b{re.escape(name)}\s*:\s*'([^']*)'"
    ]

    for pattern in patterns:

        match = re.search(pattern, text)

        if match:
            return match.group(1).strip()

    return ""


def extract_boolean(text, name):

    match = re.search(
        rf"\b{re.escape(name)}\s*[:=]\s*(true|false)\b",
        text,
        re.I
    )

    if match:
        return match.group(1).lower() == "true"

    return None


# ==========================================
# GET CHANNELS
# ==========================================

def get_channels():

    response = requests.get(
        SOURCE_URL,
        headers=HEADERS,
        timeout=TIMEOUT,
        proxies={"http": None, "https": None}
    )

    response.raise_for_status()

    data = response.json()

    if not isinstance(data, list):
        raise ValueError("Invalid source JSON")

    channels = []

    for item in data:

        if not isinstance(item, dict):
            continue

        cid = str(item.get("id", "")).strip()

        if not cid:
            continue

        channels.append({
            "id": cid,
            "name": str(item.get("name", cid)).strip()
        })

    return channels


# ==========================================
# FETCH ONE CHANNEL
# ==========================================

def fetch_channel(channel):

    url = (
        "https://b4uplay.com/api/vizha/play.php"
        f"?id={channel['id']}"
    )

    session = get_session()

    for attempt in range(RETRIES + 1):

        try:

            response = session.get(
                url,
                timeout=TIMEOUT,
                allow_redirects=True
            )

            response.raise_for_status()

            body = response.text

            blocked = extract_boolean(
                body, "IS_GEO_BLOCKED"
            )

            stream = extract_variable(
                body, "STREAM_URL"
            )

            error = extract_variable(
                body, "fetchError"
            )

            if blocked is True:

                return {
                    "channel_id": channel["id"],
                    "channel_name": channel["name"],
                    "status": "geo_blocked",
                    "http_code": response.status_code,
                    "error": error or "Geo restricted"
                }

            if not stream:

                return {
                    "channel_id": channel["id"],
                    "channel_name": channel["name"],
                    "status": "failed",
                    "http_code": response.status_code,
                    "error": error or "Stream URL not found"
                }

            if not stream.startswith(("http://", "https://")):

                return {
                    "channel_id": channel["id"],
                    "channel_name": channel["name"],
                    "status": "failed",
                    "http_code": response.status_code,
                    "error": "Invalid stream URL"
                }

            return {
                "channel_id": channel["id"],
                "channel_name": channel["name"],
                "status": "success",
                "http_code": response.status_code,
                "final_url": stream
            }

        except requests.RequestException as e:

            if attempt < RETRIES:
                continue

            return {
                "channel_id": channel["id"],
                "channel_name": channel["name"],
                "status": "failed",
                "http_code": getattr(
                    getattr(e, "response", None),
                    "status_code",
                    0
                ),
                "error": str(e)
            }

        except Exception as e:

            return {
                "channel_id": channel["id"],
                "channel_name": channel["name"],
                "status": "failed",
                "http_code": 0,
                "error": str(e)
            }


# ==========================================
# FETCH ALL CHANNELS
# ==========================================

def fetch_all(channels):

    successful = []
    blocked = []
    failed = []

    total = len(channels)
    completed = 0

    with ThreadPoolExecutor(
        max_workers=MAX_WORKERS
    ) as executor:

        futures = {
            executor.submit(fetch_channel, c): c
            for c in channels
        }

        for future in as_completed(futures):

            result = future.result()

            completed += 1

            status = result["status"]

            if status == "success":
                successful.append(result)

            elif status == "geo_blocked":
                blocked.append(result)

            else:
                failed.append(result)

            if completed % 50 == 0 or completed == total:
                print(
                    f"Progress: {completed}/{total} | "
                    f"Success: {len(successful)} | "
                    f"Geo: {len(blocked)} | "
                    f"Failed: {len(failed)}",
                    flush=True
                )

    order = {
        c["id"]: i
        for i, c in enumerate(channels)
    }

    for group in (successful, blocked, failed):

        group.sort(
            key=lambda x: order.get(
                x["channel_id"], 999999
            )
        )

    return successful, blocked, failed


# ==========================================
# UPLOAD TO GITHUB
# ==========================================

def upload_github(output):

    if not GITHUB_TOKEN:
        raise RuntimeError("GITHUB_TOKEN not configured")

    api = (
        "https://api.github.com/repos/"
        f"{GITHUB_REPO}/contents/{GITHUB_FILE}"
    )

    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "HDNEA-Vercel-Updater"
    }

    # Get existing SHA
    check = requests.get(
        api,
        headers=headers,
        params={"ref": GITHUB_BRANCH},
        timeout=20
    )

    if check.status_code == 200:

        sha = check.json().get("sha")

    elif check.status_code == 404:

        sha = None

    else:

        raise RuntimeError(
            f"GitHub read failed: {check.status_code} "
            f"{check.text[:500]}"
        )

    content = json.dumps(
        output,
        indent=4,
        ensure_ascii=False
    )

    encoded = base64.b64encode(
        content.encode("utf-8")
    ).decode("utf-8")

    payload = {
        "message": "Update HDNEA tokens - " + timestamp(),
        "content": encoded,
        "branch": GITHUB_BRANCH
    }

    if sha:
        payload["sha"] = sha

    response = requests.put(
        api,
        headers=headers,
        json=payload,
        timeout=30
    )

    if response.status_code not in (200, 201):

        raise RuntimeError(
            f"GitHub upload failed: {response.status_code} "
            f"{response.text[:1000]}"
        )

    return response.json().get("commit", {}).get("sha", "")


# ==========================================
# RUN UPDATER
# ==========================================

def run_updater():

    channels = get_channels()

    successful, blocked, failed = fetch_all(channels)

    output = {
        "source_url": SOURCE_URL,
        "total_channels": len(channels),
        "successful_channels": len(successful),
        "geo_blocked_channels": len(blocked),
        "failed_channels": len(failed),
        "timestamp": timestamp(),
        "successful_results": successful,
        "geo_blocked_results": blocked,
        "failed_results": failed
    }

    commit = upload_github(output)

    return {
        "status": "success",
        "connection": "DIRECT",
        "proxy": "DISABLED",
        "total_channels": len(channels),
        "successful_channels": len(successful),
        "geo_blocked_channels": len(blocked),
        "failed_channels": len(failed),
        "timestamp": output["timestamp"],
        "github_commit": commit,
        "github_file": GITHUB_FILE
    }


# ==========================================
# VERCEL API HANDLER
# ==========================================

class handler(BaseHTTPRequestHandler):

    def do_GET(self):

        # Protect the endpoint
        auth = self.headers.get("Authorization", "")

        if not UPDATE_SECRET or auth != f"Bearer {UPDATE_SECRET}":

            self.send_json(401, {
                "status": "error",
                "message": "Unauthorized"
            })

            return

        try:

            result = run_updater()

            self.send_json(200, result)

        except Exception as e:

            print("UPDATE ERROR:", str(e), flush=True)

            self.send_json(500, {
                "status": "error",
                "message": str(e),
                "timestamp": timestamp()
            })

    def send_json(self, status, data):

        body = json.dumps(
            data,
            ensure_ascii=False
        ).encode("utf-8")

        self.send_response(status)

        self.send_header(
            "Content-Type",
            "application/json; charset=utf-8"
        )

        self.send_header(
            "Cache-Control",
            "no-store"
        )

        self.send_header(
            "Content-Length",
            str(len(body))
        )

        self.end_headers()

        self.wfile.write(body)
