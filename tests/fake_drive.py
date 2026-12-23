"""Faux Google Drive : un VRAI gvfsd-google (GVfs) devant un serveur en mémoire. Aucun compte, rien ne sort de la
machine.

Dans un espace de montage à part, www.googleapis.com est cette machine (/etc/hosts), et les comptes en ligne de GNOME
sont un faux service D-Bus (ce fichier, lancé comme programme). Demande d'être root (bac à sable) et un bus à soi
(dbus-run-session). `prepare()` avant d'importer gi et de lancer gvfsd, puis `Drive.mount()`.
"""

import datetime
import hashlib
import http.server
import json
import os
import random
import re
import shutil
import ssl
import string
import subprocess
import sys
import threading
import time
import urllib.parse

ME = "essai@example.org"
HOST = "www.googleapis.com"
API = f"https://{HOST}/drive/v2/files/"
FOLDER = "application/vnd.google-apps.folder"
GVFSD = "/usr/libexec/gvfsd"


def missing() -> str:
    """Ce qui empêche de lancer le faux Drive ici, ou « »."""
    if os.getuid() != 0:
        return "faux Google Drive : demande d'être root (www.googleapis.com détourné vers cette machine)"
    for path in (GVFSD, GVFSD + "-google", GVFSD + "-onedrive", GVFSD + "-fuse"):
        if not os.path.exists(path):
            return f"faux Google Drive : {path} absent (gvfs-backends, gvfs-fuse)"
    for name in ("dbus-run-session", "openssl", "gio"):
        if not shutil.which(name):
            return f"faux Google Drive : {name} absent"
    if not hasattr(os, "unshare"):
        return "faux Google Drive : demande Python 3.12"
    return ""


