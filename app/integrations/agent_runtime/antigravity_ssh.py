"""Website-to-executor SSH, workspace files and the execution-machine password terminal."""
import asyncio
import base64
import contextlib
import getpass
import os
import posixpath
import shlex
import stat
import warnings
from pathlib import PurePosixPath
from urllib.parse import urlsplit
from uuid import uuid4

from cryptography.utils import CryptographyDeprecationWarning

from app.integrations.agent_runtime.codex_app_server import CodexAppServerError, CodexTransportError

# AsyncSSH 2.24.2 imports legacy DSA types (upstream #853). Keep other warnings
# and warnings emitted after this import visible.
with warnings.catch_warnings():
    warnings.filterwarnings(
        'ignore',
        message=r'^DSA is deprecated and support will be removed in a future release\.',
        category=CryptographyDeprecationWarning,
        module=r'^asyncssh\.crypto\.(misc|dsa)$',
    )
    import asyncssh


MAX_FILE_BYTES = 32 * 1024 * 1024


@contextlib.asynccontextmanager
async def _transfer(path):
    try:
        async with asyncio.timeout(120):
            yield
    except (TimeoutError, asyncssh.SFTPConnectionLost, asyncssh.SFTPNoConnection) as exc:
        raise CodexTransportError('Antigravity SFTP 连接中断或超时') from exc
    except (OSError, asyncssh.SFTPError) as exc:
        raise CodexAppServerError(f'Antigravity 无法访问文件或目录 {path}') from exc


