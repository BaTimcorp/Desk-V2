# -*- coding: utf-8 -*-
"""Passage d'ordres MT5 — compte DÉMO, et PROP FIRM cochée dans les réglages (accord de Tim ET Baptiste, 09/12/2026).

Règles, vérifiées à CHAQUE ordre :
1. Par défaut tout compte est en LECTURE SEULE. Les ordres s'activent appareil par appareil avec le
   code PIN (clic sur « Lecture seule » en bas à gauche) : voir acces.py (jeton « desk_ordres »).
2. Compte démo (account_info().trade_mode == DEMO), OU prop firm (reconnue au serveur / à la société, ou
   "propfirm": true dans config.json) dont la case « Autoriser les ordres » est cochée dans Paramètres ›
   Réglages des comptes (`ordres_propfirm`). Prop firm non cochée = lecture seule. Compte réel d'un broker
   classique = JAMAIS.
3. Garde-fous PROP FIRM (Tim + Baptiste 09/12) : stop loss obligatoire (à l'ouverture et à la modification),
   risque max 2,5 % de la balance par trade, perte du jour max 5 % (ou moins si le réglage du compte est plus
   bas) EN COMPTANT LE SPREAD : perte déjà faite depuis minuit (Paris) + ce que coûteraient toutes les
   positions et ordres en attente s'ils touchaient leur SL + le nouveau trade (spread compris) ; bouton
   d'urgence « Tout fermer » = positions fermées + ordres en attente annulés.
Le desk en ligne n'envoie jamais d'ordre lui-même (_appel). Ordres à distance (relais_ordres.py, démo seulement) : il
transmet la demande à l'agent du PC, qui exécute CE fichier sur le PC, avec ses propres contrôles (agent/ordres_distance.py).

mt5_source.py reste en lecture seule : les 4 fonctions d'ordre ne sont appelables que d'ici.
Chaque ordre (accepté ou refusé) est noté dans la table « ordres » (desk.db).
"""
import json
import math
import time
from datetime import datetime
from pathlib import Path

from . import annonces, mt5_source, stockage

ORDRES_MT5 = {"order_check", "order_send", "order_calc_margin", "order_calc_profit"}
MAGIC = 26112000                 # repère des ordres passés par le desk V2
COMMENTAIRE = "DeskV2"           # sans espace : les MT5 récents refusent certains commentaires (10013)
DEVIATION = 20                   # glissement accepté (points) sur un ordre au marché
DEMO, CONCOURS, REEL = 0, 1, 2   # account_info().trade_mode
OK = {10008, 10009, 10010}       # placé, exécuté, exécuté en partie

RETCODES = {
    10004: "Requote : le prix a bougé, réessaie", 10006: "Ordre rejeté par le broker",
    10007: "Ordre annulé", 10011: "Erreur de traitement chez le broker", 10012: "Délai dépassé",
    10013: "Requête invalide", 10014: "Volume (lots) invalide", 10015: "Prix invalide",
    10016: "Stop loss / take profit invalides (trop près du prix ?)", 10017: "Trading désactivé sur ce compte",
    10018: "Marché fermé", 10019: "Pas assez d'argent (marge)", 10020: "Les prix ont changé",
    10021: "Pas de prix pour ce symbole", 10022: "Date d'expiration invalide", 10023: "L'ordre a changé d'état",
    10024: "Trop de requêtes", 10025: "Aucun changement (SL/TP identiques)",
    10026: "Trading automatique désactivé par le serveur",
    10027: "Active le bouton « Algo Trading » dans MetaTrader 5 (barre du haut)",
    10028: "Ordre verrouillé", 10029: "Ordre ou position gelé (trop près du prix)",
    10030: "Mode de remplissage refusé par le broker", 10031: "MT5 n'est pas connecté au broker",
    10033: "Trop d'ordres en attente", 10034: "Volume maximum atteint sur ce symbole",
    10035: "Type d'ordre refusé", 10036: "Position déjà fermée", 10038: "Volume de clôture trop grand",
    10040: "Trop de positions ouvertes", 10044: "Ce symbole n'accepte que la clôture",
}
TYPES = {("BUY", "marche"): 0, ("SELL", "marche"): 1, ("BUY", "limite"): 2, ("SELL", "limite"): 3,
         ("BUY", "stop"): 4, ("SELL", "stop"): 5}
NOM_TYPE = {0: "BUY", 1: "SELL", 2: "BUY LIMIT", 3: "SELL LIMIT", 4: "BUY STOP", 5: "SELL STOP",
            6: "BUY STOP LIMIT", 7: "SELL STOP LIMIT"}


# noms de prop firms (serveur MT5, société, nom du compte), comparés en lettres et chiffres seulement
PROPFIRMS = ("FTMO", "FUNDEDNEXT", "5ERS", "FIVEPERCENT", "E8MARKETS", "E8FUNDING", "FUNDINGPIPS", "MYFUNDEDFX",
             "ALPHACAPITAL", "FUNDINGTRADERS", "BLUEGUARDIAN", "AQUAFUNDED", "TOPSTEP", "FXIFY", "GOATFUNDED",
             "INSTANTFUNDING", "SURGETRADER", "CITYTRADERS", "FORTRADERS", "AUDACITY", "LARKFUNDING", "MAVEN",
             "BRIGHTFUNDED", "FUNDED", "PROPFIRM", "PROPTRADING", "CHALLENGE", "EVALUATION")


