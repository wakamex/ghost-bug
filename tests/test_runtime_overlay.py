"""Unit tests for the revertable runtime overlay in runtime/apply_fixes.py."""

from __future__ import annotations

import gc
import math
import sys
import threading
import types
import unittest
from datetime import datetime, timedelta

from runtime.apply_fixes import apply_selected


def _install_fake_module(name: str, attrs: dict) -> types.ModuleType:
    parts = name.split(".")
    cur = ""
    mod = None
    for i, part in enumerate(parts):
        cur = part if i == 0 else f"{cur}.{part}"
        if cur not in sys.modules:
            m = types.ModuleType(cur)
            sys.modules[cur] = m
            if i > 0:
                setattr(sys.modules[".".join(parts[:i])], part, m)
        mod = sys.modules[cur]
    for k, v in attrs.items():
        setattr(mod, k, v)
    return mod


class TestRuntimeOverlay(unittest.TestCase):
    def setUp(self):
        self._saved_modules = dict(sys.modules)
        if hasattr(sys, "_ghost_patcher"):
            delattr(sys, "_ghost_patcher")

    def tearDown(self):
        reg = getattr(sys, "_ghost_patcher", None)
        if reg is not None:
            for fn in list(reg["undos"].values()):
                fn()
            delattr(sys, "_ghost_patcher")
        for name in list(sys.modules.keys()):
            if name not in self._saved_modules:
                del sys.modules[name]
        sys.modules.update(self._saved_modules)

    def _undo(self, fix_id):
        sys._ghost_patcher["undos"].pop(fix_id)()

    def _fake_inventory(self):
        """The client's inventory cache: a handler that marks a stack stale first thing and then waits for its listeners"""
        stale, waits = [], {}

        class invCache:
            def OnItemChange(self, item, change, location):
                if details.is_neotype(item.typeID):
                    details.mark_stale(item.itemID)
                if item.itemID in waits:
                    entered, go_on = waits[item.itemID]
                    entered.set()
                    go_on.wait(5)

            def OnCapacityChange(self, module_id):
                pass

            def InvalidateLocationCache(self, item_id):
                pass

            def InvalidateCache(self):
                pass

        class invCacheContainer:
            def _ProcessItemChange(self, item, change):
                pass

        details = _install_fake_module("neotype.client.variantdetails", {
            "is_neotype": lambda type_id: type_id == 9, "mark_stale": stale.append, "put_many": lambda details_by_item_id: None})
        const = _install_fake_module("eve.common.lib.appConst", {"ixLocationID": 1, "ixFlag": 2, "ixStackSize": 3})
        module = _install_fake_module("eve.client.script.environment.invCache", {"invCache": invCache, "invCacheContainer": invCacheContainer})
        return module, details, const, stale, waits

    def test_fix1_redraws_changed_stacks_where_they_are_shown(self):
        class Node(dict):
            __getattr__ = dict.get
            __setattr__ = dict.__setitem__

        class Hold:
            viewMode, refreshingView, reRefreshView, destroyed = "icons", 0, False, False

            def __init__(self, ids):
                self.items = [types.SimpleNamespace(itemID=i, amount=0) for i in ids] + [None]
                self.icons = [Node(item=rec, viewMode="icons", selected=rec.itemID == 11, label="old", __guid__="icon") for rec in self.items[:-1]]
                rows = [Node(internalNodes=self.icons[:2]), Node(internalNodes=[*self.icons[2:], None])]
                self.scroll = types.SimpleNamespace(sr=types.SimpleNamespace(nodes=rows, id=None))
                self.loaded, self.refreshes = [], 0
                for icon in self.icons:
                    icon.panel = types.SimpleNamespace(destroyed=False, sr=types.SimpleNamespace(node=icon), Load=lambda node: self.loaded.append(node.item.itemID))

            def GetItemData(self, rec, scroll_id):
                return Node(item=rec, amount=rec.amount, viewMode=self.viewMode, __guid__="row")

            def Refresh(self):
                self.refreshes += 1

            def UpdateItem(self, rec, *etc):
                self.Refresh()

            def OnVariantDetailsChanged(self, itemIDs):
                self.Refresh()

        class Rack(Hold):
            def UpdateItem(self, rec, *etc):
                self.loaded.append(("own", rec.itemID))

        _install_fake_module("eve.client.script.ui.shared.container", {"_InvContBase": Hold, "VIEWMODE_ICONS": "icons"})
        _install_fake_module("eve.client.script.ui.shared.inventory.item_columns", {"GetItemLabel": lambda rec, node, new: "new"})
        turns = []
        _install_fake_module("blue", {"pyos": types.SimpleNamespace(BeNice=lambda: turns.append(1))})
        shipped = Hold.OnVariantDetailsChanged, Hold.UpdateItem
        self.assertEqual(apply_selected(["fix1_container_inplace"])["applied"], ["fix1_container_inplace"])
        self.assertEqual(apply_selected(["fix1_container_inplace"])["already_active"], ["fix1_container_inplace"])

        hold = Hold([10, 11, 12])
        hold.OnVariantDetailsChanged([99])
        self.assertEqual((hold.loaded, hold.refreshes), ([], 0))
        hold.items.reverse()  # sorted another way while the icons are still the old ones
        for rec in hold.items[1:]:
            rec.amount = 5
        hold.OnVariantDetailsChanged([11, 12])
        self.assertEqual((hold.loaded, len(turns), hold.refreshes, len(hold.items)), ([11, 12], 1, 0, 4))
        self.assertEqual([(i.amount, i.selected, i["__guid__"], i.label) for i in hold.icons],
                         [(None, False, "icon", "old"), (5, True, "icon", None), (5, False, "icon", None)])
        new = types.SimpleNamespace(itemID=10, amount=7)
        hold.UpdateItem(new, {})
        self.assertIs(hold.items[3], new)
        self.assertIs(hold.icons[0].item, new)

        hold.refreshingView, hold.loaded = 1, []
        hold.UpdateItem(new)
        self.assertEqual((hold.reRefreshView, hold.loaded), (True, []))
        hold.refreshingView, hold.scroll = 0, None  # whatever goes wrong ends in the client's own refresh, not in an error
        hold.UpdateItem(new)
        self.assertEqual(hold.refreshes, 1)

        rack = Rack([10, 11])
        rack.OnVariantDetailsChanged([11])
        self.assertEqual(rack.loaded, [("own", 11)])
        sys._ghost_patcher["undos"].pop("fix1_container_inplace")()
        self.assertEqual((Hold.OnVariantDetailsChanged, Hold.UpdateItem), shipped)

    def test_fix2_overlapping_moves_lose_no_refresh(self):
        module, details, const, stale, waits = self._fake_inventory()
        shipped, shipped_mark, cache = module.invCache.OnItemChange, details.mark_stale, module.invCache()
        moved, drawn = {const.ixLocationID: 5, const.ixFlag: 0}, {const.ixStackSize: 7}

        def event(item_id, change):
            cache.OnItemChange(types.SimpleNamespace(itemID=item_id, typeID=9), change, None)

        def under_way(item_id):
            waits[item_id] = threading.Event(), threading.Event()
            worker = threading.Thread(target=event, args=(item_id, moved))
            worker.start()
            self.assertTrue(waits[item_id][0].wait(5))
            return worker

        def finish(item_id, worker):
            waits.pop(item_id)[1].set()
            worker.join(5)

        self.assertTrue(apply_selected(["fix2_invcache_pure_moves"])["ok"])
        first, second = under_way(1), under_way(2)  # a loot of two stacks
        event(3, drawn)
        finish(1, first)  # the first ends before the second
        finish(2, second)
        event(4, drawn)
        event(1, drawn)
        event(5, {})
        event(6, {**moved, **drawn})
        self.assertEqual(stale, [3, 4, 1, 5, 6])  # everything but the two moves
        cache.OnItemChange(types.SimpleNamespace(itemID=7, typeID=1), moved, None)  # not a stack with details
        event(7, drawn)
        self.assertEqual(stale[-1], 7)
        self._undo("fix2_invcache_pure_moves")
        self.assertIs(module.invCache.OnItemChange, shipped)
        self.assertIs(details.mark_stale, shipped_mark)

    def test_fix4_view_is_read_again_after_every_change(self):
        module, details, _, _, _ = self._fake_inventory()
        read, during = [], []

        def shipped(creation):
            read.append(creation)
            for change in during:
                change()
            return (["container"], [len(read)])

        cargo = _install_fake_module("frontier.creation.client.containers.cargo", {"creation_cargo_view": shipped})
        tank = _install_fake_module("frontier.fuel.client.active_ship_tank", {"creation_cargo_view": shipped})
        originals = [details.put_many, module.invCache.InvalidateCache, module.invCacheContainer._ProcessItemChange]
        ship = types.SimpleNamespace(item_id=1, modules={10: None, 11: None})
        cache, container = module.invCache(), module.invCacheContainer()
        self.assertTrue(apply_selected(["fix4_shared_cargo_view"])["ok"])
        view = tank.creation_cargo_view

        view(ship)[1].append("a caller's own change")
        self.assertEqual(view(ship), (["container"], [1]))  # read once, and callers do not share their lists
        for change in (lambda: container._ProcessItemChange(None, {}), lambda: details.put_many({}), lambda: cache.OnCapacityChange(1),
                       lambda: cache.InvalidateLocationCache(1), lambda: cache.InvalidateCache()):
            seen = len(read)
            change()
            view(ship), view(ship)
            self.assertEqual(len(read), seen + 1)

        during.append(lambda: details.put_many({}))  # quantities arrive while the view waits for the server
        cache.InvalidateCache()
        view(ship)
        during.clear()
        seen = len(read)
        view(ship), view(ship)
        self.assertEqual(len(read), seen + 1)  # what was read meanwhile is not kept

        self._undo("fix4_shared_cargo_view")
        self.assertIs(cargo.creation_cargo_view, shipped)
        self.assertEqual([details.put_many, module.invCache.InvalidateCache, module.invCacheContainer._ProcessItemChange], originals)
        seen = len(read)
        view(ship), view(ship)  # as fix 5 still calls it when only fix 4 is switched off
        self.assertEqual(len(read), seen + 2)

    def test_fix8_object_is_gone_when_its_data_is_gone(self):
        class Watch:
            def __init__(self):
                self.next_read, self.system_id, self.known = 0.0, None, None

            def step(self, ctx, now):
                raise AssertionError("the client's own step is not needed here")

        class Context:
            def type_info(self, type_id):
                return types.SimpleNamespace(group_id=1, category_id=6, type_name="Reflex", group_name="g", category_name="c")

            def ballpark_current(self):
                return True

            def solar_system_id(self):
                return 5

            def _ego_ballpark(self):
                return park

            def _bracketable(self, ballpark, ball_id):
                return ball_id in data

            def ball_item(self, ball_id):
                return data.get(ball_id)

        park = types.SimpleNamespace(ego=1, balls={1: None, 7: None}, DistanceBetween=lambda a, b: 30.0)
        ship = types.SimpleNamespace(type_id=3, item_id=None, owner_id=None)
        data = {7: ship}
        _install_fake_module("client_api.client.game_context", {"LiveGameContext": Context})
        nearby = _install_fake_module("client_api.client.events.nearby", {
            "NearbyWatch": Watch, "STATE_INTERVAL": 0.5, "NON_INTERACTABLE_GROUPS": set(), "ASTEROID_CATEGORY": 25,
            "object_added": "added", "object_removed": "removed"})
        self.assertTrue(apply_selected(["fix8_nearby_type_cache"])["ok"])
        watch, ctx = nearby.NearbyWatch(), Context()
        self.assertEqual(watch.step(ctx, 1.0), [])
        del data[7]  # the client drops the data, the ball stays a while
        self.assertEqual([(what, row["ball_id"]) for what, row in watch.step(ctx, 2.0)], [("removed", 7)])
        data[7] = ship
        (what, row), = watch.step(ctx, 3.0)
        self.assertEqual((what, row["ball_id"], row["item_id"], row["owner_id"]), ("added", 7, 0, 0))

    def test_fix8_and_fix9_apply_and_revert(self):
        calls = []

        class FakeCtx:
            def type_info(self, type_id):
                calls.append(type_id)
                return {"type_id": type_id}

        _install_fake_module("client_api.client.game_context", {"LiveGameContext": FakeCtx})

        now = [datetime(2026, 12, 20, 0, 0, 0)]

        class FakeSpring:
            def __init__(self):
                self._value = math.nan
                self._speed = math.nan
                self._goal = 0.25
                self._last_update = now[0]
                self.changes = []
                self._on_value_changed = self.changes.append

            def _get_time(self):
                return now[0]

            def _get_zero(self):
                return 0.0

            @property
            def goal(self):
                return self._goal

            @goal.setter
            def goal(self, v):
                self._goal = v

            def update(self):
                dt = (self._get_time() - self._last_update).total_seconds()
                self._value = self._value + dt
                self._last_update = self._get_time()

        _install_fake_module("graviton.spring_damped_value", {"SpringDampedState": FakeSpring})

        res = apply_selected(["fix8_nearby_type_cache", "fix9_spring_finite_guard"])
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(res["applied"]), 2)

        ctx = FakeCtx()
        self.assertEqual(ctx.type_info(42), {"type_id": 42})
        self.assertEqual(ctx.type_info(42), {"type_id": 42})
        self.assertEqual(len(calls), 1)

        s = FakeSpring()
        s.goal = math.inf
        self.assertEqual(s.goal, 0.25)
        now[0] += timedelta(milliseconds=16)
        s.update()
        self.assertEqual(s._value, 0.25)
        self.assertEqual(s._speed, 0.0)
        self.assertEqual(s.changes, [0.25])

        # Revert all
        for fid in list(sys._ghost_patcher["undos"].keys()):
            sys._ghost_patcher["undos"].pop(fid)()
        self.assertEqual(ctx.type_info(42), {"type_id": 42})
        self.assertEqual(len(calls), 2)

    def test_fix8b_incremental_nearby_watch_parity_and_revert(self):
        from patches.inventory_fixes import diff_nearby_ball_ids

        # 1. Pure helper test including late slimItem arrival (must NOT be permanently ignored)
        ignored = set()
        items = {2: types.SimpleNamespace(type_id=99), 3: types.SimpleNamespace(type_id=10)}
        infos = {
            99: types.SimpleNamespace(group_id=1, category_id=25),  # asteroid
            10: types.SimpleNamespace(group_id=2, category_id=6),  # ship
        }
        cur, add, rem = diff_nearby_ball_ids(
            {2, 3, 4},
            None,
            ignored,
            is_bracketable=lambda b: True,
            get_item=items.get,
            get_type_info=infos.get,
            get_distance=lambda b: float(b * 10),
            is_ignored_type=lambda i: i.category_id == 25,
        )
        self.assertEqual(cur, {3: 10})
        self.assertEqual(ignored, {2})
        self.assertEqual(add, [])
        self.assertEqual(rem, [])

        # Ball 4 now receives its slimItem; ball 3 leaves; ball 2 stays ignored
        items[4] = types.SimpleNamespace(type_id=10)
        lookups = []
        cur2, add2, rem2 = diff_nearby_ball_ids(
            {2, 4},
            cur,
            ignored,
            is_bracketable=lambda b: True,
            get_item=lambda b: (lookups.append(b), items.get(b))[1],
            get_type_info=infos.get,
            get_distance=lambda b: float(b * 10),
            is_ignored_type=lambda i: i.category_id == 25,
        )
        self.assertEqual(lookups, [4])
        self.assertEqual(cur2, {4: 10})
        self.assertEqual([(d, b) for d, b, _, _ in add2], [(40.0, 4)])
        self.assertEqual(rem2, [(3, 10)])

    def test_fix10_vec3project_viewport_cache_stops_orphan_leak_and_reverts(self):
        seen_viewports = []

        def fake_vec3project(point, viewport, *rest):
            seen_viewports.append(viewport)
            return (point[0] + viewport[2], point[1] + viewport[3], 0.5)

        geo2_mod = _install_fake_module("geo2", {"Vec3Project": fake_vec3project})

        res = apply_selected(["fix10_vec3project_viewport_cache"])
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["applied"], ["fix10_vec3project_viewport_cache"])

        # Two fresh viewport tuples with identical values must pass the exact same cached object
        r1 = geo2_mod.Vec3Project((1.0, 2.0, 3.0), (0, 0, 1024, 700, 0.0, 1.0))
        r2 = geo2_mod.Vec3Project((4.0, 5.0, 6.0), [0, 0, 1024, 700, 0.0, 1.0])
        self.assertEqual(r1, (1025.0, 702.0, 0.5))
        self.assertEqual(r2, (1028.0, 705.0, 0.5))
        self.assertIs(seen_viewports[0], seen_viewports[1])

        # Shipped exception must propagate after a single call (never called twice)
        err_calls = []

        def raising_project(point, viewport, *rest):
            err_calls.append(viewport)
            raise ValueError("bad matrix")

        sys._ghost_patcher["undos"].pop("fix10_vec3project_viewport_cache")()
        geo2_mod.Vec3Project = raising_project
        self.assertTrue(apply_selected(["fix10_vec3project_viewport_cache"])["ok"])
        with self.assertRaises(ValueError):
            geo2_mod.Vec3Project((1.0, 2.0, 3.0), (0, 0, 1024, 700, 0.0, 1.0))
        self.assertEqual(len(err_calls), 1)

        # Revert restores original function
        sys._ghost_patcher["undos"].pop("fix10_vec3project_viewport_cache")()
        self.assertIs(geo2_mod.Vec3Project, raising_project)


if __name__ == "__main__":
    unittest.main()
