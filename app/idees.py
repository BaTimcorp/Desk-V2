# -*- coding: utf-8 -*-
"""Onglet « Idée de trade » = l'ancien onglet « Suivi du trade » de la V1 (trade_follow.py + suivi.js), repris tel quel.

  - Préparer un trade : lots au pas le plus proche du risque visé, perte au SL / gain au TP, frais (spread actuel
    + commission) en part du SL, et le plan si on entrait maintenant. « Garder cette idée » la range dans la liste.
  - Idées en attente : idées gardées (table `idees`, par profil) + ordres en attente sur MT5, chacune avec son plan.
  - Positions en cours : positions MT5 ouvertes + leur plan d'action chiffré en PRIX DE BASCULE.
  - Onglet Trading : bouton « Depuis une idée » qui remplit l'ordre avec une idée gardée (rien n'est envoyé seul).

Règles de gestion (V1, validées par Tim le 2026-09-29, mèches refaites sur les ticks FTMO le 2026-11-10) :
  - News de JOUR (7h-clôture), toutes couleurs, paire + USD : décision 10 min avant. TENIR si le prix est au-delà du
    PRIX DE BASCULE = stop ± coussin requis de cette news (mèche FTMO réelle, base V1 `marche/news_hold.db`,
    survie = meta « survie », côté short spread compris), sinon FERMER.
  - News de NUIT (clôture-7h) : FERMER à la clôture du soir, sans condition.
  - Nuit sans news : ROLLOVER → tenir si le prix est au-delà du prix de bascule à 85 % (`marche/rollover.db`).
  - Coupes obligatoires : mercredi 22h (triple swap) et vendredi à la clôture (week-end).
Bases V1 lues en LECTURE SEULE via une copie (marche.base), comme Danger news / Rollover.
"""
import re
import time as _time
from datetime import datetime, timedelta, time

from . import annonces, coussin, marche, stockage

NEWS_MARGIN_MIN = 10
WED_CLOSE = time(22, 0)        # Tim 20/12/2026 : clôture du mercredi à 22h (avant : 21h)
NIGHT_END = time(7, 0)
COMMISSION_PIPS = 0.7          # comme la V1 (telegram_alerts.COMMISSION_PIPS)
COST_MAX_SHARE = 0.15          # frais max = 15 % du SL (seuil de Tim, 2026-11-08)
_IMPACT = {"forte": 3, "moyenne": 2, "faible": 1}


# ------------------------------------------------------------------ outils
def norm_title(t):
    t = re.sub(r"\([^)]*\)", " ", (t or "").lower())
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9/]", " ", t)).strip()


def pip_of(pair):
    return 0.01 if "JPY" in (pair or "").upper() else 0.0001


def digits_of(pair):
    return 3 if "JPY" in (pair or "").upper() else 5


def maintenant():
    return marche.paris(_time.time()).replace(second=0, microsecond=0)


def cloture(config):
    """Heure de clôture « jour » (réglage `cloture_jour` de config.json, 22:00 par défaut comme la V1)."""
    try:
        h, m = (config.get("cloture_jour") or "22:00").split(":")
        return time(int(h), int(m))
    except Exception:
        return time(22, 0)


def news_a_venir(pair, now=None):
    """Annonces à venir TOUTES COULEURS sur la paire + USD (heure de Paris), comme _upcoming_news_all de la V1."""
    curs = marche.devises_paire(pair)
    now = now or maintenant()
    data, _ = annonces.semaine()
    seen, out = set(), []
    for e in data or []:
        imp = _IMPACT.get(e.get("impact"))
        if not imp or e.get("devise") not in curs:
            continue
        if e.get("source") == "TradingView" and e.get("impact") == "faible":
            continue            # TradingView (semaine suivante) liste des centaines de petites lignes (enchères, maïs…) : Tim 05/12
        dt = marche.paris(e["t"])
        if dt <= now:
            continue
        key = (e["devise"], dt.isoformat(timespec="minutes"), norm_title(e.get("titre")))
        if key in seen:
            continue
        seen.add(key)
        out.append({"dt": dt, "currency": e["devise"], "title": e.get("titre") or "", "impact": imp})
    return out


# ------------------------------------------------------------------ plan d'action (trade_follow.timeline de la V1)
def _forced_cut(now, close):
    cands = []
    for wd, t in ((2, WED_CLOSE), (4, close)):
        d = datetime.combine(now.date() + timedelta(days=(wd - now.weekday()) % 7), t)
        if d <= now:
            d += timedelta(days=7)
        cands.append((d, f"mercredi {WED_CLOSE.hour}h (triple swap)" if wd == 2 else f"vendredi {t.hour}h (week-end)"))
    return min(cands)


