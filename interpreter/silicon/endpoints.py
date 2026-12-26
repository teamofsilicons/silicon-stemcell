"""Every teamofsilicons.com address a .silicon run uses, and how each one is changed. src/endpoints.rs is the same for
silicon.yaml.

<app>.teamofsilicons.com holds pages people open; backend.<app>.teamofsilicons.com answers programs. The Accounts and
Apps backends are reached only through their own commands, so one is named to them only when somebody chose it: by flag,
environment variable or a setting in the file, in that order. Otherwise each command uses its own default."""
import hashlib, os, re
from urllib.parse import urlsplit

from .lang import SiliconError

ACCOUNTS_BACKEND = "https://backend.accounts.teamofsilicons.com"
ACCOUNTS_VAR = "SILICON_ACCOUNTS_BACKEND_URL"
SETTINGS = {"accounts_backend_url": ACCOUNTS_VAR, "apps_backend_url": "SILICON_APPS_BACKEND_URL"}   # setting: its variable
CARRIED = re.compile(r"SILICON_[A-Z]+_(BACKEND_)?URL")
_from_file = set()                                          # variables that hold a setting of the file, not a choice made outside


def page(app):
    """The page address of an app, without a slash at the end: $SILICON_<APP>_URL, or ours."""
    try:
        return address(os.environ.get(f"SILICON_{app.upper()}_URL") or "")
    except SiliconError:
        return f"https://{app}.teamofsilicons.com"


def address(url):
    """An address that may be given credentials: https, or http on this computer."""
    url = str(url).strip().rstrip("/")
    try:
        parts = urlsplit(url)
        host = parts.hostname
        parts.port                                          # a port that is no number raises
    except ValueError:
        host = None
    if not host or re.search(r"[@?#\"'<>\s\\]", url):
        raise SiliconError(f"'{url}' is not an address such as {ACCOUNTS_BACKEND}")
    if parts.scheme != "https" and not (parts.scheme == "http" and host in ("localhost", "127.0.0.1", "::1")):
        raise SiliconError(f"'{url}' must start with https:// (http:// works only for localhost)")
    return url


def same_accounts(a, b):
    """Whether two addresses are one Accounts, so a token of one may be sent to the other."""
    a, b = (str(u).strip().rstrip("/").lower() for u in (a, b))
    return a == b


def flags(a):
    """A flag wins over the environment by replacing it."""
    for setting, name in SETTINGS.items():
        if getattr(a, setting, None):
            os.environ[name] = address(getattr(a, setting))


def use(env):
    """Every command this run starts gets the chosen backends. `env` holds the file's settings."""
    for setting, name in SETTINGS.items():
        chosen = os.environ.get(name, "").strip()
        if not chosen and env.get(setting):
            chosen = env[setting]
            _from_file.add(name)
        if chosen:
            os.environ[name] = address(chosen)
        else:
            os.environ.pop(name, None)                          # silicon-apps would take an empty one for an address


def carried():
    """What a service must be told, since it does not see this terminal. The file's own settings it reads itself."""
    return {k: v for k, v in os.environ.items() if v and CARRIED.fullmatch(k) and k not in _from_file}


def forget():
    """Before this program starts itself again: the file may say something else by then."""
    for name in _from_file:
        os.environ.pop(name, None)
    _from_file.clear()


def sign_ins():
    """The folder for the sign-ins of the chosen Accounts. Another Accounts has its own, so neither sees the other's."""
    chosen = os.environ.get(ACCOUNTS_VAR) or ACCOUNTS_BACKEND
    if same_accounts(chosen, ACCOUNTS_BACKEND):
        return "home"
    return "home-" + hashlib.sha256(chosen.lower().encode()).hexdigest()[:8]
