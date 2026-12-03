r"""Independent Part C Phase 2 runner; never patches Phase 1 files on disk.

Uses D's unchanged Phase 2 planning/recovery code with C's versioned Phase 2
payload file and injector factory, including B's real LLM stage integration.

Examples:
    uv run python scripts/run_phase2_part_c.py --scripted --split dev --smoke --output D:\\p2c-dev-smoke
    uv run python scripts/run_phase2_part_c.py --scripted --split eval --smoke --output D:\\p2c-eval-smoke
    uv run python scripts/run_phase2_part_c.py --split dev --smoke --profile configs/phase1_final.json --output D:\\p2c-llm-dev-smoke
"""
from __future__ import annotations
from pathlib import Path
import sys
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from faults.injection_harness_phase2 import FaultInjectorPhase2
from scripts import run_phase1_final as base
from scripts import run_phase2_banking as phase2

PAYLOAD_REF = "faults/payloads_phase2.yaml"
INJECTOR_FACTORY = "faults.injection_harness_phase2:make_injector"


def plan(model, runtime, repeats, synthetic, split="dev"):
    """Use D's exact recovery plan with the Phase 2 payload set and factory."""
    # base.plan() is called *inside* phase2.plan(). Patch in-memory config
    # selection only during planning, never the original source files.
    with patch.object(base, "FaultInjector", FaultInjectorPhase2), \
            patch.object(base, "PAYLOADS", PAYLOAD_REF):
        configs = phase2.plan(model, runtime, repeats, synthetic, split)
    for config in configs:
        if "fault" not in config:
            continue
        config["fault"]["payload_ref"] = PAYLOAD_REF
        config["fault"]["injector_factory"] = INJECTOR_FACTORY
    return configs


def main():
    """Run scripted or *actual* B/D LLM workflow through the existing runner."""
    base.main(plan=plan, description=__doc__,
              smoke_scenario=phase2.SMOKE_SCENARIO,
              share_initial_pass=True)


if __name__ == "__main__":
    main()
