# ghost-bug

Client-side Python fix proposals, live Stillness A/B verifications, and profiling reports for Cycle 8 performance bottlenecks in EVE Frontier (verified on Stillness builds 3869583, 3871971 / 0.8.3.0, 3873431 / 0.8.3.1, and 3876833).

This repository ships no patcher, binary, or game files. It provides standalone replacement functions, unit tests, and offline verification results so EVE Frontier engineers can apply the fixes directly in their codebase. Live in-memory A/B verification used our separate Fenris-only QA loader at https://github.com/wakamex/ghost-patcher (do not run on live servers unless you work for Fenris; modifying a running client violates the EULA).

v0.2.4 corrects Fix 1. Its runtime version up to v0.2.3 could stop the picture when many stacks changed at once and show a stack twice in the icon view; see "Correction of Fix 1 in v0.2.4" in TESTING.md.

v0.2.3 corrects Fixes 2, 4 and 8. Their runtime versions up to v0.2.2 could show wrong stack amounts and stop object_added and object_removed events until the client was restarted; see "Corrections in v0.2.3" in TESTING.md.

## Impact across all nine fixes

Each fix below was measured independently against unmodified EVE Frontier builds 3869583 and 3871971 (offline runtime overlays without modifying installed files, plus live Stillness A/B and A-B-A-B verifications on Fixes 1, 2, 4, 6, 8, 9, and 10, and full 9-fix live apply/revert certification on build 3871971). Eight fixes affect all players; Fix 8 affects clients with Ghost Protocol (external programs) enabled.

| Fix | Trigger | What changes for the player | Measured gain |
| --- | --- | --- | --- |
| 1. In-place row update | Stack change with Inventory open | Removes 0.1 to 0.2 s UI freeze (~5 to 10 dropped 60 Hz frames) per tick | 189 -> 16.9 ms at 300 stacks (DX11 4K) |
| 2. Skip pure-move refetch | Moving a stack between containers | Stops pure moves from firing variant RPCs and Fix 1/6 rebuilds | -100% pure-move refetches |
| 3. Cache variant densities | Network-inventory reload | Stops re-fetching immutable material densities every reload | -90% RPCs on repeat reloads |
| 4. Share cargo view scan | Item change on multi-container ship | Cuts 5 duplicate full-ship container scans down to 1 | -77% scan time at 30 containers; live A-B-A-B: cargo-view slow frames 2 -> 0 -> 3 -> 0 |
| 5. Parallel container open | Cold Inventory open on multi-container ship | Collapses 4N + 3 serial server calls into ~7 round trips | 12.53 -> 0.73 s at 30 containers (17.2x) |
| 6. Keep material descriptions | Stack change with Digital Chemistry open | Stops re-evaluating every stack's traits across all 263 recipes | 545 -> 87 ms offline (-84%); live 3871971 A-B-A-B (116 stacks): p99 163.5 -> 83.4 -> 91.9 -> 61.0 ms (-43%), rangecheck -61% |
| 8. Incremental NearbyWatch + TypeInfo cache (Ghost Protocol) | Every 0.5 s NearbyWatch / list_nearby scan | Diffs ballpark.balls IDs instead of IterBallIdsByDistance + 6 evetypes lookups per asteroid | 102.6 -> 0.36 ms at 3,000 balls (282x, native Windows, v0.2.2; v0.2.3 takes 0.45 instead of 0.38 ms in a direct comparison); 9.5x-11.3x enriched on live field arrival |
| 9. Guard NaN / backward-dt springs | Poisoned HUD SpringDampedValue (e.g. AttitudeAxis) | Stops permanent per-frame exception + Sentry serialization loop | Live Stillness: 17.0 -> 24.8 FPS (+46%), p99 161 -> 81 ms, >100 ms stalls 27 -> 1 |
| 10. Release leaked _geo2.pyd refs (Vec3Project + 4 siblings) | Projected 3D HUD/callout/camera points (every frame) | Eliminates 10+ GiB / 300 M-object native refcount memory leak | 4.00 -> 0.00 blocks/call offline; live 3871971 Assembly A/B: +78 leaked blocks/10 s -> 0 |

