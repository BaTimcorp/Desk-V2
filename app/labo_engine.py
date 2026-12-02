# ===== Desk Trading — Labo : moteur de replay des bougies M1 (cœur partagé) =====
# Première brique : MAE / MFE et métriques d'excursion, dérivées automatiquement des bougies
# M1 entre l'entrée et la sortie réelle d'un trade. Fonction PURE (aucune I/O, aucune dépendance
# au fuseau machine) : on travaille dans l'échelle des bougies avec entry_ts comme ancre, comme
# mm_compute. Les détecteurs (englobante/FVG/IFVG), le BE/trailing et la liquidité viendront se
# brancher ici plus tard, sur le même parcours de bougies.
#
# Définitions (validées par Tim) — tout en R = distance ÷ |entrée − stop| :
#   MAE = pire excursion CONTRE le trade (≤ 0)      MFE = meilleur pic FAVORABLE (≥ 0)
#   capté = R réalisé ÷ MFE (part du mouvement max prise, en %)
#   délai avant que ça travaille = minutes jusqu'au 1er +1R favorable touché
#   ré-excursion = combien on rend depuis le pic (MFE − plus bas favorable APRÈS le pic)


import json


def compute_excursion(entry, stop, direction, exit_price, candles, entry_ts, exit_ts=None,
                      work_threshold=1.0):
    """candles = [{t,o,h,l,c}] (t = échelle bougies) ; entry_ts = t exact de l'entrée (ancre).
    Fenêtre = [entry_ts, exit_ts] (sortie réelle) ; si exit_ts absent → jusqu'à la dernière bougie.
    Renvoie un dict de métriques (lecture seule) ou {error}."""
    if not entry or not stop or entry == stop:
        return {"error": "Entrée/stop manquants ou identiques."}
    cands = sorted((c for c in candles if c.get("t") is not None), key=lambda c: c["t"])
    if not cands:
        return {"error": "Aucune bougie."}
    sign = -1 if direction == "short" else 1
    risk = abs(entry - stop)
    end_ts = exit_ts if exit_ts is not None else cands[-1]["t"]
    if end_ts < entry_ts:
        end_ts = entry_ts

    def fav(price):   # excursion favorable d'un prix, en R (positif = dans mon sens)
        return sign * (price - entry) / risk

    mfe = None          # meilleur R favorable
    mae = None          # pire R (adverse)
    mfe_ts = entry_ts
    work_ts = None      # 1er +work_threshold R favorable
    n = 0
    for c in cands:
        ts = c["t"]
        if ts < entry_ts:
            continue
        if ts > end_ts:
            break
        n += 1
        # extrême favorable / adverse de la bougie selon le sens
        cf = fav(c["h"]) if sign > 0 else fav(c["l"])   # favorable = high (long) / low (short)
        ca = fav(c["l"]) if sign > 0 else fav(c["h"])   # adverse   = low (long)  / high (short)
        if mfe is None or cf > mfe:
            mfe, mfe_ts = cf, ts
        if mae is None or ca < mae:
            mae = ca
        if work_ts is None and cf >= work_threshold:
            work_ts = ts

    if n == 0:
        return {"error": "Aucune bougie sur la période du trade."}

    # ré-excursion : plus bas favorable dans les bougies STRICTEMENT APRÈS le pic → combien
    # on a rendu depuis le sommet (0 si le pic est la dernière bougie).
    min_fav_after = mfe
    for c in cands:
        ts = c["t"]
        if ts <= mfe_ts or ts > end_ts:
            continue
        lo = fav(c["l"]) if sign > 0 else fav(c["h"])   # extrême bas favorable de la bougie
        if lo < min_fav_after:
            min_fav_after = lo
    reexcursion = (mfe - min_fav_after) if mfe is not None else None

    realized = round(sign * (exit_price - entry) / risk, 2) if exit_price else None
    # capté = part du MFE réellement prise ; seulement si une vraie opportunité a existé (MFE ≥ 0,5R),
    # sinon un MFE minuscule donne un % aberrant. Peut être négatif (gain rendu → perte).
    capte = None
    if realized is not None and mfe is not None and mfe >= 0.5:
        capte = round(100 * realized / mfe)

    return {
        "mae_r": round(mae, 2),
        "mfe_r": round(mfe, 2),
        "realized_r": realized,
        "capte": capte,                                   # % du MFE réellement pris
        "work_delay_min": round((work_ts - entry_ts) / 60) if work_ts is not None else None,
        "reexcursion_r": round(reexcursion, 2) if reexcursion is not None else None,
        "n_candles": n,
    }


def compute_race(entry, stop, tp, direction, candles, entry_ts, end_ts):
    """Course TP / SL : jusqu'où le prix est allé vers le TP (fraction de la distance entrée→TP) et vers
    le stop (fraction de la distance entrée→stop) AVANT que l'un des deux soit touché (ou fin de fenêtre).
    Même bougie TP et stop → stop (prudent). Renvoie {tp, sl, end: tp|sl|cut} ou None."""
    if not entry or not stop or not tp or entry == stop:
        return None
    sign = -1 if direction == "short" else 1
    dtp, dsl = sign * (tp - entry), sign * (entry - stop)
    if dtp <= 0 or dsl <= 0:
        return None
    mt = ms = 0.0
    end = "cut"
    n = 0
    for c in sorted((c for c in candles if c.get("t") is not None), key=lambda c: c["t"]):
        if c["t"] < entry_ts:
            continue
        if c["t"] > end_ts:
            break
        n += 1
        fav = sign * ((c["h"] if sign > 0 else c["l"]) - entry) / dtp
        adv = sign * (entry - (c["l"] if sign > 0 else c["h"])) / dsl
        ms = max(ms, adv)
        if ms >= 1:
            end = "sl"
            break
        mt = max(mt, fav)
        if mt >= 1:
            end = "tp"
            break
    if not n:
        return None
    return {"tp": round(min(mt, 1), 3), "sl": round(min(ms, 1), 3), "end": end}


# ===== Détecteurs de déclencheurs d'entrée (comparateur d'entrées) =====
# Fonctions pures sur des bougies [{t,o,h,l,c}]. Les UT M3/M5/M8/M15 se fabriquent depuis le M1
# par agrégation (MT5 n'a pas de M8 natif → tout est construit depuis le M1, cohérent).

def aggregate_candles(m1, minutes):
    """Agrège des bougies M1 en bougies de `minutes`. Renvoie une liste triée par t."""
    src = sorted((c for c in m1 if c.get("t") is not None), key=lambda c: c["t"])
    if minutes <= 1:
        return src
    step = minutes * 60
    buckets = {}
    order = []
    for c in src:
        key = c["t"] // step
        b = buckets.get(key)
        if b is None:
            buckets[key] = {"t": key * step, "o": c["o"], "h": c["h"], "l": c["l"], "c": c["c"]}
            order.append(key)
        else:
            b["h"] = max(b["h"], c["h"])
            b["l"] = min(b["l"], c["l"])
            b["c"] = c["c"]
    return [buckets[k] for k in sorted(order)]


def detect_engulfings(candles, direction):
    """Englobantes « changement de flux » : bougie contre-tendance, puis bougie dans le sens dont la
    CLÔTURE dépasse la mèche (extrême) de la précédente. Renvoie [{t, price, i}] (price = clôture)."""
    sign = -1 if direction == "short" else 1
    cs = sorted(candles, key=lambda c: c["t"])
    out = []
    for i in range(1, len(cs)):
        p, c = cs[i - 1], cs[i]
        if sign > 0:
            if p["c"] < p["o"] and c["c"] > c["o"] and c["c"] > p["h"]:
                out.append({"t": c["t"], "price": c["c"], "i": i})
        else:
            if p["c"] > p["o"] and c["c"] < c["o"] and c["c"] < p["l"]:
                out.append({"t": c["t"], "price": c["c"], "i": i})
    return out


def detect_fvgs(candles, direction, min_size=0.0):
    """FVG 3 bougies. Long : haut(b1) < bas(b3) → gap [haut b1 → bas b3]. Short : bas(b1) > haut(b3).
    Renvoie [{t, top, bottom, size}] (t = formation = 3e bougie)."""
    sign = -1 if direction == "short" else 1
    cs = sorted(candles, key=lambda c: c["t"])
    out = []
    for i in range(2, len(cs)):
        a, c3 = cs[i - 2], cs[i]
        if sign > 0 and a["h"] < c3["l"]:
            size = c3["l"] - a["h"]
            if size >= min_size:
                out.append({"t": c3["t"], "top": round(c3["l"], 6), "bottom": round(a["h"], 6), "size": round(size, 6)})
        elif sign < 0 and a["l"] > c3["h"]:
            size = a["l"] - c3["h"]
            if size >= min_size:
                out.append({"t": c3["t"], "top": round(a["l"], 6), "bottom": round(c3["h"], 6), "size": round(size, 6)})
    return out


