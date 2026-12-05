# -*- coding: utf-8 -*-
"""Captures d'écran des backtests (V1 et V2) — envoyées SEULEMENT quand on clique « Charger les captures ».

Mesure contre la bande passante (desk ouvert depuis le téléphone en 4G, via Tailscale) :
  - la fiche d'un backtest ne contient que la LISTE des captures (nom + empreinte), jamais les images ;
  - chaque image est envoyée en vrai fichier image (png/jpeg) et pas en texte base64 (≈ 25 % plus léger) ;
  - l'adresse de l'image contient son empreinte → le navigateur la garde en cache et ne la retélécharge
    jamais (une image n'est jamais modifiée : une nouvelle image = une nouvelle empreinte).

V1 (LECTURE SEULE, rien n'est jamais écrit côté V1) :
  table trade_media de la COPIE de la base V1 (faite à l'import, %USERPROFILE%\\.deskv2\\data\\v1_<profil>_copie.db) ;
  trade_media.data = l'image en data URL, ou « blob:<empreinte> » = fichier
  <Mon Drive>/Desk Trading/captures/<profil>/<empreinte>.txt (data URL, synchronisé par Google Drive).
V2 : table `captures` de desk.db, fichiers dans %USERPROFILE%\\.deskv2\\data\\captures\\<empreinte>.<ext>.
"""
import base64
import hashlib
import sqlite3
from pathlib import Path

from . import stockage

NOMS_V1 = {"htf_before": "HTF avant", "ltf_before": "LTF avant", "ltf_after": "LTF après", "evolution": "Évolution"}
EXT = {"image/png": "png", "image/jpeg": "jpg", "image/webp": "webp", "image/gif": "gif"}


def nom(cle):
    if cle in NOMS_V1:
        return NOMS_V1[cle]
    if cle.startswith("shot_") and cle[5:].isdigit():
        return f"Capture {cle[5:]}"
    return cle


def _ordre(cle):
    rang = list(NOMS_V1)
    if cle in rang:
        return (0, rang.index(cle), cle)
    if cle.startswith("shot_") and cle[5:].isdigit():
        return (1, int(cle[5:]), cle)
    return (2, 0, cle)


def _copie_v1(profil):
    p = stockage.DOSSIER / f"v1_{profil}_copie.db"
    if not p.exists():
        return None
    c = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
    try:
        c.execute("SELECT 1 FROM trade_media LIMIT 1")
    except sqlite3.Error:
        c.close()
        return None
    return c


def _empreinte(data):
    return data[5:] if data.startswith("blob:") else hashlib.sha256(data.encode("utf-8")).hexdigest()[:40]


def liste(bt, racine):
    """Captures d'un backtest SANS les images : [{cle, nom, v}] (v = empreinte, pour le cache du navigateur)."""
    out = []
    src = bt["source"] or ""
    if src.startswith(("v1:", "r1:")):      # vrais trades V1 (r1:) : même base V1
        c = _copie_v1(src[3:])
        if c:
            try:
                for cle, data in c.execute("SELECT kind, data FROM trade_media WHERE trade_id=? AND data IS NOT NULL "
                                           "AND data<>''", (bt["source_id"],)):
                    out.append({"cle": cle, "nom": nom(cle), "v": _empreinte(data)})
            finally:
                c.close()
    else:
        db = stockage.connexion()
        try:
            for r in db.execute("SELECT cle, empreinte FROM captures WHERE backtest_id=?", (bt["id"],)):
                out.append({"cle": r["cle"], "nom": nom(r["cle"]), "v": r["empreinte"]})
        finally:
            db.close()
    return sorted(out, key=lambda x: _ordre(x["cle"]))


def _data_url(texte):
    """« data:image/png;base64,xxxx » → (octets, type)."""
    tete, _, b64 = (texte or "").strip().partition(",")
    if not tete.startswith("data:") or ";base64" not in tete:
        raise ValueError("format d'image inconnu")
    return base64.b64decode(b64), tete[5:].split(";")[0] or "image/png"


def image(bt, cle, racine):
    """(octets, type) de la capture `cle` du backtest, ou FileNotFoundError."""
    src = bt["source"] or ""
    if src.startswith(("v1:", "r1:")):      # vrais trades V1 (r1:) : même base V1
        profil = src[3:]
        c = _copie_v1(profil)
        if not c:
            raise FileNotFoundError("Copie de la base V1 absente : relance « Importer depuis la V1 »")
        try:
            r = c.execute("SELECT data FROM trade_media WHERE trade_id=? AND kind=?", (bt["source_id"], cle)).fetchone()
        finally:
            c.close()
        if not r or not r[0]:
            raise FileNotFoundError("Capture introuvable")
        data = r[0]
        if data.startswith("blob:"):
            f = stockage.dossier_v1(racine) / "captures" / profil / f"{data[5:]}.txt"
            if not f.exists() and stockage.EN_LIGNE:      # en ligne : image V1 lue sur le Drive à la demande
                from . import en_ligne
                en_ligne.capture_v1(profil, f"{data[5:]}.txt", f)
            if not f.exists():
                raise FileNotFoundError(f"Image pas encore synchronisée par Google Drive : {f}")
            data = f.read_text(encoding="utf-8")
        return _data_url(data)
    db = stockage.connexion()
    try:
        r = db.execute("SELECT empreinte, type FROM captures WHERE backtest_id=? AND cle=?", (bt["id"], cle)).fetchone()
    finally:
        db.close()
    if not r:
        raise FileNotFoundError("Capture introuvable")
    f = stockage.DOSSIER / "captures" / f"{r['empreinte']}.{EXT.get(r['type'], 'png')}"
    if not f.exists() and stockage.EN_LIGNE:          # en ligne, après un redémarrage : image relue sur le Drive
        from . import en_ligne
        en_ligne.capture_v2(f.name, f)
    if not f.exists():
        raise FileNotFoundError("Fichier image absent")
    return f.read_bytes(), r["type"]
