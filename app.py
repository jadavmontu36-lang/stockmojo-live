from fastapi import FastAPI
from fastapi.responses import HTMLResponse
from SmartApi import SmartConnect
import pyotp
import datetime
import json
import os
import math
import time
import threading
import urllib.request
import urllib.parse

app = FastAPI()

# ==================== 1. ANGEL ONE & TELEGRAM CREDENTIALS ====================
API_KEY = "FCjBjeA4"
CLIENT_CODE = "M57744366"
PIN = "2727"
TOTP_SECRET = "4ATSCLSVCNINJWWZZHGLMINR6I"

# Telegram Bot Settings (HARI TEAM Bot - Verified Token)
TELEGRAM_BOT_TOKEN = "9251921704:AAESyHJUQd4iXFNqmsMqqdfcrFGDO1mLQhM"
TELEGRAM_CHAT_ID = "457060306"

smartApi = SmartConnect(API_KEY)
try:
    totp = pyotp.TOTP(TOTP_SECRET).now()
    smartApi.generateSession(CLIENT_CODE, PIN, totp)
    print("✅ Angel One Session Successfully Active!")
except Exception as e:
    print("❌ Angel One Login Error:", e)

TF_MAP = {
    "1m": "ONE_MINUTE",
    "3m": "THREE_MINUTE",
    "5m": "FIVE_MINUTE",
    "15m": "FIFTEEN_MINUTE",
    "1h": "ONE_HOUR"
}

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
INSTRUMENT_CACHE = []
json_path = os.path.join(BASE_DIR, "nfo_instruments.json")
if os.path.exists(json_path):
    try:
        with open(json_path, "r", encoding="utf-8") as f:
            INSTRUMENT_CACHE = json.load(f)
    except Exception:
        pass

CACHE_STORE = {
    "market_data": None,
    "market_time": 0,
    "last_spot": 24890.50
}

# ==================== 2. 47-70 STRATEGY & ALERT STATE ====================
STRATEGY_STATE = {
    "spot_status": "SCANNING",
    "spot_last_alert_key": "",
    "ce_active_trade": None,
    "pe_active_trade": None,
    "ce_watch_key": "",
    "pe_watch_key": "",
    "alert_logs": [],
    "hit_history": []
}

def get_current_ist_time():
    return datetime.datetime.utcnow() + datetime.timedelta(hours=5, minutes=30)

def _send_telegram_sync(text_msg: str):
    """Uses Python built-in urllib to send instant Telegram message."""
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        payload = urllib.parse.urlencode({
            "chat_id": TELEGRAM_CHAT_ID,
            "text": f"📊 HARI 47-70 TERMINAL\n{text_msg}"
        }).encode("utf-8")
        req = urllib.request.Request(url, data=payload, method="POST")
        with urllib.request.urlopen(req, timeout=8) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        return {"ok": False, "error": str(e)}

def send_telegram_alert(msg: str, unique_key: str = ""):
    ist_time = get_current_ist_time().strftime("%I:%M:%S %p")
    
    if unique_key and any(x.get("key") == unique_key for x in STRATEGY_STATE["alert_logs"][:15]):
        return

    STRATEGY_STATE["alert_logs"].insert(0, {"time": ist_time, "msg": msg, "key": unique_key})
    if len(STRATEGY_STATE["alert_logs"]) > 30:
        STRATEGY_STATE["alert_logs"].pop()

    threading.Thread(target=_send_telegram_sync, args=(msg,), daemon=True).start()

# ==================== 3. INSTRUMENT & MARKET DATA HELPERS ====================
def parse_expiry_date(e_str):
    if not e_str: return None
    for fmt in ["%d%b%Y", "%d%b%y", "%d-%b-%Y", "%Y-%m-%d"]:
        try: return datetime.datetime.strptime(str(e_str).strip().upper(), fmt).date()
        except Exception: continue
    return None

def get_all_active_expiries():
    ist_today = get_current_ist_time().date()
    exp_map = {}
    for inst in INSTRUMENT_CACHE:
        if inst.get("name") == "NIFTY" and inst.get("instrumenttype") == "OPTIDX":
            dt = parse_expiry_date(inst.get("expiry"))
            if dt and dt >= ist_today:
                exp_map[dt.strftime("%d%b%Y").upper()] = dt
    return [k for k, _ in sorted(exp_map.items(), key=lambda x: x[1])]

def get_tokens_by_expiry_and_strikes(selected_expiry, strikes):
    token_map = {}
    target_dt = parse_expiry_date(selected_expiry)
    for inst in INSTRUMENT_CACHE:
        if inst.get("name") == "NIFTY" and inst.get("instrumenttype") == "OPTIDX":
            inst_dt = parse_expiry_date(inst.get("expiry"))
            if target_dt and inst_dt != target_dt: continue
            try:
                stk = float(inst.get("strike", 0))
                stk = int(round(stk / 100.0)) if stk > 100000 else int(round(stk))
            except Exception: continue
            if stk in strikes:
                tok = str(inst.get("token"))
                sym = str(inst.get("symbol", "")).upper()
                if stk not in token_map: token_map[stk] = {}
                if "CE" in sym[-4:]: token_map[stk]["CE"] = tok
                elif "PE" in sym[-4:]: token_map[stk]["PE"] = tok
    return token_map

