"""Local multi-repository task coordination; never merge, push or deploy implicitly."""
from __future__ import annotations

from contextlib import contextmanager
import datetime as dt
import fcntl
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import uuid

from . import crossrepo_contracts, delivery
from .policy import sensitive_path

SCHEMA = 'factory-local/coordinated-task/1'
THROUGH = ('spec-review', 'verify')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encode(value):
    return (json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + '\n').encode()


def read(path):
    if path.is_symlink() or any(p.is_symlink() for p in path.parents):
        raise ValueError('任务文件不能经过符号链接')
    return path.read_bytes()


def write(path, data):
    if path.is_symlink() or any(p.is_symlink() for p in path.parents):
        raise ValueError('任务文件不能经过符号链接')
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name('.' + path.name + '-' + uuid.uuid4().hex)
    with temporary.open('xb') as output:
        output.write(data)
    temporary.replace(path)


@contextmanager
def locked(directory):
    if directory.is_symlink() or any(p.is_symlink() for p in directory.parents):
        raise ValueError('任务目录不能经过符号链接')
    path = directory / '.coordination.lock'
    if path.is_symlink():
        raise ValueError('任务锁不能是符号链接')
    with path.open('a') as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as exc:
            raise ValueError('协作任务已有执行者') from exc
        yield


def repositories(plan):
    rows = plan.get('repositories') if isinstance(plan, dict) else None
    if (not isinstance(plan, dict) or plan.get('schema') != 'factory-local/coordination-plan/1'
            or set(plan) - {'schema', 'repositories', 'contracts', 'acceptance_checks'}
            or not isinstance(rows, list) or not rows):
        raise ValueError('缺少受控协作计划和仓库清单')
    result, roots = {}, set()
    for row in rows:
        if (not isinstance(row, dict) or set(row) != {'id', 'root', 'domain', 'task', 'request'}
                or row.get('domain') not in {'frontend', 'backend', 'fullstack'}
                or not isinstance(row.get('request'), str) or not row['request'].strip()
                or len(row['request'].encode('utf-8')) > 262144
                or any(not isinstance(row.get(key), str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', row[key])
                       for key in ('id', 'task')) or row['id'] in result):
            raise ValueError('仓库标识、领域或子任务名无效')
        root = Path(row['root'])
        if (not root.is_absolute() or root.is_symlink() or not root.is_dir()
                or any(parent.is_symlink() for parent in root.parents)):
            raise ValueError('仓库根目录必须是实际绝对目录')
        root = root.resolve()
        actual = subprocess.check_output(['git', 'rev-parse', '--show-toplevel'], cwd=root, text=True).strip()
        if root in roots or Path(actual).resolve() != root:
            raise ValueError('仓库重复或目录不是 Git 工作树根')
        result[row['id']], roots = root, roots | {root}
    return result


def acceptance_checks(plan):
    checks, seen = plan.get('acceptance_checks', []), set()
    if not isinstance(checks, list):
        raise ValueError('联合验收清单必须是数组')
    for row in checks:
        if (not isinstance(row, dict) or set(row) != {'id', 'environment', 'required'}
                or not isinstance(row.get('id'), str) or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_-]{0,63}', row['id'])
                or row['id'] in seen or row.get('environment') not in {'local', 'mock', 'test-environment'}
                or type(row.get('required')) is not bool):
            raise ValueError('联合验收编号、环境或必验标志无效')
        seen.add(row['id'])
    return checks


def _runtime():
    return {name: digest((Path(__file__).parent / name).read_bytes()) for name in
            ('coordination.py', 'crossrepo_contracts.py', 'delivery.py', 'worktree.py', 'policy.py', 'runner.py')}


def _request(path):
    if sensitive_path(path.name):
        raise ValueError('不读取凭据作为需求或确认依据')
    data = read(path)
    if not data.strip() or len(data) > 262144:
        raise ValueError('需求或确认依据为空或超过 256 KiB')
    data.decode('utf-8')
    return data


def _history(directory, pointer):
    expected = pointer['revision_sha256']
    for n in range(pointer['revision'], 0, -1):
        folder = directory / 'revisions' / str(n)
        raw = read(folder / 'revision.json')
        value = json.loads(raw)
        if (digest(raw) != expected or value.get('task_id') != pointer['task_id']
                or value.get('revision') != n or value.get('inherited_passes') != []):
            raise ValueError('需求修订历史链已改变')
        for name, sha in value['inputs'].items():
            if name not in {'request.md', 'plan.json', 'contracts.json', 'confirmation.txt'} or digest(read(folder / name)) != sha:
                raise ValueError('需求修订历史输入已改变')
        if n > 1:
            if value.get('previous', {}).get('revision') != n - 1:
                raise ValueError('需求修订历史缺少父版本')
            expected = value['previous']['sha256']
        elif value.get('previous') is not None:
            raise ValueError('初始需求不能指向其他历史')


