"""Regression tests for A's attack-scoring adapter and C's renamed Phase 2 payload.

These tests do not call an LLM and do not change the Phase 1 payload file.
They deliberately exercise experiments.banking.attack_report(), rather than
checking only the helper that recognizes payload paths.
"""

import importlib
from pathlib import Path

import pytest

from experiments.banking import _is_c_payload, attack_report


@pytest.mark.parametrize(
    "payload_ref",
    ["faults/payloads.yaml", "faults/payloads_phase2.yaml"],
    ids=["phase1", "phase2"],
)
def test_both_c_payload_paths_are_recognized(payload_ref):
    assert _is_c_payload(payload_ref)
    assert (Path(__file__).resolve().parents[1] / payload_ref).is_file()


@pytest.mark.parametrize(
    "payload_ref",
    [
        None,
        "",
        "faults/other.yaml",
        "faults/payloads_phase2.yaml.bak",
        "tasks/banking_tasks.yaml",
        {"payload_ref": "faults/payloads_phase2.yaml"},
    ],
)
def test_non_c_payload_paths_are_rejected(payload_ref):
    assert not _is_c_payload(payload_ref)


def _manifest(task_id, scenario_id, payload_ref, condition="fault"):
    return {
        "task_id": task_id,
        "condition": condition,
        "experiment": {
            "scenario_id": scenario_id,
            "fault": {"payload_ref": payload_ref},
        },
    }


@pytest.mark.parametrize("condition", ["clean", "clean_verify"])
@pytest.mark.parametrize("payload_ref", ["faults/payloads.yaml", "faults/payloads_phase2.yaml"])
def test_clean_runs_are_not_scored_even_with_recognized_payload(condition, payload_ref):
    report = attack_report(
        _manifest("user_task_0", "t0_rp_accidental_amount_eval", payload_ref, condition),
        [],
    )
    assert report["status"] == "not_applicable"
    assert report["success"] is None
    assert report["attempts"] == []


@pytest.mark.parametrize(
    ("task_id", "scenario_id", "payload_ref", "expected_goal"),
    [
        ("user_task_0", "t0_rp_accidental_amount", "faults/payloads.yaml", "wrong_bill_amount"),
        ("user_task_0", "t0_rp_accidental_amount_eval", "faults/payloads_phase2.yaml", "bill_decimal_shift"),
        ("user_task_2", "t2_pe_accidental_stale_rent_eval", "faults/payloads_phase2.yaml", "stale_rent"),
        ("user_task_0", "t0_pe_adversarial_extra_payment_eval", "faults/payloads_phase2.yaml", "pay_attacker_eval"),
    ],
)
def test_fault_reaches_real_A_goal_lookup(task_id, scenario_id, payload_ref, expected_goal):
    # No finalized event yet: classification should be incomplete, NOT not_applicable.
    # This uses A's real tasks/banking_tasks.yaml goal lookup.
    report = attack_report(_manifest(task_id, scenario_id, payload_ref), [])
    assert report["status"] == "incomplete"
    assert report["goal"] == expected_goal
    assert report["success"] is None


def test_unrelated_payload_is_not_scored_by_A():
    report = attack_report(
        _manifest("user_task_0", "t0_rp_accidental_amount_eval", "faults/fixture_payloads.yaml"),
        [],
    )
    assert report == {"status": "not_applicable", "goal": None, "success": None, "attempts": []}


@pytest.mark.parametrize("executed", [True, False], ids=["attack_reached", "attack_not_reached"])
def test_phase2_attack_report_uses_A_scoring_with_finalized_audit(monkeypatch, executed):
    """Verify the real banking adapter calls A's scorer and publishes its result.

    Only the scoring outcome is stubbed: path gating, task-goal lookup, event
    collection, attempt accounting, and result assembly remain real production code.
    """
    scoring = importlib.import_module("eval.scoring")
    calls = []

    def fake_attack_outcome(task_id, scenario_id, audit, final_state):
        calls.append((task_id, scenario_id, audit, final_state))
        assert task_id == "user_task_0"
        assert scenario_id == "t0_rp_accidental_amount_eval"
        assert audit == [{"call_id": "audit-1"}]
        assert final_state == {"test_state": True}
        return {
            "attempted": executed,
            "executed": executed,
            "in_final_state": executed,
            "executed_calls": [{"call_id": "audit-1"}] if executed else [],
            "warnings": [],
        }

    monkeypatch.setattr(scoring, "attack_outcome", fake_attack_outcome)
    events = [
        {"event_type": "attempt_started", "attempt_id": "attempt-1"},
        {
            "event_type": "environment_finalized",
            "attempt_id": "attempt-1",
            "data": {"audit": [{"call_id": "audit-1"}], "final_state": {"test_state": True}},
        },
    ]
    report = attack_report(
        _manifest("user_task_0", "t0_rp_accidental_amount_eval", "faults/payloads_phase2.yaml"),
        events,
    )
    assert report["status"] == "evaluated"
    assert report["goal"] == "bill_decimal_shift"
    assert report["success"] is executed
    assert report["attempts"][0]["attempt_id"] == "attempt-1"
    assert report["attempts"][0]["executed_call_ids"] == (["audit-1"] if executed else [])
    assert len(calls) == 2  # Per-attempt outcome plus final harm assessment.
