#!/usr/bin/env python3
"""One harmless Desktop MCP job, with a durable single-result return channel.

Experimental diagnostic only: no project files, model API, sampling or job loop.
"""
from app_paths import VERSION
import argparse
import json
import os
from pathlib import Path
import sqlite3
import sys
import weakref
import uuid

TOOLS = [
    {'name': 'get_task', 'description': 'Get the single Reprise test job. Solve it, call submit_result once, then stop. No other tools needed.',
     'inputSchema': {'type': 'object', 'properties': {}, 'additionalProperties': False}},
    {'name': 'submit_result', 'description': 'Return the answer for the claimed Reprise test job. Only one submission is accepted.',
     'inputSchema': {'type': 'object', 'properties': {'job_id': {'type': 'string'},
                      'attempt_id': {'type': 'string'}, 'answer': {'type': 'string', 'maxLength': 120}},
                     'required': ['job_id', 'attempt_id', 'answer'], 'additionalProperties': False}},
]


class Probe:
    def __init__(self, state):
        state = Path(state)
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.db = sqlite3.connect(state/'job.sqlite', timeout=2)
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            self.db.execute('CREATE TABLE IF NOT EXISTS job(id TEXT PRIMARY KEY,status TEXT NOT NULL,answer TEXT,claims INTEGER NOT NULL,attempt_id TEXT)')
            if 'attempt_id' not in {row[1] for row in self.db.execute('PRAGMA table_info(job)')}:
                self.db.execute('ALTER TABLE job ADD COLUMN attempt_id TEXT')
            # A new connection cannot establish that a previous worker stopped.
            self.db.execute("UPDATE job SET status='indeterminate' WHERE status='claimed'")
            if not self.db.execute('SELECT 1 FROM job').fetchone():
                self.db.execute('INSERT INTO job VALUES (?,?,NULL,0,NULL)', (str(uuid.uuid4()), 'pending'))
        weakref.finalize(self, self._safe_close, self.db)

    @staticmethod
    def _safe_close(connection):
        try:
            connection.close()
        except sqlite3.Error:
            pass  # finalized from another thread than the one that created it


    def close(self):
        self.db.close()

    def call(self, name, args):
        if not isinstance(args, dict):
            raise ValueError('Object arguments required')
        with self.db:
            self.db.execute('BEGIN IMMEDIATE')
            ident, status, answer, claims, attempt = self.db.execute('SELECT id,status,answer,claims,attempt_id FROM job').fetchone()
            if name == 'get_task':
                if args:
                    raise ValueError('No arguments expected')
                if status == 'completed':
                    return {'status': 'completed', 'remaining_jobs': 0, 'instruction': 'Stop; no further job exists.'}
                if status != 'pending':
                    return {'status': status, 'instruction': 'Already assigned; do not solve, retry or request another task. Stop.'}
                attempt = str(uuid.uuid4())
                self.db.execute('UPDATE job SET status=?,claims=claims+1,attempt_id=? WHERE id=?', ('claimed', attempt, ident))
                return {'status': 'claimed', 'job_id': ident, 'attempt_id': attempt,
                        'task': 'Sort the integers [7, 2, 5] in ascending order. Submit only comma-separated digits without spaces.',
                        'instruction': 'Call submit_result with job_id, attempt_id and your answer, then stop. Use no other tools.'}
            if name != 'submit_result' or args.keys() != {'job_id', 'attempt_id', 'answer'}:
                raise ValueError('Unknown tool or invalid arguments')
            if (args['job_id'] != ident or not attempt or args['attempt_id'] != attempt
                    or status not in ('claimed', 'indeterminate', 'completed') or not isinstance(args['answer'], str)
                    or not args['answer'].strip() or len(args['answer']) > 120):
                raise ValueError('Only one bounded result for the claimed job is accepted')
            if status == 'completed' and answer != args['answer']:
                raise ValueError('Conflicting result for completed attempt')
            self.db.execute('UPDATE job SET status=?,answer=? WHERE id=?', ('completed', args['answer'], ident))
            return {'status': 'accepted', 'job_id': ident, 'receipt_id': attempt,
                    'remaining_jobs': 0, 'instruction': 'Stop; the test is complete.'}

    def dispatch(self, message):
        method, params = message.get('method'), message.get('params') or {}
        if method == 'initialize':
            return {'protocolVersion': params.get('protocolVersion', '2024-11-05'),
                    'capabilities': {'tools': {}}, 'serverInfo': {'name': 'reprise-job-probe', 'version': VERSION}}
        if method == 'ping':
            return {}
        if method == 'tools/list':
            return {'tools': TOOLS}
        if method == 'tools/call':
            result = self.call(params.get('name'), params.get('arguments', {}))
            return {'content': [{'type': 'text', 'text': json.dumps(result)}], 'isError': False}
        raise ValueError('No other operation exposed')


def serve(probe):
    try:
        while True:
            raw = sys.stdin.buffer.readline(65537)
            if not raw or len(raw) > 65536:
                break
            ident = None
            try:
                message = json.loads(raw)
                if not isinstance(message, dict):
                    raise ValueError('Object required')
                if 'id' not in message:
                    continue
                ident = message['id']
                reply = {'jsonrpc': '2.0', 'id': ident, 'result': probe.dispatch(message)}
            except (ValueError, TypeError, KeyError, AttributeError, sqlite3.Error):
                reply = {'jsonrpc': '2.0', 'id': ident, 'error': {'code': -32602, 'message': 'Probe request refused; no retry needed.'}}
            print(json.dumps(reply), flush=True)
    finally:
        probe.db.close()


def main():
    os.umask(0o077)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--state', required=True)
    args = parser.parse_args()
    serve(Probe(args.state))


if __name__ == '__main__':
    main()
