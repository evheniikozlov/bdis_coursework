/**
 * API client — обгортка над fetch() для бекенду.
 */

const API_BASE = new URLSearchParams(location.search).get('api') || (location.protocol === 'file:' ? 'http://localhost:8000/api' : location.origin + '/api');

const api = {
    async get(path) {
        const resp = await fetch(API_BASE + path);
        if (!resp.ok) throw new Error(`GET ${path}: ${resp.status}`);
        return resp.json();
    },

    async post(path, body) {
        const resp = await fetch(API_BASE + path, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(body),
        });
        if (!resp.ok) throw new Error(`POST ${path}: ${resp.status}`);
        return resp.json();
    },

    // Stats
    getStats() { return this.get('/stats'); },

    // Generator
    setSpeed(speed) { return this.post('/generator/speed', { speed }); },
    getSpeed() { return this.get('/generator/speed'); },
    startGenerator() { return this.post('/generator/start', {}); },
    stopGenerator() { return this.post('/generator/stop', {}); },
    resetData() { return this.post('/generator/reset', {}); },

    // Episodes
    listEpisodes(params = {}) {
        const qs = new URLSearchParams();
        for (const [k, v] of Object.entries(params)) {
            if (v !== null && v !== '' && v !== undefined) qs.set(k, v);
        }
        return this.get('/episodes?' + qs.toString());
    },
    getEpisode(id) { return this.get('/episodes/' + id); },

    // Search
    search(query, filters = {}) {
        return this.post('/search', { query, ...filters });
    },
    suggest(q) { return this.get('/search/suggest?q=' + encodeURIComponent(q)); },

    // People
    getPerson(id) { return this.get('/people/' + id); },

    // Recommendations
    recommendByTopic(showId) { return this.get('/recommendations/by-topic/' + showId); },
    recommendByGuest(episodeId) { return this.get('/recommendations/by-guest/' + episodeId); },

    // Graph queries (Neo4j)
    searchPersons(name, limit = 20) { return this.get(`/graph/search-persons?name=${encodeURIComponent(name)}&limit=${limit}`); },
    commonGuests(show1, show2) { return this.get(`/graph/common-guests?show1=${encodeURIComponent(show1)}&show2=${encodeURIComponent(show2)}`); },
    shortestPath(person1, person2) { return this.get(`/graph/shortest-path?person1=${encodeURIComponent(person1)}&person2=${encodeURIComponent(person2)}`); },
    topGuests(limit = 20) { return this.get(`/graph/top-guests?limit=${limit}`); },
    listShows(topic, limit = 50) {
        const qs = new URLSearchParams();
        if (topic) qs.set('topic', topic);
        qs.set('limit', limit);
        return this.get('/graph/shows?' + qs.toString());
    },
};