def find_engulfing_in_zone(candles, entry, stop, direction, wick=True, entry_ts=None):
    """1re englobante formée DANS la zone [entrée↔stop] (le retracement), à partir de `entry_ts`
    (borne basse = heure d'entrée ; sinon depuis le début). Renvoie {t, price, ret_extreme, depth} ou None.
    ⚠️ `entry_ts` OBLIGATOIRE en pratique : le contexte charge ~2 j AVANT l'entrée → sans borne, on
    ancre l'entrée alternative sur une englobante historique (bug corrigé 2026-08-06).
      - price      = clôture de l'englobante (= prix d'entrée alternatif)
      - ret_extreme= creux (long) / sommet (short) le plus profond du retracement jusqu'à l'englobante
                     (base du SL B = 2 pips au-delà)
      - depth      = enfoncement dans la zone, 0 (bord entrée) → 1 (bord stop)
    `wick=True` (défaut) : la clôture doit dépasser la MÈCHE (high/low) de la bougie précédente
    (englobante forte). `wick=False` : elle doit seulement dépasser le CORPS (open) de la précédente
    (englobante « corps », plus souple → déclenche plus tôt).
    None si le stop est touché avant l'englobante (invalidé) ou si aucune englobante en zone.
    L'englobante peut CLÔTURER hors de la zone (règle Tim) ; seule sa formation doit être en zone."""
    sign = 1 if direction != "short" else -1
    cs = sorted(candles, key=lambda c: c["t"])
    if entry_ts is not None:
        cs = [c for c in cs if c["t"] >= entry_ts]   # ne pas scanner le contexte pré-entrée
    band = abs(entry - stop) or 1e-9
    ret_extreme = None
    for i in range(len(cs)):
        c = cs[i]
        if sign > 0:
            if c["l"] <= stop:                       # stop touché avant confirmation = invalidé
                return None
            if c["l"] <= entry:                      # bougie dans la zone → suit le creux
                ret_extreme = c["l"] if ret_extreme is None else min(ret_extreme, c["l"])
            if i >= 1:
                p = cs[i - 1]
                ref = p["h"] if wick else p["o"]     # mèche (high) ou corps (open) de la précédente
                if c["l"] <= entry and p["c"] < p["o"] and c["c"] > c["o"] and c["c"] > ref:
                    lo = ret_extreme if ret_extreme is not None else c["l"]
                    depth = max(0.0, min(1.0, (entry - lo) / band))
                    return {"t": c["t"], "price": c["c"], "ret_extreme": lo, "depth": round(depth, 2)}
        else:
            if c["h"] >= stop:
                return None
            if c["h"] >= entry:
                ret_extreme = c["h"] if ret_extreme is None else max(ret_extreme, c["h"])
            if i >= 1:
                p = cs[i - 1]
                ref = p["l"] if wick else p["o"]     # mèche (low) ou corps (open) de la précédente
                if c["h"] >= entry and p["c"] > p["o"] and c["c"] < c["o"] and c["c"] < ref:
                    hi = ret_extreme if ret_extreme is not None else c["h"]
                    depth = max(0.0, min(1.0, (hi - entry) / band))
                    return {"t": c["t"], "price": c["c"], "ret_extreme": hi, "depth": round(depth, 2)}
    return None


def find_fvg_rejection_in_zone(candles, entry, stop, direction, min_size=0.0, entry_ts=None):
    """1er rebond dans une FVG (du sens) formée DANS la zone : le prix revient dans la FVG et une
    bougie RÉAGIT dans le sens SANS invalider la FVG (long : ne clôture pas sous le bas de la FVG).
    Entrée = clôture de la bougie de rejet (peut clôturer hors zone). Renvoie {t,price,ret_extreme,
    depth,fvg} ou None (stop touché avant = invalidé, ou aucun rebord valide).
    `entry_ts` = borne basse (heure d'entrée) → ne pas scanner le contexte pré-entrée (bug 2026-08-06)."""
    sign = 1 if direction != "short" else -1
    cs = sorted(candles, key=lambda c: c["t"])
    if entry_ts is not None:
        cs = [c for c in cs if c["t"] >= entry_ts]
    band = abs(entry - stop) or 1e-9
    ret_extreme = None
    active = []
    for i in range(len(cs)):
        c = cs[i]
        if sign > 0:
            if c["l"] <= stop:
                return None
            if c["l"] <= entry:
                ret_extreme = c["l"] if ret_extreme is None else min(ret_extreme, c["l"])
            if i >= 2:
                a, c3 = cs[i - 2], cs[i]
                if a["h"] < c3["l"]:                       # FVG haussière [a.h → c3.l]
                    top, bottom = c3["l"], a["h"]
                    if (top - bottom) >= min_size and bottom < entry and top > stop:
                        active.append({"top": top, "bottom": bottom, "born": i})
            if c["c"] > c["o"]:                            # bougie de rejet haussière
                for f in active:
                    if i > f["born"] and c["l"] <= f["top"] and c["c"] >= f["bottom"]:
                        lo = ret_extreme if ret_extreme is not None else c["l"]
                        depth = max(0.0, min(1.0, (entry - lo) / band))
                        return {"t": c["t"], "price": c["c"], "ret_extreme": lo,
                                "depth": round(depth, 2), "fvg": [round(f["bottom"], 6), round(f["top"], 6)],
                                "fvg_t": cs[f["born"]]["t"]}
        else:
            if c["h"] >= stop:
                return None
            if c["h"] >= entry:
                ret_extreme = c["h"] if ret_extreme is None else max(ret_extreme, c["h"])
            if i >= 2:
                a, c3 = cs[i - 2], cs[i]
                if a["l"] > c3["h"]:                       # FVG baissière [c3.h → a.l]
                    top, bottom = a["l"], c3["h"]
                    if (top - bottom) >= min_size and top > entry and bottom < stop:
                        active.append({"top": top, "bottom": bottom, "born": i})
            if c["c"] < c["o"]:
                for f in active:
                    if i > f["born"] and c["h"] >= f["bottom"] and c["c"] <= f["top"]:
                        hi = ret_extreme if ret_extreme is not None else c["h"]
                        depth = max(0.0, min(1.0, (hi - entry) / band))
                        return {"t": c["t"], "price": c["c"], "ret_extreme": hi,
                                "depth": round(depth, 2), "fvg": [round(f["bottom"], 6), round(f["top"], 6)],
                                "fvg_t": cs[f["born"]]["t"]}
    return None


def find_confluence_fvg_eng(candles, entry, stop, direction, tf_htf, tf_ltf, min_size=0.0, wick=True, entry_ts=None):
    """CONFLUENCE MULTI-UT : une FVG sur `tf_htf` (haute) qui chevauche la zone [entrée↔stop], ET une
    englobante `tf_ltf` (basse) dont la CLÔTURE tombe DEDANS (formée après la FVG). = le contexte HTF
    (FVG) + le déclencheur précis LTF (englobante) à l'intérieur. Entrée = clôture de l'englobante LTF ;
    SL (ret_extreme) = creux LTF le plus profond dans la FVG (stop serré). None si rien.
    Renvoie {t, price, ret_extreme, depth, fvg:[bas,haut], fvg_t, tf_htf, tf_ltf}.
    `entry_ts` = borne basse (heure d'entrée) → FVG et englobante APRÈS l'entrée (bug 2026-08-06)."""
    sign = 1 if direction != "short" else -1
    band = abs(entry - stop) or 1e-9
    lo_z, hi_z = min(entry, stop), max(entry, stop)
    htf_c = aggregate_candles(candles, tf_htf)
    ltf_c = aggregate_candles(candles, tf_ltf)
    if entry_ts is not None:
        htf_c = [c for c in htf_c if c["t"] >= entry_ts]
        ltf_c = [c for c in ltf_c if c["t"] >= entry_ts]
    fvgs = [f for f in detect_fvgs(htf_c, direction, min_size)
            if f["bottom"] <= hi_z and f["top"] >= lo_z]          # FVG HTF qui touche la zone
    if not fvgs:
        return None
    lc = sorted(ltf_c, key=lambda c: c["t"])
    for f in fvgs:
        top, bottom = f["top"], f["bottom"]
        ret_extreme = None
        for i in range(1, len(lc)):
            c, p = lc[i], lc[i - 1]
            if c["t"] < f["t"]:                                  # englobante APRÈS la formation de la FVG
                continue
            if (c["l"] <= stop) if sign > 0 else (c["h"] >= stop):
                break                                            # stop touché → on abandonne cette FVG
            if sign > 0 and c["l"] <= top:
                ret_extreme = c["l"] if ret_extreme is None else min(ret_extreme, c["l"])
            elif sign < 0 and c["h"] >= bottom:
                ret_extreme = c["h"] if ret_extreme is None else max(ret_extreme, c["h"])
            if sign > 0:
                ref = p["h"] if wick else p["o"]
                eng = p["c"] < p["o"] and c["c"] > c["o"] and c["c"] > ref
            else:
                ref = p["l"] if wick else p["o"]
                eng = p["c"] > p["o"] and c["c"] < c["o"] and c["c"] < ref
            if eng and bottom <= c["c"] <= top:                  # englobante ET clôture DANS la FVG
                ext = ret_extreme if ret_extreme is not None else (c["l"] if sign > 0 else c["h"])
                depth = (entry - ext) / band if sign > 0 else (ext - entry) / band
                return {"t": c["t"], "price": c["c"], "ret_extreme": ext,
                        "depth": round(max(0.0, min(1.0, depth)), 2),
                        "fvg": [round(bottom, 6), round(top, 6)], "fvg_t": f["t"],
                        "tf_htf": tf_htf, "tf_ltf": tf_ltf}
    return None


