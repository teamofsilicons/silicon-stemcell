#!/usr/bin/env python3
"""Install, update and restart Silicon the way people do: test-installs.py CASE PACKAGES

It downloads real releases, starts background programs and kills them, so it runs on GitHub's machines
(.github/workflows/installs.yml). PACKAGES holds what that workflow builds from this checkout: the bundle and the
catalog package. Each case works in a new home folder and adds what it saw to the job's summary.

`--here` as a third word runs it on a Mac of ours, for days when GitHub has none. Everything then stays in new
folders in /tmp, also after a failure, and only programs from those folders are killed. The service of a .silicon
file needs the real home folder, so that part is left out.
"""
import contextlib
import fcntl
import hashlib
import json
import os
import platform
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

MAC = sys.platform == 'darwin'
HERE = os.environ.get('GITHUB_ACTIONS') != 'true'
SUMMARY = os.environ.get('GITHUB_STEP_SUMMARY', os.devnull)
SOURCE = Path(__file__).resolve().parent.parent
TARGET = {'arm64': 'aarch64', 'aarch64': 'aarch64', 'x86_64': 'x86_64'}[platform.machine()] + (
    '-apple-darwin' if MAC else '-unknown-linux-gnu')
NEW = re.search(r'^version = "(.+)"', (SOURCE / 'Cargo.toml').read_text(), re.M).group(1)
RELEASES = 'https://github.com/teamofsilicons/silicon-stemcell/releases/download'
APPS = 'https://backend.apps.teamofsilicons.com'
APPS_INSTALLER = f'{APPS}/install.sh'
TOOLS = ['omnid', 'silicon-omni', 'omni', 'so', 'caddy']
COMMANDS = ['silicon', 'si', *TOOLS]

# The new version is not on GitHub yet, so curl finds its files in PACKAGES. With a file named `strict` beside it,
# the Silicon Apps installer is a stand-in that refuses every option it does not know.
CURL = '''#!/bin/sh
url= out= previous=
for word do
    case "$previous" in -o|--output) out=$word ;; esac
    case "$word" in https://*) url=$word ;; esac
    previous=$word
done
case "$url" in
    {releases}/v{new}/*) exec cp "{packages}/${{url##*/}}" "$out" ;;
    {apps_installer}) [ ! -f "{shims}/strict" ] || exec cp "{shims}/install-apps.sh" "$out" ;;
esac
exec /usr/bin/curl "$@"
'''
STAND_IN = '''#!/bin/sh
set -eu
for word do
    case "$word" in
        --home|--no-path|--no-startup) ;;
        -*) echo "Unknown option: $word" >&2; exit 2 ;;
    esac
done
echo 'stand-in: every option is known'
real=$(mktemp)
/usr/bin/curl -fsSL {apps_installer} -o "$real"
sh "$real" "$@"
'''
# What the catalog answers once the new version is there: `install silicon` gives this checkout's package. The
# recorded source is an address nobody answers at, or the updater would put the catalog's version back.
CATALOG = '''#!/bin/sh
case " $* " in
    *" install silicon "*)
        SILICON_APPS_NO_DAEMON=1 "{program}" --home "$2" --server http://127.0.0.1:9 --json \\
            install silicon --yes --archive "{package}" --sha256 {digest} || exit
        [ "${{SILICON_APPS_NO_DAEMON:-}}" = 1 ] || exec "{program}" --home "$2" daemon start >&2 ;;
    *) exec "{program}" "$@" ;;
esac
'''


def check(ok, what):
    print(('ok      ' if ok else 'FAILED  ') + what, flush=True)
    if not ok:
        raise SystemExit(f'FAILED: {what}')


def wait_for(ready, seconds, what):
    started = time.time()
    while time.time() - started < seconds:
        if ready():
            check(True, f'{what} (after {time.time() - started:.0f} s)')
            return
        time.sleep(0.5)
    check(False, f'{what}, not within {seconds} s')


def fetch(url, path):
    subprocess.run(['/usr/bin/curl', '-fsSL', '--retry', '3', url, '-o', str(path)], check=True)
    return path


def script(path, text):
    path.write_text(text)
    path.chmod(0o755)


