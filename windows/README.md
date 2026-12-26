# Silicon on Windows

Last updated: 2026-12-26

## What this is

Silicon needs Linux or macOS, so on Windows it runs inside its own WSL2 system named `Silicon`. This folder has the parts that connect the two. [install.ps1](../install.ps1) in the main folder is the installer people run.

| File | Where it runs | What it does |
|---|---|---|
| `launcher/` | Windows | small Rust programs: `silicon.exe`, the other command names, and `silicon-service.exe` |
| `launch.sh` | Linux | starts the real command for `silicon.exe` |
| `provision.sh` | Linux, as root | installs or updates everything inside the `Silicon` system |
| `test-updates.sh` | GitHub's test machines | checks that updates work after one install |
| `interop.sh` | Linux | checks that Linux can start Windows programs, and repairs it |
| `open-url.ps1` | Windows | opens a web address in the Windows browser |
| `package.ps1` | GitHub's build machine | builds the release files |

## How it works

**Installing.** `install.ps1` checks WSL2, creates the `Silicon` system and runs `provision.sh` in it. That script updates Ubuntu, checks and unpacks the Linux release, installs Silicon Apps and hands Silicon over to it, and records whether Windows starts the interpreter at logon.

**Updating.** As its last step `provision.sh` installs Silicon as a Silicon Apps package in `/home/silicon/.apps`, and gives the Caddy in it permission for port 80. That takes root. Later updates run as the Linux user `silicon` and keep that Caddy while it does not change. A new Caddy needs `install.ps1` once more. If this step fails, the unpacked release keeps working.

**Running a command.** `silicon.exe` passes the command to `launch.sh`, with its arguments, the current folder and the app settings. `launch.sh` translates Windows paths, checks that the Silicon's folder is on the Linux disk, and starts the Linux program.

**Staying up.** A Windows logon task runs `silicon-service.exe`, which keeps `silicon serve` running in WSL2. After a crash it waits 5 seconds, and longer each time, up to 5 minutes.

## Run and test

These work on any computer with Rust:

```sh
cargo check --manifest-path windows/launcher/Cargo.toml --locked
cargo clippy --manifest-path windows/launcher/Cargo.toml --locked --all-targets -- -D warnings
bash -n windows/launch.sh
sh -n windows/provision.sh windows/interop.sh windows/test-updates.sh
```

Real Windows tests run on GitHub in [windows.yml](../.github/workflows/windows.yml). It takes the Linux release files of an earlier build, so start it through the [release workflow](../scripts/README.md).

## Settings and addresses

- `install.ps1 -NoService` turns the logon task off, and the choice is remembered. `-Service` turns it on again. `SILICON_NO_SERVICE=1` does the same as `-NoService`.
- The launcher passes on only variables that belong to Silicon and its apps. The list is `forwarded` in [launcher/src/lib.rs](launcher/src/lib.rs).
- `provision.sh` downloads the Silicon Apps installer from `backend.apps.teamofsilicons.com`. `SILICON_APPS_BACKEND_URL` changes that. `install.ps1` downloads the release from GitHub and the Ubuntu image from Ubuntu.

## Where data is kept

- **In the `Silicon` system:** `/home/silicon`, with all Silicons, sign-ins and apps.
- **In Windows:** `%LOCALAPPDATA%\Silicon`, with the launchers and the service's log.

## Things that surprise people

- A Silicon's folder must be on the Linux disk. A folder under `/mnt/c` is refused. Windows files can still be used as data.
- Removing the `Silicon` WSL2 system also removes every Silicon in it.
- The version in `launcher/Cargo.toml` must match the one in the main `Cargo.toml`, or the release stops.
- Windows on ARM is still a preview.
