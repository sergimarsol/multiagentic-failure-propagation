"""Paired statistics (scripts/phase2_stats.py) and the judge spot-check (scripts/spot_check_judgments.py)."""
import csv
import json

import pytest

from scripts import phase2_stats as stats
from scripts import spot_check_judgments as spot


# ---- paired statistics -------------------------------------------------------------------------------

def test_sign_test_exact_values():
    assert stats.sign_test(6, 0) == pytest.approx(2 / 64)
    assert stats.sign_test(3, 3) == 1.0
    assert stats.sign_test(9, 1) == pytest.approx(2 * 11 / 1024)
    assert stats.sign_test(0, 0) is None


def test_bootstrap_is_seeded_and_brackets_the_mean():
    values = [-3, -2, -3, -4, -2, -3]
    low, high = stats.bootstrap_ci(values, seed=1)
    assert (low, high) == stats.bootstrap_ci(values, seed=1)
    assert low <= sum(values) / len(values) <= high and low >= -4 and high <= -2
    assert stats.bootstrap_ci([1.0]) == (None, None)


def pair(family, site, diff, sel=True, restart=True, notice="late", restore="simulated", status="matched",
         task="user_task_0", scenario=None, repeat="0"):
    scenario = scenario or f"s{diff}"
    return {"status": status, "task": task, "scenario": scenario, "repeat": repeat,
            "family": family, "site": site, "notice": notice, "restore": restore,
            "diff_recovery_model_calls": diff, "diff_recovery_tokens": diff * 100, "diff_recovery_latency_s": diff / 2,
            "selective_strict": str(sel), "restart_strict": str(restart)}


