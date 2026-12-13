"""Tests du lot 2 de #335 : lecteur DSH, outil MCP reprise_handoff_checkpoint, stockage.

Fixtures synthétiques uniquement (faux répertoire ~/.dsh/sessions construit ici)."""
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1]))
import claude_mcp  # noqa: E402
import expert_mcp  # noqa: E402
import handoff_checkpoint as hc  # noqa: E402
import handoff_readers as readers  # noqa: E402
import handoff_service as service  # noqa: E402
import package_helpers  # noqa: E402

TOKEN = 'ghp_' + 'A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6Q7r8'
ANT = 'sk-ant-' + 'api03-abcdefghijklmnopqrstuvwxyz0123'


def text(t):
    return [{'type': 'text', 'text': t}]


def user(seq, t, kind='user'):
    return {'type': 'user/message', 'seq': seq, 'time': 1000 + seq,
            'data': {'content': text(t), 'source': {'kind': kind}, 'role': 'user'}, 'surfaceOp': 'append'}


def assistant(seq, t):
    return {'type': 'assistant/message', 'seq': seq, 'time': 1000 + seq,
            'data': {'message': {'role': 'assistant', 'content': text(t)}}}


def call(seq, name, args, call_id):
    return {'type': 'tool/call', 'seq': seq, 'time': 1000 + seq,
            'data': {'callId': call_id, 'name': name, 'arguments': args}}


def result(seq, call_id, t):
    return {'type': 'tool/result', 'seq': seq, 'time': 1000 + seq,
            'data': {'message': {'role': 'tool', 'toolCallId': call_id, 'content': text(t)}}}


def summary(seq, t):
    return {'type': 'compaction/summary', 'seq': seq, 'time': 1000 + seq,
            'data': {'compactionId': 'c-1', 'summary': text(t), 'shadowedSeqs': [1, 2]}}


def replacement(seq, t):
    return {'type': 'user/message', 'seq': seq, 'time': 1000 + seq,
            'data': {'content': text(t), 'source': {'kind': 'compact-checkpoint', 'compactionId': 'c-1'}},
            'surfaceOp': {'op': 'replace', 'startSeq': 1, 'endSeq': 6}}


BASIC = [
    {'type': 'system/message', 'seq': 0, 'data': {'message': {'content': text('system prompt')}}},
    user(1, 'instructions agent', kind='agent-instructions'),
    user(2, 'Ne jamais pousser sur main. Corrige #335 sur claude/335-handoff-checkpoint.'),
    assistant(3, 'Je lance la délégation.'),
    call(4, 'mcp__reprise_codex__reprise_delegate', '{"request_key": "rk-demo-1", "question": "q"}', 'c1'),
    result(5, 'c1', '{"request_key": "rk-demo-1", "status": "recorded"}'),
    call(6, 'bash', '{"command": "cat secret.txt"}', 'c2'),
    result(7, 'c2', 'SORTIE BASH A EXCLURE'),
    user(8, 'runtime ctx', kind='runtime-context'),
]


class Fixture:
    def __init__(self, base):
        self.base = Path(base)
        self.sessions = self.base / 'dsh' / 'sessions'
        self.sessions.mkdir(parents=True)
        self.project = self.base / 'proj'
        (self.project / '.git').mkdir(parents=True)
        self.other = self.base / 'other'
        (self.other / '.git').mkdir(parents=True)
        self.state = self.base / 'state'

    def session(self, sid, cwd, events, *, created=1000, mtime=None, header_extra=None, folder_cwd=None):
        folder = self.sessions / ('--' + re.sub(r'[^A-Za-z0-9]', '-', str(folder_cwd or cwd)).strip('-') + '--')
        path = folder / sid
        path.mkdir(parents=True, exist_ok=True)
        header = {'type': 'session', 'version': 4, 'id': sid, 'createdAt': created, 'cwd': str(cwd)}
        header.update(header_extra or {})
        log = path / 'session.v4.jsonl'
        log.write_text('\n'.join(json.dumps(x) for x in [header] + events) + '\n')
        if mtime is not None:
            os.utime(log, (mtime, mtime))
        return log


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fx = Fixture(os.path.realpath(self.tmp.name))

    def call(self, args, root=None, **kw):
        return service.call(self.fx.state, root or self.fx.project, args, sessions_dir=self.fx.sessions, **kw)


