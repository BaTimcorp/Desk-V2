"""Note A→D calculée d'un trade (Cerveau › Plan de trading : risque adaptatif A ×1,25 · B ×1 · C ×1 · D ×0,75).
Repris tel quel de la V1 (main.py `_grade_of`, étude du Terminal Tim du 22/11/2026 sur 693 trades) :
 - surextension = écart de force des 2 devises sur 20 jours, dans le sens du trade (force d'une devise = moyenne,
   sur ses 7 paires, de rendement 20 j ÷ amplitude moyenne 20 j) ; « étirée » si ≥ 3,42 ;
 - impulsion = dernière impulsion dans le sens du trade sur les 48 dernières H1 terminées, en ATR H1 ;
   grosse ≥ 8,51, petite < 6,87.
 A = pas étirée + grosse · B = pas étirée, moyenne · C = pas étirée + petite, ou étirée + grosse · D = étirée + moyenne/petite.
`lire(paire, tf, debut_utc, fin_utc)` → bougies [{t UTC, o, h, l, c}] (MT5 via l'agent). Lecture seule."""
from datetime import datetime, timedelta, timezone

EXT, GROSSE, PETITE = 3.42, 8.51, 6.87
TEXTE = {"A": "pas étirée + grosse impulsion", "B": "pas étirée, impulsion moyenne",
         "C": "pas étirée + petite impulsion, ou étirée + grosse impulsion", "D": "paire étirée + impulsion moyenne / petite"}


def lettre(gap, imp):
    et, big, small = gap >= EXT, imp >= GROSSE, imp < PETITE
    if not et:
        return "A" if big else "B" if not small else "C"
    return "C" if big else "D"


def calculer(pair, achat, entree_utc, paires, lire):
    """(lettre, {gap, imp}) ou (None, {"err": raison})."""
    pair = pair.upper()[:6]
    if pair not in paires:
        return None, {"err": f"{pair} hors des 28 paires notées"}
    d = 1 if achat else -1
    jour_e = datetime.fromtimestamp(entree_utc, timezone.utc).date()
    force = {}
    for cur in (pair[:3], pair[3:]):
        vals = []
        for p2 in paires:
            if cur not in (p2[:3], p2[3:]):
                continue
            try:
                b = lire(p2, "D1", entree_utc - 45 * 86400, entree_utc)
            except Exception:
                continue
            # bougie D1 = journée serveur (UTC+2/+3) : +3 h retrouve la date du jour de bourse
            b = [x for x in b if x["h"] > x["l"] and datetime.fromtimestamp(x["t"] + 3 * 3600, timezone.utc).date() < jour_e][-21:]
            if len(b) < 21:
                continue
            atr = sum((x["h"] - x["l"]) / x["c"] for x in b[-20:]) / 20
            if not atr:
                continue
            r = (b[-1]["c"] / b[0]["c"] - 1) / atr
            vals.append(r if p2[:3] == cur else -r)
        if len(vals) < 5:
            return None, {"err": f"bougies D1 manquantes pour {cur} ({len(vals)}/7 paires lues sur MT5)"}
        force[cur] = sum(vals) / len(vals)
    gap = d * (force[pair[:3]] - force[pair[3:]])
    h1 = [x for x in lire(pair, "H1", entree_utc - 6 * 86400, entree_utc) if x["t"] + 3600 <= entree_utc and x["h"] > x["l"]][-48:]
    if len(h1) < 40:
        return None, {"err": f"bougies H1 manquantes sur {pair} ({len(h1)}/48)"}
    H, L = [x["h"] for x in h1], [x["l"] for x in h1]
    atr = sum(h - l for h, l in zip(H, L)) / len(h1)
    if d > 0:
        ip = max(range(len(H)), key=lambda i: H[i]); s0 = min(range(ip + 1), key=lambda i: L[i]); imp = (H[ip] - L[s0]) / atr
    else:
        ip = min(range(len(L)), key=lambda i: L[i]); s0 = max(range(ip + 1), key=lambda i: H[i]); imp = (H[s0] - L[ip]) / atr
    return lettre(gap, imp), {"gap": round(gap, 2), "imp": round(imp, 2)}


def explication(info):
    if not info or info.get("gap") is None:
        return ""
    return (("paire étirée" if info["gap"] >= EXT else "paire pas étirée") + f" ({info['gap']:.2f})" + " + "
            + ("grosse" if info["imp"] >= GROSSE else "petite" if info["imp"] < PETITE else "moyenne") + f" impulsion ({info['imp']:.1f} ATR)")
