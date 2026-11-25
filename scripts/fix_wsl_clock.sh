#!/bin/sh
# Leave the WSL clock to WSL's own time sync, which follows the Windows clock.
#
# Recent WSL releases (seen in 3.0.5) keep the Linux clock on Windows time
# with an agent built into /init that slews through the kernel tick by up to
# 8.33%. Ubuntu also enables systemd-timesyncd on WSL, which follows NTP and
# steps the clock whenever it is off by more than 0.4 s. When the Windows
# clock differs from NTP by more than that, the two never agree: every 32 s
# timesyncd steps the clock back and the agent then runs it 8.33% fast to
# catch up, so programs timing by the system clock stall or drift.
set -eu

if [ "$(id -u)" -ne 0 ]; then
    echo "run with sudo" >&2
    exit 1
fi
if ! grep -qi microsoft /proc/version; then
    echo "only needed on WSL" >&2
    exit 1
fi
if ! grep -aq StartTimeSyncAgent /init; then
    echo "this WSL has no built-in time sync; keeping systemd-timesyncd" >&2
    exit 1
fi

systemctl disable --now systemd-timesyncd.service
# Masked so that package upgrades or `timedatectl set-ntp true` cannot
# start it again.
systemctl mask systemd-timesyncd.service
echo "systemd-timesyncd disabled; the WSL clock now follows Windows."
