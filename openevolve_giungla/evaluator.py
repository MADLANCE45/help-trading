# evaluator.py — Backtester Swing 15m Walk-Forward (Zero Lookahead, Intrabar SL/TP)
from bisect import bisect_right
from datetime import datetime, timezone
import importlib.util
import json
import math
import traceback
from pathlib import Path

try:
    from openevolve.evaluation_result import EvaluationResult
except ImportError:
    EvaluationResult = None

DATASET_PATH = Path(__file__).resolve().parent.parent / "dataset_15m.json"
TRAIN_RATIO = 0.70
ROUNDTRIP_FEE_PCT = 0.09   # 0.045% taker per lato
BASE_SLIPPAGE_PCT = 0.02   # 0.01% per lato
MAX_HOLD_BARS = 32         # Max 8 ore (32 x 15m)

_CACHED_SERIES = None


def _build_coin_series(coin: str, cdata: dict, global_start_ms: int):
    candles = cdata.get("candles15m", [])
    funding = cdata.get("funding", [])
    oi1h = cdata.get("oi1h", [])
    taker1h = cdata.get("taker1h", [])

    if len(candles) < 200 or len(oi1h) < 50 or len(taker1h) < 50:
        return None

    f_ts = [x[0] for x in funding]
    oi_close_ts = [x[0] + 3_600_000 for x in oi1h]
    tk_close_ts = [x[0] + 3_600_000 for x in taker1h]

    n = len(candles)
    closes = [c[4] for c in candles]
    highs = [c[2] for c in candles]
    lows = [c[3] for c in candles]
    opens = [c[1] for c in candles]
    vols = [c[5] for c in candles]

    # Pre-calcolo EMA20, EMA50, ATR14, RSI14
    ema20 = [0.0] * n
    ema50 = [0.0] * n
    atr14 = [0.0] * n
    rsi14 = [50.0] * n

    ema20[0] = closes[0]
    ema50[0] = closes[0]
    k20 = 2.0 / 21.0
    k50 = 2.0 / 51.0
    tr_list = [highs[0] - lows[0]]
    gains = [0.0]
    losses = [0.0]

    for i in range(1, n):
        ema20[i] = closes[i] * k20 + ema20[i - 1] * (1.0 - k20)
        ema50[i] = closes[i] * k50 + ema50[i - 1] * (1.0 - k50)
        tr = max(highs[i] - lows[i], abs(highs[i] - closes[i - 1]), abs(lows[i] - closes[i - 1]))
        tr_list.append(tr)
        diff = closes[i] - closes[i - 1]
        gains.append(max(0.0, diff))
        losses.append(max(0.0, -diff))

    atr_sum = sum(tr_list[:14])
    avg_gain = sum(gains[1:15]) / 14.0
    avg_loss = sum(losses[1:15]) / 14.0
    for i in range(14, n):
        if i > 14:
            atr_sum = atr_sum - (atr_sum / 14.0) + tr_list[i]
            avg_gain = (avg_gain * 13.0 + gains[i]) / 14.0
            avg_loss = (avg_loss * 13.0 + losses[i]) / 14.0
        atr14[i] = atr_sum / 14.0
        rs = avg_gain / avg_loss if avg_loss > 1e-12 else 100.0
        rsi14[i] = 100.0 - (100.0 / (1.0 + rs))

    bars_out = []
    for i in range(100, n - 1):
        ts, o, h, l, c, vol = candles[i]
        bar_close_ts = ts + 900_000
        if bar_close_ts < global_start_ms:
            continue

        atr = atr14[i]
        if atr <= 0 or c <= 0:
            continue

        # Funding più recente chiuso
        fi = bisect_right(f_ts, bar_close_ts) - 1
        funding_pct = (funding[fi][1] * 100.0) if fi >= 0 else 0.0
        if fi >= 10:
            f_win = [funding[k][1] * 100.0 for k in range(max(0, fi - 29), fi + 1)]
            f_mean = sum(f_win) / len(f_win)
            f_std = math.sqrt(sum((x - f_mean) ** 2 for x in f_win) / len(f_win))
            funding_z = (funding_pct - f_mean) / f_std if f_std > 1e-6 else 0.0
        else:
            funding_z = 0.0

        # OI 1H più recente chiuso (zero lookahead)
        oi_idx = bisect_right(oi_close_ts, bar_close_ts) - 1
        if oi_idx >= 24:
            oi_now = oi1h[oi_idx][1]
            oi_1h = oi1h[oi_idx - 1][1]
            oi_4h = oi1h[oi_idx - 4][1]
            oi_24h = oi1h[oi_idx - 24][1]
            oi_chg_1h = ((oi_now - oi_1h) / oi_1h * 100.0) if oi_1h > 0 else 0.0
            oi_chg_4h = ((oi_now - oi_4h) / oi_4h * 100.0) if oi_4h > 0 else 0.0
            oi_chg_24h = ((oi_now - oi_24h) / oi_24h * 100.0) if oi_24h > 0 else 0.0
        else:
            oi_chg_1h = oi_chg_4h = oi_chg_24h = 0.0

        # Taker volume 1H più recente chiuso
        tk_idx = bisect_right(tk_close_ts, bar_close_ts) - 1
        if tk_idx >= 4:
            tk_1h = taker1h[tk_idx][1]
            tk_4h = sum(taker1h[k][1] for k in range(tk_idx - 3, tk_idx + 1)) / 4.0
        else:
            tk_1h = tk_4h = 0.5

        sma20 = sum(closes[i - 19 : i + 1]) / 20.0
        std20 = math.sqrt(sum((closes[k] - sma20) ** 2 for k in range(i - 19, i + 1)) / 20.0)
        z20 = (c - sma20) / std20 if std20 > 1e-12 else 0.0

        vol_sma20 = sum(vols[i - 19 : i + 1]) / 20.0
        vol_sma96 = sum(vols[i - 95 : i + 1]) / 96.0
        vol_4b = sum(vols[i - 3 : i + 1]) / 4.0

        rng = h - l
        body_ratio = ((c - o) / rng) if rng > 0 else 0.0
        upper_wick = ((h - max(o, c)) / rng) if rng > 0 else 0.0
        lower_wick = ((min(o, c) - l) / rng) if rng > 0 else 0.0

        dt_obj = datetime.fromtimestamp(bar_close_ts / 1000, tz=timezone.utc)
        atr_pct = (atr / c) * 100.0

        feat = {
            "coin": coin,
            "hourUtc": dt_obj.hour,
            "dayOfWeek": dt_obj.weekday(),
            "close": c,
            "atr14Pct": round(atr_pct, 4),
            "rangeAtr": round(rng / atr, 3),
            "bodyRatio": round(body_ratio, 3),
            "upperWickRatio": round(upper_wick, 3),
            "lowerWickRatio": round(lower_wick, 3),
            "ret1bPct": round((c - closes[i - 1]) / closes[i - 1] * 100.0, 4),
            "ret4bPct": round((c - closes[i - 4]) / closes[i - 4] * 100.0, 4),
            "ret16bPct": round((c - closes[i - 16]) / closes[i - 16] * 100.0, 4),
            "ret48bPct": round((c - closes[i - 48]) / closes[i - 48] * 100.0, 4),
            "ret96bPct": round((c - closes[i - 96]) / closes[i - 96] * 100.0, 4),
            "distEma20Atr": round((c - ema20[i]) / atr, 3),
            "distEma50Atr": round((c - ema50[i]) / atr, 3),
            "emaTrendAtr": round((ema20[i] - ema50[i]) / atr, 3),
            "rsi14": round(rsi14[i], 2),
            "zScore20": round(z20, 3),
            "volRatio20": round(vol / vol_sma20 if vol_sma20 > 0 else 1.0, 3),
            "volRatio4b": round(vol_4b / vol_sma96 if vol_sma96 > 0 else 1.0, 3),
            "fundingPct": round(funding_pct, 5),
            "fundingZ": round(funding_z, 3),
            "oiChange1hPct": round(oi_chg_1h, 3),
            "oiChange4hPct": round(oi_chg_4h, 3),
            "oiChange24hPct": round(oi_chg_24h, 3),
            "takerBuyRatio1h": round(tk_1h, 4),
            "takerBuyRatio4h": round(tk_4h, 4),
        }

        bars_out.append({
            "idx": i,
            "ts": bar_close_ts,
            "o": o,
            "h": h,
            "l": l,
            "c": c,
            "next_o": opens[i + 1],
            "feat": feat,
        })

    return bars_out


