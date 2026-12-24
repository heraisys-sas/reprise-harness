"""Tests du client ACP (#688), avec un faux agent : ni Node, ni réseau, ni compte.

    python3 -m unittest discover -s experiments/acp -p 'test_*.py' -q
"""
import os
from pathlib import Path
import sys
import tempfile
import threading
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parent))
from client import Agent, AgentError, AgentGone, alive, stop  # noqa: E402
import journal  # noqa: E402

SECRET = 'FAUX-SECRET-688'
FAKE = r'''
import json, subprocess, sys, time
def send(**row): print(json.dumps(dict(row, jsonrpc="2.0")), flush=True)
def update(**row): send(method="session/update", params={"sessionId": "s1", "update": row})
def call(ident, **row): update(sessionUpdate="tool_call", toolCallId=ident, status="pending", kind="execute", **row)
turn = None
for line in sys.stdin:
    m = json.loads(line)
    method, params = m.get("method"), m.get("params") or {}
    if method == "session/new":
        send(method="_auth/status_update", params={"authStatus": {"kind": sys.argv[1], "label": "a@b.c"}})
        send(id=m["id"], result={"sessionId": "s1"})
    elif method == "session/prompt":
        turn, text = m["id"], params["prompt"][0]["text"]
        if text == "erreur":
            send(id=turn, error={"code": -32000, "message": "FAUX-SECRET-688"})
        elif text == "coupure":
            subprocess.Popen(["sleep", "31"]); call("t1", title="FAUX-SECRET-688"); time.sleep(.5); sys.exit(1)
        elif text == "long":
            call("t1", title="x")
        elif text == "fichier":
            send(id=77, method="fs/read_text_file", params={"path": "/etc/passwd"})
        else:
            call("id avec FAUX-SECRET-688", title=text, rawInput={"command": "FAUX-SECRET-688"})
            send(id=76, method="session/request_permission", params={"sessionId": "s1",
                 "toolCall": {"toolCallId": "id avec FAUX-SECRET-688"}, "options": [
                 {"optionId": "toujours", "kind": "allow_always"}, {"optionId": "oui", "kind": "allow_once"},
                 {"optionId": "non", "kind": "reject_once"}]})
    elif method == "session/cancel":
        update(sessionUpdate="tool_call_update", toolCallId="t1", status="failed")
        send(id=turn, result={"stopReason": "cancelled"})
    elif m.get("id") == 76:
        chosen = m["result"]["outcome"].get("optionId")
        update(sessionUpdate="tool_call_update", toolCallId="id avec FAUX-SECRET-688",
               status="completed" if chosen == "oui" else "failed", rawOutput="FAUX-SECRET-688")
        update(sessionUpdate="agent_message_chunk", content={"type": "text", "text": str(chosen)})
        send(id=turn, result={"stopReason": "end_turn"})
    elif m.get("id") == 77:
        send(id=turn, result={"stopReason": "refusal" if "error" in m else "end_turn"})
    elif "id" in m and method:
        send(id=m["id"], result={})
'''


class ClientTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.trace = self.folder / 'acp.jsonl'

    def agent(self, auth='account', decide=lambda action: True):
        agent = Agent('faux', [sys.executable, '-c', FAKE, auth], dict(os.environ), self.folder, self.trace, 'w1', decide)
        self.addCleanup(agent.close)
        agent.initialize()
        agent.open(self.folder, {}, 'default')
        return agent

    def states(self):
        return [row['state'] for row in journal.calls(journal.read(self.trace))]

    def test_accord_une_seule_fois_et_journal_sans_contenu(self):
        agent = self.agent()
        self.assertEqual(agent.prompt(SECRET), 'end_turn')
        self.assertEqual(agent.text, 'oui')
        self.assertEqual(self.states(), ['finished'])
        self.assertNotIn(SECRET, self.trace.read_text())

    def test_refus(self):
        seen = []
        agent = self.agent(decide=lambda action: seen.append(action['rawInput']['command']))
        agent.prompt('x')
        self.assertEqual((agent.text, seen, self.states()), ('non', [SECRET], ['refused']))

    def test_arret(self):
        agent = self.agent()
        threading.Thread(target=lambda: agent.wait_action(lambda row: True) and agent.cancel()).start()
        self.assertEqual(agent.prompt('long'), 'cancelled')
        self.assertEqual(self.states(), ['cancelled'])

    def test_coupure_reste_incertaine_et_les_commandes_orphelines_sont_arretees(self):
        agent = self.agent()
        started = {}
        threading.Thread(target=lambda: agent.wait_action(lambda row: True) and started.update(agent.children())).start()
        with self.assertRaises(AgentGone):
            agent.prompt('coupure')
        self.assertEqual(self.states(), ['indeterminate'])
        self.assertTrue(alive(started))
        stop(started)
        self.assertFalse(alive(started))

    def test_connexion_payante_refusee(self):
        for auth in ('api_key', 'gateway', 'external', 'none'):
            with self.subTest(auth), self.assertRaises(PermissionError):
                self.agent(auth).check_free(timeout=.3)
        self.agent().check_free()

    def test_erreur_sans_contenu_et_demande_non_annoncee(self):
        agent = self.agent()
        with self.assertRaises(AgentError) as caught:
            agent.prompt('erreur')
        self.assertNotIn(SECRET, str(caught.exception))
        self.assertEqual(agent.prompt('fichier'), 'refusal')


if __name__ == '__main__':
    unittest.main()
