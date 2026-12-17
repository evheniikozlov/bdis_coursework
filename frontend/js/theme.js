/* Світла / темна тема через CSS-змінні (атрибут data-theme на <html>).
   ?theme=dark|light у URL або кнопка в шапці; вибір зберігається в localStorage. */
(function () {
    const root = document.documentElement;
    function get() {
        const q = new URLSearchParams(location.search).get('theme');
        if (q === 'dark' || q === 'light') return q;
        try { return localStorage.getItem('theme') || 'light'; } catch (e) { return 'light'; }
    }
    function apply(name) {
        root.setAttribute('data-theme', name);
        try { localStorage.setItem('theme', name); } catch (e) { /* приватний режим */ }
        const b = document.getElementById('theme-toggle');
        if (b) b.textContent = name === 'dark' ? '☀' : '☾';
        window.dispatchEvent(new Event('themechange'));
    }
    apply(get() === 'dark' ? 'dark' : 'light');
    document.addEventListener('DOMContentLoaded', () => {
        const b = document.getElementById('theme-toggle');
        if (!b) return;
        b.textContent = root.getAttribute('data-theme') === 'dark' ? '☀' : '☾';
        b.addEventListener('click', () => apply(root.getAttribute('data-theme') === 'dark' ? 'light' : 'dark'));
    });
})();
