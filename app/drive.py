"""Client Google Drive minimal du desk V2 EN LIGNE — repris de la V1 (trading_os/app/gdrive.py).

Mêmes identifiants que la V1 (variables Render GOOGLE_CLIENT_ID, GOOGLE_CLIENT_SECRET, DESK_DRIVE_REFRESH_TOKEN,
DESK_DRIVE_OWNER) : la V2 en ligne voit donc les fichiers de la V1 (dossier « Desk Trading », LECTURE SEULE)
et range les siens dans un dossier à elle, « Desk V2 en ligne ».

Le desk agit au nom d'UN compte Google « propriétaire » (celui qui a branché le Drive dans
l'écran d'installation). Portée demandée : `drive.file` = le desk ne voit QUE les fichiers qu'il a
lui-même créés (son dossier « Desk Trading »), jamais le reste du Drive.

Le jeton de rafraîchissement est gardé sur le disque du serveur (DATA_DIR/_google/, droits 600),
jamais dans Git ni dans le Drive."""
import json
import os
import threading
import time

import httpx

from . import stockage


def _nospace(key):
    """Identifiants collés à la main dans Render : on retire espaces et retours à la ligne invisibles (comme la V1)."""
    return "".join((os.environ.get(key) or "").split())


class _Config:
    GOOGLE_CLIENT_ID = _nospace("GOOGLE_CLIENT_ID")
    GOOGLE_CLIENT_SECRET = _nospace("GOOGLE_CLIENT_SECRET")
    DRIVE_REFRESH_TOKEN = _nospace("DESK_DRIVE_REFRESH_TOKEN")
    DRIVE_OWNER = os.environ.get("DESK_DRIVE_OWNER", "").strip().lower()
    DATA_DIR = str(stockage.DOSSIER)


config = _Config()

API = "https://www.googleapis.com/drive/v3"
UPLOAD = "https://www.googleapis.com/upload/drive/v3"
TOKEN_URL = "https://oauth2.googleapis.com/token"
FOLDER_MIME = "application/vnd.google-apps.folder"
CHUNK = 32 * 1024 * 1024          # upload par morceaux de 32 Mo (multiple de 256 Ko exigé)
META_FIELDS = "id,name,md5Checksum,modifiedTime,size,parents"

_lock = threading.Lock()
_access = {"token": None, "exp": 0.0}


class DriveError(RuntimeError):
    pass


def _dir():
    d = os.path.join(config.DATA_DIR, "_google")
    os.makedirs(d, exist_ok=True)
    return d


def _token_file():
    return os.path.join(_dir(), "drive_token.json")


def _read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write_json(path, data, private=False):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    if private:
        os.chmod(tmp, 0o600)
    os.replace(tmp, path)


# --------------------------------------------------------------------------- jeton

def _saved():
    """Jeton du disque, sinon celui de l'environnement (hébergeur à disque éphémère)."""
    d = _read_json(_token_file(), {})
    if not d.get("refresh_token") and config.DRIVE_REFRESH_TOKEN:
        d = {"refresh_token": config.DRIVE_REFRESH_TOKEN, "email": config.DRIVE_OWNER}
    return d


def connected():
    return bool(_saved().get("refresh_token"))


def owner_email():
    return _saved().get("email", "")


def save_token(refresh_token, email):
    _write_json(_token_file(), {"refresh_token": refresh_token, "email": email,
                                "connected_at": time.strftime("%Y-%m-%d %H:%M:%S")}, private=True)
    _access.update(token=None, exp=0.0)


def _access_token():
    with _lock:
        if _access["token"] and time.time() < _access["exp"] - 60:
            return _access["token"]
        rt = _saved().get("refresh_token")
        if not rt:
            raise DriveError("Google Drive n'est pas branché.")
        r = httpx.post(TOKEN_URL, data={
            "client_id": config.GOOGLE_CLIENT_ID, "client_secret": config.GOOGLE_CLIENT_SECRET,
            "refresh_token": rt, "grant_type": "refresh_token"}, timeout=30)
        if r.status_code != 200:
            raise DriveError(f"Jeton Google refusé ({r.status_code}) : rebranche le Drive. {r.text[:200]}")
        d = r.json()
        _access.update(token=d["access_token"], exp=time.time() + int(d.get("expires_in", 3600)))
        return _access["token"]


def _req(method, url, *, retries=5, **kw):
    """Requête authentifiée, avec reprise sur 401 (jeton expiré) et 429/5xx (quota, panne)."""
    delay = 2.0
    extra = dict(kw.pop("headers", {}) or {})
    timeout = kw.pop("timeout", 120)
    for attempt in range(retries):
        headers = dict(extra, Authorization=f"Bearer {_access_token()}")
        try:
            r = httpx.request(method, url, headers=headers, timeout=timeout, **kw)
        except httpx.HTTPError as e:
            if attempt == retries - 1:
                raise DriveError(f"Drive injoignable : {e}")
            time.sleep(delay); delay *= 2
            continue
        if r.status_code == 401 and attempt == 0:
            _access.update(token=None, exp=0.0)
            continue
        if r.status_code in (429, 500, 502, 503, 504) and attempt < retries - 1:
            time.sleep(delay); delay *= 2
            continue
        if r.status_code >= 400:
            raise DriveError(f"Drive {method} {r.status_code} : {r.text[:300]}")
        return r
    raise DriveError("Drive : trop de tentatives")


# --------------------------------------------------------------------------- fichiers

def _q_escape(s):
    return s.replace("\\", "\\\\").replace("'", "\\'")


