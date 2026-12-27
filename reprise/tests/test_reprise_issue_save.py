# -*- coding: utf-8 -*-
"""Tests de l'enregistrement (#299 L4) : depot git temporaire, faux origin bare,
transport GitHub simule pour la prise ; aucun reseau, aucun gh reel.

Les fixtures de secrets sont construites par concatenation (protection de push GitHub)."""

import io
import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1]))
sys.path.insert(0, str(Path(__file__).parent))
import reprise_gh
import reprise_gh_mcp
import reprise_issue_save as save_mod
import reprise_issue_take as take_mod
import reprise_issue_work as work
from test_reprise_gh_claim import TOKEN, _Resp
from test_reprise_issue_take import N, REPO, Crash, LinkedFake, TakeBase, git
from test_reprise_gh_mcp import _frame

SECRETS = {
    'github_token': 'gh' + 'p_' + 'A1b2C3d4' * 5,
    'github_oauth': 'gh' + 'o_' + 'Z9y8X7w6' * 5,
    'github_pat': 'github' + '_pat_' + '11ABCDEFG0' + 'x' * 40,
    'reprise_token': 'rg' + 'h_' + '0123456789abcdef' + '_' + 'Q' * 32,
    'private_key': '-----BEGIN ' + 'RSA PRIVATE' + ' KEY-----',
    'aws_access_key': 'AK' + 'IA' + 'IOSFODNN7EXAMPLE',
    'slack_token': 'xo' + 'xb-' + '123456789012-abcdefABCDEF',
    'anthropic_key': 'sk-' + 'ant-' + 'api03-' + 'k' * 30,
    'openai_key': 'sk-' + 'proj-' + 'o' * 40,
}


class SaveBase(TakeBase):
    def setUp(self):
        TakeBase.setUp(self)
        self.fake = LinkedFake(self.bare)
        self.wt = self.take(self.fake)['workdir']
        self.branch = 'claude/299-travail'
        self.start = git(self.wt, 'rev-parse', 'HEAD')

    def save(self, message='travail', actor='claude', **extra):
        kwargs = dict(repo=REPO, store=self.store, registry_path=self.registry, audit_path=self.audit,
                      token_provider=lambda: TOKEN)
        kwargs.update(extra)
        return save_mod.save(actor, message, self.token(actor), self.ws, **kwargs)

    def write(self, name, text):
        path = Path(self.wt, name)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)

    def remote(self):
        return git(self.bare, 'rev-parse', 'refs/heads/' + self.branch)

    def count(self):
        return int(git(self.wt, 'rev-list', '--count', '%s..HEAD' % self.start))

    def assert_refused(self, exc_type, text=None):
        head = git(self.wt, 'rev-parse', 'HEAD')
        with self.assertRaises(exc_type) as caught:
            self.save()
        if text is not None:
            self.assertEqual(str(caught.exception), text)
        self.assertEqual(git(self.wt, 'rev-parse', 'HEAD'), head)
        self.assertEqual(self.remote(), self.start)
        self.assertEqual(self.store.issue(REPO, N)['state'], work.TAKEN)
        self.assertEqual(git(self.wt, 'diff', '--cached', '--name-only'), '')
        return caught.exception


