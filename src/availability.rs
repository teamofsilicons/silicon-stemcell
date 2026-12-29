//! Internet reachability and the short settling period after a system wake.

use std::io;
use std::time::{Duration, SystemTime};

const STABLE: Duration = Duration::from_secs(15);
/// How often the internet is checked while nothing works and nothing settles.
const IDLE_CHECK: Duration = Duration::from_secs(60);
const PROBE_TIMEOUT: Duration = Duration::from_secs(2);
const SLEEP_SLOP: Duration = Duration::from_millis(250);
const WSL_POLL_GAP: Duration = Duration::from_secs(10);
const PROBES: [&str; 2] = [
    "https://connectivitycheck.gstatic.com/generate_204",
    "https://cp.cloudflare.com/generate_204",
];

/// Reasons accumulate during an interruption; a ready change clears them together.
#[derive(Clone, Copy, Debug, PartialEq, Eq)]
pub(crate) struct Change {
    pub paused: bool,
    pub internet: bool,
    pub system: bool,
}

struct State {
    change: Change,
    online_since: Option<Duration>,
    awake_since: Option<Duration>,
}

impl State {
    fn new() -> Self {
        Self {
            change: Change {
                paused: true,
                internet: false,
                system: false,
            },
            online_since: None,
            awake_since: None,
        }
    }

    fn woke(&mut self, now: Duration) -> Change {
        self.change.paused = true;
        self.change.system = true;
        self.awake_since = Some(now);
        // A successful check before sleep says nothing about the new connection.
        self.online_since = None;
        self.change
    }

    fn sample(&mut self, now: Duration, reachable: bool) -> Option<Change> {
        if !reachable {
            self.online_since = None;
            let changed = !self.change.paused || !self.change.internet;
            self.change.paused = true;
            self.change.internet = true;
            return changed.then_some(self.change);
        }
        let online_since = *self.online_since.get_or_insert(now);
        let awake_long_enough = self
            .awake_since
            .is_none_or(|since| now.saturating_sub(since) >= STABLE);
        if self.change.paused && now.saturating_sub(online_since) >= STABLE && awake_long_enough {
            let recovered = Change {
                paused: false,
                ..self.change
            };
            self.change = Change {
                paused: false,
                internet: false,
                system: false,
            };
            self.awake_since = None;
            return Some(recovered);
        }
        None
    }
}

/// Poll approximately once a second from the interpreter's monitor thread. That notices a
/// wake; a request to the internet is made only when one is due.
pub(crate) struct Monitor {
    state: State,
    clocks: Clocks,
    reachable: Box<dyn FnMut() -> bool + Send>,
    /// When the internet was last checked, in awake time.
    checked: Option<Duration>,
    initial: bool,
    wsl: bool,
}

impl Monitor {
    pub fn new() -> io::Result<Self> {
        let agent = ureq::Agent::config_builder()
            .http_status_as_error(false)
            .max_redirects(0)
            .timeout_global(Some(PROBE_TIMEOUT))
            .build()
            .new_agent();
        Self::with(move || {
            PROBES.iter().any(|url| {
                agent
                    .get(*url)
                    .call()
                    .is_ok_and(|response| response.status().as_u16() == 204)
            })
        })
    }

    fn with(reachable: impl FnMut() -> bool + Send + 'static) -> io::Result<Self> {
        Ok(Self {
            state: State::new(),
            clocks: Clocks::read()?,
            reachable: Box::new(reachable),
            checked: None,
            initial: true,
            wsl: cfg!(target_os = "linux")
                && std::fs::read_to_string("/proc/sys/kernel/osrelease")
                    .is_ok_and(|release| release.to_ascii_lowercase().contains("microsoft")),
        })
    }

