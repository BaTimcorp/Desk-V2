# -*- coding: utf-8 -*-
"""Bot de gestion (Tim 20/12/2026) : « je colle la position, je choisis les comptes, le bot gère tout le reste ».

Tourne sur le PC de MT5, dans l'agent (agent/ordres_distance.py appelle `passer`). Il n'invente AUCUNE entrée : 1 plan = 1
setup confié par Tim sur 1 compte. Il n'a aucune règle à lui : mêmes calculs que le desk (idees.verdict_plan, idees.timeline).

Ordre en attente : le plan dit NON (news, heure, amplitude, corrélation, nuit, frais) → ordre retiré ; le plan redit OUI →
  ordre remis au même prix, SL, TP, SI le prix n'a touché ni l'entrée, ni le SL, ni le TP entre-temps. Entrée touchée pendant
  l'absence → « à confirmer » (Tim dit OK). SL ou TP touché → setup fini.
Setups corrélés sur un même compte (Tim 22/12) : un seul ordre posé à la fois, celui dont l'entrée est la plus proche ; échange
  seulement si l'écart est net (ECART / RATIO), jamais d'aller-retour. Les garde-fous d'ordres.py ne changent pas.
Position ouverte : à chaque échéance (10 min avant une news, clôture du soir, mercredi 22h, vendredi), UNE décision au prix de
  bascule : tenir ou fermer. Aucune mesure = fermer. Le bot ne déplace jamais le SL ni le TP.

États : attente → envoi → place → position → fini ; a_confirmer. « envoi » est écrit AVANT l'appel à MT5 : après une coupure
on cherche l'ordre par son commentaire, on ne le renvoie jamais tout seul."""
import json
import secrets
import time
from datetime import datetime, timedelta

from . import annonces, calculs, idees, marche, mt5_source, ordres, stockage

PASSE = 10                      # s entre deux passages
STABLE = 3                      # passages OUI d'affilée avant de poser / reposer
FRAIS_MAX = 6                   # passages d'affilée avec des frais trop hauts avant de retirer (un pic de spread ne suffit pas)
ECART, RATIO = 0.15, 0.75       # échange si l'autre est plus proche d'au moins 15 % d'un SL habituel ET au moins 25 % plus près
RETARD = 55                     # min : une échéance manquée (PC coupé) est encore décidée pendant ce délai
CALENDRIER_MAX = 12 * 3600      # calendrier des news plus vieux : on fait comme s'il y avait une news
ACTIFS = ("attente", "envoi", "place", "position", "a_confirmer")
TABLE = """CREATE TABLE IF NOT EXISTS bot_plans(
  id INTEGER PRIMARY KEY AUTOINCREMENT, cree_le TEXT, login INTEGER, compte TEXT, symbole TEXT, sens TEXT, type TEXT,
  prix REAL, sl REAL, tp REAL, annul REAL, risque_pct REAL, etat TEXT, ticket INTEGER, commentaire TEXT,
  raison TEXT DEFAULT '', prochain TEXT DEFAULT '', alerte TEXT DEFAULT '',
  depuis REAL,                       -- s UTC : l'ordre n'est plus (ou pas encore) chez le broker depuis
  ok INTEGER DEFAULT 0, frais INTEGER DEFAULT 0, absent INTEGER DEFAULT 0, pause REAL DEFAULT 0,
  decisions TEXT DEFAULT '{}', histoire TEXT DEFAULT '[]')"""
CLOTURE = idees.time(22, 0)


def _db():
    db = stockage.connexion()
    db.execute(TABLE)
    return db


def plans(login=None, actifs=True, limite=200):
    db = _db()
    try:
        q, a = "SELECT * FROM bot_plans WHERE 1=1", []
        if login is not None:
            q, a = q + " AND login=?", a + [int(login)]
        if actifs:
            q += f" AND etat IN ({','.join(repr(x) for x in ACTIFS)})"
        return [dict(r) for r in db.execute(q + " ORDER BY id DESC LIMIT ?", (*a, limite))]
    finally:
        db.close()


