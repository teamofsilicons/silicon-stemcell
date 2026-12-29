"""Loads a .silicon file and runs it: evaluator, isis, sessions, events, timers."""
import ast, collections, datetime, importlib.util, json, os, queue, re, shutil, signal, subprocess, sys, tempfile, threading, time

from . import endpoints
from .lang import ISI_SETTINGS, SiliconError, old_times, parse
from .omni import FakeOmni, OmniError
from .values import (EMPTY, SKIP, Address, Bare, Count, Dest, Duration, Obj, SessionRef, Shell, Ting, deep,
                     result, text)

CATEGORIES = ("design", "code", "research", "fast", "economy", "open-weight")   # omni's categories.json
RECEIVED = ("new_message", "dm.new_message", "dm.msg.received", "dm.new")
SENT = ("message_sent", "dm.msg.sent", "dm.ack")
SETTINGS = ("id", "token", "home", "apps", "setup", "stream", "retry_interrupted", *endpoints.SETTINGS)
NUDGE = "This session has been running a while. If it's a good moment, start a fresh one."
INTERRUPTED = "Your previous run was interrupted before finishing. Check what was already done before continuing."
LIMITS = {"EXPRESSION": 5 * 60, "SETUP": 30 * 60, "CHECK": 60}       # seconds a command may take, as for silicon.yaml (src/process.rs)
CATCH_UP = 5            # minutes a clock schedule may be late and still run
JOURNAL_LINES = 256     # the journal is shortened when it grows past this
current = None          # the running Silicon, for `from silicon import send, state, log`


class Return(Exception):
    def __init__(self, value):
        self.value = value


class Break(Exception):
    pass


class Continue(Exception):
    pass


class Module:
    def __init__(self, path):
        self.path, self.dir = path, os.path.dirname(os.path.abspath(path))
        self.env, self.isidefs, self.sources = {}, {}, {}


class Func:
    def __init__(self, name, params, body, module):
        self.name, self.params, self.body, self.module = name, params, body, module


class IsiDef:
    def __init__(self, name, params, body, module, line):
        self.name, self.params, self.body, self.module, self.line = name, params, body, module, line


class Frame:
    def __init__(self, module, local=None, code=False):
        self.module, self.local, self.code = module, local, code
        self.set_at = {}                                    # name -> the statement that last set it, to name its line


class IsiSpace:
    pass


class App:
    def __init__(self, name):
        self.name = name


