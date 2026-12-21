# ghost-bug

Client-side Python fix proposals and benchmarks for Cycle 8 inventory lag in EVE Frontier (Stillness build 3869583).

This repository ships no patcher, binary, or game files. It provides standalone replacement functions, unit tests, and offline verification results so EVE Frontier engineers can apply the fixes directly in their codebase.

## Impact across all six fixes

Each fix below was measured independently against unmodified EVE Frontier build 3869583 (using offline runtime overlays without modifying installed files).

| Fix | Trigger | What changes for the player | Measured gain |
| --- | --- | --- | --- |
| 1. In-place row update | Stack change with Inventory open | Removes 0.1 to 0.2 s UI freeze (~5 to 10 dropped 60 Hz frames) per tick | 189 -> 16.9 ms at 300 stacks (DX11 4K) |
| 2. Skip pure-move refetch | Moving a stack between containers | Stops pure moves from firing variant RPCs and Fix 1/6 rebuilds | -100% pure-move refetches |
| 3. Cache variant densities | Network-inventory reload | Stops re-fetching immutable material densities every reload | -90% RPCs on repeat reloads |
| 4. Share cargo view scan | Item change on multi-container ship | Cuts 5 duplicate full-ship container scans down to 1 | -77% scan time at 30 containers |
| 5. Parallel container open | Cold Inventory open on multi-container ship | Collapses 4N + 3 serial server calls into ~7 round trips | 12.53 -> 0.73 s at 30 containers (17.2x) |
| 6. Keep material descriptions | Stack change with Digital Chemistry open | Stops re-evaluating every stack's traits across all 263 recipes | 545 -> 87 ms native / 380 -> 64 ms Wine (-84%) |

Not covered by these six fixes: live server-side inventory queue lag (20 to 24+ s loot/move delays measured on Stillness) and separate long-session baseline client CPU saturation (main-thread Python/GC and TBB worker-thread spin even with all windows closed). See TESTING.md for full details.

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

## Applying the fixes upstream

The standalone reference implementations live in patches/inventory_fixes.py. Each change is small and local.

### Fix 1: Update changed rows in place in _InvContBase.OnVariantDetailsChanged

Where: eve/client/script/ui/shared/container.py, method _InvContBase.OnVariantDetailsChanged.

Current behavior: when variantdetails finishes fetching updated neoType properties or continuous quantities and broadcasts OnVariantDetailsChanged(itemIDs), any open inventory container showing at least one matching itemID calls self.Refresh(), which triggers ChangeViewMode -> _ChangeViewMode -> RefreshView and tears down and rebuilds every row in the container.

Change: filter self.items to the records whose itemID is in set(itemIDs) and call the container's existing self.UpdateItem(rec) method on only those records, keeping self.Refresh() as a fallback if an exception occurs.

Important upstream integration notes from testing:

- Off-screen cached row labels: in details view, UpdateItem updates visible row panels immediately, while scroll entries below the viewport keep a stale cached entry.label until scrolled into view (at which point the panel recomputes the label on load). To keep text filtering and sorting consistent for off-screen rows, also refresh entry.label inside UpdateItem (for example entry.label = item_columns.GetItemLabel(rec, entry, 0)) or verify the sort/filter paths.
- Icon view latent TypeError: in icon/grid view, the client's shipped UpdateItem branch raised a TypeError while iterating rowNode.internalNodes during testing. Keep the try/except fallback to self.Refresh() until that icon-view branch is fixed, or scope the in-place fast path to details/list view first.
- Related crafting listener: frontier/digitalchemistry/client/controller.py (RecipePageController.OnVariantDetailsChanged) also clears self._candidates and re-runs _items_changed on every OnVariantDetailsChanged event. That listener was not patched here, but is worth reviewing alongside Fix 1.

### Fix 2: Do not mark neoType variant details stale on pure location or flag moves

Where: eve/client/script/environment/invCache.py, method invCache.OnItemChange.

Current behavior: OnItemChange calls variantdetails.mark_stale(item.itemID) unconditionally for every neoType item change, including pure moves where change contains only ixLocationID and/or ixFlag. Every non-coalesced move burst triggers a follow-up GetVariantDetails RPC to invbroker and broadcasts OnVariantDetailsChanged to every open window even though neither material properties nor continuous quantity changed.

Change: guard the variantdetails.mark_stale(item.itemID) call so it is skipped when change is non-empty and every key in change is in {const.ixLocationID, const.ixFlag}. Any change touching stacksize, quantity, owner, or merges continues to mark stale and refetch normally.

