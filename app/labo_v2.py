"""Labo V2 (Tim 08/12) : mesures calculées sur chaque backtest V2 + regroupements pour les onglets du Labo.

Mesures par trade (calculées avec les bougies du backtest, gardées dans brut["labo"]) :
  - correction : propreté = chemin en ligne droite / chemin parcouru par les clôtures M15, du 0 du Fibo jusqu'à la
    bougie qui touche ton entrée (1 = escalier droit, proche de 0 = allers-retours) ;
  - liquidité : avant de toucher l'entrée, une mèche M15 dépasse le dernier petit plus bas (achat) / plus haut (vente)
    de la correction puis la bougie clôture de l'autre côté ;
  - taille : hauteur du Fibo (0 → 1) en % du prix ;
  - excursions : jusqu'où le prix va en ta faveur / contre toi (en R) entre l'entrée et le SL ou le TP (7 jours max) ;
  - news : annonces fortes (coupe du desk) dans les 24 h après l'entrée.
La note A→D (note_ad) est ajoutée par main._completer_bt (bougies D1/H1 de MT5)."""
from statistics import median

from . import fiche_bt

VERSION = 1


def _correction(m15, t0, zero, entree, achat):
    """(propreté 0..1, liquidité oui/non, bougies) entre le 0 du Fibo et la 1re bougie M15 qui touche l'entrée."""
    apres = [c for c in m15 if c["t"] >= t0 - 899]          # la bougie M15 qui contient le 0
    touche = next((i for i, c in enumerate(apres) if (c["l"] <= entree if achat else c["h"] >= entree)), None)
    if touche is None or not apres:
        return None, None, None
    corr = apres[:touche + 1]
    chemin, prec = 0.0, zero
    for c in corr:
        chemin += abs(c["c"] - prec)
        prec = c["c"]
    propre = round(min(1.0, abs(zero - entree) / chemin), 3) if chemin else 1.0
    # liquidité : petit plus bas (achat) = bougie plus basse que les 2 d'avant et les 2 d'après ; balayé si une bougie
    # suivante (jusqu'à la touche comprise) passe dessous en mèche et clôture au-dessus.
    bas = (lambda c: c["l"]) if achat else (lambda c: -c["h"])
    clo = (lambda c: c["c"]) if achat else (lambda c: -c["c"])
    liq = False
    for i in range(2, len(corr) - 2):
        v = bas(corr[i])
        if all(v < bas(corr[j]) for j in (i - 2, i - 1, i + 1, i + 2)):
            if any(bas(c) < v and clo(c) > v for c in corr[i + 3:]):
                liq = True
                break
    return propre, liq, len(corr)


def _excursions(m1, e_ts, entree, stop, tp, achat, jours=7):
    """(mfe, mae, issue) en R : plus loin en ta faveur / plus près du stop, jusqu'au SL ou au TP."""
    risque = abs(entree - stop)
    if not risque:
        return None, None, None
    tp_r = abs(tp - entree) / risque if tp is not None else None
    mfe = mae = 0.0
    for c in m1:
        if c["t"] < e_ts or c["t"] > e_ts + jours * 86400:
            continue
        fav = ((c["h"] - entree) if achat else (entree - c["l"])) / risque
        adv = ((entree - c["l"]) if achat else (c["h"] - entree)) / risque
        if adv >= 1:                                         # stop touché (même bougie que le TP = stop, prudent)
            return round(mfe, 2), 1.0, "sl"
        mae = max(mae, adv)
        if tp_r is not None and fav >= tp_r:
            return round(tp_r, 2), round(mae, 2), "tp"
        mfe = max(mfe, fav)
    return round(mfe, 2), round(mae, 2), "aucun"


def mesures(fibo, bougies, entree, stop, tp, e_ts, news_liste):
    achat = stop < entree
    out = {"version": VERSION}
    m1 = sorted(bougies, key=lambda c: c["t"])
    mfe, mae, issue = _excursions(m1, e_ts, entree, stop, tp, achat)
    out.update(mfe=mfe, mae=mae, issue=issue)
    out["news_24h"] = sum(1 for n in news_liste or [] if 0 <= n.get("delta_min", -1) <= 1440 and n.get("cut"))
    if fibo and fibo.get("debut") and fibo.get("fin") and fibo.get("haut") is not None and fibo.get("bas") is not None:
        f_achat = fibo.get("sens") != "vente"
        zero = fibo["haut"] if f_achat else fibo["bas"]
        t0 = fiche_bt.echelle(float(max(fibo["debut"], fibo["fin"])))
        out["taille_pct"] = round(abs(fibo["haut"] - fibo["bas"]) / zero * 100, 3) if zero else None
        propre, liq, nb = _correction(fiche_bt.agreger(m1, 15), t0, zero, entree, achat)
        out.update(correction=propre, liquidite=liq, correction_bougies=nb)
    return out


