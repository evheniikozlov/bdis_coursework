/**
 * Спільні утиліти UI: екранування, форматування, планувальник опитувань, тости.
 */

// Перехоплення JS-помилок: пишемо у прихований #js-errors (зручно перевіряти в headless-скриншотах)
window.addEventListener('error', e => {
    const box = document.getElementById('js-errors');
    if (box) { box.hidden = false; box.textContent += `[JS] ${e.message} @ ${e.filename}:${e.lineno}\n`; }
});
window.addEventListener('unhandledrejection', e => {
    const box = document.getElementById('js-errors');
    if (box && !(e.reason instanceof ApiError)) { box.hidden = false; box.textContent += `[Promise] ${e.reason}\n`; }
});

const $ = id => document.getElementById(id);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
/** Екранує все, крім тегів <em>/</em> з підсвічування Elasticsearch. */
const hl = s => esc(s).replace(/&lt;(\/?)em&gt;/g, '<$1em>');

const TOPICS = { ml: 'ML / ШІ', startups: 'Стартапи', history: 'Історія', science: 'Наука', cinema: 'Кіно' };
const topicName = t => TOPICS[t] || t;
const tags = ts => (ts || []).map(t => `<span class="tag">${esc(topicName(t))}</span>`).join('');

const fmt = {
    int(n) { return n == null || isNaN(n) ? '—' : Math.round(n).toLocaleString('uk-UA'); },
    num(n, d = 1) { return n == null || isNaN(n) ? '—' : Number(n).toLocaleString('uk-UA', { minimumFractionDigits: d, maximumFractionDigits: d }).replace(',', '.'); },
    ms(n) {
        if (n == null || isNaN(n)) return '—';
        if (n < 10) return Number(n).toFixed(2) + ' мс';
        if (n < 100) return Number(n).toFixed(1) + ' мс';
        if (n < 10000) return Math.round(n) + ' мс';
        return (n / 1000).toFixed(1) + ' с';
    },
    pct(r, d = 1) { return r == null || isNaN(r) ? '—' : (r * 100).toFixed(d) + '%'; },
    dur(sec) { // 4806 → 80 хв
        if (sec == null) return '—';
        const m = Math.round(sec / 60);
        return m >= 60 ? `${Math.floor(m / 60)} год ${m % 60} хв` : `${m} хв`;
    },
    clock(sec) { sec = Math.max(0, Math.round(sec || 0)); const h = Math.floor(sec / 3600), m = Math.floor(sec % 3600 / 60), s = sec % 60;
        return (h ? h + ':' + String(m).padStart(2, '0') : m) + ':' + String(s).padStart(2, '0'); },
    time(ts) { // unix seconds → HH:MM:SS
        if (!ts) return '—';
        const d = new Date(ts * 1000);
        return d.toLocaleTimeString('uk-UA', { hour12: false });
    },
    timeMs(ts) {
        const d = new Date(ts * 1000);
        return d.toLocaleTimeString('uk-UA', { hour12: false }) + '.' + String(d.getMilliseconds()).padStart(3, '0');
    },
    uptime(sec) {
        if (sec == null) return '—';
        if (sec < 60) return Math.round(sec) + ' с';
        if (sec < 3600) return Math.round(sec / 60) + ' хв';
        if (sec < 86400) return (sec / 3600).toFixed(1) + ' год';
        return (sec / 86400).toFixed(1) + ' дн';
    },
    compact(n) {
        if (n == null || isNaN(n)) return '—';
        const a = Math.abs(n);
        if (a >= 1e6) return (n / 1e6).toFixed(a >= 1e7 ? 0 : 1) + 'M';
        if (a >= 1e4) return (n / 1e3).toFixed(a >= 1e5 ? 0 : 1) + 'k';
        return fmt.int(n);
    },
};

const initials = name => String(name || '?').split(/\s+/).filter(Boolean).slice(0, 2).map(w => w[0]).join('').toUpperCase();

