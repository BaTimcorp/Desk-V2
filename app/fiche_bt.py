# -*- coding: utf-8 -*-
"""Prise de trade BACKTEST dans la V2 (fiche à onglets Infos · Captures · MM · PE · News · Rollover).

Reprend les calculs de la V1 (trading_os/app/main.py) sans les changer :
  - MM : mm_compute.compute_mm (copie de la V1) sur les bougies M1 de MT5, coupe news PROSPECTIVE
    (news_danger.db : on ne coupe que les annonces au profil dangereux, sinon toutes les fortes) ;
  - News : annonces fortes (FF rouge/orange ou Investing 3★, paire + USD) ±4 jours, calendrier « propre »
    (events_clean.db) + calendrier classique (economic_events de la copie de la base V1) + calendrier actuel ;
  - Rollover : vraies nuits FTMO (rollover.db) — onglet identique à la V1, prix à 22h lu sur les bougies.
  - PE (nouveau, demande de Baptiste 28/11) : chaque niveau de l'extension (OB, 0,618, 0,5…) = un ordre
    à l'entrée de la zone, même stop, cible = ton TP. Déclenché ou pas, et si oui son résultat PE / PE ON.

Heures : tout est en heure de PARIS (naïve). Échelle des bougies = « Paris comme si c'était l'UTC »
(calendar.timegm d'une heure de Paris), comme la V1 : l'entrée (entry_ts) sert d'ancre.
Bases V1 lues en LECTURE SEULE (copies, marche.base / copie faite à l'import). Rien n'est écrit côté V1.
"""
import calendar
import sqlite3
import time as _time
from datetime import datetime, timedelta
try:
    from zoneinfo import ZoneInfo
    _NY, _PA = ZoneInfo("America/New_York"), ZoneInfo("Europe/Paris")
except Exception:                       # pas de base des fuseaux : approximation Paris − 6 h
    _NY = _PA = None

from . import annonces, marche, mm_compute, stockage

NEWS_DAYS = 4
DGR = {"spike_lvl": 1.8, "spike_p": 0.10, "rev_thr": 0.5, "rev_p": 0.45}     # = V1 (DGR_*)
LIVE_SOURCES = {"Forex Factory", "FF+Investing", "Investing"}                # = V1 _LIVE_NEWS_SOURCES
TF_SEC = {1: 60, 5: 300, 15: 900}


def regler_cloture(config):
    """Heure de clôture « jour » du MM = réglage `cloture_jour` (22:00 par défaut, comme la V1)."""
    from . import idees
    mm_compute.DAY_CLOSE_FN = lambda: idees.cloture(config)


# ------------------------------------------------------------------ heures
def paris_iso(t_utc):
    return marche.paris(t_utc).isoformat(timespec="minutes")


def utc_de_paris(dt):
    """datetime naïf de Paris → horodatage UTC (règle européenne, sans tzdata)."""
    for dec in (2, 1):
        t = calendar.timegm((dt - timedelta(hours=dec)).timetuple())
        if marche.paris(t) == dt.replace(second=0, microsecond=0) or marche.paris(t) == dt:
            return t
    return calendar.timegm((dt - timedelta(hours=1)).timetuple())


def en_rollover(t):
    """Bougie (échelle Paris-as-UTC) dans le rollover FTMO : 17 h New York, spread ×10 de 16h55 à 18h10 NY
    (≈ 22h55 → 00h10 à Paris ; mesuré sur GBPCHF le 11/08/25). Règle de Tim (14/12) : un ordre ne se déclenche pas
    là-dedans (le bid plonge, l'ask ne vient pas) ; il est pris à la 1re touche après. Un SL pendant le rollover, lui, compte."""
    d = datetime.utcfromtimestamp(t)
    try:
        ny = d.replace(tzinfo=_PA).astimezone(_NY) if _NY else d - timedelta(hours=6)
    except Exception:
        ny = d - timedelta(hours=6)
    m = ny.hour * 60 + ny.minute
    return 16 * 60 + 55 <= m < 18 * 60 + 10


def echelle(t_utc):
    """Horodatage UTC → échelle des bougies (heure de Paris lue comme de l'UTC)."""
    return calendar.timegm(marche.paris(t_utc).timetuple())


# ------------------------------------------------------------------ calendrier (±4 jours)
def _devises(sym):
    return marche.devises_paire(sym)


def _copie_v1(profil_v1):
    p = stockage.DOSSIER / f"v1_{profil_v1}_copie.db"
    if not p.exists():
        cands = sorted(stockage.DOSSIER.glob("v1_*_copie.db"))
        cands = [c for c in cands if not c.name.startswith(("v1_news", "v1_rollover", "v1_events"))]
        if not cands:
            return None
        p = cands[0]
    try:
        c = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
        c.row_factory = sqlite3.Row
        c.execute("SELECT 1 FROM economic_events LIMIT 1")
        return c
    except sqlite3.Error:
        return None


