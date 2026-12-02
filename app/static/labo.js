// ===== Desk V2 — Labo de la V1, recopié tel quel (demande de Baptiste 29/11 : « exactement comme avant ») =====
// Ce fichier est GÉNÉRÉ par scratchpad/labo/faire_js.py : raccords V2 ci-dessous, puis static/js/labo.js de la V1
// mot pour mot, puis renderMMCompare (stats.js V1) et ddCardHTML (core.js V1), puis la fin (raccords V2).
(() => {
const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
const lireTake = () => { try { return localStorage.getItem("deskTake") || ""; } catch (e) { return ""; } };
const STATE = { account: "Tous", take: lireTake() };
// api de la page V2 (profil ajouté) + filtre « Je l'aurais pris ? » de la V1 (en-tête X-Desk-Take)
const api = (url, opts) => {
  opts = opts || {};
  if (STATE.take) opts.headers = Object.assign({}, opts.headers, { "X-Desk-Take": STATE.take });
  return window.api(url, opts);
};
const post = (url, body) => api(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body || {}) });
const icons = () => { if (window.lucide) try { lucide.createIcons(); } catch (e) {} };
const fE = (v) => (v >= 0 ? "+" : "−") + "€" + Math.abs(Math.round(v)).toLocaleString("fr-FR");
const fR = (v) => (v >= 0 ? "+" : "−") + Math.abs(v).toFixed(1) + "R";
const cls = (v) => (v >= 0 ? "up" : "down");
function toast(msg) {
  let t = document.getElementById("labo-toast");
  if (!t) { t = document.createElement("div"); t.id = "labo-toast"; document.body.append(t); }
  t.textContent = msg; t.classList.add("on"); clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("on"), 2600);
}
// sélecteur « Backtests, je l'aurais pris » de la V1 (.take-slot)
const TAKE_OPTS = [["", "Tous"], ["yes", "Charts propres"], ["no", "Setup seul"]];
function takeSegHTML() {
  return `<span class="take-lbl" title="Backtests seulement : tri visuel du chart (taille de l'OB, mouvement…), pas l'heure ni les news">Backtests, je l'aurais pris&nbsp;:</span>
    <div class="ui-seg take-seg">${TAKE_OPTS.map(([v, l]) => `<div data-take="${v}" class="${STATE.take === v ? "on" : ""}">${l}</div>`).join("")}</div>`;
}
document.addEventListener("click", e => {
  const b = e.target.closest("#view-labo .take-seg [data-take]");
  if (!b || b.dataset.take === STATE.take) return;
  STATE.take = b.dataset.take;
  try { STATE.take ? localStorage.setItem("deskTake", STATE.take) : localStorage.removeItem("deskTake"); } catch (er) {}
  $$("#view-labo .take-slot").forEach(s => { s.innerHTML = takeSegHTML(); });
  loadLabo();
});

// ======================= static/js/labo.js de la V1 (mot pour mot) =======================
// ===== Desk Trading — Labo : backtests & optimisations =====
// Un onglet = UNE analyse (11 onglets), tous nourris par le même moteur de replay M1.
// Un SEUL bouton « Tout recalculer », en haut : il enchaîne toutes les passes (LABO_PASSES).

// Silo analysé par le Labo : 'real' (tes trades journalisés) ou 'backtest'. Seul le Labo bascule —
// Stats/Plan/Journal/Dashboard restent sur le réel.
let LABO_SRC = "real";

// query string commune à tous les appels Labo (compte courant + silo)
function laboQS(extra) {
  return "?account=" + encodeURIComponent(STATE.account) + "&source=" + LABO_SRC + (extra || "");
}

function laboTab(name) {
  $$("#laboTabs [data-lb]").forEach(t => t.classList.toggle("on", t.dataset.lb === name));
  $$("#view-labo .labo-pane").forEach(p => { p.hidden = p.dataset.laboPane !== name; });
}

// Rentabilité selon le seuil ATR de coupe des news (rejoue les trades, R par seuil).
async function loadNewsSweep() {
  const el = $("#newsSweep"); if (!el) return;
  const revSel = $("#newsSweepRev");
  if (revSel && !revSel._bound) { revSel._bound = 1; revSel.addEventListener("change", loadNewsSweep); }
  const rev = revSel ? +revSel.value : 0;
  el.innerHTML = '<div class="labo-empty">Calcul en cours…</div>';
  let d; try { d = await api("/api/labo/news-sweep" + laboQS("&rev=" + rev)); } catch (e) { el.innerHTML = '<div class="labo-empty">Erreur de calcul.</div>'; return; }
  if (!d || !d.thresholds) { el.innerHTML = '<div class="labo-empty">Pas de données.</div>'; return; }
  const meta = $("#newsSweepMeta"); if (meta) meta.textContent = `— ${d.n_trades} trades rejoués, dont ${d.n_news_trades} avec une news pendant le trade`;
  const T = d.thresholds;
  const th = '<tr><th style="text-align:left">Mode</th>' + T.map(t => `<th style="text-align:right">≥${t.toFixed(1)}</th>`).join('') + '</tr>';
  const body = Object.entries(d.modes).map(([m, arr]) => {
    const peak = Math.max(...arr);
    const cells = arr.map(v => {
      const hot = v === peak;
      const col = v > 0 ? 'var(--profit)' : v < 0 ? 'var(--loss)' : 'var(--text-2)';
      const bg = hot ? 'background:var(--accent-soft);border-radius:6px' : '';
      return `<td style="text-align:right;padding:7px 10px;color:${col};font-weight:${hot ? 700 : 500};${bg}">${v > 0 ? '+' : ''}${v}R${hot ? ' 👑' : ''}</td>`;
    }).join('');
    return `<tr><td style="padding:7px 10px;font-weight:600">${m}</td>${cells}</tr>`;
  }).join('');
  el.innerHTML = `<div style="overflow-x:auto"><table style="width:100%;border-collapse:collapse;font-size:13px;font-variant-numeric:tabular-nums">
    <thead style="color:var(--text-2);font-size:11px">${th}</thead><tbody>${body}</tbody></table></div>
    <div class="lab-note" style="margin-top:12px">Chaque colonne = un <b>seuil ATR de coupe</b> : on ne ferme 10 min avant la news que si elle bouge ≥ ce seuil (sinon on tient). La case 👑 = le seuil le plus rentable pour ce mode. <b>Seuil 0</b> = couper sur toute news forte (comportement actuel de l'app). ⚠️ <b>${d.n_news_trades} trades avec news</b> → indicatif, ça se fiabilisera avec le volume du silo backtest.</div>`;
}

const _lxR = v => (v == null ? "—" : (v > 0 ? "+" : "") + v + "R");
const _lxCls = v => (v == null ? "" : v > 0 ? "up" : v < 0 ? "down" : "");

// ---------- rendu commun des tableaux d'analyse (même langage visuel que l'onglet Statistiques) ----------
// Toutes les cartes de contexte partagent la même grille : libellé + barre de proportion du R,
// trades/skippés, win rate + barre, R total en pastille colorée, moyenne, max DD.
// La ligne au meilleur R total porte la couronne et le fond accent.

function labKpis(all) {
  return `<div class="lab-kpis">
    <div class="lab-kpi"><div class="l">Tout prendre</div><div class="v ${_lxCls(all.r)}">${_lxR(all.r)}</div></div>
    <div class="lab-kpi"><div class="l">Win rate</div><div class="v">${all.wr}%</div></div>
    <div class="lab-kpi"><div class="l">Max drawdown</div><div class="v">${all.dd}R</div></div>
    <div class="lab-kpi"><div class="l">Trades</div><div class="v">${all.n}</div></div>
  </div>`;
}

function labTable(rows, firstCol) {
  const filled = rows.filter(r => r.n);
  const best = filled.length > 1 ? Math.max(...filled.map(r => r.r)) : null;
  const maxAbs = Math.max(0.1, ...rows.map(r => Math.abs(r.r || 0)));
  const wrCol = w => (w >= 60 ? "var(--profit)" : w < 50 ? "var(--loss)" : "var(--accent)");
  const head = `<div class="lab-head"><span>${firstCol || "Contexte"}</span><span>Trades</span>
    <span>Win rate</span><span>R total</span><span>Moy.</span><span>Max DD</span></div>`;
  return head + rows.map(g => {
    const crown = g.n && best !== null && g.r === best;
    const w = Math.round(100 * Math.abs(g.r || 0) / maxAbs);
    return `<div class="lab-row ${crown ? "best" : ""} ${g.n ? "" : "empty"}">
      <span class="lab-lbl">
        <span class="t">${crown ? '<i data-lucide="crown"></i>' : ""}${g.label}${g.range ? ` <span class="lab-sub">${g.range}</span>` : ""}</span>
        <span class="st-bar"><b style="width:${g.n ? w : 0}%;background:${(g.r || 0) >= 0 ? "var(--profit)" : "var(--loss)"}"></b></span>
      </span>
      <span class="lab-cell lab-n"><b>${g.n}</b><span class="s" title="${g.skipped} skippés — trades hors de cette catégorie">/${g.skipped}</span></span>
      <span class="lab-cell lab-wr">${g.n ? `<b>${g.wr}%</b><span class="st-bar"><b style="width:${g.wr}%;background:${wrCol(g.wr)}"></b></span>` : "—"}</span>
      <span class="lab-cell">${g.n ? `<span class="rpill ${g.r >= 0 ? "pos" : "neg"}">${_lxR(g.r)}</span>` : "—"}</span>
      <span class="lab-cell ${_lxCls(g.avg)}">${g.n ? _lxR(g.avg) : "—"}</span>
      <span class="lab-cell lab-dd">${g.n ? g.dd + "R" : "—"}</span>
    </div>`;
  }).join("");
}

// Tableau à colonnes libres, même habillage (en-tête, lignes, hover, pastilles).
// cols = [{l: "Paire", w: "1.4fr"}, …] ; rows = [[html, html, …]] ; best = index de ligne à mettre en avant.
function labGrid(cols, rows, best) {
  const g = `style="grid-template-columns:${cols.map(c => c.w).join(" ")}"`;
  return `<div class="lab-head" ${g}>${cols.map(c => `<span>${c.l}</span>`).join("")}</div>`
    + rows.map((cells, i) => `<div class="lab-row ${i === best ? "best" : ""}" ${g}>
        ${cells.map((h, j) => j === 0 ? `<span class="lab-lbl"><span class="t">${h}</span></span>`
                                      : `<span class="lab-cell">${h}</span>`).join("")}
      </div>`).join("");
}

// pastille R prête à l'emploi
const _pill = v => (v == null ? "—" : `<span class="rpill ${v >= 0 ? "pos" : "neg"}">${_lxR(v)}</span>`);

function labAxisCard(title, rows, opts) {
  opts = opts || {};
  return `<div class="card" style="margin-bottom:12px">
    <div class="card-h"><i data-lucide="${opts.icon || "crosshair"}" style="color:var(--accent)"></i>${title}
      ${opts.badge ? `<span class="labo-soon" style="background:${opts.badgeBg || "var(--surface-2)"}">${opts.badge}</span>` : ""}
    </div>
    ${labTable(rows, opts.first)}
    ${opts.note ? `<div class="lab-note">${opts.note}</div>` : ""}
  </div>`;
}

// ---------- Diagnostic : MAE / MFE ----------

