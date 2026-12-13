# check_blind.py — Verifica finale sul 30% Blind Test (18 giorni mai visti)
import importlib.util
import sys
from pathlib import Path
from evaluator import get_aligned_series, simulate_range

if len(sys.argv) < 2:
    print("Uso: python check_blind.py <percorso_best_program.py>")
    sys.exit(1)

prog_path = Path(sys.argv[1]).resolve()
spec = importlib.util.spec_from_file_location("best_swing_mod", prog_path)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

data = get_aligned_series()
split_ts = data["split_ts"]

res_train = simulate_range(mod.should_enter, mod.should_exit, 0, split_ts)
res_blind = simulate_range(mod.should_enter, mod.should_exit, split_ts, 10**16)

print("=" * 70)
print(f"🔬 VERIFICA FINALE SWING 15m: {prog_path.name}")
print(f"📦 Barre allineate totali (60g x 6 coin): {data['total_bars']}")
print("=" * 70)
print(f"📊 TRAIN (70%, 42 giorni):")
print(f"   Trades: {res_train['trades']} (L:{res_train['long_trades']} / S:{res_train['short_trades']}) | WR: {res_train['win_rate']}% | Avg: {res_train['avg_pnl_pct']}% | Tot: {res_train['total_pnl_pct']}% | PF: {res_train['profit_factor']} | MaxDD: {res_train['max_dd_pct']}%")
print(f"   Per coin: {res_train['by_coin']}")

print(f"\n🧪 BLIND TEST (30% MAI VISTO, ultimi 18 giorni):")
print(f"   Trades: {res_blind['trades']} (L:{res_blind['long_trades']} / S:{res_blind['short_trades']}) | WR: {res_blind['win_rate']}% | Avg: {res_blind['avg_pnl_pct']}% | Tot: {res_blind['total_pnl_pct']}% | PF: {res_blind['profit_factor']} | MaxDD: {res_blind['max_dd_pct']}%")
print(f"   Worst: {res_blind['worst_pct']}% | Best: +{res_blind['best_pct']}% | AvgHold: {res_blind['avg_hold_min']} min")
print(f"   Per coin: {res_blind['by_coin']}")

passed = (
    res_blind["trades"] >= 20
    and res_blind["total_pnl_pct"] > 0
    and res_blind["profit_factor"] >= 1.25
    and res_blind["avg_pnl_pct"] >= 0.08
)
print("\n" + "-" * 70)
print("✅ ESITO: PROMOSSA ALL'ESAME CIECO -> Pronta per Live Paper Test!" if passed else "❌ ESITO: BOCCIATA / OVERFITTING -> NON mettere soldi veri!")
print("-" * 70)