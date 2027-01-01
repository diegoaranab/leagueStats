"""Check published provenance and legacy companion races on an isolated static build."""
from copy import deepcopy
from datetime import datetime
from pathlib import Path
import tempfile

from playwright.sync_api import expect, sync_playwright

from prototype_a_fidelity_browser import REFERENCE, metrics, pages_target, settle
from teamplay_recovery_browser import URL, fixtures


def simulated_season(live):
    # One-measurement synthetic UI fixture only. No history files are created.
    team = deepcopy(live)
    meta = team['meta']
    meta.update(ranked_season=2027, oracle_season=2027)
    for key in ('generated_at_utc', 'oracle_selected_at', 'oracle_downloaded_at', 'oracle_last_match_at'):
        meta[key] = meta[key].replace('2026-', '2027-')
    meta['difficulty_observation'].update(date='2027-01-04', batch='simulation', source='transition')
    for item in meta['solo_inputs'].values():
        item.update(source='transition', acquired_at_utc=item['acquired_at_utc'].replace('2026-', '2027-'))
    meta['professional_sample']['last_match_at'] = '2027-01-01T10:00:00Z'
    assert all(row['difficulty_history_samples'] == 1 for rows in team['data'].values() for row in rows)
    return team


def check(page, base, data):
    pending, requests, errors = [], [], []
    team = data['live']
    solo = data['solo']
    page.clock.set_fixed_time(datetime.fromisoformat('2027-01-01T00:05:00Z'))
    page.on('pageerror', lambda error: errors.append(str(error)))

    def serve(route):
        nonlocal solo
        if '/teamplay/' in route.request.url:
            route.fulfill(json=team)
        else:
            requests.append(route.request.url)
            if solo == 'hold':
                pending.append(route)
                solo = data['solo']
            elif solo is None:
                route.fulfill(status=404)
            else:
                route.fulfill(json=solo)

    page.route('**/data/**/*.json', serve)
    page.route('https://ddragon.leagueoflegends.com/**',
               lambda route: route.fulfill(path=REFERENCE / 'assets/ahri.webp'))
    summary = page.locator('.data-details summary')
    detail = page.locator('.dataset-evidence')
    first = page.locator('.card-details').first

    def show(dataset):
        nonlocal team
        team = deepcopy(dataset)
        assert page.goto(base + URL).ok
        expect(first).to_be_visible()
        expect(page.get_by_role('status')).to_have_count(1)
        expect(page.get_by_role('status')).to_have_attribute('aria-atomic', 'true')

    def open_detail():
        summary.focus()
        page.keyboard.press('Enter')
        expect(detail).to_be_visible()
        expect(summary).to_be_focused()

    show(simulated_season(data['live']))
    expect(summary).to_contain_text('Ranked & Oracle 2027')
    expect(summary).to_contain_text('Only 1 patch')
    expect(summary).to_contain_text('unconfirmed')
    open_detail()
    expect(detail).to_contain_text('Last match in the sample: 2027-01-01 10:00:00 UTC')
    expect(detail).to_contain_text('Latest professional match: 2027-01-01 12:00:00 UTC')
    expect(detail).to_contain_text('Leagues represented: LCS')
    expect(detail).to_contain_text('Configured leagues: LCK')
    first.click()
    expect(page.locator('.history-note')).to_contain_text('1 of 7 distinct UTC dates')
    page.add_style_tag(content='html { font-size: 200% !important; }')
    settle(page)
    geometry = metrics(page)
    assert not geometry['clipped'] and geometry['doc'][0] == geometry['viewport'][0], geometry

    show(data['season'])
    expect(summary).to_contain_text('Season 2026')
    expect(summary).to_contain_text('Verified cache')
    open_detail()
    expect(detail).to_contain_text('Ranked 2027 and Oracle 2026 cannot be combined')
    expect(detail).to_contain_text('Ranking generated 2026-01-05')
    expect(detail).to_contain_text('Latest attempt 2027-01-05')
    assert not requests
    legacy = deepcopy(data['live'])
    del legacy['meta']['professional_sample'], legacy['meta']['solo_inputs']
    show(legacy)
    assert not requests
    open_detail()
    expect(detail).to_contain_text('ADC ladder data from 2026-01-04')
    expect(detail).to_contain_text('were not recorded')
    summary.click()
    open_detail()
    page.get_by_role('radio', name='Top', exact=False).click()
    expect(detail).to_contain_text('Top ladder data from 2026-01-04')
    assert len(requests) == 1

    for solo in (None, deepcopy(data['solo'])):
        if solo:
            solo['meta']['difficulty_observation']['batch'] = 'other'
        show(legacy)
        with page.expect_response('**/data/na/iron/current.json'):
            open_detail()
        settle(page)
        expect(detail).to_contain_text('Solo acquisition time unavailable')
        expect(first).to_be_visible()

    solo = 'hold'
    show(legacy)
    with page.expect_request('**/data/na/iron/current.json'):
        open_detail()
    page.get_by_role('link', name='Solo', exact=True).click()
    expect(page.locator('h1')).to_have_text('Solo picks')
    expect(first).to_be_visible()
    pending.pop().fulfill(json=data['solo'])
    expect(page.locator('.draft')).to_have_count(0)
    expect(page.locator('.eligible-count')).to_contain_text('Ranked 2026')
    for key in ('professional_sample', 'solo_inputs'):
        team = deepcopy(data['live'])
        team['meta'][key] = {}
        page.goto(base + URL)
        expect(page.get_by_role('button', name='Retry')).to_be_visible()
        expect(page.locator('.error')).to_contain_text('invalid')
        expect(page.locator('.draft,.identity h3')).to_have_count(0)
    show(data['live'])
    assert not errors, errors
    print('PASS seasons, UTC clocks, smoothing, companion isolation, reflow, contradictions and restoration')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp, pages_target() as base, sync_playwright() as pw:
        data = fixtures(Path(tmp))
        browser = pw.chromium.launch()
        for timezone in ('America/Mexico_City', 'Pacific/Kiritimati'):
            page = browser.new_page(viewport=dict(width=390, height=844), timezone_id=timezone,
                                    reduced_motion='reduce')
            check(page, base, data)
            page.close()
        browser.close()
