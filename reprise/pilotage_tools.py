"""Outils du Pilotage (demande opérateur 28/12) : un outil par question, résultat rendu en Markdown.

Des règles de mots choisissent l'outil (`choose`), puis Reprise l'exécute et écrit la réponse : aucun
modèle ne décide ni ne reformule. Mesure du 28/12 : le modèle Apple ne trouvait que 4 outils sur 9 et
lançait les tests à tort ; une demande hors des règles part donc au modèle local puis à ASI1. Aucun outil n'en appelle un autre et
rien n'est relancé : un essai de route par demande, relu s'il est récent, trois échecs au plus par
période de dix minutes (« pas de test en boucle infinie », décision opérateur 28/12). Aucun ne change la configuration.
"""
import argparse
from concurrent.futures import ThreadPoolExecutor
import difflib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
import unicodedata

from app_paths import state_directory

ROOT = Path(__file__).resolve().parent
TOOLS = ('routes', 'quotas', 'demandes', 'diagnostic', 'tests', 'essai', 'memoire', 'issues')
TRIAL_WINDOW = 600
TRIAL_LIMIT = 3
VERIFY_WAIT = 1800  # au-delà, les tests continuent sans le chat
TRIAL_QUESTION = 'Essai de la route par Reprise : réponds seulement « OK ».'
BILLING = {'free': 'gratuit', 'included': 'inclus dans un abonnement', 'paid': 'payant', 'unknown': 'coût non déclaré'}
QUOTAS = (('codex-server', 'Codex'), ('claude-code', 'Claude Code'))
STATES = {'recorded': 'terminée', 'running': 'en cours', 'pending': 'en attente', 'awaiting_human': 'attend votre accord',
          'indeterminate': 'interrompue ou incertaine'}
# Du plus précis au plus général : « claude desktop » avant « claude ».
NAMES = (('claude desktop', 'claude-desktop'), ('claude', 'claude-code'), ('codex', 'codex'), ('chatgpt', 'chatgpt'),
         ('meta', 'metaai'), ('asi1', 'dsh'), ('dsh', 'dsh'), ('deepseek harness', 'dsh'), ('autoclaw', 'autoclaw'),
         ('antigravity', 'antigravity-app'), ('agy', 'antigravity-cli'), ('ssh', 'remote-ssh'), ('distant', 'remote-ssh'),
         ('foundation', 'foundation-models'), ('afm', 'foundation-models'))


def _fold(text):
    text = unicodedata.normalize('NFKD', str(text).casefold())
    return ''.join(c for c in text if not unicodedata.combining(c))


def named_routes(request):
    """Backends nommés dans la demande, dans l'ordre de NAMES, sans doublon."""
    text, found = _fold(request), []
    for name, backend in NAMES:
        text, count = re.subn(r'\b%s\b' % re.escape(name), ' ', text)
        if count and backend not in found:
            found.append(backend)
    return found


_LEAD = r"^(?:(?:bonjour|dis|stp|est-ce que|peux-tu|tu peux|pourrais-tu|merci de)[ ,]+)*"
_END = r'(?: (?:stp|svp|bien|maintenant|encore|toujours|actuellement|aujourd\'hui))*$'
_WORKS = r'(?:marche|fonctionne|repond)(?:-t-(?:il|elle))?'
# Demande de travail sur un texte ou du code : jamais un outil, même si elle en cite un.
_WORK = re.compile(_LEAD + r'(?:traduis|traduire|ecris|ecrire|redige|corrige|corriger|ajoute|ajouter|cree|creer|explique|expliquer|resume|'
                   r'analyse|analyser|reformule|implemente|modifie|modifier|code|coder|fais|faire|documente|propose|supprime)\b')
