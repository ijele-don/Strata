import { describe, expect, it } from 'bun:test';
import { canonicalJsonStringify, IPFSPinner, sha256hex } from '../src/ipfs/pinner';
import {
  PublicationPipeline,
  type PendingSnapshot,
  type StellarSubmitter,
} from '../src/pipeline/publish';

describe('canonicalJsonStringify and sha256hex', () => {
  it('recursively sorts nested object keys inside arrays without stripping fields', () => {
    const input = {
      z: 1,
      a: [{ b: 2, a: 1 }, { d: 4, c: 3 }],
    };
    expect(canonicalJsonStringify(input)).toBe(
      '{"a":[{"a":1,"b":2},{"c":3,"d":4}],"z":1}',
    );
  });

  it('matches Python canonicalise() SHA-256 byte-for-byte', () => {
    const snapshot = {
      taxonomy_version: 1,
      asset_sac: 'CD_USDC_SAC',
      issuer_id: 'circle',
      as_of: '2026-11-30',
      total_reserve_usd_cents: 4200000000000,
      composition: [
        { ordinal: 0, code: 'InsuredBankCash', bps: 2500, tier: 0 },
        { ordinal: 2, code: 'TBillShort', bps: 5000, tier: 1 },
        { ordinal: 4, code: 'MMFGovt', bps: 2500, tier: 2 },
      ],
      report_cid: 'bafybeicid123',
      attestor_id: 'deloitte',
      is_attested: true,
      issuer_sig_hex: 'ab'.repeat(32),
    };
    expect(sha256hex(snapshot)).toBe(
      '1a8f8305ab8077fd6f7153ee811acb8921d4e00a92a95c1ca47f6e0d843066b3',
    );
  });
});

describe('PublicationPipeline', () => {
  const samplePending: PendingSnapshot = {
    snapshotId: 7,
    assetSac: 'CD_USDC_SAC',
    asOfUnix: 1796000000,
    composition: [
      [0, 2500],
      [2, 5000],
      [4, 2500],
    ],
    totalReserveUsdCents: '4200000000000',
    maxSingleCustodianBps: 1500,
    attestorId: 'deloitte',
    attestorSigHex: 'cd'.repeat(64),
    issuerSigHex: 'ab'.repeat(32),
    canonicalJson: {
      taxonomy_version: 2,
      asset_sac: 'CD_USDC_SAC',
      currency: 'USD',
      max_single_custodian_bps: 1500,
      composition: [{ ordinal: 0, code: 'InsuredBankCash', bps: 2500, tier: 0 }],
    },
  };

  it('rejects snapshots whose bps do not sum to 10000 before pinning', async () => {
    let pinned = false;
    const fakePinner = {
      async pinJSON() {
        pinned = true;
        return 'cid';
      },
    } as unknown as IPFSPinner;
    const fakeStellar: StellarSubmitter = {
      async publishSnapshot() {
        return 'tx';
      },
    };
    const pipeline = new PublicationPipeline(fakePinner, fakeStellar, 'C_REG', 'http://localhost:8000');

    await expect(
      pipeline.publishOne({ ...samplePending, composition: [[0, 9000]] }),
    ).rejects.toThrow('10000');
    expect(pinned).toBe(false);
  });

  it('pins to IPFS, submits to Soroban, and notifies ingestion callback', async () => {
    const fakePinner = {
      async pinJSON() {
        return 'bafybeicid_test';
      },
    } as unknown as IPFSPinner;
    const fakeStellar: StellarSubmitter = {
      async publishSnapshot(params) {
        expect(params.reportCid).toBe('bafybeicid_test');
        expect(params.contractId).toBe('C_REG');
        return 'stellar_tx_999';
      },
    };

    const calls: string[] = [];
    const origFetch = globalThis.fetch;
    globalThis.fetch = (async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      calls.push(`${init?.method ?? 'GET'} ${url}`);
      if (url.endsWith('/snapshots/pending')) {
        return new Response(JSON.stringify({ snapshots: [samplePending] }), { status: 200 });
      }
      if (url.endsWith('/snapshots/7/published')) {
        return new Response(JSON.stringify({ ok: true }), { status: 200 });
      }
      return new Response('not found', { status: 404 });
    }) as typeof fetch;

    try {
      const pipeline = new PublicationPipeline(fakePinner, fakeStellar, 'C_REG', 'http://ingestion');
      const results = await pipeline.publishPending();
      expect(results).toHaveLength(1);
      expect(results[0].cid).toBe('bafybeicid_test');
      expect(results[0].txHash).toBe('stellar_tx_999');
      expect(calls).toEqual([
        'GET http://ingestion/snapshots/pending',
        'PATCH http://ingestion/snapshots/7/published',
      ]);
    } finally {
      globalThis.fetch = origFetch;
    }
  });
});
