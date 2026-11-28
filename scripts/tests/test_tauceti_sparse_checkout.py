#!/usr/bin/env python3
"""Checks `scripts/tauceti-sparse-checkout.py` against a small Git repository that stands in for
Tau Ceti; no network calls.
"""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

SCRIPTS = Path(__file__).resolve().parents[1]
# Git as on a runner: without the settings of whoever runs the test.
ENV = {**os.environ, "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1"}


def git(directory, *args):
    return subprocess.run(["git", "-C", str(directory), *args], env=ENV, check=True,
                          stdout=subprocess.PIPE, text=True).stdout.strip()


class SparseCheckout(unittest.TestCase):
    def setUp(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        # The stand-in for Tau Ceti: `One` imports `Two`, and nothing imports `Unused`.
        upstream = tmp / "upstream"
        files = {
            "lakefile.toml": 'name = "TauCeti"\n',
            "TauCeti/X/One.lean": "module\n\npublic import TauCeti.X.Two\nimport Mathlib.Init\n",
            "TauCeti/X/Two.lean": "module\n",
            "TauCeti/Y/Unused.lean": "module\n",
        }
        for name, text in files.items():
            (upstream / name).parent.mkdir(parents=True, exist_ok=True)
            (upstream / name).write_text(text)
        git(upstream, "init", "-q")
        git(upstream, "add", ".")
        git(upstream, "-c", "user.name=test", "-c", "user.email=test@example.invalid",
            "commit", "-q", "-m", "files")
        # As GitHub does, serve fetches without file contents and fetches of single objects.
        git(upstream, "config", "uploadpack.allowFilter", "true")
        git(upstream, "config", "uploadpack.allowAnySHA1InWant", "true")
        self.rev = git(upstream, "rev-parse", "HEAD")
        # The stand-in for this project: one file, which imports `One`.
        self.root = tmp / "project"
        (self.root / "scripts").mkdir(parents=True)
        for name in ("tauceti-sparse-checkout.py", "tauceti-cache-get.py"):
            shutil.copy(SCRIPTS / name, self.root / "scripts" / name)
        (self.root / "src").mkdir()
        (self.root / "src" / "A.lean").write_text("module\n\nimport TauCeti.X.One\n")
        (self.root / "lake-manifest.json").write_text(json.dumps({"packages": [
            {"name": "TauCeti", "url": upstream.as_uri(), "rev": self.rev}]}))
        self.package = self.root / ".lake" / "packages" / "TauCeti"

    def run_script(self):
        script = self.root / "scripts" / "tauceti-sparse-checkout.py"
        return subprocess.run([sys.executable, "-I", str(script)], env=ENV, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT)

    def test_checks_out_the_modules_that_src_needs(self):
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stdout)
        files = sorted(str(path.relative_to(self.package)) for path in self.package.rglob("*")
                       if path.is_file() and ".git" not in path.parts)
        self.assertEqual(files, ["TauCeti/X/One.lean", "TauCeti/X/Two.lean", "lakefile.toml"])
        # What Lake looks at before it leaves a package as it is.
        self.assertEqual(git(self.package, "rev-parse", "HEAD"), self.rev)
        git(self.package, "diff", "--exit-code", "HEAD")

    def test_leaves_an_existing_package_as_it_is(self):
        self.package.mkdir(parents=True)
        done = self.run_script()
        self.assertEqual(done.returncode, 0, done.stdout)
        self.assertEqual(list(self.package.iterdir()), [])

    def test_stops_and_leaves_nothing_if_a_module_has_no_source(self):
        (self.root / "src" / "A.lean").write_text("module\n\nimport TauCeti.X.Missing\n")
        done = self.run_script()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("TauCeti.X.Missing is imported", done.stdout)
        self.assertFalse(self.package.exists())


if __name__ == "__main__":
    unittest.main()