class ReaderTests(Base):
    def test_normalization_keeps_operator_receipts_and_excludes_work_tools(self):
        self.fx.session('s1', self.fx.project, BASIC)
        events = readers.read_events('dsh', 's1', sessions_dir=self.fx.sessions)
        roles = [(e['seq'], e['role']) for e in events]
        self.assertEqual(roles, [(2, 'operator'), (3, 'assistant'), (4, 'receipt'), (5, 'receipt')])
        self.assertNotIn('SORTIE BASH', json.dumps(events))
        self.assertNotIn('runtime ctx', json.dumps(events))
        self.assertEqual(events[2]['tool'], 'mcp__reprise_codex__reprise_delegate')

    def test_pruned_result_rematerialization_is_not_a_second_receipt(self):
        pruned = result(9, 'c1', '{"request_key": "rk-demo-1", "status": "recorded"} [élagué]')
        pruned.update(sourceEventSeqs=[5], surfaceOp={'op': 'replace', 'startSeq': 5, 'endSeq': 5})
        original = result(5, 'c1', '{"request_key": "rk-demo-1", "status": "recorded"}')
        original.update(sourceEventSeqs=[4], surfaceOp='append')
        events = [e for e in BASIC if e['seq'] != 5] + [original, pruned]
        self.fx.session('s1', self.fx.project, events)
        session = readers.read_session('dsh', 's1', sessions_dir=self.fx.sessions)
        self.assertEqual([e['seq'] for e in session['events'] if e['role'] == 'receipt'], [4, 5])
        self.assertEqual(session['stats']['pruned_duplicates'], 1)

    def test_assistant_text_is_bounded(self):
        self.fx.session('s1', self.fx.project, [assistant(1, 'x' * 5000)])
        events = readers.read_events('dsh', 's1', sessions_dir=self.fx.sessions)
        self.assertEqual(len(events[0]['text']), readers.ASSISTANT_CHARS)

    def test_unsupported_harness_in_reader_interface(self):
        with self.assertRaises(readers.ReaderError) as ctx:
            readers.read_events('codex', 's1', sessions_dir=self.fx.sessions)
        self.assertEqual(ctx.exception.code, 'unsupported_harness')

    def test_native_summary_is_reference_and_reinjected_checkpoint_is_merged(self):
        previous = hc.build([{'seq': 1, 'role': 'operator', 'text': 'Décision : on garde la branche dev-old.'}],
                            source='dsh:s1')
        events = [user(1, 'Décision : on garde la branche dev-old.'), summary(5, 'RESUME NATIF LLM'),
                  replacement(6, 'This is an automatically generated checkpoint.\n' + previous + '\nRESUME NATIF LLM'),
                  user(7, 'Suite du travail.')]
        self.fx.session('s1', self.fx.project, events)
        out = self.call({'harness': 'dsh', 'session_id': 's1'})
        self.assertEqual(out['status'], 'finished')
        self.assertNotIn('RESUME NATIF LLM', out['checkpoint'])
        self.assertEqual(out['checkpoint'].count('on garde la branche dev-old'), 1)
        self.assertEqual(out['counts']['reinjected_checkpoints'], 1)
        native = out['native_summary']
        self.assertFalse(native['injected'])
        self.assertTrue(native['retrievable'])
        got = self.call({'attachment': native['sha256']})
        self.assertEqual(got['attachment']['text'], 'RESUME NATIF LLM')
        parsed = hc.parse(out['checkpoint'])
        self.assertEqual([t['seq'] for t in parsed['turns']], [1, 7])

    def test_oversized_native_summary_is_not_stored(self):
        self.fx.session('s1', self.fx.project, [user(1, 'a'), summary(2, 'y' * (readers.NATIVE_SUMMARY_MAX_CHARS + 1))])
        out = self.call({'harness': 'dsh', 'session_id': 's1'})
        self.assertFalse(out['native_summary']['bounded'])
        self.assertFalse(out['native_summary']['retrievable'])
        self.assertEqual(out['attachments'], [])

    def test_zstd_multi_frame_log_via_bundled_node(self):
        node = readers.node_program()
        if not node:
            self.skipTest('node indisponible')
        log = self.fx.session('s1', self.fx.project, BASIC)
        lines = log.read_text().splitlines(keepends=True)
        program = ("const fs=require('fs'),z=require('zlib'); if(!z.zstdCompressSync)process.exit(77);"
                   "const lines=JSON.parse(fs.readFileSync(0,'utf8'));"
                   "process.stdout.write(Buffer.concat(lines.map(x=>z.zstdCompressSync(Buffer.from(x)))));")
        out = subprocess.run([node, '-e', program], input=json.dumps(lines).encode(), capture_output=True)
        if out.returncode == 77:
            self.skipTest('zstd indisponible dans node')
        self.assertEqual(out.returncode, 0)
        log.unlink()
        (log.parent / 'session.v4.jsonl.zstd').write_bytes(out.stdout)
        events = readers.read_events('dsh', 's1', sessions_dir=self.fx.sessions)
        self.assertEqual([e['seq'] for e in events], [2, 3, 4, 5])
        header = readers.read_header(log.parent / 'session.v4.jsonl.zstd')
        self.assertEqual(header['id'], 's1')

    def test_missing_decoder_is_explicit(self):
        log = self.fx.session('s1', self.fx.project, BASIC)
        log.rename(log.parent / 'session.v4.jsonl.zstd')
        with mock.patch.object(readers, 'node_program', return_value=None):
            out = self.call({'harness': 'dsh', 'session_id': 's1'})
        self.assertEqual((out['status'], out['reason']), ('refused', 'reader_unavailable'))


