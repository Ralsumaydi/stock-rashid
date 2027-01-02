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
# --- ارتفاع الأسهم أثناء السوق ---
EARLY_LEVEL = 10           # تنبيه مبكر واحد من هذي النسبة (حط 0 لتعطيله)
EARLY_MIN_RVOL = 5.0       # التنبيه المبكر يحتاج حجم نسبي أعلى
FIRST_LEVEL = 20           # أول تنبيه
STEP = 10                  # 20 ثم 30 ثم 40 ... لين 100
BIG_STEP = 50              # فوق 100%: تنبيه كل 50 (150 ثم 200 ...)
MIN_PRICE = 0.3
MIN_VOLUME = 500_000
MIN_RVOL = 3.0
MIN_DOLLAR_VOLUME = 1_000_000
MIN_STRENGTH = 3           # التقييم من 5: واحد واثنين ما ينرسل
SMALL_CAP = 50_000_000     # تحذير إذا القيمة السوقية أقل
MAX_GAINERS_PER_RUN = 12

# --- قبل الفتح وبعد الإغلاق (كل الأسهم، بخبر أو بدون) ---
EXT_FIRST_LEVEL = 20
EXT_MIN_DOLLAR_VOLUME = 1_000_000
MAX_EXT_SYMBOLS = 25
EXT_MIN_BARS = 10          # لو الفوليوم غير متوفر: أقل عدد دقائق تداول عشان ينرسل
EXT_SCAN_PAGES = 30        # كم صفحة (250 سهم) نفحص من السوق كله

# --- التكرار داخل التشغيل الواحد ---
LOOP_MINUTES = 20          # يظل يفحص هالمدة وقت السوق (0 = فحص واحد)
LOOP_EVERY = 5             # كل كم دقيقة

STALE_MINUTES = 90         # لو آخر سعر أقدم من كذا نعتبر السوق مسكر

# كل فئة: (نقاط الخبر، الكلمات). الكلمة لازم تكون في عنوان الخبر نفسه
CATEGORIES = {
    "⚠️ طرح أسهم/إفلاس": (0, [
        "bankruptcy", "chapter 11", "chapter 7", "delisting", "going concern",
        "public offering", "registered direct", "private placement", "at-the-market",
        "reverse stock split", "reverse split"]),
    "🤝 استحواذ على الشركة": (2, [
        "to be acquired", "acquired by", "merger agreement", "buyout", "take private",
        "going private", "acquisition proposal", "unsolicited proposal", "tender offer"]),
    "💊 دواء": (2, [
        "fda approv", "approved by the fda", "approved by fda", "fda clearance",
        "positive topline", "positive phase", "positive clinical", "positive pivotal",
        "met primary endpoint", "meets primary endpoint", "met its primary endpoint",
        "meets its primary endpoint"]),
    "🏛 عقد حكومي": (2, [
        "department of defense", "department of war", "pentagon", "darpa", "space force",
        "u.s. army", "u.s. navy", "air force", "nasa", "homeland security",
        "government contract", "federal contract"]),
    "💰 أرباح": (1, [
        "raises guidance", "raised guidance", "raises outlook", "raises full-year",
        "record revenue", "record earnings", "beats estimates", "exceeds expectations"]),
    "📝 عقد كبير": (1, [
        "nvidia", "openai", "microsoft", "google", "amazon",
        "supply agreement", "purchase order", "strategic partnership"]),
}
# شرط إلزامي: لازم وحدة من هذي الكلمات تكون معها في العنوان
MUST = {
    "🏛 عقد حكومي": r"award|contract|order|selects|selected",
    "📝 عقد كبير": r"agreement|contract|order|partner|collaborat|deal",
}
# إذا وجدت في العنوان نتجاهل الخبر: خبر قديم أو ما يرفع السهم
IGNORE_RE = re.compile(
    r"terminat|reject|withdraw|postpone|delay|extend|extension|dutch auction|"
    r"reminds|completes|completion|closing of|closes|first patient|webinar|conference|"
    r"fail|did not|not meet|misses|submit|submission|seeks|pursue|enroll|dosing|initiat|"
    r"investigational new drug|\bIND\b|clinical hold|complete response letter|"
    r"to present|to report|to release|stock news today|why .{0,40}(stock|shares)", re.I)
