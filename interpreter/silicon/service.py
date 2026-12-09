"""silicon service install|uninstall|status FILE: keep one .silicon file running with no terminal.

One launchd agent (macOS) or systemd user unit (Linux) per file, running `silicon run FILE`: started at login
(at boot on Linux with linger) and again after a crash. No token is written here; the run reads it as it always does.
"""
import getpass, hashlib, os, plistlib, re, shutil, subprocess, sys, time

LABEL, UNIT = "com.teamofsilicons.silicon", "silicon"       # src/service.rs uses these for the silicon.yaml interpreter
# What a supervisor does not pass on and the run reads: where things are. Never a token.
CARRIED = ("PATH", "OMNI_HOME", "SILICON_HOME", "SILICON_REGISTRY")


def name_for(file):
    """From the path alone: two desk.silicon files never share a service, and uninstall works on a file that is gone."""
    stem = re.sub(r"[^\w-]", "-", os.path.splitext(os.path.basename(file))[0])
    return f"{stem}-{hashlib.sha1(file.encode()).hexdigest()[:8]}"


def silicon_command():
    """The `silicon` an update does not move: <prefix>/bin/silicon of a managed install (managed_prefix in src/update.rs)."""
    try:
        with open(os.path.join(os.path.dirname(os.path.dirname(os.path.realpath(sys.argv[0]))), "PREFIX")) as f:
            return os.path.join(f.read().strip(), "bin", "silicon")
    except OSError:
        beside = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "silicon")
        return beside if os.path.isfile(beside) else shutil.which("silicon")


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
            "Documentation=https://docs.teamofsilicons.com\n"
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


def service(action, file):
    """`file` is absolute. install expects a file that already passed `silicon check`."""
    mac, home, name = sys.platform == "darwin", os.path.expanduser("~"), name_for(file)
    if not mac and not shutil.which("systemctl"):
        print(f"silicon service needs launchd (macOS) or systemd (Linux). Here, have your supervisor run: silicon run {file}")
        return 1
    if mac:
        unit, target = f"{LABEL}.{name}", f"gui/{os.getuid()}/{LABEL}.{name}"
        path = os.path.join(home, "Library", "LaunchAgents", unit + ".plist")
        # shortcut: launchd appends to this file forever; rotate it (newsyslog) if a silicon logs enough to matter
        log = os.path.join(home, "Library", "Logs", f"silicon-{name}.log")
        logs = log
    else:
        unit = f"{UNIT}-{name}.service"
        path = os.path.join(home, ".config", "systemd", "user", unit)   # where the user manager looks, whatever XDG says
        logs = f"journalctl --user -u {unit}"

    def ctl(*args):
        return subprocess.run(["launchctl" if mac else "systemctl", *([] if mac else ["--user"]), *args],
                              capture_output=True, text=True)

    if action == "install":
        exe = silicon_command()
        if not exe:
            print("The silicon command is not on PATH, so there is nothing for a service to run.")
            return 1
        argv, cwd = [exe, "run", file], os.path.dirname(file)
        env = {"PATH": os.defpath, **{k: os.environ[k] for k in CARRIED if os.environ.get(k)}}
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(render_plist(name, argv, cwd, env, log) if mac else render_unit(argv, cwd, env))
        if mac:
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
        if not mac and subprocess.run(["loginctl", "show-user", getpass.getuser(), "-p", "Linger", "--value"],
                                      capture_output=True, text=True).stdout.strip() != "yes":
            print(f"  To start at boot, not only when you log in, run once: sudo loginctl enable-linger {getpass.getuser()}")
        return 0
    if not os.path.exists(path):
        print(f"No service is installed for {file}.")
        return 0 if action == "uninstall" else 1
    if action == "uninstall":
        ctl("bootout", target) if mac else ctl("disable", "--now", unit)
        os.remove(path)
        if not mac:
            ctl("daemon-reload")
        print(f"Removed {path}. {file} no longer starts on its own.")
        return 0
    done = ctl("print", target) if mac else ctl("status", unit, "--no-pager")
    print(f"service  {path}\nlog      {logs}")
    if mac:                                                 # launchctl print says far more than anyone asked
        shown = [line.strip() for line in done.stdout.splitlines() if re.match(r"\t(state|pid|last exit code|runs) = ", line)]
        print("\n".join(shown) if done.returncode == 0 else "not loaded: run `silicon service install` again")
        return done.returncode and 1
    print(done.stdout.strip() or done.stderr.strip())
    return done.returncode and 1
