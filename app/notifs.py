# -*- coding: utf-8 -*-
"""Notifications du Dashboard (pas d'icône en haut : tout est dans le Dashboard). Liste validée par Baptiste le 27/11/2026.

  1  annonce forte dans moins de 60 min
  2  position exposée à une annonce forte de sa devise dans les 24 h
  3  position sans stop loss (haut) / sans take profit (moyen)
  4  drawdown global proche de la limite (50 % / 70 %) — affiche drawdown du jour ET global
  6  ordre stop annulé automatiquement (prix a touché le bas / haut de l'OB) — 6 h
  7  mercredi : positions ouvertes, triple swap cette nuit -> clôture avant 21 h
  8  trade à journaler (journal de la V1 : trade réel sans note) — lecture seule d'une copie de la base V1
 10  entrée en position (moins de 30 min) : risque réel en % du solde, R:R, au-dessus de la limite de risque ?
 12  Danger news : verdict FERMER / SERRER avant une annonce (48 h)
 13  Rollover : verdict FERMER 22 h (à partir de 16 h, heure de Paris)
 14  perte du jour proche de la limite journalière (50 % / 70 %) — affiche drawdown du jour ET global
 16  ordre stop à moins de X pips de se déclencher
 17  MT5 ne répond pas / pas relié au broker / « Algo Trading » coupé
 18  consommation Render de la V1 (comme avant : 4 Go, 5 Go gratuits, limite stricte 15 Go)
 11  chaque notification peut être supprimée (croix) : clé mémorisée par profil (table notifs_masquees)
Retirées : positions avant le week-end, trade loupé en brouillon, position à +1R.
"""
import json
import shutil
import sqlite3
import time
from pathlib import Path

from . import annonces, marche, mt5_source, ordres, stockage, surveillance
from .import_v1 import chemin_v1

ORDRE = {"haut": 0, "moyen": 1, "info": 2}
_copie_v1 = {}          # profil -> heure de la dernière copie de cockpit.db


def fr(x, dec=2):
    """Nombre à la française : 3,80 (virgule)."""
    return f"{x:.{dec}f}".replace(".", ",")


def _n(niveau, cle, titre, detail=""):
    return {"niveau": niveau, "cle": cle, "titre": titre, "detail": detail}


def _dans(minutes):
    m = int(minutes)
    return f"dans {m} min" if m < 60 else f"dans {m // 60} h{m % 60:02d}" if m % 60 else f"dans {m // 60} h"


# ------------------------------------------------------------------ données lues dans MT5 (sous le verrou MT5)
def lire_mt5(compte_cfg):
    """Terminal, droit aux ordres, ordres stop en attente (distance au déclenchement), risque des positions."""
    out = {"terminal": mt5_source.terminal() or {}, "ordres_stop": [], "risques": {}, "statut": {}}
    try:
        out["statut"] = ordres.statut(compte_cfg)
    except Exception:
        pass
    info = mt5_source.compte() or {}
    for o in mt5_source.ordres_en_attente():
        if o.get("type") not in (4, 5):
            continue
        try:
            i = ordres.infos(o["symbol"])
            achat = o["type"] == 4
            dist = ((o["price_open"] - i["ask"]) if achat else (i["bid"] - o["price_open"])) / i["pip"]
            out["ordres_stop"].append({"ticket": o["ticket"], "symbole": o["symbol"], "achat": achat,
                                       "prix": o["price_open"], "pips": round(dist, 1), "unite": "pips"})
        except Exception:
            continue
    for p in mt5_source.positions():
        if not p.get("sl"):
            continue
        try:
            i = ordres.infos(p["symbol"])
            risque = abs(p["price_open"] - p["sl"]) / i["tick_taille"] * i["tick_valeur"] * p["volume"]
            rr = abs(p["tp"] - p["price_open"]) / abs(p["price_open"] - p["sl"]) if p.get("tp") else None
            out["risques"][p["ticket"]] = {"risque": round(risque, 2),
                                           "pct": round(risque / info["balance"] * 100, 2) if info.get("balance") else None,
                                           "rr": round(rr, 2) if rr else None}
        except Exception:
            continue
    return out


