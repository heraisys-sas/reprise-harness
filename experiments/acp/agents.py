"""Tout ce qui est propre à un agent : adaptateur, commande, mode qui soumet les actions, journal natif."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE.parent.parent / 'reprise'))
from engines import executable  # noqa: E402 — mêmes emplacements que Reprise, dont ChatGPT.app

NODE = HERE / 'node_modules'
KEEP_ENV = ('PATH', 'HOME', 'USER', 'LOGNAME', 'TMPDIR', 'LANG', 'LC_ALL')  # G1 : aucune clé API
CODEX_ACTIONS = ('CommandExecution', 'FileChange', 'McpToolCall', 'DynamicToolCall', 'WebSearch')
AGENTS = {
    'claude': {'package': '@agentclientprotocol/claude-agent-acp@0.119.2', 'bin': 'claude-agent-acp',
               'cli': 'claude', 'cli_env': 'CLAUDE_CODE_EXECUTABLE', 'env': {}, 'mode': 'default',
               'native': '.claude/projects/*/{session}.jsonl'},
    'codex': {'package': '@agentclientprotocol/codex-acp@2.17.0', 'bin': 'codex-acp',
              'cli': 'codex', 'cli_env': 'CODEX_PATH', 'env': {'NO_BROWSER': '1'}, 'mode': 'read-only',
              'native': '.codex/sessions/*/*/*/*{session}.jsonl'},
}


def installed():
    return [name for name, row in AGENTS.items() if executable(row['cli'])]


def ensure_adapters():
    """Installe une fois les adaptateurs, sans second exemplaire des agents eux-mêmes."""
    if all((NODE / '.bin' / row['bin']).exists() for row in AGENTS.values()):
        return
    if not shutil.which('npm'):
        sys.exit('Les adaptateurs ACP demandent Node.js 22 ou plus récent (npm introuvable).')
    print('Installation des adaptateurs ACP dans experiments/acp/node_modules…', file=sys.stderr)
    subprocess.run(['npm', 'install', '--prefix', str(HERE), '--omit=optional', '--ignore-scripts', '--no-save',
                    '--no-package-lock', '--no-audit', '--no-fund', '--silent',
                    *(row['package'] for row in AGENTS.values())], check=True)


def launch(name, extra=None):
    """Commande et environnement de l'adaptateur, branché sur l'agent déjà installé."""
    row = AGENTS[name]
    env = {key: os.environ[key] for key in KEEP_ENV if key in os.environ}
    env.update(row['env'], **{row['cli_env']: executable(row['cli'])}, **(extra or {}))
    return [str(NODE / '.bin' / row['bin'])], env


def native_actions(name, home, session):
    """Identifiants des actions déjà présentes dans le journal natif de l'agent."""
    found = set()
    for path in Path(home).glob(AGENTS[name]['native'].format(session=session)):
        for line in path.read_text(encoding='utf-8').splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if name == 'claude':
                content = (row.get('message') or {}).get('content')
                found |= {block['id'] for block in content if isinstance(block, dict)
                          and block.get('type') == 'tool_use'} if isinstance(content, list) else set()
            else:  # l'appel `exec` d'un modèle récent n'est qu'une enveloppe : compter ce qu'il a lancé
                item = (row.get('payload') or {}).get('item') or {}
                if item.get('type') in CODEX_ACTIONS and row['payload'].get('type') == 'item_completed':
                    found.add(item['id'])
    return found
