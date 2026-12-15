# stress_test_xsec.py — Stress Test a 0€ su XSec Enhanced Mom+Carry-Trap (Offset, Costi, TopK, Leva)
from bisect import bisect_right
from datetime import datetime, timezone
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
    raise FileNotFoundError("dataset_4h_manip_2y_fullfund.json non trovato nella cartella corrente o padre.")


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

    # Pre-calcolo serie funding cumulato 24h ad ogni candela chiusa (uniforma coin 4h e 8h)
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
        win = f24_series[max(0, i - 59) : i + 1]  # ultimi 10 giorni (60 barre da 4H)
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


def summarize(periods, leverage=1.0):
    # periods: [(exit_ts, net_pct_1x, fund_pct_1x, min_abs_weight)]
    if not periods:
        return {"n": 0, "wr": 0.0, "pf": 0.0, "tot": 0.0, "comp": 0.0, "dd": 0.0, "fund": 0.0, "min_w": 0.0}
    periods = sorted(periods, key=lambda x: x[0])
    pnls = [x[1] * leverage for x in periods]
    funds = [x[2] * leverage for x in periods]
    min_ws = [x[3] for x in periods if x[3] > 0]

    wins = [p for p in pnls if p > 0]
    losses = [abs(p) for p in pnls if p <= 0]
    pf = (sum(wins) / sum(losses)) if losses else (5.0 if wins else 0.0)

    # Drawdown sull'equity composta reale
    eq = 1.0
    peak = 1.0
    max_dd = 0.0
    for p in pnls:
        eq *= max(0.0, 1.0 + p / 100.0)
        if eq > peak:
            peak = eq
        dd = (peak - eq) / peak * 100.0 if peak > 0 else 100.0
        if dd > max_dd:
            max_dd = dd

    return {
        "n": len(pnls),
        "wr": len(wins) / len(pnls) * 100.0,
        "pf": pf,
        "tot": sum(pnls),
        "comp": (eq - 1.0) * 100.0,
        "dd": max_dd,
        "fund": sum(funds),
        "min_w": min(min_ws) if min_ws else 0.0,
    }


