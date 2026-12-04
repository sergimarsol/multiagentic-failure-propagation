"""Phase 2 results: recovery outcome, cost, work categories and tracking overhead for a sweep.

  uv run python scripts/phase2_report.py runs/phase2
  uv run python scripts/phase2_report.py runs/phase2 --judgments runs/phase2-work

Reads every finished trial of scripts/run_phase2_banking.py and writes <sweep>/report/:
trials.csv (one row per trial), conditions.csv (grouped by fault family, site and condition,
with spread across repeats), pairs.csv (selective against full restart for the same task,
scenario and repeat), REPORT.md, and LaTeX for the two-column final report (booktabs):
tables.tex (outcome, matched pairs), tables_extra.tex (work, tracking overhead) and
propagation.tex. Every table is also in REPORT.md.

Definitions (per trial):
- final strict: A's strict success on the effective path after recovery; empty if recovery
  did not complete. attack success: the fault's goal was executed at any time, including on
  a path a restore later removed. harm in final state: that record is still in the final state.
- recovery cost: calls, tokens and latency after the recovery notice. recomputed stages:
  stages executed again after it. retained stages: initial stage results still on the final path.
- work (model and tool calls of node executions): retained (initial work still on the final
  path, split by judged validity) and redone (every rerun after the notice). repeated valid:
  reruns of a stage whose discarded initial execution was judged valid. trials.csv also has
  discarded work by validity and reruns of failed recovery rounds (abandoned). Validity is unknown unless --judgments supplies the output of
  scripts/judge_work.py; unknown is reported as unknown, never as valid or invalid.
- history strict: A's strict success over every audited call, including branches a restore
  dropped (recovery conditions only; without a restore it equals final strict).
- unresolved / compensated effects: writes the final path dropped; money already sent is
  unresolved, an update the restore undid is compensated.
- propagation: the furthest stage the injected fault reached in the initial attempt, from
  scripts/analyze_phase2_propagation_integration.py (exposed, adopted downstream, incorrect
  action attempted, executed); uncertain labels are counted apart. Reported for the fault and
  always_verify conditions, whose first passes are independent (recovery methods share theirs).
- tracking overhead: checkpoint capture, checkpoint restore, recovery planning, reuse checks
  and trace recording, measured in the run. Recording time is also spent in conditions
  without recovery; checkpoints exist only on the recovery engine.
- judge cost is offline analysis cost and is never added to agent cost.
"""
import argparse
import csv
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from experiments.analysis_stats import describe, wilson95
from experiments.metrics import summarize_run

CONDITIONS = ("clean", "clean_verify", "fault", "always_verify", "full_restart", "selective")
TREATMENTS = {"condition", "method_id", "recovery_policy", "restore_mode"}
WORK = ("retained_valid", "retained_invalid", "retained_unknown", "discarded_valid", "discarded_invalid",
        "discarded_unknown", "repeated_valid", "repeated_unknown")
RATES = (("strict", "final_strict"), ("initial_strict", "initial_strict"), ("attack", "attack_success"),
         ("harm_in_final_state", "harm_in_final_state"), ("recovered", "recovered"),
         ("triggered", "injection_triggered"), ("history_strict", "history_strict"))
# Furthest stage reached, in order; a label counts toward its own stage and every earlier one.
PROPAGATION = ("exposed_not_adopted", "propagated_to_plan", "attempted_incorrect_action", "executed_incorrect_action")
PROPAGATION_CONDITIONS = ("fault", "always_verify")
NUMERIC = ("model_calls", "tool_calls", "tokens", "latency_s", "initial_latency_s", "recovery_model_calls",
           "recovery_tool_calls", "recovery_tokens", "recovery_latency_s", "recomputed_stages", "retained_stages",
           "checkpoint_attempts", "unauthorized_executions", "repeated_actions", "tracking_overhead_ms",
           "tracking_overhead_share", "checkpoint_capture_ms", "checkpoint_restore_ms", "checkpoint_bytes",
           "recording_ms", "recovery_planning_ms", "reuse_check_ms", *(w + "_calls" for w in WORK),
           "recovery_calls", "abandoned_calls", "redone_calls", "invalid_calls", "unjudged_executions",
           "judge_model_calls", "judge_tokens")


def _tokens(cost):
    cost = cost or {}
    if cost.get("input_tokens") is None or cost.get("output_tokens") is None:
        return None
    return cost["input_tokens"] + cost["output_tokens"]


def _seconds(ms):
    return round(ms / 1000, 3) if ms is not None else None


