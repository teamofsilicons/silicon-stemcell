"""Signs the silicon in to Silicon Accounts and its apps, turns DM's inbox into tings, and streams the
silicon's activity to Silicon Stream: a few fixed words for everyone, and all of it for whoever `stream = ...` names.

Draft: until apps publish a manifest, an app is a command on PATH that takes `login --slt-stdin`,
`login status --json` and keeps its sign-in under $SILICON_HOME. Only dm's incoming messages are read.
"""
import atexit, datetime, json, os, queue, random, re, shutil, subprocess, threading, time

from .omni import _apps_bin

ACCOUNTS = shutil.which("silicon-accounts") or os.path.expanduser("~/.apps/bin/silicon-accounts")
STREAM = "silicon-stream"
LISTENING = threading.Lock()                                 # held while a stream adds itself to omni's events
WATCH = "https://stream.teamofsilicons.com/streams/"

# All that everyone may see. Always one of these phrases, never text from the event: it can hold names, paths and secrets.
DOING = {"prompt": "Started working", "agent_thought_chunk": "Thinking", "agent_message_chunk": "Writing",
         "turn_end": "Finished"}
TOOLS = {"read": "Reading a file", "edit": "Editing a file", "delete": "Deleting a file", "move": "Moving a file",
         "search": "Searching files", "execute": "Running a command", "fetch": "Browsing the web", "think": "Thinking"}
CLAUDE = {"Read": "read", "Edit": "edit", "Write": "edit", "NotebookEdit": "edit", "Grep": "search", "Glob": "search",
          "WebSearch": "fetch", "Bash": "execute", "WebFetch": "fetch"}   # omni calls all of Claude Code's tools "other"
# Programs that may be named: well-known ones and public Silicon Apps. Any other command stays "Running a command".
PROGRAMS = {**{p: f"Using {p}" for p in ("git gh npm npx pnpm yarn bun node python pip uv cargo go make docker curl ffmpeg "
                                         "briefcase calc commit dm hook present remind ring silicon-browser ting write").split()},
            "python3": "Using python", "pip3": "Using pip", **dict.fromkeys(("cat", "head", "tail"), TOOLS["read"]),
            **dict.fromkeys(("ls", "find", "grep", "rg"), TOOLS["search"])}
# The program at each place a shell command can start, past VAR=x, sudo and its folder; `zsh -lc '...'` starts one too.
COMMAND = re.compile(r"""(?:^|[;&|(\n]|\s-\w*c\s)\s*['"]?(?:\w+=\S*\s+|sudo\s+)*(?:[\w.~-]*/)*([\w.-]+)""")


def _run(cmd, home, stdin=None):
    """Whether it worked, the JSON it printed, and its output. One that hangs or can't start didn't work."""
    try:
        p = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=60,
                           env={**os.environ, "SILICON_HOME": home})
    except subprocess.TimeoutExpired:
        return False, {"error": {"message": "no answer within 60 seconds"}}, ""
    except OSError as e:
        return False, {"error": {"message": str(e)}}, ""
    try:
        data = json.loads(p.stdout)
    except ValueError:
        data = {}
    return p.returncode == 0, data if isinstance(data, dict) else {}, p.stdout.strip()


def _error(data):
    error = data.get("error") or {}
    return error if isinstance(error, dict) else {"message": str(error)}


def _why(data):
    return _error(data).get("message") or "it gave no reason"


def pauses(first=5, longest=300):
    """Seconds to wait before each next try: longer every time, and never quite the same, so that silicons that lost a
    server together don't all come back to it in the same second."""
    while True:
        yield random.uniform(0.75, 1) * min(first, longest)
        first = min(first * 2, longest)