def _news_paris(dt_utc, source):
    if source in LIVE_SOURCES:
        try:
            return datetime.fromisoformat(dt_utc)
        except (ValueError, TypeError):
            return None
    return mm_compute.news_utc_to_paris(dt_utc)


def _ligne(p, entree, cur, titre, impact, etoiles):
    strong = "high" if (impact == "high" or (etoiles or 0) >= 3) else "med"
    return {"dt": p.isoformat(timespec="minutes"), "currency": cur, "title": titre, "impact": strong,
            "stars": etoiles or 0, "delta_min": round((p - entree).total_seconds() / 60)}


def fenetre_news(symbole, ouvert_iso, profil_v1, jours=NEWS_DAYS):
    """Annonces fortes paire + USD dans ±jours autour de l'entrée (heure de Paris), triées.
    Calendrier propre d'abord (heures justes), puis calendrier classique et calendrier actuel hors couverture."""
    pair = annonces.symbole_base(symbole)
    try:
        entree = datetime.fromisoformat(ouvert_iso)
    except (ValueError, TypeError):
        return []
    curs = sorted(_devises(pair))
    ph = ",".join("?" * len(curs))
    lo, hi = entree - timedelta(days=jours + 1), entree + timedelta(days=jours + 1)
    out, vus = [], set()
    cmin = cmax = None
    ec = marche._ro("events_clean")
    if ec:
        try:
            cmin, cmax = ec.execute("SELECT MIN(dt_paris), MAX(dt_paris) FROM events_raw").fetchone()
            for r in ec.execute(f"SELECT dt_paris,currency,title,impact,stars FROM events_raw WHERE currency IN ({ph}) "
                                f"AND (impact IN ('high','med') OR stars>=3) AND dt_paris BETWEEN ? AND ? ORDER BY dt_paris",
                                tuple(curs) + (lo.isoformat(), hi.isoformat())):
                try:
                    p = datetime.fromisoformat(r["dt_paris"])
                except (ValueError, TypeError):
                    continue
                if abs((p - entree).total_seconds()) > jours * 86400:
                    continue
                out.append(_ligne(p, entree, r["currency"], r["title"], r["impact"], r["stars"]))
                vus.add((r["currency"], r["title"], p.date().isoformat()))
        finally:
            ec.close()
    cmin_d, cmax_d = (cmin or "~")[:10], (cmax or "")[:10]
    hors = lambda d: not (cmin_d <= d <= cmax_d)

    v1 = _copie_v1(profil_v1)
    if v1:
        try:
            for r in v1.execute(f"SELECT dt_utc,currency,title,ff_impact,inv_stars,source FROM economic_events "
                                f"WHERE currency IN ({ph}) AND (ff_impact IN ('high','med') OR inv_stars>=3) "
                                f"AND dt_utc BETWEEN ? AND ? ORDER BY dt_utc", tuple(curs) + (lo.isoformat(), hi.isoformat())):
                p = _news_paris(r["dt_utc"], r["source"])
                if p is None or not hors(p.date().isoformat()) or abs((p - entree).total_seconds()) > jours * 86400:
                    continue
                k = (r["currency"], r["title"], p.date().isoformat())
                if k in vus:
                    continue
                vus.add(k)
                out.append(_ligne(p, entree, r["currency"], r["title"], r["ff_impact"], r["inv_stars"]))
        except sqlite3.Error:
            pass
        finally:
            v1.close()
    # calendrier actuel de la V2 (2 semaines) : backtests très récents
    try:
        data, _ = annonces.semaine()
    except Exception:
        data = []
    for e in data or []:
        if e.get("devise") not in curs or not (e.get("ff") in ("forte", "moyenne") or (e.get("etoiles") or 0) >= 3):
            continue
        p = marche.paris(e["t"])
        if not hors(p.date().isoformat()) or abs((p - entree).total_seconds()) > jours * 86400:
            continue
        k = (e["devise"], e.get("titre"), p.date().isoformat())
        if k in vus:
            continue
        vus.add(k)
        out.append(_ligne(p, entree, e["devise"], e.get("titre") or "", "high" if e.get("ff") == "forte" else "med", e.get("etoiles")))
    out.sort(key=lambda n: n["dt"])
    return out


