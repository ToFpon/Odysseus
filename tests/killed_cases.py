"""Odysseus tué net à CHAQUE étape d'une opération, une par une, puis relancé (`unfinished.tidy`). strace relève d'abord
la suite des appels système qui changent quelque chose sur un disque, puis arrête le processus juste avant chacun d'eux.
Après chaque arrêt : aucun contenu n'a disparu (il est quelque part, visible, ou à la corbeille), rien de caché ne reste,
aucun fichier tronqué ne porte un vrai nom, et le carnet est vide.
    python3.12 tests/killed_cases.py [Opération…] [--montre]"""
from __future__ import annotations

import collections
import concurrent.futures
import os
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
CALLS = ("rename,renameat,renameat2,unlink,unlinkat,rmdir,mkdir,mkdirat,link,linkat,symlink,symlinkat,copy_file_range,"
         "pwrite64,fsync,fdatasync,syncfs,fchmod,fchmodat,chmod,utimensat,truncate,ftruncate")
TIMES = 2000            # chaque contenu est répété : tronqué, il se reconnaît


def write(path: str, text: str):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text * TIMES)


def pack(archive: str, **files):
    with tempfile.TemporaryDirectory() as d:
        for name, text in files.items():
            write(f"{d}/{name}.txt", text)
        subprocess.run(["7z", "a", archive, *(f"{n}.txt" for n in files)], cwd=d, check=True, stdout=subprocess.DEVNULL)


def job(func):
    from odysseus.backend.engine import Job
    done = Job("essai", func).run_sync()
    if done.state != "done":
        sys.exit(f"{done.state} : {done.error}")


def transfer(sources: list, dest: str, *answers, move: bool = False):
    from odysseus.backend import fileops

    def ask(c):
        return answers[0 if c.src_is_dir and len(answers) > 1 else -1], True
    job(lambda j: fileops.transfer(j, sources, dest, ask, move=move))


# -- les opérations : here et there sont sur deux disques. `gone` : ce que l'on a le droit de ne pas retrouver, remplacé là
#    où il n'y a pas de corbeille -----------------------------------------------------------------------------------------

class Copy:
    def prepare(here, there):
        write(f"{here}/film.mkv", "film ")
        os.makedirs(f"{here}/arrivée")

    def go(here, there):
        transfer([f"{here}/film.mkv"], f"{here}/arrivée", "skip")


class CopyReplace:
    """Même disque : l'ancien part à la corbeille."""
    def prepare(here, there):
        write(f"{here}/film.mkv", "nouveau ")
        write(f"{here}/arrivée/film.mkv", "ancien ")

    def go(here, there):
        transfer([f"{here}/film.mkv"], f"{here}/arrivée", "replace")


class FolderReplace:
    def prepare(here, there):
        for name in "ab":
            write(f"{here}/Photos/{name}.jpg", f"nouvelle {name} ")
            write(f"{here}/arrivée/Photos/{name}.jpg", f"ancienne {name} ")
        write(f"{here}/arrivée/Photos/seule.jpg", "seule ")

    def go(here, there):
        transfer([f"{here}/Photos"], f"{here}/arrivée", "replace")


class MoveAway:
    """Déplacer un dossier vers un autre disque."""
    def prepare(here, there):
        for name in "ab":
            write(f"{here}/Photos/{name}.jpg", f"photo {name} ")

    def go(here, there):
        transfer([f"{here}/Photos"], there, "skip", move=True)


class MoveByGio(MoveAway):
    """Par GIO, comme depuis Google Drive : il écrivait sous le vrai nom, tronqué si l'on s'arrêtait là."""
    def go(here, there):
        from odysseus.backend import gioops
        job(lambda j: gioops.transfer(j, [f"{here}/Photos"], there, True))


class MoveReplace:
    """… et y remplacer : pas de corbeille là-bas (/dev/shm), l'ancien est supprimé, comme le disait la question."""
    gone = {"à remplacer ", "à remplacer aussi "}

    def prepare(here, there):
        write(f"{here}/film.mkv", "nouveau ")
        write(f"{there}/film.mkv", "à remplacer ")
        write(f"{here}/Photos/a.jpg", "nouvelle ")
        write(f"{there}/Photos/b.jpg", "à remplacer aussi ")

    def go(here, there):
        transfer([f"{here}/film.mkv", f"{here}/Photos"], there, "replace", move=True)


class MoveReplaceNas(MoveReplace):
    """Là où deux noms ne s'échangent pas (NAS, partages) : l'ancien est mis de côté sous un nom caché."""
    def go(here, there):
        from odysseus.backend import fileops, fsinfo
        fileops._exchange, fsinfo.removes_first = lambda a, b: False, lambda path: True
        MoveReplace.go(here, there)


