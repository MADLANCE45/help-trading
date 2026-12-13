# test_4h_quant.py — Download 2 anni 4H (12 coin) + Benchmark a 0€ (Train 70% vs Blind 30%)
import json
import math
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

COINS = ["BTC", "ETH", "SOL", "DOGE", "XRP", "SUI", "AVAX", "LINK", "ADA", "NEAR", "ARB", "OP"]
DAYS = 730
OUTPUT_PATH = Path(__file__).resolve().parent.parent / "dataset_4h_2y.json"

BASE_URL = "https://www.okx.com"
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}

ROUNDTRIP_COST = 0.0012  # 0.09% taker A/R + 0.03% slippage (0.12% totale)
ONEWAY_COST = 0.0006     # 0.06% per lato per ribilanciamento portafoglio
TRAIN_RATIO = 0.70


def fetch_json(endpoint: str, params: dict, retries: int = 4):
    url = f"{BASE_URL}{endpoint}?{urllib.parse.urlencode(params)}"
    for attempt in range(retries):
        req = urllib.request.Request(url, headers=HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                if body.get("code") == "0":
                    return body.get("data", [])
                if body.get("code") in ("50011", "50013"):
                    time.sleep(1.5 * (attempt + 1))
                    continue
                return []
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            time.sleep(1.2 * (attempt + 1))
    return []


def fetch_candles_4h(inst_id: str, start_ms: int):
    by_ts = {}
    batch = fetch_json("/api/v5/market/candles", {"instId": inst_id, "bar": "4H", "limit": "100"})
    for row in batch:
        if len(row) >= 9 and row[8] == "1":
            ts = int(row[0])
            o, h, l, c = float(row[1]), float(row[2]), float(row[3]), float(row[4])
            vol_usd = float(row[7]) if float(row[7]) > 0 else float(row[6]) * c
            by_ts[ts] = [ts, o, h, l, c, round(vol_usd, 2)]

    oldest_ts = min(by_ts.keys()) if by_ts else int(time.time() * 1000)
    for _ in range(60):
        if oldest_ts <= start_ms:
            break
        time.sleep(0.11)
        batch = fetch_json(
            "/api/v5/market/history-candles",
            {"instId": inst_id, "bar": "4H", "limit": "100", "after": str(oldest_ts)},
        )
        if not batch:
            break
        bmin = oldest_ts
        for row in batch:
            if len(row) >= 9 and row[8] == "1":
                ts = int(row[0])
                bmin = min(bmin, ts)
                if ts >= start_ms:
                    o, h, l, c = float(row[1]), float(row[2]), float(row[3]), float(row[4])
                    vol_usd = float(row[7]) if float(row[7]) > 0 else float(row[6]) * c
                    by_ts[ts] = [ts, o, h, l, c, round(vol_usd, 2)]
        if bmin >= oldest_ts:
            break
        oldest_ts = bmin
    return [by_ts[k] for k in sorted(by_ts.keys())]


def load_or_download():
    if OUTPUT_PATH.exists():
        print(f"📂 Carico dataset esistente: {OUTPUT_PATH.name}")
        return json.load(open(OUTPUT_PATH, "r", encoding="utf-8"))

    start_ms = int((time.time() - DAYS * 86400) * 1000)
    dataset = {"interval": "4H", "days": DAYS, "coins": {}}
    print(f"📥 Download {DAYS} giorni di candele 4H per {len(COINS)} coin (~60s)...")

    for coin in COINS:
        inst_id = f"{coin}-USDT-SWAP"
        t0 = time.time()
        candles = fetch_candles_4h(inst_id, start_ms)
        dataset["coins"][coin] = candles
        d0 = datetime.fromtimestamp(candles[0][0] / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if candles else "-"
        d1 = datetime.fromtimestamp(candles[-1][0] / 1000, tz=timezone.utc).strftime("%Y-%m-%d") if candles else "-"
        print(f"  ✅ {coin:<4} ({time.time()-t0:4.1f}s) | {len(candles):>4} barre 4H ({d0} -> {d1})")

    with open(OUTPUT_PATH, "w", encoding="utf-8") as fh:
        json.dump(dataset, fh)
    print(f"💾 Salvato {OUTPUT_PATH.name}\n")
    return dataset


def calc_atr(candles, period=14):
    n = len(candles)
    atr = [0.0] * n
    tr = [candles[0][2] - candles[0][3]]
    for i in range(1, n):
        h, l, pc = candles[i][2], candles[i][3], candles[i - 1][4]
        tr.append(max(h - l, abs(h - pc), abs(l - pc)))
    s = sum(tr[:period])
    for i in range(period, n):
        if i > period:
            s = s - (s / period) + tr[i]
        atr[i] = s / period
    return atr


def calc_ema(vals, period):
    k = 2.0 / (period + 1.0)
    out = [vals[0]]
    for v in vals[1:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def summarize_trades(trades):
    # trades: [(exit_ts, pnl_pct)]
    if not trades:
        return {"n": 0, "wr": 0.0, "avg": 0.0, "tot": 0.0, "pf": 0.0, "dd": 0.0}
    trades = sorted(trades, key=lambda x: x[0])
    pnls = [p for _, p in trades]
    wins = [p for p in pnls if p > 0]
    losses = [abs(p) for p in pnls if p <= 0]
    pf = (sum(wins) / sum(losses)) if losses else 5.0
    eq = peak = dd = 0.0
    for p in pnls:
        eq += p
        peak = max(peak, eq)
        dd = max(dd, peak - eq)
    return {
        "n": len(pnls),
        "wr": len(wins) / len(pnls) * 100.0,
        "avg": sum(pnls) / len(pnls),
        "tot": sum(pnls),
        "pf": pf,
        "dd": dd,
    }


def run_donchian(coins_data, split_ts, entry_n=30, exit_n=15, atr_sl=3.0, allow_short=True, ema_filter=False):
    train_t, blind_t = [], []

    for coin, candles in coins_data.items():
        n = len(candles)
        if n < 200:
            continue
        atr = calc_atr(candles, 14)
        closes = [c[4] for c in candles]
        ema20 = calc_ema(closes, 20)
        ema60 = calc_ema(closes, 60)

        pos = 0
        entry_px = 0.0
        entry_ts = 0
        sl_px = 0.0

        for i in range(max(entry_n, 65), n - 1):
            ts, o, h, l, c, _ = candles[i]
            next_o = candles[i + 1][1]
            a = atr[i]
            if a <= 0 or next_o <= 0:
                continue

            if pos != 0:
                # 1. Controllo SL intrabar (pessimistico)
                hit_sl = (pos == 1 and l <= sl_px) or (pos == -1 and h >= sl_px)
                if hit_sl:
                    ret = ((sl_px - entry_px) / entry_px * pos - ROUNDTRIP_COST) * 100.0
                    (train_t if entry_ts < split_ts else blind_t).append((ts, ret))
                    pos = 0
                    continue

                # 2. Trailing stop aggiornato a chiusura barra
                if pos == 1:
                    sl_px = max(sl_px, c - atr_sl * a)
                    exit_low = min(candles[k][3] for k in range(i - exit_n, i))
                    if c < exit_low:
                        ret = ((next_o - entry_px) / entry_px - ROUNDTRIP_COST) * 100.0
                        (train_t if entry_ts < split_ts else blind_t).append((candles[i + 1][0], ret))
                        pos = 0
                        continue
                else:
                    sl_px = min(sl_px, c + atr_sl * a)
                    exit_high = max(candles[k][2] for k in range(i - exit_n, i))
                    if c > exit_high:
                        ret = ((entry_px - next_o) / entry_px - ROUNDTRIP_COST) * 100.0
                        (train_t if entry_ts < split_ts else blind_t).append((candles[i + 1][0], ret))
                        pos = 0
                        continue

            if pos == 0:
                hi_n = max(candles[k][2] for k in range(i - entry_n, i))
                lo_n = min(candles[k][3] for k in range(i - entry_n, i))
                long_ok = c > hi_n and (not ema_filter or ema20[i] > ema60[i])
                short_ok = allow_short and c < lo_n and (not ema_filter or ema20[i] < ema60[i])

                if long_ok:
                    pos = 1
                    entry_px = next_o
                    entry_ts = candles[i + 1][0]
                    sl_px = entry_px - atr_sl * a
                elif short_ok:
                    pos = -1
                    entry_px = next_o
                    entry_ts = candles[i + 1][0]
                    sl_px = entry_px + atr_sl * a

    return summarize_trades(train_t), summarize_trades(blind_t)


def run_cross_sectional(coins_data, split_ts, lookback_bars=42, rebal_bars=12, top_k=2, long_only=False):
    # Allinea tutte le coin sulla stessa griglia temporale 4H
    ts_sets = [set(c[0] for c in arr) for arr in coins_data.values() if len(arr) > 500]
    common_ts = sorted(set.intersection(*ts_sets))
    maps = {coin: {c[0]: c for c in arr} for coin, arr in coins_data.items() if len(arr) > 500}
    coin_list = sorted(maps.keys())

    train_p, blind_p = [], []
    prev_w = {c: 0.0 for c in coin_list}

    for i in range(lookback_bars + 2, len(common_ts) - rebal_bars - 1, rebal_bars):
        sig_ts = common_ts[i]
        entry_ts = common_ts[i + 1]
        exit_ts = common_ts[i + 1 + rebal_bars]

        scores = []
        for c in coin_list:
            c_now = maps[c][sig_ts][4]
            c_old = maps[c][common_ts[i - lookback_bars]][4]
            if c_old <= 0:
                continue
            ret = (c_now - c_old) / c_old
            # Volatilità su lookback (risk-adjusted momentum)
            rets = []
            for k in range(i - lookback_bars + 1, i + 1):
                p0 = maps[c][common_ts[k - 1]][4]
                p1 = maps[c][common_ts[k]][4]
                if p0 > 0:
                    rets.append((p1 - p0) / p0)
            mean_r = sum(rets) / len(rets)
            vol = math.sqrt(sum((x - mean_r) ** 2 for x in rets) / len(rets))
            score = ret / max(vol, 0.005)
            scores.append((score, c))

        scores.sort(reverse=True)
        new_w = {c: 0.0 for c in coin_list}

        if long_only:
            # 100% allocato equamente sui migliori top_k (solo se momentum > 0)
            picks = [c for s, c in scores[:top_k] if s > 0]
            if picks:
                w = 1.0 / len(picks)
                for c in picks:
                    new_w[c] = w
        else:
            # Market Neutral: +50% sui migliori top_k, -50% sui peggiori top_k (1x lordo)
            w = 0.5 / top_k
            for _, c in scores[:top_k]:
                new_w[c] = w
            for _, c in scores[-top_k:]:
                new_w[c] = -w

        turnover = sum(abs(new_w[c] - prev_w[c]) for c in coin_list)
        cost = turnover * ONEWAY_COST

        gross = 0.0
        for c, w in new_w.items():
            if w == 0.0:
                continue
            p_in = maps[c][entry_ts][1]
            p_out = maps[c][exit_ts][1]
            gross += w * ((p_out - p_in) / p_in)

        net_pct = (gross - cost) * 100.0
        (train_p if entry_ts < split_ts else blind_p).append((exit_ts, net_pct))
        prev_w = new_w

    return summarize_trades(train_p), summarize_trades(blind_p)


def main():
    dataset = load_or_download()
    coins_data = dataset["coins"]

    all_ts = sorted(set.intersection(*(set(c[0] for c in arr) for arr in coins_data.values() if arr)))
    split_ts = all_ts[int(len(all_ts) * TRAIN_RATIO)]

    d_start = datetime.fromtimestamp(all_ts[0] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    d_split = datetime.fromtimestamp(split_ts / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
    d_end = datetime.fromtimestamp(all_ts[-1] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")

    print("=" * 116)
    print(f"🔬 BENCHMARK 4H (2 ANNI) | Train: {d_start} -> {d_split} (70%) | Blind: {d_split} -> {d_end} (30%) | Costo: 0.12% A/R")
    print("=" * 116)
    print(
        f"{'STRATEGIA':<38} | {'--- TRAIN (17 mesi) ---':<35} | {'--- BLIND (7 mesi MAI VISTI) ---':<35}"
    )
    print(
        f"{'':<38} | {'N':>4} {'WR%':>5} {'PF':>5} {'Tot%':>8} {'DD%':>7} | "
        f"{'N':>4} {'WR%':>5} {'PF':>5} {'Tot%':>8} {'DD%':>7}"
    )
    print("-" * 116)

    tests = [
        ("1. Donchian 30/15 L+S (ATR 3.0)", lambda: run_donchian(coins_data, split_ts, 30, 15, 3.0, True, False)),
        ("2. Donchian 42/20 L+S (ATR 3.5)", lambda: run_donchian(coins_data, split_ts, 42, 20, 3.5, True, False)),
        ("3. Donchian 30/15 SOLO LONG (ATR 3.0)", lambda: run_donchian(coins_data, split_ts, 30, 15, 3.0, False, False)),
        ("4. Donchian 42/20 + EMA20/60 L+S", lambda: run_donchian(coins_data, split_ts, 42, 20, 3.5, True, True)),
        ("5. XSec Mom Neutral 7g/2g (Top2/Bot2)", lambda: run_cross_sectional(coins_data, split_ts, 42, 12, 2, False)),
        ("6. XSec Mom Neutral 14g/3g (Top3/Bot3)", lambda: run_cross_sectional(coins_data, split_ts, 84, 18, 3, False)),
        ("7. XSec Mom Neutral 21g/4g (Top2/Bot2)", lambda: run_cross_sectional(coins_data, split_ts, 126, 24, 2, False)),
        ("8. XSec Mom SOLO LONG 14g/3g (Top3)", lambda: run_cross_sectional(coins_data, split_ts, 84, 18, 3, True)),
    ]

    for name, fn in tests:
        tr, bl = fn()
        flag = " ✅" if (bl["tot"] > 0 and bl["pf"] >= 1.20 and tr["pf"] >= 1.15) else ""
        print(
            f"{name:<38} | {tr['n']:>4} {tr['wr']:>5.1f} {tr['pf']:>5.2f} {tr['tot']:>+8.1f} {tr['dd']:>7.1f} | "
            f"{bl['n']:>4} {bl['wr']:>5.1f} {bl['pf']:>5.2f} {bl['tot']:>+8.1f} {bl['dd']:>7.1f}{flag}"
        )


if __name__ == "__main__":
    main()