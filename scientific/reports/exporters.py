"""
GridPulse — Safe Deterministic Report Exporters (Stage 7D.4)
Implements strict RFC 8259 JSON, formula-injection-safe RFC 4180 CSV,
and CSP-hardened, XSS-escaped semantic HTML5 reports.

PDF export is NOT implemented and must NOT be claimed.
"""

import csv
import html
import io
import json
import math
from typing import Any, Dict, List, Optional, Sequence, Tuple

from scientific.contracts.results import _to_json_compatible
from scientific.reports.contracts import (
    ReportExportLimits,
    ReportLimitExceededError,
    ReportPayload,
    ReportValidationError,
)

# Leading characters that spreadsheet apps (Excel, Sheets, Calc) evaluate as formulas.
_CSV_FORMULA_TRIGGERS = frozenset({"=", "+", "-", "@", "\t", "\r", "\n"})

_RECORD_CSV_COLUMNS: Tuple[str, ...] = (
    "record_index",
    "timestamp",
    "asset_id",
    "voltage_a_value", "voltage_a_unit", "voltage_a_quality", "voltage_a_evidence",
    "current_a_value", "current_a_unit", "current_a_quality", "current_a_evidence",
    "apparent_power_value", "apparent_power_unit", "apparent_power_quality", "apparent_power_evidence",
    "loading_ratio_value", "loading_ratio_unit", "loading_ratio_quality", "loading_ratio_evidence",
    "top_oil_temp_value", "top_oil_temp_unit", "top_oil_temp_quality", "top_oil_temp_evidence",
    "modeled_top_oil_temp_value", "modeled_top_oil_temp_unit", "modeled_top_oil_temp_quality", "modeled_top_oil_temp_evidence",
    "current_imbalance_value", "current_imbalance_unit", "current_imbalance_quality", "current_imbalance_evidence",
    "is_thermal_quarantined",
)

_ANOMALY_CSV_COLUMNS: Tuple[str, ...] = (
    "event_id", "asset_id", "detector_id", "method_type", "category",
    "attribution", "channel_name", "severity", "start_time", "end_time",
    "duration_seconds", "sample_count", "quality", "evidence", "message",
)

_RECOMMENDATION_CSV_COLUMNS: Tuple[str, ...] = (
    "recommendation_id", "asset_id", "action_type", "priority", "rule_id",
    "rule_version", "policy_id", "quality", "evidence", "requires_human_review",
    "title", "explanation",
)

_ISSUE_CSV_COLUMNS: Tuple[str, ...] = (
    "stage", "severity", "code", "field_name", "timestamp", "message",
)


def sanitize_csv_cell(value: Any) -> str:
    """
    Formats a CSV cell safely:
    - None -> ""
    - bool -> "true" / "false"
    - finite int/float -> plain numeric string (preserves negative numbers like -1.5)
    - dict/list -> compact strict JSON (then formula-checked)
    - str -> neutralizes spreadsheet formula injection by prefixing "'" when the
      raw string OR whitespace-stripped string begins with =, +, -, @, TAB, or CR.
    """
    if value is None:
        return ""
    if type(value) is bool:
        return "true" if value else "false"
    if type(value) is int:
        return str(value)
    if type(value) is float:
        if math.isfinite(value):
            return str(value)
        text = json.dumps(_to_json_compatible(value), sort_keys=True, separators=(",", ":"))
    elif isinstance(value, (dict, list, tuple)):
        text = json.dumps(_to_json_compatible(value), sort_keys=True, separators=(",", ":"), allow_nan=False)
    else:
        text = str(value)

    if not text:
        return ""
    if text[0] in _CSV_FORMULA_TRIGGERS:
        return "'" + text
    stripped = text.lstrip()
    if stripped and stripped[0] in _CSV_FORMULA_TRIGGERS:
        return "'" + text
    return text