    /// `working`: an ISI works, or work is about to start. The internet is then checked now,
    /// as it is while paused; otherwise once a minute.
    pub fn poll(&mut self, working: bool) -> io::Result<Option<Change>> {
        if self.initial {
            self.initial = false;
            return Ok(Some(self.state.change));
        }
        // Return the pause before making a network call, so wake handling is prompt.
        if let Some(change) = self.check_wake()? {
            return Ok(Some(change));
        }
        if !self.due(working) {
            return Ok(None);
        }
        let reachable = (self.reachable)();
        // Sleep may have happened while a request was in flight; discard its result.
        if let Some(change) = self.check_wake()? {
            return Ok(Some(change));
        }
        self.checked = Some(self.clocks.awake);
        Ok(self.state.sample(self.clocks.awake, reachable))
    }

    fn due(&self, working: bool) -> bool {
        working
            || self.state.change.paused
            || self
                .checked
                .is_none_or(|at| self.clocks.awake.saturating_sub(at) >= IDLE_CHECK)
    }

    fn check_wake(&mut self) -> io::Result<Option<Change>> {
        let now = Clocks::read()?;
        let woke = now.slept_since(&self.clocks, self.wsl);
        self.clocks = now;
        Ok(woke.then(|| self.state.woke(now.awake)))
    }
}

#[derive(Clone, Copy)]
struct Clocks {
    awake: Duration,
    elapsed: Duration,
    wall: SystemTime,
}

impl Clocks {
    fn read() -> io::Result<Self> {
        #[cfg(target_os = "macos")]
        let (awake, elapsed) = (libc::CLOCK_UPTIME_RAW, libc::CLOCK_MONOTONIC_RAW);
        #[cfg(target_os = "linux")]
        let (awake, elapsed) = (libc::CLOCK_MONOTONIC, libc::CLOCK_BOOTTIME);
        Ok(Self {
            awake: clock(awake)?,
            elapsed: clock(elapsed)?,
            wall: SystemTime::now(),
        })
    }

    fn slept_since(&self, previous: &Self, wsl: bool) -> bool {
        let awake = self.awake.saturating_sub(previous.awake);
        let elapsed = self.elapsed.saturating_sub(previous.elapsed);
        if elapsed.saturating_sub(awake) >= SLEEP_SLOP {
            return true;
        }
        // shortcut: WSL may suspend the whole VM without guest suspend accounting. A
        // long polling gap also waits 15s; a native Windows power-event bridge can replace it.
        wsl && (elapsed > WSL_POLL_GAP
            || self
                .wall
                .duration_since(previous.wall)
                .is_ok_and(|wall| wall.saturating_sub(awake) >= SLEEP_SLOP))
    }
}

fn clock(id: libc::clockid_t) -> io::Result<Duration> {
    let mut value = libc::timespec {
        tv_sec: 0,
        tv_nsec: 0,
    };
    if unsafe { libc::clock_gettime(id, &mut value) } != 0 {
        return Err(io::Error::last_os_error());
    }
    Ok(Duration::new(value.tv_sec as u64, value.tv_nsec as u32))
}

#[cfg(test)]
mod tests {
    use super::*;

    fn seconds(value: u64) -> Duration {
        Duration::from_secs(value)
    }

    fn online() -> State {
        let mut state = State::new();
        assert_eq!(state.sample(seconds(0), true), None);
        assert_eq!(state.sample(seconds(14), true), None);
        assert_eq!(
            state.sample(seconds(15), true),
            Some(Change {
                paused: false,
                internet: false,
                system: false,
            })
        );
        state
    }

    #[test]
    fn outage_needs_fifteen_continuously_successful_seconds() {
        let mut state = online();
        assert!(state.sample(seconds(20), false).unwrap().paused);
        assert_eq!(state.sample(seconds(21), true), None);
        assert_eq!(state.sample(seconds(35), true), None);
        assert_eq!(state.sample(seconds(36), false), None);
        assert_eq!(state.sample(seconds(37), true), None);
        assert_eq!(state.sample(seconds(51), true), None);
        assert_eq!(
            state.sample(seconds(52), true),
            Some(Change {
                paused: false,
                internet: true,
                system: false,
            })
        );
        assert_eq!(state.sample(seconds(60), true), None);
    }

