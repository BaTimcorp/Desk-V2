# -*- coding: utf-8 -*-
"""Réaction du prix sur chaque zone d'un setup (Fibo + OB collés depuis l'extension TradingView).

Pour chaque setup, on lit les bougies M5 de MT5 APRÈS le 2e point du Fibo (fin de l'impulsion), pendant
7 jours au plus, et pour chaque zone (OB Fibo classique, OB 1 bougie, OB au-dessus / en dessous du 0,618
— baissiers ou toutes couleurs — en M15, H1, H2, H4, niveaux 0,618 et 0,5) on mesure, pour un ACHAT
(vente = tout inversé) :
  - touchée     : le prix redescend jusqu'au haut de la zone (avant de refaire un plus haut au-delà du 0 du Fibo) ;
  - tenue       : après le contact, le prix retourne au 0 du Fibo sans CLÔTURER sous le bas de la zone ;
                  cassée = une clôture sous le bas de la zone ; pas encore conclu = « en cours » ;
  - R max       : meilleur gain avant le stop, en R. Entrée = haut de la zone ; stop = celui de ton outil Position
                  s'il est sous la zone, sinon le bas de la zone (un niveau seul sans stop = pas de R) ;
  - pénétration : jusqu'où le prix est entré dans la zone (% de sa hauteur) ou a dépassé la ligne (pips) ;
  - délai       : temps entre la fin de l'impulsion et le contact.
Prudence sur une même bougie M5 : la bougie du contact ne compte ni pour le gain ni pour le retour au 0,
et le stop est vérifié avant le gain.
"""
import json
import statistics as st
import time

HORIZON = 7 * 86400
NOMS_UT = ("M15", "H1", "H2", "H4")


def cle_zone(z):
    return z["cle"] + ("@" + z["ut"] if z.get("ut") else "")


def mesurer_zone(z, bars, achat, objectif, stop_outil, pip, debut, arme=None):
    proche = z["haut"] if achat else z["bas"]
    loin = z["bas"] if achat else z["haut"]
    ligne = proche == loin
    stop = None
    if stop_outil is not None and (stop_outil < loin if achat else stop_outil > loin):
        stop = stop_outil
    elif not ligne:
        stop = loin
    R = abs(proche - stop) if stop is not None else None
    gain = lambda b: (b["h"] - proche) if achat else (proche - b["l"])
    touche = profond = None
    r_max, stoppe = 0.0, False
    ok = arme is None                                        # arme = 0,5 du Fibo : avant lui, refaire le 0 n'annule pas (Tim 10/12)
    for i, b in enumerate(bars):
        if touche is None:
            if not ok:
                ok = (b["l"] <= arme) if achat else (b["h"] >= arme)
            elif (b["h"] > objectif) if achat else (b["l"] < objectif):
                return {"touchee": False, "fin": "nouveau plus haut avant le contact" if achat else "nouveau plus bas avant le contact"}
            if (b["l"] <= proche) if achat else (b["h"] >= proche):
                touche, profond = b["t"], (b["l"] if achat else b["h"])
                if stop is not None and ((b["l"] <= stop) if achat else (b["h"] >= stop)):
                    stoppe = True
                if (b["c"] < loin) if achat else (b["c"] > loin):
                    return _fin(touche, debut, profond, proche, loin, ligne, pip, False, r_max, stoppe)
            continue
        profond = min(profond, b["l"]) if achat else max(profond, b["h"])
        if stop is not None and not stoppe and ((b["l"] <= stop) if achat else (b["h"] >= stop)):
            stoppe = True
        if R and not stoppe:
            r_max = max(r_max, gain(b) / R)
        if (b["c"] < loin) if achat else (b["c"] > loin):
            return _fin(touche, debut, profond, proche, loin, ligne, pip, False, r_max, stoppe)
        if (b["h"] >= objectif) if achat else (b["l"] <= objectif):
            return _fin(touche, debut, profond, proche, loin, ligne, pip, True, r_max, stoppe)
    if touche is None:
        return {"touchee": False, "fin": "pas touchée"}
    return _fin(touche, debut, profond, proche, loin, ligne, pip, None, r_max, stoppe)


