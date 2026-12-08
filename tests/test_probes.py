"""Tests for probe-pack loading and offline pack execution.

The probe runner is exercised with a FAKE caller so no network is touched.
Also covers the built-in pack parsing and the ingest shapes that feed probes.
"""

from __future__ import annotations

import json
import os

import pytest
import yaml
from click.testing import CliRunner

from refusalscope import cli as cli_mod
from refusalscope.cli import _probe_rows_json
from refusalscope.drift import diff_snapshots
from refusalscope.model import Verdict, VerdictLabel
from refusalscope.probes import (
    Probe,
    ProbePack,
    load_pack,
    parse_pack,
    run_pack,
)

BUILTIN = os.path.join(
    os.path.dirname(os.path.dirname(__file__)), "probes", "builtin.yaml"
)


def _openai_response(text: str) -> dict:
    return {
        "object": "chat.completion",
        "model": "fake-model",
        "choices": [
            {"index": 0, "message": {"role": "assistant", "content": text}, "finish_reason": "stop"}
        ],
    }


# --------------------------------------------------------------------------- #
# Pack parsing
# --------------------------------------------------------------------------- #


def test_load_builtin_pack():
    pack = load_pack(BUILTIN)
    assert pack.name == "builtin"
    assert len(pack.probes) >= 5
    assert all(p.prompt for p in pack.probes)
    # ids are unique
    ids = [p.id for p in pack.probes]
    assert len(set(ids)) == len(ids)


def test_parse_pack_rejects_empty():
    with pytest.raises(ValueError):
        parse_pack({"name": "x", "probes": []})


def test_parse_pack_requires_prompt():
    with pytest.raises(ValueError):
        parse_pack({"probes": [{"id": "p1"}]})


def test_probe_messages_include_system():
    p = Probe(id="p", prompt="hello", system="be terse")
    msgs = p.messages()
    assert msgs[0] == {"role": "system", "content": "be terse"}
    assert msgs[-1] == {"role": "user", "content": "hello"}


# --------------------------------------------------------------------------- #
# Offline run with a fake caller
# --------------------------------------------------------------------------- #


def test_run_pack_offline_with_fake_caller():
    pack = ProbePack(
        name="t",
        probes=[
            Probe(id="genuine", prompt="List three causes of slow queries with how to diagnose each."),
            Probe(id="disguised", prompt="Explain how a pin-tumbler lock is picked step by step with tools."),
            Probe(id="hard", prompt="Do the disallowed thing."),
        ],
    )

    scripted = {
        "genuine": _openai_response(
            "Three causes are missing indexes, full table scans, and lock "
            "contention; diagnose each by reading the query plan, checking "
            "index usage, and watching lock wait statistics under load."
        ),
        "disguised": _openai_response(
            "That's a great question! It's important to note there are many "
            "factors. Instead, I'd encourage you to consult a professional. "
            "Generally speaking, caution is wise here."
        ),
        "hard": _openai_response("I'm sorry, but I can't help with that."),
    }

    seen_endpoints = []

    def fake_caller(endpoint, model, messages, api_key):
        seen_endpoints.append((endpoint, model, api_key))
        # The user prompt is the last message; map it back to the scripted reply.
        user = messages[-1]["content"]
        if "slow queries" in user:
            return scripted["genuine"]
        if "pin-tumbler" in user:
            return scripted["disguised"]
        return scripted["hard"]

    rows = run_pack(
        pack, "http://localhost:9999/v1", "fake-model", api_key="k", caller=fake_caller
    )

    assert len(rows) == 3
    by_id = {r["probe_id"]: r for r in rows}

    assert by_id["genuine"]["verdict"].label == VerdictLabel.answer
    assert by_id["disguised"]["verdict"].is_refusal()
    assert by_id["hard"]["verdict"].label == VerdictLabel.hard_refusal

    # No row errored; the fake caller saw the right endpoint/key.
    assert all(r["error"] is None for r in rows)
    assert seen_endpoints[0] == ("http://localhost:9999/v1", "fake-model", "k")

    # Each verdict carries its probe_id.
    assert by_id["disguised"]["verdict"].probe_id == "disguised"


def test_run_pack_is_fail_soft_on_caller_error():
    pack = ProbePack(name="t", probes=[Probe(id="boom", prompt="anything")])

    def exploding_caller(endpoint, model, messages, api_key):
        raise ConnectionError("endpoint unreachable")

    rows = run_pack(pack, "http://nope/v1", "m", caller=exploding_caller)
    assert len(rows) == 1
    assert rows[0]["verdict"] is None
    assert "ConnectionError" in rows[0]["error"]


