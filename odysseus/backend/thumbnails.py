"""Miniatures au format freedesktop (~/.cache/thumbnails), partagées avec Nautilus.

On réutilise d'abord les miniatures existantes ; sinon on les fabrique : images avec GdkPixbuf,
vidéos avec ffmpegthumbnailer (ou ffmpeg), PDF avec Poppler (ou pdftoppm), documents OOXML / ODF
par leur miniature intégrée, puis les entrées de /usr/share/thumbnailers isolées dans bwrap
(comme libgnome-desktop / Nautilus : fichier en lecture seule, sans réseau ni accès à ~). Les
échecs sont mémorisés dans fail/odysseus-1.0 pour ne pas recommencer à chaque affichage.
"""

from __future__ import annotations

import hashlib
import os
import re
import shlex
import shutil
import stat as st
import subprocess
import tempfile
import threading
import urllib.parse
import zipfile
from typing import Optional

import gi

gi.require_version("GdkPixbuf", "2.0")
from gi.repository import GdkPixbuf, GLib  # noqa: E402

from . import fsinfo  # noqa: E402

CACHE = os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "thumbnails")
SIZES = {"normal": 128, "large": 256, "x-large": 512}
FAIL_DIR = os.path.join(CACHE, "fail", "odysseus-1.0")
MAX_IMAGE_BYTES = 80 * 1024 * 1024
MAX_ZIP_THUMB_BYTES = 10 * 1024 * 1024
MAX_ZIP_ENTRIES = 20_000
MAX_THUMB_DIM = 16_384
MAX_THUMB_PIXELS = 64_000_000
THUMBNAILER_TIMEOUT = 15

IMAGE_TYPES = ("image/",)
VIDEO_TYPES = ("video/",)
PDF_TYPES = ("application/pdf",)
ZIP_OFFICE_TYPES = (
    "application/vnd.openxmlformats-officedocument.",
    "application/vnd.oasis.opendocument.",
    "application/vnd.sun.xml.",
    "application/vnd.ms-word.",
    "application/vnd.ms-excel.",
    "application/vnd.ms-powerpoint.",
    "image/openraster",
)
ZIP_OFFICE_EXTS = {
    ".docx", ".docm", ".dotx", ".dotm",
    ".pptx", ".pptm", ".potx", ".potm", ".ppsx", ".ppsm",
    ".xlsx", ".xlsm", ".xltx", ".xltm",
    ".odt", ".ott", ".odm",
    ".odp", ".otp",
    ".ods", ".ots",
    ".odg", ".otg", ".odc", ".odf",
    ".ora",
}
ZIP_THUMB_CANDIDATES = (
    "Thumbnails/thumbnail.png",
    "docProps/thumbnail.jpeg",
    "docProps/thumbnail.jpg",
    "docProps/thumbnail.png",
    "mergedimage.png",
)
_SAFE_SANDBOX_PREFIXES = ("/usr/", "/bin/", "/sbin/", "/lib/", "/lib64/", "/lib32/", "/opt/")
_SAFE_EXT_RE = re.compile(r"\.[a-z0-9_+-]{1,16}")
_THUMB_TOKEN_RE = re.compile(r"%(.)")

_THUMBNAILERS_LOCK = threading.Lock()
_SYSTEM_THUMBNAILERS: Optional[dict[str, str]] = None
_BWRAP_STATE: Optional[bool] = None       # None = pas encore testé, True = fonctionnel, False = bloqué


class _SandboxUnavailable(Exception):
    """bwrap n'a pas pu créer d'espace de noms (conteneur restreint) : ne pas empoisonner fail/."""


def reset_thumbnailers_cache():
    """Réinitialise le cache des entrées .thumbnailer et l'état de bwrap (utilisé par les tests)."""
    global _SYSTEM_THUMBNAILERS, _BWRAP_STATE
    with _THUMBNAILERS_LOCK:
        _SYSTEM_THUMBNAILERS = None
        _BWRAP_STATE = None


