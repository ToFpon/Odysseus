"""Recherche et remplacement dans le contenu des fichiers (reprise de Search Content).

ripgrep si présent (bien plus rapide), sinon grep. Les résultats arrivent au fil de l'eau ;
le séparateur nul (--null) rend fiables les chemins qui contiennent « : ».
"""

from __future__ import annotations

import contextlib
import fnmatch
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from ..i18n import tr
from .engine import Job, Original

MAX_RESULTS = 5000
BOM = "\ufeff"                   # marque en tête d'un fichier UTF-8 de Windows : jamais dans la première ligne
SKIP_DIRS = (".git", "node_modules", "__pycache__", ".venv", ".tox")


def tool() -> str:
    return "rg" if shutil.which("rg") else "grep"


@dataclass
class Query:
    pattern: str
    folder: str
    exts: str = ""
    recursive: bool = True
    case: bool = False
    regex: bool = False
    word: bool = False
    hidden: bool = False


@dataclass
class Match:
    path: str
    line: int
    text: str


def ext_list(text: str) -> list[str]:
    return [e.strip().lstrip("*").lstrip(".") for e in re.split(r"[,;\s]+", text) if e.strip()]


def _wanted(q: Query, path: str) -> bool:
    """Fichier demandé (extensions, fichiers cachés, dossiers ignorés), d'après son chemin SOUS le dossier de
    recherche. Dernier mot sur les options de rg et de grep, qui se contredisent selon leur ordre : « .secret.txt »
    ou « b.log » étaient proposés — et cochés — au remplacement."""
    parts = path[len(q.folder):].strip("/").split("/")
    if not q.hidden and any(p.startswith(".") for p in parts) or any(p in SKIP_DIRS for p in parts[:-1]):
        return False
    exts = ext_list(q.exts)
    return not exts or any(fnmatch.fnmatchcase(parts[-1], f"*.{e}") for e in exts)


def build_cmd(q: Query) -> list[str]:
    exts = ext_list(q.exts)
    if tool() == "rg":
        # --no-ignore : comme grep (et Nautilus), les fichiers ignorés par git sont cherchés aussi — sinon une
        # recherche dans build/ ou *.log d'un dépôt git ne trouvait rien (audit 2026)
        cmd = ["rg", "--line-number", "--no-heading", "--color=never", "--null", "--max-columns=400",
               "--max-columns-preview", "--no-ignore",
               "--crlf"]                     # « chat$ » trouvé aussi dans un fichier Windows
        if not q.case:
            cmd.append("--ignore-case")
        if not q.regex:
            cmd.append("--fixed-strings")
        if q.word:
            cmd.append("--word-regexp")
        if not q.recursive:
            cmd.append("--max-depth=1")
        if q.hidden:
            cmd.append("--hidden")
        # la dernière règle gagne : les exclusions APRÈS les extensions (« *.txt » ramenait .secret.txt)
        for e in exts:
            cmd += ["--glob", f"*.{e}"]
        for d in SKIP_DIRS + (() if q.hidden else (".*",)):
            cmd += ["--glob", f"!{d}"]
        return cmd + ["--", q.pattern, q.folder]
    cmd = ["grep", "-n", "-H", "--null", "--binary-files=without-match"]
    if q.recursive:
        cmd.append("-r")
        # --include d'abord : s'il ne vient pas en tête, grep garde tout ce qu'aucune règle ne nomme (b.log)
        cmd += [f"--include=*.{e}" for e in exts]
        name = os.path.basename(q.folder.rstrip("/"))       # grep écarte aussi le dossier demandé lui-même
        cmd += [f"--exclude-dir={d}" for d in SKIP_DIRS if d != name]
        if not q.hidden:
            cmd.append("--exclude=.*")
            if not name.startswith("."):
                cmd.append("--exclude-dir=.*")
    if not q.case:
        cmd.append("-i")
    cmd.append("-E" if q.regex else "-F")
    if q.word:
        cmd.append("-w")
    if q.recursive:
        return cmd + ["--", q.pattern, q.folder]
    # fichiers ordinaires seulement, jamais un lien (grep le suivrait, et « Remplacer » remplaçait le lien
    # par un fichier — audit 2026)
    files = [os.path.join(q.folder, f) for f in sorted(os.listdir(q.folder))
             if _wanted(q, os.path.join(q.folder, f)) and os.path.isfile(os.path.join(q.folder, f)) and not os.path.islink(os.path.join(q.folder, f))]
    return cmd + ["--", q.pattern] + (files or ["/dev/null"])


