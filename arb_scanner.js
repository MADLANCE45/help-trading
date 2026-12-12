require('dotenv').config({ quiet: true });
const { Connection, PublicKey } = require('@solana/web3.js');

const WSOL_MINT = "So11111111111111111111111111111111111111112";
const FLASH_LOAN_SOL = 1; // 1 SOL: price impact minimo sulle mid-cap
const IN_LAMPORTS = Math.floor(FLASH_LOAN_SOL * 1e9);
const KAMINO_FEE = Math.ceil(IN_LAMPORTS * 0.00001);
const BASE_FEE = 10000;
const JITO_TIP_SHARE = 0.50;
const MIN_NET_LAMPORTS = 30000; // +0.00003 SOL netti minimi
const MIN_SHOCK_SOL = 0.8;      // Trigger shock su pool medie

const heliusKeys = (process.env.HELIUS_API_KEY || "").replace(/['"\s]/g, "").split(",").filter(Boolean);
const jupKey = (process.env.JUPITER_API_KEY || "").replace(/['"\s]/g, "").split(",")[0] || "";

if (heliusKeys.length === 0) {
    console.error("❌ HELIUS_API_KEY mancante nel .env");
    process.exit(1);
}

const rpcConnections = heliusKeys.map((k) =>
    new Connection(`https://mainnet.helius-rpc.com/?api-key=${k}`, {
        wsEndpoint: `wss://mainnet.helius-rpc.com/?api-key=${k}`,
        commitment: "processed"
    })
);
const wsConnection = rpcConnections[0];
let rpcIdx = 0;
const getRPC = () => {
    rpcIdx = (rpcIdx + 1) % rpcConnections.length;
    return rpcConnections[rpcIdx];
};

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

let lastGlobalShockMs = 0;
const tokenCooldown = new Map();
let stats = { shocks: 0, arbs: 0, bestPct: -99 };

async function quoteFast(inputMint, outputMint, amount, excludeDex = null) {
    const params = new URLSearchParams({
        inputMint,
        outputMint,
        amount: String(amount),
        slippageBps: "15",
        restrictIntermediateTokens: "true"
    });
    if (excludeDex) params.set("excludeDexes", excludeDex);

    const headers = jupKey ? { "x-api-key": jupKey } : {};
    const res = await fetch(`https://api.jup.ag/swap/v1/quote?${params.toString()}`, { headers }).catch(() => null);

    if (res && res.ok) {
        const data = await res.json().catch(() => null);
        if (data?.outAmount) {
            return {
                outAmount: data.outAmount,
                dex: data.routePlan?.[0]?.swapInfo?.label || "Jupiter",
                src: "JUP"
            };
        }
    }

    if (!res || res.status === 429) {
        const dfParams = new URLSearchParams({
            inputMint,
            outputMint,
            amount: String(amount),
            slippageBps: "15"
        });
        const dfRes = await fetch(`https://dev-quote-api.dflow.net/quote?${dfParams.toString()}`).catch(() => null);
        if (dfRes && dfRes.ok) {
            const dfData = await dfRes.json().catch(() => null);
            if (dfData?.outAmount) {
                return { outAmount: String(dfData.outAmount), dex: "DFlow", src: "DFLOW" };
            }
        }
    }
    return null;
}

// Scopre automaticamente token Solana attivi ($10k - $2M liq) da GeckoTerminal Trending + DexScreener Boosts
// Supporta anche CA passati da terminale: node arb_scanner.js <MINT1> <MINT2>
async function scopriTokenMidCapVolatili() {
    const manualArgs = process.argv.slice(2).filter((a) => /^[1-9A-HJ-NP-Za-km-z]{32,44}$/.test(a));
    let allMints = [...manualArgs];

    if (allMints.length === 0) {
        const [geckoRes, topRes, latestRes] = await Promise.all([
            fetch("https://api.geckoterminal.com/api/v2/networks/solana/trending_pools?page=1")
                .then((r) => (r.ok ? r.json() : { data: [] }))
                .catch(() => ({ data: [] })),
            fetch("https://api.dexscreener.com/token-boosts/top/v1")
                .then((r) => (r.ok ? r.json() : []))
                .catch(() => []),
            fetch("https://api.dexscreener.com/token-boosts/latest/v1")
                .then((r) => (r.ok ? r.json() : []))
                .catch(() => [])
        ]);

        // Estrae i mint dalle pool in trend su GeckoTerminal
        const geckoMints = (geckoRes.data || [])
            .map((p) => p.relationships?.base_token?.data?.id?.replace("solana_", ""))
            .filter((m) => m && m !== WSOL_MINT);

        // Estrae i mint dai boost DexScreener
        const boostMints = [...(Array.isArray(topRes) ? topRes : []), ...(Array.isArray(latestRes) ? latestRes : [])]
            .filter((b) => b.chainId === "solana" && b.tokenAddress)
            .map((b) => b.tokenAddress);

        allMints = [...new Set([...geckoMints, ...boostMints])];
    }

    // Aggiunge sempre FARTCOIN come paracadute garantito
    const FARTCOIN_MINT = "9BB6NFEcjBCtnNLFko2FqVQBq8HHM13kCyYcdQbgpump";
    if (!allMints.includes(FARTCOIN_MINT)) allMints.push(FARTCOIN_MINT);

    allMints = allMints.slice(0, 28); // Limite massimo per chiamata DexScreener (30)

    const pairsRes = await fetch(`https://api.dexscreener.com/latest/dex/tokens/${allMints.join(",")}`).catch(() => null);
    if (!pairsRes || !pairsRes.ok) return [];
    const pairsData = await pairsRes.json().catch(() => ({}));

    const byMint = new Map();
    for (const p of (pairsData.pairs || [])) {
        if (p.chainId !== "solana" || p.quoteToken?.address !== WSOL_MINT) continue;
        const liq = p.liquidity?.usd || 0;
        const volH1 = p.volume?.h1 || 0;

        // Se l'utente ha passato il CA a mano non filtriamo sulla liquidità; altrimenti $10k - $2M
        const isManual = manualArgs.includes(p.baseToken?.address);
        if (!isManual && (liq < 10000 || liq > 2000000)) continue;

        const mint = p.baseToken?.address;
        if (!mint || mint === WSOL_MINT) continue;

        if (!byMint.has(mint)) {
            byMint.set(mint, {
                symbol: p.baseToken.symbol || mint.slice(0, 5),
                mint,
                poolsByDex: new Map(),
                volH1: 0,
                isManual
            });
        }
        const entry = byMint.get(mint);
        entry.volH1 += volH1;
        const existing = entry.poolsByDex.get(p.dexId);
        if (!existing || liq > (existing.liquidity?.usd || 0)) {
            entry.poolsByDex.set(p.dexId, p);
        }
    }

    // Ordina dando priorità a chi ha >= 2 DEX, poi per volume 1h (basta 1 pool SOL attiva per il WebSocket!)
    return Array.from(byMint.values())
        .filter((t) => t.isManual || (t.poolsByDex.size >= 1 && t.volH1 >= 5000))
        .sort((a, b) => (b.poolsByDex.size - a.poolsByDex.size) || (b.volH1 - a.volH1))
        .slice(0, 4)
        .map((t) => ({
            symbol: t.symbol,
            mint: t.mint,
            volH1: Math.round(t.volH1),
            pools: Array.from(t.poolsByDex.values()).slice(0, 2)
        }));
}

async function trovaVaultWSol(poolAddress) {
    for (let tentativo = 0; tentativo < 2; tentativo++) {
        try {
            const rpc = getRPC();
            const poolPub = new PublicKey(poolAddress);
            const sigs = await rpc.getSignaturesForAddress(poolPub, { limit: 4 }, "confirmed");
            for (const s of sigs) {
                if (s.err) continue;
                const tx = await rpc.getParsedTransaction(s.signature, {
                    maxSupportedTransactionVersion: 0,
                    commitment: "confirmed"
                });
                if (!tx?.meta?.postTokenBalances) continue;

                const keys = tx.transaction.message.accountKeys;
                const candidates = tx.meta.postTokenBalances
                    .filter((b) => b.mint === WSOL_MINT && b.uiTokenAmount?.uiAmount >= 5)
                    .map((b) => ({
                        vault: keys[b.accountIndex]?.pubkey?.toString(),
                        owner: b.owner,
                        sol: b.uiTokenAmount.uiAmount
                    }))
                    .filter((c) => {
                        try {
                            return c.vault && !PublicKey.isOnCurve(new PublicKey(c.owner).toBytes());
                        } catch {
                            return false;
                        }
                    })
                    .sort((a, b) => b.sol - a.sol);

                if (candidates.length > 0) return candidates[0];
            }
        } catch (e) {
            await sleep(500);
        }
    }
    return null;
}

async function verificaArbitraggioSuShock(token, dexShocked, deltaSol) {
    const now = Date.now();
    if (now - lastGlobalShockMs < 2200) return;
    if (now - (tokenCooldown.get(token.mint) || 0) < 3000) return;
    lastGlobalShockMs = now;
    tokenCooldown.set(token.mint, now);

    const dir = deltaSol > 0 ? `+${deltaSol.toFixed(2)} SOL BUY` : `${deltaSol.toFixed(2)} SOL SELL`;
    const t0 = Date.now();

    const leg1 = await quoteFast(WSOL_MINT, token.mint, IN_LAMPORTS);
    if (!leg1) return;

    const leg2 = await quoteFast(token.mint, WSOL_MINT, leg1.outAmount, leg1.dex);
    if (!leg2) return;

    const outLamports = parseInt(leg2.outAmount, 10);
    const gross = outLamports - IN_LAMPORTS - KAMINO_FEE - BASE_FEE;
    const pctNum = ((outLamports - IN_LAMPORTS) / IN_LAMPORTS) * 100;
    const ms = Date.now() - t0;

    stats.shocks++;
    if (pctNum > stats.bestPct) stats.bestPct = pctNum;

    if (gross > 0) {
        const tip = Math.floor(gross * JITO_TIP_SHARE);
        const net = gross - tip;
        const netSol = (net / 1e9).toFixed(5);
        if (net >= MIN_NET_LAMPORTS) {
            stats.arbs++;
            console.log(`🟢 [ARB REALE #${stats.arbs}] ${token.symbol} (${dir} su ${dexShocked}) | ${leg1.dex}[${leg1.src}] -> ${leg2.dex}[${leg2.src}] | +${netSol} SOL (${pctNum.toFixed(3)}%, ${ms}ms)`);
        } else {
            console.log(`🟡 [SPREAD PICCOLO] ${token.symbol} (${dir} su ${dexShocked}) | ${leg1.dex} -> ${leg2.dex} | +${netSol} SOL (${ms}ms)`);
        }
    } else {
        console.log(`🌊 [SHOCK ${dir} su ${dexShocked}] ${token.symbol} | ${leg1.dex}[${leg1.src}] -> ${leg2.dex}[${leg2.src}]: ${pctNum.toFixed(3)}% (${ms}ms) [Best: ${stats.bestPct.toFixed(3)}%]`);
    }
}

async function avvia() {
    console.log(`⚡ Ricerca token Mid-Cap Multi-DEX ($25k-$600k liq | Size: ${FLASH_LOAN_SOL} SOL | Trigger >= ${MIN_SHOCK_SOL} SOL)...\n`);
    const targets = await scopriTokenMidCapVolatili();

    if (targets.length === 0) {
        console.log("⚠️ Nessun mid-cap multi-DEX trovato nei boost ora. Riprova tra qualche minuto o aggiungi CA manuali.");
        return;
    }

    let hookedCount = 0;
    for (const token of targets) {
        console.log(`🔎 Target: ${token.symbol} (Vol 1h: $${token.volH1.toLocaleString()})`);
        for (const pool of token.pools) {
            const vaultInfo = await trovaVaultWSol(pool.pairAddress);
            await sleep(450); // Rotazione pulita sulle 3 chiavi Helius
            if (!vaultInfo) {
                console.log(`   ⚠️ Vault non trovato su ${pool.dexId}`);
                continue;
            }

            let lastSol = vaultInfo.sol;
            wsConnection.onAccountChange(
                new PublicKey(vaultInfo.vault),
                (accInfo) => {
                    if (!accInfo?.data || accInfo.data.length < 72) return;
                    const newSol = Number(accInfo.data.readBigUInt64LE(64)) / 1e9;
                    const delta = newSol - lastSol;
                    lastSol = newSol;
                    if (Math.abs(delta) >= MIN_SHOCK_SOL) {
                        verificaArbitraggioSuShock(token, pool.dexId, delta);
                    }
                },
                "processed"
            );

            hookedCount++;
            console.log(`   📡 Agganciato ${token.symbol} [${pool.dexId}] (${vaultInfo.sol.toFixed(1)} SOL in pool)`);
        }
    }

    console.log(`\n🎧 Agganciati ${hookedCount} vault su ${targets.length} token mid-cap. In ascolto (lascia girare 10-15 min)...\n`);
}

avvia().catch(console.error);