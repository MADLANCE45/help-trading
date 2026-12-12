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
    if f["curvePct"] < 18 or f["curvePct"] > 42:
        return False
    if f["top5Pct"] > 0 and f["top5Pct"] > 30:
        return False
    if f["drawdownFromPeakPct"] < -18:
        return False
    if f["w15"]["buyPressure"] < 70:
        return False
    if f["w15"]["netInflowSol"] < 5:
        return False
    if f["devInitialBuySol"] > 5.5:
        return False
    if f["w15"]["buyVol"] < 10:
        return False
    return True


def should_exit(state: dict, tick: dict, f: dict) -> bool:
    """
    Chiamata ogni 5 secondi su path5s finché non restituisce True (o sec >= 180).
    state: peakPnl, minPnl, prevPnl, silentTicks, totalBuySinceEntry, totalSellSinceEntry
    tick:  sec (5..180), pnl (% netto dopo fee), curvePct, buyVol5s, sellVol5s
    """
    if tick["pnl"] >= 40:
        return True
    if state["peakPnl"] >= 15 and tick["pnl"] <= state["peakPnl"] * 0.7:
        return True
    if tick["pnl"] <= -12:
        return True
    if tick["sellVol5s"] >= 5 and tick["buyVol5s"] < tick["sellVol5s"] * 0.6:
        return True
    if tick["sec"] >= 20 and tick["pnl"] < 2 and state["totalBuySinceEntry"] < 4:
        return True
    if state["silentTicks"] >= 3 and tick["pnl"] < 5:
        return True
    return False
# EVOLVE-BLOCK-END