<script lang="ts">
  import type { CompositionEntry } from '$lib/api';
  export let entries: CompositionEntry[];

  const tierLabel = ['T+0', 'T+1', 'T+2', 'Var'];
  const tierColor = ['#1a7a4d', '#2563eb', '#7c3aed', '#d97706'];

  const sorted = [...entries].sort((a, b) => a.ordinal - b.ordinal);
</script>

<table>
  <thead>
    <tr>
      <th>Category</th>
      <th>Tier</th>
      <th class="right">Allocation</th>
    </tr>
  </thead>
  <tbody>
    {#each sorted as entry (entry.code)}
      {#if entry.bps > 0}
        <tr>
          <td class="code">{entry.code.replace(/([A-Z])/g, ' $1').trim()}</td>
          <td>
            <span class="tier-pill" style="color:{tierColor[entry.tier]};border-color:{tierColor[entry.tier]}">
              {tierLabel[entry.tier]}
            </span>
          </td>
          <td class="right">
            <span class="pct">{(entry.bps / 100).toFixed(2)}%</span>
            <div class="bar-inline">
              <div class="bar-fill" style="width:{entry.bps / 100}%;background:{tierColor[entry.tier]}" />
            </div>
          </td>
        </tr>
      {/if}
    {/each}
  </tbody>
</table>

<style>
  table { width: 100%; border-collapse: collapse; font-size: 0.875rem; }
  th { text-align: left; padding: 0.5rem 0.75rem; color: #64748b; font-weight: 500; border-bottom: 1px solid #e2e8f0; }
  td { padding: 0.6rem 0.75rem; border-bottom: 1px solid #f1f5f9; }
  .code { color: #1e293b; }
  .right { text-align: right; }
  .tier-pill { font-size: 0.72rem; border: 1px solid; border-radius: 999px; padding: 0.1rem 0.5rem; white-space: nowrap; }
  .pct { font-variant-numeric: tabular-nums; font-weight: 600; }
  .bar-inline { height: 4px; background: #f1f5f9; border-radius: 2px; overflow: hidden; margin-top: 4px; }
  .bar-fill { height: 100%; border-radius: 2px; }
</style>
