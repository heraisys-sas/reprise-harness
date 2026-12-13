"""Verificateur de citations pour preuves citees."""
import errno
import hashlib
import os
from pathlib import Path
import re
import stat

class CitationError(Exception):
    """Erreur levee quand une preuve citee est invalide."""
    pass


def _est_hex_40(valeur):
    # Controle : chaine de 40 caracteres hexadecimaux.
    if not isinstance(valeur, str):
        return False
    if len(valeur) != 40:
        return False
    for car in valeur:
        if car not in "0123456789abcdefABCDEF":
            return False
    return True


def _parse_plage(lines):
    # Convertit N ou N-M en tuple (debut, fin), None si invalide.
    if isinstance(lines, bool):
        return None
    if isinstance(lines, int):
        if lines < 1:
            return None
        return (lines, lines)
    if not isinstance(lines, str):
        return None
    texte = lines.strip()
    if not texte:
        return None
    parties = texte.split("-")
    if len(parties) not in (1, 2):
        return None
    valeurs = []
    for partie in parties:
        partie = partie.strip()
        if not partie.isdigit():
            return None
        valeurs.append(int(partie))
    debut = valeurs[0]
    fin = valeurs[1] if len(valeurs) == 2 else debut
    if debut < 1 or fin < debut:
        return None
    return (debut, fin)


def verify_citation(path, lines, excerpt, base_dir, expected_sha256=None):
    # Verifie une citation, retourne dict avec ok et reasons.
    reasons = []
    # Controle du chemin : absolu ou contenant .. refuse.
    if not isinstance(path, str) or not path:
        reasons.append("chemin_refuse")
        return {"ok": False, "reasons": reasons}
    if os.path.isabs(path) or ".." in path:
        reasons.append("chemin_refuse")
        return {"ok": False, "reasons": reasons}
    if re.match(r"^[a-zA-Z]:", path):
        reasons.append("chemin_refuse")
        return {"ok": False, "reasons": reasons}
    parts = [p for p in path.replace("\\", "/").split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        reasons.append("chemin_refuse")
        return {"ok": False, "reasons": reasons}
    # Traversee dir_fd securisee avec O_NOFOLLOW depuis base_dir, puis lecture unique.
    base_flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)
    # Sans O_DIRECTORY, O_NOFOLLOW garantit ELOOP sur macOS pour un dossier symlink.
    step_flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0)
    file_flags = step_flags
    cur_fd = None
    file_fd = None
    try:
        try:
            base_real = Path(str(base_dir)).resolve(strict=True)
            cur_fd = os.open(str(base_real), base_flags)
        except (OSError, RuntimeError, ValueError):
            reasons.append("fichier_absent")
            return {"ok": False, "reasons": reasons}
        for part in parts[:-1]:
            next_fd = None
            try:
                next_fd = os.open(part, step_flags, dir_fd=cur_fd)
            except OSError as exc:
                reasons.append("chemin_refuse" if exc.errno == errno.ELOOP else "fichier_absent")
                return {"ok": False, "reasons": reasons}
            try:
                if not stat.S_ISDIR(os.fstat(next_fd).st_mode):
                    os.close(next_fd)
                    reasons.append("fichier_absent")
                    return {"ok": False, "reasons": reasons}
            except OSError:
                os.close(next_fd)
                reasons.append("fichier_absent")
                return {"ok": False, "reasons": reasons}
            os.close(cur_fd)
            cur_fd = next_fd
        try:
            file_fd = os.open(parts[-1], file_flags, dir_fd=cur_fd)
        except OSError as exc:
            reasons.append("chemin_refuse" if exc.errno == errno.ELOOP else "fichier_absent")
            return {"ok": False, "reasons": reasons}
        try:
            st = os.fstat(file_fd)
        except OSError:
            reasons.append("fichier_absent")
            return {"ok": False, "reasons": reasons}
        if not stat.S_ISREG(st.st_mode):
            reasons.append("fichier_absent")
            return {"ok": False, "reasons": reasons}
        # Controle de la plage.
        plage = _parse_plage(lines)
        if plage is None:
            reasons.append("plage_invalide")
            return {"ok": False, "reasons": reasons}
        debut, fin = plage
        # Lecture unique des octets via le descripteur deja ouvert.
        try:
            with os.fdopen(file_fd, "rb") as f:
                file_fd = None
                raw_bytes = f.read()
        except OSError:
            reasons.append("fichier_absent")
            return {"ok": False, "reasons": reasons}
    finally:
        if file_fd is not None:
            try:
                os.close(file_fd)
            except OSError:
                pass
        if cur_fd is not None:
            try:
                os.close(cur_fd)
            except OSError:
                pass
    contenu = raw_bytes.decode("utf-8", errors="replace")
    lignes_fichier = contenu.splitlines()
    total = len(lignes_fichier)
    # Controle de la plage par rapport au fichier reel.
    hors_fichier = False
    if debut > total or fin > total:
        reasons.append("plage_hors_fichier")
        hors_fichier = True
    # Controle de l extrait, seulement si la plage est dans le fichier.
    if not hors_fichier and excerpt is not None:
        reel = "\n".join(lignes_fichier[debut - 1:fin]).strip()
        if str(excerpt).strip() != reel:
            reasons.append("extrait_ne_correspond_pas")
    # Controle du sha256 sur les memes octets lus en memoire.
    if expected_sha256 is not None:
        reel_sha = hashlib.sha256(raw_bytes).hexdigest()
        if str(expected_sha256).lower() != reel_sha:
            reasons.append("sha_diverge")
    return {"ok": len(reasons) == 0, "reasons": reasons}


def require_cited_evidence(e2_output, base_dir):
    # Exige des citations valides, sinon leve CitationError.
    if not isinstance(e2_output, dict):
        raise CitationError("sortie e2 invalide : dictionnaire attendu")
    citations = e2_output.get("citations")
    if not isinstance(citations, list) or len(citations) == 0:
        raise CitationError("citations absent ou vide")
    base_sha = e2_output.get("base_sha")
    if not _est_hex_40(base_sha):
        raise CitationError("base_sha absent ou invalide : attendu 40 caracteres hexadecimaux")
    for citation in citations:
        if not isinstance(citation, dict):
            raise CitationError("citation invalide : dictionnaire attendu")
        path = citation.get("path")
        lines = citation.get("lines")
        excerpt = citation.get("excerpt")
        expected = citation.get("expected_sha256")
        resultat = verify_citation(path, lines, excerpt, base_dir, expected)
        if not resultat.get("ok"):
            raise CitationError("citation echouee : path=%s raisons=%s" % (path, ",".join(resultat.get("reasons", []))))
    return None
