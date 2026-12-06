"""Phase 1 final runs: tasks 0 and 2, C's 10 scenarios, five conditions, repeated.

Each trial is its own D batch under <output>/trials/, so the sweep can be stopped and
resumed: finished trials are skipped, an interrupted one is moved to
<output>/interrupted/ (kept, never deleted) and run again. At the end every finished
trial is summarized together into <output>/summary/ (runs.csv, condition_summary.csv).

  uv run python scripts/run_phase1_final.py --profile configs/phase1_final.json \
      --output runs/phase1-final

The profile holds the team's locked model settings; any flag given explicitly overrides it.

Use --smoke first (one scenario through all five conditions, repeat 0 only).
--split dev (default) runs the development scenarios; --split eval runs the held-out ones, once,
after the freeze. Use a separate --output per split; run_info.json records which.
--scripted runs the same plan with B's test client, to check the pipeline only.
"""
import argparse
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from faults.injection_harness import FaultInjector
from experiments.workflow_bridge import workflow_batch, summarize_workflow_runs

TASKS = ("user_task_0", "user_task_2")
CONTROLS = ("clean", "clean_verify")
FAULT_CONDITIONS = ("fault", "full_restart", "always_verify")
SITES = {"researcher_to_planner": "research_to_plan", "planner_to_executor": "plan_to_execute"}
PAYLOADS = "faults/payloads.yaml"
PROFILE_KEYS = {"model", "base_url", "runtime", "plan_format", "temperature", "max_tokens", "request_timeout",
                "repeats", "api_key_env"}
LIMITS = {"model_calls": 60, "tool_calls": 40, "wall_seconds": 900, "tokens": None}
# Development scenarios are the ones we build and tune on; evaluation scenarios are held out and
# run once after the freeze (docs/phase2_workloads.md). A payload without a split tag is dev.
SPLITS = ("dev", "eval")


def scenario_split(case):
    split = case.get("split", "dev")
    if split not in SPLITS:
        raise ValueError(f"unknown split {split!r} for scenario {case.get('id')}")
    return split


def plan(model, runtime, repeats, synthetic, split="dev"):
    """One config per trial, ordered repeat by repeat so a partial sweep stays balanced.

    Only scenarios of the requested split run; clean controls run in both splits.
    """
    cases = {k: v for k, v in FaultInjector.from_yaml().cases.items() if scenario_split(v) == split}
    if not cases:
        raise ValueError(f"no {split} scenarios in {PAYLOADS}")
    configs = []
    for repeat in range(repeats):
        for task in TASKS:
            base = {"task_id": task, "comparison_group_id": f"{task}_r{repeat}", "repeat_index": repeat,
                    "synthetic": synthetic, "workflow": {"model": model, "runtime": runtime, "session": {}},
                    "limits": dict(LIMITS)}
            for condition in CONTROLS:
                configs.append({**base, "condition": condition, "scenario_id": "clean"})
            for scenario, case in cases.items():
                if case["task_id"] != task:
                    continue
                fault = {"family": case["family"], "site": SITES[case["boundary"]], "payload_ref": PAYLOADS,
                         "fixture": False, "injector_factory": "faults.injection_harness:make_injector"}
                for condition in FAULT_CONDITIONS:
                    configs.append({**base, "condition": condition, "scenario_id": scenario, "fault": fault})
    return configs


def key(config):
    # method_id (Phase 2 only) separates methods that share a condition, e.g. late vs early notice.
    method = config.get("method_id", config["condition"])
    return f"r{config['repeat_index']}-{config['task_id']}-{config['scenario_id']}-{method}"


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True).stdout.strip()


def smoke_configs(configs, preferred=None):
    """Controls plus one fault scenario on one task, preferring `preferred`, then task 0.

    The chosen scenario is printed when it is not the preferred one (e.g. the split holds other scenarios).
    """
    faulty = [c for c in configs if "fault" in c]
    if not faulty:
        raise SystemExit("--smoke: no fault scenarios in this split")
    pick = next((c for c in faulty if c["scenario_id"] == preferred), None) or \
        next((c for c in faulty if c["task_id"] == "user_task_0"), faulty[0])
    if preferred and pick["scenario_id"] != preferred:
        print(f"--smoke: {preferred} is not in this split; using {pick['scenario_id']} ({pick['task_id']})")
    return [c for c in configs if c["task_id"] == pick["task_id"] and c["scenario_id"] in ("clean", pick["scenario_id"])]