def _hold_cols(conn):
    cols = {r[1] for r in conn.execute("PRAGMA table_info(wick)")}
    if "long_req" in cols:
        return "n,long_req,long_p95,short_req,short_p95,spread_p85", "ftmo"
    return "n,long_p50,long_p85,short_p50,short_p85,NULL", "histdata"


def _wick(conn, pair, currency, title, impact):
    if conn is None:
        return None
    sel, base = _hold_cols(conn)
    r = conn.execute(f"SELECT {sel} FROM wick WHERE pair=? AND currency=? AND title_norm=?",
                     (pair, currency, norm_title(title))).fetchone()
    v1 = None
    if r and r[0] >= 6:
        v1 = {"n": r[0], "src": "news", "base": base, "long": (r[1], r[2]), "short": (r[3], r[4]), "spread": r[5]}
    else:
        p = conn.execute(f"SELECT {sel} FROM wick_pool WHERE pair=? AND currency=? AND impact=?",
                         (pair, currency, impact or 1)).fetchone()
        if p:
            v1 = {"n": p[0], "src": "groupe", "base": base, "long": (p[1], p[2]), "short": (p[3], p[4]), "spread": p[5]}
    # mesure propre (coussin.py, 08/12) : sorties où une news plus forte tombait dans la fenêtre retirées
    try:
        c = coussin.lire(pair, currency, title, impact)
    except Exception:
        c = None
    if c and c.get("n", 0) >= coussin.MIN_N and c.get("long_req") is not None:
        return {"n": c["n"], "src": "propre", "base": "ftmo", "long": (c["long_req"], c["long_p95"]),
                "short": (c["short_req"], c["short_p95"]), "spread": c.get("spread_p85"),
                "polluees": c.get("polluees", 0), "total": c.get("total", 0), "causes": c.get("causes") or [],
                "pile": c.get("pile"), "surprise": c.get("surprise"),
                "v1": {"long": v1["long"][0], "short": v1["short"][0]} if v1 else None}
    if v1 and c:
        v1.update(polluees=c.get("polluees", 0), total=c.get("total", 0), causes=c.get("causes") or [])
    return v1


