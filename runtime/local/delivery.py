"""Read-only projections: each delivery claim needs its own bound evidence."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import subprocess

from .worktree import snapshot

REQUIRED_OUTPUTS = {
    'requirement': ['requirement.md', 'requirement-contract.json', 'requirement-validation.json'],
    'clarification': ['clarification-contract.json', 'clarification-result.json'],
    'spec': ['spec.md', 'spec-contract.json', 'spec-validation.json'],
    'spec-review': ['spec-review-input.json', 'spec-review-result.json'],
    'implement': ['implement.md', 'implemented-files.txt', 'implement-changes.json', 'scope-result.json'],
    'review': ['review-input.json', 'review-result.json'],
    'verify': ['verification.request.json', 'verification-result.json', 'quality-gate-receipt.json',
               'verify-scope-result.json', 'verify-preflight-result.json'],
}
_UNSET = object()
DIMENSIONS = ('analysis', 'spec', 'code', 'review', 'local_verification', 'mock_acceptance',
              'browser_acceptance', 'live_integration', 'test_environment_acceptance', 'submitted', 'pushed', 'deployed')


def source_digest(root: Path) -> str:
    return hashlib.sha256(json.dumps(snapshot(Path(root)), sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _object(path):
    value = json.loads(path.read_bytes())
    if not isinstance(value, dict):
        raise ValueError('Evidence must be an object')
    return value


def _file(root, path, expected=_UNSET):
    path = Path(path)
    if (not path.is_relative_to(root) or not path.resolve().is_relative_to(root.resolve())
            or any(p.is_symlink() for p in [path, *path.parents] if p.is_relative_to(root))
            or not path.is_file()):
        raise ValueError('Evidence path missing, outside repository, or symlinked')
    if expected is not _UNSET and hashlib.sha256(path.read_bytes()).hexdigest() != expected:
        raise ValueError('Evidence SHA-256 mismatch')
    return path


def _bound(actual, expected, keys):
    if any(actual.get(key) != expected.get(key) or expected.get(key) is None for key in keys):
        raise ValueError('Evidence task, revision, repository, source or Spec binding mismatch')


def _status(rows):
    return 'failed' if any(r['status'] == 'failed' for r in rows) else 'passed' if rows and all(
        r['status'] == 'passed' for r in rows) else 'pending'


def _child_artifact_row(directory, row, planned):
    selector = planned.get('executor')
    if 'executor_selector' in row and row['executor_selector'] != selector:
        raise ValueError('Verification executor selector does not match Spec')
    if row.get('evidence_archive') != str(directory / 'integrity-evidence'):
        return row
    if (selector, planned['kind'], planned.get('evidence_type'), planned['environment']) != (
            'source-integrity', 'manual', 'integrity', 'local'):
        raise ValueError('Native integrity evidence requires the matching Spec check')
    # Older verification summaries replaced the issuer with the Spec selector.
    # Only this native archive has a known issuer; _artifacts still verifies the receipt itself.
    if 'executor_selector' not in row and row.get('executor') == selector:
        return {**row, 'executor': 'factory-source-integrity'}
    if row.get('executor') != 'factory-source-integrity':
        raise ValueError('Native integrity evidence issuer mismatch')
    return row


def _artifacts(root, rows, expected=None):
    for row in rows:
        if row.get('evidence_archive'):
            directory = Path(row['evidence_archive'])
            receipt = _object(_file(root, directory / 'receipt.json', row['receipt_sha256']))
            if expected is not None:
                _bound(receipt, expected, ('task_id', 'request_sha256', 'source_sha256', 'spec_sha256', 'contract_sha256'))
            mapping = _object(_file(root, directory / 'artifact-map.json', row['artifact_map_sha256']))
            original = next((r for r in receipt['checks'] if r['id'] == row['id']), {})
            _bound(original, row, ('id', 'environment', 'status', 'artifacts'))
            if mapping.get('receipt_sha256') != row['receipt_sha256'] or receipt.get('executor') != row.get('executor'):
                raise ValueError('Manual evidence archive binding mismatch')
            mapped = []
            for item in original['artifacts']:
                saved = next((r for r in mapping['files'] if r['original_path'] == item['path'] and r['sha256'] == item['sha256']), None)
                if saved is None:
                    raise ValueError('Manual evidence artifact missing from archive map')
                mapped.append({'path': str(directory / saved['archived_path']), 'sha256': saved['sha256']})
            _artifacts(root, [{**original, 'artifacts': mapped}])
            continue
        if row.get('status') not in {'passed', 'failed', 'NOT_RUN', 'pending', 'blocked'}:
            raise ValueError('Invalid check status')
        artifacts = row.get('artifacts', [])
        if not isinstance(artifacts, list) or (row['status'] in {'passed', 'failed'} and not artifacts):
            raise ValueError('Executed checks require evidence')
        for item in artifacts:
            path = Path(item['path'])
            _file(root, root / path, item['sha256'])
            if not (root / path).stat().st_size:
                raise ValueError('Empty verification evidence')


def assess_acceptance(expected: dict, receipt_path: Path | None) -> dict:
    """Joint acceptance is independent from every child's local and mock checks."""
    if receipt_path is None or not Path(receipt_path).exists():
        return {'status': 'pending', 'checks': [], 'error': 'Missing acceptance receipt'}
    try:
        path = Path(receipt_path).absolute()
        receipt = _object(_file(path.parent, path))
        _bound(receipt, expected, ('task_id', 'parent_revision', 'request_sha256', 'contract_sha256', 'repositories'))
        if receipt.get('schema') != 'factory-local/joint-acceptance/1' or not str(receipt.get('executor', '')).strip():
            raise ValueError('Missing acceptance schema or executor')
        plan = {r['id']: r for r in expected['checks']}
        rows, seen = receipt['checks'], set()
        for row in rows:
            cid = row['id']
            if cid not in plan or cid in seen or row.get('environment') != plan[cid]['environment']:
                raise ValueError('Unknown/duplicate check or substituted environment')
            seen.add(cid)
            if any(Path(item['path']).is_absolute() for item in row.get('artifacts', [])):
                raise ValueError('Acceptance artifact paths must be relative')
        _artifacts(path.parent, rows)
        required = [next((r for r in rows if r['id'] == p['id']), {'status': 'NOT_RUN'})
                    for p in plan.values() if p.get('required', True)]
        return {'status': _status(required), 'checks': rows, 'error': None}
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        return {'status': 'blocked', 'checks': [], 'error': str(exc)}


