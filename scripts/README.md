# Building and releasing Silicon

Last updated: 2026-12-29

## What this is

`package-apps.py` turns a finished build into the package that Silicon Apps installs. The rest of the release runs on GitHub, in [.github/workflows](../.github/workflows):

| Workflow | When it runs | What it does |
|---|---|---|
| `check.yml` | every pull request to `staging` and every merge there | tests, lint and script checks on Linux and macOS |
| `release.yml` | a pushed `v*` tag, or by hand | builds all platforms and makes a draft release |
| `windows.yml` | called by `release.yml` | builds and tests the Windows files |
| `installs.yml` | by hand, before a release and when installing or updating changes | installs old versions, updates and restarts them on Linux and macOS; `system` runs only one of them |

## How a release works

1. Change the version in `Cargo.toml`, `Cargo.lock`, `install.sh`, `install.ps1`, `windows/launcher/Cargo.toml` and its `Cargo.lock`, the main `README.md` and `docs/GUIDE.md`. Write the release notes in `release.yml`.
2. Run `release.yml` by hand with `build_only`. It builds and tests everything and publishes nothing.
3. Push the tag. `release.yml` checks that the versions match and tests again. It then builds with [install.sh](../install.sh), packs the files, and makes a draft release with checksums.
4. Read the draft and publish it on GitHub.
5. Upload the five `silicon-apps-*.tar.gz` files to Silicon Apps, then release, promote and publish them there with `silicon-apps`. Upload one file at a time.
6. Publish the docs site from the same tag. See [docs](../docs/README.md).

`package-apps.py` adds two files to the build: `apps.yaml`, which describes the package, and `install-app.sh`. That script links the `si` command, and on Linux it lets Caddy use port 80. Then it calls `silicon-apps validate` and `silicon-apps pack`.

## Testing installs and updates

`test-installs.py` does what people do: it installs a released version, runs `silicon update` or the new installer, and "restarts the computer" by killing everything it started. `installs.yml` builds a package from the branch and runs each case on a machine of its own. The job's summary shows, for every step, the version, where each command points, what Silicon Apps has on its list, and whether its updater runs. It starts and stops background programs, so it refuses to run anywhere but on GitHub. With `--here` it runs on a Mac of ours, when GitHub has none: everything stays in new folders in `/tmp`, and the service of a `.silicon` file is left out, because it needs the real home folder.

## Reading a log

[`logviz`](logviz/README.md) shows a `silicon.log` in the browser, with search and filters. It runs only on your own computer and is not part of a release.

## Run and test

```sh
python3 -m py_compile scripts/package-apps.py scripts/test-installs.py
sh -n install.sh interpreter/build.sh
node scripts/logviz/test.mjs
SILICON_SOURCE_DIR="$PWD" SILICON_PREFIX=/tmp/silicon-build SILICON_APPS_NO_DAEMON=1 sh install.sh
```

The last command builds a complete Silicon from this checkout into `/tmp/silicon-build`. It needs Rust and an internet connection.

## Settings and addresses

These variables change what `install.sh` does:

| Variable | What it does |
|---|---|
| `SILICON_SOURCE_DIR` | build from this checkout instead of downloading a release |
| `SILICON_PREFIX` | install into this folder |
| `SILICON_VERSION` | install this version |
| `SILICON_APPS_NO_DAEMON=1` | read by Silicon Apps: do not start its updater, for build machines |

`install.sh` downloads releases from GitHub and the Silicon Apps installer from `backend.apps.teamofsilicons.com`. `SILICON_APPS_BACKEND_URL` changes that. The workflows use only GitHub's own short-lived token. No signing keys or passwords are kept in this repo.

## Where data is kept

Finished files are on the [releases page](https://github.com/teamofsilicons/silicon-stemcell/releases) and in the Silicon Apps catalog.

## Things that surprise people

- A version number can be used once. If a pushed tag fails, fix it and use the next number. That is why step 2 comes first.
- Computers get a new version only after step 5. The GitHub release alone updates nobody.
- A GitHub job can end as "cancelled" because no machine was free. Run it again; the code is not the problem.