# « @ » remplace un nom de route. L'ordre compte : une panne avant un simple essai.
_RULES = tuple((tool, re.compile(pattern)) for tool, pattern in (
    ('tests', _LEAD + r"(?:re)?(?:lance|lancer|execute|executer|passe|passer) (?:moi )?(?:(?:tous|toute|toutes) )?(?:les |la suite (?:complete )?"
              r"(?:de |des )?|mes )?tests?(?: (?:du|de ce|de mon) (?:projet|depot)| de reprise| complets?| unitaires| au complet)*" + _END),
    ('diagnostic', r"\bpourquoi\b.*@.*\b(?:repond|marche|fonctionne|demarre|connecte)\w*\b.*\b(?:pas|plus)\b"),
    ('diagnostic', r"@ (?:ne |n')?(?:repond|marche|fonctionne|demarre) (?:pas|plus)\b"),
    ('diagnostic', r"\bqu'?est-ce qui (?:ne (?:marche|fonctionne|repond) (?:pas|plus)|est (?:mal configure|bloque))(?: dans reprise)?" + _END),
    ('diagnostic', r"\bdiagnosti(?:c|que)\b.*(?:@|\breprise\b)"),
    ('essai', _LEAD + r"(?:essaie|essaye|essayer|teste|tester|verifie|verifier)(?: si)?(?: (?:la route|l'agent|le|la))? @(?: " + _WORKS + ')?' + _END),
    ('essai', _LEAD + r"(?:est-ce que )?(?:(?:la route|l'agent|le|la) )?@ " + _WORKS + _END),
    ('quotas', r"\b(?:quel|quels|combien|reste|restant|restants|etat|voir|mes|mon|montre|affiche)\b.*\bquotas?\b"),
    ('quotas', r"^quotas?\b"),
    ('quotas', r"\breste(?:-t-il)? combien\b.*@|\bcombien\b.*\breste\b.*@"),
    ('demandes', r"\bou en (?:est|sont)\b.*\b(?:demandes?|taches?|delegations?)\b"),
    ('demandes', r"\b(?:demandes?|delegations?) (?:sont )?(?:en cours|en attente|interrompues?|coupees?)" + _END),
    ('routes', r"\b(?:quels?|quelles?|liste|lister|montre|affiche|voir)\b.*\b(?:agents?|routes?|modeles?|experts?)\b.*"
               r"\b(?:disponibles?|actifs?|actives?|configure(?:e?s?)|gratuite?s?|prete?s?)\b"),
    ('routes', r"^qui (?:peut|sait) (?:me |nous )?repondre(?: gratuitement| maintenant)?" + _END),
    ('issues', _LEAD + r"(?:(?:combien|nombre|quel(?:le)?s?|liste|lister|montre|affiche|donne|voir|est|sont|y|a-t-il|il|le|la|les|des|de|du|moi|mes|nos|toutes?|tous|vois|tu|avons|nous)[ -]|d')*(?:issues?|tickets?|pull requests?|prs?)\b"
               r"(?:,| (?:et|ou|d'|de|du|des|les?|ce|sur|dans|projet|depot|reprise|issues?|prs?|pull requests?|sont|sont-elles|y a-t-il|il y a|"
               r"avons-nous|a-t-on|on a|ouverte?s?|en cours|en attente|restantes?|actuelles?))*" + _END),
    ('issues', r"^(?:lesquel(?:le)?s|quel(?:le)?s (?:issues?|prs?|pull requests?|tickets?))\b.*\b(?:attribue|assigne|reserve|prise?)e?s?\b"),
    ('issues', r"\b(?:issues?|prs?|pull requests?|tickets?) (?:sans (?:agent|harness)|(?:non|pas) (?:attribue|assigne|reserve)e?s?)" + _END),
    ('diagnostic', r"\b(?:connexions?|liaisons?)\b.*\b(?:vert|verte?s|rouges?|oranges?)" + _END),
    ('memoire', r"\bqu'?(?:e |')?(?:avait-on|a-t-on|avons-nous|avions-nous|on avait|on a) (?:deja )?(?:decide|choisi|retenu|note)\b"),
    ('memoire', r"\b(?:quelle|quelles|rappelle|retrouve)\b.*\bdecisions?\b"),
))
MAX_REQUEST = 160
_RESUME = re.compile(_LEAD + r"(?:reprends|reprendre|continue|continuer|relance|relancer|reessaie|reessayer) (?:la |ma |cette )?(?:derniere )?"
                     r"(?:tache|demande|question|reponse|delegation)(?: (?:coupee|interrompue|arretee|echouee|precedente))*" + _END)
