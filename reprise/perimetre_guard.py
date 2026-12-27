"""Garde de perimetre du diff, pre-garde machine avant E5.

Fail-closed : motifs glob chemins (* ne traverse pas les dossiers, ** traverse),
entrees numstat illisibles refusees (jamais ignorees), acteur obligatoire sur
chemin sensible (revue AutoCoder 26/11).
"""
import errno
import hashlib
import json
import os
import re
import stat
import subprocess
import unicodedata
GARDE = 'PERIMETRE_DIFF'
INTERDITS_IMPLICITES = ['.git/**', '.github/workflows/**', '.gitlab-ci.yml']
INTERDITS_PAR_DEFAUT = ['VERSION', 'CHANGELOG*', 'ci_test.py']
def normaliser_chemin(chemin):
    # Normalise un chemin relatif, leve ValueError si invalide.
    if not isinstance(chemin, str):
        raise ValueError("chemin invalide : chaine attendue")
    if not chemin or not chemin.strip():
        raise ValueError("chemin invalide : vide")
    if os.path.isabs(chemin) or chemin.startswith("/") or chemin.startswith("\\"):
        raise ValueError("chemin invalide : absolu refuse")
    if re.match(r"^[a-zA-Z]:", chemin):
        raise ValueError("chemin invalide : absolu refuse")
    texte = chemin.replace("\\", "/")
    texte = unicodedata.normalize("NFC", texte).casefold()
    nettoyees = []
    for partie in texte.split("/"):
        if partie == "" or partie == ".":
            continue
        if partie == "..":
            raise ValueError("chemin invalide : .. refuse")
        nettoyees.append(partie)
    if not nettoyees:
        raise ValueError("chemin invalide : vide apres nettoyage")
    return "/".join(nettoyees)
def _normaliser_motif(motif):
    # Normalise un motif glob, sans lever d erreur.
    try:
        return normaliser_chemin(motif)
    except ValueError:
        texte = motif.replace("\\", "/")
        texte = unicodedata.normalize("NFC", texte).casefold()
        while texte.startswith("./"):
            texte = texte[2:]
        return texte
_MOTIFS_COMPILE = {}
_MOTIFS_INTERDITS = {}  # motifs interdits sans slash (toute profondeur)

def _motif_vers_regex(motif):
    # Compile un motif glob chemin : * et ? restent dans un segment, ** traverse.
    if motif not in _MOTIFS_COMPILE:
        parties = []
        for segment in motif.split("/"):
            if segment == "**":
                parties.append("(?:[^/]+/)*[^/]+")
                continue
            buf = []
            for ch in segment:
                if ch == "*":
                    buf.append("[^/]*")
                elif ch == "?":
                    buf.append("[^/]")
                else:
                    buf.append(re.escape(ch))
            parties.append("".join(buf))
        _MOTIFS_COMPILE[motif] = re.compile("^" + "/".join(parties) + "$")
    return _MOTIFS_COMPILE[motif]

def _apparie_explicite(chemin_norm, motifs):
    # True uniquement si un motif non-joker global (ni *, ni **, ni dossier/**) autorise explicitement ce chemin.
    for motif in motifs:
        if not isinstance(motif, str) or not motif:
            continue
        motif_norm = _normaliser_motif(motif)
        if '*' in motif_norm or '?' in motif_norm:
            continue
        if _motif_vers_regex(motif_norm).match(chemin_norm):
            return True
    return False
def _apparie(chemin_norm, motifs):
    # True si le chemin apparie un motif ; * ne traverse pas les dossiers, ** traverse.
    for motif in motifs:
        if not isinstance(motif, str) or not motif:
            continue
        motif_norm = _normaliser_motif(motif)
        if _motif_vers_regex(motif_norm).match(chemin_norm):
            return True
    return False

def _apparie_interdit(chemin_norm, motifs):
    # Interdits : motif sans slash = toute profondeur (gitignore, fail-closed) ;
    # motif avec slash = glob chemin strict.
    for motif in motifs:
        if not isinstance(motif, str) or not motif:
            continue
        motif_norm = _normaliser_motif(motif)
        if "/" not in motif_norm:
            parties = []
            for ch in motif_norm:
                if ch == "*":
                    parties.append("[^/]*")
                elif ch == "?":
                    parties.append("[^/]")
                else:
                    parties.append(re.escape(ch))
            # Cache distinct : la cle "**/x" de _motif_vers_regex (au moins un dossier)
            # ne doit pas etre remplacee par cette forme toute profondeur (allowed elargi).
            regex = _MOTIFS_INTERDITS.get(motif_norm)
            if regex is None:
                regex = _MOTIFS_INTERDITS[motif_norm] = re.compile("^(?:[^/]+/)*" + "".join(parties) + "$")
        else:
            regex = _motif_vers_regex(motif_norm)
        if regex.match(chemin_norm):
            return True
    return False
