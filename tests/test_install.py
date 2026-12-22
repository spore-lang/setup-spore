"""Unit tests for spore-lang/setup-spore installer."""

from __future__ import annotations

import hashlib
import io
import json
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
from unittest import mock
import urllib.error


sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
import install  # noqa: E402


def build_fake_bundle(
    bundle_dir: Path,
    version: str,
    target: str,
    *,
    binaries: tuple[str, ...] = install.BINARIES,
    corrupt_checksum: bool = False,
) -> Path:
    bundle_dir.mkdir(parents=True, exist_ok=True)
    asset = f"spore-{version}-{target}.tar.gz"
    archive_path = bundle_dir / asset
    root_dir = f"spore-{version}-{target}"

    with tarfile.open(archive_path, mode="w:gz") as tar:
        for name in binaries:
            body = f"#!/bin/sh\necho '{name} {version}'\n".encode("utf-8")
            info = tarfile.TarInfo(name=f"{root_dir}/bin/{name}")
            info.size = len(body)
            info.mode = 0o755
            tar.addfile(info, io.BytesIO(body))

    digest = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    if corrupt_checksum:
        digest = "0" * 64
    (bundle_dir / "SHA256SUMS").write_text(f"{digest}  {asset}\n", encoding="utf-8")
    return archive_path


class FakeResponse:
    def __init__(self, payload: object) -> None:
        self._bytes = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._bytes

    def __enter__(self) -> FakeResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