def connect(rt, token):
    """Signs the silicon in, to Silicon Accounts and to its apps, and starts what needs that. The token (STK) goes in on
    stdin, never in arguments or logs. Returns the apps that are signed in. What can't sign in now, because a server is
    down or there is no network, is tried again in the background until it can, and joins that list then."""
    home = os.path.join(rt.state_dir, "home")
    os.makedirs(home, mode=0o700, exist_ok=True)
    rt.app_home = home                                         # even before it is signed in: its apps must never act as
    accounts = [ACCOUNTS, "--home", home]                      # whoever else is signed in on this device
    viewers = [str(v) for v in rt.as_list(rt.main.env.get("stream"))]
    signed_in, said, public = [], set(), STREAM not in rt.app_settings   # its only setting is `activity = off` (runtime checks)

    def log(line, kind):                                       # a reason is written once, not at every try
        if line not in said:
            said.add(line)
            rt.log(line, kind=kind)

    def attempt():
        """One try at all that is still missing. Whether something is left to try again."""
        nonlocal public
        ok, me, _ = _run(accounts + ["login", "status", "--json"], home)
        if not (me.get("authenticated") and me.get("id") == rt.id):
            ok, me, _ = _run(accounts + ["login", "--silicon", rt.id, "--stk-stdin", "--json", "--quiet", "--force"], home, token + "\n")
            if not ok:
                wrong = _error(me).get("code") in ("invalid_credentials", "invalid_input")   # refused, or no STK at all
                log(f"could not sign in to Silicon Accounts as {rt.id}: {_why(me)}" +
                    (" Correct the token, then start this silicon again." if wrong else ""), kind="error")
                return not wrong
        left = False
        for app in rt.all_apps():
            if app in signed_in:
                continue
            exe = shutil.which(app)
            if not exe:
                log(f"app '{app}' is not installed on this device", kind="warning")
                continue
            status = _sign_in(rt, exe, app, accounts, home, log)
            if status is None:
                left = True
                continue
            signed_in.append(app)
            if app == "dm":
                again = lambda exe=exe: _sign_in(rt, exe, "dm", accounts, home)
                threading.Thread(target=watch_dm, args=(rt, exe, home, status.get("uuid"), again), daemon=True).start()
        log(f"signed in as {rt.id}; apps: {', '.join(signed_in) or 'none'}", kind="start")
        if viewers and not rt.stream_url:
            try:
                start_stream(rt, accounts, home, viewers, log)
            except (OSError, subprocess.SubprocessError) as e:     # streaming is extra: it never stops the silicon
                log(f"stream not started: {e}", kind="warning")
            left = left or not rt.stream_url
        if public:
            public = False
            threading.Thread(target=start_activity, args=(rt, accounts, home), daemon=True).start()   # never delays the start
        return left

    def keep_trying():
        for wait in pauses():
            time.sleep(wait)
            if not attempt():
                return

    if attempt():
        rt.log("what could not sign in is tried again until it can, with pauses of up to 5 minutes", kind="start")
        threading.Thread(target=keep_trying, daemon=True).start()
    return signed_in


def _sign_in(rt, exe, app, accounts, home, log=None):
    """Signs one app in as the silicon unless it already is. Its login status, or None when it can't."""
    ok, status, _ = _run([exe, "login", "status", "--json"], home)
    if not (status.get("authenticated") and status.get("id") == rt.id):
        ok, status, slt = _run(accounts + ["login", "--app", app, "--quiet"], home)
        if ok:
            ok, status, _ = _run([exe, "login", "--slt-stdin", "--json"], home, slt + "\n")
        if not ok:
            (log or rt.log)(f"could not sign in to {app}: {_why(status)}", kind="warning")
            return None
    return status


def _command(name, log):
    """A Silicon Apps command, installed first if this device doesn't have it. None, said why, when it can't be."""
    find = lambda: shutil.which(name) or next((p for p in [os.path.join(_apps_bin(), name)] if os.path.exists(p)), None)
    if not find():
        apps = shutil.which("silicon-apps") or os.path.join(_apps_bin(), "silicon-apps")
        log(f"{name} is not installed; installing it with Silicon Apps", kind="start")
        done = subprocess.run([apps, "install", name, "--yes"], capture_output=True, text=True, timeout=300)
        if not find():
            why = ((done.stderr or done.stdout).strip().splitlines() or ["it gave no reason"])[0]
            log(f"Silicon Apps could not install {name}: {why}", kind="warning")
    return find()


def stream_rule(viewers):
    """The room's join rule. The silicon owns the room, and an owner may always join."""
    return "everyone" if "everyone" in viewers else "only:" + ",".join(viewers)


