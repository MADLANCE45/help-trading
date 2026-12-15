# test_4h_manipulation_alpha.py — Ricerca 4H Anti-Manipolazione / Retail-Trap (32 Coin + Funding Reale OKX)
# Zero Lookahead | Ingressi next-bar-open | SL prima di TP | Costi 0.12%-0.16% A/R | Funding 8H reale
from bisect import bisect_right
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import time
import urllib.error
import urllib.parse
import urllib.request

COINS = [
    # Major / Liquid Anchors
    "BTC", "ETH", "SOL", "XRP", "DOGE", "ADA", "AVAX", "LINK", "LTC", "BCH",
    # High-Beta / Meme / Narrative / Mid-Cap (dove si concentrano FOMO retail, funding estremi e blow-off)
    "PEPE", "SHIB", "WIF", "BONK", "FLOKI", "ORDI", "SUI", "NEAR", "ARB", "OP",
    "TIA", "SEI", "INJ", "APT", "WLD", "FIL", "LDO", "UNI", "TON", "JUP", "PYTH", "ONDO",
]

DAYS = 730
OUTPUT_PATH = Path(__file__).resolve().parent.parent / "dataset_4h_manip_2y.json"

BASE_URL = "https://www.okx.com"
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}

ONE_BAR_MS = 4 * 3_600_000
ROUNDTRIP_COST = 0.0012   # 0.09% taker A/R + 0.03% slippage base
EXTRA_VOL_SLIP = 0.0004   # +0.04% slippage extra su candele esplosive (range > 2.5 ATR)
ONEWAY_COST = 0.0006      # 0.06% per lato per ribilanciamento portafoglio
TRAIN_RATIO = 0.70


def fetch_json(endpoint: str, params: dict, retries: int = 4):
    url = f"{BASE_URL}{endpoint}?{urllib.parse.urlencode(params)}"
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


def fetch_candles_4h(inst_id: str, start_ms: int):
    by_ts = {}
    batch = fetch_json("/api/v5/market/candles", {"instId": inst_id, "bar": "4H", "limit": "100"})
    for row in batch:
        if len(row) >= 9 and row[8] == "1":
            ts = int(row[0])
            o, h, l, c = float(row[1]), float(row[2]), float(row[3]), float(row[4])
            vol_usd = float(row[7]) if float(row[7]) > 0 else float(row[6]) * c
            by_ts[ts] = [ts, o, h, l, c, round(vol_usd, 2)]

    oldest_ts = min(by_ts.keys()) if by_ts else int(time.time() * 1000)
    for _ in range(55):
        if oldest_ts <= start_ms:
            break
        time.sleep(0.11)
        batch = fetch_json(
            "/api/v5/market/history-candles",
            {"instId": inst_id, "bar": "4H", "limit": "100", "after": str(oldest_ts)},
        )
        if not batch:
            break
        bmin = oldest_ts
        for row in batch:
            if len(row) >= 9 and row[8] == "1":
                ts = int(row[0])
                bmin = min(bmin, ts)
                if ts >= start_ms:
                    o, h, l, c = float(row[1]), float(row[2]), float(row[3]), float(row[4])
                    vol_usd = float(row[7]) if float(row[7]) > 0 else float(row[6]) * c
                    by_ts[ts] = [ts, o, h, l, c, round(vol_usd, 2)]
        if bmin >= oldest_ts:
            break
        oldest_ts = bmin
    return [by_ts[k] for k in sorted(by_ts.keys())]


def fetch_funding_history(inst_id: str, start_ms: int):
    by_ts = {}
    after_ts = None
    for _ in range(30):
        params = {"instId": inst_id, "limit": "100"}
        if after_ts is not None:
            params["after"] = str(after_ts)
        batch = fetch_json("/api/v5/public/funding-rate-history", params)
        if not batch:
            break
        bmin = None
        for row in batch:
            ft = int(row["fundingTime"])
            rate_str = row.get("realizedRate") or row.get("fundingRate") or "0"
            rate = float(rate_str)
            if bmin is None or ft < bmin:
                bmin = ft
            if ft >= start_ms:
                by_ts[ft] = rate
        if bmin is None or bmin <= start_ms or (after_ts is not None and bmin >= after_ts):
            break
        after_ts = bmin
        time.sleep(0.11)
    return [[k, by_ts[k]] for k in sorted(by_ts.keys())]


