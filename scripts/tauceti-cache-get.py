#!/usr/bin/env python3
"""Fetch the oleans of the Tau Ceti modules that this project imports.

Tau Ceti (https://github.com/TauCetiProject/TauCeti) publishes its build outputs in its own
public Lake artifact cache, the service `tauceti-public` of `lakefile.toml`. Neither Mathlib's
cache tool nor this project's cache covers it. This script, run by `lake exe cache get` after
Mathlib's cache and before the project's, does four things:

0. checks that `src/Statements.lean`, `src/Main.lean` and `Challenge.lean` import no Tau Ceti
   module, so that the five statements keep depending on Mathlib alone;
1. checks that the Tau Ceti revision pinned in `lake-manifest.json` was built against the Mathlib
   commit pinned there, since otherwise none of Tau Ceti's cached oleans match and Lake would
   compile every imported Tau Ceti module from source;
2. downloads Tau Ceti's input-to-output mappings for the pinned revision
   (`lake cache get --mappings-only`; about 135 MB the first time);
3. runs `lake build` on the Tau Ceti modules that `src` needs: those imported anywhere under
   `src`, together with every Tau Ceti module they import in turn, publicly or not. Lake restores
   a cached module without the modules it imports only privately, but a later
   `lake build --no-build` checks those too, so they are fetched explicitly. This downloads and
   unpacks exactly the oleans needed, without compiling.

It only reads from Tau Ceti's cache; it never uploads. It verifies nothing about proofs.

With `--sources` it does none of that. It checks out Tau Ceti itself, before Lake does: see
`check_out_sources`.
"""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

ROOT = Path(__file__).resolve().parent.parent
# An import line may end in a comment, such as `-- shake: keep`.
IMPORT = re.compile(r"^\s*(?:(?:public|private|meta)\s+)*import\s+(?:all\s+)?(TauCeti(?:\.[\w']+)+)\s*(?:--.*)?$")


def say(message):
    print(f"[Tau Ceti cache] {message}", flush=True)


def package(manifest, name):
    for entry in manifest["packages"]:
        if entry["name"] == name:
            return entry
    raise ValueError(f"{name} is not in {manifest.get('name', 'the')} manifest")


def check_mathlib_pin():
    ours = json.loads((ROOT / "lake-manifest.json").read_text())
    tauceti = package(ours, "TauCeti")
    theirs_path = ROOT / ".lake" / "packages" / "TauCeti" / "lake-manifest.json"
    if not theirs_path.is_file():
        raise ValueError(f"{theirs_path} is missing; run `lake update TauCeti` or `lake build` first")
    theirs = json.loads(theirs_path.read_text())
    ours_mathlib, theirs_mathlib = package(ours, "mathlib")["rev"], package(theirs, "mathlib")["rev"]
    if ours_mathlib != theirs_mathlib:
        raise ValueError(
            f"Tau Ceti {tauceti['inputRev']} ({tauceti['rev'][:12]}) was built against Mathlib "
            f"{theirs_mathlib[:12]}, but this project pins Mathlib {ours_mathlib[:12]}. Its cached "
            "oleans cannot be used; move the two pins together (see CACHE.md).")
    say(f"Tau Ceti {tauceti['inputRev']} ({tauceti['rev'][:12]}) uses this project's Mathlib "
        f"{ours_mathlib[:12]}")


TRUSTED_FILES = ("src/Statements.lean", "src/Main.lean", "Challenge.lean")


def check_trusted_files():
    for name in TRUSTED_FILES:
        for line in (ROOT / name).read_text(encoding="utf-8").splitlines():
            if IMPORT.match(line):
                raise ValueError(f"{name} imports a Tau Ceti module: {line.strip()}")


def tauceti_imports(path):
    imports = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        match = IMPORT.match(line)
        if match:
            imports.add(match.group(1))
    return imports


def fetch_sources(source, files):
    """Check out these files of Tau Ceti, which `check_out_sources` left out. One request fetches
    them all; left to itself, `git checkout` asks for them one by one."""
    git = ["git", "-C", str(source)]
    listed = subprocess.run([*git, "ls-files", "-s", *files], capture_output=True, text=True).stdout
    known = [line.split() for line in listed.splitlines()]  # mode, object id, stage, path
    if not known:
        return
    # No negotiation, as when Git fetches a missing file itself: the server would take the files
    # to be here already, because the commit they belong to is.
    subprocess.run([*git, "-c", "fetch.negotiationAlgorithm=noop", "fetch", "-q", "--no-tags",
                    "--no-write-fetch-head", "--stdin", "origin"],
                   input="".join(f"{entry[1]}\n" for entry in known), text=True, check=True)
    subprocess.run([*git, "checkout", "-q", "--ignore-skip-worktree-bits", "--",
                    *(entry[3] for entry in known)], check=True)


