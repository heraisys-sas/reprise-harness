"""Voie opérateur de reprise_delegate (#441) : même pont, même code, autre identité.

Décisions opérateur 11/12 (#441, https://github.com/heraisys-sas/reprise-harness/issues/441#issuecomment-7629387681) :
- fonction partagée : on construit le même `expert_mcp.Bridge` que l'intégration
  installée et on appelle `Bridge.call('reprise_delegate', ...)` (aucun second chemin) ;
- identité `harness='operator'`, `harness_source='cli'` (précédent reprise_verify) ;
- créneaux partagés : même dossier d'état que l'intégration (`managed.json:state`),
  donc mêmes lignes `expert_active_turns` que les agents.

Les autorisations (programmes dsh/claude/autoclaw, socket Quick Apply, état ChatGPT)
viennent uniquement du manifeste de l'intégration Harness choisie par `--profile` :
rien n'est inventé, aucun profil n'est deviné, aucun repli de backend.
L'écriture de projet (mode implementation, issue) n'est jamais accordée ici.

#467 : `delegate-followup` poursuit un fil déjà ouvert par cette voie (reprise_followup,
même pont, même identité, même audit) ; le mode d'exécution hérité du fil n'est jamais
modifiable ici et aucun nouvel essai n'est fait.

#468 : `delegate-backends` renvoie reprise_backends (lecture seule) annoté de la classe de
facturation DÉCLARÉE du registre (free/included/paid/unknown) et de l'éligibilité au
routage automatique, pour que l'app affiche Gratuit / Inclus / Payant sans rien deviner.
"""
import argparse
import hashlib
import json
import os
import signal
import sys
import time
from pathlib import Path

HARNESS, SOURCE = 'operator', 'cli'
ALLOWED_TOOLS = ['reprise_backends', 'reprise_requests', 'reprise_delegate', 'reprise_followup', 'wait_result']
REQUEST_KEYS = {'question', 'kind', 'request_key', 'backend', 'dsh_route', 'autoclaw_route', 'model',
                'level', 'machine', 'return_mode', 'paths', 'wait_seconds'}
# #467, #485 : suite d'un fil ; ni `mode` (hérité du fil), ni `kind`/`level`
# (non admis par reprise_followup sur le pont), ni chemins de fichiers.
FOLLOWUP_KEYS = {'question', 'thread_id', 'backend', 'request_key', 'model',
                 'dsh_route', 'autoclaw_route', 'return_mode', 'wait_seconds'}
FOLLOWUP_REQUIRED = ('question', 'thread_id', 'backend', 'request_key')
ROUTE_FIELDS = {'dsh': 'dsh_route', 'autoclaw': 'autoclaw_route'}
AUDIT_NAME = 'operator-delegations.jsonl'