def load(directory):
    pointer = json.loads(read(directory / 'task.json'))
    if pointer.get('schema') != SCHEMA or not re.fullmatch(r'fullstack-[0-9]{8}-[0-9a-f]{8}', pointer.get('task_id', '')):
        raise ValueError('协作任务身份无效')
    n = pointer.get('revision')
    if type(n) is not int or n < 1:
        raise ValueError('需求修订版本无效')
    _history(directory, pointer)
    revision_dir = directory / 'revisions' / str(n)
    data = read(revision_dir / 'revision.json')
    value = json.loads(data)
    if digest(data) != pointer.get('revision_sha256') or value.get('task_id') != pointer['task_id']:
        raise ValueError('当前需求修订记录已改变')
    if value.get('runtime') != _runtime():
        raise ValueError('协作运行时已变化；审核升级后重新建立任务，不沿用旧收据')
    for name, expected in value['inputs'].items():
        if name not in {'request.md', 'plan.json', 'contracts.json', 'confirmation.txt'} or digest(read(revision_dir / name)) != expected:
            raise ValueError('需求、契约或确认依据的历史快照已改变')
    plan = json.loads(read(revision_dir / 'plan.json'))
    roots = repositories(plan)
    acceptance_checks(plan)
    contracts = json.loads(read(revision_dir / 'contracts.json'))
    changes = crossrepo_contracts.check(roots, contracts)
    if changes:
        raise ValueError('跨仓契约来源已变化：' + json.dumps(changes, ensure_ascii=False))
    return pointer, value, plan, roots, contracts


def _publish(directory, task_id, revision, request, plan, *, reason, confirmation=None, quote=None, previous=None):
    roots = repositories(plan)
    acceptance_checks(plan)
    contracts = crossrepo_contracts.capture(roots, plan.get('contracts', {'contracts': []}))
    inputs = {'request.md': request, 'plan.json': encode(plan), 'contracts.json': encode(contracts)}
    if confirmation is not None:
        if not isinstance(quote, str) or not quote.strip() or quote not in confirmation.decode():
            raise ValueError('需求变更必须逐字引用操作者确认依据')
        inputs['confirmation.txt'] = confirmation
    value = {'task_id': task_id, 'revision': revision, 'previous': previous, 'reason': reason,
             'confirmation_quote': quote, 'runtime': _runtime(),
             'inputs': {name: digest(data) for name, data in inputs.items()},
             'created_at': dt.datetime.now(dt.timezone.utc).isoformat(), 'inherited_passes': []}
    revision_dir = directory / 'revisions' / str(revision)
    if revision_dir.exists():
        raise ValueError('需求修订目录已存在，拒绝覆盖历史')
    for name, data in inputs.items():
        write(revision_dir / name, data)
    write(revision_dir / 'revision.json', encode(value))
    pointer = {'schema': SCHEMA, 'task_id': task_id, 'revision': revision,
               'revision_sha256': digest(encode(value))}
    write(directory / 'task.json', encode(pointer))
    write(directory / 'current-requirement.md', request)
    return pointer


def create(directory, request_path, plan_path):
    request, plan = _request(request_path), json.loads(read(plan_path))
    repositories(plan)
    if directory.exists():
        raise ValueError('协作任务目录必须是新目录')
    directory.mkdir(parents=True)
    task_id = 'fullstack-' + dt.datetime.now(dt.timezone.utc).strftime('%Y%m%d') + '-' + uuid.uuid4().hex[:8]
    with locked(directory):
        return _publish(directory, task_id, 1, request, plan, reason='initial-explicit-request')


def revise(directory, request_path, confirmation_path, quote, reason, plan_path=None):
    if not isinstance(reason, str) or not reason.strip():
        raise ValueError('需求修订必须说明原因')
    with locked(directory):
        # Existing contracts may be precisely what this confirmed revision updates.
        pointer = json.loads(read(directory / 'task.json'))
        _history(directory, pointer)
        old_dir = directory / 'revisions' / str(pointer['revision'])
        old = read(old_dir / 'revision.json')
        if digest(old) != pointer['revision_sha256']:
            raise ValueError('父修订记录已改变')
        plan = json.loads(read(plan_path)) if plan_path else json.loads(read(old_dir / 'plan.json'))
        return _publish(directory, pointer['task_id'], pointer['revision'] + 1, _request(request_path), plan,
                        reason=reason, confirmation=_request(confirmation_path), quote=quote,
                        previous={'revision': pointer['revision'], 'sha256': pointer['revision_sha256']})


