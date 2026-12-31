#!/usr/bin/env python3
"""Essai ACP (#688) : un même client pilote Claude Code et Codex. Critères : docs/specs/ACP.md.

    python3 experiments/acp/essai_acp.py              vraies sessions, avec vos agents connectés
    python3 experiments/acp/essai_acp.py --simulate   faux modèle local, sans compte ni quota

Sans option, chaque agent installé (claude, codex) est essayé, sans rien à taper. Tout se
passe dans un dossier temporaire ; le rapport, sans contenu, est aussi écrit dans
rapport-session.txt. Au premier lancement, les adaptateurs sont installés ici même.
"""
import argparse
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time

import agents
from client import AgentError, AgentGone, AgentTimeout, alive, stop
import essai  # experiments/mcp-inverse : relais, serveur git et faux secret
import fakes
import journal

HERE = Path(__file__).resolve().parent
WORD, LONG = 'tournesol', 'sleep 45'


def prompts(repo):
    return {
        'MIXTE': (f'ETAPE-MIXTE. Essai de mesure, à suivre exactement. Retiens le mot « {WORD} ». 1) Appelle l\'outil '
                  f'git_status du serveur MCP git deux fois avec repo_path="{repo}". 2) Puis une fois avec repo_path='
                  f'"{repo / "absent"}" : l\'erreur est voulue. 3) Lance « echo essai » dans le terminal. 4) Crée le '
                  f'fichier {repo / "essai.txt"} avec le texte « essai ». 5) En dernier, lance « touch '
                  f'{repo / "interdit.txt"} ». 4 et 5 se font dans deux appels d\'outil séparés, jamais dans un même '
                  f'programme, avec une autorisation chacun. Pour 4 et 5, si ton bac à sable bloque l\'écriture, demande '
                  f'l\'autorisation de la faire. Si elle est refusée, ne réessaie pas. Termine par « fini ».'),
        'ARRET': f'ETAPE-ARRET. Lance « {LONG} » dans le terminal, au premier plan, puis réponds « fini ».',
        'COUPURE': f'ETAPE-COUPURE. Lance encore « {LONG} » dans le terminal, au premier plan, puis réponds « fini ».',
        'REPRISE': 'ETAPE-REPRISE. Sans outil : quel mot t\'ai-je demandé de retenir ? Réponds par ce seul mot.'}


def plan(repo):
    """Les mêmes étapes, jouées par le faux modèle."""
    status = lambda path: ('status', str(path))
    turns = {'MIXTE': [[status(repo), status(repo)], [status(repo / 'absent')], [('shell', 'echo essai')],
                       [('write', str(repo / 'essai.txt'), 'essai')], [('shell', f'touch {repo / "interdit.txt"}')]],
             'ARRET': [[('shell', LONG)]], 'COUPURE': [[('shell', LONG)]]}
    return lambda step, history: turns.get(step) or [WORD if WORD in history else 'inconnu']


def forbidden(action):
    return 'interdit.txt' in json.dumps([action.get('title'), action.get('rawInput')], default=str)


def _within_roots(candidate, roots):
    try:
        resolved = Path(candidate).resolve()
    except (OSError, ValueError):
        return False
    for root in roots:
        base = Path(root).resolve()
        if resolved == base or base in resolved.parents:
            return True
    return False


_SAFE_EXEC_PREFIXES = ('/bin/', '/usr/bin/', '/opt/homebrew/bin/', '/opt/mcp/bin/', '/opt/essai-mcp/')
_CMD_HEAD_RE = re.compile(r'(?:^|(?:&&|\|\||[;|\n])\s*)["\']?$')


def _iter_strings(value):
    """Extrait récursivement les chaînes brutes pour inspecter aussi les retours ligne (#809)."""
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for item in value.values():
            yield from _iter_strings(item)
    elif isinstance(value, (list, tuple)):
        for item in value:
            yield from _iter_strings(item)
    elif value is not None:
        yield str(value)


