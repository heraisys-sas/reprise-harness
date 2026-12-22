"""#653 lot 1 : enveloppe de verbatim handoff (docs/specs/SUPER-TEAM-WORKFLOW.md §4, §11).

Entre deux étapes, le Lead transmet la demande exacte de l'opérateur, des critères
vérifiables et des références empreintées, plutôt qu'un résumé. La demande
(rang « operator ») et les sorties d'étapes (prior_stage_refs) restent séparées par
rang d'autorité : une sortie de modèle ou de vérifieur n'est jamais promue au rang
d'instruction opérateur.

Masquage G2 (redact=True) : appliqué à toutes les chaînes libres, jamais aux sha256 ;
chaque champ modifié est cité dans redacted_fields. Une liste vide ne prouve pas
l'absence de secret (redact=False, ou format non reconnu). Le sha256 d'un artefact
porte sur ses octets d'origine ; canonical_sha256 porte sur l'enveloppe après masquage.

Stdlib seulement (et secret_patterns), compatible Python 3.9. Les messages d'erreur
citent le champ, jamais sa valeur (elle peut contenir un secret).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat

import secret_patterns

SCHEMA_VERSION = 1
OPERATOR_RANK = 'operator'
AUTHORITY_RANKS = ('model', 'verifier', 'operator')
# Seules étapes dont la sortie peut porter le rang « operator » (spec §8, operator_signoff ;
# choix d'agent, à valider). Le nom est déclaré par l'appelant : ce n'est pas une authentification.
OPERATOR_STAGES = ('operator_signoff',)
WORKSPACE_KINDS = ('git', 'folder', 'external')
_ENVELOPE_KEYS = ('schema_version', 'operator_request_verbatim', 'authority_rank',
                  'acceptance_criteria', 'artifacts', 'prior_stage_refs', 'redacted_fields')
_ARTIFACT_KEYS = ('space', 'path', 'workspace_kind', 'sha256')
_REF_KEYS = ('stage', 'sha256', 'authority_rank')
_SHA256 = re.compile(r'[0-9a-f]{64}')
_DRIVE = re.compile(r'[A-Za-z]:')
_REDACTABLE = re.compile(
    r'operator_request_verbatim|acceptance_criteria\[(0|[1-9][0-9]*)\]'
    r'|(artifacts)\[(0|[1-9][0-9]*)\]\.(space|path)|(prior_stage_refs)\[(0|[1-9][0-9]*)\]\.(stage)')
_CHUNK = 1 << 16


def _text_error(value, field):
    """Erreur d'une chaîne libre obligatoire, ou None."""
    if not isinstance(value, str) or not value.strip():
        return field + ': non-empty string required'
    try:
        value.encode('utf-8')
    except UnicodeEncodeError:
        return field + ': valid Unicode required (no lone surrogate)'
    return None


def _sha_error(value, field):
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        return field + ': 64 lowercase hexadecimal characters required'
    return None


def _path_error(path, kind, field):
    error = _text_error(path, field)
    if error:
        return error
    if '\0' in path:
        return field + ': NUL byte refused'
    if kind == 'external':  # identifiant ou nom d'export, pas un chemin local
        return None
    if '\\' in path or _DRIVE.match(path):
        return field + ': backslash or drive prefix refused'
    if path.startswith(('/', '~')):
        return field + ': relative path required'
    if '..' in path.split('/'):
        return field + ': ".." path component refused'
    return None


def _keys_errors(value, keys, field):
    if not isinstance(value, dict):
        return [field + ': object required']
    errors = [field + ': missing key ' + key for key in keys if key not in value]
    if any(key not in keys for key in value):
        errors.append(field + ': unknown key refused')
    return errors


