"""silicon service install|uninstall|status FILE: keep one .silicon file running with no terminal.

One launchd agent (macOS) or systemd user unit (Linux) per file, running `silicon run FILE`: started at login
(at boot on Linux with linger) and again after a crash. No token is written here; the run reads it as it always does.
Starting a silicon by hand installs this too (hand_over in __main__), and only one copy of a silicon runs (run.lock).
"""
import fcntl, getpass, hashlib, os, plistlib, re, shutil, signal, subprocess, sys, time

from . import endpoints

MAC = sys.platform == "darwin"

LABEL, UNIT = "com.teamofsilicons.silicon", "silicon"       # src/service.rs uses these for the silicon.yaml interpreter
# What a supervisor does not pass on and the run reads: where things are, and whether updates are off. Never a token.
CARRIED = ("PATH", "OMNI_HOME", "SILICON_HOME", "SILICON_REGISTRY", "SILICON_APPS_NO_DAEMON",
           "SILICON_RETRY_INTERRUPTED", "SILICON_EXPRESSION_TIMEOUT_SECS", "SILICON_SETUP_TIMEOUT_SECS")


def name_for(file):
    """From the path alone: two desk.silicon files never share a service, and uninstall works on a file that is gone."""
    stem = re.sub(r"[^\w-]", "-", os.path.splitext(os.path.basename(file))[0])
    return f"{stem}-{hashlib.sha1(file.encode()).hexdigest()[:8]}"


def silicon_command():
    """The `silicon` an update does not move: <prefix>/bin/silicon of a managed install (managed_prefix in src/update.rs)."""
    try:
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(sys.argv[0]))), "PREFIX")) as f:
            return os.path.join(f.read().strip(), "bin", "silicon")
    except OSError:                                         # never another install's silicon from PATH: it may be older
        beside = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "silicon")
        return beside if os.path.isfile(beside) else None


def keep_updater(log, wait=30):
    """Silicon Apps's updater installs every new version, and nothing brings it back after the computer restarts, so
    every start of a silicon does. keep_updater in src/update.rs does the work, for silicon.yaml too. Told once, when
    the second try fails as well: right after login the network can be missing, or another silicon is on it already."""
    exe = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "silicon")
    if not os.path.isfile(exe):                             # run from source: nothing updates it
        return
    failed = 0
    while True:
        done = subprocess.run([exe, "service", "updater"], stdin=subprocess.DEVNULL, capture_output=True, text=True)
        failed += done.returncode != 0
        if not done.returncode or failed == 2:
            for line in done.stderr.splitlines():
                log(line, kind="warning" if done.returncode else "start")
        if not done.returncode:
            return
        time.sleep(wait)
        wait = min(wait * 2, 3600)


def render_plist(name, argv, cwd, env, log):
    return plistlib.dumps({
        "Label": f"{LABEL}.{name}", "ProgramArguments": argv, "WorkingDirectory": cwd,
        "EnvironmentVariables": env,                        # launchd's own PATH finds neither python3 nor omni
        "RunAtLoad": True, "KeepAlive": {"SuccessfulExit": False}, "ThrottleInterval": 30, "ExitTimeOut": 90,
        "StandardOutPath": log, "StandardErrorPath": log}).decode()


def word(value, command=False):
    """One unit-file word, as systemd_word in src/service.rs: specifiers escaped, quoted when it has to be."""
    value = value.replace("%", "%%")
    if command:
        value = value.replace("$", "$$")
    if re.search(r"[\s\"'\\;]", value):
        return '"' + value.replace("\\", "\\\\").replace('"', '\\"') + '"'
    return value


def render_unit(argv, cwd, env):
    file = argv[-1].replace("%", "%%")
    return ("# Written by `silicon service install`; `silicon service uninstall FILE` removes it.\n"
            "[Unit]\n"
            f"Description=Silicon {file}\n"
            f"Documentation={endpoints.page('docs')}\n"
            "StartLimitIntervalSec=0\n"
            "\n"
            "[Service]\n"
            "Type=simple\n"
            f"ExecStart={' '.join(word(a, True) for a in argv)}\n"
            f"WorkingDirectory={cwd.replace('%', '%%')}\n"
            + "".join(f"Environment={word(k + '=' + v)}\n" for k, v in env.items()) +
            "Restart=on-failure\n"
            "RestartSec=10\n"
            "KillMode=mixed\n"
            "TimeoutStopSec=90\n"
            "\n"
            "[Install]\n"
            "WantedBy=default.target\n")