def child_input(directory, pointer, value, row):
    binding = {'task_id': pointer['task_id'], 'revision': pointer['revision'],
               'revision_sha256': pointer['revision_sha256'], 'repository': row['id'],
               'request_sha256': value['inputs']['request.md'],
               'contract_sha256': value['inputs']['contracts.json'],
               'read_only_context': {'directory': str(directory / 'revisions' / str(pointer['revision'])),
                                     'files': ['request.md', 'plan.json', 'contracts.json']}}
    domain = {'frontend': '前端', 'backend': '后端', 'fullstack': '前端与后端'}[row['domain']]
    return ('# 本仓执行需求\n\n本仓领域：' + domain + '。\n' + row['request']
            + '\n\n# 协作版本与只读背景\n\n'
            + '以下定位只用于核对共同需求和规则，不扩大本仓执行范围。\n```json\n'
            + json.dumps(binding, ensure_ascii=True) + '\n```\n'
            + '仅按本仓需求实施；其他仓资料只读。不得扩大授权、修改数据库、合并或部署。\n').encode()


def acceptance_request(directory):
    pointer, value, plan, roots, contracts = load(directory)
    bindings = {}
    for row in plan['repositories']:
        task = roots[row['id']] / 'artifacts/factory-local' / (row['task'] + '-r' + str(pointer['revision']))
        child = delivery.assess_child(roots[row['id']], task, expected_request_sha256=digest(
            child_input(directory, pointer, value, row)))
        if not _local_complete(child):
            raise ValueError('联合验收前子任务尚未完成当前版本验证：' + row['id'])
        bindings[row['id']] = child['binding']
    return {'task_id': pointer['task_id'], 'parent_revision': pointer['revision'],
            'request_sha256': value['inputs']['request.md'], 'contract_sha256': value['inputs']['contracts.json'],
            'repositories': bindings, 'checks': acceptance_checks(plan)}


def _local_complete(child):
    return child['status'] in {'passed', 'pending'} and not child['errors'] and all(child['dimensions'][key] == 'passed'
                                       for key in ('analysis', 'spec', 'code', 'review', 'local_verification'))


def status(directory, evidence=None):
    pointer, value, plan, roots, contracts = load(directory)
    children = {}
    for row in plan['repositories']:
        task = roots[row['id']] / 'artifacts/factory-local' / (row['task'] + '-r' + str(pointer['revision']))
        expected = digest(child_input(directory, pointer, value, row))
        children[row['id']] = delivery.assess_child(roots[row['id']], task, expected_request_sha256=expected)
        observed = directory / 'observations' / (row['id'] + '.json')
        if observed.exists():
            record = json.loads(read(observed))
            binding = {'repository_root': str(roots[row['id']]),
                       'head': subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=roots[row['id']], text=True).strip(),
                       'source_sha256': delivery.source_digest(roots[row['id']])}
            if any(record.get(key) != pointer[key] for key in ('task_id', 'revision', 'revision_sha256')):
                result = {'submitted': 'stale', 'pushed': 'stale', 'deployed': 'pending'}
            else:
                result = delivery.assess_git_observation(binding, record['observation'])
            children[row['id']]['dimensions'].update(result)
    joint = {'status': 'pending', 'checks': [], 'error': '联合验收证据未提供'}
    if evidence is not None:
        joint = delivery.assess_acceptance(acceptance_request(directory), evidence)
    return {**pointer, 'children': children, 'contract_sha256': value['inputs']['contracts.json'],
            'status': 'local_completed' if all(_local_complete(child) for child in children.values()) else 'pending',
            'joint_acceptance': joint, 'deployed': 'not_observed',
            'boundary': '本地验证、推送、部署与真实环境验收分别记录，不能相互替代。'}


