"""7-Zip tel qu'il est depuis la 25.01 (Debian 13, Ubuntu 26.04, Arch), imité devant celui d'ici, plus ancien.

À l'extraction : un lien qui en croise un autre est refusé aussi (« Dangerous link via another link ») ; un fichier vide
reste à la place de chaque lien refusé ; un lien absolu est accepté d'un zip ou d'un 7z comme d'un tar, et sa cible, s'il
est refusé, est dite sans son « / ». Comparé aux vrais 25.01, 26.00 et 26.06 (décembre 2026).
SEVENZIP = le vrai programme ; tout le reste lui est passé tel quel.
"""
import os
import re
import subprocess
import sys

REFUSED = re.compile(r"ERROR:\s*Dangerous (?:symbolic )?link path was ignored : (.+) : (.*)")


def main():
    args = sys.argv[1:]
    dest = next((a[2:] for a in args if a.startswith("-o")), "")
    if args[:1] not in (["x"], ["e"]) or not dest:
        os.execv(os.environ["SEVENZIP"], [os.environ["SEVENZIP"], *args])
    run = subprocess.run([os.environ["SEVENZIP"], *args], stdout=subprocess.PIPE)
    lines = run.stdout.decode("utf-8", "surrogateescape").splitlines()
    told = [m.groups() for m in map(REFUSED.search, lines) if m]
    others = [line for line in lines if not REFUSED.search(line) and not re.match(r"(Sub items|Archives with) Errors", line)]

    def place(name):
        return os.path.join(dest, name if args[0] == "x" else os.path.basename(name))

    said = []
    for name, target in told:
        os.makedirs(os.path.dirname(place(name)), exist_ok=True)
        if target.startswith("/") and ".." not in target.split("/"):
            os.symlink(dest + target, place(name))
        else:
            said.append(("path", name, target.lstrip("/")))
    crossing, paths = [], {}
    if args[0] == "e" and "-si" not in args:            # sans arborescence : ses messages gardent le chemin dans l'archive
        listing = subprocess.run([os.environ["SEVENZIP"], "l", "-ba", "-slt", args[args.index("--") + 1]], stdout=subprocess.PIPE)
        for path in re.findall(r"^Path = (.+)$", listing.stdout.decode("utf-8", "surrogateescape"), re.M):
            paths[os.path.basename(path)] = path
    for root, dirs, files in os.walk(dest):
        for link in (os.path.join(root, n) for n in dirs + files if os.path.islink(os.path.join(root, n))):
            target = os.readlink(link)
            here, target = (dest, target[len(dest) + 1:]) if target.startswith(dest + "/") else (root, target)
            for part in target.split("/"):
                here = os.path.join(here, part)
                if os.path.islink(here) and here != link:
                    name = os.path.relpath(link, dest)
                    crossing.append(("via another link", paths.get(name, name), target))
                    break
    for _why, name, _target in crossing:
        os.remove(place(name))
    for _why, name, _target in said + crossing:
        with open(place(name), "w"):
            pass
    out = others + [f"ERROR: Dangerous link {why} was ignored : {name} : {target}" for why, name, target in said + crossing]
    if said or crossing:
        out.append(f"Sub items Errors: {len(said) + len(crossing)}")
    sys.stdout.buffer.write(("\n".join(out) + "\n").encode("utf-8", "surrogateescape"))
    broken = run.returncode if any("ERROR" in line for line in others) or not told else 0
    return broken or (2 if said or crossing else 0)


if __name__ == "__main__":
    sys.exit(main())