def export_report_json(
    report: ReportPayload,
    *,
    limits: Optional[ReportExportLimits] = None,
    pretty: bool = False,
) -> str:
    """Exports a ReportPayload as strict RFC 8259 JSON (no bare NaN/Infinity)."""
    if not isinstance(report, ReportPayload):
        raise ReportValidationError("report must be a ReportPayload instance.")
    eff_limits = limits if limits is not None else ReportExportLimits()
    json_obj = _to_json_compatible(report.to_dict())
    if pretty:
        out = json.dumps(json_obj, indent=2, sort_keys=True, allow_nan=False, ensure_ascii=False)
    else:
        out = json.dumps(json_obj, sort_keys=True, separators=(",", ":"), allow_nan=False, ensure_ascii=False)
    byte_len = len(out.encode("utf-8"))
    if byte_len > eff_limits.max_json_bytes:
        raise ReportLimitExceededError(
            f"JSON export size ({byte_len} bytes) exceeds max_json_bytes ({eff_limits.max_json_bytes})."
        )
    return out


def export_report_csv(
    report: ReportPayload,
    *,
    section: str = "records",
    limits: Optional[ReportExportLimits] = None,
) -> str:
    """
    Exports a selected report section ('records', 'anomalies', 'recommendations', 'issues')
    as UTF-8 RFC 4180 CSV with explicit units/quality/evidence columns and spreadsheet
    formula-injection neutralization. Never silently discards rows.
    """
    if not isinstance(report, ReportPayload):
        raise ReportValidationError("report must be a ReportPayload instance.")
    eff_limits = limits if limits is not None else ReportExportLimits()

    if section == "records":
        cols = _RECORD_CSV_COLUMNS
        rows: Sequence[Dict[str, Any]] = report.record_rows
    elif section == "anomalies":
        cols = _ANOMALY_CSV_COLUMNS
        rows = report.critical_anomaly_events + report.non_critical_anomaly_events
    elif section == "recommendations":
        cols = _RECOMMENDATION_CSV_COLUMNS
        rows = report.recommendations
    elif section == "issues":
        cols = _ISSUE_CSV_COLUMNS
        # Preserves all critical issues individually plus grouped non-critical issue summaries
        non_crit = tuple(
            {
                "stage": g["stage"],
                "severity": g["severity"],
                "code": g["code"],
                "field_name": f"(grouped x{g['count']})",
                "timestamp": g["first_timestamp"],
                "message": g["sample_message"],
            }
            for g in report.non_critical_issue_summary
        )
        rows = report.critical_issues + non_crit
    else:
        raise ReportValidationError(
            f"Unsupported CSV section {section!r}. Choose from: 'records', 'anomalies', 'recommendations', 'issues'."
        )

    if len(rows) > eff_limits.max_csv_rows:
        raise ReportLimitExceededError(
            f"CSV section {section!r} row count ({len(rows)}) exceeds max_csv_rows ({eff_limits.max_csv_rows})."
        )

    buf = io.StringIO()
    writer = csv.writer(buf, lineterminator="\n", quoting=csv.QUOTE_MINIMAL)
    writer.writerow(cols)
    for row in rows:
        writer.writerow([sanitize_csv_cell(row.get(c)) for c in cols])
    return buf.getvalue()


def _esc(value: Any) -> str:
    if value is None:
        return "—"
    return html.escape(str(value), quote=True)