def assess_git_observation(expected: dict, observation: dict | None) -> dict:
    """The caller supplies a real Git observation; this does not perform remote writes."""
    result = dict.fromkeys(('submitted', 'pushed', 'deployed'), 'pending')
    if observation is not None:
        try:
            _bound(observation, expected, ('repository_root', 'head', 'source_sha256'))
            if observation.get('committed_sha') == expected['head']:
                result['submitted'] = 'passed'
                if (observation.get('remote_sha') == expected['head']
                        and str(observation.get('target_ref', '')).startswith('refs/heads/')):
                    result['pushed'] = 'passed'
        except (ValueError, KeyError, TypeError, AttributeError):
            result.update(submitted='stale', pushed='stale')
    return result


def assess_child(repo_root: Path, task_path: Path, expected_task_id=None,
                 expected_request_sha256=None, expected_source_sha256=None) -> dict:
    root, task = Path(repo_root).resolve(), Path(task_path).absolute()
    result = {'status': 'pending', 'binding': {}, 'dimensions': dict.fromkeys(DIMENSIONS, 'pending'),
              'stages': dict.fromkeys(REQUIRED_OUTPUTS, 'pending'), 'errors': []}
    try:
        if not task.resolve().is_relative_to(root / 'artifacts/factory-local'):
            raise ValueError('Child task belongs to a different repository')
        if not task.exists():
            return result
        state = _object(_file(task, task / 'run-state.json'))
        identity = _object(_file(task, task / 'task-identity.json'))
        _bound(identity, state, ('task_id',))
        source = source_digest(root)
        result['binding'] = {**{k: state[k] for k in ('task_id', 'request_sha256')},
                             'repository_root': str(root), 'source_sha256': source}
        for key, expected in [('task_id', expected_task_id), ('request_sha256', expected_request_sha256),
                              ('source_sha256', expected_source_sha256)]:
            if expected is not None and result['binding'][key] != expected:
                result.update(status='stale', dimensions=dict.fromkeys(DIMENSIONS, 'stale'))
                return result
        receipts, manifests = _object(_file(task, task / 'stage-receipts.json')), {}
        def archive(attempt_id):
            if not isinstance(attempt_id, str) or Path(attempt_id).name != attempt_id:
                raise ValueError('Invalid attempt ID')
            directory = task / 'attempts' / attempt_id
            if attempt_id not in manifests:
                manifest = _object(_file(task, directory / 'manifest.json'))
                _bound(manifest, {**state, 'attempt_id': attempt_id}, ('task_id', 'request_sha256', 'attempt_id'))
                if manifest.get('schema') != 'factory-local/attempt-manifest/1' or not manifest.get('files'):
                    raise ValueError('Missing complete attempt manifest')
                for name, digest in manifest['files'].items():
                    _file(directory, directory / name, digest)
                _file(directory, directory / 'request.md', state['request_sha256'])
                prior = _object(_file(directory, directory / 'state.json', manifest['files']['state.json']))
                _bound(prior, manifest, ('task_id', 'request_sha256', 'attempt_id'))
                manifests[attempt_id] = manifest
            return directory, manifests[attempt_id]
        directory, manifest = archive(state['attempt_id'])
        archived_state = _object(directory / 'state.json')
        if archived_state != state:
            raise ValueError('Current run state differs from archived attempt')
        _file(directory, directory / 'final/result.json', manifest['files']['final/result.json'])
        _bound(_object(directory / 'final/result.json'), state, ('task_id', 'request_sha256', 'attempt_id'))
        for stage, required in REQUIRED_OUTPUTS.items():
            if stage not in receipts:
                continue
            try:
                row = receipts[stage]
                if row.get('schema') != 'factory-local/stage-snapshot/1':
                    raise ValueError('Invalid stage receipt schema')
                _bound(row, {**state, 'stage': stage}, ('task_id', 'request_sha256', 'stage'))
                attempt, saved = archive(row['attempt_id'])
                output = Path(row['artifact_dir'])
                if output != attempt / 'outputs' / stage or not set(required).issubset(row['outputs']):
                    raise ValueError('Missing stage outputs or invalid archive directory')
                for name, digest in row['outputs'].items():
                    _file(output, output / name, digest)
                    if saved['files'].get(str((output / name).relative_to(attempt))) != digest:
                        raise ValueError('Stage output absent from attempt manifest')
                    if name in required:
                        _file(task, task / name, digest)
                if stage in {'implement', 'review'} and row.get('source_sha256') != source:
                    result['stages'][stage] = 'stale'
                else:
                    result['stages'][stage] = 'passed'
            except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
                result['stages'][stage] = 'blocked'; result['errors'].append(f'{stage}: {exc}')
        dims, stages = result['dimensions'], result['stages']
        for dim, prerequisites in {'analysis': ['requirement', 'clarification'], 'spec': ['spec', 'spec-review'],
                                   'code': ['implement'], 'review': ['review']}.items():
            values = [stages[s] for s in prerequisites]
            dims[dim] = next((v for v in ('blocked', 'stale', 'pending') if v in values), 'passed')
        if stages['verify'] == 'passed':
            verified = _object(task / 'verification-result.json')
            binding = {**state, 'source_sha256': source,
                       'spec_sha256': hashlib.sha256((task / 'spec.md').read_bytes()).hexdigest(),
                       'contract_sha256': hashlib.sha256((task / 'spec-contract.json').read_bytes()).hexdigest()}
            _bound(verified, binding, ('task_id', 'request_sha256', 'attempt_id', 'source_sha256', 'spec_sha256', 'contract_sha256'))
            plan = _object(task / 'spec-contract.json')['verification']
            checks, seen = verified['verification'], set()
            for row in checks:
                planned = next((p for p in plan if p['id'] == row['id']), None)
                if planned is None or row['id'] in seen or row.get('environment') != planned['environment']:
                    raise ValueError('Verification ID/environment does not match Spec')
                seen.add(row['id'])
                if planned['kind'] == 'manual' and row.get('status') in {'passed', 'failed'} and not row.get('evidence_archive'):
                    raise ValueError('Manual checks require archived acceptance receipts')
                _artifacts(directory, [_child_artifact_row(directory, row, planned)], binding)
            quality = _object(task / 'quality-gate-receipt.json')
            _bound(quality, {**state, 'stage': 'verify'}, ('task_id', 'request_sha256', 'attempt_id', 'stage'))
            _file(directory, Path(quality['log']), quality['log_sha256'])
            if quality.get('detailed_receipt'):
                detailed_path = _file(directory, Path(quality['detailed_receipt']), quality['detailed_receipt_sha256'])
                detailed = _object(detailed_path)
                _bound(detailed, {**state, 'stage': 'verify'}, ('task_id', 'attempt_id', 'stage'))
                for command in detailed['results']:
                    _file(directory, detailed_path.parent / Path(command['log']).name, command['log_sha256'])
                if not detailed['results'] or any(row['exit_code'] for row in detailed['results']):
                    quality['exit_code'] = 1
            rows = [{**p, **next((r for r in checks if r['id'] == p['id']), {'status': 'NOT_RUN'})}
                    for p in plan if p.get('required', True)]
            dims['local_verification'] = _status([r for r in rows if r['environment'] == 'local']) if quality['exit_code'] == 0 else 'failed'
            for dim, selected in [('mock_acceptance', [r for r in rows if r['environment'] == 'mock']),
                                  ('browser_acceptance', [r for r in rows if r.get('evidence_type') == 'browser']),
                                  ('live_integration', [r for r in rows if r['environment'] == 'test-environment'])]:
                dims[dim] = _status(selected)
            # Joint environment acceptance belongs to the parent receipt, never a child's live checks.
        result['binding'].update({k: hashlib.sha256((task / n).read_bytes()).hexdigest()
                                  for k, n in [('spec_sha256', 'spec.md'), ('contract_sha256', 'spec-contract.json')] if (task / n).is_file()})
        result['status'] = 'failed' if state.get('status') == 'failed' else 'blocked' if state.get('status') in {'blocked', 'interrupted'} or result['errors'] else 'stale' if 'stale' in stages.values() else 'passed' if all(
            stages[s] == 'passed' for s in stages) and all(dims[d] == 'passed' for d in DIMENSIONS[:8]) else 'pending'
    except (OSError, ValueError, KeyError, TypeError, AttributeError, subprocess.CalledProcessError) as exc:
        result['status'] = 'blocked'; result['errors'].append(str(exc))
        result['dimensions'] = {key: 'blocked' if value == 'passed' else value for key, value in result['dimensions'].items()}
        result['stages'] = {stage: 'blocked' if status == 'pending' or stage == 'verify' else status
                            for stage, status in result['stages'].items()}
    return result