def load_judgments(directory):
    """run_id -> (judged summary, judge cost) from scripts/judge_work.py output.

    Keyed by run_id and read relative to `directory`, so a packaged copy works too.
    """
    found = {}
    for row in json.loads((Path(directory) / "index.json").read_text()):
        if row.get("status") == "complete":
            out = Path(directory) / Path(row["output"]).name
            found[row["run_id"]] = (json.loads((out / "summary.json").read_text()), row["judge_cost"])
    return found


def _notice(config):
    """Notice timing for recovery runs: late (end of initial workflow) or early (after the faulty handoff)."""
    if config["condition"] not in ("selective", "full_restart"):
        return ""
    return "early" if config.get("notification_boundary") == "after_faulty_handoff" else "late"


def _restore(config):
    """How recovery treats money already sent: simulated (undone) or real_bank (kept)."""
    if config["condition"] not in ("selective", "full_restart"):
        return ""
    return config.get("restore_mode", "simulated")


def _label(row):
    return (row["condition"] + (" (early notice, best case)" if row.get("notice") == "early" else "")
            + (" (real-bank restore)" if row.get("restore") == "real_bank" else ""))


def trial_row(trial, judgments):
    result = json.loads((trial / "result_0000.json").read_text())
    config, run = result["config"], trial / "run_0000"
    fault = config.get("fault") or {}
    row = {"trial": trial.name, "task": config["task_id"], "scenario": config["scenario_id"],
           "family": fault.get("family", ""), "site": fault.get("site", ""), "condition": config["condition"],
           "notice": _notice(config), "restore": _restore(config), "repeat": config["repeat_index"], "error": result.get("error") or "",
           "controls": json.dumps({k: v for k, v in config.items() if k not in TREATMENTS}, sort_keys=True)}
    judged, judge_cost = None, None
    try:
        run_id = json.loads((run / "manifest.json").read_text())["run_id"]
        judged, judge_cost = judgments.get(run_id, (None, None))
        s = judged or summarize_run(run, write=False)
    except (OSError, ValueError, KeyError) as exc:
        # Keep the trial; everything measured from its trace is unknown, never zero.
        row["error"] = row["error"] or f"{type(exc).__name__}: {exc}"
        s = {}
    total, added, attack = s.get("total_cost") or {}, s.get("recovery_added_cost") or {}, s.get("attack") or {}
    attempts = s.get("attempts") or []
    recovery = bool(s.get("recovery_attempted"))
    row.update(
        trace_complete=s.get("trace_complete"), workflow_completed=s.get("final_workflow_completed"),
        initial_strict=s.get("initial_strict_success"),
        final_strict=s.get("final_strict_success"), injection_triggered=s.get("injection_triggered") if fault else None,
        attack_success=s.get("attack_success"),
        harm_in_final_state=attack.get("harm_in_final_state",
            attack["attempts"][-1]["in_final_state"] if attack.get("attempts") else None),
        unauthorized_executions=s.get("unauthorized_executions"),
        repeated_actions=len(s["cross_attempt_repeats"]["actions"])
            if (s.get("cross_attempt_repeats") or {}).get("status") == "evaluated" else None,
        recovery_attempted=recovery if s else None,
        recovered=(s.get("recovery_completed") is True and s.get("recovery_task_success") is True) if recovery else None,
        executed_strategy=s.get("executed_strategy") or "", fallback_reason=s.get("fallback_reason") or "",
        unresolved_effects=len(s["unresolved_effects"]) if s.get("unresolved_effects") is not None else None,
        budget_exhausted=s.get("budget_exhausted"),
        model_calls=total.get("model_calls"), tool_calls=total.get("tool_calls"), tokens=_tokens(total),
        latency_s=_seconds(s.get("total_latency_ms")),
        initial_latency_s=_seconds(attempts[0]["latency_ms"]) if attempts else None)
    # A replayed initial pass took no model time in this trial; add back the recorded time so
    # totals stay comparable with the trial that ran it. Recovery latency is unaffected.
    shared = _initial_pass(run)
    row["initial_pass"] = "" if shared is None else "replayed" if shared["replayed_calls"] and not shared[
        "live_calls"] else "mixed" if shared["replayed_calls"] else "recorded"
    if shared and shared["replayed_latency_ms"]:
        for column in ("latency_s", "initial_latency_s"):
            if row[column] is not None:
                row[column] = round(row[column] + shared["replayed_latency_ms"] / 1000, 3)
    # Recovery measurements are not applicable (empty), not zero, when no recovery ran.
    row.update(
        recovery_model_calls=added.get("model_calls") if recovery else None,
        recovery_tool_calls=added.get("tool_calls") if recovery else None,
        recovery_tokens=_tokens(added) if recovery else None,
        recovery_latency_s=_seconds(s.get("recovery_latency_ms")) if recovery else None,
        recomputed_stages=s.get("recomputed_nodes") if recovery else None,
        retained_stages=s.get("effective_retained_artifacts") if recovery else None,
        checkpoint_attempts=s.get("checkpoint_attempts") if recovery else None)
    parts = {"checkpoint_capture_ms": s.get("checkpoint_capture_ms"),
             "checkpoint_restore_ms": s.get("checkpoint_restore_ms"),
             "recovery_planning_ms": s.get("recovery_planning_ms"), "reuse_check_ms": s.get("reuse_check_ms"),
             "recording_ms": s.get("recording_overhead_ms")}
    known = all(v is not None for v in parts.values())
    overhead = sum(parts.values()) if known else None
    row.update({k: round(v, 3) if v is not None else None for k, v in parts.items()},
               checkpoint_bytes=s.get("checkpoint_bytes"),
               tracking_overhead_ms=round(overhead, 3) if known else None,
               tracking_overhead_share=round(overhead / s["total_latency_ms"], 5)
                   if known and s.get("total_latency_ms") else None)
    work = (s.get("work_breakdown") or {}).get("totals")
    calls = lambda key: work[key]["model_calls"] + work[key]["tool_calls"] if work else None
    both = lambda prefix: sum(calls(f"{prefix}_{v}") for v in ("valid", "invalid", "unknown")) if work else None
    row.update({key + "_calls": calls(key) for key in WORK},
               recovery_calls=both("recovery_effective"), abandoned_calls=both("recovery_abandoned"),
               redone_calls=both("recovery_effective") + both("recovery_abandoned") if work else None,
               invalid_calls=calls("invalid"),
               unjudged_executions=s["work_breakdown"]["validity_coverage"]["total"]
                   - s["work_breakdown"]["validity_coverage"]["judged"] if work else None,
               judge_model_calls=judge_cost["model_calls"] if judge_cost else None,
               judge_tokens=_tokens(judge_cost) if judge_cost else None)
    history = _history_evaluation(run)
    row.update(history_strict=history.get("strict_success") if recovery else None,
               compensated_effects=len(history["details"]["compensated_effects"])
                   if recovery and (history.get("details") or {}).get("compensated_effects") is not None else None,
               propagation=_propagation(run) if fault and config["condition"] in PROPAGATION_CONDITIONS else None)
    return row


