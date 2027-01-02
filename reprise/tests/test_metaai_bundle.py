# -*- coding: utf-8 -*-
"""#318 — paquet de revue Meta AI : refus, manifeste, atomicité, prompt,
archivage et purge du pont fichiers."""
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1]))
from expert_mcp import Bridge
from metaai_taskstore import TaskStore
import metaai_bridge_watch as watch
import metaai_bundle
import metaai_taskstore as mts
import metaai_ui_dispatch as uid

HERE = Path(__file__).resolve().parents[1]


def git(repo, *args):
    return subprocess.run(('git', '-c', 'user.name=t', '-c', 'user.email=t@example.invalid',
                           '-c', 'commit.gpgsign=false', '-c', 'core.hooksPath=/dev/null') + args,
                          cwd=str(repo), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE).stdout.decode().strip()


class BundleBridgeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name).resolve()
        self.repo = base / 'repo'
        self.repo.mkdir()
        git(self.repo, 'init', '-q')
        (self.repo / 'src').mkdir()
        (self.repo / 'src' / 'a.py').write_text('print("a")\n')
        (self.repo / 'src' / 'b.py').write_text('x = 1\ny = 2\n')
        (self.repo / 'README.md').write_text('# demo\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', 'init')
        self.commit = git(self.repo, 'rev-parse', 'HEAD')
        self.bridge_root = base / 'bridge'
        self.inbox = self.bridge_root / 'inbox'
        self.bridge = Bridge(str(self.repo), {}, base / 'state')
        self.bridge.program = 'codex'
        self.addCleanup(self.bridge.close)
        self.bridge.metaai_values = {'enabled': True, 'taskstore': str(base / 'tasks.sqlite'),
                                     'bridge_root': str(self.bridge_root)}
        self.bridge.metaai_tasks = TaskStore(str(base / 'tasks.sqlite'))
        self.bridge.metaai_inbox = self.inbox
        self.addCleanup(self._close)

    def _close(self):
        store, self.bridge.metaai_tasks = self.bridge.metaai_tasks, None
        if store is not None:
            store._conn.close()

    def commit_files(self, files, message='more'):
        for name, data in files.items():
            path = self.repo / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if isinstance(data, bytes):
                path.write_bytes(data)
            else:
                path.write_text(data)
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', message)
        return git(self.repo, 'rev-parse', 'HEAD')

    def delegate(self, bundle, backend='metaai'):
        return self.bridge.call('reprise_delegate', {
            'request_key': str(uuid.uuid4()), 'question': 'Revue du paquet', 'kind': 'review',
            'backend': backend, 'bundle': bundle})

    def assert_refused(self, bundle, pattern, backend='metaai'):
        with self.assertRaisesRegex(ValueError, pattern):
            self.delegate(bundle, backend=backend)
        self.assertEqual(self.bridge.metaai_tasks.list_tasks(), [])
        leftovers = [p.name for p in self.inbox.iterdir()] if self.inbox.exists() else []
        self.assertEqual(leftovers, [])
        staging = self.bridge_root / metaai_bundle.STAGING
        self.assertEqual(list(staging.iterdir()) if staging.exists() else [], [])

    # ---------------------------------------------------------------- succès
    def test_bundle_published_with_manifest_and_receipt_sha(self):
        result = self.delegate({'commit': self.commit, 'paths': ['src', 'README.md']})
        self.assertEqual(result['status'], 'admitted')
        task_id = result['task_id']
        folder = self.inbox / task_id
        manifest = (folder / 'MANIFEST.txt').read_bytes()
        lines = manifest.decode().splitlines()
        self.assertEqual(lines[0], 'commit: ' + self.commit)
        expected = sorted(['README.md', 'src/a.py', 'src/b.py'])
        self.assertEqual([line.split(' ', 1)[1] for line in lines[1:]], expected)
        for line in lines[1:]:
            digest, name = line.split(' ', 1)
            self.assertEqual(digest, hashlib.sha256((folder / name).read_bytes()).hexdigest())
        self.assertEqual(result['bundle_sha256'], hashlib.sha256(manifest).hexdigest())
        materialized = json.loads((self.inbox / (task_id + '.json')).read_text())
        self.assertEqual(materialized['bundle_sha256'], result['bundle_sha256'])
        self.assertEqual(materialized['bundle']['dir'], 'inbox/%s/' % task_id)
        self.assertEqual(materialized['bundle']['files'], 3)
        self.assertEqual(materialized['consignes']['version'], mts.CONSIGNES_VERSION)
        self.assertIn('MANIFEST.txt', materialized['consignes']['texte'])
        self.assertLessEqual(len(materialized['question']), 24000)
        receipt = self.bridge.requests.lookup({'request_key': result['request_key']})
        self.assertEqual(receipt['state'], 'recorded')
        self.assertIn(result['bundle_sha256'], json.dumps(receipt))
        self.assertEqual(receipt['result']['patch_baseline'], result['bundle']['commit'])
        self.assertFalse(result['bundle']['over_recommended_budget'])
        self.assertFalse(materialized['bundle']['over_recommended_budget'])

    def test_over_recommended_budget_surfaces_flag_and_manifest_warning_issue_318(self):
        self.assertEqual(metaai_bundle.RECOMMENDED_MAX_BYTES, 120 * 1024)
        big_swift = ('// line\n' * 16500)  # ~132 KB > 120 KiB, < 2 MiB
        commit = self.commit_files({'App.swift': big_swift})
        result = self.delegate({'commit': commit, 'paths': ['App.swift']})
        self.assertEqual(result['status'], 'admitted')
        self.assertTrue(result['bundle']['over_recommended_budget'])
        self.assertGreater(result['bundle']['bytes'], metaai_bundle.RECOMMENDED_MAX_BYTES)
        folder = self.inbox / result['task_id']
        manifest_bytes = (folder / 'MANIFEST.txt').read_bytes()
        lines = manifest_bytes.decode().splitlines()
        self.assertEqual(lines[0], 'commit: ' + commit)
        self.assertTrue(lines[1].startswith('warning: '))
        self.assertIn(str(metaai_bundle.RECOMMENDED_MAX_BYTES), lines[1])
        self.assertEqual(result['bundle_sha256'], hashlib.sha256(manifest_bytes).hexdigest())
        materialized = json.loads((self.inbox / (result['task_id'] + '.json')).read_text())
        self.assertTrue(materialized['bundle']['over_recommended_budget'])

    def test_custom_max_bytes_parameter_refuses_exceeding_bundle_issue_318(self):
        commit = self.commit_files({'note.txt': 'x' * 512})
        with self.assertRaisesRegex(metaai_bundle.BundleRefused, '256 octets'):
            metaai_bundle.publish(self.repo, {'commit': commit, 'paths': ['note.txt']},
                                  self.inbox, 'tache-custom-max', max_bytes=256)
        pub = metaai_bundle.publish(self.repo, {'commit': commit, 'paths': ['note.txt']},
                                    self.inbox, 'tache-custom-ok', max_bytes=1024,
                                    recommended_max_bytes=256)
        self.assertTrue(pub['over_recommended_budget'])
        self.assertEqual(pub['recommended_max_bytes'], 256)

    def test_only_committed_content_never_working_copy(self):
        (self.repo / 'src' / 'a.py').write_text('MODIFIE NON COMMITTE\n')
        (self.repo / 'src' / 'untracked.py').write_text('non suivi\n')
        result = self.delegate({'commit': self.commit, 'paths': ['src']})
        folder = self.inbox / result['task_id']
        self.assertEqual((folder / 'src' / 'a.py').read_text(), 'print("a")\n')
        self.assertFalse((folder / 'src' / 'untracked.py').exists())
        names = sorted(str(p.relative_to(folder)) for p in folder.rglob('*') if p.is_file())
        self.assertEqual(names, ['MANIFEST.txt', 'src/a.py', 'src/b.py'])

    def test_question_limit_unchanged(self):
        with self.assertRaises(ValueError):
            self.bridge.call('reprise_delegate', {
                'request_key': str(uuid.uuid4()), 'question': 'x' * 24001, 'kind': 'review',
                'backend': 'metaai', 'bundle': {'commit': self.commit, 'paths': ['src']}})
        self.assertEqual(self.bridge.metaai_tasks.list_tasks(), [])

    # ---------------------------------------------------------------- refus
    def test_refuses_untracked_path(self):
        (self.repo / 'local.txt').write_text('hors commit\n')
        self.assert_refused({'commit': self.commit, 'paths': ['local.txt']}, 'Paquet Meta AI refusé')

    def test_refuses_unknown_commit(self):
        self.assert_refused({'commit': 'a' * 40, 'paths': ['src']}, 'commit inconnu')

    def test_refuses_short_commit(self):
        self.assert_refused({'commit': self.commit[:12], 'paths': ['src']}, 'sha hexadécimal complet')

    def test_refuses_absolute_and_parent_paths(self):
        self.assert_refused({'commit': self.commit, 'paths': [str(self.repo / 'src')]}, 'chemin absolu')
        self.assert_refused({'commit': self.commit, 'paths': ['src/../README.md']}, '« .. »')
        self.assert_refused({'commit': self.commit, 'paths': ['../repo/src']}, '« .. »')

    def test_refuses_too_many_paths(self):
        self.assert_refused({'commit': self.commit, 'paths': ['f%d' % i for i in range(61)]}, '1 à 60')

    def test_refuses_symlink(self):
        os.symlink('/etc/passwd', str(self.repo / 'lien'))
        commit = self.commit_files({})
        self.assert_refused({'commit': commit, 'paths': ['lien']}, 'lien symbolique')

    def test_refuses_binary(self):
        commit = self.commit_files({'img.bin': b'\x89PNG\x00\x01'})
        self.assert_refused({'commit': commit, 'paths': ['img.bin']}, 'binaire')
        commit = self.commit_files({'latin.txt': b'caf\xe9\n'})
        self.assert_refused({'commit': commit, 'paths': ['latin.txt']}, 'binaire')

    def test_refuses_over_two_mib(self):
        commit = self.commit_files({'big1.txt': 'a' * (1024 * 1024), 'big2.txt': 'b' * (1024 * 1024 + 1)})
        self.assert_refused({'commit': commit, 'paths': ['big1.txt', 'big2.txt']}, '2 Mio')

    def test_refuses_secret_without_echoing_it(self):
        token = 'ghp_' + 'Q' * 36
        commit = self.commit_files({'conf.py': 'TOKEN = "%s"\n' % token})
        with self.assertRaisesRegex(ValueError, r'secret détecté \(github_token\) dans conf\.py') as ctx:
            self.delegate({'commit': commit, 'paths': ['conf.py']})
        self.assertNotIn(token, str(ctx.exception))
        self.assertEqual(self.bridge.metaai_tasks.list_tasks(), [])
        self.assertFalse(self.inbox.exists() and any(self.inbox.iterdir()))

    def test_refuses_sensitive_file_name(self):
        commit = self.commit_files({'.env': 'A=1\n'})
        self.assert_refused({'commit': commit, 'paths': ['.env']}, 'sensible')

    def test_refuses_bundle_on_other_backend(self):
        with self.assertRaisesRegex(ValueError, 'only valid with reprise_delegate backend metaai'):
            self.delegate({'commit': self.commit, 'paths': ['src']}, backend='codex')
        self.assertEqual(self.bridge.metaai_tasks.list_tasks(), [])

    # ------------------------------------------------------------ atomicité
    def test_directory_renamed_complete_before_inbox_json(self):
        seen = {}
        real_rename = os.rename

        def spy(src, dst):
            if Path(dst).parent == self.inbox:
                seen['target_existed'] = Path(dst).exists()
                seen['json_existed'] = Path(str(dst) + '.json').exists()
                seen['stage_files'] = sorted(p.name for p in Path(src).rglob('*') if p.is_file())
            return real_rename(src, dst)

        with mock.patch('metaai_bundle.os.rename', side_effect=spy):
            result = self.delegate({'commit': self.commit, 'paths': ['src']})
        self.assertEqual(seen, {'target_existed': False, 'json_existed': False,
                                'stage_files': ['MANIFEST.txt', 'a.py', 'b.py']})
        self.assertTrue((self.inbox / (result['task_id'] + '.json')).is_file())
        self.assertEqual(list((self.bridge_root / metaai_bundle.STAGING).iterdir()), [])

    def test_failure_mid_write_leaves_no_partial_bundle(self):
        real_open = open
        calls = {'n': 0}

        def flaky(path, mode='r', *args, **kwargs):
            if mode == 'xb':
                calls['n'] += 1
                if calls['n'] == 2:
                    raise OSError('disque plein simulé')
            return real_open(path, mode, *args, **kwargs)

        with mock.patch('builtins.open', side_effect=flaky):
            with self.assertRaisesRegex(OSError, 'disque plein'):
                self.delegate({'commit': self.commit, 'paths': ['src']})
        self.assertEqual(self.bridge.metaai_tasks.list_tasks(), [])
        self.assertEqual(list(self.inbox.iterdir()), [])
        self.assertEqual(list((self.bridge_root / metaai_bundle.STAGING).iterdir()), [])


