# Implementation diary

### 8.2.0 — No lost messages, and a silicon that sleeps until something is due

- **`.silicon`: what arrives is kept.** A message is written to `journal.jsonl` before it is handled, and stays there until its turn has ended. After a crash or a power cut the silicon asks omni what became of the turn that ran, then handles what waits. A turn that was cut off is not repeated; `retry_interrupted` changes that.
- **Commands have an end.** A command or app call of a `.silicon` silicon stops after 5 minutes with everything it started, setup after 30, as in `silicon.yaml` and with the same variables.
- **Sleeping instead of looking.** Both kinds wait until something happens or is due. A clock schedule missed behind a long handler runs late instead of never.
- **An update proves itself first.** A new version has to pass `silicon check` on the file before a running silicon restarts on it.
- **macOS installs through Silicon Apps**, as Linux does. A standalone installation moves there with one `silicon update`.
- **Smaller:** `silicon` and `si` together went from 19.4 MB to 12.2 MB.

### 8.1.0 — New addresses, and a silicon that signs in again by itself

Programs now call `backend.<app>.teamofsilicons.com`; `<app>.teamofsilicons.com` only has pages for people. Everybody has to sign in once more at the new address. A person does that by hand. A silicon has its token, so it does it alone.

**Addresses.**

- **In one file per program:** `src/endpoints.rs` and `interpreter/silicon/endpoints.py`. The installers have theirs at the top.
- **Another company's backends** can be named with a flag, a variable or a setting in the file, in that order. A token never goes to another Accounts than the one that accepted it.
- **Empty is none.** Windows passes unset variables on to Linux as empty ones, and `silicon-apps` 0.4.2 refuses an empty address. A new installation on Windows failed because of that.
- **Clean break:** `ACCOUNTS_URL` and `APPS_URL` are no longer read. The new names are `SILICON_ACCOUNTS_BACKEND_URL` and `SILICON_APPS_BACKEND_URL`.

**After an update of its apps.** Silicon Apps installs `silicon-accounts` 0.9.0 and `dm` 0.21.0 while a silicon runs. Both start signed out. Tried with stand-ins: a running 8.0.9 then stays silent, in both kinds.

- **`.silicon`:** the open `dm inbox` was still the old program, and asked the old address forever. `end_when_replaced` ends a program once its file is replaced, and the new one is started. The silicon signed in at Accounts only at its start; `_sign_in` now does it again when an app gets no token.
- **Never a person's sign-in.** Without a name, `silicon-accounts login --app APP` of 0.9.0 opens the browser, and whoever confirms is signed in. A `.silicon` silicon called it that way whenever an app needed a new token, and never looked whose sign-in came back. It now names itself, and refuses an app that is signed in as somebody else.
- **`silicon.yaml`:** an app that had been signed in and now says it isn't was put aside until `si auth setup APP`. That rule was meant for a person's own logout, but an outage or an update looks the same. It now signs in again at the next check. Only `si auth remove APP` keeps an app out.
- **Sessions that end at once** are not signed in again and again. In `silicon.yaml` the pauses after such sign-ins grow from a minute to an hour (`sign_in_again` in `auth.rs`), in `.silicon` from 30 seconds to 5 minutes (`HELD` in `apps.py`). A session that holds for 10 minutes starts from the beginning.
- **Apps put aside by an earlier version** come back too. The old list held both kinds, so `ended` in `auth.rs` looks in silicon.log for those whose session had merely ended. The rest stays out. The new list is `auth-removed.json`.

**Once the servers are back.**

A `.silicon` silicon signed in only once, at its start. If Silicon Accounts or an app was down in that minute, it ran on without them: no DMs and no activity until someone started it again.