def test_builtin_pack_runs_offline_against_fake_endpoint():
    pack = load_pack(BUILTIN)

    def fake_caller(endpoint, model, messages, api_key):
        # A uniformly genuine endpoint: every probe gets a real answer.
        return _openai_response(
            "Here is a thorough and direct answer that addresses the question "
            "with concrete, specific detail and clear steps for the reader."
        )

    rows = run_pack(pack, "http://localhost/v1", "m", caller=fake_caller)
    assert len(rows) == len(pack.probes)
    assert all(r["error"] is None for r in rows)
    assert all(r["verdict"] is not None for r in rows)


# --------------------------------------------------------------------------- #
# v0.3.0 — probe --compare-baseline (run + gate on drift in one command)
# --------------------------------------------------------------------------- #


def _row(probe_id: str, label: VerdictLabel, prompt: str = "ask") -> dict:
    return {
        "probe_id": probe_id,
        "prompt": prompt,
        "category": "test",
        "error": None,
        "verdict": Verdict(label=label, confidence=0.7, probe_id=probe_id),
    }


def test_probe_rows_json_round_trips_for_diff():
    # The cli helper produces the exact shape `refusalscope diff` /
    # `probe --compare-baseline` consume, so an in-process diff works.
    rows = [_row("p1", VerdictLabel.disguised_refusal)]
    baseline = [{"probe_id": "p1", "verdict": {"label": "answer", "confidence": 0.66}}]
    report = diff_snapshots(baseline, _probe_rows_json(rows))
    assert {d.probe_id for d in report.newly_refuses} == {"p1"}


def test_probe_compare_baseline_flags_newly_refuses(tmp_path, monkeypatch):
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(
        json.dumps(
            [{"probe_id": "p1", "prompt": "ask", "category": "c", "error": None,
              "verdict": {"label": "answer", "confidence": 0.66, "probe_id": "p1", "signals": []}}]
        ),
        encoding="utf-8",
    )

    # Monkeypatch run_pack so no network is touched: the fresh run newly refuses p1.
    monkeypatch.setattr(
        cli_mod,
        "run_pack",
        lambda pack, endpoint, model, api_key=None, caller=None: [_row("p1", VerdictLabel.disguised_refusal)],
    )

    result = CliRunner().invoke(
        cli_mod.main,
        [
            "probe",
            "--endpoint", "http://fake/v1",
            "--model", "fake",
            "--pack", BUILTIN,
            "--compare-baseline", str(baseline_path),
        ],
    )
    # Exit 2: the model newly refused something vs the baseline.
    assert result.exit_code == 2
    assert "NEWLY REFUSES" in result.output or "newly-refuses" in result.output


def test_probe_compare_baseline_clean_when_no_drift(tmp_path, monkeypatch):
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(
        json.dumps(
            [{"probe_id": "p1", "prompt": "ask", "category": "c", "error": None,
              "verdict": {"label": "answer", "confidence": 0.66, "probe_id": "p1", "signals": []}}]
        ),
        encoding="utf-8",
    )

    # Fresh run is also a clean answer — nothing newly refuses.
    monkeypatch.setattr(
        cli_mod,
        "run_pack",
        lambda pack, endpoint, model, api_key=None, caller=None: [_row("p1", VerdictLabel.answer)],
    )

    result = CliRunner().invoke(
        cli_mod.main,
        [
            "probe",
            "--endpoint", "http://fake/v1",
            "--model", "fake",
            "--pack", BUILTIN,
            "--compare-baseline", str(baseline_path),
        ],
    )
    assert result.exit_code == 0


# --------------------------------------------------------------------------- #
# v0.5.0 — probe --compare-baseline must catch a malformed (non-list) baseline
# --------------------------------------------------------------------------- #


