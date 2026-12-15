# test_xsec_v2_buffer.py — Test a 0€: Filtro Liquidità + Turnover Buffer + Signal Smoothing + EqualWeight
from bisect import bisect_right
import json
import math
from pathlib import Path
import statistics

ONE_BAR_MS = 4 * 3_600_000
DAY_MS = 86_400_000


def find_dataset() -> Path:
    here = Path(__file__).resolve().parent
    for cand in [
        here.parent / "dataset_4h_manip_2y_fullfund.json",
        here / "dataset_4h_manip_2y_fullfund.json",
    ]:
        if cand.exists():
            return cand
    raise FileNotFoundError("dataset_4h_manip_2y_fullfund.json non trovato.")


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


def build_features(candles, funding):
    n = len(candles)
    if n < 200:
        return None
    f_ts = [x[0] for x in funding]
    f_vals = [x[1] for x in funding]
    c_ts = [c[0] for c in candles]

    atr = calc_atr(candles, 14)
    closes = [c[4] for c in candles]
    vols = [c[5] for c in candles]
    ema42 = calc_ema(closes, 42)

    f24_series = [0.0] * n
    for i in range(n):
        bar_close = candles[i][0] + ONE_BAR_MS
        f24_series[i] = sum_funding_between(f_ts, f_vals, bar_close - DAY_MS, bar_close)

    feat_by_ts = {}
    for i in range(90, n):
        ts, o, h, l, c, vol = candles[i]
        a = atr[i]
        if a <= 0 or c <= 0:
            continue

        rng = h - l
        upper_wick = (h - max(o, c)) / rng if rng > 0 else 0.0
        vol_sma24 = sum(vols[i - 23 : i + 1]) / 24.0
        vol_ratio = vol / vol_sma24 if vol_sma24 > 0 else 1.0

        ret_84b = (c - closes[i - 84]) / closes[i - 84]
        rets = [(closes[k] - closes[k - 1]) / closes[k - 1] for k in range(i - 83, i + 1) if closes[k - 1] > 0]
        mean_r = sum(rets) / len(rets)
        vol_84 = max(math.sqrt(sum((x - mean_r) ** 2 for x in rets) / len(rets)), 0.005)

        f_24h = f24_series[i]
        f_eq8h = f_24h / 3.0
        win = f24_series[max(0, i - 59) : i + 1]
        fm = sum(win) / len(win)
        fs = math.sqrt(sum((x - fm) ** 2 for x in win) / len(win))
        f_z = (f_24h - fm) / fs if fs > 1e-6 else 0.0

        dist_ema42_atr = (c - ema42[i]) / a
        trap_score = (
            max(0.0, dist_ema42_atr - 2.0) * 0.35
            + max(0.0, f_z - 1.0) * 0.35
            + (0.60 if (upper_wick > 0.45 and vol_ratio > 1.8) else 0.0)
            + max(0.0, (f_eq8h * 100.0) - 0.025) * 8.0
        )

        feat_by_ts[ts] = {
            "o": o,
            "c": c,
            "vol_usd_24h": sum(vols[i - 5 : i + 1]),
            "ret_84b": ret_84b,
            "vol_84": vol_84,
            "f_24h": f_24h,
            "trap_score": trap_score,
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


def z_norm(arr):
    m = sum(arr) / len(arr)
    s = math.sqrt(sum((x - m) ** 2 for x in arr) / len(arr))
    return [(x - m) / s if s > 1e-9 else 0.0 for x in arr]


def precompute_raw_scores(series_map, master_ts, min_vol_24h: float):
    """Pre-calcola lo score cross-sectional #2 su ogni barra 4H chiusa (zero lookahead)."""
    coin_list = sorted(series_map.keys())
    raw_by_idx = {}
    for idx in range(90, len(master_ts)):
        ts = master_ts[idx]
        active = []
        for c in coin_list:
            f = series_map[c]["feat"].get(ts)
            if f and f["vol_usd_24h"] >= min_vol_24h:
                active.append((c, f))
        if len(active) < 8:
            continue
        zm = z_norm([f["ret_84b"] / f["vol_84"] for _, f in active])
        zf = z_norm([f["f_24h"] for _, f in active])
        zt = z_norm([f["trap_score"] for _, f in active])
        raw_by_idx[idx] = {c: (0.60 * zm[k] - 0.25 * zf[k] - 0.25 * zt[k]) for k, (c, _) in enumerate(active)}
    return raw_by_idx


def summarize(periods):
    # periods: [(exit_ts, net_pct, fund_pct, turnover_pct, min_abs_weight)]
    if not periods:
        return {"n": 0, "wr": 0.0, "pf": 0.0, "tot": 0.0, "comp": 0.0, "dd": 0.0, "turn": 0.0, "min_w": 0.0}
    periods = sorted(periods, key=lambda x: x[0])
    pnls = [x[1] for x in periods]
    turns = [x[3] for x in periods]
    min_ws = [x[4] for x in periods if x[4] > 0]

    wins = [p for p in pnls if p > 0]
    losses = [abs(p) for p in pnls if p <= 0]
    pf = (sum(wins) / sum(losses)) if losses else (5.0 if wins else 0.0)

    eq = peak = 1.0
    max_dd = 0.0
    for p in pnls:
        eq *= max(0.0, 1.0 + p / 100.0)
        peak = max(peak, eq)
        dd = (peak - eq) / peak * 100.0 if peak > 0 else 100.0
        max_dd = max(max_dd, dd)

    return {
        "n": len(pnls),
        "wr": len(wins) / len(pnls) * 100.0,
        "pf": pf,
        "tot": sum(pnls),
        "comp": (eq - 1.0) * 100.0,
        "dd": max_dd,
        "turn": sum(turns) / len(turns),
        "min_w": min(min_ws) if min_ws else 0.0,
    }


def simulate_config(
    series_map,
    master_ts,
    raw_by_idx,
    split_ab,
    split_blind,
    rebal_bars=12,
    offset=0,
    top_k=4,
    keep_k=4,
    smooth_bars=1,
    equal_weight=False,
    oneway_cost=0.0006,
):
    coin_list = sorted(series_map.keys())
    fa, fb, bl = [], [], []
    prev_w = {c: 0.0 for c in coin_list}
    prev_longs, prev_shorts = set(), set()

    start_idx = 96 + (offset % rebal_bars)
    for idx in range(start_idx, len(master_ts) - rebal_bars - 2, rebal_bars):
        sig_ts = master_ts[idx]
        entry_ts = master_ts[idx + 1]
        exit_ts = master_ts[idx + 1 + rebal_bars]

        cur_scores = raw_by_idx.get(idx)
        if not cur_scores:
            continue

        ranked_desc = []
        for c in cur_scores:
            fm = series_map[c]["feat"]
            if sig_ts not in fm or entry_ts not in fm:
                continue
            hist = []
            for lag in range(smooth_bars):
                rd = raw_by_idx.get(idx - lag)
                if rd and c in rd:
                    hist.append(rd[c])
            sc = sum(hist) / len(hist)
            ranked_desc.append((sc, c, fm[sig_ts]["vol_84"]))

        if len(ranked_desc) < top_k * 2 + 2:
            continue

        ranked_desc.sort(key=lambda x: x[0], reverse=True)
        n_act = len(ranked_desc)
        rank_pos = {c: pos for pos, (_, c, _) in enumerate(ranked_desc)}
        by_coin = {c: (sc, c, v) for sc, c, v in ranked_desc}

        # Selezione LONG con isteresi (keep_k)
        kept_l = [by_coin[c] for c in prev_longs if c in rank_pos and rank_pos[c] < keep_k]
        kept_l.sort(key=lambda x: rank_pos[x[1]])
        longs = kept_l[:top_k]
        l_set = {c for _, c, _ in longs}
        for item in ranked_desc:
            if len(longs) >= top_k:
                break
            if item[1] not in l_set:
                longs.append(item)
                l_set.add(item[1])

        # Selezione SHORT con isteresi (bottom keep_k)
        kept_s = [
            by_coin[c]
            for c in prev_shorts
            if c in rank_pos and c not in l_set and rank_pos[c] >= (n_act - keep_k)
        ]
        kept_s.sort(key=lambda x: rank_pos[x[1]], reverse=True)
        shorts = kept_s[:top_k]
        s_set = {c for _, c, _ in shorts}
        for item in reversed(ranked_desc):
            if len(shorts) >= top_k:
                break
            if item[1] not in l_set and item[1] not in s_set:
                shorts.append(item)
                s_set.add(item[1])

        new_w = {c: 0.0 for c in coin_list}
        if equal_weight:
            w = 0.50 / top_k
            for _, c, _ in longs:
                new_w[c] = w
            for _, c, _ in shorts:
                new_w[c] = -w
        else:
            inv_l = [1.0 / v for _, _, v in longs]
            sl = sum(inv_l)
            for (_, c, _), iv in zip(longs, inv_l):
                new_w[c] = 0.50 * (iv / sl)
            inv_s = [1.0 / v for _, _, v in shorts]
            ss = sum(inv_s)
            for (_, c, _), iv in zip(shorts, inv_s):
                new_w[c] = -0.50 * (iv / ss)

        active_ws = [abs(w) for w in new_w.values() if w != 0.0]
        min_abs_w = min(active_ws) if active_ws else 0.0

        turnover = sum(abs(new_w[c] - prev_w[c]) for c in coin_list)
        cost = turnover * oneway_cost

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
        item = (exit_ts, net_pct, gross_fund * 100.0, turnover * 100.0, min_abs_w)
        if entry_ts < split_ab:
            fa.append(item)
        elif entry_ts < split_blind:
            fb.append(item)
        else:
            bl.append(item)

        prev_w = new_w
        prev_longs, prev_shorts = l_set, s_set

    return summarize(fa), summarize(fb), summarize(bl), summarize(fa + fb + bl)


def main():
    ds_path = find_dataset()
    raw = json.load(open(ds_path, "r", encoding="utf-8"))
    series_map = {}
    for coin, cdata in raw["coins"].items():
        built = build_features(cdata["candles"], cdata["funding"])
        if built:
            series_map[coin] = built

    master_ts = [c[0] for c in series_map["BTC"]["candles"]]
    split_ab = master_ts[int(len(master_ts) * 0.35)]
    split_blind = master_ts[int(len(master_ts) * 0.70)]

    score_cache = {}
    for mv in (0.0, 20_000_000.0, 30_000_000.0):
        score_cache[mv] = precompute_raw_scores(series_map, master_ts, mv)

    # (label, rebal_bars, top_k, keep_k, smooth_bars, min_vol_24h, equal_weight)
    configs = [
        ("0. Baseline: 2g T5 NoBuf NoLiq VolPar",    12, 5, 5, 1, 0.0,          False),
        ("1. Liq>20M T4 NoBuf VolPar (vecchia G)",   12, 4, 4, 1, 20_000_000.0, False),
        ("2. Liq>20M T4 Keep7 VolPar",               12, 4, 7, 1, 20_000_000.0, False),
        ("3. Liq>20M T4 Keep8 Sm3(12h) VolPar",      12, 4, 8, 3, 20_000_000.0, False),
        ("4. Liq>20M T4 Keep7 EqualWeight",          12, 4, 7, 1, 20_000_000.0, True),
        ("5. Liq>20M T4 Keep8 Sm3(12h) EqualW",      12, 4, 8, 3, 20_000_000.0, True),
        ("6. Liq>20M T5 Keep9 Sm3(12h) EqualW",      12, 5, 9, 3, 20_000_000.0, True),
        ("7. Liq>30M T4 Keep7 Sm3(12h) EqualW",      12, 4, 7, 3, 30_000_000.0, True),
        ("8. Rebal 3g Liq>20M T4 Keep7 Sm3 EqualW",  18, 4, 7, 3, 20_000_000.0, True),
        ("9. Rebal 3g Liq>20M T4 Keep8 Sm3 VolPar",  18, 4, 8, 3, 20_000_000.0, False),
    ]

    print("=" * 134)
    print(f"🔧 XSec V2: LIQUIDITÀ + TURNOVER BUFFER + SMOOTHING (Media su TUTTI gli offset possibili | Costo 0.12% A/R)")
    print("=" * 134)
    print(
        f"{'CONFIGURAZIONE':<41} | {'All3+':>6} {'FoldA%':>7} {'FoldB%':>7} {'Blind%':>7} {'BldPF':>6} "
        f"{'2Y%':>7} {'DD%':>5} {'Turn%':>6} {'2Y@x2C':>7} {'MinCap12€':>9}"
    )
    print("-" * 134)

    best_train_cfg = None
    best_train_score = -999.0
    best_details = None

    for cfg in configs:
        label, rb_bars, tk, kk, sm, mvol, eqw = cfg
        rdict = score_cache[mvol]

        fas, fbs, bls, blpfs, tots, dds, turns, mws, tots_2x = [], [], [], [], [], [], [], [], []
        all3 = 0
        offset_rows = []

        for off in range(rb_bars):
            ra, rb, bl, tot = simulate_config(series_map, master_ts, rdict, split_ab, split_blind, rb_bars, off, tk, kk, sm, eqw, 0.0006)
            _, _, _, tot2 = simulate_config(series_map, master_ts, rdict, split_ab, split_blind, rb_bars, off, tk, kk, sm, eqw, 0.0012)
            fas.append(ra["tot"])
            fbs.append(rb["tot"])
            bls.append(bl["tot"])
            blpfs.append(bl["pf"])
            tots.append(tot["tot"])
            dds.append(tot["dd"])
            turns.append(tot["turn"])
            mws.append(tot["min_w"])
            tots_2x.append(tot2["tot"])
            if ra["tot"] > 0 and rb["tot"] > 0 and bl["tot"] > 0:
                all3 += 1
            offset_rows.append((off, ra, rb, bl, tot))

        mean_fa = statistics.mean(fas)
        mean_fb = statistics.mean(fbs)
        mean_bl = statistics.mean(bls)
        mean_blpf = statistics.mean(blpfs)
        mean_tot = statistics.mean(tots)
        mean_dd = statistics.mean(dds)
        mean_turn = statistics.mean(turns)
        mean_2xc = statistics.mean(tots_2x)
        mean_mw = statistics.mean(mws)
        min_cap_12 = (12.0 / mean_mw) if mean_mw > 0 else 9999.0

        print(
            f"{label:<41} | {all3:>2}/{rb_bars:<3} {mean_fa:>+6.1f}% {mean_fb:>+6.1f}% {mean_bl:>+6.1f}% "
            f"{mean_blpf:>6.2f} {mean_tot:>+6.1f}% {mean_dd:>4.1f}% {mean_turn:>5.1f}% {mean_2xc:>+6.1f}% {min_cap_12:>8.0f}€"
        )

        # Seleziona la migliore SOLO guardando il Train (Fold A + Fold B + stabilità), senza sbirciare il Blind
        train_score = min(mean_fa, mean_fb) * 1.5 + (mean_fa + mean_fb) * 0.5 - mean_dd * 0.4
        if train_score > best_train_score:
            best_train_score = train_score
            best_train_cfg = cfg
            best_details = offset_rows

    print("\n" + "=" * 112)
    print(f"🏆 DETTAGLIO OFFSET DELLA MIGLIORE SCELTA SU TRAIN: {best_train_cfg[0]}")
    print("=" * 112)
    for off, ra, rb, bl, tot in best_details:
        ok = "✅" if (ra["tot"] > 0 and rb["tot"] > 0 and bl["tot"] > 0) else "  "
        print(
            f"   {ok} Offset {off:>2} ({off*4:>2}h) | FoldA: {ra['tot']:>+6.1f}% (PF {ra['pf']:.2f}) | "
            f"FoldB: {rb['tot']:>+6.1f}% (PF {rb['pf']:.2f}) | Blind: {bl['tot']:>+6.1f}% (PF {bl['pf']:.2f}) | "
            f"2Y: {tot['tot']:>+6.1f}% | DD: {tot['dd']:>4.1f}% | Turn: {tot['turn']:>4.1f}%"
        )


if __name__ == "__main__":
    main()