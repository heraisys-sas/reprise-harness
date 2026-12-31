"""#653 lot 3 (Lot C) : adaptateurs de « Ship » — export_archive et operator_signoff.

Réutilise super_team_model.manifest_folder (refus symlinks/fichiers spéciaux + SHA-256),
handoff_envelope (canonical_sha256, hash_file, OPERATOR_STAGES) et secret_patterns
(masquage G2). Aucun écrasement silencieux, aucune approbation implicite (G3).

Compatible Python 3.9, stdlib uniquement hors modules Reprise cités.
"""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile
import zipfile

import handoff_envelope
import secret_patterns
import super_team_model

SCHEMA_VERSION = 1
_SHA256 = re.compile(r'[0-9a-f]{64}')
_ZIP_DATE = (1980, 1, 1, 0, 0, 0)
_READONLY_ZIP_ATTR = (stat.S_IFREG | 0o444) << 16
_CHUNK = 1 << 16


def _non_empty_str(value, field):
    if not isinstance(value, str) or not value.strip() or '\0' in value:
        raise ValueError(field + ': non-empty string required')
    return value


def _require_sha256(value, field):
    if not isinstance(value, str) or not _SHA256.fullmatch(value):
        raise ValueError(field + ': 64 lowercase hexadecimal characters required')
    return value


def _seal(record, key):
    body = {name: val for name, val in record.items() if name != key}
    sealed = dict(body)
    sealed[key] = handoff_envelope.canonical_sha256(body)
    return sealed


def _redact_obj(value):
    """Masque G2 récursif sur les chaînes libres (laisse les nombres/bools/None intacts)."""
    if isinstance(value, str):
        masked = secret_patterns.redact(value)
        return masked, 1 if masked != value else 0
    if isinstance(value, dict):
        out = {}
        count = 0
        for key, item in value.items():
            clean_key, k_red = _redact_obj(str(key))
            clean_val, v_red = _redact_obj(item)
            out[clean_key] = clean_val
            count += k_red + v_red
        return out, count
    if isinstance(value, (list, tuple)):
        out = []
        count = 0
        for item in value:
            clean_item, c_red = _redact_obj(item)
            out.append(clean_item)
            count += c_red
        return out, count
    return value, 0


def _read_regular_bytes(path, expected_sha256, expected_size):
    before = os.lstat(path)
    if not stat.S_ISREG(before.st_mode):
        raise ValueError('export_archive: regular file required (symbolic links refused)')
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC
    fd = os.open(path, flags)
    digest = hashlib.sha256()
    chunks = []
    total = 0
    with os.fdopen(fd, 'rb') as handle:
        opened = os.fstat(handle.fileno())
        if not stat.S_ISREG(opened.st_mode) or (opened.st_dev, opened.st_ino) != (before.st_dev, before.st_ino):
            raise ValueError('export_archive: file replaced while reading')
        for chunk in iter(lambda: handle.read(_CHUNK), b''):
            digest.update(chunk)
            chunks.append(chunk)
            total += len(chunk)
    if total != expected_size or digest.hexdigest() != expected_sha256:
        raise ValueError('export_archive: file changed during export')
    return b''.join(chunks)


