/**
 * GridPulse — Provider-Independent Product Catalog & Workflow Helpers (Stage 7F)
 *
 * Centralizes terminology, honesty-preserving labels, M1–M7 detector references,
 * J1–J5 decision-policy metadata, and Stage 7B offline CSV intake specifications.
 *
 * Strictly zero electrical calculations, zero LLM calls, zero provider coupling.
 */

export type EvidenceClass = 'MEASURED' | 'CALCULATED' | 'MODELED' | 'INFERRED' | 'UNKNOWN';
export type PriorityBand = 'INFO' | 'LOW' | 'MEDIUM' | 'HIGH' | 'URGENT';

export interface EvidenceDefinition {
  code: EvidenceClass;
  label: string;
  meaning: string;
  example: string;
}

export const EVIDENCE_DEFINITIONS: readonly EvidenceDefinition[] = [
  {
    code: 'MEASURED',
    label: 'Measured',
    meaning: 'Direct sensor or meter observation captured from telemetry with recorded unit and UTC timestamp.',
    example: 'RMS phase voltage (V), line current (A), measured RTD top-oil temperature (°C).',
  },
  {
    code: 'CALCULATED',
    label: 'Calculated',
    meaning: 'Deterministic arithmetic derived purely from validated measurements and nameplate ratings.',
    example: 'Loading ratio (S / S_rated), power factor fallback, PVUR/CMUR, VUF/CUF.',
  },
  {
    code: 'MODELED',
    label: 'Modeled',
    meaning: 'Output of an explicit physics or thermal differential model using stated asset parameters.',
    example: 'IEEE C57.91 / IEC 60076-7 modeled top-oil and hot-spot temperature estimates.',
  },
  {
    code: 'INFERRED',
    label: 'Inferred',
    meaning: 'Statistical or rule-based screening signal derived from upstream series or baselines.',
    example: 'M1–M7 anomaly events, MAD z-score deviations, Theil–Sen / Mann–Kendall drift flags.',
  },
  {
    code: 'UNKNOWN',
    label: 'Unknown',
    meaning: 'Required input, parameter provenance, or evaluation outcome is missing or unverified.',
    example: 'Missing rated power, absent factory thermal parameters, or unevaluated detector.',
  },
];

export interface PriorityDefinition {
  band: PriorityBand;
  meaning: string;
  impliesConfirmedFault: false;
}

export const PRIORITY_BAND_DEFINITIONS: readonly PriorityDefinition[] = [
  { band: 'INFO', meaning: 'Informational context or baseline record; no immediate escalation indicated.', impliesConfirmedFault: false },
  { band: 'LOW', meaning: 'Minor observation or isolated suspect signal; track during routine monitoring.', impliesConfirmedFault: false },
  { band: 'MEDIUM', meaning: 'Notable quality issue, drift, or recurring condition warranting scheduled review.', impliesConfirmedFault: false },
  { band: 'HIGH', meaning: 'Elevated multi-signal or sustained engineering finding requiring prompt human review.', impliesConfirmedFault: false },
  { band: 'URGENT', meaning: 'Highest advisory review band under explicit policy; still requires qualified engineer verification.', impliesConfirmedFault: false },
];

export interface AnomalyDetectorReference {
  detectorId: string;
  family: string;
  method: string;
  primaryEvidence: EvidenceClass;
  requiresExplicitConfig: string;
  unevaluatedNote: string;
  verificationGuidance: string;
}

