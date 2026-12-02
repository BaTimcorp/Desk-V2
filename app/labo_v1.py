# -*- coding: utf-8 -*-
"""Labo de la V1, RECOPIÉ TEL QUEL dans la V2 (demande de Baptiste 29/11 : « exactement comme avant le Labo »).

Tout ce qui suit la ligne « ===== code de la V1 ===== » est extrait mot pour mot de trading_os/app/main.py
(dépôt V1, lecture seule) par scratchpad/labo/extraire.py : les mêmes analyses, les mêmes endpoints
/api/labo/*, /api/stats/mm*, /api/backtests/stats. Seuls changent, AU-DESSUS de cette ligne, les branchements :
  - base : labo_base (format V1 : copie de la base V1 + backtests V2), une par profil ;
  - bougies : HistData du PC (comme la V1 sur le PC) et MT5 de la V2 ;
  - news / rollover : copies des bases de marché de la V1 (dossier « marche ») ;
  - `app` = un APIRouter monté par main.py.
"""
import calendar
import contextvars as _cv
import json
import math
import time
from datetime import datetime, timedelta, date, timezone   # noqa: F401
from typing import Optional

from fastapi import APIRouter, HTTPException

from . import labo_engine, mm_compute
from .labo_base import db, profiles, rollover, mt5_sync, mt5_pour_trade, hist_rows

app = APIRouter()
MT5_REMOTE = False
TAKE_FILTER = _cv.ContextVar("take_filter", default="")     # « Je l'aurais pris ? » (en-tête X-Desk-Take)


def rows(q, args=()):
    conn = db.get_conn()
    try:
        return [dict(r) for r in conn.execute(q, args).fetchall()]
    finally:
        conn.close()


def one(q, args=()):
    conn = db.get_conn()
    try:
        r = conn.execute(q, args).fetchone()
        return dict(r) if r else None
    finally:
        conn.close()


def account_clause(account: Optional[str]):
    """(clause SQL, params) : compte (None/Tous = tout) + filtre « Je l'aurais pris ? » (backtests seulement)."""
    take = {"yes": " AND (kind<>'backtest' OR COALESCE(would_take,1)=1) ",
            "no": " AND (kind<>'backtest' OR would_take=0) "}.get(TAKE_FILTER.get(), "")
    if account and account not in ("Tous", "all", ""):
        acc = one("SELECT id FROM accounts WHERE name=?", (account,))
        if acc:
            return (" AND account_id=? " + take, [acc["id"]])
    return (take, [])


def _hist_rows(symbol, start, end):
    return hist_rows(symbol, start, end)


def _mt5_for_trade(t):
    return mt5_pour_trade(t)


def _mt5_cfg(m):
    return m


# ===== code de la V1 =====
def _amp_backfill_once(batch=10):
    """Remplit `day_range_pct` (amplitude du jour à l'entrée, règle R3) des trades qui ne l'ont pas,
    via MT5 (`_m1_for_trade` = MT5 d'abord). Tourne DANS le thread du poller → un seul client MT5.
    Sentinelle -1 = « calculé mais pas de bougie ce jour-là / trop vieux » pour ne pas re-tenter sans
    fin ; un trade récent sans bougie (MT5 momentanément injoignable) reste NULL et sera réessayé.
    Sentinelle et NULL sont < PLAN_AMP_MAX → jamais exclus du set Plan (on n'exclut que si ≥ 0,7 %)."""
    todo = rows("SELECT * FROM trades WHERE day_range_pct IS NULL AND symbol IS NOT NULL "
                "AND opened_at IS NOT NULL ORDER BY opened_at DESC LIMIT ?", (batch,))
    if not todo:
        return
    now = datetime.now()
    for t in todo:
        try:
            opened = datetime.fromisoformat(t["opened_at"])
        except (TypeError, ValueError):
            _set_day_range(t["id"], -1.0); continue
        ctx = _m1_for_trade(t, with_news=False, days_before=1)
        if not ctx or ctx.get("error") or not ctx.get("candles") or ctx.get("entry_ts") is None:
            # aucune bougie : si le trade est vieux (> ~5 mois, hors fenêtre MT5), on abandonne
            # (sentinelle) ; s'il est récent, on laisse NULL → réessai quand MT5 sera joignable.
            if (now - opened).days > 160:
                _set_day_range(t["id"], -1.0)
            continue
        ets = ctx["entry_ts"]
        mid = ets - (opened.hour * 3600 + opened.minute * 60 + opened.second)
        day = [c for c in ctx["candles"] if mid <= c["t"] < ets and c.get("o")]
        if len(day) < 2:
            _set_day_range(t["id"], -1.0); continue     # bougies chargées mais rien avant l'entrée ce jour
        op = day[0]["o"]
        hi = max(c["h"] for c in day); lo = min(c["l"] for c in day)
        _set_day_range(t["id"], round((hi - lo) / op * 100, 3))


def _set_day_range(tid, val):
    conn = db.get_conn()
    try:
        conn.execute("UPDATE trades SET day_range_pct=? WHERE id=?", (val, tid))
        conn.commit()
    finally:
        conn.close()


def _labo_save_col(tid, col, data):
    conn = db.get_conn()
    try:
        conn.execute(f"UPDATE trades SET {col}=? WHERE id=?", (json.dumps(data), tid))
        conn.commit()
    finally:
        conn.close()


def _labo_backfill_once(batch=2):
    """AUTO-UPDATE du Labo : calcule TOUTES les colonnes d'analyse d'un trade dès qu'il est journalisé,
    depuis le thread du poller (client MT5 UNIQUE — jamais un client MT5 concurrent dans une requête web).
    Marqueur « pas encore analysé » = `entry_bt IS NULL`. Sentinelle {error} écrite si le trade est trop
    vieux pour avoir des bougies (MT5 ~5 mois + histdata) → pas de re-tentative infinie ; un trade récent
    sans bougie (MT5 momentanément injoignable) reste NULL et sera réessayé au prochain cycle."""
    todo = rows("SELECT * FROM trades WHERE entry_bt IS NULL AND status='closed' "
                "AND entry IS NOT NULL AND stop IS NOT NULL AND kind IN ('real','backtest') "
                "ORDER BY opened_at DESC LIMIT ?", (batch,))
    if not todo:
        return
    # (colonne, fonction par-trade) — résolues au runtime (les moteurs sont définis plus bas dans le module)
    specs = [
        ("entry_bt", _entry_comparator_for_trade), ("exec_bt", _execution_for_trade),
        ("be_bt", _be_optimizer_for_trade), ("trail_bt", _trailing_for_trade),
        ("partial_bt", _partial_for_trade), ("stopopt_bt", _stopopt_for_trade),
        ("renfort_bt", _renfort_for_trade), ("liq_ctx", _liquidity_for_trade),
        ("bos_ctx", _bos_for_trade), ("sess_ctx", _session_ctx_for_trade),
        ("news_ctx", _news_ctx_for_trade), ("excursion", _excursion_for_trade),
    ]
    now = datetime.now()
    for t in todo:
        ctx = _m1_for_trade(t, with_news=False)          # sonde bougies (MT5 d'abord, puis histdata)
        if not ctx or ctx.get("error") or not ctx.get("candles"):
            try:
                opened = datetime.fromisoformat(t["opened_at"]) if t["opened_at"] else now
            except (TypeError, ValueError):
                opened = now
            if (now - opened).days > 160:                # trop vieux → sentinelle (plus de retry)
                _labo_save_col(t["id"], "entry_bt", {"error": "aucune bougie sur la période"})
            continue
        for col, fn in specs:
            try:
                r = fn(t)
            except Exception as e:
                r = {"error": str(e)}
            _labo_save_col(t["id"], col, r)


def labo_kind(source: Optional[str]) -> str:
    """Silo visé par le Labo : 'real' (défaut) ou 'backtest'. Seul le Labo est basculable —
    Stats/Plan/Journal/Dashboard restent câblés en dur sur kind='real'."""
    return "backtest" if source == "backtest" else "real"


def relevant_currencies(symbol):
    """Devises sensibles pour une position : les 2 devises de la paire + USD (toujours).
    L'USD impacte tout le marché → on surveille ses annonces même sur une paire sans USD."""
    s = (symbol or "").upper()
    curs = {"USD"}
    if len(s) >= 6:
        curs.add(s[:3]); curs.add(s[3:6])
    return curs


def _keep_plan(opened_at):
    """True si l'entrée respecte les RÈGLES HORAIRES FIXES du plan (set « Réel » = ce que Tim aurait
    vraiment pris) : R1 = pas d'entrée 12h30-13h30 (tous les jours) ; R2 = pas d'entrée mer/ven à partir
    de 17h. Heure = `opened_at` (heure Paris de saisie). opened_at illisible → exclu (prudence)."""
    try:
        dt = datetime.fromisoformat(opened_at)
    except (TypeError, ValueError):
        return False
    hm = dt.hour * 60 + dt.minute
    if 12 * 60 + 30 <= hm < 13 * 60 + 30:            # R1
        return False
    if dt.weekday() in (2, 4) and dt.hour >= 17:     # R2 (mercredi=2, vendredi=4)
        return False
    return True


PLAN_AMP_MAX = 0.7   # R3 : amplitude (range) max du jour déjà parcourue à l'entrée, en % (au-delà = edge nul)


_SIZE_ATR_FAILED = {}            # (profil, id) -> heure de l'échec : réessai 30 min plus tard


_SIZE_ATR_STATUS = {"last_run": None, "last_done": 0, "total": 0, "last_fail": 0, "last_error": None}


def _size_atr_of(t):
    """Taille relative du setup : |entrée − stop| ÷ ATR14 H1 calculé sur les ~24 h de bougies AVANT
    l'entrée. Rapide : ne lit que 3 jours AVANT l'entrée dans histdata (pas la suite du trade).
    None = bougies indisponibles pour l'instant (agent éteint) ; -1 = incalculable."""
    try:
        ets = calendar.timegm(datetime.fromisoformat(t["opened_at"]).timetuple()) - 3600   # ancre histdata
    except (TypeError, ValueError):
        return -1.0
    rows_ = _hist_rows(t["symbol"], ets - 3 * 86400, ets - 1)        # 3 j : couvre un lundi matin (vendredi inclus)
    pre = None
    if rows_ and len(rows_) >= 15 * 60:
        pre = [{"t": r[0], "h": r[2], "l": r[3], "c": r[4]} for r in rows_[-24 * 60:]]
    else:                                   # hors couverture histdata → MT5 (plus lent)
        ctx = _m1_for_trade(t, with_news=False, days_before=2)
        if not ctx or ctx.get("error") or not ctx.get("candles") or ctx.get("entry_ts") is None:
            return None if rows_ is None else -1.0
        pre = [c for c in ctx["candles"] if c["t"] < ctx["entry_ts"]][-24 * 60:]
        if len(pre) < 15 * 60:
            return -1.0
    atr = _atr_h1_from_candles(pre)
    if not atr:
        return -1.0
    return round(abs(float(t["entry"]) - float(t["stop"])) / atr, 2)


def _size_atr_backfill(batch=40):
    """Remplit `size_atr` des trades qui ne l'ont pas. Renvoie le nombre de trades mesurés."""
    key = profiles.current()
    now = time.time()
    todo = rows("SELECT * FROM trades WHERE size_atr IS NULL AND entry IS NOT NULL AND stop IS NOT NULL "
                "AND entry<>stop AND opened_at IS NOT NULL ORDER BY opened_at DESC LIMIT 200")
    done = 0
    vals = []
    for t in todo:
        if len(vals) >= batch:
            break
        if now - _SIZE_ATR_FAILED.get((key, t["id"]), 0) < 1800:
            continue
        try:
            v = _size_atr_of(t)
        except Exception as e:
            v = None
            _SIZE_ATR_STATUS["last_error"] = f"{type(e).__name__}: {e}"[:200]
        if v is None:
            _SIZE_ATR_FAILED[(key, t["id"])] = now
            _SIZE_ATR_STATUS["last_fail"] += 1
            continue
        vals.append((v, t["id"]))
    if vals:
        conn = db.get_conn()
        try:
            conn.executemany("UPDATE trades SET size_atr=? WHERE id=?", vals)
            conn.commit()
        finally:
            conn.close()
        done = len(vals)
    return done


_RACE_FAILED = {}                # (profil, id) -> heure de l'échec du calcul course TP/SL


def _race_backfill(batch=20):
    """Calcule l'excursion (avec la course TP / SL) des trades clôturés avec TP qui ne l'ont pas encore
    (bougies via l'agent). Renvoie le nombre de trades calculés."""
    key = profiles.current()
    now = time.time()
    todo = rows("SELECT * FROM trades WHERE status='closed' AND entry IS NOT NULL AND stop IS NOT NULL "
                "AND take_profit IS NOT NULL AND entry<>stop AND COALESCE(excursion,'') NOT LIKE '%\"race\"%' "
                "ORDER BY opened_at DESC LIMIT 200")
    done = 0
    for t in todo:
        if done >= batch:
            break
        if now - _RACE_FAILED.get((key, t["id"]), 0) < 1800:
            continue
        try:
            ex = _excursion_for_trade(t)
        except Exception:
            ex = None
        if _save_excursion(t["id"], ex):
            done += 1
        else:
            _RACE_FAILED[(key, t["id"])] = now
    return done


def _expo(symbol, direction):
    """Exposition devise d'un trade forex : {base:+1, quote:-1} en long, inversé en short."""
    s = (symbol or "").upper()
    base, quote = s[:3], s[3:6]
    if (direction or "") != "short":
        return {base: 1, quote: -1}
    return {base: -1, quote: 1}


def _decorr_first(trades):
    """Dé-corrélation « premier » (règle fixe de Tim : un seul de deux setups corrélés en réel).
    Sur des trades DÉJÀ triés par opened_at, ne garder que le PREMIER d'un cluster corrélé simultané =
    même jour + au moins une devise partagée de MÊME signe d'exposition qu'un trade déjà gardé ce jour.
    Renvoie le sous-ensemble gardé, dans l'ordre."""
    kept, used = [], []                              # used = liste (jour, expo) des trades déjà gardés
    for t in trades:
        day = (t["opened_at"] or "")[:10]
        ex = _expo(t["symbol"], t["direction"])
        clash = any(kd == day and any(c in kex and kex[c] == v for c, v in ex.items())
                    for kd, kex in used)
        if not clash:
            kept.append(t)
            used.append((day, ex))
    return kept


def _combine_real_priority(real, plan):
    """« Total » = ce qu'aurait été le compte de Tim s'il avait pris TOUT ce qu'il devait + tout ce
    qu'il a vraiment fait. Les trades RÉELS sont des faits → tous gardés (même deux réels corrélés).
    Les setups du plan ne s'ajoutent QUE là où il n'y avait pas déjà une position corrélée le même jour
    (ni un réel, ni un setup plan déjà gardé). Renvoie la liste fusionnée triée par opened_at."""
    kept = list(real)
    used = [((t["opened_at"] or "")[:10], _expo(t["symbol"], t["direction"])) for t in real]
    for t in sorted(plan, key=lambda x: x["opened_at"] or ""):
        day = (t["opened_at"] or "")[:10]
        ex = _expo(t["symbol"], t["direction"])
        clash = any(kd == day and any(c in kex and kex[c] == v for c, v in ex.items())
                    for kd, kex in used)
        if not clash:
            kept.append(t)
            used.append((day, ex))
    kept.sort(key=lambda x: x["opened_at"] or "")
    return kept


@app.get("/api/backtests/stats")
def backtests_stats(account: Optional[str] = None, years: Optional[str] = None, src: str = "bt"):
    """Stats de base du silo backtest (kind='backtest') + une carte par actif (paire). Lecture seule.
    `years` (CSV ex '2024,2025') filtre les stats sur ces années ; `all_years` = liste complète (boutons).
    `src` : 'bt' = backtests étudiés (défaut, exclut les loupés), 'loupe' = seulement les loupés,
    'reel' = backtests conformes au plan (ce que Tim aurait vraiment pris : hors 12h30-13h30, hors
    mer/ven ≥17h), 'all' = tout."""
    clause, params = account_clause(account)
    # Filtre de source. Familles BACKTEST (bt/loupe/correle/horaire/avant_news/all) : `oclause` = fragment
    # SQL sur origin (sert aussi au COUNT n_total). Sources DÉRIVÉES (plan/executed/total) : construites
    # en Python ci-dessous, oclause=None.
    if src in ("loupe", "correle", "horaire", "avant_news"):
        oclause = f" AND origin='{src}'"        # src whitelisté ci-dessus → pas d'injection
    elif src == "all":
        oclause = ""
    elif src in ("plan", "executed", "total"):
        oclause = None
    else:                                            # 'bt' (défaut) = backtests étudiés purs
        oclause = " AND COALESCE(origin,'') NOT IN ('loupe','correle','horaire','avant_news')"
    ylist = [y for y in (years or "").split(",") if y.strip().isdigit()]
    yclause, yparams = ("", [])
    if ylist:
        yclause = " AND substr(opened_at,1,4) IN (" + ",".join("?" * len(ylist)) + ")"
        yparams = ylist
    SEL = "SELECT symbol,result_r,management,opened_at,direction,entry,stop,day_range_pct FROM trades WHERE "

    def _fetch(where):
        return rows(SEL + where + clause + yclause + " ORDER BY opened_at", params + yparams)

    def _plan_set():                                 # backtests purs conformes au plan (R1/R2/R3 + dé-corr « premier »)
        bt = _fetch("kind='backtest' AND status='closed' AND COALESCE(origin,'')=''")
        # R3 : exclut les entrées où l'amplitude du jour ≥ PLAN_AMP_MAX. day_range_pct NULL (hors couverture
        # histdata) = gardé, faute de pouvoir vérifier la règle.
        return _decorr_first([t for t in bt if _keep_plan(t["opened_at"])
                              and (t["day_range_pct"] is None or t["day_range_pct"] < PLAN_AMP_MAX)])

    if src == "plan":                                # « Plan » = ce que Tim DEVRAIT prendre
        trades = _plan_set()
        total_all = len(trades)
    elif src == "executed":                          # « Exécutés » = ses vrais trades journalés (kind='real')
        trades = _fetch("kind='real' AND status='closed'")
        total_all = len(trades)
    elif src == "total":                             # « Total » = Exécutés + Plan, réels prioritaires
        trades = _combine_real_priority(_fetch("kind='real' AND status='closed'"), _plan_set())
        total_all = len(trades)
    else:                                            # familles backtest
        trades = _fetch("kind='backtest' AND status='closed'" + oclause)
        total_all = one("SELECT COUNT(*) n FROM trades WHERE kind='backtest'" + oclause + clause + yclause,
                        params + yparams)["n"]
    # Carte « manque à gagner » : bilan des LOUPÉS (indépendant de `src`). R total + gagnés/perdus.
    lp = rows("SELECT result_r FROM trades WHERE kind='backtest' AND origin='loupe' AND status='closed' "
              "AND result_r IS NOT NULL" + clause, params)
    lseq = [float(x["result_r"]) for x in lp]
    loupe = {"n": len(lseq), "r_total": round(sum(lseq), 1),
             "n_win": sum(1 for r in lseq if r > 0), "n_loss": sum(1 for r in lseq if r < 0),
             "r_win": round(sum(r for r in lseq if r > 0), 1),
             "r_loss": round(sum(r for r in lseq if r < 0), 1)}
    # Corrélés déclinés (setups valides skippés car position corrélée déjà en cours) : DATA à part,
    # PAS un manque à gagner (décision correcte). Sert à l'analyse « ai-je gardé le bon des deux ».
    cp = rows("SELECT result_r FROM trades WHERE kind='backtest' AND origin='correle' AND status='closed' "
              "AND result_r IS NOT NULL" + clause, params)
    cseq = [float(x["result_r"]) for x in cp]
    correle = {"n": len(cseq), "r_total": round(sum(cseq), 1),
               "n_win": sum(1 for r in cseq if r > 0), "n_loss": sum(1 for r in cseq if r < 0)}
    # Buckets DATA hors-plan (setups non pris à cause d'une règle, logués pour TESTER la règle) :
    # hors horaires (12h30-13h30) et avant news (<3h). Comme les corrélés = data, PAS un manque à gagner.
    def _data_bucket(orig):
        dp = rows("SELECT result_r FROM trades WHERE kind='backtest' AND origin=? AND status='closed' "
                  "AND result_r IS NOT NULL" + clause, [orig] + params)
        ds = [float(x["result_r"]) for x in dp]
        return {"n": len(ds), "r_total": round(sum(ds), 1),
                "n_win": sum(1 for r in ds if r > 0), "n_loss": sum(1 for r in ds if r < 0)}
    horaire = _data_bucket("horaire")
    avant_news = _data_bucket("avant_news")
    # Existe-t-il AU MOINS un non-pris (toute origine, MÊME sans résultat calculé ni brouillon) ? →
    # sert à afficher la barre de source + rendre le loupé de l'année en cours (bougies manquantes)
    # atteignable via la liste de récupération.
    np_any = one("SELECT COUNT(*) n FROM trades WHERE kind='backtest' "
                 "AND COALESCE(origin,'') IN ('loupe','correle','horaire','avant_news')" + clause, params)["n"]
    all_years = [r["y"] for r in rows(
        "SELECT DISTINCT substr(opened_at,1,4) y FROM trades WHERE kind='backtest' AND status='closed' "
        "AND opened_at IS NOT NULL" + clause + " ORDER BY y", params) if r["y"]]
    seq, by_sym, by_year, by_ym, mode_r = [], {}, {}, {}, {}
    reqmap = _pe_roll_reqmap()
    for t in trades:
        r = t["result_r"]
        if r is not None:
            seq.append(float(r))
            by_sym.setdefault(t["symbol"] or "—", []).append(float(r))
            yr = (t["opened_at"] or "")[:4]
            if yr:
                by_year.setdefault(yr, []).append(float(r))
            ym = (t["opened_at"] or "")[:7]          # "YYYY-MM" → grille mois × année
            if len(ym) == 7:
                by_ym.setdefault(ym, []).append(float(r))
        try:
            mm = _mm_json(t["management"])
        except Exception:
            mm = {}
        mm = _rollover_aware_mm(mm, t["symbol"], t["direction"], t["entry"], t["stop"], reqmap)
        for k, v in mm.items():
            rv = (v or {}).get("r")
            if rv not in (None, ""):
                try:
                    mode_r[k] = mode_r.get(k, 0.0) + float(rv)
                except (TypeError, ValueError):
                    pass
    n = len(seq)
    wins = sum(1 for r in seq if r > 0)
    assets = []
    for sym, sq in by_sym.items():
        c = len(sq)
        w = sum(1 for r in sq if r > 0)
        assets.append({"symbol": sym, "n": c, "r": round(sum(sq), 1),
                       "wr": round(100 * w / c) if c else 0,
                       "avg": round(sum(sq) / c, 2) if c else 0,
                       "dd": labo_engine.max_drawdown(sq)})
    assets.sort(key=lambda a: a["n"], reverse=True)
    years = []
    for yr, sq in by_year.items():
        c = len(sq)
        w = sum(1 for r in sq if r > 0)
        years.append({"year": yr, "n": c, "r": round(sum(sq), 1),
                      "wr": round(100 * w / c) if c else 0,
                      "avg": round(sum(sq) / c, 2) if c else 0,
                      "dd": labo_engine.max_drawdown(sq)})
    years.sort(key=lambda y: y["year"])
    # grille mois × année (façon FX Replay) : par année, 12 cases (R total du mois) + total année
    monthly = []
    for yr in sorted({k[:4] for k in by_ym}):
        cells, ytot, ynn = [], 0.0, 0
        for mo in range(1, 13):
            sq = by_ym.get(f"{yr}-{mo:02d}")
            if sq:
                cells.append({"r": round(sum(sq), 1), "n": len(sq),
                              "wr": round(100 * sum(1 for x in sq if x > 0) / len(sq))})
                ytot += sum(sq); ynn += len(sq)
            else:
                cells.append(None)
        monthly.append({"year": yr, "cells": cells, "total": round(ytot, 1), "n": ynn})
    best_mode = None
    if mode_r:
        bm = max(mode_r, key=lambda k: mode_r[k])
        best_mode = {"key": bm, "label": ENTRY_MODE_LABELS.get(bm, bm), "r": round(mode_r[bm], 1)}
    return {"n_total": total_all, "n_closed": n, "r_total": round(sum(seq), 1),
            "wr": round(100 * wins / n) if n else 0,
            "avg": round(sum(seq) / n, 2) if n else 0,
            "dd": labo_engine.max_drawdown(seq),
            # séquence chrono (tous actifs confondus) pour la courbe d'équité globale
            "seq": [round(x, 2) for x in seq],
            "best_mode": best_mode, "assets": assets, "years": years, "monthly": monthly,
            "all_years": all_years, "years_shown": ylist, "src": src,
            "loupe": loupe, "correle": correle, "horaire": horaire, "avant_news": avant_news, "np_any": np_any}


RR_BUCKETS = [(0, 1.2), (1.2, 1.5), (1.5, 2), (2, 2.5), (2.5, 3), (3, 3.5), (3.5, 4), (4, 10 ** 6)]


MM_ORDER = ["1RR", "1RR_ON", "2RR", "2RR_ON", "3RR", "3RR_ON", "PERR", "PERR_ON"]


# Cibles PAR PROFIL : Baptiste n'a pas de 1R mais un 4R, ordre PE, 2R, 3R, 4R (demande 2026-10-04).
# Le moteur calcule toujours les 4 cibles ; chaque profil n'en AFFICHE / AGRÈGE que les siennes.
_MM_ORDER_BY_PROFILE = {"baptiste": ["PERR", "PERR_ON", "2RR", "2RR_ON", "3RR", "3RR_ON", "4RR", "4RR_ON"]}


def _mm_order():
    return _MM_ORDER_BY_PROFILE.get(profiles.current(), MM_ORDER)


# _ON = tenu la nuit MAIS rollover-aware (_rollover_aware_mm) : gardé overnight seulement si le coussin
# à 22h survit au rollover de la paire, sinon repli sur la clôture 22h → on les LIBELLE « Rollover ».
MM_LABEL = {"1RR": "1R", "2RR": "2R", "3RR": "3R", "PERR": "PE",
            "1RR_ON": "1R Rollover", "2RR_ON": "2R Rollover", "3RR_ON": "3R Rollover", "PERR_ON": "PE Rollover",
            "4RR": "4R", "4RR_ON": "4R Rollover"}


_PE_ROLL_CACHE = {"map": None, "harvest": None}


def _pe_roll_reqmap():
    """Coussin requis à 85% de survie par (paire, sens), depuis rollover.db. Caché (ré-évalué à chaque
    nouvelle récolte). Vide si pas de data rollover → le mode retombe alors sur le comportement overnight."""
    try:
        hv = rollover.last_harvest_date()
    except Exception:
        return {}
    if _PE_ROLL_CACHE["map"] is not None and _PE_ROLL_CACHE["harvest"] == hv:
        return _PE_ROLL_CACHE["map"]
    m = {}
    try:
        for p in rollover.summary(85).get("pairs", []):
            if not p.get("n"):
                continue
            m[(p["pair"], "long")] = p.get("req_long")
            m[(p["pair"], "short")] = p.get("req_short")
    except Exception:
        m = {}
    _PE_ROLL_CACHE.update(map=m, harvest=hv)
    return m


def _rollover_aware_mm(mm, symbol, direction, entry, stop, reqmap):
    """Rend les modes OVERNIGHT réalistes : chaque {cible}_ON n'est TENU la nuit que si le coussin
    prix→SL à 22h (= risque × (1 + R du même mode en JOUR)) survit au coussin requis rollover de la
    paire (req85, vraies mèches FTMO ×10 vs bougies) ; sinon il retombe sur le résultat JOUR (fermé
    22h). Généralise l'ancien PE_ROLL aux 4 cibles → le mode « PE Rollover » séparé n'existe plus.
    Renvoie une COPIE transformée (TP_ON/PE_ROLL fondus/retirés). reqmap vide → aucun changement."""
    out = dict(mm or {})
    out.pop("PE_ROLL", None)
    out.pop("TP_ON", None)                              # doublon de PERR_ON en backtest → fondu
    try:
        pair = (symbol or "")[:6].upper()
        pip = 0.01 if "JPY" in pair else 0.0001
        risk_pips = abs(float(entry) - float(stop)) / pip
    except (TypeError, ValueError):
        return out
    if risk_pips <= 0:
        return out
    req = reqmap.get((pair, direction))
    for on_key, day_key in (("1RR_ON", "1RR"), ("2RR_ON", "2RR"), ("3RR_ON", "3RR"), ("4RR_ON", "4RR"), ("PERR_ON", "PERR")):
        on, day = mm.get(on_key), mm.get(day_key)
        if not on or not day:
            continue
        r_day = day.get("r")
        if r_day in (None, ""):
            continue
        try:
            r_day = float(r_day)
        except (TypeError, ValueError):
            continue
        cushion = risk_pips * (1 + r_day)              # coussin prix→SL à 22h (pips)
        hold = (req is None) or (cushion >= req)       # pas de data rollover → on tient (comportement d'origine)
        src = on if hold else day
        out[on_key] = {"r": src.get("r"), "dur": src.get("dur"),
                       "held": bool(hold), "cushion": round(cushion, 1), "req85": req}
    return out


def _labo_trade_set(source, clause="", params=None):
    """Set de trades (avec management) pour une source du Labo : real | backtest | plan | total.
    - plan  = backtests conformes au plan (origin='', R1/R2 horaires + R3 amplitude<0,7 + dé-corr « premier »).
    - total = trades réels PRIORITAIRES + setups du plan (dé-corrélés des positions déjà présentes le même jour).
    Réutilise la même logique que l'onglet Backtest (_keep_plan/_decorr_first/_combine_real_priority)."""
    params = params or []
    cols = "id, symbol, result_r, management, opened_at, direction, entry, stop, day_range_pct, entry_bt"

    def fetch(where):
        return rows(f"SELECT {cols} FROM trades WHERE {where} AND COALESCE(management,'')<>''"
                    + clause + " ORDER BY opened_at", list(params))

    def plan_set():
        bt = fetch("kind='backtest' AND status='closed' AND COALESCE(origin,'')=''")
        return _decorr_first([t for t in bt if _keep_plan(t["opened_at"])
                              and (t["day_range_pct"] is None or t["day_range_pct"] < PLAN_AMP_MAX)])
    if source == "plan":
        return plan_set()
    if source == "total":
        return _combine_real_priority(fetch("kind='real' AND status='closed'"), plan_set())
    return fetch("kind='%s' AND status='closed'" % labo_kind(source))