def _errors(envelope):
    """Toutes les violations du schéma v1 ; ne lève jamais."""
    errors = _keys_errors(envelope, _ENVELOPE_KEYS, 'envelope')
    if not isinstance(envelope, dict):
        return errors
    version = envelope.get('schema_version')
    if type(version) is not int or version != SCHEMA_VERSION:
        errors.append('schema_version: must be the integer 1')
    errors.append(_text_error(envelope.get('operator_request_verbatim'), 'operator_request_verbatim'))
    rank = envelope.get('authority_rank')
    if not isinstance(rank, str) or rank != OPERATOR_RANK:
        errors.append('authority_rank: the operator request must carry rank "operator"')

    lists = {}
    for name in ('acceptance_criteria', 'artifacts', 'prior_stage_refs', 'redacted_fields'):
        value = envelope.get(name)
        if not isinstance(value, list):
            errors.append(name + ': list required')
            value = []
        lists[name] = value

    for index, criterion in enumerate(lists['acceptance_criteria']):
        errors.append(_text_error(criterion, 'acceptance_criteria[%d]' % index))

    for index, artifact in enumerate(lists['artifacts']):
        field = 'artifacts[%d]' % index
        errors += _keys_errors(artifact, _ARTIFACT_KEYS, field)
        if not isinstance(artifact, dict):
            continue
        errors.append(_text_error(artifact.get('space'), field + '.space'))
        kind = artifact.get('workspace_kind')
        if not isinstance(kind, str) or kind not in WORKSPACE_KINDS:
            errors.append(field + '.workspace_kind: must be one of ' + ', '.join(WORKSPACE_KINDS))
            kind = 'git'  # chemin contrôlé avec la règle la plus stricte
        errors.append(_path_error(artifact.get('path'), kind, field + '.path'))
        errors.append(_sha_error(artifact.get('sha256'), field + '.sha256'))

    ranked = {}  # sha256 -> rangs : une même sortie ne porte pas deux autorités
    for index, ref in enumerate(lists['prior_stage_refs']):
        field = 'prior_stage_refs[%d]' % index
        errors += _keys_errors(ref, _REF_KEYS, field)
        if not isinstance(ref, dict):
            continue
        stage, sha, rank = ref.get('stage'), ref.get('sha256'), ref.get('authority_rank')
        errors.append(_text_error(stage, field + '.stage'))
        sha_error = _sha_error(sha, field + '.sha256')
        errors.append(sha_error)
        if not isinstance(rank, str) or rank not in AUTHORITY_RANKS:
            errors.append(field + '.authority_rank: must be one of ' + ', '.join(AUTHORITY_RANKS))
            continue
        if rank == OPERATOR_RANK and (not isinstance(stage, str) or stage not in OPERATOR_STAGES):
            errors.append(field + '.authority_rank: a model or verifier output is never promoted to operator')
        if not sha_error:
            ranked.setdefault(sha, set()).add(rank)
    if any(OPERATOR_RANK in ranks and len(ranks) > 1 for ranks in ranked.values()):
        errors.append('prior_stage_refs: the same sha256 is claimed both as operator and as non-operator')

    errors += _redaction_errors(envelope, lists['redacted_fields'])
    return [error for error in errors if error]


def _redaction_errors(envelope, fields):
    errors = []
    for index, name in enumerate(fields):
        label = 'redacted_fields[%d]' % index
        match = _REDACTABLE.fullmatch(name) if isinstance(name, str) else None
        if not match:
            errors.append(label + ': unknown field name')
            continue
        try:
            if name == 'operator_request_verbatim':
                value = envelope[name]
            elif match.group(1) is not None:
                value = envelope['acceptance_criteria'][int(match.group(1))]
            else:
                container = match.group(2) or match.group(5)
                position = match.group(3) or match.group(6)
                value = envelope[container][int(position)][match.group(4) or match.group(7)]
        except (KeyError, IndexError, TypeError, ValueError):  # ValueError : index démesuré
            errors.append(label + ': cited field does not exist')
            continue
        if not secret_patterns.is_masked(value):
            errors.append(label + ': cited field carries no redaction marker')
    if all(isinstance(name, str) for name in fields) and fields != sorted(set(fields)):
        errors.append('redacted_fields: must be sorted and unique')
    return errors


def _listed(value, name):
    if not isinstance(value, (list, tuple)):
        raise ValueError(name + ': list or tuple required')
    return list(value)