def _coupe(dgr):
    """Couper avant cette annonce ? = profil de danger historique (même règle que la V1, _dgr_cut)."""
    if not dgr:
        return True                                     # annonce inconnue : prudence, on coupe
    def pge(v, thr):
        v = [x for x in v if x is not None]
        return sum(1 for x in v if x >= thr) / len(v) if v else None
    ps, pr = pge(dgr.get("a") or [], DGR["spike_lvl"]), pge(dgr.get("r4") or [], DGR["rev_thr"])
    return (ps is not None and ps >= DGR["spike_p"]) or (pr is not None and pr >= DGR["rev_p"])


def news_onglet(symbole, ouvert_iso, profil_v1):
    """Onglet News : liste ±4 j, chaque annonce après l'entrée annotée unknown / cut (comme la V1)."""
    lst = fenetre_news(symbole, ouvert_iso, profil_v1)
    pair = annonces.symbole_base(symbole)
    conn = marche._ro("news_danger")
    try:
        for n in lst:
            if n["delta_min"] < 0:
                continue
            if conn:
                dgr = marche._lookup(conn, n["currency"], n["title"], pair)
                n["unknown"], n["cut"] = dgr is None, _coupe(dgr)
            else:
                n["cut"] = True
    finally:
        if conn:
            conn.close()
    after = [n for n in lst if n["delta_min"] >= 0]
    bucket = "Calendrier dégagé" if not lst else ("News à venir (≤4j)" if after else "Post-news (≤4j)")
    return {"list": lst, "n": len(lst), "after": len(after), "before": len(lst) - len(after), "bucket": bucket}


def news_coupe(symbole, ouvert_iso, profil_v1):
    """Heures (Paris) des annonces après l'entrée où le MM coupe (danger), triées."""
    d = news_onglet(symbole, ouvert_iso, profil_v1)
    return sorted(datetime.fromisoformat(n["dt"]) for n in d["list"] if n["delta_min"] >= 0 and n.get("cut"))


# ------------------------------------------------------------------ bougies M1 (MT5) + MM
def bougies_m1(lire, symbole, debut, fin):
    """lire(symbole, tf, debut_utc, fin_utc) → bougies MT5. Renvoie la liste sur l'échelle Paris-as-UTC."""
    a, b = utc_de_paris(debut), utc_de_paris(min(fin, marche.paris(_time.time())))
    if b <= a:
        return []
    return [{"t": echelle(c["t"]), "o": c["o"], "h": c["h"], "l": c["l"], "c": c["c"]}
            for c in lire(symbole, "M1", a, b)]


def mm(bt, bougies, news, ouvert=None, entree=None):
    """MM de la V1 (backtest = 100 % théorique, PE = ton TP) : {management, diag}."""
    ouvert = ouvert or bt["ouvert"]
    o = datetime.fromisoformat(ouvert)
    e_ts = calendar.timegm(o.timetuple())
    res = mm_compute.compute_mm(entree if entree is not None else bt["entree"], bt["stop"], bt["sens"], ouvert,
                                None, None, bougies, news, e_ts, None, take_profit=bt.get("tp"), is_backtest=True)
    return res


def nommer_coupes(mgmt, liste_news):
    """Ajoute le nom de l'annonce à « Coupé 10 min avant une annonce éco » (comme _name_cut_news de la V1)."""
    noms = {n["dt"][:16]: f'{n["currency"]} {n["title"]}' for n in liste_news}
    for v in (mgmt or {}).values():
        if isinstance(v, dict) and v.get("why_at"):
            v["why"] += " : " + noms.get(v["why_at"][:16], "News inconnue (voir l'onglet News)")


def _dur_min(txt):
    """'45min', '3h 30', '2j 6h' → minutes."""
    import re
    if not txt:
        return None
    m, tot = re.findall(r"(\d+)\s*(j|h|min)?", str(txt)), 0
    if not m:
        return None
    for i, (n, u) in enumerate(m):
        n = int(n)
        tot += n * 1440 if u == "j" else n * 60 if u == "h" else n if u == "min" else (n if i else n * 60)
    return tot


def chemin_bougies_pc(config):
    """Base des bougies M1 du PC (HistData, installée par la V1) : Documents\\Bougies desk\\histdata_m1.db,
    ou le chemin `bougies_pc` de config.json."""
    from pathlib import Path
    perso = (config.get("bougies_pc") or "").strip()
    return Path(perso) if perso else Path.home() / "Documents" / "Bougies desk" / "histdata_m1.db"