def get_aligned_series():
    global _CACHED_SERIES
    if _CACHED_SERIES is not None:
        return _CACHED_SERIES

    with open(DATASET_PATH, "r", encoding="utf-8") as fh:
        raw = json.load(fh)

    # Allinea la partenza al punto in cui TUTTE le serie (15m + OI + Taker) hanno 24h di storia
    start_candidates = []
    for cdata in raw["coins"].values():
        if cdata.get("oi1h") and cdata.get("taker1h"):
            start_candidates.append(cdata["oi1h"][0][0] + 25 * 3_600_000)
            start_candidates.append(cdata["taker1h"][0][0] + 25 * 3_600_000)
    global_start_ms = max(start_candidates)

    coin_bars = {}
    all_ts = []
    for coin, cdata in raw["coins"].items():
        series = _build_coin_series(coin, cdata, global_start_ms)
        if series:
            coin_bars[coin] = series
            all_ts.extend(b["ts"] for b in series)

    all_ts = sorted(set(all_ts))
    split_ts = all_ts[int(len(all_ts) * TRAIN_RATIO)]
    mid_train_ts = all_ts[int(len(all_ts) * TRAIN_RATIO * 0.5)]

    _CACHED_SERIES = {
        "coin_bars": coin_bars,
        "split_ts": split_ts,
        "mid_train_ts": mid_train_ts,
        "total_bars": sum(len(v) for v in coin_bars.values()),
    }
    return _CACHED_SERIES


