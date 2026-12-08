"""Tests du classement local des tours opérateur (#385).

Aucun appel réel à fm ni au relais : respond est toujours injecté.
"""
import contextlib
import io
import json
from pathlib import Path
import sys
import unittest
from unittest import mock

sys.path.insert(0, str(Path(__file__).parents[1]))
import checkpoint_completions as cc  # noqa: E402
import handoff_checkpoint as hc  # noqa: E402
import handoff_turn_rank as tr  # noqa: E402

BODY = ' '.join(['mot%d' % i for i in range(70)])          # ~ 450 caractères, sans motif protégé
IMPORTANT = 'Tour ancien important : ' + BODY
ORDINARY = 'Tour récent ordinaire : ' + BODY
PROTECTED = 'Ne merge jamais sans revue : ' + BODY
YES = json.dumps({'interdit': False, 'decision': True, 'consigne': False, 'correction': False,
                  'question_ouverte': False, 'incertain': False, 'negated': False})
NO = json.dumps({'interdit': False, 'decision': False, 'consigne': False, 'correction': False,
                 'question_ouverte': True, 'incertain': False, 'negated': False})


def events(*texts):
    return [{'seq': i + 1, 'role': 'operator', 'text': t} for i, t in enumerate(texts)]


def turn_states(checkpoint):
    return {t['seq']: t.get('reduced') for t in hc.parse(checkpoint)['turns']}


class Recorder:
    def __init__(self, important=()):
        self.important, self.seen = set(important), []

    def __call__(self, text):
        self.seen.append(text)
        return True if text in self.important else False


class BudgetOrderTest(unittest.TestCase):
    def full_len(self, evs):
        return len(hc.build(evs, source='s'))

    def test_never_called_under_budget(self):
        evs = events(IMPORTANT, ORDINARY)
        rec = Recorder()
        out = hc.build(evs, source='s', max_chars=self.full_len(evs) + 10, turn_priority=rec)
        self.assertEqual(rec.seen, [])
        self.assertEqual(out, hc.build(evs, source='s', max_chars=self.full_len(evs) + 10))
        hc.build(evs, source='s', turn_priority=rec)                        # sans budget
        self.assertEqual(rec.seen, [])

    def test_important_old_turn_shortened_after_recent_ordinary(self):
        evs = events(IMPORTANT, ORDINARY)
        budget = self.full_len(evs) - 50                                    # un seul raccourci suffit
        self.assertEqual(turn_states(hc.build(evs, source='s', max_chars=budget)),
                         {1: 'shortened', 2: None})                         # ordre actuel : le plus ancien
        out = hc.build(evs, source='s', max_chars=budget, turn_priority=Recorder({IMPORTANT}))
        self.assertEqual(turn_states(out), {1: None, 2: 'shortened'})
        self.assertIn(IMPORTANT, out)

    def test_step4_drops_ordinary_before_important(self):
        evs = events(IMPORTANT, ORDINARY)
        full = self.full_len(evs)
        budget = next(b for b in range(full, 0, -5)
                      if turn_states(hc.build(evs, source='s', max_chars=b)).get(1) == 'dropped')
        self.assertEqual(turn_states(hc.build(evs, source='s', max_chars=budget)),
                         {1: 'dropped', 2: 'shortened'})
        rec = Recorder({IMPORTANT})
        out = hc.build(evs, source='s', max_chars=budget, turn_priority=rec)
        self.assertEqual(turn_states(out), {1: 'shortened', 2: 'dropped'})
        self.assertEqual(sorted(rec.seen), sorted([IMPORTANT, ORDINARY]))  # un appel par tour (étapes 1 et 4)

    def test_protected_short_and_ack_turns_never_passed(self):
        evs = events(PROTECTED, 'court', 'OK', ORDINARY, IMPORTANT)
        rec = Recorder({IMPORTANT})
        hc.build(evs, source='s', max_chars=300, turn_priority=rec)         # tout est réduit
        self.assertEqual(sorted(rec.seen), sorted([ORDINARY, IMPORTANT]))

    def test_output_identical_without_or_unknown_priority(self):
        evs = events(PROTECTED, IMPORTANT, ORDINARY, IMPORTANT + ' bis', 'ok')
        full = self.full_len(evs)
        for budget in (None, full + 1, full - 50, full - 400, full - 900, 600, 200):
            base = hc.build(evs, source='s', max_chars=budget)
            self.assertEqual(base, hc.build(evs, source='s', max_chars=budget, turn_priority=lambda t: None))
            self.assertEqual(base, hc.build(evs, source='s', max_chars=budget, turn_priority=lambda t: False))
            self.assertEqual(hc.build_detailed(evs, source='s', max_chars=budget),
                             hc.build_detailed(evs, source='s', max_chars=budget, turn_priority=lambda t: None))


