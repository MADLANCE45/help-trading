// recorder_ob.js — V2 (Hyperliquid BBO + Trades + L2 + OKX 100ms L2 Lead Sensor)
// Output: dataset_ob.jsonl (0€, zero API key, pronto per OpenEvolve LONG/SHORT)
const fs = require('fs');
const path = require('path');
const WebSocket = require('ws');

// =====================================================================
// 1. CONFIGURAZIONE REALISTICA (Esecuzione Hyperliquid + Sensore L2 OKX 100ms)
// =====================================================================
const OUTPUT_FILE = path.join(__dirname, 'dataset_ob.jsonl');
const HL_WS_URL = 'wss://api.hyperliquid.xyz/ws';
const OKX_WS_URL = 'wss://ws.okx.com:8443/ws/v5/public';
const COINS = ['SOL', 'ETH', 'BTC', 'DOGE', 'XRP'];

const ROUNDTRIP_TAKER_FEE_PCT = 0.09; // 0.045% per lato (fee taker reale Hyperliquid)
const ENTRY_LATENCY_MS = 400;         // 400ms ritardo realistico PC -> Hyperliquid
const RECORD_DURATION_SEC = 180;      // 3 minuti di traiettoria futura
const SAMPLE_INTERVAL_MS = 2000;      // Campione ogni 2s (90 punti in path2s)
const CHECKPOINTS_SEC = [10, 20, 30, 60, 120, 180];

const WARMUP_MS = 35_000;             // 35s iniziali per calibrare i volumi
const TRIGGER_COOLDOWN_MS = 18_000;   // Max 1 trigger ogni 18s per coin
const MAX_ACTIVE_PER_COIN = 4;

// Soglie tarate sul flusso reale (anche weekend) per catturare sia onde vere che spoofing
const COIN_THRESHOLDS = {
    SOL:  { minBurstUsd5s: 2500,  minImpulseBps5s: 4.5 },
    ETH:  { minBurstUsd5s: 6000,  minImpulseBps5s: 4.0 },
    BTC:  { minBurstUsd5s: 12000, minImpulseBps5s: 3.0 },
    DOGE: { minBurstUsd5s: 1500,  minImpulseBps5s: 5.5 },
    XRP:  { minBurstUsd5s: 2000,  minImpulseBps5s: 5.0 }
};

// =====================================================================
// 2. STATO IN MEMORIA
// =====================================================================
const coinState = {};
for (const c of COINS) {
    coinState[c] = {
        coin: c,
        startedAt: Date.now(),
        lastTriggerTs: 0,
        // Hyperliquid live quote & depth (esecuzione reale)
        bestBid: 0,
        bestAsk: 0,
        mid: 0,
        lastTradePx: 0,
        spreadBps: 0,
        hlObi5: 0,
        hlBidDepth5Usd: 0,
        hlAskDepth5Usd: 0,
        // OKX 100ms L2 sensor (microstruttura ad alta frequenza)
        okxMid: 0,
        okxObi3: 0,
        okxObi5: 0,
        okxBidDepth5: 0,
        okxAskDepth5: 0,
        okxWallRatio: 0,
        okxLastTs: 0,
        // Serie storiche 65s
        lastHistTs: 0,
        history: [],          // [{ ts, mid, obi5, bidDepth5, askDepth5 }]
        trades: [],           // [{ ts, side: 'B'|'A', px, sz, usd }]
        activeRecordings: []
    };
}

let savedCount = 0;
let hlWs = null, hlPingTimer = null, hlReconnectDelay = 2000;
let okxWs = null, okxPingTimer = null, okxReconnectDelay = 2000;
let hlBboCount = 0, hlL2Count = 0, hlTradeCount = 0, okxL2Count = 0;

if (fs.existsSync(OUTPUT_FILE)) {
    savedCount = fs.readFileSync(OUTPUT_FILE, 'utf8').split('\n').filter(Boolean).length;
    console.log(`📂 Trovati ${savedCount} record esistenti in ${path.basename(OUTPUT_FILE)}`);
}