def parse_records(buf: bytes) -> tuple[list, bytes]:
    """Résultats complets de `buf` (octets de grep / rg --null) et le reste à compléter. Un enregistrement =
    chemin \0 numéro « : » texte \n — le CHEMIN peut contenir « \n » (nom de fichier permis sous Linux), le
    texte non. Avant (lecture ligne par ligne), « a\nb.txt » donnait le chemin RELATIF « b.txt », et
    « Remplacer » modifiait le b.txt du dossier courant d'Odysseus (audit 2026). Noms non UTF-8 gardés tels
    quels (surrogateescape) : ils s'ouvrent et se remplacent."""
    out = []
    while True:
        z = buf.find(b"\0")
        if z < 0:
            break
        nl = buf.find(b"\n", z + 1)
        if nl < 0:
            break
        path, rest = buf[:z], buf[z + 1:nl]
        buf = buf[nl + 1:]
        num, _, text = rest.partition(b":")
        if not num.isdigit():
            continue
        p = os.fsdecode(path)
        if not os.path.isabs(p):
            continue
        line = text.decode("utf-8", "replace").rstrip("\r")
        if int(num) == 1:
            line = line.removeprefix(BOM)        # grep le laisse, ripgrep le retire
        out.append(Match(p, int(num), line))
    return out, buf


def run(q: Query, on_batch: Callable[[list], None], cancelled: Callable[[], bool], limit: int = MAX_RESULTS) -> tuple:
    """Recherche ; on_batch(list[Match]) appelé régulièrement. Renvoie (nombre, limite atteinte, erreur)."""
    try:
        p = subprocess.Popen(build_cmd(q), stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                             start_new_session=True)
    except OSError as e:
        return 0, False, str(e)
    # sortie d'erreur lue à part (dernières lignes gardées) : non lue, au-delà de 64 Ko de « Permission
    # non accordée » (recherche dans / ou /etc), grep se bloquait en écrivant et nous en lisant — pour
    # toujours ; « Arrêter » tue l'outil tout de suite, même s'il ne trouve rien (audit de novembre 2026)
    tail: list = []

    def drain():
        for line in p.stderr:
            tail.append(line.decode("utf-8", "replace"))
            del tail[:-5]

    def watch():
        while p.poll() is None:
            if cancelled():
                _kill(p)
                return
            time.sleep(0.2)
    threading.Thread(target=drain, daemon=True).start()
    threading.Thread(target=watch, daemon=True).start()
    batch, count, truncated = [], 0, False
    pending = b""
    while not truncated:
        chunk = p.stdout.read1(65536)
        if not chunk:
            break
        if cancelled():
            _kill(p)
            break
        found, pending = parse_records(pending + chunk)
        for m in found:
            if not _wanted(q, m.path):
                continue
            batch.append(m)
            count += 1
            if len(batch) >= 100:
                on_batch(batch)
                batch = []
            if count >= limit:
                truncated = True
                _kill(p)
                break
    if batch:
        on_batch(batch)
    p.wait()
    err = ""
    if p.returncode not in (0, 1, -9) and not cancelled() and not truncated:
        lines = "".join(tail).strip().splitlines()
        err = lines[-1] if lines else tr("code {0}").format(p.returncode)
    return count, truncated, err


def _kill(p):
    """L'outil et ses enfants (groupe de processus : start_new_session)."""
    try:
        os.killpg(p.pid, signal.SIGKILL)
    except OSError:
        try:
            p.kill()
        except OSError:
            pass


def compile_rx(q: Query) -> re.Pattern:
    flags = 0 if q.case else re.IGNORECASE
    pat = q.pattern if q.regex else re.escape(q.pattern)
    if q.word:
        pat = rf"\b(?:{pat})\b"
    return re.compile(pat, flags)


def check_replacement(q: Query, replacement: str):
    """Lève ValueError si le texte de remplacement est invalide (« \\2 » sans deuxième groupe, « \\g<nom> » inconnu) :
    levée pendant la recherche, l'erreur tuait son fil et la fenêtre restait sur « Recherche en cours… »."""
    if q.regex:
        try:
            compile_rx(q).sub(replacement, "")
        except (re.error, IndexError) as e:
            raise ValueError(str(e)) from None


def _subn(rx: re.Pattern, repl: str, line: str) -> tuple[str, int]:
    """Remplacement dans une ligne ; le « \\r » d'un fichier Windows n'en fait pas partie (« .* » l'emportait)."""
    end = "\r" if line.endswith("\r") else ""
    new, n = rx.subn(repl, line[:-1] if end else line)
    return new + end, n


def _same_line(shown: str, line: str) -> bool:
    """La ligne montrée dans l'aperçu est-elle encore celle du fichier ? Entière : `preview_replace` a remplacé le
    texte coupé par ripgrep — comparer le début seul laissait passer une fin de ligne changée depuis."""
    return line.rstrip("\r") == shown.rstrip("\r")


_CUT = re.compile(r" \[\.\.\. (omitted end of long line|\d+ more matches?)\]$")


def _full_line(path: str, number: int, cache: dict) -> Optional[str]:
    """Ligne complète du fichier (coupée sur « \n » comme ripgrep, comme apply_replace)."""
    if path not in cache:
        try:
            with open(path, "rb") as fh:
                cache[path] = fh.read().decode("utf-8").removeprefix(BOM).split("\n")
        except (OSError, UnicodeDecodeError):
            cache[path] = None
    lines = cache[path]
    return lines[number - 1] if lines is not None and 0 < number <= len(lines) else None