def _labo_col_rows(source, cols, clause="", params=None):
    """Lignes (colonnes `cols`) des trades clôturés d'une source Labo — real | backtest | plan | total.
    plan/total = MÊMES sous-ensembles que _labo_trade_set (R1/R2/R3 + dé-corr / réels prioritaires),
    résolus en set d'id puis relus avec les colonnes d'analyse demandées (be_bt, liq_ctx, …). Ordre
    chronologique (opened_at) pour que les max drawdown soient justes. `cols` doit lister les colonnes
    voulues (inclure `id` si l'appelant en a besoin)."""
    params = params or []
    if source in ("plan", "total"):
        ids = [t["id"] for t in _labo_trade_set(source, clause, params)]
        if not ids:
            return []
        qm = ",".join("?" * len(ids))
        return rows(f"SELECT {cols} FROM trades WHERE id IN ({qm}) ORDER BY opened_at", ids)
    k = labo_kind(source)
    return rows(f"SELECT {cols} FROM trades WHERE kind=? AND status='closed'{clause} ORDER BY opened_at",
                [k] + params)


RR_OUT_MODES = {"TP_ON": "PE tenu la nuit jusqu'au TP"}


_MM_TARGET_R = {"1RR": 1, "2RR": 2, "3RR": 3, "4RR": 4}


def _rr_out_class(v, r, target):
    """Issue d'un mode MM stocké : 'tp' (cible touchée), 'sl', 'be', 'cut' (coupé avant), None = à exclure."""
    why = v.get("why") or ""
    if why.startswith("Prix d'entrée absent"):
        return None
    if why.startswith("Stop") or "→ stop" in why:
        return "sl"
    if why.startswith("Cible"):
        return "tp"
    if why.startswith("Break-even"):
        return "be"
    if why:
        return "cut"
    return "tp" if r >= target - 0.03 else "sl" if r <= -0.97 else "cut"   # vieux trade sans raison


def _rr_out_summ(lst, label):
    if not lst:
        return None
    n = len(lst)
    c = {k: sum(1 for p in lst if p[2] == k) for k in ("tp", "sl", "be", "cut")}
    cut_r = [p[1] for p in lst if p[2] == "cut"]
    rs = [p[1] for p in lst]
    return {"label": label, "n": n, **{k: c[k] for k in c},
            **{k + "_pct": round(100 * c[k] / n) for k in c},
            "cut_pos": sum(1 for r in cut_r if r > 0), "cut_avg": round(sum(cut_r) / len(cut_r), 2) if cut_r else None,
            "avg": round(sum(rs) / n, 2), "total": round(sum(rs), 1)}


RR_SIZES = {"petit": "Petit", "moyen": "Moyen", "gros": "Gros"}


RACE_LEVELS = (20, 40, 60, 80, 100)


