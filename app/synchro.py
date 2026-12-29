# -*- coding: utf-8 -*-
"""Synchronisation des données de la V2 entre les PC (demande de Baptiste 30/11 : « mes datas sont pas synchro,
mets-les accessibles sur ce PC et les autres »).

La base desk.db reste HORS du Drive (une base SQLite ouverte pendant que Google Drive la synchronise peut
s'abîmer). Le partage passe par le dossier du Drive « Desk V2/donnees » :
  - chaque PC y écrit SON fichier pc_<nom du PC>.json (jamais celui d'un autre → pas de conflit Drive) :
    tous ses enregistrements, avec l'heure de leur dernière modification ;
  - chaque PC relit les fichiers des autres et prend, pour chaque enregistrement, la version la plus récente
    (suppressions comprises) ;
  - les images des captures (fichiers jamais modifiés, nommés par leur empreinte) sont copiées dans
    « donnees/captures » et récupérées par les autres PC.
Données partagées : backtests pris dans la V2 (+ captures, phases, PE…), setups TradingView, idées de trade,
liste des raisons « setup seul », notifications masquées, journal des ordres, code haché de chaque profil,
coffre à mots de passe (chiffré par la page) et réglages des comptes (profil_prive.py).
PAS partagées : les surveillances d'ordres stop (liées au MT5 de chaque PC : les partager ferait annuler un
ordre deux fois). Les backtests de la V1 : chaque PC les ré-importe tout seul quand la base V1 du Drive change.
"""
import hashlib
import json
import os
import platform
import re
import shutil
import threading
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from . import import_v1, stockage

ETAT = {"pc": None, "dernier_tour": None, "autres_pc": [], "recus": 0, "envoyes": 0, "erreur": None, "dossier": None,
        "serveur": None, "recus_serveur": 0}
SUPPRIME = "supprimé"
_VERROU = threading.Lock()
_DERNIER_ECRIT = {"empreinte": None}


def nom_pc():
    if stockage.EN_LIGNE:
        return "serveur"                             # desk en ligne : nom fixe (l'hôte Render change à chaque mise à jour)
    n = os.environ.get("COMPUTERNAME") or platform.node() or "pc"
    return re.sub(r"[^A-Za-z0-9_-]+", "_", n).strip("_").lower() or "pc"


def _hache(data):
    return hashlib.sha1(json.dumps(data, sort_keys=True, ensure_ascii=False).encode("utf-8")).hexdigest()


def _maintenant():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _preparer(db):
    db.execute("CREATE TABLE IF NOT EXISTS synchro(cle TEXT PRIMARY KEY, empreinte TEXT, le TEXT)")
    if "uid" not in [r[1] for r in db.execute("PRAGMA table_info(backtests)")]:
        db.execute("ALTER TABLE backtests ADD COLUMN uid TEXT")
    for (bid,) in db.execute("SELECT id FROM backtests WHERE source LIKE 'v2:%' AND uid IS NULL").fetchall():
        db.execute("UPDATE backtests SET uid=? WHERE id=?", (uuid.uuid4().hex, bid))
    db.execute("CREATE TABLE IF NOT EXISTS idees(id INTEGER PRIMARY KEY AUTOINCREMENT, profil TEXT, cree_le TEXT, "
               "symbole TEXT, entree REAL, stop REAL, tp REAL, risque REAL, ob TEXT DEFAULT '')")
    if "risques" not in [r[1] for r in db.execute("PRAGMA table_info(idees)")]:
        db.execute("ALTER TABLE idees ADD COLUMN risques TEXT DEFAULT ''")
    # prises (captures d'entrée des trades réels, Tim 07/12) : un uid pour les retrouver d'un PC / du serveur à l'autre
    db.execute("CREATE TABLE IF NOT EXISTS prises(id INTEGER PRIMARY KEY AUTOINCREMENT, profil TEXT, symbole TEXT, sens TEXT, "
               "entree REAL, stop REAL, tp REAL, cree_le TEXT, tendance TEXT, ob TEXT)")
    if "uid" not in [r[1] for r in db.execute("PRAGMA table_info(prises)")]:
        db.execute("ALTER TABLE prises ADD COLUMN uid TEXT")
    for (pid,) in db.execute("SELECT id FROM prises WHERE uid IS NULL").fetchall():
        db.execute("UPDATE prises SET uid=? WHERE id=?", (uuid.uuid4().hex, pid))


