"""Runs the test silicons and small inline ones against a fake omni. python3 -m unittest discover tests"""
import datetime, json, os, subprocess, sys, tempfile, textwrap, time, unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from silicon.lang import SiliconError, parse
from silicon.omni import FakeOmni, OmniError
from silicon.runtime import Silicon, cron_match, find_json


def dm(by, message, **more):
    return {"type": "dm.msg.received", "data": {"from": by, "message": message, **more}}


class Case(unittest.TestCase):
    def load(self, name, reply=None, state=None, clock=None):
        path = name if os.sep in name else os.path.join(ROOT, "silicons", name, name + ".silicon")
        self.omni = FakeOmni(reply)
        self.dir = state or tempfile.mkdtemp(prefix="silicon-")
        kw = {"clock": clock} if clock else {}
        rt = Silicon(path, omni=self.omni, state_dir=self.dir, **kw)
        rt.app_fakes = {a: (lambda action, *x, **k: {"ok": True}) for a in rt.all_apps()}
        return rt

    def inline(self, source, files=None, **kw):
        folder = tempfile.mkdtemp(prefix="silicon-src-")
        for name, body in (files or {}).items():
            os.makedirs(os.path.dirname(os.path.join(folder, name)), exist_ok=True)
            with open(os.path.join(folder, name), "w") as f:
                f.write(textwrap.dedent(body))
        with open(os.path.join(folder, "t.silicon"), "w") as f:
            f.write(textwrap.dedent(source))
        return self.load(os.path.join(folder, "t.silicon"), **kw)

    def errors(self, rt):
        return [m for level, _, _, m in rt.check() if level == "error"]

    def prompts(self, title=None):
        return [(c[1], c[2]) for c in self.omni.calls if c[0] == "prompt" and (title is None or c[1] == title)]


class Language(Case):
    def test_parse_errors_name_the_line(self):
        for source, line, word in [("id = \"si:x\"\nisi a:\nmodel = fast\n", 2, "indented"),
                                   ("id = \"si:x\"\napps = [dm,\n", 2, "never closed"),
                                   ("on tng.dm.new:\n    pass\n", 1, "unknown event"),
                                   ("x = 5parsecs\n", 1, "unknown unit"),
                                   ("on ting.dm.new:\n    send(isi.a ting)\n", 2, "expected")]:
            with self.assertRaises(SiliconError) as c:
                parse(source, "f.silicon")
            self.assertEqual(c.exception.line, line, source)
            self.assertIn(word, str(c.exception))

    def test_the_small_language(self):
        rt = self.inline('''
            id = "si:t"
            apps = [dm]
            isi a:
                model = fast
            def double(n, times=2):
                return n * times
            def pair():
                return "x", 7
            on ting.dm.new:
                total = 0
                for i in range(10):
                    if i == 2:
                        continue
                    if i == 5:
                        break
                    total += i
                name, n = pair()
                box = {"k": [1, 2]}
                box["k"] += [3]
                state["out"] = {"total": total, "double": double(4), "named": double(4, times=3), "name": name,
                                "n": n, "half": n / 2, "minus": 10-3, "box": box["k"], "last": box["k"][-1],
                                "missing": f"{ting.data.nope.deeper}", "empty_is_falsy": not ting.data.nope,
                                "trust": ting.by.trust >= 1, "in": "ell" in ting.message,
                                "text": f"{ting.by}: {box['k'][0]}", "or": state["never"] or "fallback",
                                "len": len(state["never"])}
                del state["gone"]
        ''')
        self.assertEqual(self.errors(rt), [])
        rt.state["gone"] = 1
        rt.feed([dm("c:ana", "hello")])
        rt.drain()
        self.assertEqual(rt.state["out"], {
            "total": 0 + 1 + 3 + 4, "double": 8, "named": 12, "name": "x", "n": 7, "half": 3.5, "minus": 7,
            "box": [1, 2, 3], "last": 3, "missing": "", "empty_is_falsy": True, "trust": False, "in": True,
            "text": "c:ana: 1", "or": "fallback", "len": 0})
        self.assertNotIn("gone", rt.state)

    def test_no_python_methods(self):
        rt = self.inline('''
            id = "si:t"
            apps = [dm]
            isi a:
                model = fast
            on ting.dm.new:
                state["x"] = ting.message.upper()
            on failed:
                state["why"] = event.error
        ''')
        rt.feed([dm("c:ana", "hello")])
        rt.drain()
        self.assertIn("not a function", rt.state["why"])

    def test_json_and_cron(self):
        self.assertEqual(find_json('Sure:\n```json\n{"a": 1}\n```'), {"a": 1})
        self.assertEqual(find_json('here {"a": [1, 2]} ok'), {"a": [1, 2]})
        self.assertEqual(find_json("no json"), {})
        monday = datetime.datetime(2026, 11, 30, 10, 0)
        self.assertTrue(cron_match("0 10 * * 1", monday))
        self.assertFalse(cron_match("0 10 * * 1", monday + datetime.timedelta(days=1)))
        self.assertTrue(cron_match("*/15 9-17 * * 1-5", monday.replace(hour=9, minute=45)))
        self.assertFalse(cron_match("*/15 9-17 * * 1-5", monday.replace(hour=9, minute=40)))
        self.assertTrue(cron_match("0 0 * * 7", datetime.datetime(2026, 11, 29, 0, 0)))    # Sunday as 7


class Checker(Case):
    def test_mistakes_are_found(self):
        cases = {
            "talks_to names 'trackr'": 'isi a:\n    model = fast\n    talks_to = [trackr]\nisi tracker:\n    model = fast\n',
            "Did you mean 'tracker'": 'isi a:\n    model = fast\n    talks_to = [trackr]\nisi tracker:\n    model = fast\n',
            "has no model": 'isi a:\n    dna = []\n',
            "unknown name 'mesage'": 'isi a:\n    model = fast\non ting.dm.new:\n    send(isi.a, mesage)\n',
            "there is no isi 'b'": 'isi a:\n    model = fast\non ting.dm.new:\n    send(isi.b, ting)\n',
            "on isi.b.reply: there is no isi": 'isi a:\n    model = fast\non isi.b.reply:\n    pass\n',
            "dna file 'prompts/none.md' not found": 'isi a:\n    model = fast\n    dna = [prompts/none.md]\n',
            "isn't in models:": 'models:\n    smart = claude/opus\nisi a:\n    model = fast\n',
            "not both": 'isi a:\n    model = fast\non tings:\n    pass\non ting.dm.new:\n    pass\n',
            "five fields": 'isi a:\n    model = fast\non schedule("0 10 * *"):\n    pass\n',
            "reads as a path": 'isi a:\n    model = fast\non ting.dm.new:\n    n = 4\n    state["x"] = n/k\n',
        }
        for expect, body in cases.items():
            rt = self.inline('id = "si:t"\napps = [dm]\n' + body)
            self.assertTrue(any(expect in e for e in self.errors(rt)), f"{expect!r} not in {self.errors(rt)}")
        warned = self.inline('id = "si:t"\napps = [dm]\nisi a:\n    model = genral\n    modle = fast\n')
        notes = [m for level, _, _, m in warned.check() if level == "warning"]
        self.assertTrue(any("'genral' is not an omni category" in n for n in notes))
        self.assertTrue(any("'modle' is not an isi setting. Did you mean 'model'" in n for n in notes))

    def test_load_errors(self):
        for expect, body, files in [
            ("needs 'topic'", "from pack import r\nid = \"si:t\"\nisi r\n", {"pack.silicon": "isi r(topic):\n    model = fast\n"}),
            ("no parameter 'topc'", "from pack import r\nid = \"si:t\"\nisi r(topc = 1)\n",
             {"pack.silicon": "isi r(topic = 2):\n    model = fast\n"}),
            ("is private", "from pack import _x\n", {"pack.silicon": "_x = 1\n"}),
            ("has no 'y'", "from pack import y\n", {"pack.silicon": "x = 1\n"}),
            ("imported from both", "from a import x\nfrom b import x\n", {"a.silicon": "x = 1\n", "b.silicon": "x = 2\n"}),
            ("can't find 'nope'", "from nope import x\n", {}),
            ("two isis called 'a'", "id = \"si:t\"\nisi a:\n    model = fast\nisi a:\n    model = fast\n", {}),
            ("isn't downloaded", "from i:researcher import researcher\n", {}),
        ]:
            with self.assertRaises(SiliconError) as c:
                self.inline(body, files)
            self.assertIn(expect, str(c.exception))

    def test_examples_all_load(self):
        examples = os.path.join(os.path.dirname(ROOT), "examples")
        if not os.path.isdir(examples):
            self.skipTest("the examples folder is not next to the interpreter")
        seen = 0
        for folder, _, names in os.walk(examples):
            for name in names:
                if name.endswith(".silicon"):
                    rt = Silicon(os.path.join(folder, name), dry=True)
                    bad = [m for level, _, _, m in rt.check() if level == "error" and "dna file" not in m]
                    self.assertEqual(bad, [], name)
                    seen += 1
        self.assertGreater(seen, 20)


