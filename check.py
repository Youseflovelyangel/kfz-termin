import os
import re
import sys
from datetime import datetime
from urllib.parse import urljoin
import requests
from playwright.sync_api import sync_playwright

RAW_START_URL = os.environ.get("START_URL", "https://termin.hannover.gov.de/").strip()
# تجاهل أي رابط جلسة قديم يحتوي على uid أو wsid حتى لا يبدأ بـ session_expired
if "uid=" in RAW_START_URL or "wsid=" in RAW_START_URL or "session_expired" in RAW_START_URL:
    START_URL = "https://termin.hannover.gov.de/"
else:
    START_URL = RAW_START_URL or "https://termin.hannover.gov.de/"

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
TEST_NOTIFY = os.environ.get("TEST_NOTIFY", "0").strip() == "1"
DATE_FROM = os.environ.get("DATE_FROM", "").strip()
DATE_TO = os.environ.get("DATE_TO", "").strip()
SERVICE_TEXT = os.environ.get("SERVICE_TEXT", "Erstzulassung eines Neufahrzeugs").strip()


def send_telegram(text: str) -> None:
    if not BOT_TOKEN or not CHAT_ID:
        print("Telegram skipped: missing BOT_TOKEN or CHAT_ID")
        return
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    resp = requests.post(url, data={"chat_id": CHAT_ID, "text": text}, timeout=20)
    print(f"Telegram status={resp.status_code} body={resp.text}")


def recover_from_session_or_portal(page):
    for _ in range(4):
        body = page.locator("body").inner_text()
        url = page.url

        if "Auswahl der Dienstleistung" in body or SERVICE_TEXT in body:
            return page

        if "session_expired" in url or "Sitzung ist abgelaufen" in body:
            print("Session expired -> clicking Neuen Termin buchen")
            btn = page.locator(
                'a:has-text("Neuen Termin buchen"), button:has-text("Neuen Termin buchen")'
            ).filter(visible=True).first
            if btn.count() > 0:
                btn.click()
                page.wait_for_load_state("domcontentloaded", timeout=30000)
                page.wait_for_timeout(1500)
                continue
            page.goto("https://termin.hannover.gov.de/", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(1500)
            continue

        if "KFZ-Zulassungsstelle" in body and "Termin buchen" in body:
            print("On portal card -> entering KFZ-Zulassungsstelle")
            card = page.locator("div, article, section").filter(has_text="KFZ-Zulassungsstelle").first
            btn = card.locator('a:has-text("Termin buchen"), button:has-text("Termin buchen")').filter(visible=True).first
            if btn.count() == 0:
                btn = page.locator('a:has-text("Termin buchen"), button:has-text("Termin buchen")').filter(visible=True).first

            href = btn.get_attribute("href") if btn.count() > 0 else None
            if href and not href.startswith("#") and not href.startswith("javascript:"):
                target_
