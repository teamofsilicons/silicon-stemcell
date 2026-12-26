#!/bin/sh
# Checks how Silicon in its Linux system on Windows gets updates: test-updates.sh STEP
# Run as root in that system, and only on a test machine: it changes the installed Silicon.
# windows.yml and scripts/test-installs.py run the steps in this order, with installs between.
set -eu
prefix=/home/silicon/.local/share/silicon
apps=/home/silicon/.apps
caddy=$apps/installed/silicon/bin/caddy
older=8.0.7
as_silicon() { runuser -u silicon -- env HOME=/home/silicon SILICON_NO_SERVICE=1 SILICON_APPS_NO_DAEMON=1 "PATH=$prefix/bin:$apps/bin:/usr/bin:/bin:/usr/sbin:/sbin" "$@"; }
silicon_apps() { as_silicon silicon-apps --home /home/silicon "$@"; }
# Or it would bring the newest version back before the test looks.
stop_updater() {
    silicon_apps daemon stop
    while pgrep -u silicon -f 'daemon run' >/dev/null; do sleep 1; done
}
check() {
    what=$1
    shift
    if "$@"; then echo "ok      $what"; else echo "FAILED  $what"; exit 1; fi
}
refused() { ! "$@"; }
version() { as_silicon silicon --version; }
permitted() { getcap "$caddy" | grep ' cap_net_bind_service=ep$'; }
sound() {
    version
    check 'Silicon is the Silicon Apps package' [ "$(readlink "$prefix/bin/silicon")" = "$apps/bin/silicon" ]
    check 'its Caddy has permission for port 80' permitted
    check 'port 80 is closed to other programs' [ "$(cat /proc/sys/net/ipv4/ip_unprivileged_port_start)" = 1024 ]
    ls -l /etc/sudoers.d
    check 'no sudo rule names silicon' refused grep -rs silicon /etc/sudoers /etc/sudoers.d
    check 'silicon cannot use sudo' refused as_silicon sudo -n true
    as_silicon caddy respond --listen 127.0.0.1:80 --body hello >/dev/null 2>&1 &
    sleep 3
    check 'silicon runs Caddy, and it answers on port 80' [ "$(curl -sS http://127.0.0.1/)" = hello ]
    pkill -u silicon -x caddy
}
answers() { python3 -c 'import json, socket; socket.create_connection(("127.0.0.1", json.load(open("/home/silicon/.silicon-interpreter/daemon.json"))["port"]), 2)' 2>/dev/null; }
start() {
    as_silicon silicon serve --no-proxy >/tmp/serve.log 2>&1 &
    tries=0
    until answers; do
        tries=$((tries + 1))
        [ "$tries" -lt 30 ] || { cat /tmp/serve.log; break; }
        sleep 1
    done
    check 'Silicon starts and answers' answers
}
stop() { pkill -9 -u silicon -f 'silicon serve' || true; rm -f /home/silicon/.silicon-interpreter/daemon.json; }

case "$1" in
    installed) sound ;;
    older)
        stop_updater
        silicon_apps install "silicon@$older" --yes
        check "silicon can install $older over it, without sudo" [ "$(version)" = "silicon $older" ]
        check 'Caddy kept its permission' permitted
        ;;
    updated)
        check "it is newer than $older" [ "$(version)" != "silicon $older" ]
        sound
        start
        stop
        ;;
    new-caddy)
        # A Silicon whose Caddy differs from the one in the newest version. package-apps.py is $2.
        stop_updater
        silicon_apps install "silicon@$older" --yes
        printf x >> "$caddy"
        setcap cap_net_bind_service=ep "$caddy"
        start
        unchanged() {
            check "$older stays" [ "$(version)" = "silicon $older" ]
            check 'its Caddy keeps the permission' permitted
            check 'it still runs' answers
        }
        check 'silicon update does not install a new Caddy' refused as_silicon silicon update
        unchanged

        work=$(mktemp -d)
        cp -RL "$prefix/lib/silicon/current" "$work/bundle"
        printf y >> "$work/bundle/bin/caddy"
        chmod -R a+rX "$work"
        APPS_TELEMETRY=0 python3 "$2" "$work/bundle" linux-x86_64 "$work/package.tar.gz" --apps "$apps/bin/silicon-apps"
        chmod a+r "$work/package.tar.gz"
        digest=$(sha256sum "$work/package.tar.gz")
        said=$(silicon_apps install silicon --yes --archive "$work/package.tar.gz" --sha256 "${digest%% *}" 2>&1) && status=0 || status=$?
        printf '%s\n' "$said"
        check 'a package of this version with a new Caddy is refused' [ "$status" != 0 ]
        check 'and it says which command to run on Windows' refused [ "${said#*install.ps1 | iex}" = "$said" ]
        unchanged
        rm -r "$work"
        stop
        ;;
    *) echo "unknown step $1" >&2; exit 2 ;;
esac
