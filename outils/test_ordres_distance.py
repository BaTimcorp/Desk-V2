# -*- coding: utf-8 -*-
"""Test de bout en bout des ordres à distance : vrai serveur en ligne + vrai agent + FAUX MT5 (aucun compte touché).
Usage : python outils/test_ordres_distance.py [ordres | pannes | bot | page]   (rien = tout ; les 3 parties peuvent tourner en même temps ;
il faut fastapi, uvicorn, httpx, numpy, websockets ; PAS MetaTrader5)"""
import hashlib, hmac, json, os, socket, subprocess, sys, tempfile, time, uuid
from pathlib import Path

import httpx

PARTIES = sys.argv[1:] or ["ordres", "pannes", "bot"]
RACINE = Path(__file__).resolve().parent.parent
T = Path(tempfile.mkdtemp(prefix="desk_test_"))
DEMO, PROP = 111, 222
FAUX = r'''
import collections, json, os, time
D = os.environ["FAUX_MT5"]; __version__ = "faux"
for n, v in dict(M1=1, M5=5, M15=15, M30=30, H1=16385, H4=16388, D1=16408).items(): globals()["TIMEFRAME_" + n] = v
NT = lambda nom, d: collections.namedtuple(nom, d)(**d)
_ici = None
def _lire():
    for _ in range(50):
        try: return json.load(open(D, encoding="utf-8"))
        except Exception: time.sleep(.01)
def _ecrire(e):
    json.dump(e, open(D + ".tmp", "w", encoding="utf-8")); os.replace(D + ".tmp", D)
def initialize(path=None, **k):
    global _ici
    _ici = (path or "").lower(); e = _lire()
    if _ici and _ici == e.get("coupe"): time.sleep(5 if k.get("timeout", 60000) <= 15000 else 60); return False
    if e.get("pause"): time.sleep(e["pause"])
    return _ici in e["comptes"]
def shutdown(): return True
def last_error(): return (-10005, "IPC timeout")
def _c(): return _lire()["comptes"][_ici]
def account_info():
    c = _c(); return NT("AccountInfo", dict(login=c["login"], trade_mode=c["mode"], server=c["server"], company="x", name="t", currency="EUR", balance=10000.0, equity=10000.0, trade_allowed=True))
def terminal_info(): return NT("TerminalInfo", dict(connected=True, trade_allowed=True))
def symbol_select(s, v=True): return s == "EURUSD"
def symbol_info(s): return NT("SymbolInfo", dict(name=s, digits=5, point=1e-5, trade_tick_value=1.0, trade_tick_size=1e-5, volume_min=.01, volume_max=100.0, volume_step=.01, trade_stops_level=0, filling_mode=1, currency_profit="USD", visible=True))
def symbols_get():
    s = symbol_info("EURUSD")
    if not _lire().get("gros"): return (s,)
    G = NT("Gros", dict(s._asdict(), path="x" * 1300)); return tuple(G._replace(name="ACT%d" % i, visible=False) for i in range(13086)) + (G,)
def symbol_info_tick(s):
    b = _lire()["bid"]; return NT("Tick", dict(time=int(time.time()) + 7200, bid=b, ask=b + .0001))
def _liste(nom, ticket=None): return tuple(NT("X", x) for x in _c()[nom] if ticket is None or x["ticket"] == ticket)
def positions_get(ticket=None, **k): return _liste("positions", ticket)
def orders_get(ticket=None, **k): return _liste("ordres", ticket)
def history_deals_get(*a, **k): return ()
def history_orders_get(*a, **k): return ()
def copy_rates_from_pos(*a): return None
def copy_rates_range(*a): return ()
def order_calc_margin(*a): return 1.0
def order_check(d): return NT("Check", dict(retcode=0, comment="Done"))
def order_send(d):
    e = _lire(); c = e["comptes"][_ici]; e["envois"].append(dict(d, vers=c["login"])); panne = e.get("panne")
    if panne != "rien":
        e["n"] += 1; t = e["n"]
        if d["action"] in (1, 5) and not d.get("position"):
            x = dict(ticket=t, symbol=d["symbol"], type=d["type"], price_open=d["price"], sl=d["sl"], tp=d["tp"], magic=d["magic"], comment=d.get("comment", ""), time_setup=0)
            if d["action"] == 1: c["positions"].append(dict(x, volume=d["volume"], price_current=d["price"], profit=0.0, swap=0.0))
            else: c["ordres"].append(dict(x, volume_current=d["volume"], volume_initial=d["volume"]))
        elif d["action"] == 8: c["ordres"] = [o for o in c["ordres"] if o["ticket"] != d["order"]]
        elif d["action"] == 6:
            for p in c["positions"]:
                if p["ticket"] == d["position"]: p.update(sl=d["sl"], tp=d["tp"])
        elif d["action"] == 1:
            for p in c["positions"]:
                if p["ticket"] == d["position"]: p["volume"] = round(p["volume"] - d["volume"], 2)
            c["positions"] = [p for p in c["positions"] if p["volume"] > 0]
    _ecrire(e)
    if panne == "mort": os._exit(9)
    if panne: return None
    return NT("Res", dict(retcode=10008 if d["action"] == 5 else 10009, order=e["n"], deal=e["n"], price=d.get("price", 0.0), volume=d.get("volume", 0.0), comment="Done"))
'''
ok = ko = 0


