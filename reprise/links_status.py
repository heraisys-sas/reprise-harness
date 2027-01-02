"""Liaisons entre applications (#538) : graphe de dépendances en lecture seule.

Réutilise `setup_check.check` (aucun effet de bord, connect() seulement) et y ajoute
les relais que Reprise traverse : codexd, claude-desktopd (Quick Apply), holder
ChatGPT, déclencheur ReMetaAI, service reprise-checkpoint et relais Terminal. Chaque
sonde est un connect() suivi de close(), sans octet envoyé ; rien n'est démarré.

Un nœud : {id, group, name, level, label, detail, depends_on, config}.
- group : clients (appellent Reprise par le pont MCP), relays (relais tenus par
  Reprise ou par l'application), routes (Reprise délègue à), services (de Reprise).
- level : ready (sonde réussie), configured (présent et configuré), todo (action
  attendue), problem (relais requis arrêté), blocked (en aval d'un relais arrêté),
  absent.
- config : cible de navigation de l'interface (onglet ou carte de configuration).
"""
from pathlib import Path

import runtime_paths
import service_supervisor
import setup_check
import fm_serve

LEVEL_OF_STATE = {'ok': 'configured', 'todo': 'todo', 'blocked': 'problem', 'absent': 'absent'}
LABELS = {'ready': 'Joignable', 'configured': 'Configuré', 'todo': 'À faire',
          'problem': 'Arrêté', 'blocked': 'Bloqué en amont', 'absent': 'Absent'}

# Nom affiché et cible de configuration par identifiant de setup_check (rôle, id).
ROUTES = {
    'codex': ('Codex', 'connection:codex', 'codexd'),
    'claude-desktop': ('Claude Desktop', 'connection:quickapply', 'claude-desktopd'),
    'chatgpt': ('ChatGPT (ReChatGPT)', 'services', 'chatgpt-holder'),
    'metaai': ('Meta AI (ReMetaAI)', 'services', 'metaai-trigger'),
    'claude-code': ('Claude Code · CLI', 'connectors', None),
    'claude-code-worker': ('Claude Code · worker', 'connectors', None),
    'dsh': ('DeepSeek Harness · CLI headless', 'connector:harness', None),
    'dsh-vm': ('DSH · micro-VM (#313)', 'connector:harness', None),
    'autoclaw': ('AutoClaw · zcode headless', 'connectors', None),
    'antigravity-app': ('Antigravity.app · agentapi', 'connector:antigravity', None),
    'antigravity-cli': ('CLI agy · Google AI Studio', 'connector:antigravity', None),
    'foundation-models': ('Foundation Models · sur ce Mac', None, None),
    'autoclaw-app': ('AutoClaw · app', 'connectors', None),
    'remote-ssh': ('Agent distant · SSH', 'connectors', None),
    'ironclaw': ('IronClaw · SSH distant', 'connection:ironclaw', None),
}
CLIENTS = {
    'dsh': ('DeepSeek Harness', 'connector:harness'),
    'claude-code': ('Claude Code', 'connectors'),
    'claude-desktop': ('Claude Desktop', 'connector:claude-desktop'),
    'codex': ('Codex', 'connector:codex'),
    'antigravity': ('Antigravity', 'connector:antigravity'),
}
# Relais : (nom, sonde, requis). Un relais requis arrêté bloque sa route ; un relais
# lancé à la demande (holder ChatGPT, déclencheur ReMetaAI) n'est qu'un signal.
RELAYS = {
    # #576 : les services enfants de Reprise se gèrent dans la page Services.
    'codexd': ('codexd · socket Codex', 'services', True),
    'claude-desktopd': ('claude-desktopd · Quick Apply', 'services', True),
    'chatgpt-holder': ('Holder ChatGPT · socket CDP', 'services', False),
    'metaai-trigger': ('Déclencheur ReMetaAI · socket', 'services', False),
}


def node(ident, group, name, level, detail, depends_on=(), config=None, label=None):
    return {'id': ident, 'group': group, 'name': name, 'level': level, 'label': label or LABELS[level],
            'detail': detail, 'depends_on': list(depends_on), 'config': config}


def relay_paths(ctx):
    home = Path(ctx['home'])
    return {'codexd': ctx['codex_socket'], 'claude-desktopd': ctx['quick_socket'],
            'chatgpt-holder': home / runtime_paths.RUN_DIR_REL / runtime_paths.CHATGPT_PIPE_SOCKET_NAME,
            'metaai-trigger': home / runtime_paths.RUN_DIR_REL / runtime_paths.METAAI_TRIGGER_SOCKET_NAME}


