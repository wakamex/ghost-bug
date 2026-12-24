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


def _replace_everywhere(name, shipped, new):
    """Puts `new` into every loaded module that holds the shipped function under this name, and returns the undo"""
    holders = [mod for mod in list(sys.modules.values()) if getattr(mod, name, None) is shipped]
    for mod in holders:
        setattr(mod, name, new)

    def undo():
        for mod in holders:
            if getattr(mod, name, None) is new:
                setattr(mod, name, shipped)

    return undo


def _apply_fix1_container_inplace():
    """A stack that changes is redrawn where it is shown, instead of the whole window being rebuilt

    One pass over the icons or rows serves any number of stacks. The client's UpdateItem goes through the hold for each
    stack. In the icon view it also takes the icon's position for the item's: during a refresh the two differ, and it
    then puts the stack into the next free slot, where it shows a second time.
    """
    import blue
    from eve.client.script.ui.shared import container
    from eve.client.script.ui.shared.inventory import item_columns

    base = container._InvContBase
    shipped = base.OnVariantDetailsChanged, base.UpdateItem

    def redraw(self, recs):
        if self.refreshingView:  # it may be past these stacks already: the client repeats it when it ends
            self.reRefreshView = True
            return
        try:
            nodes = [node for row in self.scroll.sr.nodes for node in row.get("internalNodes") or (row,)
                     if node is not None and node.get("item") is not None and node.item.itemID in recs]
            for at, node in enumerate(nodes):
                if at:
                    blue.pyos.BeNice()
                if self.destroyed:
                    return
                if node.viewMode != self.viewMode:  # the view is being changed, which makes new nodes
                    return
                data = self.GetItemData(recs[node.item.itemID], self.scroll.sr.id)
                del data["__guid__"]  # the node keeps its class
                node.update(data, label=None)
                panel = node.get("panel")
                if panel and not panel.destroyed and panel.sr.node is node:
                    panel.Load(node)
                elif self.viewMode != container.VIEWMODE_ICONS:
                    node.label = item_columns.GetItemLabel(node.item, node, 0)
        except Exception:
            self.Refresh()

    def OnVariantDetailsChanged(self, itemIDs):
        wanted = set(itemIDs or ())
        recs = {rec.itemID: rec for rec in getattr(self, "items", None) or () if rec is not None and rec.itemID in wanted}
        if not recs:
            return
        if type(self).UpdateItem is UpdateItem:
            redraw(self, recs)
        else:  # a hold that draws its changes in a way of its own
            for rec in recs.values():
                self.UpdateItem(rec)

    def UpdateItem(self, rec, *etc):
        for at, known in enumerate(self.items):
            if known is not None and known.itemID == rec.itemID:
                self.items[at] = rec
                break
        redraw(self, {rec.itemID: rec})

    base.OnVariantDetailsChanged, base.UpdateItem = OnVariantDetailsChanged, UpdateItem

    def undo():
        base.OnVariantDetailsChanged, base.UpdateItem = shipped

    return undo


