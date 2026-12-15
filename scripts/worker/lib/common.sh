# Shared helpers for vf-worker platform scripts. Installed root-owned at /opt/vf/lib/common.sh.
set -euo pipefail
umask 077
export PATH=/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin LC_ALL=C
GATE=/var/lib/vf/gate
XFER=/var/lib/vf/xfer
fail() { echo "vf: $*" >&2; exit 64; }
valid_user() { [[ "${1-}" =~ ^vf_[0-9a-f]{12}$ ]] || fail user; printf %s "$1"; }
valid_sid() { [[ "${1-}" =~ ^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$ ]] || fail session; printf %s "$1"; }
valid_rev() { [[ "${1-}" =~ ^[0-9a-f]{40}([0-9a-f]{24})?$ ]] || fail revision; printf %s "$1"; }
# Platform Git: no system or global config, no hooks, fsmonitor, external diff or textconv.
vgit() {
  env -i PATH="$PATH" LC_ALL=C HOME=/nonexistent GIT_CONFIG_NOSYSTEM=1 GIT_CONFIG_GLOBAL=/dev/null \
    GIT_ATTR_NOSYSTEM=1 GIT_TERMINAL_PROMPT=0 ${GIT_INDEX_FILE:+GIT_INDEX_FILE="$GIT_INDEX_FILE"} \
    git -c core.hooksPath=/dev/null -c core.fsmonitor=false -c core.autocrlf=false -c diff.external= \
        -c core.symlinks=true -c protocol.allow=never -c protocol.file.allow=always "$@"
}
# Run a command as the project user with a clean environment.
as_user() { local u="$1"; shift; runuser -u "$u" -- env -i PATH="$PATH" LC_ALL=C HOME="/home/$u" "$@"; }
# One Linux user per project: separate home (CLI sign-in and session store) and workspace root.
ensure_user() {
  id -u "$1" >/dev/null 2>&1 || useradd --system --create-home --home-dir "/home/$1" \
    --shell /usr/sbin/nologin --user-group "$1"
  chmod 700 "/home/$1"
  install -d -m 700 -o "$1" -g "$1" "/work/$1" "/work/$1/.run"
}
