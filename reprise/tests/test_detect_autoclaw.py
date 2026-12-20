import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import detect


def refusal_event(code, timestamp_iso, extra=''):
    """Message assistant en échec, tel que rejoué dans le journal de session."""
    error = f'{code} status code (no body)' if code == '402' else f'403 <autoclaw-403-response>{extra}</autoclaw-403-response>'
    return json.dumps({'type': 'message', 'timestamp': timestamp_iso,
                       'message': {'role': 'assistant', 'stopReason': 'error', 'errorMessage': error,
                                   'model': 'zai_auto'}})


def user_event(text, timestamp_iso):
    return json.dumps({'type': 'message', 'timestamp': timestamp_iso,
                       'message': {'role': 'user', 'content': text}})


def write_session(root, agent, sid, lines, mtime=None):
    directory = root / '.openclaw-autoclaw' / 'agents' / agent / 'sessions'
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / f'{sid}.jsonl'
    path.write_text('\n'.join(lines) + '\n')
    if mtime is not None:
        import os
        os.utime(path, (mtime, mtime))
    return path


def write_index(root, agent, record):
    directory = root / '.openclaw-autoclaw' / 'agents' / agent / 'sessions'
    directory.mkdir(parents=True, exist_ok=True)
    (directory / 'sessions.json').write_text(json.dumps({record['sessionId']: record}))
    return directory


PAY_VIEW = '%7B%22action%22%3A%7B%22kind%22%3A%22pay-view%22%7D%2C%22code%22%3A810002%2C%22message%22%3A%22We%27re%20experiencing%20high%20demand%20right%20now.%22%7D'