# كلمات قصيرة نطابقها كاملة فقط (عشان nasa ما تلقط nasal)
STRICT = {"nasa"}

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

PATTERNS = {cat: _build(ws) for cat, (_, ws) in CATEGORIES.items()}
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
                "recent": d.get("recent", {}), "warn": d.get("warn", {})}
    except Exception:
        return {"seen": set(), "news": {}, "recent": {}, "warn": {}}

def save_state(st):
    cutoff = time.time() - 72 * 3600
    news = {k: v for k, v in st["news"].items() if v.get("ts", 0) >= cutoff}
    recent = {k: v for k, v in st["recent"].items() if v >= cutoff}
    json.dump({"seen": sorted(st["seen"])[-8000:], "news": news, "recent": recent,
               "warn": {k: v for k, v in st.get("warn", {}).items()
                        if v.get("ts", 0) >= time.time() - 14 * 86400}},
              open(STATE_FILE, "w"), ensure_ascii=False)

# ------------------------- أدوات -------------------------
def levels_upto(pct, first):
    """المستويات اللي تعداها السهم: كل STEP لين 100، وبعدها كل BIG_STEP"""
    out, l = [], first
    while l <= pct:
        out.append(l)
        l = l + STEP if l < 100 else l + BIG_STEP
    return out

# تقريب: كم نسبة فوليوم اليوم المعتاد اللي تتداول لين هالدقيقة من الجلسة
VOL_CURVE = [(0, .03), (5, .06), (15, .11), (30, .17), (60, .26), (120, .40),
             (195, .53), (270, .67), (330, .80), (390, 1.0)]

def day_fraction(now=None):
    now = now or datetime.now(ET)
    if not market_open(now):
        return 1.0
    m = now.hour * 60 + now.minute - (9 * 60 + 30)
    for (a, fa), (b, fb) in zip(VOL_CURVE, VOL_CURVE[1:]):
        if a <= m <= b:
            return fa + (fb - fa) * (m - a) / (b - a)
    return 1.0

def ext_session(now=None):
    now = now or datetime.now(ET)
    t = now.hour * 60 + now.minute
    if now.weekday() >= 5:
        return None
    if 4 * 60 <= t < 9 * 60 + 30:
        return "pre"
    if 16 * 60 <= t < 20 * 60:
        return "post"
    return None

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

def categorize(title):
    """نفحص عنوان الخبر فقط. يرجع الفئة أو None"""
    if SPAM_RE.search(title):      # إعلانات مكاتب المحاماة ما تهمنا
        return None
    if PATTERNS[WARN_CAT].search(title):
        return WARN_CAT
    if IGNORE_RE.search(title):
        return None
    for cat, pat in PATTERNS.items():
        if pat.search(title) and (cat not in MUST or re.search(MUST[cat], title, re.I)):
            return cat
    return None

def extract_ticker(text):
    m = TICKER_RE.search(text) or re.search(r"\|\s*([A-Z]{1,5}) Stock News", text)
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
            "date": d.isoformat(), "dollar_vol": dollar,
            "bars": len({r[0] for r in bars}),
            "high": max((r[1] for r in bars), default=price), "age_min": age, "stale": age > STALE_MINUTES}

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

def risk_line(sym, st):
    """الأسهم الحرة + تحذير لو فيه طرح أو تقسيم عكسي قريب"""
    out = ""
    try:
        fl = (yf.Ticker(sym).info or {}).get("floatShares")
        if fl:
            out += f"الأسهم الحرة: {fmt_num(fl)}" + ("  🧨 قليلة" if fl < 10_000_000 else "") + "\n"
    except Exception as e:
        print("float error", sym, e)
    w = st.get("warn", {}).get(sym)
    if w:
        out += f"⚠️ انتبه: {w['t']}\n"
    return out

def stock_news(sym, st):
    """(نقاط الخبر، سطر الخبر). صفر = ما فيه خبر قوي خلال 24 ساعة"""
    n = st["news"].get(sym)
    if n and time.time() - n.get("ts", 0) < 24 * 3600 and n.get("c") in CATEGORIES:
        return CATEGORIES[n["c"]][0], f"{n['c']}\n📰 {n['t']}\n{n['l']}"
    return 0, "🎯 مضاربة، بدون خبر قوي"

