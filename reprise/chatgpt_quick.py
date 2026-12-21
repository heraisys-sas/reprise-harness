#!/usr/bin/env python3
"""Durable ChatGPT admission endpoint (backend 'chatgpt', issue #152).

V1 consultative (expertise/review only): the bridge admits the task durably,
then the delivery to the local ChatGPT app happens over a channel that is
still indeterminate (local plugin/stdio/loopback). Nothing here claims a
delivery proof.

Invariant « arrivé ≠ traité » : an admission only records that a submission
was attempted (delivery='attempted'); the roundtrip is closed by the holder's
response capture (chatgpt_desktop_pipe: ws.chatgpt.com turn-complete evidence
+ anchored rendered-conversation read), not by any ChatGPT-side action:
ChatGPT Desktop has no Reprise MCP tools. The TaskStore keeps the submission
registry and may record an attribution complement, never a loop condition. A
submission already attempted is never resent: idempotence is absolute,
recovery goes through reprise_requests or an explicit operator reconciliation.
"""
from delegation_limits import QUESTION_MAX_CHARS
import hashlib
import json
import sqlite3
import time
import weakref
from pathlib import Path

import chatgpt_desktop_pipe
import sqlite_wal_kit
from delegation_store import file_evidence
from desktop_task_store import TaskStore, bounded

CHATGPT_TASK_INSTRUCTION = ('Reprise consultative question (request_key={key}). '
                            'ChatGPT has no Reprise tools: answer directly in this '
                            'conversation — the reply is captured from it by the Reprise '
                            'holder. End your answer with the exact line '
                            + chatgpt_desktop_pipe.REPLY_SENTINEL + '. '
                            'Question:\n\n')

MAX_QUESTION_CHARS = QUESTION_MAX_CHARS
ALLOWED_SUBMISSION_KEYS = {'question', 'kind', 'level', 'paths', 'request_key', 'before_evidence'}


def _close_endpoint_resources(tasks, db):
    """Niveau module : idempotent, avalé si déjà fermé."""
    for resource in (tasks, db):
        try:
            resource.close()
        except Exception:
            pass


