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


def find_service_select(page):
    svc_loc = page.get_by_text(SERVICE_TEXT, exact=False)
    for i in range(min(svc_loc.count(), 10)):
        el = svc_loc.nth(i)
        for_id = el.get_attribute("for")
        if for_id:
            by_for = page.locator(f"#{for_id}")
            if by_for.count() > 0:
                return by_for.first

        anc = el.locator(
            "xpath=ancestor::*[self::tr or self::li or self::fieldset or self::div][count(.//select)=1]"
        )
        if anc.count() > 0:
            return anc.last.locator("select").first

    target_box = page.locator(
        f'xpath=//*[contains(normalize-space(.), "{SERVICE_TEXT}")]'
        f'/ancestor::*[count(.//select)=1][1]//select[1]'
    )
    if target_box.count() > 0:
        return target_box.first
    return None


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


def collect_alerts(page) -> list[str]:
    selectors = [
        '[role="alert"]',
        ".error",
        ".alert",
        ".errormsg",
        ".validation",
        ".ui-state-error",
        ".message-error",
    ]
    found = []
    for sel in selectors:
        texts = page.locator(sel).all_inner_texts()
        for t in texts:
            cleaned = " ".join((t or "").split())
            if cleaned and cleaned not in found:
                found.append(cleaned)
    return found


def select_service_and_continue(page) -> None:
    body_text = page.locator("body").inner_text()
    if SERVICE_TEXT not in body_text:
        print("WARN: SERVICE_TEXT not found in body_text; checking if already on Termin.")
        return

    dump_selects(page)

    select_box = find_service_select(page)
    if select_box is None:
        raise RuntimeError(f"Could not find exact select for {SERVICE_TEXT}")

    print("Chosen select id:", select_box.get_attribute("id"))
    select_box.scroll_into_view_if_needed()
    if not pick_option_one(select_box):
        raise RuntimeError(f"Could not select 1 for {SERVICE_TEXT}")

    select_box.dispatch_event("change")
    select_box.evaluate("el => el.dispatchEvent(new Event('input', { bubbles: true }))")
    page.wait_for_timeout(1200)

    try:
        print("Selected value for service:", select_box.input_value())
    except Exception:
        pass

    weiter = page.locator(
        'button:has-text("Weiter"), input[type="submit"][value*="Weiter"], a:has-text("Weiter")'
    ).filter(visible=True).first
    weiter.wait_for(state="visible", timeout=15000)
    weiter.scroll_into_view_if_needed()
    print("Weiter disabled attr:", weiter.get_attribute("disabled"))

    before_url = page.url
    before_text = page.locator("body").inner_text()

    weiter.click()

    changed = False
    for _ in range(20):
        page.wait_for_timeout(1000)
        cur_url = page.url
        cur_text = page.locator("body").inner_text()
        if cur_url != before_url or (
            "Auswahl der Dienstleistung" not in cur_text and cur_text != before_text
        ):
            changed = True
            break

    if not changed:
        print("WARN: Still on Auswahl der Dienstleistung after clicking Weiter; trying fallback click.")
        try:
            weiter.click(force=True)
            page.wait_for_timeout(3000)
        except Exception as exc:
            print("Fallback click error:", exc)

        alerts = collect_alerts(page)
        if alerts:
            print("PAGE_ALERTS:", alerts[:5])

    try:
        page.wait_for_load_state("networkidle", timeout=15000)
    except Exception:
        pass
    page.wait_for_timeout(1000)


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
        print("TEXT_HEAD:", " ".join(body_text.split())[:350])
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
