"""Crash durability, recovery, file syncing and cursor safety for the .silicon interpreter."""
import json, os, random, signal, socket, subprocess, sys, tempfile, textwrap, threading, time, unittest, unittest.mock, urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from silicon.omni import FakeOmni, OmniError
from silicon.runtime import Silicon


def dm(by, message, **more):
    return {"type": "dm.msg.received", "data": {"from": by, "message": message, **more}}


class MockOmniServer:
    """Stand-in Omni daemon on a Unix socket: keeps sessions and events across client deaths,
    lets a test pause turns in flight, finish them detached, or drop them mid-turn."""

    def __init__(self, hold_on=()):
        self.dir = tempfile.mkdtemp(prefix="so-", dir="/tmp")
        self.path = os.path.join(self.dir, "o.sock")
        self.lock = threading.Lock()
        self.hold_on = set(hold_on)
        self.sessions = {}          # sid -> {"title", "busy", "events", "turn", "gate", "reply_fn"}
        self.prompts = []           # [(sid, text)]
        self.inspects = []          # [sid]
        self.next_sid = 0
        self.conns = []
        self.stopped = False
        self.server = socket.socket(socket.AF_UNIX)
        self.server.bind(self.path)
        self.server.listen(16)
        threading.Thread(target=self._accept, daemon=True).start()

    def close(self):
        self.stopped = True
        try:
            self.server.close()
        except OSError:
            pass
        for c in list(self.conns):
            try:
                c.close()
            except OSError:
                pass
        try:
            os.unlink(self.path)
            os.rmdir(self.dir)
        except OSError:
            pass

    def _accept(self):
        while not self.stopped:
            try:
                conn, _ = self.server.accept()
            except OSError:
                return
            self.conns.append(conn)
            threading.Thread(target=self._serve, args=(conn,), daemon=True).start()

    def _send(self, conn, wlock, obj):
        data = (json.dumps(obj) + "\n").encode()
        try:
            with wlock:
                conn.sendall(data)
        except OSError:
            pass

    def release(self, sid, finish=True, reply=None):
        """Unblock a held turn: either finish it normally (with turn_end) or cut it off."""
        with self.lock:
            s = self.sessions[sid]
            s["finish_mode"] = (finish, reply)
            ev = s.get("gate")
        if ev:
            ev.set()

    def wait_prompt_count(self, n, timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            with self.lock:
                if len(self.prompts) >= n:
                    return True
            time.sleep(0.02)
        return False

    def _serve(self, conn):
        wlock = threading.Lock()
        try:
            with conn.makefile("r", encoding="utf-8") as f:
                for line in f:
                    msg = json.loads(line)
                    rid = msg.get("id")
                    method = msg.get("method", "")
                    params = msg.get("params") or {}
                    if method == "initialize":
                        self._send(conn, wlock, {"jsonrpc": "2.0", "id": rid, "result": {"protocolVersion": 1}})
                    elif method == "_omni/accounts/list":
                        self._send(conn, wlock, {"jsonrpc": "2.0", "id": rid, "result": [{"id": "acc1"}]})
                    elif method == "_omni/routing/resolve":
                        self._send(conn, wlock, {"jsonrpc": "2.0", "id": rid, "result": {
                            "matched": True, "selected": {"accountId": "acc1", "model": "sonnet"}}})
                    elif method == "session/new":
                        with self.lock:
                            self.next_sid += 1
                            sid = f"omni-{self.next_sid}"
                            title = ((params.get("_meta") or {}).get("omni") or {}).get("title", "")
                            self.sessions[sid] = {"title": title, "busy": False, "events": [], "turn": 0, "gate": None}
                        self._send(conn, wlock, {"jsonrpc": "2.0", "id": rid, "result": {"sessionId": sid}})
                    elif method == "session/set_config_option":
                        self._send(conn, wlock, {"jsonrpc": "2.0", "id": rid, "result": {}})
                    elif method == "_omni/sessions/inspect":
                        sid = params["sessionId"]
                        with self.lock:
                            self.inspects.append(sid)
                            s = self.sessions.get(sid)
                            if not s:
                                err = {"code": -32004, "message": "session not found"}
                                res = None
                            else:
                                err = None
                                res = {"meta": {"sessionId": sid}, "busy": s["busy"],
                                       "inFlight": {"text": ""} if s["busy"] else None,
                                       "events": list(s["events"])}
                        if err:
                            self._send(conn, wlock, {"jsonrpc": "2.0", "id": rid, "error": err})
                        else:
                            self._send(conn, wlock, {"jsonrpc": "2.0", "id": rid, "result": res})
                    elif method == "session/prompt":
                        threading.Thread(target=self._run_prompt, args=(conn, wlock, rid, params), daemon=True).start()
                    elif method == "session/cancel":
                        sid = params.get("sessionId")
                        with self.lock:
                            s = self.sessions.get(sid)
                            if s and s.get("gate"):
                                s["finish_mode"] = (True, None)
                                s["cancelled"] = True
                                s["gate"].set()
                    elif rid is not None:
                        self._send(conn, wlock, {"jsonrpc": "2.0", "id": rid, "result": {}})
        except (OSError, ValueError):
            pass

    def _run_prompt(self, conn, wlock, rid, params):
        sid = params["sessionId"]
        text = "".join(b.get("text", "") for b in (params.get("prompt") or []) if b.get("type") == "text")
        now_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with self.lock:
            s = self.sessions[sid]
            s["turn"] += 1
            turn = s["turn"]
            s["busy"] = True
            s["cancelled"] = False
            s["finish_mode"] = (True, None)
            s["events"].append({
                "seq": len(s["events"]) + 1, "turn": turn, "at": now_iso, "session_id": sid,
                "type": "user", "message_id": f"m-{turn}",
                "blocks": [{"type": "text", "text": text}], "injected": False,
            })
            self.prompts.append((sid, text))
            should_hold = any(tok in text for tok in self.hold_on)
            gate = threading.Event() if should_hold else None
            s["gate"] = gate
        if gate:
            gate.wait(timeout=30)
        with self.lock:
            finish, custom_reply = s["finish_mode"]
            cancelled = s.get("cancelled", False)
            s["gate"] = None
            if not finish:
                # Simulate Omni dying mid-turn: no turn_end written, busy cleared.
                s["busy"] = False
                return
            reply = custom_reply if custom_reply is not None else f"reply to {text.splitlines()[-1]}"
            end_iso = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
            if not cancelled:
                s["events"].append({
                    "seq": len(s["events"]) + 1, "turn": turn, "at": end_iso, "session_id": sid,
                    "type": "text", "blocks": [{"type": "text", "text": reply}],
                })
            stop = "cancelled" if cancelled else "end_turn"
            s["events"].append({
                "seq": len(s["events"]) + 1, "turn": turn, "at": end_iso, "session_id": sid,
                "type": "turn_end", "stop_reason": stop,
            })
            s["busy"] = False
        if not cancelled:
            self._send(conn, wlock, {
                "jsonrpc": "2.0", "method": "session/update",
                "params": {"sessionId": sid, "update": {
                    "sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": reply}}},
            })
        self._send(conn, wlock, {"jsonrpc": "2.0", "id": rid, "result": {"stopReason": stop}})