@app.get("/api/labo/rr-outcome")
def labo_rr_outcome(account: Optional[str] = None, source: str = "real", mode: str = "TP_ON", size: str = "all"):
    """Labo › TP / SL selon le RR. `targets` = une ligne par cible MM du profil (PE, 2R, 3R, 4R, jour et
    Rollover) : part des trades qui touchent la cible, le stop, le break-even, ou sont coupés avant.
    `buckets` = même chose pour le mode choisi, par tranche de RR du TP. Lu dans le `why` du MM stocké.
    `size` = petit / moyen / gros (tiers des tailles de setup de la source : stop ÷ ATR si mesuré, sinon
    pips). `levels` = par taille, % de trades allés à 20/40/60/80/100 % du TP et du stop AVANT que l'un des
    deux soit touché (excursion stockée, clé `race`)."""
    order = _mm_order()
    modes = {**RR_OUT_MODES, **{k: MM_LABEL.get(k, k) for k in order}}
    mode = mode if mode in modes else "TP_ON"
    size = size if size in RR_SIZES else "all"
    clause, params = account_clause(account)
    trs = _labo_col_rows(source, "id, symbol, entry, stop, take_profit, result_r, management, size_atr, excursion",
                         clause, params)
    recs = []
    for t in trs:
        if not (t["entry"] and t["stop"] and t["take_profit"]) or t["entry"] == t["stop"]:
            continue
        if (t["take_profit"] - t["entry"]) * (t["entry"] - t["stop"]) <= 0:
            continue                                   # TP du mauvais côté (faute de frappe)
        mm = _mm_json(t["management"])
        if any((v or {}).get("why", "").startswith("Prix d'entrée absent") for v in mm.values() if isinstance(v, dict)):
            continue
        rr = abs(t["take_profit"] - t["entry"]) / abs(t["entry"] - t["stop"])
        try:
            race = (json.loads(t["excursion"] or "{}") or {}).get("race")
        except Exception:
            race = None
        recs.append({"t": t, "rr": rr, "mm": mm, "race": race if isinstance(race, dict) else None,
                     "atr": t["size_atr"] if (t["size_atr"] or 0) > 0 else None,
                     "pips": abs(t["entry"] - t["stop"]) / _pip_size(t["symbol"])})

    # tailles : tiers (petit / moyen / gros) sur la source ; ATR si ≥ 80 % mesurés, sinon pips
    unit = "atr" if recs and sum(1 for r in recs if r["atr"]) >= 0.8 * len(recs) else "pips"
    vals = sorted(r[unit] for r in recs if r[unit] is not None)
    cuts = None
    if len(vals) >= 6:
        cuts = (vals[len(vals) // 3], vals[2 * len(vals) // 3])
    for r in recs:
        v = r[unit]
        r["size"] = None if v is None or not cuts else "petit" if v < cuts[0] else "moyen" if v < cuts[1] else "gros"
    fmtv = lambda x: (f"{x:.2f}" if unit == "atr" else f"{x:.0f}").replace(".", ",")
    unit_lbl = " ATR" if unit == "atr" else " pips"
    sizes = []
    if cuts:
        sizes = [{"key": "petit", "label": f"Petit (< {fmtv(cuts[0])}{unit_lbl})"},
                 {"key": "moyen", "label": f"Moyen ({fmtv(cuts[0])} – {fmtv(cuts[1])}{unit_lbl})"},
                 {"key": "gros", "label": f"Gros (≥ {fmtv(cuts[1])}{unit_lbl})"}]

    # paliers 20…100 % du TP / du stop, par taille (avant le filtre de taille : toutes les lignes)
    def lv(lst, label, key):
        rs = [r["race"] for r in lst if r["race"]]
        if not rs:
            return None
        n = len(rs)
        return {"key": key, "label": label, "n": n,
                "tp": [round(100 * sum(1 for x in rs if x.get("tp", 0) * 100 >= p - 0.01) / n) for p in RACE_LEVELS],
                "sl": [round(100 * sum(1 for x in rs if x.get("sl", 0) * 100 >= p - 0.01) / n) for p in RACE_LEVELS]}
    levels = [x for x in [lv(recs, "Toutes tailles", "all")] +
              [lv([r for r in recs if r["size"] == s["key"]], s["label"], s["key"]) for s in sizes] if x]
    race_missing = sum(1 for r in recs if not r["race"])

    if size != "all":
        recs = [r for r in recs if r["size"] == size]
    per = {k: [] for k in order}
    pts = []
    for rec in recs:
        t, rr, mm = rec["t"], rec["rr"], rec["mm"]
        for k in set(order) | {mode}:
            v = mm.get(k) or (mm.get("PERR_ON") if k == "TP_ON" else None)
            if not v:
                continue
            try:
                r = float(v.get("r"))
            except (TypeError, ValueError):
                continue
            out = _rr_out_class(v, r, _MM_TARGET_R.get(k.replace("_ON", ""), rr))
            if out is None:
                continue
            if k in per:
                per[k].append((rr, r, out))
            if k == mode:
                pts.append((rr, r, out))
        if mode == "TP_ON" and not (mm.get("TP_ON") or mm.get("PERR_ON")) and t["result_r"] is not None:
            r = float(t["result_r"])
            pts.append((rr, r, _rr_out_class({}, r, rr)))

    def tlabel(k):
        return MM_LABEL.get(k, k) + (" (cible = TP)" if k.replace("_ON", "") == "PERR" else "")
    targets = [dict(_rr_out_summ(per[k], tlabel(k)), key=k) for k in order if per[k]]
    fmt = lambda x: f"{x:g}".replace(".", ",")
    buckets = [b for b in (_rr_out_summ([p for p in pts if a <= p[0] < z], f"{fmt(a)} – {fmt(z)}" if z < 10 ** 6 else f"{fmt(a)} et +")
                           for a, z in RR_BUCKETS) if b]
    return {"mode": mode, "modes": [{"key": k, "label": v} for k, v in modes.items()],
            "size": size, "sizes": sizes, "unit": unit, "levels": levels, "level_pcts": list(RACE_LEVELS),
            "race_missing": race_missing,
            "n": len(pts), "targets": targets, "buckets": buckets, "all": _rr_out_summ(pts, "Tous")}


DAY_RANGE_BUCKETS = [(0, .2), (.2, .3), (.3, .4), (.4, .5), (.5, .6), (.6, .7), (.7, .8), (.8, 1), (1, 1.5), (1.5, 10 ** 6)]


DAY_RANGE_CUTS = [.3, .4, .5, .6, .7, .8, 1, 1.2, 1.5]


@app.get("/api/labo/day-range")
def labo_day_range(account: Optional[str] = None, source: str = "real", mode: str = "TP_ON"):
    """Labo › Amplitude du jour : résultat selon le % de mouvement déjà fait par la paire dans la journée au
    moment de l'entrée (`day_range_pct` = (plus haut − plus bas depuis minuit) ÷ ouverture). Par tranche +
    seuil « au-delà de X % » (R moyen au-dessus / en dessous) + seuil conseillé = 1er X à partir duquel le
    R moyen des trades au-dessus devient ≤ 0 (10 trades mini). Lecture seule."""
    order = _mm_order()
    modes = {**RR_OUT_MODES, **{k: MM_LABEL.get(k, k) for k in order}}
    mode = mode if mode in modes else "TP_ON"
    clause, params = account_clause(account)
    trs = _labo_col_rows(source, "id, result_r, management, day_range_pct", clause, params)
    pts, missing = [], 0
    for t in trs:
        amp = t["day_range_pct"]
        if amp is None or amp < 0:
            missing += 1
            continue
        mm = _mm_json(t["management"])
        v = mm.get(mode) or (mm.get("PERR_ON") if mode == "TP_ON" else None)
        try:
            r = float(v["r"]) if v and v.get("r") is not None else float(t["result_r"])
        except (TypeError, ValueError, KeyError):
            continue
        pts.append((amp, r))

    def summ(lst, label):
        if not lst:
            return None
        rs = [r for _, r in lst]
        n = len(rs)
        return {"label": label, "n": n, "win": round(100 * sum(1 for r in rs if r > 0) / n),
                "avg": round(sum(rs) / n, 2), "total": round(sum(rs), 1)}
    f = lambda x: f"{x:g}".replace(".", ",")
    buckets = [b for b in (summ([p for p in pts if a <= p[0] < z], f"{f(a)} – {f(z)} %" if z < 10 ** 6 else f"≥ {f(a)} %")
                           for a, z in DAY_RANGE_BUCKETS) if b]
    cuts = []
    for x in DAY_RANGE_CUTS:
        lo = summ([p for p in pts if p[0] < x], "")
        hi = summ([p for p in pts if p[0] >= x], "")
        if hi:
            cuts.append({"x": x, "below": lo, "above": hi})
    advice = next((c["x"] for c in cuts if c["above"]["n"] >= 10 and c["above"]["avg"] <= 0), None)
    return {"mode": mode, "modes": [{"key": k, "label": v} for k, v in modes.items()],
            "n": len(pts), "missing": missing, "buckets": buckets, "cuts": cuts, "advice": advice,
            "all": summ(pts, "Tous")}


@app.get("/api/stats/mm")
def stats_mm(account: Optional[str] = None, source: str = "real"):
    """Compare chaque mode de management sur les trades clôturés : total R, win rate, moyenne, nb.
    Sert le comparateur MM du Labo (seul appelant) → sources real | backtest | plan | total."""
    clause, params = account_clause(account)
    trades = _labo_trade_set(source, clause, params)
    reqmap = _pe_roll_reqmap()
    agg = {}  # key -> [total, n, wins]
    for t in trades:
        try:
            mm = _mm_json(t["management"])
        except Exception:
            continue
        mm = _rollover_aware_mm(mm, t["symbol"], t["direction"], t["entry"], t["stop"], reqmap)
        for k, v in (mm or {}).items():
            r = (v or {}).get("r")
            if r in (None, ""):
                continue
            try:
                r = float(r)
            except (TypeError, ValueError):
                continue
            a = agg.setdefault(k, [0.0, 0, 0])
            a[0] += r
            a[1] += 1
            if r > 0:
                a[2] += 1
    out = []
    for k in _mm_order():
        if k not in agg:
            continue
        total, n, wins = agg[k]
        out.append({"key": k, "label": MM_LABEL.get(k, k), "total": round(total, 1),
                    "n": n, "winrate": round(100 * wins / n) if n else 0,
                    "avg": round(total / n, 2) if n else 0})
    return out


@app.get("/api/labo/optimisations")
def labo_optimisations(account: Optional[str] = None, source: str = "real"):
    """Case « Optimisations » (mise en valeur) du Labo : à partir des combinaisons DISPONIBLES (pour
    l'instant les 8 modes de management ; s'enrichira quand les autres onglets seront rebranchés),
    ressort des profils — plus gros résultat, plus sûr (drawdown mini), meilleur compromis (R moyen),
    meilleur JOUR, meilleur OVERNIGHT. Rollover-aware comme le comparateur. Lecture seule."""
    stats = _mm_mode_stats(account, source)
    if not stats:
        return {"source": source, "n_combos": 0, "profiles": []}
    return _optimisations_from_stats(source, stats)


def _mm_mode_stats(account=None, source="real"):
    """Stats par mode de management (n, total, avg, winrate, dd), rollover-aware, sur le set du Labo.
    Utilisé par la case Optimisations du Labo."""
    clause, params = account_clause(account)
    trades = _labo_trade_set(source, clause, params)
    reqmap = _pe_roll_reqmap()
    seqs = {}
    for t in trades:
        try:
            mm = _mm_json(t["management"])
        except Exception:
            continue
        mm = _rollover_aware_mm(mm, t["symbol"], t["direction"], t["entry"], t["stop"], reqmap)
        for m in _mm_order():
            v = (mm.get(m) or {}).get("r")
            if v in (None, ""):
                continue
            try:
                seqs.setdefault(m, []).append(float(v))
            except (TypeError, ValueError):
                pass
    stats = {}
    for m, seq in seqs.items():
        n = len(seq)
        if not n:
            continue
        wins = sum(1 for r in seq if r > 0)
        stats[m] = {"key": m, "label": MM_LABEL.get(m, m), "n": n,
                    "total": round(sum(seq), 1), "avg": round(sum(seq) / n, 2),
                    "winrate": round(100 * wins / n), "dd": round(labo_engine.max_drawdown(seq), 1),
                    "overnight": m.endswith("_ON")}
    return stats


def _optimisations_from_stats(source, stats):
    lst = list(stats.values())
    day = [s for s in lst if not s["overnight"]]
    ovn = [s for s in lst if s["overnight"]]
    profiles = []

    def add(title, sub, pool, keyfn, accent):
        s = max(pool, key=keyfn) if pool else None
        if s:
            profiles.append({"title": title, "sub": sub, "accent": accent, **s})
    add("Plus gros résultat", "R total maximal", lst, lambda s: s["total"], "profit")
    add("Plus sûr", "drawdown le plus faible", lst, lambda s: -abs(s["dd"]), "info")
    add("Meilleur compromis", "meilleur R moyen", lst, lambda s: s["avg"], "accent")
    add("Meilleur en journée", "clôturé 22h", day, lambda s: s["total"], "muted")
    add("Meilleur en overnight", "tenu la nuit (rollover-aware)", ovn, lambda s: s["total"], "muted")
    return {"source": source, "n_combos": len(lst), "profiles": profiles,
            "note": "Sur les 8 modes de management pour l'instant — s'enrichira quand les autres onglets seront rebranchés."}


# ----------------- recalcul complet d'UN trade (à l'enregistrement) -----------------
# Pourquoi : sans ça, un trade fraîchement saisi n'a AUCUN contexte calculé → il est silencieusement
# absent de tous les agrégats du Labo jusqu'au prochain « Tout recalculer » global. C'est arrivé en
# vrai (#31 AUDCHF et #32 EURAUD, 2 perdants, faisaient afficher +6,7R au lieu de +4,7R).
# Ici on ne recalcule QUE ce trade : ~11 passes sur 1 trade, quasi instantané.
def _trade_passes():
    """(nom, calcul, sauvegarde) de chaque analyse. Ordre = celui des onglets du Labo."""
    return [
        ("entries", _entry_comparator_for_trade, _save_entry_bt),
        ("execution", _execution_for_trade, _save_exec_bt),
        ("be", _be_optimizer_for_trade, _save_be_bt),
        ("trailing", _trailing_for_trade, _save_trail_bt),
        ("partials", _partial_for_trade, _save_partial_bt),
        ("roundtp", _roundtp_for_trade, _save_roundtp_bt),
        ("stopopt", _stopopt_for_trade, _save_stopopt_bt),
        ("playbook", _playbook_for_trade, _save_playbook_bt),
        ("combo", _combo_be_for_trade, _save_combo_be),
        ("renfort", _renfort_for_trade, _save_renfort_bt),
        ("liquidity", _liquidity_for_trade, _save_liq_ctx),
        ("liquidity2", _liq2_for_trade, _save_liq2_ctx),
        ("bos", _bos_for_trade, _save_bos_ctx),
        ("amplitude", _amplitude_for_trade, _save_amp_ctx),
        ("sessions", _session_ctx_for_trade, _save_sess_ctx),
        ("news", _news_ctx_for_trade, _save_news_ctx),
        ("excursion", _excursion_for_trade, _save_excursion),
    ]


# ----------------- checklist du jour -----------------
# ----------------- import MT5 -----------------
# Sessions en heure de PARIS (minutes depuis minuit). Bornes calées sur la réalité des marchés :
# Francfort ouvre à 8h, Londres à 9h, l'overlap Londres/NY va de 14h30 à 17h30, NY ferme à 22h.
# ⚠️ Miroir exact de `sessionFromHour` (core.js) — les deux doivent bouger ensemble.
# Partition de la journée (heure Paris) : toutes les sessions + leurs CROISEMENTS (spec).
SESSIONS = [
    ("Sydney", 0, 60),
    ("Tokyo (Asie)", 60, 8 * 60),
    ("Tokyo / Londres", 8 * 60, 9 * 60),
    ("Londres", 9 * 60, 14 * 60 + 30),
    ("Londres / NY", 14 * 60 + 30, 17 * 60 + 30),
    ("New York", 17 * 60 + 30, 22 * 60),
    ("Sydney", 22 * 60, 24 * 60),
]


# Killzones ICT converties en heure de Paris (NY + 6h).
KILLZONES = [
    ("Asian range", 2 * 60, 6 * 60),
    ("London KZ", 8 * 60, 11 * 60),
    ("NY KZ", 13 * 60, 16 * 60),
    ("London Close", 16 * 60, 18 * 60),
]


SESSION_OPENS = [("Londres", 9 * 60), ("New York", 14 * 60 + 30)]   # ouvertures qui font bouger


def _mins_of_day(hhmm):
    """'HH:MM' → minutes depuis minuit (None si illisible)."""
    try:
        h, m = (hhmm or "").split(":")[:2]
        return int(h) * 60 + int(m)
    except (ValueError, AttributeError):
        return None


def _band(mins, bands):
    for label, a, b in bands:
        if mins is not None and a <= mins < b:
            return label
    return None


def _mm_json(raw):
    """MM stocké → dict {mode: dict} sûr (un MM « null », une liste ou un mode non-dict ne fait plus
    planter les stats)."""
    try:
        mm = json.loads(raw or "{}")
    except Exception:
        return {}
    if not isinstance(mm, dict):
        return {}
    return {k: v for k, v in mm.items() if isinstance(v, dict)}


def _dur_to_min(s):
    """Convertit une durée MM ('3h 30', '2j 6h', '45min', '12h') en minutes."""
    s = str(s or "").strip().lower()
    if not s:
        return None
    import re
    total = 0
    md = re.search(r"(\d+)\s*j", s)
    if md:
        total += int(md.group(1)) * 1440
    mh = re.search(r"(\d+)\s*h", s)
    if mh:
        total += int(mh.group(1)) * 60
    mm = re.search(r"(\d+)\s*min", s)
    if mm:
        total += int(mm.group(1))
    else:
        mb = re.search(r"h\s+(\d+)", s)  # minutes nues après 'Xh ' (ex '3h 30')
        if mb:
            total += int(mb.group(1))
    return total or None


def _strong_news_paris(symbol, opened_iso, end_dt):
    """News fortes (FF Rouge/Orange OU Investing 3★) touchant la paire ou l'USD,
    entre l'entrée et end_dt, converties en heure de Paris et triées."""
    curs = relevant_currencies(symbol)
    try:
        opened = datetime.fromisoformat(opened_iso)
    except (ValueError, TypeError):
        return []
    # fenêtre large en UTC (marge de +/- fuseau) ; le filtrage fin se fait ensuite en Paris
    lo = (opened - timedelta(hours=3)).isoformat()
    hi = (end_dt + timedelta(hours=3)).isoformat()
    placeholders = ",".join("?" * len(curs))
    q = (f"SELECT dt_utc, currency, ff_impact, inv_stars, source FROM economic_events "
         f"WHERE currency IN ({placeholders}) AND dt_utc BETWEEN ? AND ? "
         f"AND (ff_impact IN ('high','med') OR inv_stars>=3)")
    out = []
    for r in rows(q, tuple(curs) + (lo, hi)):
        p = _news_paris(r["dt_utc"], r["source"])
        if p is not None and p > opened:
            out.append(p)
    out.sort()
    return out


def _mm_for_trade(t):
    """Calcule les 8 modes du MM depuis les bougies M1 + news éco (lecture seule).
    Renvoie {management, diag, n_candles} ou {error}. Utilisé par l'endpoint ET l'auto-import."""
    if not t["entry"] or not t["stop"]:
        return {"error": "Entrée et stop requis pour calculer le MM."}
    ctx = _m1_for_trade(t)                    # MT5 d'abord, puis fallback bougies historiques
    if ctx.get("error"):
        return ctx
    # Coupe news PROSPECTIVE (news_danger.db) = règle permanente du moteur (validée par Tim 2026-07-20).
    # On ne coupe QUE les news au profil historiquement dangereux, au lieu de couper sur la couleur.
    # Si la matrice danger n'existe pas → None → on retombe sur la liste couleur d'origine (ctx["news"]).
    pnews = _prospective_news_paris(t["symbol"], t["opened_at"])
    news = pnews if pnews is not None else ctx["news"]
    # Backtest = 100% THÉORIQUE : aucune « sortie réelle » ne doit exister → PERR_ON est SIMULÉ comme
    # les 7 autres modes (même règle : cible/stop, sinon clôture 21h jour ou news/nuit/vendredi pour
    # l'ON). On neutralise donc l'exit stocké (certains vieux backtests en ont un, hérité du journal).
    is_bt = (t["kind"] == "backtest")
    x_iso = None if is_bt else t["closed_at"]
    x_price = None if is_bt else t["exit"]
    x_ts = None if is_bt else ctx["exit_ts"]
    res = mm_compute.compute_mm(
        t["entry"], t["stop"], t["direction"], t["opened_at"],
        x_iso, x_price, ctx["candles"], news, ctx["entry_ts"], x_ts,
        take_profit=t["take_profit"] if "take_profit" in t.keys() else None,
        is_backtest=is_bt)
    _name_cut_news(res.get("management"), t["symbol"], t["opened_at"])
    res["n_candles"] = len(ctx["candles"])
    res["source"] = ctx.get("source", "mt5")
    res["news_rule"] = "danger" if pnews is not None else "color"
    # NB : on stocke les 8 modes BRUTS (vérité bougies). Le « rollover-aware » (tenir la nuit selon le
    # coussin 22h) est une lentille d'ANALYSE appliquée à la LECTURE (stats_mm, stats backtest,
    # affichage fiche via rolloverAwareClient) — jamais écrit en base, sinon double-transformation.
    return res


def _name_cut_news(mgmt, symbol, opened_iso):
    """Ajoute le NOM de l'annonce à la raison « coupé avant une annonce éco » de chaque mode (même
    sources que la coupe : calendrier nettoyé, puis calendrier classique)."""
    ats = {v.get("why_at") for v in (mgmt or {}).values() if isinstance(v, dict) and v.get("why_at")}
    if not ats:
        return
    names = {}
    for fn in (_news_window_clean, _news_window):
        try:
            for n in fn(symbol, opened_iso, days=NEWS_WINDOW_DAYS)["list"]:
                k = (n.get("dt") or "")[:16]
                if k in ats and k not in names:
                    names[k] = f'{n["currency"]} {n["title"]}'
        except Exception:
            pass
    for v in mgmt.values():
        if isinstance(v, dict) and v.get("why_at"):
            nm = names.get(v["why_at"][:16])
            v["why"] += " : " + (nm if nm else "News inconnue (voir l'onglet News)")


# ----------------- Labo : MAE / MFE (moteur d'excursion, lecture des bougies M1) -----------------
def _excursion_for_trade(t):
    """MAE/MFE en 2 variantes, bornées comme le Management (spec) : JOUR (clôturé 22h / mer 21h) et
    OVERNIGHT (tenu la nuit jusqu'à news/nuit/vendredi) — PAS la MFE/MAE théorique infinie. Lecture
    seule. Renvoie {"day":{...}, "on":{...}, source, n_candles} ou {error}."""
    if not t["entry"] or not t["stop"]:
        return {"error": "Entrée et stop requis."}
    ctx = _m1_for_trade(t, with_news=False)      # MT5 d'abord, puis fallback bougies historiques
    if ctx.get("error"):
        return ctx
    candles, entry_ts = ctx["candles"], ctx["entry_ts"]
    try:
        opened = datetime.fromisoformat(t["opened_at"])
    except (ValueError, TypeError):
        return {"error": "Date d'entrée illisible."}
    pnews = _prospective_news_paris(t["symbol"], t["opened_at"])
    news = pnews if pnews is not None else (ctx.get("news") or [])
    last_ts = candles[-1]["t"] if candles else entry_ts
    day_end_s, on_end_s = mm_compute._cut_windows(opened, entry_ts, news, last_ts)
    out = {"source": ctx.get("source", "mt5"), "n_candles": len(candles)}
    for key, end in (("day", day_end_s), ("on", on_end_s)):
        out[key] = labo_engine.compute_excursion(
            t["entry"], t["stop"], t["direction"], t["exit"], candles, entry_ts, end)
    # course TP / SL (paliers 20…100 % du Labo « TP / SL selon le RR ») sur la fenêtre overnight
    tp = t["take_profit"] if "take_profit" in t.keys() else None
    out["race"] = labo_engine.compute_race(t["entry"], t["stop"], tp, t["direction"], candles, entry_ts,
                                           on_end_s) if tp else None
    return out


def _save_excursion(tid, data):
    if not data or data.get("error"):
        return False
    conn = db.get_conn()
    try:
        conn.execute("UPDATE trades SET excursion=? WHERE id=?", (json.dumps(data), tid))
        conn.commit()
    finally:
        conn.close()
    return True


@app.post("/api/labo/excursion/recompute")
def labo_excursion_recompute(account: Optional[str] = None, source: str = "real"):
    """Recalcule + STOCKE le MAE/MFE de tous les trades clôturés (bouton « Tout recalculer »)."""
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT * FROM trades WHERE kind=? AND status='closed' AND entry IS NOT NULL "
                  "AND stop IS NOT NULL" + clause, [k] + params)
    done = fail = 0
    last_error = None
    for t in trades:
        r = _excursion_for_trade(t)
        if _save_excursion(t["id"], r):
            done += 1
        else:
            fail += 1
            last_error = (r or {}).get("error")
    return {"computed": done, "failed": fail, "total": len(trades), "last_error": last_error}


def _median(vals):
    vals = sorted(v for v in vals if v is not None)
    if not vals:
        return None
    m = len(vals) // 2
    return round(vals[m] if len(vals) % 2 else (vals[m - 1] + vals[m]) / 2, 2)


@app.get("/api/labo/excursion")
def labo_excursion(account: Optional[str] = None, source: str = "real", variant: str = "on"):
    """Agrégats MAE/MFE STOCKÉS, en 2 variantes bornées comme le Management : `variant` = day (clôturé
    22h) ou on (overnight). + DISTRIBUTIONS : combien de trades atteignent ≥1R/2R/3R de MFE (placement
    du TP) et à quel point le MAE frôle le stop avant que ça reparte (resserrer le stop ?). Lecture seule."""
    variant = "day" if variant == "day" else "on"
    clause, params = account_clause(account)
    trades = _labo_col_rows(source, "id,symbol,result_r,excursion", clause, params)
    items = []
    for t in trades:
        try:
            ex = json.loads(t["excursion"] or "{}")
        except Exception:
            ex = {}
        sub = ex.get(variant) if isinstance(ex.get(variant), dict) else ex   # compat ancien format
        if sub and not sub.get("error") and sub.get("mfe_r") is not None:
            items.append({"id": t["id"], "symbol": t["symbol"], "result_r": t["result_r"],
                          "mae_r": sub.get("mae_r"), "mfe_r": sub.get("mfe_r"),
                          "capte": sub.get("capte"), "work_delay_min": sub.get("work_delay_min"),
                          "reexcursion_r": sub.get("reexcursion_r")})

    def avg(key, sub):
        vals = [i[key] for i in sub if i.get(key) is not None]
        return round(sum(vals) / len(vals), 2) if vals else None

    n = len(items)
    # DISTRIBUTION MFE : part des trades qui atteignent au moins ce R favorable (placement du TP)
    mfe_dist = [{"thr": thr, "label": f"≥ {thr}R".replace(".0R", "R"),
                 "n": sum(1 for i in items if (i["mfe_r"] or -9) >= thr),
                 "pct": round(100 * sum(1 for i in items if (i["mfe_r"] or -9) >= thr) / n) if n else 0}
                for thr in (0.5, 1.0, 1.5, 2.0, 2.5, 3.0)]
    # DISTRIBUTION MAE : à quel point ça frôle le stop (−1R) avant de repartir (gagnants uniquement)
    win = [i for i in items if (i["result_r"] or 0) > 0]
    mae_bands = [(0.0, -0.25, "0 à −0,25R"), (-0.25, -0.5, "−0,25 à −0,5R"),
                 (-0.5, -0.75, "−0,5 à −0,75R"), (-0.75, -1.01, "−0,75 à −1R")]
    mae_dist = []
    for hi, lo, lab in mae_bands:
        c = sum(1 for i in win if i["mae_r"] is not None and lo < i["mae_r"] <= hi)
        mae_dist.append({"label": lab, "n": c, "pct": round(100 * c / len(win)) if win else 0})

    winners = [i for i in items if (i["result_r"] or 0) > 0]
    losers = [i for i in items if (i["result_r"] or 0) <= 0]
    return {
        "n": n, "total_closed": len(trades), "variant": variant,
        "avg_mae": avg("mae_r", items), "avg_mfe": avg("mfe_r", items),
        "median_mae": _median([i["mae_r"] for i in items]),
        "avg_capte": avg("capte", items),
        "avg_delay": avg("work_delay_min", items),
        "avg_reexc": avg("reexcursion_r", items),
        "mae_winners": _median([i["mae_r"] for i in winners]),
        "mae_losers": _median([i["mae_r"] for i in losers]),
        "mfe_dist": mfe_dist, "mae_dist": mae_dist,
        "items": sorted(items, key=lambda i: (i["mfe_r"] or 0), reverse=True)[:50],
    }


# ----------------- Labo : comparateur d'entrées (englobante rejouée dans la zone) -----------------
ENTRY_TFS = [1, 3, 5, 8, 15, 20, 30]   # (legacy — encore utilisé par entry_realism ci-dessous)


ENG_TFS = [1, 10, 15]                   # englobante (mèche + corps) rejouée dans la zone


FVG_TFS = [1, 5, 10, 15]                # FVG rejouée dans la zone


ENTRY_SL_BUFFER_PIPS = 2               # SL B = 2 pips au-delà du creux du retracement


def _hist_m1(t, days_before=0):
    """Contexte bougies M1 depuis la table hist_candles (source alternative à MT5, échelle epoch
    UTC). Fallback pour les vieux backtests dont le broker n'a plus le M1. Renvoie le même format
    que _m1_for_trade, ou None si aucune bougie stockée pour ce symbole/période. Heures des trades
    interprétées en heure locale machine (comme le reste de l'app), bougies déjà en epoch UTC →
    échelle cohérente (epoch UTC réel des deux côtés)."""
    def _uts(iso):
        if not iso:
            return None
        try:
            # ⚠️ FUSEAU (corrigé 2026-08-03) : les bougies histdata sont horodatées en HEURE DE LONDRES
            # (Paris−1h, GMT/BST), encodées via timegm. opened_at/closed_at = heure Paris (mur).
            # → ancre bougie = timegm(Paris) − 3600. Avant, `.timestamp()` (Paris-DST→UTC) tombait
            # 1h TROP TÔT l'été (hiver OK par coïncidence). Calibré sur les spikes NFP (été +60/hiver 0).
            return calendar.timegm(datetime.fromisoformat(iso).timetuple()) - 3600
        except ValueError:
            return None

    entry_ts = _uts(t["opened_at"])
    if entry_ts is None:
        return None
    exit_ts = _uts(t["closed_at"])
    start = entry_ts - max(2, days_before) * 24 * 3600    # contexte avant l'entrée (2 jours mini)
    # Backtest = théorique : fenêtre large en AVANT pour que les modes overnight puissent réellement se
    # tenir jusqu'à leur vraie clôture (news/nuit/vendredi), pas être tronqués à sortie+6h. Réel :
    # sortie réelle +6h suffit (on ne simule pas au-delà de ce que le trade a vécu).
    if t["kind"] == "backtest":
        end = entry_ts + 8 * 24 * 3600
    else:
        end = (exit_ts or entry_ts) + 6 * 3600
    rows = _hist_rows(t["symbol"], start, end) or []
    if len(rows) < 5:
        return None
    candles = [{"t": r[0], "o": r[1], "h": r[2], "l": r[3], "c": r[4]} for r in rows]
    try:
        opened = datetime.fromisoformat(t["opened_at"]) if t["opened_at"] else datetime.now()
    except ValueError:
        opened = datetime.now()
    return {"candles": candles, "news": [], "opened": opened,
            "entry_ts": entry_ts, "exit_ts": exit_ts, "source": "histdata"}


def _m1_for_trade(t, with_news=True, days_before=0):
    """Contexte bougies M1 + news + ancres temps d'un trade (lecture seule). Partagé par les
    analyses Labo qui rejouent les bougies. Essaie MT5 d'abord ; si le broker n'a pas le M1
    (vieux backtest), bascule sur les bougies historiques importées (hist_candles).
    Renvoie {candles,news,opened,entry_ts,exit_ts} ou {error}.

    `days_before` = jours de contexte à charger AVANT l'entrée (défaut 0 = comportement d'origine :
    l'entrée à 2 min près, suffisant pour le MM/MAE-MFE). Les analyses de STRUCTURE en ont besoin :
    un swing H2/H4 se forme sur des semaines, une fenêtre courte fabriquerait de faux BOS."""
    m = _mt5_for_trade(t)
    candles = None
    if m:
        off = int(m["tz_offset_min"] or 0)
        try:
            opened = datetime.fromisoformat(t["opened_at"]) if t["opened_at"] else datetime.now()
        except ValueError:
            opened = datetime.now()
        now = datetime.now()

        def _ts(iso):
            if not iso:
                return None
            try:
                dloc = datetime.fromisoformat(iso)
            except ValueError:
                return None
            return int((dloc - timedelta(minutes=off)).timestamp() + off * 60)

        end = now
        if t["kind"] == "backtest":
            end = min(now, opened + timedelta(days=8))    # backtest = fenêtre large (overnight théorique)
        elif t["closed_at"]:
            try:
                end = min(now, datetime.fromisoformat(t["closed_at"]) + timedelta(hours=2))
            except ValueError:
                pass
        shift = timedelta(minutes=-off)
        try:
            candles = mt5_sync.fetch_candles(
                _mt5_cfg(m), t["symbol"], "M1",
                (opened - timedelta(minutes=2, days=days_before)) + shift, end + shift)
        except Exception:
            candles = None
        e_ts = _ts(t["opened_at"])
        # MT5 n'a qu'une partie de la période (historique trop court) -> bougies historiques
        if candles and e_ts is not None and candles[0]["t"] > e_ts + 120:
            candles = None
        if candles and len(candles) >= 5:
            news = _strong_news_paris(t["symbol"], t["opened_at"], end) if with_news else []
            return {"candles": candles, "news": news, "opened": opened,
                    "entry_ts": _ts(t["opened_at"]), "exit_ts": _ts(t["closed_at"])}
    # MT5 vide/insuffisant (broker sans historique M1) → bougies historiques importées
    h = _hist_m1(t, days_before=days_before)
    if h:
        return h
    if not m:
        return {"error": "Aucun compte MT5 relié à ce trade, ni bougie historique importée."}
    return {"error": "Aucune bougie M1 (ni MT5, ni historique importé) sur la période du trade."}


def _entry_comparator_for_trade(t):
    """Pour chaque UT : trouve la 1re englobante/FVG dans la zone [entrée→stop], puis simule l'entrée
    alternative (clôture du déclencheur) avec 2 SL (A = stop d'origine, B = 2 pips sous le creux),
    en réutilisant compute_mm. Stocke le R des 8 MODES (cibles recalculées depuis la nouvelle entrée)
    → un sélecteur de mode côté front. Lecture seule."""
    if not t["entry"] or not t["stop"]:
        return {"error": "Entrée/stop requis."}
    ctx = _m1_for_trade(t)
    if ctx.get("error"):
        return ctx
    # ⚠️ MÊME source de news que le management canonique (_mm_for_trade) : coupe DANGER prospective,
    # sinon les variantes atteignent des cibles que ton trading réel n'atteint pas (R gonflé).
    pnews = _prospective_news_paris(t["symbol"], t["opened_at"])
    candles, news, opened = ctx["candles"], (pnews if pnews is not None else ctx["news"]), ctx["opened"]
    entry_ts = ctx["entry_ts"]
    direction = t["direction"]
    sign = -1 if direction == "short" else 1
    buf = ENTRY_SL_BUFFER_PIPS * _pip_size(t["symbol"])

    def _mode_map(entry, stop, opened_iso, e_ts):
        # Dict management COMPLET (nested {mode:{r,dur}}) — nécessaire pour appliquer _rollover_aware_mm
        # à la LECTURE (par variante, avec son propre entry/stop). Cibles recalculées par compute_mm
        # depuis l'entrée/stop fournis. ⚠️ BACKTEST : take_profit + is_backtest pour que PERR/PERR_ON
        # visent la CIBLE (comme le mode journalé), sinon PERR_ON = pleine expo non plafonnée = R gonflé.
        _bt = t["kind"] == "backtest"
        res = mm_compute.compute_mm(entry, stop, direction, opened_iso, None, None,
                                    candles, news, e_ts, None,
                                    take_profit=(t["take_profit"] if _bt else None), is_backtest=_bt)
        return res.get("management") or {}

    baseline = _mode_map(t["entry"], t["stop"], t["opened_at"], entry_ts)
    risk = abs(t["entry"] - t["stop"])
    fvg_min = 0.15 * risk        # taille FVG mini « moyenne » (proxy volatilité ; sweep ATR à ajouter)
    variants = {}

    def _add(vk, name, tf, trig):
        # UNE SEULE entrée par déclencheur = la 1re trouvée dans la zone (comportement find_*_in_zone).
        if not trig:
            variants[vk] = None
            return
        trig_t = trig["t"]
        # ⚠️ Anti look-ahead : `trig_t` = OUVERTURE de la bougie déclencheur (aggregate_candles horodate
        # au début du bucket), `price` = sa CLÔTURE. On n'entre qu'à la clôture → l'évaluation démarre à
        # `trig_t + tf*60`, sinon on « voit » la formation (jusqu'à tf min de futur) et on gonfle le R.
        close_ts = trig_t + tf * 60
        alt_entry = trig["price"]
        opened_alt = (opened + timedelta(seconds=close_ts - entry_ts)).isoformat()
        sl_b = trig["ret_extreme"] - buf if sign > 0 else trig["ret_extreme"] + buf
        v = {"label": f"{name} M{tf}", "entry": round(alt_entry, 6), "depth": trig["depth"],
             "t": trig_t, "stop_a": round(t["stop"], 6), "stop_b": round(sl_b, 6),
             "slA": _mode_map(alt_entry, t["stop"], opened_alt, close_ts)}
        # SL B = sous le creux : ignoré si l'entrée est du mauvais côté du creux (risque nul/négatif).
        if (sign > 0 and alt_entry - sl_b > 0) or (sign < 0 and sl_b - alt_entry > 0):
            v["slB"] = _mode_map(alt_entry, sl_b, opened_alt, close_ts)
        else:
            v["slB"] = None
        variants[vk] = v

    for tf in ENG_TFS:            # englobante mèche + corps
        agg = labo_engine.aggregate_candles(candles, tf)
        _add(f"ENG_M{tf}", "Englob. mèche", tf,
             labo_engine.find_engulfing_in_zone(agg, t["entry"], t["stop"], direction, entry_ts=entry_ts))
        _add(f"ENGB_M{tf}", "Englob. corps", tf,
             labo_engine.find_engulfing_in_zone(agg, t["entry"], t["stop"], direction, wick=False, entry_ts=entry_ts))
    for tf in FVG_TFS:            # FVG dans la zone
        agg = labo_engine.aggregate_candles(candles, tf)
        _add(f"FVG_M{tf}", "FVG", tf,
             labo_engine.find_fvg_rejection_in_zone(agg, t["entry"], t["stop"], direction, fvg_min, entry_ts=entry_ts))
    return {"baseline": baseline, "variants": variants}


def _save_entry_bt(tid, data):
    if not data or data.get("error"):
        return False
    conn = db.get_conn()
    try:
        conn.execute("UPDATE trades SET entry_bt=? WHERE id=?", (json.dumps(data), tid))
        conn.commit()
    finally:
        conn.close()
    return True


def _pair_spread(symbol):
    """Spread retail typique en pips (estimation ; ajustable via ?mult=)."""
    s = (symbol or "").upper()
    majors = {"EURUSD", "GBPUSD", "AUDUSD", "NZDUSD", "USDCAD", "USDCHF", "USDJPY"}
    if s in majors:
        return 1.0
    if "JPY" in s:
        return 1.8
    return 2.2                                   # crosses (spreads plus larges)


@app.get("/api/labo/entry-realism")
def entry_realism(source: str = "real", mode: str = "3RR_ON", mult: float = 1.0):
    """Par TYPE d'entrée × SL (A = stop d'origine / B = sous le creux) : risque médian en pips, R total
    du mode `mode` BRUT vs NET du spread (coût ≈ spread/risque en R par trade), et un verdict de
    réalisme. Répond à « quelles entrées sont réalisables en réel malgré le spread ». Lecture seule."""
    k = labo_kind(source)
    trs = rows("SELECT * FROM trades WHERE kind=? AND status='closed' "
               "AND entry IS NOT NULL AND stop IS NOT NULL", (k,))
    agg = {}
    for t in trs:
        ctx = _m1_for_trade(t)
        if not ctx or ctx.get("error") or not ctx.get("candles"):
            continue
        candles, news, entry_ts = ctx["candles"], ctx["news"], ctx["entry_ts"]
        try:
            opened = datetime.fromisoformat(t["opened_at"])
        except (ValueError, TypeError):
            continue
        direction = t["direction"]
        sign = -1 if direction == "short" else 1
        pip = _pip_size(t["symbol"])
        buf = ENTRY_SL_BUFFER_PIPS * pip
        spread = _pair_spread(t["symbol"]) * mult
        risk0 = abs(t["entry"] - t["stop"])
        fvg_min = 0.15 * risk0

        def add(label, trig, tf):
            close_ts = trig["t"] + tf * 60
            real_dt = opened + timedelta(seconds=close_ts - entry_ts)
            alt = trig["price"]
            sl_b = trig["ret_extreme"] - buf if sign > 0 else trig["ret_extreme"] + buf
            for slk, slp in (("A", t["stop"]), ("B", sl_b)):
                risk = abs(alt - slp)
                if risk <= 0:
                    continue
                rp = risk / pip
                mm = mm_compute.compute_mm(alt, slp, direction, real_dt.isoformat(), None, None,
                                           candles, news, close_ts, None).get("management", {})
                r = (mm.get(mode) or {}).get("r")
                if r is None:
                    continue
                cost = spread / rp                          # coût du spread en R (approx round-trip)
                a = agg.setdefault((label, slk), {"risk": [], "raw": 0.0, "net": 0.0, "n": 0, "spr": spread})
                a["risk"].append(round(rp, 1)); a["raw"] += r; a["net"] += (r - cost); a["n"] += 1

        for tf in ENTRY_TFS:
            aggc = labo_engine.aggregate_candles(candles, tf)
            for name, trig in (("Englob. mèche", labo_engine.find_engulfing_in_zone(aggc, t["entry"], t["stop"], direction, entry_ts=entry_ts)),
                               ("Englob. corps", labo_engine.find_engulfing_in_zone(aggc, t["entry"], t["stop"], direction, wick=False, entry_ts=entry_ts)),
                               ("FVG", labo_engine.find_fvg_rejection_in_zone(aggc, t["entry"], t["stop"], direction, fvg_min, entry_ts=entry_ts))):
                if trig:
                    add(f"{name} M{tf}", trig, tf)
        # CONFLUENCE multi-UT : FVG haute UT contenant une englobante basse UT (entrée = englobante LTF)
        for htf, ltf in ((8, 3), (8, 5), (15, 5), (15, 8), (30, 5), (30, 8), (30, 15)):
            conf = labo_engine.find_confluence_fvg_eng(candles, t["entry"], t["stop"], direction, htf, ltf, fvg_min, entry_ts=entry_ts)
            if conf:
                add(f"Conf FVG{htf}+Eng{ltf}", conf, ltf)
    out = []
    for (label, slk), a in agg.items():
        rs = sorted(a["risk"])
        med = rs[len(rs) // 2]
        ratio = a["spr"] / med if med else 9.9
        verdict = "réalisable" if ratio <= 0.10 else "limite" if ratio <= 0.20 else "irréaliste (spread domine)"
        out.append({"entry": label, "sl": slk, "n": a["n"], "risk_med_pips": med,
                    "spread_pips": round(a["spr"], 1), "cost_r": round(a["spr"] / med, 2) if med else None,
                    "r_raw": round(a["raw"], 1), "r_net": round(a["net"], 1), "verdict": verdict})
    out.sort(key=lambda x: x["r_net"], reverse=True)
    return {"mode": mode, "variants": out}


@app.post("/api/labo/entries/recompute")
def labo_entries_recompute(account: Optional[str] = None, source: str = "real"):
    """Recalcule + STOCKE le comparateur d'entrées de tous les trades clôturés (écrit)."""
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT * FROM trades WHERE kind=? AND status='closed' AND entry IS NOT NULL "
                  "AND stop IS NOT NULL" + clause, [k] + params)
    done = fail = 0
    last_error = None
    for t in trades:
        try:
            r = _entry_comparator_for_trade(t)
        except Exception as e:
            r = {"error": str(e)}
        if _save_entry_bt(t["id"], r):
            done += 1
        else:
            fail += 1
            last_error = (r or {}).get("error")
    return {"computed": done, "failed": fail, "total": len(trades), "last_error": last_error}


ENTRY_MODES = ["1RR", "2RR", "3RR", "PERR", "1RR_ON", "2RR_ON", "3RR_ON", "PERR_ON"]


ENTRY_MODE_LABELS = {"1RR": "1RR", "2RR": "2RR", "3RR": "3RR", "PERR": "PE",
                     "1RR_ON": "1RR ON", "2RR_ON": "2RR ON", "3RR_ON": "3RR ON", "PERR_ON": "PE ON",
                     "PE_ROLL": "PE Rollover"}


@app.get("/api/labo/entries")
def labo_entries(account: Optional[str] = None, mode: str = "2RR_ON", source: str = "real"):
    """Agrégats du comparateur d'entrées (STOCKÉ) pour un MODE de management donné. Lecture seule.
    Sources 4-cases (real | backtest | plan | total) via _labo_trade_set. Par variante (déclencheur ×
    UT × SL) : R total, R moyen, WR, n, % de trades où le déclencheur s'est formé dans la zone, écart
    vs ton entrée réelle (mêmes trades), max DD. Baseline (ton entrée réelle, même mode) et variantes
    passent toutes par _rollover_aware_mm (chacune avec son entry/stop) → cohérent avec l'onglet MM.
    Population évaluable = trades avec un entry_bt calculé ET un R baseline pour le mode."""
    if mode not in _mm_order():
        mode = "2RR_ON"
    clause, params = account_clause(account)
    trades = _labo_trade_set(source, clause, params)     # ordonné par opened_at → DD chrono juste
    reqmap = _pe_roll_reqmap()
    acc = {}
    base_seq = []          # R RÉEL par trade (management[mode] rollover-aware) = « ton entrée réelle »
    n_eval = 0
    for t in trades:
        try:
            bt = json.loads(t["entry_bt"] or "{}")
        except Exception:
            bt = {}
        if not bt or bt.get("error") or not isinstance(bt.get("variants"), dict):
            continue
        try:
            mm = _mm_json(t["management"])
        except Exception:
            mm = {}
        mm = _rollover_aware_mm(mm, t["symbol"], t["direction"], t["entry"], t["stop"], reqmap)
        brv = (mm.get(mode) or {}).get("r")
        try:
            br = float(brv) if brv not in (None, "") else None
        except (TypeError, ValueError):
            br = None
        if br is None:                       # pas de R baseline pour ce mode → trade non évaluable
            continue
        n_eval += 1
        base_seq.append(br)
        for vk, v in bt["variants"].items():
            if not v:
                continue
            label = v.get("label", vk)
            e = v.get("entry")
            for slk, stopk, slname in (("slA", "stop_a", "A"), ("slB", "stop_b", "B")):
                modemap = v.get(slk)
                if not modemap:
                    continue
                mmv = _rollover_aware_mm(modemap, t["symbol"], t["direction"], e, v.get(stopk), reqmap)
                r = (mmv.get(mode) or {}).get("r")
                if r in (None, ""):
                    continue
                try:
                    r = float(r)
                except (TypeError, ValueError):
                    continue
                a = acc.setdefault((vk, slname), {"seq": [], "base": 0.0, "label": label})
                a["seq"].append(r)
                a["base"] += br                # vs TON résultat réel sur les mêmes trades
    all_r = round(sum(base_seq), 1)
    all_dd = labo_engine.max_drawdown(base_seq)
    base_wins = sum(1 for r in base_seq if r > 0)
    baseline = {                       # ligne épinglée en tête = ton entrée réelle, même mode
        "label": "Mon entrée réelle", "r": all_r, "n": n_eval,
        "wr": round(100 * base_wins / n_eval) if n_eval else 0,
        "avg": round(all_r / n_eval, 2) if n_eval else 0,
        "dd": all_dd, "pct": 100, "skipped": 0,
    }
    variants = []
    for (vk, sl), a in acc.items():
        seq = a["seq"]
        n = len(seq)
        rt = sum(seq)
        wins = sum(1 for r in seq if r > 0)
        variants.append({
            "label": a["label"], "sl": sl, "r": round(rt, 1), "n": n,
            "wr": round(100 * wins / n) if n else 0,
            "avg": round(rt / n, 2) if n else 0,
            "vs_base": round(rt - a["base"], 1),
            "skipped": n_eval - n, "pct": round(100 * n / n_eval) if n_eval else 0,
            "dd": labo_engine.max_drawdown(seq),
        })
    variants.sort(key=lambda x: x["r"], reverse=True)
    return {"mode": mode, "modes": [{"key": m, "label": MM_LABEL[m]} for m in _mm_order()],
            "baseline_r": all_r, "baseline_n": n_eval, "baseline_dd": all_dd, "baseline": baseline,
            "variants": variants, "total_closed": len(trades)}


# ----------------- Labo : exécution limite vs stop -----------------
EXEC_TFS = [1, 5, 10, 15, 30, 60, 120]    # UT de clôture de confirmation dans la zone (spec : M1→H2)


ENG_EXEC_TFS = [1, 5, 10, 15]             # UT de l'englobante de confirmation (spec)


EXEC_EDGE_TOL_FRAC = 0.10                 # tolérance de bord de zone = 10 % de la largeur [entrée↔stop]


def _execution_for_trade(t):
    """Rejoue l'entrée LIMITE (mèche au niveau d'entrée) vs STOP/confirmation (1re clôture dans la
    zone) par TF, avec le R des 8 modes (compute_mm depuis la nouvelle entrée) + temps dans la zone
    et temps d'attente avant confirmation. Lecture seule."""
    if not t["entry"] or not t["stop"]:
        return {"error": "Entrée/stop requis."}
    ctx = _m1_for_trade(t)
    if ctx.get("error"):
        return ctx
    candles, news, opened = ctx["candles"], ctx["news"], ctx["opened"]
    entry_ts = ctx["entry_ts"]
    direction = t["direction"]
    entry, stop = t["entry"], t["stop"]
    risk = abs(entry - stop) or 1e-9
    edge_tol = EXEC_EDGE_TOL_FRAC * risk

    def _mode_map(px, o_iso, e_ts):
        # ⚠️ BACKTEST : take_profit + is_backtest → PERR/PERR_ON plafonnés à la CIBLE (sinon R/DD gonflés).
        _bt = t["kind"] == "backtest"
        res = mm_compute.compute_mm(px, stop, direction, o_iso, None, None, candles, news, e_ts, None,
                                    take_profit=(t["take_profit"] if _bt else None), is_backtest=_bt)
        mm = res.get("management") or {}
        return {k: (v or {}).get("r") for k, v in mm.items()}

    def _opened_at(ts):
        return (opened + timedelta(seconds=ts - entry_ts)).isoformat() if ts is not None else t["opened_at"]

    out = {}
    lf = labo_engine.zone_limit_fill(candles, entry, stop, direction, entry_ts)   # remplissage limite (mèche)
    lim_modes = _mode_map(entry, _opened_at(lf), lf) if lf is not None else None
    out["limit"] = {"fill_t": lf, "modes": lim_modes} if lf is not None else None
    stops = {}
    for tf in EXEC_TFS:                                                    # stop/confirmation par TF
        agg = labo_engine.aggregate_candles(candles, tf)
        cf = labo_engine.zone_confirmation_fill(agg, entry, stop, direction, entry_ts)
        # ⚠️ MÉTHODE DE TIM : le PRIX D'ENTRÉE NE CHANGE PAS. La confirmation (1re clôture du TF dans la
        # zone AVANT le stop) décide seulement SI on prend le trade (évite les « direct au stop »).
        # Donc R = R de la LIMITE (même entrée) ; on n'entre PAS à la clôture (ça gonflerait le R via un
        # stop plus serré). Non confirmé → trade sauté (None).
        if not cf or lf is None:
            stops[f"M{tf}"] = None
            continue
        wait = round((cf["t"] + tf * 60 - lf) / 60)
        stops[f"M{tf}"] = {"t": cf["t"], "price": entry, "wait_min": wait, "modes": lim_modes}
    out["stops"] = stops
    # Mode 3 : confirmation par ENGLOBANTE sous le point d'entrée (M1/M5/M10/M15) → ordre LIMITE au point
    # de base ; SOUS-CAS : si l'englobante CLÔTURE au-delà du point d'entrée (le prix a déjà repassé
    # l'entrée pendant l'englobante) → entrée à la CLÔTURE de l'englobante.
    sign = -1 if direction == "short" else 1
    engs = {}
    for tf in ENG_EXEC_TFS:
        agg = labo_engine.aggregate_candles(candles, tf)
        eng = labo_engine.find_engulfing_in_zone(agg, entry, stop, direction, entry_ts=entry_ts)
        if not eng or lf is None:
            engs[f"M{tf}"] = None
            continue
        close_ts = eng["t"] + tf * 60
        beyond = (eng["price"] > entry) if sign > 0 else (eng["price"] < entry)
        px = eng["price"] if beyond else entry
        engs[f"M{tf}"] = {"t": eng["t"], "price": round(px, 6), "at_close": bool(beyond),
                          "wait_min": round((close_ts - lf) / 60),
                          "modes": _mode_map(px, _opened_at(close_ts), close_ts)}
    out["engs"] = engs
    out["dwell"] = labo_engine.zone_dwell(candles, entry, stop, direction, edge_tol=edge_tol, entry_ts=entry_ts)
    return out


def _save_exec_bt(tid, data):
    if not data or data.get("error"):
        return False
    conn = db.get_conn()
    try:
        conn.execute("UPDATE trades SET exec_bt=? WHERE id=?", (json.dumps(data), tid))
        conn.commit()
    finally:
        conn.close()
    return True


@app.post("/api/labo/execution/recompute")
def labo_execution_recompute(account: Optional[str] = None, source: str = "real"):
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT * FROM trades WHERE kind=? AND status='closed' AND entry IS NOT NULL "
                  "AND stop IS NOT NULL" + clause, [k] + params)
    done = fail = 0
    last_error = None
    for t in trades:
        try:
            r = _execution_for_trade(t)
        except Exception as e:
            r = {"error": str(e)}
        if _save_exec_bt(t["id"], r):
            done += 1
        else:
            fail += 1
            last_error = (r or {}).get("error")
    return {"computed": done, "failed": fail, "total": len(trades), "last_error": last_error}


