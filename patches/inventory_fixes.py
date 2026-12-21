"""Independent reference implementations of client-side inventory performance fixes
for EVE Frontier Cycle 8 (Stillness build 3869583).

These functions are written for upstream integration into the game client's Python codebase
and for offline unit testing. They redistribute no game code or game assets.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from typing import Any


def handle_variant_details_changed(
    container: Any,
    item_ids: Iterable[int],
    *,
    refresh_offscreen_label: Callable[[Any, Any], None] | None = None,
    on_fallback_error: Callable[[Exception], None] | None = None,
) -> str:
    """Drop-in logic for `_InvContBase.OnVariantDetailsChanged(self, itemIDs)`.

    Instead of tearing down and rebuilding the entire container via `self.Refresh()` on every
    single neoType stack change, updates only the matching records via `self.UpdateItem(rec)`.
    Falls back to `self.Refresh()` if `UpdateItem` raises (for example, a latent TypeError in
    the shipped icon-view branch when iterating `rowNode.internalNodes`).

    If `refresh_offscreen_label` is provided, it is called as `(rec, scroll_node)` for any
    matching scroll entry without an active panel so cached `entry.label` stays fresh for
    sorting and text filtering before the row is scrolled into view.

    Returns `"noop"`, `"updated_in_place"`, or `"fallback_refresh"`.
    """
    if not item_ids:
        return "noop"
    wanted = set(item_ids)
    items = getattr(container, "items", None) or ()
    shown = [rec for rec in items if rec is not None and rec.itemID in wanted]
    if not shown:
        return "noop"
    try:
        for rec in shown:
            container.UpdateItem(rec)
        if refresh_offscreen_label is not None:
            scroll = getattr(container, "scroll", None)
            sr = getattr(scroll, "sr", None)
            nodes = getattr(sr, "nodes", None) or ()
            by_id = {rec.itemID: rec for rec in shown}
            for entry in nodes:
                entry_item = getattr(entry, "item", None)
                if entry_item is None:
                    continue
                rec = by_id.get(getattr(entry_item, "itemID", None))
                if rec is not None and not getattr(entry, "panel", None):
                    refresh_offscreen_label(rec, entry)
        return "updated_in_place"
    except Exception as exc:
        if on_fallback_error is not None:
            on_fallback_error(exc)
        container.Refresh()
        return "fallback_refresh"


def should_mark_variant_stale(
    change: Mapping[int, Any] | None,
    *,
    is_neotype: bool,
    location_key: int,
    flag_key: int,
) -> bool:
    """Gate for `variantdetails.mark_stale(item.itemID)` in `invCache.OnItemChange`.

    Returns False when `item` is not a neoType or when `change` is non-empty and touches only
    location and/or flag (a pure stack move that leaves material properties and continuous
    quantity unchanged). Returns True for quantity, stacksize, owner, merge, or empty/unknown
    changes so refetches are never suppressed when properties or quantities may have changed.
    """
    if not is_neotype:
        return False
    if change and set(change.keys()).issubset({location_key, flag_key}):
        return False
    return True


class MemoizedVariantDensities:
    """Drop-in memoization wrapper for `network_inventory._variant_densities(variant_ids)`.

    Caches immutable `variant_id -> density` results and requests only unseen variant IDs
    from `invbroker.GetLoadedVariantDetails`.
    """

    def __init__(self, fetch_uncached: Callable[[list[int]], Mapping[int, float]]) -> None:
        self._fetch_uncached = fetch_uncached
        self._known: dict[int, float] = {}

    def __call__(self, variant_ids: Iterable[int]) -> dict[int, float]:
        ordered = list(variant_ids)
        unseen: list[int] = []
        seen_unseen: set[int] = set()
        for variant_id in ordered:
            if variant_id not in self._known and variant_id not in seen_unseen:
                seen_unseen.add(variant_id)
                unseen.append(variant_id)
        if unseen:
            fetched = self._fetch_uncached(unseen)
            for variant_id in unseen:
                if variant_id in fetched:
                    self._known[variant_id] = fetched[variant_id]
        return {
            variant_id: self._known[variant_id]
            for variant_id in ordered
            if variant_id in self._known
        }

    def clear(self) -> None:
        self._known.clear()


class SharedCargoViewCache:
    """Drop-in cache wrapper for `frontier.creation.client.containers.cargo.creation_cargo_view`.

    Multiple UI listeners (location picker, capacity gauge, fuel display, take-cargo HUD, and
    other consumers) each invoke `creation_cargo_view(creation)` after a single item change,
    re-listing every container module and re-summing every stack's volume.

    This cache retains `(containers, items)` per `(creation.item_id, sorted module keys)` and
    clears on `OnItemChange`, `OnItemsChanged`, `OnCapacityChange`, or `OnSessionChanged`.
    Returns shallow copies of the cached lists so callers cannot mutate cached entries.
    """

    def __init__(
        self,
        scan_view: Callable[[Any], tuple[list[Any], list[Any]]],
    ) -> None:
        self._scan_view = scan_view
        self._views: dict[tuple[Any, tuple[Any, ...]], tuple[tuple[Any, ...], tuple[Any, ...]]] = {}

    def __call__(self, creation: Any) -> tuple[list[Any], list[Any]]:
        if creation is None:
            return self._scan_view(creation)
        modules = getattr(creation, "modules", None) or ()
        key = (creation.item_id, tuple(sorted(modules)))
        cached = self._views.get(key)
        if cached is None:
            containers, items = self._scan_view(creation)
            cached = (tuple(containers), tuple(items))
            self._views[key] = cached
        return list(cached[0]), list(cached[1])

    def invalidate(self) -> None:
        self._views.clear()
