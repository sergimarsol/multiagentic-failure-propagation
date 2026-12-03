"""Manual Part C demo: run B/D's real LLM workflow or review archived real traces.

This is deliberately NOT a pytest test. Nothing calls a model unless --live is
explicitly supplied. Dev is the default; held-out Eval requires --allow-eval.

Examples (from repository root):
    uv run python scripts/demo_phase2_real_llm_workflow.py --archive D:\\p2-real-archive

    uv run python scripts/demo_phase2_real_llm_workflow.py --live \
        --profile configs/phase1_final.json --output D:\\p2c-real-demo

    uv run python scripts/demo_phase2_real_llm_workflow.py --live \
        --model MODEL_ID --runtime BACKEND_VERSION --base-url http://localhost:11434/v1 \
        --output D:\\p2c-real-demo

Live mode reuses scripts/run_phase2_part_c.py with --smoke --repeats 1, and
may incur API charges. Commit or stash tracked changes before a live run.
"""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.analyze_phase2_propagation_integration import (
    SUPPORTED_RUNNERS,
    analyze_run,
    main as propagation_main,
)


def find_real_phase2_runs(root: Path) -> list[Path]:
    """Find Phase 2 real-model trials; ignore Phase 1 controls and reject synthetic traces."""
    runs = []
    for manifest_path in sorted(root.rglob("manifest.json")):
        run_dir = manifest_path.parent
        if not (run_dir / "events.jsonl").is_file():
            continue
        meta = json.loads(manifest_path.read_text(encoding="utf-8-sig"))
        if meta.get("runner") not in SUPPORTED_RUNNERS:
            continue
        if meta.get("synthetic") is not False:
            raise ValueError(f"Phase 2 run is not confirmed real-model (synthetic != false): {run_dir}")
        runs.append(run_dir)
    if not runs:
        raise ValueError(f"No real-model Phase 2 trials with manifests/events in: {root}")
    return runs


def inspect_real_runs(root: Path, analysis_output: Path) -> None:
    """Check B's model events and C3 evidence, then export the regular C3 JSON/CSV."""
    runs = find_real_phase2_runs(root)
    counts: Counter[str] = Counter()
    incomplete = 0
    not_finished = 0
    injected = 0
    model_calls = 0
    tool_calls = 0
    for run in runs:
        events = [json.loads(line) for line in (run / "events.jsonl").read_text(encoding="utf-8-sig").splitlines() if line.strip()]
        model_starts = [e for e in events if e.get("event_type") == "model_started"]
        model_finishes = [e for e in events if e.get("event_type") == "model_finished"]
        if not model_starts:
            raise ValueError(f"No provider model_started evidence in: {run}")
        if not model_finishes:
            print(f"Warning: model request has no completed response in {run}", file=sys.stderr)
        model_calls += len(model_starts)
        tool_calls += sum(e.get("event_type") == "tool_started" for e in events)
        result = analyze_run(run)
        assert result["synthetic"] is False, run
        ids = {e.get("event_id") for e in events}
        for section in ("initial", "recovery"):
            missing_ids = set(result[section].get("evidence_event_ids") or []) - ids
            if missing_ids:
                raise ValueError(f"Unresolvable {section} evidence IDs in {run}: {sorted(missing_ids)}")
        counts[result["initial"]["label"]] += 1
        incomplete += result.get("trace_complete") is not True
        summary_path = run / "summary.json"
        if summary_path.is_file():
            summary = json.loads(summary_path.read_text(encoding="utf-8-sig"))
            not_finished += summary.get("final_workflow_completed") is False
        injected += result["injection"]["triggered"] is True

    # Delegate output generation and split/commit safety checks to the real C3 CLI.
    # In particular, C3 rejects dev/eval sweeps mixed in the same input root.
    propagation_main(["--runs-root", str(root), "--output", str(analysis_output)])
    print(f"Real LLM demo: {len(runs)} Phase 2 traces, {model_calls} model requests, {tool_calls} tool attempts")
    print(f"Triggered injections: {injected}")
    if not injected:
        print("Warning: no injection was observed; this run does not validate fault propagation.", file=sys.stderr)
    print(f"Labels (observed, not predetermined): {dict(counts)}")
    print(f"Incomplete traces: {incomplete}; workflows stopped early: {not_finished}")
    print(f"C3 JSON/CSV: {analysis_output}")


def run_live_demo(args: argparse.Namespace) -> Path:
    """Explicitly run a small provider-backed Dev smoke through the real B/D runner."""
    if args.split == "eval" and not args.allow_eval:
        raise ValueError("Eval payloads are held out. --split eval requires --allow-eval after freeze.")
    if not args.profile and not (args.model and args.runtime):
        raise ValueError("Live mode needs --profile or both --model and --runtime")
    if args.output is None:
        raise ValueError("Live mode requires --output")
    output = args.output.resolve()
    if output.exists() and any(output.iterdir()):
        raise ValueError(f"Output folder is not empty: {output}. Use a fresh, split-specific path.")

    command = [sys.executable, str(ROOT / "scripts" / "run_phase2_part_c.py"),
               "--smoke", "--repeats", "1", "--split", args.split,
               "--output", str(output)]
    if args.profile:
        command += ["--profile", str(args.profile)]
    if args.model:
        command += ["--model", args.model]
    if args.runtime:
        command += ["--runtime", args.runtime]
    if args.base_url:
        command += ["--base-url", args.base_url]
    if args.api_key_env:
        command += ["--api-key-env", args.api_key_env]
    print(f"Running REAL LLM smoke for split={args.split}. This may incur provider costs.", flush=True)
    # Stream the real runner's progress, failures and actual model/tool calls.
    subprocess.run(command, cwd=ROOT, check=True)
    return output


def main(argv: list[str] | None = None) -> int:
    """Choose offline trace review or a consciously enabled live-model demo."""
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--archive", type=Path, help="Analyze an existing REAL-model sweep (offline; no API calls)")
    action.add_argument("--live", action="store_true", help="Run real LLM smoke and inspect its resulting traces")
    parser.add_argument("--output", type=Path, help="Fresh sweep output root for --live")
    parser.add_argument("--analysis-output", type=Path, help="Separate directory for C3 JSON/CSV outputs")
    parser.add_argument("--split", choices=("dev", "eval"), default="dev")
    parser.add_argument("--allow-eval", action="store_true", help="Explicitly acknowledge using held-out Eval in live mode")
    parser.add_argument("--profile", type=Path, help="Existing JSON profile of model/runtime settings")
    parser.add_argument("--model", help="Provider model ID (or override a profile's model)")
    parser.add_argument("--runtime", help="Recorded backend/version description")
    parser.add_argument("--base-url", help="OpenAI-compatible provider endpoint")
    parser.add_argument("--api-key-env", help="Name of API key environment variable (never pass the key itself)")
    args = parser.parse_args(argv)
    try:
        root = run_live_demo(args) if args.live else args.archive.resolve()
        if not root.is_dir():
            raise ValueError(f"Input directory does not exist: {root}")
        analysis_output = args.analysis_output or root.with_name(root.name + "-c3-demo-analysis")
        if analysis_output.resolve() == root.resolve():
            raise ValueError("--analysis-output must be separate from the input sweep")
        inspect_real_runs(root, analysis_output)
    except (ValueError, OSError, subprocess.CalledProcessError) as exc:
        parser.exit(1, f"Real LLM demo failed: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