# ------------------------------------------------------------------ regroupements pour le Labo
def _stats(rs):
    """n, % gagnants, R moyen, R total."""
    n = len(rs)
    return {"n": n, "gagnants": round(100 * sum(1 for r in rs if r > 0) / n) if n else None,
            "moyen": round(sum(rs) / n, 2) if n else None, "total": round(sum(rs), 2)}


def _ligne(label, trades, aide=""):
    rs = [t["r"] for t in trades]
    out = {"label": label, **_stats(rs), "aide": aide}
    for cle, annees in (("p1", ("2023", "2024")), ("p2", ("2025", "2026"))):
        out[cle] = _stats([t["r"] for t in trades if t["annee"] in annees])
    return out


def _tiers(trades, cle, noms, fmt):
    """Trois groupes de même taille selon la valeur `cle` (bornes affichées)."""
    v = sorted(t[cle] for t in trades if t.get(cle) is not None)
    if len(v) < 3:
        return [_ligne(noms[0] if v else "—", [t for t in trades if t.get(cle) is not None])] if v else []
    b1, b2 = v[len(v) // 3], v[2 * len(v) // 3]
    g = [[], [], []]
    for t in trades:
        x = t.get(cle)
        if x is None:
            continue
        g[0 if x < b1 else 1 if x < b2 else 2].append(t)
    bornes = [f"< {fmt(b1)}", f"{fmt(b1)} → {fmt(b2)}", f"≥ {fmt(b2)}"]
    return [_ligne(f"{noms[i]} ({bornes[i]})", g[i]) for i in range(3) if g[i]]


def _groupes(trades, fn, ordre=None):
    d = {}
    for t in trades:
        k = fn(t)
        if k is not None:
            d.setdefault(k, []).append(t)
    cles = [k for k in (ordre or sorted(d)) if k in d]
    return [_ligne(k, d[k]) for k in cles]


def _repartition(label, valeurs, bornes, unite="R"):
    """Répartition (n et %) de valeurs dans des tranches."""
    n = len(valeurs)
    lignes = []
    for i, (a, b) in enumerate(bornes):
        k = sum(1 for v in valeurs if v >= a and (b is None or v < b))
        nom = f"≥ {a} {unite}" if b is None else f"{a} → {b} {unite}" if a else f"< {b} {unite}"
        lignes.append({"label": nom, "n": k, "pct": round(100 * k / n) if n else None})
    return {"titre": label, "type": "repartition", "total": n, "lignes": lignes}


def _table(titre, lignes, aide=""):
    return {"titre": titre, "type": "r", "aide": aide, "lignes": lignes}


JOURS = ["Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche"]
ORDRE_NOTES = ["A", "B", "C", "D"]


def onglets(trades):
    """trades = [{r, annee, heure, jour, session, sens, symbole, ouvert, fin_ts, ouvert_ts, tendance, notes, labo, propre}]"""
    # rang du setup dans la tendance : même paire, même sens, même verticale de référence (rouge, sinon noire)
    for t in trades:
        td = t.get("tendance") or {}
        ref = td.get("rouge") or td.get("noire")
        t["ref"] = ref
        t["ref_type"] = "rouge" if td.get("rouge") else "noire" if td.get("noire") else None
        e = td.get("entree") or t.get("ouvert_ts")
        t["jours_ref"] = round((e - ref) / 86400, 1) if ref and e else None
    groupes = {}
    for t in trades:
        if t["ref"]:
            groupes.setdefault((t["symbole"], t["sens"], t["ref"]), []).append(t)
    for L in groupes.values():
        for i, t in enumerate(sorted(L, key=lambda x: x["ouvert"])):
            t["rang"] = i + 1
    avec_ref = [t for t in trades if t["ref"]]
    jours = lambda v: f"{v:g} j"
    out = {}
    out["tendance"] = {
        "info": f"{len(avec_ref)} trades sur {len(trades)} ont une verticale (rouge, sinon noire)",
        "tables": [
            _table("Temps depuis la verticale", _tiers(avec_ref, "jours_ref", ["Tendance jeune", "Tendance moyenne", "Tendance âgée"], jours),
                   "Jours entre ta verticale (rouge, sinon noire) et l'entrée, en 3 groupes de même taille"),
            _table("Rang du setup dans la tendance",
                   _groupes(avec_ref, lambda t: "1er setup" if t["rang"] == 1 else "2e setup" if t["rang"] == 2 else "3e setup" if t["rang"] == 3 else "4e et +",
                            ["1er setup", "2e setup", "3e setup", "4e et +"]),
                   "Parmi tes backtests de la même paire, même sens, depuis la même verticale"),
            _table("Verticale utilisée", _groupes(avec_ref, lambda t: "Rouge (nouveau départ)" if t["ref_type"] == "rouge" else "Noire seule",
                                                   ["Rouge (nouveau départ)", "Noire seule"])),
        ]}
    lab = lambda t, k: (t.get("labo") or {}).get(k)
    for t in trades:
        for k in ("correction", "liquidite", "taille_pct", "mfe", "mae", "issue", "news_24h", "note"):
            t["_" + k] = lab(t, k)
    out["setup"] = {
        "info": f"{sum(1 for t in trades if t['_correction'] is not None)} trades mesurés",
        "tables": [
            _table("Correction propre ou chaotique", _tiers(trades, "_correction", ["Chaotique", "Moyenne", "Propre"], lambda v: f"{v:.2f}"),
                   "Chemin en ligne droite ÷ chemin des clôtures M15, du 0 du Fibo jusqu'à ton entrée. 1 = escalier droit"),
            _table("Liquidité prise avant l'entrée", _groupes(trades, lambda t: None if t["_liquidite"] is None else "Oui" if t["_liquidite"] else "Non", ["Oui", "Non"]),
                   "Une mèche M15 passe sous le dernier petit plus bas de la correction (au-dessus du dernier petit plus haut en vente) et clôture de l'autre côté, avant ton entrée"),
            _table("Taille du setup", _tiers(trades, "_taille_pct", ["Petit", "Moyen", "Grand"], lambda v: f"{v:.2f} %"),
                   "Hauteur du Fibo (0 → 1) en % du prix"),
        ]}
    perdants = [t["_mfe"] for t in trades if t["_issue"] == "sl" and t["_mfe"] is not None]
    gagnants = [t["_mae"] for t in trades if t["_issue"] == "tp" and t["_mae"] is not None]
    out["excursions"] = {
        "info": f"{len(perdants)} trades au SL · {len(gagnants)} au TP",
        "tables": [
            _repartition("Trades au SL : jusqu'où ils sont allés en ta faveur avant", perdants, [(0, 0.25), (0.25, 0.5), (0.5, 1), (1, 1.5), (1.5, None)]),
            _repartition("Trades au TP : à quel point ils ont frôlé ton stop avant", gagnants, [(0, 0.25), (0.25, 0.5), (0.5, 0.75), (0.75, None)]),
        ]}
    out["moment"] = {
        "info": "",
        "tables": [
            _table("Session", _groupes(trades, lambda t: t.get("session") or None,
                                       ["Asie", "Francfort", "Londres", "Londres / NY", "New York", "Hors session"])),
            _table("Heure d'entrée (Paris)", _groupes(trades, lambda t: f"{t['heure']:02d} h")),
            _table("Jour", _groupes(trades, lambda t: JOURS[t["jour"]], JOURS)),
            _table("News fortes dans les 24 h après l'entrée", _groupes(trades, lambda t: None if t["_news_24h"] is None else "Aucune" if not t["_news_24h"] else "Au moins une",
                                                                         ["Aucune", "Au moins une"])),
        ]}
    out["notes"] = {
        "info": f"{sum(1 for t in trades if (t.get('notes') or {}).get('setup'))} trades notés à la main · {sum(1 for t in trades if t['_note'])} avec la note A→D calculée",
        "tables": [
            _table("Note A→D calculée (surextension + impulsion)", _groupes(trades, lambda t: t["_note"], ORDRE_NOTES),
                   "Même calcul que l'onglet Idée de trade, au moment de l'entrée du backtest"),
            _table("Ta note : tendance", _groupes(trades, lambda t: (t.get("notes") or {}).get("tendance"), ORDRE_NOTES)),
            _table("Ta note : setup M15", _groupes(trades, lambda t: (t.get("notes") or {}).get("setup"), ORDRE_NOTES)),
            _table("Ta note : confiance", _groupes(trades, lambda t: (t.get("notes") or {}).get("confiance"), ORDRE_NOTES)),
        ]}
    # setups simultanés : un autre backtest ouvert en même temps qui partage une devise
    for t in trades:
        t["_simult"] = any(u is not t and u.get("fin_ts") and t.get("fin_ts") and u["ouvert_ts"] < t["fin_ts"] and t["ouvert_ts"] < u["fin_ts"]
                           and set((t["symbole"][:3], t["symbole"][3:6])) & set((u["symbole"][:3], u["symbole"][3:6])) for u in trades)
    out["divers"] = {
        "info": "",
        "tables": [
            _table("Achat ou vente", _groupes(trades, lambda t: "Achat" if t["sens"] == "long" else "Vente", ["Achat", "Vente"])),
            _table("Setups en même temps", _groupes(trades, lambda t: "Avec un autre trade ouvert (devise commune)" if t["_simult"] else "Seul",
                                                    ["Seul", "Avec un autre trade ouvert (devise commune)"]),
                   "Un autre de tes backtests était ouvert au même moment et partage une devise"),
            _table("Ancienne case « Je l'aurais pris ? »", _groupes(trades, lambda t: None if t.get("propre") is None else "Chart propre" if t["propre"] else "Juste le setup",
                                                                     ["Chart propre", "Juste le setup"])),
        ]}
    return out