// =====================================================================
// 3. HELPER MATEMATICI MICROSTRUTTURA
// =====================================================================
const r2 = (n) => Math.round(n * 100) / 100;
const r3 = (n) => Math.round(n * 1000) / 1000;
const r4 = (n) => Math.round(n * 10000) / 10000;
const fmtPct = (n) => `${n >= 0 ? '+' : ''}${n}%`;

function getEffectiveQuotes(st) {
    if (st.bestBid > 0 && st.bestAsk > 0) {
        return { bid: st.bestBid, ask: st.bestAsk, mid: (st.bestBid + st.bestAsk) / 2 };
    }
    if (st.lastTradePx > 0) {
        const halfSpread = st.lastTradePx * 0.0001; // fallback 2 bps spread
        return { bid: st.lastTradePx - halfSpread, ask: st.lastTradePx + halfSpread, mid: st.lastTradePx };
    }
    return { bid: 0, ask: 0, mid: 0 };
}

function calcLongNetPct(entryAsk, exitBid) {
    if (entryAsk <= 0 || exitBid <= 0) return 0;
    return r4((((exitBid - entryAsk) / entryAsk) * 100) - ROUNDTRIP_TAKER_FEE_PCT);
}

function calcShortNetPct(entryBid, exitAsk) {
    if (entryBid <= 0 || exitAsk <= 0) return 0;
    return r4((((entryBid - exitAsk) / entryBid) * 100) - ROUNDTRIP_TAKER_FEE_PCT);
}

function calcolaFinestraTrade(trades, now, windowMs) {
    let buys = 0, sells = 0, buyUsd = 0, sellUsd = 0, maxTradeUsd = 0, sumPxUsd = 0;
    for (let i = trades.length - 1; i >= 0; i--) {
        const t = trades[i];
        if (now - t.ts > windowMs) break;
        if (t.side === 'B') { buys++; buyUsd += t.usd; }
        else { sells++; sellUsd += t.usd; }
        if (t.usd > maxTradeUsd) maxTradeUsd = t.usd;
        sumPxUsd += t.px * t.usd;
    }
    const totalUsd = buyUsd + sellUsd;
    return {
        buys,
        sells,
        totalTrades: buys + sells,
        buyUsd: Math.round(buyUsd),
        sellUsd: Math.round(sellUsd),
        totalUsd: Math.round(totalUsd),
        deltaUsd: Math.round(buyUsd - sellUsd),
        buyPressure: r2(totalUsd > 0 ? (buyUsd / totalUsd) * 100 : 50),
        maxTradeUsd: Math.round(maxTradeUsd),
        vwap: totalUsd > 0 ? sumPxUsd / totalUsd : 0
    };
}

function getHistAtAgo(hist, now, agoMs) {
    const target = now - agoMs;
    for (let i = hist.length - 1; i >= 0; i--) {
        if (hist[i].ts <= target) return hist[i];
    }
    return hist[0] || null;
}

function pushHistoryIfDue(st, now) {
    if (st.mid <= 0 || now - st.lastHistTs < 250) return;
    st.lastHistTs = now;
    const useOkx = (now - st.okxLastTs < 5000) && st.okxBidDepth5 > 0;
    const basisBps = (useOkx && st.okxMid > 0) ? ((st.okxMid - st.mid) / st.mid) * 10_000 : null;
    st.history.push({
        ts: now,
        mid: st.mid,
        obi5: useOkx ? st.okxObi5 : st.hlObi5,
        bidDepth5: useOkx ? st.okxBidDepth5 : st.hlBidDepth5Usd,
        askDepth5: useOkx ? st.okxAskDepth5 : st.hlAskDepth5Usd,
        basisBps
    });
    while (st.history.length > 0 && now - st.history[0].ts > 65_000) {
        st.history.shift();
    }
}