def fetch_angel_market_data(tokens):
    if not tokens: return {}
    data_dict = {}
    try:
        res = smartApi.getMarketData("FULL", {"NFO": tokens[:30]})
        if res and res.get("data") and res["data"].get("fetched"):
            for row in res["data"]["fetched"]:
                tok = str(row.get("symbolToken") or "")
                data_dict[tok] = {
                    "ltp": float(row.get("ltp") or 0.0),
                    "oi": int(row.get("opnInterest") or 0)
                }
    except Exception:
        pass
    return data_dict

def fetch_candle_data_for_token(token, interval_str, exchange="NSE"):
    ist_now = get_current_ist_time()
    to_date = ist_now.strftime("%Y-%m-%d 15:30")
    from_date = (ist_now - datetime.timedelta(days=4)).strftime("%Y-%m-%d 09:15")
    historic_param = {
        "exchange": exchange,
        "symboltoken": str(token),
        "interval": interval_str,
        "fromdate": from_date,
        "todate": to_date
    }
    candles = []
    try:
        data = smartApi.getCandleData(historic_param)
        if data and isinstance(data, dict) and data.get("status") and data.get("data"):
            for row in data["data"]:
                try:
                    time_str = row[0][:19]
                    dt = datetime.datetime.strptime(time_str, "%Y-%m-%dT%H:%M:%S")
                    candles.append({
                        "time": int(dt.timestamp()),
                        "open": float(row[1]),
                        "high": float(row[2]),
                        "low": float(row[3]),
                        "close": float(row[4])
                    })
                except Exception:
                    continue
    except Exception:
        pass
    return candles

def calc_ema_series(candles, period=9):
    if not candles: return []
    ema_list = []
    k = 2 / (period + 1)
    ema = candles[0]["close"]
    for c in candles:
        ema = (c["close"] * k) + (ema * (1 - k))
        ema_list.append({"time": c["time"], "value": round(ema, 2)})
    return ema_list

