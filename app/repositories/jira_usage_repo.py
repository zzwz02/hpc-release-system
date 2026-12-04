"""One latest cumulative usage snapshot per execution session, not per poll."""
import json

from app.domain.jira_usage import execution_time
from app.repositories.base import dumps_json
from app.timeutil import beijing_timestamp


def initialize(conn):
    conn.execute('''CREATE TABLE IF NOT EXISTS jira_agent_usage (
        conversation_id TEXT NOT NULL REFERENCES jira_agent_conversations(id) ON DELETE CASCADE,
        thread_id TEXT NOT NULL, remote_turn_id TEXT NOT NULL,
        usage_json TEXT NOT NULL, finalized INTEGER NOT NULL DEFAULT 0,
        updated_at TEXT NOT NULL, PRIMARY KEY(conversation_id, thread_id)
    )''')


def save(conn, conversation_id, thread_id, remote_turn_id, usage, *, finalized=False):
    if usage is None:
        return
    # A rotated or incomplete ACP transcript must not replace a more complete
    # cumulative snapshot. For equal totals prefer the fully reported one.
    conn.execute('''INSERT INTO jira_agent_usage VALUES(?,?,?,?,?,?)
        ON CONFLICT(conversation_id,thread_id) DO UPDATE SET
        remote_turn_id=excluded.remote_turn_id, usage_json=excluded.usage_json,
        finalized=excluded.finalized, updated_at=excluded.updated_at
        WHERE json_extract(excluded.usage_json,'$.source') IS NOT 'antigravity'
           OR (json_extract(excluded.usage_json,'$.total_tokens'), NOT json_extract(excluded.usage_json,'$.partial'))
           >= (json_extract(jira_agent_usage.usage_json,'$.total_tokens'),
               NOT json_extract(jira_agent_usage.usage_json,'$.partial'))''',
        (conversation_id, thread_id, remote_turn_id, dumps_json(usage), int(finalized), beijing_timestamp()))


def finish(conn, conversation_id, thread_id, remote_turn_id):
    conn.execute('''UPDATE jira_agent_usage SET finalized=1
        WHERE conversation_id=? AND thread_id=? AND remote_turn_id=?''',
        (conversation_id, thread_id, remote_turn_id))


def metrics(conn, conversation_id):
    turns = [dict(row) for row in conn.execute('''SELECT status,started_at,finished_at,codex_turn_id
        FROM jira_agent_turns WHERE conversation_id=? ORDER BY seq''', (conversation_id,))]
    result = execution_time(turns)
    snapshots = list(conn.execute('SELECT * FROM jira_agent_usage WHERE conversation_id=?', (conversation_id,)))
    result['tokens'] = None
    if not snapshots:
        return result
    values = [json.loads(row['usage_json']) for row in snapshots]
    keys = ('input_tokens', 'output_tokens', 'total_tokens', 'cache_read_tokens', 'cache_write_tokens', 'reasoning_tokens')
    result['tokens'] = {key: sum(value[key] for value in values) if all(value.get(key) is not None for value in values)
                        else None for key in keys}
    last = turns[-1] if turns else {}
    result['tokens'].update(
        status='reported' if (all(row['finalized'] and not value['partial'] for row, value in zip(snapshots, values))
            and last.get('status') not in ('queued', 'running')
            and last.get('codex_turn_id') in {row['remote_turn_id'] for row in snapshots}) else 'partial',
        sources=sorted({value['source'] for value in values}),
        updated_at=max(row['updated_at'] for row in snapshots))
    return result