function debounce(fn, ms) {
    let t;
    return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}

/** HTML «компонент недоступний» для будь-якої помилки API. */
const COMPONENT_NAMES = { mongo: 'MongoDB', elastic: 'Elasticsearch', neo4j: 'Neo4j', redis: 'Redis' };
function errorHtml(err, what = '', polling = false) {
    if (err && err.status === 404) return `<div class="empty">Не знайдено${what ? ': ' + esc(what) : ''}</div>`;
    let msg;
    if (err && err.status === 503) {
        msg = `Компонент недоступний: <b>${esc(COMPONENT_NAMES[err.component] || err.component || 'сервіс')}</b> (503)`;
    } else if (err && err.status === 0) {
        msg = `Бекенд недоступний (${esc(err.detail)})`;
    } else {
        msg = `Помилка ${esc(err && err.status || '')}${err && err.detail ? ': ' + esc(String(err.detail).slice(0, 160)) : ''}`;
    }
    return `<div class="unavail">⚠ ${msg}<span class="spacer"></span><span class="small">${polling ? 'повторна спроба автоматично' : 'повторіть дію пізніше'}</span></div>`;
}
function errorShort(err) {
    if (!err) return '';
    if (err.status === 503) return `${COMPONENT_NAMES[err.component] || err.component || 'компонент'} недоступний`;
    if (err.status === 0) return 'бекенд недоступний';
    return `помилка ${err.status}`;
}

/** Тости-повідомлення (дії кнопок). */
function toast(msg, kind = '') {
    const box = $('toasts');
    if (!box) return;
    const t = document.createElement('div');
    t.className = 'toast ' + kind;
    t.textContent = msg;
    box.appendChild(t);
    setTimeout(() => t.remove(), 3500);
}

/** Копіювання у буфер (з запасним шляхом для http без secure context). */
function copyText(text) {
    if (navigator.clipboard && window.isSecureContext) return navigator.clipboard.writeText(text).then(() => toast('Скопійовано: ' + text));
    const ta = document.createElement('textarea');
    ta.value = text; document.body.appendChild(ta); ta.select();
    try { document.execCommand('copy'); toast('Скопійовано: ' + text); } catch (e) { toast('Не вдалося скопіювати', 'bad'); }
    ta.remove();
    return Promise.resolve();
}

/**
 * Планувальник опитувань. Кожна задача — окремий ланцюжок setTimeout,
 * помилки ловляться, тож цикл ніколи не зупиняється. Задача з `tab` опитується
 * лише коли її вкладка активна (або з hiddenInterval, якщо задано).
 */
const Poller = {
    tasks: [],
    add(name, fn, interval, { tab = null, hiddenInterval = null } = {}) {
        const task = { name, fn, interval, tab, hiddenInterval, busy: false, timer: null, lastRun: 0 };
        this.tasks.push(task);
        const loop = async () => {
            const visible = !task.tab || App.currentTab === task.tab;
            const docVisible = !document.hidden;
            let wait = task.interval;
            if (!visible) wait = task.hiddenInterval || 1000; // перевіряємо видимість кожну секунду
            if ((visible || task.hiddenInterval) && docVisible && !task.busy) {
                task.busy = true;
                task.lastRun = Date.now();
                try { await task.fn(visible); } catch (e) {
                    // ApiError панель показує сама; інше — баг UI, виводимо в #js-errors
                    console.warn(name, e);
                    const box = document.getElementById('js-errors');
                    if (box && !(e instanceof ApiError)) { box.hidden = false; box.textContent += `[poll ${name}] ${e && e.stack || e}\n`; }
                }
                task.busy = false;
            }
            task.timer = setTimeout(loop, wait);
        };
        task.timer = setTimeout(loop, 0);
        task.kick = () => { if (!task.busy) { clearTimeout(task.timer); task.timer = setTimeout(loop, 0); } };
        return task;
    },
};