# ===== BE optimizer : rejoue le trade réel avec un break-even à différents seuils =====
def simulate_be(candles, entry, stop, direction, entry_ts, exit_ts,
                be_threshold_r, be_r, real_result_r):
    """Rejoue le trade réel (entrée/stop) en appliquant un break-even : dès que le MFE atteint
    be_threshold_r (en R), le stop passe à entry + be_r (2 pips). Renvoie le R résultant :
      - stop d'origine touché AVANT activation → −1R
      - BE touché après activation → be_r (scratch)
      - sinon tenu jusqu'à la sortie → real_result_r (résultat réel).
    Fenêtre = [entry_ts, exit_ts]."""
    if not entry or not stop or entry == stop:
        return real_result_r
    sign = -1 if direction == "short" else 1
    risk = abs(entry - stop)
    be_price = entry + sign * be_r * risk
    cs = sorted((c for c in candles if c.get("t") is not None), key=lambda c: c["t"])
    be_active = False
    for c in cs:
        ts = c["t"]
        if ts < entry_ts:
            continue
        if exit_ts is not None and ts > exit_ts:
            break
        if sign > 0:
            hi = (c["h"] - entry) / risk
            if not be_active:
                if c["l"] <= stop:
                    return -1.0
                if hi >= be_threshold_r:
                    be_active = True
            elif c["l"] <= be_price:
                return round(be_r, 2)
        else:
            hi = (entry - c["l"]) / risk
            if not be_active:
                if c["h"] >= stop:
                    return -1.0
                if hi >= be_threshold_r:
                    be_active = True
            elif c["h"] >= be_price:
                return round(be_r, 2)
    return real_result_r


def simulate_trailing_r(candles, entry, stop, direction, entry_ts, exit_ts,
                        real_result_r, dist_r, start_r=1.0):
    """Trailing « par R » : après +start_r R atteint, le stop suit à dist_r R DERRIÈRE le pic (MFE).
    Renvoie le R : stop d'origine touché avant activation → −1R ; trail touché → R au niveau du
    trail ; sinon tenu jusqu'à la sortie → real_result_r. Fenêtre = [entry_ts, exit_ts]."""
    if not entry or not stop or entry == stop:
        return real_result_r
    sign = -1 if direction == "short" else 1
    risk = abs(entry - stop)
    cs = sorted((c for c in candles if c.get("t") is not None), key=lambda c: c["t"])
    active = False
    peak = entry
    trail = stop
    for c in cs:
        ts = c["t"]
        if ts < entry_ts:
            continue
        if exit_ts is not None and ts > exit_ts:
            break
        if sign > 0:
            if not active:
                if c["l"] <= stop:
                    return -1.0
                if (c["h"] - entry) / risk >= start_r:
                    active = True
                    peak = max(peak, c["h"])
                    trail = peak - dist_r * risk
            else:
                if c["l"] <= trail:
                    return round((trail - entry) / risk, 2)
                if c["h"] > peak:
                    peak = c["h"]
                    trail = max(trail, peak - dist_r * risk)
        else:
            if not active:
                if c["h"] >= stop:
                    return -1.0
                if (entry - c["l"]) / risk >= start_r:
                    active = True
                    peak = min(peak, c["l"])
                    trail = peak + dist_r * risk
            else:
                if c["h"] >= trail:
                    return round((entry - trail) / risk, 2)
                if c["l"] < peak:
                    peak = c["l"]
                    trail = min(trail, peak + dist_r * risk)
    return real_result_r


def simulate_partial(candles, entry, stop, direction, entry_ts, end_ts, take_profit,
                     legs, be_after_first=True):
    """SORTIES ÉCHELONNÉES : la position est découpée en tranches `legs` = [(cible, fraction), …] où
    cible = un multiple de R (float, ex 1.0 → entry+1R) ou 'TP' (le take-profit). Chaque tranche se
    banque à SA cible ; après la 1re tranche banquée, le stop des tranches restantes passe à BE
    (entrée) si `be_after_first`. Stop/BE touché → les restantes sortent là. À `end_ts` (clôture
    forcée : news/21h/mer/ven), les tranches encore ouvertes sortent au dernier prix. Renvoie le R
    PONDÉRÉ total (Σ fraction·R_tranche). Fenêtre = [entry_ts, end_ts]."""
    if not entry or not stop or entry == stop:
        return 0.0
    sign = -1 if direction == "short" else 1
    risk = abs(entry - stop)

    def tgt_price(c):
        return take_profit if c == "TP" else entry + sign * c * risk

    open_legs = []
    for c, frac in legs:
        p = tgt_price(c)
        if p is None:                       # 'TP' mais pas de take-profit → court jusqu'à end_ts
            open_legs.append({"tgt": None, "frac": frac, "r": None})
        else:
            open_legs.append({"tgt": p, "frac": frac, "r": sign * (p - entry) / risk})
    banked = 0.0
    cur_stop = stop
    banked_any = False
    cs = sorted((c for c in candles if c.get("t") is not None), key=lambda c: c["t"])
    for cd in cs:
        ts = cd["t"]
        if ts < entry_ts:
            continue
        if end_ts is not None and ts > end_ts:
            break
        # 1) stop / BE touché d'abord (prudent) → toutes les tranches restantes sortent au stop courant
        if (cd["l"] <= cur_stop) if sign > 0 else (cd["h"] >= cur_stop):
            r_stop = sign * (cur_stop - entry) / risk       # −1 si stop d'origine, ~0 si BE
            banked += sum(l["frac"] * r_stop for l in open_legs)
            open_legs = []
            break
        # 2) cibles touchées → banque la tranche
        for leg in list(open_legs):
            if leg["tgt"] is None:
                continue
            if (cd["h"] >= leg["tgt"]) if sign > 0 else (cd["l"] <= leg["tgt"]):
                banked += leg["frac"] * leg["r"]
                open_legs.remove(leg)
                banked_any = True
        if banked_any and be_after_first and cur_stop != entry:
            cur_stop = entry                                # BE après la 1re prise
    # 3) fin de fenêtre : tranches encore ouvertes → dernier close vu dans la fenêtre
    if open_legs:
        last_c = None
        for cd in reversed(cs):
            if cd["t"] >= entry_ts and (end_ts is None or cd["t"] <= end_ts):
                last_c = cd["c"]
                break
        if last_c is not None:
            r_last = sign * (last_c - entry) / risk
            banked += sum(l["frac"] * r_last for l in open_legs)
    return round(banked, 3)


def simulate_trailing_struct(candles, entry, stop, direction, entry_ts, exit_ts,
                             real_result_r, swing_n, tf=15, start_r=1.0):
    """Trailing STRUCTURE : après +start_r R atteint, le stop remonte sous le dernier swing bas
    confirmé (long) / au-dessus du dernier swing haut (short), détectés en M`tf` (défaut M15),
    sensibilité `swing_n`. Stop d'origine touché avant activation → −1R ; trail touché → R au niveau
    du trail ; sinon tenu jusqu'à la sortie → real_result_r. Fenêtre = [entry_ts, exit_ts]."""
    if not entry or not stop or entry == stop:
        return real_result_r
    sign = -1 if direction == "short" else 1
    risk = abs(entry - stop)
    cs = sorted((c for c in candles if c.get("t") is not None), key=lambda c: c["t"])
    sw = detect_swings(aggregate_candles(candles, tf), swing_n)
    levels = sorted(((s["t"], s["price"]) for s in (sw["lows"] if sign > 0 else sw["highs"])),
                    key=lambda x: x[0])
    active = False
    trail = stop
    li = 0
    confirm = swing_n * tf * 60          # un swing n'est « confirmé » qu'après swing_n bougies de tf
    for c in cs:
        ts = c["t"]
        if ts < entry_ts:
            continue
        if exit_ts is not None and ts > exit_ts:
            break
        if not active:
            if (c["l"] <= stop) if sign > 0 else (c["h"] >= stop):
                return -1.0
            mfe = (c["h"] - entry) / risk if sign > 0 else (entry - c["l"]) / risk
            if mfe >= start_r:
                active = True
        if active:
            if (c["l"] <= trail) if sign > 0 else (c["h"] >= trail):
                return round(sign * (trail - entry) / risk, 2)
            while li < len(levels) and levels[li][0] + confirm <= ts:   # swings confirmés jusqu'ici
                lv = levels[li][1]
                if sign > 0 and lv < c["l"]:
                    trail = max(trail, lv)                              # remonte le stop (long)
                elif sign < 0 and lv > c["h"]:
                    trail = min(trail, lv)
                li += 1
    return real_result_r


def result_with_stop(candles, entry, alt_stop, direction, entry_ts, end_ts, take_profit):
    """R du trade tenu jusqu'au TP avec un stop ALTERNATIF (risque = |entry−alt_stop|). Stop touché
    avant le TP → −1R ; TP touché → (tp−entry)/risque_alt ; sinon dernier prix. Sert à comparer où
    placer le stop de départ. Fenêtre [entry_ts, end_ts]."""
    if not entry or not alt_stop or entry == alt_stop:
        return None
    sign = -1 if direction == "short" else 1
    risk = abs(entry - alt_stop)
    last = None
    for c in sorted((c for c in candles if c.get("t") is not None), key=lambda c: c["t"]):
        if c["t"] < entry_ts:
            continue
        if end_ts is not None and c["t"] > end_ts:
            break
        last = c["c"]
        stopped = (c["l"] <= alt_stop) if sign > 0 else (c["h"] >= alt_stop)
        tphit = take_profit is not None and ((c["h"] >= take_profit) if sign > 0 else (c["l"] <= take_profit))
        if stopped:
            return -1.0
        if tphit:
            return round(sign * (take_profit - entry) / risk, 2)
    return round(sign * ((last if last is not None else entry) - entry) / risk, 2)


