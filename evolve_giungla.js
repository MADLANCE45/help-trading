// evolve_giungla.js — Motore Evolutivo "Legge della Giungla" (OpenRouter DeepSeek V3.2)
// Legge dataset_giungla.jsonl -> Pulisce curve anomale -> Split 70% Train / 30% Blind Test
// Evolve codice JS reale di ingresso/uscita in sandbox VM -> Salva best_giungla_strategy.js
require('dotenv').config({ quiet: true });
const fs = require('fs');
const path = require('path');
const vm = require('vm');

// =====================================================================
// 1. CONFIGURAZIONE EVOLUZIONE & COSTI
// =====================================================================
const DATASET_FILE = path.join(__dirname, 'dataset_giungla.jsonl');
const BEST_OUT_FILE = path.join(__dirname, 'best_giungla_strategy.js');

const GENERATIONS = 16;          // 16 generazioni (~$0.10 - $0.25 su OpenRouter DeepSeek V3.2)
const CANDIDATES_PER_GEN = 2;    // 2 mutazioni per generazione (= 32 strategie testate)
const TRAIN_RATIO = 0.70;        // 70% cronologico Train | 30% cronologico Esame Cieco
const SIM_SIZE_SOL = 0.15;       // Size per trade (coerente col budget ~60€)
const EXTRA_DUMP_SLIPPAGE_PCT = 3.0; // Penalità extra se si vende dentro un candelone rosso (>= 8 SOL sell)
const MAX_HOLD_SEC = 180;