    #[test]
    fn wake_rechecks_internet_without_claiming_an_outage() {
        let mut state = online();
        assert!(state.woke(seconds(20)).system);
        assert_eq!(state.sample(seconds(21), true), None);
        assert_eq!(state.sample(seconds(35), true), None);
        assert_eq!(
            state.sample(seconds(36), true),
            Some(Change {
                paused: false,
                internet: false,
                system: true,
            })
        );
    }

    #[test]
    fn overlapping_outage_and_repeated_sleep_wait_for_both() {
        let mut state = online();
        state.sample(seconds(20), false);
        state.woke(seconds(21));
        state.sample(seconds(22), true);
        state.woke(seconds(30));
        assert_eq!(state.sample(seconds(31), true), None);
        assert_eq!(state.sample(seconds(45), true), None);
        assert_eq!(state.sample(seconds(46), false), None);
        state.sample(seconds(47), true);
        assert_eq!(
            state.sample(seconds(62), true),
            Some(Change {
                paused: false,
                internet: true,
                system: true,
            })
        );
    }

    #[test]
    fn the_internet_is_checked_every_time_only_while_something_works_or_settles() {
        use std::sync::atomic::{AtomicBool, AtomicUsize, Ordering};
        use std::sync::Arc;
        let (online, asked) = (
            Arc::new(AtomicBool::new(true)),
            Arc::new(AtomicUsize::new(0)),
        );
        let (answer, count) = (online.clone(), asked.clone());
        let mut monitor = Monitor::with(move || {
            count.fetch_add(1, Ordering::SeqCst);
            answer.load(Ordering::SeqCst)
        })
        .unwrap();
        monitor.wsl = false;
        let checks = || asked.swap(0, Ordering::SeqCst);
        assert!(monitor.poll(false).unwrap().unwrap().paused);
        monitor.poll(false).unwrap();
        monitor.poll(false).unwrap();
        assert_eq!(checks(), 2, "settling at the start");
        // Fifteen good seconds later work is enabled, and it goes quiet.
        monitor.state.online_since = Some(monitor.clocks.awake.saturating_sub(STABLE));
        assert!(!monitor.poll(false).unwrap().unwrap().paused);
        checks();
        for _ in 0..5 {
            assert_eq!(monitor.poll(false).unwrap(), None);
        }
        assert_eq!(checks(), 0, "idle");
        // An outage while idle is found when work is about to start.
        online.store(false, Ordering::SeqCst);
        assert!(monitor.poll(true).unwrap().unwrap().paused);
        monitor.poll(false).unwrap();
        assert_eq!(checks(), 2, "work starts, then the outage is watched");
        online.store(true, Ordering::SeqCst);
        monitor.poll(false).unwrap();
        monitor.state.online_since = Some(monitor.clocks.awake.saturating_sub(STABLE));
        assert!(!monitor.poll(false).unwrap().unwrap().paused);
        checks();
        // A minute without a check.
        monitor.checked = Some(monitor.clocks.awake.saturating_sub(IDLE_CHECK));
        monitor.poll(false).unwrap();
        assert_eq!(checks(), 1, "once a minute");
        // A wake needs no request to be noticed, and is followed by checks.
        monitor.clocks.elapsed = monitor.clocks.elapsed.saturating_sub(seconds(5));
        assert!(monitor.poll(false).unwrap().unwrap().system);
        assert_eq!(checks(), 0);
        monitor.poll(false).unwrap();
        assert_eq!(checks(), 1);
    }

    #[test]
    fn clocks_separate_sleep_from_work_and_wall_clock_changes() {
        let before = Clocks {
            awake: seconds(10),
            elapsed: seconds(100),
            wall: SystemTime::UNIX_EPOCH + seconds(1000),
        };
        let working = Clocks {
            awake: seconds(30),
            elapsed: seconds(120),
            wall: before.wall + seconds(3600),
        };
        assert!(!working.slept_since(&before, false));
        assert!(working.slept_since(&before, true));
        let slept = Clocks {
            awake: seconds(11),
            elapsed: seconds(120),
            wall: before.wall + seconds(20),
        };
        assert!(slept.slept_since(&before, false));
        assert!(Clocks::read().is_ok());
    }
}
