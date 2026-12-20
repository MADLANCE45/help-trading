# paper_bot_xsec.py — Paper Trading Live su OKX per XSec V2 (#6: Liq>20M, T5, Keep9, Sm3, EqualWeight)
import argparse
from bisect import bisect_right
import csv
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import time
import urllib.error
import urllib.parse
import urllib.request

COINS = [
    "BTC", "ETH", "SOL", "XRP", "DOGE", "ADA", "AVAX", "LINK", "LTC", "BCH",
    "PEPE", "SHIB", "WIF", "BONK", "FLOKI", "ORDI", "SUI", "NEAR", "ARB", "OP",
    "TIA", "SEI", "INJ", "APT", "WLD", "FIL", "LDO", "UNI", "TON", "JUP", "PYTH", "ONDO",
]

# Parametri fissi della configurazione #6 (NON modificare durante il forward test)
TOP_K = 5
KEEP_K = 9
SMOOTH_BARS = 3
MIN_VOL_24H_USD = 20_000_000.0
REBAL_MIN_HOURS = 44.0      # Protezione contro doppi ribilanciamenti ravvicinati
DUST_DRIFT_PCT = 0.015      # Salta micro-aggiustamenti < 1.5% dell'equity su posizioni mantenute
TAKER_FEE_ONEWAY = 0.00045  # 0.045% per lato (0.09% A/R)

ONE_BAR_MS = 4 * 3_600_000
DAY_MS = 86_400_000
BASE_URL = "https://www.okx.com"
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "paper_xsec_state.json"
HISTORY_FILE = HERE / "paper_xsec_history.csv"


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


def fetch_tickers_swap() -> dict:
    """Singola chiamata API per ottenere bid/ask/mid reali di tutti i perpetual OKX."""
    rows = fetch_json("/api/v5/market/tickers", {"instType": "SWAP"})
    out = {}
    for r in rows:
        inst = r.get("instId", "")
        if not inst.endswith("-USDT-SWAP"):
            continue
        coin = inst.split("-")[0]
        try:
            bid = float(r.get("bidPx") or 0)
            ask = float(r.get("askPx") or 0)
            last = float(r.get("last") or 0)
            if bid > 0 and ask > 0:
                out[coin] = {"bid": bid, "ask": ask, "mid": (bid + ask) * 0.5, "last": last}
        except ValueError:
            continue
    return out


def fetch_candles_4h(inst_id: str) -> list:
    """Scarica ~190 candele 4H chiuse (sufficienti per Mom 14g, EMA42 e Z-Score funding 10g)."""
    by_ts = {}
    batch1 = fetch_json("/api/v5/market/candles", {"instId": inst_id, "bar": "4H", "limit": "100"})
    for row in batch1:
        if len(row) >= 9 and row[8] == "1":
            ts = int(row[0])
            o, h, l, c = float(row[1]), float(row[2]), float(row[3]), float(row[4])
            vol_usd = float(row[7]) if float(row[7]) > 0 else float(row[6]) * c
            by_ts[ts] = [ts, o, h, l, c, round(vol_usd, 2)]

    if by_ts:
        oldest_ts = min(by_ts.keys())
        time.sleep(0.11)
        batch2 = fetch_json(
            "/api/v5/market/history-candles",
            {"instId": inst_id, "bar": "4H", "limit": "100", "after": str(oldest_ts)},
        )
        for row in batch2:
            if len(row) >= 9 and row[8] == "1":
                ts = int(row[0])
                o, h, l, c = float(row[1]), float(row[2]), float(row[3]), float(row[4])
                vol_usd = float(row[7]) if float(row[7]) > 0 else float(row[6]) * c
                by_ts[ts] = [ts, o, h, l, c, round(vol_usd, 2)]

    return [by_ts[k] for k in sorted(by_ts.keys())]