class SaveTest(SaveBase):
    def test_nominal(self):
        self.assertEqual(self.store.issue(REPO, N)['head_sha'], self.start)
        self.write('src/a.py', 'print(1)\n')
        Path(self.wt, 'README').write_text('y\n')
        result = self.save('ajoute a')
        self.assertEqual(result['status'], 'saved')
        self.assertTrue(result['pushed'])
        self.assertEqual(result['files'], ['README', 'src/a.py'])
        self.assertEqual(result['commit'], git(self.wt, 'rev-parse', 'HEAD'))
        self.assertEqual(self.remote(), result['commit'])
        body = git(self.wt, 'log', '-1', '--format=%B')
        self.assertTrue(body.startswith('ajoute a\n'))
        token_id = self.token().split('_')[1]
        for trailer in ('Reprise-Actor: claude', 'Reprise-Harness: claude', 'Reprise-Token-Id: ' + token_id,
                        'Reprise-Issue: o/r#299'):
            self.assertIn(trailer, body)
        self.assertNotIn(self.token(), body)
        row = self.store.issue(REPO, N)
        self.assertEqual((row['state'], row['head_sha']), (work.TAKEN, result['commit']))
        self.assertEqual(git(self.wt, 'status', '--porcelain'), '')

    def test_rien_a_enregistrer(self):
        with mock.patch.object(save_mod, 'push_branch', wraps=save_mod.push_branch) as push:
            result = self.save()
        self.assertEqual(result, {'commit': None, 'pushed': False, 'files': [], 'status': 'nothing',
                                  'message': 'rien à enregistrer'})
        push.assert_not_called()
        self.assertEqual(self.store.issue(REPO, N)['state'], work.TAKEN)

    def test_aucune_issue_prise(self):
        self.store.release(REPO, N)
        with self.assertRaises(save_mod.NoIssueTaken) as caught:
            self.save()
        self.assertEqual(str(caught.exception), 'aucune issue prise : appelle reprise_issue_take')

    def test_hors_perimetre_et_interdits_implicites(self):
        self.write('doc.txt', 'x\n')
        exc = self.assert_refused_with(save_mod.PerimeterRefused, perimeter={'allowed': ['src/**']})
        self.assertEqual(str(exc), 'fichier hors périmètre ou interdit : doc.txt')
        os.remove(os.path.join(self.wt, 'doc.txt'))
        for name in ('CHANGELOG.md', '.github/workflows/ci.yml', 'sous/VERSION'):
            self.write(name, 'x\n')
            self.assert_refused(save_mod.PerimeterRefused)
            os.remove(os.path.join(self.wt, name))
        self.assertIn('CHEMIN_INTERDIT', self.audit_text())

    def test_chemins_applicatifs_autorises_si_declares_et_git_toujours_interdit(self):
        self.write('reprise/reprise_gh.py', '# ok\n')
        result = self.save('edition autorisee', perimeter={'allowed': ['reprise/**']})
        self.assertEqual(result['status'], 'saved')
        self.assertEqual(result['files'], ['reprise/reprise_gh.py'])
        self.start = result['commit']
        self.write('.gitmodules', '[submodule "x"]\n')
        self.assert_refused_with(save_mod.PerimeterRefused,
                                 perimeter={'allowed': ['**']})
        os.remove(os.path.join(self.wt, '.gitmodules'))

    def assert_refused_with(self, exc_type, **extra):
        with self.assertRaises(exc_type) as caught:
            self.save(**extra)
        self.assertEqual(self.remote(), self.start)
        self.assertEqual(self.store.issue(REPO, N)['state'], work.TAKEN)
        return caught.exception

    def test_symlink_sortant(self):
        os.symlink('/etc/passwd', os.path.join(self.wt, 'lien'))
        self.assert_refused(save_mod.PathRefused, 'lien symbolique refusé : lien')

    def test_binaire_et_depot_imbrique(self):
        Path(self.wt, 'b.bin').write_bytes(b'\x00\x01\x02')
        self.assert_refused(save_mod.PathRefused, 'fichier binaire refusé : b.bin')
        os.remove(os.path.join(self.wt, 'b.bin'))
        git(self.wt, 'init', '-q', os.path.join(self.wt, 'imbrique'))
        Path(self.wt, 'imbrique', 'f').write_text('x\n')
        self.assert_refused(save_mod.PathRefused, 'dépôt git imbriqué refusé : imbrique/')

    def test_fichier_trop_gros(self):
        self.write('gros.txt', 'a' * (save_mod.MAX_FILE_BYTES + 1))
        self.assert_refused(save_mod.PathRefused)

    def test_secrets_chaque_motif(self):
        for kind, value in sorted(SECRETS.items()):
            with self.subTest(kind=kind):
                self.write('conf.txt', 'premiere ligne\nvaleur = %s\n' % value)
                self.assert_refused(save_mod.SecretRefused, 'secret probable dans conf.txt ligne 2')
                os.remove(os.path.join(self.wt, 'conf.txt'))
        text = self.audit_text()
        for value in SECRETS.values():
            self.assertNotIn(value, text)

    def test_secret_probable_avertit_sans_bloquer(self):
        """#335 etage 2 : format inconnu -> enregistre avec avertissement, valeur jamais rendue."""
        import random
        rnd = random.Random(335)
        value = ''.join(rnd.choice('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789') for _ in range(40))
        self.assertIsNone(save_mod.scan_line(value))
        self.write('conf.txt', 'premiere ligne\nvaleur = %s\n' % value)
        result = self.save()
        self.assertEqual(result['status'], save_mod.STATUS_SAVED)
        self.assertEqual(result['files'], ['conf.txt'])
        self.assertEqual(result['warnings'], [{'path': 'conf.txt', 'line': 2, 'kind': 'secret_probable'}])
        self.assertEqual(self.remote(), result['commit'])
        self.assertNotIn(value, json.dumps(result))
        self.assertNotIn(value, self.audit_text())

    def test_etage_1_reste_bloquant_avec_secret_probable(self):
        import random
        rnd = random.Random(336)
        value = ''.join(rnd.choice('ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789') for _ in range(40))
        self.write('conf.txt', 'a = %s\nb = %s\n' % (value, SECRETS['github_token']))
        self.assert_refused(save_mod.SecretRefused, 'secret probable dans conf.txt ligne 2')
        self.assertEqual(self.remote(), self.start)

    def test_sans_secret_probable_pas_d_avertissement(self):
        self.write('conf.txt', 'commit %s\n' % ('0123456789abcdef' * 2))
        self.assertNotIn('warnings', self.save())

    def test_secret_masque_par_gitattributes(self):
        self.write('.gitattributes', 'conf.txt -diff\n')
        self.write('conf.txt', 'a\n%s\n' % SECRETS['github_token'])
        self.assert_refused(save_mod.SecretRefused, 'secret probable dans conf.txt ligne 2')

    def test_secret_apres_ligne_ressemblant_a_un_entete(self):
        self.write('conf.txt', '++ /dev/null\nb\n%s\n' % SECRETS['aws_access_key'])
        self.assert_refused(save_mod.SecretRefused, 'secret probable dans conf.txt ligne 3')

    def test_secret_apres_retour_chariot(self):
        self.write('conf.txt', 'a\nabc\r%s\n' % SECRETS['github_pat'])
        self.assert_refused(save_mod.SecretRefused, 'secret probable dans conf.txt ligne 2')

    def test_commit_manuel_du_harness_refuse(self):
        self.write('a.txt', 'x\n')
        git(self.wt, 'add', 'a.txt')
        git(self.wt, 'commit', '-q', '-m', 'manuel')
        with self.assertRaises(save_mod.BranchMoved):
            self.save()
        self.assertEqual(self.remote(), self.start)
        git(self.wt, 'commit', '-q', '--amend', '-m', 'manuel\n\nReprise-Actor: claude\njeton %s' % SECRETS['github_token'])
        with self.assertRaises(save_mod.BranchMoved):
            self.save()
        self.assertEqual(self.remote(), self.start)
        self.assertNotIn(SECRETS['github_token'], self.audit_text())

    def test_secret_dans_fichier_suivi_modifie(self):
        Path(self.wt, 'README').write_text('x\nligne\n%s\n' % SECRETS['aws_access_key'])
        self.assert_refused(save_mod.SecretRefused, 'secret probable dans README ligne 3')

    def test_fichiers_sensibles_par_nom(self):
        for name in ('.env', 'deploy/id_rsa', 'cle.pem', 'sous/.env.local'):
            with self.subTest(name=name):
                self.write(name, 'x\n')
                self.assert_refused(save_mod.SecretRefused, 'secret probable dans %s' % name)
                os.remove(os.path.join(self.wt, name))
        self.write('.env.example', 'CLE=\n')
        self.assertEqual(self.save()['files'], ['.env.example'])

    def test_secret_dans_le_message(self):
        self.write('a.txt', 'x\n')
        with self.assertRaises(save_mod.SecretRefused):
            self.save('jeton %s' % SECRETS['github_token'])
        self.assertEqual(self.remote(), self.start)

    def test_message_multiligne_refuse(self):
        self.write('a.txt', 'x\n')
        with self.assertRaises(save_mod.MessageRefused):
            self.save('titre\nReprise-Actor: codex')

    def test_branche_distante_avancee_par_un_humain(self):
        human = os.path.join(self.root, 'humain')
        git(self.root, 'clone', '-q', '--branch', self.branch, self.bare, human)
        Path(human, 'h.txt').write_text('h\n')
        git(human, 'add', 'h.txt')
        git(human, 'commit', '-q', '-m', 'humain')
        git(human, 'push', '-q', 'origin', self.branch)
        moved = self.remote()
        self.write('a.txt', 'x\n')
        with self.assertRaises(save_mod.BranchMoved) as caught:
            self.save()
        self.assertEqual(str(caught.exception), "la branche a été modifiée hors de Reprise : demande à l'opérateur")
        self.assertEqual(git(self.wt, 'rev-parse', 'HEAD'), self.start)
        self.assertEqual(self.remote(), moved)
        self.assertEqual(self.store.issue(REPO, N)['state'], work.TAKEN)

    def test_rejeu_meme_cle(self):
        self.write('a.txt', 'x\n')
        first = self.save('un', idempotency_key='k1')
        self.write('b.txt', 'y\n')
        with mock.patch.object(save_mod, 'push_branch', wraps=save_mod.push_branch) as push, \
                mock.patch.object(save_mod, '_commit_and_push', wraps=save_mod._commit_and_push) as work_git:
            again = self.save('un', idempotency_key='k1')
        self.assertEqual(again, first)
        push.assert_not_called()
        work_git.assert_not_called()
        self.assertEqual(self.count(), 1)
        with self.assertRaises(work.IdempotencyConflict):
            self.save('autre', idempotency_key='k1')
        second = self.save('deux', idempotency_key='k2')
        self.assertEqual(second['files'], ['b.txt'])
        self.assertEqual(self.count(), 2)

    def test_crash_entre_commit_et_push_puis_rappel(self):
        self.write('a.txt', 'x\n')
        with mock.patch.object(save_mod, 'push_branch', side_effect=Crash()):
            with self.assertRaises(Crash):
                self.save('un', idempotency_key='k1')
        self.assertEqual(self.count(), 1)
        self.assertEqual(self.remote(), self.start)
        self.assertEqual(self.store.issue(REPO, N)['state'], work.SAVE_PENDING)
        result = self.save('un', idempotency_key='k1')
        self.assertEqual(self.count(), 1)
        self.assertEqual((result['status'], result['pushed'], result['files']), ('saved', True, ['a.txt']))
        self.assertEqual(self.remote(), git(self.wt, 'rev-parse', 'HEAD'))
        self.assertEqual(self.store.issue(REPO, N)['state'], work.TAKEN)
        self.assertEqual(self.save()['status'], 'nothing')

    def test_crash_apres_push_puis_rappel_sans_cle(self):
        self.write('a.txt', 'x\n')
        with mock.patch.object(work.WorkStore, 'finish_op', side_effect=Crash()):
            with self.assertRaises(Crash):
                self.save('un')
        self.assertEqual(self.remote(), git(self.wt, 'rev-parse', 'HEAD'))
        with mock.patch.object(save_mod, 'push_branch', wraps=save_mod.push_branch) as push:
            self.save('un')
        push.assert_not_called()
        self.assertEqual(self.count(), 1)

    def test_echec_git_transitoire_rejouable(self):
        self.write('a.txt', 'x\n')
        boom = subprocess.CalledProcessError(128, ('git', 'push'), '', 'fatal: unable to access')
        with mock.patch.object(save_mod, 'push_branch', side_effect=boom):
            with self.assertRaises(save_mod.SaveGitFailed):
                self.save('un', idempotency_key='k1')
        self.assertIn('unable to access', self.audit_text())
        with mock.patch.object(save_mod, 'push_branch', side_effect=boom):
            with self.assertRaises(save_mod.SaveGitFailed):
                self.save('un', idempotency_key='k1')  # second echec : toujours la phrase fixe
        self.assertEqual(self.save('un', idempotency_key='k1')['status'], 'saved')
        self.assertEqual(self.count(), 1)