# ------------------------------------------------------------------ ce que ce PC a (clé -> contenu)
CHAMPS_BT = ("source", "symbole", "sens", "ouvert", "ferme", "entree", "stop", "tp", "sortie", "r", "mm", "propre",
             "raisons", "note", "brut")
CHAMPS_SETUP = ("profil", "cree_le", "symbole_tv", "symbole", "sens", "ut", "debut", "fin", "fibo", "zones", "ob",
                "entree", "stop", "tp", "resultats", "statut")
CHAMPS_IDEE = ("profil", "cree_le", "symbole", "entree", "stop", "tp", "risque", "ob", "risques")
CHAMPS_ORDRE = ("le", "login", "action", "symbole", "demande", "retcode", "ticket", "resultat")
CHAMPS_PRISE = ("profil", "symbole", "sens", "entree", "stop", "tp", "cree_le", "tendance", "ob")


def _enregistrements(db):
    out = {}
    caps = {}
    for r in db.execute("SELECT backtest_id, cle, empreinte, type FROM captures ORDER BY cle"):
        caps.setdefault(r[0], []).append([r[1], r[2], r[3]])
    for r in db.execute(f"SELECT id, uid, {','.join(CHAMPS_BT)} FROM backtests WHERE source LIKE 'v2:%'"):
        d = {k: r[k] for k in CHAMPS_BT}
        d["captures"] = caps.get(r["id"], [])
        out["bt:" + r["uid"]] = d
    for r in db.execute(f"SELECT {','.join(CHAMPS_SETUP)} FROM setups"):
        out["setup:" + json.dumps([r["profil"], r["symbole_tv"], r["debut"], r["fin"]])] = {k: r[k] for k in CHAMPS_SETUP}
    for r in db.execute(f"SELECT {','.join(CHAMPS_IDEE)} FROM idees"):
        out[f"idee:{r['profil']}:{r['cree_le']}:{r['symbole']}:{r['entree']}:{r['stop']}"] = {k: r[k] for k in CHAMPS_IDEE}
    for r in db.execute("SELECT profil, cle, le FROM notifs_masquees"):
        out["notif:" + json.dumps([r["profil"], r["cle"]])] = {"profil": r["profil"], "cle": r["cle"], "le": r["le"]}
    for r in db.execute("SELECT cle, valeur FROM meta WHERE cle LIKE 'raisons:%' OR cle LIKE 'profilcode:%' "
                        "OR cle LIKE 'coffre:%' OR cle LIKE 'reglages:%' OR cle LIKE 'comptesweb:%' OR cle LIKE 'journalpsy:%' OR cle LIKE 'coussin:%' OR cle LIKE 'bt_periodes:%' OR cle = 'calendrier_ff' "
                        "OR cle IN ('pips_mt5', 'notes_ad', 'trades_ignores') OR cle LIKE 'trades_mt5:%' OR cle LIKE 'mt5memo:%'"):     # + code, coffre chiffré, réglages, valeur du pip et notes A→D (07/12)
        out["meta:" + r["cle"]] = {"cle": r["cle"], "valeur": r["valeur"]}
    for r in db.execute(f"SELECT id, uid, {','.join(CHAMPS_PRISE)} FROM prises WHERE uid IS NOT NULL"):
        out["prise:" + r["uid"]] = {**{k: r[k] for k in CHAMPS_PRISE}, "captures": caps.get(-r["id"], [])}
    for r in db.execute(f"SELECT {','.join(CHAMPS_ORDRE)} FROM ordres"):
        out[f"ordre:{r['le']}:{r['login']}:{r['ticket']}:{r['action']}:{r['symbole']}"] = {k: r[k] for k in CHAMPS_ORDRE}
    return out