class Refused(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message

    def payload(self):
        return {'status': 'refused', 'code': self.code, 'message': self.message,
                'automatic_retry': False, 'dispatched': False}


PROFILE_BACKEND_KEYS = (
    'dsh_program', 'claude_program', 'autoclaw_program', 'desktop_socket', 'chatgpt_state',
    'antigravity_app', 'antigravity_cli_program',
)


def _antigravity_defaults(manifest):
    """Détecte Antigravity.app (#511) et CLI agy (#561) si le manifeste ne les fixe pas (#611)."""
    import claude_code_integration
    app = manifest['antigravity_app'] if 'antigravity_app' in manifest else claude_code_integration.installed_antigravity_app()
    cli = (manifest['antigravity_cli_program'] if 'antigravity_cli_program' in manifest
           else claude_code_integration.installed_agy_program(Path.home()))
    return app, cli


def grants(manifest):
    """kwargs du Bridge depuis managed.json, complétés par auto-détection (décision opérateur 20/12)."""
    import expert_mcp
    if not isinstance(manifest, dict) or not manifest:
        raise Refused('integration_absente',
                      "Aucune intégration Reprise installée dans ce profil Harness : installez-la (Intégrations) avant d'envoyer.")
    state = manifest.get('state')
    if not isinstance(state, str) or not Path(state).is_absolute():
        raise Refused('integration_incomplete', "Manifeste d'intégration sans dossier d'état absolu ; réappliquez l'intégration.")
    detected = expert_mcp.default_backend_paths()
    antigravity_app, antigravity_cli_program = _antigravity_defaults(manifest)
    def _pick(key):
        return manifest[key] if key in manifest else detected.get(key)
    claude_program = _pick('claude_program')
    return {
        'state': state,
        'desktop_socket': _pick('desktop_socket'),
        'chatgpt_state': _pick('chatgpt_state'),
        # #282 : comme les ponts MCP, l'admission ChatGPT est suivie de l'envoi réel ; sans cela
        # la question reste dans le registre local et aucune réponse n'arrive.
        'chatgpt_dispatch': True,
        'claude_program': claude_program,
        'claude_subscription_only': bool(claude_program),
        'dsh_program': _pick('dsh_program'),
        'autoclaw_program': _pick('autoclaw_program'),
        'antigravity_app': antigravity_app,
        'antigravity_cli_program': antigravity_cli_program,
        'antigravity_cli_home': manifest.get('antigravity_cli_home'),
        'antigravity_key_file': manifest.get('antigravity_key_file'),
    }


def load_manifest(home, profile):
    import harness_integration
    if not profile:
        raise Refused('profil_requis', 'Profil Harness requis (--profile) : aucun profil choisi à votre place.')
    try:
        _, _, managed = harness_integration.context(home, profile)
        return harness_integration.manifest(managed)
    except (OSError, ValueError) as error:
        raise Refused('profil_illisible', str(error))


def profiles(home):
    """Profils Harness portant une intégration Reprise, avec les backends qu'elle autorise."""
    import harness_integration
    home = Path(home).expanduser()
    if not (home / 'profiles').is_dir():
        return []
    found = []
    for name in harness_integration.inspect(home)['profiles']:
        try:
            manifest = load_manifest(home, name)
        except Refused:
            continue
        if not manifest:
            continue
        found.append({'profile': name, 'project': manifest.get('project'), 'state': manifest.get('state'),
                      'backends': {key: bool(manifest.get(key)) for key in PROFILE_BACKEND_KEYS}})
    return found


def route_args(route, question, request_key, kind='expertise'):
    """Route de persona {harness, provider, model} → arguments reprise_delegate (sans repli)."""
    if not isinstance(route, dict) or not route.get('harness'):
        raise Refused('route_absente', 'Aucune route à appeler.')
    backend = route['harness']
    args = {'question': question, 'kind': kind, 'request_key': request_key, 'backend': backend,
            'return_mode': 'receipt'}
    if backend in ROUTE_FIELDS:
        if route.get('provider') and route.get('model'):
            args[ROUTE_FIELDS[backend]] = {'provider': route['provider'], 'model': route['model']}
        else:
            import backend_registry
            default_route = backend_registry.auto_route(backend)
            if not default_route:
                raise Refused('route_incomplete', f'Route {backend} : provider et model requis.')
            args[ROUTE_FIELDS[backend]] = dict(default_route)
    elif route.get('model'):
        args['model'] = route['model']
    return args


def request_key_for(sha256):
    """Clé stable par proposition : un double envoi retombe sur la même requête (contrôle d'identité du registre)."""
    if not isinstance(sha256, str) or len(sha256) < 16:
        raise Refused('empreinte_invalide', 'Empreinte de proposition invalide.')
    return 'pilotage-' + sha256[:16]


def _validate(request, allowed=REQUEST_KEYS, required=('question', 'kind', 'request_key')):
    if not isinstance(request, dict):
        raise Refused('requete_invalide', 'Objet JSON attendu.')
    extra = set(request) - allowed
    if extra:
        raise Refused('requete_invalide', 'Champs non admis sur la voie opérateur : ' + ', '.join(sorted(extra)))
    for key in required:
        if not isinstance(request.get(key), str) or not request[key].strip():
            raise Refused('requete_invalide', f'Champ {key} requis.')
    return dict({'return_mode': 'receipt'} | request)


def _audit(state, entry):
    path = Path(state) / AUDIT_NAME
    fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, 'a', encoding='utf-8') as handle:
        handle.write(json.dumps(entry, ensure_ascii=False, sort_keys=True) + '\n')


