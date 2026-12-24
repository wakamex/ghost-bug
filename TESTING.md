# Testing Methodology and Verification Results

This document records how the nine client fixes in patches/inventory_fixes.py and runtime/apply_fixes.py were tested against EVE Frontier build 3869583, the exact numbers measured at each tier, what was real versus stubbed, and every caveat found during verification.

## Test architecture

Testing used two offline verification tiers against the unmodified build 3869583 client Python runtime (with fixes applied only as in-memory runtime overlays so no installed game files were modified), plus a read-only live Stillness baseline check.

- Tier 1 (logic and call-count oracle): loads the unmodified client modules (eve.client.script.ui.shared.container, eve.client.script.environment.invCache, neotype.client.variantdetails, frontier.inventory.client.network_inventory) inside the client's own Python interpreter on its windowless stub renderer, substitutes a call-counting fake invbroker, and runs identical event sequences as shipped and with each overlay applied.
- Tier 2 (headless UI timing and profiling): boots the real client ServiceManager, settings/device services, uicore.Startup, client localization text data, icon service, CarbonUI Scroll, labels, and native Tr2FontMeasurer on the client's windowless stub renderer (TRINITYPLATFORM=stub, TRINITYNOPLATFORMCHECK=1). Instantiates a real _InvContBase in details view, feeds 20 single-stack OnVariantDetailsChanged ticks after 3 warm-up ticks across hold sizes of 20, 50, 150, and 300 stacks, and compares wall-clock milliseconds and displayed row labels between the unmodified and fixed paths.

## Tier 1 results: call-count and parity verification

Every test runs the same sequence twice (as shipped versus fixed) against a call-counting fake server and asserts output parity after each step.

| Test | Metric | Shipped | Fixed | Parity |
| --- | --- | --- | --- | --- |
| Fix 1 (50 stacks, 20 ticks) | Refresh calls | 20 | 0 | All 20 match |
| Fix 1 | ChangeViewMode / RefreshView | 20 / 20 | 0 / 0 | |
| Fix 1 | Rows rebuilt | 1,000 | 0 | |
| Fix 1 | UpdateItem calls | 0 | 20 | |
| Fix 1 | GetVariantDetails RPCs | 20 | 20 | Expected |
| Fix 2 (20 moves + 10 qty changes) | mark_stale calls | 30 | 10 | 10/10 qty refetched |
| Fix 2 | GetVariantDetails calls | 30 | 10 | |
| Fix 3a (10 reloads, sliding by 3) | RPCs / variants | 10 / 120 | 10 / 39 | Exact (-67.5%) |
| Fix 3b (10 reloads, same 12) | RPCs / variants | 10 / 120 | 1 / 12 | Exact (-90.0%) |

Notes on Tier 1:

- In live play, variantdetails._drain_pending uses NonBlockingCallCombiner with _DRAIN_DELAY_SECONDS = 0.1 s, which merges multiple stale marks arriving within 100 ms into one batch. Tier 1 drains each mark immediately to measure per-event amplification when ticks arrive seconds apart (such as mining cycles or repeated container transfers).
- Tier 1 does not report wall-clock milliseconds because ChangeViewMode is stubbed to a counter and invbroker is an in-memory dictionary.

## Tier 2 results: native Windows headless UI timing (Fix 1)

Run natively on Windows (single process, low priority, isolated from the live game install). Each hold size runs 3 unmeasured warm-up ticks (after an initial container build so lazy type/text caches are warm in both runs), followed by 20 timed single-stack OnVariantDetailsChanged ticks in details view. Displayed row labels matched between shipped and fixed runs on every tick at every hold size.

| Stacks | Shipped mean / p50 / p90 (ms) | Fixed mean / p50 / p90 (ms) | Speedup | Off-screen stale labels |
| --- | --- | --- | --- | --- |
| 20 | 54.16 / 53.42 / 59.96 | 1.92 / 1.86 / 2.57 | 28x (-96.4%) | 0 |
| 50 | 89.34 / 84.19 / 94.63 | 1.20 / 1.47 / 2.17 | 74x (-98.7%) | 1 |
| 150 | 114.40 / 112.59 / 129.66 | 0.92 / 0.56 / 2.56 | 124x (-99.2%) | 3 |
| 300 | 156.44 / 155.26 / 166.78 | 0.59 / 0.44 / 1.67 | 266x (-99.6%) | 4 |

Scaling and profiler findings:

- As shipped, per-tick cost scales linearly with hold size at roughly 50 ms + 0.35 ms per stack.
- With the fix, per-tick cost stays under 2 ms and decreases on larger holds because a single changed stack is usually outside the visible scroll viewport, so no panel reload is needed.
- Profiling one full rebuild showed 72% of as-shipped time is spent inside the client's native Tr2FontMeasurer re-measuring text for rebuilt rows.
- A Linux Wine cross-check produced 3x to 7x higher absolute times (slower Wine font measurement) with matching speedup ratios: 51x at 50 stacks, 147x at 150 stacks, and 314x at 300 stacks.