Additional build 3871971 (Sigils 0.8.3.0) live profiling findings documented in TESTING.md (not yet patched here):
- Field-arrival 60 -> 6-11 FPS collapse and 50+ s stutter (even with raytracing off): 7.28 s of pure-Python 3D value noise on the main thread in compositeasteroid_scheduler.py / compositeasteroid_noise.py (BuildScheduler._build_worker, 196/274 slow frames), 2.27 s in the new 0.8.3.0 displacement_shield/client/cover_shell.py (CoverShell._build_shell -> HullSurface.centres / compose / _nearness, 94.8% in >= 60 ms stalls), 2.75 s in decor_space_object.py (_HullFiller._run), 897 ms in SpaceMgr.DoBallsAdded_ (BuildFromDNA), plus native main-thread TriGeometryRes::CreateMeshesFromCMFFile (+417 ms, 163 ms max frame), first-draw asteroid.fx/structure.fx pipeline submission (+364 ms), and Ballpark::Evolve collision responses (+352 ms).
- Native telemetry use-after-free crash in _scheduler.pyd!Tasklet_dealloc + blue.pyd Tracy tp_free hook (0x1801cb5b0), and a 3-string PyUnicode refcount leak in blue.pyd (0x180270390).
- Separate server/engine issues not covered by these fixes: live server-side inventory queue lag (20 to 24+ s loot/move delays) and Intel oneTBB worker-thread idle spin (~330% CPU across 15 worker threads). See TESTING.md for full details, and https://ghost.waka.mx/reference/bugs/ for the broader list of live-verified Ghost Protocol API bugs and workarounds.

## Measured details

### Frame time while Inventory is open (Fix 1 alone, DX11 4K at 60 Hz)

Measured on Windows (NVIDIA GeForce RTX 3080, 3840 x 2160, 60 Hz vsync = 16.7 ms frame budget) using the client's own DirectX 11 renderer offline in details view. Steady-state FPS with Inventory open and no stack changes stays at 60.0 FPS (16.7 ms); the lag is the frame freeze on each stack-change tick:

| Workload | Shipped | With Fix 1 | Dropped 60 Hz frames |
| --- | --- | --- | --- |
| Idle open (50 or 300 stacks, no ticks) | 16.7 ms (60 FPS) | 16.7 ms (60 FPS) | 0 -> 0 |
| Stack-change tick, 50 stacks open | 106.0 ms mean | 16.4 ms p50 (22.1 mean*) | ~5 -> 0 |
| Stack-change tick, 300 stacks open | 189.1 ms mean | 16.9 ms mean (18.7 max) | ~10 -> 0 |

*One 128.9 ms outlier at 50 stacks came from the offline harness lazily starting the log service on the first call; N = 300 had zero outliers across 20 ticks.

### Cold inventory open time on multi-container ships (Fix 5 alone, 100 ms RTT)

Measured with the unmodified client inventory stack against a tasklet-overlapping fake server (100 ms per server round trip, 8 stacks per container). Cold open (first open, session change, or after cache invalidation) makes 4N + 3 sequential server calls as shipped:

| Containers | Shipped | With Fix 5 | Speedup |
| --- | --- | --- | --- |
| 2 | 1.12 s | 0.71 s | 1.6x |
| 10 | 4.37 s | 0.71 s | 6.1x |
| 20 | 8.43 s | 0.72 s | 11.7x |
| 30 | 12.53 s | 0.73 s | 17.2x |

### Avoidable RPCs and duplicate scans (Fixes 2, 3, and 4, each tested independently)

| Fix | What it counts | Shipped | Fixed | Reduction |
| --- | --- | --- | --- | --- |
| Fix 2 | Variant refetches (20 moves + 10 qty changes) | 30 calls | 10 calls | -100% on pure moves |
| Fix 3 | Density RPCs (10 reloads of same 12 types) | 10 calls | 1 call | -90% |
| Fix 4 | Full-ship cargo scans per change (30 containers) | 5 scans (~35 ms Wine) | 1 scan (~8 ms Wine) | -77% scan time |

### Digital Chemistry recipe availability recalc (Fix 6 alone, 263 real recipes)

