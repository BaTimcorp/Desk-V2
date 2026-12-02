# -*- coding: utf-8 -*-
"""Accès au desk depuis n'importe quel réseau (téléphone, PC de Tim, 4G, autre wifi).

- Sur le PC lui-même (127.0.0.1) : aucun code, comme avant.
- Depuis un autre appareil : code d'accès demandé une fois (cookie 90 jours).
  Le code est créé au 1er lancement dans %USERPROFILE%\\.deskv2\\code_acces.txt (HORS du Drive) et
  affiché dans la fenêtre noire. Pour en changer : supprimer ce fichier et relancer lancer.bat.
- 5 codes faux depuis un même appareil : bloqué 15 minutes.
- Même wifi que le PC : http://<IP du PC>:8800. Autre réseau (4G, chez Tim…) : Tailscale (gratuit),
  qui donne au PC une adresse 100.x.x.x joignable de partout, chiffrée, sans toucher à la box.
⚠️ Ne jamais mettre un tunnel / proxy local devant le desk : il verrait toutes les visites comme
« locales » et le code ne serait plus demandé.
"""
import hashlib
import hmac
import ipaddress
import json
import os
import secrets
import socket
import time
from pathlib import Path

DOSSIER = Path.home() / ".deskv2"
FICHIER = DOSSIER / "code_acces.txt"
COOKIE = "desk_acces"
_echecs = {}            # ip -> [nombre d'échecs, bloqué jusqu'à]


def code():
    if not FICHIER.exists():
        DOSSIER.mkdir(parents=True, exist_ok=True)
        c = f"{secrets.randbelow(10**8):08d}"
        FICHIER.write_text(c[:4] + "-" + c[4:], encoding="utf-8")
    return FICHIER.read_text(encoding="utf-8").strip()


def _jeton():
    return hmac.new(code().replace("-", "").encode(), b"desk-v2", hashlib.sha256).hexdigest()


def local(ip):
    if os.environ.get("DESK_EN_LIGNE", "").strip() not in ("", "0", "non", "false"):
        return False                     # desk en ligne : le code est TOUJOURS demandé
    try:
        return ipaddress.ip_address(ip).is_loopback
    except ValueError:
        return False


def cookie_ok(valeur):
    return bool(valeur) and hmac.compare_digest(valeur, _jeton())


def bloque(ip):
    e = _echecs.get(ip)
    return bool(e and e[1] > time.time())


def essayer(ip, saisi):
    """Vrai si le code est bon (renvoie alors le jeton du cookie), sinon None."""
    if bloque(ip):
        return None
    propre = "".join(ch for ch in (saisi or "") if ch.isdigit())
    if propre and hmac.compare_digest(propre, code().replace("-", "")):
        _echecs.pop(ip, None)
        return _jeton()
    e = _echecs.setdefault(ip, [0, 0])
    e[0] += 1
    if e[0] >= 5:
        e[:] = [0, time.time() + 900]
    return None


def adresses():
    """IPv4 du PC joignables par d'autres appareils : [(ip, type)] avec type = wifi/réseau local ou Tailscale."""
    ips = set()
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ips.add(info[4][0])
    except OSError:
        pass
    try:                                    # IP de la carte qui sort sur internet (aucun paquet envoyé)
        s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        s.connect(("10.255.255.255", 1))
        ips.add(s.getsockname()[0])
        s.close()
    except OSError:
        pass
    out = []
    for ip in sorted(ips):
        a = ipaddress.ip_address(ip)
        if a.is_loopback or a.is_link_local:
            continue
        if a in ipaddress.ip_network("100.64.0.0/10"):
            out.append((ip, "Tailscale (4G, autre wifi, chez Tim...)"))
        elif a.is_private:
            out.append((ip, "meme wifi / meme box que le PC"))
    return sorted(out, key=lambda x: "Tailscale" not in x[1])


