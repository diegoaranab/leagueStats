"""Fixture browser regression. Run with the scraper's Python/Playwright dependencies.

Start `npm start -- --port 4210` in apps/web, then from the repo root run:
PYTHONPATH=tools/scraper/src python3 apps/web/tests/teamplay_bans_browser.py
No scraping or public dataset writes are performed.
"""
import re
import os
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright, expect
from loltee_scraper.build_teamplay import build_teamplay_dataset
from loltee_scraper.oracle_teamplay import OracleRoleStats, OracleChampionStats, OracleTeamplaySnapshot

LANES = {"top": "Top", "jungle": "Jungle", "middle": "Mid", "bottom": "ADC", "support": "Support"}
BASE = os.environ.get("TEAMPLAY_TEST_URL", "http://127.0.0.1:4210")


def fixture(context):
    data, roles, stats = {}, {}, {}
    for lane in LANES:
        data[lane] = []
        for i, name in enumerate(["Ahri", "Lux", "Annie", "Veigar", "Zed"]):
            name = name + lane + context
            data[lane].append(dict(
                name=name, lane=lane, rank=i + 1, filtered_rank=i + 1, tier="S",
                pbi=[-1000, 0, 10, 100, 100][i], difficulty=["hard", "easy", "medium", "easy", "hard"][i],
                difficulty_order=[3, 1, 2, 1, 3][i], win_rate=50 + i, pick_rate=5 - i,
                icon_url="data:image/svg+xml,<svg xmlns='http://www.w3.org/2000/svg' width='42' height='42'><rect width='42' height='42' fill='teal'/></svg>",
            ))
            roles[(name.lower(), lane)] = OracleRoleStats(10, 0.5, 5, 50, 20, 1, [1, 0.8, 0, 0, 0][i])
            stats[name.lower()] = OracleChampionStats(10 if i < 2 else 0, 0, 1, 10)
    solo = dict(meta=dict(warnings=[], failed_lanes=[], is_partial=False), data=data)
    snapshot = OracleTeamplaySnapshot([], [], 20, roles, stats,
                                     dict.fromkeys(LANES, 1), dict.fromkeys(LANES, 1), 1, False, [], 0, 0)
    team = build_teamplay_dataset(solo_dataset=solo, pro_snapshot=snapshot, region="na", tier="gold", window="7d")
    return solo, team


