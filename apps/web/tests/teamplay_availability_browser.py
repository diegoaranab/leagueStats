"""Published Teamplay states, distinct HTTP recovery and same-context navigation on Pages."""
import argparse
from copy import deepcopy
import json
from pathlib import Path
import tempfile
from urllib.parse import parse_qs, urlparse

from playwright.sync_api import expect, sync_playwright

from prototype_a_fidelity_browser import REFERENCE, VIEWPORTS, attach_fixtures, pages_target, record

URL = '/results/?mode=teamplay&region=na&tier=diamond&window=7d&lane=top&sort=win_rate&difficulty=easy'
MESSAGES = {
    'oracle_unavailable': 'Competitive data is temporarily unavailable.',
    'insufficient_professional_evidence': 'There isn’t enough competitive data for recommendations yet.',
    'teamplay_generation_failed': 'Flex / Clash picks are temporarily unavailable.',
}


def attach(page):
    fixtures = attach_fixtures(page)
    options = {'reason': 'oracle_unavailable'}
    held = []

    def respond(route):
        region, tier, window = urlparse(route.request.url).path.split('/')[-3:]
        reason = options['reason']
        if reason == 'hold':
            held.append(route)
            return
        if reason == 'http':
            route.fulfill(status=503)
            return
        team = deepcopy(fixtures['team'])
        state = 'available' if not reason else (
            'insufficient_data' if reason == 'insufficient_professional_evidence' else 'unavailable')
        meta = dict(mode='teamplay', region=region, tier=tier, window=window[:-5],
                    ranked_season=2026, oracle_season=2026, generated_at_utc='2026-12-29T12:00:00Z',
                    availability=dict(state=state, reason=reason))
        if reason:
            team = dict(meta=dict(is_partial=False, warnings=[], failed_lanes=[]),
                        data={lane: [] for lane in team['data']})
        team['meta'].update(meta)
        route.fulfill(json=team)

    page.route('**/data/teamplay/**/*.json', respond)
    return options, held


def assert_guidance(page, reason):
    expect(page.locator('#competitive-heading')).to_have_text(MESSAGES[reason])
    expect(page.locator('.dataset-line')).to_contain_text('Solo Queue remains available')
    expect(page.locator('.draft,.quick-jumps,.picks,.data-details,.eligible-count,.lane-copy small,'
                        'app-champion-card,app-recommended-bans,app-easy-clash-lineup')).to_have_count(0)
    expect(page.get_by_role('button', name='Retry')).to_have_count(0)
    expect(page.locator('.toolbar-nav [aria-current]')).to_have_text('Flex / Clash')
    action = page.get_by_role('button', name='View Solo Queue picks')
    expect(action).to_be_visible()
    assert action.bounding_box()['height'] >= 44
    return action


def exercise(page, base, evidence, measurements):
    options, held = attach(page)
    size = 'x'.join(map(str, page.viewport_size.values()))
    for reason in MESSAGES:
        options['reason'] = reason
        assert page.goto(base + URL).ok
        action = assert_guidance(page, reason)
        record(page, f'{reason}-{size}', evidence, measurements)
    action.focus()
    page.keyboard.press('Shift+Tab')
    page.keyboard.press('Tab')
    expect(action).to_be_focused()
    assert action.evaluate('''el => {
      const bounds = el.getBoundingClientRect();
      const parent = el.closest('mat-drawer-content').getBoundingClientRect();
      return getComputedStyle(el).outlineStyle !== 'none' && bounds.left >= parent.left
        && bounds.right <= parent.right && bounds.bottom <= innerHeight;
    }''')
    record(page, f'keyboard-{size}', evidence, measurements)
    query = parse_qs(urlparse(page.url).query)
    page.keyboard.press('Enter')
    expect(page.locator('#picks-heading')).to_be_visible()
    expect(page.locator('h1')).to_be_focused()
    assert parse_qs(urlparse(page.url).query) == {**query, 'mode': ['solo']}
    record(page, f'view-solo-{size}', evidence, measurements)
    page.go_back()
    assert_guidance(page, options['reason'])
    page.go_forward()
    expect(page.locator('#picks-heading')).to_be_visible()
    options['reason'] = None
    page.get_by_role('link', name='Flex / Clash').click()
    expect(page.locator('#draft-heading')).to_be_visible()
    expect(page.locator('.competitive-state')).to_have_count(0)
    record(page, f'restored-{size}', evidence, measurements)
    print('PASS declarations, focus, Solo, Back/Forward and restored Draft', size)


