"""Radio-free test for the shared Android and local browser dashboard."""
from pathlib import Path
import sys
import tempfile

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import archive
import coach
import lab
from mobile import shell


def synthetic(folder):
    store = archive.Archive(folder / 'demo.sqlite', 'demo')
    try:
        lab.make_demo(store, n=600)
        report = lab.api(store.db, '/api/monitor', {'span': '21600'}, {})
        report['coach'] = coach.summary(store.db, now=report['now'])
        report['optical'] = {
            't': report['now'] - 1,
            'wave': {k: list(range(50)) for k in 'ABCD'},
        }
        report['voltage'] = dict(n=1, low=3980, high=3980, median=3980,
                                 points=[[report['now'] - 1, 3980]])
        report['coach']['sessions'] = [
            {'name': '<img src="bad" onerror="alert(1)">', 'minutes': 1},
        ]
        return report
    finally:
        store.close()


def check_view(page, active):
    for name in ('Health', 'Sensor'):
        selected = name == active
        tab = page.get_by_role('tab', name=name, exact=True)
        assert tab.is_visible()
        assert tab.get_attribute('aria-selected') == str(selected).lower()
        assert page.locator('#' + name.lower() + 'Panel').is_visible() == selected


def switch(page, name):
    page.get_by_role('tab', name=name, exact=True).click()
    check_view(page, name)
    assert page.title() == 'Strap Lab · ' + name


def check_health(page):
    text = page.locator('body').inner_text().lower()
    for label in ('battery', 'sensor coverage', 'packet inventory', 'raw pairs',
                  'motion + optical', 'thermal signal', 'sync & drive', 'unsent'):
        assert label not in text, label
    assert not page.locator('.signal-strip:visible').count()


def verify_report_views(page, report):
    """Keep distinct selections and live data when changing dashboards."""
    check_view(page, 'Health')
    check_health(page)
    assert page.locator('#night').is_visible()
    assert page.locator('#scopeTitle').is_visible()
    assert page.locator('#tabs [data-key="hr"]').is_visible()
    assert not page.locator('[data-key="battery"]').is_visible()
    assert page.locator('#phoneReport .archiveTitle').inner_text() == 'Mac archive · 6h'
    assert not page.evaluate('d => strapUpdate({...d, voltage:{...d.voltage, points:[]}})', report)
    check_view(page, 'Health')
    assert page.evaluate('d => strapUpdate(d)', report)
    page.locator('#tabs [data-key="rr"]').click()
    assert page.locator('svg[aria-label="Beat intervals over time"]').is_visible()
    page.evaluate('scrollTo(0, document.documentElement.scrollHeight)')
    assert page.evaluate('scrollY > 0')
    assert abs(page.locator('#viewTabs').bounding_box()['y']) <= 1
    switch(page, 'Sensor')
    assert page.locator('#sensorReport .archiveTitle').inner_text() == 'Mac archive · 6h'
    for selector in ('#inventory', '#pairs', '#battery', '#phoneLink',
                     '#phoneLast', '#phoneSynced', '#phoneMessage'):
        assert page.locator(selector).is_visible(), selector
    assert page.locator('#sensorPanel .signal-strip:visible').count() >= 1
    assert not page.locator('#night').is_visible()
    assert not page.locator('#scopeTitle').is_visible()
    assert not page.locator('[data-key="hr"]').is_visible()
    assert not page.locator('[data-key="rr"]').is_visible()
    for key, title in (('battery', 'Battery'), ('thermal', 'Thermal · raw'),
                       ('voltage', 'Voltage')):
        page.locator(f'[data-key="{key}"]').click()
        assert page.locator(f'svg[aria-label="{title} over time"]').is_visible()
    switch(page, 'Health')
    assert page.locator('svg[aria-label="Beat intervals over time"]').is_visible()
    switch(page, 'Sensor')
    assert page.locator('svg[aria-label="Voltage over time"]').is_visible()
    assert page.evaluate('d => strapUpdate(d)', report)
    check_view(page, 'Sensor')
    assert page.locator('svg[aria-label="Voltage over time"]').is_visible()
    # A shorter reporting window may have no voltage or thermal readings.
    assert page.evaluate('d => strapUpdate({...d, voltage:null, thermal:null})', report)
    check_view(page, 'Sensor')
    assert page.locator('svg[aria-label="Battery over time"]').is_visible()
    assert not page.locator('[data-key="voltage"]').is_visible()
    assert not page.locator('[data-key="thermal"]').is_visible()
    assert page.evaluate('d => strapUpdate(d)', report)
    switch(page, 'Health')
    assert page.locator('svg[aria-label="Beat intervals over time"]').is_visible()
    page.locator('#tabs [data-key="hr"]').click()


