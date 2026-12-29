use super::*;
use std::io::{BufRead, BufReader, Write};

struct Fixture {
    runtime: Arc<Runtime>,
    connected: Arc<Connected>,
    worker: Arc<Worker>,
}

impl Fixture {
    fn new() -> Self {
        let mut cfg: Config = serde_json::from_value(json!({
            "silicon": {"id": "receipt-tests"},
            "isi": {"udd": {}}, "access": {}, "flow": []
        }))
        .unwrap();
        cfg.home = std::env::temp_dir().join(format!("silicon-receipts-{}", Uuid::new_v4()));
        cfg.generation = Uuid::new_v4();
        state::private_dir(&cfg.home).unwrap();
        cfg.path = cfg.home.join("silicon.yaml");
        fs::write(
            &cfg.path,
            "silicon:\n  id: receipt-tests\nisi: {}\naccess: {}\nflow: []\n",
        )
        .unwrap();
        let connected = Arc::new(Connected {
            ting: crate::ting::Inbox::new(&cfg).unwrap(),
            outbox: crate::outbox::Outbox::new(&cfg).unwrap(),
            app_settings: RwLock::new(cfg.clone()),
            generation: cfg.generation,
            cfg,
            pending_outgoing: Mutex::new(HashMap::new()),
            workers: Mutex::new(BTreeMap::new()),
            enabled: AtomicBool::new(true),
            beats: Mutex::new(BTreeMap::new()),
            beats_changed: AtomicBool::new(false),
            beats_file: Mutex::new(None),
            reported: Mutex::new(HashMap::new()),
        });
        let runtime = Runtime::new("http://unused.invalid".into());
        let record = Session::new("udd", None, "receipt test", false, false);
        let worker = Arc::new(Worker {
            connected: Arc::downgrade(&connected),
            runtime: Arc::downgrade(&runtime),
            session_id: record.session_id,
            state: Mutex::new(WorkerState::new(record)),
            client: Mutex::new(None),
            daemon: Mutex::new(None),
            capability: String::new(),
            stopped: AtomicBool::new(false),
            retired: AtomicBool::new(false),
            paused: AtomicBool::new(false),
            availability_busy: AtomicBool::new(false),
            listener_epoch: AtomicUsize::new(0),
        });
        connected
            .workers
            .lock()
            .unwrap()
            .insert(worker.session_id, worker.clone());
        Self {
            runtime,
            connected,
            worker,
        }
    }

    fn send(&self, message: &str, after_seq: i64, client: Client) -> Sent {
        let mut state = self.worker.state.lock().unwrap();
        let dispatch = pending(message, after_seq);
        let sent = Sent {
            session: state.record.clone(),
            id: dispatch.id,
            receipt: dispatch.receipt.clone(),
            worker: Arc::downgrade(&self.worker),
            client,
            accepted: false,
        };
        state.pending.push(dispatch);
        state.record.status = "running".into();
        sent
    }
}

impl Drop for Fixture {
    fn drop(&mut self) {
        fs::remove_dir_all(&self.connected.cfg.home).unwrap();
    }
}

fn pending(message: &str, after_seq: i64) -> Dispatch {
    Dispatch {
        id: Uuid::new_v4(),
        message: message.into(),
        started_seq: None,
        after_seq,
        receipt: Arc::new(SendReceipt {
            result: Mutex::new(None),
            changed: Condvar::new(),
            deadline: Instant::now(),
        }),
        origin: None,
        heartbeat: false,
    }
}

fn event(kind: &str, seq: i64, text: &str) -> Event {
    let mut event = Event::new(kind).saying(text);
    event.seq = seq;
    event.turn = 0;
    event
}

fn history(events: Vec<Event>) -> (Client, thread::JoinHandle<Request>) {
    let (ours, mut theirs) = UnixStream::pair().unwrap();
    theirs
        .set_read_timeout(Some(Duration::from_secs(5)))
        .unwrap();
    let client = Client::from_stream(ours).unwrap();
    let server = thread::spawn(move || {
        let mut line = String::new();
        BufReader::new(theirs.try_clone().unwrap())
            .read_line(&mut line)
            .unwrap();
        let request: Request = serde_json::from_str(&line).unwrap();
        assert_eq!(request.op, "events", "receipt recovery must not resend");
        writeln!(
            theirs,
            "{}",
            json!({
                "id": request.id, "ok": true, "result": {"events": events}
            })
        )
        .unwrap();
        request
    });
    (client, server)
}