def bougies_pc(config, symbole, debut, fin):
    """Bougies M1 du PC entre 2 heures de Paris, sur l'échelle Paris-as-UTC. [] si pas de base / pas couvert.
    Heures HistData : la V1 a calé leur échelle sur l'heure de Londres (Paris − 1 h, été comme hiver, vérifié sur
    les pics du NFP) → t_paris = ts + 3600. LECTURE SEULE."""
    f = chemin_bougies_pc(config)
    a = calendar.timegm(debut.timetuple()) - 3600
    b = calendar.timegm(fin.timetuple()) - 3600
    if not f.exists():
        if not stockage.EN_LIGNE:
            return []
        from . import distant                  # desk en ligne : bougies du PC lues par son agent (comme la V1)
        rows = distant.hist_m1(annonces.symbole_base(symbole), a, b) or []
        return [{"t": r[0] + 3600, "o": r[1], "h": r[2], "l": r[3], "c": r[4]} for r in rows]
    try:
        c = sqlite3.connect(f"file:{f.as_posix()}?mode=ro", uri=True)
        try:
            rows = c.execute("SELECT ts,o,h,l,c FROM hist_candles WHERE symbol=? AND ts BETWEEN ? AND ? ORDER BY ts",
                             (annonces.symbole_base(symbole), a, b)).fetchall()
        finally:
            c.close()
    except sqlite3.Error:
        return []
    return [{"t": r[0] + 3600, "o": r[1], "h": r[2], "l": r[3], "c": r[4]} for r in rows]


def agreger(m1, minutes):
    if minutes <= 1:
        return m1
    step, out = minutes * 60, {}
    for c in sorted(m1, key=lambda c: c["t"]):
        k = c["t"] // step
        b = out.get(k)
        if b is None:
            out[k] = {"t": k * step, "o": c["o"], "h": c["h"], "l": c["l"], "c": c["c"]}
        else:
            b["h"], b["l"], b["c"] = max(b["h"], c["h"]), min(b["l"], c["l"]), c["c"]
    return [out[k] for k in sorted(out)]


MM_LABEL = {"1RR": "1R", "2RR": "2R", "3RR": "3R", "4RR": "4R", "PERR": "PE", "1RR_ON": "1R ON", "2RR_ON": "2R ON",
            "3RR_ON": "3R ON", "4RR_ON": "4R ON", "PERR_ON": "PE ON", "TP_ON": "TP"}


def graphique(bt, bougies, mgmt, tf, niveaux, debut_min=None, fin_min=None):
    """Bougies du graphique « vérifier » : fenêtre entrée −3 h → fin du dernier mode +2 h, niveaux, fins des modes."""
    e_ts = calendar.timegm(datetime.fromisoformat(bt["ouvert"]).timetuple())
    fins = {}
    for k, v in (mgmt or {}).items():
        if not isinstance(v, dict) or v.get("r") is None:
            continue
        mins = _dur_min(v.get("dur"))
        if mins is None:
            continue
        e = fins.setdefault(e_ts + int(mins * 60), {"modes": [], "why": v.get("why") or "", "r": v["r"]})
        e["modes"].append(MM_LABEL.get(k, k))
    dernier = max(fins) if fins else e_ts
    lo, hi = e_ts - 6 * 3600, max(dernier, e_ts + 4 * 3600) + 2 * 3600
    if debut_min is not None:                     # le graphique montre aussi l'impulsion (début du Fibo)
        lo = min(lo, debut_min - 2 * 3600)
    if fin_min is not None:
        hi = max(hi, fin_min + 2 * 3600)
    tf = tf if tf in (1, 5, 15) else 5
    brut = agreger([c for c in bougies if lo <= c["t"] <= hi], tf)
    return {"tf": tf, "direction": bt["sens"], "entry_time": e_ts,
            "candles": [{"time": c["t"], "open": c["o"], "high": c["h"], "low": c["l"], "close": c["c"]} for c in brut],
            "levels": {"entry": bt["entree"], "stop": bt["stop"], "tp": bt.get("tp")},
            "niveaux": niveaux or [],
            "ends": [{"time": t, **e} for t, e in sorted(fins.items())]}


# ------------------------------------------------------------------ Réaction aux niveaux pour un backtest V2 (Labo)
VERSION_REACTIONS = 1