class Helper(Case):
    def test_one_session_per_sender(self):
        rt = self.load("helper")
        self.assertEqual(self.errors(rt), [])
        rt.feed([dm("c:ana", "hi"), dm("si:cat", "meow")])
        rt.feed([dm("c:ana", "again")])
        rt.drain()
        self.assertEqual([c[1] for c in self.omni.calls if c[0] == "new"], ["helper:c:ana", "helper:si:cat"])
        self.assertEqual(len(self.prompts("helper:c:ana")), 2)
        s = self.omni.sessions["fake-1"]
        self.assertEqual(s["models"], ["claude/sonnet/latest/medium", "gpt/sol", "gemini/hydrogen"])
        self.assertIn("You are a helpful assistant", s["system_prompt"])
        self.assertIn(datetime.date.today().strftime("%A"), s["system_prompt"])       # the ! date line ran
        self.assertIn('You are the isi "helper" of the silicon si:helper', s["system_prompt"])
        self.assertIn("[dm.msg.received] from c:ana\nhi", self.prompts("helper:c:ana")[0][1])

    def test_heartbeat_goes_to_the_latest_session(self):
        now = [1000.0]
        rt = self.load("helper", clock=lambda: now[0])
        t0 = datetime.datetime(2026, 11, 30, 9, 0)
        rt.tick(t0)
        rt.tick(t0 + datetime.timedelta(minutes=31))
        rt.drain()
        self.assertEqual(self.prompts()[-1][0], "helper:heartbeat")
        rt.feed([dm("c:ana", "hi")])
        rt.drain()
        now[0] += 5
        rt.feed([dm("c:bo", "yo")])
        rt.drain()
        rt.tick(t0 + datetime.timedelta(minutes=62))
        rt.drain()
        self.assertEqual(self.prompts()[-1], ("helper:c:bo", "Anything you promised someone and haven't done? If not, stay quiet."))


class Tutor(Case):
    def test_people_are_kept_apart_and_state_survives(self):
        rt = self.load("tutor")
        self.assertEqual(self.errors(rt), [])
        rt.feed([dm("c:ana", "teach me fractions"), dm("c:dev", "teach me chess"), dm("c:ana", "/quiz me")])
        rt.drain()
        self.assertEqual(sorted(c[1] for c in self.omni.calls if c[0] == "new"),
                         ["quizmaster:c:ana:quiz", "tutor:c:ana:lessons", "tutor:c:dev:lessons"])
        self.assertEqual(rt.state["people"], ["c:ana", "c:dev"])
        self.assertEqual(rt.state["c:ana:messages"], 2)
        self.assertEqual(self.omni.sessions["fake-1"]["models"], ["claude/opus/latest/high", "gpt/astra/latest/high"])
        again = self.load("tutor", state=self.dir)                 # a restart
        self.assertEqual(again.state["people"], ["c:ana", "c:dev"])
        self.assertIn("tutor:c:ana:lessons", again.sessions)

    def test_monday_quiz(self):
        rt = self.load("tutor")
        rt.feed([dm("c:ana", "hi"), dm("c:dev", "hi")])
        rt.drain()
        rt.tick(datetime.datetime(2026, 12, 1, 10, 0))             # a Tuesday
        rt.drain()
        self.assertEqual(self.prompts("quizmaster:c:ana:quiz"), [])
        monday = datetime.datetime(2026, 11, 30, 10, 0)
        rt.tick(monday)
        rt.tick(monday + datetime.timedelta(seconds=20))           # same minute: runs once
        rt.drain()
        self.assertEqual(self.prompts("quizmaster:c:dev:quiz"),
                         [("quizmaster:c:dev:quiz", "Quiz c:dev on what memories/people/c:dev.md says they learned this week.")])
        self.assertEqual(len(self.prompts("quizmaster:c:ana:quiz")), 1)

    def test_new_session_nudge_needs_both_time_and_messages(self):
        now = [0.0]
        rt = self.load("tutor", clock=lambda: now[0])
        for i in range(4):
            rt.feed([dm("c:ana", f"lesson {i}")])
            rt.drain()
        self.assertEqual(len(self.prompts("tutor:c:ana:lessons")), 4)          # enough messages, not enough time
        now[0] = 25 * 3600
        rt.feed([dm("c:ana", "next day")])
        rt.drain()
        sent = [t for _, t in self.prompts("tutor:c:ana:lessons")]
        self.assertEqual(len(sent), 6)
        self.assertIn("First save what this person learned", sent[-1])
        rt.feed([dm("c:ana", "more")])
        rt.drain()
        self.assertEqual(len(self.prompts("tutor:c:ana:lessons")), 7)          # nudged once only

    def test_reminders_route_by_sender(self):
        rt = self.load("tutor")
        rt.feed([{"type": "remind.due", "data": {"by": "c:ana", "message": "practice"}}])
        rt.drain()
        self.assertEqual(self.prompts()[0][0], "tutor:c:ana:lessons")


class Scout(Case):
    def reply(self, fail=None):
        def answer(session, text):
            if session["isi"] == "planner":
                return json.dumps({"questions": ["q one", "q two", "q three"]})
            if session["isi"] == "researcher":
                if fail and fail in text:
                    raise OmniError("every model failed")
                return f"answer to {text}"
            return "report"
        return answer

    def test_a_category_can_be_set_per_device(self):                              # no models: block in scout
        import contextlib, io
        from silicon.__main__ import main
        path = os.path.join(ROOT, "silicons", "scout", "scout.silicon")
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(main(["models", path, "set", "fast", "me/haiku"]), 0)
            self.assertEqual(Silicon(path, dry=True).resolve_models(["fast"]), ["me/haiku"])
            main(["models", path, "reset", "fast"])

    def test_fan_out_and_in(self):
        rt = self.load("scout", self.reply())
        self.assertEqual(self.errors(rt), [])
        rt.feed([dm("c:ana", "why is the sky blue")])
        rt.drain()
        self.assertEqual([c[1] for c in self.omni.calls if c[0] == "new"],
                         ["planner:c:ana", "researcher:c:ana/0", "researcher:c:ana/1", "researcher:c:ana/2", "writer:c:ana"])
        body = self.prompts("writer:c:ana")[0][1]
        self.assertTrue(body.startswith("Question: [dm.msg.received] from c:ana\nwhy is the sky blue"))
        self.assertTrue(body.endswith("answer to q one\nanswer to q two\nanswer to q three"))
        self.assertEqual(rt.state, {})                                           # the job cleaned up after itself
        self.assertEqual(self.omni.sessions["fake-5"]["models"], ["claude/opus/latest/high", "gemini/neon/latest/high"])

    def test_a_failed_researcher_does_not_hang_the_job(self):
        rt = self.load("scout", self.reply(fail="q two"))
        rt.feed([dm("c:ana", "why")])
        rt.drain()
        body = self.prompts("writer:c:ana")[0][1]
        self.assertIn("(one part could not be researched)", body)
        self.assertIn("answer to q three", body)
        self.assertTrue(any("a researcher failed on c:ana/1: every model failed" in line for _, line in rt.trace))

    def test_no_sub_questions(self):
        rt = self.load("scout", lambda s, t: "I can't split that" if s["isi"] == "planner" else "ok")
        rt.feed([dm("c:ana", "hi")])
        rt.drain()
        self.assertTrue(self.prompts("writer:c:ana")[0][1].startswith("Answer this directly:"))


class Pager(Case):
    def triage(self, severity):
        return lambda s, t: json.dumps({"id": 42, "severity": severity, "summary": "db down"}) if s["isi"] == "triage" else None

    def alert(self):
        return {"type": "hook.alert", "data": {"message": "db latency 9s", "service": "db"}}

    def test_sev1_rings_and_opens_an_incident(self):
        rt = self.load("pager", self.triage(1))
        self.assertEqual(self.errors(rt), [])
        rt.feed([self.alert()])
        rt.drain()
        app, action, args, _ = rt.app_calls[0]
        self.assertEqual((app, action, args[1]), ("ring", "call", "Sev 1: db down"))
        self.assertRegex(args[0], r"^\+1555000[123]$")                          # came from oncall.py
        self.assertEqual(rt.state["open"], "inc-42")
        self.assertEqual({c[1] for c in self.omni.calls if c[0] == "new"}, {"triage:alerts", "commander:inc-42", "scribe:inc-42"})
        self.assertEqual(self.omni.sessions["fake-1"]["system_prompt"].count("Rate the alert"), 1)

    def test_only_trust_3_resolves(self):
        rt = self.load("pager", self.triage(1))
        rt.feed([self.alert()])
        rt.drain()
        self.omni.reply = lambda s, t: "ok"
        for sid in list(self.omni.running):
            self.omni.finish(sid, "ok")
        rt.drain()
        rt.feed([dm("c:bo", "/resolve", trust=1)])
        rt.drain()
        self.assertEqual(rt.state["open"], "inc-42")
        self.assertIn("needs trust 3", self.prompts("commander:inc-42")[-1][1])
        rt.feed([dm("c:lead", "/resolve", trust=3)])
        rt.drain()
        self.assertNotIn("open", rt.state)
        self.assertIn("Write the postmortem", self.prompts("scribe:inc-42")[-1][1])
        rt.feed([dm("c:bo", "is it over?")])                                    # no incident: back to triage
        rt.drain()
        self.assertEqual(self.prompts()[-1][0], "triage:alerts")

    def test_queue_interrupt_and_stop_while_busy(self):
        rt = self.load("pager", self.triage(1))
        rt.feed([self.alert()])
        rt.drain()                                                               # the commander's run is still going
        rt.feed([dm("c:bo", "any update?")])
        rt.drain()
        self.assertEqual(len(self.prompts("commander:inc-42")), 1)              # queued, not sent
        rt.feed([dm("c:bo", "/urgent it is spreading")])
        rt.drain()
        self.assertIn(("cancel", "commander:inc-42"), self.omni.calls)
        sent = [t for _, t in self.prompts("commander:inc-42")]
        self.assertIn("/urgent it is spreading", sent[1])                        # the interrupt jumped the queue
        self.assertEqual(len(sent), 2)
        rt.feed([dm("c:bo", "/stop")])
        rt.drain()
        self.assertEqual(self.omni.calls.count(("cancel", "commander:inc-42")), 2)
        self.assertEqual(len(self.prompts("commander:inc-42")), 2)              # stop drops what was queued

    def test_triage_failure_rings(self):
        def down(s, t):
            raise OmniError("no model in the list could run")
        rt = self.load("pager", down)
        rt.feed([self.alert()])
        rt.drain()
        self.assertEqual(rt.app_calls[0][2][1], "Triage is down: no model in the list could run")

    def test_sev2_and_app_errors_are_values(self):
        rt = self.load("pager", self.triage(2))
        rt.feed([self.alert()])
        rt.drain()
        self.assertEqual(list(rt.app_calls), [])
        self.assertNotIn("open", rt.state)
        rt = self.load("pager", self.triage(1))
        rt.app_fakes["ring"] = lambda action, *a, **k: {"ok": False, "error": "no answer"}
        rt.feed([self.alert()])
        rt.drain()
        self.assertTrue(any("could not ring on-call: no answer" in line for _, line in rt.trace))