def run():
    with sync_playwright() as pw:
        browser = pw.chromium.launch(headless=True)
        page = browser.new_page()
        errors = []
        page.on("pageerror", lambda error: errors.append(str(error)))
        page.on("console", lambda message: errors.append(message.text) if message.type == "error" else None)

        def serve(route):
            path = urlparse(route.request.url).path
            context = ''.join(path.rsplit('/', 3)[-3:]).replace('.json', '').replace('7d', 'week').replace('14d', 'fortnight')
            solo, team = fixture(context)
            route.fulfill(json=team if '/teamplay/' in path else solo)

        page.route("**/data/**/*.json", serve)

        def expected(mode, lane="top", context="nagoldweek"):
            names = ["Ahri", "Lux", "Annie"] if mode == "teamplay" else ["Veigar", "Zed", "Annie"]
            return [n + lane + context for n in names]

        def strip(names):
            expect(page.locator('.ban-item__name')).to_have_text(names)

        def select(label, option):
            inline = label in ('Sort by', 'Difficulty')
            if not inline:
                page.get_by_role('button', name='Filters', exact=True).click()
            controls = page.locator('.ranking-filters') if inline else page.get_by_role('dialog')
            controls.get_by_role('combobox', name=label, exact=True).click()
            page.get_by_role('option', name=option, exact=True).click()
            # Reopening the same select during its exit animation targets the outgoing panel.
            expect(page.locator('.cdk-overlay-pane [role="listbox"]')).to_have_count(0)
            if not inline:
                page.get_by_role('button', name='Close filters').click()

        for width, height in [(320, 568), (390, 844), (844, 390), (1366, 768), (1920, 1080)]:
            page.set_viewport_size(dict(width=width, height=height))
            for mode in ["teamplay", "solo"]:
                page.goto(f"{BASE}/results?mode={mode}&region=na&tier=gold&window=7d&lane=top&sort=ban_priority")
                strip(expected(mode))
                expect(page.locator('app-recommendation-spotlight')).to_have_count(0)
                canonical = page.locator('.picks-list .champion-card--canonical')
                expect(canonical).to_have_count(1)
                expect(canonical.locator('.canonical-label')).to_have_text('Top recommendation')
                canonical_name = canonical.locator('h3').inner_text()
                expect(page.locator('.picks-list app-champion-card h3').filter(has_text=canonical_name)).to_have_count(1)
                expect(page.locator('.picks-list .sort-evidence').first).to_contain_text('Ban priority')
                assert page.evaluate("document.querySelector('.picks').compareDocumentPosition(document.querySelector('app-recommended-bans')) & Node.DOCUMENT_POSITION_FOLLOWING")
                if mode == 'teamplay':
                    assert page.evaluate("document.querySelector('.picks').compareDocumentPosition(document.querySelector('app-easy-clash-lineup')) & Node.DOCUMENT_POSITION_FOLLOWING")
                expect(page.locator('app-champion-card h3').first).to_have_text(expected(mode)[0])
                select('Sort by', 'Win rate')
                expect(page.locator('.picks-list .champion-card--canonical h3')).to_have_text(canonical_name)
                expect(page.locator('.picks-list .stat').filter(has_text='Win rate').first).to_be_visible() if mode == 'solo' else expect(page.locator('.picks-list .sort-evidence').first).to_contain_text('Win rate')
                strip(expected(mode))
                select('Difficulty', 'Easy')
                strip(expected(mode))
                expect(page.locator('app-champion-card')).to_have_count(2)
                select('Difficulty', 'All levels')
                select('Sort by', 'Ban priority')
                for lane, label in LANES.items():
                    page.locator('mat-button-toggle').filter(has=page.locator('.lane-label', has_text=label)).click()
                    strip(expected(mode, lane))
                    expect(page.locator('app-champion-card h3').first).to_have_text(expected(mode, lane)[0])
                card = page.locator('app-champion-card').first
                card.get_by_role('button', name='More details').click()
                expect(card.locator('.secondary-row div').filter(has_text='Ban priority')).to_contain_text('#1')
                assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), (width, mode, 'overflow')
                assert page.locator('.ban-item').count() == 3
                page.screenshot(path=f"/tmp/teamplay-bans-{mode}-{width}x{height}.png")
            print(f"PASS {width}x{height}: both modes, all lanes, sorts, difficulty, cards, overflow")

        # Context controls load their corresponding full lane datasets.
        page.goto(f"{BASE}/results?mode=teamplay&region=na&tier=gold&window=7d&lane=top&sort=ban_priority")
        strip(expected('teamplay'))
        tooltip_text = 'Difficulty is relative to the selected mode, rank, region, window, and lane pool.'
        page.get_by_role('button', name='Filters', exact=True).click()
        page.get_by_role('button', name='About difficulty').click()
        expect(page.get_by_text(tooltip_text)).to_be_visible()
        page.get_by_role('button', name='Close filters').click()
        select('Region', 'Latin America North')
        strip(expected('teamplay', context='langoldweek'))
        select('Rank', 'Silver')
        strip(expected('teamplay', context='lansilverweek'))
        select('Window', 'Last 14 days')
        strip(expected('teamplay', context='lansilverfortnight'))
        # Switch modes through the actual mode control, then restore Solo ban sorting.
        page.get_by_role('button', name='Filters', exact=True).click()
        page.locator('app-filter-bar:visible app-mode-selector').get_by_role('button', name='Solo Queue', exact=False).click()
        page.get_by_role('button', name='Close filters').click()
        strip(expected('solo', context='lansilverfortnight'))
        select('Sort by', 'Ban priority')
        expect(page.locator('app-champion-card h3').first).to_have_text(expected('solo', context='lansilverfortnight')[0])

        # Small eligible pools and older data without ranks are safe.
        solo, team = fixture('small')
        team['data']['top'] = sorted(team['data']['top'], key=lambda c: c['teamplay_ban_rank'])[:2]
        page.unroute("**/data/**/*.json")
        page.route("**/data/**/*.json", lambda route: route.fulfill(json=team))
        page.goto(f"{BASE}/results?mode=teamplay&region=na&tier=gold&window=7d&lane=top&sort=ban_priority")
        expect(page.locator('.ban-item')).to_have_count(2)
        for c in team['data']['top']:
            del c['teamplay_ban_rank']
        page.reload()
        expect(page.locator('.recommended-bans__empty')).to_be_visible()
        assert not errors, errors
        print('PASS context changes, mode switching, small/legacy pools; no browser errors')
        browser.close()


if __name__ == '__main__':
    run()
