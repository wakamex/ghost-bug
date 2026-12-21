"""Revertable runtime memory-only overlay for EVE Frontier Cycle 8 (Stillness build 3869583).

Each fix patches loaded Python attributes in memory and registers an exact `undo()` callback
under `sys._ghost_patcher["undos"][fix_id]`, so `ghost-patcher revert` restores every original
method cleanly without restarting the process. Redistributes no game files, bytecode, or assets.
"""

from __future__ import annotations

import gc
import math
import sys
import time
from typing import Any


def _registry() -> dict[str, Any]:
    reg = getattr(sys, "_ghost_patcher", None)
    if reg is None:
        reg = {"undos": {}, "meta": {}}
        setattr(sys, "_ghost_patcher", reg)
    return reg


def _apply_fix1_container_inplace():
    from eve.client.script.ui.shared import container

    try:
        from eve.client.script.ui.shared.inventory import item_columns
    except Exception:
        item_columns = None

    shipped = container._InvContBase.OnVariantDetailsChanged

    def OnVariantDetailsChanged(self, itemIDs):
        if not itemIDs:
            return
        wanted = set(itemIDs)
        items = getattr(self, "items", None) or ()
        shown = [rec for rec in items if rec is not None and rec.itemID in wanted]
        if not shown:
            return
        try:
            for rec in shown:
                self.UpdateItem(rec)
            if item_columns is not None:
                scroll = getattr(self, "scroll", None)
                sr = getattr(scroll, "sr", None)
                nodes = getattr(sr, "nodes", None) or ()
                by_id = {rec.itemID: rec for rec in shown}
                for entry in nodes:
                    entry_item = getattr(entry, "item", None)
                    if entry_item is None:
                        continue
                    rec = by_id.get(getattr(entry_item, "itemID", None))
                    if rec is not None and not getattr(entry, "panel", None):
                        try:
                            entry.label = item_columns.GetItemLabel(rec, entry, 0)
                        except Exception:
                            pass
        except Exception:
            self.Refresh()

    container._InvContBase.OnVariantDetailsChanged = OnVariantDetailsChanged

    def undo():
        container._InvContBase.OnVariantDetailsChanged = shipped

    return undo


def _apply_fix2_invcache_pure_moves():
    from eve.client.script.environment import invCache as module
    from eve.common.lib import appConst as const
    from neotype.client import variantdetails

    shipped = module.invCache.OnItemChange
    pure_move = frozenset((const.ixLocationID, const.ixFlag))

    def OnItemChange(self, item, change, location):
        try:
            if change and set(change).issubset(pure_move) and variantdetails.is_neotype(item.typeID):
                real_mark_stale = variantdetails.mark_stale
                variantdetails.mark_stale = lambda _item_id: None
                try:
                    return shipped(self, item, change, location)
                finally:
                    variantdetails.mark_stale = real_mark_stale
        except Exception:
            pass
        return shipped(self, item, change, location)

    module.invCache.OnItemChange = OnItemChange

    def undo():
        module.invCache.OnItemChange = shipped

    return undo


def _apply_fix3_memoized_densities():
    from frontier.inventory.client import network_inventory as module

    shipped = module._variant_densities
    known: dict[Any, Any] = {}

    def _variant_densities(variant_ids):
        try:
            ordered = list(variant_ids)
            unseen = []
            seen_unseen = set()
            for vid in ordered:
                if vid not in known and vid not in seen_unseen:
                    seen_unseen.add(vid)
                    unseen.append(vid)
            if unseen:
                fetched = shipped(unseen)
                for vid in unseen:
                    if vid in fetched:
                        known[vid] = fetched[vid]
            return {vid: known[vid] for vid in ordered if vid in known}
        except Exception:
            return shipped(variant_ids)

    module._variant_densities = _variant_densities

    def undo():
        module._variant_densities = shipped
        known.clear()

    return undo


def _get_live_invcache():
    try:
        from carbon.common.script.sys.serviceManager import ServiceManager

        sm = ServiceManager.Instance()
        return sm.GetService("invCache")
    except Exception:
        pass
    import builtins

    sm = getattr(builtins, "sm", None)
    if sm is not None:
        return sm.GetService("invCache")
    raise RuntimeError("Could not locate invCache service")


