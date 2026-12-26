//! Silicon Apps owns installation and updates. The interpreter makes sure its updater runs,
//! and notices a replaced executable so it can restart after its current work is done.
use crate::runtime::Runtime;
use anyhow::{anyhow, bail, Context, Result};
use std::fs;
use std::os::unix::fs::MetadataExt;
use std::path::{Path, PathBuf};
use std::sync::{
    atomic::{AtomicBool, Ordering},
    Arc,
};
use std::time::{Duration, Instant};

pub(crate) fn version(tag: &str) -> Option<[u64; 3]> {
    let parts: Vec<_> = tag.strip_prefix('v').unwrap_or(tag).split('.').collect();
    if parts.len() != 3 {
        return None;
    }
    Some([
        parts[0].parse().ok()?,
        parts[1].parse().ok()?,
        parts[2].parse().ok()?,
    ])
}

pub fn managed_prefix() -> Result<PathBuf> {
    let executable = std::env::current_exe()?.canonicalize()?;
    let root = executable
        .parent()
        .and_then(Path::parent)
        .ok_or_else(|| anyhow!("executable has no package directory"))?;
    if root.join("apps.yaml").is_file() {
        let manifest: serde_yaml::Value =
            serde_yaml::from_slice(&fs::read(root.join("apps.yaml"))?)?;
        if manifest["app_id"].as_str() == Some("silicon") {
            return Ok(root.to_owned());
        }
    }
    let prefix =
        fs::read_to_string(root.join("PREFIX")).context("not a managed Silicon installation")?;
    let prefix = PathBuf::from(prefix.trim()).canonicalize()?;
    if !executable.starts_with(prefix.join("lib/silicon/releases")) {
        bail!("Silicon prefix does not own the running executable");
    }
    Ok(prefix)
}

fn fingerprint(path: &Path) -> std::io::Result<(u64, u64, u64, i64, i64)> {
    let metadata = fs::metadata(path)?;
    // Package archives normalize mtimes; replacement still changes the inode.
    Ok((
        metadata.dev(),
        metadata.ino(),
        metadata.len(),
        metadata.mtime(),
        metadata.mtime_nsec(),
    ))
}

/// The standalone installer's command links besides `silicon` and `si`.
const BUNDLE_TOOLS: &[&str] = &["omnid", "silicon-omni", "omni", "so", "caddy"];

/// The Silicon Apps home a package is installed in: `<home>/.apps/installed/silicon`.
fn apps_home_of(package: &Path) -> Result<PathBuf> {
    Ok(package
        .parent()
        .filter(|path| path.file_name().is_some_and(|name| name == "installed"))
        .and_then(Path::parent)
        .filter(|path| path.file_name().is_some_and(|name| name == ".apps"))
        .and_then(Path::parent)
        .context("this package is not installed in a Silicon Apps home")?
        .to_owned())
}

fn replace_link(link: &Path, target: &Path) -> Result<()> {
    let name = link.file_name().context("link has no file name")?;
    let staged = link.with_file_name(format!(
        ".{}-{}",
        name.to_string_lossy(),
        uuid::Uuid::new_v4()
    ));
    std::os::unix::fs::symlink(target, &staged)?;
    if let Err(error) = fs::rename(&staged, link) {
        let _ = fs::remove_file(&staged);
        return Err(error).with_context(|| format!("cannot replace {}", link.display()));
    }
    Ok(())
}

/// Moving a bundle to the Apps package repoints only `silicon` and `si`. Its other links
/// still resolve through `lib/silicon/current`, which nothing updates again, so `omni` and
/// `omnid` on PATH would keep the old bundle's Omni. Point each installer-owned one at the
/// package's copy, whose path survives package updates. Returns the names it moved.
fn relink_bundle_tools(prefix: &Path, package_bin: &Path) -> Result<Vec<&'static str>> {
    let mut moved = Vec::new();
    for &name in BUNDLE_TOOLS {
        let link = prefix.join("bin").join(name);
        let owned = fs::read_link(&link)
            .is_ok_and(|target| target == Path::new(&format!("../lib/silicon/current/bin/{name}")));
        let target = package_bin.join(name);
        if owned && target.is_file() {
            replace_link(&link, &target)?;
            moved.push(name);
        }
    }
    Ok(moved)
}