function getAvgBasisBps(st) {
    let sum = 0, cnt = 0;
    for (let i = 0; i < st.history.length; i++) {
        if (st.history[i].basisBps !== null && st.history[i].basisBps !== undefined) {
            sum += st.history[i].basisBps;
            cnt++;
        }
    }
    return cnt >= 15 ? sum / cnt : null;
}

function calcolaFeatureOB(st, now) {
    const w2  = calcolaFinestraTrade(st.trades, now, 2_000);
    const w5  = calcolaFinestraTrade(st.trades, now, 5_000);
    const w10 = calcolaFinestraTrade(st.trades, now, 10_000);
    const w30 = calcolaFinestraTrade(st.trades, now, 30_000);
    const w60 = calcolaFinestraTrade(st.trades, now, 60_000);

    const h2  = getHistAtAgo(st.history, now, 2_000);
    const h5  = getHistAtAgo(st.history, now, 5_000);
    const h10 = getHistAtAgo(st.history, now, 10_000);
    const h30 = getHistAtAgo(st.history, now, 30_000);

    const useOkx = (now - st.okxLastTs < 5000) && st.okxMid > 0;
    const currObi3 = useOkx ? st.okxObi3 : st.hlObi5;
    const currObi5 = useOkx ? st.okxObi5 : st.hlObi5;
    const currBidD = useOkx ? st.okxBidDepth5 : st.hlBidDepth5Usd;
    const currAskD = useOkx ? st.okxAskDepth5 : st.hlAskDepth5Usd;

    const bpsFrom = (oldMid) => (oldMid && oldMid > 0) ? r2(((st.mid - oldMid) / oldMid) * 10_000) : 0;
    const pctChange = (curr, old) => (old && old > 0) ? r2(((curr - old) / old) * 100) : 0;

    const avg5sUsd60 = w60.totalUsd / 12;
    const volRatio5sVs60s = avg5sUsd60 > 0 ? r2(w5.totalUsd / avg5sUsd60) : 0;
    const vwapDist30sBps = (w30.vwap > 0) ? r2(((st.mid - w30.vwap) / w30.vwap) * 10_000) : 0;
    const rawBasisBps = (useOkx && st.mid > 0) ? ((st.okxMid - st.mid) / st.mid) * 10_000 : 0;
    const avgBasisBps = getAvgBasisBps(st);
    const okxLeadBps = (useOkx && avgBasisBps !== null) ? r2(rawBasisBps - avgBasisBps) : 0;

    const dirScore = w5.deltaUsd !== 0 ? w5.deltaUsd : currObi5;

    return {
        coin: st.coin,
        hourUtc: new Date(now).getUTCHours(),
        triggerSide: dirScore >= 0 ? 'UP' : 'DOWN',
        midPrice: r4(st.mid),
        spreadBps: r2(st.spreadBps),
        obi3: r3(currObi3),
        obi5: r3(currObi5),
        hlObi5: r3(st.hlObi5),
        wallRatio: r3(st.okxWallRatio),
        okxLeadBps,
        obi5Change5s: h5 ? r3(currObi5 - h5.obi5) : 0,
        bidDepthChange5sPct: h5 ? pctChange(currBidD, h5.bidDepth5) : 0,
        askDepthChange5sPct: h5 ? pctChange(currAskD, h5.askDepth5) : 0,
        hlBidDepth5Usd: Math.round(st.hlBidDepth5Usd),
        hlAskDepth5Usd: Math.round(st.hlAskDepth5Usd),
        priceChange2sBps: bpsFrom(h2?.mid),
        priceChange5sBps: bpsFrom(h5?.mid),
        priceChange10sBps: bpsFrom(h10?.mid),
        priceChange30sBps: bpsFrom(h30?.mid),
        vwapDist30sBps,
        volRatio5sVs60s,
        w2:  { buys: w2.buys, sells: w2.sells, totalTrades: w2.totalTrades, buyUsd: w2.buyUsd, sellUsd: w2.sellUsd, deltaUsd: w2.deltaUsd, buyPressure: w2.buyPressure, maxTradeUsd: w2.maxTradeUsd },
        w5:  { buys: w5.buys, sells: w5.sells, totalTrades: w5.totalTrades, buyUsd: w5.buyUsd, sellUsd: w5.sellUsd, deltaUsd: w5.deltaUsd, buyPressure: w5.buyPressure, maxTradeUsd: w5.maxTradeUsd },
        w10: { buys: w10.buys, sells: w10.sells, totalTrades: w10.totalTrades, buyUsd: w10.buyUsd, sellUsd: w10.sellUsd, deltaUsd: w10.deltaUsd, buyPressure: w10.buyPressure, maxTradeUsd: w10.maxTradeUsd },
        w30: { buys: w30.buys, sells: w30.sells, totalTrades: w30.totalTrades, buyUsd: w30.buyUsd, sellUsd: w30.sellUsd, deltaUsd: w30.deltaUsd, buyPressure: w30.buyPressure, maxTradeUsd: w30.maxTradeUsd }
    };
}