def _apply_fix4_shared_cargo_view():
    from frontier.creation.client.containers import cargo

    cache = _get_live_invcache()
    shipped = cargo.creation_cargo_view
    views: dict[Any, Any] = {}

    def _clone_view(val):
        if isinstance(val, list):
            return list(val)
        if isinstance(val, tuple):
            return tuple(list(x) if isinstance(x, list) else x for x in val)
        return val

    def creation_cargo_view(creation):
        try:
            if creation is None:
                return shipped(creation)
            key = (creation.item_id, tuple(sorted(creation.modules)))
            if key not in views:
                views[key] = shipped(creation)
            return _clone_view(views[key])
        except Exception:
            return shipped(creation)

    patched_mods = []
    for mod in list(sys.modules.values()):
        if mod is not None and getattr(mod, "creation_cargo_view", None) is shipped:
            setattr(mod, "creation_cargo_view", creation_cargo_view)
            patched_mods.append(mod)

    hooked = {}
    for name in ("OnItemChange", "OnItemsChanged", "OnCapacityChange", "OnSessionChanged"):
        orig = getattr(cache, name, None)
        if orig is None:
            continue

        def forget_then(*args, _orig=orig, **kwargs):
            views.clear()
            return _orig(*args, **kwargs)

        hooked[name] = orig
        setattr(cache, name, forget_then)

    def undo():
        for mod in patched_mods:
            if getattr(mod, "creation_cargo_view", None) is creation_cargo_view:
                setattr(mod, "creation_cargo_view", shipped)
        for name, orig in hooked.items():
            setattr(cache, name, orig)
        views.clear()

    return undo


def _apply_fix5_parallel_cargo_prefetch():
    import inventorycommon.const as inv_const
    import uthread
    from frontier.creation.client.containers import cargo

    cache = _get_live_invcache()
    shipped_view = cargo.creation_cargo_view
    shipped_items = cargo.creation_cargo_items

    def warm(container_id, with_capacity):
        try:
            inv = cache.GetInventoryFromId(container_id)
            if with_capacity:
                _ = inv.typeID
            inv.List(flag=inv_const.flagCargo)
        except Exception:
            return False
        return True

    def prefetch(creation, with_capacity):
        if creation is None:
            return
        invs = getattr(cache, "inventories", {})
        ready = {
            key[0]
            for key, inv in invs.items()
            if inv_const.flagCargo in getattr(inv, "listed", ())
            and (not with_capacity or getattr(inv, "_typeID", None) is not None)
        }
        missing = [cid for cid in cargo.container_ids(creation) if cid not in ready]
        if len(missing) > 1:
            uthread.parallel([(warm, (cid, with_capacity)) for cid in missing])

    def creation_cargo_view(creation):
        prefetch(creation, True)
        return shipped_view(creation)

    def creation_cargo_items(ship_id):
        prefetch(cargo.active_creation(ship_id), False)
        return shipped_items(ship_id)

    patched = []
    for mod in list(sys.modules.values()):
        if mod is None:
            continue
        for name, repl, orig in (
            ("creation_cargo_view", creation_cargo_view, shipped_view),
            ("creation_cargo_items", creation_cargo_items, shipped_items),
        ):
            if getattr(mod, name, None) is orig:
                setattr(mod, name, repl)
                patched.append((mod, name, repl, orig))

    def undo():
        for mod, name, repl, orig in patched:
            if getattr(mod, name, None) is repl:
                setattr(mod, name, orig)

    return undo


def _apply_fix6_dchem_keep_descriptions():
    from frontier.digitalchemistry.client.controller import RecipePageController as C

    shipped_item = C.OnItemChanged
    shipped_var = C.OnVariantDetailsChanged

    def OnItemChanged(self, item, change, location):
        try:
            self._reachable_items = None
            self._candidates.pop(getattr(item, "itemID", None), None)
            self._items_changed()
        except Exception:
            shipped_item(self, item, change, location)

    def OnVariantDetailsChanged(self, item_ids=None):
        try:
            if item_ids is None:
                self._candidates = {}
            else:
                for item_id in item_ids:
                    self._candidates.pop(item_id, None)
            self._items_changed()
        except Exception:
            shipped_var(self, item_ids)

    C.OnItemChanged = OnItemChanged
    C.OnVariantDetailsChanged = OnVariantDetailsChanged

    def undo():
        C.OnItemChanged = shipped_item
        C.OnVariantDetailsChanged = shipped_var

    return undo


