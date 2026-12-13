# stats_ob.py — Radiografia gratuita dei 1.197 eventi in dataset_ob.jsonl
from collections import defaultdict
from evaluator import load_clean_dataset

recs = load_clean_dataset()
print(f"Totale eventi puliti: {len(recs)}\n")

by_coin = defaultdict(list)
for r in recs:
    by_coin[r["coin"]].append(r)

print(f"{'COIN':<6} {'N':>5} {'MFE>0.05%':>10} {'MFE>0.12%':>10} {'MFE>0.20%':>10} {'Lead>3bp->L30s':>16} {'Lead<-3bp->S30s':>16}")
print("-" * 78)

for coin, arr in sorted(by_coin.items()):
    n = len(arr)
    m05 = sum(1 for r in arr if max(r["outcomes"]["long"]["mfePct"], r["outcomes"]["short"]["mfePct"]) >= 0.05)
    m12 = sum(1 for r in arr if max(r["outcomes"]["long"]["mfePct"], r["outcomes"]["short"]["mfePct"]) >= 0.12)
    m20 = sum(1 for r in arr if max(r["outcomes"]["long"]["mfePct"], r["outcomes"]["short"]["mfePct"]) >= 0.20)

    up = [r["outcomes"]["long"].get("t30s", 0) for r in arr if r["features"]["okxLeadBps"] >= 3.0]
    dn = [r["outcomes"]["short"].get("t30s", 0) for r in arr if r["features"]["okxLeadBps"] <= -3.0]
    up_avg = f"{sum(up)/len(up):+.4f}%({len(up)})" if up else "N/A"
    dn_avg = f"{sum(dn)/len(dn):+.4f}%({len(dn)})" if dn else "N/A"

    print(f"{coin:<6} {n:>5} {m05:>6}({m05/n*100:2.0f}%) {m12:>6}({m12/n*100:2.0f}%) {m20:>6}({m20/n*100:2.0f}%) {up_avg:>16} {dn_avg:>16}")