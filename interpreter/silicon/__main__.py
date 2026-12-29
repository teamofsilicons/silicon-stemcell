"""silicon: check, try and run .silicon files.

  silicon check  FILE                      find mistakes without running anything
  silicon models FILE                      the models this silicon uses, and what each name means here
  silicon models FILE set NAME a,b,c       choose this device's models for a name (reset NAME undoes it)
  silicon setup  FILE                      go through every model name and choose
  silicon test   FILE --ting dm.new by=c:ana message="hi" [--reply isi='{"k": 1}']
                                           run one ting with no models; shows what would be sent
  silicon init   NAME                      make NAME/ with a starting silicon that answers every DM
  silicon connect FILE [--choose]          sign in, pick the model to start on, and keep it running as a service
  silicon run    FILE                      start it, asking nothing: as a service too, unless a supervisor started this
  silicon run    FILE --foreground [--port N] [--fake] [--tings FILE] [--once]
                                           run it here, in this terminal (--port and the rest imply --foreground)
  silicon service install FILE             keep it running: start at login, restart after a crash
  silicon service status|uninstall FILE    how that service is doing, or stop and remove it

  --accounts-backend-url URL, --apps-backend-url URL (connect, run, service install)
                                           use another company's Silicon Accounts or Silicon Apps
"""
import argparse, fcntl, http.server, importlib.resources, json, os, re, stat, sys, threading, time, urllib.request

from .lang import SiliconError
from .omni import FakeOmni, OmniClient, OmniError, ensure_omni
from .runtime import CATEGORIES, Silicon
from . import endpoints, service as svc


def show_issues(issues):
    files = {}
    for level, file, line, msg in issues:
        if file not in files:
            try:
                files[file] = open(file).read().split("\n")
            except OSError:
                files[file] = []
        src = files[file][line - 1].strip() if 0 < line <= len(files[file]) else ""
        print(f"{os.path.relpath(file)}:{line}  {level}: {msg}" + (f"\n    {src}" if src else ""))
    return sum(1 for i in issues if i[0] == "error")


def cmd_check(a):
    rt = Silicon(a.file, dry=True)
    errors = show_issues(rt.check())
    hb = sum(1 for t in rt.timers if t["kind"] == "heartbeat")
    print(f"{rt.id or '(no id)'}  {len(rt.isis)} isis, {len(rt.all_apps())} apps, {len(rt.handlers)} handlers, "
          f"{len(rt.timers) - hb} schedules, {hb} heartbeats" + (f"  — {errors} errors" if errors else "  — ok"))
    return 1 if errors else 0


def model_rows(rt):
    used = {}
    for isi in rt.isis.values():
        for m in isi["model"]:
            used.setdefault(m, []).append(isi["name"])
    rows = []
    for name in list(rt.models) + [m for m in used if m not in rt.models]:
        source = "this device" if name in rt.model_overrides else "the file" if name in rt.models else (
            "omni category" if name in CATEGORIES else "written on the isi")
        rows.append((name, ", ".join(rt.resolve_models([name])), source, ", ".join(used.get(name, [])) or "-"))
    return rows


def cmd_models(a):
    rt = Silicon(a.file, dry=True)
    if a.action in ("set", "reset"):
        names = [r[0] for r in model_rows(rt)]
        if a.name not in names:
            print(f"'{a.name}' is not a model this silicon uses. Names: {', '.join(names) or 'none'}")
            return 1
        if a.action == "set":
            rt.model_overrides[a.name] = [m.strip() for m in a.value.split(",") if m.strip()]
        else:
            rt.model_overrides.pop(a.name, None)
        rt.dry = False
        rt._write("models.json", rt.model_overrides)
    rows = [("name", "runs on, in order", "set by", "used by")] + model_rows(rt)
    widths = [max(len(r[i]) for r in rows) for i in range(4)]
    for r in rows:
        print("  ".join(c.ljust(w) for c, w in zip(r, widths)).rstrip())
    return 0


