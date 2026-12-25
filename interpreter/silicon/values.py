"""The values a .silicon file works with."""
import json


class Missing:
    """A field that isn't there. Reads as empty everywhere instead of failing (guide §11)."""
    def __bool__(self): return False
    def __str__(self): return ""
    def __repr__(self): return "empty"
    def __len__(self): return 0
    def __iter__(self): return iter(())
    def __contains__(self, x): return False
    def __eq__(self, o): return o is self or o is None or o == "" or o == [] or o == {} or o == 0
    def __hash__(self): return 0
    def __lt__(self, o): return 0 < o if isinstance(o, (int, float)) else False
    def __gt__(self, o): return 0 > o if isinstance(o, (int, float)) else False
    def __le__(self, o): return 0 <= o if isinstance(o, (int, float)) else self == o
    def __ge__(self, o): return 0 >= o if isinstance(o, (int, float)) else self == o
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return self
    def __getitem__(self, key): return self


class Skip:
    def __repr__(self): return "skip"


EMPTY, SKIP = Missing(), Skip()


class Bare(str):
    """An unquoted word or path: an app, an isi name, a model, a file."""


class Duration(float):
    """A length of time, in minutes. It stays one through arithmetic, so 2 * 5min still has its unit."""
    def __add__(self, o): return _time(float.__add__(self, o))
    def __sub__(self, o): return _time(float.__sub__(self, o))
    def __rsub__(self, o): return _time(float.__rsub__(self, o))
    def __mul__(self, o): return _time(float.__mul__(self, o))
    def __truediv__(self, o):
        r = float.__truediv__(self, o)
        return r if isinstance(o, Duration) else _time(r)       # 1h / 5min is a plain 12
    __radd__, __rmul__ = __add__, __mul__


def _time(v):
    return v if v is NotImplemented else Duration(v)


class Count(int):
    pass


class Shell:
    """A `! command` in a setting. Runs when its value is needed."""
    def __init__(self, cmd, run):
        self.cmd, self._run = cmd, run
    def __str__(self): return self._run(self.cmd)
    def __bool__(self): return bool(str(self))
    def __eq__(self, o): return str(self) == o
    def __hash__(self): return hash(self.cmd)
    def __repr__(self): return f"! {self.cmd}"


class Obj(dict):
    """A dict whose keys also read as fields, for Python functions: ting.message, reply.json.urgent."""
    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return self.get(name, EMPTY)


def deep(v):
    if isinstance(v, dict) and not isinstance(v, Obj):
        return Obj((k, deep(x)) for k, x in v.items())
    if isinstance(v, list):
        return [deep(x) for x in v]
    return EMPTY if v is None else v


def result(error=""):
    return Obj(ok=not error, error=error)


class Dest:
    """An isi, or one session of an isi (guide §11, Destinations)."""
    def __init__(self, name, sess=""):
        self.name, self.sess = str(name), str(sess or "")
    def __str__(self): return f"{self.name}:{self.sess}" if self.sess else self.name
    __repr__ = __str__
    def __eq__(self, o):
        if isinstance(o, Address):
            o = o.session or o.isi
        return isinstance(o, (Dest, str)) and str(o) == str(self)
    def __hash__(self): return hash(str(self))


class SessionRef(str):
    """dest.session: the session's name as text, and callable to name another: isi.x.session("dm:abc")."""
    def __new__(cls, dest):
        s = super().__new__(cls, dest.sess)
        s.dest = dest
        return s
    def __call__(self, name): return Dest(self.dest.name, name)


class Address:
    """Who sent a ting: c:ana, si:dj, or one of this silicon's isis."""
    def __init__(self, text, isi=EMPTY, session=EMPTY, trust=0):
        self.text, self.isi, self.session, self.trust = str(text or ""), isi, session, trust
    def __str__(self): return self.text
    __repr__ = __str__
    def __bool__(self): return bool(self.text)
    def __eq__(self, o): return str(o) == self.text
    def __hash__(self): return hash(self.text)


class Ting(Obj):
    def __str__(self):
        rest = {k: v for k, v in self["data"].items() if k not in ("message", "text", "body") and v != ""}
        head = f"[{self['type']}]" + (f" from {self['by']}" if self["by"] else "")
        return "\n".join(x for x in (head, str(self["message"]), json.dumps(rest, default=str) if rest else "") if x)
    def __hash__(self): return id(self)


def text(v):
    """A value as text, for f-strings and messages."""
    if isinstance(v, bool) or v is None:
        return str(v) if v is not None else ""
    if isinstance(v, float) and v == int(v):
        return str(int(v))
    return str(v)
