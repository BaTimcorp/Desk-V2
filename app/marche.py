# -*- coding: utf-8 -*-
"""Données de marché de la V1 pour les onglets « Danger news » et « Rollover » — LECTURE SEULE.

Les 3 bases sont construites par la V1 et synchronisées par Google Drive sur le PC :
  <Mon Drive>/Desk Trading/marche/news_danger.db   (réaction historique des paires à chaque annonce)
  <Mon Drive>/Desk Trading/marche/news_ftmo.db     (réactions réelles FTMO : mèche, spread, retournement)
  <Mon Drive>/Desk Trading/marche/rollover.db      (mèches + spread au rollover, nuit par nuit)
Comme pour les backtests : on COPIE le fichier dans %USERPROFILE%\\.deskv2\\data (seulement s'il a changé)
et on lit la copie. Rien n'est jamais écrit côté V1.

Les calculs sont repris tels quels de la V1 : main.py (news-danger, pair-upcoming, trades-news-verdict,
rollover/positions), news_verdict.py et rollover.py.
"""
import json
import re
import shutil
import sqlite3
import statistics as st
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import annonces, stockage

_DOSSIER = {"chemin": None}


def configurer(config, racine):
    perso = (config.get("v1_marche") or "").strip()
    _DOSSIER["chemin"] = Path(perso) if perso else stockage.dossier_v1(racine) / "marche"


def base(nom):
    """Chemin de la COPIE locale de <nom>.db (recopiée si l'original du Drive a changé), ou None."""
    src = (_DOSSIER["chemin"] or Path(".")) / f"{nom}.db"
    if not src.exists():
        return None
    stockage.DOSSIER.mkdir(parents=True, exist_ok=True)
    dst = stockage.DOSSIER / f"v1_{nom}_copie.db"
    try:
        if not dst.exists() or src.stat().st_mtime > dst.stat().st_mtime + 1 or src.stat().st_size != dst.stat().st_size:
            shutil.copy2(src, dst)
    except OSError:
        if not dst.exists():
            return None
    return dst


def _ro(nom):
    p = base(nom)
    if not p:
        return None
    c = sqlite3.connect(f"file:{p.as_posix()}?mode=ro", uri=True)
    c.row_factory = sqlite3.Row
    return c


def manquantes():
    return [n for n in ("news_danger", "news_ftmo", "rollover") if not ((_DOSSIER["chemin"] or Path(".")) / f"{n}.db").exists()]


# ------------------------------------------------------------------ heure de Paris (sans tzdata)
def _dernier_dimanche(an, mois):
    d = datetime(an, mois + 1, 1) - timedelta(days=1) if mois < 12 else datetime(an, 12, 31)
    return d - timedelta(days=(d.weekday() + 1) % 7)


def paris(t):
    """Horodatage UTC → datetime naïf heure de Paris (CET/CEST, règle européenne)."""
    u = datetime.fromtimestamp(t, timezone.utc).replace(tzinfo=None)
    debut = _dernier_dimanche(u.year, 3).replace(hour=1)
    fin = _dernier_dimanche(u.year, 10).replace(hour=1)
    return u + timedelta(hours=2 if debut <= u < fin else 1)


# ------------------------------------------------------------------ Danger news (main.py V1)
DGR_DEFAUTS = {"spike_lvl": 1.8, "spike_p": 0.10, "rev_thr": 0.5, "rev_p": 0.45}
_NORM = {}


def devises_paire(sym):
    s = annonces.symbole_base(sym)
    return {"USD", s[:3], s[3:6]} if len(s) >= 6 else {"USD"}


def _norm_news_title(t):
    s = (t or "").lower()
    s = re.sub(r"\(\s*m\s*/?\s*o\s*/?\s*m\s*\)", " m/m ", s)
    s = re.sub(r"\(\s*q\s*/?\s*o\s*/?\s*q\s*\)", " q/q ", s)
    s = re.sub(r"\(\s*y\s*/?\s*o\s*/?\s*y\s*\)", " y/y ", s)
    kind = next((k for k in ("prelim", "final", "flash", "advance") if k in s), "")
    s = re.sub(r"\([^)]*\)", " ", s)
    s = s.replace("s&p global", "flash")
    s = re.sub(r"(\d+)\s*-?\s*year\s+(?:note|bond)\s+auction", r"\1-y bond auction", s)
    s = s.replace("m/m", "mm").replace("y/y", "yy").replace("q/q", "qq")
    s = re.sub(r"[^a-z0-9 ]", " ", s)
    s = re.sub(r"\s+", " ", s).strip()
    if kind and kind not in s.split():
        s = (s + " " + kind).strip()
    return s


