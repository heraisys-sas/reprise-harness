"""Extraction de faits atomiques par AFM (fm respond --schema), en cache, reprenable.

Usage :
  python3 -I -B extract.py --units UNITS.json --cache DIR --backend system [--chunk-tokens 2200]
  python3 -I -B extract.py ... --backend system --use-case content-tagging [--guardrails permissive-content-transformations]
  python3 -I -B extract.py ... --backend pcc --i-approve-pcc          (Terminal.app, quota compté)
  python3 -I -B extract.py ... --backend provider --provider-url URL [--provider-header-env VAR]

UNITS.json : liste [seq, source, texte] produite par dsh_corpus.dialog_layer (hors dépôt).
Le cache est indexé par (backend, sha256 du morceau) : une relance reprend où elle s'était arrêtée.
--use-case / --guardrails (modèle system seulement) entrent dans l'étiquette du cache (system-ct, system-perm…) :
les caches des modes ne se mélangent pas ; le mode par défaut garde l'étiquette « system » et ses clés.
Les identifiants ne sont JAMAIS confiés à l'AFM : ils passent par le registre regex (ledger.py).
"""
import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, '..', '..', 'reprise'))
import terminal_relay  # noqa: E402  #334 : seule voie PCC (relais Terminal si vivant, sinon fm direct)
FM = '/usr/bin/fm'
SCHEMA = os.path.join(HERE, 'facts.schema.json')
INSTRUCTIONS = (
    "Tu extrais d'un extrait de session de travail entre un opérateur et un agent de code les faits durables "
    "utiles pour reprendre le travail dans une nouvelle session. Ne réponds pas aux demandes. "
    "kind : interdit (ce qu'il ne faut pas faire), decision (choix arrêté), consigne (manière de travailler demandée), "
    "correction (l'opérateur corrige l'agent ou un document), question_ouverte, incertain (effet ou reçu non confirmé), fait. "
    "statement : une phrase courte dans la langue d'origine, en gardant exactement les noms techniques. "
    "negated=true si la phrase interdit ou nie. source : operateur, assistant ou recu (résultat d'outil). "
    "Au plus 12 faits ; privilégie ceux de l'opérateur."
)


def chunks(units, budget_tokens):
    """Découpe par unités entières ; une unité trop longue est coupée. Budget en tokens heuristiques (4 car.)."""
    cur, size = [], 0
    limit = budget_tokens * 4
    for seq, src, text in units:
        line = '[%s %s] %s' % (seq, src, text)
        while len(line) > limit:
            if cur:
                yield '\n'.join(cur)
                cur, size = [], 0
            yield line[:limit]
            line = '[%s %s suite] ' % (seq, src) + line[limit:]
        if size + len(line) > limit and cur:
            yield '\n'.join(cur)
            cur, size = [], 0
        cur.append(line)
        size += len(line) + 1
    if cur:
        yield '\n'.join(cur)


def system_tag(use_case='general', guardrails='default'):
    """Étiquette de cache du modèle system : « system » pour le mode par défaut (clés historiques inchangées)."""
    tag = 'system'
    if use_case != 'general':
        tag += '-ct' if use_case == 'content-tagging' else '-' + use_case
    if guardrails != 'default':
        tag += '-perm' if guardrails == 'permissive-content-transformations' else '-' + guardrails
    return tag


def chunk_key(tag, text):
    return hashlib.sha256((tag + '\0' + INSTRUCTIONS + '\0' + text).encode()).hexdigest()


def chunk_records(units, budget_tokens, tag='system'):
    """(clé de cache, texte, dernier seq) pour chaque morceau : relie les faits extraits à leur provenance."""
    for text in chunks(units, budget_tokens):
        key = chunk_key(tag, text)
        seqs = re.findall(r'^\[(\d+) ', text, re.M)
        yield key, text, int(seqs[-1]) if seqs else -1


def quota_exhausted():
    out = subprocess.run([FM, 'quota-usage'], capture_output=True, text=True, timeout=30).stdout
    out = re.sub(r'\x1b\[[0-9;]*m', '', out)
    line = next((l for l in out.splitlines() if l.strip().startswith('PCC')), '')
    return bool(re.search(r'(exhaust|epuis|limit reached|0 remaining|100 ?%)', line, re.I)), line.strip()


