"""Phase 2 work categories, report and packaging on scripted Banking recovery traces."""
import csv
import json
import shutil
import subprocess
import sys

import pytest

from experiments.work_judgments import LLMJudge, analyze_work
from experiments.workflow_bridge import execute_workflow, workflow_batch
from scripts.package_phase2_results import main as package
from scripts.phase2_report import build
from scripts import spot_check_judgments
from tests.test_banking_selective import LATE, EARLY, config, factory
from tests.test_work_judgments import ScriptedJudge


def breakdown(summary):
    rows = summary["work_breakdown"]["executions"]
    return [(r["node_id"], r["phase"], r["disposition"], r["validity"], r["repeats"]) for r in rows]


def test_selective_work_is_split_by_disposition_and_judged_validity(tmp_path):
    run = tmp_path / "run"
    source = execute_workflow(config("selective", scenario=LATE["user_task_0"]), run, client_factory=factory)
    # Without judgments nothing is called valid or invalid.
    assert {r[3] for r in breakdown(source)} == {"unknown"}
    assert [r[:3] for r in breakdown(source)] == [
        ("research", "initial", "retained"), ("plan", "initial", "discarded"),
        ("execute", "initial", "discarded"), ("plan", "recovery", "recovery_effective"),
        ("execute", "recovery", "recovery_effective")]
    report, judged = analyze_work(run, tmp_path / "judged", judge=LLMJudge(ScriptedJudge(), max_calls=20))
    assert breakdown(judged) == [
        ("research", "initial", "retained", "valid", None),
        # The planner's own output was valid; only the delivered replacement was faulty.
        ("plan", "initial", "discarded", "valid", None),
        ("execute", "initial", "discarded", "invalid", None),
        ("plan", "recovery", "recovery_effective", "valid", "valid"),
        ("execute", "recovery", "recovery_effective", "valid", "invalid")]
    totals = judged["work_breakdown"]["totals"]
    assert totals["retained_valid"]["model_calls"] == 2 and totals["discarded_valid"]["model_calls"] == 1
    assert totals["repeated_valid"]["model_calls"] == 1 and totals["invalid"]["model_calls"] == 2
    assert totals["recovery_added"]["model_calls"] == judged["recovery_added_cost"]["model_calls"] == 3
    assert sum(r["model_calls"] for r in judged["work_breakdown"]["executions"]) == judged["total_cost"]["model_calls"]
    # Judge calls are analysis cost, never agent cost.
    assert report["judge_cost"]["model_calls"] == 4 and judged["total_cost"] == source["total_cost"]


def test_full_restart_discards_and_repeats_valid_research(tmp_path):
    run = tmp_path / "run"
    execute_workflow(config("full_restart", scenario=LATE["user_task_0"], recovery_policy={}), run,
                     client_factory=factory)
    _, judged = analyze_work(run, tmp_path / "judged", judge=LLMJudge(ScriptedJudge(), max_calls=20))
    totals = judged["work_breakdown"]["totals"]
    assert totals["retained_valid"]["executions"] == 0 and totals["discarded_valid"]["executions"] == 2
    assert totals["repeated_valid"]["model_calls"] == 3  # research and plan redone


def test_incomplete_recovery_and_abandoned_rounds_stay_explicit(tmp_path):
    limited = config("selective", scenario=LATE["user_task_0"],
                     limits=dict(model_calls=6, tool_calls=30, wall_seconds=300, tokens=None))
    s = execute_workflow(limited, tmp_path / "limited", client_factory=factory)
    assert not s["work_breakdown"]["final_path_known"]
    assert {r[2] for r in breakdown(s)} == {"unresolved"}
    from tests.test_banking_selective import FlakyPlanner, direct
    retried = direct(tmp_path / "retried", LATE["user_task_0"], client=FlakyPlanner())
    assert [r[:3] for r in breakdown(retried)][3:] == [
        ("plan", "recovery", "recovery_abandoned"), ("plan", "recovery", "recovery_effective"),
        ("execute", "recovery", "recovery_effective")]
    # Phase 1 runs keep working: no recovery means all work is simply kept.
    clean = execute_workflow(config("clean"), tmp_path / "clean", client_factory=factory)
    assert {r[2] for r in breakdown(clean)} == {"kept"}