# ------------------------------------------------------------------ appliquer la version d'un autre PC
def _appliquer(db, cle, d):
    genre, _, reste = cle.partition(":")
    if genre == "bt":
        row = db.execute("SELECT id FROM backtests WHERE uid=?", (reste,)).fetchone()
        if d is None:
            if row:
                db.execute("DELETE FROM captures WHERE backtest_id=?", (row[0],))
                db.execute("DELETE FROM backtests WHERE id=?", (row[0],))
            return
        vals = [d.get(k) for k in CHAMPS_BT]
        if row:
            bid = row[0]
            db.execute(f"UPDATE backtests SET {', '.join(k + '=?' for k in CHAMPS_BT)} WHERE id=?", vals + [bid])
        else:
            n = db.execute("SELECT COALESCE(MAX(source_id),0)+1 FROM backtests WHERE source=?", (d.get("source"),)).fetchone()[0]
            cur = db.execute(f"INSERT INTO backtests(uid, source_id, importe_le, {','.join(CHAMPS_BT)}) "
                             f"VALUES (?,?,?,{','.join('?' * len(CHAMPS_BT))})",
                             [reste, n, datetime.now().isoformat(timespec="seconds")] + vals)
            bid = cur.lastrowid
        db.execute("DELETE FROM captures WHERE backtest_id=?", (bid,))
        for c, emp, typ in d.get("captures") or []:
            db.execute("INSERT OR REPLACE INTO captures(backtest_id, cle, empreinte, type) VALUES (?,?,?,?)", (bid, c, emp, typ))
    elif genre == "setup":
        p, tv, debut, fin = json.loads(reste)
        if d is None:
            db.execute("DELETE FROM setups WHERE profil=? AND symbole_tv=? AND debut=? AND fin=?", (p, tv, debut, fin))
            return
        db.execute(f"INSERT INTO setups({','.join(CHAMPS_SETUP)}) VALUES ({','.join('?' * len(CHAMPS_SETUP))}) "
                   "ON CONFLICT(profil, symbole_tv, debut, fin) DO UPDATE SET "
                   + ", ".join(f"{k}=excluded.{k}" for k in CHAMPS_SETUP if k not in ("profil", "symbole_tv", "debut", "fin")),
                   [d.get(k) for k in CHAMPS_SETUP])
    elif genre == "idee":
        actuel = [r for r in db.execute(f"SELECT id, {','.join(CHAMPS_IDEE)} FROM idees")
                  if f"idee:{r['profil']}:{r['cree_le']}:{r['symbole']}:{r['entree']}:{r['stop']}" == cle]
        for r in actuel:
            db.execute("DELETE FROM idees WHERE id=?", (r["id"],))
        if d is not None:
            db.execute(f"INSERT INTO idees({','.join(CHAMPS_IDEE)}) VALUES ({','.join('?' * len(CHAMPS_IDEE))})",
                       [d.get(k) for k in CHAMPS_IDEE])
    elif genre == "notif":
        if d is None:
            p, c = json.loads(reste)
            db.execute("DELETE FROM notifs_masquees WHERE profil=? AND cle=?", (p, c))
        else:
            db.execute("INSERT OR REPLACE INTO notifs_masquees(profil, cle, le) VALUES (?,?,?)", (d["profil"], d["cle"], d["le"]))
    elif genre == "meta":
        if d is None:
            db.execute("DELETE FROM meta WHERE cle=?", (reste,))
        else:
            db.execute("INSERT OR REPLACE INTO meta(cle, valeur) VALUES (?,?)", (d["cle"], d["valeur"]))
    elif genre == "prise":
        row = db.execute("SELECT id FROM prises WHERE uid=?", (reste,)).fetchone()
        if d is None:
            if row:
                db.execute("DELETE FROM captures WHERE backtest_id=?", (-row[0],))
                db.execute("DELETE FROM prises WHERE id=?", (row[0],))
            return
        vals = [d.get(k) for k in CHAMPS_PRISE]
        if row:
            pid = row[0]
            db.execute(f"UPDATE prises SET {', '.join(k + '=?' for k in CHAMPS_PRISE)} WHERE id=?", vals + [pid])
        else:
            pid = db.execute(f"INSERT INTO prises(uid, {','.join(CHAMPS_PRISE)}) VALUES (?,{','.join('?' * len(CHAMPS_PRISE))})",
                             [reste] + vals).lastrowid
        db.execute("DELETE FROM captures WHERE backtest_id=?", (-pid,))
        for c, emp, typ in d.get("captures") or []:
            db.execute("INSERT OR REPLACE INTO captures(backtest_id, cle, empreinte, type) VALUES (?,?,?,?)", (-pid, c, emp, typ))
    elif genre == "ordre" and d is not None:
        existe = db.execute("SELECT 1 FROM ordres WHERE le=? AND login IS ? AND ticket IS ? AND action IS ? AND symbole IS ?",
                            (d.get("le"), d.get("login"), d.get("ticket"), d.get("action"), d.get("symbole"))).fetchone()
        if not existe:
            db.execute(f"INSERT INTO ordres({','.join(CHAMPS_ORDRE)}) VALUES ({','.join('?' * len(CHAMPS_ORDRE))})",
                       [d.get(k) for k in CHAMPS_ORDRE])