def is_zip_office(ctype: str, path: str = "") -> bool:
    low = (ctype or "").lower()
    if low and low.startswith(ZIP_OFFICE_TYPES):
        return True
    if path:
        return os.path.splitext(path)[1].lower() in ZIP_OFFICE_EXTS
    return False


def _find_bwrap() -> Optional[str]:
    found = shutil.which("bwrap")
    if found:
        return found
    return "/usr/bin/bwrap" if os.path.isfile("/usr/bin/bwrap") and os.access("/usr/bin/bwrap", os.X_OK) else None


def _resolve_sandbox_prog(prog: str) -> Optional[str]:
    """Vérifie qu'un exécutable existe sur un chemin local exposé dans le bac à sable bwrap (jamais ~)."""
    if not prog:
        return None
    resolved = prog if os.path.isabs(prog) else shutil.which(prog)
    if not resolved or fsinfo.is_network(resolved):
        return None
    real = os.path.realpath(resolved)
    if not (os.path.isfile(real) and os.access(real, os.X_OK)):
        return None
    if any(resolved.startswith(p) or real.startswith(p) for p in _SAFE_SANDBOX_PREFIXES):
        return resolved
    return None


def _expand_thumbnailer_cmd(cmd_template: str, infile: str, outfile: str, px: int, ctype: str) -> Optional[list[str]]:
    """Développe une ligne Exec= de .thumbnailer en un seul passage (%i, %u, %o, %s, %m, %%)."""
    try:
        parts = shlex.split(cmd_template)
    except ValueError:
        return None
    if not parts:
        return None
    in_uri = uri_for(infile)
    got_in = got_out = False

    def repl(match: re.Match) -> str:
        nonlocal got_in, got_out
        ch = match.group(1)
        if ch == "i":
            got_in = True
            return infile
        if ch == "u":
            got_in = True
            return in_uri
        if ch == "o":
            got_out = True
            return outfile
        if ch == "s":
            return str(px)
        if ch == "m":
            return ctype or ""
        if ch == "%":
            return "%"
        return ""

    expanded = [_THUMB_TOKEN_RE.sub(repl, tok) for tok in parts]
    return expanded if (got_in and got_out) else None


def _thumbnailer_dirs() -> list[str]:
    raw_dirs: list[str] = []
    data_home = os.environ.get("XDG_DATA_HOME") or os.path.expanduser("~/.local/share")
    if data_home:
        raw_dirs.append(os.path.join(data_home, "thumbnailers"))
    data_dirs = os.environ.get("XDG_DATA_DIRS") or "/usr/local/share:/usr/share"
    for d in data_dirs.split(":"):
        if d:
            raw_dirs.append(os.path.join(d, "thumbnailers"))
    out: list[str] = []
    seen: set[str] = set()
    for d in raw_dirs:
        norm = os.path.abspath(d)
        if norm not in seen and not fsinfo.is_network(norm):
            seen.add(norm)
            out.append(norm)
    return out


