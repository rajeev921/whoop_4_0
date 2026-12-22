"""Private offline browser tests on a simulated archive. No real BLE writes."""
from datetime import datetime
import math
from pathlib import Path
import tempfile
import threading
import time
import sys
from playwright.sync_api import sync_playwright

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import alarm4
import archive
import lab
import logbook
import protocol
import coach


def night_preview(browser, url):
    """Render a populated synthetic night with an explicit signal gap."""
    page = browser.new_page(viewport=dict(width=1280, height=1040))
    page.add_init_script("""{
        const timer=window.setInterval;
        window.setInterval=(fn,ms,...a)=>{
            if(ms===30000)window.refreshCoach=fn;
            return timer(fn,ms,...a);
        };
    }""")

    def fixture(route):
        report = route.fetch().json()
        day = report['today']
        night = day['sleep']
        start = night['start']
        periods = [('Awake', 15), ('Light', 25), ('Deep', 50), ('Light', 30), ('REM', 15),
                   ('Light', 40), ('Deep', 45), ('REM', 20), ('Awake', 15), ('Light', 50),
                   ('REM', 25), ('Light', 40), ('Deep', 25), ('Light', 30), ('REM', 30),
                   ('Light', 10), ('Awake', 15)]
        at, stages = start, []
        minutes = dict.fromkeys(night['minutes'], 0)
        for label, length in periods:
            stages.append([at, at + length * 60, label])
            minutes[label] += length
            at += length * 60
        assert at == start + 480 * 60
        night.update(end=at, minutes=minutes, covered=480, asleep=435, performance=91,
                     complete=True, stages=stages, source='detected', confidence='moderate',
                     reason='Quiet interval bounded by higher pulse and movement',
                     coveragePct=100, motionCoveragePct=87.5,
                     rawCoverage=dict(start=start, total=28800, seconds=25200, longestGap=3600,
                                      gapStart=start + 10800, bins=[100]*18 + [0]*6 + [100]*24))
        day.update(hrv=44, rhr=56, resp=14.5, recovery=67, recoverySource='Pixel',
                   recoveryDrivers=dict(rest=dict(delta=20,impact=.3)))
        report.update(stress=0.6)
        previous = dict(night, source='planned', covered=0, complete=False, performance=None,
                        stages=[], reason='Short rest detected.', confidence=None,
                        episodes=[dict(kind='nap', start=at+3600, end=at+9000)])
        report['sleepHistory'] = [dict(date=report['days'][-2]['date'], sleep=previous)]
        split = dict(night, totalAsleep=465, extraAsleep=30, totalPerformance=97,
                     episodes=[dict(kind='nap', start=at+3600, end=at+6300, covered=44,
                                    complete=True, asleep=30,
                                    stages=[[at+3600, at+5400, 'Light'],
                                            [at+5400, at+6240, 'Awake']])])
        report['sleepHistory'].insert(0, dict(date=report['days'][-3]['date'], sleep=split))
        report['pixelCheck'] = dict(build=34, received=at, asOf=at, radio=1, retry=0,
                                    days=[dict(date=day['date'], start=at-28800, end=at-7200,
                                               macMotionMin=45, eligible=True, recovery=67,
                                               episodes=[dict(start=at-5400, end=at-1800, restMin=51)])])
        report['current'].update(hr=74, hrv=41, resp=15)
        day['training'].update(cardio=32, observed=19200)
        for row, hrv in zip(report['days'], [38, 34, 41, 32, 35, 40, 43, 35, None, 41, 37, 48, 38, 44]):
            row['hrv'] = hrv
        route.fulfill(json=report)

    page.route('**/api/coach', fixture)
    page.goto(url)
    page.locator('#coachScores .tile').first.wait_for()
    page.evaluate("document.getElementById('dayStamp').textContent='Simulation · Mac'")
    assert '87.5% paired' in page.locator('#nightBand').inner_text()
    assert page.locator('#nightBand .signal-strip i').count() == 48
    assert page.locator('#coachHistory .absent').count() == 1
    if len(sys.argv) > 1:
        page.locator('#daily').screenshot(path=sys.argv[1] + '/coach-preview.png')
    page.locator('#nightBand .night-link').click()
    assert page.locator('#coachNight svg rect').count() == 17
    assert page.locator('#coachNight .sleep-key span').all_text_contents() == [
        'Awake', 'REM', 'Light', 'Deep']
    if len(sys.argv) > 1:
        page.locator('#daily').screenshot(path=sys.argv[1] + '/sleep-preview.png')
    page.locator('#pairedCheck summary').click()
    assert 'Pixel build 34' in page.locator('#pairedSummary').inner_text()
    assert '51m quiet' in page.locator('#pairedRows').inner_text()
    assert 'Pixel · out of 100' in page.locator('#coachScores').text_content()
    assert 'Mac sleep' in page.locator('#pairedRows').inner_text()
    assert '* · 67' in page.locator('#pairedRows').inner_text()
    page.locator('#pairedCheck summary').click()
    earlier = page.locator('#sleepList button').nth(1)
    assert 'Possible nap' in earlier.inner_text()
    earlier.click()
    assert '1h 30m' in page.locator('#restSummary').inner_text()
    assert 'No main sleep confirmed' in page.locator('#restSummary').inner_text()
    assert page.locator('#coachNight svg rect').count() == 0
    with page.expect_response('**/api/alarm'):
        page.evaluate("window.refreshCoach()")
    assert earlier.get_attribute('aria-pressed') == 'true'
    assert '1h 30m' in page.locator('#restSummary').inner_text()
    split = page.locator('#sleepList button').nth(2)
    assert '7h 45m' in split.inner_text()
    split.click()
    assert '7h 45m estimated sleep' in page.locator('#restSummary').inner_text()
    assert '14 min awake' in page.locator('.rest-extra').inner_text()
    assert '1 min unclassified' in page.locator('.rest-extra').inner_text()
    assert page.locator('#coachNight svg').count() == 2
    assert page.locator('#coachNight svg').nth(1).locator('rect').count() == 2
    page.locator('#coachNav button').first.click()
    page.locator('#nightBand .night-link').click()
    assert page.locator('#sleepList button').first.get_attribute('aria-pressed') == 'true'
    assert page.locator('#coachNight svg rect').count() == 17
    page.close()