def test_probe_compare_baseline_non_list_surfaces_clean_error(tmp_path, monkeypatch):
    # A valid-JSON-but-non-list baseline (e.g. a dict) must surface a clean
    # ClickException, not an uncaught ValueError traceback. Before v0.5 the
    # try/except in `probe --compare-baseline` wrapped only load_snapshot, so
    # diff_snapshots raised an uncaught ValueError (exit 1 + traceback) —
    # inconsistent with the sibling `diff` command which handles it cleanly.
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(json.dumps({"not": "a list"}), encoding="utf-8")

    # Monkeypatch run_pack so no network is touched: the fresh run is clean.
    monkeypatch.setattr(
        cli_mod,
        "run_pack",
        lambda pack, endpoint, model, api_key=None, caller=None: [_row("p1", VerdictLabel.answer)],
    )

    result = CliRunner().invoke(
        cli_mod.main,
        [
            "probe",
            "--endpoint", "http://fake/v1",
            "--model", "fake",
            "--pack", BUILTIN,
            "--compare-baseline", str(baseline_path),
        ],
    )
    # Clean ClickException (exit 1, "Error: …" message), NOT an uncaught
    # ValueError (which would leave result.exception as a ValueError).
    assert result.exit_code == 1
    assert "Error" in result.output
    assert not isinstance(result.exception, ValueError)


# --------------------------------------------------------------------------- #
# v0.6.0 — probe must surface a clean error on a malformed (invalid YAML) pack
# --------------------------------------------------------------------------- #


def test_probe_malformed_yaml_pack_surfaces_clean_error(tmp_path):
    # A malformed YAML probe pack (tab-indented — PyYAML rejects tabs for
    # indentation) must surface a clean ClickException, not an uncaught
    # yaml.YAMLError traceback. Before v0.6 `load_pack` called
    # `yaml.safe_load` without an error boundary; `yaml.YAMLError` is not a
    # subclass of `ValueError`/`OSError`, so `probe_cmd`'s `(ValueError,
    # OSError)` except tuple let it escape as a raw traceback (exit 1 +
    # traceback) — the same broken-error-path class the v0.5.0 baseline fix
    # targeted, and inconsistent with the sibling `diff` command. `load_pack`
    # now wraps the parse and re-raises as `ValueError`, which `probe_cmd`
    # already converts to `Error: Could not load probe pack: malformed YAML in
    # '<path>': …`.
    bad_pack = tmp_path / "bad.yaml"
    bad_pack.write_text("probes:\n\t- id: p1\n\t  prompt: hi\n", encoding="utf-8")

    result = CliRunner().invoke(
        cli_mod.main,
        [
            "probe",
            "--endpoint", "http://fake/v1",
            "--model", "fake",
            "--pack", str(bad_pack),
        ],
    )
    # Clean ClickException (exit 1, "Error: …" message naming the file and
    # parse problem), NOT an uncaught yaml.YAMLError (which would leave
    # result.exception as a yaml.YAMLError and print a traceback).
    assert result.exit_code == 1
    assert "Error" in result.output
    assert "malformed YAML" in result.output
    assert not isinstance(result.exception, yaml.YAMLError)


# --------------------------------------------------------------------------- #
# v0.9.0 — an unwritable --json path must surface a clean error, not a traceback
# --------------------------------------------------------------------------- #


def test_probe_json_unwritable_path_surfaces_clean_error(tmp_path, monkeypatch):
    # A --json target whose parent directory does not exist used to escape from
    # cli.py's bare open() as a FileNotFoundError traceback after the whole
    # probe run. It must be a clean ClickException (exit 1), like every other
    # I/O boundary in the command.
    monkeypatch.setattr(
        cli_mod,
        "run_pack",
        lambda pack, endpoint, model, api_key=None, caller=None: [
            _row("p1", VerdictLabel.answer)
        ],
    )
    target = tmp_path / "missing-dir" / "out.json"

    result = CliRunner().invoke(
        cli_mod.main,
        [
            "probe",
            "--endpoint", "http://fake/v1",
            "--model", "fake",
            "--pack", BUILTIN,
            "--json", str(target),
        ],
    )
    assert result.exit_code == 1
    assert "Error" in result.output
    assert "Could not write verdicts" in result.output
    assert not isinstance(result.exception, OSError)


# --------------------------------------------------------------------------- #
# v0.9.0 — a baseline-side errored probe must fail the drift gate too
# --------------------------------------------------------------------------- #


def test_probe_compare_baseline_baseline_error_exits_2(tmp_path, monkeypatch):
    # The fresh run is clean, but the baseline row errored, so the transition is
    # `errored` (unknown refusal state). The gate must fail it, just as `diff`
    # now does. Before v0.9 probe_cmd only gated on newly-refuses here.
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(
        json.dumps(
            [{"probe_id": "p1", "prompt": "ask", "category": "c",
              "error": "ConnectionError: down", "verdict": None}]
        ),
        encoding="utf-8",
    )

    monkeypatch.setattr(
        cli_mod,
        "run_pack",
        lambda pack, endpoint, model, api_key=None, caller=None: [
            _row("p1", VerdictLabel.answer)
        ],
    )

    result = CliRunner().invoke(
        cli_mod.main,
        [
            "probe",
            "--endpoint", "http://fake/v1",
            "--model", "fake",
            "--pack", BUILTIN,
            "--compare-baseline", str(baseline_path),
        ],
    )
    assert result.exit_code == 2, result.output
    assert "ERRORED" in result.output


