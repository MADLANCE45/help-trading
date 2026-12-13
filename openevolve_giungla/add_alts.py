# add_alts.py — Aggiunge 6 altcoin volatili (60g) a ../dataset_15m.json senza riscaricare le vecchie
import json
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

NEW_COINS = ["AVAX", "LINK", "ADA", "NEAR", "ARB", "OP"]
DAYS = 65  # Copre con margine i 60 giorni di OI/Taker allineati
DATASET_PATH = Path(__file__).resolve().parent.parent / "dataset_15m.json"

BASE_URL = "https://www.okx.com"
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}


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


def fetch_candles_15m(inst_id: str, start_ms: int):
    by_ts = {}
    batch = fetch_json("/api/v5/market/candles", {"instId": inst_id, "bar": "15m", "limit": "100"})
    for row in batch:
        if len(row) >= 9 and row[8] == "1":
            ts = int(row[0])
            o, h, l, c = float(row[1]), float(row[2]), float(row[3]), float(row[4])
            vol_usd = float(row[7]) if float(row[7]) > 0 else float(row[6]) * c
            by_ts[ts] = [ts, o, h, l, c, round(vol_usd, 2)]

    oldest_ts = min(by_ts.keys()) if by_ts else int(time.time() * 1000)
    for _ in range(90):
        if oldest_ts <= start_ms:
            break
        time.sleep(0.11)
        batch = fetch_json(
            "/api/v5/market/history-candles",
            {"instId": inst_id, "bar": "15m", "limit": "100", "after": str(oldest_ts)},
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


def fetch_funding(inst_id: str, start_ms: int):
    by_ts = {}
    oldest_ts = None
    for _ in range(6):
        params = {"instId": inst_id, "limit": "100"}
        if oldest_ts is not None:
            params["after"] = str(oldest_ts)
        time.sleep(0.12)
        batch = fetch_json("/api/v5/public/funding-rate-history", params)
        if not batch:
            break
        bmin = oldest_ts if oldest_ts is not None else int(time.time() * 1000)
        for item in batch:
            ts = int(item["fundingTime"])
            rate = float(item.get("realizedRate") or item.get("fundingRate") or "0")
            if ts >= start_ms - 86_400_000:
                by_ts[ts] = [ts, round(rate, 8)]
            bmin = min(bmin, ts)
        if (oldest_ts is not None and bmin >= oldest_ts) or bmin <= start_ms:
            break
        oldest_ts = bmin
    return [by_ts[k] for k in sorted(by_ts.keys())]


def fetch_rubik(endpoint: str, inst_id: str, start_ms: int, mode: str):
    by_ts = {}
    end_ts = None
    for _ in range(25):
        params = {"instId": inst_id, "period": "1H", "limit": "100"}
        if mode == "taker":
            params["unit"] = "2"
        if end_ts is not None:
            params["end"] = str(end_ts)
        time.sleep(0.42)
        batch = fetch_json(endpoint, params)
        if not batch:
            break
        bmin = end_ts if end_ts is not None else int(time.time() * 1000)
        for row in batch:
            ts = int(row[0])
            if ts >= start_ms - 86_400_000:
                if mode == "oi" and len(row) >= 4:
                    by_ts[ts] = [ts, round(float(row[3]), 2)]
                elif mode == "taker" and len(row) >= 3:
                    sv, bv = float(row[1]), float(row[2])
                    tot = sv + bv
                    by_ts[ts] = [ts, round(bv / tot, 4) if tot > 0 else 0.5, round(tot, 2)]
            bmin = min(bmin, ts)
        if (end_ts is not None and bmin >= end_ts) or bmin <= start_ms:
            break
        end_ts = bmin - 1
    return [by_ts[k] for k in sorted(by_ts.keys())]


def main():
    with open(DATASET_PATH, "r", encoding="utf-8") as fh:
        dataset = json.load(fh)

    start_ms = int((time.time() - DAYS * 86400) * 1000)
    added = 0

    for coin in NEW_COINS:
        if coin in dataset["coins"]:
            print(f"⏭️ {coin} già presente, salto.")
            continue
        inst_id = f"{coin}-USDT-SWAP"
        t0 = time.time()
        print(f"🔄 Scarico {inst_id}...")
        candles = fetch_candles_15m(inst_id, start_ms)
        funding = fetch_funding(inst_id, start_ms)
        oi = fetch_rubik("/api/v5/rubik/stat/contracts/open-interest-history", inst_id, start_ms, "oi")
        taker = fetch_rubik("/api/v5/rubik/stat/taker-volume-contract", inst_id, start_ms, "taker")

        if len(candles) >= 5000 and len(oi) >= 1200 and len(taker) >= 1200:
            dataset["coins"][coin] = {
                "instId": inst_id,
                "candles15m": candles,
                "funding": funding,
                "oi1h": oi,
                "taker1h": taker,
            }
            added += 1
            print(f"✅ {coin:<4} aggiunta ({time.time()-t0:.1f}s) | 15m:{len(candles)} | Fund:{len(funding)} | OI:{len(oi)} | Taker:{len(taker)}")
        else:
            print(f"⚠️ {coin} scartata (copertura incompleta: 15m={len(candles)}, OI={len(oi)}, Taker={len(taker)})")

    if added > 0:
        with open(DATASET_PATH, "w", encoding="utf-8") as fh:
            json.dump(dataset, fh)
        print(f"\n💾 dataset_15m.json aggiornato! Coin totali: {list(dataset['coins'].keys())}")


if __name__ == "__main__":
    main()