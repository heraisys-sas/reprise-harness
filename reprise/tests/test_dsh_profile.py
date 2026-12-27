"""#380 : profil DSH reprise-dsh initialisé par Reprise (plan → apply → verify).

Portable Linux : DSH_HOME temporaire, faux dsh en script shell, état Reprise
temporaire (REPRISE_STATE). Aucun vrai dsh lancé, rien n'est écrit hors du
dossier temporaire.
"""
import io
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
import dsh_expert
import dsh_profile

HEADLESS = '@deepseek-ai/dsh-headless'

LLM = """- id: llm-pi-ai
  config:
    providers:
      reprise-checkpoint:
        displayName: Reprise checkpoint (local)
        api: openai-completions
        baseURL: http://127.0.0.1:8778/v1
        apiKeyEnv: REPRISE_CHECKPOINT_KEY
        models:
          - id: reprise-checkpoint
            contextWindow: 200000
            maxTokens: 8192
        compat:
          supportsUsageInStreaming: false
          supportsStore: false
      asi-cloud:
        displayName: ASI:Cloud — test
        api: openai-completions
        baseURL: https://inference.example.org/v1
        apiKeyEnv: ASI_API_KEY
        models:
          - id: asi1
            contextWindow: 128000
            maxTokens: 8192
            reasoningEfforts:
              low: low
              high: high
        retryPolicy:
          mode: normal
          maxRetries: 2
          backoff:
            initialDelayMs: 500
            maxDelayMs: 4000
            jitterRatio: 0.2
      xiaomi:
        displayName: Xiaomi MiMo — API
        apiKeyEnv: MIMO_API_KEY
        models:
          - id: mimo-v2
      morph:
        displayName: Morph
        baseURL: https://api.morphllm.com/v1
        models:
          - id: morph-dsv41flash-1017
            name: "DeepSeek V4.1 Flash"
            contextWindow: 1000000
            input:
              - text
              - image
            reasoningEfforts:
              off: none
              max: max
        apiKeyEnv: MORPH_API_KEY
        api: openai-completions
        compat:
          supportsReasoningEffort: false
      openai-codex:
        reasoning: medium
        models:
          - id: gpt-x
        retryPolicy:
          mode: normal
          maxRetries: 1
"""
BEFORE = "- id: llm-deepseek\n  config:\n    enabled: true\n"
AFTER = "- id: ui-chat\n  config:\n    theme: dark\n"
DESKTOP = BEFORE + LLM + AFTER

FAKE_DSH = """#!/bin/sh
here=$(dirname "$0")
printf '%s\\n' "$*" >> "$here/calls.log"
printf 'DSH_HOME=%s PERM=%s\\n' "$DSH_HOME" "$DSH_PERMISSION_MODE" >> "$here/env.log"
[ "$1" = "--profile" ] || exit 9
d="$DSH_HOME/profiles/$2"
mkdir -p "$d"
if [ -f "$here/fail" ]; then exit 3; fi
printf '{"dsh":{"profile":{"bundles":["@deepseek-ai/dsh-base","@deepseek-ai/dsh-headless"]}}}\\n' > "$d/package.json"
printf -- '- id: agent-default-model\\n  config:\\n    provider: deepseek-official\\n' > "$d/cordis.patch.yml"
exit 0
"""


