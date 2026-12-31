# -*- coding: utf-8 -*-
"""Desk V2 (local) — serveur FastAPI. Lance-le avec lancer.bat, puis http://localhost:8800

Phase 1 : tout vient de MT5, en lecture seule (voir CLAUDE.md).
"""
import calendar
import contextvars
import json
import threading
from datetime import datetime, timedelta
import time
from pathlib import Path
from urllib.parse import parse_qs

from fastapi import FastAPI, HTTPException, Request
from pydantic import BaseModel
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse, Response

from . import stockage
if stockage.EN_LIGNE:                    # desk en ligne : faux module MetaTrader5 qui passe par l'agent du PC (AVANT mt5_source)
    from . import distant
    distant.install()
from . import acces, annonces, bot, calculs, captures, fiche_bt, idees, import_v1, labo_v2, marche, mt5_source, note_ad, notifs, ordres, profil_prive, reactions, surveillance, synchro
if stockage.EN_LIGNE:
    from . import relais_ordres             # ordres à distance : demandes transmises à l'agent du PC (éteint par défaut)

ICI = Path(__file__).resolve().parent
RACINE = ICI.parent

app = FastAPI(title="Desk V2")

# version du code : la page la compare à la sienne et prévient s'il faut relancer lancer.bat
VERSION = "2026-12-28 12:45"


@app.on_event("startup")
def _au_demarrage():
    """Annulation auto des ordres stop (surveillance.py) : tourne en fond tant que le desk est lancé.
    En ligne : données récupérées sur le Drive d'abord (en_ligne.py), pas d'annulation auto (aucun ordre en ligne)."""
    if stockage.EN_LIGNE:
        from . import en_ligne
        en_ligne.preparer()
        _reveil_auto()
    stockage.connexion().close()                 # crée les tables si besoin
    ordres.REGLAGES = _reglages_compte           # case « Autoriser les ordres » des prop firms (Tim + Baptiste 09/12)
    if not stockage.EN_LIGNE:
        surveillance.demarrer(config)
        from . import coussin
        coussin.charger_config = config          # coussin des news mesuré proprement sur le PC (08/12)
    _rattrapage_bt()                             # phases / MM des backtests V2 calculés en fond s'il en manque
    synchro.demarrer(RACINE, config, profils)    # données partagées entre les PC via le Drive (Desk V2/donnees)


def _eveille(paris_dt):
    """Garder le site réveillé ? Du lundi au vendredi, sauf la nuit de 1 h à 6 h (heure de Paris) (Tim 09/12)."""
    return paris_dt.weekday() < 5 and not (1 <= paris_dt.hour < 6)


def _reveil_auto():
    """Offre gratuite Render : le site s'endort après 15 min sans visite (réveil ≈ 30 s sur le téléphone).
    Le desk se visite lui-même toutes les 10 min (adresse publique, compte comme une visite) aux heures de
    _eveille ; le samedi, le dimanche et la nuit il peut dormir. Aucun coût : l'offre gratuite ne facture jamais,
    et ces heures restent sous les 750 h gratuites par mois (≈ 450 h)."""
    import os
    import threading
    import urllib.request
    url = (os.environ.get("RENDER_EXTERNAL_URL") or "https://desk-trading.onrender.com").rstrip("/") + "/healthz"

    def boucle():
        while True:
            time.sleep(600)
            try:
                if _eveille(marche.paris(time.time())):
                    urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": "desk-v2-reveil"}), timeout=30).read()
            except Exception as e:
                print(f"[réveil] {e}")
    threading.Thread(target=boucle, daemon=True, name="reveil-auto").start()


@app.on_event("shutdown")
def _a_l_arret():
    if stockage.EN_LIGNE:
        from . import en_ligne
        en_ligne.arreter()


def config():
    f = RACINE / "config.json"
    if stockage.EN_LIGNE:                # en ligne : la config envoyée par le PC (en_ligne.py), sinon l'exemple
        f = stockage.DOSSIER / "config.json"
    if not f.exists():
        f = RACINE / "config.exemple.json"
    c = json.loads(f.read_text(encoding="utf-8"))
    return _avec_comptes_web(c) if stockage.EN_LIGNE else c


# Comptes ajoutés depuis le desk EN LIGNE (demande de Tim 02/12 : il n'a pas de desk sur son PC). La config vient du PC
# de Baptiste et est remplacée à chaque échange : ces comptes sont donc gardés à part, dans meta « comptesweb:<profil> »
# (sauvegardé sur le Drive avec le reste, synchro.py), et ajoutés à la config (même nom = remplace celui du PC).
def _comptes_web():
    out = {}
    try:
        db = stockage.connexion()
        try:
            for cle, val in db.execute("SELECT cle, valeur FROM meta WHERE cle LIKE 'comptesweb:%'").fetchall():
                out[cle.split(":", 1)[1]] = json.loads(val) if val else []
        finally:
            db.close()
    except Exception:
        pass
    return out


def _avec_comptes_web(c):
    web = _comptes_web()
    if not any(web.values()):
        return c
    comptes = [x for x in c.get("comptes") or []]
    for pid, lst in web.items():
        for x in lst or []:
            x = {**x, "profil": pid, "web": True}
            i = next((k for k, y in enumerate(comptes) if y.get("nom") == x.get("nom")), None)
            if i is None:
                comptes.append(x)
            else:
                comptes[i] = x
    return {**c, "comptes": comptes}


def _ecrire_comptes_web(retirer=(), ajouter=None):
    """Retire les noms donnés de tous les profils, puis ajoute `ajouter` (dict avec « profil ») à son profil."""
    web = _comptes_web()
    if ajouter:
        web.setdefault(ajouter["profil"], [])
    for pid in list(web):
        lst = [x for x in web[pid] or [] if x.get("nom") not in retirer]
        if ajouter and ajouter["profil"] == pid:
            lst.append({k: v for k, v in ajouter.items() if k not in ("profil", "web")})
        profil_prive._ecrire(f"comptesweb:{pid}", lst if lst else None)


# ---------------------------------------------------------------- profils (Baptiste / Tim) et leurs comptes
# Chaque compte de config.json a un « profil ». La page envoie ?profil=… à chaque appel (choix fait à l'ouverture).
_PROFIL = contextvars.ContextVar("profil", default="")


def profils(c=None):
    """[{id, prenom, profil_v1}] : config.json « profils », sinon Baptiste + Tim."""
    c = c or config()
    ps = c.get("profils") or [{"id": "baptiste", "prenom": c.get("prenom") or "Baptiste"}, {"id": "tim", "prenom": "Tim"}]
    return [{"id": str(x["id"]).lower(), "prenom": x.get("prenom") or str(x["id"]).capitalize(),
             "profil_v1": (x.get("profil_v1") or x["id"]).lower()} for x in ps]


def profil_actif(c=None):
    ps = profils(c)
    v = (_PROFIL.get() or "").lower()
    return next((x for x in ps if x["id"] == v), ps[0])


if stockage.EN_LIGNE:
    from . import en_ligne, profils_distants
    profils_distants.COURANT = lambda: profil_actif()["id"]
    app.include_router(distant.router)
    app.include_router(en_ligne.router)


def comptes_du_profil(pid, c=None):
    c = c or config()
    premier = profils(c)[0]["id"]
    return [x for x in c.get("comptes") or [] if (x.get("profil") or premier).lower() == pid]


# ---------------------------------------------------------------- parcours prop firm (Baptiste 29/12)
# « la phase 1 suivie de la 2 puis du funded ; un compte d'une phase passée ne sert plus : garde-le juste pour les
# stats ». Un compte dont un autre est la suite (réglage « suite_de »), ou marqué réussi / perdu / fermé, est TERMINÉ :
# plus vérifié dans MT5 (dernière lecture gardée), plus dans les listes de comptes du Dashboard / Trading / bot.
_TERM = {}


def termines(pid=None):
    """{nom: raison} des comptes terminés du profil."""
    pid = pid or profil_actif()["id"]
    x = _TERM.get(pid)
    if x and time.time() - x[0] < 10:
        return x[1]
    noms = {c.get("nom") for c in comptes_du_profil(pid)}
    regl = profil_prive.reglages(pid)
    out = {}
    for n, r in regl.items():
        s = (r or {}).get("suite_de") or ""
        if n in noms and s in noms and s != n:
            out[s] = "phase réussie"
    for n, r in regl.items():
        st = (r or {}).get("statut")
        if n in noms and st in ("reussi", "perdu", "ferme"):
            out[n] = {"reussi": "phase réussie", "perdu": "perdu", "ferme": "fermé"}[st]
    _TERM[pid] = (time.time(), out)
    return out


def comptes_actifs(pid, c=None):
    t = termines(pid)
    return [x for x in comptes_du_profil(pid, c) if x.get("nom") not in t]


def _compte(nom=None):
    c = config()
    if nom:
        x = next((x for x in c.get("comptes") or [] if x.get("nom") == nom), None)
        if x is None:
            raise HTTPException(404, f"Compte inconnu : {nom}")
        return x
    p = profil_actif(c)
    lst = comptes_actifs(p["id"], c) or comptes_du_profil(p["id"], c)
    if not lst:
        raise HTTPException(400, f"Aucun compte MT5 pour {p['prenom']} : ajoute-le avec « Comptes » en bas à gauche")
    return lst[0]


# ---------------------------------------------------------------- dernière lecture gardée (Baptiste 29/12)
# « que les comptes et les données soient enregistrés de sorte qu'on puisse les voir sans se connecter ; si le MT5
# n'est pas ouvert, compte non connecté » : chaque lecture réussie d'un compte (infos, positions, historique,
# Dashboard / Journal / Comptes / Accueil) est gardée ; MT5 fermé = on renvoie la dernière, et le compte est marqué
# hors ligne (en-tête X-Desk-Hors-Ligne, champ hors_ligne). Rangée en meta `mt5memo:<compte>:<clé>` (au plus toutes les
# 5 min), partagée par synchro.py : le desk en ligne la montre aussi quand le PC est éteint. Jamais pour les ordres.
MEMO_FN = {"compte", "positions", "historique", "ordres_en_attente", "ordres_historique",
           "_lecture.<locals>.lire", "accueil.<locals>.lire"}
MEMO_ECRIT_S = 300
_memo = {}            # clé -> (heure, valeur)
_memo_ecrit = {}      # clé -> heure de la dernière écriture dans desk.db
HORS_LIGNE = {}       # nom du compte -> heure (s) de la dernière lecture gardée qu'on montre


def _memo_cle(fn, nom, args, kwargs):
    q = getattr(fn, "__qualname__", "")
    if q not in MEMO_FN:
        return None
    simples = (str, int, float, bool, type(None))
    cells = [c.cell_contents for c in (getattr(fn, "__closure__", None) or ()) if isinstance(getattr(c, "cell_contents", None), simples)]
    import hashlib
    h = hashlib.sha1(repr((q, args, sorted(kwargs.items()), cells)).encode()).hexdigest()[:16]
    return f"mt5memo:{nom}:{h}"


def _memo_garder(cle, val):
    t = time.time()
    _memo[cle] = (t, val)
    if t - _memo_ecrit.get(cle, 0) < MEMO_ECRIT_S:
        return
    try:
        txt = json.dumps({"le": int(t), "v": val})
    except (TypeError, ValueError):
        return
    _memo_ecrit[cle] = t
    db = stockage.connexion()
    try:
        with db:
            db.execute("INSERT OR REPLACE INTO meta(cle, valeur) VALUES (?, ?)", (cle, txt))
    finally:
        db.close()


def _memo_lire(cle):
    x = _memo.get(cle)
    if x:
        return x
    db = stockage.connexion()
    try:
        r = db.execute("SELECT valeur FROM meta WHERE cle=?", (cle,)).fetchone()
    finally:
        db.close()
    try:
        d = json.loads(r[0]) if r else None
    except ValueError:
        d = None
    return (d["le"], d["v"]) if d and "v" in d else None


def _mt5(fn, compte=None, *args, **kwargs):
    """Appelle MT5 sur le bon compte ; renvoie une erreur lisible au lieu d'un plantage. MT5 fermé : dernière
    lecture gardée (MEMO_FN), compte marqué hors ligne."""
    try:
        nom = _compte(compte).get("nom")
    except Exception:
        nom = None
    cle = _memo_cle(fn, nom, args, kwargs) if nom else None
    if cle and _est_termine(nom):                # compte terminé : on ne va plus le chercher dans MT5
        g = _memo_lire(cle)
        if g:
            return g[1]
    try:
        res = _mt5_direct(fn, compte, *args, **kwargs)
    except HTTPException as e:
        g = _memo_lire(cle) if cle and e.status_code in (502, 503) else None
        if not g:
            raise
        HORS_LIGNE[nom] = g[0]
        return g[1]
    if cle:
        HORS_LIGNE.pop(nom, None)
        try:
            _memo_garder(cle, res)
        except Exception as ex:
            print(f"[mémoire MT5] {ex}")
    return res


def _est_termine(nom):
    try:
        c = _compte(nom)
        pid = (c.get("profil") or profils()[0]["id"]).lower()
        return nom in termines(pid)
    except Exception:
        return False


def _hors_ligne_profil():
    """Comptes du profil actif montrés depuis la dernière lecture gardée : {nom: heure}."""
    try:
        noms = {c.get("nom") for c in comptes_actifs(profil_actif()["id"])}
    except Exception:
        return {}
    return {n: t for n, t in HORS_LIGNE.items() if n in noms}


def _mt5_direct(fn, compte=None, *args, **kwargs):
    if not mt5_source.disponible():
        raise HTTPException(503, "MT5 indisponible : le desk V2 doit tourner sous Windows avec MetaTrader 5 installé")
    try:
        with mt5_source._verrou:                # bascule + lecture d'un seul tenant : pas de compte mélangé
            mt5_source.utiliser_compte(_compte(compte))
            return fn(*args, **kwargs)
    except HTTPException:
        raise
    except PermissionError as e:
        raise HTTPException(502, str(e))
    except Exception as e:                      # lien MT5 cassé (MT5 relancé, veille, réseau) : on se rebranchera
        mt5_source.oublier()
        raise HTTPException(502, str(e) or "MT5 ne répond pas")


# ---------------------------------------------------------------- accès depuis un autre appareil (acces.py)
@app.middleware("http")
async def profil_de_la_requete(request: Request, call_next):
    jeton = _PROFIL.set(request.query_params.get("profil", ""))
    try:
        rep = await call_next(request)
        if request.url.path.startswith("/api/"):
            h = _hors_ligne_profil()
            if h:                                # comptes montrés depuis leur dernière lecture (MT5 fermé)
                from urllib.parse import quote
                rep.headers["X-Desk-Hors-Ligne"] = quote(json.dumps(h))
        return rep
    finally:
        _PROFIL.reset(jeton)


@app.middleware("http")
async def garde(request: Request, call_next):
    """Sur le PC : libre. Desk en ligne : plus de code d'accès commun (demande de Tim 02/12), le code de CHAQUE profil
    protège tout (/api/ refusé tant qu'aucun profil n'est ouvert). Ailleurs (Tailscale) : code d'accès une fois par appareil."""
    ip = request.client.host if request.client else ""
    chemin = request.url.path
    if chemin == "/healthz" or (stockage.EN_LIGNE and (chemin == "/api/agent/ping" or chemin.startswith("/api/synchro/"))):
        return await call_next(request)          # contrôle propre à chaque route (jeton d'agent, code d'accès)
    if (stockage.EN_LIGNE or acces.local(ip) or request.url.path == "/connexion"
            or acces.cookie_ok(request.cookies.get(acces.COOKIE))):
        refus = _profil_ferme(request)
        return refus or await call_next(request)
    if request.url.path.startswith("/api/"):
        return JSONResponse({"detail": "Code d'accès requis", "connexion": True}, 401)
    return RedirectResponse("/connexion", 303)


# profils privés (profil_prive.py) : routes ouvertes sans le code du profil
LIBRES_PROFIL = ("/api/profil", "/api/profil/ouvrir", "/api/profil/code", "/api/profil/fermer", "/api/gestion/comptes")


def _profil_ferme(request):
    """Réponse 401 si la requête vise un profil protégé par un code non donné sur cet appareil, sinon None.
    Vérifie aussi qu'un `compte=` demandé appartient bien au profil de la requête."""
    chemin = request.url.path
    if not chemin.startswith("/api/") or chemin in LIBRES_PROFIL:
        return None
    c = config()
    ps = profils(c)
    v = (request.query_params.get("profil") or "").lower()
    p = next((x for x in ps if x["id"] == v), ps[0])
    if not _ouvert(p["id"], request):
        sans = not profil_prive.a_un_code(p["id"])
        return JSONResponse({"detail": f"Profil de {p['prenom']} " + ("sans code : crée-le" if sans else "verrouillé : entre son code"),
                             "profil_verrouille": p["id"], "sans_code": sans}, 401)
    nom = request.query_params.get("compte")
    if nom and nom not in [x.get("nom") for x in comptes_du_profil(p["id"], c)]:
        return JSONResponse({"detail": f"Ce compte n'est pas dans le profil de {p['prenom']}"}, 403)
    return None


def _ouvert(pid, request):
    """Profil accessible depuis cet appareil ? Avec un code : code déjà donné (cookie). Sans code : libre sur le PC ;
    en ligne seulement pour un appareil qui a l'ancien code d'accès (sinon n'importe qui pourrait l'ouvrir)."""
    if pid in profil_prive.OUVERTS:                 # Baptiste 28/12 (+ Tim) : jamais de code pour ouvrir un profil
        return True
    if profil_prive.a_un_code(pid):
        return profil_prive.sans_connexion(pid) or profil_prive.jeton_ok(pid, request.cookies.get(profil_prive.COOKIE + pid))
    return not stockage.EN_LIGNE or acces.cookie_ok(request.cookies.get(acces.COOKIE))


def _ouverts(request, c=None):
    """Ids des profils accessibles depuis cet appareil."""
    return {x["id"] for x in profils(c) if _ouvert(x["id"], request)}


@app.get("/healthz")
def sante():
    out = {"ok": True, "version": VERSION, "en_ligne": stockage.EN_LIGNE}
    if stockage.EN_LIGNE:                        # diagnostic sans secret : Drive, copie V1, dernière sauvegarde
        from . import en_ligne
        out.update({k: en_ligne.ETAT.get(k) for k in ("drive", "v1", "sauvegarde", "erreur")})
    return out


@app.get("/connexion")
def connexion_page():
    return HTMLResponse(acces.page(), headers={"Cache-Control": "no-store"})


@app.post("/connexion")
async def connexion(request: Request):
    ip = request.client.host if request.client else ""
    saisi = (parse_qs((await request.body()).decode("utf-8", "replace")).get("code") or [""])[0]
    jeton = acces.essayer(ip, saisi)
    if not jeton:
        msg = ("Trop d'essais : réessaie dans 15 minutes." if acces.bloque(ip) else "Code faux.")
        return HTMLResponse(acces.page(msg), 401)
    r = RedirectResponse("/", 303)
    r.set_cookie(acces.COOKIE, jeton, max_age=90 * 86400, httponly=True, samesite="lax")
    return r


@app.get("/")
def accueil():
    return FileResponse(ICI / "static" / "index.html", headers={"Cache-Control": "no-store"})


# Anciennes adresses de la V1 (favori / raccourci iPhone sur /login, /auth/callback…) : {"detail":"Not Found"}
# à la place du desk (Baptiste 09/12). Toute page inconnue ouverte par un navigateur renvoie à l'accueil.
from starlette.exceptions import HTTPException as _HTTPErr        # noqa: E402


@app.exception_handler(_HTTPErr)
async def _page_inconnue(request: Request, exc: _HTTPErr):
    p = request.url.path
    if (exc.status_code == 404 and request.method == "GET" and not p.startswith(("/api/", "/agent"))
            and "text/html" in (request.headers.get("accept") or "")):
        return RedirectResponse("/", 307)
    return JSONResponse({"detail": exc.detail}, status_code=exc.status_code, headers=getattr(exc, "headers", None))


@app.get("/extension-desk-v2.zip")
def extension_zip():
    """Extension Chrome « Envoyer au desk V2 » (dossier extension/) en .zip, à télécharger depuis Paramètres
    (demande de Tim 02/12). Fichier fait à la volée : toujours la dernière version du dépôt."""
    import io
    import zipfile
    dossier = RACINE / "extension"
    tampon = io.BytesIO()
    with zipfile.ZipFile(tampon, "w", zipfile.ZIP_DEFLATED) as z:
        for f in sorted(dossier.rglob("*")):
            if f.is_file():
                z.write(f, Path("extension-desk-v2") / f.relative_to(dossier))
    return Response(tampon.getvalue(), media_type="application/zip",
                    headers={"Content-Disposition": 'attachment; filename="extension-desk-v2.zip"', "Cache-Control": "no-store"})


@app.get("/api/extension")
def extension_info():
    m = json.loads((RACINE / "extension" / "manifest.json").read_text(encoding="utf-8"))
    return {"nom": m.get("name"), "version": m.get("version")}


@app.get("/lightweight-charts.js")
def lib_graphique():
    """Bibliothèque du graphique des bougies (Lightweight Charts 4.1.3, licence Apache 2.0), servie par le desk :
    pas besoin d'internet, et le navigateur la garde en cache."""
    return FileResponse(ICI / "static" / "lightweight-charts.js", media_type="application/javascript",
                        headers={"Cache-Control": "public, max-age=2592000"})


@app.get("/api/profil")
def profil(request: Request):
    """Profils (Baptiste, Tim) avec leurs comptes, profil actif, version du code.
    Les comptes d'un profil verrouillé (code non donné sur cet appareil) ne sont pas montrés."""
    c = config()
    ok = _ouverts(request, c)
    ps = [{**x, "comptes": [y.get("nom") for y in comptes_actifs(x["id"], c)] if x["id"] in ok else [],   # sans les comptes terminés
           "a_code": profil_prive.a_un_code(x["id"]), "verrouille": x["id"] not in ok} for x in profils(c)]
    a = profil_actif(c)
    moi = next(x for x in ps if x["id"] == a["id"])
    return {"profils": ps, "profil": a["id"], "prenom": a["prenom"], "comptes": moi["comptes"],
            "a_code": moi["a_code"], "verrouille": moi["verrouille"], "version": VERSION,
            "demande_code": moi["a_code"] and not profil_prive.sans_connexion(a["id"]),
            "toujours_ouvert": a["id"] in profil_prive.OUVERTS}


class ChoixConnexion(BaseModel):
    profil: str
    code: str | None = None
    demander: bool = True


@app.post("/api/profil/connexion")
def profil_connexion(f: ChoixConnexion, request: Request):
    """Demander (ou non) le code du profil à l'ouverture du desk (Baptiste 16/12). Code du profil exigé."""
    pid = _pid(f.profil)
    try:
        profil_prive.regler_connexion(request.client.host if request.client else "", pid, f.code, f.demander)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True, "demande_code": f.demander}


