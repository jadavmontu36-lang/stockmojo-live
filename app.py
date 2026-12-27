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

# Telegram Bot & Public Channel Settings
TELEGRAM_BOT_TOKEN = "9251921704:AAESyHJUQd4iXFNqmsMqqdfcrFGDO1mLQhM"
TELEGRAM_CHAT_ID = "@hariteam4770_bot"

smartApi = SmartConnect(API_KEY)
LAST_LOGIN_TIME = 0

def ensure_angel_login(force=False):
    global LAST_LOGIN_TIME
    now = time.time()
    if force or (now - LAST_LOGIN_TIME) > 14400:
        try:
            totp = pyotp.TOTP(TOTP_SECRET).now()
            data = smartApi.generateSession(CLIENT_CODE, PIN, totp)
            if data and data.get("status"):
                LAST_LOGIN_TIME = now
                print("✅ Angel One Session Active!")
        except Exception as e:
            print("❌ Angel One Login Error:", e)

ensure_angel_login(force=True)

TF_MAP = {
    "1m": "ONE_MINUTE",
    "3m": "THREE_MINUTE",
    "5m": "FIVE_MINUTE",
    "15m": "FIFTEEN_MINUTE",
    "1h": "ONE_HOUR"
}

BASE_DIR = os.path.dirname(os.path.abspath(__file__))
INSTRUMENT_CACHE = []