@app.get("/api/labo/execution")
def labo_execution(account: Optional[str] = None, mode: str = "2RR_ON", source: str = "real"):
    """Exécution : limite immédiate vs confirmation (clôture / englobante). R = TON management stocké
    (rollover-aware) ; la confirmation est un FILTRE (même entrée → même R), on compare la MOYENNE du
    sous-ensemble confirmé à tout prendre. « vs limite » = écart de R MOYEN. Lecture seule."""
    if mode not in _mm_order():
        mode = "2RR_ON"
    clause, params = account_clause(account)
    trades = _labo_col_rows(source, "id,opened_at,exec_bt,management,symbol,direction,entry,stop", clause, params)
    trades = sorted(trades, key=lambda t: (t["opened_at"] or ""))
    reqmap = _pe_roll_reqmap()
    lim_seq = []                          # R par trade = TON management stocké (rollover-aware) = base
    stop_acc = {f"M{tf}": {"seq": [], "wait": []} for tf in EXEC_TFS}
    eng_acc = {f"M{tf}": {"seq": [], "wait": [], "atclose": 0} for tf in ENG_EXEC_TFS}
    dwell_vals = []
    n_top = n_dwell = 0
    for t in trades:
        try:
            eb = json.loads(t["exec_bt"] or "{}")
            mm = _mm_json(t["management"])
        except Exception:
            continue
        if not eb or eb.get("error"):
            continue
        # ⚠️ COHÉRENCE : le R du trade = SON management stocké (rollover-aware), comme Management/Entrées.
        # La confirmation (clôture / englobante) NE CHANGE PAS le prix d'entrée (méthode de Tim) → même R
        # que la limite ; elle décide seulement SI on prend le trade → c'est un FILTRE. On compare donc
        # la MOYENNE R du sous-ensemble confirmé à la moyenne de tout prendre (limite).
        mm = _rollover_aware_mm(mm, t["symbol"], t["direction"], t["entry"], t["stop"], reqmap)
        rv = (mm.get(mode) or {}).get("r")
        try:
            lr = float(rv) if rv not in (None, "") else None
        except (TypeError, ValueError):
            lr = None
        if lr is None:
            continue
        lim_seq.append(lr)
        for tf in EXEC_TFS:
            s = (eb.get("stops") or {}).get(f"M{tf}")
            if not s:
                continue
            a = stop_acc[f"M{tf}"]
            a["seq"].append(lr)
            if s.get("wait_min") is not None:
                a["wait"].append(s["wait_min"])
        for tf in ENG_EXEC_TFS:
            e = (eb.get("engs") or {}).get(f"M{tf}")
            if not e:
                continue
            a = eng_acc[f"M{tf}"]
            a["seq"].append(lr)
            if e.get("wait_min") is not None:
                a["wait"].append(e["wait_min"])
            if e.get("at_close"):
                a["atclose"] += 1
        dw = eb.get("dwell")
        if dw and dw.get("dwell_min") is not None:
            dwell_vals.append(dw["dwell_min"])
            n_dwell += 1
            if dw.get("left_top"):
                n_top += 1
    lim_r = round(sum(lim_seq), 1)
    lim_n = len(lim_seq)
    lim_wins = sum(1 for r in lim_seq if r > 0)
    lim_avg = (lim_r / lim_n) if lim_n else 0
    limite = {"label": "Limite (entrée de base)", "r": lim_r, "n": lim_n,
              "wr": round(100 * lim_wins / lim_n) if lim_n else 0,
              "avg": round(lim_avg, 2), "dd": labo_engine.max_drawdown(lim_seq), "skipped": 0, "wait": None}

    def _rows(acc_map, tfs, prefix):
        out = []
        for tf in tfs:
            a = acc_map[f"M{tf}"]
            seq = a["seq"]
            n = len(seq)
            rt = sum(seq)
            wins = sum(1 for r in seq if r > 0)
            avg = (rt / n) if n else 0
            row = {"label": f"{prefix} M{tf}", "tf": tf, "r": round(rt, 1), "n": n,
                   "wr": round(100 * wins / n) if n else 0, "avg": round(avg, 2),
                   "dd": labo_engine.max_drawdown(seq), "skipped": lim_n - n,
                   "vs_limit": round(avg - lim_avg, 2),   # écart de R MOYEN vs tout prendre (valeur du filtre)
                   "wait": round(sum(a["wait"]) / len(a["wait"])) if a["wait"] else None}
            if "atclose" in a:
                row["atclose"] = a["atclose"]
            out.append(row)
        return out
    stop_rows = _rows(stop_acc, EXEC_TFS, "Confirmation clôture")
    eng_rows = _rows(eng_acc, ENG_EXEC_TFS, "Confirmation englobante")
    return {"mode": mode, "modes": [{"key": m, "label": MM_LABEL[m]} for m in _mm_order()],
            "limite": limite, "stops": stop_rows, "engs": eng_rows,
            "dwell_avg": round(sum(dwell_vals) / n_dwell) if n_dwell else None,
            "wickgo_pct": round(100 * n_top / n_dwell) if n_dwell else None,
            "n_dwell": n_dwell, "total_closed": len(trades)}


# ----------------- Labo : ASSEMBLEUR (combo de gestion) -----------------
def _combo_be_for_trade(t):
    """Précalcule le R de chaque mode AVEC un break-even à chaque seuil (matrice {mode:{seuil:r}}).
    Réutilise compute_mm (paramètre be_threshold_r) → cohérent avec le reste du moteur. Lecture seule."""
    if not t["entry"] or not t["stop"] or t["status"] != "closed":
        return {"error": "Trade clôturé avec entrée/stop requis."}
    ctx = _m1_for_trade(t)
    if ctx.get("error"):
        return ctx
    pnews = _prospective_news_paris(t["symbol"], t["opened_at"])
    news = pnews if pnews is not None else ctx["news"]
    is_bt = (t["kind"] == "backtest")
    risk = abs(t["entry"] - t["stop"]) or 1e-9
    be_r = BE_BUFFER_PIPS * _pip_size(t["symbol"]) / risk
    tp = t["take_profit"] if "take_profit" in t.keys() else None
    out = {}
    # None = SANS BE (base fraîche, recalculée par le moteur à jour) + chaque seuil de BE.
    for thr in [None] + BE_THRESHOLDS:
        res = mm_compute.compute_mm(
            t["entry"], t["stop"], t["direction"], t["opened_at"],
            None if is_bt else t["closed_at"], None if is_bt else t["exit"],
            ctx["candles"], news, ctx["entry_ts"], None if is_bt else ctx["exit_ts"],
            take_profit=tp, is_backtest=is_bt, be_threshold_r=thr, be_r=be_r)
        mg = res.get("management") or {}
        key = "none" if thr is None else str(thr)
        for m in ENTRY_MODES:
            out.setdefault(m, {})[key] = (mg.get(m) or {}).get("r")
    return {"be": out, "be_r": round(be_r, 3)}


def _save_combo_be(tid, data):
    if not data or data.get("error"):
        return False
    conn = db.get_conn()
    try:
        conn.execute("UPDATE trades SET combo_be=? WHERE id=?", (json.dumps(data), tid))
        conn.commit()
    finally:
        conn.close()
    return True


@app.post("/api/labo/combo-be/recompute")
def labo_combo_be_recompute(account: Optional[str] = None, source: str = "real"):
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT * FROM trades WHERE kind=? AND status='closed' AND entry IS NOT NULL "
                  "AND stop IS NOT NULL" + clause, [k] + params)
    done = fail = 0
    last_error = None
    for t in trades:
        try:
            r = _combo_be_for_trade(t)
        except Exception as e:
            r = {"error": str(e)}
        if _save_combo_be(t["id"], r):
            done += 1
        else:
            fail += 1
            last_error = (r or {}).get("error")
    return {"computed": done, "failed": fail, "total": len(trades), "last_error": last_error}


def _avg_streak(seq, positive=True):
    """Longueur moyenne des séries consécutives de gains (positive=True) ou de pertes."""
    runs, cur = [], 0
    for r in seq:
        if (r > 0) if positive else (r < 0):
            cur += 1
        elif cur:
            runs.append(cur); cur = 0
    if cur:
        runs.append(cur)
    return round(sum(runs) / len(runs), 1) if runs else 0.0


@app.get("/api/labo/combo")
def labo_combo(account: Optional[str] = None, source: str = "backtest",
               exit_type: str = "mode", exit_key: str = "1RR_ON",
               be: str = "", renfort: float = 0.0, session: str = "all", trend: str = "all"):
    """Assembleur : combine une sortie (mode/partial/playbook/trail/stop) + BE + renfort + filtres
    (session, qualité de tendance), renvoie le bilan agrégé. Lecture seule."""
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT * FROM trades WHERE kind=? AND status='closed'" + clause, [k] + params)
    trades = sorted(trades, key=lambda t: (t["opened_at"] or ""))
    PREMIUM = ("Londres / NY", "New York")
    seq, targets, durs = [], [], []
    for t in trades:
        if session == "premium" and t["session"] not in PREMIUM:
            continue
        if session == "premlon" and t["session"] not in (PREMIUM + ("Londres",)):
            continue
        if trend != "all" and (t["trend_quality"] or "") != trend:
            continue

        def J(col):
            try:
                return json.loads(t[col] or "{}")
            except Exception:
                return {}
        r = tgt = dur = None
        if exit_type == "mode":
            mg = J("management")
            cb = (J("combo_be").get("be") or {}).get(exit_key) or {}   # {none, 0.3, ..., 1.5} = frais
            r = cb.get(be if be else "none")
            if r is None:
                r = (mg.get(exit_key) or {}).get("r")          # fallback management stocké si combo_be absent
            if r is None:
                continue
            if renfort:
                rf = J("renfort_bt")
                add = ((rf.get("add_base") or {}).get(exit_key) or {}).get("r") if rf.get("has_add") else 0.0
                r = r + renfort * (add or 0.0)
            risk = abs((t["entry"] or 0) - (t["stop"] or 0)) or 1e-9
            sign = -1 if t["direction"] == "short" else 1
            if exit_key.startswith("1"):
                tgt = 1.0
            elif exit_key.startswith("2"):
                tgt = 2.0
            elif exit_key.startswith("3"):
                tgt = 3.0
            elif exit_key.startswith("PERR") and t["take_profit"]:
                tgt = round(sign * (t["take_profit"] - t["entry"]) / risk, 2)
            dm = _dur_to_min((mg.get(exit_key) or {}).get("dur"))
            if dm:
                dur = dm
        elif exit_type == "partial":
            r = ((J("partial_bt").get("schemes") or {}).get(exit_key) or {}).get("r")
        elif exit_type == "playbook":
            r = ((J("playbook_bt").get("plays") or {}).get(exit_key) or {}).get("r")
        elif exit_type == "trail":
            r = ((J("trail_bt").get("trail") or {}).get(exit_key) or {}).get("r")
        elif exit_type == "stop":
            r = ((J("stopopt_bt").get("stops") or {}).get(exit_key) or {}).get("r")
        if r is None:
            continue
        seq.append(float(r))
        if tgt is not None:
            targets.append(tgt)
        if dur is not None:
            durs.append(dur)
    n = len(seq)
    tot = sum(seq)
    return {
        "n": n, "r_total": round(tot, 1),
        "wr": round(100 * sum(1 for r in seq if r > 0) / n) if n else 0,
        "avg_realized": round(tot / n, 2) if n else 0,
        "avg_target": round(sum(targets) / len(targets), 2) if targets else None,
        "max_dd": labo_engine.max_drawdown(seq),
        "win_streak": _avg_streak(seq, True), "loss_streak": _avg_streak(seq, False),
        "dur_avg_min": round(sum(durs) / len(durs)) if durs else None,
        "seq": [round(x, 2) for x in seq],
    }


# ----------------- Labo : BE optimizer -----------------
BE_THRESHOLDS = [round(0.1 * i, 2) for i in range(1, 21)]   # spec : chaque palier de 0,10 R de MFE, 0,1 → 2,0 (20 seuils)


# (graduation resserrée autour de la zone utile ; +2R retiré = ne se déclenchait jamais, TP < 2R)
BE_BUFFER_PIPS = 2                        # BE = entrée + 2 pips


def _cut_cap(t, ctx):
    """Instant de coupe overnight (news / nuit / mer 21h / ven 22h) pour BORNER les baselines BACKTEST
    des optimizers (BE, Trailing), cohérent avec le management. None pour un trade réel (vraie sortie)."""
    if t["kind"] != "backtest":
        return None
    try:
        opened = datetime.fromisoformat(t["opened_at"])
    except (ValueError, TypeError):
        return None
    pnews = _prospective_news_paris(t["symbol"], t["opened_at"])
    news = pnews if pnews is not None else (ctx.get("news") or [])
    candles = ctx.get("candles") or []
    last_ts = candles[-1]["t"] if candles else ctx.get("entry_ts")
    _, on_end_s = mm_compute._cut_windows(opened, ctx.get("entry_ts"), news, last_ts)
    return on_end_s


def _exit_window_ref(t, ctx, cap_ts=None):
    """Fenêtre de sortie + R de référence « sans intervention » pour les optimizers (BE / trailing).
    RÉEL : sortie réelle stockée + result_r. BACKTEST : pas de sortie réelle → fenêtre = entrée jusqu'au
    1er TP/SL touché, BORNÉE par `cap_ts` (les coupes news/nuit/mer/ven de ton management) — sinon le
    trade tiendrait jusqu'à 8 j et attraperait des TP que ton trading réel n'atteint jamais (baseline
    gonflée). Sans TP/SL avant la coupe → R au dernier close de la fenêtre. Renvoie (exit_ts, real_r)."""
    if t["kind"] != "backtest":
        return ctx["exit_ts"], t["result_r"]
    sign = -1 if t["direction"] == "short" else 1
    risk = abs(t["entry"] - t["stop"]) or 1e-9
    tp = t["take_profit"] if "take_profit" in t.keys() else None
    last_close = None
    for c in ctx["candles"]:
        if c["t"] < ctx["entry_ts"]:
            continue
        if cap_ts is not None and c["t"] > cap_ts:      # coupe atteinte → on s'arrête là
            break
        last_close = c
        stopped = (c["l"] <= t["stop"]) if sign > 0 else (c["h"] >= t["stop"])
        tphit = tp is not None and ((c["h"] >= tp) if sign > 0 else (c["l"] <= tp))
        if stopped:
            return c["t"], -1.0
        if tphit:
            return c["t"], round(sign * (tp - t["entry"]) / risk, 2)
    if last_close is None:                 # aucune bougie dans la fenêtre (coupe très tôt) → position à plat
        return (cap_ts if cap_ts is not None else ctx["entry_ts"]), 0.0
    end_ts = cap_ts if cap_ts is not None else last_close["t"]
    return end_ts, round(sign * (last_close["c"] - t["entry"]) / risk, 2)


def _be_optimizer_for_trade(t):
    """Rejoue le trade avec un BE (entrée + 2 pips) à chaque seuil. Lecture seule.
    RÉEL : fenêtre = entrée→sortie réelle, référence = résultat réel. BACKTEST : pas de sortie réelle
    (closed_at=opened_at → fenêtre nulle, le BE ne se déclenchait JAMAIS) → fenêtre = entrée jusqu'au
    TP/SL touché, référence = R tenu jusqu'au TP/SL."""
    if not t["entry"] or not t["stop"] or t["status"] != "closed" or t["result_r"] is None:
        return {"error": "Trade clôturé avec entrée/stop/résultat requis."}
    ctx = _m1_for_trade(t, with_news=False)
    if ctx.get("error"):
        return ctx
    risk = abs(t["entry"] - t["stop"]) or 1e-9
    be_r = BE_BUFFER_PIPS * _pip_size(t["symbol"]) / risk
    cap = _cut_cap(t, ctx)                              # borne les backtests aux coupes news/nuit/mer/ven
    exit_ts, real = _exit_window_ref(t, ctx, cap_ts=cap)
    be = {}
    for x in BE_THRESHOLDS:
        be[str(x)] = labo_engine.simulate_be(
            ctx["candles"], t["entry"], t["stop"], t["direction"],
            ctx["entry_ts"], exit_ts, x, be_r, real)
    return {"real_r": real, "be_r": round(be_r, 3), "be": be}


def _save_be_bt(tid, data):
    if not data or data.get("error"):
        return False
    conn = db.get_conn()
    try:
        conn.execute("UPDATE trades SET be_bt=? WHERE id=?", (json.dumps(data), tid))
        conn.commit()
    finally:
        conn.close()
    return True


@app.post("/api/labo/be/recompute")
def labo_be_recompute(account: Optional[str] = None, source: str = "real"):
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT * FROM trades WHERE kind=? AND status='closed' AND entry IS NOT NULL "
                  "AND stop IS NOT NULL AND result_r IS NOT NULL" + clause, [k] + params)
    done = fail = 0
    last_error = None
    for t in trades:
        try:
            r = _be_optimizer_for_trade(t)
        except Exception as e:
            r = {"error": str(e)}
        if _save_be_bt(t["id"], r):
            done += 1
        else:
            fail += 1
            last_error = (r or {}).get("error")
    return {"computed": done, "failed": fail, "total": len(trades), "last_error": last_error}


@app.get("/api/labo/be")
def labo_be(account: Optional[str] = None, source: str = "real"):
    """Agrégat BE optimizer : Sans BE vs chaque seuil (R total, WR, vs sans BE, sauvés, rendus)."""
    clause, params = account_clause(account)
    trades = _labo_col_rows(source, "id,be_bt", clause, params)
    sans_r = 0.0
    sans_wins = 0
    n = 0
    thr = {str(x): {"r": 0.0, "wins": 0, "saved": 0, "gaveup": 0} for x in BE_THRESHOLDS}
    for t in trades:
        try:
            bt = json.loads(t["be_bt"] or "{}")
        except Exception:
            bt = {}
        if not bt or bt.get("error") or bt.get("real_r") is None:
            continue
        real = bt["real_r"]
        n += 1
        sans_r += real
        sans_wins += 1 if real > 0 else 0
        for x, r in (bt.get("be") or {}).items():
            a = thr.get(x)
            if a is None or r is None:
                continue
            a["r"] += r
            a["wins"] += 1 if r > 0 else 0
            if real <= 0 and r > 0:
                a["saved"] += 1
            if r < real:
                a["gaveup"] += 1
    rows_out = [{"label": "Sans BE", "r": round(sans_r, 1),
                 "wr": round(100 * sans_wins / n) if n else 0,
                 "delta": 0.0, "saved": 0, "gaveup": 0}]
    for x in BE_THRESHOLDS:
        a = thr[str(x)]
        rows_out.append({"label": f"BE @ +{x}R", "r": round(a["r"], 1),
                         "wr": round(100 * a["wins"] / n) if n else 0,
                         "delta": round(a["r"] - sans_r, 1),
                         "saved": a["saved"], "gaveup": a["gaveup"]})
    return {"n": n, "rows": rows_out, "total_closed": len(trades)}


# ----------------- Labo : trailing optimizer -----------------
# 3 familles de trailing : par R (distance fixe en R), par ATR (X×ATR H1), par structure (sous le
# dernier swing M15). Le trailing ne s'active qu'après +1R. (clé, label) = ordre d'affichage.
TRAIL_VARIANTS = [("R01", "Par R · 0,1R"), ("R02", "Par R · 0,2R"), ("R05", "Par R · 0,5R"),
                  ("R1", "Par R · 1R"), ("R15", "Par R · 1,5R"),
                  ("ATR2", "ATR · 2×"), ("ATR3", "ATR · 3×"),
                  ("S3", "Structure · swing 3"), ("S5", "Structure · swing 5"),
                  ("PIV", "Pivot fin (swing M5)"), ("ROUND", "Niveau rond franchi"),
                  ("EMA20", "EMA 20 (M15)"), ("EMA50", "EMA 50 (M15)"), ("RSI", "RSI surchauffe→50 (M15)")]


TRAIL_START_R = 1.0                      # le trailing ne s'active qu'après +1R


def _trailing_for_trade(t):
    """Rejoue le trade avec 3 familles de trailing : par R (1R/1,5R), par ATR (2×/3×), par structure
    (swing M15, N=3/5). S'active après +1R. Lecture seule."""
    if not t["entry"] or not t["stop"] or t["status"] != "closed" or t["result_r"] is None:
        return {"error": "Trade clôturé avec entrée/stop/résultat requis."}
    ctx = _m1_for_trade(t, with_news=False)
    if ctx.get("error"):
        return ctx
    exit_ts, real = _exit_window_ref(t, ctx, cap_ts=_cut_cap(t, ctx))   # borné aux coupes (comme le management)
    cds, ets, d = ctx["candles"], ctx["entry_ts"], t["direction"]
    risk = abs(t["entry"] - t["stop"]) or 1e-9
    atr = _atr_h1_from_candles(cds)
    trail = {}

    def tr_r(dist_r):
        return labo_engine.simulate_trailing_r(cds, t["entry"], t["stop"], d, ets, exit_ts, real, dist_r, TRAIL_START_R)

    def tr_s(n, tf=15):
        return labo_engine.simulate_trailing_struct(cds, t["entry"], t["stop"], d, ets, exit_ts, real, n, tf, TRAIL_START_R)

    # par R : petits ET grands pas
    trail["R01"] = {"label": "Par R · 0,1R", "r": tr_r(0.1)}
    trail["R02"] = {"label": "Par R · 0,2R", "r": tr_r(0.2)}
    trail["R05"] = {"label": "Par R · 0,5R", "r": tr_r(0.5)}
    trail["R1"] = {"label": "Par R · 1R", "r": tr_r(1.0)}
    trail["R15"] = {"label": "Par R · 1,5R", "r": tr_r(1.5)}
    if atr:                                    # ATR converti en distance-R équivalente (X×ATR / risque)
        trail["ATR2"] = {"label": "ATR · 2×", "r": tr_r(2 * atr / risk)}
        trail["ATR3"] = {"label": "ATR · 3×", "r": tr_r(3 * atr / risk)}
    # structure : swing (M15) + pivot fin (M5)
    trail["S3"] = {"label": "Structure · swing 3", "r": tr_s(3)}
    trail["S5"] = {"label": "Structure · swing 5", "r": tr_s(5)}
    trail["PIV"] = {"label": "Pivot fin (swing M5)", "r": tr_s(2, 5)}
    # niveau rond franchi
    trail["ROUND"] = {"label": "Niveau rond franchi", "r": labo_engine.simulate_trailing_round(
        cds, t["entry"], t["stop"], d, ets, exit_ts, real, _round_step(t["symbol"]), TRAIL_START_R)}
    # indicateurs : EMA 20/50 (M15) + RSI (M15)
    trail["EMA20"] = {"label": "EMA 20 (M15)", "r": labo_engine.simulate_trailing_ema(
        cds, t["entry"], t["stop"], d, ets, exit_ts, real, 20, 15, TRAIL_START_R)}
    trail["EMA50"] = {"label": "EMA 50 (M15)", "r": labo_engine.simulate_trailing_ema(
        cds, t["entry"], t["stop"], d, ets, exit_ts, real, 50, 15, TRAIL_START_R)}
    trail["RSI"] = {"label": "RSI surchauffe→50 (M15)", "r": labo_engine.simulate_trailing_rsi(
        cds, t["entry"], t["stop"], d, ets, exit_ts, real, 14, 15, 60.0, 50.0, TRAIL_START_R)}
    return {"real_r": real, "trail": trail}


def _save_trail_bt(tid, data):
    if not data or data.get("error"):
        return False
    conn = db.get_conn()
    try:
        conn.execute("UPDATE trades SET trail_bt=? WHERE id=?", (json.dumps(data), tid))
        conn.commit()
    finally:
        conn.close()
    return True


@app.post("/api/labo/trailing/recompute")
def labo_trailing_recompute(account: Optional[str] = None, source: str = "real"):
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT * FROM trades WHERE kind=? AND status='closed' AND entry IS NOT NULL "
                  "AND stop IS NOT NULL AND result_r IS NOT NULL" + clause, [k] + params)
    done = fail = 0
    last_error = None
    for t in trades:
        try:
            r = _trailing_for_trade(t)
        except Exception as e:
            r = {"error": str(e)}
        if _save_trail_bt(t["id"], r):
            done += 1
        else:
            fail += 1
            last_error = (r or {}).get("error")
    return {"computed": done, "failed": fail, "total": len(trades), "last_error": last_error}


@app.get("/api/labo/trailing")
def labo_trailing(account: Optional[str] = None, source: str = "real"):
    """Agrégat trailing : Sans trailing vs chaque variante (R total, WR, vs sans trailing, améliorés/réduits)."""
    clause, params = account_clause(account)
    trades = _labo_col_rows(source, "id,trail_bt", clause, params)
    sans_r = 0.0
    sans_wins = 0
    n = 0
    acc = {}
    for t in trades:
        try:
            bt = json.loads(t["trail_bt"] or "{}")
        except Exception:
            bt = {}
        if not bt or bt.get("error") or bt.get("real_r") is None:
            continue
        real = bt["real_r"]
        n += 1
        sans_r += real
        sans_wins += 1 if real > 0 else 0
        for key, v in (bt.get("trail") or {}).items():
            r = v.get("r")
            if r is None:
                continue
            a = acc.setdefault(key, {"r": 0.0, "wins": 0, "up": 0, "down": 0, "label": v.get("label", key)})
            a["r"] += r
            a["wins"] += 1 if r > 0 else 0
            if r > real:
                a["up"] += 1
            if r < real:
                a["down"] += 1
    rows_out = [{"label": "Sans trailing", "r": round(sans_r, 1),
                 "wr": round(100 * sans_wins / n) if n else 0, "delta": 0.0, "up": 0, "down": 0}]
    for key, _lbl in TRAIL_VARIANTS:
        a = acc.get(key)
        if not a:
            continue
        rows_out.append({"label": a["label"], "r": round(a["r"], 1),
                         "wr": round(100 * a["wins"] / n) if n else 0,
                         "delta": round(a["r"] - sans_r, 1), "up": a["up"], "down": a["down"]})
    return {"n": n, "rows": rows_out, "total_closed": len(trades)}


# ----------------- Labo : sorties échelonnées (partial take-profits) -----------------
# Chaque schéma = tranches (cible en R ou 'TP', fraction) ; BE après la 1re prise. Réf = « tout au TP ».
# SPEC : combos de sorties échelonnées (fractions × cibles en R/TP × nb de partiels), BE après la 1re
# prise. Déclencheurs en R et TP (gérés par simulate_partial). ⚠️ Les déclencheurs STRUCTURE/INDICATEUR
# (pivot, swing, RSI, EMA, trailing sur reliquat) demanderaient un nouveau moteur ET, sur ton edge court
# (~2R, pas de runners), pèsent probablement peu — non inclus ici (à ajouter si un test le justifie).
PARTIAL_SCHEMES = [
    # références sèches
    ("full",    "Tout au TP (réf.)",             [("TP", 1.0)],                                False),
    ("sec1r",   "Tout sec à 1R",                 [(1.0, 1.0)],                                 False),
    # 2 partiels
    ("h1tp",    "50% 1R · 50% TP",               [(1.0, .5), ("TP", .5)],                      True),
    ("h1_2r",   "50% 1R · 50% 2R",               [(1.0, .5), (2.0, .5)],                       True),
    ("h1_3r",   "50% 1R · 50% 3R",               [(1.0, .5), (3.0, .5)],                       True),
    ("h15tp",   "50% 1,5R · 50% TP",             [(1.5, .5), ("TP", .5)],                      True),
    ("h2tp",    "50% 2R · 50% TP",               [(2.0, .5), ("TP", .5)],                      True),
    ("t3_1tp",  "30% 1R · 70% TP",               [(1.0, .3), ("TP", .7)],                      True),
    ("t7_1tp",  "70% 1R · 30% TP",               [(1.0, .7), ("TP", .3)],                      True),
    ("q4_1tp",  "40% 1R · 60% TP",               [(1.0, .4), ("TP", .6)],                      True),
    ("q4_2tp",  "40% 2R · 60% TP",               [(2.0, .4), ("TP", .6)],                      True),
    ("s6_1_2r", "60% 1R · 40% 2R",               [(1.0, .6), (2.0, .4)],                       True),
    # 3 partiels
    ("t123",    "⅓ 1R · ⅓ 2R · ⅓ TP",           [(1.0, 1 / 3), (2.0, 1 / 3), ("TP", 1 / 3)],  True),
    ("t123r",   "⅓ 1R · ⅓ 2R · ⅓ 3R",           [(1.0, 1 / 3), (2.0, 1 / 3), (3.0, 1 / 3)],   True),
    ("t502525", "50% 1R · 25% 2R · 25% TP",      [(1.0, .5), (2.0, .25), ("TP", .25)],         True),
    ("t403030", "40% 1R · 30% 2R · 30% TP",      [(1.0, .4), (2.0, .3), ("TP", .3)],           True),
    ("t252550", "25% 1R · 25% 2R · 50% TP",      [(1.0, .25), (2.0, .25), ("TP", .5)],         True),
    ("t1_15_t", "⅓ 1R · ⅓ 1,5R · ⅓ TP",         [(1.0, 1 / 3), (1.5, 1 / 3), ("TP", 1 / 3)],  True),
    # 4 partiels
    ("q4eq",    "25% 1R · 2R · 3R · TP",         [(1.0, .25), (2.0, .25), (3.0, .25), ("TP", .25)], True),
    ("q4front", "40% 1R · 20% 2R · 3R · TP",     [(1.0, .4), (2.0, .2), (3.0, .2), ("TP", .2)],     True),
    ("q4tight", "25% 1R · 1,5R · 2R · TP",       [(1.0, .25), (1.5, .25), (2.0, .25), ("TP", .25)], True),
]


def _partial_for_trade(t):
    """Sorties échelonnées : rejoue le trade avec chaque schéma (banque des fractions à 1R/2R/TP, BE
    après la 1re prise), tenu dans la fenêtre ON (mêmes coupes news/21h/mer/ven). Lecture seule."""
    if not t["entry"] or not t["stop"] or t["status"] != "closed" or t["result_r"] is None:
        return {"error": "Trade clôturé avec entrée/stop/résultat requis."}
    tp = t["take_profit"] if "take_profit" in t.keys() else None
    if not tp:
        return {"error": "Take-profit requis pour les sorties échelonnées."}
    ctx = _m1_for_trade(t, with_news=False)
    if ctx.get("error"):
        return ctx
    candles, entry_ts = ctx["candles"], ctx["entry_ts"]
    try:
        opened = datetime.fromisoformat(t["opened_at"])
    except (ValueError, TypeError):
        return {"error": "Date d'entrée invalide."}
    pnews = _prospective_news_paris(t["symbol"], t["opened_at"])
    news = pnews if pnews is not None else (ctx.get("news") or [])
    last_ts = candles[-1]["t"] if candles else entry_ts
    _, on_end_s = mm_compute._cut_windows(opened, entry_ts, news, last_ts)
    out = {}
    for key, label, legs, be in PARTIAL_SCHEMES:
        out[key] = {"label": label, "r": labo_engine.simulate_partial(
            candles, t["entry"], t["stop"], t["direction"], entry_ts, on_end_s, tp, legs, be)}
    return {"schemes": out}


