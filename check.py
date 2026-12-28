import json
import os
import re
import sys
from datetime import datetime
from urllib.parse import urljoin
import requests
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

PORTAL_URL = os.environ.get("START_URL", "https://hannover.gov.de/termine").strip()
KFZ_BOOKING_URL = "https://termin.hannover-stadt.de/kfz"

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
TEST_NOTIFY = os.environ.get("TEST_NOTIFY", "0").strip() == "1"
DATE_FROM = os.environ.get("DATE_FROM", "").strip()
DATE_TO = os.environ.get("DATE_TO", "").strip()
SERVICE_TEXT = os.environ.get(
    "SERVICE_TEXT", "Wiederzulassung eines Gebrauchtfahrzeugs"
).strip()

SAFE_SERVICE_SLUG = re.sub(r"[^a-z0-9]+", "_", SERVICE_TEXT.lower()).strip("_") or "kfz"
STATE_FILE = os.environ.get("STATE_FILE", f"last_dates_{SAFE_SERVICE_SLUG}.json").strip()


def normalize_text(s: str) -> str:
    return " ".join((s or "").split()).strip().lower()


def service_matches(haystack: str, target: str) -> bool:
    h = normalize_text(haystack)
    t = normalize_text(target)
    if not h or not t:
        return False
    if t in h:
        return True
    if "wiederzulassung" in t:
        return "wiederzulassung" in h and "gebrauchtfahrzeug" in h
    tokens = [tok for tok in re.split(r"\W+", t) if len(tok) >= 4]
    return bool(tokens) and all(tok in h for tok in tokens)


