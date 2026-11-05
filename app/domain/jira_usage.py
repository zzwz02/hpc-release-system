"""Executor-reported usage. Input includes cache; output includes reasoning."""
from datetime import datetime

from app.timeutil import BEIJING_TZ, beijing_now


def count(value):
    return value if type(value) is int and value >= 0 else None


def codex_usage(value):
    """Use the thread total snapshot, never sum successive notifications."""
    if not isinstance(value, dict) or not isinstance(value.get('total'), dict):
        return None
    raw = value['total']
    fields = {'input_tokens': 'inputTokens', 'output_tokens': 'outputTokens',
              'total_tokens': 'totalTokens', 'cache_read_tokens': 'cachedInputTokens',
              'cache_write_tokens': 'cacheWriteInputTokens', 'reasoning_tokens': 'reasoningOutputTokens'}
    result = {key: count(raw.get(native)) for key, native in fields.items()}
    if any(result[key] is None for key in ('input_tokens', 'output_tokens', 'total_tokens')):
        return None
    return {**result, 'source': 'codex', 'partial': False}


def opencode_usage(messages, turn_ids):
    """Sum each bound assistant message once, including failed/tool-call steps.

    OpenCode 1.18.30 stores noncached input and nonreasoning output separately.
    Its native total is optional and provider-dependent; derive our consistent
    total from the five disjoint counters instead.
    """
    infos = {m['info']['id']: m['info'] for m in messages
             if m.get('info', {}).get('role') == 'assistant'
             and m['info'].get('parentID') in turn_ids}
    values = []
    missing = False
    for info in infos.values():
        raw = info.get('tokens') if isinstance(info.get('tokens'), dict) else {}
        cache = raw.get('cache') if isinstance(raw.get('cache'), dict) else {}
        parts = [count(raw.get(k)) for k in ('input', 'output', 'reasoning')]
        parts += [count(cache.get(k)) for k in ('read', 'write')]
        if any(part is None for part in parts):
            missing = True
            continue
        inputs, outputs, reasoning, read, write = parts
        values.append({'input_tokens': inputs + read + write, 'output_tokens': outputs + reasoning,
                       'reasoning_tokens': reasoning, 'cache_read_tokens': read,
                       'cache_write_tokens': write, 'total_tokens': sum(parts)})
    if not values:
        return None
    return {**{key: sum(value[key] for value in values) for key in values[0]},
            'source': 'opencode', 'partial': missing}


def _time(value):
    try:
        parsed = datetime.fromisoformat(value)
        return parsed.replace(tzinfo=BEIJING_TZ) if parsed.tzinfo is None else parsed
    except (TypeError, ValueError):
        return None


def execution_time(turns):
    """Sum execution intervals, excluding queue and pauses before manual resume."""
    now = beijing_now().replace(tzinfo=BEIJING_TZ)
    seconds = 0
    observed = False
    partial = False
    running = False
    for turn in turns:
        start, end = _time(turn['started_at']), _time(turn['finished_at'])
        if turn['status'] == 'running':
            running = True
            end = now
        if start is None:
            partial |= turn['status'] not in ('queued', 'cancelled')
            continue
        if end is None or end < start:
            partial = True
            continue
        observed = True
        seconds += (end - start).total_seconds()
    return {'duration_seconds': round(seconds, 1) if observed else None,
            'duration_partial': partial, 'running': running}