Measured against the client's 263 recipes and catalogs (132 neoType input materials) after one stack quantity change, with identical availability across all 263 recipes. Native Windows ran at low priority alongside the live client (contended); Wine cross-check is included alongside:

| Distinct stacks | Shipped (native / Wine) | With Fix 6 (native / Wine) | Reduction |
| --- | --- | --- | --- |
| 36 | 60.3 ms / 43.6 ms | 10.7 ms / 8.1 ms | 5.6x (-82%) |
| 150 | 255.0 ms / 180.7 ms | 43.9 ms / 27.1 ms | 5.8x (-83%) |
| 300 | 545.2 ms / 379.7 ms | 87.4 ms / 64.0 ms | 6.2x (-84%) |

### Ghost Protocol ballpark scan (Fix 8 alone, native Windows)

Measured natively on Windows against the client's real NearbyWatch.step and LiveGameContext.ball_item / type_info on a stand-in ballpark (90% asteroids; identical emitted events across 10 additions and 5 removals):

| Balls in ballpark | Shipped (native) | TypeInfo cache only (8a) | Incremental ball-ID diff + cache (8b) | Speedup vs shipped |
| --- | --- | --- | --- | --- |
| 100 | 3.25 ms | 0.51 ms | 0.020 ms | 164x (-99.4%) |
| 1,000 | 32.78 ms | 5.26 ms | 0.121 ms | 272x (-99.6%) |
| 3,000 | 102.58 ms | 16.20 ms | 0.364 ms | 282x (-99.6%) |

Live py-spy on Stillness confirmed why the incremental diff matters: caching type_info alone cut type_info from 0.48% to 0.21% while total NearbyWatch remained ~5.5% to 6.4% because IterBallIdsByDistance, GetBall, GetCrData, and ball_item still ran on all 2,000+ balls every 0.5 s. Diffing ballpark.balls keys and caching confirmed asteroid/non-interactable ball IDs skips all of those calls on steady ticks and computes distances only for newly added objects.

### Live Stillness client A/B verification (Fixes 1, 4, 6, 8, and 9 applied live in memory)