def simulate_range(should_enter, should_exit, start_ts: int, end_ts: int):
    data = get_aligned_series()
    trades = 0
    wins = 0
    long_trades = 0
    short_trades = 0
    total_pnl_pct = 0.0
    gross_win = 0.0
    gross_loss = 0.0
    worst_pct = 0.0
    best_pct = -999.0
    total_hold_bars = 0
    by_coin = {}
    closed_trades = []  # (exit_ts, coin, side_str, pnl_pct, hold_bars)

    for coin, bars in data["coin_bars"].items():
        n = len(bars)
        i = 0
        while i < n - 2:
            b = bars[i]
            if b["ts"] < start_ts:
                i += 1
                continue
            if b["ts"] >= end_ts:
                break

            f = b["feat"]
            meta = {"coin": coin, "ts": b["ts"]}
            sig = should_enter(f, meta)

            if isinstance(sig, (tuple, list)) and len(sig) >= 3:
                side = int(sig[0])
                sl_pct = max(0.30, min(5.0, float(sig[1])))
                tp_pct = max(0.35, min(10.0, float(sig[2])))
            elif sig in (1, -1):
                side = int(sig)
                sl_pct = 1.2
                tp_pct = 2.4
            else:
                i += 1
                continue

            if side not in (1, -1):
                i += 1
                continue

            # Ingresso realistico sull'OPEN della barra successiva (i + 1)
            entry_bar = bars[i + 1]
            entry_px = entry_bar["o"]
            if entry_px <= 0:
                i += 1
                continue

            extra_slip = 0.03 if f["rangeAtr"] > 2.5 else 0.0
            friction_pct = ROUNDTRIP_FEE_PCT + BASE_SLIPPAGE_PCT + extra_slip

            state = {
                "barsHeld": 0,
                "peakPnl": -friction_pct,
                "minPnl": -friction_pct,
                "prevPnl": -friction_pct,
                "slPct": sl_pct,
                "tpPct": tp_pct,
            }

            exit_j = min(n - 1, i + MAX_HOLD_BARS)
            exit_pnl = 0.0

            for j in range(i + 1, min(n, i + MAX_HOLD_BARS + 1)):
                jb = bars[j]
                if jb["ts"] >= end_ts:
                    exit_j = j
                    raw_c = ((jb["c"] - entry_px) / entry_px * 100.0) * side
                    exit_pnl = raw_c - friction_pct
                    break

                state["barsHeld"] += 1
                if side == 1:
                    worst_raw = (jb["l"] - entry_px) / entry_px * 100.0
                    best_raw = (jb["h"] - entry_px) / entry_px * 100.0
                    close_raw = (jb["c"] - entry_px) / entry_px * 100.0
                else:
                    worst_raw = (entry_px - jb["h"]) / entry_px * 100.0
                    best_raw = (entry_px - jb["l"]) / entry_px * 100.0
                    close_raw = (entry_px - jb["c"]) / entry_px * 100.0

                worst_net = worst_raw - friction_pct
                best_net = best_raw - friction_pct
                close_net = close_raw - friction_pct

                if best_net > state["peakPnl"]:
                    state["peakPnl"] = best_net
                if worst_net < state["minPnl"]:
                    state["minPnl"] = worst_net

                # Controllo pessimistico intrabar: prima SL, poi TP
                if worst_net <= -sl_pct:
                    exit_j = j
                    exit_pnl = -sl_pct
                    break
                if best_net >= tp_pct:
                    exit_j = j
                    exit_pnl = tp_pct
                    break

                jf = jb["feat"]
                bar_view = {
                    "barsHeld": state["barsHeld"],
                    "pnl": close_net,
                    "close": jb["c"],
                    "atr14Pct": jf["atr14Pct"],
                    "oiChange1hPct": jf["oiChange1hPct"],
                    "takerBuyRatio1h": jf["takerBuyRatio1h"],
                    "fundingPct": jf["fundingPct"],
                }

                if bool(should_exit(state, bar_view, f, side)) or state["barsHeld"] >= MAX_HOLD_BARS:
                    exit_j = j
                    exit_pnl = close_net
                    break

                state["prevPnl"] = close_net

            hold_bars = max(1, exit_j - i)
            trades += 1
            if side == 1:
                long_trades += 1
            else:
                short_trades += 1

            total_pnl_pct += exit_pnl
            total_hold_bars += hold_bars
            if exit_pnl > 0:
                wins += 1
                gross_win += exit_pnl
            else:
                gross_loss += abs(exit_pnl)

            worst_pct = min(worst_pct, exit_pnl)
            best_pct = max(best_pct, exit_pnl)

            cs = by_coin.setdefault(coin, {"trades": 0, "wins": 0, "pnl": 0.0})
            cs["trades"] += 1
            cs["wins"] += 1 if exit_pnl > 0 else 0
            cs["pnl"] = round(cs["pnl"] + exit_pnl, 3)

            closed_trades.append((bars[exit_j]["ts"], coin, "L" if side == 1 else "S", round(exit_pnl, 3), hold_bars))

            # Non-overlapping lock: riparte dopo la chiusura della posizione
            i = exit_j + 1

    # Calcola Max Drawdown cronologico
    closed_trades.sort(key=lambda x: x[0])
    eq = 0.0
    peak_eq = 0.0
    max_dd_pct = 0.0
    for _, _, _, p, _ in closed_trades:
        eq += p
        if eq > peak_eq:
            peak_eq = eq
        if peak_eq - eq > max_dd_pct:
            max_dd_pct = peak_eq - eq

    wr = (wins / trades * 100.0) if trades else 0.0
    avg_pnl = (total_pnl_pct / trades) if trades else 0.0
    pf = (gross_win / gross_loss) if gross_loss > 0 else (5.0 if gross_win > 0 else 0.0)
    avg_hold_min = (total_hold_bars * 15.0 / trades) if trades else 0.0

    return {
        "trades": trades,
        "long_trades": long_trades,
        "short_trades": short_trades,
        "wins": wins,
        "win_rate": round(wr, 2),
        "avg_pnl_pct": round(avg_pnl, 4),
        "total_pnl_pct": round(total_pnl_pct, 3),
        "max_dd_pct": round(max_dd_pct, 3),
        "profit_factor": round(pf, 3),
        "worst_pct": round(worst_pct, 3),
        "best_pct": round(best_pct if trades else 0.0, 3),
        "avg_hold_min": round(avg_hold_min, 1),
        "by_coin": by_coin,
        "details": [(c, s, p, h) for _, c, s, p, h in closed_trades],
    }


