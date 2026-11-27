#!/usr/bin/env python3
"""Package shared skills with an explicit full or website file selection.

The website profile omits listed standalone clients and developer checks.
Retained scripts are never rewritten during packaging. Source fixes belong in the shared knowledge files; every difference from the selected
baseline is recorded beside the ZIP. No login, upload, or deployment occurs.
"""
from __future__ import annotations

import argparse
import ast
import difflib
import hashlib
import json
from pathlib import Path, PurePosixPath
import posixpath
import re
import subprocess
import tempfile
import zipfile

SKILL_PREFIX = '.agents/skills/hpc-jira-agent/'

# Exact reviewed paths, never broad *.py filtering: future files stay visible.
WEBSITE_EXCLUSIONS = {
    'modules/jira-evidence/scripts/artifact.py': 'Standalone Jira client; the website owns Jira reading and writing.',
    'modules/jira-evidence/scripts/comment.py': 'Standalone Jira client; the website owns Jira reading and writing.',
    'modules/jira-evidence/skills/jira-issue-manager/scripts/add_comment.py': 'Standalone Jira client; the website owns Jira reading and writing.',
    'modules/jira-evidence/skills/jira-issue-manager/scripts/common.py': 'Standalone Jira client; the website owns Jira reading and writing.',
    'modules/jira-evidence/skills/jira-issue-manager/scripts/create_issue.py': 'Standalone Jira client; the website owns Jira reading and writing.',
    'modules/jira-evidence/skills/jira-issue-manager/scripts/download_attachment.py': 'Standalone Jira client; the website owns Jira reading and writing.',
    'modules/jira-evidence/skills/jira-issue-manager/scripts/get_comments.py': 'Standalone Jira client; the website owns Jira reading and writing.',
    'modules/jira-evidence/skills/jira-issue-manager/scripts/get_create_meta.py': 'Standalone Jira client; the website owns Jira reading and writing.',
    'modules/jira-evidence/skills/jira-issue-manager/scripts/get_fields.py': 'Standalone Jira client; the website owns Jira reading and writing.',
    'modules/jira-evidence/skills/jira-issue-manager/scripts/get_issue_details.py': 'Standalone Jira client; the website owns Jira reading and writing.',
    'modules/jira-evidence/skills/jira-issue-manager/scripts/search_issues.py': 'Standalone Jira client; the website owns Jira reading and writing.',
    'modules/jira-evidence/skills/jira-issue-manager/scripts/update_issue.py': 'Standalone Jira client; the website owns Jira reading and writing.',
    'modules/jira-evidence/skills/jira-issue-manager/scripts/upload_attachment.py': 'Standalone Jira client; the website owns Jira reading and writing.',
    'modules/jira-evidence/skills/jira-issue-manager/tests/common.py': 'Jira developer test; run from the source repository against the selected package.',
    'modules/jira-evidence/skills/jira-issue-manager/tests/test_add_comment.py': 'Jira developer test; run from the source repository against the selected package.',
    'modules/jira-evidence/skills/jira-issue-manager/tests/test_assign_issue.py': 'Jira developer test; run from the source repository against the selected package.',
    'modules/jira-evidence/skills/jira-issue-manager/tests/test_create_issue.py': 'Jira developer test; run from the source repository against the selected package.',
    'modules/jira-evidence/skills/jira-issue-manager/tests/test_details_offline.py': 'Jira developer test; run from the source repository against the selected package.',
    'modules/jira-evidence/skills/jira-issue-manager/tests/test_download_attachment.py': 'Jira developer test; run from the source repository against the selected package.',
    'modules/jira-evidence/skills/jira-issue-manager/tests/test_download_offline.py': 'Jira developer test; run from the source repository against the selected package.',
    'modules/jira-evidence/skills/jira-issue-manager/tests/test_get_comments.py': 'Jira developer test; run from the source repository against the selected package.',
    'modules/jira-evidence/skills/jira-issue-manager/tests/test_get_create_meta.py': 'Jira developer test; run from the source repository against the selected package.',
    'modules/jira-evidence/skills/jira-issue-manager/tests/test_get_fields.py': 'Jira developer test; run from the source repository against the selected package.',
    'modules/jira-evidence/skills/jira-issue-manager/tests/test_get_issue_details.py': 'Jira developer test; run from the source repository against the selected package.',
    'modules/jira-evidence/skills/jira-issue-manager/tests/test_search_issues.py': 'Jira developer test; run from the source repository against the selected package.',
    'modules/jira-evidence/skills/jira-issue-manager/tests/test_update_issue.py': 'Jira developer test; run from the source repository against the selected package.',
    'modules/jira-evidence/skills/jira-issue-manager/tests/test_upload_attachment.py': 'Jira developer test; run from the source repository against the selected package.',
    'modules/jira-evidence/tests/test_artifact_offline.py': 'Jira developer test; run from the source repository against the selected package.',
    'modules/jira-evidence/tests/test_comment_offline.py': 'Jira developer test; run from the source repository against the selected package.',
    'modules/jira-evidence/tests/test_load_issue_offline.py': 'Jira developer test; run from the source repository against the selected package.',
    'modules/problem-analysis/skills/trace-report/scripts/check_reference_routing.py': 'Developer documentation check; preserved and tested in the source repository.',
}


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def git(repo: Path, *args: str) -> bytes:
    return subprocess.check_output(['git', '-C', str(repo), *args])