class Base(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix='dshp')).resolve()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.home = self.base / 'dsh-home'
        self.state = self.base / 'state'
        self.bin = self.base / 'bin'
        self.bin.mkdir()
        self.program = self.bin / 'dsh'
        self.program.write_text(FAKE_DSH)
        self.program.chmod(0o700)
        self.desktop(DESKTOP)
        env = patch.dict(os.environ, {'DSH_HOME': str(self.home), 'REPRISE_STATE': str(self.state),
                                      'MORPH_API_KEY': 'sk-should-not-leak'})
        env.start()
        self.addCleanup(env.stop)

    def desktop(self, text):
        folder = self.home / 'profiles/desktop'
        folder.mkdir(parents=True, exist_ok=True)
        (folder / 'cordis.patch.yml').write_text(text)

    @property
    def target(self):
        return self.home / 'profiles/reprise-dsh'

    def make_target(self, bundles=(HEADLESS,), patch_text=None):
        self.target.mkdir(parents=True, exist_ok=True)
        (self.target / 'package.json').write_text(json.dumps({'dsh': {'profile': {'bundles': list(bundles)}}}))
        if patch_text is not None:
            (self.target / 'cordis.patch.yml').write_text(patch_text)

    def plan(self):
        return dsh_profile.plan(self.home, str(self.program))

    def apply(self, public):
        return dsh_profile.apply(public, state=self.state, program=str(self.program))

    def calls(self):
        log = self.bin / 'calls.log'
        return log.read_text().splitlines() if log.exists() else []

    def expected(self):
        return dsh_profile.expected_block(DESKTOP)[0]


class Extraction(Base):
    def test_stops_at_next_top_level_entry_and_excludes_openai_codex(self):
        block, excluded, kept = dsh_profile.expected_block(DESKTOP)
        self.assertTrue(block.startswith('- id: llm-pi-ai\n'))
        self.assertNotIn('ui-chat', block)
        self.assertNotIn('llm-deepseek\n', block)
        self.assertNotIn('openai-codex', block)
        self.assertNotIn('gpt-x', block)
        self.assertEqual(excluded, ['openai-codex'])
        self.assertIn('reprise-checkpoint', kept)  # décision opérateur 07/12 : conservé
        self.assertEqual(kept, sorted(['morph', 'asi-cloud', 'xiaomi', 'reprise-checkpoint']))
        self.assertIn('      reprise-checkpoint:\n', block)
        self.assertIn('              - image\n', block)
        self.assertEqual(block, dsh_profile.expected_block(DESKTOP)[0])  # déterministe

    def refused(self, llm, message=None):
        with self.assertRaises(dsh_profile.Refused) as caught:
            dsh_profile.expected_block(BEFORE + llm + AFTER)
        if message:
            self.assertIn(message, str(caught.exception))

    def test_refuses_js_tag(self):
        self.refused(LLM.replace('api: openai-completions', 'api: !!js/function "x"', 1), 'tag')

    def test_refuses_plain_apikey(self):
        self.refused(LLM.replace('apiKeyEnv: ASI_API_KEY', 'apiKey: sk-abcdefabcdefabcdefabcdefabcdefabcd'),
                     'interdite')

    def test_refuses_unknown_key(self):
        self.refused(LLM.replace('        api: openai-completions\n', '        api: openai-completions\n'
                                 '        extraBody: x\n', 1), 'extraBody')

    def test_accepts_stream_idle_timeout_ms_and_refuses_non_integer(self):
        with_timeout = LLM.replace('            maxTokens: 8192\n',
                                   '            maxTokens: 8192\n'
                                   '            streamIdleTimeoutMs: 120000\n', 1)
        block, _, kept = dsh_profile.expected_block(BEFORE + with_timeout + AFTER)
        self.assertIn('streamIdleTimeoutMs: 120000\n', block)
        self.assertIn('reprise-checkpoint', kept)
        for bad in ('abc', '-1', '12.5', '60s'):
            with self.subTest(bad=bad):
                self.refused(LLM.replace('            maxTokens: 8192\n',
                                         f'            maxTokens: 8192\n'
                                         f'            streamIdleTimeoutMs: {bad}\n', 1))

    def test_refuses_unknown_provider(self):
        # Décision opérateur 20/12 : un provider tiers inconnu est ignoré (exclu), pas bloquant.
        text, excluded, kept = dsh_profile.expected_block(LLM.replace('      xiaomi:\n', '      mystery:\n'))
        self.assertIn('mystery', excluded)
        self.assertNotIn('mystery', kept)
        self.assertNotIn('mystery', text)

    def test_strips_comment_lines_with_potential_secrets(self):
        secret_comment = '        # apiKey: sk-secret-must-not-leak-123456\n'
        llm = LLM.replace('        displayName: Morph\n', '        displayName: Morph\n' + secret_comment, 1)
        text, _, _ = dsh_profile.expected_block(BEFORE + llm + AFTER)
        self.assertNotIn('sk-secret-must-not-leak-123456', text)
        self.assertNotIn('# apiKey:', text)

    def test_refuses_yaml_constructions(self):
        for old, new in (('maxRetries: 2', 'maxRetries: &anchor 2'), ('maxRetries: 2', 'maxRetries: *alias'),
                         ('displayName: Morph', 'displayName: |'), ('displayName: Morph', 'displayName: "Morph'),
                         ('        api: openai-completions\n', '\tapi: openai-completions\n'),
                         ('displayName: Morph', 'displayName: Morph # comment'),
                         ('apiKeyEnv: MORPH_API_KEY', 'apiKeyEnv: morph key'),
                         ('baseURL: https://api.morphllm.com/v1', 'baseURL: file:///etc/passwd'),
                         ('displayName: Morph', 'headers: x'),
                         ('displayName: Morph', 'displayName: Bearer abc'),
                         ('displayName: Morph', 'displayName: !local x')):
            with self.subTest(new=new):
                self.refused(LLM.replace(old, new, 1))

    def test_refuses_managed_integration_marker(self):
        self.refused(LLM.replace('        displayName: Morph\n',
                                 '        displayName: Morph\n# BEGIN REPRISE MANAGED INTEGRATION\n'))

    def test_desktop_without_llm_pi_ai_refused_before_any_operation(self):
        self.desktop(BEFORE + AFTER)
        with self.assertRaisesRegex(dsh_profile.Refused, 'sans entrée llm-pi-ai'):
            self.plan()
        self.assertFalse(self.target.exists())
        self.assertEqual(self.calls(), [])