def propfirm(info, compte_cfg=None):
    """Nom de la prop firm reconnue (ou None). "propfirm": true dans config.json la déclare prop firm (garde-fous prop)."""
    if compte_cfg and compte_cfg.get("propfirm"):
        return compte_cfg.get("nom") or "prop firm (config.json)"
    texte = "".join(ch for ch in " ".join(str(info.get(k) or "") for k in ("server", "company", "name")).upper()
                    if ch.isalnum())
    return next((n for n in PROPFIRMS if n in texte), None)


class Refus(Exception):
    """Ordre refusé (règle du desk ou réponse du broker) : message lisible pour l'écran."""


class Incertain(Refus):
    """Ordre peut-être passé : MT5 n'a pas confirmé. Ne JAMAIS le renvoyer sans vérifier."""


GARDE_FOUS_DEMO = False          # agent (ordres à distance) : mêmes garde-fous que les prop firms sur la démo
AVANT_ENVOI = None               # agent : (action, demande) -> dernier contrôle juste avant order_send (lève Refus)

# garde-fous prop firm (accord de Tim ET Baptiste, 09/12/2026)
RISQUE_MAX_PROP = 2.5            # % de la balance par trade
PERTE_JOUR_PROP = 5.0            # % par jour, spread compris (plafond : le réglage du compte peut être plus bas)
REGLAGES = None                  # main.py : compte_cfg -> réglages du compte (Paramètres), dont « ordres_propfirm »


def _reglages(compte_cfg):
    try:
        return (REGLAGES(compte_cfg) if (REGLAGES and compte_cfg) else {}) or {}
    except Exception:
        return {}


def _appel(nom, *a, **k):
    if nom in ("order_send", "order_check") and stockage.EN_LIGNE:
        raise Refus("Ordres impossibles depuis le desk en ligne : passe l'ordre depuis le desk du PC (lancer.bat)")
    if nom not in ORDRES_MT5 and nom not in mt5_source.AUTORISE:
        raise PermissionError(f"Fonction MT5 non prévue : {nom}")
    if mt5_source.mt5 is None:
        raise RuntimeError("Librairie MetaTrader5 absente (Windows + MT5 nécessaires)")
    return getattr(mt5_source.mt5, nom)(*a, **k)


_FORME = {}


def _requete(nom, demande):
    """order_check / order_send selon la version de la librairie MetaTrader5 installée.
    Formes essayées : order_send(demande) (classique), order_send(**demande) (champs nommés, versions
    récentes qui répondent « Unnamed arguments not allowed »), order_send(request=demande).
    Une réponse 10013 « requête invalide » sous une forme non classique peut venir d'une demande mal
    transmise : on essaie alors la forme suivante (10013 = rien n'a été envoyé, donc pas de doublon).
    La forme qui marche est retenue. Chaque essai raté est noté dans journal_ordres.txt (sur le Drive)."""
    essais = (("positionnel", lambda: _appel(nom, demande)),
              ("champs nommés", lambda: _appel(nom, **demande)),
              ("request=", lambda: _appel(nom, request=demande)))
    debut = _FORME.get(nom, 0)                       # forme qui a marché la dernière fois
    garde = None
    for i, (forme, f) in list(enumerate(essais))[debut:] + list(enumerate(essais))[:debut]:
        try:
            r = f()
            erreur = None if r is not None else _appel("last_error")
        except TypeError as e:                       # la librairie refuse cette forme d'appel
            r, erreur = None, (-2, f"TypeError: {e}")
        if r is not None:
            rd = _d(r) or {}
            if rd.get("retcode") == 10013 and forme != "positionnel":
                _trace(f"{nom} ({forme}) -> 10013 « {rd.get('comment')} » : essai de la forme suivante")
                garde = garde or r
                continue
            if _FORME.get(nom, 0) != i:
                _trace(f"{nom} OK sous la forme « {forme} » (retenue pour la suite)")
            _FORME[nom] = i
            return r
        _trace(f"{nom} ({forme}) -> None, last_error={erreur}, demande={demande}")
        if not (isinstance(erreur, tuple) and erreur and erreur[0] == -2):
            break                                     # autre erreur que « mauvaise forme » : inutile d'insister
    return garde


def _trace(texte):
    """Journal texte des ordres ratés, dans le dossier du desk (synchronisé : Claude peut le lire)."""
    try:
        version = getattr(mt5_source.mt5, "__version__", "?")
        f = Path(__file__).resolve().parent.parent / "journal_ordres.txt"
        with open(f, "a", encoding="utf-8") as fh:
            fh.write(f"{datetime.now().isoformat(timespec='seconds')} [MetaTrader5 {version}] {texte}\n")
    except OSError:
        pass


def _d(o):
    return o._asdict() if o is not None and hasattr(o, "_asdict") else o