/// The installer's `silicon-apps` link names the bundle's own copy, which only the bundle's
/// updater replaces. After the move the copy in `home` is the one kept up to date.
fn relink_silicon_apps(prefix: &Path, home: &Path) -> Result<bool> {
    let link = prefix.join("bin/silicon-apps");
    let target = home.join(".apps/bin/silicon-apps");
    let bundled = prefix.canonicalize()?.join(".apps/bin/silicon-apps");
    let stale = fs::read_link(&link).is_ok_and(|found| found == bundled) && target.is_file();
    if stale {
        replace_link(&link, &target)?;
    }
    Ok(stale)
}

/// Bundle prefixes already moved to the package in `home`: their `bin/silicon` links to
/// `<home>/.apps/bin/silicon`. The installer put `<prefix>/bin` on PATH; its default
/// prefix is checked as well.
fn moved_prefixes(home: &Path, path: impl IntoIterator<Item = PathBuf>) -> Vec<PathBuf> {
    let moved = home.join(".apps/bin/silicon");
    let mut found: Vec<PathBuf> = Vec::new();
    for bin in path
        .into_iter()
        .chain([home.join(".local/share/silicon/bin")])
    {
        if !fs::read_link(bin.join("silicon")).is_ok_and(|target| target == moved) {
            continue;
        }
        if let Some(prefix) = bin
            .parent()
            .filter(|root| root.join("lib/silicon").is_dir())
        {
            if !found.iter().any(|seen| seen == prefix) {
                found.push(prefix.to_owned());
            }
        }
    }
    found
}

/// A bundle moved to the package by an older release's `silicon update` still has its
/// other command links on that bundle. Run by the packaged interpreter and its updates;
/// returns one line per prefix it repaired.
pub fn repair_moved_bundles() -> Result<Vec<String>> {
    // A source build has no package to point at.
    match managed_prefix() {
        Ok(package) => repair_moved_to(&package),
        Err(_) => Ok(Vec::new()),
    }
}

fn repair_moved_to(package: &Path) -> Result<Vec<String>> {
    // Nor has a standalone bundle.
    if !package.join("apps.yaml").is_file() {
        return Ok(Vec::new());
    }
    let home = apps_home_of(package)?.canonicalize()?;
    let path =
        std::env::split_paths(&std::env::var_os("PATH").unwrap_or_default()).collect::<Vec<_>>();
    let mut repaired = Vec::new();
    for prefix in moved_prefixes(&home, path) {
        let mut moved = relink_bundle_tools(&prefix, &package.join("bin"))?;
        if relink_silicon_apps(&prefix, &home)? {
            moved.push("silicon-apps");
        }
        if !moved.is_empty() {
            repaired.push(format!(
                "pointed {} in {} at the Silicon Apps package",
                moved.join(", "),
                prefix.join("bin").display()
            ));
        }
    }
    Ok(repaired)
}

/// How long to wait for another install, and how often to ask whether it is done.
const INSTALL_TURN: Duration = Duration::from_secs(300);
const TURN: Duration = Duration::from_millis(if cfg!(test) { 10 } else { 5000 });

fn another_installs(error: &anyhow::Error) -> bool {
    format!("{error:#}").contains("holds the install lock")
}

/// Silicon Apps does one install at a time, and its updater may be at one, perhaps this very
/// update. Wait up to `limit` for it, then do this one.
fn in_turn<T>(
    limit: Duration,
    waiting: impl FnOnce(),
    install: impl Fn() -> Result<T>,
) -> Result<T> {
    let deadline = Instant::now() + limit;
    let mut waiting = Some(waiting);
    loop {
        match install() {
            Err(error) if another_installs(&error) => {
                if Instant::now() >= deadline {
                    return Err(error.context(
                        "Silicon Apps is still busy with another install. Run this again when it is done",
                    ));
                }
                if let Some(tell) = waiting.take() {
                    tell();
                }
                std::thread::sleep(TURN);
            }
            done => return done,
        }
    }
}

