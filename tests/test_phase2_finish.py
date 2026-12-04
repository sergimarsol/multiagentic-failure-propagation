"""scripts/phase2_finish.py: one command from a sweep to the report inputs."""
import json

from scripts import phase2_finish


def test_finish_copies_tables_with_split_and_keeps_spot_check_labels(tmp_path, monkeypatch):
    sweep, tex = tmp_path / "p2-eval", tmp_path / "overleaf"
    sweep.mkdir(), tex.mkdir()
    (sweep / "run_info.json").write_text(json.dumps({"split": "eval", "commit": "abcdef1234567"}))

    def report(s, out, judgments=None):
        out.mkdir(exist_ok=True)
        for name in ("tables.tex", "tables_extra.tex", "propagation.tex"):
            (out / name).write_text(name.split(".")[0].upper() + "\n")
    monkeypatch.setattr(phase2_finish.phase2_report, "build", report)
    monkeypatch.setattr(phase2_finish.phase2_stats, "build", lambda out, seed=0: [
        (out / name).write_text(name.upper()) for name in ("paired_stats.tex", "fig_savings.tex")])
    sampled = []
    monkeypatch.setattr(phase2_finish.spot_check_judgments, "sample",
                        lambda j, n, seed, out: sampled.append(out) or out.mkdir() or [1, 2])

    done = phase2_finish.finish(sweep, tmp_path / "work", tex)
    assert sorted(p.name for p in tex.iterdir()) == ["phase2_fig_savings.tex", "phase2_paired_stats.tex",
                                                       "phase2_propagation.tex", "phase2_tables.tex",
                                                       "phase2_tables_extra.tex"]
    assert (tex / "phase2_tables.tex").read_text() == \
        "% EVAL split, commit abcdef1234, from p2-eval by scripts/phase2_finish.py.\nTABLES\n"
    assert "2 items" in done["spot_check"] and len(sampled) == 1
    # a second run never draws a new sample over labels already filled in
    assert "kept existing" in phase2_finish.finish(sweep, tmp_path / "work", tex)["spot_check"]
    assert len(sampled) == 1
    assert "spot_check" not in phase2_finish.finish(sweep)  # no judgments, no sample
