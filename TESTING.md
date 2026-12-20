# Testing Methodology and Verification Results

This document records how the three inventory fixes in patches/inventory_fixes.py were tested against EVE Frontier build 3869583, the exact numbers measured at each tier, what was real versus stubbed, and every caveat found during verification.

## Test architecture

Testing used two offline verification tiers against the unmodified build 3869583 client Python runtime (with fixes applied only as in-memory runtime overlays so no installed game files were modified), plus a read-only live Stillness baseline check.

- Tier 1 (logic and call-count oracle): loads the unmodified client modules (eve.client.script.ui.shared.container, eve.client.script.environment.invCache, neotype.client.variantdetails, frontier.inventory.client.network_inventory) inside the client's own Python interpreter on its windowless stub renderer, substitutes a call-counting fake invbroker, and runs identical event sequences as shipped and with each overlay applied.
- Tier 2 (headless UI timing and profiling): boots the real client ServiceManager, settings/device services, uicore.Startup, client localization text data, icon service, CarbonUI Scroll, labels, and native Tr2FontMeasurer on the client's windowless stub renderer (TRINITYPLATFORM=stub, TRINITYNOPLATFORMCHECK=1). Instantiates a real _InvContBase in details view, feeds 20 single-stack OnVariantDetailsChanged ticks after 3 warm-up ticks across hold sizes of 20, 50, 150, and 300 stacks, and compares wall-clock milliseconds and displayed row labels between the unmodified and fixed paths.

## Tier 1 results: call-count and parity verification

Every test runs the same sequence twice (as shipped versus fixed) against a call-counting fake server and asserts output parity after each step.

| Test | Metric | As shipped | Fixed | Parity verification |
| --- | --- | --- | --- | --- |
| 1. _InvContBase (50 stacks shown, 20 single-stack ticks) | Refresh calls | 20 | 0 | Shown quantities match server for all 20 changed stacks |
| 1. _InvContBase | ChangeViewMode / RefreshView calls | 20 / 20 | 0 / 0 | |
| 1. _InvContBase | Rows rebuilt | 1,000 | 0 | |
| 1. _InvContBase | UpdateItem calls | 0 | 20 | |
| 1. _InvContBase | GetVariantDetails RPCs | 20 | 20 | Unchanged as expected for Fix 1 alone |
| 2. invCache.OnItemChange (20 pure moves: 10 location + 10 flag; 10 quantity/stacksize changes) | variantdetails.mark_stale calls | 30 | 10 | All 10 quantity/stacksize changes still mark stale and refetch |
| 2. invCache.OnItemChange | GetVariantDetails calls / items | 30 / 30 | 10 / 10 | |
| 3a. _variant_densities (10 reloads of 12 variants, sliding by 3 each reload) | GetLoadedVariantDetails calls | 10 | 10 | Density maps identical across all 10 reloads |
| 3a. _variant_densities | Variant IDs requested | 120 | 39 | -67.5% variant lookups |
| 3b. _variant_densities (10 reloads of identical 12 variants) | GetLoadedVariantDetails calls | 10 | 1 | Density maps identical across all 10 reloads (-90.0%) |
| 3b. _variant_densities | Variant IDs requested | 120 | 12 | -90.0% variant lookups |

Notes on Tier 1:

- In live play, variantdetails._drain_pending uses NonBlockingCallCombiner with _DRAIN_DELAY_SECONDS = 0.1 s, which merges multiple stale marks arriving within 100 ms into one batch. Tier 1 drains each mark immediately to measure per-event amplification when ticks arrive seconds apart (such as mining cycles or repeated container transfers).
- Tier 1 does not report wall-clock milliseconds because ChangeViewMode is stubbed to a counter and invbroker is an in-memory dictionary.

## Tier 2 results: native Windows headless UI timing (Fix 1)

Run natively on Windows (single process, low priority, isolated from the live game install). Each hold size runs 3 unmeasured warm-up ticks (after an initial container build so lazy type/text caches are warm in both runs), followed by 20 timed single-stack OnVariantDetailsChanged ticks in details view.

| Hold size (stacks) | As shipped mean / p50 / p90 / total ms | Fixed mean / p50 / p90 / total ms | Speedup | Latency reduction | Displayed rows match | Off-screen stale cached labels |
| --- | --- | --- | --- | --- | --- | --- |
| 20 | 54.16 / 53.42 / 59.96 / 1,083.1 | 1.92 / 1.86 / 2.57 / 38.5 | 28x | 96.4% | yes | 0 |
| 50 | 89.34 / 84.19 / 94.63 / 1,786.8 | 1.20 / 1.47 / 2.17 / 24.0 | 74x | 98.7% | yes | 1 |
| 150 | 114.40 / 112.59 / 129.66 / 2,288.1 | 0.92 / 0.56 / 2.56 / 18.4 | 124x | 99.2% | yes | 3 |
| 300 | 156.44 / 155.26 / 166.78 / 3,128.8 | 0.59 / 0.44 / 1.67 / 11.8 | 266x | 99.6% | yes | 4 |

Scaling and profiler findings:

