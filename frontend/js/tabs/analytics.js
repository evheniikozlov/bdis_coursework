/**
 * Вкладка «Аналітика» — map-reduce по шардах, explain (targeted vs scatter-gather),
 * бенчмарк запису 1 шард vs 3 шарди, агрегації MongoDB.
 */
(() => {
    let metric = 'topics', benchN = 5000;
    const SHARD_COLORS = ['--s-mongo', '--s-elastic', '--s-neo4j', '--s-redis'];
    const label = k => metric === 'topics' || metric === 'duration' ? topicName(k) : k;

    /** Перетворює partial/result у список {label, value} залежно від метрики. */
    function toItems(obj, limit) {
        let items;
        if (metric === 'duration') {
            items = Object.entries(obj || {}).map(([k, v]) => ({ label: label(k), value: (v.avg != null ? v.avg : (v.sum / (v.count || 1))) / 60, n: v.count }));
        } else {
            items = Object.entries(obj || {}).map(([k, v]) => ({ label: label(k), value: v }));
        }
        if (metric === 'years') items.sort((a, b) => String(b.label).localeCompare(String(a.label)));
        else items.sort((a, b) => b.value - a.value);
        return limit ? items.slice(0, limit) : items;
    }
    const vfmt = () => metric === 'duration' ? (v => fmt.num(v, 1) + ' хв') : (v => fmt.int(v));

    async function runMR() {
        const box = $('mr-out');
        $('mr-go').disabled = true;
        box.classList.add('stale');
        if (!box.querySelector('.mr')) box.innerHTML = '<div class="loading">Виконується map на кожному шарді…</div>';
        let r;
        try { r = await api.mapreduce(metric); } catch (e) { box.classList.remove('stale'); box.innerHTML = errorHtml(e); $('mr-go').disabled = false; return; }
        $('mr-go').disabled = false;
        box.classList.remove('stale');
        const lim = metric === 'guests' ? 8 : 10;
        const maxMap = Math.max(...(r.map || []).map(m => m.took_ms || 0), 0);
        const ck = r.check || {};
        box.innerHTML = `<div class="row" style="margin-bottom:12px;gap:10px">
                <span class="badge info">метрика: ${esc(metric)}</span>
                <span class="badge">загалом ${esc(fmt.ms(r.total_ms))}</span>
                <span class="badge">найдовший map ${esc(fmt.ms(maxMap))}</span>
                <span class="badge">reduce ${esc(fmt.ms(r.reduce && r.reduce.took_ms))}</span>
                <span class="spacer"></span>
                <span class="small muted">Перевірка через mongos aggregate (${esc(fmt.ms(ck.mongos_aggregate_ms))}):</span>
                ${ck.equal ? '<span class="badge good big-badge">✔ результати збігаються</span>' : ck.equal === false ? '<span class="badge bad big-badge">✘ розбіжність</span>' : '<span class="badge">—</span>'}
            </div>
            <div class="mr">
                <div><div class="section-title" style="margin-top:0">MAP · паралельно на ${(r.map || []).length} шардах</div>
                <div class="mr-map">${(r.map || []).map((m, i) => `<div class="mr-col">
                    <div class="row"><span class="shard" style="color:var(${SHARD_COLORS[i % 4]})">${esc(m.shard)}</span><span class="spacer"></span><span class="badge ${m.read_from === 'SECONDARY' ? 'info' : 'good'}">${esc(m.read_from)}</span></div>
                    <div class="meta">${esc(m.host)}<br>документів: ${fmt.int(m.docs_scanned)}<br>час: ${esc(fmt.ms(m.took_ms))}</div>
                    <div id="mr-p-${i}"></div></div>`).join('')}</div></div>
                <div class="mr-arrow">➜</div>
                <div class="mr-reduce"><div class="section-title" style="margin-top:0">REDUCE · об'єднання часткових результатів</div>
                    <div class="small muted mono" style="margin-bottom:8px">${metric === 'duration' ? 'avg = Σsum / Σcount' : 'Σ по ключу'}${metric === 'guests' ? ' · топ-20' : ''}</div>
                    <div id="mr-reduce"></div></div>
            </div>`;
        (r.map || []).forEach((m, i) => Charts.hbars($('mr-p-' + i), toItems(m.partial, lim), { compact: true, color: SHARD_COLORS[i % 4], fmt: vfmt() }));
        Charts.hbars($('mr-reduce'), toItems(r.reduce && r.reduce.result, metric === 'guests' ? 20 : 15), { color: '--accent', fmt: vfmt() });
    }

    function explainCard(x, title, note) {
        const single = x.stage === 'SINGLE_SHARD';
        return `<div class="explain">
            <div class="row"><b>${title}</b><span class="spacer"></span><span class="badge ${single ? 'good' : 'warn'}">${single ? '1 шард' : (x.shards || []).length + ' шарди'}</span></div>
            <div class="small muted" style="margin:2px 0 8px">${note}</div>
            <div class="stage" style="color:var(--${single ? 'good' : 'warn'})">${esc(x.stage)}</div>
            <dl class="kv" style="margin-top:8px">
                <dt>Запит</dt><dd>${esc(JSON.stringify(x.query))}</dd>
                <dt>Шарди</dt><dd>${(x.shards || []).map(esc).join(', ')}</dd>
                <dt>Повернуто</dt><dd>${fmt.int(x.n_returned)}</dd>
                <dt>docsExamined</dt><dd>${fmt.int(x.docs_examined)}</dd>
                <dt>keysExamined</dt><dd>${fmt.int(x.keys_examined)}</dd>
                <dt>Індекс</dt><dd>${esc(x.index || 'COLLSCAN')}</dd>
                <dt>Час</dt><dd>${esc(fmt.ms(x.took_ms))}</dd>
            </dl>
            <details class="collapse"><summary>raw explain</summary><pre>${esc(JSON.stringify(x.raw, null, 2) || '—')}</pre></details>
        </div>`;
    }
    async function runExplain() {
        const box = $('ex-out');
        box.innerHTML = '<div class="loading">…</div>';
        const show = $('ex-show').value.trim() || 'show_0001', year = $('ex-year').value;
        const [a, b] = await Promise.allSettled([api.explain({ kind: 'targeted', show_id: show }), api.explain({ kind: 'scatter', year })]);
        box.innerHTML = (a.status === 'fulfilled' ? explainCard(a.value, 'Targeted', `<code>{show_id: "${esc(show)}"}</code> — ключ шардування в запиті`) : errorHtml(a.reason))
            + (b.status === 'fulfilled' ? explainCard(b.value, 'Scatter-gather', `<code>{year: ${esc(year)}}</code> — без ключа шардування`) : errorHtml(b.reason));
    }

    async function runBench() {
        const box = $('bench-out');
        $('bench-go').disabled = true;
        box.innerHTML = `<div class="loading">Вставка ${fmt.int(benchN)} документів у дві колекції… (може тривати кілька секунд)</div>`;
        let r;
        try { r = await api.shardWriteBench(benchN); } catch (e) { box.innerHTML = errorHtml(e); $('bench-go').disabled = false; return; }
        $('bench-go').disabled = false;
        box.innerHTML = `<div class="grid g-2" style="align-items:center">
                <div id="bench-bars"></div>
                <div><div class="muted small">Прискорення</div><div class="speedup">×${esc(fmt.num(r.speedup, 2))}</div>
                    <dl class="kv small" style="margin-top:6px">
                        <dt>1 шард</dt><dd>${esc(fmt.ms(r.single.took_ms))} · ${fmt.int(r.single.docs_per_sec)} док/с</dd>
                        <dt>3 шарди</dt><dd>${esc(fmt.ms(r.sharded.took_ms))} · ${fmt.int(r.sharded.docs_per_sec)} док/с</dd>
                        <dt>Колекції</dt><dd>${esc(r.single.collection)} / ${esc(r.sharded.collection)}</dd>
                    </dl></div>
            </div>
            <div class="section-title">Розподіл ${fmt.int(r.n)} документів по шардах (hashed key)</div><div id="bench-dist"></div>`;
        Charts.bars($('bench-bars'), [
            { label: `1 шард`, value: r.single.docs_per_sec, color: '--s-target', tipLabel: 'док/с' },
            { label: `${r.sharded.shards} шарди`, value: r.sharded.docs_per_sec, color: '--s-mongo', tipLabel: 'док/с' },
        ], { height: 170, label: 'док/с' });
        Charts.hbars($('bench-dist'), Object.entries(r.distribution || {}).map(([k, v], i) => ({ label: k, value: v, color: SHARD_COLORS[i % 4] })), {});
    }

    async function loadAgg() {
        const [t, d] = await Promise.allSettled([api.aggTopics(), api.aggDuration()]);
        if (t.status === 'fulfilled') {
            Charts.bars($('agg-topics'), Object.entries(t.value).sort((a, b) => b[1] - a[1]).map(([k, v]) => ({ label: topicName(k), value: v, color: '--s-mongo', tipLabel: 'епізодів' })), { height: 200 });
        } else $('agg-topics').innerHTML = errorHtml(t.reason);
        if (d.status === 'fulfilled') {
            Charts.hbars($('agg-duration'), Object.entries(d.value).sort((a, b) => b[1] - a[1]).map(([k, v]) => ({ label: topicName(k), value: v / 60, color: '--s-mongo' })), { fmt: v => fmt.num(v, 1) + ' хв' });
        } else $('agg-duration').innerHTML = errorHtml(d.reason);
    }

    App.register('analytics', {
        init() {
            for (const y of [2025, 2024, 2023]) $('ex-year').add(new Option(y, y));
            $('mr-metric').addEventListener('click', e => {
                const b = e.target.closest('button'); if (!b) return;
                metric = b.dataset.v;
                $$('#mr-metric button').forEach(x => x.classList.toggle('on', x === b));
                runMR();
            });
            $('mr-go').addEventListener('click', runMR);
            $('ex-go').addEventListener('click', runExplain);
            $('bench-n').addEventListener('click', e => {
                const b = e.target.closest('button'); if (!b) return;
                benchN = +b.dataset.v;
                $$('#bench-n button').forEach(x => x.classList.toggle('on', x === b));
            });
            $('bench-go').addEventListener('click', runBench);
            $('agg-go').addEventListener('click', loadAgg);
            loadAgg();
            runMR();
            runExplain();
        },
    });
})();