class Merge:
    gone = {"à remplacer "}

    def prepare(here, there):
        write(f"{here}/Photos/a.jpg", "nouvelle ")
        write(f"{here}/Photos/c.jpg", "en plus ")
        write(f"{there}/Photos/a.jpg", "à remplacer ")
        write(f"{there}/Photos/b.jpg", "déjà là ")

    def go(here, there):
        transfer([f"{here}/Photos"], there, "merge", "replace", move=True)


class Case:
    def prepare(here, there):
        write(f"{here}/Photo.JPG", "photo ")

    def go(here, there):
        from odysseus.backend import fileops
        fileops.rename(f"{here}/Photo.JPG", "photo.jpg")


class Round:
    """Renommage multiple en rond : A prend le nom de B, B celui de C, C celui de A."""
    def prepare(here, there):
        for name in "ABC":
            write(f"{here}/{name}/dedans.txt", f"contenu {name} ")

    def go(here, there):
        from odysseus.backend import batchrename
        batchrename.apply([(f"{here}/A", "B"), (f"{here}/B", "C"), (f"{here}/C", "A")])


class Extract:
    """Extraire, puis supprimer l'archive."""
    def prepare(here, there):
        pack(f"{here}/sac.7z", a="dans l'archive ", b="aussi ")

    def go(here, there):
        from odysseus.backend import archive
        job(lambda j: archive.extract(j, f"{here}/sac.7z", archive.ExtractOptions(delete_after=True)))


class Compress:
    """Compresser, puis supprimer les originaux."""
    def prepare(here, there):
        for name in "ab":
            write(f"{here}/Photos/{name}.jpg", f"photo {name} ")

    def go(here, there):
        from odysseus.backend import archive
        job(lambda j: archive.create(j, [f"{here}/Photos"], f"{here}/photos.7z",
                                     archive.CreateOptions(fmt="7z", delete_after=True)))


class Volumes(Compress):
    """Pareil, en plusieurs volumes : une archive incomplète n'en a pas le nom."""
    def go(here, there):
        from odysseus.backend import archive
        job(lambda j: archive.create(j, [f"{here}/Photos"], f"{here}/photos.7z",
                                     archive.CreateOptions(fmt="7z", volume_size="150", delete_after=True)))


class Split:
    """Découper, puis supprimer l'original."""
    def prepare(here, there):
        pack(f"{here}/sac.7z", a="dans l'archive ", b="aussi ")

    def go(here, there):
        from odysseus.backend import tools
        job(lambda j: tools.split_file(j, f"{here}/sac.7z", 100, remove_original=True))


class AddToArchive:
    def prepare(here, there):
        pack(f"{here}/sac.7z", a="dedans ")
        write(f"{here}/b.txt", "à ajouter ")

    def go(here, there):
        from odysseus.backend import archive
        job(lambda j: archive.add_to_archive(j, f"{here}/sac.7z", [f"{here}/b.txt"], "sous/dossier"))


class ReplaceText:
    """F8, avec une sauvegarde .bak. Le texte d'avant est gardé pour Ctrl+Z ; ici, il ne l'est que dans cette .bak."""
    def prepare(here, there):
        write(f"{here}/notes.txt", "le chat dort\n")

    def go(here, there):
        from odysseus.backend import search
        lines = {n + 1: "le chat dort" for n in range(TIMES)}
        job(lambda j: search.apply_replace(search.Query("chat", here), {f"{here}/notes.txt": lines}, "chien", job=j))


class Undo:
    """Ctrl+Z d'un déplacement : il revient d'un autre disque."""
    def prepare(here, there):
        write(f"{there}/Photos/a.jpg", "photo a ")
        write(f"{there}/Photos/b.jpg", "photo b ")

    def go(here, there):
        from odysseus.backend import fileops
        job(lambda j: fileops.move_new(f"{there}/Photos", f"{here}/Photos", j))


OPS = {c.__name__: c for c in (Copy, CopyReplace, FolderReplace, MoveAway, MoveByGio, MoveReplace, MoveReplaceNas, Merge,
                               Case, Round, Extract, Compress, Volumes, Split, AddToArchive, ReplaceText, Undo)}


# -- l'essai -----------------------------------------------------------------------------------------------------------

