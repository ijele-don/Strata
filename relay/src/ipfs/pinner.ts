/**
 * Pins canonical snapshot JSON to IPFS via Pinata and returns the CID.
 * The CID is what is committed on-chain alongside the SHA-256 hash.
 */

import { createHash } from 'node:crypto';

const PINATA_BASE = 'https://api.pinata.cloud';

export class IPFSPinner {
  constructor(
    private readonly apiKey: string,
    private readonly secret: string,
  ) {}

  async pinJSON(content: unknown, name: string): Promise<string> {
    const body = JSON.stringify({
      pinataContent: content,
      pinataMetadata: { name, keyvalues: { source: 'strata' } },
    });

    const resp = await fetch(`${PINATA_BASE}/pinning/pinJSONToIPFS`, {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        pinata_api_key: this.apiKey,
        pinata_secret_api_key: this.secret,
      },
      body,
    });

    if (!resp.ok) {
      const err = await resp.text();
      throw new Error(`Pinata error ${resp.status}: ${err}`);
    }
    const data = (await resp.json()) as { IpfsHash: string };
    return data.IpfsHash;
  }

  gatewayUrl(cid: string): string {
    return `https://gateway.pinata.cloud/ipfs/${cid}`;
  }
}

/**
 * Deterministically serialise a JSON value with lexicographically sorted object
 * keys at every depth and compact separators, matching Python's
 * `json.dumps(obj, sort_keys=True, separators=(",", ":"))`.
 */
export function canonicalJsonStringify(value: unknown): string {
  if (value === null || typeof value !== 'object') {
    return JSON.stringify(value);
  }
  if (Array.isArray(value)) {
    return `[${value.map((item) => canonicalJsonStringify(item)).join(',')}]`;
  }
  const obj = value as Record<string, unknown>;
  const keys = Object.keys(obj)
    .filter((k) => obj[k] !== undefined)
    .sort();
  const entries = keys.map(
    (k) => `${JSON.stringify(k)}:${canonicalJsonStringify(obj[k])}`,
  );
  return `{${entries.join(',')}}`;
}

export function sha256hex(json: unknown): string {
  const str = canonicalJsonStringify(json);
  return createHash('sha256').update(str).digest('hex');
}