def _bridge(project_root, grant, factory):
    kwargs = dict(grant)
    state = kwargs.pop('state')
    if factory is None:
        import expert_mcp
        kwargs['metaai_values'] = expert_mcp.metaai_connection(None)
        factory = expert_mcp.Bridge
    bridge = factory(project_root, {}, state, allowed_tools=ALLOWED_TOOLS, **kwargs)
    bridge.client_name, bridge.client_source = HARNESS, SOURCE
    return bridge, state


def _close(bridge, factory):
    if factory is None:
        import expert_mcp
        expert_mcp.close_bridge(bridge)
    elif hasattr(bridge, 'close'):
        bridge.close()


def _call(bridge, tool, request):
    """Appel du pont. Arrêt demandé par l'opérateur (SIGTERM) : le tour est fini avec ce processus,
    il est donc inscrit « interrupted » ; sinon la même question resterait refusée comme incertaine.
    Exception : un tour natif Codex continue dans codexd, son incertitude est conservée."""
    try:
        return bridge.call(tool, request)
    except SystemExit:
        store, key = getattr(bridge, 'requests', None), request['request_key']
        if store is not None and store.lookup({'request_key': key}).get('state') == 'indeterminate' \
                and store.phase(key) is None:
            store.finish(key, {'status': 'interrupted', 'backend': request.get('backend'), 'turn_completed': False,
                               'reason': "Réponse arrêtée par l'opérateur."})
        raise


def unwind_on_sigterm():
    """SIGTERM (délai ou bouton Arrêter de l'app) déroule les finally du pont, qui libèrent le
    créneau partagé et nettoient le processus du backend ; un second signal ne coupe pas ce ménage."""
    def terminate(signum, frame):
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        raise SystemExit(128 + signum)
    signal.signal(signal.SIGTERM, terminate)
    signal.pthread_sigmask(signal.SIG_UNBLOCK, [signal.SIGTERM])  # l'app peut lancer depuis un thread qui le bloque


def delegate(project_root, grant, request, factory=None, now=time.time):
    """Un appel Bridge.call('reprise_delegate'), sans nouvel essai ; trace l'identité opérateur."""
    request = _validate(request)
    bridge, state = _bridge(project_root, grant, factory)
    try:
        result = _call(bridge, 'reprise_delegate', request)
    finally:
        _close(bridge, factory)
    result = dict(result) if isinstance(result, dict) else {'status': 'error', 'result': result}
    result['requested_by'] = {'harness': HARNESS, 'harness_source': SOURCE}
    _audit(state, {'ts': now(), 'request_key': request['request_key'], 'backend': request.get('backend'),
                   'harness': HARNESS, 'harness_source': SOURCE, 'status': result.get('status'),
                   'question_sha256': hashlib.sha256(request['question'].encode()).hexdigest()})
    return result


def followup(project_root, grant, request, factory=None, now=time.time):
    """#467 : un appel Bridge.call('reprise_followup') sur un fil existant, sans nouvel essai ;
    même identité opérateur et même journal d'audit que delegate()."""
    request = _validate(request, FOLLOWUP_KEYS, FOLLOWUP_REQUIRED)
    bridge, state = _bridge(project_root, grant, factory)
    try:
        result = _call(bridge, 'reprise_followup', request)
    finally:
        _close(bridge, factory)
    result = dict(result) if isinstance(result, dict) else {'status': 'error', 'result': result}
    result['requested_by'] = {'harness': HARNESS, 'harness_source': SOURCE}
    _audit(state, {'ts': now(), 'tool': 'reprise_followup', 'request_key': request['request_key'],
                   'thread_id': request['thread_id'], 'backend': request.get('backend'),
                   'harness': HARNESS, 'harness_source': SOURCE, 'status': result.get('status'),
                   'question_sha256': hashlib.sha256(request['question'].encode()).hexdigest()})
    return result


def annotate_backends(result):
    """Ajoute à chaque backend sa facturation déclarée et son éligibilité automatique (#468, #310)."""
    import backend_registry
    if not isinstance(result, dict) or not isinstance(result.get('backends'), list):
        return result
    annotated = []
    for item in result['backends']:
        if not isinstance(item, dict) or not isinstance(item.get('id'), str):
            annotated.append(item)
            continue
        name = item['id']
        extra = {'billing_class': backend_registry.billing(name),
                 'auto_eligible': backend_registry.auto_declared(name)}
        if backend_registry.routed(name):
            extra['route_billing'] = backend_registry.route_billing_table(name)
            extra['auto_route'] = backend_registry.auto_route(name)
        annotated.append(item | extra)
    return result | {'backends': annotated, 'billing_classes': list(backend_registry.BILLING_CLASSES)}


