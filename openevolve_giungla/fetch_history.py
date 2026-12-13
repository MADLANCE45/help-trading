# fetch_history.py — Scarica 6 mesi di 15m OHLCV + Funding + OI (1H) + Taker Volume (1H) da OKX
# Output: ../dataset_15m.json (0€, zero API key)
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

COINS = ["BTC", "ETH", "SOL", "DOGE", "XRP", "SUI"]
DAYS = 180
OUTPUT_PATH = Path(__file__).resolve().parent.parent / "dataset_15m.json"

BASE_URL = "https://www.okx.com"
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
    "Accept": "application/json",
}


def fetch_json(endpoint: str, params: dict, retries: int = 4):
    qs = urllib.parse.urlencode(params)
    url = f"{BASE_URL}{endpoint}?{qs}"
    for attempt in range(retries):
        req = urllib.request.Request(url, headers=HEADERS)
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                body = json.loads(resp.read().decode("utf-8"))
                if body.get("code") == "0":
                    return body.get("data", [])
                # Rate limit o errore temporaneo OKX
                if body.get("code") in ("50011", "50013"):
                    time.sleep(1.5 * (attempt + 1))
                    continue
                return []
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError):
            time.sleep(1.2 * (attempt + 1))
    return []


def fetch_candles_15m(inst_id: str, start_ms: int):
    by_ts = {}

    # Primo blocco più recente
    batch = fetch_json("/api/v5/market/candles", {"instId": inst_id, "bar": "15m", "limit": "100"})
    for row in batch:
        if len(row) >= 9 and row[8] == "1":
            ts = int(row[0])
            o, h, l, c = float(row[1]), float(row[2]), float(row[3]), float(row[4])
            vol_usd = float(row[7]) if float(row[7]) > 0 else float(row[6]) * c
            by_ts[ts] = [ts, o, h, l, c, round(vol_usd, 2)]

    oldest_ts = min(by_ts.keys()) if by_ts else int(time.time() * 1000)
    pages = 0

    while oldest_ts > start_ms and pages < 220:
        pages += 1
        time.sleep(0.11)  # Limite OKX history-candles: 20 req / 2s
        batch = fetch_json(
            "/api/v5/market/history-candles",
            {"instId": inst_id, "bar": "15m", "limit": "100", "after": str(oldest_ts)},
        )
        if not batch:
            break

        batch_min = oldest_ts
        for row in batch:
            if len(row) >= 9 and row[8] == "1":
                ts = int(row[0])
                if ts < start_ms:
                    batch_min = min(batch_min, ts)
                    continue
                o, h, l, c = float(row[1]), float(row[2]), float(row[3]), float(row[4])
                vol_usd = float(row[7]) if float(row[7]) > 0 else float(row[6]) * c
                by_ts[ts] = [ts, o, h, l, c, round(vol_usd, 2)]
                batch_min = min(batch_min, ts)

        if batch_min >= oldest_ts:
            break
        oldest_ts = batch_min
        if pages % 40 == 0:
            print(f"    ... {inst_id}: {len(by_ts)} candele 15m scaricate")

    return [by_ts[k] for k in sorted(by_ts.keys())]


def fetch_funding_history(inst_id: str, start_ms: int):
    by_ts = {}
    oldest_ts = None
    pages = 0

    while pages < 15:
        pages += 1
        params = {"instId": inst_id, "limit": "100"}
        if oldest_ts is not None:
            params["after"] = str(oldest_ts)
        time.sleep(0.12)
        batch = fetch_json("/api/v5/public/funding-rate-history", params)
        if not batch:
            break

        batch_min = oldest_ts if oldest_ts is not None else int(time.time() * 1000)
        for item in batch:
            ts = int(item["fundingTime"])
            rate_str = item.get("realizedRate") or item.get("fundingRate") or "0"
            rate = float(rate_str)
            if ts >= start_ms - 86_400_000:
                by_ts[ts] = [ts, round(rate, 8)]
            batch_min = min(batch_min, ts)

        if (oldest_ts is not None and batch_min >= oldest_ts) or batch_min <= start_ms:
            break
        oldest_ts = batch_min

    return [by_ts[k] for k in sorted(by_ts.keys())]


