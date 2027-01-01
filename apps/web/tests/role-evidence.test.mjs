// Node 22. Run with node --experimental-strip-types --test tests/role-evidence.test.mjs
import assert from 'node:assert/strict';
import test from 'node:test';
import { difficultyExplanation, exactUtc, roleEvidence } from '../src/app/core/utils/role-evidence.ts';

const observation = { date: '2026-12-31', batch: 'original', source: 'fresh' };
const meta = {
  region: 'lan', tier: 'iron', window: '7d', ranked_season: 2026,
  generated_at_utc: '2027-01-01T00:00:00Z', difficulty_observation: { ...observation, source: 'mixed' },
};
const evidence = {
  ranked_season: 2026, acquired_at_utc: '2026-12-31T23:59:59Z', difficulty_observation: observation,
};
const data = { top: [{ lane: 'top' }] };
const solo = { meta: { ...meta, difficulty_history_min_samples: 7,
  lane_states: { top: { state: 'fresh', reason: null, evidence } } }, data };
const team = { meta: { ...meta, oracle_season: 2026, patches_used: ['16.19', '16.20'] }, data };

test('mixed does not imply a transition and the UTC date never selects a season', () => {
  const current = roleEvidence(solo, 'top', 'solo');
  assert.equal(exactUtc('2026-12-31T23:59:59.000123+00:00'), '2026-12-31 23:59:59.000123 UTC');
  assert.equal(current.transition, false);
  assert.equal(current.displayDate, 'Dec 31, 2026');
  const pro = roleEvidence(team, 'top', 'teamplay', solo);
  assert.equal(pro.ranked, 2026);
  assert.equal(pro.displayDate, 'Jan 1, 2027');
  assert.equal(pro.coverage, 'Only 2 patches');
  assert.equal(pro.acquired, evidence.acquired_at_utc);
  const transitioning = structuredClone(solo);
  transitioning.meta.lane_states.top.evidence.difficulty_observation.source = 'transition';
  assert.match(roleEvidence(transitioning, 'top', 'solo').windowNote, /may include/);
});

test('the optional companion must be a fresh, matching pair', () => {
  for (const change of [
    m => m.region = 'las', m => m.window = '14d', m => m.tier = 'gold', m => m.ranked_season++,
    m => m.difficulty_observation.batch = 'next', m => m.lane_states.top.state = 'historical',
    m => m.lane_states.top.evidence.difficulty_observation.batch = 'prior',
    m => m.lane_states.top.evidence.acquired_at_utc = '2027-01-02T00:00:00Z',
  ]) {
    const bad = structuredClone(solo);
    change(bad.meta);
    assert.equal(roleEvidence(team, 'top', 'teamplay', bad).acquired, undefined);
  }
});

test('origin zero supplies both clocks, season and smoothing threshold during a mismatch', () => {
  const next = {
    meta: { ...team.meta, ranked_season: 2027, difficulty_history_min_samples: 10,
      availability: { reason: 'oracle_unavailable' }, generated_at_utc: '2027-01-02T00:00:00Z' },
    data, recovery: { sources: [{ team, solo }], display: { top: 0 } },
  };
  const result = roleEvidence(next, 'top', 'teamplay', { meta: next.meta });
  assert.equal(result.acquired, evidence.acquired_at_utc);
  assert.equal(result.minSamples, 7);
  assert.equal(result.needsSolo, false);
  assert.equal(result.mismatch, true);
  assert.equal(result.ranked, 2026);
  assert.equal(result.attempt.ranked_season, 2027);
  assert.equal(result.historicalDate, 'Jan 1, 2027 (Season 2026)');
});

test('daily progress, smoothing, missing score and unknown legacy history remain distinct', () => {
  const row = { difficulty_score: 5, difficulty_history_samples: 6, difficulty_history_applied: false };
  assert.match(difficultyExplanation(row, 7), /Provisional.*6 of 7 distinct UTC dates/);
  assert.match(difficultyExplanation({ ...row, difficulty_history_samples: 7,
    difficulty_history_applied: true }, 7), /smoothing across 7 distinct UTC dates/);
  assert.match(difficultyExplanation(row), /history is unavailable/);
  assert.match(difficultyExplanation({ difficulty_score: null }, 7), /No Difficulty score/);
  assert.match(difficultyExplanation({ ...row, difficulty_history_applied: true }, 7), /history is unavailable/);
});
