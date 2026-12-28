"""Outils annexes : sommes de contrôle, suppression sécurisée, découpage, doublons…"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import itertools
import os
import re
import secrets
import string
import subprocess
import zlib
from dataclasses import dataclass
from typing import Iterable, Optional

from . import fsinfo
from .engine import Cancelled, Job, Original, ToolError, all_read, blocks, human_size, sevenzip_path
from .fileops import busy, laid, mark, place_new, pose, still_laid, take_up, top_sources, work_dir, work_name
from ..i18n import tr

# ---------------------------------------------------------------------------
# Sommes de contrôle
# ---------------------------------------------------------------------------


class _CRC32:
    name = "crc32"

    def __init__(self):
        self.v = 0

    def update(self, b):
        self.v = zlib.crc32(b, self.v)

    def hexdigest(self):
        return f"{self.v & 0xFFFFFFFF:08x}"


class _Adler32(_CRC32):
    name = "adler32"

    def __init__(self):
        self.v = 1

    def update(self, b):
        self.v = zlib.adler32(b, self.v)


class _CRC64:
    """CRC-64/XZ (ECMA-182), identique à celui de 7-Zip et xz."""
    name = "crc64"
    _table = None

    def __init__(self):
        if _CRC64._table is None:
            poly = 0xC96C5795D7870F42
            t = []
            for i in range(256):
                c = i
                for _ in range(8):
                    c = (c >> 1) ^ poly if c & 1 else c >> 1
                t.append(c)
            _CRC64._table = t
        self.v = 0xFFFFFFFFFFFFFFFF

    def update(self, b):
        t, v = self._table, self.v
        for byte in b:
            v = t[(v ^ byte) & 0xFF] ^ (v >> 8)
        self.v = v

    def hexdigest(self):
        return f"{self.v ^ 0xFFFFFFFFFFFFFFFF:016x}"


HASH_ALGOS = {
    "CRC32": _CRC32,
    "CRC64": _CRC64,
    "Adler32": _Adler32,
    "MD5": lambda: hashlib.md5(),
    "SHA-1": lambda: hashlib.sha1(),
    "SHA-224": lambda: hashlib.sha224(),
    "SHA-256": lambda: hashlib.sha256(),
    "SHA-384": lambda: hashlib.sha384(),
    "SHA-512": lambda: hashlib.sha512(),
    "SHA3-256": lambda: hashlib.sha3_256(),
    "SHA3-512": lambda: hashlib.sha3_512(),
    "BLAKE2b": lambda: hashlib.blake2b(),
    "BLAKE2s": lambda: hashlib.blake2s(),
}

# Algorithmes lents en Python pur : désactivés par défaut.
SLOW_ALGOS = {"CRC64"}
DEFAULT_ALGOS = ["CRC32", "MD5", "SHA-256"]
HASH_FILE_EXT = {"MD5": "md5", "SHA-1": "sha1", "SHA-224": "sha224", "SHA-256": "sha256",
                 "SHA-384": "sha384", "SHA-512": "sha512", "SHA3-256": "sha3-256",
                 "SHA3-512": "sha3-512", "BLAKE2b": "b2", "BLAKE2s": "b2s", "CRC32": "sfv"}


def iter_files(paths: Iterable[str], complete: bool = False) -> list[str]:
    """complete : un dossier illisible est une erreur, au lieu d'être passé sous silence."""
    def unreadable(e):
        if complete:
            raise e
    out = []
    for p in paths:
        if fsinfo.is_real_folder(p):
            for root, dirs, files in fsinfo.walk(p, onerror=unreadable):
                dirs.sort()
                for f in sorted(files):
                    fp = os.path.join(root, f)
                    if not os.path.islink(fp) and os.path.isfile(fp):
                        out.append(fp)
        elif os.path.isfile(p):
            out.append(p)
    return out


