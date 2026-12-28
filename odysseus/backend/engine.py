"""Exécution des outils externes avec suivi de progression et annulation."""

from __future__ import annotations

import contextlib
import errno
import os
import re
import shlex
import shutil
import signal
import stat
import subprocess
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Optional
from . import fsinfo, unfinished
from ..i18n import decimal, tr

_PERCENT_RE = re.compile(r"(\d{1,3})%")


@dataclass(frozen=True)
class Original:
    target: str
    device: int
    inode: int
    size: int
    mtime_ns: int
    ctime_ns: int

    @classmethod
    def read(cls, path: str) -> Original:
        """Cible et métadonnées à revérifier avant de remplacer un original."""
        target = os.path.realpath(path, strict=True)
        fsinfo.ask_server(target)
        st = os.stat(target)
        # partage réseau, clé : l'inode y change tout seul, chaque opération un peu longue était refusée
        ino, ctime = (st.st_ino, st.st_ctime_ns) if fsinfo.trust(target) == "firm" else (0, 0)
        return cls(target, st.st_dev, ino, st.st_size, st.st_mtime_ns, ctime)

    def check(self, path: str) -> None:
        fsinfo.look_again()
        if Original.read(path) != self:
            raise OSError(0, tr("Modifié depuis : laissé tel quel"), path)


def settle_date(path: str) -> None:
    """Fichier qu'on vient d'écrire et qu'on contrôlera ensuite. NAS monté par fstab : sa date est d'abord celle de ce PC
    puis, dans la seconde, celle du serveur — « Modifié depuis », à tort. Posée par nous, elle ne bouge plus."""
    if fsinfo.trust(path) != "firm" and not fsinfo.is_gvfs(path):
        with contextlib.suppress(OSError):
            s = os.stat(path)
            os.utime(path, ns=(s.st_atime_ns, s.st_mtime_ns))


def _read_umask() -> int:
    m = os.umask(0o022)
    os.umask(m)
    return m


UMASK = _read_umask()


def normal_mode(path: str, is_dir: bool = False, like: Optional[str] = None):
    """Droits d'un fichier produit : ceux d'un fichier ordinaire (0666 / 0777 moins l'umask ; mkstemp / mkdtemp créent
    en 0600 / 0700), ou ceux de « like », le fichier qu'il remplace, s'il existe : groupe, droits partagés (ACL) et
    étiquettes (xattr) compris. Sans eux, un fichier réécrit dans un dossier partagé n'était plus ouvert aux autres."""
    try:
        if like and os.path.exists(like):
            old, new = os.stat(like), os.stat(path)
            for uid, gid in ((-1, old.st_gid), (old.st_uid, -1)):        # le groupe à part : seul root donne un fichier
                with contextlib.suppress(OSError):
                    os.chown(path, uid, gid)
            with contextlib.suppress(OSError):
                shutil.copystat(like, path)              # une étiquette refusée n'empêche pas le reste
            with contextlib.suppress(OSError):
                fsinfo.chmod(path, old.st_mode)
            fsinfo.keep_date(path, new)
        else:
            os.chmod(path, (0o777 if is_dir else 0o666) & ~UMASK)
    except OSError:
        pass


def sevenzip_path() -> Optional[str]:
    for name in ("7zz", "7z", "7za"):
        p = shutil.which(name)
        if p:
            return p
    return None


