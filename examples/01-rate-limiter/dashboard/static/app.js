// Token Bucket Visualizer — connects SSE events from the limiter to a live
// SVG bucket animation, two Chart.js charts, and a scrolling event log.

const SVG_TOP = 20;        // y of the top of the bucket interior
const SVG_BOTTOM = 290;    // y of the bottom of the bucket interior
const SVG_HEIGHT = SVG_BOTTOM - SVG_TOP;
const LOG_MAX = 50;
const RATE_WINDOW_S = 30;
const REFILL_VISUAL_TICK_MS = 100;

const els = {
    cfgBucket: document.getElementById('cfg-bucket'),
    cfgRefill: document.getElementById('cfg-refill'),
    sseStatus: document.getElementById('sse-status'),
    bucketFill: document.getElementById('bucket-fill'),
    bucketTicks: document.getElementById('bucket-ticks'),
    readoutCurrent: document.getElementById('readout-current'),
    readoutCap: document.getElementById('readout-cap'),
    flyLayer: document.getElementById('fly-layer'),
    log: document.getElementById('event-log'),
    buttons: {
        drain: document.getElementById('btn-drain'),
        burst: document.getElementById('btn-burst'),
        sustained: document.getElementById('btn-sustained'),
    },
};

let bucketSize = 20;
let refillPerSec = 5;
// Truth from the most recent SSE event. Between events the bucket silently
// refills in Redis, so we extrapolate forward client-side and re-sync on every
// new event.
let truthRemaining = bucketSize;
let truthAtMs = Date.now();

const counters = { byInstance: new Map(), perSecond: new Map() };
let instanceChart, rateChart;

// ---------- bucket animation ----------

function renderBucketFill(remaining) {
    const clamped = Math.max(0, Math.min(bucketSize, remaining));
    const ratio = bucketSize > 0 ? clamped / bucketSize : 0;
    const h = SVG_HEIGHT * ratio;
    els.bucketFill.setAttribute('y', SVG_BOTTOM - h);
    els.bucketFill.setAttribute('height', h);
    els.bucketFill.classList.toggle('empty', clamped < 1);
    els.readoutCurrent.textContent = clamped.toFixed(1);
    els.readoutCurrent.classList.toggle('empty', clamped < 1);
}

function setTruth(remaining) {
    truthRemaining = Math.max(0, Math.min(bucketSize, remaining));
    truthAtMs = Date.now();
    renderBucketFill(truthRemaining);
}

function tickRefill() {
    const elapsedTicks = Math.floor((Date.now() - truthAtMs) / REFILL_VISUAL_TICK_MS);
    const refillPerTick = refillPerSec * (REFILL_VISUAL_TICK_MS / 1000);
    const predicted = Math.min(bucketSize, truthRemaining + elapsedTicks * refillPerTick);
    renderBucketFill(predicted);
}

setInterval(tickRefill, REFILL_VISUAL_TICK_MS);

function renderTicks() {
    els.bucketTicks.innerHTML = '';
    const steps = Math.min(bucketSize, 10);
    for (let i = 1; i < steps; i++) {
        const y = SVG_BOTTOM - (SVG_HEIGHT * i / steps);
        const tick = document.createElementNS('http://www.w3.org/2000/svg', 'line');
        tick.setAttribute('x1', 25);
        tick.setAttribute('x2', 32);
        tick.setAttribute('y1', y);
        tick.setAttribute('y2', y);
        tick.setAttribute('stroke', '#3a414c');
        tick.setAttribute('stroke-width', 1);
        els.bucketTicks.appendChild(tick);
    }
}

function spawnFlyToken(kind) {
    const token = document.createElement('div');
    token.className = `fly-token ${kind}`;
    token.textContent = kind === 'accept' ? '✓' : '✗';
    // Anchor near the top of the bucket; randomize x slightly for variety.
    const stage = document.querySelector('.bucket-stage');
    const bucketEl = document.getElementById('bucket');
    const stageBox = stage.getBoundingClientRect();
    const bucketBox = bucketEl.getBoundingClientRect();
    const cx = bucketBox.left - stageBox.left + bucketBox.width / 2;
    const jitter = (Math.random() - 0.5) * 30;
    token.style.left = `${cx + jitter - 9}px`;
    token.style.top  = `${bucketBox.top - stageBox.top + 12}px`;
    els.flyLayer.appendChild(token);
    setTimeout(() => token.remove(), 1000);
}

// ---------- charts ----------

