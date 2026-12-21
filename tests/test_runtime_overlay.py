"""Unit tests for the revertable runtime overlay in runtime/apply_fixes.py."""

from __future__ import annotations

import gc
import math
import sys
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

    def test_fix1_apply_idempotent_and_revert(self):
        class FakeCont:
            def __init__(self):
                self.items = [types.SimpleNamespace(itemID=10)]
                self.updated = []
                self.refreshes = 0

            def UpdateItem(self, rec):
                self.updated.append(rec.itemID)

            def Refresh(self):
                self.refreshes += 1

            def OnVariantDetailsChanged(self, itemIDs):
                self.Refresh()

        _install_fake_module("eve.client.script.ui.shared.container", {"_InvContBase": FakeCont})

        c = FakeCont()
        c.OnVariantDetailsChanged([10])
        self.assertEqual(c.refreshes, 1)

        res1 = apply_selected(["fix1_container_inplace"])
        self.assertTrue(res1["ok"])
        self.assertEqual(res1["applied"], ["fix1_container_inplace"])

        res2 = apply_selected(["fix1_container_inplace"])
        self.assertEqual(res2["already_active"], ["fix1_container_inplace"])

        c.OnVariantDetailsChanged([10])
        self.assertEqual(c.refreshes, 1)
        self.assertEqual(c.updated, [10])

        sys._ghost_patcher["undos"].pop("fix1_container_inplace")()
        c.OnVariantDetailsChanged([10])
        self.assertEqual(c.refreshes, 2)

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

        res = apply_selected(["fix8_nearby_type_cache", "fix9_spring_finite_guard", "fix7_gc_freeze"])
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(res["applied"]), 3)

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
        gc.unfreeze()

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

    def test_fix11_modules_frame_cache_invalidation_isolation_and_revert(self):
        from patches.inventory_fixes import FrameCachedModules

        # 1. Pure helper checks
        clock = [100.0]
        cur_creation = [1]
        fetches = []

        def fetch():
            fetches.append((cur_creation[0], clock[0]))
            return [f"mod_{cur_creation[0]}_{len(fetches)}"]

        cached = FrameCachedModules(fetch, lambda: cur_creation[0], ttl=0.015, clock=lambda: clock[0])
        a = cached()
        b = cached()
        self.assertEqual(a, b)
        self.assertIsNot(a, b)
        self.assertEqual(len(fetches), 1)
        a.append("mutated")
        self.assertEqual(cached(), ["mod_1_1"])
        clock[0] += 0.020
        self.assertEqual(cached(), ["mod_1_2"])
        self.assertEqual(len(fetches), 2)
        cur_creation[0] = 2
        self.assertEqual(cached(), ["mod_2_3"])
        cached.invalidate()
        self.assertEqual(cached(), ["mod_2_4"])

        # 2. Runtime overlay check (keeps _issue as staticmethod, clears cache on _issue, restores on undo)
        mod_calls = []
        issue_calls = []
        active_id = [10]

        class FakeCreationSvc:
            def get_active_creation(self):
                return types.SimpleNamespace(item_id=active_id[0])

        class FakeCtx:
            def _service(self, name):
                return FakeCreationSvc()

            def modules(self):
                mod_calls.append(active_id[0])
                return [f"m{len(mod_calls)}"]

            @staticmethod
            def _issue(verb, *args):
                issue_calls.append((verb, args))
                return "ok"

        _install_fake_module("client_api.client.game_context", {"LiveGameContext": FakeCtx})

        res = apply_selected(["fix11_modules_frame_cache"])
        self.assertTrue(res["ok"], res)
        self.assertIsInstance(FakeCtx.__dict__["_issue"], staticmethod)

        ctx = FakeCtx()
        r1 = ctx.modules()
        r2 = ctx.modules()
        self.assertEqual(r1, r2)
        self.assertIsNot(r1, r2)
        self.assertEqual(len(mod_calls), 1)

        # Caller mutation must not leak into cache
        r1.append("dirty")
        self.assertEqual(ctx.modules(), ["m1"])

        # Creation switch forces recompute
        active_id[0] = 20
        self.assertEqual(ctx.modules(), ["m2"])
        self.assertEqual(len(mod_calls), 2)

        # _issue invalidates cache immediately
        self.assertEqual(FakeCtx._issue("activate", 1), "ok")
        self.assertEqual(ctx._issue("activate", 2), "ok")
        self.assertEqual(len(issue_calls), 2)
        self.assertEqual(ctx.modules(), ["m3"])
        self.assertEqual(len(mod_calls), 3)

        # Revert restores original methods and staticmethod descriptor
        sys._ghost_patcher["undos"].pop("fix11_modules_frame_cache")()
        self.assertIsInstance(FakeCtx.__dict__["_issue"], staticmethod)
        self.assertEqual(ctx.modules(), ["m4"])
        self.assertEqual(ctx.modules(), ["m5"])
        self.assertEqual(len(mod_calls), 5)


if __name__ == "__main__":
    unittest.main()
