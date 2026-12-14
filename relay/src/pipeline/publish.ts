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
import { SorobanRelayClient } from '../stellar/client.js';

export interface PendingSnapshot {
  snapshotId: number;
  assetSac: string;
  asOfUnix: number;
  composition: Array<[number, number]>;
  totalReserveUsdCents: string;
  attestorId: string;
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
    private readonly stellar: SorobanRelayClient,
    private readonly contractId: string,
    private readonly ingestionBaseUrl: string,
  ) {}

  async publishOne(snapshot: PendingSnapshot): Promise<PublishResult> {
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
      reportCid: cid,
      reportHashHex: reportHash,
      attestorId: snapshot.attestorId,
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
        await fetch(`${this.ingestionBaseUrl}/snapshots/${snap.snapshotId}/published`, {
          method: 'PATCH',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ cid: r.cid, reportHash: r.reportHash, txHash: r.txHash }),
        });
      } catch (err) {
        console.error(`[strata-relay] failed to publish snapshot ${snap.snapshotId}: ${err}`);
      }
    }
    return results;
  }
}
