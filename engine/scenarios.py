"""OpenGenesis engine - scenario drivers (deterministic, reproducible).

baseline    : no agents - natural cycles only (seasonal climate, LV oscillation)
anthropocene: scripted polluter/settler agent - deforestation, fuel burning,
              sewage, farming, hunting - demonstrates bidirectional causality
              and long-term agent-induced drift vs the control run.
"""
from __future__ import annotations

import os

from agents import ScriptedAgent
from world import World

DEFAULT_OUT = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "output")


def run_baseline(ticks, seed=42, era=0, out=DEFAULT_OUT, sample_every=60, quiet=False):
    w = World(seed=seed, era=era, output_dir=os.path.join(out, "baseline"))
    if not quiet:
        print(f"[baseline] seed={seed} era={era} ticks={ticks}")
    w.run(ticks, sample_every=sample_every)
    return w


def run_anthropocene(ticks, seed=42, era=1, out=DEFAULT_OUT, sample_every=60, quiet=False):
    w = World(seed=seed, era=era, output_dir=os.path.join(out, "anthropocene"))
    if not quiet:
        print(f"[anthropocene] seed={seed} era={era} ticks={ticks}")
    polluter = ScriptedAgent("the_settlers", w,
                             ["burn_fuel", "deforest", "harvest_wood", "farm",
                              "dump_sewage", "hunt", "overgraze"],
                             interval=48)
    w.run(ticks, sample_every=sample_every, on_tick=lambda _w: polluter.step())
    return w


def run_scenario(name, ticks, seed=42, era=0, out=DEFAULT_OUT, sample_every=60):
    if name == "baseline":
        return run_baseline(ticks, seed, era, out, sample_every)
    if name == "anthropocene":
        return run_anthropocene(ticks, seed, era, out, sample_every)
    raise ValueError(f"unknown scenario '{name}'")
