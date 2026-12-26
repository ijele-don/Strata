<script lang="ts">
  import { page } from '$app/stores';
  import { onMount } from 'svelte';
  import {
    assessAssetRisk,
    computeCollateralFactorBps,
    getSnapshot,
    getHistory,
    snapToTierSummary,
  } from '$lib/api';
  import type { RiskAssessment, Snapshot, TierSummary } from '$lib/api';
  import TierBar from '$lib/components/TierBar.svelte';
  import CompositionTable from '$lib/components/CompositionTable.svelte';

  const assetSac = $page.params.sac;

  let latest: Snapshot | null = null;
  let history: Snapshot[] = [];
  let tiers: TierSummary[] = [];
  let collateralFactorBps = 0;
  let risk: RiskAssessment | null = null;
  let error = '';

  onMount(async () => {
    try {
      const [snap, hist] = await Promise.all([
        getSnapshot(assetSac),
        getHistory(assetSac),
      ]);
      latest = snap.snapshot;
      history = hist.snapshots;
      tiers = snapToTierSummary(latest);
      risk = assessAssetRisk(latest, latest.isAttested ? 'AttestedMonthly' : 'Daily');
      collateralFactorBps = risk.collateralFactorBps;
    } catch (e) {
      error = e instanceof Error ? e.message : 'Could not load snapshot';
    }
  });

  function usdLabel(cents: number): string {
    return '$' + (cents / 100).toLocaleString('en-US', { maximumFractionDigits: 0 });
  }
</script>

<svelte:head>
  <title>{assetSac} — Strata</title>
</svelte:head>

