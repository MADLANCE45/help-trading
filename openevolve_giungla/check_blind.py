# check_blind.py — Verifica finale sul 30% Blind Test MAI visto da OpenEvolve
import importlib.util
import sys
from pathlib import Path
from evaluator import load_clean_dataset, simulate_on_records, TRAIN_RATIO

if len(sys.argv) < 2:
    print("Uso: python check_blind.py <percorso_best_program.py>")
    sys.exit(1)

prog_path = Path(sys.argv[1]).resolve()
spec = importlib.util.spec_from_file_location("best_ob_mod", prog_path)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)

clean = load_clean_dataset()
split_idx = int(len(clean) * TRAIN_RATIO)
train_set = clean[:split_idx]
blind_set = clean[split_idx:]

res_train = simulate_on_records(mod.should_enter, mod.should_exit, train_set)
res_blind = simulate_on_records(mod.should_enter, mod.should_exit, blind_set)

print("=" * 68)
print(f"🔬 VERIFICA FINALE ORDER BOOK: {prog_path.name}")
print(f"📦 Dataset totale pulito: {len(clean)} eventi | Train: {len(train_set)} | Blind: {len(blind_set)}")
print("=" * 68)
print(f"📊 TRAIN (70%, {len(train_set)} eventi):")
print(f"   Trades: {res_train['trades']} (L:{res_train['long_trades']} / S:{res_train['short_trades']}) | WR: {res_train['win_rate']}% | Avg: {res_train['avg_pnl_pct']}% | Tot: {res_train['total_pnl_pct']}% | PF: {res_train['profit_factor']} | MaxDD: {res_train['max_dd_pct']}%")
print(f"   Per coin: {res_train['by_coin']}")

print(f"\n🧪 BLIND TEST (30% MAI VISTO, {len(blind_set)} eventi):")
print(f"   Trades: {res_blind['trades']} (L:{res_blind['long_trades']} / S:{res_blind['short_trades']}) | WR: {res_blind['win_rate']}% | Avg: {res_blind['avg_pnl_pct']}% | Tot (Taker 0.09%): {res_blind['total_pnl_pct']}% | PF: {res_blind['profit_factor']} | MaxDD: {res_blind['max_dd_pct']}%")
print(f"   (Info: Tot con TP Limit Maker 0.06%: {res_blind['maker_tp_total_pct']}%)")
print(f"   Worst: {res_blind['worst_pct']}% | Best: +{res_blind['best_pct']}% | AvgHold: {res_blind['avg_hold_sec']}s")
print(f"   Per coin: {res_blind['by_coin']}")

passed = (
    res_blind["trades"] >= 15
    and res_blind["total_pnl_pct"] > 0
    and res_blind["profit_factor"] >= 1.25
    and res_blind["avg_pnl_pct"] >= 0.02
)
print("\n" + "-" * 68)
print("✅ ESITO: PROMOSSA ALL'ESAME CIECO -> Pronta per Live Paper Test!" if passed else "❌ ESITO: BOCCIATA / OVERFITTING -> NON mettere soldi veri!")
print("-" * 68)