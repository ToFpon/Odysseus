"""Outils image (reprise de nautilus-image-converter, plus la conversion de format) : redimensionner,
pivoter, convertir, en une seule passe d'ImageMagick par image.

Jamais d'image à moitié écrite : la sortie est faite sous un nom caché dans le dossier de destination
puis posée d'un coup (fileops.place_new, « nom (2) » si le nom est pris). « Remplacer l'original » : une
fois la nouvelle image complète et mise sur disque, il part à la corbeille, et Ctrl+Z l'en sort."""

from __future__ import annotations

import os
import shutil
import struct
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Callable, Optional

from gi.repository import GdkPixbuf, GLib

from .. import features
from ..i18n import tr
from . import fileops, fsinfo, keep, unfinished
from .engine import Cancelled, Job, Original, ToolError

# formats écrits (ImageMagick 6 d'Ubuntu 24.04 : HEIC / AVIF en lecture seule)
OUTPUT_FORMATS = [("jpg", "JPEG"), ("png", "PNG"), ("webp", "WebP"), ("tiff", "TIFF"), ("bmp", "BMP"),
                  ("gif", "GIF")]
CODER = {"jpg": "JPEG", "png": "PNG", "webp": "WEBP", "tiff": "TIFF", "bmp": "BMP", "gif": "GIF"}
LOSSY = {"jpg", "webp"}
# extensions lues
READABLE = {"jpg": "jpg", "jpeg": "jpg", "jpe": "jpg", "png": "png", "webp": "webp", "tif": "tiff",
            "tiff": "tiff", "bmp": "bmp", "gif": "gif", "heic": "", "heif": "", "avif": "", "jfif": "jpg"}
# sans canal alpha : le fond découvert par une rotation libre est blanc
OPAQUE = {"jpg", "bmp"}


def tool() -> str:
    return shutil.which("magick") or shutil.which("convert") or ""


def ext_of(name: str) -> str:
    return os.path.splitext(name)[1][1:].lower()


def is_image(name: str) -> bool:
    return ext_of(name) in READABLE


def source_format(name: str) -> str:
    """Format d'écriture « naturel » d'une image source (« » pour HEIC / AVIF, non écrits)."""
    return READABLE.get(ext_of(name), "")


@unfinished.task()               # Annoter n'en est pas une
def write_safely(path: str, write: Callable[[str], None], original: Optional[Original] = None) -> tuple:
    """Écrit une image par `write(copie)` sous un nom caché à côté de `path` (cible réelle d'un lien), puis la
    pose d'un coup : l'original reste intact si l'écriture échoue. `original` : relevé à l'ouverture de l'image
    (ou juste avant de remplacer un nom choisi), revérifié avant l'échange. Sans lui, le nom doit être libre.
    Renvoie de quoi l'annuler par Ctrl+Z : l'image d'avant est gardée (`keep`)."""
    target = original.target if original else path
    folder = os.path.dirname(target) or "."
    tmp = fileops.work_name(target, "image") + os.path.splitext(target)[1].lower()
    versions, before = keep.Backups("image"), ""
    try:
        write(tmp)
        fsinfo.fsync(tmp)
        if original:
            before, original = versions.take(path, original)
            fileops.swap_in(tmp, original, path)
        else:
            try:
                fileops.pose(tmp, target)
            except FileExistsError:
                raise ToolError(tr("« {0} » existe déjà").format(os.path.basename(path))) from None
        fileops._fsync_dir(folder)
    except BaseException:
        versions.drop(before)
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    fileops.written(folder, Job("", write))      # refusé : c'est dit, et l'image d'avant reste gardée
    return ("kept", [(path, before, "", versions.stamp(path))]) if original else ("create", [fileops.placed(path)])


@dataclass
class Options:
    resize: str = ""            # "" (non), "scale", "fit"
    scale: int = 50             # %
    width: int = 1920
    height: int = 1080
    no_enlarge: bool = True
    rotate: int = 0             # degrés, sens horaire (0 : non)
    fmt: str = ""               # format de sortie ("" : celui de la source)
    quality: int = 90           # JPEG / WebP
    replace: bool = False       # remplacer l'original
    suffix: str = ""            # ajouté au nom (nouvelle image)
    dest_dir: str = ""          # "" : à côté de chaque image


