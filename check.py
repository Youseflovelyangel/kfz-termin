import os
import re
import sys
from datetime import datetime
import requests
from playwright.sync_api import sync_playwright

START_URL = os.environ.get(
    "START_URL",
    "https://termin.hannover.gov.de/m/kfz/extern/calendar/?uid=c5fa0833-b05c-43f5-a19a-450621f3fc9b&wsid=f09160f3-b48f-4caf-9477-3b829fdaa42a&lang=de",
).strip()
BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
TEST_NOTIFY = os.environ.get("TEST_NOTIFY", "1").strip() == "1"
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


def dump_selects(page) -> None:
    sels = page.locator("select")
    print(f"[main] selects count={sels.count()}")
    for idx in range(min(sels.count(), 25)):
        s = sels.nth(idx)
        sid = s.get_attribute("id") or ""
        sname = s.get_attribute("name") or ""
        near = ""
        try:
            near = s.locator("xpath=ancestor::*[self::tr or self::li or self::div][1]").inner_text()
            near = " ".join(near.split())[:110]
        except Exception:
            pass
        print(f"  select[{idx}] id={sid} name={sname} near={near}")


def pick_option_one(select_box) -> bool:
    for opt in ("1", 1):
        try:
            select_box.select_option(str(opt))
            return True
        except Exception:
            pass

    options = select_box.locator("option")
    for j in range(options.count()):
        val = (options.nth(j).get_attribute("value") or "").strip()
        lbl = (options.nth(j).inner_text() or "").strip()
        if val == "1" or lbl.startswith("1"):
            select_box.select_option(value=val if val else None, label=lbl if not val else None)
            return True
    return False


def select_service_and_continue(page) -> None:
    body_text = page.locator("body").inner_text()
    if SERVICE_TEXT not in body
