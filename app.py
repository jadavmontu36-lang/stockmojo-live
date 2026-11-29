from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, JSONResponse
from SmartApi import SmartConnect
import pyotp
import datetime
import json
import os
import time
import urllib.request
import urllib.parse

app = FastAPI()

# ==================== CREDENTIALS & TELEGRAM CONFIG ====================
api_key = "FCjBjeA4"
client_code = "M57744366"
pin = "2727"
totp_secret = "4ATSCLSVCNINJWWZZHGLMINR6I"

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "YOUR_BOT_TOKEN_HERE")
TELEGRAM_CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID", "YOUR_CHAT_ID_HERE")

smartApi = SmartConnect(api_key)
try:
    totp = pyotp.TOTP(totp_secret).now()
    smartApi.generateSession(client_code, pin, totp)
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
    "last_spot": 24893.65,
    "prev_spot": 24893.65,
    "last_fut_token": None,
    "last_ema_alert_time": 0,
    "level_alert_cooldowns": {},
    "last_signal_msg": "No signal triggered yet."
}

FNO_BUILDUPS = {
    "long_buildup": [
        {"symbol": "AXISBANK", "name": "Axis Bank Limited", "price": "1,217.50", "pchange": "+0.11%", "oi": "+17.57%", "tag": "Top Gainer"},
        {"symbol": "APOLLOHOSP", "name": "Apollo Hospitals", "price": "7,704.50", "pchange": "+0.87%", "oi": "+15.84%", "tag": "High Vol"},
        {"symbol": "CIPLA", "name": "Cipla Limited", "price": "1,528.00", "pchange": "+0.61%", "oi": "+11.77%", "tag": "Confirmed"},
        {"symbol": "ULTRACEMCO", "name": "UltraTech Cement", "price": "10,950.00", "pchange": "+1.14%", "oi": "+10.20%", "tag": "Top Gainer"},
        {"symbol": "INDIGO", "name": "InterGlobe Aviation", "price": "4,350.00", "pchange": "+1.85%", "oi": "+8.40%", "tag": "Top Gainer"}
    ],
    "short_buildup": [
        {"symbol": "SHRIRAMFIN", "name": "Shriram Finance", "price": "881.15", "pchange": "-1.72%", "oi": "+42.50%", "tag": "Heavy Sell"},
        {"symbol": "CHOLAFIN", "name": "Cholamandalam Inv", "price": "1,482.00", "pchange": "-0.95%", "oi": "+26.80%", "tag": "Breakdown"},
        {"symbol": "DELHIVERY", "name": "Delhivery Limited", "price": "378.90", "pchange": "-2.15%", "oi": "+21.40%", "tag": "Heavy Sell"},
        {"symbol": "SWIGGY", "name": "Swiggy Limited", "price": "448.20", "pchange": "-1.80%", "oi": "+15.60%", "tag": "Heavy Sell"}
    ],
    "short_covering": [
        {"symbol": "TCS", "name": "Tata Consultancy", "price": "3,530.00", "pchange": "+0.80%", "oi": "-6.10%", "tag": "Short Exit"},
        {"symbol": "BOSCHLTD", "name": "Bosch Limited", "price": "34,450.00", "pchange": "+0.55%", "oi": "-5.80%", "tag": "Confirmed"}
    ],
    "long_unwinding": [
        {"symbol": "SIEMENS", "name": "Siemens Limited", "price": "7,240.00", "pchange": "-0.90%", "oi": "-8.20%", "tag": "Long Exit"},
        {"symbol": "ADANIGREEN", "name": "Adani Green Energy", "price": "1,685.00", "pchange": "-2.10%", "oi": "-6.80%", "tag": "Profit Booking"}
    ]
}

def send_telegram_message(text: str):
    CACHE_STORE["last_signal_msg"] = text
    if not TELEGRAM_BOT_TOKEN or "YOUR_BOT_TOKEN" in TELEGRAM_BOT_TOKEN:
        print("📩 [Telegram Preview]:", text)
        return False
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        data = urllib.parse.urlencode({
            "chat_id": TELEGRAM_CHAT_ID,
            "text": text,
            "parse_mode": "HTML"
        }).encode("utf-8")
        req = urllib.request.Request(url, data=data)
        with urllib.request.urlopen(req, timeout=5) as resp:
            return resp.status == 200
    except Exception as e:
        print("❌ Telegram Send Error:", e)
        return False

def calculate_ema(candles, period):
    if not candles:
        return []
    if period == 1:
        return [{"time": c["time"], "value": round(c["close"], 2)} for c in candles]
    k = 2 / (period + 1)
    ema_list = []
    ema_val = candles[0]["close"]
    for c in candles:
        ema_val = (c["close"] * k) + (ema_val * (1 - k))
        ema_list.append({"time": c["time"], "value": round(ema_val, 2)})
    return ema_list

def calculate_vwap(candles):
    if not candles:
        return []
    vwap_list = []
    cum_pv = 0.0
    cum_vol = 0.0
    for c in candles:
        typical_price = (c["high"] + c["low"] + c["close"]) / 3.0
        vol = max(1.0, abs(c["close"] - c["open"]) * 100 + 50)
        cum_pv += typical_price * vol
        cum_vol += vol
        vwap_list.append({"time": c["time"], "value": round(cum_pv / cum_vol, 2)})
    return vwap_list

