"""Étiquettes des fichiers audio (titre, artiste, album… et pochette), lues et écrites avec mutagen, et des
vidéos (titre, année, genre, commentaire ; affiche des MP4) — demande de Tof.

Formats : MP3, WAV et AIFF (ID3), FLAC, Ogg Vorbis, Opus (commentaires Vorbis), M4A / M4B (MP4) ; vidéos
MP4 / M4V / MOV (mutagen, comme les M4A) et MKV / WebM : `mkvpropedit` (mkvtoolnix) modifie l'EN-TÊTE sur place,
instantané même pour 20 Go, sans place en plus ; sans mkvtoolnix, ffmpeg recopie le film (sans réencoder) sous un
nom caché puis l'échange — plus lent, il faut la place d'une copie, mais personne n'est bloqué.
Un fichier n'est jamais modifié sur place : copie cachée dans le même dossier, étiquettes écrites sur
la copie, mise sur disque, puis échange d'un coup (os.replace). Un plantage ou une coupure en plein
travail laisse l'ancien fichier intact, jamais un morceau à moitié réécrit.

Valeurs : listes de textes (un champ peut en avoir plusieurs : deux artistes). Seuls les champs donnés
à `write` changent ; les autres restent tels quels, valeurs multiples comprises.
"""

from __future__ import annotations

import base64
import re
import os
from typing import Optional


FIELDS = ("title", "artist", "album", "albumartist", "date", "genre", "tracknumber", "tracktotal",
          "discnumber", "disctotal", "comment")
AUDIO = (".mp3", ".flac", ".ogg", ".oga", ".opus", ".m4a", ".m4b", ".wav", ".aif", ".aiff")
VIDEO_MP4 = (".mp4", ".m4v", ".mov")
VIDEO_MKV = (".mkv", ".webm")
SUPPORTED = AUDIO + VIDEO_MP4 + VIDEO_MKV
VIDEO_FIELDS = ("title", "date", "genre", "comment")
KEEP = object()                     # pochette : ne pas y toucher


def supported(name: str) -> bool:
    return name.lower().endswith(SUPPORTED)


def is_video(name: str) -> bool:
    return name.lower().endswith(VIDEO_MP4 + VIDEO_MKV)


def is_mkv(name: str) -> bool:
    return name.lower().endswith(VIDEO_MKV)


def mkvtoolnix() -> bool:
    """mkvpropedit (écriture sur place) et mkvextract (étiquettes existantes) présents."""
    import shutil
    return bool(shutil.which("mkvpropedit") and shutil.which("mkvextract"))


def available() -> bool:
    try:
        import mutagen  # noqa: F401
        return True
    except ImportError:
        return False


def _open(path: str):
    import mutagen
    f = mutagen.File(path)
    if f is None:
        raise ValueError("format inconnu")
    return f


def _kind(f) -> str:
    from mutagen.flac import FLAC
    from mutagen.mp4 import MP4
    from mutagen.ogg import OggFileType
    if isinstance(f, MP4):
        return "mp4"
    if isinstance(f, (FLAC, OggFileType)):       # FLAC, Ogg Vorbis / Opus / FLAC / Speex : commentaires Vorbis
        return "vorbis"
    return "id3"                    # MP3, WAV, AIFF


# ----------------------------------------------------------------------
# ID3

_ID3 = {"title": "TIT2", "artist": "TPE1", "album": "TALB", "albumartist": "TPE2", "date": "TDRC", "genre": "TCON"}


def _split(text: str) -> tuple[str, str]:
    """« 3/12 » → (« 3 », « 12 »)."""
    a, _sep, b = str(text).partition("/")
    return a.strip(), b.strip()


