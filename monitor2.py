import os, json, re, time, traceback, requests
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

try:
    import feedparser
except Exception:
    feedparser = None
try:
    import yfinance as yf
except Exception:
    yf = None

TOKEN = os.environ.get("TELEGRAM_TOKEN", "")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "")
STATE_FILE = "seen2.json"
ET = ZoneInfo("America/New_York")

# ======================= الإعدادات (عدّل هنا) =======================
# --- كتم التحذيرات (إفلاس / طرح أسهم / تجزئة عكسية) ---
MUTE_WARNINGS = True       # True = ما يرسل تحذيرات الإفلاس والطرح. False = يرسلها

# --- ارتفاع الأسهم أثناء السوق ---
EARLY_LEVEL = 8            # تنبيه مبكر يبدأ من هذي النسبة (حط 0 لتعطيله)
EARLY_MIN_RVOL = 3.0       # التنبيه المبكر يحتاج حجم نسبي أعلى
FIRST_LEVEL = 20           # أول تنبيه عادي
STEP = 10                  # 20 ثم 30 ثم 40 ...
MIN_PRICE = 0.1
MIN_VOLUME = 200_000
MIN_RVOL = 2.0
MIN_DOLLAR_VOLUME = 1_000_000
MAX_GAINERS_PER_RUN = 12

# --- قبل الفتح وبعد الإغلاق (للأسهم اللي طلع لها خبر) ---
EXT_FIRST_LEVEL = 10
EXT_STEP = 10
EXT_MIN_DOLLAR_VOLUME = 150_000
MAX_EXT_SYMBOLS = 25

# --- الأخبار ---
MAX_NEWS_PER_RUN = 40      # التشغيل صار كل ساعة، فرفعنا السقف
MAX_PRICE_LOOKUPS = 20     # كم سهم نفحص سعره لكل تشغيل
NOT_MOVED_PCT = 5          # تحت هذي النسبة نعتبر السهم "لسا ما تحرك"
STALE_MINUTES = 90         # لو آخر سعر أقدم من كذا نعتبر السوق مسكر

CATEGORIES = {
    "⚠️ تحذير: طرح أسهم/إفلاس": [
        "bankruptcy", "chapter 11", "chapter 7", "delisting", "going concern",
        "public offering", "registered direct", "private placement", "at-the-market",
        "underwritten offering", "proposed offering", "reverse stock split", "reverse split"],
    "🤝 استحواذ/دمج": [
        "acquisition", "acquire", "merger", "buyout", "takeover", "to be acquired",
        "definitive agreement", "tender offer", "going private", "take private",
        "strategic alternatives", "strategic review"],
    "🏛 عقد حكومي": [
        "government contract", "awarded contract", "contract award", "department of defense",
        "u.s. army", "u.s. navy", "u.s. air force", "dod contract", "federal contract",
        "pentagon", "darpa", "space force", "contract with u.s.", "contract with the u.s.",
        "record contract", "task order", "department of war", "u.s. government contract",
        "idiq", "multi-year contract", "purchase order", "department of homeland security",
        "department of energy", "air force", "sbir", "nasa", "army", "navy",
        "awarded a contract", "awarded a $", "awarded an order", "awarded a task order",
        "awarded a purchase order", "awarded a multi", "awarded a prime", "awarded a sole",
        "awarded a government", "awarded a u.s.", "awarded a delivery order"],
    "💊 FDA/أدوية": [
        "fda approv", "fda clearance", "fda grants", "fda cleared", "fast track",
        "breakthrough therapy", "breakthrough device", "orphan drug", "phase 3", "phase 2",
        "topline", "nda submission", "new drug application", "pdufa", "510(k)",
        "premarket approval", "biologics license", "emergency use authorization",
        "clinical hold", "primary endpoint"],
    "💰 أرباح قوية": [
        "raises guidance", "raised guidance", "raising guidance", "raises full-year",
        "raises full year", "raises outlook", "raises fy", "record revenue", "record quarter",
        "record earnings", "record results", "record sales", "beats estimates",
        "beats expectations", "exceeds expectations", "above expectations", "earnings beat",
        "preliminary results", "preliminary revenue"],
    "📌 حدث مهم": [
        "stock split", "uplist", "regains compliance", "regained compliance",
        "special dividend", "share buyback", "stock repurchase", "share repurchase"],
    "🤖 ذكاء اصطناعي": [
        "ai partnership", "ai agreement", "ai contract", "ai collaboration",
        "ai data center", "ai infrastructure", "ai supply", "ai deployment",
        "ai order", "ai purchase", "ai licensing", "ai license",
        "artificial intelligence partnership", "artificial intelligence agreement",
        "artificial intelligence contract", "artificial intelligence collaboration",
        "agentic ai", "generative ai partnership", "generative ai agreement",
        "partnership with nvidia", "collaboration with nvidia", "nvidia inception",
        "nvidia partner", "partnership with openai", "partnership with microsoft",
        "partnership with google", "partnership with amazon", "gpu cluster",
        "gpu supply", "gpu agreement", "launches ai", "unveils ai"],
    "🤝 شراكة/عقد تجاري": [
        "strategic partnership", "strategic collaboration", "supply agreement",
        "master services agreement", "exclusive license", "exclusive licensing",
        "licensing agreement", "license agreement", "distribution agreement",
        "commercial agreement", "multi-year agreement", "binding agreement",
        "definitive supply", "signs agreement", "enters into agreement",
        "secures order", "secures contract", "receives order",
        "receives purchase order", "framework agreement", "offtake agreement"],
}
# كلمات قصيرة نطابقها كاملة فقط (عشان nasa ما تلقط nasal)
STRICT = {"nasa", "army", "navy", "idiq", "sbir"}

