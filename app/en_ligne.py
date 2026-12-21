# -*- coding: utf-8 -*-
"""Desk V2 EN LIGNE (Render, variable DESK_EN_LIGNE=1) — demande de Baptiste 02/12 : « héberge la V2 à la place de
la V1, MT5 reste en agent local ».

Render efface son disque à chaque redémarrage / mise à jour. Ce module garde donc tout sur le Google Drive, avec
les mêmes identifiants Google que la V1 (variables Render déjà en place) :
  - « Mon Drive/Desk V2 en ligne/ » (dossier créé par le desk) :
      serveur.json.gz   = toutes les données de la V2 (même format que la synchro entre PC, synchro.py),
      config.json       = la config des PC (comptes MT5, profils), reçue du PC à chaque échange,
      code_acces.txt    = le code d'accès du desk en ligne (créé ici ; Google Drive le recopie sur les PC, qui
                          s'en servent pour échanger avec le serveur : personne n'a à le taper ni à le copier),
      captures/         = les images des captures ;
  - « Mon Drive/Desk Trading/ » (dossier de la V1) : LU SEULEMENT (bases V1 des profils, bases de marché,
    captures V1), jamais écrit.
Les PC échangent avec le serveur toutes les minutes (synchro.echanger_serveur) : /api/synchro/echange et
/api/synchro/image/<nom>, protégés par le code d'accès. MT5 : l'agent de la V1 sur le PC (distant.py).
Aucun ordre ne part du desk en ligne (ordres.py).
"""
import gzip
import hashlib
import json
import os
import re
import shutil
import threading
import time
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import Response
from starlette.concurrency import run_in_threadpool

from . import acces, drive, stockage, synchro

DOSSIER_V2 = os.environ.get("DESK_V2_DRIVE_FOLDER", "Desk V2 en ligne")
DOSSIER_V1 = os.environ.get("DESK_DRIVE_FOLDER", "Desk Trading")
LOCAL_V1 = stockage.DOSSIER / "Desk Trading"
DONNEES = stockage.DOSSIER / "donnees"
CAPTURES = stockage.DOSSIER / "captures"
CONFIG = stockage.DOSSIER / "config.json"
SAUVEGARDE_MIN_S = 600                    # au plus une sauvegarde des données toutes les 10 min (bande passante Render)
NOM_IMAGE = re.compile(r"[0-9a-f]{40}\.(png|jpg|webp|gif)")

ETAT = {"drive": None, "sauvegarde": None, "v1": None, "erreur": None, "pc": {}}
_ids = {}
_fichiers = {}                            # nom -> id Drive (dossier V2)
_sauve = {"lot": None, "config": None, "le": 0.0, "images": set(), "drive_mod": None}
VERSIONS_S = 36 * 3600                    # au démarrage : versions de serveur.json.gz des 36 dernières heures fusionnées
VERSIONS_MAX = 12
_empreintes_pc = {}
_verrou = threading.Lock()


def _id_v2():
    if "v2" not in _ids:
        _ids["v2"] = drive.ensure_folder(DOSSIER_V2)
    return _ids["v2"]


def _id_v2_captures():
    if "v2c" not in _ids:
        _ids["v2c"] = drive.ensure_folder("captures", _id_v2())
    return _ids["v2c"]


def _id_v1():
    if "v1" not in _ids:
        f = drive.find(DOSSIER_V1, folder=True)
        _ids["v1"] = f["id"] if f else None
    return _ids["v1"]


def _envoyer(local, nom, parent):
    cle = f"{parent}/{nom}"
    if cle not in _fichiers:
        f = drive.find(nom, parent)
        _fichiers[cle] = f["id"] if f else None
    meta = drive.upload(str(local), nom, parent, _fichiers[cle])
    _fichiers[cle] = meta["id"]


def _recuperer(nom, parent, dest):
    f = drive.find(nom, parent)
    if not f:
        return False
    if nom == "serveur.json.gz":
        _sauve["drive_mod"] = f.get("modifiedTime")
    drive.download(f["id"], str(dest))
    _fichiers[f"{parent}/{nom}"] = f["id"]
    return True


