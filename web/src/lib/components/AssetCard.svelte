<script lang="ts">
  import type { AssetSummary } from '$lib/api';
  export let asset: AssetSummary;

  const freshnessColor: Record<string, string> = {
    Daily: '#d1fae5',
    AttestedMonthly: '#dbeafe',
    Lapsed: '#fee2e2',
    None: '#f3f4f6',
  };
  const freshnessText: Record<string, string> = {
    Daily: 'Daily (OCC)',
    AttestedMonthly: 'Monthly attested',
    Lapsed: 'Lapsed',
    None: 'No snapshot',
  };
</script>

<a href="/asset/{encodeURIComponent(asset.assetSac)}" class="card">
  <div class="top">
    <h3>{asset.displayName || asset.assetSac}</h3>
    <span
      class="badge"
      style="background:{freshnessColor[asset.freshnessClass]}"
    >{freshnessText[asset.freshnessClass]}</span>
  </div>
  <p class="issuer">{asset.issuerId} · {asset.currency || 'USD'} · {asset.assetClass || 'Stablecoin'}</p>
  {#if asset.isAttested}
    <span class="attest">✓ Attested</span>
  {:else}
    <span class="attest unatt">Issuer-only</span>
  {/if}
</a>

<style>
  .card {
    display: block;
    text-decoration: none;
    color: inherit;
    background: #fff;
    border: 1px solid #e2e8f0;
    border-radius: 12px;
    padding: 1rem 1.25rem;
    transition: box-shadow 0.15s;
  }
  .card:hover { box-shadow: 0 4px 16px rgba(0,0,0,0.08); }
  .top { display: flex; justify-content: space-between; align-items: flex-start; }
  h3 { margin: 0; font-size: 1rem; }
  .badge { font-size: 0.72rem; padding: 0.15rem 0.55rem; border-radius: 999px; white-space: nowrap; }
  .issuer { margin: 0.3rem 0 0.5rem; font-size: 0.8rem; color: #64748b; }
  .attest { font-size: 0.75rem; color: #065f46; }
  .unatt { color: #92400e; }
</style>
