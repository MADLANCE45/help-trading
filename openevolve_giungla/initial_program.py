# initial_program.py — Strategia iniziale "Legge della Giungla" per OpenEvolve

# EVOLVE-BLOCK-START
def should_enter(f: dict, meta: dict) -> bool:
    """
    Restituisce True per entrare sul token Pump.fun, False per saltarlo.
    Campi principali in f:
      ageSec, curvePct (0..100), realSolInCurve, solToGraduation, mcSol,
      drawdownFromPeakPct (<=0), curveImpulse15sPct, earlyBurstBuys2s,
      devInitialBuySol, devAlreadySold (bool|None),
      top1NonCurvePct (-1 se N/A), top5Pct (-1 se N/A), top10Pct (-1 se N/A),
      ubiRatio (-1 se N/A), marketActivityTx60s,
      w15 / w60: {buys, sells, totalTx, buyVol, sellVol, totalVol,
                  netInflowSol, buyPressure (0..100), maxBuy, maxSell, sizeVarianceCV}
    Campi in meta:
      entryMcSol, entrySlippage1500msPct
    """
    if f["curvePct"] < 20 or f["curvePct"] > 40:
        return False
    if f["top5Pct"] > 0 and f["top5Pct"] > 35:
        return False
    if f["drawdownFromPeakPct"] < -15:
        return False
    if f["w15"]["buyPressure"] < 72:
        return False
    if f["w15"]["netInflowSol"] < 8:
        return False
    if f["devInitialBuySol"] > 6.5:
        return False
    return True


def should_exit(state: dict, tick: dict, f: dict) -> bool:
    """
    Chiamata ogni 5 secondi su path5s finché non restituisce True (o sec >= 180).
    state: peakPnl, minPnl, prevPnl, silentTicks, totalBuySinceEntry, totalSellSinceEntry
    tick:  sec (5..180), pnl (% netto dopo fee), curvePct, buyVol5s, sellVol5s
    """
    if tick["pnl"] >= 45:
        return True
    if state["peakPnl"] >= 22 and tick["pnl"] <= state["peakPnl"] * 0.65:
        return True
    if tick["pnl"] <= -18:
        return True
    if tick["sellVol5s"] >= 7 and tick["buyVol5s"] < tick["sellVol5s"] * 0.5:
        return True
    if tick["sec"] >= 25 and tick["pnl"] < 4 and state["totalBuySinceEntry"] < 3:
        return True
    if state["silentTicks"] >= 4 and tick["pnl"] < 6:
        return True
    return False
# EVOLVE-BLOCK-END