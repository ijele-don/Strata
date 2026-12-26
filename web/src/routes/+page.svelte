<script lang="ts">
  import { onMount } from 'svelte';
  import { listAssets, seedDemoAssets, type AssetSummary } from '$lib/api';
  import AssetCard from '$lib/components/AssetCard.svelte';

  const CLASSES: Array<'All' | AssetSummary['assetClass']> = [
    'All',
    'Stablecoin',
    'SyntheticDollar',
    'BridgedDollar',
    'TokenizedFund',
    'RegionalAnchor',
  ];

  let assets: AssetSummary[] = [];
  let selectedClass: 'All' | AssetSummary['assetClass'] = 'All';
  let error = '';
  let loading = true;
  let seeding = false;

  $: filteredAssets =
    selectedClass === 'All'
      ? assets
      : assets.filter((a) => a.assetClass === selectedClass);

  async function loadAssets() {
    loading = true;
    error = '';
    try {
      const data = await listAssets();
      assets = data.assets;
    } catch (e) {
      error = e instanceof Error ? e.message : 'Could not load assets';
    } finally {
      loading = false;
    }
  }

  async function handleSeed() {
    seeding = true;
    try {
      await seedDemoAssets();
      await loadAssets();
    } catch (e) {
      error = e instanceof Error ? e.message : 'Failed to seed demo assets';
    } finally {
      seeding = false;
    }
  }

  onMount(loadAssets);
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
      <p>
        No covered assets yet. Register an asset and publish its first snapshot
        via the ingestion pipeline, or load the Stellar ecosystem demo set.
      </p>
      <button class="seed-btn" on:click={handleSeed} disabled={seeding}>
        {seeding ? 'Seeding…' : 'Seed Stellar demo assets'}
      </button>
    </div>
  {:else}
    <div class="filters">
      {#each CLASSES as cls}
        <button
          class="filter-btn"
          class:active={selectedClass === cls}
          on:click={() => (selectedClass = cls)}
        >
          {cls}
        </button>
      {/each}
    </div>
    <div class="grid">
      {#each filteredAssets as asset (asset.assetSac)}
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
  .filters { display: flex; gap: 0.5rem; flex-wrap: wrap; margin-bottom: 1.25rem; }
  .filter-btn {
    border: 1px solid #cbd5e1;
    background: #fff;
    color: #334155;
    padding: 0.3rem 0.75rem;
    border-radius: 999px;
    font-size: 0.8rem;
    cursor: pointer;
  }
  .filter-btn.active { background: #0f172a; color: #fff; border-color: #0f172a; }
  .seed-btn {
    margin-top: 0.75rem;
    background: #0f172a;
    color: #fff;
    border: none;
    padding: 0.55rem 1rem;
    border-radius: 8px;
    cursor: pointer;
    font-size: 0.85rem;
  }
  .seed-btn:disabled { opacity: 0.6; cursor: not-allowed; }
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
