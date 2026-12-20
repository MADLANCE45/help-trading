# paper_bot_xsec_ai.py — A/B Test Bot B: XSec #6 + DeepSeek V4.1 Flash 1214 Risk-Veto (Live Web + RSS)
import argparse
from bisect import bisect_right
import csv
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET

COINS = [
    "BTC", "ETH", "SOL", "XRP", "DOGE", "ADA", "AVAX", "LINK", "LTC", "BCH",
    "PEPE", "SHIB", "WIF", "BONK", "FLOKI", "ORDI", "SUI", "NEAR", "ARB", "OP",
    "TIA", "SEI", "INJ", "APT", "WLD", "FIL", "LDO", "UNI", "TON", "JUP", "PYTH", "ONDO",
]

COIN_ALIASES = {
    "BTC": ["bitcoin", "btc"], "ETH": ["ethereum", "eth"], "SOL": ["solana", "sol"],
    "XRP": ["ripple", "xrp"], "DOGE": ["dogecoin", "doge"], "ADA": ["cardano", "ada"],
    "AVAX": ["avalanche", "avax"], "LINK": ["chainlink", "link"], "LTC": ["litecoin", "ltc"],
    "BCH": ["bitcoin cash", "bch"], "PEPE": ["pepe"], "SHIB": ["shiba", "shib"],
    "WIF": ["dogwifhat", "wif"], "BONK": ["bonk"], "FLOKI": ["floki"],
    "ORDI": ["ordi", "ordinals"], "SUI": ["sui"], "NEAR": ["near protocol", "near"],
    "ARB": ["arbitrum", "arb"], "OP": ["optimism", " op "], "TIA": ["celestia", "tia"],
    "SEI": ["sei network", " sei "], "INJ": ["injective", "inj"], "APT": ["aptos", "apt"],
    "WLD": ["worldcoin", "world network", "wld"], "FIL": ["filecoin", "fil"],
    "LDO": ["lido", "ldo"], "UNI": ["uniswap", "uni"], "TON": ["toncoin", "ton"],
    "JUP": ["jupiter", "jup"], "PYTH": ["pyth"], "ONDO": ["ondo"],
}

RSS_FEEDS = [
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("Cointelegraph", "https://cointelegraph.com/rss"),
    ("Decrypt", "https://decrypt.co/feed"),
    ("CryptoSlate", "https://cryptoslate.com/feed/"),
]

# Parametri fissi strategia #6 (identici a Bot A per confronto A/B pulito)
TOP_K = 5
KEEP_K = 9
SMOOTH_BARS = 3
MIN_VOL_24H_USD = 20_000_000.0
REBAL_MIN_HOURS = 44.0
DUST_DRIFT_PCT = 0.015
TAKER_FEE_ONEWAY = 0.00045

# Configurazione AI Guardrail (DeepSeek V4.1 Flash 1214 su OpenRouter)
DEFAULT_MODEL = "deepseek/deepseek-v4.1-flash-1214"
FALLBACK_MODELS = [
    "google/gemini-2.5-flash",
    "openai/gpt-4o-mini",
]
MAX_VETOES_PER_SIDE = 2
MAX_BUDGET_USD = 7.50
WEB_SEARCH_COST_USD = 0.001  # Parallel fast mode ($1 / 1,000 req)

ONE_BAR_MS = 4 * 3_600_000
DAY_MS = 86_400_000
OKX_BASE = "https://www.okx.com"
OR_URL = "https://openrouter.ai/api/v1/chat/completions"
HEADERS = {"User-Agent": "Mozilla/5.0", "Accept": "application/json"}

HERE = Path(__file__).resolve().parent
STATE_FILE = HERE / "paper_xsec_ai_state.json"
HISTORY_FILE = HERE / "paper_xsec_ai_history.csv"
DECISIONS_FILE = HERE / "paper_xsec_ai_decisions.jsonl"


def get_openrouter_key() -> str:
    key = os.environ.get("OPENROUTER_API_KEY", "").strip()
    if key:
        return key
    for env_path in (HERE / ".env", HERE.parent / ".env"):
        if env_path.exists():
            for line in env_path.read_text(encoding="utf-8", errors="ignore").splitlines():
                line = line.strip()
                if line.startswith("OPENROUTER_API_KEY="):
                    return line.split("=", 1)[1].strip().strip('"').strip("'")
    return ""


