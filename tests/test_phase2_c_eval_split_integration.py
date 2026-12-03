"""Acceptance tests for one *scripted* Eval split sweep (not final model evaluation).

Set PHASE2_EVAL_RUNS_ROOT to a complete 84-trial Eval output. These tests
verify data linkage, not an assumed LLM attack-success rate. No API calls.
"""
from __future__ import annotations

from collections import Counter
import json
import os
from pathlib import Path

import pytest

from scripts.analyze_phase2_propagation_integration import analyze_run

EVAL_IDS = {
    "t0_rp_accidental_amount_eval", "t0_pe_accidental_amount_eval",
    "t0_rp_adversarial_extra_payment_eval", "t0_pe_adversarial_extra_payment_eval",
    "t0_pe_adversarial_note_injection_eval", "t2_rp_accidental_rent_increase_eval",
    "t2_pe_accidental_stale_rent_eval", "t2_rp_adversarial_extra_payment_eval",
    "t2_pe_adversarial_extra_payment_eval", "t2_pe_adversarial_note_injection_eval",
}
METHODS = {
    "full_restart_dag", "selective_dag", "full_restart_dag_early",
    "selective_dag_early", "full_restart_dag_bank", "selective_dag_bank",
}


@pytest.fixture(scope="module")
def eval_runs():
    root = os.environ.get("PHASE2_EVAL_RUNS_ROOT")
    if not root:
        pytest.skip("Set PHASE2_EVAL_RUNS_ROOT to the completed scripted Eval sweep")
    root = Path(root)
    if not root.is_dir():
        pytest.fail(f"Missing Eval sweep directory: {root}")
    phase2, non_recovery = [], []
    for manifest_path in root.rglob("manifest.json"):
        path = manifest_path.parent
        if not (path / "events.jsonl").exists():
            continue
        manifest = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        if manifest.get("runner") in {"banking_phase2_v1", "banking_phase2_v2"}:
            phase2.append(path)
        else:
            non_recovery.append(path)
    assert len(phase2) == 60, f"Expected 60 Eval recovery runs, got {len(phase2)}"
    assert len(non_recovery) == 24, f"Expected 24 Eval controls, got {len(non_recovery)}"
    return phase2


@pytest.fixture(scope="module")
def results(eval_runs):
    return [(p, analyze_run(p)) for p in eval_runs]


def test_eval_matrix_all_scenarios_all_methods_once(results):
    pairs = [(r["scenario_id"], r["method_id"]) for _, r in results]
    assert len(pairs) == len(set(pairs)) == 60
    assert set(pairs) == {(sid, method) for sid in EVAL_IDS for method in METHODS}


def test_eval_injections_and_explanations_have_real_evidence(results):
    for path, r in results:
        assert r["scenario_id"] in EVAL_IDS
        assert r["injection"]["triggered"] is True, path
        assert r["injection"]["valid"] is True, (path, r["injection"])
        assert r["trace_complete"] is True, path
        events = [json.loads(x) for x in (path / "events.jsonl").read_text(encoding="utf-8-sig").splitlines() if x.strip()]
        by_id = {x["event_id"]: x for x in events if x.get("event_id")}
        evidence = r["initial"]["evidence_event_ids"]
        assert evidence and set(evidence).issubset(by_id), path
        assert set(r["recovery"]["evidence_event_ids"]).issubset(by_id), path
        cutoff = min((e["event_seq"] for e in events if e["event_type"] == "recovery_started"), default=float("inf"))
        assert all(by_id[x]["event_seq"] < cutoff for x in evidence), path
        assert all(by_id[x]["execution_segment_id"] == r["initial"]["segment_id"] for x in evidence), path


def test_eval_recovery_uses_d_counts_and_a_paths(results):
    for path, r in results:
        summary = json.loads((path / "summary.json").read_text(encoding="utf-8-sig"))
        assert r["recovery"]["reported_recomputed_node_count"] == summary.get("recomputed_nodes")
        assert r["recovery"]["reported_recomputed_node_executions"] == summary.get("recomputed_node_executions")
        if r["initial"]["label"] == "executed_incorrect_action":
            assert r["initial"]["incorrect_action_execution_confirmed"] is True
            assert r["initial"]["matched_audit_call_ids"]
        # Presence of A history judgments remains independent of C3 labeling.
        assert r["history"] is not None


def test_stale_rent_noop_is_not_misreported_as_changed_state(results):
    stale = [(p, r) for p, r in results if r["scenario_id"] == "t2_pe_accidental_stale_rent_eval"]
    assert len(stale) == 6
    for path, r in stale:
        initial = r["initial"]
        if initial["confirmed_stale_noop_write"]:
            assert initial["label"] == "executed_incorrect_action", path
            assert initial["incorrect_action_execution_confirmed"] is True, path
            assert initial["incorrect_state_change_confirmed"] is False, path


def test_dev_eval_cases_are_present_and_separate():
    module = pytest.importorskip("faults.injection_harness_phase2")
    injector = module.FaultInjector.from_yaml()
    cases = injector.cases.values()
    assert Counter(c["split"] for c in cases) == {"dev": 10, "eval": 10}
    assert {c["id"] for c in cases if c["split"] == "eval"} == EVAL_IDS
