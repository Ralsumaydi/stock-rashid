import os, json, re, requests, feedparser, yfinance as yf
from datetime import datetime
from zoneinfo import ZoneInfo

TOKEN = os.environ["TELEGRAM_TOKEN"]
CHAT_ID = os.environ["TELEGRAM_CHAT_ID"]
SEEN_FILE = "seen.json"

# ================= الإعدادات =================
# --- تنبيهات الارتفاع: 20% ثم 30% ثم 40% ... كل مستوى مرة وحدة باليوم ---
FIRST_LEVEL = 20       # أول تنبيه
STEP = 10              # كل كم % تنبيه جديد
MIN_PRICE = 0.1        # أقل سعر سهم (دولار)
MIN_VOLUME = 200_000   # أقل حجم تداول اليوم (عدد أسهم)

# --- فلاتر السيولة (حط 0 لتعطيل الفلتر) ---
MIN_RVOL = 2.0              # الحجم النسبي: حجم اليوم / المتوسط. 2 = ضعف المعتاد
MIN_DOLLAR_VOLUME = 1_000_000  # قيمة التداول بالدولار (سعر x حجم) = الفلوس الداخلة

# --- الأخبار ---
MAX_NEWS_PER_RUN = 15

CATEGORIES = {
    "🤝 استحواذ/دمج": ["acquisition", "acquire", "acquires", "to be acquired", "merger",
                       "buyout", "takeover", "definitive agreement to be acquired"],
    "🏛 عقد حكومي": ["government contract", "awarded contract", "contract award", "department of defense",
                     "u.s. army", "u.s. navy", "u.s. air force", "nasa contract", "dod contract",
                     "awarded a contract", "federal contract", "pentagon", "darpa",
                     "space force", "contract with u.s.", "contract with the u.s.", "record contract",
                     "task order", "department of war", "u.s. government contract", "idiq"],
    "💊 FDA/أدوية": ["fda approval", "fda approves", "fda approved", "fda clearance", "fda grants",
                     "fast track", "breakthrough therapy", "orphan drug", "phase 3", "phase 2",
                     "topline results", "nda submission", "pdufa"],
    "💰 أرباح قوية": ["raises guidance", "raised guidance", "raises full-year", "record revenue",
                      "record quarter", "record earnings", "beats estimates", "beats expectations",
                      "exceeds expectations", "earnings beat"],
    "⚠️ إفلاس/خطر": ["bankruptcy", "chapter 11", "chapter 7", "delisting", "going concern"],
}

FEEDS = {
    "StockTitan": "https://www.stocktitan.net/rss",
    "PR Newswire": "https://www.prnewswire.com/rss/news-releases-list.rss",
    "Benzinga": "https://www.benzinga.com/feed",
    "Quantisnow PR": "https://www.quantisnow.com/rss/prs",
    "Quantisnow FDA": "https://www.quantisnow.com/rss/fda",
    "Quantisnow Financials": "https://www.quantisnow.com/rss/financials",
}
# اذا فشل RSS نقرأ الصفحة نفسها
HTML_PAGES = {
    "Benzinga": "https://www.benzinga.com/news",
}
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; StockAlertBot/1.0)"}
# =============================================

def send(text):
    try:
        requests.post(
            f"https://api.telegram.org/bot{TOKEN}/sendMessage",
            data={"chat_id": CHAT_ID, "text": text, "disable_web_page_preview": True},
            timeout=20,
        )
    except Exception as e:
        print("send error:", e)

def load_seen():
    try:
        return set(json.load(open(SEEN_FILE)))
    except Exception:
        return set()

def save_seen(seen):
    json.dump(sorted(seen)[-6000:], open(SEEN_FILE, "w"))

def fmt_num(n):
    n = n or 0
    for unit, d in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if n >= d:
            return f"{n/d:.1f}{unit}"
    return f"{n:.0f}"

