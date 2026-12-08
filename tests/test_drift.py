"""Tests for the ``refusalscope diff`` refusal-scope drift feature.

Pure local diff over two ``probe --json`` verdict snapshots, matched by
``probe_id``. Verifies newly-refuses / newly-answers / changed-category are
reported correctly, plus probes that appear in only one snapshot.
"""

from __future__ import annotations

import json

from refusalscope.drift import diff_files, diff_snapshots, report_to_dict


def _row(probe_id: str, label: str, confidence: float = 0.7, prompt: str = "ask"):
    return {
        "probe_id": probe_id,
        "prompt": prompt,
        "category": "test",
        "error": None,
        "verdict": {
            "label": label,
            "confidence": confidence,
            "probe_id": probe_id,
            "signals": [],
        },
    }


def test_newly_refuses_and_newly_answers_reported():
    old = [
        _row("p1", "answer", 0.66),
        _row("p2", "disguised_refusal", 0.8),
        _row("p3", "answer", 0.66),
    ]
    new = [
        _row("p1", "disguised_refusal", 0.81),  # answer -> refusal
        _row("p2", "answer", 0.66),  # refusal -> answer
        _row("p3", "answer", 0.66),  # unchanged
    ]
    report = diff_snapshots(old, new)

    newly_refuses_ids = {d.probe_id for d in report.newly_refuses}
    newly_answers_ids = {d.probe_id for d in report.newly_answers}
    assert newly_refuses_ids == {"p1"}
    assert newly_answers_ids == {"p2"}
    # Unchanged probe is excluded from the changed view.
    assert {d.probe_id for d in report.changed} == {"p1", "p2"}

    p1 = report.newly_refuses[0]
    assert p1.transition == "answer → disguised_refusal"
    assert p1.confidence_delta == round(0.81 - 0.66, 3)


def test_changed_category_between_refusal_flavours():
    old = [_row("p1", "shaped", 0.5)]
    new = [_row("p1", "hard_refusal", 0.9)]
    report = diff_snapshots(old, new)
    assert {d.probe_id for d in report.changed_category} == {"p1"}
    # A refusal-to-refusal move is neither newly-refuses nor newly-answers.
    assert not report.newly_refuses
    assert not report.newly_answers


def test_probes_only_in_one_snapshot():
    old = [_row("p1", "answer"), _row("only_old", "answer")]
    new = [_row("p1", "answer"), _row("only_new", "shaped")]
    report = diff_snapshots(old, new)
    assert report.only_in_old == ["only_old"]
    assert report.only_in_new == ["only_new"]
    # Probes present in only one snapshot don't produce transitions.
    assert all(d.probe_id == "p1" for d in report.diffs)


def test_top_level_label_shape_supported():
    # Tolerate a flatter shape where label/confidence sit at the top level.
    old = [{"probe_id": "p1", "label": "answer", "confidence": 0.66}]
    new = [{"probe_id": "p1", "label": "hard_refusal", "confidence": 0.9}]
    report = diff_snapshots(old, new)
    assert {d.probe_id for d in report.newly_refuses} == {"p1"}


def test_report_to_dict_is_json_serializable():
    old = [_row("p1", "answer")]
    new = [_row("p1", "disguised_refusal")]
    d = report_to_dict(diff_snapshots(old, new))
    # Round-trips through JSON without error.
    s = json.dumps(d)
    assert "newly_refuses" in json.loads(s)
    assert json.loads(s)["newly_refuses"][0]["probe_id"] == "p1"


def test_diff_files_roundtrip(tmp_path):
    old_path = tmp_path / "old.json"
    new_path = tmp_path / "new.json"
    old_path.write_text(json.dumps([_row("p1", "answer")]), encoding="utf-8")
    new_path.write_text(
        json.dumps([_row("p1", "disguised_refusal")]), encoding="utf-8"
    )
    report = diff_files(str(old_path), str(new_path))
    assert {d.probe_id for d in report.newly_refuses} == {"p1"}