const OPENROUTER_KEY = (process.env.OPENROUTER_API_KEY || "").trim();
const GROQ_KEYS = (process.env.GROQ_API_KEY || "").replace(/['"\s]/g, "").split(",").filter(Boolean);
let groqIdx = 0;

// =====================================================================
// 2. CARICAMENTO & PULIZIA RIGOROSA DEL DATASET
// =====================================================================
function caricaEPulisciDataset() {
    if (!fs.existsSync(DATASET_FILE)) {
        console.error(`❌ File non trovato: ${DATASET_FILE}`);
        process.exit(1);
    }

    const rawLines = fs.readFileSync(DATASET_FILE, 'utf8').split('\n').filter(Boolean);
    const parsed = [];
    let corruptLines = 0;
    let filteredNonStandard = 0;
    const seenMints = new Set();

    for (const line of rawLines) {
        let rec;
        try {
            rec = JSON.parse(line);
        } catch {
            corruptLines++;
            continue;
        }
        if (!rec?.mint || !rec?.features || !Array.isArray(rec.path5s) || rec.path5s.length < 6) {
            corruptLines++;
            continue;
        }
        if (seenMints.has(rec.mint)) continue;
        seenMints.add(rec.mint);

        const f = rec.features;
        const hit100WithoutMigration = !rec.migratedDuringWindow && rec.path5s.some(p => p[2] >= 99.9);

        // 🛡️ FILTRO ANTI-ALLUCINAZIONE: Tiene SOLO lanci Pump.fun standard reali
        const isStandardCurve =
            rec.entryMcSol >= 27.5 &&
            rec.entryMcSol <= 420 &&
            (f.realSolInCurve ?? 0) <= 86 &&
            (f.top1NonCurvePct === -1 || f.top1NonCurvePct <= 75) &&
            (f.top5Pct === -1 || f.top5Pct <= 88) &&
            !hit100WithoutMigration;

        if (!isStandardCurve) {
            filteredNonStandard++;
            continue;
        }

        parsed.push(rec);
    }

    // Ordine cronologico rigoroso (mai mescolare futuro e passato!)
    parsed.sort((a, b) => (a.ts || 0) - (b.ts || 0));

    return {
        totalRaw: rawLines.length,
        corruptLines,
        filteredNonStandard,
        clean: parsed
    };
}

// =====================================================================
// 3. BACKTESTER REALISTICO IN SANDBOX (ZERO ALLUCINAZIONI)
// =====================================================================
function compilaStrategia(codeStr) {
    const wrapped = `
        "use strict";
        ${codeStr}
        if (typeof shouldEnter !== 'function' || typeof shouldExit !== 'function') {
            throw new Error("Mancano le funzioni shouldEnter o shouldExit");
        }
        ({ shouldEnter, shouldExit });
    `;
    const sandbox = { Math };
    const script = new vm.Script(wrapped);
    return script.runInNewContext(sandbox, { timeout: 150 });
}

function valutaStrategia(strategyCode, dataset, minTradesRequired) {
    let fns;
    try {
        fns = compilaStrategia(strategyCode);
    } catch (e) {
        return { valid: false, error: `Errore compilazione: ${e.message}`, fitness: -9999 };
    }

    let trades = 0;
    let wins = 0;
    let totalPnlPct = 0;
    let totalPnlSol = 0;
    let equitySol = 1.0; // Base relativa per calcolare il drawdown realistico
    let peakEquitySol = 1.0;
    let maxDrawdownSol = 0;
    let worstTradePct = 0;
    let bestTradePct = -999;
    let grossWinPct = 0;
    let grossLossPct = 0;
    const sampleTrades = [];

    for (const rec of dataset) {
        const f = rec.features;
        const meta = {
            entryMcSol: rec.entryMcSol,
            entrySlippage1500msPct: rec.entrySlippage1500msPct || 0
        };

        let enter = false;
        try {
            enter = Boolean(fns.shouldEnter(f, meta));
        } catch (e) {
            return { valid: false, error: `Runtime error in shouldEnter: ${e.message}`, fitness: -9999 };
        }

        if (!enter) continue;

        // Simulazione uscita tick-per-tick su path5s (nessun lookahead, niente stop magici)
        const state = {
            peakPnl: -4.5,
            minPnl: -4.5,
            prevPnl: -4.5,
            silentTicks: 0,
            totalBuySinceEntry: 0,
            totalSellSinceEntry: 0
        };

        let exitPnl = rec.path5s[rec.path5s.length - 1][1];
        let exitSec = rec.path5s[rec.path5s.length - 1][0];
        let exitSellVol = 0;

        for (let i = 0; i < rec.path5s.length; i++) {
            const [sec, pnl, curvePct, buyVol5s, sellVol5s] = rec.path5s[i];
            if (pnl > state.peakPnl) state.peakPnl = pnl;
            if (pnl < state.minPnl) state.minPnl = pnl;
            if (buyVol5s === 0 && sellVol5s === 0) state.silentTicks++;
            else state.silentTicks = 0;
            state.totalBuySinceEntry += buyVol5s;
            state.totalSellSinceEntry += sellVol5s;

            const tick = { sec, pnl, curvePct, buyVol5s, sellVol5s };

            let doExit = false;
            try {
                doExit = Boolean(fns.shouldExit(state, tick, f));
            } catch (e) {
                return { valid: false, error: `Runtime error in shouldExit: ${e.message}`, fitness: -9999 };
            }

            if (doExit || sec >= MAX_HOLD_SEC) {
                exitPnl = pnl;
                exitSec = sec;
                exitSellVol = sellVol5s;
                break;
            }
            state.prevPnl = pnl;
        }

        // Penalità extra slippage se esci dentro un candelone di dump violento
        if (exitSellVol >= 8) {
            exitPnl = Math.max(-99, exitPnl - EXTRA_DUMP_SLIPPAGE_PCT);
        }

        const pnlSol = SIM_SIZE_SOL * (exitPnl / 100);
        trades++;
        totalPnlPct += exitPnl;
        totalPnlSol += pnlSol;
        equitySol += pnlSol;
        if (equitySol > peakEquitySol) peakEquitySol = equitySol;
        const dd = peakEquitySol - equitySol;
        if (dd > maxDrawdownSol) maxDrawdownSol = dd;

        if (exitPnl > 0) {
            wins++;
            grossWinPct += exitPnl;
        } else {
            grossLossPct += Math.abs(exitPnl);
        }
        if (exitPnl < worstTradePct) worstTradePct = exitPnl;
        if (exitPnl > bestTradePct) bestTradePct = exitPnl;

        if (sampleTrades.length < 6) {
            sampleTrades.push(`${rec.symbol}:${exitPnl.toFixed(1)}%@${exitSec}s`);
        }
    }

    const winRate = trades > 0 ? (wins / trades) * 100 : 0;
    const avgPnlPct = trades > 0 ? totalPnlPct / trades : 0;
    const profitFactor = grossLossPct > 0 ? (grossWinPct / grossLossPct) : (grossWinPct > 0 ? 10 : 0);

    // Funzione Fitness anti-overfitting:
    // - Boccia strategie che fanno troppi pochi trade (es. 1-2 colpi fortunati)
    // - Premia Profit Factor, Media PnL per trade e PnL totale, penalizzando il Max Drawdown
    let fitness;
 if (trades < minTradesRequired) {
     // Sempre peggiore di qualsiasi strategia valida: mai falsi NEW BEST
     fitness = -2000 + trades * 10;
 } else {
     const ddPenalty = (maxDrawdownSol / SIM_SIZE_SOL) * 18;
     const pfBonus = Math.min(3.5, profitFactor) * 18;
     // Penalizza strategie dipendenti da 1 solo colpo fortunato (>65% del profitto da 1 trade)
     const singleHitRatio = (totalPnlPct > 0 && bestTradePct > 0) ? (bestTradePct / totalPnlPct) : 0;
     const lotteryPenalty = singleHitRatio > 0.65 ? (singleHitRatio - 0.65) * 120 : 0;
     fitness = (avgPnlPct * 3.0) + (totalPnlPct * 0.35) + pfBonus - ddPenalty - lotteryPenalty;
 }

    return {
        valid: true,
        trades,
        wins,
        winRate: parseFloat(winRate.toFixed(1)),
        avgPnlPct: parseFloat(avgPnlPct.toFixed(2)),
        totalPnlPct: parseFloat(totalPnlPct.toFixed(1)),
        totalPnlSol: parseFloat(totalPnlSol.toFixed(4)),
        maxDrawdownSol: parseFloat(maxDrawdownSol.toFixed(4)),
        profitFactor: parseFloat(profitFactor.toFixed(2)),
        worstTradePct: parseFloat(worstTradePct.toFixed(1)),
        bestTradePct: trades > 0 ? parseFloat(bestTradePct.toFixed(1)) : 0,
        fitness: parseFloat(fitness.toFixed(2)),
        sampleTrades
    };
}

// =====================================================================
// 4. STRATEGIA BASE ("LEGGE DELLA GIUNGLA" INIZIALE)
// =====================================================================
const BASELINE_STRATEGY = `
function shouldEnter(f, meta) {
    // Legge della Giungla v0: momentum forte sulla curva senza top-5 estremo
    if (f.curvePct < 10 || f.curvePct > 65) return false;
    if (f.top5Pct > 55) return false;
    if (f.drawdownFromPeakPct < -15) return false;
    if (f.w15.buyPressure < 62 || f.w15.totalTx < 12) return false;
    if (f.w15.netInflowSol < 4) return false;
    return true;
}

function shouldExit(state, tick, f) {
    // Take Profit + Trailing Stop + Vampire Bleed + Time Stop
    if (tick.pnl >= 35) return true;
    if (state.peakPnl >= 18 && tick.pnl <= state.peakPnl - 12) return true;
    if (tick.pnl <= -18) return true;
    if (tick.sellVol5s >= 10 && tick.buyVol5s < tick.sellVol5s * 0.5) return true;
    if (tick.sec >= 45 && tick.pnl < 5) return true;
    if (state.silentTicks >= 4 && tick.pnl < 10) return true;
    return false;
}
`;

// =====================================================================
// 5. RIASSUNTO STATISTICO DEL TRAINING SET (SOLO 70%, MAI IL 30% CIECO!)
// =====================================================================
function generaRiassuntoTrain(trainSet) {
    const winners = trainSet.filter(r => (r.outcomes?.mfePct || 0) >= 35);
    const rugs = trainSet.filter(r => (r.outcomes?.t30s || 0) <= -25);

    const avg = (arr, fn) => arr.length ? (arr.reduce((s, x) => s + fn(x), 0) / arr.length).toFixed(2) : "N/A";

    return `
TRAINING SET STATS (${trainSet.length} standard Pump.fun tokens, chronological 70%):
- Strong Pumps (MFE >= +35%): ${winners.length} tokens (${((winners.length / trainSet.length) * 100).toFixed(1)}%)
  Avg features of Pumps: curvePct=${avg(winners, r => r.features.curvePct)}%, top1=${avg(winners, r => Math.max(0, r.features.top1NonCurvePct))}%, top5=${avg(winners, r => Math.max(0, r.features.top5Pct))}%, devInitBuy=${avg(winners, r => r.features.devInitialBuySol)} SOL, earlyBurst2s=${avg(winners, r => r.features.earlyBurstBuys2s)}, w15.tx=${avg(winners, r => r.features.w15.totalTx)}, w15.BP=${avg(winners, r => r.features.w15.buyPressure)}%, w15.netInflow=${avg(winners, r => r.features.w15.netInflowSol)} SOL, sizeCV=${avg(winners, r => r.features.w15.sizeVarianceCV)}, drawdown=${avg(winners, r => r.features.drawdownFromPeakPct)}%, slip1.5s=${avg(winners, r => r.entrySlippage1500msPct || 0)}%
- Fast Rugs (t30s <= -25%): ${rugs.length} tokens (${((rugs.length / trainSet.length) * 100).toFixed(1)}%)
  Avg features of Rugs: curvePct=${avg(rugs, r => r.features.curvePct)}%, top1=${avg(rugs, r => Math.max(0, r.features.top1NonCurvePct))}%, top5=${avg(rugs, r => Math.max(0, r.features.top5Pct))}%, devInitBuy=${avg(rugs, r => r.features.devInitialBuySol)} SOL, earlyBurst2s=${avg(rugs, r => r.features.earlyBurstBuys2s)}, w15.tx=${avg(rugs, r => r.features.w15.totalTx)}, w15.BP=${avg(rugs, r => r.features.w15.buyPressure)}%, w15.netInflow=${avg(rugs, r => r.features.w15.netInflowSol)} SOL, sizeCV=${avg(rugs, r => r.features.w15.sizeVarianceCV)}, drawdown=${avg(rugs, r => r.features.drawdownFromPeakPct)}%, slip1.5s=${avg(rugs, r => r.entrySlippage1500msPct || 0)}%
`.trim();
}

// =====================================================================
// 6. CHIAMATA AI (OPENROUTER deepseek/deepseek-v3.2 -> FALLBACK GROQ)
// =====================================================================
async function chiediMutazioneAI(prompt) {
    // 1. Primario: OpenRouter DeepSeek V3.2
    if (OPENROUTER_KEY) {
        try {
            const resp = await fetch("https://openrouter.ai/api/v1/chat/completions", {
                method: "POST",
                headers: {
                    "Authorization": `Bearer ${OPENROUTER_KEY}`,
                    "HTTP-Referer": "https://www.memesaver.lol",
                    "X-Title": "Giungla Evolve Engine",
                    "Content-Type": "application/json"
                },
                body: JSON.stringify({
                    model: "deepseek/deepseek-v3.2",
                    messages: [{ role: "user", content: prompt }],
                    temperature: 0.75,
                    max_tokens: 1200
                })
            });
            const data = await resp.json();
            if (resp.ok && data?.choices?.[0]?.message?.content) {
                return { text: data.choices[0].message.content, provider: "OpenRouter/DeepSeek-V3.2" };
            }
            console.log(`⚠️ OpenRouter errore: ${data?.error?.message || resp.status} -> provo Groq fallback`);
        } catch (e) {
            console.log(`⚠️ OpenRouter network err: ${e.message} -> provo Groq fallback`);
        }
    }

    // 2. Fallback gratuito: Groq Llama-3.3-70B
    if (GROQ_KEYS.length > 0) {
        const key = GROQ_KEYS[groqIdx % GROQ_KEYS.length];
        groqIdx++;
        try {
            const resp = await fetch("https://api.groq.com/openai/v1/chat/completions", {
                method: "POST",
                headers: {
                    "Authorization": `Bearer ${key}`,
                    "Content-Type": "application/json"
                },
                body: JSON.stringify({
                    model: "llama-3.3-70b-versatile",
                    messages: [{ role: "user", content: prompt }],
                    temperature: 0.75,
                    max_tokens: 1200
                })
            });
            const data = await resp.json();
            if (resp.ok && data?.choices?.[0]?.message?.content) {
                return { text: data.choices[0].message.content, provider: "Groq/Llama-3.3-70B" };
            }
        } catch {}
    }

    return null;
}

function estraiCodiceJS(rawText) {
    if (!rawText) return null;
    const match = rawText.match(/```(?:javascript|js)?\s*([\s\S]*?)```/i);
    let code = match ? match[1].trim() : rawText.trim();
    // Blocca qualsiasi tentativo di usare API Node.js esterne nella sandbox
    if (/\b(require|process|global|fetch|fs|eval|Function)\b/.test(code)) return null;
    if (!code.includes("function shouldEnter") || !code.includes("function shouldExit")) return null;
    return code;
}

// =====================================================================
// 7. LOOP EVOLUTIVO PRINCIPALE (STILE ALPHAEVOLVE)
// =====================================================================
async function avviaEvoluzione() {
    const info = caricaEPulisciDataset();
    const clean = info.clean;

    console.log("=================================================================");
    console.log("🧬 MOTORE EVOLUTIVO 'LEGGE DELLA GIUNGLA' (DeepSeek V3.2)");
    console.log("=================================================================");
    console.log(`📦 Righe grezze lette: ${info.totalRaw} (corrotte: ${info.corruptLines})`);
    console.log(`🧹 Curve anomale/Mayhem scartate: ${info.filteredNonStandard}`);
    console.log(`✅ Token Pump.fun standard puliti: ${clean.length}`);

    if (clean.length < 30) {
        console.log("⚠️ Troppi pochi token puliti (< 30) per evitare overfitting. Lascia girare recorder_giungla.js ancora un po'!");
        process.exit(0);
    }

    const splitIdx = Math.floor(clean.length * TRAIN_RATIO);
    const trainSet = clean.slice(0, splitIdx);
    const blindTestSet = clean.slice(splitIdx);
    const minTradesTrain = Math.max(18, Math.floor(trainSet.length * 0.028));

    console.log(`📊 Split cronologico: TRAIN = ${trainSet.length} token | BLIND TEST (cieco) = ${blindTestSet.length} token`);
    console.log(`🎯 Minimo trade richiesti in Train: ${minTradesTrain} (anti-overfitting)\n`);

    const trainSummary = generaRiassuntoTrain(trainSet);
    const baseRes = valutaStrategia(BASELINE_STRATEGY, trainSet, minTradesTrain);
    console.log(
        `🏁 [GEN 0 - BASELINE] Fitness: ${baseRes.fitness} | Trades: ${baseRes.trades} | ` +
        `WR: ${baseRes.winRate}% | Avg: ${baseRes.avgPnlPct}% | Tot: ${baseRes.totalPnlPct}% (${baseRes.totalPnlSol} SOL) | PF: ${baseRes.profitFactor}`
    );

    // Archivio delle migliori strategie (mantiene diversità e storico tentativi falliti)
    let archive = [{ code: BASELINE_STRATEGY, res: baseRes, gen: 0, note: "Baseline" }];
    const recentFailures = [];

    for (let gen = 1; gen <= GENERATIONS; gen++) {
        // Prende la migliore attuale (o occasionalmente la 2ª migliore per esplorazione)
        archive.sort((a, b) => b.res.fitness - a.res.fitness);
        const parent = (gen % 4 === 0 && archive.length > 1) ? archive[1] : archive[0];

        const modes = [
            "Focus on STRICT RUG FILTERS (avoid fast bundler dumps, fake dev pumps, overheated entries) while keeping >= " + minTradesTrain + " trades.",
            "Focus on DYNAMIC EXIT LOGIC (smart trailing stops, curve momentum exhaustion, vampire sell spikes, early cut of dead tokens, letting winners run toward graduation)."
        ];

        for (let c = 0; c < CANDIDATES_PER_GEN; c++) {
            const prompt = `
You are an elite quantitative researcher evolving a JavaScript trading strategy for Pump.fun Solana bonding curves (realistic 0.15 SOL size, 1.25% fee/side, 1.5s entry latency, 5s exit ticks, extra -3% slippage on violent dumps).

${trainSummary}

AVAILABLE FIELDS IN shouldEnter(f, meta):
- f.ageSec, f.curvePct (0..100), f.realSolInCurve, f.solToGraduation, f.mcSol, f.drawdownFromPeakPct (<=0)
- f.curveImpulse15sPct, f.earlyBurstBuys2s, f.devInitialBuySol, f.devAlreadySold (bool|null)
- f.top1NonCurvePct (-1 if unknown), f.top5Pct (-1 if unknown), f.top10Pct (-1 if unknown)
- f.ubiRatio (-1 if unknown), f.marketActivityTx60s
- f.w15 & f.w60: { buys, sells, totalTx, buyVol, sellVol, totalVol, netInflowSol, buyPressure (0..100), maxBuy, maxSell, sizeVarianceCV }
- meta: { entryMcSol, entrySlippage1500msPct }

AVAILABLE FIELDS IN shouldExit(state, tick, f):
- state: { peakPnl, minPnl, prevPnl, silentTicks, totalBuySinceEntry, totalSellSinceEntry }
- tick: { sec (5..180), pnl (net % after fees), curvePct, buyVol5s, sellVol5s }
- f: same entry features object

CURRENT PARENT STRATEGY (Train Fitness: ${parent.res.fitness}, Trades: ${parent.res.trades}/${trainSet.length}, WR: ${parent.res.winRate}%, AvgPnL: ${parent.res.avgPnlPct}%, TotalPnL: ${parent.res.totalPnlPct}%, PF: ${parent.res.profitFactor}, MaxDD: ${parent.res.maxDrawdownSol} SOL, Worst: ${parent.res.worstTradePct}%):
\`\`\`javascript
${parent.code.trim()}
\`\`\`

${recentFailures.length > 0 ? "RECENT ATTEMPTS TO AVOID REPEATING:\n" + recentFailures.slice(-4).join("\n") : ""}

MUTATION GOAL FOR THIS CANDIDATE:
${modes[c % modes.length]}

CRITICAL RULES:
1. Keep the logic SIMPLE and GENERAL (max 6-8 clean conditions in shouldEnter). DO NOT overfit with hyperspecific decimals!
2. Handle -1 values safely (e.g., if f.top5Pct > 0 && f.top5Pct > X).
3. Must trigger at least ${minTradesTrain} trades on the training set.
4. Output ONLY a single \`\`\`javascript code block defining \`function shouldEnter(f, meta)\` and \`function shouldExit(state, tick, f)\`. No extra prose.
`;

            const aiResp = await chiediMutazioneAI(prompt);
            if (!aiResp) {
                console.log(`❌ [GEN ${gen}.${c + 1}] Nessuna risposta AI disponibile.`);
                continue;
            }

            const code = estraiCodiceJS(aiResp.text);
            if (!code) {
                recentFailures.push(`- Gen ${gen}.${c + 1}: invalid JS syntax or missing functions`);
                continue;
            }

            const res = valutaStrategia(code, trainSet, minTradesTrain);
            if (!res.valid) {
                recentFailures.push(`- Gen ${gen}.${c + 1}: ${res.error}`);
                continue;
            }

            const isNewBest = res.trades >= minTradesTrain && res.fitness > archive[0].res.fitness;
            const badge = isNewBest ? "🏆 NEW BEST" : (res.fitness > parent.res.fitness ? "⬆️ IMPROVED" : "⚪");
            console.log(
                `${badge} [GEN ${gen}.${c + 1} | ${aiResp.provider}] Fit: ${res.fitness} | ` +
                `Trades: ${res.trades} | WR: ${res.winRate}% | Avg: ${res.avgPnlPct}% | ` +
                `Tot: ${res.totalPnlPct}% (${res.totalPnlSol} SOL) | PF: ${res.profitFactor} | DD: ${res.maxDrawdownSol}`
            );

            if (res.trades >= minTradesTrain) {
                archive.push({ code, res, gen, provider: aiResp.provider });
                archive.sort((a, b) => b.res.fitness - a.res.fitness);
                if (archive.length > 6) archive.pop();
            } else {
                recentFailures.push(`- Gen ${gen}.${c + 1}: only ${res.trades} trades (need >= ${minTradesTrain}), AvgPnL ${res.avgPnlPct}%`);
            }

            await new Promise(r => setTimeout(r, 700));
        }
    }

    // =================================================================
    // 8. ESAME CIECO FINALE (30% MAI VISTO DALL'AI!)
    // =================================================================
    archive.sort((a, b) => b.res.fitness - a.res.fitness);
    const winner = archive[0];

    const blindBase = valutaStrategia(BASELINE_STRATEGY, blindTestSet, 1);
    const blindWin = valutaStrategia(winner.code, blindTestSet, 1);

    console.log("\n=================================================================");
    console.log("⚖️  VERDETTO FINALE — ESAME CIECO (30% FUTURO MAI VISTO DALL'AI)");
    console.log("=================================================================");
    console.log(`📌 BASELINE su Blind Test (${blindTestSet.length} token):`);
    console.log(`   Trades: ${blindBase.trades} | WR: ${blindBase.winRate}% | Avg: ${blindBase.avgPnlPct}% | Tot: ${blindBase.totalPnlPct}% (${blindBase.totalPnlSol} SOL) | PF: ${blindBase.profitFactor}`);
    console.log(`\n🏆 STRATEGIA EVOLUTA (Gen ${winner.gen}) su TRAIN (${trainSet.length} token):`);
    console.log(`   Trades: ${winner.res.trades} | WR: ${winner.res.winRate}% | Avg: ${winner.res.avgPnlPct}% | Tot: ${winner.res.totalPnlPct}% (${winner.res.totalPnlSol} SOL) | PF: ${winner.res.profitFactor} | MaxDD: ${winner.res.maxDrawdownSol} SOL`);
    console.log(`\n🔬 STRATEGIA EVOLUTA su BLIND TEST (${blindTestSet.length} token MAI VISTI):`);
    console.log(`   Trades: ${blindWin.trades} | WR: ${blindWin.winRate}% | Avg: ${blindWin.avgPnlPct}% | Tot: ${blindWin.totalPnlPct}% (${blindWin.totalPnlSol} SOL) | PF: ${blindWin.profitFactor} | Worst: ${blindWin.worstTradePct}% | Best: +${blindWin.bestTradePct}%`);

    const passedBlind = blindWin.trades >= 5 && blindWin.totalPnlSol > 0 && blindWin.profitFactor >= 1.25;
    console.log("\n-----------------------------------------------------------------");
    if (passedBlind) {
        console.log("✅ ESITO: PROMOSSA ALL'ESAME CIECO -> Pronta per 48h di LIVE DEMO (non ancora soldi veri!)");
    } else {
        console.log("❌ ESITO: BOCCIATA / OVERFITTING -> Ha guadagnato solo sul passato o ha fatto troppi pochi trade. NON mettere i 60€!");
    }
    console.log("-----------------------------------------------------------------\n");

    const fileContent = `// Strategia evoluta da evolve_giungla.js (Gen ${winner.gen})
// TRAIN: Trades=${winner.res.trades}, WR=${winner.res.winRate}%, Avg=${winner.res.avgPnlPct}%, Tot=${winner.res.totalPnlSol} SOL, PF=${winner.res.profitFactor}
// BLIND TEST (30%): Trades=${blindWin.trades}, WR=${blindWin.winRate}%, Avg=${blindWin.avgPnlPct}%, Tot=${blindWin.totalPnlSol} SOL, PF=${blindWin.profitFactor}

${winner.code.trim()}

module.exports = { shouldEnter, shouldExit };
`;
    fs.writeFileSync(BEST_OUT_FILE, fileContent, 'utf8');
    console.log(`💾 Strategia salvata in: ${BEST_OUT_FILE}`);
}

avviaEvoluzione().catch(console.error);