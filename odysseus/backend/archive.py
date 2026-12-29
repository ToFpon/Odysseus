"""Opérations sur les archives : lister, créer, extraire, tester, modifier, convertir."""

from __future__ import annotations

import contextlib
import glob
import hashlib
import os
import re
import shutil
import signal
import stat
import subprocess
import tarfile
import tempfile
import threading
import time
import zlib
from collections import Counter
from dataclasses import dataclass, field, replace
from datetime import datetime
from typing import Callable, Iterable, NamedTuple, Optional

from . import formats, fsinfo
from ..i18n import ntr, tr
from .engine import (Cancelled, Job, Original, PasswordRequired, ToolError, blocks as read_blocks, raise_for_7z, relay,
                     settle_date, normal_mode, sevenzip_path, sfx_module, quote_cmd)

SEVENZ_PROGRESS = ["-bsp1", "-bso0", "-bse1", "-y"]


def _7z() -> str:
    exe = sevenzip_path()
    if not exe:
        raise ToolError(tr("7-Zip est introuvable (installez le paquet 7zip ou p7zip-full)"))
    return exe


def _pw_args(password: Optional[str]) -> list[str]:
    # « -p » vide empêche 7-Zip de demander le mot de passe sur l'entrée standard
    # (lecture, test, extraction).
    return ["-p" + (password or "")]


def _pw_update(password: Optional[str]) -> list[str]:
    # En modification, « -p » vide provoquerait une invite : on ne le passe que s'il est connu.
    return ["-p" + password] if password else []


# ---------------------------------------------------------------------------
# Modèle
# ---------------------------------------------------------------------------

@dataclass
class Entry:
    path: str
    is_dir: bool = False
    size: Optional[int] = None
    packed: Optional[int] = None
    modified: Optional[datetime] = None
    encrypted: bool = False
    crc: str = ""
    sha1: str = ""             # WIM
    link: str = ""             # cible d'un lien, quand le sommaire la dit
    same: str = ""             # RAR : ce fichier est celui-là, sous un autre nom
    stream: bool = False       # flux de données de Windows, rangé à côté d'un fichier
    method: str = ""
    attributes: str = ""
    implicit: bool = False     # dossier déduit d'un chemin, absent de l'archive

    @property
    def name(self) -> str:
        return self.path.rstrip("/").rsplit("/", 1)[-1]

    @property
    def parent(self) -> str:
        p = self.path.rstrip("/")
        return p.rsplit("/", 1)[0] if "/" in p else ""


@dataclass
class ArchiveListing:
    path: str
    entries: list[Entry]
    info: dict = field(default_factory=dict)
    kind: str = "7z"

    def __post_init__(self):
        self._children: dict[str, list[Entry]] = {}
        self._by_path: dict[str, Entry] = {}
        # « \ » = séparateur des archives faites sous Windows (zip, rar…) ; dans un tar, c'est un caractère du
        # nom (« a\b.txt » est un nom Linux valide) : converti, il devenait un faux dossier qu'on ne pouvait
        # ni extraire ni supprimer (audit 2026)
        windows = not (self.kind == "tar-stream" or str(self.info.get("Type", "")).lower() == "tar")
        for e in self.entries:
            e.path = (e.path.replace("\\", "/") if windows else e.path).strip("/")
            self._by_path[e.path] = e
        # dossiers implicites
        for e in list(self.entries):
            parent = e.parent
            while parent and parent != "." and parent not in self._by_path:
                d = Entry(parent, is_dir=True, implicit=True)
                self._by_path[parent] = d
                self.entries.append(d)
                parent = d.parent
        # « tar -cf x.tar . » : tout commence par « ./ ». Le « . » n'est pas montré comme un dossier
        # (on ne pouvait ni l'extraire ni le glisser) ; ses éléments gardent leur chemin réel pour 7-Zip.
        self.entries = [e for e in self.entries if e.path != "."]
        for e in self.entries:
            if e.path:
                parent = e.parent
                self._children.setdefault("" if parent == "." else parent, []).append(e)

    def children(self, folder: str) -> list[Entry]:
        folder = folder.strip("/")
        # « . » (tar fait avec « tar -cf x.tar . ») est la racine : « Remonter » depuis « ./dossier »
        # y arrive, qui doit montrer le contenu de l'archive et pas une page vide
        return list(self._children.get("" if folder == "." else folder, []))

    def get(self, path: str) -> Optional[Entry]:
        return self._by_path.get(path.strip("/"))

    def walk(self, folder: str):
        for e in self.children(folder):
            yield e
            if e.is_dir:
                yield from self.walk(e.path)

    def top_level(self) -> list[Entry]:
        return self.children("")

    @property
    def total_size(self) -> int:
        return sum(e.size or 0 for e in self.entries if not e.is_dir)

    @property
    def file_count(self) -> int:
        return sum(1 for e in self.entries if not e.is_dir)

    @property
    def dir_count(self) -> int:
        return sum(1 for e in self.entries if e.is_dir)

    @property
    def encrypted(self) -> bool:
        return any(e.encrypted for e in self.entries) or \
            self.info.get("Encrypted", "-") == "+"


def _parse_int(v: str) -> Optional[int]:
    try:
        return int(v)
    except (TypeError, ValueError):
        return None


def _parse_date(v: str) -> Optional[datetime]:
    v = (v or "").strip()
    if not v:
        return None
    for fmt in ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(v[:26] if "." in v else v, fmt)
        except ValueError:
            continue
    return None


def _parse_block(text: str) -> dict:
    d = {}
    for line in text.split("\n"):               # pas splitlines : « a\rb » ou « a\x85b » n'est qu'un nom
        if " = " in line:
            k, v = line.split(" = ", 1)
            # valeur gardée telle quelle : « Path =   lead.txt » est bien « ··lead.txt » (strip donnait
            # un nom introuvable à l'extraction, au glisser, à la suppression)
            d[k.strip()] = v
        elif line.endswith(" ="):
            d[line[:-2].strip()] = ""
    return d


def parse_slt(text: str, default_name: str = "contenu") -> tuple[dict, list[Entry]]:
    header, sep, body = text.partition("\n----------\n")
    if not sep:
        raise_for_7z(text, 2)
    info = {}
    if "\n--\n" in header:
        info = _parse_block(header.split("\n--\n", 1)[1])
    entries = []
    for block in body.split("\n\n"):
        d = _parse_block(block)
        if "Path" not in d:
            # flux xz/bz2 : 7-Zip ne donne pas de nom à l'unique élément
            if "Size" not in d and "Packed Size" not in d:
                continue
            d["Path"] = default_name
        attrs = d.get("Attributes", "") or d.get("Mode", "")
        is_dir = d.get("Folder") == "+" or attrs.startswith("D") or attrs.startswith("d")
        entries.append(Entry(
            path=d["Path"],
            is_dir=is_dir,
            size=_parse_int(d.get("Size")),
            packed=_parse_int(d.get("Packed Size")),
            modified=_parse_date(d.get("Modified", "")),
            encrypted=d.get("Encrypted") == "+",
            crc=d.get("CRC", ""),
            sha1=d.get("SHA-1", ""),
            link=d.get("Symbolic Link", ""),
            same=d.get("Hard Link", "") or d.get("Copy Link", ""),
            stream=d.get("Alternate Stream") == "+",
            method=d.get("Method", ""),
            attributes=attrs,
        ))
    return info, entries


# ---------------------------------------------------------------------------
# Pipelines (décompression de flux)
# ---------------------------------------------------------------------------

def _decompress_cmd(stream: str) -> list[str]:
    fast = formats.parallel_tool(stream)
    if fast:
        return [fast[0]] + fast[2]
    if stream == "bz2" and sevenzip_path():
        # sans lbzip2 : le décodeur bzip2 de 7-Zip est multicœur (mesuré 3× plus rapide que bzip2)
        return [sevenzip_path(), "x", "-tbzip2", "-si", "-so", "-bd"]
    prog, _, dargs = formats.STREAM_TOOLS[stream]
    exe = shutil.which(prog)
    if not exe:
        raise ToolError(tr('Le programme « {prog} » est nécessaire pour ce format').format(prog=prog))
    return [exe] + dargs


def _compress_cmd(stream: str, level: Optional[int]) -> list[str]:
    fast = formats.parallel_tool(stream)
    if fast:
        exe, cargs = fast[0], fast[1]
    else:
        prog, cargs, _ = formats.STREAM_TOOLS[stream]
        exe = shutil.which(prog)
        if not exe:
            raise ToolError(tr('Le programme « {prog} » est nécessaire pour ce format').format(prog=prog))
    argv = [exe] + list(cargs)
    if level is not None:
        lo, hi = formats.STREAM_LEVELS.get(stream, (1, 9))
        level = max(lo, min(hi, level))
        if stream == "br":
            argv += ["-q", str(level)]
        elif stream == "zst" and level > 19:
            argv += ["--ultra", f"-{level}"]
        else:
            argv.append(f"-{level}")
    return argv


def _compress(job: Job, src, comp: subprocess.Popen, total: int):
    """Envoie src au compresseur. S'il s'arrête en route (disque plein), c'est lui qui dit pourquoi : « Broken pipe »
    n'apprenait rien à personne."""
    try:
        relay(job, src, comp.stdin, total, label=tr("Compression") + " ")
    except BrokenPipeError:
        src.close()                              # tar, lui, s'arrête alors aussi
    finally:
        with contextlib.suppress(BrokenPipeError):
            comp.stdin.close()
    cerr = comp.stderr.read().decode("utf-8", "replace")
    if comp.wait():
        job.check_cancel()
        raise ToolError("compression : " + cerr.strip()[-300:], cerr, comp.returncode)


def _feed(job: Job, path: str, proc_stdin, weight, label, errors: list):
    try:
        total = os.path.getsize(path)
        with open(path, "rb") as src:
            relay(job, src, proc_stdin, total, weight, label)
    except BrokenPipeError:
        pass
    except Exception as e:  # remonté au thread principal
        errors.append(e)
    finally:
        try:
            proc_stdin.close()
        except Exception:
            pass


def _run_decompress_into(job: Job, archive: str, stream: str, consumer_argv: list[str],
                         label: str, capture=True, consumer_stdout=None, weight=(0.0, 1.0)) -> str:
    """fichier -> décompresseur -> consommateur (7z -si ou fichier)."""
    dec = job.popen(_decompress_cmd(stream), stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE)
    errors: list = []
    feeder = threading.Thread(target=_feed, args=(job, archive, dec.stdin, weight, label, errors),
                              daemon=True)
    feeder.start()
    if consumer_argv:
        out = subprocess.PIPE if capture else (consumer_stdout or subprocess.DEVNULL)
        cons = job.popen(consumer_argv, stdin=dec.stdout, stdout=out, stderr=subprocess.STDOUT)
        dec.stdout.close()
        text = cons.communicate()[0] if capture else b""
        code = cons.returncode
    else:
        shutil.copyfileobj(dec.stdout, consumer_stdout, 1 << 20)
        text, code = b"", 0
    dec_err = dec.stderr.read()
    dec.wait()
    feeder.join()
    job.check_cancel()
    if errors:
        raise errors[0]
    # 7-Zip s'est arrêté (disque plein) : sa raison, pas celle du décompresseur, qui n'a plus personne à qui parler
    if dec.returncode and (code in (0, 1) or dec.returncode != -signal.SIGPIPE):
        raise ToolError(tr("Décompression impossible : ") + dec_err.decode("utf-8", "replace").strip()[-300:],
                        dec_err.decode("utf-8", "replace"), dec.returncode)
    # surrogateescape : un nom non UTF-8 garde ses octets (« caf\\xe9.txt » devenait « caf�.txt », introuvable
    # ensuite pour 7-Zip) ; l'affichage passe par shown()
    text = (text or b"").decode("utf-8", "surrogateescape")
    if code not in (0, 1):
        raise_for_7z(text, code)
    return text


# ---------------------------------------------------------------------------
# Lister
# ---------------------------------------------------------------------------

def list_archive(path: str, password: Optional[str] = None, job: Optional[Job] = None) -> ArchiveListing:
    # Traducteurs : nom de l'opération en cours : lecture du contenu d'une archive (pas la lecture d'un média)
    job = job or Job(tr("Lecture"), lambda j: None)
    det = formats.detect(path)
    if det.kind == "tar-stream":
        text = _run_decompress_into(job, path, det.stream, [_7z(), "l", "-slt", "-si", "-ttar"],
                                    "Lecture ")
        info, entries = parse_slt(text)
        info["Type"] = f"tar.{det.stream}"
        info["Physical Size"] = str(os.path.getsize(path))
        return ArchiveListing(path, entries, info, "tar-stream")
    if det.kind == "stream":
        size = os.path.getsize(path)
        e = Entry(det.inner_name or "contenu", size=None, packed=size,
                  modified=datetime.fromtimestamp(os.path.getmtime(path)))
        return ArchiveListing(path, [e], {"Type": det.stream, "Physical Size": str(size)}, "stream")
    argv = [_7z(), "l", "-slt", "-sccUTF-8", "-spd"] + _pw_args(password) + ["--", path]
    job.commands.append(quote_cmd(argv))
    proc = subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL)
    text = proc.stdout.decode("utf-8", "surrogateescape") + proc.stderr.decode("utf-8", "replace")
    if proc.returncode not in (0, 1):
        raise_for_7z(text, proc.returncode)
    info, entries = parse_slt(text, det.base_name or "contenu")
    if "Errors" in text and "Can not open encrypted" in text:
        raise PasswordRequired(tr("Mot de passe requis"), text)
    return ArchiveListing(path, entries, info, "7z")


def needs_password(path: str) -> bool:
    """Vrai si l'archive (7z/zip…) a des noms chiffrés ou un contenu chiffré."""
    try:
        listing = list_archive(path)
    except PasswordRequired:
        return True
    except ToolError:
        return False
    return listing.encrypted


# ---------------------------------------------------------------------------
# Créer
# ---------------------------------------------------------------------------

@dataclass
class CreateOptions:
    fmt: str = "7z"
    level: int = 5
    method: str = ""
    solid: bool = True
    threads: int = 0                 # 0 = automatique
    password: str = ""
    encrypt_names: bool = False
    zip_aes: bool = True
    volume_size: str = ""            # ex. « 100m », « 4480m »
    sfx: bool = False
    delete_after: bool = False
    excludes: list = field(default_factory=list)
    update_mode: str = "new"         # new (« nom (2) » si l'archive existe), add, update, sync, fresh
    dictionary: str = ""             # ex. « 64m »
    extra_args: str = ""             # options 7-Zip libres (utilisateurs avancés)