class Drive(http.server.ThreadingHTTPServer):
    """Les fichiers (identifiant → dictionnaire), et l'API de Google Drive (v2) telle que libgdata s'en sert."""

    daemon_threads = True
    request_queue_size = 64
    host, scheme, provider, library, me = HOST, "google-drive", "google", "LIBGDATA", ME
    handler = home_ident = None

    def __init__(self):
        super().__init__(("127.0.0.1", 0), self.handler or Handler)
        self.lock = threading.RLock()
        self.files: dict = {}
        self.sessions: dict = {}
        self.requests: list = []        # « GET /drive/v2/… » reçues
        self.speed = 0                  # envois : octets par seconde (0 : sans limite)
        self.frozen = False             # ne répond plus
        self.refuse = False             # envois refusés (espace plein)
        self.root = self.add("Mon Drive", None, ident="0AEssaiRacineDuDrivePVA")
        self.home = f"{self.scheme}://{self.me}/{self.home_ident or self.root}"
        self.accounts = None

    def mount(self):
        """Le compte apparaît dans la session, et son Drive est monté."""
        self.accounts = subprocess.Popen(
            [sys.executable, os.path.abspath(__file__), self.provider, self.scheme, self.me], stdout=subprocess.PIPE)
        self.accounts.stdout.readline()             # « prêt »
        for _ in range(100):
            if os.path.ismount(os.path.join(os.environ["XDG_RUNTIME_DIR"], "gvfs")):
                break
            time.sleep(0.1)
        subprocess.run(["gio", "mount", f"{self.scheme}://{self.me}/"], check=True, stdin=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=30)

    def close(self):
        if self.accounts is not None:
            subprocess.run(["gio", "mount", "-u", f"{self.scheme}://{self.me}/"], stderr=subprocess.DEVNULL, timeout=30)
            self.accounts.terminate()
            self.accounts.communicate()
            self.accounts = None

    # -- côté Google : ce qui s'y trouve, et ce qu'un téléphone ou le site y feraient
    def add(self, title: str, parent=None, data=None, kind: str = "text/plain", ident: str = "") -> str:
        """Ajoute un fichier, ou un dossier (data None) ; parent : Mon Drive si vide. Renvoie son identifiant."""
        ident = ident or "1" + "".join(random.choice(string.ascii_letters + string.digits + "_-") for _ in range(32))
        now = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z"
        with self.lock:
            self.files[ident] = {
                "id": ident, "title": title, "mimeType": FOLDER if data is None else kind, "data": data, "version": 1,
                "parents": [] if ident.startswith("0A") else [parent or self.root], "created": now, "modified": now,
                "properties": []}
        return ident

    def edit(self, ident: str, data: bytes):
        with self.lock:
            f = self.files[ident]
            f["data"], f["version"] = data, f["version"] + 1

    def find(self, title: str, parent: str) -> str:
        return next(i for i, f in self.files.items() if f["title"] == title and parent in f["parents"])

    def drop(self, ident: str):
        self.files.pop(ident, None)
        for i in [i for i, f in self.files.items() if ident in f["parents"]]:
            self.drop(i)

    def tree(self, top: str) -> dict:
        """{chemin, en titres : contenu, None pour un dossier} ; le 2e du même titre reçoit une apostrophe."""
        out = {}

        def walk(ident, before):
            for i, f in list(self.files.items()):
                if ident in f["parents"]:
                    name = before + f["title"]
                    while name in out:
                        name += "'"
                    out[name] = f["data"]
                    if f["data"] is None:
                        walk(i, name + "/")
        with self.lock:
            walk(top, "")
        return out

    def uri(self, *idents: str) -> str:
        """Adresse GVfs d'un élément, d'après les identifiants qui y mènent depuis Mon Drive."""
        return "/".join((self.home,) + idents)

    # -- côté API
    def view(self, f: dict) -> dict:
        me, data = API + f["id"], f["data"] or b""
        out = {"kind": "drive#file", "id": f["id"], "etag": f'"{f["id"]}/{f["version"]}"', "selfLink": me,
               "alternateLink": f"https://drive.google.com/file/d/{f['id']}/view", "title": f["title"],
               "mimeType": f["mimeType"], "createdDate": f["created"], "modifiedDate": f["modified"],
               "labels": dict.fromkeys(("starred", "hidden", "trashed", "restricted"), False),
               "parents": [{"kind": "drive#parentReference", "id": p, "selfLink": f"{me}/parents/{p}",
                            "parentLink": API + p, "isRoot": p == self.root} for p in f["parents"]],
               "properties": [dict(p, kind="drive#property") for p in f["properties"]],
               "owners": [{"kind": "drive#user", "displayName": "Essai", "isAuthenticatedUser": True,
                           "emailAddress": ME}],
               "quotaBytesUsed": str(len(data)), "editable": True, "copyable": True, "shared": False,
               "capabilities": {"canCopy": True, "canEdit": True}}
        if not f["mimeType"].startswith("application/vnd.google-apps"):    # dossier, document Google : rien à prendre
            out.update(downloadUrl=me + "?alt=media", fileSize=str(len(data)),
                       md5Checksum=hashlib.md5(data).hexdigest())
        return out


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def reply(self, code: int, data=b"", kind: str = "application/json", **headers):
        data = data if isinstance(data, bytes) else json.dumps(data).encode()
        self.send_response(code)
        for name, value in {"Content-Type": kind, "Content-Length": len(data), **headers}.items():
            self.send_header(name.replace("_", "-"), str(value))
        self.end_headers()
        self.wfile.write(data)

    def refuse(self, code: int, reason: str):
        self.reply(code, {"error": {"errors": [{"domain": "global", "reason": reason, "message": reason}],
                                    "code": code, "message": reason}})

    def body(self) -> bytes:
        """Corps de la requête, au rythme voulu (`Drive.speed`)."""
        parts = []

        def take(n):
            while n > 0:
                while self.server.frozen:
                    time.sleep(0.05)
                part = self.rfile.read(min(n, 65536))
                if not part:
                    raise ConnectionError("envoi coupé")        # incomplet : Google n'en garde rien
                parts.append(part)
                n -= len(part)
                if self.server.speed:
                    time.sleep(len(part) / self.server.speed)
        if self.headers.get("Transfer-Encoding", "").lower() == "chunked":
            while n := int(self.rfile.readline().split(b";")[0].strip() or b"0", 16):
                take(n)
                self.rfile.readline()
            self.rfile.readline()
        else:
            take(int(self.headers.get("Content-Length") or 0))
        return b"".join(parts)

    def handle_request(self):
        url = urllib.parse.urlsplit(self.path)
        query = dict(urllib.parse.parse_qsl(url.query))
        drive = self.server
        drive.requests.append(f"{self.command} {self.path}")
        body = self.body()
        if drive.refuse and self.sends(url.path):
            self.refuse(403, "storageQuotaExceeded")
            return
        with drive.lock:
            self.route(drive, url.path, query, body)

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = handle_request

    def sends(self, path: str) -> bool:
        """Est-ce l'envoi d'un contenu ?"""
        return path.startswith("/upload")

    def route(self, drive: Drive, path: str, query: dict, body: bytes):
        if path == "/drive/v2/about":
            self.reply(200, {"kind": "drive#about", "quotaBytesTotal": str(15 << 30), "quotaBytesUsed": "0"})
        elif path == "/drive/v2/drives":
            self.reply(200, {"kind": "drive#driveList", "items": []})
        elif path.startswith("/upload/drive/v2/files"):
            self.upload(drive, path, query, body)
        elif path == "/drive/v2/files" and self.command == "GET":
            self.listing(drive, query)
        elif path == "/drive/v2/files":
            meta = json.loads(body)
            kind = meta.get("mimeType") or "application/octet-stream"          # jamais vide, comme chez Google
            self.store(drive, None, meta, kind, None if kind == FOLDER else b"")
        else:
            m = re.fullmatch(r"/drive/v2/files/([^/]+)(/copy|/parents/([^/]+))?", path)
            f = drive.files.get(drive.root if m[1] == "root" else m[1]) if m else None
            if f is None:
                self.refuse(404, "notFound")
            elif m[2] == "/copy":
                self.store(drive, None, json.loads(body), f["mimeType"], f["data"])
            elif m[2]:
                f["parents"].remove(m[3])
                self.reply(204)
            elif self.command == "DELETE":
                drive.drop(f["id"])
                self.reply(204)
            elif self.command == "GET" and query.get("alt") == "media":
                self.download(f["data"])
            else:
                meta = json.loads(body or b"{}")
                f["title"] = meta.get("title", f["title"])
                f["parents"] = [p["id"] for p in meta.get("parents", [])] or f["parents"]
                self.reply(200, drive.view(f))

    def listing(self, drive: Drive, query: dict):
        m = re.search(r"'([^']+)' in parents", query.get("q", ""))
        parent = drive.root if m and m[1] == "root" else m and m[1]
        found = [drive.view(f) for f in drive.files.values() if parent in f["parents"]]
        start, size = int(query.get("pageToken") or 0), int(query.get("maxResults") or 100)
        out = {"kind": "drive#fileList", "etag": '"x"', "items": found[start:start + size]}
        if start + size < len(found):
            out["nextPageToken"] = str(start + size)
            out["nextLink"] = API.rstrip("/") + "?" + urllib.parse.urlencode(dict(query, pageToken=start + size))
        self.reply(200, out)

    def download(self, data: bytes):
        m = re.fullmatch(r"bytes=(\d+)-(\d*)", self.headers.get("Range", ""))
        if not m:
            self.reply(200, data, "application/octet-stream")
        elif int(m[1]) >= len(data):
            self.reply(416)
        else:
            part = data[int(m[1]):int(m[2] or len(data)) + 1]
            self.reply(206, part, "application/octet-stream",
                       Content_Range=f"bytes {m[1]}-{int(m[1]) + len(part) - 1}/{len(data)}")

    def upload(self, drive: Drive, path: str, query: dict, body: bytes):
        """Envoi d'un fichier : métadonnées et contenu ensemble (multipart), ou en deux fois (« resumable »)."""
        kind, old = self.headers.get("Content-Type", ""), path.removeprefix("/upload/drive/v2/files").strip("/")
        if "upload_id" in query:
            old, meta, kind = drive.sessions.pop(query["upload_id"])
            self.store(drive, old, meta, kind, body)
        elif self.headers.get("X-Upload-Content-Length") is not None:
            sid = str(len(drive.requests))
            drive.sessions[sid] = old, json.loads(body or b"{}"), self.headers.get("X-Upload-Content-Type", "")
            self.reply(200, Location=f"https://{HOST}{path}?uploadType=resumable&upload_id={sid}")
        else:
            mark = b"--" + re.search(r'boundary="?([^";]+)', kind)[1].encode()
            _before, first, second = body.split(mark, 2)
            head, data = second.split(b"\n\n", 1)
            self.store(drive, old, json.loads(first.split(b"\n\n", 1)[1]),
                       re.search(rb"Content-Type: *([^\r\n;]+)", head)[1].decode(), data[:data.rindex(mark) - 1])

    def store(self, drive: Drive, ident: str, meta: dict, kind: str, data):
        if ident:
            drive.edit(ident, data)
        else:
            parents = [p["id"] for p in meta.get("parents", [])] or [drive.root]
            ident = drive.add(meta.get("title", "Sans titre"), None, data, kind)
            drive.files[ident].update(parents=parents, properties=meta.get("properties", []))
        self.reply(200, drive.view(drive.files[ident]))


