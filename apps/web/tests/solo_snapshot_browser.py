"""Exercise resolved Solo states against the local Pages build and archived A rows."""

import argparse
from copy import deepcopy
import json
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright

from prototype_a_fidelity_browser import (
    CONTEXT, VIEWPORTS, assert_default_geometry, assert_rail, attach_fixtures, exercise_jump,
    pages_target, record, return_to_picks, settle,
)


def selection(original, *, historical=False, prior=False):
    """Keep the actual November rows and acquisition date. Simulate publication metadata."""
    dataset = deepcopy(original)
    meta = dataset['meta']
    acquired = meta['generated_at_utc']
    evidence = dict(acquired_at_utc=acquired, ranked_season=2026, warnings=[])
    states = {lane: dict(state='fresh', reason=None, evidence=evidence) for lane in dataset['data']}
    meta.update(lane_states=states, ranked_season=2026)
    if historical:
        meta.update(generated_at_utc='2026-12-01T00:00:00Z', is_partial=True, failed_lanes=['support'])
        states['top'] = dict(state='historical', reason='no_eligible', evidence=evidence)
        states['jungle'] = dict(state='historical', reason='timeout', evidence={
            **evidence, 'acquired_at_utc': '2026-11-20T01:00:00Z', 'warnings': ['Original retry warning'],
        })
        states['bottom'] = dict(state='insufficient_data', reason='insufficient_source', evidence=None)
        states['support'] = dict(state='unavailable', reason='access', evidence=None)
        dataset['data'].update(bottom=[], support=[])
        if prior:
            meta.update(ranked_season=2027, generated_at_utc='2027-01-14T00:00:00Z')
            states['middle']['evidence'] = dict(evidence, ranked_season=2027,
                                                acquired_at_utc='2027-01-13T23:55:00Z')
    return dataset


