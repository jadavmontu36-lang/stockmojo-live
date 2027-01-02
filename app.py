from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import HTMLResponse
from SmartApi import SmartConnect
from SmartApi.smartWebSocketV2 import SmartWebSocketV2
import asyncio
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
LAST_LOGIN_ATTEMPT = 0

def ensure_angel_login(force=False):
    global LAST_LOGIN_TIME, LAST_LOGIN_ATTEMPT
    now = time.time()
    if (not force) and (now - LAST_LOGIN_ATTEMPT) < 30:
        return
    if force or (now - LAST_LOGIN_TIME) > 14400:
        LAST_LOGIN_ATTEMPT = now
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
    "last_ws_tick_time": 0,
    "live_opt_cache": {},
    "oi_baseline": {},
    "oi_baseline_date": "",
    "spot_30d_candles": [],
    "spot_30d_time": 0,
    "opt_candle_cache": {}
}

# ==================== 2. 47-70 STRATEGY, SYNC, PRE-ALERT & GOLDEN TIME STATE ====================
STRATEGY_STATE = {
    "golden_time_enabled": True,
    "spot_status": "SCANNING",
    "spot_last_alert_key": "",
    "ce_active_trade": None,
    "pe_active_trade": None,
    "locked_ce_strike": 0,
    "locked_pe_strike": 0,
    "running_trades": [],
    "pre_alerts": [],
    "slab_strikes": [],
    "ce_watch_key": "",
    "pe_watch_key": "",
    "alert_logs": [],
    "hit_history": []
}

def get_current_ist_time():
    return datetime.datetime.utcnow() + datetime.timedelta(hours=5, minutes=30)

def is_in_golden_time():
    """Golden Time Windows: 09:45-11:30 and 12:30-13:15 IST."""
    ist_now = get_current_ist_time()
    mins = ist_now.hour * 60 + ist_now.minute
    return ((9 * 60 + 45) <= mins <= (11 * 60 + 30)) or ((12 * 60 + 30) <= mins <= (13 * 60 + 15))

def _send_telegram_sync(text_msg: str):
    try:
        url = f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage"
        payload = urllib.parse.urlencode({
            "chat_id": TELEGRAM_CHAT_ID,
            "text": text_msg,
            "parse_mode": "HTML"
        }).encode("utf-8")
        req = urllib.request.Request(url, data=payload, method="POST")
        with urllib.request.urlopen(req, timeout=8) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except Exception as e:
        return {"ok": False, "error": str(e)}

def send_telegram_alert(msg: str, unique_key: str = "", force_send: bool = False):
    ist_time = get_current_ist_time().strftime("%I:%M:%S %p")
    if unique_key and any(x.get("key") == unique_key for x in STRATEGY_STATE["alert_logs"][:25]):
        return

    if (not force_send) and STRATEGY_STATE["golden_time_enabled"] and (not is_in_golden_time()):
        return

    STRATEGY_STATE["alert_logs"].insert(0, {"time": ist_time, "msg": msg, "key": unique_key})
    if len(STRATEGY_STATE["alert_logs"]) > 40:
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
                if tok:
                    prev = CACHE_STORE["live_opt_cache"].get(tok, {})
                    final_ltp = ltp_val if ltp_val > 0 else float(prev.get("ltp") or 0.0)
                    final_oi = oi_val if oi_val > 0 else int(prev.get("oi") or 0)
                    if tok not in CACHE_STORE["oi_baseline"] and final_oi > 0:
                        CACHE_STORE["oi_baseline"][tok] = final_oi
                    oi_chg = final_oi - CACHE_STORE["oi_baseline"].get(tok, final_oi)
                    results[tok] = {"ltp": final_ltp, "oi": final_oi, "oi_chg": oi_chg}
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
    for chunk_idx in range(1):
        end_dt = ist_now
        start_dt = ist_now - datetime.timedelta(days=10)
        part = fetch_candle_range("99926000", interval_str, "NSE", start_dt, end_dt)
        if part:
            all_candles.extend(part)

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
    if cached and (now - cached["time"]) < 12.0:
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