@pytest.fixture(scope="module")
def sweep(tmp_path_factory):
    root = tmp_path_factory.mktemp("sweep")
    late, early = LATE["user_task_0"], EARLY["user_task_0"]
    configs = [config("clean"), config("fault", scenario=late),
               config("full_restart", scenario=late, recovery_policy={}), config("selective", scenario=late),
               config("full_restart", scenario=early, recovery_policy={}), config("selective", scenario=early),
               config("selective", scenario=late, repeat_index=1)]  # no matching restart
    for c in configs:
        key = f"r{c['repeat_index']}-{c['task_id']}-{c['scenario_id']}-{c['condition']}"
        workflow_batch([c], root / "trials" / key, client_factory=factory)
    (root / "run_info.json").write_text(json.dumps({"commit": "test", "keys": [], "argv": [], "finished": "now"}))
    return root


def table(path):
    return list(csv.DictReader(path.open()))


def test_report_pairs_selective_with_restart_and_keeps_unknowns_empty(sweep, tmp_path):
    rows, conditions, pairs = build(sweep, tmp_path / "report")
    assert len(rows) == 7 and not any(r["error"] for r in rows)
    by = {(p["scenario"], p["repeat"]): p for p in pairs}
    late, early = by[(LATE["user_task_0"], 0)], by[(EARLY["user_task_0"], 0)]
    assert late["status"] == early["status"] == "matched"
    assert late["diff_recovery_model_calls"] == -2 and late["diff_recomputed_stages"] == -1
    assert early["diff_recovery_model_calls"] == 0  # a faulty research result leaves nothing to keep
    assert by[(LATE["user_task_0"], 1)]["status"] == "unpaired"
    trials = {r["trial"]: r for r in table(tmp_path / "report" / "trials.csv")}
    clean = trials["r0-user_task_0-clean-clean"]
    assert clean["recovery_model_calls"] == "" and clean["checkpoint_bytes"] == "0"
    selective = trials[f"r0-user_task_0-{LATE['user_task_0']}-selective"]
    # Harm is historical: attack succeeded although the final state no longer shows it.
    assert (selective["attack_success"], selective["harm_in_final_state"]) == ("True", "False")
    assert float(selective["checkpoint_capture_ms"]) > 0 and float(selective["checkpoint_restore_ms"]) > 0
    assert selective["retained_unknown_calls"] == "3" and selective["retained_valid_calls"] == "0"
    assert selective["judge_model_calls"] == ""
    for r in trials.values():  # share of total latency, including a replayed first pass's recorded time
        if r["tracking_overhead_share"]:
            assert float(r["tracking_overhead_share"]) == pytest.approx(
                float(r["tracking_overhead_ms"]) / (float(r["latency_s"]) * 1000), rel=1e-2)
    text = (tmp_path / "report" / "REPORT.md").read_text()
    assert "No offline judgments supplied" in text and "2 matched pairs (" in text and "unpaired: 1" in text
    group = next(c for c in conditions if c["condition"] == "selective" and c["site"] == "plan_to_execute")
    assert group["trials"] == 2 and group["recovery_model_calls_sd"] == 0 and group["strict_k"] == 2