def _norm_index(conn):
    p = base("news_danger")
    mt = p.stat().st_mtime if p else 0
    c = _NORM.get("idx")
    if c and c[0] == mt:
        return c[1]
    idx = {}
    for cur, title in conn.execute("SELECT DISTINCT currency,title FROM news_danger"):
        idx.setdefault((cur, _norm_news_title(title)), title)
    _NORM["idx"] = (mt, idx)
    return idx


def _arr(d, k):
    return [round(v, 2) for v in (d.get(k) or []) if v is not None]


def news_danger(pair=""):
    conn = _ro("news_danger")
    if not conn:
        return None
    try:
        if pair:
            rs = conn.execute("SELECT currency,title,impact,stars,n,amp30_med,raw FROM news_danger WHERE pair=?",
                              (pair.upper(),)).fetchall()
        else:
            rs = conn.execute("SELECT currency,title,impact,stars,n,amp30_med,raw FROM news_danger LIMIT 500").fetchall()
    finally:
        conn.close()
    items = []
    for r in rs:
        try:
            raw = json.loads(r["raw"])
        except Exception:
            raw = {}
        items.append({"currency": r["currency"], "title": r["title"], "impact": r["impact"] or "",
                      "stars": r["stars"] or 0, "n": r["n"], "amp_med": r["amp30_med"],
                      "a": _arr(raw, "amp30"), "r2": _arr(raw, "rev2h"), "r4": _arr(raw, "rev4h")})
    return {"pair": pair.upper(), "items": items}


def _lookup(conn, cur, title, pair):
    if not conn:
        return None
    r = conn.execute("SELECT n,amp30_med,raw FROM news_danger WHERE currency=? AND title=? AND pair=?",
                     (cur, title, pair)).fetchone()
    if not r:
        alt = _norm_index(conn).get((cur, _norm_news_title(title)))
        if alt and alt != title:
            r = conn.execute("SELECT n,amp30_med,raw FROM news_danger WHERE currency=? AND title=? AND pair=?",
                             (cur, alt, pair)).fetchone()
        if not r:
            return None
    try:
        raw = json.loads(r["raw"])
    except Exception:
        raw = {}
    return {"n": r["n"], "med": r["amp30_med"], "a": _arr(raw, "amp30"), "r2": _arr(raw, "rev2h"), "r4": _arr(raw, "rev4h")}


def _fortes_a_venir(pair, hours):
    """News fortes (FF rouge/orange OU Investing 3★) à venir sur la paire + USD (= _news_window de la V1)."""
    curs = devises_paire(pair)
    data, _ = annonces.semaine()
    now = time.time()
    out = []
    for e in data:
        if e["devise"] not in curs or not (e.get("ff") in ("forte", "moyenne") or (e.get("etoiles") or 0) >= 3):
            continue
        dm = (e["t"] - now) / 60
        if 0 <= dm <= hours * 60:
            out.append({"dt": paris(e["t"]).isoformat(timespec="minutes"), "t": e["t"], "currency": e["devise"],
                        "title": e["titre"], "impact": "high" if (e.get("ff") == "forte" or (e.get("etoiles") or 0) >= 3) else "med",
                        "stars": e.get("etoiles") or 0, "delta_min": round(dm)})
    return out


def danger_upcoming(pair, hours):
    conn = _ro("news_danger")
    try:
        return [{**n, "dgr": _lookup(conn, n["currency"], n["title"], pair)} for n in _fortes_a_venir(pair, hours)]
    finally:
        if conn:
            conn.close()


def _pos_cle(p):
    return (annonces.symbole_base(p["symbole"]), "short" if p["sens"] == "SELL" else "long")