def _apply_fix2_invcache_pure_moves():
    """A stack that only changes its place keeps its known quantity and properties instead of having them fetched again

    Every item event has a microthread of its own, so the handling of many moves overlaps, in any order.
    """
    from eve.client.script.environment import invCache as module
    from eve.common.lib import appConst as const
    from neotype.client import variantdetails

    shipped, shipped_mark = module.invCache.OnItemChange, variantdetails.mark_stale
    pure_move = frozenset((const.ixLocationID, const.ixFlag))
    moving = set()  # stacks whose move is being handed to the shipped handler, which marks them stale first thing

    def mark_stale(item_id):
        if item_id in moving:
            moving.discard(item_id)
        else:
            shipped_mark(item_id)

    def OnItemChange(self, item, change, location):
        if change and pure_move.issuperset(change):
            moving.add(item.itemID)
        try:
            return shipped(self, item, change, location)
        finally:
            moving.discard(item.itemID)

    variantdetails.mark_stale = mark_stale
    module.invCache.OnItemChange = OnItemChange

    def undo():
        module.invCache.OnItemChange = shipped
        variantdetails.mark_stale = shipped_mark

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
        except Exception:
            return shipped(variant_ids)
        if unseen:
            fetched = shipped(unseen)
            for vid in unseen:
                if vid in fetched:
                    known[vid] = fetched[vid]
        return {vid: known[vid] for vid in ordered if vid in known}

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
    """The view of the ship's cargo is read once after each change instead of once per listener

    A view holds each stack's place, quantity and volume and each container's room.
    """
    from eve.client.script.environment import invCache as module
    from frontier.creation.client.containers import cargo
    from neotype.client import variantdetails

    shipped = cargo.creation_cargo_view
    views: dict[Any, Any] = {}
    changes, active = 0, True

    def _clone_view(val):
        if isinstance(val, list):
            return list(val)
        if isinstance(val, tuple):
            return tuple(list(x) if isinstance(x, list) else x for x in val)
        return val

    def creation_cargo_view(creation):
        if creation is None or not active:  # another fix may still call this one after its undo
            return shipped(creation)
        try:
            key = (creation.item_id, tuple(sorted(creation.modules)))
        except Exception:
            return shipped(creation)
        if key not in views:
            before = changes
            view = shipped(creation)  # can wait for the server
            if changes != before:
                return view
            views[key] = view
        return _clone_view(views[key])

    def forget_after(shipped_change):
        def changed(*args, **kwargs):
            nonlocal changes
            try:
                return shipped_change(*args, **kwargs)
            finally:
                changes += 1
                views.clear()

        return changed

    hooked = [
        (owner, name, getattr(owner, name))
        for owner, name in (
            (module.invCacheContainer, "_ProcessItemChange"),  # a stack came, went or changed
            (variantdetails, "put_many"),  # quantities and densities arrived
            (module.invCache, "OnCapacityChange"),
            (module.invCache, "InvalidateLocationCache"),
            (module.invCache, "InvalidateCache"),
        )
    ]
    undo_view = _replace_everywhere("creation_cargo_view", shipped, creation_cargo_view)
    for owner, name, orig in hooked:
        setattr(owner, name, forget_after(orig))

    def undo():
        nonlocal active
        active = False
        undo_view()
        for owner, name, orig in hooked:
            setattr(owner, name, orig)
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