pub fn install_latest() -> Result<Option<PathBuf>> {
    let prefix = managed_prefix()?;
    let packaged = prefix.join("apps.yaml").is_file();
    let home = if packaged {
        apps_home_of(&prefix)?
    } else {
        std::env::var_os("SILICON_HOME")
            .or_else(|| std::env::var_os("HOME"))
            .map(PathBuf::from)
            .ok_or_else(|| anyhow!("HOME is not set"))?
    }
    .canonicalize()?;
    let apps = crate::apps::silicon_apps(&home).with_context(|| {
        // An updater from before 7.0 unpacks a new bundle but knows nothing of Silicon Apps.
        format!("Silicon Apps installs updates, and it is missing here. Run Silicon's installer again with SILICON_PREFIX={}, then `silicon update`: https://github.com/teamofsilicons/silicon-stemcell/releases/latest", prefix.display())
    })?;
    let executable = prefix.join("bin/silicon");
    let before = fingerprint(&executable)?;
    if !packaged {
        // Only the standalone installer's own links can be moved to the Apps package.
        for name in ["silicon", "si"] {
            let link = prefix.join("bin").join(name);
            if fs::read_link(&link)? != Path::new(&format!("../lib/silicon/current/bin/{name}")) {
                bail!("{} is not an installer-owned command; install Silicon through Silicon Apps explicitly", link.display());
            }
        }
    }
    let action: &[&str] = if packaged {
        &["update", "silicon", "--json"]
    } else {
        &["install", "silicon", "--yes", "--json"]
    };
    let home_text = home.to_str().context("Silicon Apps home must be UTF-8")?;
    let args = [&["--home", home_text][..], action].concat();
    let shown = crate::failure::argv(&apps, &args);
    let installed = in_turn(
        INSTALL_TURN,
        || crate::stderr_line("Silicon Apps is busy with another install; waiting for it"),
        || {
            let output = crate::process::output(
                // The updater starts below. Started here, it could be installing other apps by
                // the time Silicon Apps itself is added.
                crate::command(&apps, &home)
                    .args(&args)
                    .env("SILICON_APPS_NO_DAEMON", "1"),
                crate::process::Limit::Install,
            )?;
            if output.status.success() {
                return Ok(());
            }
            Err(crate::failure::command(&home, &shown, &output, &[]))
        },
    );
    if let Err(error) = installed {
        return if packaged || another_installs(&error) {
            Err(error)
        } else {
            Err(error.context(format!(
                "could not move this standalone bundle to Silicon Apps. If this system has no published Apps package, download install.sh from https://github.com/teamofsilicons/silicon-stemcell/releases/latest and run it with SILICON_PREFIX={} to update the existing bundle",
                prefix.display()
            )))
        };
    }
    if !packaged {
        for name in ["silicon", "si"] {
            let target = home.join(".apps/bin").join(name);
            if !target.is_file() {
                bail!("Silicon Apps did not install {}", target.display());
            }
        }
        for name in ["silicon", "si"] {
            replace_link(
                &prefix.join("bin").join(name),
                &home.join(".apps/bin").join(name),
            )?;
        }
        // The move itself succeeded; a link left on the old bundle is reported, not fatal.
        let relinked = home
            .join(".apps/bin/silicon")
            .canonicalize()
            .context("locate the installed Silicon package")
            .and_then(|silicon| {
                let bin = silicon
                    .parent()
                    .context("package executable has no directory")?;
                relink_bundle_tools(&prefix, bin)
            });
        if let Err(error) = relinked {
            crate::stderr_line(&format!(
                "{}\nVia: omni, omnid and caddy in {} still run the previous bundle",
                crate::failure::report(&error),
                prefix.join("bin").display()
            ));
        }
    }
    // Silicon is updated; an updater that did not start is reported, not fatal.
    if let Err(error) = keep_updater_of(&executable) {
        crate::stderr_line(&error.to_string());
    }
    Ok((fingerprint(&executable)? != before).then_some(executable))
}

/// The Silicon Apps home holding `program`, which is a file of one of its packages.
fn owning_home(program: &Path) -> Option<PathBuf> {
    program
        .ancestors()
        .find_map(|package| apps_home_of(package).ok())
}

/// Whether a person turned updates off: with SILICON_APPS_NO_DAEMON, read as Silicon Apps
/// reads it, or with `silicon-apps daemon stop`, which leaves a marker that starting the
/// updater or installing an app removes.
fn updates_off(home: &Path, no_daemon: Option<&str>) -> bool {
    no_daemon.is_some_and(|value| matches!(value.trim(), "1" | "true" | "yes"))
        || home.join(".apps/daemon-stop").exists()
}