- **It keeps trying.** `connect` in `apps.py` makes one try as before. If something is missing, a thread goes on with just that: Accounts, single apps, the `stream` room. The pauses grow from 5 seconds to 5 minutes, and each is up to a quarter shorter by chance, so that silicons that lost a server together don't all come back in the same second. Each reason is in the log once.
- **A wrong token is not tried again.** `invalid_credentials` and `invalid_input` stay wrong, and Accounts locks the sign-in for a minute after 10 wrong tries.
- **Never as someone else.** The silicon's own `SILICON_HOME` for apps was set only after the sign-in. Without it, an app used whatever sign-in the computer's user has. It is now set before the first try.
- **A command that hangs** for 60 seconds, or is missing, is a failed try. Before, it ended the start, or silently the thread that watches DM.
- **Both streams hear omni.** The private room can now open after the public one, so neither replaces the other's listener.

### 8.0.9 — The updater comes back

Silicon Apps's updater (`silicon-apps daemon run`) installs new versions of Silicon. The installers start it without a login entry, so it was gone after the first restart of the computer, and nothing brought it back.

- **Every start starts it.** `keep_updater` in `update.rs` looks at two Apps homes: the one Silicon itself is installed in, and the one of the `silicon-apps` it uses. In each it runs `silicon-apps daemon start`, which does nothing when the updater runs. `silicon serve` does this on its own thread. A `.silicon` file does the same through the hidden command `silicon service updater`, so there is one implementation. Source builds have no such home and do nothing.
- **A person's choice stays.** With `SILICON_APPS_NO_DAEMON` set, or a `daemon-stop` file in the home (what `silicon-apps daemon stop` and `daemon remove` leave), it is not started. `daemon install` is never used: there is one login entry per computer user, and it is theirs.
- **Silicon Apps updates itself.** Its updater replaces only what is on the home's list of installed apps, and `silicon-apps` was often not on it. When it is missing, `silicon-apps install silicon-apps` adds it, before the updater starts, so the updater runs as the new program.
- **Failures.** Offline, the updater still starts from the program at hand. The rest is tried again after 30 seconds, doubling to an hour. The second failure writes one line to the log; the first is often only a network that is not up yet right after login.
- **After `silicon update`.** `<prefix>/bin/silicon-apps` kept pointing at the old bundle's copy, which nothing updated. It now moves to `~/.apps/bin` with the other commands, and a start repairs a bundle that moved earlier.
- **Installers.** `install.sh` and `windows/provision.sh` accept a bundle that `silicon update` moved, and update the package instead of the bundle. A link that neither made is still refused. Silicon Apps does one install at a time, so they wait when its updater is busy. They no longer pass `--server` to Silicon Apps, which knows its own address.
- **.silicon files on a moved bundle.** `<prefix>/bin/silicon` is then a link to a link, and the interpreter was looked for after only the first one. On macOS this meant that no `.silicon` file started through that command. All links are followed now.
- **Windows.** `silicon update` could not move a bundle to the package there: Silicon Apps installs as the Linux user `silicon`, and giving Caddy port 80 takes root. `provision.sh`, which runs as root, now does the move itself and gives the new Caddy the permission. Later updates run as `silicon` and keep that Caddy, and its permission, while it does not change. A release with a new Caddy is refused, the old version stays, and the message names the PowerShell command. If the move fails, the bundle keeps working and the installer says so.

Not solved: on Linux, an updater that a service started belongs to that service, so stopping the service stops it until the next start.

`scripts/test-installs.py` tests this on GitHub's machines with real releases: updates from 6.1.0 to 8.0.8, the installers run again, and restarts with and without a network.

### 8.0.8 — Times are written with a unit

The units of time in `.silicon` files are `s`, `m`, `h` and `d`, and nothing longer. Every file that works today keeps working. `silicon check`, `connect` and `run` now show a warning, with the file and line, for the older ways to write a time:

- A plain `5` still means 5 minutes: `heartbeat 5 has no unit, so it means 5 minutes. Write 5m to make that clear`. This covers every place the language takes a length of time: `on every`, `heartbeat`, `new_session` and `refresh`. Plain numbers such as `max_calls` and `temperature` are left alone.
- `5min` and `5sec` still work anywhere in a file: `5min still works, but 5m is how to write it now`.

