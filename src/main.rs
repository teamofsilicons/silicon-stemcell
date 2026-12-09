use anyhow::Context;
use std::io::Write;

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
    let silicon = std::env::current_exe().context("find the silicon executable")?;
    // One link at most (the command link), so the path keeps naming the current release after an update.
    let silicon = match std::fs::read_link(&silicon) {
        Ok(target) => silicon.with_file_name(target),
        Err(_) => silicon,
    };
    let program = silicon.with_file_name("silicon-interpreter");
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

#[cfg(test)]
mod tests {
    use super::for_dot_silicon;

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
}