function renderLaboExc(d) {
  const el = $("#laboExc");
  $("#laboExcMeta").textContent = d.n ? `— ${d.n}/${d.total_closed} trades calculés` : "";
  if (!d.n) {
    el.innerHTML = `<div class="card labo-empty">Aucun MAE/MFE calculé pour l'instant.<br>Clique <b>« Tout recalculer »</b> en haut de la page.</div>`;
    return;
  }
  const tiles = [
    ["Chaleur moyenne (MAE)", _lxR(d.avg_mae), _lxCls(d.avg_mae)],
    ["Pic moyen (MFE)", _lxR(d.avg_mfe), _lxCls(d.avg_mfe)],
    ["Capté moyen", d.avg_capte != null ? d.avg_capte + " %" : "—", ""],
    ["Délai moyen avant +1R", d.avg_delay != null ? d.avg_delay + " min" : "—", ""],
    ["Ré-excursion moyenne", d.avg_reexc != null ? _lxR(d.avg_reexc) : "—", ""],
  ].map(([l, v, c]) => `<div class="tile"><div class="l">${l}</div><div class="v num ${c}">${v}</div></div>`).join("");

  const cols = [{l: "Paire", w: "1.4fr"}, {l: "Réalisé", w: "80px"}, {l: "MAE", w: "70px"},
                {l: "MFE", w: "70px"}, {l: "Capté", w: "62px"}, {l: "Délai +1R", w: "70px"}];
  const rows = labGrid(cols, (d.items || []).map(i => [
    `<b>${i.symbol}</b>`, _pill(i.result_r),
    `<span class="down">${_lxR(i.mae_r)}</span>`, `<span class="up">${_lxR(i.mfe_r)}</span>`,
    i.capte != null ? i.capte + "%" : "—",
    i.work_delay_min != null ? i.work_delay_min + " min" : "—",
  ]));

  const bar = (pct, col) => `<span class="st-bar" style="display:inline-block;width:120px;vertical-align:middle"><b style="width:${pct}%;background:${col}"></b></span>`;
  const mfeRows = (d.mfe_dist || []).map(x =>
    `<div class="lab-row" style="grid-template-columns:1fr 60px 150px"><span class="lab-lbl"><span class="t">${x.label}</span></span><span class="lab-cell"><b>${x.n}</b></span><span class="lab-cell">${x.pct}% ${bar(x.pct, "var(--profit)")}</span></div>`).join("");
  const maeRows = (d.mae_dist || []).map(x =>
    `<div class="lab-row" style="grid-template-columns:1fr 60px 150px"><span class="lab-lbl"><span class="t">${x.label}</span></span><span class="lab-cell"><b>${x.n}</b></span><span class="lab-cell">${x.pct}% ${bar(x.pct, "var(--loss)")}</span></div>`).join("");
  el.innerHTML = `
    <div class="tiles st-tiles">${tiles}</div>
    <div class="card" style="margin-top:14px">
      <div class="card-h"><i data-lucide="target" style="color:var(--accent)"></i>Distribution du MFE — jusqu'où ça va (placement du TP)</div>
      <div class="lab-head" style="grid-template-columns:1fr 60px 150px"><span>Pic atteint</span><span>Trades</span><span>% des trades</span></div>
      ${mfeRows}
      <div class="lab-note">Part des trades qui atteignent au moins ce R favorable avant la coupe. Si peu de trades dépassent 2R, viser un TP à 3R laisse de l'argent sur la table.</div>
    </div>
    <div class="card" style="margin-top:14px">
      <div class="card-h"><i data-lucide="shield-alert" style="color:var(--accent)"></i>Distribution du MAE des GAGNANTS — à quel point ça frôle le stop</div>
      <div class="lab-head" style="grid-template-columns:1fr 60px 150px"><span>Chaleur subie</span><span>Trades</span><span>% des gagnants</span></div>
      ${maeRows}
      <div class="lab-note">Sur les trades gagnants : jusqu'où le prix est descendu avant de repartir. Si tes gagnants ne vont quasi jamais sous −0,5R, un stop plus serré économise du risque sans les tuer.</div>
    </div>
    <div class="card" style="margin-top:14px">
      <div class="card-h"><i data-lucide="crosshair" style="color:var(--accent)"></i>Chaleur avant que ça parte — gagnants vs perdants</div>
      <div class="lx-split">
        <div class="lx-box up"><div class="l">MAE médian des gagnants</div><div class="v num up">${_lxR(d.mae_winners)}</div></div>
        <div class="lx-box down"><div class="l">MAE médian des perdants</div><div class="v num down">${_lxR(d.mae_losers)}</div></div>
      </div>
      <div class="labo-desc" style="margin-top:10px">Si tes gagnants ne descendent quasi jamais sous une certaine chaleur, tu peux resserrer tes stops.</div>
    </div>
    <div class="card" style="margin-top:14px">
      <div class="card-h"><i data-lucide="table" style="color:var(--accent)"></i>Par trade (pic MFE décroissant)</div>
      ${rows}
      <div class="lab-note"><b>MAE</b> = pire chaleur subie · <b>MFE</b> = meilleur pic atteint · <b>Capté</b> = part du pic que tu as réellement prise · <b>Délai +1R</b> = temps avant que ça travaille.</div>
    </div>`;
  icons();
}

async function loadLaboExc() {
  const v = ($("#laboExcVariant") && $("#laboExcVariant").value) || "on";
  let d;
  try { d = await api("/api/labo/excursion" + laboQS("&variant=" + v)); }
  catch (e) { return; }
  renderLaboExc(d);
}

// ---------- Entrées : comparateur d'entrées (englobante mèche/corps + FVG dans la zone) ----------
function renderLaboEnt(d) {
  const el = $("#laboEnt");
  const modeLbl = ((d.modes || []).find(m => m.key === d.mode) || {}).label || d.mode;
  const meta = $("#laboEntMeta");
  if (meta) meta.textContent = d.baseline_n
    ? `— ton entrée réelle (${modeLbl}) : ${_lxR(d.baseline_r)} · DD ${d.baseline_dd}R sur ${d.baseline_n} trades évaluables` : "";
  if (!d.variants || !d.variants.length) {
    el.innerHTML = `<div class="card labo-empty">Aucun comparatif calculé.<br>Clique <b>« Tout recalculer »</b> en haut de la page.<br><span class="labo-meta">(seuls les trades où un déclencheur s'est formé dans la zone comptent)</span></div>`;
    return;
  }
  const cols = [{l: "Déclencheur", w: "1.9fr"}, {l: "R total", w: "80px"}, {l: "Moy.", w: "58px"},
                {l: "Win rate", w: "62px"}, {l: "Trades", w: "72px"}, {l: "% décl.", w: "60px"},
                {l: "vs réel", w: "66px"}, {l: "Max DD", w: "56px"}];
  const b = d.baseline || {};
  // ligne = [libellé, R total, moyenne, WR, n/skippés, % déclenchés, vs réel, max DD]
  const line = (lbl, x, vs) => [lbl, _pill(x.r), _lxR(x.avg), x.wr + "%",
    `<b>${x.n}</b><span class="s" title="${x.skipped} trades sans ce déclencheur">/${x.skipped}</span>`,
    (x.pct != null ? x.pct + "%" : "—"), vs, x.dd + "R"];
  const g = `style="grid-template-columns:${cols.map(c => c.w).join(" ")}"`;
  const cell = (h, j) => j === 0 ? `<span class="lab-lbl"><span class="t">${h}</span></span>`
                                 : `<span class="lab-cell ${j === 4 ? "lab-n" : ""}">${h}</span>`;
  const head = `<div class="lab-head" ${g}>${cols.map(c => `<span>${c.l}</span>`).join("")}</div>`;
  const mineRow = b.n ? `<div class="lab-row mine" ${g}>${
    line(`<i data-lucide="map-pin"></i>${b.label} · ${modeLbl}`, b, "réf.").map(cell).join("")}</div>` : "";
  const rows = d.variants.map((v, idx) => `<div class="lab-row ${idx === 0 ? "best" : ""}" ${g}>${
    line((idx === 0 ? '<i data-lucide="crown"></i>' : "") + `${v.label} · SL ${v.sl === "A" ? "origine" : "sous creux"}`,
         v, `<span class="${_lxCls(v.vs_base)}">${(v.vs_base > 0 ? "+" : "") + v.vs_base}R</span>`).map(cell).join("")}</div>`).join("");
  el.innerHTML = `<div class="card">
      <div class="card-h"><i data-lucide="git-compare-arrows" style="color:var(--accent)"></i>Par déclencheur × UT × SL — vs ton entrée réelle</div>
      ${head}${mineRow}${rows}
      <div class="labo-desc" style="margin-top:10px">1ʳᵉ ligne 📍 = <b>ton entrée réelle avec ton management</b> (base de comparaison, même mode) · « <b>% décl.</b> » = part des trades évaluables où ce déclencheur s'est formé dans la zone (⚠️ un n plus faible = moins de trades, à lire avec le %) · « <b>vs réel</b> » = écart de R du déclencheur sur les mêmes trades · « <b>Max DD</b> » = pire creux d'équité. Couronne = meilleur R total.</div>
    </div>`;
  icons();
}

async function loadLaboEnt() {
  const sel = $("#laboEntMode");
  const mode = (sel && sel.value) || "2RR_ON";
  let d;
  try { d = await api("/api/labo/entries" + laboQS("&mode=" + mode)); }
  catch (e) { return; }
  // peuple le sélecteur une seule fois (défaut = 2R ON)
  if (sel && !sel.options.length && d.modes) {
    sel.innerHTML = d.modes.map(m => `<option value="${m.key}" ${m.key === d.mode ? "selected" : ""}>${m.label}</option>`).join("");
  }
  renderLaboEnt(d);
}

// ---------- Entrées : exécution limite vs stop ----------
function renderLaboExec(d) {
  const el = $("#laboExec");
  const modeSel = $("#laboExecMode");
  if (modeSel && !modeSel.options.length && d.modes) {
    modeSel.innerHTML = d.modes.map(m => `<option value="${m.key}" ${m.key === d.mode ? "selected" : ""}>${m.label}</option>`).join("");
  }
  const lim = d.limite || {};
  $("#laboExecMeta").textContent = (d.dwell_avg != null)
    ? `— le prix reste en moyenne ${d.dwell_avg} min dans ta zone · ${d.wickgo_pct}% des trades ressortent par le haut (mèche-and-go) sur ${d.n_dwell} trades`
    : "";
  if (!lim.n) {
    el.innerHTML = `<div class="card labo-empty">Aucune exécution calculée.<br>Clique <b>« Tout recalculer »</b> en haut de la page.</div>`;
    return;
  }
  const cols = [{l: "Style d'entrée", w: "1.6fr"}, {l: "R total", w: "74px"}, {l: "R moy", w: "58px"},
                {l: "Win rate", w: "60px"}, {l: "Trades", w: "66px"}, {l: "Attente", w: "60px"},
                {l: "Δ moy vs limite", w: "82px"}, {l: "Max DD", w: "54px"}];
  const g = `style="grid-template-columns:${cols.map(c => c.w).join(" ")}"`;
  const cell = (h, j) => j === 0 ? `<span class="lab-lbl"><span class="t">${h}</span></span>`
                                 : `<span class="lab-cell ${j === 4 ? "lab-n" : ""}">${h}</span>`;
  const head = `<div class="lab-head" ${g}>${cols.map(c => `<span>${c.l}</span>`).join("")}</div>`;
  const limRow = `<div class="lab-row mine" ${g}>${[
    `<i data-lucide="map-pin"></i>${lim.label}`, _pill(lim.r), _lxR(lim.avg), lim.wr + "%",
    `<b>${lim.n}</b>`, "0 min", "réf.", lim.dd + "R"].map(cell).join("")}</div>`;
  const allRows = (d.stops || []).concat(d.engs || []);
  const best = Math.max(lim.avg, ...allRows.filter(s => s.n).map(s => s.avg));   // filtre = qualité (R MOYEN)
  const rowHtml = (s, tip) => `<div class="lab-row ${s.n && s.avg === best ? "best" : ""} ${s.n ? "" : "empty"}" ${g}>${[
    (s.n && s.avg === best ? '<i data-lucide="crown"></i>' : "") + s.label + (s.atclose ? ` <span class="lab-sub">(${s.atclose} à la clôture)</span>` : ""),
    s.n ? _pill(s.r) : "—",
    s.n ? _lxR(s.avg) : "—",
    s.n ? s.wr + "%" : "—",
    `<b>${s.n}</b><span class="s" title="${s.skipped} non pris — ${tip}">/${s.skipped}</span>`,
    s.wait != null ? s.wait + " min" : "—",
    s.n ? `<span class="${_lxCls(s.vs_limit)}">${(s.vs_limit > 0 ? "+" : "") + s.vs_limit}R</span>` : "—",
    s.n ? s.dd + "R" : "—"].map(cell).join("")}</div>`;
  const stopRows = (d.stops || []).map(s => rowHtml(s, "trades sans clôture de confirmation sur ce TF")).join("");
  const engRows = (d.engs || []).map(s => rowHtml(s, "trades sans englobante dans la zone sur ce TF")).join("");
  const subhead = lbl => `<div class="lab-row" style="grid-column:1/-1;background:var(--surface-2);font-weight:700;font-size:11px;color:var(--text-2);padding:6px 10px">${lbl}</div>`;
  el.innerHTML = `<div class="card">
      <div class="card-h"><i data-lucide="log-in" style="color:var(--accent)"></i>Exécution : limite immédiate vs confirmation</div>
      ${head}${limRow}
      ${subhead("Confirmation par clôture dans la zone")}${stopRows}
      ${subhead("Confirmation par englobante dans la zone")}${engRows}
      <div class="lab-note">Le R de chaque trade = <b>ton management</b> (rollover-aware). La confirmation ne change PAS le prix d'entrée → même R : c'est un <b>FILTRE</b>. La question = est-ce que les trades confirmés sont <b>meilleurs en moyenne</b> (tu évites les « direct au SL ») ? <b>Δ moy vs limite</b> = écart de R moyen vs tout prendre (>0 = le filtre améliore) · <b>Trades /skippés</b> = pris / écartés · 👑 = meilleure moyenne. ⚠️ Le R total baisse forcément (moins de trades) — c'est la <b>moyenne</b> qui compte ici.</div>
    </div>`;
  icons();
}