class CodeProfil(BaseModel):
    profil: str
    code: str | None = None          # ouvrir
    ancien: str | None = None        # changer
    nouveau: str | None = None       # créer / changer
    coffre: dict | None = None       # coffre rechiffré avec le nouveau code (changement de code)
    acces: str | None = None         # en ligne, 1re création du code d'un profil : code d'accès du desk (code_acces.txt)


def _cookie_profil(r, pid, valeur):
    r.set_cookie(profil_prive.COOKIE + pid, valeur, max_age=profil_prive.DUREE, httponly=True, samesite="lax",
                 secure=stockage.EN_LIGNE)
    return r


def _pid(v):
    v = (v or "").lower()
    if v not in [x["id"] for x in profils()]:
        raise HTTPException(400, "Profil inconnu")
    return v


@app.post("/api/profil/ouvrir")
def profil_ouvrir(f: CodeProfil, request: Request):
    """Code du profil -> profil ouvert sur cet appareil (180 jours ou jusqu'à « Verrouiller »)."""
    pid = _pid(f.profil)
    try:
        profil_prive.verifier(request.client.host if request.client else "", pid, f.code)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return _cookie_profil(JSONResponse({"ok": True}), pid, profil_prive.jeton(pid))


@app.post("/api/profil/code")
def profil_code(f: CodeProfil, request: Request):
    """Crée le code d'un profil qui n'en a pas, ou le change (ancien code exigé)."""
    pid = _pid(f.profil)
    ip = request.client.host if request.client else ""
    if (stockage.EN_LIGNE and not profil_prive.a_un_code(pid) and not acces.cookie_ok(request.cookies.get(acces.COOKIE))
            and not acces.essayer(ip, f.acces)):
        raise HTTPException(403, "Code d'accès du desk faux ou absent (fichier Mon Drive › Desk V2 en ligne › code_acces.txt) : "
                                 "il est demandé une seule fois, pour créer le code du profil")
    try:
        j = profil_prive.definir(request.client.host if request.client else "", pid, f.nouveau, f.ancien, f.coffre)
    except ValueError as e:
        raise HTTPException(400, str(e))
    return _cookie_profil(JSONResponse({"ok": True}), pid, j)


@app.post("/api/profil/fermer")
def profil_fermer(f: CodeProfil):
    """Verrouille le profil sur cet appareil (le code sera redemandé). « * » = tous les profils. Depuis le 09/12
    (Baptiste) la page ne le fait plus à chaque chargement : seulement le bouton « Verrouiller sur cet appareil »."""
    r = JSONResponse({"ok": True})
    for pid in ([x["id"] for x in profils()] if f.profil == "*" else [_pid(f.profil)]):
        r.delete_cookie(profil_prive.COOKIE + pid, httponly=True, samesite="lax", secure=stockage.EN_LIGNE)
    return r


@app.get("/api/coffre")
def coffre_lire():
    """Coffre à mots de passe du profil : bloc chiffré par la page (le serveur ne peut pas le lire)."""
    pid = profil_actif()["id"]
    return {"coffre": profil_prive.lire_coffre(pid), "a_code": profil_prive.a_un_code(pid)}


@app.put("/api/coffre")
def coffre_ecrire(bloc: dict):
    pid = profil_actif()["id"]
    if not profil_prive.a_un_code(pid):
        raise HTTPException(400, "Crée d'abord le code de ton profil : il sert de clé au coffre")
    try:
        profil_prive.ecrire_coffre(pid, bloc.get("coffre"))
    except ValueError as e:
        raise HTTPException(400, str(e))
    return {"ok": True}


@app.get("/api/reglages-comptes")
def reglages_comptes():
    p = profil_actif()
    r = profil_prive.reglages(p["id"])
    return {"defaut": profil_prive.REGLAGES_DEFAUT,
            "comptes": [{"nom": x.get("nom"), "reglages": {**profil_prive.REGLAGES_DEFAUT, **(r.get(x.get("nom")) or {})}}
                        for x in comptes_du_profil(p["id"])]}


class ReglagesForm(BaseModel):
    nom: str
    reglages: dict


@app.put("/api/reglages-comptes")
def reglages_comptes_ecrire(f: ReglagesForm):
    p = profil_actif()
    if f.nom not in [x.get("nom") for x in comptes_du_profil(p["id"])]:
        raise HTTPException(400, "Ce compte n'est pas dans ton profil")
    s = str((f.reglages or {}).get("suite_de") or "")
    if s and s not in [x.get("nom") for x in comptes_du_profil(p["id"])]:
        raise HTTPException(400, f"« {s} » n'est pas un de tes comptes")
    profil_prive.ecrire_reglages(p["id"], f.nom, f.reglages)
    _cache_mes_comptes.clear(); _TERM.clear(); _cache_etat_comptes.clear()
    return reglages_comptes()


@app.get("/api/comptes")
def comptes():
    return [x.get("nom") for x in comptes_actifs(profil_actif()["id"])]      # comptes terminés : onglet Comptes seulement


# ---------------------------------------------------------------- gestion des comptes (écrit config.json)
class CompteForm(BaseModel):
    ancien_nom: str | None = None    # renommage / modification d'un compte existant
    nom: str
    profil: str
    login: int | None = None
    terminal: str | None = ""
    capital_initial: float | None = None
    propfirm: bool = False


