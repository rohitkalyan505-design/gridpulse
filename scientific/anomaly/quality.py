"""
GridPulse — Shared Anomaly Quality, Evidence & Extraction Helpers
Provides deterministic quality gating, conservative evidence propagation
(never upgrades evidence or quality), strict UTC timestamp resolution,
channel extraction, and canonical dimensionless score Measurement construction.
"""

from datetime import datetime
from typing import TYPE_CHECKING, Dict, List, Optional, Tuple

from scientific.contracts.enums import (
    EvidenceClassification,
    MeasurementQuality,
)
from scientific.contracts.measurement import (
    Measurement,
    _validate_strict_utc_timestamp,
    is_finite_real,
)
from scientific.contracts.results import (
    ElectricalFeaturesResult,
    PhaseImbalanceResult,
    ThermalStateResult,
    TransformerLoadingResult,
)

if TYPE_CHECKING:
    from scientific.pipeline.contracts import ScientificPipelineResult

# Conservative quality rank (higher = less trustworthy)
QUALITY_RANK: Dict[MeasurementQuality, int] = {
    MeasurementQuality.GOOD: 0,
    MeasurementQuality.SUSPECT: 1,
    MeasurementQuality.MISSING: 2,
    MeasurementQuality.CALIBRATION_EXPIRED: 3,
    MeasurementQuality.OUT_OF_RANGE: 4,
    MeasurementQuality.BAD: 5,
}

# Conservative evidence rank (higher = weaker / less direct)
EVIDENCE_RANK: Dict[EvidenceClassification, int] = {
    EvidenceClassification.MEASURED: 0,
    EvidenceClassification.CALCULATED: 1,
    EvidenceClassification.MODELED: 2,
    EvidenceClassification.INFERRED: 3,
    EvidenceClassification.UNKNOWN: 4,
}

# Qualities strictly excluded from behavioral/excursion/residual/statistical detectors
UNUSABLE_QUALITIES = frozenset({
    MeasurementQuality.BAD,
    MeasurementQuality.OUT_OF_RANGE,
    MeasurementQuality.MISSING,
    MeasurementQuality.CALIBRATION_EXPIRED,
})


def worst_quality(qualities: List[MeasurementQuality]) -> MeasurementQuality:
    """Returns the most conservative (least trustworthy) quality classification."""
    if not qualities:
        return MeasurementQuality.GOOD
    return max(qualities, key=lambda q: QUALITY_RANK.get(q, 5))


def worst_evidence(evidences: List[EvidenceClassification]) -> EvidenceClassification:
    """Returns the weakest (most conservative) evidence classification."""
    if not evidences:
        return EvidenceClassification.UNKNOWN
    return max(evidences, key=lambda e: EVIDENCE_RANK.get(e, 4))


def derive_event_evidence(
    evidences: List[EvidenceClassification],
    *,
    is_statistical: bool = False,
) -> EvidenceClassification:
    """
    Conservative evidence lattice for derived anomaly events (never upgrades):
    - Any UNKNOWN -> UNKNOWN
    - Any INFERRED -> INFERRED
    - If statistical (M6/M7/residual stats) -> INFERRED
    - Any MODELED -> MODELED
    - Otherwise (MEASURED / CALCULATED) -> CALCULATED (derived events are never MEASURED)
    """
    if not evidences:
        return EvidenceClassification.UNKNOWN
    if any(e == EvidenceClassification.UNKNOWN for e in evidences):
        return EvidenceClassification.UNKNOWN
    if any(e == EvidenceClassification.INFERRED for e in evidences):
        return EvidenceClassification.INFERRED
    if is_statistical:
        return EvidenceClassification.INFERRED
    if any(e == EvidenceClassification.MODELED for e in evidences):
        return EvidenceClassification.MODELED
    return EvidenceClassification.CALCULATED


def is_usable_for_monitoring(
    meas: Optional[Measurement[float]],
    *,
    include_suspect: bool = False,
) -> bool:
    """
    True iff measurement carries a finite numeric non-bool value, non-UNKNOWN
    evidence, strict UTC timestamp, and eligible quality.
    """
    if meas is None or meas.value is None:
        return False
    if not is_finite_real(meas.value):
        return False
    if meas.evidence == EvidenceClassification.UNKNOWN:
        return False
    if meas.quality in UNUSABLE_QUALITIES:
        return False
    if meas.quality == MeasurementQuality.SUSPECT and not include_suspect:
        return False
    try:
        _validate_strict_utc_timestamp(meas.timestamp, "measurement.timestamp")
    except ValueError:
        return False
    return True


