function tvBookmarklet(basketIn) {
  // Desk V2 : en plus de la V1, lit l'OB (rectangle ou 2 lignes horizontales) -> champ « ob » {haut, bas, source}
  // PANIER : chaque clic ajoute la capture du graphique (+ les niveaux de l'outil Position s'il y en a un)
  // au panier du trade en cours, et recopie TOUT le panier dans le presse-papier (un seul texte JSON,
  // images en data:URL). Un seul « Coller depuis TradingView » dans le desk = niveaux + toutes les captures.
  // Nouveau panier si : autre paire, autre outil Position (entrée/heure différentes), ou 30 min sans clic.
  // Extension : panier gardé par l'extension (basketIn / valeur renvoyée) ; favori : sessionStorage.
  const fromBm = basketIn === undefined;
  const say = (msg, bad) => {           // petit message dans la page (au lieu d'une alerte bloquante)
    try {
      const el = document.createElement("div");
      el.textContent = msg;
      el.style.cssText = "position:fixed;z-index:2147483647;top:16px;left:50%;transform:translateX(-50%);padding:10px 16px;border-radius:8px;font:600 13px system-ui;color:#fff;box-shadow:0 4px 16px rgba(0,0,0,.35);white-space:pre-line;max-width:440px;line-height:1.4;background:" + (bad ? "#c0392b" : "#1e8e5a");
      document.body.appendChild(el); setTimeout(() => el.remove(), bad ? 5000 : 3000);
    } catch (e) { alert(msg); }
  };
  const shot = async () => {
    try {
      const api = window.TradingViewApi;
      const cv = await (api.takeClientScreenshot ? api.takeClientScreenshot() : api.activeChart().takeClientScreenshot());
      return cv.toDataURL("image/png");
    } catch (e) { return null; }
  };
  // Couleur d'un dessin (Tim 06/12, Baptiste 10/12) : noire / blanche (blanc PUR #FFFFFF, 1re case de la palette) /
  // presque (le blanc juste à droite dans la palette TradingView : à l'œil pareil, mais pas #FFFFFF) / rouge, sinon null
  const couleurDe = sh => { try { const p = sh.getProperties() || {}; return p.linecolor || p.lineColor || p.color || (p.line && p.line.color) || null; } catch (e) { return null; } };
  const rgbDe = c => {
    const x = String(c || "").trim().toLowerCase(); let m;
    if ((m = x.match(/^#([0-9a-f]{6})([0-9a-f]{2})?$/))) return [0, 2, 4].map(i => parseInt(m[1].substr(i, 2), 16));
    if ((m = x.match(/^#([0-9a-f]{3})$/))) return [...m[1]].map(h => parseInt(h + h, 16));
    if ((m = x.match(/rgba?\(([^)]+)\)/))) return m[1].split(",").slice(0, 3).map(v => parseFloat(v));
    return null;
  };
  const couleur = c => {
    const v = rgbDe(c); if (!v) return null;
    const [R, G, B] = v, hi = Math.max(R, G, B), lo = Math.min(R, G, B);
    if (hi - lo < 45) return hi < 110 ? "noire" : lo >= 254 ? "blanche" : lo >= 180 ? "presque" : null;   // noir, blanc pur, presque blanc
    if (R > 150 && R - Math.max(G, B) > 120) return "rouge";                         // l'orange n'est PAS du rouge
    return null;
  };
  // Tendance du setup (Baptiste 10/12) : verticale de FOND = noire OU blanc pur ; verticale de NOUVEAU DÉPART = le blanc
  // juste à droite dans la palette (presque blanc) OU rouge ; gros CHoCH = lignes de tendance ROUGES entre le fond et l'entrée.
  // Clés envoyées au desk inchangées : noire = fond, rouge = nouveau départ.
  const lireTendance = (L, lv) => {
    const te = lv && lv.time ? Number(lv.time) : L.fib ? Math.max(L.fib.p1.t, L.fib.p2.t) : null;
    const avant = t => te == null || (t <= te && t >= te - 180 * 86400);
    const proche = cs => (L.verts || []).filter(v => cs.includes(v.coul) && avant(v.t)).sort((a, b) => b.t - a.t)[0] || null;
    const n = proche(["noire", "blanche"]), ro = proche(["presque", "rouge"]);
    const chochs = (L.segs || []).filter(x => { const f = Math.max(x.t1, x.t2); return avant(f) && (!n || f >= n.t); })
      .sort((a, b) => Math.max(a.t1, a.t2) - Math.max(b.t1, b.t2));
    const inconnues = [...new Set((L.verts || []).filter(v => !v.coul).map(v => v.brut))];
    return { noire: n ? n.t : null, rouge: ro ? ro.t : null, chochs, entree: te, inconnues,
             fond_coul: n ? n.coul : null, depart_coul: ro ? ro.coul : null };
  };
  const levels = () => {                 // {symbol, tools:[{id,key,lv}], sel} ou {dbg}
    const dbg = { desk: "tv-debug", url: location.href };
    try {
      const api = window.TradingViewApi;
      if (!api) { dbg.err = "TradingViewApi introuvable (ouvre un graphique tradingview.com/chart)"; return { dbg }; }
      const ch = api.activeChart();
      const symbol = String(ch.symbol() || "").split(":").pop().replace(/[^A-Z0-9]/gi, "").toUpperCase();
      const all = ch.getAllShapes() || [];
      dbg.shapes = all.map(s => s.name);
      let selIds = [];
      try { selIds = (ch.selection().allSources() || []).map(String); } catch (e) {}
      let tick = null;
      try { const si = ch._chartWidget.model().mainSeries().symbolInfo(); tick = si.minmov / si.pricescale; } catch (e) {}
      if (!tick) tick = /JPY/.test(symbol) ? 0.001 : 0.00001;
      const r = x => Number(Number(x).toFixed(6));
      const tools = [];
      for (const s of all.filter(s => /position|risk/i.test(s.name || ""))) {
        try {
          const sh = ch.getShapeById(s.id);
          const pts = sh.getPoints() || [];
          const pr = (sh.getProperties && sh.getProperties()) || {};
          const dir = /short/i.test(s.name) ? "short" : "long";
          let entry = pts[0] && pts[0].price, stop = null, tp = null;
          try {                                   // méthodes internes de l'outil (prix exacts)
            const src = sh._source || sh._lineDataSource;
            if (src && src.stopPrice) { stop = src.stopPrice(); tp = src.profitPrice(); if (src.entryPrice) entry = src.entryPrice(); }
          } catch (e) {}
          if (stop == null && pr.stopLevel != null) {   // sinon : niveaux en ticks × taille du tick
            const sg = dir === "long" ? 1 : -1;
            stop = entry - sg * pr.stopLevel * tick;
            tp = entry + sg * pr.profitLevel * tick;
          }
          if (entry == null || stop == null || tp == null) { dbg.err = "prix de l'outil illisibles"; dbg.props = pr; dbg.points = pts; continue; }
          const lv = { symbol, dir, entry: r(entry), stop: r(stop), tp: r(tp), time: pts[0] && pts[0].time };
          tools.push({ id: String(s.id), key: [symbol, dir, lv.entry, lv.time].join("|"), lv });
        } catch (e) { dbg.err = String(e && e.message || e); }
      }
      // OB : rectangles (zone haut/bas) et lignes horizontales (ligne, demi-droite, segment à plat)
      const zones = [], lignes = [], verts = [], segs = [];
      for (const s of all) {
        const nom = String(s.name || "").toLowerCase();
        try {
          if (/vertical/.test(nom)) {                     // ligne verticale : noire / blanc pur = fond, presque blanc / rouge = nouveau départ
            const sh = ch.getShapeById(s.id), pts = sh.getPoints() || [];
            if (!pts.length) continue;
            const c = couleurDe(sh);
            verts.push({ t: Number(pts[0].time) || 0, coul: couleur(c), brut: String(c || "?") });
            continue;
          }
          if (/trend_line/.test(nom)) {                    // ligne de tendance ROUGE = gros CHoCH (jamais un niveau d'OB) — Baptiste 10/12
            const sh = ch.getShapeById(s.id), pts = sh.getPoints() || [];
            if (pts.length >= 2 && couleur(couleurDe(sh)) === "rouge") {
              segs.push({ t1: Number(pts[0].time) || 0, p1: r(pts[0].price), t2: Number(pts[1].time) || 0, p2: r(pts[1].price) });
              continue;
            }
          }
          if (/rectangle/.test(nom)) {
            const pts = ch.getShapeById(s.id).getPoints() || [];
            if (pts.length < 2) continue;
            const px = pts.map(p => Number(p.price)), tm = pts.map(p => Number(p.time) || 0);
            zones.push({ id: String(s.id), haut: r(Math.max(...px)), bas: r(Math.min(...px)),
                         t1: Math.min(...tm), t2: Math.max(...tm), sel: selIds.includes(String(s.id)) });
          } else if (/horizontal_line|horizontal_ray|trend_line|^ray$|extended/.test(nom)) {
            const pts = ch.getShapeById(s.id).getPoints() || [];
            if (!pts.length) continue;
            const px = pts.map(p => Number(p.price));
            if (Math.max(...px) - Math.min(...px) > tick * 2) continue;          // ligne en biais : pas un niveau
            lignes.push({ id: String(s.id), prix: r(px[0]), t: Number(pts[0].time) || 0, sel: selIds.includes(String(s.id)) });
          }
        } catch (e) {}
      }
      // Fibo retracement : ses 2 points (le sélectionné, sinon le dernier tracé)
      const fibs = [];
      for (const s of all.filter(s => /fib_retracement/i.test(s.name || ""))) {
        try {
          const pts = ch.getShapeById(s.id).getPoints() || [];
          if (pts.length >= 2) fibs.push({ id: String(s.id), p1: { t: Number(pts[0].time), px: Number(pts[0].price) },
                                           p2: { t: Number(pts[1].time), px: Number(pts[1].price) }, sel: selIds.includes(String(s.id)) });
        } catch (e) {}
      }
      const fib = fibs.find(f => f.sel) || fibs[fibs.length - 1] || null;
      let ut = ""; try { ut = String(ch.resolution()); } catch (e) {}
      const sel = tools.find(t => selIds.includes(t.id));
      return { symbol, tools, sel, zones, lignes, verts, segs, fib, ut, tick, ch, dbg };
    } catch (e) { dbg.err = String(e && e.message || e); return { dbg }; }
  };
  // OB du trade : rectangle (ou 2 lignes) sélectionné, sinon celui le plus près de l'entrée / du stop
  // (à égalité : le plus proche dans le temps de l'outil Position). Sans outil : le plus récent.
  const trouverOB = (L, lv) => {
    const zones = L.zones || [], lignes = L.lignes || [];
    const dist = (bas, haut, x) => x == null ? 0 : x < bas ? bas - x : x > haut ? x - haut : 0;
    const proche = (bas, haut) => lv ? Math.min(dist(bas, haut, lv.entry), dist(bas, haut, lv.stop)) : 0;
    const quand = t => lv && lv.time ? Math.abs(t - lv.time) : -t;
    const z = zones.find(z => z.sel) ||
      zones.slice().sort((a, b) => proche(a.bas, a.haut) - proche(b.bas, b.haut) || quand(a.t2) - quand(b.t2))[0];
    if (z) return { haut: z.haut, bas: z.bas, source: "rectangle", debut: z.t1 || null, fin: z.t2 || null };
    let deux = lignes.filter(l => l.sel);
    if (deux.length < 2) {
      const ref = lv ? lv.entry : null;
      deux = ref == null ? lignes.slice().sort((a, b) => b.t - a.t).slice(0, 2)
                         : lignes.slice().sort((a, b) => Math.abs(a.prix - ref) - Math.abs(b.prix - ref)).slice(0, 2);
    }
    if (deux.length < 2) return null;
    const p = deux.slice(0, 2).map(l => l.prix);
    return { haut: Math.max(...p), bas: Math.min(...p), source: "lignes", debut: null, fin: null };
  };
  // Bougies du graphique : [{t, o, h, l, c}] (heure UTC en secondes), lues dans TradingView
  const bougies = async ch => {
    const out = [];
    try {                                                  // 1) export officiel du graphique
      const ex = await ch.exportData({ includeTime: true, includeSeries: true, includedStudies: [] });
      const sc = (ex.schema || []).map(x => String(x.type === "time" ? "time" : (x.plotTitle || x.sourceTitle || "")).toLowerCase());
      const i = k => sc.findIndex(x => x === k);
      const it = i("time"), io = i("open"), ih = i("high"), il = i("low"), ic = i("close");
      if (it >= 0 && io >= 0) for (const r of ex.data || []) out.push({ t: +r[it], o: +r[io], h: +r[ih], l: +r[il], c: +r[ic] });
    } catch (e) {}
    if (out.length) return out;
    try {                                                  // 2) données internes de la série
      const b = ch._chartWidget.model().mainSeries().bars();
      for (let k = b.firstIndex(); k <= b.lastIndex(); k++) {
        const v = b.valueAt(k);
        if (v) out.push({ t: +v[0], o: +v[1], h: +v[2], l: +v[3], c: +v[4] });
      }
    } catch (e) {}
    return out;
  };
  // Les 7 zones à mesurer pour le backtest. Achat : jambe = bas -> haut, bougies « contre » = baissières.
  // Vente : tout est inversé (bougies haussières, niveaux mesurés depuis le bas).
  // ut = "M15", "H1"… : ne calcule que les zones qui dépendent des bougies (OB 1 bougie + 4 OB du 0,618).
  // ut = null : seulement les zones communes à toutes les unités de temps (rectangle, niveaux 0,618 et 0,5).
  const calculerZones = (fib, dir, ob, bars, tick, ut, dur) => {
    dur = dur || 0;                                         // durée d'une bougie (s) : une bougie qui CONTIENT le début compte
    if (!fib) return { fibo: null, zones: [] };
    const r = x => Number(Number(x).toFixed(6));
    const lo = fib.p1.px < fib.p2.px ? fib.p1 : fib.p2, hi = fib.p1.px < fib.p2.px ? fib.p2 : fib.p1;
    const achat = dir ? dir === "long" : hi.t > lo.t;     // jambe haussière (bas puis haut) = on cherche un achat
    const amp = hi.px - lo.px;
    const niv = k => achat ? hi.px - k * amp : lo.px + k * amp;
    const n618 = niv(0.618), n50 = niv(0.5);
    const fibo = { sens: achat ? "achat" : "vente", haut: r(hi.px), bas: r(lo.px), n618: r(n618), n50: r(n50),
                   debut: Math.min(lo.t, hi.t), fin: Math.max(lo.t, hi.t) };
    const zones = [];
    const ajoute = (cle, nom, z, detail) => zones.push(Object.assign(z ? { cle, nom, haut: r(z.haut), bas: r(z.bas), detail: detail || "" }
                                                        : { cle, nom, haut: null, bas: null, detail: detail || "introuvable" }, ut ? { ut } : {}));
    if (!ut) {
      ajoute("ob_fibo", "OB Fibo classique", ob ? { haut: ob.haut, bas: ob.bas } : null, ob ? "ton rectangle" : "pas de rectangle");
      ajoute("niveau_618", "Niveau 0,618", { haut: n618, bas: n618 }, "ligne du Fibo");     // une ligne seule : haut = bas
      ajoute("niveau_50", "Niveau 0,5", { haut: n50, bas: n50 }, "ligne du Fibo");
      return { fibo, zones };
    }
    const jambe = bars.filter(b => b.t + dur > fibo.debut && b.t <= fibo.fin);
    const contre = b => achat ? b.c < b.o : b.c > b.o;     // bougie baissière (achat) / haussière (vente)
    const pour = b => achat ? b.c > b.o : b.c < b.o;
    const zoneDe = g => ({ haut: Math.max(...g.map(b => b.h)), bas: Math.min(...g.map(b => b.l)), n: g.length, t: g[0].t });
    // 2) OB 1 bougie : dernière bougie « contre » dans le rectangle (sinon : celle la plus proche du 0,618 dans la jambe)
    let une = null;
    if (ob && ob.debut != null) une = bars.filter(b => b.t + dur > ob.debut && b.t <= (ob.fin || ob.debut) && contre(b)).pop() || null;
    if (!une) une = jambe.filter(contre).sort((a, b) => Math.abs((a.h + a.l) / 2 - n618) - Math.abs((b.h + b.l) / 2 - n618))[0] || null;
    ajoute("ob_1_bougie", "OB 1 bougie", une ? { haut: une.h, bas: une.l } : null,
           une ? (ob && ob.debut != null && une.t >= ob.debut ? "dernière bougie baissière du rectangle" : "bougie baissière la plus proche du 0,618").replace("baissière", achat ? "baissière" : "haussière") : "");
    // 3-4) groupes de bougies « contre » qui se suivent, dans la jambe
    const groupes = [];
    let g = [];
    for (const b of jambe) { if (contre(b)) g.push(b); else { if (g.length) groupes.push(zoneDe(g)); g = []; } }
    if (g.length) groupes.push(zoneDe(g));
    // 5-6) bases toutes couleurs : juste avant une bougie « pour » B qui clôture au-delà de tout le groupe,
    //      les bougies « contre » + les petites bougies « pour » (corps <= 1/3 de celui de B), 6 bougies max
    const bases = [];
    const corps = b => Math.abs(b.c - b.o);
    for (let k = 1; k < jambe.length; k++) {
      const B = jambe[k];
      if (!pour(B)) continue;
      const base = [];
      for (let j = k - 1; j >= 0 && base.length < 6; j--) {
        const b = jambe[j];
        if (!(contre(b) || corps(b) <= corps(B) / 3)) break;   // grosse bougie « pour » = fin de la base
        base.unshift(b);
      }
      if (!base.length) continue;
      const z = zoneDe(base);
      if (achat ? B.c > z.haut : B.c < z.bas) bases.push(z);
    }
    // la plus proche du 0,618 de chaque côté (côté = où est le milieu de la zone)
    const cote = (liste, dessus) => liste.filter(z => ((z.haut + z.bas) / 2 >= n618) === dessus)
      .sort((a, b) => Math.min(Math.abs(a.haut - n618), Math.abs(a.bas - n618)) - Math.min(Math.abs(b.haut - n618), Math.abs(b.bas - n618)))[0] || null;
    const txt = z => z ? `${z.n} bougie${z.n > 1 ? "s" : ""}` : "";
    const nomC = achat ? "baissier" : "haussier";
    let z;
    z = cote(groupes, true);  ajoute("ob_contre_dessus", `OB ${nomC} au-dessus du 0,618`, z, txt(z));
    z = cote(groupes, false); ajoute("ob_contre_dessous", `OB ${nomC} en dessous du 0,618`, z, txt(z));
    z = cote(bases, true);    ajoute("ob_base_dessus", "OB toutes couleurs au-dessus du 0,618", z, txt(z));
    z = cote(bases, false);   ajoute("ob_base_dessous", "OB toutes couleurs en dessous du 0,618", z, txt(z));
    if (!jambe.length) zones.forEach(x => { if (x.haut == null) x.detail = "bougies illisibles"; });
    return { fibo, zones };
  };
  // Unité de temps du graphique : "15" -> M15, "60" -> H1, "240" -> H4, "D" -> D1 (on ne change JAMAIS l'UT du graphique)
  const nomUT = res => {
    const u = String(res || "").toUpperCase();
    if (/^\d+$/.test(u)) { const m = +u; return m < 60 ? "M" + m : m % 1440 === 0 ? "D" + m / 1440 : "H" + m / 60; }
    return u.includes("W") ? "W1" : u.includes("M") ? "MN" : "D1";
  };
  const dureeUT = res => { const u = String(res || "").toUpperCase(); return /^\d+$/.test(u) ? +u * 60 : u.includes("W") ? 604800 : 86400; };
  const attendre = ms => new Promise(r => setTimeout(r, ms));
  const changerUT = (ch, u) => new Promise(res => {      // change l'UT et attend les bougies (5 s max)
    let fini = false; const ok = () => { if (!fini) { fini = true; res(); } };
    try { const p = ch.setResolution(u, ok); if (p && p.then) p.then(ok, ok); } catch (e) { ok(); }
    setTimeout(ok, 5000);
  });
  // Cadrage de chaque UT autour du 0 du Fibo (Tim 06/12) : jours AVANT / APRÈS le 0. Ton UT : ton cadrage, pas touché.
  const JOUR = 86400;
  const CADRES = [["15", 2, 2], ["60", 9, 2], ["120", 13, 2], ["240", 41, 4]];   // M15, H1, H2, H4
  const echellePrix = ch => { try { return ch.getPanes()[0].getMainSourcePriceScale(); } catch (e) { return null; } };
  // Cadrage : sur TradingView.com, setVisibleRange n'existe pas (« Not implemented », testé 06/12). On cadre donc
  // en bougies : espacement = largeur / nb de bougies voulues, décalage à droite = position de la dernière voulue.
  const serie = ch => ch._chartWidget.model().mainSeries().bars();
  const tPremier = ch => { try { const b = serie(ch), v = b.valueAt(b.firstIndex()); return v ? +v[0] : null; } catch (e) { return null; } };
  const indexA = (ch, t) => {                            // index de la dernière bougie <= t
    const b = serie(ch); let best = null;
    for (let i = b.firstIndex(); i <= b.lastIndex(); i++) { const v = b.valueAt(i); if (!v) continue; if (+v[0] <= t) best = i; else break; }
    return best;
  };
  const cadrer = async (ch, from, to) => {               // période + échelle des prix sur les bougies visibles
    try {
      for (let k = 0; k < 20 && (tPremier(ch) || 0) > from; k++) {   // historique pas encore chargé : on le demande
        try { ch._chartWidget.model().timeScale().requestMoreHistoryPoints(300); } catch (e) { break; }
        await attendre(300);
      }
      const ts = ch.getTimeScale(), b = serie(ch), der = b.lastIndex();
      const iF0 = indexA(ch, from), iF = iF0 != null ? iF0 : b.firstIndex();
      const iT0 = indexA(ch, to), iT = Math.min(iT0 != null ? iT0 : der, der);
      ts.setBarSpacing(ts.width() / Math.max(10, iT - iF + 3));
      await attendre(60);
      ts.setRightOffset(iT - der + 2);                    // négatif = recule dans l'historique
    } catch (e) {}
    const ps = echellePrix(ch);
    try { if (ps) ps.setAutoScale(true); } catch (e) {}
    await attendre(250);                                 // le temps que le graphique se redessine
  };
  const capturesUT = async (L, lv) => {
    const ch = L.ch, shots = [];
    let m15 = [];
    const cur = String(L.ut || "");
    let bs0 = null, ro0 = null; try { const ts = ch.getTimeScale(); bs0 = ts.barSpacing(); ro0 = ts.rightOffset(); } catch (e) {}
    const ps0 = echellePrix(ch);
    let auto0 = null, prix0 = null;
    try { if (ps0) { auto0 = ps0.isAutoScale(); prix0 = ps0.getVisiblePriceRange(); } } catch (e) {}
    const img0 = await shot();
    if (img0) shots.push({ ut: nomUT(cur), data: img0 });
    if (cur === "15") { try { m15 = await bougies(ch); } catch (e) {} }
    // ancre = le 0 du Fibo (son point le plus récent), sinon l'heure de l'outil Position
    const zero = L.fib ? Math.max(L.fib.p1.t, L.fib.p2.t) : lv && lv.time ? Number(lv.time) : null;
    let change = false;
    try {
      for (const [u, avant, apres] of CADRES) {
        if (u === cur) continue;
        change = true;
        await changerUT(ch, u);
        await attendre(150);
        if (zero) await cadrer(ch, zero - avant * JOUR, zero + apres * JOUR);
        else await attendre(250);
        const img = await shot();
        if (img) shots.push({ ut: nomUT(u), data: img });
        if (u === "15") { try { m15 = await bougies(ch); } catch (e) {} }
      }
    } catch (e) {}
    if (change && cur) {                                    // on remet ton UT, ton zoom et ton échelle de prix
      try { await changerUT(ch, cur); } catch (e) {}
      await attendre(150);
      try { const ts = ch.getTimeScale(); if (bs0) ts.setBarSpacing(bs0); if (ro0 != null) ts.setRightOffset(ro0); } catch (e) {}
      const ps = echellePrix(ch);
      try {
        if (ps && auto0 === false && prix0) { ps.setAutoScale(false); ps.setVisiblePriceRange(prix0); }
        else if (ps && auto0 === true) ps.setAutoScale(true);
      } catch (e) {}
    }
    return { shots, m15 };
  };
  const run = async () => {
    let basket = basketIn;
    if (fromBm) { try { basket = JSON.parse(sessionStorage.getItem("deskTvBasket") || "null"); } catch (e) { basket = null; } }
    const L = levels();
    if (!L.symbol) {                         // TradingView illisible : diagnostic
      try { await navigator.clipboard.writeText(JSON.stringify(L.dbg)); } catch (e) {}
      say("Échec : " + L.dbg.err + "\nUn diagnostic a été copié : colle-le à Claude.", true);
      return basket || null;
    }
    // Plusieurs outils Position peuvent rester sur le graphique (anciens trades). Le panier retient TOUS
    // ceux déjà vus (id + niveaux) : seul un outil JAMAIS vu = nouveau trade = nouveau panier.
    // Sinon on garde l'outil du panier (relu à chaque clic : s'il est déplacé, les niveaux suivent).
    const now = Date.now();
    const seen = new Set(basket && basket.seen || []);
    const fresh = L.tools.filter(t => !seen.has(t.id) && !seen.has(t.key));
    // même outil DÉPLACÉ sur un autre moment (> 4 h) = réutilisé pour un nouveau trade
    const cur = basket && L.tools.find(t => t.id === basket.tool);
    if (cur && basket.lv && cur.lv.time && basket.lv.time && Math.abs(cur.lv.time - basket.lv.time) > 4 * 3600 && !fresh.includes(cur)) fresh.push(cur);
    let isNew = false;
    if (!basket || basket.symbol !== L.symbol || now - (basket.at || 0) > 30 * 60 * 1000 || fresh.length) {
      // shots d'un panier SANS outil (captures faites avant de tracer l'outil) : gardées pour ce trade
      const keep = basket && !basket.lv && basket.symbol === L.symbol && now - (basket.at || 0) <= 30 * 60 * 1000 ? basket.shots : [];
      basket = { symbol: L.symbol, tool: "", key: "", lv: null, shots: keep.slice(), seen: [...seen] };
      isNew = true;
    }
    let tool = null;
    if (isNew) tool = (L.sel && fresh.includes(L.sel) ? L.sel : null) || fresh[fresh.length - 1] || (!basket.seen.length ? (L.sel || L.tools[L.tools.length - 1]) : null);
    else tool = L.tools.find(t => t.id === basket.tool) || L.tools.find(t => t.key === basket.key) || null;
    if (!tool && !basket.lv && !isNew) tool = L.sel || null;     // panier sans outil : on prend celui sélectionné
    if (tool) { basket.lv = tool.lv; basket.tool = tool.id; basket.key = tool.key; }
    basket.ob = trouverOB(L, basket.lv) || basket.ob || null;   // relu à chaque clic (OB déplacé = suivi)
    try {                                                         // Fibo + zones communes (rectangle, 0,618, 0,5)
      const C = calculerZones(L.fib, basket.lv && basket.lv.dir, basket.ob, [], L.tick, null);  // les OB M15 : calculés par le desk (bougies MT5)
      basket.fibo = C.fibo; basket.zones = C.zones; basket.ut = L.ut;
    } catch (e) { basket.fibo = null; basket.zones = []; }
    // Captures multi-UT (Tim 06/12) : l'UT du graphique + M15 / H1 / H2 / H4. L'extension bascule vite sur
    // chaque UT, cadre le setup, capture, puis remet TON UT et TON zoom (rien ne reste changé).
    const multi = await capturesUT(L, basket.lv);
    // Bougies M15 de TradingView autour du Fibo (24 h avant le 1 -> le 0), pour que le desk calcule les OB sur
    // les MÊMES bougies que ton graphique : lues en M15 (ton UT ou pendant la bascule).
    basket.bougies = [];
    try {
      if (L.fib && multi.m15.length) {
        const t1 = Math.min(L.fib.p1.t, L.fib.p2.t), t2 = Math.max(L.fib.p1.t, L.fib.p2.t);
        basket.bougies = multi.m15.filter(b => b.t >= t1 - 86400 && b.t <= t2 + 900).map(b => [b.t, b.o, b.h, b.l, b.c]);
      }
    } catch (e) { basket.bougies = []; }
    basket.seen = [...new Set([...(basket.seen || []), ...L.tools.flatMap(t => [t.id, t.key])])];
    const img = multi.shots.length ? multi.shots[0].data : null;
    basket.shots = multi.shots;   // 1 clic = toutes les UT : on REMPLACE les captures, plus d'accumulation entre les clics (Tim 06/12)
    basket.at = now;
    basket.tendance = lireTendance(L, basket.lv);
    const out = Object.assign({ desk: "tv", v: 3, symbol: basket.symbol }, basket.lv || {}, { tendance: basket.tendance, ob: basket.ob || null, ut: basket.ut || "", fibo: basket.fibo || null, zones: basket.zones || [], bougies: basket.bougies || [], shots: basket.shots });
    let ok = true;
    try { await navigator.clipboard.writeText(JSON.stringify(out)); } catch (e) { ok = false; }
    if (fromBm) { try { sessionStorage.setItem("deskTvBasket", JSON.stringify(basket)); } catch (e) {} }
    const n = basket.shots.length;
    // message court (2 lignes) : l'essentiel, le détail est dans le desk
    const sens = basket.lv ? (basket.lv.dir === "long" ? "achat" : "vente") : "";
    const quoi = [sens, basket.fibo ? "Fibo ✓" : "pas de Fibo", basket.fibo ? (basket.bougies.length ? "bougies M15 ✓" : "bougies MT5") : ""].filter(Boolean).join(" · ");
    const T = basket.tendance, jours = t => T.entree ? Math.round((T.entree - t) / 86400) : "?";
    const NOM_C = {noire: "noire", blanche: "blanc pur", presque: "presque blanc", rouge: "rouge"};
    const tend = (T.noire ? `Fond ${jours(T.noire)} j (${NOM_C[T.fond_coul] || "?"})` : "⚠ pas de verticale de fond (noire ou blanc pur)")
      + (T.rouge ? ` · départ ${jours(T.rouge)} j (${NOM_C[T.depart_coul] || "?"})` : "")
      + ` · ${T.chochs.length} gros CHoCH` + (T.inconnues.length ? ` · couleur non reconnue : ${T.inconnues.join(", ")}` : "");
    if (!ok) say("Copie refusée : clique dans le graphique puis réessaie.", true);
    else say(`📋 ${basket.symbol} · ${quoi} · ${n} capture${n > 1 ? "s" : ""}${img ? " (" + multi.shots.map(x => x.ut).join(" ") + ")" : " (capture impossible)"}
${tend}
Colle dans le desk V2`, !T.noire);
    return basket;
  };
  return run();
}


// Panier (captures + niveaux + OB du trade en cours) gardé ici entre les clics ; nombre de captures sur l'icône.
const badge = b => {
  const n = b && b.shots ? b.shots.length : 0;
  chrome.action.setBadgeText({ text: n ? String(n) : "" });
  chrome.action.setBadgeBackgroundColor({ color: "#1e8e5a" });   // pastille verte (nb de captures)
};
chrome.action.onClicked.addListener(async tab => {
  const { basket } = await chrome.storage.local.get("basket");
  const [res] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, world: "MAIN", func: tvBookmarklet, args: [basket || null] });
  if (res && res.result !== undefined) { await chrome.storage.local.set({ basket: res.result }); badge(res.result); }
});
chrome.runtime.onInstalled.addListener(() => {
  chrome.contextMenus.create({ id: "clear", title: "Vider le panier (nouveau trade)", contexts: ["action"] });
});
chrome.contextMenus.onClicked.addListener(async info => {
  if (info.menuItemId === "clear") { await chrome.storage.local.remove("basket"); badge(null); }
});
chrome.runtime.onStartup.addListener(async () => badge((await chrome.storage.local.get("basket")).basket));
