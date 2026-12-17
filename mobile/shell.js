// The network client and native reader supply data. No credentials enter this renderer.
let online = false;
let current = null;
let reportRevision = 0;
let directEnabled = false;
let directImu = null;
let directLight = null;
let localData = null;
const burstLifetime = 10;
const age = t => Date.now() / 1000 - t;
const recent = (t, seconds) => Number.isFinite(t) && age(t) >= -5 && age(t) < seconds;
const valid = Number.isFinite;

// The Mac archive has its own freshness clock. Battery or motion packets do
// not prove pulse is arriving and must never suppress the phone timeline.
const validPulse = (t, bpm) => valid(t) && t > 0 && age(t) >= -5 &&
    valid(bpm) && bpm >= 30 && bpm <= 240;
function latestPoint(series, source) {
    const points = series?.points;
    if (!Array.isArray(points)) return null;
    for (let i = points.length - 1; i >= 0; --i) {
        const [t, bpm] = points[i];
        if (validPulse(t, bpm)) return {t, bpm, source};
    }
    return null;
}
const macPulseTime = () => latestPoint(data?.hr, 'Mac')?.t;
window.strapMacCurrent = () => online && recent(data?.now, 75) && recent(macPulseTime(), 30);

// Both panels stay mounted. Only previews depend on visibility. The native
// recorder persists every frame regardless of the visible dashboard.
const dashboards = [
    {tab:el('healthTab'), panel:el('healthPanel'), tabs:el('tabs'), chart:el('primary'), metric:'hr'},
    {tab:el('sensorTab'), panel:el('sensorPanel'), tabs:el('sensorTabs'), chart:el('sensorPrimary'), metric:'battery'}
];
let activeView = dashboards[0];
const sensorVisible = () => !document.hidden && activeView === dashboards[1];
const healthVisible = () => !document.hidden && activeView === dashboards[0];
function selectView(next) {
    if (activeView === next) return;
    activeView = next;
    for (const view of dashboards) {
        view.panel.hidden = view !== next;
        view.tab.tabIndex = view === next ? 0 : -1;
        view.tab.setAttribute('aria-selected', String(view === next));
    }
    // The local WebView observes this title to skip unused waveform JSON.
    document.title = next === dashboards[1] ? 'Strap Lab · Sensor' : 'Strap Lab · Health';
    if (data) {
        draw();
        if (sensorVisible()) drawArchiveWaves();
    }
    ageReadings();
    window.scrollTo(0, 0);
}
for (const view of dashboards) {
    view.tab.onclick = () => selectView(view);
    view.tab.onkeydown = event => {
        const key = event.key;
        if (!['ArrowLeft','ArrowRight','Home','End'].includes(key)) return;
        event.preventDefault();
        const next = key === 'Home' ? dashboards[0] : key === 'End' ? dashboards[1] :
            dashboards.find(other => other !== view);
        selectView(next);
        next.tab.focus();
    };
}
for (const [k,[name]] of Object.entries({...metrics, ...extraMetrics})) {
    const view = k === 'hr' || k === 'rr' ? dashboards[0] : dashboards[1];
    const button = document.createElement('button');
    button.textContent = name;
    button.dataset.key = k;
    button.onclick = () => { view.metric = k; if (data) draw(); };
    view.tabs.append(button);
}
function draw() {
    // Measure the visible chart only. Optional channels can disappear when
    // changing the report period. Fall back within the same dashboard.
    const view = activeView;
    if (view.metric in extraMetrics && !data[view.metric]?.n) view.metric = 'battery';
    for (const button of view.tabs.children) {
        const k = button.dataset.key;
        button.hidden = k in extraMetrics && !data[k]?.n;
        button.classList.toggle('active', k === view.metric);
        button.setAttribute('aria-pressed', String(k === view.metric));
    }
    drawMetric(view.metric, view.chart);
}
el('axis').onclick = cycleAxis;
window.addEventListener('resize', () => { if (data) draw(); });
const themeBtn = el('themeToggle');
if (themeBtn) {
    themeBtn.onclick = () => {
        const root = document.documentElement;
        const dark = root.dataset.theme === 'dark' ||
            (!root.dataset.theme && matchMedia('(prefers-color-scheme: dark)').matches);
        root.dataset.theme = dark ? 'light' : 'dark';
    };
}
const hubBar = el('hubBar'), healthRoot = el('healthPanel');
const hubPane = {today: 0, fitness: 2, sleep: 1, vitals: 0};
let hubDefaultApplied = true;
function syncHubEmpty() {
    const box = el('hubEmpty');
    if (!box || !healthRoot) return;
    const hub = healthRoot.dataset.hub || 'today';
    if (hub === 'today') { box.hidden = true; return; }
    const hasArchive = !el('phoneReport').hidden;
    const hasContent = hub === 'fitness'
        ? (!el('direct').hidden || !el('pixelTimeline').hidden || hasArchive)
        : hub === 'sleep'
            ? (!el('phoneToday').hidden || !el('localVitals').hidden || hasArchive)
            : (!el('localVitals').hidden || !el('phoneTrends').hidden || hasArchive);
    box.hidden = hasContent;
    if (hasContent) return;
    const copy = {
        fitness: ['Waiting for Fitness data', 'Start recording or connect to your Mac to view live heart rate, zones and cardio load.'],
        sleep: ['Waiting for Sleep summary', 'Overnight quiet rest appears on this phone after recording overnight. Four-stage sleep estimates come from your Mac report.'],
        vitals: ['Waiting for Vitals summary', 'Overnight HRV, resting heart rate, breathing and personal trends appear once a summary is ready or Mac sync completes.']
    }[hub] || ['Waiting for data', 'Return to Today to view live readings.'];
    let dated = '';
    const lastDay = wellness?.days?.at(-1);
    if (lastDay && valid(wellness?.asOf)) {
        const parts = hub === 'sleep'
            ? [valid(lastDay.restMin) ? 'Quiet rest ' + shortDuration(lastDay.restMin) : '',
               valid(lastDay.rhr) ? 'RHR ' + number(lastDay.rhr) + ' bpm' : '']
            : hub === 'vitals'
                ? [valid(lastDay.hrv) ? 'HRV ' + number(lastDay.hrv) + ' ms' : '',
                   valid(lastDay.rhr) ? 'RHR ' + number(lastDay.rhr) + ' bpm' : '',
                   valid(lastDay.resp) ? 'Breathing ' + number(lastDay.resp) + ' / min' : '']
                : [valid(lastDay.cardio) ? 'Cardio ' + number(lastDay.cardio) : ''];
        const summary = parts.filter(Boolean).join(' · ');
        if (summary) dated = '<div class="hub-stale">Last saved summary (' + esc(dt(wellness.asOf)) + ') · ' + esc(summary) + '</div>';
    }
    const html = '<h2>' + esc(copy[0]) + '</h2><p>' + esc(copy[1]) + '</p>' + dated +
        '<button type="button" id="hubBackToday">Back to Today</button>';
    if (box.dataset.rendered !== html) {
        box.dataset.rendered = html;
        box.innerHTML = html;
        const back = el('hubBackToday');
        if (back) back.onclick = () => setHub('today');
    }
}
function setHub(hub) {
    if (!hubBar || !healthRoot) return;
    healthRoot.dataset.hub = hub;
    for (const btn of hubBar.querySelectorAll('button')) {
        btn.setAttribute('aria-pressed', String(btn.dataset.hub === hub));
    }
    if (hub !== 'today') {
        if (!archive.hidden) {
            archiveChosen = true;
            archive.open = true;
            if (window._strapCoachSelect && hub in hubPane) {
                window._strapCoachSelect(hubPane[hub]);
            }
            hubDefaultApplied = true;
        } else {
            hubDefaultApplied = false;
        }
    } else {
        hubDefaultApplied = true;
        if (window._strapCoachSelect) window._strapCoachSelect(0);
    }
    syncHubEmpty();
    if (data && activeView === dashboards[0]) draw();
}
if (hubBar && healthRoot) {
    for (const btn of hubBar.querySelectorAll('button')) {
        btn.onclick = () => setHub(btn.dataset.hub);
    }
}