def baseline_preview(browser, url):
    page = browser.new_page(viewport=dict(width=375, height=812))

    def fixture(route):
        report = route.fetch().json()
        day = report['today']
        day.update(hrv=44, rhr=56, resp=14.5)
        day['sleep'].update(complete=True, performance=91)
        prior = [dict(hrv=41, rhr=55, resp=14, sleep=dict(complete=True, performance=85),
                      date=row['date']) for row in report['days'][-3:-1]]
        coach._daily_recovery(day, prior, report['now'])
        report['days'][-1].update(recovery=None, recoveryReason=day['recoveryReason'])
        route.fulfill(json=report)

    page.route('**/api/coach', fixture)
    page.goto(url)
    tile = page.locator('#coachScores .tile').first
    assert tile.locator('strong').inner_text() == 'Baseline ready'
    assert 'First score after the next qualifying night.' in tile.inner_text()
    assert not tile.locator('.meter').count()
    assert tile.evaluate('el => el.scrollWidth <= el.clientWidth')
    page.locator('#coachHistory [data-metric="recovery"]').click()
    assert '3 of 3 nights collected.' in page.locator('#coachHistory .lens-info').inner_text()
    page.close()


def active_selector_refresh(browser, url):
    """Adding or removing the sole activeMin on day 1 of 90 refreshes the Active min tab on 14D."""
    from datetime import date, timedelta
    page = browser.new_page(viewport=dict(width=1280, height=960))
    page.add_init_script("""
        const orig = window.setInterval;
        window._coachTimers = [];
        window.setInterval = (fn, ms, ...args) => {
            window._coachTimers.push({fn, ms});
            return orig(fn, ms, ...args);
        };
    """)
    oldest_active = [None]

    def fixture(route):
        report = route.fetch().json()
        end_d = date.fromisoformat(report['today']['date'])
        long_days = []
        for i in range(90):
            d_iso = (end_d - timedelta(days=89 - i)).isoformat()
            long_days.append(dict(
                date=d_iso, rhr=56, hrv=44, resp=14.5,
                recovery=72, recoveryReason=None, cardio=32, asleep=435,
                activeMin=oldest_active[0] if i == 0 else None,
            ))
        report['longDays'] = long_days
        route.fulfill(json=report)

    page.route('**/api/coach', fixture)
    page.goto(url)
    page.locator('#coachHistory [data-span="14"][aria-pressed="true"]').wait_for()
    assert page.locator('#coachHistory [data-metric="activeMin"]').count() == 0

    # Add activeMin only on the oldest of 90 days (outside 14D+7D history) and refresh in place.
    oldest_active[0] = 42
    with page.expect_response('**/api/coach'):
        page.evaluate("() => window._coachTimers.find(t => t.ms === 30000).fn()")
    page.locator('#coachHistory [data-metric="activeMin"]').wait_for()
    assert page.locator('#coachHistory [data-span="14"][aria-pressed="true"]').count() == 1

    # Select Active min, then remove that sole reading and refresh without changing span.
    page.locator('#coachHistory [data-metric="activeMin"]').click()
    assert page.locator('#coachHistory [data-metric="activeMin"][aria-pressed="true"]').count() == 1
    oldest_active[0] = None
    with page.expect_response('**/api/coach'):
        page.evaluate("() => window._coachTimers.find(t => t.ms === 30000).fn()")
    page.locator('#coachHistory [data-metric="activeMin"]').wait_for(state='detached')
    assert page.locator('#coachHistory [data-metric][aria-pressed="true"]').count() == 1
    page.locator('#coachScores [data-open-metric="stress"]').press('Enter')
    page.locator('#stressPane').wait_for()
    page.locator('#stressPane').evaluate("pane => pane.scrollIntoView({block:'start'})")
    scroll = page.evaluate('scrollY')
    with page.expect_response('**/api/alarm'):  # requested after rendering the new report
        page.evaluate("() => window._coachTimers.find(t => t.ms === 30000).fn()")
    assert page.locator('#stressPane').is_visible()
    assert page.locator('#coachScores').is_hidden()
    assert abs(page.evaluate('scrollY') - scroll) <= 1
    page.close()