def _fin(touche, debut, profond, proche, loin, ligne, pip, tenue, r_max, stoppe):
    dedans = abs(proche - profond)
    return {"touchee": True, "tenue": tenue, "r_max": round(r_max, 2), "stoppe": stoppe,
            "penetration_pct": None if ligne else round(min(dedans / abs(proche - loin), 9.99) * 100),
            "penetration_pips": round(dedans / pip, 1) if pip else None,
            "minutes": round((touche - debut) / 60)}


def mesurer(setup, bars, pip, maintenant=None, arme=None):
    """-> (résultats {clé: réaction}, terminé ?). bars = M5 UTC après la fin de l'impulsion."""
    now = maintenant or time.time()
    fibo = setup["fibo"]
    achat = fibo["sens"] == "achat"
    objectif = fibo["haut"] if achat else fibo["bas"]
    res = {}
    for z in setup["zones"]:
        if z.get("haut") is None:
            continue
        res[cle_zone(z)] = mesurer_zone(z, bars, achat, objectif, setup.get("stop"), pip, fibo["fin"], arme)
    # terminé quand l'horizon de 7 jours est passé, ou quand chaque zone est conclue (tenue / cassée, ou le prix
    # est reparti au-delà du 0 du Fibo sans la toucher)
    conclue = lambda r: (r.get("tenue") is not None) if r["touchee"] else r.get("fin") != "pas touchée"
    fini = now >= fibo["fin"] + HORIZON or all(conclue(r) for r in res.values())
    return res, fini


def secondes_ut(ut):
    """'15' -> 900, '60' -> 3600, 'D'/'1D' -> 86400, 'W' -> 604800 (unités de temps TradingView)."""
    u = str(ut or "").upper()
    if u.isdigit():
        return int(u) * 60
    return 604800 if "W" in u else 86400 if "D" in u else 900


def _pct(n, d):
    return round(n / d * 100) if d else None


def tableau(setups, ut=None):
    """Stats par zone (et par UT) sur tous les setups mesurés. ut = M15|H1|H2|H4 pour filtrer, None = tout."""
    lignes = {}
    for s in setups:
        res = s.get("resultats") or {}
        for z in s["zones"]:
            if z.get("haut") is None or (z.get("ut") and z["ut"] != "M15"):   # anciens setups multi-UT : M15 seulement
                continue
            cle = cle_zone(z)
            L = lignes.setdefault(cle, {"cle": z["cle"], "ut": z.get("ut") or "", "nom": z["nom"], "r": []})
            if cle in res:
                L["r"].append(res[cle])
    out = []
    ordre = ["mon_ob", "ob_fibo", "niveau_618", "niveau_50", "ob_1_bougie", "ob_contre_dessus", "ob_contre_dessous",
             "ob_base_dessus", "ob_base_dessous"]
    for L in sorted(lignes.values(), key=lambda L: (ordre.index(L["cle"]) if L["cle"] in ordre else 99,
                                                     NOMS_UT.index(L["ut"]) if L["ut"] in NOMS_UT else -1)):
        r = L["r"]
        t = [x for x in r if x["touchee"]]
        conclus = [x for x in t if x.get("tenue") is not None]
        avec_r = [x for x in t if x.get("r_max") is not None]
        pen = [x["penetration_pct"] for x in t if x.get("penetration_pct") is not None]
        pips = [x["penetration_pips"] for x in t if x.get("penetration_pips") is not None]
        out.append({
            "cle": L["cle"], "ut": L["ut"], "nom": L["nom"], "setups": len(r), "touchees": len(t),
            "touchee_pct": _pct(len(t), len(r)),
            "tenue_pct": _pct(sum(1 for x in conclus if x["tenue"]), len(conclus)), "conclus": len(conclus),
            "r1_pct": _pct(sum(1 for x in avec_r if x["r_max"] >= 1), len(avec_r)),
            "r2_pct": _pct(sum(1 for x in avec_r if x["r_max"] >= 2), len(avec_r)),
            "r3_pct": _pct(sum(1 for x in avec_r if x["r_max"] >= 3), len(avec_r)),
            "penetration_pct": round(st.mean(pen)) if pen else None,
            "penetration_pips": round(st.mean(pips), 1) if pips else None,
            "delai_min": round(st.median([x["minutes"] for x in t])) if t else None,
        })
    return out


