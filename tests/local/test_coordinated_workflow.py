"""The parent coordinator launches real pinned child stages in two isolated repos."""
import json
from pathlib import Path
import shutil
import sys
import unittest

from support import SOURCE
from test_acceptance import FactoryCase
from runtime.local import coordination


# This entrypoint substitutes only model output. Actual stages, validation,
# commands, receipts, archives and resume behavior remain owned by the runner.
CHILD_ENTRYPOINT = r'''
import json
from pathlib import Path
import subprocess
import sys
from unittest.mock import patch

sys.path.insert(0, __TESTS__)
from support import runner
from test_acceptance import FactoryCase

case = FactoryCase()
case.root = Path.cwd().resolve()
case.config = json.loads((case.root / '.factory/factory-local.json').read_text())
case.request = Path(sys.argv[sys.argv.index('--request-file') + 1])
case.task = case.request.parent
runner.AWESOME_RULES_ROOT = case.root / '.rules'

def model(*args):
    stage = args[0]
    if stage == 'requirement':
        case.requirement(case.task, case.request)
    elif stage == 'clarification':
        case.clarify(case.task, case.request)
    elif stage == 'spec':
        inputs = json.loads((case.task / 'spec-input.json').read_text())
        case.contract = {
            **inputs, 'schema': 'factory-local/spec-contract/2', 'goal': 'value becomes 2',
            'scope': {'allowed_files': ['src/allowed.ts'], 'non_goals': ['No other source edits']},
            'acceptance': [{'id': 'AC-1', 'criterion': 'value is 2', 'requirement_ids': ['RQ-1'],
                            'clarification_ids': ['CL-1'], 'verification_ids': ['V-C', 'V-I']}],
            'verification': [{'id': 'V-C', 'kind': 'command',
                              'argv': case.config['verification_commands'][0]['argv'],
                              'environment': 'local', 'required': True, 'status': 'NOT_RUN'},
                             {'id': 'V-I', 'kind': 'manual', 'evidence_type': 'integrity',
                              'executor': 'source-integrity', 'steps': ['Check changes against the allowed scope'],
                              'environment': 'local', 'required': True, 'status': 'NOT_RUN'}],
            'external_requirements': []}
        runner.write_json(case.task / 'spec-contract.json', case.contract)
        (case.task / 'spec.md').write_text(f"{inputs['task_id']} AC-1 src/allowed.ts")
    elif stage == 'implement':
        (case.root / 'src/allowed.ts').write_text('export const value = 2\n')
    elif stage == 'spec-review':
        return case.spec_review_response(*args)
    elif stage == 'review':
        return case.review_response(*args)
    else:
        raise AssertionError('Unexpected model stage: ' + stage)
    return subprocess.CompletedProcess(['fixture model'], 0, '{}', '')

with patch.object(runner, 'omp', side_effect=model):
    raise SystemExit(runner.main(sys.argv[1:]))
'''