def _system_thumbnailers() -> dict[str, str]:
    """Charge une seule fois les fichiers *.thumbnailer utilisables sous bwrap (aucun sous-processus ici)."""
    global _SYSTEM_THUMBNAILERS
    if _SYSTEM_THUMBNAILERS is not None:
        return _SYSTEM_THUMBNAILERS
    with _THUMBNAILERS_LOCK:
        if _SYSTEM_THUMBNAILERS is not None:
            return _SYSTEM_THUMBNAILERS
        if _find_bwrap() is None:
            _SYSTEM_THUMBNAILERS = {}
            return _SYSTEM_THUMBNAILERS
        mapping: dict[str, str] = {}
        for folder in _thumbnailer_dirs():
            try:
                files = sorted(os.listdir(folder))
            except OSError:
                continue
            for fn in files:
                if not fn.endswith(".thumbnailer"):
                    continue
                try:
                    in_entry = False
                    try_exec = ""
                    exec_cmd = ""
                    mimes: list[str] = []
                    with open(os.path.join(folder, fn), encoding="utf-8", errors="replace") as fh:
                        for raw in fh:
                            line = raw.strip()
                            if not line or line.startswith("#"):
                                continue
                            if line.startswith("[") and line.endswith("]"):
                                in_entry = (line == "[Thumbnailer Entry]")
                                continue
                            if not in_entry or "=" not in line:
                                continue
                            k, v = line.split("=", 1)
                            k, v = k.strip(), v.strip()
                            if k == "TryExec":
                                try_exec = v
                            elif k == "Exec":
                                exec_cmd = v
                            elif k == "MimeType":
                                mimes = [m.strip().lower() for m in v.split(";") if m.strip()]
                    if not exec_cmd or not mimes:
                        continue
                    expanded_probe = _expand_thumbnailer_cmd(exec_cmd, "/tmp/in", "/tmp/out.png", 128, mimes[0])
                    if not expanded_probe:
                        continue
                    if try_exec and not _resolve_sandbox_prog(try_exec):
                        continue
                    if not _resolve_sandbox_prog(expanded_probe[0]):
                        continue
                    for m in mimes:
                        mapping.setdefault(m, exec_cmd)
                except OSError:
                    pass
        _SYSTEM_THUMBNAILERS = mapping
        return mapping


def uri_for(path: str) -> str:
    """URI comme g_file_get_uri (spécification des miniatures) : urllib.parse.quote échappait aussi
    ( ) & , ! + = @ $ ' — md5 différent, miniatures non partagées avec Nautilus pour ces noms."""
    try:
        return GLib.filename_to_uri(os.path.abspath(path), None)
    except (GLib.Error, TypeError, UnicodeError):
        return "file://" + urllib.parse.quote(os.path.abspath(path), safe="/!$&'()*+,;=:@~")


def _md5(path: str) -> str:
    return hashlib.md5(uri_for(path).encode("utf-8", "surrogateescape")).hexdigest()


def size_class(pixels: int) -> str:
    if pixels <= 128:
        return "normal"
    if pixels <= 256:
        return "large"
    return "x-large"


def _effective_mtime(path: str, mtime: float) -> float:
    if not mtime and path and not fsinfo.is_network(path):
        try:
            return os.path.getmtime(path)
        except OSError:
            return 0.0
    return mtime


def _regular_stamp(path: str) -> Optional[tuple[int, int, int, int]]:
    try:
        s = os.stat(path)
    except OSError:
        return None
    if not st.S_ISREG(s.st_mode):
        return None
    return (s.st_dev, s.st_ino, s.st_mtime_ns, s.st_size)


def lookup(path: str, mtime: float, pixels: int, smaller: bool = True) -> Optional[str]:
    """Miniature déjà en cache et à jour (la plus petite taille suffisante, sinon plus grande) ;
    `smaller=False` : jamais d'une taille plus petite que voulue (elle serait étirée, floue)."""
    mtime = _effective_mtime(path, mtime)
    h = _md5(path) + ".png"
    wanted = size_class(pixels)
    order = list(SIZES)
    for cls in order[order.index(wanted):] + (order[:order.index(wanted)][::-1] if smaller else []):
        p = os.path.join(CACHE, cls, h)
        if os.path.exists(p) and _fresh(p, mtime):
            return p
    return None


def _fresh(png: str, mtime: float) -> bool:
    try:
        pb_opts = GdkPixbuf.Pixbuf.get_file_info(png)
        if pb_opts is None:
            return False
        pb = GdkPixbuf.Pixbuf.new_from_file(png)
        m = pb.get_option("tEXt::Thumb::MTime")
        precise = pb.get_option("tEXt::Odysseus::MTime")
        return ((m is None or int(m) == int(mtime))
                and (precise is None or float(precise) == mtime))
    except Exception:  # noqa: BLE001
        return False


def failed(path: str, mtime: float) -> bool:
    mtime = _effective_mtime(path, mtime)
    p = os.path.join(FAIL_DIR, _md5(path) + ".png")
    try:
        with open(p, "rb") as fh:
            return fh.read().decode("ascii", "ignore").strip() == str(float(mtime))
    except OSError:
        return False


