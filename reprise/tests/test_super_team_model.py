"""#653 lot 2 : espaces, rôles, vérifieurs, manifeste, couloirs et gabarits multi-domaines."""
import ast
import copy
import hashlib
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SOURCE))
import package_helpers
import project_registry
import project_workflow as pw
import super_team_model as stm


def space(**over):
    return dict({'name': 'design', 'kind': 'folder', 'path_or_uri': '/nonexistent/design'}, **over)


class SpaceTests(unittest.TestCase):
    def test_valid_spaces_without_filesystem_access(self):
        with patch('os.lstat', side_effect=AssertionError), patch('os.stat', side_effect=AssertionError), \
                patch('os.open', side_effect=AssertionError):
            for kind in ('git', 'folder'):
                self.assertEqual(stm.validate_space(space(kind=kind)),
                                 space(kind=kind, encrypted=False))
            external = space(kind='external', path_or_uri='https://drive.example.invalid/f?id=1', encrypted=True)
            self.assertEqual(stm.validate_space(external), external)
            stm.validate_space(space(kind='external', path_or_uri='notion://workspace/page'))

    def test_refused_local_paths(self):
        for kind in ('git', 'folder'):
            for path in ('', '  ', 'relative/x', './x', '~/x', '/a/../b', '/a/..', '/a\0b', None, 3):
                with self.subTest(kind=kind, path=path), self.assertRaises(ValueError):
                    stm.validate_space(space(kind=kind, path_or_uri=path))

    def test_refused_uris_never_echo_credentials(self):
        secret = 'hunter2value'
        for uri in ('https://user:%s@host/x' % secret, 'https://%s@host/x' % secret, 'https://@host/x',
                    'https://host/x?access_token=' + secret, 'https://host/x?API_KEY=' + secret,
                    'https://host/x#access_token=' + secret, 'https://host/x#access_token=%s?x=1' % secret,
'https://host/x?X-Amz-Signature=' + secret,
                    'host/x', '//host/x', 'https:///x', 'file:///etc/passwd', 'https://ho st/x',
                    'https://host/\n' + secret, 'http://[' + secret):
            with self.subTest(uri=uri), self.assertRaises(ValueError) as caught:
                stm.validate_space(space(kind='external', path_or_uri=uri))
            self.assertNotIn(secret, str(caught.exception))

    def test_refused_shape(self):
        for bad in (space(kind='svn'), space(kind=['git']), space(name='A B'), space(encrypted=1),
                    space(extra=1), {'name': 'x', 'kind': 'git'}, None, []):
            with self.assertRaises(ValueError, msg=bad):
                stm.validate_space(bad)


class RoleTests(unittest.TestCase):
    def test_open_roles_on_closed_profiles(self):
        for profile in stm.RIGHT_PROFILES:
            role = {'id': 'coloriste', 'name': 'Coloriste', 'right_profile': profile}
            self.assertEqual(stm.validate_role(role), role)
        full = dict(role, description='Harmonies', domain='creation_graphique')
        self.assertEqual(stm.validate_role(full), full)

    def test_refused(self):
        good = {'id': 'juriste', 'name': 'Juriste', 'right_profile': 'read_only'}
        for change in ({'right_profile': 'admin'}, {'right_profile': None}, {'right_profile': ['read_only']},
                       {'id': 'Juriste'}, {'id': 'a b'}, {'id': 'x\n'}, {'id': 3}, {'name': ''}, {'name': None},
                       {'rights': 'all'}):
            with self.assertRaises(ValueError, msg=change):
                stm.validate_role(dict(good, **change))
        for key in good:
            with self.assertRaises(ValueError):
                stm.validate_role({k: v for k, v in good.items() if k != key})


class VerifierTests(unittest.TestCase):
    def test_valid_kinds(self):
        for spec in ({'id': 't', 'kind': 'argv', 'argv': ['python3', '-V'], 'cwd': 'sub/dir', 'timeout_s': 1},
                     {'id': 't', 'kind': 'builtin', 'builtin': 'contraste_wcag', 'timeout_s': 7200},
                     {'id': 't', 'kind': 'none', 'reason': 'jugement humain'}):
            self.assertEqual(stm.validate_verifier(spec), spec)

    def test_refused(self):
        argv = {'id': 't', 'kind': 'argv', 'argv': ['x']}
        bad = [dict(argv, argv=value) for value in ('rm -rf /', ('x',), [], [''], ['x', 1], ['a\0b'], True, None)]
        bad += [dict(argv, cwd=value) for value in ('/abs', '..', 'a/../b', '~/x', 'a\0', '', 3)]
        bad += [dict(argv, timeout_s=value) for value in (0, 7201, -1, True, 1.5, '10', None)]
        bad += [dict(argv, builtin='x'), dict(argv, reason='x'), dict(argv, kind='shell'), dict(argv, kind=['argv']),
                {'id': 't', 'kind': 'argv'}, {'id': 't', 'kind': 'builtin', 'builtin': ''},
                {'id': 't', 'kind': 'none'}, {'id': 't', 'kind': 'none', 'reason': '  '},
                {'id': 't', 'kind': 'none', 'reason': 'x', 'argv': ['x']}, None]
        for spec in bad:
            with self.assertRaises(ValueError, msg=spec):
                stm.validate_verifier(spec)


class ManifestTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / 'root'
        (self.root / 'b' / 'c').mkdir(parents=True)
        (self.root / 'empty').mkdir()
        for name, data in (('z.txt', b'zz'), ('b/c/a.bin', b'\0\1'), ('.DS_Store', b''), ('line\nbreak', b'x')):
            (self.root / name).write_bytes(data)

    def listing(self):
        return sorted((str(p.relative_to(self.root)), p.lstat().st_mtime_ns, p.lstat().st_size)
                      for p in self.root.rglob('*'))

    def test_deterministic_sorted_and_read_only(self):
        before = self.listing()
        result = stm.manifest_folder(self.root)
        self.assertEqual(self.listing(), before)
        self.assertEqual([f['path'] for f in result['files']], ['.DS_Store', 'b/c/a.bin', 'line\nbreak', 'z.txt'])
        self.assertEqual(result['files'][1], {'path': 'b/c/a.bin', 'size': 2,
                                              'sha256': hashlib.sha256(b'\0\1').hexdigest()})
        self.assertEqual(stm.manifest_folder(str(self.root) + '/'), result)
        moved = self.base / 'moved'
        self.root.rename(moved)
        self.assertEqual(stm.manifest_folder(moved)['folder_sha256'], result['folder_sha256'])
        (moved / 'z.txt').write_bytes(b'zZ')
        self.assertNotEqual(stm.manifest_folder(moved)['folder_sha256'], result['folder_sha256'])

    def test_symlinks_refused_everywhere(self):
        link = self.base / 'root-link'
        link.symlink_to(self.root, target_is_directory=True)
        for candidate in (link, str(link) + '/', str(link) + '/.', self.root / 'z.txt'):
            with self.subTest(root=candidate), self.assertRaises(ValueError):
                stm.manifest_folder(candidate)
        for target, directory in ((self.root / 'z.txt', False), (self.base, True), (self.base / 'absent', False)):
            nested = self.root / 'b' / 'c' / 'link'
            nested.symlink_to(target, target_is_directory=directory)
            with self.subTest(target=target.name), self.assertRaises(ValueError):
                stm.manifest_folder(self.root)
            nested.unlink()

    def test_fifo_and_unreadable_directory_refused(self):
        os.mkfifo(self.root / 'fifo')
        with self.assertRaises(ValueError):
            stm.manifest_folder(self.root)
        (self.root / 'fifo').unlink()
        if os.geteuid() == 0:
            self.skipTest('root reads everything')
        (self.root / 'b').chmod(0)
        self.addCleanup((self.root / 'b').chmod, 0o700)
        with self.assertRaises(OSError):
            stm.manifest_folder(self.root)