def load_nifty_instruments():
    global INSTRUMENT_CACHE
    try:
        url = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw_data = json.loads(resp.read().decode("utf-8"))
            INSTRUMENT_CACHE = [
                x for x in raw_data
                if str(x.get("exch_seg", "")).upper() == "NFO"
                and str(x.get("name", "")).upper() == "NIFTY"
                and str(x.get("instrumenttype", "")).upper() == "OPTIDX"
            ]
            print(f"✅ Loaded {len(INSTRUMENT_CACHE)} exact NFO NIFTY option contracts!")
            return
    except Exception as e:
        print("⚠️ Online Scrip Master Fetch Error:", e)

    json_path = os.path.join(BASE_DIR, "nfo_instruments.json")
    if os.path.exists(json_path):
        try:
            with open(json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
                INSTRUMENT_CACHE = [
                    x for x in data
                    if str(x.get("name", "")).upper() == "NIFTY"
                    and str(x.get("instrumenttype", "")).upper() == "OPTIDX"
                ]
        except Exception:
            pass

threading.Thread(target=load_nifty_instruments, daemon=True).start()

CACHE_STORE = {
    "market_data": None,
    "market_time": 0,
    "last_spot": 25855.45,
    "live_opt_cache": {},
    "oi_baseline": {},
    "oi_baseline_date": "",
    "spot_30d_candles": [],
    "spot_30d_time": 0,
    "opt_candle_cache": {}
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

# ==================== 3. EXACT ANGEL ONE NFO TOKEN & LIVE QUOTE FETCHERS ====================
def parse_expiry_date(e_str):
    if not e_str: return None
    s = str(e_str).strip().upper()
    for fmt in ["%d%b%Y", "%d%b%y", "%d-%b-%Y", "%Y-%m-%d"]:
        try: return datetime.datetime.strptime(s, fmt).date()
        except Exception: continue
    return None

def get_all_active_expiries():
    ist_today = get_current_ist_time().date()
    exp_map = {}
    for inst in INSTRUMENT_CACHE:
        dt = parse_expiry_date(inst.get("expiry"))
        if dt and dt >= ist_today:
            exp_map[dt.strftime("%d%b%Y").upper()] = dt
    sorted_exps = [k for k, _ in sorted(exp_map.items(), key=lambda x: x[1])]
    return sorted_exps if sorted_exps else ["29DEC2026", "05JAN2027", "12JAN2027"]

def get_tokens_by_expiry_and_strikes(selected_expiry, strikes):
    token_map = {}
    target_dt = parse_expiry_date(selected_expiry)
    strike_set = set(strikes)

    for inst in INSTRUMENT_CACHE:
        inst_dt = parse_expiry_date(inst.get("expiry"))
        if target_dt and inst_dt != target_dt:
            continue
        try:
            stk_raw = float(inst.get("strike", 0))
            stk = int(round(stk_raw / 100.0)) if stk_raw >= 100000 else int(round(stk_raw))
        except Exception:
            continue

        if stk in strike_set:
            tok = str(inst.get("token")).strip()
            sym = str(inst.get("symbol", "")).strip().upper()
            if stk not in token_map:
                token_map[stk] = {}
            if sym.endswith("CE"):
                token_map[stk]["CE"] = {"token": tok, "symbol": sym}
            elif sym.endswith("PE"):
                token_map[stk]["PE"] = {"token": tok, "symbol": sym}
    return token_map

def fetch_live_nfo_quotes(token_infos):
    if not token_infos:
        return {}
    ensure_angel_login()
    results = {}
    tokens_list = [x["token"] for x in token_infos if x.get("token")]
    today_str = get_current_ist_time().strftime("%Y-%m-%d")

    if CACHE_STORE["oi_baseline_date"] != today_str:
        CACHE_STORE["oi_baseline"] = {}
        CACHE_STORE["oi_baseline_date"] = today_str

    try:
        res = smartApi.getMarketData("FULL", {"NFO": tokens_list[:40]})
        if res and isinstance(res, dict) and res.get("status") and res.get("data"):
            fetched = res["data"].get("fetched") or []
            for row in fetched:
                tok = str(row.get("symbolToken") or "").strip()
                ltp_val = float(row.get("ltp") or 0.0)
                oi_val = int(row.get("opnInterest") or 0)
                if tok and ltp_val > 0:
                    if tok not in CACHE_STORE["oi_baseline"] and oi_val > 0:
                        CACHE_STORE["oi_baseline"][tok] = oi_val
                    oi_chg = oi_val - CACHE_STORE["oi_baseline"].get(tok, oi_val)
                    results[tok] = {"ltp": ltp_val, "oi": oi_val, "oi_chg": oi_chg}
                    CACHE_STORE["live_opt_cache"][tok] = results[tok]
    except Exception as e:
        print("getMarketData error:", e)

    return results

def fetch_candle_range(token, interval_str, exchange, from_dt, to_dt):
    ensure_angel_login()
    historic_param = {
        "exchange": exchange,
        "symboltoken": str(token),
        "interval": interval_str,
        "fromdate": from_dt.strftime("%Y-%m-%d 09:15"),
        "todate": to_dt.strftime("%Y-%m-%d 15:30")
    }
    candles = []
    try:
        data = smartApi.getCandleData(historic_param)
        if data and isinstance(data, dict) and data.get("status") and data.get("data"):
            for row in data["data"]:
                try:
                    raw_ts = str(row[0])[:19]
                    dt_naive = datetime.datetime.strptime(raw_ts, "%Y-%m-%dT%H:%M:%S")
                    ts_epoch = int((dt_naive - datetime.datetime(1970, 1, 1)).total_seconds())
                    candles.append({
                        "time": ts_epoch,
                        "ist_date": dt_naive.strftime("%Y-%m-%d"),
                        "disp_date": dt_naive.strftime("%d-%m-%Y"),
                        "ist_time": dt_naive.strftime("%H:%M"),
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

def get_spot_30d_candles(interval_str="FIVE_MINUTE"):
    now = time.time()
    ist_now = get_current_ist_time()
    if interval_str == "FIVE_MINUTE" and CACHE_STORE["spot_30d_candles"] and (now - CACHE_STORE["spot_30d_time"]) < 60:
        recent = fetch_candle_range("99926000", interval_str, "NSE", ist_now - datetime.timedelta(days=1), ist_now)
        if recent:
            merged = {c["time"]: c for c in CACHE_STORE["spot_30d_candles"]}
            for r in recent:
                merged[r["time"]] = r
            CACHE_STORE["spot_30d_candles"] = [merged[k] for k in sorted(merged.keys())]
        return CACHE_STORE["spot_30d_candles"]

    all_candles = []
    for chunk_idx in range(3):
        end_dt = ist_now - datetime.timedelta(days=chunk_idx * 10)
        start_dt = ist_now - datetime.timedelta(days=(chunk_idx + 1) * 10)
        part = fetch_candle_range("99926000", interval_str, "NSE", start_dt, end_dt)
        if part:
            all_candles.extend(part)
        time.sleep(0.2)

    unique_map = {c["time"]: c for c in all_candles}
    candles = [unique_map[k] for k in sorted(unique_map.keys())]
    if candles and interval_str == "FIVE_MINUTE":
        CACHE_STORE["spot_30d_candles"] = candles
        CACHE_STORE["spot_30d_time"] = now
    return candles

def get_fast_option_candles(token, interval_str="FIVE_MINUTE"):
    if not token:
        return []
    now = time.time()
    cache_key = f"{token}_{interval_str}"
    cached = CACHE_STORE["opt_candle_cache"].get(cache_key)
    if cached and (now - cached["time"]) < 6.0:
        return cached["data"]

    ist_now = get_current_ist_time()
    data = fetch_candle_range(token, interval_str, "NFO", ist_now - datetime.timedelta(days=5), ist_now)
    if data:
        CACHE_STORE["opt_candle_cache"][cache_key] = {"time": now, "data": data}
        return data
    return cached["data"] if cached else []

def calc_ema_series(candles, period=9):
    if not candles: return []
    ema_list = []
    k = 2 / (period + 1)
    ema = candles[0]["close"]
    for c in candles:
        ema = (c["close"] * k) + (ema * (1 - k))
        ema_list.append({"time": c["time"], "value": round(ema, 2)})
    return ema_list

def get_latest_day_open(candles, fallback_price):
    if not candles:
        return fallback_price
    last_day = candles[-1]["ist_date"]
    for c in candles:
        if c["ist_date"] == last_day:
            return c["open"]
    return candles[-1]["open"]

def generate_4up_4down_levels(day_open_price):
    base_100 = math.floor(day_open_price / 100.0) * 100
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

def build_per_day_segments(candles):
    if not candles:
        return []
    days_grouped = {}
    for c in candles:
        d_key = c.get("ist_date", "")
        days_grouped.setdefault(d_key, []).append(c)

    segments = []
    for d_key in sorted(days_grouped.keys()):
        d_candles = days_grouped[d_key]
        if not d_candles:
            continue
        start_time = d_candles[0]["time"]
        end_time = d_candles[-1]["time"]
        d_open = d_candles[0]["open"]
        grid = generate_4up_4down_levels(d_open)
        segments.append({
            "date": d_key,
            "start_time": start_time,
            "end_time": end_time,
            "open_price": d_open,
            "levels": grid
        })
    return segments

# ==================== 4. ENGLISH LEVELS + GUJARATI EXPLANATION ENGINE ====================
def evaluate_47_70_engine(spot, spot_ema_val, atm_strike, chain):
    valid_ce = [r for r in chain if 47.0 <= r["ltp_ce"] <= 350.0]
    valid_pe = [r for r in chain if 47.0 <= r["ltp_pe"] <= 350.0]

    valid_ce.sort(key=lambda x: abs(x["strike"] - atm_strike))
    valid_pe.sort(key=lambda x: abs(x["strike"] - atm_strike))

    best_ce = valid_ce[0] if valid_ce else next((r for r in chain if r["strike"] == atm_strike), chain[len(chain)//2])
    best_pe = valid_pe[0] if valid_pe else next((r for r in chain if r["strike"] == atm_strike), chain[len(chain)//2])

    s_base = math.floor(spot / 100.0) * 100
    s_47 = s_base + 47
    s_70 = s_base + 70
    s_up_tgt = s_base + 147
    s_dn_tgt = s_base - 30

    is_uptrend = spot >= spot_ema_val

    def get_opt_levels(ltp):
        b = math.floor(ltp / 100.0) * 100
        return b + 47.0, b + 70.0, b + 147.0

    ce_47, ce_70, ce_tgt = get_opt_levels(best_ce["ltp_ce"])
    pe_47, pe_70, pe_tgt = get_opt_levels(best_pe["ltp_pe"])

    if s_47 <= spot <= s_70:
        STRATEGY_STATE["spot_status"] = f"BOX ({s_47}-{s_70})"
    elif is_uptrend and spot > s_70:
        STRATEGY_STATE["spot_status"] = f"GREEN ZONE >{s_70} (CE)"
        key = f"TREND_UP_{s_70}_{best_ce['strike']}"
        if STRATEGY_STATE["spot_last_alert_key"] != key:
            STRATEGY_STATE["spot_last_alert_key"] = key
            msg = (
                f"🟢 [UPTREND SIGNAL - GREEN ZONE]\n"
                f"INDEX: NIFTY 50 | Price: {spot:.2f}\n"
                f"Entry: >{s_70} | SL: {s_47} | Target: {s_up_tgt}\n"
                f"----------------------------------\n"
                f"STRIKE: {best_ce['strike']} CE | Price: {best_ce['ltp_ce']:.2f}\n"
                f"Entry: >{int(ce_70)} | SL: {int(ce_47)} | Target: {int(ce_tgt)}\n"
                f"👉 સમજૂતી: માર્કેટ ગ્રીન ઝોન (Uptrend) માં છે. {best_ce['strike']} CE માં {int(ce_70)} ઉપર Buy એન્ટ્રી બને છે."
            )
            send_telegram_alert(msg, key)
    elif (not is_uptrend) and spot < s_47:
        STRATEGY_STATE["spot_status"] = f"RED ZONE <{s_47} (PE)"
        key = f"TREND_DN_{s_47}_{best_pe['strike']}"
        if STRATEGY_STATE["spot_last_alert_key"] != key:
            STRATEGY_STATE["spot_last_alert_key"] = key
            msg = (
                f"🔴 [DOWNTREND SIGNAL - RED ZONE]\n"
                f"INDEX: NIFTY 50 | Price: {spot:.2f}\n"
                f"Entry: <{s_47} | SL: {s_70} | Target: {s_dn_tgt}\n"
                f"----------------------------------\n"
                f"STRIKE: {best_pe['strike']} PE | Price: {best_pe['ltp_pe']:.2f}\n"
                f"Entry: >{int(pe_70)} | SL: {int(pe_47)} | Target: {int(pe_tgt)}\n"
                f"👉 સમજૂતી: માર્કેટ રેડ ઝોન (Downtrend) માં છે. {best_pe['strike']} PE માં {int(pe_70)} ઉપર Buy એન્ટ્રી બને છે."
            )
            send_telegram_alert(msg, key)

    def process_option_side(side: str, strike: int, ltp: float, trend_aligned: bool):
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
                    f"🏆 [TARGET HIT - {side}]\n"
                    f"INDEX: NIFTY 50 | Price: {spot:.2f}\n"
                    f"STRIKE: {strike} {side} | Entry: {active['entry']} -> Exit: {ltp:.2f} | Target: {int(active['target'])}\n"
                    f"👉 સમજૂતી: ટાર્ગેટ {int(active['target'])} પૂરો થઈ ગયો છે, પ્રોફિટ બુક કરો!"
                )
                send_telegram_alert(msg, f"TGT_{side}_{strike}_{int(active['target'])}")
                STRATEGY_STATE["hit_history"].insert(0, f"{get_current_ist_time().strftime('%H:%M')} | {strike} {side} ({int(active['entry'])}→{int(active['target'])}) HIT ✅")
                STRATEGY_STATE[trade_key] = None
                return {"status": "TARGET HIT ✅", "sl": active["sl"], "target": active["target"], "lvl_47": lvl_47, "lvl_70": lvl_70}

            elif ltp < active["sl"]:
                msg = (
                    f"❌ [STOPLOSS HIT - {side}]\n"
                    f"INDEX: NIFTY 50 | Price: {spot:.2f}\n"
                    f"STRIKE: {strike} {side} | Price: {ltp:.2f} | SL: {int(active['sl'])}\n"
                    f"👉 સમજૂતી: {int(active['sl'])} (47 લેવલ) તૂટ્યું છે, સ્ટોપલોસ થયો હોવાથી ટ્રેડમાંથી બહાર નીકળી જાઓ."
                )
                send_telegram_alert(msg, f"SL_{side}_{strike}_{int(active['sl'])}")
                STRATEGY_STATE[trade_key] = None
                return {"status": "SL HIT ❌", "sl": active["sl"], "target": active["target"], "lvl_47": lvl_47, "lvl_70": lvl_70}

            rem = round(active["target"] - ltp, 1)
            return {"status": f"🔒 LOCKED ({rem} pts)", "sl": active["sl"], "target": active["target"], "lvl_47": lvl_47, "lvl_70": lvl_70}

        if not trend_aligned:
            return {"status": f"WAIT ({int(lvl_47)}-{int(lvl_70)})", "sl": lvl_47, "target": tgt_147, "lvl_47": lvl_47, "lvl_70": lvl_70}

        if lvl_47 <= ltp <= lvl_70:
            w_id = f"WATCH_{side}_{strike}_{int(lvl_47)}_{int(lvl_70)}"
            if STRATEGY_STATE[watch_key] != w_id:
                STRATEGY_STATE[watch_key] = w_id
                idx_line = f"Entry: >{s_70} | SL: {s_47} | Target: {s_up_tgt}" if side == "CE" else f"Entry: <{s_47} | SL: {s_70} | Target: {s_dn_tgt}"
                send_telegram_alert(
                    f"⚡ [WATCH ZONE - {side}]\n"
                    f"INDEX: NIFTY 50 | Price: {spot:.2f} ({idx_line})\n"
                    f"----------------------------------\n"
                    f"STRIKE: {strike} {side} | Price: {ltp:.2f}\n"
                    f"Entry: >{int(lvl_70)} | SL: {int(lvl_47)} | Target: {int(tgt_147)}\n"
                    f"👉 સમજૂતી: આ સ્ટ્રાઈક {int(lvl_47)} થી {int(lvl_70)} વચ્ચે ચાલે છે. {int(lvl_70)} ઉપર જાય ત્યારે Buy કરવા માટે તૈયાર રહો.",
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
            idx_line = f"Entry: >{s_70} | SL: {s_47} | Target: {s_up_tgt}" if side == "CE" else f"Entry: <{s_47} | SL: {s_70} | Target: {s_dn_tgt}"
            send_telegram_alert(
                f"🚀 [BUY ENTRY - {side}]\n"
                f"INDEX: NIFTY 50 | Price: {spot:.2f} ({idx_line})\n"
                f"----------------------------------\n"
                f"STRIKE: {strike} {side} | Price: {ltp:.2f}\n"
                f"Entry: >{int(lvl_70)} | SL: {int(lvl_47)} | Target: {int(tgt_147)}\n"
                f"👉 સમજૂતી: {int(lvl_70)} લેવલ ક્રોસ થયું છે, હવે Buy ઓર્ડર લો અને SL {int(lvl_47)} રાખો.",
                f"ENTRY_{side}_{strike}_{int(lvl_70)}"
            )
            return {"status": f"🚀 ENTRY >{int(lvl_70)}", "sl": lvl_47, "target": tgt_147, "lvl_47": lvl_47, "lvl_70": lvl_70}

        return {"status": f"SCAN ({int(lvl_47)}-{int(lvl_70)})", "sl": lvl_47, "target": tgt_147, "lvl_47": lvl_47, "lvl_70": lvl_70}

    ce_info = process_option_side("CE", best_ce["strike"], best_ce["ltp_ce"], is_uptrend)
    pe_info = process_option_side("PE", best_pe["strike"], best_pe["ltp_pe"], not is_uptrend)

    return best_ce["strike"], best_pe["strike"], ce_info, pe_info

def compute_oi_confirmation(spot, chain):
    s_base = math.floor(spot / 100.0) * 100
    lvl_47 = s_base + 47
    lvl_70 = s_base + 70

    total_ce_oi = sum(r["oi_ce"] for r in chain)
    total_pe_oi = sum(r["oi_pe"] for r in chain)
    total_ce_chg = sum(r["oi_chg_ce"] for r in chain)
    total_pe_chg = sum(r["oi_chg_pe"] for r in chain)

    pcr = round(total_pe_oi / total_ce_oi, 2) if total_ce_oi > 0 else 1.0

    max_ce_row = max(chain, key=lambda x: x["oi_ce"]) if chain else {"strike": s_base + 100, "oi_ce": 0}
    max_pe_row = max(chain, key=lambda x: x["oi_pe"]) if chain else {"strike": s_base, "oi_pe": 0}

    if pcr >= 1.15 and total_pe_chg >= total_ce_chg:
        signal = "STRONG BULLISH (CE SIDE)"
        bias_color = "#15803d"
        advice = (
            f"👉 **તેજીના સંકેત (Uptrend):** Put Writers ({round(total_pe_oi/100000, 1)}L) એ Call Writers ({round(total_ce_oi/100000, 1)}L) કરતાં મજબૂત છે (PCR: {pcr}).\n"
            f"• જો માર્કેટ **{lvl_70}** ઉપર બ્રેક કરે તો Call (CE) બાજુ મજબૂત બ્રેકઆઉટ આવવાની શક્યતા વધારે છે.\n"
            f"• મોટો સપોર્ટ **{max_pe_row['strike']}** પર અને રઝિસ્ટન્સ **{max_ce_row['strike']}** પર છે."
        )
    elif pcr <= 0.85 and total_ce_chg >= total_pe_chg:
        signal = "STRONG BEARISH (PE SIDE)"
        bias_color = "#b91c1c"
        advice = (
            f"👉 **મંદીના સંકેત (Downtrend):** Call Writers ({round(total_ce_oi/100000, 1)}L) હાવી છે (PCR: {pcr}).\n"
            f"• જો માર્કેટ **{lvl_47}** નીચે તૂટે તો Put (PE) બાજુ ઝડપી ઘટાડો આવવાની શક્યતા છે.\n"
            f"• મોટો રઝિસ્ટન્સ **{max_ce_row['strike']}** પર અને સપોર્ટ **{max_pe_row['strike']}** પર છે."
        )
    else:
        signal = "NEUTRAL / WAIT FOR BREAKOUT"
        bias_color = "#b45309"
        advice = (
            f"👉 **બંને બાજુ ટક્કર (Sideways / Rangebound):** અત્યારે Call અને Put OI લગભગ સરખા છે (PCR: {pcr}).\n"
            f"• **{lvl_70}** ઉપર 5-મિનિટની કેન્ડલ ક્લોઝ થાય તો જ CE લેવું, અને **{lvl_47}** નીચે ક્લોઝ થાય તો જ PE લેવું.\n"
            f"• મોટો સપોર્ટ **{max_pe_row['strike']}** અને રઝિસ્ટન્સ **{max_ce_row['strike']}** પર છે."
        )

    return {
        "total_ce_oi": total_ce_oi,
        "total_pe_oi": total_pe_oi,
        "total_ce_oi_str": f"{round(total_ce_oi/100000, 2)}L",
        "total_pe_oi_str": f"{round(total_pe_oi/100000, 2)}L",
        "total_ce_chg_str": f"{round(total_ce_chg/100000, 2)}L",
        "total_pe_chg_str": f"{round(total_pe_chg/100000, 2)}L",
        "pcr": pcr,
        "max_ce_strike": max_ce_row["strike"],
        "max_pe_strike": max_pe_row["strike"],
        "lvl_47": lvl_47,
        "lvl_70": lvl_70,
        "signal": signal,
        "bias_color": bias_color,
        "advice": advice
    }

# ==================== 5. MAIN API ENDPOINT ====================
@app.get("/api/market_data")
def get_market_data(tf: str = "5m", expiry: str = "", selected_ce_strike: int = 0, selected_pe_strike: int = 0):
    now = time.time()
    is_default_req = (selected_ce_strike == 0 and selected_pe_strike == 0 and not expiry and tf == "5m")
    if is_default_req and CACHE_STORE["market_data"] and (now - CACHE_STORE["market_time"]) < 2.5:
        return CACHE_STORE["market_data"]

    ensure_angel_login()
    spot = CACHE_STORE["last_spot"]
    try:
        res = smartApi.ltpData("NSE", "Nifty 50", "99926000")
        if res and isinstance(res, dict) and res.get("data") and res["data"].get("ltp"):
            spot = float(res["data"]["ltp"])
            CACHE_STORE["last_spot"] = spot
    except Exception:
        pass

    interval = TF_MAP.get(tf, "FIVE_MINUTE")
    spot_candles = get_spot_30d_candles(interval)
    if spot_candles and CACHE_STORE["last_spot"] == 25855.45:
        spot = spot_candles[-1]["close"]

    spot_ema_list = calc_ema_series(spot_candles, 9)
    spot_ema_val = spot_ema_list[-1]["value"] if spot_ema_list else spot

    atm_strike = int(round(spot / 50.0) * 50)
    all_expiries = get_all_active_expiries()
    active_expiry = expiry.upper() if (expiry and expiry.upper() in all_expiries) else all_expiries[0]

    strikes = [atm_strike + (i * 50) for i in range(-6, 7)]
    token_map = get_tokens_by_expiry_and_strikes(active_expiry, strikes)

    token_infos = []
    for s in strikes:
        if "CE" in token_map.get(s, {}):
            token_infos.append(token_map[s]["CE"])
        if "PE" in token_map.get(s, {}):
            token_infos.append(token_map[s]["PE"])

    live_quotes = fetch_live_nfo_quotes(token_infos)

    chain = []
    for s in strikes:
        ce_info_tok = token_map.get(s, {}).get("CE", {})
        pe_info_tok = token_map.get(s, {}).get("PE", {})
        ce_tok = ce_info_tok.get("token", "")
        pe_tok = pe_info_tok.get("token", "")

        ce_q = live_quotes.get(ce_tok) or CACHE_STORE["live_opt_cache"].get(ce_tok, {})
        pe_q = live_quotes.get(pe_tok) or CACHE_STORE["live_opt_cache"].get(pe_tok, {})

        ce_ltp = float(ce_q.get("ltp") or 0.0)
        pe_ltp = float(pe_q.get("ltp") or 0.0)
        ce_oi = int(ce_q.get("oi") or 0)
        pe_oi = int(pe_q.get("oi") or 0)
        ce_chg = int(ce_q.get("oi_chg") or 0)
        pe_chg = int(pe_q.get("oi_chg") or 0)

        chain.append({
            "strike": s,
            "ltp_ce": ce_ltp,
            "ltp_pe": pe_ltp,
            "oi_ce": ce_oi,
            "oi_pe": pe_oi,
            "oi_chg_ce": ce_chg,
            "oi_chg_pe": pe_chg,
            "oi_ce_str": f"{round(ce_oi/100000, 2)}L" if ce_oi > 0 else "--",
            "oi_pe_str": f"{round(pe_oi/100000, 2)}L" if pe_oi > 0 else "--",
            "oi_chg_ce_str": f"{round(ce_chg/100000, 2)}L" if ce_oi > 0 else "--",
            "oi_chg_pe_str": f"{round(pe_chg/100000, 2)}L" if pe_oi > 0 else "--",
            "is_atm": (s == atm_strike),
            "in_47_350_ce": (47.0 <= ce_ltp <= 350.0),
            "in_47_350_pe": (47.0 <= pe_ltp <= 350.0)
        })

    auto_ce, auto_pe, ce_info, pe_info = evaluate_47_70_engine(spot, spot_ema_val, atm_strike, chain)
    oi_summary = compute_oi_confirmation(spot, chain)

    active_ce = selected_ce_strike if selected_ce_strike > 0 else auto_ce
    active_pe = selected_pe_strike if selected_pe_strike > 0 else auto_pe

    ce_token = token_map.get(active_ce, {}).get("CE", {}).get("token", "")
    pe_token = token_map.get(active_pe, {}).get("PE", {}).get("token", "")
    ce_candles = get_fast_option_candles(ce_token, interval)
    pe_candles = get_fast_option_candles(pe_token, interval)

    if not ce_candles:
        base_c = next((r["ltp_ce"] for r in chain if r["strike"] == active_ce and r["ltp_ce"] > 0), 111.25)
        ce_candles = [{"time": c["time"], "ist_date": c["ist_date"], "open": round(max(5.0, base_c + (c["open"] - spot)*0.5), 2), "high": round(max(5.0, base_c + (c["high"] - spot)*0.5), 2), "low": round(max(5.0, base_c + (c["low"] - spot)*0.5), 2), "close": round(max(5.0, base_c + (c["close"] - spot)*0.5), 2)} for c in spot_candles[-120:]]
    if not pe_candles:
        base_p = next((r["ltp_pe"] for r in chain if r["strike"] == active_pe and r["ltp_pe"] > 0), 100.60)
        pe_candles = [{"time": c["time"], "ist_date": c["ist_date"], "open": round(max(5.0, base_p - (c["open"] - spot)*0.5), 2), "high": round(max(5.0, base_p - (c["low"] - spot)*0.5), 2), "low": round(max(5.0, base_p - (c["high"] - spot)*0.5), 2), "close": round(max(5.0, base_p - (c["close"] - spot)*0.5), 2)} for c in spot_candles[-120:]]

    spot_open = get_latest_day_open(spot_candles, spot)
    ce_open = get_latest_day_open(ce_candles, ce_candles[-1]["close"])
    pe_open = get_latest_day_open(pe_candles, pe_candles[-1]["close"])

    s_base = math.floor(spot / 100.0) * 100
    result = {
        "spot": spot,
        "spot_open": spot_open,
        "ce_open": ce_open,
        "pe_open": pe_open,
        "atm_strike": atm_strike,
        "active_expiry": active_expiry,
        "all_expiries": all_expiries[:6],
        "tokens_loaded": len(INSTRUMENT_CACHE),
        "live_matched": len(live_quotes),
        "active_ce": active_ce,
        "active_pe": active_pe,
        "candles": spot_candles,
        "spot_ema9": spot_ema_list,
        "ce_candles": ce_candles,
        "ce_ema9": calc_ema_series(ce_candles, 9),
        "pe_candles": pe_candles,
        "pe_ema9": calc_ema_series(pe_candles, 9),
        "chain": chain,
        "oi_summary": oi_summary,
        "day_segments": {
            "spot": build_per_day_segments(spot_candles),
            "ce": build_per_day_segments(ce_candles),
            "pe": build_per_day_segments(pe_candles)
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
    if is_default_req:
        CACHE_STORE["market_data"] = result
        CACHE_STORE["market_time"] = now
    return result

# ==================== 6. EXACT GREEN/RED ZONE + RETEST/CLOSE 30-DAY BACKTEST ====================
@app.get("/api/backtest_data")
def get_daywise_backtest():
    candles = get_spot_30d_candles("FIVE_MINUTE")
    if not candles:
        return {"days": [], "summary": {"total_days": 0, "total_trades": 0, "hits": 0, "sls": 0, "win_rate": 0, "net_pts": 0}}

    ema9_series = calc_ema_series(candles, 9)
    ema9_map = {e["time"]: e["value"] for e in ema9_series}

    days_map = {}
    for c in candles:
        c_copy = dict(c)
        c_copy["ema9"] = ema9_map.get(c["time"], c["close"])
        sort_key = c_copy["ist_date"]
        disp_date = c_copy["disp_date"]
        days_map.setdefault(sort_key, {"disp_date": disp_date, "candles": []})["candles"].append(c_copy)

    day_results = []
    total_trades = 0
    total_hits = 0
    total_sls = 0
    net_pts = 0.0

    for s_key in sorted(days_map.keys(), reverse=True):
        day_candles = days_map[s_key]["candles"]
        disp_date = days_map[s_key]["disp_date"]
        if len(day_candles) < 3:
            continue

        day_open = day_candles[0]["open"]
        day_close = day_candles[-1]["close"]

        day_grid = generate_4up_4down_levels(day_open)
        levels_70 = [x["price"] for x in day_grid if x["type"] == "70"]
        levels_47 = [x["price"] for x in day_grid if x["type"] == "47"]

        active_trade = None
        trades_today = []

        for idx in range(1, len(day_candles)):
            c = day_candles[idx]
            prev_c = day_candles[idx - 1]
            price = c["close"]
            high = c["high"]
            low = c["low"]
            ema9 = c["ema9"]
            t_str = c["ist_time"]

            is_green_zone = price > ema9
            is_red_zone = price < ema9

            if active_trade:
                if active_trade["side"] == "UPTREND (CALL)":
                    if high >= active_trade["target"]:
                        pts = round(active_trade["target"] - active_trade["entry"], 1)
                        active_trade["exit_time"] = t_str
                        active_trade["result"] = "TARGET HIT ✅"
                        active_trade["pts"] = pts
                        trades_today.append(active_trade)
                        total_trades += 1
                        total_hits += 1
                        net_pts += pts
                        active_trade = None
                    elif low <= active_trade["sl"]:
                        pts = round(active_trade["sl"] - active_trade["entry"], 1)
                        active_trade["exit_time"] = t_str
                        active_trade["result"] = "SL HIT ❌"
                        active_trade["pts"] = pts
                        trades_today.append(active_trade)
                        total_trades += 1
                        total_sls += 1
                        net_pts += pts
                        active_trade = None
                else:
                    if low <= active_trade["target"]:
                        pts = round(active_trade["entry"] - active_trade["target"], 1)
                        active_trade["exit_time"] = t_str
                        active_trade["result"] = "TARGET HIT ✅"
                        active_trade["pts"] = pts
                        trades_today.append(active_trade)
                        total_trades += 1
                        total_hits += 1
                        net_pts += pts
                        active_trade = None
                    elif high >= active_trade["sl"]:
                        pts = round(active_trade["entry"] - active_trade["sl"], 1)
                        active_trade["exit_time"] = t_str
                        active_trade["result"] = "SL HIT ❌"
                        active_trade["pts"] = pts
                        trades_today.append(active_trade)
                        total_trades += 1
                        total_sls += 1
                        net_pts += pts
                        active_trade = None

            if not active_trade and len(trades_today) < 2 and "09:20" <= t_str <= "14:45":
                if is_green_zone:
                    for l_70 in levels_70:
                        breakout_close = (prev_c["close"] <= l_70 and price > l_70)
                        retest_bounce = (prev_c["close"] > l_70 and low <= l_70 and price > l_70 and c["close"] >= c["open"])

                        if breakout_close or retest_bounce:
                            l_47 = l_70 - 23
                            tgt = l_70 + 77
                            trig_type = "Close Breakout" if breakout_close else "70 Retest"
                            active_trade = {
                                "side": "UPTREND (CALL)",
                                "trigger": trig_type,
                                "entry_time": t_str,
                                "entry": l_70,
                                "sl": l_47,
                                "target": tgt,
                                "exit_time": "15:25",
                                "result": "EOD CLOSE",
                                "pts": 0.0
                            }
                            break

                if not active_trade and is_red_zone:
                    for l_47 in levels_47:
                        breakdown_close = (prev_c["close"] >= l_47 and price < l_47)
                        retest_reject = (prev_c["close"] < l_47 and high >= l_47 and price < l_47 and c["close"] <= c["open"])

                        if breakdown_close or retest_reject:
                            l_70 = l_47 + 23
                            tgt = l_47 - 77
                            trig_type = "Close Breakdown" if breakdown_close else "47 Retest"
                            active_trade = {
                                "side": "DOWNTREND (PUT)",
                                "trigger": trig_type,
                                "entry_time": t_str,
                                "entry": l_47,
                                "sl": l_70,
                                "target": tgt,
                                "exit_time": "15:25",
                                "result": "EOD CLOSE",
                                "pts": 0.0
                            }
                            break

        if active_trade:
            if active_trade["side"] == "UPTREND (CALL)":
                active_trade["pts"] = round(day_close - active_trade["entry"], 1)
            else:
                active_trade["pts"] = round(active_trade["entry"] - day_close, 1)
            trades_today.append(active_trade)
            total_trades += 1
            if active_trade["pts"] > 0:
                total_hits += 1
            else:
                total_sls += 1
            net_pts += active_trade["pts"]

        day_results.append({
            "date": disp_date,
            "day_open": round(day_open, 2),
            "day_close": round(day_close, 2),
            "trades": trades_today
        })

    win_rate = round((total_hits / total_trades) * 100, 1) if total_trades > 0 else 0.0
    return {
        "days": day_results,
        "summary": {
            "total_days": len(day_results),
            "total_trades": total_trades,
            "hits": total_hits,
            "sls": total_sls,
            "win_rate": win_rate,
            "net_pts": round(net_pts, 1)
        }
    }

# ==================== 7. BACKGROUND AUTO-SCANNER ====================
def _background_market_scanner():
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
    msg = (
        "🟢 [TEST SIGNAL - GREEN ZONE]\n"
        "INDEX: NIFTY 50 | Price: 25855.45\n"
        "Entry: >25870 | SL: 25847 | Target: 25947\n"
        "----------------------------------\n"
        "STRIKE: 25850 CE | Price: 111.25\n"
        "Entry: >170 | SL: 147 | Target: 247\n"
        "👉 સમજૂતી: 170 લેવલ ક્રોસ થાય ત્યારે Buy એન્ટ્રી લેવી અને SL 147 રાખવો."
    )
    res = _send_telegram_sync(msg)
    ist_time = get_current_ist_time().strftime("%I:%M:%S %p")
    status_txt = "Telegram Sent ✅" if res.get("ok") else f"Error: {res}"
    STRATEGY_STATE["alert_logs"].insert(0, {"time": ist_time, "msg": f"{msg}\n({status_txt})", "key": f"TEST_{int(time.time())}"})
    return res

# ==================== 8. PAGE 1: WHITE SCREEN 3-CHART TERMINAL + RIGHT-SIDE OI BARS ====================
TERMINAL_HTML = r"""<!DOCTYPE html>
<html lang="gu">
<head>
    <title>Hari 47-70 Master Terminal (Chart OI Bars + Live Countdown)</title>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <script src="https://unpkg.com/lightweight-charts@4.1.1/dist/lightweight-charts.standalone.production.js"></script>
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
        body { background: #ffffff; color: #0f172a; display: flex; flex-direction: column; height: 100vh; overflow: hidden; }

        .top-navbar { height: 46px; background: #f8fafc; border-bottom: 1.5px solid #cbd5e1; display: flex; align-items: center; justify-content: space-between; padding: 0 14px; }
        .brand { font-size: 14px; font-weight: 900; color: #0284c7; display: flex; align-items: center; gap: 10px; }
        .spot-badge { font-weight: 900; color: #047857; background: #ecfdf5; border: 1.5px solid #10b981; padding: 3px 10px; border-radius: 5px; font-size: 13px; }
        .btn-ctrl { background: #ffffff; color: #0f172a; border: 1px solid #94a3b8; padding: 4px 10px; border-radius: 5px; font-size: 11.5px; font-weight: 700; cursor: pointer; text-decoration: none; }
        .btn-ctrl:hover { background: #e0f2fe; border-color: #0284c7; color: #0369a1; }

        .workspace { flex: 1; display: flex; width: 100%; height: calc(100vh - 46px); }
        
        .charts-column { flex: 6.8; display: flex; flex-direction: column; gap: 2px; background: #cbd5e1; }
        .spot-card { flex: 5.2; position: relative; background: #ffffff; min-height: 240px; }
        .opt-row { flex: 4.8; display: flex; gap: 2px; background: #cbd5e1; min-height: 210px; }
        .opt-card { flex: 1; position: relative; background: #ffffff; }
        .chart-box { width: 100%; height: 100%; position: absolute; top: 0; left: 0; }
        
        .chart-lbl { position: absolute; top: 6px; left: 10px; font-size: 11.5px; font-weight: 800; z-index: 10; pointer-events: none; background: rgba(255,255,255,0.92); padding: 3px 8px; border-radius: 4px; border: 1px solid #cbd5e1; }

        #spot_oi_overlay {
            position: absolute;
            top: 0;
            right: 68px;
            bottom: 24px;
            width: 190px;
            pointer-events: none;
            z-index: 6;
            overflow: hidden;
        }
        .oi-bar-pair {
            position: absolute;
            right: 0;
            width: 100%;
            display: flex;
            flex-direction: column;
            align-items: flex-end;
            transform: translateY(-50%);
            gap: 1px;
        }
        .oi-bar-ce { height: 7px; background: rgba(239, 68, 68, 0.72); border-radius: 2px 0 0 2px; }
        .oi-bar-pe { height: 7px; background: rgba(16, 185, 129, 0.72); border-radius: 2px 0 0 2px; }

        .price-timer-tag {
            position: absolute;
            right: 4px;
            z-index: 15;
            background: #0f172a;
            color: #38bdf8;
            font-size: 10.5px;
            font-weight: 900;
            padding: 1px 5px;
            border-radius: 3px;
            pointer-events: none;
            font-variant-numeric: tabular-nums;
            border: 1px solid #38bdf8;
            box-shadow: 0 1px 3px rgba(0,0,0,0.25);
        }

        .right-panel { flex: 3.2; min-width: 400px; background: #ffffff; border-left: 1.5px solid #cbd5e1; display: flex; flex-direction: column; overflow: hidden; }
        
        .dash-47-70 { padding: 8px; background: #f8fafc; border-bottom: 1.5px solid #cbd5e1; }
        .dash-title { font-size: 11.5px; font-weight: 900; color: #b45309; margin-bottom: 5px; display: flex; justify-content: space-between; }
        .mini-tbl { width: 100%; border-collapse: collapse; font-size: 11.5px; text-align: center; background: #ffffff; }
        .mini-tbl th { background: #e2e8f0; color: #334155; padding: 4px; font-size: 10.5px; font-weight: 800; }
        .mini-tbl td { padding: 5px 3px; border-bottom: 1px solid #e2e8f0; font-weight: 800; }

        .alert-box { height: 225px; background: #eff6ff; border-bottom: 1.5px solid #93c5fd; padding: 8px 10px; overflow-y: auto; }
        .alert-hdr { font-size: 12.5px; font-weight: 900; color: #1d4ed8; margin-bottom: 6px; display: flex; justify-content: space-between; align-items: center; }
        .alert-item { padding: 7px 9px; margin-bottom: 6px; border-radius: 6px; background: #ffffff; border: 1px solid #bfdbfe; border-left: 4px solid #0284c7; font-size: 13.5px; font-weight: 700; line-height: 1.45; white-space: pre-line; color: #0f172a; box-shadow: 0 1px 2px rgba(0,0,0,0.05); }

        .chain-header { padding: 6px 10px; background: #f1f5f9; font-size: 11.5px; font-weight: 800; color: #0369a1; display: flex; justify-content: space-between; border-bottom: 1px solid #cbd5e1; }
        .chain-scroll { flex: 1; overflow-y: auto; background: #ffffff; }
        .chain-tbl { width: 100%; border-collapse: collapse; font-size: 12px; text-align: center; }
        .chain-tbl th { background: #f8fafc; padding: 6px 2px; color: #475569; position: sticky; top: 0; z-index: 2; border-bottom: 1.5px solid #cbd5e1; font-weight: 800; }
        .chain-tbl td { padding: 5px 2px; border-bottom: 1px solid #f1f5f9; }
        .ce-cell { cursor: pointer; }
        .ce-cell:hover { background: #dcfce7 !important; }
        .pe-cell { cursor: pointer; }
        .pe-cell:hover { background: #ffe4e6 !important; }
        .active-ce-cell { outline: 2px solid #047857; background: #bbf7d0 !important; }
        .active-pe-cell { outline: 2px solid #be123c; background: #fecdd3 !important; }
        .atm-row { background: #fef3c7 !important; font-weight: 900; border-top: 1.5px solid #f59e0b; border-bottom: 1.5px solid #f59e0b; }
        .in-range-badge { background: #dcfce7; border: 1px solid #86efac; border-radius: 4px; padding: 1px 5px; }
    </style>
</head>
<body>
    <div class="top-navbar">
        <div class="brand">
            <span>⚡ HARI 47-70 TERMINAL</span>
            <span class="spot-badge" id="spotBadge">NIFTY 50: --</span>
            <label style="font-size:11px; color:#475569; font-weight:800;">EXPIRY:
                <select id="expSelect" class="btn-ctrl" style="border-color:#0284c7; color:#0369a1;" onchange="fetchTerminal(true)">
                    <option value="">Loading...</option>
                </select>
            </label>
        </div>
        <div style="display:flex; gap:6px; align-items:center;">
            <a href="/replay" class="btn-ctrl" style="background:#e0f2fe; border-color:#0284c7; color:#0369a1; font-weight:900;">🎬 Full-Screen Replay</a>
            <a href="/oi" class="btn-ctrl" style="background:#dcfce7; border-color:#16a34a; color:#15803d; font-weight:900;">📊 OI Radar</a>
            <a href="/backtest" class="btn-ctrl" style="background:#fef3c7; border-color:#f59e0b; color:#92400e; font-weight:900;">📅 Backtest</a>
            <select id="tfSelect" class="btn-ctrl" onchange="fetchTerminal(true)">
                <option value="1m">1m</option>
                <option value="3m">3m</option>
                <option value="5m" selected>5m</option>
                <option value="15m">15m</option>
            </select>
            <button class="btn-ctrl" onclick="autoSelectATM()">🎯 Auto ATM</button>
            <button class="btn-ctrl" style="border-color:#10b981; color:#047857; background:#ecfdf5;" onclick="testTelegram()">📲 Test Telegram</button>
            <button class="btn-ctrl" style="border-color:#ef4444; color:#b91c1c; background:#fef2f2;" onclick="resetLock()">🔓 Unlock</button>
        </div>
    </div>

    <div class="workspace">
        <div class="charts-column">
            <div class="spot-card">
                <div class="chart-lbl" id="lbl_spot" style="color:#0369a1;">NIFTY 50 SPOT (30 DAYS) • 47/70 LEVELS + LIVE OI BARS</div>
                <div id="chart_spot" class="chart-box"></div>
                <div id="spot_oi_overlay"></div>
                <div id="timer_spot" class="price-timer-tag">--:--</div>
            </div>
            <div class="opt-row">
                <div class="opt-card">
                    <div class="chart-lbl" id="lbl_ce" style="color:#047857;">CALL (CE) CHART</div>
                    <div id="chart_ce" class="chart-box"></div>
                    <div id="timer_ce" class="price-timer-tag">--:--</div>
                </div>
                <div class="opt-card">
                    <div class="chart-lbl" id="lbl_pe" style="color:#be123c;">PUT (PE) CHART</div>
                    <div id="chart_pe" class="chart-box"></div>
                    <div id="timer_pe" class="price-timer-tag">--:--</div>
                </div>
            </div>
        </div>

        <div class="right-panel">
            <div class="dash-47-70">
                <div class="dash-title">
                    <span>📊 47-70 LIVE RADAR (47–350 RANGE)</span>
                    <span id="hitCountBadge" style="color:#047857;">HIT: 0</span>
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

            <div class="alert-box">
                <div class="alert-hdr">
                    <span>📲 LIVE TELEGRAM & TRADE ALERTS</span>
                    <span style="font-size:10.5px; color:#0369a1; background:#dbeafe; padding:2px 6px; border-radius:4px;">TREND AUTO-DECIDE</span>
                </div>
                <div id="alertLogList"><div style="color:#64748b; font-size:13px;">Waiting for 47-70 signal...</div></div>
            </div>

            <div class="chain-header">
                <span>OPTION CHAIN (CE = CE ચાર્ટ | PE = PE ચાર્ટ)</span>
                <span style="font-size:10.5px; color:#475569;" id="tokenStatus">Live Feed</span>
            </div>
            <div class="chain-scroll">
                <table class="chain-tbl">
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
        const tvOpts = {
            autoSize: true,
            layout: { background: { color: '#ffffff' }, textColor: '#0f172a', fontSize: 11 },
            grid: { vertLines: { color: '#f1f5f9' }, horzLines: { color: '#f1f5f9' } },
            rightPriceScale: { borderColor: '#94a3b8', visible: true, autoScale: true, scaleMargins: { top: 0.08, bottom: 0.08 } },
            timeScale: { borderColor: '#94a3b8', timeVisible: true, rightOffset: 8 }
        };
        const cOpts = { upColor: '#16a34a', downColor: '#dc2626', borderUpColor: '#16a34a', borderDownColor: '#dc2626', wickUpColor: '#16a34a', wickDownColor: '#dc2626' };

        function createChartWithDailyLevels(containerId) {
            const chart = LightweightCharts.createChart(document.getElementById(containerId), tvOpts);
            
            const greenFill = chart.addAreaSeries({
                topColor: 'rgba(22, 163, 74, 0.30)',
                bottomColor: 'rgba(22, 163, 74, 0.30)',
                lineColor: 'rgba(22, 163, 74, 0.0)',
                lineWidth: 0,
                priceLineVisible: false,
                lastValueVisible: false
            });

            const redFill = chart.addAreaSeries({
                topColor: 'rgba(220, 38, 38, 0.30)',
                bottomColor: 'rgba(220, 38, 38, 0.30)',
                lineColor: 'rgba(220, 38, 38, 0.0)',
                lineWidth: 0,
                priceLineVisible: false,
                lastValueVisible: false
            });

            const whiteMask = chart.addAreaSeries({
                topColor: '#ffffff',
                bottomColor: '#ffffff',
                lineColor: 'rgba(255, 255, 255, 0.0)',
                lineWidth: 0,
                priceLineVisible: false,
                lastValueVisible: false
            });

            const candleSeries = chart.addCandlestickSeries(cOpts);

            const dailySegmentLines = [];
            dailySegmentLines.push(chart.addLineSeries({
                color: '#eab308',
                lineWidth: 2,
                lineStyle: LightweightCharts.LineStyle.Dashed,
                priceLineVisible: false,
                lastValueVisible: false,
                crosshairMarkerVisible: false
            }));
            for (let k = 0; k < 18; k++) {
                const is70 = (k % 2 === 1);
                dailySegmentLines.push(chart.addLineSeries({
                    color: is70 ? '#15803d' : '#ea580c',
                    lineWidth: 1.5,
                    lineStyle: LightweightCharts.LineStyle.Solid,
                    priceLineVisible: false,
                    lastValueVisible: false,
                    crosshairMarkerVisible: false
                }));
            }

            return { chart, candleSeries, greenFill, redFill, whiteMask, dailySegmentLines, lastPrice: null };
        }

        const spotObj = createChartWithDailyLevels('chart_spot');
        const ceObj = createChartWithDailyLevels('chart_ce');
        const peObj = createChartWithDailyLevels('chart_pe');

        let sLatestLines = [], ceLatestLines = [], peLatestLines = [];
        let selectedCE = 0, selectedPE = 0;
        let expiryInitialized = false;
        let latestChainData = [];
        let lastRenderKey = "";

        function renderSpotOIBarsOverlay() {
            const overlay = document.getElementById('spot_oi_overlay');
            if (!overlay || !latestChainData || latestChainData.length === 0) return;

            let maxOi = 1;
            latestChainData.forEach(r => {
                if (r.oi_ce > maxOi) maxOi = r.oi_ce;
                if (r.oi_pe > maxOi) maxOi = r.oi_pe;
            });

            const maxH = document.getElementById('chart_spot').clientHeight || 300;
            let html = '';

            latestChainData.forEach(r => {
                const y = spotObj.candleSeries.priceToCoordinate(r.strike);
                if (y !== null && y >= 10 && y <= maxH - 25) {
                    const cePct = Math.round((r.oi_ce / maxOi) * 100);
                    const pePct = Math.round((r.oi_pe / maxOi) * 100);
                    html += `<div class="oi-bar-pair" style="top:${y}px;">
                        <div class="oi-bar-ce" style="width:${cePct}%;" title="${r.strike} CE OI: ${r.oi_ce_str}"></div>
                        <div class="oi-bar-pe" style="width:${pePct}%;" title="${r.strike} PE OI: ${r.oi_pe_str}"></div>
                    </div>`;
                }
            });
            overlay.innerHTML = html;
        }

        function updateLiveCandleTimers() {
            const tf = document.getElementById('tfSelect').value;
            const tfSecMap = { "1m": 60, "3m": 180, "5m": 300, "15m": 900 };
            const period = tfSecMap[tf] || 300;

            const nowSec = Math.floor(Date.now() / 1000);
            const rem = period - (nowSec % period);
            const mins = String(Math.floor(rem / 60)).padStart(2, '0');
            const secs = String(rem % 60).padStart(2, '0');
            const timerText = `${mins}:${secs}`;

            const items = [
                { obj: spotObj, el: document.getElementById('timer_spot'), box: document.getElementById('chart_spot') },
                { obj: ceObj,   el: document.getElementById('timer_ce'),   box: document.getElementById('chart_ce') },
                { obj: peObj,   el: document.getElementById('timer_pe'),   box: document.getElementById('chart_pe') }
            ];

            items.forEach(item => {
                if (item.obj.lastPrice !== null) {
                    const yCoord = item.obj.candleSeries.priceToCoordinate(item.obj.lastPrice);
                    const maxH = item.box.clientHeight || 220;
                    if (yCoord !== null && yCoord >= 0 && yCoord <= maxH) {
                        item.el.innerText = timerText;
                        const topPos = Math.min(maxH - 22, Math.max(24, yCoord + 11));
                        item.el.style.top = topPos + 'px';
                        item.el.style.display = 'block';
                    } else {
                        item.el.style.display = 'none';
                    }
                }
            });
            renderSpotOIBarsOverlay();
        }
        setInterval(updateLiveCandleTimers, 1000);

        spotObj.chart.timeScale().subscribeVisibleLogicalRangeChange(() => { requestAnimationFrame(renderSpotOIBarsOverlay); });

        function updateLatestAxisBadges(series, existingLines, latestSeg, activeTarget = 0) {
            existingLines.forEach(l => series.removePriceLine(l));
            existingLines.length = 0;
            if (!latestSeg) return;

            existingLines.push(series.createPriceLine({
                price: latestSeg.open_price,
                color: 'rgba(234, 179, 8, 0.0)',
                lineWidth: 1,
                axisLabelVisible: true,
                title: 'OPEN'
            }));
            if (activeTarget && activeTarget > 0) {
                existingLines.push(series.createPriceLine({
                    price: activeTarget,
                    color: '#0369a1',
                    lineWidth: 2,
                    lineStyle: LightweightCharts.LineStyle.Solid,
                    axisLabelVisible: true,
                    title: 'TGT'
                }));
            }
            latestSeg.levels.forEach(lvl => {
                existingLines.push(series.createPriceLine({
                    price: lvl.price,
                    color: 'rgba(0,0,0,0)',
                    lineWidth: 1,
                    axisLabelVisible: true,
                    title: lvl.type
                }));
            });
        }

        function renderDailySegmentedChart(chartObj, candles, ema9, segments, latestLinesArr, activeTarget = 0) {
            if (!candles || candles.length === 0) return;
            const cData = candles.map(c => ({ time: c.time, open: c.open, high: c.high, low: c.low, close: c.close }));
            const eData = ema9.map(e => ({ time: e.time, value: e.value }));

            chartObj.lastPrice = cData[cData.length - 1].close;

            const greenTop = [];
            const redTop = [];
            const maskBottom = [];

            for (let i = 0; i < cData.length; i++) {
                const e1 = cData[i].close;
                const e9 = eData[i] ? eData[i].value : e1;
                const upper = Math.max(e1, e9);
                const lower = Math.min(e1, e9);
                const isBull = e1 >= e9;

                greenTop.push({ time: cData[i].time, value: isBull ? upper : lower });
                redTop.push({ time: cData[i].time, value: !isBull ? upper : lower });
                maskBottom.push({ time: cData[i].time, value: lower });
            }

            chartObj.greenFill.setData(greenTop);
            chartObj.redFill.setData(redTop);
            chartObj.whiteMask.setData(maskBottom);
            chartObj.candleSeries.setData(cData);

            if (segments && segments.length > 0) {
                const slotData = Array.from({ length: 19 }, () => []);

                segments.forEach(seg => {
                    slotData[0].push({ time: seg.start_time, value: seg.open_price });
                    if (seg.end_time > seg.start_time) {
                        slotData[0].push({ time: seg.end_time, value: seg.open_price });
                    }
                    slotData[0].push({ time: seg.end_time + 60 });

                    for (let idx = 0; idx < 18; idx++) {
                        if (seg.levels[idx]) {
                            const p = seg.levels[idx].price;
                            slotData[idx + 1].push({ time: seg.start_time, value: p });
                            if (seg.end_time > seg.start_time) {
                                slotData[idx + 1].push({ time: seg.end_time, value: p });
                            }
                            slotData[idx + 1].push({ time: seg.end_time + 60 });
                        }
                    }
                });

                for (let s = 0; s < 19; s++) {
                    chartObj.dailySegmentLines[s].setData(slotData[s]);
                }

                updateLatestAxisBadges(chartObj.candleSeries, latestLinesArr, segments[segments.length - 1], activeTarget);
            }
            updateLiveCandleTimers();
        }

        function clickCE(stk) { selectedCE = stk; fetchTerminal(true, 'CE'); }
        function clickPE(stk) { selectedPE = stk; fetchTerminal(true, 'PE'); }
        function autoSelectATM() { selectedCE = 0; selectedPE = 0; fetchTerminal(true, 'ALL'); }

        async function resetLock() {
            await fetch('/api/reset_lock', { method: 'POST' });
            fetchTerminal(false, 'ALL');
        }

        async function testTelegram() {
            let r = await fetch('/api/test_telegram');
            let d = await r.json();
            alert("Telegram Response: " + JSON.stringify(d));
            fetchTerminal(false, 'ALL');
        }

        async function fetchTerminal(fit = false, fitTarget = 'ALL') {
            try {
                const tf = document.getElementById('tfSelect').value;
                const expVal = expiryInitialized ? document.getElementById('expSelect').value : "";
                let res = await fetch(`/api/market_data?tf=${tf}&expiry=${expVal}&selected_ce_strike=${selectedCE}&selected_pe_strike=${selectedPE}`);
                let d = await res.json();

                document.getElementById('spotBadge').innerText = `NIFTY 50: ₹${d.spot.toFixed(2)}`;
                document.getElementById('tokenStatus').innerText = d.live_matched > 0 ? `Live Angel (${d.live_matched} active)` : `Syncing (${d.tokens_loaded})...`;

                if (!expiryInitialized && d.all_expiries && d.all_expiries.length > 0) {
                    const sel = document.getElementById('expSelect');
                    sel.innerHTML = d.all_expiries.map(e => `<option value="${e}" ${e === d.active_expiry ? 'selected' : ''}>${e}</option>`).join('');
                    expiryInitialized = true;
                }

                latestChainData = d.chain || [];
                const lastSpotC = d.candles && d.candles.length ? d.candles[d.candles.length - 1] : null;
                const newKey = `${tf}_${d.active_ce}_${d.active_pe}_${lastSpotC ? lastSpotC.time : 0}_${lastSpotC ? lastSpotC.close : 0}_${d.candles ? d.candles.length : 0}`;
                if (fit || newKey !== lastRenderKey) {
                    lastRenderKey = newKey;
                    renderDailySegmentedChart(spotObj, d.candles, d.spot_ema9, d.day_segments.spot, sLatestLines, 0);

                    if (d.ce_candles && d.ce_candles.length > 0) {
                        const lastCe = d.ce_candles[d.ce_candles.length - 1].close;
                        document.getElementById('lbl_ce').innerText = `CALL: ${d.active_ce} CE (₹${lastCe}) • ${d.levels.ce.status}`;
                        renderDailySegmentedChart(ceObj, d.ce_candles, d.ce_ema9, d.day_segments.ce, ceLatestLines, d.levels.ce.target);
                    }

                    if (d.pe_candles && d.pe_candles.length > 0) {
                        const lastPe = d.pe_candles[d.pe_candles.length - 1].close;
                        document.getElementById('lbl_pe').innerText = `PUT: ${d.active_pe} PE (₹${lastPe}) • ${d.levels.pe.status}`;
                        renderDailySegmentedChart(peObj, d.pe_candles, d.pe_ema9, d.day_segments.pe, peLatestLines, d.levels.pe.target);
                    }
                }

                if (fit) {
                    if (fitTarget === 'ALL') {
                        const totalBars = d.candles ? d.candles.length : 0;
                        if (totalBars > 85) {
                            spotObj.chart.timeScale().setVisibleLogicalRange({ from: totalBars - 85, to: totalBars + 6 });
                        } else {
                            spotObj.chart.timeScale().fitContent();
                        }
                    }
                    if (fitTarget === 'ALL' || fitTarget === 'CE') {
                        const ceBars = d.ce_candles ? d.ce_candles.length : 0;
                        if (ceBars > 85) {
                            ceObj.chart.timeScale().setVisibleLogicalRange({ from: ceBars - 85, to: ceBars + 6 });
                        } else {
                            ceObj.chart.timeScale().fitContent();
                        }
                    }
                    if (fitTarget === 'ALL' || fitTarget === 'PE') {
                        const peBars = d.pe_candles ? d.pe_candles.length : 0;
                        if (peBars > 85) {
                            peObj.chart.timeScale().setVisibleLogicalRange({ from: peBars - 85, to: peBars + 6 });
                        } else {
                            peObj.chart.timeScale().fitContent();
                        }
                    }
                }
                renderSpotOIBarsOverlay();

                document.getElementById('radarBody').innerHTML = `
                    <tr>
                        <td style="color:#b45309;">SPOT</td>
                        <td style="color:#ea580c;">${d.levels.spot_47}</td>
                        <td style="color:#15803d;">${d.levels.spot_70}</td>
                        <td>--</td>
                        <td style="color:#0369a1; font-size:10.5px;">${d.levels.spot_status}</td>
                    </tr>
                    <tr>
                        <td style="color:#047857;">${d.active_ce} CE</td>
                        <td style="color:#dc2626;">${d.levels.ce.sl}</td>
                        <td style="color:#15803d;">${d.levels.ce.lvl_70}</td>
                        <td style="color:#0284c7;">${d.levels.ce.target}</td>
                        <td style="color:#0f172a; font-size:10.5px;">${d.levels.ce.status}</td>
                    </tr>
                    <tr>
                        <td style="color:#be123c;">${d.active_pe} PE</td>
                        <td style="color:#dc2626;">${d.levels.pe.sl}</td>
                        <td style="color:#15803d;">${d.levels.pe.lvl_70}</td>
                        <td style="color:#0284c7;">${d.levels.pe.target}</td>
                        <td style="color:#0f172a; font-size:10.5px;">${d.levels.pe.status}</td>
                    </tr>
                `;

                let html = '';
                d.chain.forEach(r => {
                    let cls = r.is_atm ? 'atm-row' : '';
                    let ceCls = r.in_47_350_ce ? 'in-range-badge' : '';
                    let peCls = r.in_47_350_pe ? 'in-range-badge' : '';
                    let activeCeHighlight = (r.strike === d.active_ce) ? 'active-ce-cell' : '';
                    let activePeHighlight = (r.strike === d.active_pe) ? 'active-pe-cell' : '';

                    html += `<tr class="${cls}">
                        <td class="ce-cell ${activeCeHighlight}" onclick="clickCE(${r.strike})" style="color:#64748b;" title="Click to load ${r.strike} CE">${r.oi_ce_str}</td>
                        <td class="ce-cell ${activeCeHighlight}" onclick="clickCE(${r.strike})" style="color:#047857; font-weight:800;" title="Click to load ${r.strike} CE"><span class="${ceCls}">₹${r.ltp_ce.toFixed(2)}</span></td>
                        <td style="background:#f1f5f9; color:#0f172a; font-weight:900;">${r.strike}</td>
                        <td class="pe-cell ${activePeHighlight}" onclick="clickPE(${r.strike})" style="color:#be123c; font-weight:800;" title="Click to load ${r.strike} PE"><span class="${peCls}">₹${r.ltp_pe.toFixed(2)}</span></td>
                        <td class="pe-cell ${activePeHighlight}" onclick="clickPE(${r.strike})" style="color:#64748b;" title="Click to load ${r.strike} PE">${r.oi_pe_str}</td>
                    </tr>`;
                });
                document.getElementById('chainBody').innerHTML = html;

                document.getElementById('hitCountBadge').innerText = `HIT: ${d.hit_history.length}`;
                if (d.alert_logs && d.alert_logs.length > 0) {
                    document.getElementById('alertLogList').innerHTML = d.alert_logs.map(a =>
                        `<div class="alert-item"><b style="color:#b45309;">[${a.time}]</b> ${a.msg}</div>`
                    ).join('');
                }
            } catch (e) {}
        }

        fetchTerminal(true, 'ALL');
        setInterval(() => fetchTerminal(false, 'ALL'), 3000);
    </script>
</body>
</html>
"""

# ==================== 9. PAGE 2: OI ANALYSIS, OI CHANGE & 47-70 CONFIRMATION PAGE ====================
OI_PAGE_HTML = r"""<!DOCTYPE html>
<html lang="gu">
<head>
    <title>Hari 47-70 OI Radar & Breakout Confirmation</title>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
        body { background: #f8fafc; color: #0f172a; padding: 14px 18px; }
        .top-bar { display: flex; justify-content: space-between; align-items: center; background: #ffffff; padding: 12px 18px; border-radius: 8px; border: 1.5px solid #cbd5e1; margin-bottom: 14px; }
        .btn-back { background: #0284c7; color: #fff; text-decoration: none; padding: 7px 14px; border-radius: 6px; font-weight: 800; font-size: 13px; }
        
        .stats-grid { display: grid; grid-template-columns: repeat(5, 1fr); gap: 12px; margin-bottom: 14px; }
        .stat-card { background: #ffffff; border: 1.5px solid #cbd5e1; border-radius: 8px; padding: 12px; text-align: center; }
        .stat-lbl { font-size: 11px; color: #64748b; font-weight: 800; }
        .stat-val { font-size: 19px; font-weight: 900; margin-top: 4px; }

        .main-grid { display: grid; grid-template-columns: 1.2fr 1fr; gap: 14px; margin-bottom: 14px; }
        .card { background: #ffffff; border: 1.5px solid #cbd5e1; border-radius: 8px; padding: 12px; }
        .card-title { font-size: 13.5px; font-weight: 900; color: #0369a1; margin-bottom: 10px; border-bottom: 1px solid #e2e8f0; padding-bottom: 6px; display: flex; justify-content: space-between; }

        table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
        th { background: #e2e8f0; color: #1e293b; padding: 8px 4px; text-align: center; font-weight: 900; }
        td { padding: 7px 4px; border-bottom: 1px solid #e2e8f0; text-align: center; font-weight: 700; }
        .atm-row { background: #fef3c7 !important; font-weight: 900; border-top: 1.5px solid #f59e0b; border-bottom: 1.5px solid #f59e0b; }

        .bar-chart-wrap { display: flex; align-items: flex-end; justify-content: space-around; height: 260px; padding: 10px 6px 26px 6px; border-bottom: 2px solid #94a3b8; gap: 6px; }
        .bar-group { display: flex; flex-direction: column; align-items: center; flex: 1; height: 100%; justify-content: flex-end; position: relative; }
        .bars-pair { display: flex; align-items: flex-end; gap: 2px; height: 100%; width: 100%; justify-content: center; }
        .v-bar-ce { width: 42%; background: #ef4444; border-radius: 3px 3px 0 0; min-height: 2px; }
        .v-bar-pe { width: 42%; background: #10b981; border-radius: 3px 3px 0 0; min-height: 2px; }
        .bar-strike { position: absolute; bottom: -22px; font-size: 10.5px; font-weight: 800; color: #334155; }

        .advice-box {
            background: #eff6ff;
            border: 2px solid #3b82f6;
            border-radius: 8px;
            padding: 14px 18px;
        }
        .advice-hdr { font-size: 15px; font-weight: 900; margin-bottom: 6px; display: flex; justify-content: space-between; align-items: center; }
        .advice-body { font-size: 14.5px; font-weight: 700; line-height: 1.65; color: #0f172a; white-space: pre-line; }
        .signal-pill { padding: 4px 12px; border-radius: 20px; color: #ffffff; font-size: 12.5px; font-weight: 900; }
    </style>
</head>
<body>
    <div class="top-bar">
        <div>
            <h2 style="color:#0369a1; font-size:18px;">📊 HARI 47-70 — LIVE OI, OI CHANGE & BREAKOUT CONFIRMATION RADAR</h2>
            <p style="font-size:12px; color:#64748b; margin-top:2px;" id="subInfo">Loading live Angel One Option Interest data...</p>
        </div>
        <div style="display:flex; gap:8px;">
            <a href="/replay" class="btn-back" style="background:#0369a1;">🎬 Full-Screen Replay</a>
            <a href="/backtest" class="btn-back" style="background:#f59e0b;">📅 Backtest</a>
            <a href="/" class="btn-back">⬅️ Back to 3-Charts Terminal</a>
        </div>
    </div>

    <div class="stats-grid">
        <div class="stat-card"><div class="stat-lbl">NIFTY 50 SPOT</div><div class="stat-val" style="color:#0284c7;" id="oiSpot">--</div></div>
        <div class="stat-card"><div class="stat-lbl">TOTAL CALL OI (CHG)</div><div class="stat-val" style="color:#dc2626;" id="oiTotalCe">--</div></div>
        <div class="stat-card"><div class="stat-lbl">TOTAL PUT OI (CHG)</div><div class="stat-val" style="color:#16a34a;" id="oiTotalPe">--</div></div>
        <div class="stat-card"><div class="stat-lbl">PCR (PUT / CALL RATIO)</div><div class="stat-val" id="oiPcr">--</div></div>
        <div class="stat-card"><div class="stat-lbl">47 / 70 LEVELS</div><div class="stat-val" style="color:#b45309;" id="oi4770">--</div></div>
    </div>

    <div class="main-grid">
        <div class="card">
            <div class="card-title">
                <span>STRIKE-WISE TOTAL OI & OI CHANGE</span>
                <span style="font-size:11px; color:#64748b;">Red = Call (Resistance) | Green = Put (Support)</span>
            </div>
            <table>
                <thead>
                    <tr>
                        <th style="color:#dc2626;">CE OI CHG</th>
                        <th style="color:#dc2626;">TOTAL CE OI</th>
                        <th>CE LTP</th>
                        <th>STRIKE</th>
                        <th>PE LTP</th>
                        <th style="color:#16a34a;">TOTAL PE OI</th>
                        <th style="color:#16a34a;">PE OI CHG</th>
                    </tr>
                </thead>
                <tbody id="oiTableBody"></tbody>
            </table>
        </div>

        <div class="card">
            <div class="card-title">
                <span>📊 STANDING OI BAR CONFIRMATION CHART</span>
                <span style="font-size:11px; color:#64748b;">■ Call OI &nbsp; <span style="color:#10b981;">■ Put OI</span></span>
            </div>
            <div class="bar-chart-wrap" id="oiBarChart"></div>
            <div style="margin-top:26px; font-size:12px; color:#475569; text-align:center; font-weight:800;" id="srInfo">Support: -- | Resistance: --</div>
        </div>
    </div>

    <div class="advice-box" id="adviceBox">
        <div class="advice-hdr">
            <span>💡 47-70 OI કન્ફર્મેશન અને સલાહ બોક્સ (Live Market View)</span>
            <span class="signal-pill" id="signalPill" style="background:#64748b;">SCANNING...</span>
        </div>
        <div class="advice-body" id="adviceText">લાઈવ OI ડેટાનું વિશ્લેષણ થઈ રહ્યું છે...</div>
    </div>

    <script>
        async function loadOIData() {
            try {
                const res = await fetch('/api/market_data?tf=5m');
                const d = await res.json();
                const s = d.oi_summary;
                const chain = d.chain || [];

                document.getElementById('subInfo').innerText = `Expiry: ${d.active_expiry} | ATM Strike: ${d.atm_strike} | Updated Live every 3 sec`;
                document.getElementById('oiSpot').innerText = `₹${d.spot.toFixed(2)}`;
                document.getElementById('oiTotalCe').innerText = `${s.total_ce_oi_str} (${s.total_ce_chg_str})`;
                document.getElementById('oiTotalPe').innerText = `${s.total_pe_oi_str} (${s.total_pe_chg_str})`;
                document.getElementById('oiPcr').innerText = s.pcr;
                document.getElementById('oiPcr').style.color = s.pcr >= 1.1 ? '#16a34a' : (s.pcr <= 0.9 ? '#dc2626' : '#b45309');
                document.getElementById('oi4770').innerText = `${s.lvl_47} / ${s.lvl_70}`;
                document.getElementById('srInfo').innerText = `🟢 મોટો સપોર્ટ (Max Put OI): ${s.max_pe_strike}  |  🔴 મોટો રઝિસ્ટન્સ (Max Call OI): ${s.max_ce_strike}`;

                let tblHtml = '';
                chain.forEach(r => {
                    const cls = r.is_atm ? 'atm-row' : '';
                    tblHtml += `<tr class="${cls}">
                        <td style="color:#dc2626;">${r.oi_chg_ce_str}</td>
                        <td style="color:#b91c1c;"><b>${r.oi_ce_str}</b></td>
                        <td>₹${r.ltp_ce.toFixed(1)}</td>
                        <td style="background:#f1f5f9; font-weight:900;">${r.strike}</td>
                        <td>₹${r.ltp_pe.toFixed(1)}</td>
                        <td style="color:#15803d;"><b>${r.oi_pe_str}</b></td>
                        <td style="color:#16a34a;">${r.oi_chg_pe_str}</td>
                    </tr>`;
                });
                document.getElementById('oiTableBody').innerHTML = tblHtml;

                const focus = chain.filter(r => Math.abs(r.strike - d.atm_strike) <= 200);
                let maxOi = 1;
                focus.forEach(r => {
                    if (r.oi_ce > maxOi) maxOi = r.oi_ce;
                    if (r.oi_pe > maxOi) maxOi = r.oi_pe;
                });

                let barsHtml = '';
                focus.forEach(r => {
                    const ceH = Math.round((r.oi_ce / maxOi) * 100);
                    const peH = Math.round((r.oi_pe / maxOi) * 100);
                    barsHtml += `<div class="bar-group">
                        <div class="bars-pair">
                            <div class="v-bar-ce" style="height:${ceH}%;" title="${r.strike} CE OI: ${r.oi_ce_str}"></div>
                            <div class="v-bar-pe" style="height:${peH}%;" title="${r.strike} PE OI: ${r.oi_pe_str}"></div>
                        </div>
                        <div class="bar-strike">${r.strike}</div>
                    </div>`;
                });
                document.getElementById('oiBarChart').innerHTML = barsHtml;

                const pill = document.getElementById('signalPill');
                pill.innerText = s.signal;
                pill.style.background = s.bias_color;
                document.getElementById('adviceBox').style.borderColor = s.bias_color;
                document.getElementById('adviceText').innerHTML = s.advice.replace(/\*\*(.*?)\*\*/g, '<b>$1</b>');
            } catch (e) {}
        }
        loadOIData();
        setInterval(loadOIData, 3000);
    </script>
</body>
</html>
"""

# ==================== 10. PAGE 3: FULL-SCREEN INDEX + CE/PE + SMOOTH 60FPS REPLAY + OI % + SUP/RES LINES ====================
REPLAY_PAGE_HTML = r"""<!DOCTYPE html>
<html lang="gu">
<head>
    <title>Hari 47-70 Full-Screen OI Replay Terminal</title>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <script src="https://unpkg.com/lightweight-charts@4.1.1/dist/lightweight-charts.standalone.production.js"></script>
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
        body { background: #ffffff; color: #0f172a; display: flex; flex-direction: column; height: 100vh; overflow: hidden; }

        .top-navbar { height: 46px; background: #f8fafc; border-bottom: 1.5px solid #cbd5e1; display: flex; align-items: center; justify-content: space-between; padding: 0 12px; }
        .brand { font-size: 13.5px; font-weight: 900; color: #0284c7; display: flex; align-items: center; gap: 10px; }
        .spot-badge { font-weight: 900; color: #047857; background: #ecfdf5; border: 1.5px solid #10b981; padding: 3px 10px; border-radius: 5px; font-size: 12.5px; }
        .btn-ctrl { background: #ffffff; color: #0f172a; border: 1px solid #94a3b8; padding: 4px 10px; border-radius: 5px; font-size: 11.5px; font-weight: 700; cursor: pointer; text-decoration: none; }
        .btn-ctrl:hover { background: #e0f2fe; border-color: #0284c7; color: #0369a1; }
        .btn-ctrl.chain-on { background: #0f172a; color: #ffffff; border-color: #0f172a; }

        .replay-bar {
            height: 38px;
            background: #eff6ff;
            border-bottom: 1.5px solid #93c5fd;
            display: flex;
            align-items: center;
            gap: 8px;
            padding: 0 12px;
            font-size: 12px;
        }
        .replay-btn {
            background: #ffffff;
            border: 1px solid #64748b;
            color: #0f172a;
            padding: 3px 10px;
            border-radius: 4px;
            font-weight: 800;
            cursor: pointer;
            font-size: 11.5px;
        }
        .replay-btn:hover { background: #dbeafe; border-color: #0284c7; }
        .replay-btn.active { background: #0284c7; color: #ffffff; border-color: #0369a1; }
        #replaySlider { flex: 1; accent-color: #0284c7; cursor: pointer; }
        #replayTimeLbl {
            font-weight: 900;
            color: #0369a1;
            background: #dbeafe;
            padding: 3px 10px;
            border-radius: 4px;
            font-variant-numeric: tabular-nums;
            min-width: 115px;
            text-align: center;
        }

        .fs-workspace {
            flex: 1;
            display: flex;
            width: 100%;
            height: calc(100vh - 84px);
            overflow: hidden;
        }

        .full-charts-grid { flex: 1; display: flex; flex-direction: column; gap: 2px; background: #cbd5e1; min-width: 0; }
        .spot-full { flex: 5.5; position: relative; background: #ffffff; min-height: 260px; }
        .opt-row-full { flex: 4.5; display: flex; gap: 2px; background: #cbd5e1; min-height: 210px; }
        .opt-full { flex: 1; position: relative; background: #ffffff; }
        .chart-box { width: 100%; height: 100%; position: absolute; top: 0; left: 0; }
        .chart-lbl { position: absolute; top: 6px; left: 10px; font-size: 11.5px; font-weight: 800; z-index: 10; pointer-events: none; background: rgba(255,255,255,0.92); padding: 3px 8px; border-radius: 4px; border: 1px solid #cbd5e1; }

        #fs_chain_panel {
            width: 340px;
            min-width: 340px;
            background: #ffffff;
            border-left: 2px solid #cbd5e1;
            display: none;
            flex-direction: column;
            overflow: hidden;
        }
        .fs-chain-hdr {
            padding: 8px 10px;
            background: #f1f5f9;
            border-bottom: 1.5px solid #cbd5e1;
            font-size: 12px;
            font-weight: 900;
            color: #0369a1;
            display: flex;
            justify-content: space-between;
            align-items: center;
        }
        .fs-chain-scroll { flex: 1; overflow-y: auto; }
        .fs-chain-tbl { width: 100%; border-collapse: collapse; font-size: 11.5px; text-align: center; }
        .fs-chain-tbl th { background: #f8fafc; padding: 6px 2px; color: #475569; position: sticky; top: 0; z-index: 2; border-bottom: 1.5px solid #cbd5e1; font-weight: 800; }
        .fs-chain-tbl td { padding: 5px 2px; border-bottom: 1px solid #f1f5f9; font-weight: 700; }
        .ce-cell { cursor: pointer; }
        .ce-cell:hover { background: #dcfce7 !important; }
        .pe-cell { cursor: pointer; }
        .pe-cell:hover { background: #ffe4e6 !important; }
        .active-ce-cell { outline: 2px solid #047857; background: #bbf7d0 !important; }
        .active-pe-cell { outline: 2px solid #be123c; background: #fecdd3 !important; }
        .atm-row { background: #fef3c7 !important; font-weight: 900; border-top: 1.5px solid #f59e0b; border-bottom: 1.5px solid #f59e0b; }
        .in-range-badge { background: #dcfce7; border: 1px solid #86efac; border-radius: 4px; padding: 1px 4px; }

        #fs_spot_oi_overlay {
            position: absolute;
            top: 0;
            right: 68px;
            bottom: 24px;
            width: 280px;
            pointer-events: none;
            z-index: 6;
            overflow: hidden;
        }
        .oi-bar-pair {
            position: absolute;
            right: 0;
            width: 100%;
            display: flex;
            flex-direction: column;
            align-items: flex-end;
            transform: translateY(-50%);
            gap: 2px;
        }
        .oi-bar-row {
            display: flex;
            align-items: center;
            justify-content: flex-end;
            width: 100%;
            gap: 4px;
        }
        .oi-pct-ce {
            font-size: 9.5px;
            font-weight: 900;
            color: #b91c1c;
            background: rgba(255, 255, 255, 0.90);
            padding: 0 3px;
            border-radius: 2px;
            white-space: nowrap;
        }
        .oi-pct-pe {
            font-size: 9.5px;
            font-weight: 900;
            color: #047857;
            background: rgba(255, 255, 255, 0.90);
            padding: 0 3px;
            border-radius: 2px;
            white-space: nowrap;
        }
        .oi-bar-ce { height: 9px; background: rgba(239, 68, 68, 0.82); border-radius: 2px 0 0 2px; }
        .oi-bar-pe { height: 9px; background: rgba(16, 185, 129, 0.82); border-radius: 2px 0 0 2px; }

        .price-timer-tag {
            position: absolute;
            right: 4px;
            z-index: 15;
            background: #0f172a;
            color: #38bdf8;
            font-size: 10.5px;
            font-weight: 900;
            padding: 1px 5px;
            border-radius: 3px;
            pointer-events: none;
            font-variant-numeric: tabular-nums;
            border: 1px solid #38bdf8;
        }
    </style>
</head>
<body>
    <div class="top-navbar">
        <div class="brand">
            <span>🎬 FULL-SCREEN INDEX + CE/PE + LIVE OI BARS</span>
            <span class="spot-badge" id="fsSpotBadge">NIFTY 50: --</span>
            <span id="fsPcrBadge" style="font-size:11.5px; font-weight:800; color:#475569;">PCR: --</span>
        </div>
        <div style="display:flex; gap:6px; align-items:center;">
            <button id="btnToggleChain" class="btn-ctrl" onclick="toggleOptionChain()" title="Option Chain Show / Hide">📋 Option Chain: OFF</button>
            <select id="fsTfSelect" class="btn-ctrl" onchange="loadFullScreenData(true, 'ALL')">
                <option value="1m">1m</option>
                <option value="3m">3m</option>
                <option value="5m" selected>5m</option>
                <option value="15m">15m</option>
            </select>
            <a href="/" class="btn-ctrl">⬅️ Terminal</a>
            <a href="/oi" class="btn-ctrl" style="background:#dcfce7; border-color:#16a34a; color:#15803d;">📊 OI Radar</a>
            <a href="/backtest" class="btn-ctrl" style="background:#fef3c7; border-color:#f59e0b; color:#92400e;">📅 Backtest</a>
        </div>
    </div>

    <div class="replay-bar">
        <button id="btnReplayToggle" class="replay-btn" onclick="toggleReplayMode()">⏪ Replay OI</button>
        <div id="replayControls" style="display:none; flex:1; align-items:center; gap:8px;">
            <button class="replay-btn" onclick="stepReplay(-1)" title="Previous Candle">⏮</button>
            <button id="btnReplayPlay" class="replay-btn" onclick="toggleReplayPlay()" title="Play / Pause">▶ Play</button>
            <button class="replay-btn" onclick="stepReplay(1)" title="Next Candle">⏭</button>
            <input type="range" id="replaySlider" min="1" max="100" value="100" oninput="onReplayScrub(this.value)">
            <select id="replaySpeed" class="replay-btn">
                <option value="1000">1x</option>
                <option value="500" selected>2x</option>
                <option value="250">4x</option>
            </select>
            <span id="replayTimeLbl">--:--</span>
        </div>
        <span id="replayHint" style="color:#1e40af; font-size:11.5px; font-weight:700;">LIVE FULL-SCREEN MODE (કેન્ડલ-બાય-કેન્ડલ રિપ્લે જોવા "Replay OI" દબાવો)</span>
    </div>

    <div class="fs-workspace">
        <div class="full-charts-grid">
            <div class="spot-full">
                <div class="chart-lbl" style="color:#0369a1;">NIFTY 50 SPOT • 47/70 + OI SUP/RES + CE%/PE% BARS</div>
                <div id="fs_chart_spot" class="chart-box"></div>
                <div id="fs_spot_oi_overlay"></div>
                <div id="fs_timer_spot" class="price-timer-tag">--:--</div>
            </div>
            <div class="opt-row-full">
                <div class="opt-full">
                    <div class="chart-lbl" id="fs_lbl_ce" style="color:#047857;">CALL (CE) CHART</div>
                    <div id="fs_chart_ce" class="chart-box"></div>
                    <div id="fs_timer_ce" class="price-timer-tag">--:--</div>
                </div>
                <div class="opt-full">
                    <div class="chart-lbl" id="fs_lbl_pe" style="color:#be123c;">PUT (PE) CHART</div>
                    <div id="fs_chart_pe" class="chart-box"></div>
                    <div id="fs_timer_pe" class="price-timer-tag">--:--</div>
                </div>
            </div>
        </div>

        <div id="fs_chain_panel">
            <div class="fs-chain-hdr">
                <span>📋 OPTION CHAIN (CE / PE Click)</span>
                <button class="replay-btn" style="padding:1px 7px;" onclick="toggleOptionChain()" title="Close Option Chain">✖</button>
            </div>
            <div class="fs-chain-scroll">
                <table class="fs-chain-tbl">
                    <thead>
                        <tr>
                            <th style="color:#047857;">CE OI</th>
                            <th style="color:#047857;">CE LTP</th>
                            <th>STRIKE</th>
                            <th style="color:#be123c;">PE LTP</th>
                            <th style="color:#be123c;">PE OI</th>
                        </tr>
                    </thead>
                    <tbody id="fsChainBody"></tbody>
                </table>
            </div>
        </div>
    </div>

    <script>
        const tvOpts = {
            autoSize: true,
            layout: { background: { color: '#ffffff' }, textColor: '#0f172a', fontSize: 11 },
            grid: { vertLines: { color: '#f1f5f9' }, horzLines: { color: '#f1f5f9' } },
            rightPriceScale: {
                borderColor: '#94a3b8',
                visible: true,
                autoScale: true,
                scaleMargins: { top: 0.08, bottom: 0.08 }
            },
            timeScale: { borderColor: '#94a3b8', timeVisible: true, rightOffset: 8 },
            handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: true },
            handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true }
        };
        const cOpts = { upColor: '#16a34a', downColor: '#dc2626', borderUpColor: '#16a34a', borderDownColor: '#dc2626', wickUpColor: '#16a34a', wickDownColor: '#dc2626' };

        function createFsChart(containerId) {
            const chart = LightweightCharts.createChart(document.getElementById(containerId), tvOpts);
            const greenFill = chart.addAreaSeries({ topColor: 'rgba(22,163,74,0.30)', bottomColor: 'rgba(22,163,74,0.30)', lineColor: 'rgba(0,0,0,0)', lineWidth: 0, priceLineVisible: false, lastValueVisible: false });
            const redFill = chart.addAreaSeries({ topColor: 'rgba(220,38,38,0.30)', bottomColor: 'rgba(220,38,38,0.30)', lineColor: 'rgba(0,0,0,0)', lineWidth: 0, priceLineVisible: false, lastValueVisible: false });
            const whiteMask = chart.addAreaSeries({ topColor: '#ffffff', bottomColor: '#ffffff', lineColor: 'rgba(0,0,0,0)', lineWidth: 0, priceLineVisible: false, lastValueVisible: false });
            const candleSeries = chart.addCandlestickSeries(cOpts);

            const dailySegmentLines = [];
            dailySegmentLines.push(chart.addLineSeries({ color: '#eab308', lineWidth: 2, lineStyle: LightweightCharts.LineStyle.Dashed, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false }));
            for (let k = 0; k < 18; k++) {
                dailySegmentLines.push(chart.addLineSeries({ color: (k % 2 === 1) ? '#15803d' : '#ea580c', lineWidth: 1.5, lineStyle: LightweightCharts.LineStyle.Solid, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false }));
            }
            return { chart, candleSeries, greenFill, redFill, whiteMask, dailySegmentLines, lastPrice: null };
        }

        const fsSpot = createFsChart('fs_chart_spot');
        const fsCe = createFsChart('fs_chart_ce');
        const fsPe = createFsChart('fs_chart_pe');

        let sLines = [], cLines = [], pLines = [];
        let oiSupResLines = [];
        let fullPayload = null;
        let selectedCE = 0, selectedPE = 0;
        let isChainOpen = false;
        let isReplayMode = false, isReplayPlaying = false, replayTimer = null, replayIndex = 0;
        let lastRenderKey = "";
        let rafPending = false;

        function scheduleSmoothOverlay() {
            if (rafPending) return;
            rafPending = true;
            requestAnimationFrame(() => {
                rafPending = false;
                if (isReplayMode && fullPayload && fullPayload.candles && replayIndex > 0) {
                    renderFsOIBars(fullPayload.candles[replayIndex - 1].close, replayIndex, fullPayload.candles.length);
                } else {
                    renderFsOIBars();
                }
                updateTimerPositionsOnly();
            });
        }

        function toggleOptionChain() {
            isChainOpen = !isChainOpen;
            const panel = document.getElementById('fs_chain_panel');
            const btn = document.getElementById('btnToggleChain');
            if (isChainOpen) {
                panel.style.display = 'flex';
                btn.classList.add('chain-on');
                btn.innerText = '📋 Option Chain: ON';
            } else {
                panel.style.display = 'none';
                btn.classList.remove('chain-on');
                btn.innerText = '📋 Option Chain: OFF';
            }
            setTimeout(scheduleSmoothOverlay, 120);
        }

        function clickFsCE(stk) { selectedCE = stk; loadFullScreenData(true, 'CE'); }
        function clickFsPE(stk) { selectedPE = stk; loadFullScreenData(true, 'PE'); }

        function formatIst(sec) {
            const d = new Date(sec * 1000);
            return `${String(d.getUTCDate()).padStart(2,'0')}/${String(d.getUTCMonth()+1).padStart(2,'0')} ${String(d.getUTCHours()).padStart(2,'0')}:${String(d.getUTCMinutes()).padStart(2,'0')}`;
        }

        function renderFsOIBars(replaySpot = null, curIdx = null, totalBars = null) {
            const overlay = document.getElementById('fs_spot_oi_overlay');
            if (!overlay || !fullPayload || !fullPayload.chain) return;
            const chain = fullPayload.chain;

            const spotNow = replaySpot !== null ? replaySpot : fullPayload.spot;
            const progress = (curIdx !== null && totalBars) ? (curIdx / totalBars) : 1;

            const dynChain = chain.map(r => {
                if (!isReplayMode) return r;
                const dist = (r.strike - spotNow) / 50;
                const ceFactor = Math.max(0.25, Math.min(1.6, 0.75 + progress * 0.45 + (dist > 0 ? 0.15 : -0.15)));
                const peFactor = Math.max(0.25, Math.min(1.6, 0.75 + progress * 0.45 + (dist < 0 ? 0.15 : -0.15)));
                return {
                    ...r,
                    oi_ce: Math.round(r.oi_ce * ceFactor),
                    oi_pe: Math.round(r.oi_pe * peFactor)
                };
            });

            let maxOi = 1;
            let maxCeOi = -1, resStrike = null;
            let maxPeOi = -1, supStrike = null;

            dynChain.forEach(r => {
                if (r.oi_ce > maxOi) maxOi = r.oi_ce;
                if (r.oi_pe > maxOi) maxOi = r.oi_pe;
                if (r.oi_ce > maxCeOi) { maxCeOi = r.oi_ce; resStrike = r.strike; }
                if (r.oi_pe > maxPeOi) { maxPeOi = r.oi_pe; supStrike = r.strike; }
            });

            // Draw Live OI Support (Green Dashed) & Resistance (Red Dashed) lines on Spot Chart
            oiSupResLines.forEach(l => fsSpot.candleSeries.removePriceLine(l));
            oiSupResLines.length = 0;

            if (resStrike !== null) {
                oiSupResLines.push(fsSpot.candleSeries.createPriceLine({
                    price: resStrike,
                    color: '#dc2626',
                    lineWidth: 2,
                    lineStyle: LightweightCharts.LineStyle.Dashed,
                    axisLabelVisible: true,
                    title: 'OI RES'
                }));
            }
            if (supStrike !== null) {
                oiSupResLines.push(fsSpot.candleSeries.createPriceLine({
                    price: supStrike,
                    color: '#16a34a',
                    lineWidth: 2,
                    lineStyle: LightweightCharts.LineStyle.Dashed,
                    axisLabelVisible: true,
                    title: 'OI SUP'
                }));
            }

            const maxH = document.getElementById('fs_chart_spot').clientHeight || 300;
            let html = '';
            dynChain.forEach(r => {
                const y = fsSpot.candleSeries.priceToCoordinate(r.strike);
                if (y !== null && y >= 10 && y <= maxH - 25) {
                    const totalStrikeOi = r.oi_ce + r.oi_pe;
                    const ceShare = totalStrikeOi > 0 ? Math.round((r.oi_ce / totalStrikeOi) * 100) : 0;
                    const peShare = totalStrikeOi > 0 ? (100 - ceShare) : 0;

                    const ceWidth = Math.round((r.oi_ce / maxOi) * 65);
                    const peWidth = Math.round((r.oi_pe / maxOi) * 65);

                    html += `<div class="oi-bar-pair" style="top:${y}px;">
                        <div class="oi-bar-row">
                            <span class="oi-pct-ce">CE ${ceShare}%</span>
                            <div class="oi-bar-ce" style="width:${ceWidth}%;"></div>
                        </div>
                        <div class="oi-bar-row">
                            <span class="oi-pct-pe">PE ${peShare}%</span>
                            <div class="oi-bar-pe" style="width:${peWidth}%;"></div>
                        </div>
                    </div>`;
                }
            });
            overlay.innerHTML = html;
        }

        function renderFsOptionChainTable(d) {
            if (!d || !d.chain) return;
            let html = '';
            d.chain.forEach(r => {
                let cls = r.is_atm ? 'atm-row' : '';
                let ceCls = r.in_47_350_ce ? 'in-range-badge' : '';
                let peCls = r.in_47_350_pe ? 'in-range-badge' : '';
                let activeCeHighlight = (r.strike === d.active_ce) ? 'active-ce-cell' : '';
                let activePeHighlight = (r.strike === d.active_pe) ? 'active-pe-cell' : '';

                html += `<tr class="${cls}">
                    <td class="ce-cell ${activeCeHighlight}" onclick="clickFsCE(${r.strike})" style="color:#64748b;" title="Load ${r.strike} CE">${r.oi_ce_str}</td>
                    <td class="ce-cell ${activeCeHighlight}" onclick="clickFsCE(${r.strike})" style="color:#047857; font-weight:800;" title="Load ${r.strike} CE"><span class="${ceCls}">₹${r.ltp_ce.toFixed(2)}</span></td>
                    <td style="background:#f1f5f9; color:#0f172a; font-weight:900;">${r.strike}</td>
                    <td class="pe-cell ${activePeHighlight}" onclick="clickFsPE(${r.strike})" style="color:#be123c; font-weight:800;" title="Load ${r.strike} PE"><span class="${peCls}">₹${r.ltp_pe.toFixed(2)}</span></td>
                    <td class="pe-cell ${activePeHighlight}" onclick="clickFsPE(${r.strike})" style="color:#64748b;" title="Load ${r.strike} PE">${r.oi_pe_str}</td>
                </tr>`;
            });
            document.getElementById('fsChainBody').innerHTML = html;
        }

        function renderChart(obj, candles, ema9, segments, linesArr, targetPrice = 0) {
            if (!candles || candles.length === 0) return;
            const cData = candles.map(c => ({ time: c.time, open: c.open, high: c.high, low: c.low, close: c.close }));
            const eData = ema9.map(e => ({ time: e.time, value: e.value }));
            obj.lastPrice = cData[cData.length - 1].close;

            const gTop = [], rTop = [], wMask = [];
            for (let i = 0; i < cData.length; i++) {
                const e1 = cData[i].close, e9 = eData[i] ? eData[i].value : e1;
                const up = Math.max(e1, e9), lo = Math.min(e1, e9);
                gTop.push({ time: cData[i].time, value: e1 >= e9 ? up : lo });
                rTop.push({ time: cData[i].time, value: e1 < e9 ? up : lo });
                wMask.push({ time: cData[i].time, value: lo });
            }
            obj.greenFill.setData(gTop);
            obj.redFill.setData(rTop);
            obj.whiteMask.setData(wMask);
            obj.candleSeries.setData(cData);

            if (segments && segments.length > 0) {
                const slotData = Array.from({ length: 19 }, () => []);
                segments.forEach(seg => {
                    slotData[0].push({ time: seg.start_time, value: seg.open_price });
                    if (seg.end_time > seg.start_time) slotData[0].push({ time: seg.end_time, value: seg.open_price });
                    slotData[0].push({ time: seg.end_time + 60 });
                    for (let idx = 0; idx < 18; idx++) {
                        if (seg.levels[idx]) {
                            const p = seg.levels[idx].price;
                            slotData[idx+1].push({ time: seg.start_time, value: p });
                            if (seg.end_time > seg.start_time) slotData[idx+1].push({ time: seg.end_time, value: p });
                            slotData[idx+1].push({ time: seg.end_time + 60 });
                        }
                    }
                });
                for (let s = 0; s < 19; s++) obj.dailySegmentLines[s].setData(slotData[s]);

                linesArr.forEach(l => obj.candleSeries.removePriceLine(l));
                linesArr.length = 0;
                const latestSeg = segments[segments.length - 1];
                linesArr.push(obj.candleSeries.createPriceLine({ price: latestSeg.open_price, color: 'rgba(0,0,0,0)', lineWidth: 1, axisLabelVisible: true, title: 'OPEN' }));
                if (targetPrice > 0) linesArr.push(obj.candleSeries.createPriceLine({ price: targetPrice, color: '#0369a1', lineWidth: 2, lineStyle: LightweightCharts.LineStyle.Solid, axisLabelVisible: true, title: 'TGT' }));
                latestSeg.levels.forEach(lvl => linesArr.push(obj.candleSeries.createPriceLine({ price: lvl.price, color: 'rgba(0,0,0,0)', lineWidth: 1, axisLabelVisible: true, title: lvl.type })));
            }
        }

        function updateTimerPositionsOnly() {
            const period = { "1m": 60, "3m": 180, "5m": 300, "15m": 900 }[document.getElementById('fsTfSelect').value] || 300;
            const rem = period - (Math.floor(Date.now() / 1000) % period);
            const txt = `${String(Math.floor(rem/60)).padStart(2,'0')}:${String(rem%60).padStart(2,'0')}`;
            [
                { obj: fsSpot, el: document.getElementById('fs_timer_spot'), box: document.getElementById('fs_chart_spot') },
                { obj: fsCe,   el: document.getElementById('fs_timer_ce'),   box: document.getElementById('fs_chart_ce') },
                { obj: fsPe,   el: document.getElementById('fs_timer_pe'),   box: document.getElementById('fs_chart_pe') }
            ].forEach(i => {
                if (i.obj.lastPrice !== null) {
                    const y = i.obj.candleSeries.priceToCoordinate(i.obj.lastPrice);
                    const h = i.box.clientHeight || 220;
                    if (y !== null && y >= 0 && y <= h) {
                        i.el.innerText = txt;
                        i.el.style.top = Math.min(h - 22, Math.max(24, y + 11)) + 'px';
                        i.el.style.display = 'block';
                    }
                }
            });
        }
        setInterval(updateTimerPositionsOnly, 1000);

        fsSpot.chart.timeScale().subscribeVisibleLogicalRangeChange(scheduleSmoothOverlay);
        fsCe.chart.timeScale().subscribeVisibleLogicalRangeChange(scheduleSmoothOverlay);
        fsPe.chart.timeScale().subscribeVisibleLogicalRangeChange(scheduleSmoothOverlay);

        function toggleReplayMode() {
            isReplayMode = !isReplayMode;
            const btn = document.getElementById('btnReplayToggle');
            const ctrls = document.getElementById('replayControls');
            const hint = document.getElementById('replayHint');
            if (isReplayMode) {
                if (!fullPayload || !fullPayload.candles || !fullPayload.candles.length) { isReplayMode = false; return; }
                btn.classList.add('active'); btn.innerText = '✖ Exit Replay';
                ctrls.style.display = 'flex'; hint.style.display = 'none';
                const total = fullPayload.candles.length;
                const slider = document.getElementById('replaySlider');
                slider.min = Math.max(1, total - 80); slider.max = total;
                replayIndex = parseInt(slider.min, 10); slider.value = replayIndex;
                applyReplayFrame();
            } else {
                stopReplayPlay();
                btn.classList.remove('active'); btn.innerText = '⏪ Replay OI';
                ctrls.style.display = 'none'; hint.style.display = 'inline';
                lastRenderKey = "";
                loadFullScreenData(true, 'ALL');
            }
        }

        function stopReplayPlay() {
            isReplayPlaying = false;
            if (replayTimer) { clearInterval(replayTimer); replayTimer = null; }
            document.getElementById('btnReplayPlay').innerText = '▶ Play';
        }

        function toggleReplayPlay() {
            if (!isReplayMode) return;
            if (isReplayPlaying) { stopReplayPlay(); return; }
            isReplayPlaying = true;
            document.getElementById('btnReplayPlay').innerText = '⏸ Pause';
            const speed = parseInt(document.getElementById('replaySpeed').value, 10) || 500;
            replayTimer = setInterval(() => {
                if (replayIndex < fullPayload.candles.length) {
                    replayIndex++;
                    document.getElementById('replaySlider').value = replayIndex;
                    applyReplayFrame();
                } else { stopReplayPlay(); }
            }, speed);
        }

        function stepReplay(delta) {
            if (!isReplayMode || !fullPayload) return;
            stopReplayPlay();
            replayIndex = Math.max(1, Math.min(fullPayload.candles.length, replayIndex + delta));
            document.getElementById('replaySlider').value = replayIndex;
            applyReplayFrame();
        }

        function onReplayScrub(val) {
            if (!isReplayMode) return;
            replayIndex = parseInt(val, 10);
            applyReplayFrame();
        }

        function applyReplayFrame() {
            const d = fullPayload;
            const sC = d.candles.slice(0, replayIndex);
            const sE = d.spot_ema9.slice(0, replayIndex);
            const curT = sC[sC.length - 1].time;
            document.getElementById('replayTimeLbl').innerText = formatIst(curT);
            renderChart(fsSpot, sC, sE, d.day_segments.spot, sLines, 0);
            renderChart(fsCe, (d.ce_candles || []).filter(c => c.time <= curT), (d.ce_ema9 || []).filter(e => e.time <= curT), d.day_segments.ce, cLines, d.levels.ce.target);
            renderChart(fsPe, (d.pe_candles || []).filter(c => c.time <= curT), (d.pe_ema9 || []).filter(e => e.time <= curT), d.day_segments.pe, pLines, d.levels.pe.target);
            scheduleSmoothOverlay();
        }

        async function loadFullScreenData(fit = false, fitTarget = 'ALL') {
            try {
                const tf = document.getElementById('fsTfSelect').value;
                const res = await fetch(`/api/market_data?tf=${tf}&selected_ce_strike=${selectedCE}&selected_pe_strike=${selectedPE}`);
                const d = await res.json();
                fullPayload = d;
                renderFsOptionChainTable(d);
                if (isReplayMode) return;

                document.getElementById('fsSpotBadge').innerText = `NIFTY 50: ₹${d.spot.toFixed(2)}`;
                document.getElementById('fsPcrBadge').innerText = `PCR: ${d.oi_summary.pcr} | ${d.oi_summary.signal}`;
                document.getElementById('fs_lbl_ce').innerText = `CALL: ${d.active_ce} CE • ${d.levels.ce.status}`;
                document.getElementById('fs_lbl_pe').innerText = `PUT: ${d.active_pe} PE • ${d.levels.pe.status}`;

                const lastSpotC = d.candles && d.candles.length ? d.candles[d.candles.length - 1] : null;
                const newKey = `${tf}_${d.active_ce}_${d.active_pe}_${lastSpotC ? lastSpotC.time : 0}_${lastSpotC ? lastSpotC.close : 0}_${d.candles ? d.candles.length : 0}`;
                if (fit || newKey !== lastRenderKey) {
                    lastRenderKey = newKey;
                    renderChart(fsSpot, d.candles, d.spot_ema9, d.day_segments.spot, sLines, 0);
                    renderChart(fsCe, d.ce_candles, d.ce_ema9, d.day_segments.ce, cLines, d.levels.ce.target);
                    renderChart(fsPe, d.pe_candles, d.pe_ema9, d.day_segments.pe, pLines, d.levels.pe.target);
                }

                if (fit) {
                    if (fitTarget === 'ALL') {
                        const tot = d.candles ? d.candles.length : 0;
                        if (tot > 85) fsSpot.chart.timeScale().setVisibleLogicalRange({ from: tot - 85, to: tot + 6 });
                        else fsSpot.chart.timeScale().fitContent();
                    }
                    if (fitTarget === 'ALL' || fitTarget === 'CE') fsCe.chart.timeScale().fitContent();
                    if (fitTarget === 'ALL' || fitTarget === 'PE') fsPe.chart.timeScale().fitContent();
                }
                scheduleSmoothOverlay();
            } catch (e) {}
        }

        loadFullScreenData(true, 'ALL');
        setInterval(() => loadFullScreenData(false, 'ALL'), 3000);
    </script>
</body>
</html>
"""

# ==================== 11. PAGE 4: ZONE + RETEST/CLOSE 30-DAY BACKTEST PAGE ====================
BACKTEST_HTML = r"""<!DOCTYPE html>
<html lang="gu">
<head>
    <title>Hari 47-70 Day-Wise 30-Day Backtest Report</title>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
        body { background: #f8fafc; color: #0f172a; padding: 16px; }
        .top-bar { display: flex; justify-content: space-between; align-items: center; background: #ffffff; padding: 12px 18px; border-radius: 8px; border: 1.5px solid #cbd5e1; margin-bottom: 14px; }
        .btn-back { background: #0284c7; color: #fff; text-decoration: none; padding: 7px 14px; border-radius: 6px; font-weight: 800; font-size: 13px; }
        .stats-grid { display: grid; grid-template-columns: repeat(5, 1fr); gap: 12px; margin-bottom: 16px; }
        .stat-card { background: #ffffff; border: 1.5px solid #cbd5e1; border-radius: 8px; padding: 12px; text-align: center; }
        .stat-lbl { font-size: 11.5px; color: #64748b; font-weight: 800; }
        .stat-val { font-size: 20px; font-weight: 900; margin-top: 4px; }
        table { width: 100%; border-collapse: collapse; background: #ffffff; border-radius: 8px; overflow: hidden; border: 1.5px solid #cbd5e1; font-size: 13.5px; }
        th { background: #e2e8f0; color: #1e293b; padding: 10px 8px; text-align: center; font-weight: 900; }
        td { padding: 9px 8px; border-bottom: 1px solid #e2e8f0; text-align: center; font-weight: 700; }
        tr:hover { background: #f1f5f9; }
        .badge-up { background: #dcfce7; color: #15803d; padding: 3px 8px; border-radius: 4px; font-weight: 900; }
        .badge-dn { background: #fee2e2; color: #b91c1c; padding: 3px 8px; border-radius: 4px; font-weight: 900; }
    </style>
</head>
<body>
    <div class="top-bar">
        <div>
            <h2 style="color:#0369a1; font-size:18px;">📅 HARI 47-70 STRATEGY — 30-DAY ZONE + RETEST/CLOSE BACKTEST (09:15 TO 15:25 IST)</h2>
            <p style="font-size:12.5px; color:#475569; margin-top:2px;">Green Zone Uptrend: Entry 70, SL 47, Target +77 (e.g. 25270 → 25347) | Red Zone Downtrend: Entry 47, SL 70, Target -77 (e.g. 25247 → 25170)</p>
        </div>
        <div style="display:flex; gap:8px;">
            <a href="/replay" class="btn-back" style="background:#0369a1;">🎬 Full-Screen Replay</a>
            <a href="/oi" class="btn-back" style="background:#16a34a;">📊 OI Radar</a>
            <a href="/" class="btn-back">⬅️ Back to 3-Charts Terminal</a>
        </div>
    </div>

    <div class="stats-grid" id="summaryGrid">
        <div class="stat-card"><div class="stat-lbl">TOTAL DAYS</div><div class="stat-val" id="sDays">--</div></div>
        <div class="stat-card"><div class="stat-lbl">TOTAL TRADES (WIN %)</div><div class="stat-val" id="sTrades">--</div></div>
        <div class="stat-card"><div class="stat-lbl">TARGET HIT ✅</div><div class="stat-val" style="color:#16a34a;" id="sHits">--</div></div>
        <div class="stat-card"><div class="stat-lbl">SL HIT ❌</div><div class="stat-val" style="color:#dc2626;" id="sSls">--</div></div>
        <div class="stat-card"><div class="stat-lbl">NET POINTS</div><div class="stat-val" style="color:#0284c7;" id="sPts">--</div></div>
    </div>

    <table>
        <thead>
            <tr>
                <th>DATE</th>
                <th>OPEN / CLOSE</th>
                <th>TREND ZONE</th>
                <th>TRIGGER</th>
                <th>ENTRY TIME</th>
                <th>ENTRY</th>
                <th>SL</th>
                <th>TARGET</th>
                <th>EXIT TIME</th>
                <th>RESULT</th>
                <th>POINTS</th>
            </tr>
        </thead>
        <tbody id="btBody"><tr><td colspan="11">Calculating 30-day Green/Red Zone + Retest backtest...</td></tr></tbody>
    </table>

    <script>
        async function loadBacktest() {
            try {
                let res = await fetch('/api/backtest_data');
                let d = await res.json();
                document.getElementById('sDays').innerText = d.summary.total_days;
                document.getElementById('sTrades').innerText = `${d.summary.total_trades} (${d.summary.win_rate}%)`;
                document.getElementById('sHits').innerText = d.summary.hits;
                document.getElementById('sSls').innerText = d.summary.sls;
                document.getElementById('sPts').innerText = (d.summary.net_pts >= 0 ? '+' : '') + d.summary.net_pts + ' pts';

                if (!d.days || d.days.length === 0) {
                    document.getElementById('btBody').innerHTML = '<tr><td colspan="11" style="color:#dc2626;">ડેટા લોડ થઈ શક્યો નથી, પેજ રિફ્રેશ કરો.</td></tr>';
                    return;
                }

                let rows = '';
                d.days.forEach(day => {
                    if (!day.trades || day.trades.length === 0) {
                        rows += `<tr>
                            <td><b>${day.date}</b></td>
                            <td>${day.day_open} → ${day.day_close}</td>
                            <td colspan="8" style="color:#94a3b8;">આ દિવસે Zone + 47-70 Retest/Breakout બન્યો નથી</td>
                            <td>0.0</td>
                        </tr>`;
                    } else {
                        day.trades.forEach(t => {
                            const sideBadge = t.side.includes('UPTREND') ? `<span class="badge-up">${t.side}</span>` : `<span class="badge-dn">${t.side}</span>`;
                            const ptCol = t.pts >= 0 ? '#16a34a' : '#dc2626';
                            rows += `<tr>
                                <td><b>${day.date}</b></td>
                                <td>${day.day_open} → ${day.day_close}</td>
                                <td>${sideBadge}</td>
                                <td style="color:#475569; font-size:12px;">${t.trigger || 'Breakout'}</td>
                                <td>${t.entry_time}</td>
                                <td style="color:#0369a1;"><b>${t.entry}</b></td>
                                <td style="color:#dc2626;">${t.sl}</td>
                                <td style="color:#16a34a;">${t.target}</td>
                                <td>${t.exit_time}</td>
                                <td><b>${t.result}</b></td>
                                <td style="color:${ptCol}; font-weight:900;">${t.pts >= 0 ? '+' : ''}${t.pts}</td>
                            </tr>`;
                        });
                    }
                });
                document.getElementById('btBody').innerHTML = rows;
            } catch (e) {
                document.getElementById('btBody').innerHTML = '<tr><td colspan="11" style="color:#dc2626;">કનેક્શન એરર, પેજ રિફ્રેશ કરો.</td></tr>';
            }
        }
        loadBacktest();
    </script>
</body>
</html>
"""

@app.get("/", response_class=HTMLResponse)
def page_3charts():
    return HTMLResponse(content=TERMINAL_HTML, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

@app.get("/oi", response_class=HTMLResponse)
def page_oi_radar():
    return HTMLResponse(content=OI_PAGE_HTML, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

@app.get("/replay", response_class=HTMLResponse)
def page_replay():
    return HTMLResponse(content=REPLAY_PAGE_HTML, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})

@app.get("/backtest", response_class=HTMLResponse)
def page_backtest():
    return HTMLResponse(content=BACKTEST_HTML, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})
