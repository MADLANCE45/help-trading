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
    # Filtro di volatilità più rilassato per più opportunità
    if atr < 0.25:
        return 0

    # SL/TP dinamici più aggressivi per swing brevi
    base_sl = max(0.5, min(2.0, atr * 1.5))
    base_tp = max(1.0, min(4.0, atr * 3.0))
    
    # 1. LIQUIDATION SQUEEZE - meccanica principale
    # Funding estremo + OI crowding + inversione di flusso
    funding_extreme = abs(f["fundingZ"]) > 2.0
    
    if funding_extreme:
        # Long squeeze: funding negativo estremo + OI cala + taker positivo
        if (f["fundingZ"] <= -2.0 and f["oiChange1hPct"] < -0.2 and 
            f["takerBuyRatio1h"] > 0.68 and f["lowerWickRatio"] > 0.3 and
            f["ret1bPct"] > 0.1):
            sl_adj = base_sl * 0.75  # SL più stretto per squeeze
            tp_adj = base_tp * 1.25  # TP più ampio per reversal
            return (1, sl_adj, tp_adj)
        
        # Short squeeze: funding positivo estremo + OI cala + taker negativo
        if (f["fundingZ"] >= 2.0 and f["oiChange1hPct"] < -0.2 and 
            f["takerBuyRatio1h"] < 0.32 and f["upperWickRatio"] > 0.3 and
            f["ret1bPct"] < -0.1):
            sl_adj = base_sl * 0.75
            tp_adj = base_tp * 1.25
            return (-1, sl_adj, tp_adj)

    # 2. VOLATILITY BREAKOUT semplificato
    # Volume spike + trend chiaro + OI conferma
    vol_spike = f["volRatio20"] > 1.8
    
    if vol_spike:
        # Long breakout: volume alto, trend up, OI cresce, taker aggressivo
        if (f["emaTrendAtr"] > 0.4 and f["ret4bPct"] > atr and 
            f["oiChange1hPct"] > 0.3 and f["takerBuyRatio1h"] > 0.6 and
            f["bodyRatio"] > 0.2 and f["rsi14"] < 75):
            return (1, base_sl, base_tp)
        
        # Short breakout: volume alto, trend down, OI cresce, taker venditore
        if (f["emaTrendAtr"] < -0.4 and f["ret4bPct"] < -atr and 
            f["oiChange1hPct"] > 0.3 and f["takerBuyRatio1h"] < 0.4 and
            f["bodyRatio"] < -0.2 and f["rsi14"] > 25):
            return (-1, base_sl, base_tp)

    # 3. EXHAUSTION FADE - fade delle estensioni
    # Prezzo troppo esteso rispetto a EMA con wick di rigetto
    overextended = abs(f["distEma20Atr"]) > 1.5
    
    if overextended:
        # Fade long: sopra EMA20 + upper wick + OI cala
        if (f["distEma20Atr"] > 1.5 and f["upperWickRatio"] > 0.4 and 
            f["oiChange1hPct"] < 0 and f["takerBuyRatio1h"] < 0.45 and
            f["ret1bPct"] < 0):
            sl_fade = base_sl * 0.9
            tp_fade = base_tp * 0.8  # TP più conservativo per fade
            return (-1, sl_fade, tp_fade)
        
        # Fade short: sotto EMA20 + lower wick + OI cala
        if (f["distEma20Atr"] < -1.5 and f["lowerWickRatio"] > 0.4 and 
            f["oiChange1hPct"] < 0 and f["takerBuyRatio1h"] > 0.55 and
            f["ret1bPct"] > 0):
            sl_fade = base_sl * 0.9
            tp_fade = base_tp * 0.8
            return (1, sl_fade, tp_fade)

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
    atr = bar["atr14Pct"]

    # 1. TRAILING STOP progressivo
    if state["peakPnl"] >= 0.5:  # Attiva trail dopo +0.5%
        # Trail più aggressivo man mano che il profitto cresce
        trail_pct = 0.7 if state["peakPnl"] < 1.0 else 0.6 if state["peakPnl"] < 2.0 else 0.5
        if pnl <= state["peakPnl"] * trail_pct:
            return True

    # 2. MOMENTUM LOSS - flusso Taker si indebolisce
    if held >= 3:  # Aspetta 45min
        momentum_loss = False
        if side == 1:
            # Long: taker si indebolisce sotto soglia critica
            if bar["takerBuyRatio1h"] < 0.5 or bar["oiChange1hPct"] < -0.4:
                momentum_loss = True
        else:
            # Short: taker si indebolisce sopra soglia critica
            if bar["takerBuyRatio1h"] > 0.5 or bar["oiChange1hPct"] < -0.4:
                momentum_loss = True
        
        if momentum_loss and pnl < 0.8:  # Chiudi se non in forte profitto
            return True

    # 3. TIME EXIT scalato per volatilità
    # Holding time più breve per alta volatilità, più lungo per bassa
    max_hold_bars = 16 if atr > 0.5 else 24 if atr > 0.3 else 32
    
    if held >= max_hold_bars:
        return True
    
    # 4. EARLY PROFIT TAKING per trade marginali
    if held >= 8 and pnl >= 0.8:  # Dopo 2h con profitto decente
        # Se il momentum si indebolisce, prendi il profitto
        if side == 1 and bar["takerBuyRatio1h"] < 0.52:
            return True
        if side == -1 and bar["takerBuyRatio1h"] > 0.48:
            return True

    return False
# EVOLVE-BLOCK-END