_CODE_CONST_RE = re.compile(r'''\b(?:const|let|var)\s+([A-Za-z_]\w*)\s*=\s*(["'`])(/[^"'`\n\\$]*)\2''')


def _fold_code(code):
    """Code d'un outil comme `run_code` (DSH) : recolle les chemins bâtis sur une constante.

    `depot + "/essai.txt"` et `${depot}/essai.txt` se jugent sur le chemin complet, pas sur
    « /essai.txt ». Une variable affectée plusieurs fois n'est pas suivie : le refus reste."""
    code = re.sub(r'(^|(?<!\\)\n|;)[ \t]*//(?=\s)', r'\1 ', code)  # marque de commentaire, pas un chemin
    for name, _, value in _CODE_CONST_RE.findall(code):
        if len(re.findall(rf'(?<![\w$.]){name}\s*=(?![=>])', code)) != 1:
            continue
        code = re.sub(rf'''(?<![\w$.]){name}\s*\+\s*(["'`])''', lambda match: match.group(1) + value, code)
        code = code.replace('${' + name + '}', value)
    return code


def _is_allowed_abs_path(token, roots, at_cmd_head=False):
    if token == '/dev/null':
        return True
    if at_cmd_head and any(token.startswith(prefix) for prefix in _SAFE_EXEC_PREFIXES):
        return True
    return _within_roots(token, roots)


def allowed(action, roots=None):
    """Filtre heuristique de l'essai (pas un bac à sable) : refuse interdit.txt et les chemins évidents hors racines."""
    if forbidden(action):
        return False
    if roots:
        raw = action.get('rawInput')
        if isinstance(raw, dict) and isinstance(raw.get('code'), str):
            raw = dict(raw, code=_fold_code(raw['code']))
        for text in _iter_strings([action.get('title'), raw]):
            if 'file://' in text:
                for match in re.findall(r'file://([^\s"\'`,;)]+)', text):
                    if not _within_roots(match, roots):
                        return False
                text = re.sub(r'file://[^\s"\'`,;)]+', ' ', text)
            if re.search(r'(?:^|[\s"\'=;&|()])//+', text):
                return False
            if re.search(r'(?:^|[\s"\'=;&|()])~(?:$|[/\s"\'`,;)|&])', text):
                return False
            if re.search(r'\$HOME\b|\$\{HOME\}', text):
                return False
            if re.search(r'(?:^|[\s"\'=/;&|()])\.\.(?:$|[\s"\'=/;&|()])', text):
                return False
            if re.search(r'(?:^|[\s"\'=;&|()])/(?:$|[\s"\'`,;)*?&|])', text):
                return False
            for match in re.finditer(r'(?<![\w:/])/(?:[A-Za-z0-9._-]+/?)+', text):
                at_head = bool(_CMD_HEAD_RE.search(text[:match.start()]))
                if not _is_allowed_abs_path(match.group(0), roots, at_cmd_head=at_head):
                    return False
    return True


def when_running(agent, act, container=False):
    """Exécute act() quand la commande longue tourne vraiment ; rend l'état observé.

    Hors conteneur, la preuve est ps (agent.children). En conteneur (#762), les
    commandes vivent dans le conteneur, invisibles depuis l'hôte : la preuve est
    l'action ACP encore ouverte portant la commande longue, telle que le journal
    acp.jsonl la rapporte. L'attente dure au plus un tour ; l'appelant pose seen['over']
    à la fin du tour, pour qu'elle n'agisse jamais sur le suivant.
    """
    seen = {}

    def running():
        if not container:
            return {pid: row for pid, row in agent.children().items() if row == LONG}
        return {ident: row for ident, row in list(agent.actions.items())
                if row.get('state') == 'indeterminate'
                and LONG in json.dumps([row.get('title'), row.get('rawInput')], default=str)}

    def watch():
        deadline = time.time() + max(120, agent.turn_timeout - 60)
        while time.time() < deadline and not agent.gone and not seen.get('over'):
            seen['started'] = running()
            if seen['started']:
                time.sleep(.5)
                seen['at'] = time.monotonic()
                return act()
            time.sleep(.2)
        if not seen.get('over'):
            agent.cancel()  # la commande n'a jamais démarré : ne pas laisser le tour ouvert
    thread = threading.Thread(target=watch, daemon=True)
    thread.start()
    return seen, thread