class TokenTransportTest(SaveBase):
    def test_aucun_jeton_dans_argv_url_audit(self):
        url = 'https://github.com/o/r.git'
        git(self.ws, 'config', 'remote.origin.url', url)
        git(self.ws, 'config', 'url.%s.insteadOf' % self.bare, url)
        calls = []
        real = subprocess.run

        def spy(args, *a, **kw):
            calls.append((list(args), dict(kw.get('env') or {})))
            return real(args, *a, **kw)

        self.write('a.txt', 'x\n')
        with mock.patch.object(save_mod.subprocess, 'run', side_effect=spy):
            result = self.save()
        self.assertEqual(self.remote(), result['commit'])
        secrets = (TOKEN, self.token())
        for args, env in calls:
            for value in secrets:
                self.assertFalse(any(value in str(x) for x in args), args)
            for name, value in env.items():
                if name != save_mod.TOKEN_ENV:
                    self.assertFalse(any(s in value for s in secrets), name)
        safe = len(save_mod.take_mod.GIT_SAFE)  # worktree epingle (#315) : -c ... avant la sous-commande
        remote_calls = [env for args, env in calls
                        if (args[1 + safe] if args[1:1 + safe] == list(save_mod.take_mod.GIT_SAFE) else args[1])
                        in ('fetch', 'push')]
        self.assertEqual(len(remote_calls), 2)
        for env in remote_calls:
            self.assertEqual(env[save_mod.TOKEN_ENV], TOKEN)
            self.assertEqual((env['GIT_CONFIG_KEY_0'], env['GIT_CONFIG_VALUE_0']), ('credential.helper', ''))
            self.assertFalse(os.path.exists(env['GIT_ASKPASS']))  # script temporaire supprime
        text = self.audit_text() + git(self.wt, 'log', '-1', '--format=%B')
        for value in secrets:
            self.assertNotIn(value, text)
        self.assertIn('"auth_transport": "askpass"', self.audit_text())

    def test_script_askpass(self):
        auth = save_mod._GitAuth('https://github.com/o/r.git', lambda: TOKEN)
        try:
            script = auth.env['GIT_ASKPASS']
            with open(script, encoding='utf-8') as handle:
                self.assertNotIn(TOKEN, handle.read())
            env = dict(os.environ, **auth.env)
            out = lambda prompt: subprocess.run([script, prompt], env=env, stdout=subprocess.PIPE,
                                                universal_newlines=True, check=True).stdout.strip()
            self.assertEqual(out("Username for 'https://github.com': "), 'x-access-token')
            self.assertEqual(out("Password for 'https://x-access-token@github.com': "), TOKEN)
            self.assertEqual(os.stat(os.path.dirname(script)).st_mode & 0o777, 0o700)
        finally:
            auth.close()
        self.assertFalse(os.path.exists(script))
        self.assertEqual(save_mod._GitAuth('/chemin/local.git', lambda: TOKEN).env, {})
        # Revue Meta AI : le jeton GitHub ne part vers aucun autre hote https.
        for url in ('https://evil.example/o/r.git', 'https://github.com.evil.example/o/r.git',
                    'https://user@evil.example/github.com/o/r.git'):
            with self.subTest(url=url):
                auth = save_mod._GitAuth(url, lambda: TOKEN)
                self.assertEqual((auth.env, auth.mode), ({}, 'none'))

    def test_jeton_connu_refuse_dans_le_message(self):
        opaque = 'opaque-reprise-token-0123'
        url = 'https://github.com/o/r.git'
        git(self.ws, 'config', 'remote.origin.url', url)
        git(self.ws, 'config', 'url.%s.insteadOf' % self.bare, url)
        self.write('a.txt', 'x\n')
        head = git(self.wt, 'rev-parse', 'HEAD')
        with self.assertRaises(save_mod.SecretRefused):
            self.save(message='voir %s' % opaque, token_provider=lambda: opaque)
        self.assertEqual((git(self.wt, 'rev-parse', 'HEAD'), self.remote()), (head, self.start))
        self.assertEqual(git(self.wt, 'diff', '--cached', '--name-only'), '')


