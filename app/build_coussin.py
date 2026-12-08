# -*- coding: utf-8 -*-
"""Coussin des news PROPRE pour toutes les news × 28 paires (Tim 08/12/2026), calculé sur le PC, livré avec le desk.

Même mesure que coussin.py (pire mèche de l'annonce − 10 min à + 60 min, survie 70 %, côté short spread compris),
mais sur les bougies M1 bid/ask FTMO du PC (« Bougies desk/ftmo/<PAIRE>.db ») au lieu des ticks MT5 : marche partout,
y compris pour le desk en ligne (fichier app/coussin_propre.json.gz, lu par coussin.lire quand rien de plus frais).

Sorties retirées (« polluées ») : une autre news de la paire ou de l'USD tombe dans la fenêtre et elle est plus forte
(couleur au-dessus), ou de même couleur à une autre minute. Couleur = celle du flux Forex Factory actuel (V1,
economic_events, source « Forex Factory »), sinon celle du calendrier propre (events_clean).
En plus (idée de Tim) : sur les sorties propres, mouvement quand le chiffre tombe PILE sur la prévision vs quand il
surprend — si ça bouge autant sans surprise, ce n'est pas la news qui fait bouger.

Sorties de JOUR seulement (annonce entre 7 h et 21 h 50, Paris) : la nuit, la fenêtre attrape le spread du rollover
et le desk a sa propre étape de nuit ; trop peu de sorties propres -> le desk garde la valeur de news_hold.db.

Lancer sur le PC :  python -m app.build_coussin
Lecture seule partout (bases V1 et bougies ouvertes en ?mode=ro)."""
import bisect
import calendar
import gzip
import json
import re
import sqlite3
import statistics
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

BOUGIES = Path.home() / "Documents" / "Bougies desk" / "ftmo"
EVENTS_CLEAN = Path.home() / "Documents" / "Claude" / "Projects" / "trading_os" / "data" / "events_clean.db"
SORTIE = Path(__file__).resolve().parent / "coussin_propre.json.gz"
DEVISES = {"USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD"}
PAIRES = ["EURUSD", "GBPUSD", "USDJPY", "USDCHF", "USDCAD", "AUDUSD", "NZDUSD", "EURGBP", "EURJPY", "EURCHF", "EURCAD",
          "EURAUD", "EURNZD", "GBPJPY", "GBPCHF", "GBPCAD", "GBPAUD", "GBPNZD", "AUDJPY", "AUDCHF", "AUDCAD", "AUDNZD",
          "NZDJPY", "NZDCHF", "NZDCAD", "CADJPY", "CADCHF", "CHFJPY"]
AVANT, APRES = 600, 3600
SURVIE, MAX_SORTIES, MIN_N = 0.85, 60, 6
COUL = {"high": 3, "med": 2, "medium": 2, "low": 1}


def norm_title(t):                                   # = idees.norm_title
    t = re.sub(r"\([^)]*\)", " ", (t or "").lower())
    return re.sub(r"\s+", " ", re.sub(r"[^a-z0-9/]", " ", t)).strip()


# ------------------------------------------------------------------ heures (sans tzdata, comme analyses/tz.py)
def _dim(y, m):
    d = datetime(y, m, calendar.monthrange(y, m)[1])
    return d - timedelta(days=(d.weekday() + 1) % 7)


def _nieme(y, m, n):
    d = datetime(y, m, 1)
    d += timedelta(days=(6 - d.weekday()) % 7)
    return d + timedelta(days=7 * (n - 1))


def _eu(u):
    return _dim(u.year, 3) + timedelta(hours=1) <= u < _dim(u.year, 10) + timedelta(hours=1)


def _us(u):
    return _nieme(u.year, 3, 2) + timedelta(hours=7) <= u < _nieme(u.year, 11, 1) + timedelta(hours=6)


