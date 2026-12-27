"""
GridPulse — Deterministic Synthetic Telemetry Generators (Stage 7C.1)
Produces fresh, isolated RawTelemetryBatch / dict payloads using explicit
UTC timestamps, units, sensor IDs, and optional explicit PRNG seeds.
Never consults wall-clock time or global random state.
"""

from datetime import datetime, timedelta, timezone
import math
import random
from typing import Dict, List, Optional, Tuple

from scientific.contracts.asset import OperationalLimits, TransformerAssetSpec
from scientific.contracts.enums import (
    AgingStandardPreference,
    CoolingType,
    InsulationClass,
    InsulationSystemType,
    ParameterSourceClass,
    ThermalModelStandard,
    WindingMaterial,
)
from scientific.ingestion.contracts import (
    RawTelemetryBatch,
    RawTelemetryReading,
    RawTelemetryRecord,
)
from scientific.pipeline.contracts import ThermalPipelineConfig
from scientific.thermal.contracts import ProvenancedParameter, ThermalModelParameters

DEFAULT_EXECUTION_TS = datetime(2026, 7, 15, 0, 0, 0, tzinfo=timezone.utc)
DEFAULT_START_TS = datetime(2026, 7, 1, 0, 0, 0, tzinfo=timezone.utc)

STANDARD_UNITS: Dict[str, str] = {
    "voltage_a": "V",
    "voltage_b": "V",
    "voltage_c": "V",
    "current_a": "A",
    "current_b": "A",
    "current_c": "A",
    "active_power": "kW",
    "reactive_power": "kVAR",
    "apparent_power": "kVA",
    "power_factor": "ratio",
    "frequency": "Hz",
    "ambient_temp": "C",
    "top_oil_temp": "C",
}

STANDARD_SENSOR_IDS: Dict[str, str] = {
    "voltage_a": "SYN-MTR-VA-01",
    "voltage_b": "SYN-MTR-VB-01",
    "voltage_c": "SYN-MTR-VC-01",
    "current_a": "SYN-CT-IA-01",
    "current_b": "SYN-CT-IB-01",
    "current_c": "SYN-CT-IC-01",
    "active_power": "SYN-MTR-P-01",
    "reactive_power": "SYN-MTR-Q-01",
    "apparent_power": "SYN-MTR-S-01",
    "power_factor": "SYN-MTR-PF-01",
    "frequency": "SYN-MTR-F-01",
    "ambient_temp": "SYN-RTD-AMB-01",
    "top_oil_temp": "SYN-RTD-OIL-01",
}


def make_synthetic_asset_spec(
    asset_id: str,
    *,
    rated_power_kva: float = 500.0,
    max_continuous_loading_pu: float = 1.0,
    emergency_loading_pu: float = 1.3,
) -> TransformerAssetSpec:
    """Builds a fresh TransformerAssetSpec explicitly labeled as synthetic."""
    return TransformerAssetSpec(
        asset_id=asset_id,
        rated_power_kva=rated_power_kva,
        primary_voltage_v=11000.0,
        secondary_voltage_v=415.0,
        rated_frequency_hz=50.0,
        phases=3,
        cooling_type=CoolingType.ONAN,
        winding_material=WindingMaterial.COPPER,
        insulation_class=InsulationClass.CLASS_A_105,
        operational_limits=OperationalLimits(
            max_continuous_loading_pu=max_continuous_loading_pu,
            emergency_loading_pu=emergency_loading_pu,
        ),
    )


def make_synthetic_thermal_config(
    asset_id: str,
    *,
    continuity_tolerance_seconds: float = 1800.0,
    top_oil_temp_by_ts: Optional[Dict[datetime, Optional[float]]] = None,
    hot_spot_temp_by_ts: Optional[Dict[datetime, Optional[float]]] = None,
    is_verified: bool = True,
    source_class: ParameterSourceClass = ParameterSourceClass.FACTORY_TEST,
) -> ThermalPipelineConfig:
    """
    Builds an explicit synthetic IEEE thermal configuration for test fixtures.
    NOTE: When is_verified=True and source_class=FACTORY_TEST are used in synthetic
    scenarios, reference_document explicitly states SYNTHETIC_STAGE7C_FIXTURE_NOT_REAL_FAT
    so synthetic test parameters are NEVER misrepresented as real factory test data.
    """
    def _p(name: str, val: float, unit: str) -> ProvenancedParameter:
        return ProvenancedParameter(
            parameter_name=name,
            value=val,
            unit=unit,
            source_class=source_class,
            reference_document="SYNTHETIC_STAGE7C_FIXTURE_NOT_REAL_FAT",
            is_verified=is_verified,
            applicable_asset_id=asset_id,
        )

    params = ThermalModelParameters(
        rated_top_oil_rise_k=_p("rated_top_oil_rise_k", 55.0, "K"),
        rated_hot_spot_rise_k=_p("rated_hot_spot_rise_k", 25.0, "K"),
        loss_ratio_r=_p("loss_ratio_r", 5.0, "ratio"),
        oil_exponent_x=_p("oil_exponent_x", 0.8, "ratio"),
        winding_exponent_y=_p("winding_exponent_y", 0.8, "ratio"),
        time_constant_oil_hours=_p("time_constant_oil_hours", 3.0, "hours"),
        time_constant_winding_hours=_p("time_constant_winding_hours", 0.1, "hours"),
        reference_life_hours=_p("reference_life_hours", 180000.0, "hours"),
    )
    return ThermalPipelineConfig(
        insulation_system=InsulationSystemType.THERMALLY_UPGRADED_PAPER,
        thermal_model_standard=ThermalModelStandard.IEEE,
        aging_standard=AgingStandardPreference.IEEE,
        thermal_parameters=params,
        continuity_tolerance_seconds=continuity_tolerance_seconds,
        top_oil_temp_by_ts=top_oil_temp_by_ts,
        hot_spot_temp_by_ts=hot_spot_temp_by_ts,
    )