def load_or_download():
    if OUTPUT_PATH.exists():
        print(f"📂 Carico dataset esistente: {OUTPUT_PATH.name}")
        with open(OUTPUT_PATH, "r", encoding="utf-8") as fh:
            return json.load(fh)

    start_ms = int((time.time() - DAYS * 86400) * 1000)
    dataset = {"interval": "4H", "days": DAYS, "coins": {}}
    print(f"📥 Download {DAYS}g (4H + Funding 8H) per {len(COINS)} coin OKX (~2-3 min)...")

    for coin in COINS:
        inst_id = f"{coin}-USDT-SWAP"
        t0 = time.time()
        candles = fetch_candles_4h(inst_id, start_ms)
        if len(candles) < 300:
            print(f"  ⚠️  {coin:<5} saltata ({len(candles)} barre)")
            continue
        funding = fetch_funding_history(inst_id, start_ms)
        dataset["coins"][coin] = {"candles": candles, "funding": funding}
        d0 = datetime.fromtimestamp(candles[0][0] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        d1 = datetime.fromtimestamp(candles[-1][0] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        print(f"  ✅ {coin:<5} ({time.time()-t0:4.1f}s) | {len(candles):>4} barre | {len(funding):>4} fund ({d0} -> {d1})")

    with open(OUTPUT_PATH, "w", encoding="utf-8") as fh:
        json.dump(dataset, fh)
    print(f"💾 Salvato {OUTPUT_PATH.name}\n")
    return dataset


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
    """Somma tutti i funding rate regolati in (start_ts_excl, end_ts_incl]."""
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
        lower_wick = (min(o, c) - l) / rng if rng > 0 else 0.0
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

        # Funding storico chiuso <= bar_close_ts (zero lookahead)
        fi = bisect_right(f_ts, bar_close_ts) - 1
        if fi >= 0:
            f_last = f_vals[fi]
            win_24 = f_vals[max(0, fi - 2) : fi + 1]
            f_24h = sum(win_24) / len(win_24)
            if fi >= 15:
                win = f_vals[max(0, fi - 29) : fi + 1]
                fm = sum(win) / len(win)
                fs = math.sqrt(sum((x - fm) ** 2 for x in win) / len(win))
                f_z = (f_last - fm) / fs if fs > 1e-6 else 0.0
            else:
                f_z = 0.0
        else:
            f_last = f_24h = f_z = 0.0

        hi_18 = max(candles[k][2] for k in range(i - 18, i))
        lo_18 = min(candles[k][3] for k in range(i - 18, i))
        hi_42 = max(candles[k][2] for k in range(i - 42, i))
        lo_42 = min(candles[k][3] for k in range(i - 42, i))

        dist_ema42_atr = (c - ema42[i]) / a

        # Indice composito di "Blow-Off / Retail Trap"
        trap_score = (
            max(0.0, dist_ema42_atr - 2.0) * 0.35
            + max(0.0, f_z - 1.0) * 0.35
            + (0.60 if (upper_wick > 0.45 and vol_ratio > 1.8) else 0.0)
            + max(0.0, (f_24h * 100.0) - 0.025) * 8.0
        )

        feat_by_ts[ts] = {
            "i": i, "ts": ts, "o": o, "h": h, "l": l, "c": c,
            "atr": a, "ema12": ema12[i], "ema42": ema42[i],
            "upper_wick": upper_wick, "lower_wick": lower_wick,
            "body_ratio": body_ratio, "range_atr": range_atr,
            "vol_ratio": vol_ratio, "ret_6b": ret_6b,
            "ret_18b": ret_18b, "ret_84b": ret_84b, "vol_84": vol_84,
            "f_last": f_last, "f_24h": f_24h, "f_z": f_z,
            "hi_18": hi_18, "lo_18": lo_18, "hi_42": hi_42, "lo_42": lo_42,
            "dist_ema42_atr": dist_ema42_atr, "trap_score": trap_score,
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
    # trades: [(exit_ts, net_pnl_pct, funding_pnl_pct)]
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
        "n": len(pnls),
        "wr": len(wins) / len(pnls) * 100.0,
        "pf": pf,
        "tot": sum(pnls),
        "dd": dd,
        "fund": sum(funds),
    }


def z_norm(arr):
    m = sum(arr) / len(arr)
    s = math.sqrt(sum((x - m) ** 2 for x in arr) / len(arr))
    return [(x - m) / s if s > 1e-9 else 0.0 for x in arr]


def run_xsec(series_map, master_ts, split_ts, mode="base", rebal_bars=18, top_k=4, vol_parity=True):
    """
    mode:
      - 'base':       XSec Momentum 14g puro (baseline con funding reale)
      - 'enhanced':   Momentum 14g + Carry (short funding alto) - Penalita' Retail Trap
      - 'pure_trap':  Solo Carry + Anti-Trap (fade puro del sovraffollamento retail)
      - 'asymmetric': Gamba LONG = Momentum pulito | Gamba SHORT = Top Retail Traps / Blow-Off (escluso BTC)
    """
    coin_list = sorted(series_map.keys())
    train_p, blind_p = [], []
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

        zm = z_norm([f["ret_84b"] / f["vol_84"] for _, f in active])
        zm3 = z_norm([f["ret_18b"] / f["vol_84"] for _, f in active])
        zf = z_norm([f["f_24h"] for _, f in active])
        zt = z_norm([f["trap_score"] for _, f in active])

        if mode == "asymmetric":
            short_cands = []
            for k, (c, f) in enumerate(active):
                if c == "BTC":
                    continue
                s_sc = 0.45 * zt[k] + 0.35 * zf[k] + 0.20 * zm3[k]
                short_cands.append((s_sc, c, f["vol_84"]))
            short_cands.sort(reverse=True)
            shorts = short_cands[:top_k]
            s_set = {c for _, c, _ in shorts}

            long_cands = []
            for k, (c, f) in enumerate(active):
                if c in s_set:
                    continue
                l_sc = 0.75 * zm[k] - 0.15 * zf[k] - 0.10 * zt[k]
                long_cands.append((l_sc, c, f["vol_84"]))
            long_cands.sort(reverse=True)
            longs = long_cands[:top_k]
        else:
            scored = []
            for k, (c, f) in enumerate(active):
                if mode == "base":
                    sc = zm[k]
                elif mode == "enhanced":
                    sc = 0.60 * zm[k] - 0.25 * zf[k] - 0.25 * zt[k]
                elif mode == "pure_trap":
                    sc = -0.55 * zf[k] - 0.45 * zt[k]
                else:
                    sc = zm[k]
                scored.append((sc, c, f["vol_84"]))
            scored.sort(reverse=True)
            longs = scored[:top_k]
            shorts = scored[-top_k:]

        new_w = {c: 0.0 for c in coin_list}
        if vol_parity:
            inv_l = [1.0 / v for _, _, v in longs]
            sl = sum(inv_l)
            for (_, c, _), iv in zip(longs, inv_l):
                new_w[c] = 0.50 * (iv / sl)
            inv_s = [1.0 / v for _, _, v in shorts]
            ss = sum(inv_s)
            for (_, c, _), iv in zip(shorts, inv_s):
                new_w[c] = -0.50 * (iv / ss)
        else:
            w = 0.50 / top_k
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

        net_pct = (gross_price + gross_fund - cost) * 100.0
        (train_p if entry_ts < split_ts else blind_p).append((exit_ts, net_pct, gross_fund * 100.0))
        prev_w = new_w

    return summarize(train_p), summarize(blind_p)


def run_post_pump_trap_short(series_map, split_ts, min_pump_18b=0.15, min_f_24h=0.00025,
                             atr_sl=2.5, atr_tp=4.5, max_hold=24):
    """Event-Driven 4H: Short SOLO dopo conferma di scarico su altcoin pompate + funding alto."""
    train_t, blind_t = [], []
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

            # Non shortare altcoin mentre BTC e' in breakout violento (+6% in 24h)
            if ts in btc_feat and btc_feat[ts]["ret_6b"] > 0.06:
                i += 1
                continue

            pumped = (f["ret_18b"] >= min_pump_18b) or (pf["ret_18b"] >= min_pump_18b) or (pf["dist_ema42_atr"] >= 3.0)
            crowded = (f["f_24h"] >= min_f_24h) or (f["f_z"] >= 1.5 and f["f_last"] > 0.0001)

            blowoff = (
                f["h"] >= f["hi_18"]
                and f["upper_wick"] >= 0.45
                and f["body_ratio"] <= 0.15
                and f["vol_ratio"] >= 1.8
            )
            confirm_break = (
                pf["h"] >= pf["hi_18"]
                and pf["vol_ratio"] >= 1.6
                and f["c"] < (pf["h"] + pf["l"]) * 0.5
                and f["body_ratio"] < -0.25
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
                (train_t if entry_ts < split_ts else blind_t).append((exit_ts, net_pct, fund_pct))
                i = exit_j + 1
                continue
            i += 1

    return summarize(train_t), summarize(blind_t)


def run_liquidity_sweep(series_map, split_ts, lookback=18, atr_sl=2.0, atr_tp=3.5, max_hold=18):
    """Event-Driven 4H: Caccia agli stop (fake breakout/breakdown + wick >= 50% + vol spike + funding opposto)."""
    train_t, blind_t = [], []

    for coin, sdata in series_map.items():
        candles = sdata["candles"]
        feat = sdata["feat"]
        f_ts, f_vals = sdata["f_ts"], sdata["f_vals"]
        n = len(candles)

        i = 92
        while i < n - 2:
            f = feat.get(candles[i][0])
            if not f:
                i += 1
                continue

            hi_ref = f["hi_18"] if lookback == 18 else f["hi_42"]
            lo_ref = f["lo_18"] if lookback == 18 else f["lo_42"]

            short_sweep = (
                f["h"] > hi_ref and f["c"] < hi_ref
                and f["upper_wick"] >= 0.50 and f["vol_ratio"] >= 1.8
                and f["f_last"] > 0.0001
            )
            long_sweep = (
                f["l"] < lo_ref and f["c"] > lo_ref
                and f["lower_wick"] >= 0.50 and f["vol_ratio"] >= 1.8
                and (f["f_last"] <= 0.00005 or f["f_z"] <= -1.0)
            )
            side = -1 if short_sweep else (1 if long_sweep else 0)
            if side != 0:
                entry_bar = candles[i + 1]
                entry_ts, entry_px = entry_bar[0], entry_bar[1]
                if entry_px <= 0:
                    i += 1
                    continue

                a = f["atr"]
                sl_px = max(f["h"] + 0.25 * a, entry_px + atr_sl * a) if side == -1 else min(f["l"] - 0.25 * a, entry_px - atr_sl * a)
                tp_px = entry_px - atr_tp * a if side == -1 else entry_px + atr_tp * a
                slip = ROUNDTRIP_COST + (EXTRA_VOL_SLIP if f["range_atr"] > 2.5 else 0.0)

                exit_j = min(n - 1, i + max_hold)
                exit_px = candles[exit_j][4]
                exit_ts = candles[exit_j][0] + ONE_BAR_MS
                for j in range(i + 1, min(n, i + max_hold + 1)):
                    jts, jo, jh, jl, jc, _ = candles[j]
                    if (jh >= sl_px) if side == -1 else (jl <= sl_px):
                        exit_j, exit_px, exit_ts = j, sl_px, jts + ONE_BAR_MS
                        break
                    if (jl <= tp_px) if side == -1 else (jh >= tp_px):
                        exit_j, exit_px, exit_ts = j, tp_px, jts + ONE_BAR_MS
                        break

                f_sum = sum_funding_between(f_ts, f_vals, entry_ts, exit_ts)
                fund_pct = (-side * f_sum) * 100.0
                net_pct = (((exit_px - entry_px) / entry_px) * side - slip) * 100.0 + fund_pct
                (train_t if entry_ts < split_ts else blind_t).append((exit_ts, net_pct, fund_pct))
                i = exit_j + 1
                continue
            i += 1

    return summarize(train_t), summarize(blind_t)


def main():
    raw = load_or_download()
    series_map = {}
    for coin, cdata in raw["coins"].items():
        built = build_coin_features(cdata["candles"], cdata["funding"])
        if built:
            series_map[coin] = built

    master_ts = [c[0] for c in series_map["BTC"]["candles"]]
    split_ts = master_ts[int(len(master_ts) * TRAIN_RATIO)]

    d0 = datetime.fromtimestamp(master_ts[0] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    ds = datetime.fromtimestamp(split_ts / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    d1 = datetime.fromtimestamp(master_ts[-1] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")

    print("=" * 134)
    print(
        f"🔬 BENCHMARK 4H ANTI-MANIPOLAZIONE ({len(series_map)} COIN + FUNDING 8H REALE) | "
        f"Train: {d0}->{ds} | Blind: {ds}->{d1}"
    )
    print("=" * 134)
    print(f"{'STRATEGIA':<42} | {'------- TRAIN (70%) -------':<42} | {'----- BLIND (30% MAI VISTO) -----':<42}")
    print(
        f"{'':<42} | {'N':>4} {'WR%':>5} {'PF':>5} {'Tot%':>7} {'Fund%':>6} {'DD%':>6} | "
        f"{'N':>4} {'WR%':>5} {'PF':>5} {'Tot%':>7} {'Fund%':>6} {'DD%':>6}"
    )
    print("-" * 134)

    tests = [
        ("1. XSec Base 14g/3g (Top4, EqW + Fund)",   lambda: run_xsec(series_map, master_ts, split_ts, "base", 18, 4, False)),
        ("2. XSec Base 14g/3g (Top4, VolParity)",    lambda: run_xsec(series_map, master_ts, split_ts, "base", 18, 4, True)),
        ("3. XSec Enhanced Mom+Carry-Trap (3g, T4)", lambda: run_xsec(series_map, master_ts, split_ts, "enhanced", 18, 4, True)),
        ("4. XSec Enhanced Mom+Carry-Trap (2g, T5)", lambda: run_xsec(series_map, master_ts, split_ts, "enhanced", 12, 5, True)),
        ("5. Asymmetric: Long Clean / Short Traps",  lambda: run_xsec(series_map, master_ts, split_ts, "asymmetric", 12, 4, True)),
        ("6. Pure Fade-the-Crowd Carry+Trap (2g)",   lambda: run_xsec(series_map, master_ts, split_ts, "pure_trap", 12, 4, True)),
        ("7. Event: Post-Pump Blow-Off SHORT 4H",    lambda: run_post_pump_trap_short(series_map, split_ts)),
        ("8. Event: Stop-Hunt Liquidity Sweep 4H",   lambda: run_liquidity_sweep(series_map, split_ts, 18)),
    ]

    for name, fn in tests:
        tr, bl = fn()
        flag = " ✅" if (bl["tot"] > 0 and bl["pf"] >= 1.25 and tr["pf"] >= 1.20) else ""
        print(
            f"{name:<42} | {tr['n']:>4} {tr['wr']:>5.1f} {tr['pf']:>5.2f} {tr['tot']:>+7.1f} {tr['fund']:>+6.1f} {tr['dd']:>6.1f} | "
            f"{bl['n']:>4} {bl['wr']:>5.1f} {bl['pf']:>5.2f} {bl['tot']:>+7.1f} {bl['fund']:>+6.1f} {bl['dd']:>6.1f}{flag}"
        )


if __name__ == "__main__":
    main()