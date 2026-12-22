"""#653 lot 1 : enveloppe de verbatim handoff et fresh_context."""
import ast
import copy
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).parents[1]
sys.path.insert(0, str(SOURCE))
sys.path.insert(0, str(Path(__file__).parent))
import expert_schemas
import handoff_envelope as he
from test_dsh_expert import FLASH, Fixture

SHA = 'a' * 64
SHA2 = 'b' * 64
FAKE_SECRET = 'ghp_' + 'A1b2C3d4' * 5  # forme d'un jeton, valeur synthétique
REQUEST = '  Refais le logo.\n\nNe change pas la palette.  '


def artifact(**over):
    return dict({'space': 'design', 'path': 'logo/v2/export.svg', 'workspace_kind': 'folder', 'sha256': SHA}, **over)


def ref(**over):
    return dict({'stage': 'design_council', 'sha256': SHA2, 'authority_rank': 'model'}, **over)


class Envelope(unittest.TestCase):
    def assertValid(self, envelope):
        self.assertEqual(he.verify_envelope(envelope), (True, []))

    def test_valid_git_folder_external_and_hybrid(self):
        artifacts = [artifact(space='code', path='src/app.py', workspace_kind='git'), artifact(),
                     artifact(space='drive', path='https://example.invalid/doc?export=1', workspace_kind='external')]
        for chosen in ([artifacts[0]], [artifacts[1]], [artifacts[2]], artifacts):
            envelope = he.build_envelope(REQUEST, acceptance_criteria=['palette inchangée'],
                                         artifacts=chosen, prior_stage_refs=[ref()])
            self.assertEqual(envelope['artifacts'], chosen)
            self.assertValid(envelope)
        self.assertEqual(envelope['operator_request_verbatim'], REQUEST)  # ni rognée ni réécrite
        self.assertEqual((envelope['schema_version'], envelope['authority_rank'], envelope['redacted_fields']),
                         (1, 'operator', []))

    def test_minimal_envelope_and_inputs_are_not_mutated(self):
        self.assertValid(he.build_envelope('x'))
        source = artifact(path='notes/' + FAKE_SECRET)
        original = copy.deepcopy(source)
        he.build_envelope('x', artifacts=(source,))
        self.assertEqual(source, original)

    def test_refused_request_and_containers(self):
        for request in ('', '  \n\t', None, 3, b'x', 'x\ud800'):
            with self.assertRaises(ValueError, msg=repr(request)):
                he.build_envelope(request)
        for extra in ({'acceptance_criteria': 'abc'}, {'acceptance_criteria': ['']},
                      {'acceptance_criteria': [1]}, {'artifacts': artifact()}, {'artifacts': ['x']},
                      {'prior_stage_refs': ['x']}, {'redact': 'no'}):
            with self.assertRaises(ValueError, msg=extra):
                he.build_envelope('x', **extra)

    def test_traversal_absolute_and_unsafe_paths_refused(self):
        for kind in ('git', 'folder'):
            for path in ('../x', 'a/../../x', 'a/..', '/etc/passwd', '~/x', 'C:/x', 'C:x', 'a\\..\\x', 'a\0b', '', ' '):
                with self.subTest(kind=kind, path=path), self.assertRaises(ValueError):
                    he.build_envelope('x', artifacts=[artifact(path=path, workspace_kind=kind)])
        for path in ('', 'a\0b'):
            with self.assertRaises(ValueError):
                he.build_envelope('x', artifacts=[artifact(path=path, workspace_kind='external')])
        self.assertValid(he.build_envelope('x', artifacts=[artifact(path='a/..b/c..')]))

    def test_bad_workspace_kind_and_artifact_keys(self):
        for bad in (artifact(workspace_kind='svn'), artifact(workspace_kind=None), artifact(workspace_kind=['git']),
                    artifact(authority_rank='operator'), {'space': 'a', 'path': 'b', 'sha256': SHA}):
            with self.assertRaises(ValueError, msg=bad):
                he.build_envelope('x', artifacts=[bad])

    def test_bad_sha256(self):
        for sha in ('A' * 64, 'a' * 63, 'a' * 65, 'g' * 64, 'a' * 64 + '\n', '', None, 1, ['a']):
            with self.subTest(sha=sha):
                with self.assertRaises(ValueError):
                    he.build_envelope('x', artifacts=[artifact(sha256=sha)])
                with self.assertRaises(ValueError):
                    he.build_envelope('x', prior_stage_refs=[ref(sha256=sha)])

    def test_authority_rank_rules(self):
        for rank in ('model', 'verifier'):
            self.assertValid(he.build_envelope('x', prior_stage_refs=[ref(authority_rank=rank)]))
        self.assertValid(he.build_envelope(
            'x', prior_stage_refs=[ref(stage='operator_signoff', authority_rank='operator')]))
        for bad in (ref(authority_rank='admin'), ref(authority_rank=None), ref(authority_rank=['model']),
                    ref(authority_rank='operator'), ref(stage='verifier', authority_rank='operator'),
                    ref(stage='operator_signoff_bis', authority_rank='operator')):
            with self.assertRaises(ValueError, msg=bad):
                he.build_envelope('x', prior_stage_refs=[bad])
        with self.assertRaisesRegex(ValueError, 'same sha256'):
            he.build_envelope('x', prior_stage_refs=[ref(), ref(stage='operator_signoff', authority_rank='operator')])
        forged = he.build_envelope('x', prior_stage_refs=[ref()])
        forged['prior_stage_refs'][0]['authority_rank'] = 'operator'
        self.assertFalse(he.verify_envelope(forged)[0])
        demoted = he.build_envelope('x')
        demoted['authority_rank'] = 'model'
        self.assertFalse(he.verify_envelope(demoted)[0])

    def test_redaction_is_flagged_on_every_exported_string(self):
        envelope = he.build_envelope(
            'utilise ' + FAKE_SECRET, acceptance_criteria=['propre', 'sans ' + FAKE_SECRET],
            artifacts=[artifact(space=FAKE_SECRET, path='notes/' + FAKE_SECRET)],
            prior_stage_refs=[ref(stage=FAKE_SECRET)])
        self.assertNotIn(FAKE_SECRET, json.dumps(envelope))
        self.assertEqual(envelope['redacted_fields'], [
            'acceptance_criteria[1]', 'artifacts[0].path', 'artifacts[0].space',
            'operator_request_verbatim', 'prior_stage_refs[0].stage'])
        self.assertEqual((envelope['artifacts'][0]['sha256'], envelope['prior_stage_refs'][0]['sha256']), (SHA, SHA2))
        self.assertValid(envelope)

    def test_redaction_disabled_keeps_text(self):
        envelope = he.build_envelope('utilise ' + FAKE_SECRET, redact=False)
        self.assertEqual(envelope['operator_request_verbatim'], 'utilise ' + FAKE_SECRET)
        self.assertEqual(envelope['redacted_fields'], [])
        ok, errors = he.verify_envelope(envelope)
        self.assertFalse(ok)
        self.assertTrue(any('unmasked secret' in e for e in errors), errors)
        ok_skip, errors_skip = he.verify_envelope(envelope, check_secrets=False)
        self.assertTrue(ok_skip, errors_skip)

    def test_error_messages_never_quote_values(self):
        with self.assertRaises(ValueError) as caught:
            he.build_envelope('x', artifacts=[artifact(path='/' + FAKE_SECRET, sha256=FAKE_SECRET,
                                                       workspace_kind=FAKE_SECRET)],
                              prior_stage_refs=[ref(stage=FAKE_SECRET, authority_rank='operator')])
        self.assertNotIn(FAKE_SECRET, str(caught.exception))
        self.assertNotIn(FAKE_SECRET, str(he.verify_envelope({FAKE_SECRET: FAKE_SECRET})[1]))

    def test_canonical_sha256_is_deterministic_and_sensitive(self):
        envelope = he.build_envelope('é', artifacts=[artifact()], prior_stage_refs=[ref()])
        reordered = {key: envelope[key] for key in reversed(list(envelope))}
        self.assertEqual(he.canonical_sha256(envelope), he.canonical_sha256(reordered))
        expected = hashlib.sha256(json.dumps(envelope, sort_keys=True, separators=(',', ':'),
                                             ensure_ascii=False).encode('utf-8')).hexdigest()
        self.assertEqual(he.canonical_sha256(envelope), expected)
        changed = copy.deepcopy(envelope)
        changed['operator_request_verbatim'] += ' '
        self.assertNotEqual(he.canonical_sha256(changed), expected)

    def test_verify_catches_missing_extra_bad_fields_and_version(self):
        good = he.build_envelope('x', artifacts=[artifact()])
        for key in good:
            broken = dict(good)
            del broken[key]
            self.assertFalse(he.verify_envelope(broken)[0], key)
        for change in ({'extra': 1}, {1: 2}, {'schema_version': 2}, {'schema_version': '1'}, {'schema_version': True},
                       {'artifacts': None}, {'acceptance_criteria': 'x'}, {'redacted_fields': ['nope']},
                       {'redacted_fields': [{}]}, {'redacted_fields': ['operator_request_verbatim']},
                       {'redacted_fields': ['artifacts[9].path']}, {'redacted_fields': ['acceptance_criteria[0]']},
                       {'operator_request_verbatim': 'x\ud800'},
                       {'redacted_fields': ['artifacts[' + '9' * 5000 + '].path']}):
            ok, errors = he.verify_envelope(dict(good, **{k: v for k, v in change.items() if isinstance(k, str)})
                                            | {k: v for k, v in change.items() if not isinstance(k, str)})
            self.assertFalse(ok, change)
            self.assertTrue(errors, change)
        for junk in (None, [], 'x', 3):
            self.assertFalse(he.verify_envelope(junk)[0])