# ------------------------------------------------------------------ images des captures
def _images(dossier):
    loc, drv = stockage.DOSSIER / "captures", dossier / "captures"
    loc.mkdir(parents=True, exist_ok=True)
    drv.mkdir(parents=True, exist_ok=True)
    a, b = {f.name for f in loc.iterdir() if f.is_file()}, {f.name for f in drv.iterdir() if f.is_file() and not f.name.startswith(".")}
    for n in a - b:                                  # nouvelles images de ce PC → Drive
        shutil.copy2(loc / n, drv / f".{n}.tmp")
        os.replace(drv / f".{n}.tmp", drv / n)
    for n in b - a:                                  # images des autres PC → ce PC
        try:
            shutil.copy2(drv / n, loc / f".{n}.tmp")
            os.replace(loc / f".{n}.tmp", loc / n)
        except OSError:
            pass                                     # pas encore téléchargée par Google Drive : au prochain tour


# ------------------------------------------------------------------ un tour de synchronisation
def _lots(dossier, moi, lots_en_plus):
    for f in sorted(dossier.glob("pc_*.json")):
        if f.stem == f"pc_{moi}":
            continue
        try:
            yield f.stem[3:], json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue                                 # fichier en cours de téléchargement : au prochain tour
    for lot in lots_en_plus or []:
        yield lot.get("pc") or "serveur", lot


