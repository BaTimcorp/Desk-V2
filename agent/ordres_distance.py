# -*- coding: utf-8 -*-
"""Ordres à distance (Tim 20/12/2026, étape 1 : compte DÉMO seulement) — tourne DANS l'agent, sur le PC de MT5.

Le desk en ligne ne passe toujours aucun ordre : il transmet une DEMANDE, et c'est ici, sur le PC, que tout est
vérifié avant d'appeler MT5 (app/ordres.py, le même code que le desk du PC) :
- comptes : seulement ceux de ordres_distance.json, à côté de l'agent (login + terminal) ; le serveur ne peut pas en ajouter ;
- DÉMO obligatoire, revérifié avec le numéro de compte juste avant chaque envoi (prop firm et réel refusés) ;
- code PIN haché sur ce PC (jeton de 12 h, coupé quand l'agent redémarre) ;
- mêmes garde-fous que les prop firms : stop obligatoire, 2,5 % max par trade, 5 % max par jour, spread compris ;
- demande trop vieille = refusée ; une même demande (clé) n'est JAMAIS exécutée deux fois, même après une coupure ;
- l'annulation auto des ordres stop tourne ici : elle marche même si le desk en ligne est coupé.
Arrêt immédiat : mettre "actif": false dans ordres_distance.json (relu à chaque demande).

MetaTrader5 ne parle qu'à un terminal à la fois : `LIEN` partage ce branchement entre les lectures du serveur et les
ordres. Après un ordre, la lecture suivante du serveur est rebranchée sur SON terminal (sinon mauvais compte lu).
"""
import hashlib
import json
import math
import os
import re
import sys
import threading
import time
from pathlib import Path

ICI = Path(__file__).resolve().parent
CONFIG = ICI / "ordres_distance.json"


class Lien:
    """Sur quel terminal la librairie MetaTrader5 est-elle branchée ?"""

    def __init__(self):
        self.verrou = threading.RLock()
        self.serveur = None          # dernier initialize demandé par le serveur : (args, kwargs)
        self.deplace = False         # un ordre a rebranché la librairie ailleurs depuis
        self.local = None            # login branché par les ordres (None = le serveur s'en est servi depuis)

    def lecture(self, mt5, fn, args, kwargs):
        """Appel MT5 demandé par le serveur, toujours sur le terminal qu'il a choisi."""
        with self.verrou:
            self.local = None
            if fn == "initialize":
                self.serveur, self.deplace = (args, kwargs), True
                ok = mt5.initialize(*args, **kwargs)
                self.deplace = not ok
                return ok
            if self.deplace and self.serveur is not None and fn != "last_error":
                if not mt5.initialize(*self.serveur[0], **self.serveur[1]):
                    raise RuntimeError("terminal injoignable après un ordre")
                self.deplace = False
            return getattr(mt5, fn)(*args, **kwargs)


LIEN = Lien()
TABLE = """CREATE TABLE IF NOT EXISTS commandes(
  cle TEXT PRIMARY KEY, le TEXT, login INTEGER, action TEXT, empreinte TEXT,
  etat TEXT,          -- en cours | fait | refusé | incertain | abandonné
  reponse TEXT)"""
ACTIONS = {"ouvrir", "modifier", "annulation", "break_even", "fermer", "annuler", "fermer_tout"}


