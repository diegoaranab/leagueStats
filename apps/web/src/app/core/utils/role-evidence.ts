import type { ProductMode } from '../models/selection.model';
import type { Champion, Lane, TierlistDataset, TierlistMeta } from '../models/tierlist.model';

const utcDate = new Intl.DateTimeFormat('en-US', {
  timeZone: 'UTC', month: 'short', day: 'numeric', year: 'numeric',
});

/** Preserve fractional seconds. The published strings have already been
 * normalized to UTC, including the original microseconds. */
export function exactUtc(stamp: string): string {
  return stamp.replace('T', ' ').replace(/(Z|\+00:00)$/, ' UTC');
}

function date(stamp?: string): string {
  return stamp ? utcDate.format(new Date(stamp)) : '';
}

// Phase 4 has no inline Solo acquisition. A separately loaded file is optional,
// and may already belong to another Pages deployment.
function matchingSolo(team: TierlistMeta, solo: TierlistDataset | undefined, lane: Lane) {
  const meta = solo?.meta;
  const state = meta?.lane_states?.[lane];
  const input = state?.evidence;
  const observation = input?.difficulty_observation;
  if (!meta || meta.mode === 'teamplay' || meta.region !== team.region || meta.tier !== team.tier ||
      meta.window !== team.window || !team.difficulty_observation?.batch ||
      meta.difficulty_observation?.batch !== team.difficulty_observation.batch ||
      meta.ranked_season !== team.ranked_season || state?.state !== 'fresh' || state.reason !== null ||
      !input || input.ranked_season !== team.ranked_season || !observation ||
      observation.batch !== team.difficulty_observation.batch ||
      !['fresh', 'transition'].includes(observation.source) ||
      !Array.isArray(solo?.data?.[lane]) || !solo.data[lane]?.length ||
      !solo.data[lane]?.every(row => row?.lane === lane) ||
      typeof input.acquired_at_utc !== 'string' || !/(Z|\+00:00)$/.test(input.acquired_at_utc) ||
      observation.date !== input.acquired_at_utc.slice(0, 10) ||
      !(Date.parse(input.acquired_at_utc) <= Date.parse(meta.generated_at_utc) &&
        Date.parse(meta.generated_at_utc) <= Date.parse(team.generated_at_utc))) return;
  return input;
}

function reasonText(reason: string | null | undefined, mismatch: boolean): string {
  switch (reason) {
    case 'solo_unavailable': return 'Current Solo data is missing for this role.';
    case 'no_eligible_pro': return 'No picks have enough pro evidence for this role.';
    case 'insufficient_professional_evidence': return 'There isn’t enough recent pro data.';
    case 'teamplay_generation_failed': return 'We couldn’t update Flex / Clash picks.';
    case 'oracle_unavailable': return mismatch
      ? 'Ranked and pro seasons don’t match.' : 'The professional source is unavailable.';
    case 'no_eligible': return 'No current picks qualify.';
    case 'insufficient_source': return 'There isn’t enough recent ladder data.';
    case 'incomplete_load': return 'Latest load was incomplete.';
    default: return reason ? 'We couldn’t load the latest data.' : '';
  }
}

/** Read the resolved presentation before sorting or filtering. Only the reason
 * and attempt time/seasons come from the latest attempt during recovery. */
