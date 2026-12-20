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


def select_service_and_continue(page) -> None:
    body = page.locator("body").inner_text()
    if SERVICE_TEXT not in body:
        print("WARN: SERVICE_TEXT not found on page; checking if already on calendar.")
        return

    # 1) ابحث عن أقرب حاوية تضم اسم الخدمة وتحتوي على select واحد
    select_box = None
    candidates = page.locator("tr, li, article, section, div, label").filter(has_text=SERVICE_TEXT)
    best_len = 10**9
    for i in range(min(candidates.count(), 100)):
        cand = candidates.nth(i)
        s = cand.locator("select")
        if s.count() == 1:
            txt_len = len((cand.inner_text() or "").strip())
            if txt_len < best_len:
                best_len = txt_len
                select_box = s.first

    # 2) احتياطي عبر XPath
    if select_box is None:
        xpath_sel = page.locator(
            f'xpath=//*[contains(normalize-space(.), "{SERVICE_TEXT}")]/ancestor::*[descendant::select][1]//select[1]'
        )
        if xpath_sel.count() > 0:
            select_box = xpath_sel.first

    if select_box is None:
        raise RuntimeError(f"Service dropdown not found for: {SERVICE_TEXT}")

    select_box.scroll_into_view_if_needed()

    # اختيار القيمة 1
    selected = False
    for opt in ("1", 1):
        try:
            select_box.select_option(str(opt))
            selected = True
            break
        except Exception:
            pass

    if not selected:
        options = select_box.locator("option")
        for j in range(options.count()):
            val = (options.nth(j).get_attribute("value") or "").strip()
            lbl = (options.nth(j).inner_text() or "").strip()
            if val == "1" or lbl.startswith("1"):
                select_box.select_option(value=val if val else None, label=lbl if not val else None)
                selected = True
                break

    if not selected:
        raise RuntimeError("Could not select 1 for service")

    # إطلاق change/input تحسباً للنماذج التي تعتمد على JS
    select_box.dispatch_event("change")
    page.wait_for_timeout(1200)

    # الضغط على Weiter
    weiter = page.locator(
        'button:has-text("Weiter"), input[type="submit"][value*="Weiter"], a:has-text("Weiter")'
    ).first
    weiter.wait_for(state="visible", timeout=15000)
    weiter.scroll_into_view_if_needed()
    weiter.click()
    page.wait_for_load_state("networkidle", timeout=30000)
    page.wait_for_timeout(2000)


def extract_dates(text: str) -> list[str]:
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
        if DATE_FROM and dt < datetime.strptime(DATE_FROM, "%Y-%m-%d").date():
            continue
        if DATE_TO and dt > datetime.strptime(DATE_TO, "%Y-%m-%d").date():
            continue
        parsed.append(dt.isoformat())
    return sorted(set(parsed))


def main() -> int:
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)

        page.goto(START_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(1500)
        print("URL after goto:", page.url)

        try:
            select_service_and_continue(page)
            print("URL after Weiter:", page.url)
        except Exception as exc:
            print("ERROR:", exc)
            page.screenshot(path="last_check.png", full_page=True)
            browser.close()
            raise

        body_text = page.locator("body").inner_text()
        print("TEXT_HEAD:", body_text[:350].replace("\n", " | "))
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