FEEDS = {
    "StockTitan": "https://www.stocktitan.net/rss",
    "PR Newswire": "https://www.prnewswire.com/rss/news-releases-list.rss",
    "Benzinga": "https://www.benzinga.com/feed",
    "Quantisnow PR": "https://www.quantisnow.com/rss/prs",
    "Quantisnow FDA": "https://www.quantisnow.com/rss/fda",
    "Quantisnow Financials": "https://www.quantisnow.com/rss/financials",
}
HTML_PAGES = {"Benzinga": "https://www.benzinga.com/news"}
HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; StockAlertBot/2.0)"}
# =====================================================================

def _build(words):
    parts = []
    for w in words:
        tail = "(?!\\w)" if w in STRICT else "\\w*"
        parts.append("(?<!\\w)" + re.escape(w) + tail)
    return re.compile("|".join(parts), re.I)

PATTERNS = {cat: _build(ws) for cat, ws in CATEGORIES.items()}
WARN_CAT = next(iter(CATEGORIES))
TICKER_RE = re.compile(
    r"\(\s*(?i:NASDAQ|NYSE(?:\s*American|\s*Arca)?|NYSEAMERICAN|AMEX|OTC\w*)\s*[:\-]\s*"
    r"([A-Z]{1,5}(?:\.[A-Z])?)\s*\)")
JUNK_NAME = re.compile(r"\b(warrants?|units?|rights?|preferred|depositary|notes due)\b", re.I)
JUNK_SYM = re.compile(r"[-.](W|WS|WT|U|UN|R|RT)$")

def send(text):
    if not TOKEN or not CHAT_ID:
        print("[DRY]", text.replace("\n", " | "))
        return
    for attempt in range(2):
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{TOKEN}/sendMessage",
                data={"chat_id": CHAT_ID, "text": text, "disable_web_page_preview": True},
                timeout=20)
            if r.status_code == 429 and attempt == 0:
                wait = (r.json().get("parameters") or {}).get("retry_after", 5)
                time.sleep(min(wait, 30))
                continue
            break
        except Exception as e:
            print("send error:", e)
            break
    time.sleep(0.4)

# ------------------------- الحالة -------------------------
# seen   : مفاتيح التنبيهات (ارتفاعات وغيرها) + مفاتيح الأخبار القديمة
# recent : الأخبار الجديدة (الرابط + العنوان) مع وقتها، وتنحذف بعد 72 ساعة
def load_state():
    try:
        d = json.load(open(STATE_FILE))
        if isinstance(d, list):
            d = {"seen": d}
        return {"seen": set(d.get("seen", [])), "news": d.get("news", {}),
                "recent": d.get("recent", {})}
    except Exception:
        return {"seen": set(), "news": {}, "recent": {}}

def save_state(st):
    cutoff = time.time() - 72 * 3600
    news = {k: v for k, v in st["news"].items() if v.get("ts", 0) >= cutoff}
    recent = {k: v for k, v in st["recent"].items() if v >= cutoff}
    json.dump({"seen": sorted(st["seen"])[-8000:], "news": news, "recent": recent},
              open(STATE_FILE, "w"), ensure_ascii=False)

