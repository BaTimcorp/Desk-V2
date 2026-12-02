# -*- coding: utf-8 -*-
"""Branchement du Labo de la V1 (labo_v1.py) dans le desk V2 : routes, filtre « Je l'aurais pris ? », et calcul
en fond des analyses des backtests V2 (la V1 les calculait à l'enregistrement de chaque trade : trade_recompute).
"""
import threading
import time
from datetime import datetime

from fastapi import Depends, Request
from starlette.concurrency import run_in_threadpool

from . import labo_base, labo_v1

ETAT = {"tour": None, "faits": 0, "erreur": None}
_ECHECS = {}                     # (profil, id) -> heure du dernier essai sans bougies


async def _avant_chaque_appel(request: Request):
    labo_v1.TAKE_FILTER.set(request.headers.get("X-Desk-Take") or request.query_params.get("take") or "")
    await run_in_threadpool(labo_base.synchroniser)


def _analyser_v2(pid, maxi=2):
    """Analyses du Labo (les 17 passes de la V1, comme trade_recompute) pour les backtests V2 pas encore faits."""
    todo = labo_v1.rows("SELECT * FROM trades WHERE id >= ? AND entry_bt IS NULL AND entry IS NOT NULL "
                        "AND stop IS NOT NULL ORDER BY opened_at DESC LIMIT 50", (labo_base.DECALAGE_V2,))
    faits = 0
    for t in todo:
        if faits >= maxi:
            break
        if time.time() - _ECHECS.get((pid, t["id"]), 0) < 1800:
            continue
        ctx = labo_v1._m1_for_trade(t, with_news=False)
        if not ctx or ctx.get("error") or not ctx.get("candles"):
            _ECHECS[(pid, t["id"])] = time.time()
            try:
                vieux = (datetime.now() - datetime.fromisoformat(t["opened_at"])).days > 160
            except (TypeError, ValueError):
                vieux = True
            if vieux and not labo_base.MT5_DISPO():
                continue                 # MT5 éteint : on réessaiera quand il sera là
            if vieux:                    # comme la V1 : trop vieux pour avoir des bougies → plus de nouvel essai
                labo_v1._labo_save_col(t["id"], "entry_bt", {"error": "aucune bougie sur la période"})
            continue
        for _nom, calcul, sauver in labo_v1._trade_passes():
            try:
                r = calcul(t)
            except Exception as e:
                r = {"error": f"{type(e).__name__}: {e}"[:200]}
            try:
                sauver(t["id"], r)
            except Exception:
                pass
        if labo_v1.one("SELECT entry_bt FROM trades WHERE id=? AND entry_bt IS NULL", (t["id"],)):
            labo_v1._labo_save_col(t["id"], "entry_bt", {"error": "comparateur d'entrées : rien à calculer"})
        faits += 1
    return faits


def brancher(app, profils, avec_profil, profil_actif, mt5, trouver_symbole, bougies_pc, mt5_dispo):
    labo_base.PROFIL = profil_actif
    labo_base.MT5 = mt5
    labo_base.TROUVER_SYMBOLE = trouver_symbole
    labo_base.BOUGIES_PC = bougies_pc
    labo_base.MT5_DISPO = mt5_dispo
    app.include_router(labo_v1.app, dependencies=[Depends(_avant_chaque_appel)])

    def boucle():
        time.sleep(45)
        while True:
            n = 0
            for p in profils():
                try:
                    with avec_profil(p["id"]):
                        labo_base.synchroniser(force=True)
                        k = _analyser_v2(p["id"])
                        k += labo_v1._amp_backfill_once() or 0
                        k += labo_v1._size_atr_backfill() or 0
                        k += labo_v1._race_backfill() or 0
                        n += k
                except Exception as e:
                    ETAT["erreur"] = f"{p['id']} : {type(e).__name__}: {e}"[:300]
            ETAT.update(tour=datetime.now().strftime("%H:%M:%S"), faits=ETAT["faits"] + n)
            time.sleep(5 if n else 90)

    threading.Thread(target=boucle, daemon=True, name="labo-fond").start()