class ShouldClassifyTest(unittest.TestCase):
    def test_rules(self):
        for text in ('ok', '  OK  ', 'go', "c'est fait", 'continue', 'court', '   quatorze car   ', '', None):
            self.assertFalse(tr.should_classify(text), text)
        self.assertTrue(tr.should_classify('quinze caracter'))              # exactement 15
        self.assertTrue(tr.should_classify(ORDINARY))


class RankerTest(unittest.TestCase):
    def setUp(self):
        tr.clear_cache()
        self.addCleanup(tr.clear_cache)

    def responder(self, answers):
        calls = []

        def respond(instructions, text, *, schema_path=None, model=None, timeout=None):
            calls.append({'instructions': instructions, 'text': text, 'schema_path': schema_path,
                          'model': model, 'timeout': timeout})
            answer = answers.pop(0) if answers else YES
            if isinstance(answer, Exception):
                raise answer
            return answer
        return respond, calls

    def test_call_shape_and_cache(self):
        respond, calls = self.responder([YES])
        r = tr.Ranker(respond=respond, call_timeout=7)
        long_text = 'x' * 2000 + ' fin'
        self.assertIs(r(long_text), True)
        self.assertIs(r(long_text), True)
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0]['text'], long_text[:1200])
        self.assertEqual(calls[0]['model'], 'system')
        self.assertEqual(calls[0]['timeout'], 7)
        self.assertEqual(calls[0]['instructions'], tr.CLASSIFY_I)
        self.assertEqual(calls[0]['schema_path'], tr.SCHEMA)
        self.assertTrue(Path(tr.SCHEMA).is_file())
        r2 = tr.Ranker(respond=respond)                                    # cache partagé entre requêtes
        self.assertIs(r2(long_text), True)
        self.assertEqual(len(calls), 1)
        self.assertEqual(r.counters(), {'calls': 1, 'hits': 1, 'classified': 2, 'important': 2,
                                        'failures': 0, 'reason': None})
        self.assertEqual(r2.hits, 1)

    def test_not_important_and_short_texts(self):
        respond, calls = self.responder([NO])
        r = tr.Ranker(respond=respond)
        self.assertIs(r(ORDINARY), False)
        self.assertIsNone(r('ok'))
        self.assertEqual(len(calls), 1)
        self.assertEqual((r.classified, r.important), (1, 0))

    def test_failure_leaves_turn_unknown_and_ranking_continues(self):
        respond, calls = self.responder([RuntimeError('fm absent ' + ORDINARY), YES])
        r = tr.Ranker(respond=respond)
        self.assertIsNone(r(ORDINARY))
        self.assertIs(r(IMPORTANT), True)                                  # complété par l'AFM local
        self.assertEqual(len(calls), 2)
        self.assertEqual((r.failures, r.disabled, r.reason), (1, False, None))

    def test_disabled_after_consecutive_failures(self):
        boom = RuntimeError('fm absent ' + ORDINARY)
        respond, calls = self.responder([boom, YES, boom, boom, boom, YES])
        r = tr.Ranker(respond=respond)
        texts = ['texte numéro %d assez long' % i for i in range(6)]
        self.assertEqual([r(t) for t in texts], [None, True, None, None, None, None])
        self.assertEqual(len(calls), 5)                                    # un succès remet le compte à zéro
        self.assertEqual((r.failures, r.disabled), (4, True))
        self.assertEqual(r.reason, 'échec : RuntimeError')
        self.assertNotIn('mot1', r.reason)                                 # jamais le tour dans la cause

    def test_invalid_json_counts_as_failure(self):
        for bad in ('pas du json', '[]', json.dumps({'interdit': 'oui'}), None):
            tr.clear_cache()
            respond, calls = self.responder([bad, bad, bad, YES])
            r = tr.Ranker(respond=respond)
            self.assertEqual([r('texte numéro %d assez long' % i) for i in range(4)],
                             [None, None, None, None])
            self.assertEqual(len(calls), 3)
            self.assertEqual(r.reason, 'json invalide')

    def test_partial_ranking_kept_after_failure(self):
        respond, _calls = self.responder([YES, RuntimeError('x'), RuntimeError('x'), RuntimeError('x')])
        r = tr.Ranker(respond=respond)
        evs = events(IMPORTANT, *['Tour ordinaire %d : %s' % (i, BODY) for i in range(3)])
        budget = len(hc.build(evs, source='s')) - 300
        states = turn_states(hc.build(evs, source='s', max_chars=budget, turn_priority=r))
        self.assertFalse(states[1])                                        # classé important avant l'échec
        self.assertEqual(r.failures, 3)

    def test_call_timeout_capped_by_remaining_deadline(self):
        respond, calls = self.responder([])
        r = tr.Ranker(respond=respond, deadline_s=60, call_timeout=20)
        with mock.patch.object(tr.time, 'monotonic', return_value=100.0):
            r(ORDINARY)
        with mock.patch.object(tr.time, 'monotonic', return_value=152.0):
            r(IMPORTANT)
        with mock.patch.object(tr.time, 'monotonic', return_value=159.5):
            self.assertIsNone(r('texte numéro 9 assez long'))
        self.assertEqual([c['timeout'] for c in calls], [20, 8.0])
        self.assertEqual(r.reason, 'deadline')

    def test_parallel_calls_bounded_and_single_flight(self):
        import threading, time as _t
        active, peak, seen, mu = [0], [0], [], threading.Lock()
        def respond(instructions, text, schema_path=None, model=None, timeout=None):
            with mu:
                active[0] += 1; peak[0] = max(peak[0], active[0]); seen.append(text)
            _t.sleep(0.05)
            with mu:
                active[0] -= 1
            return YES
        texts = ['texte parallèle %d assez long' % i for i in range(6)] + ['texte parallèle 0 assez long'] * 3
        rankers = [tr.Ranker(respond=respond) for _ in range(3)]
        threads = [threading.Thread(target=rk.rank_many, args=(texts,)) for rk in rankers]
        for th in threads: th.start()
        for th in threads: th.join()
        self.assertLessEqual(peak[0], tr.PARALLEL)
        self.assertEqual(len(seen), 6)                                     # un seul calcul par texte
        self.assertEqual(rankers[0].rank_many(texts), [True] * len(texts))

    def test_waiter_counts_shared_failure(self):
        import threading
        for bad in (RuntimeError('x'), 'pas du json'):
            tr.clear_cache()
            started, release = threading.Event(), threading.Event()
            def respond(instructions, text, schema_path=None, model=None, timeout=None, bad=bad):
                started.set(); release.wait(5)
                if isinstance(bad, Exception):
                    raise bad
                return bad
            owner, waiter = tr.Ranker(respond=respond), tr.Ranker(respond=respond)
            out = {}
            th = threading.Thread(target=lambda: out.setdefault('owner', owner(ORDINARY)))
            th.start(); started.wait(5)
            tw = threading.Thread(target=lambda: out.setdefault('waiter', waiter(ORDINARY)))
            tw.start()
            import time as _t
            _t.sleep(0.2)                                                  # le second attend le calcul en cours
            release.set(); th.join(5); tw.join(5)
            self.assertEqual(out, {'owner': None, 'waiter': None})
            self.assertEqual((owner.failures, waiter.failures, waiter.calls), (1, 1, 0))

    def test_no_call_when_slot_wait_eats_deadline(self):
        respond, calls = self.responder([])
        r = tr.Ranker(respond=respond, deadline_s=60)
        clock = iter([100.0, 100.0, 159.5, 159.5])
        with mock.patch.object(tr.time, 'monotonic', side_effect=lambda: next(clock)):
            self.assertIsNone(r(ORDINARY))
        self.assertEqual((len(calls), r.reason), (0, 'deadline'))
        self.assertTrue(tr._SLOTS.acquire(blocking=False) and tr._SLOTS.acquire(blocking=False))
        tr._SLOTS.release(); tr._SLOTS.release()                           # créneaux rendus

    def test_max_calls(self):
        respond, calls = self.responder([])
        r = tr.Ranker(respond=respond, max_calls=2)
        results = [r('texte numéro %d assez long' % i) for i in range(4)]
        self.assertEqual(results, [True, True, None, None])
        self.assertEqual((len(calls), r.reason), (2, 'max_calls'))
        self.assertIs(r('texte numéro 0 assez long'), True)                # le cache reste servi

    def test_deadline(self):
        respond, calls = self.responder([])
        r = tr.Ranker(respond=respond, deadline_s=10)
        with mock.patch.object(tr.time, 'monotonic', return_value=100.0):
            self.assertIs(r(ORDINARY), True)
        with mock.patch.object(tr.time, 'monotonic', return_value=111.0):
            self.assertIsNone(r(IMPORTANT))
        self.assertEqual((len(calls), r.reason), (1, 'deadline'))

    def test_only_system_model(self):
        for model in ('pcc', 'auto', ''):
            with self.assertRaises(ValueError):
                tr.Ranker(model=model)

    def test_cache_bounded(self):
        respond, _calls = self.responder([])
        with mock.patch.object(tr, 'CACHE_MAX', 3):
            r = tr.Ranker(respond=respond, max_calls=10)
            for i in range(5):
                r('texte numéro %d assez long' % i)
            self.assertEqual(len(tr._CACHE), 3)