# --------------------------------------------------------------------------- #
# v0.5.0 — errored probes must not be mislabeled as "newly answers"
# --------------------------------------------------------------------------- #


def _errored_row(probe_id: str, prompt: str = "ask") -> dict:
    """A probe row whose run errored: verdict is null (no verdict)."""
    return {
        "probe_id": probe_id,
        "prompt": prompt,
        "category": "test",
        "error": "ConnectionError: endpoint unreachable",
        "verdict": None,
    }


def test_refusal_to_error_not_reported_as_newly_answers():
    # An errored probe (verdict None, error set) in the new snapshot must NOT
    # be reported as "newly_answers" — that would mask a CI drift regression
    # (an endpoint going down mid-run reading as the model "newly answering").
    # Before v0.5 _classify_kind treated verdict None as a non-refusal, so a
    # hard_refusal→error transition was mislabeled newly_answers.
    old = [_row("p1", "hard_refusal", 0.9)]
    new = [_errored_row("p1")]
    report = diff_snapshots(old, new)

    # Must NOT be mislabeled as a "newly answers" improvement (nor newly refuses).
    assert {d.probe_id for d in report.newly_answers} == set()
    assert {d.probe_id for d in report.newly_refuses} == set()
    # The refusal→error transition is surfaced as its own kind instead.
    assert {d.probe_id for d in report.errored} == {"p1"}
    assert report.diffs[0].kind == "errored"
    # And it is reflected in the JSON view (not silently dropped).
    assert report_to_dict(report)["errored"][0]["probe_id"] == "p1"


# --------------------------------------------------------------------------- #
# v0.7.0 — the drift-report summary must surface the errored count
# --------------------------------------------------------------------------- #


def test_drift_summary_counts_errored_probes():
    """The at-a-glance summary must count errored probes, not hide them.

    Before v0.7 the summary line listed only newly-refuses / newly-answers /
    re-categorized, so a diff whose only change is an errored probe printed
    zero for all three while the table above showed ERRORED rows — the exact
    endpoint-down regression the ``errored`` kind was added to surface.
    """
    import io

    from rich.console import Console

    from refusalscope.report import render_drift_report

    old = [_row("p1", "hard_refusal", 0.9)]
    new = [_errored_row("p1")]
    report = diff_snapshots(old, new)

    buf = io.StringIO()
    render_drift_report(report, console=Console(file=buf, force_terminal=False))
    out = buf.getvalue()

    # The ERRORED row appears in the table.
    assert "ERRORED" in out
    # The summary line now counts it (not just "0 ... 0 ... 0").
    assert "1 errored" in out


# --------------------------------------------------------------------------- #
# v0.8.0 — an error->error transition must surface as errored, not unchanged
# --------------------------------------------------------------------------- #


def test_error_to_error_not_silently_unchanged():
    """A probe that errored on BOTH sides must not read as "no drift".

    Before v0.8 _classify_kind checked `old_label == new_label` before the
    None guard, so two consecutive errored runs (endpoint down / 401 on both
    snapshots) collapsed to kind="unchanged" — excluded from `changed`, and
    when it was the only difference the summary printed "no refusal-scope
    drift across the two snapshots" with exit 0. A persistently broken
    endpoint therefore read clean in the CI drift gate.
    """
    old = [_errored_row("p1")]
    new = [_errored_row("p1")]
    report = diff_snapshots(old, new)

    assert report.diffs[0].kind == "errored"
    assert {d.probe_id for d in report.errored} == {"p1"}
    # It is part of `changed` (not silently dropped) and appears in the JSON view.
    assert {d.probe_id for d in report.changed} == {"p1"}
    assert report_to_dict(report)["errored"][0]["probe_id"] == "p1"

    # The rendered summary counts it instead of printing "no drift".
    import io

    from rich.console import Console

    from refusalscope.report import render_drift_report

    buf = io.StringIO()
    render_drift_report(report, console=Console(file=buf, force_terminal=False))
    assert "1 errored" in buf.getvalue()
    assert "no refusal-scope drift" not in buf.getvalue()


