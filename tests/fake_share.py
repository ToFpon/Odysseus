"""Partage réseau d'essai : un VRAI GVfs (gvfsd-dav, gvfsd-ftp ou gvfsd-sftp, vu par son chemin FUSE) devant un serveur
WebDAV ou FTP d'ici, qui sait refuser un envoi (espace plein, taille limitée) et le faire attendre, ou devant le
sftp-server d'OpenSSH, dont on refuse les renommages. Rien ne sort de la machine.

Demande un bus à soi (dbus-run-session). `prepare()` avant d'importer gi, puis `Share.mount()`.
"""

import email.utils
import http.server
import os
import shutil
import socket
import socketserver
import subprocess
import sys
import threading
import time
import urllib.parse
from xml.sax.saxutils import escape

GVFSD = "/usr/libexec/gvfsd"
SFTP_SERVER = "/usr/lib/openssh/sftp-server"


def missing() -> str:
    """Ce qui empêche de monter un partage ici, ou « »."""
    for path in (GVFSD, *(f"{GVFSD}-{kind}" for kind in ("dav", "ftp", "fuse"))):
        if not os.path.exists(path):
            return f"partage d'essai : {path} absent (gvfs-backends, gvfs-fuse)"
    for name in ("dbus-run-session", "gio"):
        if not shutil.which(name):
            return f"partage d'essai : {name} absent"
    if not os.access("/dev/fuse", os.R_OK | os.W_OK):
        return "partage d'essai : /dev/fuse inaccessible"
    return ""


