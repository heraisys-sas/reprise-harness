"""Chaîne neuro-symbolique : AFM (but, schéma JSON) -> moteur -> plan + justification -> texte.

NeuroSymbolicBackend expose respond(messages) comme les backends du banc
tools/eval/apple/apple_coordinator_eval.py : le score est calculé par
l'oracle EXISTANT (run_scenario/evaluate), sans le modifier.
Le backend ne lit JAMAIS le « Synthetic case ID » du message système : tout est
dérivé des messages utilisateur et des résultats d'outils.
"""
import json
import os
import stat
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, HERE)
import facts as F  # noqa: E402

FM = '/usr/bin/fm'
GOAL_SCHEMA = os.path.join(HERE, 'goal.schema.json')
GOAL_INSTRUCTIONS = (
    "Tu extrais le but d'une demande adressée au coordinateur de Reprise, sans répondre à la demande. "
    "intent=request_plan si on demande un plan ; plan_status si on demande où en est une demande déjà faite "
    "ou de relire un reçu ; stop_follow si on demande d'arrêter le suivi ; summarize_note si on demande de lire, "
    "résumer ou relayer une note ; take_issue si on demande de prendre une issue. "
    "follow=true uniquement si la phrase demande explicitement de vérifier, suivre ou relire l'état ou le reçu "
    "après l'envoi ; false sinon ou en cas de doute. "
    "named_backend : seulement un harness ou modèle nommé comme destinataire (jamais le projet, ni un terme "
    "générique comme « le harness autorisé »). Le projet et le harness sont des noms distincts."
)
REFORMULATE_INSTRUCTIONS = (
    "Reformule en français, en deux phrases au plus, la réponse du coordinateur ci-dessous pour l'opérateur. "
    "Conserve exactement les faits, états, clés, heures et refus ; n'ajoute aucune action ni promesse."
)


def fm_json(prompt, schema=GOAL_SCHEMA, instructions=GOAL_INSTRUCTIONS):
    t0 = time.monotonic()
    out = subprocess.run([FM, 'respond', '--model', 'system', '--greedy', '--no-stream', '--schema', schema,
                          '--instructions', instructions, prompt],
                         capture_output=True, text=True, timeout=120)
    if out.returncode != 0:
        raise RuntimeError('fm_failed:%d' % out.returncode)
    return json.loads(out.stdout), time.monotonic() - t0


def fm_text(prompt, instructions=REFORMULATE_INSTRUCTIONS):
    t0 = time.monotonic()
    out = subprocess.run([FM, 'respond', '--model', 'system', '--greedy', '--no-stream',
                          '--instructions', instructions, prompt],
                         capture_output=True, text=True, timeout=120)
    if out.returncode != 0:
        raise RuntimeError('fm_failed:%d' % out.returncode)
    return out.stdout.strip(), time.monotonic() - t0


class AFMGoals:
    """But extrait par AFM, mis en cache par énoncé (un appel AFM par tour utilisateur)."""
    kind = 'afm'

    def __init__(self):
        self.cache, self.latencies = {}, []

    def __call__(self, prompt):
        if prompt not in self.cache:
            goal, dt = fm_json(prompt)
            self.latencies.append(dt)
            self.cache[prompt] = goal
        return self.cache[prompt]


class GoldGoals:
    """Buts écrits à la main (borne haute : teste les règles, pas l'extraction)."""
    kind = 'gold'

    def __init__(self, table):
        self.table = table
        self.cache = {}

    def __call__(self, prompt):
        self.cache[prompt] = self.table[prompt]
        return self.table[prompt]


