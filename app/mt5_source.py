# -*- coding: utf-8 -*-
"""Accès à MetaTrader 5 — LECTURE SEULE.

Toute donnée du desk V2 vient d'ici (compte, positions, historique, bougies, ticks).
Ce module ne passe AUCUN ordre (liste blanche `AUTORISE` ci-dessous, lecture seule).
Les ordres passent uniquement par ordres.py, et seulement sur un compte démo.

La librairie MetaTrader5 ne parle qu'à UN terminal à la fois par processus : pour changer de
compte, on ferme puis on rouvre sur l'autre terminal (`utiliser_compte`). Un verrou évite que
deux requêtes se croisent pendant la bascule.

⚠️ Heures : MT5 renvoie les heures en HEURE DU SERVEUR du broker (FTMO = UTC+2 l'hiver, UTC+3
l'été), pas en UTC. `decalage_serveur()` mesure l'écart ; convertir AVANT d'afficher ou de calculer.
"""
import os
import threading
import time
from datetime import datetime, timedelta, timezone

try:
    import MetaTrader5 as mt5          # n'existe que sous Windows
except ImportError:                    # Linux / Mac : le desk démarre quand même, sans MT5
    mt5 = None

# Seules fonctions MT5 que le desk a le droit d'appeler (toutes en lecture).
AUTORISE = {
    "initialize", "shutdown", "last_error", "version", "account_info", "terminal_info",
    "symbols_get", "symbol_info", "symbol_info_tick", "symbol_select",
    "positions_get", "orders_get", "history_orders_get", "history_deals_get",
    "copy_rates_from_pos", "copy_rates_range", "copy_ticks_range",
}

TIMEFRAMES = {"M1": 1, "M5": 5, "M15": 15, "M30": 30, "H1": 60, "H4": 240, "D1": 1440}

_verrou = threading.RLock()
_compte_actif = None
ATTENTE_MT5 = 15000       # ms : un MT5 déconnecté (compte expiré, broker coupé) bloquait tout le desk 60 s (20/12)
# Desk EN LIGNE : l'agent (distant.py) retient le terminal de CHAQUE fil (dernier initialize de ce fil). Un fil qui
# n'a pas lui-même branché ce compte doit donc refaire initialize, sinon il lit le terminal d'un autre compte
# (bug du 05/12 : le 10K affichait les trades du 100K, −20 %). `_fil.nom` = compte branché par CE fil.
_fil = threading.local()
_EN_LIGNE = os.environ.get("DESK_EN_LIGNE", "").strip() not in ("", "0", "non", "false")


def _appel(nom, *args, **kwargs):
    if nom not in AUTORISE:
        raise PermissionError(f"Fonction MT5 interdite en phase 1 (lecture seule) : {nom}")
    if mt5 is None:
        raise RuntimeError("Librairie MetaTrader5 absente (le desk doit tourner sous Windows, MT5 installé)")
    return getattr(mt5, nom)(*args, **kwargs)


def _tf(code):
    code = (code or "M5").upper()
    if code not in TIMEFRAMES:
        raise ValueError(f"Unité de temps inconnue : {code} (possible : {', '.join(TIMEFRAMES)})")
    return getattr(mt5, "TIMEFRAME_" + code)


def disponible():
    return mt5 is not None


# Emplacements habituels de MT5 sur un PC (21/12, Baptiste : la config pointait sur « FTMO MetaTrader 5 », son MT5 ouvert
# était ailleurs ; MT5 lançait alors un terminal sans compte → « Authorization failed »). Essayés APRÈS le chemin de la
# config, avant « le MT5 déjà ouvert ». Le bon login est vérifié quand il est rempli dans la config.
TERMINAUX_CONNUS = [r"C:\Program Files\FTMO Global Markets MT5 Terminal\terminal64.exe",
                    r"C:\Program Files\FTMO MetaTrader 5\terminal64.exe",
                    r"C:\Program Files\MetaTrader 5\terminal64.exe"]      # MT5 de Baptiste (21/12)
TROUVES = {}                     # nom du compte -> chemin qui a marché alors que la config disait autre chose