def _maj(p, note=None, **k):
    """Enregistre tout de suite. note = ligne d'histoire visible dans le desk."""
    if note:
        h = json.loads(p["histoire"] or "[]")
        h.append({"le": datetime.now().isoformat(timespec="seconds"), "texte": note})
        k["histoire"] = json.dumps(h[-40:], ensure_ascii=False)
        k.setdefault("raison", note)
    k = {c: v for c, v in k.items() if p.get(c) != v}
    if not k:
        return
    db = _db()
    try:
        with db:
            db.execute(f"UPDATE bot_plans SET {','.join(c + '=?' for c in k)} WHERE id=?", (*k.values(), p["id"]))
    finally:
        db.close()
    p.update(k)


def _sens(p):
    return "short" if p["sens"] == "SELL" else "long"


# ------------------------------------------------------------------ ce que MT5 doit donner aux règles
def contexte(symbole, infos=None):
    """(spread en pips, amplitude du jour en %, positions ouvertes, trades du jour) : pour idees.verdict_plan."""
    auj = idees.maintenant().date()
    i = infos
    if i is None:
        try:
            i = ordres.infos(symbole)
        except Exception:
            i = None
    spread = round((i["ask"] - i["bid"]) / i["pip"], 2) if i and i.get("ask") and i.get("bid") and i.get("pip") else None
    dec = mt5_source.decalage_serveur()
    jour = lambda ts: marche.paris(calculs._utc(ts, dec)).date() == auj
    amp = None
    try:
        b = [x for x in mt5_source.bougies(symbole, "M5", 300) if jour(x["time"])]
        if b and b[0]["open"]:
            amp = round((max(x["high"] for x in b) - min(x["low"] for x in b)) / b[0]["open"] * 100, 3)
    except Exception:
        pass
    sens_ = lambda t: "long" if t == 0 else "short"
    ouvertes = {(annonces.symbole_base(p["symbol"]), sens_(p.get("type"))) for p in mt5_source.positions()}
    prises = {(annonces.symbole_base(d["symbol"]), sens_(d.get("type"))) for d in mt5_source.historique(2)
              if d.get("entry") == 0 and d.get("type") in (0, 1) and d.get("symbol") and jour(d.get("time") or 0)}
    return spread, amp, ouvertes, prises


def calendrier_ok():
    annonces.semaine()
    c = annonces._cache
    return bool(c.get("data")) and time.time() - (c.get("lu") or 0) < CALENDRIER_MAX


def bases_manquantes():
    return [n for n in ("news_hold", "rollover") if marche.base(n) is None]


def _verdict(p):
    """(status, raisons, seulement_frais)."""
    if not calendrier_ok():
        return "bad", ["calendrier des news illisible : prudence"], False
    spread, amp, ouvertes, prises = contexte(p["symbole"])
    v = idees.verdict_plan(p["symbole"], _sens(p), p["prix"], p["sl"], CLOTURE, spread, amp, ouvertes, prises)
    return v["status"], v["bad"] or v["unknown"], bool(v["bad"]) and all(b.startswith("frais ") for b in v["bad"])