/// Start the updater of the apps in `home`, unless it runs or a person turned it off. It
/// replaces only the apps on its list, so Silicon Apps itself has to be there too: without
/// that, a home Silicon was moved to keeps the updater program it was first given.
fn keep_updater_in(home: &Path, silicon_apps: &Path, no_daemon: Option<&str>) -> Result<()> {
    if updates_off(home, no_daemon) {
        return Ok(());
    }
    let run = |args: &[&str], limit| crate::apps::answer(home, silicon_apps, args, limit);
    let list = run(&["installed"], crate::process::Limit::App)?;
    let listed = list["items"]
        .as_array()
        .is_some_and(|items| items.iter().any(|item| item["app_id"] == "silicon-apps"));
    let added = if listed {
        Ok(())
    } else {
        in_turn(
            INSTALL_TURN,
            || {},
            || {
                run(
                    &["install", "--yes", "--", "silicon-apps"],
                    crate::process::Limit::Install,
                )
            },
        )
        .map(drop)
    };
    // Without a network it starts too, from the program at hand.
    run(&["daemon", "start"], crate::process::Limit::App)?;
    added
}

/// Keep updates coming to the `silicon` at this path: run the updater of the home its package
/// is in, repair the links of a bundle moved there, and run the updater of the
/// `silicon-apps` Silicon uses, when that one is in another home. A failure is one line.
fn keep_updater_of(silicon: &Path) -> Result<()> {
    let no_daemon = std::env::var("SILICON_APPS_NO_DAEMON").ok();
    let user = std::env::var_os("HOME").map(PathBuf::from);
    keep_updater_using(silicon, no_daemon.as_deref(), &|| {
        crate::apps::silicon_apps(user.as_deref().unwrap_or(Path::new("/")))
    })
}

fn keep_updater_using(
    silicon: &Path,
    no_daemon: Option<&str>,
    silicon_apps: &dyn Fn() -> Result<PathBuf>,
) -> Result<()> {
    let own = silicon.canonicalize().ok().as_deref().and_then(owning_home);
    let mut failed = Vec::new();
    if let Some(home) = &own {
        let kept = silicon_apps().and_then(|apps| keep_updater_in(home, &apps, no_daemon));
        failed.extend(kept.err());
        match repair_moved_to(&home.join(".apps/installed/silicon")) {
            Ok(repaired) => repaired.iter().for_each(|line| crate::stderr_line(line)),
            Err(error) => {
                failed.push(error.context("repairing command links left on a previous bundle"))
            }
        }
    }
    // Asked again, because the repair can change the answer to the home above.
    let other = silicon_apps().and_then(|apps| Ok((apps.canonicalize()?, apps)));
    match other {
        Ok((program, apps)) => {
            if let Some(home) = owning_home(&program).filter(|home| Some(home) != own.as_ref()) {
                failed.extend(keep_updater_in(&home, &apps, no_daemon).err());
            }
        }
        // With a home of its own, this was already said above.
        Err(error) if own.is_none() => failed.push(error),
        Err(_) => {}
    }
    if failed.is_empty() {
        return Ok(());
    }
    let words = failed
        .iter()
        .map(crate::failure::report)
        .collect::<Vec<_>>()
        .join(" ");
    bail!(
        "Silicon works, but its automatic updates may not: {}",
        words.split_whitespace().collect::<Vec<_>>().join(" ")
    )
}

/// `silicon service updater`: [`keep_updater`] once, for the start of a `.silicon` file.
pub fn keep_updater_once() -> Result<()> {
    match managed_prefix() {
        Ok(prefix) => keep_updater_of(&prefix.join("bin/silicon")),
        // Nothing updates a source build.
        Err(_) => Ok(()),
    }
}

/// Silicon Apps's updater installs every new version, and nothing brings it back after the
/// computer restarts, so every start of Silicon does. In the background: a start never
/// waits for this or fails because of it.
pub fn keep_updater() {
    let Ok(prefix) = managed_prefix() else {
        return;
    };
    std::thread::spawn(move || {
        let mut wait = Duration::from_secs(30);
        // Told once, and only when the second try fails as well: right after login the network
        // can be missing, and Silicons that start together ask for the same install.
        for attempt in 1.. {
            let Err(error) = keep_updater_of(&prefix.join("bin/silicon")) else {
                return;
            };
            if attempt == 2 {
                crate::stderr_line(&error.to_string());
            }
            std::thread::sleep(wait);
            wait = (wait * 2).min(Duration::from_secs(3600));
        }
    });
}