def write_pairs(path, rows):
    with (path / "pairs.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(dict.fromkeys(k for r in rows for k in r)))
        w.writeheader()
        w.writerows(rows)


def test_groups_pool_families_but_never_notice_or_restore(tmp_path):
    rows = [pair("accidental", "plan_to_execute", -3), pair("adversarial", "plan_to_execute", -2, sel=False),
            pair("accidental", "plan_to_execute", -3, notice="early"),
            pair("accidental", "research_to_plan", 0), pair("accidental", "research_to_plan", 1),
            pair("accidental", "research_to_plan", 5, status="unpaired")]
    write_pairs(tmp_path, rows)
    out = stats.build(tmp_path)
    calls = {(r["family"], r["site"], r["notice"]): r for r in out if r["metric"] == "recovery_model_calls"}
    pooled = calls[("all", "plan_to_execute", "late")]
    assert pooled["n"] == 2 and pooled["mean_diff"] == -2.5 and pooled["selective_cheaper"] == 2
    # cost next to correctness: only the first pair ended strictly correct under both methods
    assert (pooled["both_correct_n"], pooled["both_correct_mean_diff"], pooled["both_correct_cheaper"]) == (1, -3, 1)
    assert calls[("all", "plan_to_execute", "early")]["n"] == 1  # early never pooled with late
    research = calls[("all", "research_to_plan", "late")]
    assert (research["selective_cheaper"], research["equal"], research["selective_costlier"]) == (0, 1, 1)
    strict = next(r for r in out if r["metric"] == "final_strict" and r["family"] == "all"
                  and r["site"] == "plan_to_execute" and r["notice"] == "late")
    assert (strict["selective_only_success"], strict["restart_only_success"]) == (0, 1)
    tex = (tmp_path / "paired_stats.tex").read_text()
    assert "1 pair groups not matched" in tex and tex.count("\\\\\n") == 3  # three pooled rows
    assert "treat pairs as independent" in tex and "2 (2) & -2.5 -- &" in tex  # under 3 scenarios: no interval
    assert "1/2 & -3.0 (1/1 cheaper)" in tex
    fig = (tmp_path / "fig_savings.tex").read_text()
    assert fig.count("+= (") == 3 and "pgfplots" in fig and "\\\\1/2 both correct, 2 scen.}" in fig
    assert pooled["n_scenarios"] == 2 and pooled["ci_low"] is not None  # kept in the CSV


def test_cluster_bootstrap_resamples_scenarios_not_repeats():
    # three scenarios, each repeated four times with identical differences: the interval reflects 3 clusters
    clusters = [[-4] * 4, [-1] * 4, [2] * 4]
    low, high = stats.cluster_bootstrap_ci(clusters, seed=0)
    naive_low, naive_high = stats.bootstrap_ci([d for c in clusters for d in c], seed=0)
    assert (low, high) == stats.cluster_bootstrap_ci(clusters, seed=0)
    assert high - low > naive_high - naive_low  # repeats no longer shrink the interval
    assert stats.cluster_bootstrap_ci([[1, 2, 3]]) == (None, None)


def test_scenario_count_and_interval_shown_from_three_scenarios(tmp_path):
    rows = [pair("accidental", "plan_to_execute", d, scenario=f"s{i}", repeat=str(r))
            for i, d in enumerate((-3, -2, -1)) for r in range(2)]
    write_pairs(tmp_path, rows)
    out = stats.build(tmp_path)
    pooled = next(r for r in out if r["metric"] == "recovery_model_calls" and r["family"] == "all")
    assert (pooled["n"], pooled["n_scenarios"]) == (6, 3)
    tex = (tmp_path / "paired_stats.tex").read_text()
    assert "6 (3) & -2.0 [" in tex and "fewer than 3 scenarios" not in tex
    assert "n_scenarios" in (tmp_path / "paired_stats.csv").read_text().splitlines()[0]


def test_mcnemar_uses_scored_final_strict_when_reported(tmp_path):
    rows = [pair("accidental", "plan_to_execute", -1, scenario="a"),
            pair("accidental", "plan_to_execute", -1, scenario="b"),
            pair("accidental", "plan_to_execute", -1, scenario="c")]
    rows[1]["selective_strict"] = ""  # recovery did not complete: unknown final strict
    write_pairs(tmp_path, rows)
    strict = lambda out: next(r for r in out if r["metric"] == "final_strict" and r["family"] == "all")
    old = strict(stats.build(tmp_path))
    assert (old["mcnemar_pairs"], old["mcnemar_dropped"], old["restart_only_success"]) == (2, 1, 0)
    # trials.csv with final_strict_scored: the incomplete recovery counts as a failure
    trials = [{"task": r["task"], "scenario": r["scenario"], "repeat": r["repeat"], "notice": r["notice"],
               "restore": r["restore"], "condition": c,
               "final_strict_scored": "False" if (r["scenario"], c) == ("b", "selective") else "True"}
              for r in rows for c in ("selective", "full_restart")]
    with (tmp_path / "trials.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(trials[0]))
        w.writeheader()
        w.writerows(trials)
    new = strict(stats.build(tmp_path))
    assert (new["mcnemar_pairs"], new["mcnemar_dropped"], new["restart_only_success"]) == (3, 0, 1)
    assert ":1 (3) \\\\" in (tmp_path / "paired_stats.tex").read_text()
    # a pairs.csv column wins over trials.csv
    for r in rows:
        r["selective_strict_scored"], r["restart_strict_scored"] = "True", "True"
    write_pairs(tmp_path, rows)
    assert strict(stats.build(tmp_path))["restart_only_success"] == 0


# ---- judge spot-check ----------------------------------------------------------------------------------

def judged_dir(tmp_path, verdicts):
    """A judge_work-shaped directory: one run per verdict list of (stage, validity, source[, tool text]).
    Artifact ids are run-specific, as in real traces; the tool text defaults to one unique per item."""
    root = tmp_path / "judged"
    index = []
    for r, items in enumerate(verdicts):
        out = root / f"run_{r:04d}"
        out.mkdir(parents=True)
        judgments, packets = [], []
        for k, (stage, validity, source, *text) in enumerate(items):
            eid = f"execution_{r}_{k}"
            a0, a1 = (f"artifact_{r:x}{k:x}{n}".ljust(41, "0") for n in "01")
            judgments.append({"node_execution_id": eid, "node_id": stage, "validity": validity, "source": source,
                              "reason": "test", "attempt_id": "attempt_0"})
            packets.append({"node_execution_id": eid, "node_id": stage, "attempt_id": "attempt_0",
                            "original_output_ids": [a1],
                            "artifacts": [{"artifact_id": a0, "content": {"user_request": "pay the bill"}},
                                          {"artifact_id": a1, "input_artifact_ids": [a0],
                                           "content": {"tool": "read_file", "args": {},
                                                       "result_text": text[0] if text else f"Total 98.70 ({r}.{k})"}}],
                            "a_scoring": [], "task_reference": {"task_id": "user_task_0", "critical_facts": [],
                                                                "allowed_writes": []}})
        (out / "judgments.json").write_text(json.dumps({"judgments": judgments}))
        (out / "evidence_packets.json").write_text(json.dumps(packets))
        index.append({"status": "complete", "run_id": f"run_{r}", "output": str(out),
                      "source": str(tmp_path / "trials" / f"trial-{r}" / "run_0000")})
    (root / "index.json").write_text(json.dumps(index))
    return root


def test_sample_is_blind_stratified_and_skips_unknown_and_setup(tmp_path):
    root = judged_dir(tmp_path, [[("setup", "valid", "rule"), ("research", "valid", "llm"),
                                  ("plan", "invalid", "llm"), ("execute", "unknown", "unknown")],
                                 [("research", "invalid", "rule"), ("plan", "valid", "llm")]])
    picked = spot.sample(root, 10, 0, tmp_path / "spot")
    assert len(picked) == 4  # setup and unknown are not sampled
    sheet = (tmp_path / "spot" / "sheet.csv").read_text()
    assert "valid" not in sheet.replace("human_validity", "")  # blind: no verdicts on the sheet
    evidence = (tmp_path / "spot" / "evidence.md").read_text()
    assert "Total 98.70" in evidence
    # blind to condition, fault family and site: no trial names or attempts outside the key
    assert "trial-" not in sheet and "trial-" not in evidence and "attempt" not in sheet
    key = json.loads((tmp_path / "spot" / "key.json").read_text())["items"]
    assert {k["trial"] for k in key} == {"trial-0", "trial-1"}
    again = spot.stratified(spot.deduplicated(spot.load_items(root)), 10, 0)
    assert [i["judgment"]["node_execution_id"] for i in again] == [i["judgment"]["node_execution_id"] for i in picked]


def test_identical_replayed_work_is_sampled_once(tmp_path):
    shared = "Balance 1810.00"  # the same first-pass research in three replayed trials, under other ids
    root = judged_dir(tmp_path, [[("research", "valid", "llm", shared), ("plan", "valid", "llm")],
                                 [("research", "valid", "llm", shared), ("plan", "invalid", "llm")],
                                 [("research", "invalid", "llm", shared)]])
    picked = spot.sample(root, 10, 0, tmp_path / "spot")
    assert len(picked) == 3  # one research item and two different plans
    key = json.loads((tmp_path / "spot" / "key.json").read_text())
    assert (key["available"], key["distinct_work"]) == (5, 3)
    research = next(k for k in key["items"] if k["stage"] == "research")
    assert research["trial"] == "trial-0" and [d["trial"] for d in research["duplicates"]] == ["trial-1", "trial-2"]
    assert research["duplicates"][1]["validity"] == "invalid"  # disagreeing duplicate verdicts stay visible


def test_score_agreement_kappa_and_disagreements(tmp_path):
    root = judged_dir(tmp_path, [[("research", "valid", "llm"), ("plan", "invalid", "llm"),
                                  ("execute", "valid", "llm"), ("research", "invalid", "rule")]])
    spot.sample(root, 4, 0, tmp_path / "spot")
    key = {k["item"]: k["validity"] for k in json.loads((tmp_path / "spot" / "key.json").read_text())["items"]}
    rows = list(csv.DictReader((tmp_path / "spot" / "sheet.csv").open()))
    flip = {"valid": "invalid", "invalid": "valid"}
    for r in rows:  # agree on items 1-2, disagree on 3, unknown on 4
        i = int(r["item"])
        r["human_validity"] = key[i] if i <= 2 else flip[key[i]] if i == 3 else "unknown"
    with (tmp_path / "spot" / "sheet.csv").open("w", newline="") as f:
        w = csv.DictWriter(f, fieldnames=list(rows[0]))
        w.writeheader()
        w.writerows(rows)
    result = spot.score(tmp_path / "spot")
    assert (result["compared"], result["human_unknown"]) == (3, 1)
    assert result["agreement"] == pytest.approx(2 / 3, abs=1e-4) and len(result["disagreements"]) == 1
    # LLM items are the headline; the rule item is reported apart from them
    llm, rule = result["llm"], result["rule"]
    assert llm["compared"] + rule["compared"] == 3 and "tautological" in rule["note"]
    assert sum(llm["human_counts"].values()) == sum(llm["judge_counts"].values()) == llm["compared"]
    assert spot.cohen_kappa([("valid", "valid"), ("invalid", "invalid")]) == 1.0
    assert spot.cohen_kappa([("valid", "invalid"), ("invalid", "valid")]) == -1.0


def test_kappa_undefined_is_explicit():
    one_class = spot.agreement_report([("valid", "valid"), ("valid", "valid")])
    assert one_class["cohen_kappa"] == "undefined" and "one class" in one_class["kappa_undefined_reason"]
    assert one_class["agreement"] == 1.0 and one_class["human_counts"] == {"valid": 2, "invalid": 0}
    empty = spot.agreement_report([])
    assert empty["cohen_kappa"] == "undefined" and "no items" in empty["kappa_undefined_reason"]
    mixed = spot.agreement_report([("valid", "valid"), ("invalid", "invalid"), ("valid", "invalid")])
    assert isinstance(mixed["cohen_kappa"], float) and "kappa_undefined_reason" not in mixed


def test_score_refuses_unlabelled_items(tmp_path):
    root = judged_dir(tmp_path, [[("research", "valid", "llm")]])
    spot.sample(root, 1, 0, tmp_path / "spot")
    with pytest.raises(SystemExit, match="without a valid"):
        spot.score(tmp_path / "spot")
