"""Les essais de question_cases et d'undo_audit_cases sur un VRAI support (cifs, nfs, vfat, exfat, ntfs3, ntfs-3g), dans
la machine virtuelle de kernel_vm.sh, qui les lance :

    on_support.py test TYPE DOSSIER CLASSE…
    on_support.py marathon TYPE GRAINE SECONDES [--seul] [--pertes] [--collegue] [--sans-corbeille] [--coupures]
                  [--droits]

--seul : personne d'autre ne touche aux fichiers, donc rien n'est toléré. --pertes : avec un autre programme, seulement ce
qui est PERDU (un fichier ne s'y reconnaît qu'à sa taille et à sa date : le reste est connu). --collegue : cet autre
programme est sur un autre PC, avec sa connexion au NAS. --coupures : le serveur du NAS, tué au hasard. --droits : ceux
des fichiers d'ici, rendus par Ctrl+Z, sont comparés aussi."""

import contextlib
import importlib
import os
import pathlib
import random
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), HERE]
os.chdir(HERE)


def settle(path: str, ago: int = 10):
    """Sur un NAS, la date d'un fichier tout neuf bouge pendant une seconde ; FAT la tient à 2 secondes près. Ceux des
    essais sont là depuis un moment (ago) ; ceux qu'ils enregistrent de nouveau, à l'instant."""
    os.utime(path, ns=(time.time_ns() - ago * 10**9,) * 2)


def as_root(script: str):
    """Monter, démonter : l'affaire de root, même quand les essais tournent en simple utilisateur (`simple`)."""
    up = ["/srv/ici/racine", "-p", "-c", 'exec setpriv --reuid=0 --regid=0 --clear-groups bash -c "$0"']
    subprocess.run([*(up if os.getuid() else ["bash", "-c"]), f". /partage/support.sh; {script}"], check=True,
                   stderr=subprocess.DEVNULL)


SERVED = {"cifs": "/srv/nas", "nfs": "/srv/nfs"}


def straight(path: str) -> str:
    """Sans le raccourci par lequel on y est entré. Un chemin de NAS reste tel quel : le noyau n'est pas interrogé."""
    if path.startswith("/mnt/") or not path.startswith("/"):
        return path
    return os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path))


def served(kind: str, path: str) -> str:
    """Le même fichier d'un NAS, du côté du serveur."""
    there = straight(path)
    return SERVED[kind] + there[4:] if kind in SERVED and there.startswith("/mnt/") else path


def from_afar(kind: str, path: str) -> str:
    """Le même fichier, vu d'un autre PC (NFS : du serveur). SMB : un fichier que nous venons de lire reste ouvert encore
    une seconde, et le noyau répond pour lui. NFS : voir `fsinfo.ask_server`."""
    there = straight(path)
    return f"/autre{there[4:]}" if kind == "cifs" and there.startswith("/mnt/") else served(kind, path)


def test(kind: str, where: str, names: list) -> int:
    import undo_audit_cases as cases
    from odysseus.backend.engine import Original
    module = importlib.import_module(names[0].split(".")[0])         # les deux modules : jamais dans le même processus
    base = module._Quiet if hasattr(module, "_Quiet") else module.UndoAuditTest
    set_up, write, read, seen, tree = base.setUp, module.write, Original.read, set(), getattr(module, "tree", None)
    tops = (where,)
    if os.environ.get("LIEN"):                   # atteint par un raccourci, comme « ~/Vidéos » → /mnt/nas/Vidéos
        where = f"{tempfile.mkdtemp()}/raccourci"
        os.symlink(tops[0], where)
        tops += (where,)

    def there(self):
        set_up(self)
        self.d = self.support = tempfile.mkdtemp(dir=where)
        # l'essai où un autre programme vide la corbeille y laisse un fantôme. Il est cherché dès qu'un élément manque :
        # les comptes ne disent rien ici, les essais lancés en même temps jettent dans les mêmes corbeilles
        cases.trashwatch.compare = lambda: (cases.trashwatch.expected_count(), True)
        cases.trashwatch.restart_gvfs_trash = lambda: print("GVfs relancé :", self.id()) or cases.restart_ours()

    def settled(path, *args, **more):
        again = os.path.lexists(path)
        write(path, *args, **more)
        if path.startswith(tops):
            seen.add(os.path.realpath(path))
            settle(path, 0 if again else 10)

    def first_seen(path, *args, **more):                              # images et PDF que l'essai fabrique lui-même
        real = os.path.realpath(path)
        if path.startswith(tops) and real not in seen and os.path.exists(real):
            seen.add(real)
            settle(real)
        return read(path, *args, **more)

    def settled_tree(top):                       # NAS : supprimé, mais encore listé une seconde, si un programme le tenait
        out = tree(top)
        if any("/.odysseus-" in f"/{name}" for name in out):
            time.sleep(2)
            out = tree(top)
        return out
    @contextlib.contextmanager
    def colleague(path):
        time.sleep(1.3 if kind == "cifs" else 0.15)
        yield from_afar(kind, path)
    module.colleague, module.remembering = colleague, lambda _where: contextlib.nullcontext()
    base.setUp, module.write, module.tree, Original.read = there, settled, settled_tree, staticmethod(first_seen)
    suite = unittest.defaultTestLoader.loadTestsFromNames(names)
    return not unittest.TextTestRunner(verbosity=2).run(suite).wasSuccessful()