def build_export_archive(source_dir, output_zip, *, verdicts=(), metadata=None):
    """Emballe source_dir + manifest.json (livrables & verdicts) en archive ZIP en lecture seule."""
    source_path = Path(os.fspath(source_dir))
    output_path = Path(os.fspath(output_zip))

    # Refuse les liens symboliques à la source (via manifest_folder) et à la cible.
    manifest = super_team_model.manifest_folder(source_path)
    source_real = source_path.resolve()
    parent_real = output_path.parent.resolve()
    if output_path.is_symlink() or output_path.exists():
        raise FileExistsError('export_archive: refusing to overwrite existing output')
    if parent_real == source_real or source_real in parent_real.parents:
        raise ValueError('export_archive: output archive must be outside source_dir')
    if not isinstance(verdicts, (list, tuple)):
        raise ValueError('verdicts: list or tuple required')
    if metadata is not None and not isinstance(metadata, dict):
        raise ValueError('metadata: object required')

    clean_verdicts = []
    redacted_count = 0
    for index, verdict in enumerate(verdicts):
        if not isinstance(verdict, dict):
            raise ValueError('verdicts[%d]: object required' % index)
        masked_v, v_red = _redact_obj(verdict)
        clean_verdicts.append(masked_v)
        redacted_count += v_red

    clean_metadata, m_red = _redact_obj(metadata or {})
    redacted_count += m_red

    manifest_body = {
        'schema_version': SCHEMA_VERSION,
        'adapter': 'export_archive',
        'folder_sha256': manifest['folder_sha256'],
        'files': manifest['files'],
        'verdicts': clean_verdicts,
        'metadata': clean_metadata,
        'redacted_count': redacted_count,
    }
    sealed_manifest = _seal(manifest_body, 'manifest_sha256')
    manifest_bytes = (json.dumps(sealed_manifest, sort_keys=True, indent=2, ensure_ascii=False,
                                 allow_nan=False) + '\n').encode('utf-8')

    output_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_name = None
    try:
        fd, tmp_name = tempfile.mkstemp(prefix='.ship-', suffix='.zip', dir=str(parent_real))
        os.close(fd)
        with zipfile.ZipFile(tmp_name, mode='w', compression=zipfile.ZIP_DEFLATED) as zf:
            for item in manifest['files']:
                rel = item['path']
                if rel.startswith('/') or '..' in rel.split('/'):
                    raise ValueError('export_archive: unsafe archive member path refused')
                data = _read_regular_bytes(source_path / rel, item['sha256'], item['size'])
                info = zipfile.ZipInfo(filename='artifacts/' + rel, date_time=_ZIP_DATE)
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = _READONLY_ZIP_ATTR
                zf.writestr(info, data)
            m_info = zipfile.ZipInfo(filename='manifest.json', date_time=_ZIP_DATE)
            m_info.compress_type = zipfile.ZIP_DEFLATED
            m_info.external_attr = _READONLY_ZIP_ATTR
            zf.writestr(m_info, manifest_bytes)
        os.chmod(tmp_name, 0o444)
        # Lien atomique sans écrasement silencieux (fail-closed contre la course TOCTOU).
        os.link(tmp_name, str(output_path))
        os.unlink(tmp_name)
        tmp_name = None
    finally:
        if tmp_name is not None:
            try:
                os.unlink(tmp_name)
            except OSError:
                pass

    archive_sha = handoff_envelope.hash_file(output_path)
    return {
        'schema_version': SCHEMA_VERSION,
        'adapter': 'export_archive',
        'archive_path': str(output_path),
        'archive_sha256': archive_sha,
        'manifest_sha256': sealed_manifest['manifest_sha256'],
        'folder_sha256': manifest['folder_sha256'],
        'file_count': len(manifest['files']),
        'verdict_count': len(clean_verdicts),
        'redacted_count': redacted_count,
        'read_only': True,
    }


def create_signoff_request(target_sha256, *, scope, action, deliverables=(),
                           verdict_sha256s=(), requested_by='lead',
                           external_or_irreversible=True):
    """Prépare une demande d'operator_signoff liée au SHA-256 cible (G3)."""
    target_sha = _require_sha256(target_sha256, 'target_sha256')
    scope_clean, r1 = _redact_obj(_non_empty_str(scope, 'scope'))
    action_clean, r2 = _redact_obj(_non_empty_str(action, 'action'))
    req_by_clean, r3 = _redact_obj(_non_empty_str(requested_by, 'requested_by'))
    if type(external_or_irreversible) is not bool:
        raise ValueError('external_or_irreversible: boolean required')
    if not isinstance(deliverables, (list, tuple)):
        raise ValueError('deliverables: list or tuple required')
    if not isinstance(verdict_sha256s, (list, tuple, set, frozenset)):
        raise ValueError('verdict_sha256s: collection of sha256 strings required')

    clean_deliverables = []
    redacted_count = r1 + r2 + r3
    for index, item in enumerate(deliverables):
        text, c_red = _redact_obj(_non_empty_str(item, 'deliverables[%d]' % index))
        clean_deliverables.append(text)
        redacted_count += c_red

    clean_verdicts = sorted({
        _require_sha256(sha, 'verdict_sha256s') for sha in verdict_sha256s
    })

    request = {
        'schema_version': SCHEMA_VERSION,
        'adapter': 'operator_signoff',
        'stage': handoff_envelope.OPERATOR_STAGES[0],
        'status': 'awaiting_operator_signoff',
        'target_sha256': target_sha,
        'scope': scope_clean,
        'action': action_clean,
        'requested_by': req_by_clean,
        'deliverables': clean_deliverables,
        'verdict_sha256s': clean_verdicts,
        'external_or_irreversible': external_or_irreversible,
        'redacted_count': redacted_count,
    }
    return _seal(request, 'request_sha256')


