"""Faux OneDrive : un VRAI gvfsd-onedrive (GVfs, libmsgraph) devant un serveur en mémoire, comme `fake_drive`, dont il
reprend le compte, le montage et les fichiers. Ce qui change : les adresses portent de vrais noms, « Photo.jpg » et
« photo.jpg » n'y font qu'un, et envoyer sous un nom déjà pris remplace, sans un mot."""

import json
import re
import urllib.parse

import fake_drive

IDENT = "D4648F06C91D9D3D"


class Handler(fake_drive.Handler):
    def refuse(self, code: int, reason: str):
        self.reply(code, {"error": {"code": reason, "message": reason}})

    def sends(self, path: str) -> bool:
        return self.command == "PUT" and not path.endswith(":/content")        # « nom:/content » : créé vide d'abord

    def route(self, drive, path: str, query: dict, body: bytes):
        path = path.removeprefix("/v1.0")
        m = re.fullmatch(rf"/drives/{IDENT}/(root|items/([^/:]+)(?::/([^/]+):)?(/\w+)?)", path)
        f = drive.files.get(drive.root if m[1] == "root" else m[2]) if m else None
        verb, name = (self.command, m[4]) if m else "", urllib.parse.unquote(m[3] or "") if m else ""
        if path == "/me/drives":
            self.reply(200, {"value": [{"id": IDENT, "driveType": "personal"}]})
        elif path == "/me/drive/sharedWithMe":
            self.reply(200, {"value": []})
        elif f is None:
            self.refuse(404, "itemNotFound")
        elif name:                                               # posé, vide, sous ce nom : l'ancien est remplacé
            old = drive.child(f["id"], name)
            if set(name) & set('"*:<>?/\\|'):
                self.refuse(400, "invalidRequest")
                return
            if old:
                drive.replaced.append((old["title"], old["data"]))
                drive.edit(old["id"], body)
            self.reply(200, drive.view(old or drive.files[drive.add(name, f["id"], body)]))
        elif verb == ("GET", "/children"):
            found = [drive.view(c) for c in drive.files.values() if f["id"] in c["parents"]]
            start = int(query.get("$skiptoken") or 0)
            out = {"value": found[start:start + 200]}
            if start + 200 < len(found):
                out["@odata.nextLink"] = f"https://{drive.host}{self.path.split('?')[0]}?$skiptoken={start + 200}"
            self.reply(200, out)
        elif verb == ("GET", "/content"):
            self.download(f["data"])
        elif verb == ("PUT", "/content"):
            drive.edit(f["id"], body)
            self.reply(200, drive.view(f))
        elif verb == ("POST", "/createUploadSession"):
            self.reply(200, {"uploadUrl": f"https://{drive.host}/envoi/{f['id']}"})
        elif verb == ("POST", "/children"):
            title = wanted = json.loads(body)["name"]
            while drive.child(f["id"], title):                   # « conflictBehavior: rename »
                title = f"{wanted} {int(title.removeprefix(wanted).strip() or 0) + 1}"
            self.reply(201, drive.view(drive.files[drive.add(title, f["id"])]))
        elif verb == ("PATCH", None):
            title = json.loads(body)["name"]
            if (drive.child(f["parents"][0], title) or f) is not f:
                self.refuse(409, "nameAlreadyExists")
            else:
                f["title"] = title
                self.reply(200, drive.view(f))
        elif verb == ("DELETE", None):
            if f["id"] in drive.locked:
                self.refuse(423, "resourceLocked")
            else:
                drive.drop(f["id"])
                self.reply(204)
        else:
            self.reply(200, drive.view(f))


class OneDrive(fake_drive.Drive):
    host, scheme, provider, library = "graph.microsoft.com", "onedrive", "ms_graph", "MSG"
    handler, home_ident, me = Handler, "personal", "d4648f06c91d9d3d"

    def __init__(self):
        self.locked: set = set()        # ouverts dans Word en ligne : suppression refusée
        self.replaced: list = []        # (nom, contenu) écrasés par un envoi du même nom
        super().__init__()

    def child(self, parent: str, name: str):
        return next((f for f in self.files.values() if parent in f["parents"] and
                     f["title"].casefold() == name.casefold()), None)

    def uri(self, *idents: str) -> str:
        return "/".join((self.home, *(urllib.parse.quote(self.files[i]["title"]) for i in idents)))

    def view(self, f: dict) -> dict:
        what = {"folder": {"childCount": 0}} if f["data"] is None else \
            {"package": {"type": f["mimeType"]}} if f["mimeType"] == "oneNote" else {"file": {"mimeType": f["mimeType"]}}
        return {"id": f["id"], "name": f["title"], "size": len(f["data"] or b""), "eTag": f'"{f["id"]},{f["version"]}"',
                "createdDateTime": f["created"], "lastModifiedDateTime": f["modified"],
                "createdBy": {"user": {"displayName": "Essai"}},
                "parentReference": {"driveId": IDENT, "driveType": "personal", **dict(zip(("id",), f["parents"]))},
                **what}
