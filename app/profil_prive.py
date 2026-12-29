# -*- coding: utf-8 -*-
"""Profils privés (demande de Tim 02/12/2026 : « chacun accède à son compte et que ce soit privé »).

- Chaque profil (Baptiste, Tim) peut avoir SON code (8 caractères au moins). Tant qu'un profil a un code,
  ses données (comptes, positions, backtests, coffre…) ne s'ouvrent qu'avec ce code, une fois par appareil
  (cookie « desk_profil_<id> », 180 jours, bouton « Verrouiller » pour le refermer). Sur le PC aussi.
- Le code est rangé HACHÉ (PBKDF2) dans la table meta (`profilcode:<id>`), partagée entre les PC et le desk
  en ligne par synchro.py : un seul code, valable partout.
- Coffre à mots de passe (`coffre:<id>`) : chiffré DANS LE NAVIGATEUR avec le code du profil (AES-GCM, clé
  PBKDF2) ; le serveur, le Drive et l'autre profil ne voient qu'un bloc illisible.
- Réglages des comptes pour l'onglet Comptes (`reglages:<id>`) : type (financé / challenge), limites,
  rythme et part des payouts… modifiables aussi en ligne.
Code oublié : pas de récupération (le coffre serait perdu) ; il faut effacer `profilcode:<id>` dans desk.db.
"""
import hashlib
import hmac
import json
import secrets
import time

from . import stockage

COOKIE = "desk_profil_"
DUREE = 180 * 86400               # code demandé une fois par appareil (Baptiste 09/12)
TOURS = 200_000
_echecs = {}                       # (ip, profil) -> [échecs, bloqué jusqu'à]


def _lire(cle):
    db = stockage.connexion()
    try:
        r = db.execute("SELECT valeur FROM meta WHERE cle=?", (cle,)).fetchone()
        return json.loads(r[0]) if r and r[0] else None
    except ValueError:
        return None
    finally:
        db.close()


def _ecrire(cle, valeur):
    db = stockage.connexion()
    try:
        with db:
            if valeur is None:
                db.execute("DELETE FROM meta WHERE cle=?", (cle,))
            else:
                db.execute("INSERT OR REPLACE INTO meta(cle, valeur) VALUES (?,?)", (cle, json.dumps(valeur, ensure_ascii=False)))
    finally:
        db.close()


# ------------------------------------------------------------------ code du profil
def _hache(code, sel):
    return hashlib.pbkdf2_hmac("sha256", code.encode("utf-8"), bytes.fromhex(sel), TOURS).hex()


def a_un_code(pid):
    d = _lire(f"profilcode:{pid}")
    return bool(d and d.get("hache"))


OUVERTS = {"baptiste", "tim"}   # Baptiste 28/12 : « enlève le code à la connexion définitivement » ; Tim d'accord (rapporté par Baptiste 28/12)


def sans_connexion(pid):
    """Baptiste 16/12 : « le code uniquement pour prendre des trades, pas quand on se connecte ». Choix PAR PROFIL
    (Paramètres › Mon profil) : True = profil ouvert sans code, sur tous les appareils et pour qui a le lien.
    Les ordres restent derrière le code PIN (acces.py), le coffre derrière son mot de passe."""
    if pid in OUVERTS:
        return True
    d = _lire(f"profilcode:{pid}")
    return bool(d and d.get("hache") and d.get("sans_connexion"))


def regler_connexion(ip, pid, code, demander):
    """Active / coupe la demande du code à la connexion (code du profil exigé pour changer)."""
    if pid in OUVERTS:
        raise ValueError("Ton profil s'ouvre toujours sans code (le code ne sert plus à la connexion)")
    verifier(ip, pid, code)
    d = _lire(f"profilcode:{pid}")
    d["sans_connexion"] = not demander
    d["le"] = int(time.time())
    _ecrire(f"profilcode:{pid}", d)


def _verifier_force(code):
    # 4 chiffres (demande de Tim 02/12 : rapide à taper). Le coffre a SON mot de passe (long), à part.
    if not (len(code) == 4 and code.isdigit()):
        raise ValueError("Le code doit faire 4 chiffres")


def _bloque(ip, pid):
    e = _echecs.get((ip, pid))
    return bool(e and e[1] > time.time())


def _echec(ip, pid):
    e = _echecs.setdefault((ip, pid), [0, 0])
    e[0] += 1
    if e[0] >= 5:
        e[:] = [0, time.time() + 900]
        raise ValueError("Code faux 5 fois : bloqué 15 minutes")
    raise ValueError(f"Code faux ({5 - e[0]} essai(s) avant blocage)")


_total = {}                        # profil -> [échecs toutes adresses, bloqué jusqu'à] (code court : frein global)


def verifier(ip, pid, code):
    """Bon code -> rien ; sinon ValueError (5 essais par adresse puis 15 min ; 15 échecs au total puis 30 min)."""
    t = _total.get(pid)
    if _bloque(ip, pid) or (t and t[1] > time.time()):
        raise ValueError("Trop d'essais : réessaie plus tard")
    d = _lire(f"profilcode:{pid}")
    if not d:
        raise ValueError("Ce profil n'a pas encore de code")
    if not hmac.compare_digest(_hache(code or "", d["sel"]), d["hache"]):
        t = _total.setdefault(pid, [0, 0])
        t[0] += 1
        if t[0] >= 15:
            t[:] = [0, time.time() + 1800]
        _echec(ip, pid)
    _echecs.pop((ip, pid), None)
    _total.pop(pid, None)


