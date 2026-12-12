import os, re, json, time, threading, requests
from datetime import datetime, timezone
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from urllib.parse import quote
from concurrent.futures import ThreadPoolExecutor
from flask import Flask, jsonify

app = Flask(__name__, static_folder="static", static_url_path="")
B = "https://api.binance.com"
S = {"top": [], "updated": 0, "upcoming": [], "up_updated": 0, "mood": "NEUTRAL", "btc": 0, "news": [], "dex": [], "news_updated": 0, "radar": {}, "brief": {}, "treasury": {}, "track": []}
BAD = ("UPUSDT", "DOWNUSDT", "BULLUSDT", "BEARUSDT")
STABLE = {"USDCUSDT", "FDUSDUSDT", "TUSDUSDT", "USDPUSDT", "EURUSDT", "DAIUSDT", "USDEUSDT"}

def ema(v, n):
    k = 2 / (n + 1); e = v[0]; out = [e]
    for x in v[1:]:
        e = x * k + e * (1 - k); out.append(e)
    return out

def rsi(c, n=14):
    g = l = 0
    for i in range(1, n + 1):
        d = c[i] - c[i - 1]; g += max(d, 0); l += max(-d, 0)
    g /= n; l /= n
    for i in range(n + 1, len(c)):
        d = c[i] - c[i - 1]
        g = (g * (n - 1) + max(d, 0)) / n
        l = (l * (n - 1) + max(-d, 0)) / n
    return 100 if l == 0 else 100 - 100 / (1 + g / l)

def label(s):
    return ("STRONG BUY" if s >= 3 else "BUY" if s >= 1 else "HOLD" if s == 0
            else "SELL" if s > -3 else "STRONG SELL")

def analyze(sym):
    try:
        k = requests.get(f"{B}/api/v3/klines", params={"symbol": sym, "interval": "1h", "limit": 100}, timeout=10).json()
        c = [float(x[4]) for x in k]
        qv = [float(x[7]) for x in k]; tb = [float(x[10]) for x in k]
        base = sum(qv[:-6]) / max(len(qv) - 6, 1)
        vr = round((sum(qv[-6:]) / 6) / base, 2) if base else 1
        bp = round(sum(tb[-24:]) / max(sum(qv[-24:]), 1), 3)
        r = rsi(c); e20 = ema(c, 20)[-1]; e50 = ema(c, 50)[-1]
        m = [a - b for a, b in zip(ema(c, 12), ema(c, 26))]
        h = m[-1] - ema(m, 9)[-1]
        sc = (1 if c[-1] > e20 else -1) + (1 if e20 > e50 else -1) + (1 if h > 0 else -1)
        sc += 1 if r < 30 else -1 if r > 70 else 0
        w = c[-24:]
        return {"rsi": round(r, 1), "score": sc, "signal": label(sc), "spark": w,
                "support": min(w), "resistance": max(w), "trend": "UP" if e20 > e50 else "DOWN", "vol_ratio": vr, "buy_pressure": bp}
    except Exception:
        return {"rsi": None, "score": 0, "signal": "N/A", "spark": [], "support": 0, "resistance": 0, "trend": "-", "vol_ratio": 1, "buy_pressure": 0.5}

def refresh_top():
    t = requests.get(f"{B}/api/v3/ticker/24hr", timeout=15).json()
    t = [x for x in t if x["symbol"].endswith("USDT") and x["symbol"] not in BAD
         and x["symbol"] not in STABLE and not re.search(r"(UP|DOWN)USDT$", x["symbol"])]
    t.sort(key=lambda x: float(x["quoteVolume"]), reverse=True)
    t = t[:100]
    with ThreadPoolExecutor(10) as ex:
        an = list(ex.map(lambda x: analyze(x["symbol"]), t))
    rows = []
    for i, (x, a) in enumerate(zip(t, an), 1):
        rows.append({"rank": i, "symbol": x["symbol"][:-4], "pair": x["symbol"],
                     "price": float(x["lastPrice"]), "change": float(x["priceChangePercent"]),
                     "volume": float(x["quoteVolume"]), "high": float(x["highPrice"]),
                     "low": float(x["lowPrice"]), **a})
    def tl(r):
        try:
            d = requests.get("https://fapi.binance.com/futures/data/topLongShortPositionRatio",
                             params={"symbol": r["pair"], "period": "1h", "limit": 1}, timeout=8).json()
            r["top_long"] = round(float(d[0]["longAccount"]), 3)
        except Exception:
            r["top_long"] = None
    with ThreadPoolExecutor(8) as ex:
        list(ex.map(tl, rows[:40]))
    S["top"] = rows; S["updated"] = int(time.time())
    btc = next((r for r in rows if r["symbol"] == "BTC"), None)
    if btc:
        S["btc"] = btc["change"]
        S["mood"] = "BULLISH" if btc["score"] >= 1 else "BEARISH" if btc["score"] <= -1 else "NEUTRAL"
    build_radar()

