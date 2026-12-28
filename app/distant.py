"""MetaTrader 5 « à distance » (desk V2 en ligne) — repris de la V1 (trading_os/app/mt5_remote.py), même agent, même protocole.

Le desk est en ligne, MT5 tourne sur le PC Windows.

Sur le PC, `agent/desk_agent.py` se connecte au desk (websocket sortant, rien à ouvrir sur la box)
et exécute pour lui les appels MetaTrader5 en LECTURE SEULE (liste blanche côté agent : aucun ordre
ne peut jamais être passé depuis le serveur).

Côté serveur, `install()` enregistre un faux module `MetaTrader5` qui transfère chaque appel
(mt5.initialize, mt5.copy_rates_range, ...) à l'agent du PROFIL ACTIF. Tout le code existant
(mt5_sync, rollover, news_ftmo, poller) marche donc sans modification :
- agent connecté  -> synchro MT5 comme avant ;
- agent absent    -> mt5.initialize() renvoie False, exactement comme « MT5 fermé » : le desk
                     reste utilisable, les fonctions MT5 attendent simplement le retour du PC."""
import asyncio
import collections
import itertools
import json
import os
import secrets
import sys
import threading
import time
import types

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect

from . import profils_distants as profiles

CALL_TIMEOUT = 180          # s — une récolte d'historique peut être longue
OFFLINE_ERROR = (-10004, "Agent MT5 hors ligne : lance l'agent sur le PC où MT5 est ouvert.")

# Constantes MetaTrader5 utilisées par le desk (valeurs officielles), dispo même agent éteint.
CONSTANTS = {
    "TIMEFRAME_M1": 1, "TIMEFRAME_M2": 2, "TIMEFRAME_M3": 3, "TIMEFRAME_M4": 4, "TIMEFRAME_M5": 5,
    "TIMEFRAME_M6": 6, "TIMEFRAME_M10": 10, "TIMEFRAME_M12": 12, "TIMEFRAME_M15": 15,
    "TIMEFRAME_M20": 20, "TIMEFRAME_M30": 30, "TIMEFRAME_H1": 16385, "TIMEFRAME_H2": 16386,
    "TIMEFRAME_H3": 16387, "TIMEFRAME_H4": 16388, "TIMEFRAME_H6": 16390, "TIMEFRAME_H8": 16392,
    "TIMEFRAME_H12": 16396, "TIMEFRAME_D1": 16408, "TIMEFRAME_W1": 32769, "TIMEFRAME_MN1": 49153,
    "ORDER_TYPE_BUY": 0, "ORDER_TYPE_SELL": 1, "DEAL_TYPE_BUY": 0, "DEAL_TYPE_SELL": 1,
    "DEAL_ENTRY_IN": 0, "DEAL_ENTRY_OUT": 1, "DEAL_ENTRY_INOUT": 2, "DEAL_ENTRY_OUT_BY": 3,
    "POSITION_TYPE_BUY": 0, "POSITION_TYPE_SELL": 1,
}


class AgentOffline(RuntimeError):
    pass


# --------------------------------------------------------------------------- décodage des réponses

_nt_types = {}


def _decode(v):
    if isinstance(v, list):
        return [_decode(x) for x in v]
    if not isinstance(v, dict):
        return v
    if "__tuple__" in v:
        return tuple(_decode(x) for x in v["__tuple__"])
    if "__nt__" in v:
        fields = v["f"]
        key = (v["__nt__"], tuple(fields))
        cls = _nt_types.get(key)
        if cls is None:
            cls = _nt_types[key] = collections.namedtuple(v["__nt__"], list(fields))
        return cls(**{k: _decode(x) for k, x in fields.items()})
    if "__nd__" in v:
        import numpy as np
        dtype = np.dtype([tuple(d) for d in v["__nd__"]])
        return np.array([tuple(r) for r in v["rows"]], dtype=dtype)
    return {k: _decode(x) for k, x in v.items()}


def _encode_arg(v):
    """json.dumps(default=...) : dates -> ISO (l'agent les reconvertit), scalaires numpy -> Python."""
    from datetime import date, datetime
    if isinstance(v, (datetime, date)):
        if not isinstance(v, datetime):
            v = datetime(v.year, v.month, v.day)
        return {"__dt__": v.isoformat()}
    if hasattr(v, "item"):
        return v.item()
    raise TypeError(f"argument MT5 non transmissible : {type(v).__name__}")