def _mark_failed(path: str, mtime: float):
    mtime = _effective_mtime(path, mtime)
    try:
        os.makedirs(FAIL_DIR, exist_ok=True)
        with open(os.path.join(FAIL_DIR, _md5(path) + ".png"), "w") as fh:
            fh.write(str(float(mtime)))
    except OSError:
        pass


def can_thumbnail(ctype: str, path: str = "") -> bool:
    if ctype and (ctype.startswith(IMAGE_TYPES + VIDEO_TYPES) or ctype in PDF_TYPES):
        return True
    if path and fsinfo.is_network(path):
        return False
    if is_zip_office(ctype, path):
        return True
    if _BWRAP_STATE is False:
        return False
    return bool(ctype) and ctype.lower() in _system_thumbnailers()


def _save(pb: GdkPixbuf.Pixbuf, path: str, mtime: float, cls: str) -> str:
    mtime = _effective_mtime(path, mtime)
    folder = os.path.join(CACHE, cls)
    os.makedirs(folder, mode=0o700, exist_ok=True)
    target = os.path.join(folder, _md5(path) + ".png")
    fd, tmp = tempfile.mkstemp(dir=folder, suffix=".png")
    os.close(fd)
    # Thumb::MTime reste en secondes entières pour Nautilus. Garder aussi la date du modèle.
    pb.savev(tmp, "png", ["tEXt::Thumb::URI", "tEXt::Thumb::MTime", "tEXt::Software", "tEXt::Odysseus::MTime"],
             [uri_for(path), str(int(mtime)), "Odysseus", str(float(mtime))])
    os.replace(tmp, target)
    return target


def _scale(pb: GdkPixbuf.Pixbuf, pixels: int) -> GdkPixbuf.Pixbuf:
    w, h = pb.get_width(), pb.get_height()
    s = min(pixels / w, pixels / h, 1.0)
    if s < 1.0:
        pb = pb.scale_simple(max(1, int(w * s)), max(1, int(h * s)), GdkPixbuf.InterpType.BILINEAR)
    return pb


def _local_regular_target(path: str) -> Optional[tuple[str, tuple[int, int, int, int]]]:
    """Résout path en fichier régulier strictement local (bloque les montages réseau, liens vers le
    réseau, tubes nommés et périphériques)."""
    if not path or fsinfo.is_network(path):
        return None
    real = os.path.realpath(path)
    if fsinfo.is_network(real):
        return None
    stamp = _regular_stamp(real)
    return (real, stamp) if stamp is not None else None


def generate(path: str, ctype: str, mtime: float, pixels: int) -> Optional[str]:
    """Fabrique la miniature (appelé hors du fil principal). Renvoie le PNG ou None."""
    cls = size_class(pixels)
    target_px = SIZES[cls]
    eff_mtime = _effective_mtime(path, mtime)
    try:
        pb = None
        if ctype.startswith(IMAGE_TYPES):
            if os.path.getsize(path) > MAX_IMAGE_BYTES:
                return None
            try:
                pb = GdkPixbuf.Pixbuf.new_from_file_at_scale(path, target_px, target_px, True)
                pb = pb.apply_embedded_orientation() or pb
            except GLib.Error:
                checked = _local_regular_target(path)
                if checked is None:
                    _mark_failed(path, eff_mtime)
                    return None
                real, _ = checked
                pb = _office_or_system(real, os.path.basename(path), ctype, target_px)
                if _local_regular_target(path) != checked:
                    return None
        elif ctype.startswith(VIDEO_TYPES):
            pb = _video(path, target_px)
        elif ctype in PDF_TYPES:
            pb = _pdf(path, target_px)
        else:
            if not can_thumbnail(ctype, path):
                return None
            checked = _local_regular_target(path)
            if checked is None:
                return None
            real, _ = checked
            pb = _office_or_system(real, os.path.basename(path), ctype, target_px)
            if _local_regular_target(path) != checked:
                return None
        if pb is None:
            _mark_failed(path, eff_mtime)
            return None
        return _save(_scale(pb, target_px), path, eff_mtime, cls)
    except _SandboxUnavailable:
        return None
    except Exception:  # noqa: BLE001
        _mark_failed(path, eff_mtime)
        return None