def verifie(nom, vrai, detail=""):
    global ok, ko
    ok, ko = ok + bool(vrai), ko + (not vrai)
    print(("  ok   " if vrai else "  RATÉ ") + nom + ("" if vrai else f"   <- {detail}"), flush=True)


def lire_mt5():
    for _ in range(50):
        try:
            return json.loads(etat_mt5.read_text(encoding="utf-8"))
        except Exception:
            time.sleep(.01)


def regler(**k):
    e = lire_mt5(); e.update(k)
    tmp = etat_mt5.with_suffix(".t"); tmp.write_text(json.dumps(e), encoding="utf-8"); os.replace(tmp, etat_mt5)


(T / "faux").mkdir(); (T / "faux" / "MetaTrader5.py").write_text(FAUX, encoding="utf-8")
term = {}
for n in ("demo", "prop"):
    (T / n).mkdir(); term[n] = str(T / n / "terminal64.exe"); Path(term[n]).write_text("")
etat_mt5 = T / "mt5.json"
etat_mt5.write_text(json.dumps({"bid": 1.1, "n": 1000, "envois": [], "comptes": {
    term["demo"].lower(): {"login": DEMO, "mode": 0, "server": "MetaQuotes-Demo", "positions": [], "ordres": []},
    term["prop"].lower(): {"login": PROP, "mode": 0, "server": "FTMO-Server", "positions": [], "ordres": []}}}), encoding="utf-8")
with socket.socket() as s:
    s.bind(("127.0.0.1", 0)); PORT = s.getsockname()[1]
URL = f"http://127.0.0.1:{PORT}"
base = {k: v for k, v in os.environ.items() if not k.startswith(("DESK", "GOOGLE"))}
base.update(PYTHONIOENCODING="utf-8", PYTHONDONTWRITEBYTECODE="1")
for d in ("srv", "pc"):
    (T / d).mkdir()
(T / "srv" / "data").mkdir()
(T / "srv" / "data" / "config.json").write_text(json.dumps({"profils": [{"id": "baptiste"}, {"id": "tim"}], "comptes": [
    {"nom": "Demo", "login": DEMO, "terminal": term["demo"], "profil": "tim"},
    {"nom": "Prop", "login": PROP, "terminal": term["prop"], "profil": "tim"}]}), encoding="utf-8")
(T / "srv" / ".deskv2").mkdir(); (T / "srv" / ".deskv2" / "code_acces.txt").write_text("1234-5678")
acces_ok = hmac.new(b"12345678", b"desk-v2", hashlib.sha256).hexdigest()
# l'agent : copie de agent/ + app/ comme sur le PC, sans la récolte de news ni les bougies
import shutil
A = T / "agent"; shutil.copytree(RACINE / "agent", A); shutil.copytree(RACINE / "app", A / "app", ignore=shutil.ignore_patterns("static", "__pycache__", "*.gz"))
conf = A / "ordres_distance.json"


def ecrire_conf(actif=True, comptes=("demo", "prop")):
    conf.write_text(json.dumps({"actif": actif, "marche": str(T / "marche"), "comptes": [{"nom": n, "login": {"demo": DEMO, "prop": PROP}[n], "terminal": term[n]} for n in comptes]}), encoding="utf-8")


