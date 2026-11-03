#!/usr/bin/env python3
"""Validate the exported schema subset, business status pair, and artifact bytes."""
import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAX_FILE_BYTES = 10 * 1024 * 1024


def check(value, schema, path='$'):
    kind = schema.get('type')
    types = {'object': dict, 'array': list, 'string': str, 'boolean': bool,
             'integer': int, 'number': (int, float)}
    if kind and (not isinstance(value, types[kind]) or
                 kind in ('integer', 'number') and isinstance(value, bool)):
        raise ValueError(f'{path}: expected {kind}')
    if 'enum' in schema and value not in schema['enum']:
        raise ValueError(f'{path}: invalid enum')
    if kind == 'object':
        missing = set(schema.get('required', [])) - set(value)
        extra = set(value) - set(schema.get('properties', {}))
        if missing or extra and schema.get('additionalProperties') is False:
            raise ValueError(f'{path}: missing={sorted(missing)}, extra={sorted(extra)}')
        for key, sub in schema.get('properties', {}).items():
            if key in value:
                check(value[key], sub, f'{path}.{key}')
    elif kind == 'array':
        if len(value) > schema.get('maxItems', len(value)):
            raise ValueError(f'{path}: too many items')
        for i, item in enumerate(value):
            check(item, schema['items'], f'{path}[{i}]')
    elif kind in ('integer', 'number') and value < schema.get('minimum', value):
        raise ValueError(f'{path}: below minimum')


def validate(workspace):
    workspace = workspace.resolve()
    result_path = workspace / 'artifacts/result.json'
    if result_path.is_symlink() or workspace not in result_path.resolve().parents:
        raise ValueError('result path escapes workspace')
    result = json.loads(result_path.read_text())
    check(result, json.loads((ROOT / 'contracts/result.schema.json').read_text()))
    pairs = json.loads((ROOT / 'contracts/allowed-actions.json').read_text())
    if result['action_required'] not in pairs[result['conclusion']]:
        raise ValueError('invalid conclusion/action_required pair')
    if any(i >= len(result['evidence']) for i in result['comment']['evidence_indices']):
        raise ValueError('comment refers to missing evidence')
    if len(set(result['artifacts'])) != len(result['artifacts']):
        raise ValueError('duplicate artifacts')
    files = []
    for name in result['artifacts']:
        path = Path(name)
        if path.is_absolute() or '..' in path.parts or not path.parts or path.parts[0] != 'artifacts':
            raise ValueError(f'invalid artifact path: {name}')
        target = workspace / path
        if any(p.is_symlink() for p in [target, *target.parents] if p != workspace.parent):
            raise ValueError(f'symlink artifact: {name}')
        if not target.is_file() or workspace not in target.resolve().parents:
            raise ValueError(f'missing or escaping artifact: {name}')
        if target.stat().st_size > MAX_FILE_BYTES:
            raise ValueError(f'artifact exceeds 10 MiB: {name}')
        files.append({'path': name, 'bytes': target.stat().st_size,
                      'sha256': hashlib.sha256(target.read_bytes()).hexdigest()})
    return {'valid': True, 'conclusion': result['conclusion'],
            'action_required': result['action_required'], 'artifacts': files,
            'notice': 'Schema and file integrity only; no Jira publication or business acceptance implied.'}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--workspace', type=Path, required=True)
    args = parser.parse_args()
    try:
        print(json.dumps(validate(args.workspace), ensure_ascii=False, indent=2))
    except (ValueError, OSError) as exc:
        parser.exit(1, f'validation failed: {exc}\n')