def cmd_setup(a):
    rt = Silicon(a.file, dry=True)
    try:
        listed = OmniClient(log=lambda line: None).call("_omni/models/list", {})
        targets = [m["spec"] for m in listed]                   # every account/model omni has here
        print("Models omni has on this device:\n  " + "\n  ".join(targets))
    except (OmniError, OSError, AttributeError):
        print("(omni isn't running, so its models can't be listed)")
    print(f"\nOmni categories: {', '.join(CATEGORIES)}\nFor each name: Enter keeps it, or type models separated by commas.\n")
    for name in [r[0] for r in model_rows(rt)]:
        now = ", ".join(rt.resolve_models([name]))
        answer = input(f"{name} [{now}]: ").strip()
        if answer:
            rt.model_overrides[name] = [m.strip() for m in answer.split(",") if m.strip()]
    rt.dry = False
    rt._write("models.json", rt.model_overrides)
    print(f"Saved to {os.path.join(rt.state_dir, 'models.json')}")
    return 0


def parse_ting(words):
    typ, data = words[0], {}
    for w in words[1:]:
        k, _, v = w.partition("=")
        try:
            data[k] = json.loads(v)
        except ValueError:
            data[k] = v
    return {"type": typ, "data": data}


def cmd_test(a):
    replies = dict(r.split("=", 1) for r in a.reply or [])
    omni = FakeOmni(lambda s, text: replies.get(s["isi"], f"(reply from {s['isi']})"))
    import tempfile
    rt = Silicon(a.file, omni=omni, state_dir=a.state or tempfile.mkdtemp(prefix="silicon-test-"),
                 log=lambda line: print(line))
    if show_issues([i for i in rt.check() if i[0] == "error" and "dna file" not in i[3]]):
        return 1
    rt.journal = False                                      # with --state it may be the folder of a running silicon
    rt.app_fakes = {app: (lambda action, *x, **k: {"ok": True}) for app in rt.all_apps()}
    rt.feed([parse_ting(t) for t in a.ting])
    rt.drain()
    return 0


def serve(rt, port):
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            try:
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
            except ValueError:
                return self.answer(400, {"error": "the body is not JSON"})
            if self.path == "/tell":
                done, box = threading.Event(), {}
                rt.q.put(("tell", (body.get("from"), body.get("to"), body.get("message", ""), body.get("session")), box, done))
                done.wait(30)
                return self.answer(200, box.get("result") or {"ok": False, "error": "timed out"})
            rt.feed(body.get("tings") if isinstance(body, dict) and "tings" in body else body)   # Ting's webhook shape
            self.answer(204, None)

        def answer(self, code, data):
            self.send_response(code)
            self.end_headers()
            if data is not None:
                self.wfile.write(json.dumps(data).encode())

        def log_message(self, *args):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
    # Nobody stops the server before the process ends, so it need not look twice a second whether somebody did.
    threading.Thread(target=server.serve_forever, args=(3600,), daemon=True).start()
    return server.server_address[1]


def cmd_init(a):
    """A folder with the smallest useful silicon: every DM goes to one isi, with /model, groups and attachments."""
    name = a.name.split(":")[-1]
    if os.path.exists(name):
        print(f"'{name}' already exists here; nothing was written.")
        return 1

    def copy(folder, out):                                  # package data, so it also works from the one-file build
        os.makedirs(out, exist_ok=True)
        for item in folder.iterdir():
            if item.is_dir():
                copy(item, os.path.join(out, item.name))
            else:
                body = item.read_text().replace("SI_NAME", "SI_" + re.sub(r"\W", "_", name).upper()).replace("NAME", name)
                with open(os.path.join(out, item.name.replace("NAME", name)), "w") as fh:
                    fh.write(body)
    copy(importlib.resources.files("silicon").joinpath("template"), name)
    print(f"Made {name}/{name}.silicon and {name}/prompts/helper.md.\n"
          f"si:{name} needs an account: silicon-accounts silicon create --id si:{name} --custodian <your c:id>\n"
          f"Then: silicon connect {name}/{name}.silicon")
    return 0


