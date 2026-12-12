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


def panes(page):
    page.locator('#daily').wait_for()
    assert 'unencrypted' in page.locator('#reportNotice').inner_text()
    assert 'Weekly trends' in page.locator('#coachNav').inner_text()
    assert 'Recovery estimate' in page.locator('#coachScores').inner_text()
    assert 'SpO₂ · manual entry only' in page.locator('#coachVitals').inner_text()
    assert 'Thermal signal · uncalibrated' in page.locator('#coachVitals').inner_text()
    assert 'clinical monitoring' in page.locator('#daily').inner_text()
    for i, name in enumerate(['overview','sleep','train','stress','week']):
        page.locator('#coachNav button').nth(i).click()
        page.locator('#'+name+'Pane').wait_for()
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
        page = browser.new_page(viewport=dict(width=1280,height=960))
        page.on('pageerror',lambda e: errors.append(str(e)))
        page.set_default_timeout(10000)
        page.goto('http://127.0.0.1:'+str(server.server_port)+'/monitor#testing-secret')
        page.locator('#coachScores .tile').first.wait_for()
        assert 'filtered RMSSD' in page.locator('#coachVitals').inner_text()
        if len(sys.argv)>1:
            page.locator('#daily').screenshot(path=sys.argv[1]+'/coach-preview.png')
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
        page.locator('#sleepPane summary').click()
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
