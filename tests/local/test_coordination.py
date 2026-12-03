"""Parent revisions, controlled child execution and separately observed delivery."""
import contextlib
import copy
import fcntl
import importlib.util
import io
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from runtime.local import coordination

SOURCE = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location('factory_task_cli', SOURCE / 'tools/factory-task.py')
cli = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cli)


class CoordinationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.roots = {name: self.base / name for name in ('backend', 'frontend')}
        for root in self.roots.values():
            root.mkdir()
            self.write(root / '.gitignore', '/artifacts/\n')
            self.write(root / 'code.txt', 'initial code\n')
            self.write(root / 'contracts/api.json', {'endpoint': {'fields': ['name']}})
            self.git(root, 'init', '-q')
            self.git(root, 'add', '.')
            self.git(root, '-c', 'user.name=Factory Test', '-c', 'user.email=test@example.invalid', 'commit', '-qm', 'initial')
        self.plan = {'schema': 'factory-local/coordination-plan/1', 'repositories': [
            {'id': name, 'root': str(root), 'domain': domain, 'task': name + '-task',
             'request': 'Show the name field in this repository.'}
            for (name, root), domain in zip(self.roots.items(), ('backend', 'frontend'))],
            'contracts': {'contracts': [{'id': 'api', 'provider': 'backend', 'consumers': ['frontend'], 'kind': 'api',
                'sources': [{'repository': name, 'path': 'contracts/api.json', 'role': role}
                            for name, role in [('backend', 'provider'), ('frontend', 'consumer')]],
                'comparison': {'projections': [{'repository': name, 'path': 'contracts/api.json', 'pointer': '/endpoint'}
                                              for name in self.roots]}}]},
            'acceptance_checks': [{'id': 'mock-flow', 'environment': 'mock', 'required': True},
                                  {'id': 'test-flow', 'environment': 'test-environment', 'required': True}]}
        self.plan_path = self.base / 'plan.json'
        self.request = self.base / 'request.md'
        self.confirmation = self.base / 'confirmation.txt'
        self.directory = self.base / 'coordination'
        self.write(self.plan_path, self.plan)
        self.write(self.request, 'Show the name field in both repositories.\n')
        self.write(self.confirmation, 'Owner confirms: add an email field.\n')

    @staticmethod
    def write(path, data):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(coordination.encode(data) if isinstance(data, (dict, list)) else data.encode())

    @staticmethod
    def git(root, *args):
        return subprocess.check_output(['git', *args], cwd=root, stderr=subprocess.PIPE, text=True).strip()

    def create(self):
        self.write(self.plan_path, self.plan)
        return coordination.create(self.directory, self.request, self.plan_path)

    def child_task(self, repository='backend', revision=1):
        return self.roots[repository] / 'artifacts/factory-local' / (repository + '-task-r' + str(revision))

    def runner(self, code):
        self.write(self.roots['backend'] / '.factory/run.py', code)

    @staticmethod
    def boundary_child(root, task, **kwargs):
        return {'binding': {'repository_root': str(root), 'child_task': str(task),
                            'request_sha256': kwargs['expected_request_sha256']},
                'status': 'pending', 'errors': [],
                'dimensions': dict.fromkeys(('analysis', 'spec', 'code', 'review', 'local_verification'), 'passed')}

    def test_failed_blocked_and_stale_children_cannot_complete_or_skip_execution(self):
        self.create(); self.runner('import sys\nsys.exit(7)')
        for state in ('failed', 'blocked', 'stale'):
            def failed_child(*args, **kwargs):
                return {**self.boundary_child(*args, **kwargs), 'status': state}
            with self.subTest(state=state), patch.object(coordination.delivery, 'assess_child', side_effect=failed_child):
                self.assertEqual(coordination.status(self.directory)['status'], 'pending')
                with self.assertRaises(ValueError): coordination.acceptance_request(self.directory)
                for through in ('spec-review', 'verify'):
                    self.assertEqual(coordination.run_child(self.directory, 'backend', through,
                                                           model='fixture/model')['child_exit_code'], 7)

    def test_scoped_requests_keep_frontend_design_and_historical_analysis_out_of_backend_routing(self):
        from runtime.local import runner
        self.write(self.request, '后端新增客户查询接口，前端新增 Vue 页面，按 Figma 设计稿实现。\n历史要求：先不修改任何代码。')
        self.plan['repositories'][0]['request'] = '后端新增客户查询接口并验证响应字段。'
        self.plan['repositories'][1]['request'] = '前端新增 Vue 页面，按 Figma 设计稿实现。'
        pointer = self.create()
        _, value, _, _, contracts = coordination.load(self.directory)
        for row in self.plan['repositories']:
            task = self.child_task(row['id']); task.mkdir(parents=True)
            path = task / 'coordinated-request.md'
            path.write_bytes(coordination.child_input(self.directory, pointer, value, row))
            classified = runner.classify(path, task)
            self.assertEqual(classified['scope'], row['domain'])
            self.assertEqual(classified['has_design'], row['domain'] == 'frontend')
            self.assertEqual(classified['needs_browser_acceptance'], row['domain'] == 'frontend')
            self.assertEqual(classified['execution_mode'], 'development')
            self.assertNotIn('历史要求', path.read_text())
            self.assertIn(str(self.directory), path.read_text())

    def test_conflicting_child_domain_and_invalid_scoped_requests_block_before_model(self):
        for request in ('', ' ', None, 3, 'a' * 262145):
            self.plan['repositories'][0]['request'] = request
            with self.subTest(request_type=type(request).__name__), self.assertRaises(ValueError):
                coordination.repositories(self.plan)
        self.plan['repositories'][0]['request'] = '前端修改 Vue 页面。'
        self.create(); self.runner('raise AssertionError("domain mismatch must block before execution")')
        with self.assertRaisesRegex(ValueError, '领域'):
            coordination.run_child(self.directory, 'backend', 'verify', model='fixture/model')
        self.assertFalse((self.directory / 'calls').exists())

    def test_create_and_confirmed_revision_keep_old_artifacts_and_do_not_inherit_passes(self):
        first = self.create()
        self.runner('import sys\nprint("first child invoked")\nsys.exit(3)\n')
        coordination.run_child(self.directory, 'backend', 'verify', model='fixture/model')
        old_request = (self.child_task() / 'coordinated-request.md').read_bytes()
        old = {str(path.relative_to(self.directory)): path.read_bytes()
               for path in (self.directory / 'revisions/1').rglob('*') if path.is_file()}
        self.write(self.request, 'Add an email field.\n')
        self.plan['repositories'][0]['request'] = 'Add an email field.'
        self.write(self.plan_path, self.plan)
        second = coordination.revise(self.directory, self.request, self.confirmation,
                                     'Owner confirms: add an email field.', 'Owner approved new field', self.plan_path)
        self.assertEqual(second['task_id'], first['task_id'])
        self.assertEqual(second['revision'], 2)
        self.assertNotEqual(second['revision_sha256'], first['revision_sha256'])
        value = coordination.load(self.directory)[1]
        self.assertEqual(value['previous'], {'revision': 1, 'sha256': first['revision_sha256']})
        self.assertEqual(value['inherited_passes'], [])
        self.assertEqual({name: (self.directory / name).read_bytes() for name in old}, old)
        self.assertEqual((self.child_task() / 'coordinated-request.md').read_bytes(), old_request)
        self.assertFalse(self.child_task(revision=2).exists())
        coordination.run_child(self.directory, 'backend', 'spec-review', model='fixture/model')
        revised = (self.child_task(revision=2) / 'coordinated-request.md').read_bytes()
        self.assertIn(b'Add an email field.', revised)
        self.assertNotEqual(revised, old_request)
        self.assertEqual(coordination.status(self.directory)['status'], 'pending')

    def test_revisions_require_exact_confirmation_and_preserve_current_pointer_on_rejection(self):
        first = self.create()
        for quote, reason in [('', 'reason'), ('Owner confirms new work.', 'reason'), ('email field', ' '), (None, 'reason')]:
            with self.subTest(quote=quote, reason=reason), self.assertRaises(ValueError):
                coordination.revise(self.directory, self.request, self.confirmation, quote, reason)
            self.assertEqual(coordination.load(self.directory)[0], first)
        with self.assertRaises(ValueError): coordination.create(self.directory, self.request, self.plan_path)
        (self.directory / 'revisions/2').mkdir()
        with self.assertRaises(ValueError):
            coordination.revise(self.directory, self.request, self.confirmation, 'add an email field', 'reason')

    def test_load_rejects_pointer_state_runtime_snapshot_and_live_contract_drift(self):
        pointer = self.create()
        task_file = self.directory / 'task.json'
        revision = self.directory / 'revisions/1/revision.json'
        original = revision.read_bytes()
        for damaged in ({**pointer, 'schema': 'other'}, {**pointer, 'task_id': '../other'},
                        {**pointer, 'revision': True}, {**pointer, 'revision': 0},
                        {**pointer, 'revision_sha256': '0' * 64}):
            self.write(task_file, damaged)
            with self.subTest(pointer=damaged), self.assertRaises(ValueError): coordination.load(self.directory)
        self.write(task_file, pointer)
        revision.write_bytes(original + b' ')
        with self.assertRaises(ValueError): coordination.load(self.directory)
        revision.write_bytes(original)
        with patch.object(coordination, '_runtime', return_value={}):
            with self.assertRaises(ValueError): coordination.load(self.directory)
        snapshot = self.directory / 'revisions/1/request.md'
        request = snapshot.read_bytes(); snapshot.write_text('tampered')
        with self.assertRaises(ValueError): coordination.load(self.directory)
        snapshot.write_bytes(request)
        self.write(self.roots['backend'] / 'contracts/api.json', {'endpoint': {'fields': ['other']}})
        with self.assertRaises(ValueError): coordination.load(self.directory)

    def test_revise_rejects_damaged_parent_record_and_reused_plan(self):
        self.create()
        revision = self.directory / 'revisions/1/revision.json'
        original = revision.read_bytes(); revision.write_bytes(original + b' ')
        with self.assertRaises(ValueError):
            coordination.revise(self.directory, self.request, self.confirmation, 'add an email field', 'reason')
        revision.write_bytes(original)
        old_plan = self.directory / 'revisions/1/plan.json'
        damaged = json.loads(old_plan.read_text()); damaged['acceptance_checks'] = []
        self.write(old_plan, damaged)
        with self.assertRaises(ValueError):
            coordination.revise(self.directory, self.request, self.confirmation, 'add an email field', 'reason')

    def test_repository_plan_rejects_wrong_shapes_aliases_nested_roots_and_symlink_ancestors(self):
        for plan in (None, {}, {'schema': 'other', 'repositories': []}, {'schema': self.plan['schema'], 'repositories': []}):
            with self.subTest(plan=plan), self.assertRaises(ValueError): coordination.repositories(plan)
        for mutation in (lambda rows: rows[0].update(domain='unknown'), lambda rows: rows[0].update(id='bad/id'),
                         lambda rows: rows[0].update(root='relative'), lambda rows: rows[0].update(root=str(self.base / 'missing')),
                         lambda rows: rows.append(copy.deepcopy(rows[0])),
                         lambda rows: rows[1].update(root=rows[0]['root']),
                         lambda rows: rows[0].update(root=str(self.roots['backend'] / 'contracts'))):
            plan = copy.deepcopy(self.plan); mutation(plan['repositories'])
            with self.subTest(plan=plan), self.assertRaises(ValueError): coordination.repositories(plan)
        alias = self.base / 'root-alias'
        alias.symlink_to(self.base, target_is_directory=True)
        plan = copy.deepcopy(self.plan); plan['repositories'][0]['root'] = str(alias / 'backend')
        with self.assertRaises(ValueError): coordination.repositories(plan)

    def test_acceptance_plan_rejects_duplicate_and_substituted_environments(self):
        self.assertEqual(coordination.acceptance_checks({}), [])
        for checks in ({}, [None], [{'id': 'bad/id', 'environment': 'mock', 'required': True}],
                       [{'id': 'a', 'environment': 'production', 'required': True}],
                       [{'id': 'a', 'environment': 'local', 'required': 1}],
                       [self.plan['acceptance_checks'][0]] * 2):
            with self.subTest(checks=checks), self.assertRaises(ValueError):
                coordination.acceptance_checks({'acceptance_checks': checks})

    def test_files_requests_locks_and_task_directories_cannot_follow_symlinks(self):
        self.create()
        alias = self.base / 'alias'
        alias.symlink_to(self.request)
        for operation in (lambda: coordination.read(alias), lambda: coordination.write(alias, b'changed')):
            with self.assertRaises(ValueError): operation()
        linked_directory = self.base / 'linked-directory'
        linked_directory.symlink_to(self.directory, target_is_directory=True)
        with self.assertRaises(ValueError):
            with coordination.locked(linked_directory): pass
        with coordination.locked(self.directory):
            with self.assertRaises(ValueError):
                with coordination.locked(self.directory): pass
        lock = self.directory / '.coordination.lock'
        lock.unlink(); lock.symlink_to(self.request)
        with self.assertRaises(ValueError):
            with coordination.locked(self.directory): pass
        for name, content in (('.env', 'FAKE_TOKEN=never archive'), ('empty', ' '), ('large', 'x' * 262145)):
            request = self.base / name; self.write(request, content)
            with self.subTest(name=name), self.assertRaises(ValueError): coordination._request(request)

    def test_run_requires_registered_repository_supported_stage_and_safe_runner(self):
        self.create()
        for repo, stage in [('backend', 'deploy'), ('unknown', 'verify'), ('backend', 'verify')]:
            with self.subTest(repo=repo, stage=stage), self.assertRaises(ValueError):
                coordination.run_child(self.directory, repo, stage, model='fixture/model')
        outside = self.base / 'outside-runner'; outside.mkdir()
        self.write(outside / 'run.py', 'raise AssertionError("must never execute")')
        (self.roots['backend'] / '.factory').symlink_to(outside, target_is_directory=True)
        with self.assertRaises(ValueError): coordination.run_child(self.directory, 'backend', 'verify', model='fixture/model')

    def test_child_subprocess_receives_only_controlled_args_and_preserves_failure_logs(self):
        self.create()
        self.runner('import json, pathlib, sys\n'
                    'path = pathlib.Path(sys.argv[sys.argv.index("--request-file") + 1])\n'
                    '(path.parent / "argv.json").write_text(json.dumps(sys.argv[1:]))\n'
                    'print("real child stdout")\nprint("real child stderr", file=sys.stderr)\nsys.exit(7)\n')
        result = coordination.run_child(self.directory, 'backend', 'verify', model='fixture/model')
        args = json.loads((self.child_task() / 'argv.json').read_text())
        self.assertEqual(args, ['--task', 'backend-task-r1', '--request-file',
                               str(self.child_task() / 'coordinated-request.md'),
                               '--model', 'fixture/model', '--authorize-through', 'verify', '--only-stage', 'verify'])
        self.assertEqual(result['status'], 'pending')
        call = next((self.directory / 'calls').iterdir())
        self.assertEqual(json.loads((call / 'result.json').read_text())['exit_code'], 7)
        self.assertEqual((call / 'stdout.log').read_text(), 'real child stdout\n')
        self.assertEqual((call / 'stderr.log').read_text(), 'real child stderr\n')
        self.write(self.child_task() / 'run-state.json', {})
        coordination.run_child(self.directory, 'backend', 'spec-review', model='fixture/model')
        self.assertEqual(json.loads((self.child_task() / 'argv.json').read_text())[-1], '--resume')
        self.write(self.child_task() / 'coordinated-request.md', 'unconfirmed request')
        with self.assertRaises(ValueError): coordination.run_child(self.directory, 'backend', 'verify', model='fixture/model')

    def test_timeout_kills_child_and_saves_stdout_stderr_without_claiming_success(self):
        self.create()
        self.runner('import sys,time\nprint("started", flush=True)\n'
                    'print("waiting", file=sys.stderr, flush=True)\ntime.sleep(60)\n')
        with self.assertRaises(ValueError): coordination.run_child(self.directory, 'backend', 'verify', timeout=1, model='fixture/model')
        call = next((self.directory / 'calls').iterdir())
        self.assertEqual(json.loads((call / 'result.json').read_text())['status'], 'timeout')
        self.assertEqual((call / 'stdout.log').read_text(), 'started\n')
        self.assertEqual((call / 'stderr.log').read_text(), 'waiting\n')
        self.assertEqual(coordination.status(self.directory)['status'], 'pending')

    def test_status_uses_actual_child_request_binding_and_revision_specific_directory(self):
        pointer = self.create()
        _, value, _, _, contracts = coordination.load(self.directory)
        expected = coordination.digest(coordination.child_input(self.directory, pointer, value, self.plan['repositories'][0]))
        task = self.child_task()
        self.write(task / 'task-identity.json', {'task_id': 'child-current'})
        self.write(task / 'run-state.json', {'task_id': 'child-current', 'request_sha256': expected})
        observed = coordination.status(self.directory)
        self.assertEqual(observed['children']['backend']['binding']['request_sha256'], expected)
        self.assertEqual(observed['status'], 'pending')
        self.write(task / 'run-state.json', {'task_id': 'child-current', 'request_sha256': '0' * 64})
        self.assertEqual(coordination.status(self.directory)['children']['backend']['status'], 'stale')
        with self.assertRaises(ValueError): coordination.acceptance_request(self.directory)

    def test_joint_acceptance_keeps_mock_and_test_environment_evidence_separate(self):
        self.create()
        with patch.object(coordination.delivery, 'assess_child', side_effect=self.boundary_child):
            expected = coordination.acceptance_request(self.directory)
            self.assertEqual({row['environment'] for row in expected['checks']}, {'mock', 'test-environment'})
            self.assertEqual(coordination.status(self.directory)['status'], 'local_completed')
            receipt = {**expected, 'schema': 'factory-local/joint-acceptance/1', 'executor': 'named tester', 'checks': []}
            self.write(self.base / 'mock.log', 'mock execution output')
            receipt['checks'].append({'id': 'mock-flow', 'environment': 'mock', 'status': 'passed',
                'artifacts': [{'path': 'mock.log', 'sha256': coordination.digest(b'mock execution output')}]})
            path = self.base / 'joint.json'; self.write(path, receipt)
            result = coordination.status(self.directory, path)
            self.assertEqual(result['joint_acceptance']['status'], 'pending')
            self.assertEqual(result['deployed'], 'not_observed')
            receipt['checks'][0]['environment'] = 'test-environment'; self.write(path, receipt)
            self.assertEqual(coordination.status(self.directory, path)['joint_acceptance']['status'], 'blocked')

    def test_already_validated_child_boundary_does_not_rerun_process(self):
        self.create(); self.runner('raise AssertionError("already complete child must not run")')
        with patch.object(coordination.delivery, 'assess_child', side_effect=self.boundary_child):
            for through in ('spec-review', 'verify'):
                self.assertEqual(coordination.run_child(self.directory, 'backend', through, model='fixture/model')['status'], 'local_completed')
        self.assertFalse((self.directory / 'calls').exists())

    def test_git_observation_uses_real_bare_remote_and_current_dirty_worktree(self):
        self.create()
        remote = self.base / 'remote.git'
        subprocess.run(['git', 'init', '--bare', '-q', str(remote)], check=True)
        root = self.roots['backend']
        self.git(root, 'remote', 'add', 'origin', str(remote))
        self.git(root, 'push', '-q', 'origin', 'HEAD:refs/heads/feature')
        observed = coordination.observe_git(self.directory, 'backend', 'refs/heads/feature')
        self.assertEqual(observed['result'], {'submitted': 'passed', 'pushed': 'passed', 'deployed': 'pending'})
        self.assertEqual(observed['observation']['remote_sha'], self.git(root, 'rev-parse', 'HEAD'))
        self.write(root / 'code.txt', 'uncommitted change')
        observed = coordination.observe_git(self.directory, 'backend', 'refs/heads/feature')
        self.assertEqual(observed['result']['submitted'], 'pending')
        self.assertEqual(observed['result']['pushed'], 'pending')
        self.assertEqual(len(list((self.directory / 'observations').glob('*.json'))), 3)
        for repo, ref in [('backend', 'main'), ('backend', 'refs/heads/bad name'), ('other', 'refs/heads/main')]:
            with self.subTest(repo=repo, ref=ref), self.assertRaises(ValueError):
                coordination.observe_git(self.directory, repo, ref)
        self.git(root, 'remote', 'remove', 'origin')
        self.assertIsNone(coordination.observe_git(self.directory, 'backend', 'refs/heads/feature')['observation']['remote_sha'])

    def test_cli_commands_dispatch_real_parent_and_report_blocked_work_without_side_effects(self):
        def invoke(args):
            output, errors = io.StringIO(), io.StringIO()
            with contextlib.redirect_stdout(output), contextlib.redirect_stderr(errors):
                code = cli.main(args)
            return code, output.getvalue(), errors.getvalue()
        directory = str(self.directory)
        code, output, _ = invoke(['create', directory, '--request', str(self.request), '--plan', str(self.plan_path)])
        self.assertEqual(code, 0); self.assertEqual(json.loads(output)['revision'], 1)
        self.assertEqual(invoke(['status', directory])[0], 0)
        self.assertEqual(invoke(['acceptance-request', directory])[0], 2)
        self.assertEqual(invoke(['run', directory, '--repository', 'backend', '--through', 'verify', '--model', 'fixture/model', '--timeout', '1'])[0], 2)
        self.assertEqual(invoke(['observe-git', directory, '--repository', 'backend', '--target-ref', 'refs/heads/main'])[0], 0)
        self.assertEqual(invoke(['revise', directory, '--request', str(self.request), '--plan', str(self.plan_path),
                                '--confirmation', str(self.confirmation), '--quote', 'add an email field', '--reason', 'approved'])[0], 0)
        self.assertEqual(invoke(['status', directory, '--evidence', str(self.base / 'not-found.json')])[0], 2)
        process = subprocess.run([sys.executable, str(SOURCE / 'tools/factory-task.py'), 'status', directory],
                                 capture_output=True, text=True)
        self.assertEqual(process.returncode, 0); self.assertEqual(json.loads(process.stdout)['revision'], 2)

    def test_history_rejects_broken_parent_links_and_initial_parent_claim(self):
        self.create()
        revision = self.directory / 'revisions/1/revision.json'
        pointer = json.loads((self.directory / 'task.json').read_text())
        value = json.loads(revision.read_text()); value['previous'] = {'revision': 0}
        self.write(revision, value)
        pointer['revision_sha256'] = coordination.digest(revision.read_bytes())
        self.write(self.directory / 'task.json', pointer)
        with self.assertRaises(ValueError): coordination.load(self.directory)
        value['previous'] = None; self.write(revision, value)
        pointer['revision_sha256'] = coordination.digest(revision.read_bytes()); self.write(self.directory / 'task.json', pointer)
        coordination.revise(self.directory, self.request, self.confirmation, 'add an email field', 'approved')
        revision = self.directory / 'revisions/2/revision.json'
        pointer = json.loads((self.directory / 'task.json').read_text())
        value = json.loads(revision.read_text()); value['previous']['revision'] = 9
        self.write(revision, value)
        pointer['revision_sha256'] = coordination.digest(revision.read_bytes()); self.write(self.directory / 'task.json', pointer)
        with self.assertRaises(ValueError): coordination.load(self.directory)

    def test_load_and_revision_recheck_files_changed_after_history_validation(self):
        self.create()
        history = coordination._history
        revision = self.directory / 'revisions/1/revision.json'
        original = revision.read_bytes()
        request = self.directory / 'revisions/1/request.md'
        original_request = request.read_bytes()
        def damage_revision(directory, pointer):
            history(directory, pointer)
            revision.write_bytes(original + b' ')
        with patch.object(coordination, '_history', side_effect=damage_revision):
            with self.assertRaises(ValueError): coordination.load(self.directory)
        revision.write_bytes(original)
        def damage_request(directory, pointer):
            history(directory, pointer)
            request.write_text('changed between validation and use')
        with patch.object(coordination, '_history', side_effect=damage_request):
            with self.assertRaises(ValueError): coordination.load(self.directory)
        request.write_bytes(original_request)
        with patch.object(coordination, '_history', side_effect=damage_revision):
            with self.assertRaises(ValueError):
                coordination.revise(self.directory, self.request, self.confirmation, 'add an email field', 'approved')

    def test_model_and_timeout_must_be_explicit_valid_values_before_child_execution(self):
        self.create()
        for model, timeout in [(None, 1), (' ', 1), (123, 1), ('fixture/model', 0),
                               ('fixture/model', -1), ('fixture/model', True), ('fixture/model', 0.5)]:
            with self.subTest(model=model, timeout=timeout), self.assertRaises(ValueError):
                coordination.run_child(self.directory, 'backend', 'verify', model=model, timeout=timeout)
        self.assertFalse((self.directory / 'calls').exists())

    def test_saved_git_observation_is_stale_after_revision_and_refreshes_current_status(self):
        self.create()
        root = self.roots['backend']
        remote = self.base / 'remote.git'
        subprocess.run(['git', 'init', '--bare', '-q', str(remote)], check=True)
        self.git(root, 'remote', 'add', 'origin', str(remote))
        self.git(root, 'push', '-q', 'origin', 'HEAD:refs/heads/feature')
        coordination.observe_git(self.directory, 'backend', 'refs/heads/feature')
        self.assertEqual(coordination.status(self.directory)['children']['backend']['dimensions']['pushed'], 'passed')
        self.write(root / 'code.txt', 'new local bytes')
        self.assertEqual(coordination.status(self.directory)['children']['backend']['dimensions']['pushed'], 'stale')
        coordination.revise(self.directory, self.request, self.confirmation, 'add an email field', 'approved')
        self.assertEqual(coordination.status(self.directory)['children']['backend']['dimensions']['submitted'], 'stale')
        refreshed = coordination.observe_git(self.directory, 'backend', 'refs/heads/feature')
        self.assertEqual(refreshed['revision'], 2)
        self.assertEqual(coordination.status(self.directory)['children']['backend']['dimensions']['submitted'], 'pending')

    def test_timeout_escalates_for_child_that_ignores_graceful_termination(self):
        self.create()
        self.runner('import signal,time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n'
                    'print("ignoring graceful stop", flush=True)\ntime.sleep(60)\n')
        with self.assertRaises(ValueError):
            coordination.run_child(self.directory, 'backend', 'verify', model='fixture/model', timeout=1)
        call = next((self.directory / 'calls').iterdir())
        self.assertEqual(json.loads((call / 'result.json').read_text())['status'], 'timeout')
        self.assertIn('ignoring graceful stop', (call / 'stdout.log').read_text())

    def test_keyboard_interrupt_handles_process_exit_race_and_records_interruption(self):
        self.create(); self.runner('import time\ntime.sleep(60)\n')
        popen, killpg = subprocess.Popen, coordination.os.killpg
        def interrupting_child(argv, **kwargs):
            process = popen(argv, **kwargs)
            if len(argv) > 1 and argv[1] == str(self.roots['backend'] / '.factory/run.py'):
                communicate = process.communicate
                first = True
                def interrupt_once(*args, **kw):
                    nonlocal first
                    if first:
                        first = False
                        raise KeyboardInterrupt()
                    return communicate(*args, **kw)
                process.communicate = interrupt_once
            return process
        def vanished_after_signal(pid, signal):
            killpg(pid, signal)
            raise ProcessLookupError('process ended during signal observation')
        with patch.object(coordination.subprocess, 'Popen', side_effect=interrupting_child), \
                patch.object(coordination.os, 'killpg', side_effect=vanished_after_signal):
            with self.assertRaises(KeyboardInterrupt):
                coordination.run_child(self.directory, 'backend', 'verify', model='fixture/model', timeout=1)
        call = next((self.directory / 'calls').iterdir())
        self.assertEqual(json.loads((call / 'result.json').read_text())['status'], 'interrupted')

    def test_cli_propagates_real_child_failure_and_exports_acceptance_request(self):
        self.create(); self.runner('import sys\nprint("failed execution")\nsys.exit(7)\n')
        arguments = ['run', str(self.directory), '--repository', 'backend', '--through', 'verify',
                     '--model', 'fixture/model', '--timeout', '1']
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(arguments), 7)
        self.assertEqual(json.loads(output.getvalue())['child_exit_code'], 7)
        output = io.StringIO()
        with patch.object(coordination.delivery, 'assess_child', side_effect=self.boundary_child), contextlib.redirect_stdout(output):
            self.assertEqual(cli.main(['acceptance-request', str(self.directory)]), 0)
        self.assertEqual(set(json.loads(output.getvalue())['repositories']), {'backend', 'frontend'})
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(cli.main(['revise', str(self.directory), '--request', str(self.request),
                '--confirmation', str(self.confirmation), '--quote', 'add an email field', '--reason', 'approved']), 0)

    def test_cli_main_entrypoint_runs_actual_status(self):
        import runpy
        self.create()
        output = io.StringIO()
        with patch.object(sys, 'argv', ['factory-task.py', 'status', str(self.directory)]), contextlib.redirect_stdout(output):
            with self.assertRaises(SystemExit) as stopped:
                runpy.run_path(str(SOURCE / 'tools/factory-task.py'), run_name='__main__')
        self.assertEqual(stopped.exception.code, 0)
        self.assertEqual(json.loads(output.getvalue())['revision'], 1)