class Desk(Case):
    def test_isis_from_a_package_take_parameters(self):
        rt = self.load("desk")
        self.assertEqual(self.errors(rt), [])
        self.assertEqual(sorted(rt.isis), ["billing", "front", "human", "product"])
        self.assertEqual(rt.isis["billing"]["model"], ["cheap"])
        self.assertEqual(rt.isis["product"]["model"], ["smart"])
        self.assertEqual(rt.isis["billing"]["talks_to"], ["front"])
        prompt = rt.dna(rt.isis["product"])
        self.assertIn("Answer only about your topic", prompt)                    # read from the package's own folder
        self.assertIn("Your topic: how the product works.", prompt)
        self.assertIn("Welcome to the desk.\nSay what you need.", rt.dna(rt.isis["front"]))
        self.assertEqual(rt.app_settings["inbox"], {"queue": "support"})
        self.assertEqual(rt.main.env["log_everything"], True)                    # the top-level if read a ! command
        self.assertNotIn("_note", rt.main.env)                                   # import * leaves private names behind

    def test_escalate_or_front(self):
        rt = self.load("desk")
        rt.feed([dm("c:ana", "how do I export?"), dm("c:bo", "I want a refund"), dm("c:vip", "hello", trust=3)])
        rt.drain()
        self.assertEqual([p[0] for p in self.prompts()], ["front:c:ana", "human:c:bo", "human:c:vip"])
        self.assertTrue(self.prompts("human:c:bo")[0][1].startswith("This person may be upset or important."))
        self.assertTrue(any(line == "c:ana: how do I export?" for kind, line in rt.trace if kind == "log"))

    def test_models_block_overrides_and_one_run_model(self):
        rt = self.load("desk")
        rt.feed([dm("c:ana", "hi")])
        rt.drain()
        self.assertEqual(self.omni.sessions["fake-1"]["models"], ["economy", "open-weight"])
        rt.feed([dm("c:ana", "/think hard about this")])
        rt.feed([dm("c:ana", "thanks")])
        rt.drain()
        switches = [c[2] for c in self.omni.calls if c[0] == "models"]
        self.assertEqual(switches, [["claude/opus/latest/high", "gpt/astra/latest/high", "gemini/neon/latest/high"],
                                    ["economy", "open-weight"]])                 # one run on smart, then back
        with open(os.path.join(self.dir, "models.json"), "w") as f:              # what `silicon models set` writes
            json.dump({"cheap": ["work-claude/claude-haiku-5-5", "home-claude/claude-haiku-5-5"]}, f)
        mine = self.load("desk", state=self.dir)
        mine.feed([dm("c:new", "hi")])
        mine.drain()
        self.assertEqual(list(self.omni.sessions.values())[-1]["models"],
                         ["work-claude/claude-haiku-5-5", "home-claude/claude-haiku-5-5"])

    def test_restart_fork_and_history(self):
        rt = self.load("desk", lambda s, t: "the answer is 4")
        rt.feed([dm("c:ana", "what is 2+2")])
        rt.drain()
        self.assertIn("front: the answer is 4", rt.history("front:c:ana"))
        rt.feed([dm("c:ana", "/branch")])
        rt.drain()
        self.assertIn("front:c:ana:branch", rt.sessions)
        self.assertNotEqual(rt.sessions["front:c:ana:branch"]["omni"], rt.sessions["front:c:ana"]["omni"])
        self.assertEqual(self.prompts("front:c:ana:branch")[0][1], "Try a different answer to the last question.")
        rt.feed([dm("c:ana", "/handoff")])
        rt.drain()
        self.assertIn("Summarise this conversation in three lines:\nuser: [dm.msg.received] from c:ana\nwhat is 2+2",
                      self.prompts("human:c:ana")[0][1])
        old = rt.sessions["front:c:ana"]["omni"]
        rt.feed([dm("c:ana", "/reset")])
        rt.feed([dm("c:ana", "fresh start")])
        rt.drain()
        self.assertNotEqual(rt.sessions["front:c:ana"]["omni"], old)
        self.assertNotIn("what is 2+2", rt.history("front:c:ana"))
        self.assertTrue(any(".archived-" in n for n in os.listdir(os.path.join(self.dir, "history"))))

    def test_talks_to_is_enforced(self):
        rt = self.load("desk")
        self.assertTrue(rt.tell("front", "billing", "what is the refund window?").ok)
        rt.drain()
        self.assertEqual(self.prompts("billing:main"), [("billing:main", "From front: what is the refund window?")])
        no = rt.tell("billing", "human", "hi")
        self.assertFalse(no.ok)
        self.assertIn("billing can't message human. Its talks_to allows: front", no.error)
        self.assertIn('silicon tell front <isi> "<message>"', rt.dna(rt.isis["front"]))

    def test_every_timer(self):
        rt = self.load("desk")
        t0 = datetime.datetime(2026, 11, 30, 9, 0)
        for minutes in (0, 29, 31, 45, 61):
            rt.tick(t0 + datetime.timedelta(minutes=minutes))
            rt.drain()
        self.assertEqual(rt.state["sweeps"], 2)