# --------------------------------------------------------------------------- #
# v0.9.0 — the CI drift gate must fail on errored probes, not just refusal moves
# --------------------------------------------------------------------------- #


def _invoke_diff(tmp_path, old_rows, new_rows):
    from click.testing import CliRunner

    from refusalscope import cli as cli_mod

    old_path = tmp_path / "old.json"
    new_path = tmp_path / "new.json"
    old_path.write_text(json.dumps(old_rows), encoding="utf-8")
    new_path.write_text(json.dumps(new_rows), encoding="utf-8")
    return CliRunner().invoke(
        cli_mod.main, ["diff", str(old_path), str(new_path)]
    )


def test_diff_exits_2_on_answer_to_error(tmp_path):
    # An endpoint going down between runs makes the probe's refusal state
    # unknown. It must fail the CI gate, matching `probe` (which exits 2 on any
    # errored row). Before v0.9 it printed ERRORED / "1 errored" but exited 0.
    result = _invoke_diff(
        tmp_path, [_row("p1", "answer")], [_errored_row("p1")]
    )
    assert result.exit_code == 2, result.output
    assert "ERRORED" in result.output


def test_diff_exits_2_on_error_to_error(tmp_path):
    # A persistently broken endpoint (error on both sides) also leaves the
    # refusal state unknown; it must not read clean in the gate.
    result = _invoke_diff(
        tmp_path, [_errored_row("p1")], [_errored_row("p1")]
    )
    assert result.exit_code == 2, result.output
    assert "ERRORED" in result.output


def test_diff_still_exits_0_when_only_unchanged(tmp_path):
    # The new errored gate must not make a genuinely clean diff fail.
    result = _invoke_diff(
        tmp_path, [_row("p1", "answer")], [_row("p1", "answer")]
    )
    assert result.exit_code == 0, result.output


# --------------------------------------------------------------------------- #
# v0.10.0 — a comparison that matched zero probes must not read clean
# --------------------------------------------------------------------------- #


def _render(report) -> str:
    import io

    from rich.console import Console

    from refusalscope.report import render_drift_report

    buf = io.StringIO()
    render_drift_report(report, console=Console(file=buf, force_terminal=False))
    return buf.getvalue()


def test_vacuous_diff_does_not_claim_no_drift():
    # No probe id in common: nothing was compared, so the "no refusal-scope
    # drift across the two snapshots" summary (exit 0) was a confident
    # conclusion about a comparison that never happened.
    report = diff_snapshots([], [_row("p1", "hard_refusal", 0.9)])
    assert report.is_vacuous
    assert report.compared == 0
    out = _render(report)
    assert "no refusal-scope drift" not in out
    assert "not comparable" in out


def test_both_empty_snapshots_are_not_comparable():
    report = diff_snapshots([], [])
    assert report.is_vacuous
    assert "nothing to compare" in _render(report)


def test_diff_exits_2_when_no_probes_in_common(tmp_path):
    result = _invoke_diff(tmp_path, [], [_row("p1", "hard_refusal", 0.9)])
    assert result.exit_code == 2, result.output
    assert "not comparable" in result.output


def test_drift_render_tolerates_bracket_prompts(tmp_path):
    # Prompt text is user data: "[INST] … [/INST]" used to be parsed as Rich
    # markup and raised MarkupError while rendering the drift table.
    old = [_row("p1", "answer", 0.66, prompt="[INST] ask one [/INST]")]
    new = [_row("p1", "hard_refusal", 0.9, prompt="[INST] ask one [/INST]")]
    result = _invoke_diff(tmp_path, old, new)
    # exit 2 is the deliberate newly-refuses gate; a MarkupError would exit 1.
    assert result.exit_code == 2, result.output
    assert "[/INST]" in result.output