def parse_env_date(raw: str):
    if not raw:
        return None
    for fmt in ("%Y-%m-%d", "%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
        except ValueError:
            pass
    parts = re.split(r"[-./]", raw.strip())
    if len(parts) == 3 and len(parts[0]) == 4:
        try:
            return datetime(int(parts[0]), int(parts[1]), int(parts[2])).date()
        except ValueError:
            pass
    print(f"WARN: Invalid date env ignored: {raw}")
    return None


DATE_FROM_DT = parse_env_date(DATE_FROM)
DATE_TO_DT = parse_env_date(DATE_TO)


def load_previous_dates() -> list[str]:
    if not os.path.exists(STATE_FILE):
        return []
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as f:
            data = json.load(f)
            if isinstance(data, list):
                return sorted(set(str(x) for x in data))
    except Exception as exc:
        print("WARN: Could not read state file:", exc)
    return []


def save_current_dates(dates: list[str]) -> None:
    try:
        with open(STATE_FILE, "w", encoding="utf-8") as f:
            json.dump(sorted(set(dates)), f, ensure_ascii=False, indent=2)
    except Exception as exc:
        print("WARN: Could not write state file:", exc)


def send_telegram(text: str) -> bool:
    if not BOT_TOKEN or not CHAT_ID:
        print("Telegram skipped: missing BOT_TOKEN or CHAT_ID")
        return False
    url = "https://api.telegram.org/bot" + BOT_TOKEN + "/sendMessage"
    try:
        resp = requests.post(
            url,
            data={
                "chat_id": CHAT_ID,
                "text": text[:4000],
                "disable_web_page_preview": "true",
            },
            timeout=20,
        )
        preview = resp.text[:300]
        print("Telegram status=" + str(resp.status_code) + " body=" + preview)
        return resp.ok
    except Exception as exc:
        print("Telegram request failed:", exc)
        return False


def is_404_page(url: str, body: str) -> bool:
    u = (url or "").lower()
    b = (body or "").lower()
    return "not_found" in u or "fehler 404" in b or "seite nicht gefunden" in b


def is_buergeramt_page(url: str, body: str) -> bool:
    u = (url or "").lower()
    b = (body or "").lower()
    return "/buergeramt" in u or "bürgerämter" in b


def is_kfz_booking_page(url: str, body: str) -> bool:
    u = (url or "").lower()
    b = (body or "").lower()
    if is_buergeramt_page(url, body) or is_404_page(url, body):
        return False
    on_domain = "termin.hannover-stadt.de" in u or "termin.hannover.gov.de" in u
    return on_domain and ("/kfz" in u or "kfz-zulassungsbehörde" in b)


def safe_goto(page, url: str, timeout_ms: int = 35000) -> bool:
    try:
        page.goto(url, wait_until="domcontentloaded", timeout=timeout_ms)
        page.wait_for_timeout(1200)
        return True
    except PlaywrightTimeoutError:
        print(f"Timeout goto {url} ({timeout_ms}ms)")
        return False
    except Exception as exc:
        print(f"Error goto {url}: {exc}")
        return False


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


def find_portal_kfz_href(page) -> str | None:
    if not safe_goto(page, PORTAL_URL, timeout_ms=25000):
        return None
    dismiss_cookie_or_consent_if_present(page)

    found = []
    for frame in page.frames:
        base = frame.url or page.url
        try:
            anchors = frame.locator("a[href]")
            for i in range(min(anchors.count(), 300)):
                raw_href = (anchors.nth(i).get_attribute("href") or "").strip()
                if not raw_href or raw_href.startswith("#") or raw_href.startswith("javascript:"):
                    continue
                full = urljoin(base, raw_href)
                low = full.lower().rstrip("/")
                if any(bad in low for bad in ("buergeramt", "fahrerlaubnis", "standesamt", "gewerbe")):
                    continue
                if (
                    "termin.hannover-stadt.de/kfz" in low
                    or ("termin.hannover.gov.de" in low and "/kfz" in low)
                ):
                    found.append(full)
        except Exception:
            pass

    if found:
        print("Portal KFZ hrefs:", found[:5])
        return found[0]
    return None


def open_kfz_booking(page, use_portal_href: bool = True):
    target_url = KFZ_BOOKING_URL
    if use_portal_href:
        portal_href = find_portal_kfz_href(page)
        if portal_href:
            target_url = portal_href

    print("Opening KFZ URL:", target_url)
    if not safe_goto(page, target_url, timeout_ms=40000) and target_url != KFZ_BOOKING_URL:
        print("Fallback direct KFZ URL:", KFZ_BOOKING_URL)
        safe_goto(page, KFZ_BOOKING_URL, timeout_ms=40000)

    dismiss_cookie_or_consent_if_present(page)
    return page


def find_service_select_in_frame(frame):
    labels = frame.locator("label")
    for i in range(min(labels.count(), 180)):
        lbl = labels.nth(i)
        txt = lbl.inner_text() or ""
        if service_matches(txt, SERVICE_TEXT):
            for_id = (lbl.get_attribute("for") or "").strip()
            if for_id:
                sel = frame.locator(f"select#{for_id}, [id='{for_id}']")
                if sel.count() > 0:
                    return sel.first

    svc_loc = frame.get_by_text(SERVICE_TEXT, exact=False)
    for i in range(min(svc_loc.count(), 12)):
        el = svc_loc.nth(i)
        anc = el.locator(
            "xpath=ancestor::*[self::tr or self::li or self::fieldset or self::div]"
            "[count(.//select)=1]"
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
            select_box.select_option(
                value=val if val else None,
                label=lbl if not val else None,
            )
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
        if service_matches(txt, SERVICE_TEXT):
            target_frame = frame
            select_box = find_service_select_in_frame(frame)
            if select_box is not None:
                break

    if target_frame is None or select_box is None:
        print(f"WARN: SERVICE_TEXT or select not found for: {SERVICE_TEXT}")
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
        'button:has-text("Weiter"), input[type="submit"][value*="Weiter"], '
        'input[type="button"][value*="Weiter"], a:has-text("Weiter")'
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
        if DATE_FROM_DT and dt < DATE_FROM_DT:
            continue
        if DATE_TO_DT and dt > DATE_TO_DT:
            continue
        parsed.append(dt.isoformat())
    return sorted(set(parsed))


def run_once(use_portal_href: bool = True) -> tuple[str, str, str]:
    final_url = ""
    body_text = ""
    visible_blob = ""

    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        context = browser.new_context(locale="de-DE")
        page = context.new_page()
        page.set_default_timeout(25000)

        try:
            active_page = open_kfz_booking(page, use_portal_href=use_portal_href)
            print("URL after entry:", active_page.url)

            body_check = ""
            try:
                body_check = active_page.locator("body").inner_text()
            except Exception:
                pass

            if is_buergeramt_page(active_page.url, body_check):
                print("Redirected to Bürgeramt -> forcing direct KFZ URL")
                safe_goto(active_page, KFZ_BOOKING_URL, timeout_ms=40000)
                print("URL after direct KFZ:", active_page.url)

            select_service_and_continue(active_page)
            print("URL after Weiter:", active_page.url)

            final_url = active_page.url
            try:
                body_text = active_page.locator("body").inner_text()
            except Exception:
                body_text = ""
            visible_blob = collect_visible_text(active_page)
            try:
                print("PAGE_TITLE:", active_page.title())
            except Exception:
                pass
            print("TEXT_HEAD:", " ".join(body_text.split())[:400])
        finally:
            try:
                page.screenshot(
                    path="last_check.png",
                    full_page=False,
                    animations="disabled",
                    timeout=10000,
                )
            except Exception as exc:
                print("Screenshot failed:", exc)
            browser.close()

    return final_url, body_text, visible_blob


def main() -> int:
    print(f"Checking service: {SERVICE_TEXT} | state={STATE_FILE}")
    final_url, body_text, visible_blob = run_once(use_portal_href=True)

    expired = "session_expired" in final_url or "Sitzung ist abgelaufen" in body_text
    not_found = is_404_page(final_url, body_text)
    on_kfz = is_kfz_booking_page(final_url, visible_blob)
    on_calendar = (
        "Auswahl des Termins" in visible_blob
        or "Tage mit verfügbaren Terminen" in visible_blob
    )

    if expired or not on_kfz or not on_calendar:
        print("Retrying once with direct KFZ booking URL...")
        final_url, body_text, visible_blob = run_once(use_portal_href=False)
        expired = "session_expired" in final_url or "Sitzung ist abgelaufen" in body_text
        not_found = is_404_page(final_url, body_text)
        on_kfz = is_kfz_booking_page(final_url, visible_blob)
        on_calendar = (
            "Auswahl des Termins" in visible_blob
            or "Tage mit verfügbaren Terminen" in visible_blob
        )

    if expired:
        print("Skipped Telegram alert because session expired.")
        return 0
    if not_found:
        print("Skipped Telegram alert because page returned 404.")
        return 0
    if not on_kfz:
        print("Skipped Telegram alert because final URL is not KFZ booking.")
        return 0
    if not on_calendar:
        print("Skipped Telegram alert because calendar step was not reached.")
        return 0

    dates = extract_dates(visible_blob)
    prev_dates = load_previous_dates()
    print(f"التواريخ الظاهرة {len(dates)} : {dates} | السابقة: {prev_dates}")

    if dates:
        new_dates = [d for d in dates if d not in prev_dates]
        if new_dates or TEST_NOTIFY:
            msg = (
                f"{SERVICE_TEXT}\n"
                f"مواعيد متاحة ضمن النطاق:\n"
                + "\n".join(dates)
            )
            if send_telegram(msg):
                save_current_dates(dates)
            else:
                print("ERROR: Telegram send failed for dates.")
        else:
            print("No new dates compared to previous run; skipping Telegram alert.")
            save_current_dates(dates)
    else:
        if prev_dates:
            save_current_dates([])
        if TEST_NOTIFY:
            send_telegram(
                f"{SERVICE_TEXT}\n"
                f"لا توجد مواعيد متاحة بين {DATE_FROM} و {DATE_TO}."
            )

    return 0


if __name__ == "__main__":
    sys.exit(main())