def _save_partial_bt(tid, data):
    if not data or data.get("error"):
        return False
    conn = db.get_conn()
    try:
        conn.execute("UPDATE trades SET partial_bt=? WHERE id=?", (json.dumps(data), tid))
        conn.commit()
    finally:
        conn.close()
    return True


@app.post("/api/labo/partials/recompute")
def labo_partials_recompute(account: Optional[str] = None, source: str = "real"):
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT * FROM trades WHERE kind=? AND status='closed' AND entry IS NOT NULL "
                  "AND stop IS NOT NULL AND result_r IS NOT NULL" + clause, [k] + params)
    done = fail = 0
    last_error = None
    for t in trades:
        try:
            r = _partial_for_trade(t)
        except Exception as e:
            r = {"error": str(e)}
        if _save_partial_bt(t["id"], r):
            done += 1
        else:
            fail += 1
            last_error = (r or {}).get("error")
    return {"computed": done, "failed": fail, "total": len(trades), "last_error": last_error}


@app.get("/api/labo/partials")
def labo_partials(account: Optional[str] = None, source: str = "real"):
    """Agrégat sorties échelonnées : chaque schéma → R total, WR, vs « tout au TP ». Lecture seule."""
    clause, params = account_clause(account)
    trades = _labo_col_rows(source, "id,partial_bt", clause, params)
    acc = {key: {"r": 0.0, "wins": 0, "label": lbl} for key, lbl, _l, _b in PARTIAL_SCHEMES}
    n = 0
    for t in trades:
        try:
            bt = json.loads(t["partial_bt"] or "{}")
        except Exception:
            bt = {}
        sch = bt.get("schemes")
        if not sch:
            continue
        n += 1
        for key, v in sch.items():
            r = v.get("r")
            if r is None or key not in acc:
                continue
            acc[key]["r"] += r
            acc[key]["wins"] += 1 if r > 0 else 0
    full_r = acc["full"]["r"]
    rows_out = [{"key": key, "label": acc[key]["label"], "r": round(acc[key]["r"], 1),
                 "wr": round(100 * acc[key]["wins"] / n) if n else 0,
                 "delta": round(acc[key]["r"] - full_r, 1)} for key, _lbl, _l, _b in PARTIAL_SCHEMES]
    return {"n": n, "rows": rows_out, "total_closed": len(trades)}


# ----------------- Labo : TP au « chiffre rond » -----------------
# Et si je fixais mon TP au prochain chiffre rond au lieu de mon TP ? 3 granularités comparées :
# g10 = tous les 10 pips, g50 = 00 et 50 (50 pips), g100 = grosses figures (100 pips).
ROUNDTP_GRAINS = (("g10", 10), ("g50", 50), ("g100", 100))


ROUNDTP_LABELS = {"g10": "Tous les 10 pips", "g50": "00 et 50 (50 pips)",
                  "g100": "00 seul (100 pips)", "actual": "Ton TP réel"}


def _pip_size(symbol):
    return 0.01 if "JPY" in (symbol or "").upper() else 0.0001


def _round_targets(entry, direction, symbol):
    """Prochain chiffre rond dans le sens du profit, pour chaque granularité (prix)."""
    pip = _pip_size(symbol)
    long = direction != "short"
    out = {}
    for key, mult in ROUNDTP_GRAINS:
        step = pip * mult
        if long:                                   # 1er rond STRICTEMENT au-dessus de l'entrée
            tgt = (math.floor(entry / step) + 1) * step
        else:                                       # 1er rond STRICTEMENT en-dessous
            tgt = math.ceil(entry / step) * step - step
        out[key] = round(tgt, 6)
    return out


def _roundtp_cell(t, ctx, news, is_bt, x_iso, x_price, x_ts, tp):
    """R (mode TP_ON) en fixant le TP à `tp`, avec le moteur exact (coupes news/22h/mer/ven)."""
    res = mm_compute.compute_mm(
        t["entry"], t["stop"], t["direction"], t["opened_at"],
        x_iso, x_price, ctx["candles"], news, ctx["entry_ts"], x_ts,
        take_profit=tp, is_backtest=is_bt)
    cell = (res.get("management") or {}).get("TP_ON") or {}
    return {"tp": round(tp, 6), "r": cell.get("r"), "dur": cell.get("dur"),
            "pips": round(abs(tp - t["entry"]) / _pip_size(t["symbol"]), 1)}


def _roundtp_for_trade(t):
    """Rejoue le trade avec le TP fixé au prochain chiffre rond (3 granularités) + ton TP réel."""
    if not t["entry"] or not t["stop"] or t["status"] != "closed":
        return {"error": "Trade clôturé avec entrée/stop requis."}
    ctx = _m1_for_trade(t)
    if ctx.get("error"):
        return ctx
    pnews = _prospective_news_paris(t["symbol"], t["opened_at"])
    news = pnews if pnews is not None else (ctx.get("news") or [])
    is_bt = (t["kind"] == "backtest")
    x_iso = None if is_bt else t["closed_at"]
    x_price = None if is_bt else t["exit"]
    x_ts = None if is_bt else ctx["exit_ts"]
    out = {}
    for key, tp in _round_targets(t["entry"], t["direction"], t["symbol"]).items():
        out[key] = _roundtp_cell(t, ctx, news, is_bt, x_iso, x_price, x_ts, tp)
    actual = t["take_profit"] if "take_profit" in t.keys() else None
    if actual and actual != t["entry"]:
        out["actual"] = _roundtp_cell(t, ctx, news, is_bt, x_iso, x_price, x_ts, actual)
    return {"targets": out}


def _save_roundtp_bt(tid, data):
    if not data or data.get("error"):
        return False
    conn = db.get_conn()
    try:
        conn.execute("UPDATE trades SET roundtp_bt=? WHERE id=?", (json.dumps(data), tid))
        conn.commit()
    finally:
        conn.close()
    return True


@app.post("/api/labo/roundtp/recompute")
def labo_roundtp_recompute(account: Optional[str] = None, source: str = "real"):
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT * FROM trades WHERE kind=? AND status='closed' AND entry IS NOT NULL "
                  "AND stop IS NOT NULL" + clause, [k] + params)
    done = fail = 0
    last_error = None
    for t in trades:
        try:
            r = _roundtp_for_trade(t)
        except Exception as e:
            r = {"error": str(e)}
        if _save_roundtp_bt(t["id"], r):
            done += 1
        else:
            fail += 1
            last_error = (r or {}).get("error")
    return {"computed": done, "failed": fail, "total": len(trades), "last_error": last_error}


@app.get("/api/labo/roundtp")
def labo_roundtp(account: Optional[str] = None, source: str = "real"):
    """Agrégat TP au chiffre rond : 3 granularités + ton TP réel → R total, WR, R moyen, distance moy."""
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT id,roundtp_bt FROM trades WHERE kind=? AND status='closed'" + clause, [k] + params)
    keys = ["g10", "g50", "g100", "actual"]
    acc = {kk: {"r": 0.0, "wins": 0, "n": 0, "pips": 0.0} for kk in keys}
    n = 0
    for t in trades:
        try:
            d = (json.loads(t["roundtp_bt"] or "{}") or {}).get("targets") or {}
        except Exception:
            d = {}
        if not d:
            continue
        n += 1
        for kk in keys:
            c = d.get(kk)
            if not c or c.get("r") is None:
                continue
            acc[kk]["n"] += 1
            acc[kk]["r"] += c["r"]
            acc[kk]["wins"] += 1 if c["r"] > 0 else 0
            acc[kk]["pips"] += c.get("pips") or 0
    actual_r = acc["actual"]["r"]
    rows_out = [{"key": kk, "label": ROUNDTP_LABELS[kk], "n": acc[kk]["n"],
                 "r": round(acc[kk]["r"], 1),
                 "wr": round(100 * acc[kk]["wins"] / acc[kk]["n"]) if acc[kk]["n"] else 0,
                 "avg": round(acc[kk]["r"] / acc[kk]["n"], 2) if acc[kk]["n"] else 0,
                 "pips": round(acc[kk]["pips"] / acc[kk]["n"], 1) if acc[kk]["n"] else 0,
                 "delta": round(acc[kk]["r"] - actual_r, 1)} for kk in keys]
    return {"n": n, "rows": rows_out, "total_closed": len(trades)}


# ----------------- Labo : recalage de l'heure d'entrée sur le M1 -----------------
# Tim lit son graphique en M15 (imprécis + décalage d'affichage) → on retrouve la MINUTE exacte où
# le prix touche son niveau d'entrée, dans une fenêtre serrée autour de son heure notée, bornée à sa
# session (7h-20h). Le plancher session gère le cas « prix déjà dans la zone depuis la nuit » →
# l'entrée = début de session, pas le contact nocturne. LECTURE SEULE (le scan ne modifie rien).
ENTRY_SNAP_BACK_MIN = 30      # marge AVANT l'heure notée (bougie M15 = heure d'ouverture → notée ≤ réelle)


ENTRY_SNAP_FWD_MIN = 60       # marge APRÈS


SESSION_START_H = 7


SESSION_END_H = 20


def _cp_paris(ts):
    """Epoch bougie histdata (heure Londres) → datetime Paris réelle (naïve). = utcfromtimestamp + 1h."""
    return datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None) + timedelta(hours=1)


def _snap_entry_m1(t):
    """1re bougie M1 (en HEURE PARIS réelle) dont la mèche englobe le prix d'entrée EXACT, dans
    [notée−30min, notée+60min] borné à la session 7h-20h (plancher = cas « déjà dans la zone la nuit »).
    Renvoie {ts, iso, delta_min} ou None (pas de contact). Prix exact, aucune tolérance (choix Tim)."""
    if not t["entry"] or not t["opened_at"]:
        return None
    try:
        opened = datetime.fromisoformat(t["opened_at"])
    except (ValueError, TypeError):
        return None
    ctx = _hist_m1(t)
    if not ctx:
        return None
    entry = t["entry"]
    lo = max(opened - timedelta(minutes=ENTRY_SNAP_BACK_MIN),
             opened.replace(hour=SESSION_START_H, minute=0, second=0, microsecond=0))
    hi = min(opened + timedelta(minutes=ENTRY_SNAP_FWD_MIN),
             opened.replace(hour=SESSION_END_H, minute=0, second=0, microsecond=0))
    for c in ctx["candles"]:
        pc = _cp_paris(c["t"])
        if pc < lo:
            continue
        if pc > hi:
            break
        if c["l"] <= entry <= c["h"]:
            return {"ts": c["t"], "iso": pc.isoformat(timespec="minutes"),
                    "delta_min": round((pc - opened).total_seconds() / 60)}
    return None


@app.get("/api/labo/entry-snap")
def labo_entry_snap(account: Optional[str] = None, source: str = "backtest"):
    """SCAN LECTURE SEULE : pour chaque backtest, heure notée vs heure M1 détectée + écart.
    Ne modifie RIEN. Sert à valider avant d'appliquer un recalage."""
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT * FROM trades WHERE kind=? AND status='closed' AND entry IS NOT NULL "
                  "AND opened_at IS NOT NULL" + clause, [k] + params)
    out, matched, shifted, nomatch = [], 0, 0, 0
    for t in trades:
        try:
            snap = _snap_entry_m1(t)
        except Exception:
            snap = None
        row = {"id": t["id"], "symbol": t["symbol"], "noted": (t["opened_at"] or "")[:16]}
        if snap:
            row["detected"] = snap["iso"][:16]
            row["delta_min"] = snap["delta_min"]
            matched += 1
            if abs(snap["delta_min"]) > 15:
                shifted += 1
        else:
            row["detected"] = None
            row["delta_min"] = None
            nomatch += 1
        out.append(row)
    return {"n": len(trades), "matched": matched, "shifted": shifted, "no_match": nomatch, "rows": out}


@app.post("/api/labo/entry-snap/apply")
def labo_entry_snap_apply(account: Optional[str] = None, source: str = "backtest"):
    """APPLIQUE : recale opened_at des backtests sur la minute M1 EXACTE du contact + recalcule le MM
    de TOUS les backtests (le fix fuseau change aussi les non-recalés d'été). Les trades sans contact
    gardent leur heure (juste MM recalculé). Backtests uniquement. À faire APRÈS un backup."""
    clause, params = account_clause(account)
    if labo_kind(source) != "backtest":
        return {"error": "réservé au silo backtest"}
    trades = rows("SELECT * FROM trades WHERE kind='backtest' AND status='closed' AND entry IS NOT NULL "
                  "AND stop IS NOT NULL AND opened_at IS NOT NULL" + clause, params)
    recaled = recomputed = nomatch = 0
    for t in trades:
        try:
            snap = _snap_entry_m1(t)
        except Exception:
            snap = None
        if snap and snap["iso"] != (t["opened_at"] or "")[:16]:
            conn = db.get_conn()
            try:
                conn.execute("UPDATE trades SET opened_at=?, closed_at=? WHERE id=?",
                             (snap["iso"], snap["iso"], t["id"]))
                conn.commit()
            finally:
                conn.close()
            recaled += 1
            t = one("SELECT * FROM trades WHERE id=?", (t["id"],))
        elif not snap:
            nomatch += 1
        try:
            r = _mm_for_trade(t)
        except Exception:
            r = None
        if r and not r.get("error") and r.get("management"):
            mgmt = r["management"]
            tp_r = (mgmt.get("TP_ON") or {}).get("r")
            conn = db.get_conn()
            try:
                conn.execute("UPDATE trades SET management=?, status='closed', "
                             "closed_at=COALESCE(closed_at,opened_at), result_r=COALESCE(?,result_r) WHERE id=?",
                             (json.dumps(mgmt), tp_r, t["id"]))
                conn.commit()
            finally:
                conn.close()
            recomputed += 1
    return {"total": len(trades), "recaled": recaled, "no_match": nomatch, "mm_recomputed": recomputed}


# ----------------- Labo : optimiseur du stop de départ -----------------
def _round_step(symbol):
    """Grille des niveaux ronds (x.x000 / x.x500) = 50 pips."""
    return 50 * _pip_size(symbol)


STOP_TIGHT = [0.9, 0.8, 0.7, 0.6, 0.5, 0.4, 0.3]     # stops plus serrés (pas de 0,10R)


STOP_WIDE = [1.1, 1.2, 1.3, 1.4, 1.5, 1.6, 1.8, 2.0]  # stops plus larges (donner de l'air)


def _rk(frac):
    return "R%d" % round(frac * 100)


# « Seconde chance » (demande Baptiste, 2026-11-15) : le stop est reculé derrière le PRIX ROND situé juste
# au-delà de TON stop (en dessous pour un achat, au-dessus pour une vente) + une marge pour le spread : si le
# prix vient chercher la liquidité sous ton stop, il a encore une chance de repartir avant le niveau rond.
# 3 grilles de prix ronds comparées. R toujours mesuré sur le risque de CE stop (même risque en % par trade).
SC_MARGIN_PIPS = 1.5          # marge au-delà du niveau rond (spread + un peu plus)


SC_GRIDS = (("SC10", (0, 10, 20, 30, 40, 50, 60, 70, 80, 90)),   # tous les 10 pips (0.62800)
            ("SCQ", (0, 20, 50, 80)),                            # niveaux 00 / 20 / 50 / 80
            ("SC50", (0, 50)))                                   # niveaux 00 / 50


STOP_ORDER = (["base", "SC10", "SCQ", "SC50", "PIVOT", "ROUND", "SWEPT"]
              + [_rk(f) for f in STOP_TIGHT] + [_rk(f) for f in STOP_WIDE])


STOP_LABELS = {"base": "Ton stop", "PIVOT": "Sous le pivot le plus proche",
               "ROUND": "Sous le niveau rond (sous l'entrée)", "SWEPT": "Sous le dernier creux balayé",
               "SC10": "Seconde chance : prix rond derrière ton stop (tous les 10 pips) + 1,5 pip",
               "SCQ": "Seconde chance : niveau 00/20/50/80 derrière ton stop + 1,5 pip",
               "SC50": "Seconde chance : niveau 00/50 derrière ton stop + 1,5 pip"}


def _second_chance_stop(stop, direction, symbol, offsets):
    """Stop reculé derrière le 1er niveau rond au-delà de ton stop (ou pile dessus) (grille `offsets` en pips dans
    chaque bloc de 100 pips), + SC_MARGIN_PIPS. Achat : niveau sous le stop, moins la marge ; vente : niveau
    au-dessus du stop, plus la marge."""
    pip = _pip_size(symbol)
    blk = 100 * pip
    base = math.floor(stop / blk) * blk
    levels = sorted(round(base + k * blk + o * pip, 6) for k in (-1, 0, 1) for o in offsets)
    eps = pip / 1000
    if direction == "short":
        lvl = next((x for x in levels if x >= stop - eps), None)
        return None if lvl is None else round(lvl + SC_MARGIN_PIPS * pip, 6)
    lvl = next((x for x in reversed(levels) if x <= stop + eps), None)
    return None if lvl is None else round(lvl - SC_MARGIN_PIPS * pip, 6)


STOP_LABELS.update({_rk(f): ("%.1fR (serré)" % f).replace(".", ",") for f in STOP_TIGHT})


STOP_LABELS.update({_rk(f): ("%.1fR (large)" % f).replace(".", ",") for f in STOP_WIDE})


def _stopopt_for_trade(t):
    """Optimiseur du stop de DÉPART : rejoue le trade tenu jusqu'au TP avec plusieurs placements de
    stop (le tien, sous la structure M15, 1/1,5/2×ATR). R mesuré sur le risque de CHAQUE stop. Voir
    quel placement paie le mieux (stop large = moins de sorties parasites mais pertes plus grosses)."""
    if not t["entry"] or not t["stop"] or t["status"] != "closed" or t["result_r"] is None:
        return {"error": "Trade clôturé avec entrée/stop/résultat requis."}
    tp = t["take_profit"] if "take_profit" in t.keys() else None
    if not tp:
        return {"error": "Take-profit requis pour l'optimiseur de stop."}
    ctx = _m1_for_trade(t, with_news=False)
    if ctx.get("error"):
        return ctx
    candles, entry_ts = ctx["candles"], ctx["entry_ts"]
    try:
        opened = datetime.fromisoformat(t["opened_at"])
    except (ValueError, TypeError):
        return {"error": "Date d'entrée invalide."}
    pnews = _prospective_news_paris(t["symbol"], t["opened_at"])
    news = pnews if pnews is not None else (ctx.get("news") or [])
    last_ts = candles[-1]["t"] if candles else entry_ts
    _, on_end_s = mm_compute._cut_windows(opened, entry_ts, news, last_ts)
    sign = -1 if t["direction"] == "short" else 1
    entry, pipsz = t["entry"], _pip_size(t["symbol"])
    risk0 = abs(entry - t["stop"]) or 1e-9
    buf = 2 * pipsz
    stops = {"base": t["stop"]}
    # (1 bis) « seconde chance » : derrière le prix rond juste au-delà de ton stop, + marge spread
    for key, offs in SC_GRIDS:
        sc = _second_chance_stop(t["stop"], t["direction"], t["symbol"], offs)
        if sc is not None:
            stops[key] = sc
    # (2) sous le PIVOT le plus proche sous l'entrée (swing M15 le plus proche EN PRIX)
    sw = labo_engine.detect_swings(labo_engine.aggregate_candles(candles, 15), 3)
    piv = [s for s in (sw["lows"] if sign > 0 else sw["highs"])
           if s["t"] < entry_ts and (s["price"] < entry if sign > 0 else s["price"] > entry)]
    if piv:
        lv = max(piv, key=lambda s: s["price"])["price"] if sign > 0 else min(piv, key=lambda s: s["price"])["price"]
        stops["PIVOT"] = (lv - buf) if sign > 0 else (lv + buf)
    # (3) quelques pips sous le dernier NIVEAU ROND (x.x000 / x.x500) sous l'entrée
    step = _round_step(t["symbol"])
    if sign > 0:
        lvl = int(entry / step) * step
        if lvl < entry:
            stops["ROUND"] = lvl - buf
    else:
        lvl = (int(entry / step) + 1) * step
        if lvl > entry:
            stops["ROUND"] = lvl + buf
    # (5) sous le dernier CREUX BALAYÉ / swing low pris avant l'entrée (liquidité, ICT)
    swept = labo_engine.find_pre_entry_sweep(candles, entry, t["stop"], t["direction"], entry_ts, 3)
    if swept.get("swept") and swept.get("level") is not None:
        stops["SWEPT"] = (swept["level"] - buf) if sign > 0 else (swept["level"] + buf)
    # (4)+(6) par pas de 0,10R : plus SERRÉ (0,9→0,3R) ET plus LARGE (1,1→2,0R) que ton risque de base
    for frac in STOP_TIGHT + STOP_WIDE:
        stops[_rk(frac)] = entry - sign * frac * risk0
    out = {}
    for key, st in stops.items():
        r = labo_engine.result_with_stop(candles, entry, st, t["direction"], entry_ts, on_end_s, tp)
        if r is not None:
            out[key] = {"label": STOP_LABELS.get(key, key), "r": r, "pips": round(abs(entry - st) / pipsz, 1)}
    return {"stops": out}


def _save_stopopt_bt(tid, data):
    if not data or data.get("error"):
        return False
    conn = db.get_conn()
    try:
        conn.execute("UPDATE trades SET stopopt_bt=? WHERE id=?", (json.dumps(data), tid))
        conn.commit()
    finally:
        conn.close()
    return True


@app.post("/api/labo/stopopt/recompute")
def labo_stopopt_recompute(account: Optional[str] = None, source: str = "real"):
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT * FROM trades WHERE kind=? AND status='closed' AND entry IS NOT NULL "
                  "AND stop IS NOT NULL AND result_r IS NOT NULL" + clause, [k] + params)
    done = fail = 0
    last_error = None
    for t in trades:
        try:
            r = _stopopt_for_trade(t)
        except Exception as e:
            r = {"error": str(e)}
        if _save_stopopt_bt(t["id"], r):
            done += 1
        else:
            fail += 1
            last_error = (r or {}).get("error")
    return {"computed": done, "failed": fail, "total": len(trades), "last_error": last_error}


@app.get("/api/labo/stopopt")
def labo_stopopt(account: Optional[str] = None, source: str = "real"):
    """Agrégat optimiseur de stop : par placement → R total, WR, risque moyen (pips). Lecture seule."""
    clause, params = account_clause(account)
    trades = _labo_col_rows(source, "id,stopopt_bt", clause, params)
    acc = {key: {"r": 0.0, "wins": 0, "pips": 0.0, "n": 0} for key in STOP_ORDER}
    n = 0
    for t in trades:
        try:
            bt = json.loads(t["stopopt_bt"] or "{}")
        except Exception:
            bt = {}
        st = bt.get("stops")
        if not st:
            continue
        n += 1
        for key, v in st.items():
            if key not in acc or v.get("r") is None:
                continue
            a = acc[key]
            a["r"] += v["r"]
            a["wins"] += 1 if v["r"] > 0 else 0
            a["pips"] += v.get("pips") or 0
            a["n"] += 1
    base_r = acc["base"]["r"]
    rows_out = []
    for key in STOP_ORDER:
        a = acc[key]
        if not a["n"]:
            continue
        rows_out.append({"key": key, "label": STOP_LABELS[key], "r": round(a["r"], 1),
                         "wr": round(100 * a["wins"] / a["n"]), "pips": round(a["pips"] / a["n"], 1),
                         "delta": round(a["r"] - base_r, 1)})
    return {"n": n, "rows": rows_out, "total_closed": len(trades)}


# ----------------- Labo : playbook combiné (partiel + BE + trailing) -----------------
# (clé, label, (first_r, first_frac, trail_dist_r)) ; first_frac=0 → pas de partiel (BE+trail seul).
PLAYBOOK_VARIANTS = [
    ("p50t1",  "50% @1R + trail 1R",   (1.0, 0.5, 1.0)),
    ("p50t15", "50% @1R + trail 1,5R", (1.0, 0.5, 1.5)),
    ("p33t1",  "⅓ @1R + trail 1R",     (1.0, 1 / 3, 1.0)),
    ("bet1",   "BE @1R + trail 1R",    (1.0, 0.0, 1.0)),
    ("bet15",  "BE @1R + trail 1,5R",  (1.0, 0.0, 1.5)),
]


def _playbook_for_trade(t):
    """Playbook combiné : banque une fraction à +1R, passe le reste à BE puis le traile. Comparé au
    « tout au TP » (réf.). Tenu dans la fenêtre ON (mêmes coupes fixes). Lecture seule."""
    if not t["entry"] or not t["stop"] or t["status"] != "closed" or t["result_r"] is None:
        return {"error": "Trade clôturé avec entrée/stop/résultat requis."}
    tp = t["take_profit"] if "take_profit" in t.keys() else None
    if not tp:
        return {"error": "Take-profit requis pour le playbook."}
    ctx = _m1_for_trade(t, with_news=False)
    if ctx.get("error"):
        return ctx
    candles, entry_ts = ctx["candles"], ctx["entry_ts"]
    try:
        opened = datetime.fromisoformat(t["opened_at"])
    except (ValueError, TypeError):
        return {"error": "Date d'entrée invalide."}
    pnews = _prospective_news_paris(t["symbol"], t["opened_at"])
    news = pnews if pnews is not None else (ctx.get("news") or [])
    last_ts = candles[-1]["t"] if candles else entry_ts
    _, on_end_s = mm_compute._cut_windows(opened, entry_ts, news, last_ts)
    e, s, d = t["entry"], t["stop"], t["direction"]
    out = {"full": {"label": "Tout au TP (réf.)",
                    "r": labo_engine.result_with_stop(candles, e, s, d, entry_ts, on_end_s, tp)}}
    for key, label, (fr, ff, td) in PLAYBOOK_VARIANTS:
        out[key] = {"label": label, "r": labo_engine.simulate_playbook(
            candles, e, s, d, entry_ts, on_end_s, tp, fr, ff, td)}
    return {"plays": out}


def _save_playbook_bt(tid, data):
    if not data or data.get("error"):
        return False
    conn = db.get_conn()
    try:
        conn.execute("UPDATE trades SET playbook_bt=? WHERE id=?", (json.dumps(data), tid))
        conn.commit()
    finally:
        conn.close()
    return True


@app.post("/api/labo/playbook/recompute")
def labo_playbook_recompute(account: Optional[str] = None, source: str = "real"):
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT * FROM trades WHERE kind=? AND status='closed' AND entry IS NOT NULL "
                  "AND stop IS NOT NULL AND result_r IS NOT NULL" + clause, [k] + params)
    done = fail = 0
    last_error = None
    for t in trades:
        try:
            r = _playbook_for_trade(t)
        except Exception as e:
            r = {"error": str(e)}
        if _save_playbook_bt(t["id"], r):
            done += 1
        else:
            fail += 1
            last_error = (r or {}).get("error")
    return {"computed": done, "failed": fail, "total": len(trades), "last_error": last_error}


@app.get("/api/labo/playbook")
def labo_playbook(account: Optional[str] = None, source: str = "real"):
    """Agrégat playbook combiné : chaque playbook → R total, WR, vs « tout au TP ». Lecture seule."""
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT id,playbook_bt FROM trades WHERE kind=? AND status='closed'" + clause, [k] + params)
    order = ["full"] + [key for key, _l, _p in PLAYBOOK_VARIANTS]
    labels = {"full": "Tout au TP (réf.)", **{key: lbl for key, lbl, _p in PLAYBOOK_VARIANTS}}
    acc = {key: {"r": 0.0, "wins": 0} for key in order}
    n = 0
    for t in trades:
        try:
            bt = json.loads(t["playbook_bt"] or "{}")
        except Exception:
            bt = {}
        pl = bt.get("plays")
        if not pl:
            continue
        n += 1
        for key, v in pl.items():
            if key not in acc or v.get("r") is None:
                continue
            acc[key]["r"] += v["r"]
            acc[key]["wins"] += 1 if v["r"] > 0 else 0
    full_r = acc["full"]["r"]
    rows_out = [{"key": key, "label": labels[key], "r": round(acc[key]["r"], 1),
                 "wr": round(100 * acc[key]["wins"] / n) if n else 0,
                 "delta": round(acc[key]["r"] - full_r, 1)} for key in order]
    return {"n": n, "rows": rows_out, "total_closed": len(trades)}


# ----------------- Labo : contexte liquidité non prise -----------------
LIQ_LOOKBACK_DAYS = 30            # profondeur d'historique H1 pour repérer les pools


LIQ_SWING_NS = [1, 3, 5, 8, 10]  # sweep de la sensibilité du swing (fractal)


LIQ_SWEEP_BARS = [2, 4, 6, 12, 24, 48, 0]   # âges de sweep proposés (bougies H1) ; 0 = sans limite


def _liquidity_for_trade(t):
    """Contexte liquidité d'un trade (pools non pris H1, sweep N=1/3/5). Lecture seule."""
    if not t["entry"] or not t["stop"]:
        return {"error": "Entrée/stop requis."}
    m = _mt5_for_trade(t)
    if not m:
        return {"error": "Aucun compte MT5 relié à ce trade."}
    off = int(m["tz_offset_min"] or 0)
    try:
        opened = datetime.fromisoformat(t["opened_at"]) if t["opened_at"] else datetime.now()
    except ValueError:
        return {"error": "Date d'entrée invalide."}
    entry_ts = int((opened - timedelta(minutes=off)).timestamp() + off * 60)
    shift = timedelta(minutes=-off)
    start = opened - timedelta(days=LIQ_LOOKBACK_DAYS)
    try:
        h1 = mt5_sync.fetch_candles(_mt5_cfg(m), t["symbol"], "H1", start + shift, opened + shift)
    except Exception as e:
        return {"error": str(e)}
    if not h1:
        return {"error": "Aucune bougie H1 sur l'historique du trade."}
    by_n = {}
    for n in LIQ_SWING_NS:
        ctx = labo_engine.find_liquidity_context(h1, t["entry"], t["stop"], t["direction"], entry_ts, n)
        ctx["sweep"] = labo_engine.find_pre_entry_sweep(h1, t["entry"], t["stop"], t["direction"], entry_ts, n)
        by_n[str(n)] = ctx
    # SPEC : 5 détections mécaniques de ce que le prix a touché en rentrant dans la zone (présent/absent)
    step = _round_step(t["symbol"])
    sweep3 = (by_n.get("3") or {}).get("sweep") or {}
    zone5 = {
        "sweep": bool(sweep3.get("swept")),
        "round": labo_engine.round_in_zone(t["entry"], t["stop"], step),
        "sr": labo_engine.sr_recent_in_zone(h1, t["entry"], t["stop"], entry_ts, 3),
        "pdhpdl": labo_engine.pdh_pdl_in_zone(h1, t["entry"], t["stop"], entry_ts),
        "oldfvg": labo_engine.old_fvg_in_zone(h1, t["entry"], t["stop"], entry_ts, 60, 12),
    }
    return {"by_n": by_n, "zone5": zone5}


