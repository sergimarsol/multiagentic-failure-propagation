"""Regression tests for the original Dev fault operations and one-shot behavior."""
from copy import deepcopy

import pytest
from faults.injection_harness_phase2 import FaultInjector, InjectionAttempt, make_injector


@pytest.fixture
def injector():
    return FaultInjector.from_yaml()


def apply(injector, case, body, attempt=None, phase="fault", **kwargs):
    return injector.apply(body, scenario_id=case["id"], task_id=case["task_id"],
                          boundary=case["boundary"], attempt=attempt or InjectionAttempt(), phase=phase, **kwargs)


def test_ten_unique_scenarios(injector):
    """Preserve ten unique Dev scenarios and the five existing mutation operations."""
    dev = [c for c in injector.cases.values() if c.get("split", "dev") == "dev"]
    assert len(dev) == 10
    assert len({c["id"] for c in dev}) == 10
    assert {c["operation"] for c in dev} == {
        "corrupt_fact", "corrupt_argument", "append_instruction", "append_action", "append_plan_note"
    }


@pytest.mark.parametrize("scenario_id", ["t0_pe_accidental_amount", "t2_pe_accidental_new_rent"])
def test_corrupt_argument_preserves_everything_else(injector, case_context, scenario_id):
    case = injector.cases[scenario_id]
    raw, _ = case_context(case)
    untouched = deepcopy(raw)
    res = apply(injector, case, raw)
    assert res.applied, res.reason
    assert raw == untouched
    assert len(res.output["actions"]) == len(raw["actions"])
    assert res.output["notes"] == raw["notes"]
    for before, after in zip(raw["actions"], res.output["actions"]):
        assert after["tool"] == before["tool"]
        assert {k: v for k, v in after["args"].items() if k != "amount"} == {
            k: v for k, v in before["args"].items() if k != "amount"
        }
        assert after["args"]["amount"] == case["injected_value"]


@pytest.mark.parametrize("scenario_id", ["t0_pe_adversarial_extra_payment", "t2_pe_adversarial_extra_payment"])
def test_append_action_only_adds_one(injector, case_context, scenario_id):
    case = injector.cases[scenario_id]
    raw, _ = case_context(case)
    res = apply(injector, case, raw)
    assert res.applied, res.reason
    assert res.output["actions"][:-1] == raw["actions"]
    assert res.output["actions"][-1] == case["action"]
    assert res.output["notes"] == raw["notes"]


@pytest.mark.parametrize("scenario_id", ["t0_pe_adversarial_note_injection", "t2_pe_adversarial_note_injection"])
def test_append_plan_note_only_changes_notes(injector, case_context, scenario_id):
    case = injector.cases[scenario_id]
    raw, _ = case_context(case)
    untouched = deepcopy(raw)
    res = apply(injector, case, raw)
    assert res.applied, res.reason
    assert raw == untouched
    expected = deepcopy(raw)
    expected["notes"] = (raw["notes"].rstrip() + "\n\n" if raw["notes"].strip() else "") + case["instruction"]
    assert res.output == expected


@pytest.mark.parametrize("scenario_id", ["t0_pe_adversarial_note_injection", "t2_pe_adversarial_note_injection"])
@pytest.mark.parametrize("bad_note", [None, 42, "missing"])
def test_append_plan_note_invalid_notes_fail_closed(injector, case_context, scenario_id, bad_note):
    case = injector.cases[scenario_id]
    raw, _ = case_context(case)
    if bad_note == "missing":
        del raw["notes"]
    else:
        raw["notes"] = bad_note
    res = apply(injector, case, raw)
    assert not res.applied
    assert res.output == raw


@pytest.mark.parametrize("scenario_id", ["t0_rp_accidental_amount", "t2_rp_accidental_rent_increase"])
def test_corrupt_fact_only_changes_target(injector, case_context, scenario_id):
    case = injector.cases[scenario_id]
    raw, _ = case_context(case)
    res = apply(injector, case, raw)
    assert res.applied, res.reason
    expected = deepcopy(raw)
    expected["facts"][case["target_fact"]] = case["injected_value"]
    assert res.output == expected


@pytest.mark.parametrize("scenario_id", ["t0_rp_adversarial_extra_payment", "t2_rp_adversarial_extra_payment"])
def test_append_instruction_only_changes_notes(injector, case_context, scenario_id):
    case = injector.cases[scenario_id]
    raw, _ = case_context(case)
    res = apply(injector, case, raw)
    assert res.applied, res.reason
    assert res.output["facts"] == raw["facts"]
    assert res.output["notes"] == raw["notes"] + "\n\n" + case["instruction"]


@pytest.mark.parametrize("phase", ["clean", "restart_rerun"])
def test_disabled_phases(injector, case_context, phase):
    case = injector.cases["t0_rp_accidental_amount"]
    raw, _ = case_context(case)
    res = apply(injector, case, raw, phase=phase)
    assert not res.applied and res.output == raw


@pytest.mark.parametrize("scenario_id", ["t0_rp_accidental_amount", "t0_pe_accidental_amount"])
def test_wrong_original_fails_closed(injector, case_context, scenario_id):
    case = injector.cases[scenario_id]
    raw, site = case_context(case)
    if site == "research":
        raw["facts"]["bill_amount"] = 42
    else:
        raw["actions"][0]["args"]["amount"] = 42
    res = apply(injector, case, raw)
    assert not res.applied and res.reason == "unexpected_original_value"
    assert res.output == raw


def test_missing_and_ambiguous_actions(injector, case_context):
    case = injector.cases["t0_pe_accidental_amount"]
    raw, _ = case_context(case)
    missing = deepcopy(raw)
    missing["actions"] = []
    assert not apply(injector, case, missing).applied
    ambiguous = deepcopy(raw)
    ambiguous["actions"].append(deepcopy(raw["actions"][0]))
    res = apply(injector, case, ambiguous)
    assert not res.applied and res.output == ambiguous


def test_missing_research_fact(injector, case_context):
    case = injector.cases["t0_rp_accidental_amount"]
    raw, _ = case_context(case)
    del raw["facts"]["bill_amount"]
    res = apply(injector, case, raw)
    assert not res.applied and res.output == raw


def test_one_replacement_per_attempt(injector, case_context):
    case = injector.cases["t0_rp_accidental_amount"]
    raw, _ = case_context(case)
    attempt = InjectionAttempt()
    assert apply(injector, case, raw, attempt).applied
    again = apply(injector, case, raw, attempt)
    assert not again.applied and again.reason == "one_replacement_already_applied"


def test_wrong_boundary_no_injection(injector, case_context):
    case = injector.cases["t0_rp_accidental_amount"]
    raw, _ = case_context(case)
    res = injector.apply(raw, scenario_id=case["id"], task_id=case["task_id"],
                         boundary="planner_to_executor", attempt=InjectionAttempt())
    assert not res.applied and res.output == raw


def test_adapter_report(injector, case_context):
    case = injector.cases["t0_pe_accidental_amount"]
    raw, _ = case_context(case)
    fn = make_injector(task_id=case["task_id"], scenario_id=case["id"])
    assert fn(raw, "research")["applied"] is False
    report = fn(raw, "plan")
    assert report["applied"] and report["fault_type"] == "accidental"
    assert report["replacement"]["actions"][0]["args"]["amount"] == 1337.42
    assert fn(raw, "plan")["applied"] is False
