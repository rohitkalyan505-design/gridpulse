"""
GridPulse — Python Scientific Engine Service Bridge (Stage 5.5 / 5.9 Hardened)
- Case-insensitive X-GridPulse-Service-Key lookup + constant-time hmac.compare_digest.
- Strict boolean validation (rejects "false", "true", "0", "1", numbers, null).
- Strict non-bool integer pagination validation (never leaks HTTP 500 on bad input).
- Parses ALL OperationalContext fields and rejects unknown keys explicitly.
- Honest anomaly scope reporting (m5_integrity_only vs disabled).
"""

from datetime import datetime, timezone
import hmac
import json
import math
from typing import Any, Dict, Optional, Set, Tuple

from scientific.anomaly.contracts import (
    AnomalyBaselineSpec,
    AnomalyDetectionConfig,
    BaselineDetectorConfig,
    ConsistencyDetectorConfig,
    DriftDetectorConfig,
    ExcursionDetectorConfig,
    FeatureBaselineStats,
    RateLimitRule,
    RateOfChangeDetectorConfig,
    TelemetryIntegrityConfig,
    ThermalResidualConfig,
)
from scientific.anomaly.serialization import AuditArtifactStore
from scientific.api.storage import (
    StorageConflictError,
    StorageConfigurationError,
    StorageIntegrityError,
)
from scientific.contracts.asset import OperationalLimits, TransformerAssetSpec
from scientific.contracts.enums import (
    CoolingType,
    EvidenceClassification,
    InsulationClass,
    ParameterSourceClass,
    WindingMaterial,
)
from scientific.decisions.contracts import (
    DecisionPolicyConfig,
    OperationalContext,
    RecommendationActionType,
)
from scientific.pipeline.contracts import ScientificPipelineConfig
from scientific.pipeline.runner import run_scientific_pipeline

_ALLOWED_OP_CTX_KEYS = frozenset({
    "asset_criticality",
    "criticality_source",
    "has_maintenance_history",
    "last_inspection_utc",
    "last_maintenance_utc",
    "open_work_order_refs",
    "operating_constraints",
    "customer_policy_reference",
    "is_synthetic",
})

_ALLOWED_ANOMALY_MODES = frozenset({"m5_integrity_only", "configured_detectors"})


_ALLOWED_BASELINE_SPEC_KEYS = frozenset({
    "baseline_id",
    "asset_id",
    "feature_names",
    "anomaly_threshold",
    "drift_sensitivity",
    "model_metadata",
    "baseline_window_start",
    "baseline_window_end",
    "feature_stats",
    "min_baseline_samples",
    "source_class",
    "is_verified",
    "source_pipeline_version",
    "source_config_digest",
})

_ALLOWED_FEATURE_STATS_KEYS = frozenset({
    "feature_name",
    "unit",
    "median",
    "mad",
    "sample_count",
    "evidence",
    "iqr",
    "min_value",
    "max_value",
})


_MAX_METADATA_DEPTH = 64