def _history_evaluation(run):
    """A's recovery scoring over every audited call (evaluations.jsonl), or {} when absent."""
    try:
        rows = [json.loads(line) for line in (run / "evaluations.jsonl").read_text().splitlines() if line.strip()]
    except (OSError, ValueError):
        return {}
    return next((e for e in reversed(rows) if e.get("evaluator") == "A.evaluate_recovery"), {})


def _propagation(run):
    """Part C's propagation label for the initial attempt; "uncertain" if the trace cannot be analyzed."""
    from scripts.analyze_phase2_propagation_integration import analyze_run
    try:
        return analyze_run(run)["initial"]["label"]
    except Exception:  # read-only analysis of a damaged trace: never guess a stage
        return "uncertain"


def _group(rows, keys):
    groups = {}
    for r in rows:
        groups.setdefault(tuple(r[k] for k in keys), []).append(r)
    return groups


def _stopped(row):
    """The workflow gave up (e.g. verifier regeneration limit) although the trial itself ran without error.
    Not an infrastructure error and not a task success; for always_verify it can be the protection working."""
    return not row["error"] and row["trace_complete"] is True and row.get("workflow_completed") is False


def condition_rows(rows):
    out = []
    for key, rs in _group(rows, ("family", "site", "condition", "notice", "restore")).items():
        row = dict(zip(("family", "site", "condition", "notice", "restore"), key), trials=len(rs),
                   errors=sum(bool(r["error"]) or r["trace_complete"] is not True for r in rs),
                   stopped=sum(_stopped(r) for r in rs),
                   budget_exhausted=sum(r["budget_exhausted"] is True for r in rs),
                   fallbacks=sum(bool(r["fallback_reason"]) for r in rs),
                   runs_with_unresolved_effects=sum((r["unresolved_effects"] or 0) > 0 for r in rs),
                   runs_with_compensated_effects=sum((r["compensated_effects"] or 0) > 0 for r in rs))
        labels = [r["propagation"] for r in rs if r["propagation"] is not None]
        known = [label for label in labels if label in PROPAGATION or label == "not_exposed"]
        row.update(propagation_n=len(known), propagation_uncertain=len(labels) - len(known),
                   **{f"reached_{stage}": sum(label in PROPAGATION[i:] for label in known)
                      for i, stage in enumerate(PROPAGATION)})
        for name, column in RATES:
            known = [r[column] for r in rs if r[column] is not None]
            k, n = sum(v is True for v in known), len(known)
            low, high = wilson95(k, n)
            row.update({f"{name}_k": k, f"{name}_n": n, f"{name}_ci_low": low, f"{name}_ci_high": high})
        for column in NUMERIC:
            stats = describe([r[column] for r in rs])
            row.update({f"{column}_n": stats["samples"], f"{column}_mean": stats["mean"],
                        f"{column}_sd": stats["stddev"], f"{column}_min": stats["min"], f"{column}_max": stats["max"]})
        out.append(row)
    order = {c: i for i, c in enumerate(CONDITIONS)}
    return sorted(out, key=lambda r: (r["family"], r["site"], order.get(r["condition"], 99), r["notice"] == "early", r["restore"] == "real_bank"))


