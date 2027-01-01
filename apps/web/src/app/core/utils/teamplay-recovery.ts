import { LANE_OPTIONS, Lane, TeamplayOrigin, TierlistDataset, TierlistMeta } from '../models/tierlist.model';
import { validDifficulty } from './role-evidence';

function check(valid: unknown): asserts valid {
  if (!valid) throw new Error('Contradictory Teamplay dataset');
}

function timestamp(value?: string | null): number {
  check(typeof value === 'string' && /(Z|\+00:00)$/.test(value) && Number.isFinite(Date.parse(value)));
  return Date.parse(value);
}

function sameContext(a: TierlistMeta, b: TierlistMeta): boolean {
  return a.region === b.region && a.tier === b.tier && a.window === b.window;
}

function checkProvenance(meta: TierlistMeta): void {
  const sample = meta.professional_sample;
  const inputs = meta.solo_inputs;
  if (sample === undefined && inputs === undefined) return;
  check(meta.availability && sample && Object.keys(sample).length === 3 && typeof sample.incomplete_records === 'boolean' &&
    Array.isArray(sample.leagues) && sample.leagues.length &&
    sample.leagues.every((league, i) => typeof league === 'string' && meta.leagues_used?.includes(league) &&
      (!i || league > sample.leagues[i - 1])) &&
    new Date(timestamp(sample.last_match_at)).getUTCFullYear() === meta.oracle_season &&
    timestamp(sample.last_match_at) <= timestamp(meta.oracle_last_match_at) &&
    Number.isInteger(meta.total_games_filtered) && meta.total_games_filtered! > 0 && meta.patches_used?.length);
  if (meta.availability?.state !== 'available') {
    check(inputs === undefined);
    return;
  }
  check(inputs && typeof inputs === 'object' && !Array.isArray(inputs) &&
    Object.keys(inputs).every(key => LANE_OPTIONS.includes(key as Lane)) &&
    meta.difficulty_observation?.batch && (!sample.incomplete_records || meta.is_partial));
  for (const lane of LANE_OPTIONS) {
    const input = inputs[lane];
    if (meta.failed_lanes.includes(lane)) check(input === undefined);
    else check(input && Object.keys(input).length === 2 && ['fresh', 'transition'].includes(input.source) &&
      timestamp(input.acquired_at_utc) <= timestamp(meta.generated_at_utc));
  }
}

function checkRanking({ meta, data }: TierlistDataset): void {
  check(meta.mode === 'teamplay' && meta.availability?.state === 'available' &&
    meta.availability.reason === null && !meta.lane_states && meta.difficulty_observation?.batch &&
    Number.isInteger(meta.ranked_season) && meta.oracle_season === meta.ranked_season &&
    meta.rank_mode === 'teamplay_blend_v3' && meta.teamplay_ban_score_method === 'teamplay_deny_v1' &&
    Array.isArray(meta.patches_used) && meta.patches_used.length && (meta.total_games_filtered ?? 0) > 0 &&
    Array.isArray(meta.warnings) && meta.warnings.every(w => typeof w === 'string') &&
    Array.isArray(meta.failed_lanes) && meta.failed_lanes.every(lane => LANE_OPTIONS.includes(lane)) &&
    Object.keys(data).length === LANE_OPTIONS.length && LANE_OPTIONS.some(lane => data[lane]?.length));
  check(new Date(timestamp(meta.oracle_last_match_at)).getUTCFullYear() === meta.oracle_season);
  const selected = timestamp(meta.oracle_selected_at);
  const downloaded = timestamp(meta.oracle_downloaded_at);
  check(timestamp(meta.oracle_last_match_at) <= downloaded && downloaded <= selected &&
    selected <= timestamp(meta.generated_at_utc) &&
    (meta.oracle_source === 'cache' ? selected - downloaded <= 48 * 3600000 :
      meta.oracle_source === 'google-drive-api-oauth' && selected === downloaded));
  for (const lane of LANE_OPTIONS) {
    const rows = data[lane];
    const failed = meta.failed_lanes.includes(lane);
    check(Array.isArray(rows) && (!failed || !rows.length) && meta.empty_lanes?.[lane] ===
      (rows.length ? undefined : failed ? 'solo_unavailable' : 'no_eligible_pro'));
    check(new Set(rows.map(r => r.name)).size === rows.length &&
      new Set(rows.map(r => r.teamplay_ban_rank)).size === rows.length);
    rows.forEach((row, i) => {
      const ban = row.teamplay_ban_rank ?? 0;
      check(validDifficulty(row, meta.difficulty_history_min_samples) && row.lane === lane && typeof row.name === 'string' && row.name.trim() &&
        row.teamplay_rank === i + 1 && Number.isInteger(ban) && ban > 0 && ban <= rows.length &&
        (row.pro_pick_count ?? 0) > 0 && row.pro_pick_count! + (row.pro_ban_count ?? 0) >= 5 &&
        [row.flex_clash_score, row.teamplay_ban_score].every(v => typeof v === 'number' && v >= 0 && v <= 1));
    });
  }
}