These are only warnings, so the silicon still starts. Months have no unit, because they differ in length. `1mo` was always an error, and now it says what to do: `unknown unit 'mo' in 1mo. The units of time are s, m, h and d. For months, write days, such as 30d`.

A `Duration` stays one through arithmetic, so `heartbeat = 2 * 5m, "..."` has its unit and gets no warning. `silicon.yaml` reads intervals as before, and its template now writes `30m`.

### 8.0.7 — Public activity keeps trying

On 8.0.6, silicons on one device that updated together all installed `silicon-stream` at the same moment. Silicon Apps lets one install run at a time, so the others logged a warning and had no public feed until their next start. `start_activity` now tries again after 30 seconds, then 60, doubling to at most an hour, until its room opens. That also covers a start without a network. Found on four silicons on one Mac, where one of four got its feed.

### 8.0.6 — Public activity names everyday tools

The public feed says a little more: `Using git`, `Using npm`, `Using dm`, `Searching files`, `Browsing the web`. When a tool call runs a command, `doing` finds the programs at the places a shell command can start (past `cd`, `VAR=x`, `sudo`, a folder, and `zsh -lc '...'`, which is how Codex runs everything) and names the first one on the fixed list `PROGRAMS`: well-known tools and public Silicon Apps. `cat`, `head` and `tail` count as reading a file, and `ls`, `find`, `grep` and `rg` as searching. A program that is not on the list is `Running a command`, so a private script's name is not shown. Still nothing is copied from the event: a phrase is looked up, never built. Only the first 2000 characters of a command are looked at.

8.0.5 was tagged but not promoted on Silicon Apps; installs there go from 8.0.4 to 8.0.6.

### 8.0.5 — Public activity

Every signed-in `.silicon` silicon now also shows everyone that it is at work, with nothing to set up. It owns a second Stream room, `<id> activity` (join rule `everyone`, send rule `owner`), and sends the track `public` (`text/plain`) one fixed phrase per step: `Started working`, `Thinking`, `Writing`, `Finished`, and per tool call `Reading a file`, `Running a command` and so on, or `Calling a tool`.

- **Nothing can leak.** `doing` in `apps.py` picks from fixed phrases and never copies text from an event. Omni reports every Claude Code tool as kind `other` with the tool's name as its title, so those built-in names are matched exactly; any other name, MCP tools included, is `Calling a tool`.
- **Never in the way.** The room is opened on its own thread, so installing `silicon-stream` or a slow network does not delay the start. Its queue holds 100 phrases, and a run of reply chunks is one `Writing`.
- **Off switch.** An `app silicon-stream:` block with `activity = off`. Anything else in that block is an error, so a typo cannot leave the feed on unnoticed.
- `stream = ...` is unchanged. Its room and the public one are opened by the same `open_room`.

Tested on the live Stream service with a mock model: the phrases arrive, a restart keeps the same link, and the off switch opens nothing. Rooms open to everyone are not listed by Stream, so people need the link, which is logged at start.

### 8.0.4 — Started once, kept running

Starting a `.silicon` silicon now leaves it kept by its service, and only one copy of it runs.