class Durability(unittest.TestCase):
    def make_file(self, source):
        folder = tempfile.mkdtemp(prefix="silicon-dur-")
        path = os.path.join(folder, "t.silicon")
        with open(path, "w") as f:
            f.write(textwrap.dedent(source))
        return folder, path

    def test_five_messages_survive_hard_exit(self):
        """The baseline measurement that lost 4 of 5 messages on os._exit(137)."""
        _, path = self.make_file('''
            id = "si:dur"
            apps = [dm]
            models:
                default = claude/sonnet
            isi helper:
                dna = ["You are a test."]
            on ting.dm.new:
                send(isi.helper, ting)
        ''')
        state = tempfile.mkdtemp(prefix="silicon-state-")
        child_code = textwrap.dedent(f'''
            import os, sys
            sys.path.insert(0, {ROOT!r})
            from silicon.runtime import Silicon
            from silicon.omni import FakeOmni
            omni = FakeOmni(lambda s, t: None)
            rt = Silicon({path!r}, omni=omni, state_dir={state!r}, log=lambda l: None)
            for n in range(1, 6):
                rt.feed([{{"type": "dm.new", "id": str(n),
                           "data": {{"from": "c:ana", "message": f"message {{n}}", "conversation_id": "d:1"}}}}])
            for _ in range(4):
                rt.step(rt.q.get())
            os._exit(137)
        ''')
        p = subprocess.run([sys.executable, "-c", child_code], capture_output=True, text=True)
        self.assertEqual(p.returncode, 137, p.stderr)

        omni = FakeOmni(lambda s, t: f"ok: {t}")
        rt = Silicon(path, omni=omni, state_dir=state, log=lambda l: None)
        self.assertEqual(rt.q.qsize(), 0, "nothing is taken over before the run holds the lock")
        rt.open_journal()
        self.assertEqual(rt.q.qsize(), 1)
        self.assertEqual(sum(len(l["pending"]) for l in rt.live.values()), 3)
        rt.drain()
        delivered = [c[2] for c in omni.calls if c[0] == "prompt"]
        self.assertEqual(len(delivered), 4, delivered)
        for n in range(2, 6):
            self.assertIn(f"message {n}", delivered[n - 2])

    def test_damaged_json_is_kept_aside_and_reported(self):
        _, path = self.make_file('''
            id = "si:corrupt"
            apps = [dm]
            isi a:
                model = fast
            on ting.dm.new:
                state["n"] = (state["n"] or 0) + 1
                send(isi.a, ting)
        ''')
        state = tempfile.mkdtemp(prefix="silicon-state-")
        rt = Silicon(path, omni=FakeOmni(), state_dir=state)
        rt.feed([dm("c:ana", "hi")])
        rt.drain()
        sess_path = os.path.join(state, "sessions.json")
        state_path = os.path.join(state, "state.json")
        with open(sess_path, "w") as f:
            f.write("{truncated")
        with open(state_path, "w") as f:
            f.write("")

        seen = []
        rt2 = Silicon(path, omni=FakeOmni(), state_dir=state, log=seen.append)
        self.assertEqual(rt2.sessions, {})
        self.assertEqual(rt2.state, {})
        self.assertTrue(any("sessions.json" in m for _, _, _, m in rt2.issues), rt2.issues)
        self.assertTrue(any("state.json" in m for _, _, _, m in rt2.issues), rt2.issues)
        backups = os.listdir(state)
        self.assertTrue(any(b.startswith("sessions.json.damaged-") for b in backups), backups)
        self.assertTrue(any(b.startswith("state.json.damaged-") for b in backups), backups)
        rt2.save()
        # The damaged backup still holds the original truncated bytes.
        s_bak = next(b for b in backups if b.startswith("sessions.json.damaged-"))
        with open(os.path.join(state, s_bak)) as f:
            self.assertEqual(f.read(), "{truncated")

    def test_prompt_error_does_not_block_session_or_lose_queued_message(self):
        _, path = self.make_file('''
            id = "si:err"
            apps = [dm]
            isi a:
                model = fast
            on ting.dm.new:
                send(isi.a, ting.message)
        ''')
        state = tempfile.mkdtemp(prefix="silicon-state-")

        class FlakyOmni(FakeOmni):
            fail_next = False

            def prompt(self, sid, text, files, done):
                if self.fail_next:
                    self.fail_next = False
                    raise OmniError("omni closed the connection")
                return super().prompt(sid, text, files, done)

        omni = FlakyOmni(lambda s, t: None)
        rt = Silicon(path, omni=omni, state_dir=state)
        # Direct send fails in prompt: session must not stay busy.
        omni.fail_next = True
        rt.feed([dm("c:ana", "first")])
        rt.drain()
        self.assertFalse(rt.live["a:c:ana"]["busy"])

        # Start a turn, queue a second message, fail prompt when starting the second:
        # the second message must stay queued, not be lost.
        rt.feed([dm("c:ana", "one"), dm("c:ana", "two")])
        rt.drain()
        self.assertTrue(rt.live["a:c:ana"]["busy"])
        self.assertEqual(len(rt.live["a:c:ana"]["pending"]), 1)
        omni.fail_next = True
        sid = rt.sessions["a:c:ana"]["omni"]
        omni.finish(sid, "done one")
        rt.drain()
        self.assertFalse(rt.live["a:c:ana"]["busy"])
        self.assertEqual(len(rt.live["a:c:ana"]["pending"]), 1)
        self.assertEqual(rt.live["a:c:ana"]["pending"][0][0], "two")

    def _start_proc(self, silicon_path, omni_sock, state_dir, env_extra=None):
        env = {**os.environ, "PYTHONPATH": ROOT, "SILICON_APPS_NO_DAEMON": "1", **(env_extra or {})}
        p = subprocess.Popen(
            [sys.executable, "-m", "silicon", "run", silicon_path, "--foreground",
             "--omni", omni_sock, "--state", state_dir, "--port", "0"],
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env, bufsize=1,
        )
        port, lines = None, []

        def reader():
            nonlocal port
            try:
                for line in p.stdout:
                    lines.append(line)
                    if "http://127.0.0.1:" in line and "/ting" in line:
                        part = line.split("http://127.0.0.1:", 1)[1]
                        port = int(part.split("/", 1)[0])
            finally:
                p.stdout.close()
        threading.Thread(target=reader, daemon=True).start()
        end = time.time() + 15
        while port is None and time.time() < end:
            if p.poll() is not None:
                break
            time.sleep(0.05)
        self.assertIsNotNone(port, "process did not start:\n" + "".join(lines))
        return p, port, lines

    def _post_ting(self, port, ting):
        body = json.dumps({"tings": [ting]}).encode()
        req = urllib.request.Request(f"http://127.0.0.1:{port}/ting", body,
                                     headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(req, timeout=10) as r:
            self.assertEqual(r.status, 204)

    def test_real_process_sigkill_twice_with_socket_omni(self):
        """Kill a real Silicon process with SIGKILL at two different moments against a real socket Omni:
        first while turn 1 is still running in Omni (restart while still busy), then while turn 3 is
        running in Omni (Omni finishes detached while Silicon is dead). Zero messages lost or duplicated."""
        _, path = self.make_file('''
            id = "si:killtest"
            apps = [dm]
            models:
                default = claude/sonnet
            isi helper:
                dna = ["Test helper."]
            on ting.dm.new:
                send(isi.helper, ting.message)
            on isi.helper.reply:
                state["replies"] = (state["replies"] or []) + [reply.text]
        ''')
        state = tempfile.mkdtemp(prefix="silicon-kill-")
        omni = MockOmniServer(hold_on=("msg-1", "msg-3"))
        self.addCleanup(omni.close)

        p1, port1, lines1 = self._start_proc(path, omni.path, state)
        try:
            for n in range(1, 6):
                self._post_ting(port1, dm("c:ana", f"msg-{n}", conversation_id="d:1"))
            self.assertTrue(omni.wait_prompt_count(1), "".join(lines1))
            # Give the runtime a moment to queue 2..5 (or leave some in the queue).
            time.sleep(0.2)
            # Hard kill #1 while msg-1 is still running in Omni!
            os.kill(p1.pid, signal.SIGKILL)
            p1.wait(timeout=10)
        finally:
            if p1.poll() is None:
                p1.kill()

        self.assertEqual([t for _, t in omni.prompts], ["msg-1"])
        sid = omni.prompts[0][0]

        # Restart #1 while Omni is STILL running msg-1: must inspect and wait, not send msg-2 early!
        p2, port2, lines2 = self._start_proc(path, omni.path, state)
        try:
            time.sleep(0.4)
            self.assertIn(sid, omni.inspects)
            self.assertEqual([t for _, t in omni.prompts], ["msg-1"], "must not send msg-2 while msg-1 is busy")
            # Now let msg-1 finish in Omni: msg-2 runs and completes, then msg-3 starts and holds.
            omni.release(sid, finish=True)
            self.assertTrue(omni.wait_prompt_count(3), "".join(lines2))
            self.assertEqual([t for _, t in omni.prompts], ["msg-1", "msg-2", "msg-3"])
            # Hard kill #2 while msg-3 is running in Omni!
            os.kill(p2.pid, signal.SIGKILL)
            p2.wait(timeout=10)
        finally:
            if p2.poll() is None:
                p2.kill()

        # Omni finishes msg-3 detached while Silicon is dead!
        omni.release(sid, finish=True)
        time.sleep(0.1)

        # Restart #2: must detect msg-3 finished, run its reply handler, and deliver msg-4 and msg-5!
        p3, port3, lines3 = self._start_proc(path, omni.path, state)
        try:
            self.assertTrue(omni.wait_prompt_count(5), "".join(lines3))
            end = time.time() + 10
            while time.time() < end:
                try:
                    with open(os.path.join(state, "state.json")) as f:
                        st = json.load(f)
                    if len(st.get("replies") or []) >= 5:
                        break
                except (OSError, ValueError):
                    pass
                time.sleep(0.05)
        finally:
            if p3.poll() is None:
                p3.terminate()
                p3.wait(timeout=10)

        self.assertEqual([t for _, t in omni.prompts], ["msg-1", "msg-2", "msg-3", "msg-4", "msg-5"])
        with open(os.path.join(state, "state.json")) as f:
            st = json.load(f)
        self.assertEqual(st["replies"], [f"reply to msg-{n}" for n in range(1, 6)])

    def test_cutoff_turn_default_drops_and_setting_retries(self):
        """A turn truly cut off (no turn_end after user event) is dropped by default and retried when enabled."""
        for retry_setting, expect_first in [(False, "msg-2"), (True, "msg-1")]:
            extra = "retry_interrupted = True\n" if retry_setting else ""
            _, path = self.make_file(f'''
                id = "si:cut"
                apps = [dm]
                {extra}
                models:
                    default = claude/sonnet
                isi helper:
                    dna = ["Test."]
                on ting.dm.new:
                    send(isi.helper, ting.message)
            ''')
            state = tempfile.mkdtemp(prefix="silicon-cut-")
            omni = MockOmniServer(hold_on=("msg-1",))
            self.addCleanup(omni.close)

            p1, port1, _ = self._start_proc(path, omni.path, state)
            try:
                for n in range(1, 4):
                    self._post_ting(port1, dm("c:ana", f"msg-{n}", conversation_id="d:1"))
                self.assertTrue(omni.wait_prompt_count(1))
                time.sleep(0.2)
                os.kill(p1.pid, signal.SIGKILL)
                p1.wait(timeout=10)
            finally:
                if p1.poll() is None:
                    p1.kill()

            sid = omni.prompts[0][0]
            omni.hold_on.clear()
            omni.release(sid, finish=False)     # cut off without turn_end!
            time.sleep(0.1)

            p2, _, lines2 = self._start_proc(path, omni.path, state)
            try:
                want = 4 if retry_setting else 3
                self.assertTrue(omni.wait_prompt_count(want), "".join(lines2))
                time.sleep(0.2)
            finally:
                if p2.poll() is None:
                    p2.terminate()
                    p2.wait(timeout=10)

            after_restart = [t for _, t in omni.prompts[1:]]
            self.assertIn(expect_first, after_restart[0], (retry_setting, after_restart))
            if retry_setting:
                self.assertIn("interrupted", after_restart[0].lower())
                self.assertEqual([t.splitlines()[-1] for t in after_restart], ["msg-1", "msg-2", "msg-3"])
            else:
                self.assertEqual(after_restart, ["msg-2", "msg-3"])
                self.assertTrue(any("cut off" in l for l in lines2), lines2)

    def test_once_tings_are_not_saved_and_preserve_identity(self):
        """Beetle wraps step/send/_start, compares live['pending'] items by identity, and owns `once` tings."""
        _, path = self.make_file('''
            id = "si:beetle"
            apps = [dm]
            isi a:
                model = fast
            on ting.dm.new:
                send(isi.a, ting.message)
        ''')
        state = tempfile.mkdtemp(prefix="silicon-beetle-")
        omni = FakeOmni(lambda s, t: None)
        rt = Silicon(path, omni=omni, state_dir=state)
        rt.feed([dm("c:ana", "normal-1")])
        rt.drain()
        # Queue a normal ting and a Beetle `once` ting behind normal-1:
        rt.feed([dm("c:ana", "normal-2")])
        rt.feed([{**dm("c:ana", "beetle-news"), "once": ["news-1"]}])
        rt.drain()
        pending = list(rt.live["a:c:ana"]["pending"])
        self.assertEqual([p[0] for p in pending], ["normal-2", "beetle-news"])

        # Verify identity preservation when _start is called from turn_ended:
        started_items = []
        orig_start = rt._start
        rt._start = lambda key, item: (started_items.append(item), orig_start(key, item))
        omni.finish(rt.sessions["a:c:ana"]["omni"], "r1")
        rt.drain()
        self.assertIs(started_items[0], pending[0])

        # Also queue an un-stepped `once` ting in rt.q, then simulate crash & restart:
        rt.feed([{**dm("c:ana", "beetle-news-2"), "once": ["news-2"]}])
        rt2 = Silicon(path, omni=FakeOmni(), state_dir=state)
        # Neither `once` ting should be recovered by Stemcell (Beetle delivers them itself):
        rt2.drain()
        sent = [c[2] for c in rt2.omni.calls if c[0] == "prompt"]
        self.assertEqual(sent, [], f"once tings must not be replayed by stemcell: {sent}")

    def test_dm_cursor_recovers_unread_pipe_lines_and_handles_8_1_0_in_between(self):
        """dm inbox saves its cursor before the consumer reads all lines from the pipe.
        Our own cursor + --cursor replays unread lines without duplicating saved ones,
        and falls back to dm's own cursor if 8.1.0 ran in between."""
        from silicon import apps
        bin_dir = tempfile.mkdtemp(prefix="silicon-dmbin-")
        dm_exe = os.path.join(bin_dir, "dm")
        state_file = os.path.join(bin_dir, "dm-state.json")
        with open(state_file, "w") as f:
            json.dump({"saved": "c0", "calls": []}, f)
        with open(dm_exe, "w") as f:
            f.write(f"#!{sys.executable}\n" + textwrap.dedent(f'''
                import json, sys, time
                state_path = {state_file!r}
                args = sys.argv[1:]
                cursor = args[args.index("--cursor") + 1] if "--cursor" in args else None
                with open(state_path) as fh:
                    st = json.load(fh)
                st["calls"].append(cursor)
                start_from = cursor or st["saved"]
                pages = {{
                    "c0": ([("e1", "m1"), ("e2", "m2"), ("e3", "m3")], "c1"),
                    "c1": ([("e4", "m4")], "c2"),
                    "c2": ([], "c2"),
                }}
                events, nxt = pages.get(start_from, ([], start_from))
                print(json.dumps({{"type": "start", "from": "cursor" if cursor else "saved", "cursor": start_from}}), flush=True)
                for eid, msg in events:
                    print(json.dumps({{"type": "message", "event_id": eid,
                                       "message": {{"sender": {{"id": "c:ana", "uuid": "u-ana"}}, "message": msg}}}}), flush=True)
                st["saved"] = nxt
                with open(state_path, "w") as fh:
                    json.dump(st, fh)
                if events:
                    print(json.dumps({{"type": "cursor", "cursor": nxt, "upper_sequence": len(events)}}), flush=True)
                time.sleep(60)
            '''))
        os.chmod(dm_exe, 0o755)

        _, path = self.make_file('''
            id = "si:dmcur"
            apps = [dm]
            isi a:
                model = fast
            on ting.dm.new:
                send(isi.a, ting.message)
        ''')
        state = tempfile.mkdtemp(prefix="silicon-dmstate-")
        # Simulate run 1 (pid 111) that saved cursor c0, read e1 into journal, then died BEFORE cursor c1 was read!
        lock_path = os.path.join(state, "run.lock")
        with open(lock_path, "w") as f:
            f.write("111")
        lock_mtime = os.stat(lock_path).st_mtime_ns
        rt1 = Silicon(path, omni=FakeOmni(), state_dir=state)
        rt1._write("dm-cursor.json", {"cursor": "c0", "saved_at": time.time(), "pid": 111, "lock_mtime_ns": lock_mtime, "me": "u-me"})
        # Suppose dm already advanced dm's own saved cursor to c1, and only e1 had been read into journal:
        with open(state_file, "w") as f:
            json.dump({"saved": "c1", "calls": []}, f)
        rt1.feed([{"type": "dm.msg.received", "id": "e1", "data": {"from": "c:ana", "message": "m1"}}])

        # Run 2 starts (prev_pid=111, same lock_mtime): must pass --cursor c0, skip e1, feed e2 & e3, save c1!
        rt2 = Silicon(path, omni=FakeOmni(), state_dir=state)
        rt2.prev_pid, rt2.prev_lock_mtime_ns = 111, lock_mtime
        t = threading.Thread(target=apps.watch_dm, args=(rt2, dm_exe, state, "u-me", lambda: None, 0.05), daemon=True)
        t.start()
        self.addCleanup(lambda: [p.kill() for p in list(rt2.children)])
        end = time.time() + 10
        while time.time() < end:
            cur = rt2._read("dm-cursor.json")
            if cur.get("cursor") == "c1":
                break
            time.sleep(0.05)
        rt2._stopping = True
        for p in list(rt2.children):
            p.terminate()
        t.join(timeout=5)
        rt2.drain()
        self.assertEqual([c[2] for c in rt2.omni.calls if c[0] == "prompt"], ["m1", "m2", "m3"])
        with open(state_file) as f:
            self.assertEqual(json.load(f)["calls"], ["c0"])

        # Now simulate 8.1.0 running in between: rewrites run.lock (new mtime/pid) and advances dm's saved cursor to c2!
        time.sleep(0.02)
        with open(lock_path, "w") as f:
            f.write("222")
        new_mtime = os.stat(lock_path).st_mtime_ns
        with open(state_file, "w") as f:
            json.dump({"saved": "c2", "calls": []}, f)

        rt3 = Silicon(path, omni=FakeOmni(), state_dir=state)
        rt3.prev_pid, rt3.prev_lock_mtime_ns = 222, new_mtime
        t3 = threading.Thread(target=apps.watch_dm, args=(rt3, dm_exe, state, "u-me", lambda: None, 0.05), daemon=True)
        t3.start()
        self.addCleanup(lambda: (setattr(rt3, "_stopping", True), [p.kill() for p in list(rt3.children)]))
        end = time.time() + 10
        while time.time() < end:
            with open(state_file) as f:
                calls = json.load(f)["calls"]
            if calls:
                break
            time.sleep(0.05)
        rt3._stopping = True
        for p in list(rt3.children):
            p.terminate()
        t3.join(timeout=5)
        # Must NOT have passed stale --cursor c1; passed None so dm used its own c2!
        self.assertEqual(calls[0], None)

    def test_damaged_journal_tail_keeps_valid_messages_and_saves_copy(self):
        _, path = self.make_file('''
            id = "si:jtail"
            apps = [dm]
            isi a:
                model = fast
            on ting.dm.new:
                send(isi.a, ting.message)
        ''')
        state = tempfile.mkdtemp(prefix="silicon-jtail-")
        rt = Silicon(path, omni=FakeOmni(lambda s, t: None), state_dir=state)
        rt.feed([dm("c:ana", "good-1")])
        with open(os.path.join(state, "journal.jsonl"), "a", encoding="utf-8") as f:
            f.write('{"op":"ting","id":99,"tings":[trunc')     # no newline: the next line must not grow onto it
        with open(os.path.join(state, "journal.jsonl"), "ab") as f:
            f.write(b"\xff\x00")
        rt2 = Silicon(path, omni=FakeOmni(), state_dir=state)
        rt2.open_journal()
        self.assertTrue(any("journal.jsonl" in m for _, _, _, m in rt2.issues), rt2.issues)
        rt2.drain()
        self.assertEqual([c[2] for c in rt2.omni.calls if c[0] == "prompt"], ["good-1"])
        self.assertTrue(any(n.startswith("journal.jsonl.damaged-") for n in os.listdir(state)))
        rt3 = Silicon(path, omni=FakeOmni(), state_dir=state)
        rt3.drain()
        self.assertEqual((rt3.issues, rt3.omni.calls), ([], []), "said once, and nothing is left")

    def crashed(self, source, tings, at, omni=None):
        """A silicon whose process ends at one call: `at(rt)` puts a raise of KeyboardInterrupt there."""
        _, path = self.make_file(source)
        state = tempfile.mkdtemp(prefix="silicon-crash-")
        rt = Silicon(path, omni=omni or FakeOmni(lambda s, t: None), state_dir=state)
        at(rt)
        rt.feed(tings)
        with self.assertRaises(KeyboardInterrupt):
            rt.drain()
        return rt, lambda omni: Silicon(path, omni=omni, state_dir=state)

    def test_a_batch_cut_in_the_middle_goes_on_where_it_was(self):
        """Three tings in one delivery, each sent to two isis; the process ends before the fourth of six sends."""
        def at(rt):
            plain, n = rt.deliver, [0]

            def deliver(*a, **k):
                n[0] += 1
                if n[0] == 4:
                    rt.save = lambda: None                  # a killed process does not tidy up either
                    raise KeyboardInterrupt
                return plain(*a, **k)
            rt.deliver = deliver
        rt, again = self.crashed('''
            id = "si:batch"
            apps = [dm]
            isi a:
                model = fast
            isi b:
                model = fast
            on ting.dm.new:
                state["n"] = (state["n"] or 0) + 1
                send(isi.a, ting.message, session=ting.message)
                send(isi.b, ting.message, session=ting.message)
        ''', [dm("c:ana", m) for m in ("one", "two", "three")], at)
        omni = FakeOmni(lambda s, t: "ok")
        omni.sessions = rt.omni.sessions
        new = again(omni)
        new.retry_interrupted = False
        new.drain()
        sent = [c[1:] for o in (rt.omni, omni) for c in o.calls if c[0] == "prompt"]
        self.assertEqual(sorted(sent), sorted((f"{i}:{m}", m) for i in "ab" for m in ("one", "two", "three")))
        self.assertEqual(new.state["n"], 3)

    def test_a_reply_handler_cut_in_the_middle_runs_again(self):
        source = '''
            id = "si:reply"
            apps = [dm]
            isi a:
                model = fast
            isi b:
                model = fast
            isi c:
                model = fast
            on ting.dm.new:
                send(isi.a, ting.message)
            on isi.a.reply:
                send(isi.b, reply.text)
                send(isi.c, reply.text)
        '''

        def at(rt):
            plain = rt.deliver
            rt.deliver = lambda isi, *a, **k: (_ for _ in ()).throw(KeyboardInterrupt) if isi == "c" else plain(isi, *a, **k)
        rt, again = self.crashed(source, [dm("c:ana", "hi")], at, FakeOmni(lambda s, t: "answer" if s["isi"] == "a" else None))

        class Remembers(FakeOmni):                          # omni's record: the turn of `a` ended, that of `b` was cut
            def call(self, method, params):
                user = lambda t: {"type": "user", "at": "2100-01-01T00:00:00Z", "blocks": [{"type": "text", "text": t}]}
                a = params["sessionId"] == rt.sessions["a:c:ana"]["omni"]
                return {"busy": False, "events": [user("hi"), {"type": "error", "message": "first model down"},
                                                  {"type": "text", "blocks": [{"type": "text", "text": "answer"}]},
                                                  {"type": "turn_end", "stop_reason": "end_turn"}] if a else [user("answer")]}
        omni = Remembers()
        omni.sessions = rt.omni.sessions
        new = again(omni)
        new.drain()
        self.assertEqual([c[1:] for c in omni.calls if c[0] == "prompt"], [("c:c:ana", "answer")])
        self.assertFalse([l for k, l in new.trace if k == "error"], new.trace)

    def test_once_turn_is_never_sent_again(self):
        def at(rt):
            rt.omni.prompt = lambda *a: (_ for _ in ()).throw(KeyboardInterrupt)
        _, again = self.crashed('''
            id = "si:once"
            retry_interrupted = True
            apps = [dm]
            isi a:
                model = fast
            on ting.dm.new:
                send(isi.a, ting.message)
        ''', [{**dm("c:ana", "news"), "once": ["k"]}], at)
        new = again(FakeOmni())
        new.drain()
        self.assertEqual([c for c in new.omni.calls if c[0] == "prompt"], [])

    def test_the_journal_stays_short_while_a_turn_runs(self):
        _, path = self.make_file('''
            id = "si:short"
            apps = [dm]
            isi a:
                model = fast
            on ting.dm.new:
                send(isi.a, ting.message)
        ''')
        state = tempfile.mkdtemp(prefix="silicon-short-")
        rt = Silicon(path, omni=FakeOmni(lambda s, t: None if t == "slow" else "ok"), state_dir=state)
        rt.feed([dm("c:slow", "slow"), dm("c:slow", "behind it")])
        for n in range(300):
            rt.feed([dm("c:ana", f"m{n}")])
            rt.drain()
        with open(os.path.join(state, "journal.jsonl")) as f:
            self.assertLess(len(f.readlines()), 300)
        new = Silicon(path, omni=FakeOmni(), state_dir=state)
        new.drain()
        self.assertEqual([c[2] for c in new.omni.calls if c[0] == "prompt"], ["behind it"])

    def test_a_full_disk_does_not_stop_messages(self):
        _, path = self.make_file('''
            id = "si:full"
            apps = [dm]
            isi a:
                model = fast
            on ting.dm.new:
                send(isi.a, ting.message)
        ''')
        rt = Silicon(path, omni=FakeOmni(), state_dir=tempfile.mkdtemp(prefix="silicon-full-"))
        rt.open_journal()
        rt._jpath = rt.state_dir                            # can't be written to: raises like a full disk
        rt.feed([dm("c:ana", "one"), dm("c:ana", "two")])
        rt.drain()
        self.assertEqual([c[2] for c in rt.omni.calls if c[0] == "prompt"], ["one", "two"])
        self.assertEqual(sum("can't be saved" in l for _, l in rt.trace), 1)

    def test_killed_again_and_again_at_any_moment(self):
        """Messages keep coming while the process is killed at random moments. Every one that was taken reaches omni
        exactly once: omni outlives the silicon here, so its record says which arrived."""
        _, path = self.make_file('''
            id = "si:chaos"
            apps = [dm]
            models:
                default = claude/sonnet
            isi helper:
                dna = ["Test."]
            on ting.dm.new:
                send(isi.helper, ting.message)
            on isi.helper.reply:
                state["replies"] = (state["replies"] or []) + [reply.text]
        ''')
        state, rnd, taken = tempfile.mkdtemp(prefix="silicon-chaos-"), random.Random(7), []
        omni = MockOmniServer()
        self.addCleanup(omni.close)
        for life in range(12):
            p, port, lines = self._start_proc(path, omni.path, state)
            killer = threading.Timer(rnd.uniform(0, 0.25), p.kill)
            killer.start()
            for n in range(40):
                name = f"msg-{life}-{n}"
                try:
                    self._post_ting(port, dm(f"c:p{n % 3}", name))
                except OSError:                             # the kill came first: never confirmed, so either is right
                    break
                taken.append(name)
            killer.join()
            p.wait(timeout=10)
        p, port, lines = self._start_proc(path, omni.path, state)
        self.addCleanup(lambda: (p.kill(), p.wait()))
        end = time.time() + 30
        while time.time() < end and set(taken) - {t for _, t in list(omni.prompts)}:
            time.sleep(0.1)
        got = [t for _, t in omni.prompts]
        self.assertGreater(len(taken), 50)
        self.assertEqual(sorted(set(taken) - set(got)), [], "lost")
        self.assertEqual(sorted(t for t in set(got) if got.count(t) > 1), [], "sent twice")

    def test_a_hanging_command_is_stopped_with_what_it_started(self):
        folder, path = self.make_file('''
            id = "si:hang"
            apps = [dm]
            isi a:
                model = fast
            on ting.dm.new:
                if ting.message == "hang":
                    ! sleep 300 & echo $! > child; trap "" TERM; echo so far >&2; wait; sleep 300
                if ting.message == "app":
                    r = dm.send("c:ana", "x")
                    log(r.error)
                if ting.message == "background":
                    log(! sleep 20 & echo started)
                send(isi.a, ting.message)
            on every 1s:
                log("timer")
        ''')
        with open(os.path.join(folder, "dm"), "w") as f:
            f.write("#!/bin/sh\nsleep 300\n")
        os.chmod(os.path.join(folder, "dm"), 0o755)
        env = {"SILICON_EXPRESSION_TIMEOUT_SECS": "1", "PATH": folder + os.pathsep + os.environ["PATH"]}
        with unittest.mock.patch.dict(os.environ, env), \
                unittest.mock.patch("sys.stdin", unittest.mock.Mock(isatty=lambda: True)):
            rt = Silicon(path, omni=FakeOmni(), state_dir=tempfile.mkdtemp(prefix="silicon-hang-"))
            began = time.time()
            for m in ("hang", "app", "background", "next"):
                rt.feed([dm("c:ana", m)])
            rt.q.put(("timer", rt.timers[0]))
            rt.drain()
        self.assertLess(time.time() - began, 15)
        said = "\n".join(line for _, line in rt.trace)
        self.assertIn("so far\nstopped after 1 s (SILICON_EXPRESSION_TIMEOUT_SECS", said)
        self.assertEqual(said.count("stopped after 1 s"), 2, said)
        self.assertIn(("log", "started"), rt.trace)
        self.assertIn(("log", "timer"), rt.trace)
        self.assertEqual([c[2] for c in rt.omni.calls if c[0] == "prompt"], ["app", "background", "next"])
        with open(os.path.join(folder, "child")) as f:
            child = int(f.read())
        time.sleep(0.2)
        self.assertRaises(ProcessLookupError, os.kill, child, 0)

    def test_it_sleeps_until_something_is_due(self):
        import datetime
        _, path = self.make_file('''
            id = "si:sleep"
            isi a:
                model = fast
            on schedule("30 9 * * *"):
                log("half past")
            on every 90s:
                log("every")
        ''')
        rt = Silicon(path, omni=FakeOmni(), state_dir=tempfile.mkdtemp(prefix="silicon-sleep-"))
        at = lambda h, m, s: datetime.datetime(2026, 12, 1, h, m, s)
        rt.tick(at(9, 20, 45))
        self.assertAlmostEqual(rt.idle_time(at(9, 20, 45)), 15, places=3)       # a cron minute starts
        cron = rt.timers.pop(0)
        self.assertAlmostEqual(rt.idle_time(at(9, 21, 30)), 45, places=3)       # 90 s after the first look
        self.assertEqual(rt.idle_time(at(9, 20, 46)), 60)
        self.assertGreater(rt.idle_time(at(9, 40, 0)), 0)
        rt.timers = [cron]
        self.assertTrue(rt.q.empty())
        rt.tick(at(9, 33, 10))                                                  # a handler held it up over 9:30
        rt.tick(at(9, 33, 50))
        rt.tick(at(9, 34, 0))
        self.assertEqual(rt.q.qsize(), 1)
        cron["last"] = None
        rt.tick(at(9, 29, 0))                                                   # the clock was set back
        rt.tick(at(9, 45, 0))                                                   # asleep: too late to run now
        self.assertEqual(rt.q.qsize(), 1)
        rt.timers = []
        self.assertEqual(rt.idle_time(at(9, 45, 1)), 60)

    def test_a_new_version_that_does_not_start_is_not_taken(self):
        _, path = self.make_file('id = "si:update"\nisi a:\n    model = fast\n')
        program = os.path.join(tempfile.mkdtemp(prefix="silicon-prog-"), "silicon-interpreter")

        def install(body):
            with open(program + ".new", "w") as f:
                f.write(body)
            os.replace(program + ".new", program)
        install("")
        with unittest.mock.patch.object(sys, "argv", [program, "run", path]), \
                unittest.mock.patch("os.execv") as execv:
            rt = Silicon(path, omni=FakeOmni(), state_dir=tempfile.mkdtemp(prefix="silicon-update-"))
            rt.restart_if_updated()
            install("import sys\nsys.exit('needs a newer python')\n")
            rt.restart_if_updated()
            rt.restart_if_updated()
            execv.assert_not_called()
            self.assertEqual(sum("needs a newer python" in line for _, line in rt.trace), 1)
            install("import sys\nassert sys.argv[1:] == ['check', %r]\n" % path)
            rt.restart_if_updated()
            execv.assert_called_once()

    def test_setup_has_its_own_limit(self):
        folder, path = self.make_file('id = "si:setup"\nsetup = ! sleep 2; touch done\nisi a:\n    model = fast\n')
        with unittest.mock.patch.dict(os.environ, {"SILICON_EXPRESSION_TIMEOUT_SECS": "1"}):
            rt = Silicon(path, omni=FakeOmni(), state_dir=tempfile.mkdtemp(prefix="silicon-setup-"))
            rt.start()
        self.assertTrue(os.path.exists(os.path.join(folder, "done")), rt.trace)

    def test_retry_interrupted_setting_validation(self):
        _, path = self.make_file('id = "si:bad"\nretry_interrupted = "yes"\n')
        rt = Silicon(path, dry=True)
        self.assertTrue(any("retry_interrupted must be True or False" in m for _, _, _, m in rt.check()))


if __name__ == "__main__":
    unittest.main()
