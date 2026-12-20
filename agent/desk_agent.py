# -*- coding: utf-8 -*-
"""Agent MT5 du Desk Trading — tourne sur le PC Windows où MetaTrader 5 est ouvert.

Il relie MT5 au desk en ligne : le desk lui demande « donne-moi les positions / l'historique /
les bougies », l'agent lit MT5 et répond. Connexion SORTANTE (rien à ouvrir sur la box).

SÉCURITÉ : liste blanche de fonctions en LECTURE SEULE (order_send n'en fait pas partie).
Ordres à distance (2.0, compte démo) : seulement si ordres_distance.json existe à côté et est "actif" ;
ils passent par ordres_distance.py, qui revérifie tout sur ce PC (compte, PIN, stop, risque).

Utilisation (voir les .bat à côté) :
    python desk_agent.py                          -> relais MT5 (tourne tant que la fenêtre est ouverte)
    python desk_agent.py envoyer-base  <cockpit.db>          -> met MA base de trades en ligne (1re fois)
    python desk_agent.py envoyer-marche <dossier data>       -> met les bases de marché en ligne (1re fois)

Bougies M1 historiques (histdata_m1.db, ~5 Go) : elles RESTENT sur ce PC. Quand le desk en ligne en a
besoin (vieux backtests, amplitude du jour...), il les demande à l'agent, qui les lit ici.
L'agent les trouve : chemin "histdata" de agent_config.json (rempli par envoyer_mes_donnees.bat),
sinon histdata_m1.db posé à côté de l'agent ou dans un sous-dossier data.
"""
import json
import os
import re
import socket
import sys
import threading
import time

VERSION = "2.0"
HERE = os.path.dirname(os.path.abspath(__file__))
CONFIG = os.path.join(HERE, "agent_config.json")
# histdata_m1.db (bougies M1, ~5 Go) reste sur le PC : pas mis en ligne. Sans lui, le desk passe par MT5 (agent).
MARKET_FILES = ["news_danger.db", "news_reactivity.db", "events_clean.db", "news_hold.db",
                "events_fixed.db", "news_ftmo.db", "rollover.db"]

# Seules fonctions que le desk peut demander : toutes en lecture (symbol_select = ajout au Market Watch).
ALLOWED = {
    "initialize", "shutdown", "last_error", "version", "account_info", "terminal_info",
    "symbols_total", "symbols_get", "symbol_info", "symbol_info_tick", "symbol_select",
    "positions_total", "positions_get", "orders_total", "orders_get",
    "history_orders_total", "history_orders_get", "history_deals_total", "history_deals_get",
    "copy_rates_from", "copy_rates_from_pos", "copy_rates_range", "copy_ticks_from", "copy_ticks_range",
    "order_calc_profit", "order_calc_margin",
}

try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:
    pass


def log(msg):
    print(time.strftime("%H:%M:%S"), msg, flush=True)


# --------------------------------------------------------------------------- configuration

def load_config():
    cfg = {}
    if os.path.exists(CONFIG):
        with open(CONFIG, encoding="utf-8") as f:
            cfg = json.load(f)
    changed = False
    if not cfg.get("url"):
        cfg["url"] = input("Adresse du desk en ligne (ex. https://desk-trading.duckdns.org) : ").strip().rstrip("/")
        changed = True
    if not cfg.get("token"):
        cfg["token"] = input("Jeton de l'agent (donné par l'admin du desk) : ").strip()
        changed = True
    if changed:
        with open(CONFIG, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=1)
        log(f"Configuration enregistrée dans {CONFIG}")
    return cfg


def check(cfg):
    import httpx
    r = httpx.get(cfg["url"] + "/api/agent/ping", headers={"Authorization": f"Bearer {cfg['token']}"}, timeout=20)
    if r.status_code == 401:
        sys.exit("Jeton refusé par le desk. Supprime agent_config.json et relance avec le bon jeton.")
    r.raise_for_status()
    d = r.json()
    log(f"Desk joignable. Profil de cet agent : {d['label']}")
    return d


# --------------------------------------------------------------------------- installation des bougies M1