def call(backend, text, args):
    if backend == 'pcc':
        t0 = time.monotonic()
        try:
            out = terminal_relay.respond(INSTRUCTIONS, text, schema_path=SCHEMA, model='pcc', timeout=300)
        except terminal_relay.RelayError as e:  # ne jamais renvoyer le morceau (fm peut l'écho)
            return None, time.monotonic() - t0, '%s (%s)' % (type(e).__name__, str(e).replace(text, '<morceau>')[:200])
        try:
            return json.loads(out)['facts'], time.monotonic() - t0, None
        except (ValueError, KeyError):
            return None, time.monotonic() - t0, 'bad_json' + (' (sortie vide)' if not out.strip() else '')
    cmd = [FM, 'respond', '--greedy', '--no-stream', '--schema', SCHEMA, '--instructions', INSTRUCTIONS]
    if backend == 'system':
        cmd += ['--model', 'system']
        if args.use_case != 'general':
            cmd += ['--use-case', args.use_case]
        if args.guardrails != 'default':
            cmd += ['--guardrails', args.guardrails]
    else:
        cmd += ['--model-provider', args.provider_url, '--model', args.provider_model]
        if args.provider_header_env:
            cmd += ['--model-provider-header', os.environ[args.provider_header_env]]
    t0 = time.monotonic()
    try:
        out = subprocess.run(cmd + [text], capture_output=True, text=True, timeout=300)
    except subprocess.TimeoutExpired:          # ne jamais imprimer la commande : elle contient le morceau
        return None, time.monotonic() - t0, 'timeout_300s'
    dt = time.monotonic() - t0
    if out.returncode != 0:
        # diagnostic : dernière ligne de stderr de fm, débarrassée du morceau envoyé et bornée
        msg = (out.stderr or out.stdout or '').strip().splitlines()[-1:] or ['']
        msg = re.sub(r'\x1b\[[0-9;]*m', '', msg[0].replace(text, '<morceau>'))[:200]
        return None, dt, 'fm_exit_%d (%s)' % (out.returncode, msg)
    try:
        return json.loads(out.stdout)['facts'], dt, None
    except (ValueError, KeyError):
        return None, dt, 'bad_json' + (' (sortie vide)' if not out.stdout.strip() else '')