# ------------------------------------------------------------------ démarrage (avant de servir les pages)
def _initialiser_drive():
    """Code d'accès, config et données de la V2 depuis le Drive. Rejoué toutes les 5 min tant qu'il échoue."""
    try:
        parent = _id_v2()
        if not _recuperer("code_acces.txt", parent, acces.FICHIER):
            acces.code()                                  # 1re mise en ligne : nouveau code, rangé sur le Drive
            _envoyer(acces.FICHIER, "code_acces.txt", parent)
        if not CONFIG.exists():
            _recuperer("config.json", parent, CONFIG)
        tmp = stockage.DOSSIER / "serveur.json.gz"
        if _recuperer("serveur.json.gz", parent, tmp):
            lot = json.loads(gzip.decompress(tmp.read_bytes()).decode("utf-8"))
            lot["pc"] = "sauvegarde du serveur"
            (DONNEES / "pc_sauvegarde_serveur.json").write_text(json.dumps(lot, ensure_ascii=False), encoding="utf-8")
            synchro.tour(DONNEES)                         # recrée desk.db à partir de la sauvegarde (fusion)
            _sauve["lot"] = _empreinte_lot()
            try:
                _fusionner_versions(parent)
            except Exception as e:                        # un historique illisible n'empêche pas de démarrer
                ETAT["erreur"] = f"versions : {type(e).__name__}: {e}"[:300]
        try:
            _sauve["images"] = {f["name"] for f in drive.list_children(_id_v2_captures())}
        except drive.DriveError:
            pass
        ETAT["drive"] = "ok"
        return True
    except Exception as e:
        _ids.clear()
        ETAT["drive"] = f"erreur : {type(e).__name__}: {e}"[:400]
        acces.code()
        return False


def _lot_drive(file_id, rev_id, nom_pc):
    tmp = stockage.DOSSIER / f"version_{(rev_id or 'actuelle')[:16]}.json.gz"
    if rev_id:
        drive.download_revision(file_id, rev_id, str(tmp))
    else:
        drive.download(file_id, str(tmp))
    try:
        lot = json.loads(gzip.decompress(tmp.read_bytes()).decode("utf-8"))
    finally:
        tmp.unlink(missing_ok=True)
    lot["pc"] = nom_pc                                    # pas « serveur » : sinon synchro.tour l'ignore (c'est « moi »)
    return lot


def _fusionner_versions(parent):
    """21/12 (2 backtests de Baptiste perdus) : à une mise à jour, Render lance le NOUVEAU serveur avant d'arrêter
    l'ancien. Le nouveau relit serveur.json.gz, puis l'ancien sauve en partant (ce qu'il venait de recevoir) et le
    nouveau écrase cette sauvegarde. On fusionne donc les versions récentes du fichier (historique du Drive) comme
    des PC de plus : la version la plus récente de chaque enregistrement gagne, suppressions comprises."""
    f = drive.find("serveur.json.gz", parent)
    if not f:
        return 0
    limite = time.strftime("%Y-%m-%dT%H:%M:%S", time.gmtime(time.time() - VERSIONS_S))
    revs = [r for r in drive.list_revisions(f["id"]) if (r.get("modifiedTime") or "") >= limite][-VERSIONS_MAX:]
    lots = []
    for r in revs:
        try:
            lots.append(_lot_drive(f["id"], r["id"], f"version {r.get('modifiedTime', '')[:19]}"))
        except Exception:
            continue                                      # version illisible : on passe à la suivante
    if lots:
        synchro.tour(DONNEES, lots)
    ETAT["versions"] = f"{len(lots)} version(s) fusionnée(s)"
    return len(lots)


def _rattraper_autre_serveur(parent):
    """Avant de sauver : si serveur.json.gz a été réécrit par un AUTRE serveur depuis notre dernière lecture /
    écriture (l'ancien, pendant une mise à jour), on fusionne d'abord sa version : on ne l'écrase plus."""
    f = drive.find("serveur.json.gz", parent)
    if not f or not _sauve["drive_mod"] or f.get("modifiedTime") == _sauve["drive_mod"]:
        return False
    synchro.tour(DONNEES, [_lot_drive(f["id"], None, "autre serveur")])
    _sauve["drive_mod"] = f.get("modifiedTime")
    return True


def preparer():
    """Code d'accès + données de la V2 récupérés sur le Drive. Bloquant (petits fichiers) ; la V1 vient ensuite en fond."""
    os.environ["DESK_V1_DOSSIER"] = str(LOCAL_V1)
    for d in (DONNEES, CAPTURES, LOCAL_V1):
        d.mkdir(parents=True, exist_ok=True)
    if not drive.connected():
        ETAT["drive"] = "Google Drive non branché (DESK_DRIVE_REFRESH_TOKEN absent) : données perdues à chaque redémarrage"
        acces.code()
        return
    _initialiser_drive()
    threading.Thread(target=_fond, daemon=True, name="en-ligne").start()