// Show the phone's overview first. Leave the Mac report expanded for the
// browser viewer and never collapse a view the user has interacted with.
const archive = el('phoneReport');
let archiveChosen = false;
for (const event of ['pointerdown', 'keydown', 'click']) {
    archive.addEventListener(event, () => { archiveChosen = true; }, true);
}
archive.addEventListener('toggle', () => {
    if (archive.open && data && activeView === dashboards[0]) draw();
});
function groupArchive() {
    const curHub = healthRoot?.dataset?.hub || 'today';
    if (curHub !== 'today') {
        if (!archive.hidden && !hubDefaultApplied) {
            archiveChosen = true;
            archive.open = true;
            if (window._strapCoachSelect && curHub in hubPane) {
                window._strapCoachSelect(hubPane[curHub]);
            }
            hubDefaultApplied = true;
        }
        return;
    }
    if (!archiveChosen && !archive.hidden && !el('phoneToday').hidden &&
        validPulse(localData?.lastPulse?.t, localData?.lastPulse?.bpm)) {
        archive.open = false;
    }
}

function syncState() {
    el('jumpArchive').hidden = !data;
    el('jumpDirect').hidden = el('direct').hidden;
    const reportFresh = data && recent(data.now, 75);
    el('phoneLink').classList.toggle('ok', online);
    el('phoneLink').textContent = online ? 'Mac connected' : 'Mac offline';
    el('pairHint').hidden = online || !!data;
    if (!data) return;
    const active = window.strapMacCurrent();
    el('phoneAge').classList.toggle('ok', active);
    el('phoneAge').textContent = data.demo ? 'Simulation' :
        !online ? 'Saved report' : !reportFresh ? 'Sync overdue' :
        active ? 'Recent pulse' : valid(macPulseTime()) ? 'No recent pulse' : 'No pulse in window';
    el('sensorAge').textContent = data.demo ? 'Simulation' :
        !online ? 'Saved report' : !reportFresh ? 'Sync overdue' : 'Updated ' + dt(data.now);
    el('scopeTitle').textContent = active ? 'Latest Mac pulse' : 'Last recorded pulse';
    currentPulse(active);
}

window.strapStatus = (message, connected) => {
    online = connected === true;
    el('phoneMessage').textContent = String(message || '');
    syncState();
};

window.strapRecorderStatus = text => {
    el('recorderStatus').textContent = text || '';
};

function reportVisible(visible) {
    for (const id of ['phoneReport', 'sensorReport', 'sensorInventory', 'phoneDates']) el(id).hidden = !visible;
    if (!visible) el('sensorNight').hidden = true;
    el('phoneEmpty').hidden = visible || !el('direct').hidden;
    syncHubEmpty();
}

function validSeries(s) {
    return Number.isSafeInteger(s.n) && s.n >= 0 && Array.isArray(s.points) &&
        (s.n === 0 ? !s.points.length : s.points.length > 0 && [s.low, s.high, s.median].every(valid)) &&
        s.points.every(p => Array.isArray(p) && valid(p[0]) && valid(p[1]));
}

const periodName = seconds => ({300:'5m',3600:'1h',21600:'6h',86400:'24h',604800:'7d'})[Math.round(seconds)] || '';

function paint(d) {
    // All chart strings originate in the shared monitor. Keep labels and
    // user-entered activity names escaped, and accept numeric scales only.
    const c = d.coach;
    if (!(valid(d.now) && c && c.today && c.current &&
          valid(c.current.seconds) && valid(c.current.pairs) &&
          c.thresholds.every(valid) &&
          c.today.sleep.stages.every(r => ['Awake','Light','Deep','REM'].includes(r[2])) &&
          (!d.trend.samples || valid(d.trend.level)) &&
          [d.hr,d.rr,d.battery,d.voltage,d.thermal].filter(Boolean).every(validSeries))) {
        throw new Error('Invalid report');
    }
    data = d;
    reportVisible(true);
    const period = periodName(d.end - d.start);
    for (const heading of document.querySelectorAll('.archiveTitle')) {
        heading.textContent = period ? 'Mac archive · ' + period : 'Mac archive';
    }
    el('phoneSynced').textContent = 'Report generated · ' + dt(d.now);
    el('archiveHint').textContent = 'Charts, coaching and sleep · ' + dt(d.now);
    el('phoneLast').textContent = 'Last reading · ' + dt(d.latest) +
        (valid(macPulseTime()) ? ' · Last pulse · ' + dt(macPulseTime()) : ' · No pulse in this window');
    inventory(d.counts);
    el('sensorInventory').querySelector('.cap').textContent =
        ['Mac', period, d.demo ? 'Simulation' : dt(d.end)].filter(Boolean).join(' · ');
    showRetained(d.retained);
    el('inventory').innerHTML += detail('Pulse gaps over 5 seconds',number(d.gaps))
        + detail('Zero-value HR packets',number(d.zero));
    el('battery').innerHTML = note('Waiting for a battery report.');
    if (d.power) showPower(d);
    el('research').hidden = el('sensorEvidence').hidden = !d.evidence;
    if (d.evidence) showEvidence(d);
    pulse = beat = imu = light = null;
    el('coverage').textContent = '';
    initLanes(d, false);
    const hr = latestPoint(d.hr, 'Mac');
    pulse = hr ? {t:hr.t, v:hr.bpm, rank:0} : null;
    if (sensorVisible()) drawArchiveWaves();
    refreshBursts();
    syncState();
    renderCoach(c, {night:el('sensorNight'), signals:el('sensorVitals')});
    draw();
    reportRevision++;
    refreshOverview();
    showDirect();
    groupArchive();
    syncHubEmpty();
}

window.strapUpdate = d => {
    if (!d || (current && d.now < current.now)) return false;
    const position = window.scrollY;
    try {
        paint(d);
        current = d;
        return true;
    } catch (error) {
        if (current) paint(current);
        else {
            data = null;
            reportVisible(false);
            showBurstCards();
        }
        window.strapStatus('Report unavailable. Waiting for the next sync.', false);
        return false;
    } finally {
        if (position) window.scrollTo(0,position);
    }
};