(T / "marche").mkdir()
for n in ("news_hold", "rollover"):
    (T / "marche" / f"{n}.db").write_text("")
plan = T / "plan.json"; plan.write_text('"ok"')      # le bot : vrai branchement, mais c'est le test qui dit OUI ou NON (règles : test_bot.py)
ecrire_conf()
(A / "lance.py").write_text(f"import json, os, time\nos.environ['DESKV2_DATA'] = os.path.join(os.environ['USERPROFILE'], '.deskv2', 'ordres_distance')\n"
    f"from app import annonces, idees\nannonces._cache.update(t=time.time() + 9e8, lu=time.time(), data=[{{'t': 0, 'devise': 'USD', 'titre': 'x', 'impact': 'faible'}}])\n"
    f"idees.verdict_plan = lambda *a, **k: {{'status': json.load(open({str(plan)!r})), 'bad': ['news du test'], 'unknown': [], 'info': []}}\nimport desk_agent as d\nd.news_auto=d.ensure_candles=lambda c:None\nd.auto_import=lambda c,i:None\nd.relay({{'url':{URL!r},'token':'jeton-test'}})\n", encoding="utf-8")
env_pc = {**base, "USERPROFILE": str(T / "pc"), "HOME": str(T / "pc"), "PYTHONPATH": str(T / "faux"), "FAUX_MT5": str(etat_mt5)}
subprocess.run([sys.executable, "-c", "from app import acces; acces.definir_pin('4826','4826')"], cwd=A, env=env_pc, check=True)
journal = {}


def lancer_serveur(distance="1"):
    journal["srv"] = open(T / "serveur.log", "a", encoding="utf-8")
    return subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT), "--log-level", "warning"], cwd=RACINE,
                            env={**base, "USERPROFILE": str(T / "srv"), "HOME": str(T / "srv"), "DESKV2_DATA": str(T / "srv" / "data"),
                                 "DESK_EN_LIGNE": "1", "DESK_ORDRES_DISTANCE": distance, "DESK_AGENT_TOKEN_TIM": "jeton-test"},
                            stdout=journal["srv"], stderr=journal["srv"])


def lancer_agent():
    journal["ag"] = open(T / "agent.log", "a", encoding="utf-8")
    return subprocess.Popen([sys.executable, "lance.py"], cwd=A, env=env_pc, stdout=journal["ag"], stderr=journal["ag"])


jeton = ""


def req(m, u, corps=None, compte="Demo", cle=None, cookie=None, delai=60, **q):
    h = {"Cookie": f"desk_acces={acces_ok}; desk_ordres={jeton if cookie is None else cookie}"}
    if cle:
        h["X-Desk-Cle"] = cle
    contenu = None if corps is None else json.dumps(corps)
    if contenu is not None:
        h["Content-Type"] = "application/json"
    r = httpx.request(m, URL + u, params={"profil": "tim", "compte": compte, **q}, content=contenu, headers=h, timeout=delai)
    try:
        return r.status_code, r.json(), r
    except ValueError:
        return r.status_code, r.text, r


def attendre(f, s=30):
    fin = time.time() + s
    while time.time() < fin:
        try:
            if f():
                return True
        except Exception:
            pass
        time.sleep(.2)
    return False


def pin(code="4826"):
    global jeton
    c, d, r = req("POST", "/api/ordres/deverrouiller", {"pin": code})
    if c == 200:
        brut = r.headers["set-cookie"]; jeton = brut.split("desk_ordres=")[1].split(";")[0]
        return brut
    return d


suivi = lambda cle, **q: httpx.get(URL + "/api/trading/commande", params={"profil": "tim", "cle": cle, **q},
                                   headers={"Cookie": f"desk_acces={acces_ok}"}, timeout=30).json()