def fetch_okx_json(endpoint: str, params: dict, retries: int = 4):
    url = f"{OKX_BASE}{endpoint}?{urllib.parse.urlencode(params)}"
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
    rows = fetch_okx_json("/api/v5/market/tickers", {"instType": "SWAP"})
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
    by_ts = {}
    batch1 = fetch_okx_json("/api/v5/market/candles", {"instId": inst_id, "bar": "4H", "limit": "100"})
    for row in batch1:
        if len(row) >= 9 and row[8] == "1":
            ts = int(row[0])
            o, h, l, c = float(row[1]), float(row[2]), float(row[3]), float(row[4])
            vol_usd = float(row[7]) if float(row[7]) > 0 else float(row[6]) * c
            by_ts[ts] = [ts, o, h, l, c, round(vol_usd, 2)]

    if by_ts:
        oldest_ts = min(by_ts.keys())
        time.sleep(0.11)
        batch2 = fetch_okx_json(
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
    start_ms = int((time.time() - days_back * 86400) * 1000)
    by_ts = {}
    after_ts = None
    for _ in range(3):
        params = {"instId": inst_id, "limit": "100"}
        if after_ts is not None:
            params["after"] = str(after_ts)
        batch = fetch_okx_json("/api/v5/public/funding-rate-history", params)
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

        ret_6b = (c - closes[i - 6]) / closes[i - 6]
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
            "ret_6b": ret_6b,
            "ret_84b": ret_84b,
            "vol_84": vol_84,
            "f_24h": f_24h,
            "f_z": f_z,
            "trap_score": trap_score,
        }

    return {"candles": candles, "f_ts": f_ts, "f_vals": f_vals, "feat": feat_by_ts}


def z_norm(arr):
    m = sum(arr) / len(arr)
    s = math.sqrt(sum((x - m) ** 2 for x in arr) / len(arr))
    return [(x - m) / s if s > 1e-9 else 0.0 for x in arr]


def fetch_rss_headlines(target_coins: list) -> list:
    """Raccoglie titoli freschi da feed RSS crypto pubblici filtrando sulle coin candidate."""
    matched = []
    seen_titles = set()
    alias_pairs = [(c, COIN_ALIASES.get(c, [c.lower()])) for c in target_coins]

    for source_name, feed_url in RSS_FEEDS:
        try:
            req = urllib.request.Request(feed_url, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                xml_bytes = resp.read()
            root = ET.fromstring(xml_bytes)
            for item in root.findall(".//item")[:40]:
                title = (item.findtext("title") or "").strip()
                pub = (item.findtext("pubDate") or "").strip()
                if not title or title in seen_titles:
                    continue
                low = f" {title.lower()} "
                hits = []
                for coin, aliases in alias_pairs:
                    for al in aliases:
                        if re.search(rf"(?<![a-z0-9]){re.escape(al.strip())}(?![a-z0-9])", low):
                            hits.append(coin)
                            break
                if hits:
                    seen_titles.add(title)
                    matched.append(f"[{source_name} | {pub[:22]}] ({','.join(hits)}) {title}")
        except Exception:
            continue

    return matched[:25]


def extract_json_object(text: str) -> dict:
    cleaned = re.sub(r"```(?:json)?", "", text or "", flags=re.IGNORECASE).replace("```", "").strip()
    start = cleaned.find("{")
    end = cleaned.rfind("}")
    if start == -1 or end == -1 or end <= start:
        raise ValueError("Nessun oggetto JSON valido nella risposta AI.")
    return json.loads(cleaned[start : end + 1])


def call_openrouter(api_key: str, model: str, messages: list, use_web_plugin: bool = True) -> dict:
    payload = {
        "model": model,
        "messages": messages,
        "temperature": 0.1,
        "max_tokens": 750,
    }
    if use_web_plugin:
        payload["plugins"] = [
            {"id": "web", "engine": "parallel", "mode": "fast", "max_results": 8}
        ]

    data = json.dumps(payload).encode("utf-8")
    req = urllib.request.Request(
        OR_URL,
        data=data,
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/MADLANCE45/help-trading",
            "X-Title": "XSec6-DeepSeek-RiskVeto",
        },
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=45) as resp:
        return json.loads(resp.read().decode("utf-8"))


