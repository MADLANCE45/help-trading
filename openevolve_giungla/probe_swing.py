# probe_swing.py — Radiografia a 0€ (SOLO 70% Train, Blind 30% non toccato)
import initial_program as init
from evaluator import get_aligned_series, simulate_range

data = get_aligned_series()
split_ts = data["split_ts"]
mid_ts = data["mid_train_ts"]

print(f"Analisi SOLO su TRAIN (42 giorni: FOLD_A 21g + FOLD_B 21g) | Blind 30% intatto\n")
print(
    f"{'TEST':<42} | {'N':>3} | {'WR%':>5} | {'AvgW%':>6} | {'AvgL%':>6} | "
    f"{'PF':>5} | {'Tot%':>7} | {'DD%':>5} | {'FoldA%':>7} | {'FoldB%':>7}"
)
print("-" * 124)


def run_test(name, enter_fn, exit_fn):
    r = simulate_range(enter_fn, exit_fn, 0, split_ts)
    ra = simulate_range(enter_fn, exit_fn, 0, mid_ts)
    rb = simulate_range(enter_fn, exit_fn, mid_ts, split_ts)

    wins = [x[2] for x in r["details"] if x[2] > 0]
    losses = [x[2] for x in r["details"] if x[2] <= 0]
    avg_w = (sum(wins) / len(wins)) if wins else 0.0
    avg_l = (sum(losses) / len(losses)) if losses else 0.0

    print(
        f"{name:<42} | {r['trades']:>3} | {r['win_rate']:>5.1f} | {avg_w:>+6.2f} | {avg_l:>+6.2f} | "
        f"{r['profit_factor']:>5.2f} | {r['total_pnl_pct']:>+7.2f} | {r['max_dd_pct']:>5.1f} | "
        f"{ra['total_pnl_pct']:>+7.2f} | {rb['total_pnl_pct']:>+7.2f}"
    )


# Helper: uscite pulite (zero trailing intrabar buggato)
def exit_pure_sltp(state, bar, f, side):
    return False  # Esce solo su SL, TP o timeout 32 bar (8h)


def exit_clean_trail(state, bar, f, side):
    # Trailing basato solo su chiusura (non su stoppino), attivo solo oltre +1.2%
    pnl = bar["pnl"]
    if state["prevPnl"] >= 1.20 and pnl <= state["prevPnl"] - 0.50:
        return True
    if bar["barsHeld"] >= 20 and pnl < 0.15:
        return True
    return False


# 1. Baseline attuale (tutto)
run_test("1. Baseline attuale (6 coin)", init.should_enter, init.should_exit)

# 2. Baseline ma SENZA il trailing intrabar (solo SL/TP + 8h)
run_test("2. Baseline + uscita pura SL/TP (6 coin)", init.should_enter, exit_pure_sltp)

# 3. Baseline solo ALT (SOL, DOGE, XRP, SUI)
def enter_alt_only(f, meta):
    if f["coin"] in ("BTC", "ETH"):
        return 0
    return init.should_enter(f, meta)

run_test("3. Baseline solo ALT (uscita attuale)", enter_alt_only, init.should_exit)
run_test("4. Baseline solo ALT (uscita pura SL/TP)", enter_alt_only, exit_pure_sltp)
run_test("5. Baseline solo ALT (trail pulito)", enter_alt_only, exit_clean_trail)


# 6. Solo Setup 1 (Breakout + OI + Taker)
def enter_only_breakout(f, meta):
    atr = f["atr14Pct"]
    if atr < 0.25:
        return 0
    sl = max(0.55, min(2.8, atr * 2.2))
    tp = max(1.10, min(5.5, atr * 4.2))
    if f["emaTrendAtr"] > 0.4 and f["ret4bPct"] > atr * 1.2 and f["oiChange4hPct"] > 0.6 and f["takerBuyRatio1h"] > 0.56 and f["volRatio20"] > 1.4 and f["rsi14"] < 74:
        return (1, sl, tp)
    if f["emaTrendAtr"] < -0.4 and f["ret4bPct"] < -atr * 1.2 and f["oiChange4hPct"] > 0.6 and f["takerBuyRatio1h"] < 0.44 and f["volRatio20"] > 1.4 and f["rsi14"] > 26:
        return (-1, sl, tp)
    return 0