// =====================================================================
// 4. REGISTRAZIONE TRAIETTORIA FUTURA (180s OGNI 2 SECONDI)
// =====================================================================
function avviaRegistrazione(st, triggerReason, featuresAtTrigger) {
    const triggerTs = Date.now();
    const triggerMid = st.mid;

    const rec = {
        coin: st.coin,
        triggerTs,
        triggerReason,
        features: featuresAtTrigger,
        ready: false,
        entryBid: 0,
        entryAsk: 0,
        entrySlippage400msBps: 0,
        longMfePct: -999,
        longMaePct: 999,
        shortMfePct: -999,
        shortMaePct: 999,
        longCheckpoints: {},
        shortCheckpoints: {},
        path2s: [], // [sec, longNetPct, shortNetPct, obi5, buyUsd2s, sellUsd2s, okxLeadBps]
        recentBuyUsd: 0,
        recentSellUsd: 0,
        timer: null
    };

    st.activeRecordings.push(rec);

    setTimeout(() => {
        const q = getEffectiveQuotes(st);
        if (q.bid <= 0 || q.ask <= 0) {
            st.activeRecordings = st.activeRecordings.filter(r => r !== rec);
            return;
        }
        rec.entryBid = q.bid;
        rec.entryAsk = q.ask;
        rec.entrySlippage400msBps = triggerMid > 0 ? r2(((q.mid - triggerMid) / triggerMid) * 10_000) : 0;
        rec.ready = true;

        const dirIcon = featuresAtTrigger.triggerSide === 'UP' ? '🟢 UP' : '🔴 DOWN';
        console.log(
            `🎥 [REC ${st.coin}] ${dirIcon} (${triggerReason}) | Mid: $${r4(q.mid)} | ` +
            `OBI5: ${featuresAtTrigger.obi5} | Δ5s: $${featuresAtTrigger.w5.deltaUsd} | ` +
            `Spike: ${featuresAtTrigger.volRatio5sVs60s}x | 5s: ${featuresAtTrigger.priceChange5sBps}bps | ` +
            `OKXLead: ${featuresAtTrigger.okxLeadBps}bps`
        );

        let elapsedSec = 0;
        rec.timer = setInterval(() => {
            elapsedSec += SAMPLE_INTERVAL_MS / 1000;
            const liveQ = getEffectiveQuotes(st);
            const longPnl = calcLongNetPct(rec.entryAsk, liveQ.bid);
            const shortPnl = calcShortNetPct(rec.entryBid, liveQ.ask);

            if (longPnl > rec.longMfePct) rec.longMfePct = longPnl;
            if (longPnl < rec.longMaePct) rec.longMaePct = longPnl;
            if (shortPnl > rec.shortMfePct) rec.shortMfePct = shortPnl;
            if (shortPnl < rec.shortMaePct) rec.shortMaePct = shortPnl;

            const now = Date.now();
            const useOkx = (now - st.okxLastTs < 5000) && st.okxMid > 0;
            const obiNow = r3(useOkx ? st.okxObi5 : st.hlObi5);
            const avgB = getAvgBasisBps(st);
            const rawB = (useOkx && liveQ.mid > 0) ? ((st.okxMid - liveQ.mid) / liveQ.mid) * 10_000 : 0;
            const leadNow = (useOkx && avgB !== null) ? r2(rawB - avgB) : 0;

            rec.path2s.push([
                elapsedSec,
                longPnl,
                shortPnl,
                obiNow,
                Math.round(rec.recentBuyUsd),
                Math.round(rec.recentSellUsd),
                leadNow
            ]);
            rec.recentBuyUsd = 0;
            rec.recentSellUsd = 0;

            if (CHECKPOINTS_SEC.includes(elapsedSec)) {
                rec.longCheckpoints[`t${elapsedSec}s`] = longPnl;
                rec.shortCheckpoints[`t${elapsedSec}s`] = shortPnl;
            }

            if (elapsedSec >= RECORD_DURATION_SEC) {
                clearInterval(rec.timer);
                st.activeRecordings = st.activeRecordings.filter(r => r !== rec);
                salvaRecord(rec);
            }
        }, SAMPLE_INTERVAL_MS);
    }, ENTRY_LATENCY_MS);
}

