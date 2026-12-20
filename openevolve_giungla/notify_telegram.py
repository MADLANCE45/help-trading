# notify_telegram.py — Riepilogo Telegram A/B Test (Bot A vs Bot B) + Alert Errori
import csv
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


def send_telegram(text: str):
    token = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    chat_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if not token or not chat_id:
        print("ℹ️ Telegram non configurato (manca TELEGRAM_BOT_TOKEN o TELEGRAM_CHAT_ID).")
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
            "🚨 <b>ALERT PaperBot XSec6</b>\n"
            f"Stato workflow: <code>{job_status}</code>\n"
            "Controlla i log su GitHub Actions."
        )
        return

    if not rebalanced:
        print("⏭️ Nessun nuovo ribilanciamento oggi: salto notifica Telegram.")
        return

    a = last_csv_row(CSV_A)
    b = last_csv_row(CSV_B)
    ai = last_ai_decision(DECISIONS)

    vetoes = b.get("vetoed_coins") or "Nessuno"
    note = (ai.get("market_note") or "").replace("<", "&lt;").replace(">", "&gt;")

    msg = (
        f"📊 <b>XSec #6 A/B Report — Rebal #{a.get('rebal_num', '?')}</b>\n"
        f"🕒 <code>{a.get('timestamp_utc', '-')} UTC</code>\n\n"
        f"<b>Bot A (Puro)</b>\n"
        f"• Equity: <b>{float(a.get('equity', 0)):.2f}€</b> ({float(a.get('cum_pnl_pct', 0)):+.2f}% | periodo {float(a.get('period_pnl_pct', 0)):+.2f}%)\n"
        f"• MaxDD: {a.get('max_dd_pct', '0')}% | Turn: {a.get('turnover_pct', '0')}% | Fund: {float(a.get('funding_pnl', 0)):+.3f}€\n\n"
        f"<b>Bot B (+ DeepSeek Veto)</b>\n"
        f"• Equity: <b>{float(b.get('equity', 0)):.2f}€</b> ({float(b.get('cum_pnl_pct', 0)):+.2f}% | periodo {float(b.get('period_pnl_pct', 0)):+.2f}%)\n"
        f"• Veti: <code>{vetoes}</code> | Costo AI: ${float(b.get('ai_cost_usd', 0)):.5f}\n\n"
        f"🟢 <b>LONG:</b> {b.get('longs', '').replace('|', ', ')}\n"
        f"🔴 <b>SHORT:</b> {b.get('shorts', '').replace('|', ', ')}\n\n"
        f"🧭 <b>DeepSeek:</b> {note[:450]}"
    )
    send_telegram(msg)


if __name__ == "__main__":
    main()