def cmd_connect(a):
    """Shows which of the silicon's models this device can run, asks which to start on, then runs it."""
    stamp = lambda line: print(time.strftime("%H:%M:%S"), line, flush=True)
    checked = Silicon(a.file, dry=True)
    if show_issues(checked.check()):                        # the file's mistakes first, before anything is started
        return 1
    endpoints.use(checked.main.env)
    try:
        omni = real_omni(a, stamp)
    except OmniError as e:
        print(e)
        return 1
    rt = Silicon(a.file, omni=omni, state_dir=a.state, log=stamp)
    rt.ask_omni()
    names = [n for n in rt.models if n != "default"]
    for n in names:
        where = [rt.runs_on(m) for m in rt.resolve_models([n])]
        print(f"  {n:10} {', '.join(w for w in where if w) or 'no account in omni can run it yet (omni account create, then omni auth login)'}")
    usable = rt.usable_models()
    if names and not usable:
        print("None of this silicon's models can run here. Sign an account in to omni first.")
        return 1
    if usable and sys.stdin.isatty() and (a.choose or "default" not in rt.model_overrides):
        now = next((n for n in rt.model_overrides.get("default") or rt.models.get("default") or [] if n in usable), usable[0])
        answer = input(f"Start on which model? ({', '.join(usable)}) [{now}]: ").strip() or now
        while answer not in usable:
            answer = input(f"'{answer}' isn't one of them. ({', '.join(usable)}) [{now}]: ").strip() or now
        rt.model_overrides["default"] = [answer]
        os.makedirs(rt.state_dir, exist_ok=True)
        rt._write("models.json", rt.model_overrides)
    return run(rt, a, stamp)


def cmd_run(a):
    stamp = lambda line: print(time.strftime("%H:%M:%S"), line, flush=True)
    checked = Silicon(a.file, dry=True)
    if show_issues(checked.check()):
        return 1
    endpoints.use(checked.main.env)
    try:
        omni = FakeOmni() if a.fake else real_omni(a, stamp)
    except OmniError as e:
        print(e)
        return 1
    return run(Silicon(a.file, omni=omni, state_dir=a.state, log=stamp), a, stamp)


def real_omni(a, stamp):
    if not a.omni:
        ensure_omni(stamp)
    return OmniClient(a.omni, log=stamp)


def summary(rt, port):
    """What someone starting a silicon needs to know, said once."""
    accounts = rt.accounts
    usable, names = rt.usable_models(), [n for n in rt.models if n != "default"]
    lines = [f"{rt.id} is running. Ctrl-C stops it.",
             f"  isis     {', '.join(rt.isis) or 'none'}",
             f"  apps     {', '.join(a + ('' if a in rt.signed_in else ' (not signed in)') for a in rt.all_apps()) or 'none'}"]
    if names:
        start = ", ".join(rt.model_overrides.get("default") or rt.models.get("default") or []) or "the model each isi names"
        lines.append(f"  models   {', '.join(usable) or 'none usable'}; chats start on {start}")
        missing = [n for n in names if n not in usable]
        if missing:
            lines.append(f"           not on this device: {', '.join(missing)}")
    lines.append(f"  omni     {', '.join(accounts)}" if accounts else
                 "  omni     no accounts yet, so no isi can answer. Add one: omni account create main --plugin claude-code"
                 "\n           then: omni auth login main   (plugins: claude-code, codex, antigravity)")
    lines.append(f"  state    {rt.state_dir}")
    lines.append(f"  tings    http://127.0.0.1:{port}/ting" + (f"   and DMs to {rt.id}" if "dm" in rt.signed_in else ""))
    if "stream" in rt.main.env:
        lines.append(f"  stream   {rt.stream_url or ('not started; the log above says why' if rt.app_home else 'not started: the silicon is not signed in (no token)')}")
    if rt.id != "anon" and not rt.signed_in and rt.all_apps():
        lines.append(f"  This silicon is not signed in, so its apps can't act as {rt.id}. " +
                     ("The log above says why." if rt.app_home else
                      "Give it a token: a `token = ! command` line, or $SI_<NAME>_TOKEN."))
    return "\n".join(lines)