## Tier 3 results: real DX11 GPU-rendered 4K A/B (Fix 1)

Run natively on Windows (NVIDIA GeForce RTX 3080) using the unmodified client's own DirectX 11 renderer (_trinity_dx11.pyd) offline in a 3840 x 2160 window with vsync enabled (60 Hz, 16.67 ms frame budget), real _InvContBase in details view, and 20 single-stack OnVariantDetailsChanged ticks per hold size.

| Stacks | Shipped tick mean / p50 / max (ms) | Fixed tick mean / p50 / max (ms) | Dropped 60 Hz frames | Steady open (ms) |
| --- | --- | --- | --- | --- |
| 50 | 105.97 / 103.27 / 136.66 | 22.14 / 16.40 / 128.88* | ~5 -> 0 (p50) | 16.67 -> 16.66 |
| 300 | 189.09 / 187.31 / 211.63 | 16.85 / 16.88 / 18.69 | ~10 -> 0 | 16.66 -> 16.67 |

Notes on Tier 3:

- Baseline frames with no inventory window open averaged 16.66 ms before the test and 16.67 ms after (p50 16.63 to 16.66 ms, vsync-bound). Steady frames with the inventory window open and frames between ticks were all 16.32 to 16.67 ms, confirming that an open inventory window costs zero extra 60 Hz frames until a stack-change tick triggers a rebuild.
- *The single 128.88 ms outlier at N=50 fixed was an offline harness artifact on the first UpdateItem call, where lg.Info lazily started the log service on the main tasklet (RuntimeError: Main tasklet cannot block in Synchro) and triggered the overlay's fallback to self.Refresh(); once the log service was running, N=300 fixed had zero fallbacks and a 18.69 ms maximum frame time across all 20 ticks.
- Total GPU cost matches Tier 2 closely: roughly 17 ms of steady DX11 frame/vsync overhead plus the Tier 2 CPU/layout/font cost (89 ms + 17 ms = 106 ms at 50 stacks; 156 ms + ~33 ms = 189 ms at 300 stacks), and Fix 1 removes the entire dropped-frame hitch at 60 Hz (benchmark process used 189 MB dedicated VRAM, ~1% 3D engine load).

## Multi-container cargo oracle results (Fixes 4 and 5)

Run against the unmodified client's invCache, invCacheContainer, ShipCargo, frontier.creation.client.containers.cargo, and frontier.inventory.client.creation_cargo_picker across N = 2, 10, 20, and 30 cargo containers (8 neoType stacks per container) against a call-counting fake server.

### Parallel container prefetch on cold inventory open (Fix 5, 4N + 3 calls)

On first inventory open, after a session change, or after InvalidateCache (for example a location change), each container triggers GetInventoryFromId, List (cargo), GetSelfInvItem (from the first GetCapacity reading typeID), and GetVariantDetails sequentially, plus shared ship and descriptor lookups (4N + 3 total calls: 123 calls at 30 containers).

Tested with a scheduler-aware fake server using blue.synchro.SleepWallclock (100 ms per round trip) driven by blue.os.Pump() so uthread.parallel tasklets genuinely overlap. "Open" covers cargo items, capacity gauge, and picker fills. Items, capacity, and picker fills matched identically at every size, and total server calls by kind were unchanged (at N = 30: 31 GetInventoryFromId, 31 List, 30 GetSelfInvItem, 30 GetVariantDetails, 1 GetItemDescriptor):

| Containers | Shipped (100 ms RTT) | Fixed (100 ms RTT) | RTTs deep | Speedup |
| --- | --- | --- | --- | --- |
| 2 | 1.12 s (11 calls) | 0.71 s (11 calls) | 11.2 -> 7.1 | 1.6x |
| 10 | 4.37 s (43 calls) | 0.71 s (43 calls) | 43.7 -> 7.1 | 6.1x |
| 20 | 8.43 s (83 calls) | 0.72 s (83 calls) | 84.3 -> 7.2 | 11.7x |
| 30 | 12.53 s (123 calls) | 0.73 s (123 calls) | 125.3 -> 7.3 | 17.2x |

Edge cases verified on Fix 5:

- Single container List failure: prefetch catches the error and lets the shipped sequential path raise the exact same RuntimeError on that container; healthy containers remain cached, cutting the retry open from 8 calls to 2 calls once the server recovers.
- Cache invalidation (InvalidateCache on location change): prefetch refetches only dropped entries with zero extra calls (12 shipped -> 12 fixed), provided the item-list path skips GetSelfInvItem and only the capacity/view path fetches it.
- Server burst cap: uncapped uthread.parallel issues up to N concurrent requests on open; capping batch concurrency around 8 in production limits burst load while retaining most of the speedup.

### Duplicate per-change cargo rescans (Fix 4)

