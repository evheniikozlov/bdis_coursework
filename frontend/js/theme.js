/* Перемикач тем для вибору дизайну (?theme=studio також працює).
   Коли оберете тему — видаліть цей файл і його <script> в index.html. */
(function () {
    const themes = { base: 'Базова', studio: 'Ефір', editorial: 'Редакція', soft: 'М’яка' };
    const link = document.createElement('link');
    link.rel = 'stylesheet';
    document.head.appendChild(link);

    const select = document.createElement('select');
    select.id = 'theme-select';
    select.innerHTML = Object.entries(themes).map(([k, v]) => `<option value="${k}">${v}</option>`).join('');
    document.querySelector('header').appendChild(select);

    function apply(name) {
        if (!themes[name]) name = 'base';
        if (name === 'base') link.removeAttribute('href');
        else link.href = `css/themes/${name}.css`;
        select.value = name;
        try { localStorage.setItem('theme', name); } catch (e) { /* ігноруємо */ }
    }

    let saved = null;
    try { saved = localStorage.getItem('theme'); } catch (e) { /* ігноруємо */ }
    select.addEventListener('change', () => apply(select.value));
    apply(new URLSearchParams(location.search).get('theme') || saved || 'base');
})();
