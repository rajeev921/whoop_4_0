"""Radio-free test of the five main phone screens with synthetic readings.

Usage: mobile_design.py [behaviour | WIDTH light|dark]. With no argument it
runs everything, each part in its own process.
"""
from pathlib import Path
import re
import subprocess
import sys
import tempfile

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent))
from mobile import shell

FIXTURE = HERE / 'design_fixture.js'
SIZES = [(320, 'light'), (360, 'dark'), (412, 'light'), (448, 'dark'), (800, 'light')]
ACTION = re.compile(r'strap://(record|stop|sync|connection|backup|reload|period/(300|3600|21600|86400|604800)'
                    r'|sleep/(save/[sw]\d{10}-\d{10}(,[sw]\d{10}-\d{10}){0,23}|auto/s\d{10}-\d{10})'
                    r'|workout/(start/(Run|Walk|Ride|Strength|Other)|pause|resume|finish|set/\d{1,3}'
                    r'|\d{1,12}/(keep|dismiss|delete|type/(Run|Walk|Ride|Strength|Other))))')
SHADE = "document.querySelector('#app').shadowRoot"


class Phone:
    def __init__(self, browser, folder, width=412, scheme='light', state='ok', zone='Europe/Berlin'):
        path = Path(folder) / 'page.html'
        path.write_text(shell.page(), encoding='utf-8')
        context = browser.new_context(viewport={'width': width, 'height': 892}, is_mobile=True, has_touch=True,
                                      color_scheme=scheme, reduced_motion='reduce', timezone_id=zone)
        context.set_offline(True)
        self.page = page = context.new_page()
        page.set_default_timeout(5000)
        self.errors = []
        page.on('pageerror', lambda e: self.errors.append(str(e)))
        page.on('console', lambda m: self.errors.append(m.text) if m.type == 'error' else None)
        page.goto(path.as_uri())
        page.add_script_tag(path=str(FIXTURE))
        if state:
            page.evaluate('s => demo(s)', state)

    def go(self, *steps):
        """Open a tab by name, then follow its buttons the way a person would."""
        self.page.locator('nav.tabs button', has_text=steps[0]).click()
        for step in steps[1:]:
            self.page.locator('#view ' + step).first.click()

    def text(self):
        return self.page.locator('#view').inner_text()

    def draw(self, script):
        value = self.page.evaluate(script)
        self.page.evaluate('() => new Promise(r => setTimeout(r))')
        return value


ROUTES = [('Today',), ('Exercise',), ('Sleep',), ('Trends',), ('Device',), ('Today', '[data-go="metric:recovery"]'),
          ('Today', '[data-go="metric:hrv"]'), ('Today', '[data-go="metric:rest"]'), ('Today', '[data-go="metric:cardio"]'),
          ('Today', '[data-go=pulse]'), ('Today', '[data-go=stress]'), ('Today', '[data-go=stress]', '[data-go=breathe]'),
          ('Exercise', '[data-go="session:9"]'), ('Exercise', '[data-go="session:7"]'),
          ('Sleep', '[data-night="-1"]'), ('Sleep', '[data-go^="edit:"]'), ('Sleep', '[data-go^="edit:"]', '[data-open]')]


def verify_layout(browser, folder, width, scheme):
    for state in ('ok', 'off', 'new', ''):
        phone = Phone(browser, folder, width, scheme, state)
        page = phone.page
        for route in ROUTES if state == 'ok' else ROUTES[:5]:
            phone.go(*route)
            where = (width, scheme, state, route)
            assert page.evaluate('document.documentElement.scrollWidth <= innerWidth'), where
            small = page.evaluate("""() => [...%s.querySelectorAll('#view button,#view a,nav button')].filter(e =>
                e.offsetParent && (e.offsetHeight < 42 || e.offsetWidth < 42)).map(e => e.outerHTML.slice(0, 90))""" % SHADE)
            assert not small, (where, small)
            cut = page.evaluate("""() => [...%s.querySelectorAll('#view *')].filter(e => e.clientWidth &&
                e.scrollWidth > e.clientWidth + 2 && getComputedStyle(e).display !== 'inline' &&
                !['svg', 'CANVAS'].includes(e.tagName)).map(e => e.outerHTML.slice(0, 90))""" % SHADE)
            assert not cut, (where, cut)
            text = phone.text()
            assert 'could not be drawn' not in text, where
            assert not re.search(r'NaN|undefined|Infinity|\bnull\b|\[object', text), (where, text)
            if state:
                assert not page.locator('#view .chart:not(:has(svg))').count(), where
        assert not phone.errors, phone.errors
        page.context.close()