def read_revision(repo: Path, revision: str, prefix: str) -> dict[str, bytes]:
    if not re.fullmatch(r'[0-9a-fA-F]{40}', revision):
        raise ValueError('revision must be an exact 40-character commit')
    if prefix.startswith('/') or '..' in PurePosixPath(prefix).parts:
        raise ValueError('unsafe knowledge prefix')
    prefix = prefix.strip('/') + '/'
    content = {}
    for entry in filter(None, git(repo, 'ls-tree', '-rz', revision, '--', prefix).split(b'\0')):
        meta, raw_name = entry.split(b'\t', 1)
        mode, kind, _ = meta.split()
        path = raw_name.decode()
        name = path[len(prefix):]
        if name != 'AGENTS.md' and not name.startswith(SKILL_PREFIX):
            continue
        if mode not in (b'100644', b'100755') or kind != b'blob':
            raise ValueError(f'non-regular knowledge file: {path}')
        content[name] = git(repo, 'show', revision + ':' + path)
    if not {'AGENTS.md', SKILL_PREFIX + 'SKILL.md'}.issubset(content):
        raise ValueError('incomplete knowledge source')
    return content


def package_content(source: dict[str, bytes], version: str) -> tuple[dict[str, bytes], dict[str, str]]:
    if not re.fullmatch(r'\d+\.\d+\.\d+', version):
        raise ValueError('version must be major.minor.patch')
    mapping = {name: name[len(SKILL_PREFIX):] if name.startswith(SKILL_PREFIX) else name for name in source}
    if len(set(mapping.values())) != len(mapping):
        raise ValueError('duplicate packaged path')
    content = {}
    for old, new in mapping.items():
        if new.startswith('/') or '..' in PurePosixPath(new).parts:
            raise ValueError(f'unsafe knowledge path: {new}')
        blob = source[old]
        if old.endswith('.md'):
            def rewrite(match):
                target = match[0]
                url, sep, frag = target.partition('#')
                if not url or re.match(r'^[A-Za-z][A-Za-z0-9+.-]*:', url) or url.startswith(('/', '<')):
                    return target
                referred = posixpath.normpath(posixpath.join(posixpath.dirname(old), url))
                if referred not in mapping:
                    return target
                relative = posixpath.relpath(mapping[referred], posixpath.dirname(new) or '.')
                return relative + (sep + frag if sep else '')
            blob = re.sub(r'(?<=\]\()[^\n)]+(?=\))', rewrite, blob.decode()).encode()
        content[new] = blob
    main = content['SKILL.md'].decode()
    if not main.startswith('---\n') or '\n---' not in main[4:]:
        raise ValueError('root SKILL.md must have YAML frontmatter')
    header, body = main[4:].split('\n---', 1)
    header = re.sub(r'^version:.*\n?', '', header, flags=re.M).rstrip()
    content['SKILL.md'] = ('---\n' + header + '\nversion: ' + version + '\n---' + body).encode()
    return content, mapping


def select_source(source: dict[str, bytes], profile: str) -> tuple[dict[str, bytes], list[dict]]:
    if profile not in {"full", "website"}:
        raise ValueError("unknown package profile")
    included, omitted = {}, []
    for name, blob in source.items():
        reason = WEBSITE_EXCLUSIONS.get(name.removeprefix(SKILL_PREFIX)) if profile == "website" else None
        if reason:
            omitted.append({"path": name, "sha256": digest(blob), "reason": reason})
        else:
            included[name] = blob
    return included, sorted(omitted, key=lambda item: item["path"])


def validate_content(content: dict[str, bytes]) -> None:
    forbidden = {'.env', 'auth.json', 'credentials', 'id_rsa', 'id_ed25519', 'release_system.conf'}
    for name, blob in content.items():
        if PurePosixPath(name).name in forbidden or re.search(
                rb'-----BEGIN (?:OPENSSH |RSA |EC |DSA )?PRIVATE KEY-----|afpat_[A-Za-z0-9_-]{12,}', blob):
            raise ValueError(f'credential in skill package: {name}')
        if name.endswith('.py'):
            ast.parse(blob.decode(), filename=name)
        if name.endswith('.md'):
            for target in re.findall(r'\]\(([^\n)]+)\)', blob.decode()):
                url = target.partition('#')[0]
                if not url or re.match(r'^[A-Za-z][A-Za-z0-9+.-]*:', url) or url.startswith(('/', '<')):
                    continue
                local = posixpath.normpath(posixpath.join(posixpath.dirname(name), url))
                if local.startswith('../') or not (local in content or any(n.startswith(local.rstrip('/') + '/') for n in content)):
                    raise ValueError(f'broken package reference in {name}: {url}')


