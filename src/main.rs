use anyhow::Context;
use std::io::Write;
use std::path::{Path, PathBuf};

fn main() {
    if let Err(error) = run() {
        let _ = writeln!(
            std::io::stderr().lock(),
            "{}",
            silicon::error_report(&error)
        );
        std::process::exit(1);
    }
}

fn run() -> anyhow::Result<()> {
    // Before anything reads HOME or starts a thread: a supervisor may have started us without it.
    silicon::server::init_home();
    silicon::init_bundle_path().context("put the bundled tools on PATH")?;
    let args: Vec<String> = std::env::args().skip(1).collect();
    if for_dot_silicon(&args) {
        return dot_silicon(args);
    }
    silicon::cli::silicon()
}

/// Silicon 8 runs `.silicon` files with the bundled interpreter. `silicon.yaml` stays here.
fn for_dot_silicon(args: &[String]) -> bool {
    args.iter().any(|arg| arg.ends_with(".silicon"))
        || matches!(
            args.first().map(String::as_str),
            Some("init" | "check" | "models" | "setup" | "test" | "run" | "tell")
        )
}

fn dot_silicon(args: Vec<String>) -> anyhow::Result<()> {
    use std::os::unix::process::CommandExt;
    let program = beside(&std::env::current_exe().context("find the silicon executable")?);
    let failure = std::process::Command::new("python3")
        .arg(&program)
        .args(args)
        .exec();
    Err(failure).with_context(|| {
        format!(
            "run {} with python3: .silicon files need Python 3.9 or newer on PATH",
            program.display()
        )
    })
}

/// The `silicon-interpreter` next to `silicon`. Only as many command links are followed as it
/// takes to find it, so the path keeps naming the current release after an update: one in a
/// bundle, two once `silicon update` has linked the bundle's command to the Apps package's.
fn beside(silicon: &Path) -> PathBuf {
    let mut silicon = silicon.to_path_buf();
    loop {
        let program = silicon.with_file_name("silicon-interpreter");
        match std::fs::read_link(&silicon) {
            Ok(target) if !program.is_file() => silicon = silicon.with_file_name(target),
            _ => return program,
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    fn args(line: &str) -> Vec<String> {
        line.split(' ').map(String::from).collect()
    }

    #[test]
    fn dot_silicon_files_and_their_commands_go_to_the_interpreter() {
        assert!(for_dot_silicon(&args("connect desk.silicon")));
        assert!(for_dot_silicon(&args("init desk")));
        assert!(for_dot_silicon(&args("models desk.silicon set fast a/b")));
        assert!(for_dot_silicon(&args("service install desk.silicon")));
        assert!(!for_dot_silicon(&args("service install")));
        assert!(!for_dot_silicon(&args("connect silicon.yaml")));
        assert!(!for_dot_silicon(&args("ls")));
        assert!(!for_dot_silicon(&[]));
    }

    #[test]
    fn the_interpreter_is_found_through_the_links_of_a_bundle_and_of_a_moved_one() {
        use std::{fs, os::unix::fs::symlink};
        let root = std::env::temp_dir().join(format!("silicon-beside-{}", std::process::id()));
        let _ = fs::remove_dir_all(&root);
        for package in ["bundle/lib/current/bin", "apps/installed/silicon/bin"] {
            fs::create_dir_all(root.join(package)).unwrap();
            fs::write(root.join(package).join("silicon"), "").unwrap();
            fs::write(root.join(package).join("silicon-interpreter"), "").unwrap();
        }
        fs::create_dir_all(root.join("bundle/bin")).unwrap();
        fs::create_dir_all(root.join("apps/bin")).unwrap();
        let command = root.join("bundle/bin/silicon");

        symlink("../lib/current/bin/silicon", &command).unwrap();
        assert_eq!(
            beside(&command),
            root.join("bundle/bin/../lib/current/bin/silicon-interpreter")
        );

        let package = root.join("apps/installed/silicon/bin/silicon");
        symlink(&package, root.join("apps/bin/silicon")).unwrap();
        fs::remove_file(&command).unwrap();
        symlink(root.join("apps/bin/silicon"), &command).unwrap();
        assert_eq!(
            beside(&command),
            package.with_file_name("silicon-interpreter")
        );
        fs::remove_dir_all(root).unwrap();
    }
}
