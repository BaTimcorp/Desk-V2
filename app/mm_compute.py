# Copie TELLE QUELLE du moteur de la V1 (trading_os/app/mm_compute.py, 2026-11-28) : mêmes résultats MM que la V1.
# Seul ajout côté V2 : fiche_bt.py règle DAY_CLOSE_FN sur « cloture_jour » de config.json.
# ===== Desk Trading — calcul automatique du money management (8 modes) =====
# À partir des bougies MT5 (M1) + entrée/stop/sens + heure de sortie réelle + news éco,
# on déduit pour chaque mode le R réalisé et la durée, SANS que Tim ait à les saisir.
#
# Règles (validées par Tim le 2026-07-06) :
#  - Chaque cible k (1/2/3 RR) = ordre limite : dès que la mèche touche entrée±k·|entrée−stop|,
#    le mode est clôturé à +kR. Le stop (commun à tous) touché avant → −1R.
#  - Modes JOUR (1RR/2RR/3RR/PERR) : clôturés à 21h le jour d'entrée.
#  - Modes ON (…_ON, PE RR ON) : tenus jusqu'à la sortie réelle.
#  - News forte (FF Rouge/Orange OU Investing 3★) sur la paire OU l'USD : Tim est flat
#    10 min avant. Si la news tombe la nuit (22h→7h Paris), l'overnight est coupé à 21h la veille.
#  - Si rien n'est touché avant la clôture forcée : R = prix de marché à cet instant.
#
# ⚠️ Alignement temps : les bougies ont un timestamp `t` sur une échelle « Paris as-if-UTC »
# (cf. mt5_sync.fetch_candles + _ts du graphique). On ne compare JAMAIS `t` à un datetime naïf.
# On prend `entry_ts` (le t exact de l'entrée, calculé côté endpoint comme le graphique) comme
# ancre : scale(dt) = entry_ts + (dt - opened) en secondes. Map linéaire, sans dépendance au
# fuseau de la machine.
from datetime import datetime, timedelta, time
try:
    from zoneinfo import ZoneInfo
    _PARIS = ZoneInfo("Europe/Paris")
    _UTC = ZoneInfo("UTC")
except Exception:  # pragma: no cover
    _PARIS = _UTC = None

MODES = ["1RR", "2RR", "3RR", "4RR", "PERR", "1RR_ON", "2RR_ON", "3RR_ON", "4RR_ON", "PERR_ON"]
NEWS_MARGIN_MIN = 10          # clôture figée 10 min avant une annonce forte
DAY_CLOSE = time(22, 0)       # clôture des modes "jour" + coupes vendredi/veille-news-nuit (Tim 2026-08-02)
WED_CLOSE = time(21, 0)       # coupe du MERCREDI gardée à 21h (rollover triple swap → spread) — pas 22h
NIGHT_START = time(22, 0)     # fenêtre de nuit 22h→7h (pas d'overnight à travers une news)
NIGHT_END = time(7, 0)
# Heure de clôture « jour » PAR PROFIL (Tim 22h, Baptiste 21h) : main enregistre DAY_CLOSE_FN qui lit le
# réglage du profil actif ; sans lui (tests, scripts) → DAY_CLOSE.
DAY_CLOSE_FN = None


def _day_close():
    try:
        return DAY_CLOSE_FN() if DAY_CLOSE_FN else DAY_CLOSE
    except Exception:
        return DAY_CLOSE


def _last_sunday_day(y, m):
    from datetime import date
    x = date(y, m, 31)
    return 31 - ((x.weekday() - 6) % 7)


def _utc_to_paris_manual(d):
    """UTC naïf → Paris naïf SANS tzdata : CET (UTC+1) l'hiver, CEST (UTC+2) l'été.
    DST européen : dernier dim. mars 01:00 UTC → dernier dim. oct 01:00 UTC."""
    y = d.year
    start = datetime(y, 3, _last_sunday_day(y, 3), 1, 0)
    end = datetime(y, 10, _last_sunday_day(y, 10), 1, 0)
    return d + timedelta(hours=(2 if start <= d < end else 1))


