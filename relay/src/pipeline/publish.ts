/**
 * End-to-end publication pipeline.
 *
 * 1. Fetch the latest snapshot from the ingestion service.
 * 2. Build the canonical JSON.
 * 3. Pin to IPFS via Pinata → obtain CID.
 * 4. Compute SHA-256 of the canonical JSON → report_hash.
 * 5. Submit publish_snapshot() to Soroban.
 * 6. Write the tx hash back to the ingestion service DB.
 *
 * The pipeline runs on a schedule (default: every 6 hours) and also exposes
 * a manual trigger endpoint. It is stateless — all durable state lives in
 * the ingestion service's PostgreSQL or on-chain.
 */

import { IPFSPinner, sha256hex } from '../ipfs/pinner.js';
import type { PublishParams, SorobanRelayClient } from '../stellar/client.js';

export interface StellarSubmitter {
  publishSnapshot(params: PublishParams): Promise<string>;
}

export interface PendingSnapshot {
  snapshotId: number;
  assetSac: string;
  asOfUnix: number;
  composition: Array<[number, number]>;
  totalReserveUsdCents: string;
  maxSingleCustodianBps?: number;
  bridgeExposureBps?: number;
  attestorId: string;
  attestorSigHex?: string;
  issuerSigHex: string;
  canonicalJson: unknown;
}

export interface PublishResult {
  snapshotId: number;
  cid: string;
  reportHash: string;
  txHash: string;
}

export class PublicationPipeline {
  constructor(
    private readonly pinner: IPFSPinner,
    private readonly stellar: SorobanRelayClient | StellarSubmitter,
    private readonly contractId: string,
    private readonly ingestionBaseUrl: string,
  ) {}

  async publishOne(snapshot: PendingSnapshot): Promise<PublishResult> {
    if (snapshot.composition.length === 0) {
      throw new Error(`Snapshot ${snapshot.snapshotId} has empty composition`);
    }
    const totalBps = snapshot.composition.reduce((acc, [, bps]) => acc + bps, 0);
    if (totalBps !== 10_000) {
      throw new Error(
        `Snapshot ${snapshot.snapshotId} bps sum to ${totalBps}, expected 10000`,
      );
    }

    // 1. Pin to IPFS
    const cid = await this.pinner.pinJSON(
      snapshot.canonicalJson,
      `strata-${snapshot.assetSac}-${snapshot.asOfUnix}`,
    );

    // 2. SHA-256 of canonical JSON
    const reportHash = sha256hex(snapshot.canonicalJson);

    // 3. Submit on-chain
    const txHash = await this.stellar.publishSnapshot({
      assetAddress: snapshot.assetSac,
      asOfUnix: snapshot.asOfUnix,
      composition: snapshot.composition,
      totalReserveUsdCents: snapshot.totalReserveUsdCents,
      maxSingleCustodianBps: snapshot.maxSingleCustodianBps ?? 0,
      bridgeExposureBps: snapshot.bridgeExposureBps ?? 0,
      reportCid: cid,
      reportHashHex: reportHash,
      attestorId: snapshot.attestorId,
      attestorSigHex: snapshot.attestorSigHex || '0'.repeat(128),
      issuerSigHashHex: snapshot.issuerSigHex || '0'.repeat(64),
      contractId: this.contractId,
    });

    console.log(`[strata-relay] published snapshot ${snapshot.snapshotId} → tx ${txHash} cid ${cid}`);

    return { snapshotId: snapshot.snapshotId, cid, reportHash, txHash };
  }

  /** Fetch all pending snapshots from the ingestion service and publish them. */
  async publishPending(): Promise<PublishResult[]> {
    const resp = await fetch(`${this.ingestionBaseUrl}/snapshots/pending`);
    if (!resp.ok) {
      throw new Error(`Ingestion service error: HTTP ${resp.status}`);
    }
    const { snapshots } = (await resp.json()) as { snapshots: PendingSnapshot[] };

    const results: PublishResult[] = [];
    for (const snap of snapshots) {
      try {
        const r = await this.publishOne(snap);
        results.push(r);
        // Mark published in the ingestion DB
        const patchResp = await fetch(
          `${this.ingestionBaseUrl}/snapshots/${snap.snapshotId}/published`,
          {
            method: 'PATCH',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ cid: r.cid, reportHash: r.reportHash, txHash: r.txHash }),
          },
        );
        if (!patchResp.ok) {
          throw new Error(`Ingestion callback failed: HTTP ${patchResp.status}`);
        }
      } catch (err) {
        console.error(`[strata-relay] failed to publish snapshot ${snap.snapshotId}: ${err}`);
      }
    }
    return results;
  }
}