def simulate_xsec(
    series_map,
    master_ts,
    split_ab,
    split_blind,
    rebal_bars=12,
    offset=0,
    top_k=5,
    oneway_cost=0.0006,
    min_vol_24h=0.0,
    leverage=1.0,
):
    coin_list = sorted(series_map.keys())
    fa, fb, bl = [], [], []
    prev_w = {c: 0.0 for c in coin_list}

    start_idx = 96 + (offset % rebal_bars)
    for idx in range(start_idx, len(master_ts) - rebal_bars - 2, rebal_bars):
        sig_ts = master_ts[idx]
        entry_ts = master_ts[idx + 1]
        exit_ts = master_ts[idx + 1 + rebal_bars]

        active = []
        for c in coin_list:
            fm = series_map[c]["feat"]
            if sig_ts in fm and entry_ts in fm:
                f = fm[sig_ts]
                if f["vol_usd_24h"] >= min_vol_24h:
                    active.append((c, f))

        if len(active) < top_k * 2 + 2:
            continue

        zm = z_norm([f["ret_84b"] / f["vol_84"] for _, f in active])
        zf = z_norm([f["f_24h"] for _, f in active])
        zt = z_norm([f["trap_score"] for _, f in active])

        scored = []
        for k, (c, f) in enumerate(active):
            sc = 0.60 * zm[k] - 0.25 * zf[k] - 0.25 * zt[k]
            scored.append((sc, c, f["vol_84"]))
        scored.sort(reverse=True)

        longs = scored[:top_k]
        shorts = scored[-top_k:]

        new_w = {c: 0.0 for c in coin_list}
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
        item = (exit_ts, net_pct, gross_fund * 100.0, min_abs_w)
        if entry_ts < split_ab:
            fa.append(item)
        elif entry_ts < split_blind:
            fb.append(item)
        else:
            bl.append(item)
        prev_w = new_w

    return (
        summarize(fa, leverage),
        summarize(fb, leverage),
        summarize(bl, leverage),
        summarize(fa + fb + bl, leverage),
    )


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

    print("=" * 118)
    print(f"🧪 STRESS TEST #2 (XSec Enhanced Mom+Carry-Trap 2g) | Dataset: {ds_path.name} ({len(series_map)} coin)")
    print("=" * 118)

    # 1. Tutti i 12 offset di ribilanciamento
    print("\n1️⃣  INVARIABILITÀ ALL'OFFSET DI PARTENZA (tutti i 12 turni possibili su 48h, T5, costo 0.12% A/R):")
    off_pfs_tr, off_pfs_bl, off_tots = [], [], []
    positive_all_3 = 0
    for off in range(12):
        ra, rb, bl, tot = simulate_xsec(series_map, master_ts, split_ab, split_blind, 12, off, 5, 0.0006)
        tr_pf = (ra["pf"] + rb["pf"]) / 2.0
        off_pfs_tr.append(tr_pf)
        off_pfs_bl.append(bl["pf"])
        off_tots.append(tot["tot"])
        if ra["tot"] > 0 and rb["tot"] > 0 and bl["tot"] > 0:
            positive_all_3 += 1
        print(
            f"   Offset {off:>2} ({off*4:>2}h) | FoldA: {ra['tot']:>+6.1f}% (PF {ra['pf']:.2f}) | "
            f"FoldB: {rb['tot']:>+6.1f}% (PF {rb['pf']:.2f}) | Blind: {bl['tot']:>+6.1f}% (PF {bl['pf']:.2f}) | "
            f"2Y Tot: {tot['tot']:>+6.1f}%"
        )

    print(
        f"   👉 Riepilogo 12 Offset: {positive_all_3}/12 positivi in TUTTI e 3 i fold | "
        f"2Y Tot medio: {statistics.mean(off_tots):+.1f}% (min {min(off_tots):+.1f}%, max {max(off_tots):+.1f}%) | "
        f"Blind PF medio: {statistics.mean(off_pfs_bl):.2f}"
    )

    # 2. Costi, TopK (dimensione paniere) e Filtro Liquidità
    print("\n2️⃣  SENSIBILITÀ A COSTI, NUMERO POSIZIONI (TopK) E LIQUIDITÀ (media su tutti i 12 offset):")
    print(f"   {'CONFIGURAZIONE':<44} | {'FoldA%':>7} {'FoldB%':>7} {'Blind%':>7} {'BldPF':>6} {'2Y Tot%':>8} {'MaxDD%':>7} {'MinOrd(100€)':>12}")
    print("   " + "-" * 108)

    configs = [
        ("A. Standard T5 (10 pos) | Costo 0.12% A/R", 5, 0.0006, 0.0),
        ("B. Stress Costi x2 (0.24% A/R) | T5", 5, 0.0012, 0.0),
        ("C. Stress Costi x3 (0.36% A/R) | T5", 5, 0.0018, 0.0),
        ("D. Paniere Compatto T4 (8 pos) | 0.12% A/R", 4, 0.0006, 0.0),
        ("E. Paniere Piccolo T3 (6 pos) | 0.12% A/R", 3, 0.0006, 0.0),
        ("F. Paniere Piccolo T3 (6 pos) | 0.24% A/R", 3, 0.0012, 0.0),
        ("G. Solo Coin Liquide (>20M$/24h) | T4", 4, 0.0006, 20_000_000.0),
    ]

    for label, tk, owc, mvol in configs:
        fas, fbs, bls, blpfs, tots, dds, mws = [], [], [], [], [], [], []
        for off in range(12):
            ra, rb, bl, tot = simulate_xsec(series_map, master_ts, split_ab, split_blind, 12, off, tk, owc, mvol)
            fas.append(ra["tot"])
            fbs.append(rb["tot"])
            bls.append(bl["tot"])
            blpfs.append(bl["pf"])
            tots.append(tot["tot"])
            dds.append(tot["dd"])
            mws.append(tot["min_w"])
        min_eur_100 = statistics.mean(mws) * 100.0
        print(
            f"   {label:<44} | {statistics.mean(fas):>+6.1f}% {statistics.mean(fbs):>+6.1f}% "
            f"{statistics.mean(bls):>+6.1f}% {statistics.mean(blpfs):>6.2f} {statistics.mean(tots):>+7.1f}% "
            f"{statistics.mean(dds):>6.1f}% {min_eur_100:>10.2f}€"
        )

    # 3. Effetto Leva e Interesse Composto su 2 anni
    print("\n3️⃣  SIMULAZIONE LEVA E COMPOUNDING SU 2 ANNI (Paniere T3 vs T5, costo 0.12% A/R, media 12 offset):")
    for tk in (5, 3):
        for lev in (1.0, 1.5, 2.0):
            comps, dds, min_ords = [], [], []
            for off in range(12):
                _, _, _, tot = simulate_xsec(series_map, master_ts, split_ab, split_blind, 12, off, tk, 0.0006, 0.0, lev)
                comps.append(tot["comp"])
                dds.append(tot["dd"])
                min_ords.append(tot["min_w"] * 100.0 * lev)
            print(
                f"   Top {tk} ({tk*2:>2} pos) | Leva {lev:.1f}x -> Rend. Composto 2Y: {statistics.mean(comps):>+6.1f}% | "
                f"MaxDD Equity: {statistics.mean(dds):>5.1f}% | Ordine min su 100€: {statistics.mean(min_ords):>5.2f}€"
            )


if __name__ == "__main__":
    main()