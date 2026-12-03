"""Paired statistics and a figure for selective recovery against full restart.

  uv run python scripts/phase2_stats.py runs/p2-eval/report

Reads pairs.csv from scripts/phase2_report.py (selective and full restart on the same task, fault,
repeat and shared first pass) and writes, next to it:
- paired_stats.csv: per group (fault family, site, notice, restore) and metric, the number of pairs,
  mean difference (selective minus full restart) with a seeded bootstrap 95% interval, how many pairs
  selective was cheaper / equal / costlier, and an exact two-sided sign test (ties dropped);
  for final strict success, the discordant pairs and an exact McNemar test. Rows with family "all"
  pool both fault families for one site, notice and restore mode (never across notice or restore
  modes: those pairs share a first pass, so they are not independent).
- paired_stats.tex: the model-call rows as a LaTeX table (booktabs).
- fig_savings.tex: a pgfplots bar chart of the mean model-call difference with its interval
  (needs \\usepackage{pgfplots} in the report).

Only matched pairs are used; unmatched trials are counted, never imputed. A sign test on few pairs
can only reach small p-values when nearly all pairs agree, so read p with n.
"""
import argparse
import csv
import json
import random
from math import comb
from pathlib import Path

METRICS = (("recovery_model_calls", "model calls"), ("recovery_tokens", "tokens"),
           ("recovery_latency_s", "recovery latency (s)"))
GROUP = ("family", "site", "notice", "restore")
SITES = {"research_to_plan": "R$\\to$P", "plan_to_execute": "P$\\to$E"}
FIGURE_SITES = {"research_to_plan": "research fault", "plan_to_execute": "plan fault"}
RESAMPLES = 10_000


def _num(value):
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _bool(value):
    return {"True": True, "False": False}.get(value, value if isinstance(value, bool) else None)


def sign_test(wins, losses):
    """Exact two-sided sign test p-value (ties already dropped); None with no untied pairs."""
    n = wins + losses
    if n == 0:
        return None
    tail = sum(comb(n, k) for k in range(min(wins, losses) + 1)) / 2 ** n
    return min(1.0, 2 * tail)


def bootstrap_ci(values, seed=0, resamples=RESAMPLES):
    """Percentile 95% interval of the mean; None for fewer than two values."""
    if len(values) < 2:
        return None, None
    rng = random.Random(seed)
    means = sorted(sum(rng.choices(values, k=len(values))) / len(values) for _ in range(resamples))
    return means[int(0.025 * resamples)], means[int(0.975 * resamples) - 1]


def group_stats(pairs, seed=0):
    matched = [p for p in pairs if p.get("status") == "matched"]
    groups = {}
    for p in matched:
        groups.setdefault(tuple(p[k] for k in GROUP), []).append(p)
        # Pooled over fault families only: pairs with another notice or restore mode share their first pass
        # with these, so they are not independent and are never pooled together.
        groups.setdefault(("all", *(p[k] for k in GROUP[1:])), []).append(p)
    out = []
    for key, ps in sorted(groups.items(), key=lambda kv: (kv[0][0] == "all", kv[0])):
        base = dict(zip(GROUP, key), pairs=len(ps))
        # Cost only means something next to correctness: also report it on the pairs where both methods
        # ended strictly correct, so a cheaper but wrong recovery does not count as a saving.
        both_ok = [p for p in ps if _bool(p.get("selective_strict")) is True and _bool(p.get("restart_strict")) is True]
        for column, label in METRICS:
            diffs = [d for d in (_num(p.get(f"diff_{column}")) for p in ps) if d is not None]
            ok_diffs = [d for d in (_num(p.get(f"diff_{column}")) for p in both_ok) if d is not None]
            wins, ties, losses = sum(d < 0 for d in diffs), sum(d == 0 for d in diffs), sum(d > 0 for d in diffs)
            low, high = bootstrap_ci(diffs, seed)
            out.append({**base, "metric": column, "n": len(diffs),
                        "mean_diff": round(sum(diffs) / len(diffs), 4) if diffs else None,
                        "ci_low": None if low is None else round(low, 4),
                        "ci_high": None if high is None else round(high, 4),
                        "selective_cheaper": wins, "equal": ties, "selective_costlier": losses,
                        "sign_test_p": sign_test(wins, losses),
                        "both_correct_n": len(ok_diffs),
                        "both_correct_mean_diff": round(sum(ok_diffs) / len(ok_diffs), 4) if ok_diffs else None,
                        "both_correct_cheaper": sum(d < 0 for d in ok_diffs)})
        both = [(_bool(p.get("selective_strict")), _bool(p.get("restart_strict"))) for p in ps]
        both = [(a, b) for a, b in both if isinstance(a, bool) and isinstance(b, bool)]
        only_sel, only_restart = sum(a and not b for a, b in both), sum(b and not a for a, b in both)
        out.append({**base, "metric": "final_strict", "n": len(both),
                    "selective_only_success": only_sel, "restart_only_success": only_restart,
                    "both_success": sum(a and b for a, b in both),
                    "mcnemar_p": sign_test(only_sel, only_restart)})
    return out, len(pairs) - len(matched)


def _f(value, digits=1):
    return "--" if value is None else f"{value:.{digits}f}"


def _p(value):
    return "--" if value is None else ("$<$0.001" if value < 0.001 else f"{value:.3f}")


def _where(row):
    return (SITES.get(row["site"], row["site"]), row["notice"] + (", real bank" if row["restore"] == "real_bank" else ""))