class Durations(Case):
    """The units are s, m, h and d. Older files write 5, 5min or 5sec, and must keep working."""
    PLACES = {"on every": "id = \"si:t\"\non every {}:\n    pass\n",
              "heartbeat": "id = \"si:t\"\nisi a:\n    model = fast\n    heartbeat = {}, \"hi\"\n",
              "new_session": "id = \"si:t\"\nisi a:\n    model = fast\n    new_session = {} and 3messages, \"save\"\n",
              "refresh": "id = \"si:t\"\nisi a:\n    model = fast\n    refresh = {}\n"}

    def read(self, rt, place):
        if place in ("on every", "heartbeat"):
            return rt.timers[0]["minutes"]
        isi = rt.isis["a"]
        return float(isi["new_session"][0][0] if place == "new_session" else isi["options"]["refresh"])

    def test_every_way_to_write_a_time_works_everywhere(self):
        for place, source in self.PLACES.items():
            for written, minutes in (("30s", 0.5), ("5m", 5), ("2.5m", 2.5), ("2h", 120), ("1d", 1440), ("30d", 43200)):
                rt = self.inline(source.format(written))
                self.assertEqual((self.read(rt, place), rt.check()), (minutes, []), (place, written))
            for written, minutes, now in (("5", 5, "5m"), ("5min", 5, "5m"), ("2.5min", 2.5, "2.5m"), ("30sec", 0.5, "30s")):
                rt = self.inline(source.format(written))
                self.assertEqual(self.read(rt, place), minutes, (place, written))
                (level, _, _, said), = rt.check()               # one warning, never an error
                self.assertEqual(level, "warning", (place, written))
                self.assertRegex(said, rf"\b{now}\b", (place, written))

    def test_a_plain_number_warns_with_its_file_and_line(self):
        for place, source in self.PLACES.items():
            rt = self.inline(source.format("5"))
            (level, file, line, said), = rt.check()
            self.assertEqual((level, file), ("warning", rt.path))
            with open(file) as f:
                self.assertIn(place, f.read().split("\n")[line - 1])
            self.assertIn(f"{place} 5 has no unit, so it means 5 minutes. Write 5m to", said)
        self.assertIn("so it means 1 minute. Write 1m to", self.inline(self.PLACES["on every"].format("1")).check()[0][3])

    def test_the_line_is_where_the_number_was_written(self):
        worker = "isi worker(often, keep = 7):\n    model = fast\n    heartbeat = often, \"hi\"\n    refresh = keep\n    new_session = 9, \"save\"\n"
        rt = self.inline("id = \"si:t\"\nfrom w import worker\n\nisi worker(often = 5)\n", files={"w.silicon": worker})
        self.assertEqual([(os.path.basename(f), line, m.split(" has")[0]) for _, f, line, m in rt.check()],
                         [("t.silicon", 4, "isi worker: heartbeat 5"), ("w.silicon", 5, "isi worker: new_session 9"),
                          ("w.silicon", 1, "isi worker: refresh 7")])

    def test_arithmetic_keeps_the_unit(self):
        for written, minutes in (("2 * 5m", 10), ("5m * 2", 10), ("1h - 5m", 55), ("1h / 2", 30), ("5m + 5m", 10),
                                 ("beat", 15), ("beat * 2", 30)):
            rt = self.inline("beat = 15m\n" + self.PLACES["heartbeat"].format(written))
            self.assertEqual((self.read(rt, "heartbeat"), rt.check()), (minutes, []), written)
        rt = self.inline("beat = 15\n" + self.PLACES["heartbeat"].format("beat"))
        self.assertEqual(len(rt.check()), 1)
        self.assertEqual(self.inline("id = \"si:t\"\nn = 1h / 5m\n").main.env["n"], 12)

    def test_other_numbers_need_no_unit(self):
        rt = self.inline("id = \"si:t\"\nisi a:\n    model = fast\n    max_calls = 5\n    temperature = 0\n"
                         "    new_session = 1d and 40messages, \"save\"\non schedule(\"0 9 * * 1\"):\n    x = 5\n")
        self.assertEqual(rt.check(), [])

    def test_check_shows_the_warning_and_passes(self):
        rt = self.inline(self.PLACES["heartbeat"].format("5"))
        p = subprocess.run([sys.executable, "-m", "silicon", "check", rt.path], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertIn("t.silicon:4  warning: isi a: heartbeat 5 has no unit", p.stdout)
        self.assertIn("1 heartbeats  — ok", p.stdout)

    def test_an_old_unit_warns_wherever_it_is_written(self):
        helper = "def pause():\n    return 7sec\n"
        rt = self.inline("""\
            id = "si:t"
            from h import pause
            waits = [
                1m,
                2min,
            ]
            isi w(every = 3min):
                model = fast
                heartbeat = every, "5min is only text here"
            isi w(every = 4min)
            if False:
                x = 1
            elif waits == 5min:
                x = 2
            on every 1h:
                log(f"{6min}", 8min)   # 9min in a comment
            """, files={"h.silicon": helper})
        said = {(os.path.basename(f), line, m.split(" still")[0]) for level, f, line, m in rt.check() if level == "warning"}
        self.assertEqual(said, {("h.silicon", 2, "7sec"), ("t.silicon", 5, "2min"), ("t.silicon", 7, "3min"),
                                ("t.silicon", 10, "4min"), ("t.silicon", 13, "5min"), ("t.silicon", 16, "6min"),
                                ("t.silicon", 16, "8min")})
        self.assertEqual((len(rt.check()), self.errors(rt), [t["minutes"] for t in rt.timers]), (7, [], [60, 4]))
        self.assertIn("2min still works, but 2m is how to write it now", [i[3] for i in rt.check()])

    def test_months_and_other_units_say_what_to_write(self):
        for written, days in (("1mo", "30d"), ("2mo", "60d"), ("1month", "30d"), ("3months", "90d")):
            for place, source in self.PLACES.items():
                with self.assertRaises(SiliconError) as e:
                    self.inline(source.format(written))
                self.assertIn(f"in {written}. The units of time are s, m, h and d. For months, write days, such as {days}", str(e.exception))
                self.assertIn(place, e.exception.text)          # the line it is on
        for written in ("5M", "5w", "5mins", "5ms"):
            with self.assertRaises(SiliconError) as e:
                parse(f"x = {written}")
            self.assertTrue(e.exception.msg.endswith("The units of time are s, m, h and d"), e.exception.msg)

    def test_the_log_says_m(self):
        rt = self.inline(self.PLACES["on every"].format("30m"))
        t0 = datetime.datetime(2026, 11, 30, 9, 0)
        for m in (0, 31):
            rt.tick(t0 + datetime.timedelta(minutes=m))
        rt.drain()
        self.assertIn(("event", "on every 30m"), rt.trace)

    def test_what_we_ship_writes_the_new_units(self):
        for folder, _, names in os.walk(ROOT):
            for name in (n for n in names if n.endswith(".silicon")):
                with open(os.path.join(folder, name)) as f:
                    self.assertNotRegex(f.read(), r"(?<![\w.])\d+(min|sec|mo)\b", name)


class Classic(Case):
    def test_on_tings_and_group(self):
        if not os.path.isdir(os.path.join(os.path.dirname(ROOT), "examples")):
            self.skipTest("the examples folder is not next to the interpreter")
        with open(os.path.join(os.path.dirname(ROOT), "examples", "classic.silicon")) as f:
            rt = self.inline(f.read().replace("! prompts/members.sh", "! echo members"))    # the example ships no prompts
        rt.feed([dm("c:ana", "hello", to="si:classic"),
                 dm("c:ana", "do the task", to="worker:job1@si:classic"),
                 dm("c:bo", "and this", to="worker:job1@si:classic"),
                 {"type": "dm.msg.sent", "data": {"from": "worker:job1@si:classic", "to": "c:ana", "message": "done"}},
                 {"type": "dm.msg.sent", "data": {"from": "intuit@si:classic", "to": "c:ana", "message": "ok"}}])
        rt.drain()
        self.assertEqual(self.prompts("worker:job1")[0][1].count("[dm.msg.received]"), 2)   # both tings, one message
        intuit = self.prompts("intuit:main")[0][1]
        self.assertIn("hello", intuit)
        self.assertIn("Receipt: worker sent a message to c:ana", intuit)
        self.assertIn("Queued for worker:job1", intuit)
        self.assertNotIn("\nok", intuit)                                         # intuit's own receipt is skipped


class Python(Case):
    def test_python_functions_get_the_built_ins(self):
        rt = self.inline('''
            from tools.py import shout, remember, boom
            id = "si:t"
            apps = [dm]
            isi a:
                model = fast
            on ting.dm.new:
                if ting.command == "boom":
                    boom()
                remember(ting)
                send(isi.a, shout(ting.message))
            on failed:
                state["failed"] = event.error
        ''', {"tools.py": '''
            from silicon import send, state, log

            def shout(text):
                return text.upper() + "!"

            def remember(ting):
                state["last"] = {"by": str(ting.by), "words": len(ting.message.split())}
                log("remembered")

            def boom():
                raise ValueError("kaboom")

            def _private():
                pass
        '''})
        self.assertEqual(self.errors(rt), [])
        rt.feed([dm("c:ana", "hello there")])
        rt.drain()
        self.assertEqual(self.prompts(), [("a:c:ana", "HELLO THERE!")])
        self.assertEqual(rt.state["last"], {"by": "c:ana", "words": 2})
        rt.feed([dm("c:ana", "/boom")])
        rt.drain()
        self.assertIn("ValueError: kaboom", rt.state["failed"])

    def test_note_reaches_a_running_turn(self):
        rt = self.inline('''
            id = "si:t"
            apps = [dm]
            isi a:
                model = fast
            on ting.dm.new:
                send(isi.a, ting.message, session="s", on_busy="note")
        ''', reply=lambda s, t: None)
        rt.feed([dm("c:ana", "one"), dm("c:ana", "two")])
        rt.drain()
        self.assertIn(("inject", "a:s", "two"), self.omni.calls)
        self.assertEqual(len(self.prompts()), 1)


class DmInbox(unittest.TestCase):
    def test_only_other_peoples_new_messages_become_tings(self):
        from silicon.apps import dm_ting
        line = {"type": "message", "event_id": "e1", "conversation_id": "c:ada::si:test", "message_id": "00a",
                "message": {"sender": {"id": "c:ada", "uuid": "u-ada"}, "message": "hi"}}
        self.assertEqual(dm_ting(line, "u-me")["data"],
                         {"from": "c:ada", "message": "hi", "conversation_id": "c:ada::si:test", "message_id": "00a"})
        self.assertIsNone(dm_ting(line, "u-ada"))                                 # our own message: never answer it
        self.assertIsNone(dm_ting({**line, "type": "message_status"}, "u-me"))
        self.assertIsNone(dm_ting({**line, "message": {**line["message"], "deleted_at": "x"}}, "u-me"))


    def test_the_inbox_starts_again_when_it_stops(self):
        import threading, types
        from silicon.apps import watch_dm
        exe = os.path.join(tempfile.mkdtemp(prefix="silicon-bin-"), "dm")
        with open(exe, "w") as f:                               # first run: one message, then it dies. Later runs stay up.
            f.write(f"#!{sys.executable}\n" + textwrap.dedent('''
                import json, os, sys, time
                again = os.path.exists(sys.argv[0] + ".ran")
                open(sys.argv[0] + ".ran", "w").close()
                print(json.dumps({"type": "message", "event_id": "e2" if again else "e1",
                                  "message": {"sender": {"id": "c:ada", "uuid": "u-ada"}, "message": "hi"}}), flush=True)
                if again:
                    time.sleep(600)
                sys.exit(3)
            '''))
        os.chmod(exe, 0o755)
        got, said, signed = [], [], []
        rt = types.SimpleNamespace(children=[], feed=got.extend, log=lambda line, kind="": said.append(line))
        threading.Thread(target=watch_dm, args=(rt, exe, tempfile.mkdtemp(), "u-me", lambda: signed.append(1), 0.05),
                         daemon=True).start()
        self.addCleanup(lambda: [p.kill() for p in rt.children])
        for _ in range(200):
            if len(got) == 2:
                break
            time.sleep(0.05)
        self.assertEqual([t["id"] for t in got], ["e1", "e2"])
        self.assertEqual(signed, [1])                                              # it signs in again before it retries
        self.assertIn("dm inbox stopped (exit 3); starting it again in 0s", said)

    def test_an_inbox_that_ends_at_once_is_started_less_and_less_often(self):
        """Each start may sign in anew, so a session that ends every time must not mean a sign-in every 30 seconds."""
        import types
        from unittest import mock
        from silicon import apps
        exe = os.path.join(tempfile.mkdtemp(prefix="silicon-bin-"), "dm")
        with open(exe, "w") as f:
            f.write("#!/bin/sh\n" + """echo '{"type": "message", "event_id": "'$$'", "message": {"sender": {"uuid": "a"}}}'\n""")
        os.chmod(exe, 0o755)
        now, slept, signed = [0], [], []

        def sleep(seconds):
            if len(slept) == 10:
                raise KeyboardInterrupt
            slept.append(seconds)
            now[0] += seconds

        def feed(tings):
            now[0] += 700 if len(slept) == 8 else 1                                # the ninth run holds for a while
        rt = types.SimpleNamespace(children=[], feed=feed, log=lambda line, kind="": None)
        with mock.patch.object(apps, "time", types.SimpleNamespace(sleep=sleep, monotonic=lambda: now[0])), \
                mock.patch.object(apps, "end_when_replaced", lambda *a: None), \
                mock.patch.object(apps.random, "uniform", lambda a, b: b), self.assertRaises(KeyboardInterrupt):
            apps.watch_dm(rt, exe, tempfile.mkdtemp(), "me", lambda: signed.append(1))
        self.assertEqual(slept, [30, 60, 120, 240, 300, 300, 300, 300, 30, 60])
        self.assertEqual(len(signed), 10)


class OmniGoesAway(Case):
    def daemon(self):
        """A socket that answers every request with {}, and the connections it has accepted."""
        import socket, threading
        path = os.path.join(tempfile.mkdtemp(prefix="so-", dir="/tmp"), "o.sock")   # short: socket paths are limited
        server, conns = socket.socket(socket.AF_UNIX), []
        server.bind(path)
        server.listen()
        self.addCleanup(lambda: [s.close() for s in [server] + conns])

        def answer(conn):
            for line in conn.makefile("r"):
                conn.sendall((json.dumps({"jsonrpc": "2.0", "id": json.loads(line)["id"], "result": {}}) + "\n").encode())

        def accept():
            while True:
                try:
                    conn = server.accept()[0]
                except OSError:
                    return
                conns.append(conn)
                threading.Thread(target=answer, args=(conn,), daemon=True).start()
        threading.Thread(target=accept, daemon=True).start()
        return path, conns

    def test_the_client_connects_again(self):
        import socket
        from silicon.omni import OmniClient
        path, conns = self.daemon()
        client = OmniClient(path, log=lambda line: None)
        ended = []
        client._request("session/prompt", {}, lambda result, error: ended.append(error))   # a turn in flight
        while len(ended) < 1:                                       # the fake daemon answers at once; wait for it
            time.sleep(0.01)
        client.waiting[99] = lambda result, error: ended.append(error)                     # and one it never answers
        conns[0].shutdown(socket.SHUT_RDWR)
        for _ in range(200):
            if not client.alive:
                break
            time.sleep(0.01)
        self.assertFalse(client.alive)
        self.assertEqual(ended[1], {"message": "omni closed the connection"})      # the turn hears, it never hangs
        with self.assertRaises(OmniError):
            client.call("session/new", {})                                         # and nothing new waits on a dead socket
        client.reconnect()
        self.assertTrue(client.alive)
        self.assertEqual(client.call("session/new", {}), {})

    def test_the_runtime_reconnects_before_the_next_turn(self):
        rt = self.inline('''
            id = "si:t"
            isi a:
                model = fast
            on ting.dm.new:
                send(isi.a, ting.message)
        ''')
        seen, calls = [], self.omni.calls
        rt.log_fn = seen.append
        self.omni.alive = False
        self.omni.reconnect = lambda: (calls.append(("reconnect",)), setattr(self.omni, "alive", True))
        rt.ask_omni = lambda: calls.append(("ask",))                               # the accounts may have changed too
        rt.feed([dm("c:ana", "hi")])
        rt.drain()
        self.assertEqual([c[0] for c in calls][:3], ["reconnect", "ask", "new"], seen)   # connected again, then the turn
        self.assertTrue(any("connected to it again" in line for line in seen))

        def down():
            raise OmniError("the omni daemon did not start")
        self.omni.alive, self.omni.reconnect = False, down
        rt.feed([dm("c:ana", "one"), dm("c:ana", "two")])
        rt.drain()
        self.assertEqual(sum("is not back" in line for line in seen), 1)           # tried once, not at every event


# A stand-in for the silicon-stream command: signed in as si:t, owns no room yet, and `send` copies stdin to a file.
FAKE_STREAM = '''import json, sys
out = sys.argv[0] + ".out"
args = sys.argv[1:]
with open(out, "a") as f:
    f.write(" ".join(args) + "\\n")
if args[:2] == ["login", "status"]:
    print(json.dumps({"authenticated": True, "id": "si:t"}))
elif args[:2] == ["rooms", "ls"]:
    print(json.dumps({"rooms": [{"id": "r-other", "name": "something else"}]}))
elif args[:2] == ["rooms", "new"]:
    print(json.dumps({"id": "r-1", "name": "si:t"}))
elif args[0] == "send":
    for line in sys.stdin:
        with open(out, "a") as f:
            f.write("frame " + line)
'''


class Stream(Case):
    def test_the_setting_is_checked(self):
        self.assertEqual(self.errors(self.inline('id = "si:t"\nstream = everyone\n')), [])
        self.assertTrue(any("not an account" in e for e in self.errors(self.inline('id = "si:t"\nstream = ["c:ana", "ana"]\n'))))
        self.assertTrue(any("anon" in e for e in self.errors(self.inline('id = anon\nstream = ["c:ana"]\n'))))

    def fake_stream(self):
        """Puts FAKE_STREAM first on PATH. Its path; what it was asked and sent is in that path + ".out"."""
        from unittest import mock
        bin_dir = tempfile.mkdtemp(prefix="silicon-bin-")
        exe = os.path.join(bin_dir, "silicon-stream")
        with open(exe, "w") as f:
            f.write(f"#!{sys.executable}\n" + FAKE_STREAM)
        os.chmod(exe, 0o755)
        path = mock.patch.dict(os.environ, {"PATH": bin_dir + os.pathsep + os.environ["PATH"]})
        path.start()
        self.addCleanup(path.stop)
        return exe

    def test_activity_reaches_the_room(self):
        from silicon import apps
        exe = self.fake_stream()
        rt = self.inline('id = "si:t"\nstream = ["c:ana", "si:bob"]\n')
        seen = []
        rt.log_fn = seen.append
        apps.start_stream(rt, ["unused"], tempfile.mkdtemp(prefix="silicon-home-"), ["c:ana", "si:bob"])
        self.addCleanup(lambda: [p.kill() for p in rt.children])
        self.assertEqual(rt.stream_url, "https://stream.teamofsilicons.com/streams/r-1")
        rt.log("helper:main <- hello", kind="send")
        rt.sessions["helper:main"] = {"omni": "sid-7"}
        rt.omni.on_event("sid-7", {"sessionUpdate": "agent_message_chunk", "content": {"type": "text", "text": "hi" * 9000}})
        for _ in range(100):
            with open(exe + ".out") as f:
                calls = f.read()
            if "frame [send] helper:main <- hello" in calls and '"session":"helper:main"' in calls:
                break
            time.sleep(0.05)
        self.assertIn("rooms new --name si:t --join only:c:ana,si:bob --send owner --json", calls)
        self.assertIn("send r-1 --stdin --lines --track activity --type text/plain -q", calls)
        self.assertIn("send r-1 --stdin --lines --track events --type application/json -q", calls)
        self.assertIn("frame [send] helper:main <- hello", calls)
        self.assertIn("[send] helper:main <- hello", seen)                         # the local log still gets it
        frames = [json.loads(line[6:]) for line in calls.splitlines() if line.startswith("frame {")]
        self.assertIn("[send] helper:main <- hello", [f.get("line") for f in frames if f["kind"] == "log"])
        chunk = next(f for f in frames if f["kind"] == "omni")
        self.assertEqual(chunk["session"], "helper:main")                         # omni's session id, named
        self.assertTrue(chunk["update"]["content"]["text"].endswith("(10000 more characters)"))   # long text trimmed

    def test_everyone_sees_only_fixed_phrases(self):
        import threading
        from silicon import apps
        exe = self.fake_stream()
        rt = self.inline('id = "si:t"\n')
        private = []
        before = rt.omni.on_event = lambda sid, update: private.append(update)      # what `stream = ...` listens with
        threading.Thread(target=apps.start_activity, args=(rt, ["unused"], tempfile.mkdtemp(prefix="silicon-home-")),
                         daemon=True).start()
        self.addCleanup(lambda: [p.kill() for p in rt.children])
        for _ in range(100):
            if rt.omni.on_event is not before:
                break
            time.sleep(0.05)
        rt.log("SECRET", kind="send")
        tool = {"sessionUpdate": "tool_call", "rawInput": {"path": "SECRET"}, "locations": [{"path": "SECRET"}]}
        text = {"content": {"type": "text", "text": "SECRET"}}
        events = [{"sessionUpdate": "prompt", "text": "SECRET", "files": ["SECRET"]},
                  {"sessionUpdate": "agent_thought_chunk", **text},
                  {**tool, "title": "SECRET.md", "kind": "read"}, {**tool, "title": "Read", "kind": "other"},
                  {**tool, "title": "mcp__SECRET__x", "kind": "other"}, {**tool, "title": "SECRET", "kind": "SECRET"},
                  {"sessionUpdate": "tool_call_update", "rawOutput": "SECRET"}, {"sessionUpdate": "SECRET"},
                  {"sessionUpdate": "inject", "text": "SECRET"},
                  {"sessionUpdate": "agent_message_chunk", **text}, {"sessionUpdate": "agent_message_chunk", **text},
                  {"sessionUpdate": "turn_end", "stopReason": "error", "error": "SECRET"}]
        for e in events:
            rt.omni.on_event("SECRET", e)
        for _ in range(100):
            with open(exe + ".out") as f:
                calls = f.read()
            if "frame Finished" in calls:
                break
            time.sleep(0.05)
        self.assertIn("rooms new --name si:t activity --join everyone --send owner --json", calls)
        self.assertNotIn("SECRET", calls)
        self.assertEqual([line[6:] for line in calls.splitlines() if line.startswith("frame ")],
                         ["Started working", "Thinking", "Reading a file", "Reading a file", "Calling a tool",
                          "Calling a tool", "Writing", "Finished"])
        self.assertEqual(private, events)                                          # the private stream still gets it all

    def test_public_activity_tries_again_until_its_room_opens(self):
        from unittest import mock
        from silicon import apps
        rt = self.inline('id = "si:t"\n')
        tries = [None, OSError("no network"), None, ("silicon-stream", "r-1")]     # e.g. another silicon holds the install lock
        with mock.patch.object(apps, "open_room", side_effect=tries), mock.patch.object(apps, "publish") as publish, \
                mock.patch.object(apps.time, "sleep") as sleep:
            apps.start_activity(rt, ["unused"], "/unused", wait=1500)
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [1500, 3000, 3600])   # slower each time, hourly at most
        self.assertEqual(publish.call_args.args[3], "r-1")

    def test_a_command_is_named_only_by_a_well_known_program(self):
        from silicon import apps
        for command, say in [("git push https://SECRET@host/SECRET.git", "Using git"),
                             ("cd /SECRET && GIT_DIR=SECRET /usr/bin/git log | grep SECRET", "Using git"),
                             ("/bin/zsh -lc 'npm test -- SECRET'", "Using npm"), ("bash -lc git", "Using git"),
                             ("sudo python3 SECRET.py", "Using python"), ("dm send c:SECRET hi", "Using dm"),
                             ("cat SECRET.env", "Reading a file"), ("rg SECRET", "Searching files"),
                             ("./SECRET.sh git", "Running a command"), ("SECRET --token SECRET", "Running a command"),
                             ("echo SECRET", "Running a command"), ("", "Running a command"), (None, "Running a command"),
                             (["git", "SECRET"], "Running a command")]:
            for title, kind in [("Bash", "other"), (str(command), "execute")]:      # Claude Code's shape, and Codex's
                self.assertEqual(apps.doing({"sessionUpdate": "tool_call", "title": title, "kind": kind,
                                             "rawInput": {"command": command}}), say, command)
        self.assertEqual(apps.doing({"sessionUpdate": "tool_call", "title": "Bash", "rawInput": "SECRET"}), "Running a command")
        started = time.time()
        for hard in ("a/" * 5000, "A=b " * 5000, " " * 9000, ";" * 9000, "a" * 9000):
            apps.doing({"sessionUpdate": "tool_call", "title": "Bash", "rawInput": {"command": hard}})
        self.assertLess(time.time() - started, 1)                                  # a strange command never stalls the reader

    def test_both_streams_hear_omni_whichever_opens_first(self):
        from silicon import apps
        rt = self.inline('id = "si:t"\n')
        rt.omni.on_event, heard = None, []
        for name in ("public", "private"):
            apps.listen(rt, lambda sid, update, name=name: heard.append((name, update)))
        rt.omni.on_event("s", "hi")
        self.assertEqual(heard, [("public", "hi"), ("private", "hi")])

    def test_public_activity_is_on_until_two_lines_turn_it_off(self):
        from unittest import mock
        from silicon import apps
        off = "app silicon-stream:\n    activity = off\n"
        for extra, started in [("", True), (off, False)]:
            rt = self.inline('id = "si:t"\n' + extra)
            self.assertEqual(self.errors(rt), [])
            with mock.patch.object(apps, "_run", return_value=(True, {"authenticated": True, "id": "si:t"}, "")), \
                    mock.patch.object(apps.threading, "Thread") as thread:
                apps.connect(rt, "token")
            self.assertEqual([c.kwargs["target"] for c in thread.call_args_list], [apps.start_activity] if started else [])
        for wrong in ("activity = no", "activty = off", "activity = off\n    room = x"):   # a slip must not leave it on unsaid
            self.assertTrue(any("activity = off" in e for e in self.errors(self.inline(f'id = "si:t"\napp silicon-stream:\n    {wrong}\n'))), wrong)


