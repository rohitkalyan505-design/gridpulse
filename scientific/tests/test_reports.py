"""
GridPulse — Stage 7D Deterministic Reports, Exports & OpenAPI Tests
All fixtures are strictly SYNTHETIC. Zero network, DB, or LLM dependencies.
"""

import csv
from datetime import datetime, timedelta, timezone
import io
import json
import os
from pathlib import Path
import re
import unittest

from scientific.anomaly.contracts import (
    AnomalyDetectionConfig,
    ExcursionDetectorConfig,
    TelemetryIntegrityConfig,
)
from scientific.contracts.enums import IssueSeverity
from scientific.contracts.issues import ProcessingIssue
from scientific.decisions.contracts import DecisionPolicyConfig, RecommendationActionType
from scientific.pipeline.contracts import ScientificPipelineConfig
from scientific.pipeline.runner import run_scientific_pipeline
from scientific.reports import (
    REPORT_SCHEMA_VERSION,
    ReportCompletenessStatus,
    ReportExportLimits,
    ReportLimitExceededError,
    ReportStorageStatus,
    ReportType,
    ReportValidationError,
    export_report_csv,
    export_report_html,
    export_report_json,
    generate_report,
    sanitize_csv_cell,
)
from scientific.scenarios.generators import (
    DEFAULT_EXECUTION_TS,
    DEFAULT_START_TS,
    build_regular_batch,
    make_synthetic_asset_spec,
    make_synthetic_thermal_config,
)

_REPO_ROOT = Path(__file__).resolve().parents[2]


def _make_sample_pipeline_result(sample_count: int = 8, *, with_decisions: bool = True):
    aid = "TX-RPT-7D-01"
    spec = make_synthetic_asset_spec(aid)
    volts = [230.0, 230.0, 190.0, 188.0, 189.0, 190.0, 230.0, 230.0]
    oil_map = {DEFAULT_START_TS + timedelta(minutes=5 * i): 50.0 + i for i in range(sample_count)}
    hs_map = {DEFAULT_START_TS: 60.0}
    batch = build_regular_batch(
        asset_id=aid,
        sample_count=sample_count,
        voltage_profile=volts if sample_count == 8 else None,
        status_flags_by_index={0: {"voltage_b": "SUSPECT"}},
    )
    anom = AnomalyDetectionConfig(
        enable_m1_excursions=True,
        enable_m5_telemetry_integrity=True,
        m1_config=ExcursionDetectorConfig(
            min_persistence_duration_seconds=300.0,
            min_consecutive_samples=2,
            voltage_lower_pu=0.90,
            voltage_upper_pu=1.10,
        ),
        m5_config=TelemetryIntegrityConfig(),
    )
    policy = (
        DecisionPolicyConfig(
            policy_id="RPT-POLICY-7D",
            policy_version="1.0.0",
            policy_provenance="SYNTHETIC_STAGE7D_TEST",
            enabled_actions=tuple(RecommendationActionType),
            min_persistence_seconds_for_engineering_review=300.0,
            min_corroborating_signals_for_inspection=2,
            min_corroborating_signals_for_maintenance_review=2,
            allow_maintenance_review=False,
            is_synthetic_preset=True,
        )
        if with_decisions
        else None
    )
    cfg = ScientificPipelineConfig(
        execution_timestamp=DEFAULT_EXECUTION_TS,
        asset_spec=spec,
        thermal_config=make_synthetic_thermal_config(aid, top_oil_temp_by_ts=oil_map, hot_spot_temp_by_ts=hs_map),
        anomaly_config=anom,
        decision_policy=policy,
        decision_tenant_id="tenant-rpt-7d" if with_decisions else None,
    )
    return run_scientific_pipeline(batch, cfg)


class TestReportsEngineAndExportersStage7D(unittest.TestCase):
    def test_report_determinism_validation_and_traceability(self) -> None:
        pipe = _make_sample_pipeline_result()
        gen_ts = datetime(2026, 7, 16, 0, 0, 0, tzinfo=timezone.utc)

        r1 = generate_report(pipe, report_type=ReportType.TRANSFORMER_OPERATIONAL_ASSESSMENT, generation_timestamp=gen_ts, is_synthetic=True)
        r2 = generate_report(pipe, report_type=ReportType.TRANSFORMER_OPERATIONAL_ASSESSMENT, generation_timestamp=gen_ts, is_synthetic=True)

        self.assertEqual(r1.schema_version, REPORT_SCHEMA_VERSION)
        self.assertEqual(r1.report_id, r2.report_id)
        self.assertEqual(r1.storage_status, ReportStorageStatus.IN_MEMORY_GENERATED)
        self.assertTrue(r1.requires_human_review)
        self.assertIn("PDF", r1.unsupported_exports)
        self.assertEqual(export_report_json(r1), export_report_json(r2))

        # Every anomaly event & recommendation has a matching ReportSourceRef
        src_by_kind = {(s.source_kind, s.source_id) for s in r1.source_refs}
        self.assertIn(("SCIENTIFIC_PIPELINE_RUN", pipe.run_id), src_by_kind)
        self.assertIn(("TELEMETRY_DIGEST", pipe.provenance.telemetry_digest), src_by_kind)
        self.assertIn(("CONFIG_DIGEST", pipe.config_digest), src_by_kind)
        for ev in r1.critical_anomaly_events + r1.non_critical_anomaly_events:
            self.assertIn(("ANOMALY_EVENT", ev["event_id"]), src_by_kind)
        for rec in r1.recommendations:
            self.assertIn(("DECISION_RECOMMENDATION", rec["recommendation_id"]), src_by_kind)

        # Evidence classifications preserved without fabrication/upgrades
        self.assertIn("MEASURED", r1.evidence_counts)
        self.assertIn("CALCULATED", r1.evidence_counts)
        self.assertIn("MODELED", r1.evidence_counts)

        # Invalid inputs rejected strictly
        with self.assertRaises(ReportValidationError):
            generate_report("not-a-result", report_type=ReportType.ANOMALY_ASSESSMENT, generation_timestamp=gen_ts)  # type: ignore[arg-type]
        with self.assertRaises(ValueError):
            generate_report(pipe, report_type=ReportType.ANOMALY_ASSESSMENT, generation_timestamp=datetime(2026, 7, 16, 0, 0, 0))
        with self.assertRaises(ValueError):
            generate_report(pipe, report_type=ReportType.ANOMALY_ASSESSMENT, generation_timestamp=datetime(2026, 7, 16, 0, 0, 0, tzinfo=timezone(timedelta(hours=5, minutes=30))))
        with self.assertRaises(ReportValidationError):
            ReportExportLimits(max_csv_rows=0)
        with self.assertRaises(ReportValidationError):
            ReportExportLimits(max_json_bytes=True)  # type: ignore[arg-type]

    def test_all_five_report_types_and_missing_lineage_disclosure(self) -> None:
        pipe = _make_sample_pipeline_result(with_decisions=False)
        gen_ts = datetime(2026, 7, 16, 0, 0, 0, tzinfo=timezone.utc)
        for rtype in ReportType:
            rep = generate_report(pipe, report_type=rtype, generation_timestamp=gen_ts, is_synthetic=True)
            self.assertEqual(rep.report_type, rtype)
            self.assertTrue(any("decision-support" in d.lower() for d in rep.missing_data_disclosures))
            self.assertEqual(rep.decision_summary["evaluation_status"], "NOT_RUN")

    def test_critical_issue_limit_refuses_silent_truncation(self) -> None:
        pipe = _make_sample_pipeline_result()
        extra_crit = [
            ProcessingIssue("test", IssueSeverity.CRITICAL, "ERR_TEST", "Critical test", "field", None)
            for _ in range(3)
        ]
        pipe_with_crit = type(pipe)(**{**pipe.__dict__, "issues": list(pipe.issues) + extra_crit})
        gen_ts = datetime(2026, 7, 16, 0, 0, 0, tzinfo=timezone.utc)
        with self.assertRaises(ReportLimitExceededError):
            generate_report(
                pipe_with_crit,
                report_type=ReportType.TELEMETRY_DATA_QUALITY,
                generation_timestamp=gen_ts,
                limits=ReportExportLimits(max_critical_issues_inline=2),
            )

    def test_json_export_strict_rfc8259_unicode_non_finite_and_limits(self) -> None:
        pipe = _make_sample_pipeline_result()
        gen_ts = datetime(2026, 7, 16, 0, 0, 0, tzinfo=timezone.utc)
        rep = generate_report(
            pipe,
            report_type=ReportType.ANOMALY_ASSESSMENT,
            generation_timestamp=gen_ts,
            is_synthetic=True,
            additional_limitations=("Unicode test: Ω °C µs — café",),
        )
        raw_json = export_report_json(rep)
        parsed = json.loads(raw_json)
        self.assertEqual(parsed["report_id"], rep.report_id)
        self.assertIn("Ω °C µs — café", raw_json)

        # Non-finite float inside report dict becomes tagged JSON {"$number": "NaN"}, never bare NaN
        rep_nan = type(rep)(**{**rep.__dict__, "metrics_summary": {"bad": float("nan"), "inf": float("inf")}})
        nan_json = export_report_json(rep_nan)
        self.assertNotIn(":NaN", nan_json)
        self.assertIn('{"$number":"NaN"}', nan_json)
        self.assertIn('{"$number":"Infinity"}', nan_json)
        json.loads(nan_json)

        # Size limit enforced
        with self.assertRaises(ReportLimitExceededError):
            export_report_json(rep, limits=ReportExportLimits(max_json_bytes=100))

    def test_csv_export_formula_injection_quoting_unicode_and_limits(self) -> None:
        # Formula injection neutralization unit checks
        self.assertEqual(sanitize_csv_cell("=CMD|' /C calc'!A0"), "'=CMD|' /C calc'!A0")
        self.assertEqual(sanitize_csv_cell("+1+1"), "'+1+1")
        self.assertEqual(sanitize_csv_cell("-1+1"), "'-1+1")
        self.assertEqual(sanitize_csv_cell("@SUM(A1:A2)"), "'@SUM(A1:A2)")
        self.assertEqual(sanitize_csv_cell("  =SUM(A1:A2)"), "'  =SUM(A1:A2)")
        self.assertEqual(sanitize_csv_cell("\t=1"), "'\t=1")
        self.assertEqual(sanitize_csv_cell("\r=1"), "'\r=1")
        self.assertEqual(sanitize_csv_cell("\n=1"), "'\n=1")
        self.assertEqual(sanitize_csv_cell("\u00a0=1"), "'\u00a0=1")
        # Genuine negative numbers preserved as numbers
        self.assertEqual(sanitize_csv_cell(-12.5), "-12.5")
        self.assertEqual(sanitize_csv_cell(None), "")
        self.assertEqual(sanitize_csv_cell(True), "true")

        pipe = _make_sample_pipeline_result()
        gen_ts = datetime(2026, 7, 16, 0, 0, 0, tzinfo=timezone.utc)
        rep = generate_report(pipe, report_type=ReportType.TRANSFORMER_OPERATIONAL_ASSESSMENT, generation_timestamp=gen_ts, is_synthetic=True)

        # Inject hostile strings with commas, quotes, newlines, unicode, formulas
        hostile_issue = {
            "stage": "validation",
            "severity": "CRITICAL",
            "code": "ERR_HOSTILE",
            "field_name": 'a,"b"\nc',
            "timestamp": None,
            "message": "=HYPERLINK(\"http://evil\",\"Ω\")",
        }
        rep_hostile = type(rep)(**{**rep.__dict__, "critical_issues": (hostile_issue,)})
        csv_text = export_report_csv(rep_hostile, section="issues")
        rows = list(csv.reader(io.StringIO(csv_text)))
        self.assertEqual(rows[0], ["stage", "severity", "code", "field_name", "timestamp", "message"])
        self.assertEqual(rows[1][3], 'a,"b"\nc')
        self.assertTrue(rows[1][5].startswith("'=HYPERLINK("))
        self.assertIn("Ω", rows[1][5])

        # Records CSV preserves explicit unit/quality/evidence columns
        rec_csv = export_report_csv(rep, section="records")
        rec_rows = list(csv.reader(io.StringIO(rec_csv)))
        self.assertEqual(len(rec_rows), 9)  # header + 8 records
        self.assertIn("voltage_a_unit", rec_rows[0])
        self.assertIn("voltage_a_quality", rec_rows[0])
        self.assertIn("voltage_a_evidence", rec_rows[0])

        # Row limit enforced
        with self.assertRaises(ReportLimitExceededError):
            export_report_csv(rep, section="records", limits=ReportExportLimits(max_csv_rows=3))
        with self.assertRaises(ReportValidationError):
            export_report_csv(rep, section="unknown")

    def test_html_export_xss_escaping_csp_no_external_assets_and_a11y(self) -> None:
        pipe = _make_sample_pipeline_result()
        gen_ts = datetime(2026, 7, 16, 0, 0, 0, tzinfo=timezone.utc)
        rep = generate_report(pipe, report_type=ReportType.OPERATIONAL_DECISION_SUPPORT, generation_timestamp=gen_ts, is_synthetic=True)
        xss_issue = {
            "stage": "test",
            "severity": "CRITICAL",
            "code": "<script>alert(1)</script>",
            "message": '<img src=x onerror="alert(2)"> & "quoted" \'single\'',
        }
        rep_xss = type(rep)(**{**rep.__dict__, "critical_issues": (xss_issue,)})
        html_doc = export_report_html(rep_xss)

        # Escaping
        self.assertNotIn("<script>alert(1)</script>", html_doc)
        self.assertNotIn("<img src=x", html_doc)
        self.assertIn("&lt;script&gt;alert(1)&lt;/script&gt;", html_doc)
        self.assertIn("&lt;img src=x onerror=&quot;alert(2)&quot;&gt;", html_doc)

        # CSP & zero external assets
        self.assertIn("Content-Security-Policy", html_doc)
        self.assertIn("default-src 'none'", html_doc)
        self.assertNotIn("http://", html_doc)
        self.assertNotIn("https://", html_doc)

        # Accessibility & disclosures
        self.assertIn('<html lang="en">', html_doc)
        self.assertIn("<main", html_doc)
        self.assertIn("<caption>", html_doc)
        self.assertIn('scope="col"', html_doc)
        self.assertIn("SYNTHETIC DATA ONLY", html_doc)
        self.assertIn("IN_MEMORY_GENERATED", html_doc)

        # Size limit enforced
        with self.assertRaises(ReportLimitExceededError):
            export_report_html(rep, limits=ReportExportLimits(max_html_bytes=100))

    def test_large_report_export_safety(self) -> None:
        pipe = _make_sample_pipeline_result(sample_count=200, with_decisions=False)
        gen_ts = datetime(2026, 7, 16, 0, 0, 0, tzinfo=timezone.utc)
        rep = generate_report(pipe, report_type=ReportType.SCIENTIFIC_PIPELINE_EXECUTION, generation_timestamp=gen_ts, is_synthetic=True)
        self.assertEqual(len(rep.record_rows), 200)
        parsed = json.loads(export_report_json(rep))
        self.assertEqual(len(parsed["record_rows"]), 200)
        csv_rows = list(csv.reader(io.StringIO(export_report_csv(rep, section="records"))))
        self.assertEqual(len(csv_rows), 201)

    def test_openapi_spec_matches_actual_nextjs_api_routes(self) -> None:
        spec_path = _REPO_ROOT / "docs" / "api" / "openapi.json"
        self.assertTrue(spec_path.exists(), "docs/api/openapi.json missing")
        with open(spec_path, encoding="utf-8") as fh:
            spec = json.load(fh)

        self.assertTrue(spec["openapi"].startswith("3.1"))
        self.assertIn("info", spec)
        self.assertIn("paths", spec)
        self.assertIn("components", spec)
        self.assertIn("securitySchemes", spec["components"])

        # Discover every actual app/api/**/route.ts and its exported HTTP methods
        api_root = _REPO_ROOT / "app" / "api"
        discovered: dict[str, set[str]] = {}
        method_re = re.compile(r"export\s+async\s+function\s+(GET|POST|PUT|PATCH|DELETE)\b")
        for route_file in sorted(api_root.rglob("route.ts")):
            rel = route_file.relative_to(api_root).parent.as_posix()
            # Convert Next.js [id] -> OpenAPI {id}
            openapi_path = "/api" + ("" if rel == "." else "/" + re.sub(r"\[([^\]]+)\]", r"{\1}", rel))
            text = route_file.read_text(encoding="utf-8")
            methods = {m.lower() for m in method_re.findall(text)}
            discovered[openapi_path] = methods

        spec_paths = {
            path: {k.lower() for k in ops.keys() if k.lower() in {"get", "post", "put", "patch", "delete"}}
            for path, ops in spec["paths"].items()
        }
        self.assertEqual(set(spec_paths.keys()), set(discovered.keys()))
        for path, methods in discovered.items():
            self.assertEqual(spec_paths[path], methods, f"HTTP method mismatch for {path}")

        # Verify critical honesty notes in OpenAPI
        post_session = spec["paths"]["/api/auth/session"]["post"]
        self.assertIn("503", post_session["responses"])
        explain_desc = spec["paths"]["/api/recommendations/{id}/explain"]["post"]["description"]
        self.assertIn("allowExternal=false", explain_desc)


if __name__ == "__main__":
    unittest.main()