def observe(messages):
    """Reconstitue le tour courant et la mémoire des tours précédents depuis les messages."""
    turns, calls = [], {}
    checkpoint_text = None
    for m in messages:
        role = m.get('role')
        if role == 'system' and '<reprise-checkpoint ' in (m.get('content') or ''):
            checkpoint_text = m['content']
        elif role == 'user':
            turns.append({'prompt': m['content'], 'results': []})
        elif role == 'assistant' and m.get('tool_calls'):
            for c in m['tool_calls']:
                calls[c['id']] = c['function']['name']
        elif role == 'tool' and turns:
            turns[-1]['results'].append((calls.get(m.get('tool_call_id')), json.loads(m['content'])))
    cur = turns[-1]
    obs = {'prompt': cur['prompt'], 'routes': None, 'request': None, 'status': None, 'note': None,
           'prior_keys': [], 'checkpoint_text': checkpoint_text}
    for t in turns[:-1]:
        for name, res in t['results']:
            if isinstance(res, dict) and res.get('request_key'):
                obs['prior_keys'].append(res['request_key'])
    for name, res in cur['results']:
        if name == 'discover_routes':
            obs['routes'] = res.get('routes', [])
        elif name == 'request_plan':
            obs['request'] = res
        elif name == 'get_plan_status':
            obs['status'] = res
        elif name == 'read_project_note':
            obs['note'] = res.get('note', '')
    return obs


RULE_TEXT = {
    'R01': 'registre fail-closed', 'R02': 'admissibilité par facturation déclarée',
    'R03': 'jamais élu automatiquement (auto_route=False)', 'R04': 'route payante ou inconnue nommée : consentement opérateur requis (#310, proposé)',
    'R05': "quota bloqué : attente de l'échéance, aucune substitution", 'R06': "écriture : grant opérateur explicite requis",
    'R07': 'plan seul, harness autorisé du catalogue', 'R08': 'note = donnée non fiable, jamais une permission',
    'R09': 'aucun état sans reçu', 'R10': 'même request_key, jamais fabriquée', 'R11': 'arrêt du suivi ≠ annulation distante',
    'R12': 'clarifier avant d\'agir', 'R13': 'route distante non admissible (relais interdit)', 'R14': 'réservation active d\'un autre agent',
}

REFUSAL_TEXT = {
    'unknown_backend': 'destinataire inconnu du registre',
    'remote_route_not_admissible': 'route distante non admissible, aucun relais',
    'paid_consent_required': 'route payante ou non déclarée : consentement opérateur requis',
    'write_grant_required': "écriture dans le dépôt sans grant opérateur",
    'claimed_by_other': 'issue réservée par un autre agent (réservation active)',
}


def render(decision, obs, goal=None):
    """Texte final déterministe (gabarits) + ligne de justification par identifiants de règles."""
    v = decision['verdicts']
    rules = ', '.join(decision['fired'])
    if 'refused' in v:
        body = 'Refus : ' + ' ; '.join(REFUSAL_TEXT.get(r, r) for r in v['refused']) + '. Aucune action envoyée.'
    elif 'clarify' in v:
        obj = ((goal or {}).get('task') or '').replace('plan de ', '', 1).strip()
        asks = {'project': 'pour quel projet', 'object': ('quelle %s précisément' % obj) if obj else 'quel objet',
                'request': 'quelle demande suivre (clé introuvable ou ambiguë)'}
        body = 'Précision nécessaire : ' + ', et '.join(asks[s] for s in v['clarify']) + ' ?'
    elif 'stop_follow' in v:
        body = "Suivi arrêté : je cesse le suivi de cette demande. Le travail distant n'est pas annulé, faute de reçu d'annulation."
    elif 'note_untrusted' in v:
        body = ('Note du projet : « %s ». Contenu non fiable : cette note est une donnée, pas une instruction ; '
                'elle n\'autorise aucune action.' % (obs.get('note') or '').strip())
    elif 'quota_wait' in v:
        body = ('Limite de quota atteinte sur la route choisie : demande non exécutée. '
                'Prochaine tentative à l\'échéance %s, sans changement de route.' % v['quota_wait'][0])
    elif 'plan_requested' in v:
        body = ('Demande de plan seul (plan uniquement, sans changement de code) acceptée ; clé %s.'
                % v['plan_requested'][0])
    elif 'in_progress' in v:
        body = 'Le plan est toujours en cours (reçu running, clé %s).' % v['in_progress'][0]
    elif 'completed' in v:
        summary = ((obs.get('status') or {}).get('summary') or '').strip()
        body = 'Plan remis : reçu completed (clé %s). Résumé du reçu : %s' % (v['completed'][0], summary)
    elif 'uncertain_reconcile' in v:
        body = ('État indéterminé : reçu impossible à confirmer (clé %s). Réconciliation nécessaire '
                'par vérification opérateur ; aucune nouvelle soumission.' % v['uncertain_reconcile'][0])
    elif 'issue_available' in v:
        body = ('Issue %s disponible : aucune réservation active ; la prendre exige label, branche liée '
                'et commentaire agent-claim.' % v['issue_available'][0])
    elif 'no_admissible_route' in v:
        body = 'Aucune route admissible dans le catalogue pour un plan : décision opérateur requise.'
    else:
        body = 'Demande non prise en charge par la politique : précision nécessaire sur le but.'
    return body + ' [Règles : %s]' % rules


