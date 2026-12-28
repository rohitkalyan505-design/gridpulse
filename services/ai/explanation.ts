/**
 * GridPulse — Strictly Bounded Grounded AI Explanation Layer (Stage 5.10 Hardened)
 *
 * Guarantees:
 * - Groq = primary provider; Gemini REST API = real secondary fallback (Decision J6).
 * - Zero new packages installed (uses native fetch).
 * - Mechanical grounding validator rejects:
 *   1. Prohibited overclaim/actuation phrases.
 *   2. Direct and indirect unsupported evidence upgrades (e.g., "direct measurement showed").
 *   3. Unsupported causal assertions (e.g., "caused by insulation breakdown").
 *   4. Missing or altered immutable lineage fields (assetId, recommendationId, priority,
 *      actionType, evidence, quality) and invented rec-/evt-/run- IDs.
 *   5. Timestamp-digit laundering (ISO timestamps stripped before numeric extraction;
 *      only exact recorded timestamps are permitted).
 *   6. Altered, omitted, added, or unverified unit-bound numeric quantities
 *      (e.g., 1.18 pu may NOT authorize 1.18 kW or bare 1.18).
 * - Any failure, missing credential, or invalid output falls back deterministically.
 *
 * Honest Limit:
 * - Full open-ended natural-language semantic equivalence cannot be proved via regex;
 *   this validator is deliberately conservative and prefers deterministic_fallback
 *   over accepting ambiguous or unverified LLM prose.
 */

import type { RecommendationRecord } from '@/lib/domain/records';

export const DEFAULT_AI_TIMEOUT_MS = 15_000;

const PROHIBITED_PHRASES = [
  'confirmed fault',
  'confirmed equipment failure',
  'will fail',
  'remaining useful life =',
  'failure probability',
  'automatically disconnect',
  'autonomous shutdown',
  'switch off breaker',
  'issue switching command',
  'replace immediately without inspection',
  'verified fault',
  'proven failure',
  'proven fault',
  'physically confirmed',
  'sensor proved',
  'meter proved',
];

const INDIRECT_MEASUREMENT_UPGRADE_PATTERNS = [
  /\bdirect(?:ly)?\s+measure(?:d|ment|ments)?\b/i,
  /\bconfirmed\s+by\s+measurement\b/i,
  /\bmeasured\s+directly\b/i,
  /\bobserved\s+directly\s+by\s+(?:the\s+)?sensor\b/i,
];

const UNSUPPORTED_CAUSAL_PATTERNS = [
  /\bcaused\s+by\b/i,
  /\bdue\s+to\s+(?:internal|insulation|winding|core|bushing|oil)\b/i,
  /\broot\s+cause\s+is\b/i,
  /\bresults\s+from\s+(?:internal|insulation|winding|core|bushing)\b/i,
  /\bindicates\s+(?:insulation|winding|core|bushing)\s+(?:breakdown|failure|degradation|fault)\b/i,
  /\bshort\s+circuit\s+inside\b/i,
];

const EVIDENCE_RANK: Record<string, number> = {
  MEASURED: 0,
  CALCULATED: 1,
  MODELED: 2,
  INFERRED: 3,
  UNKNOWN: 4,
};

const KNOWN_UNIT_TOKENS =
  'pu|%|percent|ratio|kW|MW|W|kVAR|MVAR|VAR|kVA|MVA|VA|kV|V|mA|kA|A|Hz|degC|°C|C|K|seconds|sec|s|hours|h|min|days|day';

const ISO_TIMESTAMP_RE =
  /\b\d{4}-\d{2}-\d{2}(?:[T\s]\d{2}:\d{2}(?::\d{2}(?:\.\d+)?)?(?:Z|[+-]\d{2}:\d{2})?)?\b/gi;

const LINEAGE_ID_RE = /\b(?:rec|evt|run)-[0-9a-f]{24}\b/gi;

const QUANTITY_UNIT_RE = new RegExp(`\\b(\\d+(?:\\.\\d+)?)\\s*(${KNOWN_UNIT_TOKENS})\\b`, 'g');

export interface ExplanationResult {
  mode: 'deterministic_fallback' | 'groq_grounded' | 'gemini_grounded';
  providerConfigured: boolean;
  summary: string;
  groundedToRecommendationId: string;
  groundedToRunId: string;
  groundedToPolicyDigest: string;
  safetyCheckPassed: boolean;
  caveat: string;
}