class LaneTests(unittest.TestCase):
    def overlap(self, left, right):
        ok, overlaps = stm.check_lanes_disjoint({'a': [left], 'b': [right]})
        self.assertEqual(ok, not overlaps)
        self.assertEqual(stm.check_lanes_disjoint([right, left])[0], ok)  # symétrique
        return not ok

    def test_overlaps(self):
        for left, right in (('src/auth/**', 'src/auth/login.py'), ('a/b.py', 'a/b.py'), ('src/auth', 'src/auth/x.py'),
                            ('src/*/a.py', 'src/auth/**'), ('**/a.py', 'x/y/a.py'), ('src/*.py', 'src/a*'),
                            ('a/?.md', 'a/b.md'), ('**', 'anything/at/all'), ('SRC/Auth/**', 'src/auth/x'),
                            ('a/[id]/x', 'a/b/x'),
                            ('src/{auth,web}/**', 'src/auth/**'), ('src/{a/x,b}', 'src/a/y'),
('./a//b', 'a/b'), ('a\\b', 'a/b'), ('a/**/z', 'a/z'),
                            ('caf\u00e9/**', 'cafe\u0301/x'), ('*a*', '*b*')):
            with self.subTest(left=left, right=right):
                self.assertTrue(self.overlap(left, right))

    def test_disjoint(self):
        for left, right in (('identite/**', 'web/**'), ('a/b/**', 'a/bc/**'), ('a/x', 'a/y'),
                            ('src/api/routes.py', 'src/web/index.py')):
            with self.subTest(left=left, right=right):
                self.assertFalse(self.overlap(left, right))

    def test_wildcard_same_prefix_is_conservative(self):
        for left, right in (('src/*.py', 'src/*.md'), ('*.md', 'src/**'), ('src/a?/x', 'src/b?/x')):
            with self.subTest(left=left, right=right):
                self.assertTrue(self.overlap(left, right))

    def test_accepted_forms_and_report(self):
        expected = (False, [{'lanes': ['x', 'y'], 'patterns': ['src/**', 'src/a']}])
        self.assertEqual(stm.check_lanes_disjoint({'x': ['src/**', 'web/b'], 'y': ['src/a']}), expected)
        self.assertEqual(stm.check_lanes_disjoint([{'lane': 'x', 'paths': ['src/**']},
                                                   {'lane': 'y', 'paths': ['src/a']}]), expected)
        self.assertEqual(stm.check_lanes_disjoint([['web/**', 'web/a'], ('print/**',)]), (True, []))
        self.assertEqual(stm.check_lanes_disjoint({}), (True, []))

    def test_invalid_input_raises_instead_of_passing(self):
        for scopes in ('a/**', None, {'a': 'x'}, {'a': []}, {'a': ['']}, {'a': ['/x']}, {'a': ['../x']},
                       {'a': ['.']}, {'a': ['C:/x']}, {'a': ['x\0']}, {'a': [3]}, [[]], [3],
                       [{'lane': 'a', 'paths': ['x']}, {'lane': 'a', 'paths': ['y']}], [{'paths': ['x']}]):
            with self.subTest(scopes=scopes), self.assertRaises(ValueError):
                stm.check_lanes_disjoint(scopes)