def simulate_playbook(candles, entry, stop, direction, entry_ts, end_ts, take_profit,
                      first_r, first_frac, trail_dist_r):
    """PLAYBOOK combiné : banque `first_frac` de la position à +`first_r` R, puis passe le reste à
    break-even et le TRAILE par `trail_dist_r` R (départ = à la 1re prise). Le reste sort au trail /
    TP / fin de fenêtre. Avant la 1re prise, stop d'origine. Renvoie le R pondéré. Fenêtre [entry_ts,
    end_ts]."""
    if not entry or not stop or entry == stop:
        return 0.0
    sign = -1 if direction == "short" else 1
    risk = abs(entry - stop)
    first_price = entry + sign * first_r * risk
    rest = 1.0 - first_frac
    first_done = False
    trail = stop
    peak = entry
    last = None
    for c in sorted((c for c in candles if c.get("t") is not None), key=lambda c: c["t"]):
        if c["t"] < entry_ts:
            continue
        if end_ts is not None and c["t"] > end_ts:
            break
        last = c["c"]
        # stop effectif : stop d'origine tant que rien n'est banqué, sinon le trail (≥ BE)
        eff = stop if not first_done else trail
        if (c["l"] <= eff) if sign > 0 else (c["h"] >= eff):
            r_exit = sign * (eff - entry) / risk
            return round((first_frac * first_r + rest * r_exit) if first_done else r_exit, 3)
        if not first_done:
            if (c["h"] >= first_price) if sign > 0 else (c["l"] <= first_price):
                first_done = True                     # 1re prise → reste passe à BE puis traile
                trail = entry
                peak = entry
        else:
            if take_profit is not None and ((c["h"] >= take_profit) if sign > 0 else (c["l"] <= take_profit)):
                return round(first_frac * first_r + rest * sign * (take_profit - entry) / risk, 3)
            if sign > 0:
                peak = max(peak, c["h"])
                trail = max(trail, peak - trail_dist_r * risk)     # ≥ BE (jamais sous l'entrée)
            else:
                peak = min(peak, c["l"])
                trail = min(trail, peak + trail_dist_r * risk)
    r_end = sign * ((last if last is not None else entry) - entry) / risk
    return round((first_frac * first_r + rest * r_end) if first_done else r_end, 3)


def find_retest_reentry(candles, entry, stop, take_profit, direction, entry_ts,
                        min_favorable_r=0.3, hour_ok=None):
    """DEUXIÈME PÉNÉTRATION (re-test) du niveau d'entrée : après l'entrée, le prix s'éloigne d'abord
    vers le TP (≥ min_favorable_r R), puis REVIENT toucher `entry` — SANS avoir touché le TP ni le SL
    entre-temps — à une bougie validée par `hour_ok(ts)` (fenêtre horaire de trading). Renvoie le ts
    de cette 2e pénétration (nouvelle entrée, même prix, heure décalée) ou None si aucune.
    `hour_ok` = callable(ts_epoch)->bool ; None = pas de filtre horaire."""
    if not entry or not stop or entry == stop:
        return None
    sign = -1 if direction == "short" else 1
    risk = abs(entry - stop)
    moved = False
    for c in sorted((c for c in candles if c.get("t") is not None), key=lambda c: c["t"]):
        ts = c["t"]
        if ts <= entry_ts:
            continue
        # TP / SL touché AVANT le re-test → setup déjà résolu, pas de 2e entrée
        stopped = (c["l"] <= stop) if sign > 0 else (c["h"] >= stop)
        tphit = take_profit is not None and ((c["h"] >= take_profit) if sign > 0 else (c["l"] <= take_profit))
        if stopped or tphit:
            return None
        # s'est-il assez éloigné vers le TP ? (sinon = bruit autour de l'entrée, pas un vrai re-test)
        fav = (c["h"] - entry) / risk if sign > 0 else (entry - c["l"]) / risk
        if fav >= min_favorable_r:
            moved = True
        # revient toucher le niveau d'entrée, pendant les horaires → 2e pénétration
        if moved and c["l"] <= entry <= c["h"] and (hour_ok is None or hour_ok(ts)):
            return ts
    return None


# ===== Liquidité non prise : swings (fractal) + pool le plus proche =====
def detect_swings(candles, n):
    """Swings fractals : un plus-haut (resp. plus-bas) strictement supérieur (resp. inférieur) aux n
    bougies de chaque côté. Renvoie {highs:[{t,price}], lows:[{t,price}]}."""
    cs = sorted((c for c in candles if c.get("t") is not None), key=lambda c: c["t"])
    highs, lows = [], []
    L = len(cs)
    for i in range(n, L - n):
        h, l = cs[i]["h"], cs[i]["l"]
        if all(cs[j]["h"] < h for j in range(i - n, i + n + 1) if j != i):
            highs.append({"t": cs[i]["t"], "price": h})
        if all(cs[j]["l"] > l for j in range(i - n, i + n + 1) if j != i):
            lows.append({"t": cs[i]["t"], "price": l})
    return {"highs": highs, "lows": lows}


def atr(candles, period=14):
    """ATR (moyenne des true ranges) sur les `period` dernières bougies fournies. Fonction PURE.
    Sert à normaliser les distances : 20 pips sur EURGBP ≠ 20 pips sur GBPNZD."""
    cs = sorted((c for c in candles if c.get("t") is not None), key=lambda c: c["t"])
    if len(cs) < period + 1:
        return None
    trs = []
    for i in range(1, len(cs)):
        prev_c = cs[i - 1]["c"]
        trs.append(max(cs[i]["h"] - cs[i]["l"],
                       abs(cs[i]["h"] - prev_c),
                       abs(cs[i]["l"] - prev_c)))
    trs = trs[-period:]
    return sum(trs) / len(trs) if trs else None