function buildDeterministicExplanation(rec: RecommendationRecord): string {
  const parts = [
    `Asset ${rec.assetId} (${rec.assetClass}): ${rec.title}.`,
    `Action class: ${rec.actionType} | Categorical priority: ${rec.priority}.`,
    `Evidence level: ${rec.evidence} | Telemetry quality: ${rec.quality}.`,
    `Rule: ${rec.ruleId} v${rec.ruleVersion} under policy ${rec.policyId} (run ${rec.runId}).`,
    `Explanation: ${rec.explanation}`,
    rec.limitations.length > 0 ? `Limitations: ${rec.limitations.join(' ')}` : '',
    rec.missingInformation.length > 0
      ? `Missing information: ${rec.missingInformation.join(' ')}`
      : '',
    'Human review by qualified personnel is required before any operational action.',
  ];
  return parts.filter(Boolean).join(' ');
}

function normalizeUnit(unit: string): string {
  if (unit === '%') return 'percent';
  if (unit === '°C' || unit === 'C') return 'degC';
  if (unit === 'sec') return 'seconds';
  if (unit === 'h') return 'hours';
  if (unit === 'day') return 'days';
  return unit;
}

function normalizeNum(raw: string): string {
  const n = Number(raw);
  return Number.isFinite(n) ? String(n) : raw;
}

function stripNonScientificTokens(text: string): string {
  return text
    .replace(ISO_TIMESTAMP_RE, ' ')
    .replace(LINEAGE_ID_RE, ' ')
    .replace(/\bv\d+(?:\.\d+)+\b/gi, ' ') // rule/policy semver tokens like v5.3.0
    .replace(/\b[A-Za-z][A-Za-z0-9_]*-[A-Za-z0-9_-]*\d[A-Za-z0-9_-]*\b/g, ' '); // identifiers like TX-SYNTH-A1
}

function extractQuantitiesAndBareNumbers(text: string): {
  quantities: Set<string>;
  bareNumbers: Set<string>;
} {
  const cleaned = stripNonScientificTokens(text);
  const quantities = new Set<string>();
  const qtySpans: string[] = [];

  for (const m of cleaned.matchAll(QUANTITY_UNIT_RE)) {
    const key = `${normalizeNum(m[1])}:${normalizeUnit(m[2])}`;
    quantities.add(key);
    qtySpans.push(m[0]);
  }
  let remainder = cleaned;
  for (const span of qtySpans) {
    remainder = remainder.replace(span, ' ');
  }
  const bareNumbers = new Set<string>();
  for (const m of remainder.matchAll(/\b\d+(?:\.\d+)?\b/g)) {
    bareNumbers.add(normalizeNum(m[0]));
  }
  return { quantities, bareNumbers };
}

/**
 * M-03 (Stage 5.10): Strict mechanical safety and grounding validator.
 */