class SaveMcpTest(SaveBase):
    def server(self, **kw):
        return reprise_gh_mcp.GhServer(
            'claude', allow_write=kw.get('allow_write', True), policy_path=self.policy, audit_path=self.audit,
            token_provider=lambda: TOKEN, token=self.token() if kw.get('token', True) else None,
            registry_path=self.registry, workspace=self.ws, repo=REPO,
            work_path=os.path.join(self.state, 'gh-work.sqlite'))

    def frames(self, server, *frames):
        out = io.BytesIO()
        reprise_gh_mcp.serve(server, io.BytesIO(b''.join(frames)), out)
        return [json.loads(x) for x in out.getvalue().splitlines() if x.strip()]

    def tools(self, server):
        return {t['name']: t for t in self.frames(server, _frame(1, 'tools/list'))[0]['result']['tools']}

    def test_exposition(self):
        tool = self.tools(self.server())['reprise_issue_save']
        self.assertEqual(sorted(tool['inputSchema']['properties']),
                         ['idempotency_key', 'message', 'number', 'require_verify'])
        self.assertEqual(tool['inputSchema']['properties']['message']['maxLength'], 200)
        self.assertNotIn('reprise_issue_save', self.tools(self.server(token=False)))
        self.assertNotIn('reprise_issue_save', self.tools(self.server(allow_write=False)))

    def test_appel_et_refus(self):
        self.write('a.txt', 'x\n')
        replies = self.frames(
            self.server(),
            _frame(2, 'tools/call', {'name': 'reprise_issue_save', 'arguments': {'message': 'm', 'perimeter': {}}}),
            _frame(3, 'tools/call', {'name': 'reprise_issue_save', 'arguments': {'message': 'x' * 201}}),
            _frame(4, 'tools/call', {'name': 'reprise_issue_save', 'arguments': {'message': 'm',
                                                                                 'idempotency_key': 'k'}}))
        self.assertIn('Argument inconnu', replies[0]['result']['content'][0]['text'])
        self.assertTrue(replies[1]['result']['isError'])
        result = json.loads(replies[2]['result']['content'][0]['text'])
        self.assertEqual((result['status'], result['files']), ('saved', ['a.txt']))
        self.write('.env', 'x\n')
        reply = self.frames(self.server(), _frame(5, 'tools/call', {
            'name': 'reprise_issue_save', 'arguments': {'message': 'm2'}}))[0]
        self.assertEqual(reply['result']['content'][0]['text'], 'Erreur : secret probable dans .env')