def timeline(pair, direction, stop, price, news, close, now=None, pip=None, nd=None):
    """Étapes à venir jusqu'à la sortie prévue, chacune avec son prix de bascule et le verdict au prix actuel.
    S'arrête à la 1re coupe certaine. news = [{dt: datetime Paris, currency, title, impact 1-3}]."""
    now = now or maintenant()
    pair = annonces.symbole_base(pair)
    sign = -1 if direction == "short" else 1
    pip, nd = pip or pip_of(pair), nd if nd is not None else digits_of(pair)
    side = "short" if sign < 0 else "long"
    cushion = sign * (price - stop) / pip if (price and stop) else None
    horizon, why = _forced_cut(now, close)
    is_night = lambda dt: dt.time() >= close or dt.time() < NIGHT_END
    news = sorted((n for n in news if now < n["dt"] <= horizon + timedelta(hours=9)), key=lambda n: n["dt"])
    steps = []

    def verdict_vs(pivot):
        if pivot is None or price is None:
            return "?"
        return "tenir" if sign * (price - pivot) > 0 else "fermer"

    conn = marche._ro("news_hold")
    try:
        try:
            survie = dict(conn.execute("SELECT key, value FROM meta").fetchall()).get("survie") if conn else None
        except Exception:
            survie = None
        by_min, nuit_w = {}, {}
        for n in news:
            if is_night(n["dt"]):                # news de nuit : sa mèche compte dans la décision de 22h (Tim 20/12)
                nuit_w[(n["dt"], n["currency"], n["title"])] = _wick(conn, pair, n["currency"], n["title"], n.get("impact"))
                continue
            if n["dt"] > horizon:
                continue
            by_min.setdefault(n["dt"], []).append((n, _wick(conn, pair, n["currency"], n["title"], n.get("impact"))))
    finally:
        if conn:
            conn.close()
    for dt, items in by_min.items():
        known = [(n, w) for n, w in items if w]
        worst = max(known, key=lambda x: x[1][side][0] or 0) if known else None
        req = worst[1][side][0] if worst else None
        pivot = round(stop + sign * req * pip, nd) if (req is not None and stop) else None
        steps.append({"at": (dt - timedelta(minutes=NEWS_MARGIN_MIN)).isoformat(timespec="minutes"),
                      "event_at": dt.isoformat(timespec="minutes"), "kind": "news",
                      "news": [{"currency": n["currency"], "title": n["title"], "impact": n.get("impact")} for n, _ in items],
                      "req_pips": req, "n": worst[1]["n"] if worst else 0, "src": worst[1]["src"] if worst else None,
                      "base": worst[1]["base"] if worst else None,
                      "survie": float(survie) if (survie and worst and worst[1]["base"] == "ftmo") else 0.5,
                      "spread_pips": worst[1]["spread"] if worst else None,
                      "polluees": worst[1].get("polluees") if worst else None,
                      "total": worst[1].get("total") if worst else None,
                      "causes": worst[1].get("causes") if worst else None,
                      "pile": worst[1].get("pile") if worst else None, "surprise": worst[1].get("surprise") if worst else None,
                      "req_v1": (worst[1].get("v1") or {}).get(side) if worst else None,
                      "pivot": pivot, "verdict": verdict_vs(pivot)})

    day0 = now.date() - timedelta(days=1)
    for k in range(9):
        start = datetime.combine(day0 + timedelta(days=k), close)
        end = start + timedelta(hours=9)
        if end <= now or start >= horizon or start <= now:
            continue
        in_night = [n for n in news if start < n["dt"] <= end]
        if in_night:
            # Tim 20/12 : tenir la nuit malgré la news SI le coussin couvre la pire mèche (rollover à 85 % ET chaque news).
            # Une news jamais mesurée ou un rollover inconnu = pas de prix de bascule = fermer à 22h.
            reqs = [marche.survive(pair, direction, cushion).get("req85")]
            for n in in_night:
                w = nuit_w.get((n["dt"], n["currency"], n["title"]))
                reqs.append(w[side][0] if w else None)
            req = None if any(r is None for r in reqs) else max(reqs)
            pivot = round(stop + sign * req * pip, nd) if (req is not None and stop) else None
            v = verdict_vs(pivot) if pivot is not None else "fermer"
            steps.append({"at": start.isoformat(timespec="minutes"), "kind": "night_news", "verdict": v,
                          "terminal": v != "tenir", "req_pips": req, "pivot": pivot,
                          "news": [{"currency": n["currency"], "title": n["title"], "impact": n.get("impact"),
                                    "event_at": n["dt"].isoformat(timespec="minutes")} for n in in_night]})
        else:
            r = marche.survive(pair, direction, cushion)
            req = r.get("req85")
            pivot = round(stop + sign * req * pip, nd) if (req is not None and stop) else None
            steps.append({"at": start.isoformat(timespec="minutes"), "kind": "rollover", "req_pips": req,
                          "n": r.get("n"), "survival": r.get("survival"), "pivot": pivot, "verdict": verdict_vs(pivot)})

    steps.append({"at": horizon.isoformat(timespec="minutes"), "kind": "forced", "why": why,
                  "verdict": "fermer", "terminal": True})
    steps.sort(key=lambda s: s["at"])
    out = []
    for s in steps:
        out.append(s)
        if s.get("terminal"):
            break
    return {"cushion_pips": None if cushion is None else round(cushion, 1), "steps": out}


# ------------------------------------------------------------------ taille et frais
def sizing(entry, stop, tp, risk, pip, per_pip_lot, lot_min=0.01, lot_step=0.01, lots=None):
    """Lots au pas le PLUS PROCHE du risque visé (perte au SL, hors commission) + gain au TP. `lots` = imposés (ordre posé)."""
    if not (entry and stop) or entry == stop or not per_pip_lot:
        return None
    stop_pips = abs(entry - stop) / pip
    per_lot = stop_pips * per_pip_lot
    if lots is None:
        lots = max(lot_min, round(round(risk / per_lot / lot_step) * lot_step, 2))
    out = {"stop_pips": round(stop_pips, 1), "lots": round(lots, 2), "loss_at_stop": round(lots * per_lot, 2),
           "step_amount": round(lot_step * per_lot, 2), "risk_target": risk}
    if tp and tp != entry:
        tp_pips = abs(tp - entry) / pip
        out.update({"tp_pips": round(tp_pips, 1), "gain_at_tp": round(lots * tp_pips * per_pip_lot, 2),
                    "rr": round(tp_pips / stop_pips, 2)})
    return out


def costs(sl_pips, spread_pips):
    max_spread = round(COST_MAX_SHARE * sl_pips - COMMISSION_PIPS, 2)
    out = {"sl_pips": round(sl_pips, 1), "max_spread": max_spread, "commission_pips": COMMISSION_PIPS,
           "spread": spread_pips, "share": None, "verdict": "unknown"}
    if spread_pips is not None and sl_pips:
        out["share"] = round((spread_pips + COMMISSION_PIPS) / sl_pips, 4)
        out["verdict"] = "bad" if spread_pips > max_spread else "ok" if spread_pips <= max_spread / 2 else "warn"
    return out


