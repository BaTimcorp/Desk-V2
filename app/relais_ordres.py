# -*- coding: utf-8 -*-
"""Desk en ligne → agent du PC : transmet les DEMANDES d'ordre (Tim 20/12/2026, étape 1 : démo).

Aucun ordre MT5 n'est passé ici : l'agent (agent/ordres_distance.py) revérifie tout sur le PC et exécute.
Éteint par défaut. Pour l'allumer il faut LES DEUX : DESK_ORDRES_DISTANCE=1 sur Render (accord de Tim, et de Baptiste
selon Tim, 20/12/2026 : démo) et ordres_distance.json "actif": true sur le PC, qui donne la liste des comptes.
Jamais de renvoi automatique : si la réponse se perd, la page demande où en est la demande (`suivi`, même clé)."""
import os
import time
import uuid

from . import distant, profils_distants, stockage

LIMITE = 10                 # s entre l'arrivée de la demande ici et l'envoi au broker ; après, l'agent refuse
ACTIF = stockage.EN_LIGNE and os.environ.get("DESK_ORDRES_DISTANCE", "").strip() == "1"


class Refus(Exception):
    """Rien n'a été envoyé au broker (ou refusé par lui)."""


class Incertain(Exception):
    """On ne sait pas si l'ordre est passé."""


def comptes():
    """Logins ouverts aux ordres à distance par l'agent du profil actif."""
    if not ACTIF:
        return []
    return (distant.agent_status().get(profils_distants.current()) or {}).get("ordres") or []


def permis(compte_cfg):
    try:
        return int(compte_cfg.get("login") or 0) in comptes()
    except (TypeError, ValueError):
        return False


def _appeler(action, params, delai):
    r = distant.appel_direct("desk_ordre", (action, params), delai)
    if not r.get("ok"):
        raise (Incertain if r.get("incertain") else Refus)(r.get("refus") or "Refusé par l'agent")
    return r.get("resultat")


def lire(action, params=None, delai=30):
    """Demande sans ordre : etat, mode, pin, suivi, bot."""
    try:
        return _appeler(action, params or {}, delai)
    except distant.AgentOffline as e:
        raise Refus(f"Le PC ne répond pas ({e})")


def commander(action, login, jeton, args, cle=None):
    debut = time.monotonic()
    cle = cle or str(uuid.uuid4())
    try:
        horloge = _appeler("heure", {}, LIMITE)
    except distant.AgentOffline as e:
        raise Refus(f"Le PC ne répond pas, rien n'a été envoyé ({e})")
    reste = LIMITE - (time.monotonic() - debut)
    if reste < 1:
        raise Refus("Le PC est occupé, rien n'a été envoyé : réessaie")
    try:
        return _appeler(action, {"login": login, "jeton": jeton, "args": args, "cle": cle, "expire": horloge + reste}, 45)
    except distant.AgentOffline:
        raise Incertain("Connexion au PC perdue pendant l'envoi")