def open_room(rt, accounts, home, name, join, log=None):
    """Opens (or updates) the silicon's room called `name`. (command, room id), or None, said why, when it can't."""
    log = log or rt.log
    exe = _command(STREAM, log)
    if not exe or _sign_in(rt, exe, STREAM, accounts, home, log) is None:
        return log(f"stream '{name}' not started", kind="warning")
    ok, owned, _ = _run([exe, "rooms", "ls", "--json"], home)
    if not ok:                                              # never make a second room just because listing failed
        return log(f"stream '{name}' not started: could not list rooms: {_why(owned)}", kind="warning")
    room = next((r for r in owned.get("rooms", []) if r.get("name") == name), None)
    how = ["rooms", "set", room["id"]] if room else ["rooms", "new", "--name", name]
    ok, room, _ = _run([exe] + how + ["--join", join, "--send", "owner", "--json"], home)
    if not ok or not room.get("id"):
        return log(f"stream '{name}' not started: could not open the room: {_why(room)}", kind="warning")
    return exe, room["id"]


def put(q, item):
    try:
        q.put_nowait(item)
    except queue.Full:                                          # the stream is down: drop rather than slow the silicon
        pass


def listen(rt, hear):
    """Adds `hear` to those who get omni's events: the two streams, in the order their rooms open."""
    with LISTENING:
        before = rt.omni.on_event

        def both(sid, update):
            if before:
                before(sid, update)
            hear(sid, update)
        rt.omni.on_event = both


def doing(update):
    """What everyone may know about an omni event: a fixed phrase, or None for nothing."""
    kind = update.get("sessionUpdate")
    if kind != "tool_call":
        return DOING.get(kind)
    tool, given = CLAUDE.get(update.get("title"), update.get("kind")), update.get("rawInput")
    if tool == "execute" and isinstance(given, dict):
        ran = COMMAND.findall(str(given.get("command") or "")[:2000])
        return next((PROGRAMS[p] for p in ran if p in PROGRAMS), TOOLS[tool])
    return TOOLS.get(tool, "Calling a tool")


def start_activity(rt, accounts, home, wait=30):
    """The public room, open to every signed-in account: only that the silicon is at work, in the phrases of `doing`.
    Tries until it opens: silicons that update together all install silicon-stream, and Apps lets only one do it."""
    while True:
        try:
            opened = open_room(rt, accounts, home, f"{rt.id} activity", "everyone")
        except (OSError, subprocess.SubprocessError) as e:
            opened = rt.log(f"public activity not started: {e}", kind="warning")
        if opened:
            break
        time.sleep(wait)
        wait = min(wait * 2, 3600)
    exe, room = opened
    lines, last = queue.Queue(100), {}

    def omni_event(sid, update):
        say = doing(update)
        if say and (say != last.get(sid) or update["sessionUpdate"] == "tool_call"):   # a reply's many chunks: one "Writing"
            last[sid] = say
            put(lines, say)
    listen(rt, omni_event)
    rt.log(f"public activity: {WATCH + room}", kind="start")
    publish(rt, exe, home, room, lines, lambda: _sign_in(rt, exe, STREAM, accounts, home), "public")


def start_stream(rt, accounts, home, viewers, log=None):
    """Sends the room named after the silicon everything the silicon does: each log line as text on `activity`, and
    each log line and omni event (prompts, reply text as it comes, thoughts, tool calls and their output, turn ends)
    as JSON on `events`."""
    opened = open_room(rt, accounts, home, rt.id, stream_rule(viewers), log)
    if not opened:
        return
    exe, room = opened
    lines, events, show = queue.Queue(1000), queue.Queue(5000), rt.log_fn

    def event(e):                                                # one JSON frame per line, far under the 1 MiB limit
        e = {"at": datetime.datetime.now(datetime.timezone.utc).isoformat(timespec="milliseconds"), **trim(e)}
        text = json.dumps(e, separators=(",", ":"), default=str)
        if len(text) > 200000:
            text = json.dumps({"at": e["at"], "kind": e.get("kind"), "session": e.get("session"), "truncated": True})
        put(events, text)

    def tee(line):
        show(line)
        put(lines, line.replace("\n", " ")[:16000])
        event({"kind": "log", "line": line})

    def omni_event(sid, update):
        key = next((k for k, r in list(rt.sessions.items()) if r.get("omni") == sid), sid)   # the reader thread
        event({"kind": "omni", "session": key, "update": update})
    rt.log_fn = tee
    if hasattr(rt.omni, "log"):                                   # omni's tool calls are activity too
        rt.omni.log = tee
    if hasattr(rt.omni, "on_event"):                              # and everything a turn does: text, thoughts, tools
        listen(rt, omni_event)
    rt.stream_url = WATCH + room
    sign_in = lambda: _sign_in(rt, exe, STREAM, accounts, home)
    for q, track, kind in ((lines, "activity", "text/plain"), (events, "events", "application/json")):
        threading.Thread(target=publish, args=(rt, exe, home, room, q, sign_in, track, kind), daemon=True).start()
    rt.log(f"streaming to {rt.stream_url} (watch: {', '.join(viewers)})", kind="start")