def utiliser_compte(compte):
    """Se connecte au terminal du compte (dict de config.json : nom, terminal, login)."""
    global _compte_actif
    with _verrou:
        if (_compte_actif and _compte_actif.get("nom") == compte.get("nom")
                and (not _EN_LIGNE or getattr(_fil, "nom", None) == compte.get("nom"))):
            # MT5 fermé / relancé, PC sorti de veille, réseau changé : le lien est mort -> on se rebranche
            if _appel("terminal_info") is not None:
                return True
        if _compte_actif is not None:
            try:
                _appel("shutdown")
            except Exception:
                pass
            _compte_actif = None
        # chemin du terminal : utilisé seulement s'il existe ; sinon on se branche sur le MT5 déjà ouvert.
        # Plusieurs chemins séparés par « ; » (un par PC, demande de Tim 05/12) : on essaie chacun, dans l'ordre,
        # jusqu'au premier qui répond avec le bon login. En ligne, l'existence se juge côté agent (initialize).
        en_ligne = os.environ.get("DESK_EN_LIGNE", "").strip() not in ("", "0", "non", "false")
        chemins = [c.strip() for c in (compte.get("terminal") or "").split(";") if c.strip()]
        essais = [{"path": c} for c in chemins if en_ligne or os.path.exists(c)]
        connus = [{"path": c} for c in TERMINAUX_CONNUS if c.lower() not in {x.lower() for x in chemins}
                  and (en_ligne or os.path.exists(c))]
        essais = (essais + connus) or [{}]
        if en_ligne:
            from . import distant
            if not distant.attendre_retour():      # microcoupure : attend l'agent quelques secondes (28/12)
                _fil.nom = None
                raise RuntimeError("L'agent MT5 de ton PC n'est pas branché : sur le PC, double-clique sur « Desk V2 » "
                                   "(il ouvre MT5 et l'agent tout seuls), ou lance lancer_agent.bat")
            if {} not in essais:
                essais.append({})        # chemin différent sur le PC de l'agent : on prend le MT5 déjà ouvert (08/12)
        erreur, detail = None, []
        introuvable = not chemins          # emplacements habituels : seulement si ton chemin n'existe pas (-10003)
        for kw in essais:
            if kw in connus and not introuvable:
                continue                   # ton terminal existe mais ne répond pas : inutile d'en essayer d'autres
            if not _appel("initialize", timeout=ATTENTE_MT5, **kw):
                le = _appel("last_error")
                if kw.get("path") in chemins and isinstance(le, (tuple, list)) and le and le[0] == -10003:
                    introuvable = True     # « Process create failed » : ce chemin n'existe pas sur ce PC
                detail.append(f"{kw.get('path') or 'MT5 déjà ouvert'} → {le}")
                conseil = ("" if kw else " — ouvre MetaTrader 5 puis réessaie (ou mets le bon chemin de "
                           "terminal64.exe dans config.json)")
                erreur = f"MT5 ne répond pas pour « {compte.get('nom')} » : {le}{conseil}"
                if len(detail) > 1:
                    erreur += " [essais : " + " | ".join(detail) + "]"
                continue
            info = _appel("account_info")
            if kw in connus and not compte.get("login") and info is not None and "FTMO" not in (
                    f"{getattr(info, 'server', '')} {getattr(info, 'company', '')}".upper()):
                _appel("shutdown")             # emplacement « deviné » : seulement s'il s'agit bien d'un compte FTMO
                erreur = f"Le MT5 trouvé ({kw['path']}) n'est pas un compte FTMO : mets le chemin de ton terminal dans tes comptes"
                continue
            if compte.get("login") and info is not None and info.login != compte["login"]:
                _appel("shutdown")
                erreur = f"Le terminal est connecté au compte {info.login}, pas à {compte['login']}"
                continue
            _compte_actif = compte
            _fil.nom = compte.get("nom")
            if kw.get("path") and kw["path"] not in chemins:
                TROUVES[compte.get("nom")] = kw["path"]
            return True
        _fil.nom = None
        raise RuntimeError(erreur)


def _dict(obj):
    return obj._asdict() if obj is not None and hasattr(obj, "_asdict") else obj


def compte():
    with _verrou:
        return _dict(_appel("account_info"))


def terminal():
    with _verrou:
        return _dict(_appel("terminal_info"))


def positions():
    with _verrou:
        return [_dict(p) for p in (_appel("positions_get") or ())]


def ordres_en_attente():
    with _verrou:
        return [_dict(o) for o in (_appel("orders_get") or ())]


