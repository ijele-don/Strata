/**
 * Strata web API client.
 *
 * All reads go to the ingestion service's read surface which mirrors
 * on-chain state. The frontend is read-only.
 */

const BASE =
  (typeof import.meta !== 'undefined' &&
    (import.meta as unknown as { env?: Record<string, string> }).env?.VITE_API_URL) ??
  '/api';

export interface AssetSummary {
  assetSac: string;
  issuerId: string;
  displayName: string;
  currency: string;
  assetClass: 'Stablecoin' | 'TokenizedFund' | 'RegionalAnchor' | 'SyntheticDollar' | 'BridgedDollar';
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
  currency?: string;
  asOf: string;
  publishedAt: string;
  composition: CompositionEntry[];
  totalReserveUsdCents: number;
  maxSingleCustodianBps?: number;
  bridgeExposureBps?: number;
  reportCid: string;
  reportHash: string;
  attestorId: string;
  isAttested: boolean;
}

export type RiskAction = 'Normal' | 'ThrottleBorrows' | 'FreezeNewBorrows' | 'EmergencyReview';

export interface RiskAssessment {
  collateralFactorBps: number;
  borrowCapMultiplierBps: number;
  action: RiskAction;
  concentrationBreach: boolean;
  bridgeBreach: boolean;
  freshnessClass: AssetSummary['freshnessClass'];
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

export const DEFAULT_TIER_WEIGHTS: Record<number, number> = {
  0: 10_000, // Tier 0 — T+0 cash & overnight repos (100%)
  1: 9_800,  // Tier 1 — T+1 T-bills & short notes (98%)
  2: 9_600,  // Tier 2 — T+2 MMF & fund shares (96%)
  3: 8_500,  // Tier 3 — Variable / other (85%)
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

/**
 * Mirror `CollateralPolicy.collateral_factor` on-chain integer arithmetic:
 * floor(sum(tier_share_bps[t] * tier_weight_bps[t]) / 10000).
 */
export function computeCollateralFactorBps(
  snap: Snapshot,
  weights: Record<number, number> = DEFAULT_TIER_WEIGHTS,
): number {
  const tiers = snapToTierSummary(snap);
  let numerator = 0;
  for (const t of tiers) {
    const weight = weights[t.tier] ?? 10_000;
    numerator += t.bps * weight;
  }
  return Math.floor(numerator / 10_000);
}

/**
 * Mirror `CollateralPolicy.assess_asset` on-chain risk signal logic:
 * gradual haircuts instead of cliff-to-0 liquidations.
 */
export function assessAssetRisk(
  snap: Snapshot | null,
  freshnessClass: AssetSummary['freshnessClass'],
  opts: {
    maxSingleCustodianBps?: number;
    maxBridgeExposureBps?: number;
    lapsedHaircutBps?: number;
    concentrationHaircutBps?: number;
    bridgeHaircutBps?: number;
    weights?: Record<number, number>;
  } = {},
): RiskAssessment {
  if (!snap || freshnessClass === 'None') {
    return {
      collateralFactorBps: 0,
      borrowCapMultiplierBps: 0,
      action: 'FreezeNewBorrows',
      concentrationBreach: false,
      bridgeBreach: false,
      freshnessClass,
    };
  }
  const baseFactor = computeCollateralFactorBps(snap, opts.weights);
  const maxCap = opts.maxSingleCustodianBps ?? 2_500;
  const maxBridge = opts.maxBridgeExposureBps ?? 5_000;
  const lapsedHaircut = opts.lapsedHaircutBps ?? 500;
  const concHaircut = opts.concentrationHaircutBps ?? 300;
  const bridgeHaircut = opts.bridgeHaircutBps ?? 200;
  const concentrationBreach = (snap.maxSingleCustodianBps ?? 0) > maxCap;
  const bridgeBreach = (snap.bridgeExposureBps ?? 0) > maxBridge;

  if (freshnessClass === 'Lapsed') {
    return {
      collateralFactorBps: Math.max(0, baseFactor - lapsedHaircut),
      borrowCapMultiplierBps: 0,
      action: 'FreezeNewBorrows',
      concentrationBreach,
      bridgeBreach,
      freshnessClass,
    };
  }
  if (concentrationBreach || bridgeBreach) {
    let haircut = 0;
    if (concentrationBreach) haircut += concHaircut;
    if (bridgeBreach) haircut += bridgeHaircut;
    return {
      collateralFactorBps: Math.max(0, baseFactor - haircut),
      borrowCapMultiplierBps: 5_000,
      action: 'ThrottleBorrows',
      concentrationBreach,
      bridgeBreach,
      freshnessClass,
    };
  }
  return {
    collateralFactorBps: baseFactor,
    borrowCapMultiplierBps: 10_000,
    action: 'Normal',
    concentrationBreach: false,
    bridgeBreach: false,
    freshnessClass,
  };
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

export async function seedDemoAssets(): Promise<{ seeded: string[]; total_assets: number }> {
  const r = await fetch(`${BASE}/demo/seed`, { method: 'POST' });
  if (!r.ok) throw new Error(`/demo/seed HTTP ${r.status}`);
  return r.json() as Promise<{ seeded: string[]; total_assets: number }>;
}