def tour(dossier, lots_en_plus=None):
    """Un tour : changements de ce PC, puis versions plus récentes des autres (fichiers pc_*.json du dossier +
    `lots_en_plus`, ex. le lot du desk en ligne reçu par echanger_serveur)."""
    with _VERROU:
        dossier.mkdir(parents=True, exist_ok=True)
        moi = nom_pc()
        ETAT.update(pc=moi, dossier=str(dossier))
        try:
            _images(dossier)
        except OSError as e:
            ETAT["erreur"] = f"images : {e}"
        db = stockage.connexion()
        try:
            with db:
                _preparer(db)
            etat = {r[0]: (r[1], r[2]) for r in db.execute("SELECT cle, empreinte, le FROM synchro")}
            # 1) changements faits SUR CE PC depuis le dernier tour (heure = maintenant)
            cur, now = _enregistrements(db), _maintenant()
            maj = {}
            for cle, d in cur.items():
                h = _hache(d)
                if etat.get(cle, (None,))[0] != h:
                    maj[cle] = (h, now)
            for cle, (h, _le) in etat.items():
                if cle not in cur and h != SUPPRIME:
                    maj[cle] = (SUPPRIME, now)
            # 2) versions plus récentes venues des autres PC
            autres, recus = [], 0
            etat.update(maj)
            for nom, lot in _lots(dossier, moi, lots_en_plus):
                if (lot.get("pc") or nom) == moi:
                    continue
                autres.append({"pc": lot.get("pc") or nom, "le": lot.get("le")})
                with db:
                    for e in lot.get("enregistrements") or []:
                        cle, h, le = e.get("cle"), e.get("empreinte"), e.get("le") or ""
                        local = etat.get(cle)
                        if h == SUPPRIME and (cle or "").startswith("meta:bt_periodes:"):
                            continue                 # jamais supprimée par le desk : vient d'un PC à l'ancien code, qui ne la connaît pas
                        if not cle or (local and (le <= local[1] or h == local[0])):
                            if local and h == local[0] and le > local[1]:
                                etat[cle] = (h, le)
                                maj[cle] = (h, le)
                            continue
                        _appliquer(db, cle, None if h == SUPPRIME else e.get("data"))
                        etat[cle] = (h, le)
                        maj[cle] = (h, le)
                        recus += 1
            if recus:                                # ce qu'on vient d'appliquer = l'état connu de ce PC
                cur = _enregistrements(db)
                for cle, d in cur.items():
                    if cle in maj and maj[cle][0] != SUPPRIME:
                        h = _hache(d)
                        if h != maj[cle][0]:         # ex. clé de capture réécrite : on garde l'empreinte locale
                            maj[cle] = (h, maj[cle][1])
                            etat[cle] = maj[cle]
            with db:
                db.executemany("INSERT OR REPLACE INTO synchro(cle, empreinte, le) VALUES (?,?,?)",
                               [(k, h, le) for k, (h, le) in maj.items()])
            # 3) le fichier de ce PC (seulement s'il a changé)
            lot = [{"cle": k, "empreinte": h, "le": le, "data": None if h == SUPPRIME else cur.get(k)}
                   for k, (h, le) in sorted(etat.items())]
            empreinte = _hache(lot)
            if empreinte != _DERNIER_ECRIT["empreinte"] or not (dossier / f"pc_{moi}.json").exists():
                texte = json.dumps({"pc": moi, "le": _maintenant(), "enregistrements": lot}, ensure_ascii=False)
                tmp = dossier / f".pc_{moi}.json.tmp"
                try:
                    tmp.write_text(texte, encoding="utf-8")
                    os.replace(tmp, dossier / f"pc_{moi}.json")
                except OSError:                      # renommage refusé par le lecteur du Drive : écriture directe
                    (dossier / f"pc_{moi}.json").write_text(texte, encoding="utf-8")
                _DERNIER_ECRIT["empreinte"] = empreinte
                ETAT["envoyes"] += 1
            ETAT.update(dernier_tour=datetime.now().strftime("%d/%m %H:%M:%S"), autres_pc=autres,
                        recus=ETAT["recus"] + recus, erreur=None)
            return recus
        finally:
            db.close()


def _v1_a_jour(config, racine, profils):
    """Backtests de la V1 : ré-importés tout seuls sur chaque PC quand la base V1 du Drive change."""
    for p in profils():
        try:
            src = import_v1.chemin_v1(config(), racine, p["profil_v1"])
            copie = stockage.DOSSIER / f"v1_{p['profil_v1']}_copie.db"
            if src.exists() and (not copie.exists() or src.stat().st_mtime > copie.stat().st_mtime + 1
                                 or src.stat().st_size != copie.stat().st_size):
                import_v1.importer(config(), racine, p["profil_v1"])
        except Exception as e:
            ETAT["erreur"] = f"import V1 ({p['profil_v1']}) : {e}"[:300]


# ------------------------------------------------------------------ PC <-> desk en ligne (Render)
URL_SERVEUR = "https://desk-trading.onrender.com"
_SERVEUR = {"recu": None, "envoye": None}


def dossier_donnees(config, racine):
    if stockage.EN_LIGNE:
        return stockage.DOSSIER / "donnees"
    return Path(config().get("dossier_donnees") or (Path(racine) / "donnees"))


def code_en_ligne(racine):
    """Code d'accès du desk en ligne : créé par le serveur dans « Mon Drive/Desk V2 en ligne/code_acces.txt »,
    que Google Drive recopie sur le PC. Personne n'a à le taper."""
    f = Path(racine).parent / "Desk V2 en ligne" / "code_acces.txt"
    try:
        return "".join(ch for ch in f.read_text(encoding="utf-8") if ch.isdigit()) or None
    except OSError:
        return None


