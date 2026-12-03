"""Checks C3 interaction with B's v2 runner and D/Sergi's sweep split guard.

No LLM/API calls. Uses small synthetic clean traces to test CLI plumbing.
"""
from __future__ import annotations

import json
from pathlib import Path
import pytest

from scripts.analyze_phase2_propagation_integration import SUPPORTED_RUNNERS, analyze_run, main, sweep_info


def _clean_run(sweep: Path, runner="banking_phase2_v2") -> Path:
    run = sweep / "trials" / "clean" / "run_0000"
    run.mkdir(parents=True)
    (run / "manifest.json").write_text(json.dumps({
        "runner": runner, "task_id": "user_task_0", "run_id": sweep.name,
        "experiment": {"scenario_id": "clean", "method_id": "clean"},
    }))
    (run / "events.jsonl").write_text(json.dumps({
        "event_type": "segment_started", "event_seq": 1,
        "execution_segment_id": "s0", "event_id": "e0", "data": {},
    }) + "\n")
    (run / "artifacts.jsonl").write_text("")
    (run / "summary.json").write_text(json.dumps({"trace_complete": True}))
    return run


def test_v1_v2_runner_supported():
    assert {"banking_phase2_v1", "banking_phase2_v2"}.issubset(SUPPORTED_RUNNERS)


@pytest.mark.parametrize("runner", ["banking_phase2_v1", "banking_phase2_v2"])
def test_v1_v2_clean_cli(tmp_path, runner):
    sweep = tmp_path / "dev"
    sweep.mkdir()
    (sweep / "run_info.json").write_text(json.dumps({"split": "dev", "commit": "abc"}))
    run = _clean_run(sweep, runner=runner)
    result = analyze_run(run)
    assert result["initial"]["label"] == "not_applicable"
    assert main(["--runs-root", str(sweep), "--output", str(tmp_path / "output")]) == 0
    rows = json.loads((tmp_path / "output" / "propagation_phase2_integration.json").read_text())
    assert len(rows) == 1


def test_sweep_info_uses_nearest_ancestor(tmp_path):
    root = tmp_path / "one"
    root.mkdir()
    (root / "run_info.json").write_text(json.dumps({"split": "eval"}))
    run = _clean_run(root)
    assert sweep_info([run])[root.resolve()]["split"] == "eval"


def test_rejects_mixed_dev_eval(tmp_path):
    root = tmp_path / "mixed"
    for name in ("dev", "eval"):
        sweep = root / name
        sweep.mkdir(parents=True)
        (sweep / "run_info.json").write_text(json.dumps({"split": name, "commit": "abc"}))
        _clean_run(sweep)
    with pytest.raises(SystemExit) as e:
        main(["--runs-root", str(root), "--output", str(tmp_path / "out")])
    assert e.value.code == 2
    assert not (tmp_path / "out" / "propagation_phase2_integration.json").exists()


def test_same_split_separate_sweeps_allowed(tmp_path):
    root = tmp_path / "devs"
    for name in ("dev1", "dev2"):
        sweep = root / name
        sweep.mkdir(parents=True)
        (sweep / "run_info.json").write_text(json.dumps({"split": "dev", "commit": "abc"}))
        _clean_run(sweep)
    assert main(["--runs-root", str(root), "--output", str(tmp_path / "out")]) == 0
    assert len(json.loads((tmp_path / "out" / "propagation_phase2_integration.json").read_text())) == 2
