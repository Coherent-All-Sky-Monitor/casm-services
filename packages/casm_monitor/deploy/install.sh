#!/usr/bin/env bash
# Symlink the casm_monitor user units into ~/.config/systemd/user/ and reload.
# It deliberately does NOT enable or start anything: enabling is an operator
# decision (linger is already on for this account).
#
# THIS SCRIPT IS THE ONE DOCUMENTED EXCEPTION to the rule that casm_monitor
# writes nothing outside its store root: installing a systemd --user unit means
# writing a symlink and a drop-in under ${XDG_CONFIG_HOME:-$HOME/.config}/
# systemd/user/, which is by definition outside the store root. It is
# operator-run, once, by hand. No service, collector, job or web handler ever
# invokes it, and nothing else in the package writes outside the store root.
# The only paths it touches are the two listed above (see README, "Install").
set -euo pipefail

here="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
units_dir="$here/systemd"
target="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

repo_root="$(cd "$here/.." && pwd)"
config_path="${CASM_MONITOR_CONFIG:-$HOME/.config/casm/monitor.yaml}"

mkdir -p "$target"
for unit in "$units_dir"/casm-monitor-*.service; do
    name="$(basename "$unit")"
    ln -sfn "$unit" "$target/$name"
    echo "linked $target/$name -> $unit"
    mkdir -p "$target/$name.d"
    printf '[Service]\nWorkingDirectory=%s\nEnvironment="CASM_MONITOR_CONFIG=%s"\n' "$repo_root" "$config_path" > "$target/$name.d/checkout.conf"
    echo "  drop-in $target/$name.d/checkout.conf -> $config_path"
done

systemctl --user daemon-reload
echo
echo "daemon-reload done. Nothing was enabled or started. Next, by hand:"
echo "  systemctl --user enable --now casm-monitor-collect casm-monitor-web casm-monitor-jobs"
echo "  systemctl --user status  casm-monitor-'*'"