class BodyFake(LinkedFake):
    """Issue avec un corps (bloc reprise-perimetre) ; le corps peut changer apres la prise."""

    def __init__(self, bare, body=None, **kw):
        LinkedFake.__init__(self, bare, **kw)
        self.body = body

    def __call__(self, req, timeout=None):
        response = LinkedFake.__call__(self, req, timeout)
        if req.get_method() == 'GET' and req.full_url.endswith('/repos/o/r/issues/299'):
            payload = json.loads(response.read().decode('utf-8'))
            payload['body'] = self.body
            return _Resp(payload)
        return response


def _block(*lines):
    return 'Contexte.\n\n```reprise-perimetre\n%s\n```\nFin.\n' % '\n'.join(lines)


class PerimeterBlockTest(SaveBase):
    """Bloc reprise-perimetre lu a la prise, fige dans work_issues, applique par save."""

    def setUp(self):
        TakeBase.setUp(self)
        self.branch = 'claude/299-travail'

    def take_with(self, body):
        self.fake = BodyFake(self.bare, body=body)
        self.wt = self.take(self.fake)['workdir']
        self.start = git(self.wt, 'rev-parse', 'HEAD')

    def test_bloc_absent_perimetre_actuel(self):
        self.take_with('Pas de bloc ; mention reprise-perimetre hors code.')
        self.assertIsNone(self.store.issue(REPO, N)['perimeter_json'])
        self.write('doc.txt', 'x\n')
        self.assertEqual(self.save()['status'], 'saved')

    def test_bloc_applique_et_fige(self):
        self.take_with(_block('# code seulement', 'src/**', '!src/secret/**'))
        self.assertEqual(json.loads(self.store.issue(REPO, N)['perimeter_json']),
                         {'allowed': ['src/**'], 'prohibited': ['src/secret/**']})
        self.write('doc.txt', 'x\n')
        self.assertEqual(str(self.assert_refused(save_mod.PerimeterRefused)),
                         'fichier hors périmètre ou interdit : doc.txt')
        os.remove(os.path.join(self.wt, 'doc.txt'))
        self.write('src/secret/k.py', 'x\n')
        self.assert_refused(save_mod.PerimeterRefused)
        os.remove(os.path.join(self.wt, 'src/secret/k.py'))
        # Corps modifie apres la prise : sans effet (perimetre fige).
        self.fake.body = _block('**')
        self.write('doc.txt', 'x\n')
        self.assert_refused(save_mod.PerimeterRefused)
        os.remove(os.path.join(self.wt, 'doc.txt'))
        self.write('src/a.py', 'print(1)\n')
        self.assertEqual(self.save()['files'], ['src/a.py'])
        self.assertEqual(self.fake.count('comment'), 1)  # aucune relecture n'ecrit

    def test_interdits_implicites_toujours_appliques(self):
        # Decision operateur 20/12 : un joker global (** / .github/**) ne leve pas les interdits
        # par defaut ; seul un nommage explicite (CHANGELOG.md) les autorise. .gitmodules reste interdit.
        self.take_with(_block('**', 'CHANGELOG.md', '.github/**', '.gitmodules'))
        for name in ('.github/workflows/ci.yml', 'VERSION', '.gitmodules'):
            self.write(name, 'x\n')
            self.assert_refused(save_mod.PerimeterRefused)
            os.remove(os.path.join(self.wt, name))
        self.write('CHANGELOG.md', 'x\n')
        self.assertEqual(self.save()['files'], ['CHANGELOG.md'])

    def test_seulement_interdits(self):
        self.take_with(_block('!docs/**'))
        self.write('docs/a.md', 'x\n')
        self.assert_refused(save_mod.PerimeterRefused)
        os.remove(os.path.join(self.wt, 'docs/a.md'))
        self.write('src/a.py', 'x\n')
        self.assertEqual(self.save()['status'], 'saved')

    def test_parametre_interne_en_plus_du_bloc(self):
        self.take_with(_block('src/**', 'doc.txt'))
        self.write('doc.txt', 'x\n')
        with self.assertRaises(save_mod.PerimeterRefused):
            self.save(perimeter={'allowed': ['src/**']})
        self.assertEqual(self.remote(), self.start)

    def test_bloc_invalide_refus_a_la_prise(self):
        fake = BodyFake(self.bare, body=_block('src/**', '../hors'))
        with self.assertRaises(take_mod.PerimeterBlockRefused) as caught:
            self.take(fake)
        self.assertEqual(str(caught.exception), take_mod.PerimeterBlockRefused.message)
        self.assertEqual(fake.count('labels'), 0)
        self.assertEqual(fake.count('comment'), 0)
        self.assertEqual(self.store.issue(REPO, N)['state'], work.RELEASED)
        self.assertIn('perimetre', self.audit_text())
        # Corps corrige : la prise suivante reussit.
        fake.body = _block('src/**')
        self.assertEqual(self.take(fake)['status'], 'taken')
        self.assertIsNotNone(self.store.issue(REPO, N)['perimeter_json'])

    def test_rejeu_apres_crash_corps_ignore(self):
        fake = BodyFake(self.bare, body=_block('src/**'))
        real = work.WorkStore.finish_op

        def crash_on_success(store, actor, key, state, *args, **kw):
            if state == 'succeeded':
                raise Crash()
            return real(store, actor, key, state, *args, **kw)
        with mock.patch.object(work.WorkStore, 'finish_op', crash_on_success):
            with self.assertRaises(Crash):
                self.take(fake)
        frozen = self.store.issue(REPO, N)['perimeter_json']
        self.assertEqual(self.store.issue(REPO, N)['state'], work.TAKEN)
        fake.body = _block('../invalide')
        self.assertEqual(self.take(fake)['status'], 'taken')
        self.assertEqual(self.store.issue(REPO, N)['perimeter_json'], frozen)

    def test_perimetre_stocke_illisible(self):
        self.take_with(_block('src/**'))
        self.store.db.execute('UPDATE work_issues SET perimeter_json=? WHERE repo=? AND number=?',
                              ('{pas du json', REPO, N))
        self.write('src/a.py', 'x\n')
        self.assert_refused(save_mod.PerimeterUnreadable)