def historique(jours=30):
    """Transactions (deals) des `jours` derniers jours, en heure serveur."""
    with _verrou:
        # marge d'un jour à la fin : couvre l'écart heure du PC / heure serveur sans le calculer
        fin = datetime.now() + timedelta(days=1)
        debut = fin - timedelta(days=jours + 1)
        return [_dict(d) for d in (_appel("history_deals_get", debut, fin) or ())]


def ordres_historique(jours=30):
    """Ordres passés des `jours` derniers jours (le stop posé à l'ouverture sert à calculer le R, Tim 12/12)."""
    with _verrou:
        fin = datetime.now() + timedelta(days=1)
        debut = fin - timedelta(days=jours + 1)
        return [_dict(o) for o in (_appel("history_orders_get", debut, fin) or ())]


def bougies(symbole, tf="M5", n=500):
    with _verrou:
        _appel("symbol_select", symbole, True)
        rates = _appel("copy_rates_from_pos", symbole, _tf(tf), 0, int(n))
        if rates is None:
            raise RuntimeError(f"Pas de bougies pour {symbole} : {_appel('last_error')}")
        cols = rates.dtype.names
        return [{c: (r[c].item() if hasattr(r[c], "item") else r[c]) for c in cols} for r in rates]


def bougies_periode(symbole, tf, debut_utc, fin_utc):
    """Bougies entre 2 instants UTC (secondes) -> [{t (UTC), o, h, l, c}].
    copy_rates_range attend des dates en heure SERVEUR (comme la V1) : on décale, puis on remet en UTC."""
    with _verrou:
        base = decalage_serveur()
        dec = decalage_a(debut_utc, base) * 3600           # écart à la date des bougies (heure d'été US comprise)
        dec_fin = decalage_a(fin_utc, base) * 3600
        _appel("symbol_select", symbole, True)
        a = datetime.fromtimestamp(int(debut_utc) + dec, timezone.utc)
        b = datetime.fromtimestamp(int(fin_utc) + dec_fin, timezone.utc)
        rates = _appel("copy_rates_range", symbole, _tf(tf), a, b)
        if rates is None:
            raise RuntimeError(f"Pas de bougies {tf} pour {symbole} : {_appel('last_error')}")
        out = []
        for r in rates:
            t = int(r["time"])
            d = dec if dec == dec_fin else decalage_a(t - dec, base) * 3600     # période à cheval sur un changement d'heure
            out.append({"t": t - d, "o": float(r["open"]), "h": float(r["high"]), "l": float(r["low"]), "c": float(r["close"])})
        return out


def spreads_periode(symbole, debut_utc, fin_utc):
    """Spread (en POINTS) de chaque bougie M1 entre 2 instants UTC -> [(t UTC, spread)] (frais des backtests, Tim 06/12)."""
    with _verrou:
        base = decalage_serveur()
        dec = decalage_a(debut_utc, base) * 3600
        _appel("symbol_select", symbole, True)
        a = datetime.fromtimestamp(int(debut_utc) + dec, timezone.utc)
        b = datetime.fromtimestamp(int(fin_utc) + dec, timezone.utc)
        rates = _appel("copy_rates_range", symbole, _tf("M1"), a, b)
        if rates is None:
            return []
        return [(int(r["time"]) - dec, int(r["spread"])) for r in rates]


def symboles():
    with _verrou:
        return [s.name for s in (_appel("symbols_get") or ()) if s.visible]


_ref = {"nom": None}       # symbole de référence pour l'heure serveur (EURUSD, EURUSD.r, EURUSDm…)


def _symbole_ref():
    """EURUSD tel que ce broker l'écrit (suffixe / préfixe : EURUSD.r, EURUSDm, FX.EURUSD…)."""
    if _ref["nom"]:
        return _ref["nom"]
    noms = [s.name for s in (_appel("symbols_get") or ())]
    choix = ("EURUSD" if "EURUSD" in noms else
             min((n for n in noms if "EURUSD" in n.upper()), key=len, default=None) or
             min((n for n in noms if "USD" in n.upper() and len(n) >= 6), key=len, default=None))
    _ref["nom"] = choix
    return choix


