"""Read-only, bounded contract evidence; equality covers explicit JSON projections only.

A matching record does not establish runtime compatibility, approval, or equivalence
between frontend display rules and server operation rules.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import re
import stat

from .policy import relative_path, sensitive_path

SCHEMA = 'factory-local/crossrepo-contracts/1'
MAX_SOURCE = 65536
MAX_TOTAL = 262144


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(',', ':'), allow_nan=False)


def _sha(value):
    return hashlib.sha256(value).hexdigest()


def _object(value, required, optional=()):
    if not isinstance(value, dict) or not set(required) <= value.keys() or value.keys() - set(required) - set(optional):
        raise ValueError('契约对象字段缺失或未知')


def _rows(value, minimum=1, maximum=64):
    if not isinstance(value, list) or not minimum <= len(value) <= maximum:
        raise ValueError('契约列表缺失、为空或超出上限')
    return value


def _id(value):
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,63}', value):
        raise ValueError('契约/仓库 ID 无效')
    return value


def _roots(repositories):
    if not isinstance(repositories, dict) or not 1 <= len(repositories) <= 64:
        raise ValueError('必须明确登记参与仓库')
    roots = {}
    for name, value in repositories.items():
        _id(name)
        if not isinstance(value, (str, Path)):
            raise ValueError('仓库根路径无效')
        path = Path(value)
        if path.is_symlink() or not path.is_dir():
            raise ValueError('仓库根路径缺失或为符号链接')
        roots[name] = path.resolve()
    return roots


def _name(value):
    name = relative_path(value)
    forbidden = {'.git', '.factory', '.rules', '.taskflow', '.rankup', 'artifacts', 'outputs',
                 'mission.md', 'agents.md', 'claude.md', 'lefthook.yml', 'lefthook.yaml'}
    if '\x00' in name or len(name) > 1024 or sensitive_path(name) or any(p.startswith('.') or p.lower() in forbidden for p in name.split('/')):
        raise ValueError('契约来源触及凭据、治理或产物路径')
    return name


def _pointer(value):
    if not isinstance(value, str) or len(value) > 2048 or (value and not value.startswith('/')) or re.search(r'~(?![01])', value):
        raise ValueError('JSON pointer 无效')
    return [part.replace('~1', '/').replace('~0', '~') for part in value.split('/')[1:]] if value else []


def _plan(roots, value):
    _object(value, {'contracts'})
    seen = set()
    for entry in _rows(value['contracts'], 0):
        _object(entry, {'id', 'provider', 'consumers', 'kind', 'sources'}, {'comparison'})
        identifier = _id(entry['id'])
        if identifier in seen:
            raise ValueError('契约 ID 重复')
        seen.add(identifier)
        provider = _id(entry['provider'])
        consumers = [_id(name) for name in _rows(entry['consumers'], maximum=16)]
        participants = {provider, *consumers}
        if len(participants) != len(consumers) + 1 or not participants <= roots.keys():
            raise ValueError('契约参与仓库未知或重复')
        if entry['kind'] not in ('api', 'display-rule', 'operation-rule'):
            raise ValueError('契约类别无效')
        sources, covered = set(), set()
        for source in _rows(entry['sources'], maximum=128):
            _object(source, {'repository', 'path', 'role'}, {'quote', 'sha256'})
            repository, path = _id(source['repository']), _name(source['path'])
            if repository not in participants or source['role'] != ('provider' if repository == provider else 'consumer'):
                raise ValueError('来源仓库或提供/消费角色不匹配')
            if (repository, path) in sources:
                raise ValueError('契约来源重复')
            sources.add((repository, path)); covered.add(repository)
            quote = source.get('quote')
            if (entry['kind'] != 'api' or quote is not None) and (not isinstance(quote, str) or not quote.strip() or len(quote) > MAX_SOURCE):
                raise ValueError('文本规则必须引用非空原文')
            if 'sha256' in source and (not isinstance(source['sha256'], str) or not re.fullmatch('[0-9a-f]{64}', source['sha256'])):
                raise ValueError('来源 SHA256 无效')
        if covered != participants:
            raise ValueError('契约缺少参与仓库的实际来源')
        if 'comparison' in entry:
            _object(entry['comparison'], {'projections'})
            if entry['kind'] != 'api':
                raise ValueError('文本规则仅登记引用，不能推断语义等价')
            projections, covered = set(), set()
            for projection in _rows(entry['comparison']['projections'], 2, 128):
                _object(projection, {'repository', 'path', 'pointer'})
                key = (_id(projection['repository']), _name(projection['path']))
                _pointer(projection['pointer'])
                ref = (*key, projection['pointer'])
                if key not in sources or ref in projections:
                    raise ValueError('比较引用未登记来源或重复')
                projections.add(ref); covered.add(key[0])
            if covered != participants:
                raise ValueError('比较必须包含所有提供/消费仓库')
    return json.loads(_json(value))


def _read(root, name):
    path = root / name
    if (not path.resolve().is_relative_to(root) or any(p.is_symlink() for p in (path, *path.parents) if p.is_relative_to(root))
            or not stat.S_ISREG(path.stat().st_mode)):
        raise ValueError('契约来源缺失、越界或为符号链接')
    with path.open('rb') as handle:
        data = handle.read(MAX_SOURCE + 1)
    if not data.strip() or len(data) > MAX_SOURCE:
        raise ValueError('契约来源为空或超过 64 KiB')
    return data


def _pairs(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('JSON 来源存在重复字段')
        result[key] = value
    return result


def _constant(value):
    raise ValueError('JSON 来源包含非标准数值：' + value)


def _project(content, pointer):
    value = json.loads(content, object_pairs_hook=_pairs, parse_constant=_constant)
    for part in _pointer(pointer):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and re.fullmatch(r'0|[1-9][0-9]*', part) and int(part) < len(value):
            value = value[int(part)]
        else:
            raise ValueError('JSON pointer 未匹配实际端点/字段：' + pointer)
    return _sha(_json(value).encode('utf-8'))


def _build(roots, plan, reader):
    contracts, total = [], 0
    for entry in plan['contracts']:
        snapshots, contents = [], {}
        for source in entry['sources']:
            data = reader(entry['id'], source['repository'], source['path'])
            total += len(data)
            content, digest = data.decode('utf-8'), _sha(data)
            if not data.strip() or len(data) > MAX_SOURCE or total > MAX_TOTAL:
                raise ValueError('契约证据为空或超过大小上限')
            if ('sha256' in source and digest != source['sha256']) or ('quote' in source and source['quote'] not in content):
                raise ValueError('来源摘要或规则原文不匹配')
            snapshots.append({**source, 'content': content, 'sha256': digest})
            contents[(source['repository'], source['path'])] = content
        projections = [{**row, 'sha256': _project(contents[(row['repository'], row['path'])], row['pointer'])}
                       for row in entry.get('comparison', {}).get('projections', [])]
        if len({row['sha256'] for row in projections}) > 1:
            raise ValueError('声明的端点/字段投影不一致：' + entry['id'])
        contracts.append({'id': entry['id'], 'kind': entry['kind'], 'provider': entry['provider'],
                          'consumers': entry['consumers'], 'sources': snapshots, 'projections': projections,
                          'comparison_status': 'matched' if projections else 'recorded-only'})
    record = {'schema': SCHEMA, 'repositories': {key: str(path) for key, path in roots.items()}, 'plan': plan,
              'plan_sha256': _sha(_json(plan).encode('utf-8')), 'contracts': contracts}
    return {**record, 'record_sha256': _sha(_json(record).encode('utf-8'))}


def capture(repositories, contract_plan):
    """Freeze declared UTF-8 files; compare only explicitly selected JSON values."""
    try:
        roots = _roots(repositories)
        plan = _plan(roots, contract_plan)
        return _build(roots, plan, lambda _identifier, repository, path: _read(roots[repository], path))
    except (OSError, TypeError, UnicodeError, RecursionError, OverflowError) as error:
        raise ValueError('无法捕获有效契约来源：' + str(error)) from error


def check(repositories, record):
    """Validate frozen evidence before reading sources, then report byte drift."""
    try:
        roots = _roots(repositories)
        _object(record, {'schema', 'repositories', 'plan', 'plan_sha256', 'contracts', 'record_sha256'})
        if record['schema'] != SCHEMA or len(_json(record).encode('utf-8')) > MAX_TOTAL * 8:
            raise ValueError('契约记录协议或大小无效')
        plan = _plan(roots, record['plan'])
        frozen = {}
        for entry in _rows(record['contracts'], 0):
            for source in entry['sources']:
                key = (entry['id'], source['repository'], source['path'])
                if key in frozen:
                    raise ValueError('冻结来源重复')
                frozen[key] = source['content'].encode('utf-8')
        rebuilt = _build(roots, plan, lambda identifier, repository, path: frozen[(identifier, repository, path)])
        if _json(rebuilt) != _json(record):
            raise ValueError('契约记录内容、计划或仓库绑定损坏')
    except (ValueError, OSError, KeyError, TypeError, AttributeError, UnicodeError, RecursionError, OverflowError) as error:
        return [{'kind': 'invalid-record', 'reason': str(error)}]
    changes = []
    for entry in record['contracts']:
        for source in entry['sources']:
            change = {'contract_id': entry['id'], 'repository': source['repository'], 'path': source['path']}
            try:
                if _sha(_read(roots[source['repository']], source['path'])) != source['sha256']:
                    changes.append({**change, 'kind': 'source-drift'})
            except (ValueError, OSError) as error:
                changes.append({**change, 'kind': 'source-unavailable', 'reason': str(error)})
    return changes
