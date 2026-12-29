"""Signs the silicon in to Silicon Accounts and its apps, turns DM's inbox into tings, and streams the
silicon's activity to Silicon Stream: a few fixed words for everyone, and all of it for whoever `stream = ...` names.

Draft: until apps publish a manifest, an app is a command on PATH that takes `login --slt-stdin`,
`login status --json` and keeps its sign-in under $SILICON_HOME. Only dm's incoming messages are read.
"""
import atexit, datetime, hashlib, json, os, queue, random, re, shutil, subprocess, threading, time

from . import endpoints
from .omni import _apps_bin

ACCOUNTS = shutil.which("silicon-accounts") or os.path.expanduser("~/.apps/bin/silicon-accounts")
STREAM = "silicon-stream"
LISTENING = threading.Lock()                                 # held while a stream adds itself to omni's events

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


HELD = 600      # seconds a program must run before its end counts as a first one. Each new start may sign in anew,
                # so one that ends at once must not be started again and again without longer pauses.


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
    home = os.path.join(rt.state_dir, endpoints.sign_ins())
    os.makedirs(home, mode=0o700, exist_ok=True)
    rt.app_home = home                                         # even before it is signed in: its apps must never act as
    accounts = [ACCOUNTS, "--home", home]                      # whoever else is signed in on this device
    viewers = [str(v) for v in rt.as_list(rt.main.env.get("stream"))]
    signed_in, said, public = [], set(), STREAM not in rt.app_settings   # its only setting is `activity = off` (runtime checks)
    hopeless, turn = False, threading.Lock()                   # whether trying again is no use; one sign-in at a time

    def log(line, kind):                                       # a reason is written once, not at every try
        if line not in said:
            said.add(line)
            rt.log(line, kind=kind)

    def account():
        """Signs the silicon itself in, if it isn't. Whether it is signed in now."""
        nonlocal hopeless
        with turn:
            if hopeless:                                       # Accounts locks out whoever keeps sending a wrong token
                return False
            _, me, _ = _run(accounts + ["login", "status", "--json"], home)
            signed = me.get("authenticated") and me.get("id") == rt.id
            # A token goes only to the chosen Accounts, and back only to the one that accepted it. `at` is where this
            # command would send it; one from before backends had their own addresses does not say.
            chosen = os.environ.get(endpoints.ACCOUNTS_VAR)
            at = _run(accounts + ["accounts", "--json"], home)[1].get("accounts_backend_url")
            issuers, key = rt._read("accounts.json"), hashlib.sha256(token.encode()).hexdigest()[:16]
            if not signed:
                if (chosen or key in issuers) and not endpoints.same_accounts(at, chosen or at or issuers[key]):
                    log(f"not signed in: this silicon uses the Silicon Accounts at {chosen or issuers[key]}, but silicon-accounts "
                        f"names {at or 'no address'}. The token was not sent. Update it: silicon-apps update silicon-accounts", kind="error")
                    return False
                if not endpoints.same_accounts(issuers.get(key, at), at):
                    log(f"not signed in: the token of {rt.id} is from the Silicon Accounts at {issuers[key]}, and this silicon now "
                        f"uses {at}. The token was not sent there. Create a token for {rt.id} at {at} and use that one, or go back "
                        "to the earlier address", kind="error")
                    hopeless = True
                    return False
                ok, me, _ = _run(accounts + ["login", "--silicon", rt.id, "--stk-stdin", "--json", "--quiet", "--force"], home, token + "\n")
                if not ok:
                    hopeless = _error(me).get("code") in ("invalid_credentials", "invalid_input")   # refused, or no STK at all
                    log(f"could not sign in to Silicon Accounts as {rt.id}: {_why(me)}" +
                        (" Correct the token, then start this silicon again." if hopeless else ""), kind="error")
                    return False
            if at and key not in issuers:                      # only once accepted: a mistyped address is never kept
                rt._write("accounts.json", {**issuers, key: at})
            return True

    def attempt():
        """One try at all that is still missing. Whether something is left to try again."""
        nonlocal public
        if not account():
            return not hopeless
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

    rt.account = account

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
        # Named, because without a name silicon-accounts 0.9.0 opens the browser and signs in the person who sits there.
        grant = accounts + ["login", "--app", app, "--silicon", rt.id, "--quiet"]
        ok, status, slt = _run(grant, home)
        if not ok and rt.account():                            # the silicon's own sign-in ended, or an update left it behind
            ok, status, slt = _run(grant, home)
        if ok:
            ok, status, _ = _run([exe, "login", "--slt-stdin", "--json"], home, slt + "\n")
        if ok:
            _, status, _ = _run([exe, "login", "status", "--json"], home)
            who = str(status.get("id") or "")
            ok = status.get("authenticated") and (who == rt.id or ":" not in who)   # some apps only give the uuid
            if not ok and not status.get("error"):
                status = {"error": f"it is signed in as {who or 'nobody'}, not as {rt.id}"}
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


def watch(room):
    """Where people watch a room."""
    return f"{endpoints.page('stream')}/streams/{room}"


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
    rt.log(f"public activity: {watch(room)}", kind="start")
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
    rt.stream_url = watch(room)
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
    `retry` seconds, later more. Lines wait in the queue meanwhile; Stream keeps no history, so viewers see only what's live."""
    waits = pauses(retry)
    while True:
        was, began = stamp(exe), time.monotonic()
        p = subprocess.Popen([exe, "send", room, "--stdin", "--lines", "--track", track, "--type", kind, "-q"],
                             stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True,
                             env={**os.environ, "SILICON_HOME": home})
        rt.children.append(p)
        end_when_replaced(p, exe, was)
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
        if time.monotonic() - began >= HELD:
            waits = pauses(retry)
        wait = next(waits)
        rt.log(f"stream {track} stopped ({why}); trying again in {wait:.0f}s", kind="warning")
        time.sleep(wait)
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


