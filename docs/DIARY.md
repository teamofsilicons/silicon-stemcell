# Implementation diary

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
