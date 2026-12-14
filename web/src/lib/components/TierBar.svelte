<script lang="ts">
  /**
   * Stacked horizontal bar showing tier allocation as a percentage strip.
   * This is the central visual of the Strata dashboard — at a glance,
   * more green (Tier 0) is better for a lender.
   */
  import type { TierSummary } from '$lib/api';
  export let tiers: TierSummary[];
</script>

<div class="bar-wrap">
  <div class="bar">
    {#each tiers as t (t.tier)}
      {#if t.bps > 0}
        <div
          class="seg"
          style="width:{t.bps / 100}%;background:{t.color}"
          title="{t.label}: {(t.bps / 100).toFixed(1)}%"
        />
      {/if}
    {/each}
  </div>
  <div class="labels">
    <span>0%</span>
    <span>25%</span>
    <span>50%</span>
    <span>75%</span>
    <span>100%</span>
  </div>
</div>

<style>
  .bar-wrap { }
  .bar {
    height: 32px;
    border-radius: 8px;
    overflow: hidden;
    display: flex;
    background: #f1f5f9;
  }
  .seg { height: 100%; transition: width 0.4s ease; }
  .labels {
    display: flex;
    justify-content: space-between;
    font-size: 0.72rem;
    color: #94a3b8;
    margin-top: 0.3rem;
  }
</style>
