"""Build the same read-only phone UI for the local web viewer and Android."""
import json
from pathlib import Path


HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent


def _sections(filename):
    """Export only tagged, non-overlapping read-only presentation fragments."""
    source = (PROJECT / filename).read_text(encoding='utf-8')
    parts = {}
    for start, end in (('<!--', '-->'), ('/*', '*/')):
        opening, closing = start + 'phone:', start + '/phone' + end
        rest = source
        while opening in rest:
            before, _, content = rest.partition(opening)
            name, marker, content = content.partition(end)
            body, closed, rest = content.partition(closing)
            if (closing in before or not marker or not closed or not name.isidentifier() or name in parts
                    or opening in body or not body.strip()):
                raise ValueError(f'Invalid phone fragment in {filename}')
            parts[name] = body
        if closing in rest:
            raise ValueError(f'Unmatched phone fragment in {filename}')
    return parts


def _coach():
    # Keep forms, personal inputs, alarm actions and the Mac client out of this build.
    html = _sections('coach.html')
    markup = ''.join(html[k] for k in ('beforeForms', 'training', 'activity', 'stress'))
    markup = markup.replace('<h2>Today</h2>', '<h2>Daily view</h2>')
    script = _sections('coach.js')
    code = ''.join(script[k] for k in ('common', 'nav', 'render', 'breath'))
    return markup, script['trends'] + "const renderCoach=(()=>{\n" + code + 'return render;})();\n'


def page():
    """Return a self-contained HTML string with no personal data or credentials."""
    monitor = _sections('monitor.html')
    coach_html, coach_js = _coach()
    css = (HERE / 'shell.css').read_text(encoding='utf-8')
    screens = 'const DESIGN_CSS=' + json.dumps((HERE / 'design.css').read_text(encoding='utf-8')) + ';\n'
    screens += (HERE / 'design.js').read_text(encoding='utf-8')
    js = (HERE / 'shell.js').read_text(encoding='utf-8')
    views = ('let data;const portableData=true;\n' + ''.join(
        monitor[k] for k in ('format', 'metrics', 'inventoryJS', 'draw', 'console', 'drain')))
    head = '<!doctype html>\n' + monitor['head'] + '<title>Strap Lab</title>' + monitor['layout']
    pulse = '<article>' + monitor['pulse'] + '</article>'
    waves, night, pairs = monitor['waves'], monitor['night'], monitor['pairs']
    retained, inventory, power = monitor['retained'], monitor['inventory'], monitor['power']
    output = (head + SCREENS + HEALTH + '<section class="console" id="pulseConsole">' + pulse + '</section>'
            + '<section class="hero"><div id="tabs" class="tags"></div><div id="primary"></div></section>'
            + coach_html + '<div id="research" hidden>' + night + '</div></details>'
            + '<footer>Personal wellness estimates only. Measurements cannot diagnose illness or guide treatment.</footer></section>'
            + SENSOR + '<div id="sensorInventory" hidden>' + inventory + '</div>'
            + SENSOR_ARCHIVE + '<div id="sensorEvidence" hidden>' + pairs + '</div>'
            + '<section class="console" id="console" hidden>' + waves + '</section>'
            + SENSOR_DETAILS + power + retained + '</div>'
            + PRIVACY + '<footer>*Motion scales are experimental.</footer></section></div></div></main>'
            + '<style>' + css + '</style><script>\n(()=>{\n"use strict";\n'
            + views + coach_js + js + screens + '\n})();\n</script>\n'
            + '<!--PHONE_CLIENT--></body></html>')
    if any(token in output for token in ('<form', '/api/', 'fetch(', 'Authorization:', 'data-control')):
        raise ValueError('Phone viewer included a Mac control or network client')
    return output


