# notify_telegram.py — Riepilogo Telegram A/B Test + Jungle Arena Leaderboard
import csv
import html
import json
import os
from pathlib import Path
import sys
import urllib.parse
import urllib.request

HERE = Path(__file__).resolve().parent
CSV_A = HERE / "paper_xsec_history.csv"
CSV_B = HERE / "paper_xsec_ai_history.csv"
DECISIONS = HERE / "paper_xsec_ai_decisions.jsonl"
ARENA_STATE = HERE / "jungle_arena_state.json"


def last_csv_row(path: Path) -> dict:
    if not path.exists():
        return {}
    with open(path, "r", encoding="utf-8") as fh:
        rows = list(csv.DictReader(fh))
    return rows[-1] if rows else {}


def last_ai_decision(path: Path) -> dict:
    if not path.exists():
        return {}
    lines = [l.strip() for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]
    return json.loads(lines[-1]) if lines else {}


def calc_fit(p: dict) -> float:
    cum = (p["last_equity"] / p["initial_capital"] - 1.0) * 100.0
    cost = ((p["total_fees_eur"] + p["total_spread_eur"]) / p["initial_capital"]) * 100.0
    return cum - 1.5 * p["max_dd_pct"] - 0.5 * cost


def build_arena_block() -> str:
    if not ARENA_STATE.exists():
        return ""
    st = json.loads(ARENA_STATE.read_text(encoding="utf-8"))
    reg = st.get("last_regime") or {}
    rows = []
    for sp in st.get("species", []):
        p = sp["portfolio"]
        cum = (p["last_equity"] / p["initial_capital"] - 1.0) * 100.0
        rows.append((calc_fit(p), sp["name"], p["last_equity"], cum, p["max_dd_pct"]))
    rows.sort(reverse=True)

    ap = st["apex_meta"]
    ap_cum = (ap["last_equity"] / ap["initial_capital"] - 1.0) * 100.0

    lines = [
        f"\n\n🌴 <b>JUNGLE ARENA #{st.get('arena_rebalance_count', 0)}</b> | Regime: <code>{html.escape(str(reg.get('regime', '-')))}</code>",
    ]
    for i, (fit, name, eq, cum, dd) in enumerate(rows[:3], 1):
        icon = "👑" if i == 1 else f"{i}."
        lines.append(f"{icon} {html.escape(name)}: <b>{eq:.2f}€</b> ({cum:+.2f}% | DD {dd:.1f}% | Fit {fit:+.1f})")
    lines.append(
        f"🧬 <b>Apex Meta:</b> <b>{ap['last_equity']:.2f}€</b> ({ap_cum:+.2f}% | DD {ap['max_dd_pct']:.1f}%)"
    )

    ev = st.get("last_evolution_event")
    if ev and ev.get("evolved"):
        lines.append(
            f"⚡ <b>EVOLUZIONE:</b> 💀 {html.escape(str(ev.get('eliminated')))} → 🐣 <b>{html.escape(str(ev.get('born')))}</b>"
        )
    thesis = html.escape(str(reg.get("macro_thesis", "")))[:260]
    if thesis:
        lines.append(f"🧠 <i>{thesis}</i>")
    return "\n".join(lines)


def send_telegram(text: str):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("ℹ️ Telegram non configurato.")
        return
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": chat_id, "text": text, "parse_mode": "HTML"}).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST")
    with urllib.request.urlopen(req, timeout=15) as resp:
        resp.read()
    print("✅ Notifica Telegram inviata.")


def main():
    job_status = sys.argv[1] if len(sys.argv) > 1 else "success"
    rebalanced = (sys.argv[2] if len(sys.argv) > 2 else "true").lower() == "true"

    if job_status != "success":
        send_telegram(
            "🚨 <b>ALERT PaperBot + Jungle Arena</b>\n"
            f"Stato workflow: <code>{html.escape(job_status)}</code>\n"
            "Controlla i log su GitHub Actions."
        )
        return

    if not rebalanced:
        print("⏭️ Nessun nuovo ribilanciamento oggi: salto notifica Telegram.")
        return

    a = last_csv_row(CSV_A)
    b = last_csv_row(CSV_B)
    ai = last_ai_decision(DECISIONS)

    vetoes = html.escape(b.get("vetoed_coins") or "Nessuno")
    note = html.escape((ai.get("market_note") or "")[:320])

    msg = (
        f"📊 <b>XSec #6 A/B Report — Rebal #{a.get('rebal_num', '?')}</b>\n"
        f"🕒 <code>{html.escape(a.get('timestamp_utc', '-'))} UTC</code>\n\n"
        f"<b>Bot A (Puro):</b> <b>{float(a.get('equity', 0)):.2f}€</b> ({float(a.get('cum_pnl_pct', 0)):+.2f}% | per {float(a.get('period_pnl_pct', 0)):+.2f}%)\n"
        f"<b>Bot B (+Veto):</b> <b>{float(b.get('equity', 0)):.2f}€</b> ({float(b.get('cum_pnl_pct', 0)):+.2f}% | Veti: <code>{vetoes}</code>)\n"
        f"🟢 <b>L:</b> {html.escape(b.get('longs', '').replace('|', ', '))}\n"
        f"🔴 <b>S:</b> {html.escape(b.get('shorts', '').replace('|', ', '))}\n"
        f"🧭 <i>{note}</i>"
        f"{build_arena_block()}"
    )
    send_telegram(msg)


if __name__ == "__main__":
    main()