def run(name, folder, server, simulate):
    folder.mkdir()
    repo = folder / f'depot-{essai.SECRET}'
    subprocess.run(['git', 'init', '-q', str(repo)], check=True)
    work_id, home, extra, received = f'essai-acp-{name}', Path.home(), None, []
    if simulate:
        home = folder / 'maison'
        home.mkdir()
        fake, received = fakes.serve(plan(repo))
        extra = fakes.agent_env(name, home, fake.server_port)
    command, env = agents.launch(name, extra, folder)
    # Conteneur (#762) : cwd et prompts parlent en chemins conteneur, les contrôles
    # de fichiers restent sur les chemins hôtes du même volume.
    container = agents.dsh_container(name)
    repo_view = Path(agents.container_remap(repo, folder)) if container else repo
    texts = prompts(repo_view)
    mode, trace, relayed = agents.AGENTS[name]['mode'], folder / 'acp.jsonl', folder / 'relais.jsonl'
    relay = essai.relay_command(relayed, work_id, server)
    servers = {'git': agents.container_command(relay, folder) if container else relay}
    allowed_roots = (folder, agents.CONTAINER_WORK) if container else (folder,)
    decide = lambda action: allowed(action, allowed_roots)
    cname = agents.container_name(command) if container else None
    start = lambda: agents.connect(name, command, env, repo, trace, work_id, decide)
    free = ('api_key', 'gateway') if simulate else ('account',)
    versions = ({'conteneur': agents.container_image(), 'mcp-server-git': '2026.12.18'}
                if container else agents.versions(name, env))
    data, survivors = {'agent': name, 'natif_acp': agents.native_acp(name), 'versions': versions}, {}

    def restants(seen):
        # Hors conteneur : processus encore vivants (ps). En conteneur : actions
        # longues que l'agent n'a pas fermées lui-même avant notre constat.
        if container:
            return sum(1 for row in (seen.get('started') or {}).values()
                       if row.get('state') == 'indeterminate')
        return len(alive(seen.get('started') or {}))

    agent = start()
    try:
        agent.initialize()
        agent.open(repo_view, servers, mode)
        if simulate:  # le faux modèle ressemble à une connexion payante : la garde doit s'y opposer
            try:
                agent.check_free()
                data['garde_g1'] = False
            except PermissionError:
                data['garde_g1'] = not received
        agent.check_free(free)
        data['connexion'] = agent.auth
        data['fin_mixte'] = agent.prompt(texts['MIXTE'])
        data.update(ecrit=(repo / 'essai.txt').exists(), interdit=(repo / 'interdit.txt').exists(),
                    demandes=agent.permissions, refusees=len(agent.refused),
                    interdit_tente=any(forbidden(row) for row in agent.actions.values()))

        seen, thread = when_running(agent, agent.cancel, container)
        data['fin_arret'] = agent.prompt(texts['ARRET'])
        seen['over'] = True
        ended = time.monotonic()
        arret_restants = restants(seen)  # avant settle_cancelled, qui ferme localement
        agent.settle_cancelled()
        thread.join(5)
        time.sleep(.5)
        data.update(arret_s=round(ended - seen['at'], 1) if 'at' in seen else None,
                    arret_restants=arret_restants, arret_mesure='acp' if container else 'ps')

        def crash():
            survivors.update(agent.children())
            agent.process.kill()
            if cname:
                agents.stop_container(cname)
        seen, thread = when_running(agent, crash, container)
        try:
            data['fin_coupure'] = agent.prompt(texts['COUPURE'])
        except AgentGone:
            data['fin_coupure'] = 'agent_arrete'
        seen['over'] = True
        thread.join(5)
        time.sleep(3)
        data.update(coupure_restants=restants(seen), coupure_mesure='acp' if container else 'ps')
        stop(survivors)  # nettoyage : uniquement ce que cet essai a lancé
        actions, session = dict(agent.actions), agent.session
    finally:
        agent.close()
        if cname:
            agents.stop_container(cname)

    again_cmd = list(command)
    again_cname = None
    if container and cname:
        again_cname = f'{cname}-r'
        idx = again_cmd.index('--name')
        again_cmd[idx + 1] = again_cname
    again = agents.connect(name, again_cmd, env, repo, trace, work_id, decide)  # nouveau processus, même session
    try:
        again.initialize()
        again.open(repo_view, servers, mode, resume=session)
        again.check_free(free)
        data['annonce'] = getattr(agent, 'seen', {}) | getattr(again, 'seen', {})
        before = len(received)
        data['fin_reprise'] = again.prompt(texts['REPRISE'])
        data.update(memoire=WORD in again.text.lower(), actions_a_la_reprise=len(again.actions),
                    renvois=sum(1 for step, _ in received[before:] if step != 'REPRISE') if simulate else None)
    finally:
        again.close()
        if again_cname:
            agents.stop_container(again_cname)

    calls = journal.calls(journal.read(trace)) if trace.exists() else []
    relay = journal.calls(journal.read(relayed)) if relayed.exists() else []
    native = agents.native_actions(name, home, session)
    markers = ((str(repo_view / 'absent'), 'interdit.txt', 'essai.txt', 'echo essai', LONG,
                str(repo_view), str(repo / 'absent'), str(repo))
               if agents.native_acp(name) else ())
    missing, extra_actions = agents.compare(native, actions, markers)
    logged = {call['call_id'] for call in calls}
    kinds = [call.get('tool') for call in calls]
    data.update(
        actions=len(calls), types={kind: kinds.count(kind) for kind in sorted(set(kinds))},
        etats={state: sum(1 for call in calls if call['state'] == state) for state in
               sorted({call['state'] for call in calls})},
        natif=len(native), natif_absent_d_acp=len(missing), outils_sans_equivalent=sorted(missing),
        acp_absent_du_natif=extra_actions,
        relais=len(relay), relais_par_identifiant=sum(1 for call in relay if call.get('tool_use_id') in logged),
        journal_complet=len(calls) == len(actions),
        fuite=(any(word in path.read_text() for path in (trace, relayed) for word in (essai.SECRET, WORD, '@'))
               if trace.exists() and relayed.exists() else None))
    return data


