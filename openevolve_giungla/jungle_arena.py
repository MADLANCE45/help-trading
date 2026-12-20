# jungle_arena.py — Evolutionary Multi-Species Shadow Arena + DeepSeek Regime Brain & Mutant Gate
import argparse
from bisect import bisect_right
import csv
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

COINS = [
    "BTC", "ETH", "SOL", "XRP", "DOGE", "ADA", "AVAX", "LINK", "LTC", "BCH",
    "PEPE", "SHIB", "WIF", "BONK", "FLOKI", "ORDI", "SUI", "NEAR", "ARB", "OP",
    "TIA", "SEI", "INJ", "APT", "WLD", "FIL", "LDO", "UNI", "TON", "JUP", "PYTH", "ONDO",
]

RSS_FEEDS = [
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("Cointelegraph", "https://cointelegraph.com/rss"),
    ("Decrypt", "https://decrypt.co/feed"),
    ("CryptoSlate", "https://cryptoslate.com/feed/"),
]

# Costanti di mercato & sicurezza
INITIAL_CAPITAL = 300.0
MIN_VOL_24H_USD = 20_000_000.0
EMERGENCY_VOL_24H_USD = 10_000_000.0
REBAL_MIN_HOURS = 44.0
DUST_DRIFT_PCT = 0.015
TAKER_FEE_ONEWAY = 0.00045
BT_ONEWAY_COST = 0.00065  # Fee 0.045% + stima spread 0.020% per esame mutanti

# Regole della Giungla
EVOLVE_EVERY_REBALS = 15       # Selezione naturale periodica (~30 giorni)
EXTINCTION_MIN_REBALS = 4      # Grazia minima prima dell'estinzione anticipata
EXTINCTION_MAX_DD_PCT = 18.0   # Morte improvvisa se supera 18% DD
EXTINCTION_MIN_PNL_PCT = -12.0 # Morte improvvisa se scende sotto -12%

# Configurazione AI (DeepSeek V4.1 Flash 1214 + Fallback)
DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash-1214"
FALLBACK_MODELS = [
    "google/gemini-2.5-flash",
    "openai/gpt-4o-mini",
]
MAX_ARENA_BUDGET_USD = 6.00
WEB_SEARCH_COST_USD = 0.001

ONE_BAR_MS = 4 * 3_600_000
DAY_MS = 86_400_000
OKX_BASE = "https://www.okx.com"
OR_URL = "https://openrouter.ai/api/v1/chat/completions"
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "jungle_arena_state.json"
HISTORY_FILE = HERE / "jungle_arena_history.csv"
EVOLUTION_LOG = HERE / "jungle_evolution_log.jsonl"

# Le 5 specie iniziali
INITIAL_SPECIES = [
    {
        "id": "alpha_king",
        "name": "Alpha #6 (Re)",
        "archetype": "Balanced Momentum + Carry + Trap",
        "protected": True,
        "generation": 1,
        "dna": {
            "lookback_bars": 84, "smooth_bars": 3, "top_k": 5, "keep_k": 9,
            "w_mom": 0.60, "w_fund": -0.25, "w_trap": -0.25, "w_rev": 0.00,
            "weighting": "equal",
        },
    },
    {
        "id": "scavenger_carry",
        "name": "Scavenger (Bear/Carry)",
        "archetype": "Heavy Funding Carry + Anti-Trap",
        "protected": False,
        "generation": 1,
        "dna": {
            "lookback_bars": 84, "smooth_bars": 3, "top_k": 5, "keep_k": 9,
            "w_mom": 0.30, "w_fund": -0.45, "w_trap": -0.35, "w_rev": 0.00,
            "weighting": "equal",
        },
    },
    {
        "id": "cheetah_fast",
        "name": "Cheetah (Fast 7d)",
        "archetype": "Fast Relative Momentum Rotator",
        "protected": False,
        "generation": 1,
        "dna": {
            "lookback_bars": 42, "smooth_bars": 2, "top_k": 5, "keep_k": 8,
            "w_mom": 0.65, "w_fund": -0.15, "w_trap": -0.20, "w_rev": 0.00,
            "weighting": "score_tilt",
        },
    },
    {
        "id": "rhino_volparity",
        "name": "Rhino (Vol-Parity)",
        "archetype": "Inverse-Volatility Defensive XSec",
        "protected": False,
        "generation": 1,
        "dna": {
            "lookback_bars": 84, "smooth_bars": 3, "top_k": 5, "keep_k": 9,
            "w_mom": 0.55, "w_fund": -0.25, "w_trap": -0.20, "w_rev": 0.00,
            "weighting": "inv_vol",
        },
    },
    {
        "id": "mutant_slot",
        "name": "Viper Gen-1 (Reversion+Carry)",
        "archetype": "Squeeze-Aware Mean-Reversion Hybrid",
        "protected": False,
        "generation": 1,
        "dna": {
            "lookback_bars": 60, "smooth_bars": 2, "top_k": 5, "keep_k": 9,
            "w_mom": 0.45, "w_fund": -0.25, "w_trap": -0.20, "w_rev": 0.15,
            "weighting": "inv_vol",
        },
    },
]


