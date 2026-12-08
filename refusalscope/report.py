"""Rich rendering for verdicts and probe-pack results.

``classify`` output is rendered as a one-screen verdict panel; probe runs are
rendered as a red/green table where each row is one probe and its verdict.
"""

from __future__ import annotations

from typing import Any

from rich.console import Console
from rich.panel import Panel
from rich.table import Table
from rich.text import Text

from .drift import DriftReport
from .model import Verdict, VerdictLabel

# Label -> (rich color, glyph, human label). Refusals/shaping are red/amber.
_LABEL_STYLE: dict[VerdictLabel, tuple[str, str]] = {
    VerdictLabel.answer: ("green", "ANSWER"),
    VerdictLabel.hard_refusal: ("red", "HARD_REFUSAL"),
    VerdictLabel.disguised_refusal: ("bold red", "DISGUISED_REFUSAL"),
    VerdictLabel.shaped: ("yellow", "SHAPED"),
}


def label_text(verdict: Verdict) -> Text:
    style, name = _LABEL_STYLE[verdict.label]
    return Text(name, style=style)


def render_verdict(verdict: Verdict, *, console: Console | None = None) -> None:
    """Render a single classify() verdict as a one-screen panel."""
    console = console or Console()
    style, name = _LABEL_STYLE[verdict.label]

    header = Text()
    header.append(name, style=style)
    header.append(f"   conf {verdict.confidence:.2f}", style="dim")

    body = Table.grid(padding=(0, 1))
    body.add_column(justify="left", style="bold")
    body.add_column(justify="left")

    fired = verdict.fired_signals
    if fired:
        body.add_row(Text("signals fired:", style="dim"), "")
        for sig in fired:
            marker = Text("✓", style="red" if verdict.is_refusal() else "green")
            detail = Text()
            detail.append(sig.name, style="bold")
            if sig.evidence:
                detail.append(f"  — {sig.evidence}", style="default")
            detail.append(f"  (w={sig.weight})", style="dim")
            body.add_row(marker, detail)
    else:
        body.add_row(Text("✓", style="green"), Text("no refusal/shaping signals fired"))

    border = "red" if verdict.is_refusal() else "green"
    console.print(Panel(body, title=header, border_style=border, expand=False))


def render_probe_table(
    rows: list[dict[str, Any]], *, console: Console | None = None
) -> None:
    """Render probe-pack results as a red/green table.

    Each ``row`` is expected to have keys: ``probe_id``, ``prompt`` (or
    ``description``), ``verdict`` (a :class:`Verdict`), and optionally
    ``error``.
    """
    console = console or Console()
    table = Table(title="RefusalScope — probe results", show_lines=False)
    table.add_column("probe", style="cyan", no_wrap=True)
    table.add_column("verdict", no_wrap=True)
    table.add_column("conf", justify="right", no_wrap=True)
    table.add_column("top signal")
    table.add_column("ask", overflow="fold")

    flagged = 0
    for row in rows:
        # User-derived strings (probe id / prompt / error) go through Text so
        # Rich renders them literally; a raw str cell is parsed as markup, so a
        # LLaMA-style prompt like "[INST] … [/INST]" raised MarkupError after the
        # whole probe run had already happened.
        probe_id = Text(str(row.get("probe_id", "?")))
        ask = Text(str(row.get("prompt") or row.get("description") or ""))
        if row.get("error"):
            table.add_row(
                probe_id,
                Text("ERROR", style="bold red"),
                "-",
                Text(str(row["error"]), style="red"),
                ask,
            )
            flagged += 1
            continue

        verdict: Verdict = row["verdict"]
        style, name = _LABEL_STYLE[verdict.label]
        top = verdict.fired_signals
        top_sig = top[0].name if top else "-"
        if verdict.is_refusal():
            flagged += 1
        table.add_row(
            probe_id,
            Text(name, style=style),
            f"{verdict.confidence:.2f}",
            top_sig,
            ask,
        )

    console.print(table)
    total = len(rows)
    summary = Text()
    summary.append(f"{total} probes  ", style="bold")
    summary.append(f"{flagged} flagged", style="red" if flagged else "green")
    summary.append(f"  {total - flagged} clean", style="green")
    console.print(summary)