# The main screens are drawn by design.js inside this element. The two older
# reports keep every reading and open from Today, Trends and Device.
SCREENS = """
<div id="app"><div id="legacy" hidden>
<header><button id="partBack" type="button" aria-label="Back"><svg viewBox="0 0 24 24" aria-hidden="true"><path d="M15 5l-7 7 7 7"/></svg></button>
<h1 id="partTitle"></h1><small id="localDate"></small></header>
<div id="partActions"></div>
"""

HEALTH = """
<section id="healthPanel" aria-labelledby="partTitle" data-hub="today">
 <div id="hubBar" class="m3-hubs" role="group" aria-label="Health sections">
  <button type="button" data-hub="today" aria-pressed="true">Today</button>
  <button type="button" data-hub="fitness" aria-pressed="false">Fitness</button>
  <button type="button" data-hub="sleep" aria-pressed="false">Sleep</button>
  <button type="button" data-hub="vitals" aria-pressed="false">Vitals</button>
 </div>
 <section id="phoneToday" hidden aria-label="Daily estimates">
  <div class="dawn">
   <div class="row"><h1>Today</h1><small id="localAge"></small></div>
   <div class="numbers" id="nightNumbers"></div>
   <p id="nightContext"></p>
  </div>
  <details id="baselineReview" hidden>
   <summary id="baselineLabel"></summary>
   <p class="explain">The Pixel compares today with the previous 21 wake dates. A reference needs a confirmed end, three recorded hours of main sleep, resting pulse and at least three HRV and breathing windows each.</p>
   <div id="baselineList"></div>
  </details>
  <div id="pixelRest" hidden>
   <h2>Pixel sleep</h2>
   <p class="explain">Last 7 days by wake date. Totals include naps and exclude wake-ups. All sleep counts towards recovery. HRV, resting pulse and breathing come from the main sleep. Quiet wakefulness can resemble sleep.</p>
   <div id="pixelRestList"></div>
  </div>
 </section>
 <details id="pixelBrief" class="box pixel-brief" hidden>
  <summary id="briefTitle">Reading times</summary>
  <p id="briefSource"></p><p id="briefValues"></p>
 </details>
 <section id="hubEmpty" class="box hub-empty" hidden aria-live="polite"></section>
 <div id="pixelCards" hidden>
  <section id="direct" class="box" hidden aria-label="Heart rate on this phone">
   <div class="row"><h2>Heart rate</h2><span class="direct-pill" id="directState">Waiting</span></div>
   <div class="direct-reading">
    <strong id="directHR">—</strong><span>bpm</span><span class="zone-badge direct-zone" id="directZone" hidden></span>
    <div id="directSpark" class="direct-spark" hidden aria-hidden="true"></div>
   </div>
   <small id="directNote"></small>
   <div class="measures">
    <div>Last RR<b id="directRR">—</b><small id="rrTime"></small></div>
    <div>5m HRV<b id="directHRV">—</b><small id="hrvTime"></small></div>
    <div>5m pulse<b id="localMean">—</b><small id="meanTime"></small></div>
   </div>
   <p class="explain" id="intervalNote" hidden></p>
  </section>
  <section id="localVitals" class="box" hidden>
   <h2>Overnight vitals</h2>
   <small id="vitallabel" hidden></small>
   <div id="localQuality">
    <div class="measures" id="nightVitals"></div>
    <div class="row" id="localStress"><h2>Quiet stress</h2><b id="stressValue"></b></div>
    <p class="explain" id="stressNote"></p>
   </div>
  </section>
  <section id="pixelTimeline" class="box" hidden aria-label="Phone history and activity">
   <div id="pixelActivity"></div><div id="phoneHistory"></div>
   <small id="chartRefresh" hidden></small>
  </section>
 </div>
 <p id="healthSummary" hidden></p>
 <section id="phoneTrends" class="box" hidden>
  <h2>Daily trends</h2>
  <p class="explain" id="pixelWeek" hidden></p>
  <p class="explain" id="trendSource" hidden></p>
  <div id="localLens" class="day-lens"></div>
  <div id="phoneJump">
   <button type="button" id="jumpDirect" hidden>Heart rate ↑</button>
   <button type="button" id="jumpArchive" hidden>Mac archive ↓</button>
  </div>
 </section>
 <section id="phoneEmpty">
  <div class="cap">Getting started</div><h1>Record on this phone</h1>
  <p>Tap Record and choose Standard or Allow controls. Confirm only your own strap. You can record away from a Mac.</p>
 </section>
 <details id="phoneReport" open hidden>
  <summary class="phoneTitle">
   <span class="archiveTitle">Mac archive</span><span class="pill" id="phoneAge"></span>
   <small id="archiveHint"></small>
  </summary>
"""