def serveur_ftmo(p):
    """Heure de Paris (naïve) -> horodatage « heure serveur FTMO » des bases de bougies."""
    u = p - timedelta(hours=1)
    u = u - timedelta(hours=1) if _eu(u - timedelta(hours=1)) else u
    return calendar.timegm((u + timedelta(hours=3 if _us(u) else 2)).timetuple())


def _num(x):
    """'19.5K' / '-0.3%' / '1.2M' -> float, sinon None."""
    m = re.match(r"^\s*([-+]?\d+(?:\.\d+)?)\s*([KMBT%]?)", (x or "").replace(",", ""))
    return float(m.group(1)) if m else None


def _pct(a, q):
    a = sorted(a)
    if not a:
        return None
    k = (len(a) - 1) * q
    f = int(k)
    c = min(f + 1, len(a) - 1)
    return round(a[f] + (a[c] - a[f]) * (k - f), 1)


# ------------------------------------------------------------------ calendrier
def _couleurs_ff(v1):
    """(devise, titre normalisé) -> couleur du flux Forex Factory actuel (la plus récente)."""
    out = {}
    if not v1:
        return out
    c = sqlite3.connect(f"file:{Path(v1).as_posix()}?mode=ro", uri=True)
    try:
        for cur, ti, imp in c.execute("SELECT currency, title, ff_impact FROM economic_events WHERE source='Forex Factory' "
                                      "AND ff_impact IN ('low','med','high') ORDER BY dt_utc"):
            out[(cur, norm_title(ti))] = COUL[imp]
    finally:
        c.close()
    return out


def calendrier(v1=None):
    ff = _couleurs_ff(v1)
    c = sqlite3.connect(f"file:{EVENTS_CLEAN.as_posix()}?mode=ro", uri=True)
    ev, vus = [], set()
    try:
        for dtp, cur, ti, imp, act, prev in c.execute("SELECT dt_paris, currency, title, impact, actual, forecast FROM events_raw"):
            if cur not in DEVISES:
                continue
            try:
                p = datetime.fromisoformat(dtp)
            except (TypeError, ValueError):
                continue
            tn = norm_title(ti)
            if (cur, tn, p.date()) in vus:                   # même annonce en double (14:14 / 14:15)
                continue
            vus.add((cur, tn, p.date()))
            coul = ff.get((cur, tn)) or COUL.get((imp or "").lower(), 0)
            ev.append({"p": p, "cur": cur, "tn": tn, "titre": ti, "coul": coul, "act": _num(act), "prev": _num(prev)})
    finally:
        c.close()
    ev.sort(key=lambda e: e["p"])
    return ev


# ------------------------------------------------------------------ mesure
def _mesure(db, pt, pip, t0):
    ref = db.execute("SELECT bc, ac FROM m1 WHERE t < ? ORDER BY t DESC LIMIT 1", (t0 - AVANT,)).fetchone()
    w = db.execute("SELECT t, bh, bl, ah, al, bc, ac FROM m1 WHERE t >= ? AND t < ?", (t0 - AVANT, t0 + APRES)).fetchall()
    if not ref or len(w) < 10 or ref[0] <= 0 or ref[1] <= 0:
        return None
    rb, ra = ref
    lo = (rb - min(x[2] for x in w)) * pt / pip
    sh = (max(x[3] for x in w) - ra) * pt / pip + (ra - rb) * pt / pip
    sp = [max(x[3] - x[1], x[4] - x[2], x[6] - x[5]) * pt / pip for x in w if t0 - 120 <= x[0] <= t0 + 300]
    return round(lo, 2), round(sh, 2), round(max(sp), 2) if sp else 0.0


