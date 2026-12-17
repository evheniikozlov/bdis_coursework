/**
 * Ядро UI: hash-роутинг вкладок (#overview, #catalog/episode/ep_x …), глобальні
 * індикатори здоров'я компонентів у шапці, банер деградації, спільні обробники кліків.
 * Кожна вкладка реєструється через App.register(name, {init, show(args), hide}).
 */
const App = {
    tabs: {},
    currentTab: null,
    health: null,
    gen: null,
    listeners: {},

    register(name, mod) { this.tabs[name] = mod; },
    on(evt, fn) { (this.listeners[evt] = this.listeners[evt] || []).push(fn); },
    emit(evt, data) { for (const fn of this.listeners[evt] || []) { try { fn(data); } catch (e) { console.error(e); } } },
    kickGen() { if (this.genTask) this.genTask.kick(); },
    go(hash) { if (location.hash.slice(1) === hash) this.route(); else location.hash = hash; },

    route() {
        const raw = decodeURIComponent(location.hash.slice(1) || 'overview');
        const parts = raw.split('/').filter(Boolean);
        let tab = parts[0];
        // Сумісність зі старими посиланнями #episode/ID, #person/ID
        if (tab === 'episode' || tab === 'person' || tab === 'show') { parts.unshift('catalog'); tab = 'catalog'; }
        if (!this.tabs[tab]) tab = 'overview';
        const args = parts.slice(1);
        if (this.currentTab !== tab) {
            if (this.currentTab && this.tabs[this.currentTab].hide) this.tabs[this.currentTab].hide();
            $$('.tab-page').forEach(p => p.classList.toggle('active', p.id === 'tab-' + tab));
            $$('#tabs a').forEach(a => a.classList.toggle('active', a.dataset.tab === tab));
            this.currentTab = tab;
            const mod = this.tabs[tab];
            if (!mod._inited) { mod._inited = true; if (mod.init) mod.init(); }
            window.scrollTo(0, 0);
            // Негайно оновити опитування цієї вкладки
            Poller.tasks.filter(t => t.tab === tab).forEach(t => t.kick());
            requestAnimationFrame(() => Charts.rerenderAll());
        }
        if (this.tabs[tab].show) this.tabs[tab].show(args);
        document.title = `${$$('#tabs a').find(a => a.dataset.tab === tab)?.textContent || ''} · BDIS Podcasts`;
    },

    // ------------------------------------------------ Здоров'я компонентів
    async pollHealth() {
        let h;
        try {
            h = await api.healthDeep();
            this.backendDown = false;
        } catch (e) {
            this.backendDown = e.status === 0 || e.status >= 500 && e.status !== 503;
            h = { overall: 'down', components: {}, _error: e };
        }
        this.health = h;
        for (const c of ['mongo', 'elastic', 'neo4j', 'redis']) {
            const el = $('hp-' + c), comp = (h.components || {})[c];
            el.classList.remove('ok', 'bad', 'warn');
            const ms = el.querySelector('.ms');
            if (!comp) { el.classList.add('warn'); ms.textContent = '?'; el.title = COMPONENT_NAMES[c] + ': невідомо'; continue; }
            el.classList.add(comp.up ? 'ok' : 'bad');
            ms.textContent = comp.up ? (comp.ping_ms != null ? fmt.num(comp.ping_ms, comp.ping_ms < 10 ? 1 : 0) + ' мс' : 'ok') : 'DOWN';
            el.title = `${COMPONENT_NAMES[c]}: ${comp.up ? 'працює' : 'недоступний'}${comp.detail ? ' · ' + comp.detail : ''}`;
        }
        this.renderBanner();
        this.emit('health', h);
    },

    renderBanner() {
        const b = $('degraded-banner'), h = this.health;
        if (!h) return;
        const effects = {
            mongo: 'основне сховище недоступне — генератор на паузі, каталог і аналітика не працюють',
            elastic: 'пошук переключено на MongoDB fallback ($regex, без релевантності); нові записи накопичуються в outbox',
            neo4j: 'графові запити та рекомендації недоступні; нові записи накопичуються в outbox',
            redis: 'кешування вимкнено — кожен пошук іде напряму в Elasticsearch',
        };
        if (h._error) {
            b.hidden = false; b.className = 'banner bad';
            b.innerHTML = `<span class="sym">⛔</span><div><b>Бекенд недоступний</b> <span class="small muted">(${esc(errorShort(h._error))} · ${esc(api.base)})</span><ul><li>UI продовжує опитування і відновиться автоматично.</li></ul></div>`;
            return;
        }
        const down = Object.entries(h.components || {}).filter(([, c]) => !c.up).map(([k]) => k);
        const badFiles = ((h.files || {}).logfile || []).filter(f => !f.ok);
        if (!down.length && badFiles.length) {
            b.hidden = false; b.className = 'banner';
            b.innerHTML = `<span class="sym">⚠</span><div><b>Файл логів недоступний</b> <span class="small muted mono">${esc(badFiles[0].path)}</span><ul><li>${esc(badFiles[0].error || '')}</li><li>Система працює далі: логи йдуть у stdout (docker logs) і буфер UI (вкладка «Логи»); пропущено записів у файл: ${fmt.int(badFiles[0].dropped)}; повтор відкриття кожні 5 с.</li></ul></div>`;
            return;
        }
        if (!down.length) { b.hidden = true; return; }
        b.hidden = false;
        b.className = 'banner' + (down.includes('mongo') || h.overall === 'down' ? ' bad' : '');
        b.innerHTML = `<span class="sym">⚠</span><div><b>Режим деградації</b> — недоступно: ${down.map(c => esc(COMPONENT_NAMES[c] || c)).join(', ')}<ul>${down.map(c => `<li><b>${esc(COMPONENT_NAMES[c] || c)}:</b> ${esc(effects[c] || 'компонент недоступний')}</li>`).join('')}</ul></div>`;
    },

    // ------------------------------------------------ Черга запису по шардах (сповіщення адміну)
    async pollMongoQueue() {
        let q;
        try { q = await api.mongoQueue(); } catch (e) { return; }
        this.mq = q;
        this.renderQueueBanner();
        this.emit('mq', q);
    },

    renderQueueBanner() {
        const b = $('queue-banner'), q = this.mq;
        const over = (q && q.shards || []).filter(s => s.overflow);
        if (!over.length) { b.hidden = true; b.dataset.key = ''; return; }
        const key = over.map(s => s.name + s.queue.total).join();
        if (b.dataset.key === key && !b.hidden) return;  // не перемальовувати під курсором
        b.dataset.key = key;
        b.hidden = false;
        b.innerHTML = `<span class="sym">⛔</span><div style="flex:1"><b>Сповіщення адміністратору: черга запису переповнена</b>
            <ul>${over.map(s => `<li><span class="mono">${esc(s.name)}</span> недоступна з ${fmt.time(s.overflow_since)}, у черзі
            <b class="mono">${fmt.int(s.queue.total)}</b> документів (ліміт ${fmt.int(q.max_queue)}). Генератор призупинено (backpressure) — оберіть дію:
            <div class="row" style="margin-top:6px;gap:6px">
                <button class="btn sm" data-mq="${esc(s.name)}:clear" title="Документи з черги буде втрачено">🗑 Очистити чергу</button>
                <button class="btn sm primary" data-mq="${esc(s.name)}:disk" title="Черга → файл на диску; далі документи шарди пишуться туди, дозапис після повернення шарди">💾 Вивантажити на диск</button>
                <button class="btn sm" data-mq="${esc(s.name)}:redistribute" title="Документи шарди тимчасово пишуться на дві інші шарди (доступні для пошуку), після повернення — переносяться назад">⇄ Перерозподілити на інші шарди</button>
            </div></li>`).join('')}</ul></div>`;
    },

    async queueAction(shard, action) {
        const names = { clear: 'очистити чергу (документи буде втрачено)', disk: 'вивантажити чергу на диск', redistribute: 'перерозподілити документи на інші шарди' };
        if (!confirm(`Шарда ${shard}: ${names[action]}?`)) return;
        try {
            const r = await api.mongoQueueAction(shard, action);
            toast(`${shard}: ${action === 'clear' ? `видалено ${fmt.int(r.dropped)}` : action === 'disk' ? `на диск ${fmt.int(r.moved_to_disk)}` : 'перерозподіл на ' + (r.redistribute_to || []).join(', ')}`, 'good');
        } catch (e) { toast('Дія не вдалась: ' + errorShort(e), 'bad'); }
        $('queue-banner').dataset.key = '';
        this.mqTask.kick();
    },

    // ------------------------------------------------ Генератор (спільний стан)
    async pollGenerator() {
        try {
            const g = await api.generatorStatus();
            this.gen = g;
        } catch (e) {
            this.gen = { _error: e };
        }
        const el = $('hp-gen'), g = this.gen;
        el.classList.remove('ok', 'bad', 'warn', 'running');
        let txt;
        if (g._error) { txt = 'Генератор ?'; el.classList.add('warn'); }
        else if (g.running && g.paused_reason) { txt = `Пауза · ${g.speed}/с`; el.classList.add('warn'); }
        else if (g.running) { txt = `Генератор ${fmt.int(g.speed)}/с`; el.classList.add('running'); }
        else { txt = 'Генератор зупинено'; }
        el.querySelector('.txt').textContent = txt;
        el.title = g.paused_reason ? 'Пауза: ' + g.paused_reason : 'Генератор даних';
        this.emit('gen', g);
    },

    start() {
        // Переходи за data-go="catalog/episode/ep_x" з будь-якого місця
        document.addEventListener('click', e => {
            const mqb = e.target.closest('[data-mq]');
            if (mqb) { const [sh, act] = mqb.dataset.mq.split(':'); this.queueAction(sh, act); return; }
            const pick = e.target.closest('.btn-pick-person');
            if (pick) { e.stopPropagation(); e.preventDefault(); this.pickPerson(pick.dataset.pid); return; }
            const a = e.target.closest('[data-go]');
            if (!a) return;
            // Вкладені кнопки/поля всередині рядка з data-go мають власну дію
            const inner = e.target.closest('button, input, select, a[href]');
            if (inner && inner !== a && a.contains(inner)) return;
            e.preventDefault();
            this.go(a.dataset.go);
        });
        window.addEventListener('hashchange', () => this.route());
        Poller.add('health', () => this.pollHealth(), 2000);
        this.genTask = Poller.add('generator', () => this.pollGenerator(), 1000);
        this.mqTask = Poller.add('mongo-queue', () => this.pollMongoQueue(), 1000);
        this.route();
    },

    /** Кнопка «Обрати» — вставляє person_id у перше порожнє поле найкоротшого шляху. */
    pickPerson(pid) {
        const f1 = $('path-person1'), f2 = $('path-person2');
        if (!f1.value.trim()) f1.value = pid;
        else if (!f2.value.trim()) f2.value = pid;
        else if (f1.value.trim() !== pid && f2.value.trim() !== pid) { f1.value = f2.value; f2.value = pid; }
        toast(`Обрано ${pid} для найкоротшого шляху`);
        if (this.currentTab !== 'graph') this.go('graph');
        setTimeout(() => {
            const target = f2.value.trim() === pid ? f2 : f1;
            target.scrollIntoView({ behavior: 'smooth', block: 'center' });
            target.classList.remove('flash'); void target.offsetWidth; target.classList.add('flash');
            if (f1.value.trim() && f2.value.trim()) $('btn-shortest-path').focus();
        }, 60);
    },
};

/** Кнопка «Обрати» (HTML-рядок) — використовують вкладки Граф і Каталог. */
const pickBtn = pid => `<button class="btn xs btn-pick-person" data-pid="${esc(pid)}" title="Обрати для найкоротшого шляху">Обрати</button>`;
