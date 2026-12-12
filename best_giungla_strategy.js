// Strategia evoluta da evolve_giungla.js (Gen 6)
// TRAIN: Trades=21, WR=52.4%, Avg=12.17%, Tot=0.3833 SOL, PF=2.07
// BLIND TEST (30%): Trades=4, WR=50%, Avg=1.57%, Tot=0.0094 SOL, PF=1.13

function shouldEnter(f, meta) {
    // Momentum + whale concentration safety
    if (f.curvePct < 20 || f.curvePct > 40) return false;
    if (f.top5Pct > 0 && f.top5Pct > 35) return false;
    if (f.drawdownFromPeakPct < -15) return false;
    if (f.w15.buyPressure < 72) return false;
    if (f.w15.netInflowSol < 8) return false;
    if (f.devInitialBuySol > 0 && f.devInitialBuySol > 6.5) return false;
    return true;
}

function shouldExit(state, tick, f) {
    if (tick.pnl >= 45) return true;                                        // Take profit secco
    if (state.peakPnl >= 22 && tick.pnl <= state.peakPnl * 0.65) return true; // Un solo trailing pulito
    if (tick.pnl <= -18) return true;                                       // Stop loss duro
    if (tick.sellVol5s >= 7 && tick.buyVol5s < tick.sellVol5s * 0.5) return true; // Fuga su dump violento
    if (tick.sec >= 25 && tick.pnl < 4 && state.totalBuySinceEntry < 3) return true; // Taglia token morti
    if (state.silentTicks >= 4 && tick.pnl < 6) return true;
    return false;
}

module.exports = { shouldEnter, shouldExit };
