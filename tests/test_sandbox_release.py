"""Exercise the sandbox release contract without GitHub or the real home."""

import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))

import sandbox_release as release


class SandboxReleaseTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.area = Path(temp.name)
        self.repo = self.area / "checkout"
        self.home = self.area / "home"
        self.home.mkdir()
        (self.repo / "src").mkdir(parents=True)
        self.environment = dict(os.environ, HOME=str(self.home), GIT_CONFIG_NOSYSTEM="1",
                                GIT_CONFIG_GLOBAL=os.devnull)
        self.git("init", "-q")
        self.git("symbolic-ref", "HEAD", "refs/heads/main")
        shutil.copyfile(ROOT / "src/calc.py", self.repo / "src/calc.py")
        (self.repo / "src/RELEASE_VERSION").write_text("0.1.0\n")
        self.git("add", "src")
        self.git("-c", "user.name=Sandbox test", "-c", "user.email=test@example.invalid",
                 "commit", "-qm", "test fixture")
        self.target = self.git("rev-parse", "HEAD").strip()
        self.git("update-ref", "refs/remotes/origin/main", self.target)
        self.environment.update(AUTOPILOT_RELEASE_VERSION="0.1.0", AUTOPILOT_RELEASE_TARGET=self.target)

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.repo, env=self.environment, text=True,
                                       stderr=subprocess.PIPE)

    def entry(self, command, *, succeeds=True):
        result = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/sandbox_release.py"), command],
                                cwd=self.repo, env=self.environment, capture_output=True, text=True)
        self.assertEqual(result.returncode == 0, succeeds, result.stdout + result.stderr)
        return result

    def test_annotated_tag_and_package_match_fixed_target(self):
        self.entry("prepare")
        self.entry("tag")
        self.assertEqual(self.git("cat-file", "-t", "v0.1.0").strip(), "tag")
        self.assertEqual(self.git("rev-parse", "v0.1.0^{commit}").strip(), self.target)
        self.environment.update(RELEASE_TAG="v0.1.0", RELEASE_TARGET=self.target, RELEASE_DEFAULT_BRANCH="main")
        self.entry("package")
        self.assertEqual((self.repo / release.ASSET).read_bytes(),
                         release.Release(self.repo, "0.1.0", self.target).artifact())

    def test_tag_rejects_invalid_or_mismatched_version(self):
        for version in ("0.1.0-rc.1", "00.1.0", "0.1.1"):
            with self.subTest(version=version):
                self.environment["AUTOPILOT_RELEASE_VERSION"] = version
                self.entry("tag", succeeds=False)
        self.assertEqual(self.git("tag").strip(), "")

    def test_package_rejects_lightweight_tag_and_wrong_target(self):
        self.git("tag", "v0.1.0")
        self.environment.update(RELEASE_TAG="v0.1.0", RELEASE_TARGET=self.target, RELEASE_DEFAULT_BRANCH="main")
        self.entry("package", succeeds=False)
        self.git("tag", "-d", "v0.1.0")
        self.entry("tag")
        self.environment["RELEASE_TARGET"] = "0" * 40
        self.entry("package", succeeds=False)
        self.assertFalse((self.repo / release.ASSET).exists())

    def test_install_is_idempotent_and_verifies_installed_code(self):
        candidate = release.Release(self.repo, "0.1.0", self.target)
        with patch.object(release, "fetch_asset", return_value=candidate.artifact()) as fetch:
            installed = candidate.install(self.home)
            self.assertEqual(candidate.install(self.home), installed)
        fetch.assert_called_once_with(candidate.url)
        candidate.verify(self.home)
        self.assertEqual(installed.parent.parent, self.home / ".autopilot")
        installed.write_bytes(b"unexpected content")
        with self.assertRaisesRegex(ValueError, "does not match"):
            candidate.verify(self.home)
        with self.assertRaisesRegex(ValueError, "does not match"):
            candidate.install(self.home)
        self.assertEqual(installed.read_bytes(), b"unexpected content")

    def test_install_rejects_wrong_bytes_before_writing(self):
        candidate = release.Release(self.repo, "0.1.0", self.target)
        with patch.object(release, "fetch_asset", return_value=b"unexpected content"):
            with self.assertRaisesRegex(ValueError, "does not match"):
                candidate.install(self.home)
        self.assertFalse((self.home / ".autopilot").exists())

    def test_package_requires_tag_to_be_on_remote_default_branch(self):
        sibling = subprocess.check_output(["git", "commit-tree", "HEAD^{tree}", "-m", "other root"],
                                          cwd=self.repo, env=dict(self.environment,
                                                                 GIT_AUTHOR_NAME="Test", GIT_AUTHOR_EMAIL="test@example.invalid",
                                                                 GIT_COMMITTER_NAME="Test", GIT_COMMITTER_EMAIL="test@example.invalid"),
                                          text=True).strip()
        self.entry("tag")
        self.git("update-ref", "refs/remotes/origin/main", sibling)
        self.environment.update(RELEASE_TAG="v0.1.0", RELEASE_TARGET=self.target, RELEASE_DEFAULT_BRANCH="main")
        self.entry("package", succeeds=False)
        self.assertFalse((self.repo / release.ASSET).exists())