def _shown(stats):
    """Model-call rows for the paper: pooled over fault families when available (per family is in the CSV)."""
    rows = [r for r in stats if r["metric"] == "recovery_model_calls"]
    return [r for r in rows if r["family"] == "all"] or rows


def latex_table(stats, unmatched):
    rows = _shown(stats)
    strict = {tuple(r[k] for k in GROUP): r for r in stats if r["metric"] == "final_strict"}
    lines = ["% Generated by scripts/phase2_stats.py; do not edit by hand.",
             r"\begin{table*}[t]\centering\footnotesize\setlength{\tabcolsep}{4pt}",
             r"\begin{tabular}{lllrrcrrrr}\toprule",
             r"Faults & Site & Notice & Pairs & $\Delta$ calls [95\% CI] & $<$/=/$>$ & Sign $p$ & Both correct & "
             r"$\Delta$ calls, both correct & Strict disc. \\\midrule"]
    for r in rows:
        s = strict.get(tuple(r[k] for k in GROUP), {})
        site, notice = _where(r)
        lines.append(" & ".join([r["family"], site, notice, str(r["n"]),
                                 f"{_f(r['mean_diff'])} [{_f(r['ci_low'])}, {_f(r['ci_high'])}]",
                                 f"{r['selective_cheaper']}/{r['equal']}/{r['selective_costlier']}",
                                 _p(r["sign_test_p"]), f"{r['both_correct_n']}/{r['n']}",
                                 f"{_f(r['both_correct_mean_diff'])} ({r['both_correct_cheaper']}/{r['both_correct_n']} cheaper)"
                                 if r["both_correct_n"] else "--",
                                 f"{s.get('selective_only_success', 0)}:{s.get('restart_only_success', 0)}"]) + r" \\")
    lines += [r"\bottomrule\end{tabular}",
              r"\caption{Selective minus full restart in added model calls on matched pairs (same fault, repeat and "
              r"first pass): mean with bootstrap 95\% interval; pairs where selective was cheaper/equal/costlier; exact "
              r"two-sided sign test (ties dropped). Both correct: pairs where both methods ended strictly correct, and the mean difference and number of cheaper pairs among them. Strict disc.: pairs where only selective : only full restart ended "
              rf"strictly correct (McNemar). Both fault families pooled; per family in paired\_stats.csv. "
              rf"{unmatched} trials unmatched.}}\label{{tab:paired}}\end{{table*}}", ""]
    return "\n".join(lines)


def latex_figure(stats):
    rows = [r for r in _shown(stats) if r["mean_diff"] is not None]
    labels, coords = [], []
    for i, r in enumerate(rows, 1):
        notice = _where(r)[1]
        # plain words: math in pgfplots tick labels does not compile
        labels.append(f"{FIGURE_SITES.get(r['site'], r['site'])}, {notice}\\\\{r['both_correct_n']}/{r['n']} both correct")
        low = r["mean_diff"] - r["ci_low"] if r["ci_low"] is not None else 0
        high = r["ci_high"] - r["mean_diff"] if r["ci_high"] is not None else 0
        coords.append(f"({r['mean_diff']:.3f},{i}) += ({high:.3f},0) -= ({low:.3f},0)")
    return "\n".join([
        "% Generated by scripts/phase2_stats.py; needs \\usepackage{pgfplots}.",
        r"\begin{figure}[t]\centering",
        r"\begin{tikzpicture}\begin{axis}[xbar, scale only axis, width=0.45\columnwidth, height=" + f"{max(2, 0.7 * len(rows)):.1f}" + "cm,",
        r"  bar width=6pt, ytick={" + ",".join(str(i) for i in range(1, len(rows) + 1)) + "}, y dir=reverse,",
        r"  yticklabels={" + ",".join("{" + label + "}" for label in labels) + "},",
        r"  yticklabel style={font=\scriptsize, align=right}, xticklabel style={font=\scriptsize},",
        r"  xlabel={\footnotesize $\Delta$ model calls (selective $-$ full restart)},",
        r"  xmajorgrids]",
        r"\addplot+[fill=gray!40, draw=black, error bars/.cd, x dir=both, x explicit] coordinates {"
        + " ".join(coords) + "};",
        r"\end{axis}\end{tikzpicture}",
        r"\caption{Mean recovery model calls of selective minus full restart per fault site and notice, with "
        r"bootstrap 95\% intervals; in brackets, the pairs where both methods ended strictly correct. Left of zero: selective is cheaper.}\label{fig:savings}",
        r"\end{figure}", ""])


def write_csv(path, rows):
    fields = list(dict.fromkeys(k for r in rows for k in r))
    with path.open("w", newline="") as f:
        writer = csv.DictWriter(f, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)


def build(report_dir, seed=0):
    report_dir = Path(report_dir)
    pairs = list(csv.DictReader((report_dir / "pairs.csv").open()))
    stats, unmatched = group_stats(pairs, seed)
    write_csv(report_dir / "paired_stats.csv", stats)
    (report_dir / "paired_stats.tex").write_text(latex_table(stats, unmatched))
    (report_dir / "fig_savings.tex").write_text(latex_figure(stats))
    return stats


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("report", type=Path, help="report directory written by scripts/phase2_report.py")
    p.add_argument("--seed", type=int, default=0, help="bootstrap seed (fixed so results are reproducible)")
    args = p.parse_args()
    stats = build(args.report, args.seed)
    calls = [r for r in stats if r["metric"] == "recovery_model_calls"]
    print(json.dumps([{k: r[k] for k in (*GROUP, "n", "mean_diff", "ci_low", "ci_high", "sign_test_p")}
                      for r in calls], indent=1))


if __name__ == "__main__":
    main()