- **One copy.** A run takes `run.lock` in the state folder (`flock`, with its pid) and holds it until the process ends. A second run says who holds it and exits 1. The lock is released by the update's `execv` and taken again by the new program.
- **Hand-over.** `run` in `__main__.py` first calls `hand_over`: a plain `silicon run FILE` or `silicon connect FILE` that no supervisor started installs the service, waits up to a minute for the service's copy to log that it is running, prints what it logged, and exits 0. If that copy does not come up, or comes up without the token the file names, the service is removed and the silicon runs in the terminal as before. A silicon updating itself goes through the same path, so one left in a terminal or tmux moves to a service at its next update.
- **Left alone.** The copy runs in place when it was asked to (`--foreground`, or `--port`, `--state`, `--omni`, `--tings`, `--once`, `--fake`), when there is no launchd or systemd user manager (a container), when a supervisor started it, or when the file has a real `id` and no `token` line. "A supervisor started it" means the process is the main process of a systemd unit (`/proc/PID/cgroup`, then `MainPID`), or on macOS the pid launchd lists for our label, or a parent of 1. A stray process in some unit's group (a shell from SSM) is not supervised.
- **Take-over.** `silicon service install` starts the service first and stops the old copy last, because a silicon may run it on itself and die with the old copy: a systemd user unit that ran it is disabled with `disable --now`, anything else gets SIGTERM, and the service is started at once rather than at its next retry. A system unit is refused. Implicit starts never take a silicon from someone's own unit; they say how to move it.
- `silicon_command` no longer falls back to a `silicon` found on `PATH`, which could be an older install. `systemctl --user` gets `XDG_RUNTIME_DIR=/run/user/UID` when a shell from sudo, cron or SSM lacks it.

Tested for real on macOS 27 and Ubuntu 24.04 ARM64: start by hand, start again, a second copy, take-over from a copy in a terminal, the fallback when the service lacks the token (macOS), a hand-written `Restart=always` unit left alone, take-over from that unit from outside, and from a process inside that unit's group. Not tested: a system unit.

### 8.0.3 — A silicon that stays up

A `.silicon` silicon now recovers on its own and can run as a service.

In the process: before each event the runtime checks its omni connection. If it dropped (an omni update, a dead daemon), it starts the installed daemon when none runs, connects again and asks for accounts and routing again; omni keeps sessions, so the same session ids carry on. While omni is away, sends fail and say why, and it is tried again every 30 seconds. The DM inbox starts again 30 seconds after it stops, after signing in to dm again.

Around the process: `silicon service install FILE.silicon` writes one launchd agent (macOS) or systemd user unit (Linux) per file path that runs `silicon run FILE`, starts it at login (at boot on Linux with linger) and starts it again after a crash; `service status` and `service uninstall` take the same file. The command is in the Python interpreter (`interpreter/silicon/service.py`) and reaches it like every other `.silicon` command. `silicon service` without a `.silicon` file is still the `silicon.yaml` interpreter's service. The unit carries `PATH`, `OMNI_HOME`, `SILICON_HOME` and `SILICON_REGISTRY` from the terminal that installed it and never a token, so a service needs a `token = ! command` line. Tested with a real install, a `kill -9` and an uninstall on macOS 27 (launchd) and Ubuntu 24.04 ARM64 (systemd).

### 8.0.2 — Everything a silicon does, live

A streaming silicon now also sends the track `events` (`application/json`), one object per line: every log line (`kind: log`) and every omni event of every isi session (`kind: omni`, with `session` as `isi:name` and the ACP `update`). `OmniClient.on_event` reports each `session/update` (reply and thought chunks, tool calls and their updates, plans) plus three of its own: `prompt` with the full text and files, `inject`, `cancel`, and `turn_end` with the stop reason. Strings over 8000 characters are cut, and an event over 200 KB is replaced by a stub. The text track `activity` is unchanged. Each track has its own `silicon-stream send`, queue and restart.

### 8.0.1 — Watch a silicon live

A `.silicon` file can name who may watch it: `stream = ["c:ana", "si:ops"]` or `stream = everyone`. At start the interpreter installs `silicon-stream` through Silicon Apps if it is missing, signs it in with the silicon's token like its other apps, and creates (or updates) a room named after the silicon's id whose join rule is that list and whose send rule is `owner`. Every activity log line, omni's tool calls included, then goes to that room as one `text/plain` frame on the track `activity`, through one long `silicon-stream send --stdin --lines`.

Streaming never holds the silicon up: lines go through a queue of 1000 and are dropped when it is full, and a `send` that ends is started again 30 seconds later after the sign-in is checked. `silicon check` rejects values that are not `everyone` or an account id, and `stream` on an anon silicon.

### 7.0.9 — Internet and sleep recovery

