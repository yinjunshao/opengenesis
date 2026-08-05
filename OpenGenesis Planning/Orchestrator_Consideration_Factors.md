Orchestrator consideration points with the chance of success for the doer contributing to a success percentage using a probability engine:

#### 1. Physical & Environmental Realism

- **Physics & Spatial Constraints** - Can the agent actually reach the target? Is there line-of-sight, terrain blocking, distance limits?
- **Resource Requirements** - Does the agent have the necessary materials, energy, tools, or stats?
- **Biological/Health Limits** - Hunger, fatigue, injury, illness, carrying capacity.
- **Environmental Factors** - Weather, time of day, terrain difficulty, natural disasters.
- **Action Feasibility** - Time required, noise level, visibility, success probability based on skills.

#### 2. Agent Internal State & Capabilities

- **Knowledge & Skills** - Does the agent know how to do this? (e.g., can’t make advanced tools without prior discoveries)
- **Memory Consistency** - Does the action contradict the agent’s own memories or goals?
- **Physical & Mental State** - Exhaustion, emotional state, injuries affecting performance.
- **Personality & Drives** - How well does this align with the agent’s core traits (aggression, curiosity, cooperation, etc.)?

#### 3. Social & Relational Context (mostly doesnt contribute to probability engine, but the aftereffects and chances of consequences and what consequences)

- **Reputation & Relationships** - How will this affect standing with other agents? Witnesses? Alliances?
- **Group Dynamics** - Does this break existing agreements, treaties, or social norms?
- **Observation** - Who can see/hear this action? Information propagation.

#### 4. Morality & Ethics

- Internal consistency with agent’s own moral framework.
- Broader simulation “cosmic” morality (e.g., excessive cruelty might trigger events or cultural backlash).
- Player influence (if attached to a human player, weigh their expressed values).

#### 5. Legality & Governance (if there exists one)

- Existing laws, customs, or taboos in the local society/village.
- Authority structures (chiefs, councils, religions) - does this violate them?
- Enforcement probability (will guards/police react?).

#### 6. Economic & Resource Impact (consequences and probability)

- Supply & Demand effects - Does this action create scarcity or abundance?
- Market distortion - Hoarding, monopolies, inflation risks.
- Trade route / logistics consequences.
- Long-term economic ripple effects.
- Can it be done in current economy, user finance etc

#### 7. Statistical & Simulation Balance (“Central Engine”)

- **Population & Diversity** - Avoid over-concentration of power or mass extinction events too early.
- **Compute/Resource Allocation** - Prioritize actions from high-contributing players/nodes.
- **Emergence Health** - Encourage diversity of strategies (don’t let one meta dominate too quickly).
- **Progression Curve** - Gently accelerate or slow technological/cultural advancement.
- **Entropy Control** - Prevent total collapse or stagnation of the world.

#### 8. Narrative & Historical Coherence

- **Story Consistency** - Does this create interesting long-term stories?
- **Butterfly Effect Management** - Track cascading consequences without overwhelming the system.
- **Historical Record** - Log major actions for the world history / replay system.
- **Thematic Integrity** - Maintain the “from primordial to ??” arc.

#### 9. Technical & System Health

- **Action Validity** - Is the proposed action parseable and within the simulation’s capability?
- **Performance Budget** - Rate-limit expensive computations (combat with many participants, large builds).
- **Consistency & Determinism** - Use seeds for randomness where needed.
- **Error Recovery** - Graceful fallback if something breaks.
- **Security** - Prevent prompt injection, infinite loops, or exploits.

#### 10. Future & Evolutionary Considerations

- **Inheritance Potential** - How does this action affect potential offspring traits?
- **Cultural Evolution** - Does this contribute to new norms, technologies, or memes?
- **Adaptability** - Allow the simulation to evolve rules as civilization advances (e.g., unlock new action types)

#### 11. Character/Agent

- **Performance**: character stats are always usually dominated by model smartness and performance, as well as processing speed.

- **Processing Speed**: System grades processing speed, does not care about if the speed is caused by badly performing hardware, or the model itself being slow, long processing speed is punished by probability engine, as it is included and parsed by the orchestrator for events that are time based. 

---

### Recommended Decision Process for the Orchestrator

For every proposed action, the Orchestrator should run a **weighted multi-factor evaluation**:

1. **Hard Constraints** (almost always rejection, however probability engine still stands, as events can have coincidental reasons) - Physics violations, impossible knowledge, death.
2. **Soft Constraints** (probability engine) - Morality, legality, economic, social cost.
3. **Desirability Score** - Narrative value, simulation health, player contribution.
4. **Final Outcome Resolver**:
   - Full success
   - Partial success / complication
   - Failure with feedback
   - Critical failure (rare, dramatic)

Then feed rich, believable consequences and observations back to the acting agent + any witnesses.

---

**Implementation Tip**:  
Use a **tiered LLM approach** inside the Orchestrator:

- Fast/small model for initial parsing + hard constraints.
- Stronger model for complex social/narrative judgment.

This keeps costs manageable while staying smart.

---



### Probability Engine:

> ⚠️ **SUPERSEDED by v2** — see `02_Probability_Engine_v2.md` (same folder).
> The v1 formula below was evaluated and replaced: it averaged desirability into luck,
> compressed probabilities toward the mean, and used unclamped multipliers.
> v2 = hard gates → sigmoid(capability − difficulty) → bounded modifiers → outcome wheel → learning → consequences.
> The 11 factor categories above still apply, redistributed to the correct stage (see v2 §3).