def find(name, parent_id=None, folder=False):
    q = [f"name = '{_q_escape(name)}'", "trashed = false"]
    if parent_id:
        q.append(f"'{parent_id}' in parents")
    q.append(f"mimeType {'=' if folder else '!='} '{FOLDER_MIME}'")
    r = _req("GET", f"{API}/files", params={"q": " and ".join(q), "fields": f"files({META_FIELDS})",
                                            "pageSize": 10, "orderBy": "modifiedTime desc"})
    files = r.json().get("files", [])
    return files[0] if files else None


def list_children(parent_id):
    out, token = [], None
    while True:
        params = {"q": f"'{parent_id}' in parents and trashed = false",
                  "fields": f"nextPageToken,files({META_FIELDS})", "pageSize": 200}
        if token:
            params["pageToken"] = token
        d = _req("GET", f"{API}/files", params=params).json()
        out += d.get("files", [])
        token = d.get("nextPageToken")
        if not token:
            return out


def meta(file_id):
    try:
        return _req("GET", f"{API}/files/{file_id}", params={"fields": META_FIELDS + ",trashed"}).json()
    except DriveError as e:
        if " 404 " in str(e):
            return None
        raise


def ensure_folder(name, parent_id=None):
    f = find(name, parent_id, folder=True)
    if f:
        return f["id"]
    body = {"name": name, "mimeType": FOLDER_MIME}
    if parent_id:
        body["parents"] = [parent_id]
    return _req("POST", f"{API}/files", json=body, params={"fields": "id"}).json()["id"]


def upload(local_path, name, parent_id, file_id=None):
    """Envoie un fichier (création ou remplacement du contenu) en upload « resumable », par
    morceaux : marche pour 100 Mo comme pour 5 Go. Renvoie les métadonnées Drive."""
    size = os.path.getsize(local_path)
    if file_id:
        r = _req("PATCH", f"{UPLOAD}/files/{file_id}", params={"uploadType": "resumable", "fields": META_FIELDS},
                 json={}, headers={"X-Upload-Content-Length": str(size)})
    else:
        r = _req("POST", f"{UPLOAD}/files", params={"uploadType": "resumable", "fields": META_FIELDS},
                 json={"name": name, "parents": [parent_id]}, headers={"X-Upload-Content-Length": str(size)})
    session = r.headers["Location"]
    with open(local_path, "rb") as f:
        pos = 0
        while True:
            chunk = f.read(CHUNK)
            end = pos + len(chunk) - 1
            rng = f"bytes {pos}-{end}/{size}" if chunk else f"bytes */{size}"
            for attempt in range(6):
                try:
                    resp = httpx.put(session, content=chunk, headers={"Content-Range": rng}, timeout=600)
                except httpx.HTTPError:
                    resp = None
                if resp is not None and resp.status_code in (200, 201, 308):
                    break
                time.sleep(2 ** attempt)
            else:
                raise DriveError(f"Upload de {name} interrompu ({resp.status_code if resp else 'réseau'})")
            if resp.status_code in (200, 201):
                return resp.json()
            pos = end + 1


def download(file_id, dest_path):
    """Télécharge dans un fichier temporaire puis remplace atomiquement la destination."""
    tmp = dest_path + ".download"
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    headers = {"Authorization": f"Bearer {_access_token()}"}
    with httpx.stream("GET", f"{API}/files/{file_id}", params={"alt": "media"}, headers=headers,
                      timeout=httpx.Timeout(60, read=600), follow_redirects=True) as r:
        if r.status_code >= 400:
            raise DriveError(f"Téléchargement {file_id} : {r.status_code}")
        with open(tmp, "wb") as f:
            for part in r.iter_bytes(1024 * 1024):
                f.write(part)
    os.replace(tmp, dest_path)


def list_revisions(file_id):
    """Versions précédentes d'un fichier Drive (Drive en garde ~30 jours / 100 versions), plus récente en dernier."""
    out, token = [], None
    while True:
        params = {"fields": "nextPageToken,revisions(id,modifiedTime,size)", "pageSize": 200}
        if token:
            params["pageToken"] = token
        r = _req("GET", f"{API}/files/{file_id}/revisions", params=params).json()
        out += r.get("revisions", [])
        token = r.get("nextPageToken")
        if not token:
            return out


def download_revision(file_id, rev_id, dest_path):
    tmp = dest_path + ".download"
    os.makedirs(os.path.dirname(dest_path), exist_ok=True)
    headers = {"Authorization": f"Bearer {_access_token()}"}
    with httpx.stream("GET", f"{API}/files/{file_id}/revisions/{rev_id}", params={"alt": "media"},
                      headers=headers, timeout=httpx.Timeout(60, read=600), follow_redirects=True) as r:
        if r.status_code >= 400:
            raise DriveError(f"Téléchargement version {rev_id} : {r.status_code}")
        with open(tmp, "wb") as f:
            for part in r.iter_bytes(1024 * 1024):
                f.write(part)
    os.replace(tmp, dest_path)


def copy(file_id, name, parent_id):
    return _req("POST", f"{API}/files/{file_id}/copy", json={"name": name, "parents": [parent_id]},
                params={"fields": META_FIELDS}).json()


def delete(file_id):
    _req("DELETE", f"{API}/files/{file_id}")


def permissions(file_id):
    """Qui a accès au dossier : [{'type': 'user', 'emailAddress': ..., 'role': ...}, ...]"""
    r = _req("GET", f"{API}/files/{file_id}/permissions",
             params={"fields": "permissions(type,emailAddress,role,domain)", "pageSize": 100})
    return r.json().get("permissions", [])