function salvaRecord(rec) {
    const record = {
        ts: rec.triggerTs,
        isoTime: new Date(rec.triggerTs).toISOString(),
        coin: rec.coin,
        triggerReason: rec.triggerReason,
        feeRoundtripPct: ROUNDTRIP_TAKER_FEE_PCT,
        entryBid: rec.entryBid,
        entryAsk: rec.entryAsk,
        entrySlippage400msBps: rec.entrySlippage400msBps,
        features: rec.features,
        outcomes: {
            long: { ...rec.longCheckpoints, mfePct: rec.longMfePct, maePct: rec.longMaePct },
            short: { ...rec.shortCheckpoints, mfePct: rec.shortMfePct, maePct: rec.shortMaePct }
        },
        path2s: rec.path2s
    };

    try {
        fs.appendFileSync(OUTPUT_FILE, JSON.stringify(record) + '\n', 'utf8');
        savedCount++;
        console.log(
            `💾 [SAVED #${savedCount}] ${rec.coin} (${rec.features.triggerSide}) | ` +
            `LONG t30s: ${fmtPct(rec.longCheckpoints.t30s)} (MFE ${fmtPct(rec.longMfePct)}) | ` +
            `SHORT t30s: ${fmtPct(rec.shortCheckpoints.t30s)} (MFE ${fmtPct(rec.shortMfePct)})`
        );
    } catch (e) {
        console.error('❌ Errore scrittura JSONL:', e.message);
    }
}

// =====================================================================
// 5. CRITERIO DI TRIGGER (Cattura Onde Reali, Lead Shock e Spoofing)
// =====================================================================
function valutaTrigger(st, now) {
    if (now - st.startedAt < WARMUP_MS) return;
    if (now - st.lastTriggerTs < TRIGGER_COOLDOWN_MS) return;
    if (st.activeRecordings.length >= MAX_ACTIVE_PER_COIN) return;
    if (st.mid <= 0 || st.history.length < 15) return;

    const f = calcolaFeatureOB(st, now);
    const cfg = COIN_THRESHOLDS[st.coin];
    const dirStrength = f.w5.totalUsd > 0 ? Math.abs(f.w5.deltaUsd) / f.w5.totalUsd : 0;

    let reason = null;
    if (f.w5.totalUsd >= cfg.minBurstUsd5s && f.volRatio5sVs60s >= 2.2 && dirStrength >= 0.40) {
        reason = 'VOL_BURST';
    } else if (Math.abs(f.priceChange5sBps) >= cfg.minImpulseBps5s && f.w5.totalTrades >= 4) {
        reason = 'PRICE_SWEEP';
    } else if (Math.abs(f.obi5) >= 0.58 && f.w5.totalUsd >= cfg.minBurstUsd5s * 0.45) {
        reason = 'OBI_SHOCK';
    } else if (Math.abs(f.okxLeadBps) >= cfg.minImpulseBps5s * 0.9 && f.w5.totalTrades >= 3) {
        reason = 'LEAD_SHOCK';
    }

    if (reason) {
        st.lastTriggerTs = now;
        avviaRegistrazione(st, reason, f);
    }
}

