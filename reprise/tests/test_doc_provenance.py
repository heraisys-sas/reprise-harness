"""#336 : audit de provenance des .md (dépôt Git temporaire, aucun réseau)."""
import datetime as dt
import json
import os
from pathlib import Path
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
        self.assertIn(('docs/POLICY.md', 2), located)
        self.assertNotIn(('docs/POLICY.md', 1), located)
        self.assertNotIn(('docs/RULES.md', 2), located)  # « doit relire le plan » : technique.
        self.assertIn(('docs/RULES.md', 2), {(row['fichier'], row['ligne']) for row in full['queue']})
        self.assertGreater(full['queue_count'], queue['queue_count'])
        with self.assertRaises(ValueError):
            dp.queue([], {}, scope='oops')

    def test_module_entry_point_prints_json(self):
        script = Path(dp.__file__)
        env = dict(os.environ, AGENT_RESUME_STATE=str(self.state))
        out = subprocess.run([sys.executable, str(script), '--json', '--scope', 'all', str(self.repo)],
                             capture_output=True, text=True, env=env, check=True)
        payload = json.loads(out.stdout)
        self.assertEqual(payload['scope'], 'all')
        self.assertEqual(payload['queue_count'], 5)
        default = subprocess.run([sys.executable, str(script), '--json'], capture_output=True, text=True,
                                 env=env, check=True, cwd=str(self.repo))
        self.assertEqual(json.loads(default.stdout)['status'], 'ok')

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


if __name__ == '__main__':
    unittest.main()