def get_today_open_price(candles, fallback_price):
    """Finds today's 09:15 IST open candle price (or latest day open)."""
    if not candles:
        return fallback_price
    ist_today_str = get_current_ist_time().strftime("%Y-%m-%d")
    for c in candles:
        c_date = (datetime.datetime.utcfromtimestamp(c["time"]) + datetime.timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d")
        if c_date == ist_today_str:
            return c["open"]
    # Fallback to last available trading day's first candle
    last_day_str = (datetime.datetime.utcfromtimestamp(candles[-1]["time"]) + datetime.timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d")
    for c in candles:
        c_date = (datetime.datetime.utcfromtimestamp(c["time"]) + datetime.timedelta(hours=5, minutes=30)).strftime("%Y-%m-%d")
        if c_date == last_day_str:
            return c["open"]
    return candles[0]["open"]

def generate_4up_4down_levels(ref_price):
    """Generates 4 slabs up and 4 slabs down (i = -4 to 4) of 47 and 70 levels just like Pine Script."""
    base_100 = math.floor(ref_price / 100.0) * 100
    levels = []
    for i in range(-4, 5):
        b = base_100 + (i * 100)
        lvl_47 = b + 47
        lvl_70 = b + 70
        if lvl_47 > 0:
            levels.append({"price": lvl_47, "type": "47", "is_current_slab": (i == 0)})
        if lvl_70 > 0:
            levels.append({"price": lvl_70, "type": "70", "is_current_slab": (i == 0)})
    return levels

# ==================== 4. 47-70 STRATEGY ENGINE (SPOT + OPTION) ====================
def evaluate_47_70_engine(spot, atm_strike, chain):
    valid_ce = [r for r in chain if 47.0 <= r["ltp_ce"] <= 350.0]
    valid_pe = [r for r in chain if 47.0 <= r["ltp_pe"] <= 350.0]

    valid_ce.sort(key=lambda x: abs(x["strike"] - atm_strike))
    valid_pe.sort(key=lambda x: abs(x["strike"] - atm_strike))

    best_ce = valid_ce[0] if valid_ce else next((r for r in chain if r["strike"] == atm_strike), chain[len(chain)//2])
    best_pe = valid_pe[0] if valid_pe else next((r for r in chain if r["strike"] == atm_strike), chain[len(chain)//2])

    s_base = math.floor(spot / 100.0) * 100
    s_47 = s_base + 47
    s_70 = s_base + 70

    if s_47 <= spot <= s_70:
        STRATEGY_STATE["spot_status"] = f"BOX WAIT ({s_47}-{s_70})"
    elif spot > s_70:
        STRATEGY_STATE["spot_status"] = f"BULLISH >{s_70} (CE SIDE)"
        key = f"SPOT_CE_{s_70}"
        if STRATEGY_STATE["spot_last_alert_key"] != key:
            STRATEGY_STATE["spot_last_alert_key"] = key
            send_telegram_alert(
                f"📈 [NIFTY SPOT BREAKOUT]\nSpot ₹{spot:.1f} એ {s_70} લેવલ ઉપર બ્રેક કર્યું છે!\n👉 CALL (CE) બાજુ ધ્યાન રાખો (ATM: {best_ce['strike']} CE @ ₹{best_ce['ltp_ce']})",
                key
            )
    elif spot < s_47:
        STRATEGY_STATE["spot_status"] = f"BEARISH <{s_47} (PE SIDE)"
        key = f"SPOT_PE_{s_47}"
        if STRATEGY_STATE["spot_last_alert_key"] != key:
            STRATEGY_STATE["spot_last_alert_key"] = key
            send_telegram_alert(
                f"📉 [NIFTY SPOT BREAKDOWN]\nSpot ₹{spot:.1f} એ {s_47} લેવલ નીચે તોડ્યું છે!\n👉 PUT (PE) બાજુ ધ્યાન રાખો (ATM: {best_pe['strike']} PE @ ₹{best_pe['ltp_pe']})",
                key
            )

    def process_option_side(side: str, strike: int, ltp: float):
        trade_key = f"{side.lower()}_active_trade"
        watch_key = f"{side.lower()}_watch_key"
        active = STRATEGY_STATE[trade_key]

        base_100 = math.floor(ltp / 100.0) * 100
        lvl_47 = base_100 + 47.0
        lvl_70 = base_100 + 70.0
        tgt_147 = base_100 + 147.0

        if active and active["strike"] == strike:
            if ltp >= active["target"]:
                msg = (
                    f"🏆 [OPTION TARGET HIT - {side}]\n"
                    f"Strike: {strike} {side} | Entry: ₹{active['entry']} ➡️ Hit: ₹{ltp:.2f}\n"
                    f"🎯 Target ₹{int(active['target'])} પૂરો થયો! પ્રોફિટ બુક કરો."
                )
                send_telegram_alert(msg, f"TGT_{side}_{strike}_{int(active['target'])}")
                STRATEGY_STATE["hit_history"].insert(0, f"{get_current_ist_time().strftime('%H:%M')} | {strike} {side} ({int(active['entry'])}→{int(active['target'])}) HIT ✅")
                STRATEGY_STATE[trade_key] = None
                return {"status": "TARGET HIT ✅", "sl": active["sl"], "target": active["target"], "lvl_47": lvl_47, "lvl_70": lvl_70}

            elif ltp < active["sl"]:
                msg = (
                    f"❌ [OPTION STOPLOSS HIT - {side}]\n"
                    f"Strike: {strike} {side} | LTP: ₹{ltp:.2f}\n"
                    f"🛑 {int(active['sl'])} (47 લેવલ) તૂટ્યું! સ્ટોપલોસ થયો છે, બહાર નીકળો."
                )
                send_telegram_alert(msg, f"SL_{side}_{strike}_{int(active['sl'])}")
                STRATEGY_STATE[trade_key] = None
                return {"status": "SL HIT ❌", "sl": active["sl"], "target": active["target"], "lvl_47": lvl_47, "lvl_70": lvl_70}

            rem = round(active["target"] - ltp, 1)
            return {"status": f"🔒 LOCKED (બાકી: {rem} pts)", "sl": active["sl"], "target": active["target"], "lvl_47": lvl_47, "lvl_70": lvl_70}

        if lvl_47 <= ltp <= lvl_70:
            w_id = f"WATCH_{side}_{strike}_{int(lvl_47)}_{int(lvl_70)}"
            if STRATEGY_STATE[watch_key] != w_id:
                STRATEGY_STATE[watch_key] = w_id
                send_telegram_alert(
                    f"⚡ [OPTION WATCH ALERT - {side}]\n"
                    f"ATM નજીક {strike} {side} અત્યારે ₹{ltp:.2f} પર છે ({int(lvl_47)} થી {int(lvl_70)} વચ્ચે ચાલે છે).\n"
                    f"📌 {int(lvl_70)} ઉપર એન્ટ્રી (Target: {int(tgt_147)}) | {int(lvl_47)} નીચે SL.",
                    w_id
                )
            return {"status": f"⚡ BOX ({int(lvl_47)}-{int(lvl_70)})", "sl": lvl_47, "target": tgt_147, "lvl_47": lvl_47, "lvl_70": lvl_70}

        if lvl_70 < ltp < (lvl_70 + 18.0) and tgt_147 <= 350.0:
            STRATEGY_STATE[trade_key] = {
                "strike": strike,
                "entry": round(ltp, 2),
                "sl": lvl_47,
                "target": tgt_147,
                "time": get_current_ist_time().strftime("%H:%M")
            }
            send_telegram_alert(
                f"🚀 [OPTION BUY ENTRY - {side}]\n"
                f"Strike: {strike} {side} એ {int(lvl_70)} લેવલ ક્રોસ કર્યું!\n"
                f"💰 Entry: ₹{ltp:.2f}\n"
                f"🎯 Target: ₹{int(tgt_147)}\n"
                f"🛑 Stoploss: ₹{int(lvl_47)}",
                f"ENTRY_{side}_{strike}_{int(lvl_70)}"
            )
            return {"status": f"🚀 ENTRY >{int(lvl_70)}", "sl": lvl_47, "target": tgt_147, "lvl_47": lvl_47, "lvl_70": lvl_70}

        return {"status": f"SCAN ({int(lvl_47)}-{int(lvl_70)})", "sl": lvl_47, "target": tgt_147, "lvl_47": lvl_47, "lvl_70": lvl_70}

    ce_info = process_option_side("CE", best_ce["strike"], best_ce["ltp_ce"])
    pe_info = process_option_side("PE", best_pe["strike"], best_pe["ltp_pe"])

    return best_ce["strike"], best_pe["strike"], ce_info, pe_info

# ==================== 5. MAIN API ENDPOINT ====================
@app.get("/api/market_data")
def get_market_data(tf: str = "5m", selected_ce_strike: int = 0, selected_pe_strike: int = 0):
    now = time.time()
    if selected_ce_strike == 0 and selected_pe_strike == 0 and CACHE_STORE["market_data"] and (now - CACHE_STORE["market_time"]) < 2.0:
        return CACHE_STORE["market_data"]

    spot = CACHE_STORE["last_spot"]
    try:
        res = smartApi.ltpData("NSE", "Nifty 50", "99926000")
        if res and isinstance(res, dict) and res.get("data") and res["data"].get("ltp"):
            spot = float(res["data"]["ltp"])
            CACHE_STORE["last_spot"] = spot
    except Exception:
        pass

    interval = TF_MAP.get(tf, "FIVE_MINUTE")
    spot_candles = fetch_candle_data_for_token("99926000", interval, "NSE")
    if not spot_candles:
        base_time = int(get_current_ist_time().timestamp()) - 3600 * 5
        cur = spot - 40.0
        spot_candles = []
        for i in range(45):
            o = cur
            h = o + 8.0
            l = o - 6.0
            c = o + (4.5 if i % 2 == 0 else -3.0)
            spot_candles.append({"time": base_time + (i * 300), "open": round(o, 2), "high": round(h, 2), "low": round(l, 2), "close": round(c, 2)})
            cur = c

    atm_strike = int(round(spot / 50.0) * 50)
    all_expiries = get_all_active_expiries()
    active_expiry = all_expiries[0] if all_expiries else "03DEC2026"

    strikes = [atm_strike + (i * 50) for i in range(-6, 7)]
    token_map = get_tokens_by_expiry_and_strikes(active_expiry, strikes)

    tokens = []
    for s in token_map.values():
        if "CE" in s: tokens.append(s["CE"])
        if "PE" in s: tokens.append(s["PE"])
    live_quotes = fetch_angel_market_data(tokens)

    chain = []
    for s in strikes:
        ce_tok = token_map.get(s, {}).get("CE", "")
        pe_tok = token_map.get(s, {}).get("PE", "")
        ce_d = live_quotes.get(ce_tok, {})
        pe_d = live_quotes.get(pe_tok, {})
        ce_ltp = float(ce_d.get("ltp") or max(10.0, round(158 - (s - spot) * 0.48, 2)))
        pe_ltp = float(pe_d.get("ltp") or max(10.0, round(162 + (s - spot) * 0.48, 2)))
        ce_oi = int(ce_d.get("oi") or 450000)
        pe_oi = int(pe_d.get("oi") or 380000)
        chain.append({
            "strike": s, "ltp_ce": ce_ltp, "ltp_pe": pe_ltp,
            "oi_ce_str": f"{round(ce_oi/100000, 2)}L",
            "oi_pe_str": f"{round(pe_oi/100000, 2)}L",
            "is_atm": (s == atm_strike),
            "in_47_350_ce": (47.0 <= ce_ltp <= 350.0),
            "in_47_350_pe": (47.0 <= pe_ltp <= 350.0)
        })

    auto_ce, auto_pe, ce_info, pe_info = evaluate_47_70_engine(spot, atm_strike, chain)

    active_ce = selected_ce_strike if selected_ce_strike > 0 else auto_ce
    active_pe = selected_pe_strike if selected_pe_strike > 0 else auto_pe

    ce_token = token_map.get(active_ce, {}).get("CE", "")
    pe_token = token_map.get(active_pe, {}).get("PE", "")
    ce_candles = fetch_candle_data_for_token(ce_token, interval, "NFO") if ce_token else []
    pe_candles = fetch_candle_data_for_token(pe_token, interval, "NFO") if pe_token else []

    if not ce_candles:
        base_c = next((r["ltp_ce"] for r in chain if r["strike"] == active_ce), 155.0)
        ce_candles = [{"time": c["time"], "open": round(max(5.0, base_c + (c["open"] - spot)*0.5), 2), "high": round(max(5.0, base_c + (c["high"] - spot)*0.5), 2), "low": round(max(5.0, base_c + (c["low"] - spot)*0.5), 2), "close": round(max(5.0, base_c + (c["close"] - spot)*0.5), 2)} for c in spot_candles]
    if not pe_candles:
        base_p = next((r["ltp_pe"] for r in chain if r["strike"] == active_pe), 160.0)
        pe_candles = [{"time": c["time"], "open": round(max(5.0, base_p - (c["open"] - spot)*0.5), 2), "high": round(max(5.0, base_p - (c["low"] - spot)*0.5), 2), "low": round(max(5.0, base_p - (c["high"] - spot)*0.5), 2), "close": round(max(5.0, base_p - (c["close"] - spot)*0.5), 2)} for c in spot_candles]

    # Calculate Day Open & 4-Up / 4-Down Grid Levels (Pine Script Style)
    spot_open = get_today_open_price(spot_candles, spot)
    ce_open = get_today_open_price(ce_candles, ce_candles[-1]["close"])
    pe_open = get_today_open_price(pe_candles, pe_candles[-1]["close"])

    s_base = math.floor(spot / 100.0) * 100
    result = {
        "spot": spot,
        "spot_open": spot_open,
        "ce_open": ce_open,
        "pe_open": pe_open,
        "atm_strike": atm_strike,
        "active_expiry": active_expiry,
        "active_ce": active_ce,
        "active_pe": active_pe,
        "candles": spot_candles,
        "spot_ema9": calc_ema_series(spot_candles, 9),
        "ce_candles": ce_candles,
        "ce_ema9": calc_ema_series(ce_candles, 9),
        "pe_candles": pe_candles,
        "pe_ema9": calc_ema_series(pe_candles, 9),
        "chain": chain,
        "grid_levels": {
            "spot": generate_4up_4down_levels(spot_open),
            "ce": generate_4up_4down_levels(ce_candles[-1]["close"]),
            "pe": generate_4up_4down_levels(pe_candles[-1]["close"])
        },
        "levels": {
            "spot_47": s_base + 47,
            "spot_70": s_base + 70,
            "spot_status": STRATEGY_STATE["spot_status"],
            "ce": ce_info,
            "pe": pe_info
        },
        "alert_logs": STRATEGY_STATE["alert_logs"][:8],
        "hit_history": STRATEGY_STATE["hit_history"][:5]
    }
    if selected_ce_strike == 0 and selected_pe_strike == 0:
        CACHE_STORE["market_data"] = result
        CACHE_STORE["market_time"] = now
    return result

# ==================== 6. BACKGROUND AUTO-SCANNER (RUNS EVEN IF BROWSER IS CLOSED) ====================
def _background_market_scanner():
    """Automatically scans live market every 4 seconds during Indian market hours (9:15 AM - 3:30 PM IST)."""
    last_reset_day = None
    while True:
        try:
            ist_now = get_current_ist_time()
            if last_reset_day != ist_now.date():
                last_reset_day = ist_now.date()
                STRATEGY_STATE["ce_active_trade"] = None
                STRATEGY_STATE["pe_active_trade"] = None
                STRATEGY_STATE["ce_watch_key"] = ""
                STRATEGY_STATE["pe_watch_key"] = ""
                STRATEGY_STATE["spot_last_alert_key"] = ""

            is_weekday = ist_now.weekday() < 5
            mins_now = ist_now.hour * 60 + ist_now.minute
            is_market_hours = (9 * 60 + 15) <= mins_now <= (15 * 60 + 30)

            if is_weekday and is_market_hours:
                get_market_data()
        except Exception as e:
            print("Background Scanner Error:", e)
        time.sleep(4.0)

@app.on_event("startup")
def start_background_scanner():
    threading.Thread(target=_background_market_scanner, daemon=True).start()
    print("🚀 Background 47-70 Auto-Scanner Started!")

@app.post("/api/reset_lock")
def reset_strategy_lock():
    STRATEGY_STATE["ce_active_trade"] = None
    STRATEGY_STATE["pe_active_trade"] = None
    STRATEGY_STATE["ce_watch_key"] = ""
    STRATEGY_STATE["pe_watch_key"] = ""
    STRATEGY_STATE["spot_last_alert_key"] = ""
    return {"status": "reset_ok"}

@app.get("/api/test_telegram")
def test_telegram():
    msg = "✅ ટેસ્ટ સફળ! તમારું 47-70 Terminal અને Telegram Bot લાઈવ જોડાઈ ગયું છે."
    res = _send_telegram_sync(msg)
    ist_time = get_current_ist_time().strftime("%I:%M:%S %p")
    status_txt = "Telegram Sent ✅" if res.get("ok") else f"Error: {res}"
    STRATEGY_STATE["alert_logs"].insert(0, {"time": ist_time, "msg": f"{msg}\n({status_txt})", "key": f"TEST_{int(time.time())}"})
    return res

# ==================== 7. SINGLE CLEAN PAGE: 3 CHARTS + OPTION CHAIN + 47-70 DASHBOARD ====================
TERMINAL_HTML = r"""<!DOCTYPE html>
<html lang="gu">
<head>
    <title>Hari 47-70 Master Terminal (3 Charts + Option Chain)</title>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <script src="https://unpkg.com/lightweight-charts@4.1.1/dist/lightweight-charts.standalone.production.js"></script>
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
        body { background: #080b11; color: #e2e8f0; display: flex; flex-direction: column; height: 100vh; overflow: hidden; }

        .top-navbar { height: 44px; background: #0b101b; border-bottom: 1px solid #1e293b; display: flex; align-items: center; justify-content: space-between; padding: 0 14px; }
        .brand { font-size: 14px; font-weight: 900; color: #38bdf8; display: flex; align-items: center; gap: 10px; }
        .spot-badge { font-weight: 900; color: #00ff88; background: #062319; border: 1px solid #00ff88; padding: 3px 10px; border-radius: 4px; font-size: 13px; }
        .btn-ctrl { background: #1e293b; color: #fff; border: 1px solid #334155; padding: 4px 10px; border-radius: 4px; font-size: 11px; font-weight: 700; cursor: pointer; }
        .btn-ctrl:hover { background: #2563eb; border-color: #38bdf8; }

        .workspace { flex: 1; display: flex; width: 100%; height: calc(100vh - 44px); }
        
        .charts-column { flex: 7; display: flex; flex-direction: column; gap: 2px; background: #1e293b; }
        .spot-card { flex: 5.2; position: relative; background: #080b11; min-height: 240px; }
        .opt-row { flex: 4.8; display: flex; gap: 2px; background: #1e293b; min-height: 210px; }
        .opt-card { flex: 1; position: relative; background: #080b11; }
        .chart-box { width: 100%; height: 100%; position: absolute; top: 0; left: 0; }
        
        .chart-lbl { position: absolute; top: 6px; left: 10px; font-size: 11.5px; font-weight: 800; z-index: 10; pointer-events: none; background: rgba(11,16,27,0.88); padding: 3px 8px; border-radius: 4px; border: 1px solid #1e293b; }

        .right-panel { flex: 3; min-width: 360px; background: #0d131f; border-left: 1px solid #1e293b; display: flex; flex-direction: column; overflow: hidden; }
        
        .dash-47-70 { padding: 8px; background: #111827; border-bottom: 1px solid #1e293b; }
        .dash-title { font-size: 11px; font-weight: 900; color: #fbbf24; margin-bottom: 5px; display: flex; justify-content: space-between; }
        .mini-tbl { width: 100%; border-collapse: collapse; font-size: 11px; text-align: center; }
        .mini-tbl th { background: #1e293b; color: #94a3b8; padding: 4px; font-size: 10px; }
        .mini-tbl td { padding: 5px 3px; border-bottom: 1px solid #1f2937; font-weight: 700; }

        .chain-header { padding: 6px 10px; background: #161e2e; font-size: 11px; font-weight: 800; color: #38bdf8; display: flex; justify-content: space-between; border-bottom: 1px solid #1e293b; }
        .chain-scroll { flex: 1; overflow-y: auto; }
        .chain-tbl { width: 100%; border-collapse: collapse; font-size: 11.5px; text-align: center; }
        .chain-tbl th { background: #0f172a; padding: 6px 2px; color: #94a3b8; position: sticky; top: 0; z-index: 2; border-bottom: 1px solid #1e293b; }
        .chain-tbl td { padding: 5px 2px; border-bottom: 1px solid #141b2b; cursor: pointer; }
        .chain-tbl tr:hover { background: rgba(56, 189, 248, 0.12); }
        .atm-row { background: rgba(56, 189, 248, 0.16) !important; font-weight: 900; border-left: 3px solid #38bdf8; }
        .in-range-badge { background: rgba(0, 230, 118, 0.15); border-radius: 3px; padding: 1px 4px; }

        .alert-box { height: 145px; background: #090d16; border-top: 1px solid #1e293b; padding: 6px 10px; overflow-y: auto; font-size: 11px; }
        .alert-item { padding: 4px 6px; margin-bottom: 4px; border-radius: 4px; background: #131c2e; border-left: 3px solid #38bdf8; line-height: 1.35; white-space: pre-line; }
    </style>
</head>
<body>
    <div class="top-navbar">
        <div class="brand">
            <span>⚡ HARI 47-70 MASTER TERMINAL</span>
            <span class="spot-badge" id="spotBadge">NIFTY 50: --</span>
            <span style="font-size:11px; color:#94a3b8;" id="expBadge">EXP: --</span>
        </div>
        <div style="display:flex; gap:6px; align-items:center;">
            <select id="tfSelect" class="btn-ctrl" onchange="fetchTerminal(true)">
                <option value="1m">1m</option>
                <option value="3m">3m</option>
                <option value="5m" selected>5m</option>
                <option value="15m">15m</option>
            </select>
            <button class="btn-ctrl" onclick="autoSelectATM()">🎯 Auto ATM (47-350)</button>
            <button class="btn-ctrl" style="border-color:#00e676; color:#86efac;" onclick="testTelegram()">📲 Test Telegram</button>
            <button class="btn-ctrl" style="border-color:#ef4444; color:#fca5a5;" onclick="resetLock()">🔓 Unlock</button>
        </div>
    </div>

    <div class="workspace">
        <div class="charts-column">
            <div class="spot-card">
                <div class="chart-lbl" id="lbl_spot" style="color:#38bdf8;">NIFTY 50 SPOT • 4 UP & 4 DOWN (47/70 LEVELS) + DAY OPEN</div>
                <div id="chart_spot" class="chart-box"></div>
            </div>
            <div class="opt-row">
                <div class="opt-card">
                    <div class="chart-lbl" id="lbl_ce" style="color:#00ff88;">CALL (CE) CHART</div>
                    <div id="chart_ce" class="chart-box"></div>
                </div>
                <div class="opt-card">
                    <div class="chart-lbl" id="lbl_pe" style="color:#ff3d71;">PUT (PE) CHART</div>
                    <div id="chart_pe" class="chart-box"></div>
                </div>
            </div>
        </div>

        <div class="right-panel">
            <div class="dash-47-70">
                <div class="dash-title">
                    <span>📊 47-70 LIVE RADAR (47–350 RANGE)</span>
                    <span id="hitCountBadge" style="color:#00e676;">HIT: 0</span>
                </div>
                <table class="mini-tbl">
                    <thead>
                        <tr>
                            <th>INSTRUMENT</th>
                            <th>47 (SL)</th>
                            <th>70 (BUY)</th>
                            <th>TARGET</th>
                            <th>STATUS</th>
                        </tr>
                    </thead>
                    <tbody id="radarBody"></tbody>
                </table>
            </div>

            <div class="chain-header">
                <span>OPTION CHAIN (ગ્રીન = 47–350 રેન્જ)</span>
                <span style="font-size:10px; color:#94a3b8;">Click Strike to View</span>
            </div>
            <div class="chain-scroll">
                <table class="chain-tbl">
                    <thead>
                        <tr>
                            <th style="color:#00ff88;">CE OI</th>
                            <th style="color:#00ff88;">CE LTP</th>
                            <th>STRIKE</th>
                            <th style="color:#ff3d71;">PE LTP</th>
                            <th style="color:#ff3d71;">PE OI</th>
                        </tr>
                    </thead>
                    <tbody id="chainBody"></tbody>
                </table>
            </div>

            <div class="alert-box">
                <div style="font-size:10.5px; font-weight:800; color:#38bdf8; margin-bottom:4px;">📲 LIVE MOBILE / TELEGRAM ALERTS LOG:</div>
                <div id="alertLogList"><div style="color:#64748b;">Waiting for 47-70 signal...</div></div>
            </div>
        </div>
    </div>

    <script>
        const tvOpts = {
            autoSize: true,
            layout: { background: { color: '#080b11' }, textColor: '#94a3b8', fontSize: 11 },
            grid: { vertLines: { color: '#131a29' }, horzLines: { color: '#131a29' } },
            rightPriceScale: { borderColor: '#1e293b', visible: true },
            timeScale: { borderColor: '#1e293b', timeVisible: true }
        };
        const cOpts = { upColor: '#00e676', downColor: '#ff3d71', borderUpColor: '#00e676', borderDownColor: '#ff3d71', wickUpColor: '#00e676', wickDownColor: '#ff3d71' };

        const sChart = LightweightCharts.createChart(document.getElementById('chart_spot'), tvOpts);
        const sSeries = sChart.addCandlestickSeries(cOpts);
        const sEmaSeries = sChart.addLineSeries({ color: '#fbbf24', lineWidth: 2, title: '9 EMA' });

        const ceChart = LightweightCharts.createChart(document.getElementById('chart_ce'), tvOpts);
        const ceSeries = ceChart.addCandlestickSeries(cOpts);
        const ceEmaSeries = ceChart.addLineSeries({ color: '#38bdf8', lineWidth: 2, title: '9 EMA' });

        const peChart = LightweightCharts.createChart(document.getElementById('chart_pe'), tvOpts);
        const peSeries = peChart.addCandlestickSeries(cOpts);
        const peEmaSeries = peChart.addLineSeries({ color: '#38bdf8', lineWidth: 2, title: '9 EMA' });

        let sLines = [], ceLines = [], peLines = [];
        let selectedCE = 0, selectedPE = 0;

        function buildGridPriceLines(gridArr, dayOpenPrice, activeTarget = 0) {
            let lines = [];
            if (dayOpenPrice && dayOpenPrice > 0) {
                lines.push({
                    price: dayOpenPrice,
                    color: '#fde047',
                    width: 2,
                    style: LightweightCharts.LineStyle.Dashed,
                    title: 'OPEN ' + dayOpenPrice.toFixed(1)
                });
            }
            if (activeTarget && activeTarget > 0) {
                lines.push({
                    price: activeTarget,
                    color: '#38bdf8',
                    width: 2,
                    style: LightweightCharts.LineStyle.Solid,
                    title: 'TGT ' + activeTarget
                });
            }
            if (gridArr) {
                gridArr.forEach(lvl => {
                    const is70 = lvl.type === '70';
                    lines.push({
                        price: lvl.price,
                        color: is70 ? 'rgba(0, 230, 118, 0.75)' : 'rgba(255, 152, 0, 0.75)',
                        width: lvl.is_current_slab ? 2 : 1,
                        style: lvl.is_current_slab ? LightweightCharts.LineStyle.Solid : LightweightCharts.LineStyle.Dotted,
                        title: String(lvl.price)
                    });
                });
            }
            return lines;
        }

        function updatePriceLines(series, existingLines, levelsList) {
            existingLines.forEach(l => series.removePriceLine(l));
            existingLines.length = 0;
            levelsList.forEach(lvl => {
                existingLines.push(series.createPriceLine({
                    price: lvl.price,
                    color: lvl.color,
                    lineWidth: lvl.width || 1,
                    lineStyle: lvl.style,
                    axisLabelVisible: true,
                    title: lvl.title
                }));
            });
        }

        function clickStrike(stk) { selectedCE = stk; selectedPE = stk; fetchTerminal(true); }
        function autoSelectATM() { selectedCE = 0; selectedPE = 0; fetchTerminal(true); }

        async function resetLock() {
            await fetch('/api/reset_lock', { method: 'POST' });
            fetchTerminal(false);
        }

        async function testTelegram() {
            let r = await fetch('/api/test_telegram');
            let d = await r.json();
            alert("Telegram Response: " + JSON.stringify(d));
            fetchTerminal(false);
        }

        async function fetchTerminal(fit = false) {
            try {
                const tf = document.getElementById('tfSelect').value;
                let res = await fetch(`/api/market_data?tf=${tf}&selected_ce_strike=${selectedCE}&selected_pe_strike=${selectedPE}`);
                let d = await res.json();

                document.getElementById('spotBadge').innerText = `NIFTY 50: ₹${d.spot.toFixed(2)}`;
                document.getElementById('expBadge').innerText = `EXP: ${d.active_expiry}`;

                if (d.candles) {
                    sSeries.setData(d.candles.map(c => ({ time: c.time + 19800, open: c.open, high: c.high, low: c.low, close: c.close })));
                    sEmaSeries.setData(d.spot_ema9.map(e => ({ time: e.time + 19800, value: e.value })));
                    updatePriceLines(sSeries, sLines, buildGridPriceLines(d.grid_levels.spot, d.spot_open, 0));
                }

                if (d.ce_candles) {
                    const lastCe = d.ce_candles[d.ce_candles.length - 1].close;
                    ceSeries.setData(d.ce_candles.map(c => ({ time: c.time + 19800, open: c.open, high: c.high, low: c.low, close: c.close })));
                    ceEmaSeries.setData(d.ce_ema9.map(e => ({ time: e.time + 19800, value: e.value })));
                    document.getElementById('lbl_ce').innerText = `CALL: ${d.active_ce} CE (₹${lastCe}) • ${d.levels.ce.status}`;
                    updatePriceLines(ceSeries, ceLines, buildGridPriceLines(d.grid_levels.ce, d.ce_open, d.levels.ce.target));
                }

                if (d.pe_candles) {
                    const lastPe = d.pe_candles[d.pe_candles.length - 1].close;
                    peSeries.setData(d.pe_candles.map(c => ({ time: c.time + 19800, open: c.open, high: c.high, low: c.low, close: c.close })));
                    peEmaSeries.setData(d.pe_ema9.map(e => ({ time: e.time + 19800, value: e.value })));
                    document.getElementById('lbl_pe').innerText = `PUT: ${d.active_pe} PE (₹${lastPe}) • ${d.levels.pe.status}`;
                    updatePriceLines(peSeries, peLines, buildGridPriceLines(d.grid_levels.pe, d.pe_open, d.levels.pe.target));
                }

                if (fit) {
                    sChart.timeScale().fitContent();
                    ceChart.timeScale().fitContent();
                    peChart.timeScale().fitContent();
                }

                document.getElementById('radarBody').innerHTML = `
                    <tr>
                        <td style="color:#fbbf24;">SPOT</td>
                        <td style="color:#ff9800;">${d.levels.spot_47}</td>
                        <td style="color:#00e676;">${d.levels.spot_70}</td>
                        <td>--</td>
                        <td style="color:#38bdf8; font-size:10px;">${d.levels.spot_status}</td>
                    </tr>
                    <tr>
                        <td style="color:#00ff88;">${d.active_ce} CE</td>
                        <td style="color:#ff3d71;">${d.levels.ce.sl}</td>
                        <td style="color:#00e676;">${d.levels.ce.lvl_70}</td>
                        <td style="color:#38bdf8;">${d.levels.ce.target}</td>
                        <td style="color:#fff; font-size:10px;">${d.levels.ce.status}</td>
                    </tr>
                    <tr>
                        <td style="color:#ff3d71;">${d.active_pe} PE</td>
                        <td style="color:#ff3d71;">${d.levels.pe.sl}</td>
                        <td style="color:#00e676;">${d.levels.pe.lvl_70}</td>
                        <td style="color:#38bdf8;">${d.levels.pe.target}</td>
                        <td style="color:#fff; font-size:10px;">${d.levels.pe.status}</td>
                    </tr>
                `;

                let html = '';
                d.chain.forEach(r => {
                    let cls = r.is_atm ? 'atm-row' : '';
                    let ceCls = r.in_47_350_ce ? 'in-range-badge' : '';
                    let peCls = r.in_47_350_pe ? 'in-range-badge' : '';
                    html += `<tr class="${cls}" onclick="clickStrike(${r.strike})">
                        <td style="color:#94a3b8;">${r.oi_ce_str}</td>
                        <td style="color:#00ff88; font-weight:800;"><span class="${ceCls}">₹${r.ltp_ce.toFixed(1)}</span></td>
                        <td style="background:#161e2e; color:#fff; font-weight:900;">${r.strike}</td>
                        <td style="color:#ff3d71; font-weight:800;"><span class="${peCls}">₹${r.ltp_pe.toFixed(1)}</span></td>
                        <td style="color:#94a3b8;">${r.oi_pe_str}</td>
                    </tr>`;
                });
                document.getElementById('chainBody').innerHTML = html;

                document.getElementById('hitCountBadge').innerText = `HIT: ${d.hit_history.length}`;
                if (d.alert_logs && d.alert_logs.length > 0) {
                    document.getElementById('alertLogList').innerHTML = d.alert_logs.map(a =>
                        `<div class="alert-item"><b style="color:#fbbf24;">[${a.time}]</b> ${a.msg}</div>`
                    ).join('');
                }
            } catch (e) {}
        }

        fetchTerminal(true);
        setInterval(() => fetchTerminal(false), 3000);
    </script>
</body>
</html>
"""

@app.get("/", response_class=HTMLResponse)
def page_3charts():
    return TERMINAL_HTML