# ==================== 4. SYNC ENTRY, PRE-ALERT, RUNNING TRADES & 70-147 / 170-247 ENGINE ====================
def evaluate_47_70_engine(spot, spot_ema_val, atm_strike, chain):
    s_base = math.floor(spot / 100.0) * 100
    s_47 = s_base + 47
    s_70 = s_base + 70

    is_uptrend = spot >= spot_ema_val
    spot_brk_70 = spot > s_70
    spot_brk_47 = spot < s_47

    if s_47 <= spot <= s_70:
        STRATEGY_STATE["spot_status"] = f"BOX ({s_47}-{s_70})"
    elif is_uptrend and spot_brk_70:
        STRATEGY_STATE["spot_status"] = f"GREEN ZONE >{s_70} (CE)"
    elif (not is_uptrend) and spot_brk_47:
        STRATEGY_STATE["spot_status"] = f"RED ZONE <{s_47} (PE)"
    else:
        STRATEGY_STATE["spot_status"] = "GREEN ZONE" if is_uptrend else "RED ZONE"

    pre_alerts_now = []
    slab_strikes = []

    def check_strike_slab(strike, side, ltp, oi_val, oi_chg):
        if ltp < 47.0 or ltp > 350.0:
            return
        b = math.floor(ltp / 100.0) * 100
        lvl_47 = b + 47.0
        lvl_70 = b + 70.0
        tgt_147 = b + 147.0
        dist_to_70 = round(lvl_70 - ltp, 1)

        if 0.1 <= dist_to_70 <= 3.5:
            pre_msg = f"⚡ તૈયાર રહો: {strike} {side} → {int(lvl_70)} (બાકી: {dist_to_70} pts)"
            pre_alerts_now.append({
                "strike": strike, "side": side, "ltp": round(ltp, 2),
                "target_70": int(lvl_70), "rem_pts": dist_to_70, "msg": pre_msg
            })
            send_telegram_alert(
                f"<b>⚡ PRE-ALERT: {strike} {side}</b>\n\n"
                f"<b>ENTRY  :  {int(lvl_70)}</b>\n"
                f"<b>SL         :  {int(lvl_47)}</b>\n"
                f"<b>TARGET :  {int(tgt_147)}</b>",
                f"PRE_{side}_{strike}_{int(lvl_70)}"
            )

        sync_ok = (spot_brk_70 and ltp > lvl_70) if side == "CE" else (spot_brk_47 and ltp > lvl_70)
        sync_label = "🔥 SYNC 70" if sync_ok else ("⏳ WAIT 70" if ltp <= lvl_70 else "⚠️ NO-SYNC")
        slab_name = f"{int(lvl_70)}→{int(tgt_147)}"
        rem_tgt = round(tgt_147 - ltp, 1) if ltp > lvl_70 else round(tgt_147 - lvl_70, 1)

        slab_strikes.append({
            "strike": strike, "side": side, "ltp": round(ltp, 2),
            "lvl_47": int(lvl_47), "lvl_70": int(lvl_70), "target": int(tgt_147),
            "slab": slab_name, "rem_pts": rem_tgt,
            "oi_str": f"{round(oi_val/100000, 2)}L" if oi_val > 0 else "--",
            "oi_chg_str": f"{round(oi_chg/100000, 2)}L" if oi_val > 0 else "--",
            "sync_ok": sync_ok, "sync_label": sync_label,
            "in_box": (lvl_47 <= ltp <= lvl_70), "above_70": (ltp > lvl_70)
        })

        existing = next((t for t in STRATEGY_STATE["running_trades"] if t["strike"] == strike and t["side"] == side), None)
        if existing:
            existing["ltp"] = round(ltp, 2)
            existing["pnl"] = round(ltp - existing["entry"], 1)
            existing["rem_pts"] = round(existing["target"] - ltp, 1)

            if ltp >= existing["target"]:
                ist_t = get_current_ist_time().strftime("%H:%M")
                STRATEGY_STATE["hit_history"].insert(0, {
                    "time": f"{existing['time']}→{ist_t}", "strike": f"{strike} {side}",
                    "slab": existing["slab"], "entry": existing["entry"], "exit": round(ltp, 2),
                    "pts": round(existing["target"] - existing["entry"], 1), "result": "TARGET HIT ✅"
                })
                send_telegram_alert(
                    f"<b>🏆 TARGET HIT: {strike} {side}</b>\n\n"
                    f"<b>ENTRY  :  {int(existing['entry'])}</b>\n"
                    f"<b>TARGET :  {int(existing['target'])} ✅</b>",
                    f"TGT_{side}_{strike}_{int(existing['target'])}", force_send=True
                )
                STRATEGY_STATE["running_trades"].remove(existing)
            elif ltp < existing["sl"]:
                ist_t = get_current_ist_time().strftime("%H:%M")
                STRATEGY_STATE["hit_history"].insert(0, {
                    "time": f"{existing['time']}→{ist_t}", "strike": f"{strike} {side}",
                    "slab": existing["slab"], "entry": existing["entry"], "exit": round(ltp, 2),
                    "pts": round(ltp - existing["entry"], 1), "result": "SL HIT ❌"
                })
                send_telegram_alert(
                    f"<b>❌ SL HIT: {strike} {side}</b>\n\n"
                    f"<b>ENTRY  :  {int(existing['entry'])}</b>\n"
                    f"<b>SL         :  {int(existing['sl'])} ❌</b>",
                    f"SL_{side}_{strike}_{int(existing['sl'])}", force_send=True
                )
                STRATEGY_STATE["running_trades"].remove(existing)
        else:
            if sync_ok and lvl_70 < ltp < (lvl_70 + 18.0) and tgt_147 <= 350.0 and len(STRATEGY_STATE["running_trades"]) < 4:
                if (not STRATEGY_STATE["golden_time_enabled"]) or is_in_golden_time():
                    STRATEGY_STATE["running_trades"].append({
                        "strike": strike, "side": side, "slab": slab_name,
                        "entry": round(ltp, 2), "ltp": round(ltp, 2),
                        "sl": lvl_47, "target": tgt_147, "pnl": 0.0,
                        "rem_pts": round(tgt_147 - ltp, 1),
                        "time": get_current_ist_time().strftime("%H:%M")
                    })
                    send_telegram_alert(
                        f"<b>🔥 {strike} {side}</b>\n\n"
                        f"<b>ENTRY  :  {int(lvl_70)}</b>\n"
                        f"<b>SL         :  {int(lvl_47)}</b>\n"
                        f"<b>TARGET :  {int(tgt_147)}</b>",
                        f"SYNC_{side}_{strike}_{int(lvl_70)}"
                    )

    for r in chain:
        check_strike_slab(r["strike"], "CE", r["ltp_ce"], r["oi_ce"], r["oi_chg_ce"])
        check_strike_slab(r["strike"], "PE", r["ltp_pe"], r["oi_pe"], r["oi_chg_pe"])

    STRATEGY_STATE["pre_alerts"] = pre_alerts_now
    STRATEGY_STATE["slab_strikes"] = sorted(slab_strikes, key=lambda x: (not x["sync_ok"], not x["above_70"], abs(x["strike"] - atm_strike)))

    def score_level_to_level(r, side):
        ltp = r["ltp_ce"] if side == "CE" else r["ltp_pe"]
        if ltp < 47.0 or ltp > 350.0:
            return (0, -9999)
        b = math.floor(ltp / 100.0) * 100
        lvl_70 = b + 70.0
        tgt_147 = b + 147.0
        sync_ok = (spot_brk_70 and ltp > lvl_70) if side == "CE" else (spot_brk_47 and ltp > lvl_70)
        if sync_ok and lvl_70 < ltp < tgt_147:
            return (3, -abs(ltp - (lvl_70 + 15.0)))
        if lvl_70 < ltp < tgt_147:
            return (2, -abs(ltp - (lvl_70 + 15.0)))
        if (b + 47.0) <= ltp <= lvl_70:
            return (1, -abs(ltp - lvl_70))
        return (0, -abs(r["strike"] - atm_strike))

    valid_ce = [r for r in chain if 47.0 <= r["ltp_ce"] <= 350.0]
    valid_pe = [r for r in chain if 47.0 <= r["ltp_pe"] <= 350.0]
    valid_ce.sort(key=lambda x: score_level_to_level(x, "CE"), reverse=True)
    valid_pe.sort(key=lambda x: score_level_to_level(x, "PE"), reverse=True)
    best_ce = valid_ce[0] if valid_ce else next((r for r in chain if r["strike"] == atm_strike), chain[len(chain)//2])
    best_pe = valid_pe[0] if valid_pe else next((r for r in chain if r["strike"] == atm_strike), chain[len(chain)//2])

    if STRATEGY_STATE.get("locked_ce_strike", 0) > 0:
        found_ce = next((r for r in chain if r["strike"] == STRATEGY_STATE["locked_ce_strike"]), None)
        if found_ce:
            best_ce = found_ce
    elif score_level_to_level(best_ce, "CE")[0] >= 2:
        STRATEGY_STATE["locked_ce_strike"] = best_ce["strike"]
        bc_base = math.floor(best_ce["ltp_ce"] / 100.0) * 100
        send_telegram_alert(
            f"<b>🔥 {best_ce['strike']} CE</b>\n\n"
            f"<b>ENTRY  :  {int(bc_base+70)}</b>\n"
            f"<b>SL         :  {int(bc_base+47)}</b>\n"
            f"<b>TARGET :  {int(bc_base+147)}</b>",
            f"L2L_CE_{best_ce['strike']}_{int(bc_base+70)}"
        )

    if STRATEGY_STATE.get("locked_pe_strike", 0) > 0:
        found_pe = next((r for r in chain if r["strike"] == STRATEGY_STATE["locked_pe_strike"]), None)
        if found_pe:
            best_pe = found_pe
    elif score_level_to_level(best_pe, "PE")[0] >= 2:
        STRATEGY_STATE["locked_pe_strike"] = best_pe["strike"]
        bp_base = math.floor(best_pe["ltp_pe"] / 100.0) * 100
        send_telegram_alert(
            f"<b>🔥 {best_pe['strike']} PE</b>\n\n"
            f"<b>ENTRY  :  {int(bp_base+70)}</b>\n"
            f"<b>SL         :  {int(bp_base+47)}</b>\n"
            f"<b>TARGET :  {int(bp_base+147)}</b>",
            f"L2L_PE_{best_pe['strike']}_{int(bp_base+70)}"
        )

    def build_info(strike, ltp, side):
        b = math.floor(ltp / 100.0) * 100
        l47, l70, tgt = b + 47.0, b + 70.0, b + 147.0
        rt = next((t for t in STRATEGY_STATE["running_trades"] if t["strike"] == strike and t["side"] == side), None)
        if rt:
            return {"status": f"🔒 RUN ({rt['rem_pts']} pts)", "sl": rt["sl"], "target": rt["target"], "lvl_47": l47, "lvl_70": l70}
        if l47 <= ltp <= l70:
            return {"status": f"⚡ BOX ({int(l47)}-{int(l70)})", "sl": l47, "target": tgt, "lvl_47": l47, "lvl_70": l70}
        return {"status": f"SCAN ({int(l47)}-{int(l70)})", "sl": l47, "target": tgt, "lvl_47": l47, "lvl_70": l70}

    return best_ce["strike"], best_pe["strike"], build_info(best_ce["strike"], best_ce["ltp_ce"], "CE"), build_info(best_pe["strike"], best_pe["ltp_pe"], "PE")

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
        "total_ce_oi": total_ce_oi, "total_pe_oi": total_pe_oi,
        "total_ce_oi_str": f"{round(total_ce_oi/100000, 2)}L",
        "total_pe_oi_str": f"{round(total_pe_oi/100000, 2)}L",
        "total_ce_chg_str": f"{round(total_ce_chg/100000, 2)}L",
        "total_pe_chg_str": f"{round(total_pe_chg/100000, 2)}L",
        "pcr": pcr, "max_ce_strike": max_ce_row["strike"], "max_pe_strike": max_pe_row["strike"],
        "lvl_47": lvl_47, "lvl_70": lvl_70, "signal": signal, "bias_color": bias_color, "advice": advice
    }

# ==================== 5. MAIN API ENDPOINTS ====================
@app.post("/api/toggle_golden_time")
def toggle_golden_time():
    STRATEGY_STATE["golden_time_enabled"] = not STRATEGY_STATE["golden_time_enabled"]
    return {"golden_time_enabled": STRATEGY_STATE["golden_time_enabled"]}

@app.get("/api/fast_scanner")
def get_fast_scanner():
    """Ultra-fast endpoint for /scanner - zero Angel API blocking."""
    cached = CACHE_STORE.get("market_data")
    if cached:
        return {
            "spot": CACHE_STORE["last_spot"],
            "ws_live": WS_CONNECTED,
            "levels": cached["levels"],
            "oi_summary": cached["oi_summary"],
            "golden_time": {
                "enabled": STRATEGY_STATE["golden_time_enabled"],
                "is_active_now": is_in_golden_time(),
                "ist_clock": get_current_ist_time().strftime("%H:%M:%S")
            },
            "pre_alerts": STRATEGY_STATE["pre_alerts"],
            "slab_strikes": STRATEGY_STATE["slab_strikes"],
            "running_trades": STRATEGY_STATE["running_trades"],
            "hit_history": STRATEGY_STATE["hit_history"][:20]
        }
    return get_market_data(tf="5m", _from_bg=True)

@app.get("/api/market_data")
def get_market_data(tf: str = "5m", expiry: str = "", selected_ce_strike: int = 0, selected_pe_strike: int = 0, _from_bg: bool = False):
    if (not _from_bg) and selected_ce_strike == 0 and selected_pe_strike == 0 and not expiry and tf == "5m":
        if CACHE_STORE["market_data"]:
            return CACHE_STORE["market_data"]

    now = time.time()
    ensure_angel_login()
    spot = CACHE_STORE["last_spot"]
    if (not WS_CONNECTED) or (now - CACHE_STORE.get("last_ws_tick_time", 0)) > 3.0:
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

    ensure_ws_running([x["token"] for x in token_infos if x.get("token")])

    live_quotes = fetch_live_nfo_quotes(token_infos)

    chain = []
    for s in strikes:
        ce_tok = token_map.get(s, {}).get("CE", {}).get("token", "")
        pe_tok = token_map.get(s, {}).get("PE", {}).get("token", "")

        ce_q = live_quotes.get(ce_tok) or CACHE_STORE["live_opt_cache"].get(ce_tok, {})
        pe_q = live_quotes.get(pe_tok) or CACHE_STORE["live_opt_cache"].get(pe_tok, {})

        ce_ltp = float(ce_q.get("ltp") or 0.0)
        pe_ltp = float(pe_q.get("ltp") or 0.0)
        ce_oi = int(ce_q.get("oi") or 0)
        pe_oi = int(pe_q.get("oi") or 0)
        ce_chg = int(ce_q.get("oi_chg") or 0)
        pe_chg = int(pe_q.get("oi_chg") or 0)

        chain.append({
            "strike": s, "ltp_ce": ce_ltp, "ltp_pe": pe_ltp,
            "oi_ce": ce_oi, "oi_pe": pe_oi, "oi_chg_ce": ce_chg, "oi_chg_pe": pe_chg,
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
    ce_open = get_latest_day_open(ce_candles, ce_candles[-1]["close"] if ce_candles else 100.0)
    pe_open = get_latest_day_open(pe_candles, pe_candles[-1]["close"] if pe_candles else 100.0)

    s_base = math.floor(spot / 100.0) * 100
    result = {
        "spot": spot,
        "ws_live": WS_CONNECTED,
        "spot_open": spot_open, "ce_open": ce_open, "pe_open": pe_open,
        "atm_strike": atm_strike, "active_expiry": active_expiry, "all_expiries": all_expiries[:6],
        "tokens_loaded": len(INSTRUMENT_CACHE), "live_matched": len(CACHE_STORE["live_opt_cache"]),
        "active_ce": active_ce, "active_pe": active_pe,
        "candles": spot_candles, "spot_ema9": spot_ema_list,
        "ce_candles": ce_candles, "ce_ema9": calc_ema_series(ce_candles, 9),
        "pe_candles": pe_candles, "pe_ema9": calc_ema_series(pe_candles, 9),
        "chain": chain, "oi_summary": oi_summary,
        "golden_time": {
            "enabled": STRATEGY_STATE["golden_time_enabled"],
            "is_active_now": is_in_golden_time(),
            "ist_clock": get_current_ist_time().strftime("%H:%M:%S")
        },
        "pre_alerts": STRATEGY_STATE["pre_alerts"],
        "slab_strikes": STRATEGY_STATE["slab_strikes"],
        "running_trades": STRATEGY_STATE["running_trades"],
        "hit_history": STRATEGY_STATE["hit_history"][:20],
        "day_segments": {
            "spot": build_per_day_segments(spot_candles),
            "ce": build_per_day_segments(ce_candles),
            "pe": build_per_day_segments(pe_candles)
        },
        "levels": {
            "spot_47": s_base + 47, "spot_70": s_base + 70,
            "spot_status": STRATEGY_STATE["spot_status"], "ce": ce_info, "pe": pe_info
        },
        "alert_logs": STRATEGY_STATE["alert_logs"][:12]
    }
    if selected_ce_strike == 0 and selected_pe_strike == 0 and not expiry and tf == "5m":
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
        days_map.setdefault(c_copy["ist_date"], {"disp_date": c_copy["disp_date"], "candles": []})["candles"].append(c_copy)

    day_results, total_trades, total_hits, total_sls, net_pts = [], 0, 0, 0, 0.0
    for s_key in sorted(days_map.keys(), reverse=True):
        day_candles = days_map[s_key]["candles"]
        if len(day_candles) < 3: continue
        day_open, day_close = day_candles[0]["open"], day_candles[-1]["close"]
        day_grid = generate_4up_4down_levels(day_open)
        levels_70 = [x["price"] for x in day_grid if x["type"] == "70"]
        levels_47 = [x["price"] for x in day_grid if x["type"] == "47"]
        active_trade, trades_today = None, []

        for idx in range(1, len(day_candles)):
            c, prev_c = day_candles[idx], day_candles[idx - 1]
            price, high, low, ema9, t_str = c["close"], c["high"], c["low"], c["ema9"], c["ist_time"]
            if active_trade:
                if active_trade["side"] == "UPTREND (CALL)":
                    if high >= active_trade["target"]:
                        pts = round(active_trade["target"] - active_trade["entry"], 1)
                        active_trade.update({"exit_time": t_str, "result": "TARGET HIT ✅", "pts": pts})
                        trades_today.append(active_trade); total_trades += 1; total_hits += 1; net_pts += pts; active_trade = None
                    elif low <= active_trade["sl"]:
                        pts = round(active_trade["sl"] - active_trade["entry"], 1)
                        active_trade.update({"exit_time": t_str, "result": "SL HIT ❌", "pts": pts})
                        trades_today.append(active_trade); total_trades += 1; total_sls += 1; net_pts += pts; active_trade = None
                else:
                    if low <= active_trade["target"]:
                        pts = round(active_trade["entry"] - active_trade["target"], 1)
                        active_trade.update({"exit_time": t_str, "result": "TARGET HIT ✅", "pts": pts})
                        trades_today.append(active_trade); total_trades += 1; total_hits += 1; net_pts += pts; active_trade = None
                    elif high >= active_trade["sl"]:
                        pts = round(active_trade["entry"] - active_trade["sl"], 1)
                        active_trade.update({"exit_time": t_str, "result": "SL HIT ❌", "pts": pts})
                        trades_today.append(active_trade); total_trades += 1; total_sls += 1; net_pts += pts; active_trade = None

            if not active_trade and len(trades_today) < 2 and "09:20" <= t_str <= "14:45":
                if price > ema9:
                    for l_70 in levels_70:
                        bc = (prev_c["close"] <= l_70 and price > l_70)
                        rb = (prev_c["close"] > l_70 and low <= l_70 and price > l_70 and c["close"] >= c["open"])
                        if bc or rb:
                            active_trade = {"side": "UPTREND (CALL)", "trigger": "Close Breakout" if bc else "70 Retest", "entry_time": t_str, "entry": l_70, "sl": l_70 - 23, "target": l_70 + 77, "exit_time": "15:25", "result": "EOD CLOSE", "pts": 0.0}; break
                if not active_trade and price < ema9:
                    for l_47 in levels_47:
                        bd = (prev_c["close"] >= l_47 and price < l_47)
                        rr = (prev_c["close"] < l_47 and high >= l_47 and price < l_47 and c["close"] <= c["open"])
                        if bd or rr:
                            active_trade = {"side": "DOWNTREND (PUT)", "trigger": "Close Breakdown" if bd else "47 Retest", "entry_time": t_str, "entry": l_47, "sl": l_47 + 23, "target": l_47 - 77, "exit_time": "15:25", "result": "EOD CLOSE", "pts": 0.0}; break

        if active_trade:
            active_trade["pts"] = round((day_close - active_trade["entry"]) if active_trade["side"] == "UPTREND (CALL)" else (active_trade["entry"] - day_close), 1)
            trades_today.append(active_trade); total_trades += 1; total_hits += (1 if active_trade["pts"] > 0 else 0); total_sls += (0 if active_trade["pts"] > 0 else 1); net_pts += active_trade["pts"]
        day_results.append({"date": days_map[s_key]["disp_date"], "day_open": round(day_open, 2), "day_close": round(day_close, 2), "trades": trades_today})

    return {"days": day_results, "summary": {"total_days": len(day_results), "total_trades": total_trades, "hits": total_hits, "sls": total_sls, "win_rate": round((total_hits / total_trades) * 100, 1) if total_trades > 0 else 0.0, "net_pts": round(net_pts, 1)}}

# ==================== 6.5. ANGEL ONE SMART WEBSOCKET V2 (LIVE TICK ENGINE) ====================
LIVE_TICKS = {}
WS_CONNECTED = False
WS_SUBSCRIBED_TOKENS = set()
sws_client = None

def start_angel_websocket(tokens_list):
    """Angel One SmartWebSocketV2 - મિલિસેકન્ડમાં લાઈવ ભાવ લાવવા માટે."""
    global WS_CONNECTED, sws_client, WS_SUBSCRIBED_TOKENS
    if not tokens_list:
        return
    try:
        ensure_angel_login()
        auth_token = smartApi.access_token
        feed_token = smartApi.getfeedToken()
        if not auth_token or not feed_token:
            return

        sws = SmartWebSocketV2(auth_token, API_KEY, CLIENT_CODE, feed_token)
        sws_client = sws

        def on_data(wsapp, message):
            try:
                tok = str(message.get("token", "")).strip()
                ltp_raw = message.get("last_traded_price", 0)
                oi_raw = message.get("open_interest", 0)
                if tok and ltp_raw:
                    ltp = float(ltp_raw) / 100.0
                    now_ts = time.time()
                    CACHE_STORE["last_ws_tick_time"] = now_ts
                    LIVE_TICKS[tok] = {"ltp": ltp, "oi": int(oi_raw or 0), "ts": now_ts}
                    if tok == "99926000":
                        CACHE_STORE["last_spot"] = ltp
                    else:
                        prev = CACHE_STORE["live_opt_cache"].get(tok, {})
                        oi_val = int(oi_raw) if int(oi_raw or 0) > 0 else int(prev.get("oi", 0))
                        if tok not in CACHE_STORE["oi_baseline"] and oi_val > 0:
                            CACHE_STORE["oi_baseline"][tok] = oi_val
                        oi_chg = oi_val - CACHE_STORE["oi_baseline"].get(tok, oi_val)
                        CACHE_STORE["live_opt_cache"][tok] = {"ltp": ltp, "oi": oi_val, "oi_chg": oi_chg}
            except Exception:
                pass

        def on_open(wsapp):
            global WS_CONNECTED
            WS_CONNECTED = True
            print("🚀 Angel One SmartWebSocketV2 Connected!")
            token_groups = [
                {"exchangeType": 1, "tokens": ["99926000"]},
                {"exchangeType": 2, "tokens": list(set(tokens_list))}
            ]
            sws.subscribe("hari_4770_ws", 2, token_groups)
            WS_SUBSCRIBED_TOKENS.update(tokens_list)

        def on_error(wsapp, error):
            global WS_CONNECTED
            WS_CONNECTED = False
            print("⚠️ WS Error:", error)

        def on_close(wsapp):
            global WS_CONNECTED
            WS_CONNECTED = False
            print("⚠️ WS Closed - will reconnect...")

        sws.on_open = on_open
        sws.on_data = on_data
        sws.on_error = on_error
        sws.on_close = on_close
        sws.connect()
    except Exception as e:
        WS_CONNECTED = False
        print("❌ WebSocket Start Error:", e)

def ensure_ws_running(nfo_tokens):
    global WS_CONNECTED
    if not WS_CONNECTED and nfo_tokens:
        threading.Thread(target=start_angel_websocket, args=(nfo_tokens[:30],), daemon=True).start()

@app.websocket("/ws/live")
async def websocket_live_endpoint(websocket: WebSocket):
    """Browser સાથે સીધું 0.5s નું સુપરફાસ્ટ કનેક્શન."""
    await websocket.accept()
    try:
        while True:
            payload = {
                "spot": CACHE_STORE["last_spot"],
                "ws_live": WS_CONNECTED,
                "running_trades": STRATEGY_STATE["running_trades"],
                "pre_alerts": STRATEGY_STATE["pre_alerts"],
                "slab_strikes": STRATEGY_STATE["slab_strikes"],
                "hit_history": STRATEGY_STATE["hit_history"][:20],
                "ist_clock": get_current_ist_time().strftime("%H:%M:%S")
            }
            await websocket.send_json(payload)
            await asyncio.sleep(0.5)
    except WebSocketDisconnect:
        pass
    except Exception:
        pass

# ==================== 7. BACKGROUND AUTO-SCANNER ====================
def _background_market_scanner():
    last_reset_day = None
    while True:
        try:
            ist_now = get_current_ist_time()
            if last_reset_day != ist_now.date():
                last_reset_day = ist_now.date()
                STRATEGY_STATE["running_trades"] = []
                STRATEGY_STATE["pre_alerts"] = []
                STRATEGY_STATE["spot_last_alert_key"] = ""
                STRATEGY_STATE["locked_ce_strike"] = 0
                STRATEGY_STATE["locked_pe_strike"] = 0
            if ist_now.weekday() < 5 and (9 * 60 + 15) <= (ist_now.hour * 60 + ist_now.minute) <= (15 * 60 + 30):
                get_market_data(_from_bg=True)
            elif not CACHE_STORE["market_data"]:
                get_market_data(_from_bg=True)
        except Exception as e:
            print("Background Scanner Error:", e)
        time.sleep(1.5)

@app.on_event("startup")
def start_background_scanner():
    threading.Thread(target=_background_market_scanner, daemon=True).start()

@app.post("/api/reset_lock")
def reset_strategy_lock():
    STRATEGY_STATE["running_trades"] = []
    STRATEGY_STATE["spot_last_alert_key"] = ""
    STRATEGY_STATE["locked_ce_strike"] = 0
    STRATEGY_STATE["locked_pe_strike"] = 0
    return {"status": "reset_ok"}

@app.get("/api/test_telegram")
def test_telegram():
    msg = (
        "<b>🔥 25250 CE</b>\n\n"
        "<b>ENTRY  :  70</b>\n"
        "<b>SL         :  47</b>\n"
        "<b>TARGET :  147</b>"
    )
    res = _send_telegram_sync(msg)
    ist_time = get_current_ist_time().strftime("%I:%M:%S %p")
    STRATEGY_STATE["alert_logs"].insert(0, {"time": ist_time, "msg": f"{msg}\n(Sent: {res.get('ok')})", "key": f"TEST_{int(time.time())}"})
    return res

# ==================== 8. PAGE 1: / (3-CHART TERMINAL) ====================
TERMINAL_HTML = r"""<!DOCTYPE html>
<html lang="gu">
<head>
    <title>Hari 47-70 Master Terminal (WebSocket Live + OI / OI CHG)</title>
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
        .btn-ctrl.mode-on { background: #0f172a; color: #ffffff; border-color: #0f172a; }
        .workspace { flex: 1; display: flex; width: 100%; height: calc(100vh - 46px); }
        .charts-column { flex: 6.8; display: flex; flex-direction: column; gap: 2px; background: #cbd5e1; }
        .spot-card { flex: 5.2; position: relative; background: #ffffff; min-height: 240px; }
        .opt-row { flex: 4.8; display: flex; gap: 2px; background: #cbd5e1; min-height: 210px; }
        .opt-card { flex: 1; position: relative; background: #ffffff; }
        .chart-box { width: 100%; height: 100%; position: absolute; top: 0; left: 0; }
        .chart-lbl { position: absolute; top: 6px; left: 10px; font-size: 11.5px; font-weight: 800; z-index: 10; pointer-events: none; background: rgba(255,255,255,0.92); padding: 3px 8px; border-radius: 4px; border: 1px solid #cbd5e1; }
        #spot_oi_overlay { position: absolute; top: 0; right: 68px; bottom: 24px; width: 220px; pointer-events: none; z-index: 6; overflow: hidden; }
        .oi-bar-pair { position: absolute; right: 0; width: 100%; display: flex; flex-direction: column; align-items: flex-end; transform: translateY(-50%); gap: 1px; }
        .oi-bar-row { display: flex; align-items: center; justify-content: flex-end; width: 100%; gap: 3px; }
        .oi-pct-ce { font-size: 9px; font-weight: 900; color: #b91c1c; background: rgba(255,255,255,0.88); padding: 0 2px; border-radius: 2px; }
        .oi-pct-pe { font-size: 9px; font-weight: 900; color: #047857; background: rgba(255,255,255,0.88); padding: 0 2px; border-radius: 2px; }
        .oi-bar-ce { height: 7px; background: rgba(239, 68, 68, 0.78); border-radius: 2px 0 0 2px; }
        .oi-bar-pe { height: 7px; background: rgba(16, 185, 129, 0.78); border-radius: 2px 0 0 2px; }
        .price-timer-tag { position: absolute; right: 4px; z-index: 15; background: #0f172a; color: #38bdf8; font-size: 10.5px; font-weight: 900; padding: 1px 5px; border-radius: 3px; pointer-events: none; font-variant-numeric: tabular-nums; border: 1px solid #38bdf8; }
        .right-panel { flex: 3.2; min-width: 400px; background: #ffffff; border-left: 1.5px solid #cbd5e1; display: flex; flex-direction: column; overflow: hidden; }
        .dash-47-70 { padding: 8px; background: #f8fafc; border-bottom: 1.5px solid #cbd5e1; }
        .dash-title { font-size: 11.5px; font-weight: 900; color: #b45309; margin-bottom: 5px; display: flex; justify-content: space-between; }
        .mini-tbl { width: 100%; border-collapse: collapse; font-size: 11.5px; text-align: center; background: #ffffff; }
        .mini-tbl th { background: #e2e8f0; color: #334155; padding: 4px; font-size: 10.5px; font-weight: 800; }
        .mini-tbl td { padding: 5px 3px; border-bottom: 1px solid #e2e8f0; font-weight: 800; }
        .alert-box { height: 195px; background: #eff6ff; border-bottom: 1.5px solid #93c5fd; padding: 8px 10px; overflow-y: auto; }
        .alert-hdr { font-size: 12.5px; font-weight: 900; color: #1d4ed8; margin-bottom: 6px; display: flex; justify-content: space-between; align-items: center; }
        .alert-item { padding: 7px 9px; margin-bottom: 6px; border-radius: 6px; background: #ffffff; border: 1px solid #bfdbfe; border-left: 4px solid #0284c7; font-size: 13.5px; font-weight: 700; line-height: 1.45; white-space: pre-line; color: #0f172a; }
        .chain-header { padding: 6px 10px; background: #f1f5f9; font-size: 11.5px; font-weight: 800; color: #0369a1; display: flex; justify-content: space-between; border-bottom: 1px solid #cbd5e1; }
        .chain-scroll { flex: 1; overflow-y: auto; background: #ffffff; }
        .chain-tbl { width: 100%; border-collapse: collapse; font-size: 12px; text-align: center; }
        .chain-tbl th { background: #f8fafc; padding: 6px 2px; color: #475569; position: sticky; top: 0; z-index: 2; border-bottom: 1.5px solid #cbd5e1; font-weight: 800; }
        .chain-tbl td { padding: 5px 2px; border-bottom: 1px solid #f1f5f9; }
        .ce-cell, .pe-cell { cursor: pointer; }
        .ce-cell:hover { background: #dcfce7 !important; }
        .pe-cell:hover { background: #ffe4e6 !important; }
        .active-ce-cell { outline: 2px solid #047857; background: #bbf7d0 !important; }
        .active-pe-cell { outline: 2px solid #be123c; background: #fecdd3 !important; }
        .atm-row { background: #fef3c7 !important; font-weight: 900; border-top: 1.5px solid #f59e0b; border-bottom: 1.5px solid #f59e0b; }
        .in-range-badge { background: #dcfce7; border: 1px solid #86efac; border-radius: 4px; padding: 1px 5px; }
        @media (max-width: 768px) {
            body { height: auto; overflow-y: auto; }
            .top-navbar { height: auto; flex-wrap: wrap; gap: 6px; padding: 8px; }
            .brand { width: 100%; justify-content: space-between; flex-wrap: wrap; gap: 6px; }
            .workspace { flex-direction: column; height: auto; }
            .charts-column { flex: none; width: 100%; }
            .spot-card { height: 320px; flex: none; }
            .opt-row { flex-direction: column; height: auto; flex: none; }
            .opt-card { height: 240px; flex: none; }
            .right-panel { flex: none; width: 100%; min-width: 100%; border-left: none; border-top: 2px solid #cbd5e1; }
            .alert-box { height: auto; max-height: 220px; }
            .chain-scroll { max-height: 360px; overflow-x: auto; }
        }
    </style>
</head>
<body>
    <div class="top-navbar">
        <div class="brand">
            <span>⚡ HARI 47-70 TERMINAL</span>
            <span class="spot-badge" id="spotBadge">NIFTY 50: --</span>
            <label style="font-size:11px; color:#475569; font-weight:800;">EXPIRY:
                <select id="expSelect" class="btn-ctrl" style="border-color:#0284c7; color:#0369a1;" onchange="fetchTerminal(true)"><option value="">Loading...</option></select>
            </label>
        </div>
        <div style="display:flex; gap:6px; align-items:center; flex-wrap:wrap;">
            <button id="btnModeOI" class="btn-ctrl mode-on" onclick="setOiBarMode('OI')">📊 OI</button>
            <button id="btnModeOIChg" class="btn-ctrl" onclick="setOiBarMode('OI_CHG')">⚡ OI CHG</button>
            <a href="/scanner" class="btn-ctrl" style="background:#fee2e2; border-color:#ef4444; color:#b91c1c; font-weight:900;">🔥 Trade Desk</a>
            <a href="/replay" class="btn-ctrl" style="background:#e0f2fe; border-color:#0284c7; color:#0369a1; font-weight:900;">🎬 Replay</a>
            <a href="/oi" class="btn-ctrl" style="background:#dcfce7; border-color:#16a34a; color:#15803d; font-weight:900;">📊 OI Radar</a>
            <a href="/backtest" class="btn-ctrl" style="background:#fef3c7; border-color:#f59e0b; color:#92400e; font-weight:900;">📅 Backtest</a>
            <select id="tfSelect" class="btn-ctrl" onchange="fetchTerminal(true)">
                <option value="1m">1m</option><option value="3m">3m</option><option value="5m" selected>5m</option><option value="15m">15m</option>
            </select>
            <button class="btn-ctrl" onclick="autoSelectATM()">🎯 Auto ATM</button>
            <button class="btn-ctrl" style="border-color:#10b981; color:#047857; background:#ecfdf5;" onclick="testTelegram()">📲 Test Telegram</button>
            <button class="btn-ctrl" style="border-color:#ef4444; color:#b91c1c; background:#fef2f2;" onclick="resetLock()">🔓 Unlock</button>
        </div>
    </div>
    <div class="workspace">
        <div class="charts-column">
            <div class="spot-card">
                <div class="chart-lbl" id="lbl_spot" style="color:#0369a1;">NIFTY 50 SPOT • 47/70 LEVELS + LIVE OI BARS</div>
                <div id="chart_spot" class="chart-box"></div><div id="spot_oi_overlay"></div><div id="timer_spot" class="price-timer-tag">--:--</div>
            </div>
            <div class="opt-row">
                <div class="opt-card"><div class="chart-lbl" id="lbl_ce" style="color:#047857;">CALL (CE) CHART</div><div id="chart_ce" class="chart-box"></div><div id="timer_ce" class="price-timer-tag">--:--</div></div>
                <div class="opt-card"><div class="chart-lbl" id="lbl_pe" style="color:#be123c;">PUT (PE) CHART</div><div id="chart_pe" class="chart-box"></div><div id="timer_pe" class="price-timer-tag">--:--</div></div>
            </div>
        </div>
        <div class="right-panel">
            <div class="dash-47-70">
                <div class="dash-title"><span>📊 47-70 LIVE RADAR (47–350 RANGE)</span><span id="hitCountBadge" style="color:#047857;">HIT: 0</span></div>
                <table class="mini-tbl"><thead><tr><th>INSTRUMENT</th><th>47 (SL)</th><th>70 (BUY)</th><th>TARGET</th><th>STATUS</th></tr></thead><tbody id="radarBody"></tbody></table>
                <div id="termHitHistory" style="margin-top:6px; font-size:11px; max-height:78px; overflow-y:auto; background:#ffffff; border:1px solid #cbd5e1; border-radius:4px; padding:3px;">
                    <div style="color:#94a3b8;text-align:center;padding:3px;">હજુ સુધી કોઈ 70→147 Target Hit થયો નથી.</div>
                </div>
            </div>
            <div class="alert-box">
                <div class="alert-hdr"><span>📲 LIVE TELEGRAM & TRADE ALERTS</span><span style="font-size:10.5px; color:#0369a1; background:#dbeafe; padding:2px 6px; border-radius:4px;">TREND AUTO-DECIDE</span></div>
                <div id="alertLogList"><div style="color:#64748b; font-size:13px;">Waiting for 47-70 signal...</div></div>
            </div>
            <div class="chain-header"><span>OPTION CHAIN (CE = CE ચાર્ટ | PE = PE ચાર્ટ)</span><span style="font-size:10.5px; color:#475569;" id="tokenStatus">Live Feed</span></div>
            <div class="chain-scroll"><table class="chain-tbl"><thead><tr><th style="color:#047857;">CE OI</th><th style="color:#047857;">CE LTP</th><th>STRIKE</th><th style="color:#be123c;">PE LTP</th><th style="color:#be123c;">PE OI</th></tr></thead><tbody id="chainBody"></tbody></table></div>
        </div>
    </div>
    <script>
        const tvOpts = { autoSize: true, layout: { background: { color: '#ffffff' }, textColor: '#0f172a', fontSize: 11 }, grid: { vertLines: { color: '#f1f5f9' }, horzLines: { color: '#f1f5f9' } }, rightPriceScale: { borderColor: '#94a3b8', visible: true, autoScale: true, scaleMargins: { top: 0.08, bottom: 0.08 } }, timeScale: { borderColor: '#94a3b8', timeVisible: true, rightOffset: 8 } };
        const cOpts = { upColor: '#16a34a', downColor: '#dc2626', borderUpColor: '#16a34a', borderDownColor: '#dc2626', wickUpColor: '#16a34a', wickDownColor: '#dc2626' };
        function createChartWithDailyLevels(id) {
            const chart = LightweightCharts.createChart(document.getElementById(id), tvOpts);
            const greenFill = chart.addAreaSeries({ topColor: 'rgba(22,163,74,0.30)', bottomColor: 'rgba(22,163,74,0.30)', lineColor: 'rgba(0,0,0,0)', lineWidth: 0, priceLineVisible: false, lastValueVisible: false });
            const redFill = chart.addAreaSeries({ topColor: 'rgba(220,38,38,0.30)', bottomColor: 'rgba(220,38,38,0.30)', lineColor: 'rgba(0,0,0,0)', lineWidth: 0, priceLineVisible: false, lastValueVisible: false });
            const whiteMask = chart.addAreaSeries({ topColor: '#ffffff', bottomColor: '#ffffff', lineColor: 'rgba(0,0,0,0)', lineWidth: 0, priceLineVisible: false, lastValueVisible: false });
            const candleSeries = chart.addCandlestickSeries(cOpts);
            const dailySegmentLines = [chart.addLineSeries({ color: '#eab308', lineWidth: 2, lineStyle: LightweightCharts.LineStyle.Dashed, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false })];
            for (let k = 0; k < 18; k++) dailySegmentLines.push(chart.addLineSeries({ color: (k % 2 === 1) ? '#15803d' : '#ea580c', lineWidth: 1.5, lineStyle: LightweightCharts.LineStyle.Solid, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false }));
            return { chart, candleSeries, greenFill, redFill, whiteMask, dailySegmentLines, lastPrice: null };
        }
        const spotObj = createChartWithDailyLevels('chart_spot'), ceObj = createChartWithDailyLevels('chart_ce'), peObj = createChartWithDailyLevels('chart_pe');
        let sLatestLines = [], ceLatestLines = [], peLatestLines = [], selectedCE = 0, selectedPE = 0, expiryInitialized = false, latestChainData = [], lastRenderKey = "";
        let oiBarMode = 'OI';

        function setOiBarMode(mode) {
            oiBarMode = mode;
            document.getElementById('btnModeOI').classList.toggle('mode-on', mode === 'OI');
            document.getElementById('btnModeOIChg').classList.toggle('mode-on', mode === 'OI_CHG');
            document.getElementById('lbl_spot').innerText = mode === 'OI_CHG'
                ? 'NIFTY 50 SPOT • 47/70 LEVELS + LIVE OI CHANGE BARS'
                : 'NIFTY 50 SPOT • 47/70 LEVELS + LIVE OI BARS';
            renderSpotOIBarsOverlay();
        }

        function renderSpotOIBarsOverlay() {
            const overlay = document.getElementById('spot_oi_overlay');
            if (!overlay || !latestChainData.length) return;
            let maxVal = 1;
            latestChainData.forEach(r => {
                const vCe = (oiBarMode === 'OI_CHG') ? Math.abs(r.oi_chg_ce || 0) : (r.oi_ce || 0);
                const vPe = (oiBarMode === 'OI_CHG') ? Math.abs(r.oi_chg_pe || 0) : (r.oi_pe || 0);
                if (vCe > maxVal) maxVal = vCe;
                if (vPe > maxVal) maxVal = vPe;
            });
            const maxH = document.getElementById('chart_spot').clientHeight || 300;
            let html = '';
            latestChainData.forEach(r => {
                const y = spotObj.candleSeries.priceToCoordinate(r.strike);
                if (y !== null && y >= 10 && y <= maxH - 25) {
                    const vCe = (oiBarMode === 'OI_CHG') ? Math.abs(r.oi_chg_ce || 0) : (r.oi_ce || 0);
                    const vPe = (oiBarMode === 'OI_CHG') ? Math.abs(r.oi_chg_pe || 0) : (r.oi_pe || 0);
                    const tot = vCe + vPe;
                    const ceP = tot > 0 ? Math.round((vCe / tot) * 100) : 0;
                    const peP = tot > 0 ? (100 - ceP) : 0;
                    const lbl = (oiBarMode === 'OI_CHG') ? 'CHG' : '';
                    html += `<div class="oi-bar-pair" style="top:${y}px;">
                        <div class="oi-bar-row"><span class="oi-pct-ce">CE ${lbl} ${ceP}%</span><div class="oi-bar-ce" style="width:${Math.round((vCe/maxVal)*62)}%;"></div></div>
                        <div class="oi-bar-row"><span class="oi-pct-pe">PE ${lbl} ${peP}%</span><div class="oi-bar-pe" style="width:${Math.round((vPe/maxVal)*62)}%;"></div></div>
                    </div>`;
                }
            });
            overlay.innerHTML = html;
        }
        function updateLiveCandleTimers() {
            const period = { "1m": 60, "3m": 180, "5m": 300, "15m": 900 }[document.getElementById('tfSelect').value] || 300;
            const rem = period - (Math.floor(Date.now() / 1000) % period);
            const txt = `${String(Math.floor(rem/60)).padStart(2,'0')}:${String(rem%60).padStart(2,'0')}`;
            [{ obj: spotObj, el: document.getElementById('timer_spot'), box: document.getElementById('chart_spot') }, { obj: ceObj, el: document.getElementById('timer_ce'), box: document.getElementById('chart_ce') }, { obj: peObj, el: document.getElementById('timer_pe'), box: document.getElementById('chart_pe') }].forEach(i => {
                if (i.obj.lastPrice !== null) {
                    const y = i.obj.candleSeries.priceToCoordinate(i.obj.lastPrice), h = i.box.clientHeight || 220;
                    if (y !== null && y >= 0 && y <= h) { i.el.innerText = txt; i.el.style.top = Math.min(h - 22, Math.max(24, y + 11)) + 'px'; i.el.style.display = 'block'; }
                }
            });
            renderSpotOIBarsOverlay();
        }
        setInterval(updateLiveCandleTimers, 1000);
        spotObj.chart.timeScale().subscribeVisibleLogicalRangeChange(() => requestAnimationFrame(renderSpotOIBarsOverlay));
        function renderDailySegmentedChart(obj, candles, ema9, segments, linesArr, tgt = 0) {
            if (!candles || !candles.length) return;
            const cData = candles.map(c => ({ time: c.time, open: c.open, high: c.high, low: c.low, close: c.close }));
            const eData = ema9.map(e => ({ time: e.time, value: e.value }));
            obj.lastPrice = cData[cData.length - 1].close;
            const gT = [], rT = [], wM = [];
            for (let i = 0; i < cData.length; i++) {
                const e1 = cData[i].close, e9 = eData[i] ? eData[i].value : e1, up = Math.max(e1, e9), lo = Math.min(e1, e9);
                gT.push({ time: cData[i].time, value: e1 >= e9 ? up : lo }); rT.push({ time: cData[i].time, value: e1 < e9 ? up : lo }); wM.push({ time: cData[i].time, value: lo });
            }
            obj.greenFill.setData(gT); obj.redFill.setData(rT); obj.whiteMask.setData(wM); obj.candleSeries.setData(cData);
            if (segments && segments.length) {
                const slot = Array.from({ length: 19 }, () => []);
                segments.forEach(seg => {
                    slot[0].push({ time: seg.start_time, value: seg.open_price });
                    if (seg.end_time > seg.start_time) slot[0].push({ time: seg.end_time, value: seg.open_price });
                    slot[0].push({ time: seg.end_time + 60 });
                    for (let idx = 0; idx < 18; idx++) { if (seg.levels[idx]) { const p = seg.levels[idx].price; slot[idx+1].push({ time: seg.start_time, value: p }); if (seg.end_time > seg.start_time) slot[idx+1].push({ time: seg.end_time, value: p }); slot[idx+1].push({ time: seg.end_time + 60 }); } }
                });
                for (let s = 0; s < 19; s++) obj.dailySegmentLines[s].setData(slot[s]);
                linesArr.forEach(l => obj.candleSeries.removePriceLine(l)); linesArr.length = 0;
                const ls = segments[segments.length - 1];
                linesArr.push(obj.candleSeries.createPriceLine({ price: ls.open_price, color: 'rgba(0,0,0,0)', lineWidth: 1, axisLabelVisible: true, title: 'OPEN' }));
                if (tgt > 0) linesArr.push(obj.candleSeries.createPriceLine({ price: tgt, color: '#0369a1', lineWidth: 2, lineStyle: LightweightCharts.LineStyle.Solid, axisLabelVisible: true, title: 'TGT' }));
                ls.levels.forEach(lv => linesArr.push(obj.candleSeries.createPriceLine({ price: lv.price, color: 'rgba(0,0,0,0)', lineWidth: 1, axisLabelVisible: true, title: lv.type })));
            }
            updateLiveCandleTimers();
        }
        function renderHitBox(hits) {
            hits = hits || [];
            document.getElementById('hitCountBadge').innerText = `HIT: ${hits.length}`;
            document.getElementById('termHitHistory').innerHTML = hits.length
                ? hits.map(h => `<div style="display:flex;justify-content:space-between;padding:2px 4px;border-bottom:1px solid #e2e8f0;font-weight:800;color:${h.result.includes('HIT ✅') ? '#15803d' : '#dc2626'};"><span>${h.strike} (${h.slab})</span><span>${h.entry}→${h.exit}</span><span>${h.result}</span></div>`).join('')
                : '<div style="color:#94a3b8;text-align:center;padding:3px;">હજુ સુધી કોઈ 70→147 Target Hit થયો નથી.</div>';
        }
        function clickCE(s) { selectedCE = s; fetchTerminal(true, 'CE'); }
        function clickPE(s) { selectedPE = s; fetchTerminal(true, 'PE'); }
        function autoSelectATM() { selectedCE = 0; selectedPE = 0; fetchTerminal(true, 'ALL'); }
        async function resetLock() { await fetch('/api/reset_lock', { method: 'POST' }); fetchTerminal(false, 'ALL'); }
        async function testTelegram() { let r = await fetch('/api/test_telegram'); alert("Telegram Response: " + JSON.stringify(await r.json())); fetchTerminal(false, 'ALL'); }
        function connectLiveWS() {
            const proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
            const ws = new WebSocket(proto + location.host + '/ws/live');
            ws.onmessage = (evt) => {
                try {
                    const msg = JSON.parse(evt.data);
                    if (msg.spot) {
                        document.getElementById('spotBadge').innerText = `NIFTY 50: ₹${msg.spot.toFixed(2)} ${msg.ws_live ? '🟢' : ''}`;
                    }
                    if (msg.hit_history) renderHitBox(msg.hit_history);
                } catch (e) {}
            };
            ws.onclose = () => setTimeout(connectLiveWS, 2000);
        }
        connectLiveWS();
        async function fetchTerminal(fit = false, fitTarget = 'ALL') {
            try {
                const tf = document.getElementById('tfSelect').value, expVal = expiryInitialized ? document.getElementById('expSelect').value : "";
                let d = await (await fetch(`/api/market_data?tf=${tf}&expiry=${expVal}&selected_ce_strike=${selectedCE}&selected_pe_strike=${selectedPE}`)).json();
                document.getElementById('spotBadge').innerText = `NIFTY 50: ₹${d.spot.toFixed(2)} ${d.ws_live ? '🟢' : ''}`;
                document.getElementById('tokenStatus').innerText = d.ws_live ? `⚡ WS Live (${d.live_matched})` : (d.live_matched > 0 ? `Live Angel (${d.live_matched})` : `Syncing (${d.tokens_loaded})...`);
                if (!expiryInitialized && d.all_expiries && d.all_expiries.length) {
                    document.getElementById('expSelect').innerHTML = d.all_expiries.map(e => `<option value="${e}" ${e === d.active_expiry ? 'selected' : ''}>${e}</option>`).join('');
                    expiryInitialized = true;
                }
                latestChainData = d.chain || [];
                const lsc = d.candles && d.candles.length ? d.candles[d.candles.length - 1] : null;
                const nk = `${tf}_${d.active_ce}_${d.active_pe}_${lsc ? lsc.time : 0}_${lsc ? lsc.close : 0}_${d.candles ? d.candles.length : 0}`;
                if (fit || nk !== lastRenderKey) {
                    lastRenderKey = nk;
                    renderDailySegmentedChart(spotObj, d.candles, d.spot_ema9, d.day_segments.spot, sLatestLines, 0);
                    if (d.ce_candles && d.ce_candles.length) { document.getElementById('lbl_ce').innerText = `CALL: ${d.active_ce} CE (₹${d.ce_candles[d.ce_candles.length-1].close}) • ${d.levels.ce.status}`; renderDailySegmentedChart(ceObj, d.ce_candles, d.ce_ema9, d.day_segments.ce, ceLatestLines, d.levels.ce.target); }
                    if (d.pe_candles && d.pe_candles.length) { document.getElementById('lbl_pe').innerText = `PUT: ${d.active_pe} PE (₹${d.pe_candles[d.pe_candles.length-1].close}) • ${d.levels.pe.status}`; renderDailySegmentedChart(peObj, d.pe_candles, d.pe_ema9, d.day_segments.pe, peLatestLines, d.levels.pe.target); }
                }
                if (fit) {
                    if (fitTarget === 'ALL') { const t = d.candles ? d.candles.length : 0; t > 85 ? spotObj.chart.timeScale().setVisibleLogicalRange({ from: t - 85, to: t + 6 }) : spotObj.chart.timeScale().fitContent(); }
                    if (fitTarget === 'ALL' || fitTarget === 'CE') ceObj.chart.timeScale().fitContent();
                    if (fitTarget === 'ALL' || fitTarget === 'PE') peObj.chart.timeScale().fitContent();
                }
                document.getElementById('radarBody').innerHTML = `<tr><td style="color:#b45309;">SPOT</td><td style="color:#ea580c;">${d.levels.spot_47}</td><td style="color:#15803d;">${d.levels.spot_70}</td><td>--</td><td style="color:#0369a1;font-size:10.5px;">${d.levels.spot_status}</td></tr><tr><td style="color:#047857;">${d.active_ce} CE</td><td style="color:#dc2626;">${d.levels.ce.sl}</td><td style="color:#15803d;">${d.levels.ce.lvl_70}</td><td style="color:#0284c7;">${d.levels.ce.target}</td><td style="font-size:10.5px;">${d.levels.ce.status}</td></tr><tr><td style="color:#be123c;">${d.active_pe} PE</td><td style="color:#dc2626;">${d.levels.pe.sl}</td><td style="color:#15803d;">${d.levels.pe.lvl_70}</td><td style="color:#0284c7;">${d.levels.pe.target}</td><td style="font-size:10.5px;">${d.levels.pe.status}</td></tr>`;
                document.getElementById('chainBody').innerHTML = d.chain.map(r => `<tr class="${r.is_atm ? 'atm-row' : ''}"><td class="ce-cell ${r.strike === d.active_ce ? 'active-ce-cell' : ''}" onclick="clickCE(${r.strike})" style="color:#64748b;">${r.oi_ce_str}</td><td class="ce-cell ${r.strike === d.active_ce ? 'active-ce-cell' : ''}" onclick="clickCE(${r.strike})" style="color:#047857;font-weight:800;"><span class="${r.in_47_350_ce ? 'in-range-badge' : ''}">₹${r.ltp_ce.toFixed(2)}</span></td><td style="background:#f1f5f9;font-weight:900;">${r.strike}</td><td class="pe-cell ${r.strike === d.active_pe ? 'active-pe-cell' : ''}" onclick="clickPE(${r.strike})" style="color:#be123c;font-weight:800;"><span class="${r.in_47_350_pe ? 'in-range-badge' : ''}">₹${r.ltp_pe.toFixed(2)}</span></td><td class="pe-cell ${r.strike === d.active_pe ? 'active-pe-cell' : ''}" onclick="clickPE(${r.strike})" style="color:#64748b;">${r.oi_pe_str}</td></tr>`).join('');
                renderHitBox(d.hit_history);
                if (d.alert_logs && d.alert_logs.length) document.getElementById('alertLogList').innerHTML = d.alert_logs.map(a => `<div class="alert-item"><b style="color:#b45309;">[${a.time}]</b> ${a.msg}</div>`).join('');
            } catch (e) {}
        }
        fetchTerminal(true, 'ALL'); setInterval(() => fetchTerminal(false, 'ALL'), 4000);
    </script>
</body>
</html>
"""

# ==================== 9. PAGE 2: /oi (OI RADAR & CONFIRMATION WITH CE% / PE% ON BARS) ====================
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
        .main-grid { display: grid; grid-template-columns: 1.35fr 1fr; gap: 14px; margin-bottom: 14px; }
        .card { background: #ffffff; border: 1.5px solid #cbd5e1; border-radius: 8px; padding: 12px; }
        .card-title { font-size: 13.5px; font-weight: 900; color: #0369a1; margin-bottom: 10px; border-bottom: 1px solid #e2e8f0; padding-bottom: 6px; display: flex; justify-content: space-between; }
        table { width: 100%; border-collapse: collapse; font-size: 12.5px; }
        th { background: #e2e8f0; color: #1e293b; padding: 8px 4px; text-align: center; font-weight: 900; }
        td { padding: 7px 4px; border-bottom: 1px solid #e2e8f0; text-align: center; font-weight: 700; }
        .atm-row { background: #fef3c7 !important; font-weight: 900; border-top: 1.5px solid #f59e0b; border-bottom: 1.5px solid #f59e0b; }
        .bar-chart-wrap { display: flex; align-items: flex-end; justify-content: space-around; height: 260px; padding: 10px 6px 26px 6px; border-bottom: 2px solid #94a3b8; gap: 6px; }
        .bar-group { display: flex; flex-direction: column; align-items: center; flex: 1; height: 100%; justify-content: flex-end; position: relative; }
        .bars-pair { display: flex; align-items: flex-end; gap: 2px; height: 100%; width: 100%; justify-content: center; }
        .v-bar-ce { width: 100%; background: #ef4444; border-radius: 3px 3px 0 0; min-height: 2px; }
        .v-bar-pe { width: 100%; background: #10b981; border-radius: 3px 3px 0 0; min-height: 2px; }
        .bar-strike { position: absolute; bottom: -22px; font-size: 10.5px; font-weight: 800; color: #334155; }
        .advice-box { background: #eff6ff; border: 2px solid #3b82f6; border-radius: 8px; padding: 14px 18px; }
        .advice-hdr { font-size: 15px; font-weight: 900; margin-bottom: 6px; display: flex; justify-content: space-between; align-items: center; }
        .advice-body { font-size: 14.5px; font-weight: 700; line-height: 1.65; color: #0f172a; white-space: pre-line; }
        .signal-pill { padding: 4px 12px; border-radius: 20px; color: #ffffff; font-size: 12.5px; font-weight: 900; }
        @media (max-width: 768px) {
            body { padding: 8px; }
            .top-bar { flex-direction: column; align-items: flex-start; gap: 8px; padding: 10px; }
            .stats-grid { grid-template-columns: repeat(2, 1fr); gap: 8px; }
            .main-grid { grid-template-columns: 1fr; gap: 10px; }
            .card { overflow-x: auto; }
            table { min-width: 560px; }
        }
    </style>
</head>
<body>
    <div class="top-bar">
        <div>
            <h2 style="color:#0369a1; font-size:18px;">📊 HARI 47-70 — LIVE OI, OI %, OI CHANGE & BREAKOUT RADAR</h2>
            <p style="font-size:12px; color:#64748b; margin-top:2px;" id="subInfo">Loading live Angel One Option Interest data...</p>
        </div>
        <div style="display:flex; gap:8px; flex-wrap:wrap;">
            <a href="/scanner" class="btn-back" style="background:#ef4444;">🔥 Trade Desk</a>
            <a href="/replay" class="btn-back" style="background:#0369a1;">🎬 Replay</a>
            <a href="/backtest" class="btn-back" style="background:#f59e0b;">📅 Backtest</a>
            <a href="/" class="btn-back">⬅️ Terminal</a>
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
            <div class="card-title"><span>STRIKE-WISE TOTAL OI, CE % / PE % & OI CHANGE</span><span style="font-size:11px; color:#64748b;">Red = Call | Green = Put</span></div>
            <table>
                <thead>
                    <tr>
                        <th style="color:#dc2626;">CE OI CHG</th>
                        <th style="color:#dc2626;">TOTAL CE OI</th>
                        <th style="color:#dc2626;">CE %</th>
                        <th>CE LTP</th>
                        <th>STRIKE</th>
                        <th>PE LTP</th>
                        <th style="color:#16a34a;">PE %</th>
                        <th style="color:#16a34a;">TOTAL PE OI</th>
                        <th style="color:#16a34a;">PE OI CHG</th>
                    </tr>
                </thead>
                <tbody id="oiTableBody"></tbody>
            </table>
        </div>
        <div class="card"><div class="card-title"><span>📊 STANDING OI BAR CHART</span><span style="font-size:11px; color:#64748b;">■ Call OI &nbsp; <span style="color:#10b981;">■ Put OI</span></span></div><div class="bar-chart-wrap" id="oiBarChart"></div><div style="margin-top:26px; font-size:12px; color:#475569; text-align:center; font-weight:800;" id="srInfo">Support: -- | Resistance: --</div></div>
    </div>
    <div class="advice-box" id="adviceBox"><div class="advice-hdr"><span>💡 47-70 OI કન્ફર્મેશન અને સલાહ બોક્સ</span><span class="signal-pill" id="signalPill" style="background:#64748b;">SCANNING...</span></div><div class="advice-body" id="adviceText">લાઈવ OI ડેટાનું વિશ્લેષણ થઈ રહ્યું છે...</div></div>
    <script>
        async function loadOIData() {
            try {
                const d = await (await fetch('/api/market_data?tf=5m')).json(), s = d.oi_summary, chain = d.chain || [];
                document.getElementById('subInfo').innerText = `Expiry: ${d.active_expiry} | ATM Strike: ${d.atm_strike}`;
                document.getElementById('oiSpot').innerText = `₹${d.spot.toFixed(2)}`;
                document.getElementById('oiTotalCe').innerText = `${s.total_ce_oi_str} (${s.total_ce_chg_str})`;
                document.getElementById('oiTotalPe').innerText = `${s.total_pe_oi_str} (${s.total_pe_chg_str})`;
                document.getElementById('oiPcr').innerText = s.pcr;
                document.getElementById('oi4770').innerText = `${s.lvl_47} / ${s.lvl_70}`;
                document.getElementById('srInfo').innerText = `🟢 સપોર્ટ: ${s.max_pe_strike} | 🔴 રઝિસ્ટન્સ: ${s.max_ce_strike}`;
                document.getElementById('oiTableBody').innerHTML = chain.map(r => {
                    const totOi = r.oi_ce + r.oi_pe;
                    const cePct = totOi > 0 ? Math.round((r.oi_ce / totOi) * 100) : 0;
                    const pePct = totOi > 0 ? (100 - cePct) : 0;
                    return `<tr class="${r.is_atm ? 'atm-row' : ''}">
                        <td style="color:#dc2626;">${r.oi_chg_ce_str}</td>
                        <td style="color:#b91c1c;"><b>${r.oi_ce_str}</b></td>
                        <td style="color:#dc2626;font-weight:900;">${cePct}%</td>
                        <td>₹${r.ltp_ce.toFixed(1)}</td>
                        <td style="background:#f1f5f9;font-weight:900;">${r.strike}</td>
                        <td>₹${r.ltp_pe.toFixed(1)}</td>
                        <td style="color:#16a34a;font-weight:900;">${pePct}%</td>
                        <td style="color:#15803d;"><b>${r.oi_pe_str}</b></td>
                        <td style="color:#16a34a;">${r.oi_chg_pe_str}</td>
                    </tr>`;
                }).join('');
                const focus = chain.filter(r => Math.abs(r.strike - d.atm_strike) <= 200); let maxOi = 1;
                focus.forEach(r => { if (r.oi_ce > maxOi) maxOi = r.oi_ce; if (r.oi_pe > maxOi) maxOi = r.oi_pe; });
                document.getElementById('oiBarChart').innerHTML = focus.map(r => {
                    const tot = r.oi_ce + r.oi_pe;
                    const ceP = tot > 0 ? Math.round((r.oi_ce / tot) * 100) : 0;
                    const peP = tot > 0 ? (100 - ceP) : 0;
                    return `<div class="bar-group">
                        <div class="bars-pair">
                            <div style="width:42%;height:100%;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;">
                                <span style="font-size:10px;font-weight:900;color:#dc2626;margin-bottom:2px;">${ceP}%</span>
                                <div class="v-bar-ce" style="width:100%;height:${Math.round((r.oi_ce/maxOi)*88)}%;"></div>
                            </div>
                            <div style="width:42%;height:100%;display:flex;flex-direction:column;justify-content:flex-end;align-items:center;">
                                <span style="font-size:10px;font-weight:900;color:#16a34a;margin-bottom:2px;">${peP}%</span>
                                <div class="v-bar-pe" style="width:100%;height:${Math.round((r.oi_pe/maxOi)*88)}%;"></div>
                            </div>
                        </div>
                        <div class="bar-strike">${r.strike}</div>
                    </div>`;
                }).join('');
                document.getElementById('signalPill').innerText = s.signal; document.getElementById('signalPill').style.background = s.bias_color;
                document.getElementById('adviceBox').style.borderColor = s.bias_color; document.getElementById('adviceText').innerHTML = s.advice.replace(/\*\*(.*?)\*\*/g, '<b>$1</b>');
            } catch (e) {}
        }
        loadOIData(); setInterval(loadOIData, 4000);
    </script>
</body>
</html>
"""

# ==================== 10. PAGE 3: /replay (ANGEL ONE STYLE FULL-SCREEN REPLAY + TOOLS) ====================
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
        .top-navbar { height: 46px; background: #f8fafc; border-bottom: 1.5px solid #cbd5e1; display: flex; align-items: center; justify-content: space-between; padding: 0 10px; gap: 6px; }
        .brand { font-size: 13px; font-weight: 900; color: #0284c7; display: flex; align-items: center; gap: 6px; flex-wrap: nowrap; }
        .spot-badge { font-weight: 900; color: #047857; background: #ecfdf5; border: 1.5px solid #10b981; padding: 2px 8px; border-radius: 5px; font-size: 12px; white-space: nowrap; }
        .btn-ctrl { background: #ffffff; color: #0f172a; border: 1px solid #94a3b8; padding: 4px 7px; border-radius: 5px; font-size: 11px; font-weight: 700; cursor: pointer; text-decoration: none; white-space: nowrap; display: inline-flex; align-items: center; gap: 3px; }
        .btn-ctrl:hover { background: #e0f2fe; border-color: #0284c7; }
        .btn-ctrl.chain-on { background: #0f172a; color: #ffffff; border-color: #0f172a; }

        .color-dot { width: 14px; height: 14px; border-radius: 50%; cursor: pointer; border: 1.5px solid transparent; display: inline-block; }
        .color-dot.active { border-color: #0f172a; transform: scale(1.2); }

        .layout-wrap { position: relative; display: inline-block; }
        .layout-menu { display: none; position: absolute; top: 34px; right: 0; background: #ffffff; border: 1.5px solid #cbd5e1; border-radius: 8px; padding: 10px; box-shadow: 0 10px 25px rgba(0,0,0,0.15); z-index: 999; width: 220px; }
        .layout-menu.open { display: block; }
        .layout-title { font-size: 10.5px; font-weight: 900; color: #64748b; margin-bottom: 6px; text-transform: uppercase; letter-spacing: 0.4px; }
        .layout-grid-btns { display: grid; grid-template-columns: repeat(3, 1fr); gap: 6px; margin-bottom: 10px; }
        .ly-btn { border: 1.5px solid #cbd5e1; background: #f8fafc; border-radius: 5px; padding: 6px 4px; font-size: 11px; font-weight: 800; cursor: pointer; text-align: center; }
        .ly-btn.active { border-color: #0284c7; background: #e0f2fe; color: #0369a1; }
        .sync-row { display: flex; justify-content: space-between; align-items: center; padding: 5px 0; font-size: 12px; font-weight: 700; border-top: 1px solid #f1f5f9; }
        .sync-row input { cursor: pointer; width: 15px; height: 15px; accent-color: #0f172a; }

        .replay-bar { height: 36px; background: #eff6ff; border-bottom: 1.5px solid #93c5fd; display: flex; align-items: center; gap: 8px; padding: 0 10px; font-size: 12px; }
        .replay-btn { background: #ffffff; border: 1px solid #64748b; color: #0f172a; padding: 2px 9px; border-radius: 4px; font-weight: 800; cursor: pointer; font-size: 11.5px; }
        .replay-btn.active { background: #0284c7; color: #ffffff; border-color: #0369a1; }
        #replaySlider { flex: 1; accent-color: #0284c7; cursor: pointer; }
        #replayTimeLbl { font-weight: 900; color: #0369a1; background: #dbeafe; padding: 2px 8px; border-radius: 4px; font-variant-numeric: tabular-nums; min-width: 110px; text-align: center; font-size: 11.5px; }

        .fs-workspace { flex: 1; display: flex; width: 100%; height: calc(100vh - 82px); overflow: hidden; }

        .draw-toolbar { width: 44px; min-width: 44px; background: #f8fafc; border-right: 1.5px solid #cbd5e1; display: flex; flex-direction: column; align-items: center; padding: 5px 0; gap: 3px; overflow-y: auto; z-index: 20; }
        .tool-btn { width: 34px; height: 30px; border: 1px solid transparent; background: transparent; border-radius: 5px; cursor: pointer; font-size: 14px; display: flex; align-items: center; justify-content: center; color: #334155; font-weight: 800; }
        .tool-btn:hover { background: #e2e8f0; }
        .tool-btn.active { background: #dbeafe; border-color: #0284c7; color: #0369a1; }
        .tool-sep { width: 26px; height: 1px; background: #cbd5e1; margin: 2px 0; }

        .full-charts-grid { flex: 1; display: flex; flex-direction: column; gap: 2px; background: #cbd5e1; min-width: 0; position: relative; }
        .full-charts-grid.ly-1 .opt-row-full { display: none; }
        .full-charts-grid.ly-1 .spot-full { flex: 1; }
        .full-charts-grid.ly-2v { flex-direction: row; }
        .full-charts-grid.ly-2v .spot-full { flex: 1; }
        .full-charts-grid.ly-2v .opt-row-full { flex: 1; flex-direction: column; }
        .full-charts-grid.ly-2v #pe_container { display: none; }
        .full-charts-grid.ly-2h .spot-full { flex: 1; }
        .full-charts-grid.ly-2h .opt-row-full { flex: 1; }
        .full-charts-grid.ly-2h #pe_container { display: none; }
        .full-charts-grid.ly-3v { flex-direction: row; }
        .full-charts-grid.ly-3v .spot-full { flex: 1; }
        .full-charts-grid.ly-3v .opt-row-full { flex: 2; flex-direction: row; }

        .spot-full { flex: 5.5; position: relative; background: #ffffff; min-height: 200px; }
        .opt-row-full { flex: 4.5; display: flex; gap: 2px; background: #cbd5e1; min-height: 180px; }
        .opt-full { flex: 1; position: relative; background: #ffffff; }
        .chart-box { width: 100%; height: 100%; position: absolute; top: 0; left: 0; }
        .draw-canvas { position: absolute; top: 0; left: 0; width: 100%; height: 100%; z-index: 12; pointer-events: none; }
        .draw-canvas.interactive { pointer-events: auto; cursor: crosshair; }

        .chart-lbl { position: absolute; top: 6px; left: 10px; font-size: 11px; font-weight: 800; z-index: 15; pointer-events: none; background: rgba(255,255,255,0.92); padding: 2px 7px; border-radius: 4px; border: 1px solid #cbd5e1; }
        #fs_chain_panel { width: 330px; min-width: 330px; background: #ffffff; border-left: 2px solid #cbd5e1; display: none; flex-direction: column; overflow: hidden; }
        .fs-chain-hdr { padding: 8px 10px; background: #f1f5f9; border-bottom: 1.5px solid #cbd5e1; font-size: 12px; font-weight: 900; color: #0369a1; display: flex; justify-content: space-between; align-items: center; }
        .fs-chain-scroll { flex: 1; overflow-y: auto; }
        .fs-chain-tbl { width: 100%; border-collapse: collapse; font-size: 11.5px; text-align: center; }
        .fs-chain-tbl th { background: #f8fafc; padding: 6px 2px; color: #475569; position: sticky; top: 0; z-index: 2; border-bottom: 1.5px solid #cbd5e1; font-weight: 800; }
        .fs-chain-tbl td { padding: 5px 2px; border-bottom: 1px solid #f1f5f9; font-weight: 700; }
        .ce-cell, .pe-cell { cursor: pointer; }
        .active-ce-cell { outline: 2px solid #047857; background: #bbf7d0 !important; }
        .active-pe-cell { outline: 2px solid #be123c; background: #fecdd3 !important; }
        .atm-row { background: #fef3c7 !important; font-weight: 900; border-top: 1.5px solid #f59e0b; border-bottom: 1.5px solid #f59e0b; }
        .in-range-badge { background: #dcfce7; border: 1px solid #86efac; border-radius: 4px; padding: 1px 4px; }
        #fs_spot_oi_overlay { position: absolute; top: 0; right: 68px; bottom: 24px; width: 290px; pointer-events: none; z-index: 6; overflow: hidden; }
        .oi-bar-pair { position: absolute; right: 0; width: 100%; display: flex; flex-direction: column; align-items: flex-end; transform: translateY(-50%); gap: 2px; }
        .oi-bar-row { display: flex; align-items: center; justify-content: flex-end; width: 100%; gap: 4px; }
        .oi-pct-ce { font-size: 9.5px; font-weight: 900; color: #b91c1c; background: rgba(255,255,255,0.90); padding: 0 3px; border-radius: 2px; }
        .oi-pct-pe { font-size: 9.5px; font-weight: 900; color: #047857; background: rgba(255,255,255,0.90); padding: 0 3px; border-radius: 2px; }
        .oi-bar-ce { height: 9px; background: rgba(239,68,68,0.82); border-radius: 2px 0 0 2px; }
        .oi-bar-pe { height: 9px; background: rgba(16,185,129,0.82); border-radius: 2px 0 0 2px; }
        .price-timer-tag { position: absolute; right: 4px; z-index: 15; background: #0f172a; color: #38bdf8; font-size: 10.5px; font-weight: 900; padding: 1px 5px; border-radius: 3px; pointer-events: none; font-variant-numeric: tabular-nums; border: 1px solid #38bdf8; }
        @media (max-width: 768px) {
            body { height: auto; overflow-y: auto; }
            .top-navbar { height: auto; flex-wrap: wrap; padding: 6px 8px; }
            .brand { width: 100%; flex-wrap: wrap; justify-content: space-between; }
            .replay-bar { height: auto; flex-wrap: wrap; padding: 6px 8px; }
            .fs-workspace { flex-direction: column; height: auto; }
            .draw-toolbar { width: 100%; flex-direction: row; height: 42px; border-right: none; border-bottom: 1.5px solid #cbd5e1; overflow-x: auto; padding: 0 6px; }
            .tool-sep { width: 1px; height: 22px; margin: 0 3px; }
            .full-charts-grid, .full-charts-grid.ly-2v, .full-charts-grid.ly-3v { flex: none; width: 100%; flex-direction: column; }
            .spot-full { height: 320px; flex: none; }
            .opt-row-full { flex-direction: column; height: auto; flex: none; }
            .opt-full { height: 240px; flex: none; }
            #fs_chain_panel { width: 100%; min-width: 100%; border-left: none; border-top: 2px solid #cbd5e1; max-height: 360px; }
            #fs_spot_oi_overlay { width: 155px; right: 56px; }
        }
    </style>
</head>
<body>
    <div class="top-navbar">
        <div class="brand">
            <span>🎬 REPLAY</span>
            <span class="spot-badge" id="fsSpotBadge">NIFTY: --</span>
            <span id="fsPcrBadge" style="font-size:11px;font-weight:800;color:#475569;">PCR: --</span>
            <select id="fsTfSelect" class="btn-ctrl" onchange="loadFullScreenData(true, 'ALL')">
                <option value="1m">1m</option><option value="3m">3m</option><option value="5m" selected>5m</option><option value="15m">15m</option>
            </select>
            <button class="btn-ctrl" title="Undo Drawing" onclick="undoDrawing()">↩</button>
            <button class="btn-ctrl" title="Redo Drawing" onclick="redoDrawing()">↪</button>
            <div style="display:inline-flex;align-items:center;gap:4px;margin-left:4px;">
                <span class="color-dot active" style="background:#0284c7;" onclick="setDrawColor('#0284c7', this)"></span>
                <span class="color-dot" style="background:#dc2626;" onclick="setDrawColor('#dc2626', this)"></span>
                <span class="color-dot" style="background:#16a34a;" onclick="setDrawColor('#16a34a', this)"></span>
                <span class="color-dot" style="background:#0f172a;" onclick="setDrawColor('#0f172a', this)"></span>
                <span class="color-dot" style="background:#f59e0b;" onclick="setDrawColor('#f59e0b', this)"></span>
                <select id="drawWidth" class="btn-ctrl" style="padding:2px 4px;">
                    <option value="1">1px</option><option value="2" selected>2px</option><option value="3">3px</option>
                </select>
            </div>
        </div>
        <div style="display:flex; gap:5px; align-items:center; flex-wrap:wrap;">
            <button id="btnModeOI" class="btn-ctrl chain-on" onclick="setOiBarMode('OI')">📊 OI</button>
            <button id="btnModeOIChg" class="btn-ctrl" onclick="setOiBarMode('OI_CHG')">⚡ OI CHG</button>
            <button id="btnToggleChain" class="btn-ctrl" onclick="toggleOptionChain()">📋 Chain: OFF</button>
            <div class="layout-wrap">
                <button class="btn-ctrl" id="btnLayoutPicker" onclick="toggleLayoutMenu(event)">⊞ Layout ▾</button>
                <div class="layout-menu" id="layoutMenu" onclick="event.stopPropagation()">
                    <div class="layout-title">Chart Layout</div>
                    <div class="layout-grid-btns">
                        <div class="ly-btn" data-ly="1" onclick="setChartLayout('1')">▢ 1</div>
                        <div class="ly-btn" data-ly="2v" onclick="setChartLayout('2v')">◫ 2V</div>
                        <div class="ly-btn" data-ly="2h" onclick="setChartLayout('2h')">⊟ 2H</div>
                        <div class="ly-btn active" data-ly="3" onclick="setChartLayout('3')">⬒ 3</div>
                        <div class="ly-btn" data-ly="3v" onclick="setChartLayout('3v')">⫼ 3V</div>
                    </div>
                    <div class="layout-title">Sync in Layout</div>
                    <div class="sync-row"><span>Crosshair</span><input type="checkbox" id="chkSyncCrosshair" checked></div>
                    <div class="sync-row"><span>Time Range</span><input type="checkbox" id="chkSyncTime"></div>
                </div>
            </div>
            <button class="btn-ctrl" title="Take Snapshot" onclick="takeSnapshot()">📷</button>
            <a href="/scanner" class="btn-ctrl" style="background:#fee2e2; border-color:#ef4444; color:#b91c1c; font-weight:900;">🔥 Desk</a>
            <a href="/" class="btn-ctrl">⬅️ Terminal</a>
            <a href="/oi" class="btn-ctrl" style="background:#dcfce7; border-color:#16a34a; color:#15803d;">📊 OI</a>
            <a href="/backtest" class="btn-ctrl" style="background:#fef3c7; border-color:#f59e0b; color:#92400e;">📅 BT</a>
        </div>
    </div>

    <div class="replay-bar">
        <button id="btnReplayToggle" class="replay-btn" onclick="toggleReplayMode()">⏪ Replay OI</button>
        <div id="replayControls" style="display:none; flex:1; align-items:center; gap:8px; flex-wrap:wrap;">
            <button class="replay-btn" onclick="stepReplay(-1)">⏮</button><button id="btnReplayPlay" class="replay-btn" onclick="toggleReplayPlay()">▶ Play</button><button class="replay-btn" onclick="stepReplay(1)">⏭</button>
            <input type="range" id="replaySlider" min="1" max="100" value="100" oninput="onReplayScrub(this.value)">
            <select id="replaySpeed" class="replay-btn"><option value="1000">1x</option><option value="500" selected>2x</option><option value="250">4x</option></select>
            <span id="replayTimeLbl">--:--</span>
        </div>
        <span id="replayHint" style="color:#1e40af; font-size:11px; font-weight:700;">LIVE MODE • Angel One જેવા બધા Drawing Tools ડાબી બાજુ છે</span>
    </div>

    <div class="fs-workspace">
        <div class="draw-toolbar">
            <button class="tool-btn active" data-tool="cursor" title="Crosshair / Cursor" onclick="selectDrawTool('cursor')">✛</button>
            <button class="tool-btn" data-tool="trendline" title="Trend Line (2 clicks)" onclick="selectDrawTool('trendline')">╱</button>
            <button class="tool-btn" data-tool="ray" title="Ray Line (2 clicks)" onclick="selectDrawTool('ray')">↗</button>
            <button class="tool-btn" data-tool="hline" title="Horizontal Line (1 click)" onclick="selectDrawTool('hline')">─</button>
            <button class="tool-btn" data-tool="vline" title="Vertical Line (1 click)" onclick="selectDrawTool('vline')">│</button>
            <div class="tool-sep"></div>
            <button class="tool-btn" data-tool="fib" title="Fibonacci Retracement (2 clicks)" onclick="selectDrawTool('fib')">Fib</button>
            <button class="tool-btn" data-tool="rect" title="Rectangle Zone (2 clicks)" onclick="selectDrawTool('rect')">▭</button>
            <button class="tool-btn" data-tool="brush" title="Brush / Freehand" onclick="selectDrawTool('brush')">✎</button>
            <button class="tool-btn" data-tool="text" title="Add Text Note" onclick="selectDrawTool('text')">T</button>
            <div class="tool-sep"></div>
            <button class="tool-btn" data-tool="ruler" title="Measure / Ruler (2 clicks)" onclick="selectDrawTool('ruler')">📏</button>
            <button class="tool-btn" title="Zoom / Fit All" onclick="loadFullScreenData(true, 'ALL')">🔍</button>
            <button class="tool-btn" id="btnMagnet" title="Magnet Mode" onclick="toggleMagnet()">🧲</button>
            <div class="tool-sep"></div>
            <button class="tool-btn" id="btnLockDraw" title="Lock Drawings" onclick="toggleLockDraw()">🔓</button>
            <button class="tool-btn" id="btnHideDraw" title="Hide / Show Drawings" onclick="toggleDrawingsVisibility()">👁</button>
            <button class="tool-btn" title="Delete All Drawings" onclick="clearAllDrawings()">🗑</button>
        </div>

        <div class="full-charts-grid ly-3" id="chartsGrid">
            <div class="spot-full" id="spot_container">
                <div class="chart-lbl" id="fs_spot_lbl" style="color:#0369a1;">NIFTY 50 SPOT • 47/70 + OI BARS</div>
                <div id="fs_chart_spot" class="chart-box"></div>
                <canvas id="draw_spot" class="draw-canvas"></canvas>
                <div id="fs_spot_oi_overlay"></div>
                <div id="fs_timer_spot" class="price-timer-tag">--:--</div>
            </div>
            <div class="opt-row-full">
                <div class="opt-full" id="ce_container">
                    <div class="chart-lbl" id="fs_lbl_ce" style="color:#047857;">CALL (CE) CHART</div>
                    <div id="fs_chart_ce" class="chart-box"></div>
                    <canvas id="draw_ce" class="draw-canvas"></canvas>
                    <div id="fs_timer_ce" class="price-timer-tag">--:--</div>
                </div>
                <div class="opt-full" id="pe_container">
                    <div class="chart-lbl" id="fs_lbl_pe" style="color:#be123c;">PUT (PE) CHART</div>
                    <div id="fs_chart_pe" class="chart-box"></div>
                    <canvas id="draw_pe" class="draw-canvas"></canvas>
                    <div id="fs_timer_pe" class="price-timer-tag">--:--</div>
                </div>
            </div>
        </div>

        <div id="fs_chain_panel">
            <div class="fs-chain-hdr"><span>📋 OPTION CHAIN</span><button class="replay-btn" style="padding:1px 7px;" onclick="toggleOptionChain()">✖</button></div>
            <div class="fs-chain-scroll"><table class="fs-chain-tbl"><thead><tr><th style="color:#047857;">CE OI</th><th style="color:#047857;">CE LTP</th><th>STRIKE</th><th style="color:#be123c;">PE LTP</th><th style="color:#be123c;">PE OI</th></tr></thead><tbody id="fsChainBody"></tbody></table></div>
        </div>
    </div>

    <script>
        const tvOpts = { autoSize: true, layout: { background: { color: '#ffffff' }, textColor: '#0f172a', fontSize: 11 }, grid: { vertLines: { color: '#f1f5f9' }, horzLines: { color: '#f1f5f9' } }, rightPriceScale: { borderColor: '#94a3b8', visible: true, autoScale: true, scaleMargins: { top: 0.08, bottom: 0.08 } }, timeScale: { borderColor: '#94a3b8', timeVisible: true, rightOffset: 8 }, handleScroll: { mouseWheel: true, pressedMouseMove: true, horzTouchDrag: true, vertTouchDrag: true }, handleScale: { axisPressedMouseMove: true, mouseWheel: true, pinch: true } };
        const cOpts = { upColor: '#16a34a', downColor: '#dc2626', borderUpColor: '#16a34a', borderDownColor: '#dc2626', wickUpColor: '#16a34a', wickDownColor: '#dc2626' };
        function createFsChart(id) {
            const chart = LightweightCharts.createChart(document.getElementById(id), tvOpts);
            const greenFill = chart.addAreaSeries({ topColor: 'rgba(22,163,74,0.30)', bottomColor: 'rgba(22,163,74,0.30)', lineColor: 'rgba(0,0,0,0)', lineWidth: 0, priceLineVisible: false, lastValueVisible: false });
            const redFill = chart.addAreaSeries({ topColor: 'rgba(220,38,38,0.30)', bottomColor: 'rgba(220,38,38,0.30)', lineColor: 'rgba(0,0,0,0)', lineWidth: 0, priceLineVisible: false, lastValueVisible: false });
            const whiteMask = chart.addAreaSeries({ topColor: '#ffffff', bottomColor: '#ffffff', lineColor: 'rgba(0,0,0,0)', lineWidth: 0, priceLineVisible: false, lastValueVisible: false });
            const candleSeries = chart.addCandlestickSeries(cOpts);
            const dailySegmentLines = [chart.addLineSeries({ color: '#eab308', lineWidth: 2, lineStyle: LightweightCharts.LineStyle.Dashed, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false })];
            for (let k = 0; k < 18; k++) dailySegmentLines.push(chart.addLineSeries({ color: (k % 2 === 1) ? '#15803d' : '#ea580c', lineWidth: 1.5, lineStyle: LightweightCharts.LineStyle.Solid, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false }));
            return { chart, candleSeries, greenFill, redFill, whiteMask, dailySegmentLines, lastPrice: null };
        }
        const fsSpot = createFsChart('fs_chart_spot'), fsCe = createFsChart('fs_chart_ce'), fsPe = createFsChart('fs_chart_pe');
        let sLines = [], cLines = [], pLines = [], oiSupResLines = [], fullPayload = null, selectedCE = 0, selectedPE = 0, isChainOpen = false, isReplayMode = false, isReplayPlaying = false, replayTimer = null, replayIndex = 0, lastRenderKey = "", rafPending = false;
        let oiBarMode = 'OI';

        function toggleLayoutMenu(e) { e.stopPropagation(); document.getElementById('layoutMenu').classList.toggle('open'); }
        document.addEventListener('click', () => document.getElementById('layoutMenu').classList.remove('open'));
        function setChartLayout(ly) {
            const g = document.getElementById('chartsGrid');
            g.className = 'full-charts-grid ly-' + ly;
            document.querySelectorAll('.ly-btn').forEach(b => b.classList.toggle('active', b.dataset.ly === ly));
            document.getElementById('layoutMenu').classList.remove('open');
            setTimeout(() => { resizeAllDrawCanvases(); scheduleSmoothOverlay(); }, 120);
        }

        function syncCrosshair(src, targets) {
            src.chart.subscribeCrosshairMove(param => {
                if (!document.getElementById('chkSyncCrosshair').checked) return;
                if (!param || !param.time) {
                    targets.forEach(t => { try { t.chart.clearCrosshairPosition(); } catch(e){} });
                    return;
                }
                targets.forEach(t => { try { t.chart.setCrosshairPosition(undefined, param.time, t.candleSeries); } catch(e){} });
            });
        }
        syncCrosshair(fsSpot, [fsCe, fsPe]);
        syncCrosshair(fsCe, [fsSpot, fsPe]);
        syncCrosshair(fsPe, [fsSpot, fsCe]);

        function syncTimeRange(src, targets) {
            src.chart.timeScale().subscribeVisibleLogicalRangeChange(range => {
                if (!document.getElementById('chkSyncTime').checked || !range) return;
                targets.forEach(t => { try { t.chart.timeScale().setVisibleLogicalRange(range); } catch(e){} });
            });
        }
        syncTimeRange(fsSpot, [fsCe, fsPe]);

        function takeSnapshot() {
            const txt = `NIFTY: ${fullPayload ? fullPayload.spot.toFixed(2) : '--'} | PCR: ${fullPayload ? fullPayload.oi_summary.pcr : '--'}\nTime: ${new Date().toLocaleString()}`;
            navigator.clipboard?.writeText(txt).catch(()=>{});
            window.print();
        }

        let activeTool = 'cursor', drawColor = '#0284c7', drawingsVisible = true, drawLocked = false, magnetOn = false;
        const chartDrawings = { spot: [], ce: [], pe: [] };
        const undoStack = [], redoStack = [];
        let pendingStart = null, isBrushing = false, currentBrushPts = [];

        function setDrawColor(col, el) {
            drawColor = col;
            document.querySelectorAll('.color-dot').forEach(d => d.classList.remove('active'));
            el.classList.add('active');
        }
        function toggleMagnet() { magnetOn = !magnetOn; document.getElementById('btnMagnet').classList.toggle('active', magnetOn); }
        function toggleLockDraw() {
            drawLocked = !drawLocked;
            const b = document.getElementById('btnLockDraw');
            b.classList.toggle('active', drawLocked);
            b.innerText = drawLocked ? '🔒' : '🔓';
        }
        function selectDrawTool(tool) {
            if (drawLocked && tool !== 'cursor') { alert('Drawings Lock છે — પહેલા Unlock કરો.'); return; }
            activeTool = tool;
            pendingStart = null; isBrushing = false; currentBrushPts = [];
            document.querySelectorAll('.tool-btn[data-tool]').forEach(b => b.classList.toggle('active', b.dataset.tool === tool));
            document.querySelectorAll('.draw-canvas').forEach(c => c.classList.toggle('interactive', tool !== 'cursor'));
        }

        function resizeAllDrawCanvases() {
            ['spot', 'ce', 'pe'].forEach(k => {
                const cv = document.getElementById('draw_' + k);
                if (!cv) return;
                cv.width = cv.parentElement.clientWidth;
                cv.height = cv.parentElement.clientHeight;
                redrawCanvas(k);
            });
        }
        window.addEventListener('resize', resizeAllDrawCanvases);
        setTimeout(resizeAllDrawCanvases, 300);

        function redrawCanvas(k) {
            const cv = document.getElementById('draw_' + k);
            if (!cv) return;
            const ctx = cv.getContext('2d');
            ctx.clearRect(0, 0, cv.width, cv.height);
            if (!drawingsVisible) return;
            chartDrawings[k].forEach(d => {
                ctx.save();
                ctx.strokeStyle = d.color || '#0284c7';
                ctx.lineWidth = d.width || 2;
                ctx.fillStyle = (d.color || '#0284c7') + '22';
                if (d.type === 'hline') {
                    ctx.beginPath(); ctx.moveTo(0, d.y1); ctx.lineTo(cv.width, d.y1); ctx.stroke();
                } else if (d.type === 'vline') {
                    ctx.beginPath(); ctx.moveTo(d.x1, 0); ctx.lineTo(d.x1, cv.height); ctx.stroke();
                } else if (d.type === 'trendline') {
                    ctx.beginPath(); ctx.moveTo(d.x1, d.y1); ctx.lineTo(d.x2, d.y2); ctx.stroke();
                } else if (d.type === 'ray') {
                    const dx = d.x2 - d.x1, dy = d.y2 - d.y1;
                    ctx.beginPath(); ctx.moveTo(d.x1, d.y1); ctx.lineTo(d.x1 + dx * 20, d.y1 + dy * 20); ctx.stroke();
                } else if (d.type === 'rect') {
                    ctx.fillRect(d.x1, d.y1, d.x2 - d.x1, d.y2 - d.y1);
                    ctx.strokeRect(d.x1, d.y1, d.x2 - d.x1, d.y2 - d.y1);
                } else if (d.type === 'brush' && d.pts && d.pts.length > 1) {
                    ctx.beginPath(); ctx.moveTo(d.pts[0].x, d.pts[0].y);
                    for (let i = 1; i < d.pts.length; i++) ctx.lineTo(d.pts[i].x, d.pts[i].y);
                    ctx.stroke();
                } else if (d.type === 'fib') {
                    const levels = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1];
                    const colors = ['#dc2626', '#f59e0b', '#16a34a', '#0284c7', '#7c3aed', '#0d9488', '#0f172a'];
                    levels.forEach((lv, i) => {
                        const yy = d.y1 + (d.y2 - d.y1) * lv;
                        ctx.strokeStyle = colors[i]; ctx.lineWidth = 1.2;
                        ctx.beginPath(); ctx.moveTo(Math.min(d.x1, d.x2), yy); ctx.lineTo(Math.max(d.x1, d.x2) + 80, yy); ctx.stroke();
                        ctx.fillStyle = colors[i]; ctx.font = 'bold 10px sans-serif';
                        ctx.fillText((lv * 100).toFixed(1) + '%', Math.max(d.x1, d.x2) + 84, yy + 3);
                    });
                } else if (d.type === 'text') {
                    ctx.fillStyle = d.color || '#0f172a'; ctx.font = 'bold 13px sans-serif';
                    ctx.fillText(d.text, d.x1, d.y1);
                } else if (d.type === 'ruler') {
                    ctx.strokeStyle = '#7c3aed'; ctx.setLineDash([4, 3]);
                    ctx.beginPath(); ctx.moveTo(d.x1, d.y1); ctx.lineTo(d.x2, d.y2); ctx.stroke();
                    ctx.setLineDash([]); ctx.fillStyle = 'rgba(124,58,237,0.9)';
                    const mx = (d.x1 + d.x2) / 2, my = (d.y1 + d.y2) / 2;
                    ctx.fillRect(mx - 46, my - 12, 92, 20);
                    ctx.fillStyle = '#ffffff'; ctx.font = 'bold 11px sans-serif'; ctx.textAlign = 'center';
                    ctx.fillText(d.label, mx, my + 2);
                }
                ctx.restore();
            });
        }

        function attachCanvasEvents(k, chartObj) {
            const cv = document.getElementById('draw_' + k);
            cv.addEventListener('mousedown', e => {
                if (activeTool !== 'brush' || drawLocked) return;
                const rect = cv.getBoundingClientRect();
                isBrushing = true;
                currentBrushPts = [{ x: e.clientX - rect.left, y: e.clientY - rect.top }];
            });
            cv.addEventListener('mousemove', e => {
                if (!isBrushing || activeTool !== 'brush') return;
                const rect = cv.getBoundingClientRect();
                currentBrushPts.push({ x: e.clientX - rect.left, y: e.clientY - rect.top });
                const ctx = cv.getContext('2d');
                ctx.strokeStyle = drawColor; ctx.lineWidth = parseInt(document.getElementById('drawWidth').value, 10) || 2;
                const n = currentBrushPts.length;
                ctx.beginPath(); ctx.moveTo(currentBrushPts[n-2].x, currentBrushPts[n-2].y); ctx.lineTo(currentBrushPts[n-1].x, currentBrushPts[n-1].y); ctx.stroke();
            });
            cv.addEventListener('mouseup', () => {
                if (!isBrushing || activeTool !== 'brush') return;
                isBrushing = false;
                if (currentBrushPts.length > 1) {
                    const item = { type: 'brush', pts: [...currentBrushPts], color: drawColor, width: parseInt(document.getElementById('drawWidth').value, 10) || 2 };
                    chartDrawings[k].push(item); undoStack.push({ k, item }); redoStack.length = 0;
                    redrawCanvas(k);
                }
                currentBrushPts = [];
            });

            cv.addEventListener('click', e => {
                if (activeTool === 'cursor' || activeTool === 'brush' || drawLocked) return;
                const rect = cv.getBoundingClientRect();
                const x = e.clientX - rect.left, y = e.clientY - rect.top;
                const w = parseInt(document.getElementById('drawWidth').value, 10) || 2;

                if (activeTool === 'hline' || activeTool === 'vline') {
                    const item = { type: activeTool, x1: x, y1: y, color: drawColor, width: w };
                    chartDrawings[k].push(item); undoStack.push({ k, item }); redoStack.length = 0;
                    redrawCanvas(k); selectDrawTool('cursor');
                } else if (activeTool === 'text') {
                    const txt = prompt('Text note lakho:');
                    if (txt) {
                        const item = { type: 'text', x1: x, y1: y, text: txt, color: drawColor };
                        chartDrawings[k].push(item); undoStack.push({ k, item }); redoStack.length = 0;
                        redrawCanvas(k);
                    }
                    selectDrawTool('cursor');
                } else if (['trendline', 'ray', 'rect', 'fib', 'ruler'].includes(activeTool)) {
                    if (!pendingStart) {
                        const p1 = chartObj.candleSeries.coordinateToPrice(y);
                        pendingStart = { k, x, y, price: p1 };
                    } else if (pendingStart.k === k) {
                        const p2 = chartObj.candleSeries.coordinateToPrice(y);
                        let label = '';
                        if (activeTool === 'ruler' && pendingStart.price && p2) {
                            const diff = (p2 - pendingStart.price).toFixed(1);
                            const pct = (((p2 - pendingStart.price) / pendingStart.price) * 100).toFixed(2);
                            label = `${diff >= 0 ? '+' : ''}${diff} (${pct}%)`;
                        }
                        const item = { type: activeTool, x1: pendingStart.x, y1: pendingStart.y, x2: x, y2: y, label, color: drawColor, width: w };
                        chartDrawings[k].push(item); undoStack.push({ k, item }); redoStack.length = 0;
                        pendingStart = null; redrawCanvas(k); selectDrawTool('cursor');
                    }
                }
            });
        }
        attachCanvasEvents('spot', fsSpot);
        attachCanvasEvents('ce', fsCe);
        attachCanvasEvents('pe', fsPe);

        function undoDrawing() { const last = undoStack.pop(); if (!last) return; chartDrawings[last.k].pop(); redoStack.push(last); redrawCanvas(last.k); }
        function redoDrawing() { const last = redoStack.pop(); if (!last) return; chartDrawings[last.k].push(last.item); undoStack.push(last); redrawCanvas(last.k); }
        function toggleDrawingsVisibility() { drawingsVisible = !drawingsVisible; document.getElementById('btnHideDraw').classList.toggle('active', !drawingsVisible); ['spot', 'ce', 'pe'].forEach(redrawCanvas); }
        function clearAllDrawings() {
            if (!confirm('Badhi j drawings delete karvi chhe?')) return;
            chartDrawings.spot = []; chartDrawings.ce = []; chartDrawings.pe = [];
            undoStack.length = 0; redoStack.length = 0;
            ['spot', 'ce', 'pe'].forEach(redrawCanvas);
        }

        function setOiBarMode(mode) {
            oiBarMode = mode;
            document.getElementById('btnModeOI').classList.toggle('chain-on', mode === 'OI');
            document.getElementById('btnModeOIChg').classList.toggle('chain-on', mode === 'OI_CHG');
            document.getElementById('fs_spot_lbl').innerText = mode === 'OI_CHG' ? 'NIFTY 50 SPOT • 47/70 + OI CHANGE BARS' : 'NIFTY 50 SPOT • 47/70 + OI BARS';
            scheduleSmoothOverlay();
        }
        function scheduleSmoothOverlay() { if (rafPending) return; rafPending = true; requestAnimationFrame(() => { rafPending = false; if (isReplayMode && fullPayload && fullPayload.candles && replayIndex > 0) renderFsOIBars(fullPayload.candles[replayIndex - 1].close, replayIndex, fullPayload.candles.length); else renderFsOIBars(); updateTimerPositionsOnly(); }); }
        function toggleOptionChain() { isChainOpen = !isChainOpen; const p = document.getElementById('fs_chain_panel'), b = document.getElementById('btnToggleChain'); p.style.display = isChainOpen ? 'flex' : 'none'; b.classList.toggle('chain-on', isChainOpen); b.innerText = `📋 Chain: ${isChainOpen ? 'ON' : 'OFF'}`; setTimeout(() => { resizeAllDrawCanvases(); scheduleSmoothOverlay(); }, 120); }
        function clickFsCE(s) { selectedCE = s; loadFullScreenData(true, 'CE'); }
        function clickFsPE(s) { selectedPE = s; loadFullScreenData(true, 'PE'); }
        function formatIst(sec) { const d = new Date(sec * 1000); return `${String(d.getUTCDate()).padStart(2,'0')}/${String(d.getUTCMonth()+1).padStart(2,'0')} ${String(d.getUTCHours()).padStart(2,'0')}:${String(d.getUTCMinutes()).padStart(2,'0')}`; }
        function renderFsOIBars(replaySpot = null, curIdx = null, totalBars = null) {
            const ov = document.getElementById('fs_spot_oi_overlay'); if (!ov || !fullPayload || !fullPayload.chain) return;
            const spotNow = replaySpot !== null ? replaySpot : fullPayload.spot, prog = (curIdx !== null && totalBars) ? (curIdx / totalBars) : 1;
            const dyn = fullPayload.chain.map(r => {
                const rawCe = (oiBarMode === 'OI_CHG') ? Math.abs(r.oi_chg_ce || 0) : (r.oi_ce || 0);
                const rawPe = (oiBarMode === 'OI_CHG') ? Math.abs(r.oi_chg_pe || 0) : (r.oi_pe || 0);
                if (!isReplayMode) return { ...r, val_ce: rawCe, val_pe: rawPe };
                const dist = (r.strike - spotNow) / 50;
                return { ...r, val_ce: Math.round(rawCe * Math.max(0.25, Math.min(1.6, 0.75 + prog * 0.45 + (dist > 0 ? 0.15 : -0.15)))), val_pe: Math.round(rawPe * Math.max(0.25, Math.min(1.6, 0.75 + prog * 0.45 + (dist < 0 ? 0.15 : -0.15)))) };
            });
            let maxOi = 1, maxCe = -1, resS = null, maxPe = -1, supS = null;
            dyn.forEach(r => { if (r.val_ce > maxOi) maxOi = r.val_ce; if (r.val_pe > maxOi) maxOi = r.val_pe; if (r.val_ce > maxCe) { maxCe = r.val_ce; resS = r.strike; } if (r.val_pe > maxPe) { maxPe = r.val_pe; supS = r.strike; } });
            oiSupResLines.forEach(l => fsSpot.candleSeries.removePriceLine(l)); oiSupResLines.length = 0;
            if (resS !== null) oiSupResLines.push(fsSpot.candleSeries.createPriceLine({ price: resS, color: '#dc2626', lineWidth: 2, lineStyle: LightweightCharts.LineStyle.Dashed, axisLabelVisible: true, title: (oiBarMode === 'OI_CHG' ? 'CHG RES' : 'OI RES') }));
            if (supS !== null) oiSupResLines.push(fsSpot.candleSeries.createPriceLine({ price: supS, color: '#16a34a', lineWidth: 2, lineStyle: LightweightCharts.LineStyle.Dashed, axisLabelVisible: true, title: (oiBarMode === 'OI_CHG' ? 'CHG SUP' : 'OI SUP') }));
            const maxH = document.getElementById('fs_chart_spot').clientHeight || 300; let html = '';
            const lbl = (oiBarMode === 'OI_CHG') ? 'CHG' : '';
            dyn.forEach(r => {
                const y = fsSpot.candleSeries.priceToCoordinate(r.strike);
                if (y !== null && y >= 10 && y <= maxH - 25) {
                    const tot = r.val_ce + r.val_pe, ceP = tot > 0 ? Math.round((r.val_ce / tot) * 100) : 0, peP = tot > 0 ? (100 - ceP) : 0;
                    html += `<div class="oi-bar-pair" style="top:${y}px;"><div class="oi-bar-row"><span class="oi-pct-ce">CE ${lbl} ${ceP}%</span><div class="oi-bar-ce" style="width:${Math.round((r.val_ce/maxOi)*62)}%;"></div></div><div class="oi-bar-row"><span class="oi-pct-pe">PE ${lbl} ${peP}%</span><div class="oi-bar-pe" style="width:${Math.round((r.val_pe/maxOi)*62)}%;"></div></div></div>`;
                }
            });
            ov.innerHTML = html;
        }
        function renderFsOptionChainTable(d) {
            if (!d || !d.chain) return;
            document.getElementById('fsChainBody').innerHTML = d.chain.map(r => `<tr class="${r.is_atm ? 'atm-row' : ''}"><td class="ce-cell ${r.strike === d.active_ce ? 'active-ce-cell' : ''}" onclick="clickFsCE(${r.strike})" style="color:#64748b;">${r.oi_ce_str}</td><td class="ce-cell ${r.strike === d.active_ce ? 'active-ce-cell' : ''}" onclick="clickFsCE(${r.strike})" style="color:#047857;font-weight:800;"><span class="${r.in_47_350_ce ? 'in-range-badge' : ''}">₹${r.ltp_ce.toFixed(2)}</span></td><td style="background:#f1f5f9;font-weight:900;">${r.strike}</td><td class="pe-cell ${r.strike === d.active_pe ? 'active-pe-cell' : ''}" onclick="clickFsPE(${r.strike})" style="color:#be123c;font-weight:800;"><span class="${r.in_47_350_pe ? 'in-range-badge' : ''}">₹${r.ltp_pe.toFixed(2)}</span></td><td class="pe-cell ${r.strike === d.active_pe ? 'active-pe-cell' : ''}" onclick="clickFsPE(${r.strike})" style="color:#64748b;">${r.oi_pe_str}</td></tr>`).join('');
        }
        function renderChart(obj, candles, ema9, segments, linesArr, tgt = 0) {
            if (!candles || !candles.length) return;
            const cData = candles.map(c => ({ time: c.time, open: c.open, high: c.high, low: c.low, close: c.close })), eData = ema9.map(e => ({ time: e.time, value: e.value }));
            obj.lastPrice = cData[cData.length - 1].close;
            const gT = [], rT = [], wM = [];
            for (let i = 0; i < cData.length; i++) { const e1 = cData[i].close, e9 = eData[i] ? eData[i].value : e1, up = Math.max(e1, e9), lo = Math.min(e1, e9); gT.push({ time: cData[i].time, value: e1 >= e9 ? up : lo }); rT.push({ time: cData[i].time, value: e1 < e9 ? up : lo }); wM.push({ time: cData[i].time, value: lo }); }
            obj.greenFill.setData(gT); obj.redFill.setData(rT); obj.whiteMask.setData(wM); obj.candleSeries.setData(cData);
            if (segments && segments.length) {
                const slot = Array.from({ length: 19 }, () => []);
                segments.forEach(seg => { slot[0].push({ time: seg.start_time, value: seg.open_price }); if (seg.end_time > seg.start_time) slot[0].push({ time: seg.end_time, value: seg.open_price }); slot[0].push({ time: seg.end_time + 60 }); for (let idx = 0; idx < 18; idx++) { if (seg.levels[idx]) { const p = seg.levels[idx].price; slot[idx+1].push({ time: seg.start_time, value: p }); if (seg.end_time > seg.start_time) slot[idx+1].push({ time: seg.end_time, value: p }); slot[idx+1].push({ time: seg.end_time + 60 }); } } });
                for (let s = 0; s < 19; s++) obj.dailySegmentLines[s].setData(slot[s]);
                linesArr.forEach(l => obj.candleSeries.removePriceLine(l)); linesArr.length = 0;
                const ls = segments[segments.length - 1];
                linesArr.push(obj.candleSeries.createPriceLine({ price: ls.open_price, color: 'rgba(0,0,0,0)', lineWidth: 1, axisLabelVisible: true, title: 'OPEN' }));
                if (tgt > 0) linesArr.push(obj.candleSeries.createPriceLine({ price: tgt, color: '#0369a1', lineWidth: 2, lineStyle: LightweightCharts.LineStyle.Solid, axisLabelVisible: true, title: 'TGT' }));
                ls.levels.forEach(lv => linesArr.push(obj.candleSeries.createPriceLine({ price: lv.price, color: 'rgba(0,0,0,0)', lineWidth: 1, axisLabelVisible: true, title: lv.type })));
            }
        }
        function updateTimerPositionsOnly() {
            const period = { "1m": 60, "3m": 180, "5m": 300, "15m": 900 }[document.getElementById('fsTfSelect').value] || 300;
            const rem = period - (Math.floor(Date.now() / 1000) % period);
            const txt = `${String(Math.floor(rem/60)).padStart(2,'0')}:${String(rem%60).padStart(2,'0')}`;
            [{ obj: fsSpot, el: document.getElementById('fs_timer_spot'), box: document.getElementById('fs_chart_spot') }, { obj: fsCe, el: document.getElementById('fs_timer_ce'), box: document.getElementById('fs_chart_ce') }, { obj: fsPe, el: document.getElementById('fs_timer_pe'), box: document.getElementById('fs_chart_pe') }].forEach(i => { if (i.obj.lastPrice !== null) { const y = i.obj.candleSeries.priceToCoordinate(i.obj.lastPrice), h = i.box.clientHeight || 220; if (y !== null && y >= 0 && y <= h) { i.el.innerText = txt; i.el.style.top = Math.min(h - 22, Math.max(24, y + 11)) + 'px'; i.el.style.display = 'block'; } } });
        }
        setInterval(updateTimerPositionsOnly, 1000);
        fsSpot.chart.timeScale().subscribeVisibleLogicalRangeChange(scheduleSmoothOverlay);
        fsCe.chart.timeScale().subscribeVisibleLogicalRangeChange(scheduleSmoothOverlay);
        fsPe.chart.timeScale().subscribeVisibleLogicalRangeChange(scheduleSmoothOverlay);
        function connectReplayWS() {
            const proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
            const ws = new WebSocket(proto + location.host + '/ws/live');
            ws.onmessage = (evt) => {
                try {
                    const msg = JSON.parse(evt.data);
                    if (msg.spot && !isReplayMode) {
                        document.getElementById('fsSpotBadge').innerText = `NIFTY: ₹${msg.spot.toFixed(2)} ${msg.ws_live ? '🟢' : ''}`;
                        if (fullPayload && fullPayload.candles && fullPayload.candles.length) {
                            const lastC = fullPayload.candles[fullPayload.candles.length - 1];
                            lastC.close = msg.spot;
                            if (msg.spot > lastC.high) lastC.high = msg.spot;
                            if (msg.spot < lastC.low) lastC.low = msg.spot;
                            fsSpot.candleSeries.update({ time: lastC.time, open: lastC.open, high: lastC.high, low: lastC.low, close: lastC.close });
                            fsSpot.lastPrice = msg.spot;
                        }
                    }
                } catch (e) {}
            };
            ws.onclose = () => setTimeout(connectReplayWS, 2000);
        }
        connectReplayWS();
        function toggleReplayMode() { isReplayMode = !isReplayMode; const b = document.getElementById('btnReplayToggle'), c = document.getElementById('replayControls'), h = document.getElementById('replayHint'); if (isReplayMode) { if (!fullPayload || !fullPayload.candles || !fullPayload.candles.length) { isReplayMode = false; return; } b.classList.add('active'); b.innerText = '✖ Exit Replay'; c.style.display = 'flex'; h.style.display = 'none'; const tot = fullPayload.candles.length, sl = document.getElementById('replaySlider'); sl.min = Math.max(1, tot - 80); sl.max = tot; replayIndex = parseInt(sl.min, 10); sl.value = replayIndex; applyReplayFrame(); } else { stopReplayPlay(); b.classList.remove('active'); b.innerText = '⏪ Replay OI'; c.style.display = 'none'; h.style.display = 'inline'; lastRenderKey = ""; loadFullScreenData(true, 'ALL'); } }
        function stopReplayPlay() { isReplayPlaying = false; if (replayTimer) { clearInterval(replayTimer); replayTimer = null; } document.getElementById('btnReplayPlay').innerText = '▶ Play'; }
        function toggleReplayPlay() { if (!isReplayMode) return; if (isReplayPlaying) { stopReplayPlay(); return; } isReplayPlaying = true; document.getElementById('btnReplayPlay').innerText = '⏸ Pause'; replayTimer = setInterval(() => { if (replayIndex < fullPayload.candles.length) { replayIndex++; document.getElementById('replaySlider').value = replayIndex; applyReplayFrame(); } else stopReplayPlay(); }, parseInt(document.getElementById('replaySpeed').value, 10) || 500); }
        function stepReplay(d) { if (!isReplayMode || !fullPayload) return; stopReplayPlay(); replayIndex = Math.max(1, Math.min(fullPayload.candles.length, replayIndex + d)); document.getElementById('replaySlider').value = replayIndex; applyReplayFrame(); }
        function onReplayScrub(v) { if (!isReplayMode) return; replayIndex = parseInt(v, 10); applyReplayFrame(); }
        function applyReplayFrame() { const d = fullPayload, sC = d.candles.slice(0, replayIndex), sE = d.spot_ema9.slice(0, replayIndex), curT = sC[sC.length - 1].time; document.getElementById('replayTimeLbl').innerText = formatIst(curT); renderChart(fsSpot, sC, sE, d.day_segments.spot, sLines, 0); renderChart(fsCe, (d.ce_candles || []).filter(c => c.time <= curT), (d.ce_ema9 || []).filter(e => e.time <= curT), d.day_segments.ce, cLines, d.levels.ce.target); renderChart(fsPe, (d.pe_candles || []).filter(c => c.time <= curT), (d.pe_ema9 || []).filter(e => e.time <= curT), d.day_segments.pe, pLines, d.levels.pe.target); scheduleSmoothOverlay(); }
        async function loadFullScreenData(fit = false, fitTarget = 'ALL') {
            try {
                const tf = document.getElementById('fsTfSelect').value;
                const d = await (await fetch(`/api/market_data?tf=${tf}&selected_ce_strike=${selectedCE}&selected_pe_strike=${selectedPE}`)).json();
                fullPayload = d; renderFsOptionChainTable(d); if (isReplayMode) return;
                document.getElementById('fsSpotBadge').innerText = `NIFTY: ₹${d.spot.toFixed(2)} ${d.ws_live ? '🟢' : ''}`;
                document.getElementById('fsPcrBadge').innerText = `PCR: ${d.oi_summary.pcr}`;
                document.getElementById('fs_lbl_ce').innerText = `CALL: ${d.active_ce} CE • ${d.levels.ce.status}`;
                document.getElementById('fs_lbl_pe').innerText = `PUT: ${d.active_pe} PE • ${d.levels.pe.status}`;
                const lsc = d.candles && d.candles.length ? d.candles[d.candles.length - 1] : null;
                const lce = d.ce_candles && d.ce_candles.length ? d.ce_candles[d.ce_candles.length - 1] : null;
                const lpe = d.pe_candles && d.pe_candles.length ? d.pe_candles[d.pe_candles.length - 1] : null;
                const nk = `${tf}_${d.active_ce}_${d.active_pe}_${lsc ? lsc.time : 0}_${lsc ? lsc.close : 0}_${lce ? lce.close : 0}_${lpe ? lpe.close : 0}`;
                if (fit || nk !== lastRenderKey) { lastRenderKey = nk; renderChart(fsSpot, d.candles, d.spot_ema9, d.day_segments.spot, sLines, 0); renderChart(fsCe, d.ce_candles, d.ce_ema9, d.day_segments.ce, cLines, d.levels.ce.target); renderChart(fsPe, d.pe_candles, d.pe_ema9, d.day_segments.pe, pLines, d.levels.pe.target); }
                if (fit) { if (fitTarget === 'ALL') { const t = d.candles ? d.candles.length : 0; t > 85 ? fsSpot.chart.timeScale().setVisibleLogicalRange({ from: t - 85, to: t + 6 }) : fsSpot.chart.timeScale().fitContent(); } if (fitTarget === 'ALL' || fitTarget === 'CE') fsCe.chart.timeScale().fitContent(); if (fitTarget === 'ALL' || fitTarget === 'PE') fsPe.chart.timeScale().fitContent(); }
                scheduleSmoothOverlay();
            } catch (e) {}
        }
        loadFullScreenData(true, 'ALL'); setInterval(() => loadFullScreenData(false, 'ALL'), 4000);
    </script>
</body>
</html>
"""

# ==================== 11. PAGE 4: /backtest (30-DAY BACKTEST) ====================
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
        .badge-up { background: #dcfce7; color: #15803d; padding: 3px 8px; border-radius: 4px; font-weight: 900; }
        .badge-dn { background: #fee2e2; color: #b91c1c; padding: 3px 8px; border-radius: 4px; font-weight: 900; }
        @media (max-width: 768px) {
            body { padding: 8px; overflow-x: auto; }
            .top-bar { flex-direction: column; align-items: flex-start; gap: 8px; padding: 10px; }
            .stats-grid { grid-template-columns: repeat(2, 1fr); gap: 8px; }
            table { display: block; overflow-x: auto; white-space: nowrap; }
        }
    </style>
</head>
<body>
    <div class="top-bar">
        <div>
            <h2 style="color:#0369a1; font-size:18px;">📅 HARI 47-70 STRATEGY — 30-DAY ZONE + RETEST/CLOSE BACKTEST</h2>
            <p style="font-size:12.5px; color:#475569; margin-top:2px;">Green Zone Uptrend: Entry 70, SL 47, Target +77 | Red Zone Downtrend: Entry 47, SL 70, Target -77</p>
        </div>
        <div style="display:flex; gap:8px; flex-wrap:wrap;">
            <a href="/scanner" class="btn-back" style="background:#ef4444;">🔥 Trade Desk</a>
            <a href="/replay" class="btn-back" style="background:#0369a1;">🎬 Replay</a>
            <a href="/oi" class="btn-back" style="background:#16a34a;">📊 OI Radar</a>
            <a href="/" class="btn-back">⬅️ Terminal</a>
        </div>
    </div>
    <div class="stats-grid">
        <div class="stat-card"><div class="stat-lbl">TOTAL DAYS</div><div class="stat-val" id="sDays">--</div></div>
        <div class="stat-card"><div class="stat-lbl">TOTAL TRADES (WIN %)</div><div class="stat-val" id="sTrades">--</div></div>
        <div class="stat-card"><div class="stat-lbl">TARGET HIT ✅</div><div class="stat-val" style="color:#16a34a;" id="sHits">--</div></div>
        <div class="stat-card"><div class="stat-lbl">SL HIT ❌</div><div class="stat-val" style="color:#dc2626;" id="sSls">--</div></div>
        <div class="stat-card"><div class="stat-lbl">NET POINTS</div><div class="stat-val" style="color:#0284c7;" id="sPts">--</div></div>
    </div>
    <table><thead><tr><th>DATE</th><th>OPEN / CLOSE</th><th>TREND ZONE</th><th>TRIGGER</th><th>ENTRY TIME</th><th>ENTRY</th><th>SL</th><th>TARGET</th><th>EXIT TIME</th><th>RESULT</th><th>POINTS</th></tr></thead><tbody id="btBody"><tr><td colspan="11">Calculating...</td></tr></tbody></table>
    <script>
        async function loadBacktest() {
            try {
                let d = await (await fetch('/api/backtest_data')).json();
                document.getElementById('sDays').innerText = d.summary.total_days;
                document.getElementById('sTrades').innerText = `${d.summary.total_trades} (${d.summary.win_rate}%)`;
                document.getElementById('sHits').innerText = d.summary.hits;
                document.getElementById('sSls').innerText = d.summary.sls;
                document.getElementById('sPts').innerText = (d.summary.net_pts >= 0 ? '+' : '') + d.summary.net_pts + ' pts';
                let rows = '';
                (d.days || []).forEach(day => {
                    if (!day.trades || !day.trades.length) rows += `<tr><td><b>${day.date}</b></td><td>${day.day_open} → ${day.day_close}</td><td colspan="8" style="color:#94a3b8;">આ દિવસે Zone + 47-70 Retest/Breakout બન્યો નથી</td><td>0.0</td></tr>`;
                    else day.trades.forEach(t => { rows += `<tr><td><b>${day.date}</b></td><td>${day.day_open} → ${day.day_close}</td><td><span class="${t.side.includes('UPTREND') ? 'badge-up' : 'badge-dn'}">${t.side}</span></td><td>${t.trigger || 'Breakout'}</td><td>${t.entry_time}</td><td style="color:#0369a1;"><b>${t.entry}</b></td><td style="color:#dc2626;">${t.sl}</td><td style="color:#16a34a;">${t.target}</td><td>${t.exit_time}</td><td><b>${t.result}</b></td><td style="color:${t.pts >= 0 ? '#16a34a' : '#dc2626'};font-weight:900;">${t.pts >= 0 ? '+' : ''}${t.pts}</td></tr>`; });
                });
                document.getElementById('btBody').innerHTML = rows;
            } catch (e) {}
        }
        loadBacktest();
    </script>
</body>
</html>
"""

# ==================== 12. PAGE 5: /scanner (FULL-SCREEN FIRE 47-70 TRADE DESK) ====================
SCANNER_HTML = r"""<!DOCTYPE html>
<html lang="gu">
<head>
    <title>Hari 47-70 Trade Desk (WebSocket Live + Sync + Pre-Alert)</title>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1.0">
    <style>
        * { box-sizing: border-box; margin: 0; padding: 0; font-family: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, sans-serif; }
        body { background: #f1f5f9; color: #0f172a; padding: 8px; height: 100vh; overflow-y: auto; }
        .top-bar { display: flex; justify-content: space-between; align-items: center; background: #ffffff; padding: 10px 16px; border-radius: 8px; border: 1.5px solid #cbd5e1; margin-bottom: 10px; }
        .btn { background: #0284c7; color: #fff; text-decoration: none; padding: 6px 12px; border-radius: 6px; font-weight: 800; font-size: 12px; border: none; cursor: pointer; }
        .btn-gt-on { background: #16a34a; }
        .btn-gt-off { background: #64748b; }
        .pre-alert-banner { background: #fef3c7; border: 2px solid #f59e0b; border-radius: 8px; padding: 10px 14px; margin-bottom: 10px; font-size: 13.5px; font-weight: 900; color: #92400e; display: none; }
        .grid-top { display: grid; grid-template-columns: repeat(4, 1fr); gap: 10px; margin-bottom: 10px; }
        .stat-card { background: #fff; border: 1.5px solid #cbd5e1; border-radius: 8px; padding: 10px; text-align: center; }
        .stat-lbl { font-size: 11px; color: #64748b; font-weight: 800; }
        .stat-val { font-size: 18px; font-weight: 900; margin-top: 3px; }
        .main-cols { display: grid; grid-template-columns: 1.35fr 1fr; gap: 10px; }
        .card { background: #fff; border: 1.5px solid #cbd5e1; border-radius: 8px; padding: 12px; }
        .card-hdr { font-size: 13px; font-weight: 900; color: #0369a1; border-bottom: 1.5px solid #e2e8f0; padding-bottom: 6px; margin-bottom: 8px; display: flex; justify-content: space-between; }
        table { width: 100%; border-collapse: collapse; font-size: 12px; text-align: center; }
        th { background: #e2e8f0; padding: 7px 4px; font-weight: 900; color: #1e293b; }
        td { padding: 7px 4px; border-bottom: 1px solid #e2e8f0; font-weight: 700; }
        .pill-sync { background: #dcfce7; color: #15803d; padding: 2px 7px; border-radius: 4px; font-weight: 900; }
        .pill-wait { background: #fef3c7; color: #b45309; padding: 2px 7px; border-radius: 4px; font-weight: 900; }
        .pill-nosync { background: #fee2e2; color: #b91c1c; padding: 2px 7px; border-radius: 4px; font-weight: 900; }
        .run-card { background: #ecfdf5; border: 1.5px solid #10b981; border-radius: 6px; padding: 8px 10px; margin-bottom: 8px; display: flex; justify-content: space-between; align-items: center; }
        .hit-row-ok { color: #15803d; font-weight: 900; }
        .hit-row-sl { color: #dc2626; font-weight: 900; }
        @media (max-width: 768px) {
            body { padding: 6px; height: auto; }
            .top-bar { flex-direction: column; align-items: flex-start; gap: 8px; padding: 10px; }
            .grid-top { grid-template-columns: repeat(2, 1fr); gap: 8px; }
            .main-cols { grid-template-columns: 1fr; gap: 10px; }
            .card { overflow-x: auto; }
            table { min-width: 520px; }
        }
    </style>
</head>
<body>
    <div class="top-bar">
        <div>
            <h2 style="font-size:17px; color:#0369a1;">🔥 HARI 47-70 — LIVE TRADE DESK (SYNC + PRE-ALERT + OI + RUNNING TRADES)</h2>
            <p style="font-size:11.5px; color:#475569;" id="deskClock">IST: --:--:-- | Golden Windows: 09:45–11:30 & 12:30–13:15</p>
        </div>
        <div style="display:flex; gap:6px; flex-wrap:wrap;">
            <button id="btnGolden" class="btn btn-gt-on" onclick="toggleGolden()">⏰ Golden Filter: ON</button>
            <button class="btn" style="background:#ef4444;" onclick="resetAllTrades()">🔓 Clear Running</button>
            <a href="/" class="btn">⬅️ 3-Charts</a>
            <a href="/replay" class="btn" style="background:#0369a1;">🎬 Replay</a>
            <a href="/oi" class="btn" style="background:#16a34a;">📊 OI Radar</a>
            <a href="/backtest" class="btn" style="background:#f59e0b;">📅 Backtest</a>
        </div>
    </div>
    <div class="pre-alert-banner" id="preAlertBox"></div>
    <div class="grid-top">
        <div class="stat-card"><div class="stat-lbl">NIFTY 50 SPOT</div><div class="stat-val" style="color:#0284c7;" id="dSpot">--</div></div>
        <div class="stat-card"><div class="stat-lbl">SPOT 47 / 70 & STATUS</div><div class="stat-val" style="color:#b45309; font-size:14px;" id="dSpotStatus">--</div></div>
        <div class="stat-card"><div class="stat-lbl">LIVE PCR & OI BIAS</div><div class="stat-val" id="dPcr">--</div></div>
        <div class="stat-card"><div class="stat-lbl">RUNNING / HIT TRADES</div><div class="stat-val" style="color:#16a34a;" id="dCounts">0 / 0</div></div>
    </div>
    <div class="main-cols">
        <div class="card">
            <div class="card-hdr"><span>🎯 ACTIVE 70→147 / 170→247 / 270→347 STRIKES (CE & PE)</span><span style="font-size:11px; color:#64748b;" id="wsBadge">Sync = Spot + Strike બંને કન્ફર્મ</span></div>
            <table><thead><tr><th>STRIKE</th><th>LTP</th><th>SL (47)</th><th>BUY (70)</th><th>TARGET</th><th>SLAB</th><th>OI / CHG</th><th>SYNC STATUS</th></tr></thead><tbody id="slabBody"><tr><td colspan="8">Loading active strikes...</td></tr></tbody></table>
        </div>
        <div style="display:flex; flex-direction:column; gap:10px;">
            <div class="card">
                <div class="card-hdr"><span>🔒 RUNNING (ચાલુ) TRADES</span><span style="font-size:11px; color:#047857;">Live P&L Tracked</span></div>
                <div id="runningBox"><div style="color:#64748b; font-size:12.5px;">અત્યારે કોઈ ચાલુ ટ્રેડ નથી.</div></div>
            </div>
            <div class="card">
                <div class="card-hdr"><span>🏆 TODAY TARGET HIT / SL HISTORY (70→147)</span><span id="hitBadge" style="color:#15803d; font-size:11px;">0 Trades</span></div>
                <table><thead><tr><th>TIME</th><th>STRIKE</th><th>SLAB</th><th>ENTRY→EXIT</th><th>PTS</th><th>RESULT</th></tr></thead><tbody id="hitBody"><tr><td colspan="6" style="color:#94a3b8;">હજુ સુધી કોઈ ટાર્ગેટ/SL હિટ થયો નથી.</td></tr></tbody></table>
            </div>
        </div>
    </div>
    <script>
        async function toggleGolden() { await fetch('/api/toggle_golden_time', { method: 'POST' }); loadDesk(); }
        async function resetAllTrades() { await fetch('/api/reset_lock', { method: 'POST' }); loadDesk(); }
        function renderSlabsAndRunning(preAlerts, slabStrikes, runningTrades, hitHistory) {
            const preBox = document.getElementById('preAlertBox');
            if (preAlerts && preAlerts.length) { preBox.style.display = 'block'; preBox.innerHTML = preAlerts.map(p => `<div>${p.msg} (LTP: ₹${p.ltp})</div>`).join(''); } else preBox.style.display = 'none';
            document.getElementById('slabBody').innerHTML = (slabStrikes || []).map(r => `<tr><td style="color:${r.side === 'CE' ? '#047857' : '#be123c'};font-weight:900;">${r.strike} ${r.side}</td><td><b>₹${r.ltp}</b></td><td style="color:#dc2626;">${r.lvl_47}</td><td style="color:#15803d;">${r.lvl_70}</td><td style="color:#0284c7;"><b>${r.target}</b></td><td>${r.slab}</td><td style="font-size:11px;color:#475569;">${r.oi_str} (${r.oi_chg_str})</td><td><span class="${r.sync_ok ? 'pill-sync' : (r.above_70 ? 'pill-nosync' : 'pill-wait')}">${r.sync_label}</span></td></tr>`).join('') || '<tr><td colspan="8">47–350 રેન્જમાં કોઈ સ્ટ્રાઈક નથી.</td></tr>';
            const rBox = document.getElementById('runningBox');
            rBox.innerHTML = (runningTrades && runningTrades.length) ? runningTrades.map(t => `<div class="run-card"><div><div style="font-weight:900;font-size:13.5px;">${t.strike} ${t.side} <span style="color:#0369a1;">(${t.slab})</span></div><div style="font-size:11.5px;color:#475569;">Entry: ₹${t.entry} | SL: ${t.sl} | TGT: ${t.target} | Time: ${t.time}</div></div><div style="text-align:right;"><div style="font-size:15px;font-weight:900;color:${t.pnl >= 0 ? '#15803d' : '#dc2626'};">${t.pnl >= 0 ? '+' : ''}${t.pnl} pts</div><div style="font-size:11px;font-weight:800;">LTP: ₹${t.ltp} (બાકી: ${t.rem_pts})</div></div></div>`).join('') : '<div style="color:#64748b; font-size:12.5px;">અત્યારે કોઈ ચાલુ (Running) ટ્રેડ નથી.</div>';
            if (hitHistory) {
                document.getElementById('hitBadge').innerText = `${hitHistory.length} Trades`;
                if (hitHistory.length) document.getElementById('hitBody').innerHTML = hitHistory.map(h => `<tr><td>${h.time}</td><td><b>${h.strike}</b></td><td>${h.slab}</td><td>${h.entry}→${h.exit}</td><td class="${h.result.includes('HIT ✅') ? 'hit-row-ok' : 'hit-row-sl'}">${h.pts >= 0 ? '+' : ''}${h.pts}</td><td class="${h.result.includes('HIT ✅') ? 'hit-row-ok' : 'hit-row-sl'}">${h.result}</td></tr>`).join('');
            }
        }
        function connectDeskWS() {
            const proto = location.protocol === 'https:' ? 'wss://' : 'ws://';
            const ws = new WebSocket(proto + location.host + '/ws/live');
            ws.onmessage = (evt) => {
                try {
                    const msg = JSON.parse(evt.data);
                    if (msg.spot) document.getElementById('dSpot').innerText = `₹${msg.spot.toFixed(2)} ${msg.ws_live ? '🟢' : ''}`;
                    document.getElementById('wsBadge').innerText = msg.ws_live ? '⚡ Angel WS LIVE (0.5s)' : 'Sync = Spot + Strike બંને કન્ફર્મ';
                    renderSlabsAndRunning(msg.pre_alerts, msg.slab_strikes, msg.running_trades, msg.hit_history);
                } catch (e) {}
            };
            ws.onclose = () => setTimeout(connectDeskWS, 2000);
        }
        connectDeskWS();
        async function loadDesk() {
            try {
                const d = await (await fetch('/api/fast_scanner')).json();
                const gt = d.golden_time || {}, gBtn = document.getElementById('btnGolden');
                gBtn.innerText = `⏰ Golden Filter: ${gt.enabled ? 'ON' : 'OFF'}`;
                gBtn.className = `btn ${gt.enabled ? 'btn-gt-on' : 'btn-gt-off'}`;
                document.getElementById('deskClock').innerText = `IST: ${gt.ist_clock || '--'} | Window: ${gt.is_active_now ? '🟢 GOLDEN TIME ACTIVE' : '🟡 OUTSIDE GOLDEN WINDOW'}`;
                document.getElementById('dSpot').innerText = `₹${d.spot.toFixed(2)} ${d.ws_live ? '🟢' : ''}`;
                document.getElementById('dSpotStatus').innerText = `${d.levels.spot_47} / ${d.levels.spot_70} • ${d.levels.spot_status}`;
                document.getElementById('dPcr').innerText = `${d.oi_summary.pcr} • ${d.oi_summary.signal.split(' ')[0]}`;
                document.getElementById('dPcr').style.color = d.oi_summary.bias_color;
                document.getElementById('dCounts').innerText = `${(d.running_trades || []).length} / ${(d.hit_history || []).length}`;
                renderSlabsAndRunning(d.pre_alerts, d.slab_strikes, d.running_trades, d.hit_history);
            } catch (e) {}
        }
        loadDesk(); setInterval(loadDesk, 2000);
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

@app.get("/scanner", response_class=HTMLResponse)
def page_scanner():
    return HTMLResponse(content=SCANNER_HTML, headers={"Cache-Control": "no-store, no-cache, must-revalidate"})
