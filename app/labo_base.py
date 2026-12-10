# -*- coding: utf-8 -*-
"""Données du Labo (port de la V1, demande de Baptiste 29/11 : « exactement comme avant »).

Le code du Labo de la V1 (labo_v1.py, recopié tel quel) lit une table `trades` au format de la V1. On lui
donne donc une base à ce format, UNE PAR PROFIL : %USERPROFILE%\\.deskv2\\data\\labo_<profil>.db, remplie avec :
  - les trades (réels + backtests) de la COPIE de la base V1 (v1_<profil>_copie.db, faite par « Importer
    depuis la V1 ») avec les calculs du Labo déjà faits par la V1 ; + comptes, calendrier éco, réglages ;
  - les backtests pris dans la V2 (id = 10 000 000 + id du backtest), dont le Labo calcule lui-même les
    analyses en fond (comme la V1 le faisait pour chaque nouveau trade).
Rien n'est jamais écrit dans la V1 : seule la base labo_<profil>.db (propre à la V2) est écrite.

Ce module fournit aussi les petits remplaçants (`db`, `profiles`, `rollover`, `mt5_sync`) des modules de la
V1 dont le code recopié a besoin.
"""
import json
import sqlite3
import threading
import time
from datetime import datetime
from pathlib import Path

from . import marche, stockage

DECALAGE_V2 = 10_000_000        # id d'un backtest V2 dans la base du Labo = 10 000 000 + son id

# fonctions branchées par main.py au démarrage (évite les imports circulaires)
PROFIL = None                   # () -> profil actif de la V2 {id, profil_v1, …}
MT5 = None                      # (fn, *args) -> résultat de fn avec MT5 branché sur le bon compte (main._mt5)
TROUVER_SYMBOLE = None          # nom V1 (EURUSD) -> symbole du broker (EURUSD.r…)
BOUGIES_PC = None               # () -> Path de histdata_m1.db du PC
MT5_DISPO = None                # () -> bool

SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts(
  id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL, type TEXT NOT NULL DEFAULT 'real', broker TEXT,
  currency TEXT DEFAULT 'EUR', starting_balance REAL DEFAULT 0, is_active INTEGER DEFAULT 1, sort INTEGER DEFAULT 0);
CREATE TABLE IF NOT EXISTS trades(
  id INTEGER PRIMARY KEY AUTOINCREMENT, account_id INTEGER, symbol TEXT NOT NULL, direction TEXT NOT NULL,
  status TEXT NOT NULL DEFAULT 'open', entry REAL, stop REAL, take_profit REAL, exit REAL,
  size REAL, risk_pct REAL, risk_amount REAL, result_amount REAL, result_r REAL, session TEXT,
  opened_at TEXT, closed_at TEXT, confidence INTEGER DEFAULT 3, emotion TEXT DEFAULT '', note TEXT DEFAULT '',
  followed_setup INTEGER DEFAULT 1, respected_risk INTEGER DEFAULT 1, followed_rules INTEGER DEFAULT 1,
  emotional_control INTEGER DEFAULT 4, discipline_score REAL DEFAULT 0);
CREATE TABLE IF NOT EXISTS economic_events(
  id INTEGER PRIMARY KEY AUTOINCREMENT, dt_utc TEXT NOT NULL, currency TEXT, impact TEXT,
  ff_impact TEXT DEFAULT '', inv_stars INTEGER DEFAULT 0, title TEXT, actual TEXT, forecast TEXT, previous TEXT,
  source TEXT DEFAULT 'seed', UNIQUE(dt_utc, currency, title));
