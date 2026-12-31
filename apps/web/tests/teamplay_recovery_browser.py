"""Exercise the real publisher's offline snapshots on the Pages build."""

import argparse
from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright

from prototype_a_fidelity_browser import REFERENCE, VIEWPORTS, exercise_jump, pages_target, record, return_to_picks

sys.path.insert(0, str(REFERENCE.parents[2] / 'tools/scraper/tests'))
from test_teamplay_recovery import generate, NO_SOURCE, PATH, TEAM, read_json

URL = '/results/?mode=teamplay&region=na&tier=iron&window=current&lane=bottom&sort=tier&difficulty=all'


def fixtures(root):
    def make(day, **options):
        return generate(root, day, champion='Ahri', **options)
    live = make(3)
    cache = make(4, cache=True, prior=live)
    down = make(5, failure=NO_SOURCE, prior=cache)
    partial = make(6, missing=['bottom'], prior=down, previous_solo=read_json(down / PATH))
    sparse = make(7, no_pro=['bottom'], prior=partial)
    empty = make(8, no_pro=['bottom'])
    restored = make(9, prior=partial)
    four = make(10, missing=['bottom'], previous_solo=read_json(restored / PATH))
    outage = make(11, failure=NO_SOURCE, prior=four)
    repeated = make(12, failure=NO_SOURCE, prior=outage)
    adc_only = make(13, no_pro=['top', 'jungle', 'middle', 'support'], prior=repeated)
    split = make(14, failure=NO_SOURCE, prior=adc_only)
    result = {name: read_json(path / TEAM) for name, path in (
        ('live', live), ('cache', cache), ('history', down), ('mixed', partial),
        ('sparse', sparse), ('empty', empty), ('restored', restored),
        ('outage', outage), ('repeated', repeated), ('split', split))}
    assert result['outage']['recovery']['display'] == dict.fromkeys(['top', 'jungle', 'middle', 'support'], 0)
    assert result['repeated']['recovery'] == result['outage']['recovery']
    assert set(result['split']['recovery']['display'].values()) == {0, 1}
    assert not result['empty']['meta']['failed_lanes']
    assert result['empty']['meta']['empty_lanes'] == {'bottom': 'no_eligible_pro'}
    result['solo'] = read_json(live / PATH)
    result['season'] = deepcopy(result['history'])
    result['season']['meta'].update(ranked_season=2027, generated_at_utc='2027-01-05T00:00:00Z')
    result['season']['meta']['difficulty_observation'].update(date='2027-01-05', source='transition')
    result['invalid'] = deepcopy(result['history'])
    result['invalid']['recovery']['sources'][0]['team']['meta']['tier'] = 'master'
    return result


def attach(page, data):
    pending = []
    state = {'case': 'history'}

    def respond(route):
        key = state['case'] if '/teamplay/' in route.request.url else 'solo'
        if key == 'hold':
            pending.append(route)
        elif key == 'json':
            route.fulfill(body='{', content_type='application/json')
        elif key == 'http':
            route.fulfill(status=503)
        else:
            route.fulfill(json=data[key])

    page.route('**/data/**/*.json', respond)
    page.route('https://ddragon.leagueoflegends.com/**', lambda route: route.fulfill(path=REFERENCE/'assets/ahri.webp'))
    return state, pending