- As shipped, per-tick cost scales linearly with hold size at roughly 50 ms + 0.35 ms per stack.
- With the fix, per-tick cost stays under 2 ms and decreases on larger holds because a single changed stack is usually outside the visible scroll viewport, so no panel reload is needed.
- Profiling one full rebuild showed 72% of as-shipped time is spent inside the client's native Tr2FontMeasurer re-measuring text for rebuilt rows.
- A Linux Wine cross-check produced 3x to 7x higher absolute times (slower Wine font measurement) with matching speedup ratios: 51x at 50 stacks, 147x at 150 stacks, and 314x at 300 stacks.

## Live Stillness baseline context (2026-12-20, build 3869583)

Two read-only observations on live Stillness explain how these client defects interact with live server load:

1. Live inventory and industry window DXGI Present check (18 stacks, idle): measured directly on live Windows exefile.exe via Microsoft-Windows-DXGI ETW Present events (Id 42), GPU Engine 3D utilization, and process CPU/working set across 10 s windows (unfocused windowed client, ship parked at rest with no active mining ticks):
   - All windows closed: 19.7 FPS (p50 39.91 ms, p95 101.05 ms, p99 166.80 ms, max 214.17 ms), 135.7% CPU (of one core), 19.6% GPU 3D, 717.1 MB working set.
   - Inventory open (All Cargo icon/grid view, 18 stacks): 19.3 FPS (p50 40.47 ms, p95 110.11 ms, p99 165.17 ms, max 244.29 ms), 139.2% CPU, 20.5% GPU 3D, 780.4 MB working set (+63.3 MB).
   - Industry / Digital Chemistry open (Schema view): 23.4 FPS (p50 32.15 ms, p95 82.47 ms, p99 189.08 ms, max 368.56 ms), 140.3% CPU, 22.4% GPU 3D, 877.6 MB working set (+160.5 MB).
   - Earlier single live start_job craft call with Inventory open (18 stacks): +8.3 MB working set jump (583.9 to 592.2 MB) and brief 200% CPU spikes at craft start.
   - Interpretation: simply having Inventory or Industry open at idle adds negligible steady-state GPU/CPU load on an 18-stack hold (though working set rises +63 to +160 MB and max frame hitches rise 214 -> 244 -> 369 ms). Live focused-window FPS during active mining with 100+ stacks in details view has not been tested yet.
2. Live server-side inventory RPC latency (separate server bottleneck): across a full day of live Ghost Protocol logs on Stillness (pre-2026-12-21 update), 50 of 114 loot calls (43.9%) exceeded the client's ~4.35 s wait window and returned pending: true, with verified end-to-end cargo arrival taking up to 20.9 to 24.3 s (bounded by 5 to 6 unchanged intermediate list_cargo polls). Similarly, 29 of 41 move_to_container calls (70.7%) and 28 of 105 stack_all calls (26.7%, p90 5.45 s, max 7.43 s) returned pending: true, and collect_output reached 10.53 s max (p50 2.38 s). While Fix 1 addresses client UI freeze and Fixes 2 and 3 reduce redundant client-to-invbroker RPCs, the 20+ s move delay itself is server-side (the client wreck-looting path already batches moves into a single moniker.MultiAdd RPC).

## What was real, what was stubbed, and known caveats

Real components exercised in Tier 2:

- Client ServiceManager, settings, and device services
- uicore.Startup and CarbonUI Scroll / label hierarchy
- Client localization text tables and icon service with on-disk caches
- Native Tr2FontMeasurer
- Unmodified _InvContBase.OnVariantDetailsChanged, Refresh, _ChangeViewMode, RefreshView, and UpdateItem

Stubbed or excluded in Tier 2:

- Session metadata, remote services (any remote call raises; zero remote calls occurred during timing), embedded browser module, and an offline inventory controller returning the item rows.
- GPU rendering: _trinity_stub.pyd performs no GPU draw calls, so Tier 2 milliseconds are a CPU, layout, and font-measurement lower bound.
- Tasklet scheduling: ChangeViewMode normally spawns _ChangeViewMode on a new tasklet; in Tier 2 it runs synchronously so each tick's full work is captured in the timer.

Caveats discovered during testing (actionable before upstream merge):

1. Off-screen cached row labels in details view: "Displayed rows match" compares item_columns.GetItemLabel(rec, entry, 0) (what InvItem.UpdateLabel displays when loaded). Rows below the visible viewport retain the previous cached entry.label string until scrolled into view, when the panel recomputes it. Any sort or text filter reading entry.label on off-screen rows would see stale quantities unless UpdateItem also updates entry.label.
2. Icon view UpdateItem TypeError: in icon/grid view, the shipped _InvContBase.UpdateItem branch raised a TypeError iterating rowNode.internalNodes, causing the overlay's exception handler to fall back to self.Refresh(). Inspecting and fixing that loop in icon view would extend the speedup from details/list view to icon/grid view as well.
3. Pure-move server invariant for Fix 2: confirm server-side that an item change carrying only ixLocationID and/or ixFlag never alters neoType properties or continuous quantity.
4. Synthetic test artifact checked and excluded: invCache.OnItemChange calls logmodule.LogTraceback('invCache processing a ixQuantity change') when const.ixQuantity appears in change. Normal stack-size updates use const.ixStackSize, so that traceback is an intentional legacy deprecation check rather than a mining-tick defect.
