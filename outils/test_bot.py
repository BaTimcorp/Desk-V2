# -*- coding: utf-8 -*-
"""Test du bot (app/bot.py) : FAUX MT5 et FAUSSE horloge, aucun compte touché. Usage : python outils/test_bot.py (il faut numpy)."""
import collections, json, os, sys, tempfile, time, types
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np

RACINE = Path(__file__).resolve().parent.parent
os.environ["DESKV2_DATA"] = tempfile.mkdtemp(prefix="desk_bot_"); os.environ.pop("DESK_EN_LIGNE", None)
sys.path.insert(0, str(RACINE))
NT = lambda d: collections.namedtuple("X", d)(**d)
DEC = 3600                                     # heures de Paris en hiver = UTC+1 ; serveur = UTC+2
H = {"t": 0.0}                                 # horloge (UTC)
time.time = lambda: H["t"]


class Faux(types.ModuleType):
    __version__ = "faux"


m = Faux("MetaTrader5"); sys.modules["MetaTrader5"] = m
for n, v in dict(M1=1, M5=5, M15=15, M30=30, H1=16385, H4=16388, D1=16408).items(): setattr(m, "TIMEFRAME_" + n, v)
E = {}


def remise():
    E.update(bid=1.1, bids={}, spread=.0001, pos=[], ordres=[], deals=[], envois=[], n=100, px={}, panne=None, muet=False)


def tick_info(s): b = E["bids"].get(s, E["bid"]); return NT(dict(time=int(H["t"]) + 7200, bid=b, ask=round(b + E["spread"], 5)))
def sym(s): return NT(dict(name=s, digits=5, point=1e-5, trade_tick_value=1.0, trade_tick_size=1e-5, volume_min=.01, volume_max=100.0, volume_step=.01,
                           trade_stops_level=0, filling_mode=1, currency_profit="USD", visible=True))
