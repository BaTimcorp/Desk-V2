# Desk V2 — instructions pour Claude

Nouvelle version du cockpit de trading de Tim et Baptiste, **construite à côté de la V1** (en ligne sur
https://desk-trading.onrender.com, code sur GitHub `BaTimcorp/Desk`, dossier `trading_os`). Elle la
remplacera seulement quand elle sera prête.

**Où vit ce projet** : un dossier `Desk V2` sur le Google Drive, synchronisé sur le PC par Google Drive
pour ordinateur. **Depuis le 02/12/2026 (décision de Baptiste) : aussi dans le dépôt GitHub PRIVÉ `BaTimcorp/desk-v2`**
(jamais dans le dépôt de la V1 `BaTimcorp/Desk`), pour l'héberger sur Render à la place de la V1 (voir
DEPLOIEMENT.md). Les PC lancent toujours la copie du Drive : garder le Drive et le dépôt identiques. Le Drive garde l'historique des versions de chaque
fichier ; avant un gros changement, propose quand même de copier le fichier concerné en `.bak`.

## Objectif de la V2
**Un desk qui s'appuie le plus possible sur MT5.** Comptes, positions, historique, bougies et ticks
viennent directement de MetaTrader 5, et le desk **calcule à partir de ces données** : stats, R, money
management, tests du Labo, alertes. On saisit à la main le moins possible.

## Plan (dans cet ordre, ne pas sauter d'étape)
| Phase | Contenu | État |
|---|---|---|
| **1. Version locale** | Le desk tourne sur le PC Windows, à côté de MT5, en lecture seule | ⏳ en cours |
| 2. En ligne | Hébergé sur Render (comme la V1) | plus tard |
| 3. MT5 hébergé | MT5 tourne 24h/24 sur un VPS Windows, plus besoin du PC | plus tard |
| 4. Ordres | Le desk passe des ordres, avec garde-fous | ✅ **compte démo, avec code PIN** (décision de Baptiste, 20/11/2026) · ✅ **prop firms cochées dans les réglages, avec garde-fous** (accord de Tim ET Baptiste, 09/12/2026) · comptes réels d'un broker classique : plus tard, avec l'accord de Tim ET Baptiste |

## Règles absolues
- **Lecture seule par défaut, sur tous les comptes.** Les ordres s'activent appareil par appareil :
  clic sur « Lecture seule » (en bas à gauche) + code PIN (créé sur le PC, haché dans
  `%USERPROFILE%\.deskv2\pin.json`, hors du Drive). Actif 12 h au plus, et coupé à chaque redémarrage du desk.