CANDLE_YEARS = (2024, 2025, 2026)
PAIRS_28 = ["AUDCAD", "AUDCHF", "AUDJPY", "AUDNZD", "AUDUSD", "CADCHF", "CADJPY", "CHFJPY",
            "EURAUD", "EURCAD", "EURCHF", "EURGBP", "EURJPY", "EURNZD", "EURUSD", "GBPAUD",
            "GBPCAD", "GBPCHF", "GBPJPY", "GBPNZD", "GBPUSD", "NZDCAD", "NZDCHF", "NZDJPY",
            "NZDUSD", "USDCAD", "USDCHF", "USDJPY"]


def ensure_candles(cfg):
    """Pas d'historique M1 complet sur ce PC (et pas d'autre fichier déjà configuré) : on lance
    import_bougies.py dans SA fenêtre (28 paires, 2024 → 2026, reprenable). Le relais MT5
    continue pendant ce temps ; le desk utilise les bougies au fur et à mesure qu'elles arrivent."""
    import sqlite3
    import subprocess
    if cfg.get("histdata") and os.path.isfile(cfg["histdata"]):
        return                                     # historique déjà présent ailleurs (ex. PC de Tim)
    path = CANDLES_DB
    os.makedirs(os.path.dirname(path), exist_ok=True)
    conn = sqlite3.connect(path)
    try:
        conn.execute("CREATE TABLE IF NOT EXISTS hist_candles(symbol TEXT, ts INTEGER, o REAL, h REAL, "
                     "l REAL, c REAL, PRIMARY KEY(symbol, ts))")
        conn.execute("CREATE TABLE IF NOT EXISTS histdata_log(symbol TEXT, period TEXT, n INTEGER, "
                     "status TEXT, ts TEXT, PRIMARY KEY(symbol, period))")
        conn.commit()
        done = conn.execute("SELECT COUNT(*) FROM histdata_log WHERE status IN ('ok','empty') AND period IN (%s)"
                            % ",".join("?" * len(CANDLE_YEARS)), [str(y) for y in CANDLE_YEARS]).fetchone()[0]
    finally:
        conn.close()
    total = len(PAIRS_28) * len(CANDLE_YEARS)
    if done >= total:
        return
    script = os.path.join(HERE, "import_bougies.py")
    if not os.path.isfile(script):
        return
    log(f"Bougies M1 : {done}/{total} paire-années installées. Installation en cours dans une autre fenêtre "
        "(peut durer 1 à 2 h la première fois, tu peux continuer à utiliser le desk).")
    flags = 0x00000010 if os.name == "nt" else 0       # CREATE_NEW_CONSOLE : sa propre fenêtre
    subprocess.Popen([sys.executable, script, "--db", path, "--from", str(CANDLE_YEARS[0]), "--to", str(CANDLE_YEARS[-1])],
                     cwd=HERE, creationflags=flags)


# --------------------------------------------------------------------------- bougies M1 locales

CANDLES_DB = os.path.join(os.path.expanduser("~"), "Documents", "Bougies desk", "histdata_m1.db")


def hist_path(cfg):
    for p in (cfg.get("histdata"), CANDLES_DB, os.path.join(HERE, "histdata_m1.db"),
              os.path.join(HERE, "data", "histdata_m1.db")):
        if p and os.path.isfile(p):
            return p
    return None


def hist_m1(cfg, symbol, start, end):
    """Bougies M1 [[ts,o,h,l,c], ...] du fichier local, en LECTURE SEULE. None si pas de fichier."""
    import sqlite3
    p = hist_path(cfg)
    if not p:
        return None
    conn = sqlite3.connect(f"file:{p}?mode=ro", uri=True)
    try:
        return [list(r) for r in conn.execute(
            "SELECT ts,o,h,l,c FROM hist_candles WHERE symbol=? AND ts BETWEEN ? AND ? ORDER BY ts",
            (str(symbol), int(start), int(end)))]
    finally:
        conn.close()


# --------------------------------------------------------------------------- presse-papier (capture auto)

_PIL_TRIED = [False]


def _image_grab():
    """ImageGrab de Pillow ; installé à la volée dans l'environnement de l'agent s'il manque."""
    try:
        from PIL import ImageGrab
        return ImageGrab
    except ImportError:
        if _PIL_TRIED[0]:
            raise
        _PIL_TRIED[0] = True
        import subprocess
        log("Capture auto : installation de Pillow (une seule fois)...")
        subprocess.call([sys.executable, "-m", "pip", "install", "-q", "pillow"])
        import importlib
        importlib.invalidate_caches()
        from PIL import ImageGrab
        return ImageGrab