def output_format(src: str, o: Options) -> str:
    return o.fmt or source_format(src) or "jpg"


def output_name(src: str, o: Options) -> str:
    stem = os.path.splitext(os.path.basename(src))[0]
    fmt = output_format(src, o)
    ext = os.path.splitext(src)[1] if fmt == source_format(src) else "." + fmt
    return stem + ("" if o.replace else o.suffix) + ext


def several(path: str) -> bool:
    """L'image a-t-elle plusieurs pages ou images (TIFF numérisé, WebP / GIF / PNG animé) ? D'après l'en-tête."""
    try:
        with open(path, "rb") as f:
            head = f.read(32)
            if head[:4] == b"RIFF" and head[8:16] == b"WEBPVP8X":
                return len(head) > 20 and bool(head[20] & 2)
            if head[:4] in (b"II*\0", b"MM\0*", b"II+\0", b"MM\0+"):
                end, big = "<" if head[:1] == b"I" else ">", b"+" in head[:4]
                (offset,) = struct.unpack_from(end + ("Q" if big else "I"), head, 8 if big else 4)
                f.seek(offset)
                (n,) = struct.unpack(end + ("Q" if big else "H"), f.read(8 if big else 2))
                f.seek(n * (20 if big else 12), os.SEEK_CUR)
                return any(f.read(8 if big else 4))              # adresse de la page suivante
            if head[:8] == b"\x89PNG\r\n\x1a\n":
                f.seek(8)
                while len(chunk := f.read(8)) == 8 and chunk[4:] != b"IDAT":
                    if chunk[4:] == b"acTL":
                        return True
                    f.seek(struct.unpack(">I", chunk[:4])[0] + 4, os.SEEK_CUR)
                return False
        if head[:4] == b"GIF8":
            return not GdkPixbuf.PixbufAnimation.new_from_file(path).is_static_image()
    except (OSError, struct.error, OverflowError, ValueError, GLib.Error):
        pass
    return False


def several_text() -> str:
    # Traducteurs : précédé du nom de l'image et de « : »
    return tr("plusieurs pages ou images, seule la première serait gardée. L'original est laissé tel quel.")


def command(src: str, out: str, o: Options) -> list[str]:
    """Ligne d'ImageMagick. L'entrée prend un sélecteur d'images explicite (« [0] ») : sinon des
    crochets dans le nom (« photo [1].jpg ») seraient lus comme tels. Le chemin est absolu : un
    « x:y.png » relatif serait lu comme le format « x »."""
    fmt = output_format(src, o)
    same = fmt == source_format(src)
    animated = same and (fmt == "gif" or (fmt == "webp" and several(src)))
    # TIFF : TOUTES les pages (document numérisé) ; « [0] » n'en gardait qu'une, l'original étant remplacé
    every = animated or (same and fmt == "tiff")
    cmd = [tool(), os.path.abspath(src) + ("[0-99999]" if every else "[0]")]
    if animated:
        cmd.append("-coalesce")
    cmd.append("-auto-orient")               # photos de téléphone : pixels remis droits d'abord
    if o.rotate % 360:
        cmd += ["-background", "white" if fmt in OPAQUE else "none", "-rotate", str(o.rotate % 360), "+repage"]
    if o.resize == "scale" and o.scale != 100:
        cmd += ["-resize", f"{max(1, o.scale)}%"]
    elif o.resize == "fit":
        cmd += ["-resize", f"{max(1, o.width)}x{max(1, o.height)}" + (">" if o.no_enlarge else "")]
    if fmt in OPAQUE:
        cmd += ["-background", "white", "-alpha", "remove", "-alpha", "off"]
    if fmt in LOSSY:
        cmd += ["-quality", str(max(1, min(100, o.quality)))]
    if animated and fmt == "gif":
        cmd += ["-layers", "optimize"]
    cmd.append(f"{CODER[fmt]}:{out}")
    return cmd