_TO = r"(?:l'agent |la route |l'app )?@(\d+)@"
_RECIPIENT = tuple(re.compile(pattern) for pattern in (
    _LEAD + r'(?:envoie|envoyer|demande|demander|confie|confier|transmets|transmettre|delegue|deleguer|soumets|soumettre|pose|poser)\b[^@]{0,120}\ba ' + _TO,
    _LEAD + r'(?:fais|faire)\b[^@]{0,200}\b(?:par|a|avec) ' + _TO,
    r'^' + _TO + r' ?[,:] ?\S',
    _WORK.pattern + r'[^@]{0,200}\b(?:avec|via|par) ' + _TO + '$',
))
RECIPIENT_NOTE = 'Cette demande vous est destinée : traitez-la vous-même, sans la déléguer.\n\n'


# Fautes de frappe courantes (« conbien ») : seulement vers ces mots, à une lettre près.
_SPELLING = ('combien', 'agents', 'connexions', 'issues', 'quotas')


def _normal(request):
    text = ' '.join(_fold(request).replace('’', "'").split()).strip(' ?!.')
    text = re.sub(r'\by[ -]a[ -]?t?[ -]?il\b', 'y a-t-il', text)
    return re.sub(r'\b[a-z]{6,}\b', lambda m: (difflib.get_close_matches(m[0], _SPELLING, 1, 0.85) or [m[0]])[0]
                  if m[0] + 's' not in _SPELLING else m[0], text)


def marked(request):
    """Demande normalisée où chaque nom de route devient « @rang@ », rang dans NAMES."""
    text = _normal(request)
    for index, (name, _) in enumerate(NAMES):
        text = re.sub(r'(?<!@)\b%s\b(?!@)' % re.escape(name), f'@{index}@', text)
    return text


def recipient(request):
    """Backend à qui la demande est confiée par son nom (« fais relire ce projet par Codex »), ou None.
    Citer un agent ne suffit pas : « pourquoi Codex est lent ? » n'est pas une délégation."""
    text = marked(request)
    found = next((match for pattern in _RECIPIENT if (match := pattern.search(text))), None)
    return NAMES[int(found.group(1))][1] if found else None


def resumes(request):
    """« Reprends la tâche coupée » : l'app repose la dernière question restée sans réponse."""
    return bool(_RESUME.match(_normal(request)))


# Nature d'une demande que des mots suffisent à reconnaître. Le petit modèle, seul, refusait la moitié des
# demandes simples et inventait à quoi sert Reprise (essais du 28/12).
_SOCIAL = re.compile(r"^(?:(?:bonjour|bonsoir|salut|coucou|hello|merci|ok|d'accord|parfait|super|au revoir|bonne (?:nuit|soiree|journee)|"
                     r"beaucoup|bien|ca va|c'est (?:clair|bon|parfait|note)|tout le monde|a demain|a toi)[ ,!.?]*)+$")
_GIVEN_TEXT = re.compile(_LEAD + r"(?:reformule|corrige|traduis|resume|raccourcis|simplifie)(?:r|z)?\b[^:]{0,60}: ?\S+ \S+")
_SUM = re.compile(r"\b(?:combien|total|calcule|fait|font|reste|moyenne|pourcentage)\b|%")
_COUNTED = re.compile(r"\b(?:tests?|agents?|routes?|quotas?|versions?|lignes?|fichiers?|commits?|branches?)\b|#\d|@")
_PROJECT = re.compile(r"\b(?:reprise|issues?|prs?|pull requests?|tickets?|depot|(?:ce|le|du|mon) projet)\b")


def kind(request):
    """« texte » fourni à transformer, « politesse », « calcul » en phrase, « projet » (jamais au modèle local),
    ou None : le modèle local trie lui-même."""
    text = _normal(request)
    if _GIVEN_TEXT.match(text):
        return 'texte'
    if _SOCIAL.match(text):
        return 'politesse'
    if _PROJECT.search(text):
        return 'projet'
    if (len(text) <= MAX_REQUEST and len(re.findall(r'\d+(?:[.,]\d+)?', text)) >= 2
            and _SUM.search(text) and not _COUNTED.search(marked(request))):
        return 'calcul'
    return None