// =====================================================================
// 6. PARSER HYPERLIQUID (BBO + L2 + TRADES)
// =====================================================================
function aggiornaLiveMfeMae(st) {
    const q = getEffectiveQuotes(st);
    if (q.bid <= 0 || q.ask <= 0) return;
    for (const rec of st.activeRecordings) {
        if (!rec.ready) continue;
        const lp = calcLongNetPct(rec.entryAsk, q.bid);
        const sp = calcShortNetPct(rec.entryBid, q.ask);
        if (lp > rec.longMfePct) rec.longMfePct = lp;
        if (lp < rec.longMaePct) rec.longMaePct = lp;
        if (sp > rec.shortMfePct) rec.shortMfePct = sp;
        if (sp < rec.shortMaePct) rec.shortMaePct = sp;
    }
}

function gestisciHlBbo(data) {
    const st = coinState[data?.coin];
    if (!st || !Array.isArray(data.bbo) || data.bbo.length < 2) return;
    const bidPx = parseFloat(data.bbo[0]?.px || 0);
    const askPx = parseFloat(data.bbo[1]?.px || 0);
    if (bidPx <= 0 || askPx <= 0 || askPx < bidPx) return;

    hlBboCount++;
    const now = Date.now();
    st.bestBid = bidPx;
    st.bestAsk = askPx;
    st.mid = (bidPx + askPx) / 2;
    st.spreadBps = ((askPx - bidPx) / st.mid) * 10_000;

    aggiornaLiveMfeMae(st);
    pushHistoryIfDue(st, now);
    valutaTrigger(st, now);
}

function gestisciHlL2(data) {
    const st = coinState[data?.coin];
    if (!st || !Array.isArray(data.levels) || data.levels.length < 2) return;
    const bids = data.levels[0];
    const asks = data.levels[1];
    if (!bids?.length || !asks?.length) return;

    hlL2Count++;
    const now = Date.now();
    const bidPx = parseFloat(bids[0].px);
    const askPx = parseFloat(asks[0].px);
    if (bidPx > 0 && askPx >= bidPx) {
        st.bestBid = bidPx;
        st.bestAsk = askPx;
        st.mid = (bidPx + askPx) / 2;
        st.spreadBps = ((askPx - bidPx) / st.mid) * 10_000;
    }

    let b5 = 0, a5 = 0;
    const n = Math.min(5, bids.length, asks.length);
    for (let i = 0; i < n; i++) {
        b5 += parseFloat(bids[i].px) * parseFloat(bids[i].sz);
        a5 += parseFloat(asks[i].px) * parseFloat(asks[i].sz);
    }
    st.hlBidDepth5Usd = b5;
    st.hlAskDepth5Usd = a5;
    st.hlObi5 = (b5 + a5) > 0 ? (b5 - a5) / (b5 + a5) : 0;

    aggiornaLiveMfeMae(st);
    pushHistoryIfDue(st, now);
}