function checkOrigin({ team, solo, origin }: TeamplayOrigin, current: TierlistMeta): void {
  checkProvenance(team.meta);
  checkRanking(team);
  const meta = team.meta;
  check(!team.recovery && !solo.recovery && sameContext(meta, current) && sameContext(meta, solo.meta) &&
    meta.ranked_season! <= current.ranked_season! && meta.ranked_season === solo.meta.ranked_season &&
    meta.difficulty_observation?.batch === solo.meta.difficulty_observation?.batch &&
    timestamp(meta.generated_at_utc) < timestamp(current.generated_at_utc) &&
    timestamp(solo.meta.generated_at_utc) <= timestamp(meta.generated_at_utc) &&
    [origin.solo_sha256, origin.teamplay_sha256, origin.basis_sha256].every(hash => /^[a-f0-9]{64}$/.test(hash)));
  for (const lane of LANE_OPTIONS) {
    const state = solo.meta.lane_states?.[lane];
    const input = meta.solo_inputs?.[lane];
    if (meta.solo_inputs) check(!!input === (state?.state === 'fresh'));
    if (input) check(state?.state === 'fresh' && state.evidence?.acquired_at_utc === input.acquired_at_utc &&
      state.evidence.ranked_season === meta.ranked_season &&
      state.evidence.difficulty_observation?.batch === meta.difficulty_observation?.batch &&
      state.evidence.difficulty_observation?.source === input.source);
    if (!team.data[lane]?.length) continue;
    check(state?.state === 'fresh' && state.evidence && state.evidence.ranked_season === meta.ranked_season &&
      timestamp(state.evidence.acquired_at_utc) <= timestamp(solo.meta.generated_at_utc));
    const observation = state.evidence.difficulty_observation;
    if (observation) check(observation.batch === meta.difficulty_observation?.batch &&
      observation.date === state.evidence.acquired_at_utc.slice(0, 10) &&
      ['fresh', 'transition'].includes(observation.source));
    check(meta.difficulty_history_min_samples === solo.meta.difficulty_history_min_samples);
    for (const row of team.data[lane]!) {
      const original = solo.data[lane]?.[(row.filtered_rank ?? 0) - 1];
      check(original?.name === row.name && original.lane === lane && row.difficulty === original.difficulty &&
        row.difficulty_score === original.difficulty_score &&
        row.difficulty_history_applied === original.difficulty_history_applied &&
        row.difficulty_history_samples === original.difficulty_history_samples);
    }
  }
}

// The publisher verifies the manifest and scoring. Reject contradictory routing
// locally before exposing a single row to any Picks or Draft consumer.
export function checkRecovery(dataset: TierlistDataset): TierlistDataset {
  const { recovery, meta, data } = dataset;
  checkProvenance(meta);
  if (recovery === undefined) return dataset;
  check(recovery?.version === 1 && Array.isArray(recovery.sources) && recovery.sources.length <= 6 &&
    meta.availability && typeof meta.difficulty_observation?.batch === 'string' &&
    meta.difficulty_observation.batch && recovery.display && typeof recovery.display === 'object' &&
    !Array.isArray(recovery.display) && Object.keys(recovery.display).every(k => LANE_OPTIONS.includes(k as Lane)));
  const available = meta.availability.state === 'available';
  if (available) {
    checkRanking(dataset);
    check(LANE_OPTIONS.every(lane => recovery.basis?.[lane]));
  } else {
    check(recovery.basis === null && !meta.empty_lanes && !meta.teamplay_ban_score_method &&
      (meta.availability.reason !== 'oracle_unavailable' || (!meta.oracle_source && !meta.patches_used)));
  }
  let previousDate = timestamp(meta.generated_at_utc);
  const batches = new Set([meta.difficulty_observation.batch]);
  for (const source of recovery.sources) {
    checkOrigin(source, meta);
    const batch = source.team.meta.difficulty_observation!.batch;
    const date = timestamp(source.team.meta.generated_at_utc);
    check(!batches.has(batch) && date <= previousDate);
    previousDate = date;
    batches.add(batch);
  }
  const whole = recovery.sources.findIndex(s => LANE_OPTIONS.every(l => s.team.data[l]?.length));
  for (const lane of LANE_OPTIONS) {
    const expected = data[lane]?.length ? -1 : !available && whole >= 0 ? whole :
      recovery.sources.findIndex(s => s.team.data[lane]?.length);
    check(recovery.display[lane] === (expected >= 0 ? expected : undefined));
  }
  return dataset;
}

export function presentation(dataset: TierlistDataset): TierlistDataset {
  const recovery = dataset.recovery;
  if (!recovery) return dataset;
  const data = { ...dataset.data };
  for (const lane of LANE_OPTIONS) {
    const index = recovery.display[lane];
    if (index !== undefined) data[lane] = recovery.sources[index].team.data[lane];
  }
  return { ...dataset, data };
}