def _apply_fix8_nearby_type_cache():
    from client_api.client.game_context import LiveGameContext

    shipped_ti = LiveGameContext.type_info
    cache: dict[Any, Any] = {}

    def type_info(self, type_id):
        try:
            info = cache.get(type_id)
        except Exception:
            return shipped_ti(self, type_id)
        if info is None:
            info = shipped_ti(self, type_id)
            try:
                cache[type_id] = info
            except Exception:
                pass
        return info

    LiveGameContext.type_info = type_info

    # Also upgrade NearbyWatch.step to incremental ball-ID set diff over ballpark.balls
    # when client_api.client.events.nearby is available, falling back cleanly on any error.
    nearby_mod = None
    shipped_step = None
    try:
        from client_api.client.events import nearby as nearby_mod

        shipped_step = nearby_mod.NearbyWatch.step

        def step(self, ctx, now):
            try:
                if now < self.next_read:
                    return []
                self.next_read = now + nearby_mod.STATE_INTERVAL
                ballpark = ctx._ego_ballpark() if ctx.ballpark_current() else None
                system_id = ctx.solar_system_id()
                if ballpark is None:
                    self.known = None
                    self._ignored_balls = set()
                    self.system_id = None
                    return []
                balls_map = getattr(ballpark, "balls", None)
                ego_id = getattr(ballpark, "ego", None)
                if balls_map is None or ego_id is None:
                    self.next_read = now
                    return shipped_step(self, ctx, now)
                if system_id != self.system_id:
                    self.known = None
                    self._ignored_balls = set()
                    self.system_id = system_id

                live_ids = {bid for bid in balls_map if bid > 0 and bid != ego_id}
                ignored = getattr(self, "_ignored_balls", None)
                if ignored is None:
                    ignored = self._ignored_balls = set()
                ignored &= live_ids

                prev_known = self.known
                if prev_known is None:
                    current = {}
                    for bid in live_ids:
                        if not ctx._bracketable(ballpark, bid):
                            continue
                        item = ctx.ball_item(bid)
                        if item is None:
                            continue
                        info = ctx.type_info(item.type_id)
                        if (
                            info.group_id in nearby_mod.NON_INTERACTABLE_GROUPS
                            or info.category_id == nearby_mod.ASTEROID_CATEGORY
                        ):
                            ignored.add(bid)
                            continue
                        current[bid] = item.type_id
                    self.known = current
                    return []

                # An object is gone as soon as the client drops its data, which can be before its ball goes.
                current = {bid: tid for bid, tid in prev_known.items() if bid in live_ids and ctx._bracketable(ballpark, bid)}
                added = []
                for bid in live_ids - prev_known.keys() - ignored:
                    if not ctx._bracketable(ballpark, bid):
                        continue
                    item = ctx.ball_item(bid)
                    if item is None:
                        continue
                    info = ctx.type_info(item.type_id)
                    if (
                        info.group_id in nearby_mod.NON_INTERACTABLE_GROUPS
                        or info.category_id == nearby_mod.ASTEROID_CATEGORY
                    ):
                        ignored.add(bid)
                        continue
                    try:
                        surface = float(ballpark.DistanceBetween(ego_id, bid))
                    except Exception:
                        continue
                    current[bid] = item.type_id
                    added.append((surface, bid, item, info))

                self.known = current
                added.sort(key=lambda row: row[1])
                fired = [
                    (
                        nearby_mod.object_added,
                        {
                            "ball_id": bid,
                            "item_id": item.item_id or 0,
                            "type_id": item.type_id,
                            "type_name": info.type_name,
                            "group_name": info.group_name,
                            "category_name": info.category_name,
                            "owner_id": item.owner_id or 0,
                            "distance": float(surface),
                        },
                    )
                    for surface, bid, item, info in added
                ]
                for bid, tid in sorted(prev_known.items()):
                    if bid not in current:
                        fired.append(
                            (
                                nearby_mod.object_removed,
                                {
                                    "ball_id": bid,
                                    "type_id": tid,
                                    "type_name": ctx.type_info(tid).type_name,
                                },
                            )
                        )
                return fired
            except Exception:
                self.next_read = now
                return shipped_step(self, ctx, now)

        nearby_mod.NearbyWatch.step = step
    except Exception:
        nearby_mod = None
        shipped_step = None

    def undo():
        LiveGameContext.type_info = shipped_ti
        if nearby_mod is not None and shipped_step is not None:
            nearby_mod.NearbyWatch.step = shipped_step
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


def _apply_fix10_vec3project_viewport_cache():
    import geo2

    shipped = geo2.Vec3Project
    cache: dict[tuple[Any, ...], tuple[Any, ...]] = {}
    limit = 64

    def Vec3Project(point, viewport, *rest):
        held = viewport
        try:
            key = tuple(viewport)
            cached = cache.get(key)
            if cached is None:
                if len(cache) >= limit:
                    cache.clear()
                cached = cache[key] = key
            held = cached
        except Exception:
            held = viewport
        return shipped(point, held, *rest)

    geo2.Vec3Project = Vec3Project

    def undo():
        geo2.Vec3Project = shipped
        cache.clear()

    return undo


FIX_APPLIERS = {
    "fix1_container_inplace": _apply_fix1_container_inplace,
    "fix2_invcache_pure_moves": _apply_fix2_invcache_pure_moves,
    "fix3_memoized_densities": _apply_fix3_memoized_densities,
    "fix4_shared_cargo_view": _apply_fix4_shared_cargo_view,
    "fix5_parallel_cargo_prefetch": _apply_fix5_parallel_cargo_prefetch,
    "fix6_dchem_keep_descriptions": _apply_fix6_dchem_keep_descriptions,
    "fix8_nearby_type_cache": _apply_fix8_nearby_type_cache,
    "fix9_spring_finite_guard": _apply_fix9_spring_finite_guard,
    "fix10_vec3project_viewport_cache": _apply_fix10_vec3project_viewport_cache,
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
