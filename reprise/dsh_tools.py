"""Outils Reprise donnés aux sessions DSH que Reprise lance.

L'overlay `--patch` de chaque tour déclare le pont `expert_mcp` comme connecteur MCP : DSH le lance
lui-même, comme dans son application. L'agent ne reçoit donc que des outils ; son bac à sable n'a pas
à ouvrir l'état de Reprise.

Une délégation ne donne pas plus que n'a le demandeur : ses outils, ses backends, et GitHub (lecture
seule) pour l'opérateur seulement. Les tests du projet sont toujours ouverts : le tour pourrait déjà
les lancer depuis `bash`. La session peut aussi ouvrir une autre session DSH ; la chaîne d'appels borne
le tout à trois sauts (#661, #767).
"""
import json
from pathlib import Path
import sys

import gh_integration

# Mêmes groupes que l'intégration du profil desktop (harness_integration).
TOOLS = ('reprise_backends', 'reprise_requests', 'reprise_quotas', 'approval_list', 'wait_result',
         'reprise_delegate', 'reprise_followup', 'reprise_reconcile', 'reprise_verify',
         'reprise_handoff_checkpoint', 'reprise_memory_search', 'reprise_memory_get',
         'reprise_memory_put', 'reprise_memory_link', 'reprise_memory_checkpoint')
MANAGED_MARK = '# BEGIN REPRISE MANAGED INTEGRATION'  # harness_integration.START
VERIFY_TOOLS = ('reprise_verify', 'wait_result')  # reprise_verify seulement si le projet a déclaré ses tests
CLIENT = '@deepseek-ai/dsh-mcp-client'


def grant(bridge):
    """Ce que le demandeur transmet, en JSON : outils, options du pont, GitHub."""
    operator = bridge.client_source == 'cli'  # l'opérateur a tous les droits de son Mac
    # Vide = backend absent chez le demandeur : sans l'option, le pont le détecterait seul.
    options = ['--claude-program', bridge.claude_program or '',
               '--desktop-socket', str(bridge.desktop_values.get('socket') or ''),
               '--dsh-program', bridge.dsh_program or '', '--dsh-profile', bridge.dsh_profile,
               '--autoclaw-program', bridge.autoclaw_program or '',
               '--autoclaw-home', bridge.autoclaw_home,
               '--antigravity-app', bridge.antigravity_app or '',
               '--agy-program', bridge.antigravity_cli_program or '',
               '--antigravity-cli-home', bridge.antigravity_cli_home,
               '--chatgpt-state', str(bridge.chatgpt_state) if bridge.chatgpt_configured else '']
    if bridge.antigravity_key_file:
        options += ['--antigravity-ai-studio-key-file', bridge.antigravity_key_file]
    if bridge.values.get('socket'):
        options += ['--socket', str(bridge.values['socket'])]
    if not bridge.chatgpt_dispatch:
        options.append('--no-chatgpt-dispatch')
    return {'tools': [name for name in TOOLS if operator or name in bridge.allowed_tools],
            'options': options, 'github': operator}


def _entry(name, server, arguments, timeout):
    return {'id': name, 'name': CLIENT, 'config': {
        'transport': 'stdio', 'serverName': server, 'command': sys.executable, 'args': arguments,
        'startupTimeoutMs': 20000,  # DSH attend cette connexion avant de commencer le tour
        'toolCallTimeoutMs': timeout, 'failOnStartupError': False, 'reconnect': {'enabled': False}}}


def connectors(granted, root, state, chain, profile, *, home, verify):
    """Connecteurs du tour ; aucun si le profil porte déjà l'intégration Reprise (#661).

    La chaîne passe en argument : un client MCP peut ne pas transmettre l'environnement. Un pont qui ne
    démarre pas ne bloque pas le tour (failOnStartupError)."""
    if installed(profile, home):
        return []
    granted = granted or {'tools': [], 'options': ['--no-chatgpt-dispatch'], 'github': False}
    tools = [name for name in granted['tools'] if name not in VERIFY_TOOLS]
    if tools or verify:
        tools.append('wait_result')
    if verify:
        tools.append('reprise_verify')
    if not tools:
        return []
    helpers, state = Path(__file__).resolve().parent, Path(state).resolve()
    found = [_entry('reprise-codex-expert', 'reprise_experts', [
        '-E', '-s', '-B', str(helpers / 'expert_mcp.py'), '--project-root', str(root), '--state', str(state),
        '--caller-backend', 'dsh', '--call-chain', chain, *granted['options'], '--tools', ','.join(tools)], 630000)]
    if granted['github']:
        where = gh_integration.paths(state.parent)
        if where['registry'].is_file():  # service gh utilisé sur ce Mac
            found.append(_entry(gh_integration.CONNECTOR, gh_integration.SERVER_NAME, [
                '-E', '-s', '-B', str(helpers / 'reprise_gh_mcp.py'), '--actor', gh_integration.dsh_actor(profile),
                '--registry', str(where['registry']), '--policy', str(where['policy']),
                '--audit', str(where['audit']), '--verify-state', str(state)], 120000))
    return found


def installed(profile, home):
    """Le profil porte déjà l'intégration Reprise (#661) : ne pas la déclarer deux fois."""
    try:
        patch = Path(home) / 'profiles' / profile / 'cordis.patch.yml'
        return MANAGED_MARK in patch.read_text(encoding='utf-8')
    except (OSError, UnicodeError):
        return False


def lines(found):
    """Lignes d'overlay ; JSON sur une ligne, sous-ensemble de YAML."""
    return ['- insert:'] + ['    - ' + json.dumps(entry, ensure_ascii=False) for entry in found] if found else []