def trades_danger(positions):
    vus, out = set(), []
    for p in positions:
        sym, direction = _pos_cle(p)
        if (sym, direction) in vus:
            continue
        vus.add((sym, direction))
        out.append({"symbol": sym, "direction": direction, "upcoming": danger_upcoming(sym, 48)})
    return {"trades": out, "defaults": DGR_DEFAUTS}


# ------------------------------------------------------------------ Verdict FTMO (news_verdict.py V1)
N_MIN = 8
_KPAIR = {}


def _norm_title(t):
    t = (t or "").lower()
    t = re.sub(r"\b(mom|m/m)\b", "mm", t); t = re.sub(r"\b(yoy|y/y)\b", "yy", t); t = re.sub(r"\b(qoq|q/q)\b", "qq", t)
    kind = next((k for k in ("prelim", "final", "flash", "advance") if k in t), "")
    t = re.sub(r"\([^)]*\)", " ", t); t = re.sub(r"[^a-z0-9 ]", " ", t); t = re.sub(r"\s+", " ", t).strip()
    return (t + (" " + kind if kind else "")).strip()


def _pct_q(a, q):
    if not a:
        return None
    a = sorted(a)
    return a[min(len(a) - 1, int(q * len(a)))]


def _wilson_low(k, n, z=1.28):
    if n <= 0:
        return 0.0
    p = k / n
    d = 1 + z * z / n
    centre = p + z * z / (2 * n)
    marge = z * ((p * (1 - p) + z * z / (4 * n)) / n) ** 0.5
    return max(0.0, (centre - marge) / d)


def _pge(a, thr):
    if not a:
        return None
    k = sum(1 for x in a if x >= thr); n = len(a)
    return round(100 * k / n) if n >= 20 else round(100 * _wilson_low(k, n))


def _kpair():
    if _KPAIR:
        return _KPAIR
    try:
        hd, ft = _ro("news_danger"), _ro("news_ftmo")
        if not hd or not ft:
            return _KPAIR
        H = {}
        for r in hd.execute("SELECT currency,title,pair,amp30_pips_med FROM news_danger WHERE amp30_pips_med>0"):
            H[(r["currency"], _norm_title(r["title"]), r["pair"])] = r["amp30_pips_med"]
        agg = {}
        for r in ft.execute("SELECT event_key,pair,exc_up30,exc_dn30 FROM reactions WHERE anchor_conf>=1.5"):
            agg.setdefault((r["event_key"], r["pair"]), []).append(r["exc_up30"] + r["exc_dn30"])
        hd.close(); ft.close()
        per = {}
        for (ek, pair), amps in agg.items():
            cur, nt = ek.split("|", 1); h = H.get((cur, nt, pair))
            if h and h > 0:
                per.setdefault(pair, []).append(st.median(amps) / h)
        for pair, rs in per.items():
            _KPAIR[pair] = round(st.median(rs), 2)
    except Exception:
        pass
    return _KPAIR


def _hist_ref(currency, event_key, pair):
    nt = event_key.split("|", 1)[1]
    kp = _kpair()
    k = kp.get(pair, st.median(list(kp.values())) if kp else 0.7)
    try:
        hd = _ro("news_danger")
        if not hd:
            return None
        r = hd.execute("SELECT amp30_pips_med,amp30_med,amp30_p90,disp4h_p90,exc4h_med FROM news_danger "
                       "WHERE currency=? AND pair=? AND (title=? OR ?=lower(title))", (currency, pair, nt, nt)).fetchone()
        if not r:
            for row in hd.execute("SELECT title,amp30_pips_med,amp30_med,amp30_p90,disp4h_p90 FROM news_danger "
                                  "WHERE currency=? AND pair=?", (currency, pair)):
                if _norm_title(row["title"]) == nt:
                    r = row; break
        hd.close()
        if not r or not r["amp30_pips_med"]:
            return None
        ratio = (r["amp30_p90"] / r["amp30_med"]) if r["amp30_med"] else 1.5
        v = r["amp30_pips_med"] * 0.5 * ratio * k
        return {"stop_p85": round(v, 1), "rev_p85": round(v, 1), "k": k}
    except Exception:
        return None


