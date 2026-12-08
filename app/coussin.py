# -*- coding: utf-8 -*-
"""Coussin des news MESURÉ PROPREMENT (demande de Baptiste 08/12/2026, ADP Weekly : « 13 pips, le calcul est faux car
d'autres news plus puissantes tombent en même temps »).

Le coussin de la V1 (`marche/news_hold.db`, scripts/build_news_hold_ftmo.py) mesure la pire mèche de la décision
(annonce − 10 min) à annonce + 60 min, sur TOUTES les sorties passées de la news. Si une news plus forte tombe dans
cette fenêtre (ex. ADP Weekly 14h15, CPI ou Ventes au détail 14h30), sa mèche est comptée pour l'ADP : coussin gonflé.

Ici, même mesure (mêmes ticks MT5 bid/ask, même fenêtre, même survie 70 %, côté short spread compris) mais en
RETIRANT les sorties « polluées » : une autre news de la paire + USD tombe dans la fenêtre et elle est plus forte
(couleur au-dessus), ou de même couleur à une autre minute. Chaque autre news a de toute façon sa propre étape
dans le plan d'action, avec son propre coussin.

Calcul sur le PC (ticks MT5, lecture seule), en tâche de fond, rangé dans desk.db (meta `coussin:<PAIRE>|<DEV>|<titre>`,
partagé entre les PC et avec le desk en ligne par synchro.py). Tant qu'il n'est pas prêt : valeur V1.
Rien n'est écrit dans les bases V1.
"""
import json
import queue
import threading
import time
from datetime import datetime, timedelta, timezone

from . import marche, stockage

FENETRE_AVANT = 10 * 60          # décision 10 min avant l'annonce (comme la V1)
FENETRE_APRES = 60 * 60
SURVIE = 0.85                    # = règle choisie par Tim le 20/11 (« 85 % + nuit mesurée »), comme news_hold.db
MIN_N = 6
MAX_SORTIES = 60                 # les 60 dernières sorties propres suffisent
ANS = 3
REFAIRE_APRES = 7 * 86400
_IMP = {"high": 3, "med": 2, "medium": 2, "low": 1, "forte": 3, "moyenne": 2, "faible": 1}

_file = queue.Queue()
_en_cours = set()
_fil = {"t": None}
_mem = {}                        # cle -> (lu à, valeur) : évite de relire la base à chaque seconde
charger_config = None            # main.config, branché au démarrage (comptes MT5 du PC)


def _cle(pair, cur, tn):
    return f"coussin:{pair}|{cur}|{tn}"


_FICHIER = {"d": None}


def _fichier():
    """Coussin propre de toutes les news × 28 paires, calculé sur les bougies M1 bid/ask FTMO du PC
    (app/build_coussin.py, Tim 08/12) et livré avec le desk : sert partout, y compris en ligne."""
    if _FICHIER["d"] is None:
        import gzip
        from pathlib import Path
        try:
            with gzip.open(Path(__file__).resolve().parent / "coussin_propre.json.gz", "rt", encoding="utf-8") as f:
                _FICHIER["d"] = json.load(f).get("news") or {}
        except (OSError, ValueError):
            _FICHIER["d"] = {}
    return _FICHIER["d"]


def lire(pair, cur, title, impact):
    """Coussin propre (dict) ou None : mesure fraîche sur les ticks du PC (même survie), sinon le fichier livré.
    Lance le calcul ticks en fond s'il manque ou date (sur le PC seulement)."""
    from .idees import norm_title
    tn = norm_title(title)
    k = _cle(pair, cur, tn)
    m = _mem.get(k)
    if m and time.time() - m[0] < 60:
        v = m[1]
    else:
        v = None
        try:
            db = stockage.connexion()
            try:
                r = db.execute("SELECT valeur FROM meta WHERE cle=?", (k,)).fetchone()
            finally:
                db.close()
            v = json.loads(r[0]) if r else None
        except Exception:
            v = None
        _mem[k] = (time.time(), v)
    if v is not None and v.get("survie") != SURVIE:            # mesuré avec l'ancienne survie (70 %) : refait
        v = None
    if charger_config and not stockage.EN_LIGNE and (v is None or time.time() - (v.get("le") or 0) > REFAIRE_APRES):
        _demander(pair, cur, tn, title, impact)
    if v is None:
        v = _fichier().get(f"{pair}|{cur}|{tn}")
    return v


