"""Build the same read-only phone UI for the local web viewer and Android."""
from pathlib import Path


HERE = Path(__file__).resolve().parent
PROJECT = HERE.parent


def _part(source, start, end):
    """Reuse only named presentation sections. Fail on template drift."""
    first = source.index(start)
    return source[first:source.index(end, first)]


def _coach():
    markup = (PROJECT / 'coach.html').read_text(encoding='utf-8')
    # Exclude write controls entirely, including the wake-time and session forms.
    markup = (markup[:markup.index('<div data-control>')] + '</div></div>\n'
              + _part(markup, '<div id="trainPane"', '<form data-control')
              + '</div>' + _part(markup, '<div><h3>Activity', '<div data-control>')
              + '</div></div>\n' + markup[markup.index('<div id="stressPane"'):])
    markup = markup.replace('<h2>Today</h2>', '<h2>Daily view</h2>')
    script = (PROJECT / 'coach.js').read_text(encoding='utf-8')
    # Register the renderer once. Re-rendering data must not restart breathwork.
    code = (_part(script, 'const names=', 'const activities=')
            + _part(script, 'let snapshot,selected=', "daily.querySelectorAll(")
            + _part(script, 'function tile(', ' if(!loaded){') + '}\n'
            + _part(script, 'let breathing=', 'if(fixed)'))
    code = code.replace("(fixed?'offline':'updated '+local(c.now))", "local(c.now)")
    return markup, "const renderCoach=(()=>{\n" + code + 'return render;})();\n'


def page():
    """Return a self-contained HTML string with no personal data or credentials."""
    monitor = (PROJECT / 'monitor.html').read_text(encoding='utf-8')
    coach_html, coach_js = _coach()
    css = (HERE / 'shell.css').read_text(encoding='utf-8')
    js = (HERE / 'shell.js').read_text(encoding='utf-8')
    # No Mac HTTP client, recorder controls, or live-session URL in this document.
    views = (_part(monitor, 'const el=', 'let span=')
             + 'let key="hr",data;const portableData=true;\n'
             + _part(monitor, 'const metrics=', 'function range(')
             + _part(monitor, 'function draw()', 'function show(')
             + _part(monitor, 'let cursor=', 'async function stream('))
    head = monitor[:monitor.index('<title>')] + '<title>Strap Lab</title>'
    head += _part(monitor, '<style>', '<nav id="nav"')
    console = _part(monitor, '<section class="console"', '<!--DAILY-->')
    chart = _part(monitor, '<div class="grid">', '<section class="box matrix"')
    evidence = _part(monitor, '<div class="grid" id="research"', '<section class="box"><div class="cap">Connection')
    return (head + TOP + console + coach_html + chart + evidence + FOOTER
            + '<style>' + css + '</style><script>\n(()=>{\n"use strict";\n'
            + views + coach_js + js + '\n})();\n</script>\n'
            + '<!--PHONE_CLIENT--></body></html>')


TOP = """
<div class="pill" id="phoneLink" role="status">Offline</div></header>
<p id="phoneMessage" role="status">Waiting for the Mac</p>
<details id="privacy">
 <summary>Recording, privacy and wellness</summary>
 <p>Strap Lab is independent and unaffiliated with WHOOP. Use only a strap you own or are authorized to use. Treat estimates as personal wellness trends. They cannot diagnose illness or guide medical treatment.</p>
 <p><b>Standard</b> uses Bluetooth heart rate, beat intervals and battery when the strap offers them.
 <b>Allow controls</b> permits proprietary queries and stream changes during this phone session.
 Extra sensors can increase battery use and interrupt another connection. Stop recording before changing modes.</p>
 <p>Readings and saved reports use private app storage. Pairing enables automatic two-way sync with your Mac over trusted Wi-Fi, including raw phone readings. The Mac has separate recording controls.</p>
 <p>Optional encrypted Google Drive backups require a configured Mac. Uploads can use mobile data. Without verified backups, recordings can fill local storage. Mac HTML reports and CSV exports are unencrypted. Keep them private.</p>
</details>
<section id="direct" hidden aria-label="Direct strap measurements">
 <div class="row"><h2>On this phone</h2><span id="directState">Waiting</span></div>
 <div class="direct-reading"><strong id="directHR">—</strong> bpm</div>
 <div class="measures">
  <div>Last RR<b id="directRR">—</b></div>
  <div>HRV estimate<b id="directHRV">—</b></div>
  <div>Charge<b id="directBattery">—</b></div>
 </div>
 <small id="directNote">Waiting for fresh heart rate and beat intervals.</small>
</section>
<p id="pixelSummary" style="white-space:pre-line;font-size:14px;line-height:1.55;margin:10px 0"></p>
<section id="phoneEmpty">
 <div class="cap">Getting started</div><h1>Record on this phone</h1>
 <p>Tap Record and choose Standard or Allow controls. Confirm only your own strap. You can record away from a Mac.</p>
 <p>Pairing is optional. To sync with an enrolled Mac, connect both devices to the same trusted Wi-Fi and tap Pair Mac. The last report stays available offline.</p>
</section>
<div id="phoneReport" hidden>
 <div class="row phoneTitle"><h1>Mac archive</h1><span class="pill" id="phoneAge"></span></div>
 <div id="phoneDates"><div id="phoneSynced"></div><div id="phoneLast"></div></div>
"""

FOOTER = """
</div>
<footer>Read-only Mac report · Measurements are for personal trends.
*Motion scales are experimental.</footer>
</div></main>
"""