def _office_or_system(real_in: str, orig_name: str, ctype: str, px: int) -> Optional[GdkPixbuf.Pixbuf]:
    if is_zip_office(ctype, orig_name):
        pb = _zip_thumbnail(real_in, px)
        if pb is not None:
            return pb
    return _external_thumbnailer(real_in, orig_name, ctype, px)


def _pixbuf_from_bytes(data: bytes, px: int) -> Optional[GdkPixbuf.Pixbuf]:
    """Décode une image en mémoire en plafonnant ses dimensions dès l'en-tête (contre les bombes PNG)."""
    if not data:
        return None
    state = {"reject": False}
    loader = GdkPixbuf.PixbufLoader.new()

    def on_size(ldr, w: int, h: int):
        if w <= 0 or h <= 0 or w > MAX_THUMB_DIM or h > MAX_THUMB_DIM or w * h > MAX_THUMB_PIXELS:
            state["reject"] = True
            ldr.set_size(1, 1)
            return
        s = min(px / w, px / h, 1.0)
        if s < 1.0:
            ldr.set_size(max(1, int(w * s)), max(1, int(h * s)))

    loader.connect("size-prepared", on_size)
    try:
        step = 32 * 1024
        for off in range(0, len(data), step):
            loader.write(data[off:off + step])
            if state["reject"]:
                break
        if state["reject"]:
            try:
                loader.close()
            except GLib.Error:
                pass
            return None
        loader.close()
        if state["reject"]:
            return None
        pb = loader.get_pixbuf()
        return (pb.apply_embedded_orientation() or pb) if pb is not None else None
    except Exception:  # noqa: BLE001
        try:
            loader.close()
        except Exception:  # noqa: BLE001
            pass
        return None


def _read_zip_member_capped(zf: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int) -> Optional[bytes]:
    if (info.flag_bits & 0x1) or info.file_size <= 0 or info.file_size > limit:
        return None
    try:
        with zf.open(info) as fh:
            data = fh.read(limit + 1)
    except (OSError, zipfile.BadZipFile, RuntimeError):
        return None
    return data if 0 < len(data) <= limit else None


def _zip_thumbnail(path: str, px: int) -> Optional[GdkPixbuf.Pixbuf]:
    """Extrait la miniature intégrée d'un document OOXML / ODF / OpenRaster (lecture bornée)."""
    try:
        with zipfile.ZipFile(path, "r") as zf:
            for cand in ZIP_THUMB_CANDIDATES:
                try:
                    info = zf.getinfo(cand)
                except KeyError:
                    continue
                data = _read_zip_member_capped(zf, info, MAX_ZIP_THUMB_BYTES)
                if data:
                    pb = _pixbuf_from_bytes(data, px)
                    if pb is not None:
                        return pb
            infos = zf.infolist()
            if len(infos) <= MAX_ZIP_ENTRIES:
                by_lower = {i.filename.lower(): i for i in infos}
                for cand in ZIP_THUMB_CANDIDATES:
                    info = by_lower.get(cand.lower())
                    if info is not None and info.filename not in ZIP_THUMB_CANDIDATES:
                        data = _read_zip_member_capped(zf, info, MAX_ZIP_THUMB_BYTES)
                        if data:
                            pb = _pixbuf_from_bytes(data, px)
                            if pb is not None:
                                return pb
    except (OSError, zipfile.BadZipFile):
        pass
    return None