def verify_burst_cards(page):
    """Local observations drive the Sensor numbers even without a Mac."""
    switch(page, 'Sensor')
    page.evaluate("""() => {
        strapDirect(true);
        const now = Math.floor(Date.now()/1000);
        Date.now = () => now*1000;
        strapBurst({kind:'motion', t:now-7, wave:{ax:Array(100).fill(1)}});
        strapBurst({kind:'optical', t:now-5, wave:{A:[],B:[],C:Array(50).fill(10)}});
    }""")
    assert page.locator('#motionRate').inner_text() == '100'
    assert page.locator('#motionUnit').inner_text() == 'samples · X'
    assert page.locator('#opticalRate').inner_text() == '50'
    assert page.locator('#opticalUnit').inner_text() == 'samples · C'
    assert 'Latest packet' in page.locator('#rateSource').inner_text()
    assert page.evaluate("""() => {
        const now = Date.now()/1000;
        for (let i=1;i<=5;i++) {
            strapBurst({kind:'motion', t:now-7+i*1.4, wave:{ax:Array(100).fill(2)}});
            strapBurst({kind:'optical', t:now-5+i, wave:{C:Array(50).fill(3)}});
        }
        return !strapBurst({kind:'optical', t:now, wave:{C:Array(50).fill(3)}});
    }""")
    # 500 values received over 7 s, independent of the nominal sensor rate.
    assert page.locator('#motionRate').inner_text() == '71.4'
    assert page.locator('#opticalRate').inner_text() == '50'
    assert page.locator('#opticalUnit').inner_text() == 'samples/s · C'
    assert 'Received averages' in page.locator('#rateSource').inner_text()
    # A short gap still leaves a valid, dated delivery average. Never
    # relabel it as a packet count just because the next callback is late.
    page.evaluate("""() => {
        const now = Date.now();
        Date.now = () => now + 4000;
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    assert page.locator('#opticalUnit').inner_text() == 'samples/s · C'
    assert page.locator('#motionRate').inner_text() == '71.4'
    page.evaluate("""() => {
        const now=Date.now()/1000;
        Date.now=()=>(now+1)*1000;
        strapBurst({kind:'optical',t:now+1,wave:{B:[8,9,10]}});
    }""")
    assert page.locator('#opticalRate').inner_text() == '3'
    assert page.locator('#opticalUnit').inner_text() == 'samples · B'
    page.evaluate("""() => {
        const now=Date.now();
        Date.now=()=>now+9000;
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    assert page.locator('#motionRate').inner_text() == '—'
    assert page.locator('#opticalRate').inner_text() == '3'
    assert page.locator('#pixelSignals .fresh').count() == 1
    page.evaluate("""() => {
        strapDirect(false);
        Date.now=()=>performance.timeOrigin+performance.now();
    }""")
    assert page.locator('#opticalRate').inner_text() == '—'
    assert page.locator('#rateSource').is_hidden()
    switch(page, 'Health')


def verify_phone_history(page):
    """Reopen with just the phone DB, including an overnight backfill."""
    page.evaluate("""() => {
        const now = Math.floor(Date.now()/1000);
        Date.now = () => now*1000;
        window.night = {
            now, start:now-86400, end:now, span:86400,
            lastPulse:{t:now-7200,bpm:58,source:'history'},
            historyStatus:'Verified 2 batches <img src="bad">',
            hr:{median:61,points:[[now-21800,63],[now-21600,60],[now-7201,61]]}
        };
        strapLocal(night);
    }""")
    assert not page.locator('#phoneEmpty').is_visible()
    assert not page.locator('#phoneReport').is_visible()
    assert page.locator('#directHR').inner_text() == '58'
    assert page.locator('#directState').inner_text() == 'Stale · Strap history'
    assert '2h ago' in page.locator('#directNote').inner_text()
    assert 'Phone history · 24h' in page.locator('#localPulseChart').inner_text()
    assert page.locator('#localPulseChart circle').count() == 1
    assert 'Verified 2 batches' not in page.locator('body').inner_text()
    page.set_viewport_size({'width': 320, 'height': 820})
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    assert not page.evaluate('strapPulse(77, [], null, Date.now())')
    assert not page.evaluate("strapBurst({kind:'motion',t:night.now,wave:{ax:[1,2]}})")
    switch(page, 'Sensor')
    assert 'Verified 2 batches' in page.locator('#syncCards').inner_text()
    assert page.locator('#syncCards img').count() == 0
    assert page.locator('#strapState').inner_text() == 'Recording off'
    page.locator('#privacy summary').click()
    assert 'Sync Mac' in page.locator('#privacy').inner_text()
    assert 'before acknowledging' in page.locator('#privacy').inner_text()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.locator('#privacy summary').click()
    page.set_viewport_size({'width': 375, 'height': 820})
    switch(page, 'Health')
    page.evaluate("""() => {
        strapDirect(true);
        strapLocal({...night, lastPulse:{t:night.now-3,bpm:71,source:'pixel'}});
    }""")
    assert page.locator('#directHR').inner_text() == '71'
    assert page.locator('#directState').inner_text() == 'Last · Pixel'
    assert '3s ago' in page.locator('#directNote').inner_text()
    assert page.locator('#directRR').inner_text() == '—'
    assert not page.locator('#directSpark').is_visible()
    assert page.evaluate("""() => strapLocal({
        ...night, lastPulse:{t:night.now-1,bpm:79,source:'mac'}
    })""")
    assert page.locator('#directState').inner_text() == 'Last · Mac'
    assert page.locator('#directHR').inner_text() == '79'
    # Invalid or future rows cannot simulate a recent saved pulse.
    for offset, bpm in ((-1, 0), (600, 78)):
        assert page.evaluate("""([offset,bpm]) => strapLocal({
            ...night, lastPulse:{t:night.now+offset,bpm,source:'pixel'}
        })""", [offset, bpm])
        assert page.locator('#directHR').inner_text() == '61'
        assert page.locator('#directState').inner_text() == 'Stale · Phone history'
    page.evaluate("""() => {
        strapLocal({span:300,hr:{points:[]}});
        Date.now = () => performance.timeOrigin + performance.now();
    }""")
    assert 'No pulse saved' in page.locator('#pixelCards').inner_text()
    assert page.locator('#directHR').inner_text() == '—'


def verify_freshness(page, report):
    """A recent Mac archive must never suppress phone history or imply live BLE."""
    assert page.evaluate("""d => {
        const year = new Date(d.now * 1000).getUTCFullYear() + 1;
        window.testNow = Date.UTC(year, 11, 13, 22, 5) / 1000;
        Date.now = () => testNow * 1000;
        window.testArchive = age => strapUpdate({
            ...d, demo:false, now:testNow, start:testNow-300, end:testNow,
            latest:testNow, battery:{n:1, points:[[testNow, 88]], low:88, high:88, median:88},
            hr:age == null ? {n:0, points:[]} :
                {n:1, points:[[testNow-age, 69]], low:69, high:69, median:69}
        });
        window.testChart = ages => strapLocal({
            now:testNow, start:testNow-300, end:testNow, span:300,
            hr:{median:72,points:ages.map((s,i)=>[testNow-s,72+i])}
        });
        strapStatus('Mac connected',true);
        strapDirect(true);
        return testArchive(240) && testChart([31,16,1]) &&
            strapPulse(76,[],null,Date.now());
    }""", report)
    chart = page.locator('#pixelCards .loc-chart')
    assert not page.evaluate('strapMacCurrent()')
    assert page.locator('#phoneAge').inner_text() == 'No recent pulse'
    assert 'Last pulse' in page.locator('#phoneLast').inner_text()
    assert page.locator('#scopeTitle').text_content() == 'Last recorded pulse'
    assert page.locator('#pulseNow').text_content() == '—'
    assert page.locator('#pulseZone').is_hidden()
    assert 'Last 69 bpm' in page.locator('#pulseState').text_content()
    assert chart.is_visible()
    assert chart.locator('circle').count() == 3
    assert chart.locator('path').count() == 0
    # A summary-only update must preserve the preceding chart in place,
    # with its own time window. A duration change must retire the old one.
    assert page.evaluate("""() => {
        const chart = document.querySelector('#localPulseChart');
        const sample = {span:300,now:testNow,activeMin:12,lastPulse:{t:testNow-1,bpm:72}};
        return strapLocal(sample) && chart===document.querySelector('#localPulseChart') &&
            strapLocal({...sample,span:3600}) && !document.querySelector('#localPulseChart') &&
            testChart([31,16,1]);
    }""")
    assert page.evaluate('testArchive(2) && strapMacCurrent()')
    assert page.locator('#phoneAge').inner_text() == 'Recent pulse'
    assert page.locator('#pulseNow').text_content() == '69'
    assert page.locator('#scopeTitle').text_content() == 'Latest Mac pulse'
    assert page.locator('#pulseZone').get_attribute('hidden') is None
    assert chart.is_visible()
    assert page.locator('#directState').inner_text() == 'Live · Pixel'
    assert page.evaluate('testNow += 7; testArchive(1)')
    assert page.locator('#directState').inner_text() == 'Last · Mac'
    assert page.locator('#directHR').inner_text() == '69'
    assert '1s ago' in page.locator('#directNote').inner_text()
    assert page.locator('#directRR').inner_text() == '—'
    assert page.evaluate('testChart([0])')
    assert page.locator('#directHR').inner_text() == '72'
    assert page.locator('#directState').inner_text() == 'Last · Phone history'
    page.evaluate("""() => {
        testNow += 30;
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    assert not page.evaluate('strapMacCurrent()')
    assert chart.is_visible()
    assert page.locator('#pulseZone').is_hidden()
    assert page.locator('#pulseNow').text_content() == '—'
    assert page.locator('#directState').inner_text() == 'Stale · Phone history'
    assert '30s ago' in page.locator('#directNote').inner_text()
    assert page.evaluate('testArchive(null) && testChart([1])')
    assert 'No pulse in this window' in page.locator('#phoneLast').inner_text()
    assert not page.evaluate('strapMacCurrent()')
    assert chart.locator('circle').count() == 1
    assert page.evaluate('testChart([60,59,25,2,1])')
    assert chart.locator('circle').count() == 1
    path = chart.locator('path').get_attribute('d')
    assert path.count('M') == 2 and path.count('L') == 2
    assert page.evaluate('testArchive(1) && strapMacCurrent()')
    page.evaluate("strapStatus('Offline',false)")
    assert not page.evaluate('strapMacCurrent()')
    assert chart.is_visible()
    page.evaluate("""() => {
        strapDirect(false);
        testChart([]);
        testNow += 7200;
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    assert page.locator('#phoneAge').inner_text() == 'Saved report'
    assert page.locator('#directState').inner_text() == 'Stale · Mac'
    assert page.locator('#directHR').inner_text() == '69'
    assert '2h ago' in page.locator('#directNote').inner_text()
    assert not page.evaluate('strapPulse(88, [], null, Date.now())')
    page.evaluate("testNow -= 7200; strapDirect(true)")
    # Keep one WebView open across a timezone and calendar day change.
    for zone, date, clock, night in (
            ('Europe/Berlin', '13 Dec', '23:05', '21:05–22:05'),
            ('Asia/Kolkata', '14 Dec', '03:35', '01:35–02:35')):
        assert page.evaluate("""zone => strapLocal({wellness:{
            zone, asOf:testNow, baselineNights:0, days:[{
                date:new Date(Date.now()).toLocaleDateString('sv-SE',{timeZone:zone}),
                start:testNow-7200, end:testNow-3600, restMin:60
            }]
        }})""", zone)
        assert date in page.locator('#localDate').text_content()
        assert clock in page.locator('#localAge').inner_text()
        assert night in page.locator('#nightContext').inner_text()
    assert page.evaluate("""() => {
        for (let i=0; i<3; i++) {
            testNow++;
            strapPulse(70+i, [], null, Date.now());
        }
        if (document.getElementById('directSpark').hidden) return false;
        testNow += 5200;
        return strapPulse(75, [], null, Date.now()) &&
            document.getElementById('directSpark').hidden;
    }""")


def verify_recovery_progress(page):
    """Keep the seven-day baseline for the next score distinct from today's score."""
    card = page.locator('#nightNumbers div').first
    note = page.locator('#nightContext')

    def show(**changes):
        assert page.evaluate("""changes => strapLocal({...snap,wellness:{...snap.wellness,
            days:[{...day,...changes}]}})""", changes)

    assert card.locator('b').inner_text() == 'Ready'
    assert card.locator('small').inner_text() == '3 of 3 nights'
    assert card.locator('.baseline .filled').count() == 3
    assert 'A score can appear after the next qualifying night.' in note.inner_text()
    assert '2/3' not in note.inner_text()
    show(baselineNights=1, nextBaselineNights=2)
    assert card.locator('b').inner_text() == 'Baseline'
    assert card.locator('small').inner_text() == '2 of 3 nights'
    assert card.locator('.baseline .filled').count() == 2
    assert 'This night counts' in note.inner_text()
    show(eligible=False, nextBaselineNights=2, hrv=None, recoveryReason='Only two HRV windows.')
    assert 'Only two HRV windows.' in note.inner_text()
    assert 'This night counts' not in note.inner_text()
    assert card.locator('.baseline .filled').count() == 2
    show(eligible=False, baselineNights=4, nextBaselineNights=4, provisional=True,
         recoveryReason='Rest end unconfirmed.')
    assert 'Rest end unconfirmed.' in note.inner_text()
    assert card.locator('b').inner_text() == 'Ready'
    assert card.locator('small').inner_text() == '3 of 3 nights'
    # A new valid night replaces an expiring reference instead of advancing the bar.
    show(nextBaselineNights=2)
    assert 'outside the next seven-day window' in note.inner_text()
    assert card.locator('.baseline .filled').count() == 2
    assert 'A score can appear' not in note.inner_text()
    # Older app reports provide only the count used to evaluate the current night.
    assert page.evaluate("""() => {
        const {nextBaselineNights, ...legacy} = day;
        return strapLocal({...snap,wellness:{...snap.wellness,days:[legacy]}});
    }""")
    assert '2 of 3 earlier nights' in card.inner_text()
    assert 'third qualifying night' in note.inner_text() and 'earlier nights' in note.inner_text()
    assert card.locator('.baseline .filled').count() == 2
    assert page.evaluate('strapLocal(snap)')
    assert card.locator('b').inner_text() == 'Ready'
    assert page.locator('#stressValue').inner_text() == '0.8 / 3'


def verify_offline_metrics(page, report):
    """Keep saved intervals, qualified windows and verification status distinct."""
    assert page.evaluate("""() => {
        window.nowSec=Date.UTC(2030,11,15,12,45)/1000;
        Date.now=()=>nowSec*1000;
        window.day={date:'2030-12-15',start:nowSec-12*3600,end:nowSec-5*3600,restMin:410,
            hrv:38.2,rhr:54,resp:13.6,eligible:true,baselineNights:2,nextBaselineNights:3,
            recoveryReason:'This night qualifies. 2/3 earlier qualifying nights.',cardio:28,observedMin:335,
            motionMin:185,historyMotionMin:60};
        window.snap={
            now:nowSec,lastPulse:{t:nowSec-2,bpm:78,source:'pixel'},
            lastRR:{t:nowSec-5400,v:825.5,source:'history'},
            lastHRV:{t:nowSec-5400,v:41.7,pairs:230},
            minPairs5m:60,pairs5m:4,hr5m:76,hr5mDelta:3,hrv5m:null,
            wellness:{asOf:nowSec,zone:'UTC',days:[day],lastStress:{t:nowSec-7200,v:0.8,source:'history'},
                stressReason:'Too much movement in the last 5 min.'},
            totalFrames:14000,verified:13000,unsent:900,dbMiB:26.3,
            driveStatus:'Drive uploaded · awaiting Mac restore check',
            retention:{rawFrames:3400,oldest:nowSec-94000,waiting:42,removed:600,uploaded:14000,
                uploadedAt:nowSec-240,checked:nowSec-42}};
        strapDirect(true);
        return strapLocal(snap) && strapPulse(79,[],88,Date.now());
    }""")
    check_health(page)
    assert page.locator('#directState').inner_text() == 'Live · Pixel'
    assert page.locator('#directRR').inner_text() == '825.5 ms'
    assert page.locator('#pixelRest').is_hidden()
    page.locator('#hubBar [data-hub=sleep]').click()
    assert page.evaluate("""() => strapLocal({...snap,wellness:{...snap.wellness,days:[
        {date:'2030-12-14',episodes:[{kind:'rest',start:nowSec-94000,end:nowSec-87000,restMin:100}]},
        {...day,confidence:'limited',breakMin:10,episodes:[
            {kind:'nap',start:nowSec-3600,end:nowSec,restMin:55}]}
    ]}})""")
    rests = page.locator('#pixelRest')
    assert rests.is_visible() and rests.locator('article').count() == 2
    content = rests.inner_text()
    for expected in ('Main rest', 'Possible nap', '11:45–12:45', 'limited evidence',
                     '10m active or unobserved', 'Separate rest'):
        assert expected in content, expected
    assert page.evaluate('strapLocal(snap)')
    assert 'Possible nap' not in rests.inner_text()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    page.locator('#hubBar [data-hub=today]').click()
    assert rests.is_hidden()
    assert page.locator('#rrTime').inner_text() == '1h ago'
    assert page.locator('#directHRV').inner_text() == '41.7 ms'
    assert page.locator('#hrvTime').inner_text() == 'Last estimate'
    note = page.locator('#intervalNote').inner_text()
    assert 'Strap history' in note and '11:10–11:15' in note and '4 of 60' in note
    assert page.locator('#stressValue').inner_text() == '0.8 / 3'
    note = page.locator('#stressNote').inner_text()
    assert '10:40–10:45' in note and 'Last estimate' in note and 'movement' in note
    assert 'Motion from strap history' in note
    verify_recovery_progress(page)
    assert page.locator('#direct .measures').inner_text().count('HRV') == 1
    for width in (320, 375, 800, 412):
        page.set_viewport_size({'width':width, 'height':920})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), width
        switch(page, 'Sensor')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), width
        status = page.locator('#syncCards').inner_text()
        assert '1h 0m from strap history' in page.locator('#restCoverage').inner_text()
        assert '92% verified' in status and '1,000 pending' in status
        assert 'Latest directly uploaded frame · 14,000' in status and '42' in status
        assert 'Last upload receipt · Sun 15 Dec · 12:41' in status
        assert '24h on Pixel' in status and '48h on Mac' in status
        assert page.locator('#syncCards progress').get_attribute('value') == '92'
        assert page.evaluate("""() => strapLocal({...snap,
            driveStatus:'Drive rate limit · HTTP 403',
            retention:{...snap.retention,uploaded:20,uploadedAt:null,retryAt:nowSec+130}})""")
        phone = page.locator('#syncCards .phone-drive.waiting')
        assert 'Next attempt at 12:47' in phone.inner_text()
        assert 'HTTP 403' in phone.inner_text() and 'Unverified frames stay local' in phone.inner_text()
        assert '% verified' not in phone.inner_text() and phone.locator('progress').count() == 0
        assert 'Last upload receipt' not in phone.inner_text()
        assert page.locator('#syncCards progress').get_attribute('value') == '92'
        assert page.evaluate('strapLocal(snap)')
        assert page.locator('#syncCards .waiting').count() == 0
        switch(page, 'Health')
    if len(sys.argv) > 3:
        page.screenshot(path=sys.argv[3])
        if len(sys.argv) > 4:
            switch(page, 'Sensor')
            page.screenshot(path=sys.argv[4])
            switch(page, 'Health')
    for offset in (None, 1000):
        page.evaluate("""offset => strapLocal({...snap,retention:{
            ...snap.retention,uploadedAt:offset == null ? null : nowSec+offset}})""", offset)
        assert 'Last upload receipt' not in page.locator('#syncCards').text_content()
    # A full mobile overview can tuck away the separate Mac report. Once
    # expanded, it must stay open across the next phone and Mac updates.
    assert page.evaluate('d => strapUpdate(d)', report)
    assert page.locator('#phoneReport > summary').is_visible()
    assert not page.locator('#scopeTitle').is_visible()
    page.locator('#jumpArchive').click()
    assert page.locator('#scopeTitle').is_visible()
    assert page.evaluate('d => strapLocal(snap) && strapUpdate(d)', report)
    assert page.locator('#scopeTitle').is_visible()
    assert not page.evaluate('strapLocal({...snap,now:nowSec-1})')
    # A true zero counts, and a valid rolling result wins over the older block.
    assert page.evaluate("""() => strapLocal({...snap,pairs5m:60,hrv5m:0,
        wellness:{...snap.wellness,stress:0,stressAt:nowSec,
            days:[{...day,baselineNights:3,nextBaselineNights:4,recovery:71}]}})""")
    assert page.locator('#directHRV').inner_text() == '0 ms'
    assert page.locator('#hrvTime').inner_text() == '60 pairs'
    assert page.locator('#stressValue').inner_text() == '0 / 3'
    assert 'Last estimate' not in page.locator('#stressNote').inner_text()
    assert '71' in page.locator('#nightNumbers').inner_text()
    assert 'out of 100' in page.locator('#nightNumbers').inner_text()
    assert 'A score can appear' not in page.locator('#nightContext').inner_text()
    assert page.locator('.baseline').count() == 0
    page.evaluate("""() => {
        nowSec+=31;
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    assert page.locator('#directHRV').inner_text() == '41.7 ms'
    assert page.locator('#localMean').inner_text() == '—'
    for offset in (-86401, 600):
        assert page.evaluate("""offset => {
            const t=nowSec+offset;
            const untrusted='Window incomplete <img src=bad>';
            return strapLocal({...snap,now:nowSec,pairs5m:59,hrv5m:76.3,
                lastRR:{...snap.lastRR,t},lastHRV:{...snap.lastHRV,t},
                driveStatus:untrusted,
                wellness:{...snap.wellness,asOf:nowSec,stressReason:untrusted,
                    days:[{...day,eligible:false,hrv:null,hrvWindows:2,recoveryReason:untrusted}],
                    lastStress:{t,v:2.1}}});
        }""", offset)
        assert page.locator('#directRR').inner_text() == '—'
        assert page.locator('#directHRV').inner_text() == '—'
        assert '59 of 60' in page.locator('#hrvTime').inner_text()
        assert '2 of 3 windows' in page.locator('#nightVitals').inner_text()
        assert page.locator('#stressValue').inner_text() == 'Pending'
        for selector in ('#stressNote', '#nightContext', '#syncCards'):
            assert 'Window incomplete' in page.locator(selector).text_content()
            assert page.locator(selector + ' img').count() == 0


def verify_synced_days(browser, path, report):
    """Replay either callback order, cached reports, local recovery and rollover."""
    for phone_first in (True, False):
        page = browser.new_page(viewport={'width': 412, 'height': 860}, is_mobile=True,
                                timezone_id='Europe/Berlin')
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.context.set_offline(True)
        page.goto(path.as_uri())
        assert page.evaluate("""([d,phoneFirst])=>{
            window.sec=Date.UTC(2030,11,15,12)/1000;
            Date.now=()=>sec*1000;
            strapDirect(true);
            window.saved=d;
            d.now=sec;
            const t=d.coach.today;
            Object.assign(t,{date:'2030-12-15',recovery:71,recoveryEligible:true,
                recoveryPriorNights:3,recoveryNextNights:4,hrv:49,rhr:56,resp:13});
            Object.assign(t.sleep,{complete:true,asleep:405,start:sec-43200,end:sec-18000});
            d.coach.days=[{date:'2030-12-12',hrv:33},{date:'2030-12-14',hrv:38},
                          {date:'2030-12-15',hrv:49,recovery:71}];
            window.localDay={date:t.date,restMin:80,hrv:27,baselineNights:0,
                nextBaselineNights:0,eligible:false,provisional:true,cardio:7};
            window.partial={now:sec,observedMin:100,cardio:0,wellness:{zone:'Europe/Berlin',
                days:[{date:'2030-12-14',hrv:39},localDay],asOf:sec}};
            return phoneFirst ? strapLocal(partial) : strapUpdate(saved);
        }""", [report, phone_first])
        score = page.locator('#nightNumbers div').first.locator('b')
        assert score.inner_text() == ('Baseline' if phone_first else '71')
        assert page.evaluate('strapUpdate(saved)' if phone_first else 'strapLocal(partial)')
        assert score.inner_text() == '71'
        assert 'Mac report' in page.locator('#localAge').inner_text()
        assert '49 ms' in page.locator('#nightVitals').inner_text()
        assert 'Sleep' in page.locator('#nightNumbers').inner_text()
        assert page.locator('#localLens').evaluate(
            'h=>h.lensDays.map(d=>d.hrv)') == [33, None, 39, 49]
        assert page.locator('#localLens').evaluate('h=>h.lensDays.at(-1).cardio') == 0
        assert page.locator('#localLens .lens-bars .absent').count() == 1
        assert 'Mac report' in page.locator('#localLens .lens-info').inner_text()
        page.locator('#localLens [data-metric="recovery"]').click()
        assert page.evaluate('() => {saved.coach.today.recovery=0; return strapUpdate(saved)}')
        assert score.inner_text() == '0'
        assert '0 / 100' in page.locator('#localLens .lens-head').inner_text()
        assert page.evaluate("""() => {
            localDay.recovery=62; localDay.eligible=true; localDay.provisional=false;
            return strapLocal(partial);
        }""")
        assert score.inner_text() == '62'
        assert 'Pixel' in page.locator('#localAge').inner_text()
        page.evaluate("sec+=91; document.dispatchEvent(new Event('visibilitychange'))")
        assert score.inner_text() == '0'
        assert 'Pending' in page.locator('#stressValue').inner_text()
        assert page.locator('#sensorTrends').is_hidden()
        assert page.locator('#localLens .lens-head').inner_text().startswith('0 / 100')
        for width in (320, 375, 412, 800):
            page.set_viewport_size({'width':width, 'height':860})
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), width
        page.evaluate("sec+=12*3600; document.dispatchEvent(new Event('visibilitychange'))")
        assert page.locator('#phoneToday').is_hidden()
        assert page.locator('#phoneTrends').is_visible()
        assert page.locator('#localLens').evaluate('h=>h.lensDays.at(-1).date') == '2030-12-16'
        assert page.evaluate("strapLocal({now:sec,cardio:0,observedMin:3})")
        assert score.inner_text() == 'Pending'
        assert not errors, errors
        page.close()


def verify(browser, folder):
    # Labels in the Mac markup can change without altering the phone build.
    # A missing end, duplicate export, or nested export must stop assembly.
    fixture = folder / 'fragment.html'
    part = '<!--phone:title--><h1>Title</h1><!--/phone-->'
    fixture.write_text('before' + part + 'after')
    assert shell._sections(fixture) == {'title': '<h1>Title</h1>'}
    for broken in (part + part, part.replace('<!--/phone-->', ''),
                   part.replace('Title', part), '<!--/phone-->' + part):
        fixture.write_text(broken)
        try:
            shell._sections(fixture)
        except ValueError:
            continue
        raise AssertionError('Malformed phone fragment accepted')
    report = synthetic(folder)
    source = shell.page()
    assert '<!--PHONE_CLIENT-->' in source
    for secret in ('fetch(', 'Authorization:', '/api/', '<form', 'wakeForm', '<a href'):
        assert secret not in source, secret
    path = folder / 'report.html'
    path.write_text(source)
    page = browser.new_page(viewport={'width': 375, 'height': 820}, is_mobile=True)
    page.set_default_timeout(5000)
    errors, requests = [], []
    page.on('pageerror', lambda e: errors.append(str(e)))
    page.on('request', lambda r: requests.append(r.resource_type))
    page.context.set_offline(True)
    page.goto(path.as_uri(), wait_until='networkidle')
    check_view(page, 'Health')
    assert page.locator('#phoneEmpty').is_visible()
    assert not page.locator('#phoneReport').is_visible()
    page.evaluate("""() => {
        strapRecorderStatus('Recording paused · check phone storage');
        strapSummaryFailure('Today · Cardio 40/100', '22 MiB · 18 unsent');
    }""")
    assert 'Cardio 40' in page.locator('#healthSummary').inner_text()
    check_health(page)
    assert not page.locator('#recorderStatus').is_visible()
    page.locator('#healthTab').press('ArrowRight')
    check_view(page, 'Sensor')
    assert 'Recording paused' in page.locator('#recorderStatus').inner_text()
    assert '18 unsent' in page.locator('#pixelSummary').inner_text()
    assert not page.locator('#healthSummary').is_visible()
    page.evaluate("strapRecorderStatus(''); strapLocal({verified:0,totalFrames:0})")
    assert not page.locator('#pixelSummary').is_visible()
    page.locator('#sensorTab').press('Home')
    check_view(page, 'Health')
    assert not page.locator('#healthSummary').is_visible()
    switch(page, 'Sensor')
    assert not page.locator('#inventory').is_visible()
    switch(page, 'Health')
    verify_phone_history(page)
    verify_burst_cards(page)
    # No Mac history. Motion can expire while optical samples keep arriving.
    page.evaluate("""() => {
        strapDirect(true);
        const now = Date.now() / 1000;
        strapBurst({kind:'motion', t:now-7, wave:{ax:[0,1]}});
        strapBurst({kind:'optical', t:now, wave:{A:[1,2]}});
        Date.now = () => (now+4)*1000;
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    assert page.locator('#directImu svg').count() == 0
    assert not page.locator('#directLight svg').is_visible()
    switch(page, 'Sensor')
    assert page.locator('#directLight svg').is_visible()
    assert page.locator('#strapState').inner_text() == 'Signals only'
    assert page.locator('#motionRate').inner_text() == '—'
    assert page.locator('#opticalRate').inner_text() == '2'
    switch(page, 'Health')
    # A standalone phone may never receive a Mac report. Check the first night
    # and reuse of the cached snapshot between native telemetry callbacks.
    page.evaluate("""() => {
        const asOf=Math.floor(Date.now()/1000);
        const date=new Date(asOf*1000).toLocaleDateString('sv-SE');
        const days=[{date,hrv:44,rhr:56,resp:14,restMin:280,start:asOf-21000,end:asOf-3600}];
        const snap={wellness:{asOf:asOf-10,days,baselineNights:0}};
        strapLocal(snap);
        const card=document.querySelector('#nightNumbers div');
        if(!card || !strapLocal(snap) || card!==document.querySelector('#nightNumbers div'))
            throw Error('Repeated snapshot rebuilt the cards');
    }""")
    assert '0 of 3 nights' in page.locator('#nightNumbers').inner_text()
    assert 'next baseline' in page.locator('#nightContext').inner_text()
    assert page.locator('#localLens .lens-bars button').count() == 1
    assert not page.locator('#jumpArchive').is_visible()
    assert not page.locator('#phoneReport').is_visible()
    switch(page, 'Sensor')
    assert page.locator('#pixelSignals .fresh').count() == 1
    assert 'live' in page.locator('#opticalSignal').inner_text()
    page.evaluate("""() => {
        strapDirect(false);
        strapDirect(true);
        Date.now = () => performance.timeOrigin + performance.now();
        strapBurst({kind:'motion', t:Date.now()/1000, wave:{ax:[0,1]}});
    }""")
    assert page.locator('#directImu svg').is_visible()
    assert page.locator('#directLight svg').count() == 0
    page.evaluate('strapDirect(false)')
    assert not page.evaluate("strapBurst({kind:'motion',t:Date.now()/1000,wave:{ax:[1,2]}})")
    assert page.evaluate('d => strapUpdate(d)', report), errors
    page.evaluate("strapStatus('Mac sync', true)")
    check_view(page, 'Sensor')
    assert 'Report generated' in page.locator('#phoneSynced').inner_text()
    assert 'Last reading' in page.locator('#phoneLast').inner_text()
    assert page.locator('#light svg').is_visible()
    assert page.locator('#imu svg').is_visible()
    switch(page, 'Health')
    assert not page.locator('#phoneEmpty').is_visible()
    verify_report_views(page, report)
    assert page.locator('#coachSessions img').count() == 0
    assert page.locator('#coachWeek tbody tr').count() == 9
    for width in (320, 375, 412, 800):
        page.set_viewport_size({'width': width, 'height': 820})
        for i, name in enumerate(('overview', 'sleep', 'train', 'stress', 'week')):
            page.locator('#coachNav button').nth(i).click()
            assert page.locator('#' + name + 'Pane').is_visible()
            check_health(page)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), (width, name)
        switch(page, 'Sensor')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), width
        switch(page, 'Health')
    page.set_viewport_size({'width': 375, 'height': 820})
    switch(page, 'Sensor')
    page.locator('#lane').click()
    page.locator('#axis').click()
    switch(page, 'Health')
    page.locator('#coachNav button').nth(3).click()
    page.locator('#breathStart').click()
    scroll = page.evaluate('scrollY')
    report['now'] += 1
    assert page.evaluate('d => strapUpdate(d)', report)
    assert 'Breathe' in page.locator('#breathWord').inner_text()
    assert page.locator('#stressPane').is_visible()
    assert abs(page.evaluate('scrollY') - scroll) <= 1
    assert not page.evaluate('d => strapUpdate({now: d.now+2})', report)
    assert not page.evaluate('d => strapUpdate({...d, now:d.now-1})', report)
    assert page.locator('#stressPane').is_visible()
    page.evaluate("strapStatus('Mac offline', false); strapDirect(true)")
    assert 'Saved' in page.locator('#phoneAge').inner_text() or report['demo']
    switch(page, 'Sensor')
    assert 'B' in page.locator('#lane').inner_text()
    assert 'AY' in page.locator('#axis').inner_text()
    assert 'offline' in page.locator('#phoneLink').inner_text()
    assert page.evaluate("""() => {
        const now = Date.now();
        Date.now = () => now;
        for (let i=0; i<61; i++) {
            if (!strapPulse(76,[i%2 ? 790 : 810],88,Date.now()-4000+i*50)) return false;
        }
        return true;
    }""")
    assert page.locator('#directBattery').inner_text() == '88%'
    assert not page.locator('#directHR').is_visible()
    switch(page, 'Health')
    assert page.locator('#stressPane').is_visible()
    assert 'Breathe' in page.locator('#breathWord').inner_text()
    assert not page.locator('#directBattery').is_visible()
    assert page.locator('#directHR').inner_text() == '76'
    assert page.locator('#directHRV').inner_text() == '20 ms'
    assert page.evaluate("""() => {
        const current = document.querySelector('#directSpark svg');
        document.dispatchEvent(new Event('visibilitychange'));
        return current && current === document.querySelector('#directSpark svg');
    }""")
    assert page.evaluate("""() => {
        const now = Date.now() / 1000;
        const okM = strapBurst({kind:'motion', t:now, wave:{ax:Array.from({length:100},(_,i)=>Math.sin(i/8)),
            ay:Array(100).fill(0),az:Array(100).fill(1),wx:Array(100).fill(0),wy:Array(100).fill(0),wz:Array(100).fill(0)}});
        const okO = strapBurst({kind:'optical', t:now, wave:{A:Array.from({length:50},(_,i)=>1000+i*5),
            B:Array.from({length:50},(_,i)=>2000-i*4),C:Array(50).fill(500),D:Array(50).fill(700)}});
        window.sampleLocal = {now, start:now-3600, end:now, span:3600, summaryText:'ok', hr5m:74, hr5mDelta:-2,
            hrv5m:42.5, pairs5m:95, observedMin:120, activeMin:18, cardio:24.5, zones:[6000,900,180,0,0,0],
            dbMiB:12.4, unsent:3, verified:1200, totalFrames:1203, driveStatus:'Drive ok',
            hr:{n:60, low:65, high:170, median:74, points:[[now-60,70],[now,78]]}};
        const okL = strapLocal(sampleLocal);
        return okM && okO && okL;
    }""")
    # Health can receive an in-flight packet after a tab switch. Delay
    # rendering until visible, then expose all axes and available channels.
    assert page.locator('#directImu svg').count() == 0
    assert page.locator('#directLight svg').count() == 0
    assert page.locator('#pixelCards').is_visible()
    assert page.locator('#pixelCards .loc-chart svg').count() == 1
    assert '42.5 ms' in page.locator('#pixelCards').inner_text()
    assert '65–170 bpm' in page.locator('#pixelCards').inner_text()
    check_health(page)
    assert not page.locator('#syncCards').is_visible()
    switch(page, 'Sensor')
    assert page.locator('#directImu svg').count() == 1
    assert page.locator('#directLight svg').count() == 1
    assert page.evaluate("""() => {
        const mac = document.querySelector('#imu svg'), optical = document.querySelector('#directLight svg');
        const pulse = document.querySelector('#directSpark svg');
        return mac && optical && strapBurst({kind:'motion',t:Date.now()/1000+.1,
            wave:{ax:Array(100).fill(1),ay:Array(100).fill(2)}}) &&
            mac===document.querySelector('#imu svg') &&
            optical===document.querySelector('#directLight svg') &&
            pulse===document.querySelector('#directSpark svg');
    }""")
    page.locator('#liveAxis').click()
    assert 'AY' in page.locator('#liveMotionLabel').inner_text()
    page.locator('#liveLane').click()
    assert 'C' in page.locator('#liveOpticalLabel').inner_text()
    assert 'B' in page.locator('#lane').inner_text()
    assert page.locator('#motionRate').inner_text() == '100'
    assert page.locator('#opticalRate').inner_text() == '50'
    assert 'Pixel' in page.locator('#rateSource').inner_text()
    assert '99% verified' in page.locator('#syncCards').inner_text()
    assert 'Drive ok' in page.locator('#syncCards').inner_text()
    assert not page.locator('#pixelCards').is_visible()
    assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
    # Seven fully offline phone days, independent of the saved Mac report.
    page.evaluate("""() => {
        const asOf=Math.floor(Date.now()/1000), days=Array.from({length:7},(_,i)=>({
          date:new Date((asOf-(6-i)*86400)*1000).toLocaleDateString('sv-SE'),
          hrv:[35,null,41,37,48,38,44][i],
          rhr:56, resp:14.5, recovery:i<3?null:72, restMin:411, rawMin:115,
          cardio:32, observedMin:320, motionMin:315, start:asOf-28000, end:asOf-2400
        }));
        const priorDays=Array.from({length:7},(_,i)=>({
          date:new Date((asOf-(13-i)*86400)*1000).toLocaleDateString('sv-SE'),hrv:30+i
        }));
        window.testDays={asOf,days,priorDays,baselineNights:4,stress:0.6,stressAt:asOf-150};
        return strapLocal({...sampleLocal,wellness:testDays,verified:1,totalFrames:1});
    }""")
    check_view(page, 'Sensor')
    assert page.locator('#pixelSignals .fresh').count() == 3
    assert '76 bpm' in page.locator('#pulseSignal').inner_text()
    page.locator('#sensorLens [data-metric="rawMin"]').click()
    assert '1h 55m' in page.locator('#sensorLens .lens-head').inner_text()
    switch(page, 'Health')
    check_health(page)
    assert page.locator('#phoneToday').is_visible()
    assert '6h 51m' in page.locator('#nightNumbers').inner_text()
    assert '2h 0m observed' in page.locator('#nightNumbers').inner_text()
    assert '2h 0m observed' in page.locator('#pixelTimeline').inner_text()
    assert '24.5' in page.locator('#nightNumbers').inner_text()
    assert '0.6 / 3' in page.locator('#localQuality').inner_text()
    assert not page.locator('#pixelSignals').is_visible()
    assert page.locator('#localLens .absent').count() == 1
    assert page.locator('#localLens .lens-bars button').count() == 7
    page.locator('#localLens .lens-bars button').first.click()
    assert '+2 ms vs median of 7 previous days' in page.locator('#localLens .lens-info').inner_text()
    page.locator('#localLens .lens-bars button').nth(1).click()
    assert 'Insufficient' in page.locator('#localLens .lens-info').inner_text()
    page.evaluate("strapLocal({...sampleLocal,wellness:{...testDays, asOf:testDays.asOf+1}})")
    assert page.locator('#localLens .lens-bars button').nth(1).get_attribute('aria-pressed') == 'true'
    page.locator('#localLens .lens-bars button').last.click()
    page.locator('#localLens [data-metric="hrv"]').click()
    for width in (320, 375, 800, 412):
        page.set_viewport_size({'width':width,'height':920})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), width
        switch(page, 'Sensor')
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), width
        switch(page, 'Health')
    if len(sys.argv) > 1:
        page.evaluate("""() => {
            document.getElementById('localAge').textContent='Pixel · Simulation';
            scrollTo(0,0);
        }""")
        page.screenshot(path=sys.argv[1])
        if len(sys.argv) > 2:
            switch(page, 'Sensor')
            page.evaluate('scrollTo(0,0)')
            page.screenshot(path=sys.argv[2])
            switch(page, 'Health')
    page.evaluate("""() => {
        const now = Date.now();
        Date.now = () => now + 95000;
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    assert not page.locator('#phoneToday').is_visible()
    assert page.locator('#pixelSignals .fresh').count() == 0
    switch(page, 'Sensor')
    assert not page.locator('#sensorLens').is_visible()
    page.evaluate('Date.now = () => performance.timeOrigin + performance.now()')
    for verified, total, label in ((199, 200, '99% verified'), (200, 200, '100% verified'),
                                   (0, 0, 'No frames'), (None, 200, 'Verification unavailable')):
        page.evaluate('([verified,totalFrames]) => strapLocal({verified,totalFrames})', [verified, total])
        assert label in page.locator('#syncCards').inner_text()
    switch(page, 'Health')
    page.evaluate("""() => {
        const now = Date.now();
        Date.now = () => now + 7000;
        strapPulse(89, [], null, Date.now());
    }""")
    assert page.locator('#directRR').inner_text() == '—'
    assert 'Last RR' in page.locator('#beats').inner_text()
    assert page.locator('#scopeTitle').text_content() == 'Last recorded pulse'
    assert page.locator('#directHRV').inner_text() == '20 ms'
    page.evaluate('Date.now = () => performance.timeOrigin + performance.now() + 20000')
    page.wait_for_function("document.getElementById('directState').textContent === 'Last · Pixel'")
    assert page.locator('#directHR').inner_text() == '89'
    assert not page.locator('#directZone').is_visible()
    assert page.locator('#directHRV').inner_text() == '20 ms'
    assert page.locator('#scopeTitle').text_content() == 'Last recorded pulse'
    switch(page, 'Sensor')
    assert page.locator('#directBattery').inner_text() == '88%'
    assert not page.locator('#directBursts').is_visible()
    assert page.locator('#directBursts svg').count() == 0
    assert page.locator('#light svg').is_visible()
    assert not page.evaluate("strapBurst({kind:'motion', t:Date.now()/1000-12, wave:{ax:[0,1]}})")
    assert page.evaluate("strapBattery(87, Date.now())")
    assert page.locator('#directBattery').inner_text() == '87%'
    assert not page.evaluate("strapBattery(10, Date.now()-8000)")
    assert page.evaluate("""() => {
        const start=Date.now();
        Date.now=()=>start+181000;
        return strapPulse(80,[],null,Date.now());
    }""")
    assert page.locator('#directBattery').inner_text() == '—'
    page.evaluate("""() => {
        const time=Date.now();
        Date.now=()=>time+121000;
        document.dispatchEvent(new Event('visibilitychange'));
    }""")
    switch(page, 'Health')
    assert page.locator('#directHRV').text_content() == '—'
    page.evaluate('strapDirect(false)')
    assert not page.locator('#direct').is_visible()
    verify_freshness(page, report)
    page.goto(path.as_uri(), wait_until='networkidle')
    verify_offline_metrics(page, report)
    assert not errors, errors
    assert requests == ['document', 'document'], requests
    verify_synced_days(browser, path, report)
    print('Offline mobile UI passed at 320, 375, 412 and 800 px. '
          'Health/Sensor separation, sticky tabs, five coaching views, '
          'chart selectors, breathwork, scroll, direct HR/RR, '
          'filtered HRV, battery expiry, held timelines, trend history, hidden charts, '
          'untrusted labels, bad updates, independent '
          'Mac/Pixel pulse freshness, offline history, sparse points, timezone changes, '
          'saved RR, HRV and stress windows, recovery eligibility and Drive verification passed.')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', headless=True)
        try:
            verify(browser, Path(tmp))
        finally:
            browser.close()