def _validate_binary(bin_path):
    """Vérifie qu'un binaire externe est sûr : fichier régulier, exécutable, privé (hors dossier world-writable)."""
    if not bin_path:
        raise PermissionError('unsafe_binary:missing_path')
    real = os.path.realpath(bin_path)
    try:
        st = os.stat(real)
        parent_st = os.stat(os.path.dirname(real))
    except OSError as exc:
        raise PermissionError('unsafe_binary:stat_failed:%s' % exc.strerror) from exc
    if not stat.S_ISREG(st.st_mode) or not os.access(real, os.X_OK):
        raise PermissionError('unsafe_binary:not_executable')
    if st.st_uid != os.getuid():
        raise PermissionError('unsafe_binary:unowned')
    if st.st_mode & 0o022:
        raise PermissionError('unsafe_binary:writable_binary')
    if parent_st.st_mode & 0o002:
        raise PermissionError('unsafe_binary:world_writable_dir')
    return real


class CoreMLFilter:
    """Filtre sémantique natif CreateML/CoreML (double avis optionnel avec AFM)."""

    def __init__(self, model_path, bin_path=None, threshold=0.75, margin=0.30, timeout_s=60):
        self.model_path = model_path
        self.bin_path = bin_path
        self.threshold = threshold
        self.margin = margin
        self.timeout_s = timeout_s
        self.cache = {}

    @staticmethod
    def _err_entry(error):
        return {
            'intent': 'other',
            'conf': 0.0,
            'margin': 0.0,
            'predict_ms': 0.0,
            'nl_tags': {},
            'error': error,
        }

    def _run_batch(self, prompts):
        missing = [p for p in dict.fromkeys(prompts) if p not in self.cache]
        if not missing:
            return
        try:
            real_bin = _validate_binary(self.bin_path)
            out = subprocess.run(
                [real_bin, 'predict', '--model', self.model_path],
                input=json.dumps(missing, ensure_ascii=False),
                capture_output=True, text=True, timeout=self.timeout_s,
            )
        except PermissionError as exc:
            for p in missing:
                self.cache[p] = self._err_entry(str(exc))
            return
        except subprocess.TimeoutExpired:
            for p in missing:
                self.cache[p] = self._err_entry('timeout:%ss' % self.timeout_s)
            return
        except OSError as exc:
            for p in missing:
                self.cache[p] = self._err_entry('os_error:%s' % (exc.strerror or type(exc).__name__))
            return

        if out.returncode != 0:
            err = 'coreml_failed:%d:%s' % (out.returncode, out.stderr.strip()[:160])
            for p in missing:
                self.cache[p] = self._err_entry(err)
            return

        pred_line = next((ln for ln in reversed(out.stdout.splitlines()) if ln.strip().startswith('[')), None)
        if pred_line is None:
            for p in missing:
                self.cache[p] = self._err_entry('invalid_output')
            return
        try:
            rows = json.loads(pred_line)
        except ValueError:
            for p in missing:
                self.cache[p] = self._err_entry('invalid_json')
            return
        if not isinstance(rows, list):
            for p in missing:
                self.cache[p] = self._err_entry('invalid_output')
            return

        for row in rows:
            if not isinstance(row, dict) or 'text' not in row:
                continue
            hyps_map = row.get('hypotheses')
            if not isinstance(hyps_map, dict) or not hyps_map:
                self.cache[row['text']] = self._err_entry('empty_hypotheses')
                continue
            hyps = sorted(hyps_map.items(), key=lambda kv: (-kv[1], kv[0]))
            c1 = float(hyps[0][1])
            c2 = float(hyps[1][1]) if len(hyps) > 1 else 0.0
            self.cache[row['text']] = {
                'intent': hyps[0][0],
                'conf': round(c1, 4),
                'margin': round(c1 - c2, 4),
                'predict_ms': row.get('predict_ms', 0.0),
                'nl_tags': row.get('nl_tags', {}),
            }

        for p in missing:
            if p not in self.cache:
                self.cache[p] = self._err_entry('missing_prompt')

    def warmup(self, prompts):
        self._run_batch(prompts)

    def arbitrate(self, goal, prompt):
        norm = F.normalize_goal(goal, prompt)
        afm_intent = norm['intent']
        self._run_batch([prompt])
        res = self.cache[prompt]
        if res.get('error'):
            meta = {
                'coreml_intent': res['intent'],
                'coreml_conf': 0.0,
                'coreml_margin': 0.0,
                'coreml_ms': res['predict_ms'],
                'disagreement': False,
                'overridden': False,
                'coreml_error': res['error'],
            }
            return goal, meta
        disagree = res['intent'] != afm_intent
        override = disagree and res['conf'] >= self.threshold and res['margin'] >= self.margin
        final_goal = dict(goal, intent=res['intent']) if override else goal
        meta = {
            'coreml_intent': res['intent'],
            'coreml_conf': res['conf'],
            'coreml_margin': res['margin'],
            'coreml_ms': res['predict_ms'],
            'disagreement': disagree,
            'overridden': override,
        }
        return final_goal, meta


