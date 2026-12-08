"""Where a project's code runs: the one interface every agent uses to execute tests.

An agent never runs code itself. It hands an environment a set of patches (unified diffs,
applied with git) and file overlays (path -> new content, e.g. a generated test or a
candidate fix) and the tests to run. The environment runs them in the project's own setup
and reports each test's outcome. The original files are never modified.

Implementations:
* DockerEnv: a container image that holds the project at a fixed commit with its
  dependencies installed (SWE-rebench task images; later, an image of the user's product).
  Every run gets a fresh container with networking off, so generated code can't reach the
  network or leave changes behind.
* LocalEnv: a directory on this machine with an interpreter to run pytest with. Each run
  works on a fresh copy of the directory.

Order inside a run: patches first (so they apply to the original files), then overlays
(so a generated file always wins), then the tests. Test outcomes are read from pytest's
`-rA` summary lines (PASSED/FAILED/ERROR/SKIPPED <test id>).
"""

from __future__ import annotations

import io
import re
import shlex
import shutil
import subprocess
import tarfile
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol

from pydantic import BaseModel

DEFAULT_DOCKER = Path.home() / "AppData/Local/Programs/DockerDesktop/resources/bin/docker.exe"
STAGE = "/tmp/review_stage"  # inside the container: patches/ and overlay/ are copied here
# the id runs to " - <message>" or the end of the line; parametrised ids may contain spaces
_SUMMARY = re.compile(r"^(PASSED|FAILED|ERROR|SKIPPED|XFAIL|XPASS)\s+(.+?)(?:\s+-\s.*)?$")
_KIND = {"PASSED": "passed", "XPASS": "passed", "FAILED": "failed", "ERROR": "error",
         "SKIPPED": "skipped", "XFAIL": "skipped"}


class RunResult(BaseModel):
    exit_code: int | None  # None: timed out
    output: str
    seconds: float
    tests: dict[str, str] = {}  # test id -> passed / failed / error / skipped

    @property
    def timed_out(self) -> bool:
        return self.exit_code is None

    def status(self, test_id: str) -> str:
        """Outcome of one test; "missing" if pytest never reported it (e.g. collection failed)."""
        if test_id in self.tests:
            return self.tests[test_id]
        # pytest may report a parametrised or class test under a longer id
        hits = {v for k, v in self.tests.items() if k.startswith(test_id + "[") or k.startswith(test_id + "::")}
        if not hits:
            return "missing"
        return "failed" if hits & {"failed", "error"} else "passed"


def parse_pytest_summary(output: str) -> dict[str, str]:
    tests: dict[str, str] = {}
    for line in output.splitlines():
        m = _SUMMARY.match(line.strip())
        if m:
            tests[m.group(2)] = _KIND[m.group(1)]
    return tests


class ProjectEnv(Protocol):
    def read_file(self, path: str) -> str | None: ...

    def grep(self, text: str, limit: int = 20) -> list[str]:
        """Paths of Python files that contain `text`."""
        ...

    def run_tests(self, test_ids: list[str], overlay: dict[str, str] | None = None,
                  patches: list[str] | None = None, timeout_s: int = 300) -> RunResult: ...


def _ensure_newline(text: str) -> str:
    return text if text.endswith("\n") else text + "\n"