def hote(racine):
    """0.0.0.0 (joignable depuis les autres appareils) sauf si config.json dit acces_distant: false."""
    for nom in ("config.json", "config.exemple.json"):
        f = Path(racine) / nom
        if f.exists():
            try:
                if json.loads(f.read_text(encoding="utf-8")).get("acces_distant") is False:
                    return "127.0.0.1"
            except ValueError:
                pass
            break
    return "0.0.0.0"


def afficher(port, racine):
    """Texte de la fenêtre noire (ASCII : la console Windows affiche mal les accents)."""
    print(f"  Sur ce PC          : http://localhost:{port}")
    if hote(racine) == "127.0.0.1":
        print("  Acces depuis un autre appareil : desactive (acces_distant: false dans config.json)")
        return
    ad = adresses()
    for ip, quoi in ad:
        print(f"  Autre appareil     : http://{ip}:{port}   <- {quoi}")
    if not any("Tailscale" in q for _, q in ad):
        print("  Hors de ta box (4G, chez Tim) : installe Tailscale sur ce PC et sur l'autre appareil")
    print(f"  Code d'acces       : {code()}   (demande une seule fois par appareil, jamais sur ce PC)")
    print("  Si Windows demande d'autoriser Python sur le reseau : coche les cases et clique Autoriser.")


PAGE = """<!doctype html><html lang="fr"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>Desk V2 · Connexion</title>
<link rel="icon" href="data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 24 24'%3E%3Cdefs%3E%3ClinearGradient id='g' x1='0' y1='0' x2='1' y2='1'%3E%3Cstop offset='0' stop-color='%233b82f6'/%3E%3Cstop offset='1' stop-color='%238b5cf6'/%3E%3C/linearGradient%3E%3C/defs%3E%3Cpath d='M13 2 3 14h9l-1 8 10-12h-9l1-8z' fill='url(%23g)'/%3E%3C/svg%3E">
<style>
:root{--bg:#070b16;--t1:#e8ecf6;--t2:#94a0b8;--dn:#f87171}
*{box-sizing:border-box}
body{margin:0;min-height:100vh;display:grid;place-items:center;padding:16px;background:var(--bg);color:var(--t1);
font:15px/1.5 Inter,system-ui,-apple-system,"Segoe UI",sans-serif;
background-image:radial-gradient(60% 50% at 20% 10%,rgba(59,130,246,.22),transparent),radial-gradient(50% 50% at 90% 90%,rgba(139,92,246,.2),transparent)}
form{width:100%;max-width:360px;padding:28px 24px;border-radius:20px;background:rgba(255,255,255,.05);
border:1px solid rgba(255,255,255,.1);backdrop-filter:blur(18px);display:flex;flex-direction:column;gap:14px}
h1{margin:0;font-size:20px;display:flex;align-items:center;gap:10px}
i{display:grid;place-items:center;width:34px;height:34px;border-radius:10px;background:linear-gradient(135deg,#3b82f6,#8b5cf6)}
p{margin:0;color:var(--t2);font-size:13.5px}
input{font:inherit;font-size:24px;letter-spacing:.2em;text-align:center;padding:12px;border-radius:12px;color:var(--t1);
background:rgba(0,0,0,.3);border:1px solid rgba(255,255,255,.14);outline:none}
input:focus{border-color:#3b82f6}
button{font:inherit;font-weight:600;padding:12px;border:0;border-radius:12px;color:#fff;cursor:pointer;
background:linear-gradient(90deg,#3b82f6,#8b5cf6)}
.err{color:var(--dn)}
</style></head><body>
<form method="post" action="/connexion">
<h1><i><svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="#fff" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M13 2 3 14h9l-1 8 10-12h-9l1-8z"/></svg></i>Desk V2</h1>
<p>Code d'accès : il s'affiche dans la fenêtre noire du desk, sur le PC de Baptiste.</p>
__MSG__
<input name="code" inputmode="numeric" autocomplete="one-time-code" placeholder="0000-0000" autofocus required>
<button>Entrer</button>
</form></body></html>"""