SENSOR = """
<section id="sensorPanel" aria-labelledby="partTitle" hidden>
 <section id="strapOverview">
  <div class="dawn">
   <div class="row"><h1>Strap status</h1><small id="strapState">Recording off</small></div>
   <div class="numbers">
    <div><span>Battery</span><b id="directBattery">—</b><small>strap charge</small></div>
    <div><span>Motion</span><b id="motionRate">—</b><small id="motionUnit">per axis</small></div>
    <div><span>Optical</span><b id="opticalRate">—</b><small id="opticalUnit">per channel</small></div>
   </div>
   <p id="rateSource" hidden></p>
   <p id="radioNotice" hidden></p>
   <p id="sensorWindow" hidden></p>
   <p id="chargeHold" hidden>Charge the strap above 25% to start motion, optical and history capture. Pulse can continue.</p>
  </div>
  <div id="pixelSignals" hidden aria-label="Recent Bluetooth signals">
   <span id="pulseSignal"></span><span id="motionSignal"></span><span id="opticalSignal"></span>
  </div>
 </section>
 <p id="recorderStatus" role="status"></p>
 <section id="directBursts" class="box" hidden>
  <div class="row"><h2>Raw signals</h2><span class="direct-pill">Live · Pixel</span></div>
  <div hidden><div class="row"><small id="liveMotionLabel">Motion</small><button type="button" id="liveAxis" aria-label="Cycle live motion axis"></button></div><div class="mini-trace" id="directImu"></div></div>
  <div hidden><div class="row"><small id="liveOpticalLabel">Optical signal</small><button type="button" id="liveLane" aria-label="Cycle live optical channel"></button></div><div class="mini-trace" id="directLight"></div></div>
 </section>
 <section id="pixelPower" class="box" hidden>
  <div class="row"><h2>Pixel battery</h2><span class="pill" id="powerState"></span></div>
  <div id="powerResult" hidden>
   <small id="powerWindow"></small>
   <div class="powerReading"><b id="powerRate"></b><span id="powerCounter"></span></div>
   <div id="powerLevels"></div>
   <small id="powerQuality"></small>
  </div>
  <p id="powerHint"></p>
  <details id="powerHistory" hidden>
   <summary>View and combine locked intervals</summary>
   <small>Select readings to combine their measured time. Gaps between intervals are left out.</small>
   <div id="powerRows" class="drainList"></div>
  </details>
  <small>Whole phone, including other apps. Measured locally while recording is enabled, Bluetooth is on and the phone is locked and unplugged.</small>
  <details id="recorderStats" hidden>
   <summary>Recorder diagnostics</summary>
   <select id="statsRange" aria-label="Recorder diagnostics interval"></select>
   <div id="statsRows"></div>
   <small>Priority shows requests accepted by Android. Your paired Mac can receive locked battery summaries and retry counts when enabled. No Mac sync means no successful exchange during the lock. Other apps also affect battery use.</small>
  </details>
 </section>
 <section class="box" id="syncPanel">
  <div class="row"><h2>Sync &amp; storage</h2><span class="pill" id="phoneLink" role="status">Offline</span></div>
  <p id="phoneMessage" role="status">Waiting for the Mac</p>
  <section id="syncCards" hidden></section>
  <p id="pixelSummary" hidden></p>
  <div id="phoneDates" hidden><div id="phoneSynced"></div><div id="phoneLast"></div></div>
  <p class="note" id="pairHint" hidden></p>
 </section>
 <section id="sensorNight" class="box" hidden></section>
"""