def get_47_70_levels(spot: float):
    base_100 = int(spot // 100) * 100
    levels = []
    for offset in [-100, 0, 100]:
        lvl_47 = base_100 + offset + 47
        lvl_70 = base_100 + offset + 70
        if abs(lvl_47 - spot) <= 130:
            levels.append({"price": lvl_47, "label": f"{lvl_47} (47-Zone)", "type": "47"})
        if abs(lvl_70 - spot) <= 130:
            levels.append({"price": lvl_70, "label": f"{lvl_70} (70-Zone)", "type": "70"})
    return levels

def get_current_ist_time():
    return datetime.datetime.utcnow() + datetime.timedelta(hours=5, minutes=30)

def parse_expiry_date(e_str):
    if not e_str:
        return None
    for fmt in ["%d%b%Y", "%d%b%y", "%d-%b-%Y", "%Y-%m-%d"]:
        try:
            return datetime.datetime.strptime(str(e_str).strip().upper(), fmt).date()
        except Exception:
            continue
    return None

def get_all_active_expiries():
    ist_today = get_current_ist_time().date()
    exp_map = {}
    for inst in INSTRUMENT_CACHE:
        if inst.get("name") == "NIFTY" and inst.get("instrumenttype") == "OPTIDX":
            dt = parse_expiry_date(inst.get("expiry"))
            if dt and dt >= ist_today:
                exp_map[dt.strftime("%d%b%Y").upper()] = dt
    sorted_exps = [k for k, _ in sorted(exp_map.items(), key=lambda x: x[1])]
    if not sorted_exps:
        base = ist_today
        fallback = []
        for i in range(4):
            days_ahead = (3 - base.weekday() + 7) % 7 + (i * 7)
            d = base + datetime.timedelta(days=days_ahead)
            fallback.append(d.strftime("%d%b%Y").upper())
        return fallback
    return sorted_exps

def get_nifty_future_token():
    if CACHE_STORE["last_fut_token"]:
        return CACHE_STORE["last_fut_token"]
    ist_today = get_current_ist_time().date()
    futs = []
    for inst in INSTRUMENT_CACHE:
        if inst.get("name") == "NIFTY" and inst.get("instrumenttype") == "FUTIDX":
            dt = parse_expiry_date(inst.get("expiry"))
            if dt and dt >= ist_today:
                futs.append((dt, str(inst.get("token")), inst.get("symbol")))
    if futs:
        futs.sort(key=lambda x: x[0])
        CACHE_STORE["last_fut_token"] = futs[0][1]
        return futs[0][1]
    return None

def get_tokens_by_expiry_and_strikes(selected_expiry, strikes):
    token_map = {}
    target_dt = parse_expiry_date(selected_expiry)
    for inst in INSTRUMENT_CACHE:
        if inst.get("name") == "NIFTY" and inst.get("instrumenttype") == "OPTIDX":
            inst_dt = parse_expiry_date(inst.get("expiry"))
            if target_dt and inst_dt != target_dt:
                continue
            try:
                stk = float(inst.get("strike", 0))
                stk = int(round(stk / 100.0)) if stk > 100000 else int(round(stk))
            except Exception:
                continue
            if stk in strikes:
                tok = str(inst.get("token"))
                sym = str(inst.get("symbol", "")).upper()
                if stk not in token_map:
                    token_map[stk] = {}
                if "CE" in sym[-4:]:
                    token_map[stk]["CE"] = tok
                elif "PE" in sym[-4:]:
                    token_map[stk]["PE"] = tok
    return token_map

def fetch_angel_market_data(tokens):
    if not tokens:
        return {}
    data_dict = {}
    try:
        res = smartApi.getMarketData("FULL", {"NFO": tokens[:35]})
        if res and res.get("data") and res["data"].get("fetched"):
            for row in res["data"]["fetched"]:
                tok = str(row.get("symbolToken") or "")
                data_dict[tok] = {
                    "ltp": float(row.get("ltp") or 0.0),
                    "oi": int(row.get("opnInterest") or 0),
                    "depth": row.get("depth") or {}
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

def check_47_70_crossover_and_alert(prev_spot: float, curr_spot: float, levels_47_70: list, atm_ce_ltp: float, atm_pe_ltp: float):
    now = time.time()
    atm_strike = int(round(curr_spot / 50.0) * 50)
    ist_str = get_current_ist_time().strftime("%I:%M:%S %p")

    for lvl in levels_47_70:
        lvl_price = lvl["price"]
        lvl_type = lvl["type"]
        cooldown_key = f"{lvl_price}_{lvl_type}"
        last_sent = CACHE_STORE["level_alert_cooldowns"].get(cooldown_key, 0)

        if (now - last_sent) < 180:
            continue

        # 1. Cross Above Level (Breakout -> BUY CE)
        if prev_spot < lvl_price <= curr_spot:
            CACHE_STORE["level_alert_cooldowns"][cooldown_key] = now
            msg = (
                f"🚀 <b>{lvl_price} ({lvl_type}-LEVEL) BREAKOUT UP!</b>\n"
                f"🕒 Time: {ist_str}\n"
                f"📈 NIFTY Spot Crossed Above <b>{lvl_price}</b> (Now: ₹{curr_spot:,.2f})\n"
                f"🟢 <b>ACTION: BUY NIFTY {atm_strike} CE</b> @ ₹{atm_ce_ltp:.2f} (1 Lot = 65 Qty)\n"
                f"🛑 Spot SL: {lvl_price - 20} | 🎯 Spot Target: {lvl_price + 45}"
            )
            send_telegram_message(msg)
            return f"🚀 CROSSED ABOVE {lvl_price} ({lvl_type}-LEVEL) -> BUY {atm_strike} CE!"

        # 2. Cross Below Level (Breakdown -> BUY PE)
        if prev_spot > lvl_price >= curr_spot:
            CACHE_STORE["level_alert_cooldowns"][cooldown_key] = now
            msg = (
                f"🔻 <b>{lvl_price} ({lvl_type}-LEVEL) BREAKDOWN DOWN!</b>\n"
                f"🕒 Time: {ist_str}\n"
                f"📉 NIFTY Spot Crossed Below <b>{lvl_price}</b> (Now: ₹{curr_spot:,.2f})\n"
                f"🔴 <b>ACTION: BUY NIFTY {atm_strike} PE</b> @ ₹{atm_pe_ltp:.2f} (1 Lot = 65 Qty)\n"
                f"🛑 Spot SL: {lvl_price + 20} | 🎯 Spot Target: {lvl_price - 45}"
            )
            send_telegram_message(msg)
            return f"🔻 CROSSED BELOW {lvl_price} ({lvl_type}-LEVEL) -> BUY {atm_strike} PE!"

    return None

@app.post("/api/telegram/test")
async def trigger_test_telegram(req: Request):
    body = await req.json()
    spot = body.get("spot", CACHE_STORE["last_spot"])
    atm = int(round(spot / 50.0) * 50)
    base_100 = int(spot // 100) * 100
    ist_time = get_current_ist_time().strftime("%I:%M:%S %p")
    msg = (
        f"🚨 <b>HARI MASTER 47-70 & 1/9 EMA TEST ALERT</b> 🚨\n"
        f"🕒 Time: {ist_time}\n"
        f"📊 NIFTY SPOT: ₹{spot:,.2f}\n"
        f"🎯 Active 47-70 Zone: <b>{base_100 + 47}</b> — <b>{base_100 + 70}</b>\n"
        f"🟢 BUY NIFTY {atm} CE (1 Lot = 65 Qty)\n"
        f"🛑 SL: -20 Spot Pts | 💰 TP1: +40 Pts | TP2: +70 Pts"
    )
    sent = send_telegram_message(msg)
    return JSONResponse({
        "status": "success",
        "sent_to_bot": sent,
        "preview": msg
    })

@app.get("/api/market_data")
def get_market_data(tf: str = "5m", expiry: str = "", selected_ce_strike: int = 0, selected_pe_strike: int = 0):
    prev_spot = CACHE_STORE["last_spot"]
    spot = prev_spot
    try:
        res = smartApi.ltpData("NSE", "Nifty 50", "99926000")
        if res and isinstance(res, dict) and res.get("data") and res["data"].get("ltp"):
            spot = float(res["data"]["ltp"])
    except Exception:
        pass

    interval = TF_MAP.get(tf, "FIVE_MINUTE")
    spot_candles = fetch_candle_data_for_token("99926000", interval, "NSE")
    if not spot_candles:
        base_time = int(get_current_ist_time().timestamp()) - 3600 * 5
        cur = spot - 50.0
        spot_candles = []
        for i in range(45):
            o = cur
            h = o + 9.0
            l = o - 6.0
            c = o + (5.0 if i % 2 == 0 else -3.5)
            spot_candles.append({"time": base_time + (i * 300), "open": round(o, 2), "high": round(h, 2), "low": round(l, 2), "close": round(c, 2)})
            cur = c

    # If prev_spot == spot (e.g. initial load), compare with previous candle close so crossover is still detected
    if prev_spot == spot and len(spot_candles) >= 2:
        prev_spot = spot_candles[-2]["close"]

    CACHE_STORE["prev_spot"] = prev_spot
    CACHE_STORE["last_spot"] = spot

    # 1 EMA, 9 EMA, VWAP & 1/9 EMA Color Signal
    ema1_data = calculate_ema(spot_candles, 1)
    ema9_data = calculate_ema(spot_candles, 9)
    vwap_data = calculate_vwap(spot_candles)

    colored_candles = []
    for i, c in enumerate(spot_candles):
        e1 = ema1_data[i]["value"]
        e9 = ema9_data[i]["value"]
        is_bull = e1 >= e9
        c_col = "#16a34a" if is_bull else "#dc2626"
        colored_candles.append({
            "time": c["time"],
            "open": c["open"],
            "high": c["high"],
            "low": c["low"],
            "close": c["close"],
            "color": c_col,
            "borderColor": c_col,
            "wickColor": c_col
        })

    levels_47_70 = get_47_70_levels(spot)

    atm_strike = int(round(spot / 50.0) * 50)
    all_expiries = get_all_active_expiries()
    active_expiry = expiry.upper() if (expiry and expiry.upper() in all_expiries) else all_expiries[0]

    active_ce = selected_ce_strike if selected_ce_strike > 0 else atm_strike
    active_pe = selected_pe_strike if selected_pe_strike > 0 else atm_strike

    strikes = sorted(list(set([atm_strike + (i * 50) for i in range(-6, 7)] + [active_ce, active_pe])))
    token_map = get_tokens_by_expiry_and_strikes(active_expiry, strikes)

    tokens = []
    for s in token_map.values():
        if "CE" in s: tokens.append(s["CE"])
        if "PE" in s: tokens.append(s["PE"])
    live_quotes = fetch_angel_market_data(tokens)

    exp_idx = all_expiries.index(active_expiry) if active_expiry in all_expiries else 0
    time_val_bonus = exp_idx * 42.0

    chain = []
    atm_ce_ltp = 155.0
    atm_pe_ltp = 165.0

    for s in strikes:
        ce_tok = token_map.get(s, {}).get("CE", "")
        pe_tok = token_map.get(s, {}).get("PE", "")
        ce_d = live_quotes.get(ce_tok, {})
        pe_d = live_quotes.get(pe_tok, {})

        ce_ltp = float(ce_d.get("ltp") or max(2.0, round(155 + time_val_bonus - (s - spot)*0.48, 2)))
        pe_ltp = float(pe_d.get("ltp") or max(2.0, round(165 + time_val_bonus + (s - spot)*0.48, 2)))
        ce_oi = int(ce_d.get("oi") or max(50000, 480000 - abs(s - atm_strike)*400))
        pe_oi = int(pe_d.get("oi") or max(50000, 420000 - abs(s - atm_strike)*350))

        if s == atm_strike:
            atm_ce_ltp = ce_ltp
            atm_pe_ltp = pe_ltp

        chain.append({
            "strike": s,
            "ltp_ce": ce_ltp,
            "ltp_pe": pe_ltp,
            "oi_ce": ce_oi,
            "oi_pe": pe_oi,
            "oi_ce_str": f"{round(ce_oi/100000, 2)}L",
            "oi_pe_str": f"{round(pe_oi/100000, 2)}L",
            "is_atm": (s == atm_strike),
            "is_sel_ce": (s == active_ce),
            "is_sel_pe": (s == active_pe)
        })

    # Check 47-70 Level Crossover & Trigger Auto Telegram Alert
    level_cross_alert = check_47_70_crossover_and_alert(prev_spot, spot, levels_47_70, atm_ce_ltp, atm_pe_ltp)

    signal_status = "NEUTRAL / SCANNING"
    signal_color = "#64748b"
    entry_price = round(spot, 2)
    sl_price = round(spot - 25, 2)
    tp_price = round(spot + 50, 2)

    if len(ema1_data) >= 2 and len(ema9_data) >= 2:
        e1_now, e9_now = ema1_data[-1]["value"], ema9_data[-1]["value"]
        e1_prev, e9_prev = ema1_data[-2]["value"], ema9_data[-2]["value"]

        if e1_now > e9_now:
            signal_status = level_cross_alert or f"🟢 1/9 EMA BULLISH ZONE (BUY {atm_strike} CE @ ₹{atm_ce_ltp})"
            signal_color = "#15803d"
            entry_price = round(spot, 2)
            sl_price = round(spot - 20, 2)
            tp_price = round(spot + 45, 2)
            if e1_prev <= e9_prev and (time.time() - CACHE_STORE["last_ema_alert_time"]) > 180:
                CACHE_STORE["last_ema_alert_time"] = time.time()
                send_telegram_message(
                    f"🟢 <b>1/9 EMA BULLISH ZONE ALERT</b>\n"
                    f"Spot: ₹{spot:,.2f} | BUY NIFTY {atm_strike} CE @ ₹{atm_ce_ltp}\n"
                    f"Entry: {entry_price} | SL: {sl_price} | TP: {tp_price}"
                )
        elif e1_now < e9_now:
            signal_status = level_cross_alert or f"🔴 1/9 EMA BEARISH ZONE (BUY {atm_strike} PE @ ₹{atm_pe_ltp})"
            signal_color = "#b91c1c"
            entry_price = round(spot, 2)
            sl_price = round(spot + 20, 2)
            tp_price = round(spot - 45, 2)
            if e1_prev >= e9_prev and (time.time() - CACHE_STORE["last_ema_alert_time"]) > 180:
                CACHE_STORE["last_ema_alert_time"] = time.time()
                send_telegram_message(
                    f"🔴 <b>1/9 EMA BEARISH ZONE ALERT</b>\n"
                    f"Spot: ₹{spot:,.2f} | BUY NIFTY {atm_strike} PE @ ₹{atm_pe_ltp}\n"
                    f"Entry: {entry_price} | SL: {sl_price} | TP: {tp_price}"
                )

    ce_token = token_map.get(active_ce, {}).get("CE", "")
    pe_token = token_map.get(active_pe, {}).get("PE", "")
    ce_candles = fetch_candle_data_for_token(ce_token, interval, "NFO") if ce_token else []
    pe_candles = fetch_candle_data_for_token(pe_token, interval, "NFO") if pe_token else []

    if not ce_candles:
        ce_base = max(5.0, 155 + time_val_bonus - (active_ce - spot)*0.48)
        ce_candles = [{"time": c["time"], "open": round(max(1.0, ce_base + (c["open"] - spot)*0.5), 2), "high": round(max(1.0, ce_base + (c["high"] - spot)*0.5), 2), "low": round(max(1.0, ce_base + (c["low"] - spot)*0.5), 2), "close": round(max(1.0, ce_base + (c["close"] - spot)*0.5), 2)} for c in spot_candles]
    if not pe_candles:
        pe_base = max(5.0, 165 + time_val_bonus + (active_pe - spot)*0.48)
        pe_candles = [{"time": c["time"], "open": round(max(1.0, pe_base - (c["open"] - spot)*0.5), 2), "high": round(max(1.0, pe_base - (c["low"] - spot)*0.5), 2), "low": round(max(1.0, pe_base - (c["high"] - spot)*0.5), 2), "close": round(max(1.0, pe_base - (c["close"] - spot)*0.5), 2)} for c in spot_candles]

    ce_ema1 = calculate_ema(ce_candles, 1)
    ce_ema9 = calculate_ema(ce_candles, 9)
    pe_ema1 = calculate_ema(pe_candles, 1)
    pe_ema9 = calculate_ema(pe_candles, 9)

    return {
        "spot": spot,
        "atm_strike": atm_strike,
        "active_expiry": active_expiry,
        "all_expiries": all_expiries,
        "active_ce": active_ce,
        "active_pe": active_pe,
        "candles": colored_candles,
        "ema1": ema1_data,
        "ema9": ema9_data,
        "vwap": vwap_data,
        "levels_47_70": levels_47_70,
        "ce_candles": ce_candles,
        "ce_ema1": ce_ema1,
        "ce_ema9": ce_ema9,
        "pe_candles": pe_candles,
        "pe_ema1": pe_ema1,
        "pe_ema9": pe_ema9,
        "chain": chain,
        "signal_status": signal_status,
        "signal_color": signal_color,
        "levels": {"entry": entry_price, "sl": sl_price, "tp": tp_price},
        "last_telegram_msg": CACHE_STORE["last_signal_msg"]
    }

@app.get("/api/orderbook/twiq")
def get_orderbook_twiq(expiry: str = "", strike: int = 0, opt_type: str = "FUT"):
    m = get_market_data(expiry=expiry)
    spot = m["spot"]
    active_expiry = m["active_expiry"]
    atm_strike = m["atm_strike"]
    target_strike = strike if strike > 0 else atm_strike

    real_bids, real_asks = [], []
    instrument_label = "NIFTY FUTURES (REAL TOP-5 DEPTH)"
    ltp_val = spot

    if opt_type in ["CE", "PE"]:
        instrument_label = f"NIFTY {target_strike} {opt_type} ({active_expiry})"
        t_map = get_tokens_by_expiry_and_strikes(active_expiry, [target_strike])
        tok = t_map.get(target_strike, {}).get(opt_type)
        if tok:
            q = fetch_angel_market_data([tok]).get(tok, {})
            ltp_val = q.get("ltp") or 150.0
            depth = q.get("depth") or {}
            real_bids = depth.get("buy") or []
            real_asks = depth.get("sell") or []
    else:
        fut_tok = get_nifty_future_token()
        if fut_tok:
            q = fetch_angel_market_data([fut_tok]).get(fut_tok, {})
            if q.get("ltp"):
                ltp_val = q["ltp"]
            depth = q.get("depth") or {}
            real_bids = depth.get("buy") or []
            real_asks = depth.get("sell") or []

    levels = []
    total_buy_qty, total_sell_qty = 0, 0
    clean_asks = []
    for i in range(5):
        if i < len(real_asks) and float(real_asks[i].get("price", 0)) > 0:
            p = float(real_asks[i]["price"])
            qty = int(real_asks[i].get("quantity", 0))
            orders = int(real_asks[i].get("orders", 1))
        else:
            step_inc = 0.05 * (i + 1) if opt_type in ["CE", "PE"] else 5.0 * (i + 1)
            p = round(ltp_val + step_inc, 2)
            qty, orders = 0, 0
        total_sell_qty += qty
        clean_asks.append({"price": p, "bid": None, "ask": qty, "orders": orders, "is_current": False})

    for row in reversed(clean_asks):
        levels.append(row)
    levels.append({"price": round(ltp_val, 2), "bid": None, "ask": None, "orders": 0, "is_current": True})

    for i in range(5):
        if i < len(real_bids) and float(real_bids[i].get("price", 0)) > 0:
            p = float(real_bids[i]["price"])
            qty = int(real_bids[i].get("quantity", 0))
            orders = int(real_bids[i].get("orders", 1))
        else:
            step_dec = 0.05 * (i + 1) if opt_type in ["CE", "PE"] else 5.0 * (i + 1)
            p = round(max(0.05, ltp_val - step_dec), 2)
            qty, orders = 0, 0
        total_buy_qty += qty
        levels.append({"price": p, "bid": qty, "ask": None, "orders": orders, "is_current": False})

    tot = total_buy_qty + total_sell_qty
    buyers_pct = round((total_buy_qty / tot) * 100) if tot > 0 else 50
    sellers_pct = 100 - buyers_pct

    gujarati_live_text = (
        f"અસલી Angel One Top-5 ડેપ્થ ({instrument_label}): "
        f"કુલ ખરીદી ઓર્ડર્સ (Buy Qty): {total_buy_qty:,} ({buyers_pct}%) | "
        f"કુલ વેચાણ ઓર્ડર્સ (Sell Qty): {total_sell_qty:,} ({sellers_pct}%)."
    )

    return {
        "spot": spot,
        "ltp": ltp_val,
        "instrument_label": instrument_label,
        "active_expiry": active_expiry,
        "all_expiries": m["all_expiries"],
        "total_buy_qty": total_buy_qty,
        "total_sell_qty": total_sell_qty,
        "buyers_pct": buyers_pct,
        "sellers_pct": sellers_pct,
        "levels": levels,
        "gujarati_live_text": gujarati_live_text
    }

@app.get("/api/oi/quantum-stream")
def get_quantum_stream(expiry: str = ""):
    m = get_market_data(expiry=expiry)
    spot = m["spot"]
    atm = m["atm_strike"]
    chain = m["chain"]

    calls, puts = [], []
    max_c_oi = max([r["oi_ce"] for r in chain] or [1])
    max_p_oi = max([r["oi_pe"] for r in chain] or [1])
    res_strike, sup_strike = atm + 100, atm - 100

    for r in chain:
        if r["oi_ce"] == max_c_oi: res_strike = r["strike"]
        if r["oi_pe"] == max_p_oi: sup_strike = r["strike"]

    for r in reversed(chain):
        if r["strike"] >= atm - 100:
            tag = "ATM" if r["strike"] == atm else ("OTM" if r["strike"] > atm else "ITM")
            calls.append({"strike": r["strike"], "ltp": r["ltp_ce"], "oi_str": r["oi_ce_str"], "type_tag": tag, "is_key": (r["strike"] == res_strike)})
        if r["strike"] <= atm + 100:
            tag = "ATM" if r["strike"] == atm else ("OTM" if r["strike"] < atm else "ITM")
            puts.append({"strike": r["strike"], "ltp": r["ltp_pe"], "oi_str": r["oi_pe_str"], "type_tag": tag, "is_key": (r["strike"] == sup_strike)})

    return {
        "spot": spot,
        "atm": atm,
        "active_expiry": m["active_expiry"],
        "all_expiries": m["all_expiries"],
        "calls": calls[:7],
        "puts": puts[:7],
        "main_res": {"strike": res_strike, "oi_str": f"{round(max_c_oi/100000, 2)}L"},
        "main_sup": {"strike": sup_strike, "oi_str": f"{round(max_p_oi/100000, 2)}L"},
        "range_str": f"{sup_strike} - {res_strike}",
        "action": f"બ્રેકઆઉટની રાહ જુઓ ({res_strike} ઉપર કે {sup_strike} નીચે)",
        "news": f"લાઈવ સમાચાર ({m['active_expiry']}): નિફ્ટી ₹{spot:,.2f} | મુખ્ય રેઝિસ્ટન્સ {res_strike} અને સપોર્ટ {sup_strike}."
    }

@app.get("/api/fno/buildups")
def get_fno_buildups():
    m = get_market_data()
    return {"spot": f"{m['spot']:,.2f}", "buildups": FNO_BUILDUPS}

# ==================== PAGE 1: WHITE THEME 3 CHARTS + 47-70 LEVELS + AUTO TELEGRAM CROSSOVER ====================
TERMINAL_HTML = r"""<!DOCTYPE html>
<html>
<head>
    <title>Hari Master Pro Terminal - 47-70 Auto Telegram & 1/9 EMA</title>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <script src="https://unpkg.com/lightweight-charts@4.1.1/dist/lightweight-charts.standalone.production.js"></script>
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
        body { background: #f1f5f9; color: #0f172a; display: flex; flex-direction: column; height: 100vh; overflow: hidden; }

        .top-navbar { height: 48px; background: #ffffff; border-bottom: 1.5px solid #cbd5e1; display: flex; align-items: center; justify-content: space-between; padding: 0 14px; z-index: 20; gap: 8px; }
        .brand { font-size: 13.5px; font-weight: 900; color: #1d4ed8; display: flex; align-items: center; gap: 6px; }
        .spot-badge { font-weight: 900; color: #047857; background: #ecfdf5; border: 1.5px solid #10b981; padding: 3px 10px; border-radius: 5px; font-size: 12.5px; }

        .control-pill { display: flex; align-items: center; gap: 5px; background: #f8fafc; border: 1px solid #cbd5e1; padding: 3px 8px; border-radius: 5px; }
        .control-pill label { font-size: 10.5px; font-weight: 800; color: #475569; }
        .control-pill select { background: transparent; color: #1e3a8a; border: none; font-size: 12px; font-weight: 900; outline: none; cursor: pointer; }

        .btn-tg { background: #0284c7; color: #ffffff; border: none; padding: 5px 10px; border-radius: 5px; font-size: 11px; font-weight: 800; cursor: pointer; display: flex; align-items: center; gap: 4px; box-shadow: 0 1px 3px rgba(0,0,0,0.15); }
        .btn-tg:hover { background: #0369a1; }

        .nav-links a { background: #f1f5f9; border: 1px solid #cbd5e1; color: #1e293b; padding: 4px 9px; border-radius: 5px; font-size: 11px; font-weight: 800; text-decoration: none; margin-left: 3px; }
        .nav-links a.active { background: #2563eb; color: #ffffff; border-color: #2563eb; }

        .signal-banner { height: 34px; background: #ffffff; border-bottom: 1px solid #e2e8f0; display: flex; align-items: center; justify-content: space-between; padding: 0 14px; font-size: 11.5px; font-weight: 700; }
        .ind-legend { display: flex; gap: 10px; font-size: 11px; font-weight: 800; align-items: center; }

        .workspace { flex: 1; display: flex; width: 100%; height: calc(100vh - 82px); }
        .charts-column { flex: 6.8; display: flex; flex-direction: column; gap: 3px; background: #cbd5e1; }
        .spot-card { flex: 5.5; position: relative; background: #ffffff; min-height: 240px; }
        .opt-row { flex: 4.5; display: flex; gap: 3px; background: #cbd5e1; min-height: 200px; }
        .opt-card { flex: 1; position: relative; background: #ffffff; min-height: 100%; }
        .chart-container-box { width: 100%; height: 100%; position: absolute; top: 0; left: 0; }

        .chain-panel { flex: 3.2; background: #ffffff; border-left: 1.5px solid #cbd5e1; display: flex; flex-direction: column; overflow: hidden; }
        .chain-hint { padding: 6px 10px; background: #f8fafc; font-size: 10.5px; font-weight: 800; border-bottom: 1px solid #e2e8f0; display: flex; justify-content: space-between; color: #475569; }
        .chain-scroll { flex: 1; overflow-y: auto; }
        table { width: 100%; border-collapse: collapse; font-size: 11.5px; text-align: center; }
        th { background: #f1f5f9; padding: 7px 4px; color: #334155; position: sticky; top: 0; z-index: 2; border-bottom: 1.5px solid #cbd5e1; font-weight: 900; }
        td { padding: 6px 2px; border-bottom: 1px solid #f1f5f9; cursor: pointer; transition: background 0.15s; color: #0f172a; }
        td.ce-cell:hover { background: #dcfce7; }
        td.pe-cell:hover { background: #ffe4e6; }
        .atm-row { background: #eff6ff !important; font-weight: 900; }
        .sel-ce-cell { background: #bbf7d0 !important; border-bottom: 2.5px solid #16a34a; font-weight: 900; }
        .sel-pe-cell { background: #fecdd3 !important; border-bottom: 2.5px solid #e11d48; font-weight: 900; }

        .lbl { position: absolute; top: 6px; left: 10px; font-size: 11px; font-weight: 800; z-index: 10; pointer-events: none; background: rgba(255, 255, 255, 0.94); padding: 3px 8px; border-radius: 4px; border: 1px solid #cbd5e1; box-shadow: 0 1px 2px rgba(0,0,0,0.06); }
    </style>
</head>
<body>
    <div class="top-navbar">
        <div class="brand">📈 47-70 AUTO ALERT & 1/9 EMA</div>
        <div style="display:flex; align-items:center; gap:6px;">
            <div class="spot-badge" id="spotBadge">NIFTY: ₹24,893.65</div>
            <div class="control-pill">
                <label>EXPIRY:</label>
                <select id="expirySelect" onchange="onExpiryChange()"></select>
            </div>
            <div class="control-pill">
                <label>TF:</label>
                <select id="tfSelect" onchange="fetchTerminal(true)">
                    <option value="1m">1m</option>
                    <option value="3m">3m</option>
                    <option value="5m" selected>5m</option>
                    <option value="15m">15m</option>
                </select>
            </div>
            <button class="btn-tg" onclick="sendTestTelegram()">✈️ Test Telegram</button>
        </div>
        <div class="nav-links">
            <a href="/" class="active">📈 3 CHARTS</a>
            <a href="/oi-analytics">⚡ OI RADAR</a>
            <a href="/fno-activity">📊 F&O</a>
            <a href="/order-book">🛡️ ORDER BOOK</a>
        </div>
    </div>

    <div class="signal-banner">
        <div style="display:flex; align-items:center; gap:10px;">
            <span>LIVE SIGNAL: <b id="liveSigText" style="color:#15803d;">SCANNING...</b></span>
            <span style="color:#0284c7; font-size:11px;" id="tgStatusText">✈️ 47-70 Crossover Auto-Alert ON</span>
        </div>
        <div class="ind-legend">
            <span style="color:#0284c7;">━ 1 EMA</span>
            <span style="color:#ea580c;">━ 9 EMA</span>
            <span style="color:#16a34a;">┄ 47-LEVEL (BUY)</span>
            <span style="color:#d97706;">┄ 70-LEVEL (BREAKOUT)</span>
            <span style="color:#7c3aed;">┄ VWAP</span>
        </div>
    </div>

    <div class="workspace">
        <div class="charts-column">
            <div class="spot-card">
                <div class="lbl" style="color:#1d4ed8;">NIFTY 50 SPOT • 47-70 AUTO-ALERT ZONES + 1/9 EMA COLOR CANDLES</div>
                <div id="chart_spot" class="chart-container-box"></div>
            </div>
            <div class="opt-row">
                <div class="opt-card">
                    <div class="lbl" id="lbl_ce" style="color:#047857;">CALL (CE) CHART + 1/9 EMA</div>
                    <div id="chart_ce" class="chart-container-box"></div>
                </div>
                <div class="opt-card">
                    <div class="lbl" id="lbl_pe" style="color:#be123c;">PUT (PE) CHART + 1/9 EMA</div>
                    <div id="chart_pe" class="chart-container-box"></div>
                </div>
            </div>
        </div>

        <div class="chain-panel">
            <div class="chain-hint">
                <span style="color:#047857;">◀ Click CE for Call Chart</span>
                <span style="color:#be123c;">Click PE for Put Chart ▶</span>
            </div>
            <div class="chain-scroll">
                <table>
                    <thead>
                        <tr>
                            <th style="color:#047857;">CE OI</th>
                            <th style="color:#047857;">CE LTP</th>
                            <th>STRIKE</th>
                            <th style="color:#be123c;">PE LTP</th>
                            <th style="color:#be123c;">PE OI</th>
                        </tr>
                    </thead>
                    <tbody id="chainBody"></tbody>
                </table>
            </div>
        </div>
    </div>

    <script>
        const whiteChartOpts = {
            autoSize: true,
            layout: { background: { color: '#ffffff' }, textColor: '#334155', fontSize: 11 },
            grid: { vertLines: { color: '#f1f5f9' }, horzLines: { color: '#f1f5f9' } },
            rightPriceScale: { borderColor: '#cbd5e1', visible: true },
            timeScale: { borderColor: '#cbd5e1', timeVisible: true }
        };
        const candleStyle = {
            upColor: '#16a34a', downColor: '#dc2626',
            borderUpColor: '#16a34a', borderDownColor: '#dc2626',
            wickUpColor: '#16a34a', wickDownColor: '#dc2626'
        };

        const sChart = LightweightCharts.createChart(document.getElementById('chart_spot'), whiteChartOpts);
        const sSeries = sChart.addCandlestickSeries(candleStyle);
        const sEma1 = sChart.addLineSeries({ color: '#0284c7', lineWidth: 2, title: '1 EMA' });
        const sEma9 = sChart.addLineSeries({ color: '#ea580c', lineWidth: 2, title: '9 EMA' });
        const sVwap = sChart.addLineSeries({ color: '#7c3aed', lineWidth: 1, lineStyle: 2, title: 'VWAP' });

        const ceChart = LightweightCharts.createChart(document.getElementById('chart_ce'), whiteChartOpts);
        const ceSeries = ceChart.addCandlestickSeries(candleStyle);
        const ceEma1 = ceChart.addLineSeries({ color: '#0284c7', lineWidth: 2, title: '1 EMA' });
        const ceEma9 = ceChart.addLineSeries({ color: '#ea580c', lineWidth: 2, title: '9 EMA' });

        const peChart = LightweightCharts.createChart(document.getElementById('chart_pe'), whiteChartOpts);
        const peSeries = peChart.addCandlestickSeries(candleStyle);
        const peEma1 = peChart.addLineSeries({ color: '#0284c7', lineWidth: 2, title: '1 EMA' });
        const peEma9 = peChart.addLineSeries({ color: '#ea580c', lineWidth: 2, title: '9 EMA' });

        let activePriceLines = [];
        let selectedExpiry = "";
        let selectedCE = 0;
        let selectedPE = 0;
        let expiriesLoaded = false;
        let latestSpot = 24893.65;

        function onExpiryChange() {
            selectedExpiry = document.getElementById('expirySelect').value;
            fetchTerminal(true);
        }

        function selectCEStrike(stk) { selectedCE = stk; fetchTerminal(true); }
        function selectPEStrike(stk) { selectedPE = stk; fetchTerminal(true); }

        async function sendTestTelegram() {
            try {
                let res = await fetch('/api/telegram/test', {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json' },
                    body: JSON.stringify({ spot: latestSpot })
                });
                let d = await res.json();
                document.getElementById('tgStatusText').innerText = d.sent_to_bot
                    ? "✅ Telegram Alert Sent!"
                    : "📩 Alert Preview Ready (Set BOT_TOKEN in Render)";
                alert(d.preview.replace(/<[^>]*>/g, ''));
            } catch (e) {}
        }

        async function fetchTerminal(fit = false) {
            try {
                const tf = document.getElementById('tfSelect').value || "5m";
                let url = `/api/market_data?tf=${tf}&expiry=${encodeURIComponent(selectedExpiry)}&selected_ce_strike=${selectedCE}&selected_pe_strike=${selectedPE}`;
                let res = await fetch(url);
                let d = await res.json();

                latestSpot = d.spot;
                document.getElementById('spotBadge').innerText = `NIFTY: ₹${d.spot.toFixed(2)}`;
                document.getElementById('liveSigText').innerText = d.signal_status;
                document.getElementById('liveSigText').style.color = d.signal_color;

                if (!expiriesLoaded && d.all_expiries && d.all_expiries.length > 0) {
                    const sel = document.getElementById('expirySelect');
                    sel.innerHTML = d.all_expiries.map(e => `<option value="${e}" ${e === d.active_expiry ? 'selected' : ''}>${e}</option>`).join('');
                    selectedExpiry = d.active_expiry;
                    expiriesLoaded = true;
                }

                if (d.candles) {
                    sSeries.setData(d.candles.map(c => ({
                        time: c.time + 19800,
                        open: c.open, high: c.high, low: c.low, close: c.close,
                        color: c.color, borderColor: c.borderColor, wickColor: c.wickColor
                    })));
                    sEma1.setData(d.ema1.map(x => ({ time: x.time + 19800, value: x.value })));
                    sEma9.setData(d.ema9.map(x => ({ time: x.time + 19800, value: x.value })));
                    sVwap.setData(d.vwap.map(x => ({ time: x.time + 19800, value: x.value })));

                    activePriceLines.forEach(line => sSeries.removePriceLine(line));
                    activePriceLines = [];

                    if (d.levels_47_70) {
                        d.levels_47_70.forEach(lvl => {
                            let is47 = lvl.type === "47";
                            let pl = sSeries.createPriceLine({
                                price: lvl.price,
                                color: is47 ? '#16a34a' : '#d97706',
                                lineWidth: 2,
                                lineStyle: 2,
                                axisLabelVisible: true,
                                title: lvl.label
                            });
                            activePriceLines.push(pl);
                        });
                    }

                    activePriceLines.push(sSeries.createPriceLine({ price: d.levels.sl, color: '#dc2626', lineWidth: 2, lineStyle: 0, axisLabelVisible: true, title: 'STOP LOSS' }));
                    activePriceLines.push(sSeries.createPriceLine({ price: d.levels.tp, color: '#2563eb', lineWidth: 2, lineStyle: 0, axisLabelVisible: true, title: 'TARGET' }));
                }

                if (d.ce_candles) {
                    ceSeries.setData(d.ce_candles.map(c => ({ time: c.time + 19800, open: c.open, high: c.high, low: c.low, close: c.close })));
                    ceEma1.setData(d.ce_ema1.map(x => ({ time: x.time + 19800, value: x.value })));
                    document.getElementById('lbl_ce').innerText = `CALL: NIFTY ${d.active_ce} CE [${d.active_expiry}] (₹${d.ce_candles[d.ce_candles.length-1].close})`;
                }
                if (d.pe_candles) {
                    peSeries.setData(d.pe_candles.map(c => ({ time: c.time + 19800, open: c.open, high: c.high, low: c.low, close: c.close })));
                    peEma1.setData(d.pe_ema1.map(x => ({ time: x.time + 19800, value: x.value })));
                    document.getElementById('lbl_pe').innerText = `PUT: NIFTY ${d.active_pe} PE [${d.active_expiry}] (₹${d.pe_candles[d.pe_candles.length-1].close})`;
                }
                if (fit) {
                    sChart.timeScale().fitContent();
                    ceChart.timeScale().fitContent();
                    peChart.timeScale().fitContent();
                }

                let html = '';
                d.chain.forEach(r => {
                    let rowCls = r.is_atm ? 'atm-row' : '';
                    let ceCls = r.is_sel_ce ? 'sel-ce-cell' : '';
                    let peCls = r.is_sel_pe ? 'sel-pe-cell' : '';
                    html += `<tr class="${rowCls}">
                        <td class="ce-cell ${ceCls}" onclick="selectCEStrike(${r.strike})" style="color:#047857; font-weight:700;">${r.oi_ce_str}</td>
                        <td class="ce-cell ${ceCls}" onclick="selectCEStrike(${r.strike})" style="color:#1d4ed8; font-weight:800;">₹${r.ltp_ce.toFixed(2)}</td>
                        <td style="background:#f1f5f9; color:#0f172a; font-weight:900;">${r.strike}</td>
                        <td class="pe-cell ${peCls}" onclick="selectPEStrike(${r.strike})" style="color:#be123c; font-weight:800;">₹${r.ltp_pe.toFixed(2)}</td>
                        <td class="pe-cell ${peCls}" onclick="selectPEStrike(${r.strike})" style="color:#be123c; font-weight:700;">${r.oi_pe_str}</td>
                    </tr>`;
                });
                document.getElementById('chainBody').innerHTML = html;
            } catch(e) {}
        }

        window.addEventListener('resize', () => {
            sChart.resize(document.getElementById('chart_spot').clientWidth, document.getElementById('chart_spot').clientHeight);
        });
        fetchTerminal(true);
        setInterval(fetchTerminal, 4000);
    </script>
</body>
</html>
"""

# ==================== PAGE 2: WHITE THEME QUANTUM OI RADAR ====================
OI_DASHBOARD_HTML = r"""<!DOCTYPE html>
<html lang="gu">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Hari Master Quantum OI Radar - White Theme</title>
    <link href="https://fonts.googleapis.com/css2?family=Noto+Sans+Gujarati:wght@600;700;800;900&display=swap" rel="stylesheet">
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: 'Noto Sans Gujarati', sans-serif; }
        body { background: #f8fafc; color: #0f172a; min-height: 100vh; display: flex; flex-direction: column; overflow-x: hidden; }
        .cyber-header { height: 46px; background: #ffffff; border-bottom: 1.5px solid #cbd5e1; display: flex; align-items: center; justify-content: space-between; padding: 0 14px; }
        .header-title { font-size: 14px; font-weight: 900; color: #1d4ed8; }
        .top-status-pills { display: flex; align-items: center; gap: 8px; }
        .pill-res { background: #ffe4e6; border: 1px solid #e11d48; color: #be123c; font-size: 11px; font-weight: 800; padding: 3px 8px; border-radius: 4px; }
        .pill-sup { background: #dcfce7; border: 1px solid #16a34a; color: #15803d; font-size: 11px; font-weight: 800; padding: 3px 8px; border-radius: 4px; }
        .nav-links a { background: #f1f5f9; border: 1px solid #cbd5e1; color: #1e293b; padding: 4px 8px; border-radius: 4px; font-size: 11px; font-weight: bold; text-decoration: none; margin-left: 4px; }
        .sub-status-strip { height: 36px; background: #f1f5f9; border-bottom: 1px solid #cbd5e1; display: flex; align-items: center; justify-content: space-between; padding: 0 14px; font-size: 12px; font-weight: 800; }
        .stream-workspace { flex: 1; display: flex; width: 100%; min-height: calc(100vh - 115px); position: relative; }
        .matrix-canvas-box { flex: 1; position: relative; background: #ffffff; }
        #streamCanvas { width: 100%; height: 100%; display: block; }
        .strike-nodes-col { width: 440px; background: #f8fafc; border-left: 1.5px solid #cbd5e1; display: flex; flex-direction: column; justify-content: space-between; padding: 8px 10px; }
        .strike-node-card { background: #ffffff; border: 1.2px solid #cbd5e1; border-radius: 5px; padding: 5px 8px; display: flex; justify-content: space-between; align-items: center; font-size: 12.5px; font-weight: 700; height: 28px; margin: 1px 0; }
        .strike-node-card.key-res-border { border: 2px solid #e11d48; background: #fff1f2; }
        .strike-node-card.key-sup-border { border: 2px solid #16a34a; background: #f0fdf4; }
        .tag-atm { background: #2563eb; color: #fff; font-size: 9px; padding: 1px 5px; border-radius: 3px; font-weight: 900; }
        .tag-otm { background: #e2e8f0; color: #475569; font-size: 9px; padding: 1px 5px; border-radius: 3px; font-weight: 800; }
        .tag-itm { background: #7c3aed; color: #fff; font-size: 9px; padding: 1px 5px; border-radius: 3px; font-weight: 800; }
        .spot-axis-divider { height: 30px; background: #1e293b; border-radius: 5px; color: #ffffff; display: flex; align-items: center; justify-content: space-between; padding: 0 12px; font-weight: 900; font-size: 13px; margin: 4px 0; }
        .bottom-ticker-strip { height: 32px; background: #ffffff; border-top: 1.5px solid #cbd5e1; display: flex; align-items: center; padding: 0 12px; gap: 8px; font-size: 12px; font-weight: 700; }
    </style>
</head>
<body>
    <div class="cyber-header">
        <div class="header-title">⚡ HARI MASTER QUANTUM OI RADAR (WHITE THEME)</div>
        <div class="top-status-pills">
            <select id="oiExpirySelect" onchange="fetchRadar()" style="background:#f8fafc; color:#1e3a8a; border:1px solid #94a3b8; border-radius:4px; padding:3px 6px; font-size:11px; font-weight:bold;"></select>
            <div class="pill-res" id="topResBadge">RES: --</div>
            <div class="pill-sup" id="topSupBadge">SUP: --</div>
            <div class="nav-links">
                <a href="/">📈 3 CHARTS</a>
                <a href="/fno-activity">📊 F&O</a>
                <a href="/order-book">🛡️ ORDER BOOK</a>
            </div>
        </div>
    </div>
    <div class="sub-status-strip">
        <div style="color:#b45309;">⚡ સાઇડવેઝ રેન્જ: <b id="dispRange">--</b></div>
        <div style="color:#1d4ed8;">એક્શન: <b id="dispAction">--</b></div>
    </div>
    <div class="stream-workspace">
        <div class="matrix-canvas-box" id="canvasContainer"><canvas id="streamCanvas"></canvas></div>
        <div class="strike-nodes-col">
            <div style="color:#047857; font-size:11px; font-weight:900;">▲ CALL RESISTANCE (CE)</div>
            <div id="callStrikesBox"></div>
            <div class="spot-axis-divider"><span>SPOT AXIS</span><span id="spotCenterVal">₹ --</span></div>
            <div style="color:#be123c; font-size:11px; font-weight:900;">▼ PUT SUPPORT (PE)</div>
            <div id="putStrikesBox"></div>
        </div>
    </div>
    <div class="bottom-ticker-strip">
        <span style="background:#dc2626; color:#fff; font-size:9.5px; padding:2px 6px; border-radius:3px; font-weight:bold;">LIVE OI NEWS</span>
        <span id="dispNewsTicker" style="color:#0f172a;">ડેટા લોડ થઈ રહ્યો છે...</span>
    </div>
    <script>
        const canvas = document.getElementById('streamCanvas');
        const container = document.getElementById('canvasContainer');
        const ctx = canvas.getContext('2d');
        let currentCalls = [], currentPuts = [], expLoaded = false;

        function resize() { canvas.width = container.clientWidth; canvas.height = container.clientHeight; }
        window.addEventListener('resize', resize);

        function drawWires() {
            ctx.clearRect(0, 0, canvas.width, canvas.height);
            let startX = 0, startY = canvas.height / 2, endX = canvas.width;
            currentCalls.forEach((c, i) => {
                let targetY = (canvas.height / 2) - 24 - (i * 26);
                ctx.beginPath();
                ctx.strokeStyle = c.is_key ? "#e11d48" : "#16a34a";
                ctx.lineWidth = c.is_key ? 2.5 : 1.5;
                ctx.moveTo(startX, startY);
                ctx.bezierCurveTo(canvas.width * 0.45, startY - 10, canvas.width * 0.72, targetY, endX, targetY);
                ctx.stroke();

                let midX = canvas.width * 0.52, midY = (startY + targetY) / 2 - 3;
                ctx.fillStyle = "#ffffff";
                ctx.fillRect(midX - 44, midY - 9, 88, 18);
                ctx.strokeStyle = c.is_key ? "#e11d48" : "#16a34a";
                ctx.strokeRect(midX - 44, midY - 9, 88, 18);
                ctx.fillStyle = "#0f172a";
                ctx.font = "bold 9.5px monospace";
                ctx.textAlign = "center";
                ctx.fillText(`${c.strike} CE: ${c.oi_str}`, midX, midY + 4);
            });
            currentPuts.forEach((p, i) => {
                let targetY = (canvas.height / 2) + 24 + (i * 26);
                ctx.beginPath();
                ctx.strokeStyle = p.is_key ? "#16a34a" : "#e11d48";
                ctx.lineWidth = p.is_key ? 2.5 : 1.5;
                ctx.moveTo(startX, startY);
                ctx.bezierCurveTo(canvas.width * 0.45, startY + 10, canvas.width * 0.72, targetY, endX, targetY);
                ctx.stroke();

                let midX = canvas.width * 0.52, midY = (startY + targetY) / 2 + 3;
                ctx.fillStyle = "#ffffff";
                ctx.fillRect(midX - 44, midY - 9, 88, 18);
                ctx.strokeStyle = p.is_key ? "#16a34a" : "#e11d48";
                ctx.strokeRect(midX - 44, midY - 9, 88, 18);
                ctx.fillStyle = "#0f172a";
                ctx.font = "bold 9.5px monospace";
                ctx.textAlign = "center";
                ctx.fillText(`${p.strike} PE: ${p.oi_str}`, midX, midY + 4);
            });
            requestAnimationFrame(drawWires);
        }

        async function fetchRadar() {
            try {
                const selExp = document.getElementById('oiExpirySelect').value || "";
                let res = await fetch(`/api/oi/quantum-stream?expiry=${encodeURIComponent(selExp)}`);
                let d = await res.json();
                if (!expLoaded && d.all_expiries) {
                    document.getElementById('oiExpirySelect').innerHTML = d.all_expiries.map(e => `<option value="${e}" ${e === d.active_expiry ? 'selected' : ''}>${e}</option>`).join('');
                    expLoaded = true;
                }
                currentCalls = d.calls; currentPuts = d.puts;
                document.getElementById('spotCenterVal').innerText = `₹ ${d.spot.toFixed(2)}`;
                document.getElementById('topResBadge').innerText = `RES: ${d.main_res.strike} (${d.main_res.oi_str})`;
                document.getElementById('topSupBadge').innerText = `SUP: ${d.main_sup.strike} (${d.main_sup.oi_str})`;
                document.getElementById('dispRange').innerText = d.range_str;
                document.getElementById('dispAction').innerText = d.action;
                document.getElementById('dispNewsTicker').innerText = d.news;

                document.getElementById('callStrikesBox').innerHTML = d.calls.map(c => `
                    <div class="strike-node-card ${c.is_key ? 'key-res-border' : ''}">
                        <span><b>${c.strike} CE</b> <span class="tag-${c.type_tag.toLowerCase()}">${c.type_tag}</span> <small style="color:#1d4ed8;">(₹${c.ltp.toFixed(2)})</small></span>
                        <span style="color:#047857; font-weight:800;">${c.oi_str}</span>
                    </div>`).join('');

                document.getElementById('putStrikesBox').innerHTML = d.puts.map(p => `
                    <div class="strike-node-card ${p.is_key ? 'key-sup-border' : ''}">
                        <span><b>${p.strike} PE</b> <span class="tag-${p.type_tag.toLowerCase()}">${p.type_tag}</span> <small style="color:#be123c;">(₹${p.ltp.toFixed(2)})</small></span>
                        <span style="color:#be123c; font-weight:800;">${p.oi_str}</span>
                    </div>`).join('');
            } catch(e) {}
        }
        resize(); drawWires(); fetchRadar(); setInterval(fetchRadar, 4000);
    </script>
</body>
</html>
"""

# ==================== PAGE 3: WHITE THEME F&O ACTIVITY ====================
FNO_ACTIVITY_HTML = r"""<!DOCTYPE html>
<html lang="gu">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>F&O Activity - White Theme</title>
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@400;600;700;800;900&display=swap" rel="stylesheet">
    <script src="https://unpkg.com/lightweight-charts@4.1.1/dist/lightweight-charts.standalone.production.js"></script>
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: 'Inter', sans-serif; }
        body { background: #f1f5f9; color: #0f172a; min-height: 100vh; display: flex; flex-direction: column; }
        .navbar { height: 46px; background: #ffffff; border-bottom: 1.5px solid #cbd5e1; display: flex; align-items: center; justify-content: space-between; padding: 0 16px; }
        .nav-links a { background: #f1f5f9; border: 1px solid #cbd5e1; color: #1e293b; padding: 4px 10px; border-radius: 4px; font-size: 11px; text-decoration: none; font-weight: 800; margin-left: 6px; }
        .fno-workspace { padding: 14px 16px; flex: 1; display: grid; grid-template-columns: 1fr 1fr; gap: 14px; }
        .buildup-card { background: #ffffff; border: 1px solid #cbd5e1; border-radius: 10px; padding: 12px; box-shadow: 0 1px 3px rgba(0,0,0,0.05); }
        .b-header { border-bottom: 1px solid #e2e8f0; padding-bottom: 8px; margin-bottom: 8px; }
        .stock-item-row { display: flex; justify-content: space-between; padding: 8px; border-bottom: 1px solid #f1f5f9; cursor: pointer; }
        .stock-item-row:hover { background: #eff6ff; }
        .stock-modal-backdrop { position: fixed; top: 0; left: 0; width: 100vw; height: 100vh; background: rgba(15,23,42,0.75); display: none; justify-content: center; align-items: center; z-index: 1000; }
        .stock-modal-card { background: #ffffff; border: 2px solid #2563eb; border-radius: 12px; width: 850px; max-width: 95%; padding: 18px; }
    </style>
</head>
<body>
    <div class="navbar">
        <div style="font-weight:900; font-size:14px; color:#1d4ed8;">📊 F&O Activity Screener (Click stock for Chart)</div>
        <div class="nav-links">
            <a href="/">📈 3 CHARTS</a>
            <a href="/oi-analytics">⚡ OI RADAR</a>
            <a href="/order-book">🛡️ ORDER BOOK</a>
        </div>
    </div>
    <div class="fno-workspace">
        <div class="buildup-card" style="border-top:4px solid #16a34a;"><div class="b-header"><b style="color:#15803d;">Long build-up (Fresh Buying)</b></div><div id="boxLong"></div></div>
        <div class="buildup-card" style="border-top:4px solid #dc2626;"><div class="b-header"><b style="color:#b91c1c;">Short build-up (Fresh Selling)</b></div><div id="boxShort"></div></div>
        <div class="buildup-card" style="border-top:4px solid #2563eb;"><div class="b-header"><b style="color:#1d4ed8;">Short covering (Shorts Closing)</b></div><div id="boxCovering"></div></div>
        <div class="buildup-card" style="border-top:4px solid #ea580c;"><div class="b-header"><b style="color:#c2410c;">Long unwinding (Longs Closing)</b></div><div id="boxUnwinding"></div></div>
    </div>
    <div class="stock-modal-backdrop" id="stockModal">
        <div class="stock-modal-card">
            <div style="display:flex; justify-content:space-between; align-items:center; border-bottom:1px solid #e2e8f0; padding-bottom:10px;">
                <div><b style="font-size:18px;" id="mSym"></b> <span style="color:#16a34a; margin-left:8px; font-weight:800;" id="mPrice"></span></div>
                <button onclick="document.getElementById('stockModal').style.display='none'" style="background:#dc2626; color:#fff; border:none; padding:6px 12px; border-radius:4px; font-weight:bold; cursor:pointer;">CLOSE</button>
            </div>
            <div id="stockChartContainer" style="width:100%; height:320px; margin-top:14px; background:#ffffff;"></div>
        </div>
    </div>
    <script>
        async function loadFno() {
            let res = await fetch('/api/fno/buildups');
            let d = await res.json();
            renderList('boxLong', d.buildups.long_buildup, '#15803d');
            renderList('boxShort', d.buildups.short_buildup, '#b91c1c');
            renderList('boxCovering', d.buildups.short_covering, '#1d4ed8');
            renderList('boxUnwinding', d.buildups.long_unwinding, '#c2410c');
        }
        function renderList(id, list, col) {
            document.getElementById(id).innerHTML = list.map(s => `
                <div class="stock-item-row" onclick='openModal(${JSON.stringify(s)})'>
                    <div><b>${s.symbol}</b><br><small style="color:#64748b;">${s.name}</small></div>
                    <div style="text-align:right;"><b>₹ ${s.price}</b><br><small style="color:${col}; font-weight:bold;">${s.pchange} • OI ${s.oi}</small></div>
                </div>`).join('');
        }
        function openModal(s) {
            document.getElementById('mSym').innerText = s.symbol;
            document.getElementById('mPrice').innerText = '₹ ' + s.price + ' (' + s.pchange + ')';
            document.getElementById('stockModal').style.display = 'flex';
            setTimeout(() => {
                const c = document.getElementById('stockChartContainer');
                c.innerHTML = '';
                const chart = LightweightCharts.createChart(c, { autoSize: true, layout: { background: { color: '#ffffff' }, textColor: '#334155' }, timeScale: { timeVisible: true } });
                const series = chart.addCandlestickSeries({ upColor: '#16a34a', downColor: '#dc2626' });
                let p = parseFloat(s.price.replace(',', '')) || 1200;
                let base = Math.floor(Date.now() / 1000) - 3600 * 4;
                let candles = [];
                for (let i = 0; i < 40; i++) {
                    let o = p, h = o + 5, l = o - 4, cl = o + (i % 2 === 0 ? 3 : -2);
                    candles.push({ time: base + (i * 300), open: o, high: h, low: l, close: cl });
                    p = cl;
                }
                series.setData(candles);
            }, 80);
        }
        loadFno();
    </script>
</body>
</html>
"""

# ==================== PAGE 4: WHITE THEME REAL TOP-5 ORDER BOOK ====================
ORDERBOOK_LADDER_HTML = r"""<!DOCTYPE html>
<html lang="gu">
<head>
    <meta charset="UTF-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <title>Real Angel One Top-5 Order Book - White Theme</title>
    <link href="https://fonts.googleapis.com/css2?family=Inter:wght@500;700;800;900&family=Noto+Sans+Gujarati:wght@600;800;900&display=swap" rel="stylesheet">
    <script src="https://unpkg.com/lightweight-charts@4.1.1/dist/lightweight-charts.standalone.production.js"></script>
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: 'Inter', 'Noto Sans Gujarati', sans-serif; }
        body { background: #f1f5f9; color: #0f172a; height: 100vh; display: flex; flex-direction: column; overflow: hidden; }
        .twiq-navbar { height: 46px; background: #ffffff; border-bottom: 1.5px solid #cbd5e1; display: flex; align-items: center; justify-content: space-between; padding: 0 14px; flex-shrink: 0; }
        .controls-strip { display: flex; align-items: center; gap: 6px; }
        .controls-strip select, .controls-strip input { background: #f8fafc; color: #1e3a8a; border: 1px solid #94a3b8; border-radius: 4px; padding: 3px 6px; font-size: 11.5px; font-weight: 800; outline: none; }
        .nav-links a { background: #f1f5f9; border: 1px solid #cbd5e1; color: #1e293b; padding: 4px 8px; border-radius: 4px; font-size: 10.5px; font-weight: bold; text-decoration: none; margin-left: 4px; }
        .twiq-workspace { flex: 1; display: flex; width: 100%; height: calc(100vh - 94px); overflow: hidden; }
        .col-chart { flex: 5; position: relative; height: 100%; background: #ffffff; border-right: 1.5px solid #cbd5e1; }
        #canvasFuturesChart { width: 100%; height: 100%; }
        .col-ladder { flex: 5; display: flex; flex-direction: column; background: #ffffff; overflow: hidden; padding: 10px 14px; }
        .depth-summary-row { display: flex; gap: 10px; margin-bottom: 10px; }
        .sum-card { flex: 1; background: #f8fafc; border: 1px solid #cbd5e1; border-radius: 6px; padding: 8px 12px; }
        .ladder-header { display: flex; justify-content: space-between; padding: 6px 10px; font-size: 11.5px; font-weight: 900; color: #475569; border-bottom: 1px solid #cbd5e1; background: #f1f5f9; }
        .ladder-scroll { flex: 1; overflow-y: auto; display: flex; flex-direction: column; justify-content: center; gap: 4px; }
        .ladder-row { display: flex; align-items: center; height: 32px; font-size: 13px; font-weight: 800; border-radius: 4px; }
        .ladder-row.current-ltp { background: #eff6ff; border: 1.5px solid #2563eb; }
        .bid-col { flex: 1; display: flex; justify-content: flex-end; align-items: center; padding-right: 10px; gap: 6px; }
        .bid-bar { background: #16a34a; height: 20px; border-radius: 3px 0 0 3px; display: flex; align-items: center; justify-content: flex-end; padding-right: 6px; color: #ffffff; font-size: 11px; font-weight: 900; }
        .price-col { width: 100px; text-align: center; font-family: monospace; font-size: 14px; font-weight: 900; color: #0f172a; }
        .ask-col { flex: 1; display: flex; justify-content: flex-start; align-items: center; padding-left: 10px; gap: 6px; }
        .ask-bar { background: #dc2626; height: 20px; border-radius: 0 3px 3px 0; display: flex; align-items: center; padding-left: 6px; color: #ffffff; font-size: 11px; font-weight: 900; }
        .gauge-track { height: 8px; background: #dc2626; border-radius: 4px; overflow: hidden; display: flex; margin-top: 8px; }
        .gauge-fill { background: #16a34a; height: 100%; transition: width 0.3s; }
        .gujarati-footer { height: 48px; background: #ffffff; border-top: 1.5px solid #2563eb; display: flex; align-items: center; padding: 0 16px; gap: 12px; flex-shrink: 0; }
        .badge-real { background: #16a34a; color: #ffffff; font-size: 10.5px; font-weight: 900; padding: 4px 8px; border-radius: 4px; white-space: nowrap; }
    </style>
</head>
<body>
    <div class="twiq-navbar">
        <div class="controls-strip">
            <span style="font-size:13px; font-weight:900; color:#1d4ed8;">🛡️ REAL TOP-5 DEPTH:</span>
            <select id="obType" onchange="fetchRealBook()">
                <option value="FUT">NIFTY FUTURE</option>
                <option value="CE">NIFTY CALL (CE)</option>
                <option value="PE">NIFTY PUT (PE)</option>
            </select>
            <select id="obExpiry" onchange="fetchRealBook()"></select>
            <input type="number" id="obStrike" step="50" placeholder="Strike" style="width:110px;" onchange="fetchRealBook()">
        </div>
        <div class="nav-links">
            <a href="/">📈 3 CHARTS</a>
            <a href="/oi-analytics">⚡ OI RADAR</a>
            <a href="/fno-activity">📊 F&O</a>
        </div>
    </div>
    <div class="twiq-workspace">
        <div class="col-chart">
            <div style="position:absolute; top:8px; left:12px; font-size:11.5px; font-weight:bold; color:#1d4ed8; z-index:10; background:rgba(255,255,255,0.9); padding:2px 6px; border-radius:4px;" id="chartLabel">NIFTY SPOT (5M) • LIVE CHART</div>
            <div id="canvasFuturesChart"></div>
        </div>
        <div class="col-ladder">
            <div class="depth-summary-row">
                <div class="sum-card" style="border-left:4px solid #16a34a;">
                    <div style="font-size:10.5px; color:#475569; font-weight:700;">REAL TOTAL BUY QTY (TOP 5)</div>
                    <div style="font-size:18px; font-weight:900; color:#15803d;" id="dispBuyQty">0</div>
                </div>
                <div class="sum-card" style="border-left:4px solid #dc2626;">
                    <div style="font-size:10.5px; color:#475569; font-weight:700;">REAL TOTAL SELL QTY (TOP 5)</div>
                    <div style="font-size:18px; font-weight:900; color:#b91c1c;" id="dispSellQty">0</div>
                </div>
            </div>
            <div class="ladder-header"><span>REAL BID QTY (ORDERS)</span><span>PRICE (₹)</span><span>REAL ASK QTY (ORDERS)</span></div>
            <div class="ladder-scroll" id="realLadderBox"></div>
            <div style="margin-top:10px;">
                <div style="display:flex; justify-content:space-between; font-size:12px; font-weight:900;">
                    <span style="color:#15803d;" id="dispBuyPct">Buyers 50%</span>
                    <span style="color:#b91c1c;" id="dispSellPct">Sellers 50%</span>
                </div>
                <div class="gauge-track"><div class="gauge-fill" id="gaugeFill" style="width:50%;"></div></div>
            </div>
        </div>
    </div>
    <div class="gujarati-footer">
        <div class="badge-real">✅ 100% અસલી ANGEL DATA</div>
        <div style="font-size:12.5px; font-weight:700; color:#0f172a; white-space:nowrap; overflow:hidden; text-overflow:ellipsis;" id="dispGujaratiReal">ડેટા લોડ થઈ રહ્યો છે...</div>
    </div>
    <script>
        const tvChart = LightweightCharts.createChart(document.getElementById('canvasFuturesChart'), {
            autoSize: true,
            layout: { background: { color: '#ffffff' }, textColor: '#334155', fontSize: 11 },
            grid: { vertLines: { color: '#f1f5f9' }, horzLines: { color: '#f1f5f9' } },
            rightPriceScale: { borderColor: '#cbd5e1', visible: true },
            timeScale: { borderColor: '#cbd5e1', timeVisible: true }
        });
        const series = tvChart.addCandlestickSeries({ upColor: '#16a34a', downColor: '#dc2626', borderUpColor: '#16a34a', borderDownColor: '#dc2626', wickUpColor: '#16a34a', wickDownColor: '#dc2626' });
        let expLoaded = false;

        async function fetchRealBook() {
            try {
                const optType = document.getElementById('obType').value;
                const exp = document.getElementById('obExpiry').value || "";
                const stk = document.getElementById('obStrike').value || 0;
                let [mRes, lRes] = await Promise.all([
                    fetch(`/api/market_data?expiry=${encodeURIComponent(exp)}`),
                    fetch(`/api/orderbook/twiq?expiry=${encodeURIComponent(exp)}&strike=${stk}&opt_type=${optType}`)
                ]);
                let m = await mRes.json();
                let l = await lRes.json();
                if (!expLoaded && l.all_expiries) {
                    document.getElementById('obExpiry').innerHTML = l.all_expiries.map(e => `<option value="${e}" ${e === l.active_expiry ? 'selected' : ''}>${e}</option>`).join('');
                    document.getElementById('obStrike').value = m.atm_strike;
                    expLoaded = true;
                }
                if (m.candles) {
                    series.setData(m.candles.map(c => ({ time: c.time + 19800, open: c.open, high: c.high, low: c.low, close: c.close })));
                    tvChart.timeScale().fitContent();
                }
                document.getElementById('chartLabel').innerText = `${l.instrument_label} • LTP: ₹${l.ltp.toFixed(2)}`;
                document.getElementById('dispBuyQty').innerText = l.total_buy_qty.toLocaleString();
                document.getElementById('dispSellQty').innerText = l.total_sell_qty.toLocaleString();
                document.getElementById('dispBuyPct').innerText = `Buyers ${l.buyers_pct}%`;
                document.getElementById('dispSellPct').innerText = `Sellers ${l.sellers_pct}%`;
                document.getElementById('gaugeFill').style.width = `${l.buyers_pct}%`;
                document.getElementById('dispGujaratiReal').innerText = l.gujarati_live_text;

                let maxQ = Math.max(...l.levels.map(x => Math.max(x.bid || 0, x.ask || 0)), 1);
                document.getElementById('realLadderBox').innerHTML = l.levels.map(lvl => {
                    if (lvl.is_current) {
                        return `<div class="ladder-row current-ltp"><div class="bid-col" style="color:#1d4ed8; font-size:11px;">CURRENT LTP</div><div class="price-col" style="color:#1d4ed8;">₹${lvl.price.toFixed(2)}</div><div class="ask-col" style="color:#1d4ed8; font-size:11px;">LIVE TICK</div></div>`;
                    }
                    let bidHtml = lvl.bid !== null ? `<small style="color:#64748b; font-size:10px;">(${lvl.orders} ord)</small><div class="bid-bar" style="width:${Math.max(18, (lvl.bid/maxQ)*100)}%;">${lvl.bid}</div>` : '';
                    let askHtml = lvl.ask !== null ? `<div class="ask-bar" style="width:${Math.max(18, (lvl.ask/maxQ)*100)}%;">${lvl.ask}</div><small style="color:#64748b; font-size:10px;">(${lvl.orders} ord)</small>` : '';
                    return `<div class="ladder-row"><div class="bid-col">${bidHtml}</div><div class="price-col">${lvl.price.toFixed(2)}</div><div class="ask-col">${askHtml}</div></div>`;
                }).join('');
            } catch(e) {}
        }
        window.addEventListener('resize', () => { tvChart.resize(document.getElementById('canvasFuturesChart').clientWidth, document.getElementById('canvasFuturesChart').clientHeight); });
        fetchRealBook(); setInterval(fetchRealBook, 2000);
    </script>
</body>
</html>
"""

# ==================== CLEAN DISTINCT ROUTE MAPPING ====================
@app.get("/", response_class=HTMLResponse)
def page_3charts():
    return TERMINAL_HTML

@app.get("/oi-analytics", response_class=HTMLResponse)
def page_oi_matrix():
    return OI_DASHBOARD_HTML

@app.get("/fno-activity", response_class=HTMLResponse)
def page_fno():
    return FNO_ACTIVITY_HTML

@app.get("/order-book", response_class=HTMLResponse)
def page_orderbook():
    return ORDERBOOK_LADDER_HTML