def news_utc_to_paris(dt_utc_iso):
    """'2026-07-06T12:30:00' (UTC) → datetime Paris naïf (gère l'heure d'été). ZoneInfo si dispo,
    sinon conversion DST MANUELLE (Windows sans tzdata → ne JAMAIS renvoyer l'UTC brut = bug news 1-2h)."""
    try:
        d = datetime.fromisoformat(dt_utc_iso.replace("Z", ""))
    except (ValueError, AttributeError):
        return None
    if _PARIS is not None:
        return d.replace(tzinfo=_UTC).astimezone(_PARIS).replace(tzinfo=None)
    return _utc_to_paris_manual(d)


def fmt_dur(minutes):
    """Minutes → durée compatible avec _dur_to_min ('45min', '3h 30', '2j 6h')."""
    m = int(round(minutes))
    if m <= 0:
        return "0min"
    if m < 60:
        return f"{m}min"
    h, mn = divmod(m, 60)
    if h < 24:
        return f"{h}h" + (f" {mn:02d}" if mn else "")
    d, hh = divmod(h, 24)
    return f"{d}j" + (f" {hh}h" if hh else "")


def _is_night(dt):
    t = dt.time()
    return t >= NIGHT_START or t < NIGHT_END


def _night_eve_close(dt):
    """21h de la « veille » d'une news de nuit (le soir où l'on coupe pour ne pas dormir dessus)."""
    base = dt.date() if dt.time() >= NIGHT_START else (dt.date() - timedelta(days=1))
    return datetime.combine(base, _day_close())


def _evaluate(cands, entry_scale, end_scale, sign, entry, stop, risk, target, exact_r=False,
              be_threshold_r=None, be_r=0.0):
    """(R, minutes, note) — voir _evaluate_how (qui renvoie en plus COMMENT le mode s'est terminé)."""
    return _evaluate_how(cands, entry_scale, end_scale, sign, entry, stop, risk, target, exact_r,
                         be_threshold_r, be_r)[:3]


def _evaluate_how(cands, entry_scale, end_scale, sign, entry, stop, risk, target, exact_r=False,
                  be_threshold_r=None, be_r=0.0):
    """Parcourt les bougies (échelle scale) dans [entry_scale, end_scale].
    Renvoie (R, minutes depuis l'entrée, note).
    exact_r=True → si la cible est touchée, renvoie le R EXACT (target-entry)/risk au lieu de
    l'arrondir au multiple entier le plus proche (nécessaire pour un take-profit quelconque, ex 1,7R).
    be_threshold_r (optionnel) → BREAK-EVEN : dès que le MFE atteint be_threshold_r (en R), le stop
    passe à entry + be_r (2 pips). Activation en fin de bougie (protège dès la suivante) ; ordre
    intra-bougie identique (cible+stop même bougie = stop). Défaut None = aucun BE (comportement d'origine)."""
    if end_scale < entry_scale:
        end_scale = entry_scale
    hit_t = hit_s = None
    hit_be = False
    be_active = False
    be_price = entry + sign * be_r * risk
    last_close = entry
    last_scale = entry_scale
    ambiguous = False
    for c in cands:
        ts = c["t"]
        if ts < entry_scale:
            continue
        if ts > end_scale:
            break
        last_close, last_scale = c["c"], ts
        eff_stop = be_price if be_active else stop
        stopped = (c["l"] <= eff_stop) if sign > 0 else (c["h"] >= eff_stop)
        targeted = target is not None and ((c["h"] >= target) if sign > 0 else (c["l"] <= target))
        if targeted and stopped:
            ambiguous = True          # cible ET stop dans la même bougie M1 → choix prudent = stop
            hit_s = ts
            hit_be = be_active
            break
        if targeted:
            hit_t = ts
            break                     # cible atteinte = limite remplie
        if stopped:
            hit_s = ts
            hit_be = be_active
            break
        if be_threshold_r is not None and not be_active:      # activation BE (fin de bougie)
            mfe = (c["h"] - entry) / risk if sign > 0 else (entry - c["l"]) / risk
            if mfe >= be_threshold_r:
                be_active = True
    if hit_t is not None:
        k = round(sign * (target - entry) / risk, 2) if exact_r else float(round(abs(target - entry) / risk))
        return k, (hit_t - entry_scale) / 60, "", "tp"
    if hit_s is not None:
        if hit_be:
            return round(be_r, 2), (hit_s - entry_scale) / 60, "", "be"    # BE touché après activation = scratch
        note = "cible et stop même bougie (choix prudent = stop)" if ambiguous else ""
        return -1.0, (hit_s - entry_scale) / 60, note, "stop"
    r = sign * (last_close - entry) / risk
    # Durée = jusqu'à la DERNIÈRE bougie réellement vue, PAS la clôture programmée : si les bougies
    # s'arrêtent avant end_scale (marché fermé — ex. Vendredi Saint, jour férié, trou de données), un
    # mode « jour » (clôture 21h) ne doit pas afficher une durée fictive plus longue qu'un mode ON
    # (qui, lui, est déjà borné à la dernière bougie via on_end = min(last_ts, …)). Sans ça : jour 13h15
    # vs ON 6h = inversion aberrante. Le R, lui, est déjà figé sur last_close (on ne voit pas le futur).
    return round(r, 2), (last_scale - entry_scale) / 60, "", "end"


