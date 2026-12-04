"""From a finished Phase 2 sweep to the report inputs in one command.

  uv run python scripts/phase2_finish.py runs/p2-eval --judgments runs/p2-eval-work --overleaf ../overleaf-report

Runs, in order:
1. scripts/phase2_report.py  -> <sweep>/report (trials, conditions, pairs, REPORT.md, tables.tex,
   tables_extra.tex, propagation.tex)
2. scripts/phase2_stats.py   -> <sweep>/report (paired_stats.csv/.tex, fig_savings.tex)
3. scripts/spot_check_judgments.py sample -> <sweep>/report/spot-check (only with --judgments; never
   overwrites an existing sample, so labels already filled in are kept)
4. with --overleaf DIR: copies the LaTeX files to DIR with a phase2_ prefix (phase2_tables.tex,
   phase2_tables_extra.tex, phase2_propagation.tex, phase2_paired_stats.tex, phase2_fig_savings.tex), each
   headed with the sweep's split and commit. Nothing is committed or pushed.

The judge itself is not run here: it needs a judge model, an API key and a call budget, so run
scripts/judge_work.py first (docs/OFFLINE_WORK_JUDGMENTS.md) and pass its output as --judgments.
"""
import argparse
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts import phase2_report, phase2_stats, spot_check_judgments

REPORT_FILES = {"tables.tex": "phase2_tables.tex", "tables_extra.tex": "phase2_tables_extra.tex",
                "propagation.tex": "phase2_propagation.tex", "paired_stats.tex": "phase2_paired_stats.tex",
                "fig_savings.tex": "phase2_fig_savings.tex"}


def sweep_info(sweep):
    path = Path(sweep) / "run_info.json"
    info = json.loads(path.read_text()) if path.exists() else {}
    return info.get("split", "dev"), info.get("commit", "unknown")


def finish(sweep, judgments=None, overleaf=None, spot_n=20, seed=0):
    sweep = Path(sweep)
    report = sweep / "report"
    phase2_report.build(sweep, report, judgments)
    phase2_stats.build(report, seed)
    done = {"report": str(report)}
    if judgments:
        spot = report / "spot-check"
        if spot.exists():
            done["spot_check"] = f"kept existing {spot}"
        else:
            picked = spot_check_judgments.sample(judgments, spot_n, seed, spot)
            done["spot_check"] = f"{len(picked)} items in {spot}"
    if overleaf:
        split, commit = sweep_info(sweep)
        for source, target in REPORT_FILES.items():
            header = (f"% {split.upper()} split, commit {commit[:10]}, from {sweep.name} by scripts/phase2_finish.py.\n")
            (Path(overleaf) / target).write_text(header + (report / source).read_text())
        done["overleaf"] = f"{len(REPORT_FILES)} files in {overleaf} ({split} split)"
    return done


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("sweep", type=Path, help="output directory of the sweep (run_phase2_part_c.py)")
    p.add_argument("--judgments", type=Path, help="output directory of scripts/judge_work.py for this sweep")
    p.add_argument("--overleaf", type=Path, help="report folder to copy the LaTeX tables and figure into")
    p.add_argument("--spot-check-n", type=int, default=20)
    p.add_argument("--seed", type=int, default=0)
    a = p.parse_args()
    if a.overleaf and not a.overleaf.is_dir():
        p.error(f"{a.overleaf} is not a directory")
    print(json.dumps(finish(a.sweep, a.judgments, a.overleaf, a.spot_check_n, a.seed), indent=1))


if __name__ == "__main__":
    main()