async function loadLaboExec() {
  const mode = ($("#laboExecMode") && $("#laboExecMode").value) || "2RR_ON";
  let d;
  try { d = await api("/api/labo/execution" + laboQS("&mode=" + mode)); }
  catch (e) { return; }
  renderLaboExec(d);
}

// ---------- Sorties/Gestion : BE optimizer ----------
function renderLaboBe(d) {
  const el = $("#laboBe");
  if (!d.n) {
    el.innerHTML = `<div class="card labo-empty">Aucun BE calculé.<br>Clique <b>« Tout recalculer »</b> en haut de la page.</div>`;
    return;
  }
  const best = d.rows.findIndex(r => r.r === Math.max(...d.rows.map(x => x.r)));
  const cols = [{l: "Règle", w: "1.8fr"}, {l: "R total", w: "80px"}, {l: "Win rate", w: "64px"},
                {l: "vs sans BE", w: "72px"}, {l: "Sauvés", w: "58px"}, {l: "Rendus", w: "58px"}];
  const rows = d.rows.map((r, i) => [
    (i === best ? '<i data-lucide="crown"></i>' : "") + r.label,
    _pill(r.r), r.wr + "%",
    r.label === "Sans BE" ? "réf." : `<span class="${_lxCls(r.delta)}">${(r.delta > 0 ? "+" : "") + r.delta}R</span>`,
    `<span class="up">${r.saved || "—"}</span>`, `<span class="down">${r.gaveup || "—"}</span>`,
  ]);
  el.innerHTML = `<div class="card">${labGrid(cols, rows, best)}
      <div class="lab-note"><b>Sauvés</b> = perdants transformés en scratch · <b>Rendus</b> = gagnants réduits par le BE. La base « Sans BE » = ta sortie réelle. 👑 = meilleur R total.</div>
    </div>`;
  icons();
}

async function loadLaboBe() {
  let d;
  try { d = await api("/api/labo/be" + laboQS()); }
  catch (e) { return; }
  renderLaboBe(d);
}

// ---------- Sorties/Gestion : trailing optimizer ----------
function renderLaboTrail(d) {
  const el = $("#laboTrail");
  if (!d.n) {
    el.innerHTML = `<div class="card labo-empty">Aucun trailing calculé.<br>Clique <b>« Tout recalculer »</b> en haut de la page.</div>`;
    return;
  }
  const best = d.rows.findIndex(r => r.r === Math.max(...d.rows.map(x => x.r)));
  const cols = [{l: "Méthode", w: "1.8fr"}, {l: "R total", w: "80px"}, {l: "Win rate", w: "64px"},
                {l: "vs sans trail.", w: "78px"}, {l: "Améliorés", w: "64px"}, {l: "Réduits", w: "58px"}];
  const rows = d.rows.map((r, i) => [
    (i === best ? '<i data-lucide="crown"></i>' : "") + r.label,
    _pill(r.r), r.wr + "%",
    r.label === "Sans trailing" ? "réf." : `<span class="${_lxCls(r.delta)}">${(r.delta > 0 ? "+" : "") + r.delta}R</span>`,
    `<span class="up">${r.up || "—"}</span>`, `<span class="down">${r.down || "—"}</span>`,
  ]);
  el.innerHTML = `<div class="card">${labGrid(cols, rows, best)}
      <div class="lab-note"><b>Améliorés</b> = trades où le trailing a fait mieux que ta sortie réelle · <b>Réduits</b> = moins bien. 👑 = meilleur R total.</div>
    </div>`;
  icons();
}

async function loadLaboTrail() {
  let d;
  try { d = await api("/api/labo/trailing" + laboQS()); }
  catch (e) { return; }
  renderLaboTrail(d);
}

// ---------- Sorties/Gestion : sorties échelonnées (partial take-profits) ----------
function renderLaboPartial(d) {
  const el = $("#laboPartial");
  $("#laboPartialMeta").textContent = d.n ? `— sur ${d.n} trades` : "";
  if (!d.n) {
    el.innerHTML = `<div class="card labo-empty">Aucune sortie échelonnée calculée.<br>Clique <b>« Tout recalculer »</b> en haut de la page.</div>`;
    return;
  }
  const best = d.rows.findIndex(r => r.r === Math.max(...d.rows.map(x => x.r)));
  const cols = [{l: "Schéma de sortie", w: "2fr"}, {l: "R total", w: "80px"},
                {l: "Win rate", w: "64px"}, {l: "vs tout au TP", w: "84px"}];
  const rows = d.rows.map((r, i) => [
    (i === best ? '<i data-lucide="crown"></i>' : "") + r.label,
    _pill(r.r), r.wr + "%",
    r.key === "full" ? "réf." : `<span class="${_lxCls(r.delta)}">${(r.delta > 0 ? "+" : "") + r.delta}R</span>`,
  ]);
  el.innerHTML = `<div class="card">${labGrid(cols, rows, best)}
      <div class="lab-note">Chaque schéma banque des tranches à 1R / 2R / ton TP, avec passage à <b>break-even après la 1re prise</b> ; le reste tenu jusqu'au TP (mêmes coupes news/21h/mer/ven). 👑 = meilleur R total. Un <b>win rate plus haut</b> avec un R proche = courbe plus lisse (tu verrouilles plus souvent).</div>
    </div>`;
  icons();
}

async function loadLaboPartial() {
  let d;
  try { d = await api("/api/labo/partials" + laboQS()); }
  catch (e) { return; }
  renderLaboPartial(d);
}

// ---------- TP au chiffre rond ----------
function renderLaboRoundtp(d) {
  const el = $("#laboRoundtp");
  $("#laboRoundtpMeta").textContent = d.n ? `— sur ${d.n} trades` : "";
  if (!d.n || !d.rows.length) {
    el.innerHTML = `<div class="card labo-empty">Aucun calcul.<br>Clique <b>« Tout recalculer »</b> en haut de la page.</div>`;
    return;
  }
  const best = d.rows.findIndex(r => r.r === Math.max(...d.rows.map(x => x.r)));
  const cols = [{l: "Cible TP", w: "1.6fr"}, {l: "R total", w: "80px"}, {l: "Win rate", w: "64px"},
                {l: "R moyen", w: "72px"}, {l: "Distance moy.", w: "92px"}, {l: "vs ton TP", w: "80px"}];
  const rows = d.rows.map((r, i) => [
    (i === best ? '<i data-lucide="crown"></i>' : "") + r.label,
    _pill(r.r), r.wr + "%", _pill(r.avg), r.pips + " pips",
    r.key === "actual" ? "réf." : `<span class="${_lxCls(r.delta)}">${(r.delta > 0 ? "+" : "") + r.delta}R</span>`,
  ]);
  el.innerHTML = `<div class="card">${labGrid(cols, rows, best)}
      <div class="lab-note">TP fixé au prochain chiffre rond dans le sens du trade, rejoué avec tes règles de coupe (news/22h/mer/ven). 👑 = meilleur R total. « Distance moy. » = écart moyen entre ton entrée et le niveau rond visé.</div>
    </div>`;
  icons();
}

async function loadLaboRoundtp() {
  let d;
  try { d = await api("/api/labo/roundtp" + laboQS()); }
  catch (e) { return; }
  renderLaboRoundtp(d);
}

// ---------- Sorties/Gestion : optimiseur du stop de départ ----------
function renderLaboStopopt(d) {
  const el = $("#laboStopopt");
  $("#laboStopoptMeta").textContent = d.n ? `— sur ${d.n} trades` : "";
  if (!d.n || !d.rows.length) {
    el.innerHTML = `<div class="card labo-empty">Aucun stop calculé.<br>Clique <b>« Tout recalculer »</b> en haut de la page.</div>`;
    return;
  }
  const best = d.rows.findIndex(r => r.r === Math.max(...d.rows.map(x => x.r)));
  const cols = [{l: "Placement du stop", w: "1.8fr"}, {l: "R total", w: "80px"},
                {l: "Win rate", w: "64px"}, {l: "Risque moy.", w: "74px"}, {l: "vs ton stop", w: "80px"}];
  const rows = d.rows.map((r, i) => [
    (i === best ? '<i data-lucide="crown"></i>' : "") + r.label,
    _pill(r.r), r.wr + "%", r.pips + " pips",
    r.key === "base" ? "réf." : `<span class="${_lxCls(r.delta)}">${(r.delta > 0 ? "+" : "") + r.delta}R</span>`,
  ]);
  el.innerHTML = `<div class="card">${labGrid(cols, rows, best)}
      <div class="lab-note">Chaque trade rejoué tenu jusqu'à ton TP avec un stop différent (R mesuré sur le risque de CE stop). 👑 = meilleur R total. Stop plus serré = R plus gros mais win rate plus bas (plus de sorties parasites).</div>
    </div>`;
  icons();
}

async function loadLaboStopopt() {
  const b = $("#laboStopoptRecalc");
  if (b && !b._bound) {
    b._bound = 1;
    b.addEventListener("click", async () => {
      const m = $("#laboStopoptRecalcMsg");
      if (m) m.textContent = "— calcul en cours (bougies via l'agent du PC, peut prendre quelques minutes)…";
      try {
        const r = await post("/api/labo/stopopt/recompute" + laboQS());
        if (m) m.textContent = `— ${r.computed} trades recalculés${r.failed ? `, ${r.failed} sans bougies` : ""}`;
      } catch (e) { if (m) m.textContent = "— échec du calcul (agent du PC allumé ?)"; }
      loadLaboStopopt();
    });
  }
  let d;
  try { d = await api("/api/labo/stopopt" + laboQS()); }
  catch (e) { return; }
  renderLaboStopopt(d);
}

// ---------- Sorties/Gestion : playbook combiné ----------
function renderLaboPlaybook(d) {
  const el = $("#laboPlaybook");
  $("#laboPlaybookMeta").textContent = d.n ? `— sur ${d.n} trades` : "";
  if (!d.n || !d.rows.length) {
    el.innerHTML = `<div class="card labo-empty">Aucun playbook calculé.<br>Clique <b>« Tout recalculer »</b> en haut de la page.</div>`;
    return;
  }
  const best = d.rows.findIndex(r => r.r === Math.max(...d.rows.map(x => x.r)));
  const cols = [{l: "Playbook", w: "1.8fr"}, {l: "R total", w: "80px"},
                {l: "Win rate", w: "64px"}, {l: "vs tout au TP", w: "84px"}];
  const rows = d.rows.map((r, i) => [
    (i === best ? '<i data-lucide="crown"></i>' : "") + r.label,
    _pill(r.r), r.wr + "%",
    r.key === "full" ? "réf." : `<span class="${_lxCls(r.delta)}">${(r.delta > 0 ? "+" : "") + r.delta}R</span>`,
  ]);
  el.innerHTML = `<div class="card">${labGrid(cols, rows, best)}
      <div class="lab-note">Chaque playbook combine <b>prise partielle à 1R + break-even + trailing</b> du reste, dans tes coupes fixes. 👑 = meilleur R total. Un win rate plus haut = courbe plus lisse.</div>
    </div>`;
  icons();
}

async function loadLaboPlaybook() {
  let d;
  try { d = await api("/api/labo/playbook" + laboQS()); }
  catch (e) { return; }
  renderLaboPlaybook(d);
}