def validate_signoff_request(request):
    """Valide la forme complète et le scellement d'une demande operator_signoff."""
    if not isinstance(request, dict) or request.get('adapter') != 'operator_signoff':
        raise ValueError('request: valid operator_signoff request required')
    if type(request.get('schema_version')) is not int or request.get('schema_version') != SCHEMA_VERSION:
        raise ValueError('request.schema_version: must be 1')
    if request.get('stage') not in handoff_envelope.OPERATOR_STAGES:
        raise ValueError('request.stage: must be an operator stage')
    _require_sha256(request.get('target_sha256'), 'request.target_sha256')
    _non_empty_str(request.get('scope'), 'request.scope')
    _non_empty_str(request.get('action'), 'request.action')
    redacted_count = request.get('redacted_count', 0)
    if type(redacted_count) is not int or redacted_count < 0:
        raise ValueError('request.redacted_count: non-negative integer required')
    expected_req_sha = _require_sha256(request.get('request_sha256'), 'request.request_sha256')
    recomputed = _seal(request, 'request_sha256')['request_sha256']
    if recomputed != expected_req_sha:
        raise ValueError('request: request_sha256 mismatch')
    return expected_req_sha


def record_operator_signoff(request, *, decision, actor, authority_rank,
                            reason=None, signed_at=None):
    """Enregistre une décision humaine explicite (seul rang « operator » admis, G3)."""
    expected_req_sha = validate_signoff_request(request)
    if authority_rank != 'operator':
        raise PermissionError('operator_signoff: authority_rank "operator" required')
    if not isinstance(decision, str) or decision not in ('approved', 'rejected'):
        raise ValueError('decision: must be "approved" or "rejected"')

    actor_clean, r_actor = _redact_obj(_non_empty_str(actor, 'actor'))
    redacted_count = r_actor + request.get('redacted_count', 0)
    reason_clean = None
    if reason is not None:
        reason_clean, r_reason = _redact_obj(_non_empty_str(reason, 'reason'))
        redacted_count += r_reason
    if signed_at is None:
        signed_at = datetime.now(timezone.utc).isoformat(timespec='seconds').replace('+00:00', 'Z')
    else:
        signed_at = _non_empty_str(signed_at, 'signed_at')

    stage = handoff_envelope.OPERATOR_STAGES[0]
    record = {
        'schema_version': SCHEMA_VERSION,
        'adapter': 'operator_signoff',
        'stage': stage,
        'request_sha256': expected_req_sha,
        'target_sha256': request['target_sha256'],
        'scope': request['scope'],
        'action': request['action'],
        'decision': decision,
        'approved': decision == 'approved',
        'actor': actor_clean,
        'authority_rank': 'operator',
        'reason': reason_clean,
        'signed_at': signed_at,
        'prior_stage_ref': {
            'stage': stage,
            'sha256': expected_req_sha,
            'authority_rank': 'operator',
        },
        'redacted_count': redacted_count,
    }
    return _seal(record, 'signoff_sha256')


def verify_operator_signoff(record, *, expected_target_sha256):
    """(ok, errors) : vérifie l'intégrité, le rang operator et le SHA-256 cible. Ne lève jamais."""
    errors = []
    if not isinstance(expected_target_sha256, str) or not _SHA256.fullmatch(expected_target_sha256):
        return (False, ['expected_target_sha256: 64 lowercase hexadecimal characters required'])
    if not isinstance(record, dict):
        return (False, ['record: object required'])
    if type(record.get('schema_version')) is not int or record.get('schema_version') != SCHEMA_VERSION:
        errors.append('schema_version: must be 1')
    if record.get('adapter') != 'operator_signoff':
        errors.append('adapter: must be operator_signoff')
    if record.get('stage') not in handoff_envelope.OPERATOR_STAGES:
        errors.append('stage: must be an operator stage')
    if record.get('authority_rank') != 'operator':
        errors.append('authority_rank: must be operator')
    if record.get('decision') != 'approved' or record.get('approved') is not True:
        errors.append('decision: explicit approval required')
    if not isinstance(record.get('actor'), str) or not record['actor'].strip():
        errors.append('actor: non-empty string required')
    if record.get('target_sha256') != expected_target_sha256:
        errors.append('target_sha256: does not match expected_target_sha256')
    ref = record.get('prior_stage_ref')
    if (not isinstance(ref, dict)
            or ref.get('stage') not in handoff_envelope.OPERATOR_STAGES
            or ref.get('authority_rank') != 'operator'
            or ref.get('sha256') != record.get('request_sha256')):
        errors.append('prior_stage_ref: invalid operator reference')
    recorded_sha = record.get('signoff_sha256')
    if not isinstance(recorded_sha, str) or not _SHA256.fullmatch(recorded_sha):
        errors.append('signoff_sha256: missing or invalid')
    else:
        try:
            recomputed = _seal(record, 'signoff_sha256')['signoff_sha256']
        except (TypeError, ValueError):
            errors.append('signoff_sha256: unable to canonicalize record')
        else:
            if recomputed != recorded_sha:
                errors.append('signoff_sha256: integrity mismatch')
    return (not errors, errors)
