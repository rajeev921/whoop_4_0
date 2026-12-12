"""Radio-free test for the shared Android and local browser dashboard."""
from pathlib import Path
import sys
import tempfile
import time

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
        report['coach']['sessions'] = [
            {'name': '<img src="bad" onerror="alert(1)">', 'minutes': 1},
        ]
        return report
    finally:
        store.close()


def verify(browser, folder):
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
    assert page.locator('#phoneEmpty').is_visible()
    assert not page.locator('#phoneReport').is_visible()
    assert page.evaluate('d => strapUpdate(d)', report), errors
    page.evaluate("strapStatus('Mac sync', true)")
    assert not page.locator('#phoneEmpty').is_visible()
    assert 'Report generated' in page.locator('#phoneSynced').inner_text()
    assert 'Last reading' in page.locator('#phoneLast').inner_text()
    assert page.locator('#light svg').count() == 1
    assert page.locator('#imu svg').count() == 1
    assert page.locator('#coachSessions img').count() == 0
    assert page.locator('#coachWeek tbody tr').count() == 9
    for width in (320, 375, 412, 800):
        page.set_viewport_size({'width': width, 'height': 820})
        for i, name in enumerate(('overview', 'sleep', 'train', 'stress', 'week')):
            page.locator('#coachNav button').nth(i).click()
            assert page.locator('#' + name + 'Pane').is_visible()
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), (width, name)
    page.set_viewport_size({'width': 375, 'height': 820})
    page.locator('#lane').click()
    page.locator('#axis').click()
    page.locator('#coachNav button').nth(3).click()
    page.locator('#breathStart').click()
    scroll = page.evaluate('scrollY')
    report['now'] += 1
    assert page.evaluate('d => strapUpdate(d)', report)
    assert 'Breathe' in page.locator('#breathWord').inner_text()
    assert page.locator('#stressPane').is_visible()
    assert 'B' in page.locator('#lane').inner_text()
    assert 'AY' in page.locator('#axis').inner_text()
    assert abs(page.evaluate('scrollY') - scroll) <= 1
    assert not page.evaluate('d => strapUpdate({now: d.now+2})', report)
    assert not page.evaluate('d => strapUpdate({...d, now:d.now-1})', report)
    assert page.locator('#stressPane').is_visible()
    page.evaluate("strapStatus('Disconnected', false); strapDirect(true)")
    assert 'Saved' in page.locator('#phoneAge').inner_text() or report['demo']
    assert 'offline' in page.locator('#phoneLink').inner_text()
    assert page.evaluate("""() => {
        for (let i=0; i<61; i++) {
            if (!strapPulse(76,[i%2 ? 790 : 810],88,Date.now()-4000+i*50)) return false;
        }
        return true;
    }""")
    assert page.locator('#directHR').inner_text() == '76'
    assert page.locator('#directHRV').inner_text() == '20 ms'
    assert page.locator('#directBattery').inner_text() == '88%'
    if len(sys.argv) > 1:
        page.evaluate('scrollTo(0,0)')
        page.screenshot(path=sys.argv[1])
    page.evaluate('Date.now = () => performance.timeOrigin + performance.now() + 10000')
    page.wait_for_function("document.getElementById('directHR').textContent === '—'")
    assert page.locator('#directHRV').inner_text() == '—'
    assert page.locator('#directBattery').inner_text() == '—'
    page.evaluate('strapDirect(false)')
    assert not page.locator('#direct').is_visible()
    assert not errors, errors
    assert requests == ['document'], requests
    print('Offline mobile UI passed at 320, 375, 412 and 800 px. '
          'Five tabs, chart selectors, breathwork, scroll, direct HR/RR, '
          'filtered HRV, expiry, untrusted labels and bad updates passed.')


if __name__ == '__main__':
    with tempfile.TemporaryDirectory() as tmp, sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', headless=True)
        try:
            verify(browser, Path(tmp))
        finally:
            browser.close()