def export_report_html(
    report: ReportPayload,
    *,
    limits: Optional[ReportExportLimits] = None,
) -> str:
    """
    Renders an accessible, self-contained, CSP-hardened semantic HTML5 report
    with zero external assets/scripts/CDNs and full escaping of all untrusted text.
    """
    if not isinstance(report, ReportPayload):
        raise ReportValidationError("report must be a ReportPayload instance.")
    eff_limits = limits if limits is not None else ReportExportLimits()

    synth_banner = (
        '<p class="banner banner-warn" role="alert">'
        "<strong>SYNTHETIC DATA ONLY:</strong> This report uses synthetic telemetry. "
        "Synthetic validation is NOT field validation."
        "</p>"
        if report.is_synthetic
        else ""
    )

    def _kv_rows(items: Sequence[Tuple[str, Any]]) -> str:
        return "".join(
            f"<tr><th scope=\"row\">{_esc(k)}</th><td>{_esc(v)}</td></tr>"
            for k, v in items
        )

    crit_issues_html = (
        "".join(
            f"<li><strong>{_esc(i.get('code'))}</strong> ({_esc(i.get('stage'))}): "
            f"{_esc(i.get('message'))}</li>"
            for i in report.critical_issues
        )
        if report.critical_issues
        else "<li>None reported.</li>"
    )

    non_crit_issues_html = (
        "".join(
            f"<tr><td>{_esc(g.get('stage'))}</td><td>{_esc(g.get('severity'))}</td>"
            f"<td>{_esc(g.get('code'))}</td><td>{_esc(g.get('count'))}</td>"
            f"<td>{_esc(g.get('sample_message'))}</td></tr>"
            for g in report.non_critical_issue_summary
        )
        if report.non_critical_issue_summary
        else '<tr><td colspan="5">None reported.</td></tr>'
    )

    all_events = report.critical_anomaly_events + report.non_critical_anomaly_events
    events_html = (
        "".join(
            f"<tr><td>{_esc(e.get('event_id'))}</td><td>{_esc(e.get('detector_id'))}</td>"
            f"<td>{_esc(e.get('severity'))}</td><td>{_esc(e.get('channel_name'))}</td>"
            f"<td>{_esc(e.get('quality'))}</td><td>{_esc(e.get('evidence'))}</td>"
            f"<td>{_esc(e.get('message'))}</td></tr>"
            for e in all_events
        )
        if all_events
        else '<tr><td colspan="7">No anomaly events emitted.</td></tr>'
    )

    recs_html = (
        "".join(
            f"<tr><td>{_esc(r.get('recommendation_id'))}</td><td>{_esc(r.get('action_type'))}</td>"
            f"<td>{_esc(r.get('priority'))}</td><td>{_esc(r.get('quality'))}</td>"
            f"<td>{_esc(r.get('evidence'))}</td><td>{_esc(r.get('requires_human_review'))}</td>"
            f"<td>{_esc(r.get('title'))}</td></tr>"
            for r in report.recommendations
        )
        if report.recommendations
        else '<tr><td colspan="7">No operational recommendations emitted.</td></tr>'
    )

    ev_badges = " ".join(
        f'<span class="badge">{_esc(k)}: {_esc(v)}</span>'
        for k, v in sorted(report.evidence_counts.items())
    ) or '<span class="badge">None</span>'
    q_badges = " ".join(
        f'<span class="badge">{_esc(k)}: {_esc(v)}</span>'
        for k, v in sorted(report.quality_counts.items())
    ) or '<span class="badge">None</span>'

    limitations_html = "".join(f"<li>{_esc(lim)}</li>" for lim in report.known_limitations)
    disclosures_html = "".join(f"<li>{_esc(d)}</li>" for d in report.missing_data_disclosures)

    doc = f"""<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none';">
<title>GridPulse Report — {_esc(report.report_id)}</title>
<style>
body {{ font-family: system-ui, -apple-system, Segoe UI, sans-serif; color: #0e1f3d; background: #f5f7fb; margin: 0; padding: 1.5rem; line-height: 1.5; }}
main {{ max-width: 1080px; margin: 0 auto; background: #fff; border: 1px solid #dde3ee; border-radius: 8px; padding: 1.5rem; }}
h1 {{ margin-top: 0; font-size: 1.4rem; }}
h2 {{ font-size: 1.1rem; border-bottom: 1px solid #dde3ee; padding-bottom: 0.25rem; margin-top: 1.5rem; }}
.banner {{ padding: 0.75rem 1rem; border-radius: 6px; margin: 0.75rem 0; }}
.banner-warn {{ background: #fff7e6; border: 1px solid #f59e0b; color: #78350f; }}
.banner-crit {{ background: #fef2f2; border: 1px solid #dc2626; color: #7f1d1d; }}
.banner-info {{ background: #eef2ff; border: 1px solid #6366f1; color: #1e1b4b; }}
.badge {{ display: inline-block; padding: 0.15rem 0.5rem; margin: 0.15rem; font-size: 0.8rem; border-radius: 999px; background: #eef1f7; border: 1px solid #cbd5e1; }}
table {{ width: 100%; border-collapse: collapse; margin-top: 0.5rem; font-size: 0.875rem; }}
caption {{ text-align: left; font-weight: 600; margin-bottom: 0.25rem; }}
th, td {{ border: 1px solid #dde3ee; padding: 0.4rem 0.6rem; text-align: left; vertical-align: top; word-break: break-word; }}
th {{ background: #f5f7fb; }}
.skip-link {{ position: absolute; left: -9999px; }}
.skip-link:focus {{ position: static; }}
</style>
</head>
<body>
<a class="skip-link" href="#report-main">Skip to report content</a>
<main id="report-main">
<header>
  <h1>GridPulse Engineering Report — {_esc(report.report_type.value)}</h1>
  {synth_banner}
  <p class="banner banner-info">
    <strong>Human Review Required:</strong> {_esc(report.requires_human_review)} |
    <strong>Storage Status:</strong> {_esc(report.storage_status.value)} — {_esc(report.storage_notice)}
  </p>
</header>

<section aria-labelledby="sec-overview">
  <h2 id="sec-overview">Overview &amp; Traceability</h2>
  <table>
    <caption>Report metadata and cryptographic digests</caption>
    <tbody>
      {_kv_rows([
          ("Report ID", report.report_id),
          ("Schema Version", report.schema_version),
          ("Scientific Run ID", report.run_id),
          ("Asset ID", report.asset_id),
          ("Generation Timestamp (UTC)", report.generation_timestamp.isoformat()),
          ("Pipeline Version", report.pipeline_version),
          ("Telemetry Digest", report.telemetry_digest),
          ("Config Digest", report.config_digest),
          ("Completeness Status", report.completeness_status.value),
          ("Unsupported Exports", ", ".join(report.unsupported_exports)),
      ])}
    </tbody>
  </table>
  <p><strong>Evidence Counts:</strong> {ev_badges}</p>
  <p><strong>Quality Counts:</strong> {q_badges}</p>
</section>

<section aria-labelledby="sec-critical">
  <h2 id="sec-critical">Critical Issues ({_esc(len(report.critical_issues))})</h2>
  <div class="banner banner-crit" role="region" aria-label="Critical issues">
    <ul>{crit_issues_html}</ul>
  </div>
  <table>
    <caption>Grouped non-critical issues</caption>
    <thead><tr><th scope="col">Stage</th><th scope="col">Severity</th><th scope="col">Code</th><th scope="col">Count</th><th scope="col">Sample Message</th></tr></thead>
    <tbody>{non_crit_issues_html}</tbody>
  </table>
</section>

<section aria-labelledby="sec-anomalies">
  <h2 id="sec-anomalies">Anomaly Findings ({_esc(len(all_events))} total, {_esc(len(report.critical_anomaly_events))} critical)</h2>
  <table>
    <caption>Anomaly events</caption>
    <thead><tr><th scope="col">Event ID</th><th scope="col">Detector</th><th scope="col">Severity</th><th scope="col">Channel</th><th scope="col">Quality</th><th scope="col">Evidence</th><th scope="col">Message</th></tr></thead>
    <tbody>{events_html}</tbody>
  </table>
</section>

<section aria-labelledby="sec-recommendations">
  <h2 id="sec-recommendations">Operational Recommendations ({_esc(len(report.recommendations))})</h2>
  <table>
    <caption>Decision-support recommendations</caption>
    <thead><tr><th scope="col">ID</th><th scope="col">Action</th><th scope="col">Priority</th><th scope="col">Quality</th><th scope="col">Evidence</th><th scope="col">Human Review</th><th scope="col">Title</th></tr></thead>
    <tbody>{recs_html}</tbody>
  </table>
</section>

<section aria-labelledby="sec-disclosures">
  <h2 id="sec-disclosures">Missing-Data Disclosures &amp; Known Limitations</h2>
  <h3>Missing-Data Disclosures</h3>
  <ul>{disclosures_html}</ul>
  <h3>Known Limitations</h3>
  <ul>{limitations_html}</ul>
</section>
</main>
</body>
</html>
"""
    byte_len = len(doc.encode("utf-8"))
    if byte_len > eff_limits.max_html_bytes:
        raise ReportLimitExceededError(
            f"HTML export size ({byte_len} bytes) exceeds max_html_bytes ({eff_limits.max_html_bytes})."
        )
    return doc
