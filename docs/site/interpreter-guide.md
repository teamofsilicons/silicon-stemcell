# Silicon interpreter guide

What a `.silicon` file can say, what each keyword means, and the values it accepts.
Built from `examples/trainer.silicon` and the decisions made while writing it.

Every entry has a status:

- **Decided**: settled. Build the interpreter to this.
- **Draft**: proposed and likely, but not confirmed yet.
- **Open**: not decided. Listed so it isn't forgotten.

---

## 1. File basics

| Thing | Example | Meaning | Status |
|---|---|---|---|
| Comment | `# text` | Ignored. Used for the brief at the top of a file. | Decided |
| Setting | `name = value` | Sets something. One per line. Top-level lines describe the silicon. | Decided |
| Text | `"si:trainer"` | Quoted text is a string, taken as-is. | Decided |
| Bare word | `dm`, `research`, `prompts/manager.md`, `claude/opus/latest/high` | Unquoted words are names: apps, isis, models, file paths. | Decided |
| List | `[dm, ring, peek]` | Comma-separated values in brackets. | Decided |
| Duration | `45s`, `13m`, `2h`, `1d` | A time span. The unit is written next to the number: `s`, `m`, `h` or `d`. There is no unit for months, because months differ in length: use days, such as `30d`. **Always write the unit.** A plain `13` still counts as minutes, with a warning that suggests `13m`. | Decided |
| Count | `50messages` | A number with its unit, written the same way as durations. | Draft |
| Shell | `! pwd` | Runs a shell command on the device and uses what it prints as the value. | Decided |
| Block | `isi manager:` + indented lines | The indented lines belong to the block. | Decided |
| Format string | `f"{ting.by} sent {ting.message}"` | Text with values filled in, as in Python. | Decided |
| Multi-line text | `"""` … `"""`, `f"""` … `"""` | Text over several lines, as in Python. | Decided. Draft: whether shared indentation is stripped |

The overall feel is Python: plain assignments, indentation for blocks, real function calls.
It should read like config, even to a non-dev.

---

## 2. Silicon settings (top level)

| Keyword | Expected value | Default | Meaning | Status |
|---|---|---|---|---|
| `id` | text `"si:handle"`, or `anon` | none | The silicon's identity. | Decided |
| `token` | text, or `! command` | read from an environment variable named after `id` (below) | Credential for `id`. Write it here, get it from a command (`! security find-generic-password -s si-trainer -w`), or leave it out to read it from the environment. | Decided |
| `home` | path, or `! command` | `! pwd`: the folder the file is in | Where the silicon lives on the device. | Decided |
| `apps` | list of app ids | `[]` | Apps every isi in the silicon can use. | Decided |
| `stream` | list of accounts `["c:ana", "si:ops"]`, or `everyone` | none: only public activity is streamed | Who may watch everything the silicon does, live on Silicon Stream (below). | Draft |
| `accounts_backend_url`, `apps_backend_url` | text: an `https://` address | our Accounts and Apps | Another company's Silicon Accounts or Silicon Apps. `--accounts-backend-url` and `--apps-backend-url` come first, then `$SILICON_ACCOUNTS_BACKEND_URL` and `$SILICON_APPS_BACKEND_URL`, then this line. A token is never sent to another Accounts than the one that accepted it | Draft |
| `retry_interrupted` | `True` or `False` | `False` | Hand over again a turn that was cut off mid-flight when the silicon stopped, with a note to check what was already done. Default drops and logs it. `$SILICON_RETRY_INTERRUPTED` overrides it | Draft |

**Signing in.** At its start, a silicon with a token signs in to Silicon Accounts and to its apps. What can't sign in then,
because a server is down or there is no network, is tried again until it can: after about 5 seconds, then with growing
pauses of up to 5 minutes. The silicon runs meanwhile, and its DMs arrive once it is signed in. Only a token that
Accounts refuses is not tried again: correct it, then start the silicon again. When a sign-in ends later, or an update
replaces `dm` or `silicon-accounts`, the silicon signs in again by itself and goes on: after about 30 seconds, and
after up to 5 minutes if it keeps ending at once.

**Streaming.** With `stream` set, a running silicon owns a Silicon Stream room named after its `id` and sends its
log there, one frame per line, on the track `activity` (`text/plain`): sends and replies (first line), tool calls,
events, app calls, warnings and errors. Everything else goes on the track `events` as JSON, one object per line: each log line (`{"kind":"log","line"}`) and every omni event of every isi session (`{"kind":"omni","session":"intuit:main","update"}`): the full prompt, reply text as it is written, thoughts, tool calls with their input and output, and how the turn ended. Long strings are cut to 8000 characters. The room's join rule is the list (or `everyone`: any signed-in account);
only the silicon may send. The rule is set again at every start. Silicon Apps installs `silicon-stream` when it's
missing, and the silicon signs in to it with its own token. It needs a token and a real `id`. A stream that
drops never stops the silicon: it starts again after 30 seconds, up to 1000 lines wait meanwhile, and lines past
that are dropped. Watch at
`https://stream.teamofsilicons.com/streams/<room id>`, which the run's summary prints. (Draft: what is streamed,
the room's name, full messages and live reply text)

**Public activity.** Every silicon that is signed in also owns a second room, `<id> activity`, that any signed-in
account may join by its link (Stream lists no such rooms; the link is logged at start). On the track `public`
(`text/plain`) it gets one fixed phrase per step of an isi's turn: `Started working`, `Thinking`, `Writing`, `Finished`,
and per tool call `Reading a file`, `Editing a file`, `Deleting a file`, `Moving a file`, `Searching files`,
`Browsing the web`, `Running a command` or `Calling a tool`. A command whose program is on a fixed list of well-known ones
(git, npm, python, docker) and public Silicon Apps (dm, briefcase) is `Using git` and so on; `cat` and `grep` count as
reading and searching. Text from the event is never copied, so no path, argument, account or message can appear. It is on without any setting and does not depend on `stream`. The app
setting `activity = off` of `silicon-stream` turns it off ([Settings](settings.html)). (Draft: the phrases)

**Token from the environment.** When `token` is left out, the runtime reads it from an environment
variable built from `id`: `si:trainer` → `$SI_TRAINER_TOKEN`. It only does this when `token` is
left out. An `id = anon` silicon reads nothing. (Decided)
How other characters map, e.g. `si:acme-code` → `$SI_ACME_CODE_TOKEN` (uppercase, every
non-letter/digit becomes `_`): **Draft**.

**No timezone in the file.** The silicon account already has a timezone, and the runtime uses it.
If the account has none, it's UTC. (Decided)

### App settings

Each app has its own settings: telegram needs a bot token, peek a voice, spotify an account. The app
defines which settings it has. A `.silicon` file sets them in an `app` block, the same shape as an
`isi` block. (Draft: the block form)