RATING = {3: "⭐⭐⭐ متوسط", 4: "⭐⭐⭐⭐ عالي", 5: "⭐⭐⭐⭐⭐ عالي جداً"}

# ------------------------- ارتفاع الأسهم أثناء السوق -------------------------
def strength(rvol, dollar, price, high, news_pts):
    """تقييم السهم من 1 إلى 5. أقل من 3 ما ينرسل. الخمسة تحتاج خبر."""
    pts = (int(rvol >= 3) + int(rvol >= 10) + int(dollar >= 5_000_000)
           + int(bool(high) and price >= high * 0.9) + news_pts)
    return max(1, min(5, pts))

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
        res = yf.screen(q, sortField="percentchange", sortAsc=False, size=250)
    except Exception as e:
        print("gainers error:", e)
        return
    sent = 0
    frac = day_fraction()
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
        if day != datetime.now(ET).strftime("%Y-%m-%d"):
            continue                       # بيانات جلسة قديمة
        rvol = (vol / avg / frac) if avg else 0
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
        news_pts, news_line = stock_news(sym, st)
        power = strength(rvol, dollar, price, s.get("regularMarketDayHigh") or 0, news_pts)
        if power < MIN_STRENGTH:
            continue

        if pct >= FIRST_LEVEL:
            if MIN_RVOL and rvol < MIN_RVOL:
                continue
            warn = "⚠️ قيمة سوقية صغيرة\n" if 0 < mcap < SMALL_CAP else ""
            lv = levels_upto(pct, FIRST_LEVEL)
            level = lv[-1]
            keys = [f"gain:{day}:{sym}:{l}" for l in lv]
            if keys[-1] in seen:
                continue
            if not silent and sent >= MAX_GAINERS_PER_RUN:
                break
            seen.update(keys)
            seen.add(f"early:{day}:{sym}")
            if silent:
                continue
            send(f"🚀 {sym} تعدى +{level}%  (الحين {pct:.1f}%)\n{RATING[power]}\n{body}\n{warn}{risk_line(sym, st)}"
                 f"{news_line}\n{link}")
            sent += 1
        elif EARLY_LEVEL and pct >= EARLY_LEVEL:
            if rvol < (MIN_RVOL if news_pts else EARLY_MIN_RVOL):
                continue
            key = f"early:{day}:{sym}"
            if key in seen:
                continue
            if not silent and sent >= MAX_GAINERS_PER_RUN:
                break
            seen.add(key)
            if silent:
                continue
            send(f"⚡ مبكر: {sym} +{pct:.1f}%  (لسا تحت {FIRST_LEVEL}%)\n{RATING[power]}\n{body}\n{risk_line(sym, st)}"
                 f"{news_line}\n{link}")
            sent += 1

# ------------------------- قبل الفتح / بعد الإغلاق -------------------------
def scan_extended(session):
    """يمر على السوق كله ويرجع الأسهم الصاعدة بالفترة الممتدة، بخبر أو بدون."""
    field = "preMarketChangePercent" if session == "pre" else "postMarketChangePercent"
    found, have_field, total = {}, 0, 0
    q = yf.EquityQuery("and", [
        yf.EquityQuery("eq", ["region", "us"]),
        yf.EquityQuery("is-in", ["exchange", "NMS", "NGM", "NCM", "NYQ", "ASE"]),
        yf.EquityQuery("gt", ["intradayprice", MIN_PRICE / 2]),
    ])
    for page in range(EXT_SCAN_PAGES):
        try:
            quotes = yf.screen(q, sortField="dayvolume", sortAsc=False,
                               size=250, offset=page * 250).get("quotes", [])
        except Exception as e:
            print("ext scan error, page", page, e)
            break
        for x in quotes:
            total += 1
            pct = x.get(field)
            if pct is None:
                continue
            have_field += 1
            if pct >= EXT_FIRST_LEVEL and not is_junk(x["symbol"], x.get("shortName") or ""):
                found[x["symbol"]] = pct
        if len(quotes) < 250:
            break
        time.sleep(0.3)
    print(f"EXT SCAN {session}: stocks={total} with_field={have_field} found={len(found)}")
    return sorted(found, key=lambda k: -found[k])[:MAX_EXT_SYMBOLS]

