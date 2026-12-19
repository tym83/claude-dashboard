/* Finance tab: questions to Claude, dashboards, the weekly check-in and forms for
   accounts, operations, payments, goals, investments and a company stake. */
const Fin = (() => {
  const F = { data: null, view: localStorage.getItem("fin:view") || "overview", asks: [], txMonth: null, tx: null,
              poll: null, charts: {}, chartSeq: 0, form: null, showAllAsks: false };
  const VIEWS = [["overview", "Обзор"], ["checkin", "Сверка недели"], ["tx", "Операции"], ["accounts", "Счета и инвестиции"],
                 ["payments", "Платежи"], ["goals", "Цели и заработок"], ["settings", "Категории и настройки"]];
  const root = () => $("#main");
  const MONTHS = ["янв", "фев", "мар", "апр", "май", "июн", "июл", "авг", "сен", "окт", "ноя", "дек"];
  const SYM = { EUR: "€", USD: "$", RUB: "₽", GBP: "£", CZK: "Kč", KZT: "₸", UZS: "сум", CHF: "CHF", AED: "AED" };

  /* ---------------- formatting ---------------- */
  const nf0 = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 0 });
  const nf2 = new Intl.NumberFormat("ru-RU", { maximumFractionDigits: 2 });
  function money(v, cur, exact) {
    if (v === null || v === undefined || isNaN(v)) return "—";
    const c = cur || F.data?.base || "";
    const n = (exact || Math.abs(v) < 100 ? nf2 : nf0).format(v);
    return `${n} ${SYM[c] || c}`.trim();
  }
  const short = v => {
    const a = Math.abs(v);
    if (a >= 1e6) return nf2.format(+(v / 1e6).toFixed(2)) + " млн";
    if (a >= 1e4) return nf0.format(Math.round(v / 1e3)) + " тыс.";
    return nf0.format(v);
  };
  const monthLabel = m => { const [y, mm] = m.split("-"); return `${MONTHS[+mm - 1]} ${y.slice(2)}`; };
  const dayLabel = d => new Date(d + "T00:00").toLocaleDateString("ru-RU", { day: "numeric", month: "short" });
  const pct = v => v === null || v === undefined ? "—" : `${v > 0 ? "+" : ""}${nf2.format(+v.toFixed(1))}%`;
  const plural = (n, a, b, c) => { const m = Math.abs(n) % 100, k = m % 10; return m > 10 && m < 20 ? c : k === 1 ? a : k > 1 && k < 5 ? b : c; };
  const today = () => new Date().toISOString().slice(0, 10);

  /* ---------------- data ---------------- */
  async function load() {
    F.data = await api("/api/finance");
    $("#finDue") && ($("#finDue").style.display = F.data.checkin.due ? "" : "none");
  }
  async function loadAsks() { F.asks = (await api("/api/finance/asks")).asks; }
  async function loadTx() {
    F.txMonth = F.txMonth || F.data.today.slice(0, 7);
    F.tx = (await api("/api/finance/tx?month=" + F.txMonth)).transactions;
  }
  async function refresh() { await load(); if (F.view === "tx") await loadTx(); render(); }

  /* ---------------- charts ---------------- */
  const PALETTE = ["--fc-1", "--fc-2", "--fc-3", "--fc-4", "--fc-5", "--fc-6", "--fc-7", "--fc-8"];
  const col = i => `var(${PALETTE[i % PALETTE.length]})`;
  function ticks(min, max, n = 4) {
    if (min === max) { max = min + 1; }
    const raw = (max - min) / n, mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const step = [1, 2, 2.5, 5, 10].map(k => k * mag).find(s => s >= raw) || raw;
    const lo = Math.floor(min / step) * step, hi = Math.ceil(max / step) * step;
    const out = []; for (let v = lo; v <= hi + step / 2; v += step) out.push(+v.toFixed(10));
    return out;
  }
  function legend(spec) {
    if (spec.series.length < 2) return "";
    return `<div class="fc-legend">${spec.series.map((s, i) => `<span><i style="background:${s.color || col(i)}"></i>${esc(s.name)}</span>`).join("")}</div>`;
  }
  function chart(spec) {
    const lbl = x => /^\d{4}-\d{2}$/.test(x) ? monthLabel(x) : /^\d{4}-\d{2}-\d{2}$/.test(x) ? dayLabel(x) : String(x);
    spec = { ...spec, x: (spec.x || []).map(lbl), series: (spec.series || []).slice(0, 8).map((s, i) => ({ ...s, color: s.color || col(i), data: (s.data || []).map(v => v === null ? null : +v) })) };
    const id = "fc" + (++F.chartSeq); F.charts[id] = spec;
    const head = spec.title ? `<div class="fc-title">${esc(spec.title)}</div>` : "";
    let body;
    try {
      body = spec.type === "donut" ? donut(spec, id) : spec.type === "bar" || spec.type === "stacked" ? bars(spec, id) : line(spec, id);
    } catch (e) { body = `<div class="muted small">График не построился: ${esc(e.message)}</div>`; }
    return `<figure class="fc" id="${id}">${head}${spec.type === "donut" ? "" : legend(spec)}${body}</figure>`;
  }
  const W = 640, H = 230, PL = 58, PR = 14, PT = 10, PB = 26;
  function frame(spec, min, max) {
    const t = ticks(min, max); const y0 = t[0], y1 = t[t.length - 1];
    const y = v => PT + (H - PT - PB) * (1 - (v - y0) / (y1 - y0 || 1));
    const grid = t.map(v => `<line x1="${PL}" x2="${W - PR}" y1="${y(v)}" y2="${y(v)}" class="fc-grid${v === 0 ? " zero" : ""}"/>
      <text x="${PL - 8}" y="${y(v) + 4}" class="fc-ax" text-anchor="end">${short(v)}</text>`).join("");
    const n = spec.x.length, every = Math.max(1, Math.ceil(n / 8));
    return { y, grid, n, every };
  }
  function xLabels(spec, xAt, every) {
    const n = spec.x.length;
    return spec.x.map((l, i) => (i % every === 0 && n - 1 - i >= every / 2) || i === n - 1
      ? `<text x="${xAt(i)}" y="${H - 7}" class="fc-ax" text-anchor="middle">${esc(l)}</text>` : "").join("");
  }
  function line(spec, id) {
    const all = spec.series.flatMap(s => s.data).filter(v => v !== null && !isNaN(v));
    if (!all.length) return `<div class="muted small fc-empty">Нет данных</div>`;
    const { y, grid, n, every } = frame(spec, Math.min(0, ...all), Math.max(...all));
    const xAt = i => n === 1 ? (PL + W - PR) / 2 : PL + (W - PL - PR) * i / (n - 1);
    const paths = spec.series.map(s => {
      let d = "", pen = false;
      s.data.forEach((v, i) => { if (v === null || isNaN(v)) { pen = false; return; } d += `${pen ? "L" : "M"}${xAt(i).toFixed(1)},${y(v).toFixed(1)}`; pen = true; });
      const dots = n <= 1 ? s.data.map((v, i) => v === null ? "" : `<circle cx="${xAt(i)}" cy="${y(v)}" r="4" fill="${s.color}"/>`).join("") : "";
      return `<path d="${d}" fill="none" stroke="${s.color}" stroke-width="2" stroke-linejoin="round" stroke-linecap="round"/>${dots}`;
    }).join("");
    const hits = spec.x.map((_, i) => { const w = (W - PL - PR) / Math.max(1, n - 1); return `<rect class="fc-hit" data-c="${id}" data-i="${i}" x="${xAt(i) - w / 2}" y="${PT}" width="${w}" height="${H - PT - PB}"/>`; }).join("");
    return `<svg viewBox="0 0 ${W} ${H}" class="fc-svg">${grid}${xLabels(spec, xAt, every)}${paths}<line class="fc-cross" x1="0" x2="0" y1="${PT}" y2="${H - PB}" style="display:none"/>${hits}</svg>`;
  }
  function bars(spec, id) {
    const stacked = spec.type === "stacked";
    const n = spec.x.length, k = spec.series.length;
    let vals = spec.series.flatMap(s => s.data).filter(v => v !== null && !isNaN(v));
    if (stacked) vals = spec.x.flatMap((_, i) => [spec.series.reduce((a, s) => a + Math.max(0, s.data[i] || 0), 0), spec.series.reduce((a, s) => a + Math.min(0, s.data[i] || 0), 0)]);
    if (!vals.length) return `<div class="muted small fc-empty">Нет данных</div>`;
    const { y, grid, every } = frame(spec, Math.min(0, ...vals), Math.max(0, ...vals));
    const slot = (W - PL - PR) / n, xAt = i => PL + slot * (i + .5);
    const groupW = Math.min(slot * .72, stacked ? 34 : 18 * k + 2 * (k - 1));
    const bw = stacked ? groupW : (groupW - 2 * (k - 1)) / k;
    const rbar = (x, v0, v1, color) => {
      const top = y(Math.max(v0, v1)), bot = y(Math.min(v0, v1)), h = Math.max(0, bot - top - (stacked ? 2 : 0));
      if (h < .5) return "";
      const r = Math.min(4, bw / 2, h);
      const up = v1 >= v0;
      // Rounded at the data end, square at the baseline.
      const d = up ? `M${x},${top + h}V${top + r}Q${x},${top} ${x + r},${top}H${x + bw - r}Q${x + bw},${top} ${x + bw},${top + r}V${top + h}Z`
                   : `M${x},${top}V${top + h - r}Q${x},${top + h} ${x + r},${top + h}H${x + bw - r}Q${x + bw},${top + h} ${x + bw},${top + h - r}V${top}Z`;
      return `<path d="${d}" fill="${color}"/>`;
    };
    let marks = "";
    spec.x.forEach((_, i) => {
      const left = xAt(i) - groupW / 2;
      let pos = 0, neg = 0;
      spec.series.forEach((s, j) => {
        const v = s.data[i]; if (v === null || isNaN(v) || !v) return;
        if (stacked) { const from = v >= 0 ? pos : neg; const to = from + v; v >= 0 ? pos = to : neg = to; marks += rbar(left, from, to, s.color); }
        else marks += rbar(left + j * (bw + 2), 0, v, s.color);
      });
    });
    const hits = spec.x.map((_, i) => `<rect class="fc-hit" data-c="${id}" data-i="${i}" x="${PL + slot * i}" y="${PT}" width="${slot}" height="${H - PT - PB}"/>`).join("");
    return `<svg viewBox="0 0 ${W} ${H}" class="fc-svg">${grid}${xLabels(spec, xAt, every)}${marks}${hits}</svg>`;
  }
  function donut(spec, id) {
    const s = spec.series[0] || { data: [] };
    const items = spec.x.map((l, i) => ({ l, v: Math.max(0, +s.data[i] || 0), c: col(i) })).filter(x => x.v > 0);
    const total = items.reduce((a, x) => a + x.v, 0);
    if (!total) return `<div class="muted small fc-empty">Нет данных</div>`;
    const R = 70, r = 46, cx = 80, cy = 80;
    let a0 = -Math.PI / 2, arcs = "";
    items.forEach((x, i) => {
      const a1 = a0 + 2 * Math.PI * x.v / total, large = a1 - a0 > Math.PI ? 1 : 0;
      const p = (a, rad) => `${cx + rad * Math.cos(a)},${cy + rad * Math.sin(a)}`;
      arcs += items.length === 1
        ? `<circle cx="${cx}" cy="${cy}" r="${(R + r) / 2}" fill="none" stroke="${x.c}" stroke-width="${R - r}"/>`
        : `<path class="fc-hit-d" data-c="${id}" data-i="${spec.x.indexOf(x.l)}" d="M${p(a0, R)}A${R},${R} 0 ${large} 1 ${p(a1, R)}L${p(a1, r)}A${r},${r} 0 ${large} 0 ${p(a0, r)}Z" fill="${x.c}" stroke="var(--surface)" stroke-width="2"/>`;
      a0 = a1;
    });
    const list = items.map(x => `<li><i style="background:${x.c}"></i><span>${esc(x.l)}</span><b>${money(x.v, spec.unit)}</b><em>${nf0.format(x.v / total * 100)}%</em></li>`).join("");
    return `<div class="fc-donut"><svg viewBox="0 0 160 160" width="150" height="150">${arcs}</svg><ul>${list}</ul></div>`;
  }
  function tooltip(e) {
    const t = e.target.closest(".fc-hit, .fc-hit-d"), tip = $("#fcTip");
    document.querySelectorAll(".fc-cross").forEach(l => l.style.display = "none");
    if (!t) { if (tip) tip.style.display = "none"; return; }
    const spec = F.charts[t.dataset.c]; if (!spec) return;
    const i = +t.dataset.i;
    const rows = spec.type === "donut"
      ? `<div><b>${money(spec.series[0].data[i], spec.unit)}</b></div>`
      : spec.series.map(s => `<div><i style="background:${s.color}"></i>${esc(s.name)}<b>${s.data[i] === null || s.data[i] === undefined ? "—" : money(s.data[i], spec.unit)}</b></div>`).join("");
    tip.innerHTML = `<div class="fc-tip-h">${esc(spec.x[i])}</div>${rows}`;
    tip.style.display = "block";
    const x = Math.min(e.clientX + 14, innerWidth - tip.offsetWidth - 8), y = Math.min(e.clientY + 14, innerHeight - tip.offsetHeight - 8);
    tip.style.left = x + "px"; tip.style.top = y + "px";
    if (t.classList.contains("fc-hit") && spec.type === "line") {
      const svg = t.ownerSVGElement, cross = svg.querySelector(".fc-cross");
      const cx = +t.getAttribute("x") + +t.getAttribute("width") / 2; cross.setAttribute("x1", cx); cross.setAttribute("x2", cx); cross.style.display = "";
    }
  }

  /* ---------------- questions to Claude ---------------- */
  const SUGGEST = ["Могу ли я позволить себе отпуск за 3000 € в марте?", "Покажи график трат по категориям за полгода",
                   "На что ушло больше всего денег в этом месяце?", "Когда я накоплю на все цели при нынешнем темпе?",
                   "Сколько мне нужно зарабатывать, чтобы купить квартиру за 3 года?", "Спрогнозируй остаток денег на год с учётом платежей"];
  function askBar() {
    const threads = [];
    const seen = new Set();
    for (const a of F.asks) { if (!seen.has(a.thread)) { seen.add(a.thread); threads.push(F.asks.filter(x => x.thread === a.thread).reverse()); } }
    const shown = F.showAllAsks ? threads : threads.slice(0, 2);
    return `<section class="fin-ask">
      <form class="fin-ask-row" onsubmit="Fin.ask(event)">
        <input id="finQ" type="text" autocomplete="off" placeholder="Спросите Claude о деньгах: могу ли я позволить себе…, покажи график…, спрогнозируй…">
        <button class="btn primary">Спросить</button>
      </form>
      ${F.asks.length ? "" : `<div class="fin-suggest">${SUGGEST.map(s => `<button type="button" onclick="Fin.suggest(this)">${esc(s)}</button>`).join("")}</div>`}
      ${shown.map(thread).join("")}
      ${threads.length > 2 ? `<button class="btn small" onclick="Fin.toggleAsks()">${F.showAllAsks ? "Свернуть" : `Прошлые вопросы · ${threads.length - 2}`}</button>` : ""}
    </section>`;
  }
  function thread(items) {
    const last = items[items.length - 1];
    return `<article class="fin-thread">${items.map(a => `
      <div class="fin-q"><span>${esc(a.q)}</span><span class="muted small">${dateTime(a.at)}</span>
        <button class="hide-btn" title="Удалить вопрос" onclick="Fin.removeAsk('${a.id}')">×</button></div>
      <div class="fin-a ${a.status}">${a.status === "running"
        ? `<div class="fin-steps"><span class="spin"></span>${esc(a.steps?.length ? a.steps[a.steps.length - 1] : "Claude думает…")}</div>`
        : answer(a.answer)}</div>`).join("")}
      ${last.status === "running" ? "" : `<form class="fin-follow" onsubmit="Fin.ask(event, '${last.id}')"><input type="text" placeholder="Уточнить или спросить дальше в этом же разговоре"><button class="btn small">Отправить</button></form>`}
    </article>`;
  }
  function answer(text) {
    const parts = String(text || "").split(/```chart\s*\n([\s\S]*?)```/);
    return parts.map((p, i) => {
      if (i % 2 === 0) return p.trim() ? mdBlock(splitLists(p.trim())) : "";
      try { return chart(JSON.parse(p)); } catch (e) { return `<pre><code>${esc(p)}</code></pre>`; }
    }).join("");
  }
  // The chat renderer reads a list only when it stands as its own paragraph.
  function splitLists(text) {
    const isItem = l => /^\s*([-*]|\d+\.)\s+/.test(l);
    const out = [];
    for (const l of text.split("\n")) {
      const prev = out[out.length - 1];
      if (prev !== undefined && prev.trim() && isItem(l) !== isItem(prev)) out.push("");
      out.push(l);
    }
    return out.join("\n");
  }
  async function ask(e, follow) {
    e.preventDefault();
    const input = follow ? e.target.querySelector("input") : $("#finQ");
    const q = input.value.trim(); if (!q) return;
    input.value = "";
    try { await api("/api/finance/ask", { q, follow }); } catch (err) { toast(err.message); return; }
    await loadAsks(); render(); watch();
  }
  function watch() {
    clearInterval(F.poll);
    F.poll = setInterval(async () => {
      if (S.page !== "finance") return;
      const running = F.asks.some(a => a.status === "running");
      await loadAsks();
      if (running && !F.asks.some(a => a.status === "running")) { clearInterval(F.poll); F.poll = null; await load(); }
      const keep = document.activeElement && document.activeElement.closest(".fin-ask") ? null : true;
      if (keep) render(); else { const box = $(".fin-ask"); if (box) { const tmp = document.createElement("div"); tmp.innerHTML = askBar(); /* keep focus: update answers only */ box.querySelectorAll(".fin-thread").forEach((t, i) => { const n = tmp.querySelectorAll(".fin-thread")[i]; if (n && t.querySelector(".fin-a.running")) t.replaceWith(n); }); } }
    }, 1500);
  }

  /* ---------------- views ---------------- */
  function render() {
    if (!F.data) { root().innerHTML = `<p class="muted" style="padding:24px">Загружаю финансы…</p>`; load().then(loadAsks).then(() => { render(); if (F.asks.some(a => a.status === "running")) watch(); }).catch(e => root().innerHTML = `<p style="padding:24px">Не загрузилось: ${esc(e.message)}</p>`); return; }
    F.charts = {}; F.chartSeq = 0;
    const d = F.data;
    const nav = `<nav class="fin-nav seg">${VIEWS.map(([k, l]) => `<button class="${F.view === k ? "on" : ""}" onclick="Fin.go('${k}')">${l}${k === "checkin" && d.checkin.due ? ' <span class="dot"></span>' : ""}</button>`).join("")}</nav>`;
    const warn = d.missing_fx.length ? `<div class="fin-banner">Нет курса для ${d.missing_fx.join(", ")}: суммы в этих валютах пока считаются один к одному. Курсы обновляются раз в день; можно задать вручную в «Категории и настройки».</div>` : "";
    const views = { overview, checkin, tx: txView, accounts, payments, goals, settings };
    root().innerHTML = `<div class="fin">${askBar()}${nav}${warn}<div class="fin-body">${(views[F.view] || overview)()}</div></div><div id="fcTip" class="fc-tip"></div>`;
  }
  function go(v) {
    F.view = v; localStorage.setItem("fin:view", v);
    if (v === "tx" && !F.tx) { loadTx().then(render); }
    render();
  }

  function tile(label, value, note, cls = "") {
    return `<div class="fin-tile ${cls}"><div class="l">${label}</div><div class="v">${value}</div>${note ? `<div class="n">${note}</div>` : ""}</div>`;
  }
  function delta(field, days) {
    const h = F.data.history; if (h.length < 2) return "";
    const ref = new Date(Date.now() - days * 864e5).toISOString().slice(0, 10);
    const past = [...h].reverse().find(p => p.date <= ref); if (!past) return "";
    const now = h[h.length - 1], dv = (now[field] ?? (now.total - now.equity)) - (past[field] ?? (past.total - past.equity));
    return `<span class="${dv >= 0 ? "up" : "down"}">${dv >= 0 ? "+" : "−"}${money(Math.abs(dv))}</span> за ${days} дн.`;
  }
  function overview() {
    const d = F.data, n = d.net, m = d.month, base = d.base;
    if (!d.accounts.length && !d.month.spent) return onboarding();
    const free = d.avg.income - d.avg.expense;
    const pace = m.budget ? m.spent / m.budget : null, dayShare = m.day / m.days;
    const withoutEquity = n.total - n.equity;
    const h = d.history;
    const due = d.checkin.due ? `<div class="fin-banner action">${d.checkin.last ? `Последняя сверка была ${d.checkin.days_since} ${plural(d.checkin.days_since, "день", "дня", "дней")} назад.` : "Сверок ещё не было."} Сверка занимает пять минут: остатки по счетам и траты за неделю. <button class="btn small primary" onclick="Fin.go('checkin')">Провести сверку</button></div>` : "";
    const tiles = `<div class="fin-tiles">
      ${tile("Капитал без доли в компании", money(withoutEquity), delta("x", 30) || "&nbsp;")}
      ${tile("Деньги на счетах", money(n.liquid), d.cushion.months !== null ? `подушка на ${nf2.format(+d.cushion.months.toFixed(1))} мес. из ${d.cushion.target_months}` : "", d.cushion.months !== null && d.cushion.months < d.cushion.target_months / 2 ? "bad" : "")}
      ${tile("Траты в этом месяце", money(m.spent), m.budget ? `${nf0.format(pace * 100)}% бюджета ${money(m.budget)}, прошло ${nf0.format(dayShare * 100)}% месяца` : "бюджеты не заданы", pace !== null && pace > dayShare + .1 ? "bad" : "")}
      ${tile("Свободно в месяц", money(free), `доходы ${money(d.avg.income)} минус расходы ${money(d.avg.expense)}`, free < 0 ? "bad" : "")}
      ${tile("Сбережения и инвестиции", money(n.invest), d.investments.gain !== null ? `доход по бумагам ${money(d.investments.gain)}` : "")}
      ${d.equity.length ? tile("Доля в компании", money(n.equity), "оценка с учётом скидки за неликвидность") : ""}
      ${n.debt ? tile("Долги", money(-n.debt), "кредиты и кредитные карты", "bad") : ""}
    </div>`;
    const worth = chart({ type: "line", title: "Капитал во времени", unit: base, x: h.map(p => dayLabel(p.date)),
      series: [{ name: "Капитал без доли в компании", data: h.map(p => p.total - p.equity) }, { name: "Деньги на счетах", data: h.map(p => p.liquid) }] });
    const cf = d.cashflow;
    const flow = chart({ type: "bar", title: "Доходы и расходы по месяцам", unit: base, x: cf.map(f => monthLabel(f.month)),
      series: [{ name: "Доходы", data: cf.map(f => f.income) }, { name: "Расходы", data: cf.map(f => f.expense) }] });
    const fc = d.forecast;
    const forecast = chart({ type: "line", title: "Прогноз денег на счетах на год", unit: base, x: fc.map(f => monthLabel(f.month)),
      series: [{ name: "При нынешнем темпе", data: fc.map(f => f.liquid) }, { name: "С покупками по целям", data: fc.map(f => f.after_goals) },
               { name: `Подушка на ${d.cushion.target_months} мес.`, data: fc.map(() => d.cushion.target), color: "var(--ink-3)" }] });
    return `${due}${tiles}
      <div class="fin-grid">
        <div class="fin-card">${worth}</div>
        <div class="fin-card">${flow}<div class="muted small">${esc(d.avg.source)}</div></div>
        <div class="fin-card">${categoryBars()}</div>
        <div class="fin-card">${upcoming(8)}</div>
        <div class="fin-card">${goalsMini()}</div>
        <div class="fin-card">${forecast}<div class="muted small">Прогноз продолжает средние доходы и расходы; покупки по целям списываются в месяц срока.</div></div>
      </div>`;
  }
  function onboarding() {
    return `<div class="fin-empty-state">
      <h2>С чего начать</h2>
      <p>Учёт держится на одной привычке: раз в неделю сверить остатки на счетах и записать траты, хотя бы одной суммой по категориям. Всё остальное, включая графики, прогнозы и ответы Claude, панель считает из этого сама.</p>
      <ol>
        <li><a href="#" onclick="Fin.edit('accounts');return false">Добавьте счета</a>: карты, наличные, накопительные и брокерские счета, кредиты. Для каждого укажите текущий остаток.</li>
        <li>Задайте <a href="#" onclick="Fin.go('settings');return false">бюджеты по категориям</a> и основную валюту.</li>
        <li>Внесите <a href="#" onclick="Fin.go('payments');return false">регулярные платежи</a>: аренду, кредиты, подписки, зарплату.</li>
        <li>Поставьте <a href="#" onclick="Fin.go('goals');return false">цели по покупкам</a> со сроками, и панель посчитает, сколько откладывать и зарабатывать.</li>
      </ol>
      <p class="muted">Можно и проще: напишите в строке вверху, например, «у меня карта Revolut, на ней 2 300 евро, и наличными 150 евро», и Claude заведёт счета сам.</p>
    </div>`;
  }
  function categoryBars(all) {
    const m = F.data.month, rows = all ? m.categories : m.categories.slice(0, 9);
    if (!rows.length) return `<div class="fc-title">Траты месяца по категориям</div><p class="muted small">В этом месяце трат ещё нет.</p>`;
    const max = Math.max(...rows.map(r => Math.max(r.spent, r.budget || 0, r.avg3)), 1);
    const share = m.day / m.days;
    return `<div class="fc-title">Траты месяца по категориям</div>
      <div class="fin-cats">${rows.map(r => {
        const over = r.budget && r.spent > r.budget, ahead = r.budget && !r.essential && r.spent > r.budget * share * 1.1 && !over;
        return `<div class="fin-cat" title="В среднем за 3 месяца: ${money(r.avg3)}">
          <span class="nm">${esc(r.name)}</span>
          <span class="bar"><i style="width:${r.spent / max * 100}%" class="${over ? "over" : ahead ? "ahead" : ""}"></i>${r.budget ? `<b style="left:${r.budget / max * 100}%"></b>` : ""}</span>
          <span class="vl">${money(r.spent)}${r.budget ? `<em> из ${money(r.budget)}</em>` : ""}</span></div>`;
      }).join("")}</div>
      <div class="muted small">Чёрта — бюджет на месяц. Оранжевым — необязательные траты, которые идут быстрее бюджета, красным — превышение.</div>`;
  }
  function upcoming(limit) {
    const u = F.data.upcoming.slice(0, limit || 999);
    return `<div class="fc-title">Ближайшие платежи</div>${u.length ? `<ul class="fin-list">${u.map(o => `<li><span class="dt">${dayLabel(o.date)}</span><span class="nm">${esc(o.name)}</span><b class="${o.kind === "income" ? "up" : ""}">${o.kind === "income" ? "+" : "−"}${money(o.amount, o.currency)}</b></li>`).join("")}</ul>`
      : `<p class="muted small">Регулярных платежей нет. <a href="#" onclick="Fin.go('payments');return false">Добавить</a></p>`}`;
  }
  function goalsMini() {
    const g = F.data.goals.filter(x => x.status === "active");
    return `<div class="fc-title">Цели</div>${g.length ? g.map(goalRow).join("") + `<div class="fin-plan-line">Чтобы успеть ко всем срокам, откладывайте <b>${money(F.data.goals_monthly)}</b> в месяц. <a href="#" onclick="Fin.go('goals');return false">Сколько нужно зарабатывать</a></div>`
      : `<p class="muted small">Целей нет. <a href="#" onclick="Fin.edit('goals');return false">Поставить цель</a></p>`}`;
  }
  function goalRow(g) {
    return `<div class="fin-goal" onclick="Fin.edit('goals', ${g.id})">
      <div class="top"><b>${esc(g.name)}</b><span>${money(g.saved_now, g.currency)} из ${money(g.amount, g.currency)}</span></div>
      <div class="progress"><i style="width:${g.progress * 100}%"></i></div>
      <div class="muted small">${g.deadline ? `до ${dayLabel(g.deadline)} ${g.deadline.slice(0, 4)} · ${g.remaining ? `откладывать ${money(g.monthly, g.currency)} в месяц` : "накоплено"}` : "без срока"}</div></div>`;
  }

  /* ----- check-in ----- */
  function checkin() {
    const d = F.data, acc = d.accounts.filter(a => !a.archived);
    const cats = d.lists.categories.filter(c => c.kind === "expense" && !c.archived);
    const manual = d.holdings.filter(h => !h.archived && !(h.auto && h.symbol));
    const auto = d.holdings.filter(h => !h.archived && h.auto && h.symbol);
    if (!acc.length) return `<div class="fin-card"><p>Сначала добавьте счета: сверка сравнивает их остатки. <button class="btn small primary" onclick="Fin.edit('accounts')">Добавить счёт</button></p></div>`;
    return `<form class="fin-checkin" onsubmit="Fin.saveCheckin(event)">
      <div class="fin-card"><h3>1. Остатки на счетах сегодня</h3>
        <p class="muted small">Откройте банковские приложения и впишите, сколько сейчас на каждом счёте. По кредитам и кредиткам — сколько осталось вернуть. Пустое поле оставит прежний остаток.</p>
        <div class="fin-rows">${acc.map(a => `<label class="fin-row"><span>${esc(a.name)}<em>${a.kind_label !== a.name ? esc(a.kind_label) + " · " : ""}было ${a.balance === null ? "—" : money(a.balance, a.currency, true)}${a.balance_date ? ", " + dayLabel(a.balance_date) : ""}</em></span>
          <input type="number" step="0.01" name="b${a.id}" placeholder="${a.balance ?? ""}" inputmode="decimal"><i>${esc(a.currency)}</i></label>`).join("")}</div></div>
      ${d.holdings.length ? `<div class="fin-card"><h3>2. Цены бумаг</h3>
        ${auto.length ? `<p class="small">Котировки ${auto.map(h => esc(h.symbol)).join(", ")} подтягиваются сами. <button type="button" class="btn small" onclick="Fin.prices(this)">Обновить сейчас</button></p>` : ""}
        ${manual.length ? `<div class="fin-rows">${manual.map(h => `<label class="fin-row"><span>${esc(h.name)}<em>${nf2.format(h.quantity)} шт., было ${money(h.price, h.currency, true)}</em></span>
          <input type="number" step="0.0001" name="p${h.id}" placeholder="${h.price}"><i>${esc(h.currency)}</i></label>`).join("")}</div>` : ""}</div>` : ""}
      <div class="fin-card"><h3>${d.holdings.length ? 3 : 2}. Траты за неделю одной суммой</h3>
        <p class="muted small">Если операции за неделю по одной не записывали, впишите примерные суммы по категориям в ${esc(d.base)}. Если записывали — оставьте пустым.</p>
        <div class="fin-rows cols">${cats.map(c => `<label class="fin-row"><span>${esc(c.name)}</span><input type="number" step="0.01" name="c${c.id}"><i>${esc(d.base)}</i></label>`).join("")}</div></div>
      <div class="fin-card"><h3>Итог</h3>
        <label class="fin-check"><input type="checkbox" name="book" checked> Если деньги на счетах уменьшились сильнее, чем по записанным тратам, записать разницу как «Прочее»</label>
        <textarea name="note" rows="2" placeholder="Заметка к неделе: что было необычного"></textarea>
        <button class="btn primary">Сохранить сверку</button></div>
    </form>`;
  }
  async function saveCheckin(e) {
    e.preventDefault();
    const f = e.target, body = { balances: {}, prices: {}, spend: {}, note: f.note.value, book_untracked: f.book.checked };
    for (const el of f.querySelectorAll("input[type=number]")) {
      if (el.value === "") continue;
      const kind = el.name[0], id = el.name.slice(1);
      ({ b: body.balances, p: body.prices, c: body.spend })[kind][id] = el.value;
    }
    try {
      const r = await api("/api/finance/checkin", body);
      await load();
      F.view = "overview"; localStorage.setItem("fin:view", "overview"); render();
      if (r.untracked === null || r.untracked === undefined) toast("Сверка сохранена. Со следующей панель покажет, сколько трат прошло мимо записей");
      else if (Math.abs(r.untracked) < 1) toast("Сверка сохранена: записи сходятся с остатками");
      else toast(r.untracked < 0 ? `Сверка сохранена. ${money(-r.untracked)} ушло мимо записей${r.booked ? ": сумма записана в «Прочее»" : ""}` : `Сверка сохранена. На счетах на ${money(r.untracked)} больше, чем по записям: возможно, не записан доход`);
    } catch (err) { toast(err.message); }
  }
  async function prices(btn) {
    btn.disabled = true; btn.textContent = "Обновляю…";
    try { const r = await api("/api/finance/prices", {}); await load(); render(); toast(`Обновлено бумаг: ${r.updated}${r.failed.length ? `; не нашлись котировки: ${r.failed.join(", ")}` : ""}`); }
    catch (err) { toast(err.message); btn.disabled = false; btn.textContent = "Обновить сейчас"; }
  }

  /* ----- operations ----- */
  function txView() {
    const d = F.data, L = d.lists;
    if (!F.tx) return `<p class="muted">Загружаю операции…</p>`;
    const cats = L.categories.filter(c => !c.archived), accs = L.accounts.filter(a => !a.archived);
    const [y, m] = F.txMonth.split("-").map(Number);
    const shift = k => { const dt = new Date(y, m - 1 + k, 1); return `${dt.getFullYear()}-${String(dt.getMonth() + 1).padStart(2, "0")}`; };
    const sum = k => F.tx.filter(t => t.kind === k).reduce((a, t) => a + t.amount, 0);
    const opt = (list, sel) => list.map(x => `<option value="${x.id}" ${x.id === sel ? "selected" : ""}>${esc(x.name)}</option>`).join("");
    return `<form class="fin-quick fin-card" onsubmit="Fin.quickAdd(event)">
        <div class="seg" id="qkKind"><button type="button" class="on" data-k="expense">Расход</button><button type="button" data-k="income">Доход</button><button type="button" data-k="transfer">Перевод</button></div>
        <input type="date" name="date" value="${today()}">
        <input type="number" step="0.01" name="amount" placeholder="Сумма" required inputmode="decimal">
        <select name="currency">${[...new Set([d.base, ...accs.map(a => a.currency)])].map(c => `<option>${c}</option>`).join("")}</select>
        <select name="category_id" class="qk-cat"><option value="">Категория</option>${opt(cats.filter(c => c.kind === "expense"))}</select>
        <select name="account_id"><option value="">Счёт</option>${opt(accs)}</select>
        <select name="to_account_id" class="qk-to" style="display:none"><option value="">На счёт</option>${opt(accs)}</select>
        <input type="text" name="note" placeholder="Заметка">
        <button class="btn primary">Записать</button>
      </form>
      <div class="fin-card">
        <div class="fin-tx-head"><button class="btn small" onclick="Fin.month('${shift(-1)}')">←</button><b>${MONTHS[m - 1]} ${y}</b><button class="btn small" onclick="Fin.month('${shift(1)}')">→</button>
          <span class="muted">доходы <b class="up">${money(sum("income"))}</b> · расходы <b>${money(sum("expense"))}</b></span></div>
        ${F.tx.length ? `<table class="fin-table"><tr><th>Дата</th><th>Категория</th><th>Счёт</th><th>Заметка</th><th class="r">Сумма</th></tr>
          ${F.tx.map(t => `<tr onclick="Fin.edit('transactions', ${t.id})"><td>${dayLabel(t.date)}</td><td>${t.kind === "transfer" ? "Перевод" : esc(t.category || "—")}</td>
            <td>${esc(t.account || "")}${t.kind === "transfer" ? " → " + esc(t.to_account || "") : ""}</td><td class="muted">${esc(t.note)}</td>
            <td class="r ${t.kind === "income" ? "up" : ""}">${t.kind === "income" ? "+" : t.kind === "expense" ? "−" : ""}${money(t.amount, t.currency, true)}</td></tr>`).join("")}</table>`
          : `<p class="muted">В этом месяце операций нет.</p>`}
      </div>`;
  }
  function bindQuick() {
    const seg = $("#qkKind"); if (!seg) return;
    seg.onclick = e => {
      const b = e.target.closest("button"); if (!b) return;
      [...seg.children].forEach(x => x.classList.toggle("on", x === b));
      const k = b.dataset.k, cats = F.data.lists.categories.filter(c => !c.archived && c.kind === (k === "income" ? "income" : "expense"));
      const f = seg.closest("form");
      f.category_id.innerHTML = `<option value="">Категория</option>` + cats.map(c => `<option value="${c.id}">${esc(c.name)}</option>`).join("");
      f.category_id.style.display = k === "transfer" ? "none" : ""; f.to_account_id.style.display = k === "transfer" ? "" : "none";
    };
  }
  async function quickAdd(e) {
    e.preventDefault();
    const f = e.target, kind = $("#qkKind .on").dataset.k;
    const values = { kind, date: f.date.value, amount: f.amount.value, currency: f.currency.value, account_id: f.account_id.value,
                     category_id: kind === "transfer" ? "" : f.category_id.value, to_account_id: kind === "transfer" ? f.to_account_id.value : "", note: f.note.value };
    try { await api("/api/finance/save", { table: "transactions", values }); f.amount.value = ""; f.note.value = ""; F.txMonth = values.date.slice(0, 7); await loadTx(); await load(); render(); $(".fin-quick [name=amount]").focus(); }
    catch (err) { toast(err.message); }
  }

  /* ----- accounts and investments ----- */
  function accounts() {
    const d = F.data, groups = {};
    d.accounts.filter(a => !a.archived).forEach(a => (groups[a.group] = groups[a.group] || []).push(a));
    const archived = d.accounts.filter(a => a.archived);
    const comp = Object.entries(d.groups).filter(([k]) => k !== "debt" && k !== "equity").map(([k, l]) => [l, d.net[k]]).filter(([, v]) => v > 0);
    const alloc = {};
    d.holdings.filter(h => !h.archived).forEach(h => alloc[d.lists.holding_kinds[h.kind] || h.kind] = (alloc[d.lists.holding_kinds[h.kind] || h.kind] || 0) + h.value_base);
    const groupBlock = ([g, list]) => `<div class="fin-card"><div class="fin-card-h"><h3>${esc(d.groups[g])}</h3><b>${money(list.reduce((a, x) => a + x.balance_base + x.holdings_base, 0))}</b></div>
      <table class="fin-table">${list.map(a => `<tr><td onclick="Fin.edit('accounts', ${a.id})" class="link">${esc(a.name)}<div class="muted small">${[a.kind_label !== a.name ? esc(a.kind_label) : "", a.balance_date ? "остаток на " + dayLabel(a.balance_date) : "нет остатка"].filter(Boolean).join(" · ")}</div></td>
        <td class="r">${a.balance === null ? "—" : money(a.balance, a.currency, true)}${a.holdings_base ? `<div class="muted small">бумаги ${money(a.holdings_base)}</div>` : ""}</td>
        <td class="r"><form class="fin-inline" onsubmit="Fin.setBalance(event, ${a.id})"><input type="number" step="0.01" placeholder="новый остаток"><button class="btn small">ОК</button></form></td></tr>`).join("")}</table></div>`;
    const order = ["liquid", "invest", "other", "debt"];
    const eq = d.equity;
    return `<div class="fin-actions"><button class="btn primary" onclick="Fin.edit('accounts')">Добавить счёт</button><button class="btn" onclick="Fin.edit('holdings')">Добавить бумагу</button><button class="btn" onclick="Fin.edit('valuations')">Оценить долю в компании</button></div>
      <div class="fin-grid">
        <div class="fin-card">${chart({ type: "donut", title: d.equity.length ? "Из чего состоит капитал без доли в компании" : "Из чего состоит капитал", unit: d.base, x: comp.map(c => c[0]), series: [{ name: "Капитал", data: comp.map(c => c[1]) }] })}</div>
        ${Object.keys(alloc).length ? `<div class="fin-card">${chart({ type: "donut", title: "Инвестиции по видам", unit: d.base, x: Object.keys(alloc), series: [{ name: "Инвестиции", data: Object.values(alloc) }] })}</div>` : ""}
      </div>
      <div class="fin-grid">${order.filter(g => groups[g]).map(g => groupBlock([g, groups[g]])).join("")}</div>
      ${d.holdings.length ? `<div class="fin-card"><div class="fin-card-h"><h3>Бумаги</h3><span><b>${money(d.investments.value)}</b>${d.investments.gain !== null ? ` <span class="${d.investments.gain >= 0 ? "up" : "down"}">${d.investments.gain >= 0 ? "+" : "−"}${money(Math.abs(d.investments.gain))}</span>` : ""} <button class="btn small" onclick="Fin.prices(this)">Обновить котировки</button></span></div>
        <table class="fin-table"><tr><th>Бумага</th><th>Счёт</th><th class="r">Кол-во</th><th class="r">Цена</th><th class="r">Стоимость</th><th class="r">К цене покупки</th></tr>
        ${d.holdings.filter(h => !h.archived).map(h => `<tr onclick="Fin.edit('holdings', ${h.id})"><td>${esc(h.name)} <span class="muted small">${esc(h.symbol)}</span></td><td class="muted">${esc(h.account)}</td>
          <td class="r">${nf2.format(h.quantity)}</td><td class="r">${money(h.price, h.currency, true)}<div class="muted small">${h.price_at ? dayLabel(h.price_at) : ""}</div></td>
          <td class="r">${money(h.value_base)}</td><td class="r ${h.gain_pct >= 0 ? "up" : "down"}">${pct(h.gain_pct)}</td></tr>`).join("")}</table></div>` : ""}
      ${eq.map(e => `<div class="fin-card"><div class="fin-card-h"><h3>Доля в компании «${esc(e.company)}»</h3><b>${money(e.stake_base)}</b></div>
        <p class="small">Последняя оценка ${dayLabel(e.latest.date)} ${e.latest.date.slice(0, 4)}: ${esc(d.lists.methods[e.latest.method] || "")}${e.latest.method === "arr" ? ` (${money(e.latest.arr, e.latest.currency)} × ${nf2.format(e.latest.multiple)})` : ""}, компания стоит ${money(e.latest.company_value, e.latest.currency)}.
          Ваши ${nf2.format(e.latest.share_pct)}% — это ${money(e.stake, e.latest.currency)}; со скидкой ${nf0.format(e.latest.discount_pct || 0)}% за то, что долю нельзя быстро продать, — ${money(e.stake_discounted, e.latest.currency)}.</p>
        ${e.history.length > 1 ? chart({ type: "line", title: "Оценка доли во времени", unit: d.base, x: e.history.map(h => dayLabel(h.date)), series: [{ name: "Доля", data: e.history.map(h => h.value) }] }) : ""}
        <div class="fin-actions"><button class="btn small" onclick="Fin.edit('valuations', null, {company: '${esc(e.company)}', share_pct: ${e.latest.share_pct}, method: '${e.latest.method}', multiple: ${e.latest.multiple || "null"}, discount_pct: ${e.latest.discount_pct || 0}, currency: '${e.latest.currency}'})">Новая оценка</button>
          ${e.valuations.slice().reverse().map(v => `<button class="btn small" onclick="Fin.edit('valuations', ${v.id})">${dayLabel(v.date)} ${v.date.slice(2, 4)}</button>`).join("")}</div></div>`).join("")}
      ${archived.length ? `<details class="fin-card"><summary>Закрытые счета · ${archived.length}</summary>${archived.map(a => `<div class="link" onclick="Fin.edit('accounts', ${a.id})">${esc(a.name)}</div>`).join("")}</details>` : ""}`;
  }
  async function setBalance(e, id) {
    e.preventDefault();
    const v = e.target.querySelector("input").value; if (v === "") return;
    try { await api("/api/finance/balance", { account_id: id, amount: v }); await load(); render(); toast("Остаток записан"); } catch (err) { toast(err.message); }
  }

  /* ----- payments ----- */
  const CAD = { weekly: "каждую неделю", monthly: "каждый месяц", quarterly: "раз в квартал", yearly: "раз в год", once: "один раз" };
  function payments() {
    const d = F.data, list = d.lists.payments, py = d.payments_year;
    const active = list.filter(p => !p.archived);
    const monthly = p => ({ weekly: 52 / 12, monthly: 1, quarterly: 1 / 3, yearly: 1 / 12, once: 0 })[p.cadence] * p.amount;
    return `<div class="fin-actions"><button class="btn primary" onclick="Fin.edit('payments')">Добавить платёж</button></div>
      <div class="fin-grid">
        <div class="fin-card">${chart({ type: "bar", title: "Регулярные платежи по месяцам на год вперёд", unit: d.base, x: py.map(p => monthLabel(p.month)),
          series: [{ name: "Поступления", data: py.map(p => p.income) }, { name: "Платежи", data: py.map(p => p.expense) }] })}
          <div class="muted small">Обязательные платежи в среднем ${money(d.avg.recurring_expense)} в месяц, регулярные поступления ${money(d.avg.recurring_income)}.</div></div>
        <div class="fin-card">${upcoming(14)}</div>
      </div>
      <div class="fin-card"><table class="fin-table"><tr><th>Платёж</th><th>Как часто</th><th>С</th><th>До</th><th class="r">Сумма</th><th class="r">В месяц</th></tr>
        ${active.map(p => `<tr onclick="Fin.edit('payments', ${p.id})"><td>${esc(p.name)}</td><td>${CAD[p.cadence]}</td><td>${dayLabel(p.start)}</td><td>${p.end ? dayLabel(p.end) + " " + p.end.slice(0, 4) : "—"}</td>
          <td class="r ${p.kind === "income" ? "up" : ""}">${p.kind === "income" ? "+" : "−"}${money(p.amount, p.currency, true)}</td><td class="r muted">${money(monthly(p), p.currency)}</td></tr>`).join("") || `<tr><td colspan="6" class="muted">Платежей нет</td></tr>`}</table></div>`;
  }

  /* ----- goals and the earning plan ----- */
  function goals() {
    const d = F.data, p = d.plan, g = d.goals;
    const active = g.filter(x => x.status === "active"), rest = g.filter(x => x.status !== "active");
    const gap = p.gap;
    return `<div class="fin-actions"><button class="btn primary" onclick="Fin.edit('goals')">Поставить цель</button></div>
      <div class="fin-grid">
        <div class="fin-card"><div class="fc-title">Активные цели</div>${active.map(goalRow).join("") || `<p class="muted small">Целей нет.</p>`}</div>
        <div class="fin-card fin-plan"><div class="fc-title">Сколько нужно зарабатывать</div>
          <table class="fin-table">
            <tr><td>Расходы в месяц</td><td class="r">${money(p.expense)}</td></tr>
            <tr><td>Откладывать на цели</td><td class="r">${money(p.goals)}</td></tr>
            <tr><td>Добрать подушку до ${d.cushion.target_months} мес. за год</td><td class="r">${money(p.cushion)}</td></tr>
            <tr class="sum"><td>Нужно получать на руки</td><td class="r">${money(p.need_net)}</td></tr>
            ${p.tax_pct ? `<tr><td>До налога ${nf2.format(p.tax_pct)}%</td><td class="r">${money(p.need_gross)}</td></tr>` : ""}
            <tr><td>Сейчас получаете в среднем</td><td class="r">${money(p.income)}</td></tr>
          </table>
          <p class="fin-verdict ${gap > 0 ? "bad" : "ok"}">${gap > 0 ? `Не хватает <b>${money(gap)}</b> в месяц. Либо доход выше на эту сумму, либо сроки целей дальше, либо расходы ниже.` : `Текущего дохода хватает, запас — <b>${money(-gap)}</b> в месяц.`}</p>
          <div class="muted small">Расходы — ${esc(d.avg.source)}. Налог задаётся в «Категории и настройки».</div></div>
      </div>
      ${rest.length ? `<details class="fin-card"><summary>Достигнутые и отменённые · ${rest.length}</summary>${rest.map(goalRow).join("")}</details>` : ""}`;
  }

  /* ----- settings ----- */
  function settings() {
    const d = F.data, s = d.settings, cats = d.lists.categories;
    const row = c => `<tr><td class="link" onclick="Fin.edit('categories', ${c.id})">${esc(c.name)}${c.essential ? ` <span class="badge">обязательная</span>` : ""}${c.archived ? ` <span class="badge">скрыта</span>` : ""}</td>
      <td class="r">${c.kind === "expense" ? `<form class="fin-inline" onsubmit="Fin.setBudget(event, ${c.id})"><input type="number" step="1" value="${c.budget ?? ""}" placeholder="без бюджета"><button class="btn small">ОК</button></form>` : ""}</td></tr>`;
    return `<div class="fin-grid">
      <div class="fin-card"><h3>Настройки</h3>
        <form class="fin-form" onsubmit="Fin.saveSettings(event)">
          <label>Основная валюта<input name="base" value="${esc(s.base)}" maxlength="3"></label>
          <label>Налог с дохода, %<input name="tax_pct" type="number" step="0.1" value="${s.tax_pct}"></label>
          <label>Подушка, месяцев расходов<input name="cushion_months" type="number" step="0.5" value="${s.cushion_months}"></label>
          <label>Напоминать о сверке через, дней<input name="checkin_days" type="number" value="${s.checkin_days}"></label>
          <button class="btn primary">Сохранить</button></form></div>
      <div class="fin-card"><h3>Курсы валют</h3>
        <p class="small">Курсы обновляются раз в день${d.fx_date ? `, последний раз ${dayLabel(d.fx_date)}` : ""}. Если нужной валюты нет в источнике, задайте курс сами: сколько единиц валюты дают за 1 доллар США.</p>
        <form class="fin-inline" onsubmit="Fin.setRate(event)"><input name="cur" placeholder="Валюта, например RUB" maxlength="3"><input name="rate" type="number" step="0.0001" placeholder="за 1 USD"><button class="btn small">Задать</button></form></div>
    </div>
    <div class="fin-grid">
      <div class="fin-card"><div class="fin-card-h"><h3>Категории расходов и бюджеты на месяц</h3><button class="btn small" onclick="Fin.edit('categories', null, {kind:'expense'})">Добавить</button></div>
        <table class="fin-table">${cats.filter(c => c.kind === "expense").map(row).join("")}</table>
        <div class="muted small">Сумма бюджетов: ${money(d.avg.budgets)} в месяц.</div></div>
      <div class="fin-card"><div class="fin-card-h"><h3>Категории доходов</h3><button class="btn small" onclick="Fin.edit('categories', null, {kind:'income'})">Добавить</button></div>
        <table class="fin-table">${cats.filter(c => c.kind === "income").map(row).join("")}</table></div>
    </div>`;
  }
  async function saveSettings(e) {
    e.preventDefault(); const f = e.target;
    try { await api("/api/finance/settings", { base: f.base.value, tax_pct: f.tax_pct.value, cushion_months: f.cushion_months.value, checkin_days: f.checkin_days.value }); await load(); render(); toast("Настройки сохранены"); }
    catch (err) { toast(err.message); }
  }
  async function setRate(e) {
    e.preventDefault(); const f = e.target;
    try { await api("/api/finance/rate", { currency: f.cur.value, per_usd: f.rate.value }); await load(); render(); toast("Курс задан"); } catch (err) { toast(err.message); }
  }
  async function setBudget(e, id) {
    e.preventDefault();
    try { await api("/api/finance/save", { table: "categories", id, values: { budget: e.target.querySelector("input").value } }); await load(); render(); toast("Бюджет сохранён"); }
    catch (err) { toast(err.message); }
  }

  /* ---------------- edit forms ---------------- */
  const TITLES = { accounts: ["Счёт", "Новый счёт"], categories: ["Категория", "Новая категория"], transactions: ["Операция", "Новая операция"],
                   payments: ["Регулярный платёж", "Новый регулярный платёж"], goals: ["Цель", "Новая цель"], holdings: ["Бумага", "Новая бумага"],
                   valuations: ["Оценка доли в компании", "Новая оценка доли в компании"] };
  function fields(table, v) {
    const d = F.data, L = d.lists;
    const accs = [["", "—"], ...L.accounts.filter(a => !a.archived || a.id === v.account_id).map(a => [a.id, a.name])];
    const cats = kind => [["", "—"], ...L.categories.filter(c => !c.archived && (!kind || c.kind === kind)).map(c => [c.id, c.name])];
    const cur = ["currency", "Валюта", "text", null, d.base];
    return {
      accounts: [["name", "Название", "text"], ["kind", "Вид", "select", Object.entries(L.kinds).map(([k, x]) => [k, x.label])], cur,
                 ...(v.id ? [] : [["balance", "Остаток сейчас", "number"]]), ["note", "Заметка", "text"], ["archived", "Счёт закрыт", "check"]],
      categories: [["name", "Название", "text"], ["kind", "Вид", "select", [["expense", "Расход"], ["income", "Доход"]]],
                   ["budget", "Бюджет на месяц", "number"], ["essential", "Обязательная трата", "check"], ["archived", "Скрыть", "check"]],
      transactions: [["date", "Дата", "date", null, today()], ["kind", "Вид", "select", [["expense", "Расход"], ["income", "Доход"], ["transfer", "Перевод"]]],
                     ["amount", "Сумма", "number"], cur, ["category_id", "Категория", "select", cats()], ["account_id", "Счёт", "select", accs],
                     ["to_account_id", "На счёт (для перевода)", "select", accs], ["note", "Заметка", "text"]],
      payments: [["name", "Название", "text"], ["kind", "Вид", "select", [["expense", "Платёж"], ["income", "Поступление"]]], ["amount", "Сумма", "number"], cur,
                 ["cadence", "Как часто", "select", Object.entries(CAD)], ["start", "Первый платёж", "date", null, today()], ["end", "Последний платёж (для кредита)", "date"],
                 ["category_id", "Категория", "select", cats()], ["account_id", "Со счёта", "select", accs], ["note", "Заметка", "text"], ["archived", "Больше не действует", "check"]],
      goals: [["name", "Что купить или накопить", "text"], ["amount", "Сколько стоит", "number"], cur, ["deadline", "К какому сроку", "date"],
              ["saved", "Уже отложено", "number"], ["account_id", "Или копится на счёте", "select", accs],
              ["priority", "Приоритет", "select", [[1, "Высокий"], [2, "Обычный"], [3, "Низкий"]], 2],
              ["status", "Состояние", "select", [["active", "В работе"], ["done", "Достигнута"], ["dropped", "Отменена"]], "active"], ["note", "Заметка", "text"]],
      holdings: [["account_id", "Брокерский счёт", "select", accs], ["name", "Название", "text"], ["symbol", "Тикер (как на Yahoo Finance: AAPL, VWCE.DE, BTC-USD)", "text"],
                 ["kind", "Вид", "select", Object.entries(L.holding_kinds)], ["quantity", "Количество", "number"], ["price", "Цена за штуку", "number"], ["currency", "Валюта цены", "text", null, "USD"],
                 ["cost", "Сколько заплачено всего", "number"], ["auto", "Подтягивать котировку автоматически", "check", null, 1], ["archived", "Продана", "check"]],
      valuations: [["company", "Компания", "text"], ["date", "Дата оценки", "date", null, today()], ["share_pct", "Ваша доля, %", "number"],
                   ["method", "Как оцениваем", "select", Object.entries(L.methods), "arr"], ["arr", "Выручка за год (ARR)", "number"], ["multiple", "Мультипликатор к выручке", "number"],
                   ["company_value", "Оценка всей компании (для раунда или своей оценки)", "number"], ["discount_pct", "Скидка за неликвидность, %", "number", null, 30],
                   ["currency", "Валюта", "text", null, "USD"], ["note", "Заметка", "text"]],
    }[table];
  }
  const HELP = {
    valuations: "Акции частной компании нельзя продать на бирже, поэтому их стоимость — оценка. Обычно берут выручку за год и умножают на мультипликатор похожих компаний (для инфраструктурного софта с ростом это примерно 3–10), либо оценку последнего раунда инвестиций. Скидка за неликвидность (обычно 20–40%) учитывает, что долю нельзя быстро продать. Claude из строки вверху может подобрать мультипликатор по свежим сделкам.",
    goals: "Если деньги на цель копятся на отдельном счёте, выберите его: накопленное будет браться из остатка счёта.",
    holdings: "Цена с тикером обновляется сама раз в сверку или по кнопке. Без тикера цену вписывают при сверке.",
  };
  async function edit(table, id, preset) {
    let v = { ...(preset || {}) };
    if (id) {
      const src = { accounts: F.data.lists.accounts, categories: F.data.lists.categories, payments: F.data.lists.payments, goals: F.data.goals,
                    holdings: F.data.holdings, transactions: F.tx || [], valuations: F.data.equity.flatMap(e => e.valuations) }[table];
      v = { ...(src.find(x => x.id === id) || {}) };
    }
    F.form = { table, id };
    const input = ([k, label, type, opts, def]) => {
      const val = v[k] ?? (id ? "" : def ?? "");
      if (type === "select") return `<label>${label}<select name="${k}">${opts.map(([o, l]) => `<option value="${o}" ${String(o) === String(val) ? "selected" : ""}>${esc(l)}</option>`).join("")}</select></label>`;
      if (type === "check") return `<label class="fin-check"><input type="checkbox" name="${k}" ${+val ? "checked" : ""}> ${label}</label>`;
      return `<label>${label}<input name="${k}" type="${type}" ${type === "number" ? 'step="any"' : ""} value="${esc(val)}"></label>`;
    };
    let box = $("#finModal");
    if (!box) { box = document.createElement("div"); box.id = "finModal"; box.className = "modal"; box.innerHTML = `<div class="modal-box" id="finModalBox"></div>`; document.body.append(box); box.addEventListener("click", e => { if (e.target === box) close(); }); }
    $("#finModalBox").innerHTML = `<button class="close-x" onclick="Fin.close()">×</button><h2>${TITLES[table][id ? 0 : 1]}</h2>
      ${HELP[table] ? `<p class="small muted">${HELP[table]}</p>` : ""}
      <form class="fin-form" onsubmit="Fin.submit(event)">${fields(table, v).map(input).join("")}
        <div class="fin-actions">${id ? `<button type="button" class="btn danger" onclick="Fin.remove()">Удалить</button>` : ""}<span style="flex:1"></span><button type="button" class="btn" onclick="Fin.close()">Отмена</button><button class="btn primary">Сохранить</button></div></form>`;
    box.classList.add("on");
    setTimeout(() => $("#finModalBox input:not([type=checkbox]), #finModalBox select")?.focus(), 30);
  }
  function close() { $("#finModal")?.classList.remove("on"); F.form = null; }
  async function submit(e) {
    e.preventDefault();
    const f = e.target, values = {};
    for (const el of f.elements) { if (!el.name) continue; values[el.name] = el.type === "checkbox" ? (el.checked ? 1 : 0) : el.value; }
    const { table, id } = F.form;
    const balance = values.balance; delete values.balance;
    try {
      const r = await api("/api/finance/save", { table, id, values });
      if (table === "accounts" && balance !== undefined && balance !== "") await api("/api/finance/balance", { account_id: r.id, amount: balance });
      close(); await load(); if (F.view === "tx" || table === "transactions") await loadTx(); render(); toast("Сохранено");
    } catch (err) { toast(err.message); }
  }
  async function remove() {
    const { table, id } = F.form;
    if (!$("#finModalBox .btn.danger").dataset.sure) { const b = $("#finModalBox .btn.danger"); b.dataset.sure = 1; b.textContent = "Точно удалить?"; return; }
    try { await api("/api/finance/delete", { table, id }); close(); await load(); if (F.tx) await loadTx(); render(); toast("Удалено"); } catch (err) { toast(err.message); }
  }

  document.addEventListener("mousemove", e => { if (S.page === "finance") tooltip(e); });
  document.addEventListener("keydown", e => { if (e.key === "Escape" && F.form) close(); });
  const after = () => setTimeout(bindQuick, 0);

  return {
    render: () => { render(); after(); }, load, active: () => S.page === "finance",
    go: v => { go(v); after(); }, ask, suggest: b => { $("#finQ").value = b.textContent; $("#finQ").focus(); },
    toggleAsks: () => { F.showAllAsks = !F.showAllAsks; render(); },
    removeAsk: async id => { await api("/api/finance/ask_remove", { id }); await loadAsks(); render(); },
    month: async m => { F.txMonth = m; await loadTx(); render(); after(); },
    quickAdd: async e => { await quickAdd(e); after(); }, saveCheckin, prices, setBalance, saveSettings, setRate, setBudget,
    edit, close, submit, remove, refresh, due: () => F.data?.checkin.due,
  };
})();
