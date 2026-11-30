"""Connecteur reprise-memory retiré des installations gérées (#324).

Décision du 30/11 : la mémoire de Reprise sert Reprise lui-même et n'est plus
partagée entre harness. Ce module ne propose ni n'installe plus de connecteur.
Il reconnaît seulement les installations antérieures : la sélection et l'entrée
héritées restent nécessaires aux contrôles de propriété (bloc reformaté,
vérification, adoption) et permettent de signaler la dérive que le prochain
plan retire. Aucune donnée mémoire n'est lue, écrite ni supprimée ici.
"""
from pathlib import Path

CONNECTOR = 'reprise-memory'
SERVER_NAME = 'reprise_memory'
MANIFEST_KEYS = ('memory', 'memory_entry_sha256')
RETIRED_MESSAGE = 'Connecteur reprise-memory retiré (#324) : refaire le plan puis l’apply pour le retirer.'


def legacy(old):
    """Sélection mémoire d'un manifeste antérieur ; ne crée jamais de droit."""
    previous = (old or {}).get('memory', {'access': 'off', 'project_id': None})
    if (not isinstance(previous, dict) or set(previous) not in ({'access', 'project_id'}, {'access', 'project_id', 'scope_id'})
            or previous.get('access') not in ('off', 'read', 'write')):
        raise ValueError('Sélection mémoire gérée invalide.')
    selected = {'access': previous['access'], 'project_id': previous['project_id'], 'scope_id': previous.get('scope_id')}
    if (old or {}).get('status') != 'installed':
        selected['access'] = 'off'
    return selected


def active(old):
    return legacy(old)['access'] != 'off'


def retirement(old, present=False):
    """Description publique (plan, inspection) d'un connecteur hérité à retirer.

    `present` : entrée observée dans la configuration, même si le manifeste ne
    porte plus de droit actif.
    """
    memory = legacy(old)
    if memory['access'] == 'off' and not present:
        return None
    return {'connector': CONNECTOR, 'previous_access': memory['access'] if memory['access'] != 'off' else 'unknown', 'action': 'remove',
            'data': 'Registre mémoire conservé, lisible par memory-inspect ; aucune suppression de données.'}


def legacy_entry(release, state, memory, harness_id):
    """Entrée exactement écrite par les versions antérieures (contrôle de propriété)."""
    if not memory or memory['access'] == 'off':
        return None
    release = Path(release)
    arguments = ['-E', '-s', '-B', str(release / 'Contents/Resources/helpers/reprise_memory_mcp.py'),
                 '--state', str(state), '--project-id', memory['project_id'], '--harness-id', harness_id]
    if memory.get('scope_id') is not None:
        arguments += ['--scope-id', memory['scope_id']]
    if memory['access'] == 'write':
        arguments.append('--allow-write')
    return {'command': str(release / 'Contents/Resources/runtime/bin/python3'), 'args': arguments}
