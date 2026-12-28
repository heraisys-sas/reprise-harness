import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import patch
sys.path.insert(0, str(Path(__file__).parents[1]))
import claude_expert as claude

ID = '12345678-1234-4234-8234-123456789abc'
AUTH = (0, json.dumps({'loggedIn': True, 'authMethod': 'claude.ai', 'apiProvider': 'firstParty'}), '')
HELP = (0, ' '.join(claude.SAFE) + ' --session-id --effort --verbose', '')


def terminal(**changes):
    return (0, json.dumps(dict(type='result', subtype='success', is_error=False,
        session_id=ID, result='Reviewed', modelUsage={'claude-sonnet-test': {}}, **changes)), '')


class ClaudeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)

    def review(self, **kwargs):
        return claude.review('/claude', self.root, 'Review this', model='sonnet',
                             thread_id=ID, subscription_only=True, **kwargs)

    def test_success_flags_and_pinned_identity(self):
        with patch.object(claude, 'run', side_effect=[HELP, AUTH, terminal()]) as run:
            result = self.review()
        self.assertEqual(result['status'], 'finished')
        self.assertEqual(result['model'], 'claude-sonnet-test')
        command = run.call_args.args[0]
        self.assertEqual(command[command.index('--resume')+1], ID)
        self.assertEqual(command[command.index('--tools')+1], '')
        self.assertIn('--verbose', command)
        self.assertEqual(command[command.index('--output-format')+1], 'stream-json')
        self.assertNotIn('--bare', command)
        self.assertNotIn('--fallback-model', command)
        self.assertIsNone(result['quota_remaining'])

    def test_no_billing_confirmation_no_process(self):
        # Décision opérateur 20/12 : un appel explicite sans flag vérifie claude auth status --json.
        with patch.object(claude, 'run', return_value=(0, '{"loggedIn":false}', '')) as run:
            result = claude.review('/claude', self.root, 'Review', model='sonnet')
        self.assertEqual(result['status'], 'engine_unavailable')
        self.assertEqual(run.call_count, 1)
        # subscription_only=False explicite reste un refus déterministe sans lancer de processus.
        with patch.object(claude, 'run') as run:
            result = claude.review('/claude', self.root, 'Review', model='sonnet', subscription_only=False)
        run.assert_not_called()
        self.assertEqual(result['status'], 'billing_unverified')

    def test_padded_oversized_question_rejected_without_process(self):
        with patch.object(claude, 'run') as run:
            for question in (' '*24000+'x', 'x'+' '*24000, ' '*24000):
                with self.assertRaises(ValueError):
                    claude.review('/claude', self.root, question, model='sonnet',
                                  thread_id=ID, subscription_only=True)
            run.assert_not_called()

    def test_auth_failures_never_infer(self):
        for method in ('none', 'api_key', 'api_key_helper', 'third_party', 'oauth_token'):
            auth = (0, json.dumps({'loggedIn': True, 'authMethod': method, 'apiProvider': 'firstParty'}), '')
            with patch.object(claude, 'run', side_effect=[HELP, auth]) as run:
                self.assertEqual(self.review()['status'], 'blocked_auth')
                self.assertEqual(run.call_count, 2)

    def test_environment_drops_credentials_provider_and_runtime_overrides(self):
        with patch.dict(os.environ, {'ANTHROPIC_API_KEY':'secret', 'CLAUDE_CODE_EFFORT_LEVEL':'max',
                                    'NODE_OPTIONS':'--require evil', 'CLAUDE_CONFIG_DIR':'/elsewhere'}):
            env = claude.child_environment()
        for key in ('ANTHROPIC_API_KEY','CLAUDE_CODE_EFFORT_LEVEL','NODE_OPTIONS','CLAUDE_CONFIG_DIR'):
            self.assertNotIn(key, env)
        self.assertEqual(env['ENABLE_CLAUDEAI_MCP_SERVERS'], 'false')

    def test_invalid_terminal_never_persists(self):
        good = json.loads(terminal()[1])
        for changes in ({'session_id':'other'}, {'subtype':'error_max_turns'}, {'is_error':True},
                        {'modelUsage':{}}, {'modelUsage':{'claude-opus-test':{}}},
                        {'result':''}, {'permission_denials':[{'tool_name':'Bash'}]}):
            with patch.object(claude, 'run', side_effect=[HELP, AUTH, (0,json.dumps(good | changes),'')]):
                result = self.review()
            self.assertNotEqual(result['status'], 'finished')
            self.assertFalse(result['resumable'])

    def test_timeout_no_retry(self):
        with patch.object(claude, 'run', side_effect=[HELP, AUTH, TimeoutError]) as run:
            self.assertEqual(self.review()['status'], 'timed_out')
            self.assertEqual(run.call_count, 3)

    def test_explicit_context_only_and_no_symlinks_traversal_or_large_files(self):
        (self.root/'file.py').write_text('print(1)')
        self.assertIn('print(1)', claude.context(self.root, ['file.py']))
        (self.root/'alias').symlink_to(self.root/'file.py')
        (self.root/'dir').symlink_to(self.root, target_is_directory=True)
        (self.root/'large').write_bytes(b'x'*96001)
        (self.root/'huge').write_bytes(b'x'*200001)
        for name in ('alias','dir/file.py','../outside','/etc/passwd','large'):
            with self.assertRaises((OSError,ValueError)):
                claude.context(self.root,[name])
        self.assertIn('x'*100, claude.context(self.root, ['large'], max_bytes=200000))
        with self.assertRaises(ValueError):
            claude.context(self.root, ['huge'], max_bytes=200000)

    def test_auth_status_non_dict_json_and_review_missing_program(self):
        for payload in ('[]', 'null', '42', '"str"'):
            with self.subTest(payload=payload), patch.object(claude, 'run', return_value=(0, payload, '')):
                status = claude.auth_status('/claude', self.root)
                self.assertFalse(status['logged_in'])
                self.assertEqual(status['reason'], 'native_subscription_required')
        with patch.object(claude, 'default_program', return_value=None):
            result = claude.review(None, self.root, 'Review', model='sonnet')
        self.assertEqual(result['status'], 'engine_unavailable')

    def test_process_deadline_and_output_limit(self):
        with self.assertRaises(TimeoutError):
            claude.run([sys.executable,'-c','import time;time.sleep(2)'],self.root,os.environ,timeout=.05)
        with patch.object(claude,'MAX_OUTPUT',100):
            with self.assertRaises(OverflowError):
                claude.run([sys.executable,'-c','print("x"*1000)'],self.root,os.environ)

    def test_pin_refuses_different_concrete_model(self):
        with patch.object(claude, 'run', side_effect=[HELP, AUTH, terminal()]):
            result = claude.review('/claude', self.root, 'Review', model='claude-sonnet-other',
                                   thread_id=ID, subscription_only=True)
        self.assertEqual(result['status'],'needs_review')

    def test_timeout_kills_descendant_after_parent_exits(self):
        marker = self.root/'descendant-survived'
        child = 'import time,pathlib;time.sleep(.3);pathlib.Path(' + repr(str(marker)) + ').touch()'
        parent = 'import subprocess,sys;subprocess.Popen([sys.executable,"-c",' + repr(child) + '])'
        with self.assertRaises(TimeoutError):
            claude.run([sys.executable,'-c',parent], self.root, os.environ, timeout=.1)
        time.sleep(.35)
        self.assertFalse(marker.exists())

    def test_max_output_tokens_raised_to_32000(self):
        self.assertEqual(claude.child_environment()['CLAUDE_CODE_MAX_OUTPUT_TOKENS'], '32000')

    def test_stream_json_reconstructs_max_tokens_continuation_issue_808(self):
        head = '# Revue de la PR #807\n\n' + ('A' * 4800) + ' ex'
        tail = '. comparer son digest à une valeur attendue.' + ('B' * 5100)
        lines = [
            {'type': 'system', 'subtype': 'init', 'session_id': ID},
            {'type': 'assistant', 'message': {'id': 'm1', 'stop_reason': 'max_tokens',
                                              'content': [{'type': 'thinking', 'thinking': 'deep'}]}},
            {'type': 'assistant', 'message': {'id': 'm2', 'stop_reason': 'max_tokens',
                                              'content': [{'type': 'text', 'text': head}]}},
            {'type': 'assistant', 'message': {'id': 'm2', 'stop_reason': 'max_tokens',
                                              'content': [{'type': 'text', 'text': head}]}},
            {'type': 'assistant', 'message': {'id': 'm3', 'stop_reason': 'end_turn',
                                              'content': [{'type': 'text', 'text': tail}]}},
            {'type': 'result', 'subtype': 'success', 'is_error': False, 'session_id': ID,
             'num_turns': 2, 'result': tail, 'modelUsage': {'claude-sonnet-test': {}}},
        ]
        stream = '\n'.join(json.dumps(item) for item in lines)
        with patch.object(claude, 'run', side_effect=[HELP, AUTH, (0, stream, '')]):
            result = self.review()
        self.assertEqual(result['status'], 'finished')
        self.assertEqual(result['response'], head + tail)
        self.assertIs(result['continued_after_max_tokens'], True)
        self.assertEqual(result['assistant_segments'], 2)

    def test_truncation_guards_fail_closed_issue_808(self):
        # Final assistant message still at max_tokens -> needs_review, never finished.
        cut_end = '\n'.join(json.dumps(item) for item in [
            {'type': 'assistant', 'message': {'id': 'm1', 'stop_reason': 'max_tokens',
                                              'content': [{'type': 'text', 'text': 'partial'}]}},
            {'type': 'result', 'subtype': 'success', 'is_error': False, 'session_id': ID,
             'result': 'partial', 'modelUsage': {'claude-sonnet-test': {}}},
        ])
        with patch.object(claude, 'run', side_effect=[HELP, AUTH, (0, cut_end, '')]):
            res = self.review()
        self.assertEqual(res['status'], 'needs_review')
        self.assertIs(res['truncated'], True)
        self.assertEqual(res['partial_response'], 'partial')
        # Multi-turn single JSON result without assistant events -> needs_review.
        with patch.object(claude, 'run', side_effect=[HELP, AUTH, terminal(num_turns=2)]):
            res2 = self.review()
        self.assertEqual(res2['status'], 'needs_review')
        self.assertIn('head truncation', res2['reason'])
        # Assistant stream diverging from terminal result -> needs_review.
        diverged = '\n'.join(json.dumps(item) for item in [
            {'type': 'assistant', 'message': {'id': 'm1', 'stop_reason': 'end_turn',
                                              'content': [{'type': 'text', 'text': 'other text'}]}},
            {'type': 'result', 'subtype': 'success', 'is_error': False, 'session_id': ID,
             'result': 'different final text', 'modelUsage': {'claude-sonnet-test': {}}},
        ])
        with patch.object(claude, 'run', side_effect=[HELP, AUTH, (0, diverged, '')]):
            res3 = self.review()
        self.assertEqual(res3['status'], 'needs_review')
        self.assertIn('diverges', res3['reason'])