class SelectionTests(Base):
    def test_latest_project_session_skips_subagents_and_other_projects(self):
        self.fx.session('old', self.fx.project, [user(1, 'ancien')], created=1, mtime=1000)
        self.fx.session('new', self.fx.project, [user(1, 'récent')], created=2, mtime=2000)
        self.fx.session('sub', self.fx.project, [user(1, 'sous-agent')], created=3, mtime=3000,
                        header_extra={'origin': 'subagent', 'parentSession': 'new'})
        self.fx.session('foreign', self.fx.other, [user(1, 'autre projet')], created=4, mtime=4000)
        out = self.call({'harness': 'dsh'})
        self.assertEqual((out['session_id'], out['selection']), ('new', 'latest'))
        self.assertIn('récent', out['checkpoint'])

    def test_before_session_id_selects_previous_session_for_relay(self):
        self.fx.session('a', self.fx.project, [user(1, 'premier')], created=10, mtime=1000)
        self.fx.session('b', self.fx.project, [user(1, 'deuxième')], created=20, mtime=2000)
        self.fx.session('c', self.fx.project, [user(1, 'courant')], created=30, mtime=3000)
        out = self.call({'harness': 'dsh', 'before_session_id': 'c'})
        self.assertEqual((out['session_id'], out['selection']), ('b', 'before'))
        out = self.call({'harness': 'dsh', 'before_session_id': 'a'})
        self.assertEqual(out['reason'], 'session_not_found')

    def test_explicit_session_and_not_found(self):
        self.fx.session('s1', self.fx.project, [user(1, 'x')])
        self.assertEqual(self.call({'harness': 'dsh', 'session_id': 's1'})['selection'], 'explicit')
        self.assertEqual(self.call({'harness': 'dsh', 'session_id': 'nope'})['reason'], 'session_not_found')
        self.assertEqual(self.call({'harness': 'dsh'}, root=self.fx.other)['reason'], 'session_not_found')


class ScopeTests(Base):
    def test_cross_project_session_is_refused(self):
        self.fx.session('foreign', self.fx.other, [user(1, 'secret d’un autre projet')])
        out = self.call({'harness': 'dsh', 'session_id': 'foreign'})
        self.assertEqual((out['status'], out['reason']), ('refused', 'out_of_scope'))
        self.assertNotIn('checkpoint', out)
        relay = self.call({'harness': 'dsh', 'before_session_id': 'foreign'})
        self.assertEqual(relay['reason'], 'out_of_scope')

    def test_realpath_symlinked_caller_root_is_same_project(self):
        self.fx.session('s1', self.fx.project, [user(1, 'x')])
        alias = self.fx.base / 'alias'
        alias.symlink_to(self.fx.project)
        self.assertEqual(self.call({'harness': 'dsh', 'session_id': 's1'}, root=alias)['status'], 'finished')

    def test_symlinked_session_cwd_pointing_to_other_project_is_refused(self):
        link = self.fx.project / 'link-to-other'
        link.symlink_to(self.fx.other)
        self.fx.session('s1', link, [user(1, 'x')], folder_cwd=self.fx.project)
        self.assertEqual(self.call({'harness': 'dsh', 'session_id': 's1'})['reason'], 'out_of_scope')
        self.assertEqual(self.call({'harness': 'dsh'})['reason'], 'session_not_found')

    def test_subdirectory_of_same_git_root_is_in_scope(self):
        sub = self.fx.project / 'pkg'
        sub.mkdir()
        self.fx.session('s1', sub, [user(1, 'x')])
        self.assertEqual(self.call({'harness': 'dsh', 'session_id': 's1'})['status'], 'finished')

    def test_log_symlink_outside_sessions_dir_is_refused(self):
        outside = self.fx.base / 'outside.jsonl'
        outside.write_text(json.dumps({'type': 'session', 'id': 's1', 'cwd': str(self.fx.project)}) + '\n')
        folder = self.fx.sessions / '--x--' / 's1'
        folder.mkdir(parents=True)
        (folder / 'session.v4.jsonl').symlink_to(outside)
        self.assertEqual(self.call({'harness': 'dsh', 'session_id': 's1'})['reason'], 'out_of_scope')