def backends(project_root, grant, factory=None):
    """#468 : reprise_backends par le pont opérateur, annoté ; lecture seule, aucune inférence."""
    bridge, _ = _bridge(project_root, grant, factory)
    try:
        return annotate_backends(bridge.call('reprise_backends', {}))
    finally:
        _close(bridge, factory)


def receipt(project_root, grant, request_key, factory=None, view='receipt', offset=0):
    """Lecture non bloquante (reprise_requests) : vue receipt, ou page de la réponse (6000 caractères) ; aucune inférence."""
    if view not in ('receipt', 'page'):
        raise Refused('vue_inconnue', 'Vue receipt ou page attendue.')
    lookup = {'request_key': request_key, 'view': view}
    if view == 'page':
        lookup |= {'offset': offset, 'max_chars': 6000}
    bridge, _ = _bridge(project_root, grant, factory)
    try:
        if offset:  # Le registre exige l'empreinte pour toute page après la première.
            first = bridge.call('reprise_requests', {'request_key': request_key, 'view': 'receipt'})
            if first.get('result_sha256'):
                lookup['result_sha256'] = first['result_sha256']
        return bridge.call('reprise_requests', lookup)
    finally:
        _close(bridge, factory)


CHATGPT_REFUSALS = {
    'holder_unavailable': "ReChatGPT n'est pas disponible : ouvrez-la puis renvoyez la demande.",
    'draft_conflict': "Un brouillon occupe le champ de saisie de ReChatGPT : videz-le puis renvoyez la demande.",
}


def _answer_text(found, result):
    """Texte de la réponse : champ response, ou objet rendu par Meta AI (reponse/raw)."""
    for value in (found.get('response'), result.get('response'), result.get('reponse'), result.get('raw')):
        if isinstance(value, dict):
            value = value.get('response') or value.get('text')
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _missing_answer(found, result):
    """(état, message) quand aucun texte n'est disponible : attente réelle ou cause nommée."""
    dispatch = result.get('dispatch_receipt') if isinstance(result.get('dispatch_receipt'), dict) else {}
    if result.get('status') == 'dispatch_refused':
        cause = result.get('dispatch_reason') or dispatch.get('reason') or 'motif inconnu'
        return 'failed', CHATGPT_REFUSALS.get(cause, f"ChatGPT n'a pas reçu la demande ({cause}).")
    if result.get('delivery') == 'not_delivered':
        return 'failed', f"La demande n'a pas été remise ({result.get('delivery_reason') or 'motif inconnu'})."
    if result.get('delivery') in ('sent_uncaptured', 'captured_incomplete'):
        return 'failed', "ChatGPT a reçu la demande, mais sa réponse n'a pas pu être lue : ouvrez ReChatGPT pour la consulter."
    if result.get('admission_only') and not found.get('completed'):
        if result.get('backend') == 'chatgpt':  # réponse captée pendant l'envoi : rien n'arrivera plus tard
            cause = result.get('dispatch_error') or dispatch.get('reason') or dispatch.get('status')
            return 'failed', ("L'envoi à ChatGPT n'est pas confirmé" + (f' ({cause})' if cause else '')
                              + ' : vérifiez dans ReChatGPT avant de renvoyer la demande.')
        return 'waiting', None
    if found.get('state') in ('running', 'pending'):
        return 'waiting', None
    if found.get('status') == 'not_found':
        return 'failed', 'Demande introuvable dans le registre.'
    cause = result.get('reason') or result.get('message') or result.get('error')
    return 'failed', str(cause) if cause else f"Aucune réponse (état : {result.get('status') or found.get('state') or 'inconnu'})."


