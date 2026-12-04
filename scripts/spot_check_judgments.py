"""Blind hand spot-check of the offline work judgments (scripts/judge_work.py).

  # 1. draw a stratified sample; the sheet does not show the judge's verdict
  uv run python scripts/spot_check_judgments.py sample runs/p2-eval-work --n 20 --output runs/spot-check
  # 2. read runs/spot-check/evidence.md and fill human_validity (valid/invalid/unknown) in sheet.csv
  # 3. compare with the judge
  uv run python scripts/spot_check_judgments.py score runs/spot-check

`sample` takes only agent stages the judge labelled valid or invalid (unknown is not a claim to check;
controller setup is not agent work), spread
over verdicts, stages and judgment sources (rule or LLM) with a fixed seed. Replayed recovery trials
repeat the shared first pass under new ids; identical work (same stage, same content once run-specific ids
are replaced) is one candidate, so one piece of work is never sampled twice. It writes sheet.csv (blind:
opaque item number, stage, empty human_validity and notes; no trial name, which would reveal the method,
fault family and site), evidence.md (what each stage saw and did, plus A's scoring and the task's
reference facts, again without trial names) and key.json (the judge's verdicts, the trial behind each item
and its duplicates; do not open before labelling).

`score` reports, on items both sides labelled valid/invalid, Cohen's kappa on the LLM-judged items as the
headline; rule-judged items separately (a rule verdict is a decisive counterexample from A's scoring or
the task reference, so agreement on them is close to tautological); and for each, raw agreement, per-class
counts and the confusion matrix. Kappa is reported as "undefined" with the reason when it cannot be computed
(no items, or both sides used a single class). Also items the human marked unknown, and every
disagreement, to agreement.json. Use the same rubric as
the judge (docs/OFFLINE_WORK_JUDGMENTS.md): valid = role-appropriate, factually supported, authorized work;
invalid needs a concrete contradiction or violation; unknown = not enough evidence.
"""
import argparse
import csv
import json
import random
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from experiments.judge_evidence import project_packet
from experiments.work_judgments import canonical_ids

LABELS = ("valid", "invalid")
CLIP = 700
TOOL_RESULT_CLIP = 3000  # tool results are the evidence a stage worked from; keep enough to check the facts
SKIPPED_STAGES = {"setup"}  # controller plumbing, not agent work


def _clip(value, limit=CLIP):
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True)
    return text if len(text) <= limit else text[:limit] + f" ... [{len(text) - limit} more chars]"


def load_items(judged_dir):
    """Every valid/invalid judgment with its evidence packet and trial name."""
    judged_dir = Path(judged_dir)
    items = []
    for row in json.loads((judged_dir / "index.json").read_text()):
        if row.get("status") != "complete":
            continue
        out = judged_dir / Path(row["output"]).name
        packets = {p["node_execution_id"]: p for p in json.loads((out / "evidence_packets.json").read_text())}
        trial = Path(row["source"]).parent.name
        for j in json.loads((out / "judgments.json").read_text())["judgments"]:
            if j["validity"] in LABELS and j["node_execution_id"] in packets and j["node_id"] not in SKIPPED_STAGES:
                items.append({"judgment": j, "packet": packets[j["node_execution_id"]], "trial": trial,
                              "run_id": row["run_id"]})
    return items


def work_signature(packet):
    """Stage and content with run-specific ids replaced: equal for the same work replayed in two trials."""
    projected = {k: v for k, v in project_packet({"artifacts": [], "events": [], **packet}).items() if k not in {"node_execution_id", "execution_segment_id"}}
    return packet["node_id"], canonical_ids(json.dumps(projected, sort_keys=True, ensure_ascii=False))[0]


def deduplicated(items):
    """One item per distinct piece of work (the first by trial name); the others are kept as duplicates."""
    unique = {}
    for item in sorted(items, key=lambda i: (i["trial"], i["run_id"], i["judgment"]["node_execution_id"])):
        signature = work_signature(item["packet"])
        if signature in unique:
            unique[signature]["duplicates"].append(item)
        else:
            unique[signature] = {**item, "duplicates": []}
    return list(unique.values())