def _ecrire_config(c):
    if stockage.EN_LIGNE:
        raise HTTPException(400, "Les comptes se modifient depuis le desk du PC (lancer.bat) : le desk en ligne reçoit sa config du PC")
    if not c.get("profils"):
        c["profils"] = [{"id": x["id"], "prenom": x["prenom"]} for x in profils(c)]
    (RACINE / "config.json").write_text(json.dumps(c, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


@app.get("/api/gestion/comptes")
def gestion_comptes(request: Request):
    """Comptes des profils ouverts sur cet appareil seulement (ceux d'un profil verrouillé restent cachés)."""
    c = config()
    ok = _ouverts(request, c)
    return {"profils": profils(c), "comptes": [y for y in ({**x, "profil": (x.get("profil") or profils(c)[0]["id"])}
                                                           for x in c.get("comptes") or []) if y["profil"] in ok]}


@app.post("/api/gestion/comptes")
def gestion_compte_enregistrer(f: CompteForm, request: Request):
    """Ajoute ou modifie un compte MT5 (jamais de mot de passe : MT5 garde la connexion)."""
    c = config()
    _garder_compte(request, c, f.ancien_nom or f.nom, f.profil)
    nom = f.nom.strip()
    if not nom:
        raise HTTPException(400, "Donne un nom au compte")
    if f.profil not in [x["id"] for x in profils(c)]:
        raise HTTPException(400, "Profil inconnu")
    comptes = c.get("comptes") or []
    if any(x.get("nom") == nom for x in comptes) and nom != (f.ancien_nom or ""):
        raise HTTPException(400, f"Un compte s'appelle déjà « {nom} »")
    nouveau = {"nom": nom, "profil": f.profil, "terminal": (f.terminal or "").strip(), "login": f.login or 0,
               "capital_initial": f.capital_initial or None}
    if f.propfirm:
        nouveau["propfirm"] = True
    i = next((k for k, x in enumerate(comptes) if x.get("nom") == (f.ancien_nom or nom)), None)
    if f.ancien_nom and f.ancien_nom != nom:
        profil_prive.renommer_reglages(f.profil, f.ancien_nom, nom)
    if stockage.EN_LIGNE:                      # en ligne : gardé à part (la config du PC est remplacée à chaque échange)
        if i is not None and not comptes[i].get("web") and nom != comptes[i].get("nom"):
            raise HTTPException(400, "Ce compte vient du desk du PC : renomme-le depuis le PC")
        ancien = comptes[i] if i is not None else {}
        _ecrire_comptes_web(retirer={nom, f.ancien_nom or nom},
                            ajouter={**{k: v for k, v in ancien.items() if k not in ("propfirm", "web")}, **nouveau})
        mt5_source.oublier()
        _cache_depots.clear()
        return {"ok": True}
    if i is None:
        comptes.append(nouveau)
    else:
        comptes[i] = {**{k: v for k, v in comptes[i].items() if k not in ("propfirm",)}, **nouveau}
    c["comptes"] = comptes
    _ecrire_config(c)
    mt5_source.oublier()                       # chemin / login changés : on se rebranchera proprement
    _cache_depots.clear()
    return {"ok": True}


def _garder_compte(request, c, nom, profil=None):
    """Refuse de toucher au compte d'un profil verrouillé sur cet appareil."""
    ok = _ouverts(request, c)
    premier = profils(c)[0]["id"]
    x = next((x for x in c.get("comptes") or [] if x.get("nom") == nom), None)
    if (x and (x.get("profil") or premier).lower() not in ok) or (profil and profil.lower() not in ok):
        raise HTTPException(403, "Profil verrouillé : entre son code d'abord")


@app.delete("/api/gestion/comptes")
def gestion_compte_supprimer(nom: str, request: Request):
    c = config()
    _garder_compte(request, c, nom)
    if stockage.EN_LIGNE:
        x = next((x for x in c.get("comptes") or [] if x.get("nom") == nom), None)
        if x is None:
            raise HTTPException(404, f"Compte inconnu : {nom}")
        if not x.get("web"):
            raise HTTPException(400, "Ce compte vient du desk du PC : supprime-le depuis le PC")
        _ecrire_comptes_web(retirer={nom})
        mt5_source.oublier()
        return {"ok": True}
    avant = len(c.get("comptes") or [])
    c["comptes"] = [x for x in c.get("comptes") or [] if x.get("nom") != nom]
    if len(c["comptes"]) == avant:
        raise HTTPException(404, f"Compte inconnu : {nom}")
    _ecrire_config(c)
    mt5_source.oublier()
    return {"ok": True}


_cache_etat_comptes = {}


@app.get("/api/flux")
def flux():
    """Schéma « Flux de données » de l'accueil (demande de Tim 05/12) : chaque maillon (MT5 de chaque compte, agent du PC,
    Forex Factory, Google Drive, desk) est-il vivant ? Sert à voir d'un coup d'œil où ça coupe."""
    p = profil_actif()
    comptes = etat_comptes()["comptes"]
    out = {"en_ligne": stockage.EN_LIGNE, "version": VERSION, "comptes": comptes}
    if stockage.EN_LIGNE:
        try:
            from . import distant
            a = distant.agent_status().get(p["id"])
        except Exception:
            a = None
        out["agent"] = {"ok": bool(a), "info": ("agent " + str(a.get("agent_version") or a.get("version") or "")).strip() if a else "agent éteint sur le PC"}
        from . import en_ligne
        e = en_ligne.ETAT
        drive_ok = (e.get("drive") or "").startswith("ok")
        out["drive"] = {"ok": drive_ok and not e.get("erreur"), "info": e.get("erreur") or e.get("sauvegarde") or e.get("drive") or "—"}
    else:
        out["agent"] = {"ok": any(c["ok"] for c in comptes), "info": "MT5 lu directement sur ce PC"}
        out["drive"] = {"ok": True, "info": "dossier Desk V2 du Drive"}
    annonces.semaine()                       # relit si > 30 min (sinon le schéma disait « pas encore lu » après un redémarrage)
    c = annonces._cache
    lu, so = c.get("lu") or 0, c.get("sources") or {}
    age = ("lu il y a %d min" % ((time.time() - lu) // 60)) if lu else "pas encore lu"
    frais = bool(c.get("data")) and time.time() - lu < 6 * 3600
    out["calendrier"] = {"ok": frais and so.get("ff", True) and not c.get("erreur"),
                         "info": c.get("erreur") or (age if so.get("ff", True) else "ne répond pas, réessai dans 5 min"),
                         "source": c.get("source") or ""}
    out["tradingview"] = {"ok": frais and bool(so.get("tv")),
                          "info": age if so.get("tv") else ("pas encore lu" if not lu else "ne répond pas")}
    return out


@app.get("/api/etat-comptes")
def etat_comptes():
    """Bloc du bas à gauche (demande de Tim 05/12) : chaque compte du profil est-il lu dans MT5 ? (pastille verte / rouge)"""
    p = profil_actif()
    cache = _cache_etat_comptes.get(p["id"])
    if cache and time.time() - cache[0] < 20:
        return cache[1]
    out = []
    for c in comptes_actifs(p["id"]):            # compte terminé (phase passée…) : plus vérifié
        nom = c.get("nom")
        try:
            info = _mt5(mt5_source.compte, nom)
            if nom in HORS_LIGNE:                # MT5 fermé : dernière lecture gardée
                out.append({"nom": nom, "ok": False, "hors_ligne": HORS_LIGNE[nom], "erreur": "Compte non connecté (MT5 fermé)"})
                continue
            ok = bool(info) and (not c.get("login") or info.get("login") == c.get("login"))
            out.append({"nom": nom, "ok": ok, "erreur": None if ok else "MT5 ne renvoie pas ce compte"})
        except HTTPException as e:
            out.append({"nom": nom, "ok": False, "erreur": str(e.detail)})
    res = {"comptes": out}
    _cache_etat_comptes[p["id"]] = (time.time(), res)
    return res


@app.get("/api/etat")
def etat(request: Request, compte: str = None):
    if mt5_source.disponible():
        try:
            mt5_source.utiliser_compte(_compte(compte))
        except Exception as e:
            return {**mt5_source.etat(), "erreur": str(getattr(e, "detail", e))}
        out = mt5_source.etat()
        try:
            st = ordres.statut(_compte(compte), _debloque(request))
            out.update(type_compte=st.get("type_compte"), propfirm=st.get("propfirm"),
                       ordres_possibles=st.get("autorise"), ordres=st.get("actif"), raison_ordres=st.get("raison"))
        except Exception:
            pass
        if stockage.EN_LIGNE:                    # desk en ligne : jamais d'ordre (lecture seule, MT5 via l'agent du PC)
            out.update(ordres_possibles=False, ordres=False,
                       raison_ordres="Desk en ligne : lecture seule. Les ordres se passent depuis le desk du PC (lancer.bat).")
            out["bot"] = bool(_comptes_bot())
            if _a_distance(_compte(compte)):     # compte démo ouvert par l'agent du PC : c'est lui qui vérifie et exécute
                out["ordres_distance"] = True
                try:
                    m = relais_ordres.lire("mode", {"jeton": request.cookies.get(acces.COOKIE_ORDRES)}, 10)
                    out.update(ordres_possibles=True, ordres=bool(m["debloque"]), raison_ordres="")
                except relais_ordres.Refus as e:
                    out["raison_ordres"] = str(e)
        return out
    return mt5_source.etat()


@app.get("/api/compte")
def compte_info(compte: str = None):
    return _mt5(mt5_source.compte, compte)


@app.get("/api/positions")
def positions(compte: str = None):
    return _mt5(mt5_source.positions, compte)


@app.get("/api/historique")
def historique(compte: str = None, jours: int = 30):
    return _mt5(mt5_source.historique, compte, max(1, min(jours, 3650)))


@app.get("/api/bougies")
def bougies(symbole: str, tf: str = "M5", n: int = 500, compte: str = None):
    return _mt5(mt5_source.bougies, compte, symbole, tf, max(1, min(n, 100000)))


@app.get("/api/symboles")
def symboles(compte: str = None):
    return _mt5(mt5_source.symboles, compte)


_cache_depots = {}   # nom du compte -> (heure, total des dépôts, premier dépôt)

# Lecture MT5 d'un compte gardée 20 s (Tim 13/12 : Journal lent). Avant, chaque changement de période / de compte
# relisait tout l'historique sur le PC 4 à 5 fois (dashboard, courbe, calendrier, « Tous mes trades ») ; maintenant
# une seule lecture (10 ans de deals + ordres pour le stop), et chaque vue filtre sa période dedans.
_cache_lect = {}
_verrous_lect = {}
LECT_TTL = 20


def _lecture(compte=None):
    c = _compte(compte)
    nom = c.get("nom")
    cle = (profil_actif()["id"], nom)
    with _verrous_lect.setdefault(cle, threading.Lock()):
        x = _cache_lect.get(cle)
        if x and time.time() - x[0] < LECT_TTL:
            return x[1]

        def lire():
            return (mt5_source.compte(), mt5_source.positions(), mt5_source.historique(3650),
                    mt5_source.decalage_serveur(), mt5_source.ordres_historique(3650))
        info, pos, deals, dec, ordres = _mt5(lire, compte)
        total, premier = calculs.depots(deals)
        _cache_depots[nom] = (time.time(), total, premier)
        v = {"c": c, "info": info, "pos": pos, "deals": deals, "dec": dec or 0, "depots": (total, premier),
             "stops": {o.get("ticket"): o.get("sl") for o in ordres or [] if o.get("sl")}}
        if info is not None:
            _cache_lect[cle] = (time.time(), v)
        return v


def _deals_depuis(deals, jours):
    lim = time.time() - jours * 86400
    return [d for d in deals if (d.get("time") or 0) >= lim]


def _un_r_de(nom, capital, positions_fermees):
    r = {**profil_prive.REGLAGES_DEFAUT, **(profil_prive.reglages(profil_actif()["id"]).get(nom) or {})}
    return calculs.un_r_compte(r, capital, positions_fermees)[0]


def _depots(nom):
    """Dépôts / retraits sur tout l'historique (lu au plus toutes les 10 min : c'est lourd et ça bouge peu)."""
    c = _cache_depots.get(nom)
    if c and time.time() - c[0] < 600:
        return c[1], c[2]
    total, premier = calculs.depots(mt5_source.historique(3650))
    _cache_depots[nom] = (time.time(), total, premier)
    return total, premier


_cache_mes_comptes = {}   # (profil, compte, mois) -> (heure, résumé) : relu au plus toutes les 25 s


@app.get("/api/mes-comptes")
def mes_comptes(mois: str = None):
    """Onglet Comptes : où en est chaque compte du profil, stats du mois, payouts (retraits MT5), prochain payout.
    Réglages (financé / challenge, limites, rythme des payouts, part) : /api/reglages-comptes."""
    p = profil_actif()
    maintenant = marche.paris(time.time())
    mois = mois if mois and len(mois) == 7 else maintenant.strftime("%Y-%m")
    regl = profil_prive.reglages(p["id"])
    an, m = int(mois[:4]), int(mois[5:7])
    out = []
    for c in comptes_du_profil(p["id"]):
        nom = c.get("nom")
        r = {**profil_prive.REGLAGES_DEFAUT, **(regl.get(nom) or {})}
        fini = termines(p["id"]).get(nom)
        cle = (p["id"], nom, mois)
        cache = _cache_mes_comptes.get(cle)
        if cache and time.time() - cache[0] < 25:
            out.append({**cache[1], "termine": fini})
            continue

        try:                                      # même lecture que le Dashboard / Journal (gardée, clé stable)
            L = _lecture(nom)
            info, pos, deals, dec, (_, premier), stops = L["info"], L["pos"], L["deals"], L["dec"], L["depots"], L["stops"]
            if info is None:
                raise HTTPException(502, "MT5 ne renvoie pas les infos du compte")
            capital = float(c.get("capital_initial") or premier or 10000)
            res = {"nom": nom, "propfirm": bool(c.get("propfirm")), "reglages": r, "hors_ligne": HORS_LIGNE.get(nom),
                   **calculs.resume_compte(info, pos, deals, dec or 0, capital, mois, r, marche.paris, stops=stops, nom=nom)}
        except HTTPException as e:
            res = {"nom": nom, "reglages": r, "erreur": str(e.detail)}
        _cache_mes_comptes[cle] = (time.time(), res)
        out.append({**res, "termine": fini, **({"hors_ligne": None} if fini else {})})
    # « Tous les comptes » : un trade copié sur plusieurs comptes (ou complété en 2 ordres) ne compte qu'une fois
    toutes = [{**t, "compte": c["nom"]} for c in out if not c.get("erreur") for t in c["mois"].get("_positions", [])]
    groupes = [t for t in calculs.regrouper(toutes, {c["nom"]: c.get("un_r") for c in out if not c.get("erreur")})]
    ensemble = calculs.stats_trades(groupes)
    ensemble["par_jour_r"], ensemble["baisse_max_r"] = calculs.jours_r(groupes, lambda t: marche.paris(t).date().isoformat())
    propres = []
    for c in out:
        if c.get("mois"):
            c = {**c, "mois": {k: v for k, v in c["mois"].items() if k != "_positions"}}
        propres.append(c)
    return {"mois": mois, "aujourdhui": maintenant.date().isoformat(), "comptes": propres, "ensemble": ensemble}


TOUS = "*"          # « Tous les comptes » dans le Journal (demande de Tim 05/12)


def _noms_comptes(tous=False):
    """Comptes du profil (sans les comptes terminés, sauf tous=True : stats du Journal)."""
    f = comptes_du_profil if tous else comptes_actifs
    return [x.get("nom") for x in f(profil_actif()["id"]) if x.get("nom")]


def _un_r(r, cap):
    """Montant de 1 R d'un compte : réglage « risque_r », sinon 2,5 % du capital jusqu'à 25 000, 2 % au-dessus."""
    return round(float(r.get("risque_r") or 0) or cap * (0.025 if cap <= 25000 else 0.02), 2)


def _objectif(nom, d):
    """Challenge : combien de R il manque pour passer à la phase suivante (demande de Tim 05/12).
    1 R = réglage « risque_r » du compte, sinon 2,5 % du capital jusqu'à 25 000, 2 % au-dessus (règles de Tim)."""
    r = {**profil_prive.REGLAGES_DEFAUT, **(profil_prive.reglages(profil_actif()["id"]).get(nom) or {})}
    if r.get("type") != "challenge" or not d.get("capital"):
        return None
    cap = d["capital"]
    un_r = _un_r(r, cap)
    cible = cap * float(r.get("objectif_pct") or 10) / 100
    reste = max(0.0, cible - (d.get("gain_total") or 0))
    return {"nom": nom, "objectif_pct": r.get("objectif_pct"), "un_r": round(un_r, 2), "reste": round(reste, 2),
            "r_manquants": round(reste / un_r, 2) if un_r else None, "devise": d.get("devise"), "auto": not r.get("risque_r")}


def _fusion_courbes(courbes):
    """Courbes de P&L cumulé de plusieurs comptes -> une seule : à chaque trade, somme des derniers cumuls connus
    de chaque compte ; un seul point « maintenant » à la fin (flottants additionnés)."""
    evts = sorted(((p["t"], i, p) for i, c in enumerate(courbes) for p in c if p.get("type") == "trade"),
                  key=lambda x: x[0])
    der, out = [0.0] * len(courbes), [{"t": None, "v": 0.0, "type": "debut"}]
    for i, c in enumerate(courbes):                       # avant le 1er trade de la période : le cumul de départ
        if c and c[0].get("type") == "debut":
            der[i] = c[0].get("v") or 0.0
    out[0]["v"] = round(sum(der), 2)
    out[0]["t"] = min((c[0]["t"] for c in courbes if c and c[0].get("t") is not None), default=None)
    for t, i, p in evts:
        der[i] = p.get("v") or 0.0
        out.append({**p, "v": round(sum(der), 2)})
    fins = [c[-1] for c in courbes if c and c[-1].get("type") == "maintenant"]
    if fins:
        out.append({**fins[0], "t": max(f["t"] for f in fins), "pnl": round(sum(f.get("pnl") or 0 for f in fins), 2),
                    "v": round(sum(c[-1].get("v") or 0 for c in courbes if c), 2)})
    return out


def _dashboard_tous(jours):
    ds = []
    for nom in _noms_comptes():
        try:
            ds.append((nom, dashboard(nom, jours)))
        except HTTPException:
            continue
    if not ds:
        raise HTTPException(502, "Aucun compte lu dans MT5")
    S = lambda k: round(sum(d.get(k) or 0 for _, d in ds), 2)
    pire_nom, pire = min(ds, key=lambda x: x[1]["drawdown_pct"] / (x[1]["drawdown_limite_pct"] or 10))
    trades = []
    for nom, d in ds:
        trades += [{**t, "compte": nom} for t in d["derniers_trades"]]
    trades = calculs.regrouper(trades)
    pos = [{**p, "compte": nom} for nom, d in ds for p in d["positions"]]
    eq, pj = S("equite"), S("pnl_jour")
    cap, gain = S("capital"), S("gain_total")
    return {"devise": ds[0][1]["devise"], "tous": True, "comptes_lus": [n for n, _ in ds],
            "compte": {"login": None, "serveur": "Tous les comptes", "nom": "Tous"},
            "equite": eq, "balance": S("balance"), "flottant": S("flottant"),
            "equite_jour_pct": round(pj / (eq - pj) * 100, 2) if eq - pj else 0.0,
            "pnl_jour": pj, "pnl_ferme_jour": S("pnl_ferme_jour"),
            "trades_jour": sum(1 for t in trades if t["ferme_utc"] >= min(d["debut_jour_utc"] for _, d in ds)),
            "capital": cap, "gain_total": gain, "gain_total_pct": round(gain / cap * 100, 2) if cap else None,
            "drawdown_pct": pire["drawdown_pct"], "drawdown_limite_pct": pire["drawdown_limite_pct"], "dd_compte": pire_nom,
            "marge_libre": S("marge_libre"), "niveau_marge": None,
            "positions": pos, "lots_ouverts": round(sum(p["lots"] or 0 for p in pos), 2),
            "derniers_trades": trades[:8], "courbe": _fusion_courbes([d["courbe"] for _, d in ds]), "jours": jours,
            "objectifs": [o for o in (_objectif(n, d) for n, d in ds) if o]}


@app.get("/api/dashboard")
def dashboard(compte: str = None, jours: int = 30):
    """Tout le Dashboard en un appel : chiffres clés, courbe, positions, derniers trades (calculs.py)."""
    jours = max(1, min(jours, 3650))
    if compte == TOUS:
        return _dashboard_tous(jours)
    L = _lecture(compte)
    c, info, pos, dec, (total_depots, premier_depot) = L["c"], L["info"], L["pos"], L["dec"], L["depots"]
    deals = _deals_depuis(L["deals"], jours)
    if info is None:
        mt5_source.oublier()
        raise HTTPException(502, "MT5 ne renvoie pas les infos du compte (terminal déconnecté ?) : nouvel essai dans 5 s")
    limite = c.get("drawdown_max_pct") or config().get("drawdown_max_pct") or 10
    # capital de départ (le « 0 » de la courbe) : config.json, sinon le 1er dépôt lu dans MT5, sinon 10 000
    capital = float(c.get("capital_initial") or premier_depot or 10000)
    un_r = _un_r_de(c.get("nom"), capital, calculs.trades_fermes(deals, dec, L["stops"]))
    out = calculs.dashboard(info, pos, deals, dec or 0, jours, capital, total_depots, float(limite), stops=L["stops"], un_r=un_r)
    o = _objectif(c.get("nom"), out)
    out["objectifs"] = [o] if o else []
    return out


@app.get("/api/annonces")
def annonces_semaine(forcer: bool = False):
    """Annonces économiques de cette semaine et de la suivante (Forex Factory + Investing, 8 devises)."""
    data, erreur = annonces.semaine(forcer)
    return {"annonces": data, "erreur": erreur, "source": annonces.source()}


@app.get("/api/notifications")
def notifications(compte: str = None):
    """Notifications du Dashboard (liste et règles : notifs.py). Celles supprimées avec la croix sont retirées."""
    data, _ = annonces.semaine()
    cfg, p = config(), profil_actif()
    try:
        c = _compte(compte)
    except HTTPException as e:                    # profil sans compte MT5 : seulement ce qui ne dépend pas de MT5
        return [{"niveau": "info", "cle": "aucun-compte", "titre": str(e.detail), "detail": ""}]
    d = mt5 = err = None
    try:
        d = dashboard(compte, 30)
        mt5 = _mt5(notifs.lire_mt5, compte, c)
    except HTTPException as e:
        err = str(e.detail)
    _marche()
    caches = notifs.masquees(p["id"])
    return [n for n in notifs.construire(d, data, c, cfg, RACINE, p, mt5, err) if n["cle"] not in caches]


class Masque(BaseModel):
    cle: str


@app.post("/api/notifications/masquer")
def notifications_masquer(m: Masque):
    """Croix sur une notification : elle ne revient plus (une nouvelle situation = une nouvelle notification)."""
    notifs.masquer(profil_actif()["id"], m.cle)
    return {"ok": True}


class JournalPsyForm(BaseModel):
    date: str
    texte: str = ""


@app.get("/api/journal-psy")
def journal_psy_lire():
    """Journal psy du profil (privé, comme les comptes) : un texte par jour."""
    return profil_prive.journal_psy(profil_actif()["id"])


@app.put("/api/journal-psy")
def journal_psy_ecrire(f: JournalPsyForm):
    try:
        return profil_prive.ecrire_journal_psy(profil_actif()["id"], f.date, f.texte)
    except ValueError as e:
        raise HTTPException(400, str(e))


_cache_accueil = {}   # profil -> (heure, réponse) : relu au plus toutes les 60 s


@app.get("/api/accueil")
def accueil():
    """Accueil (Tim 05/12, « je la trouve un peu vide ») : résumé de la semaine (depuis lundi 0h Paris) et 5 derniers
    trades fermés, tous comptes ensemble (1 trade = 1 idée, même copié sur plusieurs comptes), % par compte."""
    p = profil_actif()
    cache = _cache_accueil.get(p["id"])
    if cache and time.time() - cache[0] < 60:
        return cache[1]
    maintenant = marche.paris(time.time())
    lundi = (maintenant - timedelta(days=maintenant.weekday())).replace(hour=0, minute=0, second=0, microsecond=0)
    debut_sem = time.time() - (maintenant - lundi).total_seconds()     # paris() est naïf : on repasse par l'écart
    toutes, capitaux, erreurs = [], {}, []
    for c in comptes_du_profil(p["id"]):
        nom = c.get("nom")

        def lire():
            return mt5_source.historique(21), mt5_source.decalage_serveur(), _depots(nom)
        try:
            deals, dec, (_, premier) = _mt5(lire, nom)
        except HTTPException as e:
            erreurs.append(nom)
            continue
        capitaux[nom] = float(c.get("capital_initial") or premier or 10000)
        toutes += [{**t, "compte": nom} for t in calculs.trades_fermes(deals, dec or 0)]
    trades = calculs.regrouper(toutes)
    for t in trades:
        t["pct_par_compte"] = {k: round(v / capitaux[k] * 100, 2) for k, v in t["pnl_par_compte"].items() if capitaux.get(k)}
    sem = [t for t in trades if t["ferme_utc"] >= debut_sem]
    st = calculs.stats_trades(sem)
    out = {"debut_semaine": int(debut_sem), "erreurs": erreurs,
           "semaine": {"n": st["n"], "gagnants": st["gagnants"], "reussite": st["reussite"],
                       "pnl": round(sum(t["pnl"] for t in sem), 2),
                       "pct_par_compte": {k: round(sum(t["pct_par_compte"].get(k, 0) for t in sem), 2) for k in capitaux}},
           "derniers": [{k: t[k] for k in ("symbole", "sens", "pnl", "ferme_utc", "ouvert_utc", "pct_par_compte")} for t in trades[:5]],
           # 7 derniers jours (Tim 05/12) : trades fermés chaque jour (heure de Paris), le texte vient de /api/journal-psy
           "jours": [{"date": j, "trades": [{k: t[k] for k in ("symbole", "sens", "pnl", "ferme_utc", "pct_par_compte")}
                                           for t in reversed(trades) if marche.paris(t["ferme_utc"]).date().isoformat() == j]}
                     for j in [(maintenant - timedelta(days=i)).date().isoformat() for i in range(6, -1, -1)]]}
    _cache_accueil[p["id"]] = (time.time(), out)
    return out


@app.get("/api/journal/trades")
def journal_trades(compte: str = None, jours: int = 45):
    """Trades fermés (1 ligne par position) des `jours` derniers jours : sert au calendrier du Journal."""
    jours = max(1, min(jours, 3650))
    if compte == TOUS:
        tout, devise, capital, uns = [], "", 0.0, {}
        for nom in _noms_comptes(tous=True):         # comptes terminés compris : leurs trades restent dans les stats
            try:
                d = journal_trades(nom, jours)
            except HTTPException:
                continue
            devise, capital = devise or d["devise"], capital + d["capital"]
            tout += [{**t, "compte": nom} for t in d["trades"]]
            uns[nom] = d.get("un_r")
        return {"devise": devise, "capital": capital, "trades": calculs.regrouper(tout, uns)}
    c = _compte(compte)
    cle = f"trades_mt5:{profil_actif()['id']}:{c.get('nom')}"
    try:
        L = _lecture(compte)
        info, dec, (_, premier) = L["info"], L["dec"], L["depots"]
        deals = _deals_depuis(L["deals"], jours)
    except HTTPException as e:
        # MT5 ne répond pas (agent éteint, téléphone) : les trades gardés de la dernière lecture (Tim 08/12)
        g = _meta_json(cle)
        if not g.get("trades"):
            raise
        debut = time.time() - jours * 86400
        return {"devise": g.get("devise", ""), "capital": g.get("capital", 10000), "memo": g.get("le"), "mt5_raison": str(e.detail),
                "trades": _sans_ignores([t for t in g["trades"] if t["ferme_utc"] >= debut])}
    capital = float(c.get("capital_initial") or premier or 10000)
    pf = calculs.trades_fermes(deals, dec or 0, L["stops"])
    un_r = _un_r_de(c.get("nom"), capital, pf)
    out = {"devise": (info or {}).get("currency") or "", "capital": capital, "un_r": un_r,
           "trades": calculs.regrouper(pf, un_r)}   # 1 trade = 1 idée ; r = résultat ÷ risque réel du stop
    try:                                # copie gardée (et sauvegardée) : fusion avec ce qui était déjà gardé
        g = _meta_json(cle)
        tous = {str(t.get("position")): t for t in g.get("trades") or []}
        tous.update({str(t.get("position")): t for t in out["trades"]})
        garde = sorted(_sans_ignores(tous.values()), key=lambda t: t["ferme_utc"], reverse=True)
        _meta_ecrire(cle, {"devise": out["devise"], "capital": capital, "le": datetime.now().isoformat(timespec="minutes"),
                           "trades": [t for t in garde if t["ferme_utc"] >= time.time() - 400 * 86400]})
    except Exception as e:
        print(f"[journal] copie des trades : {e}")
    return out


def _meta_json(cle):
    db = stockage.connexion()
    try:
        r = db.execute("SELECT valeur FROM meta WHERE cle=?", (cle,)).fetchone()
    finally:
        db.close()
    try:
        return json.loads(r[0]) if r else {}
    except ValueError:
        return {}


def _meta_ecrire(cle, val):
    db = stockage.connexion()
    try:
        with db:
            db.execute("INSERT OR REPLACE INTO meta(cle, valeur) VALUES (?, ?)", (cle, json.dumps(val)))
    finally:
        db.close()


# ---------------------------------------------------------------- Trades ignorés (Tim 08/12 : trade d'activation d'un compte)
_IGN = [0.0, set()]


def _ignores():
    """Positions MT5 que le desk ne compte plus (Journal, calendrier, Dashboard, Comptes) : meta « trades_ignores »."""
    if time.time() - _IGN[0] > 20:
        _IGN[1] = {str(x.get("position")) for x in _meta_json("trades_ignores").get("liste") or []}
        _IGN[0] = time.time()
    return _IGN[1]


calculs.IGNORES = _ignores


def _sans_ignores(trades):
    ign = _ignores()
    return [t for t in trades if not ({str(p) for p in (t.get("positions") or [t.get("position")])} & ign)]


class Ignorer(BaseModel):
    positions: list
    symbole: str | None = None
    sens: str | None = None
    ferme_utc: float | None = None
    pnl: float | None = None
    comptes: list = []


@app.get("/api/trades/ignores")
def trades_ignores():
    return {"liste": _meta_json("trades_ignores").get("liste") or []}


@app.post("/api/trades/ignores")
def trades_ignorer(f: Ignorer):
    if not f.positions:
        raise HTTPException(400, "Trade sans numéro de position MT5")
    g = _meta_json("trades_ignores")
    liste = g.get("liste") or []
    deja = {str(x.get("position")) for x in liste}
    for p in f.positions:
        if str(p) not in deja:
            liste.append({"position": str(p), "symbole": f.symbole, "sens": f.sens, "ferme_utc": f.ferme_utc, "pnl": f.pnl,
                          "comptes": f.comptes, "le": datetime.now().isoformat(timespec="minutes")})
    _meta_ecrire("trades_ignores", {"liste": liste})
    _IGN[0] = 0
    _cache_accueil.clear()
    return {"ok": True, "liste": liste}


@app.delete("/api/trades/ignores/{position}")
def trades_remettre(position: str):
    liste = [x for x in _meta_json("trades_ignores").get("liste") or [] if str(x.get("position")) != position]
    _meta_ecrire("trades_ignores", {"liste": liste})
    _IGN[0] = 0
    _cache_accueil.clear()
    return {"ok": True, "liste": liste}


# ---------------------------------------------------------------- Fiche d'un trade réel (Journal, demande de Tim 07/12)
# Captures : prises par l'extension quand Tim colle son idée (onglet Idée de trade) → table prises, rattachées ensuite
# au trade MT5 de même paire / sens / entrée. Trades de la V1 : lignes r1: (import V1), avec leurs captures et leur note.
# Note A→D : celle de la V1 si elle existe, sinon calculée (note_ad.py, bougies MT5 via l'agent) et gardée en mémoire.
class PriseForm(BaseModel):
    symbole: str
    entree: float
    stop: float
    tp: float | None = None
    tendance: dict | None = None
    ob: str = ""
    shots: list = []                # [{ut, data}] captures M15 / H1 / H2 / H4 de l'extension


def _enregistrer_image(data):
    import hashlib
    octets, typ = captures._data_url(data)
    if typ not in captures.EXT:
        raise ValueError(typ)
    h = hashlib.sha256(octets).hexdigest()[:40]
    dossier = stockage.DOSSIER / "captures"
    dossier.mkdir(parents=True, exist_ok=True)
    f = dossier / f"{h}.{captures.EXT[typ]}"
    if not f.exists():
        f.write_bytes(octets)
    return h, typ


@app.post("/api/prises")
def prise_enregistrer(f: PriseForm):
    """Idée collée depuis TradingView : garde ses captures pour la fiche du futur trade. Même idée recollée dans les
    24 h (même paire, entrée, stop) = mise à jour, ses captures TradingView sont remplacées."""
    prof, base = profil_actif()["id"], annonces.symbole_base(f.symbole)
    sens = "long" if f.stop < f.entree else "short"
    maintenant = datetime.now().isoformat(timespec="minutes")
    hier = (datetime.now() - timedelta(hours=24)).isoformat(timespec="minutes")
    imgs = []
    for i, x in enumerate(f.shots or []):
        data = x if isinstance(x, str) else (x or {}).get("data")
        ut = "" if isinstance(x, str) else str((x or {}).get("ut") or "")
        try:
            imgs.append((f"tv_{ut or i + 1}", *_enregistrer_image(data)))
        except Exception:
            continue
    db = stockage.connexion()
    try:
        with db:
            r = db.execute("SELECT id FROM prises WHERE profil=? AND symbole=? AND entree=? AND stop=? AND cree_le>=? "
                           "ORDER BY id DESC", (prof, base, f.entree, f.stop, hier)).fetchone()
            if r:
                pid = r["id"]
                db.execute("UPDATE prises SET tp=?, cree_le=?, tendance=COALESCE(?, tendance), ob=? WHERE id=?",
                           (f.tp, maintenant, json.dumps(f.tendance) if f.tendance else None, f.ob, pid))
            else:
                import uuid
                pid = db.execute("INSERT INTO prises(uid, profil, symbole, sens, entree, stop, tp, cree_le, tendance, ob) VALUES (?,?,?,?,?,?,?,?,?,?)",
                                 (uuid.uuid4().hex, prof, base, sens, f.entree, f.stop, f.tp, maintenant,
                                  json.dumps(f.tendance) if f.tendance else None, f.ob)).lastrowid
            if imgs:
                db.execute("DELETE FROM captures WHERE backtest_id=? AND cle LIKE 'tv_%'", (-pid,))
                db.executemany("INSERT OR REPLACE INTO captures(backtest_id, cle, empreinte, type) VALUES (?,?,?,?)",
                               [(-pid, c, h, t) for c, h, t in imgs])
    finally:
        db.close()
    return {"ok": True, "id": pid, "captures": len(imgs)}


def _prise(pid):
    db = stockage.connexion()
    try:
        r = db.execute("SELECT * FROM prises WHERE id=? AND profil=?", (pid, profil_actif()["id"])).fetchone()
    finally:
        db.close()
    if not r:
        raise HTTPException(404, "Trade introuvable")
    return dict(r)


@app.get("/api/prises/{pid:int}/capture/{cle}")
def prise_capture(pid: int, cle: str, v: str = ""):
    _prise(pid)
    try:
        octets, typ = captures.image({"id": -pid, "source": "prise"}, cle, RACINE)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    from fastapi.responses import Response
    return Response(octets, media_type=typ, headers={"Cache-Control": "private, max-age=31536000, immutable"})


def _reels_v1():
    """Vrais trades de la V1 du profil (source r1:) avec leurs n° de position MT5."""
    src = _sources_bt("reels")[0]
    db = stockage.connexion()
    try:
        rows = [dict(r) for r in db.execute("SELECT id, symbole, sens, ouvert, ferme, entree, stop, tp, sortie, r, brut "
                                            "FROM backtests WHERE source=? ORDER BY ouvert DESC", (src,))]
    finally:
        db.close()
    for r in rows:
        b = json.loads(r.pop("brut") or "{}")
        r["positions"] = [x.strip() for x in str(b.get("mt5_position_ids") or "").replace(";", ",").split(",") if x.strip()]
        r["note"] = b.get("grade_calc") if b.get("grade_calc") not in (None, "", "-") else None
        try:
            r["note_info"] = json.loads(b.get("grade_info") or "{}")
        except (TypeError, ValueError):
            r["note_info"] = {}
        r["v1_id"] = r.pop("id")
    return rows


@app.get("/api/journal/v1")
def journal_v1():
    """Liste des vrais trades de la V1 (Journal › Tous mes trades)."""
    return {"trades": _reels_v1()}


class FicheTrade(BaseModel):
    v1_id: int | None = None
    symbole: str | None = None
    sens: str | None = None          # BUY | SELL
    positions: list = []
    ouvert_utc: float | None = None
    ferme_utc: float | None = None
    lots: float | None = None
    pnl: float | None = None
    prix_entree: float | None = None
    prix_sortie: float | None = None
    raison: str | None = None
    comptes: list = []


_CLOTURE = {"sl": "Stop loss touché", "tp": "Take profit touché", "stop out": "Stop out (marge)"}


def _note_memo(cle, calcul):
    db = stockage.connexion()
    try:
        r = db.execute("SELECT valeur FROM meta WHERE cle='notes_ad'").fetchone()
    finally:
        db.close()
    tout = json.loads(r[0]) if r else {}
    if cle in tout:
        return tout[cle]["note"], tout[cle]["info"]
    note, info = calcul()
    if note:
        tout[cle] = {"note": note, "info": info, "le": datetime.now().isoformat(timespec="minutes")}
        db = stockage.connexion()
        try:
            with db:
                db.execute("INSERT OR REPLACE INTO meta(cle, valeur) VALUES ('notes_ad', ?)", (json.dumps(tout),))
        finally:
            db.close()
    return note, info


@app.post("/api/journal/fiche")
def journal_fiche(t: FicheTrade):
    """Fiche d'un trade réel : niveaux, résultat, clôture, note A→D, captures (V1 ou prises de l'extension)."""
    v1 = None
    reels = _reels_v1()
    if t.v1_id is not None:
        v1 = next((r for r in reels if r["v1_id"] == t.v1_id), None)
        if not v1:
            raise HTTPException(404, "Trade de la V1 introuvable")
    else:
        pos = {str(p) for p in t.positions or []}
        v1 = next((r for r in reels if pos & set(r["positions"])), None)
    out = {"source": "v1" if v1 else "v2", "captures": [], "note": None, "note_info": {}, "note_err": None}
    if v1:
        out.update(symbole=v1["symbole"], sens="BUY" if v1["sens"] == "long" else "SELL", ouvert=v1["ouvert"], ferme=v1["ferme"],
                   entree=v1["entree"], stop=v1["stop"], tp=v1["tp"], sortie=v1["sortie"], r=v1["r"],
                   note=v1["note"], note_info=v1["note_info"])
        b = _backtest(v1["v1_id"])
        out["captures"] = [{**c, "url": f"/api/backtests/{v1['v1_id']}/capture/{c['cle']}?v={c['v']}"} for c in captures.liste(b, RACINE)]
    if t.v1_id is None:                 # trade lu dans MT5 : ses chiffres priment
        if not t.symbole or not t.ouvert_utc:
            raise HTTPException(400, "Trade incomplet")
        base, achat = annonces.symbole_base(t.symbole), t.sens == "BUY"
        out.update(symbole=base, sens=t.sens, ouvert=fiche_bt.paris_iso(t.ouvert_utc), ferme=fiche_bt.paris_iso(t.ferme_utc) if t.ferme_utc else None,
                   lots=t.lots, pnl=t.pnl, comptes=t.comptes, cloture=_CLOTURE.get(t.raison or "", "Fermé à la main (ou par une règle du desk)"))
        if t.prix_entree:
            out["entree"] = t.prix_entree
        if t.prix_sortie:
            out["sortie"] = t.prix_sortie
        # captures de l'idée collée avant le trade : même paire, même sens, entrée proche, collée dans les 5 jours avant
        ouvert = marche.paris(t.ouvert_utc)
        db = stockage.connexion()
        try:
            cands = [dict(r) for r in db.execute(
                "SELECT * FROM prises WHERE profil=? AND symbole=? AND sens=? AND cree_le BETWEEN ? AND ?",
                (profil_actif()["id"], base, "long" if achat else "short",
                 (ouvert - timedelta(days=5)).isoformat(timespec="minutes"), (ouvert + timedelta(hours=1)).isoformat(timespec="minutes")))]
        finally:
            db.close()
        e = t.prix_entree
        cands = [c for c in cands if e is None or abs(c["entree"] - e) <= max(abs(c["entree"] - c["stop"]) * 0.3, idees.pip_of(base) * 3)]
        pr = min(cands, key=lambda c: (abs(c["entree"] - e) if e else 0, -c["id"]), default=None)
        if pr:
            out["prise"] = pr["id"]
            if not v1:
                out.update(stop=pr["stop"], tp=pr["tp"])
                try:
                    out["tendance"] = json.loads(pr["tendance"]) if pr["tendance"] else None
                except ValueError:
                    pass
            db = stockage.connexion()
            try:
                caps = [dict(r) for r in db.execute("SELECT cle, empreinte FROM captures WHERE backtest_id=?", (-pr["id"],))]
            finally:
                db.close()
            out["captures"] = out["captures"] + [{"cle": c["cle"], "nom": "TradingView " + c["cle"][3:].replace("15", "M15").replace("60", "H1").replace("120", "H2").replace("240", "H4"),
                                                  "v": c["empreinte"], "url": f"/api/prises/{pr['id']}/capture/{c['cle']}?v={c['empreinte']}"}
                                                 for c in sorted(caps, key=lambda c: c["cle"])]
        if out.get("stop") and out.get("entree") and out.get("sortie") and not v1:
            risque = abs(out["entree"] - out["stop"])
            out["r"] = round((1 if achat else -1) * (out["sortie"] - out["entree"]) / risque, 2) if risque else None
        if not out["note"]:
            raison = []
            calc = lambda: _mt5_doux(lambda: note_ad.calculer(
                base, achat, t.ouvert_utc, list(idees.SELL_MIN_SL),
                lambda p2, tf, a, b_: mt5_source.bougies_periode(ordres.trouver_symbole(p2), tf, a, b_)), None, raison) \
                or (None, {"err": raison[0] if raison else "MT5 ne répond pas"})
            out["note"], info = _note_memo(f"{base}|{t.sens}|{int(t.ouvert_utc)}", calc)
            out["note_info"], out["note_err"] = (info, None) if out["note"] else ({}, info.get("err"))
    out["note_texte"] = note_ad.TEXTE.get(out["note"] or "", "")
    out["note_detail"] = note_ad.explication(out["note_info"])
    return out


# ---------------------------------------------------------------- Backtests (importés de la V1)

@app.get("/api/synchro")
def synchro_etat():
    """État de la synchronisation entre les PC (synchro.py) ; en ligne, + la sauvegarde sur le Drive (en_ligne.py)."""
    if stockage.EN_LIGNE:
        from . import en_ligne
        return {**synchro.ETAT, "en_ligne": en_ligne.statut()}
    return synchro.ETAT


@app.post("/api/synchro")
def synchro_maintenant():
    """Synchronise tout de suite (sans attendre le tour de fond d'une minute)."""
    try:
        recus = synchro.tour(Path(config().get("dossier_donnees") or (RACINE / "donnees")))
    except Exception as e:
        raise HTTPException(500, f"Synchronisation impossible : {e}")
    return {**synchro.ETAT, "recus_ce_tour": recus}


@app.post("/api/backtests/import")
def backtests_import():
    """Relit la base de la V1 (copie, lecture seule) et met à jour les backtests de la V2."""
    try:
        return import_v1.importer(config(), RACINE, profil_actif()["profil_v1"])
    except (FileNotFoundError, ValueError) as e:
        raise HTTPException(404, str(e))
    except Exception as e:                                  # base illisible, copie impossible…
        raise HTTPException(500, f"Import impossible : {e}")


def _sources_bt(source="tout"):
    """Sources des backtests du profil actif : v1 (importés de la V1), v2 (pris dans la V2) ou les deux
    (« tout » et « plan » : le plan se calcule sur V1 + V2) ; « reels » = vrais trades du journal de la V1
    (source r1:, jamais mélangés aux backtests)."""
    p = profil_actif()
    v1, v2 = f"v1:{p['profil_v1']}", f"v2:{p['id']}"
    if source == "reels":
        return [f"r1:{p['profil_v1']}"]
    return [v1] if source == "v1" else [v2] if source == "v2" else [v1, v2]


def _v(source):
    """Pastille d'une ligne : v1 | v2 | reel."""
    s = source or "v1"
    return "reel" if s.startswith("r1:") else s[:2]


# « Plan » = ce que Tim DEVRAIT prendre : mêmes règles que la page Backtest de la V1 (`_plan_set`, `_keep_plan`,
# `PLAN_AMP_MAX`, `_decorr_first` dans trading_os/app/main.py), reprises telles quelles.
PLAN_AMP_MAX = 0.7                                    # amplitude du jour déjà parcourue à l'entrée, en %
PLAN_HORS = ("loupe", "correle", "horaire", "avant_news")   # backtests « data » de la V1 : jamais dans le plan


def _garde_plan(ouvert):
    """Heures du plan (V1 `_keep_plan`) : pas d'entrée 12h30-13h30, pas d'entrée mer/ven à partir de 17h.
    Heure illisible → exclu (prudence)."""
    try:
        dt = datetime.fromisoformat(ouvert)
    except (TypeError, ValueError):
        return False
    hm = dt.hour * 60 + dt.minute
    if 12 * 60 + 30 <= hm < 13 * 60 + 30:
        return False
    return not (dt.weekday() in (2, 4) and dt.hour >= 17)


def _expo(symbole, sens):
    """Exposition par devise : {base:+1, cotée:-1} à l'achat, inversé à la vente (V1 `_expo`)."""
    s = (symbole or "").upper()
    base, cotee = s[:3], s[3:6]
    return {base: -1, cotee: 1} if (sens or "") == "short" else {base: 1, cotee: -1}


def _filtre_plan(lignes):
    """Backtests conformes au plan (lignes triées par heure d'entrée) : backtests purs (pas loupé / corrélé /
    hors horaire / avant news de la V1), clôturés, dans les heures du plan, amplitude du jour < 0,7 % (non mesurée =
    gardé, comme la V1), puis un seul de deux setups corrélés le même jour : le premier (V1 `_decorr_first`)."""
    gardes, vus = [], []
    for b in lignes:
        brut = {}
        if b.get("brut"):
            try:
                brut = json.loads(b["brut"]) or {}
            except (TypeError, ValueError):
                brut = {}
        if (brut.get("origin") or "") in PLAN_HORS:
            continue
        if brut.get("status") and brut["status"] != "closed":
            continue
        if b.get("r") is None or not _garde_plan(b.get("ouvert")):
            continue
        amp = brut.get("day_range_pct")
        if amp is not None and amp >= 0 and amp >= PLAN_AMP_MAX:
            continue
        jour, ex = (b.get("ouvert") or "")[:10], _expo(b.get("symbole"), b.get("sens"))
        if any(j == jour and any(c in e and e[c] == v for c, v in ex.items()) for j, e in vus):
            continue
        gardes.append(b)
        vus.append((jour, ex))
    return gardes


MICRO_SQL = "COALESCE(brut,'') LIKE '%\"micro\": true%'"   # case « Micro trade » (rangée dans brut)


@app.get("/api/backtests")
def backtests(propres: str = "tous", annees: str = "", symbole: str = "", source: str = "tout", plan: int = 0, sens: str = "tous",
              frais: int = 0, micro: str = "tous"):
    """Backtests + chiffres clés.
    source = v1 | v2 | tout (« plan » = ancien nom de tout + plan=1) ; plan = 1 : seulement les trades conformes au
    plan, calculé DANS la source choisie (Tim 06/12) ; sens = tous | long | short (filtré APRÈS le plan, pour que la
    règle « un seul de deux setups corrélés » voie aussi l'autre sens) ; propres = tous | propres (chart propre) | setup (setup seul) ;
    annees = « 2025,2026 » (vide = toutes) ; symbole = une paire (page d'un actif), vide = tous ;
    micro = tous | sans | seuls (case « Micro trade » de la fiche, Baptiste 22/12)."""
    pv1 = profil_actif()["profil_v1"]
    if source == "plan":
        source, plan = "tout", 1
    srcs = _sources_bt(source)
    db = stockage.connexion()
    try:
        cond, par = [f"source IN ({','.join('?' * len(srcs))})"], list(srcs)   # backtests du profil choisi seulement
        cond.append("TRIM(COALESCE(symbole,''))<>''")     # backtest vide de la V1 (sans actif) : carte « ? 0 R » retirée (Tim 05/12)
        if propres == "propres":
            cond.append("COALESCE(propre,1)=1")
        elif propres == "setup":
            cond.append("propre=0")
        if symbole:
            cond.append("symbole=?"); par.append(symbole.upper())
        if micro == "sans":
            cond.append(f"NOT ({MICRO_SQL})")
        elif micro == "seuls":
            cond.append(MICRO_SQL)
        lignes = [dict(r) for r in db.execute(
            "SELECT id, source, symbole, sens, ouvert, ferme, entree, stop, tp, sortie, r, propre, mm, note, "
            + MICRO_SQL + " AS micro, json_extract(CASE WHEN json_valid(brut) THEN brut END, '$.day_range_pct') AS amplitude"
            + (", brut" if plan else "") + " FROM backtests"
            + (" WHERE " + " AND ".join(cond) if cond else "") + " ORDER BY ouvert", par)]
        if plan:
            lignes = _filtre_plan(lignes)
            for b in lignes:
                b.pop("brut", None)
        if sens in ("long", "short"):
            lignes = [b for b in lignes if (b.get("sens") or "") == sens]
        meta = (db.execute("SELECT valeur FROM meta WHERE cle=?", (f"import_v1:{pv1}",)).fetchone()
                or (db.execute("SELECT valeur FROM meta WHERE cle='import_v1'").fetchone() if pv1 == profils()[0]["profil_v1"] else None))
    finally:
        db.close()
    info_frais = _appliquer_frais(lignes) if frais else None
    toutes = sorted({(b["ouvert"] or "")[:4] for b in lignes if b["ouvert"]})
    choix = {a for a in annees.split(",") if a}
    if choix:
        lignes = [b for b in lignes if (b["ouvert"] or "")[:4] in choix]
    invalides = _bt_invalides()
    for b in lignes:
        if b["id"] in invalides:
            b["invalide"], b["autres_pris"] = True, invalides[b["id"]]
    st = calculs.stats_backtests(lignes)
    for b in lignes:
        b.pop("mm", None)
    desk = _bt_notes()
    for b in lignes:
        b.update(desk.get(b["id"]) or {})
        b["v"] = _v(b.pop("source"))                     # v1 | v2 | reel (pastille dans les listes)
    return {**st, "toutes_annees": toutes, "import": json.loads(meta[0]) if meta else None,
            "liste": list(reversed(lignes)), "frais": info_frais}


# ---------------------------------------------------------------- frais des backtests (Tim 06/12)
# R avec frais = R tel quel − (spread FTMO médian de la paire + commission) ÷ SL en pips, sur TOUS les trades.
# Spread = médiane des spreads des bougies M1 MT5 des 14 derniers jours, 8 h → 21 h de Paris, une valeur par paire
# (meta « spreads_ftmo », remesurée tous les 7 jours). Commission : forex seulement (0,7 pip, comme la V1).
SPREAD_JOURS, SPREAD_VIE_J = 14, 7
_SPREAD_FIL = {"en_cours": False}


def _pip_base(base):
    b = (base or "").upper()
    if len(b) == 6 and b[:3] in annonces.MAJEURES and b[3:] in annonces.MAJEURES:
        return 0.01 if b.endswith("JPY") else 0.0001
    return 0.1 if b.startswith("XAU") else 0.01 if b.startswith("XAG") else 1.0


def _est_forex(base):
    b = (base or "").upper()
    return len(b) == 6 and b[:3] in annonces.MAJEURES and b[3:] in annonces.MAJEURES


def _spreads_lus():
    db = stockage.connexion()
    try:
        r = db.execute("SELECT valeur FROM meta WHERE cle='spreads_ftmo'").fetchone()
    finally:
        db.close()
    try:
        return json.loads(r[0]) if r else {}
    except ValueError:
        return {}


def _mesurer_spreads(bases):
    """Mesure le spread FTMO médian (en pips) des paires données, via MT5 (agent en ligne). Tourne dans un fil."""
    import statistics
    tous = _spreads_lus()
    for base in bases:
        try:
            def lire(base=base):
                nom = ordres.trouver_symbole(base)
                if not nom:
                    return None
                i = ordres.infos(nom)
                fin = time.time()
                sp = mt5_source.spreads_periode(nom, fin - SPREAD_JOURS * 86400, fin)
                vals = [s for t, s in sp if 8 <= marche.paris(t).hour < 21]
                return round(statistics.median(vals) * i["point"] / i["pip"], 2) if vals else None
            v = _mt5(lire)
        except Exception as e:
            print(f"[spreads] {base} : {e}")
            continue
        if v is not None:
            tous[base] = {"pips": v, "le": datetime.now().isoformat(timespec="minutes")}
            db = stockage.connexion()
            try:
                with db:
                    db.execute("INSERT OR REPLACE INTO meta(cle, valeur) VALUES ('spreads_ftmo', ?)", (json.dumps(tous),))
            finally:
                db.close()


def _appliquer_frais(lignes):
    """Retire les frais (en R) de chaque trade et de chaque mode du MM. Lance la mesure des spreads manquants /
    trop vieux en fond (agent MT5). Renvoie {mesurees, manquants, en_cours, commission}."""
    sp = _spreads_lus()
    limite = (datetime.now() - timedelta(days=SPREAD_VIE_J)).isoformat()
    bases = sorted({annonces.symbole_base(b.get("symbole") or "") for b in lignes if b.get("symbole")})
    a_mesurer = [x for x in bases if x not in sp or (sp[x].get("le") or "") < limite]
    if a_mesurer and not _SPREAD_FIL["en_cours"] and mt5_source.disponible():
        import threading
        ctx = contextvars.copy_context()

        def fil():
            _SPREAD_FIL["en_cours"] = True
            try:
                ctx.run(_mesurer_spreads, a_mesurer)
            finally:
                _SPREAD_FIL["en_cours"] = False
        threading.Thread(target=fil, daemon=True).start()
    manquants = set()
    for b in lignes:
        base = annonces.symbole_base(b.get("symbole") or "")
        s = (sp.get(base) or {}).get("pips")
        if s is None:
            manquants.add(base)
        try:
            sl = abs(float(b["entree"]) - float(b["stop"])) / _pip_base(base)
        except (TypeError, ValueError, KeyError):
            continue
        if not sl:
            continue
        cout = round(((s or 0) + (idees.COMMISSION_PIPS if _est_forex(base) else 0)) / sl, 3)
        if b.get("r") is not None:
            b["r"] = round(b["r"] - cout, 3)
        try:
            mm = json.loads(b.get("mm") or "{}")
        except ValueError:
            mm = None
        if isinstance(mm, dict):
            for v in mm.values():
                if isinstance(v, dict) and isinstance(v.get("r"), (int, float)):
                    v["r"] = round(v["r"] - cout, 3)
            b["mm"] = json.dumps(mm)
    return {"mesurees": len([x for x in bases if x in sp]), "paires": len(bases), "manquants": sorted(manquants),
            "en_cours": _SPREAD_FIL["en_cours"], "commission": idees.COMMISSION_PIPS}


def _autres_pris(pe):
    """Niveaux déclenchés alors que ton OB a été annulé (ex. le 0,5) : nom + R sans coupe."""
    return [{"nom": z.get("nom"), "cle": z["cle"], "r": z.get("brut") if "brut" in z else z.get("pe")} for z in pe or []
            if z.get("etat") == "oui" and z["cle"] != "mon_ob"]


def _bt_invalides():
    """Backtests V2 annulés (TP touché avant l'OB) : {numéro: autres niveaux déclenchés}."""
    db = stockage.connexion()
    try:
        return {r[0]: _autres_pris(json.loads(r[1]).get("pe")) for r in db.execute("SELECT id, brut FROM backtests WHERE source LIKE 'v2:%' AND r IS NULL "
                                         "AND brut LIKE '%\"invalide\": {%'")}
    finally:
        db.close()


def _backtest(bid):
    """Un backtest du profil actif (jamais celui de l'autre profil)."""
    db = stockage.connexion()
    try:
        r = db.execute("SELECT * FROM backtests WHERE id=?", (bid,)).fetchone()
    finally:
        db.close()
    if not r or r["source"] not in _sources_bt() + _sources_bt("reels"):
        raise HTTPException(404, "Backtest introuvable")
    return dict(r)


@app.get("/api/backtests/{bid:int}")
def backtest_fiche(bid: int):
    """Fiche d'un backtest : niveaux, résultat, money management, raisons, note, et la LISTE des captures
    (sans les images : elles ne partent que sur « Charger les captures »)."""
    b = _backtest(bid)
    try:
        brut = json.loads(b.get("brut") or "{}")
    except ValueError:
        brut = {}
    try:
        mm = json.loads(b.get("mm") or "{}")
    except ValueError:
        mm = {}
    try:
        raisons = json.loads(b.get("raisons") or "[]")
    except ValueError:
        raisons = [b["raisons"]] if b.get("raisons") else []
    modes = [{"cle": k, "nom": calculs.MM_LABEL.get(k, k), "r": v.get("r"), "dur": v.get("dur"),
              "why": v.get("why"), "why_at": v.get("why_at")}
             for k, v in (mm.items() if isinstance(mm, dict) else ()) if isinstance(v, dict)]
    ordre = list(calculs.MM_LABEL)
    modes.sort(key=lambda m: ordre.index(m["cle"]) if m["cle"] in ordre else 99)
    rr_tp = (round(abs(b["tp"] - b["entree"]) / abs(b["entree"] - b["stop"]), 2)
             if (b.get("tp") and b.get("entree") and b.get("stop") and b["entree"] != b["stop"]) else None)
    extra = {k: brut.get(k) for k in ("session", "confidence", "emotion", "risk_pct", "timeframe", "setup")
             if brut.get(k) not in (None, "")}
    v2 = {k: brut.get(k) for k in ("niveaux", "fibo", "ob", "ut", "symbole_mt5", "session", "phases", "tendance", "notes", "labo", "invalide", "limite", "micro")} if (b["source"] or "").startswith("v2:") else {}
    if v2.get("invalide"):
        v2["invalide"] = {**v2["invalide"], "autres": _autres_pris(brut.get("pe"))}
    if v2.get("labo"):
        lab = v2["labo"]
        v2.update(note_desk=lab.get("note"), note_detail=note_ad.explication(lab.get("note_info")), note_err=lab.get("note_err"))
    return {**v2, "id": b["id"], "v": _v(b["source"]), "symbole": b["symbole"], "sens": b["sens"], "mm": mm,
            "ouvert": b["ouvert"], "ferme": b["ferme"], "entree": b["entree"], "stop": b["stop"], "tp": b["tp"],
            "sortie": b["sortie"], "r": b["r"], "rr_tp": rr_tp, "propre": b["propre"],
            "raisons": raisons if isinstance(raisons, list) else [str(raisons)], "note": b.get("note") or "",
            "modes": modes, "extra": extra, "captures": captures.liste(b, RACINE)}


@app.get("/api/backtests/{bid:int}/capture/{cle}")
def backtest_capture(bid: int, cle: str, v: str = ""):
    """UNE image, en vrai fichier image. L'adresse contient l'empreinte (v) : le navigateur la garde en cache
    pour toujours et ne la retélécharge pas."""
    b = _backtest(bid)
    try:
        octets, typ = captures.image(b, cle, RACINE)
    except FileNotFoundError as e:
        raise HTTPException(404, str(e))
    except ValueError as e:
        raise HTTPException(415, str(e))
    from fastapi.responses import Response
    return Response(octets, media_type=typ, headers={"Cache-Control": "private, max-age=31536000, immutable"})


# ---------------------------------------------------------------- Prise de trade BACKTEST (V2) : fiche_bt.py
class BtForm(BaseModel):
    symbole: str                    # symbole MT5 (EURUSD.r…) ; la base garde le nom nu (EURUSD) pour les stats
    entree: float
    stop: float
    tp: float | None = None
    ouvert: str                     # heure de PARIS « 2026-11-20T09:30 »
    niveaux: list = []              # zones de l'extension (OB, 0,618, 0,5…)
    fibo: dict | None = None
    ob: dict | None = None
    ut: str = ""
    session: str = ""
    mm: dict | None = None          # money management (onglet MM)
    propre: int | None = None       # « Je l'aurais pris ? » 1 = chart propre, 0 = juste le setup
    micro: bool = False             # micro trade : mouvement trop petit pour le prendre d'habitude (Baptiste 22/12)
    raisons: list = []              # raisons « setup seul »
    phases: dict | None = None      # impulsion / correction / réaction (fiche_bt.phases)
    reactions: dict | None = None   # réaction aux niveaux (fiche_bt.reactions_bt), source « Backtests V2 » du Labo
    pe: list | None = None          # PE de chaque niveau (fiche_bt.pe_niveaux) : déclenché ou pas, R — pour le Labo
    tendance: dict | None = None    # dessins TradingView (Tim 06/12) : {noire, rouge, chochs:[{t1,p1,t2,p2}], entree} en s UTC
    amplitude: float | None = None  # amplitude du jour à l'entrée en % (règle du Plan < 0,7 %), -1 = pas de bougie ce jour-là
    notes: dict | None = None       # notes à la main A→D (Tim 08/12) : {tendance, setup, confiance}
    labo: dict | None = None        # mesures du Labo V2 (labo_v2.mesures + note A→D calculée)
    invalide: dict | None = None    # TP touché avant l'OB (fiche_bt.tp_avant) : pas de trade, aucun résultat (Tim 10/12)
    limite: float | None = None     # « OB non pris » (Tim 10/12) : prix jusqu'où il aurait pris ; niveaux au-delà = hors data
    regle_tp: int | None = None     # version des règles de Tim déjà appliquées (REGLE_TP)


def _bt_dict(f):
    sens = "long" if f.stop < f.entree else "short"
    return {"symbole": f.symbole, "sens": sens, "entree": f.entree, "stop": f.stop, "tp": f.tp, "ouvert": f.ouvert[:16]}


def _verif_bt(f):
    if f.entree == f.stop:
        raise HTTPException(400, "L'entrée et le stop doivent être différents")
    try:
        datetime.fromisoformat(f.ouvert)
    except ValueError:
        raise HTTPException(400, "Date / heure d'entrée invalide")
    sens = "long" if f.stop < f.entree else "short"
    if f.tp is not None and (f.tp - f.entree) * (1 if sens == "long" else -1) <= 0:
        raise HTTPException(400, "Le TP est du mauvais côté de l'entrée")


def _r_du_mm(mm):
    for k in ("TP_ON", "PERR_ON", "PERR"):
        v = (mm or {}).get(k) or {}
        if isinstance(v.get("r"), (int, float)):
            return v["r"]
    return None


def _ecrire_bt(f, bid=None):
    _verif_bt(f)
    p = profil_actif()
    b = _bt_dict(f)
    brut = {"niveaux": f.niveaux or [], "fibo": f.fibo, "ob": f.ob, "ut": f.ut, "session": f.session, "phases": f.phases,
            "reactions": f.reactions, "pe": f.pe, "symbole_mt5": f.symbole, "pris_dans": "v2", "day_range_pct": f.amplitude,
            "tendance": f.tendance, "notes": f.notes, "labo": f.labo, "invalide": f.invalide, "regle_tp": f.regle_tp, "limite": f.limite,
            "pe_v": PE_VERSION if f.pe is not None else None, "micro": bool(f.micro)}
    for cle in ("tendance", "notes", "labo"):            # fiche recollée / modifiée sans ces infos : on garde les anciennes
        if brut[cle] is not None or bid is None:
            continue
        db0 = stockage.connexion()
        try:
            r0 = db0.execute("SELECT brut FROM backtests WHERE id=?", (bid,)).fetchone()
        finally:
            db0.close()
        try:
            brut[cle] = (json.loads(r0["brut"] or "{}") or {}).get(cle) if r0 else None
        except ValueError:
            pass
    if f.amplitude is None and bid is not None:          # MT5 absent à la modif : on garde l'amplitude déjà mesurée
        db0 = stockage.connexion()
        try:
            r0 = db0.execute("SELECT ouvert, brut FROM backtests WHERE id=?", (bid,)).fetchone()
        finally:
            db0.close()
        try:
            if r0 and (r0["ouvert"] or "")[:10] == b["ouvert"][:10]:
                brut["day_range_pct"] = (json.loads(r0["brut"] or "{}") or {}).get("day_range_pct")
        except ValueError:
            pass
    mm = f.mm or {}
    raisons = [str(x)[:80] for x in (f.raisons or []) if str(x).strip()] if f.propre == 0 else []
    vals = (annonces.symbole_base(f.symbole), b["sens"], b["ouvert"], f.entree, f.stop, f.tp, _r_du_mm(mm),
            json.dumps(mm, ensure_ascii=False), f.propre, json.dumps(brut, ensure_ascii=False),
            json.dumps(raisons, ensure_ascii=False))
    db = stockage.connexion()
    try:
        with db:
            if bid is None:
                n = db.execute("SELECT COALESCE(MAX(source_id),0)+1 FROM backtests WHERE source=?", (f"v2:{p['id']}",)).fetchone()[0]
                cur = db.execute("INSERT INTO backtests(source, source_id, symbole, sens, ouvert, entree, stop, tp, r, mm, propre, brut, "
                                 "raisons, importe_le) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                                 (f"v2:{p['id']}", n) + vals + (datetime.now().isoformat(timespec="seconds"),))
                bid = cur.lastrowid
            else:
                db.execute("UPDATE backtests SET symbole=?, sens=?, ouvert=?, entree=?, stop=?, tp=?, r=?, mm=?, propre=?, brut=?, "
                           "raisons=? WHERE id=? AND source=?", vals + (bid, f"v2:{p['id']}"))
    finally:
        db.close()
    return bid


def _bt_v2(bid):
    b = _backtest(bid)
    if not (b["source"] or "").startswith("v2:"):
        raise HTTPException(403, "Les backtests de la V1 sont en lecture seule")
    return b


def _completer_bt(f, compte=None):
    """Avant d'enregistrer : le DESK calcule lui-même les phases (par OB) et le MM s'il manque — les données sont
    toujours là, même si la page n'a pas fait le calcul. Si MT5 / les bougies manquent : enregistré quand même,
    le rattrapage de fond (_rattrapage_bt) recalculera plus tard."""
    try:
        d = _calcul_bt(BtCalcul(**f.model_dump()), compte)
    except Exception:
        return False
    f.phases = d.get("phases")
    f.reactions = d.get("reactions")
    f.pe = d.get("pe")
    f.amplitude = d.get("amplitude_jour")
    ancien = f.labo or {}
    f.labo = d.get("labo") or ancien or None
    if f.labo is not None:
        if ancien.get("note"):                            # la note A→D est calculée en fond (_rattrapage_bt) : save rapide
            f.labo["note"], f.labo["note_info"] = ancien["note"], ancien.get("note_info")
    f.niveaux = d.get("niveaux") or f.niveaux
    if d.get("entree_rollover"):                          # heure d'entrée décalée au 1er contact avec l'entrée (Tim 14/12 et 22/12)
        f.ouvert, f.mm = d["ouvert"], d.get("management") or f.mm
    f.regle_tp, f.invalide = (REGLE_TP if _regle_tp() else None), d.get("invalide")
    if f.invalide:                                        # ordre annulé : pas de trade, donc aucun R dans les stats
        if _r_du_mm(f.mm) is not None:
            f.invalide["mm_avant"] = f.mm                 # l'ancien résultat reste gardé, hors stats
        f.mm = {}
    elif not f.mm or _r_du_mm(f.mm) is None:
        f.mm = d.get("management") or f.mm
    return True


PE_VERSION = 4     # 2 = la bougie du 1 du Fibo n'annule plus les ordres PE ; 3 = TP avant l'OB = ordre annulé pour tous ; 4 = TP compté seulement après le 0,5, pour tous (Baptiste 21/12) : anciens backtests recalculés
REGLE_TP = 3      # 1 = TP avant l'OB ; 2 = entrée de l'outil Position + résultat sans coupe (Tim 10/12) ; 3 = pas d'entrée pendant le rollover (Tim 14/12)


def _entree_tim(f):
    """Avant le 10/12, le desk remplaçait l'entrée de l'outil Position par le 0,618 (règle de Baptiste). On remet le bord du
    rectangle tracé par Tim, et l'heure de la 1re bougie qui touche cette entrée."""
    n618, ob = (f.fibo or {}).get("n618"), f.ob or {}
    bord = ob.get("haut") if f.stop < f.entree else ob.get("bas")
    if n618 is None or bord is None or abs(f.entree - n618) > 1e-9 or (bord > f.stop) != (f.entree > f.stop):
        return
    f.entree, f.mm = bord, None
    d = _calcul_bt(BtCalcul(**f.model_dump()))
    x = next((o for o in (d.get("phases") or {}).get("par_ob") or [] if o["cle"] == "mon_ob"), None)
    if x and not x["correction"].get("en_cours"):
        f.ouvert = x["correction"]["fin"][:16]


def _ut_minutes(ut):
    """UT du graphique TradingView en minutes : « 15 », « M15 », « 60 », « H1 », « 240 »… (15 si illisible)."""
    u = str(ut or "").strip().upper()
    try:
        return max(1, int(u[1:]) * {"M": 1, "H": 60, "D": 1440}[u[0]]) if u[:1] in "MHD" and u[1:].isdigit() \
            else max(1, int(float(u))) if u else 15
    except (ValueError, KeyError):
        return 15


def _tp_annule():
    """« 0,5 touché puis TP avant l'OB = ordre OB annulé, hors stats » : Tim (10/12) puis Baptiste (21/12). Seule cette
    partie s'applique à Baptiste ; le reste des règles de Tim (_regle_tp) ne change pas ses backtests."""
    return True


def _regle_tp():
    """Règle « TP touché avant l'OB = pas de trade » : demandée par Tim (10/12), les backtests de Baptiste ne changent pas."""
    return profil_actif()["id"] == "tim"


def _note_bt(symbole, achat, ouvert, compte=None):
    """Note A→D au moment de l'entrée d'un backtest (même calcul que l'Idée de trade, bougies MT5 de cette date)."""
    base = annonces.symbole_base(symbole)
    try:
        e_utc = fiche_bt.utc_de_paris(datetime.fromisoformat(ouvert[:16]))
    except ValueError:
        return {"note": None, "note_err": "date invalide"}
    raison = []
    r = _mt5_doux(lambda: note_ad.calculer(base, achat, e_utc, list(idees.SELL_MIN_SL),
                                           lambda p2, tf, a, b_: mt5_source.bougies_periode(ordres.trouver_symbole(p2), tf, a, b_)),
                  compte, raison)
    note, info = r if r else (None, {"err": raison[0] if raison else "MT5 ne répond pas"})
    return {"note": note, "note_info": info if note else None, "note_err": None if note else info.get("err")}


def _note_manque(lab):
    """Note A→D à calculer ? Agent débranché = pas un vrai essai, on réessaie ; sinon 3 essais au plus (Tim 10/12)."""
    err = (lab or {}).get("note_err") or ""
    return bool(lab) and not lab.get("note") and "hors des 28" not in err and (
        (lab.get("note_essai") or 0) < 3 if not _sans_agent(err) else True)


def _sans_agent(err):
    return any(t in (err or "") for t in ("pas branché", "éteint", "ne répond pas"))


def _noter_bt(bid):
    """Calcule et garde la note A→D d'un backtest V2. False = l'agent MT5 n'a pas répondu (à retenter)."""
    def lire():
        db = stockage.connexion()
        try:
            r = db.execute("SELECT * FROM backtests WHERE id=?", (bid,)).fetchone()
            return dict(r) if r else None
        finally:
            db.close()
    r = lire()
    if not r or not _note_manque(json.loads(r["brut"] or "{}").get("labo")):
        return True
    jeton = _PROFIL.set(r["source"][3:])
    try:
        n = _note_bt(r["symbole"], r["stop"] < r["entree"], r["ouvert"])
    finally:
        _PROFIL.reset(jeton)
    r2 = lire()                                            # relu : la fiche a pu être modifiée pendant le calcul
    if not r2 or any(r2[k] != r[k] for k in ("symbole", "ouvert", "entree", "stop")):
        return True
    brut = json.loads(r2["brut"] or "{}")
    coupe = _sans_agent(n["note_err"])
    brut["labo"] = {**(brut.get("labo") or {}), **n}
    brut["labo"]["note_essai"] = (brut["labo"].get("note_essai") or 0) + (0 if coupe else 1)
    db = stockage.connexion()
    try:
        with db:
            db.execute("UPDATE backtests SET brut=? WHERE id=?", (json.dumps(brut, ensure_ascii=False), bid))
    finally:
        db.close()
    return not coupe


def _noter_en_fond(bid):
    """Juste après l'enregistrement, sans faire attendre la page."""
    def f():
        try:
            _noter_bt(bid)
        except Exception as e:
            print(f"[note backtest] #{bid} : {e}")
    threading.Thread(target=f, daemon=True, name="note-backtest").start()


def _bt_notes():
    """Note A→D calculée de chaque backtest V2 : {numéro: {note, note_detail}}."""
    db = stockage.connexion()
    try:
        out = {}
        for i, b in db.execute("SELECT id, brut FROM backtests WHERE source LIKE 'v2:%'"):
            lab = (json.loads(b or "{}") or {}).get("labo") or {}
            out[i] = {"note_desk": lab.get("note"), "note_detail": note_ad.explication(lab.get("note_info")) or lab.get("note_err") or ""}
        return out
    finally:
        db.close()


@app.post("/api/bt")
def bt_creer(f: BtForm, compte: str = None):
    calcule = _completer_bt(f, compte)
    bid = _ecrire_bt(f)
    _noter_en_fond(bid)
    return {"ok": True, "id": bid, "calcule": calcule}


@app.put("/api/bt/{bid:int}")
def bt_modifier(bid: int, f: BtForm, compte: str = None):
    _bt_v2(bid)
    calcule = _completer_bt(f, compte)
    _ecrire_bt(f, bid)
    _noter_en_fond(bid)
    return {"ok": True, "id": bid, "calcule": calcule}


def _rattrapage_bt():
    """Fil de fond : tout backtest V2 avec un Fibo mais sans phases (ou phases d'une ancienne version), ou sans
    résultat, est recalculé automatiquement (au démarrage puis toutes les 20 min). Rien n'est touché côté V1."""
    import threading

    def tour():
        db = stockage.connexion()
        try:
            rows = [dict(r) for r in db.execute("SELECT * FROM backtests WHERE source LIKE 'v2:%'")]
        finally:
            db.close()
        coupe = False
        for r in rows:
            try:
                brut = json.loads(r.get("brut") or "{}")
            except ValueError:
                continue
            ph = brut.get("phases") or {}
            rx = brut.get("reactions") or {}
            if not brut.get("fibo") or (ph.get("version") == 7 and (r.get("r") is not None or brut.get("invalide"))
                                        and ((brut.get("regle_tp") or 0) >= REGLE_TP or r["source"] != "v2:tim")
                                        and rx.get("version") == fiche_bt.VERSION_REACTIONS and rx.get("fini")
                                        and brut.get("pe") is not None and brut.get("pe_v") == PE_VERSION
                                        and brut.get("day_range_pct") is not None
                                        and (brut.get("labo") or {}).get("version") == labo_v2.VERSION):
                lab = brut.get("labo") or {}
                if brut.get("fibo") and _note_manque(lab) and mt5_source.disponible() and not coupe:
                    coupe = not _noter_bt(r["id"])           # agent débranché : inutile d'insister sur les suivants
                continue
            jeton = _PROFIL.set(r["source"][3:])
            try:
                f = BtForm(symbole=brut.get("symbole_mt5") or r["symbole"], entree=r["entree"], stop=r["stop"], tp=r["tp"],
                           limite=brut.get("limite"), micro=bool(brut.get("micro")), tendance=brut.get("tendance"), notes=brut.get("notes"), labo=brut.get("labo"),
                           ouvert=r["ouvert"], niveaux=brut.get("niveaux") or [], fibo=brut.get("fibo"), ob=brut.get("ob"),
                           ut=brut.get("ut") or "", session=brut.get("session") or "", propre=r["propre"],
                           raisons=json.loads(r["raisons"] or "[]") if (r.get("raisons") or "").startswith("[") else [],
                           mm=json.loads(r["mm"] or "{}") if r.get("mm") else None)
                if r["source"] == "v2:tim" and (brut.get("regle_tp") or 0) < 2:
                    _entree_tim(f)
                if _completer_bt(f):
                    _ecrire_bt(f, r["id"])
            except Exception as e:
                print(f"[rattrapage backtests] #{r['id']} : {e}")
            finally:
                _PROFIL.reset(jeton)
        return coupe

    def boucle():
        time.sleep(60)
        while True:
            coupe = False
            try:
                coupe = tour()
            except Exception as e:
                print(f"[rattrapage backtests] {e}")
            time.sleep(3 * 60 if coupe else 20 * 60)

    threading.Thread(target=boucle, daemon=True, name="rattrapage-backtests").start()


@app.delete("/api/bt/{bid:int}")
def bt_supprimer(bid: int):
    _bt_v2(bid)
    db = stockage.connexion()
    try:
        caps = [r["empreinte"] for r in db.execute("SELECT empreinte FROM captures WHERE backtest_id=?", (bid,))]
        with db:
            db.execute("DELETE FROM captures WHERE backtest_id=?", (bid,))
            db.execute("DELETE FROM backtests WHERE id=?", (bid,))
    finally:
        db.close()
    return {"ok": True, "captures": len(caps)}


class Capture(BaseModel):
    data: str                       # image en data URL (extension TradingView, Ctrl+V, fichier)
    cle: str = ""                   # vide = capture suivante (shot_N)


@app.post("/api/bt/{bid:int}/captures")
def bt_capture_ajout(bid: int, c: Capture):
    _bt_v2(bid)
    import hashlib
    try:
        octets, typ = captures._data_url(c.data)
    except Exception:
        raise HTTPException(415, "Ce n'est pas une image")
    if typ not in captures.EXT:
        raise HTTPException(415, f"Type d'image non géré : {typ}")
    h = hashlib.sha256(octets).hexdigest()[:40]
    dossier = stockage.DOSSIER / "captures"
    dossier.mkdir(parents=True, exist_ok=True)
    f = dossier / f"{h}.{captures.EXT[typ]}"
    if not f.exists():
        f.write_bytes(octets)
    db = stockage.connexion()
    try:
        if db.execute("SELECT 1 FROM captures WHERE backtest_id=? AND empreinte=?", (bid, h)).fetchone():
            return {"ok": True, "doublon": True}
        cle = c.cle
        if not cle:
            nums = [int(r["cle"][5:]) for r in db.execute("SELECT cle FROM captures WHERE backtest_id=? AND cle LIKE 'shot_%'", (bid,))
                    if r["cle"][5:].isdigit()]
            cle = f"shot_{max(nums, default=0) + 1}"
        with db:
            db.execute("INSERT OR REPLACE INTO captures(backtest_id, cle, empreinte, type) VALUES (?,?,?,?)", (bid, cle, h, typ))
    finally:
        db.close()
    return {"ok": True, "cle": cle, "v": h}


@app.delete("/api/bt/{bid:int}/captures/{cle}")
def bt_capture_retrait(bid: int, cle: str):
    _bt_v2(bid)
    db = stockage.connexion()
    try:
        with db:
            db.execute("DELETE FROM captures WHERE backtest_id=? AND cle=?", (bid, cle))
    finally:
        db.close()
    return {"ok": True}


_BOUGIES = {}            # cache : (symbole, début, fin) -> (heure, bougies) — 10 min, évite de relire MT5 à chaque onglet


def _bougies_bt(symbole, debut, fin, compte=None, entree=None):
    """Bougies pour le MM / PE : M1 de MT5 ; si le broker n'a plus le M1 à cette date (historique court),
    M5 puis M15 (moins précis, signalé dans la fiche). Renvoie (bougies, unité)."""
    cle = (symbole, debut.isoformat(), fin.isoformat())
    hit = _BOUGIES.get(cle)
    if hit and time.time() - hit[0] < 600:
        return hit[1]
    e_ts = calendar.timegm((entree or debut).timetuple())
    bg, ut = [], "M1"
    pc = fiche_bt.bougies_pc(config(), symbole, debut, fin)          # 1) bougies M1 du PC (HistData), complètes
    if len(pc) >= 5 and pc[0]["t"] <= e_ts + 900 and pc[-1]["t"] >= min(calendar.timegm(fin.timetuple()), time.time() + 3600) - 3 * 86400:
        bg = (pc, "M1 du PC")
        if len(_BOUGIES) > 20:
            _BOUGIES.clear()
        _BOUGIES[cle] = (time.time(), bg)
        return bg
    for ut in ("M1", "M5", "M15"):                                     # 2) sinon MT5 : M1, puis M5, puis M15
        lire = lambda s_, tf_, a_, b_, ut=ut: mt5_source.bougies_periode(s_, ut, a_, b_)
        bg = _mt5(fiche_bt.bougies_m1, compte, lire, symbole, debut, fin)
        if len(bg) >= 5 and bg[0]["t"] <= e_ts + 900:      # l'historique couvre bien l'entrée
            break
    bg = (bg, ut)
    if len(_BOUGIES) > 20:
        _BOUGIES.clear()
    _BOUGIES[cle] = (time.time(), bg)
    return bg


class BtCalcul(BtForm):
    tf: int = 5


@app.post("/api/bt/calcul")
def bt_calcul(f: BtCalcul, compte: str = None):
    """MM (8 modes + TP), PE de chaque niveau, 3 phases par OB, prix à 22 h et bougies du graphique — sans rien
    enregistrer. Marche aussi avant d'enregistrer le backtest."""
    return _calcul_bt(f, compte)


def _calcul_bt(f, compte=None):
    _verif_bt(f)
    _marche()
    fiche_bt.regler_cloture(config())
    pv1 = profil_actif()["profil_v1"]
    b = _bt_dict(f)
    o = datetime.fromisoformat(b["ouvert"])
    depuis = depuis_pe = o
    if f.fibo and f.fibo.get("fin") and f.fibo.get("debut"):
        try:                                        # depuis le 1 du Fibo : l'impulsion fait partie des 3 phases
            depuis_pe = min(o, marche.paris(float(f.fibo["fin"])))
            depuis = min(depuis_pe, marche.paris(float(min(f.fibo["debut"], f.fibo["fin"]))))
        except (TypeError, ValueError):
            pass
    minuit = o.replace(hour=0, minute=0, second=0, microsecond=0)
    depuis = min(depuis, minuit)                    # amplitude du jour : bougies depuis minuit (Paris) du jour d'entrée
    bougies, ut_mm = _bougies_bt(f.symbole, depuis - timedelta(minutes=2), o + timedelta(days=8), compte, o)
    if len(bougies) < 5 or bougies[0]["t"] > calendar.timegm(o.timetuple()) + 900:
        raise HTTPException(404, f"MT5 n'a pas les bougies de {f.symbole} à cette date ({o:%d/%m/%Y}), ni en M1, ni en M5, ni en M15 : "
                                 "ouvre ce graphique dans MT5 et fais défiler jusqu'à cette date pour qu'il télécharge l'historique, puis réessaie")
    e_ts = calendar.timegm(o.timetuple())
    decale = None
    # ordre limite : le trade commence quand le prix touche l'entrée, pas au début du rectangle de l'outil Position (Tim 22/12 :
    # EURUSD 30/05/23 compté +0,92 R sur une baisse d'AVANT l'entrée). Rollover (Tim 14/12) : 1re touche après, pour tous.
    # Setup annulé (TP avant l'OB) : pas de trade, l'heure d'origine reste.
    if fiche_bt.en_rollover(e_ts) or (_regle_tp() and not fiche_bt.tp_avant(f.fibo, bougies, f.entree, f.tp)):
        x = fiche_bt.premier_contact(bougies, e_ts, f.entree, f.stop < f.entree)
        if x and x["t"] > e_ts:
            decale = b["ouvert"]
            o = datetime.utcfromtimestamp(x["t"])
            b["ouvert"] = f.ouvert = o.isoformat(timespec="minutes")
            e_ts = x["t"]
    news_liste = fiche_bt.news_onglet(f.symbole, b["ouvert"], pv1)["list"]
    coupes = sorted(datetime.fromisoformat(n["dt"]) for n in news_liste if n["delta_min"] >= 0 and n.get("cut"))
    apres = [c for c in bougies if c["t"] >= e_ts - 120]
    # amplitude du jour à l'entrée (règle du Plan, même calcul que la V1 `_amp_backfill_once`) : (plus haut − plus bas)
    # de minuit à l'entrée / ouverture de minuit, en %. Pas 2 bougies ce jour-là avant l'entrée : -1 (= mesuré, gardé).
    jour = [c for c in bougies if calendar.timegm(minuit.timetuple()) <= c["t"] < e_ts and c.get("o")]
    amplitude = round((max(c["h"] for c in jour) - min(c["l"] for c in jour)) / jour[0]["o"] * 100, 3) if len(jour) >= 2 else -1.0
    res = fiche_bt.mm(b, apres, coupes)
    if res.get("error"):
        raise HTTPException(400, res["error"])
    mgmt = res["management"]
    fiche_bt.nommer_coupes(mgmt, news_liste)
    regle, apres_e = _regle_tp(), sorted((c for c in bougies if c["t"] >= e_ts), key=lambda c: c["t"])
    if regle:                                       # ton entrée (outil Position) = un niveau comme les autres (Tim 10/12)
        long = f.stop < f.entree
        f.niveaux = [{"cle": "mon_ob", "nom": "Mon OB (ton entrée)", "detail": "outil Position : de ton entrée à ton stop",
                      "haut": f.entree if long else f.stop, "bas": f.stop if long else f.entree}] \
            + [z for z in f.niveaux or [] if z.get("cle") != "mon_ob"]
        if o.time() >= fiche_bt.mm_compute._day_close():      # après la clôture : un résultat « jour » n'a pas de sens
            for k in ("1RR", "2RR", "3RR", "4RR", "PERR"):
                mgmt.pop(k, None)
    coupes_pe = coupes
    if regle and depuis_pe < o:                     # un niveau touché avant ton entrée : il faut aussi les news d'avant
        coupes_pe = sorted(set(coupes) | set(fiche_bt.news_coupe(f.symbole, depuis_pe.isoformat(timespec="minutes"), pv1)))
    tp_des = None                                   # la bougie du 1 du Fibo touche le TP mis sur le 1 : pas un TP atteint
    if f.fibo and f.fibo.get("fin"):
        try:
            tp_des = calendar.timegm(marche.paris(float(f.fibo["fin"])).timetuple()) + 60 * _ut_minutes(f.ut)
        except (TypeError, ValueError):
            pass
    pe = fiche_bt.pe_niveaux(b, bougies, coupes_pe, f.niveaux, calendar.timegm(depuis_pe.timetuple()),
                             (f.fibo or {}).get("n50"), regle, tp_des)
    ph = fiche_bt.phases({**(f.fibo or {}), "symbole": f.symbole}, bougies, f.niveaux, stop=f.stop, tp=f.tp if regle else None) if f.fibo else None
    invalide = fiche_bt.tp_avant(f.fibo, bougies, f.entree, f.tp) if (regle or _tp_annule()) else None
    if regle and f.limite is not None:               # « OB non pris » : les niveaux plus loin que ce prix sortent de la data
        hors = fiche_bt.hors_limite(pe, (ph or {}).get("par_ob"), f.limite, f.stop < f.entree)
        if "mon_ob" in hors and not invalide:
            invalide = {"limite": f.limite, "mm_avant": mgmt}
    if invalide:
        invalide["autres"] = _autres_pris(pe)
    if invalide:
        mgmt = {}
    rx = fiche_bt.reactions_bt({**(f.fibo or {}), "symbole": f.symbole}, bougies, f.niveaux, f.stop, f.ut, regle) if f.fibo else None
    if regle and f.limite is not None and rx and rx.get("resultats"):
        rx["resultats"] = {k: v for k, v in rx["resultats"].items() if k.split("@")[0] not in hors}
    try:
        labo = labo_v2.mesures(f.fibo, bougies, f.entree, f.stop, f.tp, e_ts, news_liste)
    except Exception as e:
        print(f"[labo v2] mesures : {e}")
        labo = None
    if regle and labo is not None and not invalide:
        labo.update({k: v for k, v in fiche_bt.sans_coupe(apres_e, e_ts, f.entree, f.stop, f.tp, coupes).items() if k not in ("mfe", "mae")})
    a_ts = lambda iso: calendar.timegm(datetime.fromisoformat(iso).timetuple()) if iso else None
    # graphique : les phases de l'OB choisi comme entrée (sinon l'OB classique)
    sel = None
    if ph:
        sel = next((x for x in ph["par_ob"] if abs(x["entree"] - f.entree) < 1e-9), None) or \
              {"correction": ph["correction"], "reaction": ph["reaction"]}
    g = fiche_bt.graphique(b, bougies, mgmt, f.tf, f.niveaux,
                           a_ts(ph["impulsion"]["debut"]) if ph else None,
                           a_ts(sel["reaction"]["fin"]) if (sel and sel.get("reaction")) else None)
    if ph:
        g["phases"] = [{"nom": k, "debut": a_ts(v["debut"]), "fin": a_ts(v["fin"])}
                       for k, v in (("impulsion", ph["impulsion"]), ("correction", sel["correction"]), ("reaction", sel["reaction"])) if v]
    return {"management": mgmt, "diag": res.get("diag"), "n_bougies": len(apres), "ut_bougies": ut_mm, "pe": pe, "amplitude_jour": amplitude,
            "ouvert": b["ouvert"], "entree_rollover": decale,
            "prix_22h": fiche_bt.prix_22h(b, apres), "phases": ph, "reactions": rx, "graphique": g, "labo": labo, "invalide": invalide,
            "niveaux": f.niveaux if regle else None}


class BtNiveaux(BaseModel):
    symbole: str
    fibo: dict | None = None
    ob: dict | None = None
    zones: list = []
    bougies: list = []              # bougies M15 de TradingView [[t, o, h, l, c]…] (extension 3.6, graphique en M15)


@app.post("/api/bt/niveaux")
def bt_niveaux(n: BtNiveaux, compte: str = None):
    """Tous les niveaux d'un setup collé depuis TradingView : zones communes de l'extension (rectangle de l'OB,
    0,618, 0,5) + OB calculés sur les bougies M15 de MT5 (OB 1 bougie, OB au-dessus / en dessous du 0,618)."""
    communes = [z for z in n.zones or [] if not z.get("ut")]
    if not n.fibo or not n.fibo.get("debut") or not n.fibo.get("fin"):
        return {"niveaux": communes, "m15": False}
    f = n.fibo
    # OB Fibo classique = du 1 au 0,618 du Fibo (règle de Baptiste 28/11), plus le rectangle tracé
    achat = f.get("sens") == "achat"
    if f.get("n618") is not None and f.get("bas") is not None:
        communes = [z for z in communes if z.get("cle") != "ob_fibo"]
        communes.insert(0, {"cle": "ob_fibo", "nom": "OB Fibo classique", "detail": "du 1 au 0,618 du Fibo",
                            "haut": f["n618"] if achat else f["haut"], "bas": f["bas"] if achat else f["n618"]})
    # bougies de TradingView (mêmes prix que ton graphique) si l'extension les envoie, sinon celles de MT5
    tv = [{"t": int(b[0]), "o": float(b[1]), "h": float(b[2]), "l": float(b[3]), "c": float(b[4])}
          for b in n.bougies or [] if isinstance(b, (list, tuple)) and len(b) >= 5]
    source = "TradingView"
    try:
        if len(tv) >= 5:
            b15 = tv
        else:
            source = "MT5"
            b15 = _mt5(mt5_source.bougies_periode, compte, n.symbole, "M15", f["debut"] - 24 * 3600, f["fin"] + 900)
        m15 = reactions.zones_bougies(f, n.ob, b15)
    except HTTPException:
        return {"niveaux": communes, "m15": False, "source": ""}
    for z in m15:
        z["detail"] = (z.get("detail") or "") + f" · bougies {source}"
    rang = lambda z: 0 if z.get("cle") == "ob_fibo" else 2 if (z.get("haut") is not None and z.get("haut") == z.get("bas")) else 1
    return {"niveaux": sorted(communes + m15, key=rang), "m15": True, "source": source}


RAISONS_DEFAUT = ["OB trop gros", "OB pas propre", "Mouvement pas impulsif", "Pas de BOS clair",      # = V1
                  "Liquidité pas prise", "Zone déjà touchée", "Contre la tendance de fond",
                  "Structure confuse / range", "Stop trop large", "TP trop proche"]


def _raisons_base():
    """TOUTES les raisons connues du profil (demande de Baptiste 29/11 : « toutes, même celles du début ») :
    liste de base de la V1 + règles auto de la V1 + liste perso de la V1 (copie, lecture seule) + toutes les
    raisons déjà cochées dans ses backtests (V1 et V2)."""
    p = profil_actif()
    out = list(RAISONS_DEFAUT) + ["RR < 1.2", "RR > 2.5", "RR > 2", "Setup trop gros"]
    copie = stockage.DOSSIER / f"v1_{p['profil_v1']}_copie.db"
    if copie.exists():
        import sqlite3
        try:
            c = sqlite3.connect(f"file:{copie.as_posix()}?mode=ro", uri=True)
            try:
                v = c.execute("SELECT value FROM app_meta WHERE key='skip_reasons'").fetchone()
                lst = json.loads(v[0]) if v else []
                out += [str(x) for x in lst if x] if isinstance(lst, list) else []
                for (sr,) in c.execute("SELECT skip_reasons FROM trades WHERE kind='backtest' AND COALESCE(skip_reasons,'')<>''"):
                    try:
                        out += [str(x) for x in json.loads(sr) if x]
                    except Exception:
                        pass
            finally:
                c.close()
        except Exception:
            pass
    db = stockage.connexion()
    try:
        srcs = _sources_bt()
        for (r,) in db.execute(f"SELECT raisons FROM backtests WHERE source IN ({','.join('?' * len(srcs))}) AND COALESCE(raisons,'')<>''", srcs):
            try:
                v = json.loads(r)
                out += [str(x) for x in (v if isinstance(v, list) else [v]) if x]
            except Exception:
                pass
    finally:
        db.close()
    vus, liste = set(), []
    for x in out:
        x = x.strip()
        if x and x.lower() not in vus:
            vus.add(x.lower())
            liste.append(x)
    return liste


def _raisons_modifs():
    """Changements faits dans la V2 : {"ajoutees": [...], "retirees": [...]} (meta raisons:<profil>)."""
    db = stockage.connexion()
    try:
        r = db.execute("SELECT valeur FROM meta WHERE cle=?", (f"raisons:{profil_actif()['id']}",)).fetchone()
    finally:
        db.close()
    try:
        v = json.loads(r[0]) if r else {}
    except ValueError:
        v = {}
    if isinstance(v, list):                       # ancien format (liste complète) : on la garde comme ajouts
        v = {"ajoutees": v, "retirees": []}
    return {"ajoutees": v.get("ajoutees") or [], "retirees": v.get("retirees") or []}


def _raisons_profil():
    m = _raisons_modifs()
    ret = {x.lower() for x in m["retirees"]}
    liste = [x for x in _raisons_base() if x.lower() not in ret]
    for x in m["ajoutees"]:
        if x.lower() not in {y.lower() for y in liste} and x.lower() not in ret:
            liste.append(x)
    return liste


class Raisons(BaseModel):
    raisons: list


# Période backtestée de chaque paire, saisie par Tim (14/12) : « de telle date à telle date la paire a été backtestée »,
# même sans trade à la fin. Gardée par profil dans meta (sauvegardée avec le reste).
class PeriodeBT(BaseModel):
    symbole: str
    debut: str | None = None
    fin: str | None = None


def _cle_periodes():
    return f"bt_periodes:{profil_actif()['id']}"


@app.get("/api/bt/periodes")
def bt_periodes():
    return _meta_json(_cle_periodes())


@app.put("/api/bt/periodes")
def bt_periode_ecrire(p: PeriodeBT):
    sym = annonces.symbole_base(p.symbole) or p.symbole.upper()
    ok = lambda d: d if d and len(d) == 10 and d[4] == "-" and d[7] == "-" else None
    debut, fin = ok(p.debut), ok(p.fin)
    if debut and fin and fin < debut:
        raise HTTPException(400, "La date de fin est avant la date de début")
    tout = _meta_json(_cle_periodes())
    if debut or fin:
        tout[sym] = {"debut": debut, "fin": fin}
    else:
        tout.pop(sym, None)
    _meta_ecrire(_cle_periodes(), tout)
    return tout


@app.get("/api/bt/raisons")
def bt_raisons():
    return {"raisons": _raisons_profil()}


@app.put("/api/bt/raisons")
def bt_raisons_maj(r: Raisons):
    """La page envoie la liste voulue ; on garde seulement ce qui change par rapport à la base (ajouts / retraits)."""
    voulu = []
    for x in r.raisons:
        x = str(x).strip()[:80]
        if x and x.lower() not in {y.lower() for y in voulu}:
            voulu.append(x)
    base = _raisons_base()
    bl, vl = {x.lower() for x in base}, {x.lower() for x in voulu}
    modifs = {"ajoutees": [x for x in voulu if x.lower() not in bl], "retirees": [x for x in base if x.lower() not in vl]}
    db = stockage.connexion()
    try:
        with db:
            db.execute("INSERT OR REPLACE INTO meta(cle, valeur) VALUES (?, ?)",
                       (f"raisons:{profil_actif()['id']}", json.dumps(modifs, ensure_ascii=False)))
    finally:
        db.close()
    return {"raisons": _raisons_profil()}


@app.get("/api/macro/annonces")
def macro_annonces(depuis: str = "2000-01-01"):
    """Biais macro (Baptiste 31/12, étude) : annonces fortes / moyennes des 8 devises AVEC le chiffre réel, lues dans la
    copie de la base V1 (lecture seule) : date UTC, devise, titre, impact, réel, prévision, précédent, source."""
    v1 = fiche_bt._copie_v1(profil_actif()["profil_v1"])
    if not v1:
        raise HTTPException(404, "Pas de copie de la base V1 sur ce desk")
    try:
        lignes = [dict(r) for r in v1.execute(
            "SELECT dt_utc, currency, title, ff_impact, inv_stars, actual, forecast, previous, source FROM economic_events "
            "WHERE currency IN ('USD','EUR','GBP','JPY','CHF','CAD','AUD','NZD') AND COALESCE(actual,'') <> '' AND dt_utc >= ? "
            "AND (ff_impact IN ('high','med') OR inv_stars >= 2) ORDER BY dt_utc", (depuis,))]
    finally:
        v1.close()
    return {"n": len(lignes), "annonces": lignes}


@app.get("/api/bt/news")
def bt_news(symbole: str, ouvert: str):
    _marche()
    return fiche_bt.news_onglet(symbole, ouvert[:16], profil_actif()["profil_v1"])


# ---------------------------------------------------------------- Danger news + Rollover (bases de la V1)
def _marche():
    marche.configurer(config(), RACINE)


def _manque(nom):
    raise HTTPException(404, f"Base « {nom}.db » introuvable dans {marche._DOSSIER['chemin']} : "
                             "vérifie que Google Drive synchronise le dossier « Desk Trading/marche ».")


def _positions_mt5(compte=None):
    """Positions MT5 ouvertes (format du Dashboard). Liste vide si MT5 indisponible."""
    try:
        return dashboard(compte, 1)["positions"]
    except HTTPException:
        return []


# ---------------------------------------------------------------- management à suivre (Dashboard, demande de Tim 02/12)
# Règles du plan de trading (Cerveau › Trading › Plan de trading) : sortie au TP de base (règle ×1,75 abandonnée le 07/12),
# news : FERMER / tenir (même calcul que la carte du trade, Tim 09/12), décision overnight à 22 h (21 h le mercredi) avec le verdict Rollover, décalage du spread.
SPREAD_PAIRES = {"NZDCHF": 1.2, "CADCHF": 1.2, "NZDCAD": 1.4, "CADJPY": 1.4, "NZDJPY": 1.3}


def _etapes(p, nv, nuit, now):
    paris = marche.paris(now)
    out = []
    def et(quand, quoi, niveau="info"):
        out.append({"quand": quand, "quoi": quoi, "niveau": niveau})
    def nd(*xs):
        return max([len(str(x).split(".")[1]) for x in xs if x and "." in str(x)] or [5])
    def heure(t):
        d = marche.paris(t)
        return d.strftime("%H:%M") if d.date() == paris.date() else d.strftime("%d/%m %H:%M")
    def dans(t):
        m = max(0, round((t - now) / 60))
        return f"dans {m} min" if m < 60 else f"dans {m // 60} h {m % 60:02d}"
    e, sl, tp, achat = p.get("entree"), p.get("sl"), p.get("tp"), p.get("sens") == "BUY"
    k = nd(e, sl, tp)
    def f(v, d=2):
        return f"{v:.{d}f}".replace(".", ",")
    # TP
    if not sl:
        et("Maintenant", "Pas de stop loss : mets-le", "dn")
    elif e:
        risque = (e - sl) if achat else (sl - e)
        if risque > 0 and tp:
            x = ((tp - e) if achat else (e - tp)) / risque
            if x > 0:
                et("Au TP", f"Prix {f(tp, k)} (+{f(x)} R) : sortie au TP, ne touche ni au TP ni au stop")
        elif risque <= 0:
            et("Stop", f"Stop déjà en gain ({f(sl, k)}) : laisse courir jusqu'au TP"
                       + (f" {f(tp, k)}" if tp else ""), "ok")
        if not tp:
            et("Maintenant", "Pas de take profit : TP au prochain BOS", "wn")
    # news
    if nv is not None:
        a_venir = [n for n in nv.get("news") or [] if n.get("t") and n["t"] >= now]
        # chaque news jusqu'à la sortie prévue, avec ce qu'il faut faire 10 min avant (Tim 09/12) ; après un FERMER, rien
        cush = nv.get("cushion_pips")
        for x in a_venir:
            q = f"{heure(x['t'] - 600)}"
            nom = f"{x['title']} ({x['currency']}) à {heure(x['t'])}"
            req = f"coussin {f(cush or 0, 1)} pips, il en faut {f(x['req_pips'] or 0, 1)}" if x.get("req_pips") is not None else ""
            if x["verdict"] == "fermer":
                et(q, f"FERMER avant {nom}, {dans(x['t'] - 600)} : {req}"
                      + (f" · tenir seulement si le prix repasse {'au-dessus de' if achat else 'sous'} {x['pivot']}" if x.get("pivot") else ""), "dn")
                break
            if x["verdict"] == "tenir":
                et(q, f"{nom} : tu tiens ({req})"
                      + (f" · FERMER quand même si à ce moment-là le prix est {'sous' if achat else 'au-dessus de'} {x['pivot']}" if x.get("pivot") else ""), "ok")
            else:
                et(q, f"{nom} : aucune mesure de mèche pour cette news, décide toi-même", "wn")
        if not a_venir:
            et("News", "Aucune news avant la sortie prévue", "ok")
    # nuit
    h = 22
    if paris.weekday() == 4:
        et("Vendredi soir", "Ferme avant le week-end", "wn")
    elif paris.weekday() == 2:                  # mercredi : fermeture obligatoire 22h (triple swap, Tim 20/12), pas de décision de nuit
        et(f"Ce soir {idees.WED_CLOSE.hour} h", f"FERMER : fermeture obligatoire du mercredi {idees.WED_CLOSE.hour}h (triple swap), sans condition", "dn")
    elif nuit:
        v = str(nuit.get("verdict") or "")
        txt = (f"{'FERMER' if v.startswith('FERMER') else 'TENIR' if v.startswith('TENIR') else v} pour la nuit"
               + (f" : coussin {nuit['cushion']} pips, requis {nuit['req85']} pips" if nuit.get("cushion") is not None and nuit.get("req85") is not None else "")
               + (f" · ferme si le prix passe {'sous' if achat else 'au-dessus de'} {nuit['pivot_price']}" if nuit.get("pivot_price") else "")
               )
        et(f"Ce soir {h} h", txt, "dn" if v.startswith("FERMER") else "wn" if "limite" in v else "ok")
    else:
        et(f"Ce soir {h} h", "Décision tenir / fermer la nuit : voir l'onglet Rollover", "info")
    # spread
    dec = SPREAD_PAIRES.get(annonces.symbole_base(p.get("symbole") or ""))
    if dec:
        et("Spread", f"Paire à gros spread : SL + {str(dec).replace('.', ',')} pip, TP − {str(dec).replace('.', ',')} pip", "info")
    return out


@app.get("/api/management")
def management(compte: str = None):
    """Management à suivre pour chaque position ouverte, par ticket."""
    pos = _positions_mt5(compte)
    if not pos:
        return {"positions": {}}
    now = time.time()
    news, nuit = {}, {}
    try:
        _marche()
    except Exception:
        pass
    try:
        news = idees.verdicts_news(pos, idees.cloture(config()))
    except Exception as e:
        print(f"[management] news : {e}", flush=True)
    try:
        if marche.base("rollover"):
            nuit = {(r["symbol"], r.get("direction")): r for r in marche.rollover_positions(pos).get("positions", [])}
    except Exception:
        pass
    out, groupes = {}, {}
    for p in pos:                       # plusieurs positions d'un même trade = 1 carte (entrée moyenne pondérée), Tim 07/12
        groupes.setdefault(f'{p["symbole"]}|{p["sens"]}', []).append(p)
    for k, legs in groupes.items():
        lots = sum(l.get("lots") or 0 for l in legs) or 1e-9
        dec = max([len(str(v).split(".")[1]) for l in legs for v in (l.get("entree"), l.get("sl"), l.get("tp")) if v and "." in str(v)] or [5])
        p = {**legs[0], "entree": round(sum((l.get("entree") or 0) * (l.get("lots") or 0) for l in legs) / lots, dec),
             "sl": next((l["sl"] for l in legs if l.get("sl")), None), "tp": next((l["tp"] for l in legs if l.get("tp")), None)}
        cle = marche._pos_cle(legs[0])
        out[k] = _etapes(p, news.get(cle), nuit.get(cle), now)
    # mini résumé (Dashboard, Tim 09/12) : la 1re chose à faire (FERMER), sinon la prochaine news, sinon le TP
    resume = {}
    for k, l in out.items():
        x = (next((e for e in l if e["niveau"] == "dn"), None)
             or next((e for e in l if e["niveau"] in ("ok", "wn") and e["quand"] not in ("Stop",)), None) or (l[0] if l else None))
        resume[k] = x
    return {"positions": out, "resume": resume}


@app.get("/api/danger/news")
def danger_news(pair: str = ""):
    _marche()
    d = marche.news_danger(pair)
    return d if d is not None else _manque("news_danger")


@app.get("/api/danger/paire")
def danger_paire(pair: str, hours: int = 72):
    _marche()
    hours = max(1, min(hours, 240))
    return {"pair": pair.upper(), "hours": hours, "upcoming": marche.danger_upcoming(pair.upper(), hours)}


@app.get("/api/danger/trades")
def danger_trades(compte: str = None):
    _marche()
    return marche.trades_danger(_positions_mt5(compte))


@app.get("/api/danger/verdict")
def danger_verdict(compte: str = None):
    _marche()
    if not marche.base("news_ftmo"):
        _manque("news_ftmo")
    return marche.trades_news_verdict(_positions_mt5(compte))


@app.get("/api/rollover")
def rollover(percentile: int = 85):
    _marche()
    d = marche.rollover_summary(percentile if percentile in (75, 85, 90, 95, 100) else 85)
    return d if d is not None else _manque("rollover")


@app.get("/api/rollover/paire/{pair}")
def rollover_paire(pair: str):
    _marche()
    return marche.pair_detail(pair)


@app.get("/api/rollover/positions")
def rollover_positions(compte: str = None):
    _marche()
    return marche.rollover_positions(_positions_mt5(compte))


# ---------------------------------------------------------------- Idée de trade (= ancien « Suivi du trade » de la V1, idees.py)
def _mt5_doux(fn, compte=None, raison=None):
    """Comme _mt5, mais renvoie None si MT5 ne répond pas : l'onglet reste utilisable (plan sans les lots).
    raison = liste où noter POURQUOI MT5 n'a pas répondu (affiché à Tim au lieu de « — »)."""
    def noter(t):
        if raison is not None:
            raison.append(t)
    if not mt5_source.disponible():
        noter("MT5 éteint : l'agent MT5 du PC n'est pas branché")
        return None
    try:
        c = _compte(compte)
        mt5_source.utiliser_compte(c)
        with mt5_source._verrou:
            return fn()
    except HTTPException as e:
        noter(str(e.detail))
        return None
    except Exception as e:
        mt5_source.oublier()
        noter(str(e) or "MT5 ne répond pas")
        return None


# Valeur du pip gardée en mémoire (Tim 07/12) : comme la V1 (table sizing_pips), les lots se calculent même MT5 éteint,
# avec la dernière valeur lue. Le spread, lui, reste « actuel » seulement (MT5 allumé).
_MEMO_CHAMPS = ("symbole", "digits", "point", "pip", "tick_valeur", "tick_taille", "lot_min", "lot_max", "lot_pas", "devise_profit")
_MEMO_FIL = {"en_cours": False, "dernier": 0.0}


def _memo_lu():
    db = stockage.connexion()
    try:
        r = db.execute("SELECT valeur FROM meta WHERE cle='pips_mt5'").fetchone()
    finally:
        db.close()
    try:
        return json.loads(r[0]) if r else {}
    except ValueError:
        return {}


def _memo_ecrire(nouveaux):
    if not nouveaux:
        return
    tous = _memo_lu()
    tous.update(nouveaux)
    db = stockage.connexion()
    try:
        with db:
            db.execute("INSERT OR REPLACE INTO meta(cle, valeur) VALUES ('pips_mt5', ?)", (json.dumps(tous),))
    finally:
        db.close()


def _memo_garde(i):
    if i and i.get("tick_valeur") and i.get("tick_taille"):
        _memo_ecrire({annonces.symbole_base(i["symbole"]): {**{k: i.get(k) for k in _MEMO_CHAMPS},
                                                            "le": datetime.now().isoformat(timespec="minutes")}})


def _infos_memo(symbole):
    """Dernière valeur du pip connue (MT5 éteint) : infos sans bid/ask (pas de spread actuel). None si jamais lue."""
    m = _memo_lu().get(annonces.symbole_base(symbole))
    return {**m, "memo": m.get("le")} if m else None


def _memo_recolte():
    """Lit la valeur du pip des 28 paires (fil en fond, 1 fois toutes les 12 h quand MT5 répond)."""
    nouveaux = {}
    for base in idees.SELL_MIN_SL:
        try:
            i = _mt5(lambda base=base: (lambda nom: ordres.infos(nom) if nom else None)(ordres.trouver_symbole(base)))
        except Exception as e:
            print(f"[pips] {base} : {e}")
            continue
        if i and i.get("tick_valeur") and i.get("tick_taille"):
            nouveaux[base] = {**{k: i.get(k) for k in _MEMO_CHAMPS}, "le": datetime.now().isoformat(timespec="minutes")}
    _memo_ecrire(nouveaux)


def _memo_lancer():
    if _MEMO_FIL["en_cours"] or time.time() - _MEMO_FIL["dernier"] < 12 * 3600 or not mt5_source.disponible():
        return
    import threading
    ctx = contextvars.copy_context()
    _MEMO_FIL["dernier"] = time.time()

    def fil():
        _MEMO_FIL["en_cours"] = True
        try:
            ctx.run(_memo_recolte)
        finally:
            _MEMO_FIL["en_cours"] = False
    threading.Thread(target=fil, daemon=True).start()


def _infos_ou_rien(symbole):
    try:
        i = ordres.infos(symbole)
    except Exception:
        return None
    try:
        _memo_garde(i)
    except Exception:
        pass
    return i


def _devise():
    return (ordres._d(ordres._appel("account_info")) or {}).get("currency") or ""


# Note A→D d'une idée (Tim 08/12) : comme si on entrait maintenant. Bougies MT5 (agent) : D1 gardées pour la journée,
# note gardée 15 min par paire + sens (comme le Suivi de la V1).
_NOTE_IDEE, _D1_JOUR, _NOTE_ECHEC = {}, {}, {}


def _note_idee(symbole, achat, compte=None):
    base = annonces.symbole_base(symbole)
    now = time.time()
    cle = (base, achat, int(now // 900))
    if cle in _NOTE_IDEE:
        return _NOTE_IDEE[cle]
    rate = _NOTE_ECHEC.get((base, achat))
    if rate and now - rate[0] < 60:                # échec récent (agent débranché…) : pas de nouvel essai avant 1 min
        return None, rate[1]
    if not mt5_source.disponible():
        return None, {"err": "agent MT5 éteint : la note se calcule avec ses bougies"}

    def lire(p2, tf, a, b):
        if tf == "D1":
            k = (p2, datetime.now().date().isoformat())
            if k not in _D1_JOUR:
                if len(_D1_JOUR) > 200:
                    _D1_JOUR.clear()
                _D1_JOUR[k] = mt5_source.bougies_periode(ordres.trouver_symbole(p2), "D1", a, b)
            return _D1_JOUR[k]
        return mt5_source.bougies_periode(ordres.trouver_symbole(p2), tf, a, b)
    raison = []
    r = _mt5_doux(lambda: note_ad.calculer(base, achat, now, list(idees.SELL_MIN_SL), lire), compte, raison)
    note, info = r if r else (None, {"err": raison[0] if raison else "MT5 ne répond pas"})
    if note:
        if len(_NOTE_IDEE) > 300:
            _NOTE_IDEE.clear()
        _NOTE_IDEE[cle] = (note, info)
        _NOTE_ECHEC.pop((base, achat), None)
    else:
        _NOTE_ECHEC[(base, achat)] = (now, info)
    return note, info


def _avec_note(out, symbole, achat, compte=None):
    try:
        note, info = _note_idee(symbole, achat, compte)
    except Exception as e:
        note, info = None, {"err": str(e)[:120]}
    out.update(note=note, note_texte=note_ad.TEXTE.get(note or "", ""), note_detail=note_ad.explication(info),
               note_err=None if note else info.get("err"))
    return out


class IdeeForm(BaseModel):
    symbole: str
    entree: float
    stop: float
    tp: float | None = None
    risque: float | None = 150
    ob: str = ""                    # OB lu par l'extension TradingView (JSON), pour l'annulation auto dans Trading


@app.get("/api/idees/apercu")
def idees_apercu(symbole: str, entree: float, stop: float, tp: float = None, risque: float = 150, compte: str = None):
    """Préparer un trade : lots selon le risque visé, frais au spread actuel, plan si on entrait maintenant."""
    _marche()
    if entree == stop:
        raise HTTPException(400, "L'entrée et le stop doivent être différents")
    raison = []
    i, dev = _mt5_doux(lambda: (_infos_ou_rien(symbole), _devise()), compte, raison) or (None, "")
    if i:
        _memo_lancer()
    if dev:
        _memo_ecrire({"_devise": dev})
    lots_raison = _raison_lots(raison, i, symbole)
    if not (i and i.get("tick_valeur") and i.get("tick_taille")):
        i = _infos_memo(symbole) or i
        dev = dev or (_memo_lu().get("_devise") or "")
    out = idees.apercu(symbole, entree, stop, tp, risque, idees.cloture(config()), i, devise=dev)
    return _avec_note({**out, "mt5_raison": lots_raison, "pip_memo": (i or {}).get("memo")}, symbole, stop < entree, compte)


def _raison_lots(raison, infos, symbole):
    """Pourquoi les lots ne sont pas calculés (None si tout va bien)."""
    if raison:
        return raison[0]
    if not infos:
        return f"MT5 ne connaît pas {symbole} (actif absent de Market Watch ou nom différent chez le courtier)"
    if not (infos.get("tick_taille") and infos.get("tick_valeur")):
        return f"MT5 ne donne pas la valeur du pip de {symbole} (marché fermé ?)"
    return None


@app.get("/api/idees")
def idees_attente(compte: str = None):
    """Idées en attente : idées gardées + ordres en attente sur MT5, chacune avec lots, frais et plan."""
    _marche()
    close, prof = idees.cloture(config()), profil_actif()["id"]
    lst = idees.liste(prof)

    def tout():
        infos, ordres_mt5 = {}, []
        for x in lst:
            infos.setdefault(x["symbole"], _infos_ou_rien(x["symbole"]))
        for o in mt5_source.ordres_en_attente():
            if o.get("type") not in (2, 3, 4, 5, 6, 7):
                continue
            infos.setdefault(o["symbol"], _infos_ou_rien(o["symbol"]))
            ordres_mt5.append(o)
        return infos, ordres_mt5, _devise()
    raison = []
    infos, ordres_mt5, dev = _mt5_doux(tout, compte, raison) or ({}, [], "")
    if infos or dev:
        _memo_lancer()
    if dev:
        _memo_ecrire({"_devise": dev})
    mt5_infos = dict(infos)
    for x in lst:
        i = infos.get(x["symbole"])
        if not (i and i.get("tick_valeur") and i.get("tick_taille")):
            infos[x["symbole"]] = _infos_memo(x["symbole"]) or i
    dev = dev or (_memo_lu().get("_devise") or "")
    cartes = []
    for x in lst:
        rs = idees.risques_de(x)
        c = idees.apercu(x["symbole"], x["entree"], x["stop"], x["tp"], rs[0] if rs else x["risque"], close,
                         infos.get(x["symbole"]), devise=dev)
        tailles = [c["sizing"]] if c.get("sizing") else []
        for r in rs[1:]:
            z = idees.apercu(x["symbole"], x["entree"], x["stop"], x["tp"], r, close, infos.get(x["symbole"]), devise=dev)
            tailles.append(z.get("sizing"))
        _avec_note(c, x["symbole"], x["stop"] < x["entree"], compte)
        cartes.append({**c, "id": x["id"], "entree": x["entree"], "stop": x["stop"], "tp": x["tp"], "risque": x["risque"],
                       "risques": rs, "tailles": tailles if c.get("sizing") else [],
                       "mt5_raison": _raison_lots(raison, mt5_infos.get(x["symbole"]), x["symbole"]),
                       "pip_memo": (infos.get(x["symbole"]) or {}).get("memo"),
                       "ob": x["ob"], "cree_le": x["cree_le"]})
    cartes_mt5 = []
    for o in ordres_mt5:
        base = {"ticket": o["ticket"], "symbole": o["symbol"], "type": ordres.NOM_TYPE.get(o["type"], str(o["type"])),
                "entree": o.get("price_open"), "stop": o.get("sl") or None, "tp": o.get("tp") or None,
                "lots": o.get("volume_current") or o.get("volume_initial")}
        if not base["stop"]:
            cartes_mt5.append({**base, "sans_stop": True})
            continue
        cartes_mt5.append({**idees.apercu(o["symbol"], base["entree"], base["stop"], base["tp"], None, close,
                                          infos.get(o["symbol"]), lots=base["lots"], devise=dev), **base})
    return {"idees": cartes, "ordres": cartes_mt5, "devise": dev, "mt5": bool(mt5_infos or ordres_mt5 or not raison),
            "mt5_raison": raison[0] if raison else None,
            "hold_db": marche.base("news_hold") is not None}


@app.get("/api/idees/liste")
def idees_liste():
    """Idées gardées du profil, sans calcul (bouton « Depuis une idée » de l'onglet Trading)."""
    return {"idees": idees.liste(profil_actif()["id"])}


@app.post("/api/idees")
def idees_garder(f: IdeeForm):
    try:
        return {"ok": True, "id": idees.garder(profil_actif()["id"], f.symbole, f.entree, f.stop, f.tp, f.risque, f.ob)}
    except ValueError as e:
        raise HTTPException(400, str(e))


class RisquesForm(BaseModel):
    risques: list[float]


@app.put("/api/idees/{iid}/risques")
def idees_risques(iid: int, f: RisquesForm):
    """Changer le risque d'une idée en attente, ou en mettre plusieurs (ex. 150 et 1500) : lots recalculés."""
    try:
        return {"ok": True, "risques": idees.changer_risques(profil_actif()["id"], iid, f.risques)}
    except ValueError as e:
        raise HTTPException(400, str(e))


@app.delete("/api/idees/{iid}")
def idees_retirer(iid: int):
    idees.retirer(profil_actif()["id"], iid)
    return {"ok": True}


@app.get("/api/idees/positions")
def idees_positions(demo: bool = False, compte: str = None):
    """Positions MT5 en cours + leur plan d'action (prix de bascule). demo=1 : fausses positions, rien d'enregistré."""
    _marche()
    close = idees.cloture(config())
    hold = marche.base("news_hold") is not None
    if demo:
        return {**idees.demo(close), "hold_db": hold}

    def lire():
        cache = {}
        def infos_de(s):
            if s not in cache:
                cache[s] = _infos_ou_rien(s)
            return cache[s]
        return idees.positions(mt5_source.positions(), infos_de, close, _devise())
    raison = []
    d = _mt5_doux(lire, compte, raison)
    nom = None
    try:
        nom = _compte(compte).get("nom")
    except HTTPException:
        pass
    return {**(d or {"positions": [], "devise": ""}), "mt5": d is not None, "mt5_raison": raison[0] if raison else None,
            "compte": nom, "hold_db": hold}


# ---------------------------------------------------------------- Trading (ordres) : COMPTE DÉMO UNIQUEMENT (ordres.py)
class Ordre(BaseModel):
    symbole: str
    sens: str
    type: str = "marche"            # marche | limite | stop
    lots: float | None = None
    risque_pct: float | None = None
    risque: float | None = None
    prix: float | None = None
    sl: float | None = None
    tp: float | None = None
    annul: float | None = None      # ordre stop : annulé si le prix touche ce niveau (bas / haut de l'OB)


class Niveau(BaseModel):
    niveau: float | None = None     # None = retirer l'annulation auto


class Modif(BaseModel):
    sl: float | None = None
    tp: float | None = None
    prix: float | None = None


class Fermeture(BaseModel):
    lots: float | None = None


def _reglages_compte(c):
    """Réglages (Paramètres › Réglages des comptes) du compte, rangés dans le profil qui le possède."""
    ps = profils()
    pid = c.get("profil") or (ps[0]["id"] if ps else "")
    return {**profil_prive.REGLAGES_DEFAUT, **(profil_prive.reglages(pid).get(c.get("nom")) or {})}


def _a_distance(c):
    """Ce compte passe-t-il ses ordres par l'agent du PC ? (desk en ligne, activé sur Render ET sur le PC)"""
    return stockage.EN_LIGNE and relais_ordres.permis(c)


def _relayer(f):
    """Refus = 400 (rien n'est passé) ; résultat inconnu = 504, la page demande alors /api/trading/commande (jamais de renvoi)."""
    try:
        return f()
    except relais_ordres.Refus as e:
        raise HTTPException(400, str(e))
    except relais_ordres.Incertain as e:
        raise HTTPException(504, str(e))


def _commande(request, compte, action, args, local):
    """Un ordre : exécuté ici (desk du PC, `local`) ou demandé à l'agent du PC (desk en ligne)."""
    c = _compte(compte)
    if _a_distance(c):
        return _relayer(lambda: relais_ordres.commander(action, int(c["login"]), request.cookies.get(acces.COOKIE_ORDRES),
                                                        args, request.headers.get("x-desk-cle")))
    return _ordre(local, compte)


def _debloque(request):
    return acces.ordres_debloques(request.cookies.get(acces.COOKIE_ORDRES))


def _ordre(fn, compte, *args, **kwargs):
    """Comme _mt5, mais un refus (règle démo, prop firm, PIN, broker) = 400 lisible, sans casser la connexion MT5."""
    if not mt5_source.disponible():
        raise HTTPException(503, "MT5 indisponible : le desk V2 doit tourner sous Windows avec MetaTrader 5 installé")
    c = _compte(compte)
    try:
        mt5_source.utiliser_compte(c)
        with mt5_source._verrou:
            return fn(c, *args, **kwargs)
    except ordres.Refus as e:
        raise HTTPException(400, str(e))
    except PermissionError as e:
        raise HTTPException(403, str(e))
    except HTTPException:
        raise
    except Exception as e:
        mt5_source.oublier()
        raise HTTPException(502, str(e) or "MT5 ne répond pas")


@app.get("/api/trading")
def trading(request: Request, compte: str = None):
    """Statut (démo ? ordres permis ? Algo Trading ?), positions, ordres en attente, journal des ordres."""
    c = _compte(compte)
    if _a_distance(c):                           # journal et annulations auto : gardés sur le PC, par l'agent
        d = _relayer(lambda: relais_ordres.lire("etat", {"login": int(c["login"]), "jeton": request.cookies.get(acces.COOKIE_ORDRES)}))
        d["statut"]["risque_defaut_pct"] = _reglages_compte(c).get("risque_defaut_pct")
        return d
    return _ordre(lambda c: ordres.etat(c, _debloque(request)), compte)


@app.get("/api/trading/commande")
def trading_commande(cle: str, abandonner: bool = False):
    """Ordre à distance dont la réponse s'est perdue : où en est-il ? (fait | refusé | incertain | inconnu | abandonné)"""
    if not (stockage.EN_LIGNE and relais_ordres.comptes()):
        raise HTTPException(503, "Le PC ne répond pas")
    return _relayer(lambda: relais_ordres.lire("suivi", {"cle": cle, "abandonner": abandonner}, 20))


# ---- bot de gestion (Tim 20/12) : il tourne dans l'agent du PC (app/bot.py) ; ici on ne fait que lui confier un setup
COEF_NOTE = {"A": 1.25, "D": 0.75}              # risque adaptatif du plan (Tim 29/11) ; B, C et sans note = ×1


class Setup(BaseModel):
    symbole: str
    sens: str
    type: str = "limite"
    prix: float
    sl: float
    tp: float | None = None
    annul: float | None = None
    risque_pct: float


def _comptes_bot():
    """Comptes du profil actif que l'agent du PC ouvre au bot."""
    return [c for c in comptes_actifs(profil_actif()["id"]) if _a_distance(c)]


def _bot_absent(_):
    raise ordres.Refus("Ce compte n'est pas ouvert au bot (agent du PC, ordres_distance.json)")


@app.get("/api/trading/bot")
def bot_etat(request: Request):
    cs, out, erreurs = _comptes_bot(), [], []
    for c in cs:
        try:
            r = relais_ordres.lire("bot", {"login": int(c["login"])}, 20)
            out += [{**p, "compte": c["nom"]} for p in r["plans"]]
            if r.get("erreur"):
                erreurs.append(f"{c['nom']} : {r['erreur']}")
            elif r.get("passage_s") is not None and r["passage_s"] > 120 and any(p["etat"] != "fini" for p in r["plans"]):
                erreurs.append(f"{c['nom']} : le bot n'est pas passé depuis {r['passage_s'] // 60} min")
        except relais_ordres.Refus as e:
            erreurs.append(f"{c['nom']} : {e}")
    debloque = False
    if cs:
        try:
            debloque = bool(relais_ordres.lire("mode", {"jeton": request.cookies.get(acces.COOKIE_ORDRES)}, 10)["debloque"])
        except relais_ordres.Refus:
            pass
    return {"comptes": [c["nom"] for c in cs], "plans": out, "erreurs": erreurs, "debloque": debloque}


_cache_fiches = {}


@app.get("/api/trading/comptes")
def trading_comptes():
    """Fiche de chaque compte du profil dans l'onglet Trading (Tim 22/12) : type, numéro, solde, perte du jour, risque en jeu,
    et pourquoi le bot ne peut pas s'en servir. Lecture seule : ça n'ouvre aucun compte aux ordres."""
    p = profil_actif()
    cache = _cache_fiches.get(p["id"])
    if cache and time.time() - cache[0] < 20:
        return cache[1]
    out = []
    for c in comptes_actifs(p["id"]):
        x, raison = {"nom": c["nom"], "login": c.get("login"), "bot": _a_distance(c)}, []

        def lire(c=c):
            st = ordres.statut(c)
            info = ordres._d(ordres._appel("account_info")) or {}
            try:
                j = ordres.journee(c)
            except Exception:
                j = None                         # la perte du jour manque, le reste de la fiche s'affiche
            return st, info, j
        r = _mt5_doux(lire, c["nom"], raison)
        pf = bool(c.get("propfirm"))
        if r:
            st, info, j = r
            pf = bool(st.get("propfirm"))
            x.update(login=st.get("login") or x["login"], serveur=st.get("serveur"), type=st.get("type_compte"), devise=info.get("currency"),
                     solde=info.get("balance"), equite=info.get("equity"),
                     jour=j and {k: j[k] for k in ("deja", "ouvert", "limite", "sans_sl")})
        else:
            x["erreur"] = raison[0] if raison else "MT5 ne répond pas"
        x["propfirm"] = pf
        if not x["bot"]:
            x["raison"] = ("Prop firm : lecture seule ici, le bot est réservé au compte démo" if pf
                           else "Pas ouvert au bot, réservé au compte démo")
        out.append(x)
    res = {"comptes": out}
    _cache_fiches[p["id"]] = (time.time(), res)
    return res


@app.get("/api/trading/bot/preparer")
def bot_preparer(symbole: str, sens: str, compte: str = None):
    """Comptes du bot : actif chez CE broker et risque proposé = risque par défaut du compte × coefficient de la note A→D."""
    cs, out = _comptes_bot(), []
    note = _avec_note({}, symbole, sens.upper() != "SELL", compte or (cs[0]["nom"] if cs else None))
    coef = COEF_NOTE.get(note["note"], 1)
    for c in cs:
        base = _reglages_compte(c).get("risque_defaut_pct") or 0.5
        x = {"nom": c["nom"], "risque_base_pct": base, "risque_pct": round(min(base * coef, ordres.RISQUE_MAX_PROP), 3)}
        try:
            x["symbole"] = _ordre(lambda _: ordres.symbole_tv(symbole), c["nom"])["symbole"]
            if not x["symbole"]:
                x["erreur"] = f"{symbole} introuvable chez ce broker"
        except HTTPException as e:
            x["erreur"] = str(e.detail)
        out.append(x)
    return {"comptes": out, "coef": coef, **note}


@app.post("/api/trading/bot/armer")
def bot_armer(request: Request, s: Setup, compte: str):
    return _commande(request, compte, "bot_armer", s.model_dump(), _bot_absent)


@app.post("/api/trading/bot/{pid}/confirmer")
def bot_confirmer(request: Request, pid: int, compte: str):
    return _commande(request, compte, "bot_confirmer", {"id": pid}, _bot_absent)


@app.post("/api/trading/bot/{pid}/arreter")
def bot_arreter(request: Request, pid: int, compte: str):
    return _commande(request, compte, "bot_arreter", {"id": pid}, _bot_absent)


@app.get("/api/trading/calcul")
def trading_calcul(symbole: str, sens: str, type: str = "marche", sl: float = None, tp: float = None,
                   prix: float = None, lots: float = None, risque_pct: float = None, compte: str = None):
    """Lots selon le risque, R:R, marge… Aucun ordre envoyé."""
    return _ordre(lambda c: ordres.calcul(symbole, sens, sl, tp, prix, type, risque_pct, None, lots), compte)


@app.get("/api/trading/plan")
def trading_plan(symbole: str, sens: str, entree: float, sl: float, compte: str = None):
    """Verdict du plan si on prenait ce trade maintenant (onglet Trading, demande de Tim 03/12) : idees.verdict_plan.
    MT5 donne le spread, l'amplitude du jour, les positions en cours et les trades du jour (corrélation)."""
    if not entree or not sl or entree == sl:
        raise HTTPException(400, "Il faut un prix d'entrée et un stop loss")
    direction = "short" if sens.upper() == "SELL" else "long"
    lire = lambda: bot.contexte(symbole, _infos_ou_rien(symbole))
    raison = []
    r = _mt5_doux(lire, compte, raison)
    spread, amp, ouvertes, prises = r if r else (None, None, set(), set())
    out = idees.verdict_plan(symbole, direction, entree, sl, idees.cloture(config()), spread, amp, ouvertes, prises)
    if r is None:                       # sans MT5, on ne sait pas si une position corrélée est déjà prise
        for ch in out["entry"]["checks"]:
            if ch["text"] == "Pas de position corrélée aujourd'hui":
                ch.update(ok=None, text="Position corrélée : MT5 sans réponse, à vérifier")
                out["unknown"].append("corrélation")
                if out["status"] == "ok":
                    out["status"] = "unknown"
    return {**out, "mt5": r is not None, "mt5_raison": raison[0] if raison else None}


@app.get("/api/trading/symbole")
def trading_symbole(tv: str, compte: str = None):
    """Symbole du broker correspondant à un symbole TradingView (extension « Envoyer au desk ») + prix."""
    return _ordre(lambda c: ordres.symbole_tv(tv), compte)


@app.post("/api/trading/ouvrir")
def trading_ouvrir(request: Request, o: Ordre, compte: str = None):
    return _commande(request, compte, "ouvrir", o.model_dump(),
                     lambda c: ordres.ouvrir(c, _debloque(request), o.symbole, o.sens, o.type, o.lots, o.risque_pct, o.risque,
                                             o.prix, o.sl, o.tp, o.annul))


@app.post("/api/trading/{ticket}/annulation")
def trading_annulation(request: Request, ticket: int, n: Niveau, compte: str = None):
    """Règle ou retire l'annulation auto d'un ordre stop en attente (prix qui touche le bas / haut de l'OB)."""
    return _commande(request, compte, "annulation", {"ticket": ticket, "niveau": n.niveau},
                     lambda c: ordres.annulation(c, _debloque(request), ticket, n.niveau))


@app.post("/api/trading/{ticket}/modifier")
def trading_modifier(request: Request, ticket: int, m: Modif, compte: str = None):
    return _commande(request, compte, "modifier", {"ticket": ticket, **m.model_dump()},
                     lambda c: ordres.modifier(c, _debloque(request), ticket, m.sl, m.tp, m.prix))


@app.post("/api/trading/{ticket}/break-even")
def trading_be(request: Request, ticket: int, compte: str = None):
    return _commande(request, compte, "break_even", {"ticket": ticket},
                     lambda c: ordres.break_even(c, _debloque(request), ticket))


@app.post("/api/trading/{ticket}/fermer")
def trading_fermer(request: Request, ticket: int, f: Fermeture = None, compte: str = None):
    return _commande(request, compte, "fermer", {"ticket": ticket, "lots": f.lots if f else None},
                     lambda c: ordres.fermer(c, _debloque(request), ticket, f.lots if f else None))


@app.post("/api/trading/{ticket}/annuler")
def trading_annuler(request: Request, ticket: int, compte: str = None):
    return _commande(request, compte, "annuler", {"ticket": ticket},
                     lambda c: ordres.annuler(c, _debloque(request), ticket))


@app.post("/api/trading/fermer-tout")
def trading_fermer_tout(request: Request, compte: str = None):
    return _commande(request, compte, "fermer_tout", {}, lambda c: ordres.fermer_tout(c, _debloque(request)))


# ---------------------------------------------------------------- lecture seule / code PIN (acces.py)
class Pin(BaseModel):
    pin: str
    pin2: str | None = None


@app.get("/api/ordres/mode")
def ordres_mode(request: Request):
    ip = request.client.host if request.client else ""
    if stockage.EN_LIGNE and relais_ordres.comptes():
        return {**_relayer(lambda: relais_ordres.lire("mode", {"jeton": request.cookies.get(acces.COOKIE_ORDRES)}, 10)), "sur_le_pc": False}
    return {"pin_defini": acces.pin_defini(), "debloque": _debloque(request), "sur_le_pc": acces.local(ip)}


@app.post("/api/ordres/pin")
def ordres_pin(request: Request, p: Pin):
    """Création du code PIN : une seule fois, et seulement depuis le PC du desk."""
    ip = request.client.host if request.client else ""
    if not acces.local(ip):
        raise HTTPException(403, "Le code PIN se crée sur le PC du desk, pas depuis un autre appareil")
    try:
        acces.definir_pin(p.pin, p.pin2)
    except ValueError as e:
        raise HTTPException(400, str(e))
    acces._echecs_pin.pop(ip, None)          # nouveau PIN : on oublie les anciens essais ratés
    return ordres_deverrouiller(request, Pin(pin=p.pin))


@app.post("/api/ordres/deverrouiller")
def ordres_deverrouiller(request: Request, p: Pin):
    ip = request.client.host if request.client else ""
    if stockage.EN_LIGNE and relais_ordres.comptes():        # PIN vérifié sur le PC ; rien n'est gardé ici
        jeton = _relayer(lambda: relais_ordres.lire("pin", {"pin": p.pin}, 15))
    else:
        try:
            jeton = acces.deverrouiller(ip, p.pin)
        except ValueError as e:
            raise HTTPException(400, str(e))
    r = JSONResponse({"debloque": True, "heures": acces.DUREE_ORDRES // 3600})
    r.set_cookie(acces.COOKIE_ORDRES, jeton, max_age=acces.DUREE_ORDRES, httponly=True, samesite="strict",
                 secure=stockage.EN_LIGNE)
    return r


@app.post("/api/ordres/verrouiller")
def ordres_verrouiller():
    r = JSONResponse({"debloque": False})
    r.delete_cookie(acces.COOKIE_ORDRES)
    return r


# ---------------------------------------------------------------- Réactions aux niveaux (setups de l'extension TradingView)
@app.post("/api/setups")
async def setup_ajouter(request: Request, compte: str = None):
    """Enregistre un setup collé depuis l'extension (Fibo + zones M15/H1/H2/H4). Même Fibo recollé = mis à jour."""
    d = await request.json()
    if d.get("desk") != "tv":
        raise HTTPException(400, "Ce n'est pas un envoi de l'extension TradingView")
    fibo = d.get("fibo")
    zones = [z for z in d.get("zones") or [] if not z.get("ut")]   # rectangle + 0,618 + 0,5 ; les OB M15 = calculés ici (MT5)
    if not fibo:
        raise HTTPException(400, "Pas de Fibo dans ce que l'extension a copié : trace un retracement de Fibonacci")
    sym = None
    if mt5_source.disponible():
        try:
            mt5_source.utiliser_compte(_compte(compte))
            with mt5_source._verrou:
                sym = ordres.trouver_symbole(d.get("symbol"))
        except Exception:
            sym = None                                   # retrouvé plus tard, au moment de la mesure
    db = stockage.connexion()
    with db:
        db.execute(
            "INSERT INTO setups(profil, cree_le, symbole_tv, symbole, sens, ut, debut, fin, fibo, zones, ob, entree, stop, tp, statut) "
            "VALUES (?, datetime('now','localtime'),?,?,?,?,?,?,?,?,?,?,?,?,'à mesurer') "
            "ON CONFLICT(profil, symbole_tv, debut, fin) DO UPDATE SET symbole=excluded.symbole, sens=excluded.sens, ut=excluded.ut, "
            "fibo=excluded.fibo, zones=excluded.zones, ob=excluded.ob, entree=excluded.entree, stop=excluded.stop, "
            "tp=excluded.tp, resultats='', statut='à mesurer'",
            (profil_actif()["id"], d.get("symbol"), sym, fibo.get("sens"), str(d.get("ut") or ""), fibo.get("debut"), fibo.get("fin"),
             json.dumps(fibo), json.dumps(zones, ensure_ascii=False), json.dumps(d.get("ob")),
             d.get("entry"), d.get("stop"), d.get("tp")))
    n = db.execute("SELECT COUNT(*) FROM setups WHERE profil=?", (profil_actif()["id"],)).fetchone()[0]
    db.close()
    return {"ok": True, "symbole": sym, "zones": sum(1 for z in zones if z.get("haut") is not None), "setups": n}


def _mesurer_setups(compte=None, maxi=25):
    """Mesure les setups pas encore conclus (bougies M5 de MT5). Un setup « en cours » est remesuré toutes les 10 min."""
    db = stockage.connexion()
    a_faire = [s for s in reactions.charger(db, profil_actif()["id"]) if s["statut"] != "mesuré"
               and not (s["statut"] == "en cours" and s["mesure_le"]
                        and time.time() - time.mktime(time.strptime(s["mesure_le"], "%Y-%m-%d %H:%M:%S")) < 600)][:maxi]
    if not a_faire or not mt5_source.disponible():
        db.close()
        return
    try:
        mt5_source.utiliser_compte(_compte(compte))
    except Exception:
        db.close()
        return
    for s in a_faire:
        try:
            with mt5_source._verrou:
                sym = s["symbole"] or ordres.trouver_symbole(s["symbole_tv"])
                if not sym:
                    raise ValueError(f"{s['symbole_tv']} introuvable chez ce broker")
                pip = ordres.infos(sym)["pip"]
            if not any(z.get("ut") == "M15" for z in s["zones"] or []):    # OB sur les bougies M15 de MT5
                f = s["fibo"]
                b15 = mt5_source.bougies_periode(sym, "M15", f["debut"] - 24 * 3600, f["fin"] + 900)
                s["zones"] = [z for z in s["zones"] or [] if not z.get("ut")] + reactions.zones_bougies(f, s["ob"], b15)
                with db:
                    db.execute("UPDATE setups SET zones=? WHERE id=?", (json.dumps(s["zones"], ensure_ascii=False), s["id"]))
            debut = s["fibo"]["fin"] + reactions.secondes_ut(s["ut"])     # après la bougie du sommet de l'impulsion
            fin = min(s["fibo"]["fin"] + reactions.HORIZON, time.time())
            bars = [b for b in mt5_source.bougies_periode(sym, "M5", debut, fin) if b["t"] >= debut]
            res, fini = reactions.mesurer(s, bars, pip)
            statut = "mesuré" if fini else "en cours"
            if not bars:
                statut = "erreur : pas de bougies M5 dans MT5 pour cette date"
            with db:
                db.execute("UPDATE setups SET symbole=?, resultats=?, statut=?, mesure_le=datetime('now','localtime') WHERE id=?",
                           (sym, json.dumps(res), statut, s["id"]))
        except Exception as e:
            mt5_source.oublier() if isinstance(e, RuntimeError) else None
            with db:
                db.execute("UPDATE setups SET statut=?, mesure_le=datetime('now','localtime') WHERE id=?",
                           (f"erreur : {e}"[:200], s["id"]))
    db.close()


@app.get("/api/labo/ob")
def labo_ob(propres: str = "tous"):
    """Labo (demande de Baptiste 29/11) : pour chaque OB, sur les backtests V2 du profil,
      - impact = l'OB est-il touché après le 0 du Fibo (fiche_bt.phases), réaction (pips jusqu'au plus loin avant le
        retour au 0 / la cassure), profondeur dans l'OB ;
      - gain = ordre limite sur cet OB, même stop, cible = TP (fiche_bt.pe_niveaux) : déclenché, gagnants, R en
        PE (jour) / PE ON / TP."""
    db = stockage.connexion()
    try:
        cond = " AND COALESCE(propre,1)=1" if propres == "propres" else " AND propre=0" if propres == "setup" else ""
        lignes = [dict(r) for r in db.execute("SELECT id, brut FROM backtests WHERE source=?" + cond,
                                               (f"v2:{profil_actif()['id']}",))]
    finally:
        db.close()
    alias = {"n618": "niveau_618", "n50": "niveau_50"}
    ordre = ["mon_ob", "ob_fibo", "niveau_618", "niveau_50", "ob_1_bougie", "ob_contre_dessus", "ob_contre_dessous",
             "ob_base_dessus", "ob_base_dessous"]
    modes = _modes_labo()
    par_ob, n_bt, a_calculer = {}, 0, 0
    for r in lignes:
        try:
            brut = json.loads(r["brut"] or "{}")
        except ValueError:
            continue
        if not brut.get("fibo"):
            continue
        ph, pe = brut.get("phases") or {}, brut.get("pe")
        if not ph.get("par_ob") or pe is None:
            a_calculer += 1                                  # le rattrapage de fond les calculera
            continue
        n_bt += 1
        # bougie du 1 trop grande (news) : les 5 OB calculés de ce backtest ne comptent pas (Tim 05/12)
        exclus = set(reactions.CLES_OB_CALCULES) if reactions.ob_calcules_invalides(brut["fibo"], brut.get("niveaux")) else set()
        for o in ph["par_ob"]:
            cle = alias.get(o.get("cle"), o.get("cle"))
            if cle in exclus or o.get("hors"):               # hors = au-delà de « OB non pris jusqu'à »
                continue
            L = par_ob.setdefault(cle, {"cle": cle, "nom": o.get("nom") or cle, "n": 0, "touche": 0, "reac": [], "dans": [],
                                        "decl": 0, "r": {k: [] for k in modes}})
            L["n"] += 1
            if o.get("reaction"):
                L["touche"] += 1
                if o["reaction"].get("pips") is not None:
                    L["reac"].append(o["reaction"]["pips"])
                if o["reaction"].get("dans_ob_pct") is not None:
                    L["dans"].append(o["reaction"]["dans_ob_pct"])
        for x in pe:
            cle = alias.get(x.get("cle"), x.get("cle"))
            if cle not in par_ob or cle in exclus or x.get("etat") != "oui":
                continue
            L = par_ob[cle]
            L["decl"] += 1
            for k in modes:
                if x.get(k) is not None:
                    L["r"][k].append(float(x[k]))
    moy = lambda v, d=1: round(sum(v) / len(v), d) if v else None
    out = []
    for L in sorted(par_ob.values(), key=lambda L: ordre.index(L["cle"]) if L["cle"] in ordre else 99):
        gain = {k: {"n": len(v), "gagnants_pct": round(100 * sum(1 for x in v if x > 0) / len(v)) if v else None,
                    "total": round(sum(v), 2), "moyen": moy(v, 2)} for k, v in L["r"].items()}
        out.append({"cle": L["cle"], "nom": L["nom"], "backtests": L["n"], "touche": L["touche"],
                    "touche_pct": round(100 * L["touche"] / L["n"]) if L["n"] else None,
                    "reaction_pips": moy(L["reac"]), "dans_ob_pct": moy(L["dans"], 0),
                    "declenche": L["decl"], "gain": gain})
    return {"modes": modes, "ob": out, "n": n_bt, "a_calculer": a_calculer}


def _modes_labo():
    return {"pe": "PE (jour)", "pe_on": "PE ON", "tp_on": "TP", **({"brut": "Sans coupe"} if _regle_tp() else {})}


_MODES_LABO = {"pe": "PERR", "pe_on": "PERR_ON", "tp_on": "TP_ON"}


@app.get("/api/labo/v2")
def labo_v2_onglets(mode: str = "pe"):
    """Labo V2 (Tim 08/12) : tendance, setup, excursions, moment, notes, divers — sur les backtests V2 du profil."""
    cle_mm = _MODES_LABO.get(mode, "PERR")
    db = stockage.connexion()
    try:
        lignes = [dict(r) for r in db.execute("SELECT ouvert, symbole, sens, mm, propre, brut FROM backtests WHERE source=?",
                                               (f"v2:{profil_actif()['id']}",))]
    finally:
        db.close()
    trades, sans_r, a_calculer = [], 0, 0
    for r in lignes:
        try:
            brut, mm = json.loads(r["brut"] or "{}"), json.loads(r["mm"] or "{}")
        except ValueError:
            continue
        if brut.get("invalide"):                             # ordre annulé : pas un trade
            continue
        x = {"r": (brut.get("labo") or {}).get("brut")} if mode == "brut" else (mm.get(cle_mm) or {})
        if not isinstance(x.get("r"), (int, float)):
            sans_r += 1
            continue
        if (brut.get("labo") or {}).get("version") != labo_v2.VERSION:
            a_calculer += 1
        try:
            o = datetime.fromisoformat(r["ouvert"][:16])
        except (TypeError, ValueError):
            continue
        o_ts = fiche_bt.utc_de_paris(o)
        dur = fiche_bt._dur_min(x.get("dur") or "") if x.get("dur") else None
        trades.append({"r": float(x["r"]), "annee": r["ouvert"][:4], "heure": o.hour, "jour": o.weekday(), "session": brut.get("session"),
                       "sens": r["sens"], "symbole": (r["symbole"] or "").upper(), "ouvert": r["ouvert"], "ouvert_ts": o_ts,
                       "fin_ts": o_ts + dur * 60 if dur else None, "tendance": brut.get("tendance"), "notes": brut.get("notes"),
                       "labo": brut.get("labo"), "propre": r["propre"]})
    ong = labo_v2.onglets(trades)
    if profil_actif()["id"] == "baptiste":            # Baptiste 28/12 : plus de « chart propre / setup seul » nulle part
        for o in ong.values():
            o["tables"] = [t for t in o.get("tables") or [] if "aurais pris" not in (t.get("titre") or "")]
    return {"modes": _modes_labo(), "n": len(trades), "sans_r": sans_r,
            "a_calculer": a_calculer, "onglets": ong}


def _reactions_bt_v2():
    """Backtests V2 du profil vus comme des setups de « Réaction aux niveaux » (zones = niveaux du backtest,
    résultats = fiche_bt.reactions_bt calculé à l'enregistrement / par le rattrapage de fond)."""
    db = stockage.connexion()
    try:
        rows = [dict(r) for r in db.execute("SELECT id, symbole, sens, brut FROM backtests WHERE source=? ORDER BY ouvert DESC",
                                            (f"v2:{profil_actif()['id']}",))]
    finally:
        db.close()
    out = []
    for r in rows:
        try:
            brut = json.loads(r["brut"] or "{}")
        except ValueError:
            continue
        f = brut.get("fibo")
        if not f:
            continue
        rx = brut.get("reactions") or {}
        res = rx.get("resultats") or {}
        statut = ("mesuré" if rx.get("fini") else "en cours") if res else "à mesurer (bougies manquantes ?)"
        alias = {"n618": "niveau_618", "n50": "niveau_50"}          # anciens noms → mêmes lignes que les setups
        zones = [{**z, "cle": alias.get(z.get("cle"), z.get("cle"))} for z in brut.get("niveaux") or [] if z.get("cle")]
        res = {alias.get(k, k): v for k, v in res.items()}
        out.append({"bt": r["id"], "symbole": r["symbole"], "sens": f.get("sens"), "fibo": f,
                    "zones": zones, "resultats": res, "statut": statut})
    return out


@app.get("/api/reactions")
def reactions_stats(ut: str = "", compte: str = None, source: str = "tout"):
    """Stats de réaction par zone. source = setups (collés depuis l'extension), v2 (backtests V2) ou tout."""
    setups = []
    if source in ("tout", "setups"):
        _mesurer_setups(compte)
        db = stockage.connexion()
        setups = reactions.charger(db, profil_actif()["id"])
        db.close()
    if source in ("tout", "v2"):
        setups += _reactions_bt_v2()
    mesures = [s for s in setups if s["resultats"]]
    liste = [{"id": s.get("id"), "bt": s.get("bt"), "symbole": s["symbole"] or s.get("symbole_tv"), "sens": s["sens"],
              "fin": s["fibo"]["fin"] if s["fibo"] else None, "statut": s["statut"],
              "zones": sum(1 for z in (s["zones"] or []) if z.get("haut") is not None),
              "touchees": sum(1 for r in (s["resultats"] or {}).values() if r.get("touchee"))} for s in setups]
    liste.sort(key=lambda x: x["fin"] or 0, reverse=True)
    return {"tableau": reactions.tableau(mesures, ut or None), "setups": liste,
            "n": len(setups), "n_mesures": len(mesures),
            "n_bt": sum(1 for x in liste if x["bt"]), "n_tv": sum(1 for x in liste if not x["bt"])}


@app.delete("/api/setups/{sid}")
def setup_supprimer(sid: int):
    db = stockage.connexion()
    with db:
        db.execute("DELETE FROM setups WHERE id=?", (sid,))
    db.close()
    return {"ok": True}