def make_three_phase_readings(
    *,
    ts: datetime,
    v_a: Optional[float] = 230.0,
    v_b: Optional[float] = 230.0,
    v_c: Optional[float] = 230.0,
    i_a: Optional[float] = 360.0,
    i_b: Optional[float] = 360.0,
    i_c: Optional[float] = 360.0,
    pf: float = 0.95,
    frequency: Optional[float] = 50.0,
    ambient_temp: Optional[float] = 30.0,
    top_oil_temp: Optional[float] = None,
    apparent_power_override_kva: Optional[float] = None,
    include_power: bool = True,
    include_ambient: bool = True,
    include_sensor_ids: bool = True,
    status_flags: Optional[Dict[str, str]] = None,
) -> List[RawTelemetryReading]:
    """
    Constructs a consistent set of phase, power, frequency, and thermal readings.
    Missing values are omitted rather than fabricated.
    """
    flags = status_flags or {}

    def _sid(ch: str) -> Optional[str]:
        return STANDARD_SENSOR_IDS[ch] if include_sensor_ids else None

    readings: List[RawTelemetryReading] = []
    for ch, val in (
        ("voltage_a", v_a),
        ("voltage_b", v_b),
        ("voltage_c", v_c),
        ("current_a", i_a),
        ("current_b", i_b),
        ("current_c", i_c),
    ):
        if val is not None:
            readings.append(
                RawTelemetryReading(
                    channel_tag=ch,
                    raw_value=round(val, 4),
                    source_unit=STANDARD_UNITS[ch],
                    timestamp=ts,
                    sensor_id=_sid(ch),
                    raw_status_flag=flags.get(ch),
                )
            )

    if include_power and all(x is not None for x in (v_a, v_b, v_c, i_a, i_b, i_c)):
        s_calc = (
            float(v_a) * float(i_a) + float(v_b) * float(i_b) + float(v_c) * float(i_c)
        ) / 1000.0
        p_kw = s_calc * pf
        q_kvar = math.sqrt(max(0.0, s_calc * s_calc - p_kw * p_kw))
        s_out = apparent_power_override_kva if apparent_power_override_kva is not None else s_calc
        readings.append(
            RawTelemetryReading(
                channel_tag="active_power",
                raw_value=round(p_kw, 4),
                source_unit="kW",
                timestamp=ts,
                sensor_id=_sid("active_power"),
                raw_status_flag=flags.get("active_power"),
            )
        )
        readings.append(
            RawTelemetryReading(
                channel_tag="reactive_power",
                raw_value=round(q_kvar, 4),
                source_unit="kVAR",
                timestamp=ts,
                sensor_id=_sid("reactive_power"),
                raw_status_flag=flags.get("reactive_power"),
            )
        )
        readings.append(
            RawTelemetryReading(
                channel_tag="apparent_power",
                raw_value=round(s_out, 4),
                source_unit="kVA",
                timestamp=ts,
                sensor_id=_sid("apparent_power"),
                raw_status_flag=flags.get("apparent_power"),
            )
        )
        readings.append(
            RawTelemetryReading(
                channel_tag="power_factor",
                raw_value=round(pf, 4),
                source_unit="ratio",
                timestamp=ts,
                sensor_id=_sid("power_factor"),
                raw_status_flag=flags.get("power_factor"),
            )
        )

    if frequency is not None:
        readings.append(
            RawTelemetryReading(
                channel_tag="frequency",
                raw_value=round(frequency, 4),
                source_unit="Hz",
                timestamp=ts,
                sensor_id=_sid("frequency"),
                raw_status_flag=flags.get("frequency"),
            )
        )

    if include_ambient and ambient_temp is not None:
        readings.append(
            RawTelemetryReading(
                channel_tag="ambient_temp",
                raw_value=round(ambient_temp, 4),
                source_unit="C",
                timestamp=ts,
                sensor_id=_sid("ambient_temp"),
                raw_status_flag=flags.get("ambient_temp"),
            )
        )

    if top_oil_temp is not None:
        readings.append(
            RawTelemetryReading(
                channel_tag="top_oil_temp",
                raw_value=round(top_oil_temp, 4),
                source_unit="C",
                timestamp=ts,
                sensor_id=_sid("top_oil_temp"),
                raw_status_flag=flags.get("top_oil_temp"),
            )
        )

    return readings


