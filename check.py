import os
import re
import sys
from datetime import datetime
from urllib.parse import urljoin
import requests
from playwright.sync_api import sync_playwright

START_URL = os.environ.get("START_URL", "https://termin.hannover.gov.de/")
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


def select_service_and_continue(page) -> None:
    # التحقق من وجود قائمة الخدمة أولاً (في حال فتح الرابط مباشرة على شاشة Termin)
    row = page.locator("tr, .row, .dienstleistung, li, div").filter(has_text=SERVICE_TEXT)
    if row.count() == 0:
        print("Service row not found; assuming already on Termin or different layout.")
        return

    target_row = None
    select_box = None
    for i in range(min(row.count(), 15)):
        cand = row.nth(i)
        s = cand.locator("select")
        if s.count() == 1:
            target_row = cand
            select_box = s.first
            break

    if select_box is None:
        fallback = page.get_by_label(SERVICE_TEXT, exact=False)
        if fallback.count() > 0:
            select_box = fallback.first

    if select_box is None:
        raise RuntimeError(f"Could not locate <select> for service: {SERVICE_TEXT}")

    # اختيار 1 (أو أول خيار يبدأ بـ 1)
    try:
        select_box.select_option("1")
    except Exception:
        options = select_box.locator("option")
        picked = False
        for j in range(options.count()):
            val = (options.nth(j).get_attribute("value") or "").strip()
            lbl = (options.nth(j).inner_text() or "").strip()
            if val == "1" or lbl.startswith("1"):
                select_box.select_option(value=val if val else None, label=lbl if not val else None)
                picked = True
                break
        if not picked:
            raise RuntimeError("Could not select quantity 1 in service dropdown")

    page.wait_for_timeout(800)

    weiter = page.locator(
        'button:has-text("Weiter"), input[type="submit"][value*="Weiter"], a:has-text("Weiter")'
    ).first
    weiter.wait_for(state="visible", timeout=15000)
    weiter.click()
    page.wait_for_load_state("networkidle", timeout=30000)
    page.wait_for_timeout(2000)


def extract_dates(text: str) -> list[str]:
    # يلتقط تواريخ بصيغة DD.MM.YYYY أو YYYY-MM-DD
    found = set(re.findall(r"\b\d{2}\.\d{2}\.\d{4}\b", text))
    found.update(re.findall(r"\b\d{4}-\d{2}-\d{2}\b", text))
    parsed = []
    for item in found:
        dt = None
        for fmt in ("%d.%m.%Y", "%Y-%m-%d"):
            try:
                dt = datetime.strptime(item, fmt).date()
                break
            except ValueError:
                pass
        if not dt:
            continue
        if DATE_FROM:
            d_from = datetime.strptime(DATE_FROM, "%Y-%m-%d").date()
            if dt < d_from:
                continue
        if DATE_TO:
            d_to = datetime.strptime(DATE_TO, "%Y-%m-%d").date()
            if dt > d_to:
                continue
        parsed.append(dt.isoformat())
    return sorted(set(parsed))


def main() -> int:
    dates: list[str] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)

        page.goto(START_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(1500)

        select_service_and_continue(page)

        body_text = page.locator("body").inner_text()
        dates = extract_dates(body_text)
        page.screenshot(path="last_check.png", full_page=True)
        browser.close()

    print(f"التواريخ الظاهرة {len(dates)} : {dates}")
    if dates:
        send_telegram(f"مواعيد متاحة ({SERVICE_TEXT}):\n" + "\n".join(dates))
    elif TEST_NOTIFY:
        send_telegram("Test KFZ Hannover Termin\nلا توجد مواعيد ضمن النطاق. التواريخ الظاهرة: []")
    return 0


if __name__ == "__main__":
    sys.exit(main())
