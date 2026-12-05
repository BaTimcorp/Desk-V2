# -*- coding: utf-8 -*-
"""Annonces économiques + notifications.

Même recette que la V1 (calendar_fetch.py) : Forex Factory (semaine en cours + suivante) = colonne
vertébrale, enrichi par Investing.com (étoiles 2★/3★). Impact final : FF rouge OU 3★ = forte,
FF orange OU 2★ = moyenne, sinon faible. Les Investing 3★ absents de FF sont ajoutés.
Relu au plus toutes les 30 min (FF limite les appels). Heures renvoyées en UTC (horodatage) :
la page les affiche en heure de Paris.
"""
import html as htmllib
import json
import os
import re
import threading
import time
import urllib.request
from datetime import datetime, timezone

FF_URLS = [os.environ.get("DESKV2_FF_URL") or "https://nfs.faireconomy.media/ff_calendar_thisweek.json",   # variable = tests
           "https://nfs.faireconomy.media/ff_calendar_nextweek.json"]
TV_URL = "https://economic-calendar.tradingview.com/events"   # semaine suivante : FF ne publie que la semaine en cours
TV_PAYS = "US,EU,DE,FR,IT,GB,JP,CH,CA,AU,NZ"
TV_IMPACT = {1: "forte", 0: "faible", -1: "faible"}   # « moyenne » TradingView = enchères, maïs… : rangées en faible (Tim 05/12)
INV_URL = "https://www.investing.com/economic-calendar/Service/getCalendarFilteredData"
INV_PAYS = ["5", "72", "17", "22", "10", "26", "4", "35", "12", "6", "25", "43"]   # mêmes pays que la V1
MAJEURES = {"USD", "EUR", "GBP", "JPY", "CHF", "CAD", "AUD", "NZD"}
FF_IMPACT = {"High": "forte", "Medium": "moyenne", "Low": "faible", "Holiday": "ferie"}
_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36"
_cache = {"t": 0, "data": [], "erreur": None, "source": "", "lu": 0, "sources": {}}
_verrou = threading.Lock()      # un seul téléchargement à la fois : Forex Factory renvoie « 429 Rate Limited »
                                # dès quelques appels rapprochés depuis la même connexion (vu le 04/12)
CLE_META = "calendrier_ff"      # dernier calendrier lu, gardé dans desk.db (et dans la sauvegarde du desk en ligne)


def _sauver(data, src):
    try:
        from . import stockage
        db = stockage.connexion()
        try:
            with db:
                db.execute("INSERT OR REPLACE INTO meta(cle, valeur) VALUES (?,?)",
                           (CLE_META, json.dumps({"lu": int(time.time()), "source": src, "data": data})))
        finally:
            db.close()
    except Exception:
        pass


def _relire():
    """Dernier calendrier enregistré, s'il couvre encore la semaine (après un redémarrage du desk en ligne)."""
    try:
        from . import stockage
        db = stockage.connexion()
        try:
            r = db.execute("SELECT valeur FROM meta WHERE cle=?", (CLE_META,)).fetchone()
        finally:
            db.close()
        d = json.loads(r["valeur"]) if r else None
    except Exception:
        return None
    if not d or not d.get("data") or max(e["t"] for e in d["data"]) < time.time():
        return None
    return d


def _agent_present():
    try:
        from . import distant
        return any(a.get("calendar") for a in distant.agent_status().values())
    except Exception:
        return False

# devises qui font bouger un symbole (paires FX = les 2 devises ; or, indices = devise du marché)
SYMBOLES = {"XAU": ["USD"], "XAG": ["USD"], "NAS": ["USD"], "US30": ["USD"], "US500": ["USD"], "SPX": ["USD"],
            "US100": ["USD"], "USOIL": ["USD"], "GER": ["EUR"], "DE40": ["EUR"], "DAX": ["EUR"], "EU50": ["EUR"],
            "FRA": ["EUR"], "UK100": ["GBP"], "JP225": ["JPY"], "JPN": ["JPY"], "AUS200": ["AUD"], "BTC": ["USD"]}