class BundlePromptTests(unittest.TestCase):
    def test_prompt_without_bundle_unchanged(self):
        self.assertEqual(uid.build_prompt('tache-1'), uid.PROMPT_TEMPLATE.format(task_id='tache-1'))
        self.assertEqual(uid.build_prompt('tache-1', payload={'question': 'q'}),
                         uid.PROMPT_TEMPLATE.format(task_id='tache-1'))

    def test_prompt_with_bundle_names_folder_manifest_and_citation(self):
        prompt = uid.build_prompt('tache-1', payload={'bundle': {'dir': 'inbox/tache-1/'}})
        self.assertIn('inbox/tache-1.json', prompt)
        self.assertIn('inbox/tache-1/', prompt)
        self.assertIn('MANIFEST.txt', prompt)
        self.assertIn('chemin:ligne', prompt)
        custom = uid.build_prompt('tache-1', payload={'bundle': {}}, template='Gabarit {task_id}.')
        self.assertEqual(custom, 'Gabarit {task_id}.'.format(task_id='tache-1'))
        custom = uid.build_prompt('tache-1', payload={'bundle': {'files': 1}}, template='Gabarit {task_id}.')
        self.assertTrue(custom.startswith('Gabarit tache-1.') and 'inbox/tache-1/' in custom)

    def test_dispatch_pending_passes_task_payload(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'inbox').mkdir()
            (root / 'inbox' / 'tache-9.json').write_text(json.dumps(
                {'task_id': 'tache-9', 'bundle': {'dir': 'inbox/tache-9/'}}))
            (root / 'inbox' / 'tache-9').mkdir()
            prompts = []

            def fake(socket_path, task_id, template=None, payload=None, bridge_root=None):
                prompts.append(uid.build_prompt(task_id, payload=payload, template=template))
                return {'composer_cleared': True}

            with mock.patch.object(uid, 'inject_task', side_effect=fake):
                self.assertEqual(uid.dispatch_pending(root, root / 'sock'), 1)
            self.assertEqual(len(prompts), 1)
            self.assertIn('inbox/tache-9/', prompts[0])

    def test_consignes_mention_bundle_folder(self):
        self.assertEqual(mts.CONSIGNES_VERSION, '4')
        self.assertIn('inbox/<task_id>/', mts.CONSIGNES_ECHANGE)
        self.assertIn('MANIFEST.txt', mts.CONSIGNES_ECHANGE)
        self.assertIn('chemin:ligne', mts.CONSIGNES_ECHANGE)
        self.assertIn('`images`', mts.CONSIGNES_ECHANGE)


class BundleLifecycleTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve() / 'bridge'
        (self.root / 'inbox').mkdir(parents=True)
        self.previous_root = watch.ROOT
        watch.ROOT = self.root
        self.addCleanup(setattr, watch, 'ROOT', self.previous_root)
        self.previous_store = watch._TASKSTORE
        watch._TASKSTORE = None
        self.addCleanup(setattr, watch, '_TASKSTORE', self.previous_store)

    def test_valid_result_archives_bundle_folder(self):
        (self.root / 'inbox' / 'tache-1.json').write_text('{}')
        (self.root / 'inbox' / 'tache-1' / 'src').mkdir(parents=True)
        (self.root / 'inbox' / 'tache-1' / 'MANIFEST.txt').write_text('commit: x\n')
        self.assertTrue(watch.handle_result({'task_id': 'tache-1'}, 'task_id: tache-1', Path('r.txt')))
        self.assertEqual(list((self.root / 'inbox').iterdir()), [])
        archived = sorted(p.name for p in (self.root / 'processed').iterdir())
        self.assertEqual(len(archived), 2)
        bundle = [n for n in archived if n.startswith('bundle-')]
        self.assertEqual(len(bundle), 1)
        self.assertTrue((self.root / 'processed' / bundle[0] / 'MANIFEST.txt').is_file())

    def test_untrusted_task_id_never_moves_outside(self):
        outside = self.root.parent / 'outside'
        outside.mkdir()
        (outside / 'keep.txt').write_text('k')
        for tid in ('../outside', '.', '..', 'a/b'):
            watch.handle_result({'task_id': tid}, '', Path('r.txt'))
        self.assertTrue((outside / 'keep.txt').is_file())
        self.assertTrue((self.root / 'inbox').is_dir())

    def test_symlinked_bundle_folder_not_archived(self):
        target = self.root.parent / 'cible'
        target.mkdir()
        os.symlink(str(target), str(self.root / 'inbox' / 'tache-2'))
        watch.handle_result({'task_id': 'tache-2'}, '', Path('r.txt'))
        self.assertTrue((self.root / 'inbox' / 'tache-2').is_symlink())
        self.assertTrue(target.is_dir())

    def old(self, path, days):
        stamp = time.time() - days * 86400
        os.utime(str(path), (stamp, stamp), follow_symlinks=False)

    def test_purge_removes_old_keeps_recent_never_follows_links(self):
        processed, archived = self.root / 'processed', self.root / 'archived'
        processed.mkdir()
        archived.mkdir()
        outside = self.root.parent / 'outside'
        outside.mkdir()
        (outside / 'precieux.txt').write_text('garder')
        old_dir = processed / 'bundle-old'
        old_dir.mkdir()
        (old_dir / 'f.txt').write_text('x')
        os.symlink(str(outside), str(old_dir / 'lien-dehors'))
        self.old(old_dir, 40)
        (processed / 'task-old.json').write_text('{}')
        self.old(processed / 'task-old.json', 31)
        (processed / 'task-new.json').write_text('{}')
        os.symlink(str(outside), str(archived / 'lien-top'))
        self.old(archived / 'lien-top', 90)
        (archived / 'ancien.txt').write_text('a')
        self.old(archived / 'ancien.txt', 100)
        dry = watch.purge(self.root, dry_run=True)
        self.assertEqual(dry, ['processed/bundle-old', 'processed/task-old.json',
                               'archived/ancien.txt', 'archived/lien-top'])
        self.assertTrue(old_dir.exists())
        removed = watch.purge(self.root)
        self.assertEqual(removed, dry)
        self.assertEqual(sorted(p.name for p in processed.iterdir()), ['task-new.json'])
        self.assertEqual(list(archived.iterdir()), [])
        self.assertEqual((outside / 'precieux.txt').read_text(), 'garder')
        self.assertEqual(watch.purge(self.root, retention_days=0, now=time.time() + 1), ['processed/task-new.json'])

    def test_purge_refuses_symlinked_dir_and_bad_retention(self):
        outside = self.root.parent / 'ailleurs'
        outside.mkdir()
        (outside / 'x.txt').write_text('x')
        self.old(outside / 'x.txt', 100)
        os.symlink(str(outside), str(self.root / 'processed'))
        with self.assertRaisesRegex(ValueError, 'lien symbolique'):
            watch.purge(self.root)
        self.assertTrue((outside / 'x.txt').exists())
        with self.assertRaises(ValueError):
            watch.purge(self.root, retention_days=-1)

    def test_watch_loop_never_purges(self):
        processed = self.root / 'processed'
        processed.mkdir()
        (processed / 'ancien.txt').write_text('a')
        self.old(processed / 'ancien.txt', 400)
        watch.watch_loop(self.root, once=True)
        self.assertTrue((processed / 'ancien.txt').exists())

    def test_purge_cli(self):
        processed = self.root / 'processed'
        processed.mkdir()
        (processed / 'ancien.txt').write_text('a')
        self.old(processed / 'ancien.txt', 10)
        script = str(HERE / 'metaai_bridge_watch.py')
        run = lambda *extra: subprocess.run((sys.executable, script, '--root', str(self.root), '--purge') + extra,
                                            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=60)
        self.assertEqual(run().returncode, 0)
        self.assertTrue((processed / 'ancien.txt').exists())  # 10 j < 30 j par défaut
        done = run('--retention-days', '5', '--dry-run')
        self.assertEqual(done.returncode, 0)
        self.assertIn(b'processed/ancien.txt', done.stdout)
        self.assertTrue((processed / 'ancien.txt').exists())
        self.assertEqual(run('--retention-days', '5').returncode, 0)
        self.assertFalse((processed / 'ancien.txt').exists())
        self.assertEqual(run('--retention-days', '-3').returncode, 2)

    def test_metaaid_maybe_purge_throttled_and_safe(self):
        import metaaid
        processed = self.root / 'processed'
        inbox = self.root / 'inbox'
        processed.mkdir(exist_ok=True)
        inbox.mkdir(exist_ok=True)
        (processed / 'old.txt').write_text('a')
        (processed / 'fresh.txt').write_text('b')
        (inbox / 'pending.json').write_text('c')
        self.old(processed / 'old.txt', 40)
        self.old(inbox / 'pending.json', 40)
        cfg = {'purge_retention_days': 30, 'purge_interval_s': 86400}
        self.assertIsNone(metaaid.maybe_purge(self.root, {'purge_interval_s': 0}, None, monotonic_now=100))
        self.assertEqual(metaaid.maybe_purge(self.root, {'purge_retention_days': 0, 'purge_interval_s': 86400},
                                             None, monotonic_now=100), 100)
        self.assertTrue((processed / 'old.txt').exists())
        stamp = metaaid.maybe_purge(self.root, cfg, None, monotonic_now=100)
        self.assertEqual(stamp, 100)
        self.assertFalse((processed / 'old.txt').exists())
        self.assertTrue((processed / 'fresh.txt').exists())
        self.assertTrue((inbox / 'pending.json').exists())
        # Avant l'échéance de 24 h, une entrée devenue vieille n'est pas encore purgée.
        self.old(processed / 'fresh.txt', 40)
        self.assertEqual(metaaid.maybe_purge(self.root, cfg, stamp, monotonic_now=200), stamp)
        self.assertTrue((processed / 'fresh.txt').exists())
        self.assertEqual(metaaid.maybe_purge(self.root, cfg, stamp, monotonic_now=100 + 86400), 100 + 86400)
        self.assertFalse((processed / 'fresh.txt').exists())

    def test_metaaid_maybe_purge_ignores_bad_config_and_refusals(self):
        import metaaid
        for bad in ({'purge_retention_days': -1}, {'purge_retention_days': True},
                    {'purge_interval_s': 'bad'}, {'purge_interval_s': float('nan')}):
            metaaid.maybe_purge(self.root, bad, None, monotonic_now=10)
        outside = self.root.parent / ('ext-' + self.root.name)
        outside.mkdir()
        self.addCleanup(lambda: (outside / 'keep.txt').unlink(missing_ok=True) or outside.rmdir())
        (outside / 'keep.txt').write_text('x')
        self.old(outside / 'keep.txt', 40)
        os.symlink(outside, self.root / 'processed')
        self.assertEqual(metaaid.maybe_purge(self.root, {'purge_retention_days': 30, 'purge_interval_s': 60},
                                             None, monotonic_now=50), 50)
        self.assertTrue((outside / 'keep.txt').exists())