export const ANOMALY_DETECTOR_CATALOG: readonly AnomalyDetectorReference[] = [
  {
    detectorId: 'M1_EXCURSION',
    family: 'Threshold Excursions',
    method: 'Deterministic configured limit / duration screening on validated series.',
    primaryEvidence: 'CALCULATED',
    requiresExplicitConfig: 'Caller-supplied excursion thresholds and duration rules.',
    unevaluatedNote: 'SKIPPED or PARTIAL status does not mean no excursion occurred.',
    verificationGuidance: 'Verify raw magnitude, UTC window, and nameplate rating before escalating.',
  },
  {
    detectorId: 'M2_RATE_OF_CHANGE',
    family: 'Rate of Change',
    method: 'Step-change derivative screening across consecutive UTC-ordered samples.',
    primaryEvidence: 'CALCULATED',
    requiresExplicitConfig: 'Explicit per-channel rate thresholds.',
    unevaluatedNote: 'Gaps, duplicate timestamps, or single samples prevent rate evaluation.',
    verificationGuidance: 'Check for step load transfers, switching logs, or sensor dropouts.',
  },
  {
    detectorId: 'M3_CONSISTENCY',
    family: 'Cross-Channel Consistency',
    method: 'Physics consistency check comparing apparent, active, reactive power and RMS quantities.',
    primaryEvidence: 'CALCULATED',
    requiresExplicitConfig: 'Explicit consistency tolerances and required channel presence.',
    unevaluatedNote: 'Missing channels prevent consistency verification without implying agreement.',
    verificationGuidance: 'Inspect CT/VT ratios, phase ordering, and potential unmetered harmonics.',
  },
  {
    detectorId: 'M4_THERMAL_RESIDUAL',
    family: 'Thermal Residual',
    method: 'Compares MEASURED RTD temperatures against MODELED IEEE/IEC thermal estimates.',
    primaryEvidence: 'MODELED',
    requiresExplicitConfig: 'Asset-verified thermal parameters and measured ambient/oil channels.',
    unevaluatedNote: 'Unverified parameters quarantine thermal modeling rather than claiming normality.',
    verificationGuidance: 'Verify cooling fan/radiator state, ambient sensor placement, and oil sampling.',
  },
  {
    detectorId: 'M5_TELEMETRY_INTEGRITY',
    family: 'Telemetry Integrity',
    method: 'Checks missingness, duplicates, flatlines, calibration metadata, and quality flags.',
    primaryEvidence: 'INFERRED',
    requiresExplicitConfig: 'Default or explicit integrity thresholds.',
    unevaluatedNote: 'Absence of integrity events requires confirming records were actually ingested.',
    verificationGuidance: 'Audit logger clock sync (UTC), comms reliability, and sensor calibration dates.',
  },
  {
    detectorId: 'M6_BASELINE_MAD',
    family: 'Statistical Baseline (MAD)',
    method: 'Robust median / MAD z-score deviation against an explicit AnomalyBaselineSpec.',
    primaryEvidence: 'INFERRED',
    requiresExplicitConfig: 'Verified AnomalyBaselineSpec, m6_config thresholds, and min_baseline_samples.',
    unevaluatedNote: 'Missing or unverified baseline is reported as unevaluated — never as a healthy baseline.',
    verificationGuidance: 'Confirm baseline operating regime matches seasonal and load conditions.',
  },
  {
    detectorId: 'M7_DRIFT',
    family: 'Trend & Drift Screening',
    method: 'Theil–Sen slope, Mann–Kendall trend, and optional Page–Hinkley change detection.',
    primaryEvidence: 'INFERRED',
    requiresExplicitConfig: 'Explicit drift detector config and sufficient unique UTC GOOD samples.',
    unevaluatedNote: 'Duplicate UTC timestamps skip trend tests (PARTIAL, drift_detected=False).',
    verificationGuidance: 'Review long-window seasonal load growth versus incipient asset degradation.',
  },
];

export interface DecisionActionDefinition {
  actionType: string;
  triggerSummary: string;
  requiresCorroboration: boolean;
}

export const DECISION_ACTION_DEFINITIONS: readonly DecisionActionDefinition[] = [
  { actionType: 'DATA_QUALITY_INVESTIGATION', triggerSummary: 'M5 integrity issues, expired calibration, missing/bad telemetry, or sidecar mismatch.', requiresCorroboration: false },
  { actionType: 'MEASUREMENT_VERIFICATION', triggerSummary: 'M3 cross-channel consistency deviations (considering unmetered harmonics).', requiresCorroboration: false },
  { actionType: 'INCREASED_MONITORING', triggerSummary: 'Isolated/brief excursions, SUSPECT-only evidence, or emerging drift below review escalation.', requiresCorroboration: false },
  { actionType: 'ENGINEERING_REVIEW', triggerSummary: 'Persistent excursions, thermal residuals (MEASURED vs MODELED), sustained drift, or imbalance.', requiresCorroboration: false },
  { actionType: 'SITE_INSPECTION_RECOMMENDED', triggerSummary: 'Corroborated multi-signal physical observations under explicit customer policy.', requiresCorroboration: true },
  { actionType: 'MAINTENANCE_REVIEW', triggerSummary: 'Corroborated findings + explicit policy (allow_maintenance_review=True) + operational context.', requiresCorroboration: true },
  { actionType: 'INSUFFICIENT_EVIDENCE', triggerSummary: 'Missing required inputs, skipped/failed upstream stages, or unassessed conditions.', requiresCorroboration: false },
];

export interface CsvUnitRule {
  measurementType: string;
  allowedUnits: readonly string[];
}

/**
 * Case-sensitive unit sets matching scientific/validation/rules.py ALLOWED_UNITS_BY_TYPE.
 */