def hash_files(job: Job, paths: list[str], algos: list[str]) -> list[dict]:
    files = iter_files(paths)
    total = sum(os.path.getsize(f) for f in files) or 1
    done = 0
    results = []
    for f in files:
        hs = {a: HASH_ALGOS[a]() for a in algos}
        size = os.path.getsize(f)
        with open(f, "rb") as fh:
            for b in blocks(fh):
                job.check_cancel()
                for h in hs.values():
                    h.update(b)
                done += len(b)
                job.progress(done / total, os.path.basename(f))
        results.append({"path": f, "size": size, **{a: h.hexdigest() for a, h in hs.items()}})
    return results


def hash_text(text: str, algo: str) -> str:
    h = HASH_ALGOS[algo]()
    h.update(text.encode("utf-8"))
    return h.hexdigest()


def format_hash_file(results: list[dict], algo: str, base_dir: str) -> str:
    lines = []
    for r in results:
        rel = os.path.relpath(r["path"], base_dir)
        if algo == "CRC32":
            lines.append(f"{rel} {r[algo].upper()}")
        else:
            lines.append(f"{r[algo]}  {rel}")
    return "\n".join(lines) + "\n"


_LINE_GNU = re.compile(r"^([0-9a-fA-F]{8,128})\s+\*?(.+)$")
_LINE_BSD = re.compile(r"^(\w[\w-]*)\s*\((.+)\)\s*=\s*([0-9a-fA-F]+)$")
_LINE_SFV = re.compile(r"^(.+)\s+([0-9a-fA-F]{8})$")
_LEN_TO_ALGO = {8: "CRC32", 32: "MD5", 40: "SHA-1", 56: "SHA-224", 64: "SHA-256",
                96: "SHA-384", 128: "SHA-512"}


def _guess_algo(checksum_file: str, digest: str) -> str:
    named = _algo_from_name(os.path.basename(checksum_file))
    if named and len(digest) in _DIGEST_CANDIDATES and named in _DIGEST_CANDIDATES[len(digest)]:
        return named
    ext = checksum_file.lower().rsplit(".", 1)[-1]
    for algo, e in HASH_FILE_EXT.items():
        if e == ext and algo in _DIGEST_CANDIDATES.get(len(digest), [algo]):
            return algo
    return _LEN_TO_ALGO.get(len(digest), "SHA-256")


def _algo_from_name(name: str) -> Optional[str]:
    """B2SUMS / b2sums.txt (Arch Linux) → BLAKE2b, SHA512SUMS → SHA-512, SHA3-256SUMS → SHA3-256."""
    m = _CHECKSUM_NAME.match(name)
    if not m:
        return None
    k = m.group(1).upper()
    if k in ("B2", "BLAKE2B", "BLAKE2"):
        return "BLAKE2b"
    if k.startswith("SHA3-"):
        return k.replace("SHA3-", "SHA3-")
    if k.startswith("SHA") and k[3:].isdigit():
        return "SHA-" + ("1" if k[3:] == "1" else k[3:])
    return {"MD5": "MD5", "SHA": "SHA-1"}.get(k)


def _unescape_gnu(name: str) -> str:
    r"""Nom « échappé » de sha256sum (ligne commençant par « \ ») : \\ → \, \n → retour à la ligne."""
    out, i = [], 0
    while i < len(name):
        c = name[i]
        if c == "\\" and i + 1 < len(name):
            nxt = name[i + 1]
            out.append("\n" if nxt == "n" else "\r" if nxt == "r" else nxt)
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


# Longueur de l'empreinte (en hexadécimal) → algorithmes possibles, du plus courant au plus rare
_DIGEST_CANDIDATES = {8: ["CRC32"], 32: ["MD5"], 40: ["SHA-1"], 56: ["SHA-224"],
                      64: ["SHA-256", "SHA3-256", "BLAKE2s"], 96: ["SHA-384"],
                      128: ["SHA-512", "SHA3-512", "BLAKE2b"]}
_HEX = re.compile(r"[0-9a-fA-F]+")
_CHECKSUM_NAME = re.compile(r"^(MD5|SHA\d*|SHA3-\d+|B2|BLAKE2B?)SUMS(\.txt)?$", re.I)


