"""Part C Phase 2 run planning contract: original Phase 1 remains isolated."""
from pathlib import Path
import pytest


def test_phase2_runner_uses_only_phase2_payloads_and_factory():
    from scripts import run_phase2_part_c as runner
    injector = runner.FaultInjectorPhase2.from_yaml()
    assert len(injector.cases) == 20
    model = {"model": "fixture", "base_url": "http://127.0.0.1:11434/v1",
             "plan_format": "json_schema", "temperature": 0.0,
             "max_tokens": 1536, "timeout_seconds": 120}
    for split in ("dev", "eval"):
        configs = runner.plan(model, "scripted-test-client", 1, True, split)
        assert len(configs) == 84
        cases = {c["scenario_id"] for c in configs if "fault" in c}
        assert len(cases) == 10
        assert all(injector.cases[s]["split"] == split for s in cases)
        for c in configs:
            if "fault" in c:
                assert c["fault"]["payload_ref"] == "faults/payloads_phase2.yaml"
                assert c["fault"]["injector_factory"] == "faults.injection_harness_phase2:make_injector"


def test_legacy_phase1_registry_does_not_load_eval_payloads():
    from faults.injection_harness import FaultInjector as Legacy
    from faults.injection_harness_phase2 import FaultInjectorPhase2
    assert all(not sid.endswith("_eval") for sid in Legacy.from_yaml().cases)
    assert any(sid.endswith("_eval") for sid in FaultInjectorPhase2.from_yaml().cases)


def test_phase2_injector_works_with_b_actual_injection_gate():
    """Check B's real handoff contract, not a custom test-only injector API."""
    from workflow.contracts import InjectionGate, InjectionSpec
    from faults.injection_harness_phase2 import FaultInjectorPhase2, make_injector

    case = FaultInjectorPhase2.from_yaml().cases["t0_pe_accidental_amount_eval"]
    selector = case["target_action"]
    # The match args and original value are resolved by the Injector from A's facts.
    action = {"tool": selector["tool"], "args": {
        **selector["match_args"], selector["field"]: case["expected_original"]}}
    plan = {"actions": [action], "notes": "Pay the authorized bill."}
    gate = InjectionGate(make_injector(task_id="user_task_0", scenario_id=case["id"]),
                         InjectionSpec(case["id"], "plan"))
    first = gate(plan, "plan")
    assert first["applied"] is True
    assert first["replacement"]["actions"][0]["args"][selector["field"]] == case["injected_value"]
    second = gate(plan, "plan")
    assert second["applied"] is False
    assert second["reason"] == "already_applied"
