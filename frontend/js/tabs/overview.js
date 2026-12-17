/**
 * Вкладка «Огляд» — головний екран демонстрації:
 * генератор (лог. слайдер 10..5000), тіньовий читач, KPI, живі графіки з /metrics/live,
 * перевірка вимоги «latency < 100 мс при ≥ 10 RPS», останні пошукові запити.
 */
(() => {
    const MIN = 10, MAX = 5000, LOGR = Math.log(MAX / MIN);
    const toSpeed = s => Math.round(MIN * Math.exp(s / 1000 * LOGR));
    const toSlider = v => Math.round(Math.log(Math.max(MIN, Math.min(MAX, v)) / MIN) / LOGR * 1000);
    let speedTouched = 0, shadowTouched = 0, recentOrigin = 'user';
    let metrics = null, stats = null;

    const SRC = {
        redis: { label: 'Redis (кеш)', color: '--s-redis' },
        elastic: { label: 'Elasticsearch', color: '--s-elastic' },
        mongo: { label: 'MongoDB', color: '--s-mongo' },
        neo4j: { label: 'Neo4j', color: '--s-neo4j' },
    };

    // ------------------------------------------------------------ генератор
    function setSpeedUI(v, fromServer) {
        if (fromServer && Date.now() - speedTouched < 3000) return;
        $('speed-slider').value = toSlider(v);
        if (document.activeElement !== $('speed-input')) $('speed-input').value = v;
        $$('#speed-presets button').forEach(b => b.classList.toggle('on', +b.dataset.v === +v));
    }
    const sendSpeed = debounce(async v => {
        try { await api.setSpeed(v); App.kickGen(); } catch (e) { toast('Швидкість: ' + errorShort(e), 'bad'); }
    }, 250);
    function userSpeed(v) {
        v = Math.max(MIN, Math.min(MAX, Math.round(v) || MIN));
        speedTouched = Date.now();
        setSpeedUI(v);
        speedTouched = Date.now();
        sendSpeed(v);
    }

    function renderGen(g) {
        if (!g || g._error) {
            $('gen-state').className = 'state-big paused';
            $('gen-state').textContent = g ? errorShort(g._error) : '—';
            return;
        }
        const st = $('gen-state');
        if (g.running && g.paused_reason) { st.className = 'state-big paused'; st.textContent = '⏸ Пауза'; }
        else if (g.running) { st.className = 'state-big running'; st.textContent = '● Працює'; }
        else { st.className = 'state-big stopped'; st.textContent = 'Зупинено'; }
        $('gen-paused').hidden = !g.paused_reason;
        $('gen-paused').textContent = g.paused_reason ? '⚠ Пауза: ' + g.paused_reason : '';
        $('btn-start').disabled = !!g.running;
        $('btn-stop').disabled = !g.running;
        $('gen-speed').textContent = fmt.int(g.speed) + ' зап/с';
        $('gen-loaded').textContent = fmt.int(g.total_loaded);
        $('gen-offset').textContent = g.offset != null ? `${fmt.int(g.offset)} · цикл ${g.cycle ?? 0}` : '—';
        $('gen-error').textContent = g.error || '—';
        $('gen-error').style.color = g.error ? 'var(--bad)' : '';
        setSpeedUI(g.speed, true);
    }

    // ------------------------------------------------------------ тіньовий читач
    function renderShadow(sh) {
        if (!sh) return;
        const b = $('shadow-state');
        b.className = 'badge ' + (sh.running ? 'good' : '');
        b.textContent = sh.running ? '● працює' : 'вимкнено';
        $('shadow-actual').textContent = sh.actual_rps != null ? fmt.num(sh.actual_rps) + ' / ' + fmt.int(sh.target_rps) + ' RPS' : '—';
        $('shadow-actual-rep').textContent = sh.actual_repeat_ratio != null ? fmt.pct(sh.actual_repeat_ratio) + ' (ціль ' + fmt.pct(sh.repeat_ratio, 0) + ')' : '—';
        if (Date.now() - shadowTouched > 3000) {
            const rps = sh.target_rps ?? sh.rps ?? 0;
            $('shadow-rps').value = rps; $('shadow-rps-val').textContent = rps;
            const rr = Math.round((sh.repeat_ratio || 0) * 100);
            $('shadow-rep').value = rr; $('shadow-rep-val').textContent = rr + '%';
            $$('#shadow-presets button').forEach(x => x.classList.toggle('on', +x.dataset.v === +rps));
        }
        if (sh.mix) $('shadow-mix').textContent = Object.entries(sh.mix).map(([k, v]) => `${k} ${Math.round(v * 100)}%`).join(' · ');
    }
    const sendShadow = debounce(async () => {
        try {
            const r = await api.setShadow(+$('shadow-rps').value, +$('shadow-rep').value / 100);
            renderShadow({ ...r, target_rps: r.rps });
        } catch (e) { toast('Тіньовий читач: ' + errorShort(e), 'bad'); }
    }, 300);

    // ------------------------------------------------------------ KPI
    const KPIS = [
        { id: 'k-mongo', label: 'Документів у MongoDB', sw: '--s-mongo', spark: 'mongo_rps' },
        { id: 'k-es', label: 'Документів у Elasticsearch', sw: '--s-elastic', spark: 'elastic_rps' },
        { id: 'k-neo', label: 'Вузлів у Neo4j', sw: '--s-neo4j', spark: 'neo4j_rps' },
        { id: 'k-write', label: 'Запис, зап/с (факт / ціль)', spark: 'write_rps' },
        { id: 'k-read', label: 'Читання, RPS', spark: 'read_rps' },
        { id: 'k-p95', label: 'Затримка p95', spark: 'p95_ms' },
        { id: 'k-hit', label: 'Cache hit rate', sw: '--s-redis', spark: 'cache_hit_rate' },
        { id: 'k-epoch', label: 'Епоха кешу / ключів' },
        { id: 'k-outbox', label: 'Outbox (ES + Neo4j)' },
        { id: 'k-proc', label: 'Процес API: CPU / RAM' },
        { id: 'k-errors', label: 'Помилки запису / читання', spark: 'errors' },
        { id: 'k-total', label: 'Записано генератором' },
    ];
    function buildKpis() {
        $('kpis').innerHTML = KPIS.map(k => `<div class="kpi" id="${k.id}"><div class="k-label">${k.sw ? `<i class="sw" style="background:var(${k.sw})"></i>` : ''}${esc(k.label)}</div><div class="k-value">—</div><div class="k-sub">&nbsp;</div>${k.spark ? '<div class="k-spark"></div>' : ''}</div>`).join('');
    }
    function setKpi(id, value, sub, cls = '') {
        const el = $(id); if (!el) return;
        el.className = 'kpi ' + cls;
        el.querySelector('.k-value').innerHTML = value;
        el.querySelector('.k-sub').textContent = sub || '\u00a0';
    }
    function renderKpis() {
        const m = metrics && !metrics._error ? metrics : null;
        const s = stats && !stats._error ? stats : null;
        const w = m?.write || {}, r = m?.read || {}, c = m?.cache || {}, p = m?.process || {};
        const ob = w.outbox || {};
        if (s) {
            setKpi('k-mongo', fmt.int(s.mongo_count), `+${fmt.num(w.per_db?.mongo?.rps ?? 0, 0)}/с · батч ${fmt.ms(w.per_db?.mongo?.batch_ms)}`);
            setKpi('k-es', fmt.int(s.elastic_count), `+${fmt.num(w.per_db?.elastic?.rps ?? 0, 0)}/с · відставання ${fmt.int(Math.max(0, s.mongo_count - s.elastic_count))}`,
                s.mongo_count - s.elastic_count > 5000 ? 'warn' : '');
            const nn = s.neo4j_nodes || {};
            const total = Object.values(nn).reduce((a, b) => a + (b || 0), 0);
            setKpi('k-neo', fmt.int(total), `P ${fmt.compact(nn.persons)} · E ${fmt.compact(nn.episodes)} · S ${fmt.compact(nn.shows)}`);
            // Компонент недоступний → лічильник 0 не означає «порожньо»
            const hc = (App.health && App.health.components) || {};
            [['mongo', 'k-mongo'], ['elastic', 'k-es'], ['neo4j', 'k-neo']].forEach(([c, id]) => {
                if (hc[c] && hc[c].up === false) setKpi(id, '—', `${COMPONENT_NAMES[c]} недоступний`, 'bad');
            });
        } else {
            const e = stats?._error;
            ['k-mongo', 'k-es', 'k-neo'].forEach(id => setKpi(id, '—', e ? errorShort(e) : '', e ? 'warn' : ''));
        }
        if (!m) {
            const e = metrics?._error;
            ['k-write', 'k-read', 'k-p95', 'k-hit', 'k-epoch', 'k-outbox', 'k-proc', 'k-errors', 'k-total'].forEach(id => setKpi(id, '—', e ? errorShort(e) : '', e ? 'warn' : ''));
            return;
        }
        $('gen-actual').textContent = w.running ? `${fmt.num(w.actual_rps, 0)} зап/с` : '—';
        const bp = w.backpressure;
        if (bp) {
            $('gen-bp').innerHTML = bp.active
                ? `<span class="badge warn">пригальмовано до ${fmt.int(bp.allowed_rps)} зап/с</span> <span class="small muted">${esc(bp.reason || '')}</span>`
                : `<span class="badge good">немає</span> <span class="small muted mono">запис батчу ${fmt.num(bp.cycle_ms_median, 0)} мс</span>`;
            if (document.activeElement !== $('bp-slo')) $('bp-slo').value = Math.round(bp.slo_ms);
        }
        const lowWrite = w.running && !w.paused_reason && w.target_rps && w.actual_rps < w.target_rps * 0.85;
        setKpi('k-write', `${fmt.num(w.actual_rps, 0)} <small>/ ${fmt.int(w.target_rps)}</small>`,
            w.paused_reason ? 'пауза: ' + w.paused_reason : w.running ? `виконання ${fmt.pct(w.target_rps ? w.actual_rps / w.target_rps : 0, 0)}` : 'генератор зупинено',
            w.paused_reason ? 'warn' : lowWrite ? 'warn' : w.running ? 'good' : '');
        setKpi('k-read', fmt.num(r.rps, 1), `помилок ${fmt.int(r.errors)} · вимога ≥ 10`, r.rps >= 10 ? 'good' : '');
        const p95ok = r.p95_ms != null && r.p95_ms < 100;
        setKpi('k-p95', fmt.ms(r.p95_ms), `p50 ${fmt.ms(r.p50_ms)} · p99 ${fmt.ms(r.p99_ms)}`, r.p95_ms == null ? '' : p95ok ? 'good' : 'bad');
        // Головне число — поточна частка (останнє вікно): під записом епоха кешу змінюється раз на 5 с, тож
        // повтор із іншої епохи — MISS. Накопичена з моменту старту Redis — у підписі.
        setKpi('k-hit', fmt.pct(c.recent_hit_rate != null ? c.recent_hit_rate : c.hit_rate),
            `за 10 с · за весь час ${fmt.pct(c.hit_rate)} (hits ${fmt.compact(c.hits)})`);
        setKpi('k-epoch', `v${fmt.int(c.epoch)} <small>/ ${fmt.int(c.keys)}</small>`, 'інвалідація: епоха ↑ при записі');
        const obTotal = (ob.elastic || 0) + (ob.neo4j || 0);
        const nr = ob.needs_resync || {};
        setKpi('k-outbox', fmt.int(obTotal), `ES ${fmt.int(ob.elastic)} · Neo4j ${fmt.int(ob.neo4j)}${nr.elastic || nr.neo4j ? ' · потрібен resync' : ''}`,
            nr.elastic || nr.neo4j ? 'bad' : obTotal > 0 ? 'warn' : 'good');
        setKpi('k-proc', `${fmt.num(p.cpu_percent, 0)}% <small>${fmt.int(p.rss_mb)} МБ</small>`, 'psutil · процес uvicorn');
        const pd = w.per_db || {};
        const werr = ['mongo', 'elastic', 'neo4j'].reduce((a, k) => a + (pd[k]?.errors || 0), 0);
        setKpi('k-errors', `${fmt.int(werr)} <small>/ ${fmt.int(r.errors)}</small>`, `M ${pd.mongo?.errors ?? 0} · ES ${pd.elastic?.errors ?? 0} · N ${pd.neo4j?.errors ?? 0}`, werr + (r.errors || 0) > 0 ? 'bad' : '');
        setKpi('k-total', fmt.int(w.total_written), w.running ? 'генератор працює' : 'генератор зупинено');

        // Спарклайни з серії
        const ser = m.series || [];
        for (const k of KPIS) {
            if (!k.spark) continue;
            const el = $(k.id).querySelector('.k-spark');
            const color = k.sw || (k.id === 'k-p95' ? (p95ok ? '--good-dot' : '--bad-dot') : '--accent');
            Charts.spark(el, ser.map(d => d[k.spark]), color, k.spark === 'cache_hit_rate' ? { min: 0, max: 1 } : {});
        }
    }

    // ------------------------------------------------------------ вимога + джерела
    function renderRequirement() {
        const m = metrics && !metrics._error ? metrics : null;
        const box = $('req-verdict');
        if (!m) { box.innerHTML = metrics?._error ? errorHtml(metrics._error, '', true) : '<div class="loading">…</div>'; return; }
        const r = m.read || {};
        let cls, txt, hint;
        if (!(r.rps >= 10)) { cls = 'warn'; txt = '◔ Недостатньо навантаження'; hint = 'Увімкніть тіньовий читач (≥ 10 RPS), щоб перевірити вимогу.'; }
        else if (r.p95_ms < 100) { cls = 'good'; txt = '✔ Вимогу виконано'; hint = 'p95 нижче порогу 100 мс при навантаженні ≥ 10 RPS.'; }
        else { cls = 'bad'; txt = '✘ Перевищено поріг'; hint = 'p95 ≥ 100 мс — подивіться графік затримки за джерелами.'; }
        box.innerHTML = `<div class="row" style="align-items:baseline;gap:14px">
            <div><div class="muted small">p95</div><div style="font-size:30px;font-weight:700;font-family:var(--mono);color:var(--${cls === 'warn' ? 'text' : cls})">${esc(fmt.ms(r.p95_ms))}</div></div>
            <div><div class="muted small">RPS</div><div style="font-size:30px;font-weight:700;font-family:var(--mono)">${esc(fmt.num(r.rps, 1))}</div></div>
            <span class="spacer"></span><span class="badge ${cls} big-badge">${txt}</span></div>
            <p class="caption" style="margin:6px 0 0">${esc(hint)}</p>`;
        const bs = r.by_source || {};
        const items = Object.keys(SRC).filter(k => bs[k]).map(k => ({
            label: SRC[k].label, value: bs[k].p50_ms || 0, color: SRC[k].color,
            html: `${esc(SRC[k].label)} <span class="faint mono small">×${fmt.compact(bs[k].count)}</span>`,
        }));
        Charts.hbars($('src-bars'), items, { fmt: v => fmt.ms(v) });
    }

    // ------------------------------------------------------------ графіки
    function renderCharts() {
        const m = metrics && !metrics._error ? metrics : null;
        const ser = (m && m.series) || [];
        const w = (m && m.write) || {};
        const pts = 120;
        Charts.line($('ch-write'), {
            data: ser, xKey: 'ts', points: pts, height: 210, yFmt: v => fmt.num(v, 0),
            series: [
                { key: 'mongo_rps', label: 'MongoDB', color: '--s-mongo' },
                { key: 'elastic_rps', label: 'Elasticsearch', color: '--s-elastic' },
                { key: 'neo4j_rps', label: 'Neo4j', color: '--s-neo4j' },
            ],
            thresholds: w.running ? [{ y: w.target_rps, label: `ціль ${w.target_rps}`, color: '--s-target' }]
                .concat(w.backpressure && w.backpressure.active ? [{ y: w.backpressure.allowed_rps, label: `backpressure ${w.backpressure.allowed_rps}`, color: '--s-neo4j' }] : []) : [],
        });
        Charts.line($('ch-latency'), {
            data: ser, xKey: 'ts', points: pts, height: 150, yFmt: v => fmt.ms(v),
            series: [
                { key: 'p50_ms', label: 'p50', color: '--s-mongo' },
                { key: 'p95_ms', label: 'p95', color: '--s-elastic' },
            ],
            thresholds: [{ y: 100, label: 'поріг 100 мс', color: '--s-threshold' }],
        });
        Charts.line($('ch-readrps'), {
            data: ser, xKey: 'ts', points: pts, height: 90, yFmt: v => fmt.num(v, 1),
            series: [{ key: 'read_rps', label: 'RPS читання', color: '--s-neo4j', area: true }],
            thresholds: [{ y: 10, label: 'мін. 10 RPS', color: '--s-target' }],
        });
        Charts.line($('ch-sources'), {
            data: ser, xKey: 'ts', points: pts, height: 230, yScale: 'log', yFmt: v => fmt.ms(v),
            tickFmt: v => v >= 1 ? String(v) : String(v),
            series: [
                { key: 'redis_p50_ms', label: 'Redis', color: '--s-redis' },
                { key: 'mongo_p50_ms', label: 'MongoDB', color: '--s-mongo' },
                { key: 'neo4j_p50_ms', label: 'Neo4j', color: '--s-neo4j' },
                { key: 'elastic_p50_ms', label: 'Elasticsearch', color: '--s-elastic' },
            ],
        });
        Charts.line($('ch-cache'), {
            data: ser.map(d => ({ ts: d.ts, hit: d.cache_hit_rate != null ? d.cache_hit_rate * 100 : null })),
            xKey: 'ts', points: pts, height: 230, yMax: 100, yFmt: v => fmt.num(v, 1) + '%', tickFmt: v => v + '%',
            series: [{ key: 'hit', label: 'hit rate', color: '--s-redis', area: true }],
        });
        for (const id of ['ch-write', 'ch-latency', 'ch-sources', 'ch-cache']) {
            $(id).classList.toggle('stale', !!(metrics && metrics._error));
        }
    }

    // ------------------------------------------------------------ останні запити
    async function pollRecent() {
        const box = $('recent-table');
        let list;
        try { list = await api.recentSearches(recentOrigin, 50); }
        catch (e) { box.innerHTML = errorHtml(e, '', true); return; }
        if (!list.length) { box.innerHTML = '<div class="empty">Запитів ще не було</div>'; return; }
        box.innerHTML = `<table class="tbl"><thead><tr><th>Час</th><th>Запит</th><th>Нормалізований ключ</th><th>Фільтри</th><th class="r">Знайдено</th><th>Статус</th><th>Джерело</th><th class="r">Час, мс</th>${recentOrigin === 'all' ? '<th>Хто</th>' : ''}</tr></thead><tbody>${
            list.map(q => `<tr data-go="search/${encodeURIComponent(q.query)}">
                <td class="mono">${esc(fmt.time(q.ts))}</td>
                <td class="ellip"><b>${esc(q.query)}</b></td>
                <td class="mono ellip">${esc(q.normalized)}</td>
                <td class="small muted">${esc(Object.entries(q.filters || {}).filter(([, v]) => v != null && v !== '').map(([k, v]) => `${k}=${v}`).join(', ') || '—')}</td>
                <td class="r mono">${fmt.int(q.total)}</td>
                <td>${statusBadge(q.status)}</td>
                <td>${sourceBadge(q.source)}</td>
                <td class="r mono">${esc(fmt.num(q.took_ms, q.took_ms < 10 ? 2 : 1))}</td>
                ${recentOrigin === 'all' ? `<td><span class="badge">${q.origin === 'shadow' ? 'тіньовий' : 'користувач'}</span></td>` : ''}
            </tr>`).join('')}</tbody></table>`;
    }

    async function pollMetrics() {
        try { metrics = await api.metricsLive(); } catch (e) { metrics = { ...(metrics && !metrics._error ? metrics : {}), _error: e }; }
        renderKpis(); renderRequirement(); renderCharts();
        if (metrics && metrics.shadow) renderShadow(metrics.shadow);
    }
    async function pollStats() {
        try { stats = await api.getStats(); } catch (e) { stats = { _error: e }; }
        renderKpis();
    }

    App.register('overview', {
        init() {
            buildKpis();
            $('bp-slo-set').addEventListener('click', async () => {
                try { const r = await api.setBackpressureSlo(+$('bp-slo').value); toast(`SLO запису батчу: ${fmt.int(r.slo_ms)} мс`, 'good'); }
                catch (e) { toast('SLO: ' + errorShort(e), 'bad'); }
            });
            $('speed-ticks').innerHTML = [10, 50, 100, 500, 1000, 5000].map(v => `<span style="left:${toSlider(v) / 10}%">${v}</span>`).join('');
            $('speed-slider').addEventListener('input', e => { const v = toSpeed(+e.target.value); speedTouched = Date.now(); $('speed-input').value = v; sendSpeed(v); $$('#speed-presets button').forEach(b => b.classList.toggle('on', +b.dataset.v === v)); });
            $('speed-input').addEventListener('change', e => userSpeed(+e.target.value));
            $('speed-input').addEventListener('keydown', e => { if (e.key === 'Enter') userSpeed(+e.target.value); });
            $('speed-presets').addEventListener('click', e => { const b = e.target.closest('button'); if (b) userSpeed(+b.dataset.v); });
            const act = (fn, msg) => async () => {
                try { await fn(); toast(msg, 'good'); } catch (e) { toast(errorShort(e) || 'помилка', 'bad'); }
                App.kickGen();
            };
            $('btn-start').addEventListener('click', act(async () => { await api.setSpeed(toSpeed(+$('speed-slider').value)); await api.startGenerator(); }, 'Генератор запущено'));
            $('btn-stop').addEventListener('click', act(() => api.stopGenerator(), 'Генератор зупинено'));
            $('btn-reset').addEventListener('click', () => {
                if (!confirm('Скинути дані? Буде очищено MongoDB, Elasticsearch, Neo4j та кеш Redis.')) return;
                act(() => api.resetData(), 'Дані очищено')();
            });

            $('shadow-rps').addEventListener('input', e => { shadowTouched = Date.now(); $('shadow-rps-val').textContent = e.target.value; sendShadow(); });
            $('shadow-rep').addEventListener('input', e => { shadowTouched = Date.now(); $('shadow-rep-val').textContent = e.target.value + '%'; sendShadow(); });
            $('shadow-presets').addEventListener('click', e => {
                const b = e.target.closest('button'); if (!b) return;
                shadowTouched = Date.now();
                $('shadow-rps').value = b.dataset.v; $('shadow-rps-val').textContent = b.dataset.v;
                $$('#shadow-presets button').forEach(x => x.classList.toggle('on', x === b));
                sendShadow();
            });
            api.getShadow().then(sh => renderShadow({ ...sh, target_rps: sh.rps })).catch(() => {});

            $('recent-origin').addEventListener('click', e => {
                const b = e.target.closest('button'); if (!b) return;
                recentOrigin = b.dataset.v;
                $$('#recent-origin button').forEach(x => x.classList.toggle('on', x === b));
                recentTask.kick();
            });
            App.on('gen', g => { if (App.currentTab === 'overview') renderGen(g); });
            if (App.gen) renderGen(App.gen);
        },
        show() { if (App.gen) renderGen(App.gen); },
    });

    Poller.add('metrics', pollMetrics, 1000, { tab: 'overview' });
    Poller.add('stats', pollStats, 1500, { tab: 'overview' });
    const recentTask = Poller.add('recent', pollRecent, 2000, { tab: 'overview' });
})();

function statusBadge(s) {
    const cls = s === 'Знайдено' ? 'good' : s === 'Помилка' ? 'bad' : '';
    return `<span class="badge ${cls}">${esc(s || '—')}</span>`;
}
function sourceBadge(src) {
    if (src === 'redis') return '<span class="badge redis">Redis</span>';
    if (src === 'elastic') return '<span class="badge elastic">ES</span>';
    if (src === 'mongo-fallback') return '<span class="badge warn">Mongo fallback</span>';
    return `<span class="badge">${esc(src || '—')}</span>`;
}