def charger_regles_sensibles(chemin_fichier):
    # Charge une regle par ligne, ignore vide et commentaires.
    regles = []
    with open(chemin_fichier, "r", encoding="utf-8") as f:
        for ligne in f:
            texte = ligne.strip()
            if not texte or texte.startswith("#"):
                continue
            if "\t" in texte:
                texte = texte.split("\t")[-1].strip()
                if not texte:
                    continue
            regles.append(texte)
    return regles
def chemin_est_sensible(chemin, regles):
    # True si le chemin apparie une regle sensible.
    if not regles:
        return False
    try:
        chemin_norm = normaliser_chemin(chemin)
    except ValueError:
        return False
    return _apparie(chemin_norm, regles)
def _parse_numstat(texte_brut):
    # Parse numstat -z ; les entrees illisibles sont comptees, jamais ignorees en silence.
    entrees = []
    binaire = []
    entrees_ignorees = []
    for partie in texte_brut.split(b"\x00"):
        if not partie:
            continue
        champs = partie.decode("utf-8", errors="replace").split("\t")
        if len(champs) != 3:
            entrees_ignorees.append(partie.decode("utf-8", errors="replace"))
            continue
        ajoutees_txt, supprimees_txt, chemin = champs
        if ajoutees_txt == "-" or supprimees_txt == "-":
            binaire.append(chemin)
            entrees.append({"ajoutees": 0, "supprimees": 0, "chemin": chemin})
            continue
        try:
            ajoutees = int(ajoutees_txt)
            supprimees = int(supprimees_txt)
        except ValueError:
            entrees_ignorees.append(partie.decode("utf-8", errors="replace"))
            continue
        entrees.append({"ajoutees": ajoutees, "supprimees": supprimees, "chemin": chemin})
    return {"entrees": entrees, "binaire": binaire, "entrees_ignorees": entrees_ignorees}

def _git(repo, *args):
    # #315 : appel git unique epingle (worktree d'issue : GIT_DIR/GIT_WORK_TREE, sans fsmonitor).
    import reprise_issue_take  # import tardif : reprise_issue_take importe ce module
    code, sortie, erreur = reprise_issue_take.run_git(str(repo), args, binary=True)
    if code != 0:
        raise subprocess.CalledProcessError(code, ("git",) + args, sortie, erreur)
    return sortie


def _non_suivis(repo):
    # Fichiers non suivis (#293) : git diff ne les voit pas ; ils entrent dans
    # le diff comme des ajouts, binaire detecte comme git (octet nul en tete).
    sortie = _git(repo, "ls-files", "--others", "--exclude-standard", "-z")
    entrees, binaire, ignorees, empreinte = [], [], [], b""
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    for brut in sortie.split(b"\x00"):
        if not brut:
            continue
        chemin = brut.decode("utf-8", errors="replace")
        complet = os.path.join(str(repo), chemin)
        fd = None
        contenu = None
        try:
            fd = os.open(complet, flags)
            st = os.fstat(fd)
            if not stat.S_ISREG(st.st_mode):
                ignorees.append(chemin)
                empreinte += b"ignored\x00" + brut + b"\x00"
                continue
            with os.fdopen(fd, "rb") as f:
                fd = None
                sha = hashlib.sha256()
                prefix = bytearray()
                lignes = 0
                non_vide = False
                dernier = b""
                while True:
                    bloc = f.read(65536)
                    if not bloc:
                        break
                    non_vide = True
                    dernier = bloc[-1:]
                    sha.update(bloc)
                    if len(prefix) < 8000:
                        prefix.extend(bloc[:8000 - len(prefix)])
                    lignes += bloc.count(b"\n")
        except OSError as exc:
            if exc.errno == errno.ELOOP and os.path.islink(complet):
                sha = hashlib.sha256()
                prefix = b""
                lignes = 0
                non_vide = False
                dernier = b""
            else:
                ignorees.append(chemin)
                empreinte += b"ignored\x00" + brut + b"\x00"
                continue
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
        empreinte += b"untracked\x00" + brut + b"\x00" + sha.hexdigest().encode() + b"\x00"
        if b"\x00" in prefix:
            binaire.append(chemin)
            entrees.append({"ajoutees": 0, "supprimees": 0, "chemin": chemin})
            continue
        if non_vide and dernier != b"\n":
            lignes += 1
        entrees.append({"ajoutees": lignes, "supprimees": 0, "chemin": chemin})
    return entrees, binaire, ignorees, empreinte


def calculer_diff(repo, base_sha):
    # Calcule le diff avec git (numstat -z), fichiers non suivis compris.
    sortie = _git(repo, "diff", "--no-renames", "--numstat", "-z", base_sha)
    parse = _parse_numstat(sortie)
    entrees, binaire, ignorees, empreinte = _non_suivis(repo)
    parse["entrees"] += entrees
    parse["binaire"] += binaire
    parse["entrees_ignorees"] += ignorees
    parse["texte_brut"] = sortie + empreinte
    return parse