def expected_digest(text: str) -> Optional[str]:
    """Empreinte collée par l'utilisateur, telle que les sites la publient : seule, suivie du nom
    du fichier (« a3f…  zorin.iso »), au format BSD (« SHA256 (zorin.iso) = a3f… »), ou découpée
    en groupes séparés par des espaces. None si aucune longueur d'empreinte connue."""
    text = (text or "").strip()
    found = [h for candidate in (text, re.sub(r"\s+", "", text))
             for h in _HEX.findall(candidate) if len(h) in _DIGEST_CANDIDATES]
    return max(found, key=len).lower() if found else None


def compare_digest(job: Job, path: str, expected: str) -> tuple[Optional[str], dict]:
    """Calcule en UNE lecture du fichier tous les algorithmes possibles pour cette longueur
    d'empreinte ; renvoie (algorithme qui correspond ou None, empreintes calculées)."""
    algos = _DIGEST_CANDIDATES[len(expected)]
    res = hash_files(job, [path], algos)[0]
    match = next((a for a in algos if res[a].lower() == expected.lower()), None)
    return match, res


def is_checksum_file(name: str) -> bool:
    """Fichier d'empreintes à vérifier : .sha256, .md5, .sfv… ou SHA256SUMS, MD5SUMS…"""
    ext = name.lower().rsplit(".", 1)[-1] if "." in name else ""
    return ext in HASH_FILE_EXT.values() or bool(_CHECKSUM_NAME.match(name))


def verify_hash_file(job: Job, checksum_file: str) -> list[dict]:
    """Vérifie un fichier .md5/.sha256/.sfv… Une ligne par fichier listé, avec « status » :
    ok, mismatch (différent : abîmé ou modifié), missing (absent), unreadable (illisible)."""
    base = os.path.dirname(os.path.abspath(checksum_file))
    todo = []
    # Windows : la marque BOM collée à la première empreinte faisait ignorer cette ligne sans rien dire, et une liste
    # en UTF-16 passait pour vide. surrogateescape : un nom non UTF-8 reste celui du fichier sur le disque
    with open(checksum_file, "rb") as fh:
        utf16 = fh.read(2) in (b"\xff\xfe", b"\xfe\xff")
    with open(checksum_file, encoding="utf-16" if utf16 else "utf-8-sig",
              errors="replace" if utf16 else "surrogateescape") as fh:
        for line in fh:
            # seulement la fin de ligne : un nom peut finir par une espace (« absent » sinon)
            line = line.rstrip("\r\n")
            if not line.strip() or line.lstrip().startswith((";", "#")):
                continue
            escaped = line.startswith("\\")
            if escaped:
                line = line[1:]
            m = _LINE_BSD.match(line)
            if m:
                algo = m.group(1).upper().replace("SHA", "SHA-").replace("SHA--", "SHA-")
                algo = {"SHA-3-256": "SHA3-256", "BLAKE2B": "BLAKE2b"}.get(algo, algo)
                todo.append((m.group(2), m.group(3).lower(), algo if algo in HASH_ALGOS
                             else _guess_algo(checksum_file, m.group(3))))
                continue
            m = _LINE_GNU.match(line)
            if m and not checksum_file.lower().endswith(".sfv"):
                name = _unescape_gnu(m.group(2)) if escaped else m.group(2)
                todo.append((name, m.group(1).lower(), _guess_algo(checksum_file, m.group(1))))
                continue
            m = _LINE_SFV.match(line)
            if m:
                todo.append((m.group(1).strip(), m.group(2).lower(), "CRC32"))
    out = []
    n = len(todo) or 1
    for i, (name, expected, algo) in enumerate(todo):
        job.check_cancel()
        path = name if os.path.isabs(name) else os.path.join(base, name)
        if "\\" in name and not os.path.lexists(path):      # liste faite sous Windows : « Photos\\a.jpg »
            path = os.path.join(base, name.replace("\\", "/"))
        job.progress(i / n, name)
        if not os.path.isfile(path):
            out.append({"path": path, "algo": algo, "expected": expected, "actual": "", "status": "missing"})
            continue
        # algorithme deviné d'abord, puis les autres de cette longueur, en une seule lecture : un fichier
        # d'empreintes dont le nom trompe (SHA-256 dans un « .md5 ») ne donne plus « différent » à tort
        algos = [algo] + [a for a in _DIGEST_CANDIDATES.get(len(expected), []) if a != algo]
        hs = {a: HASH_ALGOS[a]() for a in algos}
        try:
            with open(path, "rb") as fh:
                for b in blocks(fh):
                    job.check_cancel()
                    for h in hs.values():
                        h.update(b)
        except OSError:
            out.append({"path": path, "algo": algo, "expected": expected, "actual": "", "status": "unreadable"})
            continue
        match = next((a for a in algos if hs[a].hexdigest().lower() == expected.lower()), None)
        shown_algo = match or algo
        out.append({"path": path, "algo": shown_algo, "expected": expected, "actual": hs[shown_algo].hexdigest(),
                    "status": "ok" if match else "mismatch"})
    job.progress(1.0, "")
    return out