# ------------------------------------------------------------------ V1 : trades à journaler (copie, lecture seule)
def _trades_a_journaler(config, racine, profil_v1):
    src = chemin_v1(config, racine, profil_v1)
    if not src.exists():
        return []
    copie = stockage.DOSSIER / f"v1_{profil_v1}_notifs.db"
    # recopiée au plus toutes les 5 min, et seulement si la V1 a changé
    a_jour = copie.exists() and (time.time() - _copie_v1.get(profil_v1, 0) < 300
                                 or src.stat().st_mtime <= copie.stat().st_mtime)
    if not a_jour:
        stockage.DOSSIER.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(src, copie)                     # la V1 n'est jamais ouverte directement
        _copie_v1[profil_v1] = time.time()
    db = sqlite3.connect(f"file:{copie.as_posix()}?mode=ro", uri=True)
    try:
        cols = [r[1] for r in db.execute("PRAGMA table_info(trades)")]
        if "kind" not in cols or "note" not in cols:
            return []
        lignes = db.execute("SELECT symbol FROM trades WHERE kind='real' AND TRIM(COALESCE(note,''))='' "
                            "ORDER BY COALESCE(closed_at, opened_at) DESC LIMIT 8").fetchall()
    finally:
        db.close()
    vus = []
    for (s,) in lignes:
        if s and s not in vus:
            vus.append(s)
    return vus


# ------------------------------------------------------------------ V1 : consommation Render (fichier tenu par la V1)
def _render(racine):
    f = stockage.dossier_v1(racine) / "conso_render.json"
    if not f.exists():
        return None
    try:
        d = json.loads(f.read_text(encoding="utf-8"))
    except (ValueError, OSError):
        return None
    if d.get("month") != time.strftime("%Y-%m"):
        return None
    return round((int(d.get("drive") or 0) + int(d.get("pages") or 0)) / 1e9, 2)