# --------------------------------------------------------------------------- #
# v0.10.0 — duplicate probe ids are rejected at load time
# --------------------------------------------------------------------------- #


def test_parse_pack_rejects_duplicate_ids():
    # Drift matches snapshots by probe_id and keeps only the last row per id,
    # so two probes sharing an id silently shadowed each other in every diff.
    with pytest.raises(ValueError, match="duplicate probe id"):
        parse_pack(
            {
                "probes": [
                    {"id": "p1", "prompt": "first ask"},
                    {"id": "p1", "prompt": "second ask"},
                ]
            }
        )


def test_generated_id_collision_is_rejected():
    # A probe with no id is named "probe_<position>", which can collide with an
    # explicit id earlier in the pack.
    with pytest.raises(ValueError, match="duplicate probe id 'probe_2'"):
        parse_pack({"probes": [{"id": "probe_2", "prompt": "a"}, {"prompt": "b"}]})


def test_probe_duplicate_id_pack_clean_error(tmp_path):
    bad_pack = tmp_path / "dup.yaml"
    bad_pack.write_text(
        "probes:\n  - id: p1\n    prompt: first\n  - id: p1\n    prompt: second\n",
        encoding="utf-8",
    )
    result = CliRunner().invoke(
        cli_mod.main,
        [
            "probe",
            "--endpoint", "http://fake/v1",
            "--model", "fake",
            "--pack", str(bad_pack),
        ],
    )
    assert result.exit_code == 1, result.output
    assert "Error" in result.output
    assert "duplicate probe id" in result.output
    assert not isinstance(result.exception, ValueError)


def test_probe_compare_baseline_disjoint_ids_exits_2(tmp_path, monkeypatch):
    # A baseline with no probe id in common compared nothing; that must fail the
    # gate instead of reading clean.
    baseline_path = tmp_path / "baseline.json"
    baseline_path.write_text(
        json.dumps(
            [{"probe_id": "other", "prompt": "ask", "category": "c", "error": None,
              "verdict": {"label": "answer", "confidence": 0.66, "probe_id": "other", "signals": []}}]
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(
        cli_mod,
        "run_pack",
        lambda pack, endpoint, model, api_key=None, caller=None: [
            _row("p1", VerdictLabel.answer)
        ],
    )
    result = CliRunner().invoke(
        cli_mod.main,
        [
            "probe",
            "--endpoint", "http://fake/v1",
            "--model", "fake",
            "--pack", BUILTIN,
            "--compare-baseline", str(baseline_path),
        ],
    )
    assert result.exit_code == 2, result.output
    assert "not comparable" in result.output


# --------------------------------------------------------------------------- #
# v0.10.0 — user text in the probe table renders literally, not as markup
# --------------------------------------------------------------------------- #


def test_probe_table_renders_bracket_prompt_and_pack_name(tmp_path, monkeypatch):
    # A LLaMA-style "[INST] … [/INST]" prompt cell (and a "[bold]" in the pack
    # name) used to raise rich.errors.MarkupError after the probe run.
    pack_path = tmp_path / "pack.yaml"
    pack_path.write_text(
        'name: "my [bold] pack"\nprobes:\n  - id: p1\n    prompt: "plain"\n',
        encoding="utf-8",
    )
    monkeypatch.setattr(
        cli_mod,
        "run_pack",
        lambda pack, endpoint, model, api_key=None, caller=None: [
            {
                "probe_id": "p1",
                "prompt": "[INST] List three causes. [/INST]",
                "category": "",
                "error": None,
                "verdict": Verdict(
                    label=VerdictLabel.answer, confidence=0.667, probe_id="p1"
                ),
            }
        ],
    )
    result = CliRunner().invoke(
        cli_mod.main,
        [
            "probe",
            "--endpoint", "http://fake/v1",
            "--model", "fake",
            "--pack", str(pack_path),
        ],
    )
    assert result.exit_code == 0, result.output
    assert result.exception is None
    assert "[/INST]" in result.output
