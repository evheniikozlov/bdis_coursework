/**
 * API client — обгортка над fetch() для бекенду (контракт: docs/API.md).
 * Базова адреса: ?api=http://host:port/api перевизначає; інакше той самий origin + /api.
 * Помилки кидаються як ApiError {status, component, detail} — 503 означає «компонент недоступний».
 */

const API_BASE = (new URLSearchParams(location.search).get('api')
    || (location.protocol === 'file:' ? 'http://localhost:8000/api' : location.origin + '/api')).replace(/\/$/, '');

class ApiError extends Error {
    constructor(status, detail, component, path) {
        super(`${status || 'network'} ${path}: ${detail || ''}`);
        this.status = status;          // 0 = мережа / таймаут
        this.detail = detail || '';
        this.component = component || null;
        this.path = path;
    }
}

function qs(params) {
    const q = new URLSearchParams();
    for (const [k, v] of Object.entries(params || {})) {
        if (v !== null && v !== '' && v !== undefined) q.set(k, v);
    }
    const s = q.toString();
    return s ? '?' + s : '';
}

const api = {
    base: API_BASE,

    async request(method, path, body, { timeout = 15000 } = {}) {
        const ctrl = new AbortController();
        const timer = setTimeout(() => ctrl.abort(), timeout);
        const t0 = performance.now();
        let resp;
        try {
            resp = await fetch(API_BASE + path, {
                method,
                headers: body !== undefined ? { 'Content-Type': 'application/json' } : {},
                body: body !== undefined ? JSON.stringify(body) : undefined,
                signal: ctrl.signal,
            });
        } catch (e) {
            throw new ApiError(0, e.name === 'AbortError' ? 'таймаут' : 'бекенд недоступний', null, path);
        } finally {
            clearTimeout(timer);
        }
        const clientMs = performance.now() - t0;
        let data = null;
        try { data = await resp.json(); } catch (e) { data = null; }
        if (!resp.ok) {
            const d = data || {};
            throw new ApiError(resp.status, typeof d.detail === 'string' ? d.detail : JSON.stringify(d.detail || ''), d.component, path);
        }
        // Мета-дані запиту (не перелічуються, щоб не заважати рендеру)
        if (data && typeof data === 'object') {
            Object.defineProperty(data, '_clientMs', { value: clientMs, enumerable: false });
            const srv = parseFloat(resp.headers.get('X-Response-Time'));
            Object.defineProperty(data, '_serverMs', { value: isNaN(srv) ? null : srv, enumerable: false });
        }
        return data;
    },
    get(path, opts) { return this.request('GET', path, undefined, opts); },
    post(path, body = {}, opts) { return this.request('POST', path, body, opts); },
    put(path, body = {}, opts) { return this.request('PUT', path, body, opts); },

    // --- Загальне / моніторинг ---
    health() { return this.get('/health'); },
    healthDeep() { return this.get('/health/deep', { timeout: 5000 }); },
    getStats() { return this.get('/stats'); },
    metricsLive() { return this.get('/metrics/live', { timeout: 5000 }); },

    // --- Генератор ---
    generatorStatus() { return this.get('/generator/status'); },
    setSpeed(speed) { return this.post('/generator/speed', { speed }); },
    getSpeed() { return this.get('/generator/speed'); },
    startGenerator() { return this.post('/generator/start'); },
    stopGenerator() { return this.post('/generator/stop'); },
    resetData() { return this.post('/generator/reset', {}, { timeout: 120000 }); },

    // --- Тіньовий читач ---
    getShadow() { return this.get('/shadow'); },
    setShadow(rps, repeat_ratio) { return this.post('/shadow', { rps, repeat_ratio }); },

    // --- Епізоди / шоу / агрегації (MongoDB) ---
    listEpisodes(params = {}) { return this.get('/episodes' + qs(params)); },
    getEpisode(id) { return this.get('/episodes/' + encodeURIComponent(id)); },
    getShow(id) { return this.get('/shows/' + encodeURIComponent(id)); },
    aggTopics() { return this.get('/aggregations/topics'); },
    aggDuration() { return this.get('/aggregations/duration'); },

    // --- Пошук (Elasticsearch + Redis) ---
    search(query, filters = {}) { return this.post('/search', { query, ...filters }); },
    suggest(q) { return this.get('/search/suggest' + qs({ q }), { timeout: 4000 }); },
    recentSearches(origin = 'user', limit = 50) { return this.get('/search/recent' + qs({ origin, limit })); },

    // --- Люди / рекомендації / граф (Neo4j) ---
    getPerson(id, offset = 0, limit = 100) { return this.get('/people/' + encodeURIComponent(id) + qs({ offset, limit })); },
    recommendByTopic(showId) { return this.get('/recommendations/by-topic/' + encodeURIComponent(showId)); },
    recommendByGuest(episodeId) { return this.get('/recommendations/by-guest/' + encodeURIComponent(episodeId)); },
    searchPersons(name, limit = 20) { return this.get('/graph/search-persons' + qs({ name, limit })); },
    commonGuests(show1, show2) { return this.get('/graph/common-guests' + qs({ show1, show2 })); },
    shortestPath(person1, person2) { return this.get('/graph/shortest-path' + qs({ person1, person2 })); },
    topGuests(limit = 20) { return this.get('/graph/top-guests' + qs({ limit })); },
    listShows(topic, limit = 50) { return this.get('/graph/shows' + qs({ topic, limit })); },
    collaborations(personId, depth = 2) { return this.get('/graph/collaborations/' + encodeURIComponent(personId) + qs({ depth })); },

    // --- Кластер / адміністрування ---
    topology() { return this.get('/cluster/topology', { timeout: 6000 }); },
    outbox() { return this.get('/admin/outbox'); },
    mongoQueue() { return this.get('/admin/mongo-queue'); },
    mongoQueueAction(shard, action) { return this.post(`/admin/mongo-queue/${shard}/${action}`, {}, { timeout: 60000 }); },
    mongoQueueLimit(limit) { return this.post('/admin/mongo-queue/limit', { limit }); },
    setBackpressureSlo(slo_ms) { return this.post('/generator/backpressure', { slo_ms }); },
    resyncStatus() { return this.get('/admin/resync'); },
    resync(target) { return this.post('/admin/resync/' + target); },

    // --- Аналітика ---
    mapreduce(metric) { return this.get('/analytics/mapreduce' + qs({ metric }), { timeout: 60000 }); },
    explain(params) { return this.get('/analytics/explain' + qs(params), { timeout: 30000 }); },
    shardWriteBench(n, batch = 500) { return this.post('/analytics/shard-write-bench', { n, batch }, { timeout: 300000 }); },

    // --- Логи ---
    logs(params) { return this.get('/logs' + qs(params)); },
    logLevels() { return this.get('/logs/level'); },
    setLogLevel(level, logger = null) { return this.put('/logs/level', { level, logger }); },
    logStreamUrl(level = 'DEBUG') { return API_BASE + '/logs/stream' + qs({ level }); },
};
