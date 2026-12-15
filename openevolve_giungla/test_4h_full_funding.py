# test_4h_full_funding.py — Arricchisce dataset_4h_manip_2y.json con 2 ANNI INTERI di Funding (Binance + fallback Bybit)
# e valida le strategie Anti-Manipolazione su Fold A / Fold B / Blind Test (Zero Lookahead)
from bisect import bisect_right
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import time
import urllib.error
import urllib.parse
import urllib.request

BASE_DIR = Path(__file__).resolve().parent.parent
RAW_DATASET_PATH = BASE_DIR / "dataset_4h_manip_2y.json"
FULL_DATASET_PATH = BASE_DIR / "dataset_4h_manip_2y_fullfund.json"

HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}
ONE_BAR_MS = 4 * 3_600_000
DAY_MS = 86_400_000

ROUNDTRIP_COST = 0.0012   # 0.09% taker A/R + 0.03% slippage base
EXTRA_VOL_SLIP = 0.0004   # +0.04% extra su candele esplosive
ONEWAY_COST = 0.0006      # 0.06% per lato ribilanciamento
TRAIN_RATIO = 0.70

BINANCE_1000 = {"PEPE", "SHIB", "BONK", "FLOKI"}


def http_get_json(url: str, retries: int = 3):
    for attempt in range(retries):
        req = urllib.request.Request(url, headers=HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as e:
            if e.code in (400, 404, 451, 403):
                return {"_http_err": e.code}
            time.sleep(1.0 * (attempt + 1))
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            time.sleep(1.0 * (attempt + 1))
    return None


def fetch_binance_funding(coin: str, start_ms: int, end_ms: int):
    sym = f"1000{coin}USDT" if coin in BINANCE_1000 else f"{coin}USDT"
    by_ts = {}
    cur = start_ms
    for _ in range(10):
        qs = urllib.parse.urlencode({
            "symbol": sym,
            "startTime": str(cur),
            "endTime": str(end_ms),
            "limit": "1000",
        })
        data = http_get_json(f"https://fapi.binance.com/fapi/v1/fundingRate?{qs}")
        if not isinstance(data, list) or not data:
            break
        last_ts = cur
        for row in data:
            ft = int(row["fundingTime"])
            fr = float(row["fundingRate"])
            by_ts[ft] = fr
            if ft > last_ts:
                last_ts = ft
        if len(data) < 1000 or last_ts <= cur or last_ts >= end_ms:
            break
        cur = last_ts + 1
        time.sleep(0.08)
    return [[k, by_ts[k]] for k in sorted(by_ts.keys())]


def fetch_bybit_funding(coin: str, start_ms: int, end_ms: int):
    cands = []
    if coin in {"PEPE", "BONK", "FLOKI"}:
        cands.append(f"1000{coin}USDT")
    elif coin == "SHIB":
        cands.append("SHIB1000USDT")
    cands.append(f"{coin}USDT")

    for sym in cands:
        by_ts = {}
        cur_end = end_ms
        for _ in range(25):
            qs = urllib.parse.urlencode({
                "category": "linear",
                "symbol": sym,
                "startTime": str(start_ms),
                "endTime": str(cur_end),
                "limit": "200",
            })
            body = http_get_json(f"https://api.bybit.com/v5/market/funding/history?{qs}")
            if not isinstance(body, dict) or body.get("retCode") != 0:
                break
            rows = body.get("result", {}).get("list", [])
            if not rows:
                break
            oldest = cur_end
            for row in rows:
                ft = int(row["fundingRateTimestamp"])
                fr = float(row["fundingRate"])
                by_ts[ft] = fr
                if ft < oldest:
                    oldest = ft
            if len(rows) < 200 or oldest >= cur_end or oldest <= start_ms:
                break
            cur_end = oldest - 1
            time.sleep(0.08)
        if len(by_ts) > 500:
            return [[k, by_ts[k]] for k in sorted(by_ts.keys())]
    return []


def load_or_enrich():
    if FULL_DATASET_PATH.exists():
        print(f"📂 Carico dataset full-funding: {FULL_DATASET_PATH.name}")
        with open(FULL_DATASET_PATH, "r", encoding="utf-8") as fh:
            return json.load(fh)

    if not RAW_DATASET_PATH.exists():
        raise FileNotFoundError(f"Manca {RAW_DATASET_PATH}. Esegui prima test_4h_manipulation_alpha.py")

    with open(RAW_DATASET_PATH, "r", encoding="utf-8") as fh:
        raw = json.load(fh)

    print(f"📥 Arricchimento Funding 2 ANNI INTERI per {len(raw['coins'])} coin (Binance + fallback Bybit)...")
    for coin, cdata in raw["coins"].items():
        candles = cdata["candles"]
        start_ms = candles[0][0]
        end_ms = candles[-1][0] + ONE_BAR_MS
        t0 = time.time()

        fund = fetch_binance_funding(coin, start_ms, end_ms)
        src = "Binance"
        if len(fund) < 600:
            fb = fetch_bybit_funding(coin, start_ms, end_ms)
            if len(fb) > len(fund):
                fund = fb
                src = "Bybit"
        if len(fund) < len(cdata.get("funding", [])):
            fund = cdata["funding"]
            src = "OKX-old"

        cdata["funding"] = fund
        d0 = datetime.fromtimestamp(fund[0][0] / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if fund else "-"
        d1 = datetime.fromtimestamp(fund[-1][0] / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if fund else "-"
        print(f"  ✅ {coin:<5} [{src:<7}] ({time.time()-t0:4.1f}s) | {len(fund):>4} funding ({d0} -> {d1})")

    with open(FULL_DATASET_PATH, "w", encoding="utf-8") as fh:
        json.dump(raw, fh)
    print(f"💾 Salvato {FULL_DATASET_PATH.name}\n")
    return raw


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


def build_coin_features(candles, funding):
    n = len(candles)
    if n < 200:
        return None
    f_ts = [x[0] for x in funding]
    f_vals = [x[1] for x in funding]
    c_ts = [c[0] for c in candles]

    atr = calc_atr(candles, 14)
    closes = [c[4] for c in candles]
    vols = [c[5] for c in candles]
    ema12 = calc_ema(closes, 12)
    ema42 = calc_ema(closes, 42)

    feat_by_ts = {}
    for i in range(90, n):
        ts, o, h, l, c, vol = candles[i]
        bar_close_ts = ts + ONE_BAR_MS
        a = atr[i]
        if a <= 0 or c <= 0:
            continue

        rng = h - l
        upper_wick = (h - max(o, c)) / rng if rng > 0 else 0.0
        body_ratio = (c - o) / rng if rng > 0 else 0.0
        range_atr = rng / a

        vol_sma24 = sum(vols[i - 23 : i + 1]) / 24.0
        vol_ratio = vol / vol_sma24 if vol_sma24 > 0 else 1.0

        ret_6b = (c - closes[i - 6]) / closes[i - 6]     # 24h
        ret_18b = (c - closes[i - 18]) / closes[i - 18]  # 3g
        ret_84b = (c - closes[i - 84]) / closes[i - 84]  # 14g

        rets = [(closes[k] - closes[k - 1]) / closes[k - 1] for k in range(i - 83, i + 1) if closes[k - 1] > 0]
        mean_r = sum(rets) / len(rets)
        vol_84 = max(math.sqrt(sum((x - mean_r) ** 2 for x in rets) / len(rets)), 0.005)

        # Funding cumulato su finestre temporali ESATTE (confronto 1:1 tra coin 4h e 8h!)
        f_24h = sum_funding_between(f_ts, f_vals, bar_close_ts - DAY_MS, bar_close_ts)
        f_72h = sum_funding_between(f_ts, f_vals, bar_close_ts - 3 * DAY_MS, bar_close_ts)
        # Media giornaliera ultimi 14g per Z-score di funding
        f_14d_avg = sum_funding_between(f_ts, f_vals, bar_close_ts - 14 * DAY_MS, bar_close_ts) / 14.0
        f_excess = f_24h - f_14d_avg  # Picco di funding rispetto alla media 14g della stessa coin

        hi_18 = max(candles[k][2] for k in range(i - 18, i))
        dist_ema42_atr = (c - ema42[i]) / a

        # Indice Blow-Off / Retail Trap (f_24h espresso in % giornaliera: es. 0.09% = 0.03% x 3)
        f_24h_pct = f_24h * 100.0
        trap_score = (
            max(0.0, dist_ema42_atr - 2.0) * 0.35
            + max(0.0, (f_excess * 100.0) - 0.02) * 8.0
            + (0.60 if (upper_wick > 0.45 and vol_ratio > 1.8) else 0.0)
            + max(0.0, f_24h_pct - 0.06) * 5.0
        )

        feat_by_ts[ts] = {
            "i": i, "ts": ts, "o": o, "h": h, "l": l, "c": c,
            "atr": a, "ema12": ema12[i], "ema42": ema42[i],
            "upper_wick": upper_wick, "body_ratio": body_ratio,
            "range_atr": range_atr, "vol_ratio": vol_ratio,
            "ret_6b": ret_6b, "ret_18b": ret_18b, "ret_84b": ret_84b, "vol_84": vol_84,
            "f_24h": f_24h, "f_72h": f_72h, "f_excess": f_excess,
            "hi_18": hi_18, "dist_ema42_atr": dist_ema42_atr, "trap_score": trap_score,
        }

    return {"candles": candles, "c_ts": c_ts, "f_ts": f_ts, "f_vals": f_vals, "feat": feat_by_ts}


def get_price_at_or_before(sdata, target_ts):
    fm = sdata["feat"]
    if target_ts in fm:
        return fm[target_ts]["o"], target_ts
    pos = bisect_right(sdata["c_ts"], target_ts) - 1
    if pos >= 0:
        return sdata["candles"][pos][4], sdata["candles"][pos][0]
    return 0.0, target_ts


def summarize(trades):
    if not trades:
        return {"n": 0, "wr": 0.0, "pf": 0.0, "tot": 0.0, "dd": 0.0, "fund": 0.0}
    trades = sorted(trades, key=lambda x: x[0])
    pnls = [x[1] for x in trades]
    funds = [x[2] for x in trades]
    wins = [p for p in pnls if p > 0]
    losses = [abs(p) for p in pnls if p <= 0]
    pf = (sum(wins) / sum(losses)) if losses else (5.0 if wins else 0.0)
    eq = peak = dd = 0.0
    for p in pnls:
        eq += p
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return {
        "n": len(pnls), "wr": len(wins) / len(pnls) * 100.0,
        "pf": pf, "tot": sum(pnls), "dd": dd, "fund": sum(funds),
    }


def z_norm(arr):
    m = sum(arr) / len(arr)
    s = math.sqrt(sum((x - m) ** 2 for x in arr) / len(arr))
    return [(x - m) / s if s > 1e-9 else 0.0 for x in arr]


def run_xsec(series_map, master_ts, mid_ts, split_ts, mode="enhanced", rebal_bars=12, top_k=5,
             vol_parity=True, gross_lev=1.0):
    coin_list = sorted(series_map.keys())
    fa, fb, bl = [], [], []
    prev_w = {c: 0.0 for c in coin_list}

    for idx in range(95, len(master_ts) - rebal_bars - 2, rebal_bars):
        sig_ts = master_ts[idx]
        entry_ts = master_ts[idx + 1]
        exit_ts = master_ts[idx + 1 + rebal_bars]

        active = []
        for c in coin_list:
            fm = series_map[c]["feat"]
            if sig_ts in fm and entry_ts in fm:
                active.append((c, fm[sig_ts]))
        if len(active) < top_k * 2 + 2:
            continue

        zm14 = z_norm([f["ret_84b"] / f["vol_84"] for _, f in active])
        zm3  = z_norm([f["ret_18b"] / f["vol_84"] for _, f in active])
        zf24 = z_norm([f["f_24h"] for _, f in active])
        zf72 = z_norm([f["f_72h"] for _, f in active])
        ztrp = z_norm([f["trap_score"] for _, f in active])

        scored = []
        for k, (c, f) in enumerate(active):
            if mode == "base":
                sc = zm14[k]
            elif mode == "enhanced":
                sc = 0.60 * zm14[k] - 0.25 * zf24[k] - 0.25 * ztrp[k]
            elif mode == "multi_horizon":
                # Trend medio (14g) - rimbalzo/pump eccessivo di breve (3g) - Funding 72h - Trap
                sc = 0.50 * zm14[k] - 0.25 * zm3[k] - 0.30 * zf72[k] - 0.20 * ztrp[k]
            elif mode == "pure_carry":
                # Puro Carry (short alto funding 72h, long basso/negativo funding 72h)
                sc = -zf72[k]
            elif mode == "pure_trap":
                # Fade-the-Crowd: Funding 24h/72h + Blow-Off Trap
                sc = -0.55 * zf72[k] - 0.45 * ztrp[k]
            else:
                sc = zm14[k]
            scored.append((sc, c, f["vol_84"]))

        scored.sort(reverse=True)
        longs = scored[:top_k]
        shorts = scored[-top_k:]

        new_w = {c: 0.0 for c in coin_list}
        half_lev = 0.50 * gross_lev
        if vol_parity:
            inv_l = [1.0 / v for _, _, v in longs]
            sl = sum(inv_l)
            for (_, c, _), iv in zip(longs, inv_l):
                new_w[c] = half_lev * (iv / sl)
            inv_s = [1.0 / v for _, _, v in shorts]
            ss = sum(inv_s)
            for (_, c, _), iv in zip(shorts, inv_s):
                new_w[c] = -half_lev * (iv / ss)
        else:
            w = half_lev / top_k
            for _, c, _ in longs:
                new_w[c] = w
            for _, c, _ in shorts:
                new_w[c] = -w

        turnover = sum(abs(new_w[c] - prev_w[c]) for c in coin_list)
        cost = turnover * ONEWAY_COST

        gross_price = 0.0
        gross_fund = 0.0
        for c, w in new_w.items():
            if w == 0.0:
                continue
            p_in = series_map[c]["feat"][entry_ts]["o"]
            p_out, act_exit_ts = get_price_at_or_before(series_map[c], exit_ts)
            if p_in <= 0 or p_out <= 0:
                continue
            gross_price += w * ((p_out - p_in) / p_in)
            f_sum = sum_funding_between(series_map[c]["f_ts"], series_map[c]["f_vals"], entry_ts, act_exit_ts)
            gross_fund += (-w) * f_sum

        rec = (exit_ts, (gross_price + gross_fund - cost) * 100.0, gross_fund * 100.0)
        if entry_ts < mid_ts:
            fa.append(rec)
        elif entry_ts < split_ts:
            fb.append(rec)
        else:
            bl.append(rec)
        prev_w = new_w

    return summarize(fa), summarize(fb), summarize(bl)


def run_post_pump_trap_short(series_map, mid_ts, split_ts, min_pump_18b=0.14, min_f_24h=0.0006,
                             atr_sl=2.5, atr_tp=4.5, max_hold=24):
    """Event-Driven 4H: Short SOLO dopo conferma di scarico su altcoin pompate + funding 24h >= 0.06%."""
    fa, fb, bl = [], [], []
    btc_feat = series_map.get("BTC", {}).get("feat", {})

    for coin, sdata in series_map.items():
        if coin == "BTC":
            continue
        candles = sdata["candles"]
        feat = sdata["feat"]
        f_ts, f_vals = sdata["f_ts"], sdata["f_vals"]
        n = len(candles)

        i = 92
        while i < n - 2:
            ts = candles[i][0]
            f = feat.get(ts)
            pf = feat.get(candles[i - 1][0])
            if not f or not pf:
                i += 1
                continue
            if ts in btc_feat and btc_feat[ts]["ret_6b"] > 0.06:
                i += 1
                continue

            pumped = (f["ret_18b"] >= min_pump_18b) or (pf["ret_18b"] >= min_pump_18b) or (pf["dist_ema42_atr"] >= 3.0)
            crowded = (f["f_24h"] >= min_f_24h) or (f["f_excess"] >= 0.0004 and f["f_24h"] > 0.0003)

            blowoff = (
                f["h"] >= f["hi_18"] and f["upper_wick"] >= 0.45
                and f["body_ratio"] <= 0.15 and f["vol_ratio"] >= 1.8
            )
            confirm_break = (
                pf["h"] >= pf["hi_18"] and pf["vol_ratio"] >= 1.6
                and f["c"] < (pf["h"] + pf["l"]) * 0.5 and f["body_ratio"] < -0.25
            )

            if pumped and crowded and (blowoff or confirm_break):
                entry_bar = candles[i + 1]
                entry_ts, entry_px = entry_bar[0], entry_bar[1]
                if entry_px <= 0:
                    i += 1
                    continue

                a = f["atr"]
                swing_hi = max(f["h"], pf["h"])
                raw_sl_px = max(swing_hi + 0.35 * a, entry_px + atr_sl * a)
                sl_dist = min(max((raw_sl_px - entry_px) / entry_px, 0.03), 0.12)
                trail_sl = entry_px * (1.0 + sl_dist)
                tp_px = entry_px * (1.0 - min(0.30, atr_tp * a / entry_px))
                slip = ROUNDTRIP_COST + (EXTRA_VOL_SLIP if f["range_atr"] > 2.5 else 0.0)

                exit_j = min(n - 1, i + max_hold)
                exit_px = candles[exit_j][4]
                exit_ts = candles[exit_j][0] + ONE_BAR_MS
                for j in range(i + 1, min(n, i + max_hold + 1)):
                    jts, jo, jh, jl, jc, _ = candles[j]
                    if jh >= trail_sl:
                        exit_j, exit_px, exit_ts = j, trail_sl, jts + ONE_BAR_MS
                        break
                    if jl <= tp_px:
                        exit_j, exit_px, exit_ts = j, tp_px, jts + ONE_BAR_MS
                        break
                    if (entry_px - jc) > 1.5 * a:
                        trail_sl = min(trail_sl, jc + 2.0 * a)

                f_sum = sum_funding_between(f_ts, f_vals, entry_ts, exit_ts)
                fund_pct = (+1.0 * f_sum) * 100.0
                net_pct = ((entry_px - exit_px) / entry_px - slip) * 100.0 + fund_pct
                rec = (exit_ts, net_pct, fund_pct)
                if entry_ts < mid_ts:
                    fa.append(rec)
                elif entry_ts < split_ts:
                    fb.append(rec)
                else:
                    bl.append(rec)
                i = exit_j + 1
                continue
            i += 1

    return summarize(fa), summarize(fb), summarize(bl)


def main():
    raw = load_or_enrich()
    series_map = {}
    for coin, cdata in raw["coins"].items():
        built = build_coin_features(cdata["candles"], cdata["funding"])
        if built:
            series_map[coin] = built

    master_ts = [c[0] for c in series_map["BTC"]["candles"]]
    split_ts = master_ts[int(len(master_ts) * TRAIN_RATIO)]
    mid_ts = master_ts[int(len(master_ts) * TRAIN_RATIO * 0.5)]

    # Verifica copertura reale funding su Fold A, Fold B, Blind
    btc_fts = series_map["BTC"]["f_ts"]
    cov_a = sum(1 for t in btc_fts if t < mid_ts)
    cov_b = sum(1 for t in btc_fts if mid_ts <= t < split_ts)
    cov_bl = sum(1 for t in btc_fts if t >= split_ts)

    print("=" * 144)
    print(
        f"🔬 FULL-FUNDING 2 ANNI ({len(series_map)} COIN) | Copertura Funding BTC: "
        f"FoldA={cov_a} | FoldB={cov_b} | Blind={cov_bl}"
    )
    print("=" * 144)
    print(f"{'STRATEGIA':<39} | {'--- FOLD A (8.5m) ---':<31} | {'--- FOLD B (8.5m) ---':<31} | {'--- BLIND (7m MAI VISTI) ---':<34}")
    print(
        f"{'':<39} | {'N':>3} {'PF':>5} {'Tot%':>7} {'Fnd%':>5} {'DD%':>5} | "
        f"{'N':>3} {'PF':>5} {'Tot%':>7} {'Fnd%':>5} {'DD%':>5} | "
        f"{'N':>3} {'WR%':>4} {'PF':>5} {'Tot%':>7} {'Fnd%':>5} {'DD%':>5}"
    )
    print("-" * 144)

    tests = [
        ("1. XSec Base Mom14g (2g, T5, VolPar)",  lambda: run_xsec(series_map, master_ts, mid_ts, split_ts, "base", 12, 5, True, 1.0)),
        ("2. XSec Enhanced Mom+Carry-Trap 2g T5", lambda: run_xsec(series_map, master_ts, mid_ts, split_ts, "enhanced", 12, 5, True, 1.0)),
        ("3. XSec MultiHorizon 14g-3g-Carry-Trp", lambda: run_xsec(series_map, master_ts, mid_ts, split_ts, "multi_horizon", 12, 5, True, 1.0)),
        ("4. XSec MultiHorizon (3g, T5, 1x)",     lambda: run_xsec(series_map, master_ts, mid_ts, split_ts, "multi_horizon", 18, 5, True, 1.0)),
        ("5. XSec Pure Funding Carry 72h (2g)",   lambda: run_xsec(series_map, master_ts, mid_ts, split_ts, "pure_carry", 12, 5, True, 1.0)),
        ("6. XSec Pure Fade-the-Crowd (2g, T5)",  lambda: run_xsec(series_map, master_ts, mid_ts, split_ts, "pure_trap", 12, 5, True, 1.0)),
        ("7. XSec MultiHorizon 2g T5 (LEVA 2x)",  lambda: run_xsec(series_map, master_ts, mid_ts, split_ts, "multi_horizon", 12, 5, True, 2.0)),
        ("8. Event: Post-Pump Blow-Off SHORT 4H", lambda: run_post_pump_trap_short(series_map, mid_ts, split_ts)),
    ]

    for name, fn in tests:
        a, b, bl = fn()
        flag = " ✅" if (a["tot"] > 0 and b["tot"] > 0 and bl["tot"] > 0 and bl["pf"] >= 1.25) else ""
        print(
            f"{name:<39} | {a['n']:>3} {a['pf']:>5.2f} {a['tot']:>+7.1f} {a['fund']:>+5.1f} {a['dd']:>5.1f} | "
            f"{b['n']:>3} {b['pf']:>5.2f} {b['tot']:>+7.1f} {b['fund']:>+5.1f} {b['dd']:>5.1f} | "
            f"{bl['n']:>3} {bl['wr']:>4.0f} {bl['pf']:>5.2f} {bl['tot']:>+7.1f} {bl['fund']:>+5.1f} {bl['dd']:>5.1f}{flag}"
        )


if __name__ == "__main__":
    main()