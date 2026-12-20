import os
import re
import sys
from datetime import datetime
from urllib.parse import urljoin
import requests
from playwright.sync_api import sync_playwright

KFZ_CALENDAR_ENTRY = "https://termin.hannover.gov.de/m/kfz/extern/calendar/?lang=de"
PORTAL_URL = "https://hannover.gov.de/termine"

RAW_START_URL = os.environ.get("START_URL", KFZ_CALENDAR_ENTRY).strip()
if (
    not RAW_START_URL
    or "uid=" in RAW_START_URL
    or "wsid=" in RAW_START_URL
    or "session_expired" in RAW_START_URL
    or RAW_START_URL.rstrip("/") == "https://termin.hannover.gov.de"
):
    START_URL = KFZ_CALENDAR_ENTRY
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


def find_booking_kfz_href(page) -> str | None:
    links = page.locator("a[href]")
    for i in range(min(links.count(), 200)):
        el = links.nth(i)
        href = (el.get_attribute("href") or "").strip()
        if not href or href.startswith("#") or href.startswith("javascript:"):
            continue
        full = urljoin(page.url, href)
        low = full.lower()
        if "termin.hannover.gov.de" in low and "/kfz" in low and "session_expired" not in low:
            return full
    return None


def dump_termin_links(page) -> None:
    links = page.locator("a[href]")
    found = []
    for i in range(min(links.count(), 150)):
        href = (links.nth(i).get_attribute("href") or "").strip()
        txt = " ".join((links.nth(i).inner_text() or "").split())
        full = urljoin(page.url, href) if href else ""
        if "termin" in full.lower() or "termin" in txt.lower() or "kfz" in low_or(full, txt):
            found.append(f"{txt[:50]} -> {full}")
    print("TERMIN_LINKS:", found[:12])


def low_or(a: str, b: str) -> str:
    return (a + " " + b).lower()


def recover_from_session_or_portal(page):
    for attempt in range(5):
        body = page.locator("body").inner_text()
        url = page.url

        if "termin.hannover.gov.de" in url.lower() and "/kfz" in url.lower() and (
            "Auswahl der Dienstleistung" in body or SERVICE_TEXT in body
        ):
            return page

        if "session_expired" in url or "Sitzung ist abgelaufen" in body:
            print("Session expired -> trying clean KFZ calendar entry")
            btn = page.locator(
                'a:has-text("Neuen Termin buchen"), button:has-text("Neuen Termin buchen")'
            ).filter(visible=True).first
            if btn.count() > 0:
                href = btn.get_attribute("href")
                if href and "kfz" in href.lower():
                    page.goto(urljoin(url, href), wait_until="domcontentloaded", timeout=60000)
                else:
                    btn.click()
                    page.wait_for_load_state("domcontentloaded", timeout=30000)
                page.wait_for_timeout(1500)
                continue
            page.goto(PORTAL_URL, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(1500)
            continue

        booking_href = find_booking_kfz_href(page)
        if booking_href and booking_href != url:
            print("Found KFZ booking link ->", booking_href)
            page.goto(booking_href, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(1500)
            continue

        # إذا كنا في صفحة المعلومات العامة للـ KFZ، ابحث عن زر/رابط حجز موعد أو ارجع لبوابة المواعيد
        if "kfz-zulassungsbehoerde" in url.lower():
            print("On info page -> searching Termin link or going to portal")
            dump_termin_links(page)
            tbtn = page.locator(
                'a:has-text("Termin vereinbaren"), a:has-text("Termin buchen"), a:has-text("Online-Terminvergabe")'
            ).filter(visible=True).first
            if tbtn.count() > 0:
                href = tbtn.get_attribute("href")
                if href:
                    page.goto(urljoin(url, href), wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_timeout(1500)
                    continue
            page.goto(PORTAL_URL, wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(1500)
            continue

        # إذا كنا في بوابة المواعيد hannover.gov.de/termine، ابحث عن بطاقة KFZ فقط
        if "hannover.gov.de/termine" in url.lower():
            print("On portal -> searching KFZ card button")
            dump_termin_links(page)
            cards = page.locator("div, article, section, li").filter(
                has_text=re.compile(r"KFZ-Zulassungsstelle|KFZ-Zulassungsbehörde|Kraftfahrzeugzulassungsbehörde", re.I)
            )
            btn = None
            for idx in range(min(cards.count(), 12)):
                cand = cards.nth(idx)
                txt = cand.inner_text() or ""
                if "Bürgeramt" in txt:
                    continue
                b = cand.locator('a:has-text("Termin"), button:has-text("Termin")').filter(visible=True)
                if b.count() > 0:
                    btn = b.first
                    break

            if btn is not None:
                href = btn.get_attribute("href")
                if href and not href.startswith("#") and not href.startswith("javascript:"):
                    page.goto(urljoin(url, href), wait_until="domcontentloaded", timeout=60000)
                    page.wait_for_timeout(1500)
                    continue
                btn.click()
                page.wait_for_load_state("domcontentloaded", timeout=30000)
                page.wait_for_timeout(1500)
                continue

        break
    return page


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


def select_service_and_continue(page) -> None:
    body_text = page.locator("body").inner_text()
    if SERVICE_TEXT not in body_text:
        print("WARN: SERVICE_TEXT not found on page.")
        return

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

    weiter = page.locator(
        'button:has-text("Weiter"), input[type="submit"][value*="Weiter"], a:has-text("Weiter")'
    ).filter(visible=True).first
    weiter.wait_for(state="visible", timeout=15000)
    weiter.scroll_into_view_if_needed()
    weiter.click()

    try:
        page.wait_for_function(
            "() => !document.body.innerText.includes('Auswahl der Dienstleistung')",
            timeout=15000,
        )
    except Exception:
        print("WARN: Still on Auswahl der Dienstleistung after clicking Weiter")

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
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(30000)

        page.goto(START_URL, wait_until="domcontentloaded", timeout=60000)
        page.wait_for_timeout(1500)
        print("URL after goto:", page.url)

        page = recover_from_session_or_portal(page)
        print("URL after entry:", page.url)

        try:
            select_service_and_continue(page)
            print("URL after Weiter:", page.url)
        except Exception as exc:
            print("ERROR:", exc)
            page.screenshot(path="last_check.png", full_page=True)
            browser.close()
            raise

        final_url = page.url
        body_text = page.locator("body").inner_text()
        full_blob = collect_all_text_and_attrs(page)
        print("PAGE_TITLE:", page.title())
        print("TEXT_HEAD:", " ".join(body_text.split())[:350])
        page.screenshot(path="last_check.png", full_page=True)
        browser.close()

    expired = "session_expired" in final_url or "Sitzung ist abgelaufen" in body_text
    on_kfz = "termin.hannover.gov.de" in final_url.lower() and "/kfz" in final_url.lower()
    dates = [] if (expired or not on_kfz) else extract_dates(full_blob)

    print(f"التواريخ الظاهرة {len(dates)} : {dates}")
    if dates:
        send_telegram(f"مواعيد متاحة ({SERVICE_TEXT}):\n" + "\n".join(dates))
    elif expired:
        print("Skipped Telegram alert because session expired.")
    elif not on_kfz:
        print("Skipped Telegram alert because final URL is not KFZ.")
    elif TEST_NOTIFY:
        send_telegram("Test KFZ Hannover Termin\nلا توجد مواعيد ضمن النطاق. التواريخ الظاهرة: []")
    return 0


if __name__ == "__main__":
    sys.exit(main())
