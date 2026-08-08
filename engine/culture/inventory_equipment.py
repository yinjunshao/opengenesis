"""Inventory & equipment helpers + item decay tick logic.

Operates on AgentRuntimeState.inventory / .visible_equipment and the world's
ground-object store (uid -> WorldObject). All functions are pure helpers —
they never raise on invalid input; they return (ok: bool, message: str).
"""
from __future__ import annotations

import uuid
from typing import Optional

from simulation.schemas import (
    AgentRuntimeState,
    ItemInstance,
    WorldObject,
)

MAX_WEIGHT_REJECT_MSG = "over max weight"


# ------------------------------------------------------------------ inventory
def make_item(kind: str, display_name: str, visual_descriptor: str,
              weight: float = 0.5, is_wearable: bool = False,
              organic_decay_rate: float = 0.0,
              invented_by_agent: Optional[str] = None,
              invented_tick: Optional[int] = None,
              uid: Optional[str] = None) -> ItemInstance:
    """Construct a fresh ItemInstance with a unique uid."""
    return ItemInstance(
        uid=uid or uuid.uuid4().hex[:12],
        kind=kind, display_name=display_name,
        visual_descriptor=visual_descriptor,
        is_wearable=is_wearable, can_hold=True,
        weight=max(0.0, weight),
        organic_decay_rate=max(0.0, organic_decay_rate),
        invented_by_agent=invented_by_agent,
        invented_tick=invented_tick,
        decay_progress=0.0,
    )


def add_item(rt: AgentRuntimeState, item: ItemInstance) -> tuple[bool, str]:
    """Add item to inventory; enforce max_weight; reject over-weight adds."""
    new_weight = rt.weight() + item.weight
    if new_weight > rt.inventory_max_weight + 1e-9:
        return False, MAX_WEIGHT_REJECT_MSG
    rt.inventory.append(item)
    rt.inventory_current_weight = rt.weight()
    return True, "ok"


def remove_item(rt: AgentRuntimeState, item_uid: str) -> tuple[bool, ItemInstance | None]:
    """Remove item by uid from inventory; returns (ok, item)."""
    for i, item in enumerate(rt.inventory):
        if item.uid == item_uid:
            del rt.inventory[i]
            rt.inventory_current_weight = rt.weight()
            return True, item
    return False, None


def get_item(rt: AgentRuntimeState, item_uid: str) -> ItemInstance | None:
    for item in rt.inventory:
        if item.uid == item_uid:
            return item
    return None


def find_item_by_kind(rt: AgentRuntimeState, kind: str) -> ItemInstance | None:
    for item in rt.inventory:
        if item.kind == kind:
            return item
    return None


# ------------------------------------------------------------------ equipment
def equip_item(rt: AgentRuntimeState, item_uid: str,
               slot: str) -> tuple[bool, str]:
    """Move an inventory item into visible_equipment[slot].

    If an item already occupies the slot it is swapped back into inventory.
    Returns (ok, message). The caller (lifecycle resolver) handles culture
    pioneering BEFORE calling this, via CultureRegistry.
    """
    item = get_item(rt, item_uid)
    if item is None:
        return False, f"no item {item_uid} in inventory"
    if not item.is_wearable:
        return False, f"item {item.kind} is not wearable"
    # swap out existing occupant back into inventory (no weight change)
    old = rt.visible_equipment.get(slot)
    if old is not None:
        rt.visible_equipment[slot] = None
        add_item(rt, old)
    remove_item(rt, item_uid)
    rt.visible_equipment[slot] = item
    return True, f"equipped {item.display_name} to {slot}"


def unequip_item(rt: AgentRuntimeState, slot: str) -> tuple[bool, str]:
    """Move visible_equipment[slot] item back into inventory."""
    item = rt.visible_equipment.get(slot)
    if item is None:
        return False, f"slot {slot} is empty"
    ok, msg = add_item(rt, item)
    if not ok:
        return False, msg  # inventory full — keep equipped
    rt.visible_equipment[slot] = None
    return True, f"unequipped {item.display_name} from {slot}"


# ------------------------------------------------------------------ ground objects
def place_on_ground(world_objects: dict, item: ItemInstance, position: dict[str, float],
                    placed_by: Optional[str], placed_tick: int,
                    footprint_radius: float = 0.5) -> WorldObject:
    """Register an item on the ground; returns the WorldObject."""
    obj = WorldObject(uid=item.uid, position=position, item=item,
                      footprint_radius=footprint_radius,
                      placed_by=placed_by, placed_tick=placed_tick)
    world_objects[obj.uid] = obj
    return obj


def remove_from_ground(world_objects: dict, uid: str) -> WorldObject | None:
    return world_objects.pop(uid, None)


# ------------------------------------------------------------------ decay
def decay_items(rt: AgentRuntimeState, world_objects: dict,
                enabled: bool = True) -> list[dict]:
    """Advance organic decay for inventory items AND ground world_objects.

    decay_progress += organic_decay_rate each tick; destroyed at >= 1.0.
    Durable items (organic_decay_rate == 0) never rot.
    Returns a list of decay events: [{"where": ..., "uid": ..., "kind": ...}]
    """
    if not enabled:
        return []
    events: list[dict] = []
    # inventory items
    survivors: list[ItemInstance] = []
    for item in rt.inventory:
        if item.organic_decay_rate > 0:
            item.decay_progress = round(
                min(1.0, item.decay_progress + item.organic_decay_rate), 6)
            if item.decay_progress >= 1.0:
                events.append({"where": "inventory", "uid": item.uid,
                               "kind": item.kind})
                continue  # destroyed
        survivors.append(item)
    rt.inventory = survivors
    rt.inventory_current_weight = rt.weight()
    # ground objects
    for uid in [u for u, obj in world_objects.items() if obj.item.organic_decay_rate > 0]:
        obj = world_objects[uid]
        obj.item.decay_progress = round(
            min(1.0, obj.item.decay_progress + obj.item.organic_decay_rate), 6)
        if obj.item.decay_progress >= 1.0:
            events.append({"where": "ground", "uid": uid, "kind": obj.item.kind})
            del world_objects[uid]
    return events


def inventory_summary(rt: AgentRuntimeState) -> list[dict]:
    """Compact per-item audit summary (kind/uid/decay — no private details)."""
    return [{"uid": i.uid, "kind": i.kind,
             "decay_progress": i.decay_progress} for i in rt.inventory]


def inventory_full(rt: AgentRuntimeState) -> list[dict]:
    """DEBUG-ONLY full inventory serialization (transcript flag only)."""
    return [i.model_dump() for i in rt.inventory]


def visible_equipment_summary(rt: AgentRuntimeState) -> dict[str, Optional[str]]:
    """Public equipment slots -> item kind (None = empty slot)."""
    return {slot: (item.kind if item else None)
            for slot, item in rt.visible_equipment.items()}
