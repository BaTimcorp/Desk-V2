# Besoins du Desk V2

Liste vivante : Baptiste et Tim expliquent, Claude note ici et tient l'état à jour.
État : 💡 idée · ✅ validé (à faire) · ⏳ en cours · ✔️ fait · ❌ abandonné

## Déjà en place
| # | Besoin | État |
|---|---|---|
| 0 | Se connecter à MT5 en lecture seule, voir compte, positions ouvertes et transactions récentes | ✔️ |
| 1 | Interface style « Verre » (choix de Baptiste) : bleu nuit, cartes translucides, accent bleu → violet, menu latéral. Thème sombre uniquement, pas de thème clair | ✔️ |
| 2 | Dashboard : équité, P&L du jour (fermé + flottant), drawdown depuis le plus haut (anneau, limite `drawdown_max_pct`), marge libre, courbe d'équité (1J/1S/1M/3M/Tout), derniers trades, positions ouvertes | ⏳ à valider sur le vrai MT5 |

## À faire
| # | Besoin | Pourquoi | État |
|---|---|---|---|
| 5 | Courbe d'équité qui part de 0 = capital de départ (10 000 $) : elle montre le gain cumulé, sans les dépôts/retraits. Capital = `capital_initial` dans config.json, sinon 1er dépôt lu dans MT5 | Demande de Baptiste | ⏳ à valider sur le vrai MT5 |
| 6 | Page Backtest : import des backtests de la V1 (bouton « Importer depuis la V1 », relit `Desk Trading/profils/baptiste/cockpit.db` en LECTURE SEULE via une copie), R total, nb, réussite, drawdown max, courbe des R cumulés, tableau par paire, liste, filtre charts propres / setup seul | Demande de Baptiste | ⏳ à valider sur le vrai PC |
| 7 | Onglet Dashboard : notifications, trades en cours, annonces du jour ; Journal = ancien dashboard + calendrier des trades | Demande de Baptiste | ⏳ à valider |
| 8 | Onglets Calendrier, Danger news, Rollover refaits à l'identique de la V1 (lecture seule des bases V1 `Desk Trading/marche/*.db`) | Demande de Baptiste | ⏳ à valider |
| 9 | Desk joignable de n'importe quel réseau (téléphone, PC de Tim, 4G via Tailscale) avec code d'accès ; reconnexion auto ; brokers à suffixe | Demande de Baptiste | ⏳ à valider |
| 10 | Onglet Trading : accès total au compte DÉMO (ouvrir au marché / limite / stop, lots selon risque %, SL/TP, BE, ½, fermer, annuler, tout fermer, journal). Comptes réels bloqués | Demande de Baptiste | ⏳ à valider sur le vrai MT5 démo |
| 11 | Lecture seule par défaut sur tous les comptes ; clic sur « Lecture seule » + code PIN pour activer les ordres ; prop firms toujours bloquées | Demande de Baptiste | ⏳ à valider |
| 12 | Extension V2 : OB (rectangle) + Fibo + 8 lignes par setup (OB Fibo classique, OB 1 bougie, OB baissier / toutes couleurs au-dessus et en dessous du 0,618, niveaux 0,618 et 0,5) en M15, H1, H2, H4 ; page Backtest : stats de réaction par zone | Demande de Baptiste | ⏳ à valider sur le vrai TradingView |
| 13 | Ordre stop annulé automatiquement si le prix touche le bas de l'OB (haut en vente) avant de le déclencher | Demande de Baptiste | ⏳ à valider sur le vrai MT5 démo |
| 14 | Profils Baptiste / Tim : choix à l'ouverture, comptes MT5 par profil (gérés dans le desk), stats, trading, backtests et réactions séparés | Demande de Baptiste | ⏳ à valider |
| 15 | Notifications du Dashboard revues (liste de Baptiste) + croix pour supprimer + limite Render comme avant | Demande de Baptiste | ⏳ à valider |
| 16 | Onglet « Idée de trade » (= ancien Suivi du trade V1) + bouton « Depuis une idée » dans Trading | Demande de Baptiste | ⏳ à valider |
| 17 | Backtest : sélecteur V1 / V2, fiche par backtest, captures chargées seulement sur demande (bande passante), « Réaction aux niveaux » retirée (→ Labo), liste complète retirée | Demande de Baptiste | ⏳ à valider |
| 18 | Prise de trade backtest V2 : Infos (+ tous les niveaux, date/heure, session) · Captures (+ graphique pour vérifier) · MM (V1) · PE (chaque niveau déclenché ou pas) · News (V1) · Rollover (V1) | Demande de Baptiste | ⏳ à valider sur le vrai MT5 |
| 19 | Labo : impact (touché, réaction, profondeur) et gain (déclenché, gagnants, R en PE / PE ON / TP) de chaque OB sur les backtests V2 ; Labo V1 complet recopié puis mis de côté | Demande de Baptiste | ⏳ à valider |
| 20 | Données de la V2 accessibles sur tous les PC (synchro par le Drive : Desk V2/donnees), backtests V1 ré-importés tout seuls | Demande de Baptiste | ⏳ à valider sur 2 PC |
| 21 | Desk V2 en ligne à la place de la V1 (Render), MT5 par l'agent local, dépôt GitHub privé séparé | Demande de Baptiste | ⏳ dépôt à créer + bascule Render |
| 22 | Backtest : bouton « Plan » à côté de V1 + V2 / V1 / V2 = backtests V1 + V2 conformes au plan (mêmes règles que la V1 : hors 12h30-13h30, hors mer/ven ≥ 17h, amplitude du jour < 0,7 %, un seul de deux corrélés le même jour), combinable avec Charts propres / Setup seul | Demande de Tim (02/12) | ⏳ à valider en ligne |
| 23 | Menu de gauche repliable (bouton chevron à côté de « Desk V2 » : icônes seules), retenu par appareil | Demande de Tim (02/12) | ⏳ à valider en ligne |
| 24 | Accueil : bandeau LIVE (MT5, news, alertes, journée, payouts), carte « Prochaine annonce forte », carte « Mes comptes » ; prix en haut retirés ; chiffres mis à jour toutes les 30 s (Trading reste en direct pour les ordres) | Demande de Tim (02/12) | ⏳ à valider en ligne |
| 25 | Onglet Comptes : chaque compte du profil (solde, mois, objectif ou prochain payout, perte du jour / max), stats du mois par compte ou tous ensemble, calendrier (gains, jours de payout), payouts reçus (retraits lus dans MT5) et à venir | Demande de Tim (02/12) | ⏳ à valider sur les vrais comptes |
| 26 | Profils privés : code par profil (4 chiffres depuis le 02/12 21 h), demandé une fois par appareil, partout (PC et en ligne) ; comptes d'un profil verrouillé cachés | Demande de Tim (02/12) | ⏳ chacun crée son code |
| 29 | Desk en ligne : plus de code d'accès commun à l'ouverture, seulement le code de chaque profil (profil sans code fermé en ligne ; 1re création = code d'accès une seule fois). Comptes MT5 ajoutables depuis le desk en ligne (gardés à part de la config du PC) | Demande de Tim (02/12) | ⏳ à valider en ligne |
| 27 | Paramètres : code du profil, réglages des comptes (financé / challenge, objectif, limites, rythme et part des payouts), coffre à mots de passe chiffré dans le navigateur avec SON mot de passe (8 caractères min., à part du code à 4 chiffres) | Demande de Tim (02/12) | ⏳ à valider en ligne |
| 28 | Paramètres : extension TradingView à télécharger (.zip fait à la volée depuis `extension/`, toujours la dernière version) + mode d'emploi d'installation | Demande de Tim (02/12) | ⏳ à valider en ligne |
| 30 | Dashboard : notification « Trade à journaler » retirée ; carte « Puis-je entrer ? » (règles du plan : 7h-20h, mer./ven. 17h, 12h30-13h30, 1 h après / 3 h avant une news forte) à la place de « Prochaine annonce forte » ; annonces des 24 prochaines heures avec décompte ; « Management à suivre » sous Trades en cours (gestion au TP, Danger news, nuit 22 h / 21 h mer., spread) ; calendrier en ligne via l'agent MT5 (Forex Factory bloque Render) | Demande de Tim (02/12) | ⏳ à valider en ligne |
| 31 | Onglet Trading : verdict du plan avant d'envoyer l'ordre, comme la V1 (« Tu peux la prendre » / « Pas maintenant ») : horaires, news majeure / news qui ferait fermer / 1 h après news rouge, nuit et clôtures forcées, amplitude ≥ 0,7 %, position corrélée, grosses ventes seulement + décalage du spread, frais ≤ 15 % du SL, créneaux d'entrée du jour (`idees.verdict_plan`, `/api/trading/plan`). Pas encore la note A→D | Demande de Tim (03/12) | ⏳ à valider en ligne |
| 32 | Onglet Trading : 2 façons d'entrer un ordre (« Copier depuis TradingView » avec grande case de collage, ou « Saisie manuelle »), retenu par appareil ; liste d'actifs de secours (28 paires + or, indices…) si MT5 ne donne pas la sienne ; zone « Nouvel ordre » en pleine largeur (saisie à gauche, résumé + verdict du plan + bouton à droite), Positions et Ordres en attente en dessous | Demande de Tim (03/12) | ⏳ à valider en ligne |
| 33 | Backtest : bouton « Réels » = vrais trades du journal de la V1 (83 pour Tim), importés en lecture seule avec les backtests (source `r1:<profil>`), mêmes stats et même fiche (captures, MM, émotion), jamais mélangés aux backtests ni au Plan | Demande de Tim (05/12) | ⏳ à valider en ligne |
| 34 | 1 trade = 1 idée : positions même paire, même sens, ouvertes en même temps (ordre complété en 2 fois, copie sur plusieurs comptes) comptées comme UN trade (Comptes par compte et « Tous les comptes », Journal, Dashboard). Une reprise après clôture reste un trade à part (`calculs.regrouper`) | Demande de Tim (05/12) | ⏳ à valider en ligne |
| 35 | Bas à gauche (Tim 05/12) : profil + « Réglages » gardés ; une pastille verte / rouge PAR compte (`/api/etat-comptes`) à la place de « MT5 connecté », serveur, lecture seule et version ; onglet Paramètres retiré du menu (accès par « Réglages ») ; choix du compte déplacé en haut du Journal (boutons) | Demande de Tim (05/12) | ⏳ à valider en ligne |
| 36 | Accueil (Tim 05/12) : bandeau LIVE retiré ; schéma animé « Flux de données » sous les notifications (MT5 de chaque compte, Forex Factory → agent du PC → desk → ta page / Google Drive ; vert = ça passe, rouge pointillé = ça coupe ; `/api/flux`) ; annonces sans filtre d'impact, 24 h en semaine, jusqu'à lundi soir le week-end, une ligne par jour. Réglages d'un compte : type « challenge » par défaut et gardés quand on renomme le compte | Demande de Tim (05/12) | ⏳ à valider en ligne |
| 37 | Annonces de la semaine suivante via TradingView (Forex Factory ne publie que la semaine en cours : son fichier « semaine prochaine » renvoie 404) ; TradingView aussi en secours si FF ne répond pas. Schéma de flux : nœud « Render (desk) » et nœud TradingView ; le calendrier est relu par le schéma (plus de « pas encore lu » après un redémarrage) | Demande de Tim (05/12) | ⏳ à valider en ligne |
| 38 | Accueil plus rempli (aperçu validé par Tim 05/12) : résumé de la semaine sous les notifications (P&L, trades, réussite, % par compte), derniers trades fermés quand rien n'est ouvert, « Puis-je entrer ? » avec compte à rebours jusqu'à la prochaine entrée possible et la prochaine annonce forte (`/api/accueil`) | Demande de Tim (05/12) | ⏳ à valider en ligne |
| 39 | Accueil : « Mes 7 derniers jours » à la place de « Trades en cours » (qui n'apparaît que si un trade est ouvert) : le journal psy de Tim, un texte par jour (recopié par Claude ou tapé dans le desk en cliquant sur le jour), avec les trades fermés du jour. Privé au profil, sauvegardé sur le Drive (`journalpsy:<profil>`, `/api/journal-psy`) | Demande de Tim (05/12) | ⏳ à valider en ligne |
| 40 | Onglet Idée de trade refait (mêmes fonctions) : barre fine en haut (bouton « Coller depuis TradingView » qui lit directement le presse-papier, sans délai de 4 s ni case Ctrl+V ; formulaire à la main sur une ligne) ; cartes avec Entrée / Stop / TP / Lots / Perte si SL en gros, « Plan » à côté (règles de vente + spread), horaires et news en lignes compactes (1 news par ligne, sans coussin / survie) ; couleurs cyan / violet / rose au lieu de vert / rouge | Demande de Tim (05/12) | ✅ validé par Tim (05/12) |
| 41 | Idée de trade : risques modifiables sur une idée en attente, jusqu'à 4 risques par idée (ex. 150 et 1500), lots et perte recalculés pour chacun (`PUT /api/idees/{id}/risques`, colonne `risques`) ; « Plan » vérifie toutes les cases que le desk sait vérifier (créneau horaires/news/rollover/mer.-ven. 17h, ventes, amplitude, corrélation, spread) + rappel de ce que Tim juge lui-même (tendance, BOS, OB) ; si MT5 ne répond pas, la raison est affichée (MT5 éteint, compte non lu, actif inconnu…) au lieu de « — » | Demande de Tim (05/12) | ✅ validé par Tim (05/12) |
| 3 | Ajouter les autres pages du menu une par une (Baptiste choisit l'ordre) | Le menu ne montre que le Dashboard pour l'instant | ✅ |
| 4 | Accueil « Bonjour <prénom> » : réglage `prenom` dans config.json (Baptiste par défaut), pas encore testé pour Tim | Desk partagé à deux | 💡 |

## Idées pour plus tard (après la phase 1)
| Besoin | Phase |
|---|---|
| Alertes (niveaux, plus hauts / plus bas, liquidité, news, limites FTMO) sur Telegram, pour remplacer TradingView | après la lecture seule |
| Hébergement en ligne (Render) | 2 |
| MT5 24h/24 sur un VPS Windows | 3 |
| Ordres sur comptes réels / FTMO (code PIN, risque max, limites FTMO, arrêt d'urgence) — accord de Tim ET Baptiste | 4 |