def build(repo: Path, output: Path, *, commit: str, baseline: str, prefix: str, version: str, profile: str = "full") -> dict:
    if output.exists() or output.is_symlink():
        raise ValueError('output already exists')
    repo, output = repo.resolve(), output.resolve()
    if repo == output or repo in output.parents or output in repo.parents:
        raise ValueError('output and repository must be separate')
    archive = output.with_name(output.name + '.zip')
    manifest_file = output.with_name(output.name + '.manifest.json')
    patch_file = output.with_name(output.name + '.patch')
    if any(p.exists() or p.is_symlink() for p in (archive, manifest_file, patch_file)):
        raise ValueError('output already exists; choose a new versioned path')
    source = read_revision(repo, commit, prefix)
    original = read_revision(repo, baseline, prefix)
    # Keeping the complete set prevents a packaging repair from silently removing
    # tools, tests or skills. Additions/removals require an explicit source review.
    if set(source) != set(original):
        raise ValueError('knowledge file set differs from baseline; review source change before packaging')
    selected, omitted = select_source(source, profile)
    content, mapping = package_content(selected, version)
    validate_content(content)
    changes, diff = [], []
    for name, blob in sorted(source.items()):
        if blob != original[name]:
            changes.append({'path': name, 'before_sha256': digest(original[name]), 'after_sha256': digest(blob)})
            diff.extend(difflib.unified_diff(original[name].decode().splitlines(True), blob.decode().splitlines(True),
                                             fromfile='baseline/' + name, tofile='source/' + name))
    for old, new in mapping.items():
        if not old.endswith('.md') and content[new] != source[old]:
            raise ValueError('packaging changed executable/resource content: ' + old)
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.skillhub-pack-', dir=output.parent) as tmp:
        stage = Path(tmp) / 'skill'
        stage.mkdir()
        for name, blob in content.items():
            path = stage / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(blob)
            path.chmod(0o755 if name.endswith(('.py', '.sh')) and blob.startswith(b'#!') else 0o644)
        stage.rename(output)
    with zipfile.ZipFile(archive, 'x', zipfile.ZIP_DEFLATED) as zipped:
        for name, blob in sorted(content.items()):
            entry = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
            entry.compress_type = zipfile.ZIP_DEFLATED
            entry.external_attr = (0o100000 | ((output / name).stat().st_mode & 0o777)) << 16
            zipped.writestr(entry, blob)
    manifest = {'name': 'hpc-jira-agent', 'version': version,
                'source_commit': commit, 'baseline_commit': baseline, 'knowledge_prefix': prefix,
                'source_changes': changes, 'file_mapping': mapping, 'omitted_source_files': omitted,
                'package_profile': profile,
                'packaging_changes': ['flatten skill directory', 'rewrite mapped Markdown links', 'set SkillHub version field']
                    + (['omit explicitly listed non-runtime files for website profile'] if profile == 'website' else []),
                'archive_sha256': digest(archive.read_bytes()), 'archive_bytes': archive.stat().st_size,
                'file_count': len(content), 'skill_count': sum(n.endswith('SKILL.md') for n in content),
                'source_files': {n: digest(b) for n, b in sorted(source.items())},
                'files': {n: {'sha256': digest(b), 'bytes': len(b)} for n, b in sorted(content.items())}}
    manifest_file.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + '\n')
    patch_file.write_text(''.join(diff))
    return {'project': str(output), 'archive': str(archive), 'manifest': str(manifest_file),
            'patch': str(patch_file), 'version': version, 'profile': profile, 'files': len(content),
            'archive_sha256': manifest['archive_sha256']}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--repository', required=True, type=Path)
    parser.add_argument('--commit', required=True)
    parser.add_argument('--baseline', required=True)
    parser.add_argument('--knowledge-prefix', default='deploy/jira-agent/hpc')
    parser.add_argument('--output', required=True, type=Path)
    parser.add_argument('--version', required=True)
    parser.add_argument('--profile', choices=('full', 'website'), default='full',
                        help='website excludes listed standalone Jira clients and development checks')
    args = parser.parse_args()
    print(json.dumps(build(args.repository, args.output, commit=args.commit, baseline=args.baseline,
                           prefix=args.knowledge_prefix, version=args.version, profile=args.profile), ensure_ascii=False, indent=2))


if __name__ == '__main__':
    main()
