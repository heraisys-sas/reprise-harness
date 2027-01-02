# -*- coding: utf-8 -*-
"""Paquet de revue Meta AI (#318) : inbox/<task_id>/ construit depuis un commit.

Reprise ne copie jamais la copie de travail : le contenu vient de
`git archive <commit> -- <chemins>` lancé dans le project_root du pont (fichiers
suivis seulement). Refus avant toute écriture : commit inconnu, chemin absolu
ou contenant « .. », lien symbolique, fichier non régulier, binaire, secret
(motifs de reprise_issue_save), total > 2 Mio.

Le paquet est préparé dans <bridge_root>/.bundle-staging/ (hors de la vue de
Meta AI), puis renommé en une fois en inbox/<task_id>/ : le dispatcher ne voit
jamais un paquet partiel. inbox/<task_id>/MANIFEST.txt porte le commit puis une
ligne « sha256 chemin » par fichier (tri par chemin) ; l'empreinte globale du
paquet (bundle_sha256) est le sha256 des octets de MANIFEST.txt.

Convention du dépôt : compatible Python 3.9, zéro dépendance.
"""
import hashlib
import io
import json
import os
import re
import shutil
import stat
import subprocess
import tarfile
import uuid
from pathlib import Path

MAX_PATHS = 60
MAX_FILES = 500
MAX_BYTES = 2 * 1024 * 1024
RECOMMENDED_MAX_BYTES = 120 * 1024
MAX_IMAGES = 10
MAX_IMAGE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_IMAGE_BYTES = 20 * 1024 * 1024
IMAGES_DIR = 'images'
IMAGE_EXT_MIME = {
    '.png': 'image/png',
    '.jpg': 'image/jpeg',
    '.jpeg': 'image/jpeg',
    '.webp': 'image/webp',
}
MANIFEST = 'MANIFEST.txt'
STAGING = '.bundle-staging'
GIT_TIMEOUT = 60
# Même durcissement que reprise_issue_take.GIT_SAFE (#299) ; module non importé
# ici pour ne pas dépendre de reprise_gh/perimetre_guard au moment du dispatch.
GIT_SAFE = ('-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null')
_COMMIT_RE = re.compile(r'^(?:[0-9a-f]{40}|[0-9a-f]{64})$')
_CONTROL_RE = re.compile(r'[\x00-\x1f\x7f]')
_TASK_ID_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$')
_SAFE_IMG_STEM_RE = re.compile(r'[^A-Za-z0-9._-]+')


class BundleRefused(ValueError):
    """Refus typé du paquet ; le message nomme la cause, jamais le contenu."""

    def __init__(self, reason):
        super().__init__('Paquet Meta AI refusé : ' + reason)
        self.reason = reason


def _check_path(path):
    if not isinstance(path, str) or not path or len(path) > 1024:
        raise BundleRefused('chemin vide ou trop long')
    if _CONTROL_RE.search(path):
        raise BundleRefused('caractère de contrôle dans un chemin')
    if path.startswith('/') or path.startswith('\\') or re.match(r'^[A-Za-z]:', path):
        raise BundleRefused('chemin absolu interdit : %s' % path)
    parts = path.rstrip('/').split('/')
    if '..' in parts:
        raise BundleRefused('chemin contenant « .. » interdit : %s' % path)
    if any(part in ('', '.') for part in parts):
        raise BundleRefused('chemin non normalisé : %s' % path)
    return path.rstrip('/')


def validate_spec(spec):
    """(commit, chemins) d'un argument bundle={commit, paths} ; BundleRefused sinon."""
    if not isinstance(spec, dict) or set(spec) - {'commit', 'paths'}:
        raise BundleRefused('bundle attend exactement {commit, paths}')
    commit, paths = spec.get('commit'), spec.get('paths')
    if not isinstance(commit, str) or not _COMMIT_RE.match(commit):
        raise BundleRefused('commit : sha hexadécimal complet attendu')
    if not isinstance(paths, list) or not paths or len(paths) > MAX_PATHS:
        raise BundleRefused('paths : 1 à %d chemins relatifs' % MAX_PATHS)
    clean = []
    for path in paths:
        path = _check_path(path)
        if path not in clean:
            clean.append(path)
    return commit, clean


def _git(root, args, binary=False):
    env = dict(os.environ)
    env.update({'GIT_CONFIG_NOSYSTEM': '1', 'GIT_TERMINAL_PROMPT': '0',
                'GIT_LITERAL_PATHSPECS': '1', 'LC_ALL': 'C'})
    for key in ('GIT_DIR', 'GIT_WORK_TREE', 'GIT_INDEX_FILE', 'GIT_OBJECT_DIRECTORY'):
        env.pop(key, None)
    done = subprocess.run(('git',) + GIT_SAFE + tuple(args), cwd=str(root), env=env,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, timeout=GIT_TIMEOUT)
    return done.returncode, done.stdout if binary else done.stdout.decode('utf-8', 'replace')


