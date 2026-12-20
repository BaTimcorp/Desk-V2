# -*- coding: utf-8 -*-
"""Annulation auto des ordres STOP (règle de Baptiste, 25/11/2026).

Un Buy Stop posé au-dessus d'un OB : si le prix redescend toucher le BAS de l'OB avant de déclencher l'ordre,
le setup est invalidé -> l'ordre est supprimé. Sell Stop : même chose avec le HAUT de l'OB.
Les ordres surveillés sont dans la table « surveillances » (ordres.surveiller). Ce fil les vérifie chaque
seconde, tant que le desk tourne (même navigateur fermé, et de nouveau après un redémarrage).
« Touché » = prix actuel (bid) OU plus bas / plus haut d'une bougie M1 commencée après la pose de l'ordre
(un aller-retour entre deux vérifications est donc vu aussi).
Il n'annule QUE l'ordre surveillé, et seulement sur un compte où les ordres sont permis (démo, pas prop firm).
"""
import threading
import time

from . import mt5_source, ordres, stockage

PAUSE = 1.0                     # secondes entre deux vérifications quand des ordres sont surveillés
_etat = {"fil": None, "dernier_refus": {}}


def demarrer(charger_config):
    if _etat["fil"] or not mt5_source.disponible():
        return
    t = threading.Thread(target=_boucle, args=(charger_config,), daemon=True, name="annulation-auto")
    _etat["fil"] = t
    t.start()


def _boucle(charger_config):
    while True:
        try:
            n = verifier(charger_config)
        except Exception as e:                    # le fil ne doit jamais mourir
            ordres._trace(f"annulation auto : {e}")
            n = 0
        time.sleep(PAUSE if n else 3)


def _maj(sid, statut, prix=None):
    db = stockage.connexion()
    with db:
        db.execute("UPDATE surveillances SET statut=?, prix_touche=?, fin_le=datetime('now','localtime') WHERE id=?",
                   (statut, prix, sid))
    db.close()


def _prix_extreme(s, o):
    """Plus bas (Buy Stop) ou plus haut (Sell Stop) depuis la pose de l'ordre."""
    achat = s["sens"] == "BUY"
    px = []
    tick = ordres._d(ordres._appel("symbol_info_tick", s["symbole"]))
    if tick and tick.get("bid"):
        px.append(float(tick["bid"]))
    pose = int(o.get("time_setup") or 0)          # heure serveur, comme les bougies
    rates = ordres._appel("copy_rates_from_pos", s["symbole"], mt5_source.mt5.TIMEFRAME_M1, 0, 3)
    for r in (rates if rates is not None else ()):
        if pose and int(r["time"]) >= pose:
            px.append(float(r["low"] if achat else r["high"]))
    if not px:
        return None
    return min(px) if achat else max(px)


def verifier(charger_config, compte=None):
    """Une vérification de tous les ordres surveillés (ou de ceux de `compte`). Renvoie le nombre d'ordres surveillés."""
    actives = [s for s in ordres.surveillances_actives().values() if compte is None or s["compte"] == compte]
    if not actives:
        return 0
    comptes = {c.get("nom"): c for c in charger_config().get("comptes") or []}
    for s in actives:
        cfg = comptes.get(s["compte"]) or next(iter(comptes.values()), None)
        if not cfg:
            continue
        try:
            mt5_source.utiliser_compte(cfg)
            with mt5_source._verrou:
                o = ordres._appel("orders_get", ticket=int(s["ticket"]))
                if not o:                         # déclenché (devenu position) ou supprimé à la main
                    _maj(s["id"], "déclenché ou retiré")
                    continue
                touche = _prix_extreme(s, ordres._d(o[0]))
                if touche is None:
                    continue
                if (touche <= s["niveau"]) if s["sens"] == "BUY" else (touche >= s["niveau"]):
                    ordres.annuler_auto(cfg, s["ticket"], s["symbole"])
                    _maj(s["id"], "annulé", touche)
                    ordres._trace(f"annulation auto : ordre {s['ticket']} {s['symbole']} annulé, le prix ({touche}) "
                                  f"a touché {s['niveau']}")
        except ordres.Refus as e:
            if "prop firm" in str(e).lower() or "démo" in str(e):
                _maj(s["id"], f"erreur : {e}"[:200])       # compte où les ordres sont interdits : on arrête
            elif _etat["dernier_refus"].get(s["id"]) != str(e):
                _etat["dernier_refus"][s["id"]] = str(e)   # ex. Algo Trading coupé : on réessaie chaque seconde
                ordres._trace(f"annulation auto : ordre {s['ticket']} pas encore annulé : {e}")
        except Exception:
            mt5_source.oublier()
    return len(actives)


def recentes(heures=6):
    """Annulations auto des dernières heures (pour les notifications du Dashboard)."""
    db = stockage.connexion()
    rows = [dict(r) for r in db.execute(
        "SELECT * FROM surveillances WHERE statut='annulé' AND fin_le >= datetime('now','localtime', ?) "
        "ORDER BY fin_le DESC", (f"-{int(heures)} hours",))]
    db.close()
    return rows