# --------------------------------------------------------------------------- connexions agents

class _Agent:
    def __init__(self, ws, loop, info):
        self.ws, self.loop, self.info = ws, loop, info
        self.pending = {}
        self.ids = itertools.count(1)
        self.send_lock = asyncio.Lock()
        self.mt5_lock = threading.RLock()   # un appel MT5 à la fois (voir _bound_call)
        self.attached = None                # terminal sur lequel l'agent est branché ('' = par défaut)

    async def call(self, fn, args, kwargs, delai=CALL_TIMEOUT):
        cid = next(self.ids)
        fut = self.loop.create_future()
        self.pending[cid] = fut
        try:
            async with self.send_lock:
                await self.ws.send_text(json.dumps({"id": cid, "fn": fn, "args": args, "kwargs": kwargs},
                                                 default=_encode_arg))
            return await asyncio.wait_for(fut, delai)
        finally:
            self.pending.pop(cid, None)


_agents = {}                 # profil -> _Agent
_last_error = {}             # profil -> dernier last_error() (agent éteint)
_agents_lock = threading.Lock()
RETOUR_MAX = 12              # s : l'agent se rebranche tout seul en 2-3 s après une microcoupure (Tim 28/12)
_partis = {}                 # profil -> heure (monotonic) de la dernière coupure de son agent


def agent_status():
    with _agents_lock:
        return {k: dict(a.info, connected=True) for k, a in _agents.items()}


def is_connected(profile=None):
    return (profile or profiles.current()) in _agents


def attendre_retour(profile=None):
    """Agent branché ? S'il vient JUSTE de décrocher, attend son retour (RETOUR_MAX s après la coupure, au plus).
    Agent éteint depuis plus longtemps : réponse immédiate. À appeler depuis un fil, jamais depuis la boucle asyncio."""
    prof = profile or profiles.current()
    while prof not in _agents:
        parti = _partis.get(prof)
        if parti is None or time.monotonic() - parti >= RETOUR_MAX:
            return False
        time.sleep(0.2)
    return True


def _remplace(prof, agent):
    """La liaison `agent` a été coupée pendant un appel : un nouvel agent a-t-il pris le relais ?"""
    return _agents.get(prof) is not agent and attendre_retour(prof)


def call(fn, *args, **kwargs):
    """Appel synchrone (depuis un thread : requête web ou poller) -> agent du profil actif."""
    agent = _agents.get(profiles.current())
    if agent is None:
        raise AgentOffline(OFFLINE_ERROR[1])
    return _call_agent(agent, fn, args, kwargs)


def appel_direct(fn, args, delai):
    """Appel à l'agent du profil actif avec son propre délai (ordres à distance, relais_ordres.py)."""
    agent = _agents.get(profiles.current())
    if agent is None:
        raise AgentOffline(OFFLINE_ERROR[1])
    return _call_agent(agent, fn, args, {}, delai)


def _call_agent(agent, fn, args, kwargs, delai=CALL_TIMEOUT):
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        pass                                # normal : on est dans un thread (requête sync / poller)
    else:
        raise RuntimeError("mt5_remote.call ne doit pas être appelé depuis la boucle asyncio")
    fut = asyncio.run_coroutine_threadsafe(agent.call(fn, list(args), kwargs, delai), agent.loop)
    try:
        res = fut.result(delai + 5)
    except Exception as e:
        raise AgentOffline(f"Agent MT5 : {e or type(e).__name__}")
    if "error" in res:
        raise AgentOffline(f"Agent MT5 : {res['error']}")
    return _decode(res.get("result"))


def hist_m1(symbol, start, end):
    """Bougies M1 historiques (histdata_m1.db) lues sur un PC par son agent : les 5 Go ne sont pas
    en ligne. Bougies communes à tous les profils -> agent du profil actif d'abord, puis n'importe
    quel autre agent connecté qui les a. Renvoie [(ts,o,h,l,c), ...] ou None (aucun PC dispo)."""
    prof = profiles.current()
    attendre_retour(prof)
    with _agents_lock:
        agents = sorted(_agents.items(), key=lambda kv: kv[0] != prof)
    for p, agent in agents:
        if not agent.info.get("histdata"):
            continue
        args = (symbol, int(start), int(end))
        try:
            rows = _call_agent(agent, "desk_hist_m1", args, {})
        except AgentOffline:
            if p != prof or not _remplace(p, agent):
                continue
            try:                              # coupure pendant la lecture : un seul nouvel essai
                rows = _call_agent(_agents[p], "desk_hist_m1", args, {})
            except (AgentOffline, KeyError):
                continue
        if rows is not None:
            return [tuple(r) for r in rows]
    return None