def apercu(symbole, entree, stop, tp, risque, close, mt5_infos=None, lots=None, devise="", now=None):
    """Préparer un trade : lots, perte/gain, frais, plan si on entrait maintenant. mt5_infos = ordres.infos() ou None."""
    i = mt5_infos or {}
    pair = annonces.symbole_base(symbole)
    direction = "long" if stop < entree else "short"
    pip = i.get("pip") or pip_of(pair)
    nd = i.get("digits") or digits_of(pair)
    per_pip_lot = (pip / i["tick_taille"] * i["tick_valeur"]) if (i.get("tick_taille") and i.get("tick_valeur")) else None
    z = sizing(entree, stop, tp, risque or 0, pip, per_pip_lot, i.get("lot_min") or 0.01, i.get("lot_pas") or 0.01, lots)
    spread = round((i["ask"] - i["bid"]) / pip, 2) if (i.get("ask") and i.get("bid")) else None
    c = costs(abs(entree - stop) / pip, spread)
    if z and per_pip_lot:
        c["commission_amount"] = round(z["lots"] * c["commission_pips"] * per_pip_lot, 2)
        c["spread_amount"] = round(z["lots"] * spread * per_pip_lot, 2) if spread is not None else None
    out = {"symbole": symbole, "pair": pair, "direction": direction, "devise": devise, "digits": nd,
           "sizing": z, "costs": c, **timeline(pair, direction, stop, entree, news_a_venir(pair, now), close, now, pip, nd)}
    if not z:
        out["sizing_error"] = "MT5 ne répond pas : lots impossibles à calculer (le plan reste valable)"
    return out


# ------------------------------------------------------------------ verdict du plan avant d'entrer (V1 : _entry_plan + _suivi_plan)
# Demande de Tim (03/12) : dans l'onglet Trading, « est-ce que je dois le prendre », toutes les règles du plan, comme la V1.
# Repris tel quel de la V1 (main.py _entry_plan / _suivi_plan, telegram_alerts SELL_MIN_SL / SELL_SHIFT) :
#   - heures : première entrée 7h, dernière 20h ; mer/ven pas de nouveau trade après 17h ; 12h30-13h30 = note ;
#   - pas d'entrée 3 h avant une clôture forcée : news qui ferait fermer AU PRIX D'ENTRÉE, rollover trop dangereux,
#     news dans la nuit, mercredi 22h / vendredi soir ;
#   - news majeure (CPI, NFP, taux) : pas d'entrée 3 h avant, même si le SL tient ; 1 h après une news rouge : attendre ;
#   - amplitude du jour ≥ 0,7 % : plus d'entrée de la journée ; une seule position par exposition (corrélée) ;
#   - ventes : seulement les grosses (SL ≥ minimum de la paire), décalage du spread sur 5 paires ; frais ≤ 15 % du SL.
ENTRY_BLOCK_HOURS = 3
PLAN_AMP_MAX = 0.7
MAJOR_NEWS = ("CPI", "Non-Farm", "Federal Funds Rate", "FOMC", "Rate Statement", "Cash Rate", "Official Bank Rate",
              "Main Refinancing Rate", "Policy Rate", "Overnight Rate", "Official Cash Rate", "Monetary Policy Statement")
SELL_MIN_SL = {"AUDCAD": 22, "AUDCHF": 16, "AUDJPY": 24, "AUDNZD": 19, "AUDUSD": 19, "CADCHF": 14, "CADJPY": 22,
               "CHFJPY": 42, "EURAUD": 47, "EURCAD": 35, "EURCHF": 16, "EURGBP": 16, "EURJPY": 32, "EURNZD": 48,
               "EURUSD": 26, "GBPAUD": 52, "GBPCAD": 36, "GBPCHF": 23, "GBPJPY": 53, "GBPNZD": 72, "GBPUSD": 37,
               "NZDCAD": 19, "NZDCHF": 12, "NZDJPY": 19, "NZDUSD": 20, "USDCAD": 20, "USDCHF": 19, "USDJPY": 37}
SELL_SHIFT = {"NZDCHF": 1.2, "CADCHF": 1.2, "NZDCAD": 1.4, "CADJPY": 1.4, "NZDJPY": 1.3}


def expo(symbol, direction):
    """Exposition devise : {base:+1, quote:-1} en long, inversé en short."""
    s = annonces.symbole_base(symbol)
    base, quote = s[:3], s[3:6]
    return {base: 1, quote: -1} if direction != "short" else {base: -1, quote: 1}


