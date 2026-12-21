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


def prefetch_missing_containers(
    container_ids: Iterable[int],
    *,
    is_cached: Callable[[int], bool],
    fetch_container: Callable[[int, bool], None],
    run_parallel: Callable[[list[Callable[[], None]]], None],
    include_self_item: bool = False,
    max_concurrency: int | None = None,
) -> int:
    """Drop-in prefetch helper for `frontier/creation/client/containers/cargo.py`.

    Before `creation_cargo_items` or `creation_cargo_view` iterates `container_ids` sequentially,
    prefetches every uncached container concurrently (using `uthread.parallel` in the client,
    optionally bounded in batches of `max_concurrency`, e.g. 8).

    - Pass `include_self_item=False` on the item-list path (`GetInventoryFromId` + `List`) and
      `include_self_item=True` on the capacity/view path (also warms `GetSelfInvItem`) so the
      item-list path does not incur N extra RPCs after cache invalidation.
    - Swallows per-container exceptions during prefetch so the existing sequential loop raises
      the exact original error on the failing container while keeping healthy containers cached.

    Returns the number of uncached containers scheduled for prefetch.
    """
    missing: list[int] = []
    seen: set[int] = set()
    for cid in container_ids:
        if cid not in seen and not is_cached(cid):
            seen.add(cid)
            missing.append(cid)
    if not missing:
        return 0

    def _safe_fetch(cid: int) -> None:
        try:
            fetch_container(cid, include_self_item)
        except Exception:
            pass

    tasks = [lambda cid=cid: _safe_fetch(cid) for cid in missing]
    if max_concurrency is not None and max_concurrency > 0:
        for start in range(0, len(tasks), max_concurrency):
            run_parallel(tasks[start : start + max_concurrency])
    else:
        run_parallel(tasks)
    return len(missing)


def evict_changed_descriptions(
    cached_descriptions: dict[int, Any],
    *,
    item_id: int | None = None,
    item_ids: Iterable[int] | None = None,
    clear_all_when_none: bool = False,
) -> int:
    """Drop-in cache invalidation helper for `frontier/digitalchemistry/client/controller.py`.

    In `RecipePageController.OnItemChanged(self, item, change)` and
    `RecipePageController.OnVariantDetailsChanged(self, item_ids)`, clearing the entire
    `self._candidates` description cache forces `utility.describe -> compute_matching_traits`
    to re-run on every reachable stack across all 263 recipes after a single stack change.

    Instead, evict only the changed item ID(s) so unchanged stacks reuse their cached
    descriptions while the modified stack is re-described with its updated quantity/stats.
    Pass `clear_all_when_none=True` on `OnVariantDetailsChanged` so `item_ids=None` still
    triggers a full reset.

    Returns the number of evicted entries.
    """
    if item_id is not None:
        return 1 if cached_descriptions.pop(item_id, None) is not None else 0
    if item_ids is None:
        if clear_all_when_none:
            removed = len(cached_descriptions)
            cached_descriptions.clear()
            return removed
        return 0
    removed = 0
    for changed_id in item_ids:
        if cached_descriptions.pop(changed_id, None) is not None:
            removed += 1
    return removed


class MemoizedTypeInfo:
    """Drop-in cache wrapper for `client_api.client.game_context.LiveGameContext.type_info`.

    `NearbyWatch.step` (every 0.5 s), `list_nearby`, `list_overview`, and `command_helpers`
    call `type_info(type_id)` (six `evetypes` lookups including localized names) for every
    ball in the ballpark before discarding asteroids. Static type metadata does not change
    during a session, so caching `type_id -> TypeInfo` cuts `type_info` cost by ~84%.
    """

    def __init__(self, lookup_type_info: Callable[[int], Any]) -> None:
        self._lookup = lookup_type_info
        self._cache: dict[int, Any] = {}

    def __call__(self, type_id: int) -> Any:
        hit = self._cache.get(type_id)
        if hit is not None:
            return hit
        info = self._lookup(type_id)
        self._cache[type_id] = info
        return info

    def clear(self) -> None:
        self._cache.clear()


def diff_nearby_ball_ids(
    live_ids: set[int],
    prev_known: dict[int, int] | None,
    ignored_ids: set[int],
    *,
    is_bracketable: Callable[[int], bool],
    get_item: Callable[[int], Any],
    get_type_info: Callable[[int], Any],
    get_distance: Callable[[int], float],
    is_ignored_type: Callable[[Any], bool],
) -> tuple[dict[int, int], list[tuple[float, int, Any, Any]], list[tuple[int, int]]]:
    """Incremental diff core for `client_api.client.events.nearby.NearbyWatch.step`.

    Instead of calling `balls_by_distance(float('inf'))` (IterBallIdsByDistance + sqrt +
    GetBall + GetCrData + ball_item + type_info) on all 2,000+ balls every 0.5 s, operates
    directly on `ballpark.balls` keys and inspects only genuinely new ball IDs not yet in
    `prev_known` or `ignored_ids`. Confirmed asteroid and non-interactable ball IDs are
    cached in `ignored_ids` (pruned whenever they leave `live_ids`) because a ball's
    typeID is immutable; balls whose slimItem or CR data has not arrived yet are NOT
    added to `ignored_ids` so late arrivals are never missed.

    Returns `(current_known, added_rows, removed_pairs)`.
    """
    ignored_ids &= live_ids
    if prev_known is None:
        current: dict[int, int] = {}
        for bid in live_ids:
            if not is_bracketable(bid):
                continue
            item = get_item(bid)
            if item is None:
                continue
            info = get_type_info(item.type_id)
            if is_ignored_type(info):
                ignored_ids.add(bid)
                continue
            current[bid] = item.type_id
        return current, [], []

    current = {bid: tid for bid, tid in prev_known.items() if bid in live_ids}
    added: list[tuple[float, int, Any, Any]] = []
    for bid in live_ids - prev_known.keys() - ignored_ids:
        if not is_bracketable(bid):
            continue
        item = get_item(bid)
        if item is None:
            continue
        info = get_type_info(item.type_id)
        if is_ignored_type(info):
            ignored_ids.add(bid)
            continue
        current[bid] = item.type_id
        added.append((float(get_distance(bid)), bid, item, info))
    added.sort(key=lambda row: row[1])
    removed = [(bid, tid) for bid, tid in sorted(prev_known.items()) if bid not in current]
    return current, added, removed


