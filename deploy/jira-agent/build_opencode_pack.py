#!/usr/bin/env python3
"""Build an auditable OpenCode project from the independent knowledge source.

No credentials, provider configuration, Jira requests, or runtime writes.
Choose an exact commit or explicitly snapshot the current working tree.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path, PurePosixPath
import re
import subprocess
import sys
import tempfile
import zipfile

REPO = Path(__file__).resolve().parents[2]
ASSETS = Path(__file__).with_name('opencode')
sys.path.insert(0, str(REPO))
from app.domain.jira_agent import ALLOWED_ACTIONS, COMMENT_INSTRUCTIONS, RESULT_SCHEMA


def git(source: Path, *args: str) -> bytes:
    return subprocess.check_output(['git', '-C', str(source), *args])


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def source_files(source: Path, commit: str | None) -> tuple[dict[str, bytes], dict]:
    head = git(source, 'rev-parse', 'HEAD').decode().strip()
    if commit:
        if not re.fullmatch(r'[0-9a-fA-F]{40}', commit):
            raise ValueError('--commit requires an exact 40-character revision')
        head = git(source, 'rev-parse', '--verify', commit + '^{commit}').decode().strip()
        entries = git(source, 'ls-tree', '-rz', head).split(b'\0')
        names = []
        for entry in filter(None, entries):
            metadata, name = entry.split(b'\t', 1)
            mode, kind, _ = metadata.split()
            path = name.decode()
            if path == 'AGENTS.md' or path.startswith('.agents/'):
                if mode not in (b'100644', b'100755') or kind != b'blob':
                    raise ValueError(f'non-regular knowledge file: {path}')
                names.append(path)
        content = {name: git(source, 'show', f'{head}:{name}') for name in names}
        provenance = {'mode': 'commit', 'commit': head, 'dirty': False}
    else:
        status = git(source, 'status', '--porcelain').decode()
        names = set(filter(None, git(source, 'ls-files', '-cz', '--cached', '--others',
                                    '--exclude-standard').decode().split('\0')))
        content = {}
        for name in sorted(names):
            if not (name == 'AGENTS.md' or name.startswith('.agents/')):
                continue
            path = source / name
            if not path.exists() and not path.is_symlink():
                continue  # Honor working-tree deletions.
            if any(p.is_symlink() for p in [path, *path.parents] if p != source.parent):
                raise ValueError(f'symlink in knowledge source: {name}')
            if not path.is_file():
                raise ValueError(f'non-regular knowledge file: {name}')
            content[name] = path.read_bytes()
        provenance = {'mode': 'working-tree-snapshot', 'base_commit': head,
                      'dirty': bool(status), 'git_status': status}
    required = {'AGENTS.md', '.agents/skills/hpc-jira-agent/SKILL.md'}
    if not required.issubset(content):
        raise ValueError('incomplete knowledge pack')
    forbidden_names = {'.env', 'auth.json', 'credentials', 'id_rsa', 'id_ed25519',
                       'release_system.conf', 'admin_password.local'}
    for name, data in content.items():
        parts = PurePosixPath(name).parts
        if '..' in parts or name.startswith('/') or PurePosixPath(name).name in forbidden_names:
            raise ValueError(f'unsafe knowledge path: {name}')
        if re.search(rb'-----BEGIN (?:OPENSSH |RSA |EC |DSA )?PRIVATE KEY-----', data):
            raise ValueError(f'private key in knowledge source: {name}')
    provenance['files_sha256'] = {name: digest(data) for name, data in sorted(content.items())}
    provenance['snapshot_sha256'] = digest(json.dumps(provenance['files_sha256'],
                                                     sort_keys=True).encode())
    return content, provenance


def build(source: Path, output: Path, *, commit: str | None) -> dict:
    source, output = source.resolve(), output.resolve()
    if source == output or source in output.parents or output in source.parents:
        raise ValueError('output and knowledge source must be separate')
    if output.exists():
        raise ValueError('output already exists; use a new versioned directory')
    archive = output.with_name(output.name + '.zip')
    if archive.exists():
        raise ValueError('archive already exists; use a new versioned directory')
    content, provenance = source_files(source, commit)
    content.update({
        'opencode.json': (json.dumps({
            '$schema': 'https://opencode.ai/config.json',
            'default_agent': 'hpc-jira',
            'agent': {'hpc-jira': {
                'description': 'HPC Jira 工单分析、复现、修复验证与证据交付',
                'mode': 'primary', 'prompt': '{file:./OPENCODE.md}',
            }},
            'command': {'jira-work': {
                'description': '处理当前独立目录中的 Jira 材料并交付结果',
                'agent': 'hpc-jira',
                'template': '读取项目 AGENTS.md、OPENCODE.md 与 hpc-jira-agent skill。'
                            '以当前会话目录为本轮工作目录，读取 issue.json / issue.md 和 HANDOFF.md。'
                            '按授权执行并保存 artifacts/result.json。本轮用户要求：$ARGUMENTS',
            }},
        }, ensure_ascii=False, indent=2) + '\n').encode(),
        'tools/result_schema.py': (REPO / 'app/domain/result_schema.py').read_bytes(),
        'tools/jira_result.py': (REPO / 'app/domain/jira_result.py').read_bytes(),
        'contracts/result.schema.json': (json.dumps(RESULT_SCHEMA, ensure_ascii=False, indent=2) + '\n').encode(),
        'contracts/allowed-actions.json': (json.dumps({k: sorted(v) for k, v in ALLOWED_ACTIONS.items()},
                                                     ensure_ascii=False, indent=2) + '\n').encode(),
        'contracts/comment-instructions.txt': COMMENT_INSTRUCTIONS.encode(),
        '.gitignore': b'workspaces/\n__pycache__/\n*.pyc\n',
        '.migration-source.json': (json.dumps(provenance, ensure_ascii=False, indent=2) + '\n').encode(),
    })
    for path in sorted(ASSETS.rglob('*')):
        if path.is_file() and '__pycache__' not in path.parts:
            content[str(path.relative_to(ASSETS))] = path.read_bytes()
    provenance_summary = {k: v for k, v in provenance.items() if k not in ('files_sha256', 'git_status')}
    manifest = {'knowledge_source': provenance_summary,
                'contract_source': {'repository_commit': git(REPO, 'rev-parse', 'HEAD').decode().strip(),
                                    'file': 'app/domain/jira_agent.py',
                                    'sha256': digest((REPO / 'app/domain/jira_agent.py').read_bytes())},
                'files': {name: {'sha256': digest(data), 'bytes': len(data)}
                          for name, data in sorted(content.items())}}
    content['manifest.json'] = (json.dumps(manifest, ensure_ascii=False, indent=2) + '\n').encode()
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.opencode-pack-', dir=output.parent) as tmp:
        stage = Path(tmp) / 'project'
        stage.mkdir()
        for name, data in content.items():
            path = stage / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        stage.rename(output)
    with zipfile.ZipFile(archive, 'x', zipfile.ZIP_DEFLATED) as zipped:
        for path in sorted(output.rglob('*')):
            if path.is_file():
                entry = zipfile.ZipInfo(str(path.relative_to(output)), (1980, 1, 1, 0, 0, 0))
                entry.compress_type = zipfile.ZIP_DEFLATED
                entry.external_attr = 0o100644 << 16
                zipped.writestr(entry, path.read_bytes())
    return {'project': str(output), 'archive': str(archive), 'archive_sha256': digest(archive.read_bytes()),
            'files': len(content), 'knowledge_source': provenance_summary}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--knowledge-repo', required=True, type=Path)
    parser.add_argument('--output', required=True, type=Path)
    revision = parser.add_mutually_exclusive_group(required=True)
    revision.add_argument('--commit')
    revision.add_argument('--worktree', action='store_true', help='explicitly include current uncommitted edits')
    args = parser.parse_args()
    print(json.dumps(build(args.knowledge_repo, args.output, commit=args.commit), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