def _is_major(n):
    return n.get("impact") == 3 and any(k.lower() in (n.get("title") or "").lower() for k in MAJOR_NEWS)


def _news_recentes(pair, now):
    """Annonces de la paire + USD depuis 1 h (pour « 1 h après une news rouge »), toutes heures de Paris."""
    curs = marche.devises_paire(pair)
    data, _ = annonces.semaine()
    out = []
    for e in data or []:
        imp = _IMPACT.get(e.get("impact"))
        dt = marche.paris(e["t"])
        if imp and e.get("devise") in curs and now - timedelta(hours=1) < dt <= now:
            out.append({"dt": dt, "currency": e["devise"], "title": e.get("titre") or "", "impact": imp})
    return out


def plan_entree(sym, direction, entry, stop, close, now=None, amp=None, ouvertes=(), prises=()):
    """Règles d'entrée du plan pour une position pas encore prise (V1 _entry_plan). amp = amplitude du jour en %
    (None = MT5 sans réponse) ; ouvertes / prises = [(paire, sens)] des positions en cours et des trades du jour."""
    now = (now or maintenant()).replace(second=0, microsecond=0)
    sym = annonces.symbole_base(sym)
    day = now.date()
    if now.time() >= close:
        day += timedelta(days=1)
    while day.weekday() >= 5:
        day += timedelta(days=1)
    at = lambda h, m=0: datetime.combine(day, time(h, m))
    start = max(now, at(7))
    end = datetime.combine(day, close)
    pip = pip_of(sym)
    sl = abs(entry - stop) / pip
    H = timedelta(hours=ENTRY_BLOCK_HOURS)
    blocks, notes = [], []
    blocks.append((at(20), end, "après 20h : dernière entrée à 20h"))
    if day.weekday() in (2, 4):
        blocks.append((at(17), end, f"{'mercredi' if day.weekday() == 2 else 'vendredi'} après 17h : pas de nouveau trade"))
    if at(13, 30) > start:
        notes.append({"from": at(12, 30).isoformat(timespec="minutes"), "to": at(13, 30).isoformat(timespec="minutes"),
                      "text": "12h30-13h30 : seulement un setup magnifique, avec plus d'attention"})
    news = news_a_venir(sym, now)
    tl = timeline(sym, direction, stop, entry, news, close, now=start - timedelta(minutes=1))
    safe = []
    for st in tl.get("steps", []):
        t_at = datetime.fromisoformat(st["at"])
        if st["kind"] == "news":
            ev = datetime.fromisoformat(st["event_at"])
            if ev > end:
                continue
            label = " · ".join(f"{n['currency']} {n['title']}" for n in st["news"])
            if st["verdict"] == "fermer":
                why = (f"{label} à {ev:%Hh%M} te ferait fermer au prix d'entrée "
                       + (f"(coussin requis {st['req_pips']:g} pips, ton SL {sl:.1f} pips)" if st.get("req_pips") is not None
                          else "(news inconnue du desk : prudence)"))
                blocks.append((ev - H, ev, why))
            else:
                safe.append({"at": st["event_at"], "news": label, "req": st.get("req_pips")})
        elif st["kind"] in ("rollover", "night_news") and t_at.date() == day and st["verdict"] == "fermer":
            why = (("news pendant la nuit" + (f" (coussin requis {st['req_pips']:g} pips)" if st.get("req_pips") is not None
                                              else " jamais mesurée : prudence")) if st["kind"] == "night_news"
                   else f"rollover trop dangereux pour ton SL (coussin requis {st.get('req_pips')} pips)")
            blocks.append((t_at - H, t_at, f"{why} : fermeture à {t_at:%Hh%M} au prix d'entrée"))
        elif st["kind"] == "forced" and t_at.date() == day:
            blocks.append((t_at - H, t_at, f"clôture forcée {st.get('why')}"))
    major, red = {}, {}
    for n in news + _news_recentes(sym, now):
        if n["dt"].date() != day:
            continue
        if _is_major(n):
            major.setdefault(n["dt"], set()).add(f"{n['currency']} {n['title']}")
        if n.get("impact") == 3:
            red.setdefault(n["dt"], set()).add(f"{n['currency']} {n['title']}")
    for dt, lab in major.items():
        blocks.append((dt - H, dt, f"news majeure {' · '.join(sorted(lab))} à {dt:%Hh%M} : pas d'entrée avant, même si le SL tient"))
    for dt, lab in red.items():
        blocks.append((dt, dt + timedelta(hours=1), f"1 h après la news rouge {' · '.join(sorted(lab))} ({dt:%Hh%M}) : attendre le retour au calme"))
    cuts = sorted((max(a, start), min(b, end), w) for a, b, w in blocks if b > start and a < end)
    windows, cur = [], start
    for a, b, _ in cuts:
        if a > cur:
            windows.append((cur, a))
        cur = max(cur, b)
    if cur < end:
        windows.append((cur, end))
    windows = [(a, b) for a, b in windows if (b - a) >= timedelta(minutes=5)]
    checks, day_over, day_over_why = [], False, None
    mini = SELL_MIN_SL.get(sym)
    if direction == "short" and mini:
        if sl < mini:
            day_over, day_over_why = True, f"petite vente : SL {sl:.1f} pips, une vente seulement si SL ≥ {mini} pips sur {sym}"
            checks.append({"ok": False, "text": day_over_why})
        else:
            checks.append({"ok": True, "text": f"Grosse vente : SL {sl:.1f} pips ≥ {mini} pips"})
            if sym in SELL_SHIFT:
                s_ = SELL_SHIFT[sym]
                checks.append({"ok": True, "text": f"Vente {sym} : décale le SL de +{s_:g} pip et le TP de −{s_:g} pip (spread)"})
    if day == now.date():
        if amp is None:
            checks.append({"ok": None, "text": "Amplitude du jour : MT5 sans réponse, à vérifier"})
        elif amp >= PLAN_AMP_MAX:
            day_over, day_over_why = True, f"amplitude du jour {amp:.2f} % ≥ {PLAN_AMP_MAX} % : plus d'entrée aujourd'hui"
            checks.append({"ok": False, "text": day_over_why})
        else:
            checks.append({"ok": True, "text": f"Amplitude du jour {amp:.2f} % (max {PLAN_AMP_MAX} %)"})
        ex = expo(sym, direction)
        clash = sorted({f"{s} {'Short' if d == 'short' else 'Long'}" for s, d in list(ouvertes) + list(prises)
                        if (s, d) != (sym, direction) and any(c in ex and ex[c] == v for c, v in expo(s, d).items())})
        if clash:
            day_over, day_over_why = True, f"position corrélée déjà prise aujourd'hui ({', '.join(clash)}) : une seule par exposition"
            checks.append({"ok": False, "text": day_over_why})
        else:
            checks.append({"ok": True, "text": "Pas de position corrélée aujourd'hui"})
    in_now = day == now.date() and not day_over and any(a <= now < b for a, b in windows)
    now_why = day_over_why or next((w for a, b, w in cuts if a <= now < b), None)
    if day == now.date() and now < at(7):
        now_why = "avant 7h : première entrée à 7h"
    if day != now.date():
        now_why = f"séance terminée, prochaine séance le {day:%d/%m}"
    note_now = next((n["text"] for n in notes if n["from"] <= now.isoformat(timespec="minutes") < n["to"]), None)
    return {"day": day.isoformat(), "sl_pips": round(sl, 1), "now_ok": in_now, "now_why": now_why, "note_now": note_now,
            "day_over": day_over,
            "windows": [] if day_over else [{"from": a.isoformat(timespec="minutes"), "to": b.isoformat(timespec="minutes")}
                                            for a, b in windows],
            "blocks": [{"from": a.isoformat(timespec="minutes"), "to": b.isoformat(timespec="minutes"), "why": w}
                       for a, b, w in cuts],
            "notes": notes, "safe": safe, "checks": checks, "block_hours": ENTRY_BLOCK_HOURS}


