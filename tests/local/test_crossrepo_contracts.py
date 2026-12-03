"""Bounded contract evidence and explicitly declared compatibility comparisons."""
import copy
import hashlib
import importlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch


class CrossrepoContractTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.repositories = {name: self.base / name for name in ('server', 'admin', 'portal')}
        for root in self.repositories.values():
            root.mkdir()
        try:
            self.module = importlib.import_module('runtime.local.crossrepo_contracts')
        except ModuleNotFoundError:
            self.fail('crossrepo contract capture/check implementation is missing')
        self.write('server', 'contracts/endpoints.json', {'endpoints': {'/users': {'fields': ['name', 'email']}}})
        self.write('admin', 'contracts/endpoints.json', {'endpoints': {'/users': {'fields': ['name', 'email']}}})
        self.plan = {'contracts': [{
            'id': 'user-api', 'provider': 'server', 'consumers': ['admin'], 'kind': 'api',
            'sources': [{'repository': name, 'path': 'contracts/endpoints.json', 'role': role}
                        for name, role in [('server', 'provider'), ('admin', 'consumer')]],
            'comparison': {'projections': [{'repository': name, 'path': 'contracts/endpoints.json',
                                           'pointer': '/endpoints/~1users'} for name in ('server', 'admin')]}}]}

    def write(self, repository, name, content):
        path = self.repositories[repository] / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content if isinstance(content, str) else json.dumps(content), encoding='utf-8')
        return path

    def test_actual_endpoint_fields_are_compared_and_sources_remain_unchanged(self):
        record = self.module.capture(self.repositories, self.plan)
        self.assertEqual(record['contracts'][0]['comparison_status'], 'matched')
        self.assertEqual(self.module.check(self.repositories, record), [])
        self.assertEqual(record['contracts'][0]['sources'][0]['content'],
                         '{"endpoints": {"/users": {"fields": ["name", "email"]}}}')
        self.assertEqual(self.repositories['server'].joinpath('contracts/endpoints.json').read_text(),
                         record['contracts'][0]['sources'][0]['content'])

    def test_field_name_mismatch_and_missing_endpoint_are_rejected(self):
        for document in ({'endpoints': {'/users': {'fields': ['username', 'email']}}}, {'endpoints': {}}):
            with self.subTest(document=document):
                self.write('admin', 'contracts/endpoints.json', document)
                with self.assertRaises(ValueError):
                    self.module.capture(self.repositories, self.plan)

    def test_escaped_json_pointer_selects_exact_key_and_array_index(self):
        for name in ('server', 'admin'):
            self.write(name, 'contracts/endpoints.json', {'a/b': {'x~y': [None, {'active': True}]}})
        for row in self.plan['contracts'][0]['comparison']['projections']:
            row['pointer'] = '/a~1b/x~0y/1'
        self.assertEqual(self.module.check(self.repositories, self.module.capture(self.repositories, self.plan)), [])
        for pointer in ('/a~2b', 'a/b', '/a~1b/x~0y/01', '/a~1b/x~0y/-', '/a~1b/x~0y/20'):
            with self.subTest(pointer=pointer):
                self.plan['contracts'][0]['comparison']['projections'][0]['pointer'] = pointer
                with self.assertRaises(ValueError): self.module.capture(self.repositories, self.plan)

    def test_source_byte_drift_and_missing_source_are_reported(self):
        record = self.module.capture(self.repositories, self.plan)
        self.write('admin', 'contracts/endpoints.json', '{"endpoints":{}}')
        changes = self.module.check(self.repositories, record)
        self.assertEqual([(row['kind'], row['repository']) for row in changes], [('source-drift', 'admin')])
        (self.repositories['server'] / 'contracts/endpoints.json').unlink()
        self.assertEqual({row['kind'] for row in self.module.check(self.repositories, record)},
                         {'source-unavailable', 'source-drift'})

    def test_source_digest_pin_rejects_unreviewed_content(self):
        source = self.plan['contracts'][0]['sources'][0]
        source['sha256'] = '0' * 64
        with self.assertRaises(ValueError): self.module.capture(self.repositories, self.plan)
        source['sha256'] = hashlib.sha256((self.repositories['server'] / source['path']).read_bytes()).hexdigest()
        self.assertEqual(self.module.capture(self.repositories, self.plan)['contracts'][0]['comparison_status'], 'matched')

    def text_plan(self, kind='display-rule'):
        for name in ('server', 'admin'):
            self.write(name, 'docs/rule.md', 'The button is hidden when status is archived.\nServer authorization remains independent.\n')
        plan = copy.deepcopy(self.plan)
        plan['contracts'][0].update(kind=kind)
        del plan['contracts'][0]['comparison']
        for row in plan['contracts'][0]['sources']:
            row.update(path='docs/rule.md', quote='The button is hidden when status is archived.')
        return plan

    def test_text_rules_are_recorded_in_separate_scopes_without_compatibility_claim(self):
        plan = self.text_plan()
        operation = copy.deepcopy(plan['contracts'][0])
        operation.update(id='server-authorization', kind='operation-rule')
        for row in operation['sources']:
            row['quote'] = 'Server authorization remains independent.'
        plan['contracts'].append(operation)
        record = self.module.capture(self.repositories, plan)
        self.assertEqual([(row['kind'], row['comparison_status']) for row in record['contracts']],
                         [('display-rule', 'recorded-only'), ('operation-rule', 'recorded-only')])
        self.assertEqual(self.module.check(self.repositories, record), [])

    def test_invented_empty_or_unscoped_text_rule_is_rejected(self):
        for quote in ('', '  ', 'Authorization and display are identical.'):
            plan = self.text_plan()
            plan['contracts'][0]['sources'][0]['quote'] = quote
            with self.subTest(quote=quote), self.assertRaises(ValueError):
                self.module.capture(self.repositories, plan)
        plan = self.text_plan()
        plan['contracts'][0]['sources'][0]['role'] = 'consumer'
        with self.assertRaises(ValueError): self.module.capture(self.repositories, plan)

    def test_absent_comparison_never_claims_endpoint_compatibility(self):
        del self.plan['contracts'][0]['comparison']
        self.write('admin', 'contracts/endpoints.json', {'a': 'different'})
        self.assertEqual(self.module.capture(self.repositories, self.plan)['contracts'][0]['comparison_status'], 'recorded-only')

    def test_unsafe_source_paths_cannot_be_archived(self):
        for name in ('../outside.json', '/tmp/outside.json', 'docs//rule.md', 'docs/./rule.md',
                     'C:/outside.json', '.env', 'id_rsa', 'credentials.json', '.git/config', '.factory/run.py',
                     '.rules/skills/test.md', '.github/workflows/check.yml', '.claude/rules/test.md',
                     'lefthook.yml', 'MISSION.md', 'AGENTS.md', 'artifacts/result.json', 'outputs/result.json'):
            with self.subTest(name=name):
                plan = copy.deepcopy(self.plan)
                plan['contracts'][0]['sources'][0]['path'] = name
                del plan['contracts'][0]['comparison']
                with patch.object(self.module, '_read', side_effect=AssertionError('unsafe source read')):
                    with self.assertRaises(ValueError): self.module.capture(self.repositories, plan)

    def test_symlink_source_and_symlink_parent_are_rejected(self):
        outside = self.base / 'outside.json'
        outside.write_text('{}')
        (self.repositories['server'] / 'link.json').symlink_to(outside)
        (self.repositories['server'] / 'linked').symlink_to(self.repositories['admin'], target_is_directory=True)
        for name in ('link.json', 'linked/contracts/endpoints.json'):
            plan = copy.deepcopy(self.plan)
            plan['contracts'][0]['sources'][0]['path'] = name
            del plan['contracts'][0]['comparison']
            with self.subTest(name=name), self.assertRaises(ValueError): self.module.capture(self.repositories, plan)

    def test_unknown_repositories_duplicate_ids_and_incomplete_participants_fail_closed(self):
        mutations = [lambda row: row.update(provider='unknown'), lambda row: row.update(consumers=['unknown']),
                     lambda row: row.update(consumers=['admin', 'admin']), lambda row: row.update(consumers=['server']),
                     lambda row: row.update(kind='universal-rule'), lambda row: row.update(sources=row['sources'][:1]),
                     lambda row: row['sources'][0].update(repository='unknown'),
                     lambda row: row['comparison']['projections'].pop(),
                     lambda row: row['comparison']['projections'][0].update(path='other.json')]
        for mutate in mutations:
            plan = copy.deepcopy(self.plan)
            mutate(plan['contracts'][0])
            with self.subTest(plan=plan), self.assertRaises(ValueError): self.module.capture(self.repositories, plan)
        self.plan['contracts'] *= 2
        with self.assertRaises(ValueError): self.module.capture(self.repositories, self.plan)

    def test_corrupt_record_or_changed_repository_binding_is_reported_before_source_read(self):
        record = self.module.capture(self.repositories, self.plan)
        for mutate in (lambda row: row['contracts'][0]['sources'][0].update(content='forged'),
                       lambda row: row['plan']['contracts'][0].update(id='other'),
                       lambda row: row.update(schema='unknown'), lambda row: row.pop('record_sha256')):
            damaged = copy.deepcopy(record)
            mutate(damaged)
            with patch.object(self.module, '_read', side_effect=AssertionError('corrupt record read source')):
                self.assertEqual(self.module.check(self.repositories, damaged)[0]['kind'], 'invalid-record')
        remapped = {**self.repositories, 'admin': self.repositories['portal']}
        self.assertEqual(self.module.check(remapped, record)[0]['kind'], 'invalid-record')

    def test_bounded_evidence_rejects_large_binary_and_nonstandard_json(self):
        for data in (b'x' * 65537, b'\xff', b'{"endpoints": NaN}', b'{"endpoints": {}, "endpoints": {}}'):
            (self.repositories['server'] / 'contracts/endpoints.json').write_bytes(data)
            with self.subTest(size=len(data)), self.assertRaises(ValueError):
                self.module.capture(self.repositories, self.plan)

    def test_empty_plan_is_valid_and_malformed_plan_never_silently_skips(self):
        self.assertEqual(self.module.check(self.repositories, self.module.capture(self.repositories, {'contracts': []})), [])
        for value in (None, [], {}, {'contracts': None}, {'contracts': [None]}, {'contracts': [], 'approved': True}):
            with self.subTest(value=value), self.assertRaises(ValueError): self.module.capture(self.repositories, value)

    def test_repository_registration_requires_real_directory_and_valid_identity(self):
        link = self.base / 'linked-root'
        link.symlink_to(self.repositories['server'], target_is_directory=True)
        for repositories in (None, {}, {'invalid/name': self.repositories['server']},
                             {'server': None}, {'server': self.base / 'missing'}, {'server': link}):
            with self.subTest(repositories=repositories), self.assertRaises(ValueError):
                self.module.capture(repositories, {'contracts': []})

    def test_duplicate_sources_invalid_pins_and_incomplete_projection_matrix_are_rejected(self):
        mutations = [lambda row: row['sources'].append(copy.deepcopy(row['sources'][0])),
                     lambda row: row['sources'][0].update(sha256='not-a-digest'),
                     lambda row: row.update(id=[]),
                     lambda row: row['comparison']['projections'].append(copy.deepcopy(row['comparison']['projections'][0]))]
        for mutate in mutations:
            plan = copy.deepcopy(self.plan)
            mutate(plan['contracts'][0])
            with self.subTest(plan=plan), self.assertRaises(ValueError): self.module.capture(self.repositories, plan)
        plan = copy.deepcopy(self.plan)
        entry = plan['contracts'][0]
        entry['sources'].append({'repository': 'server', 'path': 'contracts/second.json', 'role': 'provider'})
        entry['comparison']['projections'][1].update(repository='server', path='contracts/second.json')
        with self.assertRaises(ValueError): self.module.capture(self.repositories, plan)

    def test_text_rules_cannot_be_presented_as_json_compatibility_comparisons(self):
        plan = self.text_plan()
        plan['contracts'][0]['comparison'] = copy.deepcopy(self.plan['contracts'][0]['comparison'])
        with self.assertRaises(ValueError): self.module.capture(self.repositories, plan)

    def test_total_context_limit_and_nonregular_source_are_enforced(self):
        for name in ('server', 'admin'):
            self.write(name, 'contracts/endpoints.json', 'x' * 50000)
        plan = copy.deepcopy(self.plan)
        del plan['contracts'][0]['comparison']
        for index in range(2):
            entry = copy.deepcopy(plan['contracts'][0])
            entry['id'] = 'api-' + str(index)
            plan['contracts'].append(entry)
        with self.assertRaises(ValueError): self.module.capture(self.repositories, plan)
        plan['contracts'] = plan['contracts'][:1]
        plan['contracts'][0]['sources'][0]['path'] = 'contracts'
        with self.assertRaises(ValueError): self.module.capture(self.repositories, plan)

    def test_root_projection_and_multiple_consumers_require_actual_matching_values(self):
        plan = copy.deepcopy(self.plan)
        entry = plan['contracts'][0]
        self.write('portal', 'contracts/endpoints.json', {'endpoints': {'/users': {'fields': ['name', 'email']}}})
        entry['consumers'].append('portal')
        entry['sources'].append({'repository': 'portal', 'path': 'contracts/endpoints.json', 'role': 'consumer'})
        entry['comparison']['projections'].append({'repository': 'portal', 'path': 'contracts/endpoints.json', 'pointer': ''})
        for projection in entry['comparison']['projections']:
            projection['pointer'] = ''
        self.assertEqual(self.module.check(self.repositories, self.module.capture(self.repositories, plan)), [])
        self.write('portal', 'contracts/endpoints.json', {'endpoints': {}})
        with self.assertRaises(ValueError): self.module.capture(self.repositories, plan)

    def test_duplicate_frozen_sources_and_oversized_frozen_context_are_invalid(self):
        record = self.module.capture(self.repositories, self.plan)
        record['contracts'][0]['sources'].append(copy.deepcopy(record['contracts'][0]['sources'][0]))
        self.assertEqual(self.module.check(self.repositories, record)[0]['kind'], 'invalid-record')
        record = self.module.capture(self.repositories, self.plan)
        record['contracts'][0]['sources'][0]['content'] = 'x' * 65537
        self.assertEqual(self.module.check(self.repositories, record)[0]['kind'], 'invalid-record')