def total_size(paths: list[str]) -> int:
    total = 0
    for p in paths:
        if fsinfo.is_real_folder(p):
            for root, _dirs, files in fsinfo.walk(p):
                for f in files:
                    try:
                        total += os.lstat(os.path.join(root, f)).st_size
                    except OSError:
                        pass
        else:
            try:
                total += os.lstat(p).st_size
            except OSError:
                pass
    return total


def default_output(sources: list[str], fmt_key: str, sfx: bool = False) -> str:
    fmt = formats.FORMATS_BY_KEY[fmt_key]
    first = os.path.abspath(sources[0])
    parent = os.path.dirname(first)
    if len(sources) == 1:
        base = os.path.basename(first.rstrip("/"))
        if os.path.isfile(first) and fmt.multi:
            base = os.path.splitext(base)[0] or base
    else:
        base = os.path.basename(parent) or "archive"
    if sfx:
        return os.path.join(parent, base + ".run")
    return os.path.join(parent, f"{base}.{fmt.ext}")


def build_7z_create(sources: list[str], out: str, o: CreateOptions) -> list[str]:
    fmt = formats.FORMATS_BY_KEY[o.fmt]
    cmd = {"new": "a", "add": "a", "update": "u", "sync": "u", "fresh": "u"}.get(o.update_mode, "a")
    argv = [_7z(), cmd, "-t" + fmt.sevenz_type]
    if o.update_mode == "sync":
        argv.append("-uq0")      # supprime de l'archive ce qui n'existe plus sur disque
    elif o.update_mode == "fresh":
        argv.append("-ur0")      # ne met à jour que les fichiers déjà présents
    # liens symboliques stockés comme liens, dans TOUS les formats : suivis, un lien « up -> .. » ou vers / faisait archiver le disque
    # entier, en boucle ; et un TAR, un WIM emportaient le document privé que l'un d'eux visait (rapport de Codex)
    argv.append("-snl")
    if fmt.key in ("7z", "zip"):
        argv.append(f"-mx={o.level}")
    if o.method and fmt.methods:
        if fmt.key == "7z":
            argv.append(f"-m0={o.method}")
        elif fmt.key == "zip":
            argv.append(f"-mm={o.method}")
    if o.dictionary and fmt.key == "7z" and (o.method or "LZMA2").upper().startswith("LZMA"):
        argv.append(f"-md={o.dictionary}")
    if fmt.key == "7z":
        argv.append("-ms=on" if o.solid else "-ms=off")
    if fmt.key in ("7z", "zip"):
        argv.append(f"-mmt={o.threads}" if o.threads else "-mmt=on")
    if o.password and fmt.encrypt:
        argv.append("-p" + o.password)
        if fmt.key == "7z" and o.encrypt_names:
            argv.append("-mhe=on")
        if fmt.key == "zip":
            argv.append("-mem=AES256" if o.zip_aes else "-mem=ZipCrypto")
    if o.volume_size and fmt.volumes:
        from .tools import parse_size
        argv.append(f"-v{parse_size(o.volume_size)}b")   # 7-Zip refuse « 1.5g »
    if o.sfx and fmt.sfx:
        mod = sfx_module()
        if not mod:
            raise ToolError(tr("Module auto-extractible (7zCon.sfx) introuvable"))
        argv.append("-sfx" + mod)
    # « supprimer après » : jamais -sdel. 7-Zip supprimait les sources dès l'archive écrite, avant
    # qu'elle soit posée sous son vrai nom ; Odysseus tué entre les deux : sources perdues, archive
    # restée sous un nom caché. Les sources sont retirées par create(), une fois l'archive en place.
    for pat in o.excludes:
        pat = pat.strip()
        if pat:
            argv.append("-xr!" + pat)
    if o.extra_args.strip():
        import shlex
        argv += shlex.split(o.extra_args)
    names = [os.path.abspath(s).rstrip("/") for s in sources]
    if any(c in name for name in names for c in "?*"):
        # « image?.txt » est un nom, pas un motif : il emportait aussi image1.txt (rapport de Codex). Pas « -spd », qui prend
        # aussi à la lettre les exclusions voulues (« *.log »)
        argv += ["-iw-!" + name for name in names]
        names = []
    return argv + ["-sccUTF-8", "-scsUTF-8"] + SEVENZ_PROGRESS + ["--", out] + names


def build_tar_create(sources: list[str], o: CreateOptions) -> tuple[list[str], list[str]]:
    stream = o.fmt.split(".", 1)[1]
    tar = [shutil.which("tar") or "tar", "-cf", "-"]
    for pat in o.excludes:
        if pat.strip():
            tar.append("--exclude=" + pat.strip())
    for s in sources:
        s = os.path.abspath(s).rstrip("/")
        # un nom qui commence par « - » serait une OPTION : « -v » absent de l'archive (puis supprimé par
        # « supprimer après »), « --checkpoint-action=exec=… » exécuté comme commande
        name = os.path.basename(s)
        tar += ["-C", os.path.dirname(s) or "/", "--add-file=" + name if name.startswith("-") else name]
    return tar, _compress_cmd(stream, o.level)


def describe_create(sources: list[str], out: str, o: CreateOptions) -> str:
    """Commande équivalente, affichée dans l'interface (comme PeaZip)."""
    fmt = formats.FORMATS_BY_KEY[o.fmt]
    try:
        if fmt.engine == "7z":
            return quote_cmd(build_7z_create(sources, out, o))
        if fmt.engine == "tar":
            tar, comp = build_tar_create(sources, o)
            return f"{quote_cmd(tar)} | {quote_cmd(comp)} > {quote_cmd([out])}"
        comp = _compress_cmd(fmt.key, o.level)
        return f"{quote_cmd(comp)} < {quote_cmd([sources[0]])} > {quote_cmd([out])}"
    except ToolError as e:
        return str(e)


def _source_state(st, firm):
    """firm : disque ordinaire. Partage réseau, clé : l'inode et le ctime y changent tout seuls ; la date d'un dossier y arrive
    parfois en retard (NFS récent), et ne dirait rien de plus : tout ce qu'il contient est relevé aussi."""
    if stat.S_ISDIR(st.st_mode) and not firm:
        return (st.st_dev, 0, st.st_mode, 0, 0, 0, 0)
    return (st.st_dev, st.st_ino if firm else 0, st.st_mode, st.st_size, st.st_mtime_ns, st.st_ctime_ns if firm else 0,
            st.st_nlink)


def _source_snapshot(job, sources):
    """Inventaire avant compression, sans suivre les liens. Si incomplet, garder les sources."""
    states = {}
    fsinfo.look_again()                  # 7-Zip vient peut-être de tout lire
    todo = [(os.path.abspath(s), fsinfo.trust(s) == "firm") for s in sources]
    try:
        while todo:
            job.check_cancel()
            path, firm = todo.pop()
            if path in states:
                continue
            fsinfo.ask_server(path)
            states[path] = _source_state(os.lstat(path), firm)
            if stat.S_ISDIR(states[path][2]):
                with os.scandir(path) as entries:
                    todo.extend((e.path, firm) for e in entries)
    except OSError:
        return None
    return states


def _remove_sources(sources, states, still=lambda: None):
    """Support sans corbeille. Ne retirer que les entrées inventoriées, jamais tout un dossier avec rmtree, ni un fichier où
    un programme peut encore écrire (`fsinfo.alone`). still : l'archive est-elle encore là, demandé avant chacune."""
    updated = {}

    def remove(path, name, fd=None):
        if path not in states:
            return
        expected = states[path]
        key = expected[:2] if firm else path
        expected = updated.get(key, expected)
        still()
        try:
            fsinfo.ask_server(path)
            with fsinfo.alone(path, name, dir_fd=fd) if stat.S_ISREG(expected[2]) else contextlib.nullcontext(True) as free:
                current = _source_state(os.lstat(name, dir_fd=fd), firm)
                if stat.S_ISDIR(expected[2]):
                    # Retirer les enfants change les dates du dossier. Vérifier son identité.
                    if current[:2] == expected[:2]:
                        fsinfo.rmdir(path, name, dir_fd=fd)
                elif current == expected and free:
                    if current[-1] == 1:
                        os.remove(name, dir_fd=fd)
                        return
                    # Retirer un lien physique change ctime et nlink des autres noms. Relever
                    # ces changements sur le même inode, sans ouvrir son contenu ni suivre de lien.
                    handle = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=fd)
                    try:
                        if _source_state(os.fstat(handle), firm) != expected:
                            return
                        os.remove(name, dir_fd=fd)
                        after = _source_state(os.fstat(handle), firm)
                        if after[:5] == expected[:5] and after[-1] == expected[-1] - 1:
                            updated[key] = after
                    finally:
                        os.close(handle)
        except OSError:
            if fd is None and not stat.S_ISDIR(expected[2]):
                raise

    for source in sources:
        path, firm = os.path.abspath(source), fsinfo.trust(source) == "firm"
        if path in states and stat.S_ISDIR(states[path][2]):
            for root, dirs, files, fd in os.fwalk(path, topdown=False):
                for name in files + dirs:
                    remove(os.path.join(root, name), name, fd)
        remove(path, path)


def free_output(out: str, volumes: bool = False) -> str:
    """Nom de sortie libre : « nom (2).ext » si l'archive (ou son premier volume) existe déjà.
    Jamais d'écrasement ni de mise à jour silencieuse d'une archive existante (une sauvegarde…)."""
    from .fileops import split_ext
    from .tools import numbered
    folder, name = os.path.dirname(out) or ".", os.path.basename(out)
    folded = fsinfo.is_windows_like(folder + "/") or fsinfo.is_samba(folder + "/")

    def taken(n):
        # un vieux « nom.004 » suivrait nos trois volumes : pris pour l'un d'eux, il partait avec l'archive (rapport de Codex)
        p = os.path.join(folder, n)
        return os.path.lexists(p) or (volumes and bool(numbered(p, folded)))
    if not taken(name):
        return out
    base, ext = split_ext(name)
    n = 2
    while True:
        cand = f"{base} ({n}){ext}"
        if not taken(cand):
            return os.path.join(folder, cand)
        n += 1


_7Z_UNREADABLE = re.compile(r"^(.+?) : errno=\d+ : (.+)$")
_TAR_UNREADABLE = re.compile(r"^(?:\S*/)?tar: (.+?): Cannot (?:open|stat|read|readlink)[^:]*: (.+)$")


def unreadable_from_7z(text: str) -> list:
    """Fichiers sautés par 7-Zip (« WARNINGS for files: … errno=13 … »), dossiers illisibles et éléments disparus
    compris (« Scan WARNINGS for files and folders ») : [(chemin, raison)]."""
    out, inside = [], False
    for line in (text or "").splitlines():
        line = line.strip()
        if line.startswith(("WARNINGS for files", "Scan WARNINGS for files")):
            inside = True
            continue
        if inside:
            m = _7Z_UNREADABLE.match(line)
            if m:
                out.append((m.group(1), m.group(2)))
            elif line.startswith("---"):
                inside = False
    return out


def unreadable_from_tar(text: str) -> Optional[list]:
    """tar finit en échec (code 2) quand il n'a pas pu lire un fichier, mais l'archive contient
    tout le reste. [(chemin, raison)] si ce sont les seules erreurs, sinon None."""
    out = []
    for line in (text or "").splitlines():
        line = line.strip()
        if not line or re.match(r"^(?:\S*/)?tar: Exiting with failure status", line):
            continue
        m = _TAR_UNREADABLE.match(line)
        if not m:
            return None
        out.append((m.group(1), m.group(2)))
    return out


def _drain(pipe) -> Callable[[], str]:
    """Lit un tube dans son fil ; la fonction rendue attend la fin et donne le texte. Lu seulement à la fin, un tube
    plein (64 Ko : des centaines de fichiers illisibles ou de prises ignorées) bloquait tar et nous avec."""
    chunks: list = []

    def read():
        for block in iter(lambda: pipe.read1(65536), b""):
            chunks.append(block)
    thread = threading.Thread(target=read, daemon=True)
    thread.start()

    def text() -> str:
        thread.join()
        return b"".join(chunks).decode("utf-8", "replace")
    return text


