"""Parser for .silicon files: text in, tree out. Nothing runs here.

Expressions are tuples: ("num", 3), ("name", "ting"), ("call", fn, args, kwargs), ...
Statements are tuples whose last item is the line number.
"""
import re


class SiliconError(Exception):
    def __init__(self, msg, file="", line=0, text=""):
        super().__init__(msg)
        self.msg, self.file, self.line, self.text = msg, file, line, text

    def __str__(self):
        where = f"{self.file}:{self.line}  " if self.line else ""
        shown = f"\n    {self.text.strip()}" if self.text else ""
        return f"{where}{self.msg}{shown}"


# ---------- lines ----------

def logical_lines(src):
    """Physical lines -> (indent, text, lineno), joined while a bracket or triple quote is open."""
    out, buf, start, depth, triple = [], [], 0, 0, None
    for no, raw in enumerate(src.split("\n"), 1):
        raw = raw.replace("\t", "    ")
        if not buf:
            if not raw.strip() or raw.strip().startswith("#"):
                continue
            start = no
        buf.append(raw)
        if not (len(buf) == 1 and raw.strip().startswith("! ")):
            depth, triple = _scan(raw, depth, triple)
        if depth <= 0 and not triple:
            text = "\n".join(buf)
            out.append((len(text) - len(text.lstrip(" ")), text.strip(), start))
            buf, depth = [], 0
    if buf:
        raise SiliconError("a bracket or \"\"\" is never closed", line=start, text=buf[0])
    return out


def _scan(line, depth, triple):
    i = 0
    while i < len(line):
        if triple:
            j = line.find(triple, i)
            if j < 0:
                return depth, triple
            i, triple = j + 3, None
            continue
        c = line[i]
        if c == "#":
            break
        if c in "\"'":
            if line.startswith(c * 3, i):
                triple, i = c * 3, i + 3
                continue
            i += 1
            while i < len(line) and line[i] != c:
                i += 2 if line[i] == "\\" else 1
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        i += 1
    return depth, triple


# ---------- tokens ----------

UNITS = {"s": 1 / 60, "m": 1, "h": 60, "d": 1440}      # every unit of time, in minutes
OLD_UNITS = {"sec": "s", "min": "m"}                    # older files write these: they still work, with a warning
COUNTS = ("messages", "message", "msgs")
PATH = re.compile(r"[A-Za-z_~.][\w.\-:@~]*(?:/[\w.\-:@~<>=*]+)+/?")
REGID = re.compile(r"[ifgs]:[A-Za-z][\w.\-]*(?:@[\w.\-]+)?")
NUM = re.compile(r"(\d+(?:\.\d+)?)([A-Za-z]+)?")
WORD_CODE = re.compile(r"[A-Za-z_]\w*")
WORD_CONF = re.compile(r"[A-Za-z_]\w*(?:-\w+(?:\.\d+)*)*")
OPS = ["==", "!=", "<=", ">=", "+=", "-=", "(", ")", "[", "]", "{", "}", ",", ":", ".", "=", "+", "-",
       "*", "/", "<", ">"]
ESC = {"n": "\n", "t": "\t", "\\": "\\", '"': '"', "'": "'", "\n": ""}


class OldTime(float):
    """A time written with an old unit: its minutes, how it was written, how to write it now, and its line."""


def old_times(tree):
    """Every time in a tree that was written with an old unit."""
    if isinstance(tree, OldTime):
        yield tree
    elif isinstance(tree, (tuple, list, dict)):
        for part in tree.values() if isinstance(tree, dict) else tree:
            yield from old_times(part)


def _time(m, line):
    """The minutes in 5m, or None for a unit that is not a time."""
    n, unit = m.groups()
    if unit in UNITS:
        return float(n) * UNITS[unit]
    if unit in OLD_UNITS:
        t = OldTime(float(n) * UNITS[OLD_UNITS[unit]])
        t.written, t.now, t.line = m.group(0), n + OLD_UNITS[unit], line
        return t


def unescape(s):
    return re.sub(r"\\(.)", lambda m: ESC.get(m.group(1), m.group(0)), s, flags=re.S)