def process(job: Job, sources: list[str], o: Options, on_file=None) -> fileops.Result:
    """Traite chaque image. on_file(index, ok) signale chaque fin d'image. « Remplacer » : les originaux vont à la
    corbeille, d'où Ctrl+Z les sort (`fileops.trail`)."""
    if not tool():
        raise ToolError(tr("ImageMagick n'est pas installé"))
    res = job.partial = fileops.trail(job)
    res.kind = "image"
    total = len(sources)
    for i, src in enumerate(sources):
        job.check_cancel()
        job.progress(i / total, tr("{0} ({1} sur {2})").format(os.path.basename(src), i + 1, total))
        requested = src
        ok = False
        safe = None
        tmp = None
        try:
            original = Original.read(requested) if o.replace else None
            if original:
                src = original.target
                fmt = output_format(src, o)
                if (fmt != source_format(src) or fmt == "png") and several(src):
                    raise OSError(0, several_text())
            folder = o.dest_dir if (o.dest_dir and not o.replace) else os.path.dirname(src)
            name = output_name(src, o)
            dst = os.path.join(folder, name)
            tmp = fileops.work_name(dst, "image")
            im_src, im_out = src, tmp
            if "%" in src or "%" in tmp:
                # ImageMagick lit « %d », « %o », « %x »… d'un chemin comme un gabarit, à l'entrée comme à la
                # sortie (« 50%off.png », dossier « Taux 5%o » : « no images defined ») et « %% » n'y échappe
                # pas : il ne voit que des liens aux noms sûrs, dans un dossier privé (audit de novembre 2026)
                safe = tempfile.mkdtemp(prefix="odysseus-img-")
                im_src = os.path.join(safe, "in" + os.path.splitext(src)[1].lower())
                os.symlink(os.path.abspath(src), im_src)
                with open(tmp, "x"):
                    pass
                im_out = os.path.join(safe, "out")
                os.symlink(tmp, im_out)
            p = job.popen(command(im_src, im_out, o), stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                          errors="replace")
            _out, err = p.communicate()
            if safe and os.path.isfile(im_out) and not os.path.islink(im_out):
                shutil.move(im_out, tmp)               # un codeur a recréé la sortie au lieu d'écrire à travers
            job.check_cancel()
            if p.returncode != 0 or not os.path.isfile(tmp) or os.path.getsize(tmp) == 0:
                msg = (err or "").strip().splitlines()
                text = msg[-1] if msg else tr("ImageMagick a échoué")
                if ext_of(src) in ("heic", "heif") and not features.present("lib:heif-libde265"):
                    # Ubuntu 24.04 : le décodeur HEIC n'est que « suggéré » par libheif
                    text = tr("Décodeur HEIC absent. Installez-le avec :\n{0}").format(
                        features.install_line("libheif-plugin-libde265"))
                raise OSError(0, text)
            if original and os.path.abspath(dst) == os.path.abspath(src):
                final = fileops.swap_out(tmp, original, requested, job.part(i / total, 0))        # remplacement voulu
                res.created.append(src if final == requested else final)
            else:
                fsinfo.fsync(tmp)
                if original:
                    original.check(requested)
                job.check_cancel()
                final = fileops.place_new(tmp, dst, job.part(i / total, 0))
                res.created.append(final)
                res.new_items.append(final)
                if original:
                    # autre format : l'original ne part qu'une fois la nouvelle image sur le disque
                    fileops._fsync_dir(folder)
                    fileops.flush_to_disk(final)
                    fileops.must_hold([final], job)
                    original.check(requested)
                    if fileops.throw(job, [src]):
                        raise OSError(0, tr("Ce support n'a pas de corbeille."))        # partage réseau : il reste à côté
                    res.trashed.append(src)
            ok = True
        except (Cancelled, OSError, GLib.Error) as e:
            if tmp and os.path.lexists(tmp):
                try:
                    os.remove(tmp)
                except OSError:
                    pass
            if job.cancelled:
                if on_file:
                    on_file(i, False)
                job.check_cancel()
            res.errors.append((src, fileops.why(e)))
        finally:
            if safe:
                shutil.rmtree(safe, ignore_errors=True)
        if on_file:
            on_file(i, ok)
    fileops.landed(res, job)
    job.progress(1.0)
    if sources and not res.created:
        raise ToolError(tr("Aucune image n'a pu être traitée") + "\n\n" +
                        "\n".join(f"{os.path.basename(p)} : {m}" for p, m in res.errors[:10]))
    return res