# ------------------------------------------------------------------ garde-fou : démo seulement
def statut(compte_cfg=None, debloque=False):
    """Le desk peut-il passer des ordres sur le compte connecté ?
    autorise = le compte le permet (démo, pas une prop firm) ; actif = autorise ET PIN donné sur cet appareil."""
    info, term = _d(_appel("account_info")), _d(_appel("terminal_info"))
    if not info:
        return {"autorise": False, "raison": "MT5 ne renvoie pas le compte (terminal déconnecté ?)"}
    mode = info.get("trade_mode")
    nom = {DEMO: "démo", CONCOURS: "concours", REEL: "réel"}.get(mode, "inconnu")
    out = {"login": info.get("login"), "serveur": info.get("server"), "devise": info.get("currency"),
           "type_compte": nom, "demo": mode == DEMO,
           "algo_trading": bool((term or {}).get("trade_allowed", True)),
           "trading_compte": bool(info.get("trade_allowed", True))}
    pf = propfirm(info, compte_cfg)
    out["propfirm"] = pf
    regl = _reglages(compte_cfg)
    out["regles_propfirm"] = (bool(pf) and bool(regl.get("ordres_propfirm"))) or (GARDE_FOUS_DEMO and not pf and mode == DEMO)
    out["risque_defaut_pct"] = regl.get("risque_defaut_pct")
    if out["regles_propfirm"]:
        out["risque_max_pct"] = RISQUE_MAX_PROP
        out["perte_jour_max_pct"] = _pct_jour(regl)
    if pf and not out["regles_propfirm"]:
        raison = (f"Prop firm ({pf}) : lecture seule. Pour y passer des ordres, coche « Autoriser les ordres » "
                  "dans Paramètres › Réglages des comptes")
    elif not pf and mode != DEMO:
        raison = f"Compte {nom} : les ordres ne sont autorisés que sur un compte démo (règle du desk)"
    elif compte_cfg is not None and compte_cfg.get("ordres") is False:
        raison = "Ordres coupés pour ce compte dans config.json (\"ordres\": false)"
    elif not out["trading_compte"]:
        raison = "Le broker n'autorise pas le trading sur ce compte"
    else:
        raison = ""
    out.update(autorise=not raison, raison=raison, debloque=bool(debloque), actif=not raison and bool(debloque))
    return out


def _pct_jour(regl):
    try:
        v = float(regl.get("perte_jour_pct") or PERTE_JOUR_PROP)
    except (TypeError, ValueError):
        v = PERTE_JOUR_PROP
    return min(PERTE_JOUR_PROP, v) if v > 0 else PERTE_JOUR_PROP


def _valeur(symbole, distance, lots):
    """Argent perdu pour `distance` (en prix) sur `lots`."""
    i = infos(symbole)
    return abs(distance) / i["tick_taille"] * i["tick_valeur"] * lots if i["tick_taille"] else 0.0


def _debut_jour_serveur():
    """Minuit de Paris aujourd'hui, en secondes « heure serveur » (repère des deals MT5)."""
    import time as _t
    from datetime import timedelta, timezone
    from . import marche
    maintenant = _t.time()
    p = marche.paris(maintenant)
    minuit_utc = maintenant - (p - p.replace(hour=0, minute=0, second=0, microsecond=0)).total_seconds()
    return minuit_utc + mt5_source.decalage_a(minuit_utc) * 3600, timedelta, timezone


_CAPITAL = {}                    # login -> (lu à, premier dépôt)


def _capital_depart():
    """Premier dépôt du compte (deals BALANCE), gardé 1 h : base des limites FTMO (% du capital de départ)."""
    import time as _t
    from datetime import datetime as _dt, timedelta
    from . import calculs
    login = (_d(_appel("account_info")) or {}).get("login")
    m = _CAPITAL.get(login)
    if m and _t.time() - m[0] < 3600:
        return m[1]
    try:
        deals = [_d(d) for d in (_appel("history_deals_get", _dt(2015, 1, 1), _dt.now() + timedelta(days=2)) or ())]
        premier = calculs.depots(deals)[1]
    except Exception:
        premier = None
    _CAPITAL[login] = (_t.time(), premier)
    return premier


def journee(compte_cfg, remplacer=None, nouveau=0.0):
    """Perte du jour « au pire » d'un compte prop firm, spread compris :
    perte déjà faite depuis minuit (Paris) = balance du début de journée − equity (flottant au prix de clôture)
    + ce que coûteraient encore les positions et ordres en attente s'ils touchaient leur SL
    + `nouveau` (le trade qu'on veut ouvrir). remplacer = {ticket: (sl, prix)} pour tester une modification."""
    from datetime import datetime as _dt
    info = _d(_appel("account_info")) or {}
    balance, equity = float(info.get("balance") or 0), float(info.get("equity") or info.get("balance") or 0)
    debut_srv, timedelta, timezone = _debut_jour_serveur()
    deals = _appel("history_deals_get", _dt.fromtimestamp(debut_srv - 86400, timezone.utc),
                   _dt.fromtimestamp(debut_srv + 3 * 86400, timezone.utc)) or ()
    fait = 0.0
    for d in deals:
        d = _d(d)
        if d.get("type") in (0, 1) and (d.get("time") or 0) >= debut_srv:
            fait += sum(float(d.get(k) or 0) for k in ("profit", "commission", "swap", "fee"))
    debut_bal = balance - fait
    base = debut_bal                                   # FTMO : % du capital de départ → le plus petit des deux
    cap = (compte_cfg or {}).get("capital_initial") or _capital_depart()
    if cap:
        base = min(base, float(cap))
    pct = _pct_jour(_reglages(compte_cfg))
    remplacer = remplacer or {}
    ouvert, sans_sl = 0.0, []
    for p in _appel("positions_get") or ():
        p = _d(p)
        sl, _ = remplacer.get(p["ticket"], (p.get("sl"), None))
        if not sl:
            sans_sl.append(f"{p['symbol']} #{p['ticket']}")
            continue
        achat = p["type"] == 0
        reste = (p["price_current"] - sl) if achat else (sl - p["price_current"])   # prix de clôture : spread compris
        if reste > 0:
            ouvert += _valeur(p["symbol"], reste, p["volume"])
    for o in _appel("orders_get") or ():
        o = _d(o)
        sl, px = remplacer.get(o["ticket"], (o.get("sl"), o.get("price_open")))
        if not sl:
            sans_sl.append(f"{o['symbol']} #{o['ticket']} (en attente)")
            continue
        i = infos(o["symbol"])
        spread = (i["ask"] or 0) - (i["bid"] or 0)
        lots = o.get("volume_current") or o.get("volume_initial") or 0
        ouvert += _valeur(o["symbol"], abs((px or o["price_open"]) - sl) + max(spread, 0), lots)
    deja = max(0.0, debut_bal - equity)
    return {"limite": round(base * pct / 100, 2), "pct": pct, "base": round(base, 2), "deja": round(deja, 2),
            "ouvert": round(ouvert, 2), "nouveau": round(nouveau, 2), "total": round(deja + ouvert + nouveau, 2),
            "sans_sl": sans_sl, "devise": info.get("currency") or ""}