def exercise(page, base, data, evidence, measurements):
    state, pending = attach(page, data)
    notice = page.locator('.lane-notice')
    draft = page.locator('.draft-date')
    width, height = page.viewport_size.values()

    def show(key, lane='bottom'):
        state['case'] = key
        assert page.goto(base + URL.replace('lane=bottom', 'lane=' + lane)).ok
        expect(page.locator('#picks-heading')).to_be_visible()

    def capture(key):
        record(page, f'{key}-{width}x{height}', evidence, measurements)

    show('history')
    expect(notice).to_contain_text('Historical picks and bans from Jan 5, 2026')
    expect(notice).to_contain_text('professional source is unavailable')
    expect(page.get_by_role('status')).to_contain_text('ADC. Historical')
    expect(page.locator('.ban-item__name')).to_have_text(['Ahri'])
    expect(page.locator('.identity h3')).to_have_text(['Ahri'])
    capture('history')
    if width <= 864:
        url = page.url
        exercise_jump(page, 'Draft tools (bans & lineup)', '#draft-heading')
        expect(draft).to_be_in_viewport()
        capture('history-draft')
        return_to_picks(page, url)
    expect(draft).to_contain_text('Historical draft from Jan 5, 2026')
    page.locator('.data-details summary').focus()
    page.keyboard.press('Enter')
    details = page.locator('.dataset-evidence')
    for label in ('Ranking generated 2026-01-05', 'ladder data from 2026-01-05',
                  'Latest professional match: 2026-01-01', '5 games', 'Patches: 16.20', 'cache', 'Latest attempt'):
        expect(details).to_contain_text(label)
    page.locator('.card-details').first.click()
    expect(page.locator('.card-details').first).to_have_attribute('aria-expanded', 'true')
    show('mixed')
    expect(notice).to_contain_text('Current Solo data is missing')
    expect(draft).to_contain_text('Historical bans')
    expect(page.locator('.draft')).to_contain_text('different updates')
    expect(page.locator('app-easy-clash-lineup')).to_have_count(0)
    capture('mixed')
    page.locator('mat-button-toggle').first.click()
    expect(notice).to_have_count(0)
    expect(page.locator('.draft')).to_contain_text('different updates')
    page.go_back()
    expect(notice).to_contain_text('Historical')
    page.go_forward()
    expect(notice).to_have_count(0)
    show('season')
    expect(notice).to_contain_text('Season 2026')
    expect(draft).to_contain_text('Season 2026')
    capture('season')
    show('sparse')
    expect(notice).to_contain_text('enough pro evidence')
    show('empty')
    expect(page.locator('.draft,.quick-jumps,.ban-item')).to_have_count(0)
    expect(page.locator('.data-details')).to_contain_text('enough pro evidence')
    rail = page.locator('.draft')
    missing = 'Lineup unavailable because lane data is missing.'
    for key in ('outage', 'repeated', 'empty'):
        show(key, 'top')
        if key != 'empty':
            expect(draft).to_have_text('Historical bans from Jan 11, 2026')
        else:
            expect(draft).to_have_count(0)
        expect(page.locator('.ban-item__name')).to_have_text(['Ahri'])
        expect(page.locator('app-easy-clash-lineup')).to_have_count(0)
        url = page.url
        if width <= 864:
            exercise_jump(page, 'Draft tools (bans & lineup)', '#draft-heading')
        capture(key + '-draft')
        expect(rail).to_contain_text(missing)
        expect(rail).not_to_contain_text('different updates')
        if width <= 864:
            return_to_picks(page, url)
        page.locator('mat-button-toggle').nth(3).click()
        expect(page.locator('.draft,.quick-jumps,.ban-item')).to_have_count(0)
        expect(page.get_by_role('button', name='View Solo Queue picks')).to_be_visible()
    show('split')
    expect(draft).to_have_text('Historical bans from Jan 14, 2026')
    expect(rail).to_contain_text('different updates')
    expect(page.locator('app-easy-clash-lineup')).to_have_count(0)
    page.locator('mat-button-toggle').first.click()
    expect(draft).to_have_text('Historical bans from Jan 11, 2026')
    expect(rail).to_contain_text('different updates')
    capture('split')
    show('cache')
    expect(page.locator('.data-details')).to_contain_text('Cached professional source')
    expect(notice).to_have_count(0)
    show('restored')
    expect(page.locator('.identity h3')).to_have_text(['Ahri'])
    expect(page.locator('.draft-date,.lane-notice')).to_have_count(0)
    expect(rail).not_to_contain_text(missing)
    expect(rail).not_to_contain_text('different updates')
    page.locator('.lineup-toggle').click()
    expect(rail).to_contain_text('Only 1 unique Easy champions')
    print('PASS missing Solo, no eligible pro, repeated outage, split historical sources, restored lineup', width, height)
    print('PASS historical, mixed, season, cache, sparse and restored', width, height)
    if width != 390:
        return
    difficulty = data['history']['recovery']['sources'][0]['team']['data']['bottom'][0]['difficulty']
    empty_level = 'hard' if difficulty != 'hard' else 'easy'
    state['case'] = 'history'
    # A direct URL must not carry duplicate sort/difficulty preferences.
    page.goto(base + URL.replace('sort=tier', 'sort=ban_priority').replace('difficulty=all', 'difficulty='+empty_level))
    expect(page.locator('.identity h3')).to_have_count(0)
    expect(page.locator('.ban-item__name')).to_have_text(['Ahri'])
    expect(notice).to_contain_text('Historical')
    expect(draft).to_have_text('Historical draft from Jan 5, 2026')
    expect(page.locator('.lineup-toggle')).to_be_visible()
    page.get_by_role('button', name='Clear difficulty').click()
    expect(page.locator('.identity h3')).to_have_count(1)
    assert 'sort=ban_priority' in page.url
    page.locator('.data-details summary').click()
    page.get_by_role('button', name='View Solo Queue picks').click()
    expect(page.locator('h1')).to_have_text('Solo picks')
    values = parse_qs(urlparse(page.url).query)
    assert [values[k][0] for k in ('region','tier','window','lane','sort')] == ['na','iron','current','bottom','ban_priority']
    state['case'] = 'hold'
    with page.expect_request('**/data/teamplay/**/*.json'):
        page.get_by_role('link', name='Flex / Clash').click()
    page.get_by_role('link', name='Solo', exact=True).click()
    expect(page.locator('h1')).to_have_text('Solo picks')
    pending.pop().fulfill(json=data['history'])
    expect(notice).to_have_count(0)
    state['case'] = 'http'
    page.get_by_role('link', name='Flex / Clash').click()
    retry = page.get_by_role('button', name='Retry')
    for key in ('json', 'invalid', 'history'):
        expect(retry).to_be_visible()
        expect(page.locator('.draft,.identity h3,.competitive-state')).to_have_count(0)
        state['case'] = key
        retry.click()
    expect(notice).to_contain_text('Historical')
    expect(page.locator('#picks-heading')).to_be_focused()
    print('PASS difficulty, sort, scoped Solo, stale response, HTTP, invalid JSON, contradictory origin, retry')