def unit_of(file):
    """(name, file, log) of this silicon's service: the launchd label and plist, or the systemd user unit."""
    home, name = os.path.expanduser("~"), name_for(file)
    if MAC:
        # shortcut: launchd appends to this log forever; rotate it (newsyslog) if a silicon logs enough to matter
        return (f"{LABEL}.{name}", os.path.join(home, "Library", "LaunchAgents", f"{LABEL}.{name}.plist"),
                os.path.join(home, "Library", "Logs", f"silicon-{name}.log"))
    unit = f"{UNIT}-{name}.service"                         # under ~/.config: where the user manager looks, whatever XDG says
    return unit, os.path.join(home, ".config", "systemd", "user", unit), f"journalctl --user -u {unit}"


def ctl(*args):
    env, bus = None, f"/run/user/{os.getuid()}"             # a shell from sudo, cron or SSM lacks the way to the user manager
    if not MAC and not os.environ.get("XDG_RUNTIME_DIR") and os.path.isdir(bus):
        env = {**os.environ, "XDG_RUNTIME_DIR": bus}
    return subprocess.run(["launchctl", *args] if MAC else ["systemctl", "--user", *args], capture_output=True, text=True, env=env)


def supervisor():
    """Whether something here can keep a service: launchd, or a systemd user manager that answers."""
    return MAC or bool(shutil.which("systemctl")) and ctl("show-environment").returncode == 0


def alive(pid):
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def running_copy(state_dir):
    """The pid of the copy that holds this silicon's run.lock (taken by run in __main__), or None when none runs."""
    try:
        with open(os.path.join(state_dir, "run.lock"), "r+") as f:
            try:
                fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return None
            except OSError:
                return int(f.read().strip() or 0) or None
    except (OSError, ValueError):
        return None


def kept_by(pid, file):
    """Who keeps `pid` running: "ours" (this file's service), another supervisor's name, or None (started by hand)."""
    unit = unit_of(file)[0]
    if MAC:
        if re.search(rf"^\tpid = {pid}$", ctl("print", f"gui/{os.getuid()}/{unit}").stdout, re.M):
            return "ours"
        # shortcut: a job of another launch agent and a nohup'd orphan look the same; both are left alone
        parent = subprocess.run(["ps", "-o", "ppid=", "-p", str(pid)], capture_output=True, text=True).stdout.strip()
        return "launchd" if parent == "1" else None
    try:
        with open(f"/proc/{pid}/cgroup") as f:
            group = f.read().strip().splitlines()[-1].split(":", 2)[2]
    except (OSError, IndexError):
        return None
    found, user = os.path.basename(group), "/user@" in os.path.dirname(group)
    if not found.endswith(".service"):
        return None
    show = ("show", found, "-p", "MainPID", "--value")
    main = (ctl(*show) if user else subprocess.run(["systemctl", *show], capture_output=True, text=True)).stdout.strip()
    if main != str(pid):
        return None                                         # a stray process in that unit's group, not what the unit runs
    return ("ours" if found == unit else found) if user else f"the system unit {found}"


def log_mark(file):
    """Where the service's log ends now, for log_since."""
    log = unit_of(file)[2]
    return (os.path.getsize(log) if os.path.exists(log) else 0) if MAC else time.time()


def log_since(file, mark):
    unit, _, log = unit_of(file)
    if not MAC:
        return subprocess.run(["journalctl", "--user", "-u", unit, "--since", f"@{int(mark)}", "-o", "cat", "--no-pager"],
                              capture_output=True, text=True).stdout
    try:
        with open(log) as f:
            f.seek(mark)
            return f.read()
    except OSError:
        return ""


