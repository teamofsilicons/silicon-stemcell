# Silicon 8.0.9

The local interpreter for Silicons. Silicon 8 adds the `.silicon` language: one readable file that names a Silicon's internal Silicons (isis), their models and prompts, and what happens on each event. `silicon.yaml` files from Silicon 7 keep working with the same command, unchanged.

```sh
silicon init helper                       # a starting Silicon that answers every DM
silicon connect helper/helper.silicon     # sign in, pick the model to start on, and run
```

`.silicon` files run on the bundled interpreter in [`interpreter/`](interpreter/), which needs `python3` 3.9 or newer and Omni 2; Silicon installs Omni with Silicon Apps when it is missing. The language, commands and examples are at [docs.teamofsilicons.com](https://docs.teamofsilicons.com/).

For `silicon.yaml`, this is a local Rust interpreter: connect Silicons, route JSON events through YAML flows, run internal Silicons with Omni, and manage sessions and applications.

Silicon sends no telemetry, including to Space Station. Diagnostic logs and session history stay local, unless a `.silicon` file names who may watch with `stream`. A signed-in `.silicon` silicon also shows [public activity](https://docs.teamofsilicons.com/settings) on Silicon Stream: a few fixed phrases such as "Reading a file", on until you turn it off.

Silicon uses [Silicon Accounts](https://accounts.teamofsilicons.com/) for Carbon and Silicon identities, [Silicon Apps](https://apps.teamofsilicons.com/) for installation, and the [Developer portal](https://developers.teamofsilicons.com/) for publication. Every action belongs to an account: `c:handle` or `si:handle`.

With Silicon Apps installed on Linux, macOS, or Windows x64:

```sh
silicon-apps install silicon --yes
```

For complete setup on macOS and Linux (including Silicon Apps):

```sh
curl -fsSL https://github.com/teamofsilicons/silicon-stemcell/releases/download/v8.0.9/install.sh | sh
```

Windows PowerShell:

```powershell
irm https://github.com/teamofsilicons/silicon-stemcell/releases/download/v8.0.9/install.ps1 | iex
```

[Release notes and checksums](https://github.com/teamofsilicons/silicon-stemcell/releases/tag/v8.0.9). The catalog supports Linux and macOS on x64/ARM64 and Windows x64. Complete bundle installers are also available. Windows uses WSL2; first setup may require administrator access and a restart. Windows ARM64 remains a preview.

**Upgrading to 8.0:** nothing to change. Existing `silicon.yaml` Silicons run as before; Omni stays at 0.10.5 for them, and Omni 2 is installed beside it the first time a `.silicon` file is connected.

**Upgrading to 7.0:** stop the interpreter, back up your Silicon home, remove the retired ownership fields from YAML, and use your Silicon Accounts identity and token. Keep the same YAML path and home to retain sessions. Follow the [migration procedure](docs/PUBLIC-IDENTIFIER-MIGRATION.md), then compile and reconnect. The installer does not rewrite your configuration.

```sh
silicon compile /path/to/silicon.yaml
silicon connect /path/to/silicon.yaml
silicon ls
silicon web
```

The installer supplies Silicon, Caddy, Omni 0.10.5, and Silicon Apps. Each connection installs Silicon Accounts, Ting, and the configured apps. App sessions persist until expiry or logout. The dashboard, built with the [Silicon UI foundation](https://ui.teamofsilicons.com/), also remembers local access across browser and interpreter restarts and provides explicit logout.

Declare apps under each ISI's `apps`; the interpreter installs and authenticates their union, including apps supplied by Starter ISIs. Reusable `starter:gene:ID`, `starter:function:ID`, and `starter:isi:ID` definitions are cached in `.fromstarter` and refreshed on connection. Native YAML flows support loops, functions, conditionals, aggregation, and durable delivery retries.

Start with [Install and run](https://docs.teamofsilicons.com/install). For `silicon.yaml`, the [complete guide](docs/GUIDE.md) covers configuration, flows, sessions, application contracts, and development. See [Accounts integration](ACCOUNTS.md), [Apps installation and publication](docs/APPS.md), and the [source specification](UNDERSTANDING.md). The `stemcell/` directory contains reference material; create your own configuration using the guide.

## The code

Each folder has a README on how it works, how to run and test it, and where it keeps data:

- [src](src/README.md): the `silicon` and `si` commands and the `silicon.yaml` interpreter
- [interpreter](interpreter/README.md): the `.silicon` interpreter
- [windows](windows/README.md): Silicon on Windows
- [docs](docs/README.md): the guides and docs.teamofsilicons.com
- [scripts](scripts/README.md): building and releasing

When you change code in a folder, update its README and its "Last updated" date.

```sh
cargo build --locked --release
cargo clippy --locked --all-targets -- -D warnings
```

MIT · [dependency licenses](LICENSES/)
