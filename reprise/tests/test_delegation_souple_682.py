"""#682 : dossiers dans `paths`, request_key générée, wait_result tolérant, reçu Meta AI explicite.

Dépôts réels, faux CLI : aucune inférence, aucun réseau."""
from pathlib import Path
import json
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
import expert_mcp
import review_worktree
from delegation_store import file_evidence
from metaai_taskstore import TaskStore
from test_delegate_uniform_646 import FAKE_CLAUDE


def git(cwd, *args):
    subprocess.run(['git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid', *args], cwd=cwd,
                   check=True, capture_output=True)


class DelegationSouple(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.tmp = Path(temp.name).resolve()
        self.root, self.state, self.bin = (self.tmp / name for name in ('projet', 'state', 'bin'))
        for folder in (self.root, self.state, self.bin):
            folder.mkdir(mode=0o700)
        git(self.root, 'init', '-b', 'dev')
        (self.root / 'src' / 'sous').mkdir(parents=True)
        (self.root / 'vide').mkdir()
        (self.root / 'src' / 'a.py').write_text('alpha = 1\n')
        (self.root / 'src' / 'sous' / 'b.py').write_text('beta = 2\n')
        (self.root / 'src' / 'image.bin').write_bytes(b'\x00\x01')
        (self.root / 'src' / '.env').write_text('CLE=valeur-privee\n')
        (self.root / 'src' / 'lien').symlink_to('/etc/hosts')
        git(self.root, 'add', '.')
        git(self.root, 'commit', '-m', 'base')
        (self.root / 'src' / 'brouillon.py').write_text('non_suivi = 3\n')
        claude = self.bin / 'claude'
        claude.write_text('#!' + sys.executable + FAKE_CLAUDE.replace(
            'sys.stdin.read()', "open(os.path.join(here, 'prompt'), 'w').write(sys.stdin.read())"))
        claude.chmod(0o755)
        self.bridge = expert_mcp.Bridge(self.root, {}, self.state, claude_program=str(claude),
                                        automatic_fallback_enabled=False)
        self.addCleanup(self.bridge.close)
        self.bridge.metaai_values = {'enabled': True, 'taskstore': str(self.tmp / 'm.sqlite'),
                                     'bridge_root': str(self.tmp / 'pont')}
        self.bridge.metaai_tasks = TaskStore(str(self.tmp / 'm.sqlite'))
        self.bridge.metaai_inbox = self.tmp / 'pont' / 'inbox'

    def delegate(self, **extra):
        return self.bridge.call('reprise_delegate', dict(
            {'question': 'Relis', 'kind': 'review', 'backend': 'metaai'}, **extra))

    def question(self, result):
        return json.loads(Path(result['inbox_file']).read_text())['question']

    def check_folder(self, sent, source):
        for expected in ('alpha = 1', 'beta = 2'):
            self.assertIn(expected, sent)
        for absent in ('non_suivi', 'valeur-privee', 'localhost'):
            self.assertNotIn(absent, sent)
        self.assertEqual(source['folders'], ['src'])
        self.assertEqual(source['omitted_sensitive'], ['src/.env'])
        self.assertEqual(source['omitted_binary'], ['src/image.bin'])

    def test_folder_reaches_metaai(self):
        result = self.delegate(paths=['src'], request_key='k')
        self.check_folder(self.question(result), result['review_source'])

    def test_folder_reaches_an_adapter_that_reads_paths_itself(self):
        result = self.delegate(paths=['src'], request_key='k', backend='claude-code')
        self.assertEqual(result['status'], 'finished', result)
        self.check_folder((self.bin / 'prompt').read_text(), result['review_source'])

    def test_folder_in_a_detached_turn(self):
        self.delegate(paths=['src'], request_key='k', backend='claude-code', return_mode='receipt')
        done = self.bridge.call('wait_result', {'request_key': 'k', 'wait_seconds': 30})
        self.assertEqual(done['status'], 'finished', done)
        self.check_folder((self.bin / 'prompt').read_text(), done['review_source'])

    def test_folder_with_an_expert_picked_by_the_default_chain(self):
        self.bridge.caller_backend = 'codex'
        with patch('expert_router.chain_candidates', return_value='claude-code'):
            result = self.bridge.call('reprise_delegate', {'question': 'Relis', 'kind': 'review', 'paths': ['src']})
        self.assertEqual((result['status'], result['backend']), ('finished', 'claude-code'), result)
        self.check_folder((self.bin / 'prompt').read_text(), result['review_source'])

    def test_folder_larger_than_the_budget_is_partly_sent_and_named(self):
        for index in range(70):
            (self.root / 'src' / ('g%02d.py' % index)).write_text('x' * 3000)
        git(self.root, 'add', '.')
        result = self.delegate(paths=['src'], request_key='k')
        source = result['review_source']
        self.assertEqual(result['status'], 'admitted')
        self.assertTrue(source['not_included'])
        self.assertIn('Not included, too large', self.question(result))
        source = {}
        review_worktree._listed(source, 'not_included', ['f'] * 60)
        self.assertEqual((len(source['not_included']), source['not_included_count']), (50, 60))

    def test_named_file_goes_before_folder_files(self):
        matter = review_worktree.collect(self.state, self.root, None, ['src', 'src/sous/b.py'])
        self.assertEqual([name for name, _ in matter['parts']], ['file src/sous/b.py', 'file src/a.py'])

    def test_folder_evidence_follows_content(self):
        before = file_evidence(self.root, ['src'])
        self.assertEqual(len(before), 1)
        self.assertEqual(before, file_evidence(self.root, file_paths=[before[0]['path']]))  # réconciliation
        (self.root / 'src' / 'sous' / 'b.py').write_text('beta = 9\n')
        self.assertNotEqual(before, file_evidence(self.root, ['src']))

    def test_refusals_name_the_real_cause(self):
        with self.assertRaisesRegex(ValueError, 'without any git-tracked file'):
            self.delegate(paths=['vide'], request_key='k')
        with (self.root / 'gros.bin').open('wb') as stream:
            stream.truncate(31457281)
        with self.assertRaisesRegex(ValueError, 'larger than 30 MB: gros.bin'):
            file_evidence(self.root, ['gros.bin'])
        with self.assertRaisesRegex(ValueError, 'dossier'):
            self.delegate(backend='claude-desktop', filePaths=['src'], request_key='k')

    def test_missing_key_is_generated_and_usable(self):
        for number, extra in enumerate(({}, {'request_key': None}, {'request_key': ' '})):
            result = self.delegate(question='Relis %d' % number, return_mode='receipt', **extra)
            self.assertTrue(result['request_key_generated'], result)
            self.assertTrue(result['request_key'].startswith('auto-'))
            self.assertEqual(self.bridge.call('reprise_requests', {'request_key': result['request_key'],
                                                                   'view': 'receipt'})['state'], 'recorded')
        self.assertNotIn('request_key_generated', self.delegate(request_key='k'))
        with self.assertRaisesRegex(ValueError, 'request_key'):
            self.delegate(request_key='k' * 129)

    def test_metaai_receipt_points_to_wait_result(self):
        call = {'tool': 'wait_result', 'request_key': 'k'}
        first = self.delegate(request_key='k', return_mode='receipt')
        replay = self.delegate(request_key='k', return_mode='receipt')
        read = self.bridge.call('reprise_requests', {'request_key': 'k', 'view': 'receipt'})
        for receipt in (first, replay, read):
            self.assertEqual((receipt['next_action'], receipt['next_call']), ('wait_result', call), receipt)

    def test_unknown_wait_argument_is_reported_not_refused(self):
        self.delegate(request_key='k')
        result = self.bridge.call('wait_result', {'request_key': 'k', 'wait_seconds': 0.1, 'timeout_ms': 'privé'})
        self.assertEqual((result['status'], result['ignored_arguments']), ('timeout', ['timeout_ms']))
        self.assertNotIn('ignored_arguments', self.bridge.call('wait_result', {'request_key': 'k', 'wait_seconds': 0.1}))

    def test_wait_without_key_names_expected_and_received(self):
        with self.assertRaisesRegex(ValueError, 'requires request_key.*Received: key'):
            self.bridge.call('wait_result', {'key': 'k'})


if __name__ == '__main__':
    unittest.main()