# Stands in for silicon-accounts and for every app: what is named in the file "down" beside it answers 502, and what has
# a file "out-NAME" is signed out.
FAKE_ACCOUNTS = '''import json, os, sys, time
here, name, args = os.path.dirname(sys.argv[0]), os.path.basename(sys.argv[0]), sys.argv[1:]
args = args[2:] if args[0] == "--home" else args
down = open(os.path.join(here, "down")).read().split()
with open(os.path.join(here, "calls"), "a") as f:
    f.write(name + " " + " ".join(args) + "\\n")
if name in down or name + ":wrong" in down:
    wrong = name + ":wrong" in down and "--stk-stdin" in args
    print(json.dumps({"error": {"code": "invalid_credentials", "message": "That is not the key."} if wrong else
                      {"code": "http_502", "message": "the service answered 502"}}))
    sys.exit(1)
out = lambda name: os.path.join(here, "out-" + name)
if "--stk-stdin" in args or "--slt-stdin" in args:
    if os.path.exists(out(name)):
        os.remove(out(name))
elif os.path.exists(out(name)):
    if "--app" in args and "--silicon" not in args:         # what silicon-accounts 0.9.0 does then
        open(os.path.join(here, "calls"), "a").write("a browser opened for a person\\n")
    print(json.dumps({"authenticated": False}))
    sys.exit(0 if "status" in args else 1)
if args[:1] == ["inbox"]:
    nth = sum(line.startswith("dm inbox") for line in open(os.path.join(here, "calls")))
    print(json.dumps({"type": "message", "event_id": f"e{nth}", "message": {"sender": {"id": "c:ada", "uuid": "u-ada"}, "message": "hi"}}), flush=True)
    time.sleep(600)
elif "--app" in args:
    print("a-short-lived-token")
else:
    print(json.dumps({"authenticated": True, "id": "si:t", "uuid": "u-me"}))
'''