def terciles(values):
    """Bornes (b1, b2) découpant `values` en 3 groupes de taille ~égale. Fonction PURE.
    Adaptatif : les tranches collent aux données de Tim au lieu de seuils arbitraires."""
    vs = sorted(v for v in values if v is not None)
    if len(vs) < 3:
        return None
    return (vs[len(vs) // 3], vs[2 * len(vs) // 3])


def range_sweep(candles, range_from, range_to, watch_from, watch_to):
    """Range [range_from, range_to) → son haut/bas ; puis entre `watch_from` et `watch_to`, ce haut
    ou ce bas a-t-il été balayé ? Fonction PURE (bornes en epoch).

    Sert au range asiatique : le balayage du haut/bas de l'Asie à l'ouverture de Londres est un
    déclencheur classique ICT (prise de liquidité avant le vrai mouvement).
    Renvoie {high, low, swept_high, swept_low} ou None si le range est vide.
    """
    rng = [c for c in candles if c.get("t") is not None and range_from <= c["t"] < range_to]
    if not rng:
        return None
    hi = max(c["h"] for c in rng)
    lo = min(c["l"] for c in rng)
    after = [c for c in candles if c.get("t") is not None and watch_from <= c["t"] < watch_to]
    return {
        "high": round(hi, 6), "low": round(lo, 6),
        "swept_high": any(c["h"] > hi for c in after),
        "swept_low": any(c["l"] < lo for c in after),
    }


# ===== Liquidité v2 : NIVEAUX NOMMÉS (PDH/PDL, PWH/PWL, Asia, equal highs/lows) =====
# Pourquoi une v2 : la v1 cherche des swings FRACTALS sur H1 dans 30 jours d'historique → flou
# (18/18 trades « avec sweep », aimant renseigné 6/18 seulement, sweeps vieux de 3,7 j en médiane).
# Un trader SMC/ICT ne vise pas « un swing quelconque » : il vise des niveaux NOMMÉS, objectifs et
# peu nombreux, et les grabs se lisent en M15 (une bougie H1 avale le balayage).

def range_hl(candles, t_from, t_to):
    """Haut/bas d'une plage de temps [t_from, t_to). Renvoie {high, low} ou None si vide. PURE."""
    rng = [c for c in candles if c.get("t") is not None and t_from <= c["t"] < t_to]
    if not rng:
        return None
    return {"high": max(c["h"] for c in rng), "low": min(c["l"] for c in rng)}


def news_impact(candles, news_ts, atr_price, pip_mult, pre_min=60, post_min=30):
    """Mouvement RÉEL qu'une annonce a provoqué sur une paire, mesuré depuis les bougies M1. PURE.

    Toute la question de Tim : une annonce « rouge » / 3★ ne bouge pas forcément SA paire. On ne se
    fie donc plus à la couleur mais au prix. Deux mesures complémentaires :
      - `move_pips` / `move_atr` : amplitude BRUTE = range (haut-bas) dans les `post_min` min qui
        suivent l'annonce, en pips et normalisée par l'ATR de la paire.
      - `spike` : SURSAUT = range post-annonce ÷ range habituel (les `pre_min` min avant). >1 = plus
        agité que d'habitude ; ~1 = l'annonce n'a rien changé même si elle est étiquetée forte.
    Renvoie {move_pips, move_atr, spike, calm} ou None si pas assez de bougies.
    `calm` = True si le sursaut ET l'amplitude ATR sont faibles (fausse alerte)."""
    post = [c for c in candles if c.get("t") is not None and news_ts <= c["t"] < news_ts + post_min * 60]
    if len(post) < 2:
        return None
    rng_post = max(c["h"] for c in post) - min(c["l"] for c in post)
    pre = [c for c in candles if c.get("t") is not None and news_ts - pre_min * 60 <= c["t"] < news_ts]
    rng_pre = (max(c["h"] for c in pre) - min(c["l"] for c in pre)) if len(pre) >= 2 else None
    move_pips = round(rng_post * pip_mult, 1)
    move_atr = round(rng_post / atr_price, 2) if atr_price else None
    spike = round(rng_post / rng_pre, 2) if rng_pre else None
    calm = (spike is not None and spike < 1.3) and (move_atr is not None and move_atr < 0.75)
    return {"move_pips": move_pips, "move_atr": move_atr, "spike": spike, "calm": bool(calm)}


def level_sweep(candles, level, side, t_from, t_to, risk):
    """Un niveau NOMMÉ a-t-il été balayé puis récupéré entre t_from et t_to ? PURE.

    side='low'  : le prix passe SOUS le niveau (mèche) puis RECLÔTURE au-dessus → grab baissier
    side='high' : le prix passe AU-DESSUS puis reclôture en dessous → grab haussier
    Renvoie {swept, recovered, depth_r, bars_since, t} ou None si jamais touché.
    `bars_since` = bougies entre la récupération et t_to (0 = à l'entrée) → mesure la FRAÎCHEUR.
    On garde la récupération la PLUS RÉCENTE."""
    cs = sorted((c for c in candles if c.get("t") is not None and t_from <= c["t"] < t_to),
                key=lambda c: c["t"])
    if not cs or level is None:
        return None
    risk = risk or 1e-9
    pierced = False
    depth = 0.0
    best = None
    for i, c in enumerate(cs):
        if side == "low":
            if c["l"] < level:
                pierced = True
                depth = max(depth, level - c["l"])
            elif pierced and c["c"] > level:          # récupération
                best = {"i": i, "t": c["t"], "depth_r": round(depth / risk, 2)}
                pierced, depth = False, 0.0
        else:
            if c["h"] > level:
                pierced = True
                depth = max(depth, c["h"] - level)
            elif pierced and c["c"] < level:
                best = {"i": i, "t": c["t"], "depth_r": round(depth / risk, 2)}
                pierced, depth = False, 0.0
    if best is None:
        # touché mais jamais récupéré (le prix est resté au-delà) → balayage sans retour
        if pierced:
            return {"swept": True, "recovered": False, "depth_r": round(depth / risk, 2),
                    "bars_since": 0, "t": cs[-1]["t"]}
        return None
    return {"swept": True, "recovered": True, "depth_r": best["depth_r"],
            "bars_since": len(cs) - 1 - best["i"], "t": best["t"]}


def detect_equal_levels(candles, n, tol):
    """Equal highs / equal lows : plusieurs swings au MÊME prix (à `tol` près) = pool de liquidité
    évident (double/triple top ou bottom). C'est LE niveau que tout le monde voit. PURE.
    Renvoie {highs:[{price,count,t}], lows:[...]} — `t` = formation du dernier swing du groupe."""
    sw = detect_swings(candles, n)
    out = {"highs": [], "lows": []}
    for side in ("highs", "lows"):
        pts = sorted(sw[side], key=lambda p: p["price"])
        used = set()
        for i in range(len(pts)):
            if i in used:
                continue
            grp = [pts[i]]
            for j in range(i + 1, len(pts)):
                if j not in used and abs(pts[j]["price"] - pts[i]["price"]) <= tol:
                    grp.append(pts[j])
                    used.add(j)
            if len(grp) >= 2:
                out[side].append({"price": round(sum(g["price"] for g in grp) / len(grp), 6),
                                  "count": len(grp), "t": max(g["t"] for g in grp)})
    return out


def detect_bos(candles, direction, entry_ts, n):
    """Dernier BREAK OF STRUCTURE dans le sens du trade AVANT l'entrée, sur les bougies fournies
    (déjà agrégées à l'UT voulue). Fonction PURE.

    BOS long  = une bougie dépasse le dernier swing HAUT connu (structure haussière confirmée).
    BOS short = une bougie casse le dernier swing BAS connu.
    Deux définitions calculées en parallèle, parce qu'elles ne disent pas la même chose :
      - "close" : la bougie doit CLÔTURER au-delà du swing (strict, exclut les mèches non confirmées)
      - "wick"  : un simple dépassement par la mèche suffit (permissif)

    ⚠️ Un swing fractal n'est CONNU que n bougies après sa formation (il faut n bougies à droite
    pour le confirmer) → on n'autorise la cassure qu'à partir de i_swing + n, sinon on « voit »
    un niveau qui n'existait pas encore = biais du futur.

    Renvoie {"close": {...} | None, "wick": {...} | None} ; chaque BOS = {t, level, age_min, bars}
    (age_min = minutes entre le BOS et l'entrée ; bars = bougies écoulées depuis).
    """
    cs = [c for c in candles if c.get("t") is not None and c["t"] < entry_ts]
    cs.sort(key=lambda c: c["t"])
    if len(cs) < 2 * n + 2:
        return {"close": None, "wick": None}
    long_ = direction != "short"
    sw = detect_swings(cs, n)
    pts = sw["highs"] if long_ else sw["lows"]
    if not pts:
        return {"close": None, "wick": None}
    idx = {c["t"]: i for i, c in enumerate(cs)}
    # (index de confirmation du swing, prix du swing) triés chronologiquement
    levels = sorted(((idx[p["t"]] + n, p["price"]) for p in pts if p["t"] in idx), key=lambda x: x[0])

    def last_bos(use_close):
        found = None
        for i_conf, price in levels:
            for j in range(i_conf + 1, len(cs)):
                v = cs[j]["c"] if use_close else (cs[j]["h"] if long_ else cs[j]["l"])
                if (v > price) if long_ else (v < price):
                    # dernier BOS gagne : on continue de balayer les swings suivants
                    found = {"t": cs[j]["t"], "level": round(price, 6),
                             "age_min": int((entry_ts - cs[j]["t"]) // 60),
                             "bars": len(cs) - 1 - j}
                    break
        return found

    return {"close": last_bos(True), "wick": last_bos(False)}


def find_liquidity_context(candles, entry, stop, direction, entry_ts, n):
    """Pour un trade : distance (en R) du pool de liquidité NON PRIS le plus proche.
      - threat_dist_r = pool au-delà du stop (menace de balayage) : petit = dangereux, None = dégagé
      - magnet_dist_r = pool vers la cible (aimant), None si aucun.
    « Non pris » = le niveau n'a pas été traversé entre sa formation et l'entrée."""
    sw = detect_swings(candles, n)
    cs = sorted((c for c in candles if c.get("t") is not None), key=lambda c: c["t"])
    risk = abs(entry - stop) or 1e-9
    sign = 1 if direction != "short" else -1

    def unswept_low(level, t0):
        return all(c["l"] > level for c in cs if t0 < c["t"] <= entry_ts)

    def unswept_high(level, t0):
        return all(c["h"] < level for c in cs if t0 < c["t"] <= entry_ts)

    threat = magnet = None
    if sign > 0:                          # long : menace = pool sous le stop, aimant = pool au-dessus
        thr = [s for s in sw["lows"] if s["price"] < stop and s["t"] < entry_ts and unswept_low(s["price"], s["t"])]
        if thr:
            best = max(thr, key=lambda s: s["price"])          # le plus proche sous le stop
            threat = round((stop - best["price"]) / risk, 2)
        mag = [s for s in sw["highs"] if s["price"] > entry and s["t"] < entry_ts and unswept_high(s["price"], s["t"])]
        if mag:
            best = min(mag, key=lambda s: s["price"])
            magnet = round((best["price"] - entry) / risk, 2)
    else:                                 # short : miroir
        thr = [s for s in sw["highs"] if s["price"] > stop and s["t"] < entry_ts and unswept_high(s["price"], s["t"])]
        if thr:
            best = min(thr, key=lambda s: s["price"])
            threat = round((best["price"] - stop) / risk, 2)
        mag = [s for s in sw["lows"] if s["price"] < entry and s["t"] < entry_ts and unswept_low(s["price"], s["t"])]
        if mag:
            best = max(mag, key=lambda s: s["price"])
            magnet = round((entry - best["price"]) / risk, 2)
    # headroom = distance au 1er swing dans le sens de la cible (obstacle, balayé ou non)
    head = None
    if sign > 0:
        obst = [s["price"] for s in sw["highs"] if s["price"] > entry and s["t"] < entry_ts]
        if obst:
            head = round((min(obst) - entry) / risk, 2)
    else:
        obst = [s["price"] for s in sw["lows"] if s["price"] < entry and s["t"] < entry_ts]
        if obst:
            head = round((entry - max(obst)) / risk, 2)
    return {"threat_dist_r": threat, "magnet_dist_r": magnet, "headroom_r": head}


def find_pre_entry_sweep(candles, entry, stop, direction, entry_ts, n):
    """Sweep-carburant AVANT l'entrée : un pool contraire (long : swing bas ; short : swing haut)
    est BALAYÉ (une mèche passe au travers) PUIS RÉCUPÉRÉ (une bougie clôture du bon côté), le tout
    avant l'entrée = « le prix grignote la liquidité puis repart ». Renvoie :
      - swept      : True si un sweep+récupération a été trouvé avant l'entrée
      - level      : niveau du pool balayé
      - depth_r    : profondeur max du balayage au-delà du niveau, en R (ampleur du grab)
      - bars_since : nb de bougies entre la récupération et l'entrée (récence ; 0 = à l'entrée).
    On garde la récupération la PLUS RÉCENTE avant l'entrée."""
    sign = 1 if direction != "short" else -1
    risk = abs(entry - stop) or 1e-9
    sw = detect_swings(candles, n)
    cs = sorted((c for c in candles if c.get("t") is not None and c["t"] <= entry_ts),
                key=lambda c: c["t"])
    pools = sw["lows"] if sign > 0 else sw["highs"]
    best = None
    for p in pools:
        lvl = p["price"]
        after = [c for c in cs if c["t"] > p["t"]]
        swept_i = None
        for idx, c in enumerate(after):
            if (c["l"] < lvl) if sign > 0 else (c["h"] > lvl):
                swept_i = idx
                break
        if swept_i is None:
            continue
        reclaim_i = None
        for idx in range(swept_i, len(after)):
            c = after[idx]
            if (c["c"] > lvl) if sign > 0 else (c["c"] < lvl):
                reclaim_i = idx
                break
        if reclaim_i is None:
            continue
        seg = after[swept_i:reclaim_i + 1]
        depth = (lvl - min(c["l"] for c in seg)) if sign > 0 else (max(c["h"] for c in seg) - lvl)
        cand = {"level": lvl, "depth_r": round(depth / risk, 2),
                "bars_since": len(after) - 1 - reclaim_i, "reclaim_t": after[reclaim_i]["t"]}
        if best is None or cand["reclaim_t"] > best["reclaim_t"]:
            best = cand
    if best is None:
        return {"swept": False, "level": None, "depth_r": None, "bars_since": None}
    return {"swept": True, "level": round(best["level"], 6),
            "depth_r": best["depth_r"], "bars_since": best["bars_since"]}


# ===== IFVG (renfort / pyramidage) : FVG contre-tendance cassée puis rebond dessus =====
def find_ifvg_rebound(candles, direction, min_size=0.0, after_ts=None, before_ts=None):
    """Détecte le 1er rebond dans une IFVG : une FVG CONTRE le trade se fait traverser (inversion),
    puis le prix revient dessus et une bougie réagit dans le sens. Pour un long : FVG baissière
    clôturée AU-DESSUS → devient support ; puis bougie haussière qui rejette dessus.
    `after_ts`/`before_ts` bornent la BOUGIE DE REBOND (la FVG peut se former avant `after_ts`) :
    on n'accepte un rebond que pendant [after_ts, before_ts] = la vie de la position (entrée→TP/SL).
    Renvoie {t, price, zone:[bottom,top]} ou None."""
    sign = 1 if direction != "short" else -1
    cs = sorted((c for c in candles if c.get("t") is not None), key=lambda c: c["t"])
    active = []                              # FVG contre-tendance, avec flag d'inversion
    for i in range(len(cs)):
        c = cs[i]
        if before_ts is not None and c["t"] > before_ts:
            return None                      # au-delà de la clôture du trade → plus aucun rebond valable
        in_win = (after_ts is None or c["t"] >= after_ts)
        if i >= 2:
            a, c3 = cs[i - 2], cs[i]
            if sign > 0 and a["l"] > c3["h"]:          # FVG baissière [c3.h → a.l] (contre un long)
                if (a["l"] - c3["h"]) >= min_size:
                    active.append({"top": a["l"], "bottom": c3["h"], "born": i, "inv": None})
            elif sign < 0 and a["h"] < c3["l"]:        # FVG haussière (contre un short)
                if (c3["l"] - a["h"]) >= min_size:
                    active.append({"top": c3["l"], "bottom": a["h"], "born": i, "inv": None})
        for f in active:                                # inversion = clôture au travers
            if f["inv"] is None and i > f["born"]:
                if sign > 0 and c["c"] > f["top"]:
                    f["inv"] = i
                elif sign < 0 and c["c"] < f["bottom"]:
                    f["inv"] = i
        if in_win and sign > 0 and c["c"] > c["o"]:     # rebond haussier dans une IFVG inversée
            for f in active:
                if f["inv"] is not None and i > f["inv"] and c["l"] <= f["top"] and c["c"] >= f["bottom"]:
                    return {"t": c["t"], "price": c["c"], "zone": [round(f["bottom"], 6), round(f["top"], 6)]}
        elif in_win and sign < 0 and c["c"] < c["o"]:
            for f in active:
                if f["inv"] is not None and i > f["inv"] and c["h"] >= f["bottom"] and c["c"] <= f["top"]:
                    return {"t": c["t"], "price": c["c"], "zone": [round(f["bottom"], 6), round(f["top"], 6)]}
    return None


def leg_result_r(candles, entry, stop, direction, start_ts, exit_ts, exit_price):
    """R d'une jambe (ajout) entrée à start_ts avec son stop, tenue jusqu'à la sortie du trade.
    Stop touché avant la sortie → −1R ; sinon (prix de sortie − entrée)/risque."""
    if not entry or not stop or entry == stop:
        return 0.0
    sign = -1 if direction == "short" else 1
    risk = abs(entry - stop)
    for c in sorted((x for x in candles if x.get("t") is not None), key=lambda x: x["t"]):
        ts = c["t"]
        if ts < start_ts:
            continue
        if exit_ts is not None and ts > exit_ts:
            break
        if (sign > 0 and c["l"] <= stop) or (sign < 0 and c["h"] >= stop):
            return -1.0
    if exit_price:
        return round(sign * (exit_price - entry) / risk, 2)
    return 0.0


# ===== Exécution : limite (mèche) vs stop/confirmation (clôture dans la zone) =====
# Deux façons d'entrer dans la zone [entrée↔stop] (= son OB) :
#   LIMITE  = ordre au niveau d'entrée, rempli dès que la mèche touche la zone (attrape les
#             « mèche + go direct TP » mais aussi les faux).
#   STOP    = on attend qu'une bougie CLÔTURE dans la zone (confirmation) avant d'entrer (que du
#             propre mais on rate les mèche-and-go). La clôture attendue = un TF balayé M1…M30.

def zone_limit_fill(candles, entry, stop, direction, entry_ts=None):
    """1er instant où le prix touche le niveau d'entrée (mèche dans la zone) = remplissage LIMITE.
    Renvoie t ou None. `entry_ts` = borne basse OBLIGATOIRE en pratique : le scan ne doit JAMAIS
    partir du contexte pré-entrée (les bougies chargées commencent ~2 jours AVANT l'entrée pour la
    structure) — sinon on « remplit » sur un touch aléatoire d'avant le setup (bug des −85R)."""
    sign = 1 if direction != "short" else -1
    for c in sorted((x for x in candles if x.get("t") is not None), key=lambda x: x["t"]):
        if entry_ts is not None and c["t"] < entry_ts:
            continue                                     # ignore le contexte AVANT l'entrée
        if (c["l"] <= entry) if sign > 0 else (c["h"] >= entry):
            return c["t"]
    return None


def zone_confirmation_fill(candles, entry, stop, direction, entry_ts=None):
    """1re bougie qui CLÔTURE dans la zone [stop↔entry] = remplissage STOP/confirmation (entrée = sa
    clôture). Le stop touché en mèche AVANT toute confirmation = zone invalidée → None.
    Renvoie {t, price} ou None. `candles` = bougies du TF voulu (agrégées depuis le M1).
    `entry_ts` = borne basse : ne considère que les bougies À PARTIR de l'entrée (le contexte
    pré-entrée invaliderait faussement la zone ou confirmerait sur du passé)."""
    sign = 1 if direction != "short" else -1
    lo, hi = (stop, entry) if sign > 0 else (entry, stop)
    for c in sorted((x for x in candles if x.get("t") is not None), key=lambda x: x["t"]):
        if entry_ts is not None and c["t"] < entry_ts:
            continue                                     # ignore le contexte AVANT l'entrée
        if (c["l"] <= stop) if sign > 0 else (c["h"] >= stop):
            return None                                 # invalidé (mèche traverse le stop)
        if lo <= c["c"] <= hi:                           # clôture dans la zone = confirmation
            return {"t": c["t"], "price": round(c["c"], 6)}
    return None


def zone_dwell(candles, entry, stop, direction, edge_tol=0.0, entry_ts=None):
    """Temps que le prix passe DANS la zone, du 1er touch de l'entrée jusqu'à la 1re SORTIE nette :
    par le haut (repasse au-dessus de entry+edge_tol pour un long = « mèche and go ») OU par le bas
    (touche le stop) OU fin des bougies. `edge_tol` = tolérance de bord en prix (évite le faux
    dedans/dehors quand une bougie clôture pile au bord). `entry_ts` = borne basse (ne compte pas le
    contexte pré-entrée). Renvoie {dwell_min, left_top, left_stop} ou None si le prix n'entre jamais."""
    sign = 1 if direction != "short" else -1
    cs = sorted((x for x in candles if x.get("t") is not None), key=lambda x: x["t"])
    if entry_ts is not None:
        cs = [c for c in cs if c["t"] >= entry_ts]       # ignore le contexte AVANT l'entrée
    enter_t = None
    for c in cs:
        inzone = (c["l"] <= entry) if sign > 0 else (c["h"] >= entry)
        if enter_t is None:
            if inzone:
                enter_t = c["t"]
            continue
        # sorties possibles
        if (c["l"] <= stop) if sign > 0 else (c["h"] >= stop):
            return {"dwell_min": round((c["t"] - enter_t) / 60), "left_top": False, "left_stop": True}
        out_top = (c["h"] > entry + edge_tol) if sign > 0 else (c["l"] < entry - edge_tol)
        if out_top:
            return {"dwell_min": round((c["t"] - enter_t) / 60), "left_top": True, "left_stop": False}
    if enter_t is None:
        return None
    return {"dwell_min": round((cs[-1]["t"] - enter_t) / 60), "left_top": False, "left_stop": False}


# ===== Compteur « valeur du filtre » (transversal, pur) =====
# Dès qu'une analyse se limite à un sous-ensemble de trades (un déclencheur d'entrée, une tranche de
# liquidité…), on veut savoir d'un coup d'œil si se limiter RAPPORTE ou LAISSE DE L'ARGENT SUR LA TABLE :
#   skippés = combien de trades on ne prend pas · R filtré vs tout prendre · max drawdown filtré vs tout.
def max_drawdown(seq):
    """Max drawdown (en R, ≥ 0) d'une équité cumulée dans l'ordre chronologique fourni."""
    eq = peak = dd = 0.0
    for r in seq:
        eq += r
        if eq > peak:
            peak = eq
        if peak - eq > dd:
            dd = peak - eq
    return round(dd, 2)


def filter_value(sub_seq, all_seq):
    """Compare se limiter à `sub_seq` (R du sous-ensemble, ordre chrono) à tout prendre (`all_seq`).
    Renvoie n, skippés, R filtré vs tout, max DD filtré vs tout. Fonction PURE."""
    n, tot = len(sub_seq), len(all_seq)
    return {
        "n": n,
        "skipped": tot - n,
        "r_filtered": round(sum(sub_seq), 1),
        "r_all": round(sum(all_seq), 1),
        "dd_filtered": max_drawdown(sub_seq),
        "dd_all": max_drawdown(all_seq),
    }


# ===== Contexte liquidité : tranches mécaniques (en R) + agrégation (pur, testable) =====
LIQ_CHARS = ["sweep", "threat", "magnet", "headroom", "nearest"]
LIQ_CHAR_LABELS = {
    "sweep": "Sweep pré-entrée (carburant)",
    "threat": "Menace sous le stop",
    "magnet": "Aimant vers la cible",
    "headroom": "Marge au 1er obstacle",
    "nearest": "Tir de liquidité le plus proche",
}
LIQ_ORDER = {
    "sweep":    [("yes", "Avec sweep"), ("no", "Sans sweep")],
    "threat":   [("t05", "≤ 0,5R sous le stop"), ("t1", "0,5–1R sous le stop"),
                 ("t2", "1–2R sous le stop"), ("clear", "Dégagé (>2R / aucun)")],
    "magnet":   [("d1", "≤ 1R"), ("d2", "1–2R"), ("d3", "2–3R"), ("d4", "> 3R"),
                 ("none", "Aucun aimant")],
    "headroom": [("d1", "≤ 1R"), ("d2", "1–2R"), ("d3", "2–3R"), ("d4", "> 3R"),
                 ("none", "Dégagé (aucun obstacle)")],
    "nearest":  [("front", "Aimant devant (le + proche)"),
                 ("behind", "Menace derrière (le + proche)"), ("none", "Aucun pool proche")],
}


def liq_bucket(char, ctx, sweep_max_bars=None):
    """Range un trade dans une tranche MÉCANIQUE (en R) pour une caractéristique. Renvoie la clé.

    `sweep_max_bars` = âge maximum du sweep, en bougies H1, pour qu'il compte comme « carburant »
    de l'entrée. ⚠️ SANS ce seuil, on cherche un sweep n'importe où dans les 30 jours d'historique
    → il y en a toujours un (mesuré : 18/18 trades, ancienneté médiane 89 bougies ≈ 3,7 jours).
    Un sweep d'il y a 10 jours n'a pas déclenché l'entrée d'aujourd'hui."""
    if char == "sweep":
        sw = ctx.get("sweep") or {}
        if not sw.get("swept"):
            return "no"
        if sweep_max_bars is None:
            return "yes"
        b = sw.get("bars_since")
        return "yes" if (b is not None and b <= sweep_max_bars) else "no"
    if char == "threat":
        v = ctx.get("threat_dist_r")
        if v is None or v > 2:
            return "clear"
        if v <= 0.5:
            return "t05"
        if v <= 1:
            return "t1"
        return "t2"
    if char in ("magnet", "headroom"):
        v = ctx.get("magnet_dist_r") if char == "magnet" else ctx.get("headroom_r")
        if v is None:
            return "none"
        if v <= 1:
            return "d1"
        if v <= 2:
            return "d2"
        if v <= 3:
            return "d3"
        return "d4"
    if char == "nearest":
        thr, mag = ctx.get("threat_dist_r"), ctx.get("magnet_dist_r")
        if thr is None and mag is None:
            return "none"
        if mag is None:
            return "behind"
        if thr is None:
            return "front"
        return "front" if mag <= thr else "behind"
    return "na"


def liq_aggregate(items, mode, ns, sweep_max_bars=None):
    """items = [{management, liq_ctx, opened_at?}] (chaînes JSON). Agrège par N × caractéristique ×
    tranche, R lu depuis management[mode]. Chaque tranche porte son compteur « valeur du filtre »
    (skippés, DD) vs tout prendre. Fonction PURE (aucune DB/MT5). Renvoie (used, by_n).
    `sweep_max_bars` : voir liq_bucket — sans lui, « Avec sweep » attrape 100% des trades."""
    items = sorted(items, key=lambda it: (it.get("opened_at") or ""))   # ordre chrono → DD juste
    acc = {str(n): {ch: {} for ch in LIQ_CHARS} for n in ns}
    universe = []           # R (mode) de tous les trades retenus, ordre chrono = base « tout prendre »
    used = 0
    for it in items:
        try:
            lc = json.loads(it.get("liq_ctx") or "{}")
        except Exception:
            lc = {}
        if not lc or lc.get("error") or not lc.get("by_n"):
            continue
        try:
            mm = json.loads(it.get("management") or "{}")
        except Exception:
            mm = {}
        rv = (mm.get(mode) or {}).get("r")
        if rv in (None, ""):
            continue
        try:
            r = float(rv)
        except (TypeError, ValueError):
            continue
        used += 1
        universe.append(r)
        for n_key, ctx in lc["by_n"].items():
            if n_key not in acc:
                continue
            for ch in LIQ_CHARS:
                acc[n_key][ch].setdefault(liq_bucket(ch, ctx, sweep_max_bars), []).append(r)
    all_r = round(sum(universe), 1)
    all_dd = max_drawdown(universe)
    all_wr = round(100 * len([r for r in universe if r > 0]) / len(universe)) if universe else 0
    by_n = []
    for n in ns:
        chars = []
        for ch in LIQ_CHARS:
            rows_out = []
            for bkey, blabel in LIQ_ORDER[ch]:
                seq = acc[str(n)][ch].get(bkey) or []
                cnt = len(seq)
                wins = sum(1 for r in seq if r > 0)
                rt = sum(seq)
                rows_out.append({"label": blabel, "n": cnt,
                                 "wr": round(100 * wins / cnt) if cnt else 0,
                                 "r": round(rt, 1), "avg": round(rt / cnt, 2) if cnt else 0,
                                 "skipped": used - cnt, "dd": max_drawdown(seq)})
            chars.append({"key": ch, "label": LIQ_CHAR_LABELS[ch], "rows": rows_out,
                          "r_all": all_r, "dd_all": all_dd, "total": used, "wr_all": all_wr})
        by_n.append({"n": n, "chars": chars})
    return used, by_n


# ===== Indicateurs (EMA / RSI) pour trailings indicateur =====
def ema_series(candles, period):
    """EMA du close par bougie. Renvoie [(t, ema)] aligné et chronologique. Fonction PURE."""
    cs = sorted((c for c in candles if c.get("t") is not None), key=lambda c: c["t"])
    if not cs:
        return []
    k = 2.0 / (period + 1)
    out = []
    e = None
    for c in cs:
        e = c["c"] if e is None else (c["c"] * k + e * (1 - k))
        out.append((c["t"], e))
    return out


def rsi_series(candles, period=14):
    """RSI de Wilder par bougie. Renvoie [(t, rsi|None)] (None tant que < period). Fonction PURE."""
    cs = sorted((c for c in candles if c.get("t") is not None), key=lambda c: c["t"])
    out = []
    avg_g = avg_l = None
    g_acc, l_acc = [], []
    for i, c in enumerate(cs):
        if i == 0:
            out.append((c["t"], None))
            continue
        ch = cs[i]["c"] - cs[i - 1]["c"]
        g, l = max(ch, 0.0), max(-ch, 0.0)
        if i < period:
            g_acc.append(g); l_acc.append(l); out.append((c["t"], None)); continue
        if i == period:
            g_acc.append(g); l_acc.append(l)
            avg_g, avg_l = sum(g_acc) / period, sum(l_acc) / period
        else:
            avg_g = (avg_g * (period - 1) + g) / period
            avg_l = (avg_l * (period - 1) + l) / period
        if avg_l == 0:
            out.append((c["t"], 100.0))
        else:
            rs = avg_g / avg_l
            out.append((c["t"], round(100 - 100 / (1 + rs), 1)))
    return out


def simulate_trailing_round(candles, entry, stop, direction, entry_ts, exit_ts,
                            real_result_r, step, start_r=1.0):
    """Trailing sous le dernier NIVEAU DE PRIX ROND franchi (grille `step`). Après +start_r R, le stop
    remonte au plus haut niveau rond strictement sous le prix (long) et au-dessus de l'entrée. Même
    contrat de retour que simulate_trailing_r. Fenêtre [entry_ts, exit_ts]."""
    if not entry or not stop or entry == stop or not step:
        return real_result_r
    sign = -1 if direction == "short" else 1
    risk = abs(entry - stop)
    cs = sorted((c for c in candles if c.get("t") is not None), key=lambda c: c["t"])
    active = False
    trail = stop
    for c in cs:
        ts = c["t"]
        if ts < entry_ts:
            continue
        if exit_ts is not None and ts > exit_ts:
            break
        if not active:
            if (c["l"] <= stop) if sign > 0 else (c["h"] >= stop):
                return -1.0
            mfe = (c["h"] - entry) / risk if sign > 0 else (entry - c["l"]) / risk
            if mfe >= start_r:
                active = True
        if active:
            if (c["l"] <= trail) if sign > 0 else (c["h"] >= trail):
                return round(sign * (trail - entry) / risk, 2)
            if sign > 0:
                lvl = (int(c["h"] / step)) * step          # plus haut niveau rond sous le high
                if entry < lvl < c["h"]:
                    trail = max(trail, lvl)
            else:
                lvl = (int(c["l"] / step) + 1) * step       # plus bas niveau rond au-dessus du low
                if c["l"] < lvl < entry:
                    trail = min(trail, lvl)
    return real_result_r


def _tf_confirmed(candles, tf, series_fn):
    """[(t_confirmé, valeur)] d'une série calculée sur les bougies agrégées à `tf` : la valeur d'une
    bougie n'est utilisable qu'à sa CLÔTURE (t_début + tf*60) pour éviter le biais du futur."""
    agg = aggregate_candles(candles, tf)
    return [(t + tf * 60, v) for (t, v) in series_fn(agg) if v is not None]


def simulate_trailing_ema(candles, entry, stop, direction, entry_ts, exit_ts,
                          real_result_r, period, tf=15, start_r=1.0):
    """Trailing sous une EMA (période sur bougies M`tf`). Après +start_r R, sortie quand une bougie
    CLÔTURE au-delà de l'EMA (sous l'EMA pour un long). Fenêtre [entry_ts, exit_ts]."""
    if not entry or not stop or entry == stop:
        return real_result_r
    sign = -1 if direction == "short" else 1
    risk = abs(entry - stop)
    conf = _tf_confirmed(candles, tf, lambda a: ema_series(a, period))
    cs = sorted((c for c in candles if c.get("t") is not None), key=lambda c: c["t"])
    active = False
    ei = 0
    cur = None
    for c in cs:
        ts = c["t"]
        if ts < entry_ts:
            continue
        if exit_ts is not None and ts > exit_ts:
            break
        if not active:
            if (c["l"] <= stop) if sign > 0 else (c["h"] >= stop):
                return -1.0
            mfe = (c["h"] - entry) / risk if sign > 0 else (entry - c["l"]) / risk
            if mfe >= start_r:
                active = True
        if active:
            while ei < len(conf) and conf[ei][0] <= ts:
                cur = conf[ei][1]; ei += 1
            if cur is not None and ((c["c"] <= cur) if sign > 0 else (c["c"] >= cur)):
                return round(sign * (c["c"] - entry) / risk, 2)
    return real_result_r


def simulate_trailing_rsi(candles, entry, stop, direction, entry_ts, exit_ts,
                          real_result_r, period=14, tf=15, hi=60.0, mid=50.0, start_r=1.0):
    """Trailing/sortie RSI (M`tf`). Après +start_r R et une fois le RSI monté au-dessus de `hi`
    (surchauffe dans le sens du trade), sortie quand le RSI reclôture sous `mid`. Short = miroir
    (RSI < 100-hi puis repasse au-dessus de 100-mid). Fenêtre [entry_ts, exit_ts]."""
    if not entry or not stop or entry == stop:
        return real_result_r
    sign = -1 if direction == "short" else 1
    risk = abs(entry - stop)
    conf = _tf_confirmed(candles, tf, lambda a: rsi_series(a, period))
    cs = sorted((c for c in candles if c.get("t") is not None), key=lambda c: c["t"])
    active = reached = False
    ei = 0
    cur = None
    for c in cs:
        ts = c["t"]
        if ts < entry_ts:
            continue
        if exit_ts is not None and ts > exit_ts:
            break
        if not active:
            if (c["l"] <= stop) if sign > 0 else (c["h"] >= stop):
                return -1.0
            mfe = (c["h"] - entry) / risk if sign > 0 else (entry - c["l"]) / risk
            if mfe >= start_r:
                active = True
        if active:
            while ei < len(conf) and conf[ei][0] <= ts:
                cur = conf[ei][1]; ei += 1
            if cur is not None:
                if sign > 0:
                    if cur >= hi:
                        reached = True
                    elif reached and cur <= mid:
                        return round((c["c"] - entry) / risk, 2)
                else:
                    if cur <= 100 - hi:
                        reached = True
                    elif reached and cur >= 100 - mid:
                        return round((entry - c["c"]) / risk, 2)
    return real_result_r


def detect_choch(candles, direction, entry_ts, n):
    """Dernier CHANGE OF CHARACTER (CHoCH) dans le sens du trade AVANT l'entrée, sur bougies déjà
    agrégées. CHoCH long = après une structure BAISSIÈRE (dernier creux plus bas que le précédent),
    une bougie CLÔTURE au-dessus du dernier sommet → 1er signe de retournement haussier. Short = miroir.
    Un swing n'est connu que n bougies après sa formation (anti-biais du futur). Renvoie le PLUS RÉCENT
    {t, level, age_min, bars} ou None."""
    cs = [c for c in candles if c.get("t") is not None and c["t"] < entry_ts]
    cs.sort(key=lambda c: c["t"])
    if len(cs) < 2 * n + 2:
        return None
    sw = detect_swings(cs, n)
    highs = sorted(sw["highs"], key=lambda s: s["t"])
    lows = sorted(sw["lows"], key=lambda s: s["t"])
    idx = {c["t"]: i for i, c in enumerate(cs)}
    long_ = direction != "short"
    found = None
    if long_:
        for h in highs:                                    # sommet à casser vers le haut
            lb = [l for l in lows if l["t"] < h["t"]]
            if len(lb) < 2 or lb[-1]["price"] >= lb[-2]["price"]:   # exige un contexte baissier (LL)
                continue
            if h["t"] not in idx:
                continue
            for j in range(idx[h["t"]] + n + 1, len(cs)):
                if cs[j]["c"] > h["price"]:
                    found = {"t": cs[j]["t"], "level": round(h["price"], 6),
                             "age_min": int((entry_ts - cs[j]["t"]) // 60), "bars": len(cs) - 1 - j}
                    break
    else:
        for l in lows:                                     # creux à casser vers le bas
            hb = [x for x in highs if x["t"] < l["t"]]
            if len(hb) < 2 or hb[-1]["price"] <= hb[-2]["price"]:   # exige un contexte haussier (HH)
                continue
            if l["t"] not in idx:
                continue
            for j in range(idx[l["t"]] + n + 1, len(cs)):
                if cs[j]["c"] < l["price"]:
                    found = {"t": cs[j]["t"], "level": round(l["price"], 6),
                             "age_min": int((entry_ts - cs[j]["t"]) // 60), "bars": len(cs) - 1 - j}
                    break
    return found


# ===== Contexte de zone : 5 détections mécaniques de ce que le prix a touché dans la zone d'entrée =====
def _zone_band(entry, stop):
    return (min(entry, stop), max(entry, stop))


def round_in_zone(entry, stop, step):
    """Un niveau de prix rond (grille `step` = x.x000 / x.x500) tombe-t-il dans la zone [entrée↔stop] ?"""
    if not step:
        return False
    lo, hi = _zone_band(entry, stop)
    m = int(lo / step) * step
    if m < lo:
        m += step
    return m <= hi + 1e-12


def sr_recent_in_zone(candles, entry, stop, entry_ts, n):
    """Un swing (support/résistance) antérieur à l'entrée est-il au MÊME PRIX que la zone ?"""
    lo, hi = _zone_band(entry, stop)
    sw = detect_swings([c for c in candles if c.get("t") is not None and c["t"] < entry_ts], n)
    return any(lo <= s["price"] <= hi for s in (sw["highs"] + sw["lows"]))


def pdh_pdl_in_zone(candles, entry, stop, entry_ts):
    """Le plus-haut/bas de la VEILLE (jour calendaire précédent, découpage epoch) tombe-t-il dans la
    zone ? (approx : frontière de jour = minuit epoch)."""
    lo, hi = _zone_band(entry, stop)
    day = 86400
    dstart = entry_ts - (entry_ts % day)
    prev = [c for c in candles if c.get("t") is not None and dstart - day <= c["t"] < dstart]
    if not prev:
        return False
    pdh = max(c["h"] for c in prev)
    pdl = min(c["l"] for c in prev)
    return (lo <= pdh <= hi) or (lo <= pdl <= hi)


def old_fvg_in_zone(candles, entry, stop, entry_ts, tf=15, min_age_bars=30):
    """Une FVG PLUS ANCIENNE (≥ min_age_bars bougies M`tf`) et NON COMBLÉE recouvre-t-elle la zone ?"""
    lo, hi = _zone_band(entry, stop)
    cs = aggregate_candles([c for c in candles if c.get("t") is not None and c["t"] < entry_ts], tf)
    cs = sorted(cs, key=lambda c: c["t"])
    L = len(cs)
    for i in range(2, L):
        a, c3 = cs[i - 2], cs[i]
        if (L - 1 - i) < min_age_bars:
            continue
        gaps = []
        if a["h"] < c3["l"]:
            gaps.append((a["h"], c3["l"]))           # gap haussier
        if c3["h"] < a["l"]:
            gaps.append((c3["h"], a["l"]))           # gap baissier
        for gl, gh in gaps:
            if gh < lo or gl > hi:                    # ne recouvre pas la zone
                continue
            mid = (gl + gh) / 2
            if not any(c["l"] <= mid <= c["h"] for c in cs[i + 1:]):   # jamais comblé depuis
                return True
    return False