def prepare(base: str, kind=Drive) -> Drive:
    """Détourne ce service vers un serveur à nous, pour ce processus et ceux qu'il lancera. base : dossier jetable."""
    os.unshare(os.CLONE_NEWNS)                  # /etc/hosts : le vrai n'est pas touché
    subprocess.run(["mount", "--make-rprivate", "/"], check=True)
    os.environ["XDG_RUNTIME_DIR"] = run = os.path.join(base, "run")
    os.mkdir(run, 0o700)
    for var in ("http_proxy", "https_proxy", "all_proxy"):
        os.environ.pop(var, None)
        os.environ.pop(var.upper(), None)
    hosts, cert, key = (os.path.join(run, n) for n in ("hosts", "cert.pem", "key.pem"))
    with open(hosts, "w") as f:
        f.write(f"127.0.0.1 localhost {kind.host}\n")
    subprocess.run(["mount", "--bind", hosts, "/etc/hosts"], check=True)
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert,
                    "-days", "2", "-subj", "/CN=" + kind.host], check=True, stderr=subprocess.DEVNULL)
    drive = kind()
    tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    tls.load_cert_chain(cert, key)
    drive.socket = tls.wrap_socket(drive.socket, server_side=True)
    drive.handle_error = lambda *_args: None        # connexion coupée : c'est ce que fait une annulation
    threading.Thread(target=drive.serve_forever, daemon=True).start()
    os.environ.update({kind.library + "_HTTPS_PORT": str(drive.server_address[1]),
                       kind.library + "_LAX_SSL_CERTIFICATES": "1"})
    return drive


