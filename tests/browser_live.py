"""Headless desktop and offline phone snapshot smoke tests with synthetic packets."""
from pathlib import Path
import json
import sys
import tempfile
import threading
import time

from playwright.sync_api import sync_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import archive
import lab
import live
import protocol
import strap_sim
from mobile import bridge, outbound
from test_live import power


def check(folder, browser):
    store = archive.Archive(folder/'db', 'demo', compact=True)
    t = int(time.time()) - 120
    feed = live.Feed()
    for i in range(120):
        store.add(protocol.HR, bytes([16, 63 + i % 9, 0, 4]), t+i, publish=feed.publish)
    store.add(protocol.BATTERY, bytes([100]), t+90)
    store.add(protocol.EVENT, power(68.1), t+90)
    for optical in (False, True):
        store.add(protocol.DATA, strap_sim.burst(1, optical), t+119, publish=feed.publish)
    store.db.commit()
    phone = folder/'Phone'
    phone.mkdir()
    paired = phone/'paired.sha256'
    paired.touch()
    since = t-86400
    (folder/'collection-start').write_text(str(since))
    scope = dict(paired=paired.stat().st_mtime_ns, since=since*1000, sourceKey='test-only')
    bridge.atomic(phone/'power-consent.json', json.dumps(scope).encode())
    bridge.atomic(phone/'night-comparison.json', json.dumps(dict(scope,build=31)).encode())
    locks = [[t, 1800000, 1, 60000, 0, 2, 1, 1],
             [t-2400, 7200000, 5, 270000, 0, 2, 4, 1]]
    summary = outbound.power_summary([31, 123, [0]*6, locks], int(time.time()))
    bridge.atomic(phone/'pixel-power.json', json.dumps(dict(scope=scope, **summary)).encode())
    server = lab.server(store.path, {'station': True, 'state': 'Connected'}, 0, 'private-key', feed=feed)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        page = browser.new_page(viewport={'width': 1300, 'height': 980})
        errors = []
        page.on('pageerror', lambda e: errors.append(str(e)))
        page.goto(f'http://127.0.0.1:{server.server_port}/monitor#private-key')
        page.locator('#light svg').wait_for()
        page.locator('#matrix').wait_for()
        page.locator('#pixelDrain').wait_for()
        assert page.request.get(f'http://127.0.0.1:{server.server_port}/api/pixel-power').status == 401
        assert 'test-only' not in page.evaluate("""async () => (await fetch('/api/pixel-power',
            {headers:{Authorization:'Bearer private-key'}})).text()""")
        panel = page.locator('#pixelIntervals')
        assert 'Sensor gap or write error' in panel.inner_text()
        assert 'Under 1 hour' in panel.inner_text()
        panel.locator('input').nth(1).check()
        await_refresh = 'async () => {await loadPixelPower()}'
        page.evaluate(await_refresh)
        assert '2.4%/h · 132.0 mAh/h' in panel.locator('.drainTotal').inner_text()
        assert '330.0 mAh' in panel.locator('.drainTotal').inner_text()
        assert 'No qualifying locks' in page.locator('#pixelComparison').text_content()
        assert page.locator('.lane i.present').count() >= 5
        page.locator('.lane i').first.click()
        assert page.locator('#position').input_value() == '0'
        page.set_viewport_size({'width': 375, 'height': 812})
        assert page.evaluate('document.documentElement.scrollWidth <= innerWidth')
        page.set_viewport_size({'width': 1300, 'height': 980})
        assert '68.1%' in page.locator('#battery').inner_text()
        assert 'disagree' in page.locator('#battery').inner_text()
        assert page.locator('#pulseNow').inner_text() == '65'
        # The previous Mac session can be paused while the Pixel is making progress.
        assert page.evaluate("""() => {
            const baseline=data;
            const state={...data.state,state:'Pixel primary · Mac standby',pixelSignals:['pulse'],
                historyStatus:'Paused · prior Mac link',historyProgress:{cleared:32,backedUp:400}};
            show({...baseline,state,counts:{...baseline.counts,history:12}});
            const device=document.getElementById('device').innerText;
            show({...baseline,state:{...state,state:'Connected'}});
            const mac=document.getElementById('device').innerText;
            show(baseline);
            return device.includes('On standby') && device.includes('No recent Pixel bursts') &&
                device.includes('History records in view') && !device.includes('prior Mac link') &&
                !device.includes('New history acknowledged') && mac.includes('prior Mac link');
        }""")
        if len(sys.argv) > 1:
            page.screenshot(path=sys.argv[1] + '/desktop.png', full_page=True)
        page.locator('#axis').click()
        assert 'AY' in page.locator('#axis').inner_text()
        with page.expect_download() as downloaded:
            page.locator('#portable').click()
        file = folder/'report.html'
        downloaded.value.save_as(file)
        assert 'private-key' not in file.read_text()
        assert '"mahPerHour":' not in file.read_text() and 'test-only' not in file.read_text()
        page.close()
        mobile = browser.new_page(viewport={'width': 375, 'height': 812}, is_mobile=True)
        mobile.on('pageerror', lambda e: errors.append(str(e)))
        requests = []
        mobile.on('request', lambda r: requests.append(r.url))
        mobile.context.set_offline(True)
        mobile.goto(file.as_uri(), wait_until='networkidle')
        mobile.locator('#imu svg').wait_for()
        assert mobile.locator('#status').inner_text() == 'Snapshot'
        assert mobile.locator('#pixelDrain').is_hidden()
        assert mobile.evaluate('document.documentElement.scrollWidth <= innerWidth')
        assert len(requests) == 1
        if len(sys.argv) > 1:
            mobile.screenshot(path=sys.argv[1] + '/phone.png', full_page=True)
        for tab in mobile.locator('#tabs button').all():
            tab.click()
            assert mobile.locator('#primary svg').count() == 1
        assert not errors, errors
        print('Desktop live preview, battery sources, axis switch, offline 375px snapshot and tabs passed')
    finally:
        server.shutdown()
        server.server_close()
        store.close()


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', headless=True)
        try:
            check(Path(tmp), browser)
        finally:
            browser.close()