Once container caches are warm, each item change still causes four separate listeners to rescan every container on the ship and re-sum all stack volumes (scaling roughly 1.15 ms per container per change under Wine). Caching creation_cargo_view per (creation.item_id, module set) and invalidating it after every inventory change eliminates the duplicate scans with identical picker fills:

| Listener (N = 30 containers, 8 stacks each) | As shipped (Wine) | With Fix 4 (Wine) |
| --- | --- | --- |
| Location picker | 7.10 ms (1 scan, 240 volume reads) | 6.97 ms (1 scan, 240 volume reads) |
| Capacity gauge | 6.35 ms (1 scan, 240 volume reads) | 0.01 ms (0 scans, reuses picker scan) |
| Fuel display (two scans) | 13.53 ms (2 scans, 480 volume reads) | 0.00 ms (0 scans) |
| Take-cargo HUD | 7.83 ms (1 scan, 240 volume reads) | 1.22 ms (0 cargo-view scans; item list uncached) |
| Combined per change | ~34.8 ms (5 scans) | ~8.2 ms (1 scan, -76.5%) |

Note: Fix 4 must return shallow copies or frozen tuples of `(containers, items)` so no consumer can mutate a shared cached list. Eight additional modules also walk creation_cargo_view, creation_cargo_items, or ShipCargo.GetCapacity (including frontier.digitalchemistry.client.controller, which listens to OnVariantDetailsChanged); any that go through creation_cargo_view benefit automatically.

### Live Stillness cargo-churn A-B-A-B (Fixes 1, 2, 4, and 6)

Verified live on Stillness build 3869583 via https://github.com/wakamex/ghost-patcher using an external read-only long-frame recorder (DXGI Present ETW + Windows Performance Toolkit kernel CPU/fault stacks + 200 Hz non-blocking py-spy chrometrace). The client ran in the foreground with 3D rendering active (render-off disabled, 0.0 ms frame-cap sleep across all windows), All Cargo open in icon view, host RAM load steady at 75% (3.88 to 3.95 / 15.91 GB available), and a continuous loop of 50 alternating 10 s craft-and-collect jobs driving real item-change events. After a discarded 60 s warm-up under the same workload to clear cold module paging and first-call caches, four alternating 30 s windows ran back-to-back (unpatched U1 -> patched P1 -> reverted U2 -> patched P2 -> reverted, verified active: []):

| Window (30 s, foreground, 3D on) | State | FPS | p50 / p95 / p99 / max (ms) | Frames >= 60 ms | Slow frames hitting creation_cargo_view / InvContCapacityGauge |
| --- | --- | --- | --- | --- | --- |
| U1 | Unpatched | 59.02 | 16.07 / 27.14 / 38.11 / 211.73 | 5 | 2 (99.3 ms, 118.1 ms; 20.4 to 28.0 ms in creation_cargo_view) |
| P1 | Fixes 1, 2, 4, 6 | 58.71 | 16.20 / 26.29 / 35.92 / 215.17 | 9 | 0 |
| U2 | Unpatched (reverted) | 56.61 | 16.05 / 29.17 / 54.86 / 403.30 | 14 | 3 (86.9 ms, 111.8 ms, 121.0 ms; 22.7 to 31.7 ms in creation_cargo_view) |
| P2 | Fixes 1, 2, 4, 6 | 59.56 | 16.23 / 24.95 / 33.66 / 139.48 | 3 | 0 |

Notes and caveats on the live A-B-A-B:

- Reversal: slow frames attributed to creation_cargo_view / InvContCapacityGauge went 2 -> 0 -> 3 -> 0 across U1 -> P1 -> U2 -> P2 (zero cargo-view stacks in either patched window; pooled across all four windows, InvContCapacityGauge._ResetGauges showed 62.6x enrichment in >= 60 ms frames and piece_from_item showed 41.4x, exclusively in the unpatched windows).
- Scope caveat: this is one four-window A-B-A-B sequence on one live session, and U2's higher p99/max (54.86 / 403.30 ms) also carried two unrelated first-use static-data cold-load hard faults (recipeFacilitiesLoader.pyd 113.5 ms and _carbonssl.pyd 295.4 ms).
- Parked closed-window comparison (210 s, 12,665 frames, same session and foreground 3D-on settings with Inventory closed and no crafting): 59.99 FPS, p50 16.13 ms, p95 26.45 ms, p99 36.44 ms, max 75.11 ms, only 3 frames >= 60 ms (0.02%, 0.85/min vs 15.5/min during cargo churn).

## Digital Chemistry controller oracle results (Fix 6)

Run against the client's real 263 recipes, catalogs, describe_rows, and slot_quantities across 36, 150, and 300 stacks spread over the 132 neoType input materials with random stats inside natural bounds. After modifying one stack's quantity, shipped (clearing all of self._candidates) and Fix 6 (evicting only the changed itemID) produced identical availability across all 263 recipes (and availability changed with the quantity move, confirming non-vacuous parity).