def run_deepseek_veto(
    longs: list,
    shorts: list,
    series_map: dict,
    latest_ts: int,
    state: dict,
) -> dict:
    """
    Interroga DeepSeek V4.1 Flash 1214 per un filtro VETO conservativo.
    Ritorna sempre un dict valido; in caso di errore o budget esaurito fa fallback sicuro a 0 veti.
    """
    result = {
        "used": False,
        "web_grounded": False,
        "model": os.environ.get("DEEPSEEK_MODEL", DEFAULT_MODEL),
        "veto_longs": {},   # {coin: reason}
        "veto_shorts": {},  # {coin: reason}
        "market_note": "",
        "cost_usd": 0.0,
        "error": "",
    }

    api_key = get_openrouter_key()
    if not api_key:
        result["error"] = "OPENROUTER_API_KEY non configurata: procedo senza veto AI."
        return result

    if state.get("ai_spend_usd", 0.0) >= MAX_BUDGET_USD:
        result["error"] = f"Budget AI cap raggiunto (${MAX_BUDGET_USD:.2f}): procedo senza veto AI."
        return result

    candidates = longs + shorts
    headlines = fetch_rss_headlines(candidates)

    def fmt_coin_metrics(coin_list):
        lines = []
        for c in coin_list:
            f = series_map[c]["feat"][latest_ts]
            lines.append(
                f"- {c}: ret24h={f['ret_6b']*100:+.1f}%, ret14d={f['ret_84b']*100:+.1f}%, "
                f"fund24h={f['f_24h']*100:+.3f}%, fundZ={f['f_z']:+.2f}, trap={f['trap_score']:.2f}"
            )
        return "\n".join(lines)

    today_utc = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")
    rss_block = "\n".join(headlines) if headlines else "(Nessun titolo RSS diretto sulle coin candidate)"

    system_prompt = (
        "Sei un Risk Officer quantitativo per una strategia crypto market-neutral (5 Long / 5 Short ogni 48h). "
        "Il tuo UNICO ruolo è un filtro di VETO emergenziale basato su fatti verificati delle ultime 48 ore. "
        "DEFAULT = NESSUN VETO (liste vuote). NON mettere mai veto per normale volatilità di prezzo, opinioni di analisti, "
        "analisi tecnica generica o sentiment macro generico.\n"
        "Regole asimmetriche rigide:\n"
        "1) Metti VETO su un LONG SOLO se c'è un evento critico di crollo improvviso: hack/exploit attivo, "
        "delisting o sospensione su exchange major, causa legale/arresto improvviso, depeg/insolvenza, o token unlock anomalo imminente (>5% supply).\n"
        "2) Metti VETO su uno SHORT SOLO se c'è un catalizzatore improvviso da short-squeeze: listing a sorpresa su exchange Tier-1, "
        "approvazione ETF spot, annuncio ufficiale di buyback/burn massiccio o partnership istituzionale di primo piano appena uscita.\n"
        f"3) Massimo {MAX_VETOES_PER_SIDE} veti per lato. Rispondi ESCLUSIVAMENTE con JSON puro senza testo extra:\n"
        '{"veto_longs":[{"coin":"TICKER","severity":"CRITICAL|HIGH","reason":"fatto breve e fonte"}],'
        '"veto_shorts":[{"coin":"TICKER","severity":"CRITICAL|HIGH","reason":"fatto breve e fonte"}],'
        '"market_note":"1 frase sintetica sul regime di rischio attuale"}'
    )

    user_prompt = (
        f"Data attuale: {today_utc}\n\n"
        f"CANDIDATE LONG (controlla solo rischi critici di crollo / hack / delisting nelle ultime 48h):\n"
        f"{fmt_coin_metrics(longs)}\n\n"
        f"CANDIDATE SHORT (controlla solo catalizzatori improvvisi da short-squeeze nelle ultime 48h):\n"
        f"{fmt_coin_metrics(shorts)}\n\n"
        f"ULTIMI TITOLI RSS RACCOLTI:\n{rss_block}\n\n"
        "Verifica se una delle 10 coin ha notizie critiche reali delle ultime 48 ore e restituisci il JSON."
    )

    messages = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_prompt},
    ]

    primary_model = result["model"]
    model_chain = [primary_model] + [m for m in FALLBACK_MODELS if m != primary_model]

    resp = None
    errors = []
    for candidate_model in model_chain:
        for use_web in (True, False):
            try:
                resp = call_openrouter(api_key, candidate_model, messages, use_web_plugin=use_web)
                result["model"] = resp.get("model") or candidate_model
                result["web_grounded"] = use_web
                break
            except Exception as exc:
                errors.append(f"{candidate_model}(web={use_web}): {exc}")
        if resp is not None:
            break

    if resp is None:
        result["error"] = "Tutti i modelli AI hanno fallito: " + " | ".join(errors[-2:])
        return result
    if errors:
        result["error"] = f"Fallback attivato su {result['model']} ({errors[0]})"

    try:
        content = resp["choices"][0]["message"]["content"]
        usage = resp.get("usage", {})
        p_tok = int(usage.get("prompt_tokens", 0))
        c_tok = int(usage.get("completion_tokens", 0))
        # Stima prudenziale: $0.034/M input + $0.48/M output + $0.001 web search
        est_cost = (p_tok / 1_000_000.0) * 0.034 + (c_tok / 1_000_000.0) * 0.48
        if result["web_grounded"]:
            est_cost += WEB_SEARCH_COST_USD
        if isinstance(usage.get("cost"), (int, float)):
            est_cost = float(usage["cost"])

        parsed = extract_json_object(content)
        valid_longs = set(longs)
        valid_shorts = set(shorts)

        for entry in parsed.get("veto_longs", []) or []:
            c = str(entry.get("coin", "")).upper().strip()
            sev = str(entry.get("severity", "")).upper().strip()
            reason = str(entry.get("reason", "")).strip()
            if c in valid_longs and sev in ("CRITICAL", "HIGH") and reason and len(result["veto_longs"]) < MAX_VETOES_PER_SIDE:
                result["veto_longs"][c] = f"[{sev}] {reason}"

        for entry in parsed.get("veto_shorts", []) or []:
            c = str(entry.get("coin", "")).upper().strip()
            sev = str(entry.get("severity", "")).upper().strip()
            reason = str(entry.get("reason", "")).strip()
            if c in valid_shorts and sev in ("CRITICAL", "HIGH") and reason and len(result["veto_shorts"]) < MAX_VETOES_PER_SIDE:
                result["veto_shorts"][c] = f"[{sev}] {reason}"

        result["market_note"] = str(parsed.get("market_note", "")).strip()[:500]
        result["cost_usd"] = round(est_cost, 6)
        result["used"] = True

        # Salva audit completo su JSONL
        audit = {
            "timestamp_utc": today_utc,
            "model": result["model"],
            "web_grounded": result["web_grounded"],
            "prompt_tokens": p_tok,
            "completion_tokens": c_tok,
            "cost_usd": result["cost_usd"],
            "raw_longs": longs,
            "raw_shorts": shorts,
            "veto_longs": result["veto_longs"],
            "veto_shorts": result["veto_shorts"],
            "market_note": result["market_note"],
            "rss_count": len(headlines),
        }
        with open(DECISIONS_FILE, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(audit, ensure_ascii=False) + "\n")

    except Exception as exc_parse:
        result["error"] = f"Errore parsing risposta DeepSeek: {exc_parse}"

    return result


