# -*- coding: utf-8 -*-
"""Démarrage tout-en-un (demande de Baptiste 08/12 : « quand je lance Desk V2 sur mon bureau, ça m'ouvre mes MT5,
mon agent, et le desk tout seul »). Appelé par lancer.bat, sous Windows seulement.

  python -m app.demarrage preparer       -> ouvre les MT5 des comptes de config.json qui ne sont pas déjà ouverts,
                                            puis l'agent MT5 (desk en ligne) s'il ne tourne pas déjà ;
  python -m app.demarrage ouvrir <port>  -> attend que le desk réponde, puis l'ouvre dans le navigateur.

Rien n'est jamais fermé ici : seulement des programmes ouverts s'ils manquent.
L'agent est cherché une fois (dossier contenant desk_agent.py et lancer_agent.bat : Bureau, Téléchargements,
Documents…), puis son chemin est retenu dans %USERPROFILE%\\.deskv2\\agent.txt (« agent » dans config.json
pour l'imposer, "" pour ne jamais le lancer).
"""
import json
import os
import subprocess
import sys
import time
from pathlib import Path

RACINE = Path(__file__).resolve().parent.parent
MEMO_AGENT = Path.home() / ".deskv2" / "agent.txt"
DETACHE = 0x00000008 | 0x00000200           # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP : survit à la fenêtre noire


def _config():
    for nom in ("config.json", "config.exemple.json"):
        f = RACINE / nom
        if f.exists():
            try:
                return json.loads(f.read_text(encoding="utf-8"))
            except ValueError:
                return {}
    return {}


def _processus():
    """[(chemin de l'exe, ligne de commande)] de tous les programmes ouverts (PowerShell, sans dépendance)."""
    cmd = ("Get-CimInstance Win32_Process | Select-Object ExecutablePath, CommandLine | "
           "ConvertTo-Json -Compress")
    try:
        sortie = subprocess.run(["powershell", "-NoProfile", "-Command", cmd], capture_output=True, text=True,
                                timeout=60).stdout
        lst = json.loads(sortie or "[]")
    except (OSError, ValueError, subprocess.SubprocessError):
        return []
    lst = lst if isinstance(lst, list) else [lst]
    return [((p.get("ExecutablePath") or "").lower(), (p.get("CommandLine") or "").lower()) for p in lst]


def _comptes_termines():
    """Comptes prop firm terminés (phase passée : un autre compte est leur « suite », ou marqués réussi / perdu / fermé,
    Baptiste 29/12) : leur MT5 n'est plus ouvert au démarrage. Lu dans desk.db en lecture seule."""
    import sqlite3
    base = Path(os.environ.get("DESKV2_DATA") or (Path.home() / ".deskv2" / "data")) / "desk.db"
    if not base.exists():
        return set()
    try:
        con = sqlite3.connect(f"file:{base.as_posix()}?mode=ro", uri=True)
        try:
            lignes = con.execute("SELECT valeur FROM meta WHERE cle LIKE 'reglages:%'").fetchall()
        finally:
            con.close()
    except sqlite3.Error:
        return set()
    out = set()
    for (v,) in lignes:
        try:
            d = json.loads(v or "{}") or {}
        except ValueError:
            continue
        for nom, r in d.items():
            r = r or {}
            if r.get("suite_de") and r["suite_de"] != nom:
                out.add(r["suite_de"])
            if r.get("statut") in ("reussi", "perdu", "ferme"):
                out.add(nom)
    return out


def ouvrir_mt5(procs):
    vus, finis = set(), _comptes_termines()
    for c in _config().get("comptes") or []:
        if c.get("nom") in finis:
            print(f"  MT5 « {c.get('nom')} » : compte terminé, pas ouvert")
            continue
        chemin = (c.get("terminal") or "").strip()
        if not chemin or chemin.lower() in vus:
            continue
        vus.add(chemin.lower())
        if not os.path.exists(chemin):
            print(f"  MT5 « {c.get('nom')} » : terminal introuvable ({chemin})")
            continue
        if any(exe == os.path.normcase(os.path.abspath(chemin)).lower() for exe, _ in procs):
            print(f"  MT5 « {c.get('nom')} » : déjà ouvert")
            continue
        subprocess.Popen([chemin], cwd=os.path.dirname(chemin), creationflags=DETACHE, close_fds=True)
        print(f"  MT5 « {c.get('nom')} » : ouvert")


def _chercher_agent():
    maison = Path.home()
    bases = [maison / "Desktop", maison / "Bureau", maison / "OneDrive" / "Desktop", maison / "OneDrive" / "Bureau",
             maison / "Downloads", maison / "Téléchargements", maison / "Documents", maison]
    for base in bases:
        if not base.is_dir():
            continue
        profondeur = 1 if base == maison else 3
        pile = [(base, 0)]
        while pile:
            d, n = pile.pop()
            try:
                if (d / "desk_agent.py").is_file() and (d / "lancer_agent.bat").is_file():
                    return d
                if n < profondeur:
                    pile += [(x, n + 1) for x in d.iterdir()
                             if x.is_dir() and not x.name.startswith((".", "$")) and x.name not in ("AppData", "node_modules")]
            except OSError:
                continue
    return None


def ouvrir_agent(procs):
    c = _config()
    if "agent" in c and not (c.get("agent") or "").strip():
        return                                           # « agent » vide dans config.json : jamais lancé
    if any("desk_agent.py" in ligne for _, ligne in procs):
        print("  Agent MT5 : déjà lancé")
        return
    d = Path(c["agent"]) if (c.get("agent") or "").strip() else None
    if not d and MEMO_AGENT.exists():
        d = Path(MEMO_AGENT.read_text(encoding="utf-8").strip())
    if not d or not (d / "lancer_agent.bat").is_file():
        d = _chercher_agent()
        if d:
            MEMO_AGENT.parent.mkdir(parents=True, exist_ok=True)
            MEMO_AGENT.write_text(str(d), encoding="utf-8")
    if not d:
        print("  Agent MT5 : introuvable sur ce PC (dossier avec desk_agent.py et lancer_agent.bat)")
        return
    subprocess.Popen(f'start "Agent MT5" /min cmd /c "{d / "lancer_agent.bat"}"', cwd=str(d), shell=True)
    print(f"  Agent MT5 : lancé ({d})")


def ouvrir_desk(port):
    import urllib.request
    import webbrowser
    url = f"http://localhost:{port}"
    for _ in range(120):                                 # 2 minutes au plus (1re installation, PC lent…)
        try:
            with urllib.request.urlopen(url + "/healthz", timeout=2):
                break
        except Exception:
            time.sleep(1)
    webbrowser.open(url)


if __name__ == "__main__":
    if os.name != "nt":
        sys.exit(0)
    action = sys.argv[1] if len(sys.argv) > 1 else ""
    if action == "preparer":
        print("Ouverture de MT5 et de l'agent...")
        p = _processus()
        try:
            ouvrir_mt5(p)
        except Exception as e:
            print(f"  MT5 : {e}")
        try:
            if any(_config().get("comptes") or []):
                time.sleep(3)                            # laisse MT5 démarrer avant que l'agent s'y branche
            ouvrir_agent(_processus() or p)
        except Exception as e:
            print(f"  Agent MT5 : {e}")
    elif action == "ouvrir":
        ouvrir_desk(int(sys.argv[2]) if len(sys.argv) > 2 else 8800)