Native Windows ran at low priority while the live game client was also running on the same machine (so native times were contended and higher than uncontended Wine); both are reported below:

| Distinct stacks | Shipped native / Wine (ms) | Fix 6 native / Wine (ms) | Speedup (native) |
| --- | --- | --- | --- |
| 36 | 60.3 / 43.6 | 10.7 / 8.1 | 5.6x (-82.3%) |
| 150 | 255.0 / 180.7 | 43.9 / 27.1 | 5.8x (-82.8%) |
| 300 | 545.2 / 379.7 | 87.4 / 64.0 | 6.2x (-84.0%) |

Notes on Fix 6:

- Double-fire interaction: a single quantity change fires OnItemChanged immediately and then OnVariantDetailsChanged once the mark_stale refetch returns. The controller's 0.2 s debounce merges them only if the refetch finishes within 0.2 s; under live server latency (> 0.2 s), the full pass runs twice. Fix 2 removes the second trigger on pure moves.
- Remaining cost (~79 ms at 300 stacks natively, 7.6 ms at 36 stacks, ~0.26 ms/stack/change): slot_quantities still evaluates all 263 recipes on every change. Testing type-filtered recomputation showed 139 of 263 recipes have an open input slot (any type) or match the changed type, cutting the Wine remainder by only about a third (36 stacks 7.8 -> 4.4 ms, 300 stacks 54.0 -> 34.7 ms); a larger reduction would require incremental per-recipe totals or evaluating only visible recipe entries.

### Live Stillness Fix 6 Digital Chemistry A-B-A-B (build 3871971)

Verified live on Stillness build 3871971 (Sigils 0.8.3.0) with Fix 6 applied in isolation (fix6_dchem_keep_descriptions alone, one causal factor) via https://github.com/wakamex/ghost-patcher. The client ran in the foreground with 3D rendering active (render-off disabled, 0.0 ms frame-cap sleep), Digital Chemistry open over 116 cargo stacks, host RAM load steady at 85%, and a continuous loop of alternating 10 s craft-and-collect jobs. Four alternating 25 s windows ran back-to-back (U1 -> P1 -> U2 -> P2 -> reverted, verified active: []; all nine fixes also passed live apply in 107 ms and clean revert on build 3871971):

| Window (25 s, 116 stacks, 3D on) | State | FPS | p99 / max (ms) | Frames >= 60 ms | Digital Chemistry / describe / rangecheck CPU (ms) | creation_cargo_view control (ms) |
| --- | --- | --- | --- | --- | --- | --- |
| U1 | Unpatched | 49.75 | 163.51 / 387.32 | 28 | 3,886.4 / 2,850.3 / 2,493.5 | 566.6 |
| P1 | Fix 6 alone | 53.86 | 83.36 / 235.97 | 21 | 2,263.1 / 1,337.0 / 934.9 | 517.5 |
| U2 | Unpatched (reverted) | 52.12 | 91.86 / 266.84 | 21 | 2,729.1 / 1,990.7 / 1,769.8 | 579.8 |
| P2 | Fix 6 alone | 55.47 | 61.00 / 232.73 | 15 | 1,540.6 / 945.3 / 746.1 | 518.6 |

Every metric reversed cleanly on revert (P1 -> U2) and improved again on re-apply (U2 -> P2): pooled FPS rose +7.4% (50.94 -> 54.67), pooled p99 fell -43.4% (127.7 -> 72.2 ms), pooled max fell -28.3% (327.1 -> 234.4 ms), >= 60 ms frames fell -26.5% (49 -> 36), describe CPU fell -52.9%, and rangecheck CPU fell -60.6%, while the untouched negative-control creation_cargo_view stayed flat at 518 to 580 ms across all four windows.

## Corrections in v0.2.3

The runtime versions of Fixes 2, 4 and 8 in v0.2.2 and earlier changed what the client shows or reports. Tested offline on build 3873431 with the client's own code: its inventory cache, stack details and cargo view against a stand-in server that answers after 108 ms, and its NearbyWatch and event ticker on invented surroundings.

| Fix | Fault up to v0.2.2 | Offline result, v0.2.2 | Offline result, v0.2.3 |
| --- | --- | --- | --- |
| 2 | Item events run side by side. When several stacks moved at once, the temporary replacement of variantdetails.mark_stale could stay for good, and amounts were no longer refreshed, even after a revert | Item list, with Fixes 2, 4 and 5 on: wrong for 2 of 7 stacks after a load, a loot of three stacks and more loads | All amounts right |
| 4 | The cached cargo view was cleared before a change was applied, and a view read during a change was kept | Cargo view, with Fixes 2, 4 and 5 on: wrong for 1 of 4 stacks after the first load, 3 of 7 after the loot | All amounts right |
| 8 | An object without an item ID was reported with null instead of 0. The API refuses such an event and switches the watch off until its service restarts, so no object_added or object_removed follows. An object whose data was dropped before its ball was reported as gone too late | 1,219 of 3,000 random steps differ from the client's own watch | 0 of 3,000 differ |