def hand_over(rt, a):
    """A silicon someone starts by hand ends up kept by its service. The exit code, or None to run in this process:
    asked to (--foreground, or a run with its own port, state, omni or tings), no supervisor here, started by a
    supervisor already, or a service that would run signed out or did not come up."""
    if a.foreground or a.fake or a.once or a.tings or a.port or a.omni or a.state:
        return None
    if not (svc.supervisor() and svc.silicon_command()) or svc.kept_by(os.getpid(), rt.path):
        return None
    name = rt.id or a.file
    if "token" not in rt.main.env and rt.id not in ("", "anon"):
        print(f"Running here, not as a service: {a.file} has no `token` line, and a service would not see this "
              "terminal's token. Add a `token = ! command` line to have it kept running.")
        return None
    old = svc.running_copy(rt.state_dir)
    by = svc.kept_by(old, rt.path) if old else None
    if by and (by != "ours" or a.cmd == "run"):
        print(f"{name} is already running (pid {old}), " +
              (f"as a service. See it with: silicon service status {a.file}" if by == "ours" else
               f"kept by {by}. Move it to its own service with: silicon service install {a.file}"))
        return 0
    mark = svc.log_mark(rt.path)
    if svc.service("install", rt.path, rt.state_dir):
        print("So it runs here instead.")
        return None
    said = ""
    for _ in range(120):                                    # up to a minute for the service's copy to say it is up
        said = svc.log_since(rt.path, mark)
        if " is running." in said:
            break
        time.sleep(0.5)
    if " is running." in said and not ("token: none" in said and "token" in rt.main.env):
        print(said.strip().replace("Ctrl-C stops it.", f"`silicon service uninstall {a.file}` stops it."))
        return 0
    print(f"The service did not come up as it does here, so it is removed and {name} runs in this terminal. It said:\n"
          + (said.strip() or "(nothing)"))
    svc.service("uninstall", rt.path)
    return None


def run(rt, a, stamp):
    handed = hand_over(rt, a)
    if handed is not None:
        return handed
    os.makedirs(rt.state_dir, exist_ok=True)
    lock_path = os.path.join(rt.state_dir, "run.lock")
    try:
        prev_mtime_ns = os.stat(lock_path).st_mtime_ns
    except OSError:
        prev_mtime_ns = None
    lock = open(lock_path, "a+")   # held until this process ends: one copy per silicon
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        lock.seek(0)
        print(f"{rt.id or a.file} is already running (pid {lock.read().strip() or 'unknown'}), and only one copy can run. "
              f"See it with: silicon service status {a.file}")
        lock.close()
        return 1
    lock.seek(0)
    prev_text = lock.read().strip()
    rt.prev_pid = int(prev_text) if prev_text.isdigit() else None
    rt.prev_lock_mtime_ns = prev_mtime_ns
    lock.seek(0)
    lock.truncate()
    lock.write(str(os.getpid()))
    lock.flush()
    os.fsync(lock.fileno())
    rt.lock_mtime_ns = os.fstat(lock.fileno()).st_mtime_ns
    rt.lock = lock
    rt.open_journal()
    # Our DM cursor counts only if the run right before this one wrote it: 8.1.0 in between read on without it.
    cur = rt._read("dm-cursor.json")
    if cur and rt.prev_pid is not None and cur.get("pid") == rt.prev_pid and cur.get("lock_mtime_ns") == rt.prev_lock_mtime_ns:
        cur["pid"], cur["lock_mtime_ns"] = os.getpid(), rt.lock_mtime_ns
        rt._write("dm-cursor.json", cur)
    port = serve(rt, a.port)
    tell = os.path.join(rt.state_dir, "tell")
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(tell, "w") as f:
        f.write(f"#!/bin/sh\nPYTHONPATH='{root}' exec '{sys.executable}' -m silicon tell http://127.0.0.1:{port} \"$@\"\n")
    os.chmod(tell, os.stat(tell).st_mode | stat.S_IXUSR)
    rt.tell_cmd = tell
    if not a.fake:
        threading.Thread(target=svc.keep_updater, args=(rt.log,), daemon=True).start()   # never delays the start
    rt.start()
    rt.recover()
    print(summary(rt, port), flush=True)
    if a.tings:
        with open(a.tings) as f:
            rt.feed(json.load(f))
    if a.once:
        rt.drain(timeout=a.wait)
        rt.close_journal()
        return 0
    try:
        rt.run_forever()
    except KeyboardInterrupt:
        rt.q.put(("stop",))
        rt.run_forever()
    finally:
        rt.close_journal()
    return 0