class InstallSporeTests(unittest.TestCase):
    def test_semver_ordering_and_specifiers(self) -> None:
        ordered = [
            "0.0.1-alpha.1",
            "0.0.1-alpha.2",
            "0.0.1-beta.1",
            "0.0.1-rc.1",
            "0.0.1",
            "0.0.2",
            "0.1.0",
            "1.0.0",
        ]
        parsed = [install.SemVer.parse(item) for item in ordered]
        self.assertEqual(
            [str(ver) for ver in sorted(parsed, key=lambda v: v.sort_key())],
            ordered,
        )

        self.assertTrue(
            install.matches_specifier(
                install.SemVer.parse("0.0.1-alpha.2"), ">=0.0.1-alpha.1, <0.1.0"
            )
        )
        self.assertFalse(
            install.matches_specifier(
                install.SemVer.parse("0.0.1-alpha.1"), ">=0.0.1"
            )
        )
        self.assertTrue(
            install.matches_specifier(install.SemVer.parse("0.2.5"), "^0.2.0")
        )
        self.assertFalse(
            install.matches_specifier(install.SemVer.parse("0.3.0"), "^0.2.0")
        )

    def test_detect_target(self) -> None:
        self.assertEqual(
            install.detect_target("Linux", "x86_64"), "x86_64-unknown-linux-musl"
        )
        self.assertEqual(
            install.detect_target("Linux", "aarch64"), "aarch64-unknown-linux-musl"
        )
        self.assertEqual(
            install.detect_target("Darwin", "arm64"), "aarch64-apple-darwin"
        )
        with self.assertRaises(ValueError):
            install.detect_target("Windows", "AMD64")

    def test_install_from_file_bundle_and_cache_hit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            bundle = tmp_path / "bundle"
            target = "x86_64-unknown-linux-musl"
            build_fake_bundle(bundle, "0.0.1-alpha.1", target)

            cache = tmp_path / "tool-cache"
            github_path = tmp_path / "github_path"
            github_output = tmp_path / "github_output"
            env = {
                "INPUT_VERSION": "v0.0.1-alpha.1",
                "INPUT_BASE_URL": f"file://{bundle}",
                "RUNNER_TOOL_CACHE": str(cache),
                "GITHUB_PATH": str(github_path),
                "GITHUB_OUTPUT": str(github_output),
            }

            version, bin_dir, cache_hit = install.install_spore(env, target=target)
            self.assertEqual(version, "0.0.1-alpha.1")
            self.assertFalse(cache_hit)
            for name in install.BINARIES:
                self.assertTrue((bin_dir / name).is_file())
            self.assertIn(str(bin_dir), github_path.read_text(encoding="utf-8"))
            self.assertIn(
                "cache_hit=false\n", github_output.read_text(encoding="utf-8")
            )

            # Remove source bundle to prove the second run uses only tool cache.
            for item in bundle.iterdir():
                item.unlink()
            github_output.write_text("", encoding="utf-8")
            version2, bin_dir2, cache_hit2 = install.install_spore(env, target=target)
            self.assertEqual(version2, "0.0.1-alpha.1")
            self.assertEqual(bin_dir2, bin_dir)
            self.assertTrue(cache_hit2)
            self.assertIn(
                "cache_hit=true\n", github_output.read_text(encoding="utf-8")
            )

    def test_rejects_checksum_mismatch_and_missing_binary(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            target = "aarch64-apple-darwin"

            bad_sum = tmp_path / "bad-sum"
            build_fake_bundle(bad_sum, "0.0.1-alpha.1", target, corrupt_checksum=True)
            with self.assertRaisesRegex(ValueError, "SHA-256 mismatch"):
                install.install_spore(
                    {
                        "INPUT_VERSION": "0.0.1-alpha.1",
                        "INPUT_BASE_URL": f"file://{bad_sum}",
                        "RUNNER_TOOL_CACHE": str(tmp_path / "cache-1"),
                    },
                    target=target,
                )

            incomplete = tmp_path / "incomplete"
            build_fake_bundle(
                incomplete, "0.0.1-alpha.1", target, binaries=("spore", "sp")
            )
            with self.assertRaisesRegex(ValueError, "missing binary"):
                install.install_spore(
                    {
                        "INPUT_VERSION": "0.0.1-alpha.1",
                        "INPUT_BASE_URL": f"file://{incomplete}",
                        "RUNNER_TOOL_CACHE": str(tmp_path / "cache-2"),
                    },
                    target=target,
                )

    def test_version_file_and_release_resolution(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            dotfile = tmp_path / ".spore-version"
            dotfile.write_text("# pin\nv0.0.1-alpha.1\n", encoding="utf-8")
            self.assertEqual(
                install.resolve_version("", str(dotfile), "spore-lang/spore", ""),
                "0.0.1-alpha.1",
            )

            manifest = tmp_path / "spore.toml"
            manifest.write_text(
                'name = "demo"\nrequires-spore = ">=0.0.1-alpha.1, <0.1.0"\n',
                encoding="utf-8",
            )
            releases = [
                {"tag_name": "archive/bootstrap-v0", "draft": False},
                {"tag_name": "v0.0.1-alpha.1", "draft": False},
                {"tag_name": "v0.0.1-alpha.2", "draft": False},
                {"tag_name": "v0.1.0", "draft": False},
                {"tag_name": "v0.0.2", "draft": True},
            ]
            with mock.patch("urllib.request.urlopen", return_value=FakeResponse(releases)):
                self.assertEqual(
                    install.resolve_version("", str(manifest), "spore-lang/spore", ""),
                    "0.0.1-alpha.2",
                )
                self.assertEqual(
                    install.resolve_version("prerelease", "", "spore-lang/spore", ""),
                    "0.1.0",
                )

            not_found = urllib.error.HTTPError(
                "https://api.github.com/repos/spore-lang/spore/releases/latest",
                404,
                "Not Found",
                {},  # type: ignore[arg-type]
                None,
            )
            with mock.patch("urllib.request.urlopen", side_effect=not_found):
                with self.assertRaisesRegex(ValueError, "prerelease"):
                    install.resolve_version("latest", "", "spore-lang/spore", "")

    def test_rejects_invalid_repo_and_insecure_url(self) -> None:
        with self.assertRaises(ValueError):
            install.validate_repository("spore-lang/spore/evil")
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaisesRegex(ValueError, "non-HTTPS"):
                install.download_file(
                    "http://example.invalid/releases",
                    "SHA256SUMS",
                    Path(tmp) / "SHA256SUMS",
                    "",
                )


if __name__ == "__main__":
    unittest.main()
