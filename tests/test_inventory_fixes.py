"""Synthetic unit tests for patches/inventory_fixes.py."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

from patches.inventory_fixes import (
    MemoizedTypeInfo,
    MemoizedVariantDensities,
    SharedCargoViewCache,
    evict_changed_descriptions,
    guarded_spring_step,
    handle_variant_details_changed,
    prefetch_missing_containers,
    should_mark_variant_stale,
)

IX_LOCATION_ID = 3
IX_FLAG = 4
IX_STACK_SIZE = 9
IX_QUANTITY = 5


class _Entry:
    def __init__(self, item: SimpleNamespace, label: str, panel: object | None) -> None:
        self.item = item
        self.label = label
        self.panel = panel


class _FakeContainer:
    def __init__(self, n_items: int, visible_count: int = 10, fail_update: bool = False) -> None:
        self.items = [SimpleNamespace(itemID=1000 + i) for i in range(n_items)]
        self.quantities = {rec.itemID: 10.0 for rec in self.items}
        nodes = []
        for idx, rec in enumerate(self.items):
            panel = SimpleNamespace(loaded_label=f"{rec.itemID}:10.0") if idx < visible_count else None
            nodes.append(_Entry(rec, f"{rec.itemID}:10.0", panel))
        self.scroll = SimpleNamespace(sr=SimpleNamespace(nodes=nodes))
        self.refresh_calls = 0
        self.update_calls = 0
        self.fail_update = fail_update

    def UpdateItem(self, rec: SimpleNamespace) -> None:
        self.update_calls += 1
        if self.fail_update:
            raise TypeError("'NoneType' object is not iterable")
        for entry in self.scroll.sr.nodes:
            if entry.item.itemID == rec.itemID and entry.panel is not None:
                entry.panel.loaded_label = f"{rec.itemID}:{self.quantities[rec.itemID]}"
                entry.label = entry.panel.loaded_label

    def Refresh(self) -> None:
        self.refresh_calls += 1
        for entry in self.scroll.sr.nodes:
            lbl = f"{entry.item.itemID}:{self.quantities[entry.item.itemID]}"
            entry.label = lbl
            if entry.panel is not None:
                entry.panel.loaded_label = lbl


class InventoryFixesTest(unittest.TestCase):
    def test_in_place_update_avoids_full_refresh_and_updates_visible_and_offscreen(self) -> None:
        cont = _FakeContainer(n_items=50, visible_count=10)
        cont.quantities[1002] = 42.5
        cont.quantities[1035] = 99.0

        def refresh_label(rec: SimpleNamespace, entry: _Entry) -> None:
            entry.label = f"{rec.itemID}:{cont.quantities[rec.itemID]}"

        status = handle_variant_details_changed(
            cont,
            [1002, 1035],
            refresh_offscreen_label=refresh_label,
        )
        self.assertEqual(status, "updated_in_place")
        self.assertEqual(cont.refresh_calls, 0)
        self.assertEqual(cont.update_calls, 2)
        self.assertEqual(cont.scroll.sr.nodes[2].panel.loaded_label, "1002:42.5")
        self.assertEqual(cont.scroll.sr.nodes[35].label, "1035:99.0")

    def test_unrelated_or_empty_item_ids_are_noop(self) -> None:
        cont = _FakeContainer(n_items=10)
        self.assertEqual(handle_variant_details_changed(cont, []), "noop")
        self.assertEqual(handle_variant_details_changed(cont, [99999]), "noop")
        self.assertEqual(cont.refresh_calls, 0)
        self.assertEqual(cont.update_calls, 0)

    def test_icon_view_type_error_falls_back_to_refresh(self) -> None:
        cont = _FakeContainer(n_items=15, fail_update=True)
        cont.quantities[1004] = 77.0
        errors: list[Exception] = []
        status = handle_variant_details_changed(
            cont,
            [1004],
            on_fallback_error=errors.append,
        )
        self.assertEqual(status, "fallback_refresh")
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], TypeError)
        self.assertEqual(cont.refresh_calls, 1)
        self.assertEqual(cont.scroll.sr.nodes[4].panel.loaded_label, "1004:77.0")

    def test_skip_mark_stale_only_for_pure_location_or_flag_moves(self) -> None:
        self.assertFalse(
            should_mark_variant_stale(
                {IX_LOCATION_ID: 123},
                is_neotype=True,
                location_key=IX_LOCATION_ID,
                flag_key=IX_FLAG,
            )
        )
        self.assertFalse(
            should_mark_variant_stale(
                {IX_FLAG: 5},
                is_neotype=True,
                location_key=IX_LOCATION_ID,
                flag_key=IX_FLAG,
            )
        )
        self.assertFalse(
            should_mark_variant_stale(
                {IX_LOCATION_ID: 123, IX_FLAG: 5},
                is_neotype=True,
                location_key=IX_LOCATION_ID,
                flag_key=IX_FLAG,
            )
        )
        self.assertTrue(
            should_mark_variant_stale(
                {IX_STACK_SIZE: 40},
                is_neotype=True,
                location_key=IX_LOCATION_ID,
                flag_key=IX_FLAG,
            )
        )
        self.assertTrue(
            should_mark_variant_stale(
                {IX_LOCATION_ID: 123, IX_STACK_SIZE: 40},
                is_neotype=True,
                location_key=IX_LOCATION_ID,
                flag_key=IX_FLAG,
            )
        )
        self.assertTrue(
            should_mark_variant_stale(
                {IX_QUANTITY: 40},
                is_neotype=True,
                location_key=IX_LOCATION_ID,
                flag_key=IX_FLAG,
            )
        )
        self.assertFalse(
            should_mark_variant_stale(
                {IX_STACK_SIZE: 40},
                is_neotype=False,
                location_key=IX_LOCATION_ID,
                flag_key=IX_FLAG,
            )
        )

    def test_memoized_variant_densities_repeat_and_sliding_windows(self) -> None:
        calls = 0
        requested_total = 0

        def fake_fetch(ids: list[int]) -> dict[int, float]:
            nonlocal calls, requested_total
            calls += 1
            requested_total += len(ids)
            return {vid: round(0.5 + (vid % 100) * 0.01, 4) for vid in ids}

        # Repeat reload of same 12 variants: 10 reloads -> 1 RPC, 12 lookups.
        memo = MemoizedVariantDensities(fake_fetch)
        base = list(range(100, 112))
        expected = {vid: round(0.5 + (vid % 100) * 0.01, 4) for vid in base}
        for _ in range(10):
            self.assertEqual(memo(base), expected)
        self.assertEqual(calls, 1)
        self.assertEqual(requested_total, 12)

        # Sliding window of 12 shifting by 3 across 10 reloads -> 10 RPCs, 39 lookups.
        calls = 0
        requested_total = 0
        memo.clear()
        for step in range(10):
            window = list(range(step * 3, step * 3 + 12))
            got = memo(window)
            self.assertEqual(
                got,
                {vid: round(0.5 + (vid % 100) * 0.01, 4) for vid in window},
            )
        self.assertEqual(calls, 10)
        self.assertEqual(requested_total, 39)

    def test_shared_cargo_view_cache_reuses_scans_and_invalidates_cleanly(self) -> None:
        scans = 0
        version = 1

        def fake_scan(creation: SimpleNamespace | None) -> tuple[list[dict[str, int]], list[int]]:
            nonlocal scans
            scans += 1
            if creation is None:
                return [], []
            containers = [{"id": cid, "used": version * 10} for cid in creation.modules]
            items = [cid * 100 + version for cid in creation.modules]
            return containers, items

        cache = SharedCargoViewCache(fake_scan)
        ship = SimpleNamespace(item_id=7001, modules={101: "a", 102: "b", 103: "c"})

        # Four listeners after one item change: picker, gauge, fuel (x2), HUD -> 1 scan total.
        c1, i1 = cache(ship)
        c2, i2 = cache(ship)
        c3, i3 = cache(ship)
        c4, i4 = cache(ship)
        self.assertEqual(scans, 1)
        self.assertEqual((c1, i1), (c2, i2))
        self.assertEqual((c1, i1), (c3, i3))
        self.assertEqual((c1, i1), (c4, i4))

        # Mutating a returned list does not corrupt the cache.
        c1.append({"id": 999, "used": 0})
        i1.append(99999)
        c5, i5 = cache(ship)
        self.assertEqual(scans, 1)
        self.assertEqual(len(c5), 3)
        self.assertEqual(len(i5), 3)

        # Invalidation on OnItemChange / OnCapacityChange / OnSessionChanged triggers a fresh scan.
        version = 2
        cache.invalidate()
        c6, i6 = cache(ship)
        self.assertEqual(scans, 2)
        self.assertEqual(c6[0]["used"], 20)
        self.assertEqual(i6[0], 10102)

        # Changing the ship's module set misses the old key automatically.
        ship_upgraded = SimpleNamespace(item_id=7001, modules={101: "a", 102: "b", 103: "c", 104: "d"})
        c7, i7 = cache(ship_upgraded)
        self.assertEqual(scans, 3)
        self.assertEqual(len(c7), 4)
        self.assertEqual(len(i7), 4)

        # None creation passes through without caching.
        self.assertEqual(cache(None), ([], []))
        self.assertEqual(scans, 4)

    def test_parallel_cargo_prefetch_batches_errors_and_self_item_split(self) -> None:
        cached_list: set[int] = set()
        cached_self: set[int] = set()
        batch_sizes: list[int] = []
        fail_ids = {2}

        def fake_fetch(cid: int, include_self: bool) -> None:
            if cid in fail_ids:
                raise RuntimeError(f"server refused container {cid}")
            cached_list.add(cid)
            if include_self:
                cached_self.add(cid)

        def fake_parallel(tasks: list) -> None:
            batch_sizes.append(len(tasks))
            for fn in tasks:
                fn()

        # Item-list path: include_self_item=False, bounded to 8 at once, skips self-item RPC.
        cids = list(range(1, 11))
        scheduled = prefetch_missing_containers(
            cids,
            is_cached=lambda cid: cid in cached_list,
            fetch_container=fake_fetch,
            run_parallel=fake_parallel,
            include_self_item=False,
            max_concurrency=8,
        )
        self.assertEqual(scheduled, 10)
        self.assertEqual(batch_sizes, [8, 2])
        self.assertEqual(cached_self, set())
        # Container 2 failed inside prefetch without raising, while the other 9 stayed cached.
        self.assertNotIn(2, cached_list)
        self.assertEqual(len(cached_list), 9)

        # Retry after container 2 recovers only fetches the 1 missing container.
        fail_ids.clear()
        batch_sizes.clear()
        scheduled_retry = prefetch_missing_containers(
            cids,
            is_cached=lambda cid: cid in cached_list,
            fetch_container=fake_fetch,
            run_parallel=fake_parallel,
            include_self_item=True,
            max_concurrency=8,
        )
        self.assertEqual(scheduled_retry, 1)
        self.assertEqual(batch_sizes, [1])
        self.assertEqual(cached_self, {2})
        self.assertEqual(len(cached_list), 10)

        # Warm cache schedules zero prefetches.
        batch_sizes.clear()
        self.assertEqual(
            prefetch_missing_containers(
                cids,
                is_cached=lambda cid: cid in cached_list,
                fetch_container=fake_fetch,
                run_parallel=fake_parallel,
            ),
            0,
        )
        self.assertEqual(batch_sizes, [])

    def test_evict_changed_descriptions_targeted_and_full_clear(self) -> None:
        cache = {i: f"desc-{i}" for i in range(1, 301)}

        # Single item change evicts only that item, leaving 299 cached.
        self.assertEqual(evict_changed_descriptions(cache, item_id=42), 1)
        self.assertNotIn(42, cache)
        self.assertEqual(len(cache), 299)
        self.assertEqual(evict_changed_descriptions(cache, item_id=42), 0)

        # Batch variant refresh evicts only the listed item IDs.
        self.assertEqual(evict_changed_descriptions(cache, item_ids=[10, 20, 999]), 2)
        self.assertNotIn(10, cache)
        self.assertNotIn(20, cache)
        self.assertEqual(len(cache), 297)

        # None with clear_all_when_none=False is a no-op; with True resets everything.
        self.assertEqual(evict_changed_descriptions(cache, item_ids=None, clear_all_when_none=False), 0)
        self.assertEqual(len(cache), 297)
        self.assertEqual(evict_changed_descriptions(cache, item_ids=None, clear_all_when_none=True), 297)
        self.assertEqual(len(cache), 0)

    def test_memoized_type_info_caches_static_lookups_across_ballpark_scans(self) -> None:
        lookups = 0

        def fake_lookup(type_id: int) -> SimpleNamespace:
            nonlocal lookups
            lookups += 1
            return SimpleNamespace(type_id=type_id, type_name=f"Type-{type_id}", category_id=25)

        memo = MemoizedTypeInfo(fake_lookup)
        # Simulate 3,000 balls across 15 asteroid/object types scanned twice.
        ball_types = [100 + (i % 15) for i in range(3000)]
        first = [memo(tid) for tid in ball_types]
        second = [memo(tid) for tid in ball_types]
        self.assertEqual(lookups, 15)
        self.assertEqual(first[0].type_name, "Type-100")
        self.assertIs(first[0], second[0])
        memo.clear()
        memo(100)
        self.assertEqual(lookups, 16)

    def test_guarded_spring_step_blocks_nan_poisoning_and_backward_dt_excursions(self) -> None:
        import math

        def ship_step(dt: float, value: float, speed: float, goal: float, omega: float) -> tuple[float, float]:
            next_speed = (speed - (omega**2) * dt * (value - goal)) / ((1.0 + omega * dt) ** 2)
            next_value = value + dt * next_speed
            return next_value, next_speed

        # Non-finite goal is rejected without poisoning finite state.
        v, s, settled = guarded_spring_step(
            dt_seconds=1 / 60, value=0.1, speed=0.0, goal=float("inf"), omega=10.0, step_fn=ship_step
        )
        self.assertEqual((v, s, settled), (0.1, 0.0, False))

        # Already-NaN state snaps cleanly to finite goal and settles.
        v, s, settled = guarded_spring_step(
            dt_seconds=1 / 60, value=float("nan"), speed=float("nan"), goal=0.2, omega=10.0, step_fn=ship_step
        )
        self.assertEqual((v, s, settled), (0.2, 0.0, True))

        # Backward dt near -1/omega (-0.099999 s for omega=10) explodes unguarded, skipped when guarded.
        raw_v, _ = ship_step(-0.099999, 0.1, 0.0, 0.2, 10.0)
        self.assertGreater(abs(raw_v), 1e8)
        v, s, settled = guarded_spring_step(
            dt_seconds=-0.099999, value=0.1, speed=0.0, goal=0.2, omega=10.0, step_fn=ship_step
        )
        self.assertEqual((v, s, settled), (0.1, 0.0, False))
        self.assertTrue(math.isfinite(v))


if __name__ == "__main__":
    unittest.main()