- **Ordres : compte DÉMO, ou PROP FIRM dont la case « Autoriser les ordres » est cochée** (Paramètres › Réglages
  des comptes, `ordres_propfirm` ; accord écrit de Tim ET Baptiste le 09/12/2026). `order_send` / `order_check`
  ne sont appelés que par `app/ordres.py`, qui vérifie à CHAQUE ordre : PIN donné ; compte démo, ou prop firm
  cochée (détection par serveur / société, liste `PROPFIRMS`, ou `"propfirm": true` dans config.json) ; et sur
  une prop firm : **stop obligatoire** (ouverture et modification), **risque max 2,5 % de la balance par trade**,
  **perte du jour max 5 % spread compris** (`ordres.journee` : perdu depuis minuit Paris + tout jusqu'aux SL +
  le nouveau trade, base = plus petit de la balance du matin et du capital de départ ; le réglage du compte peut
  l'abaisser, jamais la monter). Bouton d'urgence = tout fermer + annuler les ordres en attente. Jamais d'ordre en
  ligne, sauf **compte DÉMO par l'agent du PC** (`relais_ordres.py`, Tim 20/12, accord de Baptiste rapporté par Tim). Ne jamais affaiblir ces contrôles ni ouvrir les ordres aux comptes réels d'un broker classique sans
  l'accord écrit de Tim ET Baptiste.
- `app/mt5_source.py` reste en lecture seule (liste blanche `AUTORISE`) : n'y ajoute que des fonctions de lecture.
- Chaque ordre (accepté ou refusé) est noté dans la table `ordres` de desk.db.
- **Ne jamais toucher à la V1** : ni son code, ni ses bases `cockpit.db`, ni son dossier Drive « Desk Trading »,
  ni Render. La V1 sert de **référence** : on peut lire son code (GitHub `BaTimcorp/Desk`, dossier
  `trading_os`) et reprendre ses calculs.
- Préviens avant toute action irréversible (suppression, écrasement de données).
- Aucun mot de passe ni token dans le code ou dans `config.json` : MT5 est déjà connecté au compte.
- Ne jamais tuer les processus python du bot `forex_algo` qui tourne sur le même PC.

## Comment travailler avec Baptiste et Tim
- Ils expliquent leurs besoins en français, en langage simple. **Réponds en français, simplement**,
  avec des tableaux quand ça aide.
- Chaque besoin validé va dans `BESOINS.md` (ce qu'on veut, pourquoi, état). Relis ce fichier en début
  de session, mets-le à jour quand un besoin est ajouté, fait ou abandonné.
- Pour un besoin flou, pose 1 à 3 questions courtes avant de coder.
- Avant de coder un calcul qui existe déjà dans la V1, regarde comment la V1 le fait (voir plus bas)
  et dis si tu le reprends tel quel ou si tu l'améliores.
- Après chaque changement : teste-le (le desk tourne-t-il ? l'endpoint répond-il ?), puis explique en
  2-3 lignes ce qui a changé et comment le voir. Le serveur ne se recharge pas tout seul : dis de
  fermer et relancer `lancer.bat` après une modification du code Python.

## Architecture actuelle
| Fichier | Rôle |
|---|---|
| `app/mt5_source.py` | Accès MT5 en lecture seule, liste blanche, bascule entre comptes, reconnexion auto, symboles avec suffixe broker |
| Profils (Baptiste / Tim) | Demande Baptiste 27/11 : « Qui se connecte ? » à l'ouverture (retenu par appareil, `localStorage deskProfil`), bouton profil + « Comptes » en bas à gauche. La page envoie `?profil=` à chaque appel (`api()`), le serveur le lit (`profil_actif()`, contextvar). config.json : `profils` [{id, prenom, profil_v1}] (défaut Baptiste + Tim) et `profil` sur chaque compte (absent = 1er profil). Dashboard / Journal / Trading / Danger / Rollover = comptes du profil ; Backtest = import V1 `Desk Trading/profils/<profil>` (source `v1:<profil>`, meta `import_v1:<profil>`) ; setups (réactions) = colonne `profil`. Gestion des comptes depuis le desk : `/api/gestion/comptes` (écrit config.json, jamais de mot de passe). MT5 : 1 terminal par compte connecté en même temps |
| `app/notifs.py` | Notifications du Dashboard (pas d'icône en haut ; liste validée par Baptiste le 27/11) : annonce forte < 60 min, position exposée 24 h, sans SL / sans TP, drawdown global et perte du jour (50/70 % des limites `drawdown_max_pct` / `perte_jour_max_pct`, les 2 chiffres affichés), ordre stop annulé auto, mercredi clôture 21 h, trade à journaler (copie lecture seule de la V1), entrée en position < 30 min (risque réel vs `risque_max_pct`), Danger news FERMER/SERRER, Rollover FERMER 22 h (dès 16 h), ordre stop à < `notif_ordre_pips`, MT5 / Algo Trading, conso Render V1 (`Desk Trading/conso_render.json`, lecture seule). Croix = `notifs_masquees` par profil (14 j). Retirées : week-end, brouillon, +1R |
| `app/surveillance.py` | Annulation auto des ordres STOP (demande Baptiste 25/11/2026) : Buy Stop supprimé si le prix touche le BAS de l'OB avant de le déclencher (Sell Stop : le HAUT). Niveau = champ « Annuler si le prix touche » (rempli par l'OB de l'extension) ou modifiable dans « Ordres en attente » ; table `surveillances`. Fil lancé au démarrage, vérifie chaque seconde (bid + bougies M1 commencées après la pose), même navigateur fermé et après un redémarrage. N'annule que l'ordre surveillé, sans PIN, et seulement sur un compte où les ordres sont permis. Notification Dashboard 6 h |
| `app/fiche_bt.py` + `app/mm_compute.py` | **Prise de trade backtest V2** (28/11) : fiche à onglets Infos (entrée/SL/TP, menu « Tous les niveaux » de l'extension, date/heure de Paris, session auto) · Captures (Ctrl+V / glisser / extension + graphique « vérifier » Lightweight Charts servi par le desk `/lightweight-charts.js`) · MM (moteur V1 copié tel quel, bougies M1 MT5, coupe news danger) · PE (chaque niveau : ordre à l'entrée de zone, même stop, cible TP ; déclenché si touché avant le TP ; R PE / PE ON) · News (±4 j : `events_clean.db` puis `economic_events` de la copie V1 puis calendrier actuel) · Rollover (onglet Nuit de la V1, prix 22 h = bougie MT5). Backtests V2 = table `backtests` source `v2:<profil>` (V1 en lecture seule), routes `/api/bt*` |
| `app/captures.py` | Captures des backtests : V1 lues dans la copie de la base + `Desk Trading/captures/<profil>/`, V2 dans `.deskv2/data/captures/` (table `captures`). Jamais envoyées avant « Charger les captures » ; image en vrai fichier, adresse avec empreinte = cache navigateur |
| `app/idees.py` | Onglet « Idée de trade » = ancien Suivi du trade V1 (préparer, idées gardées, positions + plan en prix de bascule) ; bouton « Depuis une idée » dans Trading |
| `app/reactions.py` | Réaction aux niveaux (page **Labo** depuis le 29/11, retirée de Backtest le 28/11 ; Ctrl+V d'un setup TV sur la page Labo ; sources « Tout / Backtests V2 / Setups TradingView » `?source=` : backtests V2 mesurés par `fiche_bt.reactions_bt`, rangé dans `brut.reactions`, rattrapage de fond ; pas de V1 : pas de Fibo) : setups collés depuis l'extension V2 (table `setups`), bougies M5 de MT5 après la fin de l'impulsion (7 j max), par zone : touchée, tenue (retour au 0 du Fibo sans clôture au-delà), R max (stop de l'outil Position sinon bas de zone), pénétration, délai |
| Page **Labo** (`/api/labo/ob`, `chargerOB` dans index.html) | 29/11, demande de Baptiste « un où on voit les résultats d'impact et de gain pour chaque OB » : pour chaque OB (classique, 0,618, 0,5, OB 1 bougie, 4 variantes au-dessus/en dessous du 0,618), sur les backtests V2 du profil — IMPACT : touché après le 0 du Fibo (n, %), réaction moyenne (pips, `phases.par_ob[].reaction.pips`), profondeur dans l'OB (%) ; GAIN : ordre limite sur l'OB, même stop, cible TP (`brut.pe` = fiche_bt.pe_niveaux, rangé à l'enregistrement et par le rattrapage) : déclenché, % gagnants, R total, R moyen en PE (jour) / PE ON / TP. « Réaction aux niveaux » retirée de l'affichage (`#labo-reserve` caché, code gardé). **Labo V1 recopié (même jour) DÉBRANCHÉ** : fichiers `labo.py`, `labo_v1.py`, `labo_base.py`, `labo_engine.py`, `static/labo.js`, `static/labo.css` gardés dans le dossier mais plus importés ni servis (pour le remettre : `labo.brancher(...)` en fin de main.py, routes /labo.js /labo.css, balises dans index.html — voir l'historique de cette ligne) ; `labo_v1.py` = fonctions de la V1 (main.py) extraites mot pour mot, `labo_base.py` = base au format V1 `labo_<profil>.db` (copie V1 + backtests V2). |
| `extension/` | Extension Chrome « Envoyer au desk V2 » (à charger non empaquetée depuis ce dossier) : outil Position + OB (rectangle) + Fibo, Fibo et zones communes (rectangle, 0,618, 0,5). Les 5 OB (1 bougie, contre / toutes couleurs au-dessus et en dessous du 0,618) sont calculés par le DESK sur les bougies M15 de MT5 (`reactions.zones_bougies`), quelle que soit l'UT du graphique (demande Baptiste 26/11). Un clic = capture de l'UT du graphique + M15/H1/H2/H4 (bascule puis UT et zoom remis, 06/12) ; shots = `[{ut, data}]`, remplacés à chaque clic. Cadrage en bougies (`getTimeScale().setBarSpacing/setRightOffset`) : `setVisibleRange` n'est PAS implémenté sur TradingView.com. Dessins de tendance (4.0 le 06/12, couleurs changées en 4.1 le 10/12 par Baptiste) : verticale NOIRE ou BLANC PUR (#FFFFFF exactement) = fond, verticale « presque blanche » (le blanc juste à droite dans la palette TV : tout gris très clair ≠ #FFFFFF, canaux ≥ 180) ou ROUGE = nouveau départ ; le message de l'extension affiche la couleur lue, ligne de tendance ROUGE = gros CHoCH → `tendance:{noire, rouge, chochs, entree}` (s UTC ; clés gardées : noire = fond, rouge = nouveau départ), rangé dans `brut.tendance`. Message court (2 lignes), pastille verte = nb de captures. JSON `{desk:"tv", v:3, …, ob, fibo, zones[{cle, nom, ut, haut, bas}], uts}`. `tv.js` = la fonction, `background.js` = tv.js + gestion du panier |
| `app/coussin.py` | **Coussin des news propre** (Baptiste 08/12, ADP Weekly) : même mesure que `news_hold.db` de la V1 (ticks MT5 bid/ask, décision −10 min → +60 min, survie 70 %, spread côté short) mais SANS les sorties où une autre news de la paire + USD plus forte (ou de même couleur à une autre minute) tombe dans la fenêtre. Calcul en fond sur le PC (`coussin.charger_config`), rangé en meta `coussin:<PAIRE>|<DEV>|<titre>` (partagé par synchro.py, lu en ligne), refait tous les 7 j ; utilisé par `idees._wick` (src `propre`) dès 6 sorties propres, sinon valeur V1 |
| `app/ordres.py` | **Seul passage d'ordres** : compte démo ou prop firm cochée (revérifié à chaque ordre ; garde-fous prop : SL obligatoire, 2,5 %/trade, 5 %/jour spread compris, `journee()`, réglages lus par le crochet `ordres.REGLAGES` branché dans main.py), calcul des lots selon le risque, ouvrir / modifier / BE / fermer (partiel) / annuler / tout fermer, journal `ordres` |
| `app/relais_ordres.py` + `agent/` | **Ordres à distance, étape 1, DÉMO** (Tim 20/12 ; accord de Baptiste rapporté par Tim le 20/12 ; éteint par défaut) : le desk en ligne n'envoie toujours aucun ordre MT5 (`ordres._appel` refuse) ; il transmet une demande (`desk_ordre`) à l'agent 2.0, et `agent/ordres_distance.py` exécute `app/ordres.py` SUR LE PC après ses propres contrôles (`ordres.AVANT_ENVOI` : bon login, démo ; `GARDE_FOUS_DEMO` : garde-fous prop). Une clé par clic : jamais de renvoi, réponse perdue = `/api/trading/commande` (`ordres.Incertain` → recherche par commentaire). `LIEN` partage le terminal entre lectures et ordres. Données du PC : `.deskv2/ordres_distance/`. Après toute modification : `outils/test_ordres_distance.py` |
| `app/bot.py` | **Bot de gestion** (Tim 20/12, DÉMO) : tourne DANS l'agent (`ordres_distance.passer_bot`, toutes les 10 s, même desk en ligne coupé et sans PIN après redémarrage). Table `bot_plans` (attente → envoi → place → position → fini ; a_confirmer). Aucune règle à lui : `idees.verdict_plan` (ordre en attente) et `idees.timeline` (position). Setups corrélés du même compte : un seul ordre posé, le plus proche de son entrée (`_passe_devant`, Tim 22/12). « envoi » écrit AVANT MT5 : jamais de renvoi, recherche par commentaire. Donnée manquante = ne pose rien ; news sans mesure = ferme. Bases `news_hold` / `rollover` recopiées du Drive (clé `marche` de ordres_distance.json). Page : bloc `BOT` d'index.html, routes `/api/trading/bot*`. Après toute modification : `outils/test_bot.py` + `outils/test_ordres_distance.py` |
| `app/acces.py` | Accès depuis un autre appareil (téléphone, Tim, Tailscale) : code d'accès hors du Drive, blocage après 5 essais. Code PIN des ordres (création sur le PC seulement, jeton par appareil 12 h) |
| `app/main.py` | Serveur FastAPI : `/api/backtests` (GET), `/api/backtests/import` (POST), `/api/etat`, `/api/profil`, `/api/comptes`, `/api/compte`, `/api/positions`, `/api/historique`, `/api/bougies`, `/api/symboles`, `/api/dashboard` |
| Dernière lecture MT5 gardée (`main._mt5`, Baptiste 29/12) | Lectures réussies des fonctions de `MEMO_FN` (compte, positions, historique, ordres, `lire` de `_lecture` / `mes_comptes` / `accueil`) gardées en mémoire + meta `mt5memo:<compte>:<clé>` (écrite au plus toutes les 5 min, partagée par synchro.py). MT5 fermé (502/503) = dernière lecture renvoyée, compte dans `HORS_LIGNE` → en-tête `X-Desk-Hors-Ligne` (bandeau jaune `#hors-ligne`), `hors_ligne` dans `/api/etat-comptes` et `/api/mes-comptes`. Les ordres (`ordres.py`) ne passent jamais par là |
| Parcours prop firm (`main.termines`, Baptiste 29/12) | Réglages `phase` (phase1/phase2), `suite_de` (compte de l'étape d'avant), `statut` (en_cours/reussi/perdu/ferme). Compte TERMINÉ = cité dans le `suite_de` d'un autre, ou statut réussi/perdu/fermé : `comptes_actifs()` le retire de `/api/comptes`, `/api/etat-comptes`, Dashboard « tous », Trading, bot, bandeau hors ligne et `demarrage.ouvrir_mt5` ; `_mt5` lui sert la dernière lecture gardée sans appeler MT5 ; `/api/mes-comptes` le garde avec `termine` (onglet Comptes : ligne « Parcours » + carte compacte) ; Journal « tous » le garde (`_noms_comptes(tous=True)`) |
| `app/calculs.py` | Calculs à partir des données brutes MT5 (aucun accès MT5) : trades regroupés par position, courbe d'équité, drawdown, P&L du jour |
| `app/stockage.py` | Base SQLite de la V2, HORS du Drive : `%USERPROFILE%\\.deskv2\\data\\desk.db` (table `backtests`, `meta`) |
| `app/synchro.py` | **Données partagées entre les PC** (30/11, demande de Baptiste « mes datas sont pas synchro ») : desk.db reste hors du Drive ; chaque PC écrit SON fichier `Desk V2/donnees/pc_<nom du PC>.json` (tous ses enregistrements + heure de dernière modification, suppressions comprises) et relit ceux des autres : la version la plus récente gagne. Table `synchro(cle, empreinte, le)` = dernier état connu ; colonne `backtests.uid` = identifiant commun d'un backtest V2 entre PC. Partagés : backtests V2 (+ captures, phases, PE), setups TV, idées, raisons (`meta raisons:*`), notifications masquées, journal des ordres ; images dans `donnees/captures/`. PAS partagées : `surveillances` (liées au MT5 de chaque PC). Backtests V1 : ré-importés tout seuls sur chaque PC quand la base V1 du Drive change. Fil `synchro-pc` toutes les 60 s ; `GET /api/synchro` = état, `POST` = tout de suite ; dossier changeable avec `dossier_donnees` dans config.json. ⚠️ Pas de fusion « même backtest saisi deux fois » (testée : elle supprimait des backtests identiques) |
| `app/en_ligne.py` + `app/distant.py` + `app/drive.py` + `app/profils_distants.py` + `render.yaml` + `DEPLOIEMENT.md` | **Desk en ligne** (`DESK_EN_LIGNE=1`, Render, à la place de la V1 — décision de Baptiste 02/12) : MT5 par l'agent de la V1 sur le PC (`distant.py` = mt5_remote de la V1 : faux module MetaTrader5 installé AVANT mt5_source, websocket `/agent/ws`, jetons `DESK_AGENT_TOKEN_<PROFIL>`, `/api/agent/ping` répond ready=False pour que l'agent n'envoie aucune base) ; AUCUN ordre en ligne (`ordres._appel` refuse, `/api/etat` ordres_possibles=False, pas d'annulation auto) ; code d'accès toujours demandé (`acces.local` = faux) ; données sur le Drive via l'API avec les identifiants Google de la V1 (`drive.py` = gdrive V1) : « Mon Drive/Desk V2 en ligne/ » = `serveur.json.gz` (lot de synchro du serveur, rejoué au démarrage), `config.json` (envoyée par le PC), `code_acces.txt` (créé par le serveur, recopié sur les PC par Google Drive), `captures/` ; « Desk Trading » V1 LU seulement (profils/*/cockpit.db, marche/*.db, conso_render.json, captures V1 à la demande) dans `DESK_V1_DOSSIER` (`stockage.dossier_v1`). Sauvegarde au plus toutes les 10 min + à l'arrêt. **Mise à jour Render = 2 serveurs un instant** (21/12, 2 backtests de Baptiste perdus) : au démarrage, les versions de `serveur.json.gz` des 36 dernières heures (historique du Drive) sont fusionnées comme des PC de plus (`_fusionner_versions`) ; avant chaque sauvegarde, si le fichier a été réécrit par un autre serveur, sa version est fusionnée d'abord (`_rattraper_autre_serveur`). PC ↔ serveur : `synchro.echanger_serveur` (toutes les minutes, lot envoyé seulement s'il a changé, gzip) → `/api/synchro/echange`, `/api/synchro/image/<nom>` (en-tête `X-Desk-Code`) ; `serveur_en_ligne` dans config.json. Bougies du PC en ligne : `distant.hist_m1` (agent). `/healthz` libre |
| `app/profil_prive.py` + onglets Comptes / Paramètres (02/12, demande de Tim) | **Profils privés** : code par profil (PBKDF2, meta `profilcode:<id>`, partagé par synchro.py), cookie `desk_profil_<id>` 180 j : code demandé UNE fois par appareil (Baptiste 09/12 ; avant, Tim 02/12 : redemandé à chaque chargement), « Verrouiller sur cet appareil » pour le refermer ; **option par profil « Demander mon code quand on ouvre le desk »** (Baptiste 16/12 : « le code uniquement pour prendre des trades ») : décochée = `sans_connexion` dans `profilcode:<id>` (partagé par synchro), profil ouvert sans code partout (`profil_prive.sans_connexion`, `/api/profil/connexion`, code exigé pour changer) ; **profils de Baptiste ET de Tim : toujours ouverts sans code, définitivement** (Baptiste 28/12, accord de Tim rapporté par Baptiste le 28/12 ; `profil_prive.OUVERTS`, plus de case) : le code ne sert plus qu'aux ordres (PIN) ; ordres = PIN, coffre = son mot de passe ; le middleware `garde` (`_profil_ferme`) refuse toute route `/api/` d'un profil verrouillé (401 `profil_verrouille`) et un `compte=` d'un autre profil (403) ; `/api/profil` et `/api/gestion/comptes` cachent les comptes des profils verrouillés. Code du profil = 4 chiffres (Tim 02/12 ; 5 essais par adresse, 15 au total puis 30 min). En ligne : plus de code d'accès commun, un profil sans code est fermé (1re création = code d'accès une fois). **Coffre** (`coffre:<id>`) chiffré DANS la page (AES-GCM, PBKDF2 310 000 tours) avec SON mot de passe (8 caractères min., à part du code ; coffre d'avant = ancien code du profil) : le serveur ne stocke qu'un bloc illisible. Comptes ajoutés en ligne : meta `comptesweb:<profil>` (gardés à part de la config du PC). **Réglages des comptes** (`reglages:<id>` : type financé/challenge/perso, objectif, limites, cycle et part des payouts, `risque_defaut_pct` = risque proposé dans Trading pour ce compte (Baptiste 09/12, renvoyé par `ordres.statut`), `ordres_propfirm`). **Onglet Comptes** : `/api/mes-comptes?mois=` (`calculs.resume_compte`, cache 25 s) ; payouts = retraits (deals BALANCE négatifs) lus dans MT5. Accueil : bandeau LIVE + prochaine annonce + mes comptes, chiffres toutes les 30 s |
| `app/import_v1.py` | Import des backtests de la V1 : COPIE `<Mon Drive>/Desk Trading/profils/<profil_v1>/cockpit.db` dans `.deskv2\\data`, lit la copie en lecture seule (`kind='backtest'`), met à jour par id V1. Rien n'est jamais écrit côté V1 |
| `app/static/index.html` | Page unique (HTML + CSS + JS sans framework) : menu Dashboard / Backtest (vues `#dashboard`, `#backtest`) |

**Interface (choix de Baptiste)** : style « Verre » — fond bleu nuit avec halos bleu/violet, cartes translucides
(`backdrop-filter`), coins très arrondis, accent en dégradé bleu `#3B82F6` → violet `#8B5CF6`, police Plus Jakarta Sans,
menu latéral icônes + texte avec l'état MT5 en bas. **Thème sombre uniquement** (pas de thème clair). Les pages du
menu sont ajoutées une par une, quand Baptiste les demande. Icônes en SVG dans la page (pas de CDN d'icônes).
| `config.json` | Les comptes : nom, chemin du `terminal64.exe`, login (créé par le lanceur à partir de `config.exemple.json`) |
| `lancer.bat` + `app/demarrage.py` | Lanceur (double-clic) : installe la 1re fois ; ouvre les MT5 des comptes de config.json (`terminal`) et l'agent MT5 du desk en ligne (dossier avec desk_agent.py + lancer_agent.bat, cherché sur Bureau / Téléchargements / Documents puis retenu dans `%USERPROFILE%\.deskv2\agent.txt` ; `agent` dans config.json pour l'imposer, "" = jamais) seulement s'ils ne tournent pas déjà, sans jamais rien fermer (demande Baptiste 08/12) ; lance le desk sur http://localhost:8800 et ouvre le navigateur dès que `/healthz` répond |

**Fichiers lourds ou vivants HORS du Drive** : l'environnement Python est dans `%USERPROFILE%\.deskv2\venv`
(créé par `lancer.bat` ; pas dans AppData : le Python du Microsoft Store y redirige les fichiers), et les futures bases SQLite iront dans `%USERPROFILE%\.deskv2\data` : une base
SQLite ouverte pendant que Google Drive la synchronise peut s'abîmer. Partage entre les PC = fichiers
`donnees/pc_<PC>.json` écrits par le desk (synchro.py), jamais la base elle-même.

**Envoyer un fichier modifié sur le Drive (Claude)** : TOUJOURS mettre l'ancien à la corbeille D'ABORD, puis
créer le nouveau. Jamais l'inverse : le 27/11/2026, créer le nouveau avant de jeter l'ancien a fait
disparaître main.py, calculs.py, notifs.py et index.html du PC (2 fichiers du même nom un instant →
Google Drive pour ordinateur les a perdus) et le desk ne démarrait plus.

Pile technique : Python 3.12, FastAPI, librairie officielle `MetaTrader5` (Windows uniquement), SQLite
quand il faudra stocker, front HTML/CSS/JS simple. Reste simple : pas de framework front, pas de
dépendance lourde sans raison.

## Pièges MT5 connus (appris sur la V1)
- **Heures en heure serveur du broker** (FTMO : UTC+2 l'hiver, UTC+3 l'été), pas en UTC.
  `copy_rates_range` attend aussi des dates en heure serveur. Toujours convertir (`decalage_serveur()`).
- La librairie ne parle qu'à **un terminal à la fois** : 1 terminal MT5 installé par compte, bascule
  via `utiliser_compte()` (shutdown puis initialize sur l'autre `terminal64.exe`).
- Un trade = plusieurs « deals » (entrée `entry=0`, sortie `entry=1`, sorties partielles), reliés par
  `position_id`. Le P&L réel = profit + commission + swap de tous les deals de la position.
- Le stop initial n'est pas dans les deals : il faut le lire dans les ordres (`history_orders_get`)
  ou au moment où la position est ouverte. Sans stop initial, pas de R.
- L'historique de bougies dans MT5 est limité (réglage « Max bars ») : pour les vieux trades, la V1
  utilise aussi une base de bougies M1 locale (`histdata_m1.db`).

## Où trouver les calculs de la V1 (référence)
Chemins dans le dépôt GitHub `BaTimcorp/Desk` (`git clone` à côté si besoin, en lecture seule).

| Sujet | V1 |
|---|---|
| Money management (8 modes, R par cible, raisons de sortie) | `trading_os/app/mm_compute.py` |
| Tests du Labo (stop, BE, trailing, seconde chance…) | `trading_os/app/labo_engine.py`, `main.py` (`_stopopt_for_trade`…) |
| Import des trades depuis MT5 | `trading_os/app/mt5_sync.py` |
| Suivi des positions ouvertes | `trading_os/app/trade_follow.py` |
| News / calendrier éco | `trading_os/app/calendar_fetch.py`, `news_verdict.py` |
| Alertes Telegram | `trading_os/app/telegram_alerts.py` |
| Agent MT5 (liste blanche lecture seule) | `trading_os/agent/desk_agent.py` |
| Notes de conception détaillées | `trading_os/CLAUDE.md` |