export function roleEvidence(dataset: TierlistDataset, lane: Lane, mode: ProductMode, auxiliary?: TierlistDataset) {
  const attempt = dataset.meta;
  const index = dataset.recovery?.display[lane];
  const origin = index === undefined ? undefined : dataset.recovery?.sources[index];
  const meta = origin?.team.meta ?? attempt;
  const team = mode === 'teamplay';
  const laneState = meta.lane_states?.[lane];
  const historical = !!origin || laneState?.state === 'historical';
  const teamReason = team ? attempt.availability?.reason ?? attempt.empty_lanes?.[lane] : undefined;
  const mismatch = team && attempt.oracle_season !== undefined && attempt.ranked_season !== attempt.oracle_season;
  const input = origin ? origin.solo.meta.lane_states?.[lane]?.evidence :
    team ? meta.solo_inputs?.[lane] : laneState?.evidence;
  const needsSolo = team && !origin && !!dataset.data[lane]?.length &&
    !!meta.difficulty_observation?.batch && !meta.solo_inputs;
  const solo = needsSolo ? matchingSolo(meta, auxiliary, lane) : input;
  const source = solo && ('source' in solo ? solo.source : solo.difficulty_observation?.source);
  const transition = source === 'transition' ||
    (!source && !laneState && meta.difficulty_observation?.source === 'transition');
  const ranked = laneState?.evidence?.ranked_season ?? meta.ranked_season;
  const batch = laneState?.evidence?.difficulty_observation?.batch ??
    (team || !historical ? meta.difficulty_observation?.batch : undefined);
  const displayDate = date(team ? meta.generated_at_utc : solo?.acquired_at_utc);
  const previous = ranked !== attempt.ranked_season;
  const historicalDate = historical ? displayDate + (previous ? ' (Season ' + ranked + ')' : '') : '';
  const patches = meta.patches_used?.length ?? 0;
  // Older publishers only recorded completeness in the original warning.
  const incomplete = meta.professional_sample?.incomplete_records ??
    meta.warnings?.some(w => /datacompleteness/i.test(w));
  const limitedPatches = patches > 0 && patches < 3;
  const limited = limitedPatches || incomplete || (!patches && meta.warnings?.some(w => /only had .* patch/i.test(w)));
  const coverage = limitedPatches ? 'Only ' + patches + (patches === 1 ? ' patch' : ' patches') :
    incomplete ? 'Partial records' : meta.is_partial ? 'Partial coverage' : '';
  const windowNote = transition ? (meta.window === 'current'
    ? 'Season coverage is unconfirmed for this patch.'
    : 'This window may include previous-season games.') : '';
  return {
    lane, attempt, meta, origin, laneState, historical, historicalDate, teamReason, mismatch,
    recoveryNote: reasonText(teamReason ?? laneState?.reason, mismatch),
    ranked, batch, displayDate, acquired: solo?.acquired_at_utc, source, transition, windowNote,
    limited, limitedPatches, incomplete, coverage,
    minSamples: origin ? origin.solo.meta.difficulty_history_min_samples : meta.difficulty_history_min_samples,
    needsSolo,
  };
}

export type RoleEvidence = ReturnType<typeof roleEvidence>;

export function validDifficulty(row: Champion, minimum?: number): boolean {
  const samples = row.difficulty_history_samples;
  const applied = row.difficulty_history_applied;
  if (minimum !== undefined && (!Number.isInteger(minimum) || minimum < 1)) return false;
  if (applied !== undefined && typeof applied !== 'boolean') return false;
  if (samples === undefined) return true;
  return Number.isInteger(samples) && samples >= 0 &&
    (row.difficulty_score === undefined || (row.difficulty_score !== null) === (samples > 0)) &&
    (minimum === undefined || applied === undefined || applied === (samples >= minimum));
}

export function difficultyExplanation(row: Champion, minimum?: number): string {
  const count = row.difficulty_history_samples;
  const applied = row.difficulty_history_applied;
  if (row.difficulty_score === null) return 'No Difficulty score was available for this pick.';
  if (typeof row.difficulty_score !== 'number' || !count || !minimum ||
      applied === undefined || !validDifficulty(row, minimum)) {
    return 'Difficulty history is unavailable for this snapshot.';
  }
  return applied
    ? `Difficulty uses historical smoothing across ${count} distinct UTC dates. Smoothing starts at ${minimum}.`
    : `Provisional difficulty uses the measurement on the snapshot date. ${count} of ${minimum} distinct UTC dates needed for smoothing.`;
}