class TemplateTests(unittest.TestCase):
    def steps(self, domain):
        return {step['id']: step for step in stm.DOMAIN_TEMPLATES[domain]['steps']}

    def test_four_domains_are_consistent(self):
        self.assertEqual(stm.MAX_CYCLES, 3)
        domains = {'logiciel', 'creation_graphique', 'admin_compta', 'hybride'}
        self.assertEqual(set(stm.DOMAIN_TEMPLATES), domains)
        self.assertEqual(set(stm.DOMAIN_ROLES), domains)
        for domain in domains:
            self.assertTrue(stm.validate_domain_template(domain))
            for role_id, role in stm.DOMAIN_ROLES[domain].items():
                self.assertEqual(stm.validate_role(role)['id'], role_id)
        for domain in domains:
            for role_id, role in stm.DOMAIN_ROLES[domain].items():
                self.assertEqual(stm.DOMAIN_ROLES['hybride'][role_id]['right_profile'], role['right_profile'])

    def test_spec_section_10_steps_roles_and_lanes(self):
        self.assertEqual(list(self.steps('logiciel')), ['specification', 'execution', 'revue', 'ship'])
        self.assertEqual(list(self.steps('creation_graphique')),
                         ['brief', 'pistes_da', 'declinaisons', 'revue', 'ship'])
        self.assertEqual(list(self.steps('admin_compta')), ['collecte', 'traitement', 'revue', 'ship'])
        self.assertEqual(self.steps('logiciel')['specification']['roles'], ['architecte', 'securite', 'maintenabilite'])
        self.assertEqual(self.steps('logiciel')['revue']['roles'],
                         ['correction', 'securite', 'maintenabilite', 'tests'])
        self.assertEqual(self.steps('creation_graphique')['revue']['roles'],
                         ['directeur_artistique', 'accessibilite', 'coherence_marque', 'droits_usage'])
        self.assertEqual(self.steps('admin_compta')['revue']['roles'], ['conformite', 'comptable', 'fiscaliste'])
        for domain, step, lanes in (('creation_graphique', 'declinaisons', ['identite/**', 'web/**', 'print/**']),
                                    ('admin_compta', 'traitement', ['saisie/**', 'rapprochement/**', 'fiscal/**'])):
            self.assertEqual([lane['paths'][0] for lane in self.steps(domain)[step]['lanes']], lanes)
        self.assertEqual(self.steps('logiciel')['ship']['ship_adapters'], ['git_pr'])
        self.assertEqual(self.steps('creation_graphique')['ship']['ship_adapters'],
                         ['export_archive', 'operator_signoff'])
        self.assertEqual(self.steps('admin_compta')['ship']['ship_adapters'], ['operator_signoff', 'export_archive'])
        hybrid = stm.DOMAIN_TEMPLATES['hybride']
        self.assertEqual([(p['template'], p['space']) for p in hybrid['phases']],
                         [('logiciel', 'code'), ('creation_graphique', 'design'), ('admin_compta', 'admin-compta')])
        self.assertIn({'name': 'admin-compta', 'kind': 'folder', 'encrypted': True}, hybrid['spaces'])
        self.assertEqual(self.steps('hybride')['lancement']['ship_adapters'], ['operator_signoff'])

    def test_no_blocker_by_default_all_approve_when_critical(self):
        for domain in stm.DOMAIN_TEMPLATES:
            self.assertEqual(stm.ship_policy(domain), 'no_blocker')
            self.assertEqual(stm.ship_policy(domain, phase='prototype', deliverables=['brouillon']), 'no_blocker')
            self.assertEqual(stm.ship_policy(domain, deliverables=['publication_externe']), 'all_approve')
        self.assertEqual(stm.ship_policy('logiciel', phase='stabilisation'), 'all_approve')
        self.assertEqual(stm.ship_policy('logiciel', deliverables=['chemins_sensibles']), 'all_approve')
        self.assertEqual(stm.ship_policy('logiciel', deliverables='chemins_sensibles'), 'all_approve')
        self.assertEqual(stm.ship_policy('admin_compta', phase='cloture_comptable'), 'all_approve')
        self.assertEqual(self.steps('hybride')['lancement']['ship_policy'], 'all_approve')
        for phase in ('lancement', 'stabilisation', 'cloture_comptable'):
            self.assertEqual(stm.ship_policy('hybride', phase=phase), 'all_approve')
        self.assertEqual(stm.ship_policy('hybride', deliverables=['chemins_sensibles']), 'all_approve')
        for domain, step in (('logiciel', 'specification'), ('creation_graphique', 'pistes_da')):
            self.assertEqual(self.steps(domain)[step]['council_stages'],
                             ['propose', 'anonymise', 'blind_vote', 'merge'])
        with self.assertRaises(ValueError):
            stm.ship_policy('inconnu')

    def test_validator_detects_broken_templates(self):
        for domain, index, change in (('logiciel', 2, {'roles': ['correction', 'tests']}),
                                      ('logiciel', 2, {'fresh_context': False}),
                                      ('logiciel', 0, {'execution_mode': 'swarm'}),
                                      ('logiciel', 3, {'ship_adapters': ['ftp']}),
                                      ('admin_compta', 1, {'lanes': [['a/**'], ['a/b']]}),
                                      ('admin_compta', 0, {'roles': ['inconnu']})):
            broken = copy.deepcopy(stm.DOMAIN_TEMPLATES)
            broken[domain]['steps'][index].update(change)
            with patch.object(stm, 'DOMAIN_TEMPLATES', broken), self.assertRaises(ValueError, msg=change):
                stm.validate_domain_template(domain)


class CompatibilityTests(unittest.TestCase):
    def test_project_workflow_unchanged_and_exports_domain_templates(self):
        self.assertIs(pw.DOMAIN_CYCLE_TEMPLATES, stm.DOMAIN_TEMPLATES)
        clone = pw.domain_cycle_template('logiciel')
        clone['steps'][0]['roles'].append('x')
        self.assertNotIn('x', stm.DOMAIN_TEMPLATES['logiciel']['steps'][0]['roles'])
        with self.assertRaises(ValueError):
            pw.domain_cycle_template('inconnu')
        self.assertEqual(len(pw.ROLES), 9)
        self.assertEqual(pw.KINDS, ('persona', 'project_template', 'cycle_template'))
        self.assertIn('masscode', pw.DEFAULT_PERSONAS)
        self.assertEqual([step['id'] for step in pw.DEFAULT_CYCLE_TEMPLATE['steps']][:3],
                         ['veille', 'cartographie', 'specification'])
        self.assertEqual(pw.validate_cycle_template('logiciel', pw.DEFAULT_CYCLE_TEMPLATE), pw.DEFAULT_CYCLE_TEMPLATE)
        with tempfile.TemporaryDirectory() as temp:
            with project_registry.ProjectRegistry(Path(temp).resolve() / 'state') as registry:
                self.assertEqual(list(pw.catalog(registry, 'cycle_template')), ['logiciel'])

    def test_python39_syntax_and_packaging(self):
        for name in ('super_team_model.py', 'project_workflow.py', 'package_helpers.py',
                     'tests/test_super_team_model.py'):
            ast.parse((SOURCE / name).read_text(encoding='utf-8'), feature_version=(3, 9))
        self.assertIn('super_team_model.py', package_helpers.ASSETS)


if __name__ == '__main__':
    unittest.main()