```python
apps = [telegram, peek]

app telegram:
    chat     = "@acme-team"
    commands = [start, help]

app peek:
    voice  = "JBFqnCBsd6RMkjVDRZzb"
    notify = [speech_finished, show_dismissed]
```

**What the app defines** (in its own manifest, not in the `.silicon` file). For each setting: name,
expected value, default, whether it's required, whether it's a secret, and a one-line description.
The manifest format is **Open**.

**Where a value can come from**, first match wins (Draft: the order):

| Source | Example | Meaning |
|---|---|---|
| The `.silicon` file | `chat = "@acme-team"` inside `app telegram:` | Written in the file. Never allowed for a secret. |
| Setup | `si setup` asks for `telegram.bot_token` | Asked once when the silicon is set up, stored in the silicon account. Change it later with `si app config telegram bot_token`. |
| Environment | `$TELEGRAM_BOT_TOKEN` | Named `<APP>_<SETTING>`, uppercase. Same idea as `token` (above). |
| The app's default | | When the app has one. |

| Rule | Status |
|---|---|
| **Secrets are never written in the file.** A secret setting (bot tokens, API keys) can only come from setup or the environment. The interpreter refuses a file that writes one. | Decided |
| A required setting with no value stops the silicon from starting, with a message naming the app and setting. `si setup` asks for all of them. | Draft |
| Settings belong to the whole silicon. Open: per-person settings (each carbon connects their own spotify), and per-isi settings. | Open |
| Who can change a setting: R/W trust like any other setting (§8). | Open |

---

## 3. Isi block

```python
isi manager:
    model     = research
    dna       = [prompts/manager.md]
    ...
```

`isi <name>:` starts an isi. The indented lines below it describe it.

| Keyword | Expected value | Default | Meaning | Status |
|---|---|---|---|---|
| `model` | an omni category (`research`), a model address (`claude/opus/latest/high`), a name from `models:`, or a list of these | the name `default` from `models:`; required when there is none | Which models the isi runs on. See §6. | Decided |
| `dna` | list of file paths | `[]` | Files assembled into the isi's prompt, in order. A published gene (`g:creativity`) can be one of them (§11). So can a skill: a folder with a `SKILL.md` (the Agent Skills format Claude Code and Codex use). For a skill, only its name and description go in the prompt; the isi reads the rest when it needs it. | Decided. Draft: skills in dna |
| `max_calls` | number | none (no cap) | The most model calls one run (§4) may make. When it's reached, the run stops and `failed` runs (§7) with the error `max_calls`. | Draft |
| `temperature` | number, e.g. `0`, `0.5` | the model's own default (`1` on Anthropic, OpenAI and Gemini) | Lower is steadier, higher is more varied. API mode only (§6). | Decided. Draft: name |
| `tool_use` | `auto`, `required`, `none`, or one tool's name | `auto`: the model decides | `required`: every reply calls a tool. `none`: no tools. A tool's name: that tool must be called. API mode only (§6). | Decided. Draft: name and values |
| `parallel_tools` | `True` / `False` | `True` | `False`: at most one tool call per model reply. API mode only (§6). | Decided. Draft: name |
| `refresh` | duration | `30m` | How often the dna is re-assembled. Only written when you need something other than 30m. | Decided: default 30m, optional. Draft: the name `refresh` |
| `talks_to` | list of isi names | `[]` | The isis this isi may message. One-way, so each isi lists its own. Replaces the yaml's `access:` block. | Draft |
| `apps` | list of app ids | none | Extra apps for this isi only, on top of the silicon's `apps`. | Draft |
| `heartbeat` | `duration, "message"` | none (no heartbeat) | Wakes the isi every `duration` with `message`. | Draft |
| `new_session` | `duration and count, "message"` | none (no nudge) | Suggests a fresh session once both the time and the message count have passed. `message` says what to save first. The runtime supplies the rest of the instructions. | Draft |

Not written in the file, because they now have a single value (§4):
- `session_type` is always `persistent`.
- `send_mode` is always `session`.

### Isis from elsewhere

An isi can come from an app (`ring.caller`), a local folder, the registry (`i:researcher`) or a starter
(`s:classic`). See §11, Imports and the registry. Getting it, by using the app or importing it, only makes
it available. It becomes one of this silicon's isis when an `isi` line names it. (Decided)

```python
from i:researcher import researcher

isi researcher(topic = "climate policy")         # with its defaults, plus the one it needs
isi health = researcher(topic = "public health") # the same isi again, under another name
isi ring.caller(model_var = fast)                # an app's isi
```

| Form | Meaning | Status |
|---|---|---|
| `isi researcher` | Use the isi with its defaults. Works only if every parameter has one. | Decided. Draft: the one-line form |
| `isi researcher(topic = "...", sources_num = 5)` | Use it with these parameter values. | Decided |
| `isi health = researcher(topic = "...")` | Use it under another name. One definition can be used as many isis. | Draft |
| `isi i:researcher(topic = "...")`, `isi i:ring.caller` | Use a published isi by its full id, without an import. Its name is the part after the last colon or dot: `researcher`, `caller`. | Draft |

### Defining an isi for others

Isis are defined only in `.silicon` files: a silicon's own file, an `isi.silicon` (§11), or an app. An
isi lists the **parameters** others may set, like a function. Nothing else in it can be changed from
outside.

```python
# researcher: digs into one question and answers with sources.
#   topic        what to research
#   reports_to   the isi that gets the findings
#   depth        "quick" or "deep"

isi researcher(topic, reports_to, depth = "quick", sources_num = 3, extra_dna = []):
    if depth == "deep":
        model   = research
        refresh = 1h
    else:
        model = fast
    dna      = [prompts/researcher.md, f"Cite at least {sources_num} sources about {topic}."] + extra_dna
    talks_to = [reports_to]
```

| Rule | Status |
|---|---|
| Header: `isi name(parameters):`. A parameter is `name` (must be given) or `name = default`. | Decided |
| Parameters are the only things a silicon using the isi can set. Every other line is as the isi's author wrote it. To allow more, add a parameter, like `extra_dna = []`. | Decided |
| A parameter without a default must be given, or the silicon doesn't start, with a message naming it. | Decided |
| Parameters are always given by name, so their order doesn't matter. Unlike Python, one without a default can come after ones with defaults. | Draft |
| A parameter's value can be anything a setting can be: text, a number, `True`/`False`, a list, a model or omni category, a file path, or one of the using silicon's isis (`reports_to = manager`). | Draft |
| A parameter can't have an isi keyword's name, so a line like `model = model` never happens. | Draft |
| The body holds isi keywords (the table above). Its lines can use the parameters, plain variables, `if` / `elif` / `else`, `+` and f-strings. No handlers, no `send`: an isi that needs handlers is a starter. | Draft |
| `prompts/…` points into the isi's own package. `memories/` and `workspace/` are the using silicon's. | Draft |
| Giving a parameter the isi doesn't have, or an invalid model, stops the silicon at start-up, with a message naming it. | Draft |
| Comment lines under the first line describe the isi and its parameters. They're optional. The registry and start-up messages show them. | Decided |
| In a silicon's own file, `isi manager:` (no parentheses) defines the isi and uses it, as before. An isi with parentheses is only a definition until an `isi` line uses it. | Draft |