def verify_views(browser, folder):
    """The title asks for each view once, then rests on the screen's own view."""
    phone = Phone(browser, folder, state='')
    page = phone.page
    assert page.title() == 'Strap Lab · Health'
    page.evaluate("strapNative({version:'1',paired:false})")
    assert page.title() == 'Strap Lab · Health · day'
    page.evaluate("demo('ok')")
    page.wait_for_function("document.title === 'Strap Lab · Health · day' && !!window.V")
    seen = {('Exercise',): 'Health · workouts', ('Trends',): 'Health', ('Device',): 'Sensor · day',
            ('Today', '[data-go=pulse]'): 'Health', ('Today', '[data-go=stress]'): 'Health · day',
            ('Today', '[data-go="metric:cardio"]'): 'Health · day', ('Today', '[data-go="metric:hrv"]'): 'Health',
            ('Exercise', '[data-go="session:9"]'): 'Health · workout:9', ('Today', '[data-go=report]'): 'Health',
            ('Device', '[data-go=quality]'): 'Sensor', ('Device', '[data-go=storage]'): 'Sensor'}
    for route, title in seen.items():
        phone.go(*route)
        page.wait_for_function('t => document.title === t', arg='Strap Lab · ' + title)
        assert page.evaluate('strapViewAck(true)') == (2 if title.startswith('Sensor') else 1)
        assert page.evaluate('strapViewAck(false)') == 0
    phone.go('Sleep')
    last = page.title()
    assert re.fullmatch(r'Strap Lab · Health · night:\d{4}-\d\d-\d\d', last), last
    page.locator('#view [data-night="-1"]').click()
    assert page.title() < last
    # Unknown, malformed and older answers never replace a good view.
    for bad in ('null', '{}', "{view:'day'}", "{view:'x',asOf:1}", "{view:'night:x',asOf:1}", "{...V.day,asOf:V.day.asOf-9}"):
        assert page.evaluate(f'strapView({bad})') is False, bad
    phone.go('Today')
    assert 'Run' in phone.text()
    # A view without its fields leaves the rest of the screen working.
    phone.draw("strapView({view:'day',asOf:V.day.asOf+1})")
    assert 'Recovery' in phone.text() and 'could not be drawn' not in phone.text()
    assert not phone.errors, phone.errors
    page.context.close()


def verify_actions(browser, folder):
    phone = Phone(browser, folder, state='')
    page = phone.page
    count = page.locator('#view a, #partActions a').count
    for tab in ('Today', 'Exercise', 'Device'):
        phone.go(tab)
        assert count() == 0, 'An action appeared without the app'
    page.evaluate("demo('ok')")
    found = set()
    for route in ROUTES + [('Device', '[data-go=storage]'), ('Device', '[data-go=about]')]:
        phone.go(*route)
        found |= set(page.evaluate("[...document.querySelectorAll('#partActions a'),...%s.querySelectorAll('a')].map(a => a.getAttribute('href'))" % SHADE))
    assert all(ACTION.fullmatch(link) for link in found), found
    for link in ('stop', 'sync', 'connection', 'backup', 'reload', 'period/21600', 'workout/start/Run',
                 'workout/8/keep', 'workout/8/dismiss', 'workout/9/delete', 'workout/9/type/Walk'):
        assert 'strap://' + link in found, link
    page.evaluate("demo('off')")
    phone.go('Today')
    assert 'Recording is off' in phone.text() and 'Not recording' in phone.text()
    assert page.locator('#view a[href="strap://record"]').is_visible()
    phone.go('Device')
    assert page.locator('#view a[href="strap://record"]').first.is_visible()
    # The Mac owning the strap is not a fault.
    phone.draw("strapDirect(false, true); strapLocal({...S, now:S.now+1, lastPulse:{t:Date.now()/1000,bpm:61,source:'mac'}})")
    phone.go('Today')
    assert 'Recording is off' not in phone.text() and 'Mac recording' in phone.text()
    page.context.close()