def _ftmo_stats(event_key, pair, direction):
    try:
        ft = _ro("news_ftmo")
        rows = ft.execute("SELECT * FROM reactions WHERE event_key=? AND pair=? AND co_event=0", (event_key, pair)).fetchall() if ft else []
        if ft and not rows:
            rows = ft.execute("SELECT * FROM reactions WHERE event_key=? AND pair=?", (event_key, pair)).fetchall()
        if ft:
            ft.close()
    except Exception:
        rows = []
    if not rows:
        return None
    d1d = [r["disp1d"] for r in rows if ("disp1d" in r.keys() and r["disp1d"] is not None)]
    if direction == "long":
        stop_t = [r["exc_dn30"] for r in rows]
        rev = [max(0.0, -(r["disp4h"] or 0)) for r in rows]
        rev1d = [max(0.0, -x) for x in d1d]
    else:
        stop_t = [r["exc_up30"] + (r["spread_peak_pips"] or 0) for r in rows]
        rev = [max(0.0, (r["disp4h"] or 0)) for r in rows]
        rev1d = [max(0.0, x) for x in d1d]
    spread = [r["spread_peak_pips"] for r in rows if r["spread_peak_pips"] is not None]
    return {"n": len(rows), "stop_threat": stop_t, "rev": rev, "rev1d": rev1d, "spread": spread}


def _tag(risk):
    return "fermer" if risk >= 15 else "tenir"


def verdict(pair, direction, cushion, event_key, currency=None):
    d = _ftmo_stats(event_key, pair, direction)
    ref = _hist_ref(currency or event_key.split("|", 1)[0], event_key, pair)
    if d is None:
        if not ref:
            return {"verdict": "?", "note": "pas de données"}
        return {"verdict": "fermer" if ref["stop_p85"] >= cushion else "tenir", "source": "histdata×k (pas encore de FTMO)",
                "n": 0, "stopout_p85": ref["stop_p85"], "rev_p85": ref["rev_p85"], "cushion": cushion}
    stop_p, rev_p = _pge(d["stop_threat"], cushion), _pge(d["rev"], cushion)
    # binaire (Tim 09/12) : FERMER si la mèche à 85 % (spread compris) atteint le stop, sinon tenir. Plus de SERRER.
    out = {"verdict": "fermer" if (_pct_q(d["stop_threat"], .85) or 0) >= cushion else "tenir", "source": "FTMO" if d["n"] >= N_MIN else "FTMO (n faible)",
           "n": d["n"], "cushion": cushion,
           "stopout_p": stop_p, "stopout_p50": round(_pct_q(d["stop_threat"], .5), 1),
           "stopout_p85": round(_pct_q(d["stop_threat"], .85), 1),
           "rev_p": rev_p, "rev_p50": round(_pct_q(d["rev"], .5), 1), "rev_p85": round(_pct_q(d["rev"], .85), 1),
           "rev_rate": _pge(d["rev"], 5),
           "spread_p85": round(_pct_q(d["spread"], .85), 2) if d["spread"] else None}
    if d.get("rev1d"):
        out["rev1d_p85"] = round(_pct_q(d["rev1d"], .85), 1)
        out["rev1d_rate"] = _pge(d["rev1d"], 8)
    if d["n"] < N_MIN and ref:
        out["hist_ref_p85"] = ref["stop_p85"]
        if ref["stop_p85"] >= cushion and out["verdict"] == "tenir":
            out["verdict"] = "fermer"; out["floored"] = "hist"
    return out


_RANG = {"fermer": 0, "tenir": 2, "?": 3}


