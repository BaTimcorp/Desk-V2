# -*- coding: utf-8 -*-
"""Base SQLite de la V2 : HORS du Drive (%USERPROFILE%\\.deskv2\\data\\desk.db).

Une base ouverte pendant que Google Drive la synchronise peut s'abîmer : elle vit donc à côté du venv.
"""
import os
import sqlite3
from pathlib import Path

DOSSIER = Path(os.environ.get("DESKV2_DATA") or (Path.home() / ".deskv2" / "data"))
BASE = DOSSIER / "desk.db"
# Desk en ligne (Render) : DESK_EN_LIGNE=1. MT5 passe alors par l'agent du PC (distant.py), les données sont
# sauvegardées sur le Drive par l'API (en_ligne.py) et le code d'accès est toujours demandé.
EN_LIGNE = os.environ.get("DESK_EN_LIGNE", "").strip() not in ("", "0", "non", "false")


def dossier_v1(racine):
    """Dossier « Desk Trading » de la V1 (lecture seule) : à côté de « Desk V2 » sur le Drive du PC ;
    en ligne, sa copie téléchargée par en_ligne.py (DESK_V1_DOSSIER)."""
    perso = os.environ.get("DESK_V1_DOSSIER")
    return Path(perso) if perso else Path(racine).parent / "Desk Trading"

SCHEMA = """
CREATE TABLE IF NOT EXISTS backtests(
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  source TEXT NOT NULL,              -- 'v1:baptiste' (importé de la V1) | 'v2:baptiste' (pris dans la V2)
  source_id INTEGER NOT NULL,        -- id du trade dans la base d'origine
  symbole TEXT, sens TEXT,           -- sens : long | short
  ouvert TEXT, ferme TEXT,           -- heures de Paris (ISO), comme dans la V1
  entree REAL, stop REAL, tp REAL, sortie REAL,
  r REAL,                            -- résultat en R (result_r de la V1)
  mm TEXT DEFAULT '',                -- JSON money management {mode: {r, dur, why…}}
  propre INTEGER,                    -- 1 chart propre | 0 setup seul | NULL non renseigné
  raisons TEXT DEFAULT '',           -- JSON raisons « setup seul »
  note TEXT DEFAULT '',
  brut TEXT DEFAULT '',              -- ligne d'origine complète (JSON), pour ne rien perdre
  importe_le TEXT,
  UNIQUE(source, source_id)
);
CREATE TABLE IF NOT EXISTS meta(cle TEXT PRIMARY KEY, valeur TEXT);
CREATE TABLE IF NOT EXISTS setups(          -- setups collés depuis l'extension TradingView (Fibo + zones par UT)
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  profil TEXT DEFAULT 'baptiste',     -- baptiste | tim : setups séparés par profil
  cree_le TEXT, symbole_tv TEXT, symbole TEXT, sens TEXT, ut TEXT,
  debut INTEGER, fin INTEGER,        -- les 2 points du Fibo (UTC, secondes)
  fibo TEXT, zones TEXT, ob TEXT,    -- JSON
  entree REAL, stop REAL, tp REAL,
  resultats TEXT DEFAULT '',         -- JSON : réaction de chaque zone (reactions.py)
  statut TEXT DEFAULT 'à mesurer',   -- à mesurer | en cours | mesuré | erreur : …
  mesure_le TEXT,
  UNIQUE(profil, symbole_tv, debut, fin)
);
CREATE TABLE IF NOT EXISTS surveillances(   -- annulation auto d'un ordre STOP si le prix touche le bas (haut) de l'OB
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ticket INTEGER, compte TEXT, symbole TEXT, sens TEXT,   -- sens : BUY (Buy Stop) | SELL (Sell Stop)
  niveau REAL,
  statut TEXT,                       -- active | annulé | déclenché ou retiré | retirée | remplacée | erreur : …
  cree_le TEXT, fin_le TEXT, prix_touche REAL
);
CREATE TABLE IF NOT EXISTS notifs_masquees(  -- notifications supprimées (croix) par profil, oubliées après 14 jours
  profil TEXT, cle TEXT, le TEXT,
  PRIMARY KEY(profil, cle)
);
CREATE TABLE IF NOT EXISTS prises(          -- trades réels préparés avec l'extension (Idée de trade) : captures d'entrée
  id INTEGER PRIMARY KEY AUTOINCREMENT,      -- leurs captures : table captures avec backtest_id = -id (Tim 07/12)
  profil TEXT, symbole TEXT, sens TEXT, entree REAL, stop REAL, tp REAL, cree_le TEXT, tendance TEXT, ob TEXT, uid TEXT
);
CREATE TABLE IF NOT EXISTS captures(        -- captures des backtests V2 (images dans data/captures/<empreinte>.<ext>)
  backtest_id INTEGER, cle TEXT,     -- cle : htf_before | ltf_before | ltf_after | evolution | shot_N
  empreinte TEXT, type TEXT,         -- type : image/png …
  PRIMARY KEY(backtest_id, cle)
);
CREATE TABLE IF NOT EXISTS ordres(          -- journal de chaque ordre envoyé par le desk (accepté ou refusé)
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  le TEXT, login INTEGER, action TEXT, symbole TEXT,
  demande TEXT,                      -- requête MT5 complète (JSON)
  retcode INTEGER, ticket INTEGER,
  resultat TEXT                      -- « ok » ou la raison du refus
);
"""


COLONNES_SETUPS = ("id, cree_le, symbole_tv, symbole, sens, ut, debut, fin, fibo, zones, ob, entree, stop, tp, "
                   "resultats, statut, mesure_le")


def connexion():
    DOSSIER.mkdir(parents=True, exist_ok=True)
    c = sqlite3.connect(BASE)
    c.row_factory = sqlite3.Row
    c.executescript(SCHEMA)
    # base d'avant les profils (27/11/2026) : les setups existants vont à Baptiste
    if "profil" not in [r[1] for r in c.execute("PRAGMA table_info(setups)")]:
        sql = SCHEMA[SCHEMA.index("CREATE TABLE IF NOT EXISTS setups("):SCHEMA.index("CREATE TABLE IF NOT EXISTS surveillances(")]
        with c:
            c.execute("ALTER TABLE setups RENAME TO setups_avant_profils")
            c.executescript(sql)
            c.execute(f"INSERT INTO setups({COLONNES_SETUPS}, profil) SELECT {COLONNES_SETUPS}, 'baptiste' FROM setups_avant_profils")
            c.execute("DROP TABLE setups_avant_profils")
    return c