def rar_codec() -> bool:
    """7-Zip sait-il décompresser le RAR ? L'officiel (7zz) et celui d'Arch, oui ; ceux d'Ubuntu et de Debian, seulement
    avec 7zip-rar (ou p7zip-rar). Sans, la liste se lit mais l'extraction dit « Unsupported Method ». Il le dit lui-même."""
    exe = sevenzip_path()
    if not exe:
        return False
    try:
        return " 40305 " in subprocess.run([exe, "i"], capture_output=True, text=True, errors="replace", timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return False


def sevenzip_version() -> str:
    exe = sevenzip_path()
    if not exe:
        return ""
    try:
        out = subprocess.run([exe], capture_output=True, text=True, timeout=10).stdout
    except Exception:
        return ""
    for line in out.splitlines():
        if line.strip().startswith("7-Zip"):
            return line.strip()
    return ""


def sfx_module() -> Optional[str]:
    for p in ("/usr/lib/7zip/7zCon.sfx", "/usr/lib/p7zip/7zCon.sfx",
              "/usr/libexec/p7zip/7zCon.sfx", "/usr/local/lib/7zip/7zCon.sfx"):
        if os.path.exists(p):
            return p
    exe = sevenzip_path()
    if exe:
        cand = os.path.join(os.path.dirname(os.path.realpath(exe)), "7zCon.sfx")
        if os.path.exists(cand):
            return cand
    return None


class Cancelled(Exception):
    pass


class ToolError(Exception):
    def __init__(self, message: str, output: str = "", code: int = 0):
        super().__init__(message)
        self.output = output
        self.code = code


class PasswordRequired(ToolError):
    pass


def quote_cmd(argv: list[str]) -> str:
    """Commande lisible, mot de passe masqué."""
    shown = []
    for a in argv:
        if a.startswith("-p") and len(a) > 2 and not a.startswith("-pass"):
            a = "-p********"
        shown.append(shlex.quote(a))
    return " ".join(shown)


@dataclass
class Job:
    """Une tâche de fond : compression, extraction, test, hachage…"""
    title: str
    func: Callable[["Job"], object]
    commands: list[str] = field(default_factory=list)
    fraction: float = 0.0
    status: str = tr("En attente")
    state: str = "pending"          # pending, running, done, failed, cancelled
    result: object = None
    error: str = ""
    log: list[str] = field(default_factory=list)
    started: float = 0.0
    finished: float = 0.0
    _cancel: threading.Event = field(default_factory=threading.Event)
    _procs: list = field(default_factory=list)
    _listeners: list = field(default_factory=list)
    _on_cancel: list = field(default_factory=list)
    needs_password: bool = False
    _thread: Optional[threading.Thread] = None
    partial: object = None          # résultat de ce qui a été fait avant une annulation (fileops.Result)
    closed: bool = False            # la fenêtre en a tiré les conséquences : piles, panneaux… (FileActions._run)
    shared: dict = field(default_factory=dict)      # commun à ses étapes : ce qu'elle laisse (fileops.trail)
    entry: Optional[tuple] = None   # son entrée d'annulation (FileActions.run_tool)
    left: Optional[int] = None      # secondes restantes, si on les connaît ; sinon la fenêtre les estime

    # -- notifications ---------------------------------------------------
    def subscribe(self, cb: Callable[["Job"], None]):
        self._listeners.append(cb)

    def _notify(self):
        for cb in list(self._listeners):
            try:
                cb(self)
            except Exception:
                pass

    def progress(self, fraction: Optional[float] = None, status: Optional[str] = None, left: Optional[int] = None):
        if fraction is not None:
            self.fraction = max(0.0, min(1.0, fraction))
        if status is not None:
            self.status = status
        self.left = left
        self._notify()

    def check_cancel(self):
        if self._cancel.is_set():
            raise Cancelled()

    @property
    def cancelled(self) -> bool:
        return self._cancel.is_set()

    def on_cancel(self, call: Callable[[], None]):
        """call() à l'instant où l'annulation est demandée."""
        self._on_cancel.append(call)
        if self.cancelled:
            call()

    def cancel(self):
        self._cancel.set()
        for call in list(self._on_cancel):
            call()
        for p in list(self._procs):
            try:
                if p.poll() is None:
                    os.killpg(p.pid, signal.SIGTERM)
            except Exception:
                try:
                    p.kill()
                except Exception:
                    pass

    def part(self, start: float, span: float, prefix: str = "") -> Job:
        """Étape de cette tâche (extraire, puis envoyer…) : même annulation, son avancement rapporté au nôtre."""
        step = Job(self.title, self.func)
        for name in ("_cancel", "_on_cancel", "_procs", "commands", "log", "shared"):
            setattr(step, name, getattr(self, name))
        step.subscribe(lambda s: self.progress(start + span * s.fraction, prefix + s.status, s.left))
        return step

    # -- exécution -------------------------------------------------------
    def start(self):
        self._thread = threading.Thread(target=self._run, daemon=True)
        self._thread.start()

    def run_sync(self):
        self._run()
        return self

    def _run(self):
        self.state = "running"
        self.started = time.time()
        self.progress(0.0, tr("Démarrage…"))
        self.shared["connections"] = fsinfo.connections()
        try:
            with unfinished.task():
                self.result = self.func(self)
            if self._cancel.is_set():
                raise Cancelled()
            self.state = "done"
            self.fraction = 1.0
            self.status = tr("Terminé")
        except Cancelled:
            self.state = "cancelled"
            self.status = tr("Annulé")
        except PasswordRequired as e:
            self.state = "failed"
            self.needs_password = True
            self.error = str(e) or tr("Mot de passe requis ou incorrect")
            self.status = self.error
        except ToolError as e:
            self.state = "failed"
            self.error = str(e)
            if e.output:
                self.log.append(e.output)
            self.status = tr("Échec : ") + self.error
        except OSError as e:
            # « Permission non accordée : dossier », pas « PermissionError: [Errno 13]… »
            self.state = "failed"
            what = os.path.basename(str(e.filename).rstrip("/")) if e.filename else ""
            self.error = (e.strerror or str(e)) + (f" : {what}" if what else "")
            self.log.append(f"{type(e).__name__}: {e}")
            self.status = tr("Échec : ") + self.error
        except Exception as e:  # erreur inattendue
            self.state = "failed"
            self.error = f"{type(e).__name__}: {e}"
            self.status = tr("Échec : ") + self.error
        self.finished = time.time()
        self._notify()

    def wait(self, timeout=None):
        if self._thread:
            self._thread.join(timeout)

    # -- lancement de processus -----------------------------------------
    def popen(self, argv, **kw) -> subprocess.Popen:
        self.check_cancel()
        self.commands.append(quote_cmd(argv))
        kw.setdefault("stdin", subprocess.DEVNULL)
        p = subprocess.Popen(argv, start_new_session=True, **kw)
        self._procs.append(p)
        return p

    def run_tool(self, argv: list[str], weight: tuple[float, float] = (0.0, 1.0),
                 cwd: Optional[str] = None, label: str = "", **kw) -> str:
        """Lance un outil 7-Zip et suit son pourcentage (sortie -bsp1). kw : pour Popen (umask…)."""
        p = self.popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, cwd=cwd, **kw)
        start, span = weight
        buf = b""
        output = []
        while True:
            chunk = p.stdout.read1(4096) if hasattr(p.stdout, "read1") else p.stdout.read(4096)
            if not chunk:
                break
            buf += chunk
            parts = re.split(rb"[\r\n\x08]+", buf)
            buf = parts.pop()
            for raw in parts:
                line = raw.decode("utf-8", "replace").strip()
                if not line:
                    continue
                m = _PERCENT_RE.match(line)
                if m:
                    pct = int(m.group(1))
                    rest = line[m.end():].strip()
                    rest = re.sub(r"^\d+\s*", "", rest).lstrip("+-U=. ").strip()
                    self.progress(start + span * pct / 100.0,
                                  (label + " — " if label else "") + (rest or f"{pct} %"))
                else:
                    output.append(line)
        if buf.strip():
            output.append(buf.decode("utf-8", "replace").strip())
        code = p.wait()
        text = "\n".join(output)
        if self._cancel.is_set():
            raise Cancelled()
        if code not in (0, 1):  # 1 = avertissement non fatal chez 7-Zip
            raise_for_7z(text, code)
        if text:
            self.log.append(text)
        return text


