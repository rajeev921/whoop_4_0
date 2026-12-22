// The network client and native reader supply data. No credentials enter this renderer.
let online = false;
let macPaired = false;
let sensorWindow = null;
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
// Piggyback on the existing local snapshot acknowledgement. A missed WebView
// title notification must not keep waveform delivery off after a tab change.
window.strapViewAck = ok => ok === true ? (activeView === dashboards[1] ? 2 : 1) : 0;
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
            ? [valid(restTotal(lastDay)) ? 'Quiet rest ' + shortDuration(restTotal(lastDay)) : '',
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
            if (!wellness?.phoneFirst) archive.open = true;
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
    if (wellness?.phoneFirst && !archiveChosen && !archive.hidden && !el('phoneToday').hidden) {
        archive.open = false;
    }
    if (curHub !== 'today') {
        if (!archive.hidden && !hubDefaultApplied) {
            if (!wellness?.phoneFirst) archive.open = true;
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
    // Paired replication and report rendering have independent lifetimes.
    const synced=localData?.lastMacSync>0 && recent(localData.lastMacSync,30);
    el('phoneLink').classList.toggle('ok', synced || online);
    el('phoneLink').textContent = synced ? 'Mac sync active' : online ? 'Mac connected' : 'Mac offline';
    const hint = el('pairHint');
    hint.hidden = synced || online;
    const explanation = macPaired ? (directEnabled ?
        'Mac paired. Background sync resumes automatically on trusted Wi-Fi.' :
        'Mac paired. Keep recording on for background sync.') :
        'Pair once on trusted Wi-Fi to sync automatically. Recording works offline.';
    if (!hint.hidden && hint.textContent !== explanation) hint.textContent = explanation;
    if (!data) return;
    const active = window.strapMacCurrent();
    el('phoneAge').classList.toggle('ok', active);
    el('phoneAge').textContent = data.demo ? 'Simulation' :
        !online ? 'Saved report' : !reportFresh ? 'Sync overdue' :
        active ? 'Recent pulse' : valid(macPulseTime()) ? 'No recent pulse' : 'No pulse in window';
    el('sensorAge').textContent = data.demo ? 'Simulation' :
        (online && reportFresh ? 'Updated ' : 'Saved ') + dt(data.now);
    el('scopeTitle').textContent = active ? 'Latest Mac pulse' : 'Last recorded pulse';
    currentPulse(active);
}

window.strapStatus = (message, connected, paired) => {
    if (typeof paired === 'boolean') macPaired = paired;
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

// A stored Mac snapshot may predate an offline phone correction. Keep its
// staging intact, but use the phone decision everywhere for that wake date.
let archiveScores = '';
function renderArchive(c, force=false) {
    const local = wellness?.phoneFirst && recent(wellness.asOf,86400) ?
        [...(wellness.priorDays||[]).slice(-1), ...wellness.days] : [];
    const byDate = new Map(local.filter(d=>valid(d.start)&&valid(d.end)&&valid(d.restMin))
        .map(d=>[d.date,d]));
    const signature = JSON.stringify(local.map(d=>[d.date,d.recovery,d.start,d.end,d.restMin,
        d.episodes,d.provisional,d.recoveryReason,d.eligible,d.baselineNights,d.nextBaselineNights]));
    if (!force && signature===archiveScores) return;
    let report = c;
    if (byDate.size) {
        const merge = row => {
            const p=byDate.get(row.date);
            if (!p) return row;
            return {...row, recovery:p.recovery??null, recoverySource:'Pixel',
                recoveryReason:p.recoveryReason||'', recoveryEligible:p.eligible,
                recoveryPriorNights:p.baselineNights,recoveryNextNights:p.nextBaselineNights};
        };
        const today=merge(c.today);
        report={...c,today,days:(c.days||[]).map(merge),longDays:c.longDays?.map(merge),
            trend:c.trend.map(([date,score,strain])=>[date,
                byDate.has(date)?byDate.get(date).recovery??null:score,strain])};
        if (today!==c.today && (today.recovery!==c.today.recovery || c.today.recoverySource!=='Pixel')) {
            today.recoveryDrivers={};
            report.insights=null;
        }
    }
    // Keep on-device rests visible even inside an older saved Mac sleep pane.
    // Never merge phone intervals into the Mac stage timeline or recovery.
    const pixelRests = new Map(local.map(d=>[d.date,restPeriods(d)]));
    renderCoach(report, {night:el('sensorNight'), signals:el('sensorVitals'), pixelRests});
    archiveScores=signature;
}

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
    el('archiveHint').textContent = 'Mac sleep and training · ' + dt(d.now);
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
    renderArchive(c,true);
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

// A two-minute recorder window is independent of preview delivery and Mac
// reports. The native recorder supplies elapsed ages, never nominal samples.
window.strapSensors = snap => {
    if (!directEnabled || !recent(snap?.at / 1000, 15) ||
        (sensorWindow && snap.at < sensorWindow.at && recent(sensorWindow.at / 1000,15)) ||
        ![snap.motion,snap.optical,snap.pairs,snap.code,snap.waitMs].every(n=>Number.isSafeInteger(n) && n>=0) ||
        ![snap.motionAge,snap.opticalAge].every(n=>Number.isSafeInteger(n) && n>=-1) ||
        snap.pairs > Math.min(snap.motion,snap.optical)) return false;
    sensorWindow = snap;
    // A confirmed pause supersedes the tail of the ten-second preview.
    // Never discard a newer frame that arrived while this snapshot was queued.
    if ([2,3,6,8].includes(snap.code)) {
        if (directImu && directImu.t*1000 <= snap.at) directImu = null;
        if (directLight && directLight.t*1000 <= snap.at) directLight = null;
    }
    refreshBursts();
    return true;
};

function radioLabel(code, seconds) {
    const delay = Math.floor(seconds/60) + ':' + String(seconds%60).padStart(2,'0');
    return ['', '', 'Standard pulse only', 'High rate paused for storage',
        'Checking firmware support', 'Waiting for strap charge reading', 'Conserving strap charge',
        'Waiting for both high-rate streams', seconds > 0 ?
            'Motion and optical paused · automatic retry in '+delay : 'Checking high-rate restart…',
        'Restoring saved readings', 'Starting high-rate streams'][code] || '';
}

function showBurstCards() {
    const w = directEnabled && recent(sensorWindow?.at/1000,15) ? sensorWindow : null;
    const lag = w ? Math.max(0,Date.now()-w.at) : 0;
    const resumed = w && [directImu,directLight].some(b=>b && b.t*1000>w.at);
    const pause = w && !resumed ? radioLabel(w.code,Math.max(0,Math.ceil((w.waitMs-lag)/1000))) : '';
    const reason = el('radioNotice'), info = el('sensorWindow');
    reason.hidden = !pause;
    if (pause && reason.textContent !== pause) reason.textContent = pause;
    info.hidden = !w;
    if (w) {
        const last = (kind,preview) => {
            const at = w[kind+'Age'] < 0 ? 0 : (w.at-w[kind+'Age'])/1000;
            const latest = Math.max(at,preview?.t || 0);
            return latest ? elapsed(latest) : 'none yet';
        };
        const text = 'Pixel · last 2 min · '+w.pairs+' matching sets\n'+
            'Motion '+w.motion+' · '+last('motion',directImu)+'   /   Optical '+w.optical+' · '+last('optical',directLight);
        if (info.textContent !== text) info.textContent = text;
    }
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
            value.textContent = w ? String(w[kind]) : '—';
            unit.textContent = w ? 'packets · 2 min' : 'No recent packet';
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
    // The Mac deliberately returns zero when its restore check is stale.
    // Never present this safety interlock as proof that backups disappeared.
    if (verified === 0 && totalFrames > 0) return {label: 'Check pending'};
    if (!Number.isSafeInteger(totalFrames) || totalFrames < 0 ||
        !Number.isSafeInteger(verified) || verified < 0 || verified > totalFrames) {
        return {label: 'Verification unavailable'};
    }
    const percent = verified === totalFrames ? 100 : Math.min(99, Math.floor(100 * verified / totalFrames));
    return {label: percent + '% verified', percent,
        detail: number(verified) + ' of ' + number(totalFrames) + ' frames verified by Mac · ' +
            number(totalFrames - verified) + ' pending'};
}

function renderPhonePower(power) {
    const panel = el('pixelPower');
    if (!power || !Array.isArray(power.rows)) {
        panel.hidden = true;
        return;
    }
    const clock = clockFor(wellness?.zone);
    const signature = JSON.stringify([power, clock.zone]);
    if (!panel.hidden && panel.signature === signature) return;
    panel.hidden = false;
    panel.signature = signature;
    const rows = power.rows.slice(0,7).filter(r => r && valid(r.end) && r.end > 0 &&
        r.end < 253402300800 && valid(r.durationMs) && r.durationMs >= 900000 &&
        Number.isInteger(r.from) && Number.isInteger(r.to) && r.from <= 100 && r.to >= 0 && r.from >= r.to);
    const latest = rows[0];
    const state = {
        ready:'Ready', measuring:'Measuring', off:'Recorder off',
        bluetooth:'Bluetooth off', plugged:'Plugged in', unavailable:'Unavailable'
    };
    el('powerState').textContent = Object.prototype.hasOwnProperty.call(state, power.state) ?
        state[power.state] : 'Unavailable';
    el('powerState').classList.toggle('ok', power.state === 'ready' || power.state === 'measuring');
    const rate = r => valid(r.perHour) && r.perHour > 0 && r.from > r.to ?
        (r.perHour < .1 ? '<0.1' : r.perHour.toFixed(1)) + '%/h' : '';
    const mah = r => valid(r.mahPerHour) && r.mahPerHour > 0 ?
        (r.mahPerHour < .1 ? '<0.1' : r.mahPerHour.toFixed(1)) + ' mAh/h' : '';
    const time = r => clock.day.format(r.end*1000) + ' · ' + clock.time.format(r.end*1000);
    const quality = r => {
        const group = lockGroup(r);
        if (group === 'Regular Mac sync' || group === 'No Mac sync')
            return group + ' · Included in comparison';
        const context = syncContext(r);
        return [context === group ? '' : context, group, 'Measurement only'].filter(Boolean).join(' · ');
    };
    const levels = r => r.from + '% → ' + r.to + '% · ' + shortDuration(r.durationMs / 60000) + ' locked';
    el('powerResult').hidden = !latest;
    if (latest) {
        el('powerWindow').textContent = 'Last reading · ' + time(latest);
        el('powerRate').textContent = rate(latest) || mah(latest) || 'No change detected';
        el('powerCounter').textContent = rate(latest) ? mah(latest) : '';
        el('powerLevels').textContent = levels(latest) + (mah(latest) ?
            ' · '+(latest.mahPerHour*latest.durationMs/3600000).toFixed(1)+' mAh' : '');
        el('powerQuality').textContent = quality(latest);
    }
    const notes = [];
    if (power.state === 'off') notes.push('Start recording to measure battery use.');
    if (power.state === 'bluetooth') notes.push('Turn on Bluetooth to resume.');
    if (power.state === 'plugged') notes.push('Measurement pauses while connected to power.');
    if (power.state === 'unavailable') notes.push('Android battery data unavailable.');
    if (valid(power.shortMs) && power.shortMs >= 60000 && power.shortMs < 900000)
        notes.push('Latest lock lasted ' + shortDuration(power.shortMs / 60000) + '.');
    if (!latest || power.shortMs >= 60000)
        notes.push('Lock the unplugged phone for at least 15 minutes. An hour gives a steadier estimate.');
    else if (!rate(latest)) notes.push('No whole percentage point change was measured.');
    else if (latest.durationMs < 3600000) notes.push('Short interval · hourly estimate.');
    el('powerHint').hidden = !notes.length;
    el('powerHint').textContent = notes.join(' ');
    el('powerHistory').hidden = rows.length < 2;
    drainList(el('powerRows'), rows.map(r => ({
        key:r.start, end:r.end, durationMs:r.durationMs, points:r.from-r.to,
        mahPerHour:r.chargeFlat ? 0 : r.mahPerHour,
        label:r.from+'% → '+r.to+'% · '+quality(r)
    })));
}

// Measured compact/R10/R11 cadence in strap clock ticks for this firmware.
const expectedSets = ms => ms * 32768 / (1000 * 31504);
function syncContext(row) {
    const s = row.recorder, ms = row.durationMs;
    if (!(s?.schema >= 3) || s.durationMs !== ms) return '';
    if (!s.SYNC && (s.SYNC_RECENT_MS || 0) <= 15000) return 'No Mac sync';
    if (s.SYNC > 0 && s.SYNC_RECENT_MS >= .9*ms && s.SYNC_RECENT_MS <= ms) return 'Regular Mac sync';
    return 'Mixed Mac sync';
}
function lockGroup(row) {
    const s = row.recorder, ms = row.durationMs;
    if (!(s?.schema >= 3) || s.durationMs !== ms) return 'Earlier version';
    if (!row.complete) return 'In progress or interrupted';
    if (!Number.isSafeInteger(ms) || ms < 3600000) return 'Under 1 hour';
    if (s.RUNS || s.RUN_ENDS) return 'Recording restarted or stopped';
    if (!(s.RUN_MS >= .95*ms && s.RUN_MS <= ms && s.MATCHED >= .95*expectedSets(ms)))
        return 'Low sensor coverage';
    if (s.BREAK_COMPACT || s.BREAK_MOTION || s.BREAK_OPTICAL || s.INVALID_CLOCK ||
        s.FAULTS || s.STALLS || s.WRITE_ERRORS) return 'Sensor gap or write error';
    if (s.SYNC_ERRORS) return 'Sync interrupted';
    return syncContext(row);
}

// Each gauge has its own denominator. Flat readings contribute elapsed time
// but an entirely flat gauge cannot establish zero consumption.
function lockRate(rows, charge) {
    let ms = 0, drop = 0, count = 0;
    for (const row of rows) {
        let delta;
        if (charge) {
            if (row.chargeFlat === true) delta = 0;
            else if (valid(row.mahPerHour) && row.mahPerHour > 0)
                delta = row.mahPerHour*row.durationMs/3600000;
            else continue;
        } else {
            if (!Number.isInteger(row.from) || !Number.isInteger(row.to) ||
                row.from > 100 || row.to < 0 || row.from < row.to) continue;
            delta = row.from - row.to;
        }
        drop += delta;
        ms += row.durationMs;
        count++;
    }
    if (!count) return '';
    const unit = charge ? ' mAh/h' : '%/h';
    if (!drop) return (charge ? 'Flat counter' : 'Flat %') + ' (' + count + ')';
    const rate = drop * 3600000 / ms;
    return (rate < .05 ? '<0.1' : rate.toFixed(1)) + unit + ' (' + count + ')';
}

// Independent of the Health report. Keep the chosen interval and the native
// disclosure open across refreshes. Do no chart or table work while closed.
function recorderDiagnostics(snap) {
    const panel = el('recorderStats'), menu = el('statsRange'), host = el('statsRows');
    const rows = Array.isArray(snap.phoneDrain?.rows) ? snap.phoneDrain.rows.slice(0,7) : [];
    const periods = new Map();
    if (snap.recorderStats) periods.set('app', snap.recorderStats);
    const locks = new Map();
    for (const row of rows) {
        if (!row?.recorder || !valid(row.end) || row.end <= 0 || row.end >= 253402300800) continue;
        // Checkpoints replace the current row. Do not lose the selection as its end advances.
        const key = Number.isSafeInteger(row.start) ? 'start-' + row.start : String(row.end);
        periods.set(key, row.recorder);
        locks.set(key, row);
    }
    panel.hidden = !periods.size;
    if (panel.hidden) return;
    function draw() {
        if (!panel.open || panel.hidden) return;
        const clock = clockFor(wellness?.zone);
        const keys = [...periods.keys()];
        const signature = JSON.stringify([keys, rows.map(row=>row?.end), clock.zone]);
        if (menu.signature !== signature) {
            const previous = menu.value;
            menu.textContent = '';
            for (const key of keys) {
                const ms = (locks.get(key)?.end || 0)*1000;
                const label = key === 'app' ? 'Since app start' :
                    'Locked · ' + clock.day.format(ms) + ' · ' + clock.time.format(ms);
                menu.add(new Option(label, key));
            }
            if (periods.has(previous)) menu.value = previous;
            menu.signature = signature;
        }
        const data = periods.get(menu.value);
        if (!data) return;
        const locked = locks.get(menu.value);
        const view = JSON.stringify([menu.value, data, rows, clock.zone]);
        if (host.view === view) return;
        const get = k => Number.isSafeInteger(data[k]) && data[k] >= 0 ? data[k] : 0;
        const duration = get('durationMs'), run = get('RUN_MS');
        const text = ms => ms < 60000 ? Math.floor(ms/1000) + ' s' : shortDuration(Math.round(ms/60000));
        const rate = key => duration >= 60000 ? number(Math.round(get(key)*3600000/duration))+'/h' : 'Measuring';
        const share = key => run ? (100*get(key)/run).toFixed(1)+'%' : '—';
        const phy = key => ['Unknown','1M','2M','Coded'][get(key)] || 'Other';
        const triple = prefix => ['COMPACT','MOTION','OPTICAL'].map(k => number(get(prefix+k))).join(' / ');
        const group = title => {
            const h = document.createElement('h3');
            h.textContent = title;
            host.appendChild(h);
        };
        const line = (label, value) => {
            const row = document.createElement('div'), b = document.createElement('b');
            row.textContent = label;
            b.textContent = value;
            row.appendChild(b);
            host.appendChild(row);
        };
        host.textContent = '';
        if (locked) {
            group('Selected lock · ' + text(duration));
            const rates = [];
            if (valid(locked.perHour) && locked.perHour > 0)
                rates.push(locked.perHour.toFixed(1) + '%/h');
            if (valid(locked.mahPerHour) && locked.mahPerHour > 0)
                rates.push(locked.mahPerHour.toFixed(1) + ' mAh/h');
            line('Whole phone', rates.join(' · ') || 'No measured drop');
            if (Number.isSafeInteger(locked.build) && locked.build > 0)
                line('Recorder build', String(locked.build));
            if (duration && Number.isSafeInteger(locked.cpuMs) && locked.cpuMs >= 0)
                line('Strap Lab CPU time', (locked.cpuMs * 3600 / duration).toFixed(1) + ' s/h');
            line('High-rate share of lock', duration ? (100*run/duration).toFixed(1)+'%' : '—');
            line('Comparison',lockGroup(locked));
            if (duration && data.schema >= 3) {
                line('Matched sensor coverage',Math.min(100,100*get('MATCHED')/expectedSets(duration)).toFixed(1)+'%');
                line('Recent Mac sync', (get('SYNC') ? 100*get('SYNC_RECENT_MS')/duration : 0).toFixed(1)+'%');
            }
        }
        group('Bluetooth · ' + text(duration));
        line('High-rate time',text(run));
        line(data.lastKnown ? 'Last known PHY · TX / RX' : 'Last PHY · TX / RX',phy('tx')+' / '+phy('rx'));
        line('Requested high / balanced',share('HIGH_MS')+' / '+share('BALANCED_MS'));
        line('Simulated high',share('SHADOW_HIGH_MS'));
        line('Would lower / raise',text(get('WOULD_LOWER_MS'))+' / '+text(get('WOULD_RAISE_MS')));
        if (data.schema >= 2) {
            line('Delay checks / resolved',get('PROVISIONAL')+' / '+get('RESOLVED'));
            line('In-stream stalls over 4 s',number(get('STALLS')));
            if (data.schema >= 3) {
                line('High-rate starts / stops',number(get('RUNS'))+' / '+number(get('RUN_ENDS')));
                line('Early retries after disconnect',number(get('EARLY_TRIALS')));
            }
            if (data.schema >= 4) {
                line('Disconnects / timeouts',get('DISCONNECTS')+' / '+get('TIMEOUT_DROPS'));
                line('Eligible for early retry',number(get('EARLY_ARMED')));
                line('Early retries restored / failed',get('EARLY_RECOVERED')+' / '+get('EARLY_FAILED'));
            }
            line('History during high rate', text(get('TRANSFER_MS')));
        }
        line('High / balanced requests',get('REQUEST_HIGH')+' / '+get('REQUEST_BALANCED'));
        line('Refused requests',get('DENIED'));
        line('Held high · pulse / motion / optical',triple('LATCH_'));
        line('Watchdog / fault / refusal',get('LATCH_POLL')+' / '+get('LATCH_FAULT')+' / '+get('LATCH_DENIED'));
        group('Pulse / motion / optical');
        line('Frames',triple(''));
        line('Delayed but continuous',triple('LATE_'));
        line('Continuity breaks',triple('BREAK_'));
        line('Matching timestamps',number(get('MATCHED')));
        line('Invalid clocks / decoder faults',get('INVALID_CLOCK')+' / '+get('FAULTS'));
        group('Strap history');
        line('Sessions / rechecks',get('HISTORY')+' / '+get('REPLAY'));
        line('Caught up / transfer ended',get('CAUGHT_UP')+' / '+get('END_TRANSFER'));
        line('Beyond checked range',get('HEAD_EXCEEDED'));
        line('Phase / session timeouts',get('PHASE_TIMEOUT')+' / '+get('SESSION_TIMEOUT'));
        line('Range changed / interrupted',get('RANGE_CHANGED')+' / '+get('INTERRUPTED'));
        line('Unverified writes / invalid data',get('UNVERIFIED')+' / '+get('OTHER_INVALID'));
        group('Local recording & Mac sync');
        line('Live commits',rate('COMMITS'));
        line('Frames per commit',get('COMMITS') ? (get('FRAMES')/get('COMMITS')).toFixed(2) : '—');
        line('Live write failures',get('WRITE_ERRORS'));
        if (data.schema >= 2) {
            const byHour = (...keys) => duration >= 60000 ?
                keys.map(key => number(Math.round(get(key)*3600000/duration))).join(' / ') : 'Measuring';
            line('History data / cursor / motion per h',byHour('HISTORY_DATA','HISTORY_CURSOR','HISTORY_MOTION'));
            line('Mac sync / motion per h',byHour('SYNC_WRITES','MAC_MOTION'));
            line('Rollups / repairs / coverage per h',byHour('ROLLUPS','REPAIRS','COVERAGE_WRITES'));
            line('Drive grants / uses / receipts per h',byHour('DRIVE_GRANTS','DRIVE_SPENDS','DRIVE_RECEIPTS'));
        }
        line('Storage checks / refreshes',rate('STORAGE_CHECKS')+' / '+rate('REFRESHES'));
        line('Coverage checkpoints',rate('CHECKPOINTS'));
        line('Listener timeouts / retries',rate('ACCEPT_TIMEOUT')+' / '+rate('WIFI_RETRIES'));
        line('Mac exchanges',get('SYNC') ? rate('SYNC') : 'No sync');
        line('Sync errors',get('SYNC_ERRORS'));
        line('Payload sent / received',[get('UP_BYTES'),get('DOWN_BYTES')].map(n => (n/1048576).toFixed(2)+' MiB').join(' / '));
        if (snap.recorderStats?.schema >= 2 || data.schema >= 2) {
            group('Controlled comparison · recent locks');
            for (const label of ['Regular Mac sync','No Mac sync']) {
                const sample = [...locks.values()].filter(row => lockGroup(row) === label);
                const means = [lockRate(sample,true),lockRate(sample,false)].filter(Boolean);
                line(label,means.join(' · ') || 'No qualifying readings');
            }
            const hint = document.createElement('small');
            hint.textContent = 'Only completed locks of at least one hour with ≥95% matched coverage and no interruptions qualify. All measured intervals appear under Pixel battery. Regular sync requires a successful exchange in the past 15 s for ≥90% of the lock. No sync alone cannot confirm the Mac was off.';
            host.appendChild(hint);
        }
        host.view = view;
    }
    panel.ontoggle = menu.onchange = draw;
    draw();
}

function renderSync(snap) {
    renderPhonePower(snap.phoneDrain);
    recorderDiagnostics(snap);
    const progress = driveProgress(snap), r = snap.retention;
    const warn = [snap.syncMessage, snap.warning,
        !sensorWindow && radioLabel(snap.sensorCode,snap.retrySeconds || 0)].filter(Boolean).join(' · ');
    const count = n => Number.isSafeInteger(n) && n >= 0;
    const clock = clockFor(wellness?.zone);
    const timestamp = t => count(t) && t > 0 && t < 253402300800;
    const dateTime = t => clock.day.format(t * 1000) + ' · ' + clock.time.format(t * 1000);
    // Future timestamps are valid schedules, never evidence of a past restore.
    const when = t => timestamp(t) && age(t) >= -5 ? dateTime(t) : '';
    const receipt = !r?.ownDrive && count(r?.uploaded) && r.uploaded > 0 && when(r.uploadedAt);
    const helper = r?.automate ? 'Automate' : 'Tasker';
    const restored = r?.ownDrive && r.helperVerified!==false && when(r.restoredAt);
    const retry = timestamp(r?.retryAt) ? r.retryAt : 0;
    const next = r?.ownDrive && !retry && timestamp(r.taskerNext) ? r.taskerNext : 0;
    const scheduled = next && (age(next) < 0
        ? 'Next ' + helper + ' check · ' + dateTime(next) : helper + ' check due');
    const retryLabel = retry && retry > Date.now()/1000
        ? 'Next attempt at ' + clock.time.format(retry * 1000)
        : 'Retry pending';
    const sync = el('syncCards');
    sync.hidden = false;
    sync.innerHTML = '<div class="drive-card"><div class="row"><b>Drive via Mac</b><b>' +
        progress.label + '</b></div>' +
        (valid(progress.percent) ? '<progress aria-label="Drive coverage verified by Mac" max="100" value="' +
            progress.percent + '"></progress><small>' + progress.detail + '</small>' : '') +
        (snap.verified===0 && snap.totalFrames>0 ?
            '<small>Waiting for a verified restore. Unverified frames stay on the Pixel.</small>' : '') +
        '<small>Strap Lab Encrypted Archive / Mac</small></div>' +
        '<div class="drive-card phone-drive' + (retry ? ' waiting' : '') + '">' +
        '<b>Pixel to Google Drive</b>' +
        '<small>' + esc(snap.driveStatus || 'Waiting for upload status') + '</small>' +
        (r?.ownDrive ? '<small>Independent backup · ' +
            (restored ? 'download verified ' + restored +
            ' · through frame ' + number(r.cloudThrough) : 'awaiting first restore') + '</small>' :
            '<small>' + (r?.enrolled ? 'Start your Automate flow or Tasker profile, then open the time menu → Drive backup.' :
            'Connect once to the paired Mac to enroll independent Drive backup.') + '</small>') +
        (scheduled ? '<small>' + scheduled + '</small>' : '') +
        (!r?.ownDrive && count(r?.uploadSlots) ? '<small>' + (r.uploadSlots ?
            number(r.uploadSlots)+' unused upload links on this phone' :
            'No upload links left. The Mac must replenish them. Recording continues locally.')+'</small>' : '') +
        (retry ? '<small><b>' + retryLabel + '</b> · Unverified frames stay local</small>' : '') +
        (!r?.ownDrive && count(r?.uploaded) ? '<small>' +
            (r.uploaded ? 'Latest directly uploaded frame · ' + number(r.uploaded) : 'No receipt yet') + '</small>' : '') +
        (receipt ? '<small>Last upload receipt · ' + receipt + '</small>' : '') +
        '<small>' + (r?.ownDrive ? 'My Drive / Strap Lab Pixel Backups' :
            'Strap Lab Encrypted Archive / Pixel') + '</small></div>' +
        detail('Phone storage', number(snap.dbMiB) + ' MiB') +
        (when(snap.lastMacSync) ? detail('Last Mac sync',when(snap.lastMacSync)) : '') +
        detail('Pending Mac sync', count(snap.unsent) ? number(snap.unsent) + ' unsent' : 'Unknown') +
        (count(r?.rawFrames) ? detail('Raw frames on phone', number(r.rawFrames) +
            (r.rawFrames && r.oldest > 0 && valid(r.oldest) ? ' · oldest ' + elapsed(r.oldest) : '')) : '') +
        (count(r?.waiting) ? detail(r?.ownDrive ? 'Over 24h awaiting Drive recheck' :
            'Over 24h awaiting sync or verification', number(r.waiting) +
            (when(r.countedAt)?' · '+clock.time.format(r.countedAt*1000):'')) : '') +
        (count(r?.removed) ? detail('Raw frames removed since update', number(r.removed)) : '') +
        (r ? detail('Last cleanup check', when(r.checked) || 'Pending') : '') +
        '<p class="explain">Raw frame cleanup starts after 24h on Pixel and 48h on Mac. ' +
        (r?.ownDrive ? 'The Pixel rechecks the cloud copy before cleanup, even with the Mac off. ' :
            'Both require a verified Drive restore. Pixel also waits for Mac sync. ') +
        'Compact history stays.</p>' +
        (warn ? '<p class="explain loc-warn">' + esc(warn) + '</p>' : '') +
        (snap.historyStatus ? detail('Strap history', snap.historyStatus) : '');
}

let wellness = null;
let wellnessVersion, lastOverview, savedAssessment = false;
let phoneClock;
// PixelWellness keys days by LocalDate. A WebView can fall back to another
// locale, so never use the display order or punctuation as a database key.
function dateKey(timeZone) {
    const fmt = new Intl.DateTimeFormat('en-US', {timeZone, calendar:'gregory',
        numberingSystem:'latn', year:'numeric', month:'2-digit', day:'2-digit'});
    return {format(ms) {
        const parts = {};
        for (const {type,value} of fmt.formatToParts(ms)) parts[type]=value;
        return parts.year+'-'+parts.month+'-'+parts.day;
    }};
}
function clockFor(zone) {
    if (phoneClock && phoneClock.zone === zone) return phoneClock;
    const make = timeZone => ({
        zone,
        date: dateKey(timeZone),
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

function renderBaseline(w, today) {
    const root=el('baselineReview'), label=el('baselineLabel'), list=el('baselineList');
    const day=w?.days.at(-1), count=day?.baselineNights;
    root.hidden=!day || !Number.isInteger(count) || count<0 || count>7;
    if (root.hidden) return;
    const history=new Map([...(Array.isArray(w.priorDays)?w.priorDays:[]),...w.days]
        .filter(d=>d?.date && d.date<today).map(d=>[d.date,d]));
    label.textContent='Pixel baseline · '+count+' of 7 earlier nights qualified';
    const rows=[];
    for(let n=1;n<=7;n++){
        const key=new Date(Date.parse(today)-n*86400000).toISOString().slice(0,10);
        const d=history.get(key);
        const date=new Date(key+'T12:00:00Z').toLocaleDateString('en-GB',
            {weekday:'short',day:'numeric',month:'short',timeZone:'UTC'});
        const reason=d?.eligible?'Qualified':d?.recoveryReason ||
            (d?.observedMin?'Insufficient overnight evidence':'No phone summary');
        const detail=[valid(d?.restMin)?shortDuration(d.restMin)+' quiet rest':'',
            valid(d?.motionMin)&&valid(d.restMin)?shortDuration(d.motionMin)+' motion coverage':'',
            valid(d?.hrvWindows)?number(d.hrvWindows)+' HRV windows':'',
            valid(d?.respWindows)?number(d.respWindows)+' breathing windows':''].filter(Boolean);
        const row=document.createElement('div'), title=document.createElement('b');
        title.textContent=date+' · ';
        row.append(title,document.createTextNode(reason));
        if(detail.length){
            const note=document.createElement('small');
            note.textContent=detail.join(' · ');
            row.append(note);
        }
        rows.push(row);
    }
    list.replaceChildren(...rows);
}

// One wake date, several independent intervals. Credit quiet minutes only,
// never elapsed time, duplicates, or an interruption already in the main rest.
function restPeriods(day) {
    const periods=[];
    for (const p of [day,...(Array.isArray(day.episodes)?day.episodes:[])]) {
        if (!p || !valid(p.start) || !valid(p.end) || p.start<=0 || p.end<=p.start ||
            p.end>=8640000000000 || !valid(p.restMin) || p.restMin<=0 ||
            p.restMin*60>p.end-p.start ||
            periods.some(x=>x.start<p.end && p.start<x.end)) continue;
        periods.push(p);
    }
    return periods.sort((a,b)=>a.start-b.start);
}
function restTotal(day) {
    const periods=restPeriods(day);
    return periods.length ? periods.reduce((s,p)=>s+p.restMin,0) : day.restMin;
}
function restTrend(day) {
    return {...day,restMin:restTotal(day)};
}
function renderPixelRest(days, clock) {
    const root=el('pixelRest'), list=el('pixelRestList');
    const rows=[];
    for (const day of days.slice().reverse()) {
        const periods=restPeriods(day);
        if (!periods.length) continue;
        const article=document.createElement('article');
        const title=document.createElement('h3');
        title.textContent=clock.day.format(periods[0].end*1000)+
            (periods.length>1?' · '+shortDuration(restTotal(day))+' quiet in total':'');
        article.append(title);
        for (const p of periods) {
            const row=document.createElement('div'), label=document.createElement('b');
            const times=document.createElement('span'), info=document.createElement('small');
            row.className='rest-row';
            label.textContent=p===day ? (p.provisional?'Unconfirmed rest':'Main rest') :
                p.kind==='nap' ? 'Possible nap' : 'Separate rest';
            times.textContent=clock.time.format(p.start*1000)+'–'+clock.time.format(p.end*1000);
            info.textContent=[shortDuration(p.restMin)+' quiet', p.periods>1?p.periods+' rest periods':'',
                p.provisional ? 'waiting for wake evidence' :
                p.confidence==='limited' ? 'limited evidence' : '',
                valid(p.breakMin) && p.breakMin>0 ? shortDuration(p.breakMin)+(p.periods>1?' outside credited rest':' active or unobserved') : ''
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
    return {date:today, start:sleep.start, end:sleep.end, asleep:sleep.totalAsleep??sleep.asleep,
        mainAsleep:sleep.asleep, extraAsleep:sleep.extraAsleep,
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
        const localRest=valid(row.start) && valid(row.end) && valid(row.restMin);
        const prefer=m.date===today ? useMac : !localRest && valid(m.recovery) && !valid(row.recovery);
        // Keep the entire overnight set together, including missing metrics.
        // An independent Mac sleep estimate is always labelled separately.
        if (prefer) {
            for(const k of ['hrv','rhr','resp','recovery','hrvWindows','respWindows']) delete row[k];
        }
        for (const key of ['hrv','rhr','resp','recovery','cardio','asleep']) {
            if (!prefer && (localRest || (m.date===today && row.eligible)) &&
                key!=='cardio' && key!=='asleep') continue;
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
        rows.push(byDate.has(date) ? restTrend(byDate.get(date)) : {date,macKeys:[]});
    }
    return rows;
}

function refreshOverview() {
    const root=el('phoneToday'), clock=clockFor(wellness?.zone), today=clock.date.format(Date.now());
    el('localDate').textContent=clock.day.format(Date.now());
    const current=!savedAssessment && recent(wellness?.asOf,90);
    const w=(current || (wellness?.phoneFirst && recent(wellness.asOf,86400))) &&
        clock.date.format(wellness.asOf*1000)===today &&
        wellness.days.at(-1).date===today ? wellness : null;
    if (data?.coach) {
        // A saved report can be from a different release. It must not
        // prevent the Pixel's own readings from rendering.
        try { renderArchive(data.coach); }
        catch { el('archiveHint').textContent='Mac report unavailable. Waiting for the next sync.'; }
    }
    const native=w?.days.at(-1), mac=dailyReport(today,clock);
    const localRest=valid(native?.restMin) && valid(native.start) && valid(native.end);
    const useMac=!!mac && !localRest && !valid(native?.recovery) &&
        (!native || valid(mac.recovery) || (!native.eligible && mac.eligible));
    const stress=current && w && quietStress(w);
    const liveActivity=recent(localData?.now,90) && clock.date.format(localData.now*1000)===today &&
        valid(localData.observedMin) && valid(localData.cardio) ? localData : null;
    const activity=liveActivity ?? native ?? mac;
    const day=useMac?mac:native ?? liveActivity;
    const version=[wellnessVersion,!!w,current,today,reportRevision,!!mac,!!liveActivity,
        stress?.saved,stress?.t,activity?.observedMin,activity?.cardio,
        Math.floor((localData?.lastPulse?.t || 0)/60)];
    if(lastOverview && version.every((v,i)=>v===lastOverview[i]))return;
    const trends=dailyTrends(today,wellness?.days,mac,useMac,liveActivity);
    const week=el('pixelWeek');
    const observed=(w?.days || []).filter(d=>d.observedMin>0);
    const nights=(w?.days || []).filter(d=>valid(d.restMin)&&!d.provisional);
    week.hidden=!observed.length;
    week.textContent='Pixel · '+observed.length+(observed.length===1?' recorded day':' recorded days')+' in the last 7'+
        (nights.length?' · '+shortDuration(Math.round(nights.reduce((s,d)=>s+restTotal(d),0)/nights.length))+
        ' average quiet rest across '+nights.length+' confirmed '+(nights.length===1?'night':'nights'):'');
    const sourced=trends.some(d=>d.macKeys.length);
    el('phoneTrends').hidden=!trends.length;
    el('trendSource').hidden=!sourced && !!w && current;
    el('trendSource').textContent=[sourced?'Includes synced Mac readings':'',
        (!w || !current) && wellness?'Last Pixel summary · '+dt(wellness.asOf):''].filter(Boolean).join(' · ');
    dayLens(el('localLens'),trends,'phone',wellness?.priorDays?.map(restTrend));
    el('sensorTrends').hidden=!w || !current;
    if(w)dayLens(el('sensorLens'),w.days,'sensor');
    if(!day){
        root.hidden=el('localVitals').hidden=true;
        if(el('pixelBrief'))el('pixelBrief').hidden=true;
        lastOverview=version;
        syncHubEmpty();
        return;
    }
    const duration=useMac?day.asleep:restTotal(day);
    const night=valid(useMac?day.mainAsleep:day.restMin) && valid(day.start) && valid(day.end);
    const extras=useMac?day.extraAsleep:duration-(day.restMin||0);
    root.hidden=el('localVitals').hidden=el('pixelCards').hidden=false;
    const phoneTime=t=>clock.time.format(t*1000);
    const source=useMac?'Mac report · '+phoneTime(data.now):
        (w && !current?'Saved Pixel · ':'Pixel · ')+phoneTime(w?.asOf ?? liveActivity.now);
    el('localAge').textContent=source;
    el('vitallabel').hidden=!useMac && !w?.phoneFirst;
    el('vitallabel').textContent=night ? source+' · '+phoneTime(day.start)+'–'+phoneTime(day.end) : source;
    const ready=w?.phoneFirst && !useMac && native?.baselineNights>=3 && !valid(native.recovery);
    const recovery=ready ? {value:'Pending',detail:'baseline ready',
        reason:native.recoveryReason || 'Waiting for a qualifying rest today.'} : day===liveActivity ?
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
        [useMac?'Sleep':'Quiet rest',shortDuration(duration),day.provisional?'provisional':
            extras>0?(night?'day total':'possible nap'):night?'estimated':'awaiting data',sleepPct,'#c9b4ff'],
        ['Cardio',number(activity.cardio),(useMac && activity!==mac?'Pixel · ':'')+shortDuration(activity.observedMin)+' observed',cardioPct,'#ffd27d']
    ];
    el('nightNumbers').innerHTML=stats.map(([label,value,info,pct,col],i)=>
        '<div><span class="num-top"><span>'+label+'</span>'+miniRing(pct,col)+'</span><b>'+value+'</b><small>'+info+'</small>'+
        (valid(recovery.progress) && !i ? '<span class="baseline" aria-hidden="true">'+
            [1,2,3].map(n=>'<i class="'+(recovery.progress>=n?'filled':'')+'"></i>').join('')+'</span>' : '')+'</div>').join('');
    const summary=extras>0 ? (night?'Main rest · '+phoneTime(day.start)+'–'+phoneTime(day.end)+' · '+
        shortDuration(useMac?day.mainAsleep:day.restMin)+'\n':'')+
        shortDuration(extras)+(useMac?' additional sleep':' additional quiet rest') :
        night?(useMac?'Mac sleep window · ':'Pixel quiet rest · ')+phoneTime(day.start)+'–'+phoneTime(day.end):'';
    el('nightContext').textContent=[summary, !useMac && day?.periods>1 ? day.periods+' measured rest periods' : '', !useMac && day?.macMotionMin>0 ? 'Includes synced Mac movement' : '', recovery.reason].filter(Boolean).join('\n');
    renderBaseline(w,today);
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
            const last=localData?.lastPulse;
            const localTime=last && validPulse(last.t,last.bpm) ?
                (clock.date.format(last.t*1000)===today?'':clock.day.format(last.t*1000)+' ')+phoneTime(last.t) : '';
            el('briefTitle').textContent=localTime?'Last pulse saved · '+localTime:'Reading times';
            const overnight=night ? 'Overnight vitals use '+phoneTime(day.start)+'–'+phoneTime(day.end)+
                (day.provisional?' (unconfirmed).':'.') : 'No confirmed overnight period yet.';
            el('briefSource').textContent=overnight+' '+(useMac?'Mac report':w?
                (current?'Pixel analysis':'Saved Pixel analysis'):'Pixel activity')+' at '+
                phoneTime(useMac?data.now:w?.asOf ?? liveActivity.now)+'.';
            el('briefValues').textContent=briefBits.join(' · ');
        }
    }
    el('restCoverage').textContent=[
        valid(native?.dayMotionMin)?'Pixel today · '+shortDuration(native.observedMin)+' pulse · '+
            shortDuration(native.dayMotionMin)+' motion':'',
        !useMac && valid(native?.restMin)?'Quiet rest · '+
            (native.motionMin>0?shortDuration(native.motionMin)+' with motion data':'pulse only')+
            (native.macMotionMin>0?' · '+shortDuration(native.macMotionMin)+' from Mac movement':'')+
            (native.historyMotionMin>0?' · '+shortDuration(native.historyMotionMin)+' from strap history':''):''
    ].filter(Boolean).join(' · ');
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
    localData = keepChart ? {...snap,hr:localData?.hr,chartEnd:localData?.chartEnd} : snap;
    // A cold WebView may start between two analysis runs. A matching saved
    // report can fill the overnight cards, but cannot make stress live.
    const saved=!snap.wellness && !!snap.savedWellness?.phoneFirst;
    const w=snap.wellness || (saved ? snap.savedWellness : null);
    if(w && recent(w.asOf,saved?86400:90) && Array.isArray(w.days) && w.days.length && w.days.length<=7 &&
        w.days.every(d=>d && /^\d{4}-\d{2}-\d{2}$/.test(d.date)) &&
        (!wellness || !recent(wellness.asOf,86400) || w.asOf>=wellness.asOf)){
        savedAssessment = saved;
        const key=JSON.stringify(w);
        if (key !== wellnessVersion) {
            wellness=w;
            wellnessVersion=key;
        }
    }
    try { refreshOverview(); }
    finally { showDirect(); }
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
        el('chartRefresh').hidden = true;
    }
    el('pixelTimeline').hidden = activity.hidden && !history.childElementCount;
    if (!snap.storageHidden) renderSync(snap);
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

// Chart scans finish independently. Never replace a newer snapshot or
// advance the phone's reading timestamp with the chart worker's time.
window.strapChart = chart => {
    if (!localData) return false;
    const note=el('chartRefresh');
    if (!chart) {
        note.textContent='Refreshing phone history…';
        note.hidden=false;
    } else {
        if (chart.span!==localData.span || !valid(chart.end) ||
            chart.end < (localData.chartEnd ?? 0) || !validSeries(chart.hr)) return false;
        const html=timelineChart(chart);
        localData={...localData,hr:chart.hr,chartEnd:chart.end};
        el('phoneHistory').innerHTML=html;
        note.hidden=true;
    }
    el('pixelTimeline').hidden=false;
    return true;
};

window.strapLocal = snap => {
    if (!snap || typeof snap !== 'object') return false;
    if (valid(snap.now) && recent(localData?.now, 90) && snap.now < localData.now) return false;
    renderLocal(snap);
    return true;
};

window.strapSummaryFailure = (health, sensors) => {
    // Keep the original timestamps and the last chart intact. Only a
    // successful local read can replace it or show an empty window.
    const when = valid(localData?.now) ? ' · Last update ' + dt(localData.now) : '';
    el('healthSummary').textContent = 'Retrying local readings' + when + '\n' + health;
    el('pixelSummary').textContent = 'Retrying sync and storage readings' + when + '\n' + sensors;
    el('healthSummary').hidden = el('pixelSummary').hidden = false;
    return true;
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
    sensorWindow = null;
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
        const z = fresh ? hrZone(sample.bpm, localData?.thresholds || data?.coach?.thresholds) : null;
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
    el('chargeHold').hidden = value === '—' || charge.value > 25;
}

window.strapBattery = (value, ms) => {
    if (!directEnabled || !valid(value) || value < 0 || value > 100 || !valid(ms) ||
        !recent(ms/1000,180) || (charge && charge.ms > ms && recent(charge.ms/1000,180))) return false;
    charge={value,ms};
    showCharge();
    return true;
};

window.strapDirect = (enabled, paired) => {
    if (typeof paired === 'boolean') macPaired = paired;
    if (directEnabled !== !!enabled) clearDirect();
    directEnabled = !!enabled;
    showBurstCards();
    el('pixelSignals').hidden = !directEnabled;
    syncState();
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
// Only the visual freshness labels use this timer. Resume immediately on
// return, even after a lock longer than the entire selected chart window.
let ageTimer = document.hidden ? null : setInterval(ageReadings,1000);
document.addEventListener('visibilitychange', () => {
    if (document.hidden) {
        if (ageTimer !== null) clearInterval(ageTimer);
        ageTimer = null;
        return;
    }
    if (ageTimer === null) ageTimer = setInterval(ageReadings,1000);
    ageReadings();
});
