# evaluator.py — Backtester Order Book Walk-Forward (Anti-Overlap & Strict 0.09% Taker)
import importlib.util
import json
import traceback
from pathlib import Path

try:
    from openevolve.evaluation_result import EvaluationResult
except ImportError:
    EvaluationResult = None

DATASET_PATH = Path(__file__).resolve().parent.parent / "dataset_ob.jsonl"
TRAIN_RATIO = 0.70
MAX_HOLD_SEC = 180
POST_EXIT_COOLDOWN_SEC = 4
EXTRA_ADVERSE_SLIPPAGE_PCT = 0.01  # Penalità extra se si esce in perdita dentro uno sweep contrario

_CACHED_TRAIN = None


def load_clean_dataset():
    records = []
    if not DATASET_PATH.exists():
        raise FileNotFoundError(f"Dataset non trovato: {DATASET_PATH}")

    with open(DATASET_PATH, "r", encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            if (
                not rec.get("coin")
                or not rec.get("features")
                or not isinstance(rec.get("path2s"), list)
                or len(rec["path2s"]) < 20
            ):
                continue
            if (rec.get("entryBid", 0) <= 0) or (rec.get("entryAsk", 0) <= 0):
                continue
            records.append(rec)

    records.sort(key=lambda r: r.get("ts", 0))
    return records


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
    long_trades = 0
    short_trades = 0
    total_pnl_pct = 0.0
    equity = 0.0
    peak_eq = 0.0
    max_dd_pct = 0.0
    gross_win = 0.0
    gross_loss = 0.0
    worst_pct = 0.0
    best_pct = -999.0
    total_hold_sec = 0.0
    maker_bonus_total_pct = 0.0
    by_coin = {}
    details = []

    # Lock anti-sovrapposizione: massimo 1 posizione aperta per coin alla volta
    busy_until_ts = {}

    for rec in records:
        coin = rec["coin"]
        ts = rec.get("ts", 0)
        if ts < busy_until_ts.get(coin, 0):
            continue

        f = rec["features"]
        meta = {
            "triggerReason": rec.get("triggerReason", ""),
            "entrySlippage400msBps": rec.get("entrySlippage400msBps", 0),
        }

        raw_side = should_enter(f, meta)
        if raw_side not in (1, -1):
            continue
        side = int(raw_side)

        path2s = rec["path2s"]
        state = {
            "peakPnl": -0.10,
            "minPnl": -0.10,
            "prevPnl": -0.10,
            "ticksInProfit": 0,
            "totalBuySinceEntry": 0.0,
            "totalSellSinceEntry": 0.0,
        }

        exit_pnl = path2s[-1][1] if side == 1 else path2s[-1][2]
        exit_sec = path2s[-1][0]
        exit_opp_usd = 0.0

        for sec, long_pnl, short_pnl, obi5, buy2, sell2, lead in path2s:
            pnl = long_pnl if side == 1 else short_pnl
            if pnl > state["peakPnl"]:
                state["peakPnl"] = pnl
            if pnl < state["minPnl"]:
                state["minPnl"] = pnl
            if pnl > 0:
                state["ticksInProfit"] += 1
            state["totalBuySinceEntry"] += buy2
            state["totalSellSinceEntry"] += sell2

            tick = {
                "sec": sec,
                "pnl": pnl,
                "obi5": obi5,
                "buyUsd2s": buy2,
                "sellUsd2s": sell2,
                "okxLeadBps": lead,
            }

            if bool(should_exit(state, tick, f, side)) or sec >= MAX_HOLD_SEC:
                exit_pnl = pnl
                exit_sec = sec
                exit_opp_usd = sell2 if side == 1 else buy2
                break
            state["prevPnl"] = pnl

        # Blocca ingressi sovrapposti sulla stessa coin fino alla chiusura + cooldown
        busy_until_ts[coin] = ts + (exit_sec + POST_EXIT_COOLDOWN_SEC) * 1000

        # Penalità extra realistica se si scappa in perdita dentro un candelone contrario
        big_sweep_usd = 150_000 if coin in ("BTC", "ETH") else 25_000
        if exit_pnl < 0 and exit_opp_usd >= big_sweep_usd:
            exit_pnl -= EXTRA_ADVERSE_SLIPPAGE_PCT

        trades += 1
        if side == 1:
            long_trades += 1
        else:
            short_trades += 1

        total_pnl_pct += exit_pnl
        # Stima puramente informativa se le uscite in profitto usassero Limit Maker (-0.03% fee)
        maker_bonus_total_pct += (exit_pnl + 0.03) if exit_pnl > 0 else exit_pnl

        total_hold_sec += exit_sec
        equity += exit_pnl
        if equity > peak_eq:
            peak_eq = equity
        dd = peak_eq - equity
        if dd > max_dd_pct:
            max_dd_pct = dd

        if exit_pnl > 0:
            wins += 1
            gross_win += exit_pnl
        else:
            gross_loss += abs(exit_pnl)

        worst_pct = min(worst_pct, exit_pnl)
        best_pct = max(best_pct, exit_pnl)

        c_stat = by_coin.setdefault(coin, {"trades": 0, "wins": 0, "pnl": 0.0})
        c_stat["trades"] += 1
        c_stat["wins"] += 1 if exit_pnl > 0 else 0
        c_stat["pnl"] = round(c_stat["pnl"] + exit_pnl, 4)

        details.append((coin, "L" if side == 1 else "S", round(exit_pnl, 4), exit_sec))

    wr = (wins / trades * 100.0) if trades else 0.0
    avg_pnl = (total_pnl_pct / trades) if trades else 0.0
    pf = (gross_win / gross_loss) if gross_loss > 0 else (5.0 if gross_win > 0 else 0.0)
    avg_hold = (total_hold_sec / trades) if trades else 0.0

    return {
        "trades": trades,
        "long_trades": long_trades,
        "short_trades": short_trades,
        "wins": wins,
        "win_rate": round(wr, 2),
        "avg_pnl_pct": round(avg_pnl, 4),
        "total_pnl_pct": round(total_pnl_pct, 4),
        "maker_tp_total_pct": round(maker_bonus_total_pct, 4),
        "max_dd_pct": round(max_dd_pct, 4),
        "profit_factor": round(pf, 3),
        "worst_pct": round(worst_pct, 4),
        "best_pct": round(best_pct if trades else 0.0, 4),
        "avg_hold_sec": round(avg_hold, 1),
        "by_coin": by_coin,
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
        spec = importlib.util.spec_from_file_location("candidate_ob", program_path)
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
    min_trades = max(25, int(len(train_set) * 0.035))

    try:
        res_all = simulate_on_records(mod.should_enter, mod.should_exit, train_set)
        res_a = simulate_on_records(mod.should_enter, mod.should_exit, fold_a)
        res_b = simulate_on_records(mod.should_enter, mod.should_exit, fold_b)
    except Exception as exc:
        return _wrap(zero_metrics, {"error": f"Runtime error: {exc}\n{traceback.format_exc()}"})

    trades = res_all["trades"]
    trade_rate = min(1.0, trades / max(1, len(train_set) * 0.25))
    avg_hold_norm = min(1.0, res_all["avg_hold_sec"] / MAX_HOLD_SEC)

    if trades < min_trades:
        score = 0.05 + 0.25 * (trades / min_trades)
        diag = (
            f"TOO FEW TRADES: {trades} < {min_trades} required (on {len(train_set)} events). "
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

    # Scala tarata sui rendimenti reali dei perpetual (+0.02%..+0.15% per trade)
    pf_capped = min(3.0, res_all["profit_factor"])
    single_hit = (
        res_all["best_pct"] / res_all["total_pnl_pct"]
        if (res_all["total_pnl_pct"] > 0 and res_all["best_pct"] > 0)
        else 0.0
    )
    lottery_pen = max(0.0, single_hit - 0.35) * 1.6

    both_positive = (res_a["total_pnl_pct"] > 0) and (res_b["total_pnl_pct"] > 0)
    fold_balance_bonus = 0.65 if (both_positive and res_a["trades"] >= 8 and res_b["trades"] >= 8) else 0.0
    min_fold_avg = min(res_a["avg_pnl_pct"], res_b["avg_pnl_pct"])

    # Punteggio continuo anti-gradiente-piatto (distingue sempre ogni miglioramento)
    avg_term = 1.0 / (1.0 + math.exp(-res_all["avg_pnl_pct"] * 18.0))
    pf_term = min(2.5, res_all["profit_factor"]) / 2.5
    dd_term = 1.0 / (1.0 + res_all["max_dd_pct"] * 0.35)
    min_fold_term = 0.30 / (1.0 + math.exp(-min_fold_avg * 18.0))

    combined_score = max(
        0.16,
        round(
            0.15
            + (avg_term * 1.20)
            + (pf_term * 0.90)
            + (dd_term * 0.40)
            + min_fold_term
            + fold_balance_bonus
            - (lottery_pen * 0.40),
            4,
        ),
    )

    worst_t = sorted(res_all["details"], key=lambda x: x[2])[:4]
    best_t = sorted(res_all["details"], key=lambda x: x[2], reverse=True)[:4]
    feedback = (
        f"ALL({trades}t | L:{res_all['long_trades']} S:{res_all['short_trades']}): "
        f"WR={res_all['win_rate']}%, Avg={res_all['avg_pnl_pct']}%, "
        f"Tot={res_all['total_pnl_pct']}%, PF={res_all['profit_factor']}, "
        f"MaxDD={res_all['max_dd_pct']}%, AvgHold={res_all['avg_hold_sec']}s | "
        f"FOLD_A({res_a['trades']}t): Avg={res_a['avg_pnl_pct']}%, PF={res_a['profit_factor']} | "
        f"FOLD_B({res_b['trades']}t): Avg={res_b['avg_pnl_pct']}%, PF={res_b['profit_factor']} | "
        f"ByCoin={res_all['by_coin']} | Worst={worst_t} | Best={best_t}"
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