def is_usable_for_baseline_or_drift(meas: Optional[Measurement[float]]) -> bool:
    """Strict GOOD-only gate for baselines and M7 temporal drift (SUSPECT always excluded)."""
    return is_usable_for_monitoring(meas, include_suspect=False)


def build_ratio_score(
    value: float,
    score_method: str,
    timestamp: datetime,
    evidence: EvidenceClassification,
    quality: MeasurementQuality,
    extra_metadata: Optional[Dict[str, object]] = None,
) -> Optional[Measurement[float]]:
    """
    Builds a canonical dimensionless score Measurement (unit='ratio') carrying
    mandatory score_method metadata. Returns None if value is non-finite.
    """
    if not is_finite_real(value):
        return None
    meta: Dict[str, object] = {"score_method": score_method}
    if extra_metadata:
        meta.update(extra_metadata)
    return Measurement(
        value=float(value),
        unit="ratio",
        evidence=evidence,
        quality=quality,
        timestamp=timestamp,
        metadata=meta,
    )


def resolve_max_gap_seconds(
    configured_max_gap: Optional[float],
    gap_multiplier: float,
    nominal_interval_seconds: Optional[float],
) -> Optional[float]:
    """
    Resolves continuity gap limit strictly from explicit configuration or
    legitimately supplied nominal_interval_seconds * gap_multiplier.
    Returns None when neither is available (never fabricates a cadence).
    """
    if configured_max_gap is not None:
        return float(configured_max_gap)
    if nominal_interval_seconds is not None and is_finite_real(nominal_interval_seconds) and nominal_interval_seconds > 0:
        return float(nominal_interval_seconds) * float(gap_multiplier)
    return None


def extract_record_timestamp(
    ef: Optional[ElectricalFeaturesResult],
    rl: Optional[TransformerLoadingResult],
    pi: Optional[PhaseImbalanceResult],
    th: Optional[ThermalStateResult],
    override_ts: Optional[datetime] = None,
) -> Optional[datetime]:
    """Extracts an authoritative strict-UTC record timestamp without fabricating one."""
    candidates: List[Optional[datetime]] = [override_ts]
    if rl is not None and rl.loading_ratio_pu is not None:
        candidates.append(rl.loading_ratio_pu.timestamp)
    if th is not None:
        candidates.append(th.timestamp)
    if pi is not None:
        candidates.append(pi.timestamp)
    if ef is not None:
        for m in (
            ef.active_power_kw,
            ef.reactive_power_kvar,
            ef.apparent_power_kva,
            ef.v_a_rms,
            ef.v_b_rms,
            ef.v_c_rms,
            ef.i_a_rms,
            ef.i_b_rms,
            ef.i_c_rms,
            ef.frequency_hz,
        ):
            if m is not None:
                candidates.append(m.timestamp)
    for ts in candidates:
        if ts is None:
            continue
        try:
            _validate_strict_utc_timestamp(ts, "record.timestamp")
            return ts
        except ValueError:
            continue
    return None


