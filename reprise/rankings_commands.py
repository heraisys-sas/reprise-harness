"""CLI des classements externes (#436, #516) : état, relevé, recherche et correspondances.

Toutes les commandes travaillent sur state/expert.sqlite, la base que lisent le
routeur (expert_mcp) et les personas. Sortie JSON {status: ok|refused, ...}.
"""
import argparse
import json
from pathlib import Path
import sqlite3

from app_paths import state_directory
import external_rankings
import routing_events

COMMANDS = ('rankings-status', 'rankings-refresh', 'rankings-models', 'rankings-map',
            'rankings-map-set', 'rankings-map-unset')


def connect(root):
    state = state_directory(Path(root))
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    db = sqlite3.connect(state / 'expert.sqlite', timeout=5)
    routing_events.setup(db)
    return db


def run(db, args):
    if args.command == 'rankings-status':
        return external_rankings.status(db)
    if args.command == 'rankings-refresh':
        sources = [args.source] if args.source else None
        report = external_rankings.refresh_due(db, sources=sources, force=True)
        return {'report': report, **external_rankings.status(db)}
    if args.command == 'rankings-models':
        return {'models': external_rankings.search_models(db, args.query or '', args.limit)}
    if args.command == 'rankings-map':
        return {'map': external_rankings.map_rows(db)}
    if args.command == 'rankings-map-set':
        return external_rankings.map_set(db, args.target, args.model)
    return external_rankings.map_unset(db, args.target, args.model)


def main(root, argv):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    commands.add_parser('rankings-status', help='état des sources : volume, fraîcheur, erreur, échéance')
    refresh = commands.add_parser('rankings-refresh', help='relève maintenant, sans attendre le TTL')
    refresh.add_argument('--source', choices=external_rankings.REFRESH_SOURCES)
    models = commands.add_parser('rankings-models', help='modèles relevés, rapprochés entre sources')
    models.add_argument('--query', default='')
    models.add_argument('--limit', type=int, default=50)
    commands.add_parser('rankings-map', help='correspondances canal ou route → modèle relevé')
    for name in ('rankings-map-set', 'rankings-map-unset'):
        sub = commands.add_parser(name)
        sub.add_argument('--target', required=True, help='canal (codex) ou route (autoclaw/GLM-5.3)')
        sub.add_argument('--model', required=True, help='identifiant tel que relevé par la source')
    args = parser.parse_args(argv)
    try:
        db = connect(root)
        try:
            result = {'status': 'ok', **run(db, args)}
        finally:
            db.close()
    except (OSError, ValueError, sqlite3.Error) as error:
        print(json.dumps({'status': 'refused', 'message': str(error)}, ensure_ascii=False))
        return 1
    print(json.dumps(result, ensure_ascii=False))
    return 0