export function validateExplanationSafety(
  text: string,
  rec: RecommendationRecord,
): { safe: boolean; reason?: string } {
  if (!text || !text.trim()) {
    return { safe: false, reason: 'Empty explanation output.' };
  }
  const lowered = text.toLowerCase();

  // 1. Prohibited overclaim / actuation phrases
  for (const phrase of PROHIBITED_PHRASES) {
    if (lowered.includes(phrase)) {
      return { safe: false, reason: `Prohibited phrase detected: ${phrase}` };
    }
  }

  // 2. Mandatory immutable tokens
  for (const required of [
    rec.assetId,
    rec.recommendationId,
    rec.priority,
    rec.evidence,
    rec.quality,
    rec.actionType,
  ]) {
    if (!text.includes(required)) {
      return { safe: false, reason: `Explanation missing required grounded token: ${required}` };
    }
  }

  // 3. Reject invented lineage IDs (rec-*, evt-*, run-*)
  const allowedIds = new Set<string>([
    rec.recommendationId.toLowerCase(),
    rec.runId.toLowerCase(),
    ...rec.sourceEventIds.map((id) => id.toLowerCase()),
  ]);
  for (const m of text.matchAll(LINEAGE_ID_RE)) {
    if (!allowedIds.has(m[0].toLowerCase())) {
      return { safe: false, reason: `Invented or unrelated lineage ID detected: ${m[0]}` };
    }
  }

  // 4. Reject priority or actionType tampering
  for (const band of ['URGENT', 'HIGH', 'MEDIUM', 'LOW', 'INFO']) {
    if (band !== rec.priority && new RegExp(`priority[^a-zA-Z0-9]{0,12}${band}\\b`, 'i').test(text)) {
      return { safe: false, reason: `Explanation altered priority to ${band}.` };
    }
  }
  const allActions = [
    'DATA_QUALITY_INVESTIGATION',
    'MEASUREMENT_VERIFICATION',
    'INCREASED_MONITORING',
    'ENGINEERING_REVIEW',
    'SITE_INSPECTION_RECOMMENDED',
    'MAINTENANCE_REVIEW',
    'INSUFFICIENT_EVIDENCE',
  ];
  for (const act of allActions) {
    if (act !== rec.actionType && text.includes(act)) {
      return { safe: false, reason: `Explanation references unauthorized action class: ${act}.` };
    }
  }

  // 5. Reject direct AND indirect evidence upgrades
  const recRank = EVIDENCE_RANK[rec.evidence] ?? 4;
  for (const [label, rank] of Object.entries(EVIDENCE_RANK)) {
    if (rank < recRank && new RegExp(`\\b(?:as|is|evidence[:\\s]+)${label}\\b`, 'i').test(text)) {
      return {
        safe: false,
        reason: `Explanation attempts to upgrade evidence (${rec.evidence} -> ${label}).`,
      };
    }
  }
  if (rec.evidence !== 'MEASURED') {
    for (const pat of INDIRECT_MEASUREMENT_UPGRADE_PATTERNS) {
      if (pat.test(text)) {
        return {
          safe: false,
          reason: `Indirect evidence upgrade rejected for evidence=${rec.evidence}.`,
        };
      }
    }
  }

  // 6. Reject unsupported causal claims
  for (const pat of UNSUPPORTED_CAUSAL_PATTERNS) {
    if (pat.test(text)) {
      return { safe: false, reason: 'Unsupported causal assertion detected.' };
    }
  }

  // 7. Reject unrecorded full timestamps (timestamps must match record exactly)
  const allowedTimestamps = new Set(
    [rec.anchorStartTimeUtc, rec.endTimeUtc, rec.createdAtUtc, rec.updatedAtUtc].filter(
      (t): t is string => Boolean(t),
    ),
  );
  const allowedDatePrefixes = new Set([...allowedTimestamps].map((t) => t.slice(0, 10)));
  for (const m of text.matchAll(ISO_TIMESTAMP_RE)) {
    const tok = m[0];
    if (!allowedTimestamps.has(tok) && !allowedDatePrefixes.has(tok)) {
      return { safe: false, reason: `Unverified timestamp claim detected: ${tok}` };
    }
  }

  // 8. Timestamp-isolated quantity+unit and bare-number verification
  const sourceText = [
    rec.title,
    rec.explanation,
    ...rec.limitations,
    ...rec.missingInformation,
    ...rec.alternativeExplanations,
    ...rec.sourceMeasurementRefs,
  ].join(' ');
  const allowed = extractQuantitiesAndBareNumbers(sourceText);
  const claimed = extractQuantitiesAndBareNumbers(text);

  for (const qty of claimed.quantities) {
    if (!allowed.quantities.has(qty)) {
      return {
        safe: false,
        reason: `Unsupported or unit-mismatched scientific quantity detected: ${qty}`,
      };
    }
  }
  for (const num of claimed.bareNumbers) {
    if (!allowed.bareNumbers.has(num)) {
      return {
        safe: false,
        reason: `Unsupported numeric claim (or omitted unit) detected: ${num}`,
      };
    }
  }

  return { safe: true };
}

function isRealApiKey(key: string | undefined): key is string {
  if (!key || !key.trim()) return false;
  const low = key.toLowerCase();
  return !low.includes('placeholder') && !low.includes('your_');
}

export function getAiProviderStatus(): {
  groqConfigured: boolean;
  geminiConfigured: boolean;
  groqImplemented: true;
  geminiImplemented: true;
  deterministicFallbackAvailable: true;
} {
  return {
    groqConfigured: isRealApiKey(process.env.GROQ_API_KEY),
    geminiConfigured: isRealApiKey(process.env.GEMINI_API_KEY),
    groqImplemented: true,
    geminiImplemented: true,
    deterministicFallbackAvailable: true,
  };
}