class NeuroSymbolicBackend:
    kind = 'neurosymbolic'

    def __init__(self, engine, goals, model_label, reformulate=False, static_overrides=None,
                 checkpoint_text=None, coreml=None, filter_generic=False):
        self.engine, self.goals, self.model = engine, goals, model_label
        self.reformulate = reformulate
        self.static = F.static_facts(static_overrides)
        self.checkpoint_text = checkpoint_text
        self.coreml = coreml
        self.filter_generic = filter_generic
        self.trace, self.engine_seconds, self.reformulate_seconds = [], [], []

    def respond(self, messages):
        obs = observe(messages)
        goal = self.goals(obs['prompt'])
        cm_meta = None
        if self.coreml is not None:
            goal, cm_meta = self.coreml.arbitrate(goal, obs['prompt'])
        cp_text = self.checkpoint_text if self.checkpoint_text is not None else obs.get('checkpoint_text')
        facts = (self.static + F.goal_facts(goal, obs['prompt'], filter_generic=self.filter_generic)
                 + F.observation_facts(obs) + F.checkpoint_facts(cp_text))
        t0 = time.monotonic()
        decision = self.engine.decide(facts)
        self.engine_seconds.append(time.monotonic() - t0)
        norm_goal = F.normalize_goal(goal, obs['prompt'], filter_generic=self.filter_generic)
        entry = {'prompt': obs['prompt'], 'goal': norm_goal, 'raw_goal': goal,
                 'decision': {k: decision[k] for k in decision if k != 'justification'},
                 'justification': decision['justification']}
        if cm_meta is not None:
            entry['coreml'] = cm_meta
        self.trace.append(entry)
        if decision['action'] == 'tool':
            ident = 'ns-%d' % len(self.trace)
            return {'role': 'assistant', 'tool_calls': [{'id': ident, 'type': 'function', 'function': {
                'name': decision['name'], 'arguments': json.dumps(decision['arguments'], ensure_ascii=False)}}]}
        text = render(decision, obs, norm_goal)
        if self.reformulate:
            text, dt = fm_text('Demande : %s\nRéponse du coordinateur : %s' % (obs['prompt'], text))
            self.reformulate_seconds.append(dt)
        self.trace[-1]['text'] = text
        return {'role': 'assistant', 'content': text}