def panes(page):
    page.locator('#daily').wait_for()
    assert 'unencrypted' in page.locator('#reportNotice').inner_text()
    assert 'Weekly trends' in page.locator('#coachNav').inner_text()
    assert 'Recovery estimate' in page.locator('#coachScores').inner_text()
    assert 'SpO₂ · manual entry only' in page.locator('#coachVitals').inner_text()
    assert 'Thermal signal · uncalibrated' in page.locator('#coachVitals').inner_text()
    assert 'clinical monitoring' in page.locator('#daily').inner_text()
    assert page.locator('#coachHistory .lens-bars button').count() == 14
    page.locator('#coachHistory [data-metric="recovery"]').click()
    page.locator('#coachHistory .lens-bars button').first.click()
    assert 'Insufficient' in page.locator('#coachHistory .lens-info').inner_text()
    assert page.locator('#nightBand .signal-strip i').count() in (0, 48)
    page.locator('#nightBand .night-link').click()
    assert page.locator('#sleepPane').is_visible()
    for i in (0, 1, 2, 3, 4, 0, 4):
        name = ('overview', 'sleep', 'train', 'stress', 'week')[i]
        tab = page.locator('#coachNav button').nth(i)
        tab.click()
        pane = page.locator('#'+name+'Pane')
        pane.wait_for()
        assert tab.get_attribute('aria-controls') == name+'Pane'
        assert tab.get_attribute('aria-pressed') == 'true'
        assert page.locator('#coachTitle').inner_text() == tab.inner_text()
        assert page.locator('#coachScores').is_visible() == (i == 0)
        assert page.locator('#daily > [id$="Pane"]:visible').count() == 1
        # A visible element can still be below the fold. Each selected view
        # must begin just under the tabs and leave enough room to read it.
        assert pane.evaluate("""p => {
            const nav = document.getElementById('coachNav').getBoundingClientRect();
            const top = p.getBoundingClientRect().top;
            return top >= nav.bottom && top <= nav.bottom + 64 && top <= innerHeight - 150;
        }"""), name
        if name == 'sleep':
            assert 'Accuracy on this strap is unknown' in page.locator('#coachNight').inner_text()
            refs = page.locator('#sleepCredit a')
            assert refs.count() == 2
            assert refs.first.get_attribute('href') == 'https://physionet.org/content/sleep-accel/1.0.0/'
            assert refs.last.get_attribute('href') == 'https://opendatacommons.org/licenses/by/1-0/'
            assert all('noreferrer' in ref.get_attribute('rel') for ref in refs.all())
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), name
        assert 'NaN' not in page.locator('#daily').inner_text()
    assert page.locator('#coachWeek tbody tr').count() == 9
    page.locator('#coachNav button').nth(3).click()
    page.locator('#breathStart').click()
    assert 'Breathe' in page.locator('#breathWord').inner_text()
    page.locator('#breathStart').click()