def verifier_perimetre_diff(repo, base_sha, allowed_paths, prohibited=None, fichier_regles_sensibles=None, acteur=None, acteurs_locaux=("ironclaw",), max_diff_files=None, max_diff_lines=None):
    # Verifie le diff entier, refus net, aucune troncature.
    diff = calculer_diff(repo, base_sha)
    entrees = diff["entrees"]
    binaire_brut = diff["binaire"]
    texte_brut = diff["texte_brut"]
    entrees_ignorees = diff.get("entrees_ignorees", [])
    hors_perimetre = []
    interdits = []
    sensibles = []
    binaires = []
    symlinks = []
    refuse = None
    if entrees_ignorees:
        refuse = "NUMSTAT_ILLISIBLE"
    if prohibited is None:
        prohibited = []
    if allowed_paths is None:
        allowed_paths = []
    regles_sensibles = []
    if fichier_regles_sensibles is not None:
        regles_sensibles = charger_regles_sensibles(fichier_regles_sensibles)
    for entree in entrees:
        chemin_brut = entree["chemin"]
        try:
            chemin_norm = normaliser_chemin(chemin_brut)
        except ValueError:
            hors_perimetre.append(chemin_brut)
            if refuse is None:
                refuse = "HORS_PERIMETRE"
            continue
        # Regle 1 : dans allowed_paths.
        dans_perimetre = _apparie(chemin_norm, allowed_paths)
        if not dans_perimetre:
            hors_perimetre.append(chemin_norm)
            if refuse is None:
                refuse = "HORS_PERIMETRE"
        # Regle 2 : .git/**, .github/workflows/** et .gitlab-ci.yml restent toujours interdits ;
        # les autres interdits par defaut cedent uniquement si l'issue nomme explicitement le fichier.
        if (_apparie_interdit(chemin_norm, INTERDITS_IMPLICITES)
                or _apparie_interdit(chemin_norm, prohibited)
                or (not _apparie_explicite(chemin_norm, allowed_paths)
                    and _apparie_interdit(chemin_norm, INTERDITS_PAR_DEFAUT))):
            interdits.append(chemin_norm)
            if refuse is None:
                refuse = "CHEMIN_INTERDIT"
        # Regle 3 : binaire.
        if chemin_brut in binaire_brut:
            binaires.append(chemin_norm)
            if refuse is None:
                refuse = "BINAIRE_INTERDIT"
        # Regle 4 : symlink.
        if os.path.islink(os.path.join(str(repo), chemin_brut)):
            symlinks.append(chemin_norm)
            if refuse is None:
                refuse = "SYMLINK_INTERDIT"
        # Regle 5 : sensible, acteur obligatoire (absent = refus, fail-closed).
        if fichier_regles_sensibles is not None and chemin_est_sensible(chemin_norm, regles_sensibles):
            sensibles.append(chemin_norm)
            if refuse is None:
                if acteur is None:
                    refuse = "ACTEUR_ABSENT"
                elif acteur not in acteurs_locaux:
                    refuse = "SENSIBLE_ACTOR_INTERDIT"
    n_fichiers = len(entrees)
    lignes_ajoutees = sum(e["ajoutees"] for e in entrees)
    lignes_supprimees = sum(e["supprimees"] for e in entrees)
    # Regle 6 : budget fichiers.
    if max_diff_files is not None and n_fichiers > max_diff_files:
        if refuse is None:
            refuse = "BUDGET_FICHIERS_DEPASSE"
    # Regle 7 : budget lignes.
    if max_diff_lines is not None and lignes_ajoutees + lignes_supprimees > max_diff_lines:
        if refuse is None:
            refuse = "BUDGET_LIGNES_DEPASSE"
    digest_diff = hashlib.sha256(texte_brut).hexdigest()
    ok = refuse is None
    if refuse is not None:
        message = json.dumps({"garde": "PERIMETRE_DIFF", "etape": "pre-E5", "champ": "diff", "recu": {"refuse": refuse, "hors_perimetre": hors_perimetre[:5], "interdits": interdits[:5], "sensibles": sensibles[:5], "n_fichiers": n_fichiers, "lignes": lignes_ajoutees + lignes_supprimees, "n_ignorees": len(entrees_ignorees)}, "attendu": "diff inclus dans allowed_paths, hors interdits"}, ensure_ascii=True, sort_keys=True)
    else:
        message = ""
    return {"ok": ok, "refuse": refuse, "hors_perimetre": hors_perimetre, "interdits": interdits, "sensibles": sensibles, "binaires": binaires, "symlinks": symlinks, "entrees_ignorees": entrees_ignorees, "n_fichiers": n_fichiers, "lignes_ajoutees": lignes_ajoutees, "lignes_supprimees": lignes_supprimees, "digest_diff": digest_diff, "message": message}