def _controle_jour(compte_cfg, remplacer=None, nouveau=0.0):
    j = journee(compte_cfg, remplacer, nouveau)
    if j["sans_sl"]:
        raise Refus("Prop firm : stop obligatoire. Sans SL, impossible de garantir la perte du jour : "
                    + ", ".join(j["sans_sl"]) + " (mets un SL d'abord)")
    if j["total"] > j["limite"] + 0.01:
        raise Refus(f"Prop firm : perte du jour max {j['pct']:g} % dépassée si tout touchait le SL "
                    f"({j['total']:.2f} {j['devise']} > {j['limite']:.2f}) : déjà perdu {j['deja']:.2f}, "
                    f"en cours jusqu'aux SL {j['ouvert']:.2f}, ce trade {j['nouveau']:.2f} (spread compris)")
    return j


def _garde(compte_cfg, debloque):
    s = statut(compte_cfg, debloque)
    if not s["autorise"]:
        raise Refus(s["raison"])
    if not debloque:
        raise Refus("Lecture seule : clique sur « Lecture seule » en bas à gauche et tape ton code PIN")
    if not s["algo_trading"]:
        raise Refus(RETCODES[10027])
    return s


# ------------------------------------------------------------------ symbole : prix, pas, valeur du point
def _pip(symbole, digits, point):
    """Taille du pip : forex = 0,0001 (0,01 sur le yen) ; or 0,1 ; argent 0,01 ; indices et autres = 1 point entier."""
    b = annonces.symbole_base(symbole)
    if len(b) == 6 and b[:3] in annonces.MAJEURES and b[3:] in annonces.MAJEURES:
        return point * 10 if digits in (3, 5) else point
    if b.startswith("XAU"):
        return 0.1
    if b.startswith("XAG"):
        return 0.01
    return 1.0


def infos(symbole):
    if not _appel("symbol_select", symbole, True):
        raise Refus(f"Symbole inconnu chez ce broker : {symbole}")
    si, tick = _d(_appel("symbol_info", symbole)), _d(_appel("symbol_info_tick", symbole))
    if not si:
        raise Refus(f"Symbole inconnu chez ce broker : {symbole}")
    digits, point = si.get("digits") or 5, si.get("point") or 10 ** -(si.get("digits") or 5)
    return {
        "symbole": symbole, "digits": digits, "point": point,
        "pip": _pip(symbole, digits, point),
        "tick_valeur": si.get("trade_tick_value") or 0, "tick_taille": si.get("trade_tick_size") or point,
        "lot_min": si.get("volume_min") or 0.01, "lot_max": si.get("volume_max") or 100,
        "lot_pas": si.get("volume_step") or 0.01, "stops_mini": (si.get("trade_stops_level") or 0) * point,
        "remplissage": si.get("filling_mode") or 0, "devise_profit": si.get("currency_profit"),
        "bid": (tick or {}).get("bid"), "ask": (tick or {}).get("ask"),
    }


def _lots(v, i):
    """Arrondi au pas du broker (vers le bas), dans les bornes min / max."""
    pas = i["lot_pas"]
    v = math.floor(round(v / pas, 6)) * pas
    dec = max(0, -int(math.floor(math.log10(pas)))) if pas < 1 else 0
    return round(min(max(v, 0), i["lot_max"]), dec)


def _prix(v, i):
    return round(float(v), i["digits"]) if v not in (None, "", 0) else 0.0


def _remplissage(i, marche=True):
    if not marche:
        return 2                                 # RETURN : accepté pour les ordres en attente
    f = i["remplissage"]
    return 0 if f & 1 else 1 if f & 2 else 2     # FOK, sinon IOC, sinon RETURN