def create(job: Job, sources: list[str], out: str, o: CreateOptions) -> str:
    fmt = formats.FORMATS_BY_KEY[o.fmt]
    if not sources:
        raise ToolError(tr("Aucun fichier à compresser"))
    names = [os.path.basename(os.path.abspath(s)) for s in sources]
    if len(set(names)) < len(names):
        # résultats de recherche : deux « notes.txt » de dossiers différents. tar les rangeait sous le même nom : un
        # seul revenait à l'extraction, et « supprimer après » effaçait les deux originaux
        raise ToolError(tr("Plusieurs éléments portent le même nom : {0}").format(
            ", ".join(sorted({n for n in names if names.count(n) > 1}))))
    os.makedirs(os.path.dirname(os.path.abspath(out)) or ".", exist_ok=True)
    states = None
    if o.delete_after and not _keep_sources_reason(sources, o, out):
        states = _source_snapshot(job, sources)
    if fmt.engine != "7z" or o.update_mode == "new":
        # tar.*, gz… ne savent pas mettre à jour ; en 7z / zip, « a » modifiait sans question
        # l'archive existante (une sauvegarde…) : on garde les deux, comme Nautilus
        out = free_output(out, volumes=bool(o.volume_size))
    from .fileops import WORK_DIR, discard, hidden_folder, laid, mark, place_new, placed, split_ext, still_laid, trail, work_dir, work_name
    folder = os.path.dirname(os.path.abspath(out))
    here = work_dir(folder, big=True) != folder       # partage : tout est fait ici, puis envoyé
    making, sending = (job.part(0, 0.5), job.part(0.5, 0.5)) if here else (job, job)
    testing = making
    if states is not None or fmt.engine == "7z" and o.volume_size:
        making, testing = making.part(0, 0.8), making.part(0.8, 0.2)

    def prove(files: list, states, known: bool = True):
        """Relue, elle rend tout ce qu'on lui a confié ; sinon les originaux restent."""
        if not known or not _whole(testing, files, o, sources, states):
            job.sources_doubt = tr("L'archive ne contient peut-être pas tout, tel quel : les originaux sont conservés.")

    def bench() -> str:
        """Où faire les volumes : écrits l'un après l'autre sous leurs vrais noms, le premier pouvait être échangé contre un
        autre fichier avant la fin du dernier."""
        return os.path.join(WORK_DIR if here else hidden_folder(out, "volumes"), os.path.basename(work_name(out, "archive", big=True)))

    def tidy(work: str):
        _drop(work)
        if o.volume_size and not here:
            discard(os.path.dirname(work))
    if fmt.engine == "7z":
        # nouvelle archive : écrite sous un nom temporaire puis posée sans écraser. Écrite sous son
        # nom final, une autre compression lancée en même temps vers ce nom y AJOUTAIT ses fichiers
        # (« a » met à jour une archive existante)
        fresh = o.update_mode == "new" or bool(o.volume_size) and free_output(out, True) == out
        target = out if not fresh else bench() if o.volume_size else work_name(out, "archive", big=True) + split_ext(out)[1]
        try:
            if not fresh and os.path.exists(target):          # mise à jour voulue d'une archive existante
                names = _added(sources, "", o.fmt)
                text = _edit(job, target, lambda real: build_7z_create(sources, real, o)[1:], tr("Compression"),
                             password=o.password, plan=lambda text: _updating(names, o, text))
                made = {out: mark(out)}
                if states is not None:
                    try:
                        prove([out], states)
                    except ToolError:        # ce qu'elle contenait déjà a peut-être un autre mot de passe
                        prove([out], states, known=False)
            else:
                text = making.run_tool(build_7z_create(sources, target, o), label=tr("Compression"))
                if unreadable_from_7z(text):
                    states = None            # il y manque quelque chose : rien ne partira, inutile de la relire
                if fresh and o.volume_size:
                    made = _send_volumes(sending, target, out, check=lambda volumes: prove(volumes, states))
                else:
                    was = mark(target)
                    if states is not None:
                        prove([target], states)
                        still_laid({target: was}, job)
                    if fresh:
                        out = place_new(target, out, sending)
                    made = {out: laid(was, out)}
                trail(job).new_items += [placed(p) for p in made]
        finally:
            if fresh:
                tidy(target)
        # 7-Zip saute un fichier illisible avec un simple avertissement (code 1) : on le dit
        job.skipped_files = getattr(job, "skipped_files", []) + unreadable_from_7z(text)
        _delete_sources_after(job, sources, o, out, states, made)
        return out

    tmp_out = work_name(out, "archive", big=True)   # jamais un « X.part » existant
    total = total_size(sources)
    try:
        if fmt.engine == "tar":
            tar_argv, comp_argv = build_tar_create(sources, o)
            with open(tmp_out, "wb") as fout:
                # messages en anglais (unreadable_from_tar les lit), noms en UTF-8
                tar = job.popen(tar_argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                env={**os.environ, "LC_ALL": "C.UTF-8", "LANGUAGE": ""})
                tar_errors = _drain(tar.stderr)
                comp = job.popen(comp_argv, stdin=subprocess.PIPE, stdout=fout, stderr=subprocess.PIPE)
                _compress(making, tar.stdout, comp, int(total * 1.02) + 10240)
                terr = tar_errors()
                tar.wait()
            job.check_cancel()
            if tar.returncode not in (0, 1):
                skipped = unreadable_from_tar(terr) if tar.returncode == 2 else None
                if not skipped:
                    raise ToolError("tar : " + terr.strip()[-300:], terr, tar.returncode)
                # comme en 7z / zip : l'archive est gardée, les fichiers illisibles sont signalés
                job.skipped_files = getattr(job, "skipped_files", []) + skipped
        else:  # flux d'un seul fichier
            src = sources[0]
            if os.path.islink(src):              # l'archive emportait le document visé, et « supprimer après », le lien
                raise ToolError(tr("« {0} » est un lien symbolique, que le format {1} ne sait pas garder ; utilisez TAR.GZ").format(
                    os.path.basename(src), fmt.label))
            if not os.path.isfile(src) or len(sources) > 1:
                raise ToolError(tr("Le format {0} ne compresse qu'un seul fichier ; utilisez TAR.* pour un dossier").format(fmt.label))
            with open(tmp_out, "wb") as fout, open(src, "rb") as fin:
                comp = job.popen(_compress_cmd(fmt.key, o.level), stdin=subprocess.PIPE,
                                 stdout=fout, stderr=subprocess.PIPE)
                _compress(making, fin, comp, total)
            job.check_cancel()
        proof = states if not getattr(job, "skipped_files", []) else None
        if o.volume_size:
            from .tools import split_file, parse_size
            work = bench()
            try:
                os.rename(tmp_out, work)
                arrived = {}
                split_file(making, work, parse_size(o.volume_size), made=arrived)
                # relue une fois découpée : un morceau abîmé avant son premier relevé passait (rapport de Codex)
                made = _send_volumes(sending, work, out, arrived, lambda volumes: proof is not None and prove(volumes, proof))
            except (Cancelled, ToolError):
                raise                    # annuler, archive abîmée : ni archive ni morceaux
            except BaseException:
                if not here:             # pas de place pour les morceaux : elle reste entière
                    with contextlib.suppress(OSError):
                        trail(job).new_items.append(placed(place_new(work, out)))
                raise
            finally:
                tidy(work)
        else:
            was = mark(tmp_out)
            if proof is not None:
                prove([tmp_out], proof)
                still_laid({tmp_out: was}, job)
            out = place_new(tmp_out, out, sending)      # nom pris entre-temps : « nom (2) », jamais d'écrasement
            made = {out: laid(was, out)}
    finally:
        _drop(tmp_out)
    trail(job).new_items += [placed(p) for p in made]
    _delete_sources_after(job, sources, o, out, states, made)
    return out


def _updating(names: dict, o: CreateOptions, text: str) -> _Plan:
    """Mise à jour voulue d'une archive par ces éléments (`_added`) : ce qu'elle a le droit de changer."""
    asked = not o.excludes and not o.extra_args.strip()
    whole = asked and o.update_mode != "fresh" and not unreadable_from_7z(text)
    return _Plan(lambda name: None if o.update_mode == "sync" or name in names else name, names if whole else (),
                 names, names, not asked or o.update_mode not in ("add", "new"))


def _drop(work: str):
    """Retire une sortie de travail (nom unique, à nous) ; volumes compris s'ils ont été faits ici pour un partage.
    Serveur débranché : elle y reste, et l'erreur à dire est celle d'avant."""
    from .fileops import WORK_DIR
    with contextlib.suppress(OSError):
        os.remove(work)
    if os.path.dirname(work) == WORK_DIR:
        for volume in glob.glob(glob.escape(work) + ".*"):
            os.remove(volume)


def _whole(job: Job, files: list, o: CreateOptions, sources: list, states: Optional[dict]) -> bool:
    """L'archive que l'on vient d'écrire (ses volumes, dans l'ordre) est-elle entière ? Rien d'autre ne dit qu'il en manque le dernier
    (rapport de Codex). states : les originaux partent ensuite (`_source_snapshot`), tout est donc relu et comparé ; None : le
    sommaire, qui est à la fin. Abîmée : ToolError. False : on ne peut pas l'affirmer."""
    bad = tr("L'archive produite est incomplète ou abîmée : rien n'a été supprimé")
    if states is not None:
        try:
            same = _same_inside(job, files, o, sources, states)
        except (tarfile.TarError, EOFError):
            same = False
        if same is False and _source_snapshot(job, sources) == states:       # sinon c'est l'original qui a changé, et on le dira
            raise ToolError(bad)
        return same is True
    argv = [_7z(), "l", "-spd"] + _pw_args(o.password) + ["-bsp1", "-bso1", "-bse1", "-y", "--", files[0]]
    try:
        _right_type(job.run_tool(argv, label=tr("Test")), o)
    except (ToolError, EOFError) as e:
        raise ToolError(bad, getattr(e, "output", ""), getattr(e, "code", 2)) from None
    return True


def _right_type(text: str, o: CreateOptions):
    """Sans extension, une archive illisible n'est pour 7-Zip qu'une pile de morceaux (« Type = Split »), et « tout va bien »."""
    if f"Type = {formats.FORMATS_BY_KEY[o.fmt].sevenz_type}" not in text.splitlines() or "Unexpected end of" in text:
        raise EOFError


def _read_all(job: Job, files: list):
    """Le contenu de ces fichiers, bout à bout."""
    done, total = 0, sum(os.stat(f).st_size for f in files) or 1
    for path in files:
        with fsinfo.reading(path) as f:
            for data in read_blocks(f):
                job.check_cancel()
                done += len(data)
                job.progress(done / total, tr("Test"))
                yield data


