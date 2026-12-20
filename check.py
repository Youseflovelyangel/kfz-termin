import os
import re
import sys
from datetime import datetime
from urllib.parse import urljoin
import requests
from playwright.sync_api import sync_playwright

PORTAL_URL = "https://hannover.gov.de/termine"
KFZ_BOOKING_URL = "https://termin.hannover-stadt.de/kfz"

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


def dismiss_cookie_or_consent_if_present(page) -> None:
    for frame in page.frames:
        for label in ("Akzeptieren", "Alle akzeptieren", "Zustimmen", "OK"):
            try:
                btn = frame.get_by_role("button", name=re.compile(label, re.I)).filter(visible=True)
                if btn.count() > 0:
                    btn.first.click(timeout=2500)
                    page.wait_for_timeout(500)
                    return
            except Exception:
                pass


def click_kfz_termin_buchen(page):
    """يكبس فعلياً على زر Termin buchen داخل بطاقة KFZ-Zulassungsstelle في البوابة."""
    page.goto(PORTAL_URL, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(1500)
    dismiss_cookie_or_consent_if_present(page)

    for frame in page.frames:
        base = frame.url or page.url
        try:
            cards = frame.locator("article, section, li, div").filter(
                has_text=re.compile(r"KFZ-Zulassungsstelle|KFZ-Zulassungsbehörde", re.I)
            )
            for i in range(min(cards.count(), 20)):
                card = cards.nth(i)
                btn = card.locator('a:has-text("Termin buchen"), button:has-text("Termin buchen")').filter(visible=True)
                if btn.count() == 0:
                    continue
                target = btn.first
                href = (target.get_attribute("href") or "").strip()
                target.scroll_into_view_if_needed()

                popup_page = None
                try:
                    with page.expect_popup(timeout=4000) as pop_info:
                        target.click(timeout=8000)
                    popup_page = pop_info.value
                except Exception:
                    try:
                        page.wait_for_load_state("domcontentloaded", timeout=8000)
                    except Exception:
                        pass

                if popup_page is not None:
                    popup_page.wait_for_load_state("domcontentloaded", timeout=30000)
                    popup_page.wait_for_timeout(1500)
                    print("Opened KFZ popup:", popup_page.url)
                    return popup_page

                page.wait_for_timeout(1500)
                if is_booking_domain(page.url):
                    print("Navigated to KFZ booking:", page.url)
                    return page

                if href and not href.startswith("#") and not href.startswith("javascript:"):
                    full = urljoin(base, href)
                    print("Fallback goto KFZ href:", full)
                    page.goto(full, wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_timeout(1500)
                    return page
        except Exception as exc:
            print("Card click err:", exc)

    print("Fallback direct KFZ URL:", KFZ_BOOKING_URL)
    page.goto(KFZ_BOOKING_URL, wait_until="domcontentloaded", timeout=60000)
    page.wait_for_timeout(1500)
    return page


def find_service_select_in_frame(frame):
    labels = frame.locator("label")
    for i in range(min(labels.count(), 140)):
        lbl = labels.nth(i)
        txt = " ".join((lbl.inner_text() or "").split())
        if SERVICE_TEXT.lower() in txt.lower():
            for_id = (lbl.get_attribute("for") or "").strip()
            if for_id:
                sel = frame.locator(f"select#{for_id}, [id='{for_id}']")
                if sel.count() > 0:
                    return sel.first

    svc_loc = frame.get_by_text(SERVICE_TEXT, exact=False)
    for i in range(min(svc_loc.count(), 12)):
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


def wait_for_calendar_step(frame, timeout_ms: int = 15000) -> bool:
    elapsed = 0
    step = 500
    while elapsed < timeout_ms:
        try:
            txt = frame.locator("body").inner_text()
            if (
                "Auswahl des Termins" in txt
                or "Tage mit verfügbaren Terminen" in txt
                or "Keine freien Termine" in txt
            ):
                return True
        except Exception:
            pass
        frame.wait_for_timeout(step)
        elapsed += step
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

    if target_frame is None or select_box is None:
        print("WARN: SERVICE_TEXT or select not found.")
        return

    dismiss_cookie_or_consent_if_present(page)
    sel_id = select_box.get_attribute("id")
    print("Chosen select id:", sel_id)
    select_box.scroll_into_view_if_needed()

    if not pick_option_one(select_box):
        print("WARN: Could not select 1 for SERVICE_TEXT.")
        return

    select_box.dispatch_event("change")
    select_box.evaluate("el => el.dispatchEvent(new Event('input', { bubbles: true }))")
    page.wait_for_timeout(1500)
    print("Selected value after change:", select_box.input_value())

    weiter_candidates = target_frame.locator(
        'button:has-text("Weiter"), input[type="submit"][value*="Weiter"], input[type="button"][value*="Weiter"], a:has-text("Weiter")'
    ).filter(visible=True)

    if weiter_candidates.count() == 0:
        print("WARN: Weiter button not found.")
        return

    for idx in range(weiter_candidates.count()):
        btn = weiter_candidates.nth(idx)
        btn.scroll_into_view_if_needed()
        try:
            if btn.evaluate("el => el.tagName") != "A" and btn.is_disabled():
                print(f"Weiter[{idx}] is disabled, skipping")
                continue
            btn.click(timeout=10000)
        except Exception as exc:
            print(f"Weiter[{idx}] click err:", exc)
            continue

        if wait_for_calendar_step(target_frame, timeout_ms=15000):
            print(f"REACHED_CALENDAR via button[{idx}]")
            return

    print("WARN: Did not reach Auswahl des Termins after Weiter.")


def collect_visible_text(page) -> str:
    chunks = []
    for frame in page.frames:
        try:
            chunks.append(frame.locator("body").inner_text())
        except Exception:
            pass
    return "\n".join(chunks)


def extract_dates(visible_text: str) -> list[str]:
    found = set(re.findall(r"\b\d{2}\.\d{2}\.\d{4}\b", visible_text))
    found.update(re.findall(r"\b\d{4}-\d{2}-\d{2}\b", visible_text))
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
    visible_blob = ""

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)

        try:
            active_page = click_kfz_termin_buchen(page)
            print("URL after entry:", active_page.url)

            select_service_and_continue(active_page)
            print("URL after Weiter:", active_page.url)

            final_url = active_page.url
            body_text = active_page.locator("body").inner_text()
            visible_blob = collect_visible_text(active_page)
            print("PAGE_TITLE:", active_page.title())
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
    on_calendar = (
        "Auswahl des Termins" in visible_blob
        or "Tage mit verfügbaren Terminen" in visible_blob
    )
    dates = [] if (expired or not on_booking or not on_calendar) else extract_dates(visible_blob)

    print(f"التواريخ الظاهرة {len(dates)} : {dates}")
    if dates:
        send_telegram(f"مواعيد متاحة ({SERVICE_TEXT}):\n" + "\n".join(dates))
    elif expired:
        print("Skipped Telegram alert because session expired.")
    elif not_found:
        print("Skipped Telegram alert because page returned 404.")
    elif not on_booking:
        print("Skipped Telegram alert because final URL is not booking domain.")
    elif not on_calendar:
        print("Skipped Telegram alert because calendar step was not reached.")
    elif TEST_NOTIFY:
        send_telegram("Test KFZ Hannover Termin\nلا توجد مواعيد ضمن النطاق. التواريخ الظاهرة: []")
    return 0


if __name__ == "__main__":
    sys.exit(main())
