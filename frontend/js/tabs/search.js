/**
 * Вкладка «Пошук» — Elasticsearch full-text з фільтрами, фасетами, підсвічуванням,
 * автодоповненням і діагностикою кешу Redis (HIT / MISS / FALLBACK, нормалізований ключ, епоха).
 */
(() => {
    // Корпус англомовний; пари демонструють нормалізацію ключа кешу:
    // порядок слів, регістр, пунктуація та закінчення (-ing/-s/-es) дають той самий ключ
    const EXAMPLES = ['machine learning', 'learning machines', 'MACHINE, Learning!', 'quantum physics', 'Physics: Quantum', 'startup funding', 'funded startups', 'cold war history'];
    const YEARS = [2026, 2025, 2024, 2023, 2022];
    const history = {};       // ключ кешу (без епохи) → [{ms, source, q}]
    let last = null;          // остання відповідь
    let lastReq = null;
    let sugIdx = -1;
    let inflight = 0;

    const req = page => {
        const r = { query: $('s-query').value.trim(), page: page || 1, page_size: +$('s-size').value };
        if ($('s-topic').value) r.topic = $('s-topic').value;
        if ($('s-year').value) r.year = +$('s-year').value;
        if ($('s-dmin').value !== '') r.min_duration = Math.round(+$('s-dmin').value * 60);
        if ($('s-dmax').value !== '') r.max_duration = Math.round(+$('s-dmax').value * 60);
        if ($('s-sort').value !== 'relevance') r.sort = $('s-sort').value;
        return r;
    };

    function sourceInfo(src) {
        if (src === 'redis') return { cls: 'redis', txt: 'HIT · Redis', color: '--s-redis' };
        if (src === 'mongo-fallback') return { cls: 'warn', txt: 'FALLBACK · MongoDB', color: '--s-mongo' };
        return { cls: 'elastic', txt: 'MISS · Elasticsearch', color: '--s-elastic' };
    }
    const histKey = r => (r.cache_key || r.normalized_query || '').replace(/^search:v\d+:/, '');

    async function run(page = 1) {
        const r = req(page);
        hideSuggest();
        if (!r.query) { $('s-query').focus(); return; }
        lastReq = r;
        const my = ++inflight;
        $('s-results').classList.add('stale');
        let resp;
        try {
            const { query, ...filters } = r;
            resp = await api.search(query, filters);
        } catch (e) {
            if (my !== inflight) return;
            $('s-results').classList.remove('stale');
            $('s-results').innerHTML = errorHtml(e);
            $('s-diag').innerHTML = `<div class="row"><span class="badge bad big-badge">ПОМИЛКА</span><span class="muted small">${esc(errorShort(e))}</span></div>`;
            $('s-total').textContent = 'Результати';
            $('s-pager').innerHTML = '';
            return;
        }
        if (my !== inflight) return;
        last = resp;
        const hk = histKey(resp);
        (history[hk] = history[hk] || []).push({ ms: resp.took_ms, source: resp.source, q: r.query, client: resp._clientMs });
        if (history[hk].length > 12) history[hk].shift();
        renderResults(resp, r);
        renderDiag(resp, r);
        renderHist(hk);
        renderFacets(resp, r);
    }

    function renderResults(resp, r) {
        $('s-results').classList.remove('stale');
        $('s-total').innerHTML = `Знайдено: <span class="num">${fmt.int(resp.total)}${resp.total_capped ? '+' : ''}</span> <span class="muted small" style="font-weight:400">за «${esc(r.query)}»</span>`;
        const af = [];
        if (r.topic) af.push(`тема: ${topicName(r.topic)}`);
        if (r.year) af.push(`рік: ${r.year}`);
        if (r.min_duration != null) af.push(`≥ ${r.min_duration / 60} хв`);
        if (r.max_duration != null) af.push(`≤ ${r.max_duration / 60} хв`);
        $('s-active-filters').innerHTML = af.map(f => `<span class="badge info">${esc(f)}</span>`).join('');
        if (!resp.hits.length) {
            $('s-results').innerHTML = `<div class="empty">Нічого не знайдено за запитом «${esc(r.query)}»${resp.degraded ? ' (режим деградації)' : ''}</div>`;
            $('s-pager').innerHTML = '';
            return;
        }
        $('s-results').innerHTML = resp.hits.map(h => {
            const hs = h.highlights || {};
            const frag = (label, arr, n) => (arr || []).slice(0, n).map(f => `<div class="frag"><span class="fl">${label}</span><span>…${hl(f)}…</span></div>`).join('');
            return `<div class="hit">
                <div class="hit-title" data-go="catalog/episode/${esc(h.episode_id)}">${hl((hs.title || [])[0] || h.title)}</div>
                <div class="hit-meta"><span>${esc(h.show_title)}</span><span>·</span><span>${esc(h.published)}</span><span>·</span><span>${esc(fmt.dur(h.duration_sec))}</span>${tags(h.topics)}
                    <span class="spacer"></span>${resp.source === 'mongo-fallback' ? '<span class="score">без релевантності</span>' : `<span class="score">score ${esc(fmt.num(h.score, 2))}</span>`}<span class="id">${esc(h.episode_id)}</span></div>
                ${frag('опис', hs.description, 1)}${frag('транскрипт', hs.transcript, 2)}
            </div>`;
        }).join('');
        const pages = Math.max(1, Math.ceil(resp.total / (resp.page_size || r.page_size)));
        renderPager($('s-pager'), resp.page || r.page, pages, p => run(p));
    }

    function renderDiag(resp, r) {
        const si = sourceInfo(resp.source);
        $('s-diag').innerHTML = `<div class="row" style="margin-bottom:10px">
                <span class="badge ${si.cls} big-badge">${si.txt}</span>
                ${resp.degraded ? '<span class="badge warn big-badge">degraded</span>' : ''}
                <span class="spacer"></span>
                <div style="text-align:right"><div style="font-family:var(--mono);font-size:24px;font-weight:700">${esc(fmt.ms(resp.took_ms))}</div><div class="small muted">на бекенді · ${esc(fmt.ms(resp._clientMs))} з мережею</div></div>
            </div>
            <div class="diag" style="flex-direction:column;align-items:stretch">
                <div class="d-item"><span>запит користувача</span><b>${esc(r.query)}</b></div>
                <div class="d-item"><span>normalized_query</span><b>${esc(resp.normalized_query || '—')}</b></div>
                <div class="d-item"><span>cache_key</span><b>${esc(resp.cache_key || '—')}</b></div>
                <div class="row" style="gap:24px"><div class="d-item"><span>cache_epoch</span><b>v${esc(resp.cache_epoch)}</b></div><div class="d-item"><span>сторінка</span><b>${esc(resp.page)} × ${esc(resp.page_size)}</b></div><div class="d-item"><span>total</span><b>${fmt.int(resp.total)}</b></div></div>
            </div>
            <p class="caption" style="margin:8px 0 0">Ключ = версія епохи + стемовані слова в алфавітному порядку + фільтри. Будь-який запис збільшує епоху → старі ключі стають недосяжними (TTL їх прибирає).</p>`;
    }

    function renderHist(hk) {
        const list = history[hk] || [];
        if (!list.length) { $('s-hist').innerHTML = '<div class="empty small">—</div>'; return; }
        const max = Math.max(...list.map(x => x.ms || 0.01));
        const h = v => Math.max(4, Math.log10(1 + v * 10) / Math.log10(1 + max * 10) * 56);
        $('s-hist').innerHTML = `<div class="timing-hist">${list.map(x => {
            const si = sourceInfo(x.source);
            return `<div class="tb" style="height:${h(x.ms || 0)}px;background:var(${si.color})" title="${esc(x.q)} — ${esc(si.txt)} ${esc(fmt.ms(x.ms))}"><span>${esc(x.ms < 10 ? (+x.ms).toFixed(1) : Math.round(x.ms))}</span></div>`;
        }).join('')}</div>
        <div class="legend" style="margin-top:6px">${Charts.legendHtml([{ label: 'Redis HIT', color: '--s-redis', bar: 1 }, { label: 'ES MISS', color: '--s-elastic', bar: 1 }, { label: 'Mongo fallback', color: '--s-mongo', bar: 1 }])}</div>
        <div class="small muted">Запитів з цим ключем: ${list.length}; різні формулювання: ${esc([...new Set(list.map(x => x.q))].join(' · '))}</div>`;
    }

    function renderFacets(resp, r) {
        const fc = resp.facets || {};
        const block = (title, field, obj, label) => {
            const entries = Object.entries(obj || {}).sort((a, b) => field === 'year' ? b[0] - a[0] : b[1] - a[1]);
            if (!entries.length) return '';
            return `<div class="section-title" style="margin-top:4px">${title}</div><div>${entries.map(([k, v]) => {
                const on = String(r[field] ?? '') === String(k);
                return `<button class="chip ${on ? 'on' : ''}" data-facet="${field}" data-v="${esc(k)}">${esc(label(k))} <span class="cnt">${fmt.int(v)}</span></button>`;
            }).join('')}</div>`;
        };
        $('s-facets').innerHTML = (block('Теми', 'topic', fc.topics, topicName) + block('Роки', 'year', fc.years, k => k)) || '<div class="empty small">фасетів немає</div>';
        // доповнюємо список років з фасетів
        for (const y of Object.keys(fc.years || {})) {
            if (![...$('s-year').options].some(o => o.value === String(y))) $('s-year').add(new Option(y, y));
        }
    }

    // ---------------------------------------------------- автодоповнення
    const suggest = debounce(async () => {
        const q = $('s-query').value.trim();
        if (q.length < 2 || document.activeElement !== $('s-query')) { hideSuggest(); return; }
        let list;
        try { list = await api.suggest(q); } catch (e) { hideSuggest(); return; }
        if (!list.length || $('s-query').value.trim() !== q) { hideSuggest(); return; }
        sugIdx = -1;
        $('s-suggest').innerHTML = list.slice(0, 8).map((s, i) => `<div data-i="${i}" data-text="${esc(s.text)}"><span>${esc(s.text)}</span><span class="sc">${esc(fmt.num(s.score, 1))}</span></div>`).join('');
        $('s-suggest').hidden = false;
    }, 200);
    function hideSuggest() { $('s-suggest').hidden = true; sugIdx = -1; }

    function renderPager(el, page, pages, go) {
        if (pages <= 1) { el.innerHTML = ''; return; }
        const nums = new Set([1, pages, page - 1, page, page + 1].filter(p => p >= 1 && p <= pages));
        const sorted = [...nums].sort((a, b) => a - b);
        let html = `<button class="btn sm" data-p="${page - 1}" ${page <= 1 ? 'disabled' : ''}>← Назад</button>`;
        let prevN = 0;
        for (const n of sorted) {
            if (n - prevN > 1) html += '<span class="pi">…</span>';
            html += `<button class="btn sm ${n === page ? 'on' : 'ghost'}" data-p="${n}">${n}</button>`;
            prevN = n;
        }
        html += `<button class="btn sm" data-p="${page + 1}" ${page >= pages ? 'disabled' : ''}>Далі →</button><span class="pi">${fmt.int(pages)} стор.</span>`;
        el.innerHTML = html;
        el.onclick = e => { const b = e.target.closest('[data-p]'); if (b && !b.disabled) { go(+b.dataset.p); window.scrollTo({ top: 0, behavior: 'smooth' }); } };
    }
    window.renderPager = renderPager;

    App.register('search', {
        init() {
            for (const [k, v] of Object.entries(TOPICS)) $('s-topic').add(new Option(v, k));
            for (const y of YEARS) $('s-year').add(new Option(y, y));
            $('s-examples').innerHTML = EXAMPLES.map(q => `<button class="chip" data-ex="${esc(q)}">${esc(q)}</button>`).join('');
            $('s-examples').addEventListener('click', e => { const b = e.target.closest('[data-ex]'); if (b) { $('s-query').value = b.dataset.ex; run(1); } });
            $('s-go').addEventListener('click', () => run(1));
            $('s-repeat').addEventListener('click', () => {
                if (!lastReq) { run(1); return; }
                // той самий запит з тими самими фільтрами й сторінкою
                $('s-query').value = lastReq.query;
                run(lastReq.page);
            });
            $('s-clear').addEventListener('click', () => { ['s-topic', 's-year', 's-dmin', 's-dmax'].forEach(id => { $(id).value = ''; }); $('s-sort').value = 'relevance'; if ($('s-query').value.trim()) run(1); });
            ['s-topic', 's-year', 's-size', 's-sort'].forEach(id => $(id).addEventListener('change', () => { if ($('s-query').value.trim()) run(1); }));
            ['s-dmin', 's-dmax'].forEach(id => $(id).addEventListener('change', () => { if ($('s-query').value.trim()) run(1); }));
            const q = $('s-query');
            q.addEventListener('input', suggest);
            q.addEventListener('blur', () => setTimeout(hideSuggest, 150));
            q.addEventListener('keydown', e => {
                const items = $$('#s-suggest div');
                if (e.key === 'ArrowDown' && !$('s-suggest').hidden) { e.preventDefault(); sugIdx = Math.min(items.length - 1, sugIdx + 1); }
                else if (e.key === 'ArrowUp' && !$('s-suggest').hidden) { e.preventDefault(); sugIdx = Math.max(-1, sugIdx - 1); }
                else if (e.key === 'Enter') { if (sugIdx >= 0 && items[sugIdx]) q.value = items[sugIdx].dataset.text; run(1); return; }
                else if (e.key === 'Escape') { hideSuggest(); return; }
                else return;
                items.forEach((it, i) => it.classList.toggle('sel', i === sugIdx));
            });
            $('s-suggest').addEventListener('mousedown', e => { const d = e.target.closest('[data-text]'); if (d) { e.preventDefault(); q.value = d.dataset.text; run(1); } });
            $('s-facets').addEventListener('click', e => {
                const b = e.target.closest('[data-facet]'); if (!b) return;
                const sel = $(b.dataset.facet === 'topic' ? 's-topic' : 's-year');
                if (![...sel.options].some(o => o.value === b.dataset.v)) sel.add(new Option(b.dataset.v, b.dataset.v));
                sel.value = sel.value === b.dataset.v ? '' : b.dataset.v;
                run(1);
            });
        },
        show(args) {
            if (args && args[0]) {
                const q = args[0];
                if (q !== $('s-query').value) { $('s-query').value = q; run(1); }
            }
        },
    });
})();