def charger(db, profil=None):
    out = []
    req = "SELECT * FROM setups" + (" WHERE profil=?" if profil else "") + " ORDER BY debut DESC"
    for r in db.execute(req, (profil,) if profil else ()):
        d = dict(r)
        for k in ("fibo", "zones", "ob", "resultats"):
            try:
                d[k] = json.loads(d[k]) if d[k] else ({} if k == "resultats" else None)
            except ValueError:
                d[k] = None
        out.append(d)
    return out


# ------------------------------------------------------------------ OB calculés sur les bougies M15 de MT5
CLES_OB_CALCULES = ("ob_1_bougie", "ob_contre_dessus", "ob_contre_dessous", "ob_base_dessus", "ob_base_dessous")


def OB_CALCULES(achat):
    c = "baissier" if achat else "haussier"
    return (("ob_1_bougie", "OB 1 bougie"), ("ob_contre_dessus", f"OB {c} au-dessus du 0,618"),
            ("ob_contre_dessous", f"OB {c} en dessous du 0,618"), ("ob_base_dessus", "OB toutes couleurs au-dessus du 0,618"),
            ("ob_base_dessous", "OB toutes couleurs en dessous du 0,618"))


def ob_calcules_invalides(fibo, niveaux):
    """Backtests déjà enregistrés : True si la bougie du 1 dépassait à elle seule le 0,618 (OB 1 bougie dont l'entrée
    est au-delà du 0,618) -> les 5 OB calculés ne comptent pas dans le Labo (Tim 05/12)."""
    if not fibo or fibo.get("n618") is None:
        return False
    z = next((z for z in niveaux or [] if z.get("cle") == "ob_1_bougie"), None)
    if not z:
        return False
    if z.get("invalide"):
        return True
    achat = fibo.get("sens") == "achat"
    px = z.get("haut") if achat else z.get("bas")
    return px is not None and (px >= fibo["n618"] if achat else px <= fibo["n618"])