def _wrap(metrics: dict, artifacts: dict):
    if EvaluationResult is not None:
        return EvaluationResult(metrics=metrics, artifacts=artifacts)
    return metrics


def evaluate(program_path: str):
    zero_metrics = {"combined_score": 0.05, "trade_rate": 0.0, "avg_hold_norm": 0.0}
    try:
        spec = importlib.util.spec_from_file_location("candidate_swing", program_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        if not hasattr(mod, "should_enter") or not hasattr(mod, "should_exit"):
            return _wrap(zero_metrics, {"error": "Missing should_enter or should_exit"})
    except Exception as exc:
        return _wrap(zero_metrics, {"error": f"Import/syntax error: {exc}\n{traceback.format_exc()}"})

    data = get_aligned_series()
    split_ts = data["split_ts"]
    mid_ts = data["mid_train_ts"]
    min_trades = 45

    try:
        res_all = simulate_range(mod.should_enter, mod.should_exit, 0, split_ts)
        res_a = simulate_range(mod.should_enter, mod.should_exit, 0, mid_ts)
        res_b = simulate_range(mod.should_enter, mod.should_exit, mid_ts, split_ts)
    except Exception as exc:
        return _wrap(zero_metrics, {"error": f"Runtime error: {exc}\n{traceback.format_exc()}"})

    trades = res_all["trades"]
    trade_rate = min(1.0, trades / 450.0)
    avg_hold_norm = min(1.0, res_all["avg_hold_min"] / (MAX_HOLD_BARS * 15.0))

    if trades < min_trades:
        score = 0.08 + 0.25 * (trades / min_trades)
        diag = (
            f"TOO FEW TRADES: {trades} < {min_trades} required across 42-day train. "
            f"AvgPnL={res_all['avg_pnl_pct']}%, PF={res_all['profit_factor']}. Loosen filters."
        )
        return _wrap(
            {
                "combined_score": round(score, 4),
                "trade_rate": round(trade_rate, 4),
                "avg_hold_norm": round(avg_hold_norm, 4),
            },
            {"feedback": diag},
        )

    pf_capped = min(2.8, res_all["profit_factor"])
    single_hit = (
        res_all["best_pct"] / res_all["total_pnl_pct"]
        if (res_all["total_pnl_pct"] > 0 and res_all["best_pct"] > 0)
        else 0.0
    )
    lottery_pen = max(0.0, single_hit - 0.25) * 1.4

    both_positive = (res_a["total_pnl_pct"] > 0) and (res_b["total_pnl_pct"] > 0)
    fold_bonus = 0.70 if (both_positive and res_a["trades"] >= 15 and res_b["trades"] >= 15) else 0.0
    min_fold_avg = min(res_a["avg_pnl_pct"], res_b["avg_pnl_pct"])

    # Punteggio continuo senza pavimento piatto
    avg_term = 1.0 / (1.0 + math.exp(-res_all["avg_pnl_pct"] * 4.5))
    pf_term = pf_capped / 2.8
    dd_term = 1.0 / (1.0 + res_all["max_dd_pct"] * 0.08)
    min_fold_term = 0.35 / (1.0 + math.exp(-min_fold_avg * 4.5))

    combined_score = max(
        0.15,
        round(
            0.15
            + (avg_term * 1.25)
            + (pf_term * 0.95)
            + (dd_term * 0.45)
            + min_fold_term
            + fold_bonus
            - (lottery_pen * 0.40),
            4,
        ),
    )

    worst_t = sorted(res_all["details"], key=lambda x: x[2])[:4]
    best_t = sorted(res_all["details"], key=lambda x: x[2], reverse=True)[:4]
    feedback = (
        f"TRAIN({trades}t | L:{res_all['long_trades']} S:{res_all['short_trades']}): "
        f"WR={res_all['win_rate']}%, Avg={res_all['avg_pnl_pct']}%, Tot={res_all['total_pnl_pct']}%, "
        f"PF={res_all['profit_factor']}, MaxDD={res_all['max_dd_pct']}%, AvgHold={res_all['avg_hold_min']}m | "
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