class Endpoint:
    """Channel-independent durable ledger: table chatgpt_submissions + TaskStore roundtrip."""

    def __init__(self, state, project_root):
        root = Path(project_root).resolve(strict=True)
        if not root.is_dir():
            raise ValueError('Project directory required')
        self.root = root
        self.scope = str(root)
        state = Path(state)
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = sqlite3.connect(sqlite_wal_kit.private_file(state/'chatgpt.sqlite'), timeout=2)
        try:
            sqlite_wal_kit.prepare_channel_db(self.db, 'chatgpt_quick', 1)
        except BaseException:
            self.db.close()
            raise
        with self.db:
            self.db.execute('''CREATE TABLE IF NOT EXISTS chatgpt_submissions(
                scope TEXT NOT NULL, request_key TEXT NOT NULL, prompt TEXT NOT NULL,
                delivery TEXT, dispatch_receipt TEXT,
                before_evidence TEXT, after_evidence TEXT,
                needs_review INTEGER NOT NULL DEFAULT 0,
                admitted_at REAL NOT NULL, PRIMARY KEY(scope, request_key))''')
        # Roundtrip registry reused as-is: get_task/submit_result with claim barrier.
        self.tasks = TaskStore(state, root)
        # Niveau module + ressources capturées (ni self ni méthode liée, qui
        # retiendraient l'Endpoint et empêcheraient le finalizer de tourner).
        weakref.finalize(self, _close_endpoint_resources, self.tasks, self.db)

    def close(self):
        self.tasks, tasks = None, self.tasks
        if tasks is not None:
            tasks.close()
        self.db.close()

    def _replay_admission(self, request_key, prompt):
        """Return an immutable prior receipt without redispatching a prompt.

        Historical 'admitted' ledger rows represent a crash between two local
        projection writes, not proof that a model was ever invoked.
        """
        row = self.db.execute('''SELECT delivery, needs_review, prompt, dispatch_receipt
            FROM chatgpt_submissions WHERE scope=? AND request_key=?''',
            (self.scope, request_key)).fetchone()
        if row is None:
            raise ValueError('Missing ChatGPT admission ledger')
        if row[2] != prompt:
            raise ValueError('Request identity conflict')
        task = self.tasks._row(request_key)
        if task is None or task[0] != prompt:
            raise ValueError('Admission ledger conflicts with TaskStore')
        if row[0] == 'admitted':
            # Repair a pre-v2 split write. This is a local projection only: no
            # prompt is delivered, no new attempt is made, no result is erased.
            with self.db:
                self.db.execute('''UPDATE chatgpt_submissions SET delivery='attempted',
                    dispatch_receipt=COALESCE(dispatch_receipt, ?)
                    WHERE scope=? AND request_key=? AND delivery='admitted' ''',
                    (json.dumps({'stage': 'admitted', 'channel': 'indeterminate'}),
                     self.scope, request_key))
            row = self.db.execute('''SELECT delivery,needs_review,prompt,dispatch_receipt
                FROM chatgpt_submissions WHERE scope=? AND request_key=?''',
                (self.scope, request_key)).fetchone()
        stored = None
        if row[3]:
            try:
                stored = json.loads(row[3])
            except ValueError:
                stored = None
        return {'status': 'finished', 'request_key': request_key,
                'delivery': row[0] or 'admitted', 'resent': False,
                'admission_only': True, 'needs_review': bool(row[1]),
                'dispatch_receipt': stored}

    def submit(self, args):
        if not isinstance(args, dict) or args.keys() - ALLOWED_SUBMISSION_KEYS:
            raise ValueError('Invalid ChatGPT submission arguments')
        question = args.get('question')
        if not isinstance(question, str) or not question.strip() or len(question) > MAX_QUESTION_CHARS:
            raise ValueError('Invalid question')
        request_key = args.get('request_key')
        bounded(request_key, 'request_key', 128)
        kind = args.get('kind', 'expertise')
        level = args.get('level', 'standard')
        paths = args.get('paths')
        prompt = CHATGPT_TASK_INSTRUCTION.format(key=json.dumps(request_key)) + '\n\n' + question
        row = self.db.execute('SELECT 1 FROM chatgpt_submissions WHERE scope=? AND request_key=?',
                              (self.scope, request_key)).fetchone()
        if row:
            return self._replay_admission(request_key, prompt)
        before = args.get('before_evidence')
        if before is None:
            before = file_evidence(self.root, paths)
        # Validate the ledger's JSON payload before the TaskStore commit.
        # Otherwise a serialization failure leaves a ghost admitted task.
        before_json = json.dumps(before)
        # The TaskStore commits first and is idempotent on (request_key,prompt).
        # A crash before the ledger insert can be retried without redispatch;
        # a reused key with a different prompt is a hard identity conflict.
        self.tasks.admit(request_key, prompt)
        # Both admission and its "attempted" projection are one SQLite write:
        # there is no crash window leaving a new row stuck in "admitted".
        # Attempted means durable local admission, NOT transport delivery.
        with self.db:
            inserted = self.db.execute(
                '''INSERT OR IGNORE INTO chatgpt_submissions VALUES (?,?,?,?,?,?,?,0,?)''',
                (self.scope, request_key, prompt, 'attempted',
                 json.dumps({'stage': 'admitted', 'channel': 'indeterminate'}),
                 before_json, None, time.time())).rowcount
        if not inserted:
            # A second process may have won the insertion after our SELECT.
            # Its prompt is immutable; never report success for a different one.
            return self._replay_admission(request_key, prompt)
        after = file_evidence(self.root, paths)
        needs_review = after != before
        if needs_review:
            with self.db:
                self.db.execute('UPDATE chatgpt_submissions SET after_evidence=?, needs_review=1 WHERE scope=? AND request_key=?',
                                (json.dumps(after), self.scope, request_key))
        return {'status': 'finished', 'request_key': request_key, 'delivery': 'attempted',
                'resent': False, 'admission_only': True, 'needs_review': needs_review,
                'kind': kind, 'level': level,
                'return_channel': "the holder's captured response (ws.chatgpt.com turn-complete + anchored rendered-conversation read) — no ChatGPT-side action",
                'channel': 'holder CDP pipe (profil dédié)',
                'automatic_fallback': False}

    def mark_acknowledged(self, request_key, attempt_id, answer_sha256):
        """One-way delivery projection attempted→acknowledged (issue #156).

        Seule écriture de livraison venant de l'Endpoint ; le résultat immuable
        vit dans le TaskStore (preuve de complétion), ici on ne projette que la
        livraison. Idempotent : un acknowledged n'est jamais rétrogradé, un
        re-acknowledged identique est un no-op.
        """
        from desktop_task_store import bounded
        bounded(request_key, 'request_key', 128)
        bounded(attempt_id, 'attempt_id', 128)
        if not isinstance(answer_sha256, str) or len(answer_sha256) != 64:
            raise ValueError('Invalid answer sha256')
        # attempt_id must be the one the TaskStore actually issued (logical
        # possession proof): never trust a caller-supplied attempt blindly.
        task = self.tasks._row(request_key)
        if task is None or task[3] != attempt_id:
            raise ValueError('Attempt does not own project task')
        if task[4] is None:
            raise ValueError('Task result is not recorded')
        if hashlib.sha256(task[4].encode()).hexdigest() != answer_sha256:
            raise ValueError('Answer sha256 does not match recorded task result')
        # Idempotence check BEFORE any write: identical acknowledged receipt is a
        # no-op; a DIFFERENT attempt on an acknowledged delivery is refused.
        row = self.db.execute('SELECT delivery, dispatch_receipt FROM chatgpt_submissions WHERE scope=? AND request_key=?',
                              (self.scope, request_key)).fetchone()
        if row and row[0] == 'acknowledged':
            receipt = json.loads(row[1]) if row[1] else {}
            if receipt.get('attempt_id') != attempt_id or receipt.get('answer_sha256') != answer_sha256:
                raise ValueError('Acknowledged with a different receipt')
            return {'request_key': request_key, 'delivery': 'acknowledged', 'changed': False}
        with self.db:
            cursor = self.db.execute(
                '''UPDATE chatgpt_submissions SET delivery='acknowledged', dispatch_receipt=?
                WHERE scope=? AND request_key=? AND delivery IN ('admitted','attempted') ''',
                (json.dumps({'stage': 'acknowledged', 'attempt_id': attempt_id,
                             'answer_sha256': answer_sha256}), self.scope, request_key))
        if cursor.rowcount:
            return {'request_key': request_key, 'delivery': 'acknowledged', 'changed': True}
        raise ValueError('Delivery is not attempted')