class HashFile(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.file = self.base / 'f.bin'
        self.data = os.urandom(200_000)
        self.file.write_bytes(self.data)

    def test_streams_regular_file(self):
        self.assertEqual(he.hash_file(self.file), hashlib.sha256(self.data).hexdigest())

    def test_symlink_and_non_regular_refused(self):
        link = self.base / 'link'
        link.symlink_to(self.file)
        dangling = self.base / 'dangling'
        dangling.symlink_to(self.base / 'absent')
        fifo = self.base / 'fifo'
        os.mkfifo(fifo)
        for path in (link, dangling, self.base, fifo):
            with self.subTest(path=path.name), self.assertRaises(ValueError):
                he.hash_file(path)
        with self.assertRaises(FileNotFoundError):
            he.hash_file(self.base / 'absent')


class Python39(unittest.TestCase):
    def test_syntax_and_stdlib_only_imports(self):
        tree = ast.parse((SOURCE / 'handoff_envelope.py').read_text(), feature_version=(3, 9))
        imported = set()
        for node in ast.walk(tree):
            self.assertNotEqual(type(node).__name__, 'Match')
            if isinstance(node, ast.Import):
                imported |= {alias.name for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                imported.add(node.module)
        self.assertEqual(imported, {'__future__', 'hashlib', 'json', 'os', 're', 'stat', 'secret_patterns'})

    def test_imports_under_system_python39_when_present(self):
        python = '/usr/bin/python3'
        if not os.path.exists(python):
            self.skipTest('no system python')
        program = ('import sys; sys.path.insert(0, sys.argv[1]); print("%d.%d" % sys.version_info[:2]);'
                   'import handoff_envelope as h; assert h.verify_envelope(h.build_envelope("x"))[0]')
        done = subprocess.run([python, '-I', '-B', '-c', program, str(SOURCE)],
                              capture_output=True, text=True, timeout=60)
        if done.stdout.strip() != '3.9':
            self.skipTest('system python is not 3.9')
        self.assertEqual(done.returncode, 0, done.stderr)


class FreshContextHelper(unittest.TestCase):
    def test_rules(self):
        enforce = expert_schemas.enforce_fresh_context
        for name in ('reprise_delegate', 'reprise_followup'):
            for value in ('yes', 1, None):
                with self.assertRaisesRegex(ValueError, 'boolean'):
                    enforce(name, {'fresh_context': value})
            self.assertEqual(enforce(name, {'question': 'q', 'fresh_context': False}), {'question': 'q'})
        self.assertEqual(enforce('reprise_delegate', {'fresh_context': True, 'thread_id': ''}), {'thread_id': ''})
        with self.assertRaisesRegex(ValueError, 'reprise_delegate'):
            enforce('reprise_followup', {'fresh_context': True, 'thread_id': 't'})
        for extra in ({'thread_id': 't'}, {'chatId': 'c'}):
            with self.assertRaisesRegex(ValueError, 'forbids reusing'):
                enforce('reprise_delegate', dict(extra, fresh_context=True))
        untouched = {'fresh_context': True}
        self.assertIs(enforce('codex_review', untouched), untouched)

    def test_schema_only_on_generic_delegation_tools(self):
        tools = {tool['name']: tool['inputSchema'].get('properties', {}) for tool in expert_schemas.TOOLS}
        self.assertEqual(sorted(name for name, props in tools.items() if 'fresh_context' in props),
                         ['reprise_delegate', 'reprise_followup'])


class FreshContextBridge(Fixture):
    def setUp(self):
        super().setUp()
        import expert_mcp
        self.bridge = expert_mcp.Bridge(self.project, {}, self.state, dsh_program=str(self.program),
                                        automatic_fallback_enabled=False)
        self.addCleanup(self.bridge.close)

    def rows(self, table):
        return self.bridge.db.execute('SELECT COUNT(*) FROM ' + table).fetchone()[0]

    def delegate(self, key, **extra):
        return self.bridge.call('reprise_delegate', dict(
            {'question': 'Q', 'kind': 'review', 'request_key': key, 'backend': 'dsh', 'dsh_route': FLASH}, **extra))

    def test_followup_refused_before_any_slot_or_receipt(self):
        with self.assertRaisesRegex(ValueError, 'fresh_context'):
            self.bridge.call('reprise_followup', {'question': 'Q', 'thread_id': 't', 'backend': 'dsh',
                                                  'request_key': 'f-1', 'fresh_context': True})
        with self.assertRaisesRegex(ValueError, 'forbids reusing'):
            self.delegate('f-2', thread_id='t', fresh_context=True)
        self.assertEqual((self.rows('delegation_requests'), self.rows('expert_active_turns'), self.calls()),
                         (0, 0, []))

    def test_delegate_accepts_fresh_context_without_changing_identity(self):
        first = self.delegate('g-1', fresh_context=True)
        self.assertEqual(first['status'], 'finished', first)
        self.assertNotIn('--session-id', self.calls()[0]['argv'])
        for extra in ({}, {'fresh_context': False}, {'fresh_context': True}):
            self.assertEqual(self.delegate('g-1', **extra)['status'], 'finished')
        self.assertEqual(len(self.calls()), 1)

    def test_codex_tools_do_not_accept_it(self):
        with patch('expert_mcp.review') as codex, self.assertRaises(ValueError):
            self.bridge.call('codex_review', {'question': 'Q', 'request_key': 'h-1', 'fresh_context': True})
        codex.assert_not_called()


if __name__ == '__main__':
    unittest.main()