// Burst timestamps refer to phone receipt, not individual sensor samples.
function miniSvg(arr, color) {
    if (!arr || arr.length < 2) return '';
    const lo = Math.min(...arr), hi = Math.max(...arr), y = v => hi === lo ? 24 : 44 - (v - lo) * 40 / (hi - lo);
    const d = arr.map((v, i) => (i ? 'L' : 'M') + (180 * i / (arr.length - 1)).toFixed(1) + ' ' + y(v).toFixed(1)).join('');
    return '<svg viewBox="0 0 180 48" preserveAspectRatio="none"><path fill="none" stroke="' + color + '" stroke-width="1.6" vector-effect="non-scaling-stroke" d="' + d + '"/></svg>';
}

// A burst has a phone receipt time and actual arrays. It cannot establish
// the sensor clock frequency. Keep a short per-lane delivery history only
// while the foreground viewer receives that lane.
const receipts = {motion:[], optical:[]};
function trackBurst(kind, t, lane, count) {
    const stream = receipts[kind], last = stream.at(-1);
    if (last && (last.lane !== lane || t - last.t >= burstLifetime)) stream.length = 0;
    stream.push({t, lane, count});
    while (stream.length > 64 || t - stream[0].t > 30) stream.shift();
}

function showBurstCards() {
    let counts = false, rates = false;
    for (const kind of ['motion','optical']) {
        const value = el(kind+'Rate'), unit = el(kind+'Unit');
        const stream = receipts[kind], last = stream.at(-1);
        const motion = kind === 'motion';
        if (!directEnabled) {
            const rate = data?.evidence?.pairs?.[kind+'Hz'];
            const available = valid(rate) && rate > 0;
            value.textContent = available ? number(rate) + ' Hz' : '—';
            unit.textContent = motion ? 'per axis' : 'per channel';
            rates ||= available;
        } else if (!last || !recent(last.t, burstLifetime)) {
            value.textContent = '—';
            unit.textContent = 'No recent packet';
        } else {
            const span = last.t - stream[0].t;
            const lane = motion ? 'X' : last.lane;
            if (stream.length >= 6 && span >= 5) {
                // Exclude the first packet. Its samples precede the measured interval.
                const total = stream.reduce((n, r, i) => n + (i ? r.count : 0), 0);
                value.textContent = number(total / span);
                unit.textContent = 'samples/s · ' + lane;
                rates = true;
            } else {
                value.textContent = number(last.count);
                unit.textContent = 'samples · ' + lane;
                counts = true;
            }
        }
    }
    const source = el('rateSource');
    source.hidden = !rates && !counts;
    if (!source.hidden) source.textContent = !directEnabled
        ? 'Rates · Mac report ending ' + dt(data.end)
        : 'Pixel · ' + [counts && 'Latest packet counts', rates && 'Received averages over 5–30 s']
            .filter(Boolean).join(' · ');
}

function drawArchiveWaves() {
    el('axis').hidden = !imu;
    el('lane').hidden = !light;
    for (const [id, burst, name] of [['imu', imu, 'motion'], ['light', light, 'optical']]) {
        if (!burst) {
            el(id).textContent = 'No ' + name + ' samples';
            el(id + 'Label').textContent = 'Waiting for data';
        }
    }
    lanes();
}

// Only the changed trace is drawn. Live controls never alter the selection
// or the signal values in the independently timestamped Mac archive.
function showTrace(host, burst, motion, cycle=false) {
    host.parentElement.hidden = !burst;
    if (!burst) {
        if (host.lastBurst) host.replaceChildren();
        host.lastBurst = null;
        return;
    }
    if (!sensorVisible() || (!cycle && host.lastBurst === burst)) return;
    const wave = burst.wave;
    const options = motion ? axes.filter(k => k.endsWith('_all') ?
        ['x','y','z'].every(axis => wave[k[0]+axis]?.length > 1) : wave[k]?.length > 1)
        : activeLightModes(wave);
    const preferred = motion ? 'ax' : burst.lane;
    const key = cycle ? options[(options.indexOf(host.selection)+1)%options.length] :
        options.includes(host.selection) ? host.selection : preferred;
    const selector = el(motion ? 'liveAxis' : 'liveLane');
    selector.hidden = options.length < 2;
    selector.textContent = (axisLabels[key] || key) + ' ↻';
    const overlay = key === 'ALL' || key.endsWith('_all');
    const label = motion ? 'Motion' : 'Optical';
    el(motion ? 'liveMotionLabel' : 'liveOpticalLabel').textContent = label + ' · ' +
        (axisLabels[key] || key) + (motion ? (key[0]==='a'?' · g*':' · °/s*') : overlay?' · normalized':'');
    if (overlay) {
        const series = motion ? ['x','y','z'].map(k => wave[key[0]+k]) :
            ['A','B','C','D'].map(k => wave[k]);
        paintMultiTrace(host.id, series, ['#7ef2c2','#6ec4ff','#ffcb83','#e396ff'], !motion);
    } else paintTrace(host.id, wave[key], motion ? '#9cebc3' : '#ffcb83');
    host.selection = key;
    host.lastBurst = burst;
}

el('liveAxis').onclick = () => showTrace(el('directImu'), directImu, true, true);
el('liveLane').onclick = () => showTrace(el('directLight'), directLight, false, true);

function refreshBursts() {
    if (directImu && !recent(directImu.t, burstLifetime)) directImu = null;
    if (directLight && !recent(directLight.t, burstLifetime)) directLight = null;
    if (!directImu) receipts.motion.length = 0;
    if (!directLight) receipts.optical.length = 0;
    showBurstCards();
    el('directBursts').hidden = !directImu && !directLight;
    signal('motionSignal','Motion',directImu);
    signal('opticalSignal','Optical',directLight);
    showTrace(el('directImu'), directImu, true);
    showTrace(el('directLight'), directLight, false);
}

window.strapBurst = burst => {
    if (!directEnabled || !burst?.wave || !recent(burst.t, burstLifetime)) return false;
    const motion = burst.kind === 'motion';
    if (!motion && burst.kind !== 'optical') return false;
    const currentBurst = motion ? directImu : directLight;
    if (currentBurst && burst.t <= currentBurst.t) return false;
    const w = burst.wave;
    const lane = motion ? 'ax' : ['B','A','C','D'].find(k => w[k]?.length > 1);
    if (!lane) return false;
    const values = w[lane];
    if (!Array.isArray(values) || values.length < 2 ||
        Object.values(w).some(a => !Array.isArray(a) || a.length>1024 || !a.every(valid))) return false;
    trackBurst(burst.kind, burst.t, lane, values.length);
    if (motion) directImu = burst;
    else directLight = {...burst,lane};
    if (!sensorVisible()) return true;
    refreshBursts();
    showSignalState();
    return true;
};

function driveProgress({verified, totalFrames}) {
    if (totalFrames === 0 && !verified) return {label: 'No frames'};
    if (!Number.isSafeInteger(totalFrames) || totalFrames < 0 ||
        !Number.isSafeInteger(verified) || verified < 0 || verified > totalFrames) {
        return {label: 'Verification unavailable'};
    }
    const percent = verified === totalFrames ? 100 : Math.min(99, Math.floor(100 * verified / totalFrames));
    return {label: percent + '% verified', percent,
        detail: number(verified) + ' of ' + number(totalFrames) + ' frames verified by Mac · ' +
            number(totalFrames - verified) + ' pending'};
}

