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


def trades_fermes(deals, dec_h):
    """Regroupe les deals par position (entrée + sorties partielles) : 1 ligne par position fermée."""
    par_pos = {}
    for d in deals:
        if d.get("type") not in (ACHAT, VENTE):
            continue
        p = par_pos.setdefault(d.get("position_id"), {"entrees": [], "sorties": []})
        (p["sorties"] if d.get("entry") in (SORTIE, SORTIE_PAR, INOUT) else p["entrees"]).append(d)
    out = []
    for pid, p in par_pos.items():
        if not p["sorties"]:
            continue                                  # position encore ouverte
        tous = p["entrees"] + p["sorties"]
        ref = p["entrees"][0] if p["entrees"] else p["sorties"][0]
        # sens de la position : celui du deal d'entrée (une sortie d'achat est une vente)
        sens = ref.get("type") if p["entrees"] else (VENTE if ref.get("type") == ACHAT else ACHAT)
        fin = max(p["sorties"], key=lambda d: d.get("time_msc") or d.get("time") or 0)
        out.append({
            "position": pid, "symbole": ref.get("symbol"), "sens": "BUY" if sens == ACHAT else "SELL",
            "lots": round(sum(d.get("volume") or 0 for d in p["sorties"]), 2),
            "pnl": round(sum(_net(d) for d in tous), 2),
            "ferme_utc": _utc(fin.get("time") or 0, dec_h),
            "entree_complete": bool(p["entrees"]),  # False = entrée hors de la période demandée
        })
    out.sort(key=lambda t: t["ferme_utc"], reverse=True)
    return out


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


def dashboard(compte, positions, deals, dec_h, jours, capital, total_depots, limite_dd_pct=10.0, maintenant=None):
    now = maintenant if maintenant is not None else time.time()
    balance, equite = compte.get("balance") or 0, compte.get("equity") or 0
    flottant = compte.get("profit") or 0
    debut = debut_jour_serveur(dec_h, now)

    trades = trades_fermes(deals, dec_h)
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
        a = actifs.setdefault(b.get("symbole") or "?", {"seq": [], "debut": o, "fin": o, "sans_r": 0})
        if b.get("r") is None:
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
        "n": len(lignes), "n_avec_r": n,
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
                           "debut": v["debut"], "fin": v["fin"], "sans_r": v["sans_r"]} for k, v in actifs.items()),
                         key=lambda a: a["r"], reverse=True),
    }
