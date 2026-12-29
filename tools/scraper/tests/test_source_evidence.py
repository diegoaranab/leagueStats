import unittest
from unittest.mock import Mock, patch

from loltee_scraper.scraper import (
    PlaywrightTimeoutError, ScrapeConfig, build_lane_url, scrape_lane,
    scrape_lane_with_retry, scroll_until_stable,
)
from loltee_scraper.source_evidence import Acquisition, HEADERS, inspect_lane


CONFIG = ScrapeConfig()
HEADER = ''.join(f'<div data-col="{i}">{label}</div>' for i, label in enumerate(HEADERS))
LINK = '/lol/zed/build/?tier=diamond&amp;region=na&amp;patch=7'


def row(rank=1, name='Zed', tier='S+', pick='1.0', win='54.3 + 2.0', pbi='-2', delta='4.2'):
    cells = [rank, '', f'<a href="{LINK}">{name}</a>', tier, '<img alt="top lane">',
             win, pick, '0.2', pbi, '1,230', '4', '58.50', '999', delta, 'M']
    return '<div class="flex h-[52px] justify-between">' + ''.join(
        f'<div q:key="{i}">{value}</div>' for i, value in enumerate(cells)
    ) + '</div>'


def inspect(*rows):
    return inspect_lane('<main>' + HEADER + ''.join(rows) + '</main>', CONFIG, 'top')


class SourceTests(unittest.TestCase):
    def test_one_champion_is_valid_and_filters_follow_validation(self):
        result = inspect(row(win='50.0'), row(2, 'Garen', tier='D-'), row(3, 'Lux', pick='0.99'))
        self.assertIsNone(result.reason)
        self.assertIsNone(result.rows[0]['win_delta'])
        self.assertIsNone(result.rows[0]['icon_url'])
        self.assertEqual(result.rows[0]['pbi'], -2)
        self.assertEqual(result.diagnostics(), dict(observed=3, valid=3, rejected=2, malformed=0, accepted=1))
        self.assertEqual(inspect(row(tier='B')).reason, 'no_eligible')
        self.assertEqual(inspect('<p role="status">Not enough games</p>').reason, 'insufficient_source')
        self.assertEqual(inspect().reason, 'empty_extraction')
        self.assertEqual(inspect_lane('', CONFIG, 'top').reason, 'structure')

    def test_optional_delta_and_impossible_rates(self):
        for value in ('', '-', '—'):
            self.assertIsNone(inspect(row(delta=value)).rows[0]['delta'])
        for value in ('50', '-60'):
            self.assertEqual(inspect(row(delta=value)).reason, 'malformed_number')

    def test_malformed_even_if_ineligible_rejects_the_whole_extraction(self):
        for bad in ('NaN', '-Infinity', 'Infinity', '1e500', '2..4', '5,2', '7.0%', '101', '', 'x55'):
            with self.subTest(bad=bad):
                result = inspect(row(), row(2, 'Lux', tier='B', pick=bad))
                self.assertEqual(result.reason, 'malformed_number')
                self.assertEqual(result.malformed, 1)
        for bad in (row(win='50.2 -oops'), row(pbi='1.2'), row(tier='Z'), row(delta='?')):
            self.assertIsNotNone(inspect(bad).reason)

    def test_changed_columns_partial_lazy_rows_duplicates_and_truncation(self):
        self.assertEqual(inspect(row(), row(2)).reason, 'duplicate')
        self.assertEqual(inspect(row(), row(3, 'Lux')).reason, 'rank_gap')
        self.assertEqual(inspect(row().replace('q:key="9"', 'q:key="8"')).reason, 'columns')
        self.assertEqual(inspect(row()[:-45]).reason, 'columns')
        self.assertEqual(inspect_lane(HEADER.replace('PBI', 'Games') + row(), CONFIG, 'top').reason, 'columns')
        self.assertEqual(inspect(row(), '<div class="h-[52px] animate-pulse"></div>').reason, 'incomplete_load')

    def test_final_navigation_role_and_build_link_context(self):
        for before, after in [('tier=diamond', 'tier=diamond_plus'), ('region=na', 'region=lan'),
                              ('patch=7', 'patch=14'), ('top lane', 'support lane')]:
            self.assertEqual(inspect(row().replace(before, after)).reason, 'context')
        page = Mock(url=build_lane_url('top', CONFIG).replace('lane=top', 'lane=jungle'))
        self.assertEqual(scrape_lane(page, 'top', CONFIG).reason, 'context')
        page.goto.return_value.ok = False
        self.assertEqual(scrape_lane(page, 'top', CONFIG).reason, 'access')

    def test_pending_rows_need_another_scroll_and_stable_bottom(self):
        page = Mock()
        frames = iter([(15, 5, 800, True), (15, 5, 800, False), (15, 0, 800, True),
                       (16, 0, 860, True), (16, 0, 860, True), (16, 0, 860, True)])
        page.evaluate.side_effect = lambda js, *args: next(frames) if args else None
        self.assertTrue(scroll_until_stable(page, stable_rounds=2))
        self.assertEqual(page.wait_for_timeout.call_count, 5)
        page.evaluate.side_effect = lambda *args: (10, 1, 800, True)
        self.assertFalse(scroll_until_stable(page, max_rounds=5))

    @patch('loltee_scraper.scraper.time.sleep')
    @patch('loltee_scraper.scraper.scrape_lane')
    def test_retries_are_bounded_and_skip_confirmed_scarcity(self, scrape, sleep):
        scrape.side_effect = [PlaywrightTimeoutError("timeout"), Acquisition('structure'), Acquisition('no_eligible')]
        result, _ = scrape_lane_with_retry(Mock(), 'top', CONFIG, max_attempts=12)
        self.assertEqual(result.reason, 'no_eligible')
        self.assertEqual(sleep.call_count, 2)
        scrape.side_effect = [Acquisition('insufficient_source')]
        result, warnings = scrape_lane_with_retry(Mock(), 'top', CONFIG)
        self.assertEqual(result.reason, 'insufficient_source')
        self.assertEqual(warnings, [])