# ------------------------------------------------------------------ symbole TradingView -> symbole du broker
# TradingView (OANDA…) et les brokers n'écrivent pas les indices / matières pareil : NAS100USD = US100, USTEC…
ALIAS_TV = {"NAS100": ["NAS100", "US100", "USTEC", "NDX100", "NQ100", "USTECH"],
            "SPX500": ["US500", "SPX500", "SP500", "USSPX", "SPX"], "US30": ["US30", "DJ30", "WS30", "DOW30", "USA30"],
            "DE30": ["GER40", "DE40", "GER30", "DE30", "DAX40", "DAX"], "DE40": ["GER40", "DE40", "DAX40", "DAX"],
            "UK100": ["UK100", "FTSE100"], "JP225": ["JP225", "JPN225", "NIKKEI"], "FR40": ["FRA40", "FR40", "CAC40"],
            "EU50": ["EU50", "EUSTX50", "STOXX50"], "AU200": ["AUS200", "AU200"], "XAUUSD": ["XAUUSD", "GOLD"],
            "XAGUSD": ["XAGUSD", "SILVER"], "WTICO": ["USOIL", "WTI", "XTIUSD", "USOUSD"], "USOIL": ["USOIL", "WTI", "XTIUSD"],
            "BCO": ["UKOIL", "BRENT", "XBRUSD"], "BTCUSD": ["BTCUSD", "BITCOIN"]}


_NOMS = {}    # compte -> (heure, noms des symboles) : la liste complète du broker relue au plus 1 fois par heure (Tim 14/12)


def _noms_symboles(frais=False):
    k = (mt5_source._compte_actif or {}).get("nom")
    x = _NOMS.get(k)
    if frais or not x or time.time() - x[0] > 3600:
        x = (time.time(), [s.name for s in (_appel("symbols_get") or ())])
        if x[1]:
            _NOMS[k] = x
    return x[1]


def trouver_symbole(tv, _frais=False):
    """Nom du symbole chez ce broker pour un symbole TradingView (EURUSD -> EURUSD.r, NAS100USD -> US100…)."""
    tv = "".join(ch for ch in (tv or "").upper() if ch.isalnum())
    noms = _noms_symboles(_frais)
    if tv in noms:
        return tv
    nu = lambda n: annonces.symbole_base(n)                          # sans suffixe / préfixe du broker
    base = nu(tv)
    cands = [n for n in noms if nu(n) == base]
    if not cands:                                                    # indices, or, pétrole : table d'alias
        for cle, alias in ALIAS_TV.items():
            if tv.startswith(cle):
                for a in alias:
                    cands = [n for n in noms if nu(n) == a or nu(n).startswith(a)]
                    if cands:
                        break
                break
    if not cands:
        cands = [n for n in noms if len(nu(n)) >= 4 and (tv.startswith(nu(n)) or nu(n).startswith(tv))]
    if not cands and not _frais:
        return trouver_symbole(tv, True)                             # liste gardée trop vieille : on la relit
    return min(cands, key=len) if cands else None


def symbole_tv(tv):
    nom = trouver_symbole(tv)
    if not nom:
        return {"symbole": None}
    i = infos(nom)
    b = annonces.symbole_base(nom)
    forex = len(b) == 6 and b[:3] in annonces.MAJEURES and b[3:] in annonces.MAJEURES
    return {"symbole": nom, "bid": i["bid"], "ask": i["ask"], "digits": i["digits"], "pip": i["pip"],
            "unite": "pips" if forex or b.startswith("XA") else "points"}


# ------------------------------------------------------------------ calcul (aucun ordre envoyé)
def calcul(symbole, sens, sl=None, tp=None, prix=None, type_="marche", risque_pct=None, risque=None, lots=None):
    """Lots pour un risque donné, risque en argent, R:R, marge. Rien n'est envoyé à MT5."""
    i = infos(symbole)
    sens = (sens or "").upper()
    if sens not in ("BUY", "SELL"):
        raise Refus("Sens : BUY ou SELL")
    entree = float(prix) if (prix and type_ != "marche") else (i["ask"] if sens == "BUY" else i["bid"])
    if not entree:
        raise Refus("Pas de prix pour ce symbole (marché fermé ?)")
    info = _d(_appel("account_info")) or {}
    out = {"symbole": symbole, "sens": sens, "entree": round(entree, i["digits"]), "digits": i["digits"],
           "lot_min": i["lot_min"], "lot_max": i["lot_max"], "lot_pas": i["lot_pas"], "devise": info.get("currency"),
           "balance": info.get("balance")}
    valeur_lot = None                                    # perte pour 1 lot si le SL est touché
    if sl:
        dist = abs(entree - float(sl))
        if (sens == "BUY" and float(sl) >= entree) or (sens == "SELL" and float(sl) <= entree):
            raise Refus("Le stop loss est du mauvais côté du prix d'entrée")
        valeur_lot = dist / i["tick_taille"] * i["tick_valeur"] if i["tick_taille"] else None
        out["sl_pips"] = round(dist / i["pip"], 1)
    if lots is None and (risque_pct or risque):
        if not valeur_lot:
            raise Refus("Mets un stop loss pour calculer les lots selon le risque")
        montant = float(risque) if risque else (info.get("balance") or 0) * float(risque_pct) / 100
        lots = _lots(montant / valeur_lot, i)
        if lots < i["lot_min"]:
            raise Refus(f"Risque trop petit : même {i['lot_min']} lot risquerait {valeur_lot * i['lot_min']:.2f}")
    if lots is not None:
        lots = _lots(float(lots), i)
        out["lots"] = lots
        if valeur_lot:
            out["risque"] = round(valeur_lot * lots, 2)
            out["risque_pct"] = round(out["risque"] / info["balance"] * 100, 2) if info.get("balance") else None
        try:
            try:
                m = _appel("order_calc_margin", TYPES[(sens, "marche")], symbole, lots, entree)
            except TypeError:
                m = None
            if m is None:                        # version qui veut des arguments nommés
                m = _appel("order_calc_margin", action=TYPES[(sens, "marche")], symbol=symbole, volume=lots, price=entree)
            out["marge"] = round(m, 2) if m is not None else None
        except Exception:
            out["marge"] = None
    if tp:
        out["tp_pips"] = round(abs(float(tp) - entree) / i["pip"], 1)
        if sl:
            out["rr"] = round(abs(float(tp) - entree) / abs(entree - float(sl)), 2)
        if lots:
            out["gain"] = round(abs(float(tp) - entree) / i["tick_taille"] * i["tick_valeur"] * lots, 2)
    return out


