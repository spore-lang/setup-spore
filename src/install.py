#!/usr/bin/env python3
"""Installer for spore-lang/setup-spore."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import sys
import tarfile
import tempfile
import tomllib
import urllib.error
import urllib.request


BINARIES = ("spore", "sp", "sporec", "spc", "sporex", "spx", "spore-lsp")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
SEMVER_RE = re.compile(
    r"^(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)"
    r"(?:-(alpha|beta|rc)\.(0|[1-9][0-9]*))?$"
)
SPEC_PART_RE = re.compile(r"^(==|>=|<=|>|<|=|\^)?\s*v?(.+)$")
PRE_RANK = {"alpha": 0, "beta": 1, "rc": 2}


@dataclass(frozen=True)
class SemVer:
    major: int
    minor: int
    patch: int
    pre_kind: str | None = None
    pre_num: int | None = None

    @classmethod
    def parse(cls, raw: str) -> SemVer:
        text = raw.strip().removeprefix("v")
        match = SEMVER_RE.fullmatch(text)
        if not match:
            raise ValueError(f"Invalid Spore SemVer version: {raw!r}")
        return cls(
            major=int(match.group(1)),
            minor=int(match.group(2)),
            patch=int(match.group(3)),
            pre_kind=match.group(4),
            pre_num=int(match.group(5)) if match.group(5) is not None else None,
        )

    @property
    def is_prerelease(self) -> bool:
        return self.pre_kind is not None

    def sort_key(self) -> tuple[int, int, int, int, int, int]:
        if self.pre_kind is None:
            return (self.major, self.minor, self.patch, 1, 0, 0)
        return (
            self.major,
            self.minor,
            self.patch,
            0,
            PRE_RANK[self.pre_kind],
            self.pre_num or 0,
        )

    def __str__(self) -> str:
        base = f"{self.major}.{self.minor}.{self.patch}"
        if self.pre_kind is not None:
            return f"{base}-{self.pre_kind}.{self.pre_num}"
        return base


def detect_target(
    system: str | None = None,
    machine: str | None = None,
) -> str:
    os_name = system if system is not None else platform.system()
    arch = (machine if machine is not None else platform.machine()).lower()
    if os_name == "Linux" and arch in ("x86_64", "amd64"):
        return "x86_64-unknown-linux-musl"
    if os_name == "Linux" and arch in ("aarch64", "arm64"):
        return "aarch64-unknown-linux-musl"
    if os_name == "Darwin" and arch in ("arm64", "aarch64"):
        return "aarch64-apple-darwin"
    raise ValueError(f"Unsupported platform for Spore: {os_name} {arch}")


def sha256_file(path: Path) -> str:
    with path.open("rb") as handle:
        return hashlib.file_digest(handle, "sha256").hexdigest()


def parse_checksums(text: str) -> dict[str, str]:
    entries: dict[str, str] = {}
    for line in text.splitlines():
        if not line:
            continue
        match = re.fullmatch(r"([0-9a-f]{64})  (.+)", line)
        if not match:
            raise ValueError(f"Invalid SHA256SUMS line: {line!r}")
        entries[match.group(2)] = match.group(1)
    return entries


def validate_repository(repo: str) -> str:
    cleaned = repo.strip()
    if not REPO_RE.fullmatch(cleaned):
        raise ValueError(f"Invalid GitHub repository: {repo!r}")
    return cleaned


def github_get_json(url: str, token: str) -> object:
    headers = {
        "Accept": "application/vnd.github+json",
        "User-Agent": "spore-lang-setup-spore/1",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if token:
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=60) as response:
        return json.loads(response.read().decode("utf-8"))


def fetch_releases(repo: str, token: str, api_base: str) -> list[dict[str, object]]:
    url = f"{api_base.rstrip('/')}/repos/{repo}/releases?per_page=50"
    data = github_get_json(url, token)
    if not isinstance(data, list):
        raise ValueError(f"Unexpected GitHub releases response for {repo}")
    return [item for item in data if isinstance(item, dict) and not item.get("draft")]


def fetch_latest_stable_tag(repo: str, token: str, api_base: str) -> str:
    url = f"{api_base.rstrip('/')}/repos/{repo}/releases/latest"
    try:
        data = github_get_json(url, token)
    except urllib.error.HTTPError as err:
        if err.code == 404:
            raise ValueError(
                f"No stable release found for {repo}. "
                "Specify an explicit version (e.g. '0.0.1-alpha.1') or version: 'prerelease'."
            ) from err
        raise
    if not isinstance(data, dict) or not isinstance(data.get("tag_name"), str):
        raise ValueError(f"Unexpected latest release response for {repo}")
    return data["tag_name"]


def matches_specifier(candidate: SemVer, specifier: str) -> bool:
    parts = [part.strip() for part in specifier.split(",") if part.strip()]
    if not parts:
        raise ValueError(f"Empty version specifier: {specifier!r}")

    key = candidate.sort_key()
    allow_prerelease = False
    constraints: list[tuple[str, SemVer]] = []
    for part in parts:
        match = SPEC_PART_RE.fullmatch(part)
        if not match:
            raise ValueError(f"Unsupported version specifier clause: {part!r}")
        op = match.group(1) or "="
        target = SemVer.parse(match.group(2))
        if target.is_prerelease:
            allow_prerelease = True
        constraints.append((op, target))

    if candidate.is_prerelease and not allow_prerelease:
        return False

    for op, target in constraints:
        tkey = target.sort_key()
        if op in ("=", "=="):
            if key != tkey:
                return False
        elif op == ">=":
            if key < tkey:
                return False
        elif op == "<=":
            if key > tkey:
                return False
        elif op == ">":
            if key <= tkey:
                return False
        elif op == "<":
            if key >= tkey:
                return False
        elif op == "^":
            if key < tkey:
                return False
            if target.major > 0:
                upper = SemVer(target.major + 1, 0, 0).sort_key()
            elif target.minor > 0:
                upper = SemVer(0, target.minor + 1, 0).sort_key()
            else:
                upper = SemVer(0, 0, target.patch + 1).sort_key()
            if key >= upper:
                return False
        else:
            raise ValueError(f"Unsupported version operator: {op!r}")
    return True


def read_version_file(path_str: str) -> str:
    path = Path(path_str)
    if not path.is_file():
        raise ValueError(f"Version file not found: {path}")
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".toml":
        data = tomllib.loads(text)
        raw = data.get("requires-spore")
        if raw is None and isinstance(data.get("package"), dict):
            raw = data["package"].get("requires-spore")
        if not isinstance(raw, str) or not raw.strip():
            raise ValueError(f"No 'requires-spore' field found in {path}")
        return raw.strip()

    for line in text.splitlines():
        stripped = line.split("#", 1)[0].strip()
        if stripped:
            return stripped
    raise ValueError(f"Version file {path} is empty")


def resolve_version(
    version_input: str,
    version_file: str,
    repo: str,
    token: str,
    api_base: str = "https://api.github.com",
) -> str:
    spec = version_input.strip()
    if not spec and version_file.strip():
        spec = read_version_file(version_file.strip())
    if not spec:
        spec = "latest"

    if spec == "latest":
        return str(SemVer.parse(fetch_latest_stable_tag(repo, token, api_base)))

    if spec == "prerelease":
        releases = fetch_releases(repo, token, api_base)
        candidates: list[SemVer] = []
        for release in releases:
            tag = release.get("tag_name")
            if isinstance(tag, str):
                try:
                    candidates.append(SemVer.parse(tag))
                except ValueError:
                    continue
        if not candidates:
            raise ValueError(f"No published Spore releases found in {repo}")
        return str(max(candidates, key=lambda ver: ver.sort_key()))

    if "," not in spec:
        exact_match = re.fullmatch(r"(?:==|=)?\s*v?(.+)", spec)
        if exact_match:
            try:
                return str(SemVer.parse(exact_match.group(1)))
            except ValueError:
                pass

    releases = fetch_releases(repo, token, api_base)
    matching: list[SemVer] = []
    for release in releases:
        tag = release.get("tag_name")
        if not isinstance(tag, str):
            continue
        try:
            parsed = SemVer.parse(tag)
        except ValueError:
            continue
        if matches_specifier(parsed, spec):
            matching.append(parsed)
    if not matching:
        raise ValueError(f"No release in {repo} matches version specifier {spec!r}")
    return str(max(matching, key=lambda ver: ver.sort_key()))


def download_file(base_url: str, filename: str, dest: Path, token: str) -> None:
    if base_url.startswith("file://"):
        src = Path(base_url.removeprefix("file://")) / filename
        if not src.is_file():
            raise ValueError(f"Release asset not found: {src}")
        shutil.copy2(src, dest)
        return
    if not base_url.startswith("https://"):
        raise ValueError(f"Refusing non-HTTPS release base URL: {base_url!r}")
    url = f"{base_url.rstrip('/')}/{filename}"
    headers = {"User-Agent": "spore-lang-setup-spore/1"}
    if token and url.startswith(("https://github.com/", "https://api.github.com/")):
        headers["Authorization"] = f"Bearer {token}"
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=120) as response, dest.open("wb") as out:
        shutil.copyfileobj(response, out)


def install_spore(
    env: dict[str, str],
    *,
    target: str | None = None,
    api_base: str = "https://api.github.com",
) -> tuple[str, Path, bool]:
    repo = validate_repository(env.get("INPUT_REPOSITORY") or "spore-lang/spore")
    token = (env.get("INPUT_TOKEN") or "").strip()
    version = resolve_version(
        env.get("INPUT_VERSION") or "",
        env.get("INPUT_VERSION_FILE") or "",
        repo,
        token,
        api_base=api_base,
    )

    resolved_target = target or detect_target()
    tag = f"v{version}"
    asset = f"spore-{version}-{resolved_target}.tar.gz"
    base_url = (
        env.get("INPUT_BASE_URL") or f"https://github.com/{repo}/releases/download/{tag}"
    ).strip()

    tool_cache = Path(
        env.get("RUNNER_TOOL_CACHE") or env.get("RUNNER_TEMP") or tempfile.gettempdir()
    ).resolve()
    bin_dir = tool_cache / "spore" / version / resolved_target / "bin"
    if "\n" in str(bin_dir) or "\r" in str(bin_dir):
        raise ValueError(f"Invalid cache path: {bin_dir!r}")

    cache_hit = all(
        (bin_dir / binary).is_file() and os.access(bin_dir / binary, os.X_OK)
        for binary in BINARIES
    )
    if not cache_hit:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            archive_path = tmp_path / asset
            sums_path = tmp_path / "SHA256SUMS"
            download_file(base_url, asset, archive_path, token)
            download_file(base_url, "SHA256SUMS", sums_path, token)

            checksums = parse_checksums(sums_path.read_text(encoding="utf-8"))
            expected = checksums.get(asset)
            if not expected:
                raise ValueError(f"SHA256SUMS does not contain {asset}")
            actual = sha256_file(archive_path)
            if actual != expected:
                raise ValueError(
                    f"SHA-256 mismatch for {asset}: expected {expected}, got {actual}"
                )

            unpack_dir = tmp_path / "unpack"
            unpack_dir.mkdir()
            with tarfile.open(archive_path, mode="r:gz") as archive:
                archive.extractall(unpack_dir, filter="data")

            src_bin = unpack_dir / f"spore-{version}-{resolved_target}" / "bin"
            for name in BINARIES:
                if not (src_bin / name).is_file():
                    raise ValueError(f"Archive {asset} is missing binary {name}")

            bin_dir.mkdir(parents=True, exist_ok=True)
            for name in BINARIES:
                src = src_bin / name
                dst = bin_dir / name
                tmp_dst = bin_dir / f".{name}.tmp.{os.getpid()}"
                shutil.copy2(src, tmp_dst)
                tmp_dst.chmod(0o755)
                tmp_dst.replace(dst)

    if github_path := env.get("GITHUB_PATH"):
        with Path(github_path).open("a", encoding="utf-8") as handle:
            handle.write(f"{bin_dir}\n")
    if github_output := env.get("GITHUB_OUTPUT"):
        with Path(github_output).open("a", encoding="utf-8") as handle:
            handle.write(
                f"version={version}\n"
                f"bin_dir={bin_dir}\n"
                f"cache_hit={'true' if cache_hit else 'false'}\n"
            )

    return version, bin_dir, cache_hit


def main() -> int:
    try:
        version, bin_dir, cache_hit = install_spore(dict(os.environ))
        state = "cache" if cache_hit else "download"
        print(f"Installed Spore {version} ({state}) to {bin_dir}")
        return 0
    except (OSError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