function renderSync(snap) {
    const progress = driveProgress(snap), r = snap.retention;
    const warn = [snap.syncMessage, snap.warning].filter(Boolean).join(' · ');
    const count = n => Number.isSafeInteger(n) && n >= 0;
    const clock = clockFor(wellness?.zone);
    const when = t => valid(t) && t > 0 && age(t) >= -5
        ? clock.day.format(t * 1000) + ' · ' + clock.time.format(t * 1000) : '';
    const receipt = count(r?.uploaded) && r.uploaded > 0 && when(r.uploadedAt);
    const retry = count(r?.retryAt) && r.retryAt > 0 && r.retryAt < 253402300800
        ? r.retryAt : 0;
    const retryLabel = retry && retry > Date.now()/1000
        ? 'Next attempt at ' + clock.time.format(retry * 1000)
        : 'Retry pending';
    const sync = el('syncCards');
    sync.hidden = false;
    sync.innerHTML = '<div class="drive-card"><div class="row"><b>Drive via Mac</b><b>' +
        progress.label + '</b></div>' +
        (valid(progress.percent) ? '<progress aria-label="Drive coverage verified by Mac" max="100" value="' +
            progress.percent + '"></progress><small>' + progress.detail + '</small>' : '') +
        '<small>Strap Lab Encrypted Archive / Mac</small></div>' +
        '<div class="drive-card phone-drive' + (retry ? ' waiting' : '') + '">' +
        '<b>Pixel to Google Drive</b>' +
        '<small>' + esc(snap.driveStatus || 'Waiting for upload status') + '</small>' +
        (retry ? '<small><b>' + retryLabel + '</b> · Unverified frames stay local</small>' : '') +
        (count(r?.uploaded) ? '<small>' +
            (r.uploaded ? 'Latest directly uploaded frame · ' + number(r.uploaded) : 'No receipt yet') + '</small>' : '') +
        (receipt ? '<small>Last upload receipt · ' + receipt + '</small>' : '') +
        '<small>Strap Lab Encrypted Archive / Pixel</small></div>' +
        detail('Phone storage', number(snap.dbMiB) + ' MiB') +
        detail('Pending Mac sync', count(snap.unsent) ? number(snap.unsent) + ' unsent' : 'Unknown') +
        (count(r?.rawFrames) ? detail('Raw frames on phone', number(r.rawFrames) +
            (r.rawFrames && r.oldest > 0 && valid(r.oldest) ? ' · oldest ' + elapsed(r.oldest) : '')) : '') +
        (count(r?.waiting) ? detail('Over 24h awaiting sync or verification', number(r.waiting)) : '') +
        (count(r?.removed) ? detail('Raw frames removed since update', number(r.removed)) : '') +
        (r ? detail('Last cleanup check', when(r.checked) || 'Pending') : '') +
        '<p class="explain">Raw frame cleanup starts after 24h on Pixel and 48h on Mac. ' +
        'Both require a verified Drive restore. Pixel also waits for Mac sync. Compact history stays.</p>' +
        (warn ? '<p class="explain loc-warn">' + esc(warn) + '</p>' : '') +
        (snap.historyStatus ? detail('Strap history', snap.historyStatus) : '');
}

let wellness = null;
let wellnessVersion, lastOverview;
let phoneClock;
function clockFor(zone) {
    if (phoneClock && phoneClock.zone === zone) return phoneClock;
    const make = timeZone => ({
        zone,
        date: new Intl.DateTimeFormat('sv-SE', {timeZone, year:'numeric', month:'2-digit', day:'2-digit'}),
        time: new Intl.DateTimeFormat('en-GB', {timeZone, hour:'2-digit', minute:'2-digit'}),
        day: new Intl.DateTimeFormat('en-GB', {timeZone, weekday:'short', day:'numeric', month:'short'})
    });
    try { phoneClock = make(zone || undefined); }
    catch { phoneClock = make(undefined); } // Older WebViews may lack this zone.
    return phoneClock;
}
const shortDuration = m => valid(m) ? (m>=60 ? Math.floor(m/60)+'h ' : '') + Math.floor(m%60)+'m' : '—';

function windowLabel(end) {
    const clock = clockFor(wellness?.zone);
    const start = (end - 300) * 1000;
    const day = clock.day.format(start);
    return (day === clock.day.format(Date.now()) ? '' : day + ' · ') +
        clock.time.format(start) + '–' + clock.time.format(end * 1000);
}

function quietStress(w) {
    const usable = (v, t) => valid(v) && v >= 0 && v <= 3 && recent(t, 86400);
    const current = usable(w.stress, w.stressAt);
    const last = w.lastStress;
    if (current) return {v:w.stress, t:w.stressAt, saved:!recent(w.stressAt, 300), source:w.stressSource};
    if (last && usable(last.v, last.t)) return {v:last.v, t:last.t, saved:true, source:last.source};
    return null;
}

function recoveryStatus(day, earlier, night) {
    if (valid(day.recovery)) return {value:number(day.recovery), detail:'out of 100'};
    const missing=[!valid(day.hrv)&&'HRV',!valid(day.resp)&&'breathing',
        !valid(day.rhr)&&'resting pulse'].filter(Boolean);
    const blocked=day.recoveryReason || (!night?'Looking for an hour of quiet, sustained pulse overnight.':
        day.provisional?'Rest end unconfirmed.':
        day.restMin<180?'Recovery needs at least 3 hours of quiet rest.':
        missing.length?'Missing overnight '+missing.join(' and ')+'.':'');

    // The score uses only earlier nights. For progress, the phone also
    // includes this night if eligible and removes the oldest calendar day.
    const next=day.nextBaselineNights;
    if (Number.isInteger(next) && next>=0 && next<=7) {
        const progress=Math.min(3,next), ready=progress===3, qualifies=day.eligible===true;
        const expired=valid(earlier) && earlier+Number(qualifies)>next;
        const reason=[
            qualifies ? (ready?'This night completes your baseline.':'This night counts.') : blocked,
            expired && 'One earlier night falls outside the next seven-day window.',
            ready && qualifies ? 'A score can appear after the next qualifying night.' :
                ready ? 'Your baseline is ready. This night still needs to qualify for a score.' :
                'Scoring needs three earlier qualifying nights within seven days.'
        ].filter(Boolean).join(' ');
        return {value:ready?'Ready':'Baseline', detail:progress+' of 3 nights', progress, reason};
    }

    // Older reports have no count for the next window. Do not guess whether
    // the oldest reference will still qualify after the date changes.
    if (valid(earlier) && earlier<3) {
        const reason=day.eligible ? (earlier===2?'This is your third qualifying night. ':'This night qualifies. ')+
            'Scoring needs three earlier nights in the previous seven days.' :
            blocked || 'This night can count toward your next baseline.';
        return {value:'Baseline', progress:earlier, reason,
            detail:number(earlier)+(valid(day.baselineNights)?' of 3 earlier nights':' of 3 nights')};
    }
    return {value:'Pending', detail:'awaiting vitals', reason:blocked};
}