def fetch_funding_history(inst_id: str, days_back: int = 16) -> list:
    """Scarica gli ultimi `days_back` giorni di funding rate regolati."""
    start_ms = int((time.time() - days_back * 86400) * 1000)
    by_ts = {}
    after_ts = None
    for _ in range(3):
        params = {"instId": inst_id, "limit": "100"}
        if after_ts is not None:
            params["after"] = str(after_ts)
        batch = fetch_json("/api/v5/public/funding-rate-history", params)
        if not batch:
            break
        bmin = None
        for row in batch:
            ft = int(row["fundingTime"])
            rate = float(row.get("realizedRate") or row.get("fundingRate") or "0")
            bmin = ft if bmin is None else min(bmin, ft)
            by_ts[ft] = rate
        if bmin is None or bmin <= start_ms or (after_ts is not None and bmin >= after_ts):
            break
        after_ts = bmin
        time.sleep(0.11)
    return [[k, by_ts[k]] for k in sorted(by_ts.keys())]


def calc_atr(candles, period=14):
    n = len(candles)
    atr = [0.0] * n
    if n <= period:
        return atr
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
    if not vals:
        return []
    k = 2.0 / (period + 1.0)
    out = [vals[0]]
    for v in vals[1:]:
        out.append(v * k + out[-1] * (1.0 - k))
    return out


def sum_funding_between(f_ts, f_vals, start_ts_excl, end_ts_incl):
    if not f_ts:
        return 0.0
    lo = bisect_right(f_ts, start_ts_excl)
    hi = bisect_right(f_ts, end_ts_incl)
    return sum(f_vals[lo:hi]) if hi > lo else 0.0


def build_features(candles, funding):
    n = len(candles)
    if n < 120:
        return None
    f_ts = [x[0] for x in funding]
    f_vals = [x[1] for x in funding]

    atr = calc_atr(candles, 14)
    closes = [c[4] for c in candles]
    vols = [c[5] for c in candles]
    ema42 = calc_ema(closes, 42)

    f24_series = [0.0] * n
    for i in range(n):
        bar_close = candles[i][0] + ONE_BAR_MS
        f24_series[i] = sum_funding_between(f_ts, f_vals, bar_close - DAY_MS, bar_close)

    feat_by_ts = {}
    for i in range(90, n):
        ts, o, h, l, c, vol = candles[i]
        a = atr[i]
        if a <= 0 or c <= 0:
            continue

        rng = h - l
        upper_wick = (h - max(o, c)) / rng if rng > 0 else 0.0
        vol_sma24 = sum(vols[i - 23 : i + 1]) / 24.0
        vol_ratio = vol / vol_sma24 if vol_sma24 > 0 else 1.0

        ret_84b = (c - closes[i - 84]) / closes[i - 84]
        rets = [(closes[k] - closes[k - 1]) / closes[k - 1] for k in range(i - 83, i + 1) if closes[k - 1] > 0]
        mean_r = sum(rets) / len(rets)
        vol_84 = max(math.sqrt(sum((x - mean_r) ** 2 for x in rets) / len(rets)), 0.005)

        f_24h = f24_series[i]
        f_eq8h = f_24h / 3.0
        win = f24_series[max(0, i - 59) : i + 1]
        fm = sum(win) / len(win)
        fs = math.sqrt(sum((x - fm) ** 2 for x in win) / len(win))
        f_z = (f_24h - fm) / fs if fs > 1e-6 else 0.0

        dist_ema42_atr = (c - ema42[i]) / a
        trap_score = (
            max(0.0, dist_ema42_atr - 2.0) * 0.35
            + max(0.0, f_z - 1.0) * 0.35
            + (0.60 if (upper_wick > 0.45 and vol_ratio > 1.8) else 0.0)
            + max(0.0, (f_eq8h * 100.0) - 0.025) * 8.0
        )

        feat_by_ts[ts] = {
            "c": c,
            "vol_usd_24h": sum(vols[i - 5 : i + 1]),
            "ret_84b": ret_84b,
            "vol_84": vol_84,
            "f_24h": f_24h,
            "trap_score": trap_score,
        }

    return {"candles": candles, "f_ts": f_ts, "f_vals": f_vals, "feat": feat_by_ts}