CREATE TABLE IF NOT EXISTS app_meta(key TEXT PRIMARY KEY, value TEXT);
CREATE TABLE IF NOT EXISTS labo_v2(cle TEXT PRIMARY KEY, valeur TEXT);
"""
# colonnes ajoutées à `trades` par les migrations de la V1 (db.py), dans le même ordre
COLONNES_V1 = [
    "overnight INTEGER DEFAULT 0", "management TEXT DEFAULT ''", "excursion TEXT DEFAULT ''", "entry_bt TEXT DEFAULT ''",
    "be_bt TEXT DEFAULT ''", "trail_bt TEXT DEFAULT ''", "partial_bt TEXT DEFAULT ''", "stopopt_bt TEXT DEFAULT ''",
    "playbook_bt TEXT DEFAULT ''", "combo_be TEXT DEFAULT ''", "retake TEXT DEFAULT ''", "would_take INTEGER",
    "size_atr REAL", "skip_reasons TEXT DEFAULT ''", "trend_quality TEXT DEFAULT ''", "liq_ctx TEXT DEFAULT ''",
    "renfort_bt TEXT DEFAULT ''", "roundtp_bt TEXT DEFAULT ''", "bos_ctx TEXT DEFAULT ''", "amp_ctx TEXT DEFAULT ''",
    "sess_ctx TEXT DEFAULT ''", "liq2_ctx TEXT DEFAULT ''", "news_ctx TEXT DEFAULT ''", "exec_bt TEXT DEFAULT ''",
    "kind TEXT DEFAULT 'real'", "mt5_position_ids TEXT DEFAULT ''", "mt5_account_login TEXT DEFAULT ''",
    "commission REAL", "origin TEXT DEFAULT ''", "draft INTEGER DEFAULT 0", "day_range_pct REAL"]
# colonnes CALCULÉES par le Labo (remises à zéro quand un backtest V2 change)
CALCULS = ["excursion", "entry_bt", "be_bt", "trail_bt", "partial_bt", "stopopt_bt", "playbook_bt", "combo_be",
           "liq_ctx", "renfort_bt", "roundtp_bt", "bos_ctx", "amp_ctx", "sess_ctx", "liq2_ctx", "news_ctx", "exec_bt"]
_PRETES = set()
_VERROU = threading.Lock()
_SYNCHRO = {}                   # profil -> heure de la dernière synchronisation


def chemin(pid=None):
    return stockage.DOSSIER / f"labo_{pid or PROFIL()['id']}.db"


def _preparer(p):
    c = sqlite3.connect(p, timeout=30)
    c.executescript(SCHEMA)
    have = {r[1] for r in c.execute("PRAGMA table_info(trades)")}
    for ddl in COLONNES_V1:
        if ddl.split()[0] not in have:
            c.execute("ALTER TABLE trades ADD COLUMN " + ddl)
    c.execute("CREATE INDEX IF NOT EXISTS ix_lab_kso ON trades(kind, status, opened_at)")
    c.commit()
    c.close()


def connexion():
    p = chemin()
    if str(p) not in _PRETES:
        stockage.DOSSIER.mkdir(parents=True, exist_ok=True)
        _preparer(p)
        _PRETES.add(str(p))
    c = sqlite3.connect(p, timeout=30)
    c.row_factory = sqlite3.Row
    return c


# ------------------------------------------------------------------ synchronisation V1 (copie) + backtests V2
def _copier_v1(c, profil_v1):
    src = stockage.DOSSIER / f"v1_{profil_v1}_copie.db"
    if not src.exists():
        return
    st = src.stat()
    marque = f"{st.st_mtime:.0f}:{st.st_size}"
    if (c.execute("SELECT valeur FROM labo_v2 WHERE cle='v1_copie'").fetchone() or [None])[0] == marque:
        return
    v = sqlite3.connect(f"file:{src.as_posix()}?mode=ro", uri=True)
    v.row_factory = sqlite3.Row
    try:
        tables = {r[0] for r in v.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        mes = {t: [r[1] for r in c.execute(f"PRAGMA table_info({t})")] for t in ("trades", "accounts", "economic_events")}
        with c:
            c.execute(f"DELETE FROM trades WHERE id < {DECALAGE_V2}")
            for t in ("accounts", "economic_events"):
                c.execute(f"DELETE FROM {t}")
            for t in ("trades", "accounts", "economic_events"):
                if t not in tables:
                    continue
                cols = [x for x in (r[1] for r in v.execute(f"PRAGMA table_info({t})")) if x in mes[t]]
                q = ",".join(cols)
                sel = f"SELECT {q} FROM {t}" + (f" WHERE id < {DECALAGE_V2}" if t == "trades" else "")
                c.executemany(f"INSERT OR REPLACE INTO {t}({q}) VALUES ({','.join('?' * len(cols))})",
                              (tuple(r) for r in v.execute(sel)))
            if "app_meta" in tables:
                c.executemany("INSERT OR REPLACE INTO app_meta(key, value) VALUES (?,?)",
                              (tuple(r) for r in v.execute("SELECT key, value FROM app_meta")))
            c.execute("INSERT OR REPLACE INTO labo_v2(cle, valeur) VALUES ('v1_copie', ?)", (marque,))
    finally:
        v.close()


def _empreinte(t):
    return json.dumps([t["symbol"], t["direction"], t["entry"], t["stop"], t["take_profit"], t["opened_at"]])


def _copier_v2(c, pid):
    d = stockage.connexion()
    try:
        bts = [dict(r) for r in d.execute("SELECT id, symbole, sens, ouvert, entree, stop, tp, r, mm, propre, raisons "
                                           "FROM backtests WHERE source=? AND NOT (r IS NULL AND COALESCE(brut,'') LIKE '%\"invalide\": {%')",
                                           (f"v2:{pid}",))]   # ordre annulé (TP avant l'OB) : pas un trade
    finally:
        d.close()
    # empreinte (paire, sens, entrée, stop, TP, heure) rangée dans mt5_position_ids, inutilisé pour un backtest
    deja = {r["id"]: r["empreinte"] for r in c.execute(
        "SELECT id, COALESCE(mt5_position_ids,'') AS empreinte FROM trades WHERE id >= ?", (DECALAGE_V2,))}
    vus = set()
    with c:
        for b in bts:
            tid = DECALAGE_V2 + b["id"]
            vus.add(tid)
            t = {"symbol": (b["symbole"] or "").upper(), "direction": "short" if b["sens"] == "short" else "long",
                 "entry": b["entree"], "stop": b["stop"], "take_profit": b["tp"], "opened_at": (b["ouvert"] or "")[:16]}
            emp = _empreinte(t)
            base = (t["symbol"], t["direction"], t["entry"], t["stop"], t["take_profit"], t["opened_at"],
                    b["r"], b["mm"] or "", b["propre"], b["raisons"] or "")
            if tid not in deja:
                c.execute("INSERT INTO trades(id, symbol, direction, entry, stop, take_profit, opened_at, result_r, management, "
                          "would_take, skip_reasons, status, kind, origin, draft, note, mt5_position_ids, closed_at, "
                          + ", ".join(CALCULS) + ") VALUES (?,?,?,?,?,?,?,?,?,?,?,'closed','backtest','',0,'Backtest V2',?,?"
                          + ",NULL" * len(CALCULS) + ")", (tid,) + base + (emp, t["opened_at"]))
            else:
                c.execute("UPDATE trades SET symbol=?, direction=?, entry=?, stop=?, take_profit=?, opened_at=?, result_r=?, "
                          "management=?, would_take=?, skip_reasons=?, closed_at=opened_at WHERE id=?", base + (tid,))
                if deja[tid] != emp:            # entrée / stop / TP / heure changés : les analyses sont à refaire
                    c.execute(f"UPDATE trades SET {', '.join(k + '=NULL' for k in CALCULS)}, size_atr=NULL, "
                              "day_range_pct=NULL, mt5_position_ids=? WHERE id=?", (emp, tid))
        for tid in set(deja) - vus:              # backtest supprimé dans la V2
            c.execute("DELETE FROM trades WHERE id=?", (tid,))


def synchroniser(force=False):
    """Met la base du Labo du profil actif à jour (copie V1 + backtests V2). Au plus toutes les 20 s."""
    p = PROFIL()
    if not force and time.time() - _SYNCHRO.get(p["id"], 0) < 20:
        return
    with _VERROU:
        c = connexion()
        try:
            _copier_v1(c, p["profil_v1"])
            _copier_v2(c, p["id"])
        finally:
            c.close()
        _SYNCHRO[p["id"]] = time.time()


# ------------------------------------------------------------------ remplaçants des modules de la V1
class _Db:
    """`db` de la V1 : get_conn() = base du Labo du profil actif ; DATA_DIR = dossier des données de la V2."""
    @staticmethod
    def get_conn():
        return connexion()

    @property
    def DATA_DIR(self):
        return str(stockage.DOSSIER)


db = _Db()


class _Profiles:
    @staticmethod
    def current():
        return (PROFIL() or {}).get("profil_v1") or "baptiste"


profiles = _Profiles()


class _Rollover:
    @staticmethod
    def summary(percentile=85):
        return marche.rollover_summary(percentile) or {"pairs": []}

    @staticmethod
    def last_harvest_date():
        s = marche.rollover_summary(85) or {}
        return (s.get("last_harvest") or "")[:10] or None


rollover = _Rollover()


class _Mt5Sync:
    """mt5_sync.fetch_candles de la V1, branché sur le MT5 de la V2. Dates = heure de Paris (heure du PC)
    → bougies en epoch UTC, comme la V1 avec un décalage de compte à 0."""
    @staticmethod
    def fetch_candles(cfg, symbol, tf, start_dt, end_dt):
        from . import mt5_source

        def lire():
            with mt5_source._verrou:
                sym = TROUVER_SYMBOLE(symbol) or symbol
            return mt5_source.bougies_periode(sym, tf, start_dt.timestamp(), end_dt.timestamp())
        return MT5(lire)


mt5_sync = _Mt5Sync()


def mt5_pour_trade(t):
    """_mt5_for_trade de la V1 : un « compte » si MT5 est branché (sinon None → bougies du PC)."""
    try:
        return {"tz_offset_min": 0} if MT5_DISPO and MT5_DISPO() else None
    except Exception:
        return None


def hist_rows(symbol, start, end):
    """_hist_rows de la V1 : bougies M1 HistData du PC (Documents\\Bougies desk\\histdata_m1.db), même échelle."""
    p = BOUGIES_PC() if BOUGIES_PC else None
    if not p or not Path(p).exists():
        return None
    conn = sqlite3.connect(f"file:{Path(p).as_posix()}?mode=ro", uri=True)
    try:
        return conn.execute("SELECT ts,o,h,l,c FROM hist_candles WHERE symbol=? AND ts BETWEEN ? AND ? ORDER BY ts",
                            (symbol, int(start), int(end))).fetchall()
    except Exception:
        return None
    finally:
        conn.close()
