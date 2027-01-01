"""Self-contained HTML report generator for ``karu.verify``."""

from __future__ import annotations

import html
from pathlib import Path

from karu.verify.types import PageSnapshot, VerifyReport

__all__ = ["render_html_report", "write_html_report"]

_STYLES = """
:root { color-scheme: light dark; --bg: #0f1117; --card: #161922; --border: #262b38;
  --text: #e6e8ef; --muted: #9aa2b6; --ok: #22c55e; --err: #ef4444; --warn: #f59e0b;
  --badge: #232838; }
@media (prefers-color-scheme: light) {
  :root { --bg: #f8f9fb; --card: #ffffff; --border: #e2e6ef; --text: #111827;
    --muted: #5b6478; --badge: #eef1f7; }
}
* { box-sizing: border-box; }
body { margin: 0; font-family: ui-sans-serif, system-ui, -apple-system, sans-serif;
  background: var(--bg); color: var(--text); line-height: 1.5; padding: 1rem; }
.wrap { max-width: 1280px; margin: 0 auto; display: grid;
  grid-template-columns: minmax(0, 1fr); gap: 1.5rem; }
.header { display: flex; justify-content: space-between; align-items: center;
  flex-wrap: wrap; gap: 1rem; padding: 1rem 1.25rem; background: var(--card);
  border: 1px solid var(--border); border-radius: 12px; overflow-wrap: anywhere; }
.pill { padding: 0.25rem 0.75rem; border-radius: 999px; font-weight: 700; font-size: 0.85rem; }
.pill.pass { background: color-mix(in srgb, var(--ok) 18%, transparent); color: var(--ok); }
.pill.fail { background: color-mix(in srgb, var(--err) 18%, transparent); color: var(--err); }
.stats { display: grid; grid-template-columns: repeat(auto-fit, minmax(140px, 1fr)); gap: 0.75rem; }
.stat { background: var(--card); border: 1px solid var(--border); border-radius: 10px;
  padding: 0.9rem 1rem; }
.stat .k { color: var(--muted); font-size: 0.8rem; text-transform: uppercase;
  letter-spacing: .04em; }
.stat .v { font-size: 1.4rem; font-weight: 700; margin-top: 0.15rem; }
section { background: var(--card); border: 1px solid var(--border); border-radius: 12px;
  padding: 1rem 1.25rem; overflow-x: auto; }
h1 { margin: 0; font-size: 1.25rem; }
h2 { margin: 0 0 0.75rem; font-size: 1.05rem; }
table { width: 100%; border-collapse: collapse; font-size: 0.9rem; }
th, td { text-align: left; padding: 0.5rem 0.65rem; border-bottom: 1px solid var(--border);
  vertical-align: top; }
th { color: var(--muted); font-weight: 600; font-size: 0.8rem; text-transform: uppercase; }
code { font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: 0.85em; }
.badge { display: inline-block; padding: 0.1rem 0.45rem; border-radius: 6px;
  background: var(--badge); font-size: 0.75rem; margin-right: 0.25rem; }
.sev-error { color: var(--err); font-weight: 700; }
.sev-warn { color: var(--warn); font-weight: 700; }
.snap-card { border: 1px solid var(--border); border-radius: 10px; padding: 1rem;
  margin-top: 1rem; }
.snap-head { display: flex; justify-content: space-between; align-items: center;
  flex-wrap: wrap; gap: 0.5rem; margin-bottom: 0.75rem; }
.snap-grid { display: grid; grid-template-columns: 1fr; gap: 1rem; align-items: start; }
@media (min-width: 820px) {
  body { padding: 2rem; }
  .header, section { padding: 1.25rem 1.5rem; }
  .snap-grid { grid-template-columns: 2fr 1fr; }
}
figure { margin: 0; }
figcaption { color: var(--muted); font-size: 0.8rem; margin-bottom: 0.4rem; }
img.shot { width: 100%; height: auto; border: 1px solid var(--border); border-radius: 8px;
  display: block; background: #fff; }
.muted { color: var(--muted); }
"""


def _esc(value: object) -> str:
    return html.escape(str(value), quote=True)


def _stat_card(label: str, value: object) -> str:
    return (
        f"<div class='stat'><div class='k'>{_esc(label)}</div>"
        f"<div class='v'>{_esc(value)}</div></div>"
    )


