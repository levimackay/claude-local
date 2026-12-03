#!/bin/sh
# Run on the Pi from ~/nightshift/runner/. Safe to run again. No sudo.
set -eu
here=$(cd "$(dirname "$0")" && pwd)
mkdir -p "$HOME/nightshift/jobs" "$HOME/nightshift/runs" "$HOME/.config/systemd/user"
[ -f "$HOME/nightshift/config" ] || cp "$here/config.example" "$HOME/nightshift/config"
cp "$here/nightshift.service" "$here/nightshift.timer" "$HOME/.config/systemd/user/"
systemctl --user daemon-reload
systemctl --user enable --now nightshift.timer
systemctl --user list-timers nightshift.timer --no-pager