def verify(browser, folder):
    store = archive.Archive(folder/'db','demo')
    now = int(time.time())
    for i in range(600):
        store.add(protocol.HR,bytes([16,70+i%8,0,4]),now-600+i)
    store.db.commit()
    alarm = alarm4.Alarm()
    server = lab.server(store.path, dict(station=True,state='Connected',firmware='41.17.4.0'),
                        0,'testing-secret',alarm=alarm)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    errors = []
    try:
        page = browser.new_page(viewport=dict(width=1366,height=768))
        page.on('pageerror',lambda e: errors.append(str(e)))
        page.set_default_timeout(10000)
        page.goto('http://127.0.0.1:'+str(server.server_port)+'/monitor#testing-secret')
        page.locator('#coachScores .tile').first.wait_for()
        assert 'filtered RMSSD' in page.locator('#coachVitals').inner_text()
        night_preview(browser, page.url.split('#')[0] + '#testing-secret')
        baseline_preview(browser, page.url.split('#')[0] + '#testing-secret')
        active_selector_refresh(browser, page.url.split('#')[0] + '#testing-secret')
        panes(page)
        page.locator('#coachNav button').nth(2).click()
        options=page.locator('#catalog option').all_text_contents()
        activities=page.eval_on_selector_all('#catalog option','e=>e.map(a=>a.value)')
        assert len(set(activities))>=145
        page.locator('#repcounter').click()
        page.evaluate("""() => {for(let j=0;j<3;j++)
            window.setMotion({t:Date.now()/1000+j+.1,wave:{wx:Array.from({length:100},(_,i)=>i<50?80:-80),
             wy:Array(100).fill(0),wz:Array(100).fill(0)}})}""")
        page.locator('#repcounter').click()
        assert page.locator('#reps').input_value() == '3'
        for key,value in dict(activity='Squat',duration='10',effort='7',weight='40').items():
            page.locator('#'+key).fill(value)
        page.locator('#workout .affirm').click()
        page.get_by_text('120 kg',exact=True).wait_for()
        page.locator('#maxHR').fill('186')
        with page.expect_response('**/api/coach') as _:
            page.locator('#hrForm button').click()
        page.locator('#coachNav button').nth(1).click()
        page.locator('#planWake').fill('08:15')
        with page.expect_response('**/api/coach') as _:
            page.locator('#sleepPlan button').click()
        prefs=logbook.read(store.db)['settings']['value']
        assert prefs['alarm']=='08:15' and prefs['maxHR']==186
        assert not alarm.view()['pending']
        page.locator('#sleepPane summary', has_text='Silent strap alarm').click()
        page.locator('#wakeTime').fill(datetime.fromtimestamp(now+3600).strftime('%Y-%m-%dT%H:%M'))
        page.once('dialog',lambda dialog:dialog.accept())
        with page.expect_response('**/api/alarm') as _:
            page.locator('#wakeForm .affirm').click()
        assert alarm.view()['pending']
        with page.expect_download() as downloaded:
            page.locator('#portable').click()
        assert 'unencrypted report' in page.locator('#downloadMsg').inner_text()
        output=folder/'snapshot.html'
        downloaded.value.save_as(output)
        assert 'testing-secret' not in output.read_text()
        page.close()
        mobile=browser.new_page(viewport={'width':375,'height':812},is_mobile=True)
        mobile.on('pageerror',lambda e:errors.append(str(e)))
        network=[]
        mobile.on('request',lambda r:network.append(r.resource_type))
        mobile.context.set_offline(True)
        mobile.goto(output.as_uri())
        panes(mobile)
        assert len(network)==1 and not errors, (network,errors)
        assert not mobile.locator('#workout').is_visible()
        assert not mobile.locator('#wakeForm').is_visible()
        print('Five views,',len(set(activities)),'activities, 3 simulated reps, 120 kg volume, wake settings, simulated alarm, offline 375 px OK')
    finally:
        server.shutdown()
        server.server_close()
        store.close()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as test, sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome',headless=True)
        try:
            verify(browser, Path(test))
        finally:
            browser.close()
