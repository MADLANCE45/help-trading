# probe_edge.py — Verifica a 0€ (SOLO su 70% Train) se esistono tasche che battono lo 0.09% Taker
from evaluator import get_train_set

train = get_train_set()
print(f"Analisi solo su TRAIN: {len(train)} eventi (Blind 30% non toccato)\n")

def test_rule(name, fn):
    # fn(r) -> (side: 1|-1|0, horizon: 't10s'|'t30s'|'t60s'|'t180s')
    pnls = []
    for r in train:
        side, hz = fn(r)
        if side == 1:
            pnls.append(r["outcomes"]["long"].get(hz, 0))
        elif side == -1:
            pnls.append(r["outcomes"]["short"].get(hz, 0))
    if not pnls:
        print(f"{name:<48} | N=  0")
        return
    avg = sum(pnls) / len(pnls)
    wr = sum(1 for x in pnls if x > 0) / len(pnls) * 100
    tot = sum(pnls)
    print(f"{name:<48} | N={len(pnls):>3} | WR={wr:5.1f}% | Avg={avg:+.4f}% | Tot={tot:+.3f}%")

# 1. Cavalca OKXLead forte (varie soglie e orizzonti)
for thr in [4.0, 5.5, 7.0]:
    for hz in ["t30s", "t60s", "t180s"]:
        test_rule(
            f"FOLLOW |okxLead|>={thr}bp -> {hz}",
            lambda r, t=thr, h=hz: (1 if r["features"]["okxLeadBps"] >= t else (-1 if r["features"]["okxLeadBps"] <= -t else 0), h)
        )

print("-" * 92)
# 2. Solo altcoin volatili (SOL/DOGE/XRP) su Lead forte
test_rule(
    "ALT (SOL/DOGE/XRP) FOLLOW |okxLead|>=4.5 -> t60s",
    lambda r: (1 if r["features"]["okxLeadBps"] >= 4.5 else (-1 if r["features"]["okxLeadBps"] <= -4.5 else 0), "t60s") if r["coin"] in ("SOL", "DOGE", "XRP") else (0, "t60s")
)
test_rule(
    "ALT (SOL/DOGE/XRP) FOLLOW |okxLead|>=4.5 -> t180s",
    lambda r: (1 if r["features"]["okxLeadBps"] >= 4.5 else (-1 if r["features"]["okxLeadBps"] <= -4.5 else 0), "t180s") if r["coin"] in ("SOL", "DOGE", "XRP") else (0, "t180s")
)

# 3. Sweep con enorme esplosione di volume (cavalca vs fade)
test_rule(
    "FOLLOW Sweep volRatio>=5 & |5s|>=5bp -> t60s",
    lambda r: (1 if r["features"]["priceChange5sBps"] >= 5 else (-1 if r["features"]["priceChange5sBps"] <= -5 else 0), "t60s") if r["features"]["volRatio5sVs60s"] >= 5 else (0, "t60s")
)
test_rule(
    "FADE (contro-onda) |5s|>=5bp & volRatio<0.5 -> t60s",
    lambda r: (-1 if r["features"]["priceChange5sBps"] >= 5 else (1 if r["features"]["priceChange5sBps"] <= -5 else 0), "t60s") if r["features"]["volRatio5sVs60s"] < 0.5 else (0, "t60s")
)
test_rule(
    "FADE (contro-onda) |vwapDist30s|>=5bp -> t180s",
    lambda r: (-1 if r["features"]["vwapDist30sBps"] >= 5 else (1 if r["features"]["vwapDist30sBps"] <= -5 else 0), "t180s")
)