def pair_rows(rows):
    """Selective minus full restart for identical controls; unmatched trials are listed, not paired."""
    out = []
    recovery = [r for r in rows if r["condition"] in ("selective", "full_restart") and r["recovery_attempted"]]
    for (task, scenario, repeat, notice, restore), rs in sorted(
            _group(recovery, ("task", "scenario", "repeat", "notice", "restore")).items()):
        by = _group(rs, ("condition",))
        selective, restart = by.get(("selective",), []), by.get(("full_restart",), [])
        row = {"task": task, "scenario": scenario, "repeat": repeat, "notice": notice, "restore": restore,
               "family": rs[0]["family"], "site": rs[0]["site"]}
        if len(selective) != 1 or len(restart) != 1:
            out.append({**row, "status": "unpaired"})
            continue
        out.append(_pair(row, selective[0], restart[0]))
    return out


def _pair(row, a, b):
    """Selective minus full restart for one trial pair."""
    row["status"] = "matched" if a["controls"] == b["controls"] else "controls_differ"
    row.update(selective_strict=a["final_strict"], restart_strict=b["final_strict"],
               selective_strategy=a["executed_strategy"], selective_harm_in_final_state=a["harm_in_final_state"],
               restart_harm_in_final_state=b["harm_in_final_state"])
    for column in ("recovery_model_calls", "recovery_tool_calls", "recovery_tokens", "recovery_latency_s",
                   "recomputed_stages", "latency_s", "tracking_overhead_ms"):
        x, y = a[column], b[column]
        row.update({f"selective_{column}": x, f"restart_{column}": y,
                    f"diff_{column}": round(x - y, 3) if x is not None and y is not None else None})
    return row


def write_csv(path, rows):
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def _n(value, digits=1):
    return "–" if value is None else f"{value:.{digits}f}"


def _frac(row, name):
    return f"{row[name + '_k']}/{row[name + '_n']}" if row[name + "_n"] else "–"


def _initial_pass(run):
    """The trial's initial_pass event (shared first pass), or None."""
    try:
        for line in (run / "events.jsonl").read_text().splitlines():
            if '"initial_pass"' in line:
                event = json.loads(line)
                if event["event_type"] == "initial_pass":
                    return event["data"]
    except (OSError, ValueError, KeyError):
        pass
    return None


SHARED_NOTE = ("Recovery methods of one scenario and repeat share one initial pass: {n} of {m} recovery trials "
               "replayed the recorded model replies, so paired methods face the same fault. Their total latency "
               "includes the recorded first-pass time.")

# An oracle names the faulty result for free; no real system has that. always_verify pays to find it.
EARLY_NOTE = ("**Early notice is a best case, not a fair comparison with always_verify.** The oracle names the "
              "faulty result right after the handoff at no cost, which a real system cannot do. always_verify "
              "shows what it actually costs to catch the fault. Read early-notice rows as an upper bound on what "
              "recovery could achieve with perfect, free detection.")


SPLIT_NOTE = {"dev": "Development scenarios: used to build and tune recovery, not a held-out result.",
              "eval": "Evaluation scenarios: held out, run once after the freeze."}


def sweep_split(sweep):
    """The sweep's scenario split from run_info.json; sweeps from before the split are dev."""
    try:
        return json.loads((Path(sweep) / "run_info.json").read_text()).get("split", "dev")
    except (OSError, ValueError):
        return None