def _minute_suivante():
    return (int(time.time()) // 60 + 1) * 60           # la bougie en cours a commencé AVANT : elle ne compte pas


def _touche(p):
    """Depuis que l'ordre n'est plus chez le broker, le prix a-t-il touché le SL, le TP, l'OB d'annulation ou l'entrée ?"""
    i = ordres.infos(p["symbole"])
    if not i.get("bid") or not i.get("ask"):
        raise RuntimeError("pas de prix")
    spread = max(i["ask"] - i["bid"], 0)
    b = mt5_source.bougies_periode(p["symbole"], "M1", int(p["depuis"]) // 60 * 60, int(time.time()) + 60)
    if time.time() - p["depuis"] > 180 and (not b or b[-1]["t"] < time.time() - 600):
        raise RuntimeError("bougies MT5 pas à jour (marché fermé ?) : rien n'est posé")
    bas, haut = min([x["l"] for x in b] + [i["bid"]]), max([x["h"] for x in b] + [i["bid"]])
    if p["sens"] == "BUY":            # achat : entre à l'ask, sort au bid
        if bas <= p["sl"]:
            return "SL"
        if p["tp"] and haut >= p["tp"]:
            return "TP"
        if p["type"] == "stop" and p["annul"] and bas <= p["annul"]:
            return "OB"
        entree = bas + spread <= p["prix"] if p["type"] == "limite" else haut + spread >= p["prix"]
    else:                             # vente : entre au bid, sort à l'ask
        if haut + spread >= p["sl"]:
            return "SL"
        if p["tp"] and bas + spread <= p["tp"]:
            return "TP"
        if p["type"] == "stop" and p["annul"] and haut >= p["annul"]:
            return "OB"
        entree = haut >= p["prix"] if p["type"] == "limite" else bas <= p["prix"]
    return "entrée" if entree else None


# ------------------------------------------------------------------ setups corrélés : le plus proche de son entrée (Tim 22/12)
def _rivaux(p):
    """Setups corrélés du même compte dont l'ordre est chez le broker (ou en cours d'envoi)."""
    ex = idees.expo(p["symbole"], _sens(p))
    return [q for q in plans(p["login"]) if q["id"] != p["id"] and q["etat"] in ("place", "envoi")
            and any(ex.get(c) == v for c, v in idees.expo(q["symbole"], _sens(q)).items())]


def _distance(p):
    """(pips jusqu'à l'entrée, la même chose en « SL habituels » de la paire : compare des paires qui ne bougent pas pareil)."""
    i = ordres.infos(p["symbole"])
    px = i.get("ask") if p["sens"] == "BUY" else i.get("bid")
    if not px:
        raise RuntimeError("pas de prix")
    pips = abs(px - p["prix"]) / i["pip"]
    return pips, pips / idees.SELL_MIN_SL[annonces.symbole_base(p["symbole"])]


def _en_jeu(p):
    """Ce que l'ordre compte dans la perte du jour (comme ordres.journee) : jusqu'au SL, spread compris."""
    o = ordres._d((ordres._appel("orders_get", ticket=p["ticket"]) or (None,))[0]) or {}
    i = ordres.infos(p["symbole"])
    lots = o.get("volume_current") or o.get("volume_initial") or 0
    return ordres._valeur(p["symbole"], abs(p["prix"] - p["sl"]) + max(i["ask"] - i["bid"], 0), lots)


def _retirer(cfg, p, note):
    ordres.annuler(cfg, True, p["ticket"])           # échec (déclenché entre-temps…) = exception : l'autre n'est pas posé
    _maj(p, note, etat="attente", ticket=None, depuis=time.time(), ok=0, frais=0)


def _passe_devant(cfg, p):
    """True = p peut être posé (les corrélés plus loin sont retirés). False = un corrélé garde sa place."""
    rivaux = _rivaux(p)
    if not rivaux:
        return True
    pips, d = _distance(p)
    base = annonces.symbole_base
    for q in rivaux:
        if q["etat"] == "envoi":
            _maj(p, raison=f"En attente : {base(q['symbole'])} est en cours d'envoi")
            return False
        qp, qd = _distance(q)
        if qd - d < ECART or d > RATIO * qd:
            _maj(p, raison=f"En attente : {base(q['symbole'])} (corrélé) garde la place : entrée à {qp:.0f} pips, ici {pips:.0f} (échange si l'écart est net, selon le mouvement habituel de chaque paire)")
            return False
    i = ordres.infos(p["symbole"])                   # avant de retirer l'autre : ce setup passera-t-il la perte du jour ?
    c = ordres.calcul(p["symbole"], p["sens"], p["sl"], p["tp"], p["prix"], p["type"], p["risque_pct"])
    j = ordres.journee(cfg, nouveau=(c.get("risque") or 0) + ordres._valeur(p["symbole"], max(i["ask"] - i["bid"], 0), c["lots"]))
    if j["sans_sl"] or j["total"] - sum(map(_en_jeu, rivaux)) > j["limite"]:
        _maj(p, raison="En attente : perte du jour max, l'échange ne passerait pas")
        return False
    for q in rivaux:
        _retirer(cfg, q, f"Ordre retiré : {base(p['symbole'])} (corrélé) est plus proche de son entrée, à {pips:.0f} pips")
    return True


# ------------------------------------------------------------------ ce que Tim demande
def armer(cfg, symbole, sens, prix, sl, tp=None, annul=None, risque_pct=None, type_="limite"):
    """Confie un setup au bot sur un compte. L'ordre partira au prochain passage où le plan dit OUI."""
    manque = bases_manquantes()
    if manque:
        raise ordres.Refus("Bot : bases du plan absentes sur le PC (" + ", ".join(manque) + ")")
    s = ordres.statut(cfg, True)
    if not s["autorise"]:
        raise ordres.Refus(s["raison"])
    sens, prix, sl = (sens or "").upper(), float(prix or 0), float(sl or 0)
    if sens not in ("BUY", "SELL") or not prix or not sl:
        raise ordres.Refus("Il faut le sens, le prix d'entrée et le stop loss")
    tp = float(tp) if tp else None
    signe = 1 if sens == "BUY" else -1
    if signe * (prix - sl) <= 0 or (tp and signe * (tp - prix) <= 0):
        raise ordres.Refus("SL ou TP du mauvais côté de l'entrée")
    risque_pct = float(risque_pct or 0)
    if not 0 < risque_pct <= ordres.RISQUE_MAX_PROP:
        raise ordres.Refus(f"Risque entre 0 et {ordres.RISQUE_MAX_PROP:g} %")
    if type_ not in ("limite", "stop"):
        raise ordres.Refus("Jamais au marché (plan) : ordre limite ou stop")
    base = annonces.symbole_base(symbole)
    if base not in idees.SELL_MIN_SL:
        raise ordres.Refus("Le bot ne gère que les 28 paires du plan")
    vrai = ordres.trouver_symbole(symbole)
    if not vrai:
        raise ordres.Refus(f"{symbole} introuvable chez ce broker")
    i, note = ordres.infos(vrai), "Confié au bot"
    if sens == "SELL":
        mini = idees.SELL_MIN_SL[base]
        if abs(sl - prix) / i["pip"] < mini - 0.05:
            raise ordres.Refus(f"Petite vente : SL minimum {mini} pips sur {base} (plan)")
        d = idees.SELL_SHIFT.get(base)
        if d:                         # plan : ces 5 ventes sont décalées du spread
            sl, tp = round(sl + d * i["pip"], i["digits"]), round(tp - d * i["pip"], i["digits"]) if tp else None
            note += f" · SL +{d:g} pip et TP −{d:g} pip (spread)"
    px = i["ask"] if sens == "BUY" else i["bid"]
    if not px:
        raise ordres.Refus("Pas de prix pour ce symbole (marché fermé ?)")
    if signe * (px - sl) <= 0 or (tp and signe * (px - tp) >= 0):
        raise ordres.Refus(f"Le prix ({px:g}) a déjà dépassé le SL ou le TP : setup joué")
    if (type_ == "limite") != (signe * (px - prix) > 0):
        raise ordres.Refus(f"Le prix ({px:g}) est de l'autre côté de ton entrée : choisis « {'Stop' if type_ == 'limite' else 'Limite'} »")
    double = [p for p in plans(cfg["login"]) if annonces.symbole_base(p["symbole"]) == base and p["sens"] == sens]
    if double:
        raise ordres.Refus(f"Le bot gère déjà un setup {base} dans ce sens sur ce compte")
    ordres.calcul(vrai, sens, sl, tp, prix, type_, risque_pct)        # risque trop petit, prix incohérents…
    db = _db()
    try:
        with db:
            pid = db.execute("INSERT INTO bot_plans(cree_le,login,compte,symbole,sens,type,prix,sl,tp,annul,risque_pct,etat,depuis,ok) "
                             "VALUES (?,?,?,?,?,?,?,?,?,?,?,'attente',?,?)",
                             (datetime.now().isoformat(timespec="seconds"), int(cfg["login"]), cfg["nom"], vrai, sens, type_, prix, sl, tp,
                              float(annul) if annul and type_ == "stop" else None, risque_pct, _minute_suivante(), STABLE)).lastrowid
    finally:
        db.close()
    p = _un(pid)
    _maj(p, note)
    return p


def _un(pid):
    db = _db()
    try:
        r = db.execute("SELECT * FROM bot_plans WHERE id=?", (int(pid),)).fetchone()
    finally:
        db.close()
    if r is None:
        raise ordres.Refus("Setup introuvable")
    return dict(r)


def confirmer(cfg, pid):
    """« C'est toujours OK » : remis dès que le plan dit OUI. Prix déjà dans la zone → ordre stop à l'entrée (plan)."""
    p = _un(pid)
    if p["login"] != int(cfg["login"]) or p["etat"] != "a_confirmer":
        raise ordres.Refus("Ce setup n'attend pas ta confirmation")
    i = ordres.infos(p["symbole"])
    px = i["ask"] if p["sens"] == "BUY" else i["bid"]
    if not px or (px <= p["sl"] if p["sens"] == "BUY" else px >= p["sl"]):
        raise ordres.Refus("Le prix est au-delà du stop loss : setup terminé")
    type_ = "limite" if (px > p["prix"] if p["sens"] == "BUY" else px < p["prix"]) else "stop"
    _maj(p, f"Confirmé par toi : ordre {type_} à {p['prix']}", etat="attente", type=type_, annul=p["annul"] if type_ == p["type"] else None,
         depuis=_minute_suivante(), ok=STABLE, pause=0, alerte="")
    return p


def arreter(cfg, pid):
    """Ordre en attente : retiré. Position ouverte : elle reste ouverte, le bot ne s'en occupe plus."""
    p = _un(pid)
    if p["login"] != int(cfg["login"]) or p["etat"] not in ACTIFS:
        raise ordres.Refus("Ce setup n'est plus géré par le bot")
    if p["etat"] == "envoi":
        raise ordres.Refus("Ordre en cours d'envoi : réessaie dans quelques secondes")
    if p["etat"] == "place" and ordres._appel("orders_get", ticket=p["ticket"]):
        ordres.annuler(cfg, True, p["ticket"])
    ouverte = p["ticket"] and ordres._appel("positions_get", ticket=p["ticket"])
    _maj(p, "Arrêté par toi" + (" : la position reste ouverte, à toi de la gérer" if ouverte else ""), etat="fini", prochain="")
    return p


def arreter_tout(login):
    """Après le bouton d'urgence : rien ne doit être reposé."""
    for p in plans(login):
        _maj(p, "Arrêté par le bouton d'urgence", etat="fini", prochain="")


# ------------------------------------------------------------------ un passage sur un compte (terminal déjà branché)
def passer(cfg, log=print):
    for p in reversed(plans(cfg["login"])):        # du plus ancien au plus récent
        p = _un(p["id"])                           # un corrélé a pu le retirer pendant ce passage
        if p["etat"] not in ACTIFS:
            continue
        try:
            {"attente": _attente, "a_confirmer": _a_confirmer, "envoi": _envoi, "place": _place, "position": _position}[p["etat"]](cfg, p)
            if p["alerte"] and p["etat"] != "position" and p["pause"] <= time.time():
                _maj(p, alerte="")
        except Exception as e:
            if p["alerte"] != str(e):
                log(f"Bot {p['symbole']} {p['sens']} ({p['compte']}) : {e}")
            _maj(p, alerte=str(e))


def _invalide(p):
    """Setup joué ou mort pendant que l'ordre n'était pas là. True = il n'y a plus rien à poser maintenant."""
    t = _touche(p)
    if t in ("SL", "TP", "OB"):
        _maj(p, {"SL": "Terminé : le prix a touché le SL sans toi", "TP": "Terminé : le prix a touché le TP sans toi",
                 "OB": "Terminé : le prix a traversé l'OB avant le déclenchement"}[t], etat="fini", prochain="")
        return True
    if t == "entrée" and p["etat"] != "a_confirmer":
        _maj(p, "Le prix a touché ton entrée pendant que l'ordre était retiré : dis-moi si c'est toujours OK", etat="a_confirmer")
        return True
    return False


def _a_confirmer(cfg, p):
    _invalide(p)


def _attente(cfg, p):
    if _invalide(p):
        return
    status, raisons, _ = _verdict(p)
    if status != "ok":
        return _maj(p, ok=0, raison="En attente : " + " · ".join(raisons))
    if p["ok"] < STABLE:
        return _maj(p, ok=p["ok"] + 1, raison="Le plan redit OUI, je vérifie que ça tient")
    if p["pause"] > time.time():
        return
    if not _passe_devant(cfg, p):
        return
    com = f"DeskV2b{p['id']}x{secrets.token_hex(3)}"
    _maj(p, etat="envoi", commentaire=com, absent=0)
    garde, ordres.COMMENTAIRE = ordres.COMMENTAIRE, com
    try:
        r = ordres.ouvrir(cfg, True, p["symbole"], p["sens"], p["type"], None, p["risque_pct"], None, p["prix"], p["sl"], p["tp"], p["annul"])
    except ordres.Incertain:
        return                        # reste en « envoi » : cherché au prochain passage
    except ordres.Refus as e:         # refus clair : rien n'est parti ; nouvel essai dans 5 min
        _maj(p, etat="attente", pause=time.time() + 300, raison="Refusé : " + str(e).replace("Prop firm :", "Garde-fou :"))
        raise
    finally:
        ordres.COMMENTAIRE = garde
    _maj(p, f"Ordre {p['type']} posé : {r['lots']:g} lot à {p['prix']:g}", etat="place", ticket=r["ticket"], absent=0, frais=0, ok=0)


def _envoi(cfg, p):
    """Réponse de MT5 perdue (ou PC coupé) pendant l'envoi : on cherche, on ne renvoie pas."""
    for fn, etat in (("orders_get", "place"), ("positions_get", "position")):
        x = next((x for x in map(ordres._d, ordres._appel(fn) or ()) if x.get("comment") == p["commentaire"]), None)
        if x:
            return _maj(p, "Ordre retrouvé dans MT5 après une coupure", etat=etat, ticket=x["ticket"], absent=0)
    if p["absent"] >= 5:
        return _maj(p, "Envoi sans réponse et ordre introuvable : vérifie MT5, puis dis-moi si c'est toujours OK", etat="a_confirmer")
    _maj(p, absent=p["absent"] + 1)


def _place(cfg, p):
    o = ordres._appel("orders_get", ticket=p["ticket"])
    if o is None:
        raise RuntimeError("MT5 ne donne pas les ordres")
    if not o:                         # plus en attente : déclenché, ou retiré par quelqu'un d'autre que le bot
        if ordres._appel("positions_get", ticket=p["ticket"]):
            _maj(p, "Déclenché : position ouverte", etat="position", absent=0)
            return _position(cfg, p)
        if p["absent"] < 2:
            return _maj(p, absent=p["absent"] + 1)
        return _maj(p, "Terminé : ordre retiré hors du bot, ou position déjà sortie", etat="fini", prochain="")
    o = ordres._d(o[0])               # prix / SL / TP changés à la main : le bot suit
    _maj(p, prix=o["price_open"], sl=o.get("sl") or p["sl"], tp=o.get("tp") or None, absent=0)
    status, raisons, que_frais = _verdict(p)
    if status != "bad":               # « unknown » (MT5 muet) : on ne touche à rien
        return _maj(p, frais=0, raison="Ordre en place, le plan dit OUI" if status == "ok" else "Ordre en place, à vérifier : " + ", ".join(raisons))
    if que_frais and p["frais"] < FRAIS_MAX:
        return _maj(p, frais=p["frais"] + 1)
    ordres.annuler(cfg, True, p["ticket"])
    _maj(p, "Ordre retiré : " + " · ".join(raisons), etat="attente", ticket=None, depuis=time.time(), ok=0, frais=0)


LIBELLE = {"news": "news", "night_news": "news pendant la nuit", "rollover": "nuit (rollover)", "forced": "clôture forcée"}


def _position(cfg, p):
    pos = ordres._appel("positions_get", ticket=p["ticket"])
    if pos is None:
        raise RuntimeError("MT5 ne donne pas les positions")
    if not pos:
        if p["absent"] < 2:
            return _maj(p, absent=p["absent"] + 1)
        return _maj(p, "Terminé : position sortie (TP, SL ou à la main)", etat="fini", prochain="")
    pos = ordres._d(pos[0])
    now = idees.maintenant()
    ref = now - timedelta(minutes=RETARD)            # les échéances juste passées restent visibles jusqu'à leur décision
    cal = calendrier_ok()
    i = ordres.infos(p["symbole"])
    tl = idees.timeline(p["symbole"], _sens(p), pos.get("sl") or None, pos["price_current"], idees.news_a_venir(p["symbole"], ref),
                        CLOTURE, ref, i["pip"], i["digits"])
    dec, prochain = json.loads(p["decisions"] or "{}"), ""
    for s in tl["steps"]:
        at = datetime.fromisoformat(s["at"])
        quoi = LIBELLE[s["kind"]]
        if s["kind"] == "news":
            quoi = " + ".join(f"{n['currency']} {n['title']}" for n in s["news"])
        elif s["kind"] == "forced":
            quoi += f" {s['why']}"
        if at > now:
            prochain = f"{at:%d/%m %Hh%M} · {quoi} : " + ("fermer" if s["verdict"] != "tenir" else "tenir") + (
                f" (bascule {s['pivot']:g})" if s.get("pivot") else "")
            break
        cle = f"{s['kind']}|{s['at']}"
        if cle in dec:
            continue
        if s["kind"] == "news" and datetime.fromisoformat(s["event_at"]) <= now:
            dec[cle] = "passée"                       # la news est déjà sortie : fermer maintenant n'a plus de sens
            _maj(p, f"{quoi} : échéance manquée (PC coupé ou MT5 muet)", decisions=json.dumps(dec))
            continue
        if s["verdict"] == "tenir" and (cal or s["kind"] not in ("rollover", "night_news")):
            dec[cle] = "tenir"
            _maj(p, f"{quoi} : je tiens (prix au-delà de {s['pivot']:g})", decisions=json.dumps(dec))
            continue
        pourquoi = "" if s["verdict"] == "fermer" else " (aucune mesure : prudence)" if cal else " (calendrier des news illisible)"
        ordres.fermer(cfg, True, p["ticket"])         # un échec relance au prochain passage : fermer 2 fois est impossible
        return _maj(p, f"Position fermée : {quoi}{pourquoi}", etat="fini", prochain="")
    _maj(p, absent=0, prochain=prochain, alerte="Position sans stop loss" if not pos.get("sl") else "" if cal else "Calendrier des news illisible")