def verify_navigation(browser, folder):
    phone = Phone(browser, folder)
    page = phone.page
    assert page.evaluate('strapBack()') is False
    phone.go('Today')
    page.locator('#view [data-go=stress]').scroll_into_view_if_needed()
    top = page.evaluate('scrollY')
    page.locator('#view [data-go=stress]').click()
    assert page.evaluate('scrollY') == 0
    page.locator('#view [data-go=breathe]').click()
    page.locator('#view [data-breathe]').click()
    assert 'Breathe in' in phone.text()
    assert page.evaluate('strapBack()') is True
    assert page.locator('#view h1').inner_text().startswith('Quiet stress')
    page.locator('#view [data-back]').click()
    assert abs(page.evaluate('scrollY') - top) <= 2, 'Back lost the place'
    phone.go('Device', '[data-go=battery]')
    assert page.locator('#pixelPower').is_visible() and not page.locator('#syncPanel').is_visible()
    page.locator('#partBack').click()
    phone.go('Device', '[data-go=storage]')
    assert page.locator('#syncPanel').is_visible() and not page.locator('#pixelPower').is_visible()
    phone.go('Device', '[data-go=about]')
    assert 'before acknowledging' in page.locator('#privacy').inner_text()
    page.get_by_role('button', name='Dark', exact=True).click()
    assert page.evaluate("getComputedStyle(document.querySelector('#app')).getPropertyValue('--bg').trim()") == \
        page.evaluate("(() => {const e=document.querySelector('#app');e.dataset.theme='dark';return getComputedStyle(e).getPropertyValue('--bg').trim()})()")
    assert page.evaluate("document.documentElement.dataset.theme") == 'dark'
    assert page.evaluate('strapBack()') is True and page.evaluate('strapBack()') is True
    assert page.locator('nav.tabs button').first.get_attribute('aria-selected') == 'true'
    assert page.evaluate('strapBack()') is False
    phone.go('Exercise', '[data-go=fitness]')
    assert page.locator('#healthPanel').get_attribute('data-hub') == 'fitness'
    assert not phone.errors, phone.errors
    page.context.close()