def trim(value, limit=8000):
    """Long strings (file contents, command output) cut to `limit` characters, so one event stays one small frame."""
    if isinstance(value, str):
        return value if len(value) <= limit else value[:limit] + f"… ({len(value) - limit} more characters)"
    if isinstance(value, dict):
        return {k: trim(v, limit) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [trim(v, limit) for v in value[:200]]
    return value


def publish(rt, exe, home, room, lines, sign_in, track="activity", kind="text/plain", retry=30):
    """Feeds lines to one long `silicon-stream send`. When it ends (network, sign-in), it starts again after
    `retry` seconds. Lines wait in the queue meanwhile; Stream keeps no history, so viewers see only what's live."""
    while True:
        p = subprocess.Popen([exe, "send", room, "--stdin", "--lines", "--track", track, "--type", kind, "-q"],
                             stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                             env={**os.environ, "SILICON_HOME": home})
        rt.children.append(p)
        try:
            while p.poll() is None:
                p.stdin.write(lines.get() + "\n")
                p.stdin.flush()
        except OSError:                                         # it ended between two lines
            pass
        p.kill()
        _, err = p.communicate()                                # reaps it and closes its pipes
        why = (err.strip().splitlines() or [f"exit {p.returncode}"])[-1]
        rt.children.remove(p)
        rt.log(f"stream {track} stopped ({why}); trying again in {retry}s", kind="warning")
        time.sleep(retry)
        sign_in()


def dm_ting(line, me):
    """One line of `dm inbox` -> a ting, or None for our own messages, receipts, deletions and cursors."""
    msg = line.get("message") or {}
    sender = msg.get("sender") or {}
    if line.get("type") != "message" or sender.get("uuid") == me or msg.get("deleted_at") or msg.get("inaccessible") \
            or msg.get("edited_at"):
        return None
    voice = msg.get("voice") or {}
    files = list(msg.get("attachments") or []) + ([voice.get("url")] if isinstance(voice, dict) and voice.get("url") else [])
    data = {"from": sender.get("id", ""), "message": msg.get("message") or msg.get("voice_transcript") or "",
            "conversation_id": line.get("conversation_id", ""), "message_id": line.get("message_id", "")}
    if files:
        data["files"] = files
    if data["conversation_id"].startswith("g:"):
        data["group"] = data["conversation_id"]
    return {"type": "dm.msg.received", "id": line.get("event_id", ""), "data": data}


def watch_dm(rt, exe, home, me, sign_in=lambda: None, retry=30):
    """Feeds `dm inbox --watch` to the silicon as tings. When the inbox ends (network, sign-in, an update of dm), it
    starts again after `retry` seconds. DM keeps the cursor, so messages sent meanwhile arrive then."""
    seen, now = set(), []
    atexit.register(lambda: [p.terminate() for p in now])   # the inbox must not outlive the silicon
    while True:
        with subprocess.Popen([exe, "inbox", "--watch", "--mark-delivered", "--json"], stdout=subprocess.PIPE, text=True,
                              stderr=subprocess.DEVNULL, env={**os.environ, "SILICON_HOME": home}) as p:
            now[:] = [p]
            rt.children.append(p)
            for raw in p.stdout:
                try:
                    ting = dm_ting(json.loads(raw), me)
                except ValueError:
                    continue
                if ting and ting["id"] not in seen:         # the feed is at-least-once
                    seen.add(ting["id"])
                    rt.feed([ting])
        rt.children.remove(p)
        rt.log(f"dm inbox stopped (exit {p.returncode}); starting it again in {retry}s", kind="warning")
        time.sleep(retry)
        sign_in()
