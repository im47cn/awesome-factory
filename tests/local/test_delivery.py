"""Delivery claims need bound archived evidence, not a convenient overall_status."""
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest

from support import SOURCE


class DeliveryModuleTests(unittest.TestCase):
    def test_delivery_projection_is_available(self):
        self.assertIsNotNone(importlib.util.find_spec('runtime.local.delivery'))


class DeliveryTests(unittest.TestCase):
    def setUp(self):
        from runtime.local import delivery
        self.delivery = delivery
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.write(self.root / '.gitignore', '/artifacts/\n')
        self.write(self.root / 'code.py', 'value = 1\n')
        self.git('init', '-q'); self.git('add', '.')
        self.git('-c', 'user.name=Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'init')
        self.task = self.root / 'artifacts/factory-local/child'
        self.attempt = self.task / 'attempts/run-1'
        self.source = delivery.source_digest(self.root)
        self.binding = {'task_id': 'local-20261203-1234abcd', 'request_sha256': self.hash(b'request\n')}
        self.write(self.task / 'task-identity.json', {'task_id': self.binding['task_id']})
        self.state = {**self.binding, 'schema': 'factory-local/run-state/1', 'attempt_id': 'run-1',
                      'artifact_dir': str(self.attempt), 'stage': 'verify', 'status': 'completed'}
        self.write(self.task / 'run-state.json', self.state)
        self.write(self.attempt / 'request.md', 'request\n')
        self.write(self.attempt / 'state.json', self.state)
        self.write(self.attempt / 'final/result.json', {**self.state, 'overall_status': 'completed'})
        self.write(self.task / 'result.json', {**self.state, 'overall_status': 'completed'})
        self.plan = [{'id': 'unit', 'kind': 'command', 'environment': 'local', 'required': True},
                     {'id': 'mock', 'kind': 'manual', 'environment': 'mock', 'evidence_type': 'browser', 'required': True},
                     {'id': 'real', 'kind': 'manual', 'environment': 'test-environment', 'evidence_type': 'browser', 'required': True}]
        self.receipts = {}
        for stage, names in delivery.REQUIRED_OUTPUTS.items():
            outputs = {}
            for name in names:
                value = {'status': 'passed'} if name.endswith('.json') else name
                if name == 'spec-contract.json':
                    value = {'verification': self.plan}
                if name == 'verification-result.json':
                    value = {**self.binding, 'attempt_id': 'run-1', 'source_sha256': self.source,
                             'verification': [{**row, 'status': 'NOT_RUN'} for row in self.plan]}
                path = self.attempt / 'outputs' / stage / name
                self.write(path, value); self.write(self.task / name, value)
                outputs[name] = self.sha(path)
            self.receipts[stage] = {**self.binding, 'schema': 'factory-local/stage-snapshot/1', 'stage': stage,
                                    'attempt_id': 'run-1', 'artifact_dir': str(self.attempt / 'outputs' / stage),
                                    'source_sha256': self.source, 'outputs': outputs}
        self.refresh_verification()
        self.save()

    def git(self, *args):
        return subprocess.check_output(['git', *args], cwd=self.root).decode().strip()

    @staticmethod
    def hash(data):
        return hashlib.sha256(data).hexdigest()

    def sha(self, path):
        return self.hash(path.read_bytes())

    @staticmethod
    def write(path, value):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(value) if isinstance(value, (dict, list)) else value)

    def save(self):
        self.write(self.task / 'stage-receipts.json', self.receipts)
        self.write(self.attempt / 'manifest.json', {'schema': 'factory-local/attempt-manifest/1', **self.binding,
                   'attempt_id': 'run-1', 'files': {str(p.relative_to(self.attempt)): self.sha(p)
                   for p in self.attempt.rglob('*') if p.is_file() and p.name != 'manifest.json'}})

    def refresh_verification(self, statuses=None):
        contract = self.task / 'spec-contract.json'
        value = {**self.binding, 'attempt_id': 'run-1', 'source_sha256': self.source,
                 'spec_sha256': self.sha(self.task / 'spec.md'), 'contract_sha256': self.sha(contract),
                 'verification': []}
        for row in self.plan:
            status = (statuses or {}).get(row['id'], 'NOT_RUN')
            proof = self.attempt / (row['id'] + '.log')
            self.write(proof, 'actual evidence\n')
            record = {**row, 'status': status, 'artifacts': [{'path': str(proof), 'sha256': self.sha(proof)}]}
            if row['kind'] == 'manual' and status in {'passed', 'failed'}:
                from runtime.local.acceptance import read_evidence
                expected = {**{k: v for k, v in value.items() if k != 'verification'},
                            'schema': 'factory-local/verification-evidence/1', 'checks': [row]}
                original = self.task / 'external' / (row['id'] + '.json')
                self.write(original.parent / proof.name, proof.read_text())
                receipt = {**expected, 'executor': 'real tester', 'checks': [
                    {'id': row['id'], 'environment': row['environment'], 'status': status,
                     'artifacts': [{'path': proof.name, 'sha256': self.sha(proof)}]}]}
                self.write(original, receipt)
                checked, error = read_evidence(expected, original, self.attempt / 'evidence' / row['id'])
                self.assertIsNone(error)
                record.update(checked[row['id']])
            value['verification'].append(record)
        self.replace_output('verify', 'verification-result.json', value)
        self.replace_output('verify', 'verification.request.json', {
            **self.binding, 'source_sha256': self.source, 'spec_sha256': value['spec_sha256'],
            'contract_sha256': value['contract_sha256']})
        self.replace_output('verify', 'quality-gate-receipt.json', {
            **self.binding, 'attempt_id': 'run-1', 'stage': 'verify', 'exit_code': 0,
            'log': str(self.attempt / 'unit.log'), 'log_sha256': self.sha(self.attempt / 'unit.log')})

    def replace_output(self, stage, name, value):
        path = Path(self.receipts[stage]['artifact_dir']) / name
        self.write(path, value); self.write(self.task / name, value)
        self.receipts[stage]['outputs'][name] = self.sha(path)

    def assess(self, **kwargs):
        return self.delivery.assess_child(self.root, self.task, **kwargs)

    def test_independent_dimensions_never_infer_delivery_from_completed(self):
        self.refresh_verification({'unit': 'passed', 'mock': 'passed'}); self.save()
        result = self.assess()
        self.assertEqual(result['dimensions']['code'], 'passed')
        self.assertEqual(result['dimensions']['local_verification'], 'passed')
        self.assertEqual(result['dimensions']['mock_acceptance'], 'passed')
        for key in ('test_environment_acceptance', 'live_integration', 'submitted', 'pushed', 'deployed'):
            self.assertEqual(result['dimensions'][key], 'pending', key)

    def test_missing_child_and_unbound_result_remain_pending(self):
        self.assertEqual(self.delivery.assess_child(self.root, self.task / 'missing')['status'], 'pending')
        (self.task / 'stage-receipts.json').unlink()
        self.assertNotEqual(self.assess()['status'], 'passed')

    def test_wrong_task_revision_source_and_cross_repository_are_rejected(self):
        for kwargs in ({'expected_task_id': 'other'}, {'expected_request_sha256': 'f' * 64},
                       {'expected_source_sha256': 'f' * 64}):
            with self.subTest(kwargs=kwargs):
                self.assertEqual(self.assess(**kwargs)['status'], 'stale')
        self.assertEqual(self.delivery.assess_child(self.root / 'elsewhere', self.task)['status'], 'blocked')

    def test_source_and_index_change_invalidate_code(self):
        self.write(self.root / 'code.py', 'value = 2\n')
        self.assertEqual(self.assess()['dimensions']['code'], 'stale')
        self.write(self.root / 'code.py', 'value = 1\n')
        self.git('add', 'code.py')
        self.assertEqual(self.assess()['dimensions']['code'], 'passed')
        self.write(self.root / 'code.py', 'value = 3\n'); self.git('add', 'code.py')
        self.write(self.root / 'code.py', 'value = 1\n')
        self.assertEqual(self.assess()['dimensions']['code'], 'stale')

    def test_archive_hash_missing_output_and_manifest_are_required(self):
        path = Path(self.receipts['spec']['artifact_dir']) / 'spec.md'
        original = path.read_bytes(); path.write_text('tampered')
        self.assertEqual(self.assess()['stages']['spec'], 'blocked')
        path.write_bytes(original)
        del self.receipts['implement']['outputs']['implement.md']; self.save()
        self.assertEqual(self.assess()['stages']['implement'], 'blocked')
        (self.attempt / 'manifest.json').unlink()
        self.assertEqual(self.assess()['stages']['spec'], 'blocked')

    def test_current_spec_and_final_state_must_match_archive(self):
        self.write(self.task / 'spec.md', 'changed spec')
        self.assertEqual(self.assess()['stages']['spec'], 'blocked')
        self.write(self.task / 'spec.md', (Path(self.receipts['spec']['artifact_dir']) / 'spec.md').read_text())
        self.write(self.attempt / 'state.json', {**self.state, 'task_id': 'other'}); self.save()
        self.assertEqual(self.assess()['status'], 'blocked')

    def test_failure_and_required_missing_checks_are_not_passed(self):
        self.refresh_verification({'unit': 'failed', 'mock': 'passed', 'real': 'passed'}); self.save()
        result = self.assess()
        self.assertEqual(result['dimensions']['local_verification'], 'failed')
        self.assertEqual(result['dimensions']['live_integration'], 'passed')
        self.assertEqual(result['dimensions']['test_environment_acceptance'], 'pending')
        self.assertEqual(result['dimensions']['browser_acceptance'], 'passed')
        self.replace_output('verify', 'verification-result.json', {**self.binding, 'overall_status': 'completed'})
        self.save()
        self.assertEqual(self.assess()['stages']['verify'], 'blocked')

    def test_artifact_escape_symlink_and_manifest_corruption_are_blocked(self):
        self.receipts['spec']['artifact_dir'] = str(self.root); self.save()
        self.assertEqual(self.assess()['stages']['spec'], 'blocked')
        self.receipts['spec']['artifact_dir'] = str(self.attempt / 'outputs/spec'); self.save()
        proof = self.attempt / 'mock.log'; proof.unlink(); proof.symlink_to(self.root / 'code.py')
        self.assertEqual(self.assess()['stages']['spec'], 'blocked')

    def test_git_sha_observation_keeps_submission_push_and_deploy_separate(self):
        expected = {'repository_root': str(self.root), 'head': self.git('rev-parse', 'HEAD'), 'source_sha256': self.source}
        observed = {**expected, 'committed_sha': expected['head'], 'remote_sha': 'f' * 40, 'target_ref': 'refs/heads/feature'}
        result = self.delivery.assess_git_observation(expected, observed)
        self.assertEqual(result, {'submitted': 'passed', 'pushed': 'pending', 'deployed': 'pending'})
        observed['remote_sha'] = expected['head']
        self.assertEqual(self.delivery.assess_git_observation(expected, observed)['pushed'], 'passed')
        for key in ('repository_root', 'head', 'source_sha256'):
            self.assertEqual(self.delivery.assess_git_observation(expected, {**observed, key: 'wrong'})['submitted'], 'stale')
        self.assertEqual(self.delivery.assess_git_observation(expected, None)['submitted'], 'pending')
        self.assertEqual(self.delivery.assess_git_observation(expected, {**observed, 'committed_sha': 'f' * 40})['submitted'], 'pending')
        self.assertEqual(self.delivery.assess_git_observation(expected, {**observed, 'target_ref': 'HEAD'})['pushed'], 'pending')

    def test_valid_manual_archive_survives_original_evidence_deletion(self):
        self.refresh_verification({'unit': 'passed', 'mock': 'passed', 'real': 'passed'}); self.save()
        for path in (self.task / 'external').glob('*'):
            path.unlink()
        self.assertEqual(self.assess()['status'], 'passed')
        self.assertEqual(self.assess()['dimensions']['deployed'], 'pending')

    def test_manual_archive_rejects_changed_executor_and_missing_mapping(self):
        self.refresh_verification({'unit': 'passed', 'mock': 'passed'}); self.save()
        path = self.task / 'verification-result.json'
        original = json.loads(path.read_text())
        value = json.loads(path.read_text())
        value['verification'][1]['executor'] = 'different executor'
        self.replace_output('verify', path.name, value); self.save()
        self.assertEqual(self.assess()['status'], 'blocked')
        self.replace_output('verify', path.name, original)
        mapping = self.attempt / 'evidence/mock/artifact-map.json'
        self.write(mapping, {**json.loads(mapping.read_text()), 'files': []})
        original['verification'][1]['artifact_map_sha256'] = self.sha(mapping)
        self.replace_output('verify', path.name, original); self.save()
        self.assertEqual(self.assess()['status'], 'blocked')

    def integrity_result(self, *, issuer='factory-source-integrity', archive_name='integrity-evidence',
                         evidence_type='integrity'):
        from runtime.local.acceptance import evidence_request, read_evidence, summarize

        planned = {'id': 'V-I', 'kind': 'manual', 'environment': 'local', 'required': True,
                   'evidence_type': evidence_type, 'executor': 'source-integrity', 'status': 'NOT_RUN'}
        self.plan = [planned]
        contract = {'verification': self.plan, 'acceptance': [{'id': 'AC-1', 'verification_ids': ['V-I']}]}
        self.replace_output('spec', 'spec-contract.json', contract)
        expected = evidence_request(self.task, self.binding['task_id'], self.binding['request_sha256'],
                                    self.source, contract)
        source = self.attempt / 'integrity'
        proof = source / 'source-integrity.json'
        self.write(proof, {'status': 'passed'})
        original = source / 'receipt.json'
        self.write(original, {**expected, 'executor': issuer, 'checks': [
            {'id': 'V-I', 'environment': 'local', 'status': 'passed',
             'artifacts': [{'path': proof.name, 'sha256': self.sha(proof)}]}]})
        checked, error = read_evidence(expected, original, self.attempt / archive_name)
        self.assertIsNone(error)
        summary = summarize(contract, checked, quality_passed=True, visual_status='not_required', needs_browser=False)
        return {**expected, **summary, 'attempt_id': self.state['attempt_id']}

    def project_integrity(self, summary):
        self.replace_output('verify', 'verification-result.json', summary)
        self.save()
        return self.assess()

    def test_native_integrity_archive_preserves_selector_and_actual_executor(self):
        summary = self.integrity_result()
        row = summary['verification'][0]
        self.assertEqual(row['executor'], 'factory-source-integrity')
        self.assertEqual(row['executor_selector'], 'source-integrity')
        result = self.project_integrity(summary)
        self.assertEqual(result['dimensions']['local_verification'], 'passed', result['errors'])
        self.assertEqual(result['dimensions']['browser_acceptance'], 'pending')

    def test_legacy_integrity_archive_only_maps_native_issuer_in_planned_native_archive(self):
        for issuer, archive, expected in (
                ('factory-source-integrity', 'integrity-evidence', 'passed'),
                ('another signer', 'integrity-evidence', 'blocked'),
                ('source-integrity', 'integrity-evidence', 'blocked'),
                ('factory-source-integrity', 'verification-evidence', 'blocked')):
            with self.subTest(issuer=issuer, archive=archive):
                summary = self.integrity_result(issuer=issuer, archive_name=archive)
                row = summary['verification'][0]
                row.pop('executor_selector', None)
                row['executor'] = 'source-integrity'  # Previous summaries stored the Spec selector here.
                result = self.project_integrity(summary)
                if expected == 'passed':
                    self.assertEqual(result['dimensions']['local_verification'], expected, result['errors'])
                else:
                    self.assertEqual(result['status'], expected, result)

    def test_native_integrity_archive_cannot_be_projected_as_browser_evidence(self):
        summary = self.integrity_result(evidence_type='browser')
        result = self.project_integrity(summary)
        self.assertEqual(result['status'], 'blocked')
        self.assertIn('Native integrity evidence requires the matching Spec check', result['errors'])

    def test_integrity_selector_cannot_override_archive_or_contract_identity(self):
        summary = self.integrity_result()
        original = summary['verification'][0]
        for patch in ({'executor': 'source-integrity'}, {'executor': 'arbitrary'},
                      {'executor_selector': 'unplanned'}):
            with self.subTest(patch=patch):
                changed = {**summary, 'verification': [{**original, **patch}]}
                self.assertEqual(self.project_integrity(changed)['status'], 'blocked')

    def test_partial_stage_progress_and_unfinished_required_checks(self):
        del self.receipts['verify']; self.save()
        result = self.assess()
        self.assertEqual(result['status'], 'pending')
        self.assertEqual(result['dimensions']['code'], 'passed')
        self.assertEqual(result['dimensions']['local_verification'], 'pending')

    def test_bad_manifest_and_stage_manifest_omissions(self):
        manifest = json.loads((self.attempt / 'manifest.json').read_text())
        self.write(self.attempt / 'manifest.json', {**manifest, 'schema': 'arbitrary'})
        self.assertEqual(self.assess()['status'], 'blocked')
        self.write(self.attempt / 'manifest.json', manifest)
        del manifest['files']['outputs/spec/spec.md']
        self.write(self.attempt / 'manifest.json', manifest)
        self.assertEqual(self.assess()['stages']['spec'], 'blocked')

    def test_malformed_object_attempt_and_current_state(self):
        self.write(self.task / 'run-state.json', [])
        self.assertEqual(self.assess()['status'], 'blocked')
        self.write(self.task / 'run-state.json', {**self.state, 'attempt_id': '../escape'})
        self.assertEqual(self.assess()['status'], 'blocked')
        self.write(self.task / 'run-state.json', {**self.state, 'status': 'running'})
        self.assertEqual(self.assess()['status'], 'blocked')

    def test_verification_environment_substitution_is_blocked(self):
        value = json.loads((self.task / 'verification-result.json').read_text())
        value['verification'][2]['environment'] = 'mock'
        self.replace_output('verify', 'verification-result.json', value); self.save()
        self.assertEqual(self.assess()['status'], 'blocked')

    def joint(self):
        expected = {'task_id': 'parent', 'parent_revision': 2, 'request_sha256': 'a' * 64,
                    'contract_sha256': 'b' * 64, 'repositories': {'admin': {**self.binding, 'source_sha256': self.source}},
                    'checks': [{'id': 'joint', 'environment': 'test-environment', 'required': True}]}
        proof = self.task / 'joint.log'; self.write(proof, 'live result')
        receipt = {**expected, 'schema': 'factory-local/joint-acceptance/1', 'executor': 'tester',
                   'checks': [{'id': 'joint', 'environment': 'test-environment', 'status': 'passed',
                               'artifacts': [{'path': 'joint.log', 'sha256': self.sha(proof)}]}]}
        path = self.task / 'joint.json'; self.write(path, receipt)
        return expected, receipt, path

    def test_joint_acceptance_checks_bound_parent_repositories_environment_and_hash(self):
        expected, receipt, path = self.joint()
        self.assertEqual(self.delivery.assess_acceptance(expected, path)['status'], 'passed')
        for patch in ({'parent_revision': 1}, {'repositories': {}}, {'executor': ''}, {'schema': 'arbitrary'}):
            self.write(path, {**receipt, **patch})
            self.assertEqual(self.delivery.assess_acceptance(expected, path)['status'], 'blocked')
        self.write(path, receipt); self.write(self.task / 'joint.log', 'tampered')
        self.assertEqual(self.delivery.assess_acceptance(expected, path)['status'], 'blocked')
        self.assertEqual(self.delivery.assess_acceptance(expected, None)['status'], 'pending')

    def test_joint_mock_substitution_unknown_duplicate_and_missing_checks(self):
        expected, receipt, path = self.joint()
        row = receipt['checks'][0]
        for checks in ([{**row, 'environment': 'mock'}], [row, row], [{**row, 'id': 'unknown'}],
                       [{**row, 'status': 'invented'}], [{**row, 'artifacts': []}]):
            self.write(path, {**receipt, 'checks': checks})
            self.assertEqual(self.delivery.assess_acceptance(expected, path)['status'], 'blocked')
        for checks, status in (([], 'pending'), ([{**row, 'status': 'failed'}], 'failed'),
                               ([{**row, 'status': 'NOT_RUN'}], 'pending')):
            self.write(path, {**receipt, 'checks': checks})
            self.assertEqual(self.delivery.assess_acceptance(expected, path)['status'], status)

    def test_joint_empty_artifact_is_rejected(self):
        expected, receipt, path = self.joint()
        self.write(self.task / 'joint.log', '')
        receipt['checks'][0]['artifacts'][0]['sha256'] = self.sha(self.task / 'joint.log')
        self.write(path, receipt)
        self.assertEqual(self.delivery.assess_acceptance(expected, path)['status'], 'blocked')

    def test_actual_runner_archives_remain_projectable_after_full_execution(self):
        from test_workflow import WorkflowTests
        case = WorkflowTests('test_fresh_task_runs_every_new_stage_and_real_command_before_completion')
        case.setUp()
        self.addCleanup(case.doCleanups)
        case.test_fresh_task_runs_every_new_stage_and_real_command_before_completion()
        result = self.delivery.assess_child(case.root, case.task)
        self.assertEqual(result['errors'], [])
        for key in ('analysis', 'spec', 'code', 'review', 'local_verification'):
            self.assertEqual(result['dimensions'][key], 'passed', result)

    def test_failed_child_state_does_not_become_completed_by_receipts(self):
        self.state['status'] = 'failed'
        self.write(self.task / 'run-state.json', self.state)
        self.write(self.attempt / 'state.json', self.state)
        self.save()
        self.assertEqual(self.assess()['status'], 'failed')

    def test_untyped_stage_and_missing_hash_never_count_as_passed(self):
        self.receipts['spec']['schema'] = 'arbitrary-pass'
        self.save()
        self.assertEqual(self.assess()['stages']['spec'], 'blocked')
        self.receipts['spec']['schema'] = 'factory-local/stage-snapshot/1'
        self.receipts['spec']['outputs']['spec.md'] = None
        self.save()
        self.assertEqual(self.assess()['stages']['spec'], 'blocked')

    def test_manual_pass_without_archived_receipt_is_blocked(self):
        self.refresh_verification({'unit': 'passed', 'mock': 'passed'}); self.save()
        value = json.loads((self.task / 'verification-result.json').read_text())
        del value['verification'][1]['evidence_archive']
        self.replace_output('verify', 'verification-result.json', value); self.save()
        result = self.assess()
        self.assertEqual(result['status'], 'blocked')
        self.assertNotIn('passed', result['dimensions'].values())

    def test_joint_absolute_evidence_path_is_blocked(self):
        expected, receipt, path = self.joint()
        receipt['checks'][0]['artifacts'][0]['path'] = str(self.task / 'joint.log')
        self.write(path, receipt)
        self.assertEqual(self.delivery.assess_acceptance(expected, path)['status'], 'blocked')

    def test_detailed_quality_failures_override_summary_success(self):
        self.refresh_verification({'unit': 'passed'}); self.save()
        detailed = self.attempt / 'quality/receipt.json'
        self.write(detailed.parent / 'gate.log', 'real failure')
        self.write(detailed, {'task_id': self.binding['task_id'], 'attempt_id': 'run-1', 'stage': 'verify',
                             'results': [{'log': 'artifacts/factory-local/quality/old/gate.log',
                                          'log_sha256': self.sha(detailed.parent / 'gate.log'), 'exit_code': 1}]})
        quality = json.loads((self.task / 'quality-gate-receipt.json').read_text())
        quality.update(detailed_receipt=str(detailed), detailed_receipt_sha256=self.sha(detailed))
        self.replace_output('verify', 'quality-gate-receipt.json', quality); self.save()
        self.assertEqual(self.assess()['dimensions']['local_verification'], 'failed')

    def test_all_child_live_checks_cannot_substitute_joint_environment_acceptance(self):
        self.refresh_verification({'unit': 'passed', 'mock': 'passed', 'real': 'passed'}); self.save()
        result = self.assess()
        self.assertEqual(result['status'], 'passed')
        self.assertEqual(result['dimensions']['local_verification'], 'passed')
        self.assertEqual(result['dimensions']['live_integration'], 'passed')
        self.assertEqual(result['dimensions']['test_environment_acceptance'], 'pending')
        expected, receipt, path = self.joint()
        self.assertEqual(self.delivery.assess_acceptance(expected, path)['status'], 'passed')
        self.assertEqual(self.assess()['dimensions']['test_environment_acceptance'], 'pending')

    def test_explicit_parent_acceptance_can_reference_immutable_child_artifacts(self):
        self.refresh_verification({'real': 'passed'}); self.save()
        expected, receipt, path = self.joint()
        row = json.loads((self.task / 'verification-result.json').read_text())['verification'][2]
        expected['checks'] = [{'id': 'real', 'environment': 'test-environment', 'required': True}]
        self.write(path, {**receipt, 'checks': [row]})
        self.assertEqual(self.delivery.assess_acceptance(expected, path)['status'], 'passed')
        self.assertEqual(self.assess()['dimensions']['test_environment_acceptance'], 'pending')
