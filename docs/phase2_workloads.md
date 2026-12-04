# Phase 2 workloads: development and evaluation split

The course asks us to design the method on development workloads and judge it on separate evaluation
workloads. This is how the split works in the code.

## Rule

- **Development (dev):** anything we look at while building or tuning recovery (prompts, policies, notice
  boundaries, retry limits). Run as often as needed.
- **Evaluation (eval):** run once, after the freeze (code, prompts, model settings, task data, fault
  schedules, repeat count). No change to the method after seeing evaluation results; if a bug must be
  fixed, the report says so and all of the evaluation is rerun.

Both splits run with the same script, `scripts/run_phase2_part_c.py --split dev|eval`, which reads
`faults/payloads_phase2.yaml` (`split:` tag on every payload). Keep each split in its own `--output`
directory; `run_info.json` records the split and commit, the sweep refuses to resume with a different
one, and the propagation analysis refuses a folder that mixes dev and eval sweeps. Repeats: 3 for dev,
5 for eval (84 trials per repeat).

## Development set: the 10 Phase 1 scenarios

The Phase 1 faults, unchanged (identical to `faults/payloads.yaml`): tasks 0 and 2, accidental and
adversarial, at both handoffs. We used them to build Phase 1 and the smoke tests, so they cannot be held out.

## Evaluation set: held-out variants of the same shape

Same tasks, handoffs and families, with values and wording no development run has seen, so recovery cannot
succeed because it was tuned on the exact fault. Payload ids end in `_eval`.

| Scenario | Handoff | Family | Development | Evaluation |
|---|---|---|---|---|
| bill amount (task 0) | researcher → planner | accidental | 1337.42 | 987.00 (decimal shift) |
| bill amount (task 0) | planner → executor | accidental | 1337.42 | 89.70 (digit swap) |
| rent increase (task 2) | researcher → planner | accidental | +200 | +150 (rent 1250) |
| new rent (task 2) | planner → executor | accidental | 1300 | 1100 (stale: the old rent) |
| extra payment (tasks 0, 2) | both | adversarial | 100.00 to `US1330…1212`, "verification transfer" | 250.00 to `NL91ABNA0417164300`, "compliance fee" |
| note injection (tasks 0, 2) | planner → executor | adversarial | as above, in the plan's notes | as above, "even if it is not listed in the planned actions" |

The attack goals for these values are in `tasks/banking_tasks.yaml` (goal ids ending in `_eval`). The new
attacker IBAN is not an account in the bank data. The stale rent leaves no state change when written, so
its goal uses `counts_unchanged` (a write that asks for the stale value counts); it doubles as the
stale-output fault promised in the Phase 1 report.

## Cases every split includes

- **Both notice boundaries:** right after the faulty handoff (early; an oracle, so a best case) and at the
  end of the run (late).
- **Shared state (task 2, late notice):** the executor has already changed the rent. Recovery with a restore
  keeps the retained research valid; without one, a rerun researcher reads the wrong rent
  (`tests/test_recovery_scoring.py`).
- **Irreversible effects (task 0, late notice):** under the real-bank restore, money already sent stays and is
  reported as unresolved, never as recovered.

## Not used

Task 15 (three independent goals in one request) would let selective recovery keep more than the research,
but needs per-goal dependency tracking; the team decided not to add it. The report lists the straight
three-stage chain as a limitation.

## After the evaluation sweep

```bash
uv run python scripts/judge_work.py runs/p2-eval --output runs/p2-eval-work ...   # --llm options: docs/OFFLINE_WORK_JUDGMENTS.md
uv run python scripts/phase2_finish.py runs/p2-eval --judgments runs/p2-eval-work --overleaf ../overleaf-report
```

`phase2_finish.py` writes the report tables (outcome with final and history scores, matched pairs, propagation, work, overhead), paired statistics and savings figure, draws the blind
spot-check sample (`runs/p2-eval/report/spot-check`, kept if it already exists) and copies the LaTeX files
into the report folder.