// ---------- Contexte : caractéristiques de liquidité ----------
function renderLaboLiq(d) {
  const el = $("#laboLiq");
  const modeSel = $("#laboLiqMode");
  if (modeSel && !modeSel.options.length && d.modes) {
    modeSel.innerHTML = d.modes.map(m => `<option value="${m.key}" ${m.key === d.mode ? "selected" : ""}>${m.label}</option>`).join("");
  }
  const swSel = $("#laboLiqSweep");
  if (swSel && !swSel.options.length && d.sweep_bars_options) {
    swSel.innerHTML = d.sweep_bars_options.map(n =>
      `<option value="${n}" ${n === (d.sweep_max_bars || 0) ? "selected" : ""}>${n ? n + " bougies H1" : "sans limite"}</option>`).join("");
  }
  const nSel = $("#laboLiqN");
  if (nSel && !nSel.options.length && d.ns) {
    nSel.innerHTML = d.ns.map(n => `<option value="${n}" ${n === 10 ? "selected" : ""}>N=${n}</option>`).join("");
  }
  if (!d.used) {
    el.innerHTML = `<div class="card labo-empty">Aucun contexte liquidité calculé.<br>Clique <b>« Tout recalculer »</b> en haut de la page.</div>`;
    return;
  }
  const nWanted = (nSel && +nSel.value) || 10;
  const bn = (d.by_n || []).find(x => x.n === nWanted) || d.by_n[0];
  const modeLbl = ((d.modes || []).find(m => m.key === d.mode) || {}).label || d.mode;
  const base = bn.chars[0] || {};
  const z5 = (d.zone5 || []).map(a => labAxisCard(a.label, a.rows,
    {icon: "crosshair", first: "Détection"})).join("");
  el.innerHTML = labKpis({r: base.r_all, dd: base.dd_all, n: base.total, wr: base.wr_all || 0})
    + (z5 ? `<div class="labo-desc" style="margin:4px 0 8px"><b>Ce que le prix a touché en rentrant dans la zone</b> (${d.zone5_n} trades) — présent vs absent, pour décider prendre/skip/ajuster le risque :</div>${z5}` : "")
    + `<div class="labo-desc" style="margin:14px 0 8px"><b>Pools de liquidité (sensibilité du swing)</b> :</div>`
    + bn.chars.map(c => labAxisCard(c.label, c.rows, {icon: "crosshair", first: "Contexte au setup"})).join("")
    + `<div class="labo-desc">Mode <b>${modeLbl}</b> · N=${bn.n} · ${d.used} trades analysés. <b>N</b> = sensibilité du swing : un sommet doit dépasser les N bougies H1 <b>de chaque côté</b> pour compter (N=1 : la moindre bosse ; N=10 : seuls les vrais sommets). Si le WR/R grimpe et le DD baisse nettement dans une tranche vs « tout prendre », c'est un filtre à ajouter à ton plan.</div>`;
  icons();
}

async function loadLaboLiq() {
  const mode = ($("#laboLiqMode") && $("#laboLiqMode").value) || "PERR_ON";
  const sw = ($("#laboLiqSweep") && $("#laboLiqSweep").value) || 24;
  let d;
  try { d = await api("/api/labo/liquidity" + laboQS("&mode=" + mode + "&sweep_max_bars=" + sw)); }
  catch (e) { return; }
  renderLaboLiq(d);
}

// ---------- Contexte : liquidité v2 (niveaux nommés) ----------
function renderLaboLiq2(d) {
  const el = $("#laboLiq2");
  const ms = $("#laboLiq2Mode");
  if (ms && !ms.options.length && d.modes) {
    ms.innerHTML = d.modes.map(m => `<option value="${m.key}" ${m.key === d.mode ? "selected" : ""}>${m.label}</option>`).join("");
  }
  const fs = $("#laboLiq2Fresh");
  if (fs && !fs.options.length && d.fresh_options) {
    fs.innerHTML = d.fresh_options.map(n => {
      const lbl = n ? `${n} bougies M15 (${(n * 15 / 60).toFixed(n * 15 % 60 ? 1 : 0)}h)` : "sans limite";
      return `<option value="${n}" ${n === d.fresh_bars ? "selected" : ""}>${lbl}</option>`;
    }).join("");
  }
  $("#laboLiq2Meta").textContent = d.used
    ? `— ${d.used} trades · tout prendre : ${_lxR(d.all.r)} · WR ${d.all.wr}% · DD ${d.all.dd}R` : "";
  if (!d.used) {
    el.innerHTML = `<div class="card labo-empty">Aucun niveau nommé calculé.<br>Clique <b>« Tout recalculer »</b> en haut de la page.</div>`;
    return;
  }
  el.innerHTML = labKpis(d.all)
    + (d.axes || []).filter(a => a.rows.length)
        .map(a => labAxisCard(a.label, a.rows, {icon: "crosshair"})).join("")
    + `<div class="labo-desc"><b>PDH/PDL</b> = haut/bas de la veille · <b>PWH/PWL</b> = de la semaine dernière · <b>Asia H/L</b> = du range asiatique (0h-8h) du jour. « Balayé » = le prix est passé au-delà du niveau <b>puis a reclôturé de l'autre côté</b> (prise de liquidité, pas simple cassure). <b>Aimant devant</b> = niveau dans ton sens qui tire le prix ; <b>menace derrière</b> = niveau au-delà de ton stop que le marché peut aller chercher. La fraîcheur est décisive : sans limite, 100% des trades ont balayé quelque chose.</div>`;
  icons();
}

async function loadLaboLiq2() {
  const mode = ($("#laboLiq2Mode") && $("#laboLiq2Mode").value) || "PERR_ON";
  const fr = ($("#laboLiq2Fresh") && $("#laboLiq2Fresh").value) || 8;
  let d;
  try { d = await api("/api/labo/liquidity2" + laboQS("&mode=" + mode + "&fresh_bars=" + fr)); }
  catch (e) { return; }
  renderLaboLiq2(d);
}

// ---------- Contexte : impact réel des annonces éco ----------
function renderLaboNews(d) {
  const el = $("#laboNews");
  const ms = $("#laboNewsMode");
  if (ms && !ms.options.length && d.modes) {
    ms.innerHTML = d.modes.map(m => `<option value="${m.key}" ${m.key === d.mode ? "selected" : ""}>${m.label}</option>`).join("");
  }
  $("#laboNewsMeta").textContent = d.used
    ? `— ${d.used} trades · tout prendre : ${_lxR(d.all.r)} · WR ${d.all.wr}% · DD ${d.all.dd}R` : "";
  if (!d.used) {
    el.innerHTML = `<div class="card labo-empty">Aucun impact news calculé.<br>Clique <b>« Tout recalculer »</b> en haut de la page.</div>`;
    return;
  }
  // table de réactivité : par annonce, mouvement réel mesuré
  const rcol = [{l: "Annonce", w: "1.6fr"}, {l: "×", w: "36px"}, {l: "Pips", w: "58px"},
                {l: "ATR", w: "70px"}, {l: "Sursaut", w: "64px"}, {l: "% calme", w: "64px"}];
  const badge = a => a == null ? "—"
    : a >= 1 ? `<span class="rpill pos">${a}</span>`
    : `<span class="rpill neg">${a}</span>`;
  const rrows = (d.reactivity || []).map(x => [
    `${x.title} <span class="lab-sub">${x.currency}${x.stars ? " · " + x.stars + "★" : ""}</span>`,
    x.n, x.move_pips == null ? "—" : x.move_pips,
    badge(x.move_atr),
    x.spike == null ? "—" : x.spike + "×",
    `<span class="${x.calm_rate >= 50 ? "down" : ""}">${x.calm_rate}%</span>`,
  ]);
  const win = (d.windows || []).map(a => labAxisCard(a.label, a.rows,
    {icon: "alarm-clock", first: "Fenêtre"})).join("");
  el.innerHTML = labKpis(d.all)
    + (win ? `<div class="labo-desc" style="margin:4px 0 8px"><b>Danger rétrospectif — news forte au profil dangereux (matrice Danger) autour de l'entrée.</b> Si « Oui » sous-performe, mieux vaut fermer/skip dans cette fenêtre :</div>${win}<div class="labo-desc" style="margin:14px 0 8px"><b>Impact réel mesuré pendant le trade :</b></div>` : "")
    + labAxisCard("Ta perf selon l'impact réel de la news pendant le trade", d.rows,
        {icon: "megaphone", first: "Contexte",
         note: "« Fausse alerte » = une news étiquetée forte est tombée pendant le trade mais n'a quasi pas bougé ta paire (sursaut faible, < 0,75 ATR). « A bougé » = ≥ 1 ATR. C'est LA distinction que la couleur ne fait pas."})
    + `<div class="card">
        <div class="card-h"><i data-lucide="activity" style="color:var(--accent)"></i>Réactivité réelle par annonce <span class="lab-sub">— mouvement médian mesuré, tri par ATR décroissant</span></div>
        ${labGrid(rcol, rrows)}
        <div class="lab-note"><b>ATR</b> = mouvement des 30 min post-annonce ÷ ATR de la paire (<span class="up">≥1 = vrai déclencheur</span>, <span class="down">&lt;1 = mou</span>). <b>Sursaut</b> = agitation post vs les 60 min d'avant. <b>% calme</b> = part des fois où l'annonce n'a rien fait malgré son étiquette. Se remplit surtout avec tes backtests.</div>
      </div>`;
  icons();
}

async function loadLaboNews() {
  const mode = ($("#laboNewsMode") && $("#laboNewsMode").value) || "PERR_ON";
  let d;
  try { d = await api("/api/labo/news" + laboQS("&mode=" + mode)); } catch (e) { d = null; }
  if (d) renderLaboNews(d);
  if (!REACT_BOUND) {
    ["#reactPair", "#reactSeuil"].forEach(id => { const s = $(id); if (s) s.addEventListener("change", loadReactMatrix); });
    REACT_BOUND = true;
  }
  loadReactMatrix();
}

// ---------- Matrice de réactivité news × paire (référence, fichier séparé) ----------
const REACT_PAIRS = ["EURUSD", "EURGBP", "EURJPY", "EURCHF", "EURCAD", "EURAUD", "EURNZD",
  "GBPUSD", "GBPJPY", "GBPCHF", "GBPCAD", "GBPAUD", "GBPNZD", "USDJPY", "USDCHF", "USDCAD",
  "AUDUSD", "AUDJPY", "AUDCHF", "AUDCAD", "AUDNZD", "NZDUSD", "NZDJPY", "NZDCHF", "NZDCAD",
  "CADJPY", "CADCHF", "CHFJPY"];
let REACT_BOUND = false;

function reactColor(impact, stars) {
  const st = stars > 0 ? " " + "★".repeat(Math.min(3, stars)) : "";
  if (impact === "high" || stars >= 3) return ["Rouge" + st, "down"];
  if (impact === "med" || stars === 2) return ["Orange" + st, ""];
  return ["Jaune" + st, "lab-dd"];
}

function renderReactMatrix(d) {
  const el = $("#reactMatrix");
  $("#reactMeta").textContent = d.meta ? `— ${d.meta.titles} annonces mesurées` : "";
  if (!d.items || !d.items.length) {
    el.innerHTML = `<div class="card labo-empty">Aucune donnée pour cette paire.</div>`;
    return;
  }
  const cols = [{l: "Annonce", w: "1.9fr"}, {l: "Couleur", w: "84px"}, {l: "Mouvement réel", w: "1fr"},
                {l: "Bouge %", w: "62px"}, {l: "n", w: "54px"}, {l: "Verdict", w: "96px"}];
  const maxAtr = Math.max(1, ...d.items.map(i => i.move_atr || 0));
  const rows = d.items.map(i => {
    const [col, cls] = reactColor(i.impact, i.stars);
    const atr = i.move_atr == null ? "—" : i.move_atr + " ATR";
    const w = Math.round(100 * (i.move_atr || 0) / maxAtr);
    const barCol = i.close ? "var(--profit)" : "var(--text-3)";
    const surprise = i.surprise === "rouge-calme" ? ' <span class="react-surp warn" title="étiquetée forte mais ne bouge pas">⚠ trompeuse</span>'
      : i.surprise === "jaune-bruyante" ? ' <span class="react-surp hot" title="étiquetée faible mais bouge">⚡ sous-cotée</span>' : "";
    const tierB = i.tier === "solide" ? "" : `<span class="react-tier ${i.tier}">${i.tier}</span>`;
    return [
      `${i.title} <span class="lab-sub">${i.currency}</span>${surprise}`,
      `<span class="${cls}">${col}</span>`,
      `<span class="react-move"><b>${atr}</b> <span class="lab-sub">${i.move_pips == null ? "" : i.move_pips + "p"}</span></span><span class="st-bar"><b style="width:${w}%;background:${barCol}"></b></span>`,
      `${i.loud_rate == null ? "—" : i.loud_rate + "%"}`,
      `<b>${i.n}</b> ${tierB}`,
      i.close ? `<span class="react-close ferme">Fermer</span>` : `<span class="react-close ok">Laisser</span>`,
    ];
  });
  el.innerHTML = `<div class="card">${labGrid(cols, rows)}
      <div class="lab-note"><b>Mouvement réel</b> = amplitude médiane sur les 30 min post-annonce ÷ ATR de la paire. <b>Bouge %</b> = part des fois où ça a dépassé 1 ATR. <b>Verdict</b> selon ton seuil. <b class="react-tier indicatif" style="position:static">indicatif</b>/<b class="react-tier faible" style="position:static">faible</b> = peu d'occurrences (souvent une annonce trimestrielle) — à confirmer en étendant l'historique. « ⚠ trompeuse » = forte mais calme · « ⚡ sous-cotée » = faible mais bouge.</div>
    </div>`;
  icons();
}