Restart a client that ran v0.2.2 or earlier before loading v0.2.3: loading it over the old version brings back neither lost refreshes of amounts nor stopped object events.

The new Fix 8 also checks on every step that known objects still have their data. In one run on 3,000 balls, a step took 170.1 ms as shipped, 0.38 ms with v0.2.2 and 0.45 ms with v0.2.3 (1,000 balls: 57.7, 0.15 and 0.18 ms; 100 balls: 7.3, 0.04 and 0.04 ms). The timings of Fix 8 elsewhere in this repository are from v0.2.2 and earlier.

## Correction of Fix 1 after v0.2.3

Up to v0.2.3, Fix 1 called the client's UpdateItem for every changed stack. That had two faults when many stacks changed at once or while the window was refreshing. In a live client with 557 stacks aboard, the picture stopped for 0.96 s when details of many stacks arrived together, most of it in that search.

Tested offline with the client's own inventory window on build 3873431, all 557 stacks changed at once, best of two runs. The v0.2.3 column is UpdateItem per stack.

| View | Time, v0.2.3 | Time, corrected | Stacks shown twice, of 5 changed after the items were sorted anew, v0.2.3 | Corrected |
| --- | --- | --- | --- | --- |
| Icons | 323 ms | 147 ms | 5 | 0 |
| Details | 269 ms | 182 ms | 0 | 0 |
| List | 373 ms | 266 ms | 0 | 0 |

The corrected version also lets the client draw between two stacks. With 30 stacks changed it takes 10 ms instead of 13 in the icon view, but 22 instead of 12 in details and 24 instead of 16 in the list, and with a single stack about 0.3 ms more. After each of 7 changes in each view, every stack's amount, label and data equal those after the client's own full refresh. A selected icon stays selected; with v0.2.3 it did not.

## Ghost Protocol ballpark scan oracle (Fix 8a and Fix 8b)

Run on the client's unmodified client_api.client.events.nearby.NearbyWatch.step and LiveGameContext.ball_item / type_info against a stand-in ballpark (90% asteroids, 10 newly appearing objects and 5 removed objects; 100% identical emitted object_added and object_removed events).

Fix 8a caches static TypeInfo per type_id on LiveGameContext.type_info. Fix 8b additionally diffs ballpark.balls keys incrementally inside NearbyWatch.step and tracks confirmed asteroid/non-interactable ball IDs (never caching None from GetInvItem or GetCrData so late-arriving objects are never suppressed):

| Balls in ballpark | Shipped (native Win) | Fix 8a type_info cache (native Win) | Fix 8b incremental diff (native Win) | Speedup vs shipped |
| --- | --- | --- | --- | --- |
| 100 | 3.25 ms | 0.51 ms | 0.020 ms | 164x (-99.4%) |
| 1,000 | 32.78 ms | 5.26 ms | 0.121 ms | 272x (-99.6%) |
| 3,000 | 102.58 ms | 16.20 ms | 0.364 ms | 282x (-99.6%) |

Wine cross-check for Fix 8a: 3.0 -> 0.5 ms (100 balls), 30.0 -> 4.5 ms (1,000 balls), 89.0 -> 14.0 ms (3,000 balls).

Live Stillness closed-window confirmation (20 s read-only DXGI Present CSV, 479 frames, all UI windows closed):

- 7 of 7 external-client 3 s list_nearby + list_cargo + list_overview + get_beam_state batches lined up with 120.5 to 153.6 ms DXGI stalls within -21 to +40 ms (accounting for 7 of all 10 frames >100 ms in the 20 s window).
- Between those 3 s batches, exact 500 ms clockwork 67 to 72 ms hitches fired back-to-back, matching NearbyWatch.step at ~2,000+ ballpark objects (type_info accounts for 80 to 85% of the step cost and is shared by list_nearby, list_overview, and command_helpers).

## SpringDampedValue NaN / Sentry serialization loop (Fix 9)

Live evidence: a 60 s read-only non-blocking py-spy sampling profile (100 Hz, 3,671 main-thread samples, zero process pauses, all UI windows closed) on live exefile.exe showed 17.5% of the entire main thread inside signals -> logging.exception -> Sentry LoggingIntegration (serialize/_serialize_node alone was 13.8%, plus format_timestamp 1.8% and linecache.updatecache 0.9%) on every frame because AttitudeAxis._on_value_smoothed_changed was receiving NaN from a poisoned SpringDampedValue (value_before = -1.99e9, value = NaN).

Offline verification on the client's unmodified graviton.spring_damped_value.SpringDampedValue with a controlled clock (600 simulated frames):