def _piped(job: Job, argv: list, files: list = ()):
    """Ce que ce programme en tire. EOFError s'il échoue."""
    errors: list = []
    proc = job.popen(argv, stdin=subprocess.PIPE if files else subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def feed():
        try:
            for data in _read_all(job, files):
                proc.stdin.write(data)
        except BrokenPipeError:
            pass
        except Exception as e:                   # remonté à qui lit
            errors.append(e)
        finally:
            with contextlib.suppress(OSError):
                proc.stdin.close()
    feeder = threading.Thread(target=feed, daemon=True)
    if files:
        feeder.start()
    try:
        with proc.stdout:
            yield from iter(lambda: proc.stdout.read(1 << 20), b"")
    finally:
        proc.wait()
        if files:
            feeder.join()
    if errors:
        raise errors[0]
    if proc.returncode:
        raise EOFError


class _Flow:
    """Une suite de blocs, à lire comme un fichier."""

    def __init__(self, job: Job, chunks):
        self.job, self.chunks, self.left, self.count = job, chunks, b"", 0

    def read(self, size: int) -> bytes:
        while len(self.left) < size and (data := next(self.chunks, b"")):
            self.job.check_cancel()
            self.left += data
        out, self.left = self.left[:size], self.left[size:]
        self.count += len(out)
        return out

    def part(self, size: int) -> Callable[[int], bytes]:
        """De quoi en lire les size octets suivants, pas un de plus."""
        def read(n: int) -> bytes:
            nonlocal size
            data = self.read(min(n, size))
            size -= len(data)
            return data
        return read

    def finish(self):
        """Jusqu'au bout : la somme de contrôle d'un GZ y est, et 7-Zip y dit s'il a échoué."""
        while self.read(1 << 20):
            pass


def _tar_items(job: Job, files: list, o: CreateOptions):
    """(nom, genre, ce qu'il contient : de quoi le lire, ou la cible d'un lien) de tout ce que contient un TAR."""
    stream = o.fmt[4:]
    flow = _Flow(job, _piped(job, _decompress_cmd(stream), files) if stream else _read_all(job, files))
    with tarfile.open(fileobj=flow, mode="r|", bufsize=1 << 20, encoding="utf-8", errors="surrogateescape") as tar:
        for m in tar:
            tar.members = []                     # cent mille fichiers n'ont pas à tenir en mémoire
            if m.isreg():
                yield m.name, "fichier", tar.extractfile(m).read
            elif m.issym():
                yield m.name, "lien", lambda _n, target=m.linkname: os.fsencode(target)
            elif m.islnk():
                yield m.name, "autre nom", m.linkname
            else:
                yield m.name, "dossier" if m.isdir() else "tube" if m.isfifo() else "spécial", None
    flow.finish()


def _kind(e: Entry) -> str:
    return "dossier" if e.is_dir else "lien" if e.attributes.split(" ")[-1][:1] == "l" else "fichier"


def _told(name: str) -> str:
    """Comme 7-Zip écrit ce nom."""
    return name.replace("\n", "_")


def _raw(name: str) -> str:
    return (name[2:] if name.startswith("./") else name).strip("/")


def _plain(name: str) -> str:
    return _told(_raw(name))


def _7z_items(job: Job, files: list, o: CreateOptions, tops: list):
    """De même, pour les éléments tops d'un 7z, ZIP ou WIM : son sommaire, puis tout son contenu, que 7-Zip rend dans le même
    ordre. Son propre test (« 7z t ») ne dit pas que c'est la bonne archive (rapport de Codex)."""
    common = ["-y", "-sccUTF-8", "-spd"] + _pw_args(o.password) + ["--", files[0]] + tops
    text = b"".join(_piped(job, [_7z(), "l", "-slt"] + common)).decode("utf-8", "surrogateescape")
    if o.fmt:
        _right_type(text, o)
    job.progress(None, tr("Test"))
    flow = _Flow(job, _piped(job, [_7z(), "x", "-so", "-bso0", "-bsp0"] + common))
    entries, due = parse_slt(text)[1], 0
    for e in entries:
        size = 1 << 62 if e.size is None and len(entries) == 1 else e.size or 0          # .Z, .lzma : il ne la dit pas
        read, due = flow.part(size), due + size
        yield e.path, _kind(e), read
        while read(1 << 20):                     # pas à nous, ou déjà jugé : au suivant
            pass
        if flow.count != due and size < 1 << 62:
            raise EOFError                       # le suivant serait lu de travers
    if flow.read(1):
        raise EOFError


def _same_inside(job: Job, files: list, o: CreateOptions, sources: list, states: dict) -> Optional[bool]:
    """L'archive, relue et comparée aux originaux, octet par octet, dans tous les formats. Un TAR n'a aucune somme de contrôle de son
    contenu ; un ZIP, un 7z en ont, mais une autre archive, tout aussi valide, passait pour la nôtre (rapports de Codex).
    None : un nom manque, ou n'est pas reconnu."""
    def same(read, path):
        done = 0
        with fsinfo.reading(path) as f:
            while True:
                data, ours = read(1 << 20), f.read(1 << 20)
                if data != ours:
                    return False
                if not data:                     # l'original lu à moitié, l'archive aussi : ils se donnaient raison (Codex)
                    return done == states[path][3]
                done += len(data)
    engine, tops = formats.FORMATS_BY_KEY[o.fmt].engine, {os.path.basename(p): p for p in map(os.path.abspath, sources)}
    if engine == "stream":
        return same(_Flow(job, _piped(job, _decompress_cmd(o.fmt), files)).read, os.path.abspath(sources[0]))
    tar = engine == "tar" or o.fmt == "tar"
    known, chosen = {}, set(tops.values())
    for path in states:
        top = path
        while top not in chosen:
            top = os.path.dirname(top)
        told = os.path.basename(top) + path[len(top):]
        told = told if tar else _told(told)
        known[told] = None if told in known else path            # deux du même nom : on ne saurait dire lequel
    due, kinds = set(states), {"fichier": stat.S_ISREG, "lien": stat.S_ISLNK, "dossier": stat.S_ISDIR, "tube": stat.S_ISFIFO,
                               "autre nom": stat.S_ISREG, "spécial": lambda mode: stat.S_ISCHR(mode) or stat.S_ISBLK(mode)}
    for name, kind, inside in _tar_items(job, files, o) if tar else _7z_items(job, files, o, list(tops)):
        path = known.get(name)
        if path is None or stat.S_ISSOCK(states[path][2]):
            continue                             # y était avant ; ou une prise, qui ne s'archive pas
        if path not in due:
            return None                          # deux fois : à l'extraction, laquelle vaut ?
        if not kinds[kind](states[path][2]) or kind == "fichier" and not same(inside, path) or \
                kind == "lien" and inside(1 << 20) != os.fsencode(os.readlink(path)) or \
                kind == "autre nom" and not ((known.get(inside) or path) not in due and os.path.samefile(path, known[inside])):
            # un lien physique mène à un fichier déjà lu : deux qui se renvoient l'un à l'autre ne contiennent rien (Codex)
            return False
        due.discard(path)
    return None if due else True


def _send_volumes(job: Job, work: str, out: str, made: Optional[dict] = None, check: Callable = lambda _volumes: None) -> dict:
    """Volumes tout faits (work.001…), posés sous le nom out : tous, ou aucun. {chemin : ce qu'il est (`laid`)}. made : ce qu'ils
    étaient, tous, dès qu'ils ont été écrits ; relevé à son tour seulement, le troisième avait pu changer pendant l'envoi du
    premier (rapport de Codex). check(volumes) : l'archive est-elle entière ?"""
    from .fileops import laid, mark, pose, still_laid, take_up
    from .tools import find_volumes, numbered
    volumes, sent = find_volumes(work + ".001"), {}
    made = made or {v: mark(v) for v in volumes}
    sizes = [seen[1] if seen[0] == "fichier" else -1 for seen in made.values()]
    if list(made) != volumes or any(size != sizes[0] for size in sizes[:-1]) or not 0 <= sizes[-1] <= sizes[0]:
        raise ToolError(tr("Il manque un volume : {0}").format(os.path.basename(out)))
    check(volumes)
    try:
        for i, volume in enumerate(volumes):
            name, was = out + volume[len(work):], made[volume]
            still_laid({volume: was}, job)
            pose(volume, name, job.part(i / len(volumes), 1 / len(volumes)))
            sent[name] = laid(was, name)
            job.progress((i + 1) / len(volumes), os.path.basename(name))
        if extra := set(numbered(out)) - set(sent):      # arrivé entre-temps : il passerait pour l'un des nôtres
            raise ToolError(tr("Le fichier existe déjà : {out}").format(out=sorted(extra)[0]))
        still_laid(sent, job)            # envoyer les autres a pris du temps, et il les faut tous
    except BaseException:
        take_up(sent)
        raise
    return sent


def _keep_sources_reason(sources: list[str], o: CreateOptions, out: str) -> str:
    """Pourquoi « supprimer après » ne doit rien supprimer (vide : on peut). Avant, le dossier
    entier partait même quand l'archive n'en contenait qu'une partie."""
    if o.excludes or o.extra_args.strip():
        return tr("Des exclusions ou des options 7-Zip étaient actives : l'archive ne contient peut-être "
                  "pas tout, les originaux sont conservés.")
    if o.update_mode == "fresh":
        return tr("« Rafraîchir » ne met à jour que les fichiers déjà présents dans l'archive : "
                  "les originaux sont conservés.")
    if o.update_mode in ("update", "sync"):
        return tr("Entre un fichier et sa version dans l'archive, cette mise à jour garde le plus récent : "
                  "les originaux sont conservés.")
    real_out = os.path.realpath(out)
    for s in sources:
        rs = os.path.realpath(s).rstrip("/")
        if not rs or (os.path.isdir(rs) and (real_out + "/").startswith(rs + "/")):
            return tr("L'archive a été enregistrée dans un dossier compressé : les originaux sont conservés.")
    return ""


def _delete_sources_after(job: Job, sources: list[str], o: CreateOptions, out: str, states, made: dict):
    """« Supprimer après » : seulement une fois l'archive posée sous son vrai nom ET écrite sur le disque (coupure de
    courant), et si elle contient TOUT. made : {ses fichiers : ce qu'ils étaient en arrivant (`laid`)}. Les originaux vont à la corbeille : Ctrl+Z les rend."""
    if not o.delete_after:
        return
    job.sources_kept, job.sources_kept_reason = True, _keep_sources_reason(sources, o, out) or getattr(job, "sources_doubt", "")
    if job.sources_kept_reason or getattr(job, "skipped_files", []):
        return                       # l'archive ne contient pas forcément tout : on ne supprime rien, et on le dit
    from . import fileops
    fileops.flush_to_disk(out)
    fileops.must_hold(made, job)
    job.check_cancel()
    if states is None or _source_snapshot(job, sources) != states:
        job.sources_kept_reason = tr("Impossible de confirmer que les sources sont inchangées. "
                                     "Les originaux sont conservés.")
        return
    fileops.still_laid(made, job)
    try:
        left = fileops.throw(job, [os.path.abspath(s) for s in sources])
    except OSError as e:             # dossier protégé : l'archive est bonne, lui reste
        job.sources_kept_reason = f"{os.path.basename(e.filename)} : {e.strerror}"
        return
    job.sources_kept = False

    def remove(still):
        done, places = fileops.trail(job), [(fileops.placed(s), None) for s in left]
        try:
            _remove_sources(left, states, still)
        finally:
            # un dossier a pu perdre une partie de son contenu
            done.thrown += [p for s, p in zip(left, places) if fsinfo.is_real_folder(s) or not os.path.lexists(s)]
            done.errors += [(s, tr("Modifié depuis : laissé tel quel")) for s in left if os.path.lexists(s)]
    if left:                         # partage réseau : supprimés pour de bon, l'archive en garde la seule copie
        fileops.for_good(job, made, remove, made)


def create_each(job: Job, sources: list[str], out_dir: str, o: CreateOptions) -> list[str]:
    """Une archive séparée par élément (option « chaque élément dans sa propre archive »)."""
    job.archive_warnings = []
    results = []
    n = len(sources)
    # un élément, puis le dossier où il est rangé (résultats de recherche) : supprimé le premier, celui-ci l'emportait
    for i, s in enumerate(sorted(sources, key=lambda s: -os.path.abspath(s).count("/"))):
        job.check_cancel()
        out = os.path.join(out_dir or os.path.dirname(os.path.abspath(s)),
                           os.path.basename(default_output([s], o.fmt, o.sfx)))
        sub = job.part(i / n, 1 / n, f"[{i + 1}/{n}] ")
        out = create(sub, [s], out, o)
        # Un lot peut mêler fichiers ignorés, originaux conservés et suppressions normales.
        skipped = getattr(sub, "skipped_files", [])
        kept = getattr(sub, "sources_kept", False)
        reason = getattr(sub, "sources_kept_reason", "")
        if skipped or kept or reason:
            job.archive_warnings.append((out, skipped, kept, reason))
        results.append(out)
    return results


# ---------------------------------------------------------------------------
# Extraire / tester
# ---------------------------------------------------------------------------

@dataclass
class ExtractOptions:
    dest: str = ""
    password: str = ""
    overwrite: str = "rename"        # overwrite, skip, rename, rename_existing, ask
    subfolder: str = "smart"         # never, always, smart
    keep_paths: bool = True
    files: list = field(default_factory=list)   # chemins internes à extraire
    open_after: bool = False
    delete_after: bool = False
    # « ask » : la question des copies (Remplacer / Fusionner / Garder les deux / Ignorer), posée par
    # l'interface. Reçoit un fileops.Conflict, rend (choix, pour tous) — appelée depuis le fil de la tâche.
    ask: Optional[Callable] = field(default=None, repr=False, compare=False)

OVERWRITE_FLAGS = {"overwrite": "-aoa", "skip": "-aos", "rename": "-aou", "rename_existing": "-aot"}


def resolve_destination(archive: str, o: ExtractOptions, listing: Optional[ArchiveListing] = None) -> str:
    dest = o.dest or os.path.dirname(os.path.abspath(archive))
    base = formats.detect(archive).base_name or "archive"
    if o.subfolder == "always":
        # un dossier NEUF : extraire dans un dossier existant du même nom mélangeait (ou, avec
        # « Remplacer », écrasait) ce qu'il contenait
        return _unique_path(os.path.join(dest, base))
    if o.subfolder == "smart" and not o.files:
        if listing is None:
            try:
                listing = list_archive(archive, o.password)
            except ToolError:
                return os.path.join(dest, base)
        top = listing.top_level()
        if len(top) == 1:      # un seul élément à la racine (dossier ou fichier) : pas de sous-dossier
            return dest
        return _unique_path(os.path.join(dest, base))
    return dest


def build_7z_extract(archive: str, dest: str, o: ExtractOptions, stdin_tar=False) -> list[str]:
    argv = [_7z(), "x" if o.keep_paths else "e"]
    if stdin_tar:
        argv += ["-si", "-ttar"]
    else:
        argv += _pw_args(o.password)
    argv += [OVERWRITE_FLAGS.get(o.overwrite, "-aou"), "-o" + dest, "-sccUTF-8"] + SEVENZ_PROGRESS
    # noms exacts : « *.txt » est un fichier, pas un motif ; et « sac?.zip » faisait extraire aussi sac1.zip
    argv += ["-spd", "--"] + ([] if stdin_tar else [archive]) + list(o.files)
    return argv


def describe_extract(archive: str, o: ExtractOptions) -> str:
    det = formats.detect(archive)
    dest = o.dest or os.path.dirname(os.path.abspath(archive))
    try:
        if det.kind == "tar-stream":
            return f"{quote_cmd(_decompress_cmd(det.stream))} < {quote_cmd([archive])} | " + \
                quote_cmd(build_7z_extract(archive, dest, o, stdin_tar=True))
        if det.kind == "stream":
            return f"{quote_cmd(_decompress_cmd(det.stream))} < {quote_cmd([archive])} > " + \
                quote_cmd([os.path.join(dest, det.inner_name)])
        return quote_cmd(build_7z_extract(archive, dest, o))
    except ToolError as e:
        return str(e)


def _place(src: str, dst: str) -> str:
    from .fileops import place_new
    return place_new(src, dst)


def _rename_new(src: str, dst: str):
    from .fileops import _rename_new as rn
    rn(src, dst)


def _unique_path(path: str) -> str:
    """« projet (2) », « notes (2).txt »… comme partout ailleurs (et comme Nautilus)."""
    if not os.path.lexists(path):
        return path
    from .fileops import unique_name
    folder = os.path.dirname(path) or "."
    return os.path.join(folder, unique_name(folder, os.path.basename(path), os.path.isdir(path)))


# « Dangerous link path » ou « Dangerous symbolic link path » (vu chez Tof : thème d'icônes FairyWren, liens de
# dossiers « symbolic/apps -> ../apps » refusés par 7-Zip 23.01 alors qu'ils restent dans l'archive). Depuis la 25.01
# (Debian 13, Ubuntu 26.04, Arch), « Dangerous link via another link » aussi : une chaîne toute simple, « libx.so ->
# libx.so.1 -> libx.so.1.0 ». Inconnu, ce refus faisait échouer toute l'extraction.
_DANGEROUS_LINK = re.compile(r"ERROR:\s*Dangerous (?:symbolic )?link (?:path|via another link) was ignored : (.+?) : (.*)$")
# un NAS de GVfs refuse les droits (sans conséquence : le fichier y est) et les liens, une clé FAT les liens, comme un NAS
# monté par fstab (errno 5, vrai noyau : une archive avec un seul lien ne s'y extrayait pas du tout)
_NO_RIGHTS = re.compile(r"ERROR:\s*Cannot set file attribute : errno=(?:38|95) ")
_NO_LINK = re.compile(r"ERROR:\s*Cannot create symbolic link : errno=(?:1|5|38|95) : .+? : .*/\.odysseus-[^/]+/(.+)$")
_OUR_FILE = re.compile(r"ERROR:.*?/\.odysseus-[^/]+/(.+)$", re.M)
_SUB_ERRORS = re.compile(r"^Sub items Errors:\s*(\d+)")


def skipped_links(err: ToolError) -> Optional[list]:
    """Si 7-Zip n'a fait QUE refuser des liens dangereux (cible hors du dossier d'extraction), tout
    le reste est extrait : renvoie [(lien, cible)]. Sinon None (vraie erreur). Support sans liens : cible vide."""
    links, harmless, other, counted = [], 0, False, None
    for line in (err.output or "").splitlines():
        line = line.strip()
        m = _DANGEROUS_LINK.search(line)
        if m:
            links.append((m.group(1), m.group(2)))
        elif m := _NO_LINK.search(line):
            links.append((m.group(1), ""))
        elif _NO_RIGHTS.search(line):
            harmless += 1
        elif "ERROR" in line:
            other = True
        n = _SUB_ERRORS.match(line)
        if n:
            counted = int(n.group(1))
    if not (links or harmless) or other or (counted is not None and counted != len(links) + harmless):
        return None
    return links


def _restore_absolute_links(out_dir: str, names) -> None:
    """7-Zip réécrit un lien absolu d'une archive tar (« zone -> /usr/share/zoneinfo ») en le faisant
    pointer DANS le dossier d'extraction (dans notre dossier temporaire caché pour l'extraction
    intelligente) : lien cassé au nom étrange. Une fois l'extraction finie — plus rien ne peut être
    écrit à travers —, on lui rend sa cible d'origine, comme tar ou Nautilus (File Roller)."""
    prefix = out_dir.rstrip("/") + "/"
    for name in names:
        top = os.path.join(out_dir, name)
        todo = [top] if os.path.islink(top) else []
        if fsinfo.is_real_folder(top):
            for root, _dirs, files in fsinfo.walk(top):
                todo += [os.path.join(root, n) for n in files if os.path.islink(os.path.join(root, n))]
        for link in todo:
            try:
                target = os.readlink(link)
                if target.startswith(prefix):
                    os.remove(link)
                    os.symlink("/" + target[len(prefix):], link)
            except OSError:
                pass


def _empty_file(path: str) -> bool:
    """Depuis la 25.01, 7-Zip laisse un fichier vide là où il a refusé un lien."""
    try:
        state = os.lstat(path)
    except OSError:
        return False
    return stat.S_ISREG(state.st_mode) and not state.st_size


def _meets_a_link(folder: str, target: str) -> bool:
    for part in target.split("/"):
        folder = os.path.join(folder, part)
        if os.path.islink(folder):
            return True
    return False


def _restore_inner_links(dest: str, links: list, flat: bool = False, ask: Callable = lambda names: {}) -> list:
    """Liens refusés par 7-Zip mais qui restent DANS l'extraction (« symbolic/apps -> ../apps », thèmes d'icônes) :
    recréés une fois tout extrait (plus rien ne peut être écrit à travers). Renvoie ceux qui restent refusés
    (cible absolue, cible qui sort du dossier, place déjà prise).
    Depuis la 25.01, il dit la cible d'un lien absolu sans son « / » : « usr/bin/x » peut être l'un ou l'autre. Un lien
    absolu n'est refusé qu'en croisant, depuis la racine de l'archive, un autre lien ; rien de tel : il est relatif.
    Sinon on ne devine pas, « ask » rend la vraie cible, lue dans l'archive. flat : sans les dossiers de l'archive."""
    root = os.path.realpath(dest)
    todo, left, doubtful = [], [], []

    def place(name):
        return os.path.join(dest, os.path.basename(name) if flat else os.path.normpath(name.lstrip("/")))

    for name, target in links:
        cuts = [(name, target)]
        while " : " in cuts[-1][1]:             # « : » dans un nom : seul le fichier vide dit où couper
            more, rest = cuts[-1][1].split(" : ", 1)
            cuts.append((f"{cuts[-1][0]} : {more}", rest))
        recent = next((cut for cut in cuts if _empty_file(place(cut[0]))), None)
        name, target = recent or cuts[0]
        link = place(name)
        parent = os.path.realpath(os.path.dirname(link))
        if not os.path.isdir(parent) or not (parent + "/").startswith(root + "/") or not recent and len(cuts) > 1:
            left.append((name, target))
            continue
        if recent:
            os.remove(link)
        if recent and target.split("/")[0] not in (".", "..") and (
                ".." in target.split("/") or _meets_a_link(dest, target)):
            doubtful.append((name, target, link, parent))
        else:
            todo.append((name, target, link, parent, False))
    if doubtful:
        true = ask([name for name, *_ in doubtful])
        for name, target, link, parent in doubtful:
            if name in true:
                todo.append((name, true[name], link, parent, True))
            else:
                left.append((name, target))
    for name, target, link, parent, sure in todo:
        inside = os.path.normpath(os.path.join(parent, target)).startswith(root + "/")
        if target and (sure if target.startswith("/") else inside) and not os.path.lexists(link):
            try:
                os.symlink(target, link)
                continue
            except OSError:
                pass
        left.append((name, target))
    return left


def _true_targets(job: Job, archive: str, det, o: ExtractOptions, names: list, dest: str) -> dict:
    """Vraies cibles de ces liens : extraits seuls, dans un dossier vide où aucun autre ne les gêne, 7-Zip les pose."""
    from .fileops import _tmp_name, discard
    alone = _tmp_name(dest, "liens")
    os.mkdir(alone, 0o700)
    try:
        with contextlib.suppress(ToolError, OSError):
            _extract_raw(job, archive, det, replace(o, files=names, keep_paths=True, overwrite="overwrite"), alone)
        found = {}
        for name in names:
            with contextlib.suppress(OSError):
                target = os.readlink(os.path.join(alone, name))
                found[name] = target[len(alone):] if target.startswith(alone + "/") else target
        return found
    finally:
        discard(alone)


def _there(name: str) -> str:
    """Chemin d'un élément une fois sur une clé : « 10:30/a?.txt » y devient « 10_30/a_.txt », comme pour toute copie."""
    return "/".join(part and fsinfo.safe_name(part) for part in name.split("/"))


def _fits_here(archive: str, det, o: ExtractOptions) -> bool:
    """La place de tout extraire sur cet ordinateur ? Un .tar.xz ne dit pas ce qu'il contient sans être lu en entier :
    quatre fois sa taille."""
    from .fileops import own_work_dir
    if det.kind in ("tar-stream", "stream"):
        size = 4 * sum(os.path.getsize(v) for v in volume_set(archive))
    else:
        size = sum(e.size or 0 for e in list_archive(archive, o.password or None).entries)
    return size * 1.1 < shutil.disk_usage(own_work_dir()).free


def _extract_then_send(job: Job, archive: str, det, o: ExtractOptions, dest: str):
    """Partage de GVfs (NAS, WebDAV…) : 7-Zip travaille ici, nos copies envoient le tout. Par leur chemin FUSE, droits et
    liens étaient refusés ou bloquaient tout, et un fichier que le serveur refusait (quota, taille limitée) manquait sans
    un mot : « supprimer l'archive après » effaçait le seul exemplaire. Clé : nos copies y nettoient les noms."""
    from .fileops import _tmp_name, discard, own_work_dir, transfer
    here = _tmp_name(own_work_dir(), "extrait")
    os.mkdir(here, 0o700)
    try:
        step = job.part(0, 0.5)
        _extract_into(step, archive, det, o, here)
        links = getattr(step, "skipped_links", [])
        sent = transfer(job.part(0.5, 0.5), [os.path.join(here, n) for n in os.listdir(here)], dest, _both,
                        ours=True)
        for path, why in sent.errors:
            if not os.path.islink(path):
                raise ToolError(f"{os.path.basename(path)} : {why}")
            links.append((os.path.relpath(path, here), ""))
        if links:
            job.skipped_links = getattr(job, "skipped_links", []) + links
        _note_contents(job, archive, det, o, dest, sent.copies, here)        # tant qu'on a de quoi comparer
    finally:
        discard(here)


def _both(_conflict):
    return "rename", False               # dossier à nous, vide au départ : « a » et « A », un seul nom pour ce serveur


def _extract_into(job: Job, archive: str, det, o: ExtractOptions, dest: str):
    """dest : un dossier caché, à nous."""
    real = os.path.realpath(dest)
    # pas la place ici (une sauvegarde de 200 Go) : directement sur le NAS, qui répond, lui, à chaque écriture
    if fsinfo.is_gvfs(real) and (fsinfo.answers_late(real) or _fits_here(archive, det, o)):
        return _extract_then_send(job, archive, det, o, dest)
    before = set(os.listdir(dest)) if os.path.isdir(dest) else set()
    try:
        _extract_raw(job, archive, det, o, dest)
    except ToolError as e:
        links = skipped_links(e)
        if links is None and fsinfo.is_windows_like(real) and _fits_here(archive, det, o) and \
                any(_there(m[1]) != m[1] for m in _OUR_FILE.finditer(e.output)):
            # un seul nom interdit sur cette clé (« 10:30 »), et rien n'y était extrait
            from .fileops import discard
            for name in os.listdir(dest):
                discard(os.path.join(dest, name))
            return _extract_then_send(job, archive, det, o, dest)
        if links is None:
            # la vraie raison, pas les droits que le partage refuse sans conséquence
            raise_for_7z("\n".join(l for l in e.output.splitlines() if not _NO_RIGHTS.search(l)), e.code)
        # liens refusés par 7-Zip, tout le reste est là : ceux qui restent dans l'extraction sont recréés, les
        # autres signalés
        links = _restore_inner_links(dest, links, not o.keep_paths, lambda names: _true_targets(
            job.part(0.98, 0.02), archive, det, o, names, dest))
        if links:
            job.skipped_links = getattr(job, "skipped_links", []) + links
    if not o.keep_paths and det.kind != "stream":
        # « 7z e » recrée aussi les dossiers, vides : sans arborescence, il ne reste que les fichiers
        for name in set(os.listdir(dest)) - before:
            path = os.path.join(dest, name)
            if fsinfo.is_real_folder(path):
                try:
                    os.rmdir(path)
                except OSError:
                    pass
    if det.kind != "stream":
        _restore_absolute_links(dest, set(os.listdir(dest)) - before)


def _extract_raw(job: Job, archive: str, det, o: ExtractOptions, dest: str):
    # dest est notre dossier temporaire : un nom déjà pris y vient de l'archive ELLE-MÊME, le choix « déjà présents »
    # (rangement à destination) ne s'y applique pas. Sans arborescence, « a/n.txt » et « b/n.txt » : un seul
    # restait, puis « supprimer l'archive » effaçait l'autre. tar complété par « tar -r » : la dernière version vaut.
    if not o.keep_paths and o.overwrite in ("overwrite", "skip"):
        o = replace(o, overwrite="rename")
    elif o.overwrite == "skip":
        o = replace(o, overwrite="overwrite")
    if det.kind == "tar-stream":
        _run_decompress_into(job, archive, det.stream, build_7z_extract(archive, dest, o, stdin_tar=True),
                             tr("Extraction") + " ")
    elif det.kind == "stream":
        target = os.path.join(dest, det.inner_name or "contenu")
        if os.path.exists(target):
            if o.overwrite == "skip":
                return
            if o.overwrite == "rename":
                target = _unique_path(target)
            elif o.overwrite == "rename_existing":
                os.replace(target, _unique_path(target))
        from .fileops import _tmp_name
        part = _tmp_name(dest, "extrait")              # jamais un « X.part » existant
        try:
            with open(part, "wb") as fout:
                _run_decompress_into(job, archive, det.stream, [], tr("Extraction") + " ", consumer_stdout=fout)
            if o.overwrite == "overwrite" and os.path.lexists(target):
                os.replace(part, target)                # remplacer : choisi explicitement
            else:
                from .fileops import place_new
                place_new(part, target)
        finally:
            if os.path.exists(part):
                os.remove(part)
    else:
        text = job.run_tool(build_7z_extract(archive, dest, o), label=tr("Extraction"))
        job.shared["extra data"] = "data after the end of" in (text or "")


def _extract_smart(job: Job, archive: str, det, o: ExtractOptions, folder: bool = False) -> str:
    """« Dossier intelligent » en une seule passe, sans lister d'abord (pour un tar.bz2, lister
    oblige à tout décompresser une première fois : long, sans progression, sans annulation).
    Extraction dans un dossier temporaire caché à côté, puis rangement : un seul élément à la racine
    va à côté de l'archive, plusieurs vont dans un dossier au nom de l'archive. Une annulation ou
    une erreur ne laisse rien derrière elle."""
    from .fileops import hidden_folder
    parent = o.dest or os.path.dirname(os.path.abspath(archive))
    os.makedirs(parent, exist_ok=True)
    tmp = hidden_folder(os.path.join(parent, det.base_name or "archive"), "extract")
    try:
        _extract_into(job, archive, det, o, tmp)
        job.check_cancel()
        _note_contents(job, archive, det, o, tmp)
        entries = os.listdir(tmp)
        if len(entries) == 1 and not folder:
            final = _put(job, o, os.path.join(tmp, entries[0]), os.path.join(parent, entries[0]))
            return final if final and os.path.isdir(final) else parent
        normal_mode(tmp, is_dir=True)     # mkdtemp crée en 0700
        # déjà là : « Fusionner ? » si l'on demande, sinon un dossier NEUF. Y verser mélangeait (ou, avec « Remplacer »,
        # écrasait) ce qu'il contenait
        o = o if o.overwrite == "ask" else replace(o, overwrite="rename")
        return _put(job, o, tmp, os.path.join(parent, det.base_name or "archive")) or parent
    finally:
        if os.path.isdir(tmp):
            shutil.rmtree(tmp, ignore_errors=True)


def _contents(job: Job, path: str) -> dict:
    """{chemin sous path : état} de ce qu'on vient d'extraire. Hors d'un disque ordinaire : taille, date, début et
    fin du contenu (FAT : dates à 2 secondes près ; SMB, Linux 7.0 : réécrit d'ici, un fichier garde sa date
    une ou deux secondes, même redemandée au serveur)."""
    from .fileops import FOLDER, _marks, mark, snapshot
    if not fsinfo.is_gvfs(path):
        seen = snapshot(path)
        if fsinfo.trust(path) != "firm":
            for p, state in seen.items():
                job.check_cancel()
                if state[0] == "fichier":
                    with contextlib.suppress(PermissionError):           # extrait sans droit de lecture : taille et date
                        seen[p] = mark(path + p)
        return seen
    folders, files = fsinfo.tree(path)
    return {p[len(path):]: FOLDER for p in folders} | {p[len(path):]: s for p, s in _marks(job, files).items()}


def _note_contents(job: Job, archive: str, det, o: ExtractOptions, tmp: str, copies: Optional[dict] = None, here: str = ""):
    """« Supprimer l'archive après » : relève tout ce qui vient d'en sortir, avant de le ranger. copies : {fait ici (here) : envoyé là-bas},
    à comparer ; ce serveur-là ne dit que la taille, et mille X valaient mille A (rapport de Codex)."""
    from .fileops import mark
    if not o.delete_after or hasattr(job, "contents"):
        return
    seen, was = _contents(job, tmp), {}
    if copies is not None:
        was = {there[len(tmp):]: mark(here) for here, there in copies.items()}
    elif fsinfo.trust(tmp + "/") == "network" and not fsinfo.is_gvfs(tmp):
        was = seen
        for p, state in was.items():                     # sans quoi la date bouge encore, dans la seconde
            if state[0] == "fichier":
                settle_date(tmp + p)
        seen = _contents(job, tmp)
    for p, state in was.items():                         # seule la date a pu changer (rapport de Codex)
        now = seen.get(p, ("",))
        ends, sums = [[x for x in s if isinstance(x, bytes)] for s in (state, now)]      # d'un FTP, le début seulement
        if now[:2] != state[:2] or bool(ends) != bool(sums) or any(a != b for a, b in zip(ends, sums)):
            raise OSError(0, tr("Modifié depuis : laissé tel quel"), tmp + p)
    job.contents, job.settled = {tmp + p: state for p, state in seen.items()}, []
    if getattr(job, "skipped_links", []):
        return                                   # l'archive reste
    top = here or tmp
    sent = copies is None or all(p in copies for part in fsinfo.tree(top) for p in part if p != top)       # tout est parti là-bas
    if not sent or not _all_out(job, archive, det, o, top):
        job.archive_doubt = tr("Ce qui est sorti de l'archive n'est peut-être pas tout ce qu'elle contient.")


def _all_out(job: Job, archive: str, det, o: ExtractOptions, top: str) -> bool:
    """Ce qui est sorti est-il ce que l'archive contient ? Relevé après coup seulement, un fichier changé dès la fin de 7-Zip passait pour
    bon (piste de Codex). Fichiers et liens : comparés aux empreintes du sommaire (CRC, SHA-1) si tous en ont une, sinon au contenu
    relu (TAR, GZ, ZIP en AES, ISO…) ; dossiers : tous là. Sans se fier aux noms, que le support ou l'absence d'arborescence ont pu changer.
    Un seul fichier illisible, et l'on ne peut rien affirmer : il en couvrait un autre, abîmé (rapport de Codex)."""
    (folders, others), how, links = fsinfo.tree(top), "blake2b", {}
    try:
        if det.kind == "stream":
            items = [_Item("", "fichier", *_summed(_Flow(job, _piped(job, _decompress_cmd(det.stream), [archive])).read))]
        elif det.kind == "tar-stream":
            items = _last_ones(_tar_inventory(job, [archive], "tar." + det.stream))
        else:
            listing = list_archive(archive, o.password or None)
            entries = [e for e in listing.entries if not e.stream and not e.implicit]
            if listing.info.get("Type") == "tar":        # découpé aussi : 7-Zip y rend faux un fichier à trous (rapport de Codex)
                items = _last_ones(_tar_inventory(job, volume_set(archive)))
            elif any(e.size != 0 and not (e.crc or e.sha1) for e in entries if _kind(e) == "fichier"):
                read = _7z_items(job, [archive], CreateOptions(fmt="", password=o.password), [])
                items = [_Item(name, kind, *(_summed(inside) if kind == "fichier" else (0, inside(1 << 20).hex()))) for name, kind, inside in read]
            else:
                how = "sha1" if any(e.sha1 for e in entries) else "crc32"
                twin = {e.path: e for e in entries}
                items = [_Item(e.path, _kind(e), e.size or 0, (s.sha1 or s.crc).lower())
                         for e in entries for s in (twin.get(e.same, e),)]
            links = {e.path: os.fsencode(e.link).hex() for e in entries if e.link}
        names = {i.name for i in items}
        if len({_told(name) for name in names}) < len(names):
            return False                         # 7-Zip leur donne le même nom : on ne saurait dire lequel est sorti
        items = [i._replace(name=_told(i.name)) for i in items]
    except (tarfile.TarError, EOFError, ToolError):
        return False

    def summed(data: bytes) -> str:
        return f"{zlib.crc32(data):08x}" if how == "crc32" else hashlib.sha1(data).hexdigest()
    need, there, dirs, within = Counter(), Counter(), set(), set()
    for i in items:
        parts = [p for p in i.name.split("/") if p not in ("", ".", "..")]
        within.update("/".join(parts[:n]) for n in range(1, len(parts) + 1))
        if i.kind == "dossier" and parts:
            dirs.add("/".join(parts))
        elif i.kind == "fichier":
            need[i.size, i.sum if i.size else ""] += 1
        elif i.kind == "lien":
            need["lien", links.get(i.name, i.sum)] += 1
    found = {_told(p[len(top):].strip("/")) for p in folders} - {""}
    if o.keep_paths and len(dirs - found) > len(found - within):
        return False                             # il manque un dossier, vide peut-être ; renommé pour ce support, non
    for path in others:
        job.check_cancel()
        try:
            if os.path.islink(path):
                target = os.fsencode(_told(os.readlink(path)))
                there["lien", target.hex() if links or how == "blake2b" else summed(target)] += 1
                continue
            if not stat.S_ISREG(os.lstat(path).st_mode):
                continue
            size, crc, sha = 0, 0, hashlib.sha1() if how == "sha1" else hashlib.blake2b(digest_size=20)
            with fsinfo.reading(path) as f:
                for data in read_blocks(f):
                    size += len(data)
                    if how == "crc32":
                        crc = zlib.crc32(data, crc)
                    else:
                        sha.update(data)
        except OSError:
            return False
        there[size, "" if not size else f"{crc:08x}" if how == "crc32" else sha.hexdigest()] += 1
    return not need - there


def _last_ones(items: list) -> list:
    """TAR complété par « tar -r » : de deux du même nom, le dernier vaut."""
    return list({i.name: i for i in items}.values())


def _check_contents(job: Job) -> dict:
    """Tout ce qui est sorti de l'archive est encore là, tel quel. Seuls les dossiers étaient reconnus : un fichier retiré,
    vidé ou remplacé dedans pendant la mise sur le disque, et l'archive partait (rapport de Codex). Un ajout ne gêne pas.
    Rend {chemin : état}, pour `for_good`."""
    from .fileops import FOLDER, _marks
    within, left, seen = {src: [] for src, _final, _state in job.settled}, [], {}
    for p, state in job.contents.items():        # rangé sous celui qui l'a emporté : tout reparcourir pour chacun, 5 000 fichiers
        top = p                                  # à plat demandaient 25 millions de comparaisons (mesuré par Codex)
        while top not in within and top != os.path.dirname(top):
            top = os.path.dirname(top)
        if top in within:
            within[top].append((p, state))
        elif state[0] != "dossier":
            left.append(p)
    if left:
        raise OSError(0, tr("Modifié depuis : laissé tel quel"), min(left))
    trees = [fsinfo.tree(final) for _src, final, _state in job.settled if fsinfo.is_gvfs(final)]
    sent = _marks(job, [p for _folders, files in trees for p in files]) if trees else {}     # d'un coup : un seul regard par dossier
    sent |= {p: FOLDER for folders, _files in trees for p in folders}
    for src, final, posed in job.settled:
        job.check_cancel()
        gvfs = fsinfo.is_gvfs(final)
        now = {} if gvfs else _contents(job, final)
        for p, state in within[src]:
            path = final + p[len(src):]
            there = sent.get(path) if gvfs else now.get(p[len(src):])
            same = there == (posed if posed and p == src else state)
            if gvfs and there and p == src:      # certains serveurs, en le renommant, changent sa date
                same = (there[:2], there[3:]) == (state[:2], state[3:])
            if not same:
                raise OSError(0, tr("Modifié depuis : laissé tel quel"), path)
            seen[path] = there if there[0] != "dossier" else ("dossier", None)       # comme `_marks`
    return seen


def _still_here(job: Job, src: str, after: str = "") -> Optional[tuple]:
    """Fichier sorti de l'archive, sur un disque ordinaire, juste avant d'être rangé, puis (after) juste après : le renommer change
    son ctime, on relève donc le nouveau. Une réécriture à date remise ne se voyait plus (rapport de Codex)."""
    from .fileops import _state
    was = getattr(job, "contents", {}).get(src)
    if was is None or was[0] != "fichier" or fsinfo.is_gvfs(src) or fsinfo.trust(after or src) != "firm":
        return None
    now = _state(after or src, "firm")
    if after and now[:4] != was[:4] or not after and now != was:
        raise OSError(0, tr("Modifié depuis : laissé tel quel"), after or src)
    return now


_protect = threading.local()


def _protected(path: str) -> bool:
    """path est-il un volume de l'archive en cours d'extraction ? Une archive qui
    contient un élément de son propre nom (« data.zip » dans « data.zip ») la remplaçait, puis
    « supprimer après » effaçait la copie extraite : plus rien."""
    ids = getattr(_protect, "ids", None)
    if not ids:
        return False
    try:
        s = os.stat(path)
    except OSError:
        return False
    return fsinfo.identity(path, s) in ids


def extract(job: Job, archive: str, o: ExtractOptions) -> str:
    ids = set()
    originals = {}
    for v in volume_set(archive):
        if o.delete_after:
            originals[v] = Original.read(v)
        with contextlib.suppress(OSError):
            ids.add(fsinfo.identity(v, os.stat(v)))
    _protect.ids = ids
    vars(job).pop("contents", None)
    # le rangement est celui d'une copie : mêmes questions, l'ancien à la corbeille, de quoi tout annuler
    from .fileops import _Copier, folder_prefs, trail, trashed_uris
    copier = job.extract_copier = _Copier(job, o.ask or _both, 0, 0, False)
    copier.windows = fsinfo.is_windows_like((o.dest or os.path.dirname(os.path.abspath(archive))) + "/")
    try:
        return _extract(job, archive, o, originals)
    finally:
        _protect.ids = None
        job.kept_both = copier.errors
        done = trail(job)
        done.new_items += [place for _src, place in copier.roots]
        done.replaced += zip(copier.replaced, trashed_uris(job, copier.replaced + copier.twins, copier.since))
        folder_prefs.settle()


def _extract(job: Job, archive: str, o: ExtractOptions, originals: dict[str, Original]) -> str:
    from .fileops import hidden_folder
    det = formats.detect(archive)
    if job.extract_copier.windows:
        det = replace(det, base_name=_there(det.base_name), inner_name=_there(det.inner_name))
    if o.subfolder in ("smart", "always") and not o.files:
        dest = _extract_smart(job, archive, det, o, folder=o.subfolder == "always")
    else:
        # Extraction dans un dossier temporaire caché, puis rangement par nous-mêmes : 7-Zip, lui,
        # écrivait à travers un lien symbolique déjà présent à destination (« x » → dossier
        # extérieur : « x/f.txt » atterrissait dehors). Une annulation ne laisse rien derrière elle.
        dest = resolve_destination(archive, o)
        created = not os.path.isdir(dest)
        os.makedirs(dest, exist_ok=True)
        if created:
            job.extract_copier._made("", dest)       # pour Ctrl+Z : ce dossier entier
        tmp = hidden_folder(os.path.join(dest, det.base_name or "archive"), "extract")
        try:
            _extract_into(job, archive, det, o, tmp)
            job.check_cancel()
            _note_contents(job, archive, det, o, tmp)
            if o.files and o.keep_paths and det.kind != "stream":
                _put_chosen(job, o, tmp, dest)
            else:
                _merge_into(job, o, tmp, dest)
        except BaseException:
            shutil.rmtree(tmp, ignore_errors=True)
            if created:                  # échec (codec RAR absent, annulation…) : pas de dossier vide laissé
                with contextlib.suppress(OSError):
                    fsinfo.rmdir(dest)
                    job.extract_copier.roots.clear()
            raise
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
    if o.delete_after:
        if getattr(job, "extract_skipped", False) or getattr(job, "skipped_links", []) or getattr(job, "archive_doubt", False):
            job.archive_kept = True     # éléments ignorés ou liens que l'on n'a pas pu recréer
        else:
            from .fileops import busy, check_ours, flush_to_disk, for_good, must_hold, placed, throw, trail
            flush_to_disk(dest)          # le contenu extrait sur le disque AVANT de retirer l'archive
            must_hold((place for _src, place in job.extract_copier.roots), job)

            def unchanged():             # toute la série avant le premier retrait, même si seul le dernier a changé
                job.check_cancel()
                if volume_set(archive) != list(originals):
                    raise ToolError(tr("Modifié depuis : laissé tel quel"))
                for v, original in originals.items():
                    original.check(v)
                job.check_cancel()
            unchanged()
            mine = _own_volumes(archive, list(originals), o.password, job.shared.pop("extra data", False))
            if not mine:
                job.archive_kept, job.archive_doubt = True, tr("Un fichier numéroté, à côté, n'en fait peut-être pas partie.")
                return dest
            # APRÈS 7-Zip : pendant qu'il relisait la série, un document sorti pouvait disparaître (rapport de Codex)
            for _src, place in job.extract_copier.roots:         # encore là, et encore à nous
                os.lstat(place)
                check_ours(place)
            seen = _check_contents(job)
            unchanged()                  # tout ça a pris du temps
            # à la corbeille, d'où Ctrl+Z la sort ; toujours NOTRE archive (pas un élément extrait à sa place)
            left = throw(job, [v for v in mine if _protected(v)])

            def remove(still):
                for v in left:           # l'attente a pu être longue
                    originals[v].check(v)
                for v in left:
                    still()
                    with fsinfo.alone(v) as free:
                        originals[v].check(v)                    # les autres volumes ont pu être longs à partir
                        if not free:
                            raise busy()
                        trail(job).thrown.append((placed(v), None))
                        os.remove(v)
            if left:                     # partage réseau : supprimée
                for_good(job, [place for _src, place in job.extract_copier.roots], remove, seen)
    return dest


def _posed(job: Job, src: str, final: str) -> str:
    """src, extrait, est arrivé en final : noté pour Ctrl+Z, et pour une clé FAT, où « A » et « a » sont un seul nom."""
    job.extract_copier._made(src, final)
    if hasattr(job, "settled"):
        job.settled.append((src, final, _still_here(job, src, final)))
    job.extract_copier._created(final)
    return final


def _put(job: Job, o: ExtractOptions, src: str, final: str, merge: bool = False) -> Optional[str]:
    """Range src, extrait, en final. Déjà pris : selon « Fichiers déjà présents » ; « Demander » pose la question des
    copies (fenêtre d'archive, demande de Tof), chaque conflit d'un dossier fusionné à son tour. « Remplacer » : l'ancien
    part à la corbeille, comme pour une copie ; sans question, jamais tout un dossier à cause d'un fichier, et jamais
    l'archive elle-même. merge : sans question non plus, un dossier est versé dans celui du même nom. Un lien symbolique
    déjà là n'est jamais suivi, il est traité comme un fichier. Rend la place de src, None s'il est ignoré."""
    from .fileops import Conflict, _Busy, _Changed, _Taken, folder_prefs, placed, trail, vacant
    copier, again, (folder, name) = job.extract_copier, 0, os.path.split(final)
    for _attempt in range(4):
        if copier.windows:
            final = os.path.join(folder, copier._existing(final) or name)        # l'élément tel qu'il est nommé
        if not os.path.lexists(final):
            _still_here(job, src)
            try:
                _rename_new(src, final)
                return _posed(job, src, final)
            except FileExistsError:
                again = 0                # arrivé à l'instant (autre extraction) : traité comme existant
        src_dir, dst_dir = (fsinfo.is_real_folder(p) for p in (src, final))
        choice, there = "rename" if _protected(final) else o.overwrite, None
        if choice == "ask":
            job.check_cancel()
            try:
                choice, _me, there = copier.decide(Conflict(src, final, src_dir, dst_dir, again=again))
            except _Changed as e:
                again = e.args[1]
                continue
            except Cancelled:
                for _folder, message in copier.stopped:
                    raise ToolError(message) from None
                raise
        if src_dir and dst_dir and (choice == "merge" if o.overwrite == "ask" else merge):
            _merge_into(job, o, src, final)
            return final
        if choice == "skip":
            job.extract_skipped = True
            return None
        if choice == "rename_existing":
            old, aside = vacant(final, copier.homes), os.path.join(folder, copier._free_name(folder, name, dst_dir))
            aside = _place(final, aside)
            folder_prefs.moved(final, aside)
            trail(job).new_moves.append((old, placed(aside, copier.homes)))          # Ctrl+Z lui rend son nom
            copier._names.pop(folder, None)
            continue
        if choice == "rename" or choice == "overwrite" and dst_dir:
            break
        _still_here(job, src)
        try:
            copier.take_place(src, final, there=there)
            return _posed(job, src, final)
        except _Changed as e:            # avant _Taken, dont elle est un cas : la question dit pourquoi elle revient
            again = e.args[1]
        except _Taken:                   # un autre vient d'y arriver : à son tour
            again = 0
        except _Busy as e:               # un programme y écrit encore : les deux restent, et c'est dit
            copier.errors.append((final, e.strerror))
            break
    # gardés tous les deux ; changé quatre fois pendant la question aussi
    _still_here(job, src)
    return _posed(job, src, _place(src, os.path.join(folder, copier._free_name(folder, name, src_dir))))


def _put_chosen(job: Job, o: ExtractOptions, tmp: str, dest: str):
    """Éléments choisis dans l'archive : posés à destination SANS leur chemin dans l'archive
    (« projet/doc.txt » → « doc.txt »), comme un glisser hors de l'archive. 7-Zip les recréait
    avec leur chemin, donc dans le dossier source « projet » s'il existait à côté de l'archive."""
    seen = set()                         # « a/n.txt » et « b/n.txt » choisis ensemble : le second ne remplace pas
    for inner in (path.strip("/") for path in o.files):
        if job.extract_copier.windows and not fsinfo.exists(os.path.join(tmp, inner)):
            inner = _there(inner)
        src, name = os.path.join(tmp, inner), os.path.basename(inner)
        if not fsinfo.exists(src):
            job.extract_skipped = True           # choisi, et pas sorti : l'archive reste
        else:
            _put(job, replace(o, overwrite="rename") if name in seen else o, src, os.path.join(dest, name))
            seen.add(name)


def _merge_into(job: Job, o: ExtractOptions, src_dir: str, dest_dir: str):
    """Range le contenu extrait (src_dir) dans dest_dir."""
    for name in os.listdir(src_dir):
        _put(job, o, os.path.join(src_dir, name), os.path.join(dest_dir, name), merge=True)


def volume_set(archive: str) -> list[str]:
    """Tous les volumes d'une archive découpée, ou l'archive seule : .001 / .002…, RAR « .part1.rar »
    (et l'ancien .rar + .r00…), ZIP découpé .z01… + .zip. « Supprimer l'archive après » ne retirait que
    le premier volume des RAR et ZIP découpés."""
    def series(base, number, start):
        out, i = [], start           # base à part : « sac{tof} » n'est pas un gabarit (rapport de Codex)
        while fsinfo.exists(name := base + number.format(i)):
            out.append(name)
            i += 1
        return out
    if archive.endswith(".001"):
        return series(archive[:-4], ".{:03d}", 1) or [archive]
    m = re.match(r"(.*)\.part(\d+)\.rar$", archive, re.IGNORECASE)
    if m:
        width, ext = len(m.group(2)), archive[-4:]
        return series(m.group(1), ".part{:0%dd}" % width + ext, 1) or [archive]
    low = archive.lower()
    if low.endswith(".rar"):
        old = series(archive[:-4], ".r{:02d}", 0)
        return [archive] + old
    if low.endswith(".zip"):
        return series(archive[:-4], ".z{:02d}", 1) + [archive]
    return [archive]


def _own_volumes(archive: str, found: list, password: str, extra: bool) -> list:
    """Ceux de ces fichiers (`volume_set`) qui sont vraiment les volumes de cette archive, d'après 7-Zip, avant de les supprimer ;
    vide : on ne sait pas, rien ne part. Un vieux « sac.7z.004 » après trois volumes, un « sac.z01 » à côté d'un ZIP
    ordinaire partaient avec elle (rapport de Codex). extra : l'extraction a trouvé des données en trop."""
    if len(found) == 1:
        return found
    argv = [_7z(), "l", "-slt", "-sccUTF-8", "-spd"] + _pw_args(password) + ["--", archive]
    r = subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL)
    head, sep, _entries = r.stdout.decode("utf-8", "surrogateescape").partition("\n----------\n")
    if r.returncode not in (0, 1) or not sep:
        return []
    blocks = [_parse_block(b) for b in head.split("\n--\n")[1:]]
    if not archive.endswith(".001"):
        count = _parse_int(blocks[0].get("Volumes")) or 1
        rest = [v for v in found if v != archive]
        if count > len(found):
            return []
        return [archive] + rest[:count - 1] if re.search(r"\.part\d+\.rar$", archive, re.IGNORECASE) is None else found[:count]
    sizes = [os.stat(v).st_size for v in found]
    tail = max((_parse_int(b.get("Tail Size")) or 0 for b in blocks), default=0)
    extra = extra and not tail
    while tail and len(found) > 1 and tail >= sizes[-1]:         # tout entier après la fin de l'archive
        tail -= sizes.pop()
        found = found[:-1]
    while len(found) > 1 and not sizes[-1]:      # vide : aucun découpage n'en fait
        sizes.pop()
        found = found[:-1]
    if tail or extra or any(size != sizes[0] for size in sizes[:-1]) or sizes[-1] > sizes[0]:
        return []
    # Le dernier tombe juste après la fin d'une archive entière ? gzip et les siens les lisent bout à bout, tar ignore les zéros :
    # un volume qui commence comme le premier, ou un dernier plein de zéros, est peut-être à quelqu'un d'autre. Tout reste.
    heads = []
    for v in found:
        with fsinfo.reading(v) as f:
            heads.append(f.read(3))
            if v == found[-1] and len(found) > 1 and not any(heads[-1]) and not f.seek(0) and not any(map(any, read_blocks(f))):
                return []
    return [] if heads[0] in heads[1:] else found


