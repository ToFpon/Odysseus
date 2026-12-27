"""Les fichiers des épreuves de trials.sh. trial.py prepare PHOTOS TAILLE FILMS TAILLE | move CODE OÙ [copie] |
pack CODE OÙ [garder] | nautilus OÙ [copie] | colleague LÀ-BAS OÙ | count OÙ"""

import glob
import hashlib
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tempfile
import time

HERE, BEFORE = os.environ.get("ICI", "/srv/ici/essai"), "/tmp/avant.json"


def digests(top: str) -> dict:
    out = {}
    for root, _dirs, names in os.walk(top):
        for path in (os.path.join(root, n) for n in names):
            try:
                with open(path, "rb") as f:
                    out[os.path.relpath(path, top)] = hashlib.file_digest(f, "sha1").hexdigest()
            except OSError:
                out[os.path.relpath(path, top)] = "illisible"
    return out


def prepare(photos: int, size: int, films: int, big: int):
    shutil.rmtree(HERE, ignore_errors=True)
    os.makedirs(HERE + "/Photos")
    for name, n in [(f"Photos/{i:04}.jpg", size) for i in range(photos)] + [(f"film {i}.mkv", big) for i in range(films)]:
        with open(f"{HERE}/{name}", "wb") as f:
            while n > 0:
                n -= f.write(os.urandom(min(n, 1 << 20)))
    os.sync()
    with open(BEFORE, "w", encoding="utf-8") as f:
        json.dump(digests(HERE), f)


def two_minutes(_job=None):
    """NAS de la barre latérale : pendant les deux minutes d'attente, il perd le courant, et redémarre."""
    pathlib.Path("/tmp/deplace").touch()
    while not os.path.exists("/tmp/revenu"):
        time.sleep(0.2)


def move(code: str, to: str, how: str = ""):
    sys.path.insert(0, code)
    from odysseus.backend import fileops
    from odysseus.backend.engine import Job
    items = sorted(glob.glob(HERE + "/*"))
    job = Job("déplacement", lambda j: fileops.transfer(j, items, to, lambda _c: ("skip", True), move=not how)).run_sync()
    done = job.result or job.partial
    said = {job.error, *(m for _p, m in done.errors if done)} - {""}
    print(f"  Odysseus : {job.state}, {len(done.errors) if done else 0} erreurs", *sorted(said)[:2], getattr(done, "liar", "") or "")
    if aside := getattr(done, "aside", None):
        two_minutes()
        left = [os.path.basename(p) for p in fileops.let_go(Job("", None), aside)]
        print(f"  deux minutes après : {len(aside) - len(left)} originaux sortis de la corbeille, gardés : {left}")


def pack(code: str, to: str, how: str = ""):
    sys.path.insert(0, code)
    from odysseus.backend import archive, fileops
    from odysseus.backend.engine import Job
    o = archive.CreateOptions(fmt="7z", level=0, delete_after=not how)
    fileops.outwait = two_minutes

    def work(job):                   # comme FileActions.run_tool
        made = fileops.Result("compress", new_items=[archive.create(job, sorted(glob.glob(HERE + "/*")), to + "/tout.7z", o)])
        if hasattr(fileops, "landed"):
            fileops.landed(made, job)
        if hasattr(fileops, "leave"):
            fileops.leave(job)
    job = Job("compression", work).run_sync()
    print(f"  Odysseus, compresser et supprimer : {job.state}", job.error or "")


def nautilus(to: str, how: str = ""):
    from gi.repository import Gio, GLib
    bus = Gio.bus_get_sync(Gio.BusType.SESSION)
    items = [p.as_uri() for p in sorted(pathlib.Path(HERE).iterdir())]
    bus.call_sync("org.gnome.Nautilus", "/org/gnome/Nautilus/FileOperations2", "org.gnome.Nautilus.FileOperations2",
                  "CopyURIs" if how else "MoveURIs", GLib.Variant("(assa{sv})", (items, pathlib.Path(to).as_uri(), {})), None, 0,
                  90000, None)
    for _i in range(1200):
        if digests(to).items() >= digests(HERE).items() if how else not os.listdir(HERE):
            print("  Nautilus : terminé")
            return
        time.sleep(0.1)
    print("  Nautilus : n'a pas tout déplacé")


def colleague(far: str, to: str):
    """Le premier film est en route : il met sa version à la place des huit documents, d'un coup."""
    pathlib.Path("/tmp/pret").touch()
    while sum(e.stat().st_size for e in os.scandir(to)) < 5e6:
        time.sleep(0.02)
    late = any("note" in name for name in os.listdir(to))
    for n in range(1, 9) if not late else ():
        os.rename(f"{far}/essai/note{n}", f"{far}/rangees/{n}")
        os.rename(f"{far}/neuves/{n}", f"{far}/essai/note{n}")
    if late or any("note" in name for name in os.listdir(to)):
        print("  (trop tard : ils étaient déjà partis)")


def count(to: str):
    with open(BEFORE, encoding="utf-8") as f:
        before = json.load(f)
    here, there, thrown = set(digests(HERE).values()), digests(to), set()
    for trash in ("~/.local/share/Trash", "/.Trash-*", "/srv/ici/.Trash-*"):
        for folder in glob.glob(os.path.expanduser(trash + "/files")):
            thrown |= set(digests(folder).values())
    if os.path.exists(to + "/tout.7z"):
        with tempfile.TemporaryDirectory() as d:
            subprocess.run(["7z", "x", "-bso0", "-bse0", "-o" + d, to + "/tout.7z"])
            there |= digests(d)
    names, whole = {n for n, d in before.items() if there.get(n) == d}, set(there.values())
    hidden = [n for n, d in before.items() if n not in names and d in whole]
    lost = [n for n, d in before.items() if d not in here | whole | thrown]
    print(f"  {len(before)} fichiers : {sum(d in here for d in before.values())} encore ici, "
          f"{sum(d in thrown for d in before.values())} à la corbeille, {len(names)} là-bas, {len(hidden)} là-bas sous un nom caché, "
          f"PERDUS : {len(lost)}")


if __name__ == "__main__":
    globals()[sys.argv[1]](*(int(a) if a.isdigit() else a for a in sys.argv[2:]))
