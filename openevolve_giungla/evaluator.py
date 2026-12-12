# evaluator.py — Valutatore Walk-Forward anti-overfitting per OpenEvolve
import importlib.util
import json
import traceback
from pathlib import Path

try:
    from openevolve.evaluation_result import EvaluationResult
except ImportError:
    EvaluationResult = None

DATASET_PATH = Path(__file__).resolve().parent.parent / "dataset_giungla.jsonl"
TRAIN_RATIO = 0.70
SIM_SIZE_SOL = 0.15
EXTRA_DUMP_SLIPPAGE_PCT = 3.0
MAX_HOLD_SEC = 180

_CACHED_TRAIN = None


def load_clean_dataset():
    raw_records = []
    seen_mints = set()
    with open(DATASET_PATH, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            mint = rec.get("mint")
            path5s = rec.get("path5s")
            f = rec.get("features")
            if not mint or not f or not isinstance(path5s, list) or len(path5s) < 6:
                continue
            if mint in seen_mints:
                continue
            seen_mints.add(mint)

            hit_100_no_mig = (not rec.get("migratedDuringWindow", False)) and any(
                p[2] >= 99.9 for p in path5s
            )
            entry_mc = rec.get("entryMcSol", 0)
            top1 = f.get("top1NonCurvePct", -1)
            top5 = f.get("top5Pct", -1)
            real_sol = f.get("realSolInCurve", 0) or 0

            is_standard = (
                27.5 <= entry_mc <= 420
                and real_sol <= 86
                and (top1 == -1 or top1 <= 75)
                and (top5 == -1 or top5 <= 88)
                and not hit_100_no_mig
            )
            if is_standard:
                raw_records.append(rec)

    raw_records.sort(key=lambda r: r.get("ts", 0))
    return raw_records


def get_train_set():
    global _CACHED_TRAIN
    if _CACHED_TRAIN is None:
        clean = load_clean_dataset()
        split_idx = int(len(clean) * TRAIN_RATIO)
        _CACHED_TRAIN = clean[:split_idx]
    return _CACHED_TRAIN


def simulate_on_records(should_enter, should_exit, records):
    trades = 0
    wins = 0
    total_pnl_pct = 0.0
    total_pnl_sol = 0.0
    equity_sol = 1.0
    peak_eq = 1.0
    max_dd_sol = 0.0
    gross_win = 0.0
    gross_loss = 0.0
    worst_pct = 0.0
    best_pct = -999.0
    total_hold_sec = 0.0
    details = []

    for rec in records:
        f = rec["features"]
        meta = {
            "entryMcSol": rec.get("entryMcSol", 0),
            "entrySlippage1500msPct": rec.get("entrySlippage1500msPct", 0),
        }
        if not bool(should_enter(f, meta)):
            continue

        state = {
            "peakPnl": -4.5,
            "minPnl": -4.5,
            "prevPnl": -4.5,
            "silentTicks": 0,
            "totalBuySinceEntry": 0.0,
            "totalSellSinceEntry": 0.0,
        }
        path5s = rec["path5s"]
        exit_pnl = path5s[-1][1]
        exit_sec = path5s[-1][0]
        exit_sell_vol = 0.0

        for sec, pnl, curve_pct, buy5, sell5 in path5s:
            if pnl > state["peakPnl"]:
                state["peakPnl"] = pnl
            if pnl < state["minPnl"]:
                state["minPnl"] = pnl
            if buy5 == 0 and sell5 == 0:
                state["silentTicks"] += 1
            else:
                state["silentTicks"] = 0
            state["totalBuySinceEntry"] += buy5
            state["totalSellSinceEntry"] += sell5

            tick = {
                "sec": sec,
                "pnl": pnl,
                "curvePct": curve_pct,
                "buyVol5s": buy5,
                "sellVol5s": sell5,
            }
            if bool(should_exit(state, tick, f)) or sec >= MAX_HOLD_SEC:
                exit_pnl = pnl
                exit_sec = sec
                exit_sell_vol = sell5
                break
            state["prevPnl"] = pnl

        if exit_sell_vol >= 8:
            exit_pnl = max(-99.0, exit_pnl - EXTRA_DUMP_SLIPPAGE_PCT)

        pnl_sol = SIM_SIZE_SOL * (exit_pnl / 100.0)
        trades += 1
        total_pnl_pct += exit_pnl
        total_pnl_sol += pnl_sol
        total_hold_sec += exit_sec
        equity_sol += pnl_sol
        if equity_sol > peak_eq:
            peak_eq = equity_sol
        dd = peak_eq - equity_sol
        if dd > max_dd_sol:
            max_dd_sol = dd

        if exit_pnl > 0:
            wins += 1
            gross_win += exit_pnl
        else:
            gross_loss += abs(exit_pnl)
        worst_pct = min(worst_pct, exit_pnl)
        best_pct = max(best_pct, exit_pnl)
        details.append((rec.get("symbol", "?"), round(exit_pnl, 1), exit_sec))

    wr = (wins / trades * 100.0) if trades else 0.0
    avg_pnl = (total_pnl_pct / trades) if trades else 0.0
    pf = (gross_win / gross_loss) if gross_loss > 0 else (5.0 if gross_win > 0 else 0.0)
    avg_hold = (total_hold_sec / trades) if trades else 0.0

    return {
        "trades": trades,
        "wins": wins,
        "win_rate": round(wr, 2),
        "avg_pnl_pct": round(avg_pnl, 2),
        "total_pnl_pct": round(total_pnl_pct, 2),
        "total_pnl_sol": round(total_pnl_sol, 4),
        "max_dd_sol": round(max_dd_sol, 4),
        "profit_factor": round(pf, 3),
        "worst_pct": round(worst_pct, 2),
        "best_pct": round(best_pct if trades else 0.0, 2),
        "avg_hold_sec": round(avg_hold, 1),
        "details": details,
    }


def _wrap(metrics: dict, artifacts: dict):
    if EvaluationResult is not None:
        return EvaluationResult(metrics=metrics, artifacts=artifacts)
    return metrics


def evaluate(program_path: str):
    zero_metrics = {
        "combined_score": 0.01,
        "trade_rate": 0.0,
        "avg_hold_norm": 0.0,
    }
    try:
        spec = importlib.util.spec_from_file_location("candidate_mod", program_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        if not hasattr(mod, "should_enter") or not hasattr(mod, "should_exit"):
            return _wrap(zero_metrics, {"error": "Missing should_enter or should_exit"})
    except Exception as exc:
        return _wrap(zero_metrics, {"error": f"Import/syntax error: {exc}\n{traceback.format_exc()}"})

    train_set = get_train_set()
    mid = len(train_set) // 2
    fold_a = train_set[:mid]
    fold_b = train_set[mid:]
    min_trades = max(20, int(len(train_set) * 0.03))

    try:
        res_all = simulate_on_records(mod.should_enter, mod.should_exit, train_set)
        res_a = simulate_on_records(mod.should_enter, mod.should_exit, fold_a)
        res_b = simulate_on_records(mod.should_enter, mod.should_exit, fold_b)
    except Exception as exc:
        return _wrap(zero_metrics, {"error": f"Runtime error: {exc}\n{traceback.format_exc()}"})

    trades = res_all["trades"]
    trade_rate = min(1.0, trades / max(1, len(train_set) * 0.15))
    avg_hold_norm = min(1.0, res_all["avg_hold_sec"] / MAX_HOLD_SEC)

    if trades < min_trades:
        score = 0.05 + 0.25 * (trades / min_trades)
        diag = (
            f"TOO FEW TRADES: {trades} < {min_trades} required. "
            f"AvgPnL={res_all['avg_pnl_pct']}%, PF={res_all['profit_factor']}. Loosen entry filters."
        )
        return _wrap(
            {
                "combined_score": round(score, 4),
                "trade_rate": round(trade_rate, 4),
                "avg_hold_norm": round(avg_hold_norm, 4),
            },
            {"feedback": diag},
        )

    # Punteggio strettamente > 0 (scala pulita: ~0.3-0.9 se negativo, >= 1.2 se profittevole e consistente)
    pf_capped = min(3.0, res_all["profit_factor"])
    dd_r = res_all["max_dd_sol"] / SIM_SIZE_SOL
    single_hit = (
        res_all["best_pct"] / res_all["total_pnl_pct"]
        if (res_all["total_pnl_pct"] > 0 and res_all["best_pct"] > 0)
        else 0.0
    )
    lottery_pen = max(0.0, single_hit - 0.55) * 1.5

    # Walk-forward interno: premia chi è positivo su ENTRAMBE le metà temporali del train
    both_positive = (res_a["total_pnl_pct"] > 0) and (res_b["total_pnl_pct"] > 0)
    fold_balance_bonus = 0.65 if (both_positive and res_a["trades"] >= 6 and res_b["trades"] >= 6) else 0.0
    min_fold_avg = min(res_a["avg_pnl_pct"], res_b["avg_pnl_pct"])

    raw_score = (
        1.0
        + (res_all["avg_pnl_pct"] * 0.08)
        + (pf_capped - 1.0) * 0.60
        + fold_balance_bonus
        + (min_fold_avg * 0.03)
        - (dd_r * 0.18)
        - lottery_pen
    )
    combined_score = max(0.10, round(raw_score, 4))

    worst_trades = sorted(res_all["details"], key=lambda x: x[1])[:4]
    best_trades = sorted(res_all["details"], key=lambda x: x[1], reverse=True)[:4]
    feedback = (
        f"ALL({trades}t): WR={res_all['win_rate']}%, Avg={res_all['avg_pnl_pct']}%, "
        f"Tot={res_all['total_pnl_pct']}% ({res_all['total_pnl_sol']} SOL), PF={res_all['profit_factor']}, "
        f"MaxDD={res_all['max_dd_sol']} SOL, AvgHold={res_all['avg_hold_sec']}s | "
        f"FOLD_A({res_a['trades']}t): Avg={res_a['avg_pnl_pct']}%, PF={res_a['profit_factor']} | "
        f"FOLD_B({res_b['trades']}t): Avg={res_b['avg_pnl_pct']}%, PF={res_b['profit_factor']} | "
        f"Worst={worst_trades} | Best={best_trades}"
    )

    return _wrap(
        {
            "combined_score": combined_score,
            "trade_rate": round(trade_rate, 4),
            "avg_hold_norm": round(avg_hold_norm, 4),
            "profit_factor": res_all["profit_factor"],
            "avg_pnl_pct": res_all["avg_pnl_pct"],
        },
        {"feedback": feedback},
    )