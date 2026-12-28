"""#15 : quotas Claude depuis le cache local de Claude Code — fixtures 100 % synthétiques."""
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).parents[1]))
import claude_code_quota as ccq
import claude_quota
import quota_knowledge as q
import scheduler

ACCOUNT_A = '00000000-0000-4000-8000-00000000000a'
ACCOUNT_B = '00000000-0000-4000-8000-00000000000b'
ORG_A = '00000000-0000-4000-8000-0000000000a0'
ORG_B = '00000000-0000-4000-8000-0000000000b0'
NOW = 1_800_000_000.0


def iso(epoch):
    return datetime.fromtimestamp(epoch, timezone.utc).isoformat()


def document(*, account=ACCOUNT_A, cache_account=None, org=ORG_A, org_type='claude_pro',
             fetched=NOW - 60, five=(40, NOW + 3600), seven=(12, NOW + 5 * 86400), cache=True,
             billing='stripe_subscription'):
    window = lambda value: {'utilization': value[0], 'resets_at': iso(value[1]) if value[1] else None,
                            'limit_dollars': None, 'locked_reason': None}
    data = {'numStartups': 3}
    if account:
        data['oauthAccount'] = {'accountUuid': account, 'organizationUuid': org, 'organizationType': org_type,
                                'billingType': billing, 'emailAddress': 'fixture@example.invalid',
                                'organizationName': 'Fixture Org'}
    if cache:
        utilization = {'extra_usage': {'is_enabled': False}}
        if five:
            utilization['five_hour'] = window(five)
        if seven:
            utilization['seven_day'] = window(seven)
        data['cachedUsageUtilization'] = {'fetchedAtMs': int(fetched * 1000) if fetched else None,
                                          'accountUuid': cache_account or account, 'utilization': utilization}
    return data


