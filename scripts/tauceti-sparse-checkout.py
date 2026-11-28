#!/usr/bin/env python3
"""Check out the part of Tau Ceti that `src` imports, before Lake checks out all of it.

Tau Ceti (https://github.com/TauCetiProject/TauCeti) has about 45,000 source files, 640 MB, of
which `src` needs under 2,000: the modules it imports and the Tau Ceti modules those import in
turn. The first `lake` command in a fresh clone fetches and writes every file. Run before that
command, this script makes `.lake/packages/TauCeti` a sparse checkout of the revision pinned in
`lake-manifest.json`. It holds everything outside the folder `TauCeti/` and, inside it, the source
of the modules that `src` needs. Lake finds the repository at the pinned revision and leaves it as
it is.

`.github/workflows/build.yml` runs this. It does nothing if the directory exists.
`scripts/tauceti-cache-get.py`, which runs later, stops if a module it needs has no source here.
"""
import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
REPO = ROOT / ".lake" / "packages" / "TauCeti"

# The import pattern, the import scan and the manifest lookup of tauceti-cache-get.py, so that the
# two scripts agree on the modules that `src` needs.
spec = importlib.util.spec_from_file_location(
    "tauceti_cache_get", ROOT / "scripts" / "tauceti-cache-get.py")
cache_get = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cache_get)


def say(message):
    print(f"[Tau Ceti checkout] {message}", flush=True)


def git(*args, stdin=None):
    return subprocess.run(
        ["git", "-C", str(REPO), *args], input=stdin, stdout=subprocess.PIPE, check=True).stdout


def source(module):
    return module.replace(".", "/") + ".lean"


def check_out(url, rev):
    git("init", "-q")
    git("remote", "add", "origin", url)
    # The commit and its directory listings, without the contents of any file.
    git("fetch", "-q", "--depth=1", "--filter=blob:none", "origin", rev)
    blob = {}
    for line in git("ls-tree", "-r", rev).decode().splitlines():
        mode_type_id, path = line.split("\t", 1)
        blob[path] = mode_type_id.split()[2]

    def read(paths):
        """The contents of these files, fetched in one request."""
        ids = "".join(f"{blob[path]}\n" for path in paths).encode()
        git("fetch", "-q", "--no-tags", "--no-write-fetch-head", "--filter=blob:none", "--stdin",
            "origin", stdin=ids)
        data, at, texts = git("cat-file", "--batch", stdin=ids), 0, []
        for _ in paths:
            end = data.index(b"\n", at)
            size = int(data[at:end].split()[2])
            texts.append(data[end + 1:end + 1 + size].decode("utf-8"))
            at = end + 1 + size + 1
        return texts

    # As `imported_modules` of tauceti-cache-get.py, but each round of imports is read from Git.
    pending = set()
    for path in (ROOT / "src").rglob("*.lean"):
        pending |= cache_get.tauceti_imports(path)
    modules = set()
    while pending:
        modules |= pending
        for module in pending:
            if source(module) not in blob:
                raise ValueError(f"{module} is imported but Tau Ceti {rev[:12]} has no "
                                 f"{source(module)}")
        found = set()
        for text in read([source(module) for module in sorted(pending)]):
            for line in text.splitlines():
                match = cache_get.IMPORT.match(line)
                if match:
                    found.add(match.group(1))
        pending = found - modules

    # Everything outside `TauCeti/`, and those modules.
    (REPO / ".git" / "info").mkdir(exist_ok=True)
    (REPO / ".git" / "info" / "sparse-checkout").write_text(
        "/*\n!/TauCeti/\n" + "".join(f"/{source(module)}\n" for module in sorted(modules)))
    git("config", "core.sparseCheckout", "true")
    git("checkout", "-q", "--detach", rev)
    say(f"checked out {len(modules)} of the {sum(path.startswith('TauCeti/') for path in blob)} "
        f"source files of Tau Ceti {rev[:12]}")


def main():
    if REPO.exists():
        say(f"{REPO} exists; leaving it as it is")
        return 0
    entry = cache_get.package(json.loads((ROOT / "lake-manifest.json").read_text()), "TauCeti")
    REPO.mkdir(parents=True)
    try:
        check_out(entry["url"], entry["rev"])
    except BaseException:
        # Leave nothing half made: Lake would take it for the package.
        shutil.rmtree(REPO, ignore_errors=True)
        raise
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"[Tau Ceti checkout] stopped: {error}")
