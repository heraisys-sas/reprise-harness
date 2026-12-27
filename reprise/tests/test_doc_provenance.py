"""#336 : audit de provenance des .md (dépôt Git temporaire, aucun réseau)."""
import datetime as dt
import json
import shutil
import os
from pathlib import Path
import re
import stat
import subprocess
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import doc_provenance as dp

ENV = {'GIT_AUTHOR_NAME': 't', 'GIT_AUTHOR_EMAIL': 't@example.invalid',
       'GIT_COMMITTER_NAME': 't', 'GIT_COMMITTER_EMAIL': 't@example.invalid',
       'GIT_CONFIG_NOSYSTEM': '1', 'HOME': ''}


class DocProvenanceTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name) / 'repo'
        self.state = Path(self.temp.name) / 'state'
        self.repo.mkdir()
        self.git('init', '-q')
        self.write('docs/RULES.md', '\n'.join([
            '# Règles',
            'Le coordinateur doit relire le plan.',
            'Ne jamais pousser sur main (décision opérateur 01/12, #335).',
            "Les agents doivent tester (choix d'agent, à valider).",
            "L'opérateur a dit le 24/10 : « pas de merge sans CI ». Il faut toujours attendre la CI.",
            'You MUST keep receipts.',
            'Voir la décision dans #335 : jamais de repli payant.',
            'You must not shout.',
            '```',
            'git push # ne doit jamais être lancé ici',
            '```',
            'La commande `interdit` est un exemple.',
            '| Règle | Portée |',
            '|---|---|',
            '| Le socket doit répondre | tous |',
            'Le coordinateur doit relire le plan.',
            "Il est interdit de committer (choix d'agent, rejeté par l'opérateur 30/11).",
            '']))
        self.write('archive/OLD.md', 'Il doit être ignoré.\n')
        self.write('experiments/x/results/R.md', 'Il doit être ignoré.\n')
        self.write('CHANGELOG.md', 'Il doit être ignoré.\n')
        self.write('tests/fixtures/F.md', 'Il doit être ignoré.\n')
        self.write('notes.txt', 'Il doit être ignoré.\n')
        self.commit('2026-10-01T12:00:00+02:00')

    def git(self, *args, date=None):
        env = dict(os.environ, **ENV)
        if date:
            env['GIT_COMMITTER_DATE'] = env['GIT_AUTHOR_DATE'] = date
        return subprocess.run(['git', '-C', str(self.repo), *args], check=True, capture_output=True, text=True, env=env)

    def write(self, relative, content):
        path = self.repo / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding='utf-8')

    def commit(self, date):
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'docs', date=date)

    def items(self):
        return {item['ligne']: item for item in dp.scan(self.repo)[1]}

    def test_classification_exclusions_and_code(self):
        top, found = dp.scan(self.repo)
        self.assertEqual({item['fichier'] for item in found}, {'docs/RULES.md'})
        by_line = {item['ligne']: item['classe'] for item in found}
        self.assertEqual(by_line, {
            2: 'non sourcé', 3: 'sourcé', 4: "choix d'agent", 5: 'sourcé', 6: 'non sourcé',
            7: 'sourcé', 15: 'non sourcé', 16: 'non sourcé', 17: 'sourcé'})
        # Prose anglaise en minuscules, bloc de code et code en ligne : ignorés.
        self.assertNotIn(8, by_line)
        self.assertNotIn(10, by_line)
        self.assertNotIn(12, by_line)

    def test_stable_fields_dates_and_ids(self):
        items = self.items()
        first = items[2]
        self.assertEqual(set(first), {'fichier', 'ligne', 'texte', 'classe', 'perimetre', 'date_commit', 'id'})
        self.assertEqual(first['date_commit'], '2026-10-01')
        # Même phrase deux fois dans un fichier : identifiants distincts.
        self.assertNotEqual(items[2]['id'], items[16]['id'])
        # L'identifiant suit le texte, pas le numéro de ligne.
        content = (self.repo / 'docs/RULES.md').read_text(encoding='utf-8')
        self.write('docs/RULES.md', '\n\nIntro.\n' + content)
        self.commit('2026-10-05T09:00:00+00:00')
        moved = {item['ligne']: item for item in dp.scan(self.repo)[1]}
        self.assertEqual(moved[5]['id'], first['id'])
        self.assertEqual(moved[5]['date_commit'], '2026-10-01')

    def test_uncommitted_line_has_no_date(self):
        with (self.repo / 'docs/RULES.md').open('a', encoding='utf-8') as sink:
            sink.write('Tout agent doit signer.\n')
        new = [item for item in dp.scan(self.repo)[1] if item['texte'].startswith('Tout agent')]
        self.assertEqual(len(new), 1)
        self.assertIsNone(new[0]['date_commit'])

    def test_path_restricts_scan(self):
        self.write('other/OTHER.md', 'Il doit être vu.\n')
        self.commit('2026-10-02T12:00:00+00:00')
        _, found = dp.scan(self.repo / 'other')
        self.assertEqual({item['fichier'] for item in found}, {'other/OTHER.md'})
        _, found = dp.scan(self.repo / 'other' / 'OTHER.md')
        self.assertEqual(len(found), 1)
        with self.assertRaises(ValueError):
            dp.repository(Path(self.temp.name))

    def test_queue_and_decisions_registry(self):
        now = dt.datetime(2026, 12, 1, 12, tzinfo=dt.timezone.utc)
        result = dp.audit([str(self.repo)], self.state, now, scope='all')
        self.assertEqual(result['status'], 'ok')
        self.assertEqual(result['counts'], {'sourcé': 4, 'non sourcé': 4, "choix d'agent": 1})
        ids = [row['id'] for row in result['queue']]
        self.assertEqual(len(ids), 5)
        self.assertTrue(all(row['type'] == 'sans_source' for row in result['queue']))
        mine, other, later = ids[0], ids[1], ids[2]
        self.assertEqual(dp.decide([str(self.repo)], self.state, mine, 'mine', now=now, today=dt.date(2026, 12, 1))['status'], 'ok')
        dp.decide([str(self.repo)], self.state, other, 'not_mine', note='ancien choix', now=now)
        dp.decide([str(self.repo)], self.state, later, 'later', now=now)
        registry = self.state / dp.REGISTRY_NAME
        self.assertEqual(stat.S_IMODE(registry.stat().st_mode), 0o600)
        stored = json.loads(registry.read_text(encoding='utf-8'))['decisions']
        self.assertEqual(stored[other]['note'], 'ancien choix')
        self.assertEqual(stored[mine]['decision'], 'mine')
        remaining = [row['id'] for row in dp.audit([str(self.repo)], self.state, now, scope='all')['queue']]
        self.assertEqual(remaining, ids[3:])
        # « Plus tard » masque 7 jours, puis l'élément revient.
        back = [row['id'] for row in dp.audit([str(self.repo)], self.state, now + dt.timedelta(days=7), scope='all')['queue']]
        self.assertIn(later, back)
        self.assertNotIn(mine, back)
        self.assertEqual(dp.decide([str(self.repo)], self.state, 'absent', 'mine')['status'], 'not_found')
        self.assertEqual(dp.decide([str(self.repo)], self.state, mine, 'oops')['status'], 'invalid_request')
        self.assertEqual(dp.decide([str(self.repo)], None, mine, 'mine')['status'], 'state_unavailable')

    def test_diff_is_proposed_not_applied_and_keeps_id(self):
        items = self.items()
        before = (self.repo / 'docs/RULES.md').read_text(encoding='utf-8')
        result = dp.decide([str(self.repo)], self.state, items[2]['id'], 'mine', today=dt.date(2026, 12, 1))
        self.assertIn('+Le coordinateur doit relire le plan. (décision opérateur 01/12/2026)', result['diff'])
        self.assertIn('-Le coordinateur doit relire le plan.', result['diff'])
        self.assertEqual((self.repo / 'docs/RULES.md').read_text(encoding='utf-8'), before)
        # L'opérateur applique le diff : même id, désormais sourcé.
        check = subprocess.run(['git', '-C', str(self.repo), 'apply', '-'], input=result['diff'], text=True, capture_output=True)
        self.assertEqual(check.returncode, 0, check.stderr)
        after = self.items()
        self.assertEqual(after[2]['id'], items[2]['id'])
        self.assertEqual(after[2]['classe'], 'sourcé')
        # « Ce n'est pas ma règle » remplace la marque « à valider ».
        rejected = dp.decide([str(self.repo)], self.state, items[4]['id'], 'not_mine', today=dt.date(2026, 12, 1))
        self.assertIn("+Les agents doivent tester (choix d'agent, rejeté par l'opérateur 01/12).", rejected['diff'])
        # Ligne de tableau : marque avant la dernière barre.
        table = dp.decide([str(self.repo)], self.state, items[15]['id'], 'mine', today=dt.date(2026, 12, 1))
        self.assertIn('+| Le socket doit répondre | tous (décision opérateur 01/12/2026) |', table['diff'])
        self.assertEqual(dp.decide([str(self.repo)], self.state, items[6]['id'], 'later')['diff'], '')

    def test_queue_scope_keeps_instructions_and_policy_only(self):
        self.assertTrue(dp.instructions_file('AGENTS.md'))
        self.assertTrue(dp.instructions_file('harness/AGENTS-dsh.md'))
        self.assertTrue(dp.instructions_file('docs/templates/ASI1-ORCHESTRATOR.template.md'))
        self.assertFalse(dp.instructions_file('docs/contracts/AGENTS-NOTES.txt'))
        self.assertEqual(dp.perimeter('docs/C.md', 'Le daemon doit fermer le socket.'), 'technique')
        for line in ('Aucun repli payant ne doit être automatique.', 'Ne jamais push sur main.',
                     'Le quota doit être relu.', 'Jamais de PCC sans accord.', 'Siri doit rester local.',
                     'Le routage doit rester figé.', 'Un secret ne doit jamais être committé.',
                     'La sandbox doit refuser le réseau.', 'Les données privées restent locales : jamais distant.',
                     'Jamais auto-route vers une route facturée.', 'Pas de merge sans CI : toujours attendre.'):
            self.assertEqual(dp.perimeter('docs/C.md', line), 'politique', line)
        self.assertEqual(dp.perimeter('AGENTS.md', 'Le daemon doit fermer le socket.'), 'instructions')
        self.write('AGENTS.md', 'Le daemon doit fermer le socket.\n')
        self.write('docs/POLICY.md', 'Le daemon doit fermer le socket.\nAucun repli payant ne doit être automatique.\n')
        self.commit('2026-10-03T12:00:00+00:00')
        now = dt.datetime(2026, 12, 1, 12, tzinfo=dt.timezone.utc)
        queue = dp.audit([str(self.repo)], self.state, now)
        full = dp.audit([str(self.repo)], self.state, now, scope='all')
        self.assertEqual(queue['scope'], 'queue')
        self.assertEqual(queue['counts'], full['counts'])
        self.assertEqual(len(queue['items']), len(full['items']))
        located = {(row['fichier'], row['ligne']) for row in queue['queue']}
        self.assertIn(('AGENTS.md', 1), located)
        # V1.1 : la politique sans source quitte la file pour un thème.
        self.assertNotIn(('docs/POLICY.md', 2), located)
        themed = {(row['fichier'], row['ligne']): group['id'] for group in queue['themes'] for row in group['items']}
        self.assertEqual(themed[('docs/POLICY.md', 2)], 'quotas')
        self.assertIn(('docs/POLICY.md', 2), {(row['fichier'], row['ligne']) for row in full['queue']})
        self.assertNotIn(('docs/POLICY.md', 1), located)
        self.assertNotIn(('docs/RULES.md', 2), located)  # « doit relire le plan » : technique.
        self.assertIn(('docs/RULES.md', 2), {(row['fichier'], row['ligne']) for row in full['queue']})
        self.assertGreater(full['queue_count'], queue['queue_count'])
        with self.assertRaises(ValueError):
            dp.queue([], {}, scope='oops')

    def test_module_entry_point_prints_json(self):
        script = Path(dp.__file__)
        env = dict(os.environ, REPRISE_STATE=str(self.state))
        out = subprocess.run([sys.executable, str(script), '--json', '--scope', 'all', str(self.repo)],
                             capture_output=True, text=True, env=env, check=True)
        payload = json.loads(out.stdout)
        self.assertEqual(payload['scope'], 'all')
        self.assertEqual(payload['queue_count'], 5)
        # Sans chemin : le dépôt qui contient le script. Une copie dans le dépôt de test, car le code
        # testé peut être une copie sans .git (reprise_verify).
        (self.repo / 'reprise').mkdir()
        copy = shutil.copy(script, self.repo / 'reprise')
        default = subprocess.run([sys.executable, copy, '--json'], capture_output=True, text=True,
                                 env=dict(env, PYTHONPATH=str(script.parent)), check=True, cwd=self.temp.name)
        default = json.loads(default.stdout)
        self.assertEqual((default['status'], default['repositories']), ('ok', [str(self.repo.resolve())]))

    def test_cli_json_shape(self):
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            self.assertEqual(dp.main(Path(self.temp.name), self.state, ['doc-provenance', '--json', '--scope', 'all', '--path', str(self.repo)]), 0)
        payload = json.loads(out.getvalue())
        self.assertIsInstance(payload, dict)
        self.assertEqual(payload['queue_count'], len(payload['queue']))
        self.assertEqual(len(payload['items']), payload['total'])
        self.assertIn('sourcé', {item['classe'] for item in payload['items']})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            dp.main(Path(self.temp.name), self.state, ['doc-provenance', '--scope', 'all', '--path', str(self.repo)])
        self.assertIn('À trancher (all) : 5', out.getvalue())
        missing = dp.audit([self.temp.name], self.state)
        self.assertEqual(missing['status'], 'no_repository')