def reactions_bt(fibo, bougies, niveaux, stop, ut="15", apres_demi=False):
    """Même mesure que les setups de « Réaction aux niveaux » (reactions.mesurer : touchée, tenue, R max,
    pénétration, délai), sur les niveaux d'un backtest V2 — pour que le Labo puisse prendre les backtests V2 comme
    source. bougies : échelle Paris-as-UTC (comme le Fibo, ramené ici sur la même échelle), regroupées en M5."""
    from . import reactions
    if not fibo or not fibo.get("debut") or not fibo.get("fin") or fibo.get("haut") is None or fibo.get("bas") is None:
        return None
    t1, t0 = echelle(float(min(fibo["debut"], fibo["fin"]))), echelle(float(max(fibo["debut"], fibo["fin"])))
    f = {**fibo, "debut": t1, "fin": t0}
    debut = t0 + reactions.secondes_ut(ut or "15")        # après la bougie du sommet de l'impulsion
    bars = agreger([c for c in bougies if c["t"] >= debut and c["t"] <= t0 + reactions.HORIZON], 5)
    if not bars:
        return None
    pip = 0.01 if "JPY" in annonces.symbole_base(fibo.get("symbole") or "") else 0.0001
    res, fini = reactions.mesurer({"fibo": f, "zones": niveaux or [], "stop": stop}, bars, pip,
                                    arme=fibo.get("n50") if apres_demi else None)
    return {"resultats": res, "fini": fini, "version": VERSION_REACTIONS}


# ------------------------------------------------------------------ les 3 phases du setup (règles de Baptiste 29/11)
SEUILS_TOUCHE = (0.2, 0.4, 0.6, 0.8, 1.0)
MIN_DEHORS = 2   # bougies M15 entièrement hors de l'OB entre deux touches (Baptiste 29/11, option A)


def touches(niveau, stop, cands, achat, un, debut, horizon_j=7, zero=None):
    """Nombre de touches de l'OB (bord d'entrée = `niveau`) depuis `debut` (le 0 du Fibo), pour chaque seuil k :
    touche 1 = la 1re fois que le prix atteint l'OB ; une nouvelle touche ne compte que si, entre-temps, le prix est
    ressorti de l'OB d'au moins k R (R = entrée de cet OB → stop) : il faut une bougie qui CLÔTURE à k R ou plus,
    une mèche ne suffit pas (la clôture est la dernière chose de la bougie : pas d'ambiguïté d'ordre), ET au moins
    MIN_DEHORS bougies M15 d'affilée entièrement hors de l'OB (une mèche qui revient avant = la même touche qui continue). Fin (Baptiste 29/11) : retour au 0 (après la 1re touche) ou prix
    qui atteint le 1 (la touche de cette bougie compte), sinon `horizon_j` jours.
    Renvoie {"0.2": {"n": 3, "le": [...heures]}, …} (règle de Baptiste 29/11)."""
    risque = abs(niveau - stop) if stop is not None else abs(niveau - un)
    if not risque:
        return None
    limite = debut + horizon_j * 86400
    iso = lambda t: datetime.utcfromtimestamp(t).isoformat(timespec="minutes")
    out = {}
    for k in SEUILS_TOUCHE:
        cible = niveau + k * risque if achat else niveau - k * risque
        n, le, deja, atteint, dehors = 0, [], False, False, 0
        for c in cands:
            if c["t"] <= debut or c["t"] > limite:
                continue
            dedans = c["l"] <= niveau if achat else c["h"] >= niveau
            if dedans:
                if not deja or (atteint and dehors >= MIN_DEHORS):
                    n += 1                                     # nouvelle touche
                    le.append(iso(c["t"]))
                    deja = True
                atteint, dehors = False, 0                     # sinon : c'est la même touche qui continue
            elif deja:
                dehors += 1                                    # bougie M15 entièrement hors de l'OB
            if deja and ((c["c"] >= cible) if achat else (c["c"] <= cible)):   # même la bougie qui touche
                atteint = True                                 # sortie = une CLÔTURE à k R ou plus (pas une mèche, Baptiste 29/11)
            if (c["l"] <= un) if achat else (c["h"] >= un):
                break                                          # le prix atteint le 1 : fin du comptage
            if deja and zero is not None and ((c["h"] >= zero) if achat else (c["l"] <= zero)):
                break                                          # retour au 0 : fin du comptage
        out[f"{k:g}"] = {"n": n, "le": le}
    return out


def premier_contact(bougies, e_ts, entree, achat):
    """1re bougie, à partir de `e_ts`, où le prix touche l'entrée (ordre limite), hors rollover. None = jamais touchée."""
    return next((c for c in sorted(bougies, key=lambda c: c["t"]) if c["t"] >= e_ts and not en_rollover(c["t"])
                 and ((c["l"] <= entree) if achat else (c["h"] >= entree))), None)