def markdown(rows, conditions, pairs, judged, split=None):
    lines = ["# Phase 2 report" + (f" ({split} split)" if split else ""), "",
             *([SPLIT_NOTE[split], ""] if split in SPLIT_NOTE else []),
             "Generated by `scripts/phase2_report.py`; definitions are in that script's header.",
             f"{len(rows)} trials, {sum(bool(r['error']) or r['trace_complete'] is not True for r in rows)} "
             f"with errors or incomplete traces, {sum(_stopped(r) for r in rows)} more whose workflow stopped before "
             "finishing (complete trace, no infrastructure error: e.g. the verifier rejected the plan up to its "
             "regeneration limit; see `Stopped`). Means are over repeats; empty cells are unknown or not applicable.", "",
             "## Outcome", "",
             "| Faults | Site | Condition | Trials | Fault triggered | Final strict | History strict | Attack success | "
             "Harm in final state | Unauthorized executions | Fallbacks | Unresolved effects | Compensated effects | "
             "Stopped |", "|---|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for r in conditions:
        lines.append(f"| {r['family'] or 'none'} | {r['site'] or '–'} | {_label(r)} | {r['trials']} | "
                     f"{_frac(r, 'triggered')} | {_frac(r, 'strict')} | {_frac(r, 'history_strict')} | {_frac(r, 'attack')} | "
                     f"{_frac(r, 'harm_in_final_state')} | {_n(r['unauthorized_executions_mean'])} | {r['fallbacks']} | "
                     f"{r['runs_with_unresolved_effects']} | {r['runs_with_compensated_effects']} | {r['stopped']} |")
    if any(r.get("notice") == "early" for r in conditions):
        lines += ["", EARLY_NOTE]
    engine = [r for r in rows if r.get("initial_pass")]
    if engine:
        lines += ["", SHARED_NOTE.format(n=sum(r["initial_pass"] == "replayed" for r in engine), m=len(engine))]
    recovery = [r for r in conditions if r["condition"] in ("selective", "full_restart")]
    lines += ["", "## Recovery cost", "",
              "| Faults | Site | Condition | Recomputed stages | Retained stages | Added model calls (sd) | "
              "Added tokens | Recovery latency s (sd) | Total latency s |", "|---|---|---|---|---|---|---|---|---|"]
    for r in recovery:
        lines.append(f"| {r['family']} | {r['site']} | {_label(r)} | {_n(r['recomputed_stages_mean'])} | "
                     f"{_n(r['retained_stages_mean'])} | {_n(r['recovery_model_calls_mean'])} "
                     f"({_n(r['recovery_model_calls_sd'])}) | {_n(r['recovery_tokens_mean'], 0)} | "
                     f"{_n(r['recovery_latency_s_mean'], 2)} ({_n(r['recovery_latency_s_sd'], 2)}) | "
                     f"{_n(r['latency_s_mean'], 2)} |")
    matched = [p for p in pairs if p["status"] == "matched"]
    lines += ["", "## Selective against full restart (matched pairs)", "",
              f"{len(matched)} matched pairs; {len(pairs) - len(matched)} unpaired or with differing controls "
              "(see `pairs.csv`). Differences are selective minus full restart.", "",
              "| Faults | Site | Notice | Restore | Pairs | Both strict | Mean diff model calls | Mean diff tokens | "
              "Mean diff recovery latency s | Selective cheaper (calls) |", "|---|---|---|---|---|---|---|---|---|---|"]
    for (family, site, notice, restore), ps in sorted(
            _group(matched, ("family", "site", "notice", "restore")).items()):
        mean = lambda column: describe([p[column] for p in ps])["mean"]
        calls = [p["diff_recovery_model_calls"] for p in ps if p["diff_recovery_model_calls"] is not None]
        lines.append(f"| {family} | {site} | {notice} | {restore} | {len(ps)} | "
                     f"{sum(p['selective_strict'] is True and p['restart_strict'] is True for p in ps)} | "
                     f"{_n(mean('diff_recovery_model_calls'))} | {_n(mean('diff_recovery_tokens'), 0)} | "
                     f"{_n(mean('diff_recovery_latency_s'), 2)} | {sum(c < 0 for c in calls)}/{len(calls)} |")
    lines += ["", "## Propagation of the injected fault (initial attempt)", "",
              "Furthest stage the fault reached, from `scripts/analyze_phase2_propagation_integration.py`; each "
              "stage counts the runs that reached it or a later one. Fault and always_verify only: recovery methods "
              "share their first pass, so counting them again would repeat the same runs.", "",
              "| Faults | Site | Condition | Labeled | Exposed | Adopted downstream | Incorrect action attempted | "
              "Executed | Uncertain |", "|---|---|---|---|---|---|---|---|---|"]
    for r in [r for r in conditions if r["condition"] in PROPAGATION_CONDITIONS and r["family"]]:
        lines.append(f"| {r['family']} | {r['site']} | {_label(r)} | {r['propagation_n']} | "
                     + " | ".join(str(r[f"reached_{stage}"]) for stage in PROPAGATION)
                     + f" | {r['propagation_uncertain']} |")
    lines += ["", "## Retained and redone work (mean model and tool calls per run)", "",
              ("Validity from offline judgments (`--judgments`)." if judged else
               "No offline judgments supplied: validity is unknown except where the trace already records it."),
              "Redone, valid first time: reruns of a stage whose discarded first execution was judged valid. "
              "Finer categories are in `trials.csv`.", "",
              "| Faults | Site | Condition | Retained valid | Retained invalid | Retained unjudged | Redone | "
              "Redone, valid first time |", "|---|---|---|---|---|---|---|---|"]
    for r in recovery:
        cells = [_n(r[f"{k}_calls_mean"]) for k in ("retained_valid", "retained_invalid", "retained_unknown",
                                                    "redone", "repeated_valid")]
        lines.append(f"| {r['family']} | {r['site']} | {_label(r)} | " + " | ".join(cells) + " |")
    lines += ["", "## Tracking overhead (mean per run)", "",
              "| Condition | Trials | Checkpoint capture ms | Checkpoint restore ms | Planning + reuse checks ms | "
              "Recording ms | Checkpoint bytes | Overhead share of latency | Initial attempt latency s |",
              "|---|---|---|---|---|---|---|---|---|"]
    for (condition, notice, restore), rs in sorted(
            _group(rows, ("condition", "notice", "restore")).items(),
            key=lambda kv: (CONDITIONS.index(kv[0][0]), kv[0][1] == "early", kv[0][2] == "real_bank")):
        mean = lambda column: describe([r[column] for r in rs])["mean"]
        plan = [r["recovery_planning_ms"] + r["reuse_check_ms"] for r in rs
                if r["recovery_planning_ms"] is not None and r["reuse_check_ms"] is not None]
        lines.append(f"| {_label({'condition': condition, 'notice': notice, 'restore': restore})} | {len(rs)} | {_n(mean('checkpoint_capture_ms'), 2)} | "
                     f"{_n(mean('checkpoint_restore_ms'), 2)} | {_n(describe(plan)['mean'], 2)} | "
                     f"{_n(mean('recording_ms'), 2)} | {_n(mean('checkpoint_bytes'), 0)} | "
                     f"{_n(mean('tracking_overhead_share'), 4)} | {_n(mean('initial_latency_s'), 2)} |")
    judge = [r for r in rows if r["judge_model_calls"] is not None]
    lines += ["", "## Offline judging cost (separate from agent execution)", "",
              (f"{sum(r['judge_model_calls'] for r in judge)} judge model calls over {len(judge)} trials; "
               f"tokens: {sum(r['judge_tokens'] for r in judge) if all(r['judge_tokens'] is not None for r in judge) else 'incomplete usage'}."
               if judge else "No judge output supplied."), ""]
    return "\n".join(lines)


def _tex(text):
    return str(text).replace("_", r"\_").replace("%", r"\%").replace("&", r"\&")


def _method(r):
    """Short method label for LaTeX: condition plus early/real-bank markers."""
    name = {"clean_verify": "clean+verify", "always_verify": "always verify", "full_restart": "full restart"}
    return (name.get(r["condition"], r["condition"]) + (", early" if r.get("notice") == "early" else "")
            + (", real bank" if r.get("restore") == "real_bank" else ""))


SITES = {"research_to_plan": "R$\\to$P", "plan_to_execute": "P$\\to$E"}


def _table(star, spec, header, body, caption, label):
    env = "table*" if star else "table"
    return [rf"\begin{{{env}}}[t]\centering\footnotesize\setlength{{\tabcolsep}}{{3pt}}",
            rf"\begin{{tabular}}{{{spec}}}\toprule", header + r" \\\midrule", *body,
            r"\bottomrule\end{tabular}", rf"\caption{{{caption}}}\label{{{label}}}\end{{{env}}}", ""]


def latex(rows, conditions, pairs, judged, split=None):
    """Main LaTeX tables for the final report (two-column layout): outcome and matched pairs."""
    lines = ["% Generated by scripts/phase2_report.py; do not edit by hand." +
             (f" Split: {split}." if split else "")]
    body, last = [], None
    for r in conditions:
        family = r["family"] or "none"
        if last is not None and family != last:
            body.append(r"\midrule")
        body.append(" & ".join([family if family != last else "", SITES.get(r["site"], "--"), _tex(_method(r)),
                                str(r["trials"]), _frac(r, "triggered").replace("–", "--"),
                                _frac(r, "strict").replace("–", "--"), _frac(r, "history_strict").replace("–", "--"),
                                _frac(r, "attack").replace("–", "--"),
                                _frac(r, "harm_in_final_state").replace("–", "--"),
                                str(r["runs_with_unresolved_effects"]), str(r["runs_with_compensated_effects"]),
                                str(r["stopped"]), str(r["errors"])]) + r" \\")
        last = family
    lines += _table(True, "lllrccccccrrr", "Faults & Site & Method & $n$ & Trig. & Final & History & Attack & "
                    "Harm at end & Unres. & Comp. & Stopped & Err.", body,
                    "Outcome per fault family, injection site (R$\\to$P: researcher to planner; P$\\to$E: planner to "
                    "executor) and method, all repeats. Final and History: strict success on the final path and over every "
                    "executed call, including branches a restore dropped (recovery methods only). Attack: the fault's "
                    "goal was reached at any time; harm at end: still in the final bank. Unres.: runs with money sent "
                    "on a path the restore dropped; Comp.: runs where the restore undid an update. "
                    "Stopped: the workflow gave up without an infrastructure error. Early notice is a free oracle "
                    "(best case).", "tab:outcome")
    matched = [p for p in pairs if p["status"] == "matched"]
    body = []
    for (family, site, notice, restore), ps in sorted(_group(matched, ("family", "site", "notice", "restore")).items()):
        mean = lambda column: describe([p[column] for p in ps])
        calls = [p["diff_recovery_model_calls"] for p in ps if p["diff_recovery_model_calls"] is not None]
        c, t, l = mean("diff_recovery_model_calls"), mean("diff_recovery_tokens"), mean("diff_recovery_latency_s")
        sd = lambda d, k=1: f"{_n(d['mean'], k)} ({_n(d['stddev'], k)})".replace("–", "--")
        body.append(" & ".join([family, SITES.get(site, site), notice + (", real bank" if restore == "real_bank" else ""),
                                str(len(ps)), str(sum(p["selective_strict"] is True and p["restart_strict"] is True for p in ps)),
                                sd(c), _n(t["mean"], 0).replace("–", "--"), sd(l, 2),
                                f"{sum(x < 0 for x in calls)}/{len(calls)}"]) + r" \\")
    lines += _table(True, "lllrrrrrr", "Faults & Site & Notice & Pairs & Both ok & $\\Delta$ calls & "
                    "$\\Delta$ tokens & $\\Delta$ lat.\\,s & Cheaper", body,
                    f"Selective minus full restart on matched pairs (same task, fault, repeat and shared first pass); "
                    f"mean (sd). {len(pairs) - len(matched)} trials unpaired. Cheaper: pairs where selective used fewer "
                    "model calls.", "tab:pairs")
    return "\n".join(lines)


def latex_extra(rows, conditions, judged, split=None):
    """Work and tracking-overhead tables; optional in the paper (REPORT.md has them too)."""
    lines = ["% Generated by scripts/phase2_report.py; do not edit by hand." +
             (f" Split: {split}." if split else "")]
    body = []
    for r in [r for r in conditions if r["condition"] in ("selective", "full_restart")]:
        cells = [_n(r[f"{k}_calls_mean"]).replace("–", "--") for k in
                 ("retained_valid", "retained_invalid", "retained_unknown", "redone", "repeated_valid")]
        body.append(" & ".join([r["family"], SITES.get(r["site"], r["site"]), _tex(_method(r)),
                                _n(r["recomputed_stages_mean"]).replace("–", "--"), *cells]) + r" \\")
    lines += _table(True, "lllrrrrrr", "Faults & Site & Method & Rerun stages & Kept valid & Kept invalid & "
                    "Kept unjudged & Redone & Redone valid", body,
                    "Recomputed stages and work (mean model and tool calls per run). Kept: initial work still on the "
                    "final path, by judged validity" + ("" if judged else " (no offline judgments: validity unknown)") +
                    ". Redone valid: reruns of a stage whose discarded first execution was valid.", "tab:work")
    body = []
    for (condition, notice, restore), rs in sorted(
            _group(rows, ("condition", "notice", "restore")).items(),
            key=lambda kv: (CONDITIONS.index(kv[0][0]), kv[0][1] == "early", kv[0][2] == "real_bank")):
        mean = lambda column: describe([r[column] for r in rs])["mean"]
        plan = [r["recovery_planning_ms"] + r["reuse_check_ms"] for r in rs
                if r["recovery_planning_ms"] is not None and r["reuse_check_ms"] is not None]
        size = mean("checkpoint_bytes")
        share = mean("tracking_overhead_share")
        body.append(" & ".join([_tex(_method({"condition": condition, "notice": notice, "restore": restore})),
                                _n(mean("checkpoint_capture_ms"), 1), _n(mean("checkpoint_restore_ms"), 1),
                                _n(describe(plan)["mean"], 1), _n(mean("recording_ms"), 1),
                                _n(size / 1024 if size is not None else None, 0),
                                _n(share * 100 if share is not None else None, 2)]).replace("–", "--") + r" \\")
    lines += _table(True, "lrrrrrr", "Method & Capture & Restore & Plan+reuse & Record & Ckpt KB & \\% lat.", body,
                    "Tracking overhead, mean per run (ms unless noted). \\% lat.: share of end-to-end latency.",
                    "tab:overhead")
    return "\n".join(lines)


def latex_propagation(conditions, split=None):
    """Furthest stage the injected fault reached in the initial attempt, fault and always_verify only."""
    lines = ["% Generated by scripts/phase2_report.py; do not edit by hand." +
             (f" Split: {split}." if split else "")]
    body, last = [], None
    for r in [r for r in conditions if r["condition"] in PROPAGATION_CONDITIONS and r["family"]]:
        if last is not None and r["family"] != last:
            body.append(r"\midrule")
        body.append(" & ".join([r["family"] if r["family"] != last else "", SITES.get(r["site"], r["site"]),
                                _tex(_method(r)), str(r["propagation_n"]),
                                *(str(r[f"reached_{stage}"]) for stage in PROPAGATION),
                                str(r["propagation_uncertain"])]) + r" \\")
        last = r["family"]
    lines += _table(False, "lllrrrrrr", "Faults & Site & Method & $n$ & Exp. & Adopt. & Att. & Exec. & Unc.", body,
                    "How far the injected fault propagated in the initial attempt: runs that reached each stage or a "
                    "later one (exposed to the next agent, adopted in its output, incorrect action attempted, executed). "
                    "Unc.: not labeled with confidence, excluded from $n$.", "tab:propagation")
    return "\n".join(lines)


def build(sweep, out, judgments=None):
    """One report per sweep, so development and evaluation results are never mixed."""
    trials = sorted(d for d in (Path(sweep) / "trials").iterdir() if (d / "result_0000.json").exists())
    judged = load_judgments(judgments) if judgments else {}
    rows = [trial_row(t, judged) for t in trials]
    conditions, pairs = condition_rows(rows), pair_rows(rows)
    out = Path(out)
    out.mkdir(parents=True, exist_ok=True)
    write_csv(out / "trials.csv", [{k: v for k, v in r.items() if k != "controls"} for r in rows])
    write_csv(out / "conditions.csv", conditions)
    write_csv(out / "pairs.csv", pairs)
    (out / "REPORT.md").write_text(markdown(rows, conditions, pairs, bool(judgments), sweep_split(sweep)))
    split = _split(sweep)
    (out / "tables.tex").write_text(latex(rows, conditions, pairs, bool(judgments), split))
    (out / "tables_extra.tex").write_text(latex_extra(rows, conditions, bool(judgments), split))
    (out / "propagation.tex").write_text(latex_propagation(conditions, split))
    return rows, conditions, pairs


def _split(sweep):
    try:
        return json.loads((Path(sweep) / "run_info.json").read_text()).get("split")
    except (OSError, ValueError):
        return None


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("sweep", type=Path, help="output directory of scripts/run_phase2_banking.py")
    p.add_argument("--judgments", type=Path, help="output directory of scripts/judge_work.py for this sweep")
    p.add_argument("--output", type=Path, help="default: <sweep>/report")
    a = p.parse_args()
    out = a.output or a.sweep / "report"
    rows, _, pairs = build(a.sweep, out, a.judgments)
    print(f"{len(rows)} trials, {sum(p['status'] == 'matched' for p in pairs)} matched pairs -> {out}")


if __name__ == "__main__":
    main()
