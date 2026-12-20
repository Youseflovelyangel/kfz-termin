import os
import re
import sys
from datetime import datetime
from urllib.parse import urljoin
import requests
from playwright.sync_api import sync_playwright

PORTAL_URL = "https://hannover.gov.de/termine"
KFZ_BOOKING_URL = "https://termin.hannover-stadt.de/kfz"

RAW_START_URL = os.environ.get("START_URL", KFZ_BOOKING_URL).strip()
if (
    not RAW_START_URL
    or "uid=" in RAW_START_URL
    or "wsid=" in RAW_START_URL
    or "session_expired" in RAW_START_URL
    or "not_found" in RAW_START_URL
    or "termin.hannover.gov.de" in RAW_START_URL
    or RAW_START_URL.rstrip("/") == "https://hannover.gov.de/termine"
):
    START_URL = KFZ_BOOKING_URL
else:
    START_URL = RAW_START_URL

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


def is_404_page(url: str, body: str) -> bool:
    u = (url or "").lower()
    b = (body or "").lower()
    return "not_found" in u or "fehler 404" in b or "seite nicht gefunden" in b


def is_booking_domain(url: str) -> bool:
    u = (url or "").lower()
    return "termin.hannover-stadt.de" in u or "termin.hannover.gov.de" in u


def find_kfz_booking_link(page) -> str | None:
    for frame in page.frames:
        base = frame.url or page.url
        try:
            anchors = frame.locator("a[href]")
            for i in range(min(anchors.count(), 250)):
                href = (anchors.nth(i).get_attribute("href") or "").strip()
                if not href or href.startswith("#") or href.startswith("javascript:"):
                    continue
                full = urljoin(base, href)
                low = full.lower()
                if "termin.hannover-stadt.de" in low and "kfz" in low:
                    return full
        except Exception:
            pass
    return None


def recover_to_kfz_booking(page):
    for _ in range(5):
        url = page.url
        body = page.locator("body").inner_text()

        if is_booking_domain(url) and not is_404_page(url, body):
            if "session_expired" in url or "Sitzung ist abgelaufen" in body:
                print("Session expired -> reloading KFZ booking URL")
                page.goto(KFZ_BOOKING_URL, wait_until="domcontentloaded", timeout=60000)
                page.wait_for_timeout(1500)
                continue
            return page

        kfz_link = find_kfz_booking_link(page)
        if kfz_link and kfz_link != url:
            print("Found KFZ booking link ->", kfz_link)
            page.goto(kfz_link, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(1500)
            continue

        print("Not on KFZ booking domain -> going to", KFZ_BOOKING_URL)
        page.goto(KFZ_BOOKING_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(1500)
    return page


def find_service_select_in_frame(frame):
    svc_loc = frame.get_by_text(SERVICE_TEXT, exact=False)
    for i in range(min(svc_loc.count(), 10)):
        el = svc_loc.nth(i)
        for_id = el.get_attribute("for")
        if for_id:
            by_for = frame.locator(f"#{for_id}")
            if by_for.count() > 0:
                return by_for.first

        anc = el.locator(
            "xpath=ancestor::*[self::tr or self::li or self::fieldset or self::div][count(.//select)=1]"
        )
        if anc.count() > 0:
            return anc.last.locator("select").first

    target_box = frame.locator(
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


def select_service_and_continue(page) -> None:
    target_frame = None
    select_box = None

    for frame in page.frames:
        try:
            txt = frame.locator("body").inner_text()
        except Exception:
            continue
        if SERVICE_TEXT in txt:
            target_frame = frame
            select_box = find_service_select_in_frame(frame)
            if select_box is not None:
                break

    if target_frame is None:
        print("WARN: SERVICE_TEXT not found on page or frames.")
        return

    if select_box is None:
        print("WARN: Could not find select for SERVICE_TEXT.")
        return

    print("Chosen select id:", select_box.get_attribute("id"))
    select_box.scroll_into_view_if_needed()
    if not pick_option_one(select_box):
        print("WARN: Could not select 1 for SERVICE_TEXT.")
        return

    select_box.dispatch_event("change")
    select_box.evaluate("el => el.dispatchEvent(new Event('input', { bubbles: true }))")
    page.wait_for_timeout(1200)

    weiter = target_frame.locator(
        'button:has-text("Weiter"), input[type="submit"][value*="Weiter"], a:has-text("Weiter")'
    ).filter(visible=True).first
    if weiter.count() > 0:
        weiter.scroll_into_view_if_needed()
        weiter.click()
        try:
            page.wait_for_load_state("networkidle", timeout=15000)
        except Exception:
            pass
        page.wait_for_timeout(1500)


def collect_all_text_and_attrs(page) -> str:
    chunks = []
    for frame in page.frames:
        try:
            chunks.append(frame.locator("body").inner_text())
            chunks.append(frame.content())
        except Exception:
            pass
    return "\n".join(chunks)


def extract_dates(raw_blob: str) -> list[str]:
    found = set(re.findall(r"\b\d{2}\.\d{2}\.\d{4}\b", raw_blob))
    found.update(re.findall(r"\b\d{4}-\d{2}-\d{2}\b", raw_blob))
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
    final_url = ""
    body_text = ""
    full_blob = ""

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)

        try:
            page.goto(START_URL, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(2000)
            print("URL after goto:", page.url)

            page = recover_to_kfz_booking(page)
            print("URL after entry:", page.url)

            select_service_and_continue(page)
            print("URL after Weiter:", page.url)

            final_url = page.url
            body_text = page.locator("body").inner_text()
            full_blob = collect_all_text_and_attrs(page)
            print("PAGE_TITLE:", page.title())
            print("TEXT_HEAD:", " ".join(body_text.split())[:350])
        finally:
            try:
                page.screenshot(path="last_check.png", full_page=True)
            except Exception as exc:
                print("Screenshot failed:", exc)
            browser.close()

    expired = "session_expired" in final_url or "Sitzung ist abgelaufen" in body_text
    not_found = is_404_page(final_url, body_text)
    on_booking = is_booking_domain(final_url) and not not_found
    dates = [] if (expired or not on_booking) else extract_dates(full_blob)

    print(f"التواريخ الظاهرة {len(dates)} : {dates}")
    if dates:
        send_telegram(f"مواعيد متاحة ({SERVICE_TEXT}):\n" + "\n".join(dates))
    elif expired:
        print("Skipped Telegram alert because session expired.")
    elif not_found:
        print("Skipped Telegram alert because page returned 404.")
    elif not on_booking:
        print("Skipped Telegram alert because final URL is not booking domain.")
    elif TEST_NOTIFY:
        send_telegram("Test KFZ Hannover Termin\nلا توجد مواعيد ضمن النطاق. التواريخ الظاهرة: []")
    return 0


if __name__ == "__main__":
    sys.exit(main())
