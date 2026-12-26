import { describe, expect, it } from 'bun:test';
import {
  assessAssetRisk,
  computeCollateralFactorBps,
  snapToTierSummary,
  type Snapshot,
} from './api';

function makeSnapshot(composition: Snapshot['composition']): Snapshot {
  return {
    asOf: '2026-11-30',
    publishedAt: '2026-11-30T12:00:00Z',
    composition,
    totalReserveUsdCents: 100_000_000,
    reportCid: 'bafybeicid',
    reportHash: 'aa'.repeat(32),
    attestorId: 'deloitte',
    isAttested: true,
  };
}

describe('snapToTierSummary and computeCollateralFactorBps', () => {
  it('computes 10000 bps for 100% Tier 0', () => {
    const snap = makeSnapshot([
      { ordinal: 0, code: 'InsuredBankCash', bps: 10_000, tier: 0 },
    ]);
    const tiers = snapToTierSummary(snap);
    expect(tiers.find((t) => t.tier === 0)?.bps).toBe(10_000);
    expect(computeCollateralFactorBps(snap)).toBe(10_000);
  });

  it('computes 9800 bps for 25% Tier 0 + 50% Tier 1 + 25% Tier 2', () => {
    const snap = makeSnapshot([
      { ordinal: 0, code: 'InsuredBankCash', bps: 2_500, tier: 0 },
      { ordinal: 2, code: 'TBillShort', bps: 5_000, tier: 1 },
      { ordinal: 4, code: 'MMFGovt', bps: 2_500, tier: 2 },
    ]);
    expect(computeCollateralFactorBps(snap)).toBe(9_800);
  });

  it('computes 9250 bps for 50% Tier 0 + 50% Tier 3 and respects custom weights', () => {
    const snap = makeSnapshot([
      { ordinal: 0, code: 'InsuredBankCash', bps: 5_000, tier: 0 },
      { ordinal: 10, code: 'Other', bps: 5_000, tier: 3 },
    ]);
    expect(computeCollateralFactorBps(snap)).toBe(9_250);
    expect(
      computeCollateralFactorBps(snap, { 0: 10_000, 1: 9_800, 2: 9_600, 3: 5_000 }),
    ).toBe(7_500);
  });

  it('assessAssetRisk applies gradual haircuts for lapsed and concentration breaches', () => {
    const snap = makeSnapshot([
      { ordinal: 0, code: 'InsuredBankCash', bps: 10_000, tier: 0 },
    ]);
    snap.maxSingleCustodianBps = 3_400; // > 25% default cap

    const conc = assessAssetRisk(snap, 'Daily');
    expect(conc.concentrationBreach).toBe(true);
    expect(conc.action).toBe('ThrottleBorrows');
    expect(conc.borrowCapMultiplierBps).toBe(5_000);
    expect(conc.collateralFactorBps).toBe(9_700);

    const lapsed = assessAssetRisk(snap, 'Lapsed');
    expect(lapsed.action).toBe('FreezeNewBorrows');
    expect(lapsed.borrowCapMultiplierBps).toBe(0);
    expect(lapsed.collateralFactorBps).toBe(9_500);

    snap.maxSingleCustodianBps = 1_000;
    snap.bridgeExposureBps = 10_000;
    const bridged = assessAssetRisk(snap, 'Daily');
    expect(bridged.bridgeBreach).toBe(true);
    expect(bridged.action).toBe('ThrottleBorrows');
    expect(bridged.collateralFactorBps).toBe(9_800);
  });
});
