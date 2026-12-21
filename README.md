# ghost-bug

Client-side Python fix proposals and benchmarks for Cycle 8 inventory lag in EVE Frontier (Stillness build 3869583).

This repository ships no patcher, binary, or game files. It provides standalone replacement functions, unit tests, and offline verification results so EVE Frontier engineers can apply the fixes directly in their codebase.

## FPS and freeze impact at a glance

Measured on Windows (NVIDIA GeForce RTX 3080, 3840 x 2160, 60 Hz vsync = 16.7 ms frame budget) using the client's own DirectX 11 renderer offline (Fix 1) and the unmodified client Python inventory stack (Fixes 2 to 5).

| Case | Shipped | Fixed | Impact |
| --- | --- | --- | --- |
| Inventory open, idle (DX11 4K, 60 Hz) | 60.0 FPS (16.7 ms) | 60.0 FPS (16.7 ms) | 0 FPS loss at idle |
| 1 stack tick, 50 stacks (Fix 1, DX11 4K) | 106 ms (~5 dropped frames) | 16.4 ms p50 (0 dropped) | Smooth 60 FPS |
| 1 stack tick, 300 stacks (Fix 1, DX11 4K) | 189 ms (~10 dropped frames) | 16.9 ms (0 dropped, 18.7 max) | 60 FPS vs ~40 to 50 FPS churn |
| Pure moves, neoType stacks (Fix 2) | 30 refetches / 30 changes | 10 refetches | -100% pure-move RPCs |
| Variant density reload, 12 types (Fix 3) | 10 RPCs / 120 lookups | 1 RPC / 12 lookups | -90% RPCs |
| 30-container ship, per change (Fix 4, Wine) | ~35 ms (5 scans) | ~8 ms (1 scan) | -77% scan work |
| Cold open, 30-container ship (Fix 5, 100 ms RTT) | 12.53 s (123 serial RPCs) | 0.73 s (~7 RTTs deep) | 17.2x faster open |

What these fixes do and do not cover:

- Covered: per-tick UI freezes while Inventory is open (Fix 1), unnecessary variant RPCs (Fixes 2 and 3), duplicate multi-container rescans per item change (Fix 4), and sequential multi-container open hangs (Fix 5).
- Not covered: live server-side inventory queue lag (20 to 24+ s loot/move delays measured on Stillness) and separate long-session baseline client CPU saturation (main-thread Python/GC and TBB worker-thread spin even with all windows closed).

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

## Repository contents

- patches/inventory_fixes.py: standalone reference implementations for Fixes 1 to 5, including off-screen label refresh (Fix 1), mutation-safe list copies (Fix 4), and bounded parallel container prefetch (Fix 5).
- tests/test_inventory_fixes.py: synthetic standard-library unittest suite covering all five fixes, fallback paths, cache invalidation, partial failures, and concurrency batching.
- TESTING.md: full verification tables across Tier 1 (call counts), Tier 2 (native Windows headless UI timing), Tier 3 (DX11 4K GPU-rendered 60 Hz frame times), multi-container cargo oracle (Fixes 4 and 5), live Stillness DXGI/xperf context, and known caveats.

## Running local tests

Requires Python 3.10 or newer (tested on Python 3.12) with no external dependencies:

```sh
python3 -m unittest discover -s tests -v
```

## License

MIT License. See LICENSE.