REAL_REGISTRY = Path(__file__).resolve().parents[2] / dp.DECISIONS_FILE
TBC = 'citation à confirmer'


class OperatorDecisionsRegistryTests(unittest.TestCase):
    """docs/decisions/OPERATOR-DECISIONS.md : forme, citations et tableau."""

    def setUp(self):
        self.content = REAL_REGISTRY.read_text(encoding='utf-8')
        self.decisions = dp.parse_operator_decisions(self.content)

    def test_required_fields_unique_ids_and_table(self):
        ids = [entry['id'] for entry in self.decisions]
        self.assertEqual(len(ids), len(set(ids)))
        self.assertGreaterEqual(len(ids), 10)
        for entry in self.decisions:
            for key in ('id', 'subject', 'quote', 'recorded_text', 'keywords', 'detection'):
                self.assertIn(key, entry, entry['id'])
            self.assertTrue(entry.get('url') or entry.get('source'), entry['id'])
            if entry['quote'] != TBC:
                self.assertIn('issuecomment-', entry['quote_url'])
        table = {line.split('|')[1].strip() for line in self.content.splitlines() if line.startswith('| D')}
        self.assertEqual(table, set(ids))

    def test_expected_decisions_are_registered(self):
        subjects = ' '.join(entry['subject'] for entry in self.decisions).lower()
        for word in ('included', 'dsh et autoclaw', 'ironclaw', 'morph', 'pcc', 'mémoire', 'pilote apple',
                     'python système', 'main'):
            self.assertIn(word, subjects)
        verbatim = {entry['id']: entry['quote'] for entry in self.decisions if entry['quote'] != TBC}
        self.assertIn('pcc sans interaction humaine', verbatim['D06'])
        self.assertEqual(verbatim['D01'], 'les routes payantes nommées par un harness sont autorisées')

    def test_registry_file_is_not_audited(self):
        self.assertTrue(dp.excluded(dp.DECISIONS_FILE))
        with self.assertRaises(ValueError):
            dp.parse_operator_decisions('# sans bloc')