def preview_replace(q: Query, matches: list[Match], replacement: str) -> list[tuple[Match, str]]:
    """Aperçu calculé sur la ligne entière : ripgrep coupe les lignes de plus de 400 colonnes
    (« [... omitted end of long line] »), et l'aperçu ne montrait alors qu'une partie de ce que
    apply_replace remplaçait (ou ne proposait pas un remplacement situé après la colonne 400). `m.text` devient
    la ligne entière : c'est elle qu'`apply_replace` compare au fichier."""
    rx = compile_rx(q)
    out, cache = [], {}
    for m in matches:
        text = m.text
        if _CUT.search(text):
            full = _full_line(m.path, m.line, cache)
            # ligne déjà changée depuis la recherche : pas d'aperçu
            if full is None or not full.startswith(_CUT.sub("", text).rstrip("\ufffd")):
                continue
            text = m.text = full
        try:
            after = _subn(rx, replacement if q.regex else replacement.replace("\\", "\\\\"), text)[0]
        except (re.error, IndexError):
            continue
        if after != text:
            out.append((m, after))
    return out


def backup_name(path: str) -> str:
    """« fichier.bak », ou « .bak2 », « .bak3 »… : jamais par-dessus une sauvegarde existante."""
    out, n = path + ".bak", 1
    while os.path.lexists(out):
        n += 1
        out = f"{path}.bak{n}"
    return out


def apply_replace(q: Query, targets: dict, replacement: str, backup: bool = True,
                  backups: Optional[list] = None, job: Optional[Job] = None) -> tuple[int, int, list]:
    """targets : chemin → numéros de ligne, ou {numéro: texte montré dans l'aperçu} : le fichier a changé depuis
    (lignes décalées), il est laissé tel quel — sinon une AUTRE ligne, jamais montrée, était modifiée.
    Renvoie (remplacements, fichiers, erreurs).
    backups, si fourni, reçoit les sauvegardes créées. job : avancement, « Annuler », et la version d'avant de chaque
    fichier remplacé, pour Ctrl+Z (`fileops.trail`)."""
    from . import keep
    from .fileops import _fsync_dir, copy2, pose, swap_in, trail, work_name
    rx = compile_rx(q)
    repl = replacement if q.regex else replacement.replace("\\", "\\\\")
    total = files = 0
    errors = []
    versions = keep.Backups("remplacer")
    for at, (path, lines) in enumerate(targets.items()):
        if job:
            job.check_cancel()
            job.progress(at / len(targets), os.path.basename(path))
        try:
            original = Original.read(path)
            real = original.target
            with open(real, "rb") as fh:
                raw = fh.read()
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            errors.append((path, tr("encodage non UTF-8, fichier laissé intact")))
            continue
        except OSError as e:
            errors.append((path, e.strerror or str(e)))
            continue
        # lignes coupées sur « \n » seulement, comme ripgrep qui a donné les numéros : splitlines()
        # coupe aussi sur \r, \f, \x85, U+2028… et la mauvaise ligne était modifiée
        bom = BOM if text.startswith(BOM) else ""        # mis à part, remis à l'écriture (« ^ » : début du texte)
        parts = text[len(bom):].split("\n")
        if isinstance(lines, dict) and not all(
                0 < n <= len(parts) and _same_line(shown, parts[n - 1]) for n, shown in lines.items()):
            errors.append((path, tr("Modifié depuis : laissé tel quel")))
            continue
        n_file = 0
        for i in range(len(parts)):
            if i + 1 in lines:
                new, n = _subn(rx, repl, parts[i])
                if n:
                    parts[i] = new
                    n_file += n
        if not n_file:
            continue
        tmp = None
        before, bak = "", []
        try:
            # lien symbolique : c'est le VRAI fichier qu'on remplace, le lien reste (audit 2026 : le lien
            # devenait un fichier, le vrai restait tel quel)
            folder = os.path.dirname(real)
            if job:
                before, original = versions.take(path, original)
            if backup:
                original.check(path)
                name = backup_name(path)
                tmp = work_name(os.path.dirname(name), "remplacer")
                copy2(real, tmp)
                pose(tmp, name)
                bak = [name]
                if backups is not None:
                    backups.append(name)
            tmp = work_name(folder, "remplacer")
            # création exclusive (jamais à travers un lien posé sous ce nom), mise sur disque avant l'échange
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
                fh.write(bom + "\n".join(parts))
                fh.flush()
                os.fsync(fh.fileno())
            swap_in(tmp, original, path, job and job.part(at / len(targets), 0))
            tmp = None
            _fsync_dir(folder)
            if job:
                trail(job).kept.append((path, before, "", versions.stamp(path), *bak))
            total += n_file
            files += 1
            before, bak = "", []
        except OSError as e:
            errors.append((path, e.strerror or str(e)))
        finally:
            if tmp is not None and os.path.lexists(tmp):
                os.unlink(tmp)
            if bak:                          # laissé tel quel, et toujours là : sa sauvegarde ne sert à rien
                with contextlib.suppress(OSError):
                    original.check(path)
                    os.unlink(bak[0])
            versions.drop(before)
    return total, files, errors