branche = lambda: req("GET", "/api/etat")[1].get("ordres_possibles")
envois = lambda: lire_mt5()["envois"]
compte_mt5 = lambda n: lire_mt5()["comptes"][term[n].lower()]
neuve = lambda: uuid.uuid4().hex
LIM = {"symbole": "EURUSD", "sens": "BUY", "type": "limite", "lots": 0.1, "prix": 1.09, "sl": 1.085, "tp": 1.1}
srv = ag = None
try:
    srv = lancer_serveur()
    verifie("le serveur démarre", attendre(lambda: httpx.get(URL + "/healthz", timeout=2).status_code == 200), (T / "serveur.log").read_text(encoding="utf-8")[-800:])
    ag = lancer_agent()
    verifie("l'agent se branche, la démo accepte les ordres", attendre(branche), (T / "agent.log").read_text(encoding="utf-8")[-800:])
    if "ordres" in PARTIES:
        print("Verrous")
        c, d, _ = req("POST", "/api/trading/ouvrir", LIM); verifie("sans PIN : refusé", c == 400 and "PIN" in d["detail"], d)
        verifie("mauvais PIN : refusé", "faux" in str(pin("1111")))
        b = pin(); verifie("bon PIN : cookie sécurisé", "Secure" in b and "HttpOnly" in b, b)
        c, d, _ = req("POST", "/api/trading/ouvrir", LIM, cookie="9999999999.abc"); verifie("jeton inventé : refusé", c == 400, d)
        c, d, _ = req("POST", "/api/trading/ouvrir", LIM, compte="Prop"); verifie("compte prop firm : refusé, même listé sur le PC", c == 400, d)
        c, d, _ = req("POST", "/api/trading/ouvrir", {**LIM, "sl": None}); verifie("sans stop : refusé", c == 400 and "stop" in d["detail"], d)
        c, d, _ = req("POST", "/api/trading/ouvrir", {**LIM, "lots": 1}); verifie("risque 5 % : refusé", c == 400 and "risque max" in d["detail"], d)
        c, d, _ = req("POST", "/api/trading/ouvrir", {**LIM, "sl": float("nan")}); verifie("stop « NaN » : refusé", c in (400, 422), d)
        verifie("rien n'est parti chez le broker", not envois(), envois())
        print("Ordres")
        k = neuve(); c, d, _ = req("POST", "/api/trading/ouvrir", LIM, cle=k); t1 = d.get("ticket")
        verifie("ordre limite placé sur la démo", c == 200 and envois()[-1]["vers"] == DEMO, d)
        c, d, _ = req("POST", "/api/trading/ouvrir", LIM, cle=k); verifie("même clé renvoyée : même ticket, un seul envoi", d.get("ticket") == t1 and len(envois()) == 1, d)
        c, d, _ = req("POST", "/api/trading/ouvrir", {**LIM, "lots": .2}, cle=k); verifie("même clé, autre ordre : refusé", c == 400, d)
        verifie("la lecture suivante voit toujours le bon compte", all(req("GET", "/api/compte", compte=n)[1]["login"] == l for _ in range(5) for n, l in (("Prop", PROP), ("Demo", DEMO)) if req("GET", "/api/trading", compte="Demo")[0] == 200))
        c, d, _ = req("POST", "/api/trading/ouvrir", {**LIM, "type": "marche", "prix": None, "sl": 1.095, "tp": 1.11}); pos = d.get("ticket"); verifie("ordre au marché exécuté", c == 200, d)
        c, d, _ = req("POST", f"/api/trading/{pos}/modifier", {"sl": 1.096, "tp": 1.12}); verifie("stop modifié", c == 200 and compte_mt5("demo")["positions"][0]["sl"] == 1.096, d)
        k = neuve(); [req("POST", f"/api/trading/{pos}/fermer", {"lots": .05}, cle=k) for _ in range(2)]
        verifie("moitié fermée une seule fois malgré 2 demandes", compte_mt5("demo")["positions"][0]["volume"] == .05)
        for i in range(3):
            req("POST", "/api/trading/ouvrir", {**LIM, "sl": 1.0655}); time.sleep(.02)
        c, d, _ = req("POST", "/api/trading/ouvrir", {**LIM, "sl": 1.0655}); verifie("perte du jour > 5 % : refusé", c == 400 and "perte du jour" in d["detail"], d)
        c, d, _ = req("POST", "/api/trading/fermer-tout", {}); verifie("urgence : tout fermé, tout annulé", c == 200 and not compte_mt5("demo")["positions"] + compte_mt5("demo")["ordres"], d)
        print("Annulation auto")
        c, d, _ = req("POST", "/api/trading/ouvrir", {**LIM, "type": "stop", "prix": 1.105, "sl": 1.1, "tp": 1.12, "annul": 1.098}); verifie("ordre stop posé", c == 200, d)
        time.sleep(4); verifie("pas touché : gardé", len(compte_mt5("demo")["ordres"]) == 1)
        srv.kill(); srv.wait(); regler(bid=1.0979)
        verifie("touché, desk en ligne coupé : annulé quand même", attendre(lambda: not compte_mt5("demo")["ordres"], 10)); regler(bid=1.1)
        srv = lancer_serveur(); attendre(branche, 60)
    if "ordres" not in PARTIES:
        pin()
    if "pannes" in PARTIES:
        print("Pannes")
        regler(panne="perdue"); n = len(envois()); c, d, _ = req("POST", "/api/trading/ouvrir", LIM)
        verifie("MT5 ne confirme pas mais l'ordre est passé : retrouvé, pas renvoyé", c == 200 and d.get("retrouve") and len(envois()) == n + 1, d)
        regler(panne="rien"); n = len(envois()); k = neuve(); c, d, _ = req("POST", "/api/trading/ouvrir", LIM, cle=k)
        verifie("MT5 ne confirme pas et rien trouvé : « inconnu », pas renvoyé", c == 504 and len(envois()) == n + 1, d)
        regler(panne=None); req("POST", "/api/trading/ouvrir", LIM, cle=k); verifie("… même si on insiste avec la même clé", len(envois()) == n + 1)
        regler(panne="mort"); n = len(envois()); k = neuve(); c, d, _ = req("POST", "/api/trading/ouvrir", LIM, cle=k); verifie("agent tué pendant l'ordre : « inconnu »", c == 504, d)
        regler(panne=None); ag.wait(); ag = lancer_agent(); attendre(branche)
        d = suivi(k)
        verifie("au retour de l'agent, l'ordre est retrouvé", d.get("etat") == "fait" and len(envois()) == n + 1, d)
        c, d, _ = req("POST", "/api/trading/ouvrir", LIM); verifie("agent relancé : PIN redemandé", c == 400 and "PIN" in d["detail"], d); pin()
        k = neuve()
        verifie("demande jamais arrivée : abandonnée", suivi(k)["etat"] == "inconnu" and suivi(k, abandonner=True)["etat"] == "abandonné")
        n = len(envois()); c, d, _ = req("POST", "/api/trading/ouvrir", LIM, cle=k); verifie("… et refusée si elle arrive plus tard", c == 400 and len(envois()) == n, d)
        req("GET", "/api/compte", compte="Prop"); regler(pause=11); n = len(envois()); c, d, _ = req("POST", "/api/trading/ouvrir", LIM)
        verifie("PC trop lent (11 s) : rien n'est envoyé", c in (400, 504) and len(envois()) == n, d); regler(pause=0)
        ecrire_conf(actif=False); n = len(envois()); c, d, _ = req("POST", "/api/trading/ouvrir", LIM); verifie("coupure sur le PC : refus immédiat", c == 400 and len(envois()) == n, d); ecrire_conf()
    if "pannes" in PARTIES:
        regler(gros=True); t0 = time.time(); c1, x, _r = req("GET", "/api/symboles", compte="Demo"); c2 = req("GET", "/api/compte", compte="Prop")[0]
        verifie("13 087 actifs : la liaison tient, EURUSD trouvé", c1 == 200 and x == ["EURUSD"] and c2 == 200, (c1, str(x)[:200], c2, time.time() - t0)); regler(gros=False)
        regler(coupe=term["demo"].lower()); req("GET", "/api/compte", compte="Demo"); d = []
        for _ in range(3):
            t0 = time.time(); c1, _x1, r1 = req("GET", "/api/compte", compte="Demo"); c2, x, _r = req("GET", "/api/compte", compte="Prop"); d.append(time.time() - t0)
        # MT5 coupé : erreur, ou dernière lecture gardée marquée « non connecté » (Baptiste 29/12)
        hl = __import__("urllib.parse").parse.unquote(r1.headers.get("x-desk-hors-ligne") or "")
        verifie("un MT5 déconnecté ne fige pas les autres comptes", (c1 != 200 or "Demo" in hl) and c2 == 200 and x["login"] == PROP and max(d) < 3, (c1, hl, c2, d)); regler(coupe=None)
    if "bot" in PARTIES:
        print("Bot")
        S = {"symbole": "EURUSD", "sens": "BUY", "type": "limite", "prix": 1.09, "sl": 1.085, "tp": 1.11, "risque_pct": 1}
        plans = lambda: req("GET", "/api/trading/bot")[1]["plans"]
        c, d, _ = req("POST", "/api/trading/bot/armer", S, cookie="faux"); verifie("sans PIN : refusé", c == 400 and "PIN" in d["detail"], d)
        c, d, _ = req("POST", "/api/trading/bot/armer", S, compte="Prop"); verifie("prop firm : refusée", c == 400, d)
        c, d, _ = req("GET", "/api/trading/bot/preparer", symbole="EURUSD", sens="BUY"); verifie("comptes et risque proposés", {x["nom"]: x.get("symbole") for x in d["comptes"]}.get("Demo") == "EURUSD" and d["comptes"][0]["risque_pct"] > 0, d)
        n = len(envois()); k = neuve(); c, d, _ = req("POST", "/api/trading/bot/armer", S, cle=k); pid = d.get("id")
        verifie("confié : ordre posé sur la démo", c == 200 and d["etat"] == "place" and len(envois()) == n + 1 and envois()[-1]["vers"] == DEMO, d)
        c, d, _ = req("POST", "/api/trading/bot/armer", S, cle=k); verifie("même clic reçu 2 fois : un seul ordre", d.get("id") == pid and len(envois()) == n + 1, d)
        srv.kill(); srv.wait(); plan.write_text('"bad"'); verifie("desk en ligne coupé, le plan dit NON : le bot retire l'ordre", attendre(lambda: not compte_mt5("demo")["ordres"], 25))
        ag.kill(); ag.wait(); plan.write_text('"ok"'); srv = lancer_serveur(); ag = lancer_agent()
        verifie("PC redémarré, sans PIN : le bot repose l'ordre", attendre(lambda: compte_mt5("demo")["ordres"], 60), (T / "agent.log").read_text(encoding="utf-8")[-600:])
        attendre(branche, 60); p = plans()[0]; verifie("le desk montre l'histoire", p["etat"] == "place" and len(p["histoire"]) == 4, p)
        pin(); c, d, _ = req("POST", f"/api/trading/bot/{pid}/arreter", {}); verifie("abandonné depuis le desk : ordre retiré", c == 200 and not compte_mt5("demo")["ordres"], d)
        req("POST", "/api/trading/bot/armer", S); req("POST", "/api/trading/fermer-tout", {}); n = len(envois()); time.sleep(12)
        verifie("bouton d'urgence : le bot ne repose rien", plans()[0]["etat"] == "fini" and len(envois()) == n, plans()[0])
    verifie("aucun ordre n'a jamais visé la prop firm", all(x["vers"] == DEMO for x in envois()))
    srv.kill(); srv.wait(); srv = lancer_serveur(distance=""); attendre(lambda: httpx.get(URL + "/healthz", timeout=2).status_code == 200)
    attendre(lambda: req("GET", "/api/compte")[0] == 200, 60); n = len(envois()); c, d, _ = req("POST", "/api/trading/ouvrir", LIM)
    verifie("réglage du serveur éteint : lecture seule comme aujourd'hui", c == 400 and not branche() and len(envois()) == n, d)
    if "page" in PARTIES:                            # pour regarder la page : reste ouvert tant que le fichier « ouvert » existe (15 min max)
        srv.kill(); srv.wait(); srv = lancer_serveur(); (T / "ouvert").write_text("")
        print(f"PAGE {URL}  cookie desk_acces={acces_ok}  arrêt : supprimer {T / 'ouvert'}", flush=True)
        fin = time.time() + 900
        while (T / "ouvert").exists() and time.time() < fin:
            time.sleep(1)
finally:
    for p in (srv, ag):
        if p and p.poll() is None:
            p.kill()
print(f"\n{ok} réussis, {ko} ratés   (journaux : {T})")
sys.exit(1 if ko else 0)