class ExecutorSSH:
    def __init__(self, endpoint, credential_dir, workspace, public_key, open_timeout):
        self.address = urlsplit(endpoint)
        self.credential_dir = credential_dir
        self.file_root = workspace
        self.public_key = public_key
        self.open_timeout = open_timeout
        self.events = asyncio.Queue()
        self.connection = self.sftp = None
        self.terminals = {}

    async def connect(self):
        if self.connection:
            return
        try:
            # AsyncSSH calls getpass.getuser() even with an explicit remote username.
            # Docker can run the website under a numeric UID without a passwd entry.
            try:
                getpass.getuser()
            except (KeyError, OSError):
                os.environ['LOGNAME'] = str(os.getuid())
            self.connection = await asyncssh.connect(
                self.address.hostname, self.address.port or 22, username=self.address.username,
                client_keys=[str(self.credential_dir / 'id_ed25519')],
                known_hosts=str(self.credential_dir / 'known_hosts'), config=None, agent_path=None,
                preferred_auth='publickey', connect_timeout=self.open_timeout, keepalive_interval=15, keepalive_count_max=3,
            )
            self.sftp = await asyncio.wait_for(self.connection.start_sftp_client(), self.open_timeout)
        except (OSError, ValueError, asyncssh.Error) as exc:
            await self.close()
            raise CodexAppServerError('Antigravity SSH 连接失败，请核对地址、专用密钥、主机指纹和网站运行账号') from exc

    async def close(self):
        if self.connection:
            self.connection.close()
            await self.connection.wait_closed()
        if self.terminals:
            await asyncio.gather(*(task for _, task in self.terminals.values()), return_exceptions=True)
        self.terminals.clear()
        self.connection = self.sftp = None

    async def __aenter__(self):
        await self.connect()
        return self

    async def __aexit__(self, *args):
        await self.close()

    async def next_event(self, timeout=None):
        try:
            event = await asyncio.wait_for(self.events.get(), timeout)
        except TimeoutError:
            return None
        if isinstance(event, Exception):
            raise event
        return event

    async def _path(self, path, *, public=False):
        target = PurePosixPath(path)
        if (not target.is_absolute() or str(target) != path or '..' in target.parts
                or not (target.is_relative_to(self.file_root) or (public and path == self.public_key))):
            raise CodexAppServerError('Antigravity 文件路径超出本对话的工作目录')
        # OpenSSH may refuse REALPATH on a missing file. Check its first existing ancestor.
        existing = target
        while True:
            try:
                await self.sftp.lstat(str(existing))
                break
            except asyncssh.SFTPNoSuchFile:
                if existing == existing.parent:
                    raise
                existing = existing.parent
        if await self.sftp.realpath(str(existing)) != str(existing):
            raise CodexAppServerError('Antigravity 文件路径含符号链接')
        return path

    async def create_directory(self, path):
        async with _transfer(path):
            await self.sftp.makedirs(await self._path(path), exist_ok=True)

    async def remove_directory(self, path):
        async with _transfer(path):
            await self._path(path)
            if path == self.file_root:
                raise CodexAppServerError('不能删除 Antigravity 工作目录根')
            try:
                await self.sftp.lstat(path)
            except asyncssh.SFTPNoSuchFile:
                return
            await self.sftp.rmtree(path)

    async def write_file(self, path, data):
        async with _transfer(path):
            await self._path(path)
            await self.sftp.makedirs(posixpath.dirname(path), exist_ok=True)
            tmp = path + '.upload-' + uuid4().hex
            try:
                async with self.sftp.open(tmp, 'xb') as stream:
                    await stream.write(data)
                await self.sftp.posix_rename(tmp, path)
            except BaseException:
                with contextlib.suppress(asyncssh.Error, OSError):
                    await self.sftp.remove(tmp)
                raise

    async def read_file(self, path):
        await self.connect()
        async with _transfer(path):
            await self._path(path, public=True)
            info = await self.sftp.stat(path)
            if not stat.S_ISREG(info.permissions or 0) or (info.size or 0) > MAX_FILE_BYTES:
                raise CodexAppServerError('Antigravity 只接收不超过 32 MiB 的普通文件')
            async with self.sftp.open(path, 'rb') as stream:
                data = await stream.read(MAX_FILE_BYTES + 1)
            if len(data) > MAX_FILE_BYTES:
                raise CodexAppServerError('Antigravity 文件超过 32 MiB')
            return data

    @staticmethod
    def _command(argv, timeout_ms):
        return shlex.join(['timeout', '--kill-after=3', '--foreground', str(timeout_ms / 1000), *argv])

    async def exec_command(self, argv, *, timeout_ms):
        try:
            result = await self.connection.run(self._command(argv, timeout_ms), timeout=timeout_ms / 1000 + 5)
        except (OSError, asyncssh.Error, TimeoutError) as exc:
            raise CodexTransportError('Antigravity SSH 命令连接中断或超时') from exc
        return {'exitCode': result.exit_status, 'stdout': result.stdout, 'stderr': result.stderr}

    async def start_process(self, process_id, argv, *, timeout_ms, rows=24, cols=120):
        try:
            proc = await self.connection.create_process(self._command(argv, timeout_ms),
                term_type='xterm', term_size=(cols, rows), encoding=None, stderr=asyncssh.STDOUT)
        except asyncssh.ChannelOpenError as exc:
            # A pre-authorized machine needs no password or terminal. Use only
            # the designated worker key, then let the usual key session verify it again.
            if self.public_key and argv[:3] == ['ssh-copy-id', '-i', self.public_key]:
                result = await self.exec_command(['ssh', '-o', 'BatchMode=yes', '-o', 'IdentitiesOnly=yes',
                    '-o', 'PreferredAuthentications=publickey', '-o', 'IdentityAgent=none',
                    '-o', 'StrictHostKeyChecking=accept-new', '-o', 'ConnectTimeout=10',
                    '-i', self.public_key.removesuffix('.pub'), argv[-1], 'true'], timeout_ms=timeout_ms)
                if result['exitCode'] == 0:
                    done = asyncio.get_running_loop().create_future()
                    done.set_result(0)
                    self.terminals[process_id] = (None, done)
                    return done
            raise CodexAppServerError('Antigravity 未提供密码终端。请让目标账号预先授权容器的执行公钥，'
                                      '或由管理员为网站专用连接启用 PTY') from exc
        except (OSError, asyncssh.Error) as exc:
            raise CodexTransportError('Antigravity SSH 终端连接中断') from exc

        async def collect():
            try:
                while data := await proc.stdout.read(4096):
                    self.events.put_nowait({'method': 'command/exec/outputDelta', 'params': {
                        'processId': process_id, 'deltaBase64': base64.b64encode(data).decode('ascii')}})
                await proc.wait_closed()
                return proc.exit_status if proc.exit_status is not None else -1
            except (OSError, asyncssh.Error) as exc:
                raise CodexTransportError('Antigravity SSH 终端连接中断') from exc

        task = asyncio.create_task(collect())
        self.terminals[process_id] = (proc, task)
        return task

    async def write_process(self, process_id, data):
        proc, _ = self.terminals[process_id]
        if proc:
            proc.stdin.write(data)
            await proc.stdin.drain()

    async def terminate_process(self, process_id):
        proc, _ = self.terminals[process_id]
        if proc:
            proc.close()