# ------------------------------------------------------------------ envoi
def _journal(action, demande, res=None, erreur=None, login=None):
    db = stockage.connexion()
    with db:
        db.execute("INSERT INTO ordres(le, login, action, symbole, demande, retcode, ticket, resultat) "
                   "VALUES (?,?,?,?,?,?,?,?)",
                   (datetime.now().isoformat(timespec="seconds"), login, action, demande.get("symbol"),
                    json.dumps(demande, ensure_ascii=False), (res or {}).get("retcode"),
                    (res or {}).get("order") or (res or {}).get("deal") or demande.get("position") or demande.get("order"),
                    erreur or "ok"))
    db.close()


def _message(r):
    """Texte en français + l'explication brute de MT5 (ex. « Invalid stops »), pour comprendre un refus."""
    rc, brut = r.get("retcode"), (r.get("comment") or "").strip()
    fr = RETCODES.get(rc, f"Refus MT5 (code {rc})")
    return f"{fr} — MT5 : {brut}" if brut and brut.lower() not in ("done", "request executed") else fr


def _envoyer(action, demande, statut_):
    login = statut_.get("login")
    chk = _d(_requete("order_check", demande))
    if chk is not None and chk.get("retcode") == 10013 and "comment" in demande:
        _trace(f"order_check 10013 « {chk.get('comment')} » : nouvel essai sans commentaire")
        demande = {k: v for k, v in demande.items() if k != "comment"}
        chk = _d(_requete("order_check", demande))
    if chk is not None and chk.get("retcode") not in (0, *OK):
        msg = _message(chk)
        _trace(f"order_check refusé : {chk} | demande={demande}")
        _journal(action, demande, chk, f"refusé (vérif) : {msg}", login)
        raise Refus(msg)
    if AVANT_ENVOI is not None:
        AVANT_ENVOI(action, demande)
    res = _d(_requete("order_send", demande))
    if res is None:
        err = _appel("last_error")
        _journal(action, demande, None, f"pas de réponse : {err}", login)
        raise Incertain(f"MT5 n'a pas répondu : {err}")
    if res.get("retcode") not in OK:
        msg = _message(res)
        _trace(f"order_send refusé : {res} | demande={demande}")
        _journal(action, demande, res, f"refusé : {msg}", login)
        raise (Incertain if res.get("retcode") == 10012 else Refus)(msg)       # 10012 = délai dépassé : peut-être passé
    _journal(action, demande, res, None, login)
    return {"ok": True, "ticket": res.get("order") or res.get("deal"), "prix": res.get("price"),
            "lots": res.get("volume"), "retcode": res.get("retcode")}


def _verifier_annulation(sens, niveau, entree, i):
    """Niveau d'annulation d'un ordre STOP : sous le prix actuel et sous l'entrée pour un achat (bas de l'OB),
    au-dessus pour une vente (haut de l'OB). Sinon l'ordre serait annulé tout de suite."""
    niveau = float(niveau)
    if sens == "BUY" and not (niveau < i["bid"] and niveau < float(entree)):
        raise Refus(f"Annulation auto : {niveau} doit être SOUS le prix actuel ({i['bid']}) et sous l'entrée (bas de l'OB)")
    if sens == "SELL" and not (niveau > i["ask"] and niveau > float(entree)):
        raise Refus(f"Annulation auto : {niveau} doit être AU-DESSUS du prix actuel ({i['ask']}) et de l'entrée (haut de l'OB)")
    return round(niveau, i["digits"])