def _http(methode, url, code, corps=None, gz=True, timeout=120):
    import gzip
    import urllib.request
    data = gzip.compress(json.dumps(corps, ensure_ascii=False).encode("utf-8")) if (corps is not None and gz) else corps
    req = urllib.request.Request(url, data=data, method=methode, headers={"X-Desk-Code": code,
                                 "Content-Type": "application/octet-stream", "User-Agent": "desk-v2-pc"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        brut = r.read()
    return json.loads(gzip.decompress(brut).decode("utf-8")) if gz else brut


def echanger_serveur(config, racine):
    """Envoie au desk en ligne le lot de ce PC (s'il a changé) + config.json, reçoit le sien (s'il a changé),
    et échange les images de captures qui manquent d'un côté ou de l'autre."""
    if stockage.EN_LIGNE:
        return
    c = config()
    url = (c.get("serveur_en_ligne", URL_SERVEUR) or "").rstrip("/")
    code = code_en_ligne(racine)
    if not url or not code:
        ETAT["serveur"] = "pas de desk en ligne trouvé (code d'accès absent du Drive)" if url else "désactivé"
        return
    dossier, moi = dossier_donnees(config, racine), nom_pc()
    try:
        texte = (dossier / f"pc_{moi}.json").read_text(encoding="utf-8")
    except OSError:
        return
    emp = hashlib.sha1(texte.encode("utf-8")).hexdigest()
    loc = stockage.DOSSIER / "captures"
    loc.mkdir(parents=True, exist_ok=True)
    images = sorted(f.name for f in loc.iterdir() if f.is_file() and not f.name.startswith("."))
    try:
        cfg = json.loads((Path(racine) / "config.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        cfg = None
    corps = {"pc": moi, "lot_empreinte": emp, "serveur_empreinte": _SERVEUR["recu"], "config": cfg, "images": images,
             "lot": json.loads(texte) if emp != _SERVEUR["envoye"] else None}
    r = _http("POST", url + "/api/synchro/echange", code, corps)
    if corps["lot"] is not None:
        _SERVEUR["envoye"] = emp
    elif r.get("besoin_lot"):                        # le serveur a redémarré sans ce lot : on le renvoie
        corps["lot"] = json.loads(texte)
        r = _http("POST", url + "/api/synchro/echange", code, corps)
        _SERVEUR["envoye"] = emp
    if r.get("lot"):
        ETAT["recus_serveur"] = tour(dossier, [r["lot"]])
        _SERVEUR["recu"] = r.get("empreinte")
    for n in sorted(set(images) - set(r.get("images") or [])):          # images de ce PC -> serveur
        _http("PUT", f"{url}/api/synchro/image/{n}", code, (loc / n).read_bytes(), gz=False)
    for n in sorted(set(r.get("images") or []) - set(images)):          # images du serveur -> ce PC
        if re.fullmatch(r"[0-9a-f]{40}\.(png|jpg|webp|gif)", n):
            octets = _http("GET", f"{url}/api/synchro/image/{n}", code, gz=False)
            (loc / f".{n}.tmp").write_bytes(octets)
            os.replace(loc / f".{n}.tmp", loc / n)
    ETAT["serveur"] = f"ok {datetime.now():%d/%m %H:%M:%S}"


def demarrer(racine, config, profils):
    dossier = dossier_donnees(config, racine)

    def boucle():
        while True:
            try:
                _v1_a_jour(config, racine, profils)
                tour(dossier)
            except Exception as e:
                ETAT["erreur"] = f"{type(e).__name__}: {e}"[:300]
            try:
                echanger_serveur(config, racine)
            except Exception as e:                   # desk en ligne endormi / hors ligne : au prochain tour
                ETAT["serveur"] = f"injoignable : {type(e).__name__}: {e}"[:300]
            time.sleep(60)

    threading.Thread(target=boucle, daemon=True, name="synchro-pc").start()
