"""World culture registry: equipment-slot / item-kind knowledge and adoption.

Culture is world-level shared knowledge. Agents do not 'know' an equipment
slot or item kind until it has been pioneered by SOME agent — the perception
pipeline suppresses culturally-unknown equipped items.
"""
from __future__ import annotations

from typing import Optional

from simulation.schemas import AdoptionRecord, ItemInstance, WorldCultureState


class CultureRegistry:
    """Holds and mutates the world's cultural knowledge state."""

    def __init__(self, state: WorldCultureState | None = None):
        self.state = state or WorldCultureState()

    # ------------------------------------------------------------------ knowledge
    def knows_slot(self, slot: str) -> bool:
        return slot in self.state.known_equipment_slots

    def knows_kind(self, kind: str) -> bool:
        return kind in self.state.known_item_kinds

    # ------------------------------------------------------------------ pioneering
    def pioneer_equipment(self, agent_id: str, tick: int,
                          slot: str, item: ItemInstance) -> bool:
        """Register a never-before-seen equipment slot (and its item kind).

        Returns True if this call PIONEERED the slot (first ever); False if
        the slot was already known (adoption path, not pioneering).
        Only the first pioneer populates the AdoptionRecord.
        """
        if slot in self.state.known_equipment_slots:
            return False
        self.state.known_equipment_slots.add(slot)
        self.state.known_item_kinds.add(item.kind)
        self.state.item_adoption[item.kind] = AdoptionRecord(
            first_pioneer=agent_id, first_tick=tick,
            adopt_agent_ids={agent_id})
        return True

    def record_adoption(self, agent_id: str, tick: int, kind: str) -> None:
        """Update adoption records when an agent uses an ALREADY-KNOWN kind.

        The first-adopter record is preserved (first_pioneer/first_tick are
        immutable); subsequent adopters join adopt_agent_ids.
        """
        rec = self.state.item_adoption.get(kind)
        if rec is not None:
            rec.adopt_agent_ids.add(agent_id)
        else:
            # kind known but no record yet (e.g. seeded knowledge): create one
            self.state.item_adoption[kind] = AdoptionRecord(
                first_pioneer=agent_id, first_tick=tick, adopt_agent_ids={agent_id})

    # ------------------------------------------------------------------ stats
    def adoption_stats(self) -> list[dict]:
        """Adoption statistics for orchestrator notable_highlights.

        Returns one dict per pioneered item kind:
        {kind, first_pioneer, first_tick, adopters: sorted list, adopter_count}.
        """
        return [
            {
                "kind": kind,
                "first_pioneer": rec.first_pioneer,
                "first_tick": rec.first_tick,
                "adopters": sorted(rec.adopt_agent_ids),
                "adopter_count": len(rec.adopt_agent_ids),
            }
            for kind, rec in sorted(self.state.item_adoption.items())
        ]

    def to_dict(self) -> dict:
        return {
            "known_equipment_slots": sorted(self.state.known_equipment_slots),
            "known_item_kinds": sorted(self.state.known_item_kinds),
            "item_adoption": {
                k: {"first_pioneer": v.first_pioneer, "first_tick": v.first_tick,
                    "adopters": sorted(v.adopt_agent_ids)}
                for k, v in self.state.item_adoption.items()
            },
        }