def fetch_rubik_1h(endpoint: str, inst_id: str, start_ms: int, mode: str):
    """Scarica serie orarie Rubik (OI o Taker Buy/Sell) fin dove OKX mantiene lo storico."""
    by_ts = {}
    end_ts = None
    pages = 0

    while pages < 50:
        pages += 1
        params = {"instId": inst_id, "period": "1H", "limit": "100"}
        if mode == "taker":
            params["unit"] = "2"  # Valore in USD
        if end_ts is not None:
            params["end"] = str(end_ts)

        time.sleep(0.42)  # Limite OKX rubik: 5 req / 2s
        batch = fetch_json(endpoint, params)
        if not batch:
            break

        batch_min = end_ts if end_ts is not None else int(time.time() * 1000)
        for row in batch:
            ts = int(row[0])
            if ts >= start_ms - 86_400_000:
                if mode == "oi" and len(row) >= 4:
                    by_ts[ts] = [ts, round(float(row[3]), 2)]  # oiUsd
                elif mode == "taker" and len(row) >= 3:
                    sell_v, buy_v = float(row[1]), float(row[2])
                    tot = sell_v + buy_v
                    ratio = round(buy_v / tot, 4) if tot > 0 else 0.5
                    by_ts[ts] = [ts, ratio, round(tot, 2)]
            batch_min = min(batch_min, ts)

        if (end_ts is not None and batch_min >= end_ts) or batch_min <= start_ms:
            break
        end_ts = batch_min - 1

    return [by_ts[k] for k in sorted(by_ts.keys())]


def fmt_date(ts_ms: int) -> str:
    return datetime.fromtimestamp(ts_ms / 1000, tz=timezone.utc).strftime("%Y-%m-%d")


def main():
    start_ms = int((time.time() - DAYS * 86400) * 1000)
    dataset = {
        "generatedAt": datetime.now(timezone.utc).isoformat(),
        "source": "OKX_SWAP_PUBLIC",
        "interval": "15m",
        "daysRequested": DAYS,
        "coins": {},
    }

    print("=" * 72)
    print(f"📥 DOWNLOAD STORICO {DAYS} GIORNI (15m + Funding + OI 1H + TakerVol 1H)")
    print(f"🪙 Coin: {', '.join(COINS)}")
    print("=" * 72)

    for coin in COINS:
        inst_id = f"{coin}-USDT-SWAP"
        t0 = time.time()
        print(f"\n🔄 Scarico {inst_id}...")
        candles = fetch_candles_15m(inst_id, start_ms)
        funding = fetch_funding_history(inst_id, start_ms)
        oi = fetch_rubik_1h("/api/v5/rubik/stat/contracts/open-interest-history", inst_id, start_ms, "oi")
        taker = fetch_rubik_1h("/api/v5/rubik/stat/taker-volume-contract", inst_id, start_ms, "taker")

        dataset["coins"][coin] = {
            "instId": inst_id,
            "candles15m": candles,  # [ts, o, h, l, c, volUsd]
            "funding": funding,     # [ts, rate]
            "oi1h": oi,             # [ts, oiUsd]
            "taker1h": taker,       # [ts, buyRatio, totalUsd]
        }

        if candles:
            span = f"{fmt_date(candles[0][0])} -> {fmt_date(candles[-1][0])}"
            # Conta quante volte nei successivi 16 bar (4h) il prezzo si è mosso >= 1.5%
            waves_15 = 0
            for i in range(len(candles) - 16):
                c0 = candles[i][4]
                max_h = max(candles[j][2] for j in range(i + 1, i + 17))
                min_l = min(candles[j][3] for j in range(i + 1, i + 17))
                if max((max_h - c0) / c0, (c0 - min_l) / c0) >= 0.015:
                    waves_15 += 1
            wave_pct = waves_15 / max(1, len(candles) - 16) * 100
        else:
            span = "VUOTO"
            wave_pct = 0.0

        oi_span = f"{(oi[-1][0] - oi[0][0]) / 86_400_000:.0f}g" if len(oi) >= 2 else "0g"
        tk_span = f"{(taker[-1][0] - taker[0][0]) / 86_400_000:.0f}g" if len(taker) >= 2 else "0g"
        print(
            f"✅ {coin:<4} ({time.time() - t0:4.1f}s) | 15m: {len(candles):>5} ({span}) | "
            f"Fund: {len(funding):>3} | OI_1H: {len(oi):>4} ({oi_span}) | "
            f"Taker_1H: {len(taker):>4} ({tk_span}) | Onde 4h>=1.5%: {wave_pct:.1f}%"
        )

    with open(OUTPUT_PATH, "w", encoding="utf-8") as fh:
        json.dump(dataset, fh)

    size_mb = OUTPUT_PATH.stat().st_size / (1024 * 1024)
    print("\n" + "=" * 72)
    print(f"💾 Salvato {OUTPUT_PATH.name} ({size_mb:.2f} MB) pronto per OpenEvolve!")
    print("=" * 72)


if __name__ == "__main__":
    main()