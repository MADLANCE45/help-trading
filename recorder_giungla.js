// recorder_giungla.js — V3 (Diagnostica WS + Cattura immediata token attivi + bondingCurveKey diretto)
require('dotenv').config({ quiet: true });
const fs = require('fs');
const path = require('path');
const WebSocket = require('ws');
const { Connection, PublicKey } = require('@solana/web3.js');

const OUTPUT_FILE = path.join(__dirname, 'dataset_giungla.jsonl');
const PUMP_PROGRAM_ID = new PublicKey("6EF8rrecthR5Dkzon8Nwu78hRvfX91R3KzXFzH9g5cWg");
const WSOL_MINT = "So11111111111111111111111111111111111111112";

const SIM_TRADE_SOL = 0.15;
const PUMP_FEE_RATE = 0.0125;       // 1.25% per lato
const ROUNDTRIP_GAS_SOL = 0.0015;
const ENTRY_LATENCY_MS = 1500;
const RECORD_DURATION_SEC = 180;
const CHECKPOINTS_SEC = [10, 20, 30, 45, 60, 90, 120, 180];

const MAX_ACTIVE_RECORDINGS = 16;
const SILENT_EVICT_MS = 55_000;
const MIN_AGE_TRIGGER_SEC = 4;

const heliusKeys = (process.env.HELIUS_API_KEY || "").replace(/['"\s]/g, "").split(",").filter(Boolean);
const jupKey = (process.env.JUPITER_API_KEY || "").replace(/['"\s]/g, "").split(",")[0] || "";

if (heliusKeys.length === 0) {
    console.error("❌ HELIUS_API_KEY mancante nel file .env");
    process.exit(1);
}

const heliusNodes = heliusKeys.map((k, idx) => ({
    id: idx + 1,
    activeSubs: 0,
    conn: new Connection(`https://mainnet.helius-rpc.com/?api-key=${k}`, {
        wsEndpoint: `wss://mainnet.helius-rpc.com/?api-key=${k}`,
        commitment: "processed"
    })
}));

const MAX_WATCHED_TOKENS = Math.min(36, heliusNodes.length * 12);

let rpcIdx = 0;
const getRPC = () => {
    rpcIdx = (rpcIdx + 1) % heliusNodes.length;
    return heliusNodes[rpcIdx].conn;
};
const getLeastLoadedWsNode = () =>
    heliusNodes.reduce((best, n) => (n.activeSubs < best.activeSubs ? n : best), heliusNodes[0]);

let lastJupCallMs = 0;
let solPriceUsd = 140;

const watched = new Map();
const activeRecordings = new Map();
const recordedMints = new Set();
let globalTradeTimestamps = [];
let rawWsTimestamps = [];
let savedCount = 0;
let loggedFirstCreate = false;
let loggedLayoutWarn = false;
let ws = null;

if (fs.existsSync(OUTPUT_FILE)) {
    const lines = fs.readFileSync(OUTPUT_FILE, 'utf8').split('\n').filter(Boolean);
    for (const line of lines) {
        try {
            const obj = JSON.parse(line);
            if (obj.mint) recordedMints.add(obj.mint);
        } catch {}
    }
    savedCount = recordedMints.size;
    console.log(`📂 Caricati ${savedCount} record esistenti da ${path.basename(OUTPUT_FILE)}`);
}

const normSol = (v) => { const n = Number(v) || 0; return n > 1e6 ? n / 1e9 : n; };
const normTokens = (v) => { const n = Number(v) || 0; return n > 1e12 ? n / 1e6 : n; };

function deriveBondingCurvePDA(mint) {
    const [pda] = PublicKey.findProgramAddressSync(
        [Buffer.from("bonding-curve"), new PublicKey(mint).toBuffer()],
        PUMP_PROGRAM_ID
    );
    return pda;
}

function decodeCurveBuffer(raw) {
    if (!raw) return null;
    const data = Buffer.isBuffer(raw) ? raw : Buffer.from(raw);
    if (data.length < 49) return null;
    const vTok = Number(data.readBigUInt64LE(8)) / 1e6;
    const vSol = Number(data.readBigUInt64LE(16)) / 1e9;
    const realSol = Number(data.readBigUInt64LE(32)) / 1e9;
    const complete = data[48] === 1;
    if (!Number.isFinite(vSol) || !Number.isFinite(vTok) || vSol <= 0 || vTok <= 0) return null;
    return { vSol, vTok, realSol, complete };
}

const calcCurvePct = (vSol) => Math.min(100, parseFloat(((Math.max(0, vSol - 30) / 85) * 100).toFixed(2)));
const simBuyOnCurve = (vSol, vTok, solIn) => (vSol > 0 && vTok > 0 && solIn > 0) ? (vTok * (solIn * (1 - PUMP_FEE_RATE))) / (vSol + solIn * (1 - PUMP_FEE_RATE)) : 0;
const simSellOnCurve = (vSol, vTok, tokIn) => (vSol > 0 && vTok > 0 && tokIn > 0) ? ((vSol * tokIn) / (vTok + tokIn)) * (1 - PUMP_FEE_RATE) : 0;
const calcNetPnlPct = (solBack, solSpent) => solSpent > 0 ? parseFloat((((solBack - solSpent - ROUNDTRIP_GAS_SOL) / solSpent) * 100).toFixed(2)) : -100;

async function aggiornaPrezzoSol() {
    try {
        const res = await fetch("https://api.binance.com/api/v3/ticker/price?symbol=SOLUSDT");
        if (res.ok) {
            const d = await res.json();
            if (d.price) solPriceUsd = parseFloat(d.price);
        }
    } catch {}
}

async function leggiBondingCurveOnChain(mint, knownPda = null) {
    try {
        const pda = knownPda || deriveBondingCurvePDA(mint);
        const info = await getRPC().getAccountInfo(pda, "confirmed");
        return decodeCurveBuffer(info?.data);
    } catch {
        return null;
    }
}

async function quotaVenditaPostMigrazione(mint, tokensAmount) {
    const rawAmt = Math.floor(tokensAmount * 1e6);
    if (rawAmt <= 0) return null;

    const now = Date.now();
    if (now - lastJupCallMs >= 1150) {
        lastJupCallMs = now;
        try {
            const url = `https://api.jup.ag/swap/v1/quote?inputMint=${mint}&outputMint=${WSOL_MINT}&amount=${rawAmt}&slippageBps=100`;
            const headers = jupKey ? { "x-api-key": jupKey } : {};
            const res = await fetch(url, { headers });
            if (res.ok) {
                const d = await res.json();
                if (d?.outAmount) return Number(d.outAmount) / 1e9;
            }
        } catch {}
    }

    try {
        const res = await fetch(`https://api.dexscreener.com/latest/dex/tokens/${mint}`);
        if (res.ok) {
            const d = await res.json();
            const pair = (d.pairs || []).sort((a, b) => (b.liquidity?.usd || 0) - (a.liquidity?.usd || 0))[0];
            if (pair?.priceNative) return tokensAmount * parseFloat(pair.priceNative) * 0.975;
        }
    } catch {}
    return null;
}

async function raccogliSnapshotOnChain(mint, bondingCurvePDA, devWallet) {
    let top1NonCurvePct = -1, top5Pct = -1, top10Pct = -1;
    let uniqueRecentTraders = -1, ubiRatio = -1, devAlreadySold = null;

    try {
        const largest = await getRPC().getTokenLargestAccounts(new PublicKey(mint));
        const vals = largest?.value || [];
        if (vals.length >= 2) {
            const startIdx = (vals[0].uiAmount || 0) > 250_000_000 ? 1 : 0;
            const holders = vals.slice(startIdx);
            const sumPct = (arr) => parseFloat(((arr.reduce((a, b) => a + (b.uiAmount || 0), 0) / 1_000_000_000) * 100).toFixed(2));
            top1NonCurvePct = holders[0] ? sumPct([holders[0]]) : 0;
            top5Pct = sumPct(holders.slice(0, 5));
            top10Pct = sumPct(holders.slice(0, 10));
        }
    } catch {}

    try {
        const rpc = getRPC();
        const sigs = await rpc.getSignaturesForAddress(bondingCurvePDA, { limit: 12 }, "confirmed");
        const okSigs = sigs.filter(s => !s.err).slice(0, 10).map(s => s.signature);
        if (okSigs.length > 0) {
            const txs = await rpc.getParsedTransactions(okSigs, { maxSupportedTransactionVersion: 0, commitment: "confirmed" });
            const wallets = new Set();
            let validTx = 0, devSold = false;

            for (const tx of txs) {
                if (!tx?.meta || tx.meta.err) continue;
                const signer = tx.transaction.message.accountKeys[0]?.pubkey?.toString();
                if (!signer) continue;
                wallets.add(signer);
                validTx++;
                if (devWallet && signer === devWallet) {
                    const pre = (tx.meta.preTokenBalances || []).find(b => b.mint === mint && b.owner === devWallet);
                    const post = (tx.meta.postTokenBalances || []).find(b => b.mint === mint && b.owner === devWallet);
                    if ((post ? Number(post.uiTokenAmount?.uiAmount || 0) : 0) < (pre ? Number(pre.uiTokenAmount?.uiAmount || 0) : 0)) {
                        devSold = true;
                    }
                }
            }
            if (validTx > 0) {
                uniqueRecentTraders = wallets.size;
                ubiRatio = parseFloat((wallets.size / validTx).toFixed(3));
                devAlreadySold = devWallet ? devSold : null;
            }
        }
    } catch {}

    return { top1NonCurvePct, top5Pct, top10Pct, uniqueRecentTraders, ubiRatio, devAlreadySold };
}

function calcolaFeatureGiungla(st, snap) {
    const now = Date.now();
    const ageSec = parseFloat(((now - st.createdAt) / 1000).toFixed(1));
    const t15 = st.trades.filter(t => now - t.ts <= 15_000);
    const t60 = st.trades.filter(t => now - t.ts <= 60_000);

    const calcWindow = (arr) => {
        let buyVol = 0, sellVol = 0, buys = 0, sells = 0, maxBuy = 0, maxSell = 0;
        const buySizes = [];
        for (const tr of arr) {
            if (tr.type === "buy") {
                buys++; buyVol += tr.sol;
                if (tr.sol > maxBuy) maxBuy = tr.sol;
                if (tr.sol >= 0.05) buySizes.push(tr.sol);
            } else {
                sells++; sellVol += tr.sol;
                if (tr.sol > maxSell) maxSell = tr.sol;
            }
        }
        const totalVol = buyVol + sellVol;
        let sizeCV = 0;
        if (buySizes.length >= 3) {
            const mean = buySizes.reduce((a, b) => a + b, 0) / buySizes.length;
            const variance = buySizes.reduce((a, b) => a + (b - mean) ** 2, 0) / buySizes.length;
            sizeCV = mean > 0 ? Math.sqrt(variance) / mean : 0;
        }
        return {
            buys, sells, totalTx: buys + sells,
            buyVol: parseFloat(buyVol.toFixed(3)),
            sellVol: parseFloat(sellVol.toFixed(3)),
            totalVol: parseFloat(totalVol.toFixed(3)),
            netInflowSol: parseFloat((buyVol - sellVol).toFixed(3)),
            buyPressure: parseFloat((totalVol > 0 ? (buyVol / totalVol) * 100 : 50).toFixed(1)),
            maxBuy: parseFloat(maxBuy.toFixed(3)),
            maxSell: parseFloat(maxSell.toFixed(3)),
            sizeVarianceCV: parseFloat(sizeCV.toFixed(3))
        };
    };

    const w15 = calcWindow(t15);
    const w60 = calcWindow(t60);
    const curvePct = calcCurvePct(st.vSol);
    const realSolInCurve = parseFloat(Math.max(0, st.vSol - 30).toFixed(3));
    const mcSol = st.vTok > 0 ? parseFloat(((st.vSol / st.vTok) * 1_000_000_000).toFixed(2)) : 0;
    const mcUsd = Math.round(mcSol * solPriceUsd);

    globalTradeTimestamps = globalTradeTimestamps.filter(ts => now - ts <= 60_000);

    return {
        ageSec,
        source: st.source,
        curvePct,
        realSolInCurve,
        solToGraduation: parseFloat(Math.max(0, 85 - realSolInCurve).toFixed(2)),
        mcSol, mcUsd,
        solPriceUsd: parseFloat(solPriceUsd.toFixed(2)),
        drawdownFromPeakPct: st.peakVSol > 30 ? parseFloat((((st.vSol - st.peakVSol) / st.peakVSol) * 100).toFixed(2)) : 0,
        curveImpulse15sPct: st.vSol > 0 ? parseFloat(((w15.netInflowSol / st.vSol) * 100).toFixed(2)) : 0,
        earlyBurstBuys2s: st.earlyBurstBuys2s,
        devInitialBuySol: parseFloat((st.devInitialBuySol || 0).toFixed(3)),
        devAlreadySold: snap.devAlreadySold,
        uniqueRecentTraders: snap.uniqueRecentTraders,
        ubiRatio: snap.ubiRatio,
        top1NonCurvePct: snap.top1NonCurvePct,
        top5Pct: snap.top5Pct,
        top10Pct: snap.top10Pct,
        w15, w60,
        marketActivityTx60s: globalTradeTimestamps.length
    };
}

async function avviaRegistrazioneTraiettoria(st) {
    const mint = st.mint;
    if (activeRecordings.has(mint) || recordedMints.has(mint)) return;
    if (activeRecordings.size >= MAX_ACTIVE_RECORDINGS) return;

    const rec = {
        mint, symbol: st.symbol, triggerTs: Date.now(), ready: false,
        migrated: st.migrated || false, tokensHeld: 0, entryVSol: 0, entryVTok: 0, entryMcSol: 0,
        mfePct: -999, maePct: 999, timeToMfeSec: 0, timeToMaeSec: 0,
        checkpoints: {}, path5s: [], recent5sBuys: 0, recent5sSells: 0,
        lastKnownPnlPct: -3.5, lastCurvePct: calcCurvePct(st.vSol), features: null, timers: []
    };
    activeRecordings.set(mint, rec);

    const [snap] = await Promise.all([
        raccogliSnapshotOnChain(mint, st.pda, st.devWallet),
        new Promise(r => setTimeout(r, ENTRY_LATENCY_MS))
    ]);

    rec.features = calcolaFeatureGiungla(st, snap);
    if (st.vSol <= 0 || st.vTok <= 0) { activeRecordings.delete(mint); return; }

    rec.entryVSol = st.vSol;
    rec.entryVTok = st.vTok;
    rec.entryMcSol = parseFloat(((st.vSol / st.vTok) * 1_000_000_000).toFixed(2));
    rec.tokensHeld = simBuyOnCurve(st.vSol, st.vTok, SIM_TRADE_SOL);
    rec.entrySlippageVsTriggerPct = st.triggerVSol > 0
        ? parseFloat((((st.vSol - st.triggerVSol) / st.triggerVSol) * 100).toFixed(2)) : 0;
    rec.ready = true;

    const entryTime = Date.now();
    console.log(
        `🎥 [REC START #${activeRecordings.size}] $${st.symbol} (${st.source}) | ` +
        `Curva: ${rec.features.curvePct}% | MC: $${rec.features.mcUsd} | BP15s: ${rec.features.w15.buyPressure}% | ` +
        `Top5: ${rec.features.top5Pct}% | UBI: ${rec.features.ubiRatio}`
    );

    async function campionaPrezzoAttuale(forzaOnChain = false) {
        const elapsedSec = Math.round((Date.now() - entryTime) / 1000);
        let solBack = null, curvePct = rec.lastCurvePct;

        if (!rec.migrated && !st.migrated) {
            let vSol = st.vSol, vTok = st.vTok;
            if (forzaOnChain || (Date.now() - st.lastTradeTs > 15_000)) {
                const onChain = await leggiBondingCurveOnChain(mint, st.pda);
                if (onChain) {
                    if (onChain.complete) { rec.migrated = true; st.migrated = true; }
                    else { vSol = onChain.vSol; vTok = onChain.vTok; st.vSol = vSol; st.vTok = vTok; }
                }
            }
            if (!rec.migrated) {
                solBack = simSellOnCurve(vSol, vTok, rec.tokensHeld);
                curvePct = calcCurvePct(vSol);
            }
        }

        if (rec.migrated) {
            curvePct = 100;
            const postSol = await quotaVenditaPostMigrazione(mint, rec.tokensHeld);
            if (postSol !== null) solBack = postSol;
        }

        if (solBack !== null) {
            const pnl = calcNetPnlPct(solBack, SIM_TRADE_SOL);
            rec.lastKnownPnlPct = pnl;
            rec.lastCurvePct = curvePct;
            if (pnl > rec.mfePct) { rec.mfePct = pnl; rec.timeToMfeSec = elapsedSec; }
            if (pnl < rec.maePct) { rec.maePct = pnl; rec.timeToMaeSec = elapsedSec; }
            return { pnl, curvePct };
        }
        return { pnl: rec.lastKnownPnlPct, curvePct: rec.lastCurvePct };
    }

    rec.onLiveTick = (type, sol, vSol, vTok) => {
        if (!rec.ready || rec.migrated) return;
        if (type === "buy") rec.recent5sBuys += sol;
        else rec.recent5sSells += sol;
        const pnl = calcNetPnlPct(simSellOnCurve(vSol, vTok, rec.tokensHeld), SIM_TRADE_SOL);
        const elapsedSec = Math.round((Date.now() - entryTime) / 1000);
        rec.lastKnownPnlPct = pnl;
        rec.lastCurvePct = calcCurvePct(vSol);
        if (pnl > rec.mfePct) { rec.mfePct = pnl; rec.timeToMfeSec = elapsedSec; }
        if (pnl < rec.maePct) { rec.maePct = pnl; rec.timeToMaeSec = elapsedSec; }
    };

    let tickStep = 0;
    const interval5s = setInterval(async () => {
        tickStep += 5;
        const isCheckpoint = CHECKPOINTS_SEC.includes(tickStep);
        const { pnl, curvePct } = await campionaPrezzoAttuale(isCheckpoint);

        rec.path5s.push([tickStep, pnl, curvePct, parseFloat(rec.recent5sBuys.toFixed(3)), parseFloat(rec.recent5sSells.toFixed(3))]);
        rec.recent5sBuys = 0;
        rec.recent5sSells = 0;

        if (isCheckpoint) rec.checkpoints[`t${tickStep}s`] = pnl;
        if (tickStep >= RECORD_DURATION_SEC) {
            clearInterval(interval5s);
            finalizzaESalvaRecord(rec);
        }
    }, 5000);

    rec.timers.push(interval5s);
}

function finalizzaESalvaRecord(rec) {
    for (const t of rec.timers) clearInterval(t);
    activeRecordings.delete(rec.mint);
    recordedMints.add(rec.mint);
    rimuoviTokenOsservato(rec.mint);

    const recordFinale = {
        ts: rec.triggerTs,
        isoTime: new Date(rec.triggerTs).toISOString(),
        mint: rec.mint,
        symbol: rec.symbol,
        simSizeSol: SIM_TRADE_SOL,
        feePerSidePct: PUMP_FEE_RATE * 100,
        entryMcSol: rec.entryMcSol,
        entrySlippage1500msPct: rec.entrySlippageVsTriggerPct,
        migratedDuringWindow: rec.migrated,
        features: rec.features,
        outcomes: {
            ...rec.checkpoints,
            mfePct: rec.mfePct === -999 ? rec.lastKnownPnlPct : rec.mfePct,
            maePct: rec.maePct === 999 ? rec.lastKnownPnlPct : rec.maePct,
            timeToMfeSec: rec.timeToMfeSec,
            timeToMaeSec: rec.timeToMaeSec
        },
        path5s: rec.path5s
    };

    try {
        fs.appendFileSync(OUTPUT_FILE, JSON.stringify(recordFinale) + "\n", 'utf8');
        savedCount++;
        const icon = (rec.mfePct >= 15) ? "🟢" : ((rec.checkpoints.t60s ?? -10) < -15 ? "🔴" : "⚪");
        console.log(
            `${icon} [SAVED #${savedCount}] $${rec.symbol} | t30s: ${rec.checkpoints.t30s ?? 'N/A'}% | ` +
            `t60s: ${rec.checkpoints.t60s ?? 'N/A'}% | MFE: +${recordFinale.outcomes.mfePct}% (@${rec.timeToMfeSec}s) | ` +
            `MAE: ${recordFinale.outcomes.maePct}%${rec.migrated ? " | 🎓 MIGRATO" : ""}`
        );
    } catch (e) {
        console.error("❌ Errore scrittura JSONL:", e.message);
    }
}

function controllaTrigger(st) {
    if (st.triggered || recordedMints.has(st.mint) || activeRecordings.has(st.mint)) return;
    if (activeRecordings.size >= MAX_ACTIVE_RECORDINGS) return;

    const now = Date.now();
    if ((now - st.createdAt) / 1000 < MIN_AGE_TRIGGER_SEC) return;

    const recent30s = st.trades.filter(t => now - t.ts <= 30_000);
    const vol30s = recent30s.reduce((s, t) => s + t.sol, 0);
    const curvePct = calcCurvePct(st.vSol);

    const isAliveEarly = recent30s.length >= 2 && vol30s >= 0.25;
    const isAliveMidCurve = curvePct >= 10 && recent30s.length >= 2 && vol30s >= 0.20;

    if (isAliveEarly || isAliveMidCurve) {
        st.triggered = true;
        st.triggerVSol = st.vSol;
        avviaRegistrazioneTraiettoria(st);
    }
}

function agganciaCurvaSuHelius(st) {
    const node = getLeastLoadedWsNode();
    st.wsNode = node;
    node.activeSubs++;

    st.wsSubId = node.conn.onAccountChange(
        st.pda,
        (accInfo) => {
            const now = Date.now();
            rawWsTimestamps.push(now);

            const decoded = decodeCurveBuffer(accInfo?.data);
            if (!decoded) {
                if (!loggedLayoutWarn) {
                    loggedLayoutWarn = true;
                    console.log(`⚠️ [DEBUG] Callback WS ricevuto ma buffer non decodificato (len=${accInfo?.data?.length})`);
                }
                return;
            }

            if (decoded.complete) {
                st.migrated = true;
                const rec = activeRecordings.get(st.mint);
                if (rec) rec.migrated = true;
                return;
            }

            const deltaSol = decoded.vSol - st.vSol;
            st.vSol = decoded.vSol;
            st.vTok = decoded.vTok;
            if (st.vSol > st.peakVSol) st.peakVSol = st.vSol;

            if (Math.abs(deltaSol) < 0.001) return;

            const type = deltaSol > 0 ? "buy" : "sell";
            const solAmt = Math.abs(deltaSol);

            st.lastTradeTs = now;
            globalTradeTimestamps.push(now);

            if (type === "buy" && (now - st.createdAt <= 2500)) st.earlyBurstBuys2s++;

            st.trades.push({ ts: now, type, sol: solAmt });
            if (st.trades.length > 200) st.trades = st.trades.filter(t => now - t.ts <= 90_000);

            const rec = activeRecordings.get(st.mint);
            if (rec && rec.onLiveTick) rec.onLiveTick(type, solAmt, st.vSol, st.vTok);
            else controllaTrigger(st);
        },
        "processed"
    );
}

function rimuoviTokenOsservato(mint) {
    const st = watched.get(mint);
    if (!st) return;
    if (st.wsNode && st.wsSubId !== null) {
        st.wsNode.conn.removeAccountChangeListener(st.wsSubId).catch(() => {});
        st.wsNode.activeSubs = Math.max(0, st.wsNode.activeSubs - 1);
    }
    watched.delete(mint);
}

function aggiungiTokenDaOsservare(mint, opts = {}) {
    if (watched.has(mint) || recordedMints.has(mint) || activeRecordings.has(mint)) return;
    if (watched.size >= MAX_WATCHED_TOKENS) return;

    let pda;
    try {
        pda = opts.bondingCurveKey ? new PublicKey(opts.bondingCurveKey) : deriveBondingCurvePDA(mint);
    } catch {
        return;
    }

    const now = Date.now();
    const vSol = normSol(opts.vSol || 30);
    const vTok = normTokens(opts.vTok || 1_073_000_000);

    const st = {
        mint, pda,
        symbol: (opts.symbol || mint.slice(0, 5)).replace(/[\r\n]/g, "").slice(0, 12),
        source: opts.source || "new_launch",
        createdAt: opts.createdAt || now,
        lastTradeTs: now,
        devWallet: opts.devWallet || null,
        devInitialBuySol: normSol(opts.devInitialBuySol || 0),
        earlyBurstBuys2s: 0,
        vSol, vTok, peakVSol: vSol,
        migrated: false, triggered: false, triggerVSol: vSol,
        trades: [], wsNode: null, wsSubId: null
    };

    watched.set(mint, st);
    agganciaCurvaSuHelius(st);
}

function gestisciMessaggioPumpPortal(raw) {
    let msg;
    try { msg = JSON.parse(raw.toString()); } catch { return; }
    const mint = msg.mint;
    if (!mint) return;

    if (msg.txType === "migrate" || msg.pool === "pump-amm" || msg.pool === "raydium") {
        const st = watched.get(mint);
        if (st) st.migrated = true;
        const rec = activeRecordings.get(mint);
        if (rec) rec.migrated = true;
        return;
    }

    if (msg.txType === "create") {
        if (!loggedFirstCreate) {
            loggedFirstCreate = true;
            console.log(`🔎 [DEBUG 1° CREATE] symbol=${msg.symbol} | pool=${msg.pool} | hasCurveKey=${!!msg.bondingCurveKey} | vSol=${msg.vSolInBondingCurve}`);
        }
        // Filtra solo lanci Pump.fun veri (ignora eventuali altri launchpad con layout diverso)
        if (msg.pool && msg.pool !== "pump") return;

        aggiungiTokenDaOsservare(mint, {
            symbol: msg.symbol,
            source: "new_launch",
            createdAt: Date.now(),
            bondingCurveKey: msg.bondingCurveKey,
            devWallet: msg.traderPublicKey,
            devInitialBuySol: msg.solAmount || 0,
            vSol: msg.vSolInBondingCurve || 30,
            vTok: msg.vTokensInBondingCurve || 1_073_000_000
        });
    }
}

// 🔥 CATTURA SUBITO TOKEN PUMP.FUN ATTIVI IN QUESTO SECONDO (Zero attese su lanci morti!)
async function catturaTokenAttiviOra() {
    let aggiunti = 0;

    // Fonte 1: API live Pump.fun ordinata per ultimo trade eseguito
    try {
        const res = await fetch("https://frontend-api-v3.pump.fun/coins?offset=0&limit=18&sort=last_trade_timestamp&order=DESC&includeNsfw=false");
        if (res.ok) {
            const coins = await res.json();
            if (Array.isArray(coins)) {
                for (const c of coins) {
                    if (watched.size >= MAX_WATCHED_TOKENS) break;
                    if (!c?.mint || c.complete === true) continue;
                    if (watched.has(c.mint) || recordedMints.has(c.mint)) continue;

                    aggiungiTokenDaOsservare(c.mint, {
                        symbol: c.symbol || c.mint.slice(0, 5),
                        source: "active_pump",
                        createdAt: c.created_timestamp || (Date.now() - 60_000),
                        bondingCurveKey: c.bonding_curve,
                        devWallet: c.creator,
                        vSol: c.virtual_sol_reserves || 30e9,
                        vTok: c.virtual_token_reserves || 1073000000e6
                    });
                    aggiunti++;
                }
            }
        }
    } catch {}

    // Fonte 2: Backup DexScreener boosts (token che finiscono con "pump")
    if (aggiunti < 4) {
        try {
            const res = await fetch("https://api.dexscreener.com/token-boosts/latest/v1");
            if (res.ok) {
                const list = await res.json();
                const pumpMints = (Array.isArray(list) ? list : [])
                    .filter(b => b.chainId === "solana" && b.tokenAddress?.endsWith("pump"))
                    .map(b => b.tokenAddress)
                    .filter(m => !watched.has(m) && !recordedMints.has(m))
                    .slice(0, 6);

                for (const mint of pumpMints) {
                    if (watched.size >= MAX_WATCHED_TOKENS) break;
                    const curve = await leggiBondingCurveOnChain(mint);
                    if (!curve || curve.complete || curve.vSol <= 30.5) continue;
                    aggiungiTokenDaOsservare(mint, {
                        symbol: mint.slice(0, 5),
                        source: "mid_curve",
                        createdAt: Date.now() - 120_000,
                        vSol: curve.vSol,
                        vTok: curve.vTok
                    });
                    aggiunti++;
                    await new Promise(r => setTimeout(r, 250));
                }
            }
        } catch {}
    }

    if (aggiunti > 0) console.log(`🔥 Agganciati ${aggiunti} token Pump.fun attivi ora.`);
}

function pulisciTokenInattivi() {
    const now = Date.now();
    for (const [mint, st] of watched.entries()) {
        if (activeRecordings.has(mint)) continue;
        if ((now - st.lastTradeTs > SILENT_EVICT_MS) || (now - st.createdAt > 5 * 60 * 1000)) {
            rimuoviTokenOsservato(mint);
        }
    }
}

let reconnectDelay = 2000;
function connettiPumpPortal() {
    ws = new WebSocket("wss://pumpportal.fun/api/data");
    ws.on('open', () => {
        reconnectDelay = 2000;
        console.log("✅ PumpPortal connesso (NewToken + Migration).");
        ws.send(JSON.stringify({ method: "subscribeNewToken" }));
        ws.send(JSON.stringify({ method: "subscribeMigration" }));
    });
    ws.on('message', gestisciMessaggioPumpPortal);
    ws.on('close', () => {
        setTimeout(connettiPumpPortal, reconnectDelay);
        reconnectDelay = Math.min(30_000, reconnectDelay * 2);
    });
    ws.on('error', (err) => console.log("⚠️ Errore PumpPortal WS:", err.message));
}

async function avvia() {
    console.log("==============================================================");
    console.log("🐅 RECORDER LEGGE DELLA GIUNGLA V3 (Active Pump + Helius PDA)");
    console.log(`📁 Output: ${OUTPUT_FILE}`);
    console.log(`🔑 Nodi Helius: ${heliusNodes.length} (Max ${MAX_WATCHED_TOKENS} token live)`);
    console.log("==============================================================\n");

    await aggiornaPrezzoSol();
    await catturaTokenAttiviOra(); // Parte SUBITO all'avvio!
    connettiPumpPortal();

    setInterval(aggiornaPrezzoSol, 5 * 60 * 1000);
    setInterval(pulisciTokenInattivi, 15_000);
    setInterval(catturaTokenAttiviOra, 45_000);

    setInterval(() => {
        const now = Date.now();
        globalTradeTimestamps = globalTradeTimestamps.filter(ts => now - ts <= 60_000);
        rawWsTimestamps = rawWsTimestamps.filter(ts => now - ts <= 60_000);
        const subsInfo = heliusNodes.map(n => `K${n.id}:${n.activeSubs}`).join(" ");
        console.log(
            `📊 [STATUS] Salvati: ${savedCount} | In rec: ${activeRecordings.size}/${MAX_ACTIVE_RECORDINGS} | ` +
            `Osservati: ${watched.size}/${MAX_WATCHED_TOKENS} (${subsInfo}) | RawWS/60s: ${rawWsTimestamps.length} | ` +
            `TradePDA/60s: ${globalTradeTimestamps.length} | SOL: $${solPriceUsd.toFixed(1)}`
        );
    }, 20_000);
}

process.on('SIGINT', () => {
    console.log(`\n🛑 Chiusura pulita. Record totali salvati: ${savedCount}`);
    for (const mint of Array.from(watched.keys())) rimuoviTokenOsservato(mint);
    if (ws) ws.close();
    process.exit(0);
});

avvia();