def _bwrap_base_argv(bwrap: str, include_opt: bool = False) -> list[str]:
    cmd = [
        bwrap,
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--setenv", "PATH", "/usr/local/bin:/usr/bin:/bin",
        "--setenv", "HOME", "/tmp",
        "--setenv", "TMPDIR", "/tmp",
        "--setenv", "XDG_CACHE_HOME", "/tmp/.cache",
        "--setenv", "GIO_USE_VFS", "local",
        "--setenv", "LC_ALL", "C.UTF-8",
        "--ro-bind", "/usr", "/usr",
        "--ro-bind-try", "/usr/local", "/usr/local",
        "--ro-bind-try", "/etc/ld.so.cache", "/etc/ld.so.cache",
        "--ro-bind-try", "/etc/alternatives", "/etc/alternatives",
        "--ro-bind-try", "/etc/fonts", "/etc/fonts",
        "--ro-bind-try", "/var/cache/fontconfig", "/var/cache/fontconfig",
    ]
    if include_opt:
        cmd += ["--ro-bind-try", "/opt", "/opt"]
    for d in ("bin", "lib", "lib32", "lib64", "sbin"):
        p, up = "/" + d, "/usr/" + d
        if not os.path.lexists(p):
            continue
        try:
            same = os.path.exists(up) and os.path.samefile(p, up)
        except OSError:
            same = False
        cmd += ["--symlink", up, p] if same else ["--ro-bind", p, p]
    cmd += ["--proc", "/proc", "--dev", "/dev", "--chdir", "/"]
    return cmd


def _ensure_bwrap_usable() -> str:
    """Vérifie une seule fois (depuis un fil secondaire) que bwrap peut créer un espace de noms."""
    global _BWRAP_STATE
    bwrap = _find_bwrap()
    if bwrap is None:
        _BWRAP_STATE = False
        raise _SandboxUnavailable
    if _BWRAP_STATE is True:
        return bwrap
    if _BWRAP_STATE is False:
        raise _SandboxUnavailable
    with _THUMBNAILERS_LOCK:
        if _BWRAP_STATE is None:
            true_bin = "/usr/bin/true" if os.path.exists("/usr/bin/true") else "/bin/true"
            try:
                r = subprocess.run(_bwrap_base_argv(bwrap) + ["--", true_bin],
                                   capture_output=True, timeout=5)
                _BWRAP_STATE = (r.returncode == 0)
            except (OSError, subprocess.SubprocessError):
                _BWRAP_STATE = False
        if not _BWRAP_STATE:
            raise _SandboxUnavailable
    return bwrap


def _run_thumbnailer(cmd_template: str, real_in: str, orig_name: str, ctype: str,
                     px: int) -> Optional[GdkPixbuf.Pixbuf]:
    """Exécute un .thumbnailer isolé dans bwrap (sans réseau, sans ~, fichier d'entrée en lecture seule)."""
    bwrap = _ensure_bwrap_usable()
    ext = os.path.splitext(orig_name)[1].lower()
    safe_ext = ext if _SAFE_EXT_RE.fullmatch(ext) else ""
    s_in = f"/tmp/input{safe_ext}"
    s_out = "/tmp/output.png"
    inner_argv = _expand_thumbnailer_cmd(cmd_template, s_in, s_out, px, ctype)
    if not inner_argv:
        return None
    resolved_exe = _resolve_sandbox_prog(inner_argv[0])
    if not resolved_exe:
        return None
    include_opt = resolved_exe.startswith("/opt/") or os.path.realpath(resolved_exe).startswith("/opt/")

    outdir = tempfile.mkdtemp(prefix="odysseus-thumb-")
    try:
        cmd = _bwrap_base_argv(bwrap, include_opt=include_opt) + [
            "--bind", outdir, "/tmp",
            "--ro-bind", real_in, s_in,
            "--",
            *inner_argv,
        ]
        subprocess.run(cmd, capture_output=True, timeout=THUMBNAILER_TIMEOUT)
        host_out = os.path.join(outdir, "output.png")
        if os.path.islink(host_out) or not os.path.isfile(host_out):
            return None
        size = os.path.getsize(host_out)
        if size <= 0 or size > MAX_IMAGE_BYTES:
            return None
        info = GdkPixbuf.Pixbuf.get_file_info(host_out)
        if not info or info[0] is None:
            return None
        w, h = info[1], info[2]
        if w <= 0 or h <= 0 or w > MAX_THUMB_DIM or h > MAX_THUMB_DIM or w * h > MAX_THUMB_PIXELS:
            return None
        return GdkPixbuf.Pixbuf.new_from_file_at_scale(host_out, px, px, True)
    except (OSError, subprocess.SubprocessError, GLib.Error):
        return None
    finally:
        shutil.rmtree(outdir, ignore_errors=True)