fn commands(replies: Vec<(&'static str, Value)>) -> (Client, thread::JoinHandle<Vec<Request>>) {
    let (ours, mut theirs) = UnixStream::pair().unwrap();
    theirs
        .set_read_timeout(Some(Duration::from_secs(5)))
        .unwrap();
    let client = Client::from_stream(ours).unwrap();
    let server = thread::spawn(move || {
        let mut reader = BufReader::new(theirs.try_clone().unwrap());
        replies
            .into_iter()
            .map(|(op, result)| {
                let mut line = String::new();
                reader.read_line(&mut line).unwrap();
                let request: Request = serde_json::from_str(&line).unwrap();
                assert_eq!(request.op, op);
                writeln!(
                    theirs,
                    "{}",
                    json!({"id":request.id,"ok":true,"result":result})
                )
                .unwrap();
                request
            })
            .collect()
    });
    (client, server)
}

#[test]
fn internet_pause_keeps_dispatch_and_resumes_same_session_once() {
    let fixture = Fixture::new();
    let (client, stopped) = commands(vec![("stop", json!({"stopped":true}))]);
    let sent = fixture.send("original task", 0, client.clone());
    *fixture.worker.client.lock().unwrap() = Some(client);
    fixture
        .worker
        .on_event(0, event(Event::START, 1, "original task"), false, 0)
        .unwrap();
    fixture
        .runtime
        .availability_changed(crate::availability::Change {
            paused: true,
            internet: true,
            system: false,
        });
    fixture.worker.sync_availability().unwrap();
    assert_eq!(
        stopped.join().unwrap()[0].session,
        Some(fixture.worker.session_id.to_string())
    );
    assert!(fixture.worker.paused.load(Ordering::SeqCst));
    assert!(!fixture.worker.stopped.load(Ordering::SeqCst));
    assert!(fixture.worker.client.lock().unwrap().is_none());
    fixture
        .worker
        .on_event(0, event(Event::END, 2, "interrupted"), true, 0)
        .unwrap();
    assert_eq!(fixture.worker.state.lock().unwrap().pending[0].id, sent.id);
    assert!(fixture.worker.state.lock().unwrap().finished.is_empty());
    assert!(!fixture.worker.retire_if_idle().unwrap());

    // Model the newly opened transport: the session and original dispatch stay identical.
    let (client, resumed) = commands(vec![
        ("status", json!({"snapshot":{"seq":3}})),
        ("send", json!({"accepted":true})),
    ]);
    *fixture.worker.client.lock().unwrap() = Some(client);
    fixture
        .runtime
        .availability_changed(crate::availability::Change {
            paused: false,
            internet: true,
            system: false,
        });
    fixture.worker.sync_availability().unwrap();
    fixture.worker.sync_availability().unwrap();
    let requests = resumed.join().unwrap();
    assert_eq!(
        requests[1].session,
        Some(fixture.worker.session_id.to_string())
    );
    assert_eq!(
        requests[1].text.as_deref(),
        Some("internet is back now, continue")
    );
    assert!(!fixture.worker.paused.load(Ordering::SeqCst));
    let state = fixture.worker.state.lock().unwrap();
    assert_eq!(state.pending.len(), 2);
    assert_eq!(state.pending[0].id, sent.id);
}

#[test]
fn rejected_recovery_drops_dead_transport_without_ending_session() {
    let fixture = Fixture::new();
    fixture.worker.paused.store(true, Ordering::SeqCst);
    fixture
        .runtime
        .availability_changed(crate::availability::Change {
            paused: false,
            internet: false,
            system: true,
        });
    let (client, server) = commands(vec![
        ("status", json!({"snapshot":{"seq":3}})),
        ("send", json!({"accepted":false})),
        ("stop", json!({"stopped":true})),
    ]);
    *fixture.worker.client.lock().unwrap() = Some(client);
    assert!(fixture.worker.sync_availability().is_err());
    let requests = server.join().unwrap();
    assert_eq!(
        requests[1].text.as_deref(),
        Some("system is awake now, continue")
    );
    assert!(fixture.worker.paused.load(Ordering::SeqCst));
    assert!(!fixture.worker.stopped.load(Ordering::SeqCst));
    assert!(fixture.worker.client.lock().unwrap().is_none());
    assert!(fixture.worker.state.lock().unwrap().pending.is_empty());
}

#[test]
fn old_listener_cannot_fail_paused_or_resumed_worker() {
    let fixture = Fixture::new();
    fixture
        .worker
        .state
        .lock()
        .unwrap()
        .pending
        .push(pending("work", 0));
    let lock = fixture.worker.client.lock().unwrap();
    let worker = fixture.worker.clone();
    let failing = thread::spawn(move || worker.fail_listener(0, "old stream closed"));
    fixture.worker.listener_epoch.store(1, Ordering::SeqCst);
    fixture.worker.paused.store(true, Ordering::SeqCst);
    drop(lock);
    failing.join().unwrap();
    fixture.worker.paused.store(false, Ordering::SeqCst);
    fixture
        .worker
        .fail_listener(0, "late old failure after resume");
    fixture
        .worker
        .on_event(0, event(Event::END, 2, "late old completion"), true, 0)
        .unwrap();
    assert!(!fixture.worker.stopped.load(Ordering::SeqCst));
    assert_eq!(fixture.worker.state.lock().unwrap().pending.len(), 1);
    assert!(fixture.worker.state.lock().unwrap().finished.is_empty());
}

#[test]
fn unavailable_runtime_holds_work_and_update_restart_but_allows_shutdown() {
    let fixture = Fixture::new();
    fixture
        .runtime
        .availability_changed(crate::availability::Change {
            paused: true,
            internet: true,
            system: true,
        });
    assert!(!fixture.runtime.begin_restart_if_idle());
    let runtime = fixture.runtime.clone();
    let connected = fixture.connected.clone();
    let (done, result) = mpsc::channel();
    let waiting = thread::spawn(move || done.send(runtime.wait_available(&connected)).unwrap());
    assert!(result.recv_timeout(Duration::from_millis(30)).is_err());
    fixture.runtime.stopping.store(true, Ordering::SeqCst);
    assert!(result
        .recv_timeout(Duration::from_secs(1))
        .unwrap()
        .is_err());
    waiting.join().unwrap();
}

#[test]
fn an_idle_inbox_handles_a_batch_at_once_and_ends_with_its_connection() {
    let fixture = Fixture::new();
    fixture.runtime.start_inbox(&fixture.connected);
    let soon = |what: &str, ready: &dyn Fn() -> bool| {
        let started = Instant::now();
        while !ready() {
            assert!(
                started.elapsed() < Duration::from_secs(10),
                "{what}: {:?}",
                fixture.connected.reported.lock().unwrap()
            );
            thread::sleep(Duration::from_millis(10));
        }
    };
    let queue = fixture.connected.ting.queue_directory();
    let waiting = || {
        fs::read_dir(&queue).map_or(0, |files| {
            files
                .flatten()
                .filter(|file| file.path().extension().is_some_and(|kind| kind == "json"))
                .count()
        })
    };
    // More than one at a time, and again after it went to sleep.
    for round in 0..2 {
        for n in 0..3 {
            let batch = json!({"event": format!("{round}-{n}")});
            fixture.connected.ting.accept(batch).unwrap();
        }
        assert!(round == 0 || waiting() > 0);
        fixture.runtime.work.beat();
        soon("the batches wait", &|| waiting() == 0);
        thread::sleep(Duration::from_millis(100));
    }
    let threads = Arc::strong_count(&fixture.runtime.work);
    fixture.connected.enabled.store(false, Ordering::SeqCst);
    fixture.runtime.work.beat();
    soon("the inbox goes on", &|| {
        Arc::strong_count(&fixture.runtime.work) < threads
    });
}

#[test]
fn work_starts_only_after_a_fresh_internet_check() {
    let fixture = Fixture::new();
    let old = Instant::now().checked_sub(FRESH);
    *fixture.runtime.checked.lock().unwrap() = Some(old.expect("a machine up for seconds"));
    let looks = fixture.runtime.look.count();
    let (runtime, connected) = (fixture.runtime.clone(), fixture.connected.clone());
    let (done, result) = mpsc::channel();
    let waiting = thread::spawn(move || done.send(runtime.wait_available(&connected)).unwrap());
    assert!(result.recv_timeout(Duration::from_millis(60)).is_err());
    assert!(fixture.runtime.asked.load(Ordering::SeqCst));
    assert_eq!(fixture.runtime.look.count(), looks + 1);
    // What the monitor does after its check.
    *fixture.runtime.checked.lock().unwrap() = Some(Instant::now());
    result
        .recv_timeout(Duration::from_secs(1))
        .unwrap()
        .unwrap();
    waiting.join().unwrap();
}

#[test]
fn the_scheduler_sleeps_until_the_next_heartbeat() {
    let mut cfg = Config::clone(&Fixture::new().connected.cfg);
    cfg.isi = serde_json::from_value(json!({
        "udd": {"heartbeat": {"next": "10m", "message": "x"}}, "quiet": {}
    }))
    .unwrap();
    let fixture = Fixture::new();
    let connected = Arc::new(Connected {
        ting: crate::ting::Inbox::new(&fixture.connected.cfg).unwrap(),
        outbox: crate::outbox::Outbox::new(&fixture.connected.cfg).unwrap(),
        app_settings: RwLock::new(cfg.clone()),
        generation: cfg.generation,
        cfg,
        pending_outgoing: Mutex::new(HashMap::new()),
        workers: Mutex::new(BTreeMap::new()),
        enabled: AtomicBool::new(true),
        beats: Mutex::new(BTreeMap::new()),
        beats_changed: AtomicBool::new(false),
        beats_file: Mutex::new(None),
        reported: Mutex::new(HashMap::new()),
    });
    let scheduler = Scheduler::default();
    assert_eq!(scheduler.nap(&fixture.runtime), LONGEST_NAP);
    let silicons = &fixture.runtime.silicons;
    silicons
        .write()
        .unwrap()
        .insert("s".into(), connected.clone());
    assert_eq!(scheduler.nap(&fixture.runtime), Duration::from_secs(1));
    let beat = |seconds| Beat {
        due: Utc::now() + chrono::Duration::seconds(seconds),
        every_seconds: 600.0,
        next: "10m".into(),
    };
    let due = |seconds| {
        let beats = &connected.beats;
        beats.lock().unwrap().insert("udd".into(), beat(seconds));
        scheduler.nap(&fixture.runtime)
    };
    assert_eq!(due(300), LONGEST_NAP);
    assert!((Duration::from_secs(18)..=Duration::from_secs(20)).contains(&due(20)));
    assert_eq!(due(-5), Duration::from_millis(50));
}

#[test]
fn expired_receipt_recovers_durable_start_without_the_send_lock() {
    let fixture = Fixture::new();
    let (client, server) = history(vec![event(Event::START, 6, "Heyy\n")]);
    let sent = fixture.send("Heyy\n", 5, client);
    let _sending = fixture.worker.client.lock().unwrap();
    sent.wait_started().unwrap();
    let request = server.join().unwrap();
    assert_eq!(request.from, Some(6));
    assert_eq!(request.session, Some(fixture.worker.session_id.to_string()));
    assert_eq!(
        fixture.worker.state.lock().unwrap().pending[0].started_seq,
        Some(6)
    );
}

#[test]
fn accepted_delivery_settles_without_awaiting_a_mid_turn_receipt() {
    let fixture = Fixture::new();
    let (ours, theirs) = UnixStream::pair().unwrap();
    let mut sent = fixture.send("Heyy\n", 5, Client::from_stream(ours).unwrap());
    sent.accepted = true;
    sent.settle().unwrap();
    theirs.set_nonblocking(true).unwrap();
    let mut asked = [0; 1];
    assert!(
        (&theirs).read(&mut asked).is_err(),
        "an accepted delivery must not query Omni for its receipt"
    );
    // The receipt still settles the dispatch's reply when the provider takes it.
    fixture
        .worker
        .on_event(0, event(Event::INJECTED, 6, "Heyy\n"), false, 0)
        .unwrap();
    assert_eq!(
        fixture.worker.state.lock().unwrap().pending[0].started_seq,
        Some(6)
    );
}

#[test]
fn missing_durable_receipt_stays_uncertain_without_resending() {
    let fixture = Fixture::new();
    let (client, server) = history(vec![event(Event::TEXT, 6, "response")]);
    let sent = fixture.send("Heyy", 5, client);
    assert!(sent.settle().unwrap_err().is::<ReceiptPending>());
    server.join().unwrap();
    assert!(fixture.worker.state.lock().unwrap().pending[0]
        .started_seq
        .is_none());
}

#[test]
fn uncertain_delivery_after_restart_never_dispatches_again() {
    let fixture = Fixture::new();
    let error = fixture
        .runtime
        .deliver_outgoing(
            &fixture.connected,
            "old-run/0",
            &flow::Delivery {
                isi: "not-configured".into(),
                session_id: None,
                message: "already accepted".into(),
            },
            true,
        )
        .unwrap_err();
    assert!(error.is::<crate::outbox::AwaitingReceipt>());
    assert!(fixture
        .connected
        .pending_outgoing
        .lock()
        .unwrap()
        .is_empty());
}

#[test]
fn missing_earlier_duplicate_is_recovered_before_later_live_receipt() {
    let fixture = Fixture::new();
    let later = event(Event::INJECTED, 7, "same");
    let (client, server) = history(vec![event(Event::START, 6, "same"), later.clone()]);
    let first = fixture.send("same", 5, client.clone());
    let second = fixture.send("same", 6, client.clone());
    fixture.worker.on_event(0, later.clone(), false, 0).unwrap();
    assert!(first.receipt.wait().unwrap_err().is::<ReceiptPending>());
    assert!(second.receipt.wait().unwrap_err().is::<ReceiptPending>());
    fixture.worker.recover_receipts(&client, 7).unwrap();
    fixture.worker.on_event(0, later, false, 0).unwrap();
    server.join().unwrap();
    first.receipt.wait().unwrap();
    second.receipt.wait().unwrap();
    let state = fixture.worker.state.lock().unwrap();
    assert_eq!(state.pending[0].started_seq, Some(6));
    assert_eq!(state.pending[1].started_seq, Some(7));
}

#[test]
fn only_new_nonlate_receipts_confirm_each_duplicate_once() {
    let mut state = WorkerState::new(Session::new("udd", None, "test", false, false));
    state.pending = vec![pending("same", 5), pending("same", 5)];
    for ignored in [
        event(Event::START, 5, "same"),
        event(Event::START, 6, "other"),
        event(Event::TEXT, 6, "same"),
        event(Event::END, 6, "same"),
        event(Event::CONFIG, 6, "same"),
        event(Event::START, 6, "same").with("late", true),
    ] {
        state.confirm_receipt(&ignored);
    }
    assert!(state
        .pending
        .iter()
        .all(|dispatch| dispatch.started_seq.is_none()));
    let first = event(Event::START, 6, "same");
    state.confirm_receipt(&first);
    state.confirm_receipt(&first);
    assert_eq!(state.pending[0].started_seq, Some(6));
    assert!(state.pending[1].started_seq.is_none());
    state.confirm_receipt(&event(Event::INJECTED, 7, "same"));
    assert_eq!(state.pending[1].started_seq, Some(7));
}

#[test]
fn receipt_recovered_after_idle_end_retires_finished_work() {
    let fixture = Fixture::new();
    let (client, server) = history(vec![event(Event::START, 6, "Heyy")]);
    let sent = fixture.send("Heyy", 5, client);
    fixture.worker.state.lock().unwrap().pending[0].heartbeat = true;
    fixture
        .worker
        .on_event(0, event(Event::TEXT, 7, "done"), false, 0)
        .unwrap();
    fixture
        .worker
        .on_event(0, event(Event::END, 8, ""), true, 0)
        .unwrap();
    assert!(heartbeat_unfinished(&fixture.connected, "udd", None));
    sent.wait_started().unwrap();
    server.join().unwrap();
    assert!(!heartbeat_unfinished(&fixture.connected, "udd", None));
    fixture.worker.finish_deliveries().unwrap();
    let state = fixture.worker.state.lock().unwrap();
    assert!(state.pending.is_empty());
    assert!(state.finished.is_empty());
    assert_eq!(state.record.status, "idle");
}

#[test]
fn older_end_cannot_finish_a_newer_dispatch_learned_from_history() {
    let fixture = Fixture::new();
    let (client, server) = history(vec![
        event(Event::START, 6, "first"),
        event(Event::START, 8, "second"),
    ]);
    fixture.send("first", 5, client.clone());
    let second = fixture.send("second", 7, client.clone());
    fixture.worker.recover_receipts(&client, i64::MAX).unwrap();
    server.join().unwrap();
    fixture
        .worker
        .on_event(0, event(Event::END, 7, ""), true, 0)
        .unwrap();
    {
        let state = fixture.worker.state.lock().unwrap();
        assert_eq!(state.pending.len(), 1);
        assert_eq!(state.pending[0].id, second.id);
        assert!(state.turn_open);
        assert_eq!(state.record.status, "running");
    }
    fixture
        .worker
        .on_event(0, event(Event::END, 9, ""), true, 0)
        .unwrap();
    assert!(fixture.worker.state.lock().unwrap().pending.is_empty());
}

#[test]
fn delayed_receipts_keep_the_reply_from_their_own_completed_turn() {
    let mut state = WorkerState::new(Session::new("udd", None, "test", false, false));
    state.pending = vec![pending("first", 5), pending("second", 8)];
    state.finished.insert(8, "first reply".into());
    state.finished.insert(11, "second reply".into());
    state.confirm_receipt(&event(Event::START, 9, "second"));
    let finished = state.take_finished();
    assert_eq!(finished.len(), 1);
    assert_eq!(finished[0].1, "second reply");
    assert_eq!(state.finished.len(), 2);
    state.confirm_receipt(&event(Event::START, 6, "first"));
    let finished = state.take_finished();
    assert_eq!(finished.len(), 1);
    assert_eq!(finished[0].1, "first reply");
    assert!(state.finished.is_empty());
    assert!(state.pending.is_empty());
}