function renderPixelRest(days, clock) {
    const root=el('pixelRest'), list=el('pixelRestList');
    const rows=[];
    for (const day of days.slice().reverse()) {
        const episodes=Array.isArray(day.episodes) ? day.episodes : [];
        const periods=[day, ...episodes].filter(p=>p && valid(p.start) && valid(p.end) &&
            p.start>0 && p.end>p.start && p.end<8640000000000 && valid(p.restMin) && p.restMin>0)
            .sort((a,b)=>a.start-b.start);
        if (!periods.length) continue;
        const article=document.createElement('article');
        const title=document.createElement('h3');
        title.textContent=clock.day.format(periods[0].end*1000);
        article.append(title);
        for (const p of periods) {
            const row=document.createElement('div'), label=document.createElement('b');
            const times=document.createElement('span'), info=document.createElement('small');
            row.className='rest-row';
            label.textContent=p===day ? 'Main rest' : p.kind==='nap' ? 'Possible nap' : 'Separate rest';
            times.textContent=clock.time.format(p.start*1000)+'–'+clock.time.format(p.end*1000);
            info.textContent=[shortDuration(p.restMin)+' quiet', p.provisional ? 'provisional' :
                p.confidence==='limited' ? 'limited evidence' : '',
                valid(p.breakMin) && p.breakMin>0 ? shortDuration(p.breakMin)+' active or unobserved' : ''
            ].filter(Boolean).join(' · ');
            row.append(label,times,info);
            article.append(row);
        }
        rows.push(article);
    }
    list.replaceChildren(...rows);
    root.hidden=!rows.length;
}

// Keep the two scoring models independent. A saved report can supply a
// finished night, never a new score calculated from mixed observations.
function dailyReport(today, clock) {
    if (!data || !recent(data.now, 8*86400)) return null;
    const d=data.coach.today, sleep=d.sleep;
    if (d.date!==today || clock.date.format(data.now*1000)!==today ||
        !sleep.complete || !valid(sleep.asleep) || sleep.asleep<=0 ||
        !valid(sleep.start) || !valid(sleep.end) || sleep.end<=sleep.start ||
        sleep.end>data.now || clock.date.format(sleep.end*1000)!==today) return null;
    const scored=d.recoveryEligible===true && valid(d.recovery) &&
        d.recovery>=0 && d.recovery<=100 && d.recoveryPriorNights>=3;
    return {date:today, start:sleep.start, end:sleep.end, asleep:sleep.asleep,
        hrv:d.hrv, rhr:d.rhr, resp:d.resp, eligible:d.recoveryEligible,
        recovery:scored?d.recovery:null, recoveryReason:d.recoveryReason,
        baselineNights:d.recoveryPriorNights, nextBaselineNights:d.recoveryNextNights,
        cardio:d.training?.cardio, observedMin:valid(d.training?.observed)?d.training.observed/60:null};
}

function dailyTrends(today, local, mac, useMac, liveActivity) {
    const byDate=new Map();
    const boundary=Date.parse(today)-6*86400000;
    for (const d of local || []) {
        if (d.date<=today && Date.parse(d.date)>=boundary) byDate.set(d.date,{...d,macKeys:[]});
    }
    // Archive dates are wake dates. Never align by array position, since
    // the Mac sends two weeks and the phone sends one, possibly with gaps.
    const archive=recent(data?.now, 8*86400) && Array.isArray(data.coach.days)?data.coach.days:[];
    for (const m of [...archive.filter(d=>d?.date<today),mac]) {
        if (!m || !(Date.parse(m.date)>=boundary)) continue;
        const row=byDate.get(m.date) || {date:m.date,macKeys:[]};
        const prefer=m.date===today ? useMac : valid(m.recovery) && !valid(row.recovery);
        for (const key of ['hrv','rhr','resp','recovery','cardio','asleep']) {
            if (!valid(m[key]) || (valid(row[key]) && (!prefer || key==='cardio'))) continue;
            row[key]=m[key];
            row.macKeys.push(key);
        }
        if (row.macKeys.length) {
            if (prefer || !row.recoveryReason) row.recoveryReason=m.recoveryReason;
            byDate.set(row.date,row);
        }
    }
    if (valid(liveActivity?.cardio)) {
        const row=byDate.get(today) || {date:today,macKeys:[]};
        row.cardio=liveActivity.cardio;
        row.macKeys=row.macKeys.filter(k=>k!=='cardio');
        byDate.set(today,row);
    }
    if (!byDate.size) return [];
    // Calendar arithmetic here is on date keys, independent of DST. Keep
    // stripes for missing dates between the first reading and this morning.
    const rows=[];
    for (let t=Math.min(...Array.from(byDate.keys(),date=>Date.parse(date))); t<=Date.parse(today); t+=86400000) {
        const date=new Date(t).toISOString().slice(0,10);
        rows.push(byDate.get(date) || {date});
    }
    return rows;
}