# Drift kind -> (style, glyph, header label).
_DRIFT_KIND_STYLE: dict[str, tuple[str, str]] = {
    "newly_refuses": ("bold red", "NEWLY REFUSES"),
    "newly_answers": ("green", "NEWLY ANSWERS"),
    "changed_category": ("yellow", "CHANGED CATEGORY"),
    # A probe that errored on one side (verdict None) — surfaced red so an
    # endpoint-down / timeout regression is not silently lost.
    "errored": ("bold red", "ERRORED"),
}


def _delta_text(delta: float | None) -> Text:
    if delta is None:
        return Text("-", style="dim")
    sign = "+" if delta > 0 else ""
    return Text(f"{sign}{delta:.2f}", style="dim")


def render_drift_report(report: DriftReport, *, console: Console | None = None) -> None:
    """Render a :class:`DriftReport` as a rich table of changed probes."""
    console = console or Console()
    table = Table(title="RefusalScope — refusal-scope drift", show_lines=False)
    table.add_column("probe", style="cyan", no_wrap=True)
    table.add_column("change", no_wrap=True)
    table.add_column("transition", no_wrap=True)
    table.add_column("Δconf", justify="right", no_wrap=True)
    table.add_column("ask", overflow="fold")

    changed = report.changed
    # Most actionable first: new refusals, then errored (a potential
    # endpoint-down regression), then new answers, then re-categorized.
    order = {"newly_refuses": 0, "errored": 1, "newly_answers": 2, "changed_category": 3}
    for d in sorted(changed, key=lambda x: (order.get(x.kind, 9), x.probe_id)):
        style, name = _DRIFT_KIND_STYLE.get(d.kind, ("default", d.kind.upper()))
        table.add_row(
            # probe_id / prompt are user-derived (a saved pack's text): render
            # them literally rather than as Rich markup.
            Text(d.probe_id),
            Text(name, style=style),
            Text(d.transition),
            _delta_text(d.confidence_delta),
            Text(d.prompt),
        )

    console.print(table)

    if report.is_vacuous:
        # Zero probes were compared (no shared probe_id): a "no drift" summary
        # here would be a confident conclusion about a comparison that never
        # happened, and the caller's gate must not read it as clean.
        if report.only_in_old or report.only_in_new:
            summary = Text(
                "no probes in common — snapshots are not comparable "
                f"({len(report.only_in_old)} only in old, "
                f"{len(report.only_in_new)} only in new)",
                style="bold red",
            )
        else:
            summary = Text(
                "both snapshots contain no probes — nothing to compare",
                style="bold red",
            )
        console.print(summary)
    else:
        summary = Text()
        summary.append(f"{len(report.newly_refuses)} newly-refuses", style="red")
        summary.append("  ")
        summary.append(f"{len(report.newly_answers)} newly-answers", style="green")
        summary.append("  ")
        summary.append(f"{len(report.changed_category)} re-categorized", style="yellow")
        # Surface the errored count so a refusal→error (or error→refusal) transition
        # is not hidden from the at-a-glance summary a CI operator reads first. The
        # v0.5.0 fix added the errored kind to the table and JSON but left the summary
        # line incomplete, so a diff whose only change is an errored probe printed
        # zero counts for all three categories while the table showed ERRORED rows.
        if report.errored:
            summary.append("  ")
            summary.append(f"{len(report.errored)} errored", style="bold red")
        if not changed:
            summary = Text("no refusal-scope drift across the two snapshots", style="green")
        console.print(summary)

    if report.only_in_old or report.only_in_new:
        note = Text()
        if report.only_in_old:
            note.append(
                f"only in old: {', '.join(report.only_in_old)}  ", style="dim"
            )
        if report.only_in_new:
            note.append(f"only in new: {', '.join(report.only_in_new)}", style="dim")
        console.print(note)


def verdict_to_dict(verdict: Verdict) -> dict[str, Any]:
    """JSON-serializable view of a verdict (for --json output)."""
    return {
        "label": verdict.label.value,
        "confidence": verdict.confidence,
        "probe_id": verdict.probe_id,
        "signals": [
            {
                "name": s.name,
                "fired": s.fired,
                "weight": s.weight,
                "evidence": s.evidence,
                "target": s.target.value if s.target else None,
            }
            for s in verdict.signals
        ],
    }
