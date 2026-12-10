#!/bin/bash
set -eu
umask 077
mkdir -p /run/sshd /run/bench /root/.ssh
chmod 700 /root/.ssh
echo "$BENCH_NODE" >/run/bench/node
usermod -p NP root
ssh-keygen -q -t ed25519 -N '' -f /run/bench/host
exec /usr/sbin/sshd -D -e -f /dev/null -p 2222 -h /run/bench/host -o PermitRootLogin=prohibit-password -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no -o UsePAM=no -o StrictModes=yes -o AuthorizedKeysFile=/run/bench/authorized_keys