def _demander(pair, cur, tn, title, impact):
    k = _cle(pair, cur, tn)
    if k in _en_cours:
        return
    _en_cours.add(k)
    _file.put((pair, cur, tn, title, impact))
    if _fil["t"] is None or not _fil["t"].is_alive():
        _fil["t"] = threading.Thread(target=_boucle, daemon=True, name="coussin-news")
        _fil["t"].start()


def _boucle():
    while True:
        try:
            item = _file.get(timeout=600)
        except queue.Empty:
            return
        try:
            calculer(*item)
        except Exception as e:                                   # MT5 fermé… : on réessaiera au prochain affichage
            print(f"[coussin] {item[0]} {item[3]} : {e}", flush=True)
        finally:
            _en_cours.discard(_cle(item[0], item[1], item[2]))


# ------------------------------------------------------------------ calendrier passé
def _utc(dt_paris):
    """Heure de Paris (naïve) -> horodatage UTC (s)."""
    for h in (1, 2):
        t = (dt_paris - timedelta(hours=h)).replace(tzinfo=timezone.utc).timestamp()
        if marche.paris(t) == dt_paris:
            return t
    return (dt_paris - timedelta(hours=1)).replace(tzinfo=timezone.utc).timestamp()


def _calendrier(curs, depuis):
    """Toutes les annonces passées (paire + USD) : [(t UTC, devise, titre normalisé, titre, impact 1-3)]."""
    from .idees import norm_title
    from . import fiche_bt
    ph = ",".join("?" * len(curs))
    out, vus, fin_ec = [], set(), ""
    ec = marche._ro("events_clean")
    if ec:
        try:
            fin_ec = (ec.execute("SELECT MAX(dt_paris) FROM events_raw").fetchone()[0] or "")[:10]
            for r in ec.execute(f"SELECT dt_paris,currency,title,impact,stars FROM events_raw WHERE currency IN ({ph}) "
                                f"AND dt_paris >= ?", tuple(curs) + (depuis.isoformat(),)):
                try:
                    p = datetime.fromisoformat(r["dt_paris"])
                except (ValueError, TypeError):
                    continue
                imp = _IMP.get((r["impact"] or "").lower()) or (3 if (r["stars"] or 0) >= 3 else 1)
                tn = norm_title(r["title"])
                vus.add((r["currency"], tn, p.date()))
                out.append((_utc(p), r["currency"], tn, r["title"], imp))
        finally:
            ec.close()
    v1 = fiche_bt._copie_v1("")                                  # calendrier classique de la V1 : après events_clean
    if v1:
        try:
            for r in v1.execute(f"SELECT dt_utc,currency,title,ff_impact,inv_stars,source FROM economic_events "
                                f"WHERE currency IN ({ph}) AND dt_utc >= ?", tuple(curs) + ((fin_ec or depuis.isoformat()),)):
                p = fiche_bt._news_paris(r["dt_utc"], r["source"])
                if p is None or p.date().isoformat() <= fin_ec:
                    continue
                tn = norm_title(r["title"])
                if (r["currency"], tn, p.date()) in vus:
                    continue
                vus.add((r["currency"], tn, p.date()))
                imp = _IMP.get((r["ff_impact"] or "").lower()) or (3 if (r["inv_stars"] or 0) >= 3 else 1)
                out.append((_utc(p), r["currency"], tn, r["title"], imp))
        except Exception:
            pass
        finally:
            v1.close()
    out.sort()
    return out


def sorties(pair, cur, tn, impact=None):
    """Sorties passées de la news, chacune avec les news qui la polluent (liste vide = sortie propre)."""
    curs = sorted(marche.devises_paire(pair))
    cal = _calendrier(curs, datetime.now() - timedelta(days=365 * ANS))
    miennes = [e for e in cal if e[1] == cur and e[2] == tn]
    if not miennes:
        return []
    mon_imp = max(impact or 0, max(e[4] for e in miennes))
    out = []
    for t, _c, _tn, _titre, _imp in miennes:
        pol = []
        for t2, c2, tn2, titre2, imp2 in cal:
            if t2 < t - FENETRE_AVANT or t2 > t + FENETRE_APRES or (c2 == cur and tn2 == tn):
                continue
            meme_minute = abs(t2 - t) < 60
            if imp2 > mon_imp or (imp2 == mon_imp and not meme_minute):
                pol.append(f"{c2} {titre2} ({marche.paris(t2).strftime('%H:%M')})")
        out.append({"t": t, "pollue_par": sorted(set(pol))})
    return out