def _read_id3(f) -> dict:
    tags = f.tags or {}
    out: dict = {}
    for field, frame in _ID3.items():
        if frame in tags:
            out[field] = [str(t) for t in tags[frame].text if str(t)]
    for frame, num, tot in (("TRCK", "tracknumber", "tracktotal"), ("TPOS", "discnumber", "disctotal")):
        if frame in tags and tags[frame].text:
            a, b = _split(tags[frame].text[0])
            if a:
                out[num] = [a]
            if b:
                out[tot] = [b]
    comments = [c for c in tags.getall("COMM") if not c.desc] if hasattr(tags, "getall") else []
    if comments and comments[0].text:
        out["comment"] = [str(t) for t in comments[0].text]
    pics = tags.getall("APIC") if hasattr(tags, "getall") else []
    pics = sorted(pics, key=lambda p: p.type != 3)          # couverture d'abord
    if pics:
        out["cover"] = (bytes(pics[0].data), pics[0].mime or "image/jpeg")
    return out


def _write_id3(f, changes: dict, cover):
    from mutagen import id3
    if f.tags is None:
        f.add_tags()
    tags = f.tags
    for field, frame in _ID3.items():
        if field in changes:
            tags.delall(frame)
            if changes[field]:
                tags.add(getattr(id3, frame)(encoding=3, text=list(changes[field])))
    current = _read_id3(f)
    for frame, num, tot in (("TRCK", "tracknumber", "tracktotal"), ("TPOS", "discnumber", "disctotal")):
        if num in changes or tot in changes:
            n = (changes.get(num, current.get(num)) or [""])[0]
            t = (changes.get(tot, current.get(tot)) or [""])[0]
            tags.delall(frame)
            if n or t:
                tags.add(getattr(id3, frame)(encoding=3, text=[f"{n}/{t}" if t else n]))
    if "comment" in changes:
        for key in [k for k in tags.keys() if k.startswith("COMM:") and not tags[k].desc]:
            del tags[key]                    # commentaire principal (sans description), toutes langues
        if changes["comment"]:
            tags.add(id3.COMM(encoding=3, lang="eng", desc="", text=list(changes["comment"])))
    if cover is not KEEP:
        tags.delall("APIC")
        if cover:
            tags.add(id3.APIC(encoding=3, mime=cover[1], type=3, desc="", data=cover[0]))


# ----------------------------------------------------------------------
# Commentaires Vorbis (FLAC, Ogg, Opus)

_VORBIS = {"title": ("title",), "artist": ("artist",), "album": ("album",), "albumartist": ("albumartist",),
           "date": ("date", "year"), "genre": ("genre",), "tracknumber": ("tracknumber",),
           "tracktotal": ("tracktotal", "totaltracks"), "discnumber": ("discnumber",),
           "disctotal": ("disctotal", "totaldiscs"), "comment": ("comment", "description")}


def _read_vorbis(f) -> dict:
    tags = f.tags or {}
    out: dict = {}
    for field, keys in _VORBIS.items():
        for k in keys:
            vals = [v for v in (tags.get(k) or []) if v]
            if vals:
                if field in ("tracknumber", "discnumber") and "/" in vals[0]:
                    a, b = _split(vals[0])                     # « 3/12 » dans TRACKNUMBER
                    out[field] = [a]
                    tot = "tracktotal" if field == "tracknumber" else "disctotal"
                    if b and tot not in out:
                        out[tot] = [b]
                else:
                    out[field] = vals
                break
    from mutagen.flac import FLAC, Picture
    pics = list(f.pictures) if isinstance(f, FLAC) else []
    if not pics:
        for raw in tags.get("metadata_block_picture") or []:
            try:
                pics.append(Picture(base64.b64decode(raw)))
            except Exception:  # noqa: BLE001 — image illisible : ignorée
                pass
    pics.sort(key=lambda p: p.type != 3)
    if pics:
        out["cover"] = (bytes(pics[0].data), pics[0].mime or "image/jpeg")
    return out


