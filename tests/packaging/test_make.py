"""Exercise the checkout commands without invoking any host operations."""
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

SOURCE = Path(os.getenv("AI_FACTORY_SOURCE") or Path(__file__).resolve().parents[2])


@unittest.skipUnless((SOURCE / "Makefile").is_file(), "checkout only")
class Make(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in ("Makefile", ".env.example", ".gitignore"):
            shutil.copyfile(SOURCE / name, self.root / name)
        fake = self.root / "python3"
        fake.write_text(f"#!{sys.executable}\nimport sys,json,os\nprint(json.dumps(sys.argv[1:]))\n")
        fake.chmod(0o700)
        self.env = dict(PATH=str(self.root) + ":" + os.environ["PATH"], HOME=str(self.root / "test home"))

    def make(self, *args, ok=True):
        result = subprocess.run(["make", *args], cwd=self.root, env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, ok, result)
        return result.stdout if ok else result.stderr

    def test_targets(self):
        help_text = self.make()
        self.assertEqual(help_text, self.make("help"))
        self.assertIn("cp .env.example .env", self.make("setup", ok=False))
        self.assertEqual(json.loads(self.make("test")), ["-B", "tools/run_tests.py", "--changed", "main"])
        kit = "/test kit"
        (self.root / ".env").write_text("KIT=/test kit\nPROJECT=/test project\n")
        self.make("apply", ok=False)
        paths = ["--home", self.env["HOME"], "--kit", kit]
        host = ["-I", "-B", "tools/bootstrap_host.py"]
        modules = json.loads((SOURCE / "tests/modules.json").read_text())["modules"]
        package = modules["scanners"]["paths"][0]
        scan = ["-I", "-B", kit + "-" + package + "factory-scan"]
        expected = {
            "setup": host + ["setup", *paths],
            "update": host + ["setup", *paths],
            "apply ID=xyz": host + ["setup", *paths, "--apply", "--preview-id", "xyz", "--exclusive-window"],
            "check": host + ["check", *paths],
            "status": ["-I", "-B", "-c", 'import json,sys; print(json.load(open(sys.argv[1]))["version"])',
                       kit + "/.ai-factory-state/installed.json"],
            "scan": scan + ["scan", "--project", "/test project"],
            "scanner-install": scan + ["install"],
            "update-db": scan + ["update-db"],
        }
        for target, args in expected.items():
            self.assertIn(target.split()[0], help_text)
            lines = self.make(*target.split()).splitlines()
            self.assertEqual(json.loads(lines[-1]), args)
            self.assertEqual(len(lines), 2 if target == "update" else 1)
        self.assertEqual(json.loads(self.make("check", "KIT=/other kit"))[-1], "/other kit")
        (self.root / ".env").unlink()
        self.env["KIT"] = kit
        self.assertEqual(json.loads(self.make("check")), expected["check"])

    def test_example(self):
        example = (self.root / ".env.example").read_text()
        make = (self.root / "Makefile").read_text()
        keys = set(re.findall(r"^#? ?([A-Z_]+)=", example, re.M))
        self.assertEqual(keys, set(re.search(r"^export (.+)$", make, re.M)[1].split()))
        self.assertEqual(keys, set(re.findall(r"\$\$\{?([A-Z_]+)", make)) - {"HOME"} | {"SCANNER_HOME"})
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True, env=self.env)
        for name, code in [(".env", 0), (".env.example", 1)]:
            check = subprocess.run(["git", "check-ignore", name], cwd=self.root, env=self.env)
            self.assertEqual(check.returncode, code)