def check(browser, base, width, height, evidence, measurements):
    size = f'{width}x{height}'
    page = browser.new_page(viewport=dict(width=width, height=height), device_scale_factor=1,
                            is_mobile=width < 500, has_touch=width < 500 or width == 844,
                            reduced_motion='reduce')
    errors = []
    page.on('pageerror', lambda error: errors.append(str(error)))
    fixtures = attach_fixtures(page)
    original = fixtures['solo']
    url = f'{base}/results/?mode=solo&{CONTEXT}'
    notice = page.locator('.lane-notice')
    status = page.get_by_role('status')
    bans = page.locator('.ban-item__name')
    rows = page.locator('.picks-list li')
    reference = ('landscape-' if width == 844 else '') + f'solo-{size}'

    def capture(state, *, reset=True):
        if reset:
            page.evaluate('window.scrollTo(0,0)')
        name = f'{state}-{size}'
        match = 'a-solo-bans-390x844' if state == 'historical-bans' and width == 390 else 'a-' + reference
        data = record(page, name, evidence, measurements, match)
        if notice.count():
            rect = notice.bounding_box()
            assert rect['width'] > 0 and rect['x'] + rect['width'] <= width
            assert notice.evaluate('e => e.scrollWidth <= e.clientWidth + 1')
            if data['canonical']:
                assert rect['y'] + rect['height'] + data['scrollY'] <= data['canonical']['y'] + 1
            data['notice'] = rect
            data['message'] = notice.inner_text()
            data['colors'] = notice.evaluate("""e => [
              getComputedStyle(e).color, getComputedStyle(e.firstElementChild).color,
              getComputedStyle(document.body).backgroundColor]""")
        return data

    def choose(label):
        button = page.locator('.lane-group button').filter(has_text=label)
        button.focus()
        page.keyboard.press('Space')
        expect(button).to_have_attribute('aria-checked', 'true')
        expect(button).to_be_focused()

    def show(payload, query=url):
        fixtures['solo'] = payload
        assert page.goto(query).ok
        expect(page.locator('#picks-heading')).to_be_visible()
        expect(status).to_have_count(1)
        expect(status).to_have_attribute('aria-atomic', 'true')
        settle(page)

    show(selection(original))
    expect(rows).to_have_count(24)
    expect(notice).to_have_count(0)
    expected_bans = bans.all_text_contents()
    assert expected_bans == ['Dr. Mundo', 'Garen', 'Darius']
    assert_default_geometry(reference, capture('fresh'))

    show(selection(original, historical=True))
    expect(notice).to_contain_text('Historical picks and bans from Nov 22, 2026')
    expect(notice).to_contain_text('No current picks qualify')
    expect(status).to_contain_text('Top. Historical')
    expect(bans).to_have_text(expected_bans)
    expect(rows).to_have_count(24)
    capture('historical')
    if height < 600:
        notice.evaluate("el => el.scrollIntoView({block:'start'})")
        capture('historical-detail', reset=False)
        page.evaluate('window.scrollTo(0,0)')
    if width > 864:
        assert_rail(page, 'solo', height)
    else:
        before_jump = page.url
        exercise_jump(page, 'Recommended bans', '#recommended-bans-heading')
        expect(page.locator('.ban-date')).to_be_in_viewport()
        capture('historical-bans', reset=False)
        return_to_picks(page, before_jump)

    choose('Jungle')
    expect(notice).to_contain_text('Nov 20, 2026')
    expect(notice).to_contain_text('We couldn’t load the latest data')
    expect(notice).not_to_contain_text('Nov 22')
    capture('source-failure')
    summary = page.locator('.data-details summary')
    summary.focus()
    page.keyboard.press('Enter')
    expect(page.get_by_text('Original retry warning')).to_be_visible()
    if width in (390, 1366):
        capture('source-details', reset=False)
    page.keyboard.press('Enter')
    choose('Mid')
    expect(notice).to_have_count(0)
    expect(page.locator('.ban-date')).to_have_count(0)
    expect(page.locator('.data-details summary')).to_contain_text('Ladder data updated November 22')
    capture('back-to-fresh')
    choose('ADC')
    expect(notice).to_contain_text('Insufficient data')
    expect(status).to_contain_text('Insufficient data')
    expect(rows).to_have_count(0)
    expect(page.locator('.solo-bans')).to_have_count(0)
    expect(page.get_by_text('Clear difficulty')).to_have_count(0)
    capture('insufficient')
    choose('Support')
    expect(notice).to_contain_text('Recommendations temporarily unavailable')
    expect(status).not_to_contain_text('Insufficient')
    expect(rows).to_have_count(0)
    expect(page.locator('.quick-jumps')).to_have_count(0)
    change = page.get_by_role('button', name='Change filters')
    change.focus()
    expect(change).to_have_css('outline-style', 'solid')
    capture('unavailable')
    if height < 600:
        change.scroll_into_view_if_needed()
        expect(change).to_be_in_viewport()
        capture('recovery-action', reset=False)
    page.keyboard.press('Enter')
    expect(page.locator('.results-shell__drawer h2')).to_be_focused()
    page.keyboard.press('Escape')
    expect(page.locator('.results-shell__drawer')).to_be_hidden()
    expect(change).to_be_focused()
    choose('Top')
    expect(notice).to_contain_text('Nov 22, 2026')

    show(selection(original, historical=True, prior=True))
    expect(notice).to_contain_text('Nov 22, 2026 (Season 2026)')
    expect(status).to_contain_text('Season 2026')
    expect(page.locator('.ban-date')).to_contain_text('Season 2026')
    capture('previous-season')
    if height < 600:
        notice.evaluate("el => el.scrollIntoView({block:'start'})")
        capture('previous-season-detail', reset=False)
    if width in (320, 390, 844):
        page.evaluate("document.documentElement.style.fontSize = '200%'")
        notice.evaluate("el => el.scrollIntoView({block:'center'})")
        capture('enlarged', reset=False)

    for historical in (False, True):
        filtered = selection(original, historical=historical)
        for row in filtered['data']['top']:
            row['difficulty'] = 'easy'
        show(filtered, url.replace('difficulty=all', 'difficulty=hard').replace('sort=tier', 'sort=pick_rate'))
        expect(notice).to_have_count(int(historical))
        expect(rows).to_have_count(0)
        expect(bans).to_have_text(expected_bans)
        expect(status).to_contain_text('No matching picks')
        capture('historical-filtered' if historical else 'filtered')
        clear = page.get_by_role('button', name='Clear difficulty')
        clear.focus()
        page.keyboard.press('Enter')
        expect(page.locator('#picks-heading')).to_be_focused()
        expect(rows).to_have_count(24)
        expect(bans).to_have_text(expected_bans)
        query = parse_qs(urlparse(page.url).query)
        assert query['difficulty'] == ['all'] and query['sort'] == ['pick_rate']
        assert query['lane'] == ['top']
    if width == 390:
        page.get_by_role('link', name='Flex / Clash').click()
        expect(page.get_by_role('heading', name='Flex / Clash', exact=True)).to_be_visible()
        expect(notice).to_have_count(0)
        page.go_back()
        expect(notice).to_contain_text('Historical picks')
        page.go_forward()
        expect(page.locator('.draft')).to_be_visible()
        expect(notice).to_have_count(0)
        invalid = selection(original, historical=True)
        invalid['meta']['region'] = 'lan'
        fixtures['solo'] = invalid
        page.goto(url)
        expect(status).to_have_text('Request failed')
        fixtures['solo'] = selection(original)
        page.get_by_role('button', name='Retry').click()
        expect(rows).to_have_count(24)
        expect(notice).to_have_count(0)
    page.close()
    assert not errors, errors
    print(f'PASS Solo state transitions, picks, bans, focus and layout at {size}')


def run(evidence):
    measurements = {}
    if evidence:
        for folder in ('candidate', 'reference'):
            (evidence / folder).mkdir(parents=True, exist_ok=True)
    with pages_target() as base, sync_playwright() as pw:
        browser = pw.chromium.launch()
        try:
            for width, height in VIEWPORTS:
                check(browser, base, width, height, evidence, measurements)
        finally:
            browser.close()
    if evidence:
        (evidence / 'solo-measurements.json').write_text(json.dumps(measurements, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--evidence', type=Path)
    run(parser.parse_args().evidence)
