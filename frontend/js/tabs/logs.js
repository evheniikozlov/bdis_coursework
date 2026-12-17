/**
 * Вкладка «Логи» — живий потік через SSE (EventSource /api/logs/stream, автоперепідключення),
 * фільтр за рівнем і текстом, пошук на сервері, керування рівнями логерів на льоту.
 */
(() => {
    const LEVELS = ['DEBUG', 'INFO', 'WARNING', 'ERROR', 'CRITICAL'];
    const rank = l => Math.max(0, LEVELS.indexOf(String(l).toUpperCase()));
    const MAX_BUF = 5000, MAX_DOM = 2000;
    let buf = [];
    let minLevel = 'INFO', query = '';
    let paused = false, autoscroll = true, pending = [], newWhilePaused = 0;
    let es = null, reconnectTimer = null, rafQueued = false;
    let lastKey = null;

    const keyOf = e => `${e.ts}|${e.logger}|${e.message}`;
    const match = e => rank(e.level) >= rank(minLevel) && (!query || (e.message + ' ' + e.logger).toLowerCase().includes(query));

    function lineNode(e) {
        const d = document.createElement('div');
        d.className = 'logline ' + String(e.level).toUpperCase();
        const msg = esc(e.message);
        const q = query ? esc(query).replace(/[.*+?^${}()|[\]\\]/g, '\\$&') : null;
        d.innerHTML = `<span class="lt">${esc(fmt.timeMs(e.ts))}</span><span class="ll">${esc(e.level)}</span><span class="lg" title="${esc(e.logger)}">${esc(e.logger)}</span><span class="lm">${q ? msg.replace(new RegExp(q, 'gi'), m => `<mark>${m}</mark>`) : msg}</span>`;
        return d;
    }

    function renderAll() {
        const box = $('logbox');
        const list = buf.filter(match).slice(-MAX_DOM);
        const frag = document.createDocumentFragment();
        for (const e of list) frag.appendChild(lineNode(e));
        box.replaceChildren(frag);
        if (!list.length) box.innerHTML = '<div class="empty">Немає рядків для поточного фільтра</div>';
        pending = [];
        updateCount();
        if (autoscroll) box.scrollTop = box.scrollHeight;
    }

    function flush() {
        rafQueued = false;
        if (paused || App.currentTab !== 'logs') return;
        const box = $('logbox');
        const add = pending.filter(match);
        pending = [];
        if (!add.length) return;
        if (box.querySelector('.empty')) box.replaceChildren();
        const frag = document.createDocumentFragment();
        for (const e of add) frag.appendChild(lineNode(e));
        box.appendChild(frag);
        while (box.childElementCount > MAX_DOM) box.firstElementChild.remove();
        updateCount();
        if (autoscroll) box.scrollTop = box.scrollHeight;
    }

    function push(e) {
        const k = keyOf(e);
        if (k === lastKey) return;
        lastKey = k;
        buf.push(e);
        if (buf.length > MAX_BUF) buf.splice(0, buf.length - MAX_BUF);
        if (paused) { if (match(e)) newWhilePaused++; updateCount(); return; }
        pending.push(e);
        if (!rafQueued) { rafQueued = true; requestAnimationFrame(flush); }
    }

    function updateCount() {
        $('log-count').textContent = `${fmt.int(buf.length)} у буфері${paused && newWhilePaused ? ` · +${newWhilePaused} нових (пауза)` : ''}`;
    }

    function setConn(state) {
        const b = $('log-conn');
        const map = { open: ['good', '● SSE підключено'], connecting: ['warn', 'підключення…'], retry: ['bad', 'перепідключення…'] };
        const [cls, txt] = map[state] || ['', state];
        b.className = 'badge ' + cls;
        b.textContent = txt;
    }

    function connect() {
        clearTimeout(reconnectTimer);
        if (es) { try { es.close(); } catch (e) { /* */ } }
        setConn('connecting');
        try { es = new EventSource(api.logStreamUrl('DEBUG')); } catch (e) { setConn('retry'); reconnectTimer = setTimeout(connect, 3000); return; }
        es.onopen = () => setConn('open');
        const onData = ev => { try { push(JSON.parse(ev.data)); } catch (e) { /* пропускаємо пошкоджений рядок */ } };
        es.addEventListener('log', onData);
        es.onmessage = onData;
        es.onerror = () => {
            setConn('retry');
            if (es.readyState === EventSource.CLOSED) reconnectTimer = setTimeout(connect, 3000);
        };
    }

    async function loadHistory() {
        try {
            const list = await api.logs({ limit: 300, level: 'DEBUG' });
            for (const e of list) { buf.push(e); }
            if (list.length) lastKey = keyOf(list[list.length - 1]);
        } catch (e) { /* потік однаково підключиться */ }
        renderAll();
    }

    async function serverSearch() {
        const out = $('log-server-out');
        out.innerHTML = '<div class="loading">…</div>';
        let list;
        try { list = await api.logs({ q: $('log-q').value.trim(), level: minLevel, limit: 200 }); } catch (e) { out.innerHTML = errorHtml(e); return; }
        out.innerHTML = list.length ? `<div class="muted" style="margin-bottom:6px">Знайдено: ${list.length} (рівень ≥ ${esc(minLevel)})</div><div style="max-height:360px;overflow:auto;font-family:var(--mono);font-size:11.5px">${
            list.slice().reverse().map(e => `<div style="padding:3px 0;border-bottom:1px dashed var(--border)"><span class="faint">${esc(fmt.time(e.ts))}</span> <b class="logline ${esc(e.level)}" style="display:inline;padding:0"><span class="ll">${esc(e.level)}</span></b> <span class="muted">${esc(e.logger)}</span><br>${esc(e.message)}</div>`).join('')}</div>`
            : '<div class="empty small">Нічого не знайдено</div>';
    }

    async function loadLevels(data) {
        const box = $('lvl-list');
        let r = data;
        if (!r) { try { r = await api.logLevels(); } catch (e) { box.innerHTML = errorHtml(e); return; } }
        const sel = (logger, cur) => `<select data-logger="${esc(logger)}">${LEVELS.map(l => `<option ${l === String(cur).toUpperCase() ? 'selected' : ''}>${l}</option>`).join('')}</select>`;
        box.innerHTML = `<div class="lvl-row"><code><b>root</b></code>${sel('', r.root)}</div>`
            + Object.entries(r.loggers || {}).sort().map(([k, v]) => `<div class="lvl-row"><code title="${esc(k)}">${esc(k)}</code>${sel(k, v)}</div>`).join('');
    }
    async function setLevel(level, logger) {
        try {
            const r = await api.setLogLevel(level, logger || null);
            toast(`${logger || 'root'} → ${level}`, 'good');
            loadLevels(r);
        } catch (e) { toast('Рівень логування: ' + errorShort(e), 'bad'); loadLevels(); }
    }

    App.register('logs', {
        init() {
            $('log-level').addEventListener('click', e => {
                const b = e.target.closest('button'); if (!b) return;
                minLevel = b.dataset.v;
                $$('#log-level button').forEach(x => x.classList.toggle('on', x === b));
                renderAll();
            });
            $('log-q').addEventListener('input', debounce(() => { query = $('log-q').value.trim().toLowerCase(); renderAll(); }, 200));
            $('log-q').addEventListener('keydown', e => { if (e.key === 'Enter') serverSearch(); });
            $('log-server').addEventListener('click', serverSearch);
            $('log-autoscroll').addEventListener('click', e => { autoscroll = !autoscroll; e.target.classList.toggle('on', autoscroll); if (autoscroll) $('logbox').scrollTop = $('logbox').scrollHeight; });
            $('log-pause').addEventListener('click', e => {
                paused = !paused;
                e.target.textContent = paused ? '▶ Продовжити' : 'Пауза';
                e.target.classList.toggle('on', paused);
                if (!paused) { newWhilePaused = 0; renderAll(); }
                updateCount();
            });
            $('log-clear').addEventListener('click', () => { buf = []; renderAll(); });
            $('lvl-list').addEventListener('change', e => { const s = e.target.closest('select[data-logger]'); if (s) setLevel(s.value, s.dataset.logger); });
            $('lvl-loader-debug').addEventListener('click', () => setLevel('DEBUG', 'app.loader'));
            $('lvl-loader-info').addEventListener('click', () => setLevel('INFO', 'app.loader'));
            loadHistory().then(connect);
            loadLevels();
        },
        show() { if (this._inited) { renderAll(); } },
    });
    // Рівні логерів можуть змінити з іншого клієнта — оновлюємо раз на 10 с, поки вкладка відкрита
    Poller.add('log-levels', () => { if (!$('lvl-list').contains(document.activeElement)) return loadLevels(); }, 10000, { tab: 'logs' });
})();
