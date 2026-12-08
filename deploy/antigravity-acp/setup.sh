#!/usr/bin/env bash
# Bootstrap an ACP container, or enroll another device in a running one.
set -euo pipefail

fail() { printf '%s\n' "$1" >&2; exit 1; }
usage='用法：bash setup.sh [--add-key] 开发机的SSH公钥.pub'
if [[ ${1:-} == --help ]]; then printf '%s\n' "$usage"; exit 0; fi
add_only=false
if [[ ${1:-} == --add-key ]]; then add_only=true; shift; fi
[[ $# == 1 && -f $1 && -r $1 ]] || fail "$usage"

# Resolve the caller's key before switching to the deployment directory.
key_line=$(awk '{ sub(/\r$/, "") } NF { if (++rows == 1) print } END { exit rows != 1 }' < "$1") ||
    fail '请选择仅含一把 OpenSSH 公钥的 .pub 文件。'
read -r key_type key_blob key_comment <<< "$key_line"
fingerprint=$(printf '%s %s\n' "$key_type" "$key_blob" | ssh-keygen -E sha256 -lf -) ||
    fail '公钥格式无效。请使用 ssh-keygen 生成的 .pub 文件。'

cd -P -- "$(dirname -- "$0")"
umask 077
if [[ ! -f .env ]]; then
    [[ $add_only == false ]] || fail '请在已经用本模板启动服务的目录中登记公钥。'
    bind_ip=${ACP_BIND_IP:-}
    port=${ACP_SSH_PORT:-4610}
    if [[ -z $bind_ip ]]; then
        read -r -p '输入开发机可达的服务器内网 IPv4 地址：' bind_ip ||
            fail '请提供监听地址，或在首次运行时设置 ACP_BIND_IP。'
    fi
    [[ $bind_ip =~ ^([0-9]{1,3}\.){3}[0-9]{1,3}$ ]] || fail '监听地址需要是 IPv4 地址。'
    IFS=. read -r -a octets <<< "$bind_ip"
    for octet in "${octets[@]}"; do
        [[ $octet == 0 || $octet != 0* ]] && (( 10#$octet <= 255 )) || fail 'IPv4 地址无效。'
    done
    [[ $port =~ ^[0-9]{1,5}$ ]] && (( 10#$port >= 1 && 10#$port <= 65535 )) ||
        fail '端口必须在 1 至 65535 之间。'

    # Publish both settings together and preserve an existing installation on retry.
    tmp=$(mktemp .env.tmp.XXXXXX)
    trap 'rm -f -- "$tmp"' EXIT
    printf 'ACP_BIND_IP=%s\nACP_SSH_PORT=%d\n' "$bind_ip" "$((10#$port))" > "$tmp"
    ln "$tmp" .env || [[ -f .env ]] || fail '无法保存 .env。'
fi
# Subsequent invocations use the settings saved with this installation.
unset ACP_BIND_IP ACP_SSH_PORT
if [[ $add_only == false ]]; then : >> egress.env; fi

# Compose selects existing containers by project name, even across directories.
containers=$(docker compose ps --all --quiet antigravity)
for id in $containers; do
    working_dir=$(docker inspect --format '{{index .Config.Labels "com.docker.compose.project.working_dir"}}' "$id")
    [[ $working_dir == "$PWD" ]] || fail "同名 Compose 项目已在 $working_dir 运行，请在原部署目录操作。"
done
if [[ $add_only == false ]]; then
    docker compose up -d --wait --no-recreate antigravity
elif [[ -z $containers ]]; then
    fail '未找到本部署的容器。请先运行 bash setup.sh 公钥文件。'
fi

docker compose exec -T --user root antigravity sh -s -- "$key_type" "$key_blob" "$key_comment" <<'REGISTER_KEY'
set -eu
keys=/var/lib/agy-ssh/authorized_keys
exec 9>>"$keys"
flock -x 9
if ! awk -v kind="$1" -v key="$2" '
    ($1 == kind && $2 == key) || ($2 == kind && $3 == key) { found=1 }
    END { exit !found }
' "$keys"; then
    printf '\nrestrict %s %s %s\n' "$1" "$2" "$3" >&9
fi
REGISTER_KEY

printf '设备已授权  %s\nSSH 入口  ' "$fingerprint"
docker compose port antigravity 2222
printf '服务器主机指纹  '
docker compose exec -T antigravity ssh-keygen -E sha256 -lf /var/lib/agy-ssh/host/ssh_host_ed25519_key.pub