async function loadReactMatrix() {
  const pSel = $("#reactPair"), sSel = $("#reactSeuil");
  if (pSel && !pSel.options.length) {
    pSel.innerHTML = REACT_PAIRS.map(p => `<option value="${p}">${p}</option>`).join("");
  }
  if (sSel && !sSel.options.length) {
    sSel.innerHTML = [["0.5", "0,5 ATR (prudent)"], ["0.8", "0,8 ATR (défaut)"], ["1.0", "1 ATR (strict)"], ["1.5", "1,5 ATR (gros mover)"]]
      .map(([v, l]) => `<option value="${v}" ${v === "0.8" ? "selected" : ""}>${l}</option>`).join("");
  }
  const pair = (pSel && pSel.value) || "AUDNZD";
  const seuil = (sSel && sSel.value) || "0.8";
  let d;
  try { d = await api(`/api/news-reactivity?pair=${pair}&loud_atr=${seuil}`); }
  catch (e) {
    $("#reactMatrix").innerHTML = `<div class="card labo-empty">Matrice pas encore construite.<br>Lance <code>scripts/build_news_reactivity.py</code> en local.</div>`;
    $("#reactMeta").textContent = "";
    return;
  }
  renderReactMatrix(d);
}

// ---------- Contexte : sessions & timing ----------
function renderLaboSess(d) {
  const el = $("#laboSess");
  const ms = $("#laboSessMode");
  if (ms && !ms.options.length && d.modes) {
    ms.innerHTML = d.modes.map(m => `<option value="${m.key}" ${m.key === d.mode ? "selected" : ""}>${m.label}</option>`).join("");
  }
  $("#laboSessMeta").textContent = d.used
    ? `— ${d.used} trades · tout prendre : ${_lxR(d.all.r)} · WR ${d.all.wr}% · DD ${d.all.dd}R` : "";
  if (!d.used) {
    el.innerHTML = `<div class="card labo-empty">Aucun contexte de session calculé.<br>Clique <b>« Tout recalculer »</b> en haut de la page.</div>`;
    return;
  }
  el.innerHTML = labKpis(d.all)
    + (d.axes || []).filter(a => a.rows.length)
        .map(a => labAxisCard(a.label, a.rows, {icon: "clock"})).join("")
    + `<div class="labo-desc">« Sweep contraire » = le prix a pris la liquidité du côté <b>opposé</b> à ton trade avant que tu entres (long → sous le bas de l'Asie) : le faux mouvement avant le vrai. « Ouverture traversée » = Londres ou NY a ouvert pendant que ta position était encore ouverte.</div>`;
  icons();
}

async function loadLaboSess() {
  const mode = ($("#laboSessMode") && $("#laboSessMode").value) || "PERR_ON";
  let d;
  try { d = await api("/api/labo/sessions" + laboQS("&mode=" + mode)); } catch (e) { return; }
  renderLaboSess(d);
}

// ---------- Contexte : taille du mouvement & impulsivité ----------
function renderLaboAmp(d) {
  const el = $("#laboAmp");
  const ms = $("#laboAmpMode");
  if (ms && !ms.options.length && d.modes) {
    ms.innerHTML = d.modes.map(m => `<option value="${m.key}" ${m.key === d.mode ? "selected" : ""}>${m.label}</option>`).join("");
  }
  $("#laboAmpMeta").textContent = d.used
    ? `— ${d.used} trades · tout prendre : ${_lxR(d.all.r)} · WR ${d.all.wr}% · DD ${d.all.dd}R` : "";
  if (!d.used) {
    el.innerHTML = `<div class="card labo-empty">Aucune amplitude calculée.<br>Clique <b>« Tout recalculer »</b> en haut de la page.</div>`;
    return;
  }
  el.innerHTML = labKpis(d.all)
    + (d.axes || []).filter(a => a.rows.length).map(a => labAxisCard(a.label, a.rows, {
        icon: a.ex_ante ? "filter" : "eye",
        first: "Tranche",
        badge: a.ex_ante ? "décidable avant d'entrer" : "descriptif — connu après coup",
        badgeBg: a.ex_ante ? "var(--accent-soft)" : "var(--surface-2)",
      })).join("")
    + `<div class="labo-desc">Seuls les axes <b>« décidable avant d'entrer »</b> peuvent devenir une règle de ton plan : tu connais l'amplitude visée au moment d'entrer. L'impulsivité et la durée ne se savent qu'après — elles servent à comprendre quels moves te paient, pas à filtrer.</div>`;
  icons();
}

async function loadLaboAmp() {
  const mode = ($("#laboAmpMode") && $("#laboAmpMode").value) || "PERR_ON";
  let d;
  try { d = await api("/api/labo/amplitude" + laboQS("&mode=" + mode)); } catch (e) { return; }
  renderLaboAmp(d);
}

// ---------- Contexte : break of structure (UT du BOS avant l'entrée) ----------
function renderLaboBos(d) {
  const el = $("#laboBos");
  const ms = $("#laboBosMode");
  if (ms && !ms.options.length && d.modes) {
    ms.innerHTML = d.modes.map(m => `<option value="${m.key}" ${m.key === d.mode ? "selected" : ""}>${m.label}</option>`).join("");
  }
  const bs = $("#laboBosBars");
  if (bs && !bs.options.length && d.bars_options) {
    bs.innerHTML = d.bars_options.map(n => `<option value="${n}" ${n === d.max_bars ? "selected" : ""}>${n} bougies</option>`).join("");
  }
  $("#laboBosMeta").textContent = d.used
    ? `— ${d.used} trades analysés · tout prendre : ${_lxR(d.all.r)} · WR ${d.all.wr}% · DD ${d.all.dd}R`
    : "";
  if (!d.used) {
    el.innerHTML = `<div class="card labo-empty">Aucun BOS calculé.<br>Clique <b>« Tout recalculer »</b> en haut de la page.</div>`;
    return;
  }
  el.innerHTML = labKpis(d.all)
    + labAxisCard("Si tu EXIGES un BOS frais sur cette UT", d.inclusive,
        {icon: "filter", first: "Contexte au setup",
         note: "Chaque ligne = le sous-ensemble que tu garderais en exigeant cette UT. Un trade peut compter dans plusieurs lignes (la structure est fractale)."})
    + labAxisCard("Classé par la PLUS HAUTE UT au BOS frais", d.exclusive,
        {icon: "layers", first: "Contexte au setup",
         note: "Ici chaque trade compte <b>une seule fois</b>. C'est la lecture qui répond à ta question : les lignes du bas = les setups que tu ajoutes en acceptant un BOS d'UT plus basse. Si leur R est négatif, descendre d'UT te coûte de l'argent."})
    + labAxisCard("Si tu EXIGES un CHoCH frais sur cette UT (retournement)", d.choch || [],
        {icon: "repeat", first: "Contexte au setup",
         note: "<b>CHoCH</b> = change of character = 1er signe de <b>retournement de structure</b> dans ton sens (après une structure contraire), sur M15 → Daily. Un trade peut compter sur plusieurs UT. Si exiger un CHoCH frais garde le R et coupe des perdants, c'est un filtre."})
    + tradeBosCard(d);
  icons();
}

// Tableau « par trade » du BOS : une colonne par UT, l'âge du BOS dedans (vert = frais).
function tradeBosCard(d) {
  const labels = d.labels || [];
  const cols = [{l: "Paire", w: "1.2fr"}, {l: "Réalisé", w: "80px"}, {l: "Setup", w: "64px"}]
    .concat(labels.map(l => ({l: l, w: "52px"})));
  const ageCell = (bars) => {
    const fresh = bars != null && bars <= d.max_bars;
    const tip = bars == null ? "aucun BOS sur cette UT" : bars + " bougies avant l'entrée";
    const txt = bars == null ? "—" : bars + (fresh ? "✓" : "");
    return '<span class="' + (fresh ? "up" : "lab-dd") + '" title="' + tip + '">' + txt + "</span>";
  };
  const rows = (d.items || []).map(i =>
    [`<b>${i.symbol}</b>`, _pill(i.r), `<span class="lab-setup">${i.top || "aucun"}</span>`]
      .concat(labels.map(l => ageCell(i.ages[l]))));
  return `<div class="card" style="margin-top:12px">
      <div class="card-h"><i data-lucide="table" style="color:var(--accent)"></i>Par trade — sur quelle UT est SON BOS</div>
      ${labGrid(cols, rows)}
      <div class="lab-note">Chiffre = âge du dernier BOS, en bougies de l'UT. <b class="up">Vert ✓</b> = frais (≤ ${d.max_bars} bougies). <b>Setup</b> = la plus haute UT au BOS frais, c'est l'étiquette du trade.</div>
    </div>`;
}

async function loadLaboBos() {
  const mode = ($("#laboBosMode") && $("#laboBosMode").value) || "PERR_ON";
  const bars = ($("#laboBosBars") && $("#laboBosBars").value) || 6;
  const def = ($("#laboBosDef") && $("#laboBosDef").value) || "close";
  let d;
  try { d = await api("/api/labo/bos" + laboQS("&mode=" + mode + "&max_bars=" + bars + "&definition=" + def)); }
  catch (e) { return; }
  renderLaboBos(d);
}

// ---------- Sorties/Gestion : renfort IFVG (pyramidage) ----------
function renderLaboRenfort(d) {
  const el = $("#laboRenfort");
  const sel = $("#laboRenfortTrig");
  if (sel && d.triggers && (!sel.options.length || sel._n !== d.triggers.length)) {
    sel._n = d.triggers.length;
    sel.innerHTML = d.triggers.map(x => `<option value="${x.key}" ${x.key === d.trigger ? "selected" : ""}>${x.label} (${x.n})</option>`).join("");
  }
  const tlbl = ((d.triggers || []).find(x => x.key === d.trigger) || {}).label || "";
  $("#laboRenfortMeta").textContent = d.total_closed
    ? `— ${tlbl} : rebond sur ${d.n_with_add}/${d.total_closed} trades` : "";
  if (!d.modes || !d.total_closed) {
    el.innerHTML = `<div class="card labo-empty">Aucun renfort calculé.<br>Clique <b>« Tout recalculer »</b> en haut de la page.</div>`;
    return;
  }
  if (!d.n_with_add) {
    el.innerHTML = `<div class="card labo-empty">Aucun rebond « ${tlbl} » détecté pendant tes trades (sur ${d.total_closed} analysés). Change de déclencheur ci-dessus.</div>`;
    return;
  }
  const cols = [{l: "Mode", w: "1.1fr"}, {l: "Mode seul", w: "84px"},
                {l: "+ Renfort · SL sous le creux", w: "1fr"}, {l: "+ Renfort · SL au stop de base", w: "1fr"}];
  const cell = (total, delta) => `${_pill(total)} <span class="${_lxCls(delta)}" style="font-size:11px;margin-left:4px">${delta > 0 ? "+" : ""}${delta}R</span>`;
  const rows = d.modes.map(m => [m.label, _pill(m.base_r),
    cell(m.ifvg_r, m.ifvg_delta), cell(m.base_sl_r, m.base_sl_delta)]);
  el.innerHTML = `<div class="card">${labGrid(cols, rows)}
      <div class="lab-note">Sur les <b>${d.n_with_add} trades</b> où une IFVG a rebondi pendant le trade : apport d'un <b>ajout</b> qui suit chaque mode (même cible &amp; même clôture — 21h / news / mercredi / vendredi / TP / SL). Deux variantes de stop de l'ajout : <b>sous l'IFVG</b> (serré) et <b>au stop de base</b> (large). Le +XR = ce que le renfort ajoute au R du mode.</div>
    </div>`;
  icons();
}

async function loadLaboRenfort() {
  const tr = ($("#laboRenfortTrig") && $("#laboRenfortTrig").value) || "ifvg5";
  let d;
  try { d = await api("/api/labo/renfort" + laboQS("&trigger=" + tr)); }
  catch (e) { return; }
  renderLaboRenfort(d);
}