def cmd_service(a):
    file, state = os.path.abspath(a.file), None
    if a.action == "install":
        rt = Silicon(file, dry=True)
        home = rt.main.env.get("home")                      # a dry load keeps state beside the file; a run under `home`
        state = os.path.join(str(home) if home else rt.main.dir, ".silicon", re.sub(r"[^\w.-]", "_", rt.id or "anon"))
        if show_issues(rt.check()):                         # a file with mistakes would only restart forever
            return 1
        if "token" not in rt.main.env and rt.id not in ("", "anon"):
            var = "SI_" + re.sub(r"\W", "_", rt.id.split(":")[-1]).upper() + "_TOKEN"
            print(f"Note: this file has no `token` line, and a service does not see this terminal's ${var}. "
                  "Add a `token = ! command` line, or the silicon runs signed out.")
    return svc.service(a.action, file, state)


def cmd_tell(a):
    body = json.dumps({"from": a.frm, "to": a.to, "message": a.message, "session": a.session}).encode()
    with urllib.request.urlopen(urllib.request.Request(a.url + "/tell", body), timeout=40) as r:
        out = json.load(r)
    print("sent" if out.get("ok") else f"not sent: {out.get('error')}")
    return 0 if out.get("ok") else 1


def main(argv=None):
    p = argparse.ArgumentParser(prog="silicon", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    backends = argparse.ArgumentParser(add_help=False, argument_default=argparse.SUPPRESS)
    for setting in endpoints.SETTINGS:
        backends.add_argument("--" + setting.replace("_", "-"), metavar="URL")
        p.add_argument("--" + setting.replace("_", "-"), metavar="URL", default=argparse.SUPPRESS)
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("check").add_argument("file")
    m = sub.add_parser("models")
    m.add_argument("file")
    m.add_argument("action", nargs="?", choices=["set", "reset"])
    m.add_argument("name", nargs="?")
    m.add_argument("value", nargs="?", default="")
    sub.add_parser("setup").add_argument("file")
    t = sub.add_parser("test")
    t.add_argument("file")
    t.add_argument("--ting", nargs="+", action="append", required=True)
    t.add_argument("--reply", action="append")
    t.add_argument("--state")
    sub.add_parser("init").add_argument("name")
    c = sub.add_parser("connect", parents=[backends])
    c.add_argument("file")
    c.add_argument("--port", type=int, default=0)
    c.add_argument("--omni")
    c.add_argument("--state")
    c.add_argument("--choose", action="store_true")
    c.add_argument("--foreground", action="store_true")
    c.set_defaults(tings=None, once=False, wait=0, fake=False)
    r = sub.add_parser("run", parents=[backends])
    r.add_argument("file")
    r.add_argument("--port", type=int, default=0)
    r.add_argument("--fake", action="store_true")
    r.add_argument("--foreground", action="store_true")
    r.add_argument("--omni")
    r.add_argument("--state")
    r.add_argument("--tings")
    r.add_argument("--once", action="store_true")
    r.add_argument("--wait", type=float, default=60)
    sv = sub.add_parser("service", parents=[backends])
    sv.add_argument("action", choices=["install", "uninstall", "status"])
    sv.add_argument("file")
    tl = sub.add_parser("tell")
    tl.add_argument("url")
    tl.add_argument("frm")
    tl.add_argument("to")
    tl.add_argument("message")
    tl.add_argument("session", nargs="?")
    a = p.parse_args(argv)
    try:
        endpoints.flags(a)
        return {"check": cmd_check, "models": cmd_models, "setup": cmd_setup, "init": cmd_init, "connect": cmd_connect, "test": cmd_test, "run": cmd_run,
                "service": cmd_service, "tell": cmd_tell}[a.cmd](a)
    except (SiliconError, OmniError) as e:
        print(e)
        return 1


if __name__ == "__main__":
    sys.exit(main())