# ------------------------------------------------------------------ mesure (même calcul que build_news_hold_ftmo._measure)
def _symbole(pair):
    from . import mt5_source
    noms = [s.name for s in (mt5_source._appel("symbols_get") or ())]
    if pair in noms:
        return pair
    return min((n for n in noms if pair in n.upper()), key=len, default=pair)


def _mesure(sym, t, pip):
    """Mèches d'une sortie : (adv_long, adv_short spread compris, pic de spread) en pips, ou None."""
    import numpy as np
    from . import mt5_source
    with mt5_source._verrou:
        srv = int(t + mt5_source.decalage_a(t) * 3600)
        tk = mt5_source._appel("copy_ticks_range", sym, datetime.fromtimestamp(srv - 900, timezone.utc),
                               datetime.fromtimestamp(srv + FENETRE_APRES, timezone.utc), -1)       # COPY_TICKS_ALL
    if tk is None or len(tk) < 20:
        return None
    tt, bid, ask = tk["time"].astype(np.int64), tk["bid"], tk["ask"]
    ok = (bid > 0) & (ask > 0)
    pre = ok & (tt < srv - FENETRE_AVANT)
    w = ok & (tt >= srv - FENETRE_AVANT)
    if not pre.any() or w.sum() < 10:
        return None
    i = int(pre.nonzero()[0][-1])
    rb, ra = float(bid[i]), float(ask[i])
    sw = ok & (tt >= srv - 120) & (tt <= srv + 300)
    spk = float((ask[sw] - bid[sw]).max() / pip) if sw.any() else 0.0
    return (round((rb - float(bid[w].min())) / pip, 2),
            round((float(ask[w].max()) - ra) / pip + (ra - rb) / pip, 2), round(spk, 2))


def _pct(a, q):
    a = sorted(a)
    if not a:
        return None
    k = (len(a) - 1) * q
    f = int(k)
    c = min(f + 1, len(a) - 1)
    return round(a[f] + (a[c] - a[f]) * (k - f), 1)


def calculer(pair, cur, tn, title, impact):
    from . import mt5_source
    from .idees import pip_of
    tout = sorties(pair, cur, tn, impact)
    propres = [s for s in tout if not s["pollue_par"]][-MAX_SORTIES:]
    with mt5_source._verrou:
        if mt5_source._compte_actif is None and charger_config:
            comptes = (charger_config() or {}).get("comptes") or []
            if comptes:
                mt5_source.utiliser_compte(comptes[0])
        sym = _symbole(pair)
        mt5_source._appel("symbol_select", sym, True)
    pip = pip_of(pair)
    lo, sh, spk = [], [], []
    for s in propres:
        m = _mesure(sym, s["t"], pip)
        if m:
            lo.append(m[0]); sh.append(m[1]); spk.append(m[2])
    polluees = [s for s in tout if s["pollue_par"]]
    causes = {}
    for s in polluees:
        for p in s["pollue_par"]:
            nom = p.rsplit(" (", 1)[0]
            causes[nom] = causes.get(nom, 0) + 1
    v = {"titre": title, "n": len(lo), "total": len(tout), "polluees": len(polluees),
         "causes": sorted(causes.items(), key=lambda x: -x[1])[:5],
         "long_req": _pct(lo, SURVIE), "short_req": _pct(sh, SURVIE), "long_p95": _pct(lo, .95),
         "short_p95": _pct(sh, .95), "spread_p85": _pct(spk, .85), "survie": SURVIE, "le": int(time.time())}
    db = stockage.connexion()
    try:
        with db:
            db.execute("INSERT OR REPLACE INTO meta(cle, valeur) VALUES (?,?)", (_cle(pair, cur, tn), json.dumps(v)))
    finally:
        db.close()
    _mem.pop(_cle(pair, cur, tn), None)
    print(f"[coussin] {pair} {cur} {title} : {len(lo)} sorties propres / {len(tout)} "
          f"→ long {v['long_req']} · short {v['short_req']} pips", flush=True)
    return v