def _rule(subject, polarity, neutral=(), contrary=()):
    return {'id': 'X', '_detection': {'subject': [[re.compile(t, re.I) for t in group] for group in subject],
                                      'neutral': [re.compile(t, re.I) for t in neutral],
                                      'contrary': [re.compile(t, re.I) for t in contrary], 'polarity': polarity}}


class ContradictionHeuristicTests(unittest.TestCase):
    def test_permits_needs_subject_and_opposition_unless_neutral(self):
        rule = _rule([['repli', 'automati'], ['payant', 'plan']], 'permits', neutral=["à l['’]usage"])
        self.assertTrue(dp.contradicts('Aucun repli payant implicite.', rule))
        self.assertFalse(dp.contradicts("Aucun repli payant à l'usage implicite.", rule))
        self.assertFalse(dp.contradicts('Le repli payant reste possible.', rule))  # aucune opposition
        self.assertFalse(dp.contradicts('Aucun repli implicite.', rule))  # sujet incomplet

    def test_forbids_needs_permission_without_opposition(self):
        rule = _rule([['ironclaw'], ['automati']], 'forbids')
        self.assertTrue(dp.contradicts('IronClaw peut être élu automatiquement.', rule))
        self.assertFalse(dp.contradicts('IronClaw ne peut jamais être élu automatiquement.', rule))

    def test_contrary_wins_and_classifies_uses_it_alone(self):
        rule = _rule([['dsh']], 'classifies', neutral=['dsh'], contrary=[r'auto_route\s*=\s*False'])
        self.assertTrue(dp.contradicts('dsh : auto_route=False.', rule))
        self.assertFalse(dp.contradicts('dsh ne doit jamais être élu.', rule))

    def test_clauses_isolate_table_cells_and_sentences(self):
        rule = _rule([['repli'], ['payant']], 'permits')
        self.assertFalse(dp.contradicts('| Repli | payant | jamais vu |', rule))
        self.assertTrue(dp.contradicts('Contexte. Jamais de repli payant.', rule))

    def test_theme_priority(self):
        self.assertEqual(dp.theme_of('Piste à valider : jamais de secret.'), 'pistes')
        self.assertEqual(dp.theme_of('Un secret ne doit jamais être committé.'), 'secrets')
        self.assertEqual(dp.theme_of('Ne jamais push sur main.'), 'git')
        self.assertEqual(dp.theme_of('Le reçu doit rester verbatim.'), 'receipts')
        self.assertEqual(dp.theme_of('Le quota doit être relu.'), 'quotas')
        self.assertEqual(dp.theme_of('La sandbox doit refuser le réseau.'), 'sandbox')
        self.assertEqual(dp.theme_of('Le connecteur doit être installé.'), 'install')
        self.assertEqual(dp.theme_of('Toujours.'), 'other')


class VousDepotAndThemesTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.repo = Path(self.temp.name) / 'repo'
        self.state = Path(self.temp.name) / 'state'
        self.repo.mkdir()
        self.git('init', '-q')
        self.write(dp.DECISIONS_FILE, REAL_REGISTRY.read_text(encoding='utf-8'))
        self.write('docs/A.md', '\n'.join([
            '# A',
            'Aucun repli payant implicite ne doit avoir lieu.',
            "Aucun repli payant à l'usage implicite ne doit avoir lieu.",
            'Un secret ne doit jamais être committé.',
            'Le quota doit être relu.',
            '']))
        self.write('docs/B.md', 'Un jeton privé ne doit jamais être journalisé.\n')
        self.git('add', '-A')
        self.git('commit', '-q', '-m', 'docs', date='2026-10-01T12:00:00+00:00')
        self.now = dt.datetime(2026, 12, 1, 12, tzinfo=dt.timezone.utc)

    git = DocProvenanceTests.git
    write = DocProvenanceTests.write

    def audit(self, now=None):
        return dp.audit([str(self.repo)], self.state, now or self.now)

    def apply_check(self, diff):
        return subprocess.run(['git', '-C', str(self.repo), 'apply', '--check', '-'], input=diff, text=True,
                              capture_output=True)

    def test_contradiction_row_counts_and_keep_decision_diff(self):
        result = self.audit()
        rows = [row for row in result['queue'] if row['type'] == 'vous_depot']
        self.assertEqual([(row['fichier'], row['ligne']) for row in rows], [('docs/A.md', 2)])
        decision = rows[0]['decisions'][0]
        self.assertEqual(decision['id'], 'D02')
        self.assertIn('issuecomment-', decision['url'])
        self.assertNotIn('_detection', decision)
        themed = {row['ligne'] for group in result['themes'] for row in group['items'] if row['fichier'] == 'docs/A.md'}
        self.assertNotIn(2, themed)  # Une contradiction ne rejoint aucun thème.
        self.assertEqual(result['to_decide_count'], 1 + len(result['themes']))
        out = dp.decide([str(self.repo)], self.state, rows[0]['id'], 'keep_decision', today=dt.date(2026, 12, 1))
        self.assertEqual(out['status'], 'ok')
        self.assertIn('(décision opérateur D02, 30/11/2026, #310 : ce passage la contredit, à corriger)', out['diff'])
        self.assertEqual(self.apply_check(out['diff']).returncode, 0)
        self.assertNotIn(rows[0]['id'], [row['id'] for row in self.audit()['queue']])
        subprocess.run(['git', '-C', str(self.repo), 'apply', '-'], input=out['diff'], text=True, check=True)
        after = {item['ligne']: item for item in dp.scan(self.repo)[1] if item['fichier'] == 'docs/A.md'}
        self.assertEqual(after[2]['id'], rows[0]['id'])
        self.assertEqual(after[2]['classe'], 'sourcé')

    def test_keep_repo_notes_gap_without_diff_and_later_hides(self):
        row = next(row for row in self.audit()['queue'] if row['type'] == 'vous_depot')
        out = dp.decide([str(self.repo)], self.state, row['id'], 'keep_repo')
        self.assertEqual((out['status'], out['diff']), ('ok', ''))
        stored = json.loads((self.state / dp.REGISTRY_NAME).read_text(encoding='utf-8'))['decisions'][row['id']]
        self.assertEqual(stored['note'], 'Écart conservé avec D02')
        plain = next(item for item in dp.scan(self.repo)[1] if item['ligne'] == 4)
        refused = dp.decide([str(self.repo)], self.state, plain['id'], 'keep_decision')
        self.assertEqual(refused['status'], 'invalid_request')

    def test_confirm_theme_one_diff_then_new_line_reopens(self):
        groups = {group['id']: group for group in self.audit()['themes']}
        self.assertEqual(groups['secrets']['count'], 2)
        self.assertEqual(groups['secrets']['label'], 'Secrets et confidentialité')
        out = dp.decide_theme([str(self.repo)], self.state, 'secrets', today=dt.date(2026, 12, 1), now=self.now)
        self.assertEqual((out['status'], out['count']), ('ok', 2))
        self.assertIn('a/docs/A.md', out['diff'])
        self.assertIn('a/docs/B.md', out['diff'])
        self.assertEqual(out['diff'].count('(décision opérateur 01/12/2026, principe confirmé : Secrets et confidentialité)'), 2)
        self.assertEqual(self.apply_check(out['diff']).returncode, 0, self.apply_check(out['diff']).stderr)
        self.assertNotIn('secrets', {group['id'] for group in self.audit()['themes']})
        stored = json.loads((self.state / dp.REGISTRY_NAME).read_text(encoding='utf-8'))['decisions']
        self.assertEqual(len(stored['theme:secrets']['ids']), 2)
        # Un nouvel énoncé du thème le rouvre avec ce seul énoncé.
        with open(self.repo / 'docs/B.md', 'a', encoding='utf-8') as sink:
            sink.write('Une clé privée doit toujours rester chiffrée.\n')
        reopened = {group['id']: group for group in self.audit()['themes']}
        self.assertEqual(reopened['secrets']['count'], 1)
        self.assertEqual(dp.decide_theme([str(self.repo)], self.state, 'oops')['status'], 'invalid_request')
        self.assertEqual(dp.decide_theme([str(self.repo)], None, 'secrets')['status'], 'state_unavailable')

    def test_cli_theme_decision(self):
        import contextlib, io
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            dp.main(Path(self.temp.name), self.state, ['doc-provenance-decide', '--theme', 'quotas',
                                                       '--decision', 'confirm_theme', '--path', str(self.repo)])
        self.assertEqual(json.loads(out.getvalue())['status'], 'ok')
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            dp.main(Path(self.temp.name), self.state, ['doc-provenance-decide', '--theme', 'git',
                                                       '--decision', 'mine', '--path', str(self.repo)])
        self.assertEqual(json.loads(out.getvalue())['status'], 'invalid_request')