def trades_news_verdict(positions, hours=48, cushion_default=20.0):
    agg = {}
    for p in positions:
        sym, direction = _pos_cle(p)
        pip = 0.01 if "JPY" in sym else 0.0001
        price = p.get("prix") or p.get("entree")
        cushion = round(abs(price - p["sl"]) / pip, 1) if (price and p.get("sl")) else cushion_default
        cur = agg.get((sym, direction))
        if cur is None or cushion < cur["cushion_pips"]:
            agg[(sym, direction)] = {"symbol": sym, "direction": direction, "cushion_pips": cushion, "live_price": price}
    out = []
    for b in agg.values():
        news = []
        for n in danger_upcoming(b["symbol"], hours):
            v = verdict(b["symbol"], b["direction"], b["cushion_pips"], f'{n["currency"]}|{_norm_title(n["title"])}', n["currency"])
            news.append({"currency": n["currency"], "title": n["title"], "dt": n["dt"], "t": n["t"], "delta_min": n["delta_min"], **v})
        news.sort(key=lambda x: (_RANG.get(x.get("verdict"), 3), x.get("delta_min") or 9e9))
        out.append({**b, "n_close": len({x["dt"] for x in news if x.get("verdict") == "fermer"}), "news": news})
    return {"trades": out, "kpair_pairs": len(_kpair())}


# ------------------------------------------------------------------ Rollover (rollover.py V1)
PAIRS = ['EURUSD', 'GBPUSD', 'USDJPY', 'USDCHF', 'USDCAD', 'AUDUSD', 'NZDUSD', 'EURJPY', 'GBPJPY',
         'EURGBP', 'EURCHF', 'EURCAD', 'EURAUD', 'EURNZD', 'GBPCHF', 'GBPCAD', 'GBPAUD', 'GBPNZD',
         'AUDJPY', 'AUDCHF', 'AUDCAD', 'AUDNZD', 'NZDJPY', 'NZDCHF', 'NZDCAD', 'CADJPY', 'CADCHF', 'CHFJPY']
MAJORS = {'EURUSD', 'GBPUSD', 'USDCHF', 'USDCAD', 'AUDUSD', 'NZDUSD'}
NIGHT_LABEL = {1: "nuit du lundi", 2: "nuit du mardi", 3: "nuit du mercredi (triple-swap)", 4: "nuit du jeudi"}
CUSHION_LEVELS = [5, 10, 15, 20, 30, 40, 50, 75, 100]


def _pct(v, p):
    if not v:
        return 0.0
    v = sorted(v); k = (len(v) - 1) * p / 100; f = int(k)
    return v[f] if f + 1 >= len(v) else v[f] + (v[f + 1] - v[f]) * (k - f)


def _tier(worst):
    return "tranquille" if worst <= 15 else ("conditionnel" if worst <= 30 else "daytrade")


def _pair_type(p):
    return "major" if p in MAJORS else ("JPY" if "JPY" in p else "cross")


def _weeknights(conn, pair):
    return conn.execute("SELECT weekday, wick_up_pips, wick_dn_pips, spread_roll_pips FROM nights "
                        "WHERE pair=? AND weekday IN (1,2,3,4)", (pair,)).fetchall()


def _adverse(row, direction):
    _, up, dn, sp = row
    return dn if direction == "long" else (up + sp)


def _ro_verdict(s):
    if s is None:
        return ("—", "na")
    return ("TENIR", "ok") if s >= 90 else ("TENIR (limite)", "warn") if s >= 85 else ("FERMER 22h", "bad")


def rollover_summary(percentile=85):
    conn = _ro("rollover")
    if not conn:
        return None
    try:
        out = []
        for p in PAIRS:
            rws = _weeknights(conn, p)
            if not rws:
                out.append({"pair": p, "n": 0}); continue
            advL = sorted(_adverse(r, "long") for r in rws)
            advS = sorted(_adverse(r, "short") for r in rws)
            reqL, reqS = round(_pct(advL, percentile), 1), round(_pct(advS, percentile), 1)
            seuil = max(reqL, reqS)
            out.append({"pair": p, "n": len(rws), "type": _pair_type(p), "req_long": reqL, "req_short": reqS,
                        "seuil": seuil, "tier": _tier(seuil),
                        "wick_p90": round(_pct([max(r[1], r[2]) for r in rws], 90), 1),
                        "spread_med": round(st.median([r[3] for r in rws]), 1)})
        meta = conn.execute("SELECT value FROM meta WHERE key='last_harvest'").fetchone()
        return {"percentile": percentile, "last_harvest": meta[0] if meta else None, "pairs": out}
    finally:
        conn.close()