def stamp(exe):
    try:
        st = os.stat(exe)
        return st.st_ino, st.st_mtime
    except OSError:                                         # an update is putting the new one in its place
        return None


def end_when_replaced(p, exe, was, every=10):
    """Ends `p` once an update has replaced its program. The old one would go on for good at the address it knows, also
    when nothing answers there any more; whoever waits for it then starts the new one."""
    def look():
        while p.poll() is None:
            if stamp(exe) not in (None, was):
                return p.terminate()
            time.sleep(every)
    threading.Thread(target=look, daemon=True).start()


DM_CURSOR_FILE = "dm-cursor.json"
DM_CURSOR_MAX_AGE = 23 * 3600    # DM sync cursors expire after 24h unused; use dm's own if older


def _load_dm_cursor(rt, me):
    """Our own DM cursor, if it is fresh and wasn't made stale by an older version running in between."""
    if not hasattr(rt, "_read"):
        return None, 0.0, []
    saved = rt._read(DM_CURSOR_FILE)
    cursor = saved.get("cursor")
    saved_at = float(saved.get("saved_at") or 0.0)
    if not isinstance(cursor, str) or not cursor or saved.get("me") != me:
        return None, 0.0, []
    if time.time() - saved_at >= DM_CURSOR_MAX_AGE:
        return None, 0.0, []
    lock_mtime = getattr(rt, "lock_mtime_ns", None)
    prev_pid = getattr(rt, "prev_pid", None)
    prev_mtime = getattr(rt, "prev_lock_mtime_ns", None)
    same_run = lock_mtime is not None and saved.get("pid") == os.getpid() and saved.get("lock_mtime_ns") == lock_mtime
    same_prev = prev_pid is not None and saved.get("pid") == prev_pid and saved.get("lock_mtime_ns") == prev_mtime
    if not (same_run or same_prev):
        return None, 0.0, []
    seen = [str(x) for x in (saved.get("seen") or []) if x]
    return cursor, saved_at, seen


def watch_dm(rt, exe, home, me, sign_in=lambda: None, retry=30):
    """Feeds `dm inbox --watch` to the silicon as tings. When the inbox ends (network, sign-in, an update of dm), it
    starts again after `retry` seconds, later more. Persists our own cursor after messages are journaled so lines
    still in the pipe are never lost on a kill or update."""
    cursor, cursor_at, saved_seen = _load_dm_cursor(rt, me)
    seen_order = list(saved_seen)
    if hasattr(rt, "dm_ids"):
        seen_order += [i for i in rt.dm_ids() if i not in saved_seen]
    seen, now, waits = set(seen_order), [], pauses(retry)
    atexit.register(lambda: [p.terminate() for p in now])   # the inbox must not outlive the silicon

    def save_cursor(c):
        nonlocal cursor, cursor_at
        if getattr(rt, "_stopping", False) or not hasattr(rt, "_write"):
            return                                          # what came last may not be in the journal any more
        cursor, cursor_at = c, time.time()
        try:
            rt._write(DM_CURSOR_FILE, {"cursor": c, "saved_at": cursor_at, "pid": os.getpid(),
                                       "lock_mtime_ns": getattr(rt, "lock_mtime_ns", None),
                                       "me": me, "seen": seen_order[-500:]})
        except OSError as e:                                # a full disk: dm's own cursor still carries on
            rt.log(f"the DM cursor could not be saved: {e}", kind="warning")

    while not getattr(rt, "_stopping", False):
        was, began, got_output = stamp(exe), time.monotonic(), False
        cmd = [exe, "inbox", "--watch", "--mark-delivered", "--json"]
        used_cursor = bool(cursor and time.time() - cursor_at < DM_CURSOR_MAX_AGE)
        if used_cursor:
            cmd += ["--cursor", cursor]
        else:
            cursor = None
        with subprocess.Popen(cmd, stdout=subprocess.PIPE, text=True,
                              stderr=subprocess.DEVNULL, env={**os.environ, "SILICON_HOME": home}) as p:
            now[:] = [p]
            rt.children.append(p)
            end_when_replaced(p, exe, was)
            for raw in p.stdout:
                got_output = True
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(obj, dict) and obj.get("type") in ("cursor", "start", "reset"):
                    c = obj.get("cursor")
                    if isinstance(c, str) and c:
                        save_cursor(c)
                        if obj.get("type") in ("cursor", "reset") and hasattr(rt, "dm_cursor_saved"):
                            rt.dm_cursor_saved()
                    continue
                ting = dm_ting(obj, me)
                if ting and ting["id"] not in seen:         # the feed is at-least-once
                    if ting["id"]:
                        seen.add(ting["id"])
                        seen_order.append(ting["id"])
                        if len(seen_order) > 2000:
                            seen.discard(seen_order.pop(0))
                    rt.feed([ting])
        if p in rt.children:
            rt.children.remove(p)
        if getattr(rt, "_stopping", False):
            return
        if used_cursor and not got_output and p.returncode:
            cursor = None                                   # don't loop if dm rejected --cursor
        if time.monotonic() - began >= HELD:
            waits = pauses(retry)
        wait = next(waits)
        rt.log(f"dm inbox stopped (exit {p.returncode}); starting it again in {wait:.0f}s", kind="warning")
        time.sleep(wait)
        sign_in()