def imported_modules():
    """The Tau Ceti modules imported under `src`, closed under Tau Ceti's own imports (public,
    private and `meta` alike)."""
    pending = set()
    for path in (ROOT / "src").rglob("*.lean"):
        pending |= tauceti_imports(path)
    direct = len(pending)
    source = ROOT / ".lake" / "packages" / "TauCeti"
    modules = set()
    while pending:
        modules |= pending
        paths = {module: source.joinpath(*module.split(".")).with_suffix(".lean")
                 for module in pending}
        missing = [module.replace(".", "/") + ".lean"
                   for module, path in paths.items() if not path.is_file()]
        if missing:
            fetch_sources(source, missing)
        pending = set()
        for module, path in paths.items():
            if not path.is_file():
                raise ValueError(f"{module} is imported but {path} is missing")
            pending |= tauceti_imports(path) - modules
    say(f"{direct} Tau Ceti module(s) imported under src, {len(modules)} with their imports")
    return sorted(modules)


def check_out_sources():
    """Check out the pinned revision of Tau Ceti in a fresh clone, before the first `lake`
    command would. Lake checks out every file, about 45,000; this checks out the files outside
    the folder `TauCeti/` and the modules that `src` needs, under 2,000. Lake leaves a package at
    the pinned revision as it is. If this fails, it leaves nothing and Lake checks out all of it."""
    source = ROOT / ".lake" / "packages" / "TauCeti"
    if source.exists():
        say(f"{source} exists; leaving it as it is")
        return 0
    tauceti = package(json.loads((ROOT / "lake-manifest.json").read_text()), "TauCeti")
    try:
        subprocess.run(["git", "init", "-q", str(source)], check=True)
        (source / ".git" / "info").mkdir(exist_ok=True)
        (source / ".git" / "info" / "sparse-checkout").write_text("/*\n!/TauCeti/\n")
        url, rev = tauceti["url"], tauceti["rev"]
        for command in (["config", "core.sparseCheckout", "true"],
                        ["remote", "add", "origin", url],
                        # The commit and its directory listings, without any file's contents.
                        ["fetch", "-q", "--depth=1", "--filter=blob:none", "origin", rev],
                        ["checkout", "-q", "--detach", rev]):
            subprocess.run(["git", "-C", str(source), *command], check=True)
        imported_modules()
    except BaseException:
        shutil.rmtree(source, ignore_errors=True)
        raise
    return 0


def run_lake(args, env):
    return subprocess.run(["lake", *args], cwd=ROOT, env=env).returncode


def main():
    if sys.argv[1:] == ["--sources"]:
        return check_out_sources()
    check_trusted_files()
    check_mathlib_pin()
    env = os.environ.copy()
    for key in list(env):
        # Read-only use of a public cache: never pass upload credentials to Lake.
        if key.startswith(("AWS_", "CLOUDFLARE_", "CF_")) or key in (
                "LAKE_CACHE_KEY", "LAKE_CACHE_ARTIFACT_ENDPOINT", "LAKE_CACHE_REVISION_ENDPOINT",
                "LAKE_CACHE_SERVICE", "LAKE_ARTIFACT_CACHE"):
            env.pop(key)
    env["LAKE_CONFIG"] = str(ROOT / "lakefile.toml")
    say("fetching Tau Ceti's cache mappings")
    code = run_lake(["cache", "get", "--package", "TauCeti", "--service", "tauceti-public",
                     "--repo", "TauCetiProject/TauCeti", "--mappings-only"], env)
    if code:
        say("fetching the mappings failed; Lake would compile Tau Ceti modules from source")
        return code
    modules = imported_modules()
    if not modules:
        say("no Tau Ceti module is imported under src; nothing more to fetch")
        return 0
    say(f"fetching oleans for those {len(modules)} Tau Ceti module(s)")
    code = run_lake(["-q", "build", *modules], env)
    if code:
        say("fetching Tau Ceti oleans failed")
    return code


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (ValueError, OSError, KeyError, subprocess.CalledProcessError) as error:
        sys.exit(f"[Tau Ceti cache] stopped: {error}")