def answer(project_root, grant, request_key, factory=None):
    """Réponse à afficher dans le chat Pilotage : {state, text, message}, jamais le reçu brut.
    thread_id : conversation du backend à poursuivre avec delegate-followup, s'il y en a une.

    state : answered, needs_review (texte à relire), waiting (réponse différée) ou failed.
    Lecture seule du registre, aucune inférence."""
    bridge, _ = _bridge(project_root, grant, factory)
    try:
        found = bridge.call('reprise_requests', {'request_key': request_key, 'view': 'full'})
    finally:
        _close(bridge, factory)
    result = found.get('result') if isinstance(found.get('result'), dict) else {}
    base = {'status': 'ok', 'request_key': request_key, 'backend': found.get('backend') or result.get('backend'),
            'thread_id': result.get('thread_id') if result.get('resumable') is True else None}
    text = _answer_text(found, result)
    if text is None or found.get('status') == 'failed':
        state, message = _missing_answer(found, result)
        return base | {'state': state, 'text': text, 'message': message}
    review = result.get('status') == 'needs_review' or bool(result.get('needs_review'))
    message = None
    if review:
        message = ('Des fichiers du projet ont changé pendant la demande.' if result.get('input_changed')
                   else 'Réponse peut-être incomplète.')
    return base | {'state': 'needs_review' if review else 'answered', 'text': text, 'message': message}


def main(argv):
    parser = argparse.ArgumentParser(prog='reprise', description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest='command', required=True)
    for name in ('delegate', 'delegate-followup', 'delegate-backends', 'delegate-receipt', 'delegate-profiles'):
        command = sub.add_parser(name)
        command.add_argument('--home', default=os.environ.get('DSH_HOME') or str(Path.home() / '.dsh'))
        if name != 'delegate-profiles':
            command.add_argument('--profile', default=None)
            command.add_argument('--project-root', default=None)
        if name == 'delegate-receipt':
            command.add_argument('--request-key', required=True)
            command.add_argument('--view', choices=('receipt', 'page', 'answer'), default='receipt')
            command.add_argument('--offset', type=int, default=0)
    args = parser.parse_args(argv)

    unwind_on_sigterm()
    try:
        if args.command == 'delegate-profiles':
            result = {'status': 'ok', 'profiles': profiles(args.home)}
        else:
            profile = args.profile
            if not profile:
                found = profiles(args.home)
                if len(found) == 1:
                    profile = found[0]['profile']
                elif any(item['profile'] == 'desktop' for item in found):
                    profile = 'desktop'
                else:
                    raise Refused('profil_requis', 'Profil Harness requis (--profile) : plusieurs ou aucun profil trouvé.')
            manifest = load_manifest(args.home, profile)
            grant = grants(manifest)
            if args.project_root:
                root = Path(args.project_root).expanduser()
            elif manifest.get('project') is not None:
                project_val = manifest.get('project')
                if not isinstance(project_val, str) or not Path(project_val).is_absolute():
                    raise Refused('projet_invalide', 'Chemin project du manifeste invalide (chaîne absolue attendue).')
                root = Path(project_val)
            else:
                from expert_mcp import safe_default_project_root
                try:
                    root = Path(safe_default_project_root())
                except (SystemExit, ValueError) as error:
                    raise Refused('projet_interdit', str(error))
            if not root.is_dir():
                raise Refused('projet_absent', f'Dossier projet introuvable : {root}')
            if args.command in ('delegate', 'delegate-followup'):
                try:
                    request = json.load(sys.stdin)
                except ValueError:
                    raise Refused('requete_invalide', 'JSON illisible sur stdin.')
                call = delegate if args.command == 'delegate' else followup
                result = call(str(root), grant, request)
            elif args.command == 'delegate-backends':
                result = backends(str(root), grant)
            elif args.view == 'answer':
                result = answer(str(root), grant, args.request_key)
            else:
                result = receipt(str(root), grant, args.request_key, view=args.view, offset=args.offset)
    except Refused as refused:
        print(json.dumps(refused.payload(), ensure_ascii=False))
        return 2
    except ValueError as error:
        print(json.dumps({'status': 'refused', 'code': 'requete_refusee', 'message': str(error),
                          'automatic_retry': False}, ensure_ascii=False))
        return 2
    print(json.dumps(result, ensure_ascii=False, default=str))
    return 0


if __name__ == '__main__':
    sys.exit(main(sys.argv[1:]))