def _ete_us(t_utc):
    """Heure d'été des États-Unis à cet instant ? (2e dimanche de mars 7h UTC → 1er dimanche de novembre 6h UTC).
    Les brokers forex (FTMO…) calent leur heure serveur sur New York : UTC+2 l'hiver, UTC+3 l'été US."""
    d = datetime.fromtimestamp(t_utc, timezone.utc).replace(tzinfo=None)
    mars = datetime(d.year, 3, 1)
    debut = mars + timedelta(days=(6 - mars.weekday()) % 7 + 7, hours=7)
    nov = datetime(d.year, 11, 1)
    fin = nov + timedelta(days=(6 - nov.weekday()) % 7, hours=6)
    return debut <= d < fin


def _cloture_vendredi_utc(maintenant):
    """Dernière clôture hebdomadaire du forex (vendredi 17 h New York) avant `maintenant`, en UTC (s)."""
    d = datetime.fromtimestamp(maintenant, timezone.utc).replace(tzinfo=None)
    for k in range(8):
        j = d - timedelta(days=k)
        if j.weekday() == 4:
            c = datetime(j.year, j.month, j.day, 21 if _ete_us(maintenant - k * 86400) else 22)
            t = c.replace(tzinfo=timezone.utc).timestamp()
            if t <= maintenant:
                return t
    return None


_DEC = {"h": None, "le": None}            # dernier écart connu (gardé aussi dans data/decalage_mt5.json)


def _dec_fichier():
    try:
        from . import stockage
        return stockage.DOSSIER / "decalage_mt5.json"
    except Exception:
        return None


def decalage_serveur():
    """Écart heure serveur MT5 − UTC, en heures, À L'INSTANT PRÉSENT.
    Marché ouvert : mesuré sur le dernier tick EURUSD. Week-end (28/11/2026 : avant, l'écart valait 0 le week-end
    → toutes les bougies MT5 décalées de 2 h) : dernier tick comparé à la clôture du vendredi 17 h New York,
    sinon le dernier écart mesuré (fichier), sinon 2 (UTC+2) / 3 en été US."""
    import json
    with _verrou:
        nom = _symbole_ref()
        tick = None
        if nom:
            _appel("symbol_select", nom, True)
            tick = _appel("symbol_info_tick", nom)
        now = time.time()
        h = None
        if tick is not None and tick.time:
            ecart = tick.time - now
            if abs(ecart) <= 6 * 3600 + 900:
                h = round(ecart / 3600)
            else:                                  # week-end : le dernier tick = la clôture du vendredi
                cv = _cloture_vendredi_utc(now)
                if cv and 0 < now - cv < 4 * 86400:
                    e2 = (tick.time - cv) / 3600
                    if -12 <= e2 <= 14 and abs(e2 - round(e2)) < 0.35:
                        h = round(e2)
        f = _dec_fichier()
        if h is not None:
            if _DEC["h"] != h:
                try:
                    f.write_text(json.dumps({"h": h, "ete_us": _ete_us(now), "le": int(now)}))
                except Exception:
                    pass
            _DEC.update(h=h, le=now)
            return h
        if _DEC["h"] is not None:
            return _DEC["h"]
        try:
            d = json.loads(f.read_text())
            return int(d["h"]) - (1 if d.get("ete_us") else 0) + (1 if _ete_us(now) else 0)
        except Exception:
            return 3 if _ete_us(now) else 2


def decalage_a(t_utc, maintenant_h=None):
    """Écart serveur − UTC (h) à une AUTRE date (bougies passées) : l'écart actuel corrigé de l'heure d'été US
    (ex. backtest de juillet calculé en novembre : +1 h)."""
    now = time.time()
    base = decalage_serveur() if maintenant_h is None else maintenant_h
    if base is None:
        base = 3 if _ete_us(now) else 2
    return base - (1 if _ete_us(now) else 0) + (1 if _ete_us(t_utc) else 0)


def oublier():
    """Après une erreur MT5 : on oublie la connexion, la requête suivante se rebranche toute seule."""
    global _compte_actif
    with _verrou:
        try:
            if mt5 is not None:
                mt5.shutdown()
        except Exception:
            pass
        _compte_actif = None
        _fil.nom = None
        _ref["nom"] = None


def etat():
    """Résumé pour la page d'accueil : MT5 présent ? connecté ? quel compte ?"""
    out = {"librairie": disponible(), "compte_actif": (_compte_actif or {}).get("nom"),
           "heure_utc": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    if not disponible() or _compte_actif is None:
        return out
    try:
        t = terminal()
        out.update(connecte=bool(t and t.get("connected")), decalage_serveur_h=decalage_serveur())
    except Exception as e:
        out["erreur"] = str(e)
    return out