def _tar(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for path, text in files.items():
            data = text.encode("utf-8")
            info = tarfile.TarInfo(path.lstrip("/"))
            info.size = len(data)
            info.mode = 0o644
            info.mtime = int(time.time())
            tar.addfile(info, io.BytesIO(data))
    return buf.getvalue()


@dataclass
class DockerEnv:
    image: str
    workdir: str = "/testbed"
    setup: str = "source /opt/conda/etc/profile.d/conda.sh && conda activate testbed"
    test_cmd: str = "pytest -rA --tb=short -p no:cacheprovider"
    docker: Path = DEFAULT_DOCKER
    network: bool = False
    _file_cache: dict[str, str | None] = field(default_factory=dict, init=False)

    def _docker(self, *args: str, stdin: bytes | None = None,
                timeout: int | None = None) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run([str(self.docker), *args], input=stdin, capture_output=True, timeout=timeout,
                              check=False)

    def ensure_image(self, timeout_s: int = 3600) -> None:
        if self._docker("image", "inspect", self.image).returncode != 0:
            pulled = self._docker("pull", "-q", self.image, timeout=timeout_s)
            if pulled.returncode != 0:
                raise RuntimeError(f"docker pull {self.image} failed: {pulled.stderr.decode(errors='replace')[:500]}")

    def shell(self, script: str, overlay: dict[str, str] | None = None, patches: list[str] | None = None,
              timeout_s: int = 300) -> RunResult:
        """Run a bash script in a fresh container, after applying `patches` and writing `overlay`."""
        self.ensure_image()
        staged = {f"patches/{i}.patch": _ensure_newline(p) for i, p in enumerate(patches or [])}
        staged |= {f"overlay/{k}": v for k, v in (overlay or {}).items()}
        steps = [self.setup]
        steps += [f"git apply --whitespace=nowarn {STAGE}/patches/{i}.patch" for i in range(len(patches or []))]
        if overlay:
            steps.append(f"cp -r {STAGE}/overlay/. {shlex.quote(self.workdir)}/")
        steps.append(script)
        create = ["create", "-w", self.workdir]
        if not self.network:
            create += ["--network", "none"]
        made = self._docker(*create, self.image, "bash", "-c", " && ".join(steps))
        if made.returncode != 0:
            raise RuntimeError(f"docker create failed: {made.stderr.decode(errors='replace')[:500]}")
        cid = made.stdout.decode().strip()
        start = time.perf_counter()
        try:
            if staged:
                # `docker cp -` needs the target folder to exist, so the tar carries the stage folder itself.
                tar = _tar({f"review_stage/{k}": v for k, v in staged.items()})
                copied = self._docker("cp", "-", f"{cid}:/tmp", stdin=tar)
                if copied.returncode != 0:
                    raise RuntimeError(f"docker cp failed: {copied.stderr.decode(errors='replace')[:500]}")
            try:
                ran = self._docker("start", "-a", cid, timeout=timeout_s)
                exit_code: int | None = ran.returncode
                output = (ran.stdout + ran.stderr).decode("utf-8", errors="replace")
            except subprocess.TimeoutExpired:
                exit_code, output = None, f"timed out after {timeout_s}s"
        finally:
            self._docker("rm", "-f", cid)
        return RunResult(exit_code=exit_code, output=output, seconds=time.perf_counter() - start,
                         tests=parse_pytest_summary(output))

    def read_file(self, path: str) -> str | None:
        if path not in self._file_cache:
            r = self.shell(f"cat -- {shlex.quote(path)}", timeout_s=120)
            self._file_cache[path] = r.output if r.exit_code == 0 else None
        return self._file_cache[path]

    def grep(self, text: str, limit: int = 20) -> list[str]:
        key = f"grep:{text}"
        if key not in self._file_cache:
            cmd = f"grep -rlF --include='*.py' -e {shlex.quote(text)} . | sed 's|^./||' | sort | head -n {limit}"
            r = self.shell(cmd, timeout_s=120)
            self._file_cache[key] = r.output if r.exit_code == 0 else ""
        return [x for x in (self._file_cache[key] or "").splitlines() if x.strip()]

    def run_tests(self, test_ids: list[str], overlay: dict[str, str] | None = None,
                  patches: list[str] | None = None, timeout_s: int = 300) -> RunResult:
        ids = " ".join(shlex.quote(t) for t in test_ids)
        return self.shell(f"{self.test_cmd} {ids}", overlay, patches, timeout_s)


@dataclass
class LocalEnv:
    """A project directory on this machine. Runs happen in a throwaway copy of it."""

    root: Path
    python: str
    test_cmd: tuple[str, ...] = ("-m", "pytest", "-rA", "--tb=short", "-p", "no:cacheprovider")

    def read_file(self, path: str) -> str | None:
        p = self.root / path
        return p.read_text(encoding="utf-8") if p.is_file() else None

    def grep(self, text: str, limit: int = 20) -> list[str]:
        hits = []
        for p in sorted(self.root.rglob("*.py")):
            try:
                if text in p.read_text(encoding="utf-8", errors="replace"):
                    hits.append(p.relative_to(self.root).as_posix())
            except OSError:
                continue
            if len(hits) >= limit:
                break
        return hits

    def run_tests(self, test_ids: list[str], overlay: dict[str, str] | None = None,
                  patches: list[str] | None = None, timeout_s: int = 300) -> RunResult:
        with tempfile.TemporaryDirectory(prefix="review-env-") as tmp:
            work = Path(tmp) / "project"
            shutil.copytree(self.root, work, ignore=shutil.ignore_patterns("__pycache__", ".git"))
            for i, patch in enumerate(patches or []):
                pf = Path(tmp) / f"{i}.patch"
                pf.write_text(_ensure_newline(patch), encoding="utf-8")
                applied = subprocess.run(["git", "apply", "--whitespace=nowarn", str(pf)], cwd=work,
                                         capture_output=True, check=False)
                if applied.returncode != 0:
                    return RunResult(exit_code=applied.returncode, seconds=0.0,
                                     output="git apply failed: " + applied.stderr.decode(errors="replace"))
            for path, text in (overlay or {}).items():
                target = work / path
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(text, encoding="utf-8")
            start = time.perf_counter()
            try:
                ran = subprocess.run([self.python, *self.test_cmd, *test_ids], cwd=work, capture_output=True,
                                     timeout=timeout_s, check=False)
                exit_code: int | None = ran.returncode
                output = (ran.stdout + ran.stderr).decode("utf-8", errors="replace")
            except subprocess.TimeoutExpired:
                exit_code, output = None, f"timed out after {timeout_s}s"
            return RunResult(exit_code=exit_code, output=output, seconds=time.perf_counter() - start,
                             tests=parse_pytest_summary(output))