def choose(request):
    """Outil qui répond à toute la demande, ou None. Une demande longue ou un travail à faire part au modèle."""
    text = _normal(request)
    if not text or len(text) > MAX_REQUEST or _WORK.match(text):
        return None
    for name, _ in NAMES:
        text = re.sub(r'\b%s\b' % re.escape(name), '@', text)
    return next((tool for tool, pattern in _RULES if pattern.search(text)), None)


def _links():
    import links_status
    return links_status.status(ROOT, state_directory(ROOT))['nodes']


def routes(context):
    import backend_registry
    usable, blocked, absent = [], [], []
    for node in context.links():
        if node['group'] != 'routes':
            continue
        backend = node['id'].split(':', 1)[1]
        if node['level'] in ('ready', 'configured'):
            route = backend_registry.auto_route(backend)
            billing = backend_registry.route_billing_of(backend, route) if route else backend_registry.billing(backend)
            usable.append(f"- **{node['name']}** : {BILLING.get(billing, billing)}")
        elif node['level'] == 'absent':
            absent.append(node['name'])
        else:
            blocked.append(f"- **{node['name']}** : {node['detail']}")
    parts = ['**Routes configurées**\n' + '\n'.join(usable) if usable else 'Aucune route configurée.']
    if blocked:
        parts.append('**À corriger avant usage**\n' + '\n'.join(blocked))
    if absent:
        parts.append('Non installées : ' + ', '.join(absent) + '.')
    parts.append('« Configurée » ne prouve pas que la route répond : demandez « essaie la route … » pour le vérifier.')
    return '\n\n'.join(parts)


def _read_quota(engine):
    done = subprocess.run([sys.executable, str(ROOT / 'reprise'), 'quota-status', '--engine', engine, '--refresh'],
                          capture_output=True, text=True, timeout=60)
    return json.loads(done.stdout)


def _window(window):
    minutes = window.get('duration_minutes')
    label = ('période non précisée' if not minutes else f'{minutes / 1440:g} jours' if minutes >= 2880 and minutes % 1440 == 0
             else f'{minutes / 60:g} heures' if minutes % 60 == 0 else f'{minutes:g} minutes')
    left = window.get('remaining_percent')
    most = window.get('used_percent_min')  # relevé ancien : la consommation n'a pu qu'augmenter
    text = f'{label} : ' + (f'reste {round(left)} %' if left is not None else
                            f'reste au plus {round(100 - most)} %' if most is not None else 'reste non mesuré')
    reset = window.get('resets_at')
    if isinstance(reset, (int, float)) and reset > time.time():
        text += time.strftime(', remise à zéro le %d/%m à %H:%M', time.localtime(reset))
    return text


def quotas(context):
    def one(item):
        engine, name = item
        try:
            data = context.quota(engine)
        except (OSError, ValueError, subprocess.SubprocessError):
            return f'- **{name}** : lecture impossible'
        windows = [w for pool in data.get('pools') or [] for w in pool.get('windows') or []]
        if not windows:
            return f'- **{name}** : non mesuré'
        old = ' (relevé ancien)' if data.get('freshness') in ('stale', 'reset_elapsed') else ''
        return f'- **{name}**{old} : ' + ' ; '.join(_window(w) for w in windows)
    with ThreadPoolExecutor(len(QUOTAS)) as pool:
        lines = list(pool.map(one, QUOTAS))
    return '**Quotas**\n' + '\n'.join(lines) + '\n\nLes autres routes ne publient pas de quota que Reprise sache lire.'


