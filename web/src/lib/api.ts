/**
 * Strata web API client.
 *
 * All reads go to the ingestion service's read surface which mirrors
 * on-chain state. The frontend is read-only.
 */

const BASE = import.meta.env.VITE_API_URL ?? '/api';

export interface AssetSummary {
  assetSac: string;
  issuerId: string;
  displayName: string;
  freshnessClass: 'Daily' | 'AttestedMonthly' | 'Lapsed' | 'None';
  isAttested: boolean;
}

export interface CompositionEntry {
  ordinal: number;
  code: string;
  bps: number;
  tier: number;
}

export interface Snapshot {
  asOf: string;
  publishedAt: string;
  composition: CompositionEntry[];
  totalReserveUsdCents: number;
  reportCid: string;
  reportHash: string;
  attestorId: string;
  isAttested: boolean;
}

export interface TierSummary {
  tier: number;
  bps: number;
  label: string;
  color: string;
}

const TIER_META: Record<number, { label: string; color: string }> = {
  0: { label: 'Tier 0 — T+0 Cash & Repos',       color: '#1a7a4d' },
  1: { label: 'Tier 1 — T+1 T-Bills & Notes',      color: '#2563eb' },
  2: { label: 'Tier 2 — T+2 MMF & Fund Shares',    color: '#7c3aed' },
  3: { label: 'Tier 3 — Variable / Other',          color: '#d97706' },
};

export function snapToTierSummary(snap: Snapshot): TierSummary[] {
  const tierBps: Record<number, number> = { 0: 0, 1: 0, 2: 0, 3: 0 };
  for (const e of snap.composition) {
    tierBps[e.tier] = (tierBps[e.tier] ?? 0) + e.bps;
  }
  return Object.entries(tierBps).map(([t, bps]) => ({
    tier: Number(t),
    bps,
    ...TIER_META[Number(t)],
  }));
}

async function get<T>(path: string): Promise<T> {
  const r = await fetch(`${BASE}${path}`);
  if (!r.ok) throw new Error(`${path} HTTP ${r.status}`);
  return r.json() as Promise<T>;
}

export const listAssets   = ()                         => get<{ assets: AssetSummary[] }>('/assets');
export const getSnapshot  = (assetSac: string)         => get<{ snapshot: Snapshot }>(`/snapshots/${assetSac}/latest`);
export const getHistory   = (assetSac: string)         => get<{ snapshots: Snapshot[] }>(`/snapshots/${assetSac}/history`);
export const getCategories = ()                        => get<Record<string, { tier: number; ordinal: number; description: string }>>('/categories');
