// The five main screens. They only read what shell.js has already checked:
// the phone snapshot, the phone's daily analysis and the saved Mac report.
// They live in a shadow root, so the older report styles cannot reach them.
const app = el('app'), legacy = el('legacy');
const shade = app.attachShadow({mode:'open'});
shade.innerHTML = '<style>' + DESIGN_CSS + '</style><div class="view" id="view"></div><slot></slot>' +
    '<nav class="tabs" role="tablist" aria-label="Screens"></nav>';
const view = shade.getElementById('view'), tabBar = shade.querySelector('nav');
const calm = matchMedia('(prefers-reduced-motion:reduce)').matches;

const TABS = ['today','exercise','sleep','trends','device'];
const TYPES = ['Run','Walk','Ride','Strength','Other'];
// Older reports stay complete. Each part of the sensor report has its own page.
const PARTS = {
    report:['Full report','health','all'], sensors:['All sensor readings','sensor','all'],
    quality:['Signal quality','sensor','quality'], battery:['Phone battery','sensor','battery'],
    storage:['Storage and backup','sensor','storage'], about:['Theme and privacy','sensor','about']
};
const ui = {stack:['today'], range:14, metric:'hrv', night:'bpm', date:null, open:{}, theme:'auto', reps:0, draft:null, saved:null, answered:{}};
const views = {};
let native = null, storage = null, wave = {motion:0, optical:0}, reps = null;

