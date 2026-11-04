#!/bin/sh
# Run explicitly in the dedicated OpenCode instance, never on shared executors.
set -eu
if command -v python3 >/dev/null 2>&1 && python3 -c 'import hashlib,json,pathlib,shutil,zipfile,unittest' 2>/dev/null; then
    python3 --version
    exit 0
fi
if [ "$(id -u)" != 0 ] || ! command -v apt-get >/dev/null 2>&1; then
    echo 'python3 missing; this helper requires root and a Debian-compatible dedicated instance' >&2
    exit 1
fi
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends python3
python3 --version
python3 -c 'import hashlib,json,pathlib,shutil,zipfile,unittest; print("Required standard library available")'
