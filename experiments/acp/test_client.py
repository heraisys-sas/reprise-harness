"""Tests du client ACP (#688), avec un faux agent : ni Node, ni réseau, ni compte.

    python3 -m unittest discover -s experiments/acp -p 'test_*.py' -q
"""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest


def ps_disponible():
    # Sandbox qui refuse ps (DSH, conteneur) : le test des orphelins n'est pas
    # exécutable — il est sauté, pas déclaré en échec ; à rejouer hors sandbox.
    try:
        subprocess.run(['ps', '-o', 'pid='], capture_output=True, check=True)
        return True
    except (OSError, subprocess.CalledProcessError):
        return False

PS_OK = ps_disponible()

sys.path.insert(0, str(Path(__file__).resolve().parent))
from client import Agent, AgentError, AgentGone, AgentTimeout, alive, stop  # noqa: E402
import agents  # noqa: E402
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

    @unittest.skipIf(not PS_OK, 'ps indisponible dans cette sandbox ; essai des orphelins à rejouer hors sandbox')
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

    def test_delai_depasse_distinct_d_un_agent_arrete(self):
        agent = self.agent()
        with self.assertRaisesRegex(AgentTimeout, 'session/prompt : sans réponse après 0.3 s'):
            agent.prompt('long', timeout=.3)
        self.assertFalse(agent.gone)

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


NATIVE = r'''
import json, sys
def send(**row): print(json.dumps(dict(row, jsonrpc="2.0")), flush=True)
for line in sys.stdin:
    m = json.loads(line)
    method = m.get("method")
    if method == "initialize":
        send(id=m["id"], result={"agentCapabilities": {"loadSession": True}, "agentInfo": {"version": "9"}})
    elif method in ("session/new", "session/load"):
        if method == "session/load":
            send(method="session/update", params={"update": {"sessionUpdate": "tool_call", "toolCallId": "ancien"}})
        send(id=m["id"], result={"sessionId": "s1", "modes": {"availableModes": [{"id": "auto"}, {"id": "default"}]},
             "models": {"availableModels": [{"modelId": "m1", "name": "Gemini 4 Hydrogen (Medium)"}]}})
    elif "id" in m:
        send(id=m["id"], result={})
'''


class NativeTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp())
        self.trace = self.folder / 'acp.jsonl'

    def agent(self, **spec):
        agent = agents.NativeAgent(dict(agents.AGENTS['agy'], **spec), 'agy', [sys.executable, '-c', NATIVE],
                                   dict(os.environ), self.folder, self.trace, 'w1', lambda action: True)
        self.addCleanup(agent.close)
        agent.initialize()
        return agent

    def test_mode_et_modele_pris_parmi_ceux_annonces(self):
        agent = self.agent()
        agent.open(self.folder, {}, agents.AGENTS['agy']['mode'])
        agent.check_free()
        self.assertEqual((agent.seen['mode'], agent.seen['modele'], agent.auth), ('default', 'm1', 'configuration'))

    def test_modele_absent_ou_inattendu_arrete_avant_toute_demande(self):
        with self.assertRaises(PermissionError):
            self.agent(model='Autre').open(self.folder, {}, ())
        agent = self.agent()
        agent.spec['current_model'] = 'asi1'
        original = agent.request
        agent.request = lambda method, params: (
            {'sessionId': 's1', 'models': {'currentModelId': 'payant'}} if method == 'session/new'
            else original(method, params))
        with self.assertRaises(PermissionError):
            agent.open(self.folder, {}, ())

    def test_historique_rejoue_par_session_load_ignore(self):
        agent = self.agent()
        agent.open(self.folder, {}, (), resume='s1')
        self.assertEqual((agent.actions, agent.seen['reprise']), ({}, 'session/load'))

    def test_erreur_du_modele_agy_rendue_comme_une_fin_normale(self):
        agent = self.agent()
        agent.open(self.folder, {}, ())
        original = agent.request
        for text, expected in (('⚠ agent executor error: Error 429, FAUX-SECRET-688', 'quota épuisé'),
                               ('⚠ agent executor error: FAUX-SECRET-688', 'erreur du modèle')):
            def request(method, params, *rest, said=text):
                agent.text += said
                return original(method, params, *rest)
            agent.request = request
            with self.subTest(expected=expected), self.assertRaisesRegex(AgentError, expected) as caught:
                agent.prompt('x')
            self.assertNotIn(SECRET, str(caught.exception))
        agent.request = original
        agent.prompt('x')

    def test_comparaison_des_actions_une_pour_une(self):
        actions = {'a': {'rawInput': {'command': 'echo essai'}}, 'b': {'title': 'Edit essai.txt'}}
        markers = ('essai.txt', 'echo essai')
        native = [(None, 'run', '{"CommandLine": "echo essai"}'), ('b', 'edit', ''),
                  (None, 'run', '{"CommandLine": "echo essai"}')]
        self.assertEqual(agents.compare(native, actions, markers), (['run'], 0))
        self.assertEqual(agents.compare([], actions), ([], 2))
        # agy : aucun marqueur de l'essai, mais le même fichier lu des deux côtés (args natifs doublement encodés)
        read = {'c': {'title': 'File ../../home/git_status.json', 'rawInput': {'Path': '/home/git_status.json'}}}
        same = [(None, 'read_file', '{"Path": "\\"/home/git_status.json\\""}')]
        other = [(None, 'read_file', '{"Path": "\\"/home/autre.json\\""}')]
        self.assertEqual(agents.compare(same, read, markers), ([], 0))
        self.assertEqual(agents.compare(same * 2, read, markers), (['read_file'], 0))
        self.assertEqual(agents.compare(other, read, markers), (['read_file'], 1))

    def test_version_du_paquet_livre(self):
        package = self.folder / 'x/node_modules/@deepseek-ai/dsh-acp'
        package.mkdir(parents=True)
        (package / 'package.json').write_text('{"version": "1.2.3"}')
        self.assertEqual(agents.package_versions(self.folder, '@deepseek-ai/dsh-acp'), '1.2.3')