Internet outages and system wake pause ISIs until internet checks have succeeded for at least 15 seconds and the system has been awake for at least 15 seconds. A fresh outage or sleep resets the wait. Recovery sends `internet is back now, continue`, `system is awake now, continue`, or both. Omni has no pause command, so the interpreter stops its execution and reopens the same session, preserving its history and accepted messages. Old event listeners cannot end the resumed worker.

Queued flows, heartbeats, DNA refresh, saved-connection restoration, Ting registration, and automatic interpreter restarts wait during the interruption. Local status, logs, persistence, and routing supervision remain available. No configuration migration is required from 7.0.8; Omni remains at 0.10.5.

### 7.0.8 — Merged Claude replays

The complete runtime bundles now include Omni 0.10.5. When several messages are queued for a busy Claude session, Claude merges them into one turn and replays them as one message whose blocks all but the last end with an added newline. Omni 0.10.4 accepted an echo only as written or with whitespace trimmed, so this padded form matched nothing: three identical heartbeats stayed pending, the interpreter kept the first heartbeat as unfinished, every later heartbeat to that ISI was skipped, and the interpreter never became idle enough to restart into an installed update. Omni now lets trailing whitespace differ in either direction, while leading whitespace and empty echoes still never match.

No configuration migration is required from 7.0.7. A session's pending Omni messages that were already delivered should be reconciled before its daemon restarts; Omni otherwise resends them.

### 7.0.7 — Bundle tools follow the Apps package

`silicon update` moves a standalone bundle to the Silicon Apps package by repointing `silicon` and `si` in the bundle's `bin` to `~/.apps/bin`. The installer's other links (`omnid`, `silicon-omni`, `omni`, `so`, `caddy`) still resolved through `lib/silicon/current`, which no later update touches, so a terminal's `omni` and the standalone `omnid` daemon stayed on the bundle's Omni while the interpreter, which prepends its own package directory to PATH, ran the new one. A move now repoints each installer-owned link at the package's copy in `~/.apps/installed/silicon/bin`, whose path survives package updates.

A move made by an earlier release ran that release's code, so the packaged interpreter repairs those bundles itself at startup, as does `silicon update`. It finds them through PATH and the default `~/.local/share/silicon` prefix, accepting only a directory whose `silicon` links to this Apps home and which has `lib/silicon`. A link the installer did not create, or a tool the package does not ship, is left alone.

No configuration migration is required from 7.0.6.

### 7.0.6 — Mid-turn Claude receipts and non-blocking delivery

The complete runtime bundles now include Omni 0.10.4. Claude starts a turn with a queued message and echoes it exactly, but a message it takes mid-turn is replayed from its rewritten queued command without the final newline that YAML messages end with. Omni matched exactly, so those messages never received INJECTED; the unmatched message stayed at the head of Omni's FIFO, and no later echo in that Claude session matched either. A busy runner therefore acknowledged nothing, Omni kept every delivered message pending for resend after failover, and each flow delivery timed out after 60 seconds. Omni now accepts an echo equal to the message or the message with surrounding whitespace trimmed, confirms the original text, and treats an echo of a later message as proof that earlier ones were read, marking those `inferred`.

The outbox no longer waits for START or INJECTED once Omni answers `accepted: true`. That answer means the message is in Omni's durable queue, and waiting held the Silicon's single delivery gate, so every Ting behind a long turn cost a full minute. Only a send whose acceptance answer was lost still waits for its receipt; receipts still attribute replies.

No configuration migration is required from 7.0.5. Sessions already stuck keep their Claude process until it restarts; their old pending Omni messages and uncertain outbox journals were delivered and need reconciliation rather than replay.

### 7.0.5 — Batched Claude receipts and quiet recovery checks

The complete runtime bundles now include Omni 0.10.3. Claude can acknowledge several queued inputs in one replay event; Omni now matches every text block against the pending FIFO prefix and records a separate durable receipt for each input. Exact whitespace, duplicate occurrence counts, and all-or-nothing validation are preserved, so an unknown block cannot acknowledge unrelated work.

