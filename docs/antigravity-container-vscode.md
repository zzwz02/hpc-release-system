# Antigravity 容器与 VS Code 快速接入

**已有服务可以直接接入。** 开发机已有 SSH 权限时，直接配置 VS Code 即可。首次接入的设备请管理员将它的 SSH 公钥登记到已登录 Google 的远端账号。VS Code 每次连接时通过 SSH 启动远端的 `agy acp`，复用该账号的登录状态。[连接 VS Code](#连接-vs-code) · [Google ACP 文档](https://antigravity.google/docs/cli/acp/)

## 新服务器只做一次

选择一台能访问 Google 服务的 Linux x86_64 或 ARM64 服务器，准备 Docker Engine、支持 `up --wait` 的 Compose、Bash 和 `ssh-keygen`。管理员需要能在这台机器上运行 Docker。下载配套部署包后执行以下命令。已有仓库副本的管理员直接进入仓库里的 `deploy/antigravity-acp`。[部署文件](../deploy/antigravity-acp) · [Docker 安装](https://docs.docker.com/engine/install/)

```bash
tar -xzf antigravity-acp-kit.tar.gz
cd antigravity-acp-kit/deploy/antigravity-acp
```

把开发机的 SSH **公钥**交给管理员，例如服务器上的 `~/laptop.pub`。已有密钥可直接使用。需要新建时，在开发机执行 `ssh-keygen -t ed25519 -f ~/.ssh/id_ed25519_agy`，只交付生成的 `.pub` 文件。

**在服务器上运行两条命令。**

```bash
bash setup.sh ~/laptop.pub
docker compose exec --user agent -e HOME=/home/agent antigravity agy acp --login
```

1. 第一条会询问开发机能连到的服务器 IPv4，然后构建镜像、启动容器并登记公钥。把输出的 **SSH 入口和主机指纹**发给开发者。默认 SSH 端口为 `4610`。如需更换，例如改用 `4620`，首次运行时用 `ACP_SSH_PORT=4620 bash setup.sh ~/laptop.pub`。
2. 第二条按提示在浏览器完成 Google 登录。登录状态保存在容器的数据卷里。以后增加设备，在同一部署目录运行 `bash setup.sh --add-key ~/another-laptop.pub` 即可。

## 连接 VS Code

安装 **ACP Client**（`formulahendry.acp-client`）。在普通窗口，使用本机的 SSH 配置和 VS Code 用户设置。如果扩展装在 Remote-SSH 的远程开发机上，就使用那台开发机的 SSH 配置和 VS Code 远程设置。[ACP Client 扩展](https://marketplace.visualstudio.com/items?itemName=formulahendry.acp-client)

**1. 连通 SSH。** 在扩展所在机器的 `~/.ssh/config` 加入下列条目，替换主机、端口和本机私钥路径。使用已有服务时，`User` 填写远端已登录 Google 的账号，后续命令中的 `/usr/local/bin/agy` 也换成该账号实际使用的 CLI 路径。

```sshconfig
Host agy-server
    HostName antigravity.example.com
    Port 4610
    User agent
    IdentityFile ~/.ssh/id_ed25519_agy
    IdentitiesOnly yes
```

运行 `ssh -T agy-server /usr/local/bin/agy --version`，首次连接时核对管理员给的主机指纹。看到版本号就说明 SSH 和 CLI 已通。私钥带口令时先用 `ssh-add` 解锁。

**2. 配置 ACP Client。** 把以下条目合并到 VS Code 的 `settings.json`。在命令面板运行 **ACP: Connect to Agent**，选择 **Antigravity**。[Google 的 VS Code 配置说明](https://antigravity.google/docs/ide/extensions/acp/#vs-code)

```json
{
  "acp.agents": {
    "Antigravity": {
      "command": "ssh",
      "args": ["-T", "-o", "BatchMode=yes", "agy-server", "/usr/local/bin/agy", "acp"]
    }
  }
}
```

**3. 验证。** 在 VS Code 打开一个远端账号也能访问的工作目录，在对话里发送“只回复 ACP_OK”。要读写代码，请让编辑器和容器使用**同一份项目、相同的绝对路径**。在编辑器保存一个内容自选的 `client-check.txt`，请 agent 读出内容，再写入同目录的新文件，即可核对双向读写。[ACP 的工作目录](https://agentclientprotocol.com/protocol/v1/session-setup)

如果 **VS Code 的扩展和已登录的 CLI 就在同一环境、同一用户下**，可以跳过 SSH 配置。直接在上面的 JSON 中用 `"command": "/usr/local/bin/agy"` 和 `"args": ["acp"]`。例如，有 Docker 访问权限的开发者可以通过 Dev Containers 附加到容器，在附加配置中设置 `"remoteUser": "agent"`，重新附加后在容器内安装 ACP Client，打开 `/workspace`。[VS Code 附加到容器](https://code.visualstudio.com/docs/devcontainers/attach-container)

## 按需操作

- **内网需要代理。** 首次运行前在部署目录创建 `egress.env`，按网络要求填写 `http_proxy`、`https_proxy` 和 `no_proxy`（每行一个 `名称=值`）。构建代理在运行 `setup.sh` 的终端设置。直连环境会自动创建空文件。
- **排查启动或登录问题。** 宿主机运行 `docker compose ps` 和 `docker compose logs --tail=40 antigravity`。SSH 已通但收到 `Authentication required` 时，以 `agent` 用户重新执行上面的 Google 登录命令。
- **重建或迁移。** 保留 `agent_home`（登录）、`projects`（代码）、`ssh_state`（设备公钥和主机身份）三个命名卷。监听地址和端口保存在部署目录的 `.env`，修改后在维护窗口运行 `docker compose up -d --wait antigravity`。
- **Linux 开发机还没有共享目录。** 容器中的 `/workspace` 是持久卷。可在 Linux 开发机安装 `sshfs`，选一个未使用的本地挂载点，执行下面的示例，然后用 VS Code 打开 `/workspace/acp-demo`。Windows 或 macOS 也可先用 Remote-SSH 进入普通 Linux 开发机，在远程窗口操作。[SSHFS 说明](https://github.com/libfuse/sshfs)

```bash
project=/workspace/acp-demo
ssh -T agy-server 'mkdir -p /workspace/acp-demo'
sudo mkdir -p /workspace
sudo mkdir "$project" && sudo chown "$(id -u):$(id -g)" "$project" &&
  sshfs -o reconnect "agy-server:$project" "$project"
```