class StoreTests(Base):
    def paste_session(self, call=True):
        body = '# Spécification\n1. Le module doit rester déterministe.\n' + ('ligne collée\n' * 600) + ANT + '\n'
        self.fx.session('s1', self.fx.project, [user(1, 'Voici la spec :\n<pasted_content id="p1">\n' + body +
                                                     '</pasted_content id="p1">')])
        return self.call({'harness': 'dsh', 'session_id': 's1'}) if call else None

    def test_paste_is_stored_private_and_retrievable(self):
        out = self.paste_session()
        pastes = [a for a in out['attachments'] if a['kind'] == 'paste']
        self.assertEqual(len(pastes), 1)
        sha = pastes[0]['sha256']
        self.assertIn('sha256=' + sha, out['checkpoint'])
        base = self.fx.state / service.STORE_DIR
        folder = base / service.scope_id(self.fx.project)
        self.assertEqual(stat.S_IMODE(base.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE((folder / sha).stat().st_mode), 0o600)
        got = self.call({'attachment': sha})
        self.assertEqual(got['attachment']['total_length'], pastes[0]['chars'])
        self.assertIn('Le module doit rester déterministe', got['attachment']['text'])
        page = self.call({'attachment': sha, 'offset': 10, 'limit': 20})['attachment']
        self.assertEqual((page['returned_length'], page['next_offset'], page['has_more']), (20, 30, True))
        self.assertEqual(self.call({'attachment': sha}, root=self.fx.other)['reason'], 'attachment_not_found')

    def test_tampered_attachment_is_not_returned(self):
        sha = self.paste_session()['attachments'][0]['sha256']
        target = self.fx.state / service.STORE_DIR / service.scope_id(self.fx.project) / sha
        target.write_text('altéré')
        self.assertEqual(self.call({'attachment': sha})['reason'], 'attachment_not_found')

    def test_purge_by_age_size_and_stale_temp(self):
        now = time.time()
        shas = [service.store_put(self.fx.state, self.fx.project, 'piece %d ' % i + 'z' * 100)[0] for i in range(3)]
        folder = self.fx.state / service.STORE_DIR / service.scope_id(self.fx.project)
        os.utime(folder / shas[0], (now - service.RETENTION_SECONDS - 10,) * 2)
        os.utime(folder / shas[1], (now - 100,) * 2)
        os.utime(folder / shas[2], (now - 50,) * 2)
        tmp = folder / (service.TMP_PREFIX + 'stale')
        tmp.write_text('x')
        os.utime(tmp, (now - service.TMP_MAX_AGE - 10,) * 2)
        report = service.purge(self.fx.state, now=now, max_bytes=150)
        self.assertEqual((report['expired'], report['evicted']), (2, 1))
        self.assertEqual(sorted(p.name for p in folder.iterdir()), [shas[2]])

    def test_purge_runs_on_each_call(self):
        sha = service.store_put(self.fx.state, self.fx.project, 'vieux')[0]
        path = self.fx.state / service.STORE_DIR / service.scope_id(self.fx.project) / sha
        os.utime(path, (1, 1))
        self.assertEqual(self.call({'attachment': sha})['reason'], 'attachment_not_found')
        self.assertFalse(path.exists())

    def test_nothing_written_outside_state(self):
        self.paste_session(call=False)
        before = sorted(str(p) for p in self.fx.base.rglob('*') if not str(p).startswith(str(self.fx.state)))
        self.assertIsNotNone(self.call({'harness': 'dsh', 'session_id': 's1'})['attachments'])
        after = sorted(str(p) for p in self.fx.base.rglob('*') if not str(p).startswith(str(self.fx.state)))
        self.assertEqual(before, after)


class SecretTests(Base):
    def test_no_secret_in_response_or_store(self):
        self.fx.session('s1', self.fx.project, [
            user(1, 'Mon jeton ' + TOKEN + ' et password=hunter2-long'),
            call(2, 'mcp__reprise_codex__reprise_delegate', '{"token": "' + TOKEN + '"}', 'c1'),
            summary(3, 'résumé avec ' + ANT),
            user(4, '<pasted_content>\n' + ('x' * 5000) + ANT + '\n</pasted_content>')])
        out = self.call({'harness': 'dsh', 'session_id': 's1'})
        blob = json.dumps(out)
        for secret in (TOKEN, ANT, 'hunter2-long'):
            self.assertNotIn(secret, blob)
        for path in (self.fx.state / service.STORE_DIR).rglob('*'):
            if path.is_file():
                content = path.read_text()
                self.assertNotIn(TOKEN, content)
                self.assertNotIn(ANT, content)


class ArgumentTests(Base):
    def test_invalid_arguments(self):
        self.fx.session('s1', self.fx.project, [user(1, 'x')])
        cases = [
            {'harness': 'dsh', 'bogus': 1},
            {'harness': 'dsh', 'max_chars': 10},
            {'harness': 'dsh', 'max_chars': True},
            {'harness': 'dsh', 'max_chars': '40000'},
            {'harness': 'dsh', 'offset': 3},
            {'harness': 'dsh', 'session_id': 's1', 'before_session_id': 's1'},
            {'harness': 'dsh', 'session_id': '../etc'},
            {'harness': 'dsh', 'session_id': ''},
            {},
            {'attachment': 'nothex'},
            {'attachment': '0' * 64, 'session_id': 's1'},
            {'attachment': '0' * 64, 'limit': 0},
        ]
        for args in cases:
            with self.subTest(args=args):
                out = self.call(args)
                self.assertEqual((out['status'], out['reason']), ('refused', 'invalid_arguments'))
        self.assertEqual(self.call('x')['reason'], 'invalid_arguments')

    def test_unsupported_harness(self):
        for harness in ('codex', 'claude-code', 'DSH'):
            out = self.call({'harness': harness})
            self.assertEqual((out['status'], out['reason']), ('refused', 'unsupported_harness'))

    def test_default_max_chars_and_budget_metadata(self):
        self.fx.session('s1', self.fx.project, [user(i, 'Tour %d ' % i + 'm' * 400) for i in range(1, 13)])
        out = self.call({'harness': 'dsh', 'session_id': 's1'})
        self.assertEqual(out['max_chars'], service.DEFAULT_MAX_CHARS)
        small = self.call({'harness': 'dsh', 'session_id': 's1', 'max_chars': 4000})
        self.assertLessEqual(small['chars'], 4000)
        self.assertGreater(small['truncated']['operator_turns_shortened'], 0)
        self.assertFalse(small['over_budget'])
        self.assertIn(small['format_version'], (1, 2))


class BridgeTests(Base):
    def bridge(self, **kw):
        bridge = expert_mcp.Bridge(self.fx.project, {}, str(self.fx.state), **kw)
        self.addCleanup(bridge.close)
        bridge.handoff_sessions_dir = self.fx.sessions
        return bridge

    def test_tool_listed_and_called_without_inference_or_network(self):
        self.fx.session('s1', self.fx.project, BASIC)
        bridge = self.bridge()
        names = {t['name'] for t in bridge.dispatch({'method': 'tools/list'})['tools']}
        self.assertIn('reprise_handoff_checkpoint', names)
        with mock.patch.object(socket, 'socket', side_effect=AssertionError('réseau')), \
                mock.patch.object(expert_mcp, 'review', side_effect=AssertionError('inférence')):
            out = bridge.dispatch({'method': 'tools/call', 'id': 1, 'params': {
                'name': 'reprise_handoff_checkpoint', 'arguments': {'harness': 'dsh'}}})
        self.assertFalse(out['isError'])
        payload = json.loads(out['content'][0]['text'])
        self.assertEqual(payload['session_id'], 's1')
        self.assertIs(payload['inference_executed'], False)
        self.assertEqual(bridge.db.execute('SELECT COUNT(*) FROM delegation_requests').fetchone()[0], 0)
        refused = bridge.dispatch({'method': 'tools/call', 'id': 2, 'params': {
            'name': 'reprise_handoff_checkpoint', 'arguments': {'harness': 'codex'}}})
        self.assertTrue(refused['isError'])

    def test_selection_restricts_tool(self):
        bridge = self.bridge(allowed_tools=['reprise_backends'])
        with self.assertRaises(expert_mcp.ToolNotEnabled):
            bridge.call('reprise_handoff_checkpoint', {'harness': 'dsh'})

    def test_session_created_by_reprise_is_marked_with_request_key(self):
        self.fx.session('session-r1', self.fx.project, [
            user(1, 'Expertise demandée par le coordinateur : ne jamais modifier main.'),
            assistant(2, 'Réponse.'), user(3, 'Relance de l’opérateur.')])
        bridge = self.bridge()
        with bridge.db:
            bridge.db.execute('INSERT INTO dsh_expert_routes VALUES (?,?,?,?,?,?,?,?)',
                              (bridge.scope, 'session-r1', 'dsh', 'reprise-dsh', 'morph', 'm', None, None))
            bridge.db.execute("INSERT INTO delegation_requests(scope,request_key,identity,signature,parent,root,depth,"
                              "attempt,state,result) VALUES (?,?,?,?,?,?,?,?,?,?)",
                              (bridge.requests.scope, 'rk-dsh-7', 'i', 's', None, 'rk-dsh-7', 0, 'a', 'recorded',
                               json.dumps({'thread_id': 'session-r1', 'backend': 'dsh'})))
        out = bridge.call('reprise_handoff_checkpoint', {'harness': 'dsh', 'session_id': 'session-r1'})
        self.assertEqual(out['provenance'], {'origin': 'harness:reprise', 'request_key': 'rk-dsh-7'})
        self.assertEqual(out['format_version'], 2)
        parsed = hc.parse(out['checkpoint'])
        self.assertEqual([t['seq'] for t in parsed['requester']], [1])
        self.assertEqual(parsed['requester'][0]['origin'], 'harness:reprise')
        self.assertEqual(parsed['requester'][0]['via'], 'request_key:rk-dsh-7')
        self.assertEqual([t['seq'] for t in parsed['turns']], [3])

    def test_route_only_session_is_marked_without_request_key(self):
        self.fx.session('session-r2', self.fx.project, [user(1, 'Tâche.')])
        bridge = self.bridge()
        with bridge.db:
            bridge.db.execute('INSERT INTO dsh_expert_routes VALUES (?,?,?,?,?,?,?,?)',
                              (bridge.scope, 'session-r2', 'dsh', 'reprise-dsh', 'morph', 'm', None, None))
        out = bridge.call('reprise_handoff_checkpoint', {'harness': 'dsh', 'session_id': 'session-r2'})
        self.assertEqual(out['provenance'], {'origin': 'harness:reprise', 'request_key': None})
        self.assertEqual(hc.parse(out['checkpoint'])['requester'][0]['via'], 'dsh_expert_routes')

    def test_operator_session_has_no_reprise_provenance(self):
        self.fx.session('s1', self.fx.project, [user(1, 'Opérateur.')])
        out = self.bridge().call('reprise_handoff_checkpoint', {'harness': 'dsh', 'session_id': 's1'})
        self.assertIsNone(out['provenance'])
        self.assertEqual(out['format_version'], 1)


class LibraryViaTests(unittest.TestCase):
    def test_via_is_kept_only_with_explicit_origin_and_validated(self):
        ev = {'seq': 1, 'role': 'operator', 'text': 'x', 'via': 'request_key:rk-1'}
        self.assertEqual(hc.parse(hc.build([ev], source='s'))['requester'], [])   # sans origin : ignoré
        out = hc.parse(hc.build([dict(ev, origin='harness:reprise')], source='s'))
        self.assertEqual(out['requester'][0]['via'], 'request_key:rk-1')
        with self.assertRaises(ValueError):
            hc.build([dict(ev, origin='harness:reprise', via='a" b')], source='s')


class ExposureTests(unittest.TestCase):
    def test_claude_desktop_outbound_and_assets(self):
        self.assertIn('reprise_handoff_checkpoint', claude_mcp.OUTBOUND)
        self.assertIn('reprise_handoff_checkpoint', {t['name'] for t in claude_mcp.outbound_tools()})
        for name in ('handoff_checkpoint.py', 'handoff_readers.py', 'handoff_service.py', 'dsh-session-read.cjs'):
            self.assertIn(name, package_helpers.ASSETS)
            self.assertTrue((Path(__file__).parents[1] / name).is_file())

    def test_schema_does_not_enum_harness(self):
        """Un enum ferait refuser par le client avant le refus explicite unsupported_harness."""
        self.assertNotIn('enum', service.SCHEMA['properties']['harness'])


if __name__ == '__main__':
    unittest.main()