# ---------------------------------------------------------------------------
# Suppression sécurisée
# ---------------------------------------------------------------------------

def secure_delete(job: Job, paths: list[str], passes: int = 3, zero_last: bool = True) -> int:
    """Écrase le contenu (aléatoire, puis zéros), renomme puis supprime. Ne suit jamais un lien symbolique."""
    paths = top_sources(paths)          # un dossier et son contenu choisis ensemble : une seule fois chacun
    files = iter_files(paths, complete=True)
    total = sum(os.path.getsize(f) for f in files) * max(1, passes) or 1
    done = 0
    for f in files:
        fsinfo.look_again()
        fsinfo.ask_server(f)                # NAS : ce qu'un collègue vient de ranger ailleurs serait écrasé là-bas
        size = os.path.getsize(f)
        # O_NOFOLLOW : un lien (choisi tel quel ou apparu depuis le listage) ne doit pas faire écraser sa cible
        try:
            fd = os.open(f, os.O_RDWR | os.O_NOFOLLOW)
        except OSError as e:
            if e.errno != errno.ELOOP:
                raise
            _rename_and_remove(f)  # seul le lien disparaît, la cible reste intacte
            continue
        with os.fdopen(fd, "r+b", buffering=0) as fh:
            for p in range(passes):
                fh.seek(0)
                remaining = size
                last = zero_last and p == passes - 1
                while remaining > 0:
                    job.check_cancel()
                    n = min(remaining, 1 << 20)
                    fh.write(b"\0" * n if last else secrets.token_bytes(n))
                    remaining -= n
                    done += n
                    job.progress(done / total, tr('Passe {0}/{passes} — {1}').format(p + 1, os.path.basename(f), passes=passes))
                os.fsync(fh.fileno())
            fh.truncate(0)
        _rename_and_remove(f)
    # dossiers (du plus profond au moins profond)
    for p in paths:
        if fsinfo.is_real_folder(p):
            for root, dirs, _ in fsinfo.walk(p, topdown=False):
                for d in dirs:
                    _rename_and_remove(os.path.join(root, d), is_dir=True)
            _rename_and_remove(p, is_dir=True)
        elif os.path.islink(p):
            os.remove(p)
    return len(files)


def _rename_and_remove(path: str, is_dir: bool = False):
    parent = os.path.dirname(path)
    target = path
    if is_dir:
        fsinfo.check_names(path)
        if not fsinfo.is_real_folder(path):
            return                           # NAS : un collègue a mis un fichier à sa place (`fsinfo.rmdir`)
    try:
        for _ in range(3):
            new = os.path.join(parent, secrets.token_hex(8))
            os.rename(target, new)
            target = new
    except OSError:
        pass
    if is_dir:
        try:
            os.rmdir(target)
        except OSError:
            import shutil
            shutil.rmtree(target, ignore_errors=True)
    else:
        os.remove(target)


# ---------------------------------------------------------------------------
# Découper / joindre
# ---------------------------------------------------------------------------