def raise_for_7z(text: str, code: int):
    low = text.lower()
    if "wrong password" in low or "can not open encrypted" in low or \
            "cannot open encrypted" in low or "data error in encrypted" in low:
        raise PasswordRequired(tr("Mot de passe manquant ou incorrect"), text, code)
    if "unsupported method" in low and not rar_codec():
        from ..features import install_line
        raise ToolError(tr("7-Zip n'a pas le décodeur RAR (retiré du paquet 7zip d'Ubuntu et de Debian pour "
                           "des raisons de licence). Installez-le avec :") + "\n\n" + install_line("7zip-rar"),
                        text, code)
    lines = [l.strip() for l in text.splitlines() if l.strip()]
    # les récapitulatifs (« Sub items Errors: 1 », « Archives with Errors: 1 », « ERRORS: ») ne disent
    # rien : on garde la première vraie ligne d'erreur
    summary = re.compile(r"^((sub items |archives with )?errors?:?\s*\d*|warnings?:?\s*\d*)$", re.I)
    real = []
    for i, l in enumerate(lines):
        if "ERROR:" in l or re.match(r"^error:$", l, re.I):
            rest = re.sub(r"^.*?ERROR:\s*", "", l, flags=re.I)
            if not rest and i + 1 < len(lines) and not summary.match(lines[i + 1]):
                rest = lines[i + 1]          # « System ERROR: » / « Error: » puis la raison à la ligne suivante
            if rest:
                real.append(rest)
    others = [l for l in lines if ("error" in l.lower() or "erreur" in l.lower()) and not summary.match(l)]
    plain = [l for l in lines if not summary.match(l)]
    msg = (real[0] if real else others[0] if others else plain[-1] if plain else
           (lines[-1] if lines else tr("code {0}").format(code)))
    raise ToolError(msg.strip(), text, code)