def requests(context):
    rows = context.requests()
    if not rows:
        return "Aucune demande déléguée n'est enregistrée pour ce projet."
    wanted = named_routes(context.request)
    chosen = [row for row in rows if row.get('backend') in wanted] if wanted else rows
    if not chosen:
        return 'Aucune demande enregistrée pour cette route dans ce projet.'
    unfinished = [row for row in chosen if row['state'] != 'recorded']
    lines = [f"- {row.get('backend') or 'route inconnue'} : {STATES.get(row['state'], row['state'])}" for row in unfinished[:10]]
    done = len(chosen) - len(unfinished)
    parts = ['**Demandes non terminées**\n' + '\n'.join(lines) if lines else 'Aucune demande en cours ni interrompue.']
    if len(unfinished) > 10:
        parts.append(f'Et {len(unfinished) - 10} autres non terminées.')
    parts.append(f'{done} terminée{"s" if done > 1 else ""} parmi les {len(chosen)} dernières.')
    return '\n\n'.join(parts)


def diagnostic(context):
    nodes = context.links()
    wanted = named_routes(context.request)
    if wanted:
        by_id = {node['id']: node for node in nodes}
        lines = []
        for backend in wanted:
            node = by_id.get('route:' + backend)
            if node is None:
                continue
            lines.append(f"- **{node['name']}** : {node['label']}. {node['detail']}")
            lines += [f"  - dépend de {by_id[d]['name']} : {by_id[d]['label']}. {by_id[d]['detail']}"
                      for d in node['depends_on'] if d in by_id]
        if lines:
            return '**Diagnostic**\n' + '\n'.join(lines)
    broken = [n for n in nodes if n['level'] in ('problem', 'blocked', 'todo')]
    if not broken:
        return 'Aucun blocage détecté dans les routes, les relais et les services de Reprise.'
    return '**À corriger**\n' + '\n'.join(f"- **{n['name']}** ({n['label']}) : {n['detail']}" for n in broken)


def tests(context):
    level = 'full' if re.search(r'\b(complet|complete|completement|tous|toute|entier|entiere)\b', _fold(context.request)) else 'targeted'
    result = context.verify(level)
    verdict = result.get('verdict')
    if verdict is None:
        if result.get('status') == 'running':
            return 'Les tests continuent en arrière-plan. Reposez la question plus tard : ils ne seront pas relancés.'
        return result.get('reason') or result.get('message') or 'Les tests ne sont pas partis.'
    counts, failed = verdict.get('counts') or {}, verdict.get('failed_tests') or []
    titles = {'passed': 'Tests réussis', 'failed': 'Tests en échec', 'flaky': 'Tests instables',
              'known_failures': 'Seuls des échecs déjà présents avant ces changements', 'timeout': 'Délai des tests dépassé',
              'error': "Les tests n'ont pas pu s'exécuter"}
    head = f"**{titles.get(verdict.get('status'), verdict.get('status'))}**"
    if counts.get('tests'):
        head += f" : {counts['tests']} exécutés, {counts.get('failures', 0) + counts.get('errors', 0)} en échec, {counts.get('skipped', 0)} sautés"
    parts = [head + '.']
    if failed:
        parts.append('\n'.join(f'- `{name}`' for name in failed[:10]) + (f'\n- et {len(failed) - 10} autres' if len(failed) > 10 else ''))
    if verdict.get('partial'):
        parts.append('Seuls les tests liés aux changements ont été lancés ; demandez « tous les tests » pour la suite complète.')
    if verdict.get('cached'):
        parts.append("Résultat déjà connu pour ces fichiers : rien n'a été relancé.")
    return '\n\n'.join(parts)


def trial(context):
    wanted = named_routes(context.request)
    if len(wanted) != 1:
        return ("Précisez une seule route à essayer, par exemple « essaie la route Codex »." if not wanted
                else "J'essaie une seule route à la fois : laquelle ?")
    backend = wanted[0]
    began = time.monotonic()
    sent, answer = context.trial(backend)
    name = next((n['name'] for n in context.links() if n['id'] == 'route:' + backend), backend)
    if sent.get('status') != 'ok':
        return f"**{name} ne répond pas.** {sent.get('message') or 'Cause inconnue.'}\n\nAucun autre essai n'est lancé."
    if answer.get('state') == 'waiting':
        return f"**{name}** a reçu l'essai ; sa réponse arrivera dans son application. Aucun autre essai n'est lancé."
    if answer.get('state') == 'failed':
        return f"**{name} ne répond pas.** {answer.get('message') or 'Cause inconnue.'}\n\nAucun autre essai n'est lancé."
    if sent.get('known'):
        return f"**{name} répond** : essai réussi il y a moins de dix minutes, rien n'a été renvoyé."
    return f'**{name} répond** (essai de {max(1, round(time.monotonic() - began))} s).'