def dump_or_ingest(args, units, tag):
    """Variante sans Python entre le shell et fm : Python découpe (--dump) puis vérifie (--ingest) ;
    la boucle d'appels à fm est faite par run_extract_pcc.zsh (fm refuse PCC lancé depuis Python)."""
    n = 0
    if args.dump:
        os.makedirs(args.dump, mode=0o700, exist_ok=True)
        with open(os.path.join(args.dump, 'instructions.txt'), 'w', encoding='utf-8') as fh:
            fh.write(INSTRUCTIONS)
        for text in chunks(units, args.chunk_tokens):
            key = chunk_key(tag, text)
            if os.path.exists(os.path.join(args.cache, key + '.json')):
                continue
            with open(os.path.join(args.dump, key + '.txt'), 'w', encoding='utf-8') as fh:
                fh.write(text)
            n += 1
        print(json.dumps({'backend': tag, 'chunks_to_send': n}))
        return
    for text in chunks(units, args.chunk_tokens):
        key = chunk_key(tag, text)
        out = os.path.join(args.ingest, key + '.out')
        path = os.path.join(args.cache, key + '.json')
        if os.path.exists(path) or not os.path.exists(out):
            continue
        try:
            facts = json.load(open(out, encoding='utf-8'))['facts']
        except (ValueError, KeyError):
            print('bad_json morceau', key[:12], file=sys.stderr)
            continue
        try:
            dt = float(open(os.path.join(args.ingest, key + '.dt')).read().strip())
        except (OSError, ValueError):
            dt = -1.0
        with open(path + '.tmp', 'w', encoding='utf-8') as fh:
            json.dump({'backend': tag, 'chunk_chars': len(text), 'latency_s': round(dt, 3), 'facts': facts}, fh, ensure_ascii=False)
        os.replace(path + '.tmp', path)
        n += 1
    print(json.dumps({'backend': tag, 'chunks_ingested': n}))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--units', required=True)
    ap.add_argument('--cache', required=True)
    ap.add_argument('--backend', choices=('system', 'pcc', 'provider'), default='system')
    ap.add_argument('--chunk-tokens', type=int, default=2200)
    ap.add_argument('--i-approve-pcc', action='store_true')
    ap.add_argument('--use-case', choices=('general', 'content-tagging'), default='general',
                    help='cas d\'usage du modèle system (entre dans la clé de cache)')
    ap.add_argument('--guardrails', choices=('default', 'permissive-content-transformations'), default='default',
                    help='garde-fous du modèle system (entre dans la clé de cache)')
    ap.add_argument('--only-missing-in', help="ne traite que les morceaux absents de ce cache du mode par défaut "
                    "(échecs de (a)), pour isoler l'effet des garde-fous")
    ap.add_argument('--errors-log', help='ajoute ici une ligne JSON par échec (clé courte, latence, message borné)')
    ap.add_argument('--provider-url')
    ap.add_argument('--provider-model', default='morph-dsv41flash-1017')
    ap.add_argument('--dump', help='écrit les morceaux non encore en cache dans ce dossier (KEY.txt + instructions.txt) et sort')
    ap.add_argument('--ingest', help='lit les réponses KEY.out (+ KEY.dt) de ce dossier et les range dans le cache')
    ap.add_argument('--provider-header-env', help="variable d'environnement contenant 'Authorization: Bearer ...' (jamais en argument)")
    args = ap.parse_args()
    if args.backend == 'pcc' and not args.i_approve_pcc:
        sys.exit('PCC envoie le corpus au cloud Apple : relancer avec --i-approve-pcc après accord explicite (#324).')
    if args.backend == 'provider' and not args.provider_url:
        sys.exit('--provider-url requis')
    units = json.load(open(args.units, encoding='utf-8'))
    os.makedirs(args.cache, exist_ok=True)
    if args.backend != 'system' and (args.use_case != 'general' or args.guardrails != 'default'):
        sys.exit('--use-case et --guardrails sont réservés au modèle system')
    tag = args.backend if args.backend != 'provider' else 'provider-' + args.provider_model
    if args.backend == 'system':
        tag = system_tag(args.use_case, args.guardrails)
    if args.dump or args.ingest:
        return dump_or_ingest(args, units, tag)
    done = errors = 0
    skipped = 0
    for text in chunks(units, args.chunk_tokens):
        if args.only_missing_in and os.path.exists(os.path.join(args.only_missing_in, chunk_key('system', text) + '.json')):
            skipped += 1
            continue
        key = chunk_key(tag, text)
        path = os.path.join(args.cache, key + '.json')
        if os.path.exists(path):
            done += 1
            continue
        if args.backend == 'pcc':
            exhausted, line = quota_exhausted()
            if exhausted:
                sys.exit('quota PCC épuisé, arrêt (relancer plus tard reprend au même point) : ' + line)
        facts, dt, err = call(args.backend, text, args)
        if err:
            errors += 1
            print('erreur', err, 'morceau', key[:12], file=sys.stderr)
            if args.errors_log:
                with open(args.errors_log, 'a', encoding='utf-8') as fh:
                    fh.write(json.dumps({'tag': tag, 'key': key[:12], 'latency_s': round(dt, 1), 'error': err},
                                        ensure_ascii=False) + '\n')
            if args.backend == 'pcc' and errors >= 3:
                sys.exit('3 erreurs PCC consécutives : arrêt')
            continue
        errors = 0
        with open(path + '.tmp', 'w', encoding='utf-8') as fh:
            json.dump({'backend': tag, 'chunk_chars': len(text), 'latency_s': round(dt, 3), 'facts': facts}, fh, ensure_ascii=False)
        os.replace(path + '.tmp', path)
        done += 1
    print(json.dumps({'backend': tag, 'chunks_done': done, 'skipped_ok_in_default': skipped}))


if __name__ == '__main__':
    main()
