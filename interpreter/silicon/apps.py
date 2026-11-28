"""Signs the silicon in to Silicon Accounts and its apps, and turns DM's inbox into tings.

Draft: until apps publish a manifest, an app is a command on PATH that takes `login --slt-stdin`,
`login status --json` and keeps its sign-in under $SILICON_HOME. Only dm's incoming messages are read.
"""
import atexit, json, os, shutil, subprocess, threading

ACCOUNTS = shutil.which("silicon-accounts") or os.path.expanduser("~/.apps/bin/silicon-accounts")


def _run(cmd, home, stdin=None):
    p = subprocess.run(cmd, input=stdin, capture_output=True, text=True, timeout=60,
                       env={**os.environ, "SILICON_HOME": home})
    try:
        data = json.loads(p.stdout)
    except ValueError:
        data = {}
    return p.returncode == 0, data if isinstance(data, dict) else {}, p.stdout.strip()


def _why(data):
    return (data.get("error") or {}).get("message") or "it gave no reason"


def connect(rt, token):
    """Returns the apps that are signed in. The token (STK) goes in on stdin, never in arguments or logs."""
    home = os.path.join(rt.state_dir, "home")
    os.makedirs(home, mode=0o700, exist_ok=True)
    accounts = [ACCOUNTS, "--home", home]
    ok, me, _ = _run(accounts + ["login", "status", "--json"], home)
    if not (me.get("authenticated") and me.get("id") == rt.id):
        ok, me, _ = _run(accounts + ["login", "--silicon", rt.id, "--stk-stdin", "--json", "--quiet", "--force"], home, token + "\n")
        if not ok:
            rt.log(f"could not sign in to Silicon Accounts as {rt.id}: {_why(me)}", kind="error")
            return []
    rt.app_home, signed_in = home, []
    for app in rt.all_apps():
        exe = shutil.which(app)
        if not exe:
            rt.log(f"app '{app}' is not installed on this device", kind="warning")
            continue
        ok, status, _ = _run([exe, "login", "status", "--json"], home)
        if not (status.get("authenticated") and status.get("id") == rt.id):
            ok, _, slt = _run(accounts + ["login", "--app", app, "--quiet"], home)
            ok, status, _ = _run([exe, "login", "--slt-stdin", "--json"], home, slt + "\n") if ok else (False, {}, "")
            if not ok:
                rt.log(f"could not sign in to {app}: {_why(status)}", kind="warning")
                continue
        signed_in.append(app)
        if app == "dm":
            threading.Thread(target=watch_dm, args=(rt, exe, home, status.get("uuid")), daemon=True).start()
    rt.log(f"signed in as {rt.id}; apps: {', '.join(signed_in) or 'none'}", kind="start")
    return signed_in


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


def watch_dm(rt, exe, home, me):
    p = subprocess.Popen([exe, "inbox", "--watch", "--mark-delivered", "--json"], stdout=subprocess.PIPE, text=True,
                         stderr=subprocess.DEVNULL, env={**os.environ, "SILICON_HOME": home})
    rt.children.append(p)
    atexit.register(p.terminate)                            # the inbox must not outlive the silicon
    seen = set()
    for raw in p.stdout:
        try:
            ting = dm_ting(json.loads(raw), me)
        except ValueError:
            continue
        if ting and ting["id"] not in seen:                 # the feed is at-least-once
            seen.add(ting["id"])
            rt.feed([ting])
    rt.log("dm inbox stopped; restart the silicon to receive again", kind="error")