AIDE_EN_LIGNE = ("Code d'accès : sur ton PC, dans le fichier <b>Mon Drive › Desk V2 en ligne › code_acces.txt</b> "
                 "(G:\\Mon Drive\\Desk V2 en ligne\\code_acces.txt).")


def page(msg=""):
    html = PAGE
    if os.environ.get("DESK_EN_LIGNE", "").strip() not in ("", "0", "non", "false"):
        html = html.replace("Code d'accès : il s'affiche dans la fenêtre noire du desk, sur le PC de Baptiste.", AIDE_EN_LIGNE)
    return html.replace("__MSG__", f'<p class="err">{msg}</p>' if msg else "")


# ------------------------------------------------------------------ code PIN des ordres
# Par défaut le desk est en LECTURE SEULE. Clic sur « Lecture seule » (en bas à gauche) + code PIN =
# ordres activés sur CET appareil (cookie « desk_ordres »), pour 12 h au plus. Relancer le desk
# reverrouille tout (la clé des jetons est tirée au hasard à chaque démarrage).
# Le PIN est créé une fois, depuis le PC lui-même, et rangé HACHÉ dans %USERPROFILE%\.deskv2\pin.json
# (hors du Drive). PIN oublié : supprimer ce fichier sur le PC, puis en créer un nouveau.
FICHIER_PIN = DOSSIER / "pin.json"
COOKIE_ORDRES = "desk_ordres"
DUREE_ORDRES = 12 * 3600
_CLE_SESSION = secrets.token_bytes(32)
_echecs_pin = {}


def pin_defini():
    return FICHIER_PIN.exists()


def _hache(pin, sel):
    return hashlib.pbkdf2_hmac("sha256", pin.encode(), bytes.fromhex(sel), 200_000).hex()


def definir_pin(pin, pin2):
    pin, pin2 = (pin or "").strip(), (pin2 or "").strip()
    if pin_defini():
        raise ValueError("Un code PIN existe déjà (pour le changer : supprimer pin.json sur le PC)")
    if not pin.isdigit() or not 4 <= len(pin) <= 8:
        raise ValueError("Le code PIN doit faire 4 à 8 chiffres")
    if pin != pin2:
        raise ValueError("Les deux codes ne sont pas identiques")
    if len(set(pin)) == 1 or pin in "0123456789" or pin in "9876543210":
        raise ValueError("Code trop simple (1111, 1234…) : choisis-en un autre")
    DOSSIER.mkdir(parents=True, exist_ok=True)
    sel = secrets.token_hex(16)
    FICHIER_PIN.write_text(json.dumps({"sel": sel, "hache": _hache(pin, sel)}), encoding="utf-8")


def _jeton_ordres(fin):
    return f"{fin}.{hmac.new(_CLE_SESSION, str(fin).encode(), hashlib.sha256).hexdigest()}"


def deverrouiller(ip, pin):
    """Bon PIN -> jeton du cookie (valable 12 h, jusqu'au prochain redémarrage du desk). Sinon ValueError."""
    e = _echecs_pin.get(ip)
    if e and e[1] > time.time():
        raise ValueError("Trop d'essais : réessaie dans 15 minutes")
    if not pin_defini():
        raise ValueError("Aucun code PIN : crée-le d'abord sur le PC du desk")
    d = json.loads(FICHIER_PIN.read_text(encoding="utf-8"))
    if not hmac.compare_digest(_hache((pin or "").strip(), d["sel"]), d["hache"]):
        e = _echecs_pin.setdefault(ip, [0, 0])
        e[0] += 1
        if e[0] >= 5:
            e[:] = [0, time.time() + 900]
            raise ValueError("Code faux 5 fois : bloqué 15 minutes")
        raise ValueError(f"Code PIN faux ({5 - e[0]} essai(s) avant blocage)")
    _echecs_pin.pop(ip, None)
    return _jeton_ordres(int(time.time()) + DUREE_ORDRES)


def ordres_debloques(valeur):
    try:
        fin = int((valeur or "").split(".")[0])
    except ValueError:
        return False
    return fin > time.time() and hmac.compare_digest(valeur, _jeton_ordres(fin))
