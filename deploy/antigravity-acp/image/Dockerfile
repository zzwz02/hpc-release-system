FROM ubuntu:24.04

RUN apt-get update \
    && DEBIAN_FRONTEND=noninteractive apt-get install -y --no-install-recommends \
       bash ca-certificates curl git openssh-client openssh-server util-linux \
    && rm -f /etc/ssh/ssh_host_* \
    && rm -rf /var/lib/apt/lists/* \
    && groupadd --gid 10001 agent \
    && useradd --uid 10001 --gid agent --create-home --shell /bin/bash agent \
    && usermod --password '*' agent

RUN curl --fail --silent --show-error --location --retry 3 \
        https://antigravity.google/cli/install.sh -o /tmp/install-agy.sh \
    && bash /tmp/install-agy.sh --dir /usr/local/bin \
    && /usr/local/bin/agy --version \
    && /usr/local/bin/agy acp --help >/dev/null \
    && rm -f /tmp/install-agy.sh \
    && rm -rf /root/.cache/antigravity/staging

COPY sshd_config /etc/ssh/sshd_config
COPY start-sshd /usr/local/sbin/start-sshd
RUN chmod 0644 /etc/ssh/sshd_config && chmod 0755 /usr/local/sbin/start-sshd
EXPOSE 2222
ENTRYPOINT ["/usr/local/sbin/start-sshd"]
