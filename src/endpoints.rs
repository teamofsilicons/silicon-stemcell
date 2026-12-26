//! Every teamofsilicons.com address Silicon uses, and how each one is changed.
//!
//! `<app>.teamofsilicons.com` holds pages people open; `backend.<app>.teamofsilicons.com` answers
//! programs. Silicon reaches the Accounts and Apps backends only through their own command-line
//! tools, so it names a backend to them only when somebody chose one: by flag, environment
//! variable or silicon.yaml, in that order. Otherwise each tool uses its own default.
//! interpreter/silicon/endpoints.py is the same for `.silicon` files.
use crate::Recover;
use anyhow::{anyhow, bail, Context, Result};
use serde::{Deserialize, Serialize};
use std::{
    collections::BTreeMap,
    path::{Path, PathBuf},
    process::Command,
    sync::Mutex,
};

/// The Accounts that signs a Silicon in when nobody chose another.
pub const ACCOUNTS_BACKEND: &str = "https://backend.accounts.teamofsilicons.com";

/// The variables that choose a backend, for Silicon and for every tool it starts.
pub const ACCOUNTS_VAR: &str = "SILICON_ACCOUNTS_BACKEND_URL";
pub const APPS_VAR: &str = "SILICON_APPS_BACKEND_URL";

/// The page address of `app`, without a slash at the end: `SILICON_<APP>_URL`, or ours.
pub fn page(app: &str) -> String {
    let name = format!("SILICON_{}_URL", app.to_uppercase());
    std::env::var(name)
        .ok()
        .and_then(|url| address(&url).ok())
        .unwrap_or_else(|| format!("https://{app}.teamofsilicons.com"))
}

/// `text` with every `{page:<app>}` replaced by that app's page address.
pub fn fill(text: &str) -> String {
    ["accounts", "apps", "developers", "ui"]
        .iter()
        .fold(text.to_owned(), |text, app| {
            text.replace(&format!("{{page:{app}}}"), &page(app))
        })
}

/// An address that may be given credentials: https, or http on this computer.
pub fn address(url: &str) -> Result<String> {
    let url = url.trim().trim_end_matches('/');
    let uri: ureq::http::Uri = url
        .parse()
        .map_err(|_| anyhow!("it must be an address such as {ACCOUNTS_BACKEND}"))?;
    let host = uri.host().unwrap_or_default();
    if host.is_empty() || url.contains(['@', '?', '#', '"', '\'', '<', '>']) {
        bail!("it must be an address such as {ACCOUNTS_BACKEND}, without a name, password, ? or #");
    }
    match uri.scheme_str() {
        Some("https") => {}
        Some("http") if ["localhost", "127.0.0.1", "[::1]"].contains(&host) => {}
        _ => bail!("it must start with https:// (http:// works only for localhost)"),
    }
    Ok(url.to_owned())
}

/// Whether two addresses are one Accounts, so a token of one may be sent to the other.
pub fn same_accounts(a: &str, b: &str) -> bool {
    let [a, b] = [a, b].map(|url| url.trim().trim_end_matches('/'));
    a.eq_ignore_ascii_case(b)
}

/// The backends somebody chose. None leaves the choice to the tool that calls it.
#[derive(Clone, Debug, Default, PartialEq, Deserialize, Serialize)]
#[serde(default)]
pub struct Backends {
    #[serde(skip_serializing_if = "Option::is_none")]
    pub accounts: Option<String>,
    #[serde(skip_serializing_if = "Option::is_none")]
    pub apps: Option<String>,
}

impl Backends {
    pub fn is_empty(&self) -> bool {
        *self == Self::default()
    }

    /// From this process's environment. An address that may not be used is an error, never
    /// skipped: skipping it would send credentials to the default instead.
    pub fn from_env() -> Result<Self> {
        let read = |name: &str| {
            std::env::var(name)
                .ok()
                .filter(|url| !url.trim().is_empty())
                .map(|url| address(&url).with_context(|| format!("{name} cannot be used")))
                .transpose()
        };
        Ok(Self {
            accounts: read(ACCOUNTS_VAR)?,
            apps: read(APPS_VAR)?,
        })
    }

    /// From the settings `silicon.accounts_backend_url` and `silicon.apps_backend_url`.
    pub fn from_settings(accounts: Option<&str>, apps: Option<&str>) -> Result<Self> {
        let read = |name: &str, url: Option<&str>| {
            url.map(|url| {
                address(url).with_context(|| format!("silicon.{name}_backend_url cannot be used"))
            })
            .transpose()
        };
        Ok(Self {
            accounts: read("accounts", accounts)?,
            apps: read("apps", apps)?,
        })
    }