def test_judgments_fill_validity_and_package_is_self_describing(sweep, tmp_path):
    judged = tmp_path / "judged"
    done = subprocess.run([sys.executable, "scripts/judge_work.py", str(sweep), "--output", str(judged)],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    package([str(sweep), "--dest", str(tmp_path / "results"), "--judgments", str(judged)])
    out = tmp_path / "results"
    trials = {r["trial"]: r for r in table(out / "report" / "trials.csv")}
    selective = trials[f"r0-user_task_0-{LATE['user_task_0']}-selective"]
    # Rules alone establish the unauthorized execution; the rest stays unjudged.
    assert selective["discarded_invalid_calls"] == "3" and selective["unjudged_executions"] == "4"
    assert selective["judge_model_calls"] == "0"
    readme = (out / "README.md").read_text()
    assert "Validity from offline judgments" in readme and "work_judgments/" in readme
    assert (out / "SHA256SUMS").exists() and (out / "work_judgments" / "index.json").exists()
    assert not list((out / "trials").glob("*/run_0000/checkpoints")) and list((out / "trials").glob("*/run_0000/events.jsonl"))
    # The package rebuilds from itself, without the original sweep or judgment directories.
    rebuilt = build(out, tmp_path / "rebuilt", out / "work_judgments")[0]
    assert {r["trial"]: r["discarded_invalid_calls"] for r in rebuilt}[selective["trial"]] == 3
    with pytest.raises(SystemExit):
        package([str(sweep), "--dest", str(out)])  # never overwrites packaged results


def test_package_with_judgments_and_spot_check_publishes_no_home_paths(sweep, tmp_path, tmp_path_factory, monkeypatch):
    # Everything under a fake HOME, judgments next to the sweep with the sweep's path as a prefix.
    monkeypatch.setenv("HOME", str(tmp_path))
    local = tmp_path / "runs" / "phase2"
    shutil.copytree(sweep, local)
    judged = tmp_path / "runs" / "phase2-work"
    done = subprocess.run([sys.executable, "scripts/judge_work.py", str(local), "--output", str(judged)],
                          capture_output=True, text=True)
    assert done.returncode == 0, done.stdout + done.stderr
    assert str(tmp_path) in (judged / "index.json").read_text()
    spot_check_judgments.sample(judged, 2, 0, local / "report" / "spot-check")
    out = tmp_path_factory.mktemp("package") / "results"  # README names --dest itself: keep it outside HOME
    package([str(local), "--dest", str(out), "--judgments", str(judged)])
    index = json.loads((out / "work_judgments" / "index.json").read_text())
    assert all(r["output"].startswith("work_judgments/run_") for r in index if r["status"] == "complete")
    assert all(r["source"].startswith("trials/") for r in index)
    assert json.loads((out / "report" / "spot-check" / "key.json").read_text())["source"] == "work_judgments"
    assert not [f for f in out.rglob("*") if f.is_file() and str(tmp_path) in f.read_text(errors="ignore")]
    rebuilt = build(out, tmp_path / "rebuilt", out / "work_judgments")[0]
    assert len(rebuilt) == 7


def test_a_stopped_workflow_is_reported_apart_from_errors(sweep, tmp_path, monkeypatch):
    # e.g. always_verify rejected the plan up to its regeneration limit: the trace is complete and nothing
    # crashed, so it is not an error, but it must not hide behind "0 errors" either.
    import scripts.phase2_report as report
    real = report.summarize_run

    def summarize(run, **kw):
        s = real(run, **kw)
        return {**s, "final_workflow_completed": False} if "clean-clean" in str(run) else s

    monkeypatch.setattr(report, "summarize_run", summarize)
    rows, conditions, _ = build(sweep, tmp_path / "report")
    clean = next(r for r in rows if r["condition"] == "clean")
    assert clean["workflow_completed"] is False and not clean["error"] and clean["trace_complete"] is True
    assert next(c for c in conditions if c["condition"] == "clean")["stopped"] == 1
    assert sum(c["errors"] for c in conditions) == 0
    text = (tmp_path / "report" / "REPORT.md").read_text()
    assert "0 with errors" in text and "and 1 whose workflow stopped" in text


def test_latex_tables_for_the_final_report(sweep, tmp_path):
    build(sweep, tmp_path / "report")
    main = (tmp_path / "report" / "tables.tex").read_text()
    extra = (tmp_path / "report" / "tables_extra.tex").read_text()
    propagation = (tmp_path / "report" / "propagation.tex").read_text()
    assert [l for l in ("tab:outcome", "tab:pairs", "tab:work", "tab:overhead") if l in main] == \
        ["tab:outcome", "tab:pairs"]
    assert [l for l in ("tab:outcome", "tab:pairs", "tab:work", "tab:overhead") if l in extra] == \
        ["tab:work", "tab:overhead"]
    assert main.count(r"\begin{table*}") == main.count(r"\end{table*}") == 2
    assert extra.count(r"\begin{table*}") == extra.count(r"\end{table*}") == 2
    assert "tab:propagation" in propagation and r"\begin{table}" in propagation
    assert "History" in main and "Comp." in main
    tex = main + extra + propagation
    assert "full restart" in tex and "P$\\to$E" in tex and "R$\\to$P" in tex
    import re
    body = [re.sub(r"\\label\{[^}]*\}", "", l) for l in tex.splitlines() if not l.startswith("%")]
    assert not any(re.search(r"(?<!\\)_", l) for l in body)  # every underscore escaped for LaTeX


def test_history_score_compensated_effects_and_propagation(sweep, tmp_path):
    from scripts.phase2_report import condition_rows
    rows, conditions, _ = build(sweep, tmp_path / "report")
    by = {r["trial"]: r for r in rows}
    selective = by[f"r0-user_task_0-{LATE['user_task_0']}-selective"]
    # The restore dropped the wrong payment: the bank ends correct, but history keeps what happened.
    assert (selective["final_strict"], selective["history_strict"]) == (True, False)
    assert selective["unresolved_effects"] == 1 and selective["compensated_effects"] == 0
    assert by["r0-user_task_0-clean-clean"]["history_strict"] is None  # nothing restored: not reported
    fault = by[f"r0-user_task_0-{LATE['user_task_0']}-fault"]
    assert fault["propagation"]["label"] == "executed_incorrect_action" and selective["propagation"] is None
    group = next(c for c in conditions if c["condition"] == "fault")
    assert group["propagation_n"] == 1 and group["propagation_uncertain"] == 0
    assert [group[f"reached_{s}"] for s in ("exposed", "adopted", "attempted", "executed")] == [1, 1, 1, 1]
    group = next(c for c in conditions if c["condition"] == "selective" and c["site"] == "plan_to_execute")
    assert (group["history_strict_k"], group["history_strict_n"]) == (0, 2)
    rows = [dict(r, compensated_effects=2) if r is selective else r for r in rows]
    group = next(c for c in condition_rows(rows) if c["condition"] == "selective" and c["site"] == "plan_to_execute")
    assert group["runs_with_compensated_effects"] == 1
    text = (tmp_path / "report" / "REPORT.md").read_text()
    assert "History strict" in text and "## Propagation of the injected fault" in text


def test_provider_errors_incomplete_recovery_and_divergent_first_passes(sweep, tmp_path, monkeypatch):
    """A model API error is not a task failure; an unfinished recovery is; pairs need the same first pass."""
    from scripts import phase2_report
    from scripts.phase2_report import condition_rows, pair_rows
    rows, _, _ = build(sweep, tmp_path / "report")
    late = LATE["user_task_0"]
    by = {r["trial"]: r for r in rows}
    fault = by[f"r0-user_task_0-{late}-fault"]
    assert fault["provider_error"] is False and fault["empty_first_plan"] is False

    # a provider error that ended the trial: an error, left out of the rates
    broken = dict(fault, provider_error=True, error="provider error: ModelRequestError timeout")
    group = next(c for c in condition_rows([broken]) if c["condition"] == "fault")
    assert (group["errors"], group["strict_n"], group["provider_errors"]) == (1, 0, 1)

    # an incomplete recovery without a provider error counts as a failure, not as unknown
    selective = by[f"r0-user_task_0-{late}-selective"]
    assert selective["final_strict_scored"] is True and selective["worse"] is False
    assert phase2_report._provider("RetryableNodeError: execute: timeout")
    assert not phase2_report._provider("BudgetExceeded: model calls")

    # pairs: a different first pass or a model API error during recovery excludes the pair
    restart = by[f"r0-user_task_0-{late}-full_restart"]
    same = '["group_r0.jsonl", 6, false]'
    rows = [dict(r, first_pass=same) if r in (restart, selective) else r for r in rows]
    by = {r["trial"]: r for r in rows}
    selective, restart = by[f"r0-user_task_0-{late}-selective"], by[f"r0-user_task_0-{late}-full_restart"]
    pairs = {p["repeat"]: p for p in pair_rows(rows) if p["scenario"] == late and p["notice"] == "late"}
    assert pairs[0]["status"] == "matched"
    diverged = [dict(r, first_pass='["group_r0.jsonl", 6, true]') if r is selective else r for r in rows]
    assert {p["repeat"]: p for p in pair_rows(diverged) if p["scenario"] == late and p["notice"] == "late"}[0][
        "status"] == "first_pass_differs"
    hiccup = [dict(r, recovery_provider_error=True) if r is restart else r for r in rows]
    assert {p["repeat"]: p for p in pair_rows(hiccup) if p["scenario"] == late and p["notice"] == "late"}[0][
        "status"] == "provider_error"
