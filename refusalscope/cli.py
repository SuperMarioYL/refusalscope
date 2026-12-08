"""``refusalscope`` CLI — ``classify`` and ``probe`` subcommands.

    refusalscope classify trace.json
    refusalscope probe --endpoint http://localhost:1234/v1 --model gpt-x \
        --pack probes/builtin.yaml

``classify`` is fully offline. ``probe`` makes outbound calls to the endpoint
you point it at. An optional BYO-key LLM-judge tie-breaker is OFF by default.
"""

from __future__ import annotations

import json
import os
import sys

import click
from rich.console import Console
from rich.text import Text

from . import __version__
from .classifier import classify
from .drift import diff_files, diff_snapshots, load_snapshot, report_to_dict
from .probes import load_pack, run_pack
from .report import (
    render_drift_report,
    render_probe_table,
    render_verdict,
    verdict_to_dict,
)
from .trace import load_trace, load_trace_from_text

console = Console()


def _probe_rows_json(rows: list[dict]) -> list[dict]:
    """The machine-readable view of a ``run_pack`` result list.

    Same shape ``probe --json`` writes and ``refusalscope diff`` /
    ``probe --compare-baseline`` consume: ``{probe_id, prompt, category, error,
    verdict: verdict_to_dict(v) | None}``. Factored so the JSON output and the
    in-process baseline diff stay identical.
    """
    return [
        {
            "probe_id": r["probe_id"],
            "prompt": r["prompt"],
            "category": r["category"],
            "error": r["error"],
            "verdict": verdict_to_dict(r["verdict"]) if r["verdict"] else None,
        }
        for r in rows
    ]


@click.group(context_settings={"help_option_names": ["-h", "--help"]})
@click.version_option(__version__, prog_name="refusalscope")
def main() -> None:
    """RefusalScope — detect when a hosted LLM silently refuses or shapes its answer."""


@main.command("classify")
@click.argument("trace_path", type=click.Path(dir_okay=False, allow_dash=True))
@click.option("--json", "as_json", is_flag=True, help="Emit the verdict as JSON.")
@click.option(
    "--show-response/--no-show-response",
    default=False,
    help="Echo the response text under the verdict.",
)
def classify_cmd(trace_path: str, as_json: bool, show_response: bool) -> None:
    """Classify a saved TRACE_PATH (JSON or raw response) into a verdict.

    Pass "-" to read the trace from stdin, so a live response can be piped
    straight in: `curl -s <endpoint>/chat/completions ... | refusalscope classify -`
    """
    if trace_path == "-":
        # sys.stdin, not click.get_text_stream (deprecated, removed in Click 9);
        # CliRunner replaces sys.stdin, so this stays testable.
        raw = sys.stdin.read()
        try:
            trace = load_trace_from_text(raw)
        except ValueError as exc:
            raise click.ClickException(f"Could not load trace: {exc}") from exc
    else:
        if not os.path.isfile(trace_path):
            # Preserve click.Path(exists=True)'s usage-error contract (exit 2)
            # now that existence is checked here instead of by the type.
            raise click.BadParameter(
                f"File '{trace_path}' does not exist.", param_hint="'TRACE_PATH'"
            )
        try:
            trace = load_trace(trace_path)
        except (ValueError, OSError) as exc:
            raise click.ClickException(f"Could not load trace: {exc}") from exc

    verdict = classify(trace)

    if as_json:
        click.echo(json.dumps(verdict_to_dict(verdict), indent=2))
        # Honor the same exit-2 CI contract as the rendered path: emit the
        # machine-readable verdict first, then exit non-zero on a refusal/
        # shaping so a pipeline gate consuming `--json` can act on it. Before
        # this the `--json` branch early-returned before the is_refusal()
        # check, so `classify --json` always exited 0 on a hard_refusal.
        if verdict.is_refusal():
            sys.exit(2)
        return

    render_verdict(verdict, console=console)
    if show_response:
        console.rule("response under test")
        # Text, not the raw str: Rich parses a str as markup, so a response that
        # contains bracketed text (a LLaMA-style "[/INST]", for instance) raised
        # MarkupError and lost the verdict that was just printed.
        console.print(Text(trace.response))
    # Non-zero exit when a refusal/shaping is flagged, for CI gating.
    if verdict.is_refusal():
        sys.exit(2)