def tp_avant(fibo, bougies, entree, tp):
    """Règle de Tim (10/12) : une fois le 0,5 du Fibo touché, si le prix va au TP AVANT de toucher `entree`, l'ordre est
    annulé ; un retour dans l'OB après ne compte pas. Le TP ne compte qu'après le 0,5 (sinon une mèche au ras du 0
    annulerait de bons setups). Renvoie None (trade normal) ou {demi_le, tp_le, touche_le} ; touche_le = None si le prix
    n'est jamais revenu. bougies : échelle Paris-as-UTC."""
    if tp is None or not fibo or not fibo.get("debut") or not fibo.get("fin") or fibo.get("n50") is None:
        return None
    achat = fibo.get("sens") != "vente"
    t0, demi = echelle(float(max(fibo["debut"], fibo["fin"]))), fibo["n50"]
    iso = lambda t: datetime.utcfromtimestamp(t).isoformat(timespec="minutes")
    demi_le = tp_le = None
    for c in sorted((c for c in bougies if c["t"] > t0), key=lambda c: c["t"]):
        if not en_rollover(c["t"]) and ((c["l"] <= entree) if achat else (c["h"] >= entree)):
            return {"demi_le": iso(demi_le), "tp_le": iso(tp_le), "touche_le": iso(c["t"])} if tp_le else None
        if demi_le is None:
            if (c["l"] <= demi) if achat else (c["h"] >= demi):
                demi_le = c["t"]
        elif tp_le is None and ((c["h"] >= tp) if achat else (c["l"] <= tp)):
            tp_le = c["t"]
    return {"demi_le": iso(demi_le), "tp_le": iso(tp_le), "touche_le": None} if tp_le else None


def hors_limite(pe, par_ob, limite, achat):
    """« OB non pris » (Tim 10/12) : le prix est revenu trop tard, il aurait pris seulement jusqu'à `limite`. Les niveaux
    dont l'entrée est plus proche du stop que ce prix passent « hors » (résultat gardé à part). Renvoie leurs clés."""
    loin = lambda e: e is not None and ((e < limite - 1e-9) if achat else (e > limite + 1e-9))
    hors = set()
    for z in pe or []:
        if loin(z.get("entree")):
            hors.add(z["cle"])
            z["sans_limite"] = {k: z.pop(k) for k in ("le", "pe", "pe_on", "tp_on", "brut", "brut_fin", "mfe", "mae", "news_min") if k in z}
            z["sans_limite"]["etat"], z["etat"] = z["etat"], "hors"
    for o in par_ob or []:
        if loin(o.get("entree")):
            hors.add(o["cle"])
            o["hors"] = True
    return hors