def memory(context):
    found = context.memory()
    if found.get('status') != 'ok':
        return f"La mémoire du projet n'est pas lisible : {found.get('message') or 'cause inconnue'}"
    if not found['facts']:
        return None  # ASI1 peut encore chercher dans le dépôt
    lines = []
    for fact in found['facts']:
        text = ' '.join(str(fact['text']).split())
        lines.append('- ' + text)
    return '**Dans la mémoire du projet**\n' + '\n'.join(lines)


_AGENT_BRANCH = re.compile(r'^(claude(?:-desktop|-code)?|codex|agy|antigravity|dsh|asi1|autoclaw|chatgpt|metaai)/')


def _agent(row):
    """Agent qui s'en occupe : label « agent:… », sinon préfixe de la branche de la PR ; None si personne."""
    names = [label.get('name', '') for label in row.get('labels') or []]
    label = next((name[6:] for name in names if name.startswith('agent:')), None)
    branch = _AGENT_BRANCH.match((row.get('head') or {}).get('ref') or '')
    return label or (branch and branch.group(1))


def issues(context):
    repo, rows, pulls, truncated = context.issues()
    free = re.search(r'\b(?:sans|non|pas|aucune?|personne)\b', _fold(context.request)) is not None
    def group(name, rows):
        rows = [row for row in rows if not (free and _agent(row))]
        lines = [f"- [#{row['number']}]({row['html_url']}) {row['title']}" + (f' ({_agent(row)})' if _agent(row) else '') for row in rows[:10]]
        more = [f'- et {len(rows) - 10} autres'] if len(rows) > 10 else []
        name += ' sans agent' if free else ''
        return '\n'.join([f"**{name} : {len(rows)}{' ou plus' if truncated else ''}**", *lines, *more])
    asked = _fold(context.request)
    about_issues, about_pulls = (re.search(pattern, asked) is not None for pattern in (r'\b(?:issues?|tickets?)\b', r'\b(?:prs?|pull requests?)\b'))
    parts = []
    if about_issues or not about_pulls:
        parts.append(group('Issues ouvertes', [row for row in rows if 'pull_request' not in row]))
    if about_pulls or not about_issues:
        parts.append(group('PR ouvertes', pulls))
    return '\n\n'.join([*parts, f"Lu à l'instant sur GitHub ({repo})."])


RUN = {'routes': routes, 'quotas': quotas, 'demandes': requests, 'diagnostic': diagnostic, 'tests': tests,
       'essai': trial, 'memoire': memory, 'issues': issues}