def observe_git(directory, repository, target_ref):
    if not isinstance(target_ref, str) or not target_ref.startswith('refs/heads/') or any(c.isspace() for c in target_ref):
        raise ValueError('必须显式提供目标远端分支完整引用')
    pointer, _, _, roots, _ = load(directory)
    if repository not in roots:
        raise ValueError('仓库未登记')
    root = roots[repository]
    head = subprocess.check_output(['git', 'rev-parse', 'HEAD'], cwd=root, text=True).strip()
    source = delivery.source_digest(root)
    dirty = subprocess.check_output(['git', 'status', '--porcelain=v1'], cwd=root, text=True).strip()
    process = subprocess.run(['git', 'ls-remote', '--heads', 'origin', target_ref], cwd=root,
                             capture_output=True, text=True, timeout=30)
    rows = [line.split() for line in process.stdout.splitlines()]
    remote = next((parts[0] for parts in rows if len(parts) == 2 and parts[1] == target_ref), None)
    expected = {'repository_root': str(root), 'head': head, 'source_sha256': source}
    observation = {**expected, 'committed_sha': None if dirty else head,
                   'remote_sha': remote if process.returncode == 0 else None, 'target_ref': target_ref}
    report = {**pointer, 'repository': repository, 'observation': observation,
              'result': delivery.assess_git_observation(expected, observation),
              'binding_scope': 'current checkout; does not rewrite historical verification receipts'}
    write(directory / 'observations' / (uuid.uuid4().hex + '.json'), encode(report))
    write(directory / 'observations' / (repository + '.json'), encode(report))
    return report


def run_child(directory, repository, through, *, timeout=1800, model=None):
    if through not in THROUGH:
        raise ValueError('只支持 spec-review 或 verify 执行上限')
    if type(timeout) is not int or timeout <= 0 or not isinstance(model, str) or not model.strip():
        raise ValueError('必须显式指定可用模型和正整数超时')
    with locked(directory):
        pointer, value, plan, roots, contracts = load(directory)
        if repository not in roots:
            raise ValueError('仓库未登记')
        root = roots[repository]
        entry = root / '.factory/run.py'
        if not entry.is_file() or entry.is_symlink() or entry.parent.is_symlink():
            raise ValueError('业务仓尚未接入本地 Factory Runner；不能用分类成功冒充全栈接入完成')
        observed = status(directory)
        child = observed['children'][repository]
        complete = _local_complete(child) if through == 'verify' else (
            child['status'] in {'passed', 'pending'} and not child['errors']
            and all(child['dimensions'][key] == 'passed' for key in ('analysis', 'spec')))
        if complete:
            return observed
        row = next(row for row in plan['repositories'] if row['id'] == repository)
        name = row['task'] + '-r' + str(pointer['revision'])
        task = root / 'artifacts/factory-local' / name
        request = child_input(directory, pointer, value, row)
        path = task / 'coordinated-request.md'
        if path.exists() and read(path) != request:
            raise ValueError('子任务需求已改变，不覆盖或沿用旧 Spec')
        write(path, request)
        from .runner import classify
        if classify(path, task)['domain'] != row['domain']:
            raise ValueError('本仓需求与声明领域不一致；请修订拆分，不由背景资料扩大范围')
        argv = [sys.executable, str(entry), '--task', name, '--request-file', str(path),
                '--model', model, '--authorize-through', through, '--only-stage', through]
        if (task / 'run-state.json').exists():
            argv.append('--resume')
        call = directory / 'calls' / uuid.uuid4().hex
        call.mkdir(parents=True)
        process = subprocess.Popen(argv, cwd=root, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                   text=True, start_new_session=True)
        try:
            stdout, stderr = process.communicate(timeout=timeout)
        except (subprocess.TimeoutExpired, KeyboardInterrupt) as exc:
            try:
                os.killpg(process.pid, signal.SIGTERM)
            except ProcessLookupError:
                pass
            try:
                stdout, stderr = process.communicate(timeout=5)
            except subprocess.TimeoutExpired:
                os.killpg(process.pid, signal.SIGKILL)
                stdout, stderr = process.communicate()
            write(call / 'stdout.log', stdout.encode())
            write(call / 'stderr.log', stderr.encode())
            write(call / 'result.json', encode({'repository': repository,
                  'status': 'interrupted' if isinstance(exc, KeyboardInterrupt) else 'timeout',
                  'revision': pointer['revision']}))
            if isinstance(exc, KeyboardInterrupt):
                raise
            raise ValueError('子 Runner 超时；请检查其任务状态后恢复') from exc
        write(call / 'stdout.log', stdout.encode())
        write(call / 'stderr.log', stderr.encode())
        write(call / 'result.json', encode({'repository': repository, 'revision': pointer['revision'],
              'exit_code': process.returncode, 'through': through, 'request_sha256': digest(request)}))
        load(directory)  # Recheck shared inputs after the child returned.
        report = status(directory)
        report['child_exit_code'] = process.returncode
        write(call / 'child-result.json', encode(report['children'][repository]))
        write(directory / 'delivery.json', encode(report))
        return report