function gestisciHlTrades(tradesArr) {
    if (!Array.isArray(tradesArr) || tradesArr.length === 0) return;
    const now = Date.now();
    const touched = new Set();

    for (const tr of tradesArr) {
        const st = coinState[tr?.coin];
        if (!st) continue;
        const px = parseFloat(tr.px);
        const sz = parseFloat(tr.sz);
        if (px <= 0 || sz <= 0) continue;

        const usd = px * sz;
        const side = (tr.side === 'B' || tr.side === 'buy') ? 'B' : 'A';

        hlTradeCount++;
        st.lastTradePx = px;
        if (st.mid <= 0) st.mid = px;
        st.trades.push({ ts: now, side, px, sz, usd });
        touched.add(st);

        for (const rec of st.activeRecordings) {
            if (!rec.ready) continue;
            if (side === 'B') rec.recentBuyUsd += usd;
            else rec.recentSellUsd += usd;
        }
    }

    for (const st of touched) {
        while (st.trades.length > 0 && now - st.trades[0].ts > 65_000) {
            st.trades.shift();
        }
        pushHistoryIfDue(st, now);
        valutaTrigger(st, now);
    }
}

// =====================================================================
// 7. PARSER OKX 100ms L2 SENSOR (books5 su PERP)
// =====================================================================
function gestisciOkxBooks5(msg) {
    const instId = msg?.arg?.instId;
    const book = msg?.data?.[0];
    if (!instId || !book) return;
    const coin = instId.split('-')[0];
    const st = coinState[coin];
    if (!st || !book.bids?.length || !book.asks?.length) return;

    okxL2Count++;
    const now = Date.now();
    const bestBid = parseFloat(book.bids[0][0]);
    const bestAsk = parseFloat(book.asks[0][0]);
    if (bestBid <= 0 || bestAsk <= 0) return;

    let b3 = 0, a3 = 0, b5 = 0, a5 = 0, maxB = 0, maxA = 0;
    const n = Math.min(5, book.bids.length, book.asks.length);
    for (let i = 0; i < n; i++) {
        const bNotional = parseFloat(book.bids[i][0]) * parseFloat(book.bids[i][1]);
        const aNotional = parseFloat(book.asks[i][0]) * parseFloat(book.asks[i][1]);
        b5 += bNotional;
        a5 += aNotional;
        if (bNotional > maxB) maxB = bNotional;
        if (aNotional > maxA) maxA = aNotional;
        if (i < 3) { b3 += bNotional; a3 += aNotional; }
    }

    st.okxMid = (bestBid + bestAsk) / 2;
    st.okxObi3 = (b3 + a3) > 0 ? (b3 - a3) / (b3 + a3) : 0;
    st.okxObi5 = (b5 + a5) > 0 ? (b5 - a5) / (b5 + a5) : 0;
    st.okxBidDepth5 = b5;
    st.okxAskDepth5 = a5;
    st.okxWallRatio = (maxB + maxA) > 0 ? (maxB - maxA) / (maxB + maxA) : 0;
    st.okxLastTs = now;

    pushHistoryIfDue(st, now);
}

// =====================================================================
// 8. CONNESSIONI WEBSOCKET (HYPERLIQUID + OKX)
// =====================================================================
function connettiHyperliquid() {
    hlWs = new WebSocket(HL_WS_URL);
    hlWs.on('open', () => {
        hlReconnectDelay = 2000;
        console.log(`✅ Hyperliquid connesso (bbo + l2Book + trades): ${COINS.join(', ')}`);
        for (const coin of COINS) {
            hlWs.send(JSON.stringify({ method: 'subscribe', subscription: { type: 'bbo', coin } }));
            hlWs.send(JSON.stringify({ method: 'subscribe', subscription: { type: 'l2Book', coin } }));
            hlWs.send(JSON.stringify({ method: 'subscribe', subscription: { type: 'trades', coin } }));
        }
        if (hlPingTimer) clearInterval(hlPingTimer);
        hlPingTimer = setInterval(() => {
            if (hlWs?.readyState === WebSocket.OPEN) hlWs.send(JSON.stringify({ method: 'ping' }));
        }, 30_000);
    });
    hlWs.on('message', (raw) => {
        let msg;
        try { msg = JSON.parse(raw.toString()); } catch { return; }
        if (msg.channel === 'bbo') gestisciHlBbo(msg.data);
        else if (msg.channel === 'l2Book') gestisciHlL2(msg.data);
        else if (msg.channel === 'trades') gestisciHlTrades(msg.data);
    });
    hlWs.on('close', () => {
        if (hlPingTimer) clearInterval(hlPingTimer);
        setTimeout(connettiHyperliquid, hlReconnectDelay);
        hlReconnectDelay = Math.min(30_000, hlReconnectDelay * 2);
    });
    hlWs.on('error', (err) => console.log('⚠️ Errore HL WS:', err.message));
}

