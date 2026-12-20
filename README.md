# ghost-bug

Minimal client-side Python fix proposals and offline benchmark reports for three inventory performance bugs observed in EVE Frontier Cycle 8 (Stillness build 3869583).

This repository does not ship a client patcher, binary, or memory editor, and redistributes no game files or game source code. It provides independent replacement logic, integration notes, synthetic unit tests, and offline verification results so EVE Frontier engineers can apply and validate the fixes directly in their own codebase.

## Motivation and summary results

Players in Cycle 8 report two distinct performance symptoms: User Interface (UI) lag that disappears when inventory and other windows are closed, and 20 to 60 s server-side stalls on looting and cargo moves. Investigating build 3869583 identified three small client-side Python defects (under 70 lines combined to fix) that cause periodic O(N) UI-thread rebuild hitches on every neoType stack change and unnecessary follow-up Remote Procedure Calls (RPCs) to invbroker.

Scope boundary: these three fixes eliminate periodic per-tick UI-thread rebuild stalls (54 to 156 ms per stack change in details view before GPU draw) and redundant client-to-invbroker RPCs. They do not explain or fix any continuous per-frame Graphics Processing Unit (GPU) rendering cost of open CarbonUI windows between ticks, and they do not fix the separate 20 to 60 s server-side MultiAdd / invbroker contention observed on live Stillness. Live client Frames Per Second (FPS) before/after testing during active mining or heavy crafting has not been run yet.

All three fixes were evaluated offline against the unmodified build 3869583 client Python modules and the client's headless stub renderer on native Windows, with each fix applied only as an in-memory runtime overlay during testing so no client files were altered.

| Fix | Target module and symbol | Workload tested | As shipped | With fix | Reduction |
| --- | --- | --- | --- | --- | --- |
| 1. In-place inventory row update | eve/client/script/ui/shared/container.py (_InvContBase.OnVariantDetailsChanged) | 20 stacks, details view, 20 single-stack ticks (native Windows headless UI) | 54.16 ms mean / tick | 1.92 ms mean / tick | 28x faster (-96.4%) |
| 1. In-place inventory row update | same | 50 stacks, details view, 20 single-stack ticks (native Windows headless UI) | 89.34 ms mean / tick | 1.20 ms mean / tick | 74x faster (-98.7%) |
| 1. In-place inventory row update | same | 150 stacks, details view, 20 single-stack ticks (native Windows headless UI) | 114.40 ms mean / tick | 0.92 ms mean / tick | 124x faster (-99.2%) |
| 1. In-place inventory row update | same | 300 stacks, details view, 20 single-stack ticks (native Windows headless UI) | 156.44 ms mean / tick | 0.59 ms mean / tick | 266x faster (-99.6%) |
| 2. Skip stale-mark on pure moves | eve/client/script/environment/invCache.py (invCache.OnItemChange) | 20 pure location/flag moves + 10 quantity changes | 30 mark_stale / 30 GetVariantDetails RPCs | 10 mark_stale / 10 GetVariantDetails RPCs | -100% on pure moves (-66.7% mixed) |
| 3. Memoize variant densities | frontier/inventory/client/network_inventory.py (_variant_densities) | 10 reloads of same 12 variants | 10 GetLoadedVariantDetails RPCs / 120 variants | 1 RPC / 12 variants | -90.0% RPCs and lookups |
| 3. Memoize variant densities | same | 10 reloads of 12 variants, sliding by 3 each reload | 10 RPCs / 120 variants | 10 RPCs / 39 variants | -67.5% variant lookups |

The native Windows headless UI timing for Fix 1 measures Python execution, CarbonUI scroll/layout work, and native Tr2FontMeasurer calls on the client's windowless stub renderer, excluding GPU draw cost. Even before GPU rendering, a single stack tick stalls the UI thread for 54 to 156 ms (3 to 9 dropped frames at 60 FPS per tick per open details-view container), with 72% of that time spent in Tr2FontMeasurer re-measuring rebuilt rows.

## Applying the three fixes upstream

The standalone reference implementations live in patches/inventory_fixes.py. Each change is small and local to one function.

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

## Repository contents

- patches/inventory_fixes.py: standalone reference functions for all three fixes, including an optional refresh_label hook for Fix 1's off-screen cached label polish.
- tests/test_inventory_fixes.py: synthetic standard-library unittest suite covering all three fixes, fallback paths, off-screen label refresh, pure-move gating, and density memoization.
- TESTING.md: full testing methodology, Tier 1 call-count tables, Tier 2 native Windows and Linux cross-check timings, profiler breakdown, live Stillness context, and known caveats.

## Running local tests

Requires Python 3.10 or newer (tested on Python 3.12) with no external dependencies:

```sh
python3 -m unittest discover -s tests -v
```

## License

MIT License. See LICENSE.