def _secret_scanner():
    import reprise_issue_save  # lecture seule : motifs SECRET_PATTERNS partagés
    return reprise_issue_save.scan_line, reprise_issue_save.sensitive_name


def validate_image_bytes(name, raw):
    """Vérifie extension, taille et octets magiques d'une image PNG/JPEG/WebP (#319)."""
    ext = os.path.splitext(name or '')[1].lower()
    mime = IMAGE_EXT_MIME.get(ext)
    if mime is None:
        raise BundleRefused('extension image non supportée (png/jpg/jpeg/webp) : %s' % name)
    if not isinstance(raw, (bytes, bytearray)) or len(raw) == 0:
        raise BundleRefused('image vide refusée : %s' % name)
    if len(raw) > MAX_IMAGE_BYTES:
        raise BundleRefused('image supérieure à 10 Mio : %s' % name)
    if ext == '.png':
        ok = len(raw) >= 24 and raw[:8] == b'\x89PNG\r\n\x1a\n' and raw[12:16] == b'IHDR'
    elif ext in ('.jpg', '.jpeg'):
        ok = len(raw) >= 4 and raw[:3] == b'\xff\xd8\xff'
    else:
        ok = len(raw) >= 12 and raw[:4] == b'RIFF' and raw[8:12] == b'WEBP'
    if not ok:
        raise BundleRefused('signature binaire d\'image invalide : %s' % name)
    return mime


def _read_regular_image(path, max_bytes=MAX_IMAGE_BYTES):
    flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)
    fd = os.open(str(path), flags)
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise BundleRefused('image non régulière refusée : %s' % path.name)
        if st.st_size <= 0 or st.st_size > max_bytes:
            raise BundleRefused('taille d\'image hors limite (1..10 Mio) : %s' % path.name)
        chunks = []
        remaining = max_bytes + 1
        while remaining:
            chunk = os.read(fd, min(65536, remaining))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        if remaining == 0:
            raise BundleRefused('image supérieure à 10 Mio : %s' % path.name)
        return b''.join(chunks)
    finally:
        os.close(fd)


def validate_image_paths(project_root, names):
    """Valide une liste de chemins d'image sous project_root (#319) et renvoie les chemins résolus."""
    if not isinstance(names, list) or not names or len(names) > MAX_IMAGES:
        raise BundleRefused('images : liste de 1 à %d chemins requise' % MAX_IMAGES)
    root = Path(project_root).resolve(strict=True)
    _, sensitive = _secret_scanner()
    resolved = []
    total = 0
    for item in names:
        if not isinstance(item, str) or not item or len(item) > 1024 or _CONTROL_RE.search(item):
            raise BundleRefused('images : chemin vide, trop long ou contenant un caractère de contrôle')
        joined = item if os.path.isabs(item) else os.path.join(str(root), item)
        candidate = Path(os.path.normpath(joined))
        if not candidate.is_relative_to(root):
            raise BundleRefused('images : fichier du projet requis (sous project_root)')
        try:
            lst = os.lstat(str(candidate))
        except OSError:
            raise BundleRefused('images : fichier introuvable dans le projet') from None
        if stat.S_ISLNK(lst.st_mode) or not stat.S_ISREG(lst.st_mode):
            raise BundleRefused('images : lien symbolique ou fichier non régulier refusé : %s' % candidate.name)
        target = candidate.resolve(strict=True)
        if not target.is_relative_to(root):
            raise BundleRefused('images : fichier hors project_root refusé')
        if sensitive(target.name):
            raise BundleRefused('images : nom de fichier sensible : %s' % target.name)
        raw = _read_regular_image(target)
        validate_image_bytes(target.name, raw)
        total += len(raw)
        if total > MAX_TOTAL_IMAGE_BYTES:
            raise BundleRefused('images : total supérieur à 20 Mio')
        resolved.append(str(target))
    return resolved


def _safe_image_rel(index, source_path):
    base = os.path.basename(str(source_path))
    stem, ext = os.path.splitext(base)
    safe_stem = _SAFE_IMG_STEM_RE.sub('_', stem).strip('._-') or 'image'
    safe_stem = safe_stem[:64]
    return '%s/%02d-%s%s' % (IMAGES_DIR, index, safe_stem, ext.lower())


