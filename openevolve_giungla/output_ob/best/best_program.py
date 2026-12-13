# initial_program.py — Strategia iniziale Order Book Microstructure (LONG / SHORT)

# EVOLVE-BLOCK-START
def should_enter(f: dict, meta: dict) -> int:
    """
    Restituisce:
      +1 per LONG (cavalca onda rialzista o fade di sell-off finto)
      -1 per SHORT (cavalca onda ribassista o fade di pump finto)
       0 per SALTARE

    Campi principali in f:
      coin ("SOL"|"ETH"|"BTC"|"DOGE"|"XRP"), hourUtc (0..23), triggerSide ("UP"|"DOWN"),
      midPrice, spreadBps, obi3, obi5, hlObi5, wallRatio, okxLeadBps,
      obi5Change5s, bidDepthChange5sPct, askDepthChange5sPct,
      hlBidDepth5Usd, hlAskDepth5Usd,
      priceChange2sBps, priceChange5sBps, priceChange10sBps, priceChange30sBps,
      vwapDist30sBps, volRatio5sVs60s,
      w2 / w5 / w10 / w30: {buys, sells, totalTrades, buyUsd, sellUsd, deltaUsd, buyPressure, maxTradeUsd}
    Campi in meta:
      triggerReason ("VOL_BURST"|"PRICE_SWEEP"|"OBI_SHOCK"|"LEAD_SHOCK"),
      entrySlippage400msBps
    """
    # Evita spread anomali o ingressi inseguiti troppo tardi
    if f["spreadBps"] > 3.0:
        return 0

    lead = f["okxLeadBps"]
    obi = f["obi5"]
    vol_ratio = f["volRatio5sVs60s"]
    bp5 = f["w5"]["buyPressure"]

    # Cavalca onda rialzista: OKX tira su + flusso/book coerenti
    if lead >= 2.8 and (obi >= 0.15 or bp5 >= 65) and vol_ratio >= 0.4:
        return 1

    # Cavalca onda ribassista: OKX tira giù + flusso/book coerenti
    if lead <= -2.8 and (obi <= -0.15 or bp5 <= 35) and vol_ratio >= 0.4:
        return -1

    # Sweep violento con esplosione di volume relativo
    if vol_ratio >= 3.0:
        if f["priceChange5sBps"] >= 3.5 and bp5 >= 75 and obi >= 0.2:
            return 1
        if f["priceChange5sBps"] <= -3.5 and bp5 <= 25 and obi <= -0.2:
            return -1

    return 0


def should_exit(state: dict, tick: dict, f: dict, side: int) -> bool:
    """
    Chiamata ogni 2 secondi su path2s (2..180s) finché non restituisce True.
    side:  +1 (LONG) oppure -1 (SHORT)
    tick:  sec, pnl (% netto DOPO 0.09% fee taker A/R e spread reale),
           obi5, buyUsd2s, sellUsd2s, okxLeadBps
    state: peakPnl, minPnl, prevPnl, ticksInProfit, totalBuySinceEntry, totalSellSinceEntry
    """
    pnl = tick["pnl"]
    sec = tick["sec"]

    # Take profit secco + trailing rapido per incassare prima del rientro
    if pnl >= 0.20:
        return True
    if state["peakPnl"] >= 0.09 and pnl <= state["peakPnl"] - 0.04:
        return True

    # Stop loss stretto (niente speranze)
    if pnl <= -0.16:
        return True

    # Fuga immediata se il lead OKX si gira violentemente contro
    if side == 1 and tick["okxLeadBps"] <= -3.0 and pnl > -0.02:
        return True
    if side == -1 and tick["okxLeadBps"] >= 3.0 and pnl > -0.02:
        return True

    # Taglia i trade morti che non partono entro 45 secondi
    if sec >= 45 and state["peakPnl"] < 0.03:
        return True

    return False
# EVOLVE-BLOCK-END