def definir(ip, pid, nouveau, ancien=None, coffre=None):
    """Crée le code (profil sans code) ou le change (ancien code exigé). `coffre` = coffre rechiffré par la page."""
    nouveau = nouveau or ""
    _verifier_force(nouveau)
    garde = sans_connexion(pid)                     # changer de code garde le choix « demander à la connexion »
    if a_un_code(pid):
        verifier(ip, pid, ancien)
    sel = secrets.token_hex(16)
    _ecrire(f"profilcode:{pid}", {"sel": sel, "hache": _hache(nouveau, sel), "le": int(time.time()),
                                  **({"sans_connexion": True} if garde else {})})
    if coffre is not None:
        ecrire_coffre(pid, coffre)
    return jeton(pid)


def jeton(pid):
    d = _lire(f"profilcode:{pid}") or {}
    fin = int(time.time()) + DUREE
    return f"{fin}.{hmac.new(bytes.fromhex(d.get('hache') or '00'), f'{pid}:{fin}'.encode(), hashlib.sha256).hexdigest()}"


def jeton_ok(pid, valeur):
    d = _lire(f"profilcode:{pid}")
    if not d or not valeur:
        return False
    try:
        fin = int(valeur.split(".")[0])
    except ValueError:
        return False
    attendu = f"{fin}.{hmac.new(bytes.fromhex(d['hache']), f'{pid}:{fin}'.encode(), hashlib.sha256).hexdigest()}"
    return fin > time.time() and hmac.compare_digest(valeur, attendu)


def ouvert(pid, cookies):
    """Le profil est-il accessible pour cette requête ? (pas de code = ouvert)"""
    return not a_un_code(pid) or sans_connexion(pid) or jeton_ok(pid, cookies.get(COOKIE + pid))


# ------------------------------------------------------------------ coffre (bloc chiffré par la page)
def lire_coffre(pid):
    return _lire(f"coffre:{pid}")


def ecrire_coffre(pid, bloc):
    if bloc is not None:
        if not isinstance(bloc, dict) or not all(isinstance(bloc.get(k), str) for k in ("sel", "iv", "data")):
            raise ValueError("Coffre illisible")
        if len(bloc["data"]) > 2_000_000:
            raise ValueError("Coffre trop gros")
        bloc = {"v": 1, "sel": bloc["sel"], "iv": bloc["iv"], "data": bloc["data"], "le": int(time.time())}
    _ecrire(f"coffre:{pid}", bloc)


# ------------------------------------------------------------------ réglages des comptes (onglet Comptes)
# type par défaut : « challenge » (un compte de prop firm commence par un challenge, Tim 05/12)
REGLAGES_DEFAUT = {"type": "challenge", "objectif_pct": 10, "perte_jour_pct": 5, "perte_max_pct": 10,
                   "cycle_jours": 14, "part_pct": 80, "debut_cycle": "",
                   "risque_r": 0,                    # montant de 1 R (0 = auto : 2,5 % jusqu'à 25 000, 2 % au-dessus)
                   "ordres_propfirm": False,         # prop firm : ordres permis depuis le desk du PC (Tim + Baptiste 09/12)
                   "risque_defaut_pct": 0.5,         # risque proposé dans l'onglet Trading pour ce compte (Baptiste 09/12)
                   # parcours prop firm (Baptiste 29/12) : phase 1 → phase 2 → financé. « suite_de » = compte de l'étape
                   # d'avant (il passe alors « terminé : phase réussie ») ; statut à la main : en cours / réussi / perdu / fermé
                   "phase": "phase1", "suite_de": "", "statut": "en_cours"}
PHASES = ("phase1", "phase2")
STATUTS = ("en_cours", "reussi", "perdu", "ferme")


def reglages(pid):
    return _lire(f"reglages:{pid}") or {}


def renommer_reglages(pid, ancien, nouveau):
    """Compte renommé : ses réglages (rangés par nom) le suivent (bug du 05/12 : renommé = redevenu « financé »)."""
    tout = reglages(pid)
    if ancien and nouveau and ancien != nouveau and ancien in tout and nouveau not in tout:
        tout[nouveau] = tout.pop(ancien)
        _ecrire(f"reglages:{pid}", tout)


def ecrire_reglages(pid, nom, r):
    tout = reglages(pid)
    propre = {}
    for k, defaut in REGLAGES_DEFAUT.items():
        v = r.get(k, defaut)
        if isinstance(defaut, bool):
            v = v in (True, 1, "1", "true", "oui", "on")
        elif isinstance(defaut, (int, float)):
            try:
                v = float(v)
            except (TypeError, ValueError):
                v = defaut
        propre[k] = v
    if propre["type"] not in ("finance", "challenge", "perso"):
        propre["type"] = "challenge"
    if propre["phase"] not in PHASES:
        propre["phase"] = "phase1"
    if propre["statut"] not in STATUTS:
        propre["statut"] = "en_cours"
    propre["suite_de"] = str(propre.get("suite_de") or "").strip()
    if propre["suite_de"] == nom:
        propre["suite_de"] = ""
    tout[nom] = propre
    _ecrire(f"reglages:{pid}", tout)
    return tout


# ------------------------------------------------------------------ journal psy (Tim 05/12 : 7 derniers jours sur l'accueil)
def journal_psy(pid):
    """{"AAAA-MM-JJ": {"texte": ..., "le": horodatage}} : ce que Tim écrit chaque jour sur sa psychologie (privé)."""
    return _lire(f"journalpsy:{pid}") or {}


def ecrire_journal_psy(pid, date, texte):
    import re
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", date or ""):
        raise ValueError("Date invalide (AAAA-MM-JJ)")
    texte = (texte or "").strip()
    if len(texte) > 20000:
        raise ValueError("Texte trop long")
    tout = journal_psy(pid)
    if texte:
        tout[date] = {"texte": texte, "le": int(time.time())}
    else:
        tout.pop(date, None)
    _ecrire(f"journalpsy:{pid}", tout)
    return tout