function initCharts() {
    Chart.defaults.color = '#8b949e';
    Chart.defaults.borderColor = '#2a313c';
    Chart.defaults.font.family = 'ui-monospace, SF Mono, Menlo, monospace';

    instanceChart = new Chart(document.getElementById('instance-chart'), {
        type: 'bar',
        data: { labels: [], datasets: [{
            label: 'requests',
            data: [],
            backgroundColor: '#58a6ff',
            borderRadius: 4,
        }]},
        options: {
            responsive: true, maintainAspectRatio: false, animation: false,
            indexAxis: 'y',
            plugins: { legend: { display: false } },
            scales: {
                x: { beginAtZero: true, ticks: { precision: 0 } },
                y: { ticks: { font: { size: 11 } } },
            },
        },
    });

    rateChart = new Chart(document.getElementById('rate-chart'), {
        type: 'line',
        data: {
            labels: [],
            datasets: [
                { label: '200', data: [], borderColor: '#3fb950', backgroundColor: 'transparent', tension: 0.3, pointRadius: 0 },
                { label: '429', data: [], borderColor: '#f85149', backgroundColor: 'transparent', tension: 0.3, pointRadius: 0 },
            ],
        },
        options: {
            responsive: true, maintainAspectRatio: false, animation: false,
            plugins: { legend: { position: 'bottom', labels: { boxWidth: 12 } } },
            scales: {
                x: { ticks: { maxTicksLimit: 6, font: { size: 10 } } },
                y: { beginAtZero: true, ticks: { precision: 0 } },
            },
        },
    });
}

function trackInstance(instance) {
    counters.byInstance.set(instance, (counters.byInstance.get(instance) || 0) + 1);
    const labels = [...counters.byInstance.keys()].sort();
    instanceChart.data.labels = labels;
    instanceChart.data.datasets[0].data = labels.map(l => counters.byInstance.get(l));
    instanceChart.update('none');
}

function trackRate(tsMs, status) {
    const sec = Math.floor(tsMs / 1000);
    const bucket = counters.perSecond.get(sec) || { s200: 0, s429: 0 };
    if (status === 200) bucket.s200++; else bucket.s429++;
    counters.perSecond.set(sec, bucket);
    renderRate();
}

function renderRate() {
    const now = Math.floor(Date.now() / 1000);
    const start = now - RATE_WINDOW_S + 1;
    // prune old buckets
    for (const k of counters.perSecond.keys()) {
        if (k < start) counters.perSecond.delete(k);
    }
    const labels = [], a = [], r = [];
    for (let s = start; s <= now; s++) {
        const b = counters.perSecond.get(s) || { s200: 0, s429: 0 };
        labels.push(new Date(s * 1000).toLocaleTimeString().slice(-5));
        a.push(b.s200); r.push(b.s429);
    }
    rateChart.data.labels = labels;
    rateChart.data.datasets[0].data = a;
    rateChart.data.datasets[1].data = r;
    rateChart.update('none');
}

// keep the rate chart's x-axis advancing even when no events arrive
setInterval(renderRate, 1000);

// ---------- log ----------

function appendLog(line, cls) {
    const div = document.createElement('div');
    div.className = `log-line ${cls}`;
    div.textContent = line;
    els.log.appendChild(div);
    while (els.log.childNodes.length > LOG_MAX) {
        els.log.removeChild(els.log.firstChild);
    }
    els.log.scrollTop = els.log.scrollHeight;
}

function fmtTs(tsMs) {
    const d = new Date(tsMs);
    return d.toLocaleTimeString() + '.' + String(d.getMilliseconds()).padStart(3, '0');
}

// ---------- SSE ----------

function setStatus(text, cls) {
    els.sseStatus.textContent = text;
    els.sseStatus.className = `status ${cls}`;
}