def test(job: Job, archive: str, password: str = "") -> str:
    det = formats.detect(archive)
    if det.kind == "tar-stream":
        return _run_decompress_into(job, archive, det.stream,
                                    [_7z(), "t", "-si", "-ttar", "-bso1", "-bse1"], tr("Test") + " ")
    if det.kind == "stream":
        with open(os.devnull, "wb") as null:
            _run_decompress_into(job, archive, det.stream, [], tr("Test") + " ", consumer_stdout=null)
        return tr("Flux valide")
    argv = [_7z(), "t", "-spd"] + _pw_args(password) + ["-bsp1", "-bso1", "-bse1", "-y", "--", archive]
    return job.run_tool(argv, label=tr("Test"))


# ---------------------------------------------------------------------------
# Modifier une archive existante
# ---------------------------------------------------------------------------

def opened_from_archive(path: str) -> bool:
    """Archive ouverte depuis une autre archive (double-clic sur inner.zip dans outer.zip) : c'est une copie
    extraite dans un dossier temporaire (odysseus-view-*, odysseus-drag-*). La modifier ne touchait que cette
    copie, jamais réécrite dans l'archive d'origine, puis effacée — ajout « réussi », perdu (audit 2026)."""
    return any(part.startswith(("odysseus-view-", "odysseus-drag-"))
               for part in os.path.realpath(path).split(os.sep))


