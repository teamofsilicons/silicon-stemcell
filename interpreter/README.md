# The .silicon interpreter

Last updated: 2026-12-29

## What this is

The Python program that runs `.silicon` files. It needs Python 3.9 or newer and nothing else. People reach it through the `silicon` command, which passes `.silicon` files and commands such as `init`, `check` and `run` to it.

Each running `.silicon` file is one process. It is separate from the [silicon.yaml interpreter](../src/README.md).

| Folder | What it holds |
|---|---|
| `silicon/` | the program |
| `silicon/template/` | the files `silicon init` copies |
| `silicons/` | five complete example Silicons |
| `tests/` | the tests, a stand-in for Omni, and `omni-mock/` for trying a real Omni |

## How it works

`silicon connect FILE` checks the file, asks which model to start on, and hands over to a service that keeps it running. The service runs `silicon run FILE`, which does this:

1. [lang.py](silicon/lang.py) turns the file into a tree. Nothing runs yet.
2. [runtime.py](silicon/runtime.py) loads the tree: settings, ISIs, imports and event handlers.
3. [apps.py](silicon/apps.py) signs in to Silicon Accounts and to each app, and keeps trying while one is down. When a sign-in ends or an update replaces an app, it signs in again. It watches DM for new messages, and streams activity to Silicon Stream.
4. The main loop in `runtime.py` takes one event at a time, from DM, a timer, a finished turn or a local request, and runs the handlers that match.
5. [omni.py](silicon/omni.py) sends messages to the models through the Omni daemon's socket.

At every start it also runs `silicon service updater` in the background, which makes sure that the updater of Silicon Apps runs. The code for that is in [update.rs](../src/update.rs).

[\_\_main\_\_.py](silicon/__main__.py) has the commands. [service.py](silicon/service.py) sets up launchd on macOS or systemd on Linux. [values.py](silicon/values.py) has the kinds of values a file can use, and `__init__.py` is what a Python function gets from `from silicon import send, state, log`.

## Run and test

From this folder:

```sh
python3 -m silicon check silicons/helper/helper.silicon
python3 -m silicon test silicons/helper/helper.silicon --ting dm.new by=c:ana message="hi"
python3 -m unittest discover -s tests
```

`test` uses no model and sends nothing. It shows what would be sent.

`sh build.sh OUTPUT` packs the program into the single file that ships with Silicon.

## Settings and addresses

A file's settings are described on [docs.teamofsilicons.com](https://docs.teamofsilicons.com/settings). Variables:

| Variable | What it does |
|---|---|
| `SI_<NAME>_TOKEN` | the Silicon's token, when the file has no `token` line |
| `SILICON_REGISTRY` | a folder with shared definitions, `.registry` beside the file by default |
| `OMNI_HOME` | Omni's folder, `~/.omni` by default |
| `SILICON_HOME` | where to look for `.apps/bin`, your home folder by default |
| `SILICON_APPS_NO_DAEMON=1` | do not start the updater of Silicon Apps |
| `SILICON_EXPRESSION_TIMEOUT_SECS` | seconds a `! command` or an app call may take, 300 by default |
| `SILICON_SETUP_TIMEOUT_SECS` | the same for `setup`, 1800 by default |
| `SILICON_RETRY_INTERRUPTED=1` | resend a turn that was cut off when the silicon stopped (default: off, dropped and logged) |

[endpoints.py](silicon/endpoints.py) holds every teamofsilicons.com address. Accounts and the apps are called only through their own commands, so a backend is named to them only when somebody chose one: by `--accounts-backend-url` or `--apps-backend-url`, then `SILICON_ACCOUNTS_BACKEND_URL` or `SILICON_APPS_BACKEND_URL`, then the file. It listens on `127.0.0.1` on a free port: `POST /tell` is for one ISI writing to another, and any other `POST` is taken as Ting events.

## Where data is kept

In `.silicon/<id>/` under the Silicon's `home`, which is the file's own folder by default:

- `state.json`, `sessions.json`, `models.json`: what the Silicon remembers, its sessions and the chosen models. Synced on every write; a damaged file is moved aside as `*.damaged-<time>` and reported instead of overwritten
- `journal.jsonl`: append-only log of arrived tings, waiting messages and running turns, compacted when idle so waiting messages survive a crash
- `dm-cursor.json`: last DM inbox cursor saved after its messages reached `journal.jsonl`
- `history/`: one text file for each session
- `home/`: the sign-ins of Accounts and the apps. Another company's Accounts gets its own `home-…` folder
- `accounts.json`: which Accounts accepted which token, as a fingerprint
- `run.lock`: makes sure only one copy runs

## Things that surprise people

- A service does not see your terminal's variables. Without a `token` line in the file, `connect` runs in the terminal instead.
- `silicon check` runs nothing, so it cannot find a wrong token or a missing model account.
- A length of time needs a unit: `s`, `m`, `h` or `d`. A plain number still means minutes and gives a warning.
- When Silicon Apps installs a new version, the process starts itself again between two events, at most a minute later. The new version first has to pass `silicon check` on the file; until it does, the old one goes on. What the silicon remembers is on disk.
