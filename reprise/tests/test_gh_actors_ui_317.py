"""#317 : état des acteurs/jetons gh, émission/révocation Touch ID et lot 5 harness-integration-apply."""
from contextlib import redirect_stderr, redirect_stdout
import gc
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import gh_integration  # noqa: E402
import operator_presence  # noqa: E402
import reprise_gh  # noqa: E402
import reprise_gh_actors  # noqa: E402


class ActorsUiTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.dir.chmod(0o700)
        self.registry = str(self.dir / 'gh-actors.sqlite')
        self.tokens = self.dir / 'gh-tokens'
        self.tokens.mkdir(mode=0o700)
        self.audit = str(self.dir / 'gh-audit.jsonl')

    def run_cli(self, argv, *, tty=False, confirm=None):
        out, err = io.StringIO(), io.StringIO()
        patches = [
            mock.patch.object(reprise_gh, 'DEFAULT_AUDIT_PATH', self.audit),
            mock.patch.object(sys.stdin, 'isatty', return_value=tty),
            mock.patch.object(sys.stdout, 'isatty', return_value=tty),
        ]
        if confirm is not None:
            patches.append(mock.patch.object(operator_presence, 'confirm', side_effect=confirm))
        full = ['--registry', self.registry] + argv
        gc.collect()  # connexions oubliées par d'autres modules du shard : leur alerte irait dans err
        for p in patches:
            p.start()
        try:
            with redirect_stdout(out), redirect_stderr(err):
                code = reprise_gh.main(full)
        finally:
            for p in reversed(patches):
                p.stop()
        return code, out.getvalue(), err.getvalue()

    def test_status_snapshot_is_readonly_and_covers_states_and_presets(self):
        snap = reprise_gh_actors.status_snapshot(self.registry, self.tokens)
        self.assertEqual(snap['status'], 'ok')
        self.assertFalse(os.path.exists(self.registry))
        preset_actors = {p['actor'] for p in snap['presets']}
        for name in ('claude-code-worker', 'claude-desktop', 'chatgpt', 'metaai', 'dsh-desktop', 'dsh-reprise-dsh'):
            self.assertIn(name, preset_actors)
        meta = next(p for p in snap['presets'] if p['actor'] == 'metaai')
        self.assertFalse(meta['mcp_capable'])
        self.assertEqual(meta['access_modes'], ['off', 'read'])

        # Issue active, bad_permissions, file_missing, revoked
        reg = reprise_gh_actors.ActorRegistry(self.registry, repo_root='/nonexistent')
        try:
            r_active = reg.issue('chatgpt', 'chatgpt', str(self.tokens / 'chatgpt.token'))
            secret = (self.tokens / 'chatgpt.token').read_text(encoding='ascii').strip()
            reg.issue('codex', 'codex', str(self.tokens / 'codex.token'))
            (self.tokens / 'codex.token').unlink()
            reg.issue('claude-desktop', 'claude-desktop', str(self.tokens / 'claude-desktop.token'))
            (self.tokens / 'claude-desktop.token').chmod(0o644)
            reg.issue('metaai', 'metaai', str(self.tokens / 'metaai.token'))
            reg.revoke('metaai')
            (self.tokens / 'metaai.token').unlink()
        finally:
            reg.close()

        snap2 = reprise_gh_actors.status_snapshot(self.registry, self.tokens)
        by_actor = {row['actor']: row for row in snap2['actors']}
        self.assertEqual(by_actor['chatgpt']['state'], 'active')
        self.assertEqual(by_actor['chatgpt']['token_id'], r_active['token_id'])
        self.assertEqual(by_actor['codex']['state'], 'file_missing')
        self.assertEqual(by_actor['claude-desktop']['state'], 'bad_permissions')
        self.assertEqual(by_actor['metaai']['state'], 'revoked')
        self.assertNotIn(secret, json.dumps(snap2))

    def test_issue_managed_presence_and_atomic_replace_and_revoke(self):
        seen = []

        def ok_confirm(sha, reason):
            seen.append((sha, reason))
            return True

        code, out, err = self.run_cli(
            ['actors', 'issue-managed', '--actor', 'chatgpt', '--presence', '--json'],
            tty=False, confirm=ok_confirm)
        self.assertEqual((code, err), (0, ''))
        first = json.loads(out)
        self.assertEqual(first['status'], 'ok')
        self.assertEqual(first['auth'], 'presence')
        self.assertEqual(first['harness'], 'chatgpt')
        token_path = self.tokens / 'chatgpt.token'
        self.assertEqual(stat.S_IMODE(token_path.stat().st_mode), 0o600)
        secret1 = token_path.read_text(encoding='ascii').strip()
        self.assertNotIn(secret1, out)
        self.assertIn('chatgpt', seen[0][1])

        # Remplacement atomique : échec Touch ID laisse l'ancien jeton intact.
        def cancel(_sha, _reason):
            raise operator_presence.PresenceRefused('cancelled', 'Confirmation annulée.')

        code, out_cancel, _ = self.run_cli(
            ['actors', 'issue-managed', '--actor', 'chatgpt', '--replace', '--presence', '--json'],
            tty=False, confirm=cancel)
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out_cancel)['code'], 'cancelled')
        self.assertEqual(token_path.read_text(encoding='ascii').strip(), secret1)

        # Remplacement réussi : ancien révoqué, nouveau actif, aucun secret exposé.
        code, out2, _ = self.run_cli(
            ['actors', 'issue-managed', '--actor', 'chatgpt', '--replace', '--presence', '--json'],
            tty=False, confirm=ok_confirm)
        self.assertEqual(code, 0)
        second = json.loads(out2)
        self.assertEqual(second['revoked_previous'], 1)
        self.assertNotEqual(second['token_id'], first['token_id'])
        secret2 = token_path.read_text(encoding='ascii').strip()
        self.assertNotEqual(secret2, secret1)
        self.assertNotIn(secret2, out2)

        # Révocation avec présence.
        code, out3, _ = self.run_cli(
            ['actors', 'revoke', '--actor', 'chatgpt', '--presence', '--json'],
            tty=False, confirm=ok_confirm)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out3)['revoked'], 1)
        self.assertEqual(json.loads(out3)['auth'], 'presence')
        self.assertEqual(reprise_gh_actors.verify(secret2, self.registry)[0], 'revoked')

    def test_issue_managed_refuses_without_presence_and_without_tty(self):
        code, _, err = self.run_cli(['actors', 'issue-managed', '--actor', 'chatgpt', '--json'], tty=False)
        self.assertEqual(code, 1)
        self.assertIn('operator_requires_tty', err)

        code, _, err = self.run_cli(['actors', 'issue-managed', '--actor', 'operator', '--presence', '--json'],
                                    confirm=lambda s, r: True)
        self.assertEqual(code, 1)
        self.assertIn('operator', err)

    def test_lot5_gh_integration_issue_requires_presence(self):
        with self.assertRaises(operator_presence.PresenceRefused):
            gh_integration.after_publication(
                {'action': 'issue'}, self.dir, 'dsh-reprise-dsh', require_presence=True,
                confirmer=lambda sha, reason: (_ for _ in ()).throw(
                    operator_presence.PresenceRefused('cancelled', 'annulé')))
        self.assertFalse((self.tokens / 'dsh-reprise-dsh.token').exists())

        calls = []
        gh_integration.after_publication(
            {'action': 'issue'}, self.dir, 'dsh-reprise-dsh', require_presence=True,
            confirmer=lambda sha, reason: calls.append((sha, reason)) or True)
        self.assertEqual(len(calls), 1)
        self.assertIn('dsh-reprise-dsh', calls[0][1])
        self.assertTrue((self.tokens / 'dsh-reprise-dsh.token').is_file())


if __name__ == '__main__':
    unittest.main()