ALIAS = {"BITCOIN": "BTC", "ETHEREUM": "ETH", "SOLANA": "SOL", "DOGECOIN": "DOGE", "CARDANO": "ADA", "SHIBA": "SHIB",
         "AVALANCHE": "AVAX", "CHAINLINK": "LINK", "TONCOIN": "TON", "TRON": "TRX", "POLKADOT": "DOT",
         "APTOS": "APT", "ARBITRUM": "ARB", "OPTIMISM": "OP"}
HIST = os.path.join(os.path.dirname(os.path.abspath(__file__)), "history.json")

def build_radar():
    rows = S["top"]
    if not rows: return
    inv = {}
    for n in S["news"]:
        if not n.get("people"): continue
        for c in n["coins"]:
            d = inv.setdefault(ALIAS.get(c.upper(), c.upper()), [0, 0])
            if n["mood"] == "BULLISH": d[0] += 1
            elif n["mood"] == "BEARISH": d[1] += 1
    out = []
    for r in rows:
        sc = r["score"]; why = [["tech", r["signal"]]]
        vr = r.get("vol_ratio", 1); bp = r.get("buy_pressure", .5); tl = r.get("top_long")
        if vr >= 1.8:
            if r["change"] > 0: sc += 1; why.append(["vol_up", vr])
            else: sc -= 1; why.append(["vol_dn", vr])
        if bp > .55: sc += 1; why.append(["buy", round(bp * 100)])
        elif bp < .45: sc -= 1; why.append(["sell", round((1 - bp) * 100)])
        if tl is not None:
            if tl > .6: sc += 1; why.append(["tl_long", round(tl * 100)])
            elif tl < .4: sc -= 1; why.append(["tl_short", round((1 - tl) * 100)])
        b, e = inv.get(r["symbol"], [0, 0])
        if b or e:
            sc += min(b, 2) - min(e, 2); why.append(["news", [b, e]])
        v = "LIKELY UP" if sc >= 4 else "DOWNSIDE RISK" if sc <= -2 else "NEUTRAL / WAIT"
        out.append({"symbol": r["symbol"], "price": r["price"], "change": r["change"], "score": sc,
                    "verdict": v, "why": why, "rsi": r["rsi"]})
    ups = sorted([x for x in out if x["verdict"] == "LIKELY UP"], key=lambda x: -x["score"])
    wait = sorted([x for x in out if x["verdict"] == "NEUTRAL / WAIT"], key=lambda x: -x["score"])
    downs = sorted([x for x in out if x["verdict"] == "DOWNSIDE RISK"], key=lambda x: x["score"])
    S["radar"] = {"up": ups[:10], "wait": wait[:10], "down": downs[:10],
                  "counts": {"up": len(ups), "wait": len(wait), "down": len(downs)}}
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    heads = [{"title": n["title"], "link": n["link"], "source": n["source"], "people": n["people"]}
             for n in S["news"] if n.get("people")][:5]
    S["brief"] = {"date": today, "mood": S["mood"], "btc": S["btc"], "up": [x["symbol"] for x in ups[:5]],
                  "down": [x["symbol"] for x in downs[:5]], "headlines": heads}
    try:
        hist = json.load(open(HIST)) if os.path.exists(HIST) else []
        if not hist or hist[-1]["date"] != today:
            picks = [{"symbol": x["symbol"], "price": x["price"], "verdict": "LIKELY UP"} for x in ups[:5]] + \
                    [{"symbol": x["symbol"], "price": x["price"], "verdict": "DOWNSIDE RISK"} for x in downs[:5]]
            hist.append({"date": today, "picks": picks}); hist = hist[-14:]
            json.dump(hist, open(HIST, "w"))
        price = {r["symbol"]: r["price"] for r in rows}
        track = []
        for h in hist[:-1][-7:]:
            res = []
            for p in h["picks"]:
                now = price.get(p["symbol"])
                if not now: continue
                ch = (now / p["price"] - 1) * 100
                res.append({"symbol": p["symbol"], "verdict": p["verdict"], "change": round(ch, 2),
                            "hit": ch > 0 if p["verdict"] == "LIKELY UP" else ch < 0})
            if res:
                track.append({"date": h["date"], "picks": res,
                              "hit_rate": round(100 * sum(x["hit"] for x in res) / len(res))})
        S["track"] = track
    except Exception as e:
        print("history err", e)