Upstream verification required before shipping: confirm on the server that a pure location/flag move (without merge or split) can never alter a neoType stack's variant properties or continuous quantity.

### Fix 3: Memoize immutable variant densities in network_inventory._variant_densities

Where: frontier/inventory/client/network_inventory.py, function _variant_densities.

Current behavior: every network-inventory load or chain balance notice calls _variant_densities(variant_ids), which calls RemoteSvc('invbroker').GetLoadedVariantDetails in chunks for every variant_id without checking any local cache.

Change: keep a bounded or module-level dict mapping variant_id -> density (or share the cache with variantdetails), request only unseen variant_ids from invbroker, store fetched densities, and return the merged mapping for the requested variant_ids.

### Fix 4: Cache creation_cargo_view across listeners between inventory changes

Where: frontier/creation/client/containers/cargo.py, function creation_cargo_view (and callers that import it directly, such as frontier/inventory/client/creation_cargo_picker.py).

Current behavior: after a single item change on a multi-container ship, the location picker, capacity gauge, fuel display (twice), and take-cargo HUD each call creation_cargo_view(creation) independently, re-listing every container and re-summing every stack's volume (5 full scans, ~35 ms at 30 containers under Wine).

Change: cache `(containers, items)` per `(creation.item_id, sorted module keys)`, return shallow copies or frozen tuples so callers cannot mutate shared state, and clear the cache on invCache OnItemChange, OnItemsChanged, OnCapacityChange, and OnSessionChanged.

### Fix 5: Prefetch uncached ship containers in parallel on inventory open

Where: frontier/creation/client/containers/cargo.py, before the loops in creation_cargo_items and creation_cargo_view (about 15 lines).

Current behavior: on first inventory open, after a session change, or after InvalidateCache (such as a location change), each container module triggers GetInventoryFromId, List (cargo), GetSelfInvItem (from the first GetCapacity), and GetVariantDetails one after another (4N + 3 serial RPCs: 123 calls / 12.53 s at 30 containers with a 100 ms RTT).

Change: find containers not yet in invCache and prefetch them concurrently with uthread.parallel (optionally capped around 8 concurrent fetches if burst rate matters). Fetch GetInventoryFromId + List on the item-list path, and include GetSelfInvItem only on the capacity/view path so the item-list path incurs zero extra RPCs after invalidation. Catch per-container errors during prefetch so the existing sequential path still raises the original error while healthy containers remain cached.

### Fix 6: Evict only changed stacks from RecipePageController._candidates

Where: frontier/digitalchemistry/client/controller.py, methods RecipePageController.OnItemChanged and RecipePageController.OnVariantDetailsChanged.

Current behavior: both handlers clear self._candidates (every reachable stack's cached material description). The recipe page then runs get_available_quantities across all 263 recipes, re-describing every stack via utility.describe -> compute_matching_traits against catalog bounds even when only 1 stack moved or changed (545 ms native / 380 ms Wine at 300 stacks; and twice per quantity change whenever the mark_stale refetch returns after the 0.2 s debounce).

Change: keep self._candidates across changes and evict only item.itemID on OnItemChanged and each ID in item_ids on OnVariantDetailsChanged (clearing all only when item_ids is None). Remaining follow-up after Fix 6: slot_quantities across all 263 recipes still accounts for ~79 ms at 300 stacks natively (~0.26 ms/stack/change). Filtering by changed stack type only skips roughly half of recipes (139 of 263 have an open input slot or match the type, cutting Wine remainder 54.0 -> 34.7 ms at 300 stacks), so a larger cut would need incremental per-recipe totals or computing only visible entries.

## Repository contents

- patches/inventory_fixes.py: standalone reference implementations for Fixes 1 to 6, including off-screen label refresh (Fix 1), mutation-safe list copies (Fix 4), bounded parallel container prefetch (Fix 5), and targeted Digital Chemistry description eviction (Fix 6).
- tests/test_inventory_fixes.py: synthetic standard-library unittest suite covering all six fixes, fallback paths, cache invalidation, partial failures, and concurrency batching.
- TESTING.md: full verification tables across Tier 1 (call counts), Tier 2 (native Windows headless UI timing), Tier 3 (DX11 4K GPU-rendered 60 Hz frame times), multi-container cargo oracle (Fixes 4 and 5), Digital Chemistry recipe availability oracle (Fix 6), live Stillness DXGI/xperf context, and known caveats.

## Running local tests

Requires Python 3.10 or newer (tested on Python 3.12) with no external dependencies:

```sh
python3 -m unittest discover -s tests -v
```

## License

MIT License. See LICENSE.
