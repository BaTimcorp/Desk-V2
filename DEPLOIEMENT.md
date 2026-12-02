# Mettre le desk V2 en ligne (Render) à la place de la V1

Décision de Baptiste (02/12/2026) : la V2 prend l'adresse https://desk-trading.onrender.com, MT5 reste sur le PC
(l'agent de la V1, déjà installé, sert tel quel). Code dans le dépôt GitHub PRIVÉ `BaTimcorp/desk-v2`.

## Ce que fait le desk en ligne (`DESK_EN_LIGNE=1`)
- **MT5** : par l'agent du PC (`app/distant.py`, même protocole et mêmes jetons que la V1). Agent éteint = desk
  utilisable, sans données MT5 en direct.
- **Aucun ordre** depuis le desk en ligne (lecture seule, `ordres.py`). Les ordres démo : desk du PC (lancer.bat).
- **Données** : Render efface son disque à chaque redémarrage → tout est gardé sur le Google Drive
  (`app/en_ligne.py`, `app/drive.py`), avec les identifiants Google de la V1 :
  - « Mon Drive/Desk V2 en ligne/ » (créé par le desk) : `serveur.json.gz` (données V2), `config.json` (reçue du
    PC), `code_acces.txt` (code d'accès), `captures/` (images) ;
  - « Mon Drive/Desk Trading/ » (V1) : lu seulement (bases V1, bases de marché, captures V1), jamais écrit.
- **Code d'accès** toujours demandé. Il est créé par le serveur dans `Mon Drive/Desk V2 en ligne/code_acces.txt` :
  Google Drive le recopie sur les PC.
- **PC ↔ desk en ligne** : chaque desk du PC échange ses données avec le serveur toutes les minutes
  (`synchro.echanger_serveur`, routes `/api/synchro/echange` et `/api/synchro/image/<nom>`, protégées par le code).
  Adresse : `serveur_en_ligne` dans config.json (par défaut https://desk-trading.onrender.com, "" = désactivé).

## Bascule (à faire une fois, par Baptiste, avec l'accord de Tim)
Dans Render → service **desk-trading** → **Settings** :
1. **Repository** : `BaTimcorp/desk-v2`, branche `main`.
2. **Root Directory** : vide (la V1 utilisait `trading_os`).
3. **Build Command** : `pip install -r requirements.txt`
4. **Start Command** : `python -m uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1 --proxy-headers --forwarded-allow-ips "*"`
5. **Health Check Path** : `/healthz`
6. **Environment** : ajouter `DESK_EN_LIGNE` = `1`. Ne rien supprimer (identifiants Google et jetons des agents servent encore).
7. **Manual Deploy → Deploy latest commit**.

Retour à la V1 si besoin : remettre le dépôt `BaTimcorp/Desk`, Root Directory `trading_os`, la Start Command de la V1
(`python -m uvicorn app.main:app --host 0.0.0.0 --port $PORT --workers 1 --proxy-headers --forwarded-allow-ips "*"`), redéployer.
