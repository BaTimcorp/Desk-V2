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
  - Coupes obligatoires : mercredi 21h (triple swap) et vendredi à la clôture (week-end).
Bases V1 lues en LECTURE SEULE via une copie (marche.base), comme Danger news / Rollover.
"""
import re
import time as _time
from datetime import datetime, timedelta, time

from . import annonces, marche, stockage

NEWS_MARGIN_MIN = 10
WED_CLOSE = time(21, 0)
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
        cands.append((d, "mercredi 21h (triple swap)" if wd == 2 else f"vendredi {t.hour}h (week-end)"))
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
    if r and r[0] >= 6:
        return {"n": r[0], "src": "news", "base": base, "long": (r[1], r[2]), "short": (r[3], r[4]), "spread": r[5]}
    p = conn.execute(f"SELECT {sel} FROM wick_pool WHERE pair=? AND currency=? AND impact=?",
                     (pair, currency, impact or 1)).fetchone()
    if p:
        return {"n": p[0], "src": "groupe", "base": base, "long": (p[1], p[2]), "short": (p[3], p[4]), "spread": p[5]}
    return None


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
        by_min = {}
        for n in news:
            if is_night(n["dt"]) or n["dt"] > horizon:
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
                      "pivot": pivot, "verdict": verdict_vs(pivot)})

    day0 = now.date() - timedelta(days=1)
    for k in range(9):
        start = datetime.combine(day0 + timedelta(days=k), close)
        end = start + timedelta(hours=9)
        if end <= now or start >= horizon or start <= now:
            continue
        in_night = [n for n in news if start < n["dt"] <= end]
        if in_night:
            steps.append({"at": start.isoformat(timespec="minutes"), "kind": "night_news", "verdict": "fermer",
                          "terminal": True,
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


# ------------------------------------------------------------------ idées gardées (par profil)
def _db():
    db = stockage.connexion()
    db.execute("""CREATE TABLE IF NOT EXISTS idees(
        id INTEGER PRIMARY KEY AUTOINCREMENT, profil TEXT, cree_le TEXT,
        symbole TEXT, entree REAL, stop REAL, tp REAL, risque REAL,
        ob TEXT DEFAULT '')""")
    return db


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