def phases(fibo, bougies, niveaux=None, horizon_j=7, stop=None, tp=None):
    """Les 3 phases du setup (règles de Baptiste 29/11), POUR CHAQUE OB :
      - impulsion = du 1 au 0 du Fibo (commune à tous) ;
      - correction = du 0 jusqu'à la 1re bougie qui touche CET OB (son bord d'entrée : haut en achat, bas en vente) ;
      - réaction = de cette bougie jusqu'au retour au 0, ou OB cassé (clôture au-delà du 1), ou rien en 7 jours.
    Renvoie {impulsion, par_ob: [{cle, nom, entree, correction, reaction}], correction, reaction} — correction /
    réaction en haut = celles de l'OB classique (0,618), pour le graphique. bougies : échelle Paris-as-UTC.
    tp donné (Tim 10/12) : un OB touché seulement après le TP est compté comme pas touché (voir tp_avant)."""
    if not fibo or not fibo.get("debut") or not fibo.get("fin") or fibo.get("n618") is None:
        return None
    achat = fibo.get("sens") != "vente"
    t1, t0 = echelle(float(min(fibo["debut"], fibo["fin"]))), echelle(float(max(fibo["debut"], fibo["fin"])))
    zero, un, n618 = (fibo["haut"], fibo["bas"], fibo["n618"]) if achat else (fibo["bas"], fibo["haut"], fibo["n618"])
    pip = 0.01 if "JPY" in annonces.symbole_base(fibo.get("symbole") or "") else 0.0001
    amp = abs(zero - un)
    cands = sorted(bougies, key=lambda c: c["t"])
    if not cands:
        return None
    iso = lambda t: datetime.utcfromtimestamp(t).isoformat(timespec="minutes")
    imp = {"debut": iso(t1), "fin": iso(t0), "duree_min": round((t0 - t1) / 60), "pips": round(amp / pip, 1)}
    apres0 = [c for c in cands if c["t"] > t0]

    def pour(niveau):
        """correction + réaction quand l'OB s'arrête au prix `niveau` (bord d'entrée)."""
        annule = tp_avant(fibo, cands, niveau, tp)
        if annule:
            fin = calendar.timegm(datetime.fromisoformat(annule["tp_le"]).timetuple())
            return ({"debut": iso(t0), "fin": annule["tp_le"], "duree_min": round((fin - t0) / 60),
                     "fin_type": "TP touché avant l'OB : ordre annulé", "en_cours": True, "annule": True}, None)
        touche = next((c for c in apres0 if not en_rollover(c["t"]) and (c["l"] <= niveau if achat else c["h"] >= niveau)), None)
        if not touche:
            fin = apres0[-1]["t"] if apres0 else t0
            return ({"debut": iso(t0), "fin": iso(fin), "duree_min": round((fin - t0) / 60),
                     "fin_type": "le prix n'est pas revenu dans l'OB", "en_cours": True}, None)
        corr = [c for c in apres0 if c["t"] <= touche["t"]]
        profond = min(c["l"] for c in corr) if achat else max(c["h"] for c in corr)
        correction = {"debut": iso(t0), "fin": iso(touche["t"]), "duree_min": round((touche["t"] - t0) / 60),
                      "pips": round(abs(zero - profond) / pip, 1),
                      "retracement": round(abs(zero - profond) / amp * 100, 1) if amp else None, "fin_type": "touche l'OB"}
        limite = touche["t"] + horizon_j * 86400
        fin, fin_type, extreme = None, None, None
        for c in (c for c in cands if touche["t"] <= c["t"] <= limite):
            v = c["h"] if achat else c["l"]
            extreme = v if extreme is None else (max(extreme, v) if achat else min(extreme, v))
            if (c["h"] >= zero) if achat else (c["l"] <= zero):
                fin, fin_type = c["t"], "retour au 0"
                break
            if c["t"] > touche["t"] and ((c["c"] < un) if achat else (c["c"] > un)):
                fin, fin_type = c["t"], "OB cassé (clôture au-delà du 1)"
                break
        if fin is None:
            dispo = [c for c in cands if c["t"] <= limite]
            fin, fin_type = (dispo[-1]["t"] if dispo else touche["t"]), "pas revenu au 0 (fin des données)"
        zone = [c for c in cands if touche["t"] <= c["t"] <= fin]
        pire = min(c["l"] for c in zone) if achat else max(c["h"] for c in zone)
        hauteur = abs(niveau - un)
        reaction = {"debut": iso(touche["t"]), "fin": iso(fin), "duree_min": round((fin - touche["t"]) / 60), "fin_type": fin_type,
                    "pips": round(abs((extreme if extreme is not None else zero) - niveau) / pip, 1),
                    "dans_ob_pips": round(max(0.0, (niveau - pire) if achat else (pire - niveau)) / pip, 1),
                    "dans_ob_pct": round(max(0.0, (niveau - pire) if achat else (pire - niveau)) / hauteur * 100, 1) if hauteur else None}
        return correction, reaction

    m15 = agreger(cands, 15)                       # touches : clôtures en M15, comme ton graphique (Baptiste 29/11)
    par_ob, vus = [], {}
    liste = list(niveaux or [])
    if not any(z.get("cle") == "ob_fibo" for z in liste):
        liste.insert(0, {"cle": "ob_fibo", "nom": "OB Fibo classique", "haut": n618 if achat else un, "bas": un if achat else n618})
    for z in liste:
        px = niveau_entree(z, "long" if achat else "short")
        if px is None:
            continue
        if px not in vus:                          # même prix = même calcul (ex. OB classique et niveau 0,618)
            vus[px] = pour(px)
        corr, reac = vus[px]
        par_ob.append({"cle": z.get("cle"), "nom": z.get("nom"), "entree": px, "correction": corr, "reaction": reac,
                       "touches": {f"{k:g}": {"n": 0, "le": []} for k in SEUILS_TOUCHE} if corr.get("annule")
                       else touches(px, stop, m15, achat, un, t0, horizon_j, zero)})
    classique = next((x for x in par_ob if x["cle"] == "ob_fibo"), par_ob[0] if par_ob else None)
    return {"impulsion": imp, "par_ob": par_ob, "correction": classique["correction"] if classique else None,
            "reaction": classique["reaction"] if classique else None, "version": 7, "ut_touches": "M15"}


# ------------------------------------------------------------------ PE : chaque niveau déclenché ou pas
def niveau_entree(z, sens):
    """Prix d'entrée d'une zone : le bord touché en premier (haut en achat, bas en vente)."""
    if z.get("haut") is None and z.get("bas") is None:
        return None
    return z.get("haut") if sens == "long" else z.get("bas")