def collect_images(project_root, image_paths):
    """Lit et valide les images [(rel_name, raw, meta)] sous project_root (#319)."""
    resolved = validate_image_paths(project_root, image_paths)
    items = []
    for index, full in enumerate(resolved, 1):
        target = Path(full)
        raw = _read_regular_image(target)
        mime = validate_image_bytes(target.name, raw)
        rel = _safe_image_rel(index, target)
        digest = hashlib.sha256(raw).hexdigest()
        items.append((rel, raw, {'name': rel, 'bytes': len(raw), 'sha256': digest, 'mime': mime}))
    return items


def collect(project_root, commit, paths, max_bytes=MAX_BYTES):
    """Fichiers [(chemin, octets)] du commit, triés ; BundleRefused au premier refus."""
    if not isinstance(max_bytes, int) or isinstance(max_bytes, bool) or max_bytes <= 0:
        raise BundleRefused('max_bytes invalide')
    code, _ = _git(project_root, ('cat-file', '-e', commit + '^{commit}'))
    if code != 0:
        raise BundleRefused('commit inconnu du project_root : %s' % commit)
    code, data = _git(project_root, ('archive', '--format=tar', commit, '--') + tuple(paths), binary=True)
    if code != 0:
        raise BundleRefused('git archive a échoué (chemin absent du commit ?)')
    scan, sensitive = _secret_scanner()
    files, total = {}, 0
    with tarfile.open(fileobj=io.BytesIO(data), mode='r:') as archive:
        members = archive.getmembers()
        for member in members:
            if member.isdir():
                continue
            name = member.name
            if member.issym() or member.islnk():
                raise BundleRefused('lien symbolique refusé : %s' % name)
            if not member.isreg():
                raise BundleRefused('fichier non régulier refusé : %s' % name)
            _check_path(name)
            if name == MANIFEST:
                raise BundleRefused('%s à la racine entre en collision avec le manifeste' % MANIFEST)
            if sensitive(name):
                raise BundleRefused('fichier sensible par son nom : %s' % name)
            total += member.size
            if total > max_bytes:
                if max_bytes == MAX_BYTES:
                    raise BundleRefused('paquet supérieur à 2 Mio')
                raise BundleRefused('paquet supérieur à %d octets' % max_bytes)
            if len(files) >= MAX_FILES:
                raise BundleRefused('plus de %d fichiers' % MAX_FILES)
            files[name] = member
        content = {}
        for name, member in files.items():
            raw = archive.extractfile(member).read()
            if b'\x00' in raw:
                raise BundleRefused('fichier binaire refusé : %s' % name)
            try:
                text = raw.decode('utf-8')
            except UnicodeDecodeError:
                raise BundleRefused('fichier binaire (non UTF-8) refusé : %s' % name)
            found = scan(text)
            if found:
                raise BundleRefused('secret détecté (%s) dans %s' % (found, name))
            content[name] = raw
    for path in paths:
        if not any(name == path or name.startswith(path + '/') for name in content):
            raise BundleRefused('aucun fichier suivi sous %s' % path)
    return sorted(content.items())


def manifest_bytes(commit, files, recommended_max_bytes=RECOMMENDED_MAX_BYTES, images=None):
    total_bytes = sum(len(raw) for _, raw in files)
    lines = []
    if commit is not None:
        lines.append('commit: ' + commit)
        if total_bytes > recommended_max_bytes:
            lines.append(
                'warning: budget recommande depasse (%d > %d octets) — '
                'risque de troncature de lecture ; decouper en sous-lots.'
                % (total_bytes, recommended_max_bytes)
            )
    if images:
        lines.append('images: %d' % len(images))
    lines += ['%s %s' % (hashlib.sha256(raw).hexdigest(), name) for name, raw in files]
    if images:
        lines += ['%s %s' % (meta['sha256'], rel) for rel, _raw, meta in images]
    return ('\n'.join(lines) + '\n').encode('utf-8')


def _stage_and_rename(files, images, commit, inbox_dir, task_id,
                      recommended_max_bytes=RECOMMENDED_MAX_BYTES):
    if not _TASK_ID_RE.match(task_id or ''):
        raise BundleRefused('task_id invalide')
    inbox = Path(inbox_dir).expanduser()
    inbox.mkdir(parents=True, exist_ok=True)
    target = inbox / task_id
    if os.path.lexists(str(target)):
        raise BundleRefused('inbox/%s/ existe déjà' % task_id)
    staging_root = inbox.parent / STAGING
    staging_root.mkdir(parents=True, exist_ok=True)
    stage = staging_root / ('%s-%s' % (task_id, uuid.uuid4().hex[:8]))
    if images:
        for name, _raw in files:
            if name == IMAGES_DIR or name.startswith(IMAGES_DIR + '/'):
                raise BundleRefused(
                    'collision entre le fichier du bundle (%s) et le dossier %s/'
                    % (name, IMAGES_DIR)
                )
    manifest = manifest_bytes(commit, files, recommended_max_bytes=recommended_max_bytes, images=images)
    try:
        stage.mkdir()
        for name, raw in files:
            dest = stage / name
            dest.parent.mkdir(parents=True, exist_ok=True)
            with open(str(dest), 'xb') as handle:
                handle.write(raw)
        for rel, raw, _meta in (images or []):
            dest = stage / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            with open(str(dest), 'xb') as handle:
                handle.write(raw)
        with open(str(stage / MANIFEST), 'xb') as handle:
            handle.write(manifest)
        os.rename(str(stage), str(target))
    except BaseException:
        shutil.rmtree(str(stage), ignore_errors=True)
        raise
    return manifest