# ------------------------- أدوات -------------------------
def fmt_num(n):
    n = n or 0
    for unit, d in (("B", 1e9), ("M", 1e6), ("K", 1e3)):
        if n >= d:
            return f"{n/d:.1f}{unit}"
    return f"{n:.0f}"

def is_junk(sym, name=""):
    if JUNK_SYM.search(sym or ""):
        return True
    if len(sym or "") == 5 and sym.endswith("W"):
        return True
    return bool(JUNK_NAME.search(name or ""))

SPAM_RE = re.compile(
    r"class action|investigat|shareholder alert|equity alert|investor alert|"
    r"securities fraud|securities litigation|law firm|law offices|attorney|"
    r"fair deal|fair to shareholders|fiduciary|lawsuit|lost money|"
    r"halper sadeh|rosen law|pomerantz|monteverde|levi & korsinsky|ademi|"
    r"bragar|kahn swick|faruqi|schall|gross law|johnson fistel|"
    r"encourages .{0,40}investors|reminds .{0,40}investors", re.I)

def categorize(text):
    if SPAM_RE.search(text):      # إعلانات مكاتب المحاماة ما تهمنا
        return None
    for cat, pat in PATTERNS.items():
        if pat.search(text):
            return cat
    return None

def extract_ticker(text):
    m = TICKER_RE.search(text)
    return m.group(1) if m else None

def title_key(title):
    """مفتاح للعنوان: نفس الخبر لو نزل من أكثر من مصدر ما نرسله مرتين."""
    t = (title or "").split(" | ")[0].lower()      # نشيل ذيل StockTitan مثل "| VTGN Stock News"
    t = re.sub(r"[^a-z0-9]+", " ", t).strip()
    return ("title:" + t[:120]) if t else ""

def market_open(now=None):
    now = now or datetime.now(ET)
    t = now.hour * 60 + now.minute
    return now.weekday() < 5 and 9 * 60 + 30 <= t < 16 * 60

SESSION_LABEL = {"pre": "قبل الفتح", "post": "بعد الإغلاق", "regular": "أثناء السوق"}

def compute_move(rows, closes, now):
    """rows: [(datetime_ET, close, volume)] مرتبة. closes: {date: close يومي}"""
    if not rows:
        return None
    dt, price, _ = rows[-1]
    d, tm = dt.date(), dt.hour * 60 + dt.minute
    if tm >= 16 * 60:
        session = "post"
        ref = closes.get(d)
        if ref is None:
            prior = [x for x in closes if x <= d]
            ref = closes[max(prior)] if prior else None
        bars = [r for r in rows if r[0].date() == d and r[0].hour * 60 + r[0].minute >= 16 * 60]
    else:
        prior = [x for x in closes if x < d]
        ref = closes[max(prior)] if prior else None
        if tm < 9 * 60 + 30:
            session = "pre"
            bars = [r for r in rows if r[0].date() == d and r[0].hour * 60 + r[0].minute < 9 * 60 + 30]
        else:
            session = "regular"
            bars = [r for r in rows if r[0].date() == d]
    if not ref:
        return None
    dollar = sum(r[1] * (r[2] or 0) for r in bars)
    age = (now - dt).total_seconds() / 60
    return {"price": price, "pct": (price / ref - 1) * 100, "session": session,
            "date": d.isoformat(), "dollar_vol": dollar, "age_min": age, "stale": age > STALE_MINUTES}

def get_move(sym):
    if yf is None:
        return None
    try:
        t = yf.Ticker(sym)
        m = t.history(period="2d", interval="1m", prepost=True)
        dly = t.history(period="10d", interval="1d")
        if m is None or m.empty or dly is None or dly.empty:
            return None
        rows = [(i.tz_convert(ET).to_pydatetime(), float(r["Close"]), float(r["Volume"]))
                for i, r in m.iterrows() if r["Close"] == r["Close"]]
        closes = {i.date(): float(r["Close"]) for i, r in dly.iterrows() if r["Close"] == r["Close"]}
        return compute_move(rows, closes, datetime.now(ET))
    except Exception as e:
        print("move error", sym, e)
        return None

def recent_news_line(sym, st):
    n = st["news"].get(sym)
    if n and time.time() - n.get("ts", 0) < 48 * 3600:
        return f"📰 {n['t']}\n{n['l']}"
    if yf is not None:
        try:
            items = yf.Ticker(sym).news or []
            if items:
                c = items[0].get("content") or items[0]
                title = c.get("title")
                link = (c.get("canonicalUrl") or {}).get("url") or c.get("link") or ""
                if title:
                    return f"📰 آخر خبر: {title}\n{link}".strip()
        except Exception as e:
            print("yf news error", sym, e)
    return "📰 ما لقيت خبر واضح للسبب"