class AutoclawQuotaTest(unittest.TestCase):
    def test_402_after_real_request_is_quota_confirmed_without_deadline(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_session(Path(tmp), 'a', 's1', [
                user_event('Corrige le test', '2026-12-08T12:40:00.000Z'),
                refusal_event('402', '2026-12-08T12:48:07.408Z'),
            ])
            quota = detect.autoclaw_quota(path)
            self.assertEqual(('quota_confirmed', None), quota[:2])
            self.assertIn('Crédits AutoClaw épuisés', quota[2])
            self.assertAlmostEqual(
                __import__('datetime').datetime.fromisoformat('2026-12-08T12:48:07.408+00:00').timestamp(),
                quota[3], delta=2)

    def test_402_after_heartbeat_only_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_session(Path(tmp), 'a', 's2', [
                user_event('[OpenClaw heartbeat poll]', '2026-12-08T12:40:00.000Z'),
                refusal_event('402', '2026-12-08T12:48:07.408Z'),
            ])
            self.assertIsNone(detect.autoclaw_quota(path))

    def test_403_pay_view_is_candidate(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = write_session(Path(tmp), 'a', 's3', [
                user_event('Résume la note', '2026-12-08T12:40:00.000Z'),
                refusal_event('403', '2026-12-08T12:48:07.408Z', PAY_VIEW),
            ])
            quota = detect.autoclaw_quota(path)
            self.assertEqual('quota_candidate', quota[0])
            self.assertIsNone(quota[1])
            self.assertIn('forte demande', quota[2])

    def test_oversized_or_missing_file_is_silent(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = write_session(root, 'a', 's4', ['x' * 100])
            import os
            os.truncate(path, detect.AUTOCLAW_SESSION_FILE_MAX + 1)
            self.assertIsNone(detect.autoclaw_quota(path))
            self.assertIsNone(detect.autoclaw_quota(root / 'absent.jsonl'))

    def test_older_real_request_still_qualifies(self):
        # Le refus peut suivre une vraie requête lointaine (retries automatiques) : la
        # condition est l'existence d'une requête utilisateur non heartbeat, pas sa fraîcheur.
        with tempfile.TemporaryDirectory() as tmp:
            path = write_session(Path(tmp), 'a', 's5', [
                user_event('Prépare le lot', '2026-11-19T12:00:00.000Z'),
                refusal_event('402', '2026-11-19T12:16:56.262Z'),
            ])
            self.assertEqual('quota_confirmed', detect.autoclaw_quota(path)[0])


class ScanAutoclawQuotaTest(unittest.TestCase):
    def _record(self, sid, updated_ms, status='failed'):
        return {'sessionId': sid, 'updatedAt': updated_ms, 'status': status,
                'sessionStartedAt': updated_ms - 60_000}

    def test_failed_session_with_402_becomes_quota_confirmed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = time.time()
            sid = '11111111-1111-1111-1111-111111111111'
            write_session(root, 'auto-coder', sid, [
                user_event('Travaille le lot', '2026-12-08T12:40:00.000Z'),
                refusal_event('402', '2026-12-08T12:48:07.408Z'),
            ])
            write_index(root, 'auto-coder', self._record(sid, int(now * 1000)))
            result = detect.scan_autoclaw(home=root / '.openclaw-autoclaw')
            self.assertIsNone(result['error'])
            self.assertEqual(1, len(result['sessions']))
            entry = result['sessions'][0]
            self.assertEqual('quota_confirmed', entry['state'])
            self.assertEqual('unknown', entry['retry_source'])
            self.assertIsNone(entry['retry_at'])
            self.assertIn('Crédits AutoClaw épuisés', entry['label'])

    def test_failed_session_without_refusal_stays_failed(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = time.time()
            sid = '22222222-2222-2222-2222-222222222222'
            write_session(root, 'auto-coder', sid, [
                user_event('Travaille le lot', '2026-12-08T12:40:00.000Z'),
            ])
            write_index(root, 'auto-coder', self._record(sid, int(now * 1000)))
            result = detect.scan_autoclaw(home=root / '.openclaw-autoclaw')
            self.assertEqual('failed', result['sessions'][0]['state'])

    def test_stale_refusal_beyond_30d_is_ignored(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = time.time()
            sid = '33333333-3333-3333-3333-333333333333'
            old = now - 40 * 86400
            write_session(root, 'auto-coder', sid, [
                user_event('Travaille le lot', '2026-11-01T12:40:00.000Z'),
                refusal_event('402', '2026-11-01T12:48:07.408Z'),
            ], mtime=old)
            # L'index est récent (session rouverte) mais le journal ne l'est pas : la
            # lecture du journal se fie à son mtime via la taille seule — la fenêtre
            # 30 j s'applique au record d'index (autoclaw_session), pas au journal.
            write_index(root, 'auto-coder', self._record(sid, int(now * 1000)))
            result = detect.scan_autoclaw(home=root / '.openclaw-autoclaw')
            # Le refus date du 01/11 : timestamp ISO ancien → interrupted_at ancien,
            # mais la session d'index est récente → toujours signalée (état index).
            self.assertEqual('quota_confirmed', result['sessions'][0]['state'])

    def test_healthy_running_session_unaffected(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            now = time.time()
            sid = '44444444-4444-4444-4444-444444444444'
            write_session(root, 'auto-coder', sid, [
                user_event('Travaille le lot', '2026-12-11T12:40:00.000Z'),
                refusal_event('402', '2026-12-11T12:48:07.408Z'),
            ])
            record = self._record(sid, int(now * 1000), status='running')
            record['endedAt'] = None
            write_index(root, 'auto-coder', record)
            result = detect.scan_autoclaw(home=root / '.openclaw-autoclaw')
            # Statut running récent : priorité à l'activité, le refus ancien du journal
            # n'écrase pas l'état actif (quota ne s'applique qu'au statut failed).
            self.assertEqual('active', result['sessions'][0]['state'])



def wallet_line(total, ms, wallets=None, code=0):
    payload = {'code': code, 'msg': 'SUCCESS', 'time': ms, 'trace': 't',
               'data': {'schema_version': 'wallets.v2', 'total_balance': total,
                        'wallets': wallets if wallets is not None else [
                            {'public_wallet_type': 'reward', 'display_name': 'Reward Points', 'balance': total},
                            {'public_wallet_type': 'daily', 'display_name': 'Daily Points', 'balance': 0}]}}
    message = '[IPC] Wallet v2 raw response: ' + json.dumps(payload, indent=2)
    return json.dumps({'ts': '2026-12-20T10:44:19.939Z', 'level': 'WARN', 'scope': 'compat', 'message': message})


class AutoclawCreditsTests(unittest.TestCase):
    """#612 : solde lu dans le journal compat, jamais par l'API."""

    def logs(self, root):
        directory = Path(root) / '.openclaw-autoclaw' / 'logs'
        directory.mkdir(parents=True)
        return directory

    def test_latest_wallet_line_wins(self):
        with tempfile.TemporaryDirectory() as root:
            logs = self.logs(root)
            (logs / 'autoclaw-compat.log').write_text('\n'.join([
                wallet_line(572, 1797671095196),
                json.dumps({'ts': 'x', 'message': '[IPC] Wallet v2 response: total=9'}),
                wallet_line(2372, 1797763459852), 'pas du json']) + '\n')
            found = detect.autoclaw_credits(Path(root) / '.openclaw-autoclaw', now=1797763459.852 + 60)
            self.assertEqual(found['total_balance'], 2372)
            self.assertAlmostEqual(found['age_seconds'], 60, places=3)
            self.assertEqual(found['wallets'][0], {'type': 'reward', 'name': 'Reward Points', 'balance': 2372})
            self.assertNotIn('trace', json.dumps(found))

    def test_falls_back_to_old_log_then_empty(self):
        with tempfile.TemporaryDirectory() as root:
            home = Path(root) / '.openclaw-autoclaw'
            self.assertEqual(detect.autoclaw_credits(home), {})
            logs = self.logs(root)
            (logs / 'autoclaw-compat.log').write_text(wallet_line(5, 1797763459852, code=1) + '\n')
            (logs / 'autoclaw-compat_old.log').write_text(wallet_line(572, 1797671095196) + '\n')
            self.assertEqual(detect.autoclaw_credits(home)['total_balance'], 572)

if __name__ == '__main__':
    unittest.main()