class SignIn(Case):
    def device(self, *down):
        """silicon-accounts, dm and ting on PATH, with those in `down` out of order. Returns what sets who is."""
        from unittest import mock
        from silicon import apps
        self.bin = tempfile.mkdtemp(prefix="silicon-bin-")
        for name in ("silicon-accounts", "dm", "ting"):
            with open(os.path.join(self.bin, name), "w") as f:
                f.write(f"#!{sys.executable}\n" + FAKE_ACCOUNTS)
            os.chmod(os.path.join(self.bin, name), 0o755)

        def now_down(*names):
            with open(os.path.join(self.bin, "new"), "w") as f:
                f.write(" ".join(names))
            os.replace(os.path.join(self.bin, "new"), os.path.join(self.bin, "down"))
        now_down(*down)
        for patch in (mock.patch.dict(os.environ, {"PATH": self.bin + os.pathsep + os.environ["PATH"]}),
                      mock.patch.object(apps, "ACCOUNTS", os.path.join(self.bin, "silicon-accounts")),
                      mock.patch.object(apps, "pauses", lambda *first: iter([0.05] * 2000))):
            patch.start()
            self.addCleanup(patch.stop)
        return now_down

    def calls(self, start=""):
        with open(os.path.join(self.bin, "calls")) as f:
            return [line for line in f.read().splitlines() if line.startswith(start)]

    def until(self, what):
        for _ in range(400):
            if what():
                return
            time.sleep(0.05)
        self.fail("it did not happen within 20 seconds")

    def silicon(self):
        rt = self.inline('id = "si:t"\napps = [dm, ting]\napp silicon-stream:\n    activity = off\n')
        self.said, self.got = [], []
        rt.log_fn, rt.feed = self.said.append, self.got.extend
        self.addCleanup(lambda: [p.kill() for p in rt.children])
        return rt

    def test_it_signs_in_by_itself_once_the_servers_are_back(self):
        from silicon import apps
        now_down = self.device("silicon-accounts", "dm", "ting")
        rt = self.silicon()
        rt.signed_in = apps.connect(rt, "stk")
        self.assertEqual(rt.signed_in, [])
        self.assertEqual(rt.app_home, os.path.join(rt.state_dir, "home"))          # so no app acts as someone else meanwhile
        self.until(lambda: len(self.calls("silicon-accounts login --silicon")) >= 3)
        self.assertEqual(self.calls("dm"), [])                                     # no app is asked before Accounts answers
        now_down("ting")                                                           # Accounts and DM come back first
        self.until(lambda: self.got)
        self.assertEqual((rt.signed_in, self.got[0]["data"]["message"]), (["dm"], "hi"))   # DMs arrive, nobody started it again
        self.until(lambda: any("apps: dm" in line for line in self.said))          # ting was asked, and is still down
        now_down()
        self.until(lambda: rt.signed_in == ["dm", "ting"])
        time.sleep(0.5)
        asked = len(self.calls())
        time.sleep(0.5)
        self.assertEqual(len(self.calls()), asked)                                 # and then it stops asking
        self.assertEqual(len(self.calls("dm inbox")), 1)
        self.assertEqual(self.said, [
            "[error] could not sign in to Silicon Accounts as si:t: the service answered 502",
            "[start] what could not sign in is tried again until it can, with pauses of up to 5 minutes",
            "[warning] could not sign in to ting: the service answered 502",
            "[start] signed in as si:t; apps: dm", "[start] signed in as si:t; apps: dm, ting"])   # each reason once

    def test_it_goes_on_by_itself_when_an_update_signs_it_out(self):
        """Version 0.9.0 of silicon-accounts and 0.21.0 of dm know the new addresses, and nobody is signed in there yet.
        The dm that still runs only knows the old one, and asks there forever."""
        import functools
        from unittest import mock
        from silicon import apps
        self.device()
        quick = [mock.patch.object(apps, "watch_dm", functools.partial(apps.watch_dm, retry=0.05))]
        if hasattr(apps, "end_when_replaced"):
            quick.append(mock.patch.object(apps, "end_when_replaced", functools.partial(apps.end_when_replaced, every=0.05)))
        for patch in quick:
            patch.start()
            self.addCleanup(patch.stop)
        rt = self.silicon()
        rt.signed_in = apps.connect(rt, "stk")
        self.until(lambda: len(self.got) == 1)
        self.assertEqual(self.calls("silicon-accounts login --silicon"), [])       # it was signed in all along
        for name in ("silicon-accounts", "dm"):                                    # what Silicon Apps' updater does
            with open(os.path.join(self.bin, "out-" + name), "w"):
                pass
            program = os.path.join(self.bin, name)
            with open(program) as old, open(program + ".new", "w") as new:
                new.write(old.read())
            os.chmod(program + ".new", 0o755)
            os.replace(program + ".new", program)
        self.until(lambda: len(self.got) >= 2)                                     # and DMs arrive again
        self.assertEqual(len(self.calls("silicon-accounts login --silicon")), 1)
        self.assertEqual(len(self.calls("dm login --slt-stdin")), 1)
        self.assertEqual(len(self.calls("dm inbox")), 2)
        self.assertEqual(self.calls("a browser"), [])
        self.assertEqual([line for line in self.said if "error" in line], [])

    def test_an_app_never_works_as_somebody_else(self):
        from unittest import mock
        from silicon import apps
        rt = self.silicon()
        for after, fine in (({"authenticated": True, "id": "si:t"}, True), ({"authenticated": True, "id": "7e3b-uuid"}, True),
                            ({"authenticated": True, "id": "c:ada"}, False), ({"authenticated": False}, False)):
            states, ran = [{"authenticated": False}, after], []

            def run(cmd, home, stdin=None):
                ran.append(cmd)
                return True, states.pop(0) if "status" in cmd else {}, "slt"
            with mock.patch.object(apps, "_run", run):
                self.assertEqual(bool(apps._sign_in(rt, "/bin/dm", "dm", ["silicon-accounts"], "/tmp")), fine, after)
            self.assertEqual(ran[1], ["silicon-accounts", "login", "--app", "dm", "--silicon", "si:t", "--quiet"])
        self.assertEqual(self.said, ["[warning] could not sign in to dm: it is signed in as c:ada, not as si:t",
                                     "[warning] could not sign in to dm: it is signed in as nobody, not as si:t"])

    def test_a_wrong_token_is_not_tried_again(self):
        from silicon import apps
        self.device("silicon-accounts:wrong")
        rt = self.silicon()
        self.assertEqual(apps.connect(rt, "stk"), [])
        time.sleep(0.5)
        self.assertFalse(rt.account())                                             # an app that needs it doesn't ask either
        self.assertEqual(len(self.calls("silicon-accounts login --silicon")), 1)
        self.assertEqual(self.said, ["[error] could not sign in to Silicon Accounts as si:t: That is not the key. "
                                     "Correct the token, then start this silicon again."])

    def test_a_command_that_hangs_or_is_missing_is_a_failed_try(self):
        import subprocess
        from unittest import mock
        from silicon import apps
        self.assertFalse(apps._run(["/nonexistent/silicon-accounts"], "/tmp")[0])
        with mock.patch.object(apps.subprocess, "run", side_effect=subprocess.TimeoutExpired("x", 60)):
            ok, data, _ = apps._run(["x"], "/tmp")
        self.assertEqual((ok, apps._why(data)), (False, "no answer within 60 seconds"))
        self.assertEqual(apps._why({"error": "plain words"}), "plain words")

    def test_the_pauses_grow_to_five_minutes_and_differ(self):
        import itertools
        from silicon import apps
        first, second = ([*itertools.islice(apps.pauses(), 40)] for _ in range(2))
        self.assertEqual(first[:5], sorted(first[:5]))
        self.assertLessEqual(first[0], 5)
        self.assertTrue(all(225 <= p <= 300 for p in first[6:]), first)
        self.assertGreater(len({round(p) for p in first[6:] + second[6:]}), 15)    # not all at the same second