def clip_image(known="", prime=False):
    """Image du presse-papier de CE PC, en LECTURE seule. Renvoie {"hash", "data"} : data (data URL
    PNG) seulement si l'image a changé depuis `known` et hors amorçage ; {"hash": None} si pas d'image."""
    import base64
    import hashlib
    import io
    im = _image_grab().grabclipboard()
    if im is None or not hasattr(im, "convert"):
        return {"hash": None, "data": None}
    raw = im.convert("RGB").tobytes()
    h = hashlib.md5(raw).hexdigest() + f"{im.size[0]}x{im.size[1]}"
    if prime or h == known:
        return {"hash": h, "data": None}
    buf = io.BytesIO()
    im.convert("RGB").save(buf, format="PNG", optimize=True)
    return {"hash": h, "data": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode()}


# --------------------------------------------------------------------------- calendrier éco (Forex Factory)

FF_URLS = {"this": "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
           "next": "https://nfs.faireconomy.media/ff_calendar_nextweek.json"}


def ff_calendar():
    """Flux JSON Forex Factory (semaine en cours + suivante) téléchargés depuis ce PC, renvoyés BRUTS au desk
    (qui les analyse). Forex Factory bloque les serveurs d'hébergement (Render) mais pas une connexion de
    particulier. Adresses FIXES : le desk ne peut pas faire télécharger autre chose. None = indisponible."""
    import httpx
    out = {}
    for k, url in FF_URLS.items():
        try:
            r = httpx.get(url, timeout=15.0, headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)"})
            out[k] = r.json() if r.status_code == 200 else None
        except Exception:
            out[k] = None
    return out


# --------------------------------------------------------------------------- encodage des réponses MT5

_UTILES = re.compile(r"(?:(?:EUR|USD|GBP|JPY|CHF|CAD|AUD|NZD)[./_]?){2}|XA[UG]", re.I)


def alleger(syms):
    """Liste des actifs trop longue (démo MetaQuotes : 13 087) : le message dépassait 16 Mo et le serveur coupait la
    liaison à chaque fois (20/12). On n'envoie que les actifs affichés dans MT5, le forex et les métaux."""
    if not syms or len(syms) <= 1500:
        return syms
    utiles = [s for s in syms if _UTILES.search(s.name)]
    return tuple((utiles + [s for s in syms if s.visible and not _UTILES.search(s.name)])[:1500])


def encode(v):
    try:
        import numpy as np
    except Exception:
        np = None
    if np is not None:
        if isinstance(v, np.ndarray):
            if v.dtype.names:
                return {"__nd__": [list(d) for d in v.dtype.descr], "rows": v.tolist()}
            return v.tolist()
        if isinstance(v, np.generic):
            return v.item()
    if hasattr(v, "_asdict"):
        return {"__nt__": type(v).__name__, "f": {k: encode(x) for k, x in v._asdict().items()}}
    if isinstance(v, tuple):
        return {"__tuple__": [encode(x) for x in v]}
    if isinstance(v, list):
        return [encode(x) for x in v]
    if isinstance(v, dict):
        return {k: encode(x) for k, x in v.items()}
    if isinstance(v, (str, int, float, bool)) or v is None:
        return v
    return str(v)


def decode_arg(v):
    """Les dates arrivent en ISO depuis le serveur (datetime non sérialisable en JSON)."""
    if isinstance(v, dict) and "__dt__" in v:
        from datetime import datetime
        return datetime.fromisoformat(v["__dt__"])
    if isinstance(v, list):
        return [decode_arg(x) for x in v]
    return v


ORDRES = None                    # ordres_distance.Ordres, si activé sur ce PC


def ordres_auto():
    """Active les ordres à distance si ce PC les autorise (ordres_distance.json). Une erreur ici = lecture seule."""
    global ORDRES
    try:
        import ordres_distance
        if not ordres_distance.lire_config():
            return
        o = ordres_distance.Ordres(log)
        o.surveiller()
        ordres_distance.garder_eveille()
        ORDRES = o
        log("Ordres à distance ACTIFS (démo) : " + ", ".join(str(x) for x in o.logins()))
    except Exception as e:
        log(f"Ordres à distance non activés (lecture seule) : {type(e).__name__}: {e}")