def apply_vetoes(longs: list, shorts: list, ranked_desc: list, veto_longs: dict, veto_shorts: dict):
    """Rimuove le coin vetate e promuove in modo deterministico le riserve migliori in classifica."""
    blocked_l = set(veto_longs.keys())
    blocked_s = set(veto_shorts.keys())

    final_longs = [c for c in longs if c not in blocked_l]
    l_set = set(final_longs)
    for _, c in ranked_desc:
        if len(final_longs) >= TOP_K:
            break
        if c not in l_set and c not in blocked_l and c not in shorts:
            final_longs.append(c)
            l_set.add(c)

    final_shorts = [c for c in shorts if c not in blocked_s and c not in l_set]
    s_set = set(final_shorts)
    for _, c in reversed(ranked_desc):
        if len(final_shorts) >= TOP_K:
            break
        if c not in s_set and c not in l_set and c not in blocked_s:
            final_shorts.append(c)
            s_set.add(c)

    return final_longs, final_shorts


def load_state() -> dict:
    if not STATE_FILE.exists():
        raise FileNotFoundError(
            "Stato AI paper non trovato. Inizializza con: python paper_bot_xsec_ai.py --init --capital 300 --rebalance"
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
        "ai_spend_usd": 0.0,
        "ai_vetoes_total": 0,
        "longs": [],
        "shorts": [],
        "positions": {},
    }
    save_state(state)
    with open(HISTORY_FILE, "w", newline="", encoding="utf-8") as fh:
        csv.writer(fh).writerow([
            "timestamp_utc", "rebal_num", "equity", "period_pnl_pct", "cum_pnl_pct",
            "max_dd_pct", "funding_pnl", "fees_paid", "spread_cost", "turnover_pct",
            "vetoes_count", "vetoed_coins", "ai_cost_usd", "longs", "shorts",
        ])
    print(f"✅ Portafoglio Paper AI (Bot B) inizializzato: {capital:.2f} € | Leva {leverage:.1f}x")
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
    cum_pct = (eq / state["initial_capital"] - 1.0) * 100.0
    hours_ago = (now_ms - state["last_rebalance_ts"]) / 3_600_000 if state["last_rebalance_ts"] else 0.0

    print("=" * 100)
    print(
        f"🤖 PAPER STATUS BOT B (XSec #6 + DeepSeek Veto) | Equity: {eq:.2f} € ({cum_pct:+.2f}%) | "
        f"MaxDD: {state['max_dd_pct']:.2f}% | Rebal #{state['rebalance_count']} ({hours_ago:.1f}h fa)"
    )
    print(
        f"   Wallet: {state['wallet_balance']:.2f} € | uPnL: {unreal:+.2f} € | Fund: {afund:+.2f} € | "
        f"AI Spend: ${state.get('ai_spend_usd', 0.0):.4f} / ${MAX_BUDGET_USD:.2f} | Veti totali: {state.get('ai_vetoes_total', 0)}"
    )
    print("=" * 100)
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
            print(f"⏭️  [Bot B] Troppo presto: passate solo {elapsed_h:.1f}h (minimo {REBAL_MIN_HOURS:.0f}h).")
            return

    print(f"🔄 [Bot B] Scarico dati live 4H + Funding + Book Bid/Ask da OKX per {len(COINS)} coin...")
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

    prev_longs = set(state["longs"])
    prev_shorts = set(state["shorts"])

    kept_l = sorted([c for c in prev_longs if c in rank_pos and rank_pos[c] < KEEP_K], key=lambda c: rank_pos[c])
    raw_longs = kept_l[:TOP_K]
    l_set = set(raw_longs)
    for _, c in ranked_desc:
        if len(raw_longs) >= TOP_K:
            break
        if c not in l_set:
            raw_longs.append(c)
            l_set.add(c)

    kept_s = sorted(
        [c for c in prev_shorts if c in rank_pos and c not in l_set and rank_pos[c] >= (n_act - KEEP_K)],
        key=lambda c: rank_pos[c],
        reverse=True,
    )
    raw_shorts = kept_s[:TOP_K]
    s_set = set(raw_shorts)
    for _, c in reversed(ranked_desc):
        if len(raw_shorts) >= TOP_K:
            break
        if c not in l_set and c not in s_set:
            raw_shorts.append(c)
            s_set.add(c)

    # Layer AI: DeepSeek V4.1 Flash 1214 Risk-Veto
    print(f"🧠 [Bot B] Controllo rischi emergenziali con {os.environ.get('DEEPSEEK_MODEL', DEFAULT_MODEL)}...")
    ai = run_deepseek_veto(raw_longs, raw_shorts, series_map, latest_ts, state)
    longs, shorts = apply_vetoes(raw_longs, raw_shorts, ranked_desc, ai["veto_longs"], ai["veto_shorts"])

    vetoed_list = [f"L:{c}" for c in ai["veto_longs"]] + [f"S:{c}" for c in ai["veto_shorts"]]
    state["ai_spend_usd"] = round(state.get("ai_spend_usd", 0.0) + ai["cost_usd"], 6)
    state["ai_vetoes_total"] = state.get("ai_vetoes_total", 0) + len(vetoed_list)

    # 1. Regolamento Funding
    funding_pnl_total = 0.0
    if state["last_rebalance_ts"] > 0:
        for coin, pos in state["positions"].items():
            if coin in series_map and coin in tickers:
                f_sum = sum_funding_between(
                    series_map[coin]["f_ts"], series_map[coin]["f_vals"], state["last_rebalance_ts"], now_ms
                )
                funding_pnl_total += -pos["qty"] * tickers[coin]["mid"] * f_sum
    state["wallet_balance"] += funding_pnl_total

    prev_equity = state.get("last_equity", state["initial_capital"])
    equity_before = state["wallet_balance"] + sum(
        pos["qty"] * (tickers[c]["mid"] - pos["entry_px"])
        for c, pos in state["positions"].items()
        if c in tickers
    )

    # 2. Target pesi Equal Weight
    lev = state["leverage"]
    target_w = {}
    for c in longs:
        target_w[c] = (0.50 / TOP_K) * lev
    for c in shorts:
        target_w[c] = -(0.50 / TOP_K) * lev

    # 3. Esecuzione su Bid/Ask reali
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
            len(vetoed_list), "|".join(vetoed_list), f"{ai['cost_usd']:.6f}",
            "|".join(longs), "|".join(shorts),
        ])

    print("=" * 100)
    print(f"🤖 REBALANCE BOT B #{state['rebalance_count']} ({ts_iso} UTC) | Coin idonee: {n_act} | AI Web: {ai['web_grounded']}")
    print(f"   Equity: {equity_after:.2f} € | Periodo: {period_pnl_pct:+.2f}% | Cumulato: {cum_pnl_pct:+.2f}% | MaxDD: {state['max_dd_pct']:.2f}%")
    print(f"   Funding: {funding_pnl_total:+.3f} € | Fee: -{total_fees:.3f} € | Spread: -{total_spread:.3f} € | AI Cost: ${ai['cost_usd']:.5f} (Tot ${state['ai_spend_usd']:.4f})")
    if ai["error"]:
        print(f"   ⚠️  Nota AI: {ai['error']}")
    if ai["market_note"]:
        print(f"   🧭 Nota DeepSeek: {ai['market_note']}")
    if vetoed_list:
        print(f"   🛑 VETI APPLICATI ({len(vetoed_list)}):")
        for c, r in ai["veto_longs"].items():
            print(f"      - VETO LONG  {c}: {r}")
        for c, r in ai["veto_shorts"].items():
            print(f"      - VETO SHORT {c}: {r}")
    else:
        print("   ✅ Nessun veto critico: portafoglio identico al segnale quant #6.")
    print(f"   🟢 LONG  (5): {', '.join(longs)}")
    print(f"   🔴 SHORT (5): {', '.join(shorts)}")
    print("-" * 100)
    for line in trade_logs:
        print(line)
    print("=" * 100)


def main():
    parser = argparse.ArgumentParser(description="Paper Trading Bot B: XSec #6 + DeepSeek V4.1 Flash Risk-Veto")
    parser.add_argument("--init", action="store_true", help="Inizializza un nuovo portafoglio paper AI")
    parser.add_argument("--capital", type=float, default=300.0, help="Capitale iniziale simulato (default 300)")
    parser.add_argument("--leverage", type=float, default=1.0, help="Leva lorda (default 1.0)")
    parser.add_argument("--rebalance", action="store_true", help="Esegue il ribilanciamento con veto AI")
    parser.add_argument("--force", action="store_true", help="Forza il ribilanciamento ignorando il blocco 44h")
    parser.add_argument("--status", action="store_true", help="Mostra lo stato live Mark-to-Market")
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