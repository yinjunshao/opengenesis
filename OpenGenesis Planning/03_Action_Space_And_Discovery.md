# 03 — Action Space & Discovery

**Builds on:** GrokPlan §1B (structured action space) · Feeds: 02 (every action runs the engine), 05 (world mutations).

The whole game is *doing things*, and the whole drama is *discovering things*. This doc defines the space precisely enough that emergence is a designed mechanic, not a hope.

---

## 1. Action schema (every action is a record)

```jsonc
{
  "id": "hunt_deer_with_bow",
  "family": "combat",                    // see §2
  "params": { "target": "entity_ref", "weapon": "item_ref" },
  "costs": { "time": 20, "energy": 12, "stamina": 8, "resources": ["arrow"] },
  "prereq": { "skill": ["archery>=2"], "knowledge": ["basic_bow"], "era": "stone" },
  "difficulty_base": 0.8,                // feeds D in engine v2
  "skill_used": "archery",
  "results": [                            // deterministic core results
    { "cond": "hit", "mutations": ["deer_wounded", "arrow_spent"] }
  ],
  "risk_profile": { "crit_fail": "bowstring_snaps", "complication": "arrow_tip_breaks" },
  "noise": 3, "visibility": "medium"      // feeds observability (Stage 6)
}
```

Validation is structural: unknown `id`/bad `params` fail the Stage-1 validity gate with feedback. Agents never write free-text actions.

## 2. Action families

| Family | Examples | Typical difficulty | Failure flavor |
|--------|----------|--------------------|----------------|
| **Movement** | walk, run, climb, swim, ford | low | slip (sleet), exhaustion, getting lost (fog) |
| **Perception** | scan, listen, smell, inspect | low–mid | misread (fog/dark), false alarm |
| **Gather/Harvest** | chop_tree, mine_stone, pick_berries, hunt, fish | mid | tool damage, injury, resource depleted |
| **Craft/Build** | craft, build_structure, repair, tend_crops | mid–high | wasted materials, half-built state |
| **Social** | talk, trade, teach, threaten, gossip, lead | variable | offense, rumor distortion, refusal |
| **Combat** | attack, grapple, ambush, flee, defend | high | injury, broken gear, escalation |
| **Invent/Experiment** | experiment(combo) | high | waste, *partial insight*, accident (fire!) |
| **Governance** | propose_law, enforce, judge, negotiate_treaty | high | rejection, backlash, reputation loss |
| **Reproduction/Teach** | mate, birth, teach_skill, pass_down_knowledge | special | lineage effects (04), knowledge drift |
| **System** | reflect(), rest, sleep, equip, eat, drink | trivial | none (fuel for everything else) |

Every family has a **noise** and **visibility** rating so Stage 6 can compute the witness set (a scream carries; a whisper doesn't).

## 3. Costs & time model

- Actions consume **time** (tick-fractions), **energy/stamina** (metabolic, weather-modified per Environment docs — heatwave thirst, cold-wave calories), and **resources**.
- Travel time is explicit: `move` costs depend on terrain cost layer (mud +50%, snow +100%, road −30% once built).
- An action whose total time exceeds the tick is *queued* and resolves on completion; long actions (build, craft) can be interrupted (damage/partial state remains — stealable, burnable, inspectable).

## 4. The discovery space (how `experiment()` works)

### 4.1 Knowledge graph, not a flat recipe list

Three node types:
- **Item recipes:** `(ingredients × tools × technique) → item` (stone + striking + technique → flint blade).
- **Techniques:** `(concept A × concept B) → concept C` (fire + clay → pottery). Techniques are knowledge, not items — they can be taught, forgotten, lost.
- **Derived facts:** world observations ("this berry makes you sick") with confidence (04).

Nodes have prerequisites (era gating, §4.4) and **discovery credit** (who first discovered, for History/Legacy systems).

### 4.2 Experimentation algorithm

When an agent calls `experiment(combo)` where combo = (items, tools, techniques, actions):

1. **Novelty score** = distance of the combo from everything already *known to the world* (edit distance over the knowledge graph), penalized if the world already knows it (agents can still rediscover independently — credit both).
2. **Difficulty** = f(novelty, agent's knowledge breadth, era). D grows with novelty — breakthroughs are hard.
3. **Capability** = f(insight stat, relevant skills, tools). Insight grows with successful experiments and reflection.
4. Run engine v2. Outcomes:
   - **Success** → new node added to the graph with the agent as discoverer; world knowledge broadcast (via gossip/teaching, 06).
   - **Partial** → *partial insight*: "something happened, you're not sure what" — adds a low-confidence node only the agent (and anyone it tells) can see.
   - **Failure** → negative result tagged with confidence ("wood + wet moss ≠ fire"). Future agents can *disprove* it — the knowledge graph supports contradiction.

### 4.3 Knowledge diffusion (who learns what, when)

- **Direct:** teach/observe — requires proximity, shared language/concepts, time cost.
- **Gossip:** second-hand, with distortion (06) — "fire is made by rubbing sticks" may become "rubbing sticks makes fire rain."
- **Shared lore (GrokPlan's knowledge base):** a *claim ledger*, not a fact dump. Every entry has `{claim, confidence, source_chain, refutations}`. Agents weight claims by source trust (04/06). This is what makes false lore a feature: myths, cargo-cult science, and fraud are all expressible.
- **Era unlocks** (below) bound what *can* be discovered, keeping progression meaningful.

### 4.4 Tech eras (progression curve)

| Era | Unlock examples | World changes |
|-----|-----------------|---------------|
| 0 · Spark | sharp stones, fire, basic shelter, spear | First discoveries; the discovery log starts |
| 1 · Village | farming, pottery, weaving, bows, boats | Sedentism → property, trade, first norms |
| 2 · Bronze | smelting, wheels, writing (proto), irrigation | Writing ⇒ codified law, contracts, recorded history |
| 3 · Iron | iron tools, plows, currency, masonry, medicine | Cities, markets, armies, taxation |
| 4 · Classical | aqueducts, philosophy, calendars, steel | Bureaucracy, institutions, long-range trade |
| 5+ · … | whatever the sim allows next | The "??" arc from the v1 docs — open-ended by design |

- Era transitions are **event-driven** (multiple independent discoveries + population + resource conditions), never time-gated alone, so a fast civilization can race ahead and a careful one can linger.
- New agents spawn with era-appropriate seed knowledge (partial access to the claim ledger, filtered by era and their starting culture) — the GrokPlan "later agents don't start from zero" idea, formalized.

---

## 5. Risk profiles (what failure means per family)

Failure is *always* an observation, never a dead end: a failed craft wastes materials but yields "why it failed"; a failed experiment yields a negative result; a failed hunt yields a wounded-but-alive target that becomes a follow-up event. The only true dead ends are death and destruction, which the engine treats as rare, dramatic, and witnessed (they feed the History system).