class ParsePerimeterTest(unittest.TestCase):
    def test_absent(self):
        for body in (None, '', 'texte', 'reprise-perimetre cite', '```python\nx\n```'):
            self.assertIsNone(take_mod.parse_perimeter(body))

    def test_valide(self):
        body = 'a\r\n~~~reprise-perimetre\r\n  src/**  \r\n\r\n# note\r\n! tests/*.py\r\n~~~\r\n'
        self.assertEqual(take_mod.parse_perimeter(body), {'allowed': ['src/**'], 'prohibited': ['tests/*.py']})
        self.assertEqual(take_mod.parse_perimeter(_block(*['f%d' % i for i in range(50)]))['allowed'][-1], 'f49')

    def test_invalide(self):
        cases = [_block('/etc/passwd'), _block('src/../x'), _block('..'), _block('!/abs'), _block('~/x'),
                 _block('C:/x'), _block('\\\\srv\\x'), _block('!!x'), _block('!'), _block(''), _block('# rien'),
                 _block(*['f%d' % i for i in range(51)]), '```reprise-perimetre\nsrc/**\n',
                 _block('a') + _block('b'), _block('a\tb'), _block('x' * 201)]
        for body in cases:
            with self.assertRaises(take_mod.PerimeterBlockRefused, msg=repr(body)):
                take_mod.parse_perimeter(body)