def _save_liq_ctx(tid, data):
    if not data or data.get("error"):
        return False
    conn = db.get_conn()
    try:
        conn.execute("UPDATE trades SET liq_ctx=? WHERE id=?", (json.dumps(data), tid))
        conn.commit()
    finally:
        conn.close()
    return True


@app.post("/api/labo/liquidity/recompute")
def labo_liquidity_recompute(account: Optional[str] = None, source: str = "real"):
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT * FROM trades WHERE kind=? AND status='closed' AND entry IS NOT NULL "
                  "AND stop IS NOT NULL" + clause, [k] + params)
    done = fail = 0
    last_error = None
    for t in trades:
        try:
            r = _liquidity_for_trade(t)
        except Exception as e:
            r = {"error": str(e)}
        if _save_liq_ctx(t["id"], r):
            done += 1
        else:
            fail += 1
            last_error = (r or {}).get("error")
    return {"computed": done, "failed": fail, "total": len(trades), "last_error": last_error}


@app.get("/api/labo/liquidity")
def labo_liquidity(account: Optional[str] = None, mode: str = "PERR_ON", source: str = "real",
                   sweep_max_bars: int = 24):
    """Perf par caractéristique de liquidité (tranches mécaniques en R), par sensibilité N, pour un
    MODE de management donné (R lu depuis trades.management). Lecture seule.

    `sweep_max_bars` = âge max du sweep (en bougies H1) pour compter comme carburant de l'entrée.
    0 = pas de limite (ancien comportement : « un sweep quelque part dans les 30 jours » → vrai
    sur 100% des trades, donc inutile comme filtre). Pur filtrage : aucun recalcul nécessaire."""
    if mode not in ENTRY_MODES:
        mode = "PERR_ON"
    try:
        sweep_max_bars = int(sweep_max_bars)
    except (TypeError, ValueError):
        sweep_max_bars = 24
    sweep_max_bars = None if sweep_max_bars <= 0 else sweep_max_bars
    clause, params = account_clause(account)
    trades = _labo_col_rows(source, "management,liq_ctx,opened_at", clause, params)
    items = [{"management": t["management"], "liq_ctx": t["liq_ctx"], "opened_at": t["opened_at"]}
             for t in trades]
    used, by_n = labo_engine.liq_aggregate(items, mode, LIQ_SWING_NS, sweep_max_bars)
    modes = [{"key": k, "label": ENTRY_MODE_LABELS.get(k, k)} for k in ENTRY_MODES]
    # SPEC : 5 détections « ce que le prix a touché dans la zone » → perf présent vs absent
    z_recs = []
    for it in sorted(items, key=lambda x: (x.get("opened_at") or "")):
        try:
            lc = json.loads(it["liq_ctx"] or "{}")
            mm = _mm_json(it["management"])
        except Exception:
            continue
        z = lc.get("zone5")
        rv = (mm.get(mode) or {}).get("r")
        if not z or rv in (None, ""):
            continue
        try:
            z_recs.append((z, float(rv)))
        except (TypeError, ValueError):
            pass
    z_all = [r for _, r in z_recs]

    def z_axis(key, label):
        pres = [r for z, r in z_recs if z.get(key)]
        abse = [r for z, r in z_recs if not z.get(key)]

        def line(lab, seq):
            fv = labo_engine.filter_value(seq, z_all)
            wins = len([x for x in seq if x > 0])
            return {"label": lab, "n": fv["n"], "skipped": fv["skipped"], "r": fv["r_filtered"],
                    "dd": fv["dd_filtered"], "wr": round(100 * wins / len(seq)) if seq else 0,
                    "avg": round(sum(seq) / len(seq), 2) if seq else 0}
        return {"key": key, "label": label,
                "rows": [line("Présent", pres), line("Absent", abse)]}
    zone5 = [z_axis("sweep", "Liquidité balayée avant l'entrée"),
             z_axis("round", "Niveau de prix rond dans la zone"),
             z_axis("sr", "Support/résistance récent au même prix"),
             z_axis("pdhpdl", "PDH/PDL (haut/bas de la veille)"),
             z_axis("oldfvg", "FVG plus ancienne non comblée")]
    return {"used": used, "total_closed": len(trades), "mode": mode, "modes": modes,
            "ns": LIQ_SWING_NS, "by_n": by_n, "zone5": zone5, "zone5_n": len(z_recs),
            "sweep_max_bars": sweep_max_bars, "sweep_bars_options": LIQ_SWEEP_BARS}


RENFORT_TRIGGERS = [("ifvg5", "IFVG M5"), ("ifvg3", "IFVG M3"), ("eng5", "Englobante M5"),
                    ("fvg5", "FVG M5"), ("retest", "Retour au point d'entrée")]


def _renfort_for_trade(t):
    """RENFORT (pyramidage) : cherche un rebond IFVG PENDANT le trade (M5). Si présent, mesure
    l'apport d'un AJOUT qui SUIT chaque mode de management (même cible/clôture que le mode de base,
    R sur le risque de l'ajout), pour DEUX variantes de stop : (A) sous l'IFVG (2 pips), (B) au stop
    de base du trade. Marche aussi en backtest (pas de sortie réelle requise). Lecture seule."""
    if not t["entry"] or not t["stop"] or t["status"] != "closed" or t["result_r"] is None:
        return {"error": "Trade clôturé avec entrée/stop/résultat requis."}
    ctx = _m1_for_trade(t, with_news=False)
    if ctx.get("error"):
        return ctx
    candles, entry_ts = ctx["candles"], ctx["entry_ts"]
    # mêmes news que le mode de base (prospectif → sinon couleur) : l'ajout se coupe aux MÊMES instants
    pnews = _prospective_news_paris(t["symbol"], t["opened_at"])
    news = pnews if pnews is not None else (ctx.get("news") or [])
    is_bt = (t["kind"] == "backtest")
    tp = t["take_profit"] if "take_profit" in t.keys() else None
    risk = abs(t["entry"] - t["stop"]) or 1e-9
    sign = -1 if t["direction"] == "short" else 1
    # Vie de la POSITION de base = de l'entrée à la 1re résolution (TP ou stop touché). Un rebond
    # APRÈS ça = pas de position à renforcer (bug corrigé 2026-07-30 : sans cette borne, on ajoutait
    # sur des trades déjà fermés). La FVG peut se former avant l'entrée, seule la bougie de rebond
    # est bornée.
    base_res_ts = None
    for c in candles:
        if c["t"] < entry_ts:
            continue
        stopped = (c["l"] <= t["stop"]) if sign > 0 else (c["h"] >= t["stop"])
        tphit = tp is not None and ((c["h"] >= tp) if sign > 0 else (c["l"] <= tp))
        if stopped or tphit:
            base_res_ts = c["t"]
            break
    buf = 2 * _pip_size(t["symbol"])
    agg5 = labo_engine.aggregate_candles(candles, 5)
    agg3 = labo_engine.aggregate_candles(candles, 3)

    def add_modes(add_entry, add_stop, reb_ts):
        if add_stop == add_entry:
            return {}
        return mm_compute.compute_add_modes(
            t["entry"], t["stop"], t["direction"], t["opened_at"], candles, news, entry_ts,
            add_entry, add_stop, reb_ts, take_profit=tp, is_backtest=is_bt)

    def in_life(ts):        # rebond valable seulement pendant la vie de la position (entrée→TP/SL)
        return ts is not None and ts > entry_ts and (base_res_ts is None or ts <= base_res_ts)

    def build(add_entry, sl_creux, reb_ts):
        return {"has_add": True, "reb_ts": reb_ts, "add_entry": round(add_entry, 6),
                "sl_ifvg": round(sl_creux, 6) if sl_creux is not None else None,
                "sl_base": round(t["stop"], 6),
                "add_ifvg": add_modes(add_entry, sl_creux, reb_ts) if sl_creux is not None else {},
                "add_base": add_modes(add_entry, t["stop"], reb_ts)}

    triggers = {}
    # IFVG (M5, M3) : SL « sous le creux » = sous la zone IFVG
    for key, agg in (("ifvg5", agg5), ("ifvg3", agg3)):
        reb = labo_engine.find_ifvg_rebound(agg, t["direction"], min_size=0.1 * risk,
                                            after_ts=entry_ts, before_ts=base_res_ts)
        if reb and in_life(reb["t"]):
            slc = reb["zone"][0] - buf if sign > 0 else reb["zone"][1] + buf
            triggers[key] = build(reb["price"], slc, reb["t"])
    # Englobante / FVG dans la zone, formée PENDANT le trade : SL sous le creux du déclencheur
    for key, trig in (("eng5", labo_engine.find_engulfing_in_zone(agg5, t["entry"], t["stop"], t["direction"], entry_ts=entry_ts)),
                      ("fvg5", labo_engine.find_fvg_rejection_in_zone(agg5, t["entry"], t["stop"], t["direction"], 0.1 * risk, entry_ts=entry_ts))):
        if trig and in_life(trig["t"] + 5 * 60):
            reb_ts = trig["t"] + 5 * 60
            slc = trig["ret_extreme"] - buf if sign > 0 else trig["ret_extreme"] + buf
            triggers[key] = build(trig["price"], slc, reb_ts)
    # Retour au point d'entrée (2e pénétration) : SL au stop de base uniquement
    rt = labo_engine.find_retest_reentry(candles, t["entry"], t["stop"], tp, t["direction"], entry_ts, 0.3)
    if in_life(rt):
        triggers["retest"] = build(t["entry"], None, rt)

    return {"has_add": bool(triggers), "triggers": triggers}


def _save_renfort_bt(tid, data):
    if not data or data.get("error"):
        return False
    conn = db.get_conn()
    try:
        conn.execute("UPDATE trades SET renfort_bt=? WHERE id=?", (json.dumps(data), tid))
        conn.commit()
    finally:
        conn.close()
    return True


# ----------------- Labo : liquidité v2 — niveaux NOMMÉS -----------------
# La v1 (swings fractals H1 sur 30 j) est conservée telle quelle. Ici on ne regarde que les niveaux
# que Tim voit vraiment à l'œil : haut/bas de la veille, de la semaine, de l'Asie, + equal H/L.
# Détection en M15 : une bougie H1 avale un grab intraday.
LIQ2_TF = 15                 # UT de lecture des balayages


LIQ2_DAYS = 14               # historique : il faut la semaine précédente complète (PWH/PWL)


LIQ2_EQ_N = 3                # sensibilité des swings pour les equal highs/lows


LIQ2_EQ_TOL_R = 0.1          # « même prix » = écart ≤ 10% de ta distance au stop


LIQ2_FRESH_BARS = [4, 8, 16, 32, 0]     # fraîcheur proposée (bougies M15) ; 0 = sans limite


def _liq2_levels(t, m15, entry_ts):
    """Les niveaux NOMMÉS visibles au moment d'entrer, en heure locale (même convention que le
    reste de l'app). Renvoie {nom: {price, side}} — side = le côté où dort la liquidité."""
    try:
        opened = datetime.fromisoformat(t["opened_at"])
    except (ValueError, TypeError):
        return {}
    day0 = opened.replace(hour=0, minute=0, second=0, microsecond=0)
    ts = lambda d: int(d.timestamp())
    out = {}
    # Asie du jour (0h→8h) : seulement si l'entrée est APRÈS 8h, sinon le range n'est pas fini
    if opened.hour >= 8:
        a = labo_engine.range_hl(m15, ts(day0), ts(day0 + timedelta(hours=8)))
        if a:
            out["Asia H"] = {"price": a["high"], "side": "high"}
            out["Asia L"] = {"price": a["low"], "side": "low"}
    # Veille : on remonte jusqu'à 5 jours pour sauter le week-end
    for back in range(1, 6):
        d = day0 - timedelta(days=back)
        p = labo_engine.range_hl(m15, ts(d), ts(d + timedelta(days=1)))
        if p:
            out["PDH"] = {"price": p["high"], "side": "high"}
            out["PDL"] = {"price": p["low"], "side": "low"}
            break
    # Semaine précédente (lundi→dimanche de la semaine d'avant)
    week0 = day0 - timedelta(days=day0.weekday())
    w = labo_engine.range_hl(m15, ts(week0 - timedelta(days=7)), ts(week0))
    if w:
        out["PWH"] = {"price": w["high"], "side": "high"}
        out["PWL"] = {"price": w["low"], "side": "low"}
    return out


def _liq2_for_trade(t):
    """Liquidité v2 : balayages de niveaux nommés avant l'entrée + distances (aimant/menace) +
    equal highs/lows. Tout est EX-ANTE (connu au moment d'entrer)."""
    if not t["entry"] or not t["stop"]:
        return {"error": "entrée/stop requis"}
    m = _m1_for_trade(t, with_news=False, days_before=LIQ2_DAYS)
    if not m or m.get("error"):
        return {"error": (m or {}).get("error", "pas de bougies")}
    entry_ts = m.get("entry_ts")
    if entry_ts is None:
        return {"error": "date d'entrée illisible"}
    m15 = labo_engine.aggregate_candles(m["candles"], LIQ2_TF)
    entry, stop = t["entry"], t["stop"]
    risk = abs(entry - stop) or 1e-9
    long_ = t["direction"] != "short"
    levels = _liq2_levels(t, m15, entry_ts)

    out = {"source": m.get("source", "mt5"), "levels": {}, "sweeps": {}}
    for name, lv in levels.items():
        dist_r = round(((lv["price"] - entry) if long_ else (entry - lv["price"])) / risk, 2)
        # devant = dans mon sens (aimant) ; derrière = contre moi (menace)
        out["levels"][name] = {"price": lv["price"], "dist_r": dist_r, "side": lv["side"]}
        sw = labo_engine.level_sweep(m15, lv["price"], lv["side"],
                                     entry_ts - LIQ2_DAYS * 24 * 3600, entry_ts, risk)
        if sw:
            out["sweeps"][name] = sw
    # equal highs/lows : le pool que tout le monde voit
    eq = labo_engine.detect_equal_levels(m15, LIQ2_EQ_N, LIQ2_EQ_TOL_R * risk)
    front = eq["highs"] if long_ else eq["lows"]
    behind = eq["lows"] if long_ else eq["highs"]
    # devant = au-delà de l'entrée dans mon sens ; derrière = au-delà du stop (contre moi)
    cand_f = [e for e in front if (e["price"] > entry if long_ else e["price"] < entry)]
    cand_b = [e for e in behind if (e["price"] < stop if long_ else e["price"] > stop)]
    if cand_f:
        best = min(cand_f, key=lambda e: abs(e["price"] - entry))
        out["eq_front"] = {"dist_r": round(abs(best["price"] - entry) / risk, 2), "count": best["count"]}
    if cand_b:
        best = min(cand_b, key=lambda e: abs(e["price"] - stop))
        out["eq_behind"] = {"dist_r": round(abs(best["price"] - stop) / risk, 2), "count": best["count"]}
    return out


def _save_liq2_ctx(tid, data):
    if not data or data.get("error"):
        return False
    conn = db.get_conn()
    try:
        conn.execute("UPDATE trades SET liq2_ctx=? WHERE id=?", (json.dumps(data), tid))
        conn.commit()
    finally:
        conn.close()
    return True


@app.post("/api/labo/liquidity2/recompute")
def labo_liquidity2_recompute(account: Optional[str] = None, source: str = "real"):
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT * FROM trades WHERE kind=? AND status='closed' AND entry IS NOT NULL "
                  "AND stop IS NOT NULL" + clause, [k] + params)
    done = fail = 0
    last_error = None
    for t in trades:
        try:
            r = _liq2_for_trade(t)
        except Exception as e:
            r = {"error": str(e)}
        if _save_liq2_ctx(t["id"], r):
            done += 1
        else:
            fail += 1
            last_error = (r or {}).get("error")
    return {"computed": done, "failed": fail, "total": len(trades), "last_error": last_error}


LIQ2_NAMES = ["PDH", "PDL", "PWH", "PWL", "Asia H", "Asia L"]


@app.get("/api/labo/liquidity2")
def labo_liquidity2(account: Optional[str] = None, mode: str = "PERR_ON", source: str = "real",
                    fresh_bars: int = 8):
    """Perf selon les niveaux NOMMÉS balayés avant l'entrée + distances. Lecture seule.
    `fresh_bars` = âge max du balayage en bougies M15 (8 = 2h) ; 0 = sans limite."""
    if mode not in ENTRY_MODES:
        mode = "PERR_ON"
    try:
        fresh_bars = int(fresh_bars)
    except (TypeError, ValueError):
        fresh_bars = 8
    fresh = None if fresh_bars <= 0 else fresh_bars
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT id,symbol,opened_at,liq2_ctx,management FROM trades WHERE kind=? "
                  "AND status='closed'" + clause, [k] + params)
    trades = sorted(trades, key=lambda t: (t["opened_at"] or ""))
    recs = []
    for t in trades:
        try:
            ctx = json.loads(t["liq2_ctx"] or "{}")
            mm = _mm_json(t["management"])
        except Exception:
            continue
        if not ctx or ctx.get("error"):
            continue
        rv = (mm.get(mode) or {}).get("r")
        try:
            r = float(rv) if rv not in (None, "") else None
        except (TypeError, ValueError):
            r = None
        if r is None:
            continue
        recs.append({"ctx": ctx, "r": r, "id": t["id"], "symbol": t["symbol"]})
    all_seq = [x["r"] for x in recs]

    def swept_fresh(ctx, name):
        s = (ctx.get("sweeps") or {}).get(name)
        if not s or not s.get("recovered"):
            return False
        return fresh is None or (s.get("bars_since") is not None and s["bars_since"] <= fresh)

    def group(label, keyfn, order=None):
        cats = {}
        for x in recs:
            c = keyfn(x["ctx"])
            if c is None:
                continue
            cats.setdefault(c, []).append(x["r"])
        out = []
        for c, seq in cats.items():
            fv = labo_engine.filter_value(seq, all_seq)
            wins = len([v for v in seq if v > 0])
            out.append({"label": c, "n": fv["n"], "skipped": fv["skipped"],
                        "r": fv["r_filtered"], "dd": fv["dd_filtered"],
                        "wr": round(100 * wins / len(seq)) if seq else 0,
                        "avg": round(sum(seq) / len(seq), 2) if seq else 0})
        out.sort(key=lambda z: (order.index(z["label"]) if order and z["label"] in order else 99, -z["r"]))
        return {"label": label, "rows": out}

    def which_swept(ctx):
        hits = [n for n in LIQ2_NAMES if swept_fresh(ctx, n)]
        return " + ".join(hits) if len(hits) <= 2 else "Plusieurs niveaux"

    def dist_band(v):
        if v is None:
            return "Aucun"
        if v <= 1:
            return "≤ 1R"
        if v <= 2:
            return "1–2R"
        if v <= 3:
            return "2–3R"
        return "> 3R"

    def nearest_front(ctx):
        """Le plus proche niveau nommé DEVANT (aimant) : il tire le prix vers ma cible."""
        ds = [l["dist_r"] for l in (ctx.get("levels") or {}).values() if l["dist_r"] > 0]
        return dist_band(min(ds) if ds else None)

    def nearest_behind(ctx):
        """Le plus proche niveau nommé DERRIÈRE (menace) : le marché peut aller le chercher."""
        ds = [-l["dist_r"] for l in (ctx.get("levels") or {}).values() if l["dist_r"] < 0]
        return dist_band(min(ds) if ds else None)

    return {
        "used": len(recs), "total_closed": len(trades), "mode": mode,
        "fresh_bars": fresh_bars, "fresh_options": LIQ2_FRESH_BARS,
        "modes": [{"key": m, "label": ENTRY_MODE_LABELS[m]} for m in ENTRY_MODES],
        "axes": [
            group("Niveau nommé balayé avant l'entrée", lambda c: which_swept(c) or "Aucun"),
            group("Aimant nommé le plus proche (devant)", nearest_front,
                  ["≤ 1R", "1–2R", "2–3R", "> 3R", "Aucun"]),
            group("Menace nommée la plus proche (derrière)", nearest_behind,
                  ["≤ 1R", "1–2R", "2–3R", "> 3R", "Aucun"]),
            group("Equal highs/lows devant", lambda c: dist_band((c.get("eq_front") or {}).get("dist_r")),
                  ["≤ 1R", "1–2R", "2–3R", "> 3R", "Aucun"]),
            group("Equal highs/lows derrière le stop", lambda c: dist_band((c.get("eq_behind") or {}).get("dist_r")),
                  ["≤ 1R", "1–2R", "2–3R", "> 3R", "Aucun"]),
        ],
        "all": {"n": len(all_seq), "r": round(sum(all_seq), 1), "dd": labo_engine.max_drawdown(all_seq),
                "wr": round(100 * len([x for x in all_seq if x > 0]) / len(all_seq)) if all_seq else 0},
        "items": [{"id": x["id"], "symbol": x["symbol"], "r": x["r"],
                   "swept": which_swept(x["ctx"]) or "Aucun",
                   "levels": x["ctx"].get("levels") or {}} for x in recs],
    }


# ----------------- Matrice de réactivité news × paire (référence, fichier séparé) -----------------
# Construite en local par scripts/build_news_reactivity.py → data/news_reactivity.db. Répond à
# « pour CETTE paire, quelles annonces la bougent vraiment » — verdict fermer/pas fermer basé sur
# le mouvement MESURÉ, pas la couleur. Absente tant que Tim n'a pas lancé le build → 404 propre.
def _reactivity_db():
    import os as _os
    p = _os.path.join(db.DATA_DIR, "news_reactivity.db")
    return p if _os.path.exists(p) else None


@app.get("/api/news-reactivity")
def news_reactivity(pair: str = "", loud_atr: float = 0.8, min_n: int = 20):
    """Toutes les annonces mesurées pour une paire (ou ses 2 devises + USD), classées par impact
    réel. `loud_atr` = seuil ATR au-delà duquel on juge « à fermer ». `min_n` = seuil de confiance.
    Lecture seule d'un fichier séparé ; ne touche jamais cockpit.db."""
    dbp = _reactivity_db()
    if not dbp:
        raise HTTPException(404, "Matrice non construite. Lance scripts/build_news_reactivity.py.")
    import sqlite3 as _sq
    conn = _sq.connect(f"file:{dbp}?mode=ro", uri=True)
    conn.row_factory = _sq.Row
    try:
        if pair:
            rows_ = conn.execute("SELECT * FROM news_reactivity WHERE pair=? ORDER BY move_atr_med DESC",
                                 (pair.upper(),)).fetchall()
        else:
            rows_ = conn.execute("SELECT * FROM news_reactivity ORDER BY move_atr_med DESC LIMIT 500").fetchall()
        meta = {"titles": conn.execute("SELECT COUNT(*) c FROM build_log").fetchone()["c"],
                "cells": conn.execute("SELECT COUNT(*) c FROM news_reactivity").fetchone()["c"]}
    finally:
        conn.close()

    def tier(n):
        return "solide" if n >= 50 else ("indicatif" if n >= min_n else "faible")

    items = []
    for r in rows_:
        atr = r["move_atr_med"]
        items.append({
            "currency": r["currency"], "title": r["title"], "pair": r["pair"],
            "impact": r["impact"], "stars": r["stars"], "n": r["n"],
            "move_pips": r["move_pips_med"], "move_atr": atr, "spike": r["spike_med"],
            "calm_rate": r["calm_rate"], "loud_rate": r["loud_rate"],
            "close": bool(atr is not None and atr >= loud_atr),
            "tier": tier(r["n"]),
            # surprise = la couleur et la réalité se contredisent
            "surprise": _react_surprise(r["impact"], r["stars"], atr),
        })
    return {"pair": pair.upper(), "loud_atr": loud_atr, "min_n": min_n, "meta": meta, "items": items}


def _react_surprise(impact, stars, atr):
    if atr is None:
        return None
    strong = impact == "high" or (stars or 0) >= 3
    if strong and atr < 0.4:
        return "rouge-calme"          # étiquetée forte mais ne bouge pas
    if (not strong) and atr >= 0.8:
        return "jaune-bruyante"        # étiquetée faible mais bouge
    return None


# ----------------- ONGLET DANGER NEWS (matrice corrigée news_danger.db) -----------------
# Profil de danger 2 dimensions (spike 30min + retournement ~4h = durée de trade de Tim), fuseaux
# corrigés. Seuils calibrés avec Tim (2026-07-19). news_danger.db = fichier séparé, lecture seule.
DGR_SPIKE_LVL = 1.8      # seuil ATR majoré (1,5 +20%)


DGR_SPIKE_P = 0.10       # couper si P(amplitude ≥ lvl) ≥ 10%


DGR_REV_THR = 0.5        # retournement « léger » (ATR) sur 4h


DGR_REV_P = 0.45         # couper si P(retournement ≥ thr) ≥ 45%


def _danger_db():
    import os as _os
    p = _os.path.join(db.DATA_DIR, "news_danger.db")
    return p if _os.path.exists(p) else None


def _pge(vals, thr):
    vals = [v for v in vals if v is not None]
    return round(sum(1 for v in vals if v >= thr) / len(vals), 3) if vals else None


# --- Rapprochement tolérant des noms de news (calendrier live ↔ matrice de danger) ---
# Le calendrier live nomme parfois façon Investing (« New Home Sales (May) », « German CPI (MoM) »,
# « S&P Global … PMI », « 10-Year Note Auction ») alors que la matrice (export FF de Tim) dit
# « New Home Sales », « German CPI m/m », « Flash … PMI », « 10-y Bond Auction ». On normalise pour
# les rapprocher, SANS JAMAIS confondre deux news distinctes : m/m ≠ y/y ≠ q/q, Prelim ≠ Final restent
# séparés. Aucun rapprochement « flou » (celui-ci avait produit Allemagne→France) — que du déterministe.
_DGR_NORM_CACHE = {}   # dbpath -> (mtime, {(devise, titre_normalisé): titre_réel})


def _norm_news_title(t):
    import re
    s = (t or "").lower()
    s = re.sub(r"\(\s*m\s*/?\s*o\s*/?\s*m\s*\)", " m/m ", s)      # (MoM) -> m/m
    s = re.sub(r"\(\s*q\s*/?\s*o\s*/?\s*q\s*\)", " q/q ", s)      # (QoQ) -> q/q
    s = re.sub(r"\(\s*y\s*/?\s*o\s*/?\s*y\s*\)", " y/y ", s)      # (YoY) -> y/y
    kind = next((k for k in ("prelim", "final", "flash", "advance") if k in s), "")  # garder Prelim≠Final même en (parenthèses)
    s = re.sub(r"\([^)]*\)", " ", s)                              # (Jun),(Q1),(2024)... = période -> jetée
    s = s.replace("s&p global", "flash")                         # synonyme vérifié (même release)
    s = re.sub(r"(\d+)\s*-?\s*year\s+(?:note|bond)\s+auction", r"\1-y bond auction", s)
    s = s.replace("m/m", "mm").replace("y/y", "yy").replace("q/q", "qq")   # garde la fréquence distincte
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if kind and kind not in s.split():                           # ré-injecte Prelim/Final/Flash si jeté par le strip
        s = (s + " " + kind).strip()
    return s


def _danger_norm_index(conn, dbp):
    """Index {(devise, titre normalisé): titre réel} de la matrice, caché par mtime du fichier."""
    import os as _os
    try:
        mt = _os.path.getmtime(dbp)
    except OSError:
        mt = 0
    c = _DGR_NORM_CACHE.get(dbp)
    if c and c[0] == mt:
        return c[1]
    idx = {}
    for cur, title in conn.execute("SELECT DISTINCT currency,title FROM news_danger"):
        idx.setdefault((cur, _norm_news_title(title)), title)
    _DGR_NORM_CACHE[dbp] = (mt, idx)
    return idx


def _danger_lookup(conn, cur, title, pair):
    """Distributions brutes (amplitude + retournement) d'une cellule news_danger, ou None.
    Match EXACT d'abord, puis rapprochement tolérant des noms (normalisation déterministe). Le front
    calcule les verdicts au curseur (mêmes réglages que l'explorateur)."""
    if not conn:
        return None
    import json as _json
    r = conn.execute("SELECT n,amp30_med,raw FROM news_danger WHERE currency=? AND title=? AND pair=?",
                     (cur, title, pair)).fetchone()
    if not r:
        dbp = _danger_db()
        alt = _danger_norm_index(conn, dbp).get((cur, _norm_news_title(title))) if dbp else None
        if alt and alt != title:
            r = conn.execute("SELECT n,amp30_med,raw FROM news_danger WHERE currency=? AND title=? AND pair=?",
                             (cur, alt, pair)).fetchone()
        if not r:
            return None
    try:
        raw = _json.loads(r["raw"])
    except Exception:
        raw = {}
    a = lambda k: [round(v, 2) for v in (raw.get(k) or []) if v is not None]
    return {"n": r["n"], "med": r["amp30_med"], "a": a("amp30"), "r2": a("rev2h"), "r4": a("rev4h")}