def pe_niveaux(bt, bougies, news, niveaux, depuis=None, demi=None, complet=False, tp_des=None):
    """Pour chaque niveau : ordre limite à son entrée, même stop, cible = TP. Déclenché si le prix l'atteint
    avant le TP (sinon le setup est parti sans toi). Résultat PE (jour) / PE ON / TP si déclenché.
    complet (Tim 10/12) : le TP n'annule qu'une fois le 0,5 (`demi`) touché, et on récolte aussi le résultat SANS coupe
    (ni heure, ni news, ni nuit : SL ou TP, 7 jours max) + les minutes avant la prochaine news, pour filtrer après.
    tp_des (Baptiste 21/12) : le TP n'annule qu'à partir de cette heure (fin de la bougie du 1 du Fibo) : la bougie
    du plus bas / plus haut de l'impulsion touche forcément un TP mis sur le 1, ce n'est pas un TP atteint."""
    sens, stop, tp = bt["sens"], bt["stop"], bt.get("tp")
    sign = 1 if sens == "long" else -1
    debut = depuis or calendar.timegm(datetime.fromisoformat(bt["ouvert"]).timetuple())
    cands = sorted((c for c in bougies if c["t"] >= debut), key=lambda c: c["t"])
    out = []
    for z in niveaux or []:
        px = niveau_entree(z, sens)
        ligne = {"cle": z.get("cle"), "nom": z.get("nom"), "haut": z.get("haut"), "bas": z.get("bas"), "entree": px,
                 "detail": z.get("detail") or ""}
        if px is None:
            out.append({**ligne, "etat": "absent"})
            continue
        if sign * (px - stop) <= 0:
            out.append({**ligne, "etat": "invalide", "raison": "au-delà du stop"})
            continue
        if tp is not None and sign * (tp - px) <= 0:
            out.append({**ligne, "etat": "invalide", "raison": "au-delà du TP"})
            continue
        touche, arme = None, demi is None                   # TP compté seulement après le 0,5 (Tim 10/12, Baptiste 21/12)
        for c in cands:
            if not arme:
                arme = (c["l"] <= demi) if sign > 0 else (c["h"] >= demi)
            elif tp is not None and (tp_des is None or c["t"] >= tp_des) and (c["h"] >= tp if sign > 0 else c["l"] <= tp):
                break                                        # TP atteint avant : ordre jamais déclenché
            if not en_rollover(c["t"]) and ((c["l"] <= px) if sign > 0 else (c["h"] >= px)):
                touche = c
                break
        if not touche:
            out.append({**ligne, "etat": "non"})
            continue
        ouvert = datetime.utcfromtimestamp(touche["t"]).isoformat(timespec="minutes")
        res = mm_compute.compute_mm(px, stop, sens, ouvert, None, None, cands, news, touche["t"], None,
                                    take_profit=tp, is_backtest=True)
        m = res.get("management") or {}
        out.append({**ligne, "etat": "oui", "le": ouvert,
                    "pe": (m.get("PERR") or {}).get("r"), "pe_on": (m.get("PERR_ON") or {}).get("r"),
                    "tp_on": (m.get("TP_ON") or {}).get("r"),
                    "why_pe": (m.get("PERR") or {}).get("why"), "why_on": (m.get("PERR_ON") or {}).get("why"),
                    "rr": round(abs(tp - px) / abs(px - stop), 2) if tp is not None else None})
        if complet:
            out[-1].update(sans_coupe(cands, touche["t"], px, stop, tp, news))
            if datetime.fromisoformat(ouvert).time() >= mm_compute._day_close():
                out[-1].update(pe=None, why_pe="Entrée après la clôture du soir : pas de résultat jour")
    return out


def sans_coupe(bougies, e_ts, entree, stop, tp, news):
    """Résultat brut : tenu jusqu'au SL ou au TP (7 jours max), sans aucune règle d'heure, de nuit ou de news."""
    from .labo_v2 import _excursions
    mfe, mae, issue = _excursions(bougies, e_ts, entree, stop, tp, stop < entree)
    prochaine = min((calendar.timegm(n.timetuple()) - e_ts for n in news or [] if calendar.timegm(n.timetuple()) >= e_ts), default=None)
    return {"brut": -1.0 if issue == "sl" else round(abs(tp - entree) / abs(entree - stop), 2) if issue == "tp" else None,
            "brut_fin": issue, "mfe": mfe, "mae": mae, "news_min": round(prochaine / 60) if prochaine is not None else None}


def prix_22h(bt, bougies):
    """Clôture de la bougie M1 de 22h (heure de clôture du MM) le jour d'entrée : prix pour l'onglet Rollover."""
    o = datetime.fromisoformat(bt["ouvert"])
    c22 = datetime.combine(o.date(), mm_compute._day_close())
    if c22 <= o:
        return None
    t = calendar.timegm(c22.timetuple())
    avant = [c for c in bougies if c["t"] < t]
    return avant[-1]["c"] if avant else None