def marathon(kind: str, seed: int, seconds: float, *options):
    import question_cases as q
    root, spot, link = SERVED.get(kind, ""), "", ""       # spot : /mnt/m12 ; link : le raccourci par où l'on y entre
    plain_write, plain_check, someone = q.write, q.Marathon.check, q.Marathon.someone

    def there(path: str) -> str:                 # sans passer par le réseau : le noyau se souvient de ce qu'il a lu
        return served(kind, spot + path[len(link):] if link and f"{path}/".startswith(link + "/") else path)

    def back(path: str) -> str:
        path = "/mnt" + path[len(root):] if root and path.startswith(root) else path
        return link + path[len(spot):] if link and f"{path}/".startswith(spot + "/") else path

    def docs(_self, *tops) -> dict:
        out: dict = {}
        for top in map(there, tops):
            for path in [top] if os.path.isfile(top) else [os.path.join(r, f) for r, _d, fs in os.walk(top) for f in fs]:
                if "/.Trash-" not in path or "/.Trash-" in top:
                    out.setdefault((q.read(path) or "").replace(":", "."), []).append(back(path))
        return out

    def paths(self, folders=False) -> list:
        out = []
        for root in self.roots:
            for folder, dirs, files in os.walk(there(root)):
                dirs[:] = sorted(d for d in dirs if d not in ("réserve", "ailleurs") and not d.startswith(".Trash-"))
                if back(folder) != root or folders:
                    out += [os.path.join(back(folder), n) for n in dirs + ([] if folders else sorted(files))]
        return out

    def rights(path: str) -> str:                                     # une clé, un NAS Windows n'en gardent pas
        kept = "--droits" in options and (kind == "nfs" or not path.startswith((spot, link or spot)))
        return oct(os.stat(path).st_mode) if kept else ""

    def write(path: str, data: str):
        """En lecture seule sur un NAS Windows, même root n'y écrit pas ; serveur coupé : l'essai, lui, insiste. En NFS,
        un dossier que le collègue a rangé ailleurs garderait sinon, pour le noyau, son ancien nom pendant une minute."""
        if there(path) == path or any(map(os.path.isfile, pathlib.Path(there(path)).parents)):
            return plain_write(path, data)                            # ici ; ou un fichier là où il faudrait un dossier
        for _i in range(60):
            q.fsinfo.ask_server(path)
            with contextlib.suppress(OSError):
                plain_write(path, data)
                with open(path, "rb") as f:
                    os.fsync(f.fileno())
                if q.read(there(path)) == data:
                    return
            subprocess.run(["setfattr", "-x", "user.DOSATTRIB", there(path)], stderr=subprocess.DEVNULL)
            with contextlib.suppress(OSError):
                os.chmod(there(path), 0o744)
            time.sleep(0.3)
        raise SystemExit(f"l'essai n'a pas pu écrire {path}")

    def only_files(self, c=None):                                     # un dossier échangé contre un autre ne se voit pas
        chosen = self.chosen
        if c is None:
            self.chosen = [p for p in chosen if os.path.isfile(p) and not any(p.startswith(o + "/") for o in chosen)]
        try:
            someone(self, c)
        finally:
            self.chosen = chosen

    def afar(func):
        return lambda *args, **kw: func(*(from_afar(kind, a) if isinstance(a, str) else a for a in args), **kw)

    def rename(_self, src, dst):
        with q.opened(src, dst):
            os.rename(src, dst)

    def colleague(self, c=None):
        """Les mêmes gestes, faits par un autre PC, qui a sa propre vue du NAS."""
        time.sleep(1.3 if kind == "cifs" else 0.15)
        with contextlib.ExitStack() as stack:
            for owner, names in ((os, "rename listdir stat access chmod open"), (os.path, "isfile isdir exists lexists")):
                for n in names.split():
                    stack.enter_context(mock.patch.object(owner, n, afar(getattr(owner, n))))
            stack.enter_context(mock.patch.object(q, "write", afar(plain_write)))
            stack.enter_context(mock.patch.object(q.Marathon, "move", rename))
            only_files(self, c) if "--pertes" in options else someone(self, c)

    def refresh(self):
        """L'arbitre regarde d'ici : que le noyau redemande au serveur ce qu'il croit savoir."""
        time.sleep(1.3 if kind == "cifs" else 0)
        for folder, dirs, files in os.walk(there(self.roots[-1])):
            for path in (folder, *(os.path.join(folder, n) for n in dirs + files)):
                q.fsinfo.full_stat(back(path), q.fsinfo.FORCE_SYNC | q.fsinfo.NOFOLLOW, q.fsinfo.BASIC)

    def check(self) -> str:
        if "--collegue" in options and self.busy:
            refresh(self)
        said = plain_check(self)
        known = {"--pertes": "touché sans", "--coupures": "resté caché"}
        return "" if any(o in options and said.startswith(known[o]) for o in known) else said or hidden(self.roots[-1])

    def hidden(root: str) -> str:
        """« Caché » pour un PC Windows, sans point devant son nom : il a porté un des nôtres, un instant."""
        for folder, dirs, files in os.walk(there(root)) if kind == "cifs" else ():
            for path in (os.path.join(folder, n) for n in dirs + files if not n.startswith(".")):
                with contextlib.suppress(OSError):
                    if os.getxattr(path, "user.DOSATTRIB", follow_symlinks=False)[12] & 2:
                        return f"caché pour Windows : {path}"
        return ""

    def cuts():
        while True:
            time.sleep(random.uniform(2, 8))
            as_root("pkill -9 -x smbd")
            time.sleep(random.choice([0.2, 0.9, 3]))
            as_root("rm -f /srv/etat/*.pid; nas")
    if "--coupures" in options:
        as_root("nas")
        threading.Thread(target=cuts, daemon=True).start()
    if "--seul" in options:
        q.Marathon.busy = property(lambda _self: False, lambda _self, _value: None)
    if "--pertes" in options:
        q.Marathon.someone = only_files
    if "--collegue" in options:
        q.Marathon.someone = colleague
    q.write, q.Marathon.docs, q.Marathon.paths, q.Marathon.check = write, docs, paths, check
    q.Marathon.state = lambda self: {p: (q.read(there(p)), rights(p)) for p in self.everything()}
    q.setUpModule()
    case = q.MarathonTest()
    case.setUp()
    end, steps, bad = time.monotonic() + seconds, 0, 0
    while time.monotonic() < end and bad < 4:
        as_root(f"support {kind} m{seed}")
        spot = f"/mnt/m{seed}"
        link = q.shortcut(spot) if "--lien" in options else ""
        world = q.Marathon(seed, tempfile.mkdtemp(dir=case.d), link or spot, "--sans-corbeille" not in options)
        world.plain |= "--coupures" in options                        # un refus est permis, s'il est dit
        problem = ""
        for n in range(200):
            if time.monotonic() > end:
                break
            steps += 1
            if problem := world.step():
                print(f"## graine {seed}, pas {n} : {problem}\n", flush=True)
                bad += 1
                break
        if not problem:
            as_root(f"umount -l /mnt/m{seed}; umount -l /autre/m{seed} 2> /dev/null; rm -f /dev/shm/m{seed}.img")
        seed += 1
    print(f"== {kind} {' '.join(options)} : {steps} pas, {bad} en échec ; {dict(q.DONE)}", flush=True)
    return bad


if __name__ == "__main__":
    what, args, sys.argv = sys.argv[1], sys.argv[2:], sys.argv[:1]
    os._exit(test(args[0], args[1], args[2:]) if what == "test" else
             marathon(args[0], int(args[1]), float(args[2]), *args[3:]))