def tokenize(text, code, line=0):
    """text starts on this line of the file. code=True inside handlers and functions: words are plain identifiers, so a-b is a minus."""
    toks, i, depth = [], 0, 0
    while i < len(text):
        c = text[i]
        if c in " \n":
            i += 1
        elif c == "#":
            j = text.find("\n", i)
            i = len(text) if j < 0 else j
        elif c in "\"'" or (c in "fF" and text[i + 1:i + 2] in ("\"", "'")):
            f = c in "fF"
            q0 = i + f
            q = text[q0] * 3 if text.startswith(text[q0] * 3, q0) else text[q0]
            j = q0 + len(q)
            while not text.startswith(q, j):
                if j >= len(text):
                    raise SiliconError("text is never closed")
                j += 2 if text[j] == "\\" else 1
            body = text[q0 + len(q):j]
            toks.append(("fstr", _fparts(body, line + text.count("\n", 0, i))) if f else ("str", unescape(body)))
            i = j + len(q)
        elif c == "!" and text[i + 1:i + 2] != "=" and (not toks or toks[-1] in
                                                         (("op", "="), ("op", "["), ("op", ","), ("op", "("))):
            j, d, q = i + 1, 0, None
            while j < len(text):
                ch = text[j]
                if q:
                    q = None if ch == q else q
                elif ch in "\"'":
                    q = ch
                elif ch == "\n" or (ch == "#" and text[j - 1] == " "):
                    break
                elif ch in "([{":
                    d += 1
                elif ch in ")]}" or (ch == "," and d == 0):
                    if depth and d == 0:
                        break
                    d -= ch != ","
                j += 1
            toks.append(("shell", text[i + 1:j].strip()))
            i = j
        elif c.isdigit():
            m = NUM.match(text, i)
            n, unit = float(m.group(1)), m.group(2)
            n = int(n) if n == int(n) else n
            if not unit:
                toks.append(("num", n))
            elif (t := _time(m, line + text.count("\n", 0, i))) is not None:
                toks.append(("dur", t))
            elif unit in COUNTS:
                toks.append(("count", n))
            else:
                more = f". For months, write days, such as {n * 30:g}d" if unit in ("mo", "month", "months") else ""
                raise SiliconError(f"unknown unit '{unit}' in {m.group(0)}. The units of time are s, m, h and d{more}")
            i = m.end()
        elif (m := REGID.match(text, i)) and not (toks and toks[-1] == ("op", ".")):
            toks.append(("bare", m.group(0)))
            i = m.end()
        elif (m := PATH.match(text, i)) and not (code and _division(m.group(0))):
            toks.append(("bare", m.group(0)))
            i = m.end()
        elif m := (WORD_CODE if code else WORD_CONF).match(text, i):
            toks.append(("name", m.group(0)))
            i = m.end()
        else:
            op = next((o for o in OPS if text.startswith(o, i)), None)
            if not op:
                raise SiliconError(f"unexpected character {c!r}")
            depth += (op in "([{") - (op in ")]}")
            toks.append(("op", op))
            i += len(op)
    return toks


def _division(word):
    """In code, n/2 is a division, while gemini/neon/4 and shots/a.png are a model and a path."""
    parts = word.split("/")
    return len(parts) == 2 and any(p.replace(".", "").isdigit() for p in parts)


def _fparts(body, line=0):
    """f-string body -> list of text and expression trees."""
    parts, buf, i = [], "", 0
    while i < len(body):
        c = body[i]
        if body.startswith("{{", i) or body.startswith("}}", i):
            buf, i = buf + c, i + 2
        elif c == "{":
            j, d, q = i + 1, 0, None
            while j < len(body) and (q or d or body[j] != "}"):
                ch = body[j]
                if q:
                    q = None if ch == q else q
                elif ch in "\"'":
                    q = ch
                else:
                    d += (ch in "([{") - (ch in ")]}")
                j += 1
            if j >= len(body):
                raise SiliconError("{ is never closed in an f-string")
            parts += [unescape(buf), Parser(tokenize(body[i + 1:j], True, line + body.count("\n", 0, i))).whole()]
            buf, i = "", j + 1
        else:
            buf, i = buf + c, i + 1
    return parts + [unescape(buf)]


