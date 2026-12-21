# Testing Methodology and Verification Results

This document records how the ten client fixes in patches/inventory_fixes.py and runtime/apply_fixes.py were tested against EVE Frontier build 3869583, the exact numbers measured at each tier, what was real versus stubbed, and every caveat found during verification.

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

Once container caches are warm, each item change still causes four separate listeners to rescan every container on the ship and re-sum all stack volumes (scaling roughly 1.15 ms per container per change under Wine). Caching creation_cargo_view per (creation.item_id, module set) and invalidating on OnItemChange, OnItemsChanged, OnCapacityChange, and OnSessionChanged eliminates the duplicate scans with identical picker fills:

| Listener (N = 30 containers, 8 stacks each) | As shipped (Wine) | With Fix 4 (Wine) |
| --- | --- | --- |
| Location picker | 7.10 ms (1 scan, 240 volume reads) | 6.97 ms (1 scan, 240 volume reads) |
| Capacity gauge | 6.35 ms (1 scan, 240 volume reads) | 0.01 ms (0 scans, reuses picker scan) |
| Fuel display (two scans) | 13.53 ms (2 scans, 480 volume reads) | 0.00 ms (0 scans) |
| Take-cargo HUD | 7.83 ms (1 scan, 240 volume reads) | 1.22 ms (0 cargo-view scans; item list uncached) |
| Combined per change | ~34.8 ms (5 scans) | ~8.2 ms (1 scan, -76.5%) |

Note: Fix 4 must return shallow copies or frozen tuples of `(containers, items)` so no consumer can mutate a shared cached list. Eight additional modules also walk creation_cargo_view, creation_cargo_items, or ShipCargo.GetCapacity (including frontier.digitalchemistry.client.controller, which listens to OnVariantDetailsChanged); any that go through creation_cargo_view benefit automatically.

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

## CPython 3.12 gen2 GC verification (Fix 7, retired)

Retired after live verification on Stillness (2026-12-21):

- Live 20-second read-only gc.callbacks probe (no GC settings changed): 540,494 frozen objects already present at runtime, thresholds (700, 10, 10), counts (43, 11, 9); only 5 gen0 collections totaling 2.3 ms (median 0.43 ms, max 0.7 ms), 0 gen1 collections, 0 gen2 collections, and 0 collections over 10 ms.
- Code inspection confirmed build 3869583 already ships frontier/gc_freeze/client/service.py (GcFreezeService, which imports gc as _gc, freezes after gen2 collections, and refreezes on charid/solarsystemid session changes). Earlier offline calibration (0.31 M tracked objects, 93 ms gen2 pause) did not boot GcFreezeService. Fix 7 is therefore retired as already shipped.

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

Live Stillness A/B proof (via ghost-patcher v0.1.1, Fixes 1, 4, 6, 8a, 9 applied in-memory on the running 37+ h Stillness client with all UI windows closed and stationary in shade, then cleanly reverted; one consecutive 60 s non-blocking py-spy + 30 s DXGI Present capture before and after):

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

Caveat: Fix 10 is confirmed offline against the exact shipped _geo2.pyd binary. Live runtime confirmation during a crowded viewport-projection burst has not yet been captured (a 10 s tracemalloc diff probe in empty open space showed zero Vec3Project calls, consistent with the leak firing only when projecting callouts/overlays/SceneContainer viewports). The proper upstream fix is calling Py_DECREF on all 6 PySequence_GetItem references in _geo2.pyd.

## Ghost Protocol LiveGameContext.modules frame cache (Fix 11)

Live Tracy Python-zone profiling (5 s, Inventory open, parked) measured LiveGameContext.modules() at 32 ms per call across 13 calls in 5 s, with 224 of 227 ms inside ModuleActionProvider.get_live_state (loaded charge, active effect, reload, online state, timer, cooldown), invoked from roughly 20 command and watcher call sites.

Offline verification (9/9 unit checks against the client's LiveGameContext.modules and _issue):

- Reuses one computation inside the 15 ms TTL window for the same active creation.
- Returns equal, independent list copies so caller mutations never leak into the cache.
- Recomputes after TTL expiry, on active-creation change, or immediately after LiveGameContext._issue (preserving _issue as a staticmethod).
- Undo restores both LiveGameContext.modules and LiveGameContext._issue cleanly.

Live 60 s non-blocking py-spy before/after confirmation on Stillness is queued behind pilot approval.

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
2. Icon view UpdateItem TypeError: in icon/grid view, the shipped _InvContBase.UpdateItem branch raised a TypeError iterating rowNode.internalNodes, causing the overlay's exception handler to fall back to self.Refresh(). Inspecting and fixing that loop in icon view would extend the speedup from details/list view to icon/grid view as well.
3. Pure-move server invariant for Fix 2: confirm server-side that an item change carrying only ixLocationID and/or ixFlag never alters neoType properties or continuous quantity.
4. Synthetic test artifact checked and excluded: invCache.OnItemChange calls logmodule.LogTraceback('invCache processing a ixQuantity change') when const.ixQuantity appears in change. Normal stack-size updates use const.ixStackSize, so that traceback is an intentional legacy deprecation check rather than a mining-tick defect.