class MultiIssueSaveTest(SaveBase):
    """#774 : plusieurs issues actives pour un meme acteur, ciblees par number."""

    def _add_second_issue(self, number=300, actor='claude', branch='claude/300-autre'):
        wt2 = os.path.join(self.ws, take_mod.ISSUES_DIR, str(number))
        git(self.ws, 'worktree', 'add', '-q', '-b', branch, wt2, 'origin/dev')
        git(self.ws, 'push', '-q', 'origin', 'refs/heads/%s:refs/heads/%s' % (branch, branch))
        wt2 = os.path.realpath(wt2)
        take_mod.pin_worktree(wt2)
        head = git(wt2, 'rev-parse', 'HEAD')
        self.store.claim(REPO, number, actor, actor)
        self.store.advance(REPO, number, actor, work.TAKEN, branch=branch, worktree=wt2,
                           base_sha=head, head_sha=head)
        return wt2, head

    def test_deux_issues_actives_number_requis_et_cible(self):
        self._add_second_issue(300)
        with self.assertRaises(save_mod.SeveralIssuesTaken) as caught:
            self.save('sans numero')
        self.assertIn('plusieurs issues prises', str(caught.exception))
        self.assertIn('#299', str(caught.exception))
        self.assertIn('#300', str(caught.exception))
        self.assertIn('claude/299-travail', str(caught.exception))
        self.assertIn('claude/300-autre', str(caught.exception))

        self.write('src/a.py', 'print(299)\n')
        result = self.save('cible 299', number=N)
        self.assertEqual((result['status'], result['files']), ('saved', ['src/a.py']))
        self.assertEqual(self.store.issue(REPO, 300)['state'], work.TAKEN)

    def test_wrong_actor_et_number_invalide(self):
        self._add_second_issue(300, actor='codex', branch='codex/300-autre')
        with self.assertRaises(work.NotOwner):
            self.save('vol', number=300)
        for bad in (True, 0, -1, '299'):
            with self.subTest(bad=bad), self.assertRaises(work.WorkError):
                self.save('bad', number=bad)

    def test_rejeu_save_avant_active_issue_et_message_finish_pending(self):
        self.write('src/a.py', 'print(1)\n')
        first = self.save('rejeu 299', idempotency_key='k-774-replay', number=N)
        self.assertEqual(first['status'], 'saved')
        self._add_second_issue(300)
        # Rejeu avec number=None malgre deux issues actives.
        replay_two = self.save('rejeu 299', idempotency_key='k-774-replay')
        self.assertEqual(replay_two, first)
        # Rejeu apres liberation de #299.
        self.store.release(REPO, N)
        replay_released = self.save('rejeu 299', idempotency_key='k-774-replay', number=N)
        self.assertEqual(replay_released, first)

        # FINISH_PENDING avec number=300 : message explicite vers reprise_issue_finish.
        self.store.advance(REPO, 300, 'claude', work.FINISH_PENDING)
        with self.assertRaises(work.WorkError) as caught:
            save_mod.active_issue(self.store, 'claude', REPO, number=300)
        self.assertNotIsInstance(caught.exception, save_mod.NoIssueTaken)
        self.assertIn('reprise_issue_finish', str(caught.exception))

    def test_plafond_number_claim_pending_doublon_casse_et_replay_casse(self):
        with self.assertRaises(work.WorkError):
            save_mod.check_number(2 ** 63)
        self.write('src/a.py', 'print(42)\n')
        first = self.save('casse replay', idempotency_key='k-casse', number=N)
        self.assertEqual(self.save('casse replay', idempotency_key='k-casse', repo='O/R', number=N), first)

        self.store.claim(REPO, 301, 'claude', 'claude')
        with self.assertRaises(work.WorkError) as caught:
            save_mod.active_issue(self.store, 'claude', REPO, number=301)
        self.assertIn('Prise déjà en cours', str(caught.exception))

        # Doublon de casse sur repo : selectionne la ligne de l'acteur de facon deterministe.
        self.store.claim('O/R', 302, 'codex', 'codex')
        self.store.advance('O/R', 302, 'codex', work.TAKEN, branch='codex/302-x', worktree=self.wt)
        self.store.claim('o/r', 302, 'claude', 'claude')
        self.store.advance('o/r', 302, 'claude', work.TAKEN, branch='claude/302-y', worktree=self.wt)
        found = save_mod.active_issue(self.store, 'claude', 'O/R', number=302)
        self.assertEqual((found['actor'], found['repo']), ('claude', 'o/r'))


if __name__ == '__main__':
    unittest.main()