def lire_config():
    try:
        c = json.loads(CONFIG.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return []
    if c.get("actif") is not True:
        return []
    return [x for x in c.get("comptes") or [] if x.get("login") and x.get("terminal")]


class Ordres:
    def __init__(self, log=print):
        self.log = log
        # base à part de celle du desk du PC : sinon deux programmes surveilleraient les mêmes ordres
        os.environ["DESKV2_DATA"] = str(Path.home() / ".deskv2" / "ordres_distance")
        os.environ.pop("DESK_EN_LIGNE", None)
        racine = ICI if (ICI / "app").is_dir() else ICI.parent
        sys.path.insert(0, str(racine))
        from app import acces, mt5_source, ordres, stockage, surveillance
        self.acces, self.src, self.o, self.stockage, self.surv = acces, mt5_source, ordres, stockage, surveillance
        ordres.GARDE_FOUS_DEMO = True
        ordres.AVANT_ENVOI = self._avant_envoi
        self._login = None             # compte visé par l'envoi en cours
        self._expire = None
        self._parti = False            # l'ordre a-t-il pu partir chez le broker ?
        db = self._db()
        db.close()

    def logins(self):
        return [int(c["login"]) for c in lire_config()]

    def _db(self):
        db = self.stockage.connexion()
        db.execute(TABLE)
        return db

    # ------------------------------------------------------------- branchement et dernier contrôle
    def _brancher(self, cfg):
        """À appeler sous LIEN.verrou. Se branche sur LE terminal du compte, jamais sur « celui qui est ouvert »."""
        if not os.path.exists(cfg["terminal"]):
            raise self.o.Refus(f"Terminal MT5 introuvable sur le PC : {cfg['terminal']}")
        login = int(cfg["login"])
        if LIEN.local != login:
            self.src._compte_actif = None
            self.src._ref["nom"] = None
        LIEN.deplace, LIEN.local = True, None
        self.src.utiliser_compte({**cfg, "login": login})
        LIEN.local = login

    def _avant_envoi(self, action, demande):
        info = self.o._d(self.o._appel("account_info")) or {}
        if not self._login or info.get("login") != self._login:
            raise self.o.Refus(f"Mauvais compte branché ({info.get('login')}) : rien n'a été envoyé")
        if info.get("trade_mode") != self.o.DEMO or self.o.propfirm(info):
            raise self.o.Refus("Ordres à distance : compte démo uniquement. Rien n'a été envoyé")
        if action == "ouvrir" and self._expire is not None and time.monotonic() > self._expire:
            raise self.o.Refus("Demande trop vieille : rien n'a été envoyé")
        self._parti = True

    # ------------------------------------------------------------- demandes du serveur
    def traiter(self, action, p):
        """Réponse : {"ok": True, "resultat": …} ou {"ok": False, "refus": texte, "incertain": bool}."""
        p = p or {}
        try:
            return {"ok": True, "resultat": self._traiter(action, p)}
        except self.o.Incertain as e:
            return {"ok": False, "refus": str(e), "incertain": True}
        except (self.o.Refus, ValueError) as e:
            return {"ok": False, "refus": str(e).replace("Prop firm :", "Garde-fou :"), "incertain": False}
        except Exception as e:
            return {"ok": False, "refus": f"Sur le PC : {e}", "incertain": False}

    def _traiter(self, action, p):
        if action == "heure":                      # horloge de l'agent : l'expiration ne dépend pas de l'heure des PC
            return time.monotonic()
        if action == "mode":
            return {"pin_defini": self.acces.pin_defini(), "debloque": self._debloque(p)}
        if action == "pin":
            if not self.logins():
                raise self.o.Refus("Ordres à distance coupés sur le PC")
            return self.acces.deverrouiller("distance", str(p.get("pin") or ""))
        if action == "suivi":
            return self._suivi(str(p.get("cle") or ""), bool(p.get("abandonner")))
        cfg = next((c for c in lire_config() if int(c["login"]) == int(p.get("login") or 0)), None)
        if cfg is None:
            raise self.o.Refus("Ce compte n'est pas ouvert aux ordres à distance sur le PC")
        if action == "etat":
            with LIEN.verrou:
                self._brancher(cfg)
                return self.o.etat(cfg, self._debloque(p))
        if action not in ACTIONS:
            raise self.o.Refus(f"Action inconnue : {action}")
        return self._commande(action, cfg, p)

    def _debloque(self, p):
        return self.acces.ordres_debloques(p.get("jeton") or "")

    def _commande(self, action, cfg, p):
        cle, args = str(p.get("cle") or ""), p.get("args") or {}
        if not re.fullmatch(r"[A-Za-z0-9-]{16,64}", cle):
            raise self.o.Refus("Demande sans clé valable : rien n'a été envoyé")
        if not self._debloque(p):
            raise self.o.Refus("Lecture seule : clique sur « Lecture seule » en bas à gauche et tape ton code PIN")
        if any(isinstance(v, float) and not math.isfinite(v) for v in args.values()):      # NaN passerait les comparaisons
            raise self.o.Refus("Nombre invalide : rien n'a été envoyé")
        login = int(cfg["login"])
        empreinte = hashlib.sha256(json.dumps([login, action, args], sort_keys=True).encode()).hexdigest()
        db = self._db()
        try:
            with db:
                neuve = db.execute("INSERT OR IGNORE INTO commandes VALUES (?,datetime('now','localtime'),?,?,?,'en cours','')",
                                   (cle, login, action, empreinte)).rowcount
            ligne = dict(db.execute("SELECT * FROM commandes WHERE cle=?", (cle,)).fetchone())
        finally:
            db.close()
        if not neuve:                              # déjà reçue : on redonne la réponse, on n'exécute JAMAIS une 2e fois
            if ligne["empreinte"] != empreinte and ligne["etat"] != "abandonné":
                raise self.o.Refus("Clé déjà utilisée pour un autre ordre : rien n'a été envoyé")
            return self._reponse(self._suivi(cle))
        with LIEN.verrou:
            self._login, self._parti = login, False
            self._expire = float(p.get("expire") or 0)
            self.o.COMMENTAIRE = self._commentaire(cle)
            try:
                if time.monotonic() > self._expire:
                    raise self.o.Refus("Demande arrivée trop tard sur le PC : rien n'a été envoyé")
                self._brancher(cfg)
                r = self._executer(action, cfg, args)
                self._noter(cle, "fait", r)
                return r
            except self.o.Incertain as e:
                return self._rapprocher(cle, action, str(e))
            except Exception as e:
                if self._parti and not isinstance(e, self.o.Refus):     # plantage après l'envoi : on ne sait pas
                    return self._rapprocher(cle, action, str(e))
                self._noter(cle, "refusé", str(e))
                raise
            finally:
                self._login = self._expire = None
                self.o.COMMENTAIRE = "DeskV2"

    def _executer(self, action, cfg, a):
        o = self.o
        if action == "ouvrir":
            return o.ouvrir(cfg, True, a["symbole"], a["sens"], a.get("type") or "marche", a.get("lots"), a.get("risque_pct"),
                            a.get("risque"), a.get("prix"), a.get("sl"), a.get("tp"), a.get("annul"))
        if action == "fermer_tout":
            return o.fermer_tout(cfg, True)
        t = int(a["ticket"])
        if action == "modifier":
            return o.modifier(cfg, True, t, a.get("sl"), a.get("tp"), a.get("prix"))
        if action == "annulation":
            return o.annulation(cfg, True, t, a.get("niveau"))
        if action == "break_even":
            return o.break_even(cfg, True, t)
        if action == "fermer":
            return o.fermer(cfg, True, t, a.get("lots"))
        return o.annuler(cfg, True, t)

    # ------------------------------------------------------------- résultat incertain
    @staticmethod
    def _commentaire(cle):
        return "DeskV2" + re.sub(r"[^A-Za-z0-9]", "", cle)[:12]      # retrouvé dans MT5 si la réponse se perd

    def _rapprocher(self, cle, action, erreur, essais=4):
        """MT5 n'a pas confirmé : on CHERCHE l'ordre par son commentaire, on ne le renvoie pas."""
        if action == "ouvrir":
            c = self._commentaire(cle)
            for k in range(essais):
                for fn in ("positions_get", "orders_get"):
                    try:
                        trouve = next((x for x in map(self.o._d, self.o._appel(fn) or ()) if x.get("comment") == c), None)
                    except Exception:
                        trouve = None
                    if trouve:
                        r = {"ok": True, "ticket": trouve["ticket"], "prix": trouve.get("price_open"), "retrouve": True,
                             "lots": trouve.get("volume") or trouve.get("volume_current"),
                             "retcode": 10009 if fn == "positions_get" else 10008}
                        self._noter(cle, "fait", r)
                        return r
                if k < essais - 1:
                    time.sleep(0.5)
        texte = f"Résultat inconnu : vérifie dans MT5 avant de recommencer ({erreur})"
        self._noter(cle, "incertain", texte)
        raise self.o.Incertain(texte)

    def _noter(self, cle, etat, reponse):
        db = self._db()
        try:
            with db:
                db.execute("UPDATE commandes SET etat=?, reponse=? WHERE cle=?",
                           (etat, json.dumps(reponse, ensure_ascii=False, default=str), cle))
        finally:
            db.close()
        self.log(f"Ordre à distance : {etat}" + (f" ({reponse})" if etat != "fait" else ""))

    def _suivi(self, cle, abandonner=False):
        """Où en est une demande ? abandonner=True : si elle n'est jamais arrivée, elle sera refusée si elle arrive plus tard."""
        with LIEN.verrou:                          # attend la fin d'un ordre en cours
            db = self._db()
            try:
                if abandonner and re.fullmatch(r"[A-Za-z0-9-]{16,64}", cle):
                    with db:
                        db.execute("INSERT OR IGNORE INTO commandes VALUES (?,datetime('now','localtime'),NULL,'','','abandonné','')", (cle,))
                r = db.execute("SELECT * FROM commandes WHERE cle=?", (cle,)).fetchone()
            finally:
                db.close()
            if r is None:
                return {"etat": "inconnu"}
            if r["etat"] == "en cours":            # l'agent s'est arrêté pendant l'ordre : on cherche dans MT5
                cfg = next((c for c in lire_config() if int(c["login"]) == r["login"]), None)
                try:
                    if cfg is None:
                        raise self.o.Incertain("Résultat inconnu : vérifie dans MT5")
                    self._brancher(cfg)
                    return {"etat": "fait", "resultat": self._rapprocher(cle, r["action"], "l'agent s'est arrêté pendant l'ordre", 1)}
                except Exception as e:
                    return {"etat": "incertain", "detail": str(e)}
            val = json.loads(r["reponse"]) if r["reponse"] else None
            return {"etat": "fait", "resultat": val} if r["etat"] == "fait" else {"etat": r["etat"], "detail": val}

    def _reponse(self, s):
        if s["etat"] == "fait":
            return s["resultat"]
        if s["etat"] == "incertain":
            raise self.o.Incertain(s["detail"])
        raise self.o.Refus(s.get("detail") or "Demande abandonnée : rien n'a été envoyé")

    # ------------------------------------------------------------- annulation auto des ordres stop
    def surveiller(self):
        threading.Thread(target=self._boucle, daemon=True, name="annulation-auto").start()

    def verifier(self):
        comptes = [{**c, "login": int(c["login"])} for c in lire_config()]
        actives = self.o.surveillances_actives()
        if not comptes or not actives:
            return 0
        n = 0
        for c in comptes:
            if not any(s["compte"] == c["nom"] for s in actives.values()):
                continue
            with LIEN.verrou:
                self._login = c["login"]
                try:
                    self._brancher(c)
                    n += self.surv.verifier(lambda: {"comptes": [c]}, compte=c["nom"])
                finally:
                    self._login = None
        return n

    def _boucle(self):
        dernier = None
        while True:
            try:
                n, err = self.verifier(), None
            except Exception as e:
                n, err = 1, str(e)
            if err and err != dernier:
                self.log(f"Annulation auto : {err}")
            dernier = err
            time.sleep(1 if n else 3)


def garder_eveille():
    """Windows ne se met pas en veille tant que l'agent tourne (écran éteint permis ; capot fermé = réglage Windows)."""
    try:
        import ctypes
        ctypes.windll.kernel32.SetThreadExecutionState(0x80000000 | 0x00000001)
    except Exception:
        pass