def _render_findings(report: VerifyReport) -> str:
    if not report.findings:
        return '<p class="muted">No errors or warnings found.</p>'
    rows = []
    for f in report.findings:
        cls = "sev-error" if f.severity == "error" else "sev-warn"
        rows.append(
            f"<tr><td class='{cls}'>{_esc(f.severity.upper())}</td>"
            f"<td><code>{_esc(f.category)}</code></td>"
            f"<td><code>{_esc(f.target)}</code></td>"
            f"<td>{_esc(f.message)}</td></tr>"
        )
    return (
        "<table><thead><tr><th>Severity</th><th>Category</th><th>Target</th>"
        f"<th>Message</th></tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )


def _render_routes(report: VerifyReport) -> str:
    app_routes = [r for r in report.routes if not r.is_internal]
    if not app_routes:
        return '<p class="muted">No application routes registered.</p>'
    rows = []
    for r in app_routes:
        methods = ",".join(m for m in r.methods if m != "HEAD") or ",".join(r.methods)
        badges = "".join(f"<span class='badge'>{_esc(b)}</span>" for b in r.badges())
        rows.append(
            f"<tr><td><code>{_esc(methods)}</code></td>"
            f"<td><code>{_esc(r.uri)}</code></td>"
            f"<td><code>{_esc(r.name or '(unnamed)')}</code></td>"
            f"<td>{_esc(r.stack)}</td>"
            f"<td>{badges}</td></tr>"
        )
    return (
        "<table><thead><tr><th>Methods</th><th>URI</th><th>Name</th>"
        f"<th>Stack</th><th>Guards</th></tr></thead><tbody>{''.join(rows)}</tbody></table>"
    )


def _render_snapshot(snap: PageSnapshot) -> str:
    notes: list[str] = [f"HTTP {snap.status}"]
    if snap.console_errors:
        notes.append(f"{len(snap.console_errors)} console error(s)")
    if snap.page_errors:
        notes.append(f"{len(snap.page_errors)} JS error(s)")
    if snap.network_errors:
        notes.append(f"{len(snap.network_errors)} network error(s)")
    if snap.broken_images:
        notes.append(f"{len(snap.broken_images)} broken image(s)")
    if snap.desktop_overflow_px > 1:
        notes.append(f"desktop overflow {snap.desktop_overflow_px}px")
    if snap.mobile_overflow_px > 1:
        notes.append(f"mobile overflow {snap.mobile_overflow_px}px")
    title_part = f" — {_esc(snap.title)}" if snap.title else ""
    return (
        "<div class='snap-card'>"
        f"<div class='snap-head'><div><code>GET {_esc(snap.path)}</code>{title_part}</div>"
        f"<div class='muted'>{_esc(' · '.join(notes))}</div></div>"
        "<div class='snap-grid'>"
        "<figure><figcaption>Desktop (1280&times;800)</figcaption>"
        f"<img class='shot' alt='Desktop {_esc(snap.path)}' "
        f"src='data:image/png;base64,{_esc(snap.desktop_png_b64)}'></figure>"
        "<figure><figcaption>Mobile (390&times;844)</figcaption>"
        f"<img class='shot' alt='Mobile {_esc(snap.path)}' "
        f"src='data:image/png;base64,{_esc(snap.mobile_png_b64)}'></figure>"
        "</div></div>"
    )


def render_html_report(report: VerifyReport, *, app_name: str = "Karu App") -> str:
    """Render a self-contained HTML verification report with embedded screenshots."""
    status_cls = "pass" if report.ok else "fail"
    status_label = "PASS" if report.ok else "FAIL"
    actors = ", ".join(["guest", *report.seeded_actors])
    snaps_html = (
        "".join(_render_snapshot(s) for s in report.snapshots)
        if report.snapshots
        else (
            '<p class="muted">No browser snapshots captured. Pass <code>--browser</code> '
            "to capture desktop and mobile screenshots.</p>"
        )
    )
    stats_html = "".join(
        (
            _stat_card("Routes", len(report.routes)),
            _stat_card("Checks", report.checks_run),
            _stat_card("Snapshots", len(report.snapshots)),
            _stat_card("Errors", len(report.errors)),
            _stat_card("Warnings", len(report.warnings)),
            _stat_card("Duration", f"{report.duration_ms:.0f} ms"),
        )
    )
    return (
        "<!doctype html><html lang='en'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>Karu Verify — {_esc(app_name)}</title>"
        f"<style>{_STYLES}</style></head><body><div class='wrap'>"
        "<header class='header'>"
        f"<div><h1>Karu Verification Report — {_esc(app_name)}</h1>"
        f"<div class='muted'>Packages: {_esc(', '.join(report.packages) or '(none)')} · "
        f"Tables: {_esc(len(report.tables))} · Actors: {_esc(actors)}</div></div>"
        f"<span class='pill {status_cls}'>{status_label}</span>"
        "</header>"
        f"<div class='stats'>{stats_html}</div>"
        f"<section><h2>Findings</h2>{_render_findings(report)}</section>"
        f"<section><h2>Visual Snapshots</h2>{snaps_html}</section>"
        f"<section><h2>Capability Manifest</h2>{_render_routes(report)}</section>"
        "</div></body></html>"
    )


def write_html_report(report: VerifyReport, path: Path, *, app_name: str = "Karu App") -> Path:
    """Write the self-contained HTML verification report to ``path`` and return it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(render_html_report(report, app_name=app_name), encoding="utf-8")
    return path
