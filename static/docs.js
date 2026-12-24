/* Articles tab: the list of articles and a Markdown editor with visible formatting,
   images, comments on fragments and tasks for the project's Claude session. */
const Docs = (() => {
  const D = { list: null, sites: {}, stages: {}, projects: [], doc: null, lang: "ru", stageFilter: "", q: "",
              base: {}, dirty: false, saving: false, timer: null, poll: null, conflict: false, menu: null };
  const SITE_ICON = { habr: "Х", medium: "M", devto: "dev", linkedin: "in", aenix: "Æ", cozystack: "cz", opennet: "on", other: "…" };
  const STAGE_ORDER = ["idea", "draft", "review", "agent", "ready", "published"];
  const root = () => $("#main");

  async function loadList() {
    const r = await api("/api/docs");
    D.list = r.docs; D.hidden = r.hidden || []; D.sites = r.sites; D.stages = r.stages; D.projects = r.projects; D.home = r.home;
  }

  /* ---------------- list ---------------- */
  function icons(d) {
    const en = d.en.exists, ru = d.ru.exists;
    let h = `<span class="dk-lang ${ru ? "on" : ""}" title="${ru ? "Есть русская версия" : "Русской версии нет"}">RU</span>`
          + `<span class="dk-lang ${en ? "on" : ""}" title="${en ? "Есть английская версия" : "Английской версии нет"}">EN</span>`;
    const pub = Object.entries(d.published || {});
    h += pub.length ? pub.map(([k, url]) => `<a class="dk-site" href="${esc(url)}" target="_blank" title="${esc(D.sites[k])}: ${esc(url)}" onclick="event.stopPropagation()">${SITE_ICON[k] || "•"}</a>`).join("")
                    : `<span class="dk-nopub">не опубликована</span>`;
    return h;
  }
  function renderList() {
    if (!D.list) { root().innerHTML = `<p class="muted">Загружаю статьи…</p>`; return; }
    const q = D.q.trim().toLowerCase();
    const items = D.list.filter(d => (!D.stageFilter || d.stage === D.stageFilter)
      && (!q || (d.title + " " + d.project_title + " " + (d.en.title || "")).toLowerCase().includes(q)));
    const counts = {}; D.list.forEach(d => counts[d.stage] = (counts[d.stage] || 0) + 1);
    const chips = [["", "Все", D.list.length], ...STAGE_ORDER.map(s => [s, D.stages[s], counts[s] || 0])]
      .map(([s, l, n]) => `<button class="${D.stageFilter === s ? "on" : ""}" onclick="Docs.filter('${s}')">${esc(l)} <span>${n}</span></button>`).join("");
    const home = D.home || "";
    const short = f => f ? (home && f.startsWith(home) ? "~" + f.slice(home.length) : f) : "";
    const card = d => {
      const open = d.comments.filter(c => c.status === "open").length;
      const starred = inFocus("doc", d.id) || (d.item && inFocus("article", d.item));
      const paths = [d.ru.path && (d.ru.exists ? d.ru.path : null), d.en.path && (d.en.exists ? d.en.path : null)].filter(Boolean);
      return `<div class="dk-card st-${d.stage}">
        <div class="dk-top"><span class="dk-stage">${esc(D.stages[d.stage])}</span>
          <span class="dk-btns"><button class="x-btn pin ${starred ? "on" : ""}" title="В фокус сегодня" onclick="event.stopPropagation(); Docs.star('${d.id}')">${starred ? "★" : "☆"}</button>
          <button class="x-btn" title="Убрать с панели" onclick="event.stopPropagation(); Docs.hide('${d.id}')">×</button></span></div>
        <a class="dk-title dk-open" href="#doc/${d.id}" onclick="Docs.cardClick(event, '${d.id}')">${esc(d.title)}</a>
        ${d.ru.title && d.en.title ? `<div class="dk-sub">${esc(d.en.title)}</div>` : ""}
        <div class="dk-proj"><a href="#" title="Открыть карточку проекта" onclick="event.preventDefault(); event.stopPropagation(); openDetail('${d.project}')">${esc(d.project_title)}</a>${d.mtime ? " · правка " + date(d.mtime) : ""}</div>
        ${d.note && d.note !== d.title ? `<div class="dk-note" title="Пункт роадмапа">${md(d.note)}</div>` : ""}
        ${paths.length ? paths.map(f => `<div class="dk-path" title="${esc(f)}">${esc(short(f))}</div>`).join("") : `<div class="dk-path muted">файла пока нет</div>`}
        <div class="dk-icons">${icons(d)}${open ? `<span class="dk-cmt" title="Новые комментарии">💬 ${open}</span>` : ""}</div>
      </div>`;
    };
    const live = items.filter(d => d.stage !== "published").sort((a, b) => STAGE_ORDER.indexOf(b.stage) - STAGE_ORDER.indexOf(a.stage) || b.mtime - a.mtime);
    const done = items.filter(d => d.stage === "published").sort((a, b) => b.mtime - a.mtime);
    root().innerHTML = `<section class="docs-list">
      <div class="dk-bar"><div class="seg dk-stages">${chips}</div>
        <input type="search" placeholder="Поиск по статьям" value="${esc(D.q)}" oninput="Docs.search(this.value)">
        <button class="btn" onclick="Docs.addForm()">Добавить статью</button></div>
      <div id="dkAdd"></div>
      ${D.stageFilter !== "published" ? `<div class="dk-grid">${live.map(card).join("") || `<p class="muted">Статей в работе нет</p>`}</div>` : ""}
      ${done.length ? `<h2 class="area-title dk-pubhead">Опубликованные <span>${done.length}</span></h2><div class="dk-grid">${done.map(card).join("")}</div>` : ""}
      ${D.hidden.length ? `<details class="dk-hidden"><summary>Убранные с панели <span>${D.hidden.length}</span></summary>
        ${D.hidden.map(h => `<div class="dk-hrow"><span>${esc(h.title)}</span> <button class="btn" onclick="Docs.unhide('${h.id}')">Вернуть</button></div>`).join("")}</details>` : ""}
      </section>`;
  }

  /* ---------------- markdown blocks ---------------- */
  function splitBlocks(text) {
    const lines = text.replace(/\r/g, "").replace(/\n+$/, "").split("\n");
    const out = []; let cur = [], fence = false;
    for (const l of lines) {
      if (/^\s*(```|~~~)/.test(l)) fence = !fence;
      if (!fence && l.trim() === "" && !/^\s*(```|~~~)/.test(l)) { if (cur.length) { out.push(cur.join("\n")); cur = []; } continue; }
      cur.push(l);
    }
    if (cur.length) out.push(cur.join("\n"));
    return out;
  }
  function blockType(t, i) {
    if (/^(```|~~~)/.test(t)) return "code";
    if (/^#\s/.test(t)) return "h1";
    if (/^##\s/.test(t)) return "h2";
    if (/^###+\s/.test(t)) return "h3";
    if (/^(!\[[^\]]*\]\([^)\s]+(?:\s+"[^"]*")?\)\s*)+$/.test(t.trim())) return "img";
    if (/^\s*([-*+]|\d+\.)\s/.test(t)) return "list";
    if (/^>/.test(t)) return "quote";
    if (/^\|/.test(t)) return "table";
    if (i === 0 && !t.includes("\n") && t.length < 220) return "title";
    return "p";
  }
  function inline(t, type) {
    // Every character of the source stays on screen; spans only colour the markup.
    let h = esc(t);
    if (type === "code" || type === "table") return h;
    return h.replace(/^(#+\s)/gm, `<span class="mk">$1</span>`)
      .replace(/^(\s*(?:[-*+]|\d+\.)\s)/gm, `<span class="mk">$1</span>`)
      .replace(/^(&gt;\s?)/gm, `<span class="mk">$1</span>`)
      .replace(/(`[^`\n]+`)/g, `<span class="ic">$1</span>`)
      .replace(/(\*\*[^*\n]+\*\*)/g, `<span class="em">$1</span>`)
      .replace(/(!?\[)([^\]\n]*)(\]\()([^)\s]+)((?:\s+&quot;[^"\n]*?&quot;)?\))/g, `<span class="mk">$1</span><span class="lnk">$2</span><span class="mk">$3</span><span class="url">$4</span><span class="mk">$5</span>`);
  }
  function imgUrl(src) {
    if (/^https?:/.test(src)) return src;
    return `/api/doc/${D.doc.id}/file?lang=${D.lang}&p=${encodeURIComponent(src)}`;
  }
  function blockHtml(t, i) {
    const type = blockType(t, i);
    const pics = type === "img" ? `<span class="pics" contenteditable="false">${[...t.matchAll(/!\[([^\]]*)\]\(([^)\s]+)(?:\s+"([^"]*)")?\)/g)]
      .map(m => `<img src="${esc(imgUrl(m[2]))}" alt="${esc(m[1])}" loading="lazy" onerror="this.outerHTML='<div class=&quot;img-miss&quot;>Картинка не загрузилась: файла нет по этому адресу</div>'">${m[3] ? `<span class="cap">${esc(m[3])}</span>` : ""}`).join("")}</span>` : "";
    // The whole document is one editable field, as in a text editor: paragraphs can be joined,
    // split and selected together. Images are non-editable islands under their Markdown line.
    return `<div class="blk t-${type}"><span class="src">${inline(t, type)}</span>${pics}</div>`;
  }
  function markComments() {
    const comments = D.doc.comments.filter(c => c.lang === D.lang && c.status !== "done");
    for (const c of comments) {
      for (const src of document.querySelectorAll("#doc .src")) {
        if (wrap(src, c.quote, c)) break;
      }
    }
  }
  function wrap(el, quote, c) {
    const walker = document.createTreeWalker(el, NodeFilter.SHOW_TEXT);
    const nodes = []; let full = "";
    while (walker.nextNode()) { nodes.push([walker.currentNode, full.length]); full += walker.currentNode.data; }
    let at = full.indexOf(quote);
    if (at < 0) at = full.indexOf(quote.trim());
    if (at < 0 || !quote.trim()) return false;
    const end = at + quote.trim().length;
    for (const [node, start] of nodes) {
      const s = Math.max(at, start), e = Math.min(end, start + node.data.length);
      if (s >= e) continue;
      const r = document.createRange(); r.setStart(node, s - start); r.setEnd(node, e - start);
      const m = document.createElement("mark"); m.className = "cm " + c.status; m.dataset.c = c.id;
      r.surroundContents(m);
    }
    return true;
  }

  /* ---------------- editor ---------------- */
  // The card title is a real link stretched over the card, so the browser opens it in a new tab
  // on a middle click, Ctrl/Cmd-click or from the context menu; a plain click opens it in place.
  function cardClick(e, id) {
    if (e.button !== 0 || e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;
    e.preventDefault();
    open(id);
  }
  async function open(id, lang) {
    if (!D.list) await loadList();
    D.doc = await api(`/api/doc/${id}`);
    D.lang = lang || (D.doc.ru.exists || !D.doc.en.exists ? "ru" : "en");
    D.dirty = false; D.conflict = false;
    location.hash = "doc/" + id;
    renderEditor();
    clearInterval(D.poll); D.poll = setInterval(poll, 4000);
  }
  function close() {
    flush(); clearInterval(D.poll); D.doc = null; location.hash = ""; D.menu = null;
    loadList().then(renderList); renderList();
  }
  function cur() { return D.doc[D.lang]; }
  function nodeText(n) {
    if (n.nodeType === 3) return n.data;
    if (n.nodeType !== 1 || n.classList.contains("pics")) return "";
    if (n.tagName === "BR") return "\n";
    let out = "";
    for (const c of n.childNodes) {
      const t = nodeText(c);
      if (c.nodeType === 1 && (c.tagName === "DIV" || c.tagName === "P") && out && !out.endsWith("\n")) out += "\n";
      out += t;
    }
    return out;
  }
  function docText() {
    const doc = $("#doc");
    const parts = [...doc.childNodes].map(nodeText).map(t => t.replace(/\n+$/, "")).filter(t => t.trim() !== "");
    return parts.join("\n\n") + "\n";
  }
  function stageSelect() {
    const auto = ["agent", "published"].includes(D.doc.stage);
    return `<select onchange="Docs.setStage(this.value)" title="Стадия работы над статьёй">${STAGE_ORDER
      .filter(s => !["agent", "published"].includes(s) || s === D.doc.stage)
      .map(s => `<option value="${s}" ${D.doc.stage === s ? "selected" : ""}>${esc(D.stages[s])}</option>`).join("")}
      ${auto ? "" : ""}</select>`;
  }
  function jobLine() {
    const j = D.doc.job, l = D.doc.last_job;
    const what = k => ({ comments: "правки по комментариям", publish: "публикация", draft: "черновик", announce: "анонс", "translate-en": "перевод на английский", "translate-ru": "перевод на русский", opennet: "новость для OpenNet" })[k]
      || (k.startsWith("publish-") ? "публикация: " + (D.sites[k.slice(8)] || k) : k);
    // Where the task went: the terminal it runs in and the same session's log in the panel.
    const where = x => (x.url ? `<a href="${esc(x.url)}" target="_blank" rel="noopener">открыть терминал «${esc(x.tmux)}»</a> · ` : "")
      + `<a href="#" onclick="Docs.chat('${esc(x.sid || "")}'); return false">${x.url ? "переписка в панели" : "переписка этой сессии"}</a>`;
    if (j && D.doc.stage === "agent") return `<div class="dk-job run">Нейросеть работает: ${esc(what(j.kind))}… ${where(j)} · <a href="#" onclick="Docs.release(); return false">снять блокировку</a></div>`;
    if (l) return `<div class="dk-job">Последнее задание — ${esc(what(l.kind))}, ${dateTime(l.done_at)}. ${where(l)}</div>`;
    return "";
  }
  function renderEditor() {
    const d = D.doc, c = cur();
    const other = D.lang === "ru" ? "en" : "ru";
    let body;
    if (D.lang === "opennet" && !c.exists) {
      const src = d.ru.exists || d.en.exists;
      body = `<div class="doc empty"><p>Новости для OpenNet ещё нет.</p>
        <p class="muted">OpenNet принимает короткую новость на русском от третьего лица, со ссылкой на источник и в своей разметке:
        <code>[[адрес текст]]</code> — ссылка, <code>** </code> — пункт списка, <code>++ </code> — подзаголовок.</p>
        <button class="btn primary" onclick="Docs.opennet()" ${d.stage === "agent" || !src ? "disabled" : ""}>Собрать новость для OpenNet</button>
        <p class="muted small">${src ? `Новость соберёт сессия Claude проекта «${esc(d.project_title)}» и сохранит в ${esc(c.path || "")}` : "Сначала нужен текст статьи"}</p></div>`;
    } else if (c.exists) {
      body = `<div id="doc" class="doc" lang="${D.lang}" contenteditable="plaintext-only" spellcheck="true">${splitBlocks(c.text).map(blockHtml).join("")}</div>`;
    } else if (d[other].exists) {
      const lang = D.lang === "en" ? "английскую" : "русскую";
      body = `<div class="doc empty"><p>${D.lang === "en" ? "Английской" : "Русской"} версии ещё нет.</p>
        <label class="dk-check"><input type="checkbox" id="retake"> Переснять картинки для ${D.lang === "en" ? "английской" : "русской"} версии</label>
        <button class="btn primary" onclick="Docs.translate()" ${d.stage === "agent" ? "disabled" : ""}>Перевести статью на ${lang === "английскую" ? "английский" : "русский"}</button>
        <p class="muted small">Перевод сделает сессия Claude проекта «${esc(d.project_title)}» и сохранит в ${esc(c.path || "")}</p></div>`;
    } else {
      body = `<div class="doc empty"><p>Черновика ещё нет.</p>${d.note ? `<p class="muted">${esc(d.note)}</p>` : ""}
        <textarea id="draftNote" rows="3" placeholder="Пожелания к черновику"></textarea>
        <button class="btn primary" onclick="Docs.draft()" ${d.stage === "agent" ? "disabled" : ""}>Написать черновик</button></div>`;
    }
    const comments = d.comments.filter(x => x.lang === D.lang);
    const openN = d.comments.filter(x => x.status === "open").length;
    root().innerHTML = `<section class="docs-edit">
      <div class="dk-head">
        <button class="btn" onclick="Docs.close()">← Все статьи</button>
        <div class="dk-htitle"><b>${esc(d.title)}</b><span>${esc(d.project_title)}</span></div>
        <div class="seg"><button class="${D.lang === "ru" ? "on" : ""}" onclick="Docs.lang('ru')">RU</button><button class="${D.lang === "en" ? "on" : ""}" onclick="Docs.lang('en')">EN${d.en.exists ? "" : " +"}</button><button class="${D.lang === "opennet" ? "on" : ""}" onclick="Docs.lang('opennet')" title="Новость для OpenNet">OpenNet${d.opennet && d.opennet.exists ? "" : " +"}</button></div>
        ${stageSelect()}
        <span id="saveState" class="muted small"></span>
        <div class="dk-actions">
          <button class="btn" onclick="Docs.menu('publish')">Опубликовать ▾</button>
          <button class="btn" onclick="Docs.menu('announce')">Анонс</button>
        </div>
      </div>
      <div id="dkMenu"></div>
      ${jobLine()}
      <div id="conflict"></div>
      <div class="dk-body">${body}
        <aside class="dk-side">
          <button class="btn primary wide" onclick="Docs.send()" ${openN && d.stage !== "agent" ? "" : "disabled"}>Отправить правки нейросети${openN ? ` (${openN})` : ""}</button>
          <p class="muted small">Выделите фрагмент текста, чтобы оставить комментарий. Текст можно править прямо в статье, он сохраняется сам.</p>
          <div class="dk-comments">${comments.length ? comments.slice().reverse().map(x => `<div class="dk-c ${x.status}" onclick="Docs.jump('${x.id}')">
              <div class="q">«${esc(x.quote.length > 140 ? x.quote.slice(0, 140) + "…" : x.quote)}»</div>
              <div class="t">${esc(x.text)}</div>
              ${x.reply ? `<div class="r">Нейросеть: ${esc(x.reply)}</div>` : ""}
              <div class="m"><span>${{ open: "новый", sent: "отправлен, ждёт ответа", done: "отработан" }[x.status]}</span>
                <button class="x-btn" title="Удалить" onclick="event.stopPropagation(); Docs.delComment('${x.id}')">×</button></div>
            </div>`).join("") : `<p class="muted small">Комментариев нет</p>`}</div>
        </aside>
      </div>
      <div id="cmtBtn" class="dk-cmtbtn" hidden><button class="btn primary" onmousedown="event.preventDefault(); Docs.startComment()">Комментировать</button></div>
      <div id="cmtBox" class="dk-cmtbox" hidden><div class="q"></div><textarea rows="3" placeholder="Что поправить"></textarea>
        <div><button class="btn primary" onclick="Docs.saveComment()">Сохранить</button> <button class="btn" onclick="Docs.cancelComment()">Отмена</button></div></div>
    </section>`;
    if (c.exists) { D.base[D.lang] = c.hash; markComments(); bindDoc(); }
    if (D.menu) renderMenu();
  }
  function bindDoc() {
    const doc = $("#doc");
    doc.addEventListener("input", () => { D.dirty = true; setSave("не сохранено"); clearTimeout(D.timer); D.timer = setTimeout(flush, 1200); });
    // Colours and images are redrawn when the editor loses focus, so the caret never jumps while typing.
    doc.addEventListener("focusout", e => {
      if (e.relatedTarget && doc.contains(e.relatedTarget)) return;
      if (e.relatedTarget?.closest?.("#cmtBtn, #cmtBox")) return;
      if (D.dirty) flush();
      rerender();
    });
    document.onselectionchange = selectionChanged;
  }
  function rerender() {
    const y = window.scrollY; D.doc[D.lang].text = docText(); renderEditor(); window.scrollTo(0, y);
  }
  function setSave(t) { const el = $("#saveState"); if (el) el.textContent = t; }
  async function flush(force) {
    clearTimeout(D.timer);
    if (!D.doc || !D.dirty || D.saving || !$("#doc")) return;
    const text = docText(); D.saving = true; setSave("сохраняю…");
    try {
      const r = await api(`/api/doc/${D.doc.id}/save`, { lang: D.lang, text, base: D.base[D.lang], force: !!force });
      if (r.ok) { D.base[D.lang] = r.hash; D.doc[D.lang].hash = r.hash; D.doc[D.lang].text = text; D.dirty = false; D.conflict = false; setSave("сохранено"); $("#conflict").innerHTML = ""; }
      else if (r.conflict) { D.conflict = true; setSave("не сохранено");
        $("#conflict").innerHTML = `<div class="dk-conflict">Файл изменился на диске, пока вы правили: его поменяла нейросеть или другой редактор.
          <button class="btn" onclick="Docs.reload()">Загрузить версию с диска</button> <button class="btn" onclick="Docs.overwrite()">Сохранить мою версию поверх</button></div>`; }
      else toast(r.error || "Не удалось сохранить");
    } catch (e) { setSave("ошибка сохранения"); }
    finally { D.saving = false; }
  }
  async function poll() {
    if (!D.doc || document.hidden) return;
    const r = await api(`/api/doc/${D.doc.id}?text=0`).catch(() => null);
    if (!r) return;
    const changedFile = r[D.lang].hash !== D.base[D.lang] && !(r[D.lang].exists === false && !D.doc[D.lang].exists);
    const changedMeta = JSON.stringify([r.comments, r.stage, r.published, r.job, r.en.exists, r.ru.exists]) !==
      JSON.stringify([D.doc.comments, D.doc.stage, D.doc.published, D.doc.job, D.doc.en.exists, D.doc.ru.exists]);
    const editing = document.activeElement?.closest?.("#doc") || !$("#cmtBox")?.hidden || D.menu;
    if (changedFile && !D.dirty && !editing) return reload(true);
    if (changedFile && D.dirty && !D.conflict) { flush(); return; }
    if (changedMeta && !editing) { Object.assign(D.doc, { comments: r.comments, stage: r.stage, published: r.published, job: r.job, last_job: r.last_job });
      D.doc.en.exists = r.en.exists; D.doc.ru.exists = r.ru.exists; if (!D.dirty) rerender(); }
  }
  async function reload(quiet) {
    const y = window.scrollY;
    D.doc = await api(`/api/doc/${D.doc.id}`); D.dirty = false; D.conflict = false; renderEditor(); window.scrollTo(0, y);
    if (quiet) setSave("обновлено с диска");
  }

  /* ---------------- comments ---------------- */
  let pending = null;
  function selectionChanged() {
    const btn = $("#cmtBtn"); if (!btn || !$("#cmtBox").hidden) return;
    const sel = getSelection();
    if (!sel.rangeCount || sel.isCollapsed) { btn.hidden = true; return; }
    const r = sel.getRangeAt(0);
    const src = r.commonAncestorContainer.nodeType === 1 ? r.commonAncestorContainer.closest?.(".src") : r.commonAncestorContainer.parentElement?.closest(".src");
    const inDoc = $("#doc")?.contains(r.commonAncestorContainer);
    if (!inDoc || !sel.toString().trim()) { btn.hidden = true; return; }
    const rect = r.getBoundingClientRect();
    btn.style.top = (window.scrollY + rect.bottom + 6) + "px"; btn.style.left = (window.scrollX + rect.left) + "px";
    btn.hidden = false;
    let before = "";
    if (src) { const pre = document.createRange(); pre.selectNodeContents(src); pre.setEnd(r.startContainer, r.startOffset); before = pre.toString().slice(-80); }
    pending = { quote: sel.toString(), before, top: btn.style.top, left: btn.style.left };
  }
  function startComment() {
    if (!pending) return;
    $("#cmtBtn").hidden = true;
    const box = $("#cmtBox"); box.hidden = false; box.style.top = pending.top; box.style.left = `min(${pending.left}, calc(100vw - 380px))`;
    box.querySelector(".q").textContent = "«" + (pending.quote.length > 200 ? pending.quote.slice(0, 200) + "…" : pending.quote) + "»";
    const ta = box.querySelector("textarea"); ta.value = ""; ta.focus();
    ta.onkeydown = e => { if (e.key === "Enter" && (e.metaKey || e.ctrlKey)) saveComment(); if (e.key === "Escape") cancelComment(); };
  }
  function cancelComment() { $("#cmtBox").hidden = true; pending = null; }
  async function saveComment() {
    const text = $("#cmtBox textarea").value.trim(); if (!text || !pending) return;
    await flush();
    const r = await api(`/api/doc/${D.doc.id}/comment`, { lang: D.lang, quote: pending.quote, before: pending.before, text });
    pending = null; $("#cmtBox").hidden = true; getSelection().removeAllRanges();
    D.doc.comments = r.comments; D.doc.stage = r.stage; rerender();
  }
  async function delComment(id) { const r = await api(`/api/doc/${D.doc.id}/comment_delete`, { id }); D.doc.comments = r.comments; rerender(); }
  function jump(id) { const m = document.querySelector(`#doc mark[data-c="${id}"]`); if (m) { m.scrollIntoView({ block: "center", behavior: "smooth" }); m.classList.add("flash"); setTimeout(() => m.classList.remove("flash"), 1500); } else toast("Фрагмент в тексте не найден: его уже переписали"); }

  /* ---------------- tasks ---------------- */
  async function task(path, body, okMsg) {
    if (D.sending) return;  // a double click must not send the task twice
    D.sending = true;
    document.querySelectorAll(".docs-edit .btn.primary").forEach(b => b.disabled = true);
    const pressed = document.activeElement?.closest?.("button");  // show at once that the click was taken
    if (pressed) { pressed.disabled = true; pressed.textContent = "Отправляю…"; }
    try { await flush(); var r = await api(`/api/doc/${D.doc.id}/${path}`, body); }
    finally { D.sending = false; }
    if (!r.ok) { renderEditor(); return toast(r.error || "Не получилось"); }
    toast(okMsg + (r.tmux ? ` — в терминал «${r.tmux}»` : r.via === "terminal" ? " — в открытую сессию проекта в терминале" : " — в фоновую сессию проекта"));
    D.menu = null; await reload();
  }
  const send = () => task("send", {}, "Правки отправлены");
  const translate = () => task("translate", { to: D.lang, retake: $("#retake")?.checked }, "Перевод заказан");
  const opennet = () => task("opennet", {}, "Новость для OpenNet заказана");
  const draft = () => task("draft", { note: $("#draftNote")?.value || "" }, "Черновик заказан");
  function menu(kind) { D.menu = D.menu === kind ? null : kind; renderMenu(); }
  function renderMenu() {
    const el = $("#dkMenu"); if (!el) return;
    if (!D.menu) { el.innerHTML = ""; return; }
    if (D.menu === "announce") {
      el.innerHTML = `<div class="dk-menu"><b>Анонс для соцсетей</b>
        <textarea id="annNote" rows="3" placeholder="Пожелания к анонсу: тон, акценты, для кого, что обязательно упомянуть"></textarea>
        <div><button class="btn primary" onclick="Docs.announce()">Сделать анонс</button> <button class="btn" onclick="Docs.menu(null)">Закрыть</button></div></div>`;
      return;
    }
    const EN = ["aenix", "cozystack", "medium", "devto", "linkedin", "other"];
    const canon = D.doc.canonical || "";
    const rows = Object.entries(D.sites).map(([k, label]) => {
      const url = (D.doc.published || {})[k] || "";
      const needEn = EN.includes(k) && k !== "other", needRu = k === "habr" || k === "opennet";
      const missing = (needEn && !D.doc.en.exists) ? "нужна английская версия" : (needRu && !D.doc.ru.exists) ? "нужна русская версия" : "";
      return `<div class="dk-site-row">
        <input type="checkbox" class="pub-site" value="${k}" ${missing || url ? "" : ""} ${missing ? "disabled" : ""} title="${missing || "Опубликовать здесь"}">
        <b>${esc(label)}${k === "habr" ? ` <span class="muted small">до выбора хабов</span>` : k === "opennet" ? ` <span class="muted small">до Хабра, до капчи; ${D.doc.opennet && D.doc.opennet.exists ? "текст из вкладки OpenNet" : "текст соберётся из русской версии"}</span>` : ""}</b>
        ${EN.includes(k) ? `<label class="small" title="Канонический адрес английской версии: остальные площадки сошлются на него и выйдут после него"><input type="radio" name="canon" value="${k}" ${canon === k ? "checked" : ""} onchange="Docs.setCanonical('${k}')"> канон</label>` : `<span></span>`}
        <input type="text" placeholder="ссылка на публикацию" value="${esc(url)}" onchange="Docs.setUrl('${k}', this.value)">
        ${k === "other" ? `<textarea id="otherNote" rows="2" placeholder="Куда и как публиковать: репозиторий, путь, формат"></textarea>` : ""}
        ${missing ? `<span class="muted small">${missing}</span>` : ""}</div>`;
    }).join("");
    el.innerHTML = `<div class="dk-menu"><b>Публикация</b>
      <p class="muted small">Отметьте площадки и, если нужно, каноническую английскую: она выйдет первой, остальные английские — после неё и со ссылкой на неё. Хабр доводится до выбора хабов, дальше вы сами.</p>
      ${rows}
      <div><button class="btn primary" ${D.doc.stage === "agent" ? "disabled" : ""} onclick="Docs.publishChecked()">Опубликовать отмеченные</button>
        <label class="small"><input type="radio" name="canon" value="" ${canon ? "" : "checked"} onchange="Docs.setCanonical('')"> без канонической</label>
        <button class="btn" onclick="Docs.menu(null)">Закрыть</button></div></div>`;
  }
  function publishChecked() {
    const sites = [...document.querySelectorAll(".pub-site:checked")].map(x => x.value);
    if (!sites.length) return toast("Отметьте хотя бы одну площадку");
    const canonical = document.querySelector('input[name="canon"]:checked')?.value || "";
    task("publish", { sites, canonical, note: $("#otherNote")?.value || "" }, "Публикация заказана");
  }
  const announce = () => task("announce", { note: $("#annNote")?.value || "" }, "Анонс заказан");
  async function setUrl(site, url) { const r = await api(`/api/doc/${D.doc.id}/published`, { site, url }); D.doc.published = r.published; D.doc.stage = r.stage; }
  async function setCanonical(site) { const r = await api(`/api/doc/${D.doc.id}/canonical`, { site }); D.doc.canonical = r.canonical; toast(site ? "Каноническая площадка: " + D.sites[site] : "Без канонической площадки"); }
  async function setStage(stage) { const r = await api(`/api/doc/${D.doc.id}/stage`, { stage }); D.doc.stage = r.stage; }

  /* ---------------- public ---------------- */
  return {
    async render() {
      if (D.doc) return renderEditor();
      const id = location.hash.match(/^#doc\/(\w+)/)?.[1];
      if (id) return open(id);
      renderList(); await loadList(); if (!D.doc) renderList();
    },
    active: () => !!D.doc,
    open, cardClick, close, send, translate, opennet, draft, menu, publishChecked, setCanonical, announce, setUrl, setStage,
    startComment, cancelComment, saveComment, delComment, jump, reload,
    overwrite: () => flush(true),
    lang(l) { flush(); D.lang = l; D.dirty = false; renderEditor(); },
    filter(s) { D.stageFilter = s; renderList(); },
    search(q) { D.q = q; renderList(); const i = $(".docs-list input[type=search]"); i.focus(); i.setSelectionRange(q.length, q.length); },
    async star(id) {
      const d = D.list.find(x => x.id === id); if (!d) return;
      const f = S.focus.find(x => (x.type === "doc" && x.ref === id) || (d.item && x.type === "article" && x.ref === d.item));
      if (f) { S.focus = (await api("/api/focus/remove", { id: f.id })).focus; toast("Убрано из фокуса"); }
      else { S.focus = (await api("/api/focus/add", { type: "doc", ref: id, text: d.title })).focus; toast("Добавлено в фокус сегодня"); }
      renderList();
    },
    async hide(id) { await api(`/api/doc/${id}/hide`, {}); await loadList(); renderList(); toast("Статья убрана. Вернуть её можно в списке «Убранные с панели» внизу"); },
    async unhide(id) { await api(`/api/doc/${id}/unhide`, {}); await loadList(); renderList(); },
    chat(sid) { if (D.doc) openDetail(D.doc.project, "chat", sid || (D.doc.job || D.doc.last_job || {}).sid); },
    async release() { if (!D.doc) return; await api(`/api/doc/${D.doc.id}/release`, {}); open(D.doc.id); toast("Блокировка снята, статью можно править"); },
    addForm() {
      $("#dkAdd").innerHTML = `<div class="dk-menu"><b>Добавить статью</b>
        <select id="addProj">${D.projects.map(p => `<option value="${p.id}">${esc(p.title)}</option>`).join("")}</select>
        <input type="text" id="addPath" placeholder="Путь к файлу или папке статьи, например ~/projects/…/article.ru.md">
        <div><button class="btn primary" onclick="Docs.add()">Добавить</button> <button class="btn" onclick="$('#dkAdd').innerHTML=''">Отмена</button></div></div>`;
    },
    async add() {
      const r = await api("/api/docs/add", { project: $("#addProj").value, path: $("#addPath").value });
      if (!r.ok) return toast(r.error); await loadList(); open(r.id);
    },
    leave() { if (D.doc) { flush(); clearInterval(D.poll); D.doc = null; D.menu = null; } document.onselectionchange = null; },
  };
})();
