// The network client and native reader supply data. No credentials enter this renderer.
let online = false;
let current = null;
const age = t => Date.now() / 1000 - t;
const recent = (t, seconds) => Number.isFinite(t) && age(t) >= -5 && age(t) < seconds;
const valid = Number.isFinite;

function syncState() {
    const reportFresh = data && recent(data.now, 75);
    const pulseFresh = pulse && recent(pulse.t, 30);
    el('phoneLink').classList.toggle('ok', online);
    el('phoneLink').textContent = online ? 'Mac connected' : 'Mac offline';
    if (!data) return;
    const active = online && reportFresh && pulseFresh;
    el('phoneAge').classList.toggle('ok', !!active);
    el('phoneAge').textContent = data.demo ? 'Simulation' :
        !online ? 'Saved report' : !reportFresh ? 'Sync overdue' :
        !pulseFresh ? 'Waiting for pulse' : 'Recent pulse';
    el('scopeTitle').textContent = active ? 'Latest Mac pulse' : 'Last recorded pulse';
}

window.strapStatus = (message, connected) => {
    online = connected === true;
    el('phoneMessage').textContent = String(message || '');
    syncState();
};

function paint(d) {
    // All chart strings originate in the shared monitor. Keep labels and
    // user-entered activity names escaped, and accept numeric scales only.
    const c = d.coach;
    if (!(valid(d.now) && c && c.today && c.current &&
          valid(c.current.seconds) && valid(c.current.pairs) &&
          c.thresholds.every(valid) &&
          c.today.sleep.stages.every(r => ['Awake','Light','Deep','REM'].includes(r[2])) &&
          (!d.trend.samples || valid(d.trend.level)) &&
          [d.hr,d.rr,d.battery].every(s => s.points.every(p => valid(p[0]) && valid(p[1]))))) {
        throw new Error('Invalid report');
    }
    data = d;
    el('phoneEmpty').hidden = true;
    el('phoneReport').hidden = false;
    el('phoneSynced').textContent = 'Report generated · ' + dt(d.now);
    el('phoneLast').textContent = 'Last reading · ' + dt(d.latest);
    el('inventory').parentElement.parentElement.style.gridTemplateColumns = '1fr';
    inventory(d.counts);
    el('inventory').innerHTML += detail('Pulse gaps over 5 seconds',number(d.gaps))
        + detail('Zero-value HR packets',number(d.zero));
    el('battery').innerHTML = note('Waiting for a battery report.');
    if (d.power) showPower(d);
    el('research').hidden = !d.evidence;
    if (d.evidence) showEvidence(d);

    pulse = beat = imu = light = null;
    el('coverage').textContent = '';
    for (const [id,label,description] of [['imu','imuLabel','motion'],['light','lightLabel','optical']]) {
        if (!d[description]) {
            el(id).textContent = 'No ' + description + ' samples';
            el(label).textContent = 'Waiting for data';
        }
    }
    el('axis').hidden = !d.motion;
    el('lane').hidden = !d.optical;
    initLanes(d);
    renderCoach(c);
    draw();
    syncState();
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
            el('phoneReport').hidden = true;
            el('phoneEmpty').hidden = false;
        }
        window.strapStatus('Report unavailable. Waiting for the next sync.', false);
        return false;
    } finally {
        if (position) window.scrollTo(0,position);
    }
};

for (const [k,[name]] of Object.entries(metrics)) {
    const button = document.createElement('button');
    button.textContent = name;
    button.dataset.key = k;
    button.onclick = () => { key = k; if (data) draw(); };
    el('tabs').append(button);
}
el('axis').onclick = cycleAxis;
window.addEventListener('resize', () => { if (data) draw(); });

// Keep direct readings out of the Mac report. HRV uses the same range,
// successive-difference filter and minimum sample count as coach.intervals.
let sample = null;
let previous = null;
let pairs = [];
let lastInterval = null;
let charge = null;

function clearDirect() {
    sample = previous = lastInterval = charge = null;
    pairs = [];
}

function showDirect() {
    if (el('direct').hidden) return;
    const fresh = sample && recent(sample.ms/1000, 6);
    const hasRR = fresh && lastInterval && recent(lastInterval.ms/1000, 6);
    el('directState').textContent = fresh ? 'Live · Bluetooth' : sample ? 'Signal paused' : 'Waiting';
    el('directHR').textContent = fresh ? number(sample.bpm) : '—';
    el('directRR').textContent = hasRR ? number(lastInterval.value) + ' ms' : '—';
    el('directBattery').textContent = fresh && charge && recent(charge.ms/1000, 180)
        ? number(charge.value) + '%' : '—';
    const rmssd = hasRR && pairs.length >= 60
        ? Math.sqrt(pairs.reduce((sum,p) => sum+p.sq, 0) / pairs.length) : null;
    el('directHRV').textContent = rmssd === null ? '—' : number(rmssd) + ' ms';
    el('directNote').textContent = !sample ? 'Waiting for heart rate from your strap.' :
        !fresh ? 'Last phone reading · ' + dt(sample.ms/1000) :
        !hasRR ? 'Waiting for beat intervals.' :
        pairs.length < 60 ? 'HRV · ' + pairs.length + ' of 60 beat pairs' :
        'Filtered RMSSD · ' + pairs.length + ' beat pairs in the last 5 min';
}

window.strapDirect = enabled => {
    if (el('direct').hidden === !!enabled) clearDirect();
    el('direct').hidden = !enabled;
    showDirect();
};

window.strapPulse = (bpm, intervals, battery, ms) => {
    if (el('direct').hidden || !valid(ms) || !recent(ms/1000, 6)
        || (sample && ms <= sample.ms) || !valid(bpm) || bpm <= 0 || bpm > 255) return false;
    sample = {bpm, ms};
    if (valid(battery) && battery >= 0 && battery <= 100) charge = {value:battery, ms};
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
    while (pairs.length && pairs[0].ms < ms - 300000) pairs.shift();
    showDirect();
    return true;
};

function ageReadings() { syncState(); showDirect(); }
setInterval(ageReadings,1000);
document.addEventListener('visibilitychange',ageReadings);