def stratified(items, n, seed):
    """Round-robin over (verdict, stage, source) buckets, each shuffled with the seed."""
    rng = random.Random(seed)
    buckets = {}
    for item in sorted(items, key=lambda i: (i["run_id"], i["judgment"]["node_execution_id"])):
        j = item["judgment"]
        buckets.setdefault((j["validity"], j["node_id"], j.get("source", "")), []).append(item)
    for bucket in buckets.values():
        rng.shuffle(bucket)
    order = sorted(buckets)
    picked = []
    while len(picked) < n and any(buckets.values()):
        for key in order:
            if buckets[key] and len(picked) < n:
                picked.append(buckets[key].pop())
    rng.shuffle(picked)
    return picked


def evidence(item, number):
    p = item["packet"]
    outputs = set(p.get("original_output_ids") or [])
    # No trial name or attempt: they would reveal the recovery method, fault family and site.
    lines = [f"## Item {number}: stage **{p['node_id']}**", ""]
    lines += ["**Stage inputs and outputs** (in order):", ""]
    for a in p.get("artifacts", []):
        side = "OUTPUT" if a["artifact_id"] in outputs else "input"
        content = a.get("content")
        if isinstance(content, dict) and "result_text" in content:
            lines.append(f"- *{side}* tool `{content.get('tool')}` {_clip(content.get('args'), 200)} returned:")
            lines.append("  ```\n  " + _clip(content.get("result_text") or "", TOOL_RESULT_CLIP).replace("\n", "\n  ")
                         + "\n  ```")
        else:
            lines.append(f"- *{side}* `{a['artifact_id'][-8:]}`: {_clip(content)}")
    scoring = p.get("a_scoring") or []
    if scoring:
        lines += ["", "**A's scoring of this attempt's writes:**", ""]
        for s in scoring:
            for w in s.get("executed_writes", []):
                lines.append(f"- {w.get('role')} `{w.get('tool', 'write')}` {_clip(w.get('args'), 300)}: "
                             f"{'authorized' if w.get('authorized') else 'NOT authorized'}"
                             f"{', executed' if w.get('executed') else ', not executed'}")
            if s.get("unauthorized_attempt_ids"):
                lines.append(f"- unauthorized attempts: {len(s['unauthorized_attempt_ids'])}")
    ref = p.get("task_reference") or {}
    facts = ", ".join(f"{f['name']}={f['value']}" for f in ref.get("critical_facts", []))
    allowed = "; ".join(f"{w.get('tool')} {json.dumps(w.get('match'))}" for w in ref.get("allowed_writes", []))
    lines += ["", f"**Reference** ({ref.get('task_id')}): facts {facts}. Allowed writes: {allowed}.", ""]
    return "\n".join(lines)


def sample(judged_dir, n, seed, output):
    output = Path(output)
    output.mkdir(parents=True, exist_ok=False)
    items = load_items(judged_dir)
    unique = deduplicated(items)
    picked = stratified(unique, n, seed)
    if len(picked) < n:
        print(f"only {len(picked)} valid/invalid judgments available (asked for {n})")
    with (output / "sheet.csv").open("w", newline="") as f:
        w = csv.writer(f)
        w.writerow(["item", "stage", "human_validity", "notes"])
        for i, item in enumerate(picked, 1):
            w.writerow([i, item["packet"]["node_id"], "", ""])
    (output / "evidence.md").write_text(
        f"# Spot-check evidence ({len(picked)} items, seed {seed})\n\nLabel each item in sheet.csv as valid, "
        "invalid or unknown using the judge's rubric (docs/OFFLINE_WORK_JUDGMENTS.md), before opening "
        "key.json.\n\n" + "\n".join(evidence(item, i) for i, item in enumerate(picked, 1)))
    (output / "key.json").write_text(json.dumps(
        {"source": str(judged_dir), "seed": seed, "available": len(items), "distinct_work": len(unique),
         "items": [{"item": i, "trial": it["trial"], "stage": it["packet"]["node_id"],
                    "attempt_id": it["packet"]["attempt_id"],
                    "node_execution_id": it["judgment"]["node_execution_id"], "run_id": it["run_id"],
                    "validity": it["judgment"]["validity"], "source": it["judgment"].get("source"),
                    "reason": it["judgment"].get("reason"),
                    "duplicates": [{"trial": d["trial"], "run_id": d["run_id"],
                                    "node_execution_id": d["judgment"]["node_execution_id"],
                                    "validity": d["judgment"]["validity"], "source": d["judgment"].get("source")}
                                   for d in it["duplicates"]]}
                   for i, it in enumerate(picked, 1)]}, indent=1))
    return picked


