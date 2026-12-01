"""Micro-questions AFM (bras e/f du spike #328).

(e) MeTTa pilote l'AFM : l'AFM est un atome ancré (afm-classify, afm-contradicts) appelé depuis memory_pilot.metta ;
    les règles MeTTa choisissent quoi demander, les réponses entrent dans l'AtomSpace avec leur provenance,
    puis les règles M1–M4 arbitrent. L'AFM ne tranche jamais : il classe un tour et confirme une contradiction.
(f) Référence : une boucle Python pose exactement les mêmes micro-questions, puis memory_rules.run_reference.

L'énoncé d'un fait est le texte VERBATIM du tour (tronqué), jamais une reformulation AFM.
Cache obligatoire : (schéma, consigne, texte) -> réponse ; les deux bras partagent le cache, le nombre d'appels
et la latence AFM sont comptés à la première exécution.
"""
import hashlib
import json
import os
import subprocess
import time

import memory_rules as R

HERE = os.path.dirname(os.path.abspath(__file__))
FM = '/usr/bin/fm'
KINDS = ('interdit', 'correction', 'decision', 'consigne', 'incertain', 'question_ouverte')
ACKS = {'go', 'ok', 'oui', 'non', 'retry', 'rettry', 'continue', 'done', "c'est fait", 'reprends', 'alors?', 'ok?'}
CLASSIFY_I = ("Tu lis un seul tour d'un opérateur qui pilote un agent de code. Coche ce que CE tour contient. "
              "Ne réponds pas à la demande.")
CONTRA_I = "Tu compares deux énoncés d'une même session de travail. Ne réponds pas aux énoncés."
STMT_CHARS, SEG_CHARS = 400, 1200


class AFM:
    """use_case/guardrails (modèle system) entrent dans la clé de cache, sauf en mode par défaut (clés historiques)."""

    def __init__(self, cache_dir, use_case='general', guardrails='default'):
        self.cache_dir, self.calls, self.hits, self.seconds = cache_dir, 0, 0, 0.0
        self.use_case, self.guardrails, self.failures = use_case, guardrails, 0
        os.makedirs(cache_dir, exist_ok=True)

    def mode_prefix(self):
        if self.use_case == 'general' and self.guardrails == 'default':
            return ''
        return 'use-case=%s;guardrails=%s\0' % (self.use_case, self.guardrails)

    def ask(self, schema, instructions, text):
        key = hashlib.sha256((self.mode_prefix() + schema + '\0' + instructions + '\0' + text).encode()).hexdigest()
        path = os.path.join(self.cache_dir, key + '.json')
        if os.path.exists(path):
            self.hits += 1
            with open(path, encoding='utf-8') as fh:
                rec = json.load(fh)
            self.seconds += rec['latency_s']
            self.failures += rec['answer'] is None
            return rec['answer']
        mode = []
        if self.use_case != 'general':
            mode += ['--use-case', self.use_case]
        if self.guardrails != 'default':
            mode += ['--guardrails', self.guardrails]
        t0 = time.monotonic()
        try:
            out = subprocess.run([FM, 'respond', '--model', 'system', '--greedy', '--no-stream'] + mode +
                                 ['--schema', os.path.join(HERE, schema), '--instructions', instructions, text],
                                 capture_output=True, text=True, timeout=120)
        except subprocess.TimeoutExpired:      # ne jamais imprimer la commande : elle contient le tour
            out = subprocess.CompletedProcess([], 124, '', '')
        dt = time.monotonic() - t0
        self.calls += 1
        self.seconds += dt
        try:
            answer = json.loads(out.stdout) if out.returncode == 0 else None
        except ValueError:
            answer = None
        rec = {'latency_s': round(dt, 3), 'answer': answer}
        if answer is None:                     # diagnostic borné, sans le tour envoyé
            self.failures += 1
            msg = (out.stderr or out.stdout or '').strip().splitlines()[-1:] or ['']
            rec['error'] = 'exit_%s %s' % (out.returncode, msg[0].replace(text, '<tour>')[:200])
        with open(path + '.tmp', 'w', encoding='utf-8') as fh:
            json.dump(rec, fh, ensure_ascii=False)
        os.replace(path + '.tmp', path)
        return answer


def should_classify(unit):
    """Règle de sélection (identique à memory_pilot.metta) : tour opérateur non trivial."""
    seq, src, text = unit
    t = text.strip().lower()
    return src == 'operateur' and len(t) >= 15 and t not in ACKS


def classify(afm, text):
    return afm.ask('classify.schema.json', CLASSIFY_I, text[:SEG_CHARS])


def contradicts(afm, a, b):
    ans = afm.ask('contradict.schema.json', CONTRA_I, 'Énoncé A : %s\nÉnoncé B : %s' % (a, b))
    return bool(ans and ans.get('contradicts'))


def facts_from(cls, unit, scope, next_id):
    """Un tour classé donne au plus un fait : la première catégorie vraie dans l'ordre KINDS.

    Énoncé verbatim, provenance (portée, seq) conservée."""
    seq, src, text = unit
    kind = next((k for k in KINDS if cls and cls.get(k)), None)
    if kind is None:
        return []
    return [{'id': next_id, 'scope': scope, 'seq': seq, 'kind': kind,
             'statement': text.strip()[:STMT_CHARS], 'negated': bool(cls.get('negated')), 'source': 'operateur'}]


def lexical_opp_candidates(facts):
    return R.candidate_pairs(facts)


def drive_python(units, scope, afm):
    facts = []
    for u in units:
        if should_classify(u):
            facts += facts_from(classify(afm, u[2]), u, scope, len(facts) + 1)
    dup, cand = lexical_opp_candidates(facts)
    by = {f['id']: f for f in facts}
    opp = [(a, b) for a, b in cand if contradicts(afm, by[a]['statement'], by[b]['statement'])]
    return facts, dup, opp, R.run_reference(facts, dup, opp, R.horizon(facts))
