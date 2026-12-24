"""Gardes filesystem factorisées (déplacement pur, aucune reformulation de logique).

Source unique pour les motifs déjà dupliqués dans le dépôt :
- écriture atomique 0600 : mkstemp dans le dossier parent + fchmod 0600 +
  write + flush + fsync + os.replace, nettoyage du temporaire sur BaseException
  (copie exacte du motif de dsh_expert.write_overlay) ;
- dossier 0700 : mkdir 0700 si absent + lstat (lien, non-dossier, propriétaire,
  mode & 0o077) ;
- refus de lien symbolique sur un chemin et ses parents jusqu'à un arrêt.

Comportements stricts conservés (ne pas factoriser au-delà) :
- les messages d'erreur propres à chaque appelant restent dans l'appelant ;
  ces helpers lèvent OSError / ValueError génériques, l'appelant les traduit ;
- check-then-use : l'appelant vérifie (re-plan, relecture, span) AVANT d'écrire ;
  atomic_write_0600 n'ajoute aucun contrôle de contenu ;
- runtime_paths.ensure_run_dir n'est PAS migré ici : ses messages exacts
  (RunDirError) et son contrôle parent + dossier sont conservés tels quels.
"""
import os
from pathlib import Path
import stat
import tempfile


class FilesystemGuardError(ValueError):
    """Refus d'une garde filesystem (lien symbolique, dossier, permissions)."""


def atomic_write_0600(target, data):
    """Écrit data (bytes) dans target, atomique, mode 0600. Retourne Path(target).

    Le dossier parent doit exister (créé par l'appelant, check-then-use).
    Sur BaseException, le temporaire est fermé puis supprimé, puis l'erreur
    est propagée, comme dans dsh_expert.write_overlay.
    """
    target = Path(target)
    descriptor, temporary = tempfile.mkstemp(dir=target.parent, prefix='.' + target.name + '.', suffix='.tmp')
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, 'wb') as sink:
            descriptor = None
            sink.write(data)
            sink.flush()
            os.fsync(sink.fileno())
        os.replace(temporary, target)
    except BaseException:
        if descriptor is not None:
            try:
                os.close(descriptor)
            except OSError:
                pass
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise
    return target


def ensure_dir_0700(path):
    """Crée path en 0700 s'il manque, puis le vérifie (lstat).

    Refus : lien symbolique, non-dossier, propriétaire différent de
    l'utilisateur courant, ou permissions ouvertes au groupe/aux autres.
    Les permissions existantes ne sont jamais corrigées en silence.
    """
    import stat
    path = Path(path)
    try:
        os.mkdir(path, 0o700)
    except FileExistsError:
        pass
    except OSError as exc:
        raise FilesystemGuardError(f'Création de {path} impossible : {exc}') from None
    try:
        info = os.lstat(path)
    except OSError as exc:
        raise FilesystemGuardError(f'{path} inaccessible : {exc}') from None
    if stat.S_ISLNK(info.st_mode):
        raise FilesystemGuardError(f'{path} est un lien symbolique ; refusé.')
    if not stat.S_ISDIR(info.st_mode):
        raise FilesystemGuardError(f'{path} existe sans être un dossier ; refusé.')
    if info.st_uid != os.getuid():
        raise FilesystemGuardError(f'{path} appartient à l’uid {info.st_uid}, pas à l’utilisateur courant ; refusé.')
    if info.st_mode & 0o077:
        raise FilesystemGuardError(f'{path} a les permissions {oct(info.st_mode & 0o777)} ; 0700 requis.')
    return path


def refuse_symlink_chain(path, stop_at):
    """Lève FilesystemGuardError si path ou l'un de ses parents jusqu'à stop_at est un lien.

    Ne vérifie PAS les ancêtres au-dessus de stop_at : l'appelant doit
    résoudre stop_at (voir #380 : parent de home) avant d'appeler.
    """
    path = Path(path)
    stop_at = Path(stop_at)
    for candidate in (path, *path.parents):
        if candidate.is_symlink():
            raise FilesystemGuardError(f'Lien symbolique refusé : {candidate}.')
        if candidate == stop_at:
            return
    raise FilesystemGuardError(f'Chemin hors du dossier attendu : {path}.')


def open_private_lock(path):
    fd = os.open(path, os.O_CREAT | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_uid != os.getuid():
            raise ValueError(f'Verrou non régulier ou propriétaire invalide : {path}')
        if info.st_mode & 0o077:
            os.fchmod(fd, 0o600)
        return os.fdopen(fd, 'a')
    except BaseException:
        os.close(fd)
        raise