# ---------- expressions ----------

class Parser:
    def __init__(self, toks):
        self.t, self.i = toks, 0

    def peek(self, k=0):
        return self.t[self.i + k] if self.i + k < len(self.t) else ("end", None)

    def take(self):
        self.i += 1
        return self.t[self.i - 1]

    def op(self, *ops):
        if self.peek()[0] == "op" and self.peek()[1] in ops:
            return self.take()[1]

    def word(self, *words):
        if self.peek()[0] == "name" and self.peek()[1] in words:
            return self.take()[1]

    def need(self, op):
        if not self.op(op):
            got = self.peek()[1] if self.peek()[0] != "end" else "the end of the line"
            raise SiliconError(f"expected '{op}' but found {got!r}")

    def done(self):
        return self.peek()[0] == "end"

    def whole(self):
        e = self.exprlist()
        if not self.done():
            raise SiliconError(f"didn't expect {self.peek()[1]!r} here")
        return e

    def exprlist(self):
        items = [self.expr()]
        while self.op(","):
            if self.done():
                break
            items.append(self.expr())
        return items[0] if len(items) == 1 else ("tuple", items)

    def expr(self):
        left = self.and_()
        while self.word("or"):
            left = ("bool", "or", left, self.and_())
        return left

    def and_(self):
        left = self.not_()
        while self.word("and"):
            left = ("bool", "and", left, self.not_())
        return left

    def not_(self):
        if self.word("not"):
            return ("not", self.not_())
        left = self.sum()
        while True:
            if op := self.op("==", "!=", "<=", ">=", "<", ">"):
                left = ("cmp", op, left, self.sum())
            elif self.word("in"):
                left = ("cmp", "in", left, self.sum())
            elif self.peek() == ("name", "not") and self.peek(1) == ("name", "in"):
                self.i += 2
                left = ("not", ("cmp", "in", left, self.sum()))
            else:
                return left

    def sum(self):
        left = self.term()
        while op := self.op("+", "-"):
            left = ("bin", op, left, self.term())
        return left

    def term(self):
        left = self.unary()
        while op := self.op("*", "/"):
            left = ("bin", op, left, self.unary())
        return left

    def unary(self):
        if self.op("-"):
            return ("bin", "-", ("num", 0), self.unary())
        e = self.atom()
        while True:
            if self.op("."):
                kind, name = self.take()
                if kind not in ("name", "num"):
                    raise SiliconError("expected a name after '.'")
                e = ("attr", e, str(name))
            elif self.op("["):
                e = ("index", e, self.exprlist())
                self.need("]")
            elif self.op("("):
                args, kwargs = self.args()
                e = ("call", e, args, kwargs)
            else:
                return e

    def args(self):
        args, kwargs = [], {}
        while not self.op(")"):
            if self.peek()[0] == "name" and self.peek(1) == ("op", "="):
                name = self.take()[1]
                self.take()
                kwargs[name] = self.expr()
            else:
                args.append(self.expr())
            if not self.op(","):
                self.need(")")
                break
        return args, kwargs

    def atom(self):
        kind, v = self.take() if not self.done() else ("end", None)
        if kind in ("num", "str", "fstr", "shell", "dur", "count", "bare"):
            return (kind, v)
        if kind == "name":
            return {"True": ("const", True), "False": ("const", False), "None": ("const", None)}.get(v, ("name", v))
        if (kind, v) == ("op", "("):
            e = self.exprlist()
            self.need(")")
            return e
        if (kind, v) == ("op", "["):
            items = []
            while not self.op("]"):
                items.append(self.expr())
                if not self.op(","):
                    self.need("]")
                    break
            return ("list", items)
        if (kind, v) == ("op", "{"):
            items = []
            while not self.op("}"):
                k = self.expr()
                self.need(":")
                items.append((k, self.expr()))
                if not self.op(","):
                    self.need("}")
                    break
            return ("dict", items)
        raise SiliconError("a value is missing here" if kind == "end" else f"didn't expect {v!r} here")