def extract_channel_series(
    pipeline_result: "ScientificPipelineResult",  # type: ignore[name-defined]
    channel_name: str,
    record_timestamps: Optional[Tuple[datetime, ...]] = None,
) -> List[Tuple[Optional[datetime], Optional[Measurement[float]]]]:
    """
    Extracts an aligned (timestamp, Measurement) sequence for a named canonical
    channel directly from full pipeline outputs (zero duplicated calculations).
    Returns empty list for unsupported channel names.
    """
    ef_list = pipeline_result.electrical_features
    rl_list = pipeline_result.record_loadings
    pi_list = pipeline_result.phase_imbalances
    th_list = pipeline_result.thermal_states

    n = max(len(ef_list), len(rl_list), len(pi_list), len(th_list))
    if n == 0:
        return []

    out: List[Tuple[Optional[datetime], Optional[Measurement[float]]]] = []
    for idx in range(n):
        ef = ef_list[idx] if idx < len(ef_list) else None
        rl = rl_list[idx] if idx < len(rl_list) else None
        pi = pi_list[idx] if idx < len(pi_list) else None
        th = th_list[idx] if idx < len(th_list) else None
        ov_ts = record_timestamps[idx] if (record_timestamps is not None and idx < len(record_timestamps)) else None
        rec_ts = extract_record_timestamp(ef, rl, pi, th, ov_ts)

        meas: Optional[Measurement[float]] = None
        if channel_name == "loading_ratio_pu" and rl is not None:
            meas = rl.loading_ratio_pu
        elif channel_name == "loading_percent" and rl is not None:
            meas = rl.loading_percent
        elif ef is not None and channel_name in {
            "v_a_rms", "v_b_rms", "v_c_rms", "v_avg_rms",
            "i_a_rms", "i_b_rms", "i_c_rms", "i_avg_rms",
            "active_power_kw", "reactive_power_kvar", "apparent_power_kva",
            "power_factor", "frequency_hz",
        }:
            meas = getattr(ef, channel_name, None)
        elif pi is not None and channel_name == "vuf":
            meas = pi.voltage_unbalance_factor_vuf
        elif pi is not None and channel_name == "pvur":
            meas = pi.phase_voltage_unbalance_rate_pvur
            if meas is None and pi.voltage_magnitude_imbalance is not None:
                meas = pi.voltage_magnitude_imbalance.max_deviation_percent
        elif pi is not None and channel_name == "cuf":
            meas = pi.current_unbalance_factor_cuf
        elif pi is not None and channel_name == "cmur":
            if pi.current_magnitude_imbalance is not None:
                meas = pi.current_magnitude_imbalance.max_deviation_percent
        elif pi is not None and channel_name == "neutral_current_a":
            meas = pi.neutral_current_a
        elif th is not None and channel_name in {
            "ambient_temp_c",
            "top_oil_temp_c",
            "hot_spot_temp_c",
            "top_oil_rise_k",
            "hot_spot_rise_k",
            "aging_acceleration_factor_faa",
            "relative_ageing_rate_v",
        }:
            meas = getattr(th, channel_name, None)
        elif th is not None and channel_name == "top_oil_residual_k":
            if (
                is_usable_for_monitoring(th.top_oil_temp_c, include_suspect=True)
                and is_usable_for_monitoring(th.modeled_top_oil_temp_c, include_suspect=True)
                and th.top_oil_temp_c.evidence == EvidenceClassification.MEASURED
                and th.top_oil_temp_c.timestamp == th.modeled_top_oil_temp_c.timestamp
                and not th.is_thermal_quarantined
                and not th.is_continuity_break
            ):
                diff = th.top_oil_temp_c.value - th.modeled_top_oil_temp_c.value
                if is_finite_real(diff):
                    meas = Measurement(
                        value=float(diff),
                        unit="K",
                        evidence=derive_event_evidence(
                            [th.top_oil_temp_c.evidence, th.modeled_top_oil_temp_c.evidence]
                        ),
                        quality=worst_quality(
                            [th.top_oil_temp_c.quality, th.modeled_top_oil_temp_c.quality]
                        ),
                        timestamp=th.top_oil_temp_c.timestamp,
                    )
        elif th is not None and channel_name == "hot_spot_residual_k":
            if (
                is_usable_for_monitoring(th.hot_spot_temp_c, include_suspect=True)
                and is_usable_for_monitoring(th.modeled_hot_spot_temp_c, include_suspect=True)
                and th.hot_spot_temp_c.evidence == EvidenceClassification.MEASURED
                and th.hot_spot_temp_c.timestamp == th.modeled_hot_spot_temp_c.timestamp
                and not th.is_thermal_quarantined
                and not th.is_continuity_break
            ):
                diff = th.hot_spot_temp_c.value - th.modeled_hot_spot_temp_c.value
                if is_finite_real(diff):
                    meas = Measurement(
                        value=float(diff),
                        unit="K",
                        evidence=derive_event_evidence(
                            [th.hot_spot_temp_c.evidence, th.modeled_hot_spot_temp_c.evidence]
                        ),
                        quality=worst_quality(
                            [th.hot_spot_temp_c.quality, th.modeled_hot_spot_temp_c.quality]
                        ),
                        timestamp=th.hot_spot_temp_c.timestamp,
                    )
        else:
            meas = None

        ts = meas.timestamp if meas is not None else rec_ts
        out.append((ts, meas))

    return out
