/**
 * Вкладка «Граф» — запити до Neo4j: пошук гостей, найкоротший шлях (з кнопками «Обрати»),
 * топ гостей, спільні гості двох подкастів, список подкастів, радіальна мережа співпраці.
 */
(() => {
    const TYPE = {
        person: { letter: 'P', go: id => `catalog/person/${id}` },
        episode: { letter: 'E', go: id => `catalog/episode/${id}` },
        show: { letter: 'S', go: id => `catalog/show/${id}` },
    };
    let showsCache = [];

    async function searchPersons() {
        const q = $('g-person-q').value.trim();
        const box = $('g-persons');
        if (!q) return;
        box.innerHTML = '<div class="loading">Пошук…</div>';
        let list;
        try { list = await api.searchPersons(q); } catch (e) { box.innerHTML = errorHtml(e); return; }
        box.innerHTML = list.length ? `<div class="small muted" style="margin-bottom:4px">Знайдено: ${list.length} · ${fmt.ms(list._serverMs ?? list._clientMs)}</div>
            <div class="table-wrap scroll-y" style="max-height:300px"><table class="tbl"><thead><tr><th>Ім'я</th><th>ID</th><th class="r">Епізодів</th><th class="r">Шоу</th><th></th></tr></thead><tbody>${
            list.map(p => `<tr data-go="catalog/person/${esc(p.person_id)}"><td><b>${esc(p.name)}</b></td><td class="id">${esc(p.person_id)}</td><td class="r mono">${fmt.int(p.episodes)}</td><td class="r mono">${fmt.int(p.shows)}</td>
                <td class="r" style="white-space:nowrap">${pickBtn(p.person_id)} <button class="btn xs" data-collab="${esc(p.person_id)}">Мережа</button></td></tr>`).join('')}</tbody></table></div>`
            : '<div class="empty">Нікого не знайдено</div>';
    }

    async function shortestPath() {
        const p1 = $('path-person1').value.trim(), p2 = $('path-person2').value.trim();
        const box = $('path-results');
        if (!p1 || !p2) { box.innerHTML = '<div class="empty small">Вкажіть два person_id (або натисніть «Обрати» біля гостей)</div>'; return; }
        box.innerHTML = '<div class="loading">Шукаю шлях…</div>';
        let r;
        try { r = await api.shortestPath(p1, p2); } catch (e) { box.innerHTML = errorHtml(e); return; }
        if (r.path_length < 0 || !(r.path_nodes || []).length) { box.innerHTML = '<div class="empty">Шлях не знайдено — люди не пов\'язані через спільні епізоди</div>'; return; }
        const nodes = r.path_nodes;
        const rel = (a, b) => {
            const pair = [a.type, b.type].sort().join('-');
            return pair === 'episode-person' ? 'APPEARED_IN' : pair === 'episode-show' ? 'BELONGS_TO' : '—';
        };
        const persons = nodes.filter(n => n.type === 'person').length;
        let html = '';
        nodes.forEach((n, i) => {
            if (i) html += `<span class="parrow">—${esc(rel(nodes[i - 1], n))}—</span>`;
            const t = TYPE[n.type] || { letter: '?', go: () => '' };
            html += `<span class="pnode ${esc(n.type)}" data-go="${esc(t.go(n.id))}" title="${esc(n.type)} ${esc(n.id)}"><span class="pi">${t.letter}</span><span class="pl">${esc(n.label || n.id)}</span></span>`;
        });
        box.innerHTML = `<div class="row small" style="margin-bottom:6px"><span class="badge info">довжина ${esc(r.path_length)} зв'язків</span><span class="badge">${persons - 2 >= 0 ? persons - 2 : 0} проміжних людей</span><span class="muted">${fmt.ms(r._serverMs ?? r._clientMs)}</span></div>
            <div class="path-chain">${html}</div>
            <div class="legend" style="margin-top:6px"><span class="li"><span class="pnode person" style="padding:0;border:0"><span class="pi">P</span></span>Person</span><span class="li"><span class="pnode episode" style="padding:0;border:0"><span class="pi">E</span></span>Episode</span><span class="li"><span class="pnode show" style="padding:0;border:0"><span class="pi">S</span></span>Show</span></div>`;
    }

    async function loadTop() {
        const box = $('g-top');
        box.innerHTML = '<div class="loading">…</div>';
        let list;
        try { list = await api.topGuests(20); } catch (e) { box.innerHTML = errorHtml(e); return; }
        box.innerHTML = list.length ? `<table class="tbl"><thead><tr><th>#</th><th>Гість</th><th class="r">Шоу</th><th class="r">Епізодів</th><th>Приклади шоу</th><th></th></tr></thead><tbody>${
            list.map((g, i) => `<tr data-go="catalog/person/${esc(g.person_id)}"><td class="mono muted">${i + 1}</td><td><b>${esc(g.name)}</b><div class="id">${esc(g.person_id)}</div></td>
                <td class="r mono"><b>${fmt.int(g.shows_count)}</b></td><td class="r mono">${fmt.int(g.episodes_count)}</td>
                <td class="small muted ellip" style="max-width:240px">${(g.show_names || []).map(esc).join(', ')}</td><td>${pickBtn(g.person_id)}</td></tr>`).join('')}</tbody></table>`
            : '<div class="empty">Немає гостей, що виступали в кількох шоу</div>';
    }

    async function loadShows() {
        const box = $('g-shows');
        box.innerHTML = '<div class="loading">…</div>';
        let list;
        try { list = await api.listShows($('g-shows-topic').value || undefined, 100); } catch (e) { box.innerHTML = errorHtml(e); return; }
        box.innerHTML = list.length ? `<table class="tbl"><thead><tr><th>Подкаст</th><th>Теми</th><th class="r">Епізодів</th><th class="r">Гостей</th><th title="Вибрати для «Спільних гостей»">Порівняти</th></tr></thead><tbody>${
            list.map(s => `<tr data-go="catalog/show/${esc(s.show_id)}"><td><b>${esc(s.show_title)}</b><div class="id">${esc(s.show_id)}</div></td><td>${tags(s.topics)}</td>
                <td class="r mono">${fmt.int(s.episode_count)}</td><td class="r mono">${fmt.int(s.guest_count)}</td>
                <td style="white-space:nowrap"><button class="btn xs" data-cg="1" data-sid="${esc(s.show_id)}">А</button> <button class="btn xs" data-cg="2" data-sid="${esc(s.show_id)}">Б</button></td></tr>`).join('')}</tbody></table>`
            : '<div class="empty">Немає подкастів</div>';
    }

    async function fillShowPickers() {
        try { showsCache = await api.listShows(undefined, 500); } catch (e) { showsCache = []; $('cg-results').innerHTML = errorHtml(e); return; }
        showsCache.sort((a, b) => a.show_id.localeCompare(b.show_id));
        const opts = showsCache.map(s => `<option value="${esc(s.show_id)}">${esc(s.show_id)} · ${esc(s.show_title)}</option>`).join('');
        const v1 = $('cg-show1').value, v2 = $('cg-show2').value;
        $('cg-show1').innerHTML = opts; $('cg-show2').innerHTML = opts;
        $('cg-show1').value = v1 || (showsCache[0] || {}).show_id || '';
        $('cg-show2').value = v2 || (showsCache[1] || {}).show_id || '';
    }

    async function commonGuests() {
        const s1 = $('cg-show1').value, s2 = $('cg-show2').value;
        const box = $('cg-results');
        if (!s1 || !s2) { box.innerHTML = '<div class="empty small">Оберіть два подкасти</div>'; return; }
        if (s1 === s2) { box.innerHTML = '<div class="empty small">Оберіть різні подкасти</div>'; return; }
        box.innerHTML = '<div class="loading">…</div>';
        let list;
        try { list = await api.commonGuests(s1, s2); } catch (e) { box.innerHTML = errorHtml(e); return; }
        box.innerHTML = list.length ? `<div class="small muted" style="margin-bottom:4px">Спільних гостей: ${list.length} · ${fmt.ms(list._serverMs ?? list._clientMs)}</div>
            <div class="table-wrap scroll-y" style="max-height:280px"><table class="tbl"><thead><tr><th>Гість</th><th>Епізоди в А</th><th>Епізоди в Б</th><th class="r">Появ</th><th></th></tr></thead><tbody>${
            list.map(g => `<tr data-go="catalog/person/${esc(g.person_id)}"><td><b>${esc(g.name)}</b><div class="id">${esc(g.person_id)}</div></td>
                <td class="small">${(g.show1_episodes || []).map(esc).join('<br>') || '—'}</td><td class="small">${(g.show2_episodes || []).map(esc).join('<br>') || '—'}</td>
                <td class="r mono">${fmt.int(g.total_appearances)}</td><td>${pickBtn(g.person_id)}</td></tr>`).join('')}</tbody></table></div>`
            : '<div class="empty">Спільних гостей не знайдено</div>';
    }

    // ---------------------------------------------------- радіальна мережа
    async function loadCollab(pid) {
        pid = (pid || $('collab-pid').value).trim();
        const box = $('collab');
        if (!pid) return;
        $('collab-pid').value = pid;
        box.innerHTML = '<div class="loading">…</div>';
        let g;
        try { g = await api.collaborations(pid, +$('collab-depth').value); } catch (e) { box.innerHTML = errorHtml(e); return; }
        const nodes = g.nodes || [];
        if (!nodes.length) { box.innerHTML = `<div class="empty">У <code>${esc(pid)}</code> немає співгостей</div>`; return; }
        const W = Math.max(360, box.clientWidth || 600), H = 430, cx = W / 2, cy = H / 2;
        const maxD = Math.max(...nodes.map(n => n.distance || 1));
        const R = Math.min(W, H) / 2 - 34;
        const pos = { [g.center]: { x: cx, y: cy, d: 0, name: '' } };
        const rings = {};
        for (const n of nodes) (rings[n.distance || 1] = rings[n.distance || 1] || []).push(n);
        for (const [d, list] of Object.entries(rings)) {
            const r = R * d / maxD;
            list.forEach((n, i) => {
                const a = (i / list.length) * Math.PI * 2 - Math.PI / 2 + (d % 2 ? 0 : Math.PI / list.length);
                pos[n.person_id] = { x: cx + r * Math.cos(a), y: cy + r * Math.sin(a), d: +d, name: n.name };
            });
        }
        let s = '';
        for (let d = 1; d <= maxD; d++) { const rr = R * d / maxD; s += `<circle class="ring" cx="${cx}" cy="${cy}" r="${rr}"/><text x="${cx - rr * 0.74}" y="${cy - rr * 0.74}" text-anchor="end" style="fill:var(--faint)">глибина ${d}</text>`; }
        for (const e of g.edges || []) {
            const a = pos[e.from], b = pos[e.to];
            if (!a || !b) continue;
            s += `<line class="edge" x1="${a.x}" y1="${a.y}" x2="${b.x}" y2="${b.y}" stroke-width="${Math.min(4, 0.8 + (e.weight || 1) * 0.6)}" opacity="${a.d === 0 || b.d === 0 ? 0.9 : 0.45}"><title>${esc(e.from)} — ${esc(e.to)}: ${esc(e.weight)} спільн. епізод.</title></line>`;
        }
        const colors = ['--accent', '--s-neo4j', '--s-elastic', '--s-redis'];
        // Підпис назовні від центру, щоб не накладався на сусідів
        const labelSvg = (p, isC, label) => {
            if (isC) return `<text x="${p.x}" y="${p.y - 16}" text-anchor="middle" style="font-weight:600">${esc(label)}</text>`;
            const a = Math.atan2(p.y - cy, p.x - cx), c = Math.cos(a), sn = Math.sin(a);
            const anchor = c > 0.12 ? 'start' : c < -0.12 ? 'end' : 'middle';
            return `<text x="${p.x + c * 11}" y="${p.y + sn * 13 + 3.5}" text-anchor="${anchor}">${esc(label)}</text>`;
        };
        const showLabels = (rings[1] || []).length <= 24;
        for (const [id, p] of Object.entries(pos)) {
            const isC = id === g.center;
            const label = isC ? id : p.name;
            s += `<g class="node" data-pid="${esc(id)}"><circle cx="${p.x}" cy="${p.y}" r="${isC ? 11 : p.d === 1 ? 7 : 5}" style="fill:var(${colors[Math.min(p.d, 3)]})"/>
                ${(isC || (showLabels && p.d === 1) || nodes.length <= 16) ? labelSvg(p, isC, label) : ''}<title>${esc(p.name || id)} (${esc(id)}) — клік: зробити центром</title></g>`;
        }
        box.innerHTML = `<div class="small muted" style="margin-bottom:4px">Центр <code>${esc(g.center)}</code> · ${nodes.length} людей · ${(g.edges || []).length} зв'язків · ${Object.entries(rings).map(([d, l]) => `рівень ${d}: ${l.length}`).join(', ')}
            ${g.fanout ? `· <span title="Супервузли: у кожної людини тисячі появ, тож обхід бере перші ${g.fanout} зв'язків APPEARED_IN кожного вузла (вага ребра — у межах цієї вибірки)">вибірка ${g.fanout} появ/вузол</span>` : ''}
            · <a href="#catalog/person/${esc(g.center)}">профіль →</a></div><svg viewBox="0 0 ${W} ${H}" width="100%" height="${H}">${s}</svg>`;
        box.querySelectorAll('.node').forEach(n => n.addEventListener('click', () => loadCollab(n.dataset.pid)));
    }

    App.register('graph', {
        init() {
            for (const [k, v] of Object.entries(TOPICS)) $('g-shows-topic').add(new Option(v, k));
            $('g-person-go').addEventListener('click', searchPersons);
            $('g-person-q').addEventListener('keydown', e => { if (e.key === 'Enter') searchPersons(); });
            $('btn-shortest-path').addEventListener('click', shortestPath);
            ['path-person1', 'path-person2'].forEach(id => $(id).addEventListener('keydown', e => { if (e.key === 'Enter') shortestPath(); }));
            $('path-swap').addEventListener('click', () => { const a = $('path-person1').value; $('path-person1').value = $('path-person2').value; $('path-person2').value = a; });
            $('g-top-go').addEventListener('click', loadTop);
            $('g-shows-topic').addEventListener('change', loadShows);
            $('cg-go').addEventListener('click', commonGuests);
            $('collab-go').addEventListener('click', () => loadCollab());
            $('collab-pid').addEventListener('keydown', e => { if (e.key === 'Enter') loadCollab(); });
            document.getElementById('tab-graph').addEventListener('click', e => {
                const c = e.target.closest('[data-collab]');
                if (c) { loadCollab(c.dataset.collab); $('collab').scrollIntoView({ behavior: 'smooth', block: 'center' }); return; }
                const b = e.target.closest('[data-cg]');
                if (b) { $('cg-show' + b.dataset.cg).value = b.dataset.sid; toast(`Подкаст ${b.dataset.cg === '1' ? 'А' : 'Б'}: ${b.dataset.sid}`); }
            });
            loadTop();
            loadShows();
            fillShowPickers().then(() => { if ($('cg-show1').value && $('cg-show2').value) commonGuests(); });
        },
        show(args) {
            // Після недоступності Neo4j — повторно завантажуємо панелі, що впали
            if ($('g-top').querySelector('.unavail')) loadTop();
            if ($('g-shows').querySelector('.unavail')) loadShows();
            if (!showsCache.length) fillShowPickers();
            if (args[0] === 'collab' && args[1]) loadCollab(args[1]);
            else if (args[0] === 'path' && args[1] && args[2]) { $('path-person1').value = args[1]; $('path-person2').value = args[2]; shortestPath(); }
        },
    });
})();