class ImageAttachmentTests(unittest.TestCase):
    """#319 : validation stricte et publication atomique des images Meta AI."""

    _MIN_PNG = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00'
    _MIN_JPEG = b'\xff\xd8\xff\xe0\x00\x10JFIF\x00'
    _MIN_WEBP = b'RIFF\x12\x00\x00\x00WEBPVP8 '

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        base = Path(self.temp.name).resolve()
        self.repo = base / 'repo'
        self.repo.mkdir()
        git(self.repo, 'init', '-q')
        (self.repo / 'src').mkdir()
        (self.repo / 'src' / 'a.py').write_text('print("a")\n')
        git(self.repo, 'add', '-A')
        git(self.repo, 'commit', '-q', '-m', 'init')
        self.commit = git(self.repo, 'rev-parse', 'HEAD')
        self.bridge_root = base / 'bridge'
        self.inbox = self.bridge_root / 'inbox'
        self.bridge = Bridge(str(self.repo), {}, base / 'state')
        self.bridge.program = 'codex'
        self.addCleanup(self.bridge.close)
        self.bridge.metaai_values = {'enabled': True, 'taskstore': str(base / 'tasks.sqlite'),
                                     'bridge_root': str(self.bridge_root)}
        self.bridge.metaai_tasks = TaskStore(str(base / 'tasks.sqlite'))
        self.bridge.metaai_inbox = self.inbox
        self.addCleanup(self._close)

    def _close(self):
        store, self.bridge.metaai_tasks = self.bridge.metaai_tasks, None
        if store is not None:
            store._conn.close()

    def _write(self, name, data):
        p = self.repo / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return name

    def test_images_only_published_with_manifest_and_receipt(self):
        self._write('shots/templates.png', self._MIN_PNG)
        self._write('shots/photo.jpg', self._MIN_JPEG)
        self._write('shots/card.webp', self._MIN_WEBP)
        res = self.bridge.call('reprise_delegate', {
            'request_key': str(uuid.uuid4()), 'question': 'Revue visuelle', 'kind': 'review',
            'backend': 'metaai', 'images': ['shots/templates.png', 'shots/photo.jpg', 'shots/card.webp']})
        self.assertEqual(res['status'], 'admitted')
        self.assertEqual(len(res['images']), 3)
        self.assertNotIn('bundle', res)
        folder = self.inbox / res['task_id']
        manifest = (folder / 'MANIFEST.txt').read_text(encoding='utf-8').splitlines()
        self.assertEqual(manifest[0], 'images: 3')
        for idx, meta in enumerate(res['images'], 1):
            disk = (folder / meta['name']).read_bytes()
            self.assertEqual(hashlib.sha256(disk).hexdigest(), meta['sha256'])
            self.assertEqual(manifest[idx], '%s %s' % (meta['sha256'], meta['name']))
        mat = json.loads((self.inbox / (res['task_id'] + '.json')).read_text(encoding='utf-8'))
        self.assertEqual(mat['images_sha256'], res['images_sha256'])
        self.assertEqual(mat['consignes']['version'], '4')

    def test_bundle_and_images_combined_atomically(self):
        self._write('shots/ui.png', self._MIN_PNG)
        res = self.bridge.call('reprise_delegate', {
            'request_key': str(uuid.uuid4()), 'question': 'Revue code + UI', 'kind': 'review',
            'backend': 'metaai', 'bundle': {'commit': self.commit, 'paths': ['src']},
            'images': ['shots/ui.png']})
        self.assertEqual(res['status'], 'admitted')
        self.assertEqual(res['bundle']['files'], 1)
        self.assertEqual(len(res['images']), 1)
        folder = self.inbox / res['task_id']
        lines = (folder / 'MANIFEST.txt').read_text(encoding='utf-8').splitlines()
        self.assertEqual(lines[0], 'commit: ' + self.commit)
        self.assertEqual(lines[1], 'images: 1')
        self.assertTrue(any(line.endswith(' src/a.py') for line in lines))
        self.assertTrue(any(line.endswith(' images/01-ui.png') for line in lines))

    def test_bundle_images_namespace_collision_refused(self):
        self._write('shots/ui.png', self._MIN_PNG)
        (self.repo / 'images').write_text('collision\n')
        git(self.repo, 'add', 'images')
        git(self.repo, 'commit', '-q', '-m', 'collide file')
        c1 = git(self.repo, 'rev-parse', 'HEAD')
        with self.assertRaisesRegex(ValueError, 'collision'):
            self.bridge.call('reprise_delegate', {
                'request_key': str(uuid.uuid4()), 'question': 'q', 'kind': 'review',
                'backend': 'metaai', 'bundle': {'commit': c1, 'paths': ['images']},
                'images': ['shots/ui.png']})
        (self.repo / 'images').unlink()
        git(self.repo, 'rm', '-q', 'images')
        (self.repo / 'images').mkdir()
        (self.repo / 'images' / 'note.txt').write_text('in images dir\n')
        git(self.repo, 'add', 'images/note.txt')
        git(self.repo, 'commit', '-q', '-m', 'collide dir')
        c2 = git(self.repo, 'rev-parse', 'HEAD')
        with self.assertRaisesRegex(ValueError, 'collision'):
            self.bridge.call('reprise_delegate', {
                'request_key': str(uuid.uuid4()), 'question': 'q', 'kind': 'review',
                'backend': 'metaai', 'bundle': {'commit': c2, 'paths': ['images']},
                'images': ['shots/ui.png']})
        self.assertEqual(self.bridge.metaai_tasks.list_tasks(), [])

    def test_refuses_bad_magic_ext_symlink_outside_oversize_and_other_backend(self):
        self._write('shots/fake.png', b'not a png at all')
        self._write('shots/doc.txt', b'hello world')
        self._write('shots/ok.png', self._MIN_PNG)
        self._write('shots/.env.png', self._MIN_PNG)
        ext = self.repo.parent / 'ext.png'
        ext.write_bytes(self._MIN_PNG)
        os.symlink(str(ext), str(self.repo / 'shots' / 'link.png'))
        cases = [
            (['shots/fake.png'], 'signature binaire'),
            (['shots/doc.txt'], 'extension image'),
            (['shots/link.png'], 'lien symbolique'),
            (['../ext.png'], 'sous project_root'),
            (['shots/.env.png'], 'sensible'),
            ([], '1 à 10'),
        ]
        for imgs, pattern in cases:
            with self.assertRaisesRegex(ValueError, pattern):
                self.bridge.call('reprise_delegate', {
                    'request_key': str(uuid.uuid4()), 'question': 'q', 'kind': 'review',
                    'backend': 'metaai', 'images': imgs})
        with self.assertRaisesRegex(ValueError, 'only valid with reprise_delegate backend metaai'):
            self.bridge.call('reprise_delegate', {
                'request_key': str(uuid.uuid4()), 'question': 'q', 'kind': 'review',
                'backend': 'codex', 'images': ['shots/ok.png']})
        with self.assertRaisesRegex(metaai_bundle.BundleRefused, '10 Mio'):
            metaai_bundle.validate_image_bytes('huge.png', self._MIN_PNG + b'x' * metaai_bundle.MAX_IMAGE_BYTES)
        self.assertEqual(self.bridge.metaai_tasks.list_tasks(), [])


if __name__ == '__main__':
    unittest.main()