class Base(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / 'claude.json'
        self.desktop = Path(self.folder.name) / 'plan-usage-history.json'
        self.db = sqlite3.connect(':memory:')
        self.addCleanup(self.db.close)
        self.registry = q.Registry(self.db)

    def write(self, data):
        self.path.write_text(json.dumps(data) if not isinstance(data, str) else data)

    def observe(self, now=NOW, **kw):
        return ccq.observe(self.path, now=now, opaque=self.registry.opaque, sleep=lambda _: None, **kw)

    def status(self, now=NOW, refresh=True):
        return q.claude_code_status(self.db, refresh=refresh, now=now, path=self.path,
                                    desktop_plan_usage=self.desktop)


class ObservationTests(Base):
    def test_complete_fresh_cache(self):
        self.write(document())
        result = self.observe()
        self.assertEqual((result['auth'], result['plan'], result['plan_verified']), ('claude_ai', 'pro', True))
        self.assertEqual(result['account_status'], 'matched')
        five, seven = result['windows']
        self.assertEqual((five['name'], five['state'], five['used_percent'], five['remaining_percent']),
                         ('five_hour', 'fresh', 40.0, 60.0))
        self.assertEqual(five['resets_at'], NOW + 3600)
        self.assertEqual((seven['name'], seven['duration_minutes'], seven['state']), ('seven_day', 10080, 'fresh'))
        self.assertTrue(result['usable'])
        self.assertEqual(result['source_label'], 'Claude Code · cache local')

    def test_partial_cache_keeps_valid_window_only(self):
        self.write(document(seven=None, five=('high', NOW + 3600)))
        result = self.observe()
        self.assertEqual([w['state'] for w in result['windows']], ['unknown'])
        self.assertIn('invalid_utilization', result['issues'])
        self.assertFalse(result['usable'])
        data = document(seven=None)
        data['cachedUsageUtilization']['utilization']['five_hour']['resets_at'] = '2026-11-30T10:00:00'  # sans fuseau
        self.write(data)
        result = self.observe()
        self.assertIn('invalid_reset', result['issues'])
        self.assertEqual(result['windows'][0]['resets_at'], None)

    def test_truncated_json_retries_then_unknown(self):
        self.write(json.dumps(document())[:-40])
        sleeps = []
        status, doc = ccq.read_json(self.path, sleep=sleeps.append)
        self.assertEqual((status, doc), ('truncated', None))
        self.assertEqual(len(sleeps), ccq.RETRIES)
        result = self.observe()
        self.assertEqual(result['source_status'], 'truncated')
        self.assertEqual(result['windows'], [])
        self.assertIn('source_truncated', result['issues'])

    def test_truncated_then_rewritten_is_read_on_retry(self):
        self.write('{"oauthAccount": {')
        complete = json.dumps(document())
        status, doc = ccq.read_json(self.path, sleep=lambda _: self.path.write_text(complete))
        self.assertEqual(status, 'readable')
        self.assertEqual(doc['oauthAccount']['accountUuid'], ACCOUNT_A)

    def test_absent_file_is_unknown(self):
        result = self.observe()
        self.assertEqual(result['source_status'], 'absent')
        self.assertFalse(result['usable'])

    def test_api_key_login_is_a_paid_pool_never_shown(self):
        data = document(account=None)
        data['primaryApiKey'] = 'sk-fixture-not-a-key'
        self.write(data)
        result = self.observe()
        self.assertEqual(result['auth'], 'api_key')
        self.assertEqual(result['windows'], [])
        self.assertIn('not_claude_ai_subscription', result['issues'])
        self.assertNotIn('sk-fixture', json.dumps(result))

    def test_free_account_without_cache(self):
        # Compte gratuit : Claude Code indisponible, pas de cache d'usage ; type d'organisation non listé.
        self.write(document(org_type='fixture_free_tier', billing=None, cache=False))
        result = self.observe()
        self.assertEqual((result['auth'], result['plan']), ('claude_ai', 'unknown'))
        self.assertIn('cache_absent', result['issues'])
        self.assertFalse(result['usable'])

    def test_stale_cache_gives_lower_bound_and_reset_elapsed(self):
        self.write(document(fetched=NOW - 3 * 3600, five=(70, NOW - 600), seven=(30, NOW + 86400)))
        os.utime(self.path, (NOW, NOW))  # mtime récent : l'âge reste calculé sur fetchedAtMs
        result = self.observe()
        five, seven = result['windows']
        self.assertEqual((five['state'], five['used_percent'], five['used_percent_min']), ('reset_elapsed', None, None))
        self.assertEqual((seven['state'], seven['used_percent'], seven['used_percent_min']), ('stale_lower_bound', None, 30.0))
        self.assertAlmostEqual(result['age_seconds'], 3 * 3600)

    def test_freshness_boundary_is_ten_minutes(self):
        self.write(document(fetched=NOW - 600))
        self.assertEqual(self.observe()['windows'][0]['state'], 'fresh')
        self.write(document(fetched=NOW - 601))
        self.assertEqual(self.observe()['windows'][0]['state'], 'stale_lower_bound')

    def test_fresh_read_with_elapsed_reset_never_reuses_value(self):
        self.write(document(fetched=NOW - 30, five=(90, NOW - 1)))
        window = self.observe()['windows'][0]
        self.assertEqual((window['state'], window['used_percent']), ('reset_elapsed', None))

    def test_cache_account_differs_from_signed_in_account(self):
        self.write(document(cache_account=ACCOUNT_B))
        result = self.observe()
        self.assertEqual(result['account_status'], 'mismatch')
        self.assertEqual(result['windows'], [])
        self.assertIn('cache_account_mismatch', result['issues'])

    def test_desktop_organization_correspondence(self):
        self.write(document())
        self.assertEqual(self.observe()['desktop_correspondence'], 'unproven')
        self.desktop.write_text(json.dumps({'version': 1, 'samples': [
            {'t': 1, 'org': ORG_B, 'u': {}}, {'t': 2, 'org': ORG_A, 'u': {'fh': 5, 'sd': 1}}]}))
        org = ccq.desktop_organization(self.desktop)
        self.assertEqual(self.observe(desktop_org=org)['desktop_correspondence'], 'same_organization')
        self.desktop.write_text(json.dumps({'version': 1, 'samples': [{'t': 3, 'org': ORG_B, 'u': {}}]}))
        org = ccq.desktop_organization(self.desktop)
        self.assertEqual(self.observe(desktop_org=org)['desktop_correspondence'], 'different_organization')

    def test_no_raw_identifier_or_personal_field_leaves_module(self):
        self.write(document())
        dumped = json.dumps(self.observe())
        for secret in (ACCOUNT_A, ORG_A, 'fixture@example.invalid', 'Fixture Org'):
            self.assertNotIn(secret, dumped)


class RegistryTests(Base):
    def test_persists_allowlist_and_recomputes_states_on_fetched_at(self):
        self.write(document(fetched=NOW - 60))
        first = self.status(now=NOW)
        self.assertEqual((first['knowledge'], first['freshness']), ('observed', 'recent_read'))
        # Sans nouvelle lecture, 20 min plus tard : borne basse, jamais « frais ».
        later = self.status(now=NOW + 1200, refresh=False)
        self.assertEqual([w['state'] for w in later['windows']], ['stale_lower_bound', 'stale_lower_bound'])
        self.assertEqual(later['knowledge'], 'lower_bound')
        # Après l'échéance de 5 h : fenêtre réinitialisée, usage inconnu.
        after = self.status(now=NOW + 4000, refresh=False)
        self.assertEqual(after['windows'][0]['state'], 'reset_elapsed')
        self.assertIsNone(after['windows'][0]['used_percent'])
        rows = [r[0] for r in self.db.execute('SELECT data FROM quota_observations')]
        self.assertEqual(len(rows), 1)
        for secret in (ACCOUNT_A, ORG_A, 'fixture@example.invalid', 'Fixture Org', 'extra_usage'):
            self.assertNotIn(secret, rows[0])

    def test_unchanged_cache_is_not_rerecorded(self):
        self.write(document())
        for offset in (0, 300, 600):
            self.status(now=NOW + offset)
        self.assertEqual(self.db.execute('SELECT count(*) FROM quota_observations').fetchone()[0], 1)
        self.write(document(fetched=NOW + 650, five=(45, NOW + 3600)))
        self.status(now=NOW + 700)
        self.assertEqual(self.db.execute('SELECT count(*) FROM quota_observations').fetchone()[0], 2)

    def test_multi_account_switch_never_presents_old_reading(self):
        self.write(document(account=ACCOUNT_A, five=(80, NOW + 3600)))
        first = self.status(now=NOW)
        self.write(document(account=ACCOUNT_B, org=ORG_B, cache=False))
        second = self.status(now=NOW + 30)
        self.assertNotEqual(first['account_key'], second['account_key'])
        self.assertEqual(second['windows'], [])
        self.assertEqual(second['knowledge'], 'unknown')
        # Cache encore celui de A alors que B est connecté : jamais présenté.
        self.write(document(account=ACCOUNT_B, org=ORG_B, cache_account=ACCOUNT_A))
        third = self.status(now=NOW + 60)
        self.assertEqual(third['account_status'], 'mismatch')
        self.assertEqual(third['windows'], [])

    def test_hmac_keys_are_stable_and_local(self):
        self.write(document())
        key = self.status()['account_key']
        self.assertRegex(key, '^[0-9a-f]{64}$')
        self.assertEqual(key, self.registry.opaque('account', ['anthropic', ACCOUNT_A]))
        other_db = sqlite3.connect(':memory:')
        self.addCleanup(other_db.close)
        other = q.Registry(other_db)
        self.assertNotEqual(key, other.opaque('account', ['anthropic', ACCOUNT_A]))

    def test_status_dispatch_for_claude_code_engine(self):
        self.write(document())
        with patch.object(ccq, 'CLAUDE_JSON', self.path), patch.object(ccq, 'DESKTOP_PLAN_USAGE', self.desktop), \
                patch('quota_knowledge.collect') as collect:
            result = q.status(self.db, 'claude-code', refresh=True, now=NOW)
            collect.assert_not_called()
        self.assertEqual(result['quota_source'], 'claude_code.local_cache')
        self.assertEqual(result['knowledge'], 'observed')


class RefusalTests(unittest.TestCase):
    def record(self, **limits):
        base = {'status': 'rejected', 'resetsAt': int(NOW + 3600), 'rateLimitType': 'five_hour'}
        return {'type': 'assistant', 'isApiErrorMessage': True, 'error': 'rate_limit',
                'apiErrorType': 'rate_limit_error', 'apiErrorStatus': 429,
                'timestamp': iso(NOW - 60), 'quotaLimits': dict(base, **limits)}

    def test_refusal_from_record(self):
        self.assertEqual(ccq.refusal_from_record(self.record()),
                         {'resets_at': NOW + 3600, 'rate_limit_type': 'five_hour'})
        self.assertIsNone(ccq.refusal_from_record(self.record(status='allowed')))
        self.assertIsNone(ccq.refusal_from_record(self.record(resetsAt=int(NOW + 3600) * 1000)))
        self.assertIsNone(ccq.refusal_from_record(self.record(resetsAt='soon')))

    def test_latest_refusal_reads_recent_transcripts_only_for_future_reset(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder) / 'project-fixture'
            project.mkdir()
            (project / 'a.jsonl').write_text(json.dumps({'type': 'user'}) + '\n' + json.dumps(self.record()) + '\n')
            (project / 'b.jsonl').write_text(json.dumps(self.record(resetsAt=int(NOW - 10))) + '\n')
            found = ccq.latest_refusal(folder, now=NOW)
            self.assertEqual(found['resets_at'], NOW + 3600)
            self.assertEqual(found['source'], 'claude_code.transcript_429')
            self.assertIsNone(ccq.latest_refusal(folder, now=NOW + 7200))

    def test_read_json_returns_too_large_if_read_exceeds_max_bytes(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / 'claude.json'
            target.write_text('{}', encoding='utf-8')
            fake_handle = unittest.mock.MagicMock()
            fake_handle.__enter__.return_value = fake_handle
            fake_handle.read.return_value = b'x' * (ccq.MAX_BYTES + 1)
            with patch.object(ccq.os, 'fdopen', return_value=fake_handle):
                status, doc = ccq.read_json(target, retries=0)
            self.assertEqual((status, doc), ('too_large', None))

    def test_latest_refusal_ignores_non_regular_and_bounds_readline(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder) / 'project-fixture'
            project.mkdir()
            # Directory ending with .jsonl -> glob('*/*.jsonl') matches it, S_ISREG skips it cleanly.
            (project / 'dir.jsonl').mkdir()
            record_line = json.dumps(self.record())
            big = project / 'big.jsonl'
            big.write_text('x' * 600 + '\n' + record_line + '\n', encoding='utf-8')
            found = ccq.latest_refusal(folder, now=NOW, tail_bytes=len(record_line) + 50)
            self.assertIsNotNone(found)
            self.assertEqual(found['resets_at'], NOW + 3600)

    def test_latest_refusal_keeps_tail_when_file_exceeds_tail_bytes_without_newline(self):
        with tempfile.TemporaryDirectory() as folder:
            project = Path(folder) / 'project-fixture'
            project.mkdir()
            record_line = json.dumps(self.record())
            no_nl = project / 'single_line.jsonl'
            no_nl.write_bytes(b' ' * 50 + record_line.encode('utf-8'))
            found = ccq.latest_refusal(folder, now=NOW, tail_bytes=len(record_line.encode('utf-8')))
            self.assertIsNotNone(found)
            self.assertEqual(found['resets_at'], NOW + 3600)


def usage_answer(**response):
    return json.dumps({'type': 'control_response', 'response': {
        'subtype': 'success', 'request_id': 'reprise-usage', 'response': response}})


class RefreshUsageTests(Base):
    """#612 : relevé demandé à Claude Code ; aucun CLI réel n'est lancé ici."""

    def setUp(self):
        super().setUp()
        scheduler.setup(self.db)
        self.calls = 0

    def refresh(self, now=NOW, outcome='observed', **kw):
        def requester():
            self.calls += 1
            if outcome == 'observed':
                self.write(document(fetched=now, five=(11, now + 3600)))
            return outcome
        return ccq.refresh_usage(self.db, now=now, path=self.path, requester=requester, **kw)

    def test_old_cache_is_refreshed_then_read_as_fresh_gauge(self):
        self.write(document(fetched=NOW - 5 * 86400, five=(26, NOW - 4 * 86400)))
        self.assertEqual(self.status()['windows'][0]['state'], 'reset_elapsed')
        self.assertEqual(self.refresh(), 'observed')
        window = self.status()['windows'][0]
        self.assertEqual((window['state'], window['remaining_percent']), ('fresh', 89.0))
        self.assertEqual(self.refresh(now=NOW + 60), 'recent')
        self.assertEqual(self.refresh(now=NOW + 60, force=True), 'observed')
        self.assertEqual(self.refresh(now=NOW + 700), 'observed')
        self.assertEqual(self.calls, 3)

    def test_interval_leaves_room_for_the_tick_and_the_app_refresh(self):
        self.assertLessEqual(ccq.REFRESH_INTERVAL + 60 + 60, ccq.MAX_AGE)

    def test_failure_waits_longer_and_keeps_the_cache(self):
        self.write(document(fetched=NOW - 1800))
        self.assertEqual(self.refresh(outcome='timed_out'), 'timed_out')
        self.assertEqual(self.refresh(now=NOW + 900), 'throttled')
        self.assertEqual(self.status()['windows'][0]['used_percent_min'], 40.0)
        self.assertEqual(self.refresh(now=NOW + 1900), 'observed')

    def test_nothing_is_launched_without_claude_ai_login(self):
        for data in (document(account=None), document(account=None) | {'primaryApiKey': 'sk-fixture'}):
            self.write(data)
            self.assertEqual(self.refresh(force=True), 'not_applicable')
        self.path.unlink()
        self.assertEqual(self.refresh(), 'not_applicable')
        self.assertEqual(self.calls, 0)

    def test_request_has_no_prompt_and_no_api_key(self):
        seen = {}

        def runner(command, root, env, prompt, timeout):
            seen.update(command=command, env=env, prompt=prompt)
            return 0, 'bruit\n' + usage_answer(rate_limits_available=True, rate_limits={'five_hour': None}), ''
        with patch.dict('os.environ', {'ANTHROPIC_API_KEY': 'sk-fixture', 'ANTHROPIC_BASE_URL': 'https://example.invalid'}):
            self.assertEqual(ccq.request_usage('/fixture/claude', runner=runner), 'observed')
        self.assertFalse([key for key in seen['env'] if key.startswith('ANTHROPIC')])
        self.assertEqual([json.loads(line)['type'] for line in seen['prompt'].splitlines()], ['control_request'])
        self.assertIn('--no-session-persistence', seen['command'])

    def test_unexpected_answers_are_never_observed(self):
        self.assertEqual(ccq.usage_status(usage_answer(rate_limits_available=False, rate_limits=None)), 'not_applicable')
        self.assertEqual(ccq.usage_status(usage_answer(rate_limits_available=True, rate_limits=None)), 'unavailable')
        self.assertEqual(ccq.usage_status('{"type":"result"}\n[]\nbruit'), 'no_answer')
        self.assertEqual(ccq.usage_status(json.dumps({'type': 'control_response', 'response': {
            'subtype': 'error', 'request_id': 'reprise-usage', 'error': 'x'}})), 'refused')

        def slow(*_):
            raise TimeoutError
        self.assertEqual(ccq.request_usage('/fixture/claude', runner=slow), 'timed_out')


class BannerLocaleTests(unittest.TestCase):
    def test_verified_french_free_markers_unchanged(self):
        import claude_quota_banner as banner
        self.assertEqual(banner.banner_hhmm("En pause depuis que votre utilisation gratuite est épuisée. "
                                            "Vous n'avez plus de messages gratuits jusqu'à 20:10")[:2], (20, 10))
        self.assertEqual(banner.VERIFIED_LOCALES, frozenset({'fr_free'}))

    def test_unverified_fallbacks_need_two_markers_of_one_locale(self):
        import claude_quota_banner as banner
        # Textes synthétiques : replis NON VÉRIFIÉS, pas des bandeaux réels.
        self.assertEqual(banner.banner_hhmm('5-hour limit reached · resets at 3:40 PM')[:2], (15, 40))
        self.assertEqual(banner.banner_hhmm('Limite de 5 heures atteinte · réinitialisation : 14:40')[:2], (14, 40))
        self.assertIsNone(banner.banner_hhmm('The shop is open until 08:00'))
        self.assertIsNone(banner.banner_hhmm('5-hour limit reached · resets at 13:40 PM'))


class SummaryTests(Base):
    def summary(self, code=None, desktop=None, refusal=None, now=NOW):
        return claude_quota.quota_summary(self.db, now=now, code=code if code is not None else {},
                                          desktop_log=desktop if desktop is not None else {}, refusal=refusal,
                                          desktop_usage={})

    def test_fresh_claude_code_is_displayed_with_plan_and_source(self):
        self.write(document())
        result = self.summary(code=self.status())
        self.assertEqual((result['status'], result['display'], result['plan']), ('ok', 'claude_code', 'pro'))
        self.assertEqual(result['source_label'], 'Claude Code · cache local')
        self.assertEqual(result['claude_code']['windows'][0]['remaining_percent'], 60.0)
        self.assertIn('non prouvée', result['claude_code']['correspondence_label'])
        self.assertEqual(json.loads(json.dumps(result)), result)  # sérialisable pour scheduler_meta
        # Champs nécessaires à la revalidation côté Swift à l'heure d'affichage.
        self.assertEqual(result['claude_code']['fetched_at'], NOW - 60)
        self.assertEqual(result['claude_code']['max_age_seconds'], 600)
        self.assertEqual(result['claude_code']['windows'][0]['used_percent'], 40.0)
        self.assertEqual(result['claude_code']['windows'][0]['resets_at'], NOW + 3600)

    def test_recent_refusal_wins_over_older_percentage(self):
        self.write(document(fetched=NOW - 1800))
        refusal = {'source': 'claude_code.transcript_429', 'source_label': 'Claude Code · refus 429 (transcript)',
                   'resets_at': NOW + 3000, 'observed_at': NOW - 60, 'rate_limit_type': 'five_hour'}
        result = self.summary(code=self.status(), refusal=refusal)
        self.assertEqual((result['status'], result['display'], result['resume_at']), ('blocked', 'refusal', NOW + 3000))
        desktop = {'event_status': 'recognized', 'deadline_status': 'current', 'resets_at': NOW + 900,
                   'source_observed_at': NOW - 30}
        result = self.summary(code=self.status(), desktop=desktop)
        self.assertEqual(result['refusal']['source_label'], 'Claude Desktop · journal')
        self.assertEqual(result['status'], 'blocked')

    def test_fresh_reading_newer_than_refusal_is_shown(self):
        self.write(document(fetched=NOW - 30))
        refusal = {'source': 'claude_code.transcript_429', 'source_label': 'x', 'resets_at': NOW + 3000,
                   'observed_at': NOW - 3600, 'rate_limit_type': 'five_hour'}
        self.assertEqual(self.summary(code=self.status(), refusal=refusal)['display'], 'claude_code')

    def test_api_key_never_displayed_as_desktop_quota(self):
        data = document(account=None)
        data['primaryApiKey'] = 'sk-fixture'
        self.write(data)
        refusal = {'source': 'claude_code.transcript_429', 'source_label': 'x', 'resets_at': NOW + 3000,
                   'observed_at': NOW - 60, 'rate_limit_type': 'five_hour'}
        result = self.summary(code=self.status(), refusal=refusal)
        self.assertTrue(result['claude_code']['paid_pool'])
        self.assertEqual(result['claude_code']['windows'], [])
        self.assertEqual((result['status'], result['display'], result['plan']), ('ok', 'unknown', 'unknown'))

    def test_free_account_falls_back_to_desktop_journal(self):
        self.write(document(org_type='fixture_free_tier', billing=None, cache=False))
        desktop = {'event_status': 'recognized', 'deadline_status': 'elapsed', 'resets_at': NOW - 60}
        result = self.summary(code=self.status(), desktop=desktop)
        self.assertEqual((result['display'], result['source_label']), ('desktop', 'Claude Desktop · journal'))
        self.assertEqual(result['status'], 'ok')
        nothing = self.summary(code=self.status())
        self.assertEqual((nothing['display'], nothing['source_label']), ('unknown', None))

    def test_desktop_usage_history_gives_fresh_gauges(self):
        # #612 : échantillons synthétiques {t (ms), org, u: {fh, sd}} ; le plus récent l'emporte.
        path = Path(self.folder.name) / 'plan-usage-history.json'
        path.write_text(json.dumps({'version': 1, 'samples': [
            {'t': (NOW - 900) * 1000, 'org': ORG_A, 'u': {'fh': 10, 'sd': 70}},
            {'t': (NOW - 120) * 1000, 'org': ORG_B, 'u': {'fh': 32, 'sd': 1}},
            {'t': 'x', 'u': {'fh': 99}}, 'bruit']}), encoding='utf-8')
        usage = ccq.desktop_usage(path, now=NOW)
        self.assertEqual(usage['fetched_at'], NOW - 120)
        self.assertEqual([(w['name'], w['state'], w['remaining_percent'], w['resets_at']) for w in usage['windows']],
                         [('five_hour', 'fresh', 68.0, None), ('seven_day', 'fresh', 99.0, None)])
        self.assertNotIn(ORG_B, json.dumps(usage))
        # Périmé : jamais de valeur actuelle, seulement le dernier relevé, à part, le temps de sa fenêtre.
        stale = ccq.desktop_usage(path, now=NOW + 3600)
        self.assertEqual([(w['state'], w['used_percent_last']) for w in stale['windows']],
                         [('last_known', 32.0), ('last_known', 1.0)])
        self.assertEqual({w['remaining_percent'] for w in stale['windows']}, {None})
        summary = claude_quota.quota_summary(self.db, now=NOW, code={}, desktop_log={}, refusal=None, desktop_usage=stale)
        self.assertEqual(summary['desktop_usage']['windows'][0]['used_percent_last'], 32.0)
        old = ccq.desktop_usage(path, now=NOW + 6 * 3600)
        self.assertEqual([w['state'] for w in old['windows']], ['unknown', 'last_known'])
        result = claude_quota.quota_summary(self.db, now=NOW, code={}, desktop_log={}, refusal=None, desktop_usage=usage)
        self.assertEqual(result['desktop_usage']['windows'][0]['used_percent'], 32.0)
        self.assertEqual(result['desktop_usage']['source_label'], 'Claude Desktop · historique d’usage')
        self.assertEqual(json.loads(json.dumps(result)), result)
        self.assertEqual(ccq.desktop_usage(Path(self.folder.name) / 'absent.json', now=NOW)['windows'], [])

    def test_unreadable_sources_never_raise(self):
        with patch.object(ccq, 'CLAUDE_JSON', Path(self.folder.name) / 'absent.json'), \
                patch.object(ccq, 'CLAUDE_PROJECTS', Path(self.folder.name) / 'absent'), \
                patch.object(ccq, 'DESKTOP_PLAN_USAGE', Path(self.folder.name) / 'absent-desktop.json'), \
                patch('claude_quota_log.LOG_PATH', str(Path(self.folder.name) / 'absent.log')):
            result = claude_quota.quota_summary(self.db, now=NOW)
        self.assertEqual((result['status'], result['display']), ('ok', 'unknown'))


if __name__ == '__main__':
    unittest.main()