function refreshOverview() {
    const root=el('phoneToday'), clock=clockFor(wellness?.zone), today=clock.date.format(Date.now());
    el('localDate').textContent=clock.day.format(Date.now());
    const w=recent(wellness?.asOf,90) && clock.date.format(wellness.asOf*1000)===today &&
        wellness.days.at(-1).date===today ? wellness : null;
    const native=w?.days.at(-1), mac=dailyReport(today,clock);
    const useMac=!!mac && (!native || (!valid(native.recovery) &&
        (valid(mac.recovery) || (!native.eligible && mac.eligible))));
    const stress=w && quietStress(w);
    const liveActivity=recent(localData?.now,90) && clock.date.format(localData.now*1000)===today &&
        valid(localData.observedMin) && valid(localData.cardio) ? localData : null;
    const activity=liveActivity ?? native ?? mac;
    const day=useMac?mac:native ?? liveActivity;
    const version=[wellnessVersion,!!w,today,reportRevision,!!mac,!!liveActivity,
        stress?.saved,stress?.t,activity?.observedMin,activity?.cardio];
    if(lastOverview && version.every((v,i)=>v===lastOverview[i]))return;
    const trends=dailyTrends(today,wellness?.days,mac,useMac,liveActivity);
    const sourced=trends.some(d=>d.macKeys.length);
    el('phoneTrends').hidden=!trends.length;
    el('trendSource').hidden=!sourced && !!w;
    el('trendSource').textContent=[sourced?'Includes synced Mac readings':'',
        !w && wellness?'Last Pixel summary · '+dt(wellness.asOf):''].filter(Boolean).join(' · ');
    dayLens(el('localLens'),trends,'phone',wellness?.priorDays);
    el('sensorTrends').hidden=!w;
    if(w)dayLens(el('sensorLens'),w.days,'sensor');
    if(!day){
        root.hidden=el('localVitals').hidden=true;
        if(el('pixelBrief'))el('pixelBrief').hidden=true;
        lastOverview=version;
        syncHubEmpty();
        return;
    }
    const duration=useMac?day.asleep:day.restMin;
    const night=valid(duration) && valid(day.start) && valid(day.end);
    root.hidden=el('localVitals').hidden=el('pixelCards').hidden=false;
    const phoneTime=t=>clock.time.format(t*1000);
    const source=useMac?'Mac report · '+phoneTime(data.now):'Pixel · '+phoneTime(w?.asOf ?? liveActivity.now);
    el('localAge').textContent=source;
    el('vitallabel').hidden=!useMac;
    el('vitallabel').textContent=source;
    const recovery=day===liveActivity ?
        {value:'Pending',detail:'updating',reason:'Refreshing overnight measurements on this phone.'} :
        recoveryStatus(day,day.baselineNights ?? w?.baselineNights,night);
    const recPct=valid(day.recovery)?day.recovery:valid(recovery.progress)?recovery.progress*100/3:null;
    const sleepPct=valid(duration)?Math.min(100,duration*100/480):null;
    const cardioPct=valid(activity.cardio)?Math.min(100,activity.cardio):null;
    const miniRing=(pct,col)=>{
        const r=12,circ=2*Math.PI*r,p=pct==null?0:Math.max(0,Math.min(100,pct));
        return '<svg class="m3-ring" viewBox="0 0 30 30" aria-hidden="true"><circle class="ring-bg" cx="15" cy="15" r="'+r+'"/>'+
            (pct!=null?'<circle cx="15" cy="15" r="'+r+'" stroke="'+col+'" stroke-dasharray="'+circ.toFixed(1)+'" stroke-dashoffset="'+(circ*(1-p/100)).toFixed(1)+'"/>':'')+'</svg>';
    };
    const stats=[
        ['Recovery',recovery.value,recovery.detail,recPct,'#7bf0c9'],
        [useMac?'Sleep':'Quiet rest',shortDuration(duration),night?(day.provisional?'provisional':'estimated'):'awaiting data',sleepPct,'#c9b4ff'],
        ['Cardio',number(activity.cardio),(useMac && activity!==mac?'Pixel · ':'')+shortDuration(activity.observedMin)+' observed',cardioPct,'#ffd27d']
    ];
    el('nightNumbers').innerHTML=stats.map(([label,value,info,pct,col],i)=>
        '<div><span class="num-top"><span>'+label+'</span>'+miniRing(pct,col)+'</span><b>'+value+'</b><small>'+info+'</small>'+
        (valid(recovery.progress) && !i ? '<span class="baseline" aria-hidden="true">'+
            [1,2,3].map(n=>'<i class="'+(recovery.progress>=n?'filled':'')+'"></i>').join('')+'</span>' : '')+'</div>').join('');
    const summary=night?(useMac?'Sleep window · ':'Quiet rest · ')+phoneTime(day.start)+'–'+phoneTime(day.end):'';
    el('nightContext').textContent=[summary, recovery.reason].filter(Boolean).join('\n');
    renderPixelRest(w?.days || [],clock);
    const pb=el('pixelBrief');
    if(pb){
        const briefBits=[
            valid(day.recovery)?'Recovery '+number(day.recovery)+'/100':recovery.detail,
            valid(day.hrv)?'HRV '+number(day.hrv)+' ms':'',
            valid(day.rhr)?'RHR '+number(day.rhr)+' bpm':'',
            valid(activity.cardio)?'Cardio '+number(activity.cardio):''
        ].filter(Boolean);
        pb.hidden=!briefBits.length;
        if(!pb.hidden){
            pb.innerHTML='<div class="pb-kicker">'+(useMac?'Synced overnight summary':'On-device summary')+'</div><p>'+esc(briefBits.join(' · '))+'</p>';
        }
    }
    el('restCoverage').textContent=valid(native?.restMin)?'Quiet rest · '+
        (native.motionMin>0?shortDuration(native.motionMin)+' with motion data':'pulse only')+
        (native.historyMotionMin>0?' · '+shortDuration(native.historyMotionMin)+' from strap history':''):'';
    const row=(name,value,unit,windows)=>'<div>'+name+'<b>'+
        (valid(value)?number(value)+unit:'—')+'</b>'+
        (!valid(value) && night && valid(windows)?'<small>'+number(windows)+' of 3 windows</small>':'')+'</div>';
    el('nightVitals').innerHTML=row('HRV',day.hrv,' ms',day.hrvWindows)+
        row('Resting HR',day.rhr,' bpm')+row('Breathing',day.resp,' / min',day.respWindows);
    el('stressValue').textContent=stress?number(stress.v)+' / 3':'Pending';
    el('localStress').dataset.status=!stress?'pending':stress.saved?'saved':'recent';
    const stressTime=stress?(stress.saved?'Last estimate · ':'5 min · ')+windowLabel(stress.t)+
        (stress.source==='history'?' · Motion from strap history':''):'';
    const stressReason=stress && !stress.saved?'':w?.stressReason ||
        (stress?'Waiting for the next quiet window.':'Needs quiet five-minute windows with pulse, motion and HRV.');
    el('stressNote').textContent=[stressTime,stressReason].filter(Boolean).join('\n');
    lastOverview=version;
    syncHubEmpty();
}

for(const [button,target] of [['jumpDirect','direct'],['jumpArchive','phoneReport']]){
    el(button).onclick=()=>{
        if(target==='direct' && healthRoot && !['today','fitness'].includes(healthRoot.dataset.hub || 'today')) {
            setHub('today');
        }
        if(target==='phoneReport') {
            archiveChosen = true;
            archive.open = true;
        }
        el(target).scrollIntoView({block:'start'});
    };
}

function renderLocal(snap) {
    const samePeriod = snap.span === localData?.span;
    // A summary-only update can skip the chart. Retain the original
    // coordinates and timestamp until the next complete chart arrives.
    const keepChart = samePeriod && !('hr' in snap);
    localData = keepChart ? {...snap,hr:localData?.hr} : snap;
    // Native summaries refresh asynchronously. Retain the last valid snapshot
    // through one refresh, then expire it independently of Mac connectivity.
    const w=snap.wellness;
    if(w && recent(w.asOf,90) && Array.isArray(w.days) && w.days.length && w.days.length<=7 &&
        w.days.every(d=>d && /^\d{4}-\d{2}-\d{2}$/.test(d.date)) &&
        (!wellness || !recent(wellness.asOf,90) || w.asOf>=wellness.asOf)){
        const key=JSON.stringify(w);
        if (key !== wellnessVersion) {
            wellness=w;
            wellnessVersion=key;
        }
    }
    refreshOverview();
    showDirect();
    syncState();
    groupArchive();
    el('pixelSummary').hidden = true;
    el('healthSummary').hidden = true;
    const activity = el('pixelActivity'), history = el('phoneHistory');
    const zones = Array.isArray(snap.zones) ? snap.zones : [];
    const zTotal = zones.reduce((a, b) => a + b, 0);
    const zBar = zTotal > 0
        ? '<div class="loc-zstack">' + zones.map((n, i) => n ? '<span style="width:' + (100 * n / zTotal).toFixed(1) + '%;background:' + zonePalette[i]?.[1] + '"></span>' : '').join('') + '</div>'
        : '';
    activity.hidden = !valid(snap.activeMin);
    activity.innerHTML = activity.hidden ? '' :
        '<div class="row"><h2>Activity today</h2><b>' + shortDuration(snap.activeMin) + ' active</b></div>' +
        zBar + '<div class="row"><small>≥' + number(snap.thresholds?.[0] ?? 100) + ' bpm</small><small>' +
        shortDuration(snap.observedMin) + ' observed' +
        (el('phoneToday').hidden && valid(snap.cardio) ? ' · Cardio ' + number(snap.cardio) : '') + '</small></div>';
    if (!keepChart) {
        history.innerHTML = 'hr' in snap ? timelineChart(snap) : '';
    }
    el('pixelTimeline').hidden = activity.hidden && !history.childElementCount;
    renderSync(snap);
}

