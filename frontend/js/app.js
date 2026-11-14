/**
 * Головна логіка UI.
 * Богдан розширює цей файл на гілці feature/frontend.
 */

document.addEventListener('DOMContentLoaded', () => {

    // --- Speed Slider ---
    const slider = document.getElementById('speed-slider');
    const speedValue = document.getElementById('speed-value');
    let speedTimeout = null;

    slider.addEventListener('input', () => {
        speedValue.textContent = slider.value;
        clearTimeout(speedTimeout);
        speedTimeout = setTimeout(() => {
            api.setSpeed(parseInt(slider.value)).catch(console.error);
        }, 300);
    });

    // --- Generator Start/Stop ---
    document.getElementById('btn-start').addEventListener('click', () => {
        api.startGenerator().catch(console.error);
    });

    document.getElementById('btn-stop').addEventListener('click', () => {
        api.stopGenerator().catch(console.error);
    });

    // --- Stats Polling ---
    async function updateStats() {
        try {
            const stats = await api.getStats();
            document.getElementById('stat-mongo').textContent = stats.mongo_count.toLocaleString();
            document.getElementById('stat-elastic').textContent = stats.elastic_count.toLocaleString();

            const neo4jTotal = Object.values(stats.neo4j_nodes || {}).reduce((a, b) => a + b, 0);
            document.getElementById('stat-neo4j').textContent = neo4jTotal.toLocaleString();

            document.getElementById('stat-cache-hits').textContent = stats.cache.cache_hits.toLocaleString();
            document.getElementById('stat-cache-rate').textContent = (stats.cache.hit_rate * 100).toFixed(1) + '%';
            document.getElementById('stat-queries').textContent = stats.cache.total_queries.toLocaleString();
        } catch (e) {
            console.error('Stats error:', e);
        }
    }

    setInterval(updateStats, 1000);
    updateStats();

    // --- Search ---
    const searchInput = document.getElementById('search-input');
    const searchResults = document.getElementById('search-results');

    document.getElementById('btn-search').addEventListener('click', doSearch);
    searchInput.addEventListener('keydown', (e) => {
        if (e.key === 'Enter') doSearch();
    });

    async function doSearch() {
        const query = searchInput.value.trim();
        if (!query) return;

        const topic = document.getElementById('filter-topic').value;
        const year = document.getElementById('filter-year').value;

        try {
            const result = await api.search(query, {
                topic: topic || undefined,
                year: year ? parseInt(year) : undefined,
            });
            renderSearchResults(result);
        } catch (e) {
            searchResults.innerHTML = '<p>Помилка пошуку</p>';
        }
    }

    function renderSearchResults(result) {
        if (result.total === 0) {
            searchResults.innerHTML = '<p>Нічого не знайдено</p>';
            return;
        }

        searchResults.innerHTML = result.hits.map(hit => `
            <div class="search-hit">
                <h3>${hit.title}</h3>
                <div class="meta">
                    ${hit.show_title} | ${hit.published} | ${Math.round(hit.duration_sec / 60)} хв
                    ${hit.topics.map(t => `<span class="topic-tag">${t}</span>`).join('')}
                </div>
                ${hit.highlights.description ? `<p>${hit.highlights.description[0]}</p>` : ''}
            </div>
        `).join('');
    }

    // --- Episodes List ---
    let currentPage = 1;

    async function loadEpisodes(page = 1) {
        const topic = document.getElementById('filter-topic').value;
        const year = document.getElementById('filter-year').value;

        try {
            const result = await api.listEpisodes({
                page,
                page_size: 20,
                topic: topic || undefined,
                year: year || undefined,
            });
            renderEpisodes(result);
            currentPage = page;
        } catch (e) {
            console.error('Episodes error:', e);
        }
    }

    function renderEpisodes(result) {
        const list = document.getElementById('episodes-list');
        list.innerHTML = result.items.map(ep => `
            <div class="episode-item" data-id="${ep.episode_id}">
                <h3>${ep.title}</h3>
                <div class="meta">
                    ${ep.show_title} | ${ep.published} | ${Math.round(ep.duration_sec / 60)} хв
                    ${ep.topics.map(t => `<span class="topic-tag">${t}</span>`).join('')}
                    ${ep.guest_names.length ? '| Гості: ' + ep.guest_names.join(', ') : ''}
                </div>
            </div>
        `).join('');

        document.getElementById('page-info').textContent = `${result.page} / ${result.pages}`;
    }

    document.getElementById('btn-prev').addEventListener('click', () => {
        if (currentPage > 1) loadEpisodes(currentPage - 1);
    });
    document.getElementById('btn-next').addEventListener('click', () => {
        loadEpisodes(currentPage + 1);
    });

    // Filter changes reload episodes
    document.getElementById('filter-topic').addEventListener('change', () => loadEpisodes(1));
    document.getElementById('filter-year').addEventListener('change', () => loadEpisodes(1));

    // Initial load
    loadEpisodes(1);
});