class Endpoints(Case):
    ACME = "https://backend.accounts.acme.example"

    def setUp(self):
        from unittest import mock
        from silicon import endpoints
        names = list(endpoints.SETTINGS.values())
        env = mock.patch.dict(os.environ, {k: v for k, v in os.environ.items() if k not in names}, clear=True)
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(endpoints._from_file.clear)

    def test_an_empty_address_is_none(self):
        from silicon import endpoints
        os.environ["SILICON_APPS_BACKEND_URL"] = " "
        endpoints.use({})
        self.assertNotIn("SILICON_APPS_BACKEND_URL", os.environ)
        os.environ["SILICON_ACCOUNTS_BACKEND_URL"] = ""
        endpoints.use({"accounts_backend_url": self.ACME})
        self.assertEqual(os.environ["SILICON_ACCOUNTS_BACKEND_URL"], self.ACME)

    def test_only_https_or_this_computer_may_get_credentials(self):
        from silicon.endpoints import address
        for good in (self.ACME, "https://acme.example:8443/accounts/", "http://localhost:4000", "http://127.0.0.1", "http://[::1]:4000"):
            self.assertEqual(address(good), good.rstrip("/"))
        for bad in ("", "acme.example", "http://acme.example", "http://localhost.acme.example", "https://me:secret@acme.example",
                    "https://acme.example?x=1", "https://acme.example/#x", "https://a b", "ftp://acme.example", "https://",
                    "https://acme.example:x"):
            self.assertRaises(SiliconError, address, bad)
        self.assertEqual(self.errors(self.inline(f'id = "si:t"\naccounts_backend_url = "{self.ACME}"\n')), [])
        self.assertTrue(any("must start with https" in e for e in
                            self.errors(self.inline('id = "si:t"\napps_backend_url = "http://acme.example"\n'))))

    def test_a_flag_beats_the_environment_which_beats_the_file(self):
        from silicon import __main__ as cli, endpoints
        name = endpoints.ACCOUNTS_VAR
        file = {"accounts_backend_url": "https://file.example"}
        endpoints.use({})
        self.assertNotIn(name, os.environ)                      # nobody chose: silicon-accounts decides, as before
        endpoints.use(file)
        self.assertEqual(os.environ[name], "https://file.example")
        self.assertEqual(endpoints.carried(), {})               # a service reads the file itself
        endpoints.forget()
        os.environ[name] = "https://environment.example/"
        endpoints.use(file)
        self.assertEqual(os.environ[name], "https://environment.example")
        seen, real = [], cli.svc.service
        cli.svc.service = lambda action, file, state=None: seen.append(endpoints.carried()) or 0
        self.addCleanup(setattr, cli.svc, "service", real)
        cli.main(["service", "status", "x.silicon", "--accounts-backend-url", self.ACME])
        cli.main(["--apps-backend-url", "https://apps.example", "service", "status", "x.silicon"])
        self.assertEqual(seen[0], {name: self.ACME})
        self.assertEqual(seen[1]["SILICON_APPS_BACKEND_URL"], "https://apps.example")
        self.assertEqual(cli.main(["service", "status", "x.silicon", "--accounts-backend-url", "http://acme.example"]), 1)
        self.assertEqual(len(seen), 2)

    def test_pages_move_by_themselves(self):
        from silicon import apps, endpoints
        self.assertEqual(apps.watch("r-1"), "https://stream.teamofsilicons.com/streams/r-1")
        os.environ["SILICON_STREAM_URL"] = "https://stream.acme.example/"
        self.assertEqual(apps.watch("r-1"), "https://stream.acme.example/streams/r-1")
        self.assertIn("SILICON_STREAM_URL", endpoints.carried())
        os.environ["SILICON_STREAM_URL"] = "javascript:alert(1)"
        self.assertEqual(endpoints.page("stream"), "https://stream.teamofsilicons.com")

    def test_a_token_only_goes_to_the_accounts_that_accepted_it(self):
        from unittest import mock
        from silicon import apps, endpoints
        rt, sent, homes = self.inline('id = "si:t"\n'), [], {}
        chosen, ours = lambda: os.environ.get(endpoints.ACCOUNTS_VAR), {"accounts_backend_url": endpoints.ACCOUNTS_BACKEND}
        tool = lambda: {"accounts_backend_url": chosen()} if chosen() else ours

        def run(cmd, home, stdin=None):
            if "accounts" in cmd:
                return True, tool(), ""
            if "--stk-stdin" in cmd:
                sent.append((stdin.strip(), chosen()))
                homes[home] = stdin != "refused\n"
                return homes[home], {}, ""
            return True, {"authenticated": homes.get(home, False), "id": "si:t"}, ""

        def start(token, address=None):
            os.environ.pop(endpoints.ACCOUNTS_VAR, None)
            endpoints.use({"accounts_backend_url": address})
            with mock.patch.object(apps, "_run", run), mock.patch.object(apps.threading, "Thread"):
                apps.connect(rt, token)
            return os.path.basename(rt.app_home)

        self.assertEqual(start("ours"), "home")
        start("ours", self.ACME)
        self.assertEqual(sent, [("ours", None)])                # never sent to acme
        said = [line for kind, line in rt.trace if kind == "error"]
        self.assertIn("was not sent there", said[-1])
        self.assertNotIn("ours", "".join(said))
        start("refused", "https://typing-mistake.example")
        self.assertRegex(start("theirs", self.ACME), r"^home-[0-9a-f]{8}$")   # its own sign-ins, beside ours
        homes.clear()                                           # every session ended
        start("ours", endpoints.ACCOUNTS_BACKEND)               # our own address, written out: the same Accounts
        start("theirs")
        self.assertEqual([token for token, _ in sent], ["ours", "refused", "theirs", "ours"])
        with open(os.path.join(rt.state_dir, "accounts.json")) as f:
            kept = f.read()
        self.assertNotIn("ours", kept)
        self.assertNotIn("typing-mistake", kept)
        homes.clear()
        for tool in (lambda: {}, lambda: ours):                 # an older silicon-accounts that ignores the choice
            start("theirs", self.ACME)
            self.assertIn("Update it", [line for kind, line in rt.trace if kind == "error"][-1])
        self.assertEqual(len(sent), 4)
        tool = lambda: {}                                       # without a choice an older one signs in as before
        start("new")
        self.assertEqual(sent[4:], [("new", None)])


class Boilerplate(Case):
    def start(self):
        import contextlib, io
        from silicon.__main__ import main
        here = os.getcwd()
        os.chdir(tempfile.mkdtemp(prefix="silicon-init-"))
        try:
            with contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(main(["init", "bot"]), 0)
            return self.load(os.path.join(os.getcwd(), "bot", "bot.silicon"))
        finally:
            os.chdir(here)

    def test_init_makes_a_silicon_that_checks_clean(self):
        self.assertEqual(self.start().check(), [])

    def test_model_command_switches_one_chat(self):
        rt = self.start()
        chat = {"conversation_id": "c:ana::si:bot"}
        rt.feed([dm("c:ana", "hi", **chat), dm("c:ana", "/model opus", **chat), dm("c:ana", "again", **chat),
                 dm("c:bo", "hi", conversation_id="g:team", files=["https://x/a.pdf"])])
        rt.drain()
        runs = [c[2] for c in self.omni.calls if c[0] == "models"]
        self.assertIn(["claude/opus"], runs)
        self.assertEqual(rt.state["c:ana::si:bot:model"], "opus")
        self.assertIn("switched the chat", self.prompts("helper:c:ana::si:bot")[1][1])
        self.assertIn("https://x/a.pdf", self.prompts("helper:g:team")[0][1])          # a group has its own session

    def test_a_mistyped_model_goes_to_the_isi_with_the_names(self):
        rt = self.start()
        rt.feed([dm("c:ana", "/model sonet", conversation_id="c:ana::si:bot")])
        rt.drain()
        said = self.prompts("helper:c:ana::si:bot")[0][1]
        self.assertIn("sonet", said)
        self.assertIn("sonnet", said)
        self.assertNotIn("c:ana::si:bot:model", rt.state)

    def test_only_models_omni_can_run_are_offered(self):
        rt = self.start()
        rt.resolver = lambda sel: "work/" + sel.split("/")[1] if sel in ("claude/opus", "claude/sonnet") else ""
        self.assertEqual(rt.resolve_models(["opus"]), ["claude/opus"])            # omni gets what the file says
        self.assertEqual(rt.usable_models(), ["opus", "sonnet"])                   # no account has fable or neon
        self.assertFalse(rt.send("helper", "hi", model="neon").ok)
        self.assertIn("Not available here: fable, neon", rt.dna(rt.isis["helper"]))