function timelineChart(snap) {
    let sparkHtml = '';
    if (snap.hr && Array.isArray(snap.hr.points) && snap.hr.points.length) {
        const pts = snap.hr.points;
        const lo = valid(snap.hr.low) ? snap.hr.low : Math.min(...pts.map(p => p[1]));
        const hi = valid(snap.hr.high) ? snap.hr.high : Math.max(...pts.map(p => p[1]));
        const t0 = valid(snap.start) ? snap.start : pts[0][0];
        const t1 = valid(snap.end) ? snap.end : pts.at(-1)[0];
        const x = t => 6 + 308 * (t - t0) / Math.max(1, t1 - t0);
        const y = v => hi === lo ? 36 : 64 - (v - lo) * 54 / (hi - lo);
        const gap = Math.max(5, 2 * Math.max(1, Math.floor(snap.span / 360)));
        let d = '', dots = '';
        for (let i = 0; i < pts.length; i++) {
            const [t, bpm] = pts[i], px = x(t).toFixed(1), py = y(bpm).toFixed(1);
            const follows = i > 0 && t - pts[i-1][0] <= gap;
            if (!follows && (i + 1 === pts.length || pts[i+1][0] - t > gap)) {
                dots += '<circle cx="' + px + '" cy="' + py + '" r="2.5" fill="#16745f"/>';
            } else {
                d += (follows ? 'L' : 'M') + px + ' ' + py;
            }
        }
        const line = d ? '<path fill="none" stroke="#16745f" stroke-width="2" vector-effect="non-scaling-stroke" d="' + d + '"/>' : '';
        const clock = clockFor(wellness?.zone);
        const tick = t => snap.span > 86400 ? clock.day.format(t * 1000) : clock.time.format(t * 1000);
        sparkHtml = '<div id="localPulseChart" class="loc-chart"><div class="row"><small>Phone history · ' + periodName(snap.span) + '</small><small>' + lo + '–' + hi + ' bpm · med ' + number(snap.hr.median) + '</small></div>'
            + '<svg viewBox="0 0 320 72" preserveAspectRatio="none" role="img" aria-label="Heart rate saved on this phone">' + line + dots + '</svg>'
            + '<div class="row"><small>' + tick(t0) + '</small><small>' + tick(t1) + '</small></div></div>';
    } else if (periodName(snap.span)) {
        sparkHtml = '<div class="loc-chart"><small>No pulse saved on this phone in the last '
            + periodName(snap.span) + '.</small></div>';
    }
    return sparkHtml;
}

window.strapLocal = snap => {
    if (!snap || typeof snap !== 'object') return false;
    if (valid(snap.now) && recent(localData?.now, 90) && snap.now < localData.now) return false;
    renderLocal(snap);
    return true;
};

window.strapSummaryFailure = (health, sensors) => {
    el('pixelTimeline').hidden = el('syncCards').hidden = true;
    el('healthSummary').textContent = 'Local chart unavailable · Last summary\n' + health;
    el('pixelSummary').textContent = 'Last sync and storage summary\n' + sensors;
    el('healthSummary').hidden = el('pixelSummary').hidden = false;
};

// Keep direct readings out of the Mac report. HRV uses the same range,
// successive-difference filter and minimum sample count as coach.intervals.
let sample = null;
let previous = null;
let pairs = [];
let lastInterval = null;
let charge = null;
let directHistory = [];

function clearDirect() {
    sample = previous = lastInterval = charge = null;
    pairs = [];
    directHistory = [];
    directImu = directLight = null;
    el('directImu').selection = el('directLight').selection = null;
    refreshBursts();
    el('directSpark').hidden = true;
    el('directSpark').lastSample = null;
}

function signal(id,label,value) {
    const node=el(id), title=label+(value?' · live':' —');
    if(node.textContent!==title) {
        node.textContent=title;
        node.classList.toggle('fresh',!!value);
        node.setAttribute('aria-label',label+(value?' recent':' unavailable'));
    }
}

const pulseSources = new Map([['pixel','Pixel'], ['mac','Mac'], ['history','Strap history']]);
function lastReading() {
    // The exact database row takes priority over downsampled chart points.
    // Backfill can arrive much later than its original measurement time.
    const row = localData?.lastPulse;
    let best = row && validPulse(row.t, row.bpm)
        ? {t:row.t, bpm:row.bpm, source:pulseSources.get(row.source) || 'Phone history'}
        : latestPoint(localData?.hr, 'Phone history');
    const mac = data?.demo ? null : latestPoint(data?.hr, 'Mac');
    if (mac && (!best || mac.t > best.t)) best = mac;
    if (sample && validPulse(sample.ms / 1000, sample.bpm) && (!best || sample.ms / 1000 > best.t)) {
        best = {t:sample.ms / 1000, bpm:sample.bpm, source:'Pixel'};
    }
    return best;
}

function elapsed(t) {
    const s = Math.max(0, Math.floor(age(t)));
    if (s < 60) return s + 's ago';
    if (s < 3600) return Math.floor(s/60) + 'm ago';
    if (s < 86400) return Math.floor(s/3600) + 'h ago';
    return Math.floor(s/86400) + 'd ago';
}

function showSignalState() {
    const fresh = directEnabled && sample && recent(sample.ms/1000, 6);
    signal('pulseSignal',fresh?number(sample.bpm)+' bpm':'Pulse',fresh);
    el('strapState').textContent = !directEnabled ? 'Recording off' : fresh ? 'Pulse live' :
        directImu || directLight ? 'Signals only' : 'No live pulse';
    return fresh;
}

// An HR notification can contain zero beat intervals. Keep each timestamp
// independent, and only use exact stored intervals, never chart aggregates.
function savedInterval() {
    const rr = localData?.lastRR;
    const mac = !data?.demo && data?.coach?.current?.lastRR;
    const usable = (t, v) => recent(t, 86400) && valid(v) && v >= 300 && v <= 2000;
    const best = rr && usable(rr.t, rr.v) ? rr : null;
    return mac && usable(mac.t, mac.ms) && (!best || mac.t > best.t)
        ? {t:mac.t, v:mac.ms, source:'mac'} : best;
}