# ------------------------- ارتفاع الأسهم أثناء السوق -------------------------
def check_gainers(st, first_run):
    seen = st["seen"]
    silent = first_run and not market_open()   # أول تشغيل والسوق مسكر: نسجل بدون تنبيه
    try:
        low = EARLY_LEVEL if EARLY_LEVEL else FIRST_LEVEL
        q = yf.EquityQuery("and", [
            yf.EquityQuery("gt", ["percentchange", low]),
            yf.EquityQuery("eq", ["region", "us"]),
            yf.EquityQuery("gt", ["intradayprice", MIN_PRICE]),
            yf.EquityQuery("gt", ["dayvolume", MIN_VOLUME]),
        ])
        res = yf.screen(q, sortField="percentchange", sortAsc=False, size=100)
    except Exception as e:
        print("gainers error:", e)
        return
    sent = 0
    for s in res.get("quotes", []):
        sym = s["symbol"]
        name = s.get("shortName", "") or ""
        if is_junk(sym, name):
            continue
        pct = s.get("regularMarketChangePercent") or 0
        price = s.get("regularMarketPrice") or 0
        vol = s.get("regularMarketVolume") or 0
        avg = s.get("averageDailyVolume3Month") or 0
        prev = s.get("regularMarketPreviousClose") or 0
        opn = s.get("regularMarketOpen") or 0
        rt = s.get("regularMarketTime")
        day = (datetime.fromtimestamp(rt, ET).strftime("%Y-%m-%d") if rt
               else datetime.now(ET).strftime("%Y-%m-%d"))
        rvol = (vol / avg) if avg else 0
        dollar = price * vol
        gap = ((opn - prev) / prev * 100) if prev and opn else 0
        if dollar < MIN_DOLLAR_VOLUME or vol < MIN_VOLUME:
            continue

        mcap = s.get("marketCap") or 0
        shares = s.get("sharesOutstanding") or 0
        size_line = ""
        if mcap or shares:
            size_line = f"\nالقيمة السوقية: ${fmt_num(mcap)} | الأسهم: {fmt_num(shares)}"
        flow = "🔥 سيولة قوية" if rvol >= 5 else ("✅ سيولة جيدة" if rvol >= 2 else "")
        body = (f"{name}\nالسعر: ${price:.2f} | Gap: {gap:+.1f}%\n"
                f"الحجم: {fmt_num(vol)} | الحجم النسبي: {rvol:.1f}x\n"
                f"قيمة التداول: ${fmt_num(dollar)}  {flow}{size_line}")
        link = f"https://finance.yahoo.com/quote/{sym}"

        if pct >= FIRST_LEVEL:
            if MIN_RVOL and rvol < MIN_RVOL:
                continue
            level = FIRST_LEVEL + int((pct - FIRST_LEVEL) // STEP) * STEP
            keys = [f"gain:{day}:{sym}:{l}" for l in range(FIRST_LEVEL, level + 1, STEP)]
            if keys[-1] in seen:
                continue
            if not silent and sent >= MAX_GAINERS_PER_RUN:
                break
            seen.update(keys)
            seen.add(f"early:{day}:{sym}")
            if silent:
                continue
            send(f"🚀 {sym} تعدى +{level}%  (الحين {pct:.1f}%)\n{body}\n"
                 f"{recent_news_line(sym, st)}\n{link}")
            sent += 1
        elif EARLY_LEVEL and pct >= EARLY_LEVEL:
            if rvol < EARLY_MIN_RVOL:
                continue
            key = f"early:{day}:{sym}"
            if key in seen:
                continue
            if not silent and sent >= MAX_GAINERS_PER_RUN:
                break
            seen.add(key)
            if silent:
                continue
            send(f"⚡ مبكر: {sym} +{pct:.1f}%  (لسا تحت {FIRST_LEVEL}%)\n{body}\n"
                 f"{recent_news_line(sym, st)}\n{link}")
            sent += 1

# ------------------------- قبل الفتح / بعد الإغلاق -------------------------
def check_extended(st):
    now = datetime.now(ET)
    if now.weekday() >= 5 or market_open(now):
        return
    cutoff = time.time() - 20 * 3600
    syms = [k for k, v in sorted(st["news"].items(), key=lambda kv: -kv[1].get("ts", 0))
            if v.get("ts", 0) >= cutoff][:MAX_EXT_SYMBOLS]
    for sym in syms:
        mv = get_move(sym)
        if not mv or mv["stale"] or mv["session"] == "regular":
            continue
        if mv["pct"] < EXT_FIRST_LEVEL or mv["dollar_vol"] < EXT_MIN_DOLLAR_VOLUME:
            continue
        level = EXT_FIRST_LEVEL + int((mv["pct"] - EXT_FIRST_LEVEL) // EXT_STEP) * EXT_STEP
        keys = [f"ext:{mv['date']}:{mv['session']}:{sym}:{l}"
                for l in range(EXT_FIRST_LEVEL, level + 1, EXT_STEP)]
        if keys[-1] in st["seen"]:
            continue
        st["seen"].update(keys)
        n = st["news"][sym]
        send(f"🌙 {SESSION_LABEL[mv['session']]}: {sym} {mv['pct']:+.1f}%\n"
             f"السعر: ${mv['price']:.2f} | قيمة التداول بهذي الفترة: ${fmt_num(mv['dollar_vol'])}\n"
             f"📰 {n['t']}\n{n['l']}\nhttps://finance.yahoo.com/quote/{sym}")

# ------------------------- الأخبار -------------------------
def scrape_links(page_url):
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

def price_status(cat, mv):
    if not mv:
        return "", ""
    lab = SESSION_LABEL[mv["session"]]
    if mv["stale"]:
        return "", (f"🕒 السوق مسكر الحين. آخر حركة للسهم {mv['pct']:+.1f}% ({lab}) "
                    f"بسعر ${mv['price']:.2f}")
    if cat != WARN_CAT and mv["pct"] < NOT_MOVED_PCT:
        return "⚡ خبر جديد والسهم لسا ما تحرك\n", (
            f"السهم الحين {mv['pct']:+.1f}% ({lab}) بسعر ${mv['price']:.2f}")
    return "", f"📈 السهم الحين {mv['pct']:+.1f}% ({lab}) بسعر ${mv['price']:.2f}"

def check_news(st, first_run):
    seen, recent = st["seen"], st["recent"]

    def mark(uid, tkey):
        now = time.time()
        recent[uid] = now
        if tkey:
            recent[tkey] = now

    sent = lookups = 0
    for name, url in FEEDS.items():
        for e in get_entries(name, url)[:60]:
            uid = "news:" + (e.get("id") or e.get("link", ""))
            tkey = title_key(e.get("title", ""))
            if uid in seen or uid in recent or (tkey and tkey in recent):
                continue
            text = e.get("title", "") + " " + re.sub("<[^>]+>", " ", e.get("summary", ""))
            cat = categorize(text)
            if MUTE_WARNINGS and cat == WARN_CAT:
                mark(uid, tkey)          # نتخطاه تماماً ولا نحفظه كخبر للسهم
                continue
            tick = extract_ticker(text) if cat else None
            if tick and cat:
                st["news"][tick] = {"t": e.get("title", ""), "l": e.get("link", ""),
                                    "ts": time.time(), "c": cat}
            if sent >= MAX_NEWS_PER_RUN and not first_run:
                continue          # ما نعلّمه كمقروء، يجي بالتشغيل الجاي
            mark(uid, tkey)
            if first_run or not cat:
                continue
            head, status = "", ""
            if tick and lookups < MAX_PRICE_LOOKUPS:
                lookups += 1
                head, status = price_status(cat, get_move(tick))
            tick_tag = f" [{tick}]" if tick else ""
            msg = f"{head}{cat}{tick_tag}\n{e.get('title')}\n📰 {name}\n{e.get('link')}"
            if status:
                msg += f"\n{status}"
            send(msg)
            sent += 1

def run_step(fn, *a):
    try:
        fn(*a)
    except Exception:
        print("STEP FAILED:", fn.__name__)
        traceback.print_exc()

if __name__ == "__main__":
    # MODE: news = الأخبار بس | gainers = الارتفاعات (وقبل/بعد السوق) بس | all = الكل
    mode = os.environ.get("MODE", "all").strip().lower() or "all"
    print("MODE =", mode)
    first_run = not os.path.exists(STATE_FILE)
    st = load_state()
    if first_run:
        send("✅ النسخة الجديدة (V2) اشتغلت، التنبيهات بتوصلك هنا.")
    if mode in ("news", "all"):
        run_step(check_news, st, first_run)
    if mode in ("gainers", "all"):
        run_step(check_gainers, st, first_run)
        run_step(check_extended, st)
    save_state(st)