def z_norm(arr):
    m = sum(arr) / len(arr)
    s = math.sqrt(sum((x - m) ** 2 for x in arr) / len(arr))
    return [(x - m) / s if s > 1e-9 else 0.0 for x in arr]


def load_state() -> dict:
    if not STATE_FILE.exists():
        raise FileNotFoundError(
            "Stato paper non trovato. Inizializza prima con: python paper_bot_xsec.py --init --capital 300 --rebalance"
        )
    with open(STATE_FILE, "r", encoding="utf-8") as fh:
        return json.load(fh)


def save_state(state: dict):
    with open(STATE_FILE, "w", encoding="utf-8") as fh:
        json.dump(state, fh, indent=2)


def init_state(capital: float, leverage: float) -> dict:
    state = {
        "initial_capital": round(capital, 4),
        "leverage": leverage,
        "wallet_balance": round(capital, 4),
        "peak_equity": round(capital, 4),
        "max_dd_pct": 0.0,
        "last_rebalance_ts": 0,
        "rebalance_count": 0,
        "longs": [],
        "shorts": [],
        "positions": {},  # {coin: {"qty": signed_float, "entry_px": float}}
    }
    save_state(state)
    with open(HISTORY_FILE, "w", newline="", encoding="utf-8") as fh:
        writer = csv.writer(fh)
        writer.writerow([
            "timestamp_utc", "rebal_num", "equity", "period_pnl_pct", "cum_pnl_pct",
            "max_dd_pct", "funding_pnl", "fees_paid", "spread_cost", "turnover_pct", "longs", "shorts",
        ])
    print(f"✅ Portafoglio Paper inizializzato: {capital:.2f} € | Leva {leverage:.1f}x")
    return state


def calc_live_equity(state: dict, tickers: dict, funding_map: dict, now_ms: int):
    unreal = 0.0
    accrued_fund = 0.0
    rows = []
    last_ts = state["last_rebalance_ts"]

    for coin, pos in sorted(state["positions"].items()):
        qty = pos["qty"]
        epx = pos["entry_px"]
        tk = tickers.get(coin)
        mid = tk["mid"] if tk else epx
        upnl = qty * (mid - epx)
        unreal += upnl

        f_pnl = 0.0
        if last_ts > 0 and coin in funding_map:
            f_ts, f_vals = funding_map[coin]
            f_sum = sum_funding_between(f_ts, f_vals, last_ts, now_ms)
            f_pnl = -qty * mid * f_sum
            accrued_fund += f_pnl

        side_str = "LONG" if qty > 0 else "SHORT"
        pct = ((mid - epx) / epx * (1 if qty > 0 else -1)) * 100.0
        rows.append((coin, side_str, abs(qty) * mid, epx, mid, pct, upnl, f_pnl))

    equity = state["wallet_balance"] + unreal + accrued_fund
    return equity, unreal, accrued_fund, rows


def cmd_status():
    state = load_state()
    now_ms = int(time.time() * 1000)
    tickers = fetch_tickers_swap()

    funding_map = {}
    for coin in state["positions"]:
        fh = fetch_funding_history(f"{coin}-USDT-SWAP", days_back=10)
        funding_map[coin] = ([x[0] for x in fh], [x[1] for x in fh])
        time.sleep(0.11)

    eq, unreal, afund, rows = calc_live_equity(state, tickers, funding_map, now_ms)
    init_cap = state["initial_capital"]
    cum_pct = (eq / init_cap - 1.0) * 100.0
    hours_ago = (now_ms - state["last_rebalance_ts"]) / 3_600_000 if state["last_rebalance_ts"] else 0.0

    print("=" * 98)
    print(f"📊 PAPER STATUS XSec #6 | Equity: {eq:.2f} € ({cum_pct:+.2f}%) | MaxDD: {state['max_dd_pct']:.2f}% | Rebal #{state['rebalance_count']} ({hours_ago:.1f}h fa)")
    print(f"   Wallet realizzato: {state['wallet_balance']:.2f} € | Unrealized: {unreal:+.2f} € | Funding maturato: {afund:+.2f} €")
    print("=" * 98)
    print(f"   {'COIN':<6} {'SIDE':<6} {'NOZIONALE':>10} {'ENTRY':>12} {'LIVE MID':>12} {'MOVE%':>8} {'uPnL':>9} {'FUND':>8}")
    print("   " + "-" * 80)
    for coin, s, noz, epx, mid, pct, upnl, fpnl in rows:
        print(f"   {coin:<6} {s:<6} {noz:>9.2f}€ {epx:>12.5g} {mid:>12.5g} {pct:>+7.2f}% {upnl:>+8.2f}€ {fpnl:>+7.2f}€")