# ==============================================================================
# UTILITÀ API OKX & OPENROUTER
# ==============================================================================
def get_openrouter_key() -> str:
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if key:
        return key
    for env_path in (HERE / ".env", HERE.parent / ".env"):
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if line.startswith("OPENROUTER_API_KEY="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def fetch_okx_json(endpoint: str, params: dict, retries: int = 4):
    url = f"{OKX_BASE}{endpoint}?{urllib.parse.urlencode(params)}"
    for attempt in range(retries):
        req = urllib.request.Request(url, headers=HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                if body.get("code") == "0":
                    return body.get("data", [])
                if body.get("code") in ("50011", "50013"):
                    time.sleep(1.5 * (attempt + 1))
                    continue
                return []
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            time.sleep(1.2 * (attempt + 1))
    return []


def fetch_tickers_swap() -> dict:
    rows = fetch_okx_json("/api/v5/market/tickers", {"instType": "SWAP"})
    out = {}
    for r in rows:
        inst = r.get("instId", "")
        if not inst.endswith("-USDT-SWAP"):
            continue
        coin = inst.split("-")[0]
        try:
            bid = float(r.get("bidPx") or 0)
            ask = float(r.get("askPx") or 0)
            last = float(r.get("last") or 0)
            if bid > 0 and ask > 0:
                out[coin] = {"bid": bid, "ask": ask, "mid": (bid + ask) * 0.5, "last": last}
        except ValueError:
            continue
    return out


def fetch_candles_4h(inst_id: str, batches: int = 3) -> list:
    """Scarica fino a 300 candele 4H chiuse (~50 giorni) per segnale live + esame mutanti."""
    by_ts = {}
    batch1 = fetch_okx_json("/api/v5/market/candles", {"instId": inst_id, "bar": "4H", "limit": "100"})
    for row in batch1:
        if len(row) >= 9 and row[8] == "1":
            ts = int(row[0])
            o, h, l, c = float(row[1]), float(row[2]), float(row[3]), float(row[4])
            vol_usd = float(row[7]) if float(row[7]) > 0 else float(row[6]) * c
            by_ts[ts] = [ts, o, h, l, c, round(vol_usd, 2)]

    for _ in range(max(0, batches - 1)):
        if not by_ts:
            break
        oldest_ts = min(by_ts.keys())
        time.sleep(0.11)
        batch = fetch_okx_json(
            "/api/v5/market/history-candles",
            {"instId": inst_id, "bar": "4H", "limit": "100", "after": str(oldest_ts)},
        )
        if not batch:
            break
        added = 0
        for row in batch:
            if len(row) >= 9 and row[8] == "1":
                ts = int(row[0])
                if ts < oldest_ts:
                    o, h, l, c = float(row[1]), float(row[2]), float(row[3]), float(row[4])
                    vol_usd = float(row[7]) if float(row[7]) > 0 else float(row[6]) * c
                    by_ts[ts] = [ts, o, h, l, c, round(vol_usd, 2)]
                    added += 1
        if added == 0:
            break

    return [by_ts[k] for k in sorted(by_ts.keys())]


def fetch_funding_history(inst_id: str, days_back: int = 52) -> list:
    start_ms = int((time.time() - days_back * 86400) * 1000)
    by_ts = {}
    after_ts = None
    for _ in range(5):
        params = {"instId": inst_id, "limit": "100"}
        if after_ts is not None:
            params["after"] = str(after_ts)
        batch = fetch_okx_json("/api/v5/public/funding-rate-history", params)
        if not batch:
            break
        bmin = None
        for row in batch:
            ft = int(row["fundingTime"])
            rate = float(row.get("realizedRate") or row.get("fundingRate") or "0")
            bmin = ft if bmin is None else min(bmin, ft)
            by_ts[ft] = rate
        if bmin is None or bmin <= start_ms or (after_ts is not None and bmin >= after_ts):
            break
        after_ts = bmin
        time.sleep(0.11)
    return [[k, by_ts[k]] for k in sorted(by_ts.keys())]


def fetch_macro_rss(limit: int = 20) -> list:
    items = []
    seen = set()
    for src, url in RSS_FEEDS:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                root = ET.fromstring(resp.read())
            for it in root.findall(".//item")[:10]:
                title = (it.findtext("title") or "").strip()
                if title and title not in seen:
                    seen.add(title)
                    items.append(f"[{src}] {title}")
        except Exception:
            continue
    return items[:limit]


def extract_json_object(text: str) -> dict:
    cleaned = re.sub(r"```(?:json)?", "", text or "", flags=re.IGNORECASE).replace("```", "").strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("Nessun JSON valido nella risposta AI.")
    return json.loads(cleaned[start : end + 1])


def call_openrouter_resilient(
    api_key: str,
    messages: list,
    max_tokens: int = 1600,
    temperature: float = 0.25,
    use_web: bool = True,
) -> tuple:
    """Chiama DeepSeek con fallback automatico su Gemini/GPT e ritorna (parsed_dict, meta_dict)."""
    primary = os.environ.get("DEEPSEEK_MODEL", DEFAULT_MODEL)
    chain = [primary] + [m for m in FALLBACK_MODELS if m != primary]
    web_modes = (True, False) if use_web else (False,)
    errors = []

    for model in chain:
        for wb in web_modes:
            payload = {
                "model": model,
                "messages": messages,
                "temperature": temperature,
                "max_tokens": max_tokens,
            }
            if wb:
                payload["plugins"] = [
                    {"id": "web", "engine": "parallel", "mode": "fast", "max_results": 10}
                ]
            req = urllib.request.Request(
                OR_URL,
                data=json.dumps(payload).encode("utf-8"),
                headers={
                    "Authorization": f"Bearer {api_key}",
                    "Content-Type": "application/json",
                    "HTTP-Referer": "https://github.com/MADLANCE45/help-trading",
                    "X-Title": "JungleArena-DeepSeek-Engine",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=60) as resp:
                    body = json.loads(resp.read().decode("utf-8"))
                content = body["choices"][0]["message"]["content"]
                parsed = extract_json_object(content)
                usage = body.get("usage", {})
                p_tok = int(usage.get("prompt_tokens", 0))
                c_tok = int(usage.get("completion_tokens", 0))
                cost = (p_tok / 1e6) * 0.034 + (c_tok / 1e6) * 0.48 + (WEB_SEARCH_COST_USD if wb else 0.0)
                if isinstance(usage.get("cost"), (int, float)):
                    cost = float(usage["cost"])
                meta = {
                    "model": body.get("model") or model,
                    "web_grounded": wb,
                    "prompt_tokens": p_tok,
                    "completion_tokens": c_tok,
                    "cost_usd": round(cost, 6),
                    "fallback_note": errors[0] if errors else "",
                }
                return parsed, meta
            except Exception as exc:
                errors.append(f"{model}(web={wb}): {exc}")

    raise RuntimeError("Tutti i modelli AI hanno fallito: " + " | ".join(errors[-2:]))


# ==============================================================================
# MOTORE FEATURE & SEGNALE GENERALIZZATO PER DNA
# ==============================================================================
def calc_atr(candles, period=14):
    n = len(candles)
    atr = [0.0] * n
    if n <= period:
        return atr
    tr = [candles[0][2] - candles[0][3]]
    for i in range(1, n):
        h, l, pc = candles[i][2], candles[i][3], candles[i - 1][4]
        tr.append(max(h - l, abs(h - pc), abs(l - pc)))
    s = sum(tr[:period])
    for i in range(period, n):
        if i > period:
            s = s - (s / period) + tr[i]
        atr[i] = s / period
    return atr


def calc_ema(vals, period):
    if not vals:
        return []
    k = 2.0 / (period + 1.0)
    out = [vals[0]]
    for v in vals[1:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def sum_funding_between(f_ts, f_vals, start_ts_excl, end_ts_incl):
    if not f_ts:
        return 0.0
    lo = bisect_right(f_ts, start_ts_excl)
    hi = bisect_right(f_ts, end_ts_incl)
    return sum(f_vals[lo:hi]) if hi > lo else 0.0


def z_norm(arr):
    m = sum(arr) / len(arr)
    s = math.sqrt(sum((x - m) ** 2 for x in arr) / len(arr))
    return [(x - m) / s if s > 1e-9 else 0.0 for x in arr]


def build_base_series(candles, funding):
    """Pre-calcola gli array base una sola volta per coin, supportando qualsiasi lookback DNA."""
    n = len(candles)
    if n < 120:
        return None
    f_ts = [x[0] for x in funding]
    f_vals = [x[1] for x in funding]

    atr = calc_atr(candles, 14)
    closes = [c[4] for c in candles]
    vols = [c[5] for c in candles]
    ema42 = calc_ema(closes, 42)
    ts_to_idx = {candles[i][0]: i for i in range(n)}

    f24 = [0.0] * n
    vol24 = [0.0] * n
    ret_1b = [0.0] * n
    ret_6b = [0.0] * n
    trap = [0.0] * n
    dist_ema42 = [0.0] * n

    for i in range(n):
        bar_close = candles[i][0] + ONE_BAR_MS
        f24[i] = sum_funding_between(f_ts, f_vals, bar_close - DAY_MS, bar_close)
        if i >= 1 and closes[i - 1] > 0:
            ret_1b[i] = (closes[i] - closes[i - 1]) / closes[i - 1]
        if i >= 6 and closes[i - 6] > 0:
            ret_6b[i] = (closes[i] - closes[i - 6]) / closes[i - 6]
        if i >= 5:
            vol24[i] = sum(vols[i - 5 : i + 1])

    for i in range(60, n):
        ts, o, h, l, c, vol = candles[i]
        a = atr[i]
        if a <= 0 or c <= 0:
            continue
        rng = h - l
        upper_wick = (h - max(o, c)) / rng if rng > 0 else 0.0
        vol_sma24 = sum(vols[i - 23 : i + 1]) / 24.0
        vol_ratio = vol / vol_sma24 if vol_sma24 > 0 else 1.0

        f_24h = f24[i]
        f_eq8h = f_24h / 3.0
        win = f24[max(0, i - 59) : i + 1]
        fm = sum(win) / len(win)
        fs = math.sqrt(sum((x - fm) ** 2 for x in win) / len(win))
        f_z = (f_24h - fm) / fs if fs > 1e-6 else 0.0

        dist = (c - ema42[i]) / a
        dist_ema42[i] = dist
        trap[i] = (
            max(0.0, dist - 2.0) * 0.35
            + max(0.0, f_z - 1.0) * 0.35
            + (0.60 if (upper_wick > 0.45 and vol_ratio > 1.8) else 0.0)
            + max(0.0, (f_eq8h * 100.0) - 0.025) * 8.0
        )

    return {
        "candles": candles,
        "closes": closes,
        "ema42": ema42,
        "f_ts": f_ts,
        "f_vals": f_vals,
        "ts_to_idx": ts_to_idx,
        "f24": f24,
        "vol24": vol24,
        "ret_1b": ret_1b,
        "ret_6b": ret_6b,
        "trap": trap,
        "dist_ema42": dist_ema42,
        "lb_cache": {},
    }


def get_lb_stats(sdata: dict, idx: int, lb: int) -> tuple:
    """Ritorna (ret_lb, vol_lb) con cache per velocità durante il torneo dei mutanti."""
    key = (idx, lb)
    cached = sdata["lb_cache"].get(key)
    if cached is not None:
        return cached
    closes = sdata["closes"]
    if idx < lb or closes[idx - lb] <= 0:
        return 0.0, 0.01
    ret_lb = (closes[idx] - closes[idx - lb]) / closes[idx - lb]
    rets = sdata["ret_1b"][idx - lb + 1 : idx + 1]
    m = sum(rets) / len(rets)
    vol_lb = max(math.sqrt(sum((x - m) ** 2 for x in rets) / len(rets)), 0.005)
    res = (ret_lb, vol_lb)
    sdata["lb_cache"][key] = res
    return res


def sanitize_dna(raw: dict) -> dict:
    """Applica guardrail rigidi ai geni proposti da DeepSeek per impedire DNA instabili."""
    lb = int(round(float(raw.get("lookback_bars", 84))))
    lb = max(24, min(84, lb))
    sm = int(round(float(raw.get("smooth_bars", 3))))
    sm = max(1, min(4, sm))
    tk = int(round(float(raw.get("top_k", 5))))
    tk = max(4, min(6, tk))
    kk = int(round(float(raw.get("keep_k", 9))))
    kk = max(tk + 2, min(11, kk))

    w_mom = max(0.0, min(1.0, float(raw.get("w_mom", 0.55))))
    w_fund = max(-0.8, min(0.2, float(raw.get("w_fund", -0.25))))
    w_trap = max(-0.8, min(0.0, float(raw.get("w_trap", -0.20))))
    w_rev = max(-0.4, min(0.4, float(raw.get("w_rev", 0.0))))

    total_abs = abs(w_mom) + abs(w_fund) + abs(w_trap) + abs(w_rev)
    if total_abs < 0.15:
        w_mom, w_fund, w_trap, w_rev = 0.60, -0.25, -0.25, 0.0
    else:
        w_mom = round(w_mom / total_abs, 3)
        w_fund = round(w_fund / total_abs, 3)
        w_trap = round(w_trap / total_abs, 3)
        w_rev = round(w_rev / total_abs, 3)

    wt = str(raw.get("weighting", "equal")).strip().lower()
    if wt not in ("equal", "inv_vol", "score_tilt"):
        wt = "equal"

    return {
        "lookback_bars": lb,
        "smooth_bars": sm,
        "top_k": tk,
        "keep_k": kk,
        "w_mom": w_mom,
        "w_fund": w_fund,
        "w_trap": w_trap,
        "w_rev": w_rev,
        "weighting": wt,
    }


def compute_signal_for_dna(
    dna: dict,
    series_map: dict,
    ref_ts_window: list,
    tradable_coins: set,
    prev_longs: list,
    prev_shorts: list,
    lev: float = 1.0,
):
    """Calcola Long, Short e target_w per un dato DNA con paracadute liquidità 20M -> 10M."""
    lb = dna["lookback_bars"]
    sm = dna["smooth_bars"]
    tk = dna["top_k"]
    kk = dna["keep_k"]
    ts_slice = ref_ts_window[-sm:]
    latest_ts = ts_slice[-1]

    raw_by_ts = {}
    vol_latest = {}
    for ts in ts_slice:
        active = []
        for c, sd in series_map.items():
            idx = sd["ts_to_idx"].get(ts)
            if idx is not None and idx >= max(lb, 60) and sd["vol24"][idx] >= MIN_VOL_24H_USD:
                active.append((c, idx, sd))
        if len(active) < tk * 2 + 2:
            active = []
            for c, sd in series_map.items():
                idx = sd["ts_to_idx"].get(ts)
                if idx is not None and idx >= max(lb, 60) and sd["vol24"][idx] >= EMERGENCY_VOL_24H_USD:
                    active.append((c, idx, sd))
        if len(active) < tk * 2:
            continue

        moms, funds, traps, revs = [], [], [], []
        for c, idx, sd in active:
            ret_lb, vol_lb = get_lb_stats(sd, idx, lb)
            moms.append(ret_lb / vol_lb)
            funds.append(sd["f24"][idx])
            traps.append(sd["trap"][idx])
            revs.append(-sd["ret_6b"][idx] / vol_lb)
            if ts == latest_ts:
                vol_latest[c] = vol_lb

        zm, zf, zt, zr = z_norm(moms), z_norm(funds), z_norm(traps), z_norm(revs)
        raw_by_ts[ts] = {
            c: (
                dna["w_mom"] * zm[k]
                + dna["w_fund"] * zf[k]
                + dna["w_trap"] * zt[k]
                + dna["w_rev"] * zr[k]
            )
            for k, (c, _, _) in enumerate(active)
        }

    if latest_ts not in raw_by_ts:
        return [], [], {}, 0

    ranked = []
    for c in raw_by_ts[latest_ts]:
        if c not in tradable_coins:
            continue
        hist = [raw_by_ts[t][c] for t in ts_slice if t in raw_by_ts and c in raw_by_ts[t]]
        ranked.append((sum(hist) / len(hist), c))
    ranked.sort(key=lambda x: x[0], reverse=True)

    n_act = len(ranked)
    if n_act < tk * 2:
        return [], [], {}, n_act

    rank_pos = {c: i for i, (_, c) in enumerate(ranked)}
    p_l, p_s = set(prev_longs), set(prev_shorts)

    kept_l = sorted([c for c in p_l if c in rank_pos and rank_pos[c] < kk], key=lambda c: rank_pos[c])
    longs = kept_l[:tk]
    l_set = set(longs)
    for _, c in ranked:
        if len(longs) >= tk:
            break
        if c not in l_set:
            longs.append(c)
            l_set.add(c)

    kept_s = sorted(
        [c for c in p_s if c in rank_pos and c not in l_set and rank_pos[c] >= (n_act - kk)],
        key=lambda c: rank_pos[c],
        reverse=True,
    )
    shorts = kept_s[:tk]
    s_set = set(shorts)
    for _, c in reversed(ranked):
        if len(shorts) >= tk:
            break
        if c not in l_set and c not in s_set:
            shorts.append(c)
            s_set.add(c)

    def build_side_weights(coin_list, sign):
        mode = dna["weighting"]
        if mode == "inv_vol":
            raw_w = [1.0 / max(vol_latest.get(c, 0.02), 0.005) for c in coin_list]
        elif mode == "score_tilt":
            raw_w = [1.0 + 0.45 * ((len(coin_list) - 1 - i) / max(len(coin_list) - 1, 1)) for i in range(len(coin_list))]
        else:
            raw_w = [1.0] * len(coin_list)
        s = sum(raw_w) or 1.0
        norm = [min(0.40, w / s) for w in raw_w]
        s2 = sum(norm) or 1.0
        return {c: sign * 0.50 * lev * (norm[i] / s2) for i, c in enumerate(coin_list)}

    target_w = {}
    target_w.update(build_side_weights(longs, +1.0))
    target_w.update(build_side_weights(shorts, -1.0))
    return longs, shorts, target_w, n_act


# ==============================================================================
# ESAME D'INGRESSO MUTANTI (MINI-BACKTEST ~35 GIORNI SU DATI LIVE OKX)
# ==============================================================================
def mini_backtest_dna(dna: dict, series_map: dict, btc_ts: list) -> dict:
    """Valuta un DNA candidato sugli ultimi ~35 giorni reali di OKX prima di ammetterlo nell'Arena."""
    start_idx = 90
    if len(btc_ts) < start_idx + 24:
        return {"passed": False, "reason": "Storico insufficiente", "fitness": -999.0}

    rebal_indices = list(range(start_idx, len(btc_ts), 12))  # Ogni 12 barre = 48h
    tradable = set(series_map.keys())

    equity = INITIAL_CAPITAL
    peak = INITIAL_CAPITAL
    max_dd = 0.0
    total_cost_eur = 0.0
    turnovers = []
    positions = {}  # {coin: (qty, entry_px)}
    prev_l, prev_s = [], []
    last_ts = 0

    for bi in rebal_indices:
        ts = btc_ts[bi]
        # 1. Regolamento PnL & Funding dal ciclo precedente
        if last_ts > 0 and positions:
            for c, (qty, epx) in list(positions.items()):
                sd = series_map.get(c)
                if not sd:
                    continue
                cidx = sd["ts_to_idx"].get(ts)
                if cidx is None:
                    continue
                px = sd["closes"][cidx]
                f_sum = sum_funding_between(sd["f_ts"], sd["f_vals"], last_ts, ts)
                equity += qty * (px - epx) - qty * px * f_sum
                positions[c] = (qty, px)

        if equity <= 50.0:
            return {"passed": False, "reason": "Liquidato nel test", "fitness": -999.0}

        ref_win = btc_ts[max(0, bi - 4) : bi + 1]
        longs, shorts, target_w, _ = compute_signal_for_dna(
            dna, series_map, ref_win, tradable, prev_l, prev_s, lev=1.0
        )
        if not target_w:
            continue

        # 2. Esecuzione e costi
        traded_noz = 0.0
        all_c = set(positions.keys()) | set(target_w.keys())
        new_pos = {}
        for c in all_c:
            sd = series_map.get(c)
            if not sd or ts not in sd["ts_to_idx"]:
                continue
            px = sd["closes"][sd["ts_to_idx"][ts]]
            old_qty = positions[c][0] if c in positions else 0.0
            tw = target_w.get(c, 0.0)
            target_qty = (equity * tw) / px if tw != 0.0 else 0.0
            dq = target_qty - old_qty
            traded = abs(dq) * px
            if old_qty != 0.0 and tw != 0.0 and (old_qty * tw > 0) and (traded / equity < DUST_DRIFT_PCT):
                new_pos[c] = (old_qty, px)
                continue
            traded_noz += traded
            if abs(target_qty * px) >= 0.10:
                new_pos[c] = (target_qty, px)

        cost = traded_noz * BT_ONEWAY_COST
        equity -= cost
        total_cost_eur += cost
        turnovers.append((traded_noz / max(equity, 1e-9)) * 100.0)

        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak * 100.0)
        positions = new_pos
        prev_l, prev_s = longs, shorts
        last_ts = ts

    ret_pct = (equity / INITIAL_CAPITAL - 1.0) * 100.0
    cost_pct = (total_cost_eur / INITIAL_CAPITAL) * 100.0
    avg_turn = sum(turnovers[1:]) / max(len(turnovers) - 1, 1) if len(turnovers) > 1 else 100.0
    fitness = ret_pct - 1.5 * max_dd - 0.5 * cost_pct
    passed = (len(turnovers) >= 5) and (max_dd <= 22.0) and (avg_turn <= 125.0)

    return {
        "passed": passed,
        "rebalances": len(turnovers),
        "ret_pct": round(ret_pct, 2),
        "max_dd_pct": round(max_dd, 2),
        "cost_pct": round(cost_pct, 2),
        "avg_turnover_pct": round(avg_turn, 1),
        "fitness": round(fitness, 2),
    }


# ==============================================================================
# MOTORE ESECUZIONE PORTAFOGLIO LIVE (REALE BID/ASK + FUNDING)
# ==============================================================================
def new_portfolio_dict(capital: float = INITIAL_CAPITAL) -> dict:
    return {
        "initial_capital": round(capital, 4),
        "wallet_balance": round(capital, 4),
        "last_equity": round(capital, 4),
        "peak_equity": round(capital, 4),
        "max_dd_pct": 0.0,
        "total_fees_eur": 0.0,
        "total_spread_eur": 0.0,
        "total_funding_eur": 0.0,
        "rebalance_count": 0,
        "win_periods": 0,
        "period_returns": [],
        "longs": [],
        "shorts": [],
        "positions": {},
    }


def calc_fitness(port: dict) -> float:
    cum_pnl = (port["last_equity"] / port["initial_capital"] - 1.0) * 100.0
    cost_pct = ((port["total_fees_eur"] + port["total_spread_eur"]) / port["initial_capital"]) * 100.0
    return round(cum_pnl - 1.5 * port["max_dd_pct"] - 0.5 * cost_pct, 3)


def execute_rebalance_on_portfolio(
    port: dict,
    target_w: dict,
    longs: list,
    shorts: list,
    tickers: dict,
    series_map: dict,
    last_rebal_ts: int,
    now_ms: int,
) -> dict:
    # 1. Funding maturato
    fund_pnl = 0.0
    if last_rebal_ts > 0 and port["rebalance_count"] > 0:
        for coin, pos in port["positions"].items():
            if coin in series_map and coin in tickers:
                f_sum = sum_funding_between(
                    series_map[coin]["f_ts"], series_map[coin]["f_vals"], last_rebal_ts, now_ms
                )
                fund_pnl += -pos["qty"] * tickers[coin]["mid"] * f_sum
    port["wallet_balance"] += fund_pnl
    port["total_funding_eur"] = round(port["total_funding_eur"] + fund_pnl, 4)

    prev_eq = port.get("last_equity", port["initial_capital"])
    eq_before = port["wallet_balance"] + sum(
        pos["qty"] * (tickers[c]["mid"] - pos["entry_px"])
        for c, pos in port["positions"].items()
        if c in tickers
    )

    # 2. Ordini su Bid/Ask reali
    all_coins = sorted(set(port["positions"].keys()) | set(target_w.keys()))
    fees = 0.0
    spread = 0.0
    traded_noz = 0.0

    for coin in all_coins:
        tk = tickers.get(coin)
        if not tk:
            continue
        mid, bid, ask = tk["mid"], tk["bid"], tk["ask"]
        old_pos = port["positions"].get(coin)
        old_qty = old_pos["qty"] if old_pos else 0.0
        old_epx = old_pos["entry_px"] if old_pos else 0.0

        tw = target_w.get(coin, 0.0)
        target_noz = eq_before * tw
        cur_noz = old_qty * mid

        if old_qty != 0.0 and tw != 0.0 and (old_qty * tw > 0):
            if abs(target_noz - cur_noz) / max(eq_before, 1e-9) < DUST_DRIFT_PCT:
                continue

        target_qty = target_noz / mid if tw != 0.0 else 0.0
        dq = target_qty - old_qty
        if abs(dq * mid) < 0.10:
            continue

        exec_px = ask if dq > 0 else bid
        noz = abs(dq) * exec_px
        fee = noz * TAKER_FEE_ONEWAY
        spr = abs(dq) * abs(exec_px - mid)
        fees += fee
        spread += spr
        traded_noz += noz

        realized = 0.0
        if old_qty == 0.0 or (old_qty * dq > 0):
            new_qty = old_qty + dq
            new_epx = (abs(old_qty) * old_epx + abs(dq) * exec_px) / abs(new_qty)
            port["positions"][coin] = {"qty": new_qty, "entry_px": new_epx}
        elif abs(dq) <= abs(old_qty):
            side_old = 1.0 if old_qty > 0 else -1.0
            realized = abs(dq) * (exec_px - old_epx) * side_old
            rem_qty = old_qty + dq
            if abs(rem_qty * mid) < 0.10:
                port["positions"].pop(coin, None)
            else:
                port["positions"][coin] = {"qty": rem_qty, "entry_px": old_epx}
        else:
            side_old = 1.0 if old_qty > 0 else -1.0
            realized = abs(old_qty) * (exec_px - old_epx) * side_old
            port["positions"][coin] = {"qty": target_qty, "entry_px": exec_px}

        port["wallet_balance"] += realized - fee

    eq_after = port["wallet_balance"] + sum(
        pos["qty"] * (tickers[c]["mid"] - pos["entry_px"])
        for c, pos in port["positions"].items()
        if c in tickers
    )

    period_pct = ((eq_after / prev_eq) - 1.0) * 100.0 if port["rebalance_count"] > 0 else 0.0
    cum_pct = ((eq_after / port["initial_capital"]) - 1.0) * 100.0
    turnover_pct = (traded_noz / max(eq_before, 1e-9)) * 100.0

    port["peak_equity"] = max(port["peak_equity"], eq_after)
    dd_now = (port["peak_equity"] - eq_after) / port["peak_equity"] * 100.0
    port["max_dd_pct"] = round(max(port["max_dd_pct"], dd_now), 4)
    port["total_fees_eur"] = round(port["total_fees_eur"] + fees, 4)
    port["total_spread_eur"] = round(port["total_spread_eur"] + spread, 4)
    port["last_equity"] = round(eq_after, 4)
    if port["rebalance_count"] > 0:
        if period_pct > 0:
            port["win_periods"] += 1
        port["period_returns"] = (port["period_returns"] + [round(period_pct, 3)])[-20:]
    port["rebalance_count"] += 1
    port["longs"] = longs
    port["shorts"] = shorts

    return {
        "equity": eq_after,
        "period_pct": period_pct,
        "cum_pct": cum_pct,
        "max_dd_pct": port["max_dd_pct"],
        "funding": fund_pnl,
        "fees": fees,
        "spread": spread,
        "turnover_pct": turnover_pct,
        "fitness": calc_fitness(port),
    }


# ==============================================================================
# CERVELLO DEEPSEEK: TELEMETRIA, REGIME BRAIN & MOTORE EVOLUTIVO
# ==============================================================================
def compute_market_telemetry(series_map: dict, btc_ts: list) -> dict:
    latest_ts = btc_ts[-1]
    btc_sd = series_map["BTC"]
    b_idx = btc_sd["ts_to_idx"][latest_ts]
    btc_c = btc_sd["closes"][b_idx]
    btc_24h = btc_sd["ret_6b"][b_idx] * 100.0
    btc_7d = get_lb_stats(btc_sd, b_idx, 42)[0] * 100.0
    btc_14d = get_lb_stats(btc_sd, b_idx, 84)[0] * 100.0

    above_ema = 0
    rets_14d = []
    rets_48h = []
    funds_24h = []
    liquid_20m = 0

    for c, sd in series_map.items():
        idx = sd["ts_to_idx"].get(latest_ts)
        if idx is None or idx < 84:
            continue
        if sd["vol24"][idx] >= MIN_VOL_24H_USD:
            liquid_20m += 1
        if sd["closes"][idx] > sd["ema42"][idx]:
            above_ema += 1
        r14 = get_lb_stats(sd, idx, 84)[0] * 100.0
        r48 = ((sd["closes"][idx] - sd["closes"][idx - 12]) / sd["closes"][idx - 12]) * 100.0
        rets_14d.append((r14, c))
        rets_48h.append((r48, c))
        funds_24h.append(sd["f24"][idx] * 100.0)

    rets_14d.sort(reverse=True)
    rets_48h.sort(reverse=True)
    n_c = max(len(rets_14d), 1)
    r14_vals = [x[0] for x in rets_14d]
    mean_r14 = sum(r14_vals) / n_c
    disp_14d = math.sqrt(sum((x - mean_r14) ** 2 for x in r14_vals) / n_c)
    avg_fund = sum(funds_24h) / max(len(funds_24h), 1)

    return {
        "btc_price": round(btc_c, 1),
        "btc_24h_pct": round(btc_24h, 2),
        "btc_7d_pct": round(btc_7d, 2),
        "btc_14d_pct": round(btc_14d, 2),
        "btc_dist_ema42_atr": round(btc_sd["dist_ema42"][b_idx], 2),
        "breadth_above_ema42_pct": round((above_ema / n_c) * 100.0, 1),
        "cross_sectional_dispersion_14d": round(disp_14d, 2),
        "avg_funding_24h_pct": round(avg_fund, 4),
        "liquid_coins_20m": liquid_20m,
        "top3_48h": [f"{c}({r:+.1f}%)" for r, c in rets_48h[:3]],
        "bot3_48h": [f"{c}({r:+.1f}%)" for r, c in rets_48h[-3:]],
        "top3_14d": [f"{c}({r:+.1f}%)" for r, c in rets_14d[:3]],
        "bot3_14d": [f"{c}({r:+.1f}%)" for r, c in rets_14d[-3:]],
    }


def run_deepseek_regime_brain(state: dict, telemetry: dict, rss: list) -> dict:
    """Chiede a DeepSeek un'analisi di regime e lo score di adattamento delle 5 specie per Apex Meta."""
    species_ids = [s["id"] for s in state["species"]]
    default_fit = {sid: 0.5 for sid in species_ids}
    out = {
        "used": False,
        "regime": "UNKNOWN",
        "confidence": 0.5,
        "macro_thesis": "",
        "risk_warning": "",
        "species_fit": default_fit,
        "cost_usd": 0.0,
        "model": "",
        "error": "",
    }

    api_key = get_openrouter_key()
    if not api_key:
        out["error"] = "OPENROUTER_API_KEY mancante"
        return out
    if state.get("ai_spend_usd", 0.0) >= MAX_ARENA_BUDGET_USD:
        out["error"] = f"Cap budget Arena (${MAX_ARENA_BUDGET_USD:.2f}) raggiunto"
        return out

    sp_summary = []
    for sp in state["species"]:
        p = sp["portfolio"]
        sp_summary.append({
            "id": sp["id"],
            "name": sp["name"],
            "archetype": sp["archetype"],
            "dna": sp["dna"],
            "rebalances": p["rebalance_count"],
            "cum_pnl_pct": round((p["last_equity"] / p["initial_capital"] - 1.0) * 100.0, 2),
            "max_dd_pct": round(p["max_dd_pct"], 2),
            "fitness": calc_fitness(p),
        })

    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    system_prompt = (
        "Sei il Chief Quantitative Strategist di 'Jungle Arena', un sistema evolutivo crypto market-neutral "
        "su perpetual OKX (5 specie in competizione ogni 48h). "
        "Analizza la telemetria quantitativa, i titoli RSS e il contesto web live, poi:\n"
        "1) Classifica il regime attuale in UNO tra: BEAR_PANIC, BEAR_GRIND, SIDEWAYS_CHOP, BULL_TREND, SQUEEZE_ROTATION.\n"
        "2) Valuta quanto il DNA di CIASCUNA delle 5 specie è adatto al regime delle prossime 48-96 ore "
        "(punteggio 0.10 = pessimo fit, 0.50 = neutro, 0.95 = ideale).\n"
        "   - Esempio: in SQUEEZE_ROTATION o alta volatilità premia inv_vol e carry/reversion; in trend pulito premia momentum; "
        "     in mercato laterale premia mean-reversion e carry.\n"
        "3) Segnala eventuali rischi sistemici immediati (exchange, macro FOMC/CPI, stablecoin, exploit major).\n"
        "Rispondi ESCLUSIVAMENTE con JSON puro:\n"
        '{"regime":"...","confidence":0.0,"macro_thesis":"2-3 frasi dense con dati reali",'
        '"risk_warning":"nessuno oppure avviso sintetico",'
        '"species_fit":{"alpha_king":0.7,"scavenger_carry":0.6,"cheetah_fast":0.4,"rhino_volparity":0.8,"mutant_slot":0.5},'
        '"species_rationale":{"alpha_king":"breve motivo"}}'
    )
    user_prompt = (
        f"Data: {today_utc}\n"
        f"TELEMETRIA OKX LIVE:\n{json.dumps(telemetry, indent=2)}\n\n"
        f"SPECIE ATTIVE NELL'ARENA:\n{json.dumps(sp_summary, indent=2)}\n\n"
        f"HEADLINES RSS CRYPTO:\n" + ("\n".join(rss) if rss else "(nessuno)")
    )

    try:
        parsed, meta = call_openrouter_resilient(
            api_key,
            [{"role": "system", "content": system_prompt}, {"role": "user", "content": user_prompt}],
            max_tokens=2500,
            temperature=0.2,
            use_web=True,
        )
        out["used"] = True
        out["model"] = meta["model"]
        out["cost_usd"] = meta["cost_usd"]
        out["regime"] = str(parsed.get("regime", "UNKNOWN")).upper()[:30]
        out["confidence"] = max(0.0, min(1.0, float(parsed.get("confidence", 0.5))))
        out["macro_thesis"] = str(parsed.get("macro_thesis", "")).strip()[:600]
        out["risk_warning"] = str(parsed.get("risk_warning", "")).strip()[:450]

        raw_fit = parsed.get("species_fit") or {}
        fit = {}
        for sid in species_ids:
            val = float(raw_fit.get(sid, 0.5))
            fit[sid] = round(max(0.10, min(0.95, val)), 3)
        out["species_fit"] = fit

        log_entry = {
            "event": "regime_allocation",
            "timestamp_utc": today_utc,
            "model": meta["model"],
            "web_grounded": meta["web_grounded"],
            "cost_usd": meta["cost_usd"],
            "tokens": {"in": meta["prompt_tokens"], "out": meta["completion_tokens"]},
            "regime": out["regime"],
            "confidence": out["confidence"],
            "macro_thesis": out["macro_thesis"],
            "risk_warning": out["risk_warning"],
            "species_fit": fit,
            "species_rationale": parsed.get("species_rationale", {}),
        }
        with open(EVOLUTION_LOG, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(log_entry, ensure_ascii=False) + "\n")
    except Exception as exc:
        out["error"] = str(exc)

    return out


def compute_apex_weights(state: dict, species_fit: dict) -> dict:
    """Combina Fitness empirica (65%) + Regime Fit DeepSeek (35%) con floor/cap di sicurezza."""
    species = state["species"]
    has_history = any(sp["portfolio"]["rebalance_count"] >= 2 for sp in species)

    if has_history:
        fits = [calc_fitness(sp["portfolio"]) for sp in species]
        max_f = max(fits)
        # Softmax dolce (temperatura 6.0) per evitare sbalzi violenti
        exp_f = [math.exp(max(-10.0, (f - max_f) / 6.0)) for f in fits]
        sum_ef = sum(exp_f) or 1.0
        emp_w = {sp["id"]: exp_f[i] / sum_ef for i, sp in enumerate(species)}
    else:
        emp_w = {sp["id"]: 1.0 / len(species) for sp in species}

    ai_sum = sum(species_fit.get(sp["id"], 0.5) for sp in species) or 1.0
    ai_w = {sp["id"]: species_fit.get(sp["id"], 0.5) / ai_sum for sp in species}

    alpha_emp = 0.65 if has_history else 0.30
    blended = {}
    for sp in species:
        sid = sp["id"]
        w = alpha_emp * emp_w[sid] + (1.0 - alpha_emp) * ai_w[sid]
        blended[sid] = max(0.05, min(0.45, w))

    tot = sum(blended.values()) or 1.0
    return {k: round(v / tot, 4) for k, v in blended.items()}


def run_evolution_round(
    state: dict,
    victim_idx: int,
    reason: str,
    telemetry: dict,
    series_map: dict,
    btc_ts: list,
) -> dict:
    """Autopsia DeepSeek + generazione 3 DNA mutanti + Esame d'ingresso 35g + 2° turno di auto-correzione."""
    victim = state["species"][victim_idx]
    api_key = get_openrouter_key()
    if not api_key or state.get("ai_spend_usd", 0.0) >= MAX_ARENA_BUDGET_USD:
        return {"evolved": False, "error": "Chiave AI mancante o budget esaurito."}

    board = []
    for sp in state["species"]:
        p = sp["portfolio"]
        board.append({
            "id": sp["id"],
            "name": sp["name"],
            "generation": sp["generation"],
            "dna": sp["dna"],
            "rebalances": p["rebalance_count"],
            "cum_pnl_pct": round((p["last_equity"] / p["initial_capital"] - 1.0) * 100.0, 2),
            "max_dd_pct": round(p["max_dd_pct"], 2),
            "funding_eur": p["total_funding_eur"],
            "fees_spread_eur": round(p["total_fees_eur"] + p["total_spread_eur"], 3),
            "recent_returns": p["period_returns"][-8:],
            "fitness": calc_fitness(p),
        })

    system_prompt = (
        "Sei il Motore Evolutivo di 'Jungle Arena' (stile OpenEvolve) per strategie crypto cross-sectional market-neutral.\n"
        "Una specie è appena stata ELIMINATA per selezione naturale. Devi:\n"
        "1) Fare un'autopsia tecnica spietata sul perché è fallita.\n"
        "2) Progettare 3 DNA MUTANTI candidati DIVERSI tra loro (e diversi dalle specie sopravvissute) "
        "che verranno immediatamente testati su un mini-backtest live OKX di ~35 giorni.\n"
        "Spazio dei geni consentito (obbligatorio):\n"
        "- lookback_bars: int tra 24 (4 giorni) e 84 (14 giorni)\n"
        "- smooth_bars: int tra 1 e 4\n"
        "- top_k: int tra 4 e 6\n"
        "- keep_k: int tra 7 e 11 (isteresi anti-turnover)\n"
        "- w_mom: float [0.0, 1.0] (momentum risk-adjusted)\n"
        "- w_fund: float [-0.8, 0.2] (negativo = shorta coin con funding alto / carry)\n"
        "- w_trap: float [-0.8, 0.0] (negativo = evita blow-off top)\n"
        "- w_rev: float [-0.4, 0.4] (positivo = mean-reversion 24h anti-squeeze)\n"
        "- weighting: 'equal' | 'inv_vol' | 'score_tilt'\n"
        "Rispondi ESCLUSIVAMENTE con JSON puro:\n"
        '{"autopsy":"diagnosi sintetica","candidates":[{"name":"Nome Specie","archetype":"breve descrizione",'
        '"hypothesis":"perché dovrebbe battere il regime attuale","dna":{"lookback_bars":60,"smooth_bars":2,'
        '"top_k":5,"keep_k":9,"w_mom":0.45,"w_fund":-0.30,"w_trap":-0.15,"w_rev":0.10,"weighting":"inv_vol"}}]}'
    )

    user_prompt = (
        f"MOTIVO ESTINZIONE: {reason}\n"
        f"VITTIMA ELIMINATA: {victim['name']} (Gen {victim['generation']}) — DNA: {json.dumps(victim['dna'])}\n\n"
        f"CLASSIFICA COMPLETA ARENA:\n{json.dumps(board, indent=2)}\n\n"
        f"TELEMETRIA MERCATO ATTUALE:\n{json.dumps(telemetry, indent=2)}\n\n"
        "Genera autopsia e 3 candidati mutanti."
    )

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    total_cost = 0.0
    tested_all = []
    autopsy = ""
    best_cand = None

    for round_num in (1, 2):
        parsed, meta = call_openrouter_resilient(
            api_key, messages, max_tokens=2000, temperature=0.35, use_web=(round_num == 1)
        )
        total_cost += meta["cost_usd"]
        if round_num == 1:
            autopsy = str(parsed.get("autopsy", "")).strip()[:500]

        round_results = []
        for cand in (parsed.get("candidates") or [])[:3]:
            clean_dna = sanitize_dna(cand.get("dna") or {})
            bt = mini_backtest_dna(clean_dna, series_map, btc_ts)
            entry = {
                "round": round_num,
                "name": str(cand.get("name", f"Mutant-G{victim['generation']+1}"))[:40],
                "archetype": str(cand.get("archetype", "Evolved XSec"))[:80],
                "hypothesis": str(cand.get("hypothesis", ""))[:240],
                "dna": clean_dna,
                "backtest": bt,
            }
            round_results.append(entry)
            tested_all.append(entry)

        valid = [c for c in tested_all if c["backtest"].get("passed")]
        if valid:
            valid.sort(key=lambda x: x["backtest"]["fitness"], reverse=True)
            best_cand = valid[0]
            if best_cand["backtest"]["fitness"] > 0.0 or round_num == 2:
                break

        # Turno 2 di auto-correzione se nessun candidato ha battuto lo zero o superato il gate
        if round_num == 1:
            feedback = json.dumps(
                [{"name": c["name"], "dna": c["dna"], "backtest_35d": c["backtest"]} for c in round_results],
                indent=2,
            )
            messages.append({"role": "assistant", "content": json.dumps(parsed)})
            messages.append({
                "role": "user",
                "content": (
                    f"RISULTATI ESAME D'INGRESSO (35g live OKX) DEI 3 CANDIDATI:\n{feedback}\n\n"
                    "Nessun candidato ha ottenuto Fitness > 0 superando il gate. "
                    "Analizza i loro errori (drawdown, turnover o segnale debole) e genera 3 NUOVI candidati "
                    "migliorati nello stesso formato JSON."
                ),
            })

    state["ai_spend_usd"] = round(state.get("ai_spend_usd", 0.0) + total_cost, 6)

    if not best_cand and tested_all:
        tested_all.sort(key=lambda x: x["backtest"]["fitness"], reverse=True)
        best_cand = tested_all[0]

    if not best_cand:
        return {"evolved": False, "error": "DeepSeek non ha prodotto candidati validi."}

    new_gen = victim["generation"] + 1
    new_species = {
        "id": victim["id"],
        "name": f"{best_cand['name']} (G{new_gen})",
        "archetype": best_cand["archetype"],
        "protected": False,
        "generation": new_gen,
        "dna": best_cand["dna"],
        "born_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "parent_autopsy": autopsy[:240],
        "hypothesis": best_cand["hypothesis"],
        "entry_bt": best_cand["backtest"],
        "portfolio": new_portfolio_dict(INITIAL_CAPITAL),
    }

    graveyard_rec = {
        "died_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "id": victim["id"],
        "name": victim["name"],
        "generation": victim["generation"],
        "reason": reason,
        "final_equity": victim["portfolio"]["last_equity"],
        "max_dd_pct": victim["portfolio"]["max_dd_pct"],
        "fitness": calc_fitness(victim["portfolio"]),
        "dna": victim["dna"],
    }
    state.setdefault("graveyard", []).append(graveyard_rec)
    state["graveyard"] = state["graveyard"][-20:]
    state["species"][victim_idx] = new_species
    state["evolutions_count"] = state.get("evolutions_count", 0) + 1
    state["last_evolution_rebal"] = state.get("arena_rebalance_count", 0)

    ev_log = {
        "event": "evolution",
        "timestamp_utc": datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC"),
        "reason": reason,
        "eliminated": graveyard_rec,
        "autopsy": autopsy,
        "candidates_tested": len(tested_all),
        "winner": {
            "name": new_species["name"],
            "dna": new_species["dna"],
            "hypothesis": best_cand["hypothesis"],
            "entry_bt": best_cand["backtest"],
        },
        "cost_usd": round(total_cost, 6),
    }
    with open(EVOLUTION_LOG, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(ev_log, ensure_ascii=False) + "\n")

    return {
        "evolved": True,
        "eliminated": victim["name"],
        "born": new_species["name"],
        "autopsy": autopsy,
        "entry_bt": best_cand["backtest"],
        "cost_usd": total_cost,
    }


# ==============================================================================
# GESTIONE STATO & COMANDI CLI
# ==============================================================================
def load_state() -> dict:
    if not STATE_FILE.exists():
        raise FileNotFoundError("Stato Arena non trovato. Inizializza con: python jungle_arena.py --init --rebalance")
    with open(STATE_FILE, "r", encoding="utf-8") as fh:
        return json.load(fh)


def save_state(state: dict):
    with open(STATE_FILE, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)


def init_arena(capital: float = INITIAL_CAPITAL) -> dict:
    species = []
    for sp in INITIAL_SPECIES:
        item = dict(sp)
        item["born_utc"] = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
        item["portfolio"] = new_portfolio_dict(capital)
        species.append(item)

    state = {
        "initial_capital": capital,
        "arena_rebalance_count": 0,
        "last_rebalance_ts": 0,
        "last_evolution_rebal": 0,
        "evolutions_count": 0,
        "ai_spend_usd": 0.0,
        "crowned_king": "alpha_king",
        "last_regime": {},
        "last_apex_weights": {},
        "last_evolution_event": None,
        "species": species,
        "apex_meta": new_portfolio_dict(capital),
        "graveyard": [],
    }
    save_state(state)
    with open(HISTORY_FILE, "w", newline="", encoding="utf-8") as fh:
        csv.writer(fh).writerow([
            "timestamp_utc", "arena_rebal", "entity_id", "entity_name", "generation",
            "equity", "period_pnl_pct", "cum_pnl_pct", "max_dd_pct", "fitness",
            "funding_pnl", "fees_paid", "spread_cost", "turnover_pct", "regime", "longs", "shorts",
        ])
    print(f"🌴 Jungle Arena inizializzata con {len(species)} specie + Apex Meta ({capital:.2f} € ciascuno).")
    return state


def download_market_snapshot():
    print(f"🌴 [Arena] Scarico dati live 4H (~50g) + Funding + Book da OKX per {len(COINS)} coin...")
    tickers = fetch_tickers_swap()
    series_map = {}
    for coin in COINS:
        if coin not in tickers:
            continue
        inst = f"{coin}-USDT-SWAP"
        candles = fetch_candles_4h(inst, batches=3)
        funding = fetch_funding_history(inst, days_back=52)
        built = build_base_series(candles, funding)
        if built:
            series_map[coin] = built
        time.sleep(0.11)
    if "BTC" not in series_map or len(series_map) < 12:
        raise RuntimeError("Dati insufficienti da OKX per eseguire Jungle Arena.")
    btc_ts = [c[0] for c in series_map["BTC"]["candles"]]
    return tickers, series_map, btc_ts


def cmd_rebalance(force: bool = False, force_evolve: bool = False):
    state = load_state()
    now_ms = int(time.time() * 1000)

    if not force and not force_evolve and state["last_rebalance_ts"] > 0:
        elapsed_h = (now_ms - state["last_rebalance_ts"]) / 3_600_000
        if elapsed_h < REBAL_MIN_HOURS:
            print(f"⏭️  [Arena] Troppo presto: passate solo {elapsed_h:.1f}h (minimo {REBAL_MIN_HOURS:.0f}h).")
            return

    tickers, series_map, btc_ts = download_market_snapshot()
    telemetry = compute_market_telemetry(series_map, btc_ts)
    rss = fetch_macro_rss(limit=18)

    # 1. Controllo Selezione Naturale (prima del nuovo giro)
    ev_summary = None
    victim_idx = None
    ev_reason = ""

    if force_evolve:
        candidates = [(calc_fitness(sp["portfolio"]), i) for i, sp in enumerate(state["species"]) if not sp.get("protected")]
        if candidates:
            candidates.sort()
            victim_idx = candidates[0][1]
            ev_reason = "Evoluzione forzata manualmente (--evolve)"
    else:
        # Estinzione anticipata per collasso
        for i, sp in enumerate(state["species"]):
            if sp.get("protected"):
                continue
            p = sp["portfolio"]
            cum_pct = (p["last_equity"] / p["initial_capital"] - 1.0) * 100.0
            if p["rebalance_count"] >= EXTINCTION_MIN_REBALS:
                if p["max_dd_pct"] >= EXTINCTION_MAX_DD_PCT:
                    victim_idx = i
                    ev_reason = f"Estinzione per MaxDD critico ({p['max_dd_pct']:.2f}% >= {EXTINCTION_MAX_DD_PCT}%)"
                    break
                if cum_pct <= EXTINCTION_MIN_PNL_PCT:
                    victim_idx = i
                    ev_reason = f"Estinzione per perdita critica ({cum_pct:.2f}% <= {EXTINCTION_MIN_PNL_PCT}%)"
                    break

        # Selezione periodica ogni 15 ribilanciamenti (~30 giorni)
        if victim_idx is None and state["arena_rebalance_count"] >= EVOLVE_EVERY_REBALS:
            since_last = state["arena_rebalance_count"] - state.get("last_evolution_rebal", 0)
            if since_last >= EVOLVE_EVERY_REBALS:
                candidates = [(calc_fitness(sp["portfolio"]), i) for i, sp in enumerate(state["species"]) if not sp.get("protected")]
                candidates.sort()
                victim_idx = candidates[0][1]
                ev_reason = f"Selezione naturale periodica (ultimo posto dopo {since_last} cicli)"

    if victim_idx is not None:
        print(f"🧬 [Arena] SELEZIONE NATURALE ATTIVATA: {ev_reason}")
        ev_summary = run_evolution_round(state, victim_idx, ev_reason, telemetry, series_map, btc_ts)
        state["last_evolution_event"] = ev_summary
        if ev_summary.get("evolved"):
            print(f"   💀 Eliminata: {ev_summary['eliminated']} → 🐣 Nata: {ev_summary['born']} (BT 35g: {ev_summary['entry_bt']})")
    else:
        state["last_evolution_event"] = None

    if force_evolve and not force and state["last_rebalance_ts"] > 0:
        elapsed_h = (now_ms - state["last_rebalance_ts"]) / 3_600_000
        if elapsed_h < REBAL_MIN_HOURS:
            save_state(state)
            print("🧬 Evoluzione completata e salvata (ribilanciamento rimandato: < 44h).")
            return

    # 2. Cervello DeepSeek: Regime Analysis + Adattamento Specie
    print(f"🧠 [Arena] DeepSeek analizza regime ({telemetry['btc_14d_pct']:+.1f}% BTC 14g, disp {telemetry['cross_sectional_dispersion_14d']:.1f}%)...")
    regime_ai = run_deepseek_regime_brain(state, telemetry, rss)
    state["ai_spend_usd"] = round(state.get("ai_spend_usd", 0.0) + regime_ai["cost_usd"], 6)
    state["last_regime"] = {
        "regime": regime_ai["regime"],
        "confidence": regime_ai["confidence"],
        "macro_thesis": regime_ai["macro_thesis"],
        "risk_warning": regime_ai["risk_warning"],
        "model": regime_ai["model"],
        "cost_usd": regime_ai["cost_usd"],
        "error": regime_ai["error"],
    }

    # 3. Esecuzione di tutte le 5 specie sullo stesso snapshot
    tradable = set(tickers.keys())
    ref_win = btc_ts[-5:]
    last_ts = state["last_rebalance_ts"]
    ts_iso = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    next_arena_num = state["arena_rebalance_count"] + 1

    species_targets = {}
    csv_rows = []
    report_lines = []

    for sp in state["species"]:
        p = sp["portfolio"]
        longs, shorts, tw, n_act = compute_signal_for_dna(
            sp["dna"], series_map, ref_win, tradable, p["longs"], p["shorts"], lev=1.0
        )
        species_targets[sp["id"]] = tw
        res = execute_rebalance_on_portfolio(p, tw, longs, shorts, tickers, series_map, last_ts, now_ms)
        csv_rows.append([
            ts_iso, next_arena_num, sp["id"], sp["name"], sp["generation"],
            f"{res['equity']:.4f}", f"{res['period_pct']:.3f}", f"{res['cum_pct']:.3f}",
            f"{res['max_dd_pct']:.3f}", f"{res['fitness']:.3f}", f"{res['funding']:.4f}",
            f"{res['fees']:.4f}", f"{res['spread']:.4f}", f"{res['turnover_pct']:.2f}",
            regime_ai["regime"], "|".join(longs), "|".join(shorts),
        ])
        report_lines.append((res["fitness"], sp["name"], res))

    # 4. Esecuzione 6° portafoglio: Apex Meta-Portfolio (Fitness 65% + DeepSeek Regime 35%)
    apex_weights = compute_apex_weights(state, regime_ai["species_fit"])
    state["last_apex_weights"] = apex_weights

    blended_tw = {}
    for sid, w_sp in apex_weights.items():
        for coin, w_c in species_targets.get(sid, {}).items():
            blended_tw[coin] = blended_tw.get(coin, 0.0) + w_sp * w_c

    # Normalizza esposizione lorda di Apex Meta a 1.0x (esattamente comparabile alle singole specie)
    gross = sum(abs(v) for v in blended_tw.values())
    if gross > 1e-6:
        blended_tw = {c: (v / gross) for c, v in blended_tw.items() if abs(v / gross) >= 0.02}

    apex_longs = [c for c, v in sorted(blended_tw.items(), key=lambda x: x[1], reverse=True) if v > 0]
    apex_shorts = [c for c, v in sorted(blended_tw.items(), key=lambda x: x[1]) if v < 0]
    apex_res = execute_rebalance_on_portfolio(
        state["apex_meta"], blended_tw, apex_longs, apex_shorts, tickers, series_map, last_ts, now_ms
    )
    csv_rows.append([
        ts_iso, next_arena_num, "apex_meta", "Apex Meta (AI+Fitness)", 0,
        f"{apex_res['equity']:.4f}", f"{apex_res['period_pct']:.3f}", f"{apex_res['cum_pct']:.3f}",
        f"{apex_res['max_dd_pct']:.3f}", f"{apex_res['fitness']:.3f}", f"{apex_res['funding']:.4f}",
        f"{apex_res['fees']:.4f}", f"{apex_res['spread']:.4f}", f"{apex_res['turnover_pct']:.2f}",
        regime_ai["regime"], "|".join(apex_longs[:6]), "|".join(apex_shorts[:6]),
    ])

    # 5. Controllo Incoronazione del Re (solo dopo almeno 15 cicli live!)
    king_sp = next((s for s in state["species"] if s["id"] == state["crowned_king"]), state["species"][0])
    king_fit = calc_fitness(king_sp["portfolio"])
    for sp in state["species"]:
        p = sp["portfolio"]
        if sp["id"] != state["crowned_king"] and p["rebalance_count"] >= EVOLVE_EVERY_REBALS:
            sp_fit = calc_fitness(p)
            if sp_fit > king_fit + 2.0 and p["max_dd_pct"] <= king_sp["portfolio"]["max_dd_pct"] + 2.0:
                state["crowned_king"] = sp["id"]
                king_sp = sp
                king_fit = sp_fit

    state["arena_rebalance_count"] = next_arena_num
    state["last_rebalance_ts"] = now_ms
    save_state(state)

    with open(HISTORY_FILE, "a", newline="", encoding="utf-8") as fh:
        csv.writer(fh).writerows(csv_rows)

    # 6. Stampa Classifica Jungle Arena
    report_lines.sort(key=lambda x: x[0], reverse=True)
    print("=" * 106)
    print(
        f"🌴 JUNGLE ARENA #{next_arena_num} ({ts_iso} UTC) | Regime: {regime_ai['regime']} "
        f"({regime_ai['confidence']*100:.0f}%) | AI Cost: ${regime_ai['cost_usd']:.5f} (Tot ${state['ai_spend_usd']:.4f})"
    )
    if regime_ai["macro_thesis"]:
        print(f"   🧠 Tesi DeepSeek: {regime_ai['macro_thesis']}")
    if regime_ai["risk_warning"] and regime_ai["risk_warning"].lower() != "nessuno":
        print(f"   ⚠️  Risk Warning: {regime_ai['risk_warning']}")
    print("-" * 106)
    print(f"   {'POS':<4} {'SPECIE':<30} {'EQUITY':>9} {'CUM%':>8} {'PER%':>8} {'MAXDD':>7} {'TURN':>6} {'FITNESS':>8}")
    print("   " + "-" * 94)
    for rank, (fit, name, r) in enumerate(report_lines, 1):
        medal = "👑" if rank == 1 else f"#{rank}"
        print(
            f"   {medal:<4} {name:<30} {r['equity']:>8.2f}€ {r['cum_pct']:>+7.2f}% "
            f"{r['period_pct']:>+7.2f}% {r['max_dd_pct']:>6.2f}% {r['turnover_pct']:>5.1f}% {fit:>+8.2f}"
        )
    print("   " + "-" * 94)
    print(
        f"   🧬   {'Apex Meta (65% Fit + 35% AI)':<30} {apex_res['equity']:>8.2f}€ {apex_res['cum_pct']:>+7.2f}% "
        f"{apex_res['period_pct']:>+7.2f}% {apex_res['max_dd_pct']:>6.2f}% {apex_res['turnover_pct']:>5.1f}% {apex_res['fitness']:>+8.2f}"
    )
    w_str = ", ".join(f"{k}:{v*100:.0f}%" for k, v in apex_weights.items())
    print(f"   🎛️  Pesi Apex Meta: {w_str}")
    print("=" * 106)


def cmd_status():
    state = load_state()
    now_ms = int(time.time() * 1000)
    tickers = fetch_tickers_swap()
    hours_ago = (now_ms - state["last_rebalance_ts"]) / 3_600_000 if state["last_rebalance_ts"] else 0.0

    def live_eq(port):
        unreal = sum(
            pos["qty"] * (tickers[c]["mid"] - pos["entry_px"])
            for c, pos in port["positions"].items()
            if c in tickers
        )
        return port["wallet_balance"] + unreal

    print("=" * 98)
    print(
        f"🌴 JUNGLE ARENA STATUS | Rebal #{state['arena_rebalance_count']} ({hours_ago:.1f}h fa) | "
        f"Regime: {state.get('last_regime', {}).get('regime', '-')} | AI Spend: ${state.get('ai_spend_usd', 0.0):.4f}"
    )
    print("-" * 98)
    rows = []
    for sp in state["species"]:
        p = sp["portfolio"]
        eq = live_eq(p)
        cum = (eq / p["initial_capital"] - 1.0) * 100.0
        rows.append((calc_fitness(p), sp["name"], eq, cum, p["max_dd_pct"], sp["generation"]))
    rows.sort(reverse=True)
    for i, (fit, name, eq, cum, dd, gen) in enumerate(rows, 1):
        print(f"   #{i} {name:<30} | Live: {eq:>7.2f}€ ({cum:>+6.2f}%) | MaxDD: {dd:>5.2f}% | Fit: {fit:>+6.2f} | G{gen}")
    ap = state["apex_meta"]
    ap_eq = live_eq(ap)
    ap_cum = (ap_eq / ap["initial_capital"] - 1.0) * 100.0
    print("-" * 98)
    print(f"   🧬 {'Apex Meta (AI+Fitness)':<30} | Live: {ap_eq:>7.2f}€ ({ap_cum:>+6.2f}%) | MaxDD: {ap['max_dd_pct']:>5.2f}% | Fit: {calc_fitness(ap):>+6.2f}")
    print("=" * 98)


def main():
    parser = argparse.ArgumentParser(description="Jungle Arena: 5 Species + DeepSeek Regime Brain & Evolutionary Gate")
    parser.add_argument("--init", action="store_true", help="Inizializza una nuova Jungle Arena")
    parser.add_argument("--capital", type=float, default=INITIAL_CAPITAL, help="Capitale per specie (default 300)")
    parser.add_argument("--rebalance", action="store_true", help="Esegue il ribilanciamento dell'Arena")
    parser.add_argument("--force", action="store_true", help="Ignora il blocco delle 44h")
    parser.add_argument("--evolve", action="store_true", help="Forza un round evolutivo DeepSeek sulla specie peggiore")
    parser.add_argument("--status", action="store_true", help="Mostra la classifica live Mark-to-Market")
    args = parser.parse_args()

    if args.init:
        init_arena(args.capital)
    if args.rebalance or args.evolve:
        cmd_rebalance(force=args.force, force_evolve=args.evolve)
    elif args.status:
        cmd_status()
    elif not args.init:
        parser.print_help()


if __name__ == "__main__":
    main()