def symbole_base(sym):
    """Nom « nu » d'un symbole, quel que soit le broker : EURUSD.r, EURUSDm, FX.EURUSD, eurusd-pro -> EURUSD.
    Or, indices : suffixe retiré aussi (XAUUSD.r -> XAUUSD, GER40.cash -> GER40)."""
    s = (sym or "").upper()
    lettres = re.sub(r"[^A-Z]", " ", s)
    for mot in lettres.split():
        for i in range(len(mot) - 5):
            if mot[i:i + 3] in MAJEURES and mot[i + 3:i + 6] in MAJEURES:
                return mot[i:i + 6]
    morceaux = [m for m in re.split(r"[.\-_#!+ ]", s) if m]      # XAUUSD.r -> XAUUSD, US30.cash -> US30
    return max(morceaux, key=len) if morceaux else s


def devises_du_symbole(sym):
    s = symbole_base(sym)
    for k, v in SYMBOLES.items():
        if s.startswith(k):
            return v
    return [x for x in (s[:3], s[3:6]) if x in MAJEURES]


def _get(url, data=None, headers=None, timeout=15):
    req = urllib.request.Request(url, data=data, headers={"User-Agent": _UA, **(headers or {})})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read().decode("utf-8", "replace")


def _forex_factory():
    out, ok, flux = [], False, []
    for url in FF_URLS:
        try:
            flux.append(json.loads(_get(url)))
            ok = True
        except Exception:
            continue
    if not ok:                  # desk en ligne : Forex Factory bloque les IP d'hébergeur -> l'agent d'un PC télécharge
        try:
            from . import stockage
            if stockage.EN_LIGNE:
                from . import distant
                r = distant.ff_calendar() or {}
                flux = [x for x in (r.get("this"), r.get("next")) if isinstance(x, list)]
                ok = bool(flux)
        except Exception:
            pass
    for brut in flux:
        for ev in brut if isinstance(brut, list) else []:
            dev = (ev.get("country") or "").upper()
            if dev not in MAJEURES:
                continue
            try:
                t = int(datetime.fromisoformat((ev.get("date") or "").replace("Z", "+00:00")).timestamp())
            except ValueError:
                continue
            out.append({"t": t, "devise": dev, "ff": FF_IMPACT.get(ev.get("impact", ""), "faible"),
                        "titre": (ev.get("title") or "").strip(), "prevision": ev.get("forecast") or "",
                        "precedent": ev.get("previous") or "", "reel": ev.get("actual") or ""})
    return out, ok


def _tradingview(debut, fin):
    """Annonces de TradingView entre 2 horodatages (Tim 05/12 : le samedi, FF n'a pas encore lundi ;
    son fichier « semaine prochaine » n'existe plus : 404)."""
    q = (f"?from={datetime.fromtimestamp(debut, timezone.utc):%Y-%m-%dT%H:%M:%S.000Z}"
         f"&to={datetime.fromtimestamp(fin, timezone.utc):%Y-%m-%dT%H:%M:%S.000Z}&countries={TV_PAYS}")
    try:
        brut = json.loads(_get(TV_URL + q, headers={"Origin": "https://www.tradingview.com"}))
    except Exception:
        return [], False
    out = []
    for ev in brut.get("result", []) if isinstance(brut, dict) else []:
        dev = (ev.get("currency") or "").upper()
        if dev not in MAJEURES:
            continue
        try:
            t = int(datetime.fromisoformat((ev.get("date") or "").replace("Z", "+00:00")).timestamp())
        except ValueError:
            continue
        f = lambda k: "" if ev.get(k) is None else f"{ev[k]:g}{ev.get('scale') or ''}{ev.get('unit') or ''}" if isinstance(ev[k], (int, float)) else str(ev[k])
        out.append({"t": t, "devise": dev, "ff": "", "etoiles": 0, "impact": TV_IMPACT.get(ev.get("importance"), "faible"),
                    "titre": (ev.get("title") or "").strip(), "prevision": f("forecast"), "precedent": f("previous"),
                    "reel": f("actual"), "source": "TradingView"})
    return out, True


def _cellule(ligne, motif):
    m = re.search(motif, ligne, re.S)
    return htmllib.unescape(re.sub(r"<[^>]+>", "", m.group(1))).strip() if m else ""