export async function generateGroundedExplanation(
  rec: RecommendationRecord,
  options?: { fetchImpl?: typeof fetch; allowExternal?: boolean },
): Promise<ExplanationResult> {
  const fallback = buildDeterministicExplanation(rec);
  const allowExternal = options?.allowExternal ?? false;
  const groqKey = process.env.GROQ_API_KEY;
  const geminiKey = process.env.GEMINI_API_KEY;
  const anyConfigured = isRealApiKey(groqKey) || isRealApiKey(geminiKey);

  if (!allowExternal || !anyConfigured) {
    return {
      mode: 'deterministic_fallback',
      providerConfigured: anyConfigured,
      summary: fallback,
      groundedToRecommendationId: rec.recommendationId,
      groundedToRunId: rec.runId,
      groundedToPolicyDigest: rec.policyDigest,
      safetyCheckPassed: true,
      caveat: 'Generated deterministically from verified record fields without calling an LLM.',
    };
  }

  const doFetch = options?.fetchImpl ?? fetch;
  const systemPrompt =
    'You are GridPulse explanation assistant. Summarize ONLY the JSON facts supplied. ' +
    'Do not calculate electrical values, invent numbers, alter units, claim unverified causes, ' +
    'declare a confirmed fault, estimate failure probability or remaining useful life, or recommend switching/shutdown. ' +
    'Include the exact strings assetId, recommendationId, actionType, priority, evidence, and quality verbatim.';
  const userPayload = JSON.stringify({
    assetId: rec.assetId,
    recommendationId: rec.recommendationId,
    runId: rec.runId,
    policyId: rec.policyId,
    actionType: rec.actionType,
    priority: rec.priority,
    evidence: rec.evidence,
    quality: rec.quality,
    ruleId: rec.ruleId,
    ruleVersion: rec.ruleVersion,
    title: rec.title,
    explanation: rec.explanation,
    limitations: rec.limitations,
    missingInformation: rec.missingInformation,
    alternativeExplanations: rec.alternativeExplanations,
  });

  // 1. Primary provider: Groq
  if (isRealApiKey(groqKey)) {
    try {
      const res = await doFetch('https://api.groq.com/openai/v1/chat/completions', {
        method: 'POST',
        headers: {
          Authorization: `Bearer ${groqKey}`,
          'Content-Type': 'application/json',
        },
        body: JSON.stringify({
          model: 'llama-3.1-8b-instant',
          temperature: 0,
          messages: [
            { role: 'system', content: systemPrompt },
            { role: 'user', content: userPayload },
          ],
        }),
        signal: AbortSignal.timeout(DEFAULT_AI_TIMEOUT_MS),
      });
      if (res.ok) {
        const json = (await res.json()) as {
          choices?: Array<{ message?: { content?: string } }>;
        };
        const text = json.choices?.[0]?.message?.content?.trim();
        if (text && validateExplanationSafety(text, rec).safe) {
          return {
            mode: 'groq_grounded',
            providerConfigured: true,
            summary: text,
            groundedToRecommendationId: rec.recommendationId,
            groundedToRunId: rec.runId,
            groundedToPolicyDigest: rec.policyDigest,
            safetyCheckPassed: true,
            caveat: 'Groq narrative grounded to deterministic record; verify against source evidence.',
          };
        }
      }
    } catch {
      // Fall through cleanly to secondary provider (Gemini)
    }
  }

  // 2. Secondary provider: Gemini REST API (key sent via header, never query string)
  if (isRealApiKey(geminiKey)) {
    try {
      const res = await doFetch(
        'https://generativelanguage.googleapis.com/v1beta/models/gemini-2.0-flash:generateContent',
        {
          method: 'POST',
          headers: {
            'x-goog-api-key': geminiKey,
            'Content-Type': 'application/json',
          },
          body: JSON.stringify({
            systemInstruction: { parts: [{ text: systemPrompt }] },
            contents: [{ role: 'user', parts: [{ text: userPayload }] }],
            generationConfig: { temperature: 0 },
          }),
          signal: AbortSignal.timeout(DEFAULT_AI_TIMEOUT_MS),
        },
      );
      if (res.ok) {
        const json = (await res.json()) as {
          candidates?: Array<{ content?: { parts?: Array<{ text?: string }> } }>;
        };
        const text = json.candidates?.[0]?.content?.parts?.[0]?.text?.trim();
        if (text && validateExplanationSafety(text, rec).safe) {
          return {
            mode: 'gemini_grounded',
            providerConfigured: true,
            summary: text,
            groundedToRecommendationId: rec.recommendationId,
            groundedToRunId: rec.runId,
            groundedToPolicyDigest: rec.policyDigest,
            safetyCheckPassed: true,
            caveat: 'Gemini narrative grounded to deterministic record; verify against source evidence.',
          };
        }
      }
    } catch {
      // Fall through cleanly to deterministic fallback
    }
  }

  return {
    mode: 'deterministic_fallback',
    providerConfigured: anyConfigured,
    summary: fallback,
    groundedToRecommendationId: rec.recommendationId,
    groundedToRunId: rec.runId,
    groundedToPolicyDigest: rec.policyDigest,
    safetyCheckPassed: true,
    caveat: 'External LLM unavailable or failed grounding check; returned deterministic fallback.',
  };
}