def modifiable(path: str) -> bool:
    """Format modifiable par 7-Zip ET vraie archive de l'utilisateur (pas une copie temporaire)."""
    return formats.is_modifiable(path) and not opened_from_archive(path)


_LOCKS: dict = {}
_LOCKS_GUARD = threading.Lock()


def _one_at_a_time(fn):
    """Une seule modification à la fois par archive (audit 2026) : chaque 7-Zip réécrit l'archive à partir de
    l'ancienne version et la dernière posée gagnait — deux ajouts rapprochés, l'un des deux perdu, les deux
    annoncés réussis. Les suivantes attendent leur tour."""
    import functools

    @functools.wraps(fn)
    def run(job, archive, *args, **kw):
        key = os.path.realpath(archive)
        with _LOCKS_GUARD:
            lock = _LOCKS.setdefault(key, threading.Lock())
        with lock:
            return fn(job, archive, *args, **kw)
    return run


def _stage_tree(src: str, dst: str):
    """Copie de préparation d'un élément à ajouter : liens durs pour les fichiers (rien n'est copié sur un même
    disque, sinon copie), liens symboliques RECRÉÉS tels quels (jamais suivis), dossiers recréés."""
    from .fileops import copy2
    if os.path.islink(src):
        os.symlink(os.readlink(src), dst)
    elif os.path.isdir(src):
        os.mkdir(dst)
        for name in os.listdir(src):
            _stage_tree(os.path.join(src, name), os.path.join(dst, name))
    else:
        try:
            os.link(src, dst)
        except OSError:
            copy2(src, dst)