def relay_nodes(ctx, alive=setup_check.alive):
    nodes = {}
    for ident, path in relay_paths(ctx).items():
        name, config, required = RELAYS[ident]
        up = bool(path) and alive(path)
        if up:
            level, detail = 'ready', 'Socket joignable (connect()) ; aucun échange vérifié.'
        elif required:
            level, detail = 'problem', 'Socket injoignable ou orphelin : %s.' % path
        else:
            level, detail = 'todo', 'Socket non joignable : %s ; démarré à l’usage par Reprise ou l’application.' % path
        nodes[ident] = node(ident, 'relays', name, level, detail, config=config,
                            label='Joignable' if up else ('Arrêté' if required else 'Non joignable'))
    return nodes


def service_nodes(tcp_health=service_supervisor._tcp_health, relay=fm_serve.health):
    checkpoint = tcp_health(service_supervisor.PORT_CHECKPOINT)
    relay_state = (relay() or {}).get('state', 'absent')
    fm_level = {'running': 'ready', 'pcc_unavailable': 'todo',
                'wedged': 'problem', 'stopped': 'problem', 'absent': 'absent'}.get(relay_state, 'absent')
    return [
        node('reprise-checkpoint', 'services', 'reprise-checkpoint · compaction',
             'ready' if checkpoint == 'running' else 'todo',
             'Service local %s:%d : %s.' % (service_supervisor.HOST_CHECKPOINT, service_supervisor.PORT_CHECKPOINT,
                                            {'running': 'répond', 'stopped': 'arrêté', 'indeterminate': 'sans réponse'}
                                            .get(checkpoint, checkpoint)),
             config='services', label={'running': 'Joignable', 'stopped': 'Arrêté'}.get(checkpoint, 'Non vérifié')),
        node('fm-serve', 'services', 'fm serve · PCC (Terminal.app)',
             fm_level,
             'Socket de fm serve : %s.' % {'running': 'joignable, PCC disponible',
                                           'pcc_unavailable': 'joignable, PCC refusé (serveur hors de Terminal.app)',
                                           'wedged': 'joignable, délai dépassé récemment (modèle local en attendant)',
                                           'stopped': 'orphelin', 'absent': 'absent'}.get(relay_state, relay_state),
             label={'running': 'Joignable', 'pcc_unavailable': 'Sans PCC', 'wedged': 'Bloqué ?',
                    'stopped': 'Arrêté'}.get(relay_state, 'Absent')),
    ]


def build(rows, relays, services):
    """Graphe à partir des lignes de setup_check ; une route en aval d'un relais requis
    arrêté est bloquée (jamais verte), et un relais n'est montré que si sa route existe."""
    nodes, used = [], set()
    for row in rows:
        role, ident = row['role'], row['id']
        if role == 'client':
            key = ident.split(':', 1)[0]
            if key not in CLIENTS:
                continue
            name, config = CLIENTS[key]
            if ':' in ident:
                name += ' · profil ' + ident.split(':', 1)[1]
            nodes.append(node('client:' + ident, 'clients', name, LEVEL_OF_STATE[row['state']], row['reason'],
                              depends_on=['reprise-mcp'], config=config))
        elif role == 'route' and ident in ROUTES:
            name, config, relay_id = ROUTES[ident]
            level, detail = LEVEL_OF_STATE[row['state']], row['reason']
            relay = relays.get(relay_id) if relay_id else None
            if relay and row['state'] != 'absent':
                used.add(relay_id)
                if relay['level'] == 'problem':
                    level, detail = 'blocked', '%s arrêté : route inutilisable tant qu’il ne répond pas. %s' % (
                        relay['name'], row['reason'])
                elif relay['level'] == 'ready' and level == 'configured':
                    detail = row['reason'] + ' Relais joignable.'
            nodes.append(node('route:' + ident, 'routes', name, level, detail,
                              depends_on=[relay_id] if relay_id else [], config=config))
    nodes += [relays[key] for key in RELAYS if key in used]
    nodes += services
    return nodes


def status(root, state=None, home=None):
    ctx = setup_check.context(root, state, home)
    checked = setup_check.check(ctx)
    nodes = build(checked['items'], relay_nodes(ctx), service_nodes())
    return {'status': 'checked', 'side_effects': 'none (connect() on sockets only)', 'nodes': nodes,
            'summary': {level: sum(1 for n in nodes if n['level'] == level) for level in LABELS}}