| Test case | Shipped (600 frames) | With Fix 9 (600 frames) |
| --- | --- | --- |
| Infinite goal, then finite goal 0.2 | Value NaN, never settles, 600 signals (1/frame forever) | Value 0.2, settles cleanly, 133 signals |
| Clock stepped backward just under 1/omega | Huge excursion (~1e9 scale), 203 signals before settling | Backward step skipped, settles cleanly, 161 signals |

Live Stillness A/B proof (via https://github.com/wakamex/ghost-patcher, applying Fixes 1, 4, 6, 8a, 9 from the v0.1.1 overlay in memory on the running 37+ h Stillness client with all UI windows closed and stationary in shade, then cleanly reverting; one consecutive 60 s non-blocking py-spy + 30 s DXGI Present capture before and after):

| Metric (live Stillness, 30 s DXGI + 60 s py-spy) | Before patch | After patch | Change |
| --- | --- | --- | --- |
| Live FPS (DXGI Present) | 17.0 FPS | 24.8 FPS | +45.9% |
| Frame time mean / p50 / p95 (ms) | 58.97 / 48.85 / 100.21 | 40.30 / 35.58 / 64.81 | -31.7% mean |
| Frame time p99 / max (ms) | 161.00 / 298.10 | 81.33 / 156.24 | -49.5% p99 |
| Frames > 50 ms | 238 / 520 (45.8%) | 130 / 760 (17.1%) | -62.7% rate |
| Frames > 100 ms | 27 / 520 (5.2%) | 1 / 760 (0.13%) | -97.5% rate |
| Main-thread SpringDamped py-spy share | 19.13% (559 / 2,922) | 1.05% (25 / 2,376) | -94.5% share |
| Main-thread AttitudeAxis NaN/Sentry share | 14.44% (422 / 2,922) | 0.25% (6 / 2,376) | -98.3% share |

Notes on the live A/B:

- Fix 9's SpringDampedState.update guard alone healed the live poisoned attitude needle; patching AttitudeAxis methods on the class does not reach already-connected widgets because signals.Signal.connect captures plain function objects at connect time.
- Apply completed in 215 ms total (39 ms on the CPython main thread); revert completed in 38.8 ms with active: [] and zero crashes or disconnects.
- Caveat: this is a single consecutive A/B pair (before -> after) on one live session; the exact exception class raised inside needle positioning on NaN was not captured in the sampled frames.

## Native _geo2.pyd Vec3Project refcount leak (Fix 10)

Live memory evidence (read-only VirtualQueryEx, QueryWorkingSetEx, and CPython pymalloc pool-header census on the 37+ h Stillness client, zero process pauses):

- Private committed memory reached 19.07 GiB (15.5 GiB paged out; 3.17 GiB private working set).
- 10.4 GiB (10,401 allocations of exactly 1 MiB) belonged to CPython 3.12 small-object arenas (2,696 arenas were 0% resident in RAM, confirming dead orphans untouched by GC).
- Pool headers held ~312 million live small objects (98% arena utilization, not fragmentation), of which ~300 million were 32-byte blocks: 51% float and 49% int, overwhelmingly equal counts of int 1024, int 700, float 0.0, and float 1.0, 99% with refcount 1.
- Scanning all 18.5 GiB of private memory for pointers to 8 sampled leaked objects found zero referrers, proving native refcount loss.

Root cause and offline verification against the identical build 3869583 _geo2.pyd binary:

- geo2.Vec3Project (same pattern in Vec3ProjectArray and Multiply) reads the 6-element viewport sequence via PySequence_GetItem (which returns new references), converts them with PyLong_AsLong / PyFloat_AsDouble, and never calls Py_DECREF on any of the 6 elements.
- Client callers construct a fresh 6-tuple (vp.x, vp.y, vp.width, vp.height, minZ, maxZ) per projected point. Because 0 is an immortal small integer, x and y do not allocate, while width (1024), height (700), minZ (0.0), and maxZ (1.0) strand 4 orphan 32-byte objects per call.

| Measurement (unmodified _geo2.pyd, 20,000 calls) | As shipped | With Fix 10 (cached viewport tuple, cap 64) |
| --- | --- | --- |
| Refcount delta per viewport element [x, y, w, h, minZ, maxZ] | [0, 0, +1, +1, +1, +1] | [0, 0, 0, 0, 0, 0] (new objects) |
| Leaked 32-byte blocks per call | 4.00 | 0.00 |
| Projected screen coordinates (50 test points) | Reference | Identical |

Live Stillness build 3871971 A/B verification (10 s read-only tracemalloc snapshot diff with Assembly open in the foreground and 3D rendering active, before and after applying Fix 10 alone via https://github.com/wakamex/ghost-patcher, then reverting to active: []):

- Unpatched (10 s): +78 leaked blocks (+2,224 bytes) directly under frontier/callout/client/projection.py <- frontier/creation/client/scene/screen_marks.py:593/608/573 (+44 blocks / +1,408 B at projection.py:33, +17 blocks / +408 B at projection.py:29, +17 blocks / +408 B at projection.py:28).
- With Fix 10 applied alone (10 s): 0 leaked blocks (0 hits for projection.py or screen_marks.py anywhere in the top growing traces).

The proper upstream fix is calling Py_DECREF on all 6 PySequence_GetItem references in _geo2.pyd (Vec3Project, Vec3ProjectArray, Multiply) and on the temporary PyUnicode_FromString name in tp_getattr (0x180012a40) and tp_setattr (0x180012b70).

## Live Stillness baseline context (2026-12-20 and 2026-12-21, build 3869583)

Three read-only observations on live Stillness explain how these client defects interact with overall client frame pacing and server load:

1. Live inventory, industry, and assembly window DXGI Present check (32 stacks, idle, clean 12 s ETW windows without concurrent counter polling): measured directly on live Windows exefile.exe via Microsoft-Windows-DXGI ETW Present events (Id 42), post-window GPU Engine 3D utilization, and process CPU/working set (unfocused windowed client, 37 h session uptime, ship parked at rest in shadow):
   - All windows closed: 22.71 FPS (p50 30.16 ms, p95 86.84 ms, p99 193.91 ms, max 335.99 ms, 42 frames > 60 ms), 326.8% CPU, 14.2% GPU 3D.
   - Inventory open (All Cargo icon/grid view, 32 stacks): 29.10 FPS (p50 27.44 ms, p95 63.54 ms, p99 112.33 ms, max 122.12 ms, 34 frames > 60 ms), 401.6% CPU, 14.4% GPU 3D.
   - Industry / Digital Chemistry open (Schema view): 34.64 FPS (p50 21.63 ms, p95 54.88 ms, p99 111.27 ms, max 208.12 ms, 15 frames > 60 ms), 468.2% CPU, 23.3% GPU 3D.
   - Assembly / Ship Management open (3D preview): 32.72 FPS (p50 21.22 ms, p95 60.60 ms, p99 126.86 ms, max 233.69 ms, 22 frames > 60 ms), 317.3% CPU, 16.1% GPU 3D.
   - Interpretation: simply opening Inventory, Industry, or Assembly at idle does not drop steady-state FPS below the closed-window baseline. Fix 1 targets event-driven frame hitches on stack mutation (54 to 156 ms per tick in Tier 2), not idle steady-state frame rate. Live focused-window FPS during continuous mining stack churn in details view with 100+ stacks remains to be captured.
2. Live client main-thread saturation, worker-thread spin, and 500 ms frame stalls (separate client bottleneck): a read-only 2 s Windows Performance Toolkit (xperf) CPU sample profile (12,355 samples) on the same live exefile.exe process with all UI windows closed showed two larger baseline costs independent of open inventory panels:
   - Main thread saturation: the single main thread was pegged at 99.4% of one CPU core (3,159 samples), with 58.9% in python312.dll (1,862 samples), 12.7% in _trinity_dx12.pyd (400), 5.0% in tbb12.dll (159), 4.7% in kernel (147), and 3.6% in _destiny.pyd (115). DXGI Present timestamps showed clockwork 500 ms frame stalls (60 to 125 ms every 0.50 s) even with all windows closed and no cargo changes.
   - Worker-thread contention and long-session commit: 15 worker threads burned ~330% combined CPU (9,196 samples), of which 87.0% was kernel, tbb12.dll, and ntdll.dll (51.2% kernel, 19.4% tbb12.dll, 16.4% ntdll.dll) versus only 7.7% in _trinity_dx12.pyd. After 37 hours of uptime, private committed bytes stood at 18.7 GB (working set 0.68 to 1.01 GB, flat +0.00 MB/5 s at idle).
3. Live server-side inventory RPC latency (separate server bottleneck): across a full day of live Ghost Protocol logs on Stillness (pre-2026-12-21 update), 50 of 114 loot calls (43.9%) exceeded the client's ~4.35 s wait window and returned pending: true, with verified end-to-end cargo arrival taking up to 20.9 to 24.3 s (bounded by 5 to 6 unchanged intermediate list_cargo polls). Similarly, 29 of 41 move_to_container calls (70.7%) and 28 of 105 stack_all calls (26.7%, p90 5.45 s, max 7.43 s) returned pending: true, and collect_output reached 10.53 s max (p50 2.38 s). While Fix 1 addresses client UI freeze and Fixes 2 and 3 reduce redundant client-to-invbroker RPCs, the 20+ s move delay itself is server-side (the client wreck-looting path already batches moves into a single moniker.MultiAdd RPC).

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
2. Icon view: the A/B timings in this file up to v0.2.3 are of the details view. The icon view is covered in "Correction of Fix 1 after v0.2.3".
3. Pure-move server invariant for Fix 2: confirm server-side that an item change carrying only ixLocationID and/or ixFlag never alters neoType properties or continuous quantity.
4. Synthetic test artifact checked and excluded: invCache.OnItemChange calls logmodule.LogTraceback('invCache processing a ixQuantity change') when const.ixQuantity appears in change. Normal stack-size updates use const.ixStackSize, so that traceback is an intentional legacy deprecation check rather than a mining-tick defect.

## Live Stillness field-arrival collapse breakdown (build 3871971 / Sigils 0.8.3.0)

Two live foreground 3D-on arrivals into a populated asteroid/structure field with six parked shielded ships on build 3871971 (1024 x 700 windowed, raytracing disabled in client settings) isolated the exact native and Python causes of the 60 -> 6-11 FPS collapse and 50+ s post-arrival stutter:

1. 50 s C++ Tracy capture + DXGI Present CSV (6 s collapse vs 6 s calm pre-arrival): frame rate dropped from 60.0 FPS calm to 7.2 FPS (max 528.9 ms inside Tracy; 6.2 FPS and 926.9 ms right after). Main-thread deltas over the 6 s collapse: Python tasklets +2,040 ms (3,653 vs 1,613 ms), synchronous TriGeometryRes::CreateMeshesFromCMFFile inside BlueResMan::Update +417 ms (163 ms worst single frame), first-draw asteroid.fx (189 ms) and structure.fx (175 ms) pipeline submission (~130 ms single submits), and Ballpark::Evolve +352 ms (CalculateIterativeCollisionResponses 218 vs 1 ms). Worker threads also spent ~300 ms per cached resource file in RemoteFileCache VerifyChecksum. Zero raytracing zones appeared (confirming RT was off).
2. 120 s read-only external long-frame capture (DXGI Present + kernel profile + 200 Hz non-blocking py-spy, 4,971 frames, 274 slow frames >= 60 ms, max 1,917.67 ms): 58-60 FPS calm for 70 s -> 10.9 FPS on arrival -> sustained 12.7 to 19.0 FPS for 50 s post-arrival. Python attribution across the 274 slow frames:
   - BuildScheduler._build_worker (compositeasteroid_scheduler.py -> compositeasteroid_noise.py value_noise_triple / fbm3_triple, compositeasteroid_prefix.py _fracture_warp / _shocked_field, compositeasteroid_shape.py shape_field): 7,280 ms total (3,459 ms in slow frames, 196/274 slow frames = 71.5%, 6.56x enrichment), sustaining the 12 to 19 FPS drag for 50+ s after arrival.
   - CoverShell._build_shell (displacement_shield/client/cover_shell.py -> hull_surface.py HullSurface.centres, cover_field.py compose / _Frame.to_model / _nearness, newly added in 0.8.3.0 / build 3871971): 2,266 ms total, with 94.8% (2,147 ms) inside >= 60 ms stalls (71/274 slow frames, 15.52x overall and 18.14x = 100% slow-frame rate on individual sub-stacks).
   - _HullFiller._run (decor_space_object.py -> _add_hull): 2,745 ms total (1,000 ms in slow frames, 91/274 slow frames, 5.05x).
   - SceneManager._UpdateActiveCamera / Michelle.TickBallparkIfDue (Park.StoreState, Park.SynchroniseToSimulationTime): 5,268 ms in slow frames (225/274 slow frames).
   - SpaceMgr.DoBallsAdded_ (SpaceObjectFactoryWrapper.BuildFromDNA): 897 ms (34/34 = 100% in slow frames, 18.14x).
   - BracketFilter._notify_tasklet: 355 ms (23/23 = 100% in slow frames, 18.14x).
   - NearbyWatch.step (Fix 8b target, balls_by_distance -> IterBallIdsByDistance -> GetBall): 551.6 ms in slow frames (9.52x to 11.34x enrichment).

## Checked and ruled out

- CPython gc.freeze() at startup: already shipped live in build 3869583 via frontier/gc_freeze/client/service.py (GcFreezeService); 20 s read-only live gc.callbacks probes measured 540,494 to 556,247 frozen objects, 4 to 5 collections totaling 2.0 to 2.3 ms (max 1.2 ms), and 0 gen2 pauses (both unfocused and with 3D rendering active in the foreground).
- 15 ms per-creation cache on LiveGameContext.modules(): tested live in a 60 s non-blocking py-spy A/B and dropped for no measured gain (modules() 3.11% -> 3.92%, get_live_state 1.73% -> 1.07% within small-sample noise; 81.5% comes from periodic HealthWatch.step ~500 ms+ apart and all of modules() is ~3% of Python samples).
- 30 Hz fuel poll (FuelTank.update / FuelSvc._poll_loop): measured across a 210 s (12,665-frame) foreground 3D-on parked capture plus the 7,372-frame cargo-churn A-B-A-B; uses ~1.1% of steady-state wall time and is not over-represented in slow frames above uniform duration scaling (0/3 >= 60 ms parked frames, 2.47x in ~2.5x longer parked p99 frames, 3.60x in ~6x longer churn frames), so dropped as a stall-fix target.