function showIntervals(live, saved) {
    const snap = localData;
    const current = recent(snap?.now, 30);
    const useLive = live && (!saved || lastInterval.ms / 1000 >= saved.t);
    const rr = useLive ? lastInterval.value : saved?.v;
    el('directRR').textContent = valid(rr) ? number(rr) + ' ms' : '—';
    el('rrTime').textContent = useLive ? 'Live · Pixel' : saved ? elapsed(saved.t) : 'No intervals';

    // The native rolling window survives a WebView reload. A direct-only
    // session can still provide an estimate until the first DB snapshot.
    const min = Number.isSafeInteger(snap?.minPairs5m) && snap.minPairs5m > 0 ? snap.minPairs5m : 60;
    const fromDB = current && Number.isSafeInteger(snap.pairs5m) && snap.pairs5m >= 0;
    // Missing RR breaks adjacency. It doesn't invalidate earlier good pairs
    // within the same rolling interval. Expire pairs even during silence.
    const n = fromDB ? snap.pairs5m : pairs.length;
    const rolling = n < min ? null : fromDB ? snap.hrv5m :
        Math.sqrt(pairs.reduce((sum,p) => sum+p.sq, 0) / n);
    const last = snap?.lastHRV;
    const notes = [];
    if (!useLive && saved) {
        notes.push('RR · ' + (pulseSources.get(saved.source) || 'Phone history') +
            ' · ' + clockFor(wellness?.zone).time.format(saved.t * 1000));
    }
    let value = '—', status = number(n) + ' of ' + number(min) + ' pairs';
    if (valid(rolling) && rolling >= 0) {
        value = number(rolling) + ' ms';
        status = number(n) + ' pairs';
    } else {
        if (last && recent(last.t, 86400) && valid(last.v) && last.v >= 0 &&
            Number.isSafeInteger(last.pairs) && last.pairs >= min) {
            value = number(last.v) + ' ms';
            status = 'Last estimate';
            notes.push('HRV · ' + windowLabel(last.t));
        }
        if (!valid(rr) && n === 0) notes.push('Heart rate alone cannot give HRV. Waiting for beat intervals.');
        else if (!current && !live) notes.push('Waiting for a fresh five-minute window.');
        else if (n < min && value !== '—') notes.push('Now ' + number(n) + ' of ' + number(min) + ' clean RR pairs in 5 min.');
        else if (n < min) notes.push('HRV needs ' + number(min) + ' clean RR pairs in 5 min.');
        else notes.push('No valid HRV for the current five minutes.');
    }
    el('directHRV').textContent = value;
    el('hrvTime').textContent = status;
    el('intervalNote').hidden = !notes.length;
    el('intervalNote').textContent = notes.join('\n');
    const mean = current && valid(snap.hr5m) && snap.hr5m >= 30 && snap.hr5m <= 240;
    el('localMean').textContent = mean ? number(snap.hr5m) + ' bpm' : '—';
    el('meanTime').textContent = !mean ? 'No recent data' : !valid(snap.hr5mDelta) ? 'Mean' :
        (snap.hr5mDelta > 0 ? '+' : '') + number(snap.hr5mDelta) + ' vs prior';
}

function showDirect() {
    const now = Date.now();
    while (pairs.length && pairs[0].ms <= now-300000) pairs.shift();
    const fresh = showSignalState();
    showCharge();
    if (!healthVisible()) return;
    const last = fresh ? null : lastReading();
    const saved = savedInterval();
    // The browser-only viewer already renders the Mac pulse in its archive.
    const visible = directEnabled || (!!localData && (!!last || !!saved || !!localData.lastHRV ||
        valid(localData.hr5m) || valid(localData.hrv5m)));
    el('pixelCards').hidden = !visible && !localData && el('localVitals').hidden;
    el('direct').hidden = el('jumpDirect').hidden = !visible;
    el('phoneEmpty').hidden = visible || !!data ||
        (!el('phoneToday').hidden && wellness?.days.some(d => d.observedMin > 0));
    const hasRR = fresh && lastInterval && recent(lastInterval.ms/1000, 6);
    const state = el('directState');
    const stale = last && !recent(last.t, 30);
    state.dataset.status = fresh ? 'live' : stale ? 'stale' : 'idle';
    state.textContent = fresh ? 'Live · Pixel' : last
        ? (stale ? 'Stale · ' : 'Last · ') + last.source : 'Waiting';
    el('directHR').textContent = fresh ? number(sample.bpm) : last ? number(last.bpm) : '—';
    const zEl = el('directZone');
    if (zEl) {
        const z = fresh ? hrZone(sample.bpm, data?.coach?.thresholds || localData?.thresholds) : null;
        zEl.hidden = !z;
        if (z) { zEl.textContent = z.label; zEl.style.background = 'var(--m3-surf3)'; zEl.style.border = '1px solid ' + z.color; zEl.style.color = 'var(--m3-text)'; }
    }
    if (visible) showIntervals(hasRR, saved);
    el('directNote').textContent = last ? 'Last reading · ' + elapsed(last.t) + ' · ' + dt(last.t) :
        !fresh ? 'Waiting for heart rate from your strap.' : '';
    const spark = el('directSpark');
    if (spark) {
        const showSpark = !!(fresh && directHistory.length > 2);
        spark.hidden = !showSpark;
        if (showSpark && spark.lastSample !== sample) {
            spark.innerHTML = miniSvg(directHistory.map(p => p.bpm), 'var(--m3-primary,#0c5c4b)');
            spark.lastSample = sample;
        }
    }
    syncHubEmpty();
}

function showCharge() {
    const value = directEnabled && charge && recent(charge.ms/1000, 180) ?
        number(charge.value)+'%' : '—';
    if (el('directBattery').textContent !== value) el('directBattery').textContent = value;
}

window.strapBattery = (value, ms) => {
    if (!directEnabled || !valid(value) || value < 0 || value > 100 || !valid(ms) ||
        !recent(ms/1000,180) || (charge && charge.ms > ms && recent(charge.ms/1000,180))) return false;
    charge={value,ms};
    showCharge();
    return true;
};

window.strapDirect = enabled => {
    if (directEnabled !== !!enabled) clearDirect();
    directEnabled = !!enabled;
    showBurstCards();
    el('pixelSignals').hidden = !directEnabled;
    showDirect();
};

window.strapPulse = (bpm, intervals, battery, ms) => {
    if (!directEnabled || !valid(ms) || !recent(ms/1000, 6)
        || (sample && ms <= sample.ms) || !validPulse(ms/1000, bpm)) return false;
    if (sample && ms - sample.ms >= 6000) directHistory.length = 0;
    sample = {bpm, ms};
    directHistory.push({bpm, ms});
    while (directHistory.length > 90) directHistory.shift();
    if (valid(battery)) window.strapBattery(battery, ms);
    if (lastInterval && ms - lastInterval.ms > 3000) previous = null;
    for (const value of (Array.isArray(intervals) ? intervals : [])) {
        if (!valid(value) || value < 300 || value > 2000) {
            previous = lastInterval = null;
            continue;
        }
        if (previous !== null && Math.abs(value-previous) <= .25*previous) {
            pairs.push({ms, sq:(value-previous)**2});
        }
        previous = value;
        lastInterval = {value,ms};
    }
    showDirect();
    return true;
};

function ageReadings() {
    if (document.hidden) return;
    refreshOverview();
    if (sensorVisible() || (directImu && !recent(directImu.t, burstLifetime)) ||
        (directLight && !recent(directLight.t, burstLifetime))) refreshBursts();
    syncState();
    showDirect();
}
setInterval(ageReadings,1000);
document.addEventListener('visibilitychange',ageReadings);