def build_envelope(operator_request_verbatim, *, acceptance_criteria=(), artifacts=(),
                   prior_stage_refs=(), redact=True):
    """Enveloppe v1 validée (nouveaux objets) ; ValueError sinon.

    La demande n'est ni rognée ni réécrite ; seul le masquage peut la modifier,
    et il est alors signalé dans redacted_fields."""
    if type(redact) is not bool:
        raise ValueError('redact: boolean required')
    envelope = {
        'schema_version': SCHEMA_VERSION,
        'operator_request_verbatim': operator_request_verbatim,
        'authority_rank': OPERATOR_RANK,
        'acceptance_criteria': _listed(acceptance_criteria, 'acceptance_criteria'),
        'artifacts': [dict(item) if isinstance(item, dict) else item
                      for item in _listed(artifacts, 'artifacts')],
        'prior_stage_refs': [dict(item) if isinstance(item, dict) else item
                             for item in _listed(prior_stage_refs, 'prior_stage_refs')],
        'redacted_fields': [],
    }
    errors = _errors(envelope)  # valeurs d'origine, avant tout masquage
    if errors:
        raise ValueError('; '.join(errors))
    if not redact:
        return envelope

    changed = []

    def mask(container, key, field):
        value = container[key]
        masked = secret_patterns.redact(value)
        if masked != value:
            container[key] = masked
            changed.append(field)

    mask(envelope, 'operator_request_verbatim', 'operator_request_verbatim')
    for index in range(len(envelope['acceptance_criteria'])):
        mask(envelope['acceptance_criteria'], index, 'acceptance_criteria[%d]' % index)
    for index, artifact in enumerate(envelope['artifacts']):
        for key in ('space', 'path'):
            mask(artifact, key, 'artifacts[%d].%s' % (index, key))
    for index, ref in enumerate(envelope['prior_stage_refs']):
        mask(ref, 'stage', 'prior_stage_refs[%d].stage' % index)
    envelope['redacted_fields'] = sorted(changed)
    return envelope


def _secret_errors(envelope):
    """Refuse tout motif de secret connu encore présent dans une enveloppe vérifiée (G2)."""
    errors = []
    targets = [('operator_request_verbatim', envelope.get('operator_request_verbatim'))]
    for index, item in enumerate(envelope.get('acceptance_criteria') or ()):
        targets.append(('acceptance_criteria[%d]' % index, item))
    for index, artifact in enumerate(envelope.get('artifacts') or ()):
        if isinstance(artifact, dict):
            targets.append(('artifacts[%d].space' % index, artifact.get('space')))
            targets.append(('artifacts[%d].path' % index, artifact.get('path')))
    for index, ref in enumerate(envelope.get('prior_stage_refs') or ()):
        if isinstance(ref, dict):
            targets.append(('prior_stage_refs[%d].stage' % index, ref.get('stage')))
    for field, value in targets:
        if isinstance(value, str) and secret_patterns.scan(value):
            errors.append(field + ': unmasked secret detected')
    return errors


def verify_envelope(envelope, *, check_secrets=True):
    """(ok, errors) : schéma strict, séparation d'autorité, cohérence du masquage. Ne lève jamais."""
    errors = _errors(envelope)
    if not errors and check_secrets:
        errors = _secret_errors(envelope)
    return (not errors, errors)


def canonical_sha256(envelope):
    """SHA-256 du JSON compact à clés triées (UTF-8), indépendant de l'ordre d'insertion."""
    data = json.dumps(envelope, sort_keys=True, separators=(',', ':'), ensure_ascii=False, allow_nan=False)
    return hashlib.sha256(data.encode('utf-8')).hexdigest()


def hash_file(path):
    """SHA-256 en flux d'un fichier régulier ; lien symbolique et fichier spécial refusés.

    Seul le dernier composant est contrôlé : un répertoire parent peut être un lien
    (/var sur macOS). Le confinement sous un espace de travail reste à l'appelant."""
    before = os.lstat(path)
    if not stat.S_ISREG(before.st_mode):
        raise ValueError('hash_file: regular file required (symbolic links refused)')
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    try:
        descriptor = os.open(path, flags)
    except OSError as error:
        if os.path.islink(path):
            raise ValueError('hash_file: symbolic link refused') from error
        raise
    with os.fdopen(descriptor, 'rb') as source:
        opened = os.fstat(source.fileno())
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise ValueError('hash_file: file replaced while opening')
        digest = hashlib.sha256()
        for chunk in iter(lambda: source.read(_CHUNK), b''):
            digest.update(chunk)
    return digest.hexdigest()