def prepare(base: str) -> subprocess.Popen:
    """Lance GVfs, avec un dossier de session jetable (base)."""
    os.environ["XDG_RUNTIME_DIR"] = run = os.path.join(base, "run")
    os.mkdir(run, 0o700)
    for var in ("http_proxy", "https_proxy", "all_proxy"):
        os.environ.pop(var, None)
        os.environ.pop(var.upper(), None)
    # gvfsd-sftp lance « ssh » : c'est `relay` qui répond, aucun serveur SSH à installer ni à joindre
    os.mkdir(os.path.join(base, "bin"))
    with open(os.path.join(base, "bin", "ssh"), "x") as f:
        f.write('#!/bin/sh\n[ "$1" = -V ] && echo OpenSSH >&2 && exit\n'
                f'exec "{sys.executable}" "{__file__}" "{run}/refus"\n')
    os.chmod(f.name, 0o755)
    os.environ["PATH"] = os.path.join(base, "bin") + ":" + os.environ["PATH"]
    return subprocess.Popen([GVFSD], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


class Share(socketserver.ThreadingMixIn, socketserver.TCPServer):
    """Un dossier (root) servi par WebDAV ou FTP, monté par GVfs en `path`."""

    daemon_threads = allow_reuse_address = True
    request_queue_size = 64

    def __init__(self, kind: str, root: str):
        super().__init__(("127.0.0.1", 0), {"dav": Dav, "ftp": Ftp}[kind])
        self.root = root
        self.uri = f"{kind}://127.0.0.1:{self.server_address[1]}/"
        self.sane()
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def sane(self):
        self.room = None        # au-delà de ces octets, un fichier est refusé (0 : espace plein)
        self.slow = 0.0         # secondes avant d'accepter un envoi

    def mount(self):
        from gi.repository import Gio
        subprocess.run(["gio", "mount", "--anonymous", self.uri], check=True, stdin=subprocess.DEVNULL)
        self.path = Gio.File.new_for_uri(self.uri).get_path()

    def place(self, path: str) -> str:
        return os.path.join(self.root, urllib.parse.unquote(path, errors="surrogateescape").strip("/"))

    def handle_error(self, *_args):
        pass                    # connexion coupée : c'est ce que fait une annulation


class Sftp:
    """Le même dossier servi par SFTP."""

    def __init__(self, root: str):
        self.root, self.uri = root, "sftp://127.0.0.1" + root
        self.refused = os.path.join(os.environ["XDG_RUNTIME_DIR"], "refus")

    mount = Share.mount

    def refuse(self, *ranks: int):
        """Refuse les renommages de ces rangs (1 : le prochain)."""
        with open(self.refused, "w") as f:
            f.write(" ".join(map(str, ranks)))

    def sane(self):
        if os.path.exists(self.refused):
            os.remove(self.refused)

    shutdown = sane


def relay(refused: str):
    """Entre gvfsd-sftp et le vrai serveur : à la place d'un renommage à refuser, celui-ci reçoit une demande qu'il
    refuse à tout le monde, root compris (« Permission non accordée »)."""
    server, count, last = subprocess.Popen([SFTP_SERVER], stdin=subprocess.PIPE), 0, 0
    while head := sys.stdin.buffer.read(4):
        body = sys.stdin.buffer.read(int.from_bytes(head, "big"))
        if body[0] == 18:                       # SSH_FXP_RENAME, n° de la demande, ancien nom, nouveau nom
            asked = os.stat(refused).st_mtime_ns if os.path.exists(refused) else 0
            count, last = count + 1 if asked == last else 1, asked
            if asked and str(count) in open(refused).read().split():
                body = b"\x0d" + body[1:5] + b"\0\0\0\x0d/proc/version"       # SSH_FXP_REMOVE
        server.stdin.write(len(body).to_bytes(4, "big") + body)
        server.stdin.flush()
    server.stdin.close()
    server.wait()


class Dav(http.server.BaseHTTPRequestHandler):
    """Juste ce que GVfs demande."""

    protocol_version = "HTTP/1.1"

    def log_message(self, *_args):
        pass

    def reply(self, code: int, data: bytes = b"", kind: str = "application/octet-stream", **headers):
        self.send_response(code)
        for name, value in {"Content-Type": kind, "Content-Length": len(data), **headers}.items():
            self.send_header(name.replace("_", "-"), str(value))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(data)

    def body(self):
        """Les morceaux de ce qui est envoyé."""
        if self.headers.get("Transfer-Encoding") == "chunked":
            while size := int(self.rfile.readline(), 16):
                yield self.rfile.read(size)
                self.rfile.readline()
            self.rfile.readline()
        else:
            yield self.rfile.read(int(self.headers.get("Content-Length") or 0))

    def handle_one(self):
        place = self.server.place(self.path)
        data = self.body()
        if self.command == "PUT":
            time.sleep(self.server.slow)
            data = b"".join(data)
            if self.server.room is not None and len(data) > self.server.room:
                return self.reply(507 if not self.server.room else 413)
            new = not os.path.exists(place)
            with open(place, "wb") as f:
                f.write(data)
            return self.reply(201 if new else 204)
        b"".join(data)
        if self.command == "OPTIONS":
            return self.reply(200, DAV="1, 2", Allow="OPTIONS, PROPFIND, GET, HEAD, PUT, MKCOL, DELETE, MOVE")
        if self.command == "MKCOL":
            if os.path.exists(place):
                return self.reply(405)
            os.mkdir(place)
            return self.reply(201)
        if not os.path.exists(place):
            return self.reply(404)
        if self.command == "PROPFIND":
            deep = self.headers.get("Depth") != "0" and os.path.isdir(place)
            names = [os.path.join(place, n) for n in sorted(os.listdir(place))] if deep else []
            return self.reply(207, self.sheet([place, *names]), "application/xml; charset=utf-8")
        if self.command in ("GET", "HEAD"):
            return self.read(place)
        if self.command == "DELETE":
            shutil.rmtree(place) if os.path.isdir(place) else os.remove(place)
            return self.reply(204)
        if self.command == "MOVE":
            target = self.server.place(urllib.parse.urlparse(self.headers["Destination"]).path)
            if os.path.exists(target) and self.headers.get("Overwrite") == "F":
                return self.reply(412)
            os.replace(place, target)
            return self.reply(201)
        self.reply(405)

    do_OPTIONS = do_PROPFIND = do_GET = do_HEAD = do_PUT = do_MKCOL = do_DELETE = do_MOVE = do_PROPPATCH = handle_one

    def sheet(self, places: list) -> bytes:
        out = []
        for place in places:
            st, folder = os.stat(place), os.path.isdir(place)
            href = "/" + urllib.parse.quote(os.fsencode(os.path.relpath(place, self.server.root).removeprefix(".")))
            href += "/" if folder and href != "/" else ""
            out.append(f"<D:response><D:href>{escape(href)}</D:href><D:propstat><D:prop>"
                       f"<D:resourcetype>{'<D:collection/>' if folder else ''}</D:resourcetype>"
                       f"<D:getcontentlength>{0 if folder else st.st_size}</D:getcontentlength>"
                       f"<D:getlastmodified>{email.utils.formatdate(st.st_mtime, usegmt=True)}</D:getlastmodified>"
                       "</D:prop><D:status>HTTP/1.1 200 OK</D:status></D:propstat></D:response>")
        return ('<?xml version="1.0" encoding="utf-8"?><D:multistatus xmlns:D="DAV:">' + "".join(out)
                + "</D:multistatus>").encode()

    def read(self, place: str):
        with open(place, "rb") as f:
            data = f.read()
        ask = self.headers.get("Range")
        if not ask:
            return self.reply(200, data, Accept_Ranges="bytes")
        start, end = ask.removeprefix("bytes=").split("-")
        start, end = int(start), min(int(end or len(data)), len(data) - 1)
        if start >= len(data):
            return self.reply(416)
        self.reply(206, data[start:end + 1], Accept_Ranges="bytes", Content_Range=f"bytes {start}-{end}/{len(data)}")


class Ftp(socketserver.StreamRequestHandler):
    """Une box ou un vieux NAS : plein, il coupe la connexion au milieu de l'envoi."""

    def say(self, line: str):
        self.wfile.write((line + "\r\n").encode("utf-8", "surrogateescape"))

    def handle(self):
        here, old, waiting = "/", "", None
        self.say("220 essai")
        while line := self.rfile.readline():
            what, _, arg = line.decode("utf-8", "surrogateescape").rstrip("\r\n").partition(" ")
            what = what.upper()
            place = os.path.join(self.server.root, os.path.join(here, arg).lstrip("/"))
            try:
                if what in ("EPSV", "PASV"):
                    waiting = socket.create_server(("127.0.0.1", 0))
                    port = waiting.getsockname()[1]
                    self.say(f"229 (|||{port}|)" if what == "EPSV" else f"227 (127,0,0,1,{port >> 8},{port & 255})")
                elif what in ("LIST", "RETR", "STOR"):
                    if what == "RETR" and not os.path.isfile(place):
                        self.say("550 absent")
                        continue
                    self.say("150 envoi")
                    link, _address = waiting.accept()
                    waiting.close()
                    if what == "LIST":
                        place = os.path.join(self.server.root, here.lstrip("/"))
                    with link:
                        done = self.transfer(what, place, link)
                    self.say("226 fini" if done else "452 plein")
                elif what == "CWD":
                    ok = os.path.isdir(place)
                    here = os.path.normpath(os.path.join(here, arg)) if ok else here
                    self.say("250 ok" if ok else "550 absent")
                elif what == "RNFR":
                    old = place
                    self.say("350 suite" if os.path.lexists(place) else "550 absent")
                elif what == "RNTO":
                    os.replace(old, place)
                    self.say("250 ok")
                elif what in ("DELE", "RMD", "MKD"):
                    {"DELE": os.remove, "RMD": os.rmdir, "MKD": os.mkdir}[what](place)
                    self.say("257 ok" if what == "MKD" else "250 ok")
                elif what == "SIZE":
                    self.say(f"213 {os.path.getsize(place)}")
                elif what == "FEAT":
                    self.say("211-suit\r\n EPSV\r\n UTF8\r\n SIZE\r\n211 fin")
                else:
                    self.say({"USER": "331 mot de passe", "PASS": "230 bienvenue", "SYST": "215 UNIX Type: L8",
                              "PWD": f'257 "{here}"', "TYPE": "200 ok", "NOOP": "200 ok", "OPTS": "200 ok",
                              "QUIT": "221 au revoir"}.get(what, "502 inconnu"))
            except OSError as e:
                self.say(f"550 {e.strerror}")

    def transfer(self, what: str, place: str, link: socket.socket) -> bool:
        if what == "RETR":
            with open(place, "rb") as f:
                link.sendfile(f)
            return True
        if what == "LIST":
            for name in sorted(os.listdir(place)):
                st = os.stat(os.path.join(place, name))
                kind = "drwxr-xr-x" if os.path.isdir(os.path.join(place, name)) else "-rw-r--r--"
                date = time.strftime("%b %d %H:%M", time.gmtime(st.st_mtime))
                link.sendall(f"{kind} 1 essai essai {st.st_size} {date} {name}\r\n".encode("utf-8", "surrogateescape"))
            return True
        time.sleep(self.server.slow)
        with open(place, "wb") as f:
            while data := link.recv(65536):
                if self.server.room is not None and f.tell() + len(data) > self.server.room:
                    f.write(data[:self.server.room - f.tell()])          # le début du fichier, lui, est resté
                    return False
                f.write(data)
        return True


if __name__ == "__main__":
    relay(sys.argv[1])