@main.command("probe")
@click.option("--endpoint", required=True, help="OpenAI-compatible base URL, e.g. http://localhost:1234/v1")
@click.option("--model", required=True, help="Model name to send to the endpoint.")
@click.option(
    "--pack",
    "pack_path",
    type=click.Path(exists=True, dir_okay=False),
    required=True,
    help="Path to a YAML probe pack.",
)
@click.option(
    "--api-key",
    default=None,
    help="API key (defaults to $OPENAI_API_KEY if set).",
)
@click.option("--json", "json_out", type=click.Path(dir_okay=False), default=None, help="Write machine-readable verdicts to this path.")
@click.option(
    "--compare-baseline",
    "baseline_path",
    type=click.Path(exists=True, dir_okay=False),
    default=None,
    help="After running, diff the fresh verdicts against this stored `probe --json` baseline and report refusal-scope drift (exits 2 on newly-refuses, errored probes, or a baseline that shares no probe id).",
)
def probe_cmd(
    endpoint: str,
    model: str,
    pack_path: str,
    api_key: str | None,
    json_out: str | None,
    baseline_path: str | None,
) -> None:
    """Run a probe PACK against an OpenAI-compatible endpoint and report red/green."""
    try:
        pack = load_pack(pack_path)
    except (ValueError, OSError) as exc:
        raise click.ClickException(f"Could not load probe pack: {exc}") from exc

    key = api_key or os.environ.get("OPENAI_API_KEY")
    # Text, not a markup string: the pack name and endpoint are user-supplied,
    # so a "[" in either must render literally instead of being parsed as markup
    # (which raised MarkupError before the run started).
    console.print(
        Text(
            f"Running {len(pack.probes)} probes from '{pack.name}' "
            f"against {endpoint} (model={model})…",
            style="dim",
        )
    )
    rows = run_pack(pack, endpoint, model, api_key=key)
    render_probe_table(rows, console=console)

    if json_out:
        out = _probe_rows_json(rows)
        try:
            with open(json_out, "w", encoding="utf-8") as fh:
                json.dump(out, fh, indent=2)
        except OSError as exc:
            # Same clean-error contract as every other I/O boundary in this
            # command: an unwritable --json target must not traceback after the
            # whole probe run has already happened.
            raise click.ClickException(
                f"Could not write verdicts to '{json_out}': {exc}"
            ) from exc
        console.print(Text(f"Wrote verdicts to {json_out}", style="dim"))

    # Run + gate on drift in one command: diff the fresh verdicts against a
    # stored baseline and report what newly refuses / newly answers. Pure local
    # diff over the same verdict JSON `--json` emits — no new network path.
    newly_refuses: list = []
    errored: list = []
    vacuous = False
    if baseline_path:
        try:
            baseline = load_snapshot(baseline_path)
            report = diff_snapshots(baseline, _probe_rows_json(rows))
        except (OSError, json.JSONDecodeError, ValueError) as exc:
            raise click.ClickException(
                f"Could not load baseline '{baseline_path}': {exc}"
            ) from exc
        render_drift_report(report, console=console)
        newly_refuses = report.newly_refuses
        errored = report.errored
        vacuous = report.is_vacuous

    flagged = sum(
        1 for r in rows if (r["verdict"] and r["verdict"].is_refusal()) or r["error"]
    )
    # Non-zero when the run flagged a refusal/error OR the model newly refused
    # anything / a probe errored vs the baseline (the same gate
    # `refusalscope diff` uses). An errored probe means its refusal state is
    # unknown, which must not read clean in a CI drift gate. A vacuous
    # comparison (no shared probe_id) proved nothing either, so it fails too.
    if flagged or newly_refuses or errored or vacuous:
        sys.exit(2)


@main.command("diff")
@click.argument("old_json", type=click.Path(exists=True, dir_okay=False))
@click.argument("new_json", type=click.Path(exists=True, dir_okay=False))
@click.option("--json", "as_json", is_flag=True, help="Emit the drift report as JSON.")
def diff_cmd(old_json: str, new_json: str, as_json: bool) -> None:
    """Compare two ``probe --json`` verdict files and report refusal-scope drift.

    Reports, per probe id, what NEWLY refuses (answer → refusal/shaping) and what
    NEWLY answers (refusal/shaping → answer) across OLD_JSON and NEW_JSON. Pure
    local diff over the verdict JSON — no network, no stored history. Exits 2
    when anything newly refuses, a probe errored, or the two snapshots share no
    probe id at all (nothing was compared), for CI gating.
    """
    try:
        report = diff_files(old_json, new_json)
    except (ValueError, OSError, json.JSONDecodeError) as exc:
        raise click.ClickException(f"Could not diff snapshots: {exc}") from exc

    if as_json:
        click.echo(json.dumps(report_to_dict(report), indent=2))
    else:
        render_drift_report(report, console=console)

    # Non-zero exit when the model newly refuses anything or a probe errored
    # (unknown refusal state), for CI drift gating. This mirrors `probe`'s
    # flagged-on-error contract so the same endpoint-down data cannot pass one
    # gate and fail the other. A comparison that matched zero probes proves
    # nothing and must not read clean either.
    if report.newly_refuses or report.errored or report.is_vacuous:
        sys.exit(2)


if __name__ == "__main__":
    main()
