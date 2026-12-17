/**
 * Мінімальні SVG-графіки без зовнішніх бібліотек (UI має працювати офлайн на захисті).
 *   Charts.line(el, opts)     — часовий ряд з кількома серіями, легендою, порогами та tooltip-перехрестям
 *   Charts.bars(el, items, o) — вертикальні стовпці з підписами та tooltip
 *   Charts.hbars(el, items, o)— горизонтальні смуги (HTML)
 *   Charts.spark(el, values, color) — спарклайн для KPI-плиток
 * Кольори задаються CSS-змінними (style="stroke:var(--s-mongo)"), тож тема перемикається без перерендеру.
 */
const Charts = (() => {
    const NS = 'http://www.w3.org/2000/svg';
    const registry = new Set();

    function niceStep(range, count) {
        const raw = range / Math.max(1, count);
        const p = Math.pow(10, Math.floor(Math.log10(raw || 1)));
        const n = raw / p;
        return (n < 1.5 ? 1 : n < 3 ? 2 : n < 7 ? 5 : 10) * p;
    }
    function niceMax(v) {
        if (!(v > 0)) return 1;
        const step = niceStep(v, 4);
        return Math.ceil(v / step) * step;
    }
    const shortNum = v => {
        const a = Math.abs(v);
        if (a >= 1e6) return (v / 1e6).toFixed(a % 1e6 ? 1 : 0) + 'M';
        if (a >= 1e3) return (v / 1e3).toFixed(a % 1e3 ? 1 : 0) + 'k';
        if (a > 0 && a < 1) return String(+v.toFixed(2));
        return String(+v.toFixed(1));
    };
    const cssv = c => c.startsWith('--') ? `var(${c})` : c;

    function tooltipEl(container) {
        let t = container.querySelector(':scope > .tooltip');
        if (!t) { t = document.createElement('div'); t.className = 'tooltip'; t.hidden = true; container.appendChild(t); }
        return t;
    }
    function placeTooltip(container, tip, px, py) {
        const cw = container.clientWidth;
        tip.hidden = false;
        const w = tip.offsetWidth, h = tip.offsetHeight;
        let x = px + 14; if (x + w > cw) x = px - w - 14; if (x < 0) x = 0;
        let y = py - h / 2; if (y < -10) y = -10;
        tip.style.left = x + 'px'; tip.style.top = y + 'px';
    }
    function tipRows(tip, head, rows) { // rows: [{color, label, value, dash}]
        tip.replaceChildren();
        const hd = document.createElement('div'); hd.className = 't-head'; hd.textContent = head; tip.appendChild(hd);
        for (const r of rows) {
            const row = document.createElement('div'); row.className = 't-row';
            const k = document.createElement('i'); k.className = 'k'; k.style.borderTopColor = cssv(r.color);
            if (r.dash) k.style.borderTopStyle = 'dashed';
            const b = document.createElement('b'); b.textContent = r.value;
            const s = document.createElement('span'); s.textContent = r.label;
            row.append(k, b, s); tip.appendChild(row);
        }
    }

    function legendHtml(series, values) {
        return series.map((s, i) => `<span class="li"><i class="${s.bar ? 'key-box' : 'key-line' + (s.dash ? ' dash' : '')}" style="${s.bar ? 'background' : 'border-top-color'}:${cssv(s.color)}"></i>${esc(s.label)}${values && values[i] != null ? ` <span class="lv">${esc(values[i])}</span>` : ''}</span>`).join('');
    }

    // ------------------------------------------------------------------ line
    function line(el, opts) {
        let st = el._chart;
        if (!st) {
            st = el._chart = { hover: null };
            el.classList.add('chart');
            el.innerHTML = '<div class="legend"></div><svg></svg>';
            const svg = el.querySelector('svg');
            svg.addEventListener('pointermove', e => { const r = svg.getBoundingClientRect(); st.hover = e.clientX - r.left; drawHover(el); });
            svg.addEventListener('pointerleave', () => { st.hover = null; drawHover(el); });
            registry.add(el);
        }
        st.opts = opts;
        st.kind = 'line';
        renderLine(el);
    }

    function renderLine(el) {
        const st = el._chart, o = st.opts;
        const data = o.data || [];
        const H = o.height || 190;
        const W = Math.max(200, el.clientWidth || 600);
        const pad = { l: 44, r: 12, t: 14, b: 22 };
        const svg = el.querySelector('svg');
        svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
        svg.setAttribute('height', H);
        const iw = W - pad.l - pad.r, ih = H - pad.t - pad.b;
        const log = o.yScale === 'log';

        // Легенда з останніми значеннями
        const last = data[data.length - 1] || {};
        const lv = o.series.map(s => last[s.key] != null ? (o.yFmt || shortNum)(last[s.key]) : null);
        el.querySelector('.legend').innerHTML = legendHtml(o.series, o.legendValues === false ? null : lv)
            + (o.thresholds || []).map(t => `<span class="li"><i class="key-line dash" style="border-top-color:${cssv(t.color)}"></i>${esc(t.label)}</span>`).join('');

        // Масштаби
        let ymax = o.yMax || 0, ymin = log ? Infinity : 0;
        for (const d of data) for (const s of o.series) {
            const v = d[s.key];
            if (v == null || isNaN(v)) continue;
            if (v > ymax && !o.yMax) ymax = v;
            if (log && v > 0 && v < ymin) ymin = v;
        }
        for (const t of o.thresholds || []) if (!o.yMax && t.y * 1.15 > ymax) ymax = t.y * 1.15;
        let ticks, y;
        if (log) {
            const lo = Math.pow(10, Math.floor(Math.log10(Math.min(isFinite(ymin) ? ymin : 0.1, 1))));
            const hi = Math.pow(10, Math.ceil(Math.log10(Math.max(ymax, lo * 10))));
            ticks = []; for (let v = lo; v <= hi * 1.001; v *= 10) ticks.push(v);
            y = v => pad.t + ih - (Math.log10(Math.max(v, lo)) - Math.log10(lo)) / (Math.log10(hi) - Math.log10(lo)) * ih;
        } else {
            const tc = H < 120 ? 2 : 4;
            ymax = Math.ceil(ymax / niceStep(ymax, tc)) * niceStep(ymax, tc) || 1;
            const step = niceStep(ymax, tc);
            ticks = []; for (let v = 0; v <= ymax + step / 2; v += step) ticks.push(v);
            y = v => pad.t + ih - (v / ymax) * ih;
        }
        const n = data.length;
        const span = o.points || Math.max(n, 2);
        const x = i => pad.l + (span <= 1 ? 0 : (i + (span - n)) / (span - 1) * iw);
        st.geom = { x, y, pad, iw, ih, W, H, n };

        let s = '';
        for (const t of ticks) {
            const yy = y(t).toFixed(1);
            s += `<line x1="${pad.l}" x2="${W - pad.r}" y1="${yy}" y2="${yy}" style="stroke:var(--grid)" stroke-width="1"/>`;
            s += `<text class="tick-text" x="${pad.l - 6}" y="${+yy + 3.5}" text-anchor="end">${esc((o.tickFmt || shortNum)(t))}</text>`;
        }
        s += `<line x1="${pad.l}" x2="${W - pad.r}" y1="${pad.t + ih}" y2="${pad.t + ih}" style="stroke:var(--axis)"/>`;
        // Підписи осі X: «−120 с … зараз» — фіксовані позиції у вікні з `span` точок (1 точка = 1 с)
        if (n > 1 && o.xKey) {
            const secs = [span, span * 0.75, span * 0.5, span * 0.25, 0].map(Math.round);
            secs.forEach((a, j) => {
                const k = Math.min(a, span - 1);
                const label = a === 0 ? 'зараз' : `−${a} с`;
                s += `<text x="${x(n - 1 - k).toFixed(1)}" y="${H - 6}" text-anchor="${j === 0 ? 'start' : j === secs.length - 1 ? 'end' : 'middle'}">${label}</text>`;
            });
        }
        for (const t of o.thresholds || []) {
            const yy = y(t.y).toFixed(1);
            s += `<line x1="${pad.l}" x2="${W - pad.r}" y1="${yy}" y2="${yy}" style="stroke:${cssv(t.color)}" stroke-width="1.5" stroke-dasharray="6 4"/>`;
            s += `<text x="${W - pad.r - 2}" y="${+yy - 4}" text-anchor="end" style="fill:${cssv(t.color)}">${esc(t.label)}</text>`;
        }
        for (const ser of o.series) {
            let dpath = '', pen = false;
            for (let i = 0; i < n; i++) {
                const v = data[i][ser.key];
                if (v == null || isNaN(v) || (log && v <= 0)) { pen = false; continue; }
                dpath += (pen ? 'L' : 'M') + x(i).toFixed(1) + ' ' + y(v).toFixed(1);
                pen = true;
            }
            if (ser.area && dpath) {
                s += `<path d="${dpath}L${x(n - 1).toFixed(1)} ${pad.t + ih}L${x(0).toFixed(1)} ${pad.t + ih}Z" style="fill:${cssv(ser.color)};opacity:.08"/>`;
            }
            s += `<path d="${dpath}" fill="none" style="stroke:${cssv(ser.color)}" stroke-width="${ser.width || 2}" stroke-linejoin="round" stroke-linecap="round" ${ser.dash ? 'stroke-dasharray="5 4"' : ''}/>`;
        }
        if (!n) s += `<text x="${pad.l + iw / 2}" y="${pad.t + ih / 2}" text-anchor="middle">немає даних</text>`;
        s += '<g class="hover-layer"></g>';
        svg.innerHTML = s;
        drawHover(el);
    }

    function drawHover(el) {
        const st = el._chart, o = st.opts, g = st.geom;
        if (!g) return;
        const layer = el.querySelector('.hover-layer');
        const tip = tooltipEl(el);
        const data = o.data || [];
        if (st.hover == null || !data.length || !layer) { if (layer) layer.innerHTML = ''; tip.hidden = true; return; }
        let best = 0, bd = Infinity;
        for (let i = 0; i < data.length; i++) { const d = Math.abs(g.x(i) - st.hover); if (d < bd) { bd = d; best = i; } }
        const d = data[best], xx = g.x(best);
        let s = `<line x1="${xx}" x2="${xx}" y1="${g.pad.t}" y2="${g.pad.t + g.ih}" style="stroke:var(--axis)" stroke-width="1"/>`;
        const rows = [];
        for (const ser of o.series) {
            const v = d[ser.key];
            if (v == null || isNaN(v)) continue;
            s += `<circle cx="${xx}" cy="${g.y(v)}" r="4" style="fill:${cssv(ser.color)};stroke:var(--surface)" stroke-width="2"/>`;
            rows.push({ color: ser.color, label: ser.label, value: (o.yFmt || shortNum)(v), dash: ser.dash });
        }
        layer.innerHTML = s;
        const head = o.xKey && d[o.xKey] ? fmt.time(d[o.xKey]) : '#' + best;
        tipRows(tip, head, rows);
        const svg = el.querySelector('svg');
        placeTooltip(el, tip, xx * (svg.clientWidth / g.W), svg.offsetTop + g.pad.t + 20);
    }

    // ------------------------------------------------------------------ bars
    function bars(el, items, opts = {}) {
        el._chart = { kind: 'bars', items, opts };
        el.classList.add('chart');
        registry.add(el);
        renderBars(el);
    }
    function renderBars(el) {
        const { items, opts } = el._chart;
        const H = opts.height || 180;
        const W = Math.max(160, el.clientWidth || 400);
        const pad = { l: 40, r: 8, t: 18, b: 34 };
        const iw = W - pad.l - pad.r, ih = H - pad.t - pad.b;
        const max = niceMax(Math.max(0, ...items.map(i => i.value || 0)));
        const step = niceStep(max, 4);
        const bw = Math.min(56, iw / Math.max(1, items.length) * 0.62);
        const gap = iw / Math.max(1, items.length);
        let s = '';
        for (let v = 0; v <= max + step / 2; v += step) {
            const yy = pad.t + ih - v / max * ih;
            s += `<line x1="${pad.l}" x2="${W - pad.r}" y1="${yy}" y2="${yy}" style="stroke:var(--grid)"/>`;
            s += `<text class="tick-text" x="${pad.l - 6}" y="${yy + 3.5}" text-anchor="end">${shortNum(v)}</text>`;
        }
        items.forEach((it, i) => {
            const h = Math.max(1, (it.value || 0) / max * ih);
            const cx = pad.l + gap * i + gap / 2;
            const yy = pad.t + ih - h;
            const r = Math.min(4, bw / 2, h);
            // Заокруглений верх, плаский низ (прив'язка до базової лінії)
            s += `<g class="bar" data-i="${i}"><rect x="${cx - gap / 2}" y="${pad.t}" width="${gap}" height="${ih}" fill="transparent"/>`;
            s += `<path d="M${cx - bw / 2} ${pad.t + ih}V${yy + r}Q${cx - bw / 2} ${yy} ${cx - bw / 2 + r} ${yy}H${cx + bw / 2 - r}Q${cx + bw / 2} ${yy} ${cx + bw / 2} ${yy + r}V${pad.t + ih}Z" style="fill:${cssv(it.color || '--accent')}"/>`;
            s += `<text x="${cx}" y="${yy - 5}" text-anchor="middle" style="fill:var(--text);font-family:var(--mono)">${esc(opts.fmt ? opts.fmt(it.value) : shortNum(it.value || 0))}</text>`;
            s += `<text x="${cx}" y="${H - pad.b + 15}" text-anchor="middle">${esc(it.label)}</text></g>`;
        });
        s += `<line x1="${pad.l}" x2="${W - pad.r}" y1="${pad.t + ih}" y2="${pad.t + ih}" style="stroke:var(--axis)"/>`;
        el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" height="${H}">${s}</svg>`;
        const tip = tooltipEl(el);
        el.querySelectorAll('.bar').forEach(b => {
            b.addEventListener('pointermove', e => {
                const it = items[+b.dataset.i];
                tipRows(tip, it.label, [{ color: it.color || '--accent', label: it.tipLabel || opts.label || '', value: opts.fmt ? opts.fmt(it.value) : fmt.int(it.value) }].concat(it.extra || []));
                const r = el.getBoundingClientRect();
                placeTooltip(el, tip, e.clientX - r.left, e.clientY - r.top);
                b.style.opacity = .85;
            });
            b.addEventListener('pointerleave', () => { tip.hidden = true; b.style.opacity = 1; });
        });
    }

    // ------------------------------------------------------------------ hbars
    function hbars(el, items, opts = {}) {
        const max = opts.max || Math.max(1e-9, ...items.map(i => i.value || 0));
        el.innerHTML = `<div class="hbars${opts.compact ? ' compact' : ''}">${items.map(it => `
            <div class="hbar" title="${esc(it.label)}: ${esc(opts.fmt ? opts.fmt(it.value) : fmt.int(it.value))}">
              <span class="hl">${it.html || esc(it.label)}</span>
              <div class="track"><div class="fill" style="width:${Math.max(0.5, (it.value || 0) / max * 100).toFixed(2)}%;background:${cssv(it.color || opts.color || '--accent')}"></div></div>
              <span class="hv">${esc(opts.fmt ? opts.fmt(it.value) : fmt.int(it.value))}</span>
            </div>`).join('') || '<div class="empty">немає даних</div>'}</div>`;
    }

    // ------------------------------------------------------------------ spark
    function spark(el, values, color = '--accent', opts = {}) {
        const W = Math.max(60, el.clientWidth || 120), H = el.clientHeight || 26;
        const vals = values.filter(v => v != null && !isNaN(v));
        if (vals.length < 2) { el.innerHTML = ''; return; }
        const max = opts.max != null ? opts.max : Math.max(...vals) || 1;
        const min = opts.min != null ? opts.min : Math.min(0, ...vals);
        const n = values.length;
        let d = '', pen = false;
        values.forEach((v, i) => {
            if (v == null || isNaN(v)) { pen = false; return; }
            const xx = i / (n - 1) * W, yy = H - 2 - (v - min) / ((max - min) || 1) * (H - 4);
            d += (pen ? 'L' : 'M') + xx.toFixed(1) + ' ' + yy.toFixed(1); pen = true;
        });
        el.innerHTML = `<svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}" preserveAspectRatio="none"><path d="${d}L${W} ${H}L0 ${H}Z" style="fill:${cssv(color)};opacity:.1"/><path d="${d}" fill="none" style="stroke:${cssv(color)}" stroke-width="1.5" vector-effect="non-scaling-stroke"/></svg>`;
    }

    function rerenderAll() {
        for (const el of registry) {
            if (!el.isConnected) { registry.delete(el); continue; }
            if (!el.offsetParent) continue;
            if (el._chart.kind === 'line') renderLine(el);
            else if (el._chart.kind === 'bars') renderBars(el);
        }
    }
    window.addEventListener('resize', debounce(rerenderAll, 150));

    return { line, bars, hbars, spark, rerenderAll, legendHtml, shortNum };
})();
