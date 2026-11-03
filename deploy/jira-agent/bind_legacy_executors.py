#!/usr/bin/env python3
"""Bind legacy conversations before changing the default executor.

Dry-run by default. --apply requires a new SQLite backup path; run while the
website is stopped so its queue cannot race the migration. Never changes a
session ID, task status, result, or existing binding.
"""
from __future__ import annotations

import argparse
import configparser
import json
import os
import sqlite3
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from app.domain.jira_agent import groups_from_sections
from app.integrations.jira_executor import binding


def migrate(database: Path, config: Path, *, backup: Path | None = None):
    parser = configparser.ConfigParser(interpolation=None)
    if not parser.read(config):
        raise ValueError('configuration file not found')
    groups = groups_from_sections({name.split(':', 1)[1]: {k.upper(): v for k, v in parser[name].items()}
                                  for name in parser.sections() if name.startswith('jira_agent:')})
    with sqlite3.connect(database.resolve().as_uri() + ('?mode=rw' if backup else '?mode=ro'), uri=True) as conn:
        conn.row_factory = sqlite3.Row
        columns = {r[1] for r in conn.execute('PRAGMA table_info(jira_agent_conversations)')}
        active = conn.execute("SELECT count(*) FROM jira_agent_turns WHERE status IN ('queued','running') "
                              "OR comment_status='pending' OR delivery_status='collecting'").fetchone()[0]
        if active:
            raise ValueError('active execution or delivery exists; drain and stop the website first')
        where = " WHERE executor_binding_json=''" if 'executor_binding_json' in columns else ''
        rows = conn.execute('SELECT id,agent_group,workspace FROM jira_agent_conversations' + where).fetchall()
        updates = []
        for row in rows:
            group = groups.get(row['agent_group'])
            if group is None or group.executor_backend != 'codex':
                raise ValueError('legacy group must still have its original Codex configuration')
            if not row['workspace'].startswith(group.workspace_root.rstrip('/') + '/'):
                raise ValueError('legacy workspace differs from configured root; inspect the deployment before binding')
            updates.append((json.dumps(binding(group), ensure_ascii=False), row['id']))
        if backup:
            if backup.exists():
                raise ValueError('backup already exists; refusing overwrite')
            backup.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(backup, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            os.close(fd)
            with sqlite3.connect(backup) as dest:
                conn.backup(dest)
            backup.chmod(0o600)
            conn.execute('BEGIN IMMEDIATE')
            if conn.execute("SELECT count(*) FROM jira_agent_turns WHERE status IN ('queued','running') "
                            "OR comment_status='pending' OR delivery_status='collecting'").fetchone()[0]:
                raise ValueError('active execution appeared during backup; no binding changed')
            if 'executor_binding_json' not in columns:
                conn.execute("ALTER TABLE jira_agent_conversations ADD COLUMN executor_binding_json TEXT NOT NULL DEFAULT ''")
            conn.executemany("UPDATE jira_agent_conversations SET executor_binding_json=? WHERE id=? AND executor_binding_json=''", updates)
            conn.commit()
        return {'apply': backup is not None, 'conversations_to_bind': len(updates), 'active_turns': active}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--database', type=Path, required=True)
    parser.add_argument('--config', type=Path, required=True)
    parser.add_argument('--apply', action='store_true')
    parser.add_argument('--backup', type=Path)
    args = parser.parse_args()
    if args.apply != bool(args.backup):
        parser.error('--apply and --backup must be provided together')
    try:
        print(json.dumps(migrate(args.database, args.config, backup=args.backup), ensure_ascii=False, indent=2))
    except (OSError, ValueError, sqlite3.Error, RuntimeError) as exc:
        parser.exit(1, str(exc) + '\n')