class SubmitDiffTests(unittest.TestCase):
    """#597 : doc-provenance-submit (garde présence #438, worktree isolé, git apply --check, push, PR)."""

    def _make_repo(self):
        base = Path(tempfile.mkdtemp(prefix='rh-597-test-'))
        self.addCleanup(shutil.rmtree, base, True)
        origin = base / 'origin.git'
        work = base / 'work'
        state = base / 'state'
        state.mkdir()
        subprocess.run(['git', 'init', '--bare', '-b', 'dev', str(origin)], check=True, capture_output=True)
        subprocess.run(['git', 'clone', str(origin), str(work)], check=True, capture_output=True)
        subprocess.run(['git', '-C', str(work), 'config', 'user.email', 'test@example.invalid'], check=True)
        subprocess.run(['git', '-C', str(work), 'config', 'user.name', 'Test'], check=True)
        (work / 'AGENTS.md').write_text('# Regles\n\nToujours tester avant de pousser.\n', encoding='utf-8')
        subprocess.run(['git', '-C', str(work), 'add', 'AGENTS.md'], check=True)
        subprocess.run(['git', '-C', str(work), 'commit', '-m', 'init'], check=True, capture_output=True)
        subprocess.run(['git', '-C', str(work), 'push', '-u', 'origin', 'HEAD:dev'], check=True, capture_output=True)
        _, items = dp.scan(work)
        return work, origin, state, items[0]['id']

    def test_presence_refused_writes_nothing(self):
        work, origin, state, ident = self._make_repo()
        def refuse(sha, reason):
            raise ValueError('cancelled')
        res = dp.submit_diff([work], state, ident, 'mine', base='dev', confirm_fn=refuse)
        self.assertEqual(res['status'], 'presence_refused')
        heads = subprocess.run(['git', '-C', str(origin), 'branch'], capture_output=True, text=True).stdout
        self.assertNotIn('lead/provenance-', heads)

    def test_no_diff_for_later(self):
        work, _, state, ident = self._make_repo()
        res = dp.submit_diff([work], state, ident, 'later', base='dev', confirm_fn=lambda s, r: True)
        self.assertEqual(res['status'], 'no_diff')

    def test_submit_applies_pushes_and_opens_pr(self):
        work, origin, state, ident = self._make_repo()
        seen = {}
        def fake_confirm(sha, reason):
            seen['sha'] = sha
            return True
        def fake_pull(head, base, title, body):
            seen['pull'] = (head, base, title, body)
            return {'html_url': 'https://github.com/o/r/pull/999'}
        res = dp.submit_diff([work], state, ident, 'mine', base='dev',
                             confirm_fn=fake_confirm, pull_fn=fake_pull,
                             today=dt.date(2026, 12, 20))
        self.assertEqual(res['status'], 'ok')
        self.assertEqual(res['pr_url'], 'https://github.com/o/r/pull/999')
        self.assertTrue(res['branch'].startswith('lead/provenance-'))
        self.assertEqual(seen['pull'][0], res['branch'])
        self.assertEqual(seen['pull'][1], 'dev')
        self.assertIn('docs: provenance mine (2026-12-20)', seen['pull'][2])
        self.assertEqual(seen['sha'], res['diff_sha256'])
        heads = subprocess.run(['git', '-C', str(origin), 'branch'], capture_output=True, text=True).stdout
        self.assertIn(res['branch'], heads)


if __name__ == '__main__':
    unittest.main()
