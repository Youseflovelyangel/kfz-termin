import json
import os
import re
import sys
from datetime import datetime
from urllib.parse import urljoin
import requests
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

PORTAL_URL = "https://hannover.gov.de/termine"
KFZ_BOOKING_URL = "https://termin.hannover-stadt.de/kfz"

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
TEST_NOTIFY = os.environ.get("TEST_NOTIFY", "0").strip() == "1"
DATE_FROM = os.environ.get("DATE_FROM", "").strip()
DATE_TO = os.environ.get("DATE_TO", "").strip()
SERVICE_TEXT = os.environ.get(
    "SERVICE_TEXT", "Wiederzulassung eines Gebrauchtfahrzeugs"
).strip()

SAFE_SERVICE_SLUG = re.sub(r"[^a-z0-9]+", "_", SERVICE_TEXT.lower()).strip("_") or "kfz"
STATE_FILE = os.environ.get("STATE_FILE", f"last_dates_{SAFE_SERVICE_SLUG}.json").strip()


def normalize_text(s: str) -> str:
    return " ".join((s or "").split()).strip().lower()


def service_matches(haystack: str, target: str) -> bool:
    h = normalize_text(haystack)
    t = normalize_text(target)
    if not h or not t:
        return False
    if t in h:
        return True
    if "wiederzulassung" in t:
        return "wiederzulassung" in h and "gebrauchtfahrzeug" in h
    tokens = [tok for tok in re.split(r"\W+", t) if len(tok) >= 4]
    return bool(tokens) and all(tok in h for tok in tokens)


def parse_env_date(raw: str):
    if not raw:
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            pass
    print(f"WARN: Invalid date env ignored: {raw}")
    return None


DATE_FROM_DT = parse_env_date(DATE_FROM)
DATE_TO_DT = parse_env_date(DATE_TO)


def load_previous_dates() -> list[str]:
    if not os.path.exists(STATE_FILE):
        return []
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, list):
                return sorted(set(str(x) for x in data))
    except Exception as exc:
        print("WARN: Could not read state file:", exc)
    return []


def save_current_dates(dates: list[str]) -> None:
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(sorted(set(dates)), f, ensure_ascii=False, indent=2)
    except Exception as exc:
        print("WARN: Could not write state file:", exc)


def send_telegram(text: str) -> bool:
    if not BOT_TOKEN or not CHAT_ID:
        print("Telegram skipped: missing BOT_TOKEN or CHAT_ID")
        return False
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        resp = requests.post(
            url,
            data={
                "chat_id": CHAT_ID,
                "text": text[:4000],
                "disable_web_page_preview": "true",
            },
            timeout=20,
        )
        print(f"Telegram status={resp.status_code} body={resp.text[:300]}")
        return resp.ok
    except Exception as exc:
        print("Telegram request failed:", exc)
        return False


def is_404_page(url: str, body: str) -> bool:
    u = (url or "").lower()
    b = (body or "").lower()
    return "not_found" in u or "fehler 404" in b or "seite nicht gefunden" in b


def is_buergeramt_page(url: str, body: str) -> bool:
    u = (url or "").lower()
    b = (body or "").lower()
    return "/buergeramt" in u or "bürgerämter" in b


def is_kfz_booking_page(url: str, body: str) -> bool:
    u = (url or "").lower()
    b = (body or "").lower()
    if is_buergeramt_page(url, body) or is_404_page(url, body):
        return False
    on_domain = "termin.hannover-stadt.de" in u or "termin.hannover.gov.de" in u
    return on_domain and ("/kfz" in u or "kfz-zulassungsbehörde" in b)


def safe_goto(page, url: str, timeout_ms: int = 35000) -> bool:
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        page.wait_for_timeout(