class CompletionsTurnRankTest(unittest.TestCase):
    TRIGGER = {'role': 'user', 'content': 'You are now acting as a compaction engine. Summarize.'}

    def setUp(self):
        tr.clear_cache()
        self.addCleanup(tr.clear_cache)

    def messages(self):
        # Les messages user du fil sont des consignes du demandeur (rang 2) : seuls les tours
        # opérateur d'un checkpoint réinjecté sont candidats au classement.
        previous = hc.build(events(IMPORTANT, ORDINARY), source='op')
        return [{'role': 'user', 'content': previous}, {'role': 'user', 'content': 'Suite de la tâche.'},
                self.TRIGGER]

    def test_none_by_default_no_ranker(self):
        with mock.patch.object(cc.turn_rank_module, 'Ranker', side_effect=AssertionError('aucun Ranker')):
            cc.build_checkpoint(self.messages(), 600)

    def test_system_passes_ranker_and_logs_counters(self):
        seen = []

        def respond(instructions, text, **kwargs):
            seen.append(text)
            return YES if text.startswith('Tour ancien') else NO
        real = tr.Ranker
        err = io.StringIO()
        with mock.patch.object(cc.turn_rank_module, 'Ranker', lambda: real(respond=respond)), \
                contextlib.redirect_stderr(err):
            full = len(cc.build_checkpoint(self.messages(), 10 ** 6))
            out = cc.build_checkpoint(self.messages(), full - 50, turn_rank='system')
        self.assertEqual(sorted(seen), sorted([IMPORTANT, ORDINARY]))
        self.assertEqual(turn_states(out), {1: None, 2: 'shortened'})
        lines = [json.loads(l) for l in err.getvalue().splitlines() if l.strip()]
        self.assertEqual(lines, [{'turn_rank': {'calls': 2, 'hits': 0, 'classified': 2, 'important': 1,
                                                'failures': 0, 'reason': None}}])

    def test_system_no_line_without_calls(self):
        err, seen, real = io.StringIO(), [], tr.Ranker
        with mock.patch.object(cc.turn_rank_module, 'Ranker',
                               lambda: real(respond=lambda *a, **k: seen.append(a) or YES)), \
                contextlib.redirect_stderr(err):
            cc.build_checkpoint(self.messages(), 10 ** 6, turn_rank='system')   # sous le budget
        self.assertEqual((seen, err.getvalue()), ([], ''))

    def test_ranker_instance_passed_as_turn_priority(self):
        with mock.patch.object(cc.hc, 'build_detailed', wraps=hc.build_detailed) as bd:
            with mock.patch.object(tr.Ranker, '__call__', return_value=None):
                cc.build_checkpoint(self.messages(), 10 ** 6, turn_rank='system')
            self.assertIsInstance(bd.call_args.kwargs['turn_priority'], tr.Ranker)
            cc.build_checkpoint(self.messages(), 10 ** 6)
            self.assertIsNone(bd.call_args.kwargs['turn_priority'])

    def test_dsh_user_messages_are_ranked_at_step_3_issue_385(self):
        # Chemin DSH réel : les messages user du fil vont dans requester (étape 3), sans
        # protection lexicale ; le classement local y décide de l'ordre de raccourcissement.
        msgs = [{'role': 'user', 'content': IMPORTANT}, {'role': 'user', 'content': ORDINARY}, self.TRIGGER]
        seen, real = [], tr.Ranker

        def respond(instructions, text, **kwargs):
            seen.append(text)
            return YES if text.startswith('Tour ancien') else NO
        with mock.patch.object(cc.turn_rank_module, 'Ranker', lambda: real(respond=respond)), \
                contextlib.redirect_stderr(io.StringIO()):
            full = len(cc.build_checkpoint(msgs, 10 ** 6))
            plain = cc.build_checkpoint(msgs, full - 50)
            ranked = cc.build_checkpoint(msgs, full - 50, turn_rank='system')
        states = lambda out: [t.get('reduced') for t in hc.parse(out)['requester']]
        self.assertEqual(states(plain), ['shortened', None])     # sans classement : le plus ancien part
        self.assertEqual(states(ranked), [None, 'shortened'])    # avec : l'important ancien est gardé
        self.assertEqual(sorted(seen), sorted([IMPORTANT, ORDINARY]))

    def test_lexical_motif_counts_as_important_without_model_call_issue_385(self):
        decided = 'On garde la branche dev, décision définitive : ' + BODY
        msgs = [{'role': 'user', 'content': decided}, {'role': 'user', 'content': ORDINARY}, self.TRIGGER]
        seen, real = [], tr.Ranker
        with mock.patch.object(cc.turn_rank_module, 'Ranker',
                               lambda: real(respond=lambda i, text, **k: seen.append(text) or NO)), \
                contextlib.redirect_stderr(io.StringIO()):
            full = len(cc.build_checkpoint(msgs, 10 ** 6))
            out = cc.build_checkpoint(msgs, full - 50, turn_rank='system')
        self.assertEqual([t.get('reduced') for t in hc.parse(out)['requester']], [None, 'shortened'])
        self.assertEqual(seen, [ORDINARY])                       # le tour lexical n'est pas soumis

    def test_cli_refuses_other_models(self):
        with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            cc.main(['--turn-rank', 'pcc'])
        with self.assertRaises(ValueError):
            cc.build_checkpoint(self.messages(), 10 ** 6, turn_rank='pcc')


if __name__ == '__main__':
    unittest.main()