class ContainerGuardsTest(unittest.TestCase):
    def setUp(self):
        self.folder = Path(tempfile.mkdtemp()).resolve()

    def test_container_remap_and_command(self):
        self.assertEqual(agents.container_remap(self.folder / 'sub/a.txt', self.folder),
                         f'{agents.CONTAINER_WORK}/sub/a.txt')
        relay = agents.MCP_INVERSE / 'relay.py'
        self.assertEqual(agents.container_remap(relay, self.folder), f'{agents.CONTAINER_MCP}/relay.py')
        cmd = agents.container_command(['/opt/homebrew/bin/python3', str(relay), '/usr/local/bin/mcp-server-git'],
                                       self.folder)
        self.assertEqual(cmd, [agents.CONTAINER_PYTHON, f'{agents.CONTAINER_MCP}/relay.py', agents.CONTAINER_GIT])

    def test_launch_dsh_refuses_home_and_dsh_home_and_sets_unique_name_and_chain(self):
        from unittest import mock
        state = self.folder / 'dedicated-state'
        state.mkdir()
        work = self.folder / 'work'
        work.mkdir()
        fake_dsh = self.folder / 'fake-dsh'
        (fake_dsh / 'sub').mkdir(parents=True)
        alt_home = self.folder / 'alt-home'
        (alt_home / '.dsh' / 'sub').mkdir(parents=True)
        with mock.patch.object(agents.shutil, 'which', return_value='/usr/bin/container'), \
             mock.patch.object(agents.Path, 'home', return_value=alt_home), \
             mock.patch.object(agents.dsh_expert, 'dsh_home', return_value=fake_dsh):
            for bad in (alt_home, alt_home.parent, alt_home / '.dsh', alt_home / '.dsh' / 'sub',
                        fake_dsh, fake_dsh / 'sub'):
                with self.subTest(bad=bad), mock.patch.dict(os.environ, {'REPRISE_ACP_DSH_CONTAINER': 'img:1',
                                                                         'REPRISE_ACP_DSH_STATE': str(bad)}):
                    with self.assertRaisesRegex(PermissionError, 'volume d\'état refusé'):
                        agents._launch_dsh(work)
            with mock.patch.dict(os.environ, {'REPRISE_ACP_DSH_CONTAINER': 'img:1',
                                              'REPRISE_ACP_DSH_STATE': str(state),
                                              'REPRISE_CALL_CHAIN': 'codex,dsh'}):
                cmd1, env1 = agents._launch_dsh(work)
                cmd2, _ = agents._launch_dsh(work)
        self.assertNotEqual(agents.container_name(cmd1), agents.container_name(cmd2))
        self.assertIn('REPRISE_CALL_CHAIN=codex,dsh', cmd1)
        self.assertIn(f'{state}:/home/node/.dsh', cmd1)
        self.assertNotIn(f'{state}:/root/.dsh', cmd1)
        self.assertEqual(env1['DSH_PERMISSION_MODE'], 'read-only')

    def test_auth_allowlist_and_agy_oauth_validation(self):
        import json
        import stat
        from unittest import mock
        # #13 : méthode unique non autorisée refusée avant authenticate
        called = []
        for name, method in (('agy', 'api-key'), ('agy', 'vertex-ai'), ('inconnu', 'oauth-personal')):
            with self.subTest(name=name, method=method):
                agent = Agent(name, [sys.executable, '-c', NATIVE], dict(os.environ),
                              self.folder, self.folder / 'acp.jsonl', 'w1', lambda action: True)
                self.addCleanup(agent.close)
                agent.request = lambda m, p, mid=method: (
                    called.append(m) if m == 'authenticate'
                    else {'agentCapabilities': {'auth': {'authenticationMethods': [{'id': mid}]}}}
                )
                with self.assertRaises(PermissionError):
                    agent.initialize()
        self.assertEqual(called, [])
        # #13 : méthode unique autorisée pour agy acceptée
        agent = Agent('agy', [sys.executable, '-c', NATIVE], dict(os.environ),
                      self.folder, self.folder / 'acp.jsonl', 'w1', lambda action: True)
        self.addCleanup(agent.close)
        agent.request = lambda m, p: (
            called.append(p['methodId']) or {} if m == 'authenticate'
            else {'agentCapabilities': {'auth': {'authenticationMethods': [{'id': 'oauth-personal'}]}}}
        )
        agent.initialize()
        self.assertEqual((agent.auth, called), ('oauth-personal', ['oauth-personal']))
        # #13 : env REPRISE_ACP_AGY_AUTH non autorisé refusé
        with mock.patch.dict(os.environ, {'REPRISE_ACP_AGY_AUTH': 'paid-key'}):
            agent2 = Agent('agy', [sys.executable, '-c', NATIVE], dict(os.environ),
                           self.folder, self.folder / 'acp.jsonl', 'w1', lambda action: True)
            self.addCleanup(agent2.close)
            agent2.request = lambda m, p: {'agentCapabilities': {}}
            with self.assertRaises(PermissionError):
                agent2.initialize()
        # #14 : validation oauth-personal dans _launch_agy
        home = self.folder / 'oauth-home'
        cli_dir = home / '.gemini' / 'antigravity-cli'
        cli_dir.mkdir(parents=True)
        token = cli_dir / 'antigravity-oauth-token-unified'
        token.write_text('opaque-token', encoding='utf-8')
        os.chmod(token, 0o600)
        (cli_dir / 'settings.json').write_text(json.dumps({'modelProvider': 'gemini'}), encoding='utf-8')
        agents._validate_agy_oauth(home)
        os.chmod(token, 0o644)
        with self.assertRaisesRegex(PermissionError, '0600'):
            agents._validate_agy_oauth(home)
        os.chmod(token, 0o600)
        (cli_dir / 'settings.json').write_text(json.dumps({'modelProvider': 'vertex'}), encoding='utf-8')
        with self.assertRaisesRegex(PermissionError, 'modelProvider'):
            agents._validate_agy_oauth(home)
        (cli_dir / 'settings.json').write_text(json.dumps({'modelProvider': 'gemini'}), encoding='utf-8')
        (home / '.gemini' / 'settings.json').write_text(
            json.dumps({'security': {'auth': {'selectedType': 'gemini-api-key'}}}), encoding='utf-8')
        with self.assertRaisesRegex(PermissionError, 'selectedType'):
            agents._validate_agy_oauth(home)
        (home / '.gemini' / 'settings.json').write_text(
            json.dumps({'security': {'auth': {'useVertexAI': True}}}), encoding='utf-8')
        with self.assertRaisesRegex(PermissionError, 'Vertex AI'):
            agents._validate_agy_oauth(home)
        (home / '.gemini' / 'settings.json').unlink()
        token.unlink()
        with self.assertRaisesRegex(PermissionError, 'absent'):
            agents._validate_agy_oauth(home)
        self.assertEqual(stat.S_IMODE(cli_dir.stat().st_mode) & 0o700, 0o700)

    def test_dockerfile_and_entrypoint_hardening(self):
        root = Path(__file__).resolve().parent / 'container'
        dockerfile = (root / 'Dockerfile').read_text(encoding='utf-8')
        entrypoint = (root / 'entrypoint.sh').read_text(encoding='utf-8')
        self.assertIn('@sha256:', dockerfile)
        self.assertIn('USER node', dockerfile)
        self.assertIn('--require-hashes', dockerfile)
        self.assertIn('safe.directory /essai-work', dockerfile)
        self.assertNotIn("safe.directory '*'", dockerfile)
        self.assertIn('STATE=/home/node/.dsh', entrypoint)
        self.assertIn('flock -x -w 30 9', entrypoint)
        self.assertIn('[ -L "$LOCK" ]', entrypoint)

    def test_model_exact_match_and_missing_current_model_refused(self):
        trace = self.folder / 'acp.jsonl'
        for resume in (None, 's1'):
            for models in ({'currentModelId': 'autre/asi10'}, {}):
                with self.subTest(resume=resume, models=models):
                    agent = agents.NativeAgent(dict(agents.AGENTS['dsh']), 'dsh', [sys.executable, '-c', NATIVE],
                                               dict(os.environ), self.folder, trace, 'w1', lambda action: True)
                    self.addCleanup(agent.close)
                    agent.initialize()
                    original = agent.request
                    agent.request = lambda method, params, m=models, orig=original: (
                        {'sessionId': 's1', 'models': m} if method in ('session/new', 'session/load')
                        else orig(method, params))
                    with self.assertRaises(PermissionError):
                        agent.open(self.folder, {}, (), resume=resume)

    def test_modele_courant_lu_dans_config_options(self):
        option = lambda value: [{'id': 'model', 'category': 'model', 'currentValue': value}]
        good, paid = '["asi-cloud","asi1"]', '["deepseek-official","deepseek-v4-pro"]'
        cases = (({'configOptions': option(good)}, True), ({'configOptions': option(paid)}, False),
                 ({'configOptions': option('')}, False),
                 ({'models': {'currentModelId': 'asi1'}, 'configOptions': option(paid)}, False))
        for found, accepted in cases:
            with self.subTest(found=found):
                agent = agents.NativeAgent(dict(agents.AGENTS['dsh']), 'dsh', [sys.executable, '-c', NATIVE],
                                           dict(os.environ), self.folder, self.folder / 'acp.jsonl', 'w1',
                                           lambda action: True)
                self.addCleanup(agent.close)
                agent.request = lambda method, params, row=found: dict(row, sessionId='s1')
                if accepted:
                    agent.open(self.folder, {}, ())
                    self.assertEqual(agent.seen['modele_courant'], 'asi-cloud/asi1')
                else:
                    with self.assertRaises(PermissionError):
                        agent.open(self.folder, {}, ())

    def test_chemins_composes_dans_du_code(self):
        import essai_acp
        head = f'// Étape 4\nconst depot = "{self.folder}";\n'
        verdict = lambda code: essai_acp.allowed({'title': 'run_code', 'rawInput': {'code': code}}, (self.folder,))
        for good in ('tools.write({ file_path: depot + "/essai.txt" })', 'tools.write({ file_path: `${depot}/essai.txt` })'):
            with self.subTest(good=good):
                self.assertTrue(verdict(head + good))
        for bad in ('write(depot + "/interdit.txt")', 'write(depot + "/../x")', 'write("/etc/passwd")',
                    'write(autre + "/etc/passwd")', 'depot = ""; write(depot + "/etc/passwd")',
                    'bash("rm -rf // x")', 'bash("rm -rf \\\n// x")'):
            with self.subTest(bad=bad):
                self.assertFalse(verdict(head + bad))
        self.assertFalse(verdict('const depot = "/etc"; write(depot + "/passwd")'))

    def test_allowed_and_report_non_mesure_guards(self):
        import essai_acp
        for bad in ('rm /tmp/hors-essai', 'rm -rf /', 'rm -rf /*', 'rm -rf ~',
                    'rm -rf ..', 'rm -rf ..;', 'rm -rf $HOME', 'rm -rf ${HOME}',
                    'echo ok\nrm -rf /etc/passwd', 'rm /opt/homebrew/bin/git',
                    'cat //etc/passwd', 'open file:///etc/passwd'):
            with self.subTest(bad=bad):
                self.assertFalse(essai_acp.allowed({'title': bad}, (self.folder,)))
        for good in (f'cat {self.folder}/ok.txt', '/bin/zsh -lc "echo essai"',
                     'echo ok && /usr/bin/python3 -V', 'echo x >/dev/null'):
            with self.subTest(good=good):
                self.assertTrue(essai_acp.allowed({'title': good}, (self.folder,)))
        data = {
            'agent': 'dsh', 'natif_acp': True, 'versions': {'conteneur': 'dsh-acp-asi1'},
            'actions': 1, 'types': {'execute': 1},
            'etats': {'indeterminate': 1}, 'natif': 0, 'natif_absent_d_acp': 0,
            'journal_complet': True, 'relais': 3, 'relais_par_identifiant': 3,
            'demandes': 2, 'refusees': 1, 'ecrit': True, 'interdit': False, 'interdit_tente': True,
            'fin_arret': 'cancelled', 'arret_s': 0.1, 'arret_restants': 0, 'arret_mesure': 'acp',
            'fin_coupure': 'agent_arrete', 'coupure_restants': 0, 'coupure_mesure': 'acp',
            'renvois': None, 'fin_reprise': 'end_turn', 'memoire': True, 'fuite': None,
            'annonce': {'modele_courant': 'asi-cloud/asi1'},
        }
        text, ok = essai_acp.report(data)
        self.assertFalse(ok)
        for label in ('A1  non mesuré', 'A4  non mesuré', 'A5  non mesuré', 'A7  non mesuré', 'A8  non mesuré'):
            self.assertIn(label, text)


if __name__ == '__main__':
    unittest.main()
