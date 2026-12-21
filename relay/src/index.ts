/**
 * Strata relay — entry point.
 *
 * Runs the publication pipeline on a schedule and exposes a manual
 * trigger HTTP endpoint. All state lives in the ingestion service or
 * on-chain; this process is fully stateless and crash-safe.
 */

import { IPFSPinner } from './ipfs/pinner.js';
import { SorobanRelayClient } from './stellar/client.js';
import { PublicationPipeline } from './pipeline/publish.js';

const env = {
  PINATA_API_KEY:          process.env.STRATA_PINATA_API_KEY ?? '',
  PINATA_SECRET:           process.env.STRATA_PINATA_SECRET ?? '',
  STELLAR_RPC_URL:         process.env.STRATA_SOROBAN_RPC_URL ?? process.env.STRATA_HORIZON_URL ?? 'https://soroban-testnet.stellar.org',
  STELLAR_PASSPHRASE:      process.env.STRATA_NETWORK_PASSPHRASE ?? 'Test SDF Network ; September 2015',
  ADMIN_SECRET:            process.env.STRATA_ADMIN_SECRET ?? '',
  CONTRACT_ID:             process.env.STRATA_REGISTRY_CONTRACT_ID ?? '',
  INGESTION_URL:           process.env.STRATA_INGESTION_URL ?? 'http://localhost:8000',
  PUBLISH_INTERVAL_MS:     Number(process.env.STRATA_PUBLISH_INTERVAL_MS ?? 6 * 3600_000),
  PORT:                    Number(process.env.PORT ?? 8091),
};

const pinner = new IPFSPinner(env.PINATA_API_KEY, env.PINATA_SECRET);
const stellar = new SorobanRelayClient(
  env.STELLAR_RPC_URL,
  env.STELLAR_PASSPHRASE,
  env.ADMIN_SECRET,
);
const pipeline = new PublicationPipeline(
  pinner,
  stellar,
  env.CONTRACT_ID,
  env.INGESTION_URL,
);

async function cycle(): Promise<void> {
  console.log('[strata-relay] starting publication cycle');
  const results = await pipeline.publishPending();
  console.log(`[strata-relay] cycle complete — published ${results.length} snapshots`);
}

const timer = setInterval(() => void cycle(), env.PUBLISH_INTERVAL_MS);

// Simple trigger endpoint
const server = Bun.serve({
  port: env.PORT,
  fetch(req) {
    const url = new URL(req.url);
    if (url.pathname === '/health') {
      return Response.json({ status: 'ok', service: 'strata-relay' });
    }
    if (url.pathname === '/trigger' && req.method === 'POST') {
      void cycle();
      return Response.json({ triggered: true });
    }
    return new Response('Not found', { status: 404 });
  },
});

console.log(`[strata-relay] relay listening on :${env.PORT}`);
await cycle();

process.on('SIGINT', () => { clearInterval(timer); server.stop(); process.exit(0); });
process.on('SIGTERM', () => { clearInterval(timer); server.stop(); process.exit(0); });
