#!/bin/sh
set -eu
: "${AOC_SSH_PUBLIC_KEY:?Provide the controller's SSH public key}"
mkdir -p /run/aoc /workspaces/.ssh-host
python3 - <<'PY'
import json, os, pathlib, re, urllib.request
endpoint = os.environ.get('ECS_CONTAINER_METADATA_URI_V4')
if not endpoint:
    raise SystemExit('ECS task metadata endpoint is required')
with urllib.request.urlopen(endpoint + '/task', timeout=10) as response:
    task = json.load(response)['TaskARN'].rsplit('/', 1)[-1]
if not re.fullmatch(r'[a-zA-Z0-9_-]+', task):
    raise SystemExit('Invalid ECS task identity')
pathlib.Path('/run/aoc/task-id').write_text(task + '\n')
PY
AOC_TASK_ID=$(cat /run/aoc/task-id)
cache_root="/workspaces/.cache/tasks/$AOC_TASK_ID"
mkdir -p "$cache_root/cache" "$cache_root/sbt" "$cache_root/ivy2"
chmod 700 /workspaces/.ssh-host
chown paperclip:paperclip /workspaces "$cache_root" "$cache_root/cache" "$cache_root/sbt" "$cache_root/ivy2"
ln -sfn "$cache_root/cache" /home/paperclip/.cache
ln -sfn "$cache_root/sbt" /home/paperclip/.sbt
ln -sfn "$cache_root/ivy2" /home/paperclip/.ivy2
# The stable lock inode and key are shared by all tasks behind the DNS name.
(
    flock -x 9
    if [ ! -s /workspaces/.ssh-host/ssh_host_ed25519_key ]; then
        ssh-keygen -q -t ed25519 -N '' -f /workspaces/.ssh-host/ssh_host_ed25519_key
    fi
    ssh-keygen -y -f /workspaces/.ssh-host/ssh_host_ed25519_key > /dev/null
) 9>/workspaces/.ssh-host/bootstrap.lock
printf '%s\n' "$AOC_SSH_PUBLIC_KEY" > /etc/ssh/authorized_keys/paperclip
chmod 600 /etc/ssh/authorized_keys/paperclip
chown paperclip:paperclip /etc/ssh/authorized_keys/paperclip
unset AOC_SSH_PUBLIC_KEY
exec /usr/sbin/sshd -D -e