def run(evidence, native_zoom):
    measurements = {}
    if evidence:
        (evidence / 'candidate').mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp, pages_target() as base, sync_playwright() as pw:
        data = fixtures(Path(tmp))
        browser = pw.chromium.launch()
        for width, height in VIEWPORTS:
            page = browser.new_page(viewport=dict(width=width, height=height), reduced_motion='reduce')
            exercise(page, base, data, evidence, measurements)
            page.close()
        browser.close()
        if native_zoom:
            extension = REFERENCE / 'research/zoom-extension'
            with tempfile.TemporaryDirectory() as profile:
                context = pw.chromium.launch_persistent_context(
                    profile, channel='chromium', viewport=dict(width=1366, height=768),
                    args=[f'--disable-extensions-except={extension}', f'--load-extension={extension}'])
                page = context.pages[0]
                attach(page, data)
                page.goto(base + URL)
                expect(page.locator('.lane-notice')).to_be_visible()
                worker = context.service_workers[0] if context.service_workers else context.wait_for_event('serviceworker')
                worker.evaluate("""async url => {
                    const tab = (await chrome.tabs.query({})).find(t => t.url === url);
                    await chrome.tabs.setZoom(tab.id, 2);
                }""", page.url)
                page.wait_for_function('innerWidth === 683')
                page.locator('.data-details summary').focus()
                record(page, 'native-zoom-200-history', evidence, measurements)
                context.close()
                print('PASS native Chromium zoom 200%')
    if evidence:
        (evidence / 'measurements.json').write_text(json.dumps(measurements, indent=2))


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--evidence', type=Path)
    parser.add_argument('--native-zoom', action='store_true')
    args = parser.parse_args()
    run(args.evidence, args.native_zoom)