export const CSV_ALLOWED_UNIT_RULES: readonly CsvUnitRule[] = [
  { measurementType: 'Voltage (V_A/B/C, V_AB/BC/CA, V_AVG)', allowedUnits: ['V', 'kV'] },
  { measurementType: 'Current (I_A/B/C, I_AVG)', allowedUnits: ['A', 'mA', 'kA'] },
  { measurementType: 'Active Power (P)', allowedUnits: ['W', 'kW', 'MW'] },
  { measurementType: 'Reactive Power (Q)', allowedUnits: ['VAR', 'kVAR', 'MVAR'] },
  { measurementType: 'Apparent Power (S)', allowedUnits: ['VA', 'kVA', 'MVA'] },
  { measurementType: 'Power Factor (PF)', allowedUnits: ['ratio', 'pu', 'percent', '%'] },
  { measurementType: 'Frequency (f)', allowedUnits: ['Hz'] },
  { measurementType: 'Ambient Temperature (T_amb)', allowedUnits: ['degC', 'C', '°C'] },
];

export const CSV_INGESTION_LIMITS = {
  maxInputBytes: 10 * 1024 * 1024,
  maxJsonEnvelopeBytes: 12 * 1024 * 1024,
  maxRows: 50_000,
  maxFieldBytes: 4_096,
  supportedParserFieldCharLimit: 131_072,
  defaultEncoding: 'utf-8',
  defaultDelimiter: ',',
  uploadEndpointAvailable: false,
} as const;

/**
 * Exact canonical channel-tag -> case-sensitive allowed units map,
 * mirroring scientific/validation/rules.py CHANNEL_TAG_ALIASES & ALLOWED_UNITS_BY_TYPE.
 */
const VOLTAGE_UNITS: readonly string[] = ['V', 'kV'];
const CURRENT_UNITS: readonly string[] = ['A', 'mA', 'kA'];
const ACTIVE_POWER_UNITS: readonly string[] = ['W', 'kW', 'MW'];
const REACTIVE_POWER_UNITS: readonly string[] = ['VAR', 'kVAR', 'MVAR'];
const APPARENT_POWER_UNITS: readonly string[] = ['VA', 'kVA', 'MVA'];
const POWER_FACTOR_UNITS: readonly string[] = ['ratio', 'pu', 'percent', '%'];
const FREQUENCY_UNITS: readonly string[] = ['Hz'];
const AMBIENT_TEMP_UNITS: readonly string[] = ['degC', 'C', '°C'];

export const ALLOWED_UNITS_BY_CHANNEL_TAG: Record<string, readonly string[]> = Object.freeze({
  // Voltages
  v_a: VOLTAGE_UNITS, va: VOLTAGE_UNITS, voltage_a: VOLTAGE_UNITS,
  v_an: VOLTAGE_UNITS, van: VOLTAGE_UNITS, voltage_an: VOLTAGE_UNITS,
  v_b: VOLTAGE_UNITS, vb: VOLTAGE_UNITS, voltage_b: VOLTAGE_UNITS,
  v_bn: VOLTAGE_UNITS, vbn: VOLTAGE_UNITS, voltage_bn: VOLTAGE_UNITS,
  v_c: VOLTAGE_UNITS, vc: VOLTAGE_UNITS, voltage_c: VOLTAGE_UNITS,
  v_cn: VOLTAGE_UNITS, vcn: VOLTAGE_UNITS, voltage_cn: VOLTAGE_UNITS,
  v_ab: VOLTAGE_UNITS, vab: VOLTAGE_UNITS, voltage_ab: VOLTAGE_UNITS,
  v_bc: VOLTAGE_UNITS, vbc: VOLTAGE_UNITS, voltage_bc: VOLTAGE_UNITS,
  v_ca: VOLTAGE_UNITS, vca: VOLTAGE_UNITS, voltage_ca: VOLTAGE_UNITS,
  v_avg: VOLTAGE_UNITS, vavg: VOLTAGE_UNITS, voltage_avg: VOLTAGE_UNITS,
  // Currents
  i_a: CURRENT_UNITS, ia: CURRENT_UNITS, current_a: CURRENT_UNITS,
  i_b: CURRENT_UNITS, ib: CURRENT_UNITS, current_b: CURRENT_UNITS,
  i_c: CURRENT_UNITS, ic: CURRENT_UNITS, current_c: CURRENT_UNITS,
  i_avg: CURRENT_UNITS, iavg: CURRENT_UNITS, current_avg: CURRENT_UNITS,
  // Powers
  p: ACTIVE_POWER_UNITS, kw: ACTIVE_POWER_UNITS, active_power: ACTIVE_POWER_UNITS, active_power_kw: ACTIVE_POWER_UNITS,
  q: REACTIVE_POWER_UNITS, kvar: REACTIVE_POWER_UNITS, reactive_power: REACTIVE_POWER_UNITS, reactive_power_kvar: REACTIVE_POWER_UNITS,
  s: APPARENT_POWER_UNITS, kva: APPARENT_POWER_UNITS, apparent_power: APPARENT_POWER_UNITS, apparent_power_kva: APPARENT_POWER_UNITS,
  // Power Factor
  pf: POWER_FACTOR_UNITS, power_factor: POWER_FACTOR_UNITS, cos_phi: POWER_FACTOR_UNITS,
  // Frequency
  f: FREQUENCY_UNITS, freq: FREQUENCY_UNITS, frequency: FREQUENCY_UNITS, hz: FREQUENCY_UNITS,
  // Ambient Temperature
  t_amb: AMBIENT_TEMP_UNITS, tamb: AMBIENT_TEMP_UNITS, ambient_temp: AMBIENT_TEMP_UNITS,
  ambient_temperature: AMBIENT_TEMP_UNITS, temp_ambient: AMBIENT_TEMP_UNITS,
});