class CoordinatedWorkflowTests(unittest.TestCase):
    def setUp(self):
        self.repositories = {}
        for name in ('backend', 'frontend'):
            fixture = FactoryCase()
            fixture.setUp()
            self.addCleanup(fixture.doCleanups)
            root = fixture.root
            fixture.write('.rules/skills/factory-routing.json', {
                'schema': 'factory-local/skill-routing/1', 'skills': {'fixture': {'always': True},
                    **{skill: {'explicit_only': True} for skill in fixture.config['workflow_skills'].values()}}})
            fixture.write('.rules/skills/fixture/SKILL.md', '---\nname: fixture\n---\nObserve the declared requirement.\n')
            fixture.config['verification_commands'] = [{'id': 'behavior', 'argv': [sys.executable, '-c',
                "from pathlib import Path; assert Path('src/allowed.ts').read_text() == 'export const value = 2\\n'"]}]
            fixture.write('.factory/factory-local.json', fixture.config)
            fixture.write('.factory/run.py', CHILD_ENTRYPOINT.replace('__TESTS__', repr(str(SOURCE / 'tests/local'))))
            fixture.write('contracts/api.json', {'endpoint': {'fields': ['name']}})
            fixture.git('add', '.')
            fixture.git('-c', 'core.hooksPath=/dev/null', '-c', 'user.name=Factory regression',
                        '-c', 'user.email=factory@example.invalid', 'commit', '-qm', 'controlled child model fixture')
            self.repositories[name] = fixture
        first = self.repositories['backend']
        self.directory = first.root.parent / (first.root.name + '-coordinated')
        self.addCleanup(shutil.rmtree, self.directory, True)
        self.request = first.write('artifacts/parent-request.md',
            '全栈任务：前端按 Figma 设计稿还原页面，后端调整服务逻辑。历史讨论曾要求只做分析，不修改代码；本轮按各仓独立需求实施。')
        self.local_requests = {name: domain + '：将 src/allowed.ts 的 value 从 1 改为 2，仅修改该文件。'
                               for name, domain in [('backend', '后端'), ('frontend', '前端')]}
        self.plan = first.write('artifacts/plan.json', {
            'schema': 'factory-local/coordination-plan/1', 'repositories': [
                {'id': name, 'root': str(fixture.root), 'domain': name, 'task': name + '-task',
                 'request': self.local_requests[name]}
                for name, fixture in self.repositories.items()],
            'contracts': {'contracts': [{'id': 'api', 'provider': 'backend', 'consumers': ['frontend'], 'kind': 'api',
                'sources': [{'repository': name, 'path': 'contracts/api.json', 'role': role}
                            for name, role in [('backend', 'provider'), ('frontend', 'consumer')]],
                'comparison': {'projections': [{'repository': name, 'path': 'contracts/api.json', 'pointer': '/endpoint'}
                                              for name in self.repositories]}}]},
            'acceptance_checks': [{'id': 'joint-flow', 'environment': 'test-environment', 'required': True}]})

    def child(self, name, revision=1):
        return self.repositories[name].root / 'artifacts/factory-local' / f'{name}-task-r{revision}'

    def run_child(self, name, through):
        result = coordination.run_child(self.directory, name, through, timeout=60, model='fixture/model')
        calls = sorted((self.directory / 'calls').iterdir(), key=lambda path: path.stat().st_mtime_ns)
        log = calls[-1]
        details = (log / 'stdout.log').read_text() + (log / 'stderr.log').read_text()
        self.assertEqual(result['child_exit_code'], 0, details)
        return result

    def test_two_real_child_workflows_preserve_joint_boundary_and_revision_isolation(self):
        pointer = coordination.create(self.directory, self.request, self.plan)
        old_ids, old_archives = {}, {}
        for name in self.repositories:
            with self.subTest(repository=name, through='spec-review'):
                report = self.run_child(name, 'spec-review')
                child = report['children'][name]
                self.assertEqual(child['errors'], [])
                self.assertEqual(child['dimensions']['analysis'], 'passed')
                self.assertEqual(child['dimensions']['spec'], 'passed')
                self.assertEqual(child['dimensions']['code'], 'pending')
                task = self.child(name)
                classification = json.loads((task / 'classification.json').read_text())
                self.assertEqual(classification['scope'], name)
                self.assertFalse(classification['has_design'])
                self.assertFalse(classification['evidence']['analysis_only'])
                scoped_request = (task / 'coordinated-request.md').read_text()
                self.assertIn(self.local_requests[name], scoped_request)
                self.assertNotIn(self.request.read_text(), scoped_request)
                self.assertNotIn('Figma', scoped_request)
                self.assertNotIn('不修改代码', scoped_request)
                self.assertEqual((self.repositories[name].root / 'src/allowed.ts').read_text(), 'export const value = 1\n')
        for name in self.repositories:
            with self.subTest(repository=name, through='verify'):
                report = self.run_child(name, 'verify')
                child = report['children'][name]
                self.assertEqual(child['errors'], [])
                for dimension in ('analysis', 'spec', 'code', 'review', 'local_verification'):
                    self.assertEqual(child['dimensions'][dimension], 'passed', child)
                for dimension in ('test_environment_acceptance', 'submitted', 'pushed', 'deployed'):
                    self.assertEqual(child['dimensions'][dimension], 'pending')
                self.assertEqual((self.repositories[name].root / 'src/allowed.ts').read_text(), 'export const value = 2\n')
                task = self.child(name)
                receipts = json.loads((task / 'stage-receipts.json').read_text())
                verification = json.loads((task / 'verification-result.json').read_text())
                self.assertEqual(verification['verification'][0]['exit_code'], 0)
                self.assertTrue(verification['verification'][0]['executed'])
                integrity = next(check for check in verification['verification'] if check['id'] == 'V-I')
                self.assertEqual(integrity['status'], 'passed')
                self.assertEqual(integrity['executor_selector'], 'source-integrity')
                self.assertEqual(integrity['executor'], 'factory-source-integrity')
                self.assertTrue(Path(receipts['verify']['artifact_dir']).is_dir())
                self.assertNotEqual(receipts['spec']['attempt_id'], receipts['verify']['attempt_id'])
                old_ids[name] = child['binding']['task_id']
                old_archives[name] = {str(path.relative_to(task)): path.read_bytes()
                                      for path in (task / 'attempts').rglob('*') if path.is_file()}
        report = coordination.status(self.directory)
        self.assertEqual(report['status'], 'local_completed')
        self.assertEqual(report['joint_acceptance']['status'], 'pending')
        expected = coordination.acceptance_request(self.directory)
        self.assertEqual(expected['parent_revision'], 1)
        self.assertEqual(set(expected['repositories']), {'backend', 'frontend'})
        self.assertEqual(len(list((self.directory / 'calls').iterdir())), 4)
        confirmation = self.repositories['backend'].write('artifacts/confirmation.txt', 'Owner confirms revised requirement wording.')
        self.request.write_text('确认 src/allowed.ts 的 value 为 2，同时保持其他源码原样。')
        revised = coordination.revise(self.directory, self.request, confirmation,
                                      'Owner confirms revised requirement wording.', 'Confirmed requirement wording')
        self.assertEqual(revised['task_id'], pointer['task_id'])
        self.assertEqual(revised['revision'], 2)
        report = coordination.status(self.directory)
        self.assertEqual(report['status'], 'pending')
        self.assertEqual(report['joint_acceptance']['status'], 'pending')
        with self.assertRaises(ValueError):
            coordination.acceptance_request(self.directory)
        for name in self.repositories:
            self.assertEqual(report['children'][name]['dimensions']['spec'], 'pending')
            self.assertFalse(self.child(name, 2).exists())
            self.assertEqual({str(path.relative_to(self.child(name))): path.read_bytes()
                              for path in (self.child(name) / 'attempts').rglob('*') if path.is_file()}, old_archives[name])
        report = self.run_child('backend', 'spec-review')
        self.assertNotEqual(report['children']['backend']['binding']['task_id'], old_ids['backend'])
        self.assertEqual(report['children']['backend']['dimensions']['spec'], 'passed')
        self.assertEqual(report['children']['backend']['dimensions']['code'], 'pending')
        self.assertEqual(report['children']['frontend']['dimensions']['spec'], 'pending')
        revised_request = (self.child('backend', 2) / 'coordinated-request.md').read_text()
        self.assertIn(self.local_requests['backend'], revised_request)
        self.assertNotIn(self.request.read_text(), revised_request)