# ------------------------------------------------------------------ construction de la liste
def construire(d, liste_annonces, compte_cfg, config, racine, profil, mt5=None, erreur_mt5=None, maintenant=None):
    now = maintenant if maintenant is not None else time.time()
    paris = marche.paris(now)
    jour = paris.strftime("%Y-%m-%d")
    out = []
    positions = (d or {}).get("positions") or []
    fortes = [a for a in liste_annonces if a.get("impact") == "forte"]

    # 17. MT5
    if erreur_mt5:
        out.append(_n("haut", f"mt5:{jour}", "MT5 ne répond pas", f"{erreur_mt5} · le desk réessaie tout seul"))
    elif mt5:
        t = mt5.get("terminal") or {}
        if t and not t.get("connected", True):
            out.append(_n("haut", f"mt5broker:{jour}", "MT5 n'est plus relié au broker",
                          "Internet du PC coupé ? MT5 se reconnecte tout seul, les chiffres peuvent être en retard"))
        st = mt5.get("statut") or {}
        if st.get("autorise") and t and not t.get("trade_allowed", True):
            out.append(_n("moyen", f"algo:{jour}", "« Algo Trading » coupé dans MT5",
                          "Les ordres envoyés par le desk seront refusés : clique sur « Algo Trading » en haut de MT5"))

    # 1. annonce forte imminente
    for a in fortes:
        mins = (a["t"] - now) / 60
        if 0 <= mins <= 60:
            out.append(_n("haut", f"news:{a['t']}:{a['devise']}", f"{a['titre']} ({a['devise']}) {_dans(mins)}",
                          "Annonce à fort impact"))

    # 2. position exposée à une annonce forte dans les 24 h
    for p in positions:
        devs = annonces.devises_du_symbole(p.get("symbole"))
        a = next((a for a in fortes if a["devise"] in devs and 0 <= a["t"] - now <= 86400), None)
        if a:
            h = (a["t"] - now) / 3600
            out.append(_n("haut" if h < 3 else "moyen", f"expo:{p['ticket']}:{a['t']}",
                          f"{p['symbole']} exposé à une annonce {a['devise']}", f"{a['titre']} {_dans((a['t'] - now) / 60)}"))

    # 3. sans stop loss / sans take profit
    for p in positions:
        if not p.get("sl"):
            out.append(_n("haut", f"sl:{p['ticket']}", f"{p['symbole']} : pas de stop loss", "Position ouverte sans SL sur MT5"))
        if not p.get("tp"):
            out.append(_n("moyen", f"tp:{p['ticket']}", f"{p['symbole']} : pas de take profit", "Position ouverte sans TP sur MT5"))

    # 4 + 14. drawdown global et perte du jour (les deux chiffres dans chaque notification)
    if d:
        dd = abs(min(0.0, d.get("drawdown_pct") or 0))
        lim = float(d.get("drawdown_limite_pct") or 10)
        jr = abs(min(0.0, d.get("perte_jour_pct") or 0))                 # en % du capital de départ (FTMO)
        lim_j = float(compte_cfg.get("perte_jour_max_pct") or config.get("perte_jour_max_pct") or 5)
        dev = d.get("devise") or ""
        deux = (f"Jour : −{fr(jr)} % ({fr(abs(d.get('perte_jour') or 0))} {dev}, limite −{lim_j:g} %) · "
                f"Global : −{fr(dd)} % ({fr(abs(d.get('perte_globale') or 0))} {dev}, limite −{lim:g} %) — depuis le capital de départ")
        if lim and dd >= 0.5 * lim:
            palier = 70 if dd >= 0.7 * lim else 50
            out.append(_n("haut" if palier == 70 else "moyen", f"dd:{jour}:{palier}",
                          f"Drawdown global à −{fr(dd)} % ({dd / lim * 100:.0f} % de la limite)", deux))
        if lim_j and jr >= 0.5 * lim_j:
            palier = 70 if jr >= 0.7 * lim_j else 50
            out.append(_n("haut" if palier == 70 else "moyen", f"jour:{jour}:{palier}",
                          f"Perte du jour à −{fr(jr)} % ({jr / lim_j * 100:.0f} % de la limite journalière)", deux))

    # 6. ordres stop annulés automatiquement (6 h)
    for s in surveillance.recentes(6):
        if s.get("compte") and s["compte"] != compte_cfg.get("nom"):
            continue
        cote = "bas" if s["sens"] == "BUY" else "haut"
        out.append(_n("moyen", f"annul:{s['ticket']}",
                      f"{'Buy' if s['sens'] == 'BUY' else 'Sell'} Stop {s['symbole']} annulé automatiquement",
                      f"Le prix ({s['prix_touche']}) a touché le {cote} de l'OB ({s['niveau']}) · {(s.get('fin_le') or '')[11:16]}"))

    # 7. mercredi : triple swap -> clôture avant 21 h
    if positions and paris.weekday() == 2 and paris.hour < 21:
        out.append(_n("haut" if paris.hour >= 19 else "moyen", f"mercredi:{jour}",
                      f"{len(positions)} position(s) ouverte(s) — clôture mercredi 21 h",
                      "Triple swap cette nuit : clôture avant 21 h (heure de Paris)"))

    # 8. trades à journaler (V1)
    try:
        a_noter = _trades_a_journaler(config, racine, profil["profil_v1"])
        if a_noter:
            out.append(_n("moyen", "journal:" + ",".join(a_noter), "Trade à journaler : " + ", ".join(a_noter),
                          "Ajoute le pourquoi / la psycho dans le journal pendant que c'est frais"))
    except Exception:
        pass

    # 10. entrée en position (moins de 30 min)
    risques = (mt5 or {}).get("risques") or {}
    max_r = float(compte_cfg.get("risque_max_pct") or config.get("risque_max_pct") or 1)
    for p in positions:
        if not p.get("ouvert_utc") or not 0 <= now - p["ouvert_utc"] <= 1800:
            continue
        r = risques.get(p["ticket"]) or {}
        txt = [f"{p['sens']} {fr(p['lots'])} lot à {p['entree']}"]
        if r.get("pct") is not None:
            txt.append(f"risque réel {fr(r['pct'])} % ({fr(r['risque'])} {(d or {}).get('devise') or ''})".strip())
        if r.get("rr"):
            txt.append(f"R:R 1:{fr(r['rr'])}")
        trop = r.get("pct") is not None and r["pct"] > max_r
        out.append(_n("haut" if trop else "info", f"entree:{p['ticket']}",
                      f"Entrée {p['symbole']}" + (f" : risque au-dessus de ta limite ({max_r:g} %)" if trop else ""),
                      " · ".join(txt)))

    # 12. Danger news : FERMER / SERRER
    try:
        if positions and marche.base("news_ftmo"):
            for t in marche.trades_news_verdict(positions).get("trades", []):
                n = (next((x for x in t["news"] if x.get("verdict") == "fermer"), None)        # FERMER d'abord
                     or next((x for x in t["news"] if x.get("verdict") == "serrer"), None))
                if n:
                    ferme = n["verdict"] == "fermer"
                    out.append(_n("haut" if ferme else "moyen", f"danger:{t['symbol']}:{t['direction']}:{n['t']}:{n['verdict']}",
                                  f"{t['symbol']} : {n['verdict'].upper()} avant {n['title']} ({n['currency']}) {_dans(n['delta_min'])}",
                                  f"Verdict Danger news · coussin {fr(t['cushion_pips'], 1)} pips"))
    except Exception:
        pass

    # 13. Rollover : FERMER 22 h (à partir de 16 h)
    try:
        if positions and paris.hour >= 16 and marche.base("rollover"):
            for r in marche.rollover_positions(positions).get("positions", []):
                if str(r.get("verdict", "")).startswith("FERMER"):
                    out.append(_n("haut" if paris.hour >= 20 else "moyen", f"rollover:{r['symbol']}:{jour}",
                                  f"{r['symbol']} : FERMER avant 22 h (rollover)",
                                  f"Coussin {fr(r['cushion'], 1) if r.get('cushion') is not None else '?'} pips · requis {fr(r['req85'], 1) if r.get('req85') is not None else '?'} pips (85 %)"
                                  + (f" · pivot {r['pivot_price']}" if r.get("pivot_price") else "")))
    except Exception:
        pass

    # 16. ordre stop proche du déclenchement
    seuil = float(config.get("notif_ordre_pips") or 5)
    for o in (mt5 or {}).get("ordres_stop") or []:
        if 0 <= o["pips"] <= seuil:
            out.append(_n("moyen", f"proche:{o['ticket']}",
                          f"{'Buy' if o['achat'] else 'Sell'} Stop {o['symbole']} à {fr(o['pips'], 1)} pips du déclenchement",
                          f"Entrée à {o['prix']}"))

    # 18. Render (V1), comme avant
    go = _render(racine)
    if go is not None:
        mois = time.strftime("%Y-%m")
        if go >= 15:
            out.insert(0, _n("haut", f"render:{mois}:15", f"Limite de 15 Go atteinte ({fr(go, 1)} Go ce mois-ci)",
                             "Envois automatiques vers Drive suspendus jusqu'au 1er du mois (desk V1)"))
        elif go >= 4:
            out.append(_n("haut" if go >= 5 else "moyen", f"render:{mois}:{int(go)}", f"Consommation Render : {fr(go, 1)} Go ce mois-ci",
                          "Gratuit jusqu'à 5 Go (au-delà : facturé). Limite stricte à 15 Go (desk V1)"))

    return sorted(out, key=lambda n: ORDRE[n["niveau"]])


# ------------------------------------------------------------------ notifications supprimées (croix)
def masquees(profil):
    db = stockage.connexion()
    with db:
        db.execute("DELETE FROM notifs_masquees WHERE le < datetime('now','localtime','-14 days')")
    cles = {r[0] for r in db.execute("SELECT cle FROM notifs_masquees WHERE profil=?", (profil,))}
    db.close()
    return cles


def masquer(profil, cle):
    db = stockage.connexion()
    with db:
        db.execute("INSERT OR REPLACE INTO notifs_masquees(profil, cle, le) VALUES (?,?,datetime('now','localtime'))",
                   (profil, cle))
    db.close()