class Plan(Base):
    def test_absent_profile(self):
        public = self.plan()
        self.assertEqual(public['operations'], ['create-profile', 'write-llm-pi-ai'])
        self.assertTrue(public['changed'])
        self.assertEqual(public['excluded_providers'], ['openai-codex'])
        self.assertEqual(public['fingerprint'], dsh_profile.fingerprint(public))
        self.assertFalse(self.target.exists())
        self.assertFalse(self.state.exists())

    def test_profile_without_headless_bundle_refused(self):
        self.make_target(bundles=('@deepseek-ai/dsh-base',))
        with self.assertRaisesRegex(dsh_profile.Refused, 'sans bundle'):
            self.plan()

    def test_unreadable_manifest_refused(self):
        self.make_target()
        (self.target / 'package.json').write_text('{not json')
        with self.assertRaises(dsh_profile.Refused):
            self.plan()

    def test_symlinked_profile_refused(self):
        other = self.base / 'elsewhere'
        other.mkdir()
        (self.home / 'profiles').mkdir(parents=True, exist_ok=True)
        os.symlink(other, self.target)
        with self.assertRaisesRegex(dsh_profile.Refused, 'symbolique'):
            self.plan()

    def test_present_profile_without_block(self):
        self.make_target(patch_text='- id: agent-default-model\n')
        self.assertEqual(self.plan()['operations'], ['write-llm-pi-ai'])

    def test_cli_plan_and_refusal(self):
        out = io.StringIO()
        with redirect_stdout(out):
            code = dsh_profile.main(None, ['dsh-profile-plan', '--dsh-home', str(self.home),
                                           '--dsh-program', str(self.program)])
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())['operations'], ['create-profile', 'write-llm-pi-ai'])
        self.desktop(BEFORE)
        out = io.StringIO()
        with redirect_stdout(out):
            code = dsh_profile.main(None, ['dsh-profile-plan', '--dsh-home', str(self.home)])
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(out.getvalue())['status'], 'refused')