def bars(pas, debut, fin):                     # prix par minute, en heure serveur
    out = []
    for t in range(int(debut) // pas * pas, int(fin) + 1, pas):
        if t - 7200 > H["t"]: break
        v = [x for k, x in E["px"].items() if t <= k + 7200 < t + pas] or [(1.1, 1.1)]
        out.append((t, 1.1, max(x[1] for x in v), min(x[0] for x in v), 1.1, 1, 10, 0))
    return np.array(out, dtype=[("time", "i8"), ("open", "f8"), ("high", "f8"), ("low", "f8"), ("close", "f8"), ("tick_volume", "i8"), ("spread", "i4"), ("real_volume", "i8")])


def send(d):
    E["envois"].append(d)
    if E["panne"] == "rien": return None
    E["n"] += 1; t = E["n"]
    if d["action"] == 5:
        E["ordres"].append(dict(ticket=t, symbol=d["symbol"], type=d["type"], price_open=d["price"], sl=d["sl"], tp=d["tp"], magic=d["magic"], comment=d["comment"], time_setup=0, volume_current=d["volume"], volume_initial=d["volume"]))
    elif d["action"] == 8: E["ordres"] = [o for o in E["ordres"] if o["ticket"] != d["order"]]
    elif d["action"] == 1: E["pos"] = [p for p in E["pos"] if p["ticket"] != d.get("position")]
    if E["panne"] == "perdue": return None
    return NT(dict(retcode=10008 if d["action"] == 5 else 10009, order=t, deal=t, price=d.get("price", 0.0), volume=d.get("volume", 0.0), comment="Done"))


filtre = lambda nom: lambda ticket=None, **k: None if E["muet"] else tuple(NT(x) for x in E[nom] if ticket is None or x["ticket"] == ticket)
for k, f in dict(initialize=lambda *a, **k: True, shutdown=lambda: True, last_error=lambda: (1, "ok"),
                 account_info=lambda: NT(dict(login=111, trade_mode=0, server="MetaQuotes-Demo", company="x", name="t", currency="EUR", balance=10000.0, equity=10000.0, trade_allowed=True)),
                 terminal_info=lambda: NT(dict(connected=True, trade_allowed=True)), symbol_select=lambda s, v=True: True, symbol_info=sym,
                 symbols_get=lambda *a, **k: tuple(sym(s) for s in ("EURUSD", "GBPUSD", "NZDCHF")), symbol_info_tick=tick_info,
                 positions_get=filtre("pos"), orders_get=filtre("ordres"), history_deals_get=lambda *a, **k: tuple(NT(d) for d in E["deals"]), history_orders_get=lambda *a, **k: (),
                 copy_rates_from_pos=lambda s, tf, i, n: bars(tf * 60, H["t"] + 7200 - n * tf * 60, H["t"] + 7200),
                 copy_rates_range=lambda s, tf, a, b: bars(tf * 60, a.timestamp(), b.timestamp()),
                 order_calc_margin=lambda *a, **k: 1.0, order_check=lambda d: NT(dict(retcode=0, comment="Done")), order_send=send).items(): setattr(m, k, f)

from app import annonces, bot, idees, marche, ordres  # noqa: E402
ordres.GARDE_FOUS_DEMO = True
bot.bases_manquantes = lambda: []
annonces.semaine = lambda *a: (annonces._cache["data"], None)      # jamais internet
MECHE, NUIT = {"v": 10.0}, {"v": 10.0}         # coussin requis (pips) : news / rollover
idees._wick = lambda *a: None if MECHE["v"] is None else {"n": 50, "src": "news", "base": "ftmo", "long": (MECHE["v"], 0), "short": (MECHE["v"], 0), "spread": 1}
marche.survive = lambda pair, d, c: {"n": 50, "req85": NUIT["v"], "survival": 90}
C = {"nom": "Demo", "login": 111, "terminal": "x"}
ok = ko = 0


def verifie(nom, vrai, detail=""):
    global ok, ko
    ok, ko = ok + bool(vrai), ko + (not vrai)
    print(("  ok   " if vrai else "  RATÉ ") + nom + ("" if vrai else f"   <- {detail}"), flush=True)


def heure(h, mn=0, jour=12):                   # janvier 2027 : le 12 est un mardi, le 13 mercredi, le 15 vendredi
    H["t"] = datetime(2027, 1, jour, h, mn).timestamp() if False else (datetime(2027, 1, jour, h, mn) - datetime(1970, 1, 1)).total_seconds() - DEC


def news(*l):                                  # (devise, titre, impact, h, mn[, jour])
    ut = lambda h, mn, j=12: int((datetime(2027, 1, j, h, mn) - datetime(1970, 1, 1)).total_seconds() - DEC)
    annonces._cache.update(t=H["t"], lu=H["t"], erreur=None, source="test", data=[{"t": ut(*x[3:]), "devise": x[0], "titre": x[1], "impact": x[2], "source": "FF"} for x in (*l, ("JPY", "Sans rapport", "faible", 10, 0, 20))])


def passe(n=1, s=10):
    for _ in range(n):
        annonces._cache.update(t=H["t"], lu=H["t"])
        bot.passer(C, log=lambda t: None); H["t"] += s


def neuf(h=9, mn=0, jour=12, **k):
    remise(); MECHE["v"] = NUIT["v"] = 10.0
    db = bot._db(); db.execute("DELETE FROM bot_plans"); db.commit(); db.close()
    heure(h, mn, jour); news(*k.pop("cal", ()))
    a = dict(symbole="EURUSD", sens="BUY", prix=1.095, sl=1.092, tp=1.105, risque_pct=1); a.update(k)
    p = bot.armer(C, **a); passe()
    return p["id"]


def declenche(prix=1.095):                     # l'ordre devient une position (même ticket, comme MT5)
    o = E["ordres"].pop(); E["bid"] = prix
    E["pos"].append(dict(ticket=o["ticket"], symbol=o["symbol"], type=o["type"] % 2, price_open=o["price_open"], sl=o["sl"], tp=o["tp"], magic=1, comment=o["comment"],
                         volume=o["volume_current"], price_current=prix, profit=0.0, swap=0.0, time=int(H["t"])))


def cours(v): E["bid"] = v; [p.update(price_current=v) for p in E["pos"]]
def refus(f, mot):
    try: f()
    except ordres.Refus as e: return mot in str(e)
    return False


P = bot._un
poses = lambda: [d for d in E["envois"] if d["action"] == 5]
print("Poser")
i = neuf(); p = P(i)
verifie("plan OUI : ordre posé tout de suite, au bon prix, SL et TP", p["etat"] == "place" and poses()[0]["price"] == 1.095 and poses()[0]["sl"] == 1.092 and poses()[0]["tp"] == 1.105, p)
verifie("lots = 1 % du solde (30 pips)", poses()[0]["volume"] == .33, poses())
passe(5); verifie("rien de plus envoyé ensuite", len(E["envois"]) == 1)
verifie("2e setup identique : refusé", refus(lambda: bot.armer(C, "EURUSD", "BUY", 1.094, 1.091, 1.1, risque_pct=1), "déjà"))
verifie("sans stop : refusé", refus(lambda: bot.armer(C, "GBPUSD", "BUY", 1.094, None, 1.1, risque_pct=1), "stop"))
verifie("risque 3 % : refusé", refus(lambda: bot.armer(C, "GBPUSD", "BUY", 1.094, 1.09, 1.1, risque_pct=3), "Risque"))
verifie("au marché : refusé", refus(lambda: bot.armer(C, "GBPUSD", "BUY", 1.094, 1.09, 1.1, risque_pct=1, type_="marche"), "marché"))
verifie("petite vente : refusée", refus(lambda: bot.armer(C, "GBPUSD", "SELL", 1.105, 1.107, 1.09, risque_pct=1), "Petite vente"))
verifie("prix déjà au TP : refusé", refus(lambda: bot.armer(C, "GBPUSD", "BUY", 1.094, 1.09, 1.1, risque_pct=1), "déjà dépassé"))
verifie("limite du mauvais côté : refusé, conseille Stop", refus(lambda: bot.armer(C, "GBPUSD", "BUY", 1.102, 1.098, 1.11, risque_pct=1), "Stop"))
i = neuf(symbole="NZDCHF", sens="SELL", prix=1.105, sl=1.108, tp=1.095); d = poses()[0]
verifie("vente NZDCHF : SL +1,2 pip, TP −1,2 pip", (d["sl"], d["tp"]) == (1.10812, 1.09488), d)
i = neuf(h=6, mn=30); verifie("avant 7 h : rien de posé", P(i)["etat"] == "attente" and not poses(), P(i))
heure(7, 1); passe(5); verifie("7 h : posé", P(i)["etat"] == "place", P(i))

print("News et ordre en attente")
cpi = (("USD", "CPI m/m", "forte", 14, 30),)
i = neuf(h=11, mn=25, cal=cpi); verifie("plus de 3 h avant le CPI : en place", P(i)["etat"] == "place", P(i))
heure(11, 31); passe(2); verifie("3 h avant : ordre retiré", P(i)["etat"] == "attente" and not E["ordres"] and "CPI" in P(i)["raison"], P(i))
heure(14, 40); passe(5); verifie("10 min après : toujours retiré", P(i)["etat"] == "attente", P(i))
heure(15, 31); passe(2); verifie("1 h après : attend que ça tienne", P(i)["etat"] == "attente"); passe(3)
verifie("puis remis tout seul, même prix, SL, TP", P(i)["etat"] == "place" and len(poses()) == 2 and all(poses()[0][k] == poses()[1][k] for k in ("price", "sl", "tp", "volume")), P(i))
for nom, px, etat, mot in (("TP touché pendant l'absence : fini", (1.1, 1.1051), "fini", "TP"), ("SL touché : fini", (1.0919, 1.1), "fini", "SL"), ("entrée touchée : te demande", (1.0948, 1.1), "a_confirmer", "toujours OK")):
    i = neuf(h=11, mn=25, cal=cpi); heure(11, 31); passe(2); heure(14, 30); E["px"][int(H["t"])] = px
    heure(15, 35); passe(6); verifie(nom, P(i)["etat"] == etat and mot in P(i)["raison"] and len(poses()) == 1, P(i))
bot.confirmer(C, i); passe(2); verifie("« toujours OK » : remis en ordre limite", P(i)["etat"] == "place" and len(poses()) == 2 and poses()[-1]["type"] == 2, (P(i), poses()[-1]))
i = neuf(h=11, mn=25, cal=cpi); heure(11, 31); passe(2); heure(14, 30); E["px"][int(H["t"])] = (1.0940, 1.1); E["bid"] = 1.0940; heure(15, 35); passe(3)
bot.confirmer(C, i); passe(2); verifie("« toujours OK » avec le prix dans la zone : ordre stop", P(i)["etat"] == "place" and poses()[-1]["type"] == 4 and poses()[-1]["price"] == 1.095, (P(i), poses()[-1]))
i = neuf(h=11, mn=25, cal=cpi); heure(11, 31); passe(2); E["bid"] = 1.0915; verifie("prix sous le SL : « toujours OK » refusé", refus(lambda: bot.confirmer(C, i), "confirmation") and (passe(), P(i)["etat"])[1] == "fini", P(i))

print("Autres retraits")
i = neuf(h=19, mn=55); heure(20, 0); passe(2); verifie("20 h : retiré", P(i)["etat"] == "attente", P(i))
heure(7, 1, 13); passe(5); verifie("lendemain 7 h, rien touché : remis", P(i)["etat"] == "place", P(i))
i = neuf(h=16, mn=55, jour=13); heure(17, 0, 13); passe(2); verifie("mercredi 17 h : retiré", P(i)["etat"] == "attente", P(i))
i = neuf(); E["px"][int(H["t"])] = (1.0965, 1.1045); passe(2); verifie("amplitude 0,7 % : retiré pour la journée", P(i)["etat"] == "attente" and "amplitude" in P(i)["raison"], P(i))
i = neuf(); E["pos"].append(dict(ticket=5, symbol="GBPUSD", type=0, price_open=1.1, sl=1.09, tp=1.2, magic=0, comment="", volume=.1, price_current=1.1, profit=0.0, swap=0.0, time=0)); passe(2)
verifie("position corrélée ouverte : retiré", P(i)["etat"] == "attente" and "corrélée" in P(i)["raison"], P(i))
i = neuf(); E["spread"] = .0008; passe(3); verifie("spread qui saute 30 s : gardé", P(i)["etat"] == "place", P(i)); passe(6); verifie("spread qui reste large : retiré", P(i)["etat"] == "attente", P(i))
i = neuf(h=18, mn=55); heure(19, 1); passe(2); verifie("19 h, rollover tenable pour ce SL : en place", P(i)["etat"] == "place", P(i))
i = neuf(h=18, mn=55); NUIT["v"] = 200.0; heure(19, 1); passe(2); verifie("3 h avant un rollover trop dangereux : retiré", P(i)["etat"] == "attente" and "rollover" in P(i)["raison"], P(i))
cl2 = (("USD", "Unemployment Claims", "moyenne", 14, 30),)
i = neuf(h=11, mn=25, cal=cl2); heure(11, 31); passe(2); verifie("news moyenne que le SL encaisse : en place", P(i)["etat"] == "place", P(i))
i = neuf(h=11, mn=25, cal=cl2); MECHE["v"] = 200.0; heure(11, 31); passe(2); verifie("3 h avant une news qui forcerait à fermer : retiré", P(i)["etat"] == "attente" and "Claims" in P(i)["raison"], P(i))
rouge = (("USD", "Retail Sales", "forte", 14, 30),)
i = neuf(h=13, cal=rouge); heure(14, 0); passe(2); a = P(i)["etat"]; heure(14, 31); passe(2); b = P(i)["etat"]; heure(15, 31); passe(5)
verifie("news rouge : en place avant, retiré 1 h après, puis remis", (a, b, P(i)["etat"]) == ("place", "attente", "place"), (a, b, P(i)))
print("Setups corrélés : le plus proche")
def paire(prix2, **k):                         # EURUSD achat 1.095 (50 pips) posé, puis GBPUSD achat
    i = neuf(**k); j = bot.armer(C, "GBPUSD", "BUY", prix2, round(prix2 - .003, 5), 1.12, risque_pct=k.get("risque_pct", 1))["id"]; passe()
    return i, j, lambda: (P(i)["etat"], P(j)["etat"])
i, j, et = paire(1.094); verifie("le 2e est plus loin : il attend", et() == ("place", "attente") and "garde la place" in P(j)["raison"] and len(poses()) == 1, P(j))
EG = bot.idees.SELL_MIN_SL["GBPUSD"] / bot.idees.SELL_MIN_SL["EURUSD"]     # même distance, rapportée au mouvement habituel de chaque paire
i, j, et = paire(round(1.1 - .0045 * EG, 5)); n = len(E["envois"]); passe(30); verifie("presque au même niveau : aucun échange en 5 min", et() == ("place", "attente") and len(E["envois"]) == n, (et(), E["envois"][n:]))
i, j, et = paire(1.098, risque_pct=2.5); verifie("le 2e nettement plus proche, 2,5 % chacun : échange, un seul ordre", et() == ("attente", "place") and len(E["ordres"]) == 1 and E["ordres"][0]["symbol"] == "GBPUSD", (P(i), P(j)))
n = len(E["envois"]); passe(30); verifie("après l'échange : stable", et() == ("attente", "place") and len(E["envois"]) == n, et())
E["bids"] = {"EURUSD": 1.0956, "GBPUSD": 1.1010}; passe(6); verifie("l'autre se rapproche nettement : échange retour", et() == ("place", "attente") and len(E["ordres"]) == 1 and E["ordres"][0]["symbol"] == "EURUSD", (P(i), P(j)))
n = len(E["envois"])
for k in range(40): E["bids"] = {"EURUSD": 1.0965 + .00015 * (k % 2), "GBPUSD": 1.098 + .0015 * EG - .00015 * (k % 2)}; passe()
verifie("prix qui oscillent autour de l'égalité : 0 échange", len(E["envois"]) == n, E["envois"][n:])
E["bids"] = {"GBPUSD": 1.1}; declenche(); passe(4); verifie("le posé se déclenche : l'autre bloqué pour la journée", et() == ("position", "attente") and "corrélée" in P(j)["raison"], P(j))
i, j, et = paire(1.094); i2 = E["ordres"].pop()["ticket"]; E["pos"].append(dict(ticket=i2, symbol="EURUSD", type=0, price_open=1.095, sl=1.092, tp=1.105, magic=1, comment="", volume=.3, price_current=1.095, profit=0.0, swap=0.0, time=int(H["t"])))
E["bids"] = {"GBPUSD": 1.0942}; passe(4); verifie("déclenché juste avant l'échange : le 2e n'est jamais posé", et() == ("position", "attente") and len(poses()) == 1, (et(), poses()))
i, j, et = paire(1.094); n = len(E["envois"])
for k in range(60): E["bids"] = {"EURUSD": 1.0965 + .0003 * (k % 2), "GBPUSD": 1.094 + .0015 * EG - .0003 * (k % 2)}; passe()
verifie("gros va-et-vient (6 pips) pendant 10 min : 1 échange au plus", len(E["envois"]) - n <= 2 and len(E["ordres"]) == 1, E["envois"][n:]); E["bids"] = {}
i = neuf(); j = bot.armer(C, "GBPUSD", "SELL", 1.106, 1.112, 1.09, risque_pct=1)["id"]; passe(2); verifie("sens opposé (pas corrélé) : les 2 posés", (P(i)["etat"], P(j)["etat"]) == ("place", "place"), (P(i), P(j)))
i, j, et = paire(1.098, h=6, mn=50); passe(3); verifie("avant 7 h : rien", not poses()); heure(7, 1); passe(6); verifie("à 7 h : un seul ordre, le plus proche", et() == ("attente", "place") and len(E["ordres"]) == 1, (et(), P(i), P(j)))
E["bids"] = {}
i = neuf(); annonces._cache["data"] = []; bot.passer(C, log=lambda t: None); verifie("calendrier illisible : retiré", P(i)["etat"] == "attente", P(i))

print("Position ouverte")
cl = (("USD", "Unemployment Claims", "moyenne", 14, 30),)
i = neuf(cal=cl); declenche(); passe(); verifie("déclenché : suivi, prochaine décision affichée", P(i)["etat"] == "position" and "14h20" in P(i)["prochain"], P(i))
cours(1.0925); heure(14, 19); passe(); verifie("11 min avant la news : pas encore", E["pos"], P(i))
heure(14, 20); passe(); verifie("10 min avant, coussin 5 < 10 pips : fermée", not E["pos"] and P(i)["etat"] == "fini" and "Claims" in P(i)["raison"], P(i))
i = neuf(cal=cl); declenche(); cours(1.097); heure(14, 20); passe(3); verifie("coussin 50 pips : tenue, SL et TP intacts", E["pos"] and P(i)["etat"] == "position" and not [d for d in E["envois"] if d["action"] == 6], P(i))
cours(1.0925); passe(3); verifie("décision prise une seule fois", E["pos"])
i = neuf(cal=cl); declenche(); cours(1.099); MECHE["v"] = None; heure(14, 20); passe(); verifie("news jamais mesurée : fermée", not E["pos"], P(i))
i = neuf(); declenche(); cours(1.0925); heure(22, 0); passe(); verifie("22 h, coussin trop petit : fermée", not E["pos"], P(i))
i = neuf(); declenche(); cours(1.099); heure(22, 0); passe(); verifie("22 h, gros coussin : tenue la nuit", E["pos"] and "je tiens" in P(i)["histoire"], P(i))
nuit = (("USD", "Discours", "faible", 3, 0, 13),)
i = neuf(cal=nuit); declenche(); cours(1.104); heure(22, 0); passe(); verifie("news dans la nuit, coussin suffisant : tenue", E["pos"] and "je tiens" in P(i)["histoire"], P(i))
i = neuf(cal=nuit); declenche(); cours(1.104); MECHE["v"] = 200.0; heure(22, 0); passe(); verifie("news dans la nuit, mèche plus grande que le coussin : fermée à 22 h", not E["pos"], P(i))
i = neuf(cal=nuit); declenche(); cours(1.104); NUIT["v"] = 200.0; heure(22, 0); passe(); verifie("news dans la nuit, rollover plus grand que le coussin : fermée", not E["pos"], P(i))
i = neuf(cal=nuit); declenche(); cours(1.104); MECHE["v"] = None; heure(22, 0); passe(); verifie("news de nuit jamais mesurée : fermée", not E["pos"], P(i))
i = neuf(jour=13); declenche(); cours(1.104); heure(21, 59, 13); passe(); a = bool(E["pos"]); heure(22, 0, 13); passe(); verifie("mercredi : ouverte à 21h59, fermée à 22 h même avec un gros coussin", a and not E["pos"], P(i))
i = neuf(jour=15); declenche(); cours(1.104); heure(22, 0, 15); passe(); verifie("vendredi 22 h : fermée", not E["pos"], P(i))
i = neuf(); declenche(); E["pos"].clear(); passe(4); verifie("sortie au TP ou au SL : terminé", P(i)["etat"] == "fini", P(i))

print("Pannes et arrêts")
remise(); i = neuf(h=6, mn=50); heure(7, 1); E["panne"] = "perdue"; passe(4); verifie("réponse perdue : état « envoi »", P(i)["etat"] == "envoi", P(i)); E["panne"] = None; passe(3)
verifie("retrouvé, jamais renvoyé", P(i)["etat"] == "place" and len(poses()) == 1, P(i))
i = neuf(h=6, mn=50); heure(7, 1); E["panne"] = "rien"; passe(4); E["panne"] = None; passe(8); verifie("introuvable : te demande, pas de renvoi", P(i)["etat"] == "a_confirmer" and len(poses()) == 1, P(i))
i = neuf(); E["muet"] = True; passe(6); E["muet"] = False; passe(); verifie("MT5 muet 1 min : rien perdu, rien envoyé", P(i)["etat"] == "place" and len(E["envois"]) == 1, P(i))
i = neuf(cal=cl); declenche(); cours(1.0925); passe(); heure(14, 27); passe(); verifie("PC de retour 3 min avant la news : fermée quand même", not E["pos"], P(i))
i = neuf(cal=cl); declenche(); cours(1.0925); passe(); heure(14, 40); passe(); verifie("de retour après la news : pas fermée en panique, c'est noté", E["pos"] and "manquée" in P(i)["histoire"], P(i))
i = neuf(); bot.arreter(C, i); passe(3); verifie("abandonné : ordre retiré, jamais reposé", not E["ordres"] and P(i)["etat"] == "fini" and len(poses()) == 1, P(i))
i = neuf(); declenche(); passe(); bot.arreter(C, i); heure(22, 0); passe(2); verifie("bot arrêté sur une position : elle reste ouverte", E["pos"] and P(i)["etat"] == "fini", P(i))
i = neuf(); bot.arreter_tout(111); E["ordres"].clear(); passe(5); verifie("bouton d'urgence : rien n'est reposé", len(poses()) == 1)
print(f"\n{ok} réussis, {ko} ratés"); sys.exit(1 if ko else 0)