class _Item(NamedTuple):
    """Ce que contient une archive sous un nom. sum : son empreinte, "" si rien ne la donne."""
    name: str
    kind: str
    size: int
    sum: str


def _summed(read: Callable[[int], bytes]) -> tuple[int, str]:
    size, sha = 0, hashlib.blake2b(digest_size=20)
    while data := read(1 << 20):
        size += len(data)
        sha.update(data)
    return size, sha.hexdigest()


def _tar_inventory(job: Job, files: list, fmt: str = "tar") -> list[_Item]:
    """Lu en entier : un TAR n'a pas d'empreintes. Un lien physique vaut ce à quoi il mène, "perdu" s'il ne mène plus à rien. Les
    noms sont les vrais : écrits comme 7-Zip, « image, retour à la ligne, 1 » passait pour « image_1 » (rapport de Codex)."""
    items: dict = {}
    out = []
    for name, kind, inside in _tar_items(job, files, CreateOptions(fmt=fmt)):
        name = _raw(name)
        if kind == "autre nom":
            items[name] = items.get(_raw(inside), _Item(name, kind, 0, "perdu"))._replace(name=name)
        else:
            items[name] = _Item(name, kind, *(_summed(inside) if kind == "fichier" else (0, inside(0).hex() if inside else "")))
        out.append(items[name])
    return out


def _inventory(job: Job, path: str, ext: str, password: str) -> list[_Item]:
    """Tout ce que contient cette archive (7z, ZIP, TAR ou WIM). ToolError si elle est illisible."""
    if ext == "tar":
        try:
            return _tar_inventory(job, [path])
        except (tarfile.TarError, EOFError) as e:
            raise ToolError(str(e)) from None
    done = subprocess.run([_7z(), "l", "-slt", "-y", "-sccUTF-8", "-spd"] + _pw_args(password) + ["--", path],
                          capture_output=True, stdin=subprocess.DEVNULL)
    text = done.stdout.decode("utf-8", "surrogateescape")
    if done.returncode not in (0, 1) or "\n----------\n" not in text and "Unexpected end" in text:
        raise ToolError(path, text, done.returncode)
    entries = parse_slt(text)[1] if "\n----------\n" in text else []        # vide
    items = [_Item(e.path, _kind(e), 0 if e.is_dir else e.size or 0, e.crc or e.sha1) for e in entries]
    if ext in ("7z", "zip") and password and any(e.encrypted and e.size and not i.sum for e, i in zip(entries, items)):        # AES : le ZIP ne la dit pas
        with contextlib.suppress(EOFError):      # d'autres mots de passe : la taille, faute de mieux
            sums = [_summed(read)[1] for _name, _k, read in
                    _7z_items(job, [path], CreateOptions(fmt=ext, password=password), [])]
            items = [i if i.sum or not i.size else i._replace(sum=s) for i, s in zip(items, sums)]
    return items


def _broken(job: Job, path: str, password: str) -> set:
    """Les éléments que 7-Zip ne sait pas relire (abîmés, ou d'un autre mot de passe) ; "" : l'archive elle-même."""
    try:
        job.run_tool([_7z(), "t", "-spd", "-sccUTF-8"] + _pw_args(password) + ["-bsp1", "-bso1", "-bse1", "-y", "--", path],
                     label=tr("Test"))
        return set()
    except ToolError as e:
        return {line.partition(" : ")[2] for line in (e.output or "").splitlines() if line.startswith("ERROR")} or {""}


class _Plan(NamedTuple):
    """Ce qu'une modification a le droit de changer. place(nom) : où se trouve ensuite ce qui était là, tel quel ; None : remplacé,
    ou retiré. due : les noms qui doivent y être ; still : ceux qui doivent y être encore, s'ils y étaient. fresh : {nom : (chemin,
    état)} (`_added`) de ce qu'on y a mis ; older : ou l'ancien, resté."""
    place: Callable[[str], Optional[str]] = lambda name: name
    due: Iterable[str] = ()
    still: Iterable[str] = ()
    fresh: dict = {}
    older: bool = False


def _is_that(job: Job, item: _Item, path: str, ext: str) -> bool:
    """Cet élément de l'archive est-il celui-ci ? D'après l'empreinte de l'inventaire ; sans elle (ZIP en AES à plusieurs mots de
    passe), la taille, faute de mieux."""
    s = os.lstat(path)
    if stat.S_ISDIR(s.st_mode):
        return item.kind == "dossier"
    if stat.S_ISLNK(s.st_mode):
        target = os.fsencode(os.readlink(path))
        sums = {target.hex(), f"{zlib.crc32(target):08x}", hashlib.sha1(target).hexdigest(), hashlib.blake2b(target, digest_size=20).hexdigest()}
        return item.kind == "lien" and (not item.sum or item.sum.lower() in sums)
    if item.kind != "fichier":
        return False
    size, crc, sha = 0, 0, hashlib.sha1() if ext == "wim" else hashlib.blake2b(digest_size=20)
    with fsinfo.reading(path) as f:
        for data in read_blocks(f):
            job.check_cancel()
            size, crc = size + len(data), zlib.crc32(data, crc)
            sha.update(data)
    return size == item.size and (not size or not item.sum or
                                  item.sum.lower() == (f"{crc:08x}" if len(item.sum) == 8 else sha.hexdigest()))


def _check_edit(job: Job, old: list, new: str, ext: str, password: str, plan: _Plan, before: str):
    """La nouvelle archive contient-elle tout ce que l'ancienne (before, dont old est l'inventaire) contenait, et ce qu'on y a mis ?
    Elle va prendre sa place, peut-être celle du seul exemplaire d'un document (rapports de Codex). ToolError sinon."""
    bad = ToolError(tr("La nouvelle archive est incomplète ou abîmée : l'ancienne est conservée telle quelle"))
    try:
        items = _inventory(job.part(0, 0.5), new, ext, password)
    except ToolError:
        raise bad from None
    have, blind = Counter(items), Counter(i._replace(sum="") for i in items)
    there = {i.name: i for i in items}           # de deux du même nom, le dernier vaut
    was = {}
    need = Counter()
    for i in old:
        was.setdefault(i.name, []).append(i)
        if (name := plan.place(i.name)) is not None:
            need[i._replace(name=name)] += 1
        elif i.name in plan.still and i.name not in there:
            raise bad                            # il devait être remplacé, et ne l'est pas
    if any(n > (have if i.sum else blind)[i] for i, n in need.items()) or any(name not in there for name in plan.due):
        raise bad
    for name, (path, state) in plan.fresh.items():
        item = there.get(name)
        if item is None or plan.older and any(i[1:] == item[1:] for i in was.get(name, ())):
            continue
        with contextlib.suppress(OSError):
            if _is_that(job, item, path, ext):
                continue
        if _look(path) == state:
            raise bad                            # une archive valide, mais avec autre chose à la place (rapport de Codex)
        if name in was:                          # écrit pendant qu'on le rangeait, et l'ancienne version partirait
            raise OSError(0, tr("Modifié depuis : laissé tel quel"), path)
    if items and ext != "tar" and (broken := _broken(job.part(0.5, 0.5), new, password)):
        if broken - {plan.place(name) for name in _broken(job.part(0.5, 0.5), before, password)}:       # l'étaient-ils déjà ?
            raise bad


def _look(path: str) -> Optional[tuple]:
    try:
        s = os.lstat(path)
        return stat.S_IFMT(s.st_mode), s.st_size, s.st_mtime_ns
    except OSError:
        return None


def _added(files: list, inner: str = "", ext: str = "") -> dict:
    """{nom dans l'archive : (chemin, état)} de tout ce que l'on y ajoute, relevé avant."""
    out: dict = {}

    def note(path, name):
        state = _look(path)
        if state is not None and state[0] in (stat.S_IFREG, stat.S_IFDIR, stat.S_IFLNK):
            out[name if ext == "tar" else _told(name)] = path, state
    for f in (os.path.abspath(f) for f in files):
        top = os.path.join(inner, os.path.basename(f))
        note(f, top)
        if fsinfo.is_real_folder(f):
            for folder, dirs, names in fsinfo.walk(f):
                for n in dirs + names:
                    note(os.path.join(folder, n), top + os.path.join(folder, n)[len(f):])
    return out