def refresh_treasury():
    if time.time() - S.get("tre_t", 0) < 3600: return
    S["tre_t"] = time.time()
    for coin in ("bitcoin", "ethereum"):
        try:
            d = requests.get(f"https://api.coingecko.com/api/v3/companies/public_treasury/{coin}", headers=UA, timeout=15).json()
            S["treasury"][coin] = [{"name": c["name"], "holdings": c["total_holdings"],
                                    "pct": c.get("percentage_of_total_supply")} for c in d["companies"][:8]]
        except Exception as e:
            print("treasury err", e)

def refresh_upcoming():
    url = "https://www.binance.com/bapi/composite/v1/public/cms/article/list/query"
    d = requests.get(url, params={"type": 1, "catalogId": 48, "pageNo": 1, "pageSize": 20}, timeout=15).json()
    arts = d["data"]["catalogs"][0]["articles"]
    live = {x["symbol"] for x in requests.get(f"{B}/api/v3/exchangeInfo", timeout=20).json()["symbols"]}
    out = []
    for a in arts:
        title = a["title"]; low = title.lower()
        syms = re.findall(r"\(([A-Z0-9]{2,10})\)", title)
        sym = syms[0] if syms else None
        score = 1 if S["mood"] == "BULLISH" else -1 if S["mood"] == "BEARISH" else 0
        notes = []
        if "airdrop" in low or "launchpool" in low or "megadrop" in low:
            score += 1; notes.append("Airdrop/Launchpool: higher hype and volume at start")
        if "seed tag" in low:
            score -= 1; notes.append("Seed Tag: high risk, volatile")
        if "will list" in low:
            notes.append("Spot listing: sharp pump/dump is common at listing")
        status = "LIVE" if sym and sym + "USDT" in live else "UPCOMING"
        extra = {}
        if status == "LIVE":
            extra = analyze(sym + "USDT"); score += extra["score"]
        outlook = ("LIKELY UP" if score >= 2 else "NEUTRAL / WAIT" if score >= 0 else "DOWNSIDE RISK")
        out.append({"title": title, "symbol": sym, "status": status, "outlook": outlook, "score": score,
                    "notes": notes, "date": a.get("releaseDate"),
                    "link": "https://www.binance.com/en/support/announcement/" + a["code"],
                    "rsi": extra.get("rsi")})
    S["upcoming"] = out; S["up_updated"] = int(time.time())

UA = {"User-Agent": "Mozilla/5.0 CryptoNova"}
GN = "https://news.google.com/rss/search?hl=en-US&gl=US&ceid=US:en&q="
QUERIES = ["Trump crypto", "Elon Musk crypto OR Dogecoin", "crypto whale buys OR sells",
           "BlackRock OR MicroStrategy OR Saylor bitcoin OR ethereum", "Solana OR Ethereum ecosystem news",
           "token launch OR TGE OR airdrop Solana OR Ethereum", "Vitalik OR CZ OR Justin Sun crypto"]
FEEDS = ["https://www.coindesk.com/arc/outboundfeeds/rss/", "https://cointelegraph.com/rss",
         "https://decrypt.co/feed", "https://www.theblock.co/rss.xml", "https://cryptoslate.com/feed/"]
PEOPLE = {"Trump": "Trump", "Musk": "Elon Musk", "Saylor": "Saylor", "MicroStrategy": "MicroStrategy",
          "BlackRock": "BlackRock", "Vitalik": "Vitalik", "Justin Sun": "Justin Sun", "CZ": "CZ",
          "Cathie Wood": "Cathie Wood", "ARK Invest": "ARK", "Grayscale": "Grayscale", "Tether": "Tether",
          "a16z": "a16z", "Paradigm": "Paradigm", "Coinbase": "Coinbase", "Fidelity": "Fidelity",
          "whale": "Whale", "Whale": "Whale", "Binance": "Binance"}
COINS = ["Bitcoin", "BTC", "Ethereum", "ETH", "Solana", "SOL", "XRP", "Dogecoin", "DOGE", "BNB", "Cardano", "ADA",
         "TRUMP", "Shiba", "SHIB", "PEPE", "Sui", "Avalanche", "AVAX", "Chainlink", "LINK", "Toncoin", "Tron",
         "Polkadot", "Aptos", "Arbitrum", "Optimism", "Base", "token", "altcoin", "memecoin", "stablecoin"]
POS = ("surge", "soar", "buy", "bought", "accumul", "approve", "etf", "rally", "bull", "record", "adopt", "partnership", "launch")
NEG = ("dump", "sell", "sold", "crash", "hack", "ban", "lawsuit", "sec ", "plunge", "drop", "exploit", "bear", "fraud")
LAUNCH = ("launch", "tge", "airdrop", "presale", "ico", "listing", "mainnet", "token generation")