def catalog_version():
    system = f'{"macos" if MAC else "linux"}-{TARGET.split("-")[0]}'
    url = f'{APPS}/v1/apps/silicon/resolve?channel=production&target={system}'
    return json.loads(subprocess.run(['/usr/bin/curl', '-fsS', url], check=True, capture_output=True).stdout)['release']['version']


class Computer:
    """A home folder with Silicon in it, as far as Silicon can tell a computer of its own."""
    all = []

    def __init__(self, name, home=None):
        assert not (HERE and home), 'the real home folder is only for machines that are thrown away'
        self.name = name
        Computer.all.append(self)
        # Short, because the path of a socket has to fit in about 100 characters.
        self.root = Path(tempfile.mkdtemp(prefix='si-', dir='/tmp')).resolve()
        self.home, self.shims = home or self.root / 'home', self.root / 'shims'
        # What the command line of everything that runs on this computer contains.
        self.mine = [str(self.root)] if not home else [f'{home}/.apps/', f'{home}/.local/share/silicon/']
        self.prefix = self.home / '.local/share/silicon'
        self.log = self.home / 'serve.log'
        self.home.mkdir(exist_ok=True)
        self.shims.mkdir()
        script(self.shims / 'curl', CURL.format(
            releases=RELEASES, new=NEW, packages=PACKAGES, apps_installer=APPS_INSTALLER, shims=self.shims))
        script(self.shims / 'install-apps.sh', STAND_IN.format(apps_installer=APPS_INSTALLER))
        system = '/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'
        self.env = {
            'HOME': str(self.home), 'USER': os.environ.get('USER', 'runner'), 'SHELL': '/bin/sh', 'LANG': 'en_US.UTF-8',
            'PATH': f'{self.shims}:{self.prefix}/bin:{self.home}/.apps/bin:{system}', 'SILICON_NO_SERVICE': '1'}
        print(f'\n== {name} ({self.root})', flush=True)

    def run(self, *command, **env):
        print('$ ' + ' '.join([f'{k}={v}' for k, v in env.items()] + [str(c) for c in command]), flush=True)
        with open(self.root / 'output', 'w+') as output:        # a pipe would wait for the background programs too
            try:
                code = subprocess.run([str(c) for c in command], env={**self.env, **env}, cwd=self.home, timeout=600,
                                      stdin=subprocess.DEVNULL, stdout=output, stderr=subprocess.STDOUT).returncode
            except subprocess.TimeoutExpired:
                code = 'none after 10 minutes'
            output.seek(0)
            said = output.read()
        print(said.rstrip() + f'\n[exit {code}]', flush=True)
        return SimpleNamespace(returncode=code, stdout=said)

    # Installing

    def install(self, version, **env):
        """The installer of a release into the prefix, which selects the bundle."""
        installer = self.root / f'install-{version}.sh'
        if version == NEW:
            shutil.copy(SOURCE / 'install.sh', installer)
        else:
            fetch(f'{RELEASES}/v{version}/install.sh', installer)
        return self.run('sh', installer, SILICON_PREFIX=str(self.prefix), **env)

    def old(self, version, apps=None):
        """A bundle as it is some time later: installed, and its updater gone since the first restart."""
        done = self.install(version, SILICON_APPS_NO_DAEMON='1')
        check(done.returncode == 0, f'{version} installs')
        if apps:
            installer = fetch(f'https://github.com/teamofsilicons/silicon-apps/releases/download/v{apps}/install.sh',
                              self.root / 'apps.sh')
            done = self.run('sh', installer, '--version', apps, '--home', self.prefix, '--no-path', '--no-startup',
                            SILICON_APPS_NO_DAEMON='1')
            check(done.returncode == 0 and self.listed(self.prefix).get('silicon-apps') == apps,
                  f'the bundle has silicon-apps {apps}')

    def silicon(self, *args, **env):
        return self.run(self.prefix / 'bin/silicon', *args, **env)

    def update_to_new(self):
        """`silicon update` once the new version is in the catalog."""
        package = PACKAGES / f'silicon-apps-{TARGET}.tar.gz'
        program = (self.prefix / 'bin/silicon-apps').resolve()
        script(self.shims / 'catalog', CATALOG.format(
            program=program, package=package, digest=hashlib.sha256(package.read_bytes()).hexdigest()))
        return self.silicon('update', SILICON_APPS=str(self.shims / 'catalog'))

    @contextlib.contextmanager
    def busy(self, seconds):
        """Another install by Silicon Apps, such as its updater's, that takes this long."""
        locks = self.home / '.apps/locks'
        locks.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock = open(locks / 'install', 'a')
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        timer = threading.Timer(seconds, lock.close)
        timer.start()
        yield
        check(not timer.is_alive(), f'it waited {seconds} s for the other install')

    # Looking

    def version(self):
        done = subprocess.run([str(self.prefix / 'bin/silicon'), '--version'], env=self.env, capture_output=True, text=True)
        return done.stdout.strip().removeprefix('silicon ') or f'exit {done.returncode}'

    def links(self):
        found = {}
        for name in [*COMMANDS, 'silicon-apps']:
            path = self.prefix / 'bin' / name
            found[name] = os.readlink(path).replace(str(self.home), '~') if path.is_symlink() else 'none'
        return found

    def listed(self, home):
        try:
            return {app: item['version'] for app, item in json.loads((home / '.apps/installed.json').read_text()).items()}
        except FileNotFoundError:
            return {}

    def updaters(self, home):
        return [pid for pid, command in processes() if f'--home {home} ' in command and ' daemon run' in command]

    def on_package(self, silicon_apps=True):
        """Every command runs what Silicon Apps updates."""
        links = self.links()
        return (all(links[name] == f'~/.apps/bin/{name}' for name in ['silicon', 'si'] + ['silicon-apps'] * silicon_apps)
                and all(links[name] == f'~/.apps/installed/silicon/bin/{name}' for name in TOOLS))

    def record(self, step, exit_code=''):
        links = self.links()
        groups = {}
        for name, target in links.items():
            groups.setdefault(target.removesuffix(name), []).append(name)
        shown = '<br>'.join(f'{", ".join(names)} → `{target}`' for target, names in groups.items())
        listed = lambda home: ', '.join(f'{app} {version}' for app, version in self.listed(home).items()) or 'none'
        runs = [name for name, home in (('home', self.home), ('bundle', self.prefix)) if self.updaters(home)]
        row = [self.name, step, str(exit_code), self.version(), shown, listed(self.home), listed(self.prefix),
               ' and '.join(runs) or 'none']
        print('| ' + ' | '.join(row) + ' |', flush=True)
        with open(SUMMARY, 'a') as f:
            f.write('| ' + ' | '.join(row) + ' |\n')

    # Running

    def start(self, **env):
        """The silicon.yaml interpreter, as its login service starts it. Returns the seconds until it answers."""
        state = self.home / '.silicon-interpreter/daemon.json'
        state.unlink(missing_ok=True)
        started = time.time()
        with open(self.log, 'a') as log:
            subprocess.Popen([str(self.prefix / 'bin/silicon'), 'serve', '--no-proxy'], env={**self.env, **env},
                             cwd=self.home, stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        wait_for(lambda: self.serving() is not None, 30, 'the interpreter answers')
        return time.time() - started

    def serving(self):
        """The version of the interpreter that answers now."""
        try:
            daemon = json.loads((self.home / '.silicon-interpreter/daemon.json').read_text())
            socket.create_connection(('127.0.0.1', daemon['port']), 1).close()
            return daemon['version']
        except (OSError, ValueError, KeyError):
            return None

    def restart_computer(self):
        """Everything that runs is gone; nothing says goodbye."""
        for _ in range(20):
            if not self.kill():
                print('-- the computer restarted', flush=True)
                return
            time.sleep(0.5)
        check(False, f'nothing of {self.root} runs any more')

    def kill(self):
        running = [pid for pid, command in processes() if any(path in command for path in self.mine)]
        for pid in running:
            try:
                os.kill(pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        return running

    def updated_from_home(self, step, exit_code=''):
        wait_for(lambda: self.updaters(self.home) and 'silicon-apps' in self.listed(self.home) and self.on_package(), 120,
                 f'{step}: the updater of the home runs, has silicon-apps on its list, and every command follows it')
        self.record(step, exit_code)

    def end(self):
        self.restart_computer()
        if HERE:
            shutil.rmtree(self.root, ignore_errors=True)
        else:
            subprocess.run(['sudo', 'rm', '-rf', str(self.root)], check=False)
        Computer.all.remove(self)


def processes():
    listing = subprocess.run(['ps', '-axww', '-o', 'pid=,command='], capture_output=True, text=True).stdout
    return [(int(pid), command) for pid, command in (line.split(None, 1) for line in listing.splitlines() if ' ' in line.strip())
            if int(pid) != os.getpid() and not command.startswith('ps ')]


class Network:
    """A network that can be off: programs told to use this proxy reach nothing until it opens."""

    def __init__(self):
        with socket.socket() as free:
            free.bind(('127.0.0.1', 0))
            self.port = free.getsockname()[1]
        address = f'http://127.0.0.1:{self.port}'
        self.env = {name: address for name in ('https_proxy', 'HTTPS_PROXY', 'http_proxy', 'all_proxy')}
        self.env['no_proxy'] = '127.0.0.1,localhost'

    def open(self):
        server = socket.create_server(('127.0.0.1', self.port))

        def pipe(source, sink):
            try:
                while data := source.recv(65536):
                    sink.sendall(data)
                sink.shutdown(socket.SHUT_WR)
            except OSError:
                pass

        def serve(client):
            head = b''
            while b'\r\n\r\n' not in head:
                head += client.recv(4096) or b'\r\n\r\n'
            host, port = head.split()[1].decode().rsplit(':', 1)
            there = socket.create_connection((host, int(port)))
            client.sendall(b'HTTP/1.1 200 OK\r\n\r\n')
            threading.Thread(target=pipe, args=(client, there), daemon=True).start()
            pipe(there, client)

        def accept():
            while True:
                threading.Thread(target=serve, args=(server.accept()[0],), daemon=True).start()
        threading.Thread(target=accept, daemon=True).start()


# The cases

def update_from_before_apps(version):
    """Up to 6.1.0 the program carries its own installer, which knows nothing of Silicon Apps: the bundle it leaves
    has no silicon-apps, so it cannot update again until the installer of a later version ran."""
    c = Computer(f'{version}, live catalog')
    c.old(version)
    c.record('before')
    done = c.silicon('update')
    # It asks GitHub without signing in, and GitHub's own Macs share a few addresses that are often over that limit.
    for _ in range(3):
        if 'API rate limit exceeded' not in done.stdout:
            break
        time.sleep(120)
        done = c.silicon('update')
    c.record('silicon update', done.returncode)
    if 'API rate limit exceeded' in done.stdout:
        # Only published versions take part here, and the same program runs on the other system.
        print('NOT TESTED  silicon update installs the latest bundle: GitHub takes no more requests from this address', flush=True)
        c.record('not tested: GitHub takes no more requests from this address')
    else:
        check(done.returncode == 0 and c.version() != version, 'silicon update installs the latest bundle')
        c.record('silicon update again', c.silicon('update').returncode)
    c.end()

    c = Computer(f'{version}, {NEW} on GitHub')
    c.old(version)
    done = c.install(version, SILICON_VERSION=f'v{NEW}')        # what its `silicon update` runs then
    check(done.returncode == 0 and c.version() == NEW, f'silicon update gives a {NEW} bundle')
    c.record('silicon update', done.returncode)
    done = c.silicon('update')
    check(done.returncode != 0 and "Run Silicon's installer again" in done.stdout, 'the second one says what to do')
    c.record('silicon update again', done.returncode)
    done = c.install(NEW)
    check(done.returncode == 0 and c.version() == NEW, f'the {NEW} installer completes the bundle')
    c.record(f'installer of {NEW}', done.returncode)
    done = c.update_to_new()
    check(done.returncode == 0, 'silicon update succeeds after that')
    c.updated_from_home('silicon update after that', done.returncode)
    c.restart_computer()
    c.start()
    c.updated_from_home('computer restarted')
    c.end()


def update(version, apps=None):
    """`silicon update` from an older version: to the catalog's version now, and to this one once it is there."""
    with_apps = f', silicon-apps {apps}' if apps else ''
    current = catalog_version()
    c = Computer(f'{version}{with_apps}, live catalog')
    c.old(version, apps)
    c.record('before')
    c.start()
    done = c.silicon('update')
    c.record('silicon update', done.returncode)
    check(done.returncode == 0, 'silicon update succeeds')
    check(c.version() == current, f'silicon is {current}, the version in the catalog')
    check(bool(c.updaters(c.home)), 'the updater of the home runs')
    c.end()

    c = Computer(f'{version}{with_apps}, {NEW} in the catalog')
    c.old(version, apps)
    c.start()
    done = c.update_to_new()
    check(done.returncode == 0 and c.version() == NEW, f'one silicon update gives {NEW}')
    wait_for(lambda: c.serving() == NEW, 90, f'the running interpreter restarts into {NEW} by itself')
    c.updated_from_home('silicon update once', done.returncode)
    c.restart_computer()
    c.start()
    c.updated_from_home('computer restarted')
    time.sleep(3)
    check(not c.updaters(c.prefix), 'the updater of the old bundle, which nothing uses now, stays off')
    c.end()


def update_from(version):
    if int(version.split('.')[0]) < 7:
        return update_from_before_apps(version)
    update(version)
    update(version, '0.4.2')                                    # as a bundle has it whose updater died long ago; 0.4.2 is the oldest that knows backend.apps


def moved(name, apps='0.4.2', home=None):
    """A computer that ran `silicon update` from 7.0.6, which moved only `silicon` and `si`; nothing runs on it."""
    c = Computer(name, home)
    c.old('7.0.6', apps)
    check(c.update_to_new().returncode == 0 and c.version() == NEW, f'moved to {NEW} by 7.0.6')
    c.restart_computer()
    return c


def foreign_refused(c, name, what):
    link = c.prefix / 'bin' / name
    kept = os.readlink(link)
    link.unlink()
    link.symlink_to('/usr/bin/true')
    before = c.links()
    done = c.install(NEW)
    check(done.returncode != 0 and f'{link} is not managed by this installer' in done.stdout and c.links() == before,
          f'a {name} link of someone else {what} is refused and kept')
    c.record(f'installer of {NEW}, foreign {name}', done.returncode)
    link.unlink()
    link.symlink_to(kept)


def reinstall():
    current = catalog_version()
    c = Computer('fresh computer')
    for step in (f'installer of {NEW}', 'the same again'):
        done = c.install(NEW)
        check(done.returncode == 0 and c.version() == NEW, step)
        c.record(step, done.returncode)
    c.restart_computer()
    c.start()
    wait_for(lambda: c.updaters(c.prefix), 60, 'the updater of the bundle runs after a restart')
    c.record('computer restarted')
    foreign_refused(c, 'silicon', 'in a bundle')
    with c.busy(12):
        done = c.update_to_new()
    check(done.returncode == 0 and c.on_package() and 'silicon-apps' in c.listed(c.home) and bool(c.updaters(c.home)),
          f'silicon update of {NEW} leaves everything on the package at once')
    c.record('silicon update', done.returncode)
    c.end()

    c = Computer('unmoved 8.0.4 bundle')
    c.old('8.0.4')
    done = c.install(NEW)
    check(done.returncode == 0 and c.version() == NEW, 'the bundle is updated')
    c.record(f'installer of {NEW}', done.returncode)
    c.end()

    for version in ('7.0.6', '8.0.4'):
        c = Computer(f'{version} bundle moved by silicon update')
        c.old(version, '0.4.2')
        done = c.silicon('update')
        check(done.returncode == 0, 'silicon update moves it')
        # An older package, so that there is something to bring up to date.
        c.run(c.home / '.apps/bin/silicon-apps' if (c.home / '.apps/bin/silicon-apps').exists() else c.prefix / 'bin/silicon-apps',
              '--home', c.home, 'install', 'silicon@8.0.7', '--yes', SILICON_APPS_NO_DAEMON='1')
        c.restart_computer()
        c.record('before')
        foreign_refused(c, 'omni', 'in a moved bundle')
        with c.busy(12):
            done = c.install(NEW)
        check(done.returncode == 0 and c.on_package() and c.version() == current,
              f'it stays the package and is {current}, the version in the catalog')
        check(bool(c.updaters(c.home)), 'its updater runs')
        c.record(f'installer of {NEW}', done.returncode)
        c.end()

    c = Computer('unmoved 8.0.4 bundle, no SILICON_PREFIX')     # without it, Silicon Apps installs the package at once
    c.old('8.0.4', '0.3.4')
    with c.busy(12):
        done = c.run('sh', SOURCE / 'install.sh')
    c.record(f'installer of {NEW}', done.returncode)
    check(done.returncode == 0 and c.version() == current and c.on_package(), 'every command is the package now')
    c.end()

    c = Computer('fresh computer, no SILICON_PREFIX')
    for step in ('first', 'again'):
        done = c.run('sh', SOURCE / 'install.sh')
        check(done.returncode == 0 and c.listed(c.home).get('silicon') == current, f'{step}: Silicon Apps installs {current}')
    check(bool(c.updaters(c.home)) and not c.prefix.exists(), 'its updater runs, and there is no bundle')
    if MAC:
        found = c.run('/bin/sh', '-c', '. ./.profile; command -v silicon', PATH='/usr/bin:/bin')
        lines = (c.home / '.profile').read_text().count('.apps/bin')
        check(found.stdout.strip() == f'{c.home}/.apps/bin/silicon' and lines == 1, 'a new shell finds it, by one line')
    c.end()


def strict_installer():
    """The Silicon Apps installer refuses options it does not know."""
    for path in ('install.sh', 'windows/provision.sh'):
        check('--server' not in (SOURCE / path).read_text(), f'{path} passes no --server')
    c = Computer('stand-in Silicon Apps installer')
    (c.shims / 'strict').touch()
    done = c.install(NEW)
    check(done.returncode == 0 and 'stand-in' in done.stdout, 'a fresh bundle installs')
    c.record(f'installer of {NEW}', done.returncode)
    check(c.silicon('update').returncode == 0, 'silicon update moves it')
    done = c.install(NEW)
    check(done.returncode == 0 and 'stand-in' in done.stdout and c.on_package(), 'a moved bundle is accepted')
    c.record('the same after silicon update', done.returncode)
    c.end()
    c = Computer('stand-in Silicon Apps installer, no SILICON_PREFIX')
    (c.shims / 'strict').touch()
    done = c.run('sh', SOURCE / 'install.sh')
    check(done.returncode == 0 and 'stand-in' in done.stdout and 'silicon' in c.listed(c.home), 'the package installs')
    c.end()


def restart():
    """What a start of Silicon does about the updater after the computer restarted."""
    network = Network()
    c = moved('moved bundle, first start without a network')
    seconds = c.start(**network.env)
    check(seconds < 10, f'the start is not delayed ({seconds:.1f} s)')
    wait_for(lambda: c.updaters(c.home) and c.updaters(c.prefix), 60, 'both updaters run, each from the program at hand')
    c.record('started without a network')
    told = lambda: [line for line in c.log.read_text().splitlines() if 'automatic updates may not' in line]
    wait_for(told, 90, 'the log says why')
    network.open()
    c.updated_from_home('the network is back')
    check(len(told()) == 1, f'the log says it once, in one line: {told()}')

    c.restart_computer()
    c.start(**Network().env)
    c.updated_from_home('restarted without a network')

    apps = c.prefix / 'bin/silicon-apps'
    check(c.run(apps, 'daemon', 'stop').returncode == 0, 'a person stops the updater')
    c.restart_computer()
    c.start()
    time.sleep(20)
    check(not c.updaters(c.home) and (c.home / '.apps/daemon-stop').exists(), 'a stopped updater stays stopped')
    c.record('restarted after `silicon-apps daemon stop`')

    check(c.run(apps, 'daemon', 'start').returncode == 0, 'a person starts it again')
    c.restart_computer()
    c.start(SILICON_APPS_NO_DAEMON='1')
    time.sleep(20)
    check(not c.updaters(c.home), 'with SILICON_APPS_NO_DAEMON=1 it stays off')
    c.record('restarted with SILICON_APPS_NO_DAEMON=1')

    c.restart_computer()
    c.start()
    c.updated_from_home('restarted')
    c.end()


DESK = 'id = anon\n\nmodels:\n    default = claude/sonnet\n\nisi a:\n    dna = "be brief"\n'


def dot_silicon():
    """The same for a .silicon file, which has its own interpreter and service."""
    c = Computer('.silicon file, live catalog')
    c.old('8.0.4', '0.4.2')
    c.silicon('update')
    (c.home / 'desk.silicon').write_text(DESK)
    c.record(f'silicon check after silicon update to {c.version()}', c.silicon('check', 'desk.silicon').returncode)
    c.end()

    c = moved('.silicon file')
    (c.home / 'desk.silicon').write_text(DESK)
    done = c.silicon('check', 'desk.silicon')
    check(done.returncode == 0, 'silicon check works through the links of a moved bundle')
    for step in ('silicon run', 'computer restarted'):
        with open(c.log, 'w') as log:
            subprocess.Popen([str(c.prefix / 'bin/silicon'), 'run', '--foreground', 'desk.silicon'], env=c.env, cwd=c.home,
                             stdin=subprocess.DEVNULL, stdout=log, stderr=log, start_new_session=True)
        wait_for(lambda: ' is running.' in c.log.read_text(), 90, 'the silicon runs')
        c.updated_from_home(step)
        print(c.log.read_text())
        c.restart_computer()
    c.end()

    # Its own launchd or systemd service, which starts it again when it dies. The service managers know only the
    # real home folder, so this one uses it.
    if HERE:
        print('left out here: .silicon file, as a service')
        return
    c = moved('.silicon file, as a service', home=Path.home())
    (c.home / 'desk.silicon').write_text(DESK)
    if not MAC:
        subprocess.run(['sudo', 'loginctl', 'enable-linger', c.env['USER']], check=True)
        c.env['XDG_RUNTIME_DIR'] = f'/run/user/{os.getuid()}'
        wait_for(lambda: Path(c.env['XDG_RUNTIME_DIR'], 'systemd').exists(), 30, 'systemd runs for this user')
    done = c.silicon('run', 'desk.silicon')
    check('now runs as a service' in done.stdout and done.returncode == 0, 'silicon run hands over to a service')
    c.updated_from_home('silicon run, as a service', done.returncode)
    c.kill()
    wait_for(lambda: c.updaters(c.home), 120, 'the service starts the silicon again, and that starts the updater')
    c.record('killed; its service started it again')
    c.silicon('service', 'uninstall', 'desk.silicon')
    c.end()


def provision():
    """windows/provision.sh, which install.ps1 runs as root in the Linux system on Windows, on plain Linux."""
    c = Computer('windows/provision.sh')
    c.home, c.prefix = Path('/home/silicon'), Path('/home/silicon/.local/share/silicon')
    c.root.chmod(0o755)
    (c.shims / 'strict').touch()
    script(c.shims / 'apt-get', '#!/bin/sh\n')                  # the machine has the packages
    payload = c.root / 'payload'
    payload.mkdir()
    shutil.copy(PACKAGES / f'silicon-{TARGET}.tar.gz', payload / 'runtime.tar.gz')
    shutil.copy(SOURCE / 'windows/launch.sh', payload)
    digest = hashlib.sha256((payload / 'runtime.tar.gz').read_bytes()).hexdigest()
    path = f'PATH={c.shims}:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin'
    c.env, workdir = dict(os.environ), c.root
    look = lambda *command: subprocess.run(['sudo', *command], capture_output=True, text=True).stdout.strip()
    port = lambda: look('cat', '/proc/sys/net/ipv4/ip_unprivileged_port_start')
    before = port(), look('ls', '/etc/sudoers.d')
    links = lambda: {name: look('readlink', str(c.prefix / 'bin' / name)) for name in COMMANDS}

    def run(*command):
        print('$ ' + ' '.join(command), flush=True)
        done = subprocess.run(['sudo', 'env', path, *command], cwd=workdir, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        print(done.stdout + f'[exit {done.returncode}]\n{links()}', flush=True)
        with open(SUMMARY, 'a') as f:
            f.write(f'| windows/provision.sh | {" ".join(command)[:60]} | {done.returncode} | '
                    f'{look(str(c.prefix / "bin/silicon"), "--version")} | {links()["silicon"]}, {links()["omni"]} | | | |\n')
        return done

    def install():
        # Windows passes the variable on even when it is not set, and then it is empty.
        return run('env', 'SILICON_APPS_BACKEND_URL=', 'sh', str(SOURCE / 'windows/provision.sh'), str(payload), digest, f'v{NEW}', '/mnt/powershell.exe',
                   'opener.ps1', 'none', 'Silicon Interpreter S-1-5-21-1')

    def step(name):
        check(run('sh', str(SOURCE / 'windows/test-updates.sh'), name, str(SOURCE / 'scripts/package-apps.py')).returncode == 0,
              f'windows/test-updates.sh {name}')
        check((port(), look('ls', '/etc/sudoers.d')) == before, 'port 80 is closed again, and sudo has no new rule')

    # The move to the package fails: the network is gone at that moment.
    script(c.shims / 'runuser', '#!/bin/sh\ncase " $* " in *" install silicon "*) echo "no network" >&2; exit 1 ;; esac\nexec /usr/sbin/runuser "$@"\n')
    done = install()
    check(done.returncode == 0 and 'Silicon does not update itself' in done.stdout and links()['silicon'] == '../lib/silicon/current/bin/silicon'
          and look(str(c.prefix / 'bin/silicon'), '--version') == f'silicon {NEW}', 'without the move, the installer finishes and the bundle works')
    check((port(), look('ls', '/etc/sudoers.d')) == before, 'port 80 is closed again, and sudo has no new rule')
    (c.shims / 'runuser').unlink()

    done = install()
    check(done.returncode == 0 and 'stand-in' in done.stdout and 'does not update itself' not in done.stdout, 'one install is enough')
    step('installed')
    step('older')
    done = run('runuser', '-u', 'silicon', '--', 'env', 'HOME=/home/silicon', str(c.prefix / 'bin/silicon'), 'update')
    check(done.returncode == 0, 'silicon update')
    step('updated')
    step('new-caddy')
    check(install().returncode == 0, 'the installer brings the new Caddy')
    step('updated')

    run('ln', '-sfn', '../lib/silicon/current/bin/omni', str(c.prefix / 'bin/omni'))   # as 7.0.6 left it
    run('ln', '-sfn', '/usr/bin/true', '/home/silicon/.apps/bin/si')                    # the package refuses to replace that
    done = install()
    check(done.returncode == 0 and 'Cannot expose si' in done.stdout and 'Silicon does not update itself' in done.stdout
          and links()['silicon'] == '/home/silicon/.apps/bin/silicon', 'a package that does not install is said, and the old one stays')
    run('ln', '-sfn', '/home/silicon/.apps/installed/silicon/bin/si', '/home/silicon/.apps/bin/si')
    check(install().returncode == 0 and links()['omni'] == '/home/silicon/.apps/installed/silicon/bin/omni', 'the old links follow the package')
    step('updated')
    run('ln', '-sfn', '/usr/bin/true', str(c.prefix / 'bin/omni'))
    done = install()
    check(done.returncode != 0 and 'unmanaged executable at' in done.stdout and links()['omni'] == '/usr/bin/true',
          'a link of someone else is refused and kept')


CASES = {'reinstall': reinstall, 'strict-installer': strict_installer, 'restart': restart, 'dot-silicon': dot_silicon,
         'provision': provision}

if __name__ == '__main__':
    if HERE and not (MAC and sys.argv[3:] == ['--here'] and sys.argv[1] != 'provision'):
        sys.exit('This stops and starts background programs. Run it on GitHub: .github/workflows/installs.yml')
    case, PACKAGES = sys.argv[1], Path(sys.argv[2]).resolve()
    with open(SUMMARY, 'a') as f:
        f.write('| Computer | Step | Exit | Version | Commands in the prefix | List in the home | List in the bundle | Updater runs for |\n'
                '|---|---|---|---|---|---|---|---|\n')
    signal.signal(signal.SIGTERM, lambda *_: sys.exit('stopped'))
    try:
        if case.startswith('update-'):
            update_from(case.removeprefix('update-'))
        else:
            CASES[case]()
    finally:
        if HERE:                                                # GitHub throws the machine away
            for computer in list(Computer.all):
                computer.end()
