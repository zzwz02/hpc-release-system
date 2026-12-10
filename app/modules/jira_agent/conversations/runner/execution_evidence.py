"""Preserve ACP tool output and collect the current turn's experiment evidence."""
import hashlib
import json
import sqlite3
import zipfile
from pathlib import Path
from uuid import uuid4

from app.core.db.sqlite import transaction
from app.integrations.agent_runtime.antigravity import AntigravityClient
from app.modules.jira_agent.conversations.repo import machine_repo as repo

_MAX_BYTES = 64 * 1024 * 1024  # Bound automatic collection of a turn's evidence.
_PATH = '@website/execution-evidence.zip'


def record(folder: Path, item: dict) -> None:
    directory = folder / 'tool-output'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / (hashlib.sha256(item['id'].encode()).hexdigest() + '.json')
    temp = path.with_suffix('.tmp')
    temp.write_text(json.dumps(item, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(path)


async def collect(
    conn: sqlite3.Connection,
    client: AntigravityClient,
    conversation: dict,
    turn_id: str,
    folder: Path,
) -> tuple[dict | None, list[dict]]:
    """Use the ordinary artifact index so evaluation can read ZIP members on demand."""
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / ('execution-evidence-' + uuid4().hex + '.zip')
    errors, total, count = [], 0, 0
    try:
        with zipfile.ZipFile(path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
            for output in sorted((folder / 'tool-output').glob('*.json')):
                size = output.stat().st_size
                if total + size > _MAX_BYTES:
                    errors.append({'path': output.name, 'error': '本轮证据超过 64 MiB，未全部回收'})
                    break
                archive.write(output, 'tools/' + output.name)
                total += size
                count += 1
            root, remote = await client.evidence_files(turn_id)
            for name in remote:
                try:
                    data = await client.read_file(name)
                    if total + len(data) > _MAX_BYTES:
                        errors.append({'path': name, 'error': '本轮证据超过 64 MiB，未全部回收'})
                        break
                    archive.writestr(zipfile.ZipInfo('evidence/' + name.removeprefix(root + '/')), data,
                                     compress_type=zipfile.ZIP_DEFLATED)
                    total += len(data)
                    count += 1
                except Exception as exc:
                    errors.append({'path': name, 'error': f'证据回收失败：{exc}'})
            if not count:
                return None, errors
        with path.open('rb') as stream:
            digest = hashlib.file_digest(stream, 'sha256').hexdigest()
        previous = next((f for f in repo.list_files(conn, conversation['id'])
                         if f['turn_id'] == turn_id and f['remote_path'] == _PATH), None)
        if previous and previous['sha256'] == digest and Path(previous['local_path']).is_file():
            return previous, errors
        with transaction(conn):
            if previous:
                result = repo.update_artifact(conn, previous['id'], local_path=str(path), size=path.stat().st_size,
                                              sha256=digest)
            else:
                result = repo.add_file(conn, conversation_id=conversation['id'], turn_id=turn_id,
                    direction='output', source='artifact', name='execution-evidence.zip',
                    size=path.stat().st_size, sha256=digest, local_path=str(path), remote_path=_PATH)
        path = None  # Keep older snapshots too: earlier evaluations reference those files.
        return result, errors
    finally:
        if path is not None:
            path.unlink(missing_ok=True)
