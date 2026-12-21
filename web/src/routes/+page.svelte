<script lang="ts">
  import { onMount } from 'svelte';
  import { listAssets, type AssetSummary } from '$lib/api';
  import AssetCard from '$lib/components/AssetCard.svelte';

  let assets: AssetSummary[] = [];
  let error = '';
  let loading = true;

  onMount(async () => {
    try {
      const data = await listAssets();
      assets = data.assets;
    } catch (e) {
      error = e instanceof Error ? e.message : 'Could not load assets';
    } finally {
      loading = false;
    }
  });
</script>

<svelte:head>
  <title>Strata — Reserve Composition Oracle</title>
</svelte:head>

<main class="shell">
  <header>
    <h1>Strata</h1>
    <p class="tag">
      Reserve composition oracle for Stellar stablecoins.
      Tier-mapped, attestation-graded, lender-consumable.
    </p>
  </header>

  {#if loading}
    <div class="loading">Loading…</div>
  {:else if error}
    <div class="error">{error}</div>
  {:else if assets.length === 0}
    <div class="empty">
      No covered assets yet. Register an asset and publish its first snapshot
      via the ingestion pipeline.
    </div>
  {:else}
    <div class="grid">
      {#each assets as asset (asset.assetSac)}
        <AssetCard {asset} />
      {/each}
    </div>
  {/if}

  <footer class="scope-note">
    Snapshots record accountant opinions or issuer disclosures at a point in time,
    not proof of underlying asset possession or custody.
  </footer>
</main>

<style>
  .shell {
    max-width: 1100px;
    margin: 0 auto;
    padding: 2.5rem 1rem 5rem;
  }
  header h1 { margin: 0; font-size: 2rem; letter-spacing: -0.025em; }
  .tag { margin: 0.4rem 0 2rem; color: #64748b; }
  .loading, .empty { color: #94a3b8; padding: 2rem 0; }
  .error { color: #dc2626; }
  .grid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(340px, 1fr));
    gap: 1.25rem;
  }
  .scope-note {
    margin-top: 3rem;
    padding-top: 1rem;
    border-top: 1px solid #e2e8f0;
    font-size: 0.78rem;
    color: #64748b;
  }
</style>