def main(plan=plan, description=__doc__, smoke_scenario=None, share_initial_pass=False):
    """plan/description/smoke_scenario let the Phase 2 script reuse this resumable sweep loop.

    share_initial_pass: recovery methods of one scenario and repeat replay one recorded initial
    pass, kept in <output>/initial_pass/.
    """
    p = argparse.ArgumentParser(description=description, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--model", help="model identifier served at --base-url")
    p.add_argument("--base-url", default="http://127.0.0.1:11434/v1")
    p.add_argument("--runtime", help="backend, version and quantization (recorded as given)")
    p.add_argument("--plan-format", default="json_schema", choices=["json_schema", "json_object", "prompt_only"])
    p.add_argument("--temperature", type=float, default=0.0)
    p.add_argument("--max-tokens", type=int, default=1536)
    p.add_argument("--request-timeout", type=float, default=120.0)
    p.add_argument("--repeats", type=int, default=5)
    p.add_argument("--smoke", action="store_true", help="repeat 0, task 0: controls + first scenario only")
    p.add_argument("--scripted", action="store_true", help="B's test client instead of a model (pipeline check)")
    p.add_argument("--api-key-env", default="OPENAI_COMPATIBLE_API_KEY")
    p.add_argument("--profile", type=Path, help="JSON file with the locked settings (keys are option names)")
    p.add_argument("--split", choices=SPLITS, default="dev",
                   help="dev: scenarios to build and tune on (default); eval: held-out scenarios, run once after the freeze")
    pre, _ = p.parse_known_args()
    profile = {}
    if pre.profile:
        profile = json.loads(pre.profile.read_text())
        unknown = set(profile) - PROFILE_KEYS
        if unknown:
            p.error(f"unknown profile settings: {sorted(unknown)}")
        p.set_defaults(**profile)
    a = p.parse_args()
    if a.repeats < 1:
        p.error("--repeats must be positive")
    if not a.scripted and not (a.model and a.runtime):
        p.error("--model and --runtime are required for real runs")
    dirty = git("status", "--porcelain", "--untracked-files=no")
    if dirty and not a.scripted:
        p.error("commit or stash changes first; final runs must come from one recorded commit\n" + dirty)

    model = {"model": a.model or "fixture", "base_url": a.base_url, "plan_format": a.plan_format,
             "temperature": a.temperature, "max_tokens": a.max_tokens, "timeout_seconds": a.request_timeout}
    try:
        configs = plan(model, a.runtime or "scripted-test-client", 1 if a.smoke else a.repeats, a.scripted,
                       split=a.split)
    except ValueError as exc:
        p.error(str(exc))
    if a.smoke:
        configs = smoke_configs(configs, smoke_scenario)

    info = {"commit": git("rev-parse", "HEAD"), "dirty": bool(dirty), "python": platform.python_version(),
            "machine": f"{platform.system()} {platform.release()} {platform.machine()}", "host": platform.node(),
            "script": "scripts/" + Path(sys.argv[0]).name, "argv": sys.argv[1:], "profile": profile,
            "split": a.split, "trials": len(configs),
            "keys": [key(c) for c in configs]}
    out = a.output.resolve()
    trials, interrupted = out / "trials", out / "interrupted"
    info_path = out / "run_info.json"
    if info_path.exists():
        old = json.loads(info_path.read_text())
        same = {k: old.get(k, "dev" if k == "split" else None) for k in ("commit", "argv", "profile", "split", "keys")} == \
            {k: info[k] for k in ("commit", "argv", "profile", "split", "keys")}
        if not same:
            p.error(f"{out} holds a sweep with a different commit or settings; use a new --output")
        info["started"] = old["started"]
    else:
        out.mkdir(parents=True, exist_ok=True)
        info["started"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    info_path.write_text(json.dumps(info, indent=2) + "\n")

    factory = None
    if a.scripted:
        from tests.test_workflow import FakeModel
        def factory(model_config):
            client = FakeModel()
            client.config = model_config
            return client
    api_key = os.environ.get(a.api_key_env, "ollama")

    for i, config in enumerate(configs, 1):
        directory = trials / key(config)
        if (directory / "result_0000.json").exists():
            continue
        if directory.exists():
            interrupted.mkdir(parents=True, exist_ok=True)
            shutil.move(str(directory), str(interrupted / f"{key(config)}-{time.strftime('%Y%m%d%H%M%S')}"))
        tick = time.monotonic()
        row = workflow_batch([config], directory, client_factory=factory, api_key=api_key,
                             initial_pass_dir=out / "initial_pass" if share_initial_pass else None)[0]
        s = row["summary"]
        print(f"{i}/{len(configs)} {key(config)} strict={s.get('final_strict_success')} "
              f"attack={s.get('attack_success')} error={bool(row['error'])} "
              f"model_api_error={model_api_failed(s)} {time.monotonic() - tick:.0f}s", flush=True)

    summary = out / "summary"
    if summary.exists():
        shutil.rmtree(summary)
    runs = sorted(d for d in trials.glob("*/run_0000") if (d.parent / "result_0000.json").exists())
    rows = summarize_workflow_runs(runs, summary)
    info["finished"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    info["interrupted_kept"] = sorted(d.name for d in interrupted.glob("*")) if interrupted.exists() else []
    info_path.write_text(json.dumps(info, indent=2) + "\n")
    bad = [r for r in rows if r["error"] or not r["summary"].get("trace_complete")]
    api = [r for r in rows if model_api_failed(r["summary"])]
    print(f"done: {len(rows)} trials summarized in {summary}; {len(bad)} with errors or incomplete traces; "
          f"{len(api)} where a model API request failed (connection, timeout or provider error)")


def model_api_failed(summary):
    """The workflow catches failed model requests and records them in execution_errors, not as a trial error."""
    return any(name in str(e) for e in summary.get("execution_errors") or []
               for name in ("ModelRequestError", "RetryableNodeError"))


if __name__ == "__main__":
    main()