def cmd_rebalance(force: bool = False):
    state = load_state()
    now_ms = int(time.time() * 1000)

    if not force and state["last_rebalance_ts"] > 0:
        elapsed_h = (now_ms - state["last_rebalance_ts"]) / 3_600_000
        if elapsed_h < REBAL_MIN_HOURS:
            print(f"⏭️  Troppo presto: passate solo {elapsed_h:.1f}h (minimo {REBAL_MIN_HOURS:.0f}h). Usa --force per forzare.")
            return

    print(f"🔄 Scarico dati live 4H + Funding + Book Bid/Ask da OKX per {len(COINS)} coin...")
    tickers = fetch_tickers_swap()
    series_map = {}

    for coin in COINS:
        if coin not in tickers:
            continue
        inst_id = f"{coin}-USDT-SWAP"
        candles = fetch_candles_4h(inst_id)
        funding = fetch_funding_history(inst_id, days_back=16)
        built = build_features(candles, funding)
        if built:
            series_map[coin] = built
        time.sleep(0.11)

    if "BTC" not in series_map or len(series_map) < TOP_K * 2 + 2:
        raise RuntimeError("Dati insufficienti da OKX per calcolare la classifica.")

    # Ultime 3 candele 4H chiuse sincronizzate su BTC
    btc_ts = [c[0] for c in series_map["BTC"]["candles"]]
    ref_ts_list = btc_ts[-SMOOTH_BARS:]
    latest_ts = ref_ts_list[-1]

    raw_by_ts = {}
    for ts in ref_ts_list:
        active = []
        for c, sdata in series_map.items():
            f = sdata["feat"].get(ts)
            if f and f["vol_usd_24h"] >= MIN_VOL_24H_USD:
                active.append((c, f))
        if len(active) < TOP_K * 2 + 2:
            active = [
                (c, sdata["feat"][ts])
                for c, sdata in series_map.items()
                if ts in sdata["feat"] and sdata["feat"][ts]["vol_usd_24h"] >= 10_000_000.0
            ]
        if len(active) < TOP_K * 2:
            continue
        zm = z_norm([f["ret_84b"] / f["vol_84"] for _, f in active])
        zf = z_norm([f["f_24h"] for _, f in active])
        zt = z_norm([f["trap_score"] for _, f in active])
        raw_by_ts[ts] = {c: (0.60 * zm[k] - 0.25 * zf[k] - 0.25 * zt[k]) for k, (c, _) in enumerate(active)}

    if latest_ts not in raw_by_ts:
        raise RuntimeError("Nessuna barra recente valida con liquidità >= 20M$.")

    ranked_desc = []
    for c in raw_by_ts[latest_ts]:
        if c not in tickers:
            continue
        hist = [raw_by_ts[t][c] for t in ref_ts_list if t in raw_by_ts and c in raw_by_ts[t]]
        ranked_desc.append((sum(hist) / len(hist), c))
    ranked_desc.sort(key=lambda x: x[0], reverse=True)

    n_act = len(ranked_desc)
    rank_pos = {c: pos for pos, (_, c) in enumerate(ranked_desc)}

    # Isteresi di classifica (KEEP_K = 9)
    prev_longs = set(state["longs"])
    prev_shorts = set(state["shorts"])

    kept_l = sorted([c for c in prev_longs if c in rank_pos and rank_pos[c] < KEEP_K], key=lambda c: rank_pos[c])
    longs = kept_l[:TOP_K]
    l_set = set(longs)
    for _, c in ranked_desc:
        if len(longs) >= TOP_K:
            break
        if c not in l_set:
            longs.append(c)
            l_set.add(c)

    kept_s = sorted(
        [c for c in prev_shorts if c in rank_pos and c not in l_set and rank_pos[c] >= (n_act - KEEP_K)],
        key=lambda c: rank_pos[c],
        reverse=True,
    )
    shorts = kept_s[:TOP_K]
    s_set = set(shorts)
    for _, c in reversed(ranked_desc):
        if len(shorts) >= TOP_K:
            break
        if c not in l_set and c not in s_set:
            shorts.append(c)
            s_set.add(c)

    # 1. Regolamento Funding maturato sulle posizioni aperte
    funding_pnl_total = 0.0
    if state["last_rebalance_ts"] > 0:
        for coin, pos in state["positions"].items():
            if coin in series_map and coin in tickers:
                f_sum = sum_funding_between(
                    series_map[coin]["f_ts"], series_map[coin]["f_vals"], state["last_rebalance_ts"], now_ms
                )
                funding_pnl_total += -pos["qty"] * tickers[coin]["mid"] * f_sum
    state["wallet_balance"] += funding_pnl_total

    # Equity mark-to-market prima degli ordini di ribilanciamento
    prev_equity = state.get("last_equity", state["initial_capital"])
    equity_before = state["wallet_balance"] + sum(
        pos["qty"] * (tickers[c]["mid"] - pos["entry_px"])
        for c, pos in state["positions"].items()
        if c in tickers
    )

    # 2. Target pesi Equal Weight (50% Long / 50% Short x leva)
    lev = state["leverage"]
    target_w = {}
    for c in longs:
        target_w[c] = (0.50 / TOP_K) * lev
    for c in shorts:
        target_w[c] = -(0.50 / TOP_K) * lev

    # 3. Esecuzione paper su prezzi reali BID/ASK + Fee Taker 0.045%
    all_coins = sorted(set(state["positions"].keys()) | set(target_w.keys()))
    total_fees = 0.0
    total_spread = 0.0
    total_traded_notional = 0.0
    trade_logs = []

    for coin in all_coins:
        tk = tickers.get(coin)
        if not tk:
            continue
        mid, bid, ask = tk["mid"], tk["bid"], tk["ask"]
        old_pos = state["positions"].get(coin)
        old_qty = old_pos["qty"] if old_pos else 0.0
        old_epx = old_pos["entry_px"] if old_pos else 0.0

        tw = target_w.get(coin, 0.0)
        target_noz = equity_before * tw
        cur_noz = old_qty * mid

        # Salta micro-ribilanciamenti di polvere sulle coin confermate nella stessa direzione
        if old_qty != 0.0 and tw != 0.0 and (old_qty * tw > 0):
            if abs(target_noz - cur_noz) / max(equity_before, 1e-9) < DUST_DRIFT_PCT:
                continue

        target_qty = target_noz / mid if tw != 0.0 else 0.0
        dq = target_qty - old_qty
        if abs(dq * mid) < 0.10:
            continue

        exec_px = ask if dq > 0 else bid
        notional_traded = abs(dq) * exec_px
        fee = notional_traded * TAKER_FEE_ONEWAY
        spread = abs(dq) * abs(exec_px - mid)

        total_fees += fee
        total_spread += spread
        total_traded_notional += notional_traded

        realized = 0.0
        if old_qty == 0.0 or (old_qty * dq > 0):
            new_qty = old_qty + dq
            new_epx = (abs(old_qty) * old_epx + abs(dq) * exec_px) / abs(new_qty)
            state["positions"][coin] = {"qty": new_qty, "entry_px": new_epx}
        elif abs(dq) <= abs(old_qty):
            side_old = 1.0 if old_qty > 0 else -1.0
            realized = abs(dq) * (exec_px - old_epx) * side_old
            rem_qty = old_qty + dq
            if abs(rem_qty * mid) < 0.10:
                state["positions"].pop(coin, None)
            else:
                state["positions"][coin] = {"qty": rem_qty, "entry_px": old_epx}
        else:
            side_old = 1.0 if old_qty > 0 else -1.0
            realized = abs(old_qty) * (exec_px - old_epx) * side_old
            state["positions"][coin] = {"qty": target_qty, "entry_px": exec_px}

        state["wallet_balance"] += realized - fee
        action = "BUY " if dq > 0 else "SELL"
        trade_logs.append(f"   {action} {coin:<5} | ΔNoz: {notional_traded:>6.2f}€ @ {exec_px:.5g} (Fee {fee:.3f}€, Sprd {spread:.3f}€)")

    equity_after = state["wallet_balance"] + sum(
        pos["qty"] * (tickers[c]["mid"] - pos["entry_px"])
        for c, pos in state["positions"].items()
        if c in tickers
    )

    period_pnl_pct = ((equity_after / prev_equity) - 1.0) * 100.0 if state["rebalance_count"] > 0 else 0.0
    cum_pnl_pct = ((equity_after / state["initial_capital"]) - 1.0) * 100.0
    turnover_pct = (total_traded_notional / max(equity_before, 1e-9)) * 100.0

    state["peak_equity"] = max(state["peak_equity"], equity_after)
    dd_now = (state["peak_equity"] - equity_after) / state["peak_equity"] * 100.0
    state["max_dd_pct"] = max(state["max_dd_pct"], dd_now)
    state["last_equity"] = round(equity_after, 4)
    state["last_rebalance_ts"] = now_ms
    state["rebalance_count"] += 1
    state["longs"] = longs
    state["shorts"] = shorts
    save_state(state)

    ts_iso = datetime.fromtimestamp(now_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
    with open(HISTORY_FILE, "a", newline="", encoding="utf-8") as fh:
        csv.writer(fh).writerow([
            ts_iso, state["rebalance_count"], f"{equity_after:.4f}", f"{period_pnl_pct:.3f}",
            f"{cum_pnl_pct:.3f}", f"{state['max_dd_pct']:.3f}", f"{funding_pnl_total:.4f}",
            f"{total_fees:.4f}", f"{total_spread:.4f}", f"{turnover_pct:.2f}",
            "|".join(longs), "|".join(shorts),
        ])

    print("=" * 96)
    print(f"🚀 REBALANCE PAPER #{state['rebalance_count']} ({ts_iso} UTC) | Coin idonee (>20M$): {n_act}")
    print(f"   Equity: {equity_after:.2f} € | Periodo: {period_pnl_pct:+.2f}% | Cumulato: {cum_pnl_pct:+.2f}% | MaxDD: {state['max_dd_pct']:.2f}%")
    print(f"   Funding: {funding_pnl_total:+.3f} € | Fee Taker: -{total_fees:.3f} € | Spread reale: -{total_spread:.3f} € | Turnover: {turnover_pct:.1f}%")
    print(f"   🟢 LONG  (5): {', '.join(longs)}")
    print(f"   🔴 SHORT (5): {', '.join(shorts)}")
    print("-" * 96)
    for line in trade_logs:
        print(line)
    print("=" * 96)


def main():
    parser = argparse.ArgumentParser(description="Paper Trading Live XSec #6 su OKX")
    parser.add_argument("--init", action="store_true", help="Inizializza un nuovo portafoglio paper")
    parser.add_argument("--capital", type=float, default=300.0, help="Capitale iniziale simulato in €/$ (default 300)")
    parser.add_argument("--leverage", type=float, default=1.0, help="Leva lorda (consigliato 1.0)")
    parser.add_argument("--rebalance", action="store_true", help="Esegue il ribilanciamento ogni 48h")
    parser.add_argument("--force", action="store_true", help="Forza il ribilanciamento ignorando il blocco 44h")
    parser.add_argument("--status", action="store_true", help="Mostra lo stato live Mark-to-Market senza tradare")
    args = parser.parse_args()

    if args.init:
        init_state(args.capital, args.leverage)
    if args.rebalance:
        cmd_rebalance(force=args.force)
    elif args.status:
        cmd_status()
    elif not args.init:
        parser.print_help()


if __name__ == "__main__":
    main()