def build_regular_batch(
    *,
    asset_id: str,
    sample_count: int,
    interval_seconds: float = 300.0,
    start_ts: datetime = DEFAULT_START_TS,
    current_profile: Optional[List[float]] = None,
    voltage_profile: Optional[List[float]] = None,
    phase_i_multipliers: Tuple[float, float, float] = (1.0, 1.0, 1.0),
    phase_v_multipliers: Tuple[float, float, float] = (1.0, 1.0, 1.0),
    ambient_profile: Optional[List[float]] = None,
    top_oil_profile: Optional[List[float]] = None,
    seed: Optional[int] = None,
    voltage_jitter_v: float = 0.0,
    include_ambient: bool = True,
    include_power: bool = True,
    include_sensor_ids: bool = True,
    status_flags_by_index: Optional[Dict[int, Dict[str, str]]] = None,
    apparent_power_overrides: Optional[Dict[int, float]] = None,
    source_format: str = "JSON",
) -> RawTelemetryBatch:
    """
    Generates a fresh, deterministic RawTelemetryBatch.
    If voltage_jitter_v > 0, an explicit integer `seed` is required.
    """
    if voltage_jitter_v > 0.0 and seed is None:
        raise ValueError("An explicit integer seed is required when voltage_jitter_v > 0.")
    rng = random.Random(seed) if seed is not None else None
    flags_map = status_flags_by_index or {}
    s_overrides = apparent_power_overrides or {}

    records: List[RawTelemetryRecord] = []
    for i in range(sample_count):
        ts = start_ts + timedelta(seconds=interval_seconds * i)
        i_base = current_profile[i] if current_profile is not None else 360.0
        v_base = voltage_profile[i] if voltage_profile is not None else 230.0
        jitter = rng.uniform(-voltage_jitter_v, voltage_jitter_v) if (rng is not None and voltage_jitter_v > 0.0) else 0.0
        v_c_base = v_base + jitter
        amb = ambient_profile[i] if ambient_profile is not None else 30.0
        oil = top_oil_profile[i] if top_oil_profile is not None else None

        readings = make_three_phase_readings(
            ts=ts,
            v_a=v_c_base * phase_v_multipliers[0],
            v_b=v_c_base * phase_v_multipliers[1],
            v_c=v_c_base * phase_v_multipliers[2],
            i_a=i_base * phase_i_multipliers[0],
            i_b=i_base * phase_i_multipliers[1],
            i_c=i_base * phase_i_multipliers[2],
            ambient_temp=amb,
            top_oil_temp=oil,
            apparent_power_override_kva=s_overrides.get(i),
            include_power=include_power,
            include_ambient=include_ambient,
            include_sensor_ids=include_sensor_ids,
            status_flags=flags_map.get(i),
        )
        records.append(
            RawTelemetryRecord(
                asset_id=asset_id,
                timestamp=ts,
                readings=readings,
                metadata={"synthetic": True, "sample_index": i},
            )
        )

    return RawTelemetryBatch(
        asset_id=asset_id,
        nominal_interval_seconds=float(interval_seconds),
        records=records,
        source_format=source_format,
    )


def batch_to_csv_text(batch: RawTelemetryBatch) -> Tuple[str, Dict[str, str], Dict[str, str]]:
    """
    Deterministically serializes a RawTelemetryBatch (with uniform channels)
    to CSV text alongside explicit (measurement_columns, unit_map) for Stage 7B
    CSV adapter round-trip checks.
    """
    channels: List[str] = []
    unit_map: Dict[str, str] = {}
    for rec in batch.records:
        for r in rec.readings:
            if r.channel_tag not in unit_map:
                channels.append(r.channel_tag)
                unit_map[r.channel_tag] = r.source_unit
    header = ["asset_id", "timestamp"] + channels
    lines = [",".join(header)]
    for rec in batch.records:
        by_ch = {r.channel_tag: r for r in rec.readings}
        row = [rec.asset_id, rec.timestamp.isoformat()]
        for ch in channels:
            reading = by_ch.get(ch)
            row.append("" if (reading is None or reading.raw_value is None) else str(reading.raw_value))
        lines.append(",".join(row))
    meas_cols = {ch: ch for ch in channels}
    return "\n".join(lines) + "\n", meas_cols, unit_map
