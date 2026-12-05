# -*- coding: utf-8 -*-
"""Import des backtests de la V1 — LECTURE SEULE de la V1.

La base de la V1 est synchronisée par Google Drive sur le PC :
  <Mon Drive>\\Desk Trading\\profils\\<profil>\\cockpit.db   (à côté du dossier « Desk V2 »)
On n'ouvre JAMAIS ce fichier directement : on le COPIE dans %USERPROFILE%\\.deskv2\\data, puis on lit
la copie en lecture seule. Rien n'est jamais écrit dans le dossier « Desk Trading ».
Relancer l'import met à jour les backtests déjà importés (même id V1) et ajoute les nouveaux.
"""
import json
import shutil
import sqlite3
from datetime import datetime
from pathlib import Path

from . import stockage

# colonnes Labo très lourdes de la V1 : inutiles pour l'instant, on ne les recopie pas dans « brut »
LOURDES = {"excursion", "entry_bt", "be_bt", "trail_bt", "partial_bt", "stopopt_bt", "playbook_bt", "combo_be",
           "liq_ctx", "renfort_bt", "roundtp_bt", "bos_ctx", "amp_ctx", "sess_ctx", "liq2_ctx", "news_ctx", "exec_bt"}


def chemin_v1(config, racine, profil=None):
    """Base V1 du profil : config « v1_base » si donné (profil principal), sinon <parent de Desk V2>/Desk Trading/profils/<profil>/…"""
    perso = (config.get("v1_base") or "").strip()
    if perso and not profil:
        return Path(perso)
    profil = (profil or config.get("profil_v1") or "baptiste").strip().lower()
    return stockage.dossier_v1(racine) / "profils" / profil / "cockpit.db"


def importer(config, racine, profil=None):
    """profil = nom du profil dans la V1 (baptiste, tim). Les backtests de chacun restent séparés (source v1:<profil>)."""
    src = chemin_v1(config, racine, profil)
    if not src.exists():
        raise FileNotFoundError(
            f"Base de la V1 introuvable : {src}. Vérifie que Google Drive synchronise aussi le dossier "
            "« Desk Trading » (ou mets le bon chemin dans config.json, clé v1_base).")
    profil = (profil or config.get("profil_v1") or "baptiste").strip().lower()
    stockage.DOSSIER.mkdir(parents=True, exist_ok=True)
    copie = stockage.DOSSIER / f"v1_{profil}_copie.db"
    shutil.copyfile(src, copie)                       # copie : la V1 n'est jamais ouverte

    v1 = sqlite3.connect(f"file:{copie.as_posix()}?mode=ro", uri=True)
    v1.row_factory = sqlite3.Row
    try:
        cols = [r["name"] for r in v1.execute("PRAGMA table_info(trades)")]
        if "kind" not in cols:
            raise ValueError("Cette base V1 n'a pas de backtests (colonne « kind » absente)")
        sel = f"SELECT {','.join(c for c in cols if c not in LOURDES)} FROM trades WHERE kind=?" +             (" AND COALESCE(draft,0)=0" if "draft" in cols else "") + " ORDER BY opened_at"
        lignes = v1.execute(sel, ("backtest",)).fetchall()
        reels = v1.execute(sel, ("real",)).fetchall()     # vrais trades de la V1 : bouton « Réels » de la page Backtest
    finally:
        v1.close()

    maintenant = datetime.now().isoformat(timespec="seconds")
    db = stockage.connexion()
    avant = db.execute("SELECT COUNT(*) FROM backtests WHERE source=?", (f"v1:{profil}",)).fetchone()[0]
    with db:
        _ecrire(db, f"v1:{profil}", lignes, maintenant)
        _ecrire(db, f"r1:{profil}", reels, maintenant)
        db.execute("INSERT OR REPLACE INTO meta(cle, valeur) VALUES (?, ?)", (f"import_v1:{profil}",
                   json.dumps({"le": maintenant, "fichier": str(src), "n": len(lignes), "reels": len(reels)},
                              ensure_ascii=False)))
    apres = db.execute("SELECT COUNT(*) FROM backtests WHERE source=?", (f"v1:{profil}",)).fetchone()[0]
    db.close()
    return {"source": str(src), "lus": len(lignes), "reels": len(reels), "avant": avant, "apres": apres,
            "le": maintenant}


def _ecrire(db, source, lignes, maintenant):
    """Copie les lignes V1 dans la table backtests sous `source` (v1: = backtests, r1: = vrais trades)."""
    for r in lignes:
        d = dict(r)
        db.execute(
            "INSERT INTO backtests(source, source_id, symbole, sens, ouvert, ferme, entree, stop, tp, sortie, r, "
            "mm, propre, raisons, note, brut, importe_le) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(source, source_id) DO UPDATE SET symbole=excluded.symbole, sens=excluded.sens, "
            "ouvert=excluded.ouvert, ferme=excluded.ferme, entree=excluded.entree, stop=excluded.stop, "
            "tp=excluded.tp, sortie=excluded.sortie, r=excluded.r, mm=excluded.mm, propre=excluded.propre, "
            "raisons=excluded.raisons, note=excluded.note, brut=excluded.brut, importe_le=excluded.importe_le",
            (source, d["id"], (d.get("symbol") or "").upper(), d.get("direction"), d.get("opened_at"),
             d.get("closed_at"), d.get("entry"), d.get("stop"), d.get("take_profit"), d.get("exit"),
             d.get("result_r"), d.get("management") or "", d.get("would_take"), d.get("skip_reasons") or "",
             d.get("note") or "", json.dumps(d, ensure_ascii=False), maintenant))
    # backtests supprimés dans la V1 depuis le dernier import : on les retire aussi
    ids = [dict(r)["id"] for r in lignes]
    if ids:
        db.execute(f"DELETE FROM backtests WHERE source=? AND source_id NOT IN ({','.join('?' * len(ids))})",
                   [source] + ids)

