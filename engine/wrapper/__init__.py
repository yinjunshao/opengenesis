"""OpenGenesis Agent Brain-Socket Wrapper Layer.

Phase 3: Modular LLM-agent wrapper that plugs into the existing `on_tick` hook.
All agent state (drives, memory, mood, traits, perception) is managed in simulation
wrapper code — the LLM is a swappable reasoning socket with no persistent state.

Import from submodules directly:
  from wrapper.lifecycle import AgentLifecycle, create_agent
  from wrapper.schemas import SeedTraits, BrainSocketConfig
  from wrapper.brain_socket import MockBrain, RemoteAPIBrain, OllamaBrain
  from wrapper.demo import main as run_demo

All modules are isolated; none modify the existing Tier-0 factor engine, tick core,
or registry.
"""
