"""Repair feedback uses validator-accepted reports and immutable source bindings."""
from contextlib import redirect_stderr
import io
import json
from pathlib import Path
import shutil
import subprocess
import tempfile
from types import SimpleNamespace
from unittest.mock import patch

from test_acceptance import FactoryCase
from support import runner


class SpecFeedbackTests(FactoryCase):
    def failed_spec(self):
        self.initialize()
        self.good_contract = json.loads((self.task/'spec-contract.json').read_text())
        self.good_spec = (self.task/'spec.md').read_text()
        broken = json.loads(json.dumps(self.good_contract))
        broken['verification'][1]['steps'] = 'single string'
        broken['acceptance'][0]['requirement_ids'] = ['wrong-id']
        broken['scope']['allowed_files'].append('../INJECT_ARBITRARY_TEXT')
        self.cli = ['--task', 'original', '--request-file', str(self.request), '--only-stage', 'spec']

        def generate(*_):
            (self.task/'spec.md').write_text(self.good_spec)
            runner.write_json(self.task/'spec-contract.json', broken)
            return subprocess.CompletedProcess([], 0, '', '')

        with patch.object(runner, 'omp', side_effect=generate):
            self.assertEqual(runner.main([*self.cli, '--from-stage', 'spec']), 2)
        state = runner.object_file(self.task/'run-state.json')
        self.assertEqual((state['stage'], state['status']), ('spec', 'failed'))
        self.assertNotIn('spec', runner.object_file(self.task/'stage-receipts.json'))
        return Path(state['artifact_dir'])

    def test_cli_resume_repairs_semantic_failures_using_only_same_attempt_diagnostics(self):
        prior = self.failed_spec()
        with_feedback = []
        def repair(stage, prompt, *_):
            self.assertEqual(stage, 'spec')
            feedback = runner.ACTIVE_ATTEMPT.get().directory/'spec-validation-feedback.json'
            self.assertIn(str(feedback), prompt)
            record = runner.object_file(feedback)
            self.assertEqual(record['originating_attempt_id'], prior.name)
            self.assertEqual(record['diagnostics'], [
                {'field': 'verification[1].steps', 'code': 'manual_steps_string_array', 'item_id': 'V-M'},
                {'field': 'acceptance[0].requirement_ids', 'code': 'unknown_requirement_ids', 'item_id': 'AC-1'}])
            self.assertEqual(record['other_error_count'], 2)
            self.assertEqual(record['requirement_ids'], ['RQ-1'])
            self.assertNotIn('INJECT_ARBITRARY_TEXT', feedback.read_text() + prompt)
            self.assertFalse((feedback.parent/'spec-review-feedback.json').exists())
            with_feedback.append(feedback)
            (self.task/'spec.md').write_text(self.good_spec)
            runner.write_json(self.task/'spec-contract.json', self.good_contract)
            return subprocess.CompletedProcess([], 0, '', '')
        with patch.object(runner, 'omp', side_effect=repair):
            self.assertEqual(runner.main([*self.cli, '--resume']), 0)
        self.assertEqual(len(with_feedback), 1)
        self.assertEqual(runner.object_file(self.task/'spec-validation.json')['status'], 'passed')
        self.assertNotIn('spec-review', runner.object_file(self.task/'stage-receipts.json'))

    def test_validation_feedback_ignores_ineligible_or_unbound_history(self):
        prior = self.failed_spec()
        state = runner.object_file(self.task/'run-state.json')
        for override in ({'status': 'passed'}, {'stage': 'spec-review'}, {'task_id': 'another-task'},
                         {'workflow_version': 'another-version'}, {'request_sha256': 'another-request'}):
            with self.subTest(override=override):
                self.assertIsNone(runner.spec_validation_feedback(self.task, self.request, {**state, **override}, {}))
        manifest_file = prior/'manifest.json'
        manifest = runner.object_file(manifest_file)
        report = prior/'partial/spec-validation.json'
        original_report = runner.object_file(report)
        with self.subTest('model failed before validator'):
            report.unlink()
            del manifest['files']['partial/spec-validation.json']
            runner.write_json(manifest_file, manifest)
            self.assertIsNone(runner.spec_validation_feedback(self.task, self.request, state, {}))
        for incomplete in ({**original_report, 'status': 'passed'}, {'schema': original_report['schema'],
                           'status': 'blocked', 'errors': ['precondition failed before validation']}):
            with self.subTest(report=incomplete):
                runner.write_json(report, incomplete)
                manifest['files']['partial/spec-validation.json'] = runner.digest(report)
                runner.write_json(manifest_file, manifest)
                self.assertIsNone(runner.spec_validation_feedback(self.task, self.request, state, {}))
        for invalid in (42, {'verification': None, 'acceptance': 2}):
            with self.subTest(contract=invalid):
                contract = prior/'partial/spec-contract.json'
                runner.write_json(contract, invalid)
                digest = runner.digest(contract)
                runner.write_json(report, {**original_report, 'contract_sha256': digest,
                                           'errors': ['unexpected content']})
                manifest['files'].update({'partial/spec-contract.json': digest,
                                          'partial/spec-validation.json': runner.digest(report)})
                runner.write_json(manifest_file, manifest)
                record = runner.spec_validation_feedback(self.task, self.request, state, {})
                self.assertEqual((record['diagnostics'], record['other_error_count']), ([], 1))
        with self.subTest('untrusted legacy item ID is excluded from feedback'):
            unsafe = 'DO NOT COPY THIS ID'
            runner.write_json(contract, {'verification': [{'id': unsafe}]})
            digest = runner.digest(contract)
            runner.write_json(report, {**original_report, 'contract_sha256': digest,
                                       'errors': [f'{unsafe}: 缺少人工验证步骤']})
            manifest['files'].update({'partial/spec-contract.json': digest,
                                      'partial/spec-validation.json': runner.digest(report)})
            runner.write_json(manifest_file, manifest)
            record = runner.spec_validation_feedback(self.task, self.request, state, {})
            self.assertEqual(record['diagnostics'],
                             [{'field': 'verification[0].steps', 'code': 'manual_steps_string_array'}])
            self.assertNotIn(unsafe, json.dumps(record))

    def test_validation_feedback_rejects_tampered_archive(self):
        prior = self.failed_spec()
        state = runner.object_file(self.task/'run-state.json')
        for override, message in (({'attempt_id': '../escape'}, 'attempt_id 无效'),
                                  ({'reason': 'rewritten failure'}, '恢复状态不一致')):
            with self.subTest(override=override), self.assertRaisesRegex(ValueError, message):
                runner.spec_validation_feedback(self.task, self.request, {**state, **override}, {})
        manifest_file = prior/'manifest.json'
        manifest = runner.object_file(manifest_file)
        runner.write_json(manifest_file, {**manifest, 'task_id': 'different'})
        with self.assertRaisesRegex(ValueError, '归档身份不匹配'):
            runner.spec_validation_feedback(self.task, self.request, state, {})
        runner.write_json(manifest_file, manifest)
        path = prior/'partial/spec-validation.json'
        report = runner.object_file(path)
        path.unlink()
        path.symlink_to(self.task/'spec-validation.json')
        with self.assertRaisesRegex(ValueError, '符号链接'):
            runner.spec_validation_feedback(self.task, self.request, state, {})
        path.unlink()
        runner.write_json(path, {**report, 'contract_sha256': 'rewritten'})
        with self.assertRaisesRegex(ValueError, '摘要已改变'):
            runner.spec_validation_feedback(self.task, self.request, state, {})
        manifest['files']['partial/spec-validation.json'] = runner.digest(path)
        runner.write_json(manifest_file, manifest)
        with self.assertRaisesRegex(ValueError, '未绑定原始失败产物'):
            runner.spec_validation_feedback(self.task, self.request, state, {})
        del manifest['files']['partial/spec-validation.json']
        runner.write_json(manifest_file, manifest)
        with self.assertRaisesRegex(ValueError, '缺少归档清单记录'):
            runner.spec_validation_feedback(self.task, self.request, state, {})

    def test_cli_repeated_resume_rejects_source_drift_or_tampering_until_explicit_restart(self):
        prior = self.failed_spec()
        path = prior/'partial/spec-validation.json'
        original = path.read_bytes()
        state = (self.task/'run-state.json').read_bytes()
        for cause, message in (('archive', '摘要已改变'), ('source', '原 Spec 输入已变化')):
            with self.subTest(cause=cause):
                if cause == 'archive':
                    path.write_text('{}')
                else:
                    path.write_bytes(original)
                    self.write('src/unrelated.ts', 'export const edited = true')
                for _ in range(2):
                    errors = io.StringIO()
                    with patch.object(runner, 'omp') as model, redirect_stderr(errors):
                        self.assertEqual(runner.main([*self.cli, '--resume']), 2)
                    model.assert_not_called()
                    self.assertIn(message, errors.getvalue())
                    self.assertIn('--from-stage spec', errors.getvalue())
                    self.assertEqual((self.task/'run-state.json').read_bytes(), state)
        def fresh(stage, prompt, *_):
            self.assertEqual(stage, 'spec')
            self.assertNotIn('spec-validation-feedback.json', prompt)
            (self.task/'spec.md').write_text(self.good_spec)
            # As in a live run, let Factory bind the current version and hashes.
            self.good_contract.pop('source_sha256')
            runner.write_json(self.task/'spec-contract.json', self.good_contract)
            return subprocess.CompletedProcess([], 0, '', '')
        with patch.object(runner, 'omp', side_effect=fresh):
            self.assertEqual(runner.main([*self.cli, '--from-stage', 'spec']), 0)
        self.assertEqual(runner.object_file(self.task/'spec-validation.json')['status'], 'passed')

    def validated_report(self, gap=True, extra=False):
        # Real builder + validator, fixture OMP; preserve frozen context/outputs.
        self.initialize()
        report = json.loads((self.task/'spec-review-result.json').read_text())
        context = Path(report['context'])
        expected = json.loads((context.parent/'outputs/spec-review/spec-review-input.json').read_text())
        expected.pop('context'); expected.pop('manifest')
        if gap:
            report['acceptance'][0].update(verdict='gap', reason='Missing protected-file evidence')
            report['findings'] = [{'id': 'F-1', 'severity': 'high',
                'description': 'Add verifiable scope checks',
                'evidence': [{'path': 'request.md', 'quote': self.request.read_text()}]}]
        if extra:
            report['acceptance'][0]['approved'] = True
            report['acceptance'][0]['evidence'][0]['status'] = 'passed'
            report['findings'][0]['status'] = 'approved'
        checked = runner.validate_spec_review(expected, report, context, ['RQ-1'], ['CL-1'], ['AC-1'])
        runner.write_json(self.task/'spec-review-result.json', checked)
        archived = context.parent/'outputs/spec-review/spec-review-result.json'
        runner.write_json(archived, checked)
        return checked, archived

    def current_attempt(self, source):
        attempt = runner.Attempt(self.task, self.request, {'authorized_end_stage': 'spec-review'})
        target = attempt.directory/'superseded/spec-review-result.json'
        target.parent.mkdir()
        shutil.copy2(source, target)
        return attempt, target

    def revision_attempt(self, report, source):
        task = self.root/'artifacts/factory-local/child'
        task.mkdir()
        directory = task/'attempts/repair'
        directory.mkdir(parents=True)
        attempt = SimpleNamespace(task=task, directory=directory, id='repair',
            task_id=runner.task_identity(task), request_sha256=runner.digest(self.request))
        runner.write_json(task/'revision.json', {'parent_task_id': report['task_id'],
            'historical_evidence': [{'path': source.relative_to(self.root/'artifacts/factory-local').as_posix(),
                                     'sha256': runner.digest(source)}]})
        return attempt

    def test_spec_retry_receives_only_validated_diagnostic_fields(self):
        _, source = self.validated_report(extra=True)
        attempt, _ = self.current_attempt(source)
        runner.write_json(self.task/'revision.json', {'required_verification': [
            {'id': 'V-LEGACY-REQUIRED', 'kind': 'manual', 'environment': 'test-environment'}]})
        prompts = []
        token = runner.ACTIVE_ATTEMPT.set(attempt)
        try:
            with patch.object(runner, 'omp', side_effect=lambda stage, prompt, *args: (
                    prompts.append(prompt) or subprocess.CompletedProcess([], 0, '{}', ''))):
                runner.run_model_stage('spec', 'Write current Spec', self.task/'spec.log', 'fixture', 10, self.config)
        finally:
            runner.ACTIVE_ATTEMPT.reset(token)
        feedback = attempt.directory/'spec-review-feedback.json'
        payload = json.loads(feedback.read_text())
        self.assertIn(str(feedback), prompts[0])
        self.assertIn('V-LEGACY-REQUIRED', prompts[0])
        self.assertIn('NOT_RUN', prompts[0])
        self.assertEqual(payload['reports'][0]['gaps']['requirement_coverage'], [])
        self.assertEqual(payload['reports'][0]['gaps']['acceptance'][0]['id'], 'AC-1')
        self.assertNotIn('"approved"', json.dumps(payload))
        self.assertNotIn('"status"', json.dumps(payload))
        self.assertIn('not business authority', payload['role'])

    def test_model_cannot_rewrite_feedback_source_or_frozen_context(self):
        report, archived = self.validated_report()
        attempt, source = self.current_attempt(archived)
        original = source.read_bytes()
        context_file = Path(report['context'])/'request.md'
        context_original = context_file.read_bytes()
        def mutate(*args):
            source.write_text('{}')
            context_file.write_text('fake request')
            (attempt.directory/'spec-review-feedback.json').write_text('{}')
            return subprocess.CompletedProcess([], 0, '{}', '')
        token = runner.ACTIVE_ATTEMPT.set(attempt)
        try:
            with patch.object(runner, 'omp', side_effect=mutate):
                with self.assertRaisesRegex(ValueError, '阶段输入完整性失败'):
                    runner.run_model_stage('spec', 'Write', self.task/'spec.log', 'fixture', 10, self.config)
        finally:
            runner.ACTIVE_ATTEMPT.reset(token)
        self.assertEqual(source.read_bytes(), original)
        self.assertEqual(context_file.read_bytes(), context_original)

    def test_revision_feedback_revalidates_full_report_and_hash(self):
        report, source = self.validated_report()
        attempt = self.revision_attempt(report, source)
        self.assertEqual(runner.spec_review_feedback(attempt)['reports'][0]['originating_task_id'], report['task_id'])
        source.write_text('{}')
        with self.assertRaisesRegex(ValueError, '摘要已改变'):
            runner.spec_review_feedback(attempt)

    def test_historical_feedback_from_another_request_is_not_reused(self):
        report, source = self.validated_report()
        attempt = self.revision_attempt(report, source)
        attempt.request_sha256 = '0'*64
        self.assertIsNone(runner.spec_review_feedback(attempt))

    def test_wrong_parent_is_rejected(self):
        report, source = self.validated_report()
        attempt = self.revision_attempt(report, source)
        revision = json.loads((attempt.task/'revision.json').read_text())
        revision['parent_task_id'] = 'wrong-parent'
        runner.write_json(attempt.task/'revision.json', revision)
        with self.assertRaisesRegex(ValueError, '父任务绑定'):
            runner.spec_review_feedback(attempt)

    def test_historical_reference_cannot_escape_task_root(self):
        report, source = self.validated_report()
        attempt = self.revision_attempt(report, source)
        with tempfile.TemporaryDirectory() as directory:
            outside = Path(directory)/'spec-review-result.json'
            outside.write_text('{}')
            runner.write_json(attempt.task/'revision.json', {'parent_task_id': report['task_id'],
                'historical_evidence': [{'path': str(outside), 'sha256': runner.digest(outside)}]})
            with self.assertRaisesRegex(ValueError, '越界'):
                runner.spec_review_feedback(attempt)

    def test_incomplete_current_report_cannot_suppress_valid_history(self):
        report, source = self.validated_report()
        attempt = self.revision_attempt(report, source)
        target = attempt.directory/'superseded/spec-review-result.json'
        target.parent.mkdir()
        runner.write_json(target, {'schema': 'factory-local/spec-review-result/1',
            'task_id': attempt.task_id, 'request_sha256': attempt.request_sha256})
        with self.assertRaisesRegex(ValueError, '只读上下文'):
            runner.spec_review_feedback(attempt)

    def test_current_report_requires_archived_bytes_and_complete_evidence(self):
        report, archived = self.validated_report()
        attempt, source = self.current_attempt(archived)
        report['acceptance'][0].pop('evidence')
        runner.write_json(source, report)
        with self.assertRaisesRegex(ValueError, '原始归档输出'):
            runner.spec_review_feedback(attempt)
        shutil.copy2(source, archived)
        with self.assertRaisesRegex(ValueError, '缺少证据'):
            runner.spec_review_feedback(attempt)

    def test_current_review_supersedes_historical_gaps(self):
        old_report, old_source = self.validated_report()
        self.task = self.root/'artifacts/factory-local/new-current'
        self.task.mkdir()
        self.request = self.write('artifacts/factory-local/new-current/request.md', self.request.read_text())
        _, current = self.validated_report(gap=False)
        attempt, _ = self.current_attempt(current)
        runner.write_json(self.task/'revision.json', {'parent_task_id': old_report['task_id'],
            'historical_evidence': [{'path': old_source.relative_to(self.root/'artifacts/factory-local').as_posix(),
                                    'sha256': runner.digest(old_source)}]})
        self.assertIsNone(runner.spec_review_feedback(attempt))