def _atr_h1_from_candles(candles):
    """ATR14 H1 approx. depuis des bougies M1 (bucket par heure sur l'échelle 't')."""
    buck, order = {}, []
    for c in candles:
        k = int(c["t"]) // 3600
        b = buck.get(k)
        if b is None:
            buck[k] = [c["h"], c["l"], c["c"]]; order.append(k)
        else:
            b[0] = max(b[0], c["h"]); b[1] = min(b[1], c["l"]); b[2] = c["c"]
    trs, prev = [], None
    for k in order:
        h, l, cl = buck[k]
        if prev is not None:
            trs.append(max(h - l, abs(h - prev), abs(l - prev)))
        prev = cl
    return (sum(trs[-14:]) / min(14, len(trs))) if trs else None


def _news_amp_rev(candles, sc, atr):
    """(amplitude 30 min ÷ ATR, retournement 4h signé ÷ ATR) d'une news à l'instant bougie `sc`."""
    if not atr:
        return 0.0, 0.0
    ref = pre = None
    for c in candles:
        if c["t"] < sc:
            ref = c["c"]
        if c["t"] < sc - 3600:
            pre = c["c"]
    post30 = [c for c in candles if sc <= c["t"] < sc + 1800]
    amp = (max(c["h"] for c in post30) - min(c["l"] for c in post30)) / atr if len(post30) >= 3 else 0.0
    rev = 0.0
    post4 = [c for c in candles if sc <= c["t"] <= sc + 4 * 3600]
    if len(post4) >= 3 and ref is not None and pre is not None:
        sgn = (ref > pre) - (ref < pre)
        if sgn:
            rev = -sgn * (post4[-1]["c"] - ref) / atr
    return amp, rev


@app.get("/api/labo/news-sweep")
def news_sweep(source: str = "real", rev: float = 0.0):
    """Rentabilité selon le seuil ATR de coupe des news : rejoue chaque trade en ne coupant 10 min
    avant une news QUE si elle bouge ≥ seuil (amplitude mesurée) OU (si `rev`>0) si elle retourne
    ≥ `rev` ATR. Agrège le R des modes. Le pic = seuil optimal. Lecture seule."""
    k = labo_kind(source)
    THRS = [0.0, 0.5, 0.8, 1.0, 1.3, 1.5, 1.8, 2.0, 2.5, 3.0]
    MODES = ["1RR_ON", "2RR_ON", "3RR_ON", "PERR_ON"]
    agg = {m: [0.0] * len(THRS) for m in MODES}
    n_trades = n_news_trades = 0
    trs = rows("SELECT * FROM trades WHERE kind=? AND status='closed' "
               "AND entry IS NOT NULL AND stop IS NOT NULL", (k,))
    is_bt = (k == "backtest")
    for t in trs:
        ctx = _m1_for_trade(t, with_news=False)     # les news histdata sont vides → source dédiée ci-dessous
        if not ctx or ctx.get("error") or not ctx.get("candles"):
            continue
        candles = ctx["candles"]
        entry_ts, exit_ts = ctx.get("entry_ts"), ctx.get("exit_ts")
        if entry_ts is None:
            continue
        try:
            opened = datetime.fromisoformat(t["opened_at"])
        except (ValueError, TypeError):
            continue
        # News fortes candidates (couleur) sur la période de tenue — _hist_m1 ne les attache pas ;
        # on les lit depuis economic_events (heures corrigées) via _strong_news_paris.
        end_dt = opened + timedelta(days=8 if is_bt else 2)
        news = _strong_news_paris(t["symbol"], t["opened_at"], end_dt)
        # Backtest = 100% théorique : pas de sortie réelle (comme _mm_for_trade) → PERR_ON vise le TP.
        ex_iso, ex_px, ex_ts = (None, None, None) if is_bt else (t["closed_at"], t["exit"], exit_ts)
        n_trades += 1
        atr = _atr_h1_from_candles(candles)
        amps, revs = [], []
        for nd in news:
            sc = int(entry_ts + (nd - opened).total_seconds())
            a, rv = _news_amp_rev(candles, sc, atr)
            amps.append(a); revs.append(rv)
        if any(a > 0 for a in amps):
            n_news_trades += 1
        for i, T in enumerate(THRS):
            # on coupe une news si son amplitude ≥ seuil OU (option) son retournement ≥ rev
            fnews = [news[j] for j in range(len(news))
                     if amps[j] >= T or (rev > 0 and revs[j] >= rev)]
            res = mm_compute.compute_mm(t["entry"], t["stop"], t["direction"], t["opened_at"],
                                        ex_iso, ex_px, candles, fnews, entry_ts, ex_ts,
                                        take_profit=t["take_profit"], is_backtest=is_bt)
            mm = res.get("management", {})
            for m in MODES:
                r = (mm.get(m) or {}).get("r")
                if r is not None:
                    agg[m][i] += r
    for m in MODES:
        agg[m] = [round(x, 2) for x in agg[m]]
    return {"thresholds": THRS, "modes": agg, "n_trades": n_trades, "n_news_trades": n_news_trades,
            "rev": rev}


@app.get("/api/stats/mm-atr")
def stats_mm_atr(thr: float = 1.5, account: Optional[str] = None, source: str = "real"):
    """Comparateur MM recalculé avec la coupe news basée sur l'ATR RÉEL : on ne ferme 10 min avant
    une news QUE si elle bouge ≥ `thr` ATR (au lieu de couper sur la couleur). Même structure que
    /api/stats/mm → alimente renderMMCompare. Lecture seule."""
    k = labo_kind(source)
    MODES = [("1RR", "1RR"), ("2RR", "2RR"), ("3RR", "3RR"), ("PERR", "PE RR"),
             ("1RR_ON", "1RR ON"), ("2RR_ON", "2RR ON"), ("3RR_ON", "3RR ON"), ("PERR_ON", "PE ON")]
    acc = {key: {"total": 0.0, "n": 0, "wins": 0} for key, _ in MODES}
    trs = rows("SELECT * FROM trades WHERE kind=? AND status='closed' "
               "AND entry IS NOT NULL AND stop IS NOT NULL", (k,))
    is_bt = (k == "backtest")
    for t in trs:
        ctx = _m1_for_trade(t, with_news=False)     # news histdata vides → source dédiée ci-dessous
        if not ctx or ctx.get("error") or not ctx.get("candles"):
            continue
        candles = ctx["candles"]
        entry_ts, exit_ts = ctx.get("entry_ts"), ctx.get("exit_ts")
        if entry_ts is None:
            continue
        try:
            opened = datetime.fromisoformat(t["opened_at"])
        except (ValueError, TypeError):
            continue
        end_dt = opened + timedelta(days=8 if is_bt else 2)
        news = _strong_news_paris(t["symbol"], t["opened_at"], end_dt)
        ex_iso, ex_px, ex_ts = (None, None, None) if is_bt else (t["closed_at"], t["exit"], exit_ts)
        atr = _atr_h1_from_candles(candles)
        amps = [_news_amp_rev(candles, int(entry_ts + (nd - opened).total_seconds()), atr)[0] for nd in news]
        fnews = [news[j] for j in range(len(news)) if amps[j] >= thr]
        mm = mm_compute.compute_mm(t["entry"], t["stop"], t["direction"], t["opened_at"],
                                   ex_iso, ex_px, candles, fnews, entry_ts, ex_ts,
                                   take_profit=t["take_profit"], is_backtest=is_bt).get("management", {})
        for key, _ in MODES:
            r = (mm.get(key) or {}).get("r")
            if r is not None:
                acc[key]["total"] += r; acc[key]["n"] += 1
                if r > 0:
                    acc[key]["wins"] += 1
    out = []
    for key, label in MODES:
        a = acc[key]
        out.append({"key": key, "label": label, "total": round(a["total"], 2), "n": a["n"],
                    "winrate": round(100 * a["wins"] / a["n"]) if a["n"] else 0,
                    "avg": round(a["total"] / a["n"], 2) if a["n"] else 0})
    return out


def _dgr_cut(dgr, spike_lvl, spike_p, rev_thr, rev_p, unknown_cut):
    """Verdict PROSPECTIF « faut-il couper avant cette news » depuis son profil de danger historique
    (mêmes distributions/seuils que l'onglet Danger news). Coupe si la queue amplitude OU le
    retournement dépasse sa proba. `dgr`=None (news absente de la matrice) → défaut `unknown_cut`."""
    if not dgr:
        return bool(unknown_cut)
    ps = _pge(dgr.get("a") or [], spike_lvl)
    pr = _pge(dgr.get("r4") or [], rev_thr)
    return (ps is not None and ps >= spike_p) or (pr is not None and pr >= rev_p)


def _prospective_news_paris(symbol, opened_iso, spike_lvl=DGR_SPIKE_LVL, spike_p=DGR_SPIKE_P,
                            rev_thr=DGR_REV_THR, rev_p=DGR_REV_P, unknown_cut=1):
    """News fortes (paire+USD, APRÈS l'entrée) que le profil de danger PROSPECTIF classe « à couper »
    (news_danger.db). Renvoie une liste de datetimes Paris triés, ou None si la matrice danger n'existe
    pas (→ le caller retombe sur la coupe couleur d'origine). Source news = _news_window (titres alignés
    sur news_danger.db, marche rétroactivement). SOURCE DE VÉRITÉ unique : sert AU MOTEUR
    (_mm_for_trade → stocké + auto-import) ET au comparateur /api/stats/mm-danger → mêmes chiffres."""
    dbp = _danger_db()
    if not dbp:
        return None
    import sqlite3 as _sq
    pair = (symbol or "").upper()
    nw = _news_window_clean(symbol, opened_iso, days=NEWS_WINDOW_DAYS)
    conn = _sq.connect(f"file:{dbp}?mode=ro", uri=True)
    conn.row_factory = _sq.Row
    out = []
    try:
        for nrow in nw["list"]:
            if nrow["delta_min"] < 0:
                continue
            dgr = _danger_lookup(conn, nrow["currency"], nrow["title"], pair)
            if _dgr_cut(dgr, spike_lvl, spike_p, rev_thr, rev_p, unknown_cut):
                try:
                    out.append(datetime.fromisoformat(nrow["dt"]))
                except (ValueError, TypeError):
                    pass
    finally:
        conn.close()
    out.sort()
    return out


@app.get("/api/stats/mm-danger")
def stats_mm_danger(spike_lvl: float = DGR_SPIKE_LVL, spike_p: float = DGR_SPIKE_P,
                    rev_thr: float = DGR_REV_THR, rev_p: float = DGR_REV_P,
                    unknown_cut: int = 1, account: Optional[str] = None, source: str = "real"):
    """Comparateur MM recalculé avec la coupe news PROSPECTIVE : on ne ferme 10 min avant une news
    QUE si son profil de danger HISTORIQUE (news_danger.db, P(amplitude≥spike_lvl)≥spike_p OU
    P(retournement≥rev_thr)≥rev_p sur cette paire) la classe dangereuse — reproductible en LIVE,
    contrairement à /api/stats/mm-atr qui utilise le mouvement RÉEL du jour (hindsight). Même
    structure que /api/stats/mm → alimente renderMMCompare. Lecture seule, n'écrase rien."""
    if not _danger_db():
        raise HTTPException(404, "Matrice danger non construite (lance build_news_danger.py).")
    k = labo_kind(source)
    MODES = [("1RR", "1RR"), ("2RR", "2RR"), ("3RR", "3RR"), ("PERR", "PE RR"),
             ("1RR_ON", "1RR ON"), ("2RR_ON", "2RR ON"), ("3RR_ON", "3RR ON"), ("PERR_ON", "PE ON")]
    acc = {key: {"total": 0.0, "n": 0, "wins": 0} for key, _ in MODES}
    trs = rows("SELECT * FROM trades WHERE kind=? AND status='closed' "
               "AND entry IS NOT NULL AND stop IS NOT NULL", (k,))
    for t in trs:
        ctx = _m1_for_trade(t)
        if not ctx or ctx.get("error") or not ctx.get("candles"):
            continue
        entry_ts, exit_ts = ctx.get("entry_ts"), ctx.get("exit_ts")
        if entry_ts is None:
            continue
        fnews = _prospective_news_paris(t["symbol"], t["opened_at"], spike_lvl, spike_p,
                                        rev_thr, rev_p, unknown_cut) or []
        mm = mm_compute.compute_mm(t["entry"], t["stop"], t["direction"], t["opened_at"],
                                   t["closed_at"], t["exit"], ctx["candles"], fnews,
                                   entry_ts, exit_ts).get("management", {})
        for key, _ in MODES:
            r = (mm.get(key) or {}).get("r")
            if r is not None:
                acc[key]["total"] += r; acc[key]["n"] += 1
                if r > 0:
                    acc[key]["wins"] += 1
    out = []
    for key, label in MODES:
        a = acc[key]
        out.append({"key": key, "label": label, "total": round(a["total"], 2), "n": a["n"],
                    "winrate": round(100 * a["wins"] / a["n"]) if a["n"] else 0,
                    "avg": round(a["total"] / a["n"], 2) if a["n"] else 0})
    return out


# ----------------- Labo : impact RÉEL des annonces éco -----------------
# Question de Tim : une annonce USD « rouge » / 3★ ne bouge pas forcément SA paire — il a coupé un
# gros trade sur une annonce qui n'a rien fait. On mesure donc le mouvement réel de chaque annonce
# forte tombant PENDANT (ou juste avant) le trade, depuis le M1, au lieu de se fier à la couleur.
NEWS_POST_MIN = 30          # fenêtre après l'annonce = la réaction


NEWS_PRE_MIN = 60           # fenêtre avant = volatilité habituelle (base du « sursaut »)


NEWS_LOUD_ATR = 1.0         # ≥ 1 ATR de mouvement = annonce qui a vraiment bougé la paire


def _news_ctx_for_trade(t):
    """Pour chaque annonce forte (paire+USD) tombant de −30 min avant l'entrée à la sortie :
    son mouvement RÉEL sur la paire (pips, ATR, sursaut). Classe le trade. Lecture seule."""
    if not t["entry"] or not t["stop"] or not t["opened_at"]:
        return {"error": "entrée/stop/heure requis"}
    m = _m1_for_trade(t, with_news=False, days_before=1)
    if not m or m.get("error"):
        return {"error": (m or {}).get("error", "pas de bougies")}
    entry_ts = m.get("entry_ts")
    try:
        opened = datetime.fromisoformat(t["opened_at"])
    except (ValueError, TypeError):
        return {"error": "date d'entrée illisible"}
    if entry_ts is None:
        return {"error": "ancre temps manquante"}
    # durée du trade (min) pour la borne haute de la fenêtre
    dur_min = 0
    if t["closed_at"]:
        try:
            dur_min = max(0, (datetime.fromisoformat(t["closed_at"]) - opened).total_seconds() / 60)
        except ValueError:
            dur_min = 0
    nw = _news_window(t["symbol"], t["opened_at"], days=1)
    mult = _pip_mult(t["symbol"])
    h1 = labo_engine.aggregate_candles(m["candles"], 60)
    events = []
    loud = calm = 0
    for n in nw["list"]:
        dm = n["delta_min"]
        if dm < -30 or dm > dur_min + NEWS_POST_MIN:      # hors trade (±marge)
            continue
        try:
            npar = mm_compute.news_utc_to_paris(n["dt"] + ":00")
        except Exception:
            npar = None
        if npar is None:
            continue
        news_ts = int(entry_ts + (npar - opened).total_seconds())
        atr_price = labo_engine.atr([c for c in h1 if c["t"] < news_ts], 14)
        imp = labo_engine.news_impact(m["candles"], news_ts, atr_price, mult,
                                      pre_min=NEWS_PRE_MIN, post_min=NEWS_POST_MIN)
        if not imp:
            continue
        during = dm >= 0
        is_loud = (imp["move_atr"] is not None and imp["move_atr"] >= NEWS_LOUD_ATR) and not imp["calm"]
        if during:
            loud += 1 if is_loud else 0
            calm += 1 if not is_loud else 0
        events.append({"title": n["title"], "currency": n["currency"], "impact": n["impact"],
                       "stars": n["stars"], "delta_min": dm, "during": during, "loud": is_loud, **imp})
    during_ev = [e for e in events if e["during"]]
    if not during_ev:
        klass = "Aucune news forte pendant"
    elif loud:
        klass = "News bruyante (a bougé)"
    else:
        klass = "News calme (fausse alerte)"
    return {"source": m.get("source", "mt5"), "events": events, "n_during": len(during_ev),
            "loud": loud, "calm": calm, "klass": klass}


def _save_news_ctx(tid, data):
    if not data or data.get("error"):
        return False
    conn = db.get_conn()
    try:
        conn.execute("UPDATE trades SET news_ctx=? WHERE id=?", (json.dumps(data), tid))
        conn.commit()
    finally:
        conn.close()
    return True


@app.post("/api/labo/news/recompute")
def labo_news_recompute(account: Optional[str] = None, source: str = "real"):
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT * FROM trades WHERE kind=? AND status='closed' AND entry IS NOT NULL "
                  "AND stop IS NOT NULL" + clause, [k] + params)
    done = fail = 0
    last_error = None
    for t in trades:
        try:
            r = _news_ctx_for_trade(t)
        except Exception as e:
            r = {"error": str(e)}
        if _save_news_ctx(t["id"], r):
            done += 1
        else:
            fail += 1
            last_error = (r or {}).get("error")
    return {"computed": done, "failed": fail, "total": len(trades), "last_error": last_error}


@app.get("/api/labo/news")
def labo_news(account: Optional[str] = None, mode: str = "PERR_ON", source: str = "real"):
    """Perf selon l'impact RÉEL des news pendant le trade, pour un mode. Lecture seule.
    3 groupes : aucune news forte / news calme (fausse alerte) / news bruyante (a bougé). Plus une
    table de réactivité : par type d'annonce, mouvement moyen mesuré (pips, ATR, sursaut)."""
    if mode not in ENTRY_MODES:
        mode = "PERR_ON"
    clause, params = account_clause(account)
    trades = _labo_col_rows(source, "id,symbol,opened_at,news_ctx,management", clause, params)
    trades = sorted(trades, key=lambda t: (t["opened_at"] or ""))
    recs = []
    reactivity = {}     # titre -> [move_atr, ...] agrégé sur tous les trades
    for t in trades:
        try:
            ctx = json.loads(t["news_ctx"] or "{}")
            mm = _mm_json(t["management"])
        except Exception:
            continue
        if not ctx or ctx.get("error"):
            continue
        for e in ctx.get("events", []):
            reactivity.setdefault(e["title"], []).append(e)
        rv = (mm.get(mode) or {}).get("r")
        try:
            r = float(rv) if rv not in (None, "") else None
        except (TypeError, ValueError):
            r = None
        if r is None:
            continue
        recs.append({"klass": ctx.get("klass", "Aucune news forte pendant"), "r": r,
                     "symbol": t["symbol"], "opened_at": t["opened_at"]})
    all_seq = [x["r"] for x in recs]

    # SPEC : DANGER RÉTROSPECTIF par fenêtres (news fortes paire+USD au profil dangereux, news_danger.db),
    # avant (−12/−24/−48h) et après (+12/+24/+48h) l'entrée → segmenter la perf = fermer ou tenir.
    windows = []
    dbp = _danger_db()
    if dbp:
        import sqlite3 as _sq
        WB = [12, 24, 48]
        conn = _sq.connect(f"file:{dbp}?mode=ro", uri=True)
        conn.row_factory = _sq.Row
        try:
            wrecs = []
            for x in recs:
                nw = _news_window_clean(x["symbol"], x["opened_at"], days=2)
                dang = []
                for nrow in nw["list"]:
                    dgr = _danger_lookup(conn, nrow["currency"], nrow["title"], (x["symbol"] or "").upper())
                    if _dgr_cut(dgr, DGR_SPIKE_LVL, DGR_SPIKE_P, DGR_REV_THR, DGR_REV_P, 1):
                        dang.append(nrow["delta_min"])
                bf = {h: any(-h * 60 <= dm < 0 for dm in dang) for h in WB}
                af = {h: any(0 <= dm <= h * 60 for dm in dang) for h in WB}
                wrecs.append((bf, af, x["r"]))
        finally:
            conn.close()
        wall = [r for _, _, r in wrecs]

        def _wline(lab, seq):
            fv = labo_engine.filter_value(seq, wall)
            wins = len([v for v in seq if v > 0])
            return {"label": lab, "n": fv["n"], "skipped": fv["skipped"], "r": fv["r_filtered"],
                    "dd": fv["dd_filtered"], "wr": round(100 * wins / len(seq)) if seq else 0,
                    "avg": round(sum(seq) / len(seq), 2) if seq else 0}

        def _wseg(label, side, h):
            pres = [r for bf, af, r in wrecs if (bf if side == "b" else af)[h]]
            abse = [r for bf, af, r in wrecs if not (bf if side == "b" else af)[h]]
            return {"label": label, "rows": [_wline("Oui", pres), _wline("Non", abse)]}
        windows = [_wseg(f"News dangereuse ≤ {h}h AVANT l'entrée", "b", h) for h in WB] \
            + [_wseg(f"News dangereuse ≤ {h}h APRÈS l'entrée", "a", h) for h in WB]

    order = ["Aucune news forte pendant", "News calme (fausse alerte)", "News bruyante (a bougé)"]
    cats = {}
    for x in recs:
        cats.setdefault(x["klass"], []).append(x["r"])
    rows_out = []
    for lab in order:
        seq = cats.get(lab, [])
        fv = labo_engine.filter_value(seq, all_seq)
        wins = len([v for v in seq if v > 0])
        rows_out.append({"label": lab, "n": fv["n"], "skipped": fv["skipped"],
                         "r": fv["r_filtered"], "dd": fv["dd_filtered"],
                         "wr": round(100 * wins / len(seq)) if seq else 0,
                         "avg": round(sum(seq) / len(seq), 2) if seq else 0})

    def med(v):
        v = sorted(x for x in v if x is not None)
        return round(v[len(v) // 2], 2) if v else None

    react = []
    for title, evs in reactivity.items():
        react.append({"title": title, "currency": evs[0]["currency"], "n": len(evs),
                      "impact": evs[0]["impact"], "stars": max(e["stars"] for e in evs),
                      "move_pips": med([e["move_pips"] for e in evs]),
                      "move_atr": med([e["move_atr"] for e in evs]),
                      "spike": med([e["spike"] for e in evs]),
                      "calm_rate": round(100 * sum(1 for e in evs if e["calm"]) / len(evs))})
    react.sort(key=lambda x: (x["move_atr"] is None, -(x["move_atr"] or 0)))

    return {
        "used": len(recs), "total_closed": len(trades), "mode": mode,
        "modes": [{"key": m, "label": ENTRY_MODE_LABELS[m]} for m in ENTRY_MODES],
        "rows": rows_out, "reactivity": react[:40], "windows": windows,
        "all": {"n": len(all_seq), "r": round(sum(all_seq), 1), "dd": labo_engine.max_drawdown(all_seq),
                "wr": round(100 * len([x for x in all_seq if x > 0]) / len(all_seq)) if all_seq else 0},
    }


# ----------------- Labo : contexte de session (killzone, timing, range asiatique) -----------------
# Question de Tim : des axes de session plus fins que « pris pendant NY ».
ASIA_RANGE = (0, 8 * 60)          # range asiatique : minuit → 8h Paris


def _session_ctx_for_trade(t):
    """Contexte de session d'un trade. Les 3 premiers axes sont du pur calendrier (aucune bougie) ;
    seul le sweep du range asiatique lit les bougies."""
    opened = t["opened_at"]
    mins = _mins_of_day((opened or "")[11:16])
    if mins is None:
        return {"error": "heure d'entrée illisible"}
    sess = _band(mins, SESSIONS) or "Hors session"
    out = {
        "session": sess,
        "killzone": _band(mins, KILLZONES) or "Hors killzone",
        "entry_min": mins,
    }
    # à quel moment DANS la session : l'ouverture et la fin n'ont rien à voir
    start = next((a for lab, a, _ in SESSIONS if lab == sess), None)
    out["mins_since_open"] = mins - start if start is not None else None
    # ouvertures de session traversées PENDANT le trade (pics de volatilité subis)
    crossed = []
    if opened and t["closed_at"]:
        try:
            o = datetime.fromisoformat(opened)
            c = datetime.fromisoformat(t["closed_at"])
            for lab, om in SESSION_OPENS:
                # on balaie chaque jour couvert par le trade
                d = o.replace(hour=0, minute=0, second=0, microsecond=0)
                while d <= c:
                    op = d + timedelta(minutes=om)
                    if o < op <= c:
                        crossed.append(lab)
                        break
                    d += timedelta(days=1)
        except ValueError:
            pass
    out["opens_crossed"] = crossed
    # sweep du range asiatique AVANT l'entrée (déclencheur ICT classique)
    m = _m1_for_trade(t, with_news=False, days_before=2)
    if not m or m.get("error"):
        return {"error": (m or {}).get("error", "pas de bougies")}
    entry_ts = m.get("entry_ts")
    try:
        day0 = datetime.fromisoformat(opened).replace(hour=0, minute=0, second=0, microsecond=0)
        day0_ts = int(day0.timestamp())
    except ValueError:
        return {"error": "date d'entrée illisible"}
    sw = labo_engine.range_sweep(m["candles"],
                                 day0_ts + ASIA_RANGE[0] * 60, day0_ts + ASIA_RANGE[1] * 60,
                                 day0_ts + ASIA_RANGE[1] * 60, entry_ts)
    out["source"] = m.get("source", "mt5")
    if sw:
        long_ = t["direction"] != "short"
        # « contraire » = le sweep a pris la liquidité du côté OPPOSÉ au trade (long → sous le bas
        # de l'Asie) : c'est le schéma ICT du faux mouvement avant le vrai.
        out["asia"] = {"swept_high": sw["swept_high"], "swept_low": sw["swept_low"],
                       "sweep_contraire": bool(sw["swept_low"] if long_ else sw["swept_high"]),
                       "sweep_sens": bool(sw["swept_high"] if long_ else sw["swept_low"])}
    else:
        out["asia"] = None
    return out


def _save_sess_ctx(tid, data):
    if not data or data.get("error"):
        return False
    conn = db.get_conn()
    try:
        conn.execute("UPDATE trades SET sess_ctx=? WHERE id=?", (json.dumps(data), tid))
        conn.commit()
    finally:
        conn.close()
    return True


@app.post("/api/labo/sessions/recompute")
def labo_sessions_recompute(account: Optional[str] = None, source: str = "real"):
    """Recalcule le contexte de session. Remet aussi à jour la colonne `session` (les bornes ont
    été corrigées : 8h30 tombait en « Asie » alors que c'est du pré-Londres)."""
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT * FROM trades WHERE kind=? AND status='closed'" + clause, [k] + params)
    done = fail = fixed = 0
    last_error = None
    for t in trades:
        try:
            r = _session_ctx_for_trade(t)
        except Exception as e:
            r = {"error": str(e)}
        if _save_sess_ctx(t["id"], r):
            done += 1
            if r.get("session") and r["session"] != t["session"]:
                conn = db.get_conn()
                try:
                    conn.execute("UPDATE trades SET session=? WHERE id=?", (r["session"], t["id"]))
                    conn.commit()
                    fixed += 1
                finally:
                    conn.close()
        else:
            fail += 1
            last_error = (r or {}).get("error")
    return {"computed": done, "failed": fail, "total": len(trades),
            "sessions_corrigees": fixed, "last_error": last_error}


@app.get("/api/labo/sessions")
def labo_sessions(account: Optional[str] = None, mode: str = "PERR_ON", source: str = "real"):
    """Perf par axe de session, pour un MODE de management. Lecture seule.
    Tous les axes sont EX-ANTE : tu connais l'heure, la killzone, le sweep asiatique et les
    ouvertures à venir au moment d'entrer → chacun peut devenir une règle du plan."""
    if mode not in ENTRY_MODES:
        mode = "PERR_ON"
    clause, params = account_clause(account)
    trades = _labo_col_rows(source, "id,symbol,opened_at,sess_ctx,management", clause, params)
    trades = sorted(trades, key=lambda t: (t["opened_at"] or ""))
    recs = []
    for t in trades:
        try:
            ctx = json.loads(t["sess_ctx"] or "{}")
            mm = _mm_json(t["management"])
        except Exception:
            continue
        if not ctx or ctx.get("error"):
            continue
        rv = (mm.get(mode) or {}).get("r")
        try:
            r = float(rv) if rv not in (None, "") else None
        except (TypeError, ValueError):
            r = None
        if r is None:
            continue
        recs.append({"ctx": ctx, "r": r})
    all_seq = [x["r"] for x in recs]

    def group(label, keyfn):
        """Un axe = des catégories mutuellement exclusives, chacune comparée à « tout prendre »."""
        cats = {}
        for x in recs:
            c = keyfn(x["ctx"])
            if c is None:
                continue
            cats.setdefault(c, []).append(x["r"])
        out = []
        for c, seq in cats.items():
            fv = labo_engine.filter_value(seq, all_seq)
            wins = len([v for v in seq if v > 0])
            out.append({"label": c, "n": fv["n"], "skipped": fv["skipped"],
                        "r": fv["r_filtered"], "dd": fv["dd_filtered"],
                        "wr": round(100 * wins / len(seq)) if seq else 0,
                        "avg": round(sum(seq) / len(seq), 2) if seq else 0})
        out.sort(key=lambda z: -z["r"])
        return {"label": label, "rows": out}

    def since_open(c):
        v = c.get("mins_since_open")
        if v is None:
            return None
        return "1ʳᵉ heure" if v < 60 else ("Cœur (1-3h)" if v < 180 else "Fin de session (3h+)")

    def asia(c):
        a = c.get("asia")
        if not a:
            return None
        if a.get("sweep_contraire"):
            return "Sweep contraire (liquidité prise)"
        if a.get("sweep_sens"):
            return "Sweep dans mon sens"
        return "Range asiatique intact"

    def opens(c):
        cr = c.get("opens_crossed") or []
        return "Aucune" if not cr else (" + ".join(cr) if len(cr) < 3 else "Plusieurs")

    return {
        "used": len(recs), "total_closed": len(trades), "mode": mode,
        "modes": [{"key": m, "label": ENTRY_MODE_LABELS[m]} for m in ENTRY_MODES],
        "axes": [
            group("Session d'entrée", lambda c: c.get("session")),
            group("Killzone ICT", lambda c: c.get("killzone")),
            group("Moment dans la session", since_open),
            group("Range asiatique avant l'entrée", asia),
            group("Ouverture traversée pendant le trade", opens),
        ],
        "all": {"n": len(all_seq), "r": round(sum(all_seq), 1), "dd": labo_engine.max_drawdown(all_seq),
                "wr": round(100 * len([x for x in all_seq if x > 0]) / len(all_seq)) if all_seq else 0},
    }


# ----------------- Labo : amplitude du mouvement & impulsivité -----------------
# Question de Tim : « suis-je plus rentable sur des positions qui font 300 pips ou 3 pips ? »
AMP_ATR_TF = 60          # ATR calculé en H1 (assez stable, assez réactif pour un setup intraday)


AMP_ATR_PERIOD = 14


AMP_DAYS = 3             # contexte avant l'entrée : il faut ≥15 bougies H1 pour l'ATR14


def _pip_mult(symbol):
    """1 pip = 0.01 sur les paires en JPY, 0.0001 ailleurs (28 paires forex, pas de métaux)."""
    return 100.0 if "JPY" in (symbol or "").upper() else 10000.0


def _amplitude_for_trade(t):
    """Taille du mouvement (visée AVANT l'entrée) + impulsivité (constatée APRÈS). Lecture seule.

    Distinction volontaire :
      - `tp_pips` / `tp_atr` : connus avant d'entrer → peuvent devenir une règle du plan.
      - `moved_pips`, `speed_pips_h`, `dur_min` : connus après → descriptifs, jamais un filtre.
    """
    entry, tp, ex = t["entry"], t["take_profit"], t["exit"]
    if not entry:
        return {"error": "pas de prix d'entrée"}
    mult = _pip_mult(t["symbol"])
    out = {
        "tp_pips": round(abs(tp - entry) * mult, 1) if tp else None,
        "sl_pips": round(abs(entry - t["stop"]) * mult, 1) if t["stop"] else None,
        "moved_pips": round(abs(ex - entry) * mult, 1) if ex else None,
    }
    # durée réelle (minutes) → impulsivité = pips parcourus par heure
    dur = None
    if t["opened_at"] and t["closed_at"]:
        try:
            dur = int((datetime.fromisoformat(t["closed_at"])
                       - datetime.fromisoformat(t["opened_at"])).total_seconds() // 60)
        except ValueError:
            dur = None
    out["dur_min"] = dur if (dur or 0) > 0 else None
    if out["moved_pips"] is not None and out["dur_min"]:
        out["speed_pips_h"] = round(out["moved_pips"] / (out["dur_min"] / 60.0), 1)
    else:
        out["speed_pips_h"] = None
    # ATR H1 AVANT l'entrée → normalise les pips (comparaison entre paires)
    m = _m1_for_trade(t, with_news=False, days_before=AMP_DAYS)
    if not m or m.get("error"):
        return {"error": (m or {}).get("error", "pas de bougies")}
    entry_ts = m.get("entry_ts")
    h1 = [c for c in labo_engine.aggregate_candles(m["candles"], AMP_ATR_TF)
          if entry_ts is None or c["t"] < entry_ts]
    a = labo_engine.atr(h1, AMP_ATR_PERIOD)
    out["source"] = m.get("source", "mt5")
    out["atr_pips"] = round(a * mult, 1) if a else None
    for k_src, k_dst in (("tp_pips", "tp_atr"), ("sl_pips", "sl_atr"), ("moved_pips", "moved_atr")):
        out[k_dst] = round(out[k_src] / out["atr_pips"], 2) if (out[k_src] and out.get("atr_pips")) else None
    return out


def _save_amp_ctx(tid, data):
    if not data or data.get("error"):
        return False
    conn = db.get_conn()
    try:
        conn.execute("UPDATE trades SET amp_ctx=? WHERE id=?", (json.dumps(data), tid))
        conn.commit()
    finally:
        conn.close()
    return True


@app.post("/api/labo/amplitude/recompute")
def labo_amplitude_recompute(account: Optional[str] = None, source: str = "real"):
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT * FROM trades WHERE kind=? AND status='closed' AND entry IS NOT NULL"
                  + clause, [k] + params)
    done = fail = 0
    last_error = None
    for t in trades:
        try:
            r = _amplitude_for_trade(t)
        except Exception as e:
            r = {"error": str(e)}
        if _save_amp_ctx(t["id"], r):
            done += 1
        else:
            fail += 1
            last_error = (r or {}).get("error")
    return {"computed": done, "failed": fail, "total": len(trades), "last_error": last_error}


AMP_AXES = [
    # (clé, libellé, unité, ex-ante ?)
    ("tp_pips", "Amplitude visée (pips)", "pips", True),
    ("tp_atr", "Amplitude visée (× ATR H1)", "ATR", True),
    ("speed_pips_h", "Impulsivité (pips/h)", "pips/h", False),
    ("dur_min", "Durée (min)", "min", False),
]


@app.get("/api/labo/amplitude")
def labo_amplitude(account: Optional[str] = None, mode: str = "PERR_ON", source: str = "real"):
    """Perf par taille du mouvement, pour un MODE de management. Lecture seule.

    Tranches en TERCILES (petit / moyen / grand) calculées sur les données elles-mêmes : les
    seuils collent à ce que Tim trade au lieu d'être arbitraires. Les bornes sont renvoyées.
    Chaque axe porte `ex_ante` : True = décidable AVANT l'entrée (peut devenir une règle du plan),
    False = descriptif seulement (connu après coup, ne peut pas filtrer une entrée).
    """
    if mode not in ENTRY_MODES:
        mode = "PERR_ON"
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT id,symbol,opened_at,amp_ctx,management FROM trades WHERE kind=? "
                  "AND status='closed'" + clause, [k] + params)
    trades = sorted(trades, key=lambda t: (t["opened_at"] or ""))
    recs = []
    for t in trades:
        try:
            ctx = json.loads(t["amp_ctx"] or "{}")
            mm = _mm_json(t["management"])
        except Exception:
            continue
        if not ctx or ctx.get("error"):
            continue
        rv = (mm.get(mode) or {}).get("r")
        try:
            r = float(rv) if rv not in (None, "") else None
        except (TypeError, ValueError):
            r = None
        if r is None:
            continue
        recs.append({"ctx": ctx, "r": r, "symbol": t["symbol"], "id": t["id"]})
    all_seq = [x["r"] for x in recs]

    def axis(key, label, unit, ex_ante):
        vals = [x["ctx"].get(key) for x in recs if x["ctx"].get(key) is not None]
        cuts = labo_engine.terciles(vals)
        if not cuts:
            return {"key": key, "label": label, "unit": unit, "ex_ante": ex_ante, "rows": [], "n": len(vals)}
        b1, b2 = cuts
        groups = [("Petit", lambda v: v < b1), ("Moyen", lambda v: b1 <= v < b2), ("Grand", lambda v: v >= b2)]
        out = []
        for gl, test in groups:
            seq = [x["r"] for x in recs if x["ctx"].get(key) is not None and test(x["ctx"][key])]
            gv = [v for v in vals if test(v)]
            fv = labo_engine.filter_value(seq, all_seq)
            wins = len([x for x in seq if x > 0])
            out.append({
                "label": gl,
                "range": f"{round(min(gv), 1)}–{round(max(gv), 1)} {unit}" if gv else "—",
                "n": fv["n"], "skipped": fv["skipped"], "r": fv["r_filtered"], "dd": fv["dd_filtered"],
                "wr": round(100 * wins / len(seq)) if seq else 0,
                "avg": round(sum(seq) / len(seq), 2) if seq else 0,
            })
        return {"key": key, "label": label, "unit": unit, "ex_ante": ex_ante, "rows": out, "n": len(vals)}

    return {
        "used": len(recs), "total_closed": len(trades), "mode": mode,
        "modes": [{"key": m, "label": ENTRY_MODE_LABELS[m]} for m in ENTRY_MODES],
        "axes": [axis(*a) for a in AMP_AXES],
        "all": {"n": len(all_seq), "r": round(sum(all_seq), 1), "dd": labo_engine.max_drawdown(all_seq),
                "wr": round(100 * len([x for x in all_seq if x > 0]) / len(all_seq)) if all_seq else 0},
        "items": [{"id": x["id"], "symbol": x["symbol"], "r": x["r"],
                   "tp_pips": x["ctx"].get("tp_pips"), "tp_atr": x["ctx"].get("tp_atr"),
                   "moved_pips": x["ctx"].get("moved_pips"), "atr_pips": x["ctx"].get("atr_pips"),
                   "speed_pips_h": x["ctx"].get("speed_pips_h"), "dur_min": x["ctx"].get("dur_min")}
                  for x in sorted(recs, key=lambda y: -(y["ctx"].get("tp_pips") or 0))],
    }


# ----------------- Labo : break of structure (UT du BOS avant l'entrée) -----------------
# Question de Tim : « si j'exige un BOS H2 je reste rentable ? et si j'accepte aussi les M15 ? »
BOS_TFS = [(240, "H4"), (120, "H2"), (60, "H1"), (30, "M30"), (15, "M15")]   # du plus haut au plus bas


CHOCH_TFS = [(1440, "D"), (240, "H4"), (120, "H2"), (30, "M30"), (15, "M15")]  # CHoCH (spec) du + haut au + bas


BOS_SWING_N = 2          # fractal : 2 bougies de chaque côté (même réglage que la liquidité)


BOS_DAYS = 45            # contexte avant l'entrée : un swing H4 se forme sur des semaines


def _bos_for_trade(t):
    """Détecte, par UT, le dernier BOS dans le sens du trade avant l'entrée (2 définitions)."""
    m = _m1_for_trade(t, with_news=False, days_before=BOS_DAYS)
    if not m or m.get("error"):
        return {"error": (m or {}).get("error", "pas de bougies")}
    entry_ts = m.get("entry_ts")
    if entry_ts is None:
        return {"error": "date d'entrée illisible"}
    out = {"source": m.get("source", "mt5"), "n_candles": len(m["candles"]), "tfs": {}, "choch": {}}
    for minutes, label in BOS_TFS:
        cs = labo_engine.aggregate_candles(m["candles"], minutes)
        out["tfs"][label] = labo_engine.detect_bos(cs, t["direction"], entry_ts, BOS_SWING_N)
    for minutes, label in CHOCH_TFS:          # CHoCH = retournement de structure (spec)
        cs = labo_engine.aggregate_candles(m["candles"], minutes)
        out["choch"][label] = labo_engine.detect_choch(cs, t["direction"], entry_ts, BOS_SWING_N)
    return out


def _bos_fresh(tf_ctx, definition, max_bars):
    """Le BOS de cette UT est-il assez RÉCENT pour avoir déclenché le setup ? (fonction pure)"""
    b = (tf_ctx or {}).get(definition)
    return bool(b) and b.get("bars") is not None and b["bars"] <= max_bars


def _choch_fresh(c, max_bars):
    """Le CHoCH de cette UT est-il assez récent (≤ max_bars bougies) ? (fonction pure)"""
    return bool(c) and c.get("bars") is not None and c["bars"] <= max_bars


def _save_bos_ctx(tid, data):
    if not data or data.get("error"):
        return False
    conn = db.get_conn()
    try:
        conn.execute("UPDATE trades SET bos_ctx=? WHERE id=?", (json.dumps(data), tid))
        conn.commit()
    finally:
        conn.close()
    return True


@app.post("/api/labo/bos/recompute")
def labo_bos_recompute(account: Optional[str] = None, source: str = "real"):
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT * FROM trades WHERE kind=? AND status='closed' AND entry IS NOT NULL "
                  "AND stop IS NOT NULL" + clause, [k] + params)
    done = fail = 0
    last_error = None
    for t in trades:
        try:
            r = _bos_for_trade(t)
        except Exception as e:
            r = {"error": str(e)}
        if _save_bos_ctx(t["id"], r):
            done += 1
        else:
            fail += 1
            last_error = (r or {}).get("error")
    return {"computed": done, "failed": fail, "total": len(trades), "last_error": last_error}