def _write_vorbis(f, changes: dict, cover):
    if f.tags is None:
        f.add_tags()
    tags = f.tags
    current = _read_vorbis(f)
    changes = dict(changes)
    for num, tot in (("tracknumber", "tracktotal"), ("discnumber", "disctotal")):
        # « 3/12 » dans TRACKNUMBER : réécrit en deux champs dès que l'un des deux change
        if num in changes or tot in changes:
            changes.setdefault(num, current.get(num, []))
            changes.setdefault(tot, current.get(tot, []))
    for field, vals in changes.items():
        keys = _VORBIS.get(field)
        if not keys:
            continue
        for k in keys:
            if k in tags:
                del tags[k]
        if vals:
            tags[keys[0]] = list(vals)
    if cover is not KEEP:
        from mutagen.flac import FLAC, Picture
        if isinstance(f, FLAC):
            f.clear_pictures()
        if "metadata_block_picture" in tags:
            del tags["metadata_block_picture"]
        if cover:
            pic = Picture()
            pic.type, pic.mime, pic.data = 3, cover[1], cover[0]
            if isinstance(f, FLAC):
                f.add_picture(pic)
            else:
                tags["metadata_block_picture"] = [base64.b64encode(pic.write()).decode("ascii")]


# ----------------------------------------------------------------------
# MP4 (M4A, M4B)

_MP4 = {"title": "\xa9nam", "artist": "\xa9ART", "album": "\xa9alb", "albumartist": "aART", "date": "\xa9day",
        "genre": "\xa9gen", "comment": "\xa9cmt"}


def _read_mp4(f) -> dict:
    tags = f.tags or {}
    out: dict = {}
    for field, key in _MP4.items():
        vals = [str(v) for v in (tags.get(key) or []) if str(v)]
        if vals:
            out[field] = vals
    for key, num, tot in (("trkn", "tracknumber", "tracktotal"), ("disk", "discnumber", "disctotal")):
        if tags.get(key):
            n, t = tags[key][0]
            if n:
                out[num] = [str(n)]
            if t:
                out[tot] = [str(t)]
    if tags.get("covr"):
        from mutagen.mp4 import MP4Cover
        c = tags["covr"][0]
        out["cover"] = (bytes(c), "image/png" if c.imageformat == MP4Cover.FORMAT_PNG else "image/jpeg")
    return out


def _int(vals) -> int:
    """« 3 », « 3/12 » → 3 ; texte non numérique → 0."""
    first = _split(str((vals or ["0"])[0]))[0]
    return int(first) if first.isdigit() else 0


def _write_mp4(f, changes: dict, cover):
    from mutagen.mp4 import MP4Cover
    if f.tags is None:
        f.add_tags()
    tags = f.tags
    for field, key in _MP4.items():
        if field in changes:
            if key in tags:
                del tags[key]
            if changes[field]:
                tags[key] = list(changes[field])
    current = _read_mp4(f)
    for key, num, tot in (("trkn", "tracknumber", "tracktotal"), ("disk", "discnumber", "disctotal")):
        if num in changes or tot in changes:
            n = _int(changes.get(num, current.get(num)))
            t = _int(changes.get(tot, current.get(tot)))
            if key in tags:
                del tags[key]
            if n or t:
                tags[key] = [(n, t)]
    if cover is not KEEP:
        if "covr" in tags:
            del tags["covr"]
        if cover:
            fmt = MP4Cover.FORMAT_PNG if cover[1] == "image/png" else MP4Cover.FORMAT_JPEG
            tags["covr"] = [MP4Cover(cover[0], imageformat=fmt)]


# ----------------------------------------------------------------------

def read(path: str) -> dict:
    """{champ: [valeurs]} + « cover » : (octets, type MIME) s'il y a une pochette. Lève en cas d'échec."""
    if is_mkv(path):
        return _read_mkv(path)
    f = _open(path)
    kind = _kind(f)
    return _read_mp4(f) if kind == "mp4" else _read_vorbis(f) if kind == "vorbis" else _read_id3(f)