class Apply(Base):
    def test_tampered_fingerprint_refused(self):
        public = self.plan()
        public['operations'] = ['write-llm-pi-ai']
        with self.assertRaisesRegex(dsh_profile.Refused, 'empreinte'):
            self.apply(public)
        self.assertEqual(self.calls(), [])

    def test_apply_creates_profile_with_fake_dsh(self):
        result = self.apply(self.plan())
        self.assertEqual(result['status'], 'applied', result)
        self.assertEqual(self.calls(), ['--profile reprise-dsh --from-default-profile headless --help'])
        env = (self.bin / 'env.log').read_text()
        self.assertIn('DSH_HOME=%s ' % self.home, env)
        self.assertNotIn('sk-should-not-leak', env)
        text = (self.target / 'cordis.patch.yml').read_text()
        self.assertTrue(text.startswith('- id: agent-default-model\n'))  # patch créé par dsh conservé
        self.assertTrue(text.endswith(self.expected()))
        self.assertEqual(stat.S_IMODE(os.stat(self.target / 'cordis.patch.yml').st_mode), 0o600)
        self.assertTrue(dsh_profile.verify(self.home)['ok'])

    def test_profile_appearing_between_plan_and_apply_is_stale(self):
        public = self.plan()
        self.make_target()
        with self.assertRaisesRegex(dsh_profile.Refused, 'Plan périmé'):
            self.apply(public)
        self.assertEqual(self.calls(), [])

    def test_create_rechecks_absence_just_before_launch(self):
        public = self.plan()
        real = dsh_profile.plan

        def racing(*args):
            current = real(*args)
            self.make_target()
            return current
        with patch.object(dsh_profile, 'plan', racing):
            with self.assertRaisesRegex(dsh_profile.Refused, 'apparu'):
                self.apply(public)
        self.assertEqual(self.calls(), [])

    def test_apply_is_idempotent(self):
        self.assertEqual(self.apply(self.plan())['status'], 'applied')
        public = self.plan()
        self.assertEqual(public['operations'], [])
        self.assertFalse(public['changed'])
        result = self.apply(public)
        self.assertEqual((result['status'], result['changed']), ('completed', False))
        self.assertEqual(len(self.calls()), 1)

    def test_drift_updates_only_block_with_backup(self):
        stale = self.expected().replace('maxRetries: 2', 'maxRetries: 5')
        head, tail = '- id: agent-default-model\n  config:\n    provider: x\n', '- id: ui-chat\n  config: {}\n'
        self.make_target(patch_text=head + stale + '\n' + tail)
        self.assertEqual(dsh_profile.verify(self.home)['status'], 'drift')
        public = self.plan()
        self.assertEqual(public['operations'], ['update-llm-pi-ai'])
        result = self.apply(public)
        self.assertEqual(result['status'], 'applied', result)
        self.assertEqual((self.target / 'cordis.patch.yml').read_text(), head + self.expected() + '\n' + tail)
        backup = Path(result['backup'])
        self.assertEqual(backup.read_text(), head + stale + '\n' + tail)
        self.assertTrue(backup.name.startswith('cordis.patch.yml.bak-'))
        self.assertEqual(stat.S_IMODE(os.stat(backup).st_mode), 0o600)
        self.assertEqual(self.calls(), [])

    def test_obsolete_ptc_entry_is_retired_with_backup(self):
        head, tail = '- id: agent-default-model\n  config:\n    provider: x\n', '- id: ui-chat\n  config: {}\n'
        before = head + dsh_profile.OBSOLETE_PTC + self.expected() + tail
        self.make_target(patch_text=before)
        self.assertIn('tool-executor', dsh_profile.verify(self.home)['reason'])
        public = self.plan()
        self.assertEqual(public['operations'], [dsh_profile.RETIRE])
        result = self.apply(public)
        self.assertEqual(result['status'], 'applied', result)
        self.assertEqual((self.target / 'cordis.patch.yml').read_text(), head + self.expected() + tail)
        self.assertEqual(Path(result['backup']).read_text(), before)
        self.assertEqual(self.plan()['operations'], [])

    def test_obsolete_ptc_entry_and_drift_keep_the_first_backup(self):
        before = dsh_profile.OBSOLETE_PTC + self.expected().replace('maxRetries: 2', 'maxRetries: 5')
        self.make_target(patch_text=before)
        public = self.plan()
        self.assertEqual(public['operations'], ['update-llm-pi-ai', dsh_profile.RETIRE])
        result = self.apply(public)
        self.assertEqual(result['status'], 'applied', result)
        self.assertEqual((self.target / 'cordis.patch.yml').read_text(), self.expected())
        self.assertEqual(Path(result['backup']).read_text(), before)

    def test_edited_tool_executor_entry_is_left_alone(self):
        edited = dsh_profile.OBSOLETE_PTC + '    config:\n      x: 1\n' + self.expected()
        self.make_target(patch_text=edited)
        self.assertEqual(self.plan()['operations'], [])

    def test_manual_edit_between_plan_and_apply_is_stale(self):
        self.make_target(patch_text='- id: agent-default-model\n')
        public = self.plan()
        (self.target / 'cordis.patch.yml').write_text('- id: agent-default-model\n- id: other\n')
        with self.assertRaisesRegex(dsh_profile.Refused, 'Plan périmé'):
            self.apply(public)

    def test_failing_fake_dsh_is_blocked_and_nothing_deleted(self):
        (self.bin / 'fail').write_text('')
        result = self.apply(self.plan())
        self.assertEqual(result['status'], 'blocked')
        self.assertIn('code 3', result['reason'])
        self.assertTrue(self.target.is_dir())  # aucun nettoyage à l'aveugle
        self.assertFalse((self.target / 'cordis.patch.yml').exists())
        with self.assertRaises(dsh_profile.Refused):
            self.plan()  # dossier sans bundle headless : plus aucune opération automatique

    def test_cli_apply_reads_plan_from_stdin(self):
        public = self.plan()
        out = io.StringIO()
        with patch.object(sys, 'stdin', io.StringIO(json.dumps(public))), redirect_stdout(out):
            code = dsh_profile.main(None, ['dsh-profile-apply', '--dsh-program', str(self.program)])
        self.assertEqual(code, 0, out.getvalue())
        self.assertEqual(json.loads(out.getvalue())['status'], 'applied')
        self.assertTrue((self.state / 'dsh-profile/lock').exists())