def _empreinte_lot():
    try:
        return hashlib.sha1((DONNEES / "pc_serveur.json").read_bytes()).hexdigest()
    except OSError:
        return None


# ------------------------------------------------------------------ V1 (lecture seule) + sauvegarde en fond
def _copier_v1():
    """Bases de la V1 utiles à la V2 (profils, marché, conso Render), copiées depuis le Drive si elles ont changé."""
    racine = _id_v1()
    if not racine:
        ETAT["v1"] = f"dossier « {DOSSIER_V1} » introuvable sur le Drive"
        return
    vus = json.loads((LOCAL_V1 / ".md5.json").read_text()) if (LOCAL_V1 / ".md5.json").exists() else {}
    a_copier = []
    for sous in ("profils", "marche"):
        d = drive.find(sous, racine, folder=True)
        if not d:
            continue
        if sous == "marche":
            a_copier += [(f, Path("marche") / f["name"]) for f in drive.list_children(d["id"]) if f["name"].endswith(".db")]
        else:
            for p in drive.list_children(d["id"]):
                f = drive.find("cockpit.db", p["id"])
                if f:
                    a_copier.append((f, Path("profils") / p["name"] / "cockpit.db"))
    f = drive.find("conso_render.json", racine)
    if f:
        a_copier.append((f, Path("conso_render.json")))
    for f, rel in a_copier:
        if vus.get(str(rel)) == f.get("md5Checksum") and (LOCAL_V1 / rel).exists():
            continue
        drive.download(f["id"], str(LOCAL_V1 / rel))
        vus[str(rel)] = f.get("md5Checksum")
    (LOCAL_V1 / ".md5.json").write_text(json.dumps(vus), encoding="utf-8")
    ETAT["v1"] = f"ok ({len(a_copier)} fichiers) {time.strftime('%d/%m %H:%M')}"


def sauvegarder(force=False):
    """Données de la V2 + config + nouvelles images vers le Drive (seulement ce qui a changé)."""
    if not drive.connected():
        return
    with _verrou:
        parent = _id_v2()
        try:
            if _rattraper_autre_serveur(parent):
                synchro.tour(DONNEES)                     # notre lot (pc_serveur.json) inclut maintenant sa version
        except Exception as e:
            ETAT["erreur"] = f"fusion autre serveur : {type(e).__name__}: {e}"[:300]
        emp = _empreinte_lot()
        if emp and emp != _sauve["lot"] and (force or time.time() - _sauve["le"] >= SAUVEGARDE_MIN_S):
            tmp = stockage.DOSSIER / "serveur.json.gz"
            tmp.write_bytes(gzip.compress((DONNEES / "pc_serveur.json").read_bytes()))
            _envoyer(tmp, "serveur.json.gz", parent)
            _sauve.update(lot=emp, le=time.time())
            try:
                f = drive.find("serveur.json.gz", parent)
                _sauve["drive_mod"] = f.get("modifiedTime") if f else None
            except drive.DriveError:
                pass
            ETAT["sauvegarde"] = time.strftime("%d/%m %H:%M:%S")
        if CONFIG.exists():
            c = hashlib.sha1(CONFIG.read_bytes()).hexdigest()
            if c != _sauve["config"]:
                _envoyer(CONFIG, "config.json", parent)
                _sauve["config"] = c
        for f in sorted(CAPTURES.iterdir()) if CAPTURES.exists() else []:
            if NOM_IMAGE.fullmatch(f.name) and f.name not in _sauve["images"]:
                _envoyer(f, f.name, _id_v2_captures())
                _sauve["images"].add(f.name)


def _fond():
    dernier_v1, essai_drive = 0.0, time.time()
    while True:
        if ETAT["drive"] != "ok" and drive.connected() and time.time() - essai_drive > 300:
            essai_drive = time.time()
            _initialiser_drive()
        if ETAT["drive"] != "ok":
            time.sleep(60)
            continue
        try:
            if time.time() - dernier_v1 > 3600:
                _copier_v1()
                dernier_v1 = time.time()
        except Exception as e:
            ETAT["v1"] = f"erreur : {type(e).__name__}: {e}"[:300]
        try:
            sauvegarder()
        except Exception as e:
            ETAT["erreur"] = f"sauvegarde : {type(e).__name__}: {e}"[:300]
        time.sleep(60)


