/**
 * Вкладка «Кластер» — топологія шардованого MongoDB (4 сервери × реплік-сети),
 * хронологія failover-подій (виявляються на клієнті між опитуваннями),
 * розподіл документів по шардах, outbox і ресинхронізація ES/Neo4j, сценарій демонстрації.
 */
(() => {
    let prev = null;
    let events = [];
    try { events = JSON.parse(sessionStorage.getItem('cluster-events') || '[]'); } catch (e) { events = []; }
    const MAX_EVENTS = 50;

    const DEMO = [
        { cmd: 'scripts/demo/shard.sh stop 3', expect: 'Шарда shard3RS повністю недоступна (усі 3 репліки «зависли» — SIGSTOP). shard1RS і shard2RS пишуть з тією ж швидкістю, черга shard3RS росте. Каталог показує дані двох живих шард (позначка «частково»), пошук (ES) — усі.' },
        { cmd: 'scripts/demo/shard.sh start 3', expect: 'Шарда повертається: черга дозаписується на неї (стовпець «дозапис/с»), спадає до 0, лічильники Mongo = ES = Neo4j.' },
        { cmd: 'docker stop bdis_mongo_node_b', expect: 'Сервер mongo-node-b стає червоним. У реплік-сетах, де він був PRIMARY, за ~10–12 с обирається новий PRIMARY (подія у хронології). Більшість 2/3 зберігається — запис і читання продовжуються.' },
        { cmd: 'docker start bdis_mongo_node_b', expect: 'Члени проходять STARTUP2/RECOVERING → SECONDARY, наздоганяють oplog (lag → 0).' },
        { cmd: 'docker stop bdis_redis', expect: 'Пілюля Redis червона, банер деградації. Пошук працює без кешу (завжди MISS → ES), hit rate падає до 0.' },
        { cmd: 'docker stop bdis_elasticsearch', expect: 'Пошук відповідає з MongoDB fallback (бейдж FALLBACK). Записи для ES накопичуються в outbox; після старту — догін або Resync.' },
        { cmd: 'docker stop bdis_neo4j', expect: 'Граф і рекомендації повертають 503 «компонент недоступний», решта UI працює. Outbox Neo4j росте.' },
        { cmd: 'make topology', expect: 'Текстовий звіт про стан реплік-сетів і шардів з терміналу — збігається з цією сторінкою.' },
    ];

    function stClass(state) { return ['PRIMARY', 'SECONDARY', 'DOWN'].includes(state) ? state : 'other'; }

    function addEvent(kind, text) {
        events.unshift({ ts: Date.now() / 1000, kind, text });
        if (events.length > MAX_EVENTS) events.length = MAX_EVENTS;
        try { sessionStorage.setItem('cluster-events', JSON.stringify(events)); } catch (e) { /* ignore */ }
    }
    function renderEvents() {
        const icons = { bad: '✘', good: '✔', warn: '⚑', info: '•' };
        $('cl-events').innerHTML = events.length ? events.map(e => `<li class="${e.kind}"><span class="t">${esc(fmt.time(e.ts))}</span><span class="ic">${icons[e.kind] || '•'}</span><span>${esc(e.text)}</span></li>`).join('')
            : '<li style="display:block" class="muted small">Подій ще немає. Зупиніть сервер (сценарій нижче), щоб побачити failover.</li>';
    }

    /** Порівняння двох знімків топології → події. */
    function diff(a, b) {
        const changedServers = new Set();
        const srvA = Object.fromEntries((a.servers || []).map(s => [s.name, s]));
        for (const s of b.servers || []) {
            const old = srvA[s.name];
            if (old && old.up !== s.up) {
                changedServers.add(s.name);
                addEvent(s.up ? 'good' : 'bad', s.up ? `Сервер ${s.name} знову доступний` : `Сервер ${s.name} недоступний (DOWN)`);
            }
        }
        const memA = {};
        for (const s of a.servers || []) for (const m of s.members || []) memA[m.rs + '|' + m.host] = m;
        for (const s of b.servers || []) for (const m of s.members || []) {
            const o = memA[m.rs + '|' + m.host];
            if (!o || o.state === m.state) continue;
            if (changedServers.has(s.name) && (m.state === 'DOWN' || o.state === 'DOWN')) continue;
            if (m.state === 'PRIMARY' || o.state === 'PRIMARY') continue; // покриється подією зміни PRIMARY
            addEvent(m.state === 'DOWN' ? 'bad' : m.state === 'SECONDARY' ? 'good' : 'info', `${m.rs} · ${m.host}: ${o.state} → ${m.state}`);
        }
        const rsA = Object.fromEntries((a.replica_sets || []).map(r => [r.name, r]));
        for (const r of b.replica_sets || []) {
            const o = rsA[r.name];
            if (!o) continue;
            if (o.primary !== r.primary) {
                if (!r.primary) addEvent('bad', `${r.name}: немає PRIMARY — йдуть вибори (був ${o.primary})`);
                else if (!o.primary) addEvent('warn', `${r.name}: обрано PRIMARY ${r.primary}`);
                else addEvent('warn', `${r.name}: failover — новий PRIMARY ${r.primary} (був ${o.primary})`);
            }
            if (o.has_majority !== r.has_majority) addEvent(r.has_majority ? 'good' : 'bad', `${r.name}: ${r.has_majority ? 'більшість відновлено' : 'втрачено більшість — запис неможливий'} (${r.members_up}/${r.members_total})`);
            else if (o.writable !== r.writable) addEvent(r.writable ? 'good' : 'bad', `${r.name}: ${r.writable ? 'знову приймає записи' : 'не приймає записи'}`);
        }
        const mA = Object.fromEntries((a.mongos || []).map(m => [m.host, m]));
        for (const m of b.mongos || []) {
            const o = mA[m.host];
            if (o && o.up !== m.up) addEvent(m.up ? 'good' : 'bad', `mongos ${m.host} ${m.up ? 'знову доступний' : 'недоступний'}`);
        }
        return changedServers;
    }

    function renderServers(t, flash) {
        $('cl-servers').innerHTML = (t.servers || []).map(s => {
            const members = [...(s.members || [])].sort((x, y) => x.rs.localeCompare(y.rs));
            return `<div class="server ${s.up ? '' : 'down'} ${flash.has(s.name) ? 'flash' : ''}">
                <div class="server-head"><span class="name">${esc(s.name)}</span><span class="spacer"></span>
                    ${s.up ? `<span class="badge good">● працює</span>` : `<span class="badge bad">✘ DOWN</span>`}</div>
                ${members.map(m => `<div class="member">
                    <div><div class="rs">${esc(m.rs)}</div><div class="host">:${esc(String(m.host).split(':')[1] || m.host)}</div></div>
                    <div><span class="st ${stClass(m.state)}">${esc(m.state)}</span></div>
                    <div class="lag">${m.state === 'DOWN' ? '—' : m.state === 'PRIMARY' ? `up ${esc(fmt.uptime(m.uptime_sec))}` : `lag ${esc(fmt.num(m.lag_sec || 0, 1))} с`}</div>
                </div>`).join('') || '<div class="empty small">немає членів</div>'}
            </div>`;
        }).join('');
    }

    function renderRS(t) {
        const memberStates = {};
        for (const s of t.servers || []) for (const m of s.members || []) (memberStates[m.rs] = memberStates[m.rs] || []).push(m);
        $('cl-rs').innerHTML = `<table class="tbl"><thead><tr><th>Реплік-сет</th><th>PRIMARY</th><th>Члени</th><th class="r">Up</th><th>Більшість</th><th>Запис</th></tr></thead><tbody>${
            (t.replica_sets || []).map(r => `<tr>
                <td class="mono"><b>${esc(r.name)}</b></td>
                <td class="mono">${r.primary ? esc(r.primary) : '<span class="badge bad">немає</span>'}</td>
                <td>${(memberStates[r.name] || []).sort((a, b) => a.host.localeCompare(b.host)).map(m => `<span class="st ${stClass(m.state)}" style="min-width:0;margin-right:4px" title="${esc(m.host)}">${esc(m.host.split(':')[0].replace('mongo-node-', ''))}</span>`).join('')}</td>
                <td class="r mono">${r.members_up}/${r.members_total}</td>
                <td>${r.has_majority ? '<span class="badge good">✔ так</span>' : '<span class="badge bad">✘ ні</span>'}</td>
                <td>${r.writable ? '<span class="badge good">✔ writable</span>' : '<span class="badge bad">✘ read-only</span>'}</td>
            </tr>`).join('')}</tbody></table>`;
        $('cl-mongos').innerHTML = (t.mongos || []).map(m => `<span class="pill ${m.up ? 'ok' : 'bad'}"><i class="dot"></i><span class="mono">${esc(m.host)}</span><span class="ms">${m.up ? esc(fmt.ms(m.ping_ms)) : 'DOWN'}</span></span>`).join('') || '<span class="muted small">—</span>';
    }

    function renderShards(t) {
        const shards = t.shards || [];
        const colors = ['--s-mongo', '--s-elastic', '--s-neo4j', '--s-redis'];
        Charts.bars($('cl-shards-chart'), shards.map((s, i) => ({ label: s.shard, value: s.docs, color: colors[i % 4], tipLabel: 'документів' })), { height: 170, label: 'документів' });
        const total = shards.reduce((a, s) => a + (s.docs || 0), 0) || 1;
        $('cl-shards-table').innerHTML = `<table class="tbl"><thead><tr><th>Шард</th><th class="r">Документів</th><th class="r">Частка</th><th class="r">Chunks</th><th class="r">Розмір</th></tr></thead><tbody>${
            shards.map(s => `<tr><td class="mono">${esc(s.shard)}</td><td class="r mono">${fmt.int(s.docs)}</td><td class="r mono">${fmt.pct(s.docs / total)}</td><td class="r mono">${fmt.int(s.chunks)}</td><td class="r mono">${fmt.num(s.size_mb, 1)} МБ</td></tr>`).join('')}</tbody></table>`;
        $('cl-shardkey').textContent = `ключ: ${Object.entries(t.shard_key || {}).map(([k, v]) => `${k}: ${v}`).join(', ') || '—'} · балансувальник ${t.balancer_running ? 'працює' : 'неактивний'}`;
    }

    async function pollTopology(visible) {
        let t;
        try { t = await api.topology(); }
        catch (e) {
            if (visible) { $('cl-error').innerHTML = errorHtml(e, '', true); $('cl-servers').classList.add('stale'); }
            return;
        }
        $('cl-error').innerHTML = '';
        $('cl-servers').classList.remove('stale');
        let flash = new Set();
        if (prev) flash = diff(prev, t);
        else if (!events.length) addEvent('info', 'Моніторинг топології розпочато');
        prev = t;
        if (!visible) return;
        renderServers(t, flash);
        renderRS(t);
        renderShards(t);
        renderEvents();
        $('cl-meta').textContent = `${t.sharded ? 'шардовано' : 'не шардовано'} · оновлено ${fmt.time(t.ts)}`;
    }

    const STATE = { up: ['good', 'пише'], readonly: ['warn', 'лише читання'], down: ['bad', 'недоступна'], unknown: ['', '?'] };
    const MODE = { queue: 'Redis', disk: 'диск', redistribute: 'на інші шарди' };

    function renderMongoQueue(q) {
        if (!q) return;
        if (!q.enabled) { $('cl-mq').innerHTML = `<div class="muted small">${esc(q.reason || 'вимкнено')}</div>`; return; }
        const lim = $('mq-limit');
        if (document.activeElement !== lim) lim.value = q.max_queue;
        $('cl-mq').innerHTML = `<table class="tbl"><thead><tr><th>Шарда</th><th>Стан</th><th class="r">Запис, док/с</th><th class="r">У чергу, док/с</th><th class="r">Дозапис, док/с</th><th class="r">Черга</th><th>Де зберігається</th><th class="r">Дозаписано</th><th class="r">Втрачено (очищено)</th><th></th></tr></thead><tbody>${
            q.shards.map(s => {
                const [cls, txt] = STATE[s.state] || ['', s.state];
                const qn = s.queue.total;
                const parts = [s.queue.redis && `Redis ${fmt.int(s.queue.redis)}`, s.queue.memory && `пам'ять ${fmt.int(s.queue.memory)}`,
                    s.queue.disk && `диск ${fmt.int(s.queue.disk)}`, s.queue.spill && `на інших шардах ${fmt.int(s.queue.spill)}`].filter(Boolean).join(' · ');
                return `<tr class="${s.overflow ? 'row-bad' : ''}"><td class="mono">${esc(s.name)}</td>
                    <td><span class="badge ${cls}">${esc(txt)}</span>${s.breaker_open ? ' <span class="badge warn" title="circuit breaker відкритий">CB</span>' : ''}</td>
                    <td class="r mono">${fmt.int(s.rps)}</td><td class="r mono">${fmt.int(s.queued_rps)}</td><td class="r mono">${fmt.int(s.drained_rps)}</td>
                    <td class="r mono"><b>${fmt.int(qn)}</b><div class="progress" style="margin-top:3px;min-width:80px"><div style="width:${Math.min(100, qn / (q.max_queue || 1) * 100).toFixed(1)}%;background:var(--${s.overflow ? 'bad' : 'warn'}-dot)"></div></div></td>
                    <td class="small">${esc(MODE[s.mode] || s.mode)}${parts ? `<div class="muted mono">${esc(parts)}</div>` : ''}</td>
                    <td class="r mono">${fmt.int(s.drained_total)}</td><td class="r mono">${fmt.int(s.dropped_total)}</td>
                    <td>${s.overflow ? '<span class="badge bad">переповнена</span>' : ''}</td></tr>`;
            }).join('')}</tbody></table>`;
        $('cl-mq-note').innerHTML = `Стан шарди — з heartbeat драйвера (окремий клієнт на кожен replica set, реакція ~1–2 с). Ліміт черги однієї шарди ${fmt.int(q.max_queue)}: при переповненні генератор стає на паузу і з'являється сповіщення з вибором дії. Вільно на диску для черги: ${fmt.num(q.disk_free_gb, 1)} ГБ.${q.blocked ? ` <b style="color:var(--bad)">${esc(q.blocked)}</b>` : ''}`;
    }

    async function pollOutbox() {
        const box = $('cl-outbox');
        let ob, rs = {};
        try { ob = await api.outbox(); } catch (e) { box.innerHTML = errorHtml(e, '', true); return; }
        try { rs = await api.resyncStatus(); } catch (e) { rs = {}; }
        const row = (key, label) => {
            const o = ob[key] || {}, r = rs[key] || {};
            const pct = r.total ? r.done / r.total : 0;
            return `<div style="margin-bottom:12px">
                <div class="row"><b>${label}</b>
                    <span class="badge ${o.size > 0 ? 'warn' : 'good'} mono">${fmt.int(o.size)} у черзі</span>
                    ${o.needs_resync ? '<span class="badge bad">потрібен resync</span>' : ''}
                    <span class="spacer"></span>
                    <button class="btn sm ${o.needs_resync ? 'primary' : ''}" data-resync="${key}" ${r.running ? 'disabled' : ''}>${r.running ? 'Виконується…' : '⟳ Resync'}</button></div>
                <div class="progress" style="margin-top:6px"><div style="width:${r.running ? (pct * 100).toFixed(1) : o.size ? Math.min(100, o.size / (ob.max_size || 1) * 100).toFixed(2) : 0}%;${r.running ? '' : 'background:var(--warn-dot)'}"></div></div>
                <div class="small muted mono" style="margin-top:3px">${r.running ? `resync: ${fmt.int(r.done)} / ${fmt.int(r.total)} (${fmt.pct(pct, 0)})` : r.total ? `останній resync: ${fmt.int(r.done)} / ${fmt.int(r.total)}` : 'resync не запускався'}${r.error ? ` · <span style="color:var(--bad)">${esc(r.error)}</span>` : ''}</div>
            </div>`;
        };
        box.innerHTML = row('elastic', 'Elasticsearch') + row('neo4j', 'Neo4j')
            + `<div class="small muted">Реконсилятор: ${ob.reconciler_running ? '<span class="badge good">працює</span>' : '<span class="badge warn">зупинено</span>'} · ліміт outbox ${fmt.int(ob.max_size)} (далі — повний resync)</div>`;
    }

    App.register('cluster', {
        init() {
            $('demo-cmds').innerHTML = DEMO.map(d => `<div class="cmd"><code>${esc(d.cmd)}</code><button class="btn xs" data-copy="${esc(d.cmd)}">Копіювати</button></div><div class="expect">${esc(d.expect)}</div>`).join('');
            $('demo-cmds').addEventListener('click', e => { const b = e.target.closest('[data-copy]'); if (b) copyText(b.dataset.copy); });
            $('cl-clear-events').addEventListener('click', () => { events = []; try { sessionStorage.removeItem('cluster-events'); } catch (e) { /* */ } renderEvents(); });
            $('cl-outbox').addEventListener('click', async e => {
                const b = e.target.closest('[data-resync]'); if (!b) return;
                if (!confirm(`Запустити повну ресинхронізацію ${b.dataset.resync === 'elastic' ? 'Elasticsearch' : 'Neo4j'} з MongoDB?`)) return;
                b.disabled = true;
                try { await api.resync(b.dataset.resync); toast('Resync запущено', 'good'); } catch (err) { toast('Resync: ' + errorShort(err), 'bad'); }
                outboxTask.kick();
            });
            renderEvents();
            App.on('mq', q => { if (App.currentTab === 'cluster') renderMongoQueue(q); });
            $('mq-limit-set').addEventListener('click', async () => {
                const v = +$('mq-limit').value;
                try { const r = await api.mongoQueueLimit(v); toast(`Ліміт черги: ${fmt.int(r.max_queue)}`, 'good'); }
                catch (e) { toast('Ліміт: ' + errorShort(e), 'bad'); }
            });
        },
        show() { renderMongoQueue(App.mq); },
    });

    Poller.add('topology', pollTopology, 1000, { tab: 'cluster', hiddenInterval: 3000 });
    const outboxTask = Poller.add('outbox', pollOutbox, 2000, { tab: 'cluster' });
})();