def write(path: str, changes: dict, cover=KEEP) -> str:
    """Écrit les champs de `changes` ({champ: liste de valeurs, vide = effacer}) et la pochette
    ((octets, type MIME), None = la retirer, KEEP = n'y pas toucher), par keep.rewrite : copie cachée échangée
    d'un coup avec l'original (cible réelle d'un lien). Renvoie le chemin écrit. L'original reste intact en
    cas d'échec. ID3 : la version du fichier est gardée (v2.4 reste v2.4) ; un fichier sans étiquette ou en
    v2.3 est écrit en v2.3, lue par les autoradios et Windows."""
    from . import keep
    changes = {k: [str(v) for v in vals if str(v).strip()] for k, vals in changes.items() if k in FIELDS}
    if is_mkv(path):
        changes = {k: v for k, v in changes.items() if k in VIDEO_FIELDS}
        if not changes:
            return path
        return _write_mkv(path, changes)
    if not changes and cover is KEEP:
        return path

    def edit(tmp):
        f = _open(tmp)
        kind = _kind(f)
        version = f.tags.version[:2] if kind == "id3" and f.tags is not None else None
        (_write_mp4 if kind == "mp4" else _write_vorbis if kind == "vorbis" else _write_id3)(f, changes, cover)
        if kind == "id3":
            if version is None or version < (2, 4):
                f.tags.update_to_v23()                   # vraies trames v2.3 (TYER…), pas des v2.4 en en-tête v2.3
                f.save(v2_version=3)
            else:
                f.save(v2_version=4)
        else:
            f.save()
    return keep.rewrite(path, edit)


# ----------------------------------------------------------------------
# MKV / WebM

_MKV_TAGS = {"date": ("DATE_RELEASED", "DATE"), "genre": ("GENRE",), "comment": ("COMMENT", "DESCRIPTION")}
_UTF8 = {"LC_ALL": "C.UTF-8"}      # mkvtoolnix dans une locale C : noms accentués coupés (JSON tronqué)


def _run(args: list, timeout: float = 120):
    import subprocess
    env = dict(os.environ, **_UTF8)
    return subprocess.run(args, capture_output=True, timeout=timeout, env=env, stdin=subprocess.DEVNULL)


def _read_mkv(path: str) -> dict:
    """Titre (titre du segment, celui que montrent les lecteurs) et étiquettes globales, par ffprobe (présent
    avec Odysseus ; lit aussi ce que mkvpropedit et ffmpeg écrivent)."""
    from . import media
    info = media.probe(path)
    if not info:
        raise ValueError("ffprobe")
    raw = {str(k).upper(): str(v) for k, v in ((info.get("format") or {}).get("tags") or {}).items()}
    out: dict = {}
    if raw.get("TITLE", "").strip():
        out["title"] = [raw["TITLE"].strip()]
    for field, names in _MKV_TAGS.items():
        for n in names:
            if raw.get(n, "").strip():
                out[field] = [raw[n].strip()]
                break
    return out


def _global_tag(root):
    """Étiquette globale (Targets sans TrackUID / EditionUID / ChapterUID / AttachmentUID), créée au besoin."""
    import xml.etree.ElementTree as ET
    for tag in root.findall("Tag"):
        targets = tag.find("Targets")
        if targets is None or not any(c.tag.endswith("UID") for c in targets):
            return tag
    tag = ET.SubElement(root, "Tag")
    targets = ET.SubElement(tag, "Targets")
    ET.SubElement(targets, "TargetTypeValue").text = "50"
    return tag


def _mkv_tags_xml(path: str, changes: dict) -> Optional[bytes]:
    """Toutes les étiquettes du fichier (mkvextract), la globale modifiée ; None : plus aucune étiquette."""
    import xml.etree.ElementTree as ET
    r = _run(["mkvextract", path, "tags", "-"])
    if r.returncode not in (0, 1):
        raise OSError(0, (r.stdout or r.stderr).decode("utf-8", "replace").strip()[-300:] or "mkvextract")
    data = r.stdout.lstrip(b"\xef\xbb\xbf").strip()
    root = ET.fromstring(data) if data.startswith(b"<") else ET.Element("Tags")
    tag = _global_tag(root)
    for field, names in _MKV_TAGS.items():
        if field not in changes:
            continue
        for simple in list(tag.findall("Simple")):
            if (simple.findtext("Name") or "").upper() in names:
                tag.remove(simple)
        if changes[field]:
            simple = ET.SubElement(tag, "Simple")
            ET.SubElement(simple, "Name").text = names[0]
            ET.SubElement(simple, "String").text = changes[field][0]
    for t in list(root.findall("Tag")):
        if t.find("Simple") is None:
            root.remove(t)
    if not len(root):
        return None
    return b'<?xml version="1.0" encoding="UTF-8"?>\n' + ET.tostring(root, encoding="utf-8")


