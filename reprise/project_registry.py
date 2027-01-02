"""Private SQLite registry for named projects and explicit harness workspaces.

The registry records existing directories only. It never creates, removes, or
mutates Git repositories/worktrees. Workspaces either share the source
repository's Git common directory or explicitly declare the same nonempty
origin URL in local Git config. Names are unique without regard to case;
UUIDs remain stable when a project is renamed.

Example::

    with ProjectRegistry(state_directory) as registry:
        project = registry.create('Atlas', project_root, source_repository)
        registry.associate_workspace(project['id'], 'codex', codex_worktree)

The database is ``<state_directory>/projects.sqlite``. The state directory is
made private (mode 0700), and the database is private (mode 0600).
"""
import json
from pathlib import Path
import os
import sqlite3
import subprocess
import uuid
import unicodedata


def _directory(value, label):
    try:
        path = Path(value).expanduser().resolve(strict=True)
    except (OSError, RuntimeError) as exc:
        raise ValueError(f'{label} must be an existing directory') from exc
    if not path.is_dir():
        raise ValueError(f'{label} must be an existing directory')
    return str(path)


def _git_info(path, label):
    # Ambient Git variables can redirect repository discovery even with -C.
    # Isolate each observation from any caller-selected repository context.
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith('GIT_')}
    try:
        top = subprocess.run(['git', '-C', path, 'rev-parse', '--show-toplevel'],
                             check=True, capture_output=True, text=True, timeout=10,
                             env=environment).stdout.strip()
        common = subprocess.run(['git', '-C', path, 'rev-parse', '--git-common-dir'],
                                check=True, capture_output=True, text=True, timeout=10,
                                env=environment).stdout.strip()
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f'{label} must be an existing Git worktree') from exc
    common_path = Path(common)
    if not common_path.is_absolute():
        common_path = Path(path) / common_path
    try:
        return str(Path(top).resolve(strict=True)), str(common_path.resolve(strict=True))
    except (OSError, RuntimeError) as exc:
        raise ValueError(f'{label} Git metadata is unavailable') from exc


def _git_origin(path, label):
    """Read only the local origin URL; never fetch or trust ambient Git overrides.

    Exact URL equality is an operator-assisted association guard, not proof
    that two independent repositories have identical content or history.
    """
    environment = {key: value for key, value in os.environ.items()
                   if not key.startswith('GIT_')}
    try:
        result = subprocess.run(
            ['git', '-C', path, 'config', '--local', '--get', 'remote.origin.url'],
            capture_output=True, text=True, timeout=10, env=environment)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError(f'{label} Git origin is unavailable') from exc
    if result.returncode not in (0, 1):
        raise ValueError(f'{label} Git origin is unavailable')
    return result.stdout.strip() if result.returncode == 0 and result.stdout.strip() else None