def execute(mt5, msg, cfg=None):
    fn = msg.get("fn")
    if fn == "desk_ordre":                         # demande d'ordre : vérifiée et exécutée par ordres_distance.py
        if ORDRES is None:
            return {"id": msg.get("id"), "error": "ordres à distance non activés sur ce PC"}
        try:
            return {"id": msg.get("id"), "result": encode(ORDRES.traiter(*(msg.get("args") or [])))}
        except Exception as e:
            return {"id": msg.get("id"), "error": f"{type(e).__name__}: {e}"}
    if fn == "desk_hist_m1":                       # pas une fonction MT5 : lecture de histdata_m1.db
        try:
            return {"id": msg.get("id"), "result": hist_m1(cfg or {}, *(msg.get("args") or []))}
        except Exception as e:
            return {"id": msg.get("id"), "error": f"{type(e).__name__}: {e}"}
    if fn == "desk_ff_calendar":                   # pas une fonction MT5 : calendrier Forex Factory
        try:                                       # (lu depuis CE PC : les serveurs en ligne sont bloqués)
            return {"id": msg.get("id"), "result": ff_calendar()}
        except Exception as e:
            return {"id": msg.get("id"), "error": f"{type(e).__name__}: {e}"}
    if fn == "desk_clip":                          # pas une fonction MT5 : image du presse-papier
        try:
            return {"id": msg.get("id"), "result": clip_image(*(msg.get("args") or []))}
        except Exception as e:
            return {"id": msg.get("id"), "error": f"{type(e).__name__}: {e}"}
    if fn not in ALLOWED:
        return {"id": msg.get("id"), "error": f"fonction refusée par l'agent : {fn}"}
    try:
        args = [decode_arg(a) for a in msg.get("args") or []]
        kwargs = {k: decode_arg(v) for k, v in (msg.get("kwargs") or {}).items()}
        if ORDRES is not None:                     # terminal partagé avec les ordres : toujours le bon compte
            from ordres_distance import LIEN
            res = LIEN.lecture(mt5, fn, args, kwargs)
            return {"id": msg.get("id"), "result": encode(alleger(res) if fn == "symbols_get" else res)}
        res = getattr(mt5, fn)(*args, **kwargs)
        return {"id": msg.get("id"), "result": encode(alleger(res) if fn == "symbols_get" else res)}
    except Exception as e:
        return {"id": msg.get("id"), "error": f"{type(e).__name__}: {e}"}


# --------------------------------------------------------------------------- mèches de news FTMO (au démarrage)

FTMO_TERMINAL = r"C:\Program Files\FTMO Global Markets MT5 Terminal\terminal64.exe"


def news_auto(cfg):
    """À chaque démarrage, AVANT de se brancher au desk (un seul client MT5 à la fois) : mesure sur les ticks
    FTMO les annonces passées pas encore mesurées (toutes heures), reconstruit news_hold.db (règle 85 %) et
    l'envoie au desk en ligne. Seulement sur le PC qui a la base data/news_ticks.db (celui de Tim) ;
    ailleurs : rien. Calendrier = exports Forex Factory (events_clean.db) + flux FF de la semaine."""
    data = find_data_dir(cfg)
    ticks = os.path.join(data, "news_ticks.db") if data else None
    if not ticks or not os.path.isfile(ticks):
        return
    term = cfg.get("ftmo_terminal") or FTMO_TERMINAL
    if not os.path.isfile(term):
        log("Mèches de news : terminal FTMO introuvable, récolte sautée.")
        return
    try:
        import MetaTrader5 as mt5
        import news_harvest as NH
        try:
            log(f"Mèches de news : {NH.ingest_ff_json(ticks, ff_calendar())} annonces de la semaine lues.")
        except Exception as e:
            log(f"Mèches de news : flux de la semaine indisponible ({e}), on continue avec les exports.")
        if not mt5.initialize(path=term):
            log("Mèches de news : MT5 FTMO indisponible, récolte sautée.")
            return
        try:
            n = NH.harvest(mt5, data, ticks, log)
        finally:
            mt5.shutdown()
        out = os.path.join(data, "news_hold.db")
        if n == 0 and os.path.isfile(out) and NH.table_is_current(out):
            log("Mèches de news : rien de nouveau.")
            return
        info = NH.build(data, ticks, out)
        log(f"Mèches de news : {n} nouvelles mesures, table refaite ({info['titres']} news × paire, "
            f"données jusqu'au {info['data_until']}).")
        try:
            upload(cfg, out, "marche", "news_hold.db")
        except SystemExit as e:
            log(f"Mèches de news : envoi au desk refusé ({e}).")
    except Exception as e:
        log(f"Mèches de news : erreur ({type(e).__name__}: {e}), le relais démarre quand même.")


