"""Loads a .silicon file and runs it: evaluator, isis, sessions, events, timers."""
import ast, datetime, importlib.util, json, os, queue, re, shutil, subprocess, sys, time

from . import endpoints
from .lang import ISI_SETTINGS, SiliconError, old_times, parse
from .omni import FakeOmni, OmniError
from .values import (EMPTY, SKIP, Address, Bare, Count, Dest, Duration, Obj, SessionRef, Shell, Ting, deep,
                     result, text)

CATEGORIES = ("design", "code", "research", "fast", "economy", "open-weight")   # omni's categories.json
RECEIVED = ("new_message", "dm.new_message", "dm.msg.received", "dm.new")
SENT = ("message_sent", "dm.msg.sent", "dm.ack")
SETTINGS = ("id", "token", "home", "apps", "setup", "stream", *endpoints.SETTINGS)
NUDGE = "This session has been running a while. If it's a good moment, start a fresh one."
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
        self.issues, self.trace, self.app_calls, self.app_fakes = [], [], [], {}
        self.log_fn = log or (lambda line: None)
        self.isis, self.handlers, self.models, self.app_settings, self.timers = {}, [], {}, {}, []
        self.has_models_block, self.modules, self.line, self._warned = False, {}, 0, set()
        self.q, self.live, self.ctx_session, self._failing = queue.Queue(), {}, None, False
        self.tell_cmd = "silicon tell"
        self.resolver, self.routes, self.accounts = None, {}, []   # omni's own routing, once a real run has it
        self.signed_in, self.children = [], []              # apps signed in as this silicon; processes to stop with it
        self._omni_retry = 0                                # when a dead omni may be tried again (time.monotonic)
        self.program = self._stamp()
        self.account = lambda: False                        # signs the silicon in again at Silicon Accounts, once connected
        self.app_home = ""                                  # where apps keep this silicon's sign-in, once connected
        self.stream_url = ""                                # where people watch this silicon, once it streams
        self.state, self.sessions, self.model_overrides, self.state_dir = {}, {}, {}, ""
        self.main = self.load_module(self.path, main=True)
        env = self.main.env
        self.id = str(env.get("id") or "")
        self.apps = [str(a) for a in self.as_list(env.get("apps"))]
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
        try:
            with open(os.path.join(self.state_dir, name)) as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def _write(self, name, data):
        if self.dry:
            return
        os.makedirs(self.state_dir, exist_ok=True)
        tmp = os.path.join(self.state_dir, name + ".tmp")
        with open(tmp, "w") as f:
            json.dump(data, f, indent=1, default=str)
        os.replace(tmp, os.path.join(self.state_dir, name))

    def save(self):
        self._write("state.json", self.state)
        self._write("sessions.json", self.sessions)

    def log(self, *parts, kind="log"):
        line = " ".join(text(p) for p in parts)
        self.trace.append((kind, line))
        self.log_fn(f"[{kind}] {line}")

    def issue(self, level, msg, line=0, file=None):
        self.issues.append((level, file or self.path, line or self.line, msg))

    def shell(self, cmd, cwd=None):
        if self.dry:
            return ""
        p = subprocess.run(cmd, shell=True, cwd=cwd or self.home, capture_output=True, text=True)
        if p.returncode:
            raise SiliconError(f"'! {cmd}' failed: {p.stderr.strip() or 'exit ' + str(p.returncode)}")
        return p.stdout.strip()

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
        p = subprocess.run(cmd, capture_output=True, text=True, cwd=self.home, env=env)
        out = Obj(ok=p.returncode == 0, error=p.stderr.strip() if p.returncode else "", text=p.stdout.strip())
        try:
            data = json.loads(p.stdout)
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

    def deliver(self, isi, sess, message, models=None, files=None, on_busy="queue"):
        key = f"{isi}:{sess}"
        live = self.live.setdefault(key, {"busy": False, "pending": [], "input": "", "temp": False})
        try:
            rec = self.sessions.get(key)
            if not rec:
                spec = self.isis[isi]
                sid = self.omni.new_session(key, self.dna(spec), self.resolve_models(spec["model"]), self.home,
                                            {k: v for k, v in spec["options"].items() if k != "refresh"})
                rec = self.sessions[key] = {"omni": sid, "created": self.clock(), "messages": 0, "nudged": False,
                                            "last": self.clock()}
            item = (message, models, files or [])
            if live["busy"]:
                if on_busy == "note":
                    self.omni.inject(rec["omni"], message)
                    self.log(f"{key} <- (note) {first_line(message)}", kind="send")
                    return result()
                if on_busy == "interrupt":
                    live["pending"].insert(0, item)
                    self.omni.cancel(rec["omni"])
                else:
                    live["pending"].append(item)
                self.log(f"{key} <- ({'interrupting' if on_busy == 'interrupt' else 'queued'}) {first_line(message)}", kind="send")
                return result()
            self._start(key, item)
        except (OmniError, SiliconError, OSError) as e:
            self.log(f"send to {key} failed: {e}", kind="error")
            return result(str(e))
        return result()

    def _start(self, key, item):
        message, models, files = item
        rec, live = self.sessions[key], self.live[key]
        isi = key.split(":")[0]
        if models:
            self.omni.set_models(rec["omni"], models)
        elif live["temp"]:
            self.omni.set_models(rec["omni"], self.resolve_models(self.isis[isi]["model"]))
        live.update(busy=True, input=message, temp=bool(models))
        rec["messages"] += 1
        rec["last"] = self.clock()
        self.log(f"{key} <- {first_line(message)}" + (f"  [model {', '.join(models)}]" if models else ""), kind="send")
        self.omni.prompt(rec["omni"], message, files, lambda reply, stop, error: self.q.put(("turn", key, reply, stop, error)))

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
        self.live.get(key, {}).get("pending", []).clear()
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
        self.q.put(("tings", tings if isinstance(tings, list) else [tings]))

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

    def step(self, ev):
        self.check_omni()
        kind = ev[0]
        if kind == "tings":
            tings = [self.make_ting(t) for t in ev[1]]
            batch = self.handler("tings", "")
            if batch:
                return self.run_handler(batch, {"tings": tings})
            for t in tings:
                h = self.handler("ting", t["name"])
                if h:
                    self.run_handler(h, {"ting": t}, str(t["by"]))
                else:
                    self.log(f"no handler for ting {t['type']}, dropped", kind="warning")
        elif kind == "turn":
            self.turn_ended(*ev[1:])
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

    def turn_ended(self, key, reply, stop, error):
        live, rec = self.live.get(key), self.sessions.get(key)
        if not live or not rec:
            return          # restarted while it ran
        isi, sess = key.split(":", 1)
        live["busy"] = False
        if not self.dry:
            os.makedirs(os.path.dirname(self._hist(key)), exist_ok=True)
            with open(self._hist(key), "a") as f:
                f.write(f"user: {live['input']}\n\n{isi}: {reply}\n\n")
        if error or stop not in ("end_turn", "cancelled"):
            self.fail(f"isi {isi}", error or f"the run stopped: {stop}", isi, sess)
        elif stop == "end_turn":
            self.log(f"{key} -> {first_line(reply)}", kind="reply")
            h = self.handler("isi", (isi, "reply"))
            if h:
                r = Obj(text=reply, json=deep(find_json(reply)), session=sess, input=live["input"], files=[], isi=Dest(isi))
                self.run_handler(h, {"reply": r}, sess)
            ns = self.isis[isi]["new_session"]
            if ns and not rec["nudged"] and key in self.sessions:
                age = (self.clock() - rec["created"]) / 60
                when = ns[0] if isinstance(ns[0], tuple) else (ns[0], 0)
                if age >= when[0] and rec["messages"] >= when[1]:
                    rec["nudged"] = True
                    live["pending"].append((f"{NUDGE}\n{text(ns[1])}", None, []))
        if key in self.live and live["pending"] and not live["busy"]:
            try:
                self._start(key, live["pending"].pop(0))
            except (OmniError, OSError) as e:
                self.fail(f"isi {isi}", str(e), isi, sess)
        self.save()

    def tick(self, now):
        """Fire every timer that is due at `now` (a datetime)."""
        stamp = now.timestamp()
        for t in self.timers:
            if t["kind"] == "cron":
                minute = now.strftime("%Y%m%d%H%M")
                if t["last"] != minute and cron_match(t["cron"], now):
                    self.q.put(("timer", t))
                t["last"] = minute
            else:
                if t["next"] is None:
                    t["next"] = stamp + t["minutes"] * 60
                elif stamp >= t["next"]:
                    self.q.put(("timer", t))
                    while t["next"] <= stamp:
                        t["next"] += t["minutes"] * 60

    def drain(self, timeout=10):
        """Handle events until nothing is left to do."""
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
                text(env["setup"])
        except SiliconError as e:
            self.fail("setup", e.msg)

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
        if self._stamp() in (None, self.program) or any(s["busy"] for s in self.live.values()) or not self.q.empty():
            return
        self.log("a new version of silicon was installed; restarting on it", kind="start")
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
        while True:
            self.tick(datetime.datetime.now())
            self.restart_if_updated()
            try:
                ev = self.q.get(timeout=1)
            except queue.Empty:
                continue
            if ev[0] == "stop":
                h = self.handler("runtime", "stop")
                if h:
                    self.run_handler(h, {"event": Obj()})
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