class Verify(Base):
    def test_verify_states_and_read_only(self):
        self.assertEqual(dsh_profile.verify(self.home)['status'], 'absent')
        self.assertFalse(self.state.exists())
        self.make_target(patch_text='- id: agent-default-model\n')
        self.assertEqual(dsh_profile.verify(self.home)['status'], 'missing-block')
        (self.target / 'cordis.patch.yml').write_text(self.expected())
        result = dsh_profile.verify(self.home)
        self.assertEqual((result['status'], result['ok']), ('ok', True))
        leaked = DESKTOP[DESKTOP.index('- id: llm-pi-ai'):DESKTOP.index('- id: ui-chat')]
        (self.target / 'cordis.patch.yml').write_text(leaked)
        self.assertEqual(dsh_profile.verify(self.home)['status'], 'drift')
        self.assertFalse(self.state.exists())

    def test_verify_cli_exit_codes(self):
        with redirect_stdout(io.StringIO()):
            self.assertEqual(dsh_profile.main(None, ['dsh-profile-verify', '--dsh-home', str(self.home)]), 1)
        self.make_target(patch_text=self.expected())
        with redirect_stdout(io.StringIO()):
            self.assertEqual(dsh_profile.main(None, ['dsh-profile-verify', '--dsh-home', str(self.home)]), 0)


