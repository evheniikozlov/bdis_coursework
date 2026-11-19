/**
 * Головна логіка UI.
 * Богдан розширює цей файл на гілці feature/frontend.
 */

const $ = id => document.getElementById(id);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const hl = s => esc(s).replace(/&lt;(\/?)em&gt;/g, '<$1em>'); // з ES дозволяємо тільки <em>
const fmt = sec => Math.floor(sec / 60) + ':' + String(sec % 60).padStart(2, '0');
const tags = ts => (ts || []).map(t => `<span class="topic-tag">${esc(t)}</span>`).join('');

document.addEventListener('DOMContentLoaded', () => {

    let currentPage = 1, listEmpty = true, wasRunning = false, lastCount = 0, lastLoaded = null, lastGrowth = 0;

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

            // "працює", якщо бекенд так каже АБО записи завантажувались зовсім недавно
            const loaded = g.total_loaded ?? 0;
            if (lastLoaded !== null && loaded > lastLoaded) lastGrowth = Date.now();
            lastLoaded = loaded;
            const running = !!g.running || Date.now() - lastGrowth < Math.max(3000, 200000 / (g.speed || 1));

            $('gen-status').textContent = running ? 'Running' : 'Stopped';
            $('gen-status').classList.toggle('running', running);
            $('btn-start').disabled = running; // Stop завжди активний

            // список епізодів оновлюється, коли з'явились дані або генератор зупинився
            if ((listEmpty && s.mongo_count !== lastCount) || (wasRunning && !running)) loadEpisodes(currentPage);
            wasRunning = running;
            lastCount = s.mongo_count;
        } catch (e) {
            console.error('Stats error:', e);
        }
    }
    setInterval(updateStats, 1000);
    updateStats();

    // --- Фільтри (спільні для пошуку та списку епізодів) ---
    const durMin = $('dur-min'), durMax = $('dur-max');

    function filters() {
        const f = {
            topic: $('filter-topic').value || undefined,
            year: $('filter-year').value || undefined,
            language: $('filter-lang').value || undefined,
        };
        if (+durMin.value > 5) f.min_duration = durMin.value * 60;    // хвилини -> секунди
        if (+durMax.value < 180) f.max_duration = durMax.value * 60;
        return f;
    }

    [durMin, durMax].forEach(el => el.addEventListener('input', () => {
        if (+durMin.value > +durMax.value) (el === durMin ? durMax : durMin).value = el.value;
        $('dur-min-val').textContent = durMin.value;
        $('dur-max-val').textContent = durMax.value;
    }));

    // --- Пошук ---
    const searchInput = $('search-input');

    async function doSearch() {
        const query = searchInput.value.trim();
        if (!query) return;
        const f = filters();
        if (f.year) f.year = parseInt(f.year);
        try {
            renderSearch(await api.search(query, f));
        } catch (e) {
            $('facets').innerHTML = '';
            $('search-results').innerHTML = '<p>Помилка пошуку</p>';
        }
    }

    function renderSearch(r) {
        const fc = r.facets || {};
        const facetRow = (title, o) => Object.keys(o || {}).length
            ? `<div><b>${title}:</b> ${Object.entries(o).map(([k, v]) => `<span class="topic-tag">${esc(k)} (${esc(v)})</span>`).join('')}</div>`
            : '';
        $('facets').innerHTML = facetRow('Теми', fc.topics) + facetRow('Роки', fc.years);

        if (!r.total) {
            $('search-results').innerHTML = '<p>Нічого не знайдено</p>';
            return;
        }
        $('search-results').innerHTML = `<p>Знайдено: ${esc(r.total)}</p>` + r.hits.map(h => {
            const hs = h.highlights || {};
            const snippet = (hs.description || hs.transcript || [])[0];
            return `
            <div class="search-hit" data-go="episode/${esc(h.episode_id)}">
                <h3>${hl((hs.title || [])[0] || h.title)}<span class="score">score ${Number(h.score).toFixed(1)}</span></h3>
                <div class="meta">
                    ${esc(h.show_title)} | ${esc(h.published)} | ${Math.round(h.duration_sec / 60)} хв
                    ${tags(h.topics)}
                </div>
                ${snippet ? `<p>${hl(snippet)}</p>` : ''}
            </div>`;
        }).join('');
    }

    $('btn-search').addEventListener('click', doSearch);
    searchInput.addEventListener('keydown', e => { if (e.key === 'Enter') doSearch(); });

    // --- Список епізодів ---
    async function loadEpisodes(page = 1) {
        try {
            const r = await api.listEpisodes({ page, page_size: 20, ...filters() });
            currentPage = page;
            listEmpty = !r.items.length;
            $('episodes-list').innerHTML = r.items.length ? r.items.map(ep => `
                <div class="episode-item" data-go="episode/${esc(ep.episode_id)}">
                    <h3>${esc(ep.title)}</h3>
                    <div class="meta">
                        ${esc(ep.show_title)} | ${esc(ep.published)} | ${Math.round(ep.duration_sec / 60)} хв
                        ${tags(ep.topics)}
                        ${ep.guest_names && ep.guest_names.length ? '| Гості: ' + ep.guest_names.map(esc).join(', ') : ''}
                    </div>
                </div>`).join('') : '<p>Епізодів немає</p>';
            $('page-info').textContent = `${r.page} / ${r.pages}`;
            $('btn-prev').disabled = r.page <= 1;
            $('btn-next').disabled = r.page >= r.pages;
        } catch (e) {
            console.error('Episodes error:', e);
        }
    }

    $('btn-prev').addEventListener('click', () => loadEpisodes(currentPage - 1));
    $('btn-next').addEventListener('click', () => loadEpisodes(currentPage + 1));

    const onFilterChange = () => { loadEpisodes(1); if (searchInput.value.trim()) doSearch(); };
    ['filter-topic', 'filter-year', 'filter-lang', 'dur-min', 'dur-max']
        .forEach(id => $(id).addEventListener('change', onFilterChange));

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
            const chapters = (ep.chapters || []).map(c => `<li><b>${fmt(c.start_sec)}</b>${esc(c.title)}</li>`).join('');
            const sponsors = (ep.sponsors || []).map(s => esc(s.name) + (s.promo_code ? ` (промокод: ${esc(s.promo_code)})` : '')).join(', ');
            const r = ep.ratings;

            // transcript: "[Speaker]: text [Speaker2]: text" -> абзаци по спікерах
            const parts = ep.transcript ? ep.transcript.split(/\[([^\]]+)\]:/).slice(1) : [];
            let transcript = '';
            for (let i = 0; i < parts.length; i += 2) {
                transcript += `<p><b>${esc(parts[i])}:</b> ${esc((parts[i + 1] || '').trim())}</p>`;
            }

            show(`
                <h2>${esc(ep.title)}</h2>
                <div class="meta">${esc(ep.show_title)} | ${esc(ep.published)} | ${Math.round(ep.duration_sec / 60)} хв | ${esc(ep.language)}</div>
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

    // Початкове завантаження
    loadEpisodes(1);
    route();
});