def ouvrir(compte_cfg, debloque, symbole, sens, type_="marche", lots=None, risque_pct=None, risque=None,
           prix=None, sl=None, tp=None, annul=None):
    s = _garde(compte_cfg, debloque)
    sens, type_ = (sens or "").upper(), (type_ or "marche").lower()
    if (sens, type_) not in TYPES:
        raise Refus("Type d'ordre inconnu")
    if type_ != "marche" and not prix:
        raise Refus("Un ordre limite / stop a besoin d'un prix")
    if s.get("regles_propfirm") and not sl:
        raise Refus("Prop firm : stop loss obligatoire")
    c = calcul(symbole, sens, sl, tp, prix, type_, risque_pct, risque, lots)
    if not c.get("lots"):
        raise Refus("Indique les lots ou un risque (avec un stop loss)")
    i = infos(symbole)
    if s.get("regles_propfirm"):
        if c.get("risque_pct") is None or c["risque_pct"] > RISQUE_MAX_PROP + 0.005:
            raise Refus(f"Prop firm : risque max {RISQUE_MAX_PROP:g} % par trade "
                        f"(ce trade : {c.get('risque_pct')} % = {c.get('risque')} {c.get('devise') or ''})")
        spread = max((i["ask"] or 0) - (i["bid"] or 0), 0)
        c["perte_jour"] = _controle_jour(compte_cfg, nouveau=(c.get("risque") or 0) + _valeur(symbole, spread, c["lots"]))
    if annul is not None and type_ != "stop":
        annul = None                                    # l'annulation auto ne concerne que les ordres stop
    if annul is not None:
        annul = _verifier_annulation(sens, annul, prix, i)
    d = {"symbol": symbole, "volume": float(c["lots"]), "type": TYPES[(sens, type_)],
         "sl": _prix(sl, i), "tp": _prix(tp, i), "magic": MAGIC, "comment": COMMENTAIRE}
    if type_ == "marche":
        d.update(action=1, price=i["ask"] if sens == "BUY" else i["bid"], deviation=DEVIATION,
                 type_time=0, type_filling=_remplissage(i))
    else:
        d.update(action=5, price=_prix(prix, i), type_time=0, type_filling=_remplissage(i, False))
    r = _envoyer("ouvrir", d, s)
    if annul is not None and r.get("ticket"):
        surveiller(compte_cfg, r["ticket"], symbole, sens, annul)
        r["annulation"] = annul
    return {**r, "calcul": c}


# ------------------------------------------------------------------ annulation auto des ordres STOP
# « Si le prix touche le bas de l'OB avant de déclencher mon Buy Stop, l'ordre s'efface » (haut de l'OB en vente).
# Le niveau est gardé dans la table « surveillances » ; surveillance.py le vérifie chaque seconde, même sans
# navigateur ouvert, et même après un redémarrage du desk. Il ne fait QU'ANNULER (jamais ouvrir), et seulement
# sur un compte où les ordres sont permis (démo, ou prop firm cochée) : pas besoin du PIN pour retirer un risque.
def surveiller(compte_cfg, ticket, symbole, sens, niveau):
    db = stockage.connexion()
    with db:
        db.execute("UPDATE surveillances SET statut='remplacée' WHERE ticket=? AND statut='active'", (int(ticket),))
        db.execute("INSERT INTO surveillances(ticket, compte, symbole, sens, niveau, statut, cree_le) "
                   "VALUES (?,?,?,?,?,'active',datetime('now','localtime'))",
                   (int(ticket), (compte_cfg or {}).get("nom"), symbole, sens, float(niveau)))
    db.close()


def annulation(compte_cfg, debloque, ticket, niveau):
    """Règle (niveau) ou retire (None) l'annulation auto d'un ordre STOP déjà en attente."""
    _garde(compte_cfg, debloque)
    o = _appel("orders_get", ticket=int(ticket))
    if not o:
        raise Refus(f"Ordre {ticket} introuvable (déjà déclenché ou annulé ?)")
    o = _d(o[0])
    if o["type"] not in (4, 5):
        raise Refus("L'annulation auto ne concerne que les ordres stop (Buy Stop / Sell Stop)")
    if niveau is None:
        db = stockage.connexion()
        with db:
            db.execute("UPDATE surveillances SET statut='retirée', fin_le=datetime('now','localtime') "
                       "WHERE ticket=? AND statut='active'", (int(ticket),))
        db.close()
        return {"ok": True, "annulation": None}
    sens = "BUY" if o["type"] == 4 else "SELL"
    niveau = _verifier_annulation(sens, niveau, o["price_open"], infos(o["symbol"]))
    surveiller(compte_cfg, ticket, o["symbol"], sens, niveau)
    return {"ok": True, "annulation": niveau}


def annuler_auto(compte_cfg, ticket, symbole):
    """Appelé par surveillance.py quand le niveau est touché : annule l'ordre (sans PIN, compte permis seulement)."""
    s = statut(compte_cfg, True)
    if not s["autorise"]:
        raise Refus(s["raison"])
    return _envoyer("annulation auto", {"action": 8, "order": int(ticket), "symbol": symbole}, s)


def surveillances_actives(db=None):
    fermer = db is None
    db = db or stockage.connexion()
    out = {r["ticket"]: dict(r) for r in db.execute("SELECT * FROM surveillances WHERE statut='active'")}
    if fermer:
        db.close()
    return out


def _position(ticket):
    p = _appel("positions_get", ticket=int(ticket))
    if not p:
        raise Refus(f"Position {ticket} introuvable (déjà fermée ?)")
    return _d(p[0])