run_test("6. Solo Setup1 Breakout+OI (6 coin)", enter_only_breakout, exit_pure_sltp)


# 7. Solo Setup 2 (Funding Squeeze)
def enter_only_squeeze(f, meta):
    atr = f["atr14Pct"]
    if atr < 0.25:
        return 0
    sl = max(0.55, min(2.8, atr * 2.0))
    tp = max(1.10, min(5.5, atr * 4.5))
    if f["fundingZ"] <= -1.6 and f["takerBuyRatio1h"] > 0.57 and f["ret1bPct"] > 0.15:
        return (1, sl, tp)
    if f["fundingZ"] >= 1.6 and f["takerBuyRatio1h"] < 0.43 and f["ret1bPct"] < -0.15:
        return (-1, sl, tp)
    return 0

run_test("7. Solo Setup2 Funding Squeeze (6 coin)", enter_only_squeeze, exit_pure_sltp)


# 8. Meccanica alternativa A: Mean Reversion / Fade su eccesso Z-Score + Wick
def enter_fade_z(f, meta):
    atr = f["atr14Pct"]
    if atr < 0.30:
        return 0
    sl = max(0.60, min(2.5, atr * 2.0))
    tp = max(1.00, min(4.5, atr * 3.2))
    if f["zScore20"] <= -2.2 and f["lowerWickRatio"] >= 0.35 and f["rsi14"] < 32:
        return (1, sl, tp)
    if f["zScore20"] >= 2.2 and f["upperWickRatio"] >= 0.35 and f["rsi14"] > 68:
        return (-1, sl, tp)
    return 0

run_test("8. Alt-A: MeanRev ZScore+Wick (6 coin)", enter_fade_z, exit_pure_sltp)


# 9. Meccanica alternativa B: Trend Pulling + Taker Flow (piu' trade)
def enter_trend_pullback(f, meta):
    atr = f["atr14Pct"]
    if atr < 0.30:
        return 0
    sl = max(0.65, min(2.8, atr * 2.0))
    tp = max(1.30, min(5.5, atr * 4.0))
    if f["emaTrendAtr"] > 0.6 and -1.2 <= f["distEma20Atr"] <= 0.2 and f["takerBuyRatio1h"] > 0.56 and f["bodyRatio"] > 0.3:
        return (1, sl, tp)
    if f["emaTrendAtr"] < -0.6 and -0.2 <= f["distEma20Atr"] <= 1.2 and f["takerBuyRatio1h"] < 0.44 and f["bodyRatio"] < -0.3:
        return (-1, sl, tp)
    return 0

run_test("9. Alt-B: Trend Pullback+Taker (6 coin)", enter_trend_pullback, exit_pure_sltp)


# 10. Meccanica alternativa C: Contrarian su OI Flush (liquidazioni appena avvenute)
def enter_oi_flush(f, meta):
    atr = f["atr14Pct"]
    if atr < 0.30:
        return 0
    sl = max(0.65, min(2.8, atr * 2.0))
    tp = max(1.30, min(5.5, atr * 4.0))
    # Prezzo crollato + OI crollato (long liquidati) -> rimbalzo
    if f["ret4bPct"] < -atr * 2.2 and f["oiChange4hPct"] < -1.5 and f["lowerWickRatio"] >= 0.25:
        return (1, sl, tp)
    # Prezzo esploso + OI crollato (short liquidati) -> rientro
    if f["ret4bPct"] > atr * 2.2 and f["oiChange4hPct"] < -1.5 and f["upperWickRatio"] >= 0.25:
        return (-1, sl, tp)
    return 0

run_test("10. Alt-C: OI Flush Reversal (6 coin)", enter_oi_flush, exit_pure_sltp)