class Context:
    """Accès aux services existants de Reprise, ouverts seulement par l'outil qui en a besoin."""

    def __init__(self, project, request, home, profile):
        self.project, self.request, self.home, self.profile = project, request, home, profile

    links = staticmethod(_links)
    quota = staticmethod(_read_quota)

    def _grant(self):
        import operator_delegate as od
        if not self.profile:
            raise od.Refused('profil_requis', 'Aucune intégration DSH installée : Reprise ne peut pas joindre les routes.')
        return od.grants(od.load_manifest(self.home, self.profile))

    def requests(self):
        import operator_delegate as od
        bridge, _ = od._bridge(self.project['root_path'], self._grant(), None)
        try:
            return bridge.call('reprise_requests', {}).get('requests') or []
        finally:
            od._close(bridge, None)

    def verify(self, level):
        import reprise_verify
        state = reprise_verify.default_state()
        result = reprise_verify.submit(state, self.project['root_path'], {'project': self.project['id'], 'level': level},
                                       harness='operator', harness_source='cli')
        if result.get('status') == 'admitted':
            result = reprise_verify.wait(state, result['request_key'], VERIFY_WAIT)
        return result

    def trial(self, backend):
        """Un envoi au plus. Un essai récent réussi ou en attente est relu ; après un échec, votre nouvelle
        demande en lance un autre, TRIAL_LIMIT fois par période."""
        import operator_delegate as od
        import pilotage
        grant, root = self._grant(), self.project['root_path']
        window = f'essai-{backend}-{int(time.time() // TRIAL_WINDOW)}'
        for attempt in range(1, TRIAL_LIMIT + 1):
            key = f'{window}-{attempt}'
            if od.receipt(root, grant, key).get('status') == 'not_found':
                break
            answer = od.answer(root, grant, key)
            if answer.get('state') != 'failed':
                return {'status': 'ok', 'known': True}, answer
        else:
            return {'status': 'refused', 'message': f"{TRIAL_LIMIT} essais ont déjà échoué ; attendez dix minutes. "
                                                    f"Dernière cause : {answer.get('message') or 'inconnue'}"}, answer
        args = od.route_args({'harness': backend}, TRIAL_QUESTION, key, kind='chat')
        if backend in pilotage.WAIT_BACKENDS:
            args['wait_seconds'] = 120
        result = od.delegate(root, grant, args)
        answer = od.answer(root, grant, key)
        if result.get('status') in pilotage.SENT_STATUSES:
            return {'status': 'ok'}, answer
        return {'status': 'refused', 'message': result.get('reason') or result.get('message') or answer.get('message')}, answer

    def issues(self):
        import project_kanban
        import project_registry
        import reprise_gh
        repo = project_kanban.repo_from_origin(
            project_registry._git_origin(self.project['source_repository'], 'Source repository'))
        read = lambda path: reprise_gh.request('operator', 'GET', path, op='read', repo=repo)[1]
        rows, more_issues = project_kanban._paged(read, f'/repos/{repo}/issues?state=open')
        pulls, more_pulls = project_kanban._paged(read, f'/repos/{repo}/pulls?state=open')
        return repo, rows, pulls, more_issues or more_pulls

    def memory(self):
        import project_recall
        return project_recall.find(ROOT, self.project['id'], self.request)


def run(tool, context):
    """{'status': 'ok', 'text'} ; une cause nommée est une réponse. 'none' : rien trouvé, la question continue vers les modèles."""
    import operator_delegate as od
    import reprise_gh
    import reprise_verify
    try:
        text = RUN[tool](context)
        return {'status': 'ok', 'tool': tool, 'text': text} if text else {'status': 'none', 'tool': tool}
    except od.Refused as refused:
        return {'status': 'ok', 'tool': tool, 'text': refused.message}
    except (reprise_verify.VerifyRefused, reprise_gh.GhError, ValueError, OSError) as error:
        return {'status': 'ok', 'tool': tool, 'text': f"Reprise n'a pas pu répondre : {str(error)[:300]}"}


def main(argv):
    parser = argparse.ArgumentParser(prog='reprise', description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest='command', required=True)
    sub = commands.add_parser('pilotage-tool', help='outil du Pilotage ; demande en JSON {"request"} sur stdin')
    sub.add_argument('--tool', choices=TOOLS, required=True)
    sub.add_argument('--project-id', required=True)
    sub.add_argument('--profile', help="profil Harness dont l'intégration fournit les autorisations")
    sub.add_argument('--home', default=os.environ.get('DSH_HOME') or str(Path.home() / '.dsh'))
    args = parser.parse_args(argv)
    os.umask(0o077)
    import operator_delegate
    from project_registry import ProjectRegistry
    operator_delegate.unwind_on_sigterm()  # bouton Arrêter du chat
    try:
        request = json.load(sys.stdin).get('request')  # jamais en argv : la demande peut contenir un secret
        if not isinstance(request, str) or not request.strip():
            raise ValueError('demande vide')
        with ProjectRegistry(state_directory(ROOT)) as registry:
            project = registry.get(args.project_id)
        if project is None:
            raise ValueError('projet inconnu')
    except (ValueError, AttributeError) as error:
        print(json.dumps({'status': 'refused', 'message': str(error)}, ensure_ascii=False))
        return 2
    print(json.dumps(run(args.tool, Context(project, request, args.home, args.profile)), ensure_ascii=False))
    return 0