# --------------------------------------------------------------------------- import automatique (1re fois)

def find_data_dir(cfg):
    """Dossier data de l'ancien desk local (celui qui contient cockpit.db)."""
    home = os.path.expanduser("~")
    for d in (cfg.get("data_dir"), os.path.join(HERE, "data"), os.path.join(os.path.dirname(HERE), "data"),
              os.path.join(home, "Documents", "Claude", "Projects", "trading_os", "data"),
              os.path.join(home, "OneDrive", "Documents", "Claude", "Projects", "trading_os", "data"),
              os.path.join(home, "Documents", "trading_os", "data")):
        if d and os.path.isfile(os.path.join(d, "cockpit.db")):
            return d
    return None


def _count_trades(path):
    import sqlite3
    try:
        c = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
        try:
            return c.execute("SELECT COUNT(*) FROM trades").fetchone()[0]
        finally:
            c.close()
    except Exception:
        return 0


def auto_import(cfg, info):
    """Sans rien demander : si le profil en ligne est VIDE et que ce PC a l'ancien desk, on envoie sa
    base de trades ; les bases de marché absentes en ligne aussi. Jamais d'écrasement de données en ligne."""
    d = find_data_dir(cfg)
    if not d:
        return
    changed = cfg.get("data_dir") != d
    cfg["data_dir"] = d
    hp = os.path.join(d, "histdata_m1.db")
    if not cfg.get("histdata") and os.path.isfile(hp):
        cfg["histdata"] = hp
        changed = True
    if changed:
        with open(CONFIG, "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=1)
    if not info.get("ready", True):
        return                                    # desk encore en train de récupérer Drive : prochain lancement
    try:
        local = os.path.join(d, "cockpit.db")
        if info.get("trades", 1) == 0 and _count_trades(local) > 0:
            log(f"Profil {info['label']} vide en ligne : import automatique de {local}")
            upload(cfg, local, "profil")
        online = info.get("market") or {}
        for name in MARKET_FILES:
            p = os.path.join(d, name)
            # absente en ligne, ou quasi vide (créée à vide par le desk) comparée à celle du PC
            if os.path.isfile(p) and online.get(name, 0) < os.path.getsize(p) * 0.2:
                upload(cfg, p, "marche", name)
    except SystemExit as e:                       # upload() s'arrête sur un refus : on continue le relais
        log(f"Import automatique interrompu : {e}")


# --------------------------------------------------------------------------- relais

def relay(cfg):
    try:
        import MetaTrader5 as mt5
    except Exception:
        sys.exit("Le package MetaTrader5 n'est pas installé (lance plutôt lancer_agent.bat).")
    from websockets.sync.client import connect

    auto_import(cfg, check(cfg))
    news_auto(cfg)
    try:
        ensure_candles(cfg)
    except Exception as e:
        log(f"Installation des bougies non lancée : {e}")
    hp = hist_path(cfg)
    log(f"Bougies M1 historiques : {hp}" if hp else
        "Bougies M1 historiques : absentes de ce PC (le desk utilisera seulement MT5).")
    ordres_auto()
    ws_url = cfg["url"].replace("https://", "wss://", 1).replace("http://", "ws://", 1) + "/agent/ws"
    delay = 2
    while True:
        try:
            with connect(ws_url, additional_headers={"Authorization": f"Bearer {cfg['token']}"},
                         max_size=None, open_timeout=30, ping_interval=20, ping_timeout=60) as ws:
                ws.send(json.dumps({"host": socket.gethostname(), "version": VERSION,
                                    "mt5_version": str(getattr(mt5, "__version__", "")),
                                    "histdata": bool(hist_path(cfg)), "clip": True, "calendar": True,
                                    "ordres": ORDRES.logins() if ORDRES else []}))
                log("Connecté au desk : MT5 est maintenant synchronisé. Laisse cette fenêtre ouverte.")
                delay = 2
                n = 0
                send_lock, closed = threading.Lock(), threading.Event()

                def heartbeat():
                    # Hébergeur gratuit (Render) : le desk s'endort après 15 min sans message.
                    # Tant que l'agent tourne, il reste éveillé (réponse instantanée sur téléphone).
                    while not closed.wait(300):
                        try:
                            with send_lock:
                                ws.send(json.dumps({"heartbeat": int(time.time())}))
                        except Exception:
                            return
                threading.Thread(target=heartbeat, daemon=True).start()
                try:
                    def repondre(m):
                        res = json.dumps(execute(mt5, m, cfg))
                        with send_lock:
                            ws.send(res)

                    def a_part(m):
                        try:
                            repondre(m)
                        except Exception:
                            pass                   # connexion coupée entre-temps : la boucle se reconnecte
                    for raw in ws:
                        m = json.loads(raw)
                        if m.get("fn") in ("desk_ff_calendar", "desk_hist_m1"):      # lent, sans MT5 : un ordre n'attend pas derrière
                            threading.Thread(target=a_part, args=(m,), daemon=True).start()
                        else:
                            repondre(m)
                        n += 1
                        if n % 200 == 0:
                            log(f"{n} requêtes MT5 traitées")
                finally:
                    closed.set()
        except KeyboardInterrupt:
            log("Arrêt de l'agent.")
            return
        except Exception as e:
            log(f"Connexion perdue ({type(e).__name__}: {e}). Nouvel essai dans {delay} s…")
            time.sleep(delay)
            delay = min(delay * 2, 60)


# --------------------------------------------------------------------------- import initial des bases

def upload(cfg, path, kind, name="cockpit.db"):
    import httpx
    size = os.path.getsize(path)
    log(f"Envoi de {os.path.basename(path)} ({size / 1e6:,.0f} Mo)…")
    sent = [0, time.time()]

    def chunks():
        with open(path, "rb") as f:
            while True:
                b = f.read(4 * 1024 * 1024)
                if not b:
                    return
                sent[0] += len(b)
                if time.time() - sent[1] > 5:
                    sent[1] = time.time()
                    log(f"  {sent[0] * 100 // size} %")
                yield b

    r = httpx.post(cfg["url"] + "/api/agent/upload", params={"kind": kind, "name": name},
                   headers={"Authorization": f"Bearer {cfg['token']}", "Content-Length": str(size)},
                   content=chunks(), timeout=httpx.Timeout(60, read=3600, write=3600))
    if r.status_code != 200:
        sys.exit(f"Refusé par le desk ({r.status_code}) : {r.text[:300]}")
    log(f"OK : {r.json()['fichier']} est en ligne (et sur Google Drive).")


def main():
    cfg = load_config()
    cmd = sys.argv[1] if len(sys.argv) > 1 else "relais"
    if cmd == "relais":
        relay(cfg)
    elif cmd == "envoyer-base":
        path = sys.argv[2] if len(sys.argv) > 2 else input("Chemin de ta base cockpit.db : ").strip('" ')
        prof = check(cfg)
        ok = input(f"Remplacer les données en ligne du profil {prof['label']} par ce fichier ? (oui/non) ")
        if ok.strip().lower() in ("oui", "o", "y", "yes"):
            upload(cfg, path, "profil")
    elif cmd == "envoyer-marche":
        folder = sys.argv[2] if len(sys.argv) > 2 else input("Dossier data du desk : ").strip('" ')
        check(cfg)
        hp = os.path.join(folder, "histdata_m1.db")
        if os.path.isfile(hp):                     # pas envoyé : on retient où il est pour l'agent
            cfg["histdata"] = os.path.abspath(hp)
            with open(CONFIG, "w", encoding="utf-8") as f:
                json.dump(cfg, f, indent=1)
            log(f"Bougies M1 : restent sur ce PC ({hp}), l'agent les fournira au desk.")
        for name in MARKET_FILES:
            p = os.path.join(folder, name)
            if os.path.exists(p):
                upload(cfg, p, "marche", name)
            else:
                log(f"(absent, ignoré) {name}")
    else:
        sys.exit(__doc__)


if __name__ == "__main__":
    main()