def _validate_strict_json_value(
    value: Any,
    path: str,
    *,
    active_ids: Set[int],
    depth: int,
) -> Any:
    """
    Strictly validates RFC 8259 JSON-compatible metadata recursively WITHOUT
    invoking _to_json_compatible() (which tags NaN/Infinity as {"$number": ...}).
    Rejects non-finite floats, unsupported types, non-string dict keys,
    excessive nesting, and circular references.
    """
    if depth > _MAX_METADATA_DEPTH:
        raise ServiceValidationError(
            f"{path} exceeds maximum nesting depth ({_MAX_METADATA_DEPTH})."
        )
    if value is None or type(value) is bool or type(value) is int or type(value) is str:
        return value
    if type(value) is float:
        if not math.isfinite(value):
            raise ServiceValidationError(
                f"{path} contains non-finite float value {value!r}; NaN/Infinity are rejected."
            )
        return value
    obj_id = id(value)
    if type(value) is list:
        if obj_id in active_ids:
            raise ServiceValidationError(f"{path} contains a circular reference.")
        active_ids.add(obj_id)
        try:
            return [
                _validate_strict_json_value(
                    item,
                    f"{path}[{idx}]",
                    active_ids=active_ids,
                    depth=depth + 1,
                )
                for idx, item in enumerate(value)
            ]
        finally:
            active_ids.discard(obj_id)
    if type(value) is dict:
        if obj_id in active_ids:
            raise ServiceValidationError(f"{path} contains a circular reference.")
        active_ids.add(obj_id)
        try:
            out: Dict[str, Any] = {}
            for k, v in value.items():
                if type(k) is not str:
                    raise ServiceValidationError(
                        f"{path} keys must be exact built-in strings, got {type(k).__name__}."
                    )
                if depth == 0 and (not k or k != k.strip()):
                    raise ServiceValidationError(
                        f"{path} top-level keys must be non-empty trimmed strings, got {k!r}."
                    )
                out[k] = _validate_strict_json_value(
                    v,
                    f"{path}.{k}",
                    active_ids=active_ids,
                    depth=depth + 1,
                )
            return out
        finally:
            active_ids.discard(obj_id)
    raise ServiceValidationError(
        f"{path} contains unsupported value type {type(value).__name__}."
    )