function connettiOkx() {
    okxWs = new WebSocket(OKX_WS_URL);
    okxWs.on('open', () => {
        okxReconnectDelay = 2000;
        console.log(`✅ OKX Perps L2 100ms connesso (books5): ${COINS.join(', ')}`);
        okxWs.send(JSON.stringify({
            op: 'subscribe',
            args: COINS.map(c => ({ channel: 'books5', instId: `${c}-USDT-SWAP` }))
        }));
        if (okxPingTimer) clearInterval(okxPingTimer);
        okxPingTimer = setInterval(() => {
            if (okxWs?.readyState === WebSocket.OPEN) okxWs.send('ping');
        }, 20_000);
    });
    okxWs.on('message', (raw) => {
        const txt = raw.toString();
        if (txt === 'pong') return;
        let msg;
        try { msg = JSON.parse(txt); } catch { return; }
        if (msg?.arg?.channel === 'books5' && msg.data) gestisciOkxBooks5(msg);
    });
    okxWs.on('close', () => {
        if (okxPingTimer) clearInterval(okxPingTimer);
        setTimeout(connettiOkx, okxReconnectDelay);
        okxReconnectDelay = Math.min(30_000, okxReconnectDelay * 2);
    });
    okxWs.on('error', (err) => console.log('⚠️ Errore OKX WS:', err.message));
}

// =====================================================================
// 9. AVVIO & MONITORAGGIO
// =====================================================================
console.log('==============================================================');
console.log('🌊 RECORDER ORDER BOOK V2 — Hyperliquid Exec + OKX 100ms L2');
console.log(`📁 Output: ${OUTPUT_FILE}`);
console.log(`🪙 Coin: ${COINS.join(', ')} | Latenza: +${ENTRY_LATENCY_MS}ms | Fee A/R: ${ROUNDTRIP_TAKER_FEE_PCT}%`);
console.log('==============================================================\n');

connettiHyperliquid();
connettiOkx();

setInterval(() => {
    const activeTot = COINS.reduce((s, c) => s + coinState[c].activeRecordings.length, 0);
    const pxStr = COINS.map(c => {
        const m = coinState[c].mid;
        return `${c}:$${m ? m.toFixed(c === 'BTC' ? 0 : (c === 'DOGE' || c === 'XRP' ? 4 : 2)) : '...'}`;
    }).join(' | ');
    console.log(
        `📊 [STATUS] Salvati: ${savedCount} | Rec: ${activeTot} | ` +
        `HL_BBO/30s: ${hlBboCount} | HL_Tr/30s: ${hlTradeCount} | OKX_L2/30s: ${okxL2Count} | ${pxStr}`
    );
    hlBboCount = 0; hlL2Count = 0; hlTradeCount = 0; okxL2Count = 0;
}, 30_000);

process.on('SIGINT', () => {
    console.log(`\n🛑 Chiusura pulita. Record totali salvati in dataset_ob.jsonl: ${savedCount}`);
    if (hlPingTimer) clearInterval(hlPingTimer);
    if (okxPingTimer) clearInterval(okxPingTimer);
    if (hlWs) hlWs.close();
    if (okxWs) okxWs.close();
    process.exit(0);
});