def construire(v1=None, paires=PAIRES, log=print):
    ev = calendrier(v1)
    fin = None
    out = {}
    for pair in paires:
        f = BOUGIES / f"{pair}.db"
        if not f.exists():
            log(f"{pair} : pas de bougies")
            continue
        db = sqlite3.connect(f"file:{f.as_posix()}?mode=ro", uri=True)
        pt = float(dict(db.execute("SELECT k, v FROM meta")).get("point") or 1e-5)
        pip = 0.01 if "JPY" in pair else 0.0001
        dmax = db.execute("SELECT MAX(t) FROM m1").fetchone()[0]
        curs = {"USD", pair[:3], pair[3:]}
        mes = [e for e in ev if e["cur"] in curs]                 # déjà trié par heure
        temps = [e["p"] for e in mes]
        par_news = {}
        for e in mes:
            if e["coul"] >= 1:
                par_news.setdefault((e["cur"], e["tn"]), []).append(e)
        t1 = time.time()
        for (cur, tn), L in par_news.items():
            coul = max(e["coul"] for e in L)
            propres, total, polluees, causes = [], 0, 0, {}
            for e in L:
                if not (7 <= e["p"].hour and (e["p"].hour, e["p"].minute) <= (21, 50)):
                    continue                                 # nuit : la fenêtre attraperait le spread du rollover (23 h)
                t0 = serveur_ftmo(e["p"])
                if t0 + APRES > dmax:
                    continue
                total += 1
                a, b = e["p"] - timedelta(seconds=AVANT), e["p"] + timedelta(seconds=APRES)
                pol = [x for x in mes[bisect.bisect_left(temps, a):bisect.bisect_right(temps, b)] if (x["cur"], x["tn"]) != (cur, tn) and x["coul"] >= 1
                       and (x["coul"] > coul or (x["coul"] == coul and abs((x["p"] - e["p"]).total_seconds()) >= 60))]
                if pol:
                    polluees += 1
                    for x in {f"{x['cur']} {x['titre']}" for x in pol}:
                        causes[x] = causes.get(x, 0) + 1
                    continue
                m = _mesure(db, pt, pip, t0)
                if m:
                    propres.append((e, m))
            garde = propres[-MAX_SORTIES:]
            lo, sh, spk = [m[0] for _, m in garde], [m[1] for _, m in garde], [m[2] for _, m in garde]
            # idée de Tim : pile sur la prévision vs surprise (sur toutes les sorties propres mesurées)
            pile = [max(m[0], m[1]) for e, m in propres if e["act"] is not None and e["prev"] is not None and e["act"] == e["prev"]]
            surp = [max(m[0], m[1]) for e, m in propres if e["act"] is not None and e["prev"] is not None and e["act"] != e["prev"]]
            out[f"{pair}|{cur}|{tn}"] = {
                "titre": L[-1]["titre"], "couleur": coul, "n": len(lo), "total": total, "polluees": polluees,
                "causes": sorted(causes.items(), key=lambda x: -x[1])[:5],
                "long_req": _pct(lo, SURVIE), "short_req": _pct(sh, SURVIE), "long_p95": _pct(lo, .95), "short_p95": _pct(sh, .95),
                "spread_p85": _pct(spk, .85), "survie": SURVIE,
                "pile": [round(statistics.median(pile), 1), len(pile)] if pile else None,
                "surprise": [round(statistics.median(surp), 1), len(surp)] if surp else None}
        fin = max(fin or 0, dmax)
        db.close()
        log(f"{pair} : {len(par_news)} news en {time.time() - t1:.0f} s")
    return {"le": int(time.time()), "bougies_jusqu_a": datetime.utcfromtimestamp(fin).strftime("%Y-%m-%d") if fin else None,
            "source": "bougies M1 bid/ask FTMO", "news": out}


if __name__ == "__main__":
    v1 = sys.argv[1] if len(sys.argv) > 1 else None
    if not v1:
        cands = sorted((Path(__file__).resolve().parent.parent / "donnees").glob("v1_*_copie.db"))
        v1 = str(cands[0]) if cands else None
    d = construire(v1)
    with gzip.open(SORTIE, "wt", encoding="utf-8") as f:
        json.dump(d, f, ensure_ascii=False, separators=(",", ":"))
    print(f"{len(d['news'])} lignes -> {SORTIE} ({SORTIE.stat().st_size // 1024} Ko)")
