# setup-spore

Official GitHub Action to download, verify, cache, and install the
[Spore](https://github.com/spore-lang/spore) toolchain (`spore`, `sp`, `sporec`,
`spc`, `sporex`, `spx`, and `spore-lsp`) from GitHub Releases.

## Usage

### Pin an exact release

```yaml
steps:
  - uses: actions/checkout@v7
  - uses: spore-lang/setup-spore@v0
    with:
      version: 0.0.1-alpha.1
  - run: spore --version
```

### Track the latest pre-release or stable release

```yaml
steps:
  - uses: spore-lang/setup-spore@v0
    with:
      version: prerelease # or "latest" once a stable release is published
```

### Read the version from `spore.toml` or `.spore-version`

```yaml
steps:
  - uses: actions/checkout@v7
  - uses: spore-lang/setup-spore@v0
    with:
      version-file: spore.toml # reads requires-spore (exact pin or SemVer range)
```

## Inputs

| Input | Default | Description |
| --- | --- | --- |
| `version` | `""` | Exact SemVer (`0.0.1-alpha.1` or `v0.0.1-alpha.1`), `latest` (latest stable), or `prerelease` (latest including pre-releases). Falls back to `version-file`, then `latest`. |
| `version-file` | `""` | Path to `.spore-version` or `spore.toml` (`requires-spore`). |
| `repository` | `spore-lang/spore` | GitHub repository hosting Spore releases. |
| `token` | `${{ github.token }}` | GitHub token for release API lookups and downloads. |
| `base-url` | `""` | Optional `https://` or `file://` asset base URL override for offline rehearsal. |

## Outputs

| Output | Description |
| --- | --- |
| `version` | Installed Spore SemVer version (without leading `v`). |
| `bin-dir` | Installed `bin/` directory added to `PATH`. |
| `cache-hit` | `"true"` if restored from `RUNNER_TOOL_CACHE`, otherwise `"false"`. |

## Supported Platforms

| Runner | Native Target |
| --- | --- |
| Linux x86_64 | `x86_64-unknown-linux-musl` |
| Linux arm64 | `aarch64-unknown-linux-musl` |
| macOS arm64 | `aarch64-apple-darwin` |

## Security

- Every downloaded archive is verified against the release's `SHA256SUMS` file
  before extraction.
- Archives are extracted with Python's `tarfile` `data` filter and installed
  atomically into `RUNNER_TOOL_CACHE`.
- Zero external runtime dependencies: runs with Python 3 standard library only.