def service(action, file, state_dir=None):
    """`file` is absolute. install expects a file that passed `silicon check`, and `state_dir` to find a running copy."""
    unit, path, logs = unit_of(file)
    log = logs                                              # on macOS the log is a file
    target = f"gui/{os.getuid()}/{unit}"
    if not supervisor():
        print("silicon service needs launchd (macOS) or a systemd user manager (Linux), and none answers here. "
              f"Have your own supervisor run: silicon run {file}")
        return 1
    if action == "install":
        exe = silicon_command()
        if not exe:
            print("This silicon was not put here by Silicon's installer or Silicon Apps, so there is no command for a service to run.")
            return 1
        old = running_copy(state_dir) if state_dir else None
        by = kept_by(old, file) if old else None
        if by and by.startswith("the system unit"):
            print(f"{file} is running as {by} (pid {old}), which this command cannot stop. Disable that unit "
                  "(sudo systemctl disable --now), then run this again.")
            return 1
        argv, cwd = [exe, "run", file], os.path.dirname(file)
        env = {"PATH": os.defpath, **{k: os.environ[k] for k in CARRIED if os.environ.get(k)}, **endpoints.carried()}
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(render_plist(name_for(file), argv, cwd, env, log) if MAC else render_unit(argv, cwd, env))
        if MAC:
            os.makedirs(os.path.dirname(log), exist_ok=True)
            ctl("bootout", target)                          # an earlier install of this file; "not loaded" is fine
            for _ in range(10):                             # launchd may still be removing the earlier one
                done = ctl("bootstrap", f"gui/{os.getuid()}", path)
                if done.returncode == 0:
                    break
                time.sleep(1)
        else:
            for args in (["daemon-reload"], ["enable", unit], ["restart", unit]):
                done = ctl(*args)
                if done.returncode:
                    break
        if done.returncode:
            print(f"Wrote {path}, but it did not start: {(done.stderr or done.stdout).strip()}")
            return 1
        print(f"{file} now runs as a service: it starts at login and again after a crash.\n"
              f"  service  {path}\n  log      {logs}\n  remove   silicon service uninstall {file}")
        if not MAC and subprocess.run(["loginctl", "show-user", getpass.getuser(), "-p", "Linger", "--value"],
                                      capture_output=True, text=True).stdout.strip() != "yes":
            print(f"  To start at boot, not only when you log in, run once: sudo loginctl enable-linger {getpass.getuser()}")
        if old and by != "ours" and alive(old):
            print(f"Stopping the copy that was already running (pid {old}" + (f", kept by {by}" if by else "") + "); the service "
                  "takes over." + (" If a launch agent of yours starts it again, remove that agent." if by == "launchd" else ""),
                  flush=True)
            # Last of all: when a silicon moves itself, this command is part of what stops here.
            if by and by.endswith(".service"):
                ctl("disable", "--now", by)
            else:
                os.kill(old, signal.SIGTERM)
            for _ in range(40):
                if not alive(old):
                    break
                time.sleep(0.25)
            ctl("kickstart", target) if MAC else ctl("start", unit)             # now, not at its next retry
        return 0
    if not os.path.exists(path):
        print(f"No service is installed for {file}.")
        return 0 if action == "uninstall" else 1
    if action == "uninstall":
        ctl("bootout", target) if MAC else ctl("disable", "--now", unit)
        os.remove(path)
        if not MAC:
            ctl("daemon-reload")
        print(f"Removed {path}. {file} no longer starts on its own.")
        return 0
    done = ctl("print", target) if MAC else ctl("status", unit, "--no-pager")
    print(f"service  {path}\nlog      {logs}")
    if MAC:                                                 # launchctl print says far more than anyone asked
        shown = [line.strip() for line in done.stdout.splitlines() if re.match(r"\t(state|pid|last exit code|runs) = ", line)]
        print("\n".join(shown) if done.returncode == 0 else "not loaded: run `silicon service install` again")
        return done.returncode and 1
    print(done.stdout.strip() or done.stderr.strip())
    return done.returncode and 1