def modifier(compte_cfg, debloque, ticket, sl=None, tp=None, prix=None):
    """SL / TP d'une position, ou prix / SL / TP d'un ordre en attente."""
    s = _garde(compte_cfg, debloque)
    if s.get("regles_propfirm"):
        if not sl:
            raise Refus("Prop firm : stop loss obligatoire (on ne peut pas le retirer)")
        avant = journee(compte_cfg)
        apres = journee(compte_cfg, remplacer={int(ticket): (float(sl), float(prix) if prix else None)})
        if apres["total"] > apres["limite"] + 0.01 and apres["total"] > avant["total"] + 0.01:   # resserrer reste permis
            raise Refus(f"Prop firm : ce SL ferait dépasser la perte du jour max {apres['pct']:g} % si tout touchait le SL "
                        f"({apres['total']:.2f} {apres['devise']} > {apres['limite']:.2f}, spread compris)")
    p = _appel("positions_get", ticket=int(ticket))
    if p:
        p = _d(p[0])
        i = infos(p["symbol"])
        d = {"action": 6, "position": int(ticket), "symbol": p["symbol"], "sl": _prix(sl, i), "tp": _prix(tp, i),
             "magic": MAGIC}
        return _envoyer("modifier", d, s)
    o = _appel("orders_get", ticket=int(ticket))
    if not o:
        raise Refus(f"Ticket {ticket} introuvable")
    o = _d(o[0])
    i = infos(o["symbol"])
    d = {"action": 7, "order": int(ticket), "symbol": o["symbol"],
         "price": _prix(prix, i) or o["price_open"], "sl": _prix(sl, i), "tp": _prix(tp, i), "type_time": 0}
    return _envoyer("modifier", d, s)


def break_even(compte_cfg, debloque, ticket):
    p = _position(ticket)
    return modifier(compte_cfg, debloque, ticket, sl=p["price_open"], tp=p.get("tp") or None)


def fermer(compte_cfg, debloque, ticket, lots=None):
    """Ferme une position, en entier ou en partie (lots)."""
    s = _garde(compte_cfg, debloque)
    p = _position(ticket)
    i = infos(p["symbol"])
    vol = p["volume"] if not lots else _lots(float(lots), i)
    if vol <= 0 or vol > p["volume"]:
        raise Refus("Volume de clôture invalide")
    if p["volume"] - vol < i["lot_min"] - 1e-9:          # reste trop petit : on ferme tout
        vol = p["volume"]
    achat = p["type"] == 0
    d = {"action": 1, "position": int(ticket), "symbol": p["symbol"], "volume": float(vol),
         "type": 1 if achat else 0, "price": i["bid"] if achat else i["ask"], "deviation": DEVIATION,
         "magic": MAGIC, "comment": COMMENTAIRE, "type_time": 0, "type_filling": _remplissage(i)}
    return _envoyer("fermer" if vol == p["volume"] else "fermer partiel", d, s)


def annuler(compte_cfg, debloque, ticket):
    s = _garde(compte_cfg, debloque)
    o = _appel("orders_get", ticket=int(ticket))
    if not o:
        raise Refus(f"Ordre {ticket} introuvable (déjà exécuté ou annulé ?)")
    return _envoyer("annuler", {"action": 8, "order": int(ticket), "symbol": _d(o[0])["symbol"]}, s)


def fermer_tout(compte_cfg, debloque):
    """Bouton d'urgence : ferme toutes les positions ET annule tous les ordres en attente du compte."""
    _garde(compte_cfg, debloque)
    faits, annules, erreurs = [], [], []
    for o in _appel("orders_get") or ():                # d'abord les ordres : qu'aucun ne se déclenche pendant ce temps
        try:
            annules.append(annuler(compte_cfg, debloque, _d(o)["ticket"]))
        except Refus as e:
            erreurs.append(f"{_d(o)['symbol']} #{_d(o)['ticket']} : {e}")
    for p in _appel("positions_get") or ():
        try:
            faits.append(fermer(compte_cfg, debloque, _d(p)["ticket"]))
        except Refus as e:
            erreurs.append(f"{_d(p)['symbol']} #{_d(p)['ticket']} : {e}")
    return {"fermees": len(faits), "annules": len(annules), "erreurs": erreurs}


# ------------------------------------------------------------------ écran Trading
def etat(compte_cfg, debloque=False, n_journal=30):
    s = statut(compte_cfg, debloque)
    pos = []
    for p in _appel("positions_get") or ():
        p = _d(p)
        si = _d(_appel("symbol_info", p["symbol"])) or {}
        pos.append({"ticket": p["ticket"], "symbole": p["symbol"], "sens": "BUY" if p["type"] == 0 else "SELL",
                    "lots": p["volume"], "entree": p["price_open"], "prix": p["price_current"],
                    "sl": p.get("sl") or None, "tp": p.get("tp") or None, "digits": si.get("digits") or 5,
                    "pnl": round((p.get("profit") or 0) + (p.get("swap") or 0), 2),
                    "desk": p.get("magic") == MAGIC})
    att = []
    surv = surveillances_actives()
    for o in _appel("orders_get") or ():
        o = _d(o)
        si = _d(_appel("symbol_info", o["symbol"])) or {}
        att.append({"ticket": o["ticket"], "symbole": o["symbol"], "type": NOM_TYPE.get(o["type"], str(o["type"])),
                    "lots": o.get("volume_current") or o.get("volume_initial"), "prix": o["price_open"],
                    "sl": o.get("sl") or None, "tp": o.get("tp") or None, "digits": si.get("digits") or 5,
                    "stop": o["type"] in (4, 5), "annulation": (surv.get(o["ticket"]) or {}).get("niveau")})
    db = stockage.connexion()
    journal = [dict(r) for r in db.execute(
        "SELECT le, action, symbole, demande, retcode, ticket, resultat FROM ordres ORDER BY id DESC LIMIT ?", (n_journal,))]
    db.close()
    if s.get("regles_propfirm"):
        try:
            s["journee"] = journee(compte_cfg)
        except Exception:
            s["journee"] = None
    return {"statut": s, "positions": pos, "en_attente": att, "journal": journal}