def verify_sleep(browser, folder):
    """Corrections become links the app accepts, and naps change every total."""
    phone = Phone(browser, folder)
    page = phone.page
    page.evaluate("%s.addEventListener('click', e => {if(e.target.closest('a')) e.preventDefault()}, true)" % SHADE)
    phone.go('Sleep', '[data-night="-1"]')
    text = phone.text()
    assert 'with 2 naps' in text and 'your times' in text and 'found by the app' in text and '2 times' in text, text
    day = page.evaluate("(() => {const d=S.wellness.days.at(-2); return {a:d.start, b:d.end, naps:d.episodes, unsure:d.unsure, total:d.restMin+70}})()")
    hours = lambda m: f'{m // 60}h {m % 60:02d}m'
    assert hours(day['total']) in text
    # The question goes away once answered, and both answers are complete.
    yes, no = (f"strap://sleep/save/{k}{day['unsure'][0]['start']}-{day['unsure'][0]['end']}" for k in 'sw')
    assert page.locator(f'#view a[href="{no}"]').is_visible()
    page.locator(f'#view a[href="{yes}"]').click()
    page.wait_for_function("!%s.querySelector('#view').innerText.includes('Did you nap')" % SHADE)
    save = lambda: page.locator('#view a[data-saved]').first.get_attribute('href')
    tap = lambda what, times=1: [page.locator(f'#view [data-step="{what}"]').click() for _ in range(times)]
    a, b, one, two = day['a'], day['b'], *day['naps']
    page.locator('#view [data-go^="edit:"]').click()
    assert page.locator('#view button[disabled]', has_text='Save').count() == 1
    assert page.locator('#view a[href^="strap://sleep/auto/"]').get_attribute('href') == f"strap://sleep/auto/s{one['start']}-{one['end']}"
    # Later start, then an earlier one. The new end is always fixed itself.
    tap('0,c,300', 2)
    assert save() == f'strap://sleep/save/w{a}-{a + 600},s{a + 600}-{a + 900}'
    assert hours(day['total'] - 10) in phone.text()
    tap('0,c,-300', 3)
    assert save() == f'strap://sleep/save/s{a - 300}-{a}'
    tap('0,c,300')
    tap('0,d,-1800')
    assert save() == f'strap://sleep/save/w{b - 1800}-{b},s{b - 2100}-{b - 1800}'
    tap('0,d,1800', 2)
    assert save() == f'strap://sleep/save/s{b}-{b + 1800}' and hours(day['total'] + 30) in phone.text()
    # A sleep can touch the next one but never cover it.
    tap('0,d,1800', 6)
    assert save() == f"strap://sleep/save/s{b}-{one['start']}"
    page.locator('#view [data-discard]').click()
    assert page.locator('#view a[data-saved][href*="/save/"]').count() == 0
    # The night grows over a nap that was not one. The later span has to win.
    page.locator('#view [data-open="1"]').click()
    page.locator('#view [data-drop="1"]').click()
    tap('0,d,1800', (one['end'] - b) // 1800)
    end = b + (one['end'] - b) // 1800 * 1800
    assert save() == f"strap://sleep/save/w{one['start']}-{one['end']},s{b}-{end}", save()
    # New readings while editing move only what the owner has not chosen.
    grow = lambda by: phone.draw("(() => {const w=structuredClone(S.wellness), d=w.days.at(-2); d.start+=%d; d.end+=%d; w.asOf+=1; strapLocal({...S, now:S.now+1, wellness:w});})()" % (by, by))
    page.locator('#view [data-discard]').click()
    tap('0,d,-1800')
    grow(300)
    assert save() == f'strap://sleep/save/w{b - 1800}-{b + 300},s{b - 2100}-{b - 1800}', save()
    page.locator('#view [data-discard]').click()
    grow(0)
    # The night splits in two under a later end. The owner's time covers both.
    shape = lambda change: phone.draw("(() => {const w=structuredClone(S.wellness), d=w.days.at(-2); %s; w.asOf+=1; strapLocal({...S, now:S.now+1, wellness:w});})()" % change)
    tap('0,d,300')
    shape(f"d.episodes.unshift({{...d.episodes[0], start:{a}, end:{a + 7200}, restMin:120}}); d.start={a + 10800}")
    assert save() == f'strap://sleep/save/w{a}-{a + 7200},s{a}-{b + 300}', save()
    assert page.locator('#view [data-open]').count() == 3
    page.locator('#view [data-discard]').click()
    grow(0)
    # The night vanishes. All of the owner's time is saved, not just its new end.
    tap('0,d,300')
    shape('Object.assign(d, {start:null, end:null, restMin:null})')
    assert save() == f'strap://sleep/save/s{a}-{b + 300}', save()
    page.locator('#view [data-discard]').click()
    grow(0)
    # Change one nap, reject the other, add a third.
    page.locator('#view [data-open="1"]').click()
    tap('1,d,300')
    page.locator('#view [data-open="2"]').click()
    page.locator('#view [data-drop="2"]').click()
    page.locator('#view [data-nap]').click()
    assert save() == (f"strap://sleep/save/w{one['start']}-{one['end']},w{two['start']}-{two['end']},s{one['start']}-{one['end'] + 300},"
                      f"s{day['unsure'][0]['start']}-{day['unsure'][0]['end']}")
    assert ACTION.fullmatch(save()) and hours(day['total'] - 25 + 5 + 15) in phone.text()
    page.locator('#view a[data-saved]').first.click()
    page.wait_for_function("%s.querySelector('#view h1').innerText.startsWith('Sleep')" % SHADE)
    assert 'updating' in phone.text()
    # The answer from the app replaces the note.
    phone.draw("""(() => {const w=structuredClone(S.wellness), d=w.days.at(-2); d.episodes[0].restMin+=5; d.episodes[0].end+=300;
        w.asOf+=1; strapLocal({...S, now:S.now+1, wellness:w});})()""")
    assert 'updating' not in phone.text() and hours(day['total'] + 5) in phone.text()
    # No sleep found at all still leaves a way to add it.
    page.evaluate("demo('new')")
    phone.draw("(() => {const w=structuredClone(S.wellness); w.asOf+=2; w.priorDays=[]; for(const d of w.days) Object.assign(d,{start:null,end:null,restMin:null,totalMin:null,episodes:[],unsure:[],wakes:[],recovery:null}); strapLocal({...S,now:S.now+2,wellness:w});})()")
    phone.go('Sleep')
    assert 'No sleep found yet' in phone.text(), phone.text()
    page.locator('#view [data-go^="edit:"]').click()
    page.locator('#view [data-nap]').click()
    assert re.fullmatch(r'strap://sleep/save/s\d{10}-\d{10}', save())
    assert not phone.errors, phone.errors
    page.context.close()


def verify_live(browser, folder):
    phone = Phone(browser, folder)
    page = phone.page
    phone.go('Today')
    # A new pulse fills in one number. It must not rebuild any card.
    page.evaluate("window.cards = [...%s.querySelectorAll('#view > *')]" % SHADE)
    assert page.evaluate('strapPulse(171, [], null, Date.now()+5)')
    assert '171' in phone.text() and 'zone 4' in phone.text()
    assert page.evaluate("cards.every(c => c.isConnected)")
    # An identical snapshot keeps every card. A changed one replaces only its own.
    phone.draw('strapLocal({...S})')
    assert page.evaluate("cards.every(c => c.isConnected)")
    # Same second. A later one would make the app refuse the next live snapshot as old.
    phone.draw('strapLocal({...S, activeMin:88})')
    assert '88 min' in phone.text()
    assert page.evaluate("cards.filter(c => !c.isConnected).length") == 1
    # Touching a chart reads out one point and holds the redraw.
    chart = page.locator('#view .chart svg').first
    read = page.locator('#view .read').first
    before = read.inner_text()
    chart.scroll_into_view_if_needed()
    chart.dispatch_event('pointermove', {'clientX': 120, 'clientY': 300, 'pointerType': 'mouse'})
    assert 'bpm' in read.inner_text() and read.inner_text() != before
    chart.dispatch_event('pointerleave')
    assert read.inner_text() == before
    # Starting opens the workout screen, which waits for the app's answer.
    phone.go('Exercise')
    page.evaluate("%s.addEventListener('click', e => {if(e.target.closest('a')) e.preventDefault()}, true)" % SHADE)
    page.locator('#view [data-start=Strength]').click()
    page.wait_for_function("%s.querySelector('#view').innerText.includes('Starting')" % SHADE)
    phone.draw("demoLive('Strength')")
    text = phone.text()
    assert '25:0' in text and '142' in text and 'Zone 3' in text and 'Set 3' in text
    assert page.title() == 'Strap Lab · Sensor · workouts'
    # Wrist rotation above and below 35 deg/s, a second and a half apart.
    phone.draw("""() => { const base = Date.now()/1000; Date.now = () => (base+12)*1000;
        const a = [60, -60];
        for (let i = 0; i < 8; i++) { const v = Array(100).fill(a[i % 2]);
            strapBurst({kind:'motion', t:base + 4 + i, wave:{ax:v, wx:v, wy:Array(100).fill(1), wz:Array(100).fill(1)}}); } }""")
    reps = lambda: page.locator('#view [data-live=reps]').inner_text()
    assert reps() == '4', reps()
    page.locator('#view [data-reps="1"]').click()
    page.locator('#view [data-reps="1"]').click()
    page.locator('#view [data-reps="-1"]').click()
    assert reps() == '5'
    assert page.locator('#view [data-set]').get_attribute('href') == 'strap://workout/set/5'
    page.locator('#view [data-set]').click()
    phone.draw('strapStatus("",true,true)')
    assert reps() == '5', 'The count cleared before the set was saved'
    page.evaluate("demoLive('Strength', 3)")
    page.wait_for_function("%s.querySelector('[data-live=reps]').textContent === '0'" % SHADE)
    # The workout closing opens its result, and Back leads to Exercise.
    phone.draw("strapLocal({...S, now:Math.floor(Date.now()/1000), workout:null})")
    assert page.title() == 'Strap Lab · Health · workout:20'
    page.evaluate('strapBack()')
    assert page.locator('#view h1').inner_text() == 'Exercise'
    # Losing the strap never shows an old pulse as current.
    phone.draw("demoLive('Run')")
    page.locator('#view [data-go=live]').click()
    page.evaluate("(() => {const n=Date.now(); Date.now = () => n + 60000; document.dispatchEvent(new Event('visibilitychange'))})()")
    page.wait_for_timeout(1100)
    assert 'No recent pulse' in phone.text() and '142' not in phone.text()
    # Unlocking after a long time with no snapshot yet must not end the workout.
    page.evaluate("(() => {const n=Date.now(); Date.now = () => n + 600000; document.dispatchEvent(new Event('visibilitychange'))})()")
    phone.draw("strapStatus('',true,true)")
    assert page.locator('#view h1').inner_text().startswith('Run')
    assert page.locator('#view a[href="strap://workout/finish"]').is_visible()
    phone.draw("demoLive('Run')")
    assert page.locator('#view h1').inner_text().startswith('Run')
    # Leaving a screen with a finger still on its chart must not freeze it.
    page.locator('#view .chart svg').first.dispatch_event('pointerdown', {'clientX': 90, 'clientY': 300, 'pointerType': 'touch'})
    phone.go('Today')
    assert 'Recovery' in phone.text()
    assert not phone.errors, phone.errors
    page.context.close()


def verify_exercise(browser, folder):
    phone = Phone(browser, folder)
    page = phone.page
    links = lambda: page.locator('#view a').evaluate_all('l => l.map(a => a.getAttribute("href"))')

    def show(expression, now):
        """Put changed workouts on the page. i is the fixture's list."""
        phone.draw(f"(() => {{const i=structuredClone(V.workouts.items), T=S.wellness.days.at(-1); "
                   f"V.workouts={{...V.workouts,asOf:V.day.asOf+{now},items:({expression})}}; strapView(V.workouts);}})()")

    phone.go('Exercise')
    text = phone.text()
    assert 'Looks like a walk' in text and 'Steps for 26 of 28 minutes.' in text, text
    assert '166 steps/min' in text and 'By type' in text and 'Ride 64 min' in text, text
    assert [h for h in links() if '/8/' in h] == ['strap://workout/8/' + a for a in (
        'keep', 'dismiss', 'type/Run', 'type/Ride', 'type/Strength', 'type/Other')]
    # An unknown kind is asked openly, and says when movement is missing.
    show("i.map(s => s.id === 8 ? {...s, type:'Other', motion:null} : s)", 1)
    text = phone.text()
    assert 'What was this?' in text and 'the type is unknown' in text, text
    assert [h for h in links() if '/8/' in h] == ['strap://workout/8/type/' + t for t in (
        'Run', 'Walk', 'Ride', 'Strength', 'Other')] + ['strap://workout/8/dismiss']
    # A type guessed earlier, without movement, is not repeated as a finding.
    show("i.map(s => s.id === 8 ? {...s, type:'Walk', motion:null} : s)", 1.1)
    text = phone.text()
    assert 'What was this?' in text and 'Looks like' not in text and 'strap://workout/8/keep' not in links(), text
    show("i.map(s => s.id === 8 ? {...s, type:'Other', motion:{known:28, walk:9, run:0, ride:0}} : s)", 1.2)
    assert 'Raised pulse, steps for only 9 of 28 minutes.' in phone.text(), phone.text()
    assert all(ACTION.fullmatch(h) for h in links())
    page.locator('#view [data-go="session:9"]').click()
    text = phone.text()
    assert 'Movement by minute' in text and '35 min' in text and '6,350' in text, text
    assert 'looks more like' not in text
    phone.draw("strapView({...V['workout:9'],asOf:V.day.asOf+2,item:{...V['workout:9'].item,type:'Walk'}})")
    assert 'Your movement looks more like a run.' in phone.text()
    # Older workouts have no movement record.
    phone.go('Exercise', '[data-go="session:6"]')
    assert 'Movement by minute' not in phone.text() and 'steps/min' not in phone.text()

    # Exercise as heavy as the usual day takes 5 points, twice that 10, all at most 15.
    score = lambda: int(page.locator('#view .score .g b').first.inner_text())
    usual = page.evaluate("""() => {const v=[...S.wellness.priorDays,...S.wellness.days].slice(0,-1).slice(-7).map(d=>d.cardio).sort((a,b)=>a-b); return v[3]}""")
    show("i.filter(s => s.id < 8 && s.start < T.start)", 3)
    phone.go('Today')
    before = score()
    day = "{...i[0], start:T.end + %d, end:T.end + %d, load:%s, id:%d}"
    twice = 100 * (1 - (1 - usual / 100) ** 2)
    for n, (loads, cost) in enumerate((([usual], 5), ([twice], 10), ([usual, usual], 10), ([99, 100], 15))):
        show('[' + ','.join(day % (60 + 400 * k, 400 + 400 * k, load, 20 + k) for k, load in enumerate(loads)) + ']', 4 + n)
        assert score() == max(0, before - cost), (loads, before, score())
        assert f'{before} before exercise, {before - cost} after.' in phone.text()
    page.locator('#view [data-go="metric:recovery"]').first.click()
    assert score() == before - 15 and 'After strength training' in phone.text() and 'An estimate.' in phone.text(), phone.text()
    # A workout between the night and the nap. Every row shows the score at its own time.
    phone.draw("""(() => {const w=structuredClone(S.wellness), T=w.days.at(-1); w.asOf+=3;
        T.recoverySteps=[[T.end,411,60],[T.end+1800,456,67]]; strapLocal({...S,now:S.now+3,wellness:w});})()""")
    show('[' + day % (60, 400, usual, 30) + ']', 8)
    rows = page.locator('#view .row .r b').all_inner_texts()
    assert rows[:3] == ['60', '55', str(before - 5)] and score() == before - 5, rows
    # Before waking it belongs to the day before.
    show("[{...i[0], start:T.start - 4000, end:T.start - 3000}]", 9)
    assert score() == before and 'After strength' not in phone.text() and 'An estimate.' not in phone.text()
    assert not phone.errors, phone.errors
    page.context.close()


def verify_history(browser, folder):
    """A short retry is no alarm. History that stays stopped is."""
    phone = Phone(browser, folder)
    draws = iter(range(2, 99))

    def show(tab, status, stopped):
        phone.draw(f"strapLocal({{...S,now:S.now+{next(draws)},historyStatus:{status!r},historyStopped:{stopped!r}}})")
        phone.go(tab)
        return phone.text()

    row = lambda: phone.page.locator('#view .srow', has_text='Strap history')
    for status in ('History · unverified batch · retained on strap', 'History paused · local verification failed',
                   'History · phone copy unverified · retained on strap', 'History · range changed · sync with Mac'):
        for tab in ('Today', 'Device'):
            text = show(tab, status, '')
            assert 'Strap history stopped' not in text and 'nverified' not in text, (tab, text)
        assert 'checking ' in row().inner_text() and 'again' in row().inner_text() and not row().locator('.st.w').count()
    show('Device', 'History · sync with enrolled Mac to enable', '')
    assert row().locator('.st.w').count() == 1
    for reason, words in (('check', 'keep failing their check'), ('position', 'cannot find its place'),
                          ('mac', 'too old to continue')):
        for tab in ('Today', 'Device'):
            # The status line moves on between two tries. The card stays.
            text = show(tab, 'History · checking strap clock', reason)
            assert 'Strap history stopped' in text and words in text, (tab, reason, text)
        assert 'stopped' in row().inner_text() and row().locator('.st.w').count() == 1
    assert 'Strap history stopped' not in show('Today', 'History · saved on Pixel', '')
    # With recording off nothing is retried, and that has its own card.
    phone.draw('strapDirect(false,true)')
    assert 'Strap history stopped' not in show('Today', 'History · waiting for recording', 'check')
    assert not phone.errors, phone.errors
    phone.page.context.close()


def verify_numbers(browser, folder):
    phone = Phone(browser, folder)
    page = phone.page
    # Points shown must be the parts of the score itself: 50 + 14(x0-x1-x2)/3 + 5x3.
    phone.go('Today', '[data-go="metric:recovery"]')
    shown = page.locator('#view .driver .r b').all_inner_texts()
    assert shown == ['+4.2', '+3.3', '−2.3', '−1.8'], shown
    # The usual range is the middle 60 percent of the days before today.
    page.evaluate("strapBack()")
    phone.go('Trends')
    band = page.evaluate("""() => {const v=[...S.wellness.priorDays,...S.wellness.days].slice(0,-1).map(d=>d.hrv).sort((a,b)=>a-b);
        const q=p=>{const x=(v.length-1)*p,i=x|0;return v[i]+(v[Math.min(i+1,v.length-1)]-v[i])*(x-i)};return [q(.2),q(.8)].map(x=>x.toFixed(0))}""")
    axis = page.locator('#view .chart').first.locator('text').all_text_contents()
    assert all(b in axis for b in band), (band, axis)
    # A session's zones add up to its recorded time.
    phone.go('Exercise', '[data-go="session:9"]')
    assert '45 min' in phone.text() and 'zone 3' in phone.text() and '−31 bpm' in phone.text()
    # Hostile text from any source stays text.
    evil = '<img src=x onerror=alert(1)>'
    phone.draw("""(() => {const e='%s', w=V.workouts;
        strapLocal({...S,now:S.now+2,warning:e,historyStatus:'History · unverified '+e,driveStatus:e});
        strapView({...w,asOf:w.asOf+1,items:w.items.map(i=>({...i,type:e}))});})()""" % evil)
    phone.draw("strapView({...V['workout:9'],asOf:V.day.asOf+1,item:{...V['workout:9'].item,type:'%s'}})" % evil)
    phone.go('Exercise', '[data-go="session:9"]')
    assert page.locator('#view img').count() == 0 and '<img' in phone.text()
    for tab in ('Today', 'Exercise', 'Device'):
        phone.go(tab)
        assert page.locator('#view img').count() == 0 and '<img' in phone.text(), tab
    assert not phone.errors, phone.errors
    page.context.close()
    # Zones with half-hour offsets and daylight saving still find local midnight.
    for zone in ('Pacific/Auckland', 'America/St_Johns', 'Asia/Kolkata'):
        phone = Phone(browser, folder, zone=zone)
        for tab in ('Today', 'Sleep', 'Trends'):
            phone.go(tab)
            assert 'could not be drawn' not in phone.text(), (zone, tab)
            labels = phone.page.locator('#view .chart').nth(int(tab == 'Sleep')).locator('text').all_text_contents()
            assert tab == 'Trends' or sum(t.endswith(':00') for t in labels) >= 3, (zone, tab, labels)
        assert not phone.errors, phone.errors
        phone.page.context.close()


def verify_hidden(browser, folder):
    phone = Phone(browser, folder)
    page = phone.page
    page.evaluate("""() => {Object.defineProperty(document,'hidden',{get:()=>true,configurable:true});
        document.dispatchEvent(new Event('visibilitychange'));
        window.changes=0; new MutationObserver(m=>changes+=m.length).observe(%s.querySelector('#view'),{childList:true,subtree:true,characterData:true});}""" % SHADE)
    page.evaluate("strapPulse(99,[],null,Date.now()+9)")
    phone.draw("strapLocal({...S,now:S.now+3,activeMin:91})")
    page.wait_for_timeout(1200)
    assert page.evaluate('changes') == 0, 'A hidden page was redrawn'
    page.evaluate("Object.defineProperty(document,'hidden',{get:()=>false,configurable:true}); document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for_timeout(50)
    assert '91 min' in phone.text() and '99' in phone.text()
    page.context.close()


def verify_failure(browser, folder):
    """A screen that cannot be drawn still leaves a way to stop recording."""
    phone = Phone(browser, folder)
    page = phone.page
    phone.go('Device')
    phone.draw("strapView({...V.day,asOf:V.day.asOf+1,coverage:Object.assign(Array(96).fill(90),{forEach(){throw Error('synthetic')}})})")
    assert 'could not be drawn' in phone.text()
    assert page.locator('#view a[href="strap://stop"]').is_visible()
    assert page.evaluate('strapViewAck(true)') == 0
    phone.draw("strapView({...V.day,asOf:V.day.asOf+2})")
    assert 'could not be drawn' not in phone.text() and page.evaluate('strapViewAck(true)') == 2
    phone.draw("strapLocal({...S,now:S.now+5,phoneDrain:{state:'ready',rows:[{perHour:1}]}})")
    assert 'could not be drawn' not in phone.text()
    assert phone.errors and all('synthetic' in e for e in phone.errors), phone.errors
    page.context.close()


BEHAVIOUR = [verify_failure, verify_views, verify_actions, verify_navigation, verify_sleep, verify_live, verify_exercise, verify_history, verify_numbers, verify_hidden]


def main(args):
    if not args:
        jobs = [[f.__name__] for f in BEHAVIOUR] + [[str(w), s] for w, s in SIZES]
        running, failed = [], False
        while jobs or running:
            while jobs and len(running) < 4:
                job = jobs.pop(0)
                running.append((job, subprocess.Popen([sys.executable, '-B', __file__, *job], stdout=subprocess.PIPE,
                                                      stderr=subprocess.STDOUT, text=True)))
            job, process = running.pop(0)
            output = process.communicate()[0]
            if process.returncode:
                failed = True
                print(' '.join(job), 'FAILED\n' + output[-2500:])
        if failed:
            raise SystemExit(1)
        print('Main phone screens passed: views, actions, navigation, sleep corrections, live workout, exercise, strap history, numbers, hidden page, '
              + ', '.join(f'{w} px {s}' for w, s in SIZES) + '.')
        return
    with tempfile.TemporaryDirectory() as folder, sync_playwright() as pw:
        browser = pw.chromium.launch(channel='chrome', headless=True)
        try:
            if args[0].isdigit():
                verify_layout(browser, folder, int(args[0]), args[1])
            else:
                {f.__name__: f for f in BEHAVIOUR}[args[0]](browser, folder)
        finally:
            browser.close()


if __name__ == '__main__':
    main(sys.argv[1:])