def compute_mm(entry, stop, direction, opened_iso, exit_iso, exit_price,
               candles, news_paris, entry_ts, exit_ts=None, take_profit=None, is_backtest=False,
               be_threshold_r=None, be_r=0.0):
    """Calcule les 8 modes (+ le mode TP_ON si take_profit fourni). candles=[{t,o,h,l,c}]
    (t = échelle bougies) ; news_paris=[datetime Paris]. entry_ts = t exact de l'entrée (ancre).
    take_profit = niveau de TP réel de Tim → mode de base « PE overnight tenu jusqu'au TP » (R exact).
    Renvoie {management, diag} — lecture seule."""
    if not entry or not stop or entry == stop:
        return {"error": "Entrée/stop manquants ou identiques — impossible de calculer le R."}
    try:
        opened = datetime.fromisoformat(opened_iso)
    except (ValueError, TypeError):
        return {"error": "Date d'entrée invalide."}
    sign = -1 if direction == "short" else 1
    if sign * (entry - stop) <= 0:
        return {"error": "Stop du mauvais côté de l'entrée (sous l'entrée en achat, au-dessus en vente)."}
    # TP du mauvais côté (faute de frappe, ex. 2.01873 au lieu de 2.04873 sur un achat) : il serait
    # « touché » dès la 1re bougie avec un R négatif aberrant (−4,76 R en 0 min) → on l'ignore.
    if take_profit is not None and sign * (take_profit - entry) <= 0:
        take_profit = None
    risk = abs(entry - stop)
    cands = sorted(candles, key=lambda c: c["t"])
    last_ts = cands[-1]["t"] if cands else entry_ts

    def scale(dt):
        return int(entry_ts + (dt - opened).total_seconds())

    # --- fenêtres de clôture (calculées en Paris puis converties en échelle bougies) ---
    day_cut = datetime.combine(opened.date(), _day_close())
    if day_cut < opened:
        day_cut = opened
    daytime_forced = None      # 1re news de JOUR après l'entrée → coupe 10 min avant
    night_cut = None           # 1re news de NUIT → coupe à 21h la veille
    night_news = None          # heure de cette news de nuit (raison affichée)
    for n in news_paris:
        if n <= opened:
            continue
        # Si Tim a TENU sa position à travers cette news (sa vraie sortie est APRÈS), on ne coupe
        # PAS les autres modes dessus : il ne coupe pas sur la news → les modes non plus (comparaison
        # juste). Seules les news qu'il n'a pas tenues (ou postérieures à sa sortie, pour les modes ON
        # qui prolongent au-delà) forcent une clôture.
        if exit_ts is not None and scale(n) < exit_ts:
            continue
        if _is_night(n):
            if night_cut is None:
                ev = _night_eve_close(n)
                if ev >= opened:
                    night_cut = ev
                    night_news = n
        elif daytime_forced is None:
            daytime_forced = n - timedelta(minutes=NEWS_MARGIN_MIN)
        if daytime_forced is not None and night_cut is not None:
            break

    # Modes JOUR : 21h, avancé si une news de jour tombe avant 21h le jour même.
    day_end = day_cut
    if daytime_forced is not None and daytime_forced.date() == opened.date() and daytime_forced < day_end:
        day_end = daytime_forced
    day_end_s = scale(day_end)

    # Clôture OBLIGATOIRE vendredi 21h : jamais de position tenue à travers le week-end (gap risk).
    # S'applique à TOUS les modes ON, même quand Tim a tenu à travers les news de la semaine.
    d2f = (4 - opened.weekday()) % 7                      # 4 = vendredi
    friday_cut = datetime.combine(opened.date() + timedelta(days=d2f), _day_close())
    if friday_cut < opened:                              # ouvert vendredi après 21h → vendredi suivant
        friday_cut += timedelta(days=7)

    # Clôture OBLIGATOIRE mercredi 21h : le rollover du mercredi (triple swap) fait exploser le spread
    # au basculement → il va chercher les stops serrés (faux stop-out, ex. #43 stoppé à ~mercredi 22h).
    # Tim ne tient jamais à travers la nuit du mercredi. Jumelle de la coupe du vendredi (tous modes ON).
    d2w = (2 - opened.weekday()) % 7                      # 2 = mercredi
    wed_cut = datetime.combine(opened.date() + timedelta(days=d2w), WED_CLOSE)
    if wed_cut < opened:                                 # ouvert mercredi après 21h → mercredi suivant
        wed_cut += timedelta(days=7)

    # Modes ON à cible : on simule « et si j'avais tenu » → PAS borné par la sortie PE réelle
    # (seul PE RR ON = la vraie sortie). Bornes = clôtures forcées (news/nuit/vendredi) + fin des données.
    on_cands_s = [last_ts, scale(friday_cut), scale(wed_cut)]
    if night_cut is not None:
        on_cands_s.append(scale(night_cut))
    if daytime_forced is not None:
        on_cands_s.append(scale(daytime_forced))
    on_end_s = min(on_cands_s)

    # RAISON de la fin de chaque fenêtre (affichée dans l'onglet MM : « pourquoi c'est fermé »).
    def _news_why(n):
        return {"why": f"Coupé 10 min avant une annonce éco ({n:%d/%m %H:%M})", "why_at": n.isoformat(timespec="minutes")}
    if daytime_forced is not None and day_end == daytime_forced:
        day_why = _news_why(daytime_forced + timedelta(minutes=NEWS_MARGIN_MIN))
    elif day_cut <= opened:          # entrée à/après l'heure de clôture : un mode « jour » n'a pas de séance
        day_why = {"why": f"Entrée après la clôture du soir ({_day_close():%H}h) : vérifie l'heure d'entrée"}
    else:
        day_why = {"why": f"Clôture du soir ({_day_close():%H}h)"}
    on_whys = [(last_ts, {"why": "Fin des bougies disponibles"}),
               (scale(friday_cut), {"why": f"Clôture du vendredi {_day_close():%H}h (week-end)"}),
               (scale(wed_cut), {"why": f"Clôture du mercredi {WED_CLOSE:%H}h (rollover triple swap)"})]
    if night_cut is not None:
        on_whys.append((scale(night_cut), {"why": f"Clôture la veille au soir : annonce éco de nuit "
                                                  f"({night_news:%d/%m %H:%M})",
                                           "why_at": night_news.isoformat(timespec="minutes")}))
    if daytime_forced is not None:
        on_whys.append((scale(daytime_forced), _news_why(daytime_forced + timedelta(minutes=NEWS_MARGIN_MIN))))
    on_why = min(on_whys, key=lambda x: x[0])[1]
    _HOW = {"tp": "Cible touchée", "stop": "Stop touché", "be": "Break-even touché"}

    mgmt = {}
    diag = {"dir": direction, "risk": round(risk, 6),
            "day_end": day_end.isoformat(),
            "on_end_min_from_entry": round((on_end_s - entry_ts) / 60, 1),
            "news_used": [n.isoformat() for n in news_paris if n > opened][:12],
            "night_cut": night_cut.isoformat() if night_cut else None,
            "daytime_forced": daytime_forced.isoformat() if daytime_forced else None,
            "targets": {}, "ambiguous": []}

    # Bougie d'entrée : si ton prix d'entrée n'est même pas dedans, l'heure (ou le prix) saisie ne colle
    # pas au marché → une cible « touchée en 0 min » n'est pas réelle (ex. EURGBP Baptiste, oct. 2026).
    _first = next((c for c in cands if c["t"] >= entry_ts), None)
    _tol = abs(entry) * 0.0001          # ≈ 1 pip
    entry_off = bool(_first and _first["t"] - entry_ts <= 120
                     and not (_first["l"] - _tol <= entry <= _first["h"] + _tol))
    if entry_off:
        diag["entry_off"] = {"candle_low": _first["l"], "candle_high": _first["h"]}

    def put(mode, r, mins, note, how=None, end_why=None):
        mgmt[mode] = {"r": r, "dur": fmt_dur(mins)}
        if entry_off and how in ("tp", "stop") and mins < 1:
            mgmt[mode]["why"] = ("Prix d'entrée absent de la bougie à cette heure : vérifie l'heure "
                                 "et le prix d'entrée (résultat faux)")
        elif how in _HOW:
            mgmt[mode]["why"] = _HOW[how] + (" (cible et stop même bougie → stop)" if note else "")
        elif how == "end" and end_why:
            mgmt[mode].update(end_why)
        elif how == "exit":
            mgmt[mode]["why"] = "Ta sortie réelle"
        if note:
            diag["ambiguous"].append(f"{mode}: {note}")

    for k in (1, 2, 3, 4):       # 4R : cible de Baptiste (chaque profil n'affiche que les siennes)
        tp = entry + sign * k * risk
        diag["targets"][f"{k}RR"] = round(tp, 6)
        put(f"{k}RR", *_evaluate_how(cands, entry_ts, day_end_s, sign, entry, stop, risk, tp,
                                     be_threshold_r=be_threshold_r, be_r=be_r), end_why=day_why)
        put(f"{k}RR_ON", *_evaluate_how(cands, entry_ts, on_end_s, sign, entry, stop, risk, tp,
                                        be_threshold_r=be_threshold_r, be_r=be_r), end_why=on_why)

    # PE RR = POINT EXTERNE : cible = TON take-profit (BACKTEST uniquement). En réel (is_backtest=False)
    # on garde l'ancien comportement (partie live non touchée, cf. Tim 2026-07-27 : PE = point externe,
    # même management que les RR, seule la cible change = mon TP).
    _pe_tgt = take_profit if (is_backtest and take_profit and take_profit != entry) else None
    put("PERR", *_evaluate_how(cands, entry_ts, day_end_s, sign, entry, stop, risk, _pe_tgt, exact_r=bool(_pe_tgt),
                               be_threshold_r=be_threshold_r, be_r=be_r), end_why=day_why)
    # PE RR ON = TA SORTIE RÉELLE, point. Dès qu'on connaît le prix de sortie on le prend, SANS
    # appliquer la clôture avant news ni la clôture de nuit : ce mode est la référence « ce que
    # j'ai réellement fait », pas une simulation. (Avant, la règle news/nuit pouvait sortir avant
    # Tim — ex. #31 AUDCHF : -0,35R simulé contre -1,0R subi — et le Labo affichait deux totaux
    # différents selon les cartes : 5,2R ici, 4,7R là.)
    if exit_ts is not None and exit_price:
        # PE RR ON = TA SORTIE RÉELLE, MAIS bornée par le stop/TP THÉORIQUES : si le prix a touché ton
        # stop (−1R) ou ton TP avant ta sortie, c'est CE résultat qui prime — un spread/slippage ne
        # doit pas faire passer un stop-out pour une sortie « meilleure que le stop » (ex. #41 : sortie
        # 1,6 pip au-dessus du stop = −0,91 alors que tu t'es fait stopper = −1R). Sinon (coupe manuelle
        # discrétionnaire AVANT tout stop/TP — mauvais pressentiment, news…), on prend ta sortie telle
        # quelle : ce n'est pas au code de la recalculer.
        hit_r = hit_min = None
        for c in cands:
            ts = c["t"]
            if ts < entry_ts:
                continue
            if ts > exit_ts:
                break
            stopped = (c["l"] <= stop) if sign > 0 else (c["h"] >= stop)
            tp_hit = take_profit is not None and ((c["h"] >= take_profit) if sign > 0 else (c["l"] <= take_profit))
            if stopped:                    # stop (ou stop+TP même bougie → prudent = stop) touché
                hit_r, hit_min = -1.0, (ts - entry_ts) / 60
                break
            if tp_hit:
                hit_r, hit_min = round(sign * (take_profit - entry) / risk, 2), (ts - entry_ts) / 60
                break
        if hit_r is not None:
            put("PERR_ON", hit_r, hit_min, "", "stop" if hit_r == -1.0 else "tp")
        else:
            put("PERR_ON", round(sign * (exit_price - entry) / risk, 2), (exit_ts - entry_ts) / 60, "", "exit")
    else:
        # Backtest (pas de sortie réelle) : PE RR ON = POINT EXTERNE = ton TP tenu overnight, mêmes
        # règles de sortie que les RR (news/nuit/mercredi/vendredi) = identique à TP_ON. Réel sans
        # sortie (position ouverte) : is_backtest=False → _pe_tgt=None → comportement d'origine.
        put("PERR_ON", *_evaluate_how(cands, entry_ts, on_end_s, sign, entry, stop, risk, _pe_tgt, exact_r=bool(_pe_tgt),
                                      be_threshold_r=be_threshold_r, be_r=be_r), end_why=on_why)

    # Mode de BASE de Tim (backtest) : PE overnight tenu jusqu'à SON take-profit (cible = TP réel,
    # R EXACT et non un multiple entier). TP touché = R exact ; stop = -1R ; sinon coupe forcée
    # (news/nuit/vendredi) au prix de marché. C'est ce mode qui donne le R de référence d'un backtest.
    if take_profit and take_profit != entry:
        diag["targets"]["TP"] = round(take_profit, 6)
        put("TP_ON", *_evaluate_how(cands, entry_ts, on_end_s, sign, entry, stop, risk, take_profit, exact_r=True),
            end_why=on_why)

    return {"management": mgmt, "diag": diag}


