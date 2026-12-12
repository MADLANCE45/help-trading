# check_blind.py — Verifica finale sul 30% Blind Test MAI visto da OpenEvolve
import importlib.util
import sys
from pathlib import Path
from evaluator import load_clean_dataset, simulate_on_records, TRAIN_RATIO

if len(sys.argv) < 2:
    print("Uso: python check_blind.py <percorso_best_program.py>")
    sys.exit(1)

prog_path = Path(sys.argv[1]).resolve()
spec = importlib.util.spec_from_file_location("best_mod", prog_path)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

clean = load_clean_dataset()
split_idx = int(len(clean) * TRAIN_RATIO)
train_set = clean[:split_idx]
blind_set = clean[split_idx:]

res_train = simulate_on_records(mod.should_enter, mod.should_exit, train_set)
res_blind = simulate_on_records(mod.should_enter, mod.should_exit, blind_set)

print("=" * 65)
print(f"🔬 VERIFICA FINALE: {prog_path.name}")
print("=" * 65)
print(f"📊 TRAIN (70%, {len(train_set)} token):")
print(f"   Trades: {res_train['trades']} | WR: {res_train['win_rate']}% | Avg: {res_train['avg_pnl_pct']}% | Tot: {res_train['total_pnl_pct']}% ({res_train['total_pnl_sol']} SOL) | PF: {res_train['profit_factor']} | MaxDD: {res_train['max_dd_sol']} SOL")
print(f"\n🧪 BLIND TEST (30% MAI VISTO, {len(blind_set)} token):")
print(f"   Trades: {res_blind['trades']} | WR: {res_blind['win_rate']}% | Avg: {res_blind['avg_pnl_pct']}% | Tot: {res_blind['total_pnl_pct']}% ({res_blind['total_pnl_sol']} SOL) | PF: {res_blind['profit_factor']} | MaxDD: {res_blind['max_dd_sol']} SOL")
print(f"   Worst: {res_blind['worst_pct']}% | Best: +{res_blind['best_pct']}% | AvgHold: {res_blind['avg_hold_sec']}s")
print(f"   Dettaglio trade ciechi: {res_blind['details']}")

passed = res_blind["trades"] >= 8 and res_blind["total_pnl_sol"] > 0 and res_blind["profit_factor"] >= 1.25
print("\n" + "-" * 65)
print("✅ ESITO: PROMOSSA -> Pronta per Live Paper Test" if passed else "❌ ESITO: BOCCIATA / POCHI TRADE -> NON rischiare i 60€")
print("-" * 65)