BOS_MAX_BARS = [2, 4, 6, 8, 12]      # seuils de fraîcheur proposés (en bougies de l'UT)


@app.get("/api/labo/bos")
def labo_bos(account: Optional[str] = None, mode: str = "PERR_ON", source: str = "real",
             definition: str = "close", max_bars: int = 6):
    """Perf selon l'UT du BOS qui précède l'entrée, pour un MODE de management. Lecture seule.

    ⚠️ La structure est FRACTALE : dès que la H2 casse, la M15 a cassé aussi. « Y a-t-il un BOS
    sur cette UT » est donc vrai partout et ne discrimine rien (vérifié : 18/18 trades ont un BOS
    sur les 5 UT). Ce qui distingue un setup, c'est la FRAÎCHEUR du BOS : `max_bars` = âge maximum
    du BOS, en bougies de l'UT concernée (6 bougies = 12h en H2, 1h30 en M15). Un BOS H2 vieux de
    18 bougies veut dire que l'entrée n'est pas un setup H2 mais un setup plus bas dans un contexte
    H2 ancien.

    Deux lectures complémentaires :
      - `inclusive` : les trades avec un BOS FRAIS sur cette UT → exiger cette UT = ce sous-ensemble
        (skippés = ce que tu ne prendrais plus). Un trade peut compter dans plusieurs UT.
      - `exclusive` : chaque trade classé par la PLUS HAUTE UT au BOS frais → répond à
        « qu'est-ce que j'ajoute vraiment en descendant en M15, et est-ce que ça paie ? »
    """
    if mode not in ENTRY_MODES:
        mode = "PERR_ON"
    definition = "wick" if definition == "wick" else "close"
    try:
        max_bars = int(max_bars)
    except (TypeError, ValueError):
        max_bars = 6
    max_bars = max(1, max_bars)
    clause, params = account_clause(account)
    trades = _labo_col_rows(source, "id,symbol,opened_at,bos_ctx,management", clause, params)
    trades = sorted(trades, key=lambda t: (t["opened_at"] or ""))     # chrono → max DD juste
    labels = [lab for _, lab in BOS_TFS]
    ch_labels = [lab for _, lab in CHOCH_TFS]
    inc = {lab: [] for lab in labels}          # R des trades ayant un BOS sur cette UT
    exc = {lab: [] for lab in labels}          # R classé par la plus haute UT touchée
    chinc = {lab: [] for lab in ch_labels}     # R des trades avec un CHoCH frais sur cette UT
    chnone = []                                # aucun CHoCH frais
    none_seq = []                              # aucun BOS détecté, quelle que soit l'UT
    all_seq = []
    items = []                                 # détail par trade (sur quelle UT est SON BOS)
    used = 0
    for t in trades:
        try:
            ctx = json.loads(t["bos_ctx"] or "{}")
            mm = _mm_json(t["management"])
        except Exception:
            continue
        if not ctx or ctx.get("error") or not ctx.get("tfs"):
            continue
        rv = (mm.get(mode) or {}).get("r")
        try:
            r = float(rv) if rv not in (None, "") else None
        except (TypeError, ValueError):
            r = None
        if r is None:
            continue
        used += 1
        all_seq.append(r)
        hit = [lab for lab in labels if _bos_fresh(ctx["tfs"].get(lab), definition, max_bars)]
        for lab in hit:
            inc[lab].append(r)
        if hit:
            exc[hit[0]].append(r)        # labels sont triés du plus haut au plus bas
        else:
            none_seq.append(r)
        choch = ctx.get("choch") or {}
        chit = [lab for lab in ch_labels if _choch_fresh(choch.get(lab), max_bars)]
        for lab in chit:
            chinc[lab].append(r)
        if not chit:
            chnone.append(r)
        # âge du dernier BOS de CHAQUE UT (None = aucun BOS du tout sur cette UT)
        ages = {}
        for lab in labels:
            b = (ctx["tfs"].get(lab) or {}).get(definition)
            ages[lab] = b.get("bars") if b else None
        items.append({"id": t["id"], "symbol": t["symbol"], "r": r,
                      "top": hit[0] if hit else None, "ages": ages})

    def line(label, seq):
        fv = labo_engine.filter_value(seq, all_seq)
        wins = len([x for x in seq if x > 0])
        return {"label": label, "n": fv["n"], "skipped": fv["skipped"],
                "r": fv["r_filtered"], "dd": fv["dd_filtered"],
                "wr": round(100 * wins / len(seq)) if seq else 0,
                "avg": round(sum(seq) / len(seq), 2) if seq else 0}

    return {
        "used": used, "total_closed": len(trades), "mode": mode, "definition": definition,
        "max_bars": max_bars, "bars_options": BOS_MAX_BARS,
        "modes": [{"key": m, "label": ENTRY_MODE_LABELS[m]} for m in ENTRY_MODES],
        "inclusive": [line("BOS " + lab, inc[lab]) for lab in labels],
        "exclusive": [line("Plus haut BOS : " + lab, exc[lab]) for lab in labels]
                     + [line("Aucun BOS détecté", none_seq)],
        "choch": [line("CHoCH " + lab, chinc[lab]) for lab in ch_labels]
                 + [line("Aucun CHoCH frais", chnone)],
        "labels": labels,
        "items": sorted(items, key=lambda x: labels.index(x["top"]) if x["top"] else 99),
        "all": {"n": len(all_seq), "r": round(sum(all_seq), 1), "dd": labo_engine.max_drawdown(all_seq),
                "wr": round(100 * len([x for x in all_seq if x > 0]) / len(all_seq)) if all_seq else 0},
    }


@app.post("/api/labo/renfort/recompute")
def labo_renfort_recompute(account: Optional[str] = None, source: str = "real"):
    clause, params = account_clause(account)
    k = labo_kind(source)
    trades = rows("SELECT * FROM trades WHERE kind=? AND status='closed' AND entry IS NOT NULL "
                  "AND stop IS NOT NULL AND result_r IS NOT NULL" + clause, [k] + params)
    done = fail = 0
    last_error = None
    for t in trades:
        try:
            r = _renfort_for_trade(t)
        except Exception as e:
            r = {"error": str(e)}
        if _save_renfort_bt(t["id"], r):
            done += 1
        else:
            fail += 1
            last_error = (r or {}).get("error")
    return {"computed": done, "failed": fail, "total": len(trades), "last_error": last_error}


@app.get("/api/labo/renfort")
def labo_renfort(account: Optional[str] = None, source: str = "real", trigger: str = "ifvg5"):
    """Apport du RENFORT (pyramidage) PAR MODE, pour un DÉCLENCHEUR choisi (IFVG M5/M3, englobante,
    FVG, retour au point d'entrée) : R du mode SEUL (base) vs base + ajout, en 2 variantes de stop de
    l'ajout — sous le creux (serré) et au stop de base (large). L'ajout suit la cible/clôture du mode."""
    if trigger not in dict(RENFORT_TRIGGERS):
        trigger = "ifvg5"
    clause, params = account_clause(account)
    trades = _labo_col_rows(source, "management,renfort_bt", clause, params)
    base = {m: 0.0 for m in _mm_order()}
    d_ifvg = {m: 0.0 for m in _mm_order()}      # apport de l'ajout, variante SL sous le creux
    d_base = {m: 0.0 for m in _mm_order()}      # apport de l'ajout, variante SL au stop de base
    n_with_add = 0
    tcounts = {k: 0 for k, _ in RENFORT_TRIGGERS}
    for t in trades:
        try:
            mm = _mm_json(t["management"])
        except Exception:
            mm = {}
        for m in _mm_order():
            rv = (mm.get(m) or {}).get("r")
            if rv not in (None, ""):
                try:
                    base[m] += float(rv)
                except (TypeError, ValueError):
                    pass
        try:
            rf = json.loads(t["renfort_bt"] or "{}")
        except Exception:
            rf = {}
        trigs = rf.get("triggers") or {}
        for k in tcounts:
            if trigs.get(k):
                tcounts[k] += 1
        r = trigs.get(trigger)
        if r and r.get("has_add"):
            n_with_add += 1
            ai, ab = r.get("add_ifvg") or {}, r.get("add_base") or {}
            for m in _mm_order():
                vi, vb = (ai.get(m) or {}).get("r"), (ab.get(m) or {}).get("r")
                try:
                    if vi is not None:
                        d_ifvg[m] += float(vi)
                    if vb is not None:
                        d_base[m] += float(vb)
                except (TypeError, ValueError):
                    pass
    modes = [{"key": m, "label": MM_LABEL.get(m, m),
              "base_r": round(base[m], 1),
              "ifvg_r": round(base[m] + d_ifvg[m], 1), "ifvg_delta": round(d_ifvg[m], 1),
              "base_sl_r": round(base[m] + d_base[m], 1), "base_sl_delta": round(d_base[m], 1)}
             for m in _mm_order()]
    return {"n_with_add": n_with_add, "total_closed": len(trades), "modes": modes, "trigger": trigger,
            "triggers": [{"key": k, "label": lab, "n": tcounts[k]} for k, lab in RENFORT_TRIGGERS]}


# ----------------- contexte news autour d'un trade (±N jours) -----------------
NEWS_WINDOW_DAYS = 4  # fenêtre large demandée par Tim


# Sources LIVE (calendar_fetch) : la colonne dt_utc y stocke en réalité l'heure LOCALE PARIS
# (`dt_local`, cf. calendar_fetch.fetch_calendar) malgré son nom → NE PAS reconvertir.
_LIVE_NEWS_SOURCES = {"Forex Factory", "FF+Investing", "Investing"}


def _news_paris(dt_utc, source):
    """Heure PARIS d'une news, PAR SOURCE (le paramètre `source` est là pour ça).
    - Sources LIVE (FF/Investing en cours) : dt_utc contient déjà l'heure de Paris (calendar_fetch
      stocke `dt_local`) → on la lit telle quelle. Reconvertir ajoutait +1/+2h (bug « dans 5h » au
      lieu de 3h30 sur la vue Danger, qui ne voit que des news à venir = toujours live).
    - Historique ('Forex Factory (hist.)') : hétérogène (mélange UTC/décalé). ⚠️ REVERT 2026-08-04 :
      traiter tout l'historique comme heure de Londres (+1h) était FAUX (cassait les news déjà en UTC).
      On garde la conversion UTC→Paris d'origine (la vraie correction = spike-anchoring PAR event)."""
    if source in _LIVE_NEWS_SOURCES:
        try:
            return datetime.fromisoformat(dt_utc)
        except (ValueError, TypeError):
            return None
    return mm_compute.news_utc_to_paris(dt_utc)


def _news_window(symbol, opened_iso, days=NEWS_WINDOW_DAYS):
    """News fortes (FF Rouge/Orange OU Investing 3★, devises de la paire + USD) dans ±days jours
    autour de l'entrée. Calculé à la volée depuis economic_events (historique conservé) → marche
    aussi sur les anciens trades. Renvoie {list, before, after, bucket, n}."""
    curs = relevant_currencies(symbol)
    try:
        entry = datetime.fromisoformat(opened_iso)
    except (ValueError, TypeError):
        return {"list": [], "before": 0, "after": 0, "bucket": "?", "n": 0}
    # dt_utc est en UTC, entry en heure de Paris → on élargit la requête d'1 jour puis on filtre
    # précisément en Paris (le décalage de fuseau ne fausse pas le panier à ±4 jours).
    lo = (entry - timedelta(days=days + 1)).isoformat()
    hi = (entry + timedelta(days=days + 1)).isoformat()
    ph = ",".join("?" * len(curs))
    q = (f"SELECT dt_utc,currency,title,ff_impact,inv_stars,source FROM economic_events "
         f"WHERE currency IN ({ph}) AND (ff_impact IN ('high','med') OR inv_stars>=3) "
         f"AND dt_utc BETWEEN ? AND ? ORDER BY dt_utc")
    out = []
    for r in rows(q, tuple(curs) + (lo, hi)):
        p = _news_paris(r["dt_utc"], r["source"])
        if p is None:
            continue
        delta_min = (p - entry).total_seconds() / 60
        if abs(delta_min) > days * 24 * 60:
            continue
        strong = "high" if (r["ff_impact"] == "high" or (r["inv_stars"] or 0) >= 3) else "med"
        out.append({"dt": p.isoformat(timespec="minutes"), "currency": r["currency"], "title": r["title"],
                    "impact": strong, "stars": r["inv_stars"] or 0, "delta_min": round(delta_min)})
    out.sort(key=lambda x: x["dt"])
    after = [n for n in out if n["delta_min"] >= 0]
    before = [n for n in out if n["delta_min"] < 0]
    if not out:
        bucket = "Calendrier dégagé"
    elif after:
        bucket = "News à venir (≤4j)"
    else:
        bucket = "Post-news (≤4j)"
    return {"list": out, "before": len(before), "after": len(after), "bucket": bucket, "n": len(out)}


def _events_clean_db():
    import os as _os
    p = _os.path.join(db.DATA_DIR, "events_clean.db")
    return p if _os.path.exists(p) else None


def _news_window_clean(symbol, opened_iso, days=NEWS_WINDOW_DAYS):
    """Identique à _news_window MAIS les HEURES viennent de la source PROPRE (events_clean, re-sourcée
    Forex Factory 2023-2026, calée au vrai spike) au lieu de economic_events (dont l'historique est mal
    daté : cluster 20h30, +1h l'été). Utilisée par le CALCUL DES COUPES (_prospective_news_paris) → les
    backtests et trades passés ferment à la BONNE minute. Pour les dates HORS couverture propre, complète
    avec economic_events (flux live, correct pour le futur). Retombe sur _news_window si events_clean
    absente. Cohérence : la matrice de danger étant bâtie sur events_clean, chaque news a son profil."""
    ecp = _events_clean_db()
    if not ecp:
        return _news_window(symbol, opened_iso, days)
    curs = relevant_currencies(symbol)
    try:
        entry = datetime.fromisoformat(opened_iso)
    except (ValueError, TypeError):
        return {"list": [], "before": 0, "after": 0, "bucket": "?", "n": 0}
    lo_iso = (entry - timedelta(days=days + 1)).isoformat()
    hi_iso = (entry + timedelta(days=days + 1)).isoformat()
    ph = ",".join("?" * len(curs))
    import sqlite3 as _sq
    ec = _sq.connect(f"file:{ecp}?mode=ro", uri=True)
    ec.row_factory = _sq.Row
    out, seen = [], set()
    try:
        cmin, cmax = ec.execute("SELECT MIN(dt_paris), MAX(dt_paris) FROM events_raw").fetchone()
        q = (f"SELECT dt_paris,currency,title,impact,stars FROM events_raw "
             f"WHERE currency IN ({ph}) AND (impact IN ('high','med') OR stars>=3) "
             f"AND dt_paris BETWEEN ? AND ? ORDER BY dt_paris")
        for r in ec.execute(q, tuple(curs) + (lo_iso, hi_iso)):
            try:
                p = datetime.fromisoformat(r["dt_paris"])
            except (ValueError, TypeError):
                continue
            dm = (p - entry).total_seconds() / 60
            if abs(dm) > days * 24 * 60:
                continue
            strong = "high" if (r["impact"] == "high" or (r["stars"] or 0) >= 3) else "med"
            out.append({"dt": p.isoformat(timespec="minutes"), "currency": r["currency"], "title": r["title"],
                        "impact": strong, "stars": r["stars"] or 0, "delta_min": round(dm)})
            seen.add((r["currency"], r["title"], p.date().isoformat()))
    finally:
        ec.close()
    # Complément economic_events UNIQUEMENT hors de la couverture propre (futur > cmax ou < cmin) —
    # dans la couverture, la version propre fait foi (on ignore les heures corrompues de l'historique).
    cmin_d, cmax_d = (cmin or "")[:10], (cmax or "~")[:10]
    q2 = (f"SELECT dt_utc,currency,title,ff_impact,inv_stars,source FROM economic_events "
          f"WHERE currency IN ({ph}) AND (ff_impact IN ('high','med') OR inv_stars>=3) "
          f"AND dt_utc BETWEEN ? AND ? ORDER BY dt_utc")
    for r in rows(q2, tuple(curs) + (lo_iso, hi_iso)):
        p = _news_paris(r["dt_utc"], r["source"])
        if p is None:
            continue
        d = p.date().isoformat()
        if cmin_d <= d <= cmax_d:
            continue
        dm = (p - entry).total_seconds() / 60
        if abs(dm) > days * 24 * 60 or (r["currency"], r["title"], d) in seen:
            continue
        strong = "high" if (r["ff_impact"] == "high" or (r["inv_stars"] or 0) >= 3) else "med"
        out.append({"dt": p.isoformat(timespec="minutes"), "currency": r["currency"], "title": r["title"],
                    "impact": strong, "stars": r["inv_stars"] or 0, "delta_min": round(dm)})
    out.sort(key=lambda x: x["dt"])
    after = [n for n in out if n["delta_min"] >= 0]
    before = [n for n in out if n["delta_min"] < 0]
    bucket = "Calendrier dégagé" if not out else ("News à venir (≤4j)" if after else "Post-news (≤4j)")
    return {"list": out, "before": len(before), "after": len(after), "bucket": bucket, "n": len(out)}


# ===== fin du code de la V1 — branchements de la V2 (remplacent les fonctions du même nom ci-dessus) =====
# Les bases de marché de la V1 (news_danger, news_reactivity, events_clean) sont lues dans leurs copies locales
# (marche.base : <Mon Drive>/Desk Trading/marche/<nom>.db recopié dans %USERPROFILE%\.deskv2\data, lecture seule).
from . import marche as _marche     # noqa: E402


def _base_marche(nom):
    p = _marche.base(nom)
    return str(p) if p else None


def _danger_db():
    return _base_marche("news_danger")


def _reactivity_db():
    return _base_marche("news_reactivity")


def _events_clean_db():
    return _base_marche("events_clean")
