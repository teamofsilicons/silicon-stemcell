"""Talking to omni. OmniClient speaks ACP (JSON-RPC lines) to the daemon's socket; FakeOmni stands in
for it in tests and `silicon test`. Both have the same six methods."""
import base64, json, mimetypes, os, shutil, socket, subprocess, threading, time

from .endpoints import page


class OmniError(Exception):
    pass


def omni_socket():
    home = os.environ.get("OMNI_HOME") or os.path.expanduser("~/.omni")
    return os.path.join(home, "omni.sock")


def _apps_bin():
    return os.path.join(os.environ.get("SILICON_HOME") or os.path.expanduser("~"), ".apps", "bin")


def find_omni():
    """The omni command, if it is omni 2 or later (the one with `omni daemon`). Silicon Apps' copy comes first."""
    for exe in (os.path.join(_apps_bin(), "omni"), shutil.which("omni")):
        if exe and os.path.exists(exe) and subprocess.run([exe, "daemon", "--help"], capture_output=True).returncode == 0:
            return exe
    return None


def _listening(path):
    probe = socket.socket(socket.AF_UNIX)
    try:
        probe.connect(path)
        return True
    except OSError:
        return False
    finally:
        probe.close()


def ensure_omni(log):
    """Omni is required, like Python. Missing: Silicon Apps installs it. Not running: its daemon is started."""
    path = omni_socket()
    if _listening(path):
        return
    exe = find_omni()
    if not exe:
        apps = next((x for x in (os.path.join(_apps_bin(), "silicon-apps"), shutil.which("silicon-apps")) if x and os.path.exists(x)), None)
        if not apps:
            raise OmniError("Omni is not installed, and Silicon Apps is not here to install it. Install Silicon Apps "
                            f"with: curl -fsSL {page('apps')}/install.sh | sh")
        log("[start] omni 2 is not installed; installing it with Silicon Apps")
        done = subprocess.run([apps, "install", "omni", "--yes"], capture_output=True, text=True)
        exe = find_omni()
        if not exe:
            raise OmniError("Silicon Apps could not install omni 2 for this device: "
                            + ((done.stderr or done.stdout).strip().splitlines() or ["it gave no reason"])[-1])
    os.makedirs(os.path.dirname(path), exist_ok=True)
    log(f"[start] starting the omni daemon ({exe} daemon); its log is {os.path.dirname(path)}/daemon.log")
    with open(os.path.join(os.path.dirname(path), "daemon.log"), "a") as out:
        subprocess.Popen([exe, "daemon"], stdout=out, stderr=out, stdin=subprocess.DEVNULL, start_new_session=True)
    for _ in range(60):
        if _listening(path):
            return
        time.sleep(0.25)
    raise OmniError(f"the omni daemon did not start; see {os.path.dirname(path)}/daemon.log")