// ---------- Assembleur : combine sortie + BE + renfort + filtres → bilan ----------
const CB_EXITS = {
  mode: [["1RR_ON", "+1R · overnight"], ["1RR", "+1R · coupé 21h"], ["2RR_ON", "+2R · overnight"],
         ["2RR", "+2R · jour"], ["3RR_ON", "+3R · overnight"], ["3RR", "+3R · jour"],
         ["PERR_ON", "PE → ton TP · overnight"], ["PERR", "PE → ton TP · jour"]],
  partial: [["h1tp", "50% @1R + 50% au TP"], ["h1_2r", "50% @1R + 50% @2R"], ["t123", "⅓ @1R + ⅓ @2R + ⅓ TP"], ["h2tp", "50% @2R + 50% au TP"], ["full", "tout au TP"]],
  playbook: [["p50t1", "50% @1R + trail 1R"], ["p50t15", "50% @1R + trail 1,5R"], ["p33t1", "⅓ @1R + trail 1R"], ["bet1", "BE @1R + trail 1R"], ["bet15", "BE @1R + trail 1,5R"], ["full", "tout au TP"]],
  trail: [["R1", "par R · 1R"], ["R15", "par R · 1,5R"], ["ATR2", "ATR · 2×"], ["ATR3", "ATR · 3×"], ["S3", "structure swing 3"], ["S5", "structure swing 5"]],
  stop: [["base", "ton stop"], ["ATR1", "1×ATR"], ["ATR15", "1,5×ATR"], ["ATR2", "2×ATR"], ["STRUCT", "structure M15"]],
};
function cbFmtDur(m) {
  if (m == null) return "—";
  if (m < 60) return m + " min";
  const h = Math.floor(m / 60), mn = m % 60;
  if (h < 24) return h + "h" + (mn ? " " + String(mn).padStart(2, "0") : "");
  const d = Math.floor(h / 24), hh = h % 24;
  return d + "j" + (hh ? " " + hh + "h" : "");
}
function cbFillKeys() {
  const type = $("#cbExitType").value, sel = $("#cbExitKey");
  sel.innerHTML = CB_EXITS[type].map(([v, l]) => `<option value="${v}">${l}</option>`).join("");
  $("#cbExitKeyLbl").textContent = { mode: "Mode", partial: "Schéma", playbook: "Playbook", trail: "Trailing", stop: "Stop" }[type];
  const isMode = type === "mode";
  ["#cbBeWrap", "#cbRenfortWrap"].forEach(id => {
    const w = $(id); if (!w) return;
    w.style.opacity = isMode ? "1" : ".35";
    const s = w.querySelector("select"); if (s) s.disabled = !isMode;
  });
}
function cbEquity(seq) {
  if (!seq || !seq.length) return "";
  let cum = 0; const pts = seq.map(r => (cum += r));
  const mn = Math.min(0, ...pts), mx = Math.max(0, ...pts), rng = (mx - mn) || 1;
  const W = 560, H = 96, step = W / Math.max(1, pts.length - 1);
  const d = pts.map((v, i) => `${i ? "L" : "M"}${(i * step).toFixed(1)},${(H - (v - mn) / rng * H).toFixed(1)}`).join(" ");
  const zero = (H - (0 - mn) / rng * H).toFixed(1);
  return `<svg viewBox="0 0 ${W} ${H}" class="cb-eq" preserveAspectRatio="none"><line x1="0" y1="${zero}" x2="${W}" y2="${zero}" class="cb-eq-z"/><path d="${d}" class="cb-eq-l"/></svg>`;
}
async function loadLaboCombo() {
  const el = $("#laboCombo"); if (!el) return;
  const type = $("#cbExitType").value, key = $("#cbExitKey").value;
  const be = type === "mode" ? $("#cbBe").value : "";
  const renf = type === "mode" ? $("#cbRenfort").value : "0";
  const qs = laboQS(`&exit_type=${type}&exit_key=${encodeURIComponent(key)}&be=${be}&renfort=${renf}&session=${$("#cbSession").value}&trend=${$("#cbTrend").value}`);
  el.innerHTML = '<div class="labo-empty">Calcul…</div>';
  let d; try { d = await api("/api/labo/combo" + qs); } catch (e) { el.innerHTML = '<div class="labo-empty">Erreur.</div>'; return; }
  const tile = (l, v, cls) => `<div class="cb-tile"><div class="cb-tv ${cls || ''}">${v}</div><div class="cb-tl">${l}</div></div>`;
  el.innerHTML = `
    <div class="cb-grid">
      ${tile("R total", (d.r_total >= 0 ? "+" : "") + d.r_total + "R", d.r_total >= 0 ? "pos" : "neg")}
      ${tile("Win rate", d.wr + "%")}
      ${tile("RR moyen obtenu", (d.avg_realized >= 0 ? "+" : "") + d.avg_realized + "R", d.avg_realized >= 0 ? "pos" : "neg")}
      ${tile("RR moyen fixé", d.avg_target == null ? "—" : d.avg_target.toFixed(2) + "R")}
      ${tile("Max drawdown", "−" + d.max_dd + "R", "neg")}
      ${tile("Série gains moy.", d.win_streak)}
      ${tile("Série pertes moy.", d.loss_streak)}
      ${tile("Durée moyenne", cbFmtDur(d.dur_avg_min))}
      ${tile("Trades", d.n)}
    </div>
    <div class="card" style="margin-top:12px"><div class="card-h"><i data-lucide="activity" style="color:var(--accent)"></i>Courbe d'équité — R cumulé (${d.n} trades)</div>${cbEquity(d.seq)}</div>`;
  icons();
}

// ---------- Sorties/Gestion : comparateur MM (rapatrié de Stats) ----------
async function loadLaboMM() {
  const sel = $("#mmNewsMode");
  if (sel && !sel._bound) { sel._bound = 1; sel.addEventListener("change", loadLaboMM); }
  const mode = sel ? sel.value : "color";
  const url = mode === "atr" ? "/api/stats/mm-atr" + laboQS("&thr=1.5")
            : mode === "danger" ? "/api/stats/mm-danger" + laboQS()
            : "/api/stats/mm" + laboQS();
  const hint = $("#mmNewsHint");
  if (hint) hint.textContent = mode === "atr" ? "— recalcul (hindsight) : ne coupe que les news qui ont bougé ≥ 1,5 ATR ce jour-là"
          : mode === "danger" ? "— recalcul PROSPECTIF (reproductible live) : ne coupe que les news au profil historiquement dangereux"
          : "— tes valeurs STOCKÉES (règle adoptée : coupe news prospective, appliquée aussi aux futurs trades)";
  let mm = [];
  try { mm = await api(url); } catch (e) {}
  if (typeof renderMMCompare === "function") renderMMCompare(mm);   // défini dans stats.js
}

// Toutes les passes de recalcul du Labo, dans l'ordre d'affichage des cartes.
// (le comparateur MM n'y est pas : il lit tes cases management, il n'a rien à recalculer)
const LABO_PASSES = [
  ["Comparateur d'entrées", "/api/labo/entries/recompute", loadLaboEnt],
  ["Exécution", "/api/labo/execution/recompute", loadLaboExec],
  ["Break-even", "/api/labo/be/recompute", loadLaboBe],
  ["Trailing", "/api/labo/trailing/recompute", loadLaboTrail],
  ["Sorties", "/api/labo/partials/recompute", loadLaboPartial],
  ["Stop", "/api/labo/stopopt/recompute", loadLaboStopopt],
  ["Renfort", "/api/labo/renfort/recompute", loadLaboRenfort],
  ["Contexte de zone", "/api/labo/liquidity/recompute", loadLaboLiq],
  ["Structure", "/api/labo/bos/recompute", loadLaboBos],
  ["Sessions", "/api/labo/sessions/recompute", loadLaboSess],
  ["News", "/api/labo/news/recompute", loadLaboNews],
  ["MAE/MFE", "/api/labo/excursion/recompute", loadLaboExc],
];

// Bouton unique « Tout recalculer » : enchaîne toutes les passes sur le silo courant.
// En séquence (pas en parallèle) : chaque passe relit les bougies M1 trade par trade.
async function recalcAllLabo() {
  const btn = $("#laboRecalcAll");
  const meta = $("#laboRecalcAllMeta");
  const old = btn.innerHTML;
  btn.disabled = true;
  const errs = [];
  let total = 0;
  for (let i = 0; i < LABO_PASSES.length; i++) {
    const [label, url, reload] = LABO_PASSES[i];
    btn.innerHTML = `<i data-lucide="loader"></i>${i + 1}/${LABO_PASSES.length}…`;
    if (meta) meta.textContent = label + "…";
    icons();
    try {
      const r = await post(url + laboQS(), {});
      total += r.computed || 0;
      if (!r.computed && r.last_error) errs.push(`${label} : ${r.last_error}`);
    } catch (e) {
      errs.push(label + " : erreur réseau");
    }
    try { reload(); } catch (e) {}   // onglet archivé (DOM absent) → on ignore le rendu
  }
  btn.disabled = false;
  btn.innerHTML = old;
  if (meta) meta.textContent = "";
  icons();
  loadLaboMM();
  loadLaboOptim();
  toast(errs.length
    ? `${total} calcul(s) · ${errs.length} passe(s) en échec — ${errs[0]}`
    : `Labo recalculé : ${total} calcul(s) sur ${LABO_PASSES.length} analyses`);
}

// Onglets du menu latéral → leur loader (tous rebranchés sur le moteur de replay M1).
const LABO_LOADERS = {
  mm: () => loadLaboMM(), entries: () => loadLaboEnt(), exec: () => loadLaboExec(),
  stopopt: () => loadLaboStopopt(), be: () => loadLaboBe(), trail: () => loadLaboTrail(),
  partial: () => loadLaboPartial(), renfort: () => loadLaboRenfort(), liq: () => loadLaboLiq(),
  bos: () => loadLaboBos(), sess: () => loadLaboSess(), news: () => loadLaboNews(),
  diag: () => loadLaboExc(), dd: () => loadLaboDD(), rrout: () => loadLaboRrOut(), dayrange: () => loadLaboDayRange(),
};