def capture_v1(profil, nom, dest):
    """Image d'une capture V1 (captures/<profil>/<empreinte>.txt du dossier V1), lue sur le Drive à la demande."""
    try:
        racine = _id_v1()
        c = racine and drive.find("captures", racine, folder=True)
        p = c and drive.find(profil, c["id"], folder=True)
        f = p and drive.find(nom, p["id"])
        if f:
            drive.download(f["id"], str(dest))
    except drive.DriveError:
        pass


def capture_v2(nom, dest):
    """Image d'une capture V2 absente du disque du serveur (après un redémarrage) : relue sur le Drive."""
    try:
        _recuperer(nom, _id_v2_captures(), dest)
    except drive.DriveError:
        pass


# ------------------------------------------------------------------ échanges avec les PC
router = APIRouter()


def _verifier(request):
    ip = request.client.host if request.client else ""
    if not acces.essayer(ip, request.headers.get("x-desk-code", "")):
        raise HTTPException(401, "code d'accès refusé")


@router.post("/api/synchro/echange")
async def echange(request: Request):
    _verifier(request)
    try:
        corps = json.loads(gzip.decompress(await request.body()).decode("utf-8"))
    except (OSError, ValueError):
        raise HTTPException(400, "échange illisible")
    pc = re.sub(r"[^a-z0-9_-]+", "_", str(corps.get("pc") or "").lower())[:60]
    if not pc or pc in ("serveur", "sauvegarde_serveur"):
        raise HTTPException(400, "nom de PC refusé")
    if corps.get("lot"):
        lot = corps["lot"]
        lot["pc"] = pc
        (DONNEES / f"pc_{pc}.json").write_text(json.dumps(lot, ensure_ascii=False), encoding="utf-8")
        _empreintes_pc[pc] = corps.get("lot_empreinte")
        await run_in_threadpool(synchro.tour, DONNEES)
    if isinstance(corps.get("config"), dict):
        texte = json.dumps(corps["config"], ensure_ascii=False, indent=2)
        if not CONFIG.exists() or CONFIG.read_text(encoding="utf-8") != texte:
            CONFIG.write_text(texte, encoding="utf-8")
    ETAT["pc"][pc] = time.strftime("%d/%m %H:%M:%S")
    emp = _empreinte_lot()
    rep = {"besoin_lot": not corps.get("lot") and _empreintes_pc.get(pc) != corps.get("lot_empreinte"),
           "empreinte": emp,
           "lot": json.loads((DONNEES / "pc_serveur.json").read_text(encoding="utf-8"))
           if emp and emp != corps.get("serveur_empreinte") else None,
           "images": sorted(f.name for f in CAPTURES.iterdir() if NOM_IMAGE.fullmatch(f.name)) if CAPTURES.exists() else []}
    return Response(gzip.compress(json.dumps(rep, ensure_ascii=False).encode("utf-8")), media_type="application/octet-stream")


@router.put("/api/synchro/image/{nom}")
async def image_recue(nom: str, request: Request):
    _verifier(request)
    if not NOM_IMAGE.fullmatch(nom):
        raise HTTPException(400, "nom d'image refusé")
    octets = await request.body()
    CAPTURES.mkdir(parents=True, exist_ok=True)
    (CAPTURES / f".{nom}.tmp").write_bytes(octets)
    os.replace(CAPTURES / f".{nom}.tmp", CAPTURES / nom)
    return {"ok": True}


@router.get("/api/synchro/image/{nom}")
def image_envoyee(nom: str, request: Request):
    _verifier(request)
    f = CAPTURES / nom
    if not NOM_IMAGE.fullmatch(nom) or not f.exists():
        raise HTTPException(404, "image absente")
    return Response(f.read_bytes(), media_type="application/octet-stream")


def arreter():
    """Arrêt du serveur (mise à jour Render) : dernière sauvegarde, sans attendre les 10 min."""
    try:
        sauvegarder(force=True)
    except Exception:
        pass


def statut():
    return {**ETAT, "drive_dossier": DOSSIER_V2, "copie_v1": str(LOCAL_V1),
            "disque_libre_mo": round(shutil.disk_usage(stockage.DOSSIER).free / 1e6) if stockage.DOSSIER.exists() else None}