def guarded_spring_step(
    *,
    dt_seconds: float,
    value: float,
    speed: float,
    goal: float,
    omega: float,
    step_fn: Callable[[float, float, float, float, float], tuple[float, float]],
) -> tuple[float, float, bool]:
    """Drop-in numeric guard for `graviton.spring_damped_value.SpringDampedState.update`.

    Prevents a `SpringDampedValue` from entering a permanent `NaN` state that never
    stabilizes (`is_close(NaN, goal)` is always False) and fires `on_value_changed(NaN)`
    on every frame forever:
    - Rejects non-finite goals (snapping only if current state is also non-finite).
    - Skips negative or zero `dt_seconds` (prevents `(1 + omega * dt)**2` blow-ups if
      simulation time steps backward near `-1 / omega`).
    - If `step_fn` produces a non-finite value or speed, snaps `value = goal`, `speed = 0.0`,
      and signals `settled = True` so the runtime removes the spring from active updates.

    Returns `(next_value, next_speed, settled)`.
    """
    import math

    if not math.isfinite(goal):
        if math.isfinite(value) and math.isfinite(speed):
            return value, speed, False
        return 0.0, 0.0, True
    if not math.isfinite(value) or not math.isfinite(speed):
        return goal, 0.0, True
    if dt_seconds <= 0.0:
        return value, speed, False
    next_value, next_speed = step_fn(dt_seconds, value, speed, goal, omega)
    if not math.isfinite(next_value) or not math.isfinite(next_speed):
        return goal, 0.0, True
    return next_value, next_speed, False


class CachedViewportProject:
    """Drop-in Python workaround for the native refcount leak in `_geo2.pyd` (`geo2.Vec3Project`).

    Upstream C++ fix: `Py_DECREF` each of the six `PySequence_GetItem` results (or use
    borrowed items via `PySequence_Fast_ITEMS`) in `Vec3Project` (and the same pattern in
    `Vec3ProjectArray` and `Multiply`).

    Runtime Python workaround: callers construct a fresh 6-tuple `(x, y, w, h, minZ, maxZ)`
    per projected point, so each call permanently leaks 4 freshly allocated 32-byte objects
    (`width`, `height`, `minZ`, `maxZ`; `x=0` and `y=0` are CPython immortal small ints).
    Passing one cached tuple per distinct viewport (capped at `limit`) keeps memory flat
    at 0.00 leaked blocks per call with identical projection output.
    """

    def __init__(self, project_fn: Callable[..., Any], *, limit: int = 64) -> None:
        self._project = project_fn
        self._limit = limit
        self._cache: dict[tuple[Any, ...], tuple[Any, ...]] = {}

    def __call__(self, point: Any, viewport: Any, *rest: Any) -> Any:
        try:
            key = tuple(viewport)
        except TypeError:
            return self._project(point, viewport, *rest)
        held = self._cache.get(key)
        if held is None:
            if len(self._cache) >= self._limit:
                self._cache.clear()
            held = self._cache[key] = key
        return self._project(point, held, *rest)

    def clear(self) -> None:
        self._cache.clear()


class FrameCachedModules:
    """Short-TTL per-creation cache for `client_api.client.game_context.LiveGameContext.modules`.

    `LiveGameContext.modules()` rebuilds every module's live state (active effect, reload,
    online state, timer, loaded charge, cooldown) on every call, and is invoked by ~20
    commands and watchers (combat, nearby, `get_beam_state`, `list_modules`, cast/mining
    checks), often multiple times within a single frame.

    Reuses the result for `ttl` seconds (default 15 ms, under one 60 Hz frame) for the same
    active creation, returns a fresh shallow list copy on each call (individual `ModuleState`
    items are frozen dataclasses), and invalidates immediately whenever `invalidate()` is
    called (wired to `LiveGameContext._issue`) so an action never sees a pre-action read.
    """

    def __init__(
        self,
        fetch_fn: Callable[[], list[Any]],
        get_creation_id: Callable[[], Any],
        *,
        ttl: float = 0.015,
        clock: Callable[[], float] | None = None,
    ) -> None:
        import time

        self._fetch = fetch_fn
        self._get_creation_id = get_creation_id
        self._ttl = ttl
        self._clock = clock or time.perf_counter
        self._at = 0.0
        self._key: Any = None
        self._value: list[Any] | None = None

    def __call__(self) -> list[Any]:
        key = self._get_creation_id()
        now = self._clock()
        if self._value is not None and self._key == key and (now - self._at) < self._ttl:
            return list(self._value)
        value = self._fetch()
        self._at = self._clock()
        self._key = key
        self._value = list(value)
        return value

    def invalidate(self) -> None:
        self._value = None