// TP / SL selon le RR du TP : proportions par tranche (barre empilée TP / BE / coupé / SL), source du Labo.
async function loadLaboRrOut() {
  const el = $("#laboRrOut"); if (!el) return;
  const sel = $("#laboRrMode");
  el.innerHTML = '<div class="labo-empty">Calcul…</div>';
  let d;
  const ssel = $("#laboRrSize");
  try { d = await api("/api/labo/rr-outcome" + laboQS("&mode=" + (sel && sel.value ? sel.value : "TP_ON") + "&size=" + (ssel && ssel.value ? ssel.value : "all"))); }
  catch (e) { el.innerHTML = '<div class="labo-empty">Erreur de calcul.</div>'; return; }
  if (sel && !sel.options.length) sel.innerHTML = d.modes.map(m => `<option value="${m.key}" ${m.key === d.mode ? "selected" : ""}>${m.label}</option>`).join("");
  if (ssel) ssel.innerHTML = `<option value="all">Toutes</option>` + d.sizes.map(s => `<option value="${s.key}" ${s.key === d.size ? "selected" : ""}>${s.label}</option>`).join("");
  renderLaboRrLevels(d);
  const meta = $("#laboRrMeta"); if (meta) meta.textContent = `— ${d.n} trades avec un TP`;
  const te = $("#laboRrTargets");
  if (!d.buckets.length) { if (te) te.innerHTML = ""; el.innerHTML = '<div class="labo-empty">Pas de trade clôturé avec un TP dans cette source.</div>'; return; }
  const C = { tp: "var(--profit)", be: "var(--text-3)", cut: "var(--warn,#e0a030)", sl: "var(--loss)" };
  const bar = b => `<div style="display:flex;height:16px;border-radius:5px;overflow:hidden;min-width:160px;background:var(--surface-2)">
    ${["tp", "be", "cut", "sl"].map(k => b[k] ? `<div title="${{ tp: "TP", be: "Break-even", cut: "Coupé avant", sl: "Stop" }[k]} : ${b[k]} (${b[k + "_pct"]} %)" style="width:${100 * b[k] / b.n}%;background:${C[k]}"></div>` : "").join("")}</div>`;
  const rc = v => v > 0 ? "up" : v < 0 ? "down" : "";
  const row = (b, strong) => `<tr${strong ? ' style="font-weight:700;border-top:1px solid var(--border)"' : ""}>
    <td style="text-align:left;white-space:nowrap">${b.label}</td><td>${b.n}</td><td>${bar(b)}</td>
    <td style="color:var(--profit)">${b.tp_pct} %</td><td style="color:var(--loss)">${b.sl_pct} %</td>
    <td>${b.be_pct} %</td><td title="dont ${b.cut_pos} en gain${b.cut_avg != null ? ", R moyen " + b.cut_avg : ""}">${b.cut_pct} %</td>
    <td class="${rc(b.avg)}">${b.avg > 0 ? "+" : ""}${b.avg}</td><td class="${rc(b.total)}">${b.total > 0 ? "+" : ""}${b.total}</td></tr>`;
  const head = first => `<thead><tr style="color:var(--text-2);font-size:11px"><th style="text-align:left">${first}</th><th>Trades</th><th style="text-align:left">Répartition</th>
      <th>${first === "Cible" ? "Cible touchée" : "TP touché"}</th><th>Stop</th><th>Break-even</th><th>Coupé avant</th><th>R moyen</th><th>R total</th></tr></thead>`;
  if (te) te.innerHTML = (d.targets || []).length ? `<div class="card"><table class="labo-tbl" style="width:100%;border-collapse:collapse;font-size:12.5px">
    ${head("Cible")}<tbody>${d.targets.map(b => row(b)).join("")}</tbody></table>
    <div class="lab-note" style="margin-top:10px">Cible touchée = +2R / +3R / +4R atteint (PE = le TP). « Rollover » = tenu la nuit si le rollover le permet. Survole « Coupé avant » pour voir combien en gain.</div></div>` : "";
  el.innerHTML = `<div class="card"><table class="labo-tbl" style="width:100%;border-collapse:collapse;font-size:12.5px">
    <thead><tr style="color:var(--text-2);font-size:11px"><th style="text-align:left">RR du TP</th><th>Trades</th><th style="text-align:left">Répartition</th>
      <th>${/^\dRR/.test(d.mode) ? "Cible touchée" : "TP touché"}</th><th>Stop</th><th>Break-even</th><th>Coupé avant</th><th>R moyen</th><th>R total</th></tr></thead>
    <tbody>${d.buckets.map(b => row(b)).join("")}${d.all ? row(d.all, true) : ""}</tbody></table>
    <div class="lab-note" style="margin-top:10px"><span style="color:var(--profit)">■</span> TP touché · <span style="color:var(--text-3)">■</span> break-even ·
      <span style="color:var(--warn,#e0a030)">■</span> coupé avant (clôture du soir, news, vendredi, sortie manuelle — survole pour voir combien en gain) ·
      <span style="color:var(--loss)">■</span> stop. RR du TP = distance TP ÷ distance stop. Suit la source choisie en haut du Labo et le filtre « charts propres ».</div></div>`;
}

// Paliers : % de trades allés à 20/40/60/80/100 % du TP et du stop avant que l'un des deux soit touché, par taille.
function renderLaboRrLevels(d) {
  const el = $("#laboRrLevels"); if (!el) return;
  const miss = d.race_missing ? `<div class="lab-note" style="margin-top:8px">${d.race_missing} trade(s) pas encore mesurés : calcul en fond sur les bougies (agent du PC allumé), reviens plus tard.</div>` : "";
  if (!d.levels.length) { el.innerHTML = `<div class="labo-empty">Paliers pas encore calculés pour cette source.</div>${miss}`; return; }
  const P = d.level_pcts;
  const cell = (v, rgb) => `<td style="background:rgba(${rgb},${(0.08 + 0.5 * v / 100).toFixed(2)});text-align:center">${v} %</td>`;
  const row = l => `<tr style="${l.key === d.size ? "outline:1px solid var(--accent);" : ""}${l.key === "all" ? "font-weight:700" : ""}">
    <td style="text-align:left;white-space:nowrap">${l.label}</td><td>${l.n}</td>
    ${l.tp.map(v => cell(v, "34,197,94")).join("")}<td style="width:10px"></td>${l.sl.map(v => cell(v, "239,68,68")).join("")}</tr>`;
  el.innerHTML = `<div class="card"><table class="labo-tbl" style="width:100%;border-collapse:collapse;font-size:12.5px">
    <thead><tr style="color:var(--text-2);font-size:11px"><th></th><th></th><th colspan="${P.length}" style="color:var(--profit)">Atteint … du TP</th><th></th>
      <th colspan="${P.length}" style="color:var(--loss)">Atteint … du stop</th></tr>
      <tr style="color:var(--text-2);font-size:11px"><th style="text-align:left">Taille</th><th>Trades</th>${P.map(p => `<th>${p} %</th>`).join("")}<th></th>${P.map(p => `<th>${p} %</th>`).join("")}</tr></thead>
    <tbody>${d.levels.map(row).join("")}</tbody></table>
    <div class="lab-note" style="margin-top:10px">Part des trades dont le prix est allé au moins à X % de la distance entrée → TP (vert) ou entrée → stop (rouge) <b>avant</b> que le TP ou le stop soit touché (tenu la nuit, coupes news / vendredi comme le PE). 100 % = touché. Tailles = tiers des setups de la source (${d.unit === "atr" ? "stop ÷ ATR H1" : "stop en pips"}).</div>${miss}</div>`;
}

// Amplitude du jour à l'entrée (% déjà parcouru par la paire) → R moyen par tranche + seuil « au-delà de X % ».
async function loadLaboDayRange() {
  const el = $("#laboAmpOut"); if (!el) return;
  const sel = $("#laboAmpMode");
  el.innerHTML = '<div class="labo-empty">Calcul…</div>';
  let d;
  try { d = await api("/api/labo/day-range" + laboQS("&mode=" + (sel && sel.value ? sel.value : "TP_ON"))); }
  catch (e) { el.innerHTML = '<div class="labo-empty">Erreur de calcul.</div>'; return; }
  if (sel && !sel.options.length) sel.innerHTML = d.modes.map(m => `<option value="${m.key}" ${m.key === d.mode ? "selected" : ""}>${m.label}</option>`).join("");
  const meta = $("#laboAmpMeta"); if (meta) meta.textContent = `— ${d.n} trades mesurés${d.missing ? ` (${d.missing} sans mesure)` : ""}`;
  if (!d.buckets.length) { el.innerHTML = '<div class="labo-empty">Aucun trade avec l’amplitude du jour mesurée dans cette source (calcul en fond, agent du PC allumé).</div>'; return; }
  const rc = v => v > 0 ? "up" : v < 0 ? "down" : "";
  const sg = v => (v > 0 ? "+" : "") + v;
  const pc = x => String(x).replace(".", ",");
  const maxAbs = Math.max(...d.buckets.map(b => Math.abs(b.avg)), 0.01);
  const bar = v => `<div style="position:relative;height:12px;min-width:140px;background:var(--surface-2);border-radius:4px">
    <div style="position:absolute;left:50%;top:0;bottom:0;width:1px;background:var(--border)"></div>
    <div style="position:absolute;top:0;bottom:0;${v >= 0 ? "left:50%" : "right:50%"};width:${50 * Math.abs(v) / maxAbs}%;background:${v >= 0 ? "var(--profit)" : "var(--loss)"};border-radius:3px"></div></div>`;
  const row = (b, strong) => `<tr${strong ? ' style="font-weight:700;border-top:1px solid var(--border)"' : ""}><td style="text-align:left;white-space:nowrap">${b.label}</td><td>${b.n}</td>
    <td>${b.win} %</td><td>${bar(b.avg)}</td><td class="${rc(b.avg)}">${sg(b.avg)}</td><td class="${rc(b.total)}">${sg(b.total)}</td></tr>`;
  const adv = d.advice != null
    ? `<div class="card" style="border-left:3px solid var(--loss);margin-bottom:12px"><b>Au-delà de ${pc(d.advice)} % d'amplitude du jour, tu n'es plus rentable</b> (R moyen ≤ 0 sur les trades au-dessus).</div>`
    : `<div class="card" style="border-left:3px solid var(--profit);margin-bottom:12px"><b>Aucun seuil d'amplitude ne te rend non rentable</b> sur cette source (10 trades mini au-dessus du seuil).</div>`;
  const cutRow = c => `<tr${c.x === d.advice ? ' style="outline:1px solid var(--loss)"' : ""}><td style="text-align:left">${pc(c.x)} %</td>
    <td>${c.below ? c.below.n : 0}</td><td class="${c.below ? rc(c.below.avg) : ""}">${c.below ? sg(c.below.avg) : "—"}</td>
    <td>${c.above.n}</td><td class="${rc(c.above.avg)}">${sg(c.above.avg)}</td><td class="${rc(c.above.total)}">${sg(c.above.total)}</td></tr>`;
  el.innerHTML = adv + `<div class="card"><table class="labo-tbl" style="width:100%;border-collapse:collapse;font-size:12.5px">
    <thead><tr style="color:var(--text-2);font-size:11px"><th style="text-align:left">Amplitude à l'entrée</th><th>Trades</th><th>Gagnants</th><th style="text-align:left">R moyen</th><th></th><th>R total</th></tr></thead>
    <tbody>${d.buckets.map(b => row(b)).join("")}${d.all ? row(d.all, true) : ""}</tbody></table></div>
    <div class="card" style="margin-top:12px"><div class="labo-h2" style="font-size:13px">Si tu ne prends plus les trades au-delà de X %</div>
    <table class="labo-tbl" style="width:100%;border-collapse:collapse;font-size:12.5px">
    <thead><tr style="color:var(--text-2);font-size:11px"><th style="text-align:left">Seuil X</th><th>Trades gardés (&lt; X)</th><th>R moyen gardés</th><th>Trades retirés (≥ X)</th><th>R moyen retirés</th><th>R total retiré</th></tr></thead>
    <tbody>${d.cuts.map(cutRow).join("")}</tbody></table>
    <div class="lab-note" style="margin-top:10px">R total retiré négatif = filtrer ces trades t'aurait fait gagner. Suit la source du Labo et le filtre « charts propres ».</div></div>`;
}

// Drawdowns (carte commune ddCardHTML, core.js) sur la source choisie en haut du Labo.
const LABO_DD_SRC = { real: "executed", backtest: "bt", plan: "plan", total: "total" };
async function loadLaboDD() {
  const el = $("#laboDD"); if (!el) return;
  el.innerHTML = '<div class="labo-empty">Calcul…</div>';
  let d;
  try { d = await api("/api/backtests/stats?account=" + encodeURIComponent(STATE.account) + "&src=" + (LABO_DD_SRC[LABO_SRC] || "executed")); }
  catch (e) { el.innerHTML = '<div class="labo-empty">Erreur de calcul.</div>'; return; }
  const html = ddCardHTML((d && d.seq) || [], "Suit la source choisie en haut du Labo (Trades réels / Backtests / Plan / Total) et le filtre « charts propres ».");
  el.innerHTML = html || '<div class="labo-empty">Pas assez de trades clôturés (5 minimum).</div>';
  icons();
}
let LABO_PANE = "mm";      // onglet actif du menu latéral (défaut = Management)

// affiche un onglet du menu latéral : bascule .on + la bonne .labo-pane, puis (lazy) charge sa data.
function showLaboPane(k) {
  if (!LABO_LOADERS[k]) return;
  LABO_PANE = k;
  $$("#laboSide .li").forEach(li => li.classList.toggle("on", li.dataset.lb === k));
  $$("#view-labo .labo-pane").forEach(p => { p.hidden = p.dataset.laboPane !== k; });
  try { LABO_LOADERS[k](); } catch (e) {}
}

// recharge le Labo : case Optimisations + l'onglet actif (les onglets sont rebranchés un par un ;
// le backend/les colonnes DB des onglets encore « à venir » restent intacts).
function reloadLaboPanes() {
  loadLaboOptim();
  (LABO_LOADERS[LABO_PANE] || loadLaboMM)();
}

