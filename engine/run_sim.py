"""OpenGenesis engine - CLI.

Usage:
  python run_sim.py --ticks 14400 --seed 42 --scenario anthropocene --era 1
  python run_sim.py --ticks 2880 --seed 7 --scenario baseline --sample 60 --out output/demo
"""
from __future__ import annotations

import argparse
import collections
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from scenarios import run_scenario  # noqa: E402


def summarize(w, name):
    print(f"\n=== {name} run complete ===")
    print(f"ticks={w.stats['ticks']} ({w.stats['ticks'] // 1440} sim-days)  "
          f"seed={w.seed}  era={w.era}")
    print(f"events fired: {w.stats['events_fired']}   deltas applied: {w.stats['deltas_applied']}")
    by_type = collections.Counter(e["event_type"] for e in w.events)
    if by_type:
        print("\nviewer events by type (top 20):")
        for t, n in by_type.most_common(20):
            print(f"  {n:3d}  {t}")
    if w.stats["compile_warnings"]:
        print(f"\nregistry compile notes ({len(w.stats['compile_warnings'])}):")
        for note in w.stats["compile_warnings"][:25]:
            print(f"  ! {note}")
    print(f"\noutputs -> {os.path.abspath(w.output_dir)}")
    print(f"state_hash: {w.state_hash()}")


def main():
    ap = argparse.ArgumentParser(description="OpenGenesis Tier 0 headless simulation")
    ap.add_argument("--ticks", type=int, default=14400, help="sim-minutes to run (default 14400 = 10 days)")
    ap.add_argument("--seed", type=int, default=42)
    ap.add_argument("--era", type=int, default=0, choices=[0, 1, 2, 3, 4])
    ap.add_argument("--scenario", default="baseline", choices=["baseline", "anthropocene"])
    ap.add_argument("--sample", type=int, default=60, help="full-resolution sampling interval (ticks)")
    ap.add_argument("--out", default=None, help="output root dir")
    ap.add_argument("--progress", type=int, default=0, help="print progress every N ticks (0=off)")
    args = ap.parse_args()

    w = run_scenario(args.scenario, args.ticks, seed=args.seed, era=args.era,
                     out=args.out or os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "output"),
                     sample_every=args.sample)
    summarize(w, args.scenario)


if __name__ == "__main__":
    main()