def _write_mkv(path: str, changes: dict) -> str:
    from . import keep
    target = keep.real(path)
    if not mkvtoolnix():
        return _ffmpeg_rewrite(target, changes)
    args = ["mkvpropedit", target]
    if "title" in changes:
        args += (["--edit", "info", "--set", f"title={changes['title'][0]}"] if changes["title"]
                 else ["--edit", "info", "--delete", "title"])
    tmp = None
    try:
        if any(k in changes for k in _MKV_TAGS):
            xml = _mkv_tags_xml(target, changes)
            if xml is None:
                args += ["--tags", "all:"]
            else:
                import tempfile
                fd, tmp = tempfile.mkstemp(prefix="odysseus-tags-", suffix=".xml")
                with os.fdopen(fd, "wb") as fh:
                    fh.write(xml)
                args += ["--tags", f"all:{tmp}"]
        r = _run(args)
        if r.returncode not in (0, 1):                   # 1 : avertissements, écrit quand même
            raise OSError(0, (r.stdout or r.stderr).decode("utf-8", "replace").strip()[-300:] or "mkvpropedit")
    finally:
        if tmp:
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return target


def _ffmpeg_rewrite(target: str, changes: dict) -> str:
    """Sans mkvtoolnix : copie du film sans réencoder (toutes les pistes, chapitres, pièces jointes) avec les
    nouvelles étiquettes, sous un nom caché, mise sur disque, puis échange d'un coup (l'original reste intact
    en cas d'échec)."""
    from . import fileops, keep
    st = os.stat(target)
    folder = os.path.dirname(target)
    tmp = fileops._tmp_name(folder, "edit") + os.path.splitext(target)[1].lower()
    args = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", target, "-map", "0", "-c", "copy",
            "-map_metadata", "0"]
    names = {"title": ("title",), **{k: v for k, v in _MKV_TAGS.items()}}
    for field, vals in changes.items():
        for i, key in enumerate(names.get(field, ())):
            args += ["-metadata", f"{key}={vals[0] if vals and i == 0 else ''}"]
    args.append(tmp)
    try:
        r = _run(args, timeout=3600)
        if r.returncode != 0:
            raise OSError(0, r.stderr.decode("utf-8", "replace").strip()[-300:] or "ffmpeg")
        os.chmod(tmp, st.st_mode & 0o7777)
        try:
            os.chown(tmp, st.st_uid, st.st_gid)
        except OSError:
            pass
        keep._fsync(tmp)
        os.replace(tmp, target)
        fileops._fsync_dir(folder)
        return target
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def in_place(path: str) -> bool:
    """Écriture SUR PLACE (mkvpropedit) : la sauvegarde par lien dur suivrait le fichier modifié — Ctrl+Z
    garde alors les anciennes VALEURS (`values_of` / `put_values`), pas une copie."""
    return is_mkv(path) and mkvtoolnix()


def values_of(path: str) -> dict:
    """Valeurs gérées d'une vidéo (pour annuler / rétablir une écriture sur place)."""
    v = read(path)
    return {k: list(v.get(k, [])) for k in VIDEO_FIELDS}


def put_values(path: str, values: dict):
    write(path, {k: list(values.get(k, [])) for k in VIDEO_FIELDS})


MULTI = ("artist", "albumartist", "genre")


def from_text(field: str, text: str) -> list[str]:
    """Texte saisi → valeurs : « ; » sépare plusieurs artistes / genres (comme à l'affichage)."""
    text = text.strip()
    if not text:
        return []
    if field in MULTI:
        return [v.strip() for v in text.split(";") if v.strip()]
    return [text]


def merged(values: list[dict], field: str) -> Optional[str]:
    """Valeur commune d'un champ pour plusieurs fichiers (« ; » entre plusieurs valeurs d'un même fichier),
    ou None si elle diffère d'un fichier à l'autre."""
    texts = {"; ".join(v.get(field, [])) for v in values}
    return texts.pop() if len(texts) == 1 else None