def _investing():
    """{(t, devise): {etoiles, titre, prevision, precedent, reel}} — 2★ et 3★ seulement (comme la V1)."""
    out, ok = {}, False
    for onglet in ("thisWeek", "nextWeek"):
        corps = "&".join([f"country%5B%5D={c}" for c in INV_PAYS] + ["importance%5B%5D=2", "importance%5B%5D=3",
                          "timeZone=55", "timeFilter=timeOnly", f"currentTab={onglet}", "limit_from=0"])
        try:
            data = json.loads(_get(INV_URL, corps.encode(), {
                "X-Requested-With": "XMLHttpRequest", "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "*/*", "Referer": "https://www.investing.com/economic-calendar/"}, 20)).get("data", "")
            ok = True
        except Exception:
            continue
        for ligne in re.findall(r'<tr id="eventRowId_\d+".*?</tr>', data, re.S):
            m_dt = re.search(r'data-event-datetime="([^"]+)"', ligne)
            m_dev = re.search(r'flagCur[^"]*">.*?</span>\s*([A-Z]{3})\s*</td>', ligne, re.S)
            m_et = re.search(r'data-img_key="bull(\d)"', ligne)
            if not (m_dt and m_dev and m_et) or m_dev.group(1) not in MAJEURES:
                continue
            try:
                t = int(datetime.strptime(m_dt.group(1), "%Y/%m/%d %H:%M:%S").replace(tzinfo=timezone.utc).timestamp())
            except ValueError:
                continue
            m_t = re.search(r'<td class="left event"[^>]*>\s*(?:<a[^>]*>)?\s*(.*?)\s*(?:</a>|<span|</td>)', ligne, re.S)
            rec = {"etoiles": int(m_et.group(1)),
                   "titre": htmllib.unescape(re.sub(r"\s+", " ", m_t.group(1))).strip() if m_t else "",
                   "reel": _cellule(ligne, r'eventActual_\d+"[^>]*>(.*?)</td>'),
                   "prevision": _cellule(ligne, r'-forecast[^"]*"[^>]*>(.*?)</td>'),
                   "precedent": _cellule(ligne, r'-previous"[^>]*>(.*?)</td>')}
            cle = (t, m_dev.group(1))
            if cle not in out or rec["etoiles"] > out[cle]["etoiles"]:
                out[cle] = rec
    return out, ok


def semaine(forcer=False):
    """Annonces des 2 semaines (8 devises majeures), triées par heure. forcer : bouton « Rafraîchir »
    (au plus 1 fois par minute, Forex Factory bloque sinon). Si Forex Factory ne répond pas, on garde le
    dernier calendrier lu (même après un redémarrage) : l'erreur ne s'affiche que s'il n'y a rien du tout."""
    if not _cache["data"] and not _cache["t"]:
        d = _relire()
        if d:
            _cache.update(data=d["data"], source=d.get("source", ""), lu=d["lu"])
    age = time.time() - _cache["t"]
    if (age < 1800 or (forcer and age < 60)) and (_cache["data"] or _cache["erreur"]):
        return _cache["data"], _cache["erreur"]
    if not _verrou.acquire(blocking=False):         # un autre appel télécharge déjà : on rend ce qu'on a
        return _cache["data"], _cache["erreur"]
    try:
        return _telecharger()
    finally:
        _verrou.release()


def _telecharger():
    ff, ff_ok = _forex_factory()
    if not ff_ok and not _cache["data"]:            # rien du tout : TradingView seul, en attendant FF
        tv, tv_ok = _tradingview(time.time() - 86400, time.time() + 8 * 86400)
        if tv_ok and tv:
            _cache.update(t=time.time() - 1500, data=tv, erreur=None, source="TradingView (Forex Factory pas encore lu)",
                          lu=int(time.time()), sources={"ff": False, "tv": True})   # FF : nouvel essai dans 5 min
            return _cache["data"], None
    if not ff_ok:                                   # sans FF on garde l'ancien calendrier (comme la V1)
        from . import stockage
        if _cache["data"]:
            err = None                              # on montre le dernier calendrier lu, sans bandeau
        elif not stockage.EN_LIGNE:
            err = "Forex Factory indisponible (pas d'internet ?)"
        elif not _agent_present():
            err = "Calendrier en attente de l'agent MT5 : lance-le sur ton PC (raccourci « Desk Trading »)"
        else:
            err = "Forex Factory limite les téléchargements : nouvel essai dans 5 min"
        _cache.update(t=time.time() - 1500, erreur=err, sources={**_cache.get("sources", {}), "ff": False})   # nouvel essai dans 5 min
        return _cache["data"], _cache["erreur"]
    inv, inv_ok = _investing()
    out, pris = [], set()
    for e in ff:
        i = inv.get((e["t"], e["devise"]))
        et = i["etoiles"] if i else 0
        if i:
            pris.add((e["t"], e["devise"]))
        imp = ("ferie" if e["ff"] == "ferie" else "forte" if e["ff"] == "forte" or et == 3
               else "moyenne" if e["ff"] == "moyenne" or et == 2 else "faible")
        out.append({**e, "etoiles": et, "impact": imp,
                    "reel": e["reel"] or (i or {}).get("reel", ""),
                    "source": "FF+Investing" if i else "Forex Factory"})
    for (t, dev), i in inv.items():                 # Investing 3★ que FF n'a pas (ou note plus bas)
        if (t, dev) not in pris and i["etoiles"] == 3:
            out.append({"t": t, "devise": dev, "ff": "", "etoiles": 3, "impact": "forte", "titre": i["titre"],
                        "prevision": i["prevision"], "precedent": i["precedent"], "reel": i["reel"],
                        "source": "Investing"})
    # TradingView pour ce que FF n'a pas encore (la semaine suivante) : 8 jours après la dernière annonce FF
    fin_ff = max((e["t"] for e in ff), default=int(time.time()))
    tv, tv_ok = _tradingview(fin_ff + 60, max(fin_ff, int(time.time())) + 8 * 86400)
    out += tv
    out.sort(key=lambda e: e["t"])
    src = "Forex Factory" + (" + Investing" if inv_ok else "") + (" + TradingView (semaine suivante)" if tv_ok else "")
    _cache.update(t=time.time(), data=out, erreur=None, source=src, lu=int(time.time()),
                  sources={"ff": True, "inv": inv_ok, "tv": tv_ok})
    _sauver(out, src)
    return out, None


def source():
    return _cache["source"]


def notifications(positions, dash, annonces, maintenant=None):
    """Alertes du moment, de la plus urgente à la moins urgente. niveau : haut | moyen | info."""
    now = maintenant if maintenant is not None else time.time()
    out = []
    fortes = [a for a in annonces if a["impact"] == "forte"]
    # 1) annonce forte imminente
    for a in fortes:
        mins = (a["t"] - now) / 60
        if 0 <= mins <= 60:
            out.append({"niveau": "haut", "titre": f"{a['titre']} ({a['devise']}) dans {int(mins)} min",
                        "detail": "Annonce à fort impact", "cle": f"news:{a['t']}:{a['devise']}"})
    # 2) position exposée à une annonce forte de sa devise dans les 24 h
    for p in positions:
        devs = devises_du_symbole(p.get("symbole"))
        prochaine = next((a for a in fortes if a["devise"] in devs and 0 <= a["t"] - now <= 86400), None)
        if prochaine:
            h = (prochaine["t"] - now) / 3600
            quand = f"dans {int(h * 60)} min" if h < 1 else f"dans {h:.0f} h"
            out.append({"niveau": "haut" if h < 3 else "moyen",
                        "titre": f"{p['symbole']} exposé à une annonce {prochaine['devise']}",
                        "detail": f"{prochaine['titre']} {quand}", "cle": f"expo:{p['ticket']}:{prochaine['t']}"})
    # 3) position sans stop
    for p in positions:
        if not p.get("sl"):
            out.append({"niveau": "haut", "titre": f"{p['symbole']} : pas de stop loss",
                        "detail": "Position ouverte sans SL sur MT5", "cle": f"sl:{p['ticket']}"})
    # 4) drawdown proche de la limite
    dd, lim = abs(dash.get("drawdown_pct") or 0), dash.get("drawdown_limite_pct") or 10
    if lim and dd >= 0.5 * lim:
        out.append({"niveau": "haut" if dd >= 0.7 * lim else "moyen",
                    "titre": f"Drawdown à −{dd:.2f} % (limite −{lim:g} %)",
                    "detail": f"{dd / lim * 100:.0f} % de la limite consommée", "cle": "dd"})
    # 5) positions ouvertes le vendredi après-midi (week-end)
    utc = datetime.fromtimestamp(now, timezone.utc)
    if positions and utc.weekday() == 4 and utc.hour >= 15:
        out.append({"niveau": "moyen", "titre": f"{len(positions)} position(s) ouverte(s) avant le week-end",
                    "detail": "Vendredi : pense à clôturer ou à sécuriser", "cle": "weekend"})
    ordre = {"haut": 0, "moyen": 1, "info": 2}
    return sorted(out, key=lambda n: ordre[n["niveau"]])
