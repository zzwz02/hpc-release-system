"""Read one Antigravity CLI transcript on the executor and return only token counters."""
import json
import re
import sys
from datetime import datetime
from pathlib import Path
from typing import NamedTuple, Optional
from uuid import UUID

_MAX_RECORD_BYTES = 16 * 1024 * 1024


def _count(value):
    return value if type(value) is int and value >= 0 else None


def _lines(paths, logs):
    # Native chunks split bytes, including JSON records and UTF-8 characters.
    pending = b''
    for path in paths:
        if logs not in path.resolve().parents or not path.is_file():
            raise ValueError('Unexpected Antigravity transcript file')
        with path.open('rb') as stream:
            while part := stream.readline(_MAX_RECORD_BYTES + 1 - len(pending)):
                pending += part
                if len(pending) > _MAX_RECORD_BYTES:
                    raise ValueError('Oversized Antigravity transcript record')
                if pending.endswith(b'\n'):
                    yield pending
                    pending = b''
    if pending:
        yield pending


class ModelStep(NamedTuple):
    input: Optional[int]
    cache_read: Optional[int]
    output: Optional[int]
    thinking: Optional[int]
    created_at: str
    status: str

    @property
    def has_counts(self):
        return None not in (self.input, self.cache_read, self.output)


def session_usage(brain, session_id, started_at):
    # CLI versions use either the compact or the hyphenated UUID spelling.
    uid = UUID(session_id)
    if session_id not in (str(uid), uid.hex):
        raise ValueError('Invalid Antigravity session ID')
    logs = brain.resolve() / session_id / '.system_generated' / 'logs'
    if logs.resolve() != logs:
        raise ValueError('Unexpected Antigravity transcript directory')
    chunks = logs / 'chunks' / 'transcript'
    paths = sorted((p for p in chunks.glob('*.jsonl') if re.fullmatch(r'[0-9]+\.jsonl', p.name)),
                   key=lambda p: int(p.stem))
    transcript = logs / 'transcript.jsonl'
    # The complete transcript overlaps the chunks; it is a separate byte stream.
    streams = [paths, [transcript] if transcript.exists() else []]

    indices, steps = set(), {}
    partial = False
    last_user = -1
    for paths in streams:
        for line in _lines(paths, logs):
            try:
                row = json.loads(line)
            except ValueError:
                partial = True
                continue
            index = _count(row.get('step_index')) if isinstance(row, dict) else None
            if index is None:
                partial = True
                continue
            indices.add(index)
            if row.get('type') == 'USER_INPUT' and row.get('source') == 'USER_EXPLICIT':
                last_user = max(last_user, index)
            if row.get('source') != 'MODEL' or (row.get('type') != 'PLANNER_RESPONSE'
                    and 'input_tokens' not in row and 'output_tokens' not in row):
                continue
            step = ModelStep(_count(row.get('input_tokens')), _count(row.get('cache_read_tokens')),
                             _count(row.get('output_tokens')), _count(row.get('thinking_tokens')),
                             row.get('created_at', ''), row.get('status', ''))
            # The compact transcript overlaps its chunks. Keep a finished, counted copy
            # when the other file still contains an incomplete version of the same step.
            previous = steps.get(index)
            if previous and step.output == previous.output and step.thinking is None:
                step = step._replace(thinking=previous.thinking)
            if previous is None or (step.has_counts, step.status == 'DONE') >= (
                    previous.has_counts, previous.status == 'DONE'):
                steps[index] = step

    known = {index: step for index, step in steps.items() if step.has_counts}
    if not known:
        return None
    latest = max(known)
    timestamp = known[latest].created_at
    try:
        current = int(datetime.fromisoformat(timestamp.replace('Z', '+00:00')).timestamp()) >= int(started_at)
    except (AttributeError, ValueError, OverflowError, OSError):
        current = False
    # Native input excludes cache hits. Native output already includes thinking.
    cache_read = sum(step.cache_read for step in known.values())
    inputs = sum(step.input for step in known.values()) + cache_read
    outputs = sum(step.output for step in known.values())
    thinking = [step.thinking for step in known.values()]
    partial = (partial or len(indices) != max(indices) + 1 or len(known) != len(steps)
               or not 0 <= last_user <= latest or not current or any(step.status != 'DONE' for step in steps.values()))
    return {'input_tokens': inputs, 'output_tokens': outputs, 'total_tokens': inputs + outputs,
            'cache_read_tokens': cache_read, 'cache_write_tokens': None,
            'reasoning_tokens': sum(thinking) if None not in thinking else None,
            'source': 'antigravity', 'partial': partial}


if __name__ == '__main__':
    result = session_usage(Path.home() / '.gemini/antigravity-cli/brain', sys.argv[1], float(sys.argv[2]))
    print(json.dumps(result))
