/**
 * Головна логіка UI.
 * Єдина секція: текст є → Elasticsearch, тексту нема → MongoDB.
 */

const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const hl = s => esc(s).replace(/&lt;(\/?)em&gt;/g, '<$1em>'); // з ES дозволяємо тільки <em>
const fmt = sec => Math.floor(sec / 60) + ':' + String(sec % 60).padStart(2, '0');
const tags = ts => (ts || []).map(t => `<span class="topic-tag">${esc(t)}</span>`).join('');

document.addEventListener('DOMContentLoaded', () => {

    let currentPage = 1, totalPages = 1, wasRunning = false, lastCount = 0, lastLoaded = null, lastGrowth = 0;

    // --- Генератор ---
    const slider = $('speed-slider');
    let speedTimeout = null;

    slider.addEventListener('input', () => {
        $('speed-value').textContent = slider.value;
        clearTimeout(speedTimeout);
        speedTimeout = setTimeout(() => api.setSpeed(parseInt(slider.value)).catch(console.error), 300);
    });
    $('btn-start').addEventListener('click', () => api.startGenerator().then(updateStats).catch(console.error));
    $('btn-stop').addEventListener('click', () => { lastGrowth = 0; api.stopGenerator().then(updateStats).catch(console.error); });
    $('btn-reset').addEventListener('click', () => { if (confirm('Очистити всі дані?')) api.resetData().then(() => { lastGrowth = 0; lastLoaded = null; updateStats(); loadResults(1); }).catch(console.error); });

    // --- Статистика (polling) ---
    async function updateStats() {
        try {
            const s = await api.getStats();
            const set = (id, v) => { $(id).textContent = v; };
            const g = s.generator || {};
            const neo4j = Object.values(s.neo4j_nodes || {}).reduce((a, b) => a + b, 0);

            set('stat-mongo', s.mongo_count.toLocaleString());
            set('stat-elastic', s.elastic_count.toLocaleString());
            set('stat-neo4j', neo4j.toLocaleString());
            set('stat-cache-hits', s.cache.cache_hits.toLocaleString());
            set('stat-cache-rate', (s.cache.hit_rate * 100).toFixed(1) + '%');
            set('stat-queries', s.cache.total_queries.toLocaleString());
            set('stat-speed', g.speed ?? 0);
            set('stat-loaded', (g.total_loaded ?? 0).toLocaleString());
            set('gen-loaded', (g.total_loaded ?? 0).toLocaleString());

            const loaded = g.total_loaded ?? 0;
            if (lastLoaded !== null && loaded > lastLoaded) lastGrowth = Date.now();
            lastLoaded = loaded;
            const running = !!g.running || Date.now() - lastGrowth < Math.max(3000, 200000 / (g.speed || 1));

            $('gen-status').textContent = running ? 'Running' : 'Stopped';
            $('gen-status').classList.toggle('running', running);
            $('btn-start').disabled = running;

            // Автооновлення списку при зміні кількості
            if ((s.mongo_count !== lastCount) || (wasRunning && !running)) loadResults(currentPage);
            wasRunning = running;
            lastCount = s.mongo_count;
        } catch (e) {
            console.error('Stats error:', e);
        }
    }
    setInterval(updateStats, 1000);
    updateStats();

    // --- Фільтри ---
    const durMin = $('dur-min'), durMax = $('dur-max');
    const searchInput = $('search-input');

    function getFilters() {
        const f = {
            topic: $('filter-topic').value || undefined,
            year: $('filter-year').value || undefined,
        };
        if (+durMin.value > 5) f.min_duration = durMin.value * 60;
        if (+durMax.value < 180) f.max_duration = durMax.value * 60;
        return f;
    }

    [durMin, durMax].forEach(el => el.addEventListener('input', () => {
        if (+durMin.value > +durMax.value) (el === durMin ? durMax : durMin).value = el.value;
        $('dur-min-val').textContent = durMin.value;
        $('dur-max-val').textContent = durMax.value;
    }));

    // --- Єдиний список результатів ---

    async function loadResults(page = 1) {
        const query = searchInput.value.trim();
        currentPage = page;

        try {
            if (query) {
                await loadFromES(query, page);
            } else {
                await loadFromMongo(page);
            }
        } catch (e) {
            console.error('Load error:', e);
            $('results-info').innerHTML = '';
            $('results-list').innerHTML = '<p>Помилка завантаження</p>';
        }

        $('page-info').textContent = `${currentPage} / ${totalPages}`;
        $('btn-prev').disabled = currentPage <= 1;
        $('btn-next').disabled = currentPage >= totalPages;
    }

    async function loadFromES(query, page) {
        const f = getFilters();
        if (f.year) f.year = parseInt(f.year);
        const r = await api.search(query, { ...f, page, page_size: 20 });

        totalPages = Math.max(1, Math.ceil(r.total / r.page_size));

        // Фасети
        const fc = r.facets || {};
        const facetRow = (title, o) => Object.keys(o || {}).length
            ? `<div><b>${title}:</b> ${Object.entries(o).map(([k, v]) => `<span class="topic-tag">${esc(k)} (${esc(v)})</span>`).join('')}</div>`
            : '';
        $('facets').innerHTML = facetRow('Теми', fc.topics) + facetRow('Роки', fc.years);

        if (!r.total) {
            $('results-info').innerHTML = `<p>Нічого не знайдено за запитом «${esc(query)}»</p>`;
            $('results-list').innerHTML = '';
            return;
        }

        $('results-info').innerHTML = `<p>Знайдено: ${r.total.toLocaleString()} (Elasticsearch)</p>`;
        $('results-list').innerHTML = r.hits.map(h => {
            const hs = h.highlights || {};
            const snippet = (hs.description || hs.transcript || [])[0];
            return `
            <div class="episode-item" data-go="episode/${esc(h.episode_id)}">
                <h3>${hl((hs.title || [])[0] || h.title)}<span class="score">score ${Number(h.score).toFixed(1)}</span></h3>
                <div class="meta">
                    ${esc(h.show_title)} | ${esc(h.published)} | ${Math.round(h.duration_sec / 60)} хв
                    ${tags(h.topics)}
                </div>
                ${snippet ? `<p>${hl(snippet)}</p>` : ''}
            </div>`;
        }).join('');
    }

    async function loadFromMongo(page) {
        const r = await api.listEpisodes({ page, page_size: 20, ...getFilters() });

        totalPages = r.pages || 1;
        $('facets').innerHTML = '';

        if (!r.items.length) {
            $('results-info').innerHTML = '';
            $('results-list').innerHTML = '<p>Епізодів немає</p>';
            return;
        }

        $('results-info').innerHTML = `<p>Всього: ${r.total.toLocaleString()} (MongoDB)</p>`;
        $('results-list').innerHTML = r.items.map(ep => `
            <div class="episode-item" data-go="episode/${esc(ep.episode_id)}">
                <h3>${esc(ep.title)}</h3>
                <div class="meta">
                    ${esc(ep.show_title)} | ${esc(ep.published)} | ${Math.round(ep.duration_sec / 60)} хв
                    ${tags(ep.topics)}
                    ${ep.guest_names && ep.guest_names.length ? '| Гості: ' + ep.guest_names.map(esc).join(', ') : ''}
                </div>
            </div>`).join('');
    }

    // --- Події ---
    $('btn-search').addEventListener('click', () => loadResults(1));
    searchInput.addEventListener('keydown', e => { if (e.key === 'Enter') loadResults(1); });
    // Очистка пошуку — повернення до MongoDB
    searchInput.addEventListener('input', () => { if (!searchInput.value.trim()) loadResults(1); });

    $('btn-prev').addEventListener('click', () => loadResults(currentPage - 1));
    $('btn-next').addEventListener('click', () => loadResults(currentPage + 1));

    ['filter-topic', 'filter-year', 'dur-min', 'dur-max']
        .forEach(id => $(id).addEventListener('change', () => loadResults(1)));

    // --- Модальне вікно + hash-роутинг (#episode/ID, #person/ID) ---
    const modal = $('modal');
    const show = html => { $('modal-body').innerHTML = html; modal.hidden = false; };

    document.addEventListener('click', e => {
        const a = e.target.closest('[data-go]');
        if (a) location.hash = a.dataset.go;
        else if (e.target === modal || e.target.id === 'modal-close') location.hash = '';
    });

    async function fill(id, promise, render) {
        let html;
        try {
            const list = await promise;
            html = list.length ? list.map(render).join('') : '<p class="meta">Немає</p>';
        } catch (e) {
            html = '<p class="meta">Недоступно</p>';
        }
        const el = $(id);
        if (el) el.innerHTML = html;
    }

    async function openEpisode(id) {
        show('<p>Завантаження...</p>');
        try {
            const ep = await api.getEpisode(id);
            const guests = (ep.guest_ids || []).map((gid, i) =>
                `<span class="link" data-go="person/${esc(gid)}">${esc((ep.guest_names || [])[i] || gid)}</span>`).join(', ');
            const chapters = (ep.chapters || []).map(c => `<li><b>${fmt(c.start_sec)}</b> ${esc(c.title)}</li>`).join('');
            const sponsors = (ep.sponsors || []).map(s => esc(s.name) + (s.promo_code ? ` (промокод: ${esc(s.promo_code)})` : '')).join(', ');
            const r = ep.ratings;

            const parts = ep.transcript ? ep.transcript.split(/\[([^\]]+)\]:/).slice(1) : [];
            let transcript = '';
            for (let i = 0; i < parts.length; i += 2) {
                transcript += `<p><b>${esc(parts[i])}:</b> ${esc((parts[i + 1] || '').trim())}</p>`;
            }

            show(`
                <h2>${esc(ep.title)}</h2>
                <div class="meta">${esc(ep.show_title)} | ${esc(ep.published)} | ${Math.round(ep.duration_sec / 60)} хв</div>
                <div>${tags(ep.topics)}</div>
                <p>${esc(ep.description)}</p>
                ${guests ? `<h4>Гості</h4><p>${guests}</p>` : ''}
                ${chapters ? `<h4>Розділи</h4><ul class="chapters">${chapters}</ul>` : ''}
                ${sponsors ? `<h4>Спонсори</h4><p>${sponsors}</p>` : ''}
                ${r && r.score != null ? `<h4>Рейтинг</h4><p>${esc(r.score)} (${esc(r.count)} оцінок${r.source ? ', ' + esc(r.source) : ''})</p>` : ''}
                ${transcript ? `<h4>Транскрипт</h4><div class="transcript">${transcript}</div>` : ''}
                <h4>Інші епізоди з цим гостем</h4><div id="rec-guest"><p class="meta">...</p></div>
                <h4>Схожі подкасти</h4><div id="rec-topic"><p class="meta">...</p></div>`);

            fill('rec-guest', api.recommendByGuest(ep.episode_id), r =>
                `<div class="rec-item" data-go="episode/${esc(r.episode_id)}">${esc(r.title)} <span class="meta">${esc(r.show_title)}</span></div>`);
            fill('rec-topic', api.recommendByTopic(ep.show_id), r =>
                `<div class="rec-item">${esc(r.show_title)} ${tags(r.common)}</div>`);
        } catch (e) {
            show('<p>Не вдалося завантажити епізод</p>');
        }
    }

    async function openPerson(id) {
        show('<p>Завантаження...</p>');
        try {
            const p = await api.getPerson(id);
            const list = (arr, render) => arr && arr.length ? arr.map(render).join('') : '<p class="meta">Немає</p>';
            show(`
                <h2>${esc(p.name)}</h2>
                <p class="meta">Всього появ: ${esc(p.total_appearances)}</p>
                <h4>Ведучий подкастів</h4>
                ${list(p.hosted_shows, s => `<div class="rec-item">${esc(s.show_title || s.title || s.show_id || s)}</div>`)}
                <h4>Появи як гість</h4>
                ${list(p.guest_appearances, a => `<div class="rec-item" data-go="episode/${esc(a.episode_id)}">${esc(a.title)} <span class="meta">${esc(a.show_title)} | ${esc(a.published)}</span></div>`)}`);
        } catch (e) {
            show('<p>Не вдалося завантажити профіль</p>');
        }
    }

    function route() {
        const [kind, id] = decodeURIComponent(location.hash.slice(1)).split('/');
        if (kind === 'episode' && id) openEpisode(id);
        else if (kind === 'person' && id) openPerson(id);
        else modal.hidden = true;
    }
    window.addEventListener('hashchange', route);

    // =======================================================================
    // Гості (Neo4j)
    // =======================================================================

    // Пошук гостя по імені
    const guestInput = $('guest-search');

    async function searchGuests() {
        const name = guestInput.value.trim();
        if (!name) return;
        try {
            const list = await api.searchPersons(name);
            $('guest-results').innerHTML = list.length
                ? `<p>Знайдено: ${list.length}</p>` + list.map(p => `
                    <div class="episode-item" data-go="person/${esc(p.person_id)}">
                        <h3>${esc(p.name)}</h3>
                        <div class="meta">${esc(p.episodes)} епізодів | ${esc(p.shows)} шоу | <code>${esc(p.person_id)}</code></div>
                    </div>`).join('')
                : '<p>Нікого не знайдено</p>';
        } catch (e) {
            $('guest-results').innerHTML = '<p>Помилка пошуку</p>';
        }
    }

    $('btn-guest-search').addEventListener('click', searchGuests);
    guestInput.addEventListener('keydown', e => { if (e.key === 'Enter') searchGuests(); });

    // Топ гостей
    $('btn-top-guests').addEventListener('click', async () => {
        $('top-guests-results').innerHTML = '<p class="meta">Завантаження...</p>';
        try {
            const list = await api.topGuests(20);
            $('top-guests-results').innerHTML = list.length
                ? `<table class="data-table"><thead><tr><th>Гість</th><th>Шоу</th><th>Епізодів</th><th>Приклади шоу</th></tr></thead><tbody>`
                  + list.map(g => `<tr data-go="person/${esc(g.person_id)}">
                        <td>${esc(g.name)}</td><td>${esc(g.shows_count)}</td><td>${esc(g.episodes_count)}</td>
                        <td>${(g.show_names || []).map(esc).join(', ')}</td></tr>`).join('')
                  + '</tbody></table>'
                : '<p>Немає даних</p>';
        } catch (e) {
            $('top-guests-results').innerHTML = '<p>Помилка</p>';
        }
    });

    // Найкоротший шлях між гостями
    $('btn-shortest-path').addEventListener('click', async () => {
        const p1 = $('path-person1').value.trim();
        const p2 = $('path-person2').value.trim();
        if (!p1 || !p2) return;
        $('path-results').innerHTML = '<p class="meta">Шукаю шлях...</p>';
        try {
            const r = await api.shortestPath(p1, p2);
            if (r.path_length < 0 || !r.path_nodes.length) {
                $('path-results').innerHTML = '<p>Шлях не знайдено</p>';
                return;
            }
            const icons = { person: '👤', episode: '🎙', show: '📻' };
            $('path-results').innerHTML = `<p>Довжина шляху: ${r.path_length}</p>
                <div class="path-chain">${r.path_nodes.map(n => {
                    const icon = icons[n.type] || '';
                    const go = n.type === 'person' ? `person/${n.id}` : n.type === 'episode' ? `episode/${n.id}` : '';
                    return `<span class="path-node${go ? ' link' : ''}" ${go ? `data-go="${esc(go)}"` : ''}>${icon} ${esc(n.label)} <code>${esc(n.type)}</code></span>`;
                }).join(' → ')}</div>`;
        } catch (e) {
            $('path-results').innerHTML = '<p>Помилка</p>';
        }
    });

    // =======================================================================
    // Шоу (Neo4j)
    // =======================================================================

    // Список шоу
    async function loadShows() {
        const topic = $('show-topic-filter').value || undefined;
        $('shows-list').innerHTML = '<p class="meta">Завантаження...</p>';
        try {
            const list = await api.listShows(topic);
            $('shows-list').innerHTML = list.length
                ? `<table class="data-table"><thead><tr><th>Шоу</th><th>Теми</th><th>Епізодів</th><th>Гостей</th><th>ID</th></tr></thead><tbody>`
                  + list.map(s => `<tr>
                        <td><b>${esc(s.show_title)}</b></td><td>${tags(s.topics)}</td>
                        <td>${esc(s.episode_count)}</td><td>${esc(s.guest_count)}</td>
                        <td><code>${esc(s.show_id)}</code></td></tr>`).join('')
                  + '</tbody></table>'
                : '<p>Немає шоу</p>';
        } catch (e) {
            $('shows-list').innerHTML = '<p>Помилка</p>';
        }
    }

    $('btn-load-shows').addEventListener('click', loadShows);

    // Спільні гості між двома шоу
    $('btn-common-guests').addEventListener('click', async () => {
        const s1 = $('common-show1').value.trim();
        const s2 = $('common-show2').value.trim();
        if (!s1 || !s2) return;
        $('common-guests-results').innerHTML = '<p class="meta">Шукаю спільних гостей...</p>';
        try {
            const list = await api.commonGuests(s1, s2);
            if (!list.length) {
                $('common-guests-results').innerHTML = '<p>Спільних гостей не знайдено</p>';
                return;
            }
            $('common-guests-results').innerHTML = `<p>Знайдено: ${list.length} спільних гостей</p>`
                + `<table class="data-table"><thead><tr><th>Гість</th><th>Епізоди шоу 1</th><th>Епізоди шоу 2</th></tr></thead><tbody>`
                + list.map(g => `<tr data-go="person/${esc(g.person_id)}">
                    <td>${esc(g.name)}</td>
                    <td>${(g.show1_episodes || []).map(esc).join(', ') || '—'}</td>
                    <td>${(g.show2_episodes || []).map(esc).join(', ') || '—'}</td></tr>`).join('')
                + '</tbody></table>';
        } catch (e) {
            $('common-guests-results').innerHTML = '<p>Помилка</p>';
        }
    });

    // Початкове завантаження
    loadResults(1);
    route();
});