SENSOR_ARCHIVE = """
 <section id="sensorTrends" class="box" hidden>
  <h2>Paired waveforms</h2>
  <div id="sensorLens" class="day-lens"></div>
  <small id="restCoverage"></small>
 </section>
 <div id="sensorReport" hidden>
  <div class="row phoneTitle"><h1 class="archiveTitle">Mac archive</h1><small id="sensorAge"></small></div>
"""

SENSOR_DETAILS = """
 <section class="box">
  <h2>Signal quality</h2>
  <small id="coverage"></small>
  <div id="sensorVitals"></div>
 </section>
 <section class="hero"><div id="sensorTabs" class="tags"></div><div id="sensorPrimary"></div></section>
"""

PRIVACY = """
<details id="privacy">
 <summary>Recording, privacy and wellness</summary>
 <p>Strap Lab is independent and unaffiliated with WHOOP. Use only a strap you own or are authorized to use. Treat estimates as personal wellness trends. They cannot diagnose illness or guide medical treatment.</p>
 <p><b>Standard</b> reads Bluetooth heart rate, beat intervals and battery when available. <b>Allow controls</b> also permits firmware queries and high-rate stream changes. Extra sensors can increase battery use and interrupt another connection. Stop recording before changing modes.</p>
 <p><b>Strap history</b> can download automatically in Allow controls mode, even away from the Mac. This requires an enrolled strap, supported firmware and a recording start time synced from the Mac. The phone verifies each saved batch before acknowledging it. This may free the strap’s copy. History can fill gaps in pulse readings. It cannot restore missed high-rate waveforms.</p>
 <p>Green dots show recent phone signals. Live pulse expires after 6 seconds, waveforms after 10 seconds and battery after 3 minutes. Opening Device starts the live waveform preview. Recording continues on every screen. Today shows the last available pulse with its source and age. Readings 30 seconds or older are marked stale. Workouts use the pulse already saved on this phone. A suggested workout comes from pulse and movement and counts only after you confirm it. The Raw pairs chart counts complete matching motion and optical frames by second.</p>
 <p>RR is the interval between beats. Five-minute HRV uses filtered RMSSD from at least 60 adjacent beat pairs. If a current estimate is unavailable, the phone can show the last qualifying HRV or quiet stress window from the past 24 hours with its original time.</p>
 <p>Pixel activity and cardio include the current partial window. The phone checks completed five-minute windows across the whole day for still movement and lower pulse. A sleep ends once you have been awake for 30 minutes. Naps of 20 minutes or more count, and shorter ones wait for your answer. You can correct any time, and your times win. Sleep can include quiet awake time. Recovery needs at least three hours of main sleep, HRV, breathing and resting pulse, plus three earlier qualifying nights. Stress needs quiet periods with movement data. The Mac report estimates stages separately and can give different results.</p>
 <p>Readings and saved reports use private app storage. Pairing enables automatic two-way sync over trusted Wi-Fi, including raw phone readings. <b>Sync Mac</b> refreshes the Mac report. Phone recording and strap history run independently.</p>
 <p>Strap Lab uploads encrypted recordings to your Google Drive by itself. No other app is needed. Upload links come from a script in your own Google account, so the Mac can be off. Without that script, the paired Mac supplies them. The phone uploads about once an hour, or sooner when a full file is waiting, over Wi-Fi or mobile data. Recordings the Mac has already checked in Drive are not sent again. If no link is available, recordings stay on the phone. The phone removes raw frames older than 24 hours only after the Mac has downloaded and checked the Drive copy. Mac HTML reports and CSV exports are unencrypted. Keep them private.</p>
</details>
"""
