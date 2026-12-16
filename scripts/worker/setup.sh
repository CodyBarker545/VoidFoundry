#!/bin/bash
# Run once as root inside a freshly imported vf-worker distribution, with network access,
# from the extracted scripts/worker directory. setup.ps1 does this. Idempotent.
set -euo pipefail
cd "$(dirname "$0")"
export DEBIAN_FRONTEND=noninteractive PATH=/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
apt-get update -q
apt-get upgrade -y -q
apt-get install -y -q --no-install-recommends git nftables ca-certificates procps util-linux coreutils
# Platform files: root-owned, not writable by anyone else. Strip CR in case of a CRLF checkout.
install -d -m 755 /opt/vf /opt/vf/bin /opt/vf/lib /opt/vf/share
for f in bin/*; do install -m 755 -o root -g root "$f" "/opt/vf/bin/$(basename "$f")"; done
install -m 644 -o root -g root lib/common.sh /opt/vf/lib/common.sh
install -m 644 -o root -g root etc/wsl.conf /opt/vf/share/wsl.conf
sed -i 's/\r$//' /opt/vf/bin/* /opt/vf/lib/common.sh /opt/vf/share/wsl.conf
install -m 644 -o root -g root /opt/vf/share/wsl.conf /etc/wsl.conf
install -m 644 -o root -g root etc/nftables.conf /etc/nftables.conf
install -m 644 -o root -g root etc/90-vf.conf /etc/sysctl.d/90-vf.conf
sed -i 's/\r$//' /etc/nftables.conf /etc/sysctl.d/90-vf.conf
# /work: one 0700 directory per project user. Gate repositories are root-only.
install -d -m 711 -o root -g root /work /var/lib/vf /var/lib/vf/xfer
install -d -m 700 -o root -g root /var/lib/vf/gate
systemctl enable nftables.service >/dev/null 2>&1 || true
echo "vf-worker setup complete. Terminate the distribution so wsl.conf takes effect, then run vf-check."
