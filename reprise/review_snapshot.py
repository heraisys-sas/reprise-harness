"""Sanitized read-only repository snapshot for delegated reviews (#830).

Reuses `reprise_verify.take_snapshot` (`apfs_clone` CoW on macOS APFS,
automatic fallback to `git_archive`), then strips `.git`, gitignored files,
`sensitive_name(...)` entries (G2) and escaping/disallowed symlinks before
exposing the tree to a reviewing agent.
"""
import os
from pathlib import Path
import shutil
import subprocess

import reprise_verify as rv


def _allowed_paths(source):
    """Relative POSIX paths tracked or untracked-but-not-ignored by Git."""
    cmd = ['git', '-C', str(source), '-c', 'core.fsmonitor=false',
           '-c', 'core.hooksPath=/dev/null', '-c', 'core.quotePath=false',
           'ls-files', '-z', '--cached', '--others', '--exclude-standard']
    done = subprocess.run(cmd, capture_output=True, timeout=60, env=rv._git_env(), check=True)
    return {
        item.decode('utf-8', 'surrogateescape').replace('\\', '/')
        for item in done.stdout.split(b'\0')
        if item
    }


def _unlink_entry(path):
    if path.is_symlink() or not path.is_dir():
        path.unlink(missing_ok=True)
    else:
        shutil.rmtree(path, ignore_errors=True)


def _scrub(source, snap):
    """Remove `.git`, ignored files, sensitive names (G2) and unsafe symlinks."""
    from reprise_issue_save import sensitive_name
    tree = (Path(snap['root']) / 'tree').resolve()
    allowed = _allowed_paths(source)
    counts = {'removed_ignored': 0, 'removed_sensitive': 0, 'removed_symlinks': 0}

    for dirpath, dirnames, filenames in os.walk(str(tree), topdown=False, followlinks=False):
        current = Path(dirpath)
        for name in filenames + dirnames:
            entry = current / name
            rel = entry.relative_to(tree).as_posix()
            if name == '.git' or rel.startswith('.git/'):
                _unlink_entry(entry)
                counts['removed_ignored'] += 1
                continue
            if entry.is_symlink():
                try:
                    target = Path(os.path.realpath(str(entry)))
                    inside = target == tree or tree in target.parents
                except OSError:
                    inside = False
                    target = None
                if not inside or sensitive_name(rel):
                    entry.unlink(missing_ok=True)
                    counts['removed_symlinks'] += 1
                    continue
                target_rel = target.relative_to(tree).as_posix() if target != tree else ''
                if target_rel and (target_rel not in allowed and not any(
                        p.startswith(target_rel + '/') for p in allowed) or sensitive_name(target_rel)):
                    entry.unlink(missing_ok=True)
                    counts['removed_symlinks'] += 1
                continue
            if entry.is_file():
                if sensitive_name(rel):
                    entry.unlink(missing_ok=True)
                    counts['removed_sensitive'] += 1
                elif rel not in allowed:
                    entry.unlink(missing_ok=True)
                    counts['removed_ignored'] += 1
            elif entry.is_dir():
                try:
                    if not any(entry.iterdir()):
                        entry.rmdir()
                except OSError:
                    pass

    # Drop Git metadata staged beside `tree` by take_snapshot.
    root = Path(snap['root'])
    for extra in ('index', 'objects'):
        candidate = root / extra
        if candidate.exists() or candidate.is_symlink():
            _unlink_entry(candidate)
    snap.update(tree=str(tree), **counts)
    return snap


def create(state, source):
    """Create and scrub an ephemeral snapshot of `source`; always cleans up on error."""
    source = Path(source).resolve(strict=True)
    snap = rv.take_snapshot(state, source, {})
    try:
        return _scrub(source, snap)
    except BaseException:
        cleanup(snap)
        raise


def summary(snap):
    """Receipt-safe metadata without leaking temporary filesystem paths."""
    if not isinstance(snap, dict):
        return None
    fields = ('mode', 'head', 'seconds', 'fallback_reason',
              'removed_ignored', 'removed_sensitive', 'removed_symlinks')
    return {key: snap[key] for key in fields if key in snap}


def cleanup(snap):
    """Remove an ephemeral snapshot root created by `create()`."""
    if isinstance(snap, dict) and snap.get('root'):
        rv._remove_snapshot(snap['root'])