/* ---------- small helpers ---------- */
const f = n => +n.toFixed(1);
const secs = () => Date.now() / 1000;
const good = a => a.filter(valid);
const sorted = a => good(a).sort((x, y) => x - y);
const mean = a => { a = good(a); return a.length ? a.reduce((x, y) => x + y, 0) / a.length : null; };
const quantile = (a, p) => {
    a = sorted(a);
    if (!a.length) return null;
    const x = (a.length - 1) * p, i = x | 0;
    return a[i] + (a[Math.min(i + 1, a.length - 1)] - a[i]) * (x - i);
};
const middle = a => quantile(a, .5);
const span = m => { m = Math.round(m); return m >= 60 ? (m / 60 | 0) + 'h ' + String(m % 60).padStart(2, '0') + 'm' : m + 'm'; };
const minutes = s => s > 0 && s < 60 ? '<1 min' : Math.round(s / 60) + ' min';
const lap = s => {
    s = Math.max(0, Math.floor(s));
    const h = s / 3600 | 0, m = (s % 3600) / 60 | 0;
    return (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + String(s % 60).padStart(2, '0');
};
const sign = (v, d = 0) => (+v.toFixed(d) === 0 ? '±0' : (v > 0 ? '+' : '−') + Math.abs(v).toFixed(d));
const zoned = () => clockFor(wellness?.zone);
const hm = t => zoned().time.format(t * 1000);
const dayName = t => zoned().day.format(t * 1000);
const today = () => zoned().date.format(Date.now());
const shiftDate = (date, n) => new Date(Date.parse(date) + n * 86400000).toISOString().slice(0, 10);
const dateText = (date, options) => new Date(date + 'T12:00:00Z').toLocaleDateString('en-GB', {...options, timeZone:'UTC'});
const short = date => dateText(date, {day:'numeric', month:'short'});
const weekday = date => dateText(date, {weekday:'short'});
const limits = () => {
    const t = localData?.thresholds || data?.coach?.thresholds;
    return Array.isArray(t) && t.length === 5 && t.every(valid) ? t : defaultZones;
};
const zoneOf = v => limits().filter(t => v >= t).length;
const zoneText = z => z ? 'Zone ' + z + ', ' + limits()[z-1] + (z < 5 ? ' to ' + (limits()[z] - 1) : ' and up') : 'Below ' + limits()[0];
function midnight(t = secs()) {
    const [h, m] = hm(t).split(':').map(Number);
    const near = Math.floor(t / 60) * 60 - h * 3600 - m * 60, date = zoned().date.format(t * 1000);
    // A clock change can move midnight by an hour.
    return [near, near - 3600, near + 3600].find(x => hm(x) === '00:00' && zoned().date.format(x * 1000) === date) ?? near;
}
function ticks(a, b, hours) {
    const out = [];
    // Quarter hours, because some time zones are offset by 30 or 45 minutes.
    for (let t = Math.ceil(a / 900) * 900; t <= b; t += 900) {
        const label = hm(t);
        if (label.endsWith(':00') && +label.slice(0, 2) % hours === 0) out.push([t, label]);
    }
    return out;
}

const ICONS = {today:'<path d="M3 13h4l2.4-7 4.4 13 2.6-9 1.5 3H21"/>', exercise:'<path d="M3 9v6M6.5 6.5v11M17.5 6.5v11M21 9v6M6.5 12h11"/>',
    sleep:'<path d="M20 14.2A8 8 0 0 1 9.8 4 8 8 0 1 0 20 14.2Z"/>', trends:'<path d="M4 19V11M10 19V5M16 19v-6M21 19V8"/>',
    device:'<rect x="7" y="7" width="10" height="10" rx="3"/><path d="M9 7V3h6v4M9 17v4h6v-4"/>',
    Run:'<circle cx="15" cy="4.5" r="1.8"/><path d="M5 20l4.5-3 1.5-5 4 3-1 6M11 12l2.5-4.5L9 8l-2 3M13.5 7.5L16 11h3.5"/>',
    Walk:'<circle cx="12.5" cy="4.2" r="1.8"/><path d="M9 21l2.5-6-1-4 1.7-4 2.8 3.5 2.5 1M11.5 14l3 2.5 1 4.5M12 7.3L9 9l-.8 3"/>',
    Ride:'<circle cx="6" cy="16" r="3.5"/><circle cx="18" cy="16" r="3.5"/><path d="M6 16l4-8h5l3 8M10 8l4 8M8.5 8H11M15 8V5.5h2"/>',
    Strength:'<path d="M3 9v6M6.5 6.5v11M17.5 6.5v11M21 9v6M6.5 12h11"/>', Other:'<circle cx="12" cy="12" r="8.5"/><path d="M12 8v4.5l3 2"/>',
    nap:'<path d="M4 18V7M4 14h16v4M20 14c0-3-2-4-5-4H9"/>', back:'<path d="M15 5l-7 7 7 7"/>', go:'<path d="M9 6l6 6-6 6"/>'};
const icon = k => '<svg class="i" viewBox="0 0 24 24" aria-hidden="true">' + (ICONS[k] || ICONS.Other) + '</svg>';

/* ---------- blocks ---------- */
const card = (body, cls = '') => '<section class="card ' + cls + '">' + body + '</section>';
const head = (a, b = '') => '<div class="head"><h2>' + a + '</h2><small>' + b + '</small></div>';
const read = (a, b = '') => '<div class="read"><b>' + a + '</b><span>' + b + '</span></div>';
const kv = (a, b) => '<div class="kv"><span>' + a + '</span><b>' + b + '</b></div>';
const fact = (a, b, c = '') => '<div><small>' + a + '</small><b>' + b + '</b>' + (c ? '<small>' + c + '</small>' : '') + '</div>';
const live = (key, cls = '') => '<span class="' + cls + '" data-live="' + key + '"></span>';
const bar = (title, sub = '', extra = '') => '<div class="bar"><h1>' + title + (sub ? '<small>' + sub + '</small>' : '') + '</h1>' + extra + '</div>';
const sub = (title, note = '', extra = '') => '<div class="bar"><button class="back" data-back aria-label="Back">' + icon('back') +
    '</button><h1>' + title + (note ? '<small>' + note + '</small>' : '') + '</h1>' + extra + '</div>';
const pick = (key, options, now) => '<div class="seg" role="group">' + options.map(([v, n]) => '<button data-pick="' + key + '" data-v="' + v +
    '" aria-pressed="' + (String(now) === String(v)) + '">' + n + '</button>').join('') + '</div>';
// Only the installed app can act on these links. It checks every one again.
const act = (path, label, cls = 'btn', extra = '') => native ? '<a class="' + cls + '" role="button" href="strap://' + path + '"' + extra + '>' + label + '</a>' : '';
const more = (go, label) => '<button class="srow go" data-go="' + go + '"><b>' + label + '</b>' + icon('go') + '</button>';
const footer = '<footer>For personal wellness, not medical use.</footer>';

/* ---------- drawing ---------- */
const plots = new Map();
let plotId = 0;
const chart = (key, draw) => {
    // The key describes the data, so an unchanged chart is never redrawn.
    let hash = 5381;
    for (const c of JSON.stringify(key)) hash = (hash * 33 ^ c.charCodeAt(0)) >>> 0;
    const id = hash.toString(36) + '-' + (key?.[0] || '');
    plots.set(id, draw);
    return '<div class="chart" data-n="' + esc(id) + '"></div>';
};
const lin = (a, b, c, d) => v => c + (v - a) / ((b - a) || 1) * (d - c);
const path = (points, x, y) => {
    let s = '', on = false;
    for (const [t, v] of points) {
        if (!valid(v)) { on = false; continue; }
        s += (on ? 'L' : 'M') + f(x(t)) + ' ' + f(y(v));
        on = true;
    }
    return s;
};
const stroke = (points, colour, width = 2) => (x, y) => '<path d="' + path(points, x, y) + '" fill="none" stroke="var(--' + colour +
    ')" stroke-width="' + width + '" stroke-linejoin="round" stroke-linecap="round"/>';
// A reading with a gap on both sides draws no line, so mark it.
const lonely = P => P.filter((p, i) => valid(p[1]) && !valid(P[i-1]?.[1]) && !valid(P[i+1]?.[1]));
const plot = o => chart([o.label, o.P, o.x, o.y, o.extra, o.h], w => {
    const h = o.h || 130, g = o.gut || 34, B = h - 20, x = lin(o.x[0], o.x[1], 2, w - g), y = lin(o.y[0], o.y[1], B - 2, 5);
    x.end = w - g + 4;
    let s = o.under ? o.under(x, y, B) : '';
    for (const v of o.yt || []) s += '<line x1="0" x2="' + x.end + '" y1="' + f(y(v)) + '" y2="' + f(y(v)) + '" stroke="var(--line)"/><text x="' + w +
        '" y="' + f(y(v) + 4) + '" text-anchor="end">' + (o.fmt ? o.fmt(v) : v) + '</text>';
    for (const [t, label, anchor] of o.xt || []) s += '<text x="' + f(!anchor && x(t) < 18 ? 0 : x(t)) + '" y="' + (h - 4) + '" text-anchor="' + (anchor || (x(t) < 18 ? 'start' : 'middle')) + '">' + label + '</text>';
    s += stroke(o.P, o.c)(x, y) + (o.over ? o.over(x, y, B) : '');
    s += lonely(o.P).map(p => '<circle cx="' + f(x(p[0])) + '" cy="' + f(y(p[1])) + '" r="2.5" fill="var(--' + o.c + ')"/>').join('');
    const last = o.P.filter(p => valid(p[1])).pop();
    if (last && o.end !== false) s += '<circle cx="' + f(x(last[0])) + '" cy="' + f(y(last[1])) + '" r="4.5" fill="var(--' + o.c + ')"/>';
    return {svg:'<svg viewBox="0 0 ' + w + ' ' + h + '" height="' + h + '" role="img" tabindex="0" aria-label="' + esc(o.label) + '">' + s +
        '<line class="cross" y1="0" y2="' + B + '"/><circle class="pt" r="4.5"/></svg>',
        xs:o.P.map(p => x(p[0])), ys:o.P.map(p => valid(p[1]) ? y(p[1]) : null), say:o.say};
});
const bars = o => chart([o.label, o.V, o.xt, o.band, o.h], w => {
    const h = o.h || 110, g = o.gut || 0, B = h - 20, W = w - g, step = W / o.V.length, bw = Math.min(22, Math.max(2, step - (step > 8 ? 4 : 1.5)));
    const y = lin(0, o.max || 1, B, 4), mid = i => step * (i + .5);
    let s = '';
    if (o.band) s += '<rect x="0" y="' + f(y(o.band[1])) + '" width="' + W + '" height="' + f(y(o.band[0]) - y(o.band[1])) + '" fill="var(--band)" rx="3"/>' +
        o.band.map(v => '<text x="' + w + '" y="' + f(y(v) + 4) + '" text-anchor="end">' + Math.round(v) + '</text>').join('');
    o.V.forEach((v, i) => {
        const X = mid(i) - bw / 2;
        if (!valid(v)) { s += '<rect x="' + f(X) + '" y="' + (B - 2) + '" width="' + f(bw) + '" height="2" fill="var(--track)"/>'; return; }
        const t = Math.min(y(v), B - 1), r = Math.min(4, bw / 2, (B - t) / 2);
        s += '<path data-i="' + i + '" d="M' + f(X) + ' ' + B + 'V' + f(t + r) + 'q0 ' + -r + ' ' + r + ' ' + -r + 'H' + f(X + bw - r) + 'q' + r + ' 0 ' + r + ' ' + r +
            'V' + B + 'Z" fill="var(--' + o.c + ')"' + (o.now && i < o.V.length - 1 ? ' fill-opacity=".55"' : '') + '/>';
    });
    for (const [i, label, anchor] of o.xt) s += '<text x="' + f(anchor === 'start' ? 0 : anchor === 'end' ? W : mid(i)) + '" y="' + (h - 4) +
        '" text-anchor="' + (anchor || 'middle') + '">' + label + '</text>';
    return {svg:'<svg viewBox="0 0 ' + w + ' ' + h + '" height="' + h + '" role="img" tabindex="0" aria-label="' + esc(o.label) + '">' + s + '</svg>',
        xs:o.V.map((_, i) => mid(i)), say:o.say};
});
const trace = points => {
    const V = (points || []).map((v, i) => [i, v]), A = good(points || []);
    if (A.length < 2) return '';
    const x = lin(0, V.length - 1, 1, 69), y = lin(Math.min(...A), Math.max(...A), 25, 2);
    return '<svg width="70" height="27" viewBox="0 0 70 27" aria-hidden="true"><path d="' + path(V, x, y) + '" fill="none" stroke="var(--cardio)" stroke-width="1.8" stroke-linejoin="round"/></svg>';
};
const ring = (v, colour) => {
    const L = 2 * Math.PI * 50 * .75;
    return '<svg viewBox="0 0 118 118" width="100%" aria-hidden="true"><g fill="none" stroke-width="9" stroke-linecap="round" transform="rotate(135 59 59)"><circle cx="59" cy="59" r="50" stroke="var(--track)" stroke-dasharray="' +
        f(L) + ' 999"/>' + (v > 0 ? '<circle cx="59" cy="59" r="50" stroke="var(--' + colour + ')" stroke-dasharray="' + f(L * Math.min(100, v) / 100) + ' 999"/>' : '') + '</g></svg>';
};
const zoneBands = (x, y, B) => limits().map((t, i) => {
    const a = Math.max(0, y(limits()[i+1] ?? 240)), b = Math.min(B, y(t));
    return b > a ? '<rect x="0" y="' + f(a) + '" width="' + f(x.end) + '" height="' + f(b - a) + '" fill="var(--z' + (i + 1) + ')" fill-opacity=".13"/>' : '';
}).join('');
const zones = (z, all = false) => {
    const max = Math.max(1, ...(all ? z : z.slice(1)));
    return z.map((n, i) => i || all ? '<div class="zr"><b>' + (i ? 'Zone ' + i : 'Below') + '</b><span>' + (i ? limits()[i-1] + (i < 5 ? '–' + (limits()[i] - 1) : '+') :
        'under ' + limits()[0]) + '</span><i style="width:' + f(n / max * 100) + '%;background:var(--z' + i + ')"></i><b>' + minutes(n) + '</b></div>' : '').reverse().join('');
};

/* ---------- days ---------- */
const METRICS = {
    recovery:{n:'Recovery', u:'/ 100', c:'recovery', d:0, about:'Compares last night’s HRV, resting pulse and breathing, and all your sleep that day, with your own previous 21 nights. Naps add to the sleep part. Exercise lowers it for the rest of the day, as an estimate. It needs three qualifying nights.'},
    hrv:{n:'HRV', u:'ms', c:'hrv', d:0, about:'Variation between beats while you rest, as filtered RMSSD, from the five-minute windows of your main sleep with at least 60 good beat pairs.'},
    rhr:{n:'Resting pulse', u:'bpm', c:'rhr', d:1, about:'Your settled overnight pulse during the main sleep.'},
    resp:{n:'Breathing', u:'/ min', c:'resp', d:1, about:'Estimated from the rhythm in your beat intervals during rest. The strap does not measure breath directly.'},
    rest:{n:'Sleep', u:'', c:'rest', d:0, about:'Night and naps together, estimated from movement and pulse in five-minute steps. Lying awake and very still can look like sleep. Correct the times on the Sleep screen when they are wrong.'},
    cardio:{n:'Cardio load', u:'/ 100', c:'cardio', d:0, bar:1, about:'Time in each pulse zone, with higher zones counting more. Strength work is under-counted, because pulse rises less.'}
};
const NIGHTLY = ['recovery','hrv','rhr','resp'];
const show = (k, v) => !valid(v) ? '—' : k === 'rest' ? span(v) : v.toFixed(METRICS[k].d);
const unit = k => METRICS[k].u ? ' <small>' + METRICS[k].u + '</small>' : '';
let dayCache, dayKey;
function days() {
    const key = [overview, data, wellness, today()];
    if (dayKey && key.every((v, i) => v === dayKey[i])) return dayCache;
    dayKey = key;
    const map = new Map(), end = key[3];
    const put = (date, row) => { if (date <= end && Date.parse(date) > Date.parse(end) - 90 * 86400000) map.set(date, {...map.get(date), ...row, date}); };
    const mac = data?.coach && recent(data.now, 8 * 86400) ? data.coach.longDays || data.coach.days || [] : [];
    for (const d of mac) if (d?.date) put(d.date, {recovery:d.recovery, hrv:d.hrv, rhr:d.rhr, resp:d.resp, cardio:d.cardio, night:'Mac report', day:'Mac report'});
    for (const d of wellness?.priorDays || []) {
        const nightly = valid(d.start) && valid(d.end) && valid(d.restMin);
        put(d.date, {...(nightly ? {...Object.fromEntries(NIGHTLY.map(k => [k, d[k]])), night:'This phone'} : {}),
            ...(valid(d.cardio) ? {cardio:d.cardio, day:'This phone'} : {}), rest:restTotal(d), observed:d.observedMin,
            from:nightly && !d.provisional ? d.start : null, to:nightly && !d.provisional ? d.end : null});
    }
    // These rows already follow the rule for mixing phone and Mac nights.
    for (const d of overview?.trends || []) {
        const macs = d.macKeys || [], row = {...d, rest:d.restMin, observed:d.observedMin};
        const nightly = NIGHTLY.some(k => valid(d[k])) || valid(d.start);
        put(d.date, {...(nightly ? {...Object.fromEntries(NIGHTLY.map(k => [k, row[k]])), night:NIGHTLY.some(k => macs.includes(k)) ? 'Mac report' : 'This phone'} : {}),
            ...(valid(d.cardio) ? {cardio:d.cardio, day:macs.includes('cardio') ? 'Mac report' : 'This phone'} : {}),
            rest:row.rest, observed:row.observed, hrvWindows:d.hrvWindows, respWindows:d.respWindows,
            from:valid(d.start) && !d.provisional ? d.start : null, to:valid(d.end) && !d.provisional ? d.end : null});
    }
    dayCache = [];
    if (map.size) for (let date = [...map.keys()].sort()[0]; date <= end; date = shiftDate(date, 1)) dayCache.push(map.get(date) || {date});
    if (!dayCache.length || dayCache.at(-1).date !== end) dayCache.push({date:end});
    return dayCache;
}
const column = k => days().map(d => valid(d[k]) ? d[k] : null);
const latest = k => days().at(-1)[k];
const usual = k => {
    const prior = good(days().slice(-31, -1).map(d => d[k]));
    return prior.length >= 7 ? [quantile(prior, .2), quantile(prior, .8)] : null;
};
// The same three weeks that recovery compares with.
const typical = k => { const a = good(days().slice(-22, -1).map(d => d[k])); return a.length >= 3 ? middle(a) : null; };
const verdict = k => {
    const v = latest(k), band = usual(k);
    if (!valid(v)) return k === 'cardio' ? 'No reading today' : 'No reading last night';
    return !band ? 'Range needs 7 days' : v < band[0] ? 'Below your range' : v > band[1] ? 'Above your range' : 'In your range';
};
const change = k => {
    const v = latest(k), base = typical(k);
    return valid(v) && valid(base) ? sign(v - base, k === 'rest' ? 0 : METRICS[k].d) + (k === 'rest' ? ' min' : '') : '';
};
const spark = (k, n = 14, cls = 'sp') => {
    const V = column(k).slice(-n), A = sorted(V), band = usual(k), m = METRICS[k];
    if (!A.length) return '<svg class="' + cls + '" viewBox="0 0 140 34" aria-hidden="true"></svg>';
    const lo = Math.min(A[0], band?.[0] ?? A[0]), hi = Math.max(A.at(-1), band?.[1] ?? A.at(-1)), x = lin(0, Math.max(1, V.length - 1), 2, 136), y = hi === lo ? () => 17 : lin(lo, hi, 31, 3);
    const up = lin(0, hi || 1, 33, 3);
    return '<svg class="' + cls + '" viewBox="0 0 140 34" preserveAspectRatio="none" aria-hidden="true">' +
        (band && !m.bar ? '<rect x="0" width="140" y="' + f(y(band[1])) + '" height="' + f(Math.max(1, y(band[0]) - y(band[1]))) + '" fill="var(--band)"/>' : '') +
        (m.bar ? V.map((v, i) => valid(v) ? '<rect x="' + f(i * 140 / V.length + 1) + '" width="' + f(Math.max(1, 140 / V.length - 2.5)) + '" y="' + f(up(v)) + '" height="' + f(33 - up(v)) + '" fill="var(--' + m.c + ')"/>' : '').join('') :
            '<path d="' + path(V.map((v, i) => [i, v]), x, y) + '" fill="none" stroke="var(--' + m.c + ')" stroke-width="2" vector-effect="non-scaling-stroke" stroke-linejoin="round" stroke-linecap="round"/>' +
            lonely(V.map((v, i) => [i, v])).map(p => '<path d="M' + f(x(p[0])) + ' ' + f(y(p[1])) + 'h.01" stroke="var(--' + m.c + ')" stroke-width="5" vector-effect="non-scaling-stroke" stroke-linecap="round"/>').join('')) + '</svg>';
};
function metricChart(k, n) {
    const m = METRICS[k], L = days().slice(-n), V = L.map(d => valid(d[k]) ? d[k] : null), A = sorted(V), band = usual(k), z = L.length - 1;
    if (!A.length) return '<p><small>No values in this period yet.</small></p>';
    const xt = z < 2 ? [[z, 'Today', 'end']] : [[0, short(L[0].date), 'start'], [z >> 1, short(L[z >> 1].date)], [z, 'Today', 'end']];
    const say = i => [show(k, V[i]) + (m.u && valid(V[i]) ? ' ' + m.u : ''), weekday(L[i].date) + ' ' + short(L[i].date) + (valid(V[i]) ? ', ' + (k === 'cardio' ? L[i].day : k === 'rest' ? 'This phone' : L[i].night || '') : '')];
    if (m.bar) return bars({h:150, gut:30, V, max:Math.max(...A, band?.[1] ?? 0) * 1.05, c:m.c, band, xt, say, label:m.n});
    const lo = Math.min(A[0], band?.[0] ?? A[0]), hi = Math.max(A.at(-1), band?.[1] ?? A.at(-1)), pad = ((hi - lo) || 2) * .12;
    return plot({h:150, gut:k === 'rest' ? 52 : 36, label:m.n, x:[0, Math.max(1, z)], y:[lo - pad, hi + pad], P:V.map((v, i) => [i, v]), c:m.c, extra:band,
        yt:band && band[1] > band[0] ? band : [A[0]], fmt:v => show(k, v), xt, say,
        under:(x, y) => band ? '<rect x="0" width="' + f(x(Math.max(1, z))) + '" y="' + f(y(band[1])) + '" height="' + f(y(band[0]) - y(band[1])) + '" fill="var(--band)" rx="3"/>' : ''});
}
const ranges = () => { const n = days().length; return [[7, '7 days'], [14, '14 days'], ...(n > 14 ? [[30, '30 days']] : []), ...(n > 30 ? [[90, '90 days']] : [])]; };

/* ---------- facts shared by several screens ---------- */
const goal = () => { const g = data?.coach?.today?.sleep?.goal; return valid(g) && g > 0 && recent(data.now, 8 * 86400) ? g : 480; };
const macLive = () => window.strapMacCurrent() || (recent(localData?.lastPulse?.t, 60) && localData.lastPulse.source === 'mac');
const mine = () => (overview?.w?.days || []).at(-1);
// The score adds these exact points to a starting value of 50.
function drivers() {
    const x = mine()?.recoveryInputs;
    if (overview?.useMac || !valid(mine()?.recovery) || !Array.isArray(x) || x.length !== 8 || !x.every(valid)) return [];
    return [['hrv', 14 / 3 * x[0], x[4]], ['rhr', -14 / 3 * x[1], x[5]], ['resp', -14 / 3 * x[2], x[6]], ['rest', 5 * x[3], x[7]]].map(([k, points, delta]) => ({k, points, delta}));
}
/* ---------- sleep ---------- */
const sleepDay = date => [...(wellness?.days || []), ...(wellness?.priorDays || [])].find(d => d.date === date);
function sleepsOf(d) {
    return d ? restPeriods(d).map(p => {
        const main = p === d, hour = +hm(p.start).slice(0, 2);
        return {start:p.start, end:p.end, min:p.restMin, main, marked:p.marked === true, open:main && d.provisional === true,
            name:main ? hour >= 6 && hour < 18 ? 'Main sleep' : 'Night' : p.kind === 'nap' ? 'Nap' : 'Sleep',
            wakes:main && Array.isArray(d.wakes) ? d.wakes.filter(w => Array.isArray(w) && w.every(valid) && w[1] > w[0]) : []};
    }) : [];
}
const sleepDates = () => days().slice(-14).filter(d => (valid(d.from) && valid(d.to)) || sleepsOf(sleepDay(d.date)).length).map(d => d.date);
const napCount = n => n + (n === 1 ? ' nap' : ' naps');
// Minutes from midnight. The evening before counts down to zero.
const clockMinutes = t => { const x = (t - midnight(t)) / 60; return x > 1080 ? x - 1440 : x; };
const clockText = m => { m = ((Math.round(m / 5) * 5 % 1440) + 1440) % 1440; return String(m / 60 | 0).padStart(2, '0') + ':' + String(m % 60).padStart(2, '0'); };
function usualTime(key, date) {
    const others = days().slice(-22).filter(d => d.date !== date && valid(d[key])).map(d => clockMinutes(d[key]));
    return others.length < 5 ? '' : 'usually ' + clockText(middle(others));
}
const signature = d => JSON.stringify([d?.start, d?.end, d?.restMin, d?.episodes]);
const updating = date => !!ui.saved && ui.saved.date === date && recent(ui.saved.t, 45) && ui.saved.sig === signature(sleepDay(date));
// A short still spell that might have been a nap. The owner decides.
function napAsk(date) {
    const u = native && (sleepDay(date)?.unsure || []).find(p => valid(p?.start) && valid(p.end) && p.end > p.start && !recent(ui.answered[p.start], 60));
    if (!u) return '';
    const link = (kind, label, cls) => act('sleep/save/' + kind + u.start + '-' + u.end, label, cls, ' data-answer="' + u.start + '"');
    return card('<h2>Did you nap at ' + hm(u.start) + '?</h2><p style="margin:3px 0 0"><small>You were still from ' + hm(u.start) + ' to ' + hm(u.end) + '. It is not counted yet.</small></p><div class="pair">' +
        link('s', 'Yes, count it', 'btn') + link('w', 'No', 'btn q') + '</div>');
}
const key = (colour, label, o = 1) => '<span class="key"><i style="background:var(--' + colour + ');opacity:' + o + '"></i>' + label + '</span>';
const plain = (ic, a, b, c, d, colour) => '<div class="row"><span class="ico"' + (colour ? ' style="color:var(--' + colour + ')"' : '') + '>' + icon(ic) + '</span><span><b>' + a + '</b><small>' + b + '</small></span><span class="r"><b>' + c + '</b><small>' + d + '</small></span></div>';

/* A draft of the owner's corrections. a and b are the times shown before,
   c and d the ones chosen now. */
function draft(date) {
    const d = sleepDay(date), sig = signature(d), D = ui.draft?.date === date ? ui.draft : null;
    if (D?.sig === sig) return D;
    const list = sleepsOf(d).map(p => ({...p, a:p.start, b:p.end, c:p.start, d:p.end}));
    if (!D || !corrections().length)
        return ui.draft = {date, sig, open:-1, from:midnight(d?.end || d?.episodes?.[0]?.end || secs()), list};
    // New readings arrived while editing. Keep what the owner chose and take
    // the app's new times for everything else.
    const open = D.list[D.open];
    D.list = D.list.filter(p => {
        if (p.added) return true;
        const i = list.findIndex(q => q.start < p.b && p.a < q.end);
        if (i < 0) {
            // Nothing of it is left in the app, so the whole time is the owner's.
            p.added = !p.gone && (p.c !== p.a || p.d !== p.b);
            return p.gone || p.added;
        }
        const [q] = list.splice(i, 1);
        Object.assign(p, q, {c:p.c === p.a ? q.a : p.c, d:p.d === p.b ? q.b : p.d});
        return true;
    });
    const own = D.list.filter(p => !p.gone && (p.added || p.c !== p.a || p.d !== p.b));
    D.list.push(...list.filter(q => !own.some(p => p.c < q.d && q.c < p.d)));
    D.open = D.list.indexOf(open);
    D.sig = sig;
    return D;
}
// All awake spans come first, because the last of two corrections wins and a
// sleep may now cover the old place of another.
function corrections() {
    const awake = [], asleep = [], put = (kind, a, b) => { if (b > a) (kind === 'w' ? awake : asleep).push(kind + a + '-' + b); };
    for (const p of ui.draft?.list || []) {
        if (p.added) { if (!p.gone) put('s', p.c, p.d); continue; }
        if (p.gone) { put('w', p.a, p.b); continue; }
        if (p.c === p.a && p.d === p.b) continue;
        if (!p.main || p.d <= p.a || p.c >= p.b) { put('w', p.a, p.b); put('s', p.c, p.d); continue; }
        put('w', p.a, p.c); put('w', p.d, p.b);
        // Fix the new end itself, so that the sleep starts or stops exactly there.
        if (p.c !== p.a) put('s', p.c, Math.max(p.a, p.c + 300));
        if (p.d !== p.b) put('s', Math.min(p.b, p.d - 300), p.d);
    }
    return [...awake, ...asleep];
}
const fits = (q, list) => q.d - q.c >= 600 && q.d - q.c <= 50400 && q.d <= secs() && q.d >= ui.draft.from && q.d < ui.draft.from + 90000 &&
    !list.some(p => p !== q && !p.gone && p.c < q.d && q.c < p.d);
function moveTime(i, side, by) {
    const list = ui.draft.list, p = list[i], step = Math.sign(by) * 300;
    for (let n = 0; n < Math.abs(by) / 300; n++) { p[side] += step; if (!fits(p, list)) { p[side] -= step; break; } }
}
function addNap() {
    const D = ui.draft, now = Math.floor(secs() / 300) * 300, hint = (sleepDay(D.date)?.unsure || [])[0];
    const tries = [...(hint ? [[hint.start, hint.end]] : []), ...Array.from({length:48}, (_, i) => { const c = Math.min(D.from + 50400, now - 1800) + (i >> 1) * (i & 1 ? 1800 : -1800); return [c, c + 1800]; })];
    for (const [c, d] of tries) {
        const p = {name:'Nap', added:true, a:c, b:d, c, d, min:0};
        if (fits(p, D.list)) { D.list.push(p); D.open = D.list.length - 1; return; }
    }
}
// The day whose sleep a saved correction touches, else the day it ended.
function markDay(m) {
    const near = [...(wellness?.days || []), ...(wellness?.priorDays || [])].find(d => sleepsOf(d).some(p => m[0] <= p.end && m[1] >= p.start));
    return near?.date || zoned().date.format(m[1] * 1000);
}
const marksOn = date => (Array.isArray(wellness?.sleepMarks) ? wellness.sleepMarks : []).filter(m => valid(m?.[0]) && valid(m[1]) && markDay(m) === date);

const fresh = (name, seconds) => views[name] && recent(views[name].asOf, seconds) ? views[name] : null;
const daily = () => fresh('day', 86400);
const workouts = () => (views.workouts?.items || []).filter(s => s.state === 'done');
const suggested = () => (views.workouts?.items || []).filter(s => s.state === 'suggested');
// Age never closes a workout. Only the app's next snapshot can say it ended.
const openWorkout = () => localData?.workout || null;
function rests() {
    const all = [...(overview?.w?.priorDays || []), ...(overview?.w?.days || [])];
    return all.flatMap(d => restPeriods(d).map(p => ({...p, main:p === d})));
}
// The phone retries a failed batch within a minute, so its status line alone is
// no alarm. It names a cause here only once history has stayed stopped.
const historyHeld = () => directEnabled && ({check:'Saved readings keep failing their check. They stay on the strap and the phone keeps trying.',
    position:'The phone cannot find its place in the strap\'s history. Open the app on your home Wi-Fi so your Mac can help it continue.',
    mac:'The software on your Mac is too old to continue. Update it. The readings stay on the strap.'})[storage?.historyStopped] || '';
function alerts() {
    const out = [], held = historyHeld();
    const add = (title, text, link) => out.push(card('<div><b>' + title + '</b><small>' + text + '</small></div>' + (link || ''), 'alert'));
    if (native && !directEnabled && !macLive()) {
        const last = lastReading();
        const reason = el('recorderStatus').textContent;
        add('Recording is off', (last ? 'Last pulse saved ' + (recent(last.t, 86400) ? hm(last.t) : dayName(last.t)) + '. ' : '') +
            (/paused|unavailable|Bluetooth/i.test(reason) ? esc(reason) + '. ' : '') + 'Nothing new is saved on this phone.', act('record', 'Record'));
    }
    if (held) add('Strap history stopped', held, '<button class="btn" data-go="storage">Details</button>');
    if (directEnabled && charge && recent(charge.ms / 1000, 180) && charge.value <= 25)
        add('Strap charge is low', 'Motion, optical and history capture start above 25%. Pulse can continue.');
    if (localData?.warning) add('Phone storage', esc(localData.warning), '<button class="btn" data-go="storage">Details</button>');
    return out;
}
const workoutRow = s => '<button class="row" data-go="session:' + s.id + '"><span class="ico">' + icon(s.type) + '</span><span><b>' + esc(s.type) + '</b><small>' +
    hm(s.start) + ' to ' + hm(s.end) + (valid(s.avg) ? ', ' + Math.round(s.avg) + ' avg' : '') + (valid(pace(s.motion)) ? ', ' + pace(s.motion) + ' steps/min' : '') + '</small></span><span class="r"><b>' + minutes(s.activeSec) + '</b>' + trace(s.trace) + '</span></button>';
const KINDS = {r:['run','cardio'], w:['walk','resp'], d:['ride','pulse'], g:['strength-like','rest'], m:['machine-like','stress'], s:['still','dim'], o:['other movement','dim']};
const pace = m => m?.runPace && m.run >= m.walk ? m.runPace : m?.walkPace;
// Movement recorded for at least half of it. Otherwise no kind is claimed.
const sure = s => !!s.motion && s.motion.known >= (s.end - s.start) / 120;
// Why the phone asks. It never claims more than the wrist showed.
function reason(s) {
    const m = s.motion, long = Math.round((s.end - s.start) / 60), steps = m ? m.walk + m.run : 0;
    if (!sure(s)) return 'Raised pulse. Detailed movement is missing, so the type is unknown.';
    return s.type === 'Run' ? 'Running steps for ' + m.run + ' of ' + long + ' minutes.' : s.type === 'Walk' ? 'Steps for ' + steps + ' of ' + long + ' minutes.' :
        s.type === 'Ride' ? 'Vibration like a road, no steps, raised pulse.' : s.type === 'Strength' ? 'Repeated arm movement and raised pulse.' : 'Raised pulse, ' + (steps ? 'steps for only ' + steps + ' of ' + long + ' minutes.' : 'no steps.');
}
function ask() {
    const s = suggested()[0], one = s && sure(s) ? {Run:'a run', Walk:'a walk', Ride:'a ride', Strength:'strength training'}[s.type] : null;
    return !s || !native ? '' : card('<div class="row" style="padding:0;min-height:0"><span class="ico">' + icon(s.type) + '</span><span><b>' + (one ? 'Looks like ' + one : 'What was this?') + '</b><small>' +
        dayName(s.start) + ', ' + hm(s.start) + ' to ' + hm(s.end) + '. ' + reason(s) + '</small></span></div>' + (one ? '<div class="pair">' + act('workout/' + s.id + '/keep', 'Yes, ' + one, 'btn') +
        act('workout/' + s.id + '/dismiss', 'Not exercise', 'btn q') + '</div>' : '') + '<div class="types" style="margin-top:12px;grid-template-columns:repeat(' + (one ? 4 : 5) + ',1fr)">' +
        TYPES.filter(t => !one || t !== s.type).map(t => act('workout/' + s.id + '/type/' + t, icon(t) + t, '')).join('') + '</div>' + (one ? '' : act('workout/' + s.id + '/dismiss', 'Not exercise', 'btn q wide')));
}
/* Exercise since waking lowers the morning score for the rest of the day. A
   workout as heavy as the usual whole day takes 5 points, all of them at most
   15. The next night's pulse and HRV then show the real effect. */
const heavy = load => -Math.log(1 - Math.min(load, 99.9) / 100);
function strain(score) {
    const night = sleepsOf(mine()).find(p => p.main), usualDay = middle(good(days().slice(-8, -1).map(d => d.cardio))), known = good(days().slice(-8, -1).map(d => d.cardio)).length;
    if (!valid(score) || known < 3 || !(usualDay > 0)) return [];
    let spent = 0;
    return workouts().filter(s => valid(s.load) && s.start >= Math.max(midnight(), night?.end || 0)).sort((a, b) => a.start - b.start).map(s => {
        spent = Math.min(15, spent + 5 * heavy(s.load) / heavy(usualDay));
        return {s, spent, score:Math.max(0, Math.round(score - spent))};
    });
}

/* ---------- charts over a day ---------- */
function pulseDay(h = 138) {
    const v = daily(), P = v.bins.map(b => [b[0], b[1]]), A = good(P.map(p => p[1])), x = [v.asOf - 86400, v.asOf];
    if (!A.length) return '<p><small>No pulse saved in the last 24 hours.</small></p>';
    const rest = rests().filter(p => p.end > x[0]), sport = workouts().filter(s => s.end > x[0]);
    const block = (p, colour, o) => (sx, sy, B) => '<rect x="' + f(sx(Math.max(x[0], p.start))) + '" width="' + f(Math.max(2, sx(Math.min(x[1], p.end)) - sx(Math.max(x[0], p.start)))) + '" height="' + B + '" rx="4" fill="var(--' + colour + ')" fill-opacity="' + o + '"/>';
    const shade = [...rest.map(p => block(p, 'rest', .22)), ...sport.map(p => block(p, 'cardio', .3))];
    const lo = Math.min(...A), hi = Math.max(...A);
    return plot({h, label:'Pulse over 24 hours', x, y:[Math.min(45, lo - 4), Math.max(110, hi + 6)], P, c:'pulse', extra:[rest.length, sport.length], yt:[60, 100, 140, 180].filter(t => t < Math.max(110, hi + 6)), xt:ticks(...x, 6),
        under:(...a) => shade.map(s => s(...a)).join(''),
        say:i => [valid(P[i][1]) ? Math.round(P[i][1]) + ' bpm' : 'No reading', hm(P[i][0]) + (rest.some(p => P[i][0] >= p.start && P[i][0] < p.end) ? ', asleep' : '') +
            (sport.find(p => P[i][0] + 300 > p.start && P[i][0] < p.end) ? ', ' + sport.find(p => P[i][0] + 300 > p.start && P[i][0] < p.end).type.toLowerCase() : '')]});
}
function loadDay() {
    const v = daily(), from = midnight(v.asOf), P = v.bins.filter(b => b[0] >= from && valid(b[3])).map(b => [b[0] + 300, b[3]]);
    if (!P.length) return '';
    const U = (v.usualLoad || []).map(([s, n]) => [from + s, n]), top = Math.max(10, ...P.map(p => p[1]), ...U.map(p => p[1])) * 1.1, step = top > 60 ? 25 : top > 25 ? 10 : 5;
    const at = t => U.filter(u => u[0] <= t).pop()?.[1];
    return read('Today ' + f(P.at(-1)[1]), U.length ? 'grey = your usual day' : 'usual day needs 3 recorded days') + plot({h:112, gut:24, label:'Cardio load through the day', x:[from, from + 86400], y:[0, top], P:[[from, 0], ...P], c:'cardio', extra:U.length,
        yt:[0, step, step * 2].filter(t => t < top), xt:[[from, '00:00', 'start'], [from + 43200, '12:00'], [from + 86400, '24:00', 'end']], under:(x, y) => stroke(U, 'dim', 1.5)(x, y),
        say:i => ['Load ' + f([[from, 0], ...P][i][1]), hm([[from, 0], ...P][i][0]) + (valid(at([[from, 0], ...P][i][0])) ? ', usual ' + f(at([[from, 0], ...P][i][0])) : '')]});
}
function stressDay(h) {
    const v = daily();
    if (!Array.isArray(v?.stress) || !v.stress.length) return '';
    const from = midnight(v.asOf), n = Math.max(12, Math.ceil((v.asOf - from) / 1800)), V = Array(n).fill(null);
    for (let i = 0; i < n; i++) V[i] = mean(v.stress.filter(([t]) => t >= from + i * 1800 && t < from + (i + 1) * 1800).map(s => s[1]));
    const xt = [0, 6, 12, 18].filter(k => k * 2 < n).map(k => [k * 2, String(k).padStart(2, '0') + ':00', k ? undefined : 'start']);
    return bars({h, V, max:3, c:'stress', xt, say:i => [valid(V[i]) ? f(V[i]) + ' of 3' : 'No quiet reading', hm(from + i * 1800)], label:'Quiet stress by half hour'});
}
const dayActivity = () => (daily()?.hours || []).map(r => ({date:r.date, active:r.active, sum:r.active.some(valid) ? r.active.reduce((a, b) => a + (b || 0), 0) : null}));
const stressNow = () => overview?.stress || null;
const drift = b => valid(b[2]) ? b[2] : null;

/* ---------- screens. Each returns its cards in order. ---------- */
const SCREENS = {
today() {
    const o = overview, D = drivers(), best = [...D].sort((a, b) => b.points - a.points), r = o?.recovery, score = o?.day && valid(o.day.recovery) ? o.day.recovery : null;
    const prior = good(days().slice(-8, -1).map(d => d.recovery)), under = prior.filter(v => v < score).length, name = k => k === 'hrv' ? 'HRV' : METRICS[k].n.toLowerCase();
    const v = daily(), usualNow = v?.usualLoad?.filter(u => u[0] <= v.asOf - midnight(v.asOf)).pop()?.[1], active = localData?.activeMin, done = workouts().filter(s => s.start >= midnight());
    const chip = '<button class="chip ' + (directEnabled || macLive() ? 'dot' : 'stop') + '" data-go="device">' + (directEnabled ? 'Recording' : macLive() ? 'Mac recording' : 'Not recording') + '</button>';
    const out = [bar('Today', dateText(today(), {weekday:'long', day:'numeric', month:'long'}), chip), ...alerts()];
    if (openWorkout()) out.push('<button class="card" data-go="live"><span class="head"><h2>' + esc(openWorkout().type) + ' in progress</h2><small>' + (openWorkout().state === 'paused' ? 'paused' : 'open') + '</small></span><span class="big mid">' + live('time') + '</span></button>');
    if (!o?.day && !localData?.lastPulse && !data) return [...out, card('<h2>Record on this phone</h2><p style="margin:5px 0 12px"><small>Choose Standard or Allow controls, then confirm only your own strap. You can record away from a Mac.</small></p>' + act('record', 'Record', 'btn wide')), card(more('report', 'Full report, every reading'), 'list'), footer];
    if (o?.day) {
        const night = o.duration, load = o.activity?.cardio, naps = o.useMac ? 0 : sleepsOf(mine()).filter(p => !p.main).length, steps = o.useMac ? [] : mine()?.recoverySteps || [], worked = strain(score), now = worked.length ? worked.at(-1).score : score;
        const text = valid(score) ? '<b>Recovery</b>' + (prior.length >= 3 ? 'Higher than ' + under + ' of your last ' + prior.length + ' days.' : 'Out of 100.') +
            (best.length ? '<small>' + (best[0].points > .5 ? METRICS[best[0].k].n + ' helped most. ' : '') + (best[3].points < -.5 ? 'Your ' + name(best[3].k) + ' held it back.' : '') + '</small>' : '') + (worked.length && now < score ? '<small>' + score + ' before exercise, ' + now + ' after.</small>' : steps.length > 1 ? '<small>Updated ' + hm(steps.at(-1)[0]) + ', after your nap.</small>' : '') :
            '<b>' + (valid(r.progress) ? 'Recovery starts soon' : 'Recovery pending') + '</b>' + esc(r.detail) + (r.reason ? '<small>' + esc(r.reason) + '</small>' : '');
        out.push('<button class="card hero" data-go="metric:recovery"><span class="score"><span class="g">' + ring(valid(score) ? now : valid(r.progress) ? r.progress * 100 / 3 : 0, 'pulse') +
            '<b class="' + (valid(score) ? '' : 'sub') + '">' + (valid(score) ? now : valid(r.progress) ? r.progress + ' of 3' : '—') + '</b></span><span class="p">' + text + '</span></span><span class="three sep">' +
            fact(o.useMac ? 'Mac sleep' : 'Sleep', valid(night) ? span(night) : '—', !valid(night) ? 'none found yet' : naps ? 'with ' + napCount(naps) : Math.round(night / goal() * 100) + '% of ' + span(goal())) +
            fact('Cardio load', valid(load) ? number(load) : '—', valid(usualNow) ? 'usual by now ' + Math.round(usualNow) : 'of 100') +
            fact('Active', valid(active) ? Math.round(active) + ' min' : '—', done.length ? done.length + (done.length === 1 ? ' workout' : ' workouts') : 'zone 1 and up') + '</span></button>');
    }
    if (v?.bins) {
        const A = good(v.bins.map(b => b[1])), from = v.asOf - 86400;
        const events = [...done.map(s => [s.start, workoutRow(s)]), ...(o?.w?.days || []).slice(-2).flatMap(sleepsOf).filter(p => p.end > Math.max(from, midnight() - 6 * 3600)).map(p => [p.end, '<button class="row" data-tab="sleep"><span class="ico" style="color:var(--rest)">' +
            icon(p.main ? 'sleep' : 'nap') + '</span><span><b>' + p.name + (p.open ? ', end not confirmed' : '') + '</b><small>' + hm(p.start) + ' to ' + hm(p.end) +
            '</small></span><span class="r"><b>' + span(p.min) + '</b><small>asleep</small></span></button>'])].sort((a, b) => b[0] - a[0]);
        out.push(card(head('Your day', A.length ? 'five-minute averages ' + Math.round(Math.min(...A)) + ' to ' + Math.round(Math.max(...A)) : '') + read('Pulse, 24 hours', 'violet = sleep, amber = exercise') + pulseDay() +
            (events.length ? '<div style="margin-top:8px">' + events.map(e => e[1]).join('') + '</div>' : '')));
    }
    out.push('<button class="card" data-go="pulse"><span class="head"><h2>' + live('pulseTitle') + '</h2><small>' + live('pulseState') + '</small></span><span style="display:flex;align-items:flex-end;gap:8px"><b class="big">' + live('bpm') +
        '</b><span class="unit">' + live('zone') + '</span></span><span class="three sep">' + fact('HRV, 5 min', live('hrv'), live('hrvNote')) + fact('Average, 5 min', live('mean'), live('meanNote')) + fact('Last beat gap', live('rr'), live('rrNote')) + '</span></button>');
    out.push(ask(), napAsk(today()));
    if (o?.day) out.push('<div class="lab"><h2>Last night against your usual</h2><small>' + (usual('hrv') ? 'shaded = your range' : '') + '</small></div>', '<div class="grid">' + ['hrv','rhr','resp','rest'].map(k => {
        const d = D.find(x => x.k === k), by = d ? sign(d.delta, k === 'rest' ? 0 : METRICS[k].d) + (k === 'rest' ? ' min' : '') : change(k), note = [by, d ? (Math.abs(d.points) < .5 ? 'no real change' : d.points > 0 ? 'raised recovery' : 'lowered recovery') : by ? 'against your usual' : verdict(k)].filter(Boolean).join(', ');
        return '<button class="card tile" data-go="metric:' + k + '"><span class="t">' + METRICS[k].n + '</span><b class="v">' + show(k, latest(k)) + (valid(latest(k)) ? unit(k) : '') + '</b>' + spark(k) + '<em>' + note + '</em></button>';
    }).join('') + '</div>');
    if (v?.bins && loadDay()) out.push('<button class="card" data-go="metric:cardio"><span class="head"><h2>Load through the day</h2><small>of 100</small></span>' + loadDay() + '</button>');
    const s = stressNow();
    out.push('<button class="card" data-go="stress"><span class="head"><h2>Quiet stress</h2><small>' + (s ? number(s.v) + ' of 3, ' + (s.saved ? 'last ' : '') + windowLabel(s.t) : 'pending') + '</small></span>' +
        (stressDay(84) || '<small>' + esc(overview?.w?.stressReason || 'Needs quiet five-minute windows with pulse, movement and HRV.') + '</small>') + '</button>');
    out.push(card(more('report', 'Full report, every reading'), 'list'), footer);
    return out;
},
exercise() {
    const L = dayActivity(), sums = L.map(d => d.sum), total = good(sums).reduce((a, b) => a + b, 0), list = workouts(), recentOnes = list.filter(s => s.start > secs() - 7 * 86400), open = openWorkout();
    const out = [bar('Exercise'), ...alerts().slice(0, 1)];
    if (open) out.push('<button class="card hero hot" data-go="live"><span class="head"><h2>' + esc(open.type) + '</h2><small>' + (open.state === 'paused' ? 'Paused' : 'In progress') + '</small></span><span class="big mid">' + live('time') + '</span></button>');
    else if (native) out.push(card('<h2 style="margin-bottom:10px">Start a workout</h2><div class="types">' + TYPES.map(t => act('workout/start/' + t, icon(t) + t, '', ' data-start="' + t + '"')).join('') + '</div>' +
        (directEnabled || macLive() ? '' : '<p style="margin-top:10px"><small>Recording is off, so a workout would have no pulse.</small></p>')));
    out.push(ask());
    if (L.length && good(sums).length) out.push(card(head('Last 7 days', 'zone 1 and up') + read(span(total) + ' active', 'minutes per day') + bars({h:112, V:sums, max:Math.max(1, ...good(sums)) * 1.08, c:'cardio', now:1,
        xt:L.map((d, i) => [i, i === L.length - 1 ? 'Today' : weekday(d.date)]), say:i => [valid(sums[i]) ? sums[i] + ' min' : 'No reading', weekday(L[i].date) + ' ' + short(L[i].date)], label:'Active minutes per day'}) +
        '<div class="three sep">' + fact('Workouts', recentOnes.length) + fact('Longest', recentOnes.length ? minutes(Math.max(...recentOnes.map(s => s.activeSec))) : '—') +
        fact('Highest', good(recentOnes.map(s => s.max)).length ? Math.max(...good(recentOnes.map(s => s.max))) + ' bpm' : '—') + '</div>'));
    const byType = TYPES.map((t, i) => [t, recentOnes.filter(s => s.type === t).reduce((a, s) => a + s.activeSec, 0), ['cardio','resp','pulse','rest','stress'][i]]).filter(x => x[1]);
    if (byType.length > 1) out.push(card(head('By type', 'last 7 days') + '<div class="stack" style="height:14px" role="img" aria-label="Exercise time by type">' + byType.map(x => '<i style="flex:' + x[1] + ';background:var(--' + x[2] + ')"></i>').join('') + '</div><div class="keys">' +
        byType.map(x => '<span><i style="display:inline-block;width:9px;height:9px;border-radius:3px;margin-right:6px;background:var(--' + x[2] + ')"></i>' + x[0] + ' <b>' + minutes(x[1]) + '</b></span>').join('') + '</div>'));
    if (list.length) {
        let day = '';
        out.push('<div class="lab"><h2>Workouts</h2><small>tap for details</small></div>', card(list.slice(0, ui.open.all ? 200 : 8).map(s => {
            const label = dayName(s.start), h = label !== day ? '<div style="padding:11px 0 1px' + (day ? ';border-top:1px solid var(--line)' : '') + '"><small>' + label + '</small></div>' : '';
            day = label;
            return h + workoutRow(s);
        }).join('') + (list.length > 8 && !ui.open.all ? '<button class="srow go" data-all><b>Show all ' + list.length + '</b>' + icon('go') + '</button>' : ''), 'list'));
    } else if (views.workouts) out.push(card('<h2>No workouts yet</h2><p><small>Start one above. Walks, runs and rides it recognises appear here for you to confirm.</small></p>'));
    const z = localData?.zones;
    if (Array.isArray(z) && z.length === 6 && z.every(valid) && z.some(n => n)) out.push(card(head('Time in each zone', 'today') + zones(z) + kv('Below zone 1', span(z[0] / 60))));
    if (L.length > 1 && total) {
        const by = Array.from({length:24}, (_, h) => L.reduce((a, d) => a + (d.active[h] || 0), 0)), peak = by.indexOf(Math.max(...by));
        out.push(card(head('When you move', 'last 7 days') + read('Most around ' + String(peak).padStart(2, '0') + ':00', 'stronger = more minutes') + '<div class="heat" role="img" aria-label="Active minutes by hour and day">' +
            L.map(d => '<span>' + weekday(d.date) + '</span>' + d.active.map((v, h) => '<i title="' + weekday(d.date) + ' ' + String(h).padStart(2, '0') + ':00, ' + (valid(v) ? v + ' min' : 'no reading') + '"' +
                (v ? ' style="background:color-mix(in srgb,var(--cardio) ' + Math.round(22 + Math.min(1, v / 45) * 78) + '%,var(--track))"' : '') + '></i>').join('')).join('') + '<span></span>' +
            [0, 6, 12, 18].map(h => '<span style="grid-column:span 6">' + String(h).padStart(2, '0') + ':00</span>').join('') + '</div>'));
    }
    out.push(card(more('fitness', 'Strength, zones and VO₂ from the Mac'), 'list'), footer);
    return out;
},
live() {
    const w = openWorkout();
    if (!w) return [sub('Workout'), card('<h2>Starting…</h2><p><small>If nothing appears, go back and try again.</small></p>')];
    const strength = w.type === 'Strength', on = w.state === 'live', A = good(w.trace || []), z = w.zones || [];
    const out = [sub(esc(w.type), 'Started ' + hm(w.start), '<span class="chip ' + (on && (directEnabled || macLive()) ? 'dot' : 'stop') + '">' + (!on ? 'Paused' : directEnabled ? 'Recording' : macLive() ? 'Mac recording' : 'Recording off') + '</span>'),
        '<section class="card hero hot" style="padding:20px 18px"><div style="display:flex;justify-content:space-between;align-items:flex-end"><div><small>Time</small><div class="big" style="font-size:46px;font-variant-numeric:tabular-nums">' + live('time') +
        '</div></div><div style="text-align:right"><small>Load added</small><div style="font-size:26px;font-weight:630;letter-spacing:-1px">' + live('load') + '</div></div></div><div style="display:flex;align-items:flex-end;gap:9px;margin:24px 0 16px"><b class="big" style="font-size:112px;letter-spacing:-6px;line-height:.8">' + live('bpm') +
        '</b><span>bpm</span></div><div style="font-size:19px;font-weight:640">' + live('zone') + '</div><div class="stack" style="height:14px;margin:12px 0 5px">' + [1,2,3,4,5].map(i => '<i data-zone="' + i + '" style="flex:1;opacity:.35;background:var(--z' + i + ')"></i>').join('') +
        '</div><div style="display:flex;font-size:12px;color:var(--dim)">' + limits().map(v => '<span style="flex:1">' + v + '</span>').join('') + '</div></section>'];
    if (strength) out.push(card(head('Set ' + ((w.sets || []).length + 1), live('repNote')) + '<div class="count"><button class="nav" data-reps="-1" aria-label="One rep less">−</button><div><b class="big">' + live('reps') + '</b> <span class="unit">reps</span></div><button class="nav" data-reps="1" aria-label="One rep more">+</button></div>' +
        act('workout/set/0', 'Finish set', 'btn q wide', ' data-set style="margin-top:14px"') + ((w.sets || []).length ? '<p style="margin-top:8px"><small>Done: ' + w.sets.map(s => s.reps).join(', ') + '</small></p>' : '')));
    if (A.length > 1) {
        const P = w.trace.map((v, i) => [w.start + (i + .5) / w.trace.length * (secs() - w.start), v]), lo = Math.min(...A), hi = Math.max(...A);
        out.push(card(read('Pulse so far', 'bands = zones') + plot({h:128, label:'Pulse during this workout', x:[P[0][0], P.at(-1)[0]], y:[Math.min(lo - 4, 92), Math.max(hi + 6, 130)], P, c:'pulse', yt:limits().filter(t => t < Math.max(hi + 6, 130)),
            xt:[[P[0][0], hm(w.start), 'start'], [P.at(-1)[0], 'now', 'end']], under:zoneBands, say:i => [valid(P[i][1]) ? Math.round(P[i][1]) + ' bpm' : 'No reading', hm(P[i][0])]})));
    }
    out.push(card('<div class="three">' + fact('Average', valid(w.avg) ? Math.round(w.avg) + ' bpm' : '—') + fact('Highest', valid(w.max) ? w.max + ' bpm' : '—') + fact('Zone 2 and up', minutes(z.slice(2).reduce((a, b) => a + b, 0))) + '</div>'));
    out.push('<div class="pair" style="margin:4px 12px 10px">' + (on ? act('workout/pause', 'Pause', 'btn c') : act('workout/resume', 'Resume', 'btn c')) + act('workout/finish', 'Finish', 'btn') + '</div>');
    out.push('<footer>Recording continues with the screen off.' + (strength ? ' Reps are counted from wrist rotation while this screen is open. Correct them before you finish a set.' : '') + '</footer>');
    return out;
},
session(id) {
    const got = views['workout:' + id], s = got?.item || (got ? null : workouts().find(x => String(x.id) === id));
    if (!s) return [sub('Workout'), card(got ? '<h2>Not kept</h2><p><small>This workout was removed or was shorter than a minute.</small></p>' : '<h2>Loading…</h2>')];
    const P = (s.series || []).filter(p => Array.isArray(p)), A = good(P.map(p => p[1])), z = s.zones || [], full = s.activeSec > 0 ? Math.min(100, Math.round(s.observedSec / s.activeSec * 100)) : 0;
    const like = workouts().filter(x => x.type === s.type && x.id !== s.id).slice(0, 10), before = like.filter(x => x.start < s.start), isToday = s.start >= midnight(), load = localData?.cardio, reps = (s.sets || []).reduce((a, b) => a + b.reps, 0);
    const out = [sub(esc(s.type), dayName(s.start) + ', ' + hm(s.start) + ' to ' + hm(s.end)), card('<div class="two">' + fact('Duration', minutes(s.activeSec), s.pausedSec >= 60 ? minutes(s.pausedSec) + ' paused' : '') +
        fact('Load on its own', valid(s.load) ? f(s.load) : '—', isToday && valid(load) ? 'today so far ' + number(load) : 'of 100') + fact('Average pulse', valid(s.avg) ? Math.round(s.avg) + ' bpm' : '—', valid(s.avg) ? (zoneOf(s.avg) ? 'zone ' + zoneOf(s.avg) : 'below zone 1') : 'no pulse recorded') +
        fact('Highest pulse', valid(s.max) ? s.max + ' bpm' : '—', valid(s.maxAt) ? 'at ' + hm(s.maxAt) : '') + (reps ? fact('Reps', reps, s.sets.length + (s.sets.length === 1 ? ' set: ' : ' sets: ') + s.sets.map(x => x.reps).join(', ')) : '') + '</div>', 'hero hot')];
    if (A.length > 1) {
        const lo = Math.min(...A), hi = Math.max(...A), top = Math.max(hi + 6, 130), x = [s.start, s.end];
        out.push(card(read('Pulse during the ' + (s.type === 'Other' ? 'workout' : s.type === 'Strength' ? 'session' : esc(s.type.toLowerCase())), 'bands = zones') + plot({h:172, label:'Pulse during the workout', x, y:[Math.min(lo - 4, 92), top], P, c:'pulse', end:false, yt:limits().filter(t => t < top), under:zoneBands,
            xt:[0, 1, 2, 3].map(j => [x[0] + j * (x[1] - x[0]) / 3, hm(x[0] + j * (x[1] - x[0]) / 3), j ? j > 2 ? 'end' : 'middle' : 'start']), say:i => [valid(P[i][1]) ? Math.round(P[i][1]) + ' bpm, ' + (zoneOf(P[i][1]) ? 'zone ' + zoneOf(P[i][1]) : 'below zone 1') : 'No reading', hm(P[i][0])]})));
    }
    const m = s.motion, runs = [];
    if (m?.kinds) {
        for (const c of m.kinds) if (runs.at(-1)?.[0] === c) runs.at(-1)[1]++; else runs.push([c, 1]);
        const seen = [...new Set(m.kinds)].filter(c => KINDS[c]), moved = [m.run && fact('Running', m.run + ' min', valid(m.runPace) ? m.runPace + ' steps/min' : ''), m.walk && fact('Walking', m.walk + ' min', valid(m.walkPace) ? m.walkPace + ' steps/min' : ''), m.steps && fact('Steps', m.steps.toLocaleString(), 'estimated')].filter(Boolean);
        out.push(card(head('Movement by minute', m.known + ' of ' + m.kinds.length + ' recorded') + '<div class="stack" style="height:16px;gap:1px" role="img" aria-label="Movement by minute">' + runs.map(([c, n]) => '<i title="' + (KINDS[c]?.[0] || 'not recorded') + ', ' + n + ' min" style="flex:' + n + ';min-width:0;background:var(--' + (KINDS[c]?.[1] || 'track') + ')' + (c === 's' ? ';opacity:.4' : '') + '"></i>').join('') +
            '</div><div class="ends" style="margin-top:5px"><small>' + hm(s.start) + '</small><small>' + hm(s.end) + '</small></div><div class="keys">' + seen.map(c => '<span><i style="display:inline-block;width:9px;height:9px;border-radius:3px;margin-right:6px;background:var(--' + KINDS[c][1] + ')' + (c === 's' ? ';opacity:.4' : '') + '"></i>' + KINDS[c][0] + '</span>').join('') + '</div>' +
            (moved.length ? '<div class="three sep">' + moved.join('') + '</div>' : '')));
    }
    if (z.some(n => n)) out.push(card('<h2 style="margin-bottom:6px">Time in each zone</h2>' + zones(z, true)));
    const d = s.drop;
    if (d && valid(d.at0)) {
        const D = (d.series || []).filter(p => valid(p[1])), V = D.map(p => p[1]), fell = k => valid(d[k]) ? sign(d[k] - d.at0) + ' bpm' : '—';
        out.push(card('<h2 style="margin-bottom:6px">How fast your pulse came down</h2>' + (V.length > 1 ? read(valid(d.after60) ? 'Changed ' + fell('after60') + ' in the first minute' : 'No reading at one minute') + plot({h:112, label:'Pulse after the workout', x:[0, 180], y:[Math.min(...V) - 4, Math.max(...V, d.at0) + 4], P:D, c:'pulse',
            yt:[Math.min(...V), Math.max(...V)], xt:[[0, 'Finish', 'start'], [60, '1 min'], [120, '2 min'], [180, '3 min', 'end']], say:i => [Math.round(V[i]) + ' bpm', D[i][0] + ' s after']}) : '') + '<div class="two sep">' + fact('After 1 minute', fell('after60')) + fact('After 2 minutes', fell('after120')) + '</div>'));
    }
    if (before.length) {
        const row = (n, a, b) => '<tr><td>' + n + '</td><td><b>' + a + '</b></td><td>' + b + '</td></tr>', at = k => mean(before.map(x => x[k]));
        const show1 = (v, g) => valid(v) ? g(v) : '—', bpm = v => Math.round(v) + ' bpm';
        out.push(card('<h2 style="margin-bottom:4px">Against your last ' + before.length + (s.type === 'Strength' ? ' strength' : s.type === 'Other' ? ' other' : ' ' + esc(s.type.toLowerCase())) + (before.length === 1 ? ' workout' : ' workouts') + '</h2><table><tr><th></th><th>This one</th><th>Average</th></tr>' +
            row('Duration', minutes(s.activeSec), show1(at('activeSec'), minutes)) + row('Average pulse', show1(s.avg, bpm), show1(at('avg'), bpm)) + row('Highest pulse', show1(s.max, bpm), show1(at('max'), bpm)) + row('Load', show1(s.load, f), show1(at('load'), f)) + '</table>'));
    }
    if (s.five?.length) out.push(card('<h2 style="margin-bottom:4px">Every 5 minutes</h2><table><tr><th>Minutes</th><th>Average</th><th>Highest</th></tr>' + s.five.map(r => '<tr><td>' + Math.round(r[0] / 60) + ' to ' + Math.round(r[1] / 60) + '</td><td>' +
        (valid(r[2]) ? Math.round(r[2]) : '—') + '</td><td>' + (valid(r[3]) ? r[3] : '—') + '</td></tr>').join('') + '</table>'));
    // The same shares as WorkoutFinder.
    const long = (s.end - s.start) / 60, looks = !sure(s) ? null : m.run >= 3 && m.run >= .3 * long && m.walk + m.run >= .6 * long ? 'Run' : m.walk + m.run >= .6 * long ? 'Walk' : m.ride >= .6 * long ? 'Ride' : null;
    if (native) out.push(card('<h2 style="margin-bottom:10px">Type</h2>' + (looks && looks !== s.type ? '<p style="margin-bottom:10px"><small>Your movement looks more like a ' + looks.toLowerCase() + '.</small></p>' : '') + '<div class="types">' + TYPES.map(t => act('workout/' + s.id + '/type/' + t, icon(t) + t, '', t === s.type ? ' aria-current="true"' : '')).join('') + '</div>' + kv('Pulse recorded', full + '% of the workout') + act('workout/' + s.id + '/delete', 'Delete workout', 'btn q wide warn')));
    out.push(footer);
    return out;
},
sleep() {
    const L = days().slice(-14), nights = L.filter(d => valid(d.from) && valid(d.to)), dates = sleepDates(), date = dates.includes(ui.date) ? ui.date : dates.at(-1), row = L.find(d => d.date === date), isToday = date === today();
    const out = [bar('Sleep', date ? dateText(date, {weekday:'long', day:'numeric', month:'long'}) : '', dates.length > 1 ? '<button class="nav" data-night="-1" aria-label="Earlier night"' + (dates.indexOf(date) > 0 ? '' : ' disabled') + '>' + icon('back') + '</button><button class="nav" data-night="1" aria-label="Later night"' + (dates.indexOf(date) < dates.length - 1 ? '' : ' disabled') + '>' + icon('go') + '</button>' : '')];
    const d = date && sleepDay(date), S = sleepsOf(d), main = S.find(p => p.main), naps = S.filter(p => !p.main), v = date && views['night:' + date], g = goal();
    const missing = native ? '<button class="btn q wide" style="margin-top:12px" data-go="edit:' + today() + '">Add my sleep times</button>' : '';
    if (!row || !S.length) out.push(card('<h2>No sleep found yet</h2><p style="margin-top:4px"><small>' + esc(overview?.recovery?.reason || 'Sleep appears here after recording overnight on this phone.') + '</small></p>' + missing, 'hero night'));
    else {
        const total = restTotal(d), B = v?.bins || [], k = ui.night, index = {bpm:1, hrv:3, resp:4}[k], colour = {bpm:'pulse', hrv:'hrv', resp:'resp'}[k], word = {bpm:' bpm', hrv:' ms', resp:' / min'}[k], P = B.map(b => [b[0], valid(b[index]) ? b[index] : null]), A = good(P.map(p => p[1]));
        const during = t => S.some(p => t >= p.start && t < p.end && !p.wakes.some(w => t >= w[0] && t < w[1])), inside = B.filter(b => during(b[0])), seen = inside.filter(b => valid(b[1])).length;
        const x = B.length ? [B[0][0], B.at(-1)[0] + 300] : [Math.min(...S.map(p => p.start)) - 1800, Math.max(...S.map(p => p.end)) + 1800];
        let calmest = [0, 0, 0], start = null, last = null;
        for (const b of [...inside, [Infinity, null, 1]]) {
            if (start !== null && !(b[0] === last + 300 && valid(b[2]) && b[2] <= .12)) { if (last + 300 - start > calmest[0]) calmest = [last + 300 - start, start, last + 300]; start = null; }
            if (valid(b[2]) && b[2] <= .12) { start ??= b[0]; last = b[0]; }
        }
        let plotted = '<p style="padding:18px 0"><small>' + (v ? 'No readings of this kind for this night.' : 'Loading the night…') + '</small></p>';
        if (A.length) {
            const lo = Math.min(...A), hi = Math.max(...A), pad = Math.max(k === 'resp' ? .5 : 3, (hi - lo) * .12), num = x => k === 'resp' ? x.toFixed(1) : Math.round(x);
            const slept = P.filter(p => valid(p[1]) && during(p[0])), best = slept.reduce((a, p) => !a || (k === 'hrv' ? p[1] > a[1] : p[1] < a[1]) ? p : a, null);
            plotted = read(best ? {bpm:'Lowest ', hrv:'Highest ', resp:'Slowest '}[k] + num(best[1]) + ' at ' + hm(best[0]) : '') + plot({h:172, label:{bpm:'Pulse during sleep', hrv:'HRV during sleep', resp:'Breathing during sleep'}[k], x, y:[lo - pad - (hi - lo + 2 * pad) * .42, hi + pad], P, c:colour, yt:hi > lo ? [lo, (lo + hi) / 2, hi] : [lo], fmt:num, end:false, xt:ticks(...x, x[1] - x[0] > 50400 ? 4 : 2),
                extra:[S, B.map(b => b[2])], under:(sx, sy, H) => S.map(p => '<rect x="' + f(sx(p.start)) + '" width="' + f(sx(p.end) - sx(p.start)) + '" height="' + H + '" rx="4" fill="var(--band)" fill-opacity=".55"/>').join('') + B.map(b => valid(drift(b)) ? '<rect x="' + f(sx(b[0] + 150) - .9) + '" width="1.8" y="' + f(H - Math.max(1.5, b[2] * 32)) + '" height="' + f(Math.max(1.5, b[2] * 32)) + '" fill="var(--dim)" fill-opacity=".7"/>' : '').join(''),
                over:k === 'bpm' ? null : (sx, sy) => P.filter(p => valid(p[1])).map(p => '<circle cx="' + f(sx(p[0])) + '" cy="' + f(sy(p[1])) + '" r="3" fill="var(--' + colour + ')"/>').join(''),
                say:i => [valid(P[i][1]) ? num(P[i][1]) + word : 'No reading', hm(P[i][0]) + (during(P[i][0]) ? ', asleep' : '') + (valid(B[i][2]) ? ', movement ' + Math.round(B[i][2] * 100) + '%' : '')]});
        }
        const awake = valid(d.awakeMin) ? d.awakeMin : null, wakes = main?.wakes.length || 0, lost = main && awake !== null ? (main.end - main.start) / 60 - main.min - awake : 0;
        out.push('<section class="card hero night"><div class="ends" style="align-items:flex-end"><b class="big">' + span(total) + '</b><small style="text-align:right">' + (updating(date) ? 'updating…' : naps.length ? 'asleep, with ' + napCount(naps.length) : 'asleep') + '<br>' + Math.round(total / g * 100) + '% of ' + span(g) + '</small></div><div style="margin:16px 0 14px">' +
            pick('night', [['bpm', 'Pulse'], ['hrv', 'HRV'], ['resp', 'Breathing']], k) + '</div>' + sleepBar(x, S, d.unsure) + plotted + '<div class="keys">' + key('rest', 'asleep') + key('cardio', 'awake') + key('dim', 'movement') + '</div>' +
            (main ? '<div class="three sep">' + fact('Fell asleep', hm(main.start), usualTime('from', date)) + fact('Woke up', main.open ? '—' : hm(main.end), main.open ? 'not confirmed yet' : usualTime('to', date)) +
                fact('Awake', awake === null ? '—' : span(awake), wakes ? wakes + (wakes === 1 ? ' time' : ' times') : awake === 0 ? 'no long wake-ups' : '') + '</div>' : '') + '</section>');
        out.push(napAsk(date));
        out.push(card('<div class="head" style="margin-bottom:2px;align-items:center"><h2>What was counted</h2>' + (native ? '<button class="link" data-go="edit:' + date + '">Correct times</button>' : '') + '</div>' +
            S.map(p => plain(p.main ? 'sleep' : 'nap', p.name, hm(p.start) + ' to ' + hm(p.end), span(p.min), p.marked ? 'your times' : p.open ? 'not confirmed' : p.main && d.confidence === 'limited' ? 'limited evidence' : 'found by the app', 'rest')).join('') +
            (B.length ? '<div class="sep" style="padding-bottom:0">' + kv('Longest still', calmest[0] ? span(calmest[0] / 60) + ', ' + hm(calmest[1]) + ' to ' + hm(calmest[2]) : '—') + kv('Pulse recorded while asleep', inside.length ? Math.round(seen / inside.length * 100) + '%' : '—') + (lost >= 10 ? kv('No signal during the night', span(lost)) : '') + '</div>' : '')));
        const bed = isToday && data?.coach && recent(data.now, 86400) && valid(data.coach.bedtime) && valid(data.coach.wake) && data.coach.wake > secs();
        out.push('<div class="grid">' + ['hrv','rhr','resp'].map(m => '<button class="card tile" data-go="metric:' + m + '"><span class="t">' + METRICS[m].n + '</span><b class="v">' + show(m, row[m]) + (valid(row[m]) ? unit(m) : '') + '</b>' + spark(m) + '<em>' + (isToday ? verdict(m) : esc(row.night || '')) + '</em></button>').join('') +
            (bed ? '<section class="card tile"><span class="t">Tonight</span><b class="v">' + hm(data.coach.bedtime) + '</b><p style="margin-top:6px"><small>Suggested bedtime for waking at ' + hm(data.coach.wake) + ', from the Mac report.</small></p></section>' :
                '<button class="card tile" data-go="metric:rest"><span class="t">Sleep, whole day</span><b class="v">' + show('rest', row.rest) + '</b>' + spark('rest') + '<em>' + (isToday ? verdict('rest') : 'This phone') + '</em></button>') + '</div>');
    }
    if (L.some(d => valid(d.rest))) out.push(sleepBars(L));
    if (nights.length) out.push(nightsCard(L, nights));
    const m = data?.coach?.today;
    if (m?.sleep?.complete && valid(m.sleep.asleep) && m.sleep.minutes && (!date || m.date === date)) {
        const n = m.sleep.minutes, S = [['Light', '.45'], ['Deep', '1'], ['REM', '.7']];
        out.push(card(head('Phone and Mac', 'Mac stages are experimental') + (row ? kv('Phone, main sleep', span(d?.restMin ?? row.rest)) : '') + kv('Mac, main sleep', span(m.sleep.asleep)) + '<div class="stack" style="margin:10px 0 9px" role="img" aria-label="Mac sleep stages">' +
            S.map(([k, o]) => n[k] > 0 ? '<i style="flex:' + n[k] + ';background:var(--rest);opacity:' + o + '"></i>' : '').join('') + (n.Awake > 0 ? '<i style="flex:' + n.Awake + ';background:var(--z0)"></i>' : '') + '</div><div class="three four">' + [...S.map(s => s[0]), 'Awake'].map(k => fact(k, valid(n[k]) ? span(n[k]) : '—')).join('') + '</div>'));
    }
    out.push(card(more('rests', 'Sleep details and baseline nights'), 'list'), footer);
    return out;
},
edit(date) {
    const D = draft(date), list = D.list, marks = corrections(), changed = p => p.c !== p.a || p.d !== p.b, i0 = list.findIndex(p => p.main && !p.gone);
    const steps = (i, side) => { const p = list[i], b = (by, label) => '<button data-step="' + i + ',' + side + ',' + by + '" aria-label="' + Math.abs(by) / 60 + ' minutes ' + (by < 0 ? 'earlier' : 'later') + '">' + label + '</button>';
        return '<div class="step">' + b(-1800, '−30') + b(-300, '−5') + '<b>' + hm(p[side]) + '</b>' + b(300, '+5') + b(1800, '+30') + '</div>'; };
    const was = (p, side, base) => { const by = (p[side] - p[base]) / 60; return by ? 'was ' + hm(p[base]) + ', now ' + span(Math.abs(by)) + (by > 0 ? ' later' : ' earlier') : p.marked ? 'your earlier change' : 'app found ' + hm(p[base]); };
    const out = [sub('Correct times', dateText(date, {weekday:'long', day:'numeric', month:'long'}))];
    if (i0 >= 0) out.push(card(head('Fell asleep', was(list[i0], 'c', 'a')) + steps(i0, 'c')), card(head('Woke up', was(list[i0], 'd', 'b')) + steps(i0, 'd')));
    const rows = list.map((p, i) => i === i0 || p.gone ? '' : '<button class="srow go" data-open="' + i + '" aria-expanded="' + (D.open === i) + '"><b>' + hm(p.c) + ' to ' + hm(p.d) + '</b><small>' + (p.added ? 'added by you' : changed(p) ? 'changed by you' : D.open === i ? 'Close' : 'Edit') + '</small></button>' +
        (D.open === i ? '<div class="sub"><small>Fell asleep</small>' + steps(i, 'c') + '<small>Woke up</small>' + steps(i, 'd') + '<button class="btn q wide warn" data-drop="' + i + '">' + (p.added ? 'Remove' : 'I was not asleep') + '</button></div>' : '')).join('');
    out.push(card('<h2 style="margin-bottom:4px">' + (i0 < 0 ? 'Sleep' : 'Naps') + '</h2>' + rows + (list.length < 8 ? '<button class="srow go" data-nap><b class="accent">' + (i0 < 0 ? 'Add sleep' : 'Add a nap') + '</b></button>' : '')));
    const total = list.filter(p => !p.gone).reduce((a, p) => a + (!p.added && !changed(p) ? p.min : p.main && p.c < p.b && p.d > p.a ? Math.max(0, p.min + (p.a - p.c + p.d - p.b) / 60) : (p.d - p.c) / 60), 0);
    out.push(card('<div class="two">' + fact('Total sleep', total ? span(total) : '—') + fact('Recovery', valid(days().find(d => d.date === date)?.recovery) ? days().find(d => d.date === date).recovery : '—', marks.length ? 'updates after you save' : '') + '</div>'));
    out.push('<div class="pair" style="margin:4px 12px 10px"><button class="btn c" data-discard' + (marks.length ? '' : ' disabled') + '>Undo</button>' +
        (marks.length && marks.length <= 24 ? act('sleep/save/' + marks.join(','), 'Save', 'btn', ' data-saved') : '<button class="btn" disabled>Save</button>') + '</div>');
    const old = marksOn(date);
    if (old.length) out.push(card('<h2>You corrected this day before</h2><p style="margin:3px 0 12px"><small>Your times win over the app’s own until you remove them.</small></p>' +
        act('sleep/auto/s' + Math.min(...old.map(m => m[0])) + '-' + Math.max(...old.map(m => m[1])), 'Use the app’s times again', 'btn q wide', ' data-saved')));
    out.push(footer);
    return out;
},
trends() {
    const k = ui.metric, n = ranges().some(r => r[0] === ui.range) ? ui.range : 14, m = METRICS[k], now = good(column(k).slice(-n)), before = good(column(k).slice(-2 * n, -n));
    const D = days(), weekEnd = (new Date(D.at(-1).date + 'T12:00:00Z').getUTCDay() + 6) % 7, cal = Array.from({length:21 + weekEnd + 1}, (_, i) => { const date = shiftDate(D.at(-1).date, i - 21 - weekEnd); return D.find(d => d.date === date) || {date}; }), cv = sorted(cal.map(d => d[k]));
    const act7 = new Map(dayActivity().map(d => [d.date, d.sum]));
    const avg = (from, to, x) => mean(D.slice(from, to).map(d => d[x])), rows = [['Sleep', 'rest', span], ['Resting pulse', 'rhr', v => v.toFixed(1) + ' bpm'], ['HRV', 'hrv', v => v.toFixed(0) + ' ms'], ['Breathing', 'resp', v => v.toFixed(1) + ' / min'], ['Cardio load', 'cardio', v => v.toFixed(0)], ['Pulse recorded', 'observed', span]];
    const out = [bar('Trends'), card('<div class="head" style="margin-bottom:2px"><h2>' + m.n + '</h2><small>' + verdict(k) + '</small></div><div style="margin:2px 0 12px"><b class="big mid">' + show(k, latest(k)) + '</b> <span class="unit">' + m.u + '</span></div>' + pick('range', ranges(), n) + '<div style="height:12px"></div>' +
        read(now.length ? 'Typical ' + show(k, middle(now)) : 'Building', usual(k) ? 'shaded = your range' : 'range after 7 days') + metricChart(k, n) + (now.length ? '<div class="three sep">' + fact('Lowest', show(k, sorted(now)[0])) + fact('Highest', show(k, sorted(now).at(-1))) + fact('Period before', before.length > 3 ? show(k, middle(before)) : '—') + '</div>' : '')),
        card(Object.keys(METRICS).map(x => '<button class="mrow" data-metric="' + x + '" aria-pressed="' + (x === k) + '" style="--c:var(--' + METRICS[x].c + ')"><b>' + METRICS[x].n + '</b>' + spark(x, 30, '') + '<span class="r"><b>' + show(x, latest(x)) + '</b><small>' + (METRICS[x].u || 'last night') + '</small></span></button>').join(''), 'list')];
    if (cv.length > 3) out.push(card(head(m.n + ' by day', 'stronger = higher') + '<div class="cal" style="--c:var(--' + m.c + ')">' + ['M','T','W','T','F','S','S'].map(d => '<u>' + d + '</u>').join('') + cal.map((d, i) => {
        const v = d[k];
        return '<span class="' + (i === cal.length - 1 ? 'now' : '') + '" style="--o:' + (valid(v) ? f((.08 + .42 * (v - cv[0]) / ((cv.at(-1) - cv[0]) || 1)) * 10) / 10 : 0) + '" title="' + short(d.date) + '">' + (!valid(v) ? '·' : k === 'rest' ? (v / 60).toFixed(1) : v.toFixed(k === 'resp' ? 1 : 0)) + '</span>';
    }).join('') + '</div>' + (k === 'rest' ? '<p style="margin-top:8px"><small>Hours of sleep, naps included.</small></p>' : '')));
    out.push(card('<h2 style="margin-bottom:4px">Last 7 days and the 7 before</h2><table><tr><th>Average per day</th><th>Last 7</th><th>Before</th></tr>' + rows.map(([t, x, g]) => {
        const a = avg(-7, undefined, x), b = avg(-14, -7, x);
        return '<tr><td>' + t + '</td><td><b>' + (valid(a) ? g(a) : '—') + '</b></td><td>' + (valid(b) ? g(b) : '—') + '</td></tr>';
    }).join('') + (act7.size && good([...act7.values()]).length ? '<tr><td>Active time</td><td><b>' + span(mean([...act7.values()])) + '</b></td><td>—</td></tr>' : '') + '</table>'));
    out.push(card('<button class="srow go" data-go="metric:' + k + '"><b>' + m.n + ' in detail</b>' + icon('go') + '</button>' + more('vitals', 'Vitals and Mac trends'), 'list'), footer);
    return out;
},
device() {
    const s = storage || {}, r = s.retention, rows = s.phoneDrain?.rows || [], last = rows.find(x => valid(x?.end) && valid(x.durationMs) && (valid(x.perHour) || valid(x.mahPerHour))), c = daily()?.coverage;
    const status = (ok, a, b, go) => '<button class="srow" data-go="' + go + '"><i class="st' + (ok ? '' : ' w') + '"></i><b>' + a + '</b><small>' + b + '</small></button>';
    const held = historyHeld(), hist = held ? 'stopped' : (s.historyStatus || '').replace(/^History · /, '').replace(/^unverified batch.*|.*(copy unverified|verification failed).*/, 'checking a batch again').replace(/^range changed.*/, 'checking its place again'), drive = s.driveStatus || 'waiting for status';
    const out = [bar('Device'), ...alerts(), card('<div style="display:flex;justify-content:space-between;align-items:flex-end;gap:12px"><div><small>Strap charge</small><div><b class="big">' + live('charge') + '</b></div></div><small style="text-align:right">' + live('chargeNote') + '</small></div>' +
        (native ? directEnabled ? act('stop', 'Stop recording', 'btn q wide', ' style="margin-top:14px"') : act('record', 'Record', 'btn wide', ' style="margin-top:14px"') : '') + (el('recorderStatus').textContent ? '<p style="margin-top:10px"><small>' + esc(el('recorderStatus').textContent) + '</small></p>' : '')),
        card(status(directEnabled || macLive(), 'Strap', live('link'), 'quality') + (storage ? status(!held && !/sync with enrolled/i.test(hist), 'Strap history', esc(hist || 'waiting'), 'storage') +
            status(!(r?.retryAt > 0), 'Google Drive', esc(drive), 'storage') : '') +
            status(online || recent(s.lastMacSync, 60), 'Mac', s.lastMacSync > 0 ? live('mac') : macPaired ? 'paired' : 'not paired', 'storage') + (valid(s.dbMiB) ? status(!s.warning, 'Phone storage', number(s.dbMiB) + ' MiB', 'storage') : ''), 'list')];
    if (Array.isArray(c) && c.length === 96) {
        const t0 = daily().asOf - 86400, avg = Math.round(mean(c)), gaps = [];
        c.forEach((v, i) => { if (v < 50) { const g = gaps.at(-1); if (g && g[1] === i) g[1] = i + 1; else gaps.push([i, i + 1]); } });
        const big = gaps.sort((a, b) => b[1] - b[0] - a[1] + a[0])[0];
        out.push(card(head('Pulse recorded, last 24 hours', avg + '%') + '<div class="cov" role="img" aria-label="Pulse coverage by quarter hour, ' + avg + '%">' + c.map(v => '<i' + (v > 0 ? ' style="background:color-mix(in srgb,var(--pulse) ' + v + '%,var(--track))"' : '') + '></i>').join('') + '</div><div class="read" style="margin:6px 0 0"><span>' + hm(t0) + '</span><span>' +
            (big ? 'Longest gap ' + hm(t0 + big[0] * 900) + ' to ' + hm(t0 + big[1] * 900) : 'No long gaps') + '</span><span>now</span></div>'));
    }
    if (directEnabled) out.push('<section class="card hero"><div class="head" style="margin:0;align-items:center"><small>' + live('motion') + '</small><button class="chip" style="background:var(--soft)" data-axis="motion" aria-label="Change motion axis">' + live('motionLane') + '</button></div><div class="wave"><canvas data-w="motion"></canvas></div><div class="head" style="margin:8px 0 0;align-items:center"><small>' + live('optical') +
        '</small><button class="chip" style="background:var(--soft)" data-axis="optical" aria-label="Change optical channel">' + live('opticalLane') + '</button></div><div class="wave"><canvas data-w="optical"></canvas></div></section>');
    if (last) out.push('<button class="card" data-go="battery"><span class="head"><h2>Phone battery while locked</h2><small>whole phone</small></span><b class="big mid">' + (valid(last.perHour) && last.perHour > 0 ? last.perHour.toFixed(1) : valid(last.mahPerHour) ? Math.round(last.mahPerHour) : '—') + '</b> <span class="unit">' + (valid(last.perHour) && last.perHour > 0 ? '% an hour' : 'mAh an hour') +
        '</span><span class="two sep">' + fact('Measured', dayName(last.end) + ', ' + hm(last.end), span(last.durationMs / 60000) + ' locked') + fact('All readings', lockRate(rows.slice(0, 7), false) || '—', lockRate(rows.slice(0, 7), true)) + '</span></button>');
    out.push(card(more('quality', 'Signal quality and packets') + more('storage', 'Storage, backup and Mac') + more('battery', 'Phone battery and diagnostics') + more('archive', 'Mac archive') + more('sensors', 'All sensor readings') + more('about', 'Theme and privacy'), 'list'), footer);
    return out;
},
metric(k) {
    const m = METRICS[k], v = latest(k), n = ranges().some(r => r[0] === ui.range) ? ui.range : 14, D = drivers(), row = days().at(-1), base = typical(k), day = mine(), z = localData?.zones;
    const reason = k === 'recovery' && !valid(v) ? overview?.recovery : null;
    const out = [sub(m.n, k === 'cardio' ? 'Today' : 'Last night'), card('<div class="head" style="margin-bottom:6px"><div><b class="big">' + show(k, v) + '</b> <span class="unit">' + m.u + '</span></div><small>' + (reason ? esc(reason.detail) : verdict(k)) + '</small></div><small>' + (reason ? esc(reason.reason || '') : valid(v) && valid(base) ? change(k) + ' against your usual ' + show(k, base) : '') + '</small>')];
    if (k === 'recovery' && valid(v)) {
        const band = usual(k), best = [...D].sort((a, b) => b.points - a.points)[0], now = strain(v).at(-1)?.score ?? v;
        out[1] = card('<span class="score"><span class="g">' + ring(now, 'pulse') + '<b>' + now + '</b></span><span class="p"><b>' + (band ? verdict(k) : 'Out of 100') + '</b>' + (best?.points > .5 ? (best.k === 'hrv' ? 'HRV' : METRICS[best.k].n) + ' helped most.' : '') +
            '<small>' + (D.length && valid(day?.baselineNights) ? 'Compared with ' + day.baselineNights + ' of your last 21 nights' : valid(base) ? change(k) + ' against your usual ' + show(k, base) : '') + (now < v ? '. ' + v + ' before exercise.' : '') + '</small></span></span>', 'hero');
    }
    if (k === 'recovery' && D.length) out.push(card(head('What moved it', Math.abs(50 + D.reduce((a, d) => a + d.points, 0) - v) > 1 ? 'points added to 50, score limited to ' + v : 'points added to 50') + D.map(d => '<div class="driver"><span>' + METRICS[d.k].n + '</span><div class="ax"><i class="' + (d.points < 0 ? 'down' : 'up') + '" style="width:' + f(Math.max(1, Math.min(49, Math.abs(d.points) / 15 * 49))) + '%;background:var(--' + METRICS[d.k].c + ')"></i></div><div class="r"><b>' + sign(d.points, 1) + '</b><small>' +
        sign(d.delta, d.k === 'rest' ? 0 : METRICS[d.k].d) + (d.k === 'rest' ? ' min' : ' ' + METRICS[d.k].u) + '</small></div></div>').join('') + '<div class="ends"><small>Lowered</small><small>Raised</small></div>'));
    if (k === 'recovery' && D.length) {
        const steps = (Array.isArray(day.recoverySteps) ? day.recoverySteps : []).filter(x => Array.isArray(x) && x.length === 3 && x.every(valid)), S = sleepsOf(day), first = S.find(p => p.main), worked = strain(v);
        // Naps and exercise in the order they happened. Each row is the score at that time.
        const after = {Run:'your run', Walk:'your walk', Ride:'your ride', Strength:'strength training'}, spentBy = t => worked.filter(x => x.s.end <= t).at(-1)?.spent || 0, sleptBy = t => (steps.filter(x => x[0] <= t).at(-1) || steps[0])?.[2] ?? v;
        const at = t => Math.max(0, Math.round(sleptBy(t) - spentBy(t)));
        const events = [...steps.map((x, i) => [x[0], plain(i ? 'nap' : 'sleep', i ? 'After your nap' : 'After the night', i ? 'plus ' + span(x[1] - steps[i - 1][1]) : span(x[1]) + ' of sleep', at(x[0]), hm(x[0]), 'rest')]),
            ...worked.map(x => [x.s.end, plain(x.s.type, 'After ' + (after[x.s.type] || 'exercise'), minutes(x.s.activeSec) + ', load ' + f(x.s.load), at(x.s.end), hm(x.s.end), 'cardio')])].sort((a, b) => a[0] - b[0]);
        if (events.length > 1) out.push(card(head('How it changed today') + events.map(e => e[1]).join('') +
            (worked.length ? '<p style="margin-top:8px"><small>An estimate. Exercise as heavy as your usual whole day takes 5 points. Tonight\'s pulse and HRV show the real effect.</small></p>' : '')));
        out.push(card('<h2 style="margin-bottom:4px">How sure is this</h2>' + kv('Sleep times', first?.marked ? 'yours' : day.confidence === 'moderate' ? 'clear' : 'limited evidence') +
            kv('Movement recorded while asleep', valid(day.motionMin) && day.restMin > 0 ? Math.min(100, Math.round(day.motionMin / day.restMin * 100)) + '%' : '—') + (valid(day.hrvWindows) ? kv('Five-minute windows for HRV', day.hrvWindows) : '') + (valid(day.baselineNights) ? kv('Nights compared', day.baselineNights) : '')));
    }
    if (k === 'cardio') {
        if (daily() && loadDay()) out.push(card('<h2 style="margin-bottom:6px">Through the day</h2>' + loadDay()));
        if (Array.isArray(z) && z.length === 6) out.push(card('<h2 style="margin-bottom:6px">Today by zone</h2>' + zones(z)));
    }
    if (k === 'rest' && day && restPeriods(day).length) out.push(card(restPeriods(day).map(p => kv(sleepsOf(day).find(s => s.start === p.start)?.name || 'Sleep', hm(p.start) + ' to ' + hm(p.end) + ', ' + span(p.restMin))).join('') + kv('Goal', span(goal()))));
    const L = days().slice(-n).filter(d => valid(d[k])).reverse();
    out.push(card(pick('range', ranges(), n) + '<div style="height:12px"></div>' + read(L.length ? 'Typical ' + show(k, middle(L.map(d => d[k]))) : 'Building', usual(k) ? 'shaded = your range' : 'range after 7 days') + metricChart(k, n) + (L.length ? '<details data-k="table"' + (ui.open.table ? ' open' : '') + '><summary>Show as table</summary><table>' +
        L.map(d => '<tr><td>' + weekday(d.date) + ' ' + short(d.date) + '</td><td>' + show(k, d[k]) + '</td></tr>').join('') + '</table></details>' : '')));
    const windows = k === 'hrv' ? row.hrvWindows : k === 'resp' ? row.respWindows : null, source = k === 'rest' ? 'This phone' : k === 'cardio' ? row.day : row.night;
    out.push(card('<h2 style="margin-bottom:5px">How it is measured</h2><small>' + m.about + '</small><div class="sep" style="padding-bottom:0">' + (source ? kv('Source', source) : '') + (valid(windows) ? kv('Windows used', windows) : '') + kv('Your range', usual(k) ? show(k, usual(k)[0]) + ' to ' + show(k, usual(k)[1]) : 'after 7 days') + '</div>'), footer);
    return out;
},
pulse() {
    const s = localData?.hr, now = localData?.span || 21600, P = [], z = localData?.zones;
    const out = [sub('Pulse', live('pulseState')), card('<b class="big">' + live('bpm') + '</b> <span class="unit">' + live('zone') + '</span>')];
    if (s?.points?.length) {
        const gap = Math.max(5, 2 * Math.max(1, Math.floor(now / 360))), t1 = localData.chartEnd || localData.end || s.points.at(-1)[0], x = [t1 - now, t1];
        s.points.forEach(([t, v], i) => { if (i && t - s.points[i-1][0] > gap) P.push([(t + s.points[i-1][0]) / 2, null]); P.push([t, v]); });
        const lo = valid(s.low) ? s.low : Math.min(...good(P.map(p => p[1]))), hi = valid(s.high) ? s.high : Math.max(...good(P.map(p => p[1])));
        const edge = t => now > 86400 ? dayName(t) : hm(t);
        P.lo = lo;
        out.push(card((native ? '<div class="seg" role="group" aria-label="Period">' + [[300, '5m'], [3600, '1h'], [21600, '6h'], [86400, '24h'], [604800, '7d']].map(([v, n]) => act('period/' + v, n, '', ' aria-pressed="' + (v === now) + '"')).join('') + '</div><div style="height:12px"></div>' : '') +
            read(lo + ' to ' + hi + ' bpm', 'middle ' + number(s.median)) + plot({h:190, label:'Pulse saved on this phone', x, y:[lo - 4, hi + 6], P, c:'pulse', end:false, yt:hi > lo ? [lo, Math.round((lo + hi) / 2), hi] : [lo], xt:[[x[0], edge(x[0]), 'start'], [(x[0] + x[1]) / 2, edge((x[0] + x[1]) / 2)], [x[1], edge(x[1]), 'end']], under:zoneBands,
                say:i => [valid(P[i][1]) ? Math.round(P[i][1]) + ' bpm' : 'No reading', (now > 86400 ? dayName(P[i][0]) + ' ' : '') + hm(P[i][0])]})));
    } else out.push(card((native ? '<div class="seg" role="group" aria-label="Period">' + [[300, '5m'], [3600, '1h'], [21600, '6h'], [86400, '24h'], [604800, '7d']].map(([v, n]) => act('period/' + v, n, '', ' aria-pressed="' + (v === now) + '"')).join('') + '</div>' : '') + '<p style="padding:14px 0"><small>No pulse chart for this period yet.</small></p>'));
    if (Array.isArray(z) && z.length === 6) out.push(card('<h2 style="margin-bottom:6px">Today by zone</h2>' + zones(z) + kv('Below zone 1', span(z[0] / 60))));
    out.push(card('<h2 style="margin-bottom:4px">Last 5 minutes</h2>' + kv('Average', live('mean')) + kv('Change', live('meanNote')) + kv('HRV', live('hrv')) + kv('Beat pairs', live('hrvNote')) + kv('Last beat gap', live('rr')) + kv('Beat gap read', live('rrNote')) + '<p><small>' + live('note') + '</small></p>'), footer);
    return out;
},
stress() {
    const s = stressNow(), plotted = stressDay(150);
    return [sub('Quiet stress', 'Scale 0 to 3'), card('<b class="big">' + (s ? number(s.v) : '—') + '</b> <span class="unit">' + (s ? (s.saved ? 'last, ' : '') + windowLabel(s.t) + (s.source === 'history' ? ', movement from strap history' : '') : 'pending') + '</span><div style="height:14px"></div>' + (plotted ? read('Today', 'gaps = moving, resting or no data') + plotted : '') +
        '<small>' + esc(s && !s.saved ? '' : overview?.w?.stressReason || 'Needs quiet five-minute windows with pulse, movement and HRV.') + '</small>'), card('<h2>Breathe for two minutes</h2><p style="margin:3px 0 12px"><small>In for 4 seconds, out for 6.</small></p><button class="btn wide" data-go="breathe">Start</button>'),
        card('<h2 style="margin-bottom:5px">How it is measured</h2><small>Compares pulse and HRV in still five-minute windows with your earlier quiet periods. It cannot tell how you feel.</small>'), footer];
},
breathe() {
    return [sub('Breathe', 'In 4 seconds, out 6'), '<div class="disc">Ready</div>', '<p style="text-align:center" class="left">2:00</p>', '<div style="padding:24px 12px"><button class="btn wide" data-breathe>Start two minutes</button></div>', '<footer style="text-align:center">Follow a comfortable pace. Stop if it feels uncomfortable.</footer>'];
}
};
// Night, wake-ups and naps on one line, on the same time scale as the chart below.
function sleepBar(x, S, unsure) {
    const parts = [...S.map(p => ({...p, kind:'sleep'})), ...(unsure || []).filter(p => valid(p?.start) && valid(p.end)).map(p => ({...p, kind:'unsure', name:'Not counted', min:(p.end - p.start) / 60, wakes:[]}))].sort((a, b) => a.start - b.start);
    return read(S.map(p => p.name).filter((n, i, a) => a.indexOf(n) === i).map((n, i) => { const c = S.filter(p => p.name === n).length; return c > 1 ? c + ' ' + n.toLowerCase() + 's' : i ? n.toLowerCase() : n; }).join(' and '), parts.some(p => p.kind === 'unsure') ? 'dashed = not counted' : '') +
        chart(['sleep', x, parts.map(p => [p.start, p.end, p.wakes, p.kind])], w => {
            const sx = lin(x[0], x[1], 2, w - 34), at = t => Math.max(0, Math.min(w - 30, sx(t)));
            let s = '<rect width="' + (w - 30) + '" height="30" rx="8" fill="var(--track)"/>';
            parts.forEach((p, i) => {
                const a = at(p.start), size = Math.max(6, at(p.end) - a);
                s += '<g data-i="' + i + '"><rect x="' + f(a) + '" width="' + f(size) + '" height="30" rx="' + Math.min(6, size / 2) + '" ' + (p.kind === 'unsure' ? 'fill="none" stroke="var(--rest)" stroke-width="1.5" stroke-dasharray="3 3"' : 'fill="var(--rest)"') + '/>' +
                    p.wakes.map(q => '<rect x="' + f(at(q[0])) + '" width="' + f(Math.max(3, at(q[1]) - at(q[0]))) + '" height="30" fill="var(--cardio)"/>').join('') + '</g>';
            });
            return {svg:'<svg viewBox="0 0 ' + w + ' 38" height="38" role="img" tabindex="0" aria-label="Sleep and naps">' + s + '</svg>', xs:parts.map(p => (at(p.start) + at(p.end)) / 2),
                say:i => [parts[i].name + ', ' + span(parts[i].min), hm(parts[i].start) + ' to ' + hm(parts[i].end)]};
        });
}
function sleepBars(L) {
    const V = L.map(d => { const S = sleepsOf(sleepDay(d.date)), main = S.find(p => p.main); return S.length ? [main?.min || 0, S.reduce((a, p) => a + p.min, 0) - (main?.min || 0)] : valid(d.rest) ? [d.rest, 0] : null; });
    const g = goal(), some = V.filter(Boolean), typical = middle(some.map(v => v[0] + v[1]));
    return card(head('Last 14 days', 'dashed = goal ' + span(g)) + read(span(typical) + ' typical', 'nights and naps') + chart(['slept', V, g, L.map(d => d.date)], w => {
        const B = 100, step = w / L.length, bw = Math.min(20, step - 5), y = lin(0, Math.max(g * 1.1, ...some.map(v => v[0] + v[1])), B, 4), mid = i => step * (i + .5);
        let s = '<line x1="0" x2="' + w + '" y1="' + f(y(g)) + '" y2="' + f(y(g)) + '" stroke="var(--dim)" stroke-dasharray="3 4"/>';
        V.forEach((v, i) => {
            if (!v) { s += '<rect x="' + f(mid(i) - bw / 2) + '" y="' + (B - 2) + '" width="' + f(bw) + '" height="2" fill="var(--track)"/>'; return; }
            const rect = (from, to, o) => { const top = y(to), h = y(from) - top; return h > 1 ? '<rect x="' + f(mid(i) - bw / 2) + '" y="' + f(top) + '" width="' + f(bw) + '" height="' + f(h) + '" rx="' + Math.min(4, f(h / 2)) + '" fill="var(--rest)" fill-opacity="' + o + '"/>' : ''; };
            const gap = (y(0) - y(1)) ? 2 / (y(0) - y(1)) : 0;
            s += '<g data-i="' + i + '">' + rect(0, v[0], 1) + (v[1] ? rect(v[0] ? v[0] + gap : 0, v[0] + v[1], .5) : '') + '</g>';
        });
        s += '<text x="0" y="118">' + short(L[0].date) + '</text><text x="' + w + '" y="118" text-anchor="end">' + (L.at(-1).date === today() ? 'Today' : short(L.at(-1).date)) + '</text>';
        return {svg:'<svg viewBox="0 0 ' + w + ' 122" height="122" role="img" tabindex="0" aria-label="Sleep over 14 days">' + s + '</svg>', xs:L.map((_, i) => mid(i)),
            say:i => [V[i] ? span(V[i][0] + V[i][1]) : 'No reading', weekday(L[i].date) + ' ' + short(L[i].date) + (V[i]?.[1] ? ', naps ' + span(V[i][1]) : '')]};
    }) + '<div class="keys">' + key('rest', 'night') + key('rest', 'naps', .5) + '</div>');
}
function nightsCard(L, nights) {
    const clock = clockMinutes;
    const row = d => ({bed:clock(d.from), end:clock(d.from) + (d.to - d.from) / 60}), N = nights.map(row), bed = middle(N.map(n => n.bed)), end = middle(N.map(n => n.end));
    const lo = Math.floor(Math.min(...N.map(n => n.bed)) / 60) * 60, hi = Math.ceil(Math.max(...N.map(n => n.end)) / 60) * 60, few = nights.length < 7, last7 = days().slice(-7).filter(d => valid(d.rest));
    const label = m => { m = ((Math.round(m) % 1440) + 1440) % 1440; return String(m / 60 | 0).padStart(2, '0') + ':' + String(m % 60).padStart(2, '0'); };
    const vary = Math.round(middle(N.map(n => Math.abs(n.bed - bed)))), miss = last7.reduce((a, d) => a + Math.max(0, goal() - d.rest), 0);
    return card(head('Sleep times', few ? nights.length + ' recorded so far' : 'shaded = usual window') + read(span(middle(nights.map(d => d.rest))) + ' typical sleep') + chart(['nights', L.map(d => [d.date, d.from, d.to])], w => {
        const R = 19, h = L.length * R + 22, x = lin(lo, hi, 46, w);
        let s = few ? '' : '<rect x="' + f(x(bed)) + '" width="' + f(x(end) - x(bed)) + '" height="' + L.length * R + '" fill="var(--band)" rx="4"/>';
        const step = hi - lo > 720 ? 240 : 180;
        for (let t = Math.ceil(lo / step) * step; t <= hi; t += step) s += '<line x1="' + f(x(t)) + '" x2="' + f(x(t)) + '" y2="' + L.length * R + '" stroke="var(--line)"/><text x="' + f(x(t)) + '" y="' + (h - 3) + '" text-anchor="' + (w - x(t) < 18 ? 'end' : 'middle') + '">' + label(t) + '</text>';
        L.forEach((d, i) => {
            s += '<text y="' + (i * R + 13) + '">' + (i === L.length - 1 ? 'Today' : weekday(d.date)) + '</text>';
            if (valid(d.from) && valid(d.to)) { const n = row(d); s += '<rect data-i="' + i + '" x="' + f(x(n.bed)) + '" y="' + (i * R + 5) + '" width="' + f(x(n.end) - x(n.bed)) + '" height="9" rx="4.5" fill="var(--rest)" fill-opacity="' + (i === L.length - 1 ? 1 : .6) + '"/>'; }
        });
        return {svg:'<svg viewBox="0 0 ' + w + ' ' + h + '" height="' + h + '" role="img" tabindex="0" aria-label="Sleep times, 14 nights">' + s + '</svg>', rows:R, xs:L,
            say:i => [valid(L[i].rest) ? span(L[i].rest) : 'No reading', weekday(L[i].date) + ' ' + short(L[i].date) + (valid(L[i].from) ? ', ' + hm(L[i].from) + ' to ' + hm(L[i].to) : '')]};
    }) + '<div class="two sep">' + fact('Short of ' + span(goal()) + ', 7 days', last7.length ? span(miss) : '—', last7.length + ' recorded') + fact('Bedtime varies by', few ? '—' : vary + ' min', few ? 'needs 7 nights' : 'typical') + '</div>');
}

/* ---------- routes ---------- */
// The older report pages open at the matching section.
const DOORS = {fitness:['report','fitness'], vitals:['report','vitals'], rests:['report','sleep'], archive:['report','today']};
const route = () => ui.stack.at(-1).split(':');
const part = () => PARTS[route()[0]];
const rootTab = () => TABS.includes(ui.stack[0]) ? ui.stack[0] : 'today';
function wanted() {
    const [k, a] = route(), night = sleepDates();
    return {today:['day','workouts'], exercise:['workouts','day'], sleep:night.length ? ['night:' + (night.includes(ui.date) ? ui.date : night.at(-1))] : [], metric:a === 'cardio' ? ['day'] : [], stress:['day'],
        device:['day'], live:['workouts'], session:['workout:' + a, 'workouts']}[k] || [];
}
// Native code reads one view name from the page title. Ask for whatever is
// missing first, then settle on the view that belongs to this screen.
const asked = {};
function setTitle() {
    const [k] = route(), names = wanted(), sensor = part() ? part()[1] === 'sensor' : k === 'device' || (k === 'live' && openWorkout()?.type === 'Strength');
    activeView = dashboards[sensor ? 1 : 0];
    let name = names[0];
    const now = secs();
    for (const n of names.slice(1)) {
        if (views[n] && now - views[n].got < 300) continue;
        if (views[names[0]] && now - (asked[n] || 0) > 60) asked[n] = now;
        if (views[names[0]] && now - asked[n] < 8) name = n;
    }
    const title = 'Strap Lab · ' + (sensor ? 'Sensor' : 'Health') + (name && native ? ' · ' + name : '');
    if (document.title !== title) document.title = title;
}
function go(next, keep = false) {
    const door = DOORS[next];
    if (TABS.includes(next)) ui.stack = [next];
    else {
        ui.stack[ui.stack.length - 1] = route().join(':');
        places[ui.stack.length - 1] = scrollY;
        ui.stack.push(door ? door[0] : next);
    }
    if (!door) return enter(keep);
    enter(keep);
    if (el('hubBar')) setHub(door[1]);
    if (next === 'archive' && !archive.hidden) { archiveChosen = true; archive.open = true; archive.scrollIntoView({block:'start'}); }
}
const places = [];
function back() {
    if (ui.stack.length > 1) { ui.stack.pop(); enter(false, places[ui.stack.length - 1] || 0); return true; }
    if (ui.stack[0] !== 'today') { ui.stack = ['today']; enter(); return true; }
    return false;
}
window.strapBack = back;
function enter(keep = false, top = 0) {
    const p = part();
    touching = false;
    drawFailed = false;
    endBreathing();
    setTitle();
    legacy.hidden = !p;
    view.hidden = !!p;
    if (p) {
        el('partTitle').textContent = p[0];
        el('healthPanel').hidden = p[1] !== 'health';
        el('sensorPanel').hidden = p[1] !== 'sensor';
        el('sensorPanel').dataset.part = p[2];
        el('privacy').open = p[2] === 'about';
        partActions();
        if (data) { draw(); if (sensorVisible()) drawArchiveWaves(); }
        ageReadings();
    } else {
        if (!keep) view.textContent = '';
        view.classList.toggle('enter', !keep);
        render();
    }
    tabBar.querySelectorAll('button').forEach(b => {
        const on = b.dataset.tab === rootTab();
        b.setAttribute('aria-selected', String(on));
        b.tabIndex = on ? 0 : -1;
    });
    if (!keep) window.scrollTo(0, top);
}
function partActions() {
    const p = part()?.[2], root = el('partActions');
    const link = (path, label) => '<a role="button" href="strap://' + path + '">' + label + '</a>';
    const html = p === 'about' ? '<div class="themes" role="group" aria-label="Theme">' + ['auto','light','dark'].map(t => '<button type="button" data-theme-pick="' + t + '" aria-pressed="' + (ui.theme === t) + '">' + {auto:'Automatic', light:'Light', dark:'Dark'}[t] + '</button>').join('') + '</div>' + (native ? link('reload', 'Reload this app’s screens') : '') :
        p === 'storage' && native ? (macPaired ? link('sync', native.syncing ? 'Syncing Mac…' : 'Sync Mac') + link('connection', 'Mac connection') : link('connection', 'Pair Mac')) + link('backup', 'Drive backup') : '';
    if (root.source !== html) { root.source = html; root.innerHTML = html; }
}

/* ---------- painting ---------- */
let touching = false;
const template = document.createElement('template');
// Replace only the cards whose content changed. Live numbers are filled in
// separately, so a new pulse never rebuilds a card.
function render() {
    if (part() || document.hidden || touching) return;
    const [k, a] = route();
    if (!SCREENS[k]) return;
    plots.clear();
    let blocks;
    try { blocks = SCREENS[k](a).filter(Boolean); drawFailed = false; }
    catch (error) {
        console.error(error);
        drawFailed = true;
        blocks = [bar('Strap Lab'), card('<h2>This screen could not be drawn</h2><p style="margin:4px 0 12px"><small>Your readings are safe. The full report still shows them.</small></p><div class="pair">' + (directEnabled ? act('stop', 'Stop recording', 'btn q') : act('record', 'Record', 'btn q')) + '<button class="btn" data-go="report">Full report</button></div>'), footer];
    }
    blocks.forEach((html, i) => {
        const old = view.children[i];
        if (old?.source === html) return;
        template.innerHTML = html;
        const next = template.content.firstElementChild;
        next.source = html;
        const focus = old?.contains(shade.activeElement) ? shade.activeElement : null, all = focus && [...old.querySelectorAll('button,a,summary')], index = focus && all.indexOf(focus);
        if (old) old.replaceWith(next); else view.append(next);
        next.querySelectorAll('.chart').forEach(drawPlot);
        if (focus && index >= 0) next.querySelectorAll('button,a,summary')[index]?.focus({preventScroll:true});
    });
    while (view.children.length > blocks.length) view.lastElementChild.remove();
    fillLive();
}
function drawPlot(box) {
    const make = plots.get(box.dataset.n), w = box.clientWidth;
    if (!make || !w) return;
    const o = make(w);
    box.innerHTML = o.svg;
    const svg = box.firstChild;
    if (box.closest('button')) { svg.removeAttribute('tabindex'); svg.style.pointerEvents = 'none'; return; }
    const line = box.previousElementSibling?.classList.contains('read') ? box.previousElementSibling : null, rest = line?.innerHTML;
    let at = -1, release = 0;
    const on = i => {
        at = i;
        svg.classList.add('scrub');
        const cross = svg.querySelector('.cross'), dot = svg.querySelector('.pt');
        if (cross && !o.rows) { cross.setAttribute('x1', o.xs[i]); cross.setAttribute('x2', o.xs[i]); }
        if (dot) { const y = o.ys[i]; dot.style.display = valid(y) ? '' : 'none'; if (valid(y)) { dot.setAttribute('cx', o.xs[i]); dot.setAttribute('cy', y); } }
        svg.querySelectorAll('[data-i]').forEach(e => { e.style.opacity = +e.dataset.i === i ? 1 : .4; });
        if (line) { const [a, b] = o.say(i), x = document.createElement('b'), y = document.createElement('span'); x.textContent = a; y.textContent = b; line.replaceChildren(x, y); }
    };
    const off = () => {
        clearTimeout(release);
        at = -1; touching = false;
        svg.classList.remove('scrub');
        svg.querySelectorAll('[data-i]').forEach(e => { e.style.opacity = ''; });
        if (line) line.innerHTML = rest;
    };
    svg.onpointermove = svg.onpointerdown = e => {
        touching = true;
        clearTimeout(release);
        const r = svg.getBoundingClientRect();
        if (o.rows) return on(Math.max(0, Math.min(o.xs.length - 1, (e.clientY - r.top) / o.rows | 0)));
        const x = (e.clientX - r.left) * w / r.width;
        let best = 0;
        o.xs.forEach((v, i) => { if (Math.abs(v - x) < Math.abs(o.xs[best] - x)) best = i; });
        on(best);
    };
    svg.onpointerup = e => { if (e.pointerType !== 'mouse') release = setTimeout(off, 2500); };
    svg.onpointerleave = svg.onpointercancel = svg.onblur = off;
    svg.onkeydown = e => {
        const s = {ArrowLeft:-1, ArrowUp:-1, ArrowRight:1, ArrowDown:1}[e.key];
        if (s) { e.preventDefault(); on(Math.max(0, Math.min(o.xs.length - 1, at < 0 ? o.xs.length - 1 : at + s))); }
    };
}

// The older report already decides what is live, saved or missing, and with
// which source. Read its answers so both places always agree.
const said = id => el(id).textContent;
function liveText(key) {
    const beat = directEnabled && sample && recent(sample.ms / 1000, 6), last = beat ? null : lastReading(), bpm = beat ? sample.bpm : last?.bpm, w = openWorkout(), idle = last && !recent(last.t, 30);
    const extra = w?.state === 'live' ? Math.max(0, secs() - localData.now) : 0;
    switch (key) {
        case 'pulseTitle': return beat ? 'Right now' : 'Last pulse';
        case 'pulseState': return beat ? 'live, this phone' : last ? elapsed(last.t) + ', ' + last.source : 'waiting';
        case 'bpm': return route()[0] === 'live' ? (valid(bpm) && !idle ? number(bpm) : '—') : valid(bpm) ? number(bpm) : '—';
        case 'zone': return !valid(bpm) ? 'Waiting for pulse' : route()[0] === 'live' ? (idle ? 'No recent pulse' : zoneText(zoneOf(bpm))) : 'bpm, ' + (zoneOf(bpm) ? 'zone ' + zoneOf(bpm) : 'below zone 1');
        case 'hrv': return said('directHRV');
        case 'hrvNote': return said('hrvTime');
        case 'mean': return said('localMean');
        case 'meanNote': return said('meanTime');
        case 'rr': return said('directRR');
        case 'rrNote': return said('rrTime');
        case 'note': return el('intervalNote').hidden ? '' : said('intervalNote').replace(/\n/g, ' ');
        case 'charge': return said('directBattery');
        case 'chargeNote': return charge && recent(charge.ms / 1000, 180) ? 'read ' + elapsed(charge.ms / 1000) : directEnabled ? 'waiting for a reading' : 'shown while recording';
        case 'link': return directEnabled ? said('strapState') : macLive() ? 'recorded by the Mac' : 'recording off';
        case 'mac': return storage?.lastMacSync > 0 ? 'synced ' + elapsed(storage.lastMacSync) : '';
        case 'motion': return 'Motion, ' + said('motionRate') + ' ' + said('motionUnit');
        case 'optical': return 'Optical, ' + said('opticalRate') + ' ' + said('opticalUnit');
        case 'motionLane': return lane('motion').name;
        case 'opticalLane': return lane('optical').name;
        case 'time': return w ? lap(w.activeSec + extra) : '0:00';
        case 'load': return w && valid(w.load) ? w.load.toFixed(1) : '0.0';
        case 'reps': return String(repCount());
        case 'repNote': return reps?.lost ? 'signal gap, check the count' : reps ? 'counted from wrist motion' : 'waiting for motion';
    }
    return '';
}
function fillLive() {
    view.querySelectorAll('[data-live]').forEach(e => { const t = liveText(e.dataset.live); if (e.textContent !== t) e.textContent = t; });
    if (route()[0] === 'live') {
        const beat = sample && recent(sample.ms / 1000, 6), z = beat ? zoneOf(sample.bpm) : 0;
        view.querySelectorAll('[data-zone]').forEach(e => { e.style.opacity = +e.dataset.zone === z ? 1 : .35; });
        const set = view.querySelector('[data-set]');
        if (set) set.setAttribute('href', 'strap://workout/set/' + repCount());
    }
    if (route()[0] === 'device') drawWaves();
}
const LANES = {motion:[['ax','Accel X'],['ay','Accel Y'],['az','Accel Z'],['wx','Gyro X'],['wy','Gyro Y'],['wz','Gyro Z']], optical:[['A','Channel A'],['B','Channel B'],['C','Channel C'],['D','Channel D']]};
function lane(kind) {
    const burst = kind === 'motion' ? directImu : directLight, options = LANES[kind].filter(([k]) => burst?.wave[k]?.length > 1);
    if (!options.length) return {name:'No signal', values:null, burst};
    if (wave[kind] === 0 && burst.lane) wave[kind] = options.findIndex(o => o[0] === burst.lane) + 1;
    const [k, name] = options[(Math.max(1, wave[kind]) - 1) % options.length];
    return {name, values:burst.wave[k], burst};
}
function drawWaves() {
    for (const c of view.querySelectorAll('canvas')) {
        const kind = c.dataset.w, l = lane(kind), w = c.clientWidth, h = c.clientHeight, r = devicePixelRatio || 1;
        if (!w || (c.burst === l.burst && c.lane === l.name && c.width === Math.round(w * r))) continue;
        c.burst = l.burst; c.lane = l.name;
        c.width = Math.round(w * r); c.height = Math.round(h * r);
        const g = c.getContext('2d'), A = l.values;
        if (!A) continue;
        const lo = Math.min(...A), hi = Math.max(...A), x = lin(0, A.length - 1, 0, w), y = hi === lo ? () => h / 2 : lin(lo, hi, h - 6, 6);
        g.scale(r, r);
        g.beginPath();
        A.forEach((v, i) => i ? g.lineTo(x(i), y(v)) : g.moveTo(x(i), y(v)));
        g.strokeStyle = kind === 'motion' ? '#a9c8bf' : '#2fc79c'; g.lineWidth = 1.8; g.lineJoin = 'round'; g.stroke();
    }
}

/* ---------- repetitions: the Mac's wrist rotation counter ---------- */
function repCount() { return Math.max(0, Math.min(999, (reps?.n || 0) + ui.reps)); }
function countReps(burst) {
    const w = openWorkout();
    if (route()[0] !== 'live' || w?.type !== 'Strength' || w.state !== 'live') { reps = null; return; }
    if (burst.kind !== 'motion' || !['wx','wy','wz'].every(k => burst.wave[k]?.length >= 5)) return;
    const c = reps ||= {last:burst.t, at:0, dir:0, n:0, axis:0, lost:false};
    if (burst.t - c.last > 2) { c.axis = 0; c.dir = 0; c.lost = true; }
    c.last = burst.t;
    for (let i = 0; i + 5 <= burst.wave.wx.length; i += 5) {
        const turn = ['wx','wy','wz'].map(k => burst.wave[k].slice(i, i + 5).reduce((a, b) => a + b, 0) / 5);
        if (!c.axis) {
            const size = turn.map(Math.abs), axis = size.indexOf(Math.max(...size));
            if (size[axis] < 40) continue;
            c.axis = axis + 1; c.sign = Math.sign(turn[axis]);
        }
        const value = turn[c.axis - 1] * c.sign, t = burst.t + i / 104;
        if (value > 35) c.dir = 1;
        if (value < -35 && c.dir === 1) { if (t - c.at > .65) { c.n++; c.at = t; } c.dir = 0; }
    }
}

/* ---------- breathing ---------- */
let breath = 0;
function endBreathing(word = 'Ready') {
    if (breath) clearInterval(breath);
    breath = 0;
    const disc = view.querySelector('.disc'), button = view.querySelector('[data-breathe]');
    if (disc) { disc.className = 'disc'; disc.textContent = word; button.textContent = 'Start two minutes'; }
}
function breathe() {
    if (breath) return endBreathing();
    const disc = view.querySelector('.disc'), left = view.querySelector('.left'), start = performance.now();
    view.querySelector('[data-breathe]').textContent = 'Stop';
    const step = () => {
        const s = Math.floor((performance.now() - start) / 1000);
        if (s >= 120) { left.textContent = '0:00'; return endBreathing('Complete'); }
        const into = s % 10 < 4;
        disc.className = 'disc ' + (into ? 'in' : 'out');
        disc.textContent = into ? 'Breathe in' : 'Breathe out';
        left.textContent = lap(120 - s);
    };
    breath = setInterval(step, 1000);
    step();
}

/* ---------- theme ---------- */
const dark = matchMedia('(prefers-color-scheme:dark)');
function theme() {
    if (ui.theme === 'auto') delete document.documentElement.dataset.theme;
    else document.documentElement.dataset.theme = ui.theme;
    app.dataset.theme = ui.theme === 'auto' ? dark.matches ? 'dark' : 'light' : ui.theme;
}
dark.addEventListener('change', theme);

/* ---------- events ---------- */
tabBar.innerHTML = TABS.map(t => '<button type="button" role="tab" data-tab="' + t + '"><span>' + icon(t) + '</span>' + t[0].toUpperCase() + t.slice(1) + '</button>').join('');
tabBar.onkeydown = e => {
    const i = TABS.indexOf(rootTab()), n = {ArrowRight:(i + 1) % 5, ArrowLeft:(i + 4) % 5, Home:0, End:4}[e.key];
    if (n === undefined) return;
    e.preventDefault();
    go(TABS[n]);
    tabBar.children[n].focus();
};
shade.addEventListener('click', e => {
    const b = e.target.closest?.('button,a');
    if (!b || b.disabled) return;
    const d = b.dataset;
    if ('back' in d) back();
    else if (d.tab) go(d.tab);
    else if (d.go) go(d.go);
    else if (d.metric) { ui.metric = d.metric; render(); window.scrollTo(0, 0); }
    else if (d.pick) { ui[d.pick] = d.pick === 'range' ? +d.v : d.v; render(); }
    else if (d.night) { const dates = sleepDates(), now = dates.includes(ui.date) ? ui.date : dates.at(-1); ui.date = dates[dates.indexOf(now) + +d.night] || now; setTitle(); render(); }
    else if (d.axis) { lane(d.axis); wave[d.axis] = Math.max(1, wave[d.axis]) + 1; fillLive(); }
    else if (d.reps) { if (repCount() + +d.reps >= 0) ui.reps += +d.reps; fillLive(); }
    else if ('breathe' in d) breathe();
    else if (d.step) { const [i, side, by] = d.step.split(','); moveTime(+i, side, +by); render(); }
    else if (d.open) { ui.draft.open = ui.draft.open === +d.open ? -1 : +d.open; render(); }
    else if (d.drop) { ui.draft.list[+d.drop].gone = true; ui.draft.open = -1; render(); }
    else if ('nap' in d) { addNap(); render(); }
    else if ('discard' in d) { ui.draft = null; render(); }
    else if ('all' in d) { ui.open.all = true; render(); }
    // Links reach native code on their own. Show the screen that will answer.
    else if (d.start) setTimeout(() => go('live'), 0);
    else if ('saved' in d) { ui.saved = {t:secs(), date:ui.draft.date, sig:signature(sleepDay(ui.draft.date))}; setTimeout(() => { ui.draft = null; back(); }, 0); }
    else if (d.answer) { ui.answered[d.answer] = secs(); setTimeout(render, 0); }
    else if ('set' in d) {
        // The count clears once the app has saved this set, not before.
        if (saving && recent(saving.t, 10)) return e.preventDefault();
        saving = {t:secs(), sets:(openWorkout()?.sets || []).length, reps:repCount()};
    }
});
view.addEventListener('toggle', e => { if (e.target.dataset?.k) ui.open[e.target.dataset.k] = e.target.open; }, true);
el('partBack').onclick = back;
el('partActions').onclick = e => { const t = e.target.closest('[data-theme-pick]')?.dataset.themePick; if (t) { ui.theme = t; theme(); partActions(); } };
let width = innerWidth;
window.addEventListener('resize', () => { if (innerWidth !== width) { width = innerWidth; touching = false; view.textContent = ''; render(); } });

/* ---------- data arriving ---------- */
window.strapNative = state => {
    if (!state || typeof state !== 'object') return false;
    native = state;
    if (typeof state.paired === 'boolean') macPaired = state.paired;
    partActions();
    setTitle();
    render();
    return true;
};
window.strapView = v => {
    if (!v || typeof v.view !== 'string' || !valid(v.asOf) || !/^(day|workouts|night:\d{4}-\d\d-\d\d|workout:\d{1,12})$/.test(v.view)) return false;
    if (views[v.view] && v.asOf < views[v.view].asOf && recent(views[v.view].asOf, 86400)) return false;
    views[v.view] = {...v, got:secs()};
    // Keep the nights and workouts opened last, not every one ever opened.
    const old = Object.keys(views).filter(k => k.includes(':')).sort((a, b) => views[b].got - views[a].got).slice(20);
    for (const k of old) delete views[k];
    setTitle();
    render();
    return true;
};
let lastWorkout = null, saving = null;
function settle() {
    if (localData && !localData.storageHidden) storage = localData;
    const w = openWorkout(), id = w?.id ?? null;
    if (id !== lastWorkout) {
        reps = null; ui.reps = 0; saving = null;
        // Finished here or closed elsewhere. Show the result in its place.
        if (!w && lastWorkout !== null && route()[0] === 'live') {
            ui.stack = ['exercise', 'session:' + lastWorkout];
            delete views.workouts;
            enter();
        }
        lastWorkout = id;
    } else if (saving && (w?.sets || []).length > saving.sets) {
        // Keep repetitions counted after the tap for the next set.
        ui.reps -= saving.reps;
        saving = null;
    }
    setTitle();
}
// Every existing entry point keeps its checks and its answer. The new
// screens repaint afterwards from the state it accepted.
let queued = false;
const soon = () => { if (!queued) { queued = true; queueMicrotask(() => {
    queued = false;
    try { settle(); } catch (error) { console.error(error); }
    render();
}); } };
for (const name of ['strapLocal','strapUpdate','strapDirect','strapStatus','strapRecorderStatus','strapSummaryFailure','strapChart']) {
    const inner = window[name];
    window[name] = (...args) => { const result = inner(...args); soon(); return result; };
}
for (const name of ['strapPulse','strapBattery','strapSensors','strapBurst']) {
    const inner = window[name];
    window[name] = (...args) => {
        const result = inner(...args);
        if (result && name === 'strapBurst') countReps(args[0]);
        if (result && !part() && !document.hidden) fillLive();
        return result;
    };
}
// Nothing is drawn while the page is hidden, so catch up on return.
document.addEventListener('visibilitychange', () => { if (!document.hidden) soon(); });
let slow = 0;
window.strapTick = () => {
    if (part()) return;
    setTitle();
    if (++slow % 30 === 0) render();
    else fillLive();
};
theme();
enter();