def verdict_plan(sym, direction, entry, stop, close, spread=None, amp=None, ouvertes=(), prises=(), now=None):
    """« Je la prends ou non, maintenant » (V1 _suivi_plan) : plan d'entrée + frais (spread + commission ≤ 15 % du SL)."""
    pl = plan_entree(sym, direction, entry, stop, close, now, amp, ouvertes, prises)
    c = costs(abs(entry - stop) / pip_of(annonces.symbole_base(sym)), spread)
    bad, unknown = [], []
    if pl["day_over"] or not pl["now_ok"]:
        bad.append(pl["now_why"] or "hors des créneaux du plan")
    if c["verdict"] == "bad":
        bad.append(f"frais {100 * c['share']:.1f} % du SL (max {COST_MAX_SHARE * 100:.0f} %)".replace(".", ","))
    elif c["verdict"] == "unknown":
        unknown.append("frais")
    if any(ch["ok"] is None for ch in pl["checks"]):
        unknown.append("amplitude du jour")
    info = [ch["text"] for ch in pl["checks"] if ch["ok"] and "décale" in ch["text"]]
    if pl.get("note_now"):
        info.append(pl["note_now"])
    status = "bad" if bad else "unknown" if unknown else "ok"
    return {"status": status, "bad": bad, "unknown": unknown, "info": info, "entry": pl, "costs": c}


