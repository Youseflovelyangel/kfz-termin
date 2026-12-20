import os
import re
from datetime import datetime
import requests
from playwright.sync_api import sync_playwright

# --- إعداداتك الخاصة (عدّلها حسب حاجتك) ---
START_URL = "https://termin.hannover.gov.de/m/kfz/extern/calendar/?uid=c5fa0833-b05c-43f5-a19a-450621f3fc9b&wsid=c65d5da1-3532-4d52-a27a-6c205eb6b7d0&lang=de&set_lang_ui=de&rev=Gol1S#top"

# جزء من نص المعاملة كما يظهر في الصفحة (مثلاً: Zulassung أو Umschreibung أو Saisonkennzeichen)
SERVICE_KEYWORD = "Zulassung"

# نطاق التواريخ المطلوب (بصيغة YYYY-MM-DD)
DATE_FROM = "2026-12-21"
DATE_TO   = "2027-12-28"
# -------------------------------------------

BOT_TOKEN = os.environ["BOT_TOKEN"]
CHAT_ID = os.environ["CHAT_ID"]

def send_telegram(text):
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/sendMessage"
    requests.post(url, data={"chat_id": CHAT_ID, "text": text})

def is_in_range(date_str):
    # يحول صيغة DD.MM.YYYY الألمانية إلى تاريخ ويقارنها
    dt = datetime.strptime(date_str, "%d.%m.%Y").date()
    d_from = datetime.strptime(DATE_FROM, "%Y-%m-%d").date()
    d_to = datetime.strptime(DATE_TO, "%Y-%m-%d").date()
    return d_from <= dt <= d_to

def main():
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=True)
        page = browser.new_page(locale="de-DE")
        page.goto(START_URL, wait_until="networkidle", timeout=60000)
        page.wait_for_timeout(2000)

        # إذا رجعنا لصفحة اختيار المعاملة والعدد
        if page.locator("text=Weiter").count() > 0:
            # يبحث عن المعاملة ويختار 1 (أو يضغط +)
            row = page.locator(f"tr:has-text('{SERVICE_KEYWORD}'), div:has-text('{SERVICE_KEYWORD}')").first
            if row.count() > 0:
                if row.locator("select").count() > 0:
                    row.locator("select").first.select_option("1")
                elif row.locator("button:has-text('+')").count() > 0:
                    row.locator("button:has-text('+')").first.click()

            # يضغط زر Weiter للانتقال للتقويم
            page.locator("button:has-text('Weiter'), input[value*='Weiter']").first.click()
            page.wait_for_load_state("networkidle")
            page.wait_for_timeout(3000)

        # يقرأ كل النصوص في صفحة التقويم للبحث عن تواريخ بصيغة DD.MM.YYYY
        body_text = page.inner_text("body")
        found_dates = sorted(set(re.findall(r"\b\d{2}\.\d{2}\.202\d\b", body_text)))
        matching = [d for d in found_dates if is_in_range(d)]

        # حفظ لقطة شاشة للتأكد من أن السكربت وصل للصفحة الصحيحة
        page.screenshot(path="last_check.png", full_page=True)
        browser.close()

        if matching:
            msg = "✅ لقينا مواعيد متاحة في KFZ Hannover ضمن التاريخ المطلوب:\n" + "\n".join(matching)
            send_telegram(msg)
        else:
            print("لا توجد مواعيد ضمن النطاق. التواريخ الظاهرة:", found_dates)

if __name__ == "__main__":
    main()