Measured as one consecutive A/B pair on a live 37+ hour Stillness session (windows closed, ship stationary in shade; one 60 s non-blocking py-spy at 100 Hz and one 30 s DXGI Present capture before vs after applying the revertable runtime overlay in memory via https://github.com/wakamex/ghost-patcher, then cleanly reverted):

| Metric | Before overlay | After overlay | Change |
| --- | --- | --- | --- |
| Live FPS (30 s DXGI Present) | 17.0 FPS | 24.8 FPS | +45.9% |
| Frame time mean / p50 | 58.97 / 48.85 ms | 40.30 / 35.58 ms | -31.7% / -27.2% |
| Frame time p95 / p99 | 100.21 / 161.00 ms | 64.81 / 81.33 ms | -35.3% / -49.5% |
| Max frame stall | 298.10 ms | 156.24 ms | -47.6% |
| Frames > 50 ms / > 100 ms | 238/520 (45.8%) / 27 (5.2%) | 130/760 (17.1%) / 1 (0.13%) | -62.7% / -97.5% rate |
| SpringDamped CPU (py-spy) | 19.13% (559/2,922) | 1.05% (25/2,376) | -94.5% |
| AttitudeAxis NaN / Sentry (py-spy) | 14.44% (422/2,922) | 0.25% (6/2,376) | -98.3% |

Fix 9's SpringDampedState guard alone healed the already-poisoned AttitudeAxis NaN spring on the next frame (since signals.Signal captures handler functions at connect time, patching SpringDampedState.update is what reaches existing widgets), removing Sentry breadcrumb serialization (_serialize_node, format_timestamp) from the top functions, lifting live FPS by +46%, and cutting >100 ms stalls from 27 to 1. On Fix 8a (type_info cache alone), live type_info samples fell from 0.48% to 0.21%, while total NearbyWatch remained ~5.5% to 6.4% because Park.IterBallIdsByDistance, Park.GetBall, and ball_item dominate the remaining ballpark walk (addressed by the Fix 8b incremental ball-ID diff above).

## Applying the fixes upstream

The standalone reference implementations live in patches/inventory_fixes.py. Each change is small and local.

### Fix 1: Update changed rows in place in _InvContBase.OnVariantDetailsChanged

Where: eve/client/script/ui/shared/container.py, method _InvContBase.OnVariantDetailsChanged.

Current behavior: when variantdetails finishes fetching updated neoType properties or continuous quantities and broadcasts OnVariantDetailsChanged(itemIDs), any open inventory container showing at least one matching itemID calls self.Refresh(), which triggers ChangeViewMode -> _ChangeViewMode -> RefreshView and tears down and rebuilds every row in the container.

Change: go once over the shown rows (in the icon view, over each row's internalNodes), and give every node whose itemID is in set(itemIDs) the new data from self.GetItemData(rec), then reload its panel if it has one. Call blue.pyos.BeNice() between two nodes, and keep self.Refresh() as a fallback if an exception occurs. While self.refreshingView is set, set self.reRefreshView instead, so RefreshView repeats itself.

Do not call self.UpdateItem(rec) per record, as this fix did up to v0.2.3. It searches the whole hold for each record, and in the icon view it can show a stack twice when the items were sorted another way since the icons were made. The runtime version therefore also replaces UpdateItem. See [TESTING.md](TESTING.md), section "Correction of Fix 1 in v0.2.4".

Important upstream integration notes from testing:

- Off-screen cached row labels: rows below the viewport have no panel and keep a cached entry.label until scrolled into view. To keep text filtering and sorting right for them, also set entry.label = item_columns.GetItemLabel(rec, entry, 0).
- Icon view labels: item_columns.GetItemLabel returns a cached node.label in the icon view, so clear it with the new data.
- Related crafting listener: frontier/digitalchemistry/client/controller.py (RecipePageController.OnVariantDetailsChanged) also clears self._candidates and re-runs _items_changed on every OnVariantDetailsChanged event. That listener was not patched here, but is worth reviewing alongside Fix 1.

### Fix 2: Do not mark neoType variant details stale on pure location or flag moves

Where: eve/client/script/environment/invCache.py, method invCache.OnItemChange.

Current behavior: OnItemChange calls variantdetails.mark_stale(item.itemID) unconditionally for every neoType item change, including pure moves where change contains only ixLocationID and/or ixFlag. Every non-coalesced move burst triggers a follow-up GetVariantDetails RPC to invbroker and broadcasts OnVariantDetailsChanged to every open window even though neither material properties nor continuous quantity changed.

Change: guard the variantdetails.mark_stale(item.itemID) call so it is skipped when change is non-empty and every key in change is in {const.ixLocationID, const.ixFlag}. Any change touching stacksize, quantity, owner, or merges continues to mark stale and refetch normally. Decide this per item inside OnItemChange: item events run side by side, so replacing mark_stale while one is handled also drops the refreshes of others.

Upstream verification required before shipping: confirm on the server that a pure location/flag move (without merge or split) can never alter a neoType stack's variant properties or continuous quantity.

### Fix 3: Memoize immutable variant densities in network_inventory._variant_densities

Where: frontier/inventory/client/network_inventory.py, function _variant_densities.

Current behavior: every network-inventory load or chain balance notice calls _variant_densities(variant_ids), which calls RemoteSvc('invbroker').GetLoadedVariantDetails in chunks for every variant_id without checking any local cache.

Change: keep a bounded or module-level dict mapping variant_id -> density (or share the cache with variantdetails), request only unseen variant_ids from invbroker, store fetched densities, and return the merged mapping for the requested variant_ids.

### Fix 4: Cache creation_cargo_view across listeners between inventory changes

Where: frontier/creation/client/containers/cargo.py, function creation_cargo_view (and callers that import it directly, such as frontier/inventory/client/creation_cargo_picker.py).

Current behavior: after a single item change on a multi-container ship, the location picker, capacity gauge, fuel display (twice), and take-cargo HUD each call creation_cargo_view(creation) independently, re-listing every container and re-summing every stack's volume (5 full scans, ~35 ms at 30 containers under Wine).

Change: cache `(containers, items)` per `(creation.item_id, sorted module keys)`, return shallow copies or frozen tuples so callers cannot mutate shared state, and clear the cache right after each change is applied: invCacheContainer._ProcessItemChange, variantdetails.put_many, and invCache.OnCapacityChange, InvalidateLocationCache and InvalidateCache. A scan can wait for the server, so do not keep a view that was read across a change.

### Fix 5: Prefetch uncached ship containers in parallel on inventory open

Where: frontier/creation/client/containers/cargo.py, before the loops in creation_cargo_items and creation_cargo_view (about 15 lines).

Current behavior: on first inventory open, after a session change, or after InvalidateCache (such as a location change), each container module triggers GetInventoryFromId, List (cargo), GetSelfInvItem (from the first GetCapacity), and GetVariantDetails one after another (4N + 3 serial RPCs: 123 calls / 12.53 s at 30 containers with a 100 ms RTT).

Change: find containers not yet in invCache and prefetch them concurrently with uthread.parallel (optionally capped around 8 concurrent fetches if burst rate matters). Fetch GetInventoryFromId + List on the item-list path, and include GetSelfInvItem only on the capacity/view path so the item-list path incurs zero extra RPCs after invalidation. Catch per-container errors during prefetch so the existing sequential path still raises the original error while healthy containers remain cached.

### Fix 6: Evict only changed stacks from RecipePageController._candidates

Where: frontier/digitalchemistry/client/controller.py, methods RecipePageController.OnItemChanged and RecipePageController.OnVariantDetailsChanged.

Current behavior: both handlers clear self._candidates (every reachable stack's cached material description). The recipe page then runs get_available_quantities across all 263 recipes, re-describing every stack via utility.describe -> compute_matching_traits against catalog bounds even when only 1 stack moved or changed (545 ms native / 380 ms Wine at 300 stacks; and twice per quantity change whenever the mark_stale refetch returns after the 0.2 s debounce).

Change: keep self._candidates across changes and evict only item.itemID on OnItemChanged and each ID in item_ids on OnVariantDetailsChanged (clearing all only when item_ids is None). Remaining follow-up after Fix 6: slot_quantities across all 263 recipes still accounts for ~79 ms at 300 stacks natively (~0.26 ms/stack/change). Filtering by changed stack type only skips roughly half of recipes (139 of 263 have an open input slot or match the type, cutting Wine remainder 54.0 -> 34.7 ms at 300 stacks), so a larger cut would need incremental per-recipe totals or computing only visible entries.

### Fix 8: Incremental NearbyWatch ball-ID diff and static TypeInfo cache (Ghost Protocol)

Where: client_api/client/game_context.py (LiveGameContext.type_info) and client_api/client/events/nearby.py (NearbyWatch.step).

Current behavior: NearbyWatch.step runs every 0.5 s over every ball in the ballpark via balls_by_distance(float('inf')), executing Park.IterBallIdsByDistance, Park.GetBall, GetCrData, ball_item, and type_info (six evetypes lookups including localized names) on all 2,000 to 3,000 balls before discarding asteroids and already-known objects (102.6 ms at 3,000 balls natively).

Change: cache static TypeInfo per type_id for the session, and diff ballpark.balls keys directly in NearbyWatch.step while caching confirmed asteroid/non-interactable ball IDs (pruned on leave; never caching None GetInvItem/GetCrData so late arrivals stay intact), computing DistanceBetween only for newly added objects (102.6 -> 0.36 ms at 3,000 balls, 282x faster, in v0.2.2). Report a known object as gone as soon as the client drops its data, and send 0 for a missing item ID or owner ID, because the API refuses null. With both, the events are the same as from the client's own watch through 3,000 random steps.

### Fix 9: Guard non-finite values and backward dt in graviton.spring_damped_value.SpringDampedState

Where: graviton/spring_damped_value.py, class SpringDampedState (update and goal setter).

Current behavior: SpringDampedState.update checks only is_almost_zero(dt.total_seconds()) (not dt <= 0), while spring_step_float divides by (1 + omega * dt)**2, allowing huge excursions if simulation time steps backward near -1/omega. Worse, if a non-finite goal or step ever sets _value = NaN, both is_close(NaN, goal) and is_close(NaN, value_before) return False forever. On a live 37+ hour Stillness client, AttitudeAxis._on_value_smoothed_changed raised on every single frame forever, causing signals to call logging.exception and Sentry's logging integration to serialize ~100 breadcrumbs per frame (14.4% to 17.5% of total main-thread CPU) even though monolithsentry throttled the upload.

Change: refuse non-finite goals, restart/skip updates when dt <= 0, and if a step produces a non-finite value or speed, snap _value = _goal, _speed = zero, and stop the spring. Logging repeating signal exceptions once instead of every frame is also worth adding in signals.

### Fix 10: Release leaked CPython references in _geo2.pyd (geo2.Vec3Project and 4 sibling functions)

Where: native extension _geo2.pyd (16 leaked references across 5 functions: geo2.Vec3Project at 0x180008c90, Vec3ProjectArray, Multiply, plus a geo2 type's C-string tp_getattr at 0x180012a40 and tp_setattr at 0x180012b70).

Current behavior: Vec3Project reads the six elements of its viewport sequence (x, y, width, height, minZ, maxZ) using PySequence_GetItem, which returns a new reference, converts them with PyLong_AsLong and PyFloat_AsDouble, and never calls Py_DECREF on any of the six objects. Because Python callers build a fresh viewport tuple per projected point (for example a 1024 x 700 viewport with 0.0 and 1.0), every call permanently leaks 4 freshly allocated 32-byte objects (width, height, minZ, maxZ; x=0 and y=0 are immortal small ints) at refcount 1 with zero pointers anywhere in process memory. On a live 37+ hour Stillness session this accumulated 10.4 GiB across 10,401 CPython arenas (~300 million leaked 32-byte int/float orphans). Offline verification against the shipped _geo2.pyd confirms per-element refcount delta [0, 0, +1, +1, +1, +1] and exactly 4.00 leaked blocks per call over 20,000 calls. Separately, tp_getattr (0x180012a40) and tp_setattr (0x180012b70) wrap the C-string attribute name in PyUnicode_FromString and never release it on any return path (single-character .x/.y/.z/.w names are immortal singletons in CPython 3.12, while multi-character swizzles like .xyz or method names leak ~56 bytes each).

Change (upstream C++): call Py_DECREF on each object returned by PySequence_GetItem (or read borrowed items via PySequence_Fast_ITEMS) in Vec3Project, Vec3ProjectArray, and Multiply, and Py_DECREF the temporary PyUnicode_FromString name before every return in tp_getattr (0x180012a40) and tp_setattr (0x180012b70).

Runtime workaround (patches/inventory_fixes.py and runtime/apply_fixes.py): wrap geo2.Vec3Project to pass one cached 6-tuple per distinct viewport (capped at 64 entries) so extra references accumulate harmlessly on the cached objects instead of stranding new heap objects (0.00 leaked blocks per call, identical output across 50 projected points).

## Repository contents

- patches/inventory_fixes.py: standalone reference implementations for Fixes 1 to 6 and 8 to 10, including off-screen label refresh (Fix 1), mutation-safe list copies (Fix 4), bounded parallel container prefetch (Fix 5), targeted Digital Chemistry description eviction (Fix 6), incremental NearbyWatch diff + static TypeInfo memoization (Fix 8), SpringDampedState numeric/NaN guards (Fix 9), and CachedViewportProject workaround (Fix 10).
- tests/test_inventory_fixes.py: synthetic standard-library unittest suite covering all reference helpers, fallback paths, cache invalidation, partial failures, concurrency batching, and NaN/backward-dt spring guards.
- TESTING.md: full verification tables across Tier 1 (call counts), Tier 2 (native Windows headless UI timing), Tier 3 (DX11 4K GPU-rendered 60 Hz frame times), multi-container cargo oracle (Fixes 4 and 5), Digital Chemistry oracle (Fix 6), Ghost Protocol NearbyWatch oracle (Fix 8), SpringDampedValue NaN oracle + live py-spy profile (Fix 9), _geo2.pyd refcount verification (Fix 10), and live Stillness DXGI/xperf context.

## Running local tests

Requires Python 3.10 or newer (tested on Python 3.12) with no external dependencies:

```sh
python3 -m unittest discover -s tests -v
```

## License

MIT License. See LICENSE.