def survive(pair, direction, cushion_pips):
    pair = (pair or "").upper()
    conn = _ro("rollover")
    rws = _weeknights(conn, pair) if conn else []
    if conn:
        conn.close()
    if not rws:
        return {"pair": pair, "n": 0, "verdict": "pas de data", "color": "na", "direction": direction,
                "cushion": None if cushion_pips is None else round(cushion_pips, 1), "survival": None}
    adv = sorted(_adverse(r, direction) for r in rws)
    n = len(adv)
    surv = None if cushion_pips is None else round(100.0 * sum(1 for a in adv if a < cushion_pips) / n)
    label, color = _ro_verdict(surv)
    return {"pair": pair, "type": _pair_type(pair), "direction": direction, "n": n,
            "cushion": None if cushion_pips is None else round(cushion_pips, 1),
            "survival": surv, "verdict": label, "color": color,
            "req85": round(_pct(adv, 85), 1), "req90": round(_pct(adv, 90), 1),
            "req95": round(_pct(adv, 95), 1), "req99": round(_pct(adv, 99), 1)}


def pair_detail(pair):
    pair = (pair or "").upper()
    conn = _ro("rollover")
    if not conn:
        return {"pair": pair, "n": 0}
    try:
        rws = _weeknights(conn, pair)
        meta = conn.execute("SELECT value FROM meta WHERE key='last_harvest'").fetchone()
    finally:
        conn.close()
    if not rws:
        return {"pair": pair, "n": 0}
    out = {"pair": pair, "type": _pair_type(pair), "n": len(rws), "last_harvest": meta[0] if meta else None,
           "directions": {}, "weeknights": []}
    for direction in ("long", "short"):
        adv = sorted(_adverse(r, direction) for r in rws)
        n = len(adv)
        out["directions"][direction] = {
            "med": round(st.median(adv), 1), "req85": round(_pct(adv, 85), 1), "req90": round(_pct(adv, 90), 1),
            "req95": round(_pct(adv, 95), 1), "req99": round(_pct(adv, 99), 1), "max": round(max(adv), 1),
            "curve": [{"cushion": c, "survival": round(100.0 * sum(1 for a in adv if a < c) / n)} for c in CUSHION_LEVELS],
            "adv": [round(a, 1) for a in adv]}
    for wd in (1, 2, 3, 4):
        sub = [r for r in rws if r[0] == wd]
        if sub:
            worst = sorted(max(r[1], r[2]) + r[3] for r in sub)
            out["weeknights"].append({"weekday": wd, "label": NIGHT_LABEL[wd], "n": len(sub),
                                      "med": round(st.median(worst), 1), "p90": round(_pct(worst, 90), 1)})
    return out


def rollover_positions(positions):
    best, lots = {}, {}
    for p in positions:
        sym, direction = _pos_cle(p)
        pip = 0.01 if "JPY" in sym else 0.0001
        nd = 3 if pip == 0.01 else 5
        stop, last = p.get("sl"), p.get("prix")
        cushion = (((last - stop) if direction == "long" else (stop - last)) / pip) if (stop and last) else None
        r = survive(sym, direction, cushion)
        pivot = margin = None
        req = r.get("req85")
        if stop and req is not None:
            pivot = round(stop + req * pip, nd) if direction == "long" else round(stop - req * pip, nd)
            if cushion is not None:
                margin = round(cushion - req, 1)
        r.update({"symbol": sym, "entry": p.get("entree"), "stop": round(stop, nd) if stop else stop,
                  "last_price": round(last, nd) if last else last, "take_profit": p.get("tp"),
                  "pip": pip, "nd": nd, "pivot_price": pivot, "margin_pips": margin})
        k = (sym, direction)
        lots[k] = lots.get(k, 0) + 1
        cur = best.get(k)
        if (cur is None or (cur["cushion"] is None and r["cushion"] is not None)
                or (r["cushion"] is not None and cur["cushion"] is not None and r["cushion"] < cur["cushion"])):
            best[k] = r
    for k, r in best.items():
        r["lots"] = lots[k]
    return {"wed_tonight": paris(time.time()).weekday() == 2, "positions": list(best.values())}