# ---------- statements ----------

HEAD = re.compile(r"(if|elif|else|for|def|on|isi|app|models)\b")
ISI_SETTINGS = ("model", "dna", "talks_to", "apps", "heartbeat", "new_session", "refresh", "max_calls",
                "temperature", "tool_use", "parallel_tools")


def parse(src, file=""):
    lines = logical_lines(src)
    try:
        body, i = _block(lines, 0, lines[0][0] if lines else 0, False, file)
    except SiliconError as e:
        e.file = e.file or file
        raise
    return body


def _block(lines, i, indent, code, file):
    out = []
    while i < len(lines):
        ind, text, no = lines[i]
        if ind < indent:
            break
        try:
            if ind > indent:
                raise SiliconError("this line is indented more than the one above")
            stmt, i = _stmt(lines, i, code, file)
        except SiliconError as e:
            if not e.line:
                e.line, e.text, e.file = no, text.split("\n")[0], file
            raise
        out.append(stmt)
    return out, i


def _body(lines, i, code, file, rest=None):
    """The indented lines under lines[i], or the statement written after the colon."""
    ind, _, no = lines[i]
    if rest:
        return [_simple(Parser(rest), no, code)], i + 1
    if i + 1 >= len(lines) or lines[i + 1][0] <= ind:
        raise SiliconError("expected indented lines under this one")
    return _block(lines, i + 1, lines[i + 1][0], code, file)


def _split_colon(toks):
    """Tokens before and after the header's own colon (the first one outside brackets)."""
    d = 0
    for k, t in enumerate(toks):
        if t[0] == "op":
            d += (t[1] in "([{") - (t[1] in ")]}")
            if t[1] == ":" and d == 0:
                return toks[:k], toks[k + 1:]
    raise SiliconError("expected ':' at the end of this line")


def _stmt(lines, i, code, file):
    ind, text, no = lines[i]
    m = HEAD.match(text)
    kw = m.group(1) if m else None
    if text.startswith("! "):
        return ("shell", text[2:].strip(), no), i + 1
    if kw in ("if", "elif", "else"):
        if kw != "if":
            raise SiliconError(f"'{kw}' without an 'if' above it")
        arms, orelse = [], None
        while i < len(lines) and lines[i][0] == ind:
            k = HEAD.match(lines[i][1])
            k = k.group(1) if k else None
            if k not in ("if", "elif", "else") or (k == "if" and arms):
                break
            head, rest = _split_colon(tokenize(lines[i][1], code, lines[i][2]))
            body, j = _body(lines, i, code, file, rest)
            if k == "else":
                orelse, i = body, j
                break
            arms.append((Parser(head[1:]).whole(), body))
            i = j
        return ("if", arms, orelse, no), i
    if kw == "for" and code:
        head, rest = _split_colon(tokenize(text, code, no))
        k = head.index(("name", "in"))
        targets = [t[1] for t in head[1:k] if t[0] == "name"]
        body, j = _body(lines, i, code, file, rest)
        return ("for", targets, Parser(head[k + 1:]).whole(), body, no), j
    if code or kw is None or (kw in ("isi", "app", "models", "on", "def") and re.match(kw + r"\s*=[^=]", text)):
        if text.startswith("from ") and " import " in text and not code:
            src, names = text[5:].split(" import ", 1)
            names = [n.strip() for n in names.split("#")[0].split(",") if n.strip()]
            return ("import", src.strip(), names, no), i + 1
        return _simple(Parser(tokenize(text, code, no)), no, code), i + 1
    if kw == "def":
        head, rest = _split_colon(tokenize(text, True, no))
        p = Parser(head[2:])
        p.need("(")
        body, j = _body(lines, i, True, file, rest)
        return ("def", head[1][1], _params(p), body, no), j
    if kw == "on":
        head, rest = _split_colon(tokenize(text, True, no))
        body, j = _body(lines, i, True, file, rest)
        return ("on", _event(head[1:]), body, no), j
    if kw == "models":
        body, j = _body(lines, i, False, file)
        return ("models", body, no), j
    if kw == "app":
        body, j = _body(lines, i, False, file)
        return ("app", _no_comment(text)[3:].rstrip(":").strip(), body, no), j
    return _isi(lines, i, file)