def publish(project_root, spec, inbox_dir, task_id, max_bytes=MAX_BYTES,
            recommended_max_bytes=RECOMMENDED_MAX_BYTES):
    """Construit puis renomme atomiquement inbox/<task_id>/ ; dict du reçu."""
    if not _TASK_ID_RE.match(task_id or ''):
        raise BundleRefused('task_id invalide')
    if (not isinstance(recommended_max_bytes, int)
            or isinstance(recommended_max_bytes, bool)
            or recommended_max_bytes <= 0):
        raise BundleRefused('recommended_max_bytes invalide')
    commit, paths = validate_spec(spec)
    files = collect(project_root, commit, paths, max_bytes=max_bytes)
    return publish_files(files, commit, inbox_dir, task_id, recommended_max_bytes=recommended_max_bytes)


def publish_bundle_and_images(project_root, spec, image_paths, inbox_dir, task_id,
                              max_bytes=MAX_BYTES, recommended_max_bytes=RECOMMENDED_MAX_BYTES):
    """Publie atomiquement un bundle texte optionnel et/ou des images PNG/JPEG/WebP (#319)."""
    if not _TASK_ID_RE.match(task_id or ''):
        raise BundleRefused('task_id invalide')
    if spec is None and not image_paths:
        raise BundleRefused('bundle ou images requis')
    if (not isinstance(recommended_max_bytes, int)
            or isinstance(recommended_max_bytes, bool)
            or recommended_max_bytes <= 0):
        raise BundleRefused('recommended_max_bytes invalide')
    commit, files = None, []
    if spec is not None:
        commit, paths = validate_spec(spec)
        files = collect(project_root, commit, paths, max_bytes=max_bytes)
    images = collect_images(project_root, image_paths) if image_paths else []
    manifest = _stage_and_rename(files, images, commit, inbox_dir, task_id,
                                 recommended_max_bytes=recommended_max_bytes)
    manifest_sha = hashlib.sha256(manifest).hexdigest()
    receipt = {
        'dir': 'inbox/%s/' % task_id,
        'manifest': 'inbox/%s/%s' % (task_id, MANIFEST),
        'sha256': manifest_sha,
    }
    if spec is not None:
        total_bytes = sum(len(raw) for _, raw in files)
        receipt.update({
            'commit': commit,
            'files': len(files),
            'bytes': total_bytes,
            'recommended_max_bytes': recommended_max_bytes,
            'over_recommended_budget': total_bytes > recommended_max_bytes,
        })
    if images:
        metas = [meta for _rel, _raw, meta in images]
        img_canon = json.dumps(metas, sort_keys=True, separators=(',', ':')).encode('utf-8')
        receipt.update({
            'images': metas,
            'images_bytes': sum(meta['bytes'] for meta in metas),
            'images_sha256': hashlib.sha256(img_canon).hexdigest(),
        })
    return receipt


def publish_files(files, commit, inbox_dir, task_id, recommended_max_bytes=RECOMMENDED_MAX_BYTES):
    """Meme publication pour des fichiers [(chemin, octets)] deja controles et masques (#663)."""
    total_bytes = sum(len(raw) for _, raw in files)
    over_recommended = total_bytes > recommended_max_bytes
    manifest = _stage_and_rename(files, [], commit, inbox_dir, task_id,
                                 recommended_max_bytes=recommended_max_bytes)
    return {'commit': commit, 'dir': 'inbox/%s/' % task_id, 'manifest': 'inbox/%s/%s' % (task_id, MANIFEST),
            'files': len(files), 'bytes': total_bytes,
            'recommended_max_bytes': recommended_max_bytes,
            'over_recommended_budget': over_recommended,
            'sha256': hashlib.sha256(manifest).hexdigest()}


def discard(inbox_dir, task_id):
    """Retire un paquet publié dont la tâche n'a pas pu être enfilée."""
    if _TASK_ID_RE.match(task_id or ''):
        target = Path(inbox_dir).expanduser() / task_id
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(str(target), ignore_errors=True)