class ProjectRegistry:
    """Manage named project records and explicit existing workspace paths.

    ``root`` is the user-selected project location and may be a subdirectory
    of the source repository. ``source_repository`` must be its Git worktree
    root. Workspaces are assigned per project and harness, and must themselves
    be Git worktree roots sharing the source's Git common-dir or carrying the
    same explicitly configured local origin URL. Assigning the
    source repository itself is supported for harnesses without an isolated
    worktree. Reassigning an occupied harness slot is deliberately refused.
    """

    def __init__(self, state_directory, read_only=False):
        state = Path(state_directory).expanduser()
        if state.is_symlink():
            raise ValueError('State directory must not be a symlink')
        self.path = state / 'projects.sqlite'
        if self.path.is_symlink():
            raise ValueError('Registry database must not be a symlink')
        if read_only:
            if not state.is_dir():
                raise ValueError('State path must be a directory')
            if not self.path.is_file():
                raise FileNotFoundError(str(self.path))
            self.db = sqlite3.connect(self.path.resolve().as_uri() + '?mode=ro', uri=True, timeout=5)
            try:
                self.db.row_factory = sqlite3.Row
                self.db.execute('PRAGMA query_only = ON')
                self.db.execute('PRAGMA busy_timeout=5000')
            except BaseException:
                self.db.close()
                raise
            return
        state.mkdir(parents=True, exist_ok=True, mode=0o700)
        if not state.is_dir():
            raise ValueError('State path must be a directory')
        state.chmod(0o700)
        # Create/open the database with a restrictive umask even on systems
        # whose default umask permits group or other access.
        prior_umask = os.umask(0o177)
        try:
            self.db = sqlite3.connect(self.path, timeout=5, isolation_level=None)
        finally:
            os.umask(prior_umask)
        try:
            self.path.chmod(0o600)
            self.db.row_factory = sqlite3.Row
            self.db.execute('PRAGMA foreign_keys=ON')
            self.db.execute('PRAGMA busy_timeout=5000')
            self.db.executescript('''
                CREATE TABLE IF NOT EXISTS projects (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 1 AND 200),
                    name_key TEXT NOT NULL,
                    root_path TEXT NOT NULL,
                    source_repository TEXT NOT NULL,
                    source_common_dir TEXT NOT NULL,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS project_paths (
                    canonical_path TEXT PRIMARY KEY,
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    kind TEXT NOT NULL CHECK(kind IN ('root','source','workspace'))
                );
                CREATE TABLE IF NOT EXISTS project_workspaces (
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    harness TEXT NOT NULL COLLATE NOCASE
                        CHECK(length(trim(harness)) BETWEEN 1 AND 80),
                    path TEXT NOT NULL UNIQUE,
                    common_dir TEXT NOT NULL,
                    PRIMARY KEY(project_id, harness)
                );
                -- #885 : espaces typés (git|folder|external) par projet, compatibles multi-domaines #653.
                CREATE TABLE IF NOT EXISTS project_spaces (
                    project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
                    name TEXT NOT NULL CHECK(length(trim(name)) BETWEEN 1 AND 64),
                    kind TEXT NOT NULL CHECK(kind IN ('git','folder','external')),
                    path_or_uri TEXT NOT NULL,
                    encrypted INTEGER NOT NULL DEFAULT 0 CHECK(encrypted IN (0, 1)),
                    PRIMARY KEY(project_id, name)
                );
                -- #416 : catalogue transversal (personas, gabarits), copie par projet
                -- (gabarits + affectations), journal des propositions appliquées.
                -- Tables ajoutées : aucune ligne existante n'est touchée.
                CREATE TABLE IF NOT EXISTS workflow_catalog (
                    kind TEXT NOT NULL CHECK(kind IN ('persona','project_template','cycle_template')),
                    id TEXT NOT NULL,
                    body TEXT NOT NULL,
                    version INTEGER NOT NULL CHECK(version >= 1),
                    sha256 TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY(kind, id)
                );
                CREATE TABLE IF NOT EXISTS project_workflows (
                    project_id TEXT PRIMARY KEY REFERENCES projects(id) ON DELETE CASCADE,
                    body TEXT NOT NULL,
                    version INTEGER NOT NULL CHECK(version >= 1),
                    sha256 TEXT NOT NULL,
                    updated_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
                CREATE TABLE IF NOT EXISTS workflow_journal (
                    seq INTEGER PRIMARY KEY AUTOINCREMENT,
                    scope TEXT NOT NULL,
                    target TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    sha256 TEXT NOT NULL,
                    warnings TEXT NOT NULL,
                    unchecked TEXT NOT NULL,
                    before TEXT,
                    after TEXT NOT NULL,
                    applied_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                );
            ''')
            # SQLite NOCASE folds ASCII only. Keep a Python Unicode casefold key,
            # and migrate prototype databases transactionally without dropping rows.
            self.db.execute('BEGIN IMMEDIATE')
            try:
                columns = {row['name'] for row in self.db.execute('PRAGMA table_info(projects)')}
                if 'name_key' not in columns:
                    self.db.execute('ALTER TABLE projects ADD COLUMN name_key TEXT')
                    rows = self.db.execute('SELECT id,name FROM projects ORDER BY id').fetchall()
                    keys = {}
                    for row in rows:
                        key = self._name_key(row['name'])
                        if key in keys:
                            raise ValueError('Existing project names collide under Unicode casefold; rename one before migration')
                        keys[key] = row['id']
                        self.db.execute('UPDATE projects SET name_key=? WHERE id=?', (key, row['id']))
                self.db.execute('CREATE UNIQUE INDEX IF NOT EXISTS project_name_key_unique ON projects(name_key)')
                # #327 : commande de vérification déclarée (JSON argv), NULL tant
                # qu'elle n'est pas déclarée ; ajout de colonne sans perte de ligne.
                columns = {row['name'] for row in self.db.execute('PRAGMA table_info(projects)')}
                if 'verify_command' not in columns:
                    self.db.execute('ALTER TABLE projects ADD COLUMN verify_command TEXT')
                # #885 : type d'espace principal ('git' par défaut, 'folder' hors Git).
                if 'workspace_kind' not in columns:
                    self.db.execute("ALTER TABLE projects ADD COLUMN workspace_kind TEXT NOT NULL DEFAULT 'git'")
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise
        except BaseException:
            self.db.close()
            raise

    def close(self):
        self.db.close()

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.close()

    def _project(self, row):
        if row is None:
            return None
        result = dict(row)
        result['workspace_kind'] = result.get('workspace_kind') or 'git'
        raw = result.pop('verify_command', None)
        try:
            result['verify'] = json.loads(raw) if raw else None
        except ValueError:
            result['verify'] = None
        result['workspaces'] = {
            item['harness']: item['path'] for item in self.db.execute(
                'SELECT harness,path FROM project_workspaces WHERE project_id=? ORDER BY harness',
                (result['id'],))
        }
        result['spaces'] = [
            {
                'name': item['name'],
                'kind': item['kind'],
                'path_or_uri': item['path_or_uri'],
                'encrypted': bool(item['encrypted']),
            }
            for item in self._optional_rows(
                'SELECT name,kind,path_or_uri,encrypted FROM project_spaces WHERE project_id=? ORDER BY name',
                (result['id'],))
        ]
        return result

    @staticmethod
    def _name_key(value):
        return unicodedata.normalize('NFC', value).casefold()

    @staticmethod
    def _name(value):
        if not isinstance(value, str) or not value.strip() or len(value.strip()) > 200:
            raise ValueError('Project name must contain 1 to 200 characters')
        return value.strip()

    def create(self, name, root, source_repository=None, *, workspace_kind='git', encrypted=False, spaces=None):
        """Create a project with a UUID; supports 'git' repos and non-Git 'folder' projects (#885)."""
        name = self._name(name)
        if workspace_kind not in ('git', 'folder'):
            raise ValueError("workspace_kind must be 'git' or 'folder'")
        if workspace_kind == 'folder':
            candidate = Path(root).expanduser()
            if candidate.is_symlink():
                raise ValueError('Folder project root must not be a symlink')
            root_path = _directory(root, 'Project root')
            source_path = ''
            common = ''
            import super_team_model
            raw_spaces = list(spaces) if spaces is not None else [
                {'name': 'main', 'kind': 'folder', 'path_or_uri': root_path, 'encrypted': bool(encrypted)}
            ]
            validated_spaces = [self._validate_space_entry(item) for item in raw_spaces]
        else:
            if not source_repository:
                raise ValueError('Source repository is required for git projects')
            root_path = _directory(root, 'Project root')
            source_path = _directory(source_repository, 'Source repository')
            top, common = _git_info(source_path, 'Source repository')
            if top != source_path:
                raise ValueError('Source repository must be the canonical Git worktree root')
            validated_spaces = [self._validate_space_entry(item) for item in (spaces or ())]
        project_id = str(uuid.uuid4())
        try:
            self.db.execute('BEGIN IMMEDIATE')
            self.db.execute(
                'INSERT INTO projects(id,name,name_key,root_path,source_repository,source_common_dir,workspace_kind) '
                'VALUES(?,?,?,?,?,?,?)',
                (project_id, name, self._name_key(name), root_path, source_path, common, workspace_kind))
            # Root and source often name the same directory. Reserve the path
            # once in that case, while still reserving both distinct paths.
            paths = [(root_path, 'root')]
            if source_path and source_path != root_path:
                paths.append((source_path, 'source'))
            for path, kind in paths:
                self.db.execute('INSERT INTO project_paths(canonical_path,project_id,kind) VALUES(?,?,?)',
                                (path, project_id, kind))
            for space in validated_spaces:
                self.db.execute(
                    'INSERT INTO project_spaces(project_id,name,kind,path_or_uri,encrypted) VALUES(?,?,?,?,?)',
                    (project_id, space['name'], space['kind'], space['path_or_uri'], 1 if space['encrypted'] else 0))
            self.db.commit()
        except sqlite3.IntegrityError as exc:
            self.db.rollback()
            message = 'Project name is already registered' if 'projects.name' in str(exc) or 'project_name_key_unique' in str(exc) else 'Project path is already registered'
            raise ValueError(message) from exc
        except BaseException:
            self.db.rollback()
            raise
        return self.get(project_id)

    def _validate_space_entry(self, space):
        import super_team_model
        clean = super_team_model.validate_space(space)
        if clean['kind'] == 'folder':
            candidate = Path(clean['path_or_uri']).expanduser()
            if candidate.is_symlink():
                raise ValueError('Folder space path must not be a symlink')
            clean['path_or_uri'] = _directory(clean['path_or_uri'], 'Folder space')
        elif clean['kind'] == 'git':
            repo_path = _directory(clean['path_or_uri'], 'Git space')
            top, _ = _git_info(repo_path, 'Git space')
            if top != repo_path:
                raise ValueError('Git space must be the canonical Git worktree root')
            clean['path_or_uri'] = repo_path
        return clean

    def set_space(self, project_id, space):
        """Ajoute ou met à jour un espace nommé (git|folder|external) sur un projet (#885)."""
        clean = self._validate_space_entry(space)
        try:
            self.db.execute('BEGIN IMMEDIATE')
            if self.db.execute('SELECT 1 FROM projects WHERE id=?', (str(project_id),)).fetchone() is None:
                raise ValueError('Unknown project')
            self.db.execute(
                'INSERT INTO project_spaces(project_id,name,kind,path_or_uri,encrypted) VALUES(?,?,?,?,?) '
                'ON CONFLICT(project_id,name) DO UPDATE SET kind=excluded.kind, '
                'path_or_uri=excluded.path_or_uri, encrypted=excluded.encrypted',
                (str(project_id), clean['name'], clean['kind'], clean['path_or_uri'], 1 if clean['encrypted'] else 0))
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return self.get(project_id)

    def remove_space(self, project_id, space_name):
        """Retire un espace nommé d'un projet sans toucher aux fichiers sur disque (#885)."""
        if not isinstance(space_name, str) or not space_name.strip():
            raise ValueError('Space name required')
        try:
            self.db.execute('BEGIN IMMEDIATE')
            if self.db.execute('SELECT 1 FROM projects WHERE id=?', (str(project_id),)).fetchone() is None:
                raise ValueError('Unknown project')
            cursor = self.db.execute('DELETE FROM project_spaces WHERE project_id=? AND name=?',
                                     (str(project_id), space_name.strip()))
            if cursor.rowcount != 1:
                raise ValueError('Unknown space')
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return self.get(project_id)

    def list(self):
        """Return projects ordered by case-insensitive name and immutable ID."""
        return [self._project(row) for row in self.db.execute(
            'SELECT * FROM projects ORDER BY name_key,id')]

    def get(self, project_id):
        """Return a project by UUID, or ``None`` if it is not registered."""
        return self._project(self.db.execute('SELECT * FROM projects WHERE id=?',
                                             (str(project_id),)).fetchone())

    def rename(self, project_id, name):
        """Rename a project without changing its UUID; names remain unique."""
        name = self._name(name)
        try:
            self.db.execute('BEGIN IMMEDIATE')
            cursor = self.db.execute('UPDATE projects SET name=?,name_key=? WHERE id=?',
                                     (name, self._name_key(name), str(project_id)))
            if cursor.rowcount != 1:
                raise ValueError('Unknown project')
            self.db.commit()
        except sqlite3.IntegrityError as exc:
            self.db.rollback()
            raise ValueError('Project name is already registered') from exc
        except BaseException:
            self.db.rollback()
            raise
        return self.get(project_id)

    def set_verify(self, project_id, config):
        """Déclare (ou retire avec None) la commande de vérification du projet (#327).

        La configuration est validée par reprise_verify.validate_config : argv
        en liste (jamais une chaîne shell), cwd relatifs, délais bornés."""
        if config is not None:
            from reprise_verify import validate_config
            config = validate_config(config)
        try:
            self.db.execute('BEGIN IMMEDIATE')
            cursor = self.db.execute('UPDATE projects SET verify_command=? WHERE id=?',
                                     (json.dumps(config, ensure_ascii=False) if config is not None else None,
                                      str(project_id)))
            if cursor.rowcount != 1:
                raise ValueError('Unknown project')
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return self.get(project_id)

    # ---- #416 : catalogue et affectations (validation dans project_workflow) ----

    def _optional_rows(self, query, params):
        """Lecture tolérante : une base ouverte en lecture seule avant la migration n'a pas encore
        les tables #416 ; c'est « rien d'enregistré », pas une erreur."""
        try:
            return self.db.execute(query, params).fetchall()
        except sqlite3.OperationalError as exc:
            if 'no such table' in str(exc):
                return []
            raise

    def workflow_catalog_rows(self, kind):
        return [{'id': row['id'], 'body': json.loads(row['body']), 'version': row['version'], 'sha256': row['sha256']}
                for row in self._optional_rows('SELECT id,body,version,sha256 FROM workflow_catalog WHERE kind=? ORDER BY id', (kind,))]

    def project_workflow_row(self, project_id):
        rows = self._optional_rows('SELECT body,version,sha256 FROM project_workflows WHERE project_id=?', (str(project_id),))
        if not rows:
            return None
        return {'body': json.loads(rows[0]['body']), 'version': rows[0]['version'], 'sha256': rows[0]['sha256']}

    def workflow_journal(self, limit=50):
        return [dict(row, warnings=json.loads(row['warnings']), unchecked=json.loads(row['unchecked']))
                for row in self._optional_rows(
                    'SELECT seq,scope,target,version,sha256,warnings,unchecked,applied_at FROM workflow_journal '
                    'ORDER BY seq DESC LIMIT ?', (int(limit),))]

    def _journal(self, scope, target, version, sha256, warnings, unchecked, before, after):
        self.db.execute('INSERT INTO workflow_journal(scope,target,version,sha256,warnings,unchecked,before,after) '
                        'VALUES(?,?,?,?,?,?,?,?)',
                        (scope, target, version, sha256, json.dumps(warnings, ensure_ascii=False),
                         json.dumps(unchecked, ensure_ascii=False),
                         None if before is None else json.dumps(before, ensure_ascii=False),
                         json.dumps(after, ensure_ascii=False)))

    def apply_workflow_catalog(self, kind, entry_id, base_version, body, sha256, warnings, unchecked, before):
        """Écrit une entrée du catalogue si sa version n'a pas bougé depuis la proposition."""
        try:
            self.db.execute('BEGIN IMMEDIATE')
            row = self.db.execute('SELECT version FROM workflow_catalog WHERE kind=? AND id=?', (kind, entry_id)).fetchone()
            current = row['version'] if row else 0
            if current != base_version:
                raise ValueError('Proposition périmée : le catalogue a changé depuis (version %d, attendue %d)' % (current, base_version))
            self.db.execute('INSERT INTO workflow_catalog(kind,id,body,version,sha256) VALUES(?,?,?,?,?) '
                            'ON CONFLICT(kind,id) DO UPDATE SET body=excluded.body, version=excluded.version, '
                            'sha256=excluded.sha256, updated_at=CURRENT_TIMESTAMP',
                            (kind, entry_id, json.dumps(body, ensure_ascii=False), current + 1, sha256))
            self._journal('catalog:' + kind, entry_id, current + 1, sha256, warnings, unchecked, before, body)
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return current + 1

    def remove_workflow_catalog(self, kind, entry_id, base_version, sha256, warnings, before):
        """Retire l'entrée enregistrée (#516) : le défaut livré reprend sa place s'il existe."""
        try:
            self.db.execute('BEGIN IMMEDIATE')
            row = self.db.execute('SELECT version FROM workflow_catalog WHERE kind=? AND id=?', (kind, entry_id)).fetchone()
            current = row['version'] if row else 0
            if current != base_version or current == 0:
                raise ValueError('Proposition périmée : le catalogue a changé depuis (version %d, attendue %d)' % (current, base_version))
            self.db.execute('DELETE FROM workflow_catalog WHERE kind=? AND id=?', (kind, entry_id))
            self._journal('catalog:' + kind, entry_id, current + 1, sha256, warnings, [], before, None)
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return current + 1

    def apply_project_workflow(self, project_id, base_version, body, sha256, warnings, unchecked, before):
        """Écrit la copie du projet si sa version n'a pas bougé depuis la proposition (anti-TOCTOU)."""
        try:
            self.db.execute('BEGIN IMMEDIATE')
            if self.db.execute('SELECT 1 FROM projects WHERE id=?', (str(project_id),)).fetchone() is None:
                raise ValueError('Unknown project')
            row = self.db.execute('SELECT version FROM project_workflows WHERE project_id=?', (str(project_id),)).fetchone()
            current = row['version'] if row else 0
            if current != base_version:
                raise ValueError('Proposition périmée : le projet a changé depuis (version %d, attendue %d)' % (current, base_version))
            self.db.execute('INSERT INTO project_workflows(project_id,body,version,sha256) VALUES(?,?,?,?) '
                            'ON CONFLICT(project_id) DO UPDATE SET body=excluded.body, version=excluded.version, '
                            'sha256=excluded.sha256, updated_at=CURRENT_TIMESTAMP',
                            (str(project_id), json.dumps(body, ensure_ascii=False), current + 1, sha256))
            self._journal('project', str(project_id), current + 1, sha256, warnings, unchecked, before, body)
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise
        return current + 1

    def associate_workspace(self, project_id, harness, workspace):
        """Record an existing linked worktree or independently cloned workspace.

        Repeating the identical assignment is idempotent. A different path for
        the same harness slot, or a path already owned by another project, is
        rejected. The project's source path may be selected as the workspace.
        """
        if not isinstance(harness, str) or not harness.strip() or len(harness.strip()) > 80:
            raise ValueError('Harness name must contain 1 to 80 characters')
        harness = harness.strip()
        workspace_path = _directory(workspace, 'Workspace')
        workspace_top, common = _git_info(workspace_path, 'Workspace')
        if workspace_top != workspace_path:
            raise ValueError('Workspace must be the canonical Git worktree root')
        try:
            self.db.execute('BEGIN IMMEDIATE')
            project = self.db.execute('SELECT source_repository,source_common_dir,workspace_kind FROM projects WHERE id=?',
                                      (str(project_id),)).fetchone()
            if project is None:
                raise ValueError('Unknown project')
            if (project['workspace_kind'] or 'git') != 'git':
                raise ValueError('Git workspace association requires a git project; use project-space-add for folder projects')
            if common != project['source_common_dir']:
                # Distinct clones have distinct common directories. An explicit
                # operator assignment is allowed only when both local repositories
                # name exactly the same configured origin (no network or fetch).
                source_origin = _git_origin(project['source_repository'], 'Source repository')
                workspace_origin = _git_origin(workspace_path, 'Workspace')
                if not source_origin or source_origin != workspace_origin:
                    raise ValueError('Workspace and source repository differ in Git common-dir and origin')
            existing = self.db.execute('SELECT path,common_dir FROM project_workspaces WHERE project_id=? AND harness=?',
                                        (str(project_id), harness)).fetchone()
            if existing:
                if existing['path'] != workspace_path or existing['common_dir'] != common:
                    raise ValueError('Harness already has a different workspace for this project')
                self.db.commit()
                return self.get(project_id)
            path_owner = self.db.execute('SELECT project_id FROM project_paths WHERE canonical_path=?',
                                         (workspace_path,)).fetchone()
            if path_owner and path_owner['project_id'] != str(project_id):
                raise ValueError('Workspace path is already registered')
            # Source (and, if identical, project root) is a valid workspace
            # for this project; do not create a contradictory second claim.
            if not path_owner:
                self.db.execute('INSERT INTO project_paths(canonical_path,project_id,kind) VALUES(?,?,?)',
                                (workspace_path, str(project_id), 'workspace'))
            self.db.execute('INSERT INTO project_workspaces(project_id,harness,path,common_dir) VALUES(?,?,?,?)',
                            (str(project_id), harness, workspace_path, common))
            self.db.commit()
        except sqlite3.IntegrityError as exc:
            self.db.rollback()
            raise ValueError('Workspace path or harness assignment is already registered') from exc
        except BaseException:
            self.db.rollback()
            raise
        return self.get(project_id)
