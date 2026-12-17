/**
 * Вкладка «Каталог» — перегляд MongoDB з фільтрами, картка епізоду, сторінки гостя та подкасту.
 * Маршрути: #catalog, #catalog/episode/ep_x, #catalog/person/p_x, #catalog/show/show_x.
 */
(() => {
    let page = 1;
    let listLoaded = false;
    let detailSeq = 0;

    function filters() {
        const f = { page, page_size: 20 };
        if ($('c-topic').value) f.topic = $('c-topic').value;
        if ($('c-year').value) f.year = $('c-year').value;
        if ($('c-dmin').value !== '') f.min_duration = Math.round(+$('c-dmin').value * 60);
        if ($('c-dmax').value !== '') f.max_duration = Math.round(+$('c-dmax').value * 60);
        return f;
    }

    async function loadList(p = page) {
        page = p;
        listLoaded = true;
        const box = $('c-list');
        box.classList.add('stale');
        let r;
        try { r = await api.listEpisodes(filters()); }
        catch (e) { box.classList.remove('stale'); box.innerHTML = errorHtml(e); $('c-pager').innerHTML = ''; $('c-info').textContent = ''; return; }
        box.classList.remove('stale');
        $('c-info').innerHTML = esc(`Всього: ${fmt.int(r.total)}${r.total_capped ? '+' : ' (рахує Elasticsearch)'} · список: MongoDB · ${fmt.ms(r._serverMs ?? r._clientMs)}`)
            + (r.partial ? ` <span class="badge warn" title="Шарда недоступна — показано документи лише з живих шард; повнотекстовий пошук (Elasticsearch) бачить усі">частково: недоступна ${esc((r.unavailable_shards || []).join(', '))}</span>` : '');
        if (!r.items.length) { box.innerHTML = '<div class="empty">Епізодів не знайдено</div>'; $('c-pager').innerHTML = ''; return; }
        box.innerHTML = r.items.map(ep => `<div class="ep-row" data-go="catalog/episode/${esc(ep.episode_id)}">
            <div><div class="t">${esc(ep.title)} <span style="margin-left:6px">${tags(ep.topics)}</span></div>
                <div class="m"><span class="link" data-go="catalog/show/${esc(ep.show_id)}">${esc(ep.show_title)}</span> · ${esc(ep.published)}${ep.guest_names && ep.guest_names.length ? ' · гості: ' + ep.guest_names.map(esc).join(', ') : ''}</div></div>
            <div class="r"><div style="font-size:14px;color:var(--text)">${esc(fmt.dur(ep.duration_sec))}</div><div>${esc(ep.episode_id)}</div></div>
        </div>`).join('');
        renderPager($('c-pager'), r.page, r.pages || 1, p2 => loadList(p2));
    }

    function crumbs(kind, label) {
        const kinds = { episode: 'Епізод', person: 'Людина', show: 'Подкаст' };
        $('cat-crumbs').innerHTML = `<button class="btn sm" id="cat-back">← Назад</button>
            <a href="#catalog">Каталог</a><span class="sep">/</span><span>${kinds[kind]}</span><span class="sep">/</span><b style="color:var(--text)">${esc(label)}</b>`;
        $('cat-back').onclick = () => { if (history.length > 1) history.back(); else App.go('catalog'); };
    }

    const personChip = (id, name, host) => `<span class="person-chip" data-go="catalog/person/${esc(id)}"><span class="avatar ${host ? 'host' : ''}">${esc(initials(name))}</span>${esc(name || id)}</span>`;

    async function fillAsync(id, promise, render, empty = 'Немає') {
        let html;
        try {
            const list = await promise;
            html = list && list.length ? list.map(render).join('') : `<div class="empty small">${empty}</div>`;
        } catch (e) { html = errorHtml(e); }
        const el = $(id);
        if (el) el.innerHTML = html;
    }

    // ------------------------------------------------------------ епізод
    async function openEpisode(id, seq) {
        const box = $('cat-detail');
        crumbs('episode', id);
        box.innerHTML = '<div class="loading">Завантаження картки з MongoDB…</div>';
        let ep;
        try { ep = await api.getEpisode(id); } catch (e) { if (seq === detailSeq) box.innerHTML = errorHtml(e, id); return; }
        if (seq !== detailSeq) return;
        crumbs('episode', ep.title);
        const hosts = (ep.host_ids || []).map((h, i) => personChip(h, (ep.host_names || [])[i], true)).join('');
        const guests = (ep.guest_ids || []).map((g, i) => personChip(g, (ep.guest_names || [])[i])).join('');
        const chapters = (ep.chapters || []).map(c => `<li><b>${esc(fmt.clock(c.start_sec))}</b><span>${esc(c.title)}</span></li>`).join('');
        let transcript = '';
        if (ep.transcript) {
            const parts = ep.transcript.split(/\[([^\]]+)\]:/);
            if (parts.length > 1) for (let i = 1; i < parts.length; i += 2) transcript += `<p><b>${esc(parts[i])}:</b> ${esc((parts[i + 1] || '').trim())}</p>`;
            else transcript = `<p>${esc(ep.transcript)}</p>`;
        }
        const media = ep.video && ep.video.url
            ? { url: ep.video.url, label: `Відео · ${ep.video.platform || ''} ${ep.video.resolution || ''}` }
            : ep.live && ep.live.platform ? { url: `https://podcasts.example/live/${ep.episode_id}`, label: `Запис трансляції · ${ep.live.platform} (демо-посилання)` }
            : { url: `https://podcasts.example/audio/${ep.episode_id}.mp3`, label: 'Аудіо (демо-посилання)' };
        const r = ep.ratings;
        const extra = [];
        if (ep.sponsors && ep.sponsors.length) extra.push(['Спонсори', ep.sponsors.map(s => esc(s.name) + (s.promo_code ? ` <code>${esc(s.promo_code)}</code>` : '')).join(', ')]);
        if (r && r.score != null) extra.push(['Рейтинг', `<span class="ratings">★ ${esc(fmt.num(r.score, 1))}</span> <span class="muted">(${fmt.int(r.count)} оцінок${r.source ? ', ' + esc(r.source) : ''})</span>`]);
        if (ep.season_info) extra.push(['Сезон', `S${esc(ep.season_info.season)} · E${esc(ep.season_info.episode)}`]);
        if (ep.location && (ep.location.city || ep.location.venue)) extra.push(['Локація', esc([ep.location.city, ep.location.venue].filter(Boolean).join(', '))]);
        if (ep.transcript_stats) extra.push(['Транскрипт', `${fmt.int(ep.transcript_stats.word_count)} слів · ${fmt.int(ep.transcript_stats.speaker_turns)} реплік`]);
        if (ep.funding_mentioned) extra.push(['Інвестиції', esc(`${ep.funding_mentioned.company || ''} · ${ep.funding_mentioned.round || ''} · $${fmt.int(ep.funding_mentioned.amount_usd)}`)]);
        if (ep.historical_period) extra.push(['Період', esc(`${ep.historical_period.era || ''} (${ep.historical_period.start_year ?? ''}–${ep.historical_period.end_year ?? ''})`)]);
        if (ep.films_discussed && ep.films_discussed.length) extra.push(['Фільми', ep.films_discussed.map(f => esc(`${f.title} (${f.year || ''}${f.director ? ', ' + f.director : ''})`)).join('; ')]);
        if (ep.paper_references && ep.paper_references.length) extra.push(['Статті', ep.paper_references.map(p => `<code>${esc(p.doi)}</code> ${esc(p.journal || '')}`).join('<br>')]);
        if (ep.github_links && ep.github_links.length) extra.push(['GitHub', ep.github_links.map(g => `<a href="${esc(g)}" target="_blank" rel="noopener">${esc(g.replace(/^https?:\/\//, ''))}</a>`).join('<br>')]);
        if (ep.social_media) extra.push(['Соцмережі', esc(Object.entries(ep.social_media).map(([k, v]) => `${k}: ${v}`).join(' · '))]);

        box.innerHTML = `<div class="grid g-main-side">
          <div class="card">
            <h1 class="detail-title">${esc(ep.title)}</h1>
            <div class="detail-meta"><span class="link" data-go="catalog/show/${esc(ep.show_id)}">${esc(ep.show_title)}</span><span>·</span><span>${esc(ep.published)}</span><span>·</span><span>${esc(fmt.dur(ep.duration_sec))}</span>
                ${ep.format ? `<span class="badge">${esc(ep.format)}</span>` : ''}${tags(ep.topics)}<span class="spacer"></span><span class="id">${esc(ep.episode_id)}</span></div>
            <p style="font-size:14.5px;margin-bottom:12px">${esc(ep.description)}</p>
            <a class="player" href="${esc(media.url)}" target="_blank" rel="noopener" style="text-decoration:none;color:inherit">
                <span class="play">▶</span><div><b>Слухати / дивитися</b><div class="small muted">${esc(media.label)}</div></div>
                <span class="spacer"></span><span class="mono small muted">${esc(fmt.clock(ep.duration_sec))}</span></a>
            <div class="grid g-2 mt">
                <div><div class="section-title">Ведучі</div><div class="people">${hosts || '<span class="muted">—</span>'}</div></div>
                <div><div class="section-title">Гості</div><div class="people">${guests || '<span class="muted">без гостей</span>'}</div></div>
            </div>
            ${chapters ? `<div class="section-title">Розділи</div><ul class="chapters">${chapters}</ul>` : ''}
            ${extra.length ? `<div class="section-title">Додатково</div><dl class="extra-kv">${extra.map(([k, v]) => `<dt>${k}</dt><dd>${v}</dd>`).join('')}</dl>` : ''}
            ${ep.show_notes ? `<div class="section-title">Нотатки випуску</div><p class="small">${esc(ep.show_notes)}</p>` : ''}
            ${transcript ? `<div class="divider"></div><details class="collapse"><summary>Транскрипт (${fmt.int(ep.transcript.length)} символів)</summary><div class="transcript">${transcript}</div></details>` : ''}
          </div>
          <div>
            <div class="card">
                <div class="card-head"><h2>Випуски з тим самим гостем</h2></div>
                <p class="caption">Neo4j: <code>(e1)&lt;-[:APPEARED_IN]-(g)-[:APPEARED_IN]-&gt;(e2)</code></p>
                <div id="rec-guest"><div class="loading">…</div></div>
            </div>
            <div class="card mt">
                <div class="card-head"><h2>Схожі подкасти</h2></div>
                <p class="caption">Neo4j: перетин тем <code>s1.topics ∩ s2.topics</code></p>
                <div id="rec-topic"><div class="loading">…</div></div>
            </div>
          </div>
        </div>`;
        fillAsync('rec-guest', api.recommendByGuest(ep.episode_id), x => `<div class="rec" data-go="catalog/episode/${esc(x.episode_id)}">
            <div><div>${esc(x.title)}</div><div class="why">${esc(x.show_title)} · ${esc(x.published)}</div></div>
            <div class="why" style="text-align:right">спільні: ${esc((x.shared_guests || [x.guest_name]).filter(Boolean).join(', '))}</div></div>`, 'Гості цього випуску більше ніде не виступали');
        fillAsync('rec-topic', api.recommendByTopic(ep.show_id), x => `<div class="rec" data-go="catalog/show/${esc(x.show_id)}">
            <div><div>${esc(x.show_title)}</div><div>${tags(x.common)}</div></div><div class="why mono">${esc(x.score)} спільн.</div></div>`, 'Схожих подкастів немає');
    }

    // ------------------------------------------------------------ людина
    async function openPerson(id, seq) {
        const box = $('cat-detail');
        crumbs('person', id);
        box.innerHTML = '<div class="loading">Завантаження профілю з Neo4j…</div>';
        let p;
        try { p = await api.getPerson(id); } catch (e) { if (seq === detailSeq) box.innerHTML = errorHtml(e, id); return; }
        if (seq !== detailSeq) return;
        crumbs('person', p.name);
        // Появ у людини тисячі (супервузол) — сервер віддає сторінку нещодавно доданих появ (O(limit),
        // без сортування за датою), загальну кількість і розподіл по подкастах по ВСІХ появах.
        const apps = [...(p.guest_appearances || [])];
        const showCounts = (p.appearances_by_show || []).map(r => [r.show_title || r.show_id, r.count]);
        const appRow = a => `<tr data-go="catalog/episode/${esc(a.episode_id)}"><td class="mono">${esc(a.published)}</td><td>${esc(a.title)}</td><td class="muted">${esc(a.show_title)}</td><td class="id">${esc(a.episode_id)}</td></tr>`;
        box.innerHTML = `<div class="grid g-main-side">
          <div class="card">
            <div class="row" style="gap:14px;margin-bottom:12px">
                <span class="avatar lg">${esc(initials(p.name))}</span>
                <div><h1 class="detail-title">${esc(p.name)}</h1><div class="detail-meta" style="margin:0"><span class="id">${esc(p.person_id)}</span>
                    <span>·</span><span>${fmt.int(p.total_appearances)} появ</span><span>·</span><span>${showCounts.length} подкастів як гість</span><span>·</span><span>веде ${(p.hosted_shows || []).length}</span></div></div>
                <span class="spacer"></span>
                ${pickBtn(p.person_id)}
                <button class="btn sm" data-go="graph/collab/${esc(p.person_id)}">Мережа співпраці</button>
            </div>
            <div class="section-title">Усі появи як гість, нещодавно додані зверху · <span id="person-apps-shown">${fmt.int(apps.length)}</span> з ${fmt.int(p.total_appearances)}</div>
            ${apps.length ? `<div class="table-wrap"><table class="tbl"><thead><tr><th>Дата</th><th>Епізод</th><th>Подкаст</th><th>ID</th></tr></thead><tbody id="person-apps">${
                apps.map(appRow).join('')}</tbody></table></div>
                ${apps.length < p.total_appearances ? '<button class="btn sm mt" id="person-more">Показати ще</button>' : ''}`
                : '<div class="empty">Гостьових появ немає</div>'}
          </div>
          <div>
            <div class="card">
                <div class="card-head"><h2>Веде подкасти</h2></div>
                ${(p.hosted_shows || []).length ? p.hosted_shows.map(s => `<div class="rec" data-go="catalog/show/${esc(s.show_id)}"><span>${esc(s.show_title || s.show_id)}</span><span class="id">${esc(s.show_id)}</span></div>`).join('') : '<div class="empty small">Не є ведучим</div>'}
            </div>
            <div class="card mt">
                <div class="card-head"><h2>Появи за подкастами</h2><span class="sub">Person → Episode → Show</span></div>
                <div id="person-shows"></div>
            </div>
          </div>
        </div>`;
        Charts.hbars($('person-shows'), showCounts.map(([k, v]) => ({ label: k, value: v, color: '--s-neo4j' })), { compact: true });
        const more = $('person-more');
        if (more) more.addEventListener('click', async () => {
            more.disabled = true;
            let next;
            try { next = await api.getPerson(id, apps.length, 100); } catch (e) { more.disabled = false; return; }
            if (seq !== detailSeq) return;
            apps.push(...(next.guest_appearances || []));
            $('person-apps').insertAdjacentHTML('beforeend', (next.guest_appearances || []).map(appRow).join(''));
            $('person-apps-shown').textContent = fmt.int(apps.length);
            if (apps.length >= p.total_appearances || !(next.guest_appearances || []).length) more.remove(); else more.disabled = false;
        });
    }

    // ------------------------------------------------------------ подкаст
    async function openShow(id, seq) {
        const box = $('cat-detail');
        crumbs('show', id);
        box.innerHTML = '<div class="loading">Завантаження подкасту з MongoDB…</div>';
        let s;
        try { s = await api.getShow(id); } catch (e) { if (seq === detailSeq) box.innerHTML = errorHtml(e, id); return; }
        if (seq !== detailSeq) return;
        crumbs('show', s.show_title);
        const hosts = (s.host_ids || []).map((h, i) => personChip(h, (s.host_names || [])[i], true)).join('');
        box.innerHTML = `<div class="grid g-main-side">
          <div class="card">
            <h1 class="detail-title">${esc(s.show_title)}</h1>
            <div class="detail-meta">${tags(s.topics)}<span>${fmt.int(s.episode_count)} епізодів</span><span class="spacer"></span><span class="id">${esc(s.show_id)}</span></div>
            <div class="section-title">Ведучі</div><div class="people">${hosts || '<span class="muted">—</span>'}</div>
            <div class="section-title">Останні епізоди</div>
            ${(s.recent_episodes || []).length ? `<table class="tbl"><thead><tr><th>Дата</th><th>Епізод</th><th class="r">Тривалість</th></tr></thead><tbody>${
                s.recent_episodes.map(e => `<tr data-go="catalog/episode/${esc(e.episode_id)}"><td class="mono">${esc(e.published)}</td><td>${esc(e.title)}</td><td class="r mono">${esc(fmt.dur(e.duration_sec))}</td></tr>`).join('')}</tbody></table>` : '<div class="empty">Немає епізодів</div>'}
          </div>
          <div class="card">
            <div class="card-head"><h2>Схожі подкасти</h2><span class="sub">Neo4j, за спільними темами</span></div>
            <div id="show-similar"><div class="loading">…</div></div>
          </div>
        </div>`;
        fillAsync('show-similar', api.recommendByTopic(s.show_id), x => `<div class="rec" data-go="catalog/show/${esc(x.show_id)}">
            <div><div>${esc(x.show_title)}</div><div>${tags(x.common)}</div></div><div class="why mono">${esc(x.score)} спільн.</div></div>`, 'Схожих подкастів немає');
    }

    App.register('catalog', {
        init() {
            for (const [k, v] of Object.entries(TOPICS)) $('c-topic').add(new Option(v, k));
            for (const y of [2026, 2025, 2024, 2023, 2022]) $('c-year').add(new Option(y, y));
            ['c-topic', 'c-year', 'c-dmin', 'c-dmax'].forEach(id => $(id).addEventListener('change', () => { $$('#c-dur-presets button').forEach(b => b.classList.remove('on')); loadList(1); }));
            $('c-dur-presets').addEventListener('click', e => {
                const b = e.target.closest('button'); if (!b) return;
                const [lo, hi] = b.dataset.v.split('-');
                $('c-dmin').value = lo; $('c-dmax').value = hi || '';
                $$('#c-dur-presets button').forEach(x => x.classList.toggle('on', x === b));
                loadList(1);
            });
            $('c-clear').addEventListener('click', () => { ['c-topic', 'c-year', 'c-dmin', 'c-dmax'].forEach(id => { $(id).value = ''; }); $$('#c-dur-presets button').forEach(b => b.classList.remove('on')); loadList(1); });
        },
        show(args) {
            const [kind, id] = args;
            const detail = !!(kind && id && ['episode', 'person', 'show'].includes(kind));
            $('cat-list-view').hidden = detail;
            $('cat-detail-view').hidden = !detail;
            if (!detail) { if (!listLoaded) loadList(1); return; }
            const seq = ++detailSeq;
            window.scrollTo(0, 0);
            if (kind === 'episode') openEpisode(id, seq);
            else if (kind === 'person') openPerson(id, seq);
            else openShow(id, seq);
        },
    });
    // Список не опитується постійно; оновлюємо, коли вкладка відкрита і генератор пише (раз на 10 с)
    Poller.add('catalog-refresh', async () => { if (!$('cat-list-view').hidden && App.gen && App.gen.running && listLoaded) await loadList(page); }, 10000, { tab: 'catalog' });
})();