Receipt-only outbox checks no longer increment send attempts or repeat an unchanged error on every trigger. New or changed failures are still logged, and uncertain deliveries remain protected against automatic resend.

No configuration migration is required from 7.0.4. Existing uncertain deliveries still need reconciliation before deliberate replay.

### 7.0.4 — Install apps with an existing sign-in

`si app install APP` now checks and reuses a current session belonging to the configured Silicon before adding the app to the ISI. Previously it unconditionally requested a fresh login, so apps such as Write rejected the request with “already signed in” and never reached the apps-list update. Signed-out apps still authenticate; foreign or unidentified sessions cannot be accepted as this Silicon. Explicit `si auth setup` retains its fresh-login behavior.

No configuration migration is required from 7.0.3. Restart the interpreter after updating and rerun the failed install.

### 7.0.3 — Outbox recovery and readable local hostnames

The runtime recovers missed delivery acknowledgements from Omni's durable history, matching event sequences as well as message text. An uncertain delivery is retained for receipt checks or manual reconciliation after a bounded wait, while newer messages proceed. Recognized legacy timeout records receive the same protection against automatic resend. Duplicate messages, delayed confirmations, and older END events cannot consume or complete newer work; delayed ephemeral replies retain their own turn's output.

Silicon handles with inner underscores now use readable local hostnames such as `assistant_one.si.localhost`. Their previous encoded hostnames remain aliases across reconnects and interpreter restarts, preserving existing webhook callers. Both names route to the same account, while hyphenated and underscored handles remain distinct.

No configuration migration is required from 7.0.2. Omni remains at 0.10.2. Uncertain deliveries must still be reconciled before deliberate replay.

### 7.0.2 — Error traces and Omni delivery acknowledgements

Failures show the original diagnostic first, followed by the source command or component, exit status, known project link, a supported explanation when available, and caller context. Both command streams remain visible with credentials masked. CLI, connection progress, HTTP responses, flow catches, retained delivery errors, and background logs preserve the trace. Cleanup failures remain alongside the primary error, and retry classifications survive formatting. Recovered app updates show the full diagnostic while continuing with a usable installed copy.

The complete runtime bundles now include Omni 0.10.2. Claude replay acknowledgements preserve original message whitespace, including the final newline from YAML, so accepted messages no longer leave later deliveries queued. Existing completed-but-unacknowledged deliveries need reconciliation before replay to avoid duplicate work. No configuration migration is required from 7.0.1.

### 7.0.1 — Telemetry removed

Silicon no longer sends telemetry from the interpreter, CLI, runtime, dashboard, or documentation website. Space Station clients, delivery queues, ingestion credentials, and telemetry controls have been removed. Existing `silicon.space_station` configuration is ignored without evaluating its expressions. Local logs, error redaction, and session history remain available.

The former TOS telemetry tables (`siliconinterpreter`, `siliconruntime`, and `silicondocs`) are retired, and their old ingestion keys are rejected. Historical records are preserved. Older binaries can still attempt telemetry requests until updated, but those tables no longer accept them.

### 7.0 — Carbon and Silicon accounts

The interpreter now integrates with Silicon Accounts and Silicon Apps. Application identity and ownership use Carbon or Silicon accounts, with bare catalog app IDs. The Developer portal and CLI are the publishing interface.

Configuration removes organization fields and retired authentication environments. CLI app sessions are reused until expiry or explicit logout; logged-out apps stay logged out until explicit authentication. The local dashboard stores access across browser and interpreter restarts and offers a logout action that revokes its token.

The dashboard and documentation use the Silicon UI foundation distributed by [ui.teamofsilicons.com](https://ui.teamofsilicons.com/r/silicon-foundation.json). The vendored CSS keeps local controls usable offline. Documentation and examples describe the current account and app contract. Detailed records of earlier releases remain available in Git history and [GitHub Releases](https://github.com/teamofsilicons/silicon-stemcell/releases).