def image_mime(data: bytes) -> str:
    return "image/png" if data[:8] == b"\x89PNG\r\n\x1a\n" else "image/jpeg"


_DISC_TRACK = re.compile(r"^(?:(?:cd|disc|disque)\s*)?(\d{1,2})[-.](\d{2})(?:\s*[-_.)\]]\s*|\s+)(.+)$", re.I)
_SEPARATED = re.compile(r"^(\d{1,3})\s*[-_.)\]]\s*(.+)$")
_SPACED = re.compile(r"^(\d{1,3})\s+(.+)$")


def _spaced_is_track(num: str) -> bool:
    """« 03 Monospace », « 12 Monospace » : une piste ; « 7 Seconds », « 99 Luftballons » : un titre."""
    return num.startswith("0") or (len(num) == 2 and int(num) <= 39)


# Titre d'une VIDÉO d'après son nom (repris de la bibliothèque de Nausicaa, library.clean_title) :
# « Mon.Film.2019.1080p.BluRay.x264-GRP.mkv » → « Mon Film (2019) »
_VJUNK = re.compile(r"(?i)[\s._\-\[(]+(?:\d{3,4}p|4k|uhd|hdr\d*|x26[45]|h\.?26[45]|hevc|avc|bluray|blu-ray|bdrip|"
                    r"brrip|web-?dl|web-?rip|webrip|hdtv|dvdrip|hdrip|xvid|divx|aac\d?|ac3|dts|truefrench|french|"
                    r"vostfr|vff|vfq|multi|subfrench|proper|repack|remux|10bit|imax)\b.*$")
_VYEAR = re.compile(r"[\s._\-\[(]+\(?((?:19|20)\d\d)\)?(?=[\s._\-\])]|$)")


def _tidy(name: str) -> str:
    name = name.strip(" ._-–([")
    if " " not in name and ("." in name or "_" in name):
        name = name.replace(".", " ").replace("_", " ")
    return re.sub(r"\s+", " ", name).strip()


def video_title(name: str) -> str:
    stem = os.path.splitext(os.path.basename(name))[0]
    cut = _VJUNK.sub("", stem)
    years = [m for m in _VYEAR.finditer(cut) if m.start() > 0]
    year = ""
    if years:                                    # la dernière : « Blade Runner 2049 (2017) »
        year = years[-1].group(1)
        cut = cut[:years[-1].start()]
    title = _tidy(cut) or stem
    return f"{title} ({year})" if year else title


def from_filename(name: str) -> dict:
    """Titre et numéros d'après le nom du fichier : « 03 - Monospace.mp3 », « 03. Monospace », « 03 Monospace »,
    « Bénabar - 03 - Monospace », « 01 - Bénabar - Monospace », « 1-01 Monospace » (disque 1, piste 1, comme
    iTunes), « CD1-07 Le dîner ». Sans numéro : le titre seul (ce qui suit le dernier « - »)."""
    if is_video(name):                           # une vidéo : le titre seul, nettoyé (ni piste ni « - »)
        return {"title": [video_title(name)]}
    stem = os.path.splitext(os.path.basename(name))[0].replace("_", " ").strip()
    out: dict = {}
    m = _DISC_TRACK.match(stem)
    if m:
        out["discnumber"] = [str(int(m.group(1)))]
        out["tracknumber"] = [str(int(m.group(2)))]
        stem = m.group(3).strip()
    parts = [p.strip() for p in stem.split(" - ") if p.strip()] or [stem]
    if "tracknumber" not in out:
        for i, part in enumerate(parts[:-1]):       # « Artiste - 03 - Titre » / « 03 - Artiste - Titre »
            if part.isdigit() and len(part) <= 3:
                out["tracknumber"] = [str(int(part))]
                out["title"] = [parts[-1]]
                return out
        m = _SEPARATED.match(stem) or _SPACED.match(stem)
        if m and (m.re is _SEPARATED or _spaced_is_track(m.group(1))):
            out["tracknumber"] = [str(int(m.group(1)))]
            stem = m.group(2).strip()
            parts = [p.strip() for p in stem.split(" - ") if p.strip()] or [stem]
    out["title"] = [parts[-1]]
    return out