<main class="shell">
  <a href="/" class="back">← All assets</a>

  {#if error}
    <div class="error">{error}</div>
  {:else if !latest}
    <div class="loading">Loading…</div>
  {:else}
    <header>
      <h1 class="asset-id">{assetSac}</h1>
      <div class="meta">
        <span>As of <strong>{latest.asOf}</strong></span>
        {#if latest.isAttested}
          <span class="badge attested">Attested · {latest.attestorId}</span>
        {:else}
          <span class="badge issuer">Issuer-only</span>
        {/if}
        <span>Total reserve <strong>{usdLabel(latest.totalReserveUsdCents)}</strong></span>
        <span>
          Collateral factor
          <strong>{(collateralFactorBps / 100).toFixed(2)}%</strong>
          ({collateralFactorBps.toLocaleString('en-US')} bps)
        </span>
        {#if latest.maxSingleCustodianBps}
          <span class="badge {risk?.concentrationBreach ? 'issuer' : 'attested'}">
            Max custodian {(latest.maxSingleCustodianBps / 100).toFixed(1)}%
          </span>
        {/if}
        {#if latest.bridgeExposureBps}
          <span class="badge {risk?.bridgeBreach ? 'issuer' : 'attested'}">
            Bridge {(latest.bridgeExposureBps / 100).toFixed(1)}%
          </span>
        {/if}
        {#if risk}
          <span>
            Risk signal: <strong>{risk.action}</strong>
            (Borrow cap {(risk.borrowCapMultiplierBps / 100).toFixed(0)}%)
          </span>
        {/if}
      </div>
    </header>

    <!-- Tier stacked bar — the central visual thesis -->
    <section class="tier-section">
      <h2>Tier composition</h2>
      <TierBar {tiers} />
      <div class="tier-legend">
        {#each tiers as t}
          <div class="legend-row">
            <span class="dot" style="background:{t.color}" />
            <span>{t.label}</span>
            <span class="pct">{(t.bps / 100).toFixed(1)}%</span>
          </div>
        {/each}
      </div>
    </section>

    <!-- Full category breakdown -->
    <section>
      <h2>Category breakdown</h2>
      <CompositionTable entries={latest.composition} />
    </section>

    <!-- Source anchoring -->
    <section class="anchors">
      <h2>On-chain anchors</h2>
      <dl>
        <dt>IPFS CID</dt>
        <dd>
          <a
            href="https://ipfs.io/ipfs/{latest.reportCid}"
            target="_blank"
            rel="noopener noreferrer"
            class="mono">{latest.reportCid}</a>
        </dd>
        <dt>SHA-256 hash</dt>
        <dd class="mono">{latest.reportHash}</dd>
        <dt>Published at</dt>
        <dd>{new Date(latest.publishedAt).toLocaleString()}</dd>
      </dl>
    </section>

    <!-- Snapshot history timeline -->
    {#if history.length > 1}
      <section class="history">
        <h2>Snapshot history ({history.length})</h2>
        <div class="timeline">
          {#each history as snap, i (snap.asOf)}
            {@const t = snapToTierSummary(snap)}
            <div class="timeline-row">
              <span class="date">{snap.asOf}</span>
              <div class="mini-bar">
                {#each t as tier}
                  <div
                    class="mini-seg"
                    style="width:{tier.bps / 100}%;background:{tier.color}"
                    title="{tier.label} {(tier.bps / 100).toFixed(1)}%"
                  />
                {/each}
              </div>
              {#if snap.isAttested}
                <span class="badge attested sm">A</span>
              {/if}
            </div>
          {/each}
        </div>
      </section>
    {/if}
  {/if}

  <footer class="scope-note">
    Snapshots record accountant opinions or issuer disclosures at a point in time,
    not proof of underlying asset possession or custody.
  </footer>
</main>

<style>
  .shell { max-width: 920px; margin: 0 auto; padding: 2rem 1rem 5rem; }
  .back { color: #64748b; text-decoration: none; font-size: 0.875rem; }
  header { margin: 1.5rem 0; }
  .asset-id { margin: 0 0 0.4rem; font-size: 1.75rem; }
  .meta { display: flex; gap: 1rem; align-items: center; flex-wrap: wrap; color: #475569; font-size: 0.875rem; }
  .badge { padding: 0.15rem 0.6rem; border-radius: 999px; font-size: 0.75rem; }
  .badge.attested { background: #d1fae5; color: #065f46; }
  .badge.issuer { background: #fef3c7; color: #92400e; }
  .badge.sm { font-size: 0.65rem; padding: 0.1rem 0.4rem; }
  .error { color: #dc2626; }
  .loading { color: #94a3b8; }
  h2 { font-size: 1rem; font-weight: 600; margin: 2rem 0 0.75rem; color: #374151; }
  .tier-section { }
  .tier-legend { margin-top: 0.75rem; display: grid; gap: 0.35rem; }
  .legend-row { display: flex; align-items: center; gap: 0.5rem; font-size: 0.85rem; }
  .dot { width: 10px; height: 10px; border-radius: 50%; flex-shrink: 0; }
  .pct { margin-left: auto; font-weight: 600; font-variant-numeric: tabular-nums; }
  .anchors dl { display: grid; grid-template-columns: auto 1fr; gap: 0.4rem 1rem; font-size: 0.85rem; }
  dt { color: #64748b; white-space: nowrap; }
  dd { margin: 0; overflow: hidden; text-overflow: ellipsis; }
  .mono { font-family: monospace; font-size: 0.8rem; word-break: break-all; }
  .history { }
  .timeline { display: grid; gap: 0.5rem; }
  .timeline-row { display: flex; align-items: center; gap: 0.75rem; }
  .date { font-size: 0.8rem; color: #64748b; white-space: nowrap; width: 7rem; }
  .mini-bar { flex: 1; height: 12px; border-radius: 4px; overflow: hidden; display: flex; }
  .mini-seg { height: 100%; }
  .scope-note {
    margin-top: 3rem;
    padding-top: 1rem;
    border-top: 1px solid #e2e8f0;
    font-size: 0.78rem;
    color: #64748b;
  }
</style>
