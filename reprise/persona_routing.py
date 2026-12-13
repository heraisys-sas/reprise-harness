"""Caractéristiques des routes d'un persona et routage automatique (#411 Q8, lot #417).

Lecture seule : route_metrics() et route_choice() d'external_rankings, sur
expert.sqlite de l'état Reprise ouvert en lecture seule. Une métrique absente est
« non mesuré », jamais zéro ; conflict est propagé tel quel ; le choix automatique
ne peut élire qu'une route free/included (D02, #310), garanti par route_choice.
"""
from pathlib import Path
import sqlite3

import external_rankings

UNMEASURED = 'non mesuré'


def channel(route):
    """Canal external_rankings/routing_events d'une route de persona."""
    harness = route.get('harness')
    if harness == 'dsh' and (route.get('provider'), route.get('model')) == ('asi-cloud', 'asi1'):
        return 'asi1'
    return harness


def connect_ro(state):
    path = Path(state) / 'expert.sqlite'
    if not path.exists():
        return None
    db = sqlite3.connect(path.as_uri() + '?mode=ro', uri=True, timeout=2)
    return db


def persona_routes(db, persona):
    """{routes: [...], task_class, automatic: {...}} ; db None = rien de mesuré, déclaré."""
    rows = []
    for route in persona.get('routes', []):
        ch = channel(route)
        metrics = None
        if db is not None:
            try:
                metrics = external_rankings.route_metrics(db, ch, route.get('model'))
            except sqlite3.Error:
                metrics = None
        values = {name: (UNMEASURED if metrics is None or metrics.get(name) is None else metrics[name])
                  for name in external_rankings.METRICS}
        rows.append({'route': route, 'channel': ch, 'metrics': values,
                     'origin': (metrics or {}).get('origin'), 'conflict': bool((metrics or {}).get('conflict'))})
    task_class = persona.get('task_class')
    automatic = {'task_class': task_class, 'choice': None, 'evaluated': False}
    if task_class and db is not None:
        try:
            automatic['choice'] = external_rankings.route_choice(
                db, [(r['channel'], r['route'].get('model')) for r in rows], automatic=True,
                task_class=task_class)
            automatic['evaluated'] = True
        except sqlite3.Error as error:
            automatic['error'] = type(error).__name__
    if task_class and not automatic['evaluated']:
        automatic['note'] = 'non évalué : mesures indisponibles'
    elif task_class and automatic['choice'] is None:
        automatic['note'] = 'aucune route gratuite ou incluse ne satisfait la classe de tâche'
    return {'routes': rows, 'task_class': task_class, 'automatic': automatic,
            'measured': db is not None}