def ff_calendar():
    """Calendrier Forex Factory téléchargé par N'IMPORTE QUEL agent connecté (agent >= 1.3) depuis son PC :
    Forex Factory bloque les IP d'hébergeur (Render). Renvoie {"this": json|None, "next": json|None} ou None."""
    with _agents_lock:
        agents = [a for a in _agents.values() if a.info.get("calendar")]
    for agent in agents:
        try:
            res = _call_agent(agent, "desk_ff_calendar", (), {})
        except AgentOffline:
            continue
        if res and res.get("this") is not None:
            return res
    return None


def clip_supported(profile=None):
    """L'agent du profil sait-il lire le presse-papier de son PC ? (agent >= 1.2)"""
    agent = _agents.get(profile or profiles.current())
    return bool(agent and agent.info.get("clip"))


def clip(known="", prime=False):
    """Image du presse-papier du PC de l'agent du profil actif : {"hash", "data"}."""
    agent = _agents.get(profiles.current())
    if agent is None:
        raise AgentOffline(OFFLINE_ERROR[1])
    return _call_agent(agent, "desk_clip", (known or "", bool(prime)), {})


# --------------------------------------------------------------------------- faux module MetaTrader5

# Plusieurs terminaux MT5 sur le même PC : l'agent n'est branché que sur UN terminal à la fois, mais
# plusieurs fils du serveur (poller, Suivi, Telegram…) l'appellent en parallèle, chacun pour son
# terminal. Sans garde, `initialize(path=B)` d'un fil rebranchait l'agent au milieu de la lecture d'un
# autre fil sur A → positions lues sur le mauvais compte (clôtures jamais vues, positions de 2 comptes
# fusionnées). Chaque fil retient donc SON terminal (dernier initialize) et chaque appel est fait sous
# verrou, après avoir rebranché l'agent sur ce terminal si un autre fil l'a déplacé entre-temps.
_tls = threading.local()


def _term_key(kwargs):
    return str((kwargs or {}).get("path") or "").strip().lower()


def _init_kwargs():
    kw = getattr(_tls, "init_kwargs", None)
    return None if kw is None else dict(kw)


def _bound_call(prof, name, args, kwargs):
    agent = _agents.get(prof)
    if agent is None:
        raise AgentOffline(OFFLINE_ERROR[1])
    with agent.mt5_lock:
        if name == "initialize":
            key = _term_key(kwargs)
            _tls.init_kwargs = dict(kwargs)
            if agent.attached == key:
                return True               # déjà branché sur ce terminal : rien à refaire
            ok = _call_agent(agent, "initialize", args, kwargs)
            agent.attached = key if ok else None
            return ok
        if name == "shutdown":
            # On laisse l'agent branché (un autre fil s'en sert peut-être) ; ce fil n'a plus de terminal.
            _tls.init_kwargs = None
            return True
        if name == "last_error":
            # 21/12 : JAMAIS de rebranchement avant last_error — sinon un initialize raté est refait, échoue encore,
            # et la vraie erreur de MT5 était perdue (le desk affichait « MT5 ne répond pas : None »).
            return _call_agent(agent, name, args, kwargs)
        kw0 = _init_kwargs()
        if kw0 is not None and agent.attached != _term_key(kw0):
            ok = _call_agent(agent, "initialize", (), kw0)
            agent.attached = _term_key(kw0) if ok else None
            if not ok:
                raise AgentOffline("Agent MT5 : terminal injoignable")
        try:
            res = _call_agent(agent, name, args, kwargs)
        except AgentOffline:
            agent.attached = None         # terminal fermé / relancé : on se rebranchera au prochain appel
            raise
        if name == "account_info" and res is None:
            agent.attached = None
        return res