    /// Checked again where it enters another process, whatever the sender did.
    pub fn checked(&self) -> Result<Self> {
        Self::from_settings(self.accounts.as_deref(), self.apps.as_deref())
    }

    pub fn or(self, other: Self) -> Self {
        Self {
            accounts: self.accounts.or(other.accounts),
            apps: self.apps.or(other.apps),
        }
    }

    fn vars(&self) -> impl Iterator<Item = (&'static str, &str)> {
        [(ACCOUNTS_VAR, &self.accounts), (APPS_VAR, &self.apps)]
            .into_iter()
            .filter_map(|(name, url)| Some((name, url.as_deref()?)))
    }

    /// Flags win over the environment by replacing it, before this process starts a thread. An
    /// empty variable goes away: silicon-apps would take it for an address.
    pub fn replace_env(&self) {
        for name in [ACCOUNTS_VAR, APPS_VAR] {
            if std::env::var(name).is_ok_and(|url| url.trim().is_empty()) {
                std::env::remove_var(name);
            }
        }
        for (name, url) in self.vars() {
            std::env::set_var(name, url);
        }
    }
}

/// What each connected home uses. One interpreter can run Silicons of several companies.
static CHOSEN: Mutex<BTreeMap<PathBuf, Backends>> = Mutex::new(BTreeMap::new());

fn key(home: &Path) -> PathBuf {
    home.canonicalize().unwrap_or_else(|_| home.to_path_buf())
}

/// Use `backends` for every tool that runs in `home`. Without `replace`, a home that already
/// has its choice keeps it: only a connect changes a running Silicon.
pub fn choose(home: &Path, backends: Backends, replace: bool) {
    let mut chosen = CHOSEN.lock().recover();
    if replace {
        chosen.insert(key(home), backends);
    } else {
        chosen.entry(key(home)).or_insert(backends);
    }
}

/// The backends tools in `home` use. An unusable variable is reported where it is read first
/// (a command or a connect); a tool then sees it unchanged and decides for itself.
pub fn chosen(home: &Path) -> Backends {
    let chosen = CHOSEN.lock().recover().get(&key(home)).cloned();
    chosen.unwrap_or_else(|| Backends::from_env().unwrap_or_default())
}

pub fn apply(command: &mut Command, home: &Path) {
    command.envs(chosen(home).vars());
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn only_https_or_this_computer_may_get_credentials() {
        for good in [
            "https://backend.accounts.acme.example",
            "https://acme.example:8443/accounts/",
            "http://localhost:4000",
            "http://127.0.0.1:4000",
            "http://[::1]:4000",
        ] {
            assert_eq!(address(good).unwrap(), good.trim_end_matches('/'));
        }
        for bad in [
            "",
            "acme.example",
            "http://acme.example",
            "http://localhost.acme.example",
            "https://me:secret@acme.example",
            "https://acme.example?x=1",
            "https://acme.example/#x",
            "https://acme.example/\"><script>",
            "ftp://acme.example",
            "https://",
        ] {
            assert!(address(bad).is_err(), "{bad}");
        }
    }

    #[test]
    fn one_accounts_is_one_address() {
        assert!(same_accounts(
            "https://Backend.Accounts.teamofsilicons.com/",
            ACCOUNTS_BACKEND
        ));
        assert!(!same_accounts(
            ACCOUNTS_BACKEND,
            "https://backend.accounts.acme.example"
        ));
    }

    #[test]
    fn a_choice_reaches_tools_only_in_its_home() {
        let (one, two) = (Path::new("/endpoints-one"), Path::new("/endpoints-two"));
        let acme = Backends::from_settings(Some("https://acme.example/"), None).unwrap();
        choose(one, acme.clone(), true);
        choose(one, Backends::default(), false);
        choose(two, Backends::default(), true);
        let vars = |home: &Path| {
            let mut command = Command::new("true");
            apply(&mut command, home);
            command
                .get_envs()
                .map(|(name, url)| (name.to_owned(), url.unwrap().to_owned()))
                .collect::<Vec<_>>()
        };
        assert_eq!(
            vars(one),
            [(ACCOUNTS_VAR.into(), "https://acme.example".into())]
        );
        assert!(vars(two).is_empty());
        assert_eq!(acme.clone().or(Backends::default()), acme);
    }

    #[test]
    fn the_dashboard_names_every_page_through_here() {
        let page = fill(include_str!("dashboard.html"));
        assert!(!page.contains("{page:"));
        assert!(page.contains(r#"href="https://accounts.teamofsilicons.com/""#));
    }
}