def run_capture(argv: list[str], timeout: Optional[float] = None, input_bytes=None) -> subprocess.CompletedProcess:
    return subprocess.run(argv, capture_output=True, timeout=timeout,
                          input=input_bytes, stdin=None if input_bytes is not None else subprocess.DEVNULL)


def all_read(fin, size: int, done: int):
    """fin est lu jusqu'au bout, done octets ; il en annonçait size en l'ouvrant. Un support en panne dit parfois « c'est fini »
    au milieu, sans erreur : la copie tronquée passait pour bonne, et l'original partait (rapport de Codex). Raccourci
    entre-temps, il en a moins à rendre ; rallongé (journal), il n'est pas en faute ; /sys annonce toujours 4096."""
    if done < min(size, os.fstat(fin.fileno()).st_size) and fsinfo.fs_type(fin.name) not in ("sysfs", "configfs"):
        raise OSError(errno.EIO, tr("copie incomplète (taille différente de l'original)"))


def blocks(fin, size: int = 1 << 20):
    """Tout le contenu d'un fichier ouvert, bloc par bloc ; OSError s'il s'arrête en route (`all_read`). À employer partout où
    ce qu'on lit servira à remplacer un fichier, à en supprimer un, ou à dire que deux sont pareils."""
    total, done = os.fstat(fin.fileno()).st_size, 0
    while data := fin.read(size):
        done += len(data)
        yield data
    all_read(fin, total, done)


def whole(fin) -> bytes:
    """`blocks`, d'un coup : un document de 1000 octets, lu jusqu'à 300, était réécrit avec ces 300-là (rapport de Codex)."""
    return b"".join(blocks(fin))


def relay(job: Job, src, dst, total: int, weight=(0.0, 1.0), label: str = "",
          block: int = 1 << 20) -> int:
    """Copie un flux en mettant à jour la progression ; renvoie le nombre d'octets. Un fichier est lu jusqu'au bout, ou c'est
    une erreur."""
    done, seen = 0, os.fstat(src.fileno())
    last = 0.0
    start, span = weight
    while True:
        job.check_cancel()
        data = src.read(block)
        if not data:
            break
        dst.write(data)
        done += len(data)
        now = time.monotonic()
        if now - last > 0.1:
            last = now
            frac = done / total if total else 0.0
            job.progress(start + span * min(frac, 1.0),
                         f"{label}{human_size(done)}" + (f" / {human_size(total)}" if total else ""))
    if stat.S_ISREG(seen.st_mode):
        all_read(src, seen.st_size, done)
    return done


def human_size(n: Optional[float]) -> str:
    if n is None:
        return ""
    # Unités décimales (1 Ko = 1000 octets), comme Nautilus et g_format_size
    n = float(n)
    units = (tr("o"), tr("Ko"), tr("Mo"), tr("Go"), tr("To"))
    for i, unit in enumerate(units):
        if abs(n) < 1000 or i == len(units) - 1:
            if i == 0:
                return f"{int(n)} {unit}"
            return f"{decimal(n)} {unit}"
        n /= 1000
    return f"{decimal(n)} {units[-1]}"