class Silicon:
    def __init__(self, path, omni=None, dry=False, state_dir=None, clock=time.time, log=None):
        global current
        current = self
        self.path, self.omni, self.dry, self.clock = os.path.abspath(path), omni, dry, clock
        self.issues, self.app_fakes = [], {}
        self.trace, self.app_calls = collections.deque(maxlen=1000), collections.deque(maxlen=1000)     # the latest
        self.log_fn = log or (lambda line: None)
        self.isis, self.handlers, self.models, self.app_settings, self.timers = {}, [], {}, {}, []
        self.has_models_block, self.modules, self.line, self._warned = False, {}, 0, set()
        self.q, self.live, self.ctx_session, self._failing = queue.Queue(), {}, None, False
        # The journal: what arrived and is not finished yet, so that a restart knows it (see "journal" below).
        self.journal = not dry                              # `silicon test` turns it off
        self._jlock, self._jpath, self._jseq = threading.RLock(), "", 0      # the path once it is open
        self._jlines, self._jlimit, self._jfailing = 0, JOURNAL_LINES, False
        self._batch_jids, self._item_ids = {}, {}           # id() of a batch or a waiting message -> its number there
        self._once_items = set()                            # id() of waiting messages that came from a `once` ting
        self._from, self._in_once = None, False             # what is being handled: (number, part) in the journal
        self._sent = {}                                     # (number, part) -> what it had sent before the crash
        self._cut_turns, self._recovered = {}, False        # key -> the turn that ran when the last process ended
        self._dm_ids = {}                                   # DMs that came since the DM cursor was last saved
        self._stopping = False
        self.prev_pid, self.prev_lock_mtime_ns, self.lock_mtime_ns = None, None, None
        self.tell_cmd = "silicon tell"
        self._limit = "EXPRESSION"                          # which of LIMITS a `! command` gets
        self.resolver, self.routes, self.accounts = None, {}, []   # omni's own routing, once a real run has it
        self.signed_in, self.children = [], []              # apps signed in as this silicon; processes to stop with it
        self._omni_retry = 0                                # when a dead omni may be tried again (time.monotonic)
        self.program = self._stamp()
        self._refused = None                                # (a new program that does not start here, when to try it again)
        self._looked = None                                 # when the schedules were last looked at
        self.account = lambda: False                        # signs the silicon in again at Silicon Accounts, once connected
        self.app_home = ""                                  # where apps keep this silicon's sign-in, once connected
        self.stream_url = ""                                # where people watch this silicon, once it streams
        self.state, self.sessions, self.model_overrides, self.state_dir = {}, {}, {}, ""
        self.main = self.load_module(self.path, main=True)
        env = self.main.env
        self.id = str(env.get("id") or "")
        self.apps = [str(a) for a in self.as_list(env.get("apps"))]
        env_retry = os.environ.get("SILICON_RETRY_INTERRUPTED", "").strip().lower()
        if env_retry in ("1", "true", "yes", "on"):
            self.retry_interrupted = True
        elif env_retry in ("0", "false", "no", "off"):
            self.retry_interrupted = False
        else:
            self.retry_interrupted = bool(env.get("retry_interrupted", False))
        home = env.get("home")
        self.home = str(home) if home and not dry else self.main.dir
        safe = re.sub(r"[^\w.-]", "_", self.id or "anon")
        self.state_dir = state_dir or os.path.join(self.home, ".silicon", safe)
        self.state.update(self._read("state.json"))
        self.sessions = self._read("sessions.json")
        self.model_overrides = self._read("models.json")
        self._finish_load()

    # ---------- files ----------

    def _read(self, name):
        path = os.path.join(self.state_dir, name)
        if not os.path.exists(path):
            return {}
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
        except OSError as e:
            self._warn(f"{name} could not be read: {e}")
            return {}
        except ValueError as e:
            return self._damaged_file(path, name, str(e))
        if not isinstance(data, dict):
            return self._damaged_file(path, name, f"expected a JSON object, got {type(data).__name__}")
        return data

    def _backup_path(self, path):
        base = f"{path}.damaged-{int(self.clock())}"
        cand, n = base, 1
        while os.path.exists(cand):
            cand = f"{base}-{n}"
            n += 1
        return cand

    def _damaged_file(self, path, name, why):
        if not self.dry:
            backup = self._backup_path(path)
            try:
                os.replace(path, backup)
                _fsync_dir(self.state_dir)
                msg = f"{name} was damaged ({why}); kept as {os.path.basename(backup)} and started empty"
            except OSError as e:
                msg = f"{name} was damaged ({why}) and could not be moved aside: {e}"
        else:
            msg = f"{name} is damaged ({why})"
        self._warn(msg)
        return {}

    def _warn(self, msg):
        self.issue("warning", msg)
        self.log(msg, kind="warning")

    def _write(self, name, data):
        if self.dry:
            return
        os.makedirs(self.state_dir, exist_ok=True)
        tmp = os.path.join(self.state_dir, f"{name}.{threading.get_ident()}.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1, default=str)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp, os.path.join(self.state_dir, name))
        _fsync_dir(self.state_dir)

    def save(self):
        self._write("state.json", self.state)
        self._write("sessions.json", self.sessions)

    # ---------- journal ----------

    # One JSON object a line, synced before what it says is acted on:
    #   ting   {id, tings}                      arrived; `sent` lists what its handlers had sent before a crash
    #   part   {id, part}                       one ting of several is handled
    #   done   {id}                             all of them are
    #   queue  {id, key, msg, models, files}    waits behind a turn (`front`: before the others)
    #   start  {id, key, omni, msg, ..., at}    its turn starts (`once`: whoever gave it keeps it, never resend)
    #   requeue {id}, end {id}                  that turn did not start after all; it ended
    #   clear  {key, running}                   a stopped session's waiting messages (and its turn) are gone
    #   dm_seen {ids}                           DMs that came after the saved cursor
    # `by` and `part` on queue and start name the ting or turn whose handler sent it.

    def open_journal(self):
        """Take over what the last process left, and write here from now on. Only once run.lock is ours: until then
        another copy may still be working through the same messages."""
        with self._jlock:
            if self._jpath or not self.journal:
                return
            path = os.path.join(self.state_dir, "journal.jsonl")
            try:
                with open(path, encoding="utf-8", errors="replace") as f:
                    lines = f.readlines()
            except FileNotFoundError:
                lines = []
            left, bad = replay(lines)
            if bad:
                backup = self._backup_path(path)
                shutil.copy2(path, backup)
                self._warn(f"journal.jsonl had {bad} damaged line(s), left out; a copy is {os.path.basename(backup)}")
            for key in [k for k in {**left["pending"], **left["active"]} if k.split(":")[0] not in self.isis]:
                gone = left["pending"].pop(key, [])
                left["active"].pop(key, None)
                self._warn(f"{len(gone)} waiting message(s) for {key} dropped: there is no such isi any more")
            self._jseq, self._dm_ids = left["seq"], dict.fromkeys(left["dm_ids"])
            self._rewrite_journal(left)
            for key, entries in left["pending"].items():
                live = self.live.setdefault(key, {"busy": False, "pending": [], "input": "", "temp": False})
                for e in entries:
                    item = (e["msg"], e["models"], e["files"])
                    self._item_ids[id(item)] = e["id"]
                    live["pending"].append(item)
            self._cut_turns = left["active"]
            for act in self._cut_turns.values():
                self._sent[(act["id"], 0)] = act["sent"]
            for tid, ting in sorted(left["tings"].items()):
                batch = ting["tings"]
                self._batch_jids[id(batch)] = tid
                self._sent.update({(tid, int(i)): sent for i, sent in ting["sent"].items()})
                self.q.put(("tings", batch))

    def close_journal(self):
        with self._jlock:
            self._jpath, self.journal = "", False

    def _rewrite_journal(self, left):
        """Only what is still open. Replaces the file in one step, so a crash leaves the old or the new one."""
        os.makedirs(self.state_dir, exist_ok=True)
        path = os.path.join(self.state_dir, "journal.jsonl")
        lines = [json.dumps(rec, separators=(",", ":"), default=str) + "\n" for rec in still_open(left, self._dm_ids)]
        with open(path + ".tmp", "w", encoding="utf-8") as f:
            f.writelines(lines)
            f.flush()
            os.fsync(f.fileno())
        os.replace(path + ".tmp", path)
        _fsync_dir(self.state_dir)
        self._jpath = path
        self._jlines, self._jlimit = len(lines), max(JOURNAL_LINES, 4 * len(lines))

    def _shorten_journal(self):
        """Between two events, never in the middle of a batch: the parts of its tings are numbered anew."""
        with self._jlock:
            if not self._jpath or self._jlines < self._jlimit:
                return
            try:
                with open(self._jpath, encoding="utf-8", errors="replace") as f:
                    self._rewrite_journal(replay(f.readlines())[0])
            except OSError as e:
                self._jlimit = self._jlines + JOURNAL_LINES     # the long one still works
                self._warn(f"journal.jsonl could not be shortened: {e}")

    def _jappend(self, op, jid=None, **rec):
        """Write one line and wait until it is on disk. A full disk must not make the silicon deaf: it says so and
        goes on without."""
        self.open_journal()
        with self._jlock:
            if not self._jpath:
                return None
            if jid is None:
                self._jseq += 1
                jid = self._jseq
            try:
                with open(self._jpath, "a", encoding="utf-8") as f:
                    f.write(json.dumps({"op": op, "id": jid, **rec}, separators=(",", ":"), default=str) + "\n")
                    f.flush()
                    os.fsync(f.fileno())
                self._jlines += 1
                self._jfailing = False
            except OSError as e:
                if not self._jfailing:
                    self._jfailing = True
                    self._warn(f"messages can't be saved, so a crash would lose them: {e}")
            return jid

    def _origin(self):
        return {"by": self._from[0], "part": self._from[1]} if self._from else {}

    def dm_ids(self):
        self.open_journal()
        with self._jlock:
            return list(self._dm_ids)

    def dm_cursor_saved(self):
        with self._jlock:
            self._dm_ids.clear()

    def recover(self):
        """Before the first event: settle the turns that ran when the last process ended, then send what waits."""
        if self._recovered:
            return
        self._recovered = True
        self.open_journal()
        for key, act in list(self._cut_turns.items()):
            self._recover_active_turn(key, act)
            self._cut_turns.pop(key)
        self._kick_pending()

    def _recover_active_turn(self, key, act):
        live = self.live.setdefault(key, {"busy": False, "pending": [], "input": "", "temp": False})
        if key not in self.sessions and act.get("omni"):
            now = act.get("at") or self.clock()
            self.sessions[key] = {"omni": act["omni"], "created": now, "messages": 1, "nudged": False, "last": now}
            self._write("sessions.json", self.sessions)
        sid = act.get("omni") or self.sessions.get(key, {}).get("omni")
        info = self._inspect_omni(sid)
        if info is not None and info.get("busy"):
            live.update(busy=True, input=act["msg"], temp=bool(act["models"]), turn_id=act["id"])
            self.log(f"{key}: omni still works on the turn from before the restart; waiting for it", kind="start")
            threading.Thread(target=self._watch_inflight, args=(key, sid, act), daemon=True).start()
            return
        self._apply_turn_outcome(key, act, info)

    def _inspect_omni(self, sid):
        if not sid or not hasattr(self.omni, "call"):
            return None
        try:
            return self.omni.call("_omni/sessions/inspect", {"sessionId": sid})
        except (OmniError, OSError):
            return None

    def _watch_inflight(self, key, sid, act):
        wait = 0.2
        while not self._stopping:
            time.sleep(wait)
            wait = min(wait * 1.3, 3)                       # the answer holds the whole conversation: don't ask too often
            live = self.live.get(key)
            if not live or live.get("turn_id") != act["id"]:
                return
            if not getattr(self.omni, "alive", True):       # check_omni connects again
                continue
            info = self._inspect_omni(sid)
            if info is None:
                if not getattr(self.omni, "alive", True):
                    continue
                self.q.put(("recovered_turn", key, act, None))
                return
            if not info.get("busy"):
                self.q.put(("recovered_turn", key, act, info))
                return

    def _finish_recovered_turn(self, key, act, info):
        live = self.live.get(key)
        if not live or live.get("turn_id") != act["id"]:
            return
        self._apply_turn_outcome(key, act, info, was_watching=True)
        self._kick_pending()

    def _apply_turn_outcome(self, key, act, info, was_watching=False):
        live = self.live.setdefault(key, {"busy": False, "pending": [], "input": "", "temp": False})
        outcome, reply, stop, error = _turn_outcome(info.get("events") if isinstance(info, dict) else None, act)
        if outcome == "done":
            live.update(busy=True, input=act["msg"], temp=bool(act["models"]), turn_id=act["id"])
            self.turn_ended(key, reply, stop, error)
            return
        if was_watching:
            live["busy"] = False
            live.pop("turn_id", None)
        said = first_line(act["msg"])
        if outcome == "not_started" and not act["once"]:
            item = (act["msg"], act["models"], act["files"])
            self._item_ids[id(item)] = act["id"]
            self._jappend("requeue", act["id"])
            live["pending"].insert(0, item)
            self.log(f"{key}: omni never got this before the restart, sending it now: {said}", kind="start")
        elif self.retry_interrupted and not act["once"]:
            msg = act["msg"] if act["msg"].startswith(INTERRUPTED) else f"{INTERRUPTED}\n\n{act['msg']}"
            self._queue_item(key, live, (msg, act["models"], act["files"]), front=True)
            self._jappend("end", act["id"])
            self.log(f"{key}: a turn was cut off by the restart, sending it again: {said}", kind="warning")
        else:
            self._jappend("end", act["id"])
            self.log(f"{key}: a turn was cut off by the restart and is dropped (retry_interrupted = True sends "
                     f"it again): {said}", kind="warning")

    def _kick_pending(self):
        for key, live in list(self.live.items()):
            if not live["busy"] and live["pending"]:
                isi, sess = key.split(":", 1)
                nxt = live["pending"].pop(0)
                try:
                    self._start(key, nxt)
                except (OmniError, SiliconError, OSError) as e:
                    live["pending"].insert(0, nxt)
                    self.fail(f"isi {isi}", str(e), isi, sess)

    def log(self, *parts, kind="log"):
        line = " ".join(text(p) for p in parts)
        self.trace.append((kind, line))
        self.log_fn(f"[{kind}] {line}")

    def issue(self, level, msg, line=0, file=None):
        self.issues.append((level, file or self.path, line or self.line, msg))

    def shell(self, cmd, cwd=None):
        if self.dry:
            return ""
        code, out, err = run_tool(cmd, self._limit, shell=True, cwd=cwd or self.home)
        if code:
            raise SiliconError(f"'! {cmd}' failed: {err.strip() or 'exit ' + str(code)}")
        return out.strip()

    # ---------- loading ----------

    def load_module(self, path, main=False):
        if path in self.modules:
            return self.modules[path]
        mod = self.modules[path] = Module(path)
        mod.main = main
        with open(path) as f:
            tree = parse(f.read(), path)
        for t in old_times(tree):
            self.issue("warning", f"{t.written} still works, but {t.now} is how to write it now", t.line, path)
        try:
            self.run_body(tree, Frame(mod))
        except SiliconError as e:
            e.file, e.line = e.file or path, e.line or self.line
            raise
        return mod

    def find_source(self, src, mod):
        """Where `from <src> import` points: a .py, a .silicon, or a package folder."""
        if re.match(r"[ifgs]:", src):
            kind, name = src.split("@")[0].split(":", 1)
            base = os.path.join(os.environ.get("SILICON_REGISTRY") or os.path.join(os.path.dirname(self.path), ".registry"), kind, name)
            hint = f"'{src}' isn't downloaded. v0 doesn't fetch from the registry; put it in {base}"
        else:
            base, hint = os.path.join(mod.dir, src), f"can't find '{src}' next to {os.path.basename(mod.path)}"
        tries = [base] if base.endswith((".py", ".silicon")) else [base + ".silicon"] + [
            os.path.join(base, n) for n in ("isi.silicon", "function.silicon", "function.py",
                                            os.path.basename(base) + ".silicon")]
        for p in tries:
            if os.path.isfile(p):
                return p
        raise SiliconError(hint)

    def do_import(self, src, names, frame):
        path = self.find_source(src, frame.module)
        if path.endswith(".py"):
            shared = self.load_python(path)
            isidefs = {}
        else:
            other = self.load_module(path)
            shared = {k: v for k, v in other.env.items() if k not in SETTINGS}
            isidefs = other.isidefs
        if names == ["*"]:
            names = [n for n in list(shared) + list(isidefs) if not n.startswith("_")]
        for name in names:
            if name.startswith("_"):
                raise SiliconError(f"'{name}' is private to {src}")
            if name not in shared and name not in isidefs:
                raise SiliconError(f"{src} has no '{name}'")
            before = frame.module.sources.get(name)
            if before and before != src:
                raise SiliconError(f"'{name}' is imported from both {before} and {src}. Import it from one.")
            frame.module.sources[name] = src
            if name in shared:
                frame.module.env[name] = shared[name]
            if name in isidefs:
                frame.module.isidefs[name] = isidefs[name]

    def load_python(self, path):
        with open(path) as f:
            source = f.read()
        if self.dry:      # checking never runs someone's Python
            names = [n.name for n in ast.parse(source).body if isinstance(n, ast.FunctionDef)]
            return {n: (lambda *a, **k: EMPTY) for n in names}
        spec = importlib.util.spec_from_file_location("silicon_user_" + re.sub(r"\W", "_", path), path)
        module = importlib.util.module_from_spec(spec)
        sys.path.insert(0, os.path.dirname(path))
        try:
            spec.loader.exec_module(module)
        except ImportError as e:
            req = os.path.join(os.path.dirname(path), "requirements.txt")
            more = f" Install its libraries first: pip install -r {req}" if os.path.exists(req) else ""
            raise SiliconError(f"{os.path.basename(path)} needs a library that isn't installed ({e}).{more}")
        finally:
            sys.path.pop(0)
        return {k: v for k, v in vars(module).items() if callable(v) and getattr(v, "__module__", "") == module.__name__}

    def _finish_load(self):
        for isi in self.isis.values():
            self.line = isi["line"]
            for other in isi["talks_to"]:
                if other not in self.isis:
                    self.issue("error", f"isi {isi['name']}: talks_to names '{other}', which is not an isi here"
                               + self._suggest(other, self.isis))
            if not isi["model"]:
                isi["model"] = ["default"] if "default" in self.models else []
                if not isi["model"]:
                    self.issue("error", f"isi {isi['name']} has no model. Give it one, or define 'default' in models:")
            for m in isi["model"]:
                self.check_model(m, f"isi {isi['name']}")
        for name, sels in self.models.items():
            for s in sels:
                if s not in self.models:
                    self.check_model(s, f"models: {name}", defined=True)
        for h in self.handlers:
            self.line = h["line"]
            kind, what = h["event"]
            if kind == "isi" and what[0] not in self.isis:
                self.issue("error", f"on isi.{what[0]}.{what[1]}: there is no isi '{what[0]}'" + self._suggest(what[0], self.isis))
            if kind == "ting" and what != "unknown" and not self._app_of(what):
                self.issue("warning", f"on ting.{what}: no app in apps sends that. Apps: {', '.join(self.all_apps()) or 'none'}")
            if kind == "every":
                self.check_unit("on every", what, h["line"], h["module"].path)
                self.timers.append({"kind": "every", "minutes": minutes(what), "handler": h, "next": None})
            if kind == "schedule":
                self.timers.append({"kind": "cron", "cron": str(what), "handler": h, "last": None})
                if len(str(what).split()) != 5:
                    self.issue("error", f"schedule(\"{what}\") needs five fields: minute hour day month weekday")
        if any(h["event"][0] == "tings" for h in self.handlers) and any(h["event"][0] == "ting" for h in self.handlers):
            self.issue("error", "use either 'on tings:' or per-ting handlers, not both")
        for isi in self.isis.values():
            if isi["heartbeat"]:
                self.timers.append({"kind": "heartbeat", "minutes": minutes(isi["heartbeat"][0]), "isi": isi["name"],
                                    "message": text(isi["heartbeat"][1]), "next": None})
        self.line = 0
        if not self.id:
            self.issue("error", "the file needs an id, like id = \"si:helper\" (or id = anon)")
        viewers = [str(v) for v in self.as_list(self.main.env.get("stream"))]
        for v in viewers:
            if not re.fullmatch(r"everyone|(c|si):[\w.-]+", v):
                self.issue("error", f"stream: '{v}' is not an account like \"c:ana\" or \"si:bot\", or everyone")
        for setting in endpoints.SETTINGS:
            if setting in self.main.env:
                try:
                    endpoints.address(self.main.env[setting])
                except SiliconError as e:
                    self.issue("error", f"{setting}: {e.msg}")
        if viewers and self.id == "anon":
            self.issue("error", "stream needs the silicon's own id: an anon silicon can't own a Stream room")
        if self.app_settings.get("silicon-stream", {"activity": "off"}) != {"activity": "off"}:
            self.issue("error", "app silicon-stream: the only thing to write here is 'activity = off'")
        if "retry_interrupted" in self.main.env and not isinstance(self.main.env["retry_interrupted"], bool):
            self.issue("error", "retry_interrupted must be True or False")

    def check_unit(self, what, v, line, file):
        """A plain number where a length of time goes counts as minutes, as it always has. It works, and says so."""
        if isinstance(v, (int, float)) and not isinstance(v, (bool, Duration, Count)):
            n = text(v)
            self.issue("warning", f"{what} {n} has no unit, so it means {n} minute{'' if v == 1 else 's'}. "
                       f"Write {n}m to make that clear", line, file)

    def _suggest(self, word, options):
        import difflib
        near = difflib.get_close_matches(word, list(options), 1)
        return f". Did you mean '{near[0]}'?" if near else ""

    def all_apps(self):
        apps = list(self.apps)
        for isi in self.isis.values():
            apps += [a for a in isi["apps"] if a not in apps]
        return apps

    def _app_of(self, path):
        return next((a for a in self.all_apps() if path == a or path.startswith(a + ".")), None)

    def check_model(self, sel, where, defined=False):
        if sel in self.models or sel in CATEGORIES or "/" in sel:
            if self.has_models_block and not defined and sel not in self.models:
                self.issue("error", f"{where}: '{sel}' isn't in models:. That block is this silicon's full list of "
                           "models, so add it there and use its name.")
            return
        if sel in self._warned:
            return
        self._warned.add(sel)
        self.issue("warning", f"{where}: '{sel}' is not an omni category ({', '.join(CATEGORIES)}) or a model "
                   "address like claude/opus/latest/high. It only works if this machine's omni has a category "
                   "with that name." + self._suggest(sel, list(CATEGORIES) + list(self.models)))

    def resolve_models(self, value, seen=()):
        """A model setting -> the list of selectors omni gets. Names from models: are filled in."""
        out = []
        for m in self.as_list(value):
            m = str(m)
            known = self.model_overrides.get(m) or self.models.get(m)
            if known and m not in seen:
                out += self.resolve_models(known, seen + (m,))
            else:
                out.append(m)
        return out

    def runs_on(self, sel):
        """Where omni would run a model right now, like 'work-claude/opus', or '' when no account here can.
        Omni does the routing; this only asks it. Without a real omni every model is taken as usable."""
        if self.resolver is None:
            return sel
        if sel not in self.routes:
            self.routes[sel] = self.resolver(sel)
        return self.routes[sel]

    def usable_models(self):
        """Names from models: that some account on this device can run. In code this is the built-in `models`."""
        return [n for n in self.models if n != "default" and any(self.runs_on(m) for m in self.resolve_models([n]))]

    @staticmethod
    def as_list(v):
        if v is None or v is EMPTY:
            return []
        if isinstance(v, (list, tuple)):
            out = []
            for x in v:
                out += Silicon.as_list(x) if isinstance(x, (list, tuple)) else [x]
            return out
        return [v]

    def make_isi(self, d, name, args, line):
        local = {}
        for pname, default in d.params or []:
            if pname in ISI_SETTINGS:
                raise SiliconError(f"isi {d.name}: a parameter can't be called '{pname}', that's an isi setting")
            if pname in args:
                local[pname] = args[pname]
            elif default is not None:
                local[pname] = self.eval(default, Frame(d.module))
            else:
                raise SiliconError(f"isi {name} needs '{pname}': isi {d.name}({pname} = ...)")
        extra = [a for a in args if a not in dict(d.params or [])]
        if extra:
            raise SiliconError(f"isi {d.name} has no parameter '{extra[0]}'"
                               + self._suggest(extra[0], [p for p, _ in d.params or []]))
        given, body = set(local), Frame(d.module, local)
        self.run_body(d.body, body)
        used = reads(d.body)
        for k in local:
            if k not in ISI_SETTINGS and k not in given and k not in used:
                self.issue("warning", f"isi {name}: '{k}' is not an isi setting" + self._suggest(k, ISI_SETTINGS), line)
        if name in self.isis:
            raise SiliconError(f"there are two isis called '{name}'")
        hb, ns = local.get("heartbeat"), local.get("new_session")
        for k in ("heartbeat", "new_session", "refresh"):
            v, s = local.get(k), body.set_at.get(k)
            if k != "refresh":                              # a time and a message; without the message it is not used
                v = v[0] if isinstance(v, tuple) else None
            v = v[0] if isinstance(v, tuple) else v         # 2h and 25messages
            e = s[2] if s else ("", )
            while e[0] in ("tuple", "bool"):
                e = e[1][0] if e[0] == "tuple" else e[2]
            at = (line, self.path) if not s or e[0] == "name" and e[1] in args else (       # a value given where it is used
                d.line if e[0] == "name" and e[1] in given else s[-1], d.module.path)
            self.check_unit(f"isi {name}: {k}", v, *at)
        self.isis[name] = {
            "name": name, "line": line, "dir": d.module.dir,
            "model": [str(m) for m in self.as_list(local.get("model"))],
            "dna": self.as_list(local.get("dna")),
            "talks_to": [x.name if isinstance(x, Dest) else str(x) for x in self.as_list(local.get("talks_to"))],
            "apps": [str(a) for a in self.as_list(local.get("apps"))],
            "heartbeat": hb if isinstance(hb, tuple) else None,
            "new_session": ns if isinstance(ns, tuple) else None,
            "options": {k: local[k] for k in ("max_calls", "temperature", "tool_use", "parallel_tools", "refresh")
                        if k in local},
        }

    # ---------- statements ----------

    def run_body(self, body, frame):
        for stmt in body:
            self.line = stmt[-1]
            self.run_stmt(stmt, frame)

    def run_stmt(self, s, f):
        kind = s[0]
        if kind == "assign":
            self.assign(s[1], self.eval(s[2], f), f)
            if s[1][0] == "name":
                f.set_at[s[1][1]] = s
        elif kind == "aug":
            old, new = self.eval(s[1], f), self.eval(s[3], f)
            self.assign(s[1], self.binop(s[2], old, new), f)
        elif kind == "expr":
            self.eval(s[1], f)
        elif kind == "if":
            for cond, body in s[1]:
                if self.eval(cond, f):
                    return self.run_body(body, f)
            if s[2]:
                self.run_body(s[2], f)
        elif kind == "for":
            for item in self.eval(s[2], f):
                self.assign(("tuple", [("name", t) for t in s[1]]) if len(s[1]) > 1 else ("name", s[1][0]), deep(item), f)
                try:
                    self.run_body(s[3], f)
                except Break:
                    break
                except Continue:
                    continue
        elif kind == "return":
            raise Return(EMPTY if s[1] is None else self.eval(s[1], f))
        elif kind == "break":
            raise Break()
        elif kind == "continue":
            raise Continue()
        elif kind == "del":
            t = s[1]
            if t[0] == "index":
                box = self.eval(t[1], f)
                if isinstance(box, dict):
                    box.pop(self.eval(t[2], f), None)
            elif t[0] == "name" and f.local is not None:
                f.local.pop(t[1], None)
        elif kind == "shell":
            self.shell(s[1])
        elif kind == "def":
            f.module.env[s[1]] = Func(s[1], s[2], s[3], f.module)
        elif kind == "on":
            if f.module.main:
                event = s[1] if s[1][0] not in ("every", "schedule") else (s[1][0], self.eval(s[1][1], f))
                self.handlers.append({"event": event, "body": s[2], "line": s[-1], "module": f.module})
        elif kind == "import":
            self.do_import(s[1], s[2], f)
        elif kind == "models":
            self.has_models_block = self.has_models_block or f.module.main
            for a in s[1]:
                if a[0] != "assign" or a[1][0] != "name":
                    raise SiliconError("a models: line is 'name = model' or 'name = [model, model]'")
                self.line = a[-1]
                self.models.setdefault(a[1][1], [str(m) for m in self.as_list(self.eval(a[2], f))])
        elif kind == "app":
            local = {}
            self.run_body(s[2], Frame(f.module, local))
            self.app_settings[s[1]] = local
        elif kind == "isidef":
            name = re.split(r"[.:]", s[1])[-1]
            d = f.module.isidefs[name] = IsiDef(name, s[2], s[3], f.module, s[-1])
            if s[2] is None and f.module.main:
                self.make_isi(d, name, {}, s[-1])
        elif kind == "isiuse":
            alias, src, args, line = s[1:]
            name = re.split(r"[.:]", src.split("@")[0])[-1]
            d = f.module.isidefs.get(name) if src == name else None
            if not d:
                why = ("comes from an app or the registry, which v0 doesn't load" if src != name
                       else "isn't defined or imported here")
                return self.issue("error" if src == name else "warning", f"isi {src} {why}; it is left out", line)
            if f.module.main:
                self.make_isi(d, alias or name, {k: self.eval(v, f) for k, v in args.items()}, line)
        elif kind == "pass":
            pass

    def assign(self, target, value, f):
        if target[0] == "name":
            (f.module.env if f.local is None else f.local)[target[1]] = value
        elif target[0] == "tuple":
            values = list(value) if isinstance(value, (list, tuple)) else []
            if len(values) != len(target[1]):
                raise SiliconError(f"expected {len(target[1])} values to unpack, got {len(values)}")
            for t, v in zip(target[1], values):
                self.assign(t, v, f)
        elif target[0] == "index":
            box, key = self.eval(target[1], f), self.eval(target[2], f)
            if isinstance(box, dict):
                box[plain_key(key)] = value
            elif isinstance(box, list) and isinstance(key, int) and -len(box) <= key < len(box):
                box[key] = value
            else:
                raise SiliconError("can't set an item on something that is empty or not a list or dict")
        else:
            raise SiliconError("can't assign to this")

    # ---------- expressions ----------

    def eval(self, e, f):
        kind = e[0]
        if kind in ("num", "str", "const"):
            return e[1]
        if kind == "name":
            return self.lookup(e[1], f)
        if kind == "bare":
            head = e[1].split("/")[0]
            if f.code and (f.local and head in f.local or head in f.module.env):
                raise SiliconError(f"'{e[1]}' reads as a path. Put spaces around / to divide.")
            return Bare(e[1])
        if kind == "fstr":
            return "".join(p if isinstance(p, str) else text(self.eval(p, f)) for p in e[1])
        if kind == "dur":
            return Duration(e[1])
        if kind == "count":
            return Count(e[1])
        if kind == "shell":
            return self.shell(e[1]) if f.code else Shell(e[1], lambda cmd, cwd=f.module.dir: self.shell(cmd, cwd))
        if kind == "list":
            return [self.eval(x, f) for x in e[1]]
        if kind == "tuple":
            return tuple(self.eval(x, f) for x in e[1])
        if kind == "dict":
            return {plain_key(self.eval(k, f)): self.eval(v, f) for k, v in e[1]}
        if kind == "attr":
            return self.field(self.eval(e[1], f), e[2])
        if kind == "index":
            return self.index(self.eval(e[1], f), self.eval(e[2], f))
        if kind == "call":
            fn = self.eval(e[1], f)
            args = [self.eval(a, f) for a in e[2]]
            kwargs = {k: (Bare(v[1]) if k == "model" and v[0] == "name" and not self.bound(v[1], f) else self.eval(v, f))
                      for k, v in e[3].items()}
            return self.call(fn, args, kwargs)
        if kind == "not":
            return not self.eval(e[1], f)
        if kind == "bool":
            left = self.eval(e[2], f)
            if e[1] == "and":
                if not left:
                    return left
                right = self.eval(e[3], f)
                return (left, right) if isinstance(right, Count) else right     # 2h and 25messages
            return left or self.eval(e[3], f)
        if kind == "cmp":
            a, b = self.eval(e[2], f), self.eval(e[3], f)
            try:
                return {"==": lambda: a == b, "!=": lambda: not a == b, "<": lambda: a < b, "<=": lambda: a <= b,
                        ">": lambda: a > b, ">=": lambda: a >= b, "in": lambda: a in b}[e[1]]()
            except TypeError:
                raise SiliconError(f"can't compare {show(a)} {e[1]} {show(b)}")
        if kind == "bin":
            return self.binop(e[1], self.eval(e[2], f), self.eval(e[3], f))
        raise SiliconError(f"can't evaluate {kind}")

    def bound(self, name, f):
        return (f.local is not None and name in f.local) or name in f.module.env or name in self.builtins()

    def lookup(self, name, f):
        if f.local is not None and name in f.local:
            return f.local[name]
        if name in f.module.env:
            return f.module.env[name]
        b = self.builtins()
        if name in b:
            return b[name]
        if f.code:
            if name in self.all_apps():
                return App(name)
            raise SiliconError(f"unknown name '{name}'")
        return Bare(name)

    def builtins(self):
        return {"send": self.send, "stop": self.stop, "restart": self.restart, "fork": self.fork, "log": self.log,
                "join": lambda items: "\n".join(text(x) for x in items), "group": self.group, "len": len,
                "range": lambda *a: list(range(*[int(x) for x in a])), "enumerate": lambda x: list(enumerate(x)),
                "skip": SKIP, "models": self.usable_models(), "state": self.state, "isi": ISI, "id": getattr(self, "id", "")}

    def field(self, obj, name):
        if isinstance(obj, Dest):
            return {"isi": lambda: Dest(obj.name), "session": lambda: SessionRef(obj),
                    "history": lambda: self.history(obj)}.get(name, lambda: EMPTY)()
        if isinstance(obj, Address):
            return getattr(obj, name) if name in ("isi", "session", "trust") else EMPTY
        if obj is ISI:
            return Dest(name) if name in self.isis else EMPTY
        if isinstance(obj, App):
            return lambda *a, **k: self.app_call(obj.name, name, a, k)
        if isinstance(obj, Bare):
            return Bare(f"{obj}.{name}")
        if isinstance(obj, dict):
            return obj.get(name, EMPTY)
        return EMPTY

    def index(self, obj, key):
        if isinstance(obj, dict):
            return obj.get(plain_key(key), EMPTY)
        if isinstance(obj, (list, tuple, str)) and isinstance(key, int) and -len(obj) <= key < len(obj):
            return obj[key]
        return EMPTY

    def binop(self, op, a, b):
        if a is EMPTY and b is EMPTY:
            return EMPTY
        zero = lambda like: [] if isinstance(like, list) else "" if isinstance(like, str) else 0
        a, b = (zero(b) if a is EMPTY else a), (zero(a) if b is EMPTY else b)
        try:
            if op == "+":
                return a + b
            if op == "-":
                return a - b
            if op == "*":
                return a * b
            return a / b
        except (TypeError, ZeroDivisionError) as err:
            raise SiliconError(f"can't do {show(a)} {op} {show(b)}" + (": dividing by zero" if "zero" in str(err) else
                                                                    ". Use an f-string to put values into text."))

    def call(self, fn, args, kwargs):
        if isinstance(fn, SessionRef):
            return fn(*args)
        if isinstance(fn, Func):
            local, names = {}, [p for p, _ in fn.params]
            if len(args) > len(names):
                raise SiliconError(f"{fn.name}() takes {len(names)} values, got {len(args)}")
            local.update(zip(names, args))
            for k, v in kwargs.items():
                if k not in names:
                    raise SiliconError(f"{fn.name}() has no parameter '{k}'")
                local[k] = v
            for pname, default in fn.params:
                if pname not in local:
                    if default is None:
                        raise SiliconError(f"{fn.name}() needs '{pname}'")
                    local[pname] = self.eval(default, Frame(fn.module, None, True))
            line = self.line
            try:
                self.run_body(fn.body, Frame(fn.module, local, True))
            except Return as r:
                return r.value
            finally:
                self.line = line
            return EMPTY
        if callable(fn):
            return deep(fn(*args, **kwargs))
        raise SiliconError(f"{show(fn)} is not a function")

    def group(self, tings, by, on_error=None):
        out = {}
        for t in tings:
            try:
                r = self.call(by, [t], {})
            except Exception as e:
                if on_error is None:
                    raise
                self.log(f"group: {e}", kind="error")
                r = on_error
            if r is SKIP:
                continue
            dest, body = r if isinstance(r, tuple) else (r, str(t))
            out.setdefault(str(dest), (dest, []))[1].append(text(body))
        return list(out.values())

    def app_call(self, app, action, args, kwargs):
        self.app_calls.append((app, action, list(args), dict(kwargs)))
        self.log(f"{app}.{action}({', '.join([show(a) for a in args] + [f'{k}={show(v)}' for k, v in kwargs.items()])})",
                 kind="app")
        if app in self.app_fakes:
            return deep(self.app_fakes[app](action, *args, **kwargs))
        exe = shutil.which(app)
        if self.dry or not exe:
            return result("" if self.dry else f"app '{app}' is not installed on this device")
        # Draft: until apps publish a manifest, an action is `<app> <action> <values...> --name value`
        cmd = [exe, action] + [text(a) for a in args] + [x for k, v in kwargs.items() for x in (f"--{k}", text(v))]
        env = {**os.environ, "SILICON_HOME": self.app_home} if self.app_home else None
        code, said, err = run_tool(cmd, "EXPRESSION", cwd=self.home, env=env)
        out = Obj(ok=code == 0, error=err.strip() if code else "", text=said.strip())
        try:
            data = json.loads(said)
            out.update(deep(data) if isinstance(data, dict) else {"data": deep(data)})
        except ValueError:
            pass
        return out

    # ---------- sessions ----------

    def dna(self, isi):
        """The isi's prompt: its dna in order, then what the runtime adds."""
        parts = []
        for item in isi["dna"]:
            if isinstance(item, Shell):
                parts.append(str(item))
            elif isinstance(item, Bare):
                path = self.dna_path(isi, item)
                if path and os.path.isdir(path) and os.path.exists(os.path.join(path, "SKILL.md")):
                    with open(os.path.join(path, "SKILL.md")) as fh:
                        head = dict(re.findall(r"^(name|description):\s*(.+)$", fh.read(), re.M))
                    parts.append(f"Skill {head.get('name', item)}: {head.get('description', '')}\nRead {path}/SKILL.md "
                                 "when you need it.")
                elif path and os.path.isfile(path):
                    with open(path) as fh:
                        parts.append(fh.read().strip())
                else:
                    self.log(f"isi {isi['name']}: dna '{item}' not found, left out", kind="warning")
            else:
                parts.append(text(item))
        apps = self.apps + [a for a in isi["apps"] if a not in self.apps]
        foot = [f"You are the isi \"{isi['name']}\" of the silicon {self.id}."]
        if apps:
            foot.append(f"Apps you can use from the shell: {', '.join(apps)}.")
            if self.app_home:
                foot.append(f"They are signed in as {self.id} only when SILICON_HOME is set, so run them as: "
                            f"SILICON_HOME='{self.app_home}' <app> ...")
        names = [n for n in self.models if n != "default"]
        if names and self.resolver is not None:              # said here, once omni's accounts are known
            usable = self.usable_models()
            foot.append(f"Models this device can run: {', '.join(usable) or 'none'}.")
            missing = [n for n in names if n not in usable]
            if missing:
                foot.append(f"Not available here: {', '.join(missing)}. No account for them is signed in to omni on "
                            "this device; whoever runs this silicon can add one.")
        if isi["talks_to"]:
            foot.append(f"You can message these isis: {', '.join(isi['talks_to'])}. "
                        f"Run: {self.tell_cmd} {isi['name']} <isi> \"<message>\"")
        return "\n\n".join(parts + ["\n".join(foot)])

    def dna_path(self, isi, item):
        """A dna file: in the isi's own package, the silicon's home, or a downloaded gene (g:name)."""
        places = [os.path.join(isi["dir"], item), os.path.join(self.home, item)]
        if item.startswith("g:"):
            reg = os.environ.get("SILICON_REGISTRY") or os.path.join(self.main.dir, ".registry")
            places = [os.path.join(reg, "g", item[2:].split("@")[0] + ".md")]
        return next((p for p in places if os.path.exists(p)), None)

    def _dest(self, to):
        if isinstance(to, Address):
            to = to.session or to.isi
        if isinstance(to, Dest):
            return to
        if isinstance(to, str) and to:
            name, _, sess = to.partition(":")
            return Dest(name, sess)
        return None

    def _key(self, to, session=None):
        dest = self._dest(to)
        if not dest:
            return None, None, "there is nobody to send to (the destination is empty)"
        if dest.name not in self.isis:
            return None, None, f"there is no isi '{dest.name}'"
        sess = text(session) if session not in (None, EMPTY, "") else dest.sess or self.ctx_session or "main"
        return dest.name, sess, ""

    def send(self, to, message="", session=None, model=None, files=None, on_busy="queue"):
        isi, sess, error = self._key(to, session)
        if error:
            self.log(f"send failed: {error}", kind="error")
            return result(error)
        if on_busy not in ("queue", "interrupt", "note"):
            return result(f"on_busy is \"queue\", \"interrupt\" or \"note\", not {show(on_busy)}")
        models = self.resolve_models(model) if model else None
        if model and not any(self.runs_on(m) for m in models):
            return self._no_model(text(model))
        return self.deliver(isi, sess, text(message), models, [str(x) for x in self.as_list(files)], on_busy)

    def _no_model(self, name):
        self.log(f"send failed: no account in omni has the model '{name}'", kind="error")
        return result(f"no account in omni has the model '{name}'")

    def _new_session(self, isi, key):
        spec = self.isis[isi]
        sid = self.omni.new_session(key, self.dna(spec), self.resolve_models(spec["model"]), self.home,
                                    {k: v for k, v in spec["options"].items() if k != "refresh"})
        rec = self.sessions[key] = {"omni": sid, "created": self.clock(), "messages": 0, "nudged": False,
                                    "last": self.clock()}
        self._write("sessions.json", self.sessions)
        return rec

    def _queue_item(self, key, live, item, front=False):
        if self._in_once:
            self._once_items.add(id(item))
        else:
            self._item_ids[id(item)] = self._jappend("queue", key=key, msg=item[0], models=item[1], files=item[2],
                                                     front=front, **self._origin())
        live["pending"].insert(0 if front else len(live["pending"]), item)

    def deliver(self, isi, sess, message, models=None, files=None, on_busy="queue"):
        key = f"{isi}:{sess}"
        live = self.live.setdefault(key, {"busy": False, "pending": [], "input": "", "temp": False})
        if [key, message] in self._sent.get(self._from, []):
            self._sent[self._from].remove([key, message])
            return result()                                 # its handler runs again after a crash; this went out before
        try:
            rec = self.sessions.get(key) or self._new_session(isi, key)
            item = (message, models, files or [])
            if live["busy"] or (live["pending"] and on_busy != "note"):
                if on_busy == "note":
                    self.omni.inject(rec["omni"], message)
                    self.log(f"{key} <- (note) {first_line(message)}", kind="send")
                    return result()
                front = on_busy == "interrupt"
                self._queue_item(key, live, item, front=front)
                if live["busy"]:
                    if front:
                        self.omni.cancel(rec["omni"])
                    self.log(f"{key} <- ({'interrupting' if front else 'queued'}) {first_line(message)}", kind="send")
                    return result()
                nxt = live["pending"].pop(0)
                try:
                    self._start(key, nxt)
                except (OmniError, SiliconError, OSError) as e:     # this one is in line, so its send did not fail
                    live["pending"].insert(0, nxt)
                    self.log(f"{key} can't go on yet: {e}", kind="error")
                return result()
            self._start(key, item)
        except (OmniError, SiliconError, OSError) as e:
            self.log(f"send to {key} failed: {e}", kind="error")
            return result(str(e))
        return result()

    def _start(self, key, item):
        message, models, files = item
        isi = key.split(":")[0]
        rec = self.sessions.get(key) or self._new_session(isi, key)
        live = self.live.setdefault(key, {"busy": False, "pending": [], "input": "", "temp": False})
        if models:
            self.omni.set_models(rec["omni"], models)
        elif live["temp"]:
            self.omni.set_models(rec["omni"], self.resolve_models(self.isis[isi]["model"]))
        waited, mid = id(item) in self._item_ids, self._item_ids.get(id(item))
        once = id(item) in self._once_items or (self._in_once and not waited)
        prev = (live["busy"], live["input"], live["temp"], live.get("turn_id"), rec["messages"], rec["last"])
        mid = self._jappend("start", mid, key=key, omni=rec["omni"], msg=message, models=models, files=files,
                            at=time.time(), once=once, **({} if waited else self._origin()))
        live.update(busy=True, input=message, temp=bool(models), turn_id=mid)
        rec["messages"] += 1
        rec["last"] = self.clock()
        self.log(f"{key} <- {first_line(message)}" + (f"  [model {', '.join(models)}]" if models else ""), kind="send")
        try:
            self.omni.prompt(rec["omni"], message, files,
                             lambda reply, stop, error: self.q.put(("turn", key, reply, stop, error)))
        except Exception:
            live.update(busy=prev[0], input=prev[1], temp=prev[2], turn_id=prev[3])
            rec["messages"], rec["last"] = prev[4], prev[5]
            self._jappend("requeue" if waited else "end", mid)
            raise
        self._forget(item)

    def _forget(self, item):
        self._item_ids.pop(id(item), None)
        self._once_items.discard(id(item))

    def _hist(self, key):
        return os.path.join(self.state_dir, "history", re.sub(r"[^\w.:-]", "_", key) + ".txt")

    def history(self, to):
        isi, sess, error = self._key(to)
        try:
            with open(self._hist(f"{isi}:{sess}")) as f:
                return f.read()
        except OSError:
            return ""

    def stop(self, to):
        isi, sess, error = self._key(to)
        key = f"{isi}:{sess}"
        if error or key not in self.sessions:
            return result(error or f"{key} has no session yet")
        pending = self.live.get(key, {}).get("pending", [])
        if pending:
            for item in pending:
                self._forget(item)
            pending.clear()
            self._jappend("clear", key=key)
        if self.live.get(key, {}).get("busy"):
            self.omni.cancel(self.sessions[key]["omni"])
        return result()

    def restart(self, to):
        isi, sess, error = self._key(to)
        key = f"{isi}:{sess}"
        if error:
            return result(error)
        self.stop(to)
        if os.path.exists(self._hist(key)):
            os.replace(self._hist(key), self._hist(key) + f".archived-{int(self.clock())}")
        self.sessions.pop(key, None)
        self.live.pop(key, None)
        self._jappend("clear", key=key, running=True)
        self._write("sessions.json", self.sessions)
        self.log(f"{key} restarted", kind="session")
        return result()

    def fork(self, to, into=None):
        isi, sess, error = self._key(to)
        key, new = f"{isi}:{sess}", f"{isi}:{text(into)}"
        if error or key not in self.sessions or not into or new in self.sessions:
            return result(error or ("fork needs into=\"name\"" if not into else
                                    f"{new} already exists" if new in self.sessions else f"{key} has no session yet"))
        try:
            self.sessions[new] = dict(self.sessions[key], omni=self.omni.fork(self.sessions[key]["omni"], new))
        except OmniError as e:
            return result(str(e))
        if os.path.exists(self._hist(key)):
            shutil.copy(self._hist(key), self._hist(new))
        self.log(f"{key} forked into {new}", kind="session")
        return result()

    def tell(self, frm, to, message, session=None):
        """One isi messaging another (talks_to)."""
        if frm not in self.isis:
            return result(f"there is no isi '{frm}'")
        if to not in self.isis[frm]["talks_to"]:
            allowed = ", ".join(self.isis[frm]["talks_to"]) or "nobody"
            return result(f"{frm} can't message {to}. Its talks_to allows: {allowed}")
        return self.deliver(to, session or "main", f"From {frm}: {message}")

    # ---------- events ----------

    def make_ting(self, raw):
        typ = str(raw.get("type", ""))
        base = typ.split(">")[-1]
        data = deep(raw.get("data") or {})
        meta = deep(raw.get("metadata") or {})
        recv, sent = base in RECEIVED, base in SENT
        by = self.address(data.get("by") or data.get("from") or data.get("sender_id") or meta.get("by") or "",
                          data.get("trust") or meta.get("trust") or 0)
        message = text(data.get("message") or data.get("text") or data.get("body") or "")
        addresses = []
        for value in (data.get("to"), data.get("recipient_id"), (data.get("reply_to") or {}).get("from")):
            a = self.address(value or "")
            if a.isi and not str(value).split("@")[0].endswith(":"):
                addresses.append(a.session or a.isi)
        return Ting(type=typ, name="dm.new" if recv else "dm.ack" if sent else base, id=raw.get("id", ""), data=data,
                    is_received=recv, is_sent=sent, by=by, to=data.get("to") or data.get("recipient_id") or "",
                    addresses=addresses, message=message, files=data.get("files") or [],
                    conversation=data.get("conversation_id") or data.get("from") or data.get("sender_id") or "",
                    command=message[1:].split()[0] if message.startswith("/") and len(message) > 1 else "",
                    args=" ".join(message.split()[1:]) if message.startswith("/") else "",
                    thread=data.get("thread") or data.get("thread_id") or "")

    def address(self, value, trust=0):
        value = text(value)
        left, at, right = value.rpartition("@")
        if at and right == self.id:
            name, _, sess = left.partition(":")
            if name in self.isis:
                return Address(value, Dest(name), Dest(name, sess) if sess else EMPTY, trust)
        return Address(value, trust=trust)

    def feed(self, tings):
        """Tings arriving from apps, as Ting delivers them: a list of {type, data}."""
        batch = list(tings) if isinstance(tings, list) else [tings]
        keep = [t for t in batch if not _is_once(t)]
        if keep and self.journal:
            self.open_journal()
            with self._jlock:
                for t in keep:
                    if isinstance(t, dict) and t.get("id") and str(t.get("type", "")).split(">")[-1] in RECEIVED + SENT:
                        self._dm_ids[str(t["id"])] = None
                while len(self._dm_ids) > 1000:             # nobody saves a cursor when dm's own watch is not used
                    self._dm_ids.pop(next(iter(self._dm_ids)))
                self._batch_jids[id(batch)] = self._jappend("ting", tings=keep)
        self.q.put(("tings", batch))

    def handler(self, kind, what=None):
        if kind == "ting":
            fits = [h for h in self.handlers if h["event"][0] == "ting"
                    and (what == h["event"][1] or what.startswith(h["event"][1] + "."))]
            if fits:
                return max(fits, key=lambda h: len(h["event"][1]))
            what = "unknown"
        return next((h for h in self.handlers if h["event"] == (kind, what)), None)

    def run_handler(self, h, values, session=None):
        kind, what = h["event"]
        name = {"ting": f"ting.{what}", "isi": "isi." + ".".join(what) if kind == "isi" else "", "tings": "tings",
                "every": f"every {text(what)}m", "schedule": f"schedule(\"{what}\")", "runtime": str(what)}[kind]
        self.log(f"on {name}", kind="event")
        self.ctx_session = session or None
        try:
            self.run_body(h["body"], Frame(h["module"], dict(values), True))
        except Return:
            pass
        except Exception as e:
            where = f"line {self.line}: " if self.line else ""
            self.fail(f"on {name}", where + (e.msg if isinstance(e, SiliconError) else f"{type(e).__name__}: {e}"))
        finally:
            self.ctx_session = None
            self.save()

    def fail(self, what, error, isi=None, session=""):
        self.log(f"{what} failed: {error}", kind="error")
        h = (isi and self.handler("isi", (isi, "failed"))) or self.handler("runtime", "failed")
        if not h or self._failing:
            return
        self._failing = True
        try:
            event = Obj(what=what, error=error, isi=Dest(isi) if isi else EMPTY, session=session)
            self.run_handler(h, {"event": event}, session)
        finally:
            self._failing = False

    def check_omni(self, retry=30):
        """The omni daemon went away (omni was updated, or it died): connect again before the next turn, starting
        the daemon if none runs. Until that works, sends fail and say why; it is tried again every `retry` seconds."""
        if getattr(self.omni, "alive", True) or time.monotonic() < self._omni_retry:
            return
        self._omni_retry = time.monotonic() + retry
        try:
            self.omni.reconnect()
        except (OmniError, OSError) as e:
            return self.log(f"omni went away and is not back: {e}; trying again in {retry}s", kind="error")
        self._omni_retry = 0
        self.log("omni went away; connected to it again", kind="start")
        self.ask_omni()                                     # an updated omni may route differently
        self._kick_pending()

    def step(self, ev):
        if not self._recovered:
            self.recover()
        self.check_omni()
        kind = ev[0]
        if kind == "tings":
            raw_list = ev[1]
            tid = self._batch_jids.pop(id(raw_list), None)
            batch, part = self.handler("tings", ""), 0
            for raw in [None] if batch else raw_list:
                once = all(map(_is_once, raw_list)) if batch else _is_once(raw)
                self._from, self._in_once = None if once or tid is None else (tid, part), once
                try:
                    if batch:
                        self.run_handler(batch, {"tings": [self.make_ting(t) for t in raw_list]})
                    else:
                        t = self.make_ting(raw)
                        h = self.handler("ting", t["name"])
                        if h:
                            self.run_handler(h, {"ting": t}, str(t["by"]))
                        else:
                            self.log(f"no handler for ting {t['type']}, dropped", kind="warning")
                finally:
                    self._sent.pop(self._from, None)
                    self._from, self._in_once = None, False
                if tid is not None and not once:
                    if len(raw_list) > 1 and not batch:
                        self._jappend("part", tid, part=part)
                    part += 1
            if tid is not None:
                self._jappend("done", tid)
        elif kind == "turn":
            self.turn_ended(*ev[1:])
        elif kind == "recovered_turn":
            self._finish_recovered_turn(*ev[1:])
        elif kind == "timer":
            t = ev[1]
            if t["kind"] == "heartbeat":
                mine = [(r["last"], k) for k, r in self.sessions.items() if k.split(":")[0] == t["isi"]]
                sess = max(mine)[1].split(":", 1)[1] if mine else "heartbeat"
                self.deliver(t["isi"], sess, t["message"])
                self.save()
            else:
                self.run_handler(t["handler"], {})
        elif kind == "tell":
            ev[2]["result"] = self.tell(*ev[1])
            self.save()
            ev[3].set()
        elif kind == "event":
            h = self.handler("runtime", ev[1])
            if h:
                self.run_handler(h, {"event": deep(ev[2])}, ev[2].get("session"))
        self._shorten_journal()

    def turn_ended(self, key, reply, stop, error):
        live, rec = self.live.get(key), self.sessions.get(key)
        if not live or not rec:
            return          # restarted while it ran
        isi, sess = key.split(":", 1)
        live["busy"] = False
        turn_id = live.pop("turn_id", None)
        if not self.dry:
            hist = self._hist(key)
            os.makedirs(os.path.dirname(hist), exist_ok=True)
            with open(hist, "a", encoding="utf-8") as f:
                f.write(f"user: {live['input']}\n\n{isi}: {reply}\n\n")
                f.flush()
                os.fsync(f.fileno())
        if error or stop not in ("end_turn", "cancelled"):
            self.fail(f"isi {isi}", error or f"the run stopped: {stop}", isi, sess)
        elif stop == "end_turn":
            self.log(f"{key} -> {first_line(reply)}", kind="reply")
            h = self.handler("isi", (isi, "reply"))
            if h:
                r = Obj(text=reply, json=deep(find_json(reply)), session=sess, input=live["input"], files=[], isi=Dest(isi))
                self._from = (turn_id, 0) if turn_id is not None else None
                try:
                    self.run_handler(h, {"reply": r}, sess)
                finally:
                    self._sent.pop(self._from, None)
                    self._from = None
            ns = self.isis[isi]["new_session"]
            if ns and not rec["nudged"] and key in self.sessions:
                age = (self.clock() - rec["created"]) / 60
                when = ns[0] if isinstance(ns[0], tuple) else (ns[0], 0)
                if age >= when[0] and rec["messages"] >= when[1]:
                    rec["nudged"] = True
                    self._queue_item(key, live, (f"{NUDGE}\n{text(ns[1])}", None, []))
        if turn_id is not None:
            self._jappend("end", turn_id)
        if key in self.live and live["pending"] and not live["busy"]:
            nxt = live["pending"].pop(0)
            try:
                self._start(key, nxt)
            except (OmniError, SiliconError, OSError) as e:
                live["pending"].insert(0, nxt)
                self.fail(f"isi {isi}", str(e), isi, sess)
        self.save()

    def tick(self, now):
        """Fire every timer that is due at `now` (a datetime). A clock schedule whose minute passed since the last look,
        behind a long handler, still runs once."""
        stamp = now.timestamp()
        behind = max(0, min(CATCH_UP, int(stamp // 60 - self._looked // 60) - 1)) if self._looked is not None else 0
        self._looked = stamp
        minutes_due = [now - datetime.timedelta(minutes=n) for n in range(behind, -1, -1)]
        for t in self.timers:
            if t["kind"] == "cron":
                minute = now.strftime("%Y%m%d%H%M")
                if t["last"] != minute and any(cron_match(t["cron"], m) for m in minutes_due):
                    self.q.put(("timer", t))
                t["last"] = minute
            else:
                if t["next"] is None:
                    t["next"] = stamp + t["minutes"] * 60
                elif stamp >= t["next"]:
                    self.q.put(("timer", t))
                    while t["next"] <= stamp:
                        t["next"] += t["minutes"] * 60

    def idle_time(self, now):
        """How long the loop may sleep when nothing arrives: until the next timer, and a minute at most."""
        stamp = now.timestamp()
        waits = [60 - stamp % 60 if t["kind"] == "cron" else t["next"] - stamp for t in self.timers]
        if not getattr(self.omni, "alive", True) and any(l["pending"] for l in self.live.values()):
            waits.append(5)                                 # messages in line for an omni that went away
        return min(max(min(waits, default=60), 0.01), 60)

    def drain(self, timeout=10):
        """Handle events until nothing is left to do."""
        if not self._recovered:
            self.recover()
        end = time.time() + timeout
        while True:
            try:
                self.step(self.q.get(timeout=0.02))
            except queue.Empty:
                waiting = any(l["busy"] for l in self.live.values()) and not hasattr(self.omni, "running")
                if not waiting or time.time() > end:
                    return

    def start(self):
        """What a real run does once before anything else: token and setup."""
        env = self.main.env
        token = text(env.get("token") or "") or os.environ.get("SI_" + re.sub(r"\W", "_", self.id.split(":")[-1]).upper() + "_TOKEN", "")
        self.log("token: " + ("found" if token else "none (anon, or not set)"), kind="start")
        if not isinstance(self.omni, FakeOmni):
            self.ask_omni()
        if token and self.id != "anon" and not isinstance(self.omni, FakeOmni):
            from .apps import connect
            self.signed_in = connect(self, token)
        try:
            if "setup" in env:
                self._limit = "SETUP"
                text(env["setup"])
        except SiliconError as e:
            self.fail("setup", e.msg)
        finally:
            self._limit = "EXPRESSION"

    @staticmethod
    def _stamp():
        if os.path.basename(sys.argv[0]) == "__main__.py":   # run from source: nothing replaces it
            return None
        try:
            st = os.stat(sys.argv[0])
            return (st.st_ino, st.st_mtime)
        except OSError:
            return None

    def restart_if_updated(self):
        """Silicon Apps replaces the program when an update arrives. Start again on the new one, between runs.
        Sessions, state and the DM cursor are on disk, so nothing is lost."""
        if self._stamp() in (None, self.program) or not self.q.empty() or any(
                l["busy"] or l["pending"] for l in self.live.values()):
            return
        new = self._stamp()
        if self._refused and self._refused[0] == new and time.monotonic() < self._refused[1]:
            return
        code, said, err = run_tool([sys.executable, sys.argv[0], "check", self.path], "CHECK")
        if code:                                            # a version that can't run this file must not replace one that does
            if not self._refused or self._refused[0] != new:
                self.log("a new version of silicon was installed, but it can't run this silicon, so the old one goes on: "
                         + (err.strip() or said.strip())[-500:], kind="error")
            self._refused = new, time.monotonic() + 600
            return
        self.log("a new version of silicon was installed; restarting on it", kind="start")
        self._stopping = True
        self.close_journal()
        for child in self.children:
            child.terminate()
        endpoints.forget()
        os.execv(sys.executable, [sys.executable] + sys.argv)

    def ask_omni(self):
        """Learn omni's accounts, and route through it from here on."""
        def resolver(sel):
            try:
                found = self.omni.call("_omni/routing/resolve", {"query": sel})
            except OmniError:
                return sel                                  # an omni that can't say: let the send find out
            chosen = found.get("selected") or {}
            return f"{chosen.get('accountId')}/{chosen.get('model')}" if found.get("matched") else ""
        try:
            self.accounts = [a.get("id") or a.get("accountId") for a in self.omni.call("_omni/accounts/list", {})]
        except OmniError as e:
            self.log(f"could not list omni's accounts: {e}", kind="warning")
        self.resolver, self.routes = resolver, {}

    def run_forever(self):
        if not self._recovered:
            self.recover()
        while True:
            self.tick(datetime.datetime.now())
            self.restart_if_updated()
            try:
                ev = self.q.get(timeout=self.idle_time(datetime.datetime.now()))
            except queue.Empty:
                if any(l["pending"] and not l["busy"] for l in self.live.values()):
                    self.check_omni()                       # omni went away with messages in line: nothing else wakes them
                continue
            if ev[0] == "stop":
                self._stopping = True
                h = self.handler("runtime", "stop")
                if h:
                    self.run_handler(h, {"event": Obj()})
                self.close_journal()
                return
            self.step(ev)

    # ---------- checking ----------

    def check(self):
        """Missing dna files, and names used in handlers and functions that nothing defines."""
        for isi in self.isis.values():
            for item in isi["dna"]:
                if isinstance(item, Bare) and not self.dna_path(isi, item):
                    self.issue("error", f"isi {isi['name']}: dna file '{item}' not found", isi["line"])
        known = set(self.builtins()) | set(self.all_apps())
        for mod in self.modules.values():
            scope = known | set(mod.env)
            for fn in [v for v in mod.env.values() if isinstance(v, Func) and v.module is mod]:
                self._check_body(fn.body, scope | {p for p, _ in fn.params}, mod.path)
        extra = {"ting": {"ting"}, "tings": {"tings"}, "isi": {"reply", "event"}, "runtime": {"event"},
                 "every": set(), "schedule": set()}
        for h in self.handlers:
            self._check_body(h["body"], known | set(h["module"].env) | extra[h["event"][0]], h["module"].path)
        return self.issues

    def _check_body(self, body, scope, file):
        scope = scope | assigned(body)

        def walk(e, line, model=False):
            if not isinstance(e, tuple) or not e:
                if isinstance(e, list):
                    for x in e:
                        walk(x, line)
                return
            if e[0] == "name":
                if e[1] not in scope and not model:
                    self.issue("error", f"unknown name '{e[1]}'" + self._suggest(e[1], scope), line, file)
            elif e[0] == "attr" and e[1] == ("name", "isi"):
                if e[2] not in self.isis:
                    self.issue("error", f"there is no isi '{e[2]}'" + self._suggest(e[2], self.isis), line, file)
            elif e[0] == "call":
                walk(e[1], line)
                walk(e[2], line)
                for k, v in e[3].items():
                    walk(v, line, model=k == "model")
            elif e[0] == "bare" and e[1].split("/")[0] in scope:
                self.issue("error", f"'{e[1]}' reads as a path. Put spaces around / to divide.", line, file)
            elif e[0] in ("str", "num", "const", "bare", "dur", "count", "shell"):
                return
            elif e[0] == "dict":
                for k, v in e[1]:
                    walk(k, line), walk(v, line)
            elif e[0] == "fstr":
                for p in e[1]:
                    if not isinstance(p, str):
                        walk(p, line)
            else:
                for x in e[1:]:
                    if isinstance(x, (tuple, list)):
                        walk(x, line)

        def stmts(body):
            for s in body:
                line = s[-1]
                if s[0] == "if":
                    for cond, b in s[1]:
                        walk(cond, line)
                        stmts(b)
                    stmts(s[2] or [])
                elif s[0] == "for":
                    walk(s[2], line)
                    stmts(s[3])
                elif s[0] in ("assign", "aug", "expr", "return", "del"):
                    for x in s[1:-1]:
                        if isinstance(x, tuple):
                            walk(x, line)
        stmts(body)


ISI = IsiSpace()


def time_limit(kind):
    """Seconds, from SILICON_<KIND>_TIMEOUT_SECS or LIMITS."""
    said = os.environ.get(f"SILICON_{kind}_TIMEOUT_SECS", "").strip()
    return int(said) if said.isdigit() and int(said) else LIMITS[kind]


def run_tool(cmd, kind, **more):
    """Run a command to its end: (exit code, output, errors). At its time limit it is stopped with everything it
    started, since no message and no timer is handled meanwhile."""
    limit = time_limit(kind)
    # Files, not pipes: something it leaves running in the background would keep a pipe open.
    # Always its own session with stdin closed, as in src/process.rs, so a timeout stops its whole process group
    # even when the silicon runs in a terminal.
    with tempfile.TemporaryFile() as out, tempfile.TemporaryFile() as err:
        p = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=out, stderr=err, start_new_session=True, **more)

        def stop(sig):
            try:
                os.killpg(p.pid, sig)
            except OSError:                                 # it ended by itself just now
                pass
        note = ""
        try:
            p.wait(limit)
        except subprocess.TimeoutExpired:
            note = f"stopped after {limit} s (SILICON_{kind}_TIMEOUT_SECS changes this limit)"
            stop(signal.SIGTERM)
            try:
                p.wait(5)
            except subprocess.TimeoutExpired:
                pass
            stop(signal.SIGKILL)
            p.wait()
        except BaseException:                               # Ctrl-C: it is not in our group, so it did not hear it
            stop(signal.SIGTERM)
            raise
        out.seek(0), err.seek(0)
        said, wrong = (f.read().decode("utf-8", "replace") for f in (out, err))
    return (p.returncode or 1) if note else p.returncode, said, "\n".join(x for x in (wrong.strip(), note) if x)


def _fsync_dir(path):
    try:
        fd = os.open(path, os.O_RDONLY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)
    except OSError:
        pass


def _is_once(raw):
    return isinstance(raw, dict) and isinstance(raw.get("once"), list)


def _blocks_text(blocks):
    return "".join(b.get("text", "") for b in (blocks or []) if isinstance(b, dict) and b.get("type") == "text")


def _parse_iso(ts):
    if not isinstance(ts, str) or not ts:
        return None
    try:
        # Python 3.9 reads only three or six digits after the second; whole seconds are enough here
        return datetime.datetime.fromisoformat(re.sub(r"\.\d+", "", ts).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def _turn_outcome(events, act):
    """What became of a turn the last process started, from omni's record of the session: ('done', reply, stop, error),
    'not_started' (omni never got it) or 'cut_off' (no end, or nothing known)."""
    if not isinstance(events, list):
        return "cut_off", None, None, None
    events = [e for e in events if isinstance(e, dict)]
    asked = [i for i, e in enumerate(events) if e.get("type") == "user" and not e.get("injected")]
    for n in range(len(asked) - 1, -1, -1):                 # not only the last: an older version may have run since
        e = events[asked[n]]
        at = _parse_iso(e.get("at"))
        if at is not None and at < int(act["at"]):               # both read this machine's clock
            break
        if _blocks_text(e.get("blocks")).strip() != act["msg"].strip():
            continue
        turn = events[asked[n] + 1:asked[n + 1] if n + 1 < len(asked) else None]
        end = next((t for t in turn if t.get("type") == "turn_end"), None)
        if end is None:
            return "cut_off", None, None, None
        stop = end.get("stop_reason") or "end_turn"
        errors = [t.get("message") for t in turn if t.get("type") == "error"]
        # An error before a good end was omni moving on to the next model.
        return ("done", "".join(_blocks_text(t.get("blocks")) for t in turn if t.get("type") == "text"), stop,
                errors[-1] if errors and stop not in ("end_turn", "cancelled") else None)
    return "not_started", None, None, None


def replay(lines):
    """What a journal says is still open, and how many of its lines could not be read."""
    tings, pending, active, dm_ids, seq, bad = {}, {}, {}, {}, 0, 0

    def came_from(rec):                                     # the ting or turn whose handler sent this
        origin = tings.get(rec.get("by")) or next((a for a in active.values() if a["id"] == rec.get("by")), None)
        if origin:
            sent = origin["sent"]
            (sent if isinstance(sent, list) else sent.setdefault(str(rec["part"]), [])).append([rec["key"], rec["msg"]])

    def drop(jid):
        for key in list(pending):
            pending[key] = [e for e in pending[key] if e["id"] != jid]

    for line in lines:
        try:
            rec = json.loads(line)
            op, jid = rec["op"], int(rec["id"])
            if op == "ting":
                tings[jid] = {"tings": list(rec["tings"]), "sent": dict(rec.get("sent") or {}), "parts": set()}
            elif op == "part":
                if jid in tings:
                    tings[jid]["parts"].add(int(rec["part"]))
            elif op == "done":
                tings.pop(jid, None)
            elif op in ("queue", "start"):
                entry = {"id": jid, "msg": str(rec["msg"]), "models": rec.get("models"), "files": rec.get("files") or []}
                came_from(rec)
                if op == "queue":
                    line_up = pending.setdefault(rec["key"], [])
                    line_up.insert(0 if rec.get("front") else len(line_up), entry)
                else:
                    drop(jid)
                    active[rec["key"]] = {**entry, "omni": rec.get("omni") or "", "at": float(rec.get("at") or 0),
                                          "once": bool(rec.get("once")), "sent": list(rec.get("sent") or [])}
            elif op in ("requeue", "end"):
                for key in [k for k, a in active.items() if a["id"] == jid]:
                    entry = active.pop(key)
                    if op == "requeue":
                        pending.setdefault(key, []).insert(0, {k: entry[k] for k in ("id", "msg", "models", "files")})
            elif op == "clear":
                pending.pop(rec["key"], None)
                if rec.get("running"):
                    active.pop(rec["key"], None)
            elif op == "dm_seen":
                dm_ids.update(dict.fromkeys(rec["ids"]))
            seq = max(seq, jid)
        except (ValueError, KeyError, TypeError, AttributeError):
            bad += bool(line.strip())
    for ting in tings.values():                             # leave out the parts that are handled, number the rest anew
        handled = ting.pop("parts")
        rest = [i for i in range(len(ting["tings"])) if i not in handled]
        ting["tings"] = [ting["tings"][i] for i in rest]
        ting["sent"] = {str(n): ting["sent"][str(i)] for n, i in enumerate(rest) if str(i) in ting["sent"]}
        dm_ids.update(dict.fromkeys(str(t["id"]) for t in ting["tings"] if isinstance(t, dict) and t.get("id")))
    return {"tings": {k: t for k, t in tings.items() if t["tings"]}, "pending": {k: p for k, p in pending.items() if p},
            "active": active, "dm_ids": dm_ids, "seq": seq}, bad


def still_open(left, dm_ids):
    """The shortest journal that says the same as `left`, as replay() gives it."""
    if dm_ids:
        yield {"op": "dm_seen", "id": 0, "ids": list(dm_ids)}
    for jid, ting in left["tings"].items():
        yield {"op": "ting", "id": jid, "tings": ting["tings"], "sent": ting["sent"]}
    for key, act in left["active"].items():
        yield {"op": "start", "key": key, **act}
    for key, entries in left["pending"].items():
        for e in entries:
            yield {"op": "queue", "key": key, **e}


def assigned(body):
    names = set()
    for s in body:
        if s[0] in ("assign", "aug"):
            names |= {t[1] for t in ([s[1]] if s[1][0] == "name" else s[1][1] if s[1][0] == "tuple" else []) if t[0] == "name"}
        elif s[0] == "if":
            for _, b in s[1]:
                names |= assigned(b)
            names |= assigned(s[2] or [])
        elif s[0] == "for":
            names |= set(s[1]) | assigned(s[3])
    return names


def reads(body):
    """Names a body reads (not the ones it only assigns)."""
    out = set()
    for s in body:
        if s[0] == "if":
            for cond, b in s[1]:
                out |= names_in(cond) | reads(b)
            out |= reads(s[2] or [])
        elif s[0] in ("assign", "aug"):
            out |= names_in(s[2] if s[0] == "assign" else s[3])
    return out


def names_in(tree):
    if isinstance(tree, tuple) and len(tree) == 2 and tree[0] == "name":
        return {tree[1]}
    if isinstance(tree, (tuple, list)):
        return set().union(*[names_in(x) for x in tree]) if tree else set()
    if isinstance(tree, dict):
        return names_in(list(tree.values()))
    return set()


def plain_key(k):
    return str(k) if isinstance(k, (Dest, Address, Bare)) else k


def minutes(v):
    return float(v) if isinstance(v, (int, float)) and not isinstance(v, bool) else 0.0


def show(v):
    return "empty" if v is EMPTY else repr(str(v)) if isinstance(v, str) else str(v)


def first_line(s, n=100):
    line = s.strip().split("\n")[0]
    return line[:n] + ("…" if len(line) > n or "\n" in s.strip() else "")


def find_json(s):
    """The JSON an isi replied with: the whole reply, a ```json block, or the first {...}."""
    for candidate in [s] + re.findall(r"```(?:json)?\s*(.*?)```", s, re.S) + re.findall(r"\{.*\}", s, re.S):
        try:
            return json.loads(candidate)
        except ValueError:
            continue
    return {}


def cron_match(expr, now):
    def fits(field, value, low):
        for part in field.split(","):
            rng, _, step = part.partition("/")
            lo, _, hi = rng.partition("-")
            if rng == "*":
                lo, hi = low, 59
            lo, hi = int(lo), int(hi or (59 if step else lo))
            if lo <= value <= hi and (value - lo) % int(step or 1) == 0:
                return True
        return False
    m, h, dom, mon, dow = expr.split()
    weekday = now.isoweekday() % 7
    return (fits(m, now.minute, 0) and fits(h, now.hour, 0) and fits(dom, now.day, 1) and fits(mon, now.month, 1)
            and (fits(dow, weekday, 0) or (weekday == 0 and fits(dow, 7, 0))))