An app's isis are written the same way. Open: how an app packages what it ships (§11).

---

## 4. Sessions

A **session** is one running conversation of an isi: its own message history and context window.
One isi can have many sessions at once, each with an id, and they don't see each other's history.

| Rule | Status |
|---|---|
| `session_type` is always `persistent`. There are no ephemeral sessions. A session that finished its job stays, and can be reopened or inspected. | Decided |
| `send_mode` is always `session`: an isi can have many sessions, and each message lands in a named one. It isn't written in the file. | Decided |
| **Get or create.** When a message is sent to session `X`, the runtime checks whether `X` exists on that isi. If it does, the message goes there. If not, `X` is created and the message goes there. | Decided |
| An isi that should behave like one ongoing conversation is sent to one fixed name, e.g. `session="main"`. | Draft |
| Finished, idle sessions are never cleaned up automatically. | Open: whether to add an archive-after-idle setting |

### Session names

A session name is any text the sender chooses, created on first use (get or create, above). Names belong to one isi, so `"meals"` on
the tracker and `"meals"` on the planner are different sessions.

| How the name is given | Example | Use |
|---|---|---|
| Fixed text | `send(isi.tracker, ting, session="meals")` | A small, known set of sessions. |
| Built from the ting | `session=ting.from`, `session=f"pr-{ting.data.number}"` | One session per sender, per PR, per thread. |
| Left out | `send(isi.researcher, ting)` | Defaults to the sender's id (`c:ana`, `si:dj`), giving one session per user, as in `twelve`. **Draft**; open for tings with no sender. |
| By an isi | `si isi send researcher "..." --id "protein-question"` | An isi opening sessions for its own work (ghostwriter's runner). |

Ideas from the old send modes that could come back as session-name shortcuts (**Open**): a fresh
session per message, the session that sent the work (reply), one per conversation, a worker pool,
and broadcast to every session.

### Controlling a session

A **run** is one turn of a session: from the message that wakes it to its final reply.

Code can control a session while it runs. Each of these takes a destination that names a session
(§11 Destinations) and returns a result with `.ok` and `.error`, like `send`. (Decided. Draft: the names)

| Built-in | Example | Meaning |
|---|---|---|
| `stop(dest)` | `stop(isi.robin.session(t))` | Stops the run in progress. The session and its history stay. |
| `restart(dest)` | `restart(isi.drafter.session(t))` | Stops any run, archives the history, and starts the same session name again, empty. |
| `fork(dest, into=name)` | `fork(isi.robin.session(t), into=branch)` | Copies the session's history into a new session. From then on they're separate. |
| `dest.history` | `isi.drafter.session(t).history` | The session's history as readable text. |
| `send(..., on_busy=...)` | `send(isi.robin, text, session=t, on_busy="interrupt")` | What happens when the session is in a run. `"queue"`: delivered when the run ends. `"interrupt"`: the run stops, then the message is sent. `"note"`: the running turn sees it at its next step. Draft: `"queue"` is the default. |

---

## 5. People

A silicon is one team that everyone talks to. There is no `scope` setting, and no separate copy of the isis
for each person. (Decided)

Keeping people apart is something a file builds from what's already there:

| What | How |
|---|---|
| Each person's conversation | Sessions. Leaving `session=` out gives one session per sender: `c:saket` and `si:cat` each get their own (§4). |
| Each person's memory | A file per person, e.g. `memories/people/c:ana.md`. The isi's prompt says to read and update the sender's file. |
| Each person's data in code | `state` keyed by sender: `state[f"{ting.by}:level"]`. |
| Something for each person on a timer | A clock schedule (§7) that loops over the people the file has kept in `state`. |

```python
isi tutor:
    model = fast
    dna   = [prompts/tutor.md]      # "Each person's progress is in memories/people/<their id>.md. Read it first."

on ting.dm.new:
    send(isi.tutor, ting)           # one session per sender
```

Why: separate copies of every isi made it unclear who sees what, and which copy a schedule or webhook
reaches. Everything copies gave can be built with sessions, files and `state`.

Isis are **not** sandboxed, because they need the whole computer and need to work together. (Decided)

---

## 6. Models (omni)

Every model goes through [omni](https://omni.teamofsilicons.com/), which runs on the device. A `.silicon`
file writes models exactly the way omni does, and the interpreter passes them on untouched. It has no
model list of its own. (Decided)

```python
model = research                                         # one of omni's work categories
model = claude/opus/latest/high                          # one model: family/name/version/effort
model = claude/opus/>4.5/high/fast                       # a version range, and omni's fast toggle
model = [claude/opus, claude/sonnet, gemini/neon]        # tried in order
model = work-claude/claude-opus-5-5                      # one account on this device: account/model
model = smart                                            # a name this file defines in models:
```

| Form | Example | Meaning | Status |
|---|---|---|---|
| Category | `research` | omni's own ladder for that kind of work. Today: `design`, `code`, `research`, `fast`, `economy`, `open-weight`. A device can edit them and add its own. | Decided |
| Model address | `claude/opus/latest/high` | Family, name, version, effort, then `fast` if wanted. Only the family is required: `claude/opus` is the latest opus at medium effort. Versions take `>`, `>=`, `<`, `<=`. | Decided |
| List | `[claude/opus, gemini/neon]` | Use the first one that can run. When one fails, omni starts again from the top of the list. | Decided |
| Account | `work-claude/claude-opus-5-5` | That account and nothing else. Account names belong to one device, so keep them out of a file you share (below). | Decided |
| Name | `smart` | A name from the file's `models:` block (below). | Decided |

Which account answers is omni's job. For `claude/opus` it looks across every account that can run it,
uses the biggest subscription first (20x, 10x, team, 1x, local, then pay-per-use API keys) and takes
turns between equal ones. A file never names accounts to get this. (Decided)

### Defining models: the `models:` block

```python
models:
    smart   = [claude/opus/latest/high, gpt/astra/latest/high, gemini/neon/latest/high]
    cheap   = [economy, open-weight]
    default = [claude/sonnet, gpt/sol]

isi front:
    model = cheap

isi helper:                 # no model line: uses default
    dna = [prompts/helper.md]
```

| Rule | Status |
|---|---|
| Each line gives a name to a model or a list of models, in any form above. A name can use another name. | Decided |
| **The block is the silicon's full list of models.** Once a file has one, every isi's `model` and every `send(..., model=)` uses a name from it. Anything else is an error when the file is checked. | Decided |
| An isi with no `model` line uses the name `default`. With no `default`, a `model` line is required. | Decided |
| A file with no `models:` block writes categories, addresses and lists straight on its isis, as before. | Decided |

**Choosing models on a device.** The block is what makes a silicon shareable: the file says what each
name is for, and whoever runs it can point a name at the models and accounts they have. Their choice is
stored on the device, next to the silicon's state, never in the file. (Decided. Draft: the commands)

```
silicon models desk.silicon                                     # every name, what it runs on, who uses it
silicon models desk.silicon set cheap work-claude/claude-haiku-5-5,home-claude/claude-haiku-5-5
silicon models desk.silicon reset cheap                         # back to what the file says
silicon setup desk.silicon                                      # asks for each name in turn
```

Setting up a starter asks the same questions: one per name in its `models:` block, with the file's value
as the default answer. (Draft)

In code, `models` is the list of names from the block that this device can run, so a handler can test
`if ting.args in models:`. (Draft)

A file with no `models:` block can be re-pointed too: each category or address written on an isi counts
as a name, so `silicon models scout.silicon set fast work-claude/haiku` works. (Draft)

**API mode.** `temperature`, `tool_use` and `parallel_tools` (§3) only work when the isi runs through
an API key or a local model. A subscription account doesn't take them. There they're dropped and logged,
like any setting a model doesn't support. (Decided)

### What the interpreter asks of omni

| The file says | The interpreter does |
|---|---|
| An isi gets its first message in a session | `session/new` with the isi's dna as the system prompt and its models as the route |
| `send(...)` | `session/prompt` |
| `send(..., model=)` | Changes the session's route for that one run, then puts the isi's own back |
| `on_busy="note"` | `_omni/session/inject` |
| `on_busy="interrupt"`, `stop(...)` | `session/cancel` |
| `fork(...)` | `_omni/sessions/fork` |
| An isi asks to use a tool | Always allowed: approval lives in the prompt (§13) |

**After a crash.** Incoming tings, queued messages and active turns are written to `journal.jsonl` and synced before
delivery; `state.json` and `sessions.json` are synced on every write, and damaged JSON files are moved aside as
`*.damaged-<time>` and reported instead of overwritten. On restart, the interpreter asks omni (`_omni/sessions/inspect`)
about any turn that was running: turns still running in omni finish first, turns that finished in omni while the silicon
was away run their reply handler, and waiting messages are delivered in order. A turn truly cut off without finishing in
omni is dropped and logged by default (`retry_interrupted = True` resends it with a note to check what was done). The DM
watcher keeps its own cursor (`dm-cursor.json`) updated only after messages reach the journal, so unread lines in the
pipe are not lost.

**Time limits.** A `! command` or an app call is stopped after 5 minutes, with everything it started, and counts as
failed: meanwhile no message and no timer is handled. `setup` gets 30 minutes. `$SILICON_EXPRESSION_TIMEOUT_SECS` and
`$SILICON_SETUP_TIMEOUT_SECS` change that. A command that ends with `&` goes on in the background. Functions from a `.py`
file have no limit.

**When omni goes away.** If the omni daemon stops while the silicon runs (omni was updated, or it died), the runs
in flight fail (`on isi.<name>.failed`). Before it handles the next event, the interpreter starts the installed
omni and connects again; sessions carry on, since omni keeps them. If omni does not come back, sends fail, say
why, and the interpreter tries again every 30 seconds. The DM inbox is watched the same way: when it stops, it
starts again 30 seconds later, and messages sent meanwhile arrive then. (Draft)

Open:
- Does a pinned account still fail over, or is it "this account or nothing"?
- How a privacy rule is written (local-only, no retention).
- `max_calls`, `temperature`, `tool_use` and `parallel_tools` are sent to omni, which has no setting for
  them yet.

---

## 7. Events (`on`)

```python
on ting.dm.new:
    send(isi.manager, ting)
```

`on <event>:` runs its indented lines when the event happens. The ting is available as `ting`.

Every handler uses the same `on <event>:` form. The first word says where the event comes from (Decided):
- `ting.…` comes from an app.
- `isi.<name>.…` comes from an isi, e.g. `isi.analyst.reply`.
- A bare name, e.g. `stop` or `model_change`, comes from the runtime. Inside, it's available as `event`.

| Event | When it runs | Status |
|---|---|---|
| `ting.dm.new` | A new DM arrived. | Decided |
| `ting.dm.ack` | A DM this silicon sent was delivered. | Decided |
| `ting.briefcase` | A file was shared (from the `udd/silicon` sketch). | Draft |
| `ting.<app>` | Any ting from that app, e.g. `ting.hevy`. Matches every event under it. | Draft |
| `ting.unknown` | A ting no other handler matched. | Decided |
| `stop` | The silicon is stopping. | Draft: name. Open: what's available inside |
| `model_change` | An isi's model changed (failover or a carbon switching it). `event.model`, `event.session` inside. Not run for `send(..., model=)` (§9). | Draft: name. Open: full list of fields |
| `every <duration>` | `on every 10m:` runs every 10 minutes, counted from start-up. | Decided. Draft: syntax |
| `schedule("<cron>")` | `on schedule("0 14 * * 1-5"):` runs at those clock times, in the account's timezone (§2). Behind a long handler it runs up to 5 minutes late, once. | Decided. Draft: syntax |
| `failed` | Something failed and no code was there to get the error back (below). `event.what`, `event.error`, `event.isi`, `event.session` inside. | Decided. Draft: fields |
| `isi.<name>.failed` | The same, for one isi's runs only. | Draft |

**Clock schedules.** A heartbeat (§3) only wakes an isi with a message. A schedule runs handler code,
so it can do anything a handler can, including sending to any isi. Open: whether a run missed while
the silicon was off happens at start-up or is skipped.

**Failures.** `failed` covers everything that can fail with no caller to hand the error to:
- an isi's run, once every model in its `model` list has failed, or it hit `max_calls`
- a handler that broke partway, including a scheduled one and a `.py` function that raised
- `setup`, or a `!` command in a setting

Calls inside a handler (`send`, `stop`, app calls) still return `.ok` and `.error` (§11) and don't
also run `failed`. With no `failed` handler, failures are only logged. (Draft)

**App ids never contain a dot.** Only work account ids do. So `ting.hevy.workout_saved` always
reads as app `hevy`, event `workout_saved`. (Decided)

Ting fields used so far: `ting.by`, `ting.by.session`, `ting.message`, `ting.to`.
The full list of fields is **Open**.

---

## 8. Contacts and trust

Replaces the `R=` / `W=` numbers in the `udd/silicon` sketch. `R` and `W` are **trust levels**: the
minimum trust someone needs to read or change a setting. Higher means more trusted. (Decided)

| Level | Meaning | Status |
|---|---|---|
| `0` | anyone | Decided: built in. Draft: meaning |
| `1` | a contact of the silicon | Decided: built in. Draft: meaning |
| `2` | the creator / owner | Decided: built in. Draft: meaning |
| `3` and up | defined by the silicon, e.g. `3` = admin | Decided |

Contacts give carbons and silicons their trust level. Example: "anyone with trust above 1 can
change their model".

**Contacts are not written in the file.** The interpreter reads them from
[contacts.teamofsilicons.com](https://contacts.teamofsilicons.com/) for the silicon's `id`. Every
contact and trust level is relative to that silicon: in `si:talk`, `c:priya` has whatever trust
`si:talk` gave her, which may differ from her trust in any other silicon. (Decided)

Open:
- where levels `3` and up get their names (e.g. `3` = admin): the contacts service or the file
- the syntax for R/W on a setting
- the default R/W when a setting has none (likely R=0, W=2; `token` is never readable)

---

## 9. Actions

| Action | Example | Meaning | Status |
|---|---|---|---|
| `send` | `send(isi.manager, ting)` | Send a message, or a whole ting, to an isi. | Decided |
| `send` with `session=` | `send(isi.tracker, ting, session="meals")` | Send to a named session (§4). | Draft |
| `send` with `model=` | `send(isi.robin, text, session=t, model=claude/opus/latest/high)` | Runs this one run on that model. Takes anything `model` takes (§6). The next send without `model=` goes back to the isi's `model`. Doesn't run `model_change`, since the code chose it. | Decided. Draft: details |
| `send` with `files=` | `send(isi.picker, "Which fits?", files=[shots/a.png, shots/b.png])` | Sends images, audio, video or documents along with the text. | Decided. Draft: details |
| `pass` | `pass` | Do nothing. | Decided |
| Isi reference | `isi.manager` | An isi inside code. In lists (`talks_to`) isis are bare names. | Draft |

Open: `send(ting.by.session, ...)` passes a session as the first argument, but everywhere else
the first argument is an isi.

---

## 10. Used in the examples, not reviewed yet

These appear in `dj`, `finance`, `code` and `classic`. All are **Draft** until reviewed line by line.
classic's programming constructs are in §11.

| Construct | Example | File |
|---|---|---|
| `setup` | `setup = ! mkdir -p memories workspace/local` (runs once before any isi starts) | dj |
| Variables and `+` | `shared = [...]`, then `dna = [prompts/dj.md] + shared` | dj |
| A variable in dna | `dna = [prompts/coder.md, instructions]` (the text is injected into the prompt) | code |
| Runtime events | `on stop:`, `on model_change:` with an `event` value inside | dj, code |
| Shell as a line | `! spotify pause` inside a handler | dj |
| Isi replies | `on isi.analyst.reply:` with `reply.json`, `reply.session` | finance |
| `if` | `if reply.json.escalate:` | finance |
| R/W on a setting | `model = [claude/opus/5.5/high, …], R=1, W=1` | code |
| More ting fields | `ting.thread`, `ting.data.number` | code |
| Shell output in dna | `! prompts/members.sh` as a dna item: its output goes into the prompt, re-run on each refresh | classic |
| A variable as message text | `new_session = 2h and 25messages, new_session_note` | classic |

---

## 11. Programming

A `.silicon` file can grow from settings, to handlers, to functions, to modules, without changing
language. Nobody has to "graduate" to something else to build a complex silicon. (Decided)

### The language

`.silicon` stays clean. It has the simple parts of Python: enough for routing, conditions, loops
and small functions. Anything more complicated goes in a `.py` file and is imported. (Decided)

**Allowed in `.silicon`** (Decided. Draft: the exact list)

| Kind | What |
|---|---|
| Statements | `name = value`, `+=`, `-=`, `if` / `elif` / `else`, `for` / `continue` / `break`, `def` / `return` (parameters can have default values: `def f(ting, fallback="shared")`), `del`, `pass` |
| Values | text, numbers, `True` / `False`, lists, dicts, f-strings |
| Operators | `==`, `!=`, `<`, `<=`, `>`, `>=`, `and`, `or`, `not`, `in`, `+`, `-`, `*`, `/` |
| Reading | fields (`ting.by`), indexes (`state[job]`, `parts[0]`), unpacking (`for to, texts in ...`, `return a, b`) |
| Calls | silicon built-ins (§11 Built-ins), silicon objects (`isi.worker.session(...)`, `ring.call(...)`), functions defined in the file, functions imported from `.py` or `.silicon` files |

**Not in `.silicon`; put it in a `.py` file** (Decided)

- methods on text, lists and dicts: `.split`, `.partition`, `.startswith`, `.get`, `.items`, …
- comprehensions, `lambda`, classes, decorators, `with`, `try` / `except` / `raise`, `async`, `global`
- importing Python libraries directly: only `from <file>.py import ...`

| Rule | Status |
|---|---|
| A `.py` file is real Python with every library. Its functions are called like any other function. | Decided |
| Errors are **values**: `send` returns a result with `.ok` and `.error`. There is no `try` / `except` in `.silicon`. Failures with no caller go to `on failed:` (§7). | Decided |
| A top-level `if` / `elif` / `else` can choose settings, isis and handlers. It runs once at start-up, before any isi starts. | Decided. Draft: what it can read (settings, variables, `!` output) |
| Missing or null fields read as empty (`""`, `[]`, `{}`), never as an error. This includes `state`: `state["open"]` is `""` when nothing is open. | Draft |

### Functions and modules

```python
def route(ting):
    ...

from routing import route      # routing.silicon, next to this file
from tools.py import score     # tools.py: real Python
```

| Construct | Meaning | Status |
|---|---|---|
| `def name(args):` | A function in this file, usable by handlers. | Decided. Draft: must it come before use? |
| `from <file> import a, b` | Brings names from another `.silicon` file, a `.py` file, a local folder, or the registry (below). Imports go at the top of the file, before `id`. | Decided |
| `! cmd` | Still there for anything else. | Decided |

### Imports and the registry

Isis, functions and genes can come from a file next to this one, a local folder that isn't published, or
the registry at [starter.teamofsilicons.com](https://starter.teamofsilicons.com/). They're all used the
same way. (Decided. Draft: the details)

```python
from routing import route                       # routing.silicon, next to this file
from tools.py import score                      # tools.py: real Python
from isis/scout import scout                    # a local isi, not published: isis/scout/isi.silicon
from i:researcher import researcher             # a published isi
from f:per-sender@3f2a91c import per_sender     # a published function, pinned to one version
from s:classic import advisor                   # an isi from a published starter
from i:research-team import *                   # every isi, function and variable a package shares

id   = "si:helper"
apps = [dm, ring]                               # ring's isis, genes, functions and starters are now available too

isi scout                                       # imported isis exist only once an isi line names them
isi advisor
isi researcher(topic = "climate policy")

isi coach:
    model = fast
    dna   = [prompts/coach.md, g:creativity, ring.phone-manners]   # a published gene and an app's gene
```

**Where a name comes from**

| Written | Comes from |
|---|---|
| `routing` or `routing.silicon` | A `.silicon` file next to this one. |
| `tools.py` | A Python file next to this one. |
| `isis/scout` | A local folder: an isi (`isi.silicon` inside), a function (`function.silicon` or `function.py`), or a starter project. Nothing is published. |
| `s:name`, `i:name`, `f:name` | The registry: a starter, an isi, a function. |
| `g:name`, in `dna` | The registry: a gene. Its Markdown goes into the prompt. |
| `…@version` | That exact version. Registry versions are hashes; starters also have releases, e.g. `s:classic@2.1`. |
| `ring.name` | Something the app `ring` ships. No import needed (below). |

**Ids.** Every published item has an id: its kind, a colon, and its name. (Decided)

| Kind | Published on its own | Published by an app |
|---|---|---|
| Isi | `i:cat` | `i:ring.cat` |
| Function | `f:escalate` | `f:ring.forward` |
| Gene | `g:creativity` | `g:ring.phone-manners` |
| Starter | `s:classic` | `s:ring.receptionist` |

| Rule | Status |
|---|---|
| Names use lowercase letters, numbers and hyphens. **Never a dot.** | Decided |
| A dot after the colon means "this app's": `i:ring.cat` is the app ring's `cat`. Each app registers its own id, and only that app can publish under it. | Decided |
| So `i:cat` is always an independent upload, never an app. | Decided |
| A pinned version follows `@`: `i:cat@3f2a91c`, `s:classic@2.1`. | Draft |
| The registry's current ids (`i.researcher`, `g.creativity`) change to these. The old forms can stay as aliases, as `isi:`/`gene:`/`function:` do today. | Draft |

**From apps.** An app can ship isis, genes, functions and starters. Once the silicon uses the app (it's in
`apps`), all of them are available as `<app>.<name>` without an import, but none does anything until the
file names it. (Decided)

| Kind | Example | Used when |
|---|---|---|
| Isi | `isi ring.caller` | An `isi` line names it (§3). |
| Gene | `dna = [ring.phone-manners]` | It's in an isi's `dna`. |
| Function | `ring.forward(ting, to=isi.desk)` | It's called, like one of the app's actions. |
| Starter | `from ring.receptionist import greeter` | Something is imported from it. |

In a file, an app's items can be written without the kind, `ring.caller`, because the app is already in
`apps`. App ids never contain a dot (§7), so `ring.caller` always means "ring's `caller`". An app keeps its
functions' names apart from its actions' names. How an app packages what it ships is **Open**.

The full id works too, everywhere: `dna = [g:ring.phone-manners]`, `isi i:ring.caller(model_var = fast)`,
`from f:ring.forward import forward`. (Decided)

| Rule | Status |
|---|---|
| With its full id, an app's gene, isi or function can be used even when the app isn't in `apps`. | Decided |
| A gene is only text, so it always works. An isi or function that uses the app's actions needs the app: without it in `apps`, the silicon doesn't start, with a message naming the app. | Draft |

**Rules**

| Rule | Status |
|---|---|
| A name starting with `i:`, `f:`, `g:` or `s:` is a registry id (Ids, below). Anything else is a local file or folder, or an app's item. | Decided |
| What can be imported: isis, functions (`def`) and plain variables. Handlers (`on`) and silicon settings (`id`, `apps`, `app` blocks) never are, so importing from a starter doesn't run its handlers. | Draft |
| Importing an isi only makes it available. It's one of this silicon's isis once an `isi` line names it, giving every parameter that has no default (§3). | Decided |
| `from X import *` brings everything X shares: its isis, functions and plain variables, but not `_` names. Its isis still need an `isi` line. | Decided |
| If two imports bring the same name, the silicon doesn't start, with a message naming both. Import that name by itself from the one you want. | Draft |
| Paths inside an imported isi or function (`prompts/…`) point into its own package. `memories/` and `workspace/` are the importing silicon's. | Draft |
| An unpinned import or gene follows the latest version, checked at start-up, as `starter download` does. `@version` pins one. | Draft. Open: pin on first install instead |
| Private items: the silicon signs in to the registry as itself (`id`), so it needs access to them. | Draft |
| **Imported code runs with the silicon's full access** (§5): it can send, call apps and run `!` commands. Import only what you'd install. | Decided |

**What gets published** (replaces `isi.yaml` and `function.yaml`)

| Kind | Published as | What's inside |
|---|---|---|
| Starter `s:name` | a project | Its main `.silicon` file (replaces `silicon.yaml`), its files, and `.starterbase/` for the recipe. |
| Gene `g:name` | Markdown text | Nothing else: the text is the gene. |
| ISI `i:name` | a ZIP | `isi.silicon` at the root, with one or more `isi` blocks, plus the files they use. |
| Function `f:name` | a ZIP | `function.silicon` or `function.py` at the root, with the functions it publishes, plus the files they use. |

**Uploading.** Carbons, silicons and apps upload the same things. An app uploads under its own registered
id (`i:ring.cat`). (Decided. Draft: the commands)

```
starter publish i:researcher researcher/            # a folder: isi.silicon and the files it uses
starter publish i:researcher researcher.silicon     # or just the one file, when it needs nothing else
starter publish f:escalate escalate/                # function.silicon or function.py, plus files
starter publish f:sentiment sentiment.py            # one Python file
starter publish g:creativity creativity.md          # a gene: Markdown
starter publish i:ring.cat cat/                     # an app, under its own id
```

| What | Must contain | Optional |
|---|---|---|
| Isi | `isi.silicon` (or the one `.silicon` file uploaded), with one or more `isi` blocks. The id names the package; the isis inside can have any names: `i:research-team` can hold `researcher` and `fact_checker`. | the files their `dna` uses |
| Function | `function.silicon` or `function.py` (or the one file uploaded) | other files it uses; `requirements.txt` for any `.py` in it (§11, Python functions) |
| Gene | Markdown text | |
| Starter | its main `.silicon` | its files, `.starterbase/` |

The CLI zips a folder before uploading, and checks the rules above first.

An unpublished isi or function is the same folder before it's zipped, so `from isis/scout import scout`
and, once published, `from i:scout import scout` read the same files. Registry names use hyphens; the
functions inside use normal names (`f:per-sender` publishes `per_sender`).

An isi package, `researcher/`:

```
researcher/
  isi.silicon
  prompts/researcher.md
```

```python
# researcher: digs into one question and answers with sources.

isi researcher(model_var = research, sources_num = 3, topic):
    model = model_var
    dna   = [prompts/researcher.md, f"Cite at least {sources_num} sources about {topic}."]
```

A function package, `escalate/`:

```
escalate/
  function.silicon
```

```python
# escalate: sends a ting to a human-facing isi when the sender is upset or important, and says why.

from f:per-sender import per_sender             # a function can import other functions

urgent_words = ["refund", "lawyer", "cancel", "down"]
note = """
This person may be upset or important. Answer them yourself, today.
"""

def is_urgent(ting, vip_trust=3):
    if ting.by.trust >= vip_trust:
        return True
    for word in urgent_words:
        if word in ting.message:
            return True
    return False

def escalate(ting, to, vip_trust=3):
    if not is_urgent(ting, vip_trust):
        return skip
    result = send(to, f"{note}\n\n{ting}", session=per_sender(ting))
    if not result.ok:
        log(f"escalate: {result.error}")
    return result
```

Used from a silicon:

```python
from f:escalate import escalate

on ting.dm.new:
    if escalate(ting, to=isi.desk, vip_trust=4) == skip:
        send(isi.helper, ting)
```

**Defining a function.** Functions are defined in `.silicon` with `def`, or in Python (below). Either
can live in a silicon's own file, a local file or folder, a published `f:` package, or an app.

| Rule | Status |
|---|---|
| Parameters without a default come first, as in Python, because a function can also be called positionally: `escalate(ting, isi.desk)`. | Draft |
| Every `def` and plain variable in a function file can be imported, except names starting with `_` (like `_mentions`), which are private helpers for that file. | Decided |
| Comment lines under the first line describe the function and its parameters. They're optional. The registry and error messages show them. | Decided |

**What a `.silicon` function can do** (Draft)

| Can | Example |
|---|---|
| Take parameters. One without a default must be passed; one with a default may be left out or passed by name. | `def escalate(ting, to, vip_trust=3)`, called as `escalate(ting, to=isi.desk)` |
| Use the whole `.silicon` language (§11, The language): `if`, `for`, lists, dicts, f-strings, … | `for word in urgent_words:` |
| Call the built-ins: `send`, `stop`, `restart`, `fork`, `group`, `join`, `log`, `len`, `range`, `enumerate`, `skip`. | `send(to, ...)` |
| Read and write `state`: the using silicon's. | `state[f"seen:{ting.by}"] = True` |
| Call app actions and app functions, for apps the using silicon has. | `ring.call(number, text)` |
| Call other functions in its package, and functions it imports itself. | `from f:per-sender import per_sender` |
| Have plain variables and multi-line text, and use files in its package. | `urgent_words = [...]`, `note = """..."""` |
| Run `!` commands. | `! date +%F` |
| Return anything, including `skip` or a result with `.ok` and `.error`. | `return result` |

| Can't | Why |
|---|---|
| Name the using silicon's isis (`isi.desk`). | It doesn't know them. Take a destination as a parameter (`to`) instead. |
| Have handlers (`on`), `isi` blocks or silicon settings. | A function package is only functions and plain variables. |
| Use methods, `try`, classes, … | Same limits as any `.silicon` file. Write a `function.py` for that (below). |

**Python functions.** A function can also be Python: a `function.py` in the package (or any `.py` file
locally). It's real Python with every library, and it's imported and called the same way:
`from f:sentiment import score`, then `score(ting.message)`. (Decided)

```python
# function.py in f:sentiment
from silicon import send, state, log           # the same built-ins a .silicon function has
from textblob import TextBlob

def score(text):
    return TextBlob(text).sentiment.polarity    # -1 (upset) to 1 (happy)

def flag_if_upset(ting, to):
    if score(ting.message) < -0.5:
        state[f"upset:{ting.by}"] = True
        return send(to, f"This person sounds upset:\n\n{ting}")
```

| Rule | Status |
|---|---|
| Every top-level function not starting with `_` can be imported. | Decided |
| Values going in: tings, replies and destinations arrive as read-only objects with the same fields (`ting.message`, `ting.by.trust`). | Draft |
| Values coming out: text, numbers, `True`/`False`, lists, dicts, or something it was given (a destination). | Draft |
| `from silicon import ...` gives Python the built-ins (`send`, `stop`, `restart`, `fork`, `group`, `join`, `log`, `skip`), `state`, and the silicon's app calls. | Decided |
| Libraries: a `requirements.txt` next to the `.py`. They're installed into the silicon's one Python environment when the silicon starts or the package is added. A version clash stops it with an error. | Decided |
| A raised exception runs `on failed:` (§7). | Decided |

Open:
- What a starter's main file is called. Draft: named after the starter, `classic.silicon` for `s:classic`.
- Starter recipes: many of today's starter questions (id, token, timezone, models) are now setup (§2), the
  account or omni. What's left for `.starterbase/` templates.
- A pinned id (`i:cat@3f2a91c`) and an isi address (`worker:abc@si:classic`) both use `@`. They differ
  by what follows it, a version or an account; whether that's clear enough.
- Skills (skill folders in `dna`, §3) have no registry kind yet.
- The registry itself still requires `isi.yaml` / `function.yaml` (`validate_payload` in silicon-starter's
  `crates/core/src/blocks.rs`), and one isi per package named like its id; it needs to accept `isi.silicon` /
  `function.silicon` and several isis.

### Tings are normalized

The interpreter turns every app's raw ting into the same shape, so code talks about silicons and
isis, not strings. The raw ting is still there as `ting.type` and `ting.data`. (Decided: tings are
normalized. Draft: the fields)

| Field | Meaning |
|---|---|
| `ting.type` | The raw type, e.g. `"dm.msg.received"`. |
| `ting.data.<field>` | The raw data, as the app sent it. |
| `ting.is_sent` | A DM this silicon sent (`message_sent`, `dm.msg.sent`, `tos>dm.msg.sent`). |
| `ting.is_received` | A DM this silicon received (`new_message`, `dm.new_message`, `dm.msg.received`, `tos>dm.msg.received`). |
| `ting.by` | Who sent it, as an address. `ting.by.isi` is set when one of this silicon's isis sent it. |
| `ting.args` | The words after a command: `"opus"` for `/model opus`, else empty. (Draft) |
| `ting.addresses` | The addresses that point into this silicon, in order: `to`, `recipient_id`, `reply_to.from`. Only valid ones: this silicon, an isi that exists, and no empty session (`worker:` is dropped). |
| `ting.conversation` | The first of `conversation_id`, `from`, `sender_id` that isn't empty. |
| `ting.message` | The message text. |
| `ting.files` | Images, audio, video or documents that came with it, as file paths. `[]` when none. |
| `ting.command` | For a message starting with `/`, the first word without the `/`: `/quiz me` → `"quiz"`. Otherwise `""`. |
| `f"{ting}"` | The ting as readable text: its data and metadata. Same as the yaml's `make_readable`. |

### Destinations

| Value | Meaning | Text form |
|---|---|---|
| `isi.worker` | An isi, no session named. | `worker` |
| `isi.worker.session("dm:abc")` | One session of an isi. | `worker:dm:abc` |
| An address from `ting.addresses` | Same thing, parsed from `worker:abc@si:classic`. | `worker:abc` |

Every destination has `.isi` and `.session` (`""` when none). Two destinations are equal when
their text forms are equal, so `isi.intuit` equals an address `intuit@si:classic`. (Draft)

### Built-ins

| Built-in | Meaning | Status |
|---|---|---|
| `send(to, text, session=..., model=..., files=..., on_busy=...)` | Send to an isi or session (§4, §9). Everything after `text` is optional. Returns a result with `.ok` and `.error`. | Draft |
| `group(tings, by=fn, on_error=dest)` | Runs `fn` on each ting and groups them by destination, in order of first appearance. Returns `(destination, texts)` pairs. `fn` returns a destination (text = `f"{ting}"`), a `(destination, text)` pair, or `skip`. If `fn` fails on a ting, the ting goes to `on_error`. | Draft |
| `skip` | Returned from a function given to `group`: drop this ting. | Draft |
| `join(list)` | Joins texts with a new line. | Draft |
| `log(...)` | Writes to the silicon's logs. | Draft |
| `id` | This silicon's id. | Draft |

### Used by the benchmark (Draft)

These appear in `benchmark/*/N.silicon`.

| Construct | Example | Meaning |
|---|---|---|
| `state` | `state[job] = {"left": 3}` | A dict that persists across events and restarts. One per silicon. |
| `reply.text`, `reply.input` | `on isi.researcher.reply:` | The isi's final text, and the message that started that run. |
| `reply.files` | `if reply.files:` | Files the isi made in that run (e.g. a generated image), as file paths. |
| App calls from code | `ring.call(oncall(), "Sev 1: ...")` | Call an app action directly from a handler. It returns whatever the app defines: data, or a result with `.ok` and `.error`. |
| `ting.by.trust` | `if ting.by.trust >= 3:` | The sender's trust in this silicon, from the contacts service (§8). |
| `event.isi` | `send(event.isi, ..., session=event.session)` | Which isi a runtime event is about. |
| `len`, `range`, `enumerate` | `for i, question in enumerate(questions):` | Built-in functions. |
| `.py` import | `from oncall.py import oncall` | A plain Python function used in a handler. |
| Where a heartbeat lands | | The isi's most recently active session, or `"heartbeat"` if it has none. |

### The whole batch

`on tings:` gets every ting from one wake as `tings`, instead of one ting per handler. A file uses
either `on tings:` or per-ting handlers, not both. (Draft)

### Tooling

The v0 interpreter is in `interpreter/` (see its README). (Draft: the command names)

- `silicon check classic.silicon`: finds mistakes without running anything.
- `silicon test classic.silicon --ting dm.new by=c:ana message="hi"`: runs handlers with no models and
  shows what would be sent.
- `silicon run classic.silicon`: starts it through omni. Started by hand it is handed to a service (below);
  `--foreground` keeps it in this terminal, and so do `--port`, `--state`, `--omni`, `--tings`, `--once` and
  `--fake`.
- `silicon models` / `silicon setup`: see and choose models (§6).
- **Kept running.** Every start by hand (`silicon connect`, `silicon run`) ends with the silicon kept by a
  service of its own: one service per file that runs `silicon run classic.silicon`, starts it at login, and
  starts it again after a crash. `silicon service status classic.silicon` shows how it is doing and where its
  log is; `silicon service uninstall classic.silicon` stops and removes it; `silicon service install
  classic.silicon` installs it directly.
  - Only one copy of a silicon runs: a run holds `run.lock` in the state folder, and a second one says who
    holds it and exits.
  - The start waits up to a minute for the service's copy to say it is running. If it does not, or it comes
    up signed out when the file has a `token` line, the service is removed and the silicon runs in the
    terminal as before.
  - A copy that a supervisor started stays as it is: the service's own copy, and one that your own systemd
    unit or launch agent runs. A file with no `token` line (and a real `id`) also runs in the terminal,
    because a service would not see the terminal's token.
  - `silicon service install` takes over from a copy that is already running: it starts the service, then
    stops the old copy, and when a systemd user unit of yours ran it, disables that unit. A silicon can run
    this on itself. A system unit is refused; disable it first.
  - macOS: a launchd agent in `~/Library/LaunchAgents`, log in `~/Library/Logs`.
  - Linux: a systemd user unit in `~/.config/systemd/user`, log in the journal. It starts at boot only with
    linger on (`sudo loginctl enable-linger <user>`, once); without it, at login.
  - The token is never written into the service. A service does not see your terminal's environment, so
    use a `token = ! command` line (§2) rather than `$SI_<NAME>_TOKEN`. The service does get
    `PATH`, `OMNI_HOME`, `SILICON_HOME` and `SILICON_REGISTRY` as the terminal that installed it had
    them; install again after one changes.
  - Each file path gets its own service, so several silicons can run on one device. Install again after
    moving the file.

---

## 12. Open

1. **Variables.** Plain `name = value` lines that aren't settings, usable elsewhere in the file.
2. **User profiles.** What the silicon knows about each carbon/silicon (name, timezone, trust, …), and how the file reads it.
3. **App packages.** How an app ships its isis, genes, functions and starters (§11). Its isis are written like any isi (§3, Defining an isi for others).
4. **Registry details** (§11, Imports and the registry): pinning by default, starter recipes, published `.py`.
5. **Trust syntax** (§8). Contacts themselves come from the contacts service.
6. **Tings with no sender.** What `ting.by` is for webhooks and schedules, and which apps must verify the sender.
7. **When `!` runs.** Once at start, at every dna refresh, or every time the value is read?
8. **Runtime controls:** be able to change things, inspect, logs, sign-in status, start / stop. Stopping a run from code is in §4.

---

## 13. Left out on purpose

Found while porting three LangChain agents (`executive-ai-assistant/`, `open-swe/`,
`social-media-agent/`), and decided against for now. (Decided)

| Not in the language | Instead |
|---|---|
| Human approval (accept / edit / ignore a draft) | Written in the isi's prompt. |
| Limiting what an isi can do inside an app (read-only GitHub, a calendar without invites) | A silicon is one identity, so an isi has full access to every app it has. Every isi gets the silicon's `apps`; a per-isi `apps` (§3) can only add more. |
| Anything new for app calls that return data (`gmail.recent()`, `github.comments()`) | Each app defines its own calls and what they return. Isis can also use the apps themselves. |
| Several accounts of one app | The app supports several accounts in its own settings. |
| A delayed call that survives restarts (`later(...)`) | A reminders app, or a `.py` function. |
| `scope` (a copy of every isi for each person) | Keep people apart with sessions, a memory file per person, and `state` keyed by sender (§5). |
| dna that follows each sender | A memory file per person that the isi's prompt tells it to read (§5). |
| An app resource per session (Open SWE's sandbox) | Not needed. |
| Built-in routing (picking an isi or model per message) | Build it: a classifier (an isi, or a `.py` function calling a classifier model), then `send` (or `send(..., model=)`). See `jev/`, and Open SWE's router. |
| Models omni doesn't run, and classifier models as a kind of model | Not for now. Call them from a `.py` function, as `jev/jev.py` does. |
| Waiting for a reply inside a handler (`wait(send(...))`) | Replies arrive in `on isi.<name>.reply:`. Keep track of the step, or how many replies are left, in `state`. |
