"""OpenGenesis engine - agent interface.

Phase 3 contract (observe -> deliberate -> act -> reflect -> mutate world).
Phase 1 ships the interface + deterministic ScriptedAgent for causal testing;
Phase 3 replaces deliberate() with an LLM call (Ollama) - nothing else changes.
"""
from __future__ import annotations


class Agent:
    """Base agent. Subclass or pass a policy callable.

    Policy signature: policy(agent, world) -> (action_name, repeat) | None
    """

    def __init__(self, agent_id, world, policy=None, think_every=30):
        self.id = agent_id
        self.world = world
        self.policy = policy
        self.think_every = think_every
        self.actions_taken = 0
        self.reflections = 0
        self.memory = []  # Phase 3: five-store memory (04)

    def observe(self):
        """Perception packet: the agent's relevant factor states (04 observe)."""
        w = self.world
        fields = {}
        for fid in ("physio.energy_balance", "physio.hydration", "physio.fatigue",
                    "psych.fear_state", "psych.stress_load"):
            try:
                fields[fid] = dict(w.factor_states(fid))
            except KeyError:
                pass
        try:
            fields["tick"] = w.tick
            fields["day"] = w.tick // 1440
        except AttributeError:
            pass
        return fields

    def deliberate(self):
        """Phase 3: LLM call returning a structured plan. Phase 1: policy."""
        if self.policy is not None:
            return self.policy(self, self.world)
        return None

    def act(self, action, repeat=1):
        if action:
            self.world.apply_action(action, agent_id=self.id, repeat=repeat)
            self.actions_taken += 1
            self.memory.append((self.world.tick, action))

    def reflect(self):
        self.reflections += 1

    def step(self):
        """One agent cycle: observe -> deliberate -> act (-> reflect every K)."""
        obs = self.observe()
        plan = self.deliberate()
        if plan:
            action, repeat = plan
            self.act(action, repeat)
        if self.actions_taken > 0 and self.actions_taken % 5 == 0:
            self.reflect()
        return plan


class ScriptedAgent(Agent):
    """Deterministic action cycler - proves agent->world causality reproducibly."""

    def __init__(self, agent_id, world, action_cycle, interval=30):
        super().__init__(agent_id, world, policy=None, think_every=interval)
        self.action_cycle = list(action_cycle)
        self.interval = interval

    def deliberate(self):
        idx = (self.world.tick // self.interval) % len(self.action_cycle)
        return (self.action_cycle[idx], 1)

    def step(self):
        if self.world.tick % self.interval == 0:
            return super().step()
        return None