def dispatch_to_holder(root, state, request_key, *, profile='dedicated', continue_of=None):
    """Push one admitted prompt through the holder client; persist the receipt.

    At-most-once is enforced by the holder's durable receipt files keyed on
    (profile, request_key, prompt hash). A terminal stored receipt
    (sent/confirmed) short-circuits a re-dispatch even if the holder's files
    were cleaned. A refusal leaves the admission 'attempted' and replayable;
    the ledger's dispatch_receipt column records evidence, never a loop
    condition (the TaskStore stays an admission registry).
    """
    root_path = Path(root).resolve(strict=True)
    scope = str(root_path)
    state = Path(state)
    db = sqlite3.connect(state/'chatgpt.sqlite', timeout=2)
    try:
        row = db.execute('SELECT prompt, dispatch_receipt FROM chatgpt_submissions '
                         'WHERE scope=? AND request_key=?', (scope, request_key)).fetchone()
    finally:
        db.close()
    if row is None:
        raise ValueError('Missing ChatGPT admission to dispatch')
    prompt, stored = row
    if stored:
        try:
            prior = json.loads(stored)
        except ValueError:
            prior = None
        if isinstance(prior, dict) and prior.get('status') in ('sent', 'confirmed'):
            return dict(prior, replayed=True)
    # Issue #373 : conversation neuve sauf continuation explicite (followup).
    receipt = chatgpt_desktop_pipe.send(prompt, request_key=request_key, name=profile,
                                        continue_of=continue_of)
    durable = {k: v for k, v in receipt.items() if k != 'response_text'}
    db = sqlite3.connect(state/'chatgpt.sqlite', timeout=2)
    try:
        with db:
            db.execute('UPDATE chatgpt_submissions SET dispatch_receipt=? '
                       'WHERE scope=? AND request_key=?',
                       (json.dumps(durable, sort_keys=True, ensure_ascii=False),
                        scope, request_key))
    finally:
        db.close()
    return receipt


