# -*- coding: utf-8 -*-
"""Calculs du desk V2 à partir des données brutes de MT5 (aucun accès MT5 ici).

Heures : les `time` de MT5 sont en HEURE SERVEUR du broker. `dec_h` = décalage serveur − UTC
(voir mt5_source.decalage_serveur) ; on le retire pour obtenir de vrais horodatages UTC.
"""
import json
import time

ENTREE, SORTIE, INOUT, SORTIE_PAR = 0, 1, 2, 3   # deal.entry
ACHAT, VENTE, BALANCE = 0, 1, 2                  # deal.type (2 = dépôt / retrait)


def _net(d):
    return (d.get("profit") or 0) + (d.get("commission") or 0) + (d.get("swap") or 0) + (d.get("fee") or 0)


def _utc(ts, dec_h):
    return int(ts - (dec_h or 0) * 3600)


def debut_jour_serveur(dec_h, maintenant=None):
    """Minuit du jour en cours, en heure serveur (le « jour de trading » du broker), renvoyé en UTC."""
    now = maintenant if maintenant is not None else time.time()
    srv = now + (dec_h or 0) * 3600
    return int(srv // 86400 * 86400 - (dec_h or 0) * 3600)


RAISONS = {4: "sl", 5: "tp", 6: "stop out"}        # deal.reason (DEAL_REASON_SL / TP / SO) ; sinon fermeture à la main


def _moyen(deals):
    v = sum(d.get("volume") or 0 for d in deals)
    return round(sum((d.get("price") or 0) * (d.get("volume") or 0) for d in deals) / v, 6) if v else None


IGNORES = lambda: set()   # positions à ne pas compter (trade d'activation…, Tim 08/12) : branché par main.py


def trades_fermes(deals, dec_h, stops=None):
    """Regroupe les deals par position (entrée + sorties partielles) : 1 ligne par position fermée.
    Les positions « ignorées » (IGNORES) n'apparaissent nulle part dans les stats ; la balance, elle, reste la vraie."""
    par_pos = {}
    ign = IGNORES()
    for d in deals:
        if d.get("type") not in (ACHAT, VENTE):
            continue
        p = par_pos.setdefault(d.get("position_id"), {"entrees": [], "sorties": []})
        (p["sorties"] if d.get("entry") in (SORTIE, SORTIE_PAR, INOUT) else p["entrees"]).append(d)
    out = []
    stops = stops or {}
    for pid, p in par_pos.items():
        if not p["sorties"] or str(pid) in ign:
            continue                                  # position encore ouverte, ou ignorée
        tous = p["entrees"] + p["sorties"]
        ref = p["entrees"][0] if p["entrees"] else p["sorties"][0]
        # sens de la position : celui du deal d'entrée (une sortie d'achat est une vente)
        sens = ref.get("type") if p["entrees"] else (VENTE if ref.get("type") == ACHAT else ACHAT)
        fin = max(p["sorties"], key=lambda d: d.get("time_msc") or d.get("time") or 0)
        debut = min(p["entrees"] or p["sorties"], key=lambda d: d.get("time_msc") or d.get("time") or 0)
        # risque en argent (Tim 12/12) : stop posé avec l'ordre d'ouverture → R réel = résultat ÷ risque
        risque = None
        sl, pe, ps = stops.get(debut.get("order")), _moyen(p["entrees"]), _moyen(p["sorties"])
        if sl and pe and ps and abs(pe - sl) > 0:
            r_prix = (1 if sens == ACHAT else -1) * (ps - pe) / abs(pe - sl)
            brut = sum(d.get("profit") or 0 for d in tous)
            if abs(r_prix) >= 0.1 and brut and (brut > 0) == (r_prix > 0):
                risque = round(brut / r_prix, 2)
        out.append({
            "position": pid, "symbole": ref.get("symbol"), "sens": "BUY" if sens == ACHAT else "SELL", "risque": risque,
            "lots": round(sum(d.get("volume") or 0 for d in p["sorties"]), 2),
            "pnl": round(sum(_net(d) for d in tous), 2),
            "ferme_utc": _utc(fin.get("time") or 0, dec_h),
            "ouvert_utc": _utc(debut.get("time") or 0, dec_h),
            "entree_complete": bool(p["entrees"]),  # False = entrée hors de la période demandée
            "prix_entree": _moyen(p["entrees"]), "prix_sortie": _moyen(p["sorties"]),
            "raison": RAISONS.get(fin.get("reason")),  # comment la position s'est fermée (fiche du trade, Tim 07/12)
        })
    out.sort(key=lambda t: t["ferme_utc"], reverse=True)
    return out


def _sym(s):
    """Nom nu du symbole (EURUSD.r, EURUSD+ -> EURUSD) pour reconnaître le même trade sur deux brokers."""
    s = (s or "").upper()
    return s[:6] if len(s) > 6 and s[:6].isalpha() else s


def un_r_compte(reglages, capital, positions):
    """1 R d'un compte : réglage « 1 R en argent », sinon le risque médian de tes derniers trades (stop réel),
    sinon 2,5 % du capital (2 % au-dessus de 25 000). Renvoie (montant, d'où il vient)."""
    fixe = float((reglages or {}).get("risque_r") or 0)
    if fixe:
        return round(fixe, 2), "réglage"
    rs = sorted(t["risque"] for t in sorted(positions, key=lambda t: t["ferme_utc"])[-20:] if t.get("risque"))
    if rs:
        return round(rs[len(rs) // 2], 2), "trades"
    return round(capital * (0.025 if capital <= 25000 else 0.02), 2), "auto"


def _r_groupe(g, un_r):
    """R d'un trade : sur chaque compte, résultat ÷ risque réel (sinon ÷ 1 R du compte), puis moyenne des comptes
    concernés (le même trade copié sur 2 comptes qui touche son stop = −1 R, pas −2)."""
    vals = []
    for k, pnl in g["_pnl_c"].items():
        risque = g["_risque_c"].get(k)
        u = risque if risque else (un_r.get(k) if isinstance(un_r, dict) else un_r)
        if u:
            vals.append(pnl / u)
    return round(sum(vals) / len(vals), 2) if vals else None


def regrouper(trades, un_r=None):
    """UN trade = une idée de trade (demande de Tim 05/12) : les positions sur la même paire, dans le même sens,
    ouvertes en même temps (la suivante s'ouvre avant que la précédente soit fermée) sont rassemblées : ordre
    complété en 2 fois pour avoir le bon nombre de lots, ou le même trade copié sur plusieurs comptes.
    Un nouveau trade pris APRÈS la clôture du précédent reste un trade à part. Chaque trade d'entrée peut porter
    « compte » : la liste des comptes concernés est gardée. Renvoie la même forme que trades_fermes (+ n_positions,
    comptes, pnl_par_compte), du plus récent au plus ancien."""
    groupes = []
    for t in sorted(trades, key=lambda t: (t.get("ouvert_utc") or t["ferme_utc"])):
        cle = (_sym(t.get("symbole")), t.get("sens"))
        debut = t.get("ouvert_utc") or t["ferme_utc"]
        g = next((g for g in groupes if g["_cle"] == cle and debut < g["ferme_utc"]), None)
        if g is None:
            g = {**t, "_cle": cle, "symbole": cle[0] or t.get("symbole"), "positions": [], "comptes": [],
                 "pnl_par_compte": {}, "lots": 0.0, "pnl": 0.0, "ouvert_utc": debut, "_pnl_c": {}, "_risque_c": {}, "_sans": set()}
            groupes.append(g)
        g["positions"].append(t.get("position"))
        if g["positions"][:-1]:                     # prix moyens pondérés par les lots
            for k in ("prix_entree", "prix_sortie"):
                if g.get(k) is not None and t.get(k) is not None and (g["lots"] + (t.get("lots") or 0)):
                    g[k] = round((g[k] * g["lots"] + t[k] * (t.get("lots") or 0)) / (g["lots"] + (t.get("lots") or 0)), 6)
            if t.get("raison") != g.get("raison"):
                g["raison"] = g.get("raison") or t.get("raison")
        kc = t.get("compte")
        g["_pnl_c"][kc] = g["_pnl_c"].get(kc, 0) + (t.get("pnl") or 0)
        if t.get("risque") and kc not in g["_sans"]:
            g["_risque_c"][kc] = g["_risque_c"].get(kc, 0) + t["risque"]
        else:                                       # une position sans stop connu : 1 R du compte pour ce compte
            g["_sans"].add(kc); g["_risque_c"].pop(kc, None)
        g["lots"] = round(g["lots"] + (t.get("lots") or 0), 2)
        g["pnl"] = round(g["pnl"] + (t.get("pnl") or 0), 2)
        g["ferme_utc"] = max(g["ferme_utc"], t["ferme_utc"])
        g["ouvert_utc"] = min(g["ouvert_utc"], debut)
        if t.get("compte") is not None:
            if t["compte"] not in g["comptes"]:
                g["comptes"].append(t["compte"])
            g["pnl_par_compte"][t["compte"]] = round(g["pnl_par_compte"].get(t["compte"], 0) + (t.get("pnl") or 0), 2)
    for g in groupes:
        g["r"] = _r_groupe(g, un_r)
        # risque du trade (un seul compte, stop connu partout) : sert si le trade est regroupé à nouveau (« Tous »)
        g["risque"] = round(sum(g["_risque_c"].values()), 2) if len(g["_pnl_c"]) == 1 and not g["_sans"] and g["_risque_c"] else None
        g["r_estime"] = bool(g["_sans"])
        for k in ("_pnl_c", "_risque_c", "_sans"):
            g.pop(k, None)
        g.pop("_cle", None)
        g["n_positions"] = len(g["positions"])
        g["position"] = g["positions"][0]
    groupes.sort(key=lambda t: t["ferme_utc"], reverse=True)
    return groupes


def _moy_r(L):
    v = [t["r"] for t in L if t.get("r") is not None]
    return round(sum(v) / len(v), 2) if v else None


def jours_r(trades, jour):
    """R par jour (heure de Paris) + baisse max en R, trades dans l'ordre de clôture."""
    par, cumul, pic, dd = {}, 0.0, 0.0, 0.0
    for t in sorted(trades, key=lambda t: t["ferme_utc"]):
        if t.get("r") is None:
            continue
        k = jour(t["ferme_utc"])
        par[k] = round(par.get(k, 0) + t["r"], 2)
        cumul += t["r"]; pic = max(pic, cumul); dd = min(dd, cumul - pic)
    return par, round(dd, 2)


def stats_trades(trades):
    """n, gagnants, réussite, gain / perte moyens, meilleur, pire d'une liste de trades (déjà regroupés)."""
    gagnants = [t for t in trades if t["pnl"] > 0]
    perdants = [t for t in trades if t["pnl"] < 0]
    return {"n": len(trades), "gagnants": len(gagnants),
            "reussite": round(len(gagnants) / len(trades) * 100, 1) if trades else 0,
            "gain_moyen": round(sum(t["pnl"] for t in gagnants) / len(gagnants), 2) if gagnants else 0,
            "perte_moyenne": round(sum(t["pnl"] for t in perdants) / len(perdants), 2) if perdants else 0,
            "gain_moyen_r": _moy_r(gagnants), "perte_moyenne_r": _moy_r(perdants), "r": round(sum(t.get("r") or 0 for t in trades), 2),
            "meilleur": max(trades, key=lambda t: t["pnl"], default=None),
            "pire": min(trades, key=lambda t: t["pnl"], default=None)}


def depots(deals_tout):
    """Dépôts / retraits (deals de type BALANCE) sur tout l'historique : total et premier dépôt (= capital de départ)."""
    mouvements = sorted((d for d in deals_tout if d.get("type") == BALANCE),
                        key=lambda d: d.get("time_msc") or (d.get("time") or 0) * 1000)
    premier = next((_net(d) for d in mouvements if _net(d) > 0), None)
    return round(sum(_net(d) for d in mouvements), 2), premier


def courbe_pnl(deals, balance, flottant, total_depots, dec_h, maintenant=None):
    """Courbe du GAIN cumulé depuis le départ (0 = capital de départ), sans les dépôts / retraits.

    1 point par trade (tous les deals d'une position regroupés : entrée, sorties partielles, frais),
    placé à l'heure de sa dernière sortie, + un point « maintenant » avec le flottant.
    Valeur finale = gains réalisés depuis l'ouverture du compte (balance − dépôts) + flottant ;
    on remonte le temps avec les trades de la période pour trouver la valeur de départ.
    """
    now = int(maintenant if maintenant is not None else time.time())
    trades = {}
    for d in deals:
        if d.get("type") == BALANCE or not _net(d):
            continue
        t = trades.setdefault(d.get("position_id") or d.get("ticket"), {"pnl": 0.0, "t": 0, "symbole": d.get("symbol")})
        t["pnl"] += _net(d)
        t["t"] = max(t["t"], _utc(d.get("time") or 0, dec_h))
    ev = sorted(trades.values(), key=lambda t: t["t"])
    realise = balance - total_depots
    v = realise - sum(t["pnl"] for t in ev)
    pts = [{"t": (ev[0]["t"] - 1) if ev else now - 86400, "v": round(v, 2), "type": "debut"}]
    for t in ev:
        v += t["pnl"]
        pts.append({"t": t["t"], "v": round(v, 2), "type": "trade", "symbole": t["symbole"], "pnl": round(t["pnl"], 2)})
    pts.append({"t": now, "v": round(realise + flottant, 2), "type": "maintenant", "pnl": round(flottant, 2)})
    return pts


def drawdown(courbe, capital):
    """Drawdown actuel (%) par rapport au plus haut de la courbe (en équité = capital + gain)."""
    if not courbe:
        return 0.0, None
    pic = max(p["v"] for p in courbe)
    actuel = courbe[-1]["v"]
    base = (capital or 0) + pic
    return (round((actuel - pic) / base * 100, 2) if base else 0.0), pic


def dashboard(compte, positions, deals, dec_h, jours, capital, total_depots, limite_dd_pct=10.0, maintenant=None, stops=None, un_r=None):
    now = maintenant if maintenant is not None else time.time()
    balance, equite = compte.get("balance") or 0, compte.get("equity") or 0
    flottant = compte.get("profit") or 0
    debut = debut_jour_serveur(dec_h, now)

    trades = regrouper(trades_fermes(deals, dec_h, stops), un_r)   # 1 trade = 1 idée (ordres complétés rassemblés)
    ferme_jour = sum(t["pnl"] for t in trades if t["ferme_utc"] >= debut)
    # balance au début du jour = balance actuelle − tout ce qui a été réalisé depuis minuit serveur
    realise_jour = sum(_net(d) for d in deals if _utc(d.get("time") or 0, dec_h) >= debut)
    balance_debut = balance - realise_jour
    pnl_jour = realise_jour + flottant

    courbe = courbe_pnl(deals, balance, flottant, total_depots, dec_h, now)
    _, pic = drawdown(courbe, capital)
    gain_total = courbe[-1]["v"]
    # Règle FTMO (demande Baptiste 27/11) : drawdown = perte par rapport au CAPITAL DE DÉPART (pas depuis le plus haut),
    # perte du jour = perte depuis le début de la journée (réalisé + flottant), elle aussi en % du capital de départ.
    dd = round(min(0.0, gain_total) / capital * 100, 2) if capital else 0.0
    perte_jour_pct = round(min(0.0, pnl_jour) / capital * 100, 2) if capital else 0.0

    pos = [{
        "ticket": p.get("ticket"), "symbole": p.get("symbol"), "sens": "BUY" if p.get("type") == ACHAT else "SELL",
        "lots": p.get("volume"), "entree": p.get("price_open"), "prix": p.get("price_current"),
        "sl": p.get("sl") or None, "tp": p.get("tp") or None, "swap": p.get("swap") or 0,
        "pnl": round((p.get("profit") or 0) + (p.get("swap") or 0), 2),
        "ouvert_utc": _utc(p.get("time") or 0, dec_h),
    } for p in positions]

    return {
        "devise": compte.get("currency") or "",
        "compte": {"login": compte.get("login"), "serveur": compte.get("server"), "nom": compte.get("name")},
        "equite": round(equite, 2), "balance": round(balance, 2), "flottant": round(flottant, 2),
        "equite_jour_pct": round(pnl_jour / balance_debut * 100, 2) if balance_debut else 0.0,
        "pnl_jour": round(pnl_jour, 2), "pnl_ferme_jour": round(ferme_jour, 2),
        "trades_jour": sum(1 for t in trades if t["ferme_utc"] >= debut),
        "capital": capital, "gain_total": round(gain_total, 2),
        "gain_total_pct": round(gain_total / capital * 100, 2) if capital else None,
        "drawdown_pct": dd, "drawdown_limite_pct": limite_dd_pct, "pic": pic,
        "perte_jour_pct": perte_jour_pct, "perte_jour": round(min(0.0, pnl_jour), 2),
        "perte_globale": round(min(0.0, gain_total), 2),
        "marge_libre": round(compte.get("margin_free") or 0, 2), "niveau_marge": compte.get("margin_level") or None,
        "positions": pos, "lots_ouverts": round(sum(p["lots"] or 0 for p in pos), 2),
        "derniers_trades": trades[:8],
        "courbe": courbe, "jours": jours, "debut_jour_utc": debut,
    }


MM_LABEL = {"1RR": "1R", "2RR": "2R", "3RR": "3R", "4RR": "4R", "PERR": "PE",
            "1RR_ON": "1R Rollover", "2RR_ON": "2R Rollover", "3RR_ON": "3R Rollover", "4RR_ON": "4R Rollover",
            "PERR_ON": "PE Rollover"}    # mêmes modes que la V1 (main.MM_LABEL)


def _dd(seq):
    """Max drawdown en R (≤ 0) d'une suite de R dans l'ordre chronologique."""
    cumul = pic = dd = 0.0
    for r in seq:
        cumul += r
        pic = max(pic, cumul)
        dd = min(dd, cumul - pic)
    return round(dd, 2)


def _bloc(seq):
    n = len(seq)
    g = sum(1 for r in seq if r > 0)
    return {"n": n, "r": round(sum(seq), 2), "reussite": round(g / n * 100, 1) if n else None,
            "r_moyen": round(sum(seq) / n, 2) if n else None, "dd": _dd(seq)}


def stats_backtests(lignes):
    """Chiffres clés des backtests (en R), façon page Backtest de la V1 : vue générale, courbe globale,
    par année, mois par mois, sessions par actif (avec mini-courbe), meilleur mode de gestion."""
    avec_r = [b for b in lignes if b.get("r") is not None]
    rs = [b["r"] for b in avec_r]
    gagnants = [x for x in rs if x > 0]
    perdants = [x for x in rs if x < 0]
    cumul, courbe = 0.0, [{"t": None, "v": 0.0, "type": "debut"}]
    for b in avec_r:
        cumul += b["r"]
        courbe.append({"t": b.get("ouvert"), "v": round(cumul, 2), "type": "trade",
                       "symbole": b.get("symbole"), "pnl": round(b["r"], 2)})

    par_an, par_mois, actifs, modes = {}, {}, {}, {}
    for b in avec_r:
        o = b.get("ouvert") or ""
        par_an.setdefault(o[:4], []).append(b["r"])
        par_mois.setdefault(o[:7], []).append(b["r"])
    for b in lignes:                                  # carte d'actif : AUSSI les backtests sans résultat (MM à calculer)
        o = b.get("ouvert") or ""
        a = actifs.setdefault(b.get("symbole") or "?", {"seq": [], "debut": o, "fin": o, "sans_r": 0, "annules": 0})
        if b.get("invalide"):                         # TP touché avant l'OB (Tim 10/12) : visible mais pas compté
            a["annules"] += 1
        elif b.get("r") is None:
            a["sans_r"] += 1
        else:
            a["seq"].append(b["r"])
        a["debut"], a["fin"] = min(a["debut"] or o, o), max(a["fin"] or o, o)
    for b in lignes:                                  # meilleur mode de gestion (MM calculé par la V1)
        try:
            mm = json.loads(b.get("mm") or "{}")
        except ValueError:
            continue
        for k, v in (mm.items() if isinstance(mm, dict) else ()):
            r = v.get("r") if isinstance(v, dict) else None
            if k in MM_LABEL and isinstance(r, (int, float)):
                modes[k] = modes.get(k, 0.0) + r

    annees = sorted(k for k in par_an if k)
    mois = []
    for an in annees:
        cases = []
        for m in range(1, 13):
            sq = par_mois.get(f"{an}-{m:02d}")
            cases.append({"n": len(sq), "r": round(sum(sq), 1),
                          "reussite": round(sum(1 for x in sq if x > 0) / len(sq) * 100)} if sq else None)
        mois.append({"annee": an, "cases": cases, "total": round(sum(par_an[an]), 1)})
    meilleur = max(modes.items(), key=lambda kv: kv[1]) if modes else None
    n = len(rs)
    return {
        "n": sum(1 for b in lignes if not b.get("invalide")), "n_avec_r": n,
        "reussite": round(len(gagnants) / n * 100, 1) if n else None,
        "r_total": round(sum(rs), 2), "r_moyen": round(sum(rs) / n, 2) if n else None,
        "gain_moyen": round(sum(gagnants) / len(gagnants), 2) if gagnants else None,
        "perte_moyenne": round(sum(perdants) / len(perdants), 2) if perdants else None,
        "dd_max_r": _dd(rs),
        "debut": avec_r[0].get("ouvert") if avec_r else None, "fin": avec_r[-1].get("ouvert") if avec_r else None,
        "meilleur_mode": {"cle": meilleur[0], "nom": MM_LABEL[meilleur[0]], "r": round(meilleur[1], 1)} if meilleur else None,
        "courbe": courbe,
        "par_annee": [{"annee": an, **_bloc(par_an[an])} for an in annees],
        "mois": mois,
        "actifs": sorted(({"symbole": k, **_bloc(v["seq"]), "seq": [round(x, 2) for x in v["seq"]],
                           "debut": v["debut"], "fin": v["fin"], "sans_r": v["sans_r"], "annules": v["annules"]} for k, v in actifs.items()),
                         key=lambda a: a["r"], reverse=True),
    }


# ------------------------------------------------------------------ onglet Comptes (demande de Tim 02/12/2026)
def resume_compte(compte, positions, deals, dec_h, capital, mois, reglages, paris, maintenant=None, stops=None, nom=None):
    """Où en est un compte : solde, mois choisi (gain, trades, jours), payouts (retraits lus dans MT5),
    prochain payout possible (réglages : rythme en jours, part du trader), limites perte du jour / perte max.
    `paris(t_utc)` -> datetime naïf de Paris ; `mois` = 'AAAA-MM'."""
    from datetime import date, timedelta
    now = maintenant if maintenant is not None else time.time()
    balance, equite = compte.get("balance") or 0, compte.get("equity") or 0
    flottant = compte.get("profit") or 0
    capital = capital or 10000
    j = lambda t: paris(t).date().isoformat()
    aujourdhui = paris(now).date()

    positions_fermees = sorted(({**t, "compte": nom} for t in trades_fermes(deals, dec_h, stops)), key=lambda t: t["ferme_utc"])
    un_r, un_r_src = un_r_compte(reglages, capital or 10000, positions_fermees)
    trades = sorted(regrouper(positions_fermees, un_r), key=lambda t: t["ferme_utc"])   # 1 trade = 1 idée
    du_mois = [t for t in trades if j(t["ferme_utc"])[:7] == mois]
    par_jour, cumul, pic, dd, seq = {}, 0.0, 0.0, 0.0, [0.0]
    for t in du_mois:
        k = j(t["ferme_utc"])
        par_jour[k] = round(par_jour.get(k, 0) + t["pnl"], 2)
        cumul += t["pnl"]
        seq.append(round(cumul, 2))
        pic = max(pic, cumul)
        dd = min(dd, cumul - pic)
    st = stats_trades(du_mois)
    par_jour_r, dd_r = jours_r(du_mois, j)

    mouvements = sorted((d for d in deals if d.get("type") == BALANCE), key=lambda d: d.get("time") or 0)
    retraits = [{"jour": j(_utc(d.get("time") or 0, dec_h)), "montant": round(-_net(d), 2)} for d in mouvements if _net(d) < 0]
    part = float(reglages.get("part_pct") or 80) / 100
    for p in retraits:
        p["part"] = round(p["montant"] * part, 2)

    debut = reglages.get("debut_cycle") or ""
    if retraits and retraits[-1]["jour"] > debut:
        debut = retraits[-1]["jour"]
    if not debut and trades:
        debut = j(trades[0]["ferme_utc"])
    cycle = int(float(reglages.get("cycle_jours") or 14))
    prochain = None
    if debut:
        try:
            prochain = (date.fromisoformat(debut[:10]) + timedelta(days=cycle)).isoformat()
        except ValueError:
            prochain = None
    gain = balance - capital
    debut_jour = debut_jour_serveur(dec_h, now)
    realise_jour = sum(_net(d) for d in deals if d.get("type") in (ACHAT, VENTE) and _utc(d.get("time") or 0, dec_h) >= debut_jour)
    pnl_jour = realise_jour + flottant
    return {
        "devise": compte.get("currency") or "", "login": compte.get("login"), "serveur": compte.get("server"),
        "solde": round(balance, 2), "equite": round(equite, 2), "flottant": round(flottant, 2), "capital": capital,
        "gain_total": round(gain, 2), "gain_total_pct": round(gain / capital * 100, 2),
        "positions": len(positions or []),
        "mois": {"pnl": round(cumul, 2), "pct": round(cumul / capital * 100, 2), **st,
                 "positions_mois": sum(1 for t in positions_fermees if j(t["ferme_utc"])[:7] == mois),
                 # positions fermées du mois (avant regroupement) : rassemblées entre comptes par /api/mes-comptes
                 "_positions": [t for t in positions_fermees if j(t["ferme_utc"])[:7] == mois],
                 "baisse_max": round(dd, 2), "par_jour": par_jour, "courbe": seq,
                 "par_jour_r": par_jour_r, "baisse_max_r": dd_r, "r_estimes": sum(1 for t in du_mois if t.get("r_estime"))},
        "un_r": un_r, "un_r_src": un_r_src,
        "payouts": retraits,
        "payouts_mois": [p for p in retraits if p["jour"][:7] == mois],
        "cycle": {"debut": debut or None, "jours": cycle, "prochain": prochain,
                  "dans_jours": (date.fromisoformat(prochain) - aujourdhui).days if prochain else None,
                  "profit": round(gain, 2), "part_estimee": round(max(0.0, gain) * part, 2)},
        "perte_jour_pct": round(min(0.0, pnl_jour) / capital * 100, 2),
        "perte_max_pct": round(min(0.0, equite - capital) / capital * 100, 2),
    }
