from copy import deepcopy
from datetime import date, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from loltee_scraper.config import DEFAULT_LANES
from loltee_scraper.data_io import read_json, write_json
from loltee_scraper.difficulty_history import HistoryValidationError, merge_solo_matrix, new_history
from loltee_scraper.ranked_season import ACTIVE_SEASON, RankedSeason
from loltee_scraper.scraper import post_process_data
from loltee_scraper.solo_snapshot import original_evidence, validate_solo
from snapshot_fixtures import STAMP, solo, teamplay


DAY = date.fromisoformat(STAMP[:10])
CONTEXT = ('na', 'iron', 'current')
JUNGLE = 'na|iron|current|jungle|Aatrox'
TOP = 'na|iron|current|top|Aatrox'
LATER = '2026-12-18T12:30:00Z'


class SnapshotTests(unittest.TestCase):
    def merge(self, history, dataset, batch, day=DAY, season=ACTIVE_SEASON):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            write_json(root / 'na/iron/current.json', dataset)
            return merge_solo_matrix(
                history, root, regions=['na'], tiers=['iron'], windows=['current'], lanes=DEFAULT_LANES,
                observation_date=day, batch=batch, season=season, require_lane_states=True,
            )

    def test_same_day_jungle_is_preserved_fresh_neighbors_replace(self):
        first = solo()
        history = self.merge(new_history(), first, '1-1')
        second = solo(at=LATER, batch='1-2', value=17, reasons={'jungle': 'no_eligible'}, previous=first)
        state = self.merge(history, second, '1-2')
        self.assertEqual(state['series'][JUNGLE], history['series'][JUNGLE])
        self.assertEqual([r['mastery_gap_pct'] for r in state['series'][TOP]], [17])
        self.assertEqual(second['data']['jungle'], first['data']['jungle'])
        self.assertEqual(second['meta']['difficulty_observation']['source'], 'mixed')
        self.assertEqual(second['meta']['lane_states']['jungle']['reason'], 'no_eligible')
        self.assertEqual(second['meta']['lane_states']['jungle']['state'], 'historical')
        self.assertEqual(original_evidence(second, 'jungle'), original_evidence(first, 'jungle'))
        with self.assertRaises(ValueError):
            post_process_data(second, difficulty_history=state)

    def test_clean_runners_repeated_failure_and_automatic_replacement(self):
        first = solo(legacy=True)
        previous = first
        history = self.merge(new_history(), solo(), '1-1')
        for offset in range(1, 6):
            day = DAY + timedelta(days=offset)
            batch = f'{1 + offset}-1'
            item = solo(at=f'{day}T01:00:00Z', batch=batch, value=10, reasons={'jungle': 'timeout'},
                        previous=json.loads(json.dumps(previous)))
            self.assertEqual(original_evidence(item, 'jungle'), original_evidence(first, 'jungle'))
            self.assertEqual(item['data']['jungle'], first['data']['jungle'])
            history = self.merge(history, item, batch, day)
            self.assertEqual(len(history['series'][JUNGLE]), 1)
            self.assertEqual(len(history['series'][TOP]), 1 + offset)
            previous = item
        day = DAY + timedelta(days=6)
        new = solo(at=f'{day}T01:00:00Z', batch='7-1', previous=previous, value=21)
        self.assertFalse(new['meta']['is_partial'])
        self.assertEqual(new['data']['jungle'][0]['mastery_gap_pct'], 21)
        self.assertEqual(len(self.merge(history, new, '7-1', day)['series'][JUNGLE]), 2)

    def test_independent_dates_missing_lanes_and_teamplay_isolation(self):
        first = solo(reasons={'middle': 'access', 'support': 'insufficient_source'})
        second = solo(at=LATER, batch='2-1', previous=first, reasons={
            'jungle': 'access', 'middle': 'navigation', 'support': 'no_eligible',
        })
        mixed = solo(at='2026-12-18T12:40:00Z', batch='3-1', previous=second, reasons={
            'jungle': 'timeout', 'middle': 'access', 'support': 'insufficient_source', 'top': 'no_eligible',
        })
        self.assertEqual(original_evidence(mixed, 'jungle')['acquired_at_utc'], STAMP)
        self.assertEqual(original_evidence(mixed, 'top')['acquired_at_utc'], LATER)
        self.assertEqual(mixed['meta']['lane_states']['middle']['state'], 'unavailable')
        self.assertEqual(mixed['meta']['lane_states']['support']['state'], 'insufficient_data')
        team = teamplay(mixed)
        self.assertNotIn('lane_states', team['meta'])
        self.assertEqual(team['data']['bottom'], teamplay(solo())['data']['bottom'])
        self.assertEqual(set(team['meta']['failed_lanes']), set(DEFAULT_LANES) - {'bottom'})
        for lane in team['meta']['failed_lanes']:
            self.assertEqual(team['data'][lane], [])
        state = self.merge(new_history(), mixed, '3-1')
        self.assertEqual(list(state['series']), ['na|iron|current|bottom|Aatrox'])

    def test_missing_all_lanes_and_old_season_transition(self):
        empty = solo(reasons=dict.fromkeys(DEFAULT_LANES, 'timeout'))
        self.assertEqual(empty['meta']['failed_lanes'], DEFAULT_LANES)
        self.assertEqual(self.merge(new_history(), empty, '1-1'), new_history())
        next_season = RankedSeason(2027, ('current',))
        day = date(2027, 2, 2)
        mixed = solo(at=f'{day}T10:00:00Z', batch='2-1', season=next_season,
                     reasons={'jungle': 'timeout'}, previous=solo())
        self.assertEqual(original_evidence(mixed, 'jungle')['ranked_season'], 2026)
        new = new_history(season=next_season)
        merged = self.merge(new, mixed, '2-1', day, next_season)
        self.assertNotIn(JUNGLE, merged['series'])
        self.assertIn(TOP, merged['series'])
        transition = solo(at=f'{day}T11:00:00Z', batch='2-2', season=RankedSeason(2027), previous=mixed)
        self.assertEqual(self.merge(merged, transition, '2-2', day, RankedSeason(2027)), merged)
        fresh = solo(at=f'{day}T12:00:00Z', batch='3-1', season=next_season, previous=transition)
        self.assertEqual(original_evidence(fresh, 'jungle')['ranked_season'], 2027)
        self.assertIn(JUNGLE, self.merge(merged, fresh, '3-1', day, next_season)['series'])

    def test_candidate_must_match_every_dimension_and_be_newer(self):
        old = solo()
        for context in (('lan', 'iron', 'current'), ('na', 'master', 'current'), ('na', 'iron', '7d')):
            with self.subTest(context=context), self.assertRaises(ValueError):
                solo(context=context, at=LATER, previous=old, reasons={'jungle': 'timeout'})
        with self.assertRaisesRegex(ValueError, 'Stale'):
            solo(previous=old)
        for field, value in [('lane', 'top'), ('difficulty_score', 22), ('rank', 0), ('pbi', '4')]:
            item = deepcopy(old)
            item['data']['jungle'][0][field] = value
            with self.assertRaises(ValueError):
                solo(at=LATER, previous=item, reasons={'jungle': 'timeout'})

    def test_contradictory_provenance_rejected_before_history(self):
        mixed = solo(at=LATER, batch='2-1', previous=solo(), reasons={'jungle': 'timeout'})
        for key, bad in [('state', 'fresh'), ('reason', None), ('evidence', None), ('diagnostics', {})]:
            item = deepcopy(mixed)
            item['meta']['lane_states']['jungle'][key] = bad
            with self.assertRaises(HistoryValidationError):
                self.merge(new_history(), item, '2-1')
        for batch, day in [('old', DAY), ('2-1', DAY + timedelta(days=1))]:
            with self.assertRaises(HistoryValidationError):
                self.merge(new_history(), mixed, batch, day)
        for key in ('lane_states', 'ranked_season', 'difficulty_observation'):
            item = deepcopy(mixed)
            del item['meta'][key]
            with self.assertRaises(HistoryValidationError):
                self.merge(new_history(), item, '2-1')

    def test_corrupt_values_duplicate_identities_and_missing_fields(self):
        for field, value in [('rank', True), ('difficulty_history_samples', -1), ('pick_rate', 101),
                             ('win_rate', float('nan')), ('pbi', float('inf')), ('delta', float('-inf')),
                             ('difficulty_order', True), ('name', ' '), ('tier', 'D'), ('ban_rate', '1.0'), ('filtered_rank', 2)]:
            item = solo(legacy=True)
            item['data']['top'][0][field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_solo(item, CONTEXT, DEFAULT_LANES)
        for field in ('name', 'rank', 'pick_rate', 'win_rate', 'difficulty', 'difficulty_order', 'difficulty_score'):
            item = solo(legacy=True)
            del item['data']['top'][0][field]
            with self.subTest(field=field), self.assertRaises(ValueError):
                validate_solo(item, CONTEXT, DEFAULT_LANES)
        item = solo(legacy=True)
        item['data']['top'] *= 2
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            validate_solo(item, CONTEXT, DEFAULT_LANES)

    def test_interrupted_file_replacement_does_not_truncate_storage(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root, 'data.json')
            write_json(path, solo())
            with patch.object(Path, 'replace', side_effect=OSError), self.assertRaises(OSError):
                write_json(path, solo(at=LATER))
            self.assertEqual(read_json(path), solo())
            self.assertEqual(list(path.parent.iterdir()), [path])