def _params(p):
    """(name, default tree or None) pairs, up to the closing bracket."""
    params = []
    while not p.op(")"):
        kind, name = p.take()
        if kind != "name":
            raise SiliconError("expected a parameter name")
        params.append((name, p.expr() if p.op("=") else None))
        if not p.op(","):
            p.need(")")
            break
    return params


def _event(toks):
    words = [t[1] for t in toks if t[0] in ("name", "num")]
    if not toks:
        raise SiliconError("'on' needs an event, like 'on ting.dm.new:'")
    if toks[0] == ("name", "every"):
        return ("every", Parser(toks[1:]).whole())
    if toks[0] == ("name", "schedule"):
        return ("schedule", Parser(toks[1:]).whole())
    path = ".".join(str(w) for w in words)
    if path == "tings":
        return ("tings", "")
    if words[0] == "ting":
        return ("ting", path[5:])
    if words[0] == "isi":
        if len(words) != 3 or words[2] not in ("reply", "failed"):
            raise SiliconError("an isi event is 'isi.<name>.reply' or 'isi.<name>.failed'")
        return ("isi", (words[1], words[2]))
    if path in ("stop", "model_change", "failed"):
        return ("runtime", path)
    raise SiliconError(f"unknown event '{path}'. Events start with 'ting.' or 'isi.', or are stop, "
                       "model_change, failed, every or schedule")


def _no_comment(text):
    q = None
    for k, c in enumerate(text):
        if q:
            q = None if c == q else q
        elif c in "\"'":
            q = c
        elif c == "#":
            return text[:k].rstrip()
    return text.rstrip()


ISI_HEAD = re.compile(r"isi\s+(?:(\w+)\s*=\s*)?([\w:.\-@]+)\s*(\(.*\))?\s*$", re.S)


def _isi(lines, i, file):
    ind, text, no = lines[i]
    head = _no_comment(text)
    colon = head.endswith(":")
    m = ISI_HEAD.match(head[:-1] if colon else head)
    if not m:
        raise SiliconError("an isi line is 'isi name:', 'isi name(...)' or 'isi alias = name(...)'")
    alias, name, parens = m.groups()
    at = no + head.count("\n", 0, max(m.start(3), 0))
    if colon:
        params = _params(Parser(tokenize(parens[1:], False, at))) if parens else None
        body, j = _body(lines, i, False, file)
        return ("isidef", name, params, body, no), j
    args = {}
    if parens:
        p = Parser(tokenize(parens, False, at))
        p.need("(")
        pos, args = p.args()
        if pos:
            raise SiliconError("give an isi's parameters by name, like topic = \"...\"")
    return ("isiuse", alias, name, args, no), i + 1


def _simple(p, no, code):
    if p.word("pass"):
        return ("pass", no)
    if p.word("break"):
        return ("break", no)
    if p.word("continue"):
        return ("continue", no)
    if p.word("return"):
        return ("return", None if p.done() else p.whole(), no)
    if p.word("del"):
        return ("del", p.whole(), no)
    left = p.exprlist()
    if op := p.op("+=", "-="):
        return ("aug", left, op[0], p.whole(), no)
    if p.op("="):
        items, trust = [], {}
        while not p.done():
            if p.peek()[0] == "name" and p.peek()[1] in ("R", "W") and p.peek(1) == ("op", "="):
                key = p.take()[1]
                p.take()
                trust[key] = p.expr()
            else:
                items.append(p.expr())
            if not p.op(","):
                break
        if not p.done() or not items:
            raise SiliconError("a value is missing here" if not items else f"didn't expect {p.peek()[1]!r} here")
        return ("assign", left, items[0] if len(items) == 1 else ("tuple", items), trust, no)
    if not p.done():
        raise SiliconError(f"didn't expect {p.peek()[1]!r} here")
    return ("expr", left, no)