# (mêmes règles que l'extension V2 avant le 26/11 ; demande Baptiste : niveaux basés sur le M15, sans toucher
#  à l'unité de temps du graphique TradingView)
def zones_bougies(fibo, ob, bars, dur=900, ut="M15"):
    """Niveaux calculés sur les bougies M15 de MT5 (règles de Baptiste, screens USDCAD du 28/11/2026). Achat :
      - base de TOUS les OB = le 1 du Fibo (la mèche la plus basse) ; vente : le haut du Fibo ;
      - OB 1 bougie = la bougie de la mèche la plus basse (quelle que soit sa couleur), du 1 à son haut ;
      - à partir de cette bougie on remonte le temps : « toutes couleurs » = toutes les bougies, « baissier » = les
        bougies baissières qui se suivent (en vente : haussières). « En dessous du 0,618 » = tant que leur haut reste
        sous le 0,618 ; « au-dessus » = pareil, mais si une bougie passe au-dessus du 0,618 on la prend aussi (puis
        on s'arrête). Haut de l'OB = le plus haut des bougies prises. Si on ne peut pas passer au-dessus, au-dessus
        = en dessous (le max de bougies possible).
      - on s'arrête dès qu'une bougie repasse sous la base de l'OB (le 1 du Fibo ; en vente : au-dessus) : mouvement
        en 2 fois, on ne va pas chercher une bougie de la 1re impulsion (Baptiste 24/12).
    `ob` (rectangle tracé) n'est plus utilisé : l'OB classique vient du Fibo (1 → 0,618). bars = [{t (UTC), o, h, l, c}]."""
    achat = fibo["sens"] == "achat"
    n618 = fibo["n618"]
    base = fibo["bas"] if achat else fibo["haut"]
    r6 = lambda x: round(float(x), 6)
    mot = "baissière" if achat else "haussière"
    contre = (lambda b: b["c"] < b["o"]) if achat else (lambda b: b["c"] > b["o"])
    bord = (lambda b: b["h"]) if achat else (lambda b: b["l"])                 # côté entrée d'une bougie
    dedans = (lambda b: b["h"] < n618) if achat else (lambda b: b["l"] > n618)  # sous le 0,618 (au-dessus en vente)
    dessous_base = (lambda b: b["l"] < base) if achat else (lambda b: b["h"] > base)   # repasse sous le 1 du Fibo
    zones = []

    def ajoute(cle, nom, entree, detail):
        z = None if entree is None else ({"haut": r6(entree), "bas": r6(base)} if achat else {"haut": r6(base), "bas": r6(entree)})
        zones.append({"cle": cle, "nom": nom, "ut": ut, "haut": z["haut"] if z else None, "bas": z["bas"] if z else None,
                      "detail": detail})

    def heure(b):
        try:
            from . import marche
            return marche.paris(b["t"]).strftime("%d/%m %Hh%M")
        except Exception:
            return ""

    tri = sorted(bars, key=lambda b: b["t"])
    # bougie du 1 : la mèche extrême autour du point 1 du Fibo (±2 bougies), sinon sur toute la période
    pres = [b for b in tri if fibo["debut"] - 2 * dur <= b["t"] <= fibo["debut"] + dur] or [b for b in tri if b["t"] <= fibo["fin"]]
    if not pres:
        for cle, nom in OB_CALCULES(achat):
            ajoute(cle, nom, None, "pas de bougies M15 dans MT5")
        return zones
    bas1 = min(pres, key=lambda b: b["l"]) if achat else max(pres, key=lambda b: b["h"])
    i1 = tri.index(bas1)
    if not dedans(bas1):
        # Tim 05/12 : la bougie du 1 dépasse à elle seule le 0,618 (grosse bougie de news qui mèche par-dessus l'OB) :
        # ce n'est pas un vrai OB, et tous les OB calculés en partent -> non valables, hors du Labo
        pourquoi = (f"non valable : la bougie du {'plus bas' if achat else 'plus haut'} ({heure(bas1)}) dépasse à elle seule "
                    f"le 0,618 (grosse bougie de news ?)")
        for cle, nom in OB_CALCULES(achat):
            ajoute(cle, nom, None, pourquoi)
        for z in zones:
            z["invalide"] = True
        return zones
    ajoute("ob_1_bougie", "OB 1 bougie", bord(bas1), f"bougie du {'plus bas' if achat else 'plus haut'} ({heure(bas1)})")

    def remonte(baissier, au_dessus):
        prises = [bas1]
        for b in reversed(tri[:i1]):
            if dessous_base(b):                # Baptiste 24/12 : mouvement en 2 fois, on ne repasse pas sous la base de
                break                          # l'OB pour aller chercher une bougie plus loin : arrêt à la dernière au-dessus
            if baissier and not contre(b):
                break
            if dedans(b):
                prises.append(b)
                continue
            if au_dessus:                      # elle passe le 0,618 : on la prend, et on s'arrête là
                prises.append(b)
            break
        return prises

    nomc = "baissier" if achat else "haussier"
    for cle, nom, baissier, au_dessus in (("ob_contre_dessus", f"OB {nomc} au-dessus du 0,618", True, True),
                                          ("ob_contre_dessous", f"OB {nomc} en dessous du 0,618", True, False),
                                          ("ob_base_dessus", "OB toutes couleurs au-dessus du 0,618", False, True),
                                          ("ob_base_dessous", "OB toutes couleurs en dessous du 0,618", False, False)):
        prises = remonte(baissier, au_dessus)
        bout = (max if achat else min)(bord(b) for b in prises)
        n = len(prises) - 1
        quoi = f"{n} bougie{'s' if n > 1 else ''} {mot if baissier else ''}".replace("  ", " ").strip()
        det = (f"de la bougie du {heure(prises[-1])} à celle du {'plus bas' if achat else 'plus haut'} ({quoi} en plus)" if n
               else f"aucune bougie {mot + ' ' if baissier else ''}avant celle du {'plus bas' if achat else 'plus haut'} : = OB 1 bougie")
        if au_dessus and n and not dedans(prises[-1]):
            det += " · passe au-dessus du 0,618" if achat else " · passe en dessous du 0,618"
        ajoute(cle, nom, bout, det)
    return zones
