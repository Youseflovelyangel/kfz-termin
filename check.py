import json
import os
import re
import sys
from datetime import datetime
from urllib.parse import urljoin
import requests
from playwright.sync_api import sync_playwright, TimeoutError as PlaywrightTimeoutError

PORTAL_URL = "https://hannover.gov.de/termine"
KFZ_BOOKING_URL = "https://termin.hannover-stadt.de/kfz"
STATE_FILE = "last_dates.json"

BOT_TOKEN = os.environ.get("BOT_TOKEN", "").strip()
CHAT_ID = os.environ.get("CHAT_ID", "").strip()
TEST_NOTIFY = os.environ.get("TEST_NOTIFY", "0").strip() == "1"
DATE_FROM = os.environ.get("DATE_FROM", "").strip()
DATE_TO = os.environ.get("DATE_TO", "").strip()
SERVICE_TEXT = os.environ.get("SERVICE_TEXT", "Erstzulassung eines Neufahrzeugs").strip()


def parse_env_date(raw: str):
    if not raw:
        return None
    for fmt in ("%Y-%m-%d", "%d.%m.%Y"):
        try:
            return datetime.strptime(raw, fmt).date()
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
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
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
        print(f"Telegram status={resp.status_code} body={resp.text[:300]}")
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
    print("Chosen select id