def transitions(page, base):
    options, held = attach(page)
    options['reason'] = None
    page.goto(base + URL)
    expect(page.locator('#draft-heading')).to_be_visible()
    page.locator('.filters-trigger').click()
    options['reason'] = 'oracle_unavailable'
    for field, label in [('region', 'Latin America North'), ('rank', 'Iron'), ('window', 'Last 14 days')]:
        page.get_by_role('dialog').get_by_role('combobox', name=field.title()).click()
        page.get_by_role('option', name=label).click()
        expect(page.locator('#competitive-heading')).to_have_text(MESSAGES[options['reason']])
    page.get_by_role('button', name='Close filters').click()
    expect(page.locator('.filters-trigger')).to_be_focused()
    page.locator('.lane-label', has_text='ADC').click()
    assert_guidance(page, options['reason']).click()
    expect(page.locator('#picks-heading')).to_be_visible()
    query = parse_qs(urlparse(page.url).query)
    assert query == dict(mode=['solo'], region=['lan'], tier=['iron'], window=['14d'],
                         lane=['bottom'], sort=['win_rate'], difficulty=['easy']), query
    options['reason'] = 'hold'
    with page.expect_request('**/data/teamplay/**/*.json'):
        page.get_by_role('link', name='Flex / Clash').click()
    page.get_by_role('link', name='Solo').click()
    expect(page.locator('#picks-heading')).to_be_visible()
    assert len(held) == 1
    held[0].fulfill(status=503)
    expect(page.locator('h1')).to_have_text('Solo picks')
    options['reason'] = 'http'
    page.get_by_role('link', name='Flex / Clash').click()
    retry = page.get_by_role('button', name='Retry')
    expect(retry).to_be_visible()
    options['reason'] = 'unknown'
    retry.click()
    expect(retry).to_be_focused()
    options['reason'] = 'insufficient_professional_evidence'
    retry.click()
    assert_guidance(page, options['reason'])
    expect(page.locator('.competitive-state')).to_be_focused()
    print('PASS region, rank, window, ADC, stale response, HTTP, malformed state, Retry and focus')


def run(evidence, native_zoom):
    measurements = {}
    if evidence:
        (evidence / 'candidate').mkdir(parents=True, exist_ok=True)
    with pages_target() as base, sync_playwright() as pw:
        browser = pw.chromium.launch()
        for width, height in VIEWPORTS:
            page = browser.new_page(viewport=dict(width=width, height=height), reduced_motion='reduce')
            exercise(page, base, evidence, measurements)
            page.close()
        page = browser.new_page(viewport=dict(width=375, height=812))
        transitions(page, base)
        page.evaluate("""() => {
          const nodes = [...document.querySelectorAll('body *')].filter(e => e instanceof HTMLElement);
          const sizes = nodes.map(e => parseFloat(getComputedStyle(e).fontSize));
          nodes.forEach((e, i) => e.style.fontSize = sizes[i] * 2 + 'px');
        }""")
        page.locator('.competitive-state button').focus()
        record(page, 'text-200-unavailable-375x812', evidence, measurements)
        browser.close()
        if native_zoom:
            extension = REFERENCE / 'research/zoom-extension'
            with tempfile.TemporaryDirectory() as profile:
                context = pw.chromium.launch_persistent_context(
                    profile, channel='chromium', viewport=dict(width=1366, height=768),
                    args=[f'--disable-extensions-except={extension}', f'--load-extension={extension}'])
                page = context.pages[0]
                attach(page)
                page.goto(base + URL)
                action = assert_guidance(page, 'oracle_unavailable')
                worker = context.service_workers[0] if context.service_workers else context.wait_for_event('serviceworker')
                worker.evaluate("""async url => {
                    const tab = (await chrome.tabs.query({})).find(t => t.url === url);
                    await chrome.tabs.setZoom(tab.id, 2);
                }""", page.url)
                page.wait_for_function('innerWidth === 683')
                action.focus()
                record(page, 'native-zoom-200-unavailable-1366x768', evidence, measurements)
                context.close()
        print('PASS text enlargement and requested zoom checks')
    if evidence:
        (evidence / 'measurements.json').write_text(json.dumps(measurements, indent=2) + '\n')


if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--evidence', type=Path)
    parser.add_argument('--native-zoom', action='store_true')
    args = parser.parse_args()
    run(args.evidence, args.native_zoom)