function handleEvent(evt) {
    if (evt.control) {
        if (evt.control === 'reset') {
            setTruth(bucketSize);
            counters.byInstance.clear();
            counters.perSecond.clear();
            instanceChart.data.labels = [];
            instanceChart.data.datasets[0].data = [];
            instanceChart.update('none');
            renderRate();
            appendLog(`${fmtTs(evt.ts_ms)}  reset bucket (deleted=${evt.deleted_keys ?? 0})`, 'ctrl');
        } else {
            appendLog(`${fmtTs(evt.ts_ms)}  ${evt.control} ${evt.scenario ?? ''}`.trim(), 'ctrl');
        }
        return;
    }

    // request decision event
    if (typeof evt.bucket_size === 'number' && evt.bucket_size !== bucketSize) {
        bucketSize = evt.bucket_size;
        els.cfgBucket.textContent = bucketSize;
        els.readoutCap.textContent = bucketSize;
        renderTicks();
    }
    if (typeof evt.refill_per_sec === 'number' && evt.refill_per_sec !== refillPerSec) {
        refillPerSec = evt.refill_per_sec;
        els.cfgRefill.textContent = refillPerSec;
    }

    setTruth(evt.remaining);
    spawnFlyToken(evt.status === 200 ? 'accept' : 'reject');
    trackInstance(evt.instance || 'unknown');
    trackRate(evt.ts_ms, evt.status);

    const tail = evt.status === 200
        ? `rem=${evt.remaining.toFixed(2)}`
        : `rem=${evt.remaining.toFixed(2)}  retry=${evt.retry_after_ms}ms`;
    appendLog(
        `${fmtTs(evt.ts_ms)}  ${evt.status}  ${(evt.instance || '').slice(0, 12).padEnd(12)}  ${tail}`,
        evt.status === 200 ? 's200' : 's429',
    );
}

function connectSSE() {
    const es = new EventSource('/events');
    es.addEventListener('hello', () => setStatus('connected', 'ok'));
    es.onopen = () => setStatus('connected', 'ok');
    es.onerror = () => setStatus('reconnecting…', 'err');
    es.onmessage = (m) => {
        try { handleEvent(JSON.parse(m.data)); }
        catch (e) { console.warn('bad event', m.data, e); }
    };
}

// ---------- buttons ----------

const SCENARIO_PATH = {
    single: '/demo/single',
    drain: '/demo/drain',
    burst:  '/demo/burst',
    sustained: '/demo/sustained',
    reset:  '/demo/reset',
};

function fmtRate(value) {
    return Number(value).toLocaleString(undefined, { maximumFractionDigits: 2 });
}

function setButtonCopy(btn, title, subtitle) {
    btn.innerHTML = `<span class="button-title">${title}</span><span class="button-subtitle">${subtitle}</span>`;
}

function updateScenarioButtonCopy(plan) {
    if (!plan) return;
    setButtonCopy(
        els.buttons.drain,
        'Drain then refill',
        `${plan.drain_count} requests now; then refill ${fmtRate(refillPerSec)}/s`,
    );
    setButtonCopy(
        els.buttons.burst,
        'Overflow capacity',
        `${plan.burst_count} now, then ${fmtRate(plan.burst_tail_rps)}/s for ${plan.burst_tail_duration}s`,
    );
    setButtonCopy(
        els.buttons.sustained,
        'Hold overload',
        `${fmtRate(plan.sustained_rps)} rps for ${plan.sustained_duration}s; limit is ${fmtRate(refillPerSec)}/s`,
    );
}

function wireButtons() {
    document.querySelectorAll('button[data-scenario]').forEach(btn => {
        btn.addEventListener('click', async () => {
            const name = btn.dataset.scenario;
            const path = SCENARIO_PATH[name];
            if (!path) return;
            btn.disabled = true;
            const original = btn.innerHTML;
            if (name !== 'single' && name !== 'reset') {
                btn.innerHTML = '<span class="button-title">Running scenario...</span><span class="button-subtitle">wait for events</span>';
            }
            try {
                const r = await fetch(path, { method: 'POST' });
                const data = await r.json().catch(() => ({}));
                if (data && data.ok === false && data.reason) {
                    appendLog(`${fmtTs(Date.now())}  scenario rejected: ${data.reason}`, 'ctrl');
                }
            } catch (e) {
                appendLog(`${fmtTs(Date.now())}  scenario error: ${e}`, 'ctrl');
            } finally {
                btn.disabled = false;
                btn.innerHTML = original;
            }
        });
    });
}

// ---------- bootstrap ----------

async function loadConfig() {
    try {
        const r = await fetch('/config');
        const cfg = await r.json();
        if (typeof cfg.bucket_size === 'number') bucketSize = cfg.bucket_size;
        if (typeof cfg.refill_per_sec === 'number') refillPerSec = cfg.refill_per_sec;
        updateScenarioButtonCopy(cfg.scenario_plan);
    } catch (e) {
        console.warn('config fetch failed', e);
    }
    els.cfgBucket.textContent = bucketSize;
    els.cfgRefill.textContent = refillPerSec;
    els.readoutCap.textContent = bucketSize;
    renderTicks();
    setTruth(bucketSize);
}

(async function main() {
    initCharts();
    wireButtons();
    await loadConfig();
    connectSSE();
})();