class OmniClient:
    on_event = None       # on_event(session_id, event): everything a turn does, for a live view (apps.start_stream)
    alive = False         # False once the daemon goes away; the runtime then calls reconnect() before the next turn

    def __init__(self, path=None, log=print):
        self.log, self.path = log, path
        self.lock, self.next_id = threading.Lock(), 0
        self.waiting = {}     # request id -> callback(result, error)
        self.text = {}        # session id -> reply text of the turn so far
        self._connect()

    def _connect(self):
        path = self.path or omni_socket()
        sock = socket.socket(socket.AF_UNIX)
        try:
            sock.connect(path)
        except OSError as e:
            sock.close()
            raise OmniError(f"can't reach omni at {path}: {e}. Start it with 'omni daemon'.")
        self.sock, self.file = sock, sock.makefile("r", encoding="utf-8")
        threading.Thread(target=self._read, args=(self.file,), daemon=True).start()
        self.alive = True
        try:
            self.call("initialize", {"protocolVersion": 1, "clientCapabilities": {},
                                     "clientInfo": {"name": "silicon", "version": "0"}})
        except OmniError:
            self.alive = False
            raise

    def reconnect(self):
        """The daemon went away (omni was updated, or it died): start the installed one if none is running, and
        connect to it. Omni keeps sessions on disk, so the same session ids carry on."""
        self.file.close()
        self.sock.close()
        if not self.path:                                 # a socket named with --omni is somebody else's to start
            ensure_omni(self.log)
        self._connect()

    def _write(self, msg):
        with self.lock:
            self.sock.sendall((json.dumps(msg) + "\n").encode())

    def _request(self, method, params, callback):
        with self.lock:
            if not self.alive:                            # nobody would answer, and the turn would wait forever
                raise OmniError("omni closed the connection")
            self.next_id += 1
            rid = self.next_id
            self.waiting[rid] = callback
        self._write({"jsonrpc": "2.0", "id": rid, "method": method, "params": params})

    def call(self, method, params, timeout=60):
        """Send a request and wait for its answer."""
        done, box = threading.Event(), {}
        self._request(method, params, lambda result, error: (box.update(r=result, e=error), done.set()))
        if not done.wait(timeout):
            raise OmniError(f"omni didn't answer {method} in {timeout}s")
        if box["e"]:
            raise OmniError(box["e"].get("message", str(box["e"])))
        return box["r"]

    def _read(self, file):
        try:
            for line in file:
                try:
                    msg = json.loads(line)
                except ValueError:
                    continue
                if "method" in msg:
                    self._incoming(msg)
                elif callback := self.waiting.pop(msg.get("id"), None):
                    callback(msg.get("result"), msg.get("error"))
        except (OSError, ValueError):                     # reset, or closed under us: the daemon went away too
            pass
        finally:
            with self.lock:                               # marked dead before any turn hears, so the runtime reconnects first
                self.alive = False
                waiting, self.waiting = self.waiting, {}
            for callback in waiting.values():
                callback(None, {"message": "omni closed the connection"})

    def _emit(self, sid, event):
        if self.on_event:
            try:
                self.on_event(sid, event)
            except Exception:                              # a live view never breaks a turn
                pass

    def _incoming(self, msg):
        p = msg.get("params") or {}
        if msg["method"] == "session/update":
            update = p.get("update") or {}
            kind = update.get("sessionUpdate")
            self._emit(p.get("sessionId"), update)
            if kind == "agent_message_chunk":
                self.text[p["sessionId"]] = self.text.get(p["sessionId"], "") + (update.get("content") or {}).get("text", "")
            elif kind == "tool_call":
                self.log(f"[tool] {p.get('sessionId', '')[:8]} {update.get('title', '')}")
        elif msg["method"] == "session/request_permission" and "id" in msg:
            # approval lives in the isi's prompt (guide §13), so the interpreter always allows
            allow = next((o for o in p.get("options", []) if o.get("kind", "").startswith("allow")), None)
            outcome = {"outcome": "selected", "optionId": allow["optionId"]} if allow else {"outcome": "cancelled"}
            self._write({"jsonrpc": "2.0", "id": msg["id"], "result": {"outcome": outcome}})

    # ---- the six methods ----

    def new_session(self, title, system_prompt, models, cwd, options=None):
        meta = {"title": title, "models": models, **(options or {})}
        if models:
            meta["model"], meta["fallbackTargets"] = models[0], models[1:]
        result = self.call("session/new", {"cwd": cwd, "mcpServers": [], "systemPrompt": system_prompt,
                                           "_meta": {"omni": meta}})
        return result["sessionId"]

    def prompt(self, sid, text, files, done):
        """Start a turn. done(text, stop_reason, error) is called when it ends."""
        self.text[sid] = ""
        blocks = [{"type": "text", "text": text}] + [_file_block(f) for f in files or []]
        self._emit(sid, {"sessionUpdate": "prompt", "text": text, "files": [str(f) for f in files or []]})

        def finished(result, error):
            reply = self.text.pop(sid, "")
            stop, why = ("error", error.get("message", str(error))) if error else (result.get("stopReason", "end_turn"), None)
            self._emit(sid, {"sessionUpdate": "turn_end", "stopReason": stop, "error": why})
            done(reply, stop, why)
        self._request("session/prompt", {"sessionId": sid, "prompt": blocks}, finished)

    def inject(self, sid, text):
        self._emit(sid, {"sessionUpdate": "inject", "text": text})
        self._request("_omni/session/inject", {"sessionId": sid, "prompt": [{"type": "text", "text": text}]},
                      lambda result, error: None)

    def cancel(self, sid):
        self._emit(sid, {"sessionUpdate": "cancel"})
        self._write({"jsonrpc": "2.0", "method": "session/cancel", "params": {"sessionId": sid}})

    def set_models(self, sid, models):
        self.call("session/set_config_option", {"sessionId": sid, "configId": "model", "value": models[0]})
        self.call("session/set_config_option", {"sessionId": sid, "configId": "fallback_targets",
                                                "value": json.dumps(models[1:])})

    def fork(self, sid, title=None):
        return self.call("_omni/sessions/fork", {"sessionId": sid, "title": title})["sessionId"]


def _file_block(path):
    mime = mimetypes.guess_type(str(path))[0] or "application/octet-stream"
    if mime.startswith("image/"):
        with open(path, "rb") as f:
            return {"type": "image", "mimeType": mime, "data": base64.b64encode(f.read()).decode()}
    return {"type": "resource_link", "uri": "file://" + os.path.abspath(str(path)), "name": os.path.basename(str(path)),
            "mimeType": mime}


class FakeOmni:
    """No models. `reply(session, text)` returns the isi's reply text, or None to leave the run going
    (finish it later with `finish`). Raise OmniError from it to make the run fail."""

    on_event = None

    def __init__(self, reply=None):
        self.reply = reply or (lambda session, text: f"(no model) got: {text}")
        self.sessions, self.calls, self.running = {}, [], {}

    def new_session(self, title, system_prompt, models, cwd, options=None):
        sid = f"fake-{len(self.sessions) + 1}"
        self.sessions[sid] = {"id": sid, "title": title, "system_prompt": system_prompt, "models": models,
                              "isi": title.split(":")[0], "history": []}
        self.calls.append(("new", title, models))
        return sid

    def _session(self, sid):
        return self.sessions.setdefault(sid, {"id": sid, "title": sid, "system_prompt": "", "models": [],
                                             "isi": sid.split(":")[0], "history": []})

    def prompt(self, sid, text, files, done):
        s = self._session(sid)
        s["history"].append(text)
        self.calls.append(("prompt", s["title"], text))
        try:
            out = self.reply(s, text)
        except OmniError as e:
            return done("", "error", str(e))
        if out is None:
            self.running[sid] = done
        else:
            done(out, "end_turn", None)

    def finish(self, sid, text, stop="end_turn"):
        self.running.pop(sid)(text, stop, None)

    def inject(self, sid, text):
        self.calls.append(("inject", self._session(sid)["title"], text))

    def cancel(self, sid):
        self.calls.append(("cancel", self._session(sid)["title"]))
        if sid in self.running:
            self.finish(sid, "", "cancelled")

    def set_models(self, sid, models):
        self.calls.append(("models", self._session(sid)["title"], models))

    def fork(self, sid, title=None):
        new = f"fake-{len(self.sessions) + 1}"
        self.sessions[new] = dict(self._session(sid), id=new, title=title or self._session(sid)["title"],
                                  history=list(self._session(sid)["history"]))
        return new
