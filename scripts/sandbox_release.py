"""Package and verify the calculator used in the sandbox release drills."""

import hashlib
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
from urllib.request import urlopen
from zipfile import ZipFile, ZipInfo

ASSET = "sandbox-release.zip"
REPO = "haigeerlab/autopilot-sandbox"
VERSION = r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
SHA = r"[0-9a-f]{40}"
MAX_BYTES = 1024 * 1024


def fetch_asset(url):
    with urlopen(url, timeout=30) as response:
        return response.read(MAX_BYTES + 1)


class Release:
    def __init__(self, root, version, target):
        if not re.fullmatch(VERSION, version):
            raise ValueError("Expected a release version X.Y.Z")
        if not re.fullmatch(SHA, target):
            raise ValueError("Expected a full release target SHA")
        self.root = root
        self.version = version
        self.tag = f"v{version}"
        self.target = target
        self.url = f"https://github.com/{REPO}/releases/download/{self.tag}/{ASSET}"
        if self.git("rev-parse", "HEAD").decode().strip() != target:
            raise ValueError("Checkout does not match the release target")
        if self.git("show", f"{target}:src/RELEASE_VERSION").decode().strip() != version:
            raise ValueError("Version does not match src/RELEASE_VERSION at the target")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, stdin=subprocess.DEVNULL)

    def tag_locally(self):
        self.git("-c", "user.name=Autopilot Sandbox",
                 "-c", "user.email=autopilot-sandbox@users.noreply.github.com",
                 "tag", "--annotate", "--message", self.tag, "--", self.tag, self.target)

    def artifact(self):
        metadata = json.dumps({"version": self.version, "target": self.target}, sort_keys=True) + "\n"
        source = self.git("show", f"{self.target}:src/calc.py")
        stream = io.BytesIO()
        with ZipFile(stream, "w") as bundle:
            bundle.writestr(ZipInfo("release.json"), metadata)
            bundle.writestr(ZipInfo("calc.py"), source)
        data = stream.getvalue()
        if len(data) > MAX_BYTES:
            raise ValueError("Sandbox payload is too large")
        return data

    def package(self, branch):
        ref = f"refs/tags/{self.tag}"
        if self.git("cat-file", "-t", ref).strip() != b"tag":
            raise ValueError("Release tag must be annotated")
        if self.git("rev-parse", "--verify", f"{ref}^{{commit}}").decode().strip() != self.target:
            raise ValueError("Release tag does not match the target")
        self.git("check-ref-format", f"refs/heads/{branch}")
        self.git("merge-base", "--is-ancestor", self.target, f"refs/remotes/origin/{branch}")
        (self.root / ASSET).write_bytes(self.artifact())

    def installed_path(self, home):
        return home / ".autopilot" / "sandbox-releases" / f"{self.version}.zip"

    @staticmethod
    def require_match(actual, expected):
        if actual != expected:
            raise ValueError("The sandbox artifact does not match the pinned checkout")

    @staticmethod
    def read_installed(path):
        if path.is_symlink() or not path.is_file():
            raise ValueError("Sandbox installation is missing or is not a regular file")
        with path.open("rb") as installed:
            return installed.read(MAX_BYTES + 1)

    def install(self, home):
        path = self.installed_path(home)
        expected = self.artifact()
        if not path.exists() and not path.is_symlink():
            payload = fetch_asset(self.url)
            self.require_match(payload, expected)
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=path.parent) as staged:
                source = Path(staged) / ASSET
                source.write_bytes(payload)
                try:
                    os.link(source, path)
                except FileExistsError:
                    pass  # A concurrent installer won. Check the installed bytes below.
        self.require_match(self.read_installed(path), expected)
        return path

    def verify(self, home):
        path = self.installed_path(home)
        data = self.artifact()
        self.require_match(self.read_installed(path), data)
        check = ("import sys\n"
                 "sys.path.insert(0, sys.argv[1])\n"
                 "import calc\n"
                 "sys.exit(0 if calc.add(2, 3) == 5 and calc.mod(7, 3) == 1 else 1)\n")
        subprocess.run([sys.executable, "-I", "-B", "-c", check, str(path)],
                       stdin=subprocess.DEVNULL, check=True)
        return hashlib.sha256(data).hexdigest()


def main():
    if len(sys.argv) != 2 or sys.argv[1] not in {"prepare", "tag", "package", "install", "verify", "record"}:
        raise ValueError("Expected prepare, tag, package, install, verify, or record")
    command = sys.argv[1]
    if command == "package":
        tag = os.environ["RELEASE_TAG"]
        if not tag.startswith("v"):
            raise ValueError("Expected a release tag vX.Y.Z")
        release = Release(Path.cwd(), tag[1:], os.environ["RELEASE_TARGET"])
        release.package(os.environ["RELEASE_DEFAULT_BRANCH"])
    else:
        release = Release(Path.cwd(), os.environ["AUTOPILOT_RELEASE_VERSION"], os.environ["AUTOPILOT_RELEASE_TARGET"])
        if command == "tag":
            release.tag_locally()
        elif command == "install":
            release.install(Path.home())
        elif command in ("verify", "record"):
            digest = release.verify(Path.home())
            print(f"sha256={digest}")
    print(f"tag={release.tag} target={release.target}")
    if command == "record":
        print(f"https://github.com/{REPO}/releases/tag/{release.tag}")


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(f"Sandbox release stopped: {error}")
