# The silicon.yaml interpreter

Last updated: 2026-12-26

## What this is

The Rust program behind the `silicon` and `si` commands. One interpreter runs in the background on a computer and keeps every connected `silicon.yaml` Silicon working. People use `silicon` in a terminal or the local dashboard. A Silicon's own ISIs use `si`. Ting sends it events.

`.silicon` files are not run here. [main.rs](main.rs) hands them to the Python program in [../interpreter](../interpreter/README.md).

## How it works

**Connecting.** `silicon connect FILE` starts `silicon serve` if it is not running and asks it to connect the file. [server.rs](server.rs) then:

1. reads and checks the file ([config.rs](config.rs)), with Starter blocks filled in ([starters.rs](starters.rs))
2. installs the apps through `silicon-apps` ([apps.rs](apps.rs)) and signs them in through `silicon-accounts` ([auth.rs](auth.rs))
3. gives the Silicon a local address through its own Caddy ([proxy.rs](proxy.rs)) and registers that address with Ting ([ting.rs](ting.rs))
4. saves the connection, so it comes back after a restart

**An event.** From arrival to an ISI's answer:

1. `server.rs` receives JSON on `/events`. `ting.rs` saves it to disk, and only then answers 204.
2. [flow.rs](flow.rs) runs the file's `flow`. [eval.rs](eval.rs) works out its CEL and `!` Bash values.
3. [outbox.rs](outbox.rs) saves each outgoing message before it is sent, and retries failed ones.
4. [runtime.rs](runtime.rs) delivers the message to the ISI's Omni session. It also runs heartbeats, prompt refreshes and session archiving.

**Staying up.** [service.rs](service.rs) starts the interpreter at login or boot and after a crash. [availability.rs](availability.rs) pauses work without internet or after sleep. [update.rs](update.rs) restarts the interpreter when Silicon Apps has replaced the program and no work is running. At every start it also makes sure that the updater of Silicon Apps runs.

**Shared parts.** [cli.rs](cli.rs) has all commands. `command()` in [lib.rs](lib.rs) prepares every tool the interpreter starts. [process.rs](process.rs) gives tools a time limit, [failure.rs](failure.rs) writes errors, [redaction.rs](redaction.rs) hides secrets, and [state.rs](state.rs) writes files safely.

## Run and test

```sh
cargo run --bin silicon -- --help
cargo test --locked
cargo fmt --all -- --check
cargo clippy --locked --all-targets -- -D warnings
```

To try it beside an interpreter you already use, give it its own folder and port:

```sh
SILICON_INTERPRETER_HOME=/tmp/si-dev SILICON_NO_SERVICE=1 cargo run --bin silicon -- serve --port 18231 --no-proxy
```

## Settings and addresses

A Silicon's settings are in its `silicon.yaml`; the [guide](../docs/GUIDE.md#configuration-reference) lists them. Useful variables:

| Variable | What it does |
|---|---|
| `SILICON_INTERPRETER_HOME` | the interpreter's own folder, `~/.silicon-interpreter` by default |
| `SILICON_NO_SERVICE=1` | do not set up autostart |
| `SILICON_APPS`, `SILICON_CADDY`, `OMNI_DAEMON` | use these programs instead of the bundled or installed ones |
| `SILICON_APPS_NO_DAEMON=1` | do not start the updater of Silicon Apps |
| `SILICON_*_TIMEOUT_SECS` | time limits, listed [in the guide](../docs/GUIDE.md#time-limits) |

The interpreter listens on `127.0.0.1:1823`, or the next lower free port. [endpoints.rs](endpoints.rs) holds every teamofsilicons.com address. Accounts, Apps and Ting are called only through their own commands, so a backend is named to them only when somebody chose one: by flag, variable or `silicon.yaml`, [in that order](../docs/GUIDE.md#another-companys-accounts-or-apps). The internet check in `availability.rs` has its two addresses in that file.

| Local address | What it does |
|---|---|
| `POST /events` or `/` on a Silicon's own host | accept an event for that Silicon |
| `POST /control` | the `silicon` command and the dashboard; needs the interpreter's token |
| `POST /si` | the `si` command; needs the calling session's token |

There is no OpenAPI file, because only these programs and Ting call it.

## Where data is kept

- **The interpreter:** `~/.silicon-interpreter`, with its connections, token, logs and Caddy files.
- **Each Silicon:** `.silicon/` in its home, with the log, sessions, accepted events and unsent messages. Its Accounts sign-in is in `.accounts/`.

The guide has the [full list](../docs/GUIDE.md#files-storage-and-logs).

## Things that surprise people

- A background interpreter does not see variables you set later in a terminal.
- `flow` and `functions` are read again for every event. Other changes need a new `silicon connect`.
- An event can run twice if the computer stops at the wrong moment. Messages are protected against this, but shell commands in a flow are not.
- A token is never sent to another Accounts than the one that accepted it, so changing the address needs a new token.
- One interpreter runs many Silicons, so a value for one Silicon must never be kept in the process's environment.