def parse_rss(url):
    out = []
    try:
        root = ET.fromstring(requests.get(url, headers=UA, timeout=12).content)
        for it in root.iter("item"):
            src = it.find("source")
            try: ts = parsedate_to_datetime(it.findtext("pubDate")).timestamp()
            except Exception: ts = time.time()
            out.append({"title": (it.findtext("title") or "").strip(), "link": it.findtext("link"),
                        "ts": ts, "source": src.text if src is not None else re.sub(r"https?://(www\.)?([^/]+).*", r"\2", url)})
    except Exception as e:
        print("rss err", url[:40], e)
    return out

def refresh_news():
    urls = [GN + quote(q + " when:1d") for q in QUERIES] + FEEDS
    with ThreadPoolExecutor(8) as ex:
        items = [i for r in ex.map(parse_rss, urls) for i in r]
    seen, res = set(), []
    for i in sorted(items, key=lambda x: -x["ts"]):
        t = i["title"]; k = t.lower()[:60]
        if k in seen or time.time() - i["ts"] > 86400 * 2: continue
        coins = [c for c in COINS if re.search(r"\b" + re.escape(c) + r"\b", t, re.I if len(c) > 4 else 0)]
        if not coins: continue
        seen.add(k)
        ppl = sorted({v for p, v in PEOPLE.items() if re.search(r"\b" + re.escape(p) + r"\b", t)})
        low = t.lower()
        s = sum(w in low for w in POS) - sum(w in low for w in NEG)
        i.update(coins=coins[:4], people=ppl, mood="BULLISH" if s > 0 else "BEARISH" if s < 0 else "NEUTRAL",
                 launch=any(w in low for w in LAUNCH))
        res.append(i)
    S["news"] = res[:120]; S["news_updated"] = int(time.time())

def refresh_dex():
    base = "https://api.dexscreener.com"
    prof = requests.get(base + "/token-profiles/latest/v1", headers=UA, timeout=15).json()
    boost = requests.get(base + "/token-boosts/latest/v1", headers=UA, timeout=15).json()
    boosted = {b["tokenAddress"] for b in boost}
    toks = [p for p in prof if p.get("chainId") in ("solana", "ethereum", "base")][:30]
    if not toks: return
    addrs = ",".join(t["tokenAddress"] for t in toks)
    pairs = requests.get(base + "/latest/dex/tokens/" + addrs, headers=UA, timeout=15).json().get("pairs") or []
    best = {}
    for p in pairs:
        a = p["baseToken"]["address"]
        if a not in best or (p.get("liquidity") or {}).get("usd", 0) > (best[a].get("liquidity") or {}).get("usd", 0):
            best[a] = p
    rows = []
    for t in toks:
        p = best.get(t["tokenAddress"])
        if not p: continue
        liq = (p.get("liquidity") or {}).get("usd", 0) or 0
        v24 = (p.get("volume") or {}).get("h24", 0) or 0
        age = (time.time() * 1000 - (p.get("pairCreatedAt") or 0)) / 3.6e6
        risk = 0
        risk += 2 if liq < 10000 else 1 if liq < 50000 else 0
        risk += 1 if age < 6 else 0
        risk += 1 if not t.get("links") else 0
        risk += 1 if v24 < liq * 0.2 else 0
        rows.append({"chain": p["chainId"], "name": p["baseToken"]["name"], "symbol": p["baseToken"]["symbol"],
                     "price": float(p.get("priceUsd") or 0), "liq": liq, "vol": v24,
                     "change": (p.get("priceChange") or {}).get("h24", 0) or 0, "age_h": round(age, 1),
                     "fdv": p.get("fdv") or 0, "boosted": t["tokenAddress"] in boosted,
                     "risk": "HIGH" if risk >= 3 else "MEDIUM" if risk == 2 else "LOWER",
                     "url": p["url"]})
    S["dex"] = rows

def loop_misc():
    while True:
        for f in (refresh_news, refresh_dex, refresh_treasury, build_radar):
            try: f()
            except Exception as e: print("misc err", e)
        time.sleep(60)

def loop_top():
    while True:
        try: refresh_top()
        except Exception as e: print("top err", e)
        time.sleep(60)

def loop_up():
    time.sleep(5)
    while True:
        try: refresh_upcoming()
        except Exception as e: print("upcoming err", e)
        time.sleep(86400)

@app.route("/")
def home(): return app.send_static_file("index.html")

@app.route("/api/data")
def data(): return jsonify(S)

if __name__ == "__main__":
    threading.Thread(target=loop_top, daemon=True).start()
    threading.Thread(target=loop_misc, daemon=True).start()
    threading.Thread(target=loop_up, daemon=True).start()
    app.run(host="0.0.0.0", port=5000)