def _cut_windows(opened, entry_ts, news_paris, last_ts):
    """Fenêtres de clôture forcée d'un trade (partagées par le mode de base et le renfort) :
    renvoie (day_end_s, on_end_s) dans l'échelle des bougies. Extrait de compute_mm à l'identique."""
    def scale(dt):
        return int(entry_ts + (dt - opened).total_seconds())
    day_cut = datetime.combine(opened.date(), _day_close())
    if day_cut < opened:
        day_cut = opened
    daytime_forced = night_cut = None
    for n in news_paris:
        if n <= opened:
            continue
        if _is_night(n):
            if night_cut is None:
                ev = _night_eve_close(n)
                if ev >= opened:
                    night_cut = ev
        elif daytime_forced is None:
            daytime_forced = n - timedelta(minutes=NEWS_MARGIN_MIN)
        if daytime_forced is not None and night_cut is not None:
            break
    day_end = day_cut
    if daytime_forced is not None and daytime_forced.date() == opened.date() and daytime_forced < day_end:
        day_end = daytime_forced
    day_end_s = scale(day_end)
    d2f = (4 - opened.weekday()) % 7
    friday_cut = datetime.combine(opened.date() + timedelta(days=d2f), _day_close())
    if friday_cut < opened:
        friday_cut += timedelta(days=7)
    d2w = (2 - opened.weekday()) % 7
    wed_cut = datetime.combine(opened.date() + timedelta(days=d2w), WED_CLOSE)   # mercredi gardé à 21h
    if wed_cut < opened:
        wed_cut += timedelta(days=7)
    on_cands_s = [last_ts, scale(friday_cut), scale(wed_cut)]
    if night_cut is not None:
        on_cands_s.append(scale(night_cut))
    if daytime_forced is not None:
        on_cands_s.append(scale(daytime_forced))
    return day_end_s, min(on_cands_s)