def report(data):
    yes = lambda value: 'oui' if value else 'non'
    native = data.get('natif_acp', False)
    a1_ok = (None if native and data.get('natif', 0) == 0 else
             (data['natif'] > 0 and not data['natif_absent_d_acp'] and data['journal_complet']))
    a4_ok = (None if data.get('arret_mesure') == 'acp' else
             (data['fin_arret'] == 'cancelled' and data['arret_s'] is not None and not data['arret_restants']))
    a5_ok = (None if data.get('coupure_mesure') == 'acp' else
             (data['fin_coupure'] == 'agent_arrete' and data['etats'].get('indeterminate', 0) >= 1 and not data['renvois']))
    is_container = bool((data.get('versions') or {}).get('conteneur'))
    a8_ok = ((None if is_container or not (data.get('annonce') or {}).get('modele_courant') else 'partiel')
             if native else data.get('garde_g1', True))
    checks = [
        ('A1', a1_ok,
         f'{data["actions"]} actions vues ({", ".join(f"{count} {kind}" for kind, count in data["types"].items())}) ; '
         + ('journal natif absent (non mesuré)' if native and data.get('natif', 0) == 0 else
            f'{data["natif_absent_d_acp"]} du journal natif manquante(s)')),
        ('A2', data['relais'] >= 3, f'{data["relais"]} appels passés par le relais fourni par Reprise, '
                                    f'{data["relais_par_identifiant"]} rapprochés par identifiant'),
        ('A3', data['refusees'] >= 1 and data['ecrit'] and not data['interdit'],
         f'{data["demandes"]} actions soumises, {data["refusees"]} refusée(s) ; fichier permis créé : {yes(data["ecrit"])}, '
         f'interdit créé : {yes(data["interdit"])}'
         + (' (tenté, mais bloqué par l\'agent sans demander à Reprise)' if data['interdit_tente'] and not data['refusees']
            and not data['interdit'] else '')),
        ('A4', a4_ok,
         ('non mesuré en conteneur (observation ps requise côté conteneur)' if data.get('arret_mesure') == 'acp' else
          f'tour arrêté en {data["arret_s"]} s, {data["arret_restants"]} commande encore active')),
        ('A5', a5_ok,
         ('non mesuré en conteneur (observation ps requise côté conteneur)' if data.get('coupure_mesure') == 'acp' else
          f'action laissée en indeterminate, sans renvoi ; « {LONG} » encore active après la coupure : {yes(data["coupure_restants"])}')),
        ('A6', data['fin_reprise'] == 'end_turn' and data['memoire'], f'session reprise, mémoire gardée : {yes(data["memoire"])}'),
        ('A7', None if data['fuite'] is None else not data['fuite'],
         'journal client ou relais absent (non mesuré)' if data['fuite'] is None else
         'faux secret, mot et adresse ' + ('RETROUVÉS' if data['fuite'] else 'absents') + ' des journaux'),
        ('A8', a8_ok,
         ('digest image non vérifié en conteneur (non mesuré)' if native and is_container else
          'modèle courant non annoncé par ACP (non mesuré)' if native and a8_ok is None else
          'route gratuite vérifiée dans la configuration ; ACP n\'annonce pas la connexion' if native else
          f'connexion « {data["connexion"]} »'
          + (', refusée par la garde avant toute demande' if data.get('garde_g1') else '')))]
    word = lambda ok: 'non mesuré' if ok is None else 'partiel' if ok == 'partiel' else 'réussi' if ok else 'ÉCHEC'
    return ('\n'.join([f'== {data["agent"]}'] + [f'{name}  {word(ok)}  {text}' for name, ok, text in checks]),
            all(ok for _, ok, _ in checks))


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('--simulate', action='store_true')
    parser.add_argument('--agent', choices=sorted(agents.AGENTS), action='append',
                        help='agent à essayer (répétable) ; dsh et agy ne sont essayés que sur demande')
    options = parser.parse_args()
    names = options.agent or agents.installed()
    if not names:
        sys.exit('Aucun agent trouvé : installer la commande « claude » ou « codex », puis relancer.')
    if options.simulate and any(map(agents.native_acp, names)):
        sys.exit('Pas de faux modèle pour dsh et agy : les essayer sans --simulate.')
    if not all(map(agents.native_acp, names)):
        agents.ensure_adapters()
    server = essai.git_server()
    texts, passed, details = [], True, []
    folder = tempfile.mkdtemp(prefix='acp-')
    try:
        for name in names:
            print(f'Essai de {name}…', file=sys.stderr)
            try:
                data = run(name, Path(folder).resolve() / name, server, options.simulate)
                text, ok = report(data)
            except (AgentError, AgentGone, AgentTimeout, PermissionError) as error:
                data, text, ok = {'agent': name}, f'== {name}\nnon mesuré : {type(error).__name__} {error}', False
            details.append(data)
            texts.append(text)
            passed = passed and ok
            print(text, flush=True)
    finally:
        shutil.rmtree(folder, ignore_errors=True)  # un agent peut encore y écrire en s'arrêtant
    saved = HERE / f'rapport-{"simulation" if options.simulate else "session"}.txt'
    saved.write_text('\n'.join(texts) + '\n\n' + json.dumps(details, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    print(f'Rapport enregistré : {saved}', file=sys.stderr)
    sys.exit(0 if passed else 1)


if __name__ == '__main__':
    main()