def check_extended(st):
    session = ext_session()
    if not session:
        return
    cutoff = time.time() - 20 * 3600
    syms = []
    try:
        syms = scan_extended(session)
    except Exception as e:
        print("ext scan failed:", e)
    syms += [k for k, v in sorted(st["news"].items(), key=lambda kv: -kv[1].get("ts", 0))
             if v.get("ts", 0) >= cutoff and k not in syms][:MAX_EXT_SYMBOLS]
    for sym in syms:
        mv = get_move(sym)
        if not mv or mv["stale"] or mv["session"] != session:
            continue
        if mv["pct"] < EXT_FIRST_LEVEL or mv["price"] < MIN_PRICE or not liquid(mv, EXT_MIN_DOLLAR_VOLUME):
            continue
        # قبل الفتح نستخدم نفس مفاتيح وقت السوق، عشان ما يتكرر نفس التنبيه بعد الفتح
        kind = "gain" if session == "pre" else "post"
        keys = [f"{kind}:{mv['date']}:{sym}:{l}" for l in levels_upto(mv["pct"], EXT_FIRST_LEVEL)]
        news_pts, news_line = stock_news(sym, st)
        power = max(1, min(5, 1 + int(mv["bars"] >= 30)
                           + int(mv["bars"] >= 60 or mv["dollar_vol"] >= 5_000_000)
                           + int(mv["price"] >= mv["high"] * 0.9) + news_pts))
        if power < MIN_STRENGTH:
            continue
        if keys[-1] in st["seen"]:
            continue
        st["seen"].update(keys)
        st["seen"].add(f"early:{mv['date']}:{sym}")
        vol = (f"قيمة التداول بهذي الفترة: ${fmt_num(mv['dollar_vol'])}" if mv["dollar_vol"] > 0
               else "الفوليوم غير متوفر، تأكد منه")
        send(f"🌙 {SESSION_LABEL[mv['session']]}: {sym} {mv['pct']:+.1f}%\n{RATING[power]}\n"
             f"السعر: ${mv['price']:.2f} | {vol}\n{risk_line(sym, st)}"
             f"{news_line}\nhttps://finance.yahoo.com/quote/{sym}")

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

def liquid(mv, min_dollar):
    """ياهو غالباً ما يعطي فوليوم قبل الفتح وبعد الإغلاق، فنستخدم عدد دقائق التداول بداله."""
    if mv["dollar_vol"] > 0:
        return mv["dollar_vol"] >= min_dollar
    return mv["bars"] >= EXT_MIN_BARS

def check_news(st):
    """يجمع الأخبار القوية ويحفظها للسهم. ما يرسل شي: الخبر يطلع داخل تنبيه السهم نفسه."""
    recent = st["recent"]
    saved = 0
    for name, url in FEEDS.items():
        for e in get_entries(name, url)[:100]:
            title = e.get("title", "")
            uid = "news:" + (e.get("id") or e.get("link", ""))
            tkey = title_key(title)
            if uid in recent or uid in st["seen"] or (tkey and tkey in recent):
                continue
            recent[uid] = time.time()
            if tkey:
                recent[tkey] = time.time()
            cat = categorize(title)
            tick = extract_ticker(title + " " + re.sub("<[^>]+>", " ", e.get("summary", ""))) if cat else None
            if not tick:
                continue
            item = {"t": title, "l": e.get("link", ""), "ts": time.time(), "c": cat}
            if cat == WARN_CAT:
                st["warn"][tick] = item
                continue
            old = st["news"].get(tick)
            # ما نبدّل خبر قوي حديث بخبر أضعف منه
            if (old and time.time() - old["ts"] < 24 * 3600 and old.get("c") in CATEGORIES
                    and CATEGORIES[old["c"]][0] > CATEGORIES[cat][0]):
                continue
            st["news"][tick] = item
            saved += 1
    print("NEWS saved:", saved)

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
    start = time.time()
    while True:
        run_step(check_news, st)
        if mode in ("gainers", "all"):
            run_step(check_gainers, st, first_run)
            run_step(check_extended, st)
        save_state(st)
        left = LOOP_MINUTES * 60 - (time.time() - start)
        if (mode == "news" or left < LOOP_EVERY * 60
                or not (market_open() or ext_session())):
            break
        time.sleep(LOOP_EVERY * 60)