def accounts_service(provider: str, scheme: str, me: str):
    """Faux org.gnome.OnlineAccounts : un compte, un jeton bidon."""
    from gi.repository import Gio, GLib
    goa, path = "org.gnome.OnlineAccounts.", "/org/gnome/OnlineAccounts/Accounts/account_1"
    off = ("Mail", "Calendar", "Contacts", "Chat", "Documents", "Maps", "Music", "Printers", "Photos", "Files",
           "Ticketing", "Todo", "ReadLater")
    account = {"ProviderType": provider, "ProviderName": provider, "ProviderIcon": "", "Id": "account_1",
               "Identity": me, "PresentationIdentity": ME,
               **{name: False for name in ("IsLocked", "IsTemporary", "AttentionNeeded", *(n + "Disabled" for n in off))}}
    ifaces = {goa + "Account": account, goa + "Files": {"AcceptSslErrors": False, "Uri": f"{scheme}://{me}/"},
              goa + "OAuth2Based": {"ClientId": "x", "ClientSecret": "x"}}
    methods = {"Account": '<method name="EnsureCredentials"><arg type="i" direction="out"/></method>',
               "OAuth2Based": '<method name="GetAccessToken"><arg type="s" direction="out"/>'
                              '<arg type="i" direction="out"/></method>'}

    def variant(value):
        return GLib.Variant("b" if isinstance(value, bool) else "s", value)
    xml = "".join(f'<interface name="{name}">{methods.get(name.removeprefix(goa), "")}' + "".join(
        f'<property name="{k}" type="{variant(v).get_type_string()}" access="read"/>' for k, v in props.items())
        + "</interface>" for name, props in ifaces.items())
    xml += '<interface name="org.freedesktop.DBus.ObjectManager"><method name="GetManagedObjects">' \
           '<arg type="a{oa{sa{sv}}}" direction="out"/></method></interface>' \
           f'<interface name="{goa}Manager"/>'
    replies = {
        "GetManagedObjects": lambda: GLib.Variant("(a{oa{sa{sv}}})", (
            {path: {name: {k: variant(v) for k, v in props.items()} for name, props in ifaces.items()}},)),
        "EnsureCredentials": lambda: GLib.Variant("(i)", (3600,)),
        "GetAccessToken": lambda: GLib.Variant("(si)", ("jeton-bidon", 3600))}

    def call(_conn, _sender, _path, _iface, method, _args, invocation):
        invocation.return_value(replies[method]())

    def on_bus(conn, _name):
        info = {i.name: i for i in Gio.DBusNodeInfo.new_for_xml(f"<node>{xml}</node>").interfaces}
        conn.register_object("/org/gnome/OnlineAccounts", info["org.freedesktop.DBus.ObjectManager"], call, None, None)
        conn.register_object("/org/gnome/OnlineAccounts/Manager", info[goa + "Manager"], call, None, None)
        for name, props in ifaces.items():
            conn.register_object(path, info[name], call, lambda *a, props=props: variant(props[a[4]]), None)
    # REPLACE : le vrai service, réveillé par GVfs, a pu prendre le nom avant nous
    Gio.bus_own_name(Gio.BusType.SESSION, goa.rstrip("."), Gio.BusNameOwnerFlags.REPLACE, on_bus,
                     lambda *_: print("prêt", flush=True), None)
    GLib.MainLoop().run()


if __name__ == "__main__":
    accounts_service(*sys.argv[1:])