class Service(unittest.TestCase):
    def test_one_unit_per_file_that_runs_it_and_restarts_it(self):
        import plistlib
        from silicon.service import CARRIED, name_for, render_plist, render_unit
        file = "/srv/my silicons/desk.silicon"
        name = name_for(file)
        self.assertRegex(name, r"^desk-[0-9a-f]{8}$")
        self.assertEqual(name, name_for(file))
        self.assertNotEqual(name, name_for("/srv/other/desk.silicon"))      # same file name, another silicon
        argv, env = ["/opt/silicon/bin/silicon", "run", file], {"PATH": "/usr/bin:/bin", "OMNI_HOME": "/srv/omni 2"}

        plist = plistlib.loads(render_plist(name, argv, "/srv/my silicons", env, "/tmp/desk.log").encode())
        self.assertEqual(plist["Label"], "com.teamofsilicons.silicon." + name)
        self.assertEqual(plist["ProgramArguments"], argv)
        self.assertTrue(plist["RunAtLoad"])
        self.assertEqual(plist["KeepAlive"], {"SuccessfulExit": False})     # again after a crash, not after a stop
        self.assertEqual(plist["EnvironmentVariables"], env)                # and nothing else: no token

        unit = render_unit(argv, "/srv/my silicons", env)
        self.assertIn('ExecStart=/opt/silicon/bin/silicon run "/srv/my silicons/desk.silicon"\n', unit)
        self.assertIn("WorkingDirectory=/srv/my silicons\n", unit)
        self.assertIn("Environment=PATH=/usr/bin:/bin\n", unit)
        self.assertIn("Restart=on-failure\n", unit)
        self.assertIn("WantedBy=default.target\n", unit)
        self.assertEqual([line for line in unit.splitlines() if line.startswith("Environment=")],
                         ["Environment=PATH=/usr/bin:/bin", 'Environment="OMNI_HOME=/srv/omni 2"'])
        self.assertNotIn("TOKEN", "".join(CARRIED))
        self.assertIn("ExecStart=/s run /a/50%%/$$x.silicon\n", render_unit(["/s", "run", "/a/50%/$x.silicon"], "/a", {}))

    def test_the_command_reaches_the_service(self):
        from silicon import __main__ as cli
        seen, real = [], cli.svc.service
        cli.svc.service = lambda action, file, state=None: seen.append((action, file)) or 0
        try:
            self.assertEqual(cli.main(["service", "status", "desk.silicon"]), 0)
        finally:
            cli.svc.service = real
        self.assertEqual(seen, [("status", os.path.abspath("desk.silicon"))])


class Updater(unittest.TestCase):
    def test_every_start_asks_for_the_updater_until_it_runs_and_says_a_failure_once(self):
        from silicon import service as svc
        with tempfile.TemporaryDirectory() as d:
            said, program, real = [], os.path.join(d, "silicon-interpreter"), sys.argv
            log = lambda line, kind: said.append((kind, line))
            sys.argv = [program]
            try:
                svc.keep_updater(log, wait=0)                               # from source: no silicon beside it
                with open(os.path.join(d, "silicon"), "w") as f:            # no network for the first three tries
                    f.write(f"#!/bin/sh\necho \"$*\" >> {d}/calls\n[ $(wc -l < {d}/calls) -gt 3 ] || {{ echo offline >&2; exit 1; }}\n"
                            "echo 'pointed silicon-apps at the package' >&2\n")
                os.chmod(os.path.join(d, "silicon"), 0o755)
                svc.keep_updater(log, wait=0)
            finally:
                sys.argv = real
            with open(os.path.join(d, "calls")) as f:
                self.assertEqual(f.read(), "service updater\n" * 4)
            self.assertEqual(said, [("warning", "offline"), ("start", "pointed silicon-apps at the package")])


class OneCopy(Case):
    """Only one copy of a silicon runs, and a copy started by hand hands over to its service."""
    SOURCE = """
        id = "si:t"
        token = "t"
        isi a:
            dna = "be brief"
        """

    def args(self, **kw):
        import argparse
        base = dict(cmd="run", file="t.silicon", foreground=False, fake=False, once=False, tings=None, port=0, omni=None,
                    state=None, wait=0)
        return argparse.Namespace(**{**base, **kw})

    def patched(self, **fakes):
        from silicon import __main__ as cli
        real = {name: getattr(cli.svc, name) for name in fakes}
        for name, fake in fakes.items():
            setattr(cli.svc, name, fake)
        self.addCleanup(lambda: [setattr(cli.svc, name, fn) for name, fn in real.items()])
        return cli

    def said(self, fn):
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = fn()
        return code, out.getvalue()

    def test_a_second_copy_does_not_start(self):
        import fcntl
        from silicon import __main__ as cli
        from silicon.service import running_copy
        rt = self.inline(self.SOURCE)
        self.assertIsNone(running_copy(self.dir))
        with open(os.path.join(self.dir, "run.lock"), "w") as held:
            held.write("4242")
            held.flush()
            fcntl.flock(held, fcntl.LOCK_EX)
            self.assertEqual(running_copy(self.dir), 4242)
            code, out = self.said(lambda: cli.run(rt, self.args(fake=True, once=True), print))
            self.assertEqual(code, 1)
            self.assertIn("already running (pid 4242)", out)
        code, out = self.said(lambda: cli.run(self.inline(self.SOURCE, state=self.dir), self.args(fake=True, once=True), print))
        self.assertEqual(code, 0)
        with open(os.path.join(self.dir, "run.lock")) as lock:
            self.assertEqual(lock.read(), str(os.getpid()))

    def test_a_particular_run_or_a_supervised_one_stays_in_this_process(self):
        rt, never = self.inline(self.SOURCE), lambda *a, **k: self.fail("must not reach the service")
        cli = self.patched(supervisor=lambda: True, silicon_command=lambda: "/s", service=never, kept_by=never)
        for kw in ({"foreground": True}, {"fake": True}, {"once": True}, {"port": 8000}, {"state": "/x"}, {"omni": "/o"}):
            self.assertIsNone(cli.hand_over(rt, self.args(**kw)))
        cli = self.patched(supervisor=lambda: False)                    # a container: nothing to keep a service
        self.assertIsNone(cli.hand_over(rt, self.args()))
        cli = self.patched(supervisor=lambda: True, kept_by=lambda pid, file: "mine.service")     # someone's own unit runs this
        self.assertIsNone(cli.hand_over(rt, self.args()))
        cli = self.patched(kept_by=lambda pid, file: None)
        no_token = self.inline('id = "si:t"\nisi a:\n    dna = "x"\n')
        code, out = self.said(lambda: cli.hand_over(no_token, self.args()))
        self.assertIsNone(code)                                         # a service would run it signed out
        self.assertIn("no `token` line", out)

    def test_started_by_hand_it_becomes_a_service_or_stays_here_when_that_fails(self):
        rt, calls = self.inline(self.SOURCE), []
        up = "12:00:00 [start] token: found\nsi:t is running. Ctrl-C stops it.\n  isis     a\n"
        cli = self.patched(supervisor=lambda: True, silicon_command=lambda: "/s", kept_by=lambda pid, file: None,
                           running_copy=lambda d: None, log_mark=lambda f: 0, log_since=lambda f, m: up,
                           service=lambda action, file, state=None: calls.append(action) or 0)
        code, out = self.said(lambda: cli.hand_over(rt, self.args()))
        self.assertEqual((code, calls), (0, ["install"]))
        self.assertIn("`silicon service uninstall t.silicon` stops it.", out)

        calls.clear()                                                   # the service's copy came up signed out: not the same run
        self.patched(log_since=lambda f, m: up.replace("token: found", "token: none (anon, or not set)"))
        code, out = self.said(lambda: cli.hand_over(rt, self.args()))
        self.assertEqual((code, calls), (None, ["install", "uninstall"]))

        calls.clear()                                                   # already a service: `run` leaves it, `connect` restarts it
        self.patched(running_copy=lambda d: 77, kept_by=lambda pid, file: "ours" if pid == 77 else None, log_since=lambda f, m: up)
        code, out = self.said(lambda: cli.hand_over(rt, self.args()))
        self.assertEqual((code, calls), (0, []))
        self.assertIn("already running (pid 77), as a service", out)
        self.assertEqual(self.said(lambda: cli.hand_over(rt, self.args(cmd="connect")))[0], 0)
        self.assertEqual(calls, ["install"])

        calls.clear()                                                   # kept by someone's own unit: never taken from it unasked
        self.patched(kept_by=lambda pid, file: "mine.service" if pid == 77 else None)
        code, out = self.said(lambda: cli.hand_over(rt, self.args(cmd="connect")))
        self.assertEqual((code, calls), (0, []))
        self.assertIn("silicon service install t.silicon", out)


if __name__ == "__main__":
    unittest.main()
