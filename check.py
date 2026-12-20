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


def dismiss_cookie_or_consent_if_present(frame) -> None:
    for label in ("Akzeptieren", "Alle akzeptieren", "Zustimmen", "OK"):
        try:
            btn = frame.get_by_role("button", name=re.compile(label, re.I)).filter(visible=True)
            if btn.count() > 0:
                btn.first.click(timeout=3000)
                frame.wait_for_timeout(600)
                return
        except Exception:
            pass


def find_service_select_in_frame(frame):
    # 1) ابحث عن label يرتبط مباشرة بـ select عبر for
    labels = frame.locator("label")
    for i in range(min(labels.count(), 120)):
        lbl = labels.nth(i)
        txt = " ".join((lbl.inner_text() or "").split())
        if SERVICE_TEXT.lower() in txt.lower():
            for_id = (lbl.get_attribute("for") or "").strip()
            if for_id:
                sel = frame.locator(f"select#{for_id}, [id='{for_id}']")
                if sel.count() > 0:
                    return sel.first

    # 2) ابحث عن أقرب حاوية صف/عنصر تحتوي النص وselect واحد فقط
    svc_loc = frame.get_by_text(SERVICE_TEXT, exact=False)
    for i in range(min(svc_loc.count(), 10)):
        el = svc_loc.nth(i)
        anc = el.locator(
            "xpath=ancestor::*[self::tr or self::li or self::fieldset or self::div][count(.//select)=1]"
        )
        if anc.count() > 0:
            return anc.last.locator("select").first

    return None


def pick_option_one(select_box) -> bool:
    for val in ("1", "01"):
        try:
            select_box.select_option(value=val)
            return True
        except Exception:
            pass

    options = select_box.locator("option")
    for j in range(options.count()):
        val = (options.nth(j).get_attribute("value") or "").strip()
        lbl = (options.nth(j).inner_text() or "").strip()
        if val == "1" or lbl == "1" or lbl.startswith("1 "):
            select_box.select_option(value=val if val else None, label=lbl if not val else None)
            return True
    return False


def dump_step_diagnostics(frame) -> None:
    try:
        alerts = frame.locator(
            '[role="alert"], .alert, .error, .errormsg, .invalid-feedback, .validation-summary-errors, .message'
        )
        alert_texts = []
        for i in range(min(alerts.count(), 12)):
            t = " ".join((alerts.nth(i).inner_text() or "").split())
            if t:
                alert_texts.append(t)
        if alert_texts:
            print("ALERTS:", alert_texts)

        selects = frame.locator("select")
        sel_vals = []
        for i in range(min(selects.count(), 25)):
            s = selects.nth(i)
            v = s.input_value()
            if v not in ("", "0"):
                sel_vals.append(f"{s.get_attribute('id')}={v}")
        print("NON_ZERO_SELECTS:", sel_vals)

        btns = frame.locator("button, input[type='submit'], input[type='button'], a.btn, a[role='button']")
        btn_info = []
        for i in range(min(btns.count(), 25)):
            b = btns.nth(i)
            txt = " ".join((b.inner_text() or b.get_attribute("value") or "").split())
            if not txt:
                continue
            tag = b.evaluate("el => el.tagName")
            disabled = b.is_disabled() if tag != "A" else False
            btn_info.append(f"{txt[:30]}[{tag}](disabled={disabled})")
        print("BUTTONS:", btn_info)
    except Exception as exc:
        print("DIAG_ERR:", exc)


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

    if target_frame is None or select_box is None:
        print("WARN: SERVICE_TEXT or select not found.")
        return

    dismiss_cookie_or_consent_if_present(target_frame)
    sel_id = select_box.get_attribute("id")
    print("Chosen select id:", sel_id)
    select_box.scroll_into_view_if_needed()

    if not pick_option_one(select_box):
        print("WARN: Could not select 1 for SERVICE_TEXT.")
        return

    select_box.dispatch_event("change")
    select_box.evaluate("el => el.dispatchEvent(new Event('input', { bubbles: true }))")
    page.wait_for_timeout(1200)
    print("Selected value after change:", select_box.input_value())

    failed_responses = []

    def on_response(resp):
        if resp.status >= 400:
            failed_responses.append(f"{resp.status} {resp.url}")

    page.on("response", on_response)

    weiter_candidates = target_frame.locator(
        'button:has-text("Weiter"), input[type="submit"][value*="Weiter"], input[type="button"][value*="Weiter"], a:has-text("Weiter")'
    ).filter(visible=True)

    if weiter_candidates.count() == 0:
        print("WARN: Weiter button not found.")
        dump_step_diagnostics(target_frame)
        page.remove_listener("response", on_response)
        return

    before_text = target_frame.locator("body").inner_text()
    moved = False

    for idx in range(weiter_candidates.count()):
        btn = weiter_candidates.nth(idx)
        btn.scroll_into_view_if_needed()
        try:
            btn.click(timeout=10000)
        except Exception as exc:
            print(f"Weiter[{idx}] click err:", exc)
            continue

        try:
            page.wait_for_load_state("networkidle", timeout=12000)
        except Exception:
            pass
        page.wait_for_timeout(1800)

        after_text = target_frame.locator("body").inner_text()
        if "Auswahl der Dienstleistung" not in after_text or after_text != before_text:
            print(f"STEP_AFTER_WEITER: changed via button[{idx}]")
            moved = True
            break

    page.remove_listener("response", on_response)
    if failed_responses:
        print("FAILED_RESPONSES:", failed_responses[:10])

    if not moved:
        print("WARN: Still on Auswahl der Dienstleistung after Weiter.")
        dump_step_diagnostics(target_frame)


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
            print("TEXT_HEAD:", " ".join(body_text.split())[:400])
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