class RouteGuard(unittest.TestCase):
    def test_validate_route_refuses_reprise_checkpoint(self):
        with self.assertRaisesRegex(ValueError, 'reserved'):
            dsh_expert.validate_route({'provider': 'reprise-checkpoint', 'model': 'reprise-checkpoint'})
        self.assertEqual(dsh_expert.validate_route({'provider': 'morph', 'model': 'morph-dsv41flash-1017'}),
                         ('morph', 'morph-dsv41flash-1017', None))

    def test_operator_action_is_the_profile_command(self):
        self.assertEqual(dsh_expert.operator_command(), dsh_expert.PROFILE_ACTION)
        self.assertIn('dsh-profile-plan', dsh_expert.PROFILE_ACTION)


class ReviewFixesTests(Base):
    """Revue Meta AI de #380 : plan forgé, garde de update, secrets non nommés, URL."""

    def test_forged_program_in_plan_is_refused_issue_380(self):
        public = self.plan()
        with self.assertRaisesRegex(ValueError, 'Lanceur dsh du plan'):
            dsh_profile.apply(public, state=self.state, program='/bin/echo')
        self.assertEqual(self.calls(), [])
        self.assertFalse(self.target.exists())

    def test_forged_home_in_plan_is_refused_issue_380(self):
        public = self.plan()
        with self.assertRaisesRegex(ValueError, 'Dossier DSH du plan'):
            dsh_profile.apply(public, state=self.state, home=str(self.base / 'other'), program=str(self.program))

    def test_update_refuses_when_patch_changed_after_plan_issue_380(self):
        self.make_target(patch_text='- id: other\n  disabled: false\n' + self.expected().replace('https://', 'https://x.'))
        public = self.plan()
        self.assertEqual(public['operations'], ['update-llm-pi-ai'])
        with patch.object(dsh_profile, 'plan', return_value=public):
            (self.target / 'cordis.patch.yml').write_text('- id: other\n  disabled: false\n')
            result = self.apply(public)
        self.assertEqual(result['status'], 'blocked')
        self.assertIn('modifié depuis le plan', result['reason'])
        self.assertEqual((self.target / 'cordis.patch.yml').read_text(), '- id: other\n  disabled: false\n')

    def test_loose_secret_in_display_name_is_refused_issue_380(self):
        self.desktop(DESKTOP.replace('displayName: Morph', 'displayName: glpat-' + 'A1b2C3d4E5f6G7h8I9j0', 1))
        if 'glpat-' not in (self.home / 'profiles/desktop/cordis.patch.yml').read_text():
            self.skipTest('fixture sans displayName Morph')
        with self.assertRaisesRegex(ValueError, 'secret'):
            self.plan()

    def test_base_url_with_credentials_or_query_is_refused_issue_380(self):
        for url in ('https://user:pw@api.example.test/v1', 'https://api.example.test/v1?key=abc'):
            self.assertTrue(dsh_profile._url_has_credentials(url))
        self.assertFalse(dsh_profile._url_has_credentials('https://api.morphllm.com/v1'))

    def test_empty_flow_list_patch_from_real_dsh_is_replaced_issue_380(self):
        real = ('# Your patch layer for this dsh profile, applied after every bundle layer:\n'
                '# a top-level YAML array of loader patch entries.\n[]\n')
        self.make_target(patch_text=real)
        public = self.plan()
        self.assertEqual(public['operations'], ['write-llm-pi-ai'])
        result = self.apply(public)
        self.assertEqual(result['status'], 'applied', result)
        text = (self.target / 'cordis.patch.yml').read_text()
        self.assertNotIn('[]', text)
        self.assertTrue(text.startswith('# Your patch layer'))
        self.assertTrue(dsh_profile.verify(self.home)['ok'])

if __name__ == '__main__':
    unittest.main()
