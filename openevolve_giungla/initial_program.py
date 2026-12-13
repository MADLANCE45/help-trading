# initial_program.py — Strategia iniziale Swing 15m (OHLCV + Funding + OI + Taker Flow)

# EVOLVE-BLOCK-START
def should_enter(f: dict, meta: dict):
    """
    Restituisce (side, sl_pct, tp_pct) oppure 0 per saltare:
      side:   +1 (LONG), -1 (SHORT), 0 (SKIP)
      sl_pct: stop-loss intrabar in % (es. 1.1 = -1.1%)
      tp_pct: take-profit intrabar in % (es. 2.2 = +2.2%)

    Feature disponibili in f (calcolate solo su dati chiusi, zero lookahead):
      coin ("BTC"|"ETH"|"SOL"|"DOGE"|"XRP"|"SUI"), hourUtc (0..23), dayOfWeek (0..6),
      close, atr14Pct (ATR14 in % del prezzo), rangeAtr, bodyRatio (-1..1),
      upperWickRatio, lowerWickRatio,
      ret1bPct (15m), ret4bPct (1h), ret16bPct (4h), ret48bPct (12h), ret96bPct (24h),
      distEma20Atr, distEma50Atr, emaTrendAtr, rsi14 (0..100), zScore20,
      volRatio20 (vol 15m vs media 20 bar), volRatio4b (vol 1h vs media 24h),
      fundingPct (% per 8h, es. -0.02), fundingZ,
      oiChange1hPct, oiChange4hPct, oiChange24hPct,
      takerBuyRatio1h (0..1), takerBuyRatio4h (0..1)
    """
    atr = f["atr14Pct"]
    # Salta mercati troppo morti dove lo 0.11% di attrito pesa troppo
    if atr < 0.25:
        return 0

    sl = max(0.55, min(2.8, atr * 2.2))
    tp = max(1.10, min(5.5, atr * 4.2))

    # 1. Breakout con espansione di Open Interest + flusso Taker aggressivo
    if (
        f["emaTrendAtr"] > 0.4
        and f["ret4bPct"] > atr * 1.2
        and f["oiChange4hPct"] > 0.6
        and f["takerBuyRatio1h"] > 0.56
        and f["volRatio20"] > 1.4
        and f["rsi14"] < 74
    ):
        return (1, sl, tp)

    if (
        f["emaTrendAtr"] < -0.4
        and f["ret4bPct"] < -atr * 1.2
        and f["oiChange4hPct"] > 0.6
        and f["takerBuyRatio1h"] < 0.44
        and f["volRatio20"] > 1.4
        and f["rsi14"] > 26
    ):
        return (-1, sl, tp)

    # 2. Short / Long Squeeze su Funding estremo + inversione di flusso Taker
    if f["fundingZ"] <= -1.6 and f["takerBuyRatio1h"] > 0.57 and f["ret1bPct"] > 0.15:
        return (1, sl * 0.9, tp * 1.1)

    if f["fundingZ"] >= 1.6 and f["takerBuyRatio1h"] < 0.43 and f["ret1bPct"] < -0.15:
        return (-1, sl * 0.9, tp * 1.1)

    return 0


def should_exit(state: dict, bar: dict, f: dict, side: int) -> bool:
    """
    Chiamata alla chiusura di ogni barra 15m se non sono già scattati SL o TP intrabar.
    state: barsHeld, peakPnl, minPnl, prevPnl, slPct, tpPct
    bar:   barsHeld, pnl (% netto dopo fee+slippage), close, atr14Pct,
           oiChange1hPct, takerBuyRatio1h, fundingPct
    """
    pnl = bar["pnl"]
    held = bar["barsHeld"]

    # Trailing stop dinamico dopo +0.9% netto
    if state["peakPnl"] >= 0.90 and pnl <= state["peakPnl"] * 0.55:
        return True

    # Chiusura anticipata se il flusso Taker gira nettamente contro dopo almeno 3 barre (45m)
    if held >= 3:
        if side == 1 and bar["takerBuyRatio1h"] < 0.40 and pnl < 0.25:
            return True
        if side == -1 and bar["takerBuyRatio1h"] > 0.60 and pnl < 0.25:
            return True

    # Time exit: se dopo 16 barre (4 ore) non ha fatto strada, libera il capitale
    if held >= 16 and pnl < 0.20:
        return True

    return False
# EVOLVE-BLOCK-END