def _parse_strict_model_metadata(raw: Any) -> Dict[str, Any]:
    if raw is None:
        raise ServiceValidationError("anomaly_baseline_spec.model_metadata must be a JSON object.")
    if type(raw) is not dict:
        raise ServiceValidationError("anomaly_baseline_spec.model_metadata must be a JSON object.")
    validated = _validate_strict_json_value(
        raw,
        "anomaly_baseline_spec.model_metadata",
        active_ids=set(),
        depth=0,
    )
    # Final defense-in-depth serialization check under strict RFC 8259
    json.dumps(validated, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return validated


def _parse_anomaly_baseline_spec(data: Any) -> AnomalyBaselineSpec:
    if not isinstance(data, dict):
        raise ServiceValidationError("anomaly_baseline_spec must be a JSON object.")
    unknown = sorted(set(data.keys()) - _ALLOWED_BASELINE_SPEC_KEYS)
    if unknown:
        raise ServiceValidationError(
            f"Unsupported anomaly_baseline_spec field(s): {', '.join(unknown)}."
        )
    raw_stats = data.get("feature_stats")
    if not isinstance(raw_stats, dict):
        raise ServiceValidationError("anomaly_baseline_spec.feature_stats must be a JSON object.")

    parsed_stats: Dict[str, FeatureBaselineStats] = {}
    for feat_key, stats_obj in raw_stats.items():
        if not isinstance(feat_key, str) or not isinstance(stats_obj, dict):
            raise ServiceValidationError(
                f"anomaly_baseline_spec.feature_stats[{feat_key!r}] must be a JSON object."
            )
        unknown_s = sorted(set(stats_obj.keys()) - _ALLOWED_FEATURE_STATS_KEYS)
        if unknown_s:
            raise ServiceValidationError(
                f"Unsupported feature_stats[{feat_key!r}] field(s): {', '.join(unknown_s)}."
            )
        try:
            ev = EvidenceClassification(stats_obj.get("evidence", EvidenceClassification.INFERRED.value))
            parsed_stats[feat_key] = FeatureBaselineStats(
                feature_name=stats_obj["feature_name"],
                unit=stats_obj["unit"],
                median=stats_obj["median"],
                mad=stats_obj["mad"],
                sample_count=stats_obj["sample_count"],
                evidence=ev,
                iqr=stats_obj.get("iqr"),
                min_value=stats_obj.get("min_value"),
                max_value=stats_obj.get("max_value"),
            )
        except (KeyError, TypeError, ValueError) as ex:
            raise ServiceValidationError(f"Invalid feature_stats[{feat_key!r}]: {ex}") from ex

    try:
        win_start = (
            _parse_strict_utc(data["baseline_window_start"], "anomaly_baseline_spec.baseline_window_start")
            if data.get("baseline_window_start") is not None
            else None
        )
        win_end = (
            _parse_strict_utc(data["baseline_window_end"], "anomaly_baseline_spec.baseline_window_end")
            if data.get("baseline_window_end") is not None
            else None
        )
        src_cls = ParameterSourceClass(data.get("source_class", ParameterSourceClass.UNKNOWN.value))
        raw_metadata = data["model_metadata"] if "model_metadata" in data else {}
        validated_metadata = _parse_strict_model_metadata(raw_metadata)
        return AnomalyBaselineSpec(
            baseline_id=data["baseline_id"],
            asset_id=data["asset_id"],
            feature_names=list(data.get("feature_names", [])),
            anomaly_threshold=data.get("anomaly_threshold", 3.0),
            drift_sensitivity=data.get("drift_sensitivity", 0.05),
            model_metadata=validated_metadata,
            baseline_window_start=win_start,
            baseline_window_end=win_end,
            feature_stats=parsed_stats,
            min_baseline_samples=data.get("min_baseline_samples"),
            source_class=src_cls,
            is_verified=_require_strict_bool(data, "is_verified", default=False),
            source_pipeline_version=data.get("source_pipeline_version"),
            source_config_digest=data.get("source_config_digest"),
        )
    except ServiceValidationError:
        raise
    except (KeyError, TypeError, ValueError) as ex:
        raise ServiceValidationError(f"Invalid anomaly_baseline_spec: {ex}") from ex


def _parse_optional_anomaly_config(
    body: Dict[str, Any],
    *,
    asset_spec: Optional[TransformerAssetSpec],
    raw_telemetry: Dict[str, Any],
) -> Tuple[Optional[AnomalyDetectionConfig], Optional[AnomalyBaselineSpec], str, Tuple[str, ...]]:
    """Parses explicit anomaly detection configuration without silently claiming full M1-M7."""
    anomaly_mode = body.get("anomaly_mode", "m5_integrity_only")
    if not isinstance(anomaly_mode, str) or anomaly_mode not in _ALLOWED_ANOMALY_MODES:
        raise ServiceValidationError(
            f"Unsupported anomaly_mode {anomaly_mode!r}. Supported modes: "
            f"{sorted(_ALLOWED_ANOMALY_MODES)}."
        )
    if anomaly_mode == "m5_integrity_only":
        if "anomaly_config" in body and body["anomaly_config"] is not None:
            raise ServiceValidationError(
                "anomaly_config must be omitted or null when anomaly_mode='m5_integrity_only'. "
                "Use anomaly_mode='configured_detectors' to supply custom detector configuration."
            )
        if "anomaly_baseline_spec" in body and body["anomaly_baseline_spec"] is not None:
            raise ServiceValidationError(
                "anomaly_baseline_spec must be omitted or null when anomaly_mode='m5_integrity_only'."
            )
        return (
            AnomalyDetectionConfig(
                enable_m5_telemetry_integrity=True,
                m5_config=TelemetryIntegrityConfig(),
            ),
            None,
            "M5_TELEMETRY_INTEGRITY_ONLY",
            ("M5_TELEMETRY_INTEGRITY",),
        )

    raw_cfg = body.get("anomaly_config")
    if not isinstance(raw_cfg, dict):
        raise ServiceValidationError(
            "anomaly_config object is required when anomaly_mode='configured_detectors'."
        )
    allowed_keys = {
        "enable_m1_excursions",
        "enable_m2_rate_of_change",
        "enable_m3_consistency",
        "enable_m4_thermal_residual",
        "enable_m5_telemetry_integrity",
        "enable_m6_baseline",
        "enable_m7_drift",
        "include_suspect_in_monitoring",
        "m1_config",
        "m2_config",
        "m3_config",
        "m4_config",
        "m5_config",
        "m6_config",
        "m7_config",
    }
    unknown = sorted(set(raw_cfg.keys()) - allowed_keys)
    if unknown:
        raise ServiceValidationError(
            f"Unsupported anomaly_config field(s): {', '.join(unknown)}."
        )

    en_m1 = _require_strict_bool(raw_cfg, "enable_m1_excursions", default=False)
    en_m2 = _require_strict_bool(raw_cfg, "enable_m2_rate_of_change", default=False)
    en_m3 = _require_strict_bool(raw_cfg, "enable_m3_consistency", default=False)
    en_m4 = _require_strict_bool(raw_cfg, "enable_m4_thermal_residual", default=False)
    en_m5 = _require_strict_bool(raw_cfg, "enable_m5_telemetry_integrity", default=False)
    en_m6 = _require_strict_bool(raw_cfg, "enable_m6_baseline", default=False)
    en_m7 = _require_strict_bool(raw_cfg, "enable_m7_drift", default=False)
    inc_suspect = _require_strict_bool(raw_cfg, "include_suspect_in_monitoring", default=False)

    has_baseline_payload = (
        "anomaly_baseline_spec" in body and body["anomaly_baseline_spec"] is not None
    )
    if not en_m6 and raw_cfg.get("m6_config") is not None:
        raise ServiceValidationError(
            "m6_config must be omitted or null when enable_m6_baseline=false."
        )
    if not en_m6 and has_baseline_payload:
        raise ServiceValidationError(
            "anomaly_baseline_spec must be omitted or null when enable_m6_baseline=false."
        )

    enabled_ids = []
    baseline_spec: Optional[AnomalyBaselineSpec] = None
    try:
        m1_cfg = None
        if en_m1:
            if not isinstance(raw_cfg.get("m1_config"), dict):
                raise ServiceValidationError("m1_config object required when enable_m1_excursions=true.")
            m1_cfg = ExcursionDetectorConfig(**raw_cfg["m1_config"])
            enabled_ids.append("M1_EXCURSIONS")
        m2_cfg = None
        if en_m2:
            raw_m2 = raw_cfg.get("m2_config")
            if not isinstance(raw_m2, dict) or not isinstance(raw_m2.get("channel_limits"), dict):
                raise ServiceValidationError("m2_config.channel_limits object required when enable_m2_rate_of_change=true.")
            limits = {
                ch: RateLimitRule(**rule)
                for ch, rule in raw_m2["channel_limits"].items()
                if isinstance(rule, dict)
            }
            if len(limits) != len(raw_m2["channel_limits"]):
                raise ServiceValidationError("Every m2_config.channel_limits entry must be an object.")
            m2_cfg = RateOfChangeDetectorConfig(channel_limits=limits)
            enabled_ids.append("M2_RATE_OF_CHANGE")
        m3_cfg = None
        if en_m3:
            if not isinstance(raw_cfg.get("m3_config"), dict):
                raise ServiceValidationError("m3_config object required when enable_m3_consistency=true.")
            m3_cfg = ConsistencyDetectorConfig(**raw_cfg["m3_config"])
            enabled_ids.append("M3_CONSISTENCY")
        m4_cfg = None
        if en_m4:
            if not isinstance(raw_cfg.get("m4_config"), dict):
                raise ServiceValidationError("m4_config object required when enable_m4_thermal_residual=true.")
            m4_cfg = ThermalResidualConfig(**raw_cfg["m4_config"])
            enabled_ids.append("M4_THERMAL_RESIDUAL")
        m5_cfg = None
        if en_m5:
            raw_m5 = raw_cfg.get("m5_config")
            if raw_m5 is not None and not isinstance(raw_m5, dict):
                raise ServiceValidationError("m5_config must be an object or null.")
            m5_cfg = TelemetryIntegrityConfig(**(raw_m5 if raw_m5 is not None else {}))
            enabled_ids.append("M5_TELEMETRY_INTEGRITY")
        m6_cfg = None
        if en_m6:
            raw_m6 = raw_cfg.get("m6_config")
            if not isinstance(raw_m6, dict):
                raise ServiceValidationError("m6_config object required when enable_m6_baseline=true.")
            m6_cfg = BaselineDetectorConfig(**raw_m6)
            if not has_baseline_payload:
                raise ServiceValidationError(
                    "anomaly_baseline_spec is required when enable_m6_baseline=true."
                )
            baseline_spec = _parse_anomaly_baseline_spec(body["anomaly_baseline_spec"])
            if not baseline_spec.feature_stats:
                raise ServiceValidationError(
                    "anomaly_baseline_spec.feature_stats must not be empty when enable_m6_baseline=true."
                )
            tel_asset = raw_telemetry.get("asset_id")
            if asset_spec is not None and baseline_spec.asset_id != asset_spec.asset_id:
                raise ServiceValidationError(
                    f"anomaly_baseline_spec.asset_id ({baseline_spec.asset_id!r}) does not match "
                    f"asset_spec.asset_id ({asset_spec.asset_id!r})."
                )
            if isinstance(tel_asset, str) and tel_asset.strip() and baseline_spec.asset_id != tel_asset.strip():
                raise ServiceValidationError(
                    f"anomaly_baseline_spec.asset_id ({baseline_spec.asset_id!r}) does not match "
                    f"telemetry.asset_id ({tel_asset.strip()!r})."
                )
            enabled_ids.append("M6_BASELINE_MAD")
        m7_cfg = None
        if en_m7:
            if not isinstance(raw_cfg.get("m7_config"), dict):
                raise ServiceValidationError("m7_config object required when enable_m7_drift=true.")
            m7_cfg = DriftDetectorConfig(**raw_cfg["m7_config"])
            enabled_ids.append("M7_DRIFT")

        if not enabled_ids:
            raise ServiceValidationError(
                "At least one detector must be enabled when anomaly_mode='configured_detectors'."
            )

        cfg = AnomalyDetectionConfig(
            enable_m1_excursions=en_m1,
            enable_m2_rate_of_change=en_m2,
            enable_m3_consistency=en_m3,
            enable_m4_thermal_residual=en_m4,
            enable_m5_telemetry_integrity=en_m5,
            enable_m6_baseline=en_m6,
            enable_m7_drift=en_m7,
            include_suspect_in_monitoring=inc_suspect,
            m1_config=m1_cfg,
            m2_config=m2_cfg,
            m3_config=m3_cfg,
            m4_config=m4_cfg,
            m5_config=m5_cfg,
            m6_config=m6_cfg,
            m7_config=m7_cfg,
        )
    except ServiceValidationError:
        raise
    except (TypeError, ValueError) as ex:
        raise ServiceValidationError(f"Invalid anomaly_config: {ex}") from ex

    return cfg, baseline_spec, "CONFIGURED_SUBSET", tuple(enabled_ids)


class ServiceAuthError(PermissionError):
    """Raised when the inter-service secret header is missing or invalid."""


class ServiceValidationError(ValueError):
    """Raised when an API payload fails strict boundary validation."""


def _parse_strict_utc(value: Any, field_name: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ServiceValidationError(f"{field_name} must be a strict UTC ISO-8601 string.")
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError as ex:
        raise ServiceValidationError(f"{field_name} is not a valid ISO-8601 timestamp.") from ex
    if dt.tzinfo is None or dt.utcoffset() != timezone.utc.utcoffset(dt):
        raise ServiceValidationError(f"{field_name} must be strictly UTC (+00:00).")
    return dt.astimezone(timezone.utc)


def _require_strict_bool(container: Dict[str, Any], key: str, *, default: bool = False) -> bool:
    if key not in container:
        return default
    val = container[key]
    if not isinstance(val, bool):
        raise ServiceValidationError(
            f"{key} must be an actual JSON boolean (true/false), got {type(val).__name__}."
        )
    return val


def _parse_optional_int(
    value: Any,
    field_name: str,
    *,
    min_value: int,
    allow_none: bool = True,
) -> Optional[int]:
    if value is None:
        if allow_none:
            return None
        raise ServiceValidationError(f"{field_name} must be an integer >= {min_value}.")
    if isinstance(value, bool) or not isinstance(value, int) or value < min_value:
        raise ServiceValidationError(
            f"{field_name} must be a non-boolean integer >= {min_value}, got {value!r}."
        )
    return value


def _parse_str_tuple(value: Any, field_name: str) -> Tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or not all(isinstance(item, str) and item.strip() for item in value):
        raise ServiceValidationError(f"{field_name} must be an array of non-empty strings.")
    return tuple(value)


def _parse_asset_spec(data: Any) -> Optional[TransformerAssetSpec]:
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ServiceValidationError("asset_spec must be an object or null.")
    try:
        lim_raw = data.get("operational_limits") or {}
        limits = OperationalLimits(**lim_raw) if lim_raw else OperationalLimits()
        return TransformerAssetSpec(
            asset_id=data["asset_id"],
            rated_power_kva=data["rated_power_kva"],
            primary_voltage_v=data["primary_voltage_v"],
            secondary_voltage_v=data["secondary_voltage_v"],
            rated_frequency_hz=data["rated_frequency_hz"],
            phases=data["phases"],
            cooling_type=CoolingType(data["cooling_type"]),
            winding_material=WindingMaterial(data["winding_material"]),
            insulation_class=InsulationClass(data["insulation_class"]),
            vector_group=data.get("vector_group"),
            substation_id=data.get("substation_id"),
            feeder_id=data.get("feeder_id"),
            impedance_percent=data.get("impedance_percent"),
            no_load_loss_kw=data.get("no_load_loss_kw"),
            full_load_loss_kw=data.get("full_load_loss_kw"),
            operational_limits=limits,
        )
    except (KeyError, TypeError, ValueError) as ex:
        raise ServiceValidationError(f"Invalid asset_spec: {ex}") from ex


def _parse_decision_policy(data: Any) -> Optional[DecisionPolicyConfig]:
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ServiceValidationError("decision_policy must be an object or null.")
    try:
        actions = tuple(RecommendationActionType(a) for a in data["enabled_actions"])
        return DecisionPolicyConfig(
            policy_id=data["policy_id"],
            policy_version=data["policy_version"],
            policy_provenance=data["policy_provenance"],
            enabled_actions=actions,
            min_persistence_seconds_for_engineering_review=data[
                "min_persistence_seconds_for_engineering_review"
            ],
            min_corroborating_signals_for_inspection=data[
                "min_corroborating_signals_for_inspection"
            ],
            min_corroborating_signals_for_maintenance_review=data[
                "min_corroborating_signals_for_maintenance_review"
            ],
            allow_maintenance_review=_require_strict_bool(data, "allow_maintenance_review", default=False),
            require_operational_context_for_maintenance_review=_require_strict_bool(
                data, "require_operational_context_for_maintenance_review", default=True
            ),
            include_suspect_in_monitoring=_require_strict_bool(
                data, "include_suspect_in_monitoring", default=False
            ),
            compact_lower_band_cap=_parse_optional_int(
                data.get("compact_lower_band_cap", 50),
                "decision_policy.compact_lower_band_cap",
                min_value=0,
                allow_none=False,
            ),  # type: ignore[arg-type]
            is_verified=_require_strict_bool(data, "is_verified", default=False),
            is_synthetic_preset=_require_strict_bool(data, "is_synthetic_preset", default=False),
        )
    except ServiceValidationError:
        raise
    except (KeyError, TypeError, ValueError) as ex:
        raise ServiceValidationError(f"Invalid decision_policy: {ex}") from ex


def _parse_operational_context(data: Any) -> Optional[OperationalContext]:
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ServiceValidationError("operational_context must be an object or null.")
    unknown = sorted(set(data.keys()) - _ALLOWED_OP_CTX_KEYS)
    if unknown:
        raise ServiceValidationError(
            f"Unsupported operational_context field(s): {', '.join(unknown)}."
        )
    last_insp = (
        _parse_strict_utc(data["last_inspection_utc"], "operational_context.last_inspection_utc")
        if data.get("last_inspection_utc") is not None
        else None
    )
    last_maint = (
        _parse_strict_utc(data["last_maintenance_utc"], "operational_context.last_maintenance_utc")
        if data.get("last_maintenance_utc") is not None
        else None
    )
    try:
        return OperationalContext(
            asset_criticality=data.get("asset_criticality"),
            criticality_source=data.get("criticality_source"),
            has_maintenance_history=_require_strict_bool(data, "has_maintenance_history", default=False),
            last_inspection_utc=last_insp,
            last_maintenance_utc=last_maint,
            open_work_order_refs=_parse_str_tuple(
                data.get("open_work_order_refs"), "operational_context.open_work_order_refs"
            ),
            operating_constraints=_parse_str_tuple(
                data.get("operating_constraints"), "operational_context.operating_constraints"
            ),
            customer_policy_reference=data.get("customer_policy_reference"),
            is_synthetic=_require_strict_bool(data, "is_synthetic", default=False),
        )
    except ValueError as ex:
        raise ServiceValidationError(f"Invalid operational_context: {ex}") from ex


class ScientificServiceHandler:
    """Validated inter-service execution boundary for the Python scientific engine."""

    def __init__(
        self,
        *,
        service_api_key: str,
        artifact_store: Optional[AuditArtifactStore] = None,
    ) -> None:
        if not isinstance(service_api_key, str) or len(service_api_key) < 16:
            raise ValueError("service_api_key must be a server-side secret of at least 16 characters.")
        self._service_api_key = service_api_key
        self._artifact_store = artifact_store

    def verify_api_key(self, supplied_key: Optional[str]) -> None:
        if not supplied_key or not hmac.compare_digest(supplied_key, self._service_api_key):
            raise ServiceAuthError("Unauthorized service request.")

    def handle_run_pipeline(
        self,
        *,
        headers: Dict[str, str],
        body: Dict[str, Any],
    ) -> Tuple[int, Dict[str, Any]]:
        try:
            # H-02B: HTTP header names are strictly case-insensitive
            norm_headers = {str(k).lower(): v for k, v in headers.items()} if isinstance(headers, dict) else {}
            self.verify_api_key(norm_headers.get("x-gridpulse-service-key"))

            if not isinstance(body, dict):
                raise ServiceValidationError("Request body must be a JSON object.")

            exec_ts = _parse_strict_utc(body.get("execution_timestamp"), "execution_timestamp")
            raw_telemetry = body.get("telemetry")
            if not isinstance(raw_telemetry, dict):
                raise ServiceValidationError("telemetry must be a JSON object.")

            tenant_id = body.get("tenant_id")
            if tenant_id is not None and (not isinstance(tenant_id, str) or not tenant_id.strip()):
                raise ServiceValidationError("tenant_id must be a non-empty string or null.")

            asset_spec = _parse_asset_spec(body.get("asset_spec"))

            # H-02A: Strict boolean validation (no string/int coercion)
            enable_decisions = _require_strict_bool(body, "enable_decision_support", default=False)
            enable_anomaly = _require_strict_bool(body, "enable_anomaly_detection", default=False)
            persist_artifact = _require_strict_bool(body, "persist_audit_artifact", default=False)
            include_records = _require_strict_bool(body, "include_records", default=True)

            decision_policy = _parse_decision_policy(body.get("decision_policy"))
            if enable_decisions and decision_policy is None:
                raise ServiceValidationError(
                    "decision_policy is required when enable_decision_support=true (Decision J3)."
                )

            op_ctx = _parse_operational_context(body.get("operational_context"))
            if op_ctx is not None and decision_policy is None:
                raise ServiceValidationError(
                    "operational_context requires decision_policy to be supplied (Decision J3)."
                )

            # H-02C: Strict pagination validation prior to execution
            page_size = _parse_optional_int(
                body.get("decision_page_size"), "decision_page_size", min_value=1, allow_none=True
            )
            page_index = _parse_optional_int(
                body.get("decision_page_index", 0), "decision_page_index", min_value=0, allow_none=False
            )

            # H-02E / Stage 6.2 / Stage 7B: Explicit anomaly scope — never silently drop M6 or imply full M1–M7
            anom_cfg: Optional[AnomalyDetectionConfig] = None
            anom_baseline: Optional[AnomalyBaselineSpec] = None
            anomaly_scope = "DISABLED"
            enabled_detectors: Tuple[str, ...] = ()
            if enable_anomaly:
                anom_cfg, anom_baseline, anomaly_scope, enabled_detectors = _parse_optional_anomaly_config(
                    body,
                    asset_spec=asset_spec,
                    raw_telemetry=raw_telemetry,
                )
            elif (
                ("anomaly_config" in body and body["anomaly_config"] is not None)
                or ("anomaly_baseline_spec" in body and body["anomaly_baseline_spec"] is not None)
            ):
                raise ServiceValidationError(
                    "anomaly_config and anomaly_baseline_spec must be omitted or null when "
                    "enable_anomaly_detection=false."
                )

            config = ScientificPipelineConfig(
                execution_timestamp=exec_ts,
                asset_spec=asset_spec,
                anomaly_config=anom_cfg,
                anomaly_baseline_spec=anom_baseline,
                decision_policy=decision_policy,
                decision_operational_context=op_ctx,
                decision_tenant_id=tenant_id if decision_policy is not None else None,
            )
            result = run_scientific_pipeline(raw_telemetry, config)

            artifact_ref: Optional[str] = None
            if persist_artifact:
                if self._artifact_store is None:
                    raise StorageConfigurationError("No AuditArtifactStore configured.")
                full_bytes = json.dumps(
                    result.to_dict(), sort_keys=True, separators=(",", ":"), allow_nan=False
                ).encode("utf-8")
                artifact_ref = self._artifact_store.store_audit_artifact(result.run_id, full_bytes)

            try:
                compact = result.to_compact_dict(
                    include_records=include_records,
                    decision_page_size=page_size,
                    decision_page_index=page_index or 0,
                    audit_artifact_ref=artifact_ref,
                )
            except (IndexError, ValueError) as ex:
                raise ServiceValidationError(f"Invalid pagination request: {ex}") from ex

            return 200, {
                "ok": True,
                "anomaly_scope": anomaly_scope,
                "enabled_detectors": list(enabled_detectors),
                "result": compact,
            }
        except ServiceAuthError:
            return 401, {
                "ok": False,
                "error_code": "UNAUTHORIZED",
                "message": "Invalid or missing service credentials.",
            }
        except ServiceValidationError as ex:
            return 400, {"ok": False, "error_code": "VALIDATION_ERROR", "message": str(ex)}
        except StorageConflictError as ex:
            return 409, {"ok": False, "error_code": "ARTIFACT_CONFLICT", "message": str(ex)}
        except StorageConfigurationError as ex:
            return 503, {"ok": False, "error_code": "STORAGE_NOT_CONFIGURED", "message": str(ex)}
        except StorageIntegrityError:
            return 502, {
                "ok": False,
                "error_code": "STORAGE_ERROR",
                "message": "Artifact persistence failed verification.",
            }
        except Exception:
            return 500, {
                "ok": False,
                "error_code": "INTERNAL_ERROR",
                "message": "Scientific execution failed safely.",
            }


def create_fastapi_app(
    service_api_key: str,
    artifact_store: Optional[AuditArtifactStore] = None,
) -> Any:
    """Optional FastAPI app factory; requires fastapi/uvicorn installed in runtime."""
    try:
        from fastapi import FastAPI, Request
        from fastapi.responses import JSONResponse
    except ImportError as ex:
        raise RuntimeError(
            "FastAPI is not installed in this Python environment. Install fastapi and uvicorn "
            "separately to serve the HTTP bridge."
        ) from ex

    app = FastAPI(title="GridPulse Scientific Engine Bridge", version="5.9.0")
    handler = ScientificServiceHandler(
        service_api_key=service_api_key,
        artifact_store=artifact_store,
    )

    @app.get("/health")
    def health() -> Dict[str, Any]:
        return {"ok": True, "service": "gridpulse-scientific", "version": "5.9.0"}

    @app.post("/v1/pipeline/run")
    async def run_pipeline_endpoint(request: Request) -> JSONResponse:
        try:
            body = await request.json()
        except Exception:
            return JSONResponse(
                status_code=400,
                content={
                    "ok": False,
                    "error_code": "VALIDATION_ERROR",
                    "message": "Malformed JSON request body.",
                },
            )
        status_code, payload = handler.handle_run_pipeline(
            headers=dict(request.headers),
            body=body,
        )
        return JSONResponse(status_code=status_code, content=payload)

    return app