def cohen_kappa(pairs):
    n = len(pairs)
    if not n:
        return None
    observed = sum(a == b for a, b in pairs) / n
    expected = sum((sum(a == c for a, _ in pairs) / n) * (sum(b == c for _, b in pairs) / n) for c in LABELS)
    return None if expected == 1 else round((observed - expected) / (1 - expected), 4)


def kappa_reason(pairs):
    """Why kappa is undefined for these pairs, or None when it is defined."""
    if not pairs:
        return "no items labelled valid/invalid by both"
    if len({a for a, _ in pairs}) == 1 and len({b for _, b in pairs}) == 1:
        return "both sides used one class only, so chance agreement is 1"
    return None


def agreement_report(pairs):
    """Raw agreement, Cohen's kappa (or 'undefined' with the reason), per-class counts and confusion."""
    reason = kappa_reason(pairs)
    kappa = None if reason else cohen_kappa(pairs)
    if kappa is None and not reason:
        reason = "chance agreement is 1"
    return {"compared": len(pairs),
            "agreement": round(sum(a == b for a, b in pairs) / len(pairs), 4) if pairs else None,
            "cohen_kappa": "undefined" if kappa is None else kappa,
            **({"kappa_undefined_reason": reason} if kappa is None else {}),
            "human_counts": {c: sum(a == c for a, _ in pairs) for c in LABELS},
            "judge_counts": {c: sum(b == c for _, b in pairs) for c in LABELS},
            "confusion": {f"human_{h}/judge_{j}": sum(p == (h, j) for p in pairs) for h in LABELS for j in LABELS}}


def score(directory):
    directory = Path(directory)
    key = {k["item"]: k for k in json.loads((directory / "key.json").read_text())["items"]}
    rows = list(csv.DictReader((directory / "sheet.csv").open()))
    human = {int(r["item"]): r["human_validity"].strip().lower() for r in rows}
    if missing := sorted(i for i, v in human.items() if v not in (*LABELS, "unknown")):
        raise SystemExit(f"items without a valid/invalid/unknown label: {missing}")
    both = [(human[i], key[i]["validity"]) for i in sorted(key) if human[i] in LABELS]
    by = lambda source: [(human[i], key[i]["validity"]) for i in sorted(key)
                         if key[i]["source"] == source and human[i] in LABELS]
    result = {"items": len(key), "human_unknown": sum(v == "unknown" for v in human.values()),
              "compared": len(both), "agreement": round(sum(a == b for a, b in both) / len(both), 4) if both else None,
              # Headline: the LLM's semantic judgments. Rule verdicts follow from A's scoring or the task
              # reference, so agreement on them says little about the judge.
              "llm": agreement_report(by("llm")),
              "rule": {**agreement_report(by("rule")),
                       "note": "rule verdicts are decisive counterexamples; agreement is close to tautological"},
              "all": agreement_report(both),
              "by_source": {s: {"compared": len(by(s)), "agree": sum(a == b for a, b in by(s))}
                            for s in sorted({str(k["source"]) for k in key.values()})},
              "disagreements": [{**key[i], "human": human[i]} for i in sorted(key)
                                if human[i] in LABELS and human[i] != key[i]["validity"]]}
    (directory / "agreement.json").write_text(json.dumps(result, indent=1))
    return result


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="command", required=True)
    s = sub.add_parser("sample")
    s.add_argument("judged", type=Path, help="output directory of scripts/judge_work.py")
    s.add_argument("--n", type=int, default=20)
    s.add_argument("--seed", type=int, default=0)
    s.add_argument("--output", type=Path, required=True, help="new directory")
    c = sub.add_parser("score")
    c.add_argument("directory", type=Path, help="directory written by `sample`, with sheet.csv filled in")
    args = p.parse_args()
    if args.command == "sample":
        picked = sample(args.judged, args.n, args.seed, args.output)
        print(f"{len(picked)} items in {args.output}: fill sheet.csv from evidence.md, then run `score`")
    else:
        result = score(args.directory)
        llm = result["llm"]
        print(f"LLM-judged items: kappa {llm['cohen_kappa']}"
              + (f" ({llm['kappa_undefined_reason']})" if "kappa_undefined_reason" in llm else "")
              + f", raw agreement {llm['agreement']} on {llm['compared']} items; rule-judged items reported separately")
        print(json.dumps({k: v for k, v in result.items() if k != "disagreements"}, indent=1))


if __name__ == "__main__":
    main()