def check_gainers(seen):
    today = datetime.now(ZoneInfo("America/New_York")).strftime("%Y-%m-%d")
    try:
        q = yf.EquityQuery("and", [
            yf.EquityQuery("gt", ["percentchange", FIRST_LEVEL]),
            yf.EquityQuery("eq", ["region", "us"]),
            yf.EquityQuery("gt", ["intradayprice", MIN_PRICE]),
            yf.EquityQuery("gt", ["dayvolume", MIN_VOLUME]),
        ])
        res = yf.screen(q, sortField="percentchange", sortAsc=False, size=50)
    except Exception as e:
        print("gainers error:", e)
        return

    for s in res.get("quotes", []):
        sym = s["symbol"]
        pct = s.get("regularMarketChangePercent") or 0
        price = s.get("regularMarketPrice") or 0
        vol = s.get("regularMarketVolume") or 0
        avg = s.get("averageDailyVolume3Month") or 0
        prev = s.get("regularMarketPreviousClose") or 0
        opn = s.get("regularMarketOpen") or 0

        rvol = (vol / avg) if avg else 0
        dollar_vol = price * vol
        gap = ((opn - prev) / prev * 100) if prev and opn else 0

        if pct < FIRST_LEVEL:
            continue
        if MIN_RVOL and rvol < MIN_RVOL:
            continue
        if MIN_DOLLAR_VOLUME and dollar_vol < MIN_DOLLAR_VOLUME:
            continue

        # أعلى مستوى وصله السهم: 20, 30, 40 ...
        level = FIRST_LEVEL + int((pct - FIRST_LEVEL) // STEP) * STEP
        keys = [f"gain:{today}:{sym}:{l}" for l in range(FIRST_LEVEL, level + 1, STEP)]
        if keys[-1] in seen:
            continue
        for k in keys:  # نعلّم كل المستويات السابقة عشان ما تجي لاحقاً
            seen.add(k)

        flow = "🔥 سيولة قوية" if rvol >= 5 else ("✅ سيولة جيدة" if rvol >= 2 else "")
        send(f"🚀 {sym} تعدى +{level}%  (الحين {pct:.1f}%)\n"
             f"{s.get('shortName', '')}\n"
             f"السعر: ${price:.2f} | Gap: {gap:+.1f}%\n"
             f"الحجم: {fmt_num(vol)} | الحجم النسبي: {rvol:.1f}x\n"
             f"قيمة التداول: ${fmt_num(dollar_vol)}  {flow}\n"
             f"https://finance.yahoo.com/quote/{sym}")

def categorize(text):
    t = text.lower()
    for cat, words in CATEGORIES.items():
        if any(w in t for w in words):
            return cat
    return None

def scrape_links(page_url):
    """احتياط: نقرأ روابط المقالات من الصفحة مباشرة"""
    html = requests.get(page_url, headers=HEADERS, timeout=25).text
    out, seen_links = [], set()
    for href, text in re.findall(r'<a[^>]+href="([^"]+)"[^>]*>(.*?)</a>', html, re.S):
        title = re.sub(r"<[^>]+>", " ", text)
        title = re.sub(r"\s+", " ", title).strip()
        if href.startswith("/"):
            href = "https://www.benzinga.com" + href
        if re.search(r"/\d{2}/\d{2}/\d{5,}/", href) and len(title) > 25 and href not in seen_links:
            seen_links.add(href)
            out.append({"id": href, "link": href, "title": title, "summary": ""})
    return out

def get_entries(name, url):
    entries = []
    try:
        r = requests.get(url, headers=HEADERS, timeout=25)
        entries = feedparser.parse(r.content).entries
        print(name, "RSS", r.status_code, len(entries), "items")
    except Exception as ex:
        print(name, "RSS error:", ex)
    if not entries and name in HTML_PAGES:
        try:
            entries = scrape_links(HTML_PAGES[name])
            print(name, "HTML", len(entries), "items")
        except Exception as ex:
            print(name, "HTML error:", ex)
    return entries

def check_news(seen, first_run):
    sent = 0
    for name, url in FEEDS.items():
        for e in get_entries(name, url)[:60]:
            uid = "news:" + (e.get("id") or e.get("link", ""))
            if uid in seen:
                continue
            seen.add(uid)
            if first_run or sent >= MAX_NEWS_PER_RUN:
                continue
            text = e.get("title", "") + " " + re.sub("<[^>]+>", " ", e.get("summary", ""))
            cat = categorize(text)
            if not cat:
                continue
            m = re.search(r"\((?:NASDAQ|NYSE|NYSE American|AMEX|OTC\w*)[:\s]+([A-Z.]{1,6})\)", text)
            tick = f" [{m.group(1)}]" if m else ""
            send(f"{cat}{tick}\n{e.get('title')}\n📰 {name}\n{e.get('link')}")
            sent += 1

if __name__ == "__main__":
    first_run = not os.path.exists(SEEN_FILE)
    seen = load_seen()
    if first_run:
        send("✅ البوت اشتغل، التنبيهات بتوصلك هنا.")
    check_gainers(seen)
    check_news(seen, first_run)
    save_seen(seen)