def finish_with_holder_dispatch(root, state, admission, *, continue_of=None):
    """Merge one holder dispatch into an admission receipt (Bridge hook).

    A captured response becomes the delegation answer (result['response']):
    the admission then loses its admission_only flag and reprise_requests
    stores the finished result. Holder refusals keep the admission replayable
    and carry the dispatch evidence instead; never a fatal error.
    """
    result = dict(admission)
    request_key = result.get('request_key')
    if not isinstance(request_key, str) or not request_key:
        return result
    try:
        receipt = dispatch_to_holder(root, state, request_key, continue_of=continue_of)
    except (sqlite3.Error, OSError, ValueError) as exc:
        result['dispatch_error'] = f'{type(exc).__name__}: {exc}'
        return result
    durable = {k: v for k, v in receipt.items() if k != 'response_text'}
    result['dispatch_receipt'] = durable
    captured = (receipt.get('status') in ('sent', 'confirmed')
                and receipt.get('response_text'))
    # Issue #236: a truncated capture keeps the partial text (review material)
    # and flips the delegated result to needs_review, mirroring the Codex
    # backend semantics; the persistence layer then refuses it as incomplete.
    truncated = bool(receipt.get('output_truncated') and receipt.get('response_text'))
    if truncated:
        result['response'] = receipt['response_text']
        result['delivery'] = 'captured'
        result['admission_only'] = False
        result['captured_answer_sha256'] = receipt.get('response_sha256')
        result['output_truncated'] = True
        result['output_complete'] = False
        result['capture_limit_characters'] = receipt.get('capture_limit_characters')
        if receipt.get('capture_anchor_lost'):
            result['capture_anchor_lost'] = True
        else:
            result['response_full_length'] = receipt.get('response_full_length')
        result['status'] = 'needs_review'
        result['work_completed'] = False
        result['next_action'] = 'reconcile'
        result['reason'] = (
            'ChatGPT capture lost its prompt anchor; stored output is incomplete. '
            'Do not automatically retry.' if receipt.get('capture_anchor_lost') else
            'ChatGPT capture exceeds the capture limit; stored output is incomplete. '
            'Do not automatically retry.')
    elif captured:
        result['response'] = receipt['response_text']
        result['delivery'] = 'captured'
        result['admission_only'] = False
        result['captured_answer_sha256'] = receipt.get('response_sha256')
        if receipt.get('output_complete'):
            result['output_complete'] = True
    elif receipt.get('status') == 'captured_incomplete':
        # Issue #288.2: an incomplete capture without truncation (re-read
        # budget exhausted, too short, cut before the sentinel, echo, chrome)
        # used to fall through every branch and stay admission_only without
        # text. The prompt was sent: needs_review with the cause, never a
        # re-dispatch. The text is kept as review material except when the
        # cause says it is the prompt echo or UI chrome, which must never be
        # delivered as the answer.
        cause = receipt.get('reason') or 'capture_incomplete'
        text = receipt.get('response_text')
        if text and cause not in ('capture_is_prompt_echo', 'ui_chrome_capture'):
            result['response'] = text
            result['delivery'] = 'captured_incomplete'
            result['captured_answer_sha256'] = receipt.get('response_sha256')
        else:
            result['delivery'] = 'sent_uncaptured'
        result['admission_only'] = False
        result['output_complete'] = False
        result['status'] = 'needs_review'
        result['work_completed'] = False
        result['next_action'] = 'reconcile'
        result['reason'] = (f'ChatGPT capture is incomplete ({cause}); review the '
                            'stored output or reconcile it manually in ChatGPT. '
                            'Do not automatically retry.')
    elif receipt.get('status') == 'refused' and receipt.get('attempted') is False:
        # Issue #308: a holder refusal proves nothing was sent; it is not a
        # finished delegation to collect. Named status, explicit next step.
        # The ledger row stays 'attempted' (replayable admission); the same
        # request_key replays this recorded refusal, hence a new key.
        cause = receipt.get('reason') or 'refused'
        result['status'] = 'dispatch_refused'
        result['dispatch_reason'] = cause
        result['delivery'] = 'not_sent'
        result['work_completed'] = False
        result['next_action'] = 'redelegate'
        result['reason'] = (f'ChatGPT holder refused the dispatch before any send ({cause}); '
                            'nothing was sent to ChatGPT. Fix the cause, then delegate '
                            'again with a new request_key.')
        if 'draft_cleared' in receipt:
            result['draft_cleared'] = receipt['draft_cleared']
    elif receipt.get('status') in ('sent', 'confirmed'):
        # Revue MAJEUR 2 : un envoi réel sans texte capturé ne doit ni rester
        # « admission_only » (le prompt est déjà parti côté ChatGPT), ni taire
        # la perte de la réponse. needs_review explicite, jamais de re-dispatch
        # automatique (la réception terminale du holder bloque déjà le re-send).
        result['delivery'] = 'sent_uncaptured'
        result['admission_only'] = False
        result['status'] = 'needs_review'
        result['work_completed'] = False
        result['next_action'] = 'reconcile'
        result['reason'] = ('ChatGPT dispatch was sent but no response text was '
                            'captured; reconcile the answer manually in ChatGPT. '
                            'Do not automatically retry.')
    return result


def review(root, question, *, kind='expertise', level='standard', paths=None,
           state=None, request_key=None, before_evidence=None):
    """Admit one consultative ChatGPT delegation; returns the durable admission receipt."""
    # Bridge and Endpoint must share the TaskStore of this state directory.
    state = Path(state).resolve() if state is not None else _state_location(root)
    endpoint = Endpoint(state, root)
    try:
        return endpoint.submit({'question': question, 'kind': kind, 'level': level,
                                'paths': paths, 'request_key': request_key,
                                'before_evidence': before_evidence})
    finally:
        endpoint.close()


def _state_location(root, name='chatgpt-state'):
    from app_paths import state_location
    return state_location(root, name)