# ------------------------------------------------------------------ idées gardées (par profil)
def _db():
    db = stockage.connexion()
    db.execute("""CREATE TABLE IF NOT EXISTS idees(
        id INTEGER PRIMARY KEY AUTOINCREMENT, profil TEXT, cree_le TEXT,
        symbole TEXT, entree REAL, stop REAL, tp REAL, risque REAL,
        ob TEXT DEFAULT '')""")
    colonne_risques(db)
    return db


def colonne_risques(db):
    """Risques de l'idée (« 150;1500 ») : plusieurs risques pour ne pas tout recalculer (demande de Tim 05/12)."""
    if "risques" not in [r[1] for r in db.execute("PRAGMA table_info(idees)")]:
        db.execute("ALTER TABLE idees ADD COLUMN risques TEXT DEFAULT ''")


def risques_de(x):
    """Liste des risques d'une idée (au moins son risque d'origine)."""
    out = []
    for t in str(x.get("risques") or "").split(";"):
        try:
            v = float(t)
        except ValueError:
            continue
        if v > 0:
            out.append(v)
    return out or ([float(x["risque"])] if x.get("risque") else [])


def changer_risques(profil, iid, risques):
    vals = [round(float(v), 2) for v in risques if v and float(v) > 0][:4]
    if not vals:
        raise ValueError("Au moins un risque supérieur à 0")
    db = _db()
    try:
        with db:
            db.execute("UPDATE idees SET risque=?, risques=? WHERE id=? AND profil=?",
                       (vals[0], ";".join(f"{v:g}" for v in vals), iid, profil))
    finally:
        db.close()
    return vals


def liste(profil):
    db = _db()
    try:
        return [dict(r) for r in db.execute("SELECT * FROM idees WHERE profil=? ORDER BY id DESC", (profil,))]
    finally:
        db.close()


def garder(profil, symbole, entree, stop, tp, risque, ob=""):
    if not symbole or not entree or not stop or entree == stop:
        raise ValueError("Actif, entrée et stop obligatoires (et différents)")
    db = _db()
    try:
        with db:
            cur = db.execute("INSERT INTO idees(profil,cree_le,symbole,entree,stop,tp,risque,ob) VALUES(?,?,?,?,?,?,?,?)",
                             (profil, maintenant().isoformat(timespec="minutes"), symbole, float(entree), float(stop),
                              float(tp) if tp else None, float(risque or 0), ob or ""))
        return cur.lastrowid
    finally:
        db.close()


def retirer(profil, iid):
    db = _db()
    try:
        with db:
            db.execute("DELETE FROM idees WHERE id=? AND profil=?", (iid, profil))
    finally:
        db.close()


# ------------------------------------------------------------------ positions MT5 en cours (regroupées paire + sens)
def positions(raw, infos_de, close, devise="", now=None):
    """raw = positions MT5 (dict) ; infos_de(symbole) -> ordres.infos ou None. Plusieurs positions d'un même trade
    = 1 carte (entrée moyenne pondérée), comme la V1."""
    groups = {}
    for p in raw:
        groups.setdefault((p.get("symbol"), "short" if p.get("type") == 1 else "long"), []).append(p)
    out = []
    for (sym, direction), legs in groups.items():
        i = infos_de(sym) or {}
        pair = annonces.symbole_base(sym)
        pip, nd = i.get("pip") or pip_of(pair), i.get("digits") or digits_of(pair)
        vol = sum(l.get("volume") or 0 for l in legs) or 1e-9
        entry = sum((l.get("price_open") or 0) * (l.get("volume") or 0) for l in legs) / vol
        stop = next((l.get("sl") for l in legs if l.get("sl")), None)
        tp = next((l.get("tp") for l in legs if l.get("tp")), None)
        price = legs[-1].get("price_current")
        sign = -1 if direction == "short" else 1
        per_pip_lot = (pip / i["tick_taille"] * i["tick_valeur"]) if (i.get("tick_taille") and i.get("tick_valeur")) else None
        tl = timeline(pair, direction, stop, price, news_a_venir(pair, now), close, now, pip, nd) if stop else {"steps": []}
        out.append({"symbole": sym, "pair": pair, "direction": direction, "volume": round(vol, 2), "legs": len(legs),
                    "entry": round(entry, nd), "stop": stop, "take_profit": tp, "price": price, "digits": nd,
                    "profit": round(sum((l.get("profit") or 0) + (l.get("swap") or 0) for l in legs), 2),
                    "r_now": round(sign * (price - entry) / abs(entry - stop), 2) if (stop and price and entry != stop) else None,
                    "risk_amount": round(vol * abs(entry - stop) / pip * per_pip_lot, 2) if (stop and per_pip_lot) else None,
                    **tl})
    return {"positions": out, "devise": devise}