export interface AssetFreshnessDescriptor {
  label: string;
  explanation: string;
  isMonitored: boolean;
}

const ASSET_FRESHNESS_MAP: Record<string, AssetFreshnessDescriptor> = {
  NO_DATA: {
    label: 'No Telemetry Data',
    explanation: 'No validated observations are stored for this asset. This does not imply healthy condition.',
    isMonitored: false,
  },
  INSUFFICIENT_EVIDENCE: {
    label: 'Insufficient Evidence',
    explanation: 'Available records are incomplete or unverified for deterministic assessment.',
    isMonitored: false,
  },
  PENDING: {
    label: 'Assessment Pending',
    explanation: 'Waiting for a completed deterministic pipeline run.',
    isMonitored: false,
  },
  FAILED: {
    label: 'Assessment Failed',
    explanation: 'Latest pipeline execution failed; no valid conclusion is presented.',
    isMonitored: false,
  },
  STALE: {
    label: 'Stale Observations',
    explanation: 'Last recorded observation window is outdated; current condition is unknown.',
    isMonitored: true,
  },
  SUCCEEDED: {
    label: 'Assessment Completed',
    explanation: 'A deterministic pipeline run completed for the recorded UTC window (review limitations and quality).',
    isMonitored: true,
  },
};

export function describeAssetAssessmentState(state: string): AssetFreshnessDescriptor {
  return (
    ASSET_FRESHNESS_MAP[state] ?? {
      label: state || 'UNKNOWN',
      explanation: 'Unrecognized assessment state; treat asset condition as UNKNOWN.',
      isMonitored: false,
    }
  );
}

export interface FilterableRecommendation {
  priority: string;
  workflowState: string;
  assetId: string;
  title: string;
  actionType: string;
}

export function filterRecommendationsByFacet<T extends FilterableRecommendation>(
  items: readonly T[],
  facets: { priority?: string; workflowState?: string; query?: string },
): T[] {
  const priorityFilter = facets.priority?.trim().toUpperCase();
  const stateFilter = facets.workflowState?.trim().toUpperCase();
  const q = facets.query?.trim().toLowerCase() ?? '';
  return items.filter((item) => {
    if (priorityFilter && priorityFilter !== 'ALL' && item.priority.toUpperCase() !== priorityFilter) {
      return false;
    }
    if (stateFilter && stateFilter !== 'ALL' && item.workflowState.toUpperCase() !== stateFilter) {
      return false;
    }
    if (q) {
      const hay = `${item.assetId} ${item.title} ${item.actionType}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });
}

export interface TraceabilitySummary {
  hasTelemetryDigest: boolean;
  hasConfigDigest: boolean;
  isInMemoryOnly: boolean;
  pdfSupported: boolean;
}

export function summarizeReportTraceability(report: {
  telemetryDigest: string;
  configDigest: string;
  storageStatus: string;
  unsupportedExports: readonly string[];
}): TraceabilitySummary {
  const isRealDigest = (v: string) =>
    v.trim().length > 0 && !v.toLowerCase().includes('unavailable');
  return {
    hasTelemetryDigest: isRealDigest(report.telemetryDigest),
    hasConfigDigest: isRealDigest(report.configDigest),
    isInMemoryOnly: report.storageStatus === 'IN_MEMORY_GENERATED',
    pdfSupported: !report.unsupportedExports.map((e) => e.toUpperCase()).includes('PDF'),
  };
}