def _edit(job: Job, archive: str, command: Callable[[str], list], label: str, cwd: Optional[str] = None, password: str = "",
          plan: Callable[[str], _Plan] = lambda _text: _Plan()) -> str:
    """Modification par 7-Zip, qui écrit la NOUVELLE archive à côté (-u-!) ; c'est nous qui l'échangeons avec l'ancienne.
    De lui-même il SUPPRIME l'ancienne, puis renomme la nouvelle : coupure de courant, serveur qui refuse, archive
    ouverte sur un autre PC (Samba), il ne restait rien sous ce nom.
    - ouverte par un lien, c'est la vraie archive qui change (sinon le lien devenait une copie modifiée et la
      vraie archive restait telle quelle) ;
    - droits d'origine gardés, dès l'écriture (umask) : une archive privée devenait lisible par tous.
    command(chemin réel) rend les arguments ; un « -t » y est ajouté si le vrai nom n'a pas la même extension.
    plan(ce qu'a dit 7-Zip) : ce qui a pu changer ; tout le reste doit y être encore (`_check_edit`)."""
    from .fileops import _fsync_dir, hidden, mark, placed, still_laid, swap_in, trail
    original = Original.read(archive)
    real, folder = original.target, os.path.dirname(original.target)
    mode = stat.S_IMODE(os.stat(real).st_mode)
    ext = formats.split_archive_name(os.path.basename(archive))[1]

    def run(step: Job, path: str, new: str = "") -> str:
        # nom sans extension : 7-Zip en ajouterait une (« sauvegarde.zip », nouvelle archive) ; un point final l'évite
        argv = [_7z()] + command(path if "." in os.path.basename(path) else path + ".")
        if formats.split_archive_name(os.path.basename(path))[1] != ext and not any(a.startswith("-t") for a in argv[:3]):
            argv.insert(2, "-t" + ext)
        if new:
            what = next((a for a in argv[:4] if a.startswith("-u")), "-u")       # « -uq0 » : synchroniser
            argv = [a for a in argv[:4] if a != what] + argv[4:]
            argv[2:2] = ["-u-", f"{what}!{new}"]
        return step.run_tool(argv, cwd=cwd, label=label, umask=0o777 & ~mode)
    if fsinfo.answers_late(real):
        return _on_copy(job, archive, run, password, plan)         # WebDAV, FTP : un envoi refusé ne se saurait pas
    new = hidden(real, "archive") + ("." + ext if ext else "")
    try:
        text = run(job.part(0, 0.6), real, new)
        fsinfo.fsync(new)
        was = mark(new)
        old = _inventory(job.part(0.6, 0.2), real, ext.lower(), password)
        _check_edit(job.part(0.8, 0.2), old, new, ext.lower(), password, plan(text), real)
        still_laid({new: was}, job)
        swap_in(new, original, archive, job)
        trail(job).replaced.append((placed(real), None))      # Ctrl+Z le dira : l'ancienne n'est pas gardée
        _fsync_dir(folder)
        return text
    finally:
        _drop(new)


def _on_copy(job: Job, archive: str, change: Callable[[Job, str], str], password: str = "",
             plan: Callable[[str], _Plan] = lambda _text: _Plan()) -> str:
    """Modifie une copie de travail de l'archive (sa vraie cible, si c'est un lien), puis l'échange d'un coup avec elle :
    une coupure, un disque plein ou un serveur qui refuse laissent l'ancienne telle quelle."""
    from .fileops import _fsync_dir, mark, placed, still_laid, swap_in, trail, work_copy
    original = Original.read(archive)
    tmp = work_copy(original.target, "archive", job.part(0, 0.3))
    try:
        ext = formats.split_archive_name(os.path.basename(archive))[1].lower()
        old = _inventory(job.part(0.3, 0.1), tmp, ext, password)
        text = change(job.part(0.4, 0.1), tmp)
        fsinfo.fsync(tmp)
        was = mark(tmp)
        _check_edit(job.part(0.5, 0.1), old, tmp, ext, password, plan(text), original.target)
        still_laid({tmp: was}, job)
        swap_in(tmp, original, archive, job.part(0.6, 0.4))
        trail(job).replaced.append((placed(original.target), None))
        _fsync_dir(os.path.dirname(original.target))
        return text
    finally:
        _drop(tmp)


def _check_password(job: Job, archive: str, password: str):
    """Archive protégée : le mot de passe doit être le sien. Sans lui, 7-Zip range les nouveaux fichiers EN CLAIR à
    côté des autres ; avec un autre, il les chiffre avec celui-là, sans rien dire."""
    locked = [e for e in list_archive(archive, password or None).entries if e.encrypted and not e.is_dir]
    if not locked:
        return
    if not password:
        raise PasswordRequired(tr("Mot de passe requis"))
    smallest = min(locked, key=lambda e: e.size or 0)
    job.run_tool([_7z(), "t"] + _pw_args(password) + ["-sccUTF-8", "-spd", "--", os.path.realpath(archive),
                                                      smallest.path], label=tr("Ajout"))


@_one_at_a_time
def add_to_archive(job: Job, archive: str, files: list[str], inner_dir: str = "",
                   password: str = "", encrypt_names: bool = False) -> None:
    if not formats.is_modifiable(archive):
        raise ToolError(tr("Ce format ne peut pas être modifié ; convertissez-le d'abord (7Z, ZIP, TAR, WIM)"))
    names = [os.path.basename(f.rstrip("/")) for f in files]
    twice = sorted({n for n in names if names.count(n) > 1})
    if twice:
        # deux « notes.txt » venus de dossiers différents : l'archive ne peut en garder qu'un — et la préparation
        # écrivait le second PAR-DESSUS le premier, chez l'utilisateur (audit 2026)
        raise ToolError(tr("Plusieurs éléments portent le même nom : {0}").format(", ".join(twice)))
    _check_password(job, archive, password)
    extra = []
    if password:
        extra.append("-p" + password)
        if encrypt_names and archive.lower().endswith(".7z"):
            extra.append("-mhe=on")
    inner_dir, ext = inner_dir.strip("/"), formats.split_archive_name(os.path.basename(archive))[1].lower()
    if not inner_dir:
        # -snl : liens stockés comme liens, comme à la création — suivis, un « up -> .. » rangeait le dossier
        # parent (l'archive comprise) des dizaines de fois (audit 2026)
        # -spd : « image?.txt » ajoutait aussi son voisin image1.txt, par-dessus celui de l'archive (rapport de Codex)
        names = _added(files, "", ext)
        _edit(job, archive, lambda real: ["a"] + extra + ["-sccUTF-8", "-snl", "-spd"] + SEVENZ_PROGRESS +
              ["--", real] + [os.path.abspath(f).rstrip("/") for f in files], tr("Ajout"), password=password,
              plan=lambda text: _adding(names, text))
        return
    # 7-Zip n'a pas d'option « ajouter dans un sous-dossier » : on prépare l'arborescence, à côté de l'archive
    # (même disque : liens durs, rien n'est copié ; jamais dans /tmp, parfois en mémoire)
    from .fileops import workshop
    with workshop(os.path.realpath(archive), "stage") as tmp:
        stage = os.path.join(tmp, inner_dir)
        os.makedirs(stage, exist_ok=True)
        for f in files:
            _stage_tree(os.path.abspath(f.rstrip("/")), os.path.join(stage, os.path.basename(f.rstrip("/"))))
        top, names = inner_dir.split("/", 1)[0], _added(files, inner_dir, ext)
        _edit(job, archive, lambda real: ["a"] + extra + ["-sccUTF-8", "-snl", "-spd"] + SEVENZ_PROGRESS +
              ["--", real, top], tr("Ajout"), cwd=tmp, password=password,
              plan=lambda text: _adding(names, text))


def _adding(names: dict, text: str) -> _Plan:
    _report_unreadable(text)                     # AVANT l'échange : illisible, il emportait aussi l'ancien (rapport de Codex)
    return _Plan(lambda name: None if name in names else name, names, fresh=names)


def _report_unreadable(text: str):
    """7-Zip saute un fichier illisible avec un simple avertissement : l'ajout était annoncé réussi."""
    left = unreadable_from_7z(text)
    if left:
        raise ToolError(ntr("{0} fichier n'a pas pu être lu", "{0} fichiers n'ont pas pu être lus", len(left)).format(
            len(left)) + " : " + ", ".join(os.path.basename(p) for p, _why in left[:10]), text)


@_one_at_a_time
def delete_from_archive(job: Job, archive: str, paths: list[str], password: str = "") -> None:
    if not formats.is_modifiable(archive):
        raise ToolError(tr("Ce format ne peut pas être modifié"))
    if _dot_tar(archive, paths):
        _tar_delete(job, archive, paths)
    else:
        # -spd : noms exacts (supprimer le fichier « *.txt » supprimait aussi tous les .txt)
        _edit(job, archive, lambda real: ["d"] + _pw_update(password) + ["-sccUTF-8", "-spd"] + SEVENZ_PROGRESS +
              ["--", real] + list(paths), tr("Suppression"), password=password, plan=lambda _text: _without(paths))
    # 7-Zip peut répondre « OK » sans rien avoir supprimé : on relit l'archive plutôt qu'annoncer un succès
    try:
        left = list_archive(archive, password or None)
    except (ToolError, OSError):
        return
    kept = [p for p in paths if left.get(p.strip("/")) is not None]
    if kept:
        raise ToolError(tr("Non supprimé de l'archive : {0}").format(", ".join(os.path.basename(p.rstrip("/"))
                                                                              for p in kept)))


def _without(paths: list) -> _Plan:
    """Sans ces éléments, ni ce qu'ils contiennent."""
    gone = {_plain(p) for p in paths}
    return _Plan(lambda name: None if any(name[:i] in gone for i in range(1, len(name) + 1) if name[i:i + 1] in ("", "/")) else name)


def _dot_tar(archive: str, paths: list[str]) -> bool:
    """tar ordinaire fait avec « . » (tar -cf x.tar .) : 7-Zip retire le « ./ » des noms qu'on lui donne,
    ne trouve rien et répond « OK » ; GNU tar, lui, prend les noms exacts (sans jokers)."""
    return (archive.lower().endswith(".tar") and any(p.startswith("./") for p in paths)
            and shutil.which("tar") is not None)


def _tar_delete(job: Job, archive: str, paths: list[str]):
    """Suppression par GNU tar, sur une copie : tar --delete réécrit le fichier sur place, une coupure (disque
    plein, annulation) laisserait une archive à moitié écrite."""
    _on_copy(job, archive, lambda step, tmp: step.run_tool(
        ["tar", "--delete", "--no-wildcards", "-f", tmp, "--"] + list(paths), label=tr("Suppression")), plan=lambda _text: _without(paths))


@_one_at_a_time
def rename_in_archive(job: Job, archive: str, old: str, new: str, password: str = "") -> None:
    if not formats.is_modifiable(archive):
        raise ToolError(tr("Ce format ne peut pas être modifié"))
    was, now = _plain(old), _plain(new)
    _edit(job, archive, lambda real: ["rn"] + _pw_update(password) + ["-sccUTF-8", "-spd"] + SEVENZ_PROGRESS +
          ["--", real, old, new], tr("Renommage"), password=password, plan=lambda _text: _Plan(
              lambda name: now + name[len(was):] if name == was or name.startswith(was + "/") else name))


@_one_at_a_time
def new_folder_in_archive(job: Job, archive: str, inner_path: str, password: str = "") -> None:
    with tempfile.TemporaryDirectory(prefix="odysseus-") as tmp:
        os.makedirs(os.path.join(tmp, inner_path.strip("/")))
        top = inner_path.strip("/").split("/", 1)[0]
        _edit(job, archive, lambda real: ["a", "-spd"] + _pw_update(password) + SEVENZ_PROGRESS + ["--", real, top],
              tr("Nouveau dossier"), cwd=tmp, password=password, plan=lambda _text: _Plan(due=[_plain(inner_path)]))


def convert(job: Job, archive: str, out: str, o: CreateOptions, password: str = "") -> str:
    """Convertit une archive vers un autre format (extraction temporaire puis recompression)."""
    from .fileops import workshop
    with workshop(out, "conv") as tmp:
        step = job.part(0, 0.5, "1/2 ")
        step.shared = {}                     # rien à annuler là-dedans : ce dossier est à nous, et s'en va
        extract(step, archive, ExtractOptions(dest=tmp, password=password, subfolder="never", overwrite="overwrite"))
        items = [os.path.join(tmp, n) for n in sorted(os.listdir(tmp))]
        if not items:
            raise ToolError(tr("L'archive est vide"))
        o2 = CreateOptions(**{**o.__dict__, "delete_after": False})
        return create(job.part(0.5, 0.5, "2/2 "), items, out, o2)


def extract_to_temp(job: Job, archive: str, files: list[str], password: str = "",
                    parent: Optional[str] = None) -> str:
    """Extrait quelques éléments dans un dossier temporaire (aperçu / ouverture / glisser), sans leur
    chemin dans l'archive. parent : dossier où le créer (cache du glisser)."""
    tmp = tempfile.mkdtemp(prefix="odysseus-view-", dir=parent)
    extract(job, archive, ExtractOptions(dest=tmp, password=password, subfolder="never",
                                         overwrite="overwrite", files=files))
    return tmp


DRAG_PREFIX = "odysseus-drag-"


def drag_cache_root() -> str:
    """Cache des éléments glissés hors d'une archive (un par panneau)."""
    return tempfile.mkdtemp(prefix=DRAG_PREFIX)


def sweep_drag_caches(max_age: float = 12 * 3600):
    """Au démarrage : retire les caches de glisser anciens. Pas plus tôt : un fichier déposé dans
    Nautilus ou ailleurs peut encore être en cours de copie depuis le cache après la fermeture de
    l'archive."""
    base = tempfile.gettempdir()
    now = time.time()
    try:
        names = os.listdir(base)
    except OSError:
        return
    for n in names:
        p = os.path.join(base, n)
        try:
            # aussi les fichiers ouverts depuis une archive (double-clic) : rien ne les retirait, et
            # /tmp est en mémoire sous Debian 13 ; contenu déchiffré des archives à mot de passe
            if n.startswith((DRAG_PREFIX, "odysseus-view-")) and fsinfo.is_real_folder(p) \
                    and os.stat(p).st_uid == os.getuid() and now - os.path.getmtime(p) > max_age:
                shutil.rmtree(p, ignore_errors=True)
        except OSError:
            pass
