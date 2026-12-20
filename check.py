import os
import re
from datetime import datetime
import requests
from playwright.sync_api import sync_playwright

START_URL = "https://termin.hannover.gov.de/m/kfz/extern/calendar/?uid="
SERVICE_KEYWORD = "Zulassung"
DATE_FROM = "2026-12-20"
DATE_TO = "2027-12-28"

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
TEST_NOTIFY = os.environ.get("TEST_NOTIFY", "1").strip() == "1"


def send_telegram(text: str) -> bool:
    if not BOT_TOKEN or not CHAT_ID:
        print("Telegram skipped: BOT_TOKEN or CHAT_ID is missing.")
        return False
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    try:
        r = requests.post(
            url,
            data={"chat_id": CHAT_ID, "text": text},
            timeout=15,
        )
        print(f"Telegram status={r.status_code} body={r.text[:300]}")
        return r.ok
    except Exception as exc:
        print(f"Telegram error: {exc}")
        return False


def is_in_range(date_str: str) -> bool:
    dt = datetime.strptime(date_str, "%d.%m.%Y").date()
    d_from = datetime.strptime(DATE_FROM, "%Y-%m-%d").date()
    d_to = datetime.strptime(DATE_TO, "%Y-%m-%d").date()
    return d_from <= dt <= d_to


def main() -> None:
    found_dates = []
    visible_dates = []

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(locale="de-DE")
        page.goto(START_URL, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(2000)

        if page.locator("text=Weiter").count() > 0:
            row = page.locator(f"tr:has-text('{SERVICE_KEYWORD}')")
            if row.count() > 0:
                first_row = row.first
                if first_row.locator("select").count() > 0:
                    first_row.locator("select").first.select_option("1")
                elif first_row.locator("button:has-text('+')").count() > 0:
                    first_row.locator("button:has-text('+')").first.click()

            weiter = page.locator("button:has-text('Weiter'), input[value*='Weiter']")
            if weiter.count() > 0:
                weiter.first.click()
                page.wait_for_load_state("networkidle", timeout=60000)
                page.wait_for_timeout(3000)

        body_text = page.inner_text("body")
        page.screenshot(path="last_check.png", full_page=True)
        browser.close()

    visible_dates = sorted(set(re.findall(r"\b\d{2}\.\d{2}\.\d{4}\b", body_text)))
    found_dates = [d for d in visible_dates if is_in_range(d)]

    print(
        f"{found_dates} : لا توجد مواعيد ضمن النطاق. التواريخ الظاهرة {len(visible_dates)} -> {visible_dates[:15]}"
    )

    if found_dates:
        msg = (
            f"KFZ Hannover Termin ({SERVICE_KEYWORD})\n"
            f"مواعيد ضمن النطاق ({DATE_FROM} إلى {DATE_TO}):\n"
            + "\n".join(found_dates)
        )
        send_telegram(msg)
    elif TEST_NOTIFY:
        msg = (
            "Test KFZ Hannover Termin\n"
            f"لا توجد مواعيد ضمن النطاق. التواريخ الظاهرة: {visible_dates[:10]}"
        )
        send_telegram(msg)


if __name__ == "__main__":
    main()