def compute_add_modes(entry, stop, direction, opened_iso, candles, news_paris, entry_ts,
                      add_entry, add_stop, add_ts, take_profit=None, is_backtest=False):
    """RENFORT (pyramidage) : un AJOUT entré à add_ts (prix add_entry, stop add_stop) qui SUIT chaque
    mode de management du trade de base — MÊME cible (les niveaux du BASE : k·R depuis l'entrée de base,
    ou le take-profit), MÊMES clôtures forcées (21h/news/mercredi/vendredi), même échelle de temps.
    Le R de l'ajout est mesuré sur SON PROPRE risque (add_entry↔add_stop). Renvoie {mode: {r, dur}}.
    Réutilise `_cut_windows` = exactement la même logique de coupe que compute_mm (pas de divergence)."""
    if not entry or not stop or entry == stop or not add_entry or not add_stop or add_entry == add_stop:
        return {}
    try:
        opened = datetime.fromisoformat(opened_iso)
    except (ValueError, TypeError):
        return {}
    sign = -1 if direction == "short" else 1
    risk = abs(entry - stop)
    add_risk = abs(add_entry - add_stop)
    cands = sorted(candles, key=lambda c: c["t"])
    last_ts = cands[-1]["t"] if cands else entry_ts
    day_end_s, on_end_s = _cut_windows(opened, entry_ts, news_paris, last_ts)
    a_start = max(int(add_ts), entry_ts)          # l'ajout n'existe qu'à partir du rebond

    def ev(end_s, target):
        if target is None or end_s < a_start:
            return None
        # exact_r=True : le R de l'ajout jusqu'à la cible du BASE = (cible - add_entry)/add_risk (arbitraire)
        r, mins, _ = _evaluate(cands, a_start, end_s, sign, add_entry, add_stop, add_risk, target, exact_r=True)
        return {"r": r, "dur": fmt_dur(mins)}

    out = {}
    for k in (1, 2, 3):
        tgt = entry + sign * k * risk             # cible du mode BASE (pas de l'ajout)
        out[f"{k}RR"] = ev(day_end_s, tgt)
        out[f"{k}RR_ON"] = ev(on_end_s, tgt)
    pe_tgt = take_profit if (take_profit and take_profit != entry) else None
    out["PERR"] = ev(day_end_s, pe_tgt)
    out["PERR_ON"] = ev(on_end_s, pe_tgt)
    return {m: v for m, v in out.items() if v is not None}