_SIZE_RE = re.compile(r"^\s*(\d+(?:[.,]\d+)?)\s*([kmgt]?)(i?[bo])?\s*$", re.I)
PRESET_VOLUMES = [
    (tr("Personnalisé"), ""),
    (tr("1,44 Mo (disquette)"), "1457664b"),
    (tr("10 Mo (pièce jointe)"), "10m"),
    (tr("25 Mo (courriel)"), "25m"),
    (tr("100 Mo"), "100m"),
    (tr("650 Mo (CD)"), "650m"),
    (tr("700 Mo (CD)"), "700m"),
    (tr("2 Go"), "2g"),
    (tr("4 Go (FAT32)"), "4095m"),
    (tr("4,7 Go (DVD)"), "4480m"),
    (tr("8,5 Go (DVD DL)"), "8100m"),
    (tr("25 Go (Blu-ray)"), "23800m"),
]


def parse_size(text: str) -> int:
    t = text.strip().lower()
    if t.endswith("b") and t[:-1].isdigit():
        return int(t[:-1])
    m = _SIZE_RE.match(t)
    if not m:
        raise ToolError(tr('Taille invalide : {text}').format(text=text))
    num = float(m.group(1).replace(",", "."))
    mult = {"": 1, "k": 1024, "m": 1024 ** 2, "g": 1024 ** 3, "t": 1024 ** 4}[m.group(2).lower()]
    value = int(num * mult)
    if value <= 0:
        raise ToolError(tr("La taille doit être positive"))
    return value