def _apply_fix7_gc_freeze():
    # Freeze current generations immediately without triggering a full gen2 gc.collect(),
    # which would fault paged-out memory back in on long-running sessions.
    gc.freeze()

    def undo():
        gc.unfreeze()

    return undo


def _apply_fix8_nearby_type_cache():
    from client_api.client.game_context import LiveGameContext

    shipped = LiveGameContext.type_info
    cache: dict[Any, Any] = {}

    def type_info(self, type_id):
        try:
            info = cache.get(type_id)
            if info is None:
                info = cache[type_id] = shipped(self, type_id)
            return info
        except Exception:
            return shipped(self, type_id)

    LiveGameContext.type_info = type_info

    def undo():
        LiveGameContext.type_info = shipped
        cache.clear()

    return undo


def _apply_fix9_spring_finite_guard():
    from graviton.spring_damped_value import SpringDampedState

    shipped_update = SpringDampedState.update
    shipped_goal = SpringDampedState.goal

    def _is_finite(val):
        if isinstance(val, tuple):
            return all(math.isfinite(x) for x in val)
        return math.isfinite(val)

    def update(self):
        try:
            if not _is_finite(self._value) or not _is_finite(self._speed):
                fallback = self._goal if _is_finite(self._goal) else self._get_zero()
                self._value = fallback
                self._speed = self._get_zero()
                self._last_update = None
                if self._on_value_changed:
                    self._on_value_changed(self._value)
                return
            if self._last_update is not None:
                dt = self._get_time() - self._last_update
                if dt.total_seconds() <= 0:
                    self._last_update = self._get_time()
                    return
            shipped_update(self)
            if not (_is_finite(self._value) and _is_finite(self._speed)):
                fallback = self._goal if _is_finite(self._goal) else self._get_zero()
                self._value = fallback
                self._speed = self._get_zero()
                self._last_update = None
                if self._on_value_changed:
                    self._on_value_changed(self._value)
        except Exception:
            shipped_update(self)

    def set_goal(self, value):
        try:
            if _is_finite(value):
                shipped_goal.fset(self, value)
        except Exception:
            shipped_goal.fset(self, value)

    SpringDampedState.update = update
    SpringDampedState.goal = property(shipped_goal.fget, set_goal)

    def undo():
        SpringDampedState.update = shipped_update
        SpringDampedState.goal = shipped_goal

    return undo


FIX_APPLIERS = {
    "fix1_container_inplace": _apply_fix1_container_inplace,
    "fix2_invcache_pure_moves": _apply_fix2_invcache_pure_moves,
    "fix3_memoized_densities": _apply_fix3_memoized_densities,
    "fix4_shared_cargo_view": _apply_fix4_shared_cargo_view,
    "fix5_parallel_cargo_prefetch": _apply_fix5_parallel_cargo_prefetch,
    "fix6_dchem_keep_descriptions": _apply_fix6_dchem_keep_descriptions,
    "fix7_gc_freeze": _apply_fix7_gc_freeze,
    "fix8_nearby_type_cache": _apply_fix8_nearby_type_cache,
    "fix9_spring_finite_guard": _apply_fix9_spring_finite_guard,
}


def apply_selected(fix_ids: list[str]) -> dict[str, Any]:
    reg = _registry()
    undos = reg["undos"]
    meta = reg["meta"]
    applied = []
    already_active = []
    errors = {}

    for fid in fix_ids:
        if fid in undos:
            already_active.append(fid)
            continue
        applier = FIX_APPLIERS.get(fid)
        if applier is None:
            errors[fid] = f"unknown fix id: {fid}"
            continue
        try:
            undo_fn = applier()
            undos[fid] = undo_fn
            meta[fid] = {"applied_at": time.time()}
            applied.append(fid)
        except Exception as exc:
            errors[fid] = f"{type(exc).__name__}: {exc}"

    return {
        "ok": len(errors) == 0,
        "applied": applied,
        "already_active": already_active,
        "active_total": sorted(undos.keys()),
        "errors": errors,
    }