pub fn start(runtime: &Arc<Runtime>, ready: Arc<AtomicBool>) {
    let Ok(prefix) = managed_prefix() else {
        return;
    };
    let executable = prefix.join("bin/silicon");
    let Ok(initial) = fingerprint(&executable) else {
        return;
    };
    let runtime = Arc::downgrade(runtime);
    std::thread::spawn(move || loop {
        std::thread::sleep(Duration::from_secs(15));
        let Some(runtime) = runtime.upgrade() else {
            return;
        };
        if runtime.stopping.load(Ordering::SeqCst) {
            return;
        }
        if fingerprint(&executable).is_ok_and(|value| value != initial) {
            ready.store(true, Ordering::SeqCst);
            return;
        }
    });
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::symlink;

    fn scratch() -> PathBuf {
        let root = std::env::temp_dir().join(format!("silicon-update-{}", uuid::Uuid::new_v4()));
        fs::create_dir_all(&root).unwrap();
        root.canonicalize().unwrap()
    }

    fn bundle(prefix: &Path) {
        fs::create_dir_all(prefix.join("bin")).unwrap();
        fs::create_dir_all(prefix.join("lib/silicon")).unwrap();
    }

    #[test]
    fn relink_moves_only_installer_owned_tools_the_package_ships() {
        let root = scratch();
        let prefix = root.join("prefix");
        let package = root.join("home/.apps/installed/silicon/bin");
        bundle(&prefix);
        fs::create_dir_all(&package).unwrap();
        for name in ["omni", "so", "caddy"] {
            fs::write(package.join(name), "").unwrap();
        }
        for name in ["omni", "omnid", "so"] {
            symlink(
                format!("../lib/silicon/current/bin/{name}"),
                prefix.join("bin").join(name),
            )
            .unwrap();
        }
        // The user's own caddy is not the installer's to move.
        symlink("/usr/local/bin/caddy", prefix.join("bin/caddy")).unwrap();

        let moved = relink_bundle_tools(&prefix, &package).unwrap();

        assert_eq!(moved, ["omni", "so"]);
        for name in ["omni", "so"] {
            assert_eq!(
                fs::read_link(prefix.join("bin").join(name)).unwrap(),
                package.join(name)
            );
        }
        assert_eq!(
            fs::read_link(prefix.join("bin/omnid")).unwrap(),
            Path::new("../lib/silicon/current/bin/omnid"),
            "a tool the package does not ship stays on the bundle"
        );
        assert_eq!(
            fs::read_link(prefix.join("bin/caddy")).unwrap(),
            Path::new("/usr/local/bin/caddy")
        );
        assert!(fs::read_dir(prefix.join("bin")).unwrap().all(|entry| !entry
            .unwrap()
            .file_name()
            .to_string_lossy()
            .starts_with('.')));
        assert!(relink_bundle_tools(&prefix, &package).unwrap().is_empty());
        fs::remove_dir_all(root).unwrap();
    }

    #[test]
    fn moved_prefixes_are_found_on_path_and_at_the_default_prefix() {
        let root = scratch();
        let home = root.join("home");
        fs::create_dir_all(home.join(".apps/bin")).unwrap();
        fs::write(home.join(".apps/bin/silicon"), "").unwrap();
        let custom = root.join("custom");
        let default = home.join(".local/share/silicon");
        let unmoved = root.join("unmoved");
        let unmanaged = root.join("unmanaged");
        for prefix in [&custom, &default, &unmoved] {
            bundle(prefix);
        }
        fs::create_dir_all(unmanaged.join("bin")).unwrap();
        symlink(home.join(".apps/bin/silicon"), custom.join("bin/silicon")).unwrap();
        symlink(home.join(".apps/bin/silicon"), default.join("bin/silicon")).unwrap();
        symlink(
            "../lib/silicon/current/bin/silicon",
            unmoved.join("bin/silicon"),
        )
        .unwrap();
        // A link to the package alone does not make a directory an installer prefix.
        symlink(
            home.join(".apps/bin/silicon"),
            unmanaged.join("bin/silicon"),
        )
        .unwrap();

        let found = moved_prefixes(
            &home,
            [
                custom.join("bin"),
                unmoved.join("bin"),
                unmanaged.join("bin"),
                custom.join("bin"),
                root.join("missing/bin"),
            ],
        );

        assert_eq!(found, [custom, default]);
        fs::remove_dir_all(root).unwrap();
    }

    /// A bundle at the default prefix that an older `silicon update` moved to the package in
    /// `home`. Its `silicon-apps` writes down each call; `offline` makes installs fail.
    struct Moved {
        root: PathBuf,
        home: PathBuf,
        prefix: PathBuf,
    }

    impl Moved {
        fn new() -> Self {
            let root = scratch();
            let home = root.join("home");
            let prefix = home.join(".local/share/silicon");
            bundle(&prefix);
            let package = home.join(".apps/installed/silicon");
            fs::create_dir_all(package.join("bin")).unwrap();
            fs::create_dir_all(home.join(".apps/bin")).unwrap();
            fs::write(package.join("apps.yaml"), "app_id: silicon\n").unwrap();
            fs::write(package.join("bin/silicon"), "").unwrap();
            symlink(package.join("bin/silicon"), home.join(".apps/bin/silicon")).unwrap();
            symlink(home.join(".apps/bin/silicon"), prefix.join("bin/silicon")).unwrap();
            let moved = Self { root, home, prefix };
            moved.silicon_apps_in(&moved.prefix);
            symlink(
                moved.prefix.join(".apps/bin/silicon-apps"),
                moved.prefix.join("bin/silicon-apps"),
            )
            .unwrap();
            fs::write(
                moved.prefix.join(".apps/list"),
                r#"{"items":[{"app_id":"silicon-apps"}]}"#,
            )
            .unwrap();
            fs::write(
                moved.home.join(".apps/list"),
                r#"{"items":[{"app_id":"silicon"}]}"#,
            )
            .unwrap();
            moved
        }

        fn silicon_apps_in(&self, home: &Path) {
            use std::os::unix::fs::PermissionsExt;
            let package = home.join(".apps/installed/silicon-apps/bin");
            fs::create_dir_all(&package).unwrap();
            fs::create_dir_all(home.join(".apps/bin")).unwrap();
            let program = package.join("silicon-apps");
            let root = self.root.display();
            fs::write(
                &program,
                format!(
                    r#"#!/bin/sh
echo "$2 $4 $5" >> '{root}/calls'
case "$4" in
    installed) cat "$2/.apps/list" ;;
    install)
        if [ -e '{root}/offline' ]; then printf 'no network\nat all\n' >&2; exit 1; fi
        if [ -e '{root}/busy' ]; then rm '{root}/busy'; echo 'another Apps process holds the install lock; wait for it to finish' >&2; exit 1; fi
        mkdir -p "$2/.apps/installed/silicon-apps/bin"
        cp "$0" "$2/.apps/installed/silicon-apps/bin/silicon-apps"
        ln -s "$2/.apps/installed/silicon-apps/bin/silicon-apps" "$2/.apps/bin/silicon-apps"
        echo '{{}}' ;;
    *) echo '{{"status":"started"}}' ;;
esac
"#
                ),
            )
            .unwrap();
            fs::set_permissions(&program, fs::Permissions::from_mode(0o700)).unwrap();
            symlink(&program, home.join(".apps/bin/silicon-apps")).unwrap();
        }

        /// What a start of Silicon does, with `<prefix>/bin` first on PATH.
        fn start(&self, silicon: &Path, no_daemon: Option<&str>) -> Result<()> {
            keep_updater_using(silicon, no_daemon, &|| {
                Ok(self.prefix.join("bin/silicon-apps"))
            })
        }

        /// The calls since the last look, with the two homes by name.
        fn calls(&self) -> Vec<String> {
            let log = self.root.join("calls");
            let calls = fs::read_to_string(&log).unwrap_or_default();
            let _ = fs::remove_file(log);
            calls
                .lines()
                .map(|line| {
                    line.replace(self.prefix.to_str().unwrap(), "bundle")
                        .replace(self.home.to_str().unwrap(), "home")
                        .trim()
                        .to_owned()
                })
                .collect()
        }
    }

    impl Drop for Moved {
        fn drop(&mut self) {
            let _ = fs::remove_dir_all(&self.root);
        }
    }

    #[test]
    fn a_moved_bundle_is_updated_from_the_home_it_moved_to() {
        let moved = Moved::new();

        moved
            .start(&moved.prefix.join("bin/silicon"), None)
            .unwrap();

        assert_eq!(
            moved.calls(),
            ["home installed", "home install --yes", "home daemon start"],
            "Silicon Apps joins its own list; the bundle's copy is no longer used"
        );
        assert_eq!(
            fs::read_link(moved.prefix.join("bin/silicon-apps")).unwrap(),
            moved.home.join(".apps/bin/silicon-apps")
        );
    }

    #[test]
    fn a_bundle_is_updated_from_the_home_of_its_silicon_apps() {
        let moved = Moved::new();
        let release = moved.prefix.join("lib/silicon/releases/v1/bin");
        fs::create_dir_all(&release).unwrap();
        fs::write(release.join("silicon"), "").unwrap();

        moved.start(&release.join("silicon"), None).unwrap();

        assert_eq!(moved.calls(), ["bundle installed", "bundle daemon start"]);
    }

    #[test]
    fn without_a_network_both_updaters_start_and_the_failure_is_one_line() {
        let moved = Moved::new();
        fs::write(moved.root.join("offline"), "").unwrap();

        let error = moved
            .start(&moved.prefix.join("bin/silicon"), None)
            .unwrap_err()
            .to_string();

        assert_eq!(
            moved.calls(),
            [
                "home installed",
                "home install --yes",
                "home daemon start",
                "bundle installed",
                "bundle daemon start"
            ]
        );
        assert!(error.contains("no network at all"), "{error}");
        assert_eq!(error.lines().count(), 1, "{error}");
    }

    #[test]
    fn an_install_waits_for_another_one_but_not_forever() {
        let moved = Moved::new();
        fs::write(moved.root.join("busy"), "").unwrap();
        moved
            .start(&moved.prefix.join("bin/silicon"), None)
            .unwrap();
        assert_eq!(
            moved.calls(),
            [
                "home installed",
                "home install --yes",
                "home install --yes",
                "home daemon start"
            ]
        );

        let tries = std::cell::Cell::new(0);
        let busy = || -> Result<()> {
            tries.set(tries.get() + 1);
            bail!("another Apps process holds the install lock; wait for it to finish")
        };
        let error = in_turn(TURN * 3, || {}, busy).unwrap_err();
        assert!(tries.get() > 1);
        assert!(error.to_string().contains("Run this again"), "{error}");

        let failed = in_turn(
            INSTALL_TURN,
            || panic!("nothing to wait for"),
            || -> Result<()> { bail!("no network") },
        );
        assert_eq!(failed.unwrap_err().to_string(), "no network");
    }

    #[test]
    fn an_updater_a_person_turned_off_is_left_alone() {
        let moved = Moved::new();
        let silicon = moved.prefix.join("bin/silicon");

        for no_daemon in ["1", "true", " yes "] {
            moved.start(&silicon, Some(no_daemon)).unwrap();
        }
        assert!(moved.calls().is_empty());

        let marker = moved.home.join(".apps/daemon-stop");
        fs::write(&marker, "stop").unwrap();
        moved.start(&silicon, None).unwrap();
        assert_eq!(moved.calls(), ["bundle installed", "bundle daemon start"]);
        assert!(marker.exists());

        fs::remove_file(marker).unwrap();
        moved.start(&silicon, Some("0")).unwrap();
        assert_eq!(moved.calls().len(), 3, "as Silicon Apps reads it, 0 is on");
    }

    #[test]
    fn a_silicon_apps_link_that_is_not_the_installers_stays() {
        let moved = Moved::new();
        moved.silicon_apps_in(&moved.home);
        let link = moved.prefix.join("bin/silicon-apps");
        fs::remove_file(&link).unwrap();
        symlink("/usr/local/bin/silicon-apps", &link).unwrap();

        assert!(!relink_silicon_apps(&moved.prefix, &moved.home).unwrap());
        assert_eq!(
            fs::read_link(link).unwrap(),
            Path::new("/usr/local/bin/silicon-apps")
        );
    }
}