class World:
    """Un monde neuf pour chaque arrêt : deux disques, un dossier personnel."""
    def __init__(self, op: str):
        self.op, self.base = op, tempfile.mkdtemp(prefix="essai-tue-")
        self.there = tempfile.mkdtemp(prefix="essai-tue-", dir="/dev/shm")
        self.home, self.here, self.trace = f"{self.base}/maison", f"{self.base}/ici", f"{self.base}/trace"
        os.makedirs(self.here)
        os.makedirs(self.home)
        OPS[op].prepare(self.here, self.there)
        self.env = {**os.environ, "HOME": self.home, "XDG_CACHE_HOME": f"{self.home}/.cache",
                    "XDG_DATA_HOME": f"{self.home}/.local/share", "XDG_CONFIG_HOME": f"{self.home}/.config",
                    "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": ROOT, "GIO_USE_VFS": "local", "LC_ALL": "C.UTF-8",
                    "LANGUAGE": "fr", "PYTHONWARNINGS": "ignore"}

    def __enter__(self):
        return self

    def __exit__(self, *_):
        shutil.rmtree(self.base, ignore_errors=True)
        shutil.rmtree(self.there, ignore_errors=True)

    def play(self, *strace) -> subprocess.CompletedProcess:
        return subprocess.run(["strace", "-qq", "-s", "200", "-o", self.trace, "-e", f"trace={CALLS}", *strace,
                               sys.executable, os.path.abspath(__file__), "--joue", self.op, self.here, self.there],
                              env=self.env, capture_output=True, text=True, timeout=60)

    def tidy(self) -> str:
        r = subprocess.run([sys.executable, "-c", "from odysseus.backend import unfinished; print(unfinished.tidy())"],
                           env=self.env, capture_output=True, text=True, timeout=60)
        return r.stdout.strip() or r.stderr[-300:]

    def files(self, trash: bool = False) -> list:
        tops = [f"{self.home}/.local/share/Trash/files"] if trash else [self.here, self.there]
        return [os.path.join(root, name) for top in tops for root, _dirs, files in os.walk(top) for name in files]

    def contents(self, trash: bool = False) -> dict:
        """{contenu : où} de tout ce qui est visible (ou à la corbeille), archives entières comprises."""
        found = {}
        for path in self.files(trash):
            if ".7z" in path:
                with tempfile.TemporaryDirectory() as out:
                    if subprocess.run(["7z", "x", f"-o{out}", path], capture_output=True).returncode == 0:
                        found.update({text(os.path.join(r, n)): path for r, _d, names in os.walk(out) for n in names})
            else:
                found[text(path)] = path
        return found


def text(path: str) -> str:
    """Le contenu d'un de nos fichiers ; « ? » : tronqué."""
    with open(path, "rb") as f:
        data = f.read()
    one = data[:len(data) // TIMES]
    return one.decode("utf-8", "replace") if one and one * TIMES == data else "?"


def steps(op: str) -> list:
    """[(appel, combientième de sa sorte, ligne)] : toutes les étapes d'une opération menée à terme."""
    with World(op) as w:
        r = w.play()
        if r.returncode:
            raise SystemExit(f"{op} ne va pas au bout : {r.stdout[-300:]} {r.stderr[-600:]}")
        seen, out = collections.Counter(), []
        with open(w.trace, encoding="utf-8", errors="replace") as f:
            for line in f:
                if m := re.match(r"(\w+)\(", line):
                    seen[m[1]] += 1
                    out.append((m[1], seen[m[1]], line.strip().replace(w.base, "").replace(w.there, "/là-bas")))
        return out


def killed(op: str, call: str, nth: int) -> tuple:
    """(défauts, ce que dit le rangement) : tué juste avant ce nth appel."""
    with World(op) as w:
        before = set(w.contents())
        r = w.play("-e", f"inject={call}:signal=SIGKILL:when={nth}")
        if r.returncode not in (-9, 137):
            return [f"pas tué ({r.returncode}) {r.stderr[-200:]}"], ""
        said, now, trash = w.tidy(), w.contents(), w.contents(True)
        bad = [f"PERDU : {c!r}" for c in before - set(now) - set(trash) - getattr(OPS[op], "gone", set())]
        bad += [f"resté caché : {p}" for top in (w.here, w.there) for root, dirs, names in os.walk(top)
                for p in dirs + names if "odysseus-" in p]
        bad += [f"tronqué sous un vrai nom : {now['?']}"] if "?" in now else []
        book = f"{w.home}/.cache/odysseus/en-cours"
        bad += [f"carnet resté : {n}" for n in (os.listdir(book) if os.path.isdir(book) else [])]
        return bad, said


def main():
    if "--joue" in sys.argv:
        op, here, there = sys.argv[2:5]
        return OPS[op].go(here, there)
    names, failed = [a for a in sys.argv[1:] if not a.startswith("--")] or list(OPS), 0
    with concurrent.futures.ThreadPoolExecutor(os.cpu_count() or 4) as pool:
        for op, todo in zip(names, pool.map(steps, names)):
            results = list(pool.map(lambda s: killed(op, *s[:2]), todo))
            faults = sum(bool(bad) for bad, _said in results)
            failed += faults
            print(f"{op} : tué à {len(todo)} étapes, {faults} avec un défaut", flush=True)
            for (_call, _nth, line), (bad, said) in zip(todo, results):
                if bad or "--montre" in sys.argv:
                    print(f"    avant {line[:150]}\n        rangé : {said}" + "".join(f"\n        {b}" for b in bad))
    sys.exit(1 if failed else 0)


if __name__ == "__main__":
    main()