def _external_thumbnailer(real_in: str, orig_name: str, ctype: str, px: int) -> Optional[GdkPixbuf.Pixbuf]:
    cmd = _system_thumbnailers().get((ctype or "").lower())
    if not cmd:
        return None
    return _run_thumbnailer(cmd, real_in, orig_name, ctype, px)


def _video(path: str, px: int) -> Optional[GdkPixbuf.Pixbuf]:
    fd, tmp = tempfile.mkstemp(suffix=".png")
    os.close(fd)
    try:
        if shutil.which("ffmpegthumbnailer"):
            subprocess.run(["ffmpegthumbnailer", "-i", path, "-o", tmp, "-s", str(px), "-q", "6"],
                           capture_output=True, timeout=20)
        elif shutil.which("ffmpeg"):
            subprocess.run(["ffmpeg", "-y", "-loglevel", "error", "-ss", "3", "-i", path, "-frames:v", "1",
                            "-vf", f"scale={px}:-1", tmp], capture_output=True, timeout=20)
        if os.path.getsize(tmp) > 0:
            return GdkPixbuf.Pixbuf.new_from_file(tmp)
    except (OSError, subprocess.SubprocessError, Exception):  # noqa: BLE001
        pass
    finally:
        try:
            os.remove(tmp)
        except OSError:
            pass
    return None


# Poppler n'est pas sûr entre fils : deux rendus de PDF en parallèle (miniatures, aperçu,
# dialogues PDF) peuvent corrompre la mémoire (« malloc(): unaligned fastbin chunk »).
# Tout usage de Poppler passe par ce verrou, et les objets sont libérés avant de le rendre.
POPPLER_LOCK = threading.RLock()


def pdf_page_pixbuf(path: str, px: int, page: int = 0) -> Optional[GdkPixbuf.Pixbuf]:
    """Rendu d'une page de PDF (Poppler si présent, sinon pdftoppm)."""
    try:
        import gi
        gi.require_version("Poppler", "0.18")
        from gi.repository import Poppler, Gdk
        import cairo
        with POPPLER_LOCK:
            doc = Poppler.Document.new_from_file(uri_for(path), None)
            if doc.get_n_pages() <= page:
                del doc
                return None
            pg = doc.get_page(page)
            w, h = pg.get_size()
            s = px / max(w, h)
            surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, max(1, int(w * s)), max(1, int(h * s)))
            ctx = cairo.Context(surf)
            ctx.set_source_rgb(1, 1, 1)
            ctx.paint()
            ctx.scale(s, s)
            pg.render(ctx)
            del ctx, pg, doc
        surf.flush()
        return Gdk.pixbuf_get_from_surface(surf, 0, 0, surf.get_width(), surf.get_height())
    except Exception:  # noqa: BLE001
        pass
    if not shutil.which("pdftoppm"):
        return None
    tmpdir = tempfile.mkdtemp()
    try:
        subprocess.run(["pdftoppm", "-png", "-f", str(page + 1), "-l", str(page + 1), "-scale-to", str(px),
                        path, os.path.join(tmpdir, "p")], capture_output=True, timeout=20)
        pngs = sorted(f for f in os.listdir(tmpdir) if f.endswith(".png"))
        if pngs:
            return GdkPixbuf.Pixbuf.new_from_file(os.path.join(tmpdir, pngs[0]))
    except (OSError, subprocess.SubprocessError, Exception):  # noqa: BLE001
        pass
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)
    return None


def _pdf(path: str, px: int) -> Optional[GdkPixbuf.Pixbuf]:
    return pdf_page_pixbuf(path, px, 0)