// ---------- Menu latéral (familles) ----------
const LABO_SIDE = [
  ["Entrée", [["entries", "Entrées", true], ["exec", "Exécution", true], ["stopopt", "Stop", true]]],
  ["Gestion / sortie", [["mm", "Management", true], ["rrout", "TP / SL selon le RR", true], ["be", "Break-even", true], ["trail", "Trailing", true], ["partial", "Sorties", true], ["renfort", "Renfort", true]]],
  ["Contexte", [["liq", "Contexte de zone", true], ["bos", "Structure", true], ["sess", "Sessions", true], ["news", "News", true]]],
  ["Diagnostic", [["diag", "MAE / MFE", true], ["dd", "Drawdowns", true], ["dayrange", "Amplitude du jour", true]]],
];
function buildLaboSide() {
  const nav = $("#laboSide"); if (!nav) return;
  nav.innerHTML = LABO_SIDE.map(([fam, items]) =>
    `<div class="lg">${fam}</div>` + items.map(([k, lbl, ready]) =>
      `<div class="li ${ready ? (k === LABO_PANE ? "on" : "") : "soon"}" data-lb="${k}"><span class="dot"></span>${lbl}${ready ? "" : '<span class="tag">à venir</span>'}</div>`
    ).join("")
  ).join("");
  $$("#laboSide .li:not(.soon)").forEach(li => li.addEventListener("click", () => showLaboPane(li.dataset.lb)));
  // tout changement de sélecteur dans une pane (mode MM, fraîcheur, swing…) recharge la pane active
  const lc = $(".labo-content");
  if (lc && !lc._selBound) {
    lc._selBound = 1;
    lc.addEventListener("change", e => {
      if (e.target.tagName === "SELECT") { try { (LABO_LOADERS[LABO_PANE] || (() => {}))(); } catch (_) {} }
    });
  }
}

// ---------- Case « Optimisations » (mise en valeur, en haut) ----------
async function loadLaboOptim() {
  const box = $("#laboOptim"); if (!box) return;
  let d;
  try { d = await api("/api/labo/optimisations" + laboQS()); } catch (e) { box.innerHTML = ""; return; }
  if (!d || !d.profiles || !d.profiles.length) { box.innerHTML = ""; return; }
  const COL = { profit: "var(--profit)", info: "var(--info)", accent: "var(--accent)", muted: "var(--text-3)" };
  const rc = v => v > 0 ? "up" : v < 0 ? "down" : "";
  box.innerHTML = `<div class="labo-optim">
    <div class="oh"><i data-lucide="sparkles" style="color:var(--accent)"></i>Optimisations</div>
    <div class="osub">Les meilleures combinaisons sur ${d.n_combos} réglage(s). ${d.note || ""}</div>
    <div class="ogrid">${d.profiles.map(p => `
      <div class="oc" style="border-left-color:${COL[p.accent] || "var(--accent)"}">
        <div class="ot">${p.title}</div><div class="osb">${p.sub}</div>
        <div class="omode">${p.label}</div>
        <div class="ostat"><span class="${rc(p.total)}">R total <b>${p.total > 0 ? "+" : ""}${p.total}</b></span>
          <span>moy <b>${p.avg}</b></span><span>WR <b>${p.winrate}%</b></span><span>DD <b>−${Math.abs(p.dd)}</b></span></div>
      </div>`).join("")}</div></div>`;
  if (typeof icons === "function") icons();
}

// état visuel du sélecteur de silo (sans refetch : appelé aussi au 1er rendu)
const LABO_SRC_HINT = {
  real: "tes trades journalisés en réel",
  backtest: "tous tes backtests (silo brut)",
  plan: "backtests conformes au plan (hors 12h30-13h30, hors mer/ven >17h, amplitude <0,7 %, dé-corrélés)",
  total: "réels prioritaires + setups du plan (dé-corrélés) = à quoi ressemblerait ton compte",
};
function paintLaboSrc() {
  $$("#laboSrc [data-src]").forEach(b => b.classList.toggle("on", b.dataset.src === LABO_SRC));
  const hint = $("#laboSrcHint");
  if (hint) hint.textContent = LABO_SRC_HINT[LABO_SRC] || "";
}

// bascule de source : real | backtest | plan | total → recharge Management + Optimisations
function setLaboSrc(src) {
  LABO_SRC = ["backtest", "plan", "total"].includes(src) ? src : "real";
  paintLaboSrc();
  reloadLaboPanes();
}

let LABO_BOUND = false;
// Carte « données propres » en haut du Labo : le set CONFORME au plan (hors 12h30-13h30, mer/ven>17h,
// corrélés & avant-news exclus) + tes trades réels pris. Pour que le Labo représente TES trades.
async function loadLaboClean() {
  const box = $("#laboCleanCard"); if (!box) return;
  let plan, real;
  try {
    [plan, real] = await Promise.all([
      api("/api/backtests/stats?src=plan"),
      api("/api/backtests/stats?src=executed"),
    ]);
  } catch (e) { box.innerHTML = ""; return; }
  const rcls = v => v > 0 ? "up" : v < 0 ? "down" : "";
  const panel = (title, sub, d, accent) => {
    if (!d) return "";
    const r = d.r_total;
    return `<div style="flex:1;min-width:240px;background:var(--bg);border:.5px solid var(--border);
      border-left:3px solid ${accent};border-radius:12px;padding:13px 15px">
      <div style="font-weight:750;font-size:14px">${title}</div>
      <div style="font-size:11px;color:var(--text-2);margin:2px 0 10px">${sub}</div>
      <div style="display:flex;gap:18px;flex-wrap:wrap;align-items:baseline">
        <div><span style="font-size:22px;font-weight:800;font-variant-numeric:tabular-nums" class="${rcls(r)}">${r > 0 ? "+" : ""}${r}R</span></div>
        <div style="font-size:12px;color:var(--text-2)"><b style="color:var(--text)">${d.n_closed}</b> trades</div>
        <div style="font-size:12px;color:var(--text-2)">WR <b style="color:var(--text)">${d.wr}%</b></div>
        <div style="font-size:12px;color:var(--text-2)">moy <b style="color:var(--text)">${d.avg}R</b></div>
        <div style="font-size:12px;color:var(--text-2)">DD <b style="color:var(--text)">−${d.dd}R</b></div>
      </div></div>`;
  };
  box.innerHTML = `<div style="background:linear-gradient(180deg,rgba(59,130,246,.05),transparent),var(--surface);
    border:.5px solid var(--border);border-radius:var(--r);padding:16px 18px;margin-bottom:16px">
    <div style="font-weight:800;font-size:15px;margin-bottom:2px">Tes données propres</div>
    <div style="font-size:11.5px;color:var(--text-2);margin-bottom:12px">La base qui représente vraiment tes trades : backtests <b>conformes au plan</b> + tes trades réels pris.</div>
    <div style="display:flex;gap:12px;flex-wrap:wrap">
      ${panel("Backtests conformes", "hors 12h30-13h30 · hors mer/ven >17h · corrélés & avant-news exclus", plan, "var(--accent)")}
      ${panel("Trades réels pris", "tes positions réellement prises et clôturées", real, "var(--profit,#34B58C)")}
    </div></div>`;
}

async function loadLabo() {
  if (!LABO_BOUND) {
    buildLaboSide();
    $$("#laboSrc [data-src]").forEach(b => b.addEventListener("click", () => setLaboSrc(b.dataset.src)));
    const rc = $("#laboRecalcAll"); if (rc) rc.addEventListener("click", recalcAllLabo);
    paintLaboSrc();
    LABO_BOUND = true;
  }
  loadLaboClean();
  reloadLaboPanes();
  icons();
}


// ----- stats.js V1 : renderMMCompare -----
function renderMMCompare(d) {
  if (!d || !d.length) {
    $("#mmCompare").innerHTML = `<div style="color:var(--text-3);font-size:13px;padding:8px">Renseigne l'onglet « MM » de tes trades (résultat R par mode) pour comparer les modes ici.</div>`;
    return;
  }
  const best = Math.max(...d.map(x => x.total));
  $("#mmCompare").innerHTML =
    `<div class="mmc-row mmc-head"><span>Mode</span><span>Total R</span><span>Win rate</span><span>Moyenne</span><span>Trades</span></div>` +
    d.map(x => `<div class="mmc-row ${x.total === best ? "best" : ""}">
      <span class="mmc-mode">${x.label}${x.total === best ? ' <i data-lucide="crown"></i>' : ""}</span>
      <span class="num ${cls(x.total)}">${fR(x.total)}</span>
      <span class="num">${x.winrate}%</span><span class="num">${x.avg}</span><span class="num">${x.n}</span></div>`).join("");
}

// ----- core.js V1 : ddCardHTML -----
const DD_RISKS = [1, 1.5, 2, 2.5, 3];      // risques de départ comparés (% du compte par trade)
function ddCardHTML(seq, scope) {
  if (!seq || seq.length < 5) return "";
  const eps = []; let eq = 0, peak = 0, dd = 0, start = 0;
  seq.forEach((r, i) => {
    eq += r;
    if (eq >= peak) { if (dd > 0) eps.push({ d: dd, len: i - start }); peak = eq; dd = 0; start = i + 1; }
    else dd = Math.max(dd, peak - eq);
  });
  const cur = dd > 0 ? { d: dd, len: seq.length - start } : null;
  if (cur) eps.push(cur);
  if (!eps.length) return "";
  const max = Math.max(...eps.map(e => e.d)), n = seq.length, N = eps.length;
  const rows = [];
  for (let k = 1; k <= Math.ceil(max); k++) {
    const hit = eps.filter(e => e.d >= k), c = hit.length;
    if (!c) break;
    const lenMax = Math.max(...hit.map(e => e.len));
    rows.push(`<div class="bt-yr-row" style="grid-template-columns:repeat(${6 + DD_RISKS.length},minmax(0,1fr))">
      <span class="bt-yr-y">≥ ${k} R</span><span>${c} fois</span>
      <span>${Math.round(100 * c / N)} %</span><span>1 fois / ${Math.round(n / c)} trades</span><span>${lenMax} trades</span>
      <span class="bt-yr-y">${(10 / k).toLocaleString("fr-FR", { maximumFractionDigits: 2 })} %</span>
      ${DD_RISKS.map(r => { const v = k * r; return `<span style="${v >= 10 ? "color:var(--loss);font-weight:700" : ""}">−${v.toLocaleString("fr-FR", { maximumFractionDigits: 1 })} %</span>`; }).join("")}</div>`);
  }
  const curTxt = cur ? ` · <b>en cours : −${cur.d.toFixed(1)} R</b> depuis ${cur.len} trade${cur.len > 1 ? "s" : ""}` : "";
  return `<div class="card" style="margin-top:12px"><div class="card-h"><i data-lucide="trending-down" style="color:var(--loss)"></i>Drawdowns : combien de fois, quelle probabilité
    <span class="labo-meta" style="margin-left:8px;font-weight:400">${N} drawdowns sur ${n} trades · max −${max.toFixed(1)} R${curTxt}</span></div>
    <div class="bt-yr-tbl">
      <div class="bt-yr-row bt-yr-head" style="grid-template-columns:repeat(${6 + DD_RISKS.length},minmax(0,1fr))"><span>Drawdown</span><span>Arrivé</span><span>% des drawdowns</span><span>Fréquence</span><span>Plus long (trades)</span><span>Risque/trade pour −10 %</span>${DD_RISKS.map(r => `<span>À ${r.toLocaleString("fr-FR")} %</span>`).join("")}</div>
      ${rows.join("")}
    </div>
    <div class="lab-note" style="margin-top:8px">Un drawdown = la baisse entre un plus haut de ta courbe (R cumulés, ordre chronologique) et le plus haut suivant. <b>% des drawdowns</b> = quand tu entres en drawdown, la probabilité qu'il atteigne ce niveau. <b>Fréquence</b> = en moyenne 1 drawdown de ce niveau tous les N trades. <b>Risque/trade pour −10 %</b> = le risque par trade avec lequel ce drawdown te coûterait 10 % du compte (10 % ÷ nombre de R). <b>À 1 % … 3 %</b> = ce que ce drawdown te coûte en % du compte avec ce risque par trade (en rouge à partir de −10 %). ${scope || ""}</div></div>`;
}

// ======================= fin du code de la V1 — raccords V2 =======================
// « Réaction aux niveaux » (V2) : un onglet de plus dans le menu du Labo
LABO_SIDE.push(["Niveaux", [["rx", "Réaction aux niveaux", true]]]);
LABO_LOADERS.rx = () => { if (window.chargerReactions) window.chargerReactions(); };
let LUCIDE = null;
function chargerIcones() {          // icônes de la V1 (lucide) : chargées une fois, seulement si internet répond
  if (window.lucide || LUCIDE) return;
  LUCIDE = document.createElement("script");
  LUCIDE.src = "https://unpkg.com/lucide@0.460.0/dist/umd/lucide.min.js";
  LUCIDE.onload = icons; document.head.append(LUCIDE);
}
window.chargerLaboV1 = () => {
  chargerIcones();
  $$("#view-labo .take-slot").forEach(s => { s.innerHTML = takeSegHTML(); });
  loadLabo();
};
// la page a pu s'ouvrir directement sur #labo avant que ce fichier soit chargé
if ((location.hash || "").split("/")[0] === "#labo") window.chargerLaboV1();
})();