class _RemoteMT5(types.ModuleType):
    """Se comporte comme le package MetaTrader5, mais chaque fonction part vers l'agent du PC."""

    def __init__(self):
        super().__init__("MetaTrader5")
        self.__version__ = "remote"

    def __getattr__(self, name):
        if name.isupper():
            if name in CONSTANTS:
                return CONSTANTS[name]
            raise AttributeError(name)
        if name.startswith("_"):
            raise AttributeError(name)

        def remote(*args, **kwargs):
            prof = profiles.current()
            if name == "last_error" and not is_connected(prof):
                return _last_error.get(prof, OFFLINE_ERROR)
            if not attendre_retour(prof):
                _last_error[prof] = OFFLINE_ERROR
                return False if name == "initialize" else (True if name == "shutdown" else None)
            agent = _agents.get(prof)
            try:
                try:
                    return _bound_call(prof, name, args, kwargs)
                except AgentOffline:
                    # Coupure pendant la lecture : UN nouvel essai sur la nouvelle liaison (lecture seule, sans risque ;
                    # les ordres passent par appel_direct, jamais renvoyés).
                    if name == "last_error" or not _remplace(prof, agent):
                        raise
                    return _bound_call(prof, name, args, kwargs)
            except AgentOffline as e:
                _last_error[prof] = (-10005, str(e))
                return False if name == "initialize" else None
        remote.__name__ = name
        return remote


def install():
    """Active le MT5 à distance si le vrai package MetaTrader5 n'est pas là (serveur Linux)."""
    try:
        import MetaTrader5  # noqa: F401  (PC Windows : on garde le vrai)
        return False
    except Exception:
        sys.modules["MetaTrader5"] = _RemoteMT5()
        return True


# --------------------------------------------------------------------------- endpoints agent

router = APIRouter()


def _tokens():
    """Jetons des agents : variables DESK_AGENT_TOKEN_<PROFIL> de Render (les mêmes que pour la V1)."""
    out = {}
    for k, v in os.environ.items():
        if k.startswith("DESK_AGENT_TOKEN_") and v.strip():
            out[k[len("DESK_AGENT_TOKEN_"):].lower()] = v.strip()
    return out


def _profile_for_token(token):
    for prof, tok in _tokens().items():
        if token and secrets.compare_digest(token, tok):
            return prof
    return None


def _bearer(headers):
    h = headers.get("authorization", "")
    return h[7:].strip() if h.lower().startswith("bearer ") else ""


@router.websocket("/agent/ws")
async def agent_ws(ws: WebSocket):
    prof = _profile_for_token(_bearer(ws.headers))
    if not prof:
        await ws.close(code=4401)
        return
    await ws.accept()
    hello = json.loads(await ws.receive_text())
    info = {"profile": prof, "host": str(hello.get("host", ""))[:80],
            "mt5_version": str(hello.get("mt5_version", ""))[:40], "agent_version": str(hello.get("version", ""))[:20],
            "histdata": bool(hello.get("histdata")), "clip": bool(hello.get("clip")),
            "calendar": bool(hello.get("calendar")),
            "ordres": [int(x) for x in hello.get("ordres") or [] if str(x).isdigit()]}     # comptes ouverts aux ordres à distance
    agent = _Agent(ws, asyncio.get_running_loop(), info)
    with _agents_lock:
        old = _agents.get(prof)
        _agents[prof] = agent
    if old:                                # un seul agent par profil : le plus récent gagne
        try:
            await old.ws.close(code=4000)
        except Exception:
            pass
    try:
        while True:
            msg = json.loads(await ws.receive_text())
            fut = agent.pending.get(msg.get("id"))
            if fut and not fut.done():
                fut.set_result(msg)
    except (WebSocketDisconnect, RuntimeError):
        pass
    finally:
        with _agents_lock:
            if _agents.get(prof) is agent:
                del _agents[prof]
                _partis[prof] = time.monotonic()
        for fut in agent.pending.values():
            if not fut.done():
                fut.set_result({"error": "agent déconnecté"})


@router.get("/api/agent/ping")
def agent_ping(request: Request):
    """Appelé par l'agent au démarrage. ready=False : l'agent n'envoie jamais de base (import automatique de la
    V1 inutile ici : la V2 lit les données de la V1 sur le Drive)."""
    prof = _profile_for_token(_bearer(request.headers))
    if not prof:
        raise HTTPException(401, "jeton agent invalide")
    return {"ok": True, "profile": prof, "label": prof.capitalize(), "trades": 1, "market": {}, "ready": False}