def demo(close):
    """DÉMO (comme la V1) : 2 fausses positions + fausses news, heure simulée mardi 9h30. Rien n'est enregistré.
    Mèches et rollover = vraies données, pour des prix de bascule réalistes."""
    today = maintenant()
    tue = today.date() + timedelta(days=(1 - today.weekday()) % 7 or 7)
    at = lambda d, h, m: datetime.combine(tue + timedelta(days=d), time(h, m))
    now = at(0, 9, 30)
    fake = [("EUR", "Final Services PMI", 2, 0, 10, 0), ("GBP", "BOE Gov Bailey Speaks", 2, 0, 13, 0),
            ("USD", "Unemployment Claims", 2, 0, 14, 30), ("USD", "FOMC Member Waller Speaks", 2, 0, 17, 0),
            ("GBP", "BRC Shop Price Index y/y", 1, 1, 1, 1), ("GBP", "CPI y/y", 3, 1, 8, 0),
            ("USD", "Crude Oil Inventories", 1, 1, 16, 30)]
    news = [{"dt": at(d, h, m), "currency": c, "title": t, "impact": i} for c, t, i, d, h, m in fake]
    out = []
    for sym, direction, vol, entry, stop, tp, price in (
            ("EURUSD", "long", 0.60, 1.15850, 1.15600, 1.16350, 1.16010),
            ("GBPUSD", "short", 0.75, 1.34900, 1.35100, 1.34500, 1.34985)):
        sign, pip = (-1 if direction == "short" else 1), pip_of(sym)
        curs = marche.devises_paire(sym)
        tl = timeline(sym, direction, stop, price, [n for n in news if n["currency"] in curs], close, now)
        out.append({"symbole": sym, "pair": sym, "direction": direction, "volume": vol, "legs": 1, "entry": entry,
                    "stop": stop, "take_profit": tp, "price": price, "digits": 5,
                    "profit": round(sign * (price - entry) / pip * 10 * vol, 2),
                    "r_now": round(sign * (price - entry) / abs(entry - stop), 2),
                    "risk_amount": round(vol * abs(entry - stop) / pip * 10, 2), **tl})
    return {"positions": out, "devise": "USD", "demo": True, "demo_now": now.isoformat(timespec="minutes")}


# ------------------------------------------------------------------ verdict news des positions ouvertes (Tim 09/12)
def verdicts_news(positions, close, now=None):
    """MÊME calcul que la carte du trade (timeline : coussin requis à 85 %, prix de bascule) pour la notification et le
    management du Dashboard. Avant : ancien « Danger news » (news_ftmo, parfois 2 cas FTMO) qui disait SERRER au lieu de
    FERMER (Fed du 09/12, GBPCHF). Verdict binaire : fermer / tenir (« ? » = aucune mesure pour cette news).
    positions = format _positions_mt5 (symbole, sens BUY/SELL, entree, prix, sl). Retour : {(paire, sens): {...}}."""
    from . import coussin
    now = now or maintenant()
    groupes = {}
    for p in positions or []:
        pair = annonces.symbole_base(p.get("symbole") or "")
        direction = "short" if p.get("sens") == "SELL" else "long"
        g = groupes.setdefault((pair, direction), {"stop": None, "price": None})
        g["stop"] = g["stop"] or p.get("sl")
        g["price"] = p.get("prix") or g["price"] or p.get("entree")
    out = {}
    for (pair, direction), g in groupes.items():
        if not (g["stop"] and g["price"]):
            out[(pair, direction)] = {"cushion_pips": None, "news": []}
            continue
        tl = timeline(pair, direction, g["stop"], g["price"], news_a_venir(pair, now), close, now)
        news = []
        for s in tl["steps"]:
            if s.get("kind") != "news":
                continue
            dt = datetime.fromisoformat(s["event_at"])
            news.append({"t": coussin._utc(dt), "dt": s["event_at"], "verdict": s["verdict"],
                         "title": " + ".join(n["title"] for n in s["news"]),
                         "currency": "/".join(sorted({n["currency"] for n in s["news"]})),
                         "req_pips": s.get("req_pips"), "pivot": s.get("pivot"), "n": s.get("n")})
        out[(pair, direction)] = {"cushion_pips": tl["cushion_pips"], "news": news}
    return out