def split_file(job: Job, path: str, chunk: int, out_dir: str = "", remove_original: bool = False,
               write_hash: bool = False, made: Optional[dict] = None) -> list[str]:
    """made : reçoit {volume posé : ce qu'il était en arrivant (`laid`)}."""
    original = Original.read(path) if remove_original else None
    size = original.size if original else os.path.getsize(path)
    out_dir = out_dir or os.path.dirname(os.path.abspath(path))
    base = os.path.join(out_dir, os.path.basename(path))
    if chunk <= 0:
        raise ToolError(tr("La taille doit être positive"))

    def check_free(name):
        if os.path.lexists(name):
            raise ToolError(tr('Le fichier existe déjà : {out}').format(out=name))

    # Un .002 isolé échappe au choix du nom par .001. Vérifier aussi le suivant :
    # find_volumes le recollerait à tort à la fin de notre série.
    for name in numbered(base):              # même plus loin : le jour où l'archive part, il partirait avec elle
        check_free(name)
    count = max(1, (size + chunk - 1) // chunk)
    for i in range(1, count + 2):
        job.check_cancel()
        check_free(f"{base}.{i:03d}")
    if write_hash:
        check_free(base + ".sha256")

    made = {} if made is None else made
    parts = []
    done = 0
    # WebDAV, FTP… : volume écrit ici, puis envoyé. Écrit là-bas, il pouvait être refusé (quota) sans un mot, et
    # l'original était supprimé
    here = work_dir(out_dir, big=True) != out_dir
    sha = hashlib.sha256() if write_hash else hashlib.blake2b() if original else None

    def lay(name: str, tag: str, write, step: Job):
        """Écrit sous un nom caché, puis posé sans rien écraser, et relevé aussitôt : relu plus tard sous son nom, le fichier qu'un
        autre y avait mis passait pour notre volume, sur une clé ou un NAS, et l'original partait (rapport de Codex)."""
        work, was = work_name(name, tag, big=True), None
        try:
            with open(work, "xb") as fout:
                try:
                    write(fout)
                    fout.flush()
                    if not os.path.samestat(os.lstat(work), os.fstat(fout.fileno())):
                        raise ToolError(f"{os.path.basename(name)} : " + tr("Modifié depuis : laissé tel quel"))
                except BaseException:
                    with contextlib.suppress(OSError):           # seulement si c'est encore le nôtre
                        if os.path.samestat(os.lstat(work), os.fstat(fout.fileno())):
                            os.remove(work)
                    raise
            was = mark(work)
            pose(work, name, step)
        except BaseException:
            if was:
                take_up({work: was})
            raise
        made[name] = laid(was, name)

    try:
        with fsinfo.reading(path) as fin:
            i, there = 1, os.fstat(fin.fileno()).st_size
            while True:
                job.check_cancel()
                if i > 1 and not fin.peek(1):
                    break
                name = f"{base}.{i:03d}"
                written, start = 0, done

                def fill(fout):
                    nonlocal written, done
                    while written < chunk:
                        data = fin.read(min(1 << 20, chunk - written))
                        if not data:
                            break
                        fout.write(data)
                        if sha:
                            sha.update(data)
                        written += len(data)
                        done += len(data)
                        job.progress((start if here else done) / (size or 1),
                                     tr('Volume {i} — {0}').format(human_size(done), i=i))
                lay(name, "volume", fill, job.part(start / (size or 1), min(chunk, size) / (size or 1)))
                if made[name][1] != written:
                    raise ToolError(f"{os.path.basename(name)} : " + tr("Modifié depuis : laissé tel quel"))
                parts.append(name)
                if written < chunk:
                    break
                i += 1
            all_read(fin, there, done)           # arrêté en route, l'original partait, et il en manquait la fin
        check_free(f"{base}.{len(parts) + 1:03d}")
        if sha:
            # relus, dans l'ordre : un volume abîmé avant son premier relevé passait pour bon (idée de Tof : comparer les empreintes ;
            # rapport de Codex)
            again = hashlib.new(sha.name)
            for name in parts:
                with fsinfo.reading(name) as fin:
                    for data in blocks(fin):
                        job.check_cancel()
                        again.update(data)
            if again.digest() != sha.digest():
                raise ToolError(f"{os.path.basename(path)} : " + tr("les volumes, relus, ne rendent pas l'original"))
        if write_hash:
            line = f"{sha.hexdigest()}  {os.path.basename(path)}\n".encode("utf-8", "surrogateescape")
            lay(base + ".sha256", "sha256", lambda fout: fout.write(line), job)
        if original is None:
            still_laid(made, job)                # personne ne le regardera plus : une série où il en manque un ne vaut rien
    except BaseException:
        take_up(made)                            # une série incomplète ne se recolle pas
        raise
    if original is not None:
        try:
            from .fileops import flush_to_disk, must_hold
            flush_to_disk(parts[0] if parts else path)     # volumes sur le disque avant de retirer l'original
            must_hold(parts, job)
            # La synchronisation peut durer : vérifier au dernier moment, avant la suppression.
            still_laid(made, job)
            check_free(f"{base}.{len(parts) + 1:03d}")
            job.check_cancel()
        except Cancelled:
            take_up(made)
            raise
        with fsinfo.alone(path) as free:
            original.check(path)
            if not free:
                raise busy()
            os.remove(path)
    return parts


def numbered(base: str, folded: bool = False) -> list[str]:
    """Les fichiers « base.001 », « base.002 »… qui se trouvent là, dans l'ordre, d'après la liste de leur dossier. folded : dans
    une autre casse aussi (clé, NAS Windows)."""
    folder, name = os.path.split(base)
    fold = str.casefold if folded else str
    found = {}
    for entry in os.listdir(folder or "."):
        stem, dot, number = entry.rpartition(".")
        if dot and number.isascii() and number.isdigit() and number == f"{int(number):03d}" and fold(stem) == fold(name):
            found[int(number)] = os.path.join(folder, entry)
    return [found[n] for n in sorted(found) if n]


def find_volumes(first: str) -> list[str]:
    """Toute la série, ou une erreur. Une erreur de lecture du .002 passait pour son absence : un volume sur trois était posé,
    « réussi », et les originaux partaient (rapport de Codex) ; de même pour un trou dans la numérotation."""
    m = re.match(r"^(.*)\.(\d{3})$", first, re.DOTALL)
    if not m:
        raise ToolError(tr("Choisissez le premier volume (fichier se terminant par .001)"))
    root = m.group(1)
    vols = numbered(root)
    if not vols:
        raise ToolError(tr("Aucun volume trouvé"))
    for i, volume in enumerate(vols, 1):
        if volume != f"{root}.{i:03d}":
            raise ToolError(tr("Il manque un volume : {0}").format(f"{os.path.basename(root)}.{i:03d}"))
        os.stat(volume)
    return vols


def join_files(job: Job, first: str, out: str = "") -> str:
    vols = find_volumes(first)
    out = out or re.sub(r"\.\d{3}$", "", first)
    if os.path.exists(out):
        raise ToolError(tr('Le fichier existe déjà : {out}').format(out=out))
    total = sum(os.path.getsize(v) for v in vols) or 1
    done = 0
    part = work_name(out, "volumes", big=True)   # jamais un « X.part » existant
    try:
        with open(part, "wb") as fout:
            for v in vols:
                with open(v, "rb") as fin:
                    for b in blocks(fin):
                        job.check_cancel()
                        fout.write(b)
                        done += len(b)
                        job.progress(done / total, os.path.basename(v))
        out = place_new(part, out, job)
    finally:
        if os.path.exists(part):
            os.remove(part)
    return out


# ---------------------------------------------------------------------------
# Doublons et comparaison
# ---------------------------------------------------------------------------

def find_duplicates(job: Job, paths: list[str], min_size: int = 1) -> list[list[str]]:
    job.progress(0, tr("Inventaire des fichiers…"))
    by_size: dict[int, list[str]] = {}
    for f in iter_files(paths):
        try:
            s = os.path.getsize(f)
        except OSError:
            continue
        if s >= min_size:
            by_size.setdefault(s, []).append(f)
    candidates = [g for g in by_size.values() if len(g) > 1]
    total = sum(len(g) for g in candidates) or 1
    done = 0
    groups = []
    for group in candidates:
        # premier tri rapide sur les 64 premiers Kio, puis empreinte complète
        by_head: dict[bytes, list[str]] = {}
        for f in group:
            with open(f, "rb") as fh:
                by_head.setdefault(fh.read(65536), []).append(f)
        for sub in by_head.values():
            if len(sub) < 2:
                done += len(sub)
                continue
            by_hash: dict[str, list[str]] = {}
            for f in sub:
                job.check_cancel()
                h = hashlib.blake2b()
                with open(f, "rb") as fh:
                    for b in blocks(fh):
                        h.update(b)
                by_hash.setdefault(h.hexdigest(), []).append(f)
                done += 1
                job.progress(done / total, os.path.basename(f))
            groups += [sorted(g) for g in by_hash.values() if len(g) > 1]
    groups.sort(key=lambda g: -os.path.getsize(g[0]) * (len(g) - 1))
    return groups


@dataclass
class CompareResult:
    identical: bool
    size_a: int
    size_b: int
    first_difference: Optional[int]
    sha_a: str
    sha_b: str


def compare_files(job: Job, a: str, b: str) -> CompareResult:
    sa, sb = os.path.getsize(a), os.path.getsize(b)
    ha, hb = hashlib.sha256(), hashlib.sha256()
    first = None
    offset = 0
    total = max(sa, sb) or 1
    with open(a, "rb") as fa, open(b, "rb") as fb:
        done = [0, 0]
        while True:
            job.check_cancel()
            ba, bb = fa.read(1 << 20), fb.read(1 << 20)
            if not ba and not bb:
                break
            done[0] += len(ba)
            done[1] += len(bb)
            ha.update(ba)
            hb.update(bb)
            if first is None and ba != bb:
                for i in range(min(len(ba), len(bb))):
                    if ba[i] != bb[i]:
                        first = offset + i
                        break
                else:
                    first = offset + min(len(ba), len(bb))
            offset += max(len(ba), len(bb))
            job.progress(offset / total, tr("Comparaison"))
        all_read(fa, sa, done[0])
        all_read(fb, sb, done[1])
    return CompareResult(first is None and sa == sb, sa, sb, first, ha.hexdigest(), hb.hexdigest())


def compare_folders(job: Job, a: str, b: str) -> dict:
    def index(root):
        out = {}
        for f in iter_files([root], complete=True):
            out[os.path.relpath(f, root)] = f
        return out
    ia, ib = index(a), index(b)
    only_a = sorted(set(ia) - set(ib))
    only_b = sorted(set(ib) - set(ia))
    common = sorted(set(ia) & set(ib))
    different = []
    for i, rel in enumerate(common):
        job.check_cancel()
        job.progress(i / (len(common) or 1), rel)
        if os.path.getsize(ia[rel]) != os.path.getsize(ib[rel]):
            different.append(rel)
            continue
        with open(ia[rel], "rb") as x, open(ib[rel], "rb") as y:
            if any(bx != by for bx, by in itertools.zip_longest(blocks(x), blocks(y))):
                different.append(rel)
    return {"only_a": only_a, "only_b": only_b, "different": different,
            "same": len(common) - len(different)}


# ---------------------------------------------------------------------------
# Mots de passe et banc d'essai
# ---------------------------------------------------------------------------

def generate_password(length: int = 24, lower=True, upper=True, digits=True, symbols=True,
                      avoid_ambiguous=False) -> str:
    pools = []
    if lower:
        pools.append(string.ascii_lowercase)
    if upper:
        pools.append(string.ascii_uppercase)
    if digits:
        pools.append(string.digits)
    if symbols:
        pools.append("!#$%&*+-=?@^_~.,:;")
    if not pools:
        pools.append(string.ascii_letters)
    if avoid_ambiguous:
        pools = ["".join(c for c in p if c not in "Il1O0o") for p in pools]
    alphabet = "".join(pools)
    length = max(length, len(pools))
    while True:
        pw = [secrets.choice(alphabet) for _ in range(length)]
        if all(any(c in p for c in pw) for p in pools):
            return "".join(pw)


def password_strength(pw: str) -> tuple[float, str]:
    """Entropie estimée en bits et appréciation."""
    import math
    if not pw:
        return 0.0, tr("Aucun")
    pool = 0
    if any(c.islower() for c in pw):
        pool += 26
    if any(c.isupper() for c in pw):
        pool += 26
    if any(c.isdigit() for c in pw):
        pool += 10
    if any(not c.isalnum() for c in pw):
        pool += 32
    bits = len(pw) * math.log2(pool or 1)
    if bits < 40:
        label = tr("Faible")
    elif bits < 64:
        # Traducteurs : solidité d'un mot de passe (faible, moyen, fort)
        label = tr("Moyen")
    elif bits < 100:
        label = tr("Fort")
    else:
        label = tr("Très fort")
    return bits, label


def benchmark(job: Job, threads: int = 0, dictionary_mb: int = 0) -> dict:
    exe = sevenzip_path()
    if not exe:
        raise ToolError(tr("7-Zip est introuvable"))
    argv = [exe, "b", "1"]
    if threads:
        argv.append(f"-mmt{threads}")
    if dictionary_mb:
        argv.append(f"-md{dictionary_mb}m")
    job.progress(0.05, tr("Banc d'essai en cours…"))
    p = job.popen(argv, stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
    lines = []
    for raw in p.stdout:
        line = raw.decode("utf-8", "replace").rstrip()
        lines.append(line)
        m = re.match(r"^(\d+):", line.strip())
        if m:
            job.progress(min(0.9, 0.1 + 0.03 * len(lines)), tr('Dictionnaire 2^{0}').format(m.group(1)))
    p.wait()
    job.check_cancel()
    text = "\n".join(lines)
    res = {"raw": text}
    for line in lines:
        if line.startswith("Avr:"):
            nums = re.findall(r"\d+", line)
            if len(nums) >= 6:
                res["compress_kbs"] = int(nums[0]); res["compress_mips"] = int(nums[2])
                res["decompress_kbs"] = int(nums[3]); res["decompress_mips"] = int(nums[5])
        if line.startswith("Tot:"):
            nums = re.findall(r"\d+", line)
            if nums:
                res["total_mips"] = int(nums[-1])
    return res
