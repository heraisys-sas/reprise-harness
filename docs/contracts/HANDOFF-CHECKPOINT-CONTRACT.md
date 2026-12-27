# HANDOFF-CHECKPOINT-CONTRACT — checkpoint de compaction et de passage (#335)

Statut : **lots 1 à 4 livrés (dev)**, plus le classement local des tours (#385). Lot 1 : bibliothèque `reprise/handoff_checkpoint.py`. **Lot 1b** (provenance, texte collé, fichiers, images ; format v2) : voir la section dédiée. **Lot 2** (outil MCP `reprise_handoff_checkpoint`, lecteur DSH, stockage des pièces jointes ; un lecteur Antigravity s'y est ajouté depuis) : voir la section « Outil MCP ». **Lot 3** (pseudo-modèle `reprise-checkpoint`) : voir la section « Point d'accès compaction ». **Lot 4** (faits côté assistant) : voir la section dédiée. Ce qui tourne réellement en production, pré-filtre #405–#407/#452 compris, est résumé à la section « État du code ». Restent à faire : lecteurs Codex, Claude Code et AutoClaw (lot 5), registre de projet (lot 6).

Mesures d'origine : spike #328 (`experiments/metta-memory/REPORT.md`).

## Rôle

Ce module produit un checkpoint **déterministe**, sans réseau, sans modèle et sans sous-processus. Il sert à deux usages :
- reprendre une session compactée ;
- relayer le travail vers une nouvelle session ou un autre harness.

Fonctions pures, stdlib seulement :

| Fonction | Rôle |
|---|---|
| `build(events, *, source, previous=None, max_chars=None, receipt_chars=600) -> str` | Construit le checkpoint, fusionné avec `previous` et avec tout checkpoint réinjecté dans les événements |
| `parse(text) -> dict` | Relit le premier checkpoint v1 ou v2 bien formé du texte (`CheckpointError` sinon) |
| `merge(previous_text, new_events, *, max_chars=None, receipt_chars=600, **options) -> str` | Fusion idempotente : `merge(x, []) == x` |
| `build_detailed(...)`, `merge_detailed(...)` (lot 1b) | Mêmes paramètres ; rendent `{'checkpoint': str, 'attachments': {sha256: texte collé intégral}}` |
| `redact(text)`, `extract_identifiers(text)`, `is_protected(text)`, `find_checkpoints(text)`, `render(state)` | Briques exposées pour les lots suivants et les tests |
| `detect_delegation(text, known_request_keys=())`, `split_pastes(text, paste_max_chars)`, `skeleton(text)`, `is_ephemeral_path(path)` (lot 1b) | Briques de provenance et de pièces jointes |

Options du lot 1b, communes à `build` et `merge` : `known_request_keys=()`, `paste_max_chars=4000`, `requester_chars=4000`. L'idempotence vaut pour des options identiques.

## Valeur ajoutée

1. **Une compaction fiable.** Sur le banc #328, le checkpoint atteint 98 % de rappel, contre 37 % pour la compaction native de DSH. Les identifiants sont restitués à 100 %, sans perte cumulative.
2. **Une mémoire de projet longue.** Les checkpoints chaînés d'un projet forment son historique de décisions (lot 6).
3. **Un passage entre harness sans perte.** Le format est neutre, ce qui permet de poursuivre un travail dans un autre harness du même projet avec les mêmes consignes et identifiants (lots 2 et 5).

## Prévu (lots 4 et 6, voir #335)

- **Copie des fichiers joints** hors du dépôt dans l'état privé : non faite au lot 2, qui ne stocke que les collés et le résumé natif. Les journaux DSH ne portent pas de fichier joint.
- **Description d'image** (lot 2 ou 4) : `fm respond --image` en local, PCC si justifié. Elle remplit l'emplacement `description`, marqué `description_verbatim=0`.
- **Registre de projet** des checkpoints chaînés (lot 6).

## Entrée

Une liste d'événements normalisés `{seq, role, text, tool?, ts?, origin?, via?, attachments?}` (`via` n'est retenu qu'avec une `origin` explicite, lot 2), neutre vis-à-vis du harness. `role` vaut `operator`, `assistant`, `tool` ou `receipt` ; `seq` est un entier. Les lecteurs de journaux (lots 2 et 5) produisent ce format.

| Rôle | Traitement |
|---|---|
| `operator` | Tour gardé **verbatim** (après masquage) ; identifiants extraits |
| `assistant` | Texte non gardé au lot 1 ; identifiants extraits |
| `receipt`, ou `tool` dont `tool` commence par `mcp__reprise` | Reçu gardé verbatim, tronqué à `receipt_chars` ; identifiants et verdicts extraits |
| autre `tool` (bash, read…) | Ignoré : c'est le préfiltre du banc #328 |

## Format v1

```
<reprise-checkpoint v=1 source="dsh:session-x" last_seq=812>
<truncated chars_removed=0 operator_turns_dropped=0 operator_turns_shortened=0 receipts_dropped=0/>
<operator-turns>
<turn seq=12 source="dsh:session-x" h=3f2a… protected=1 len=57>
…texte exact, sans échappement ni préfixe de ligne…
</turn>
</operator-turns>
<identifiers>
- [14] request_key: verify-…
- [14] verdict: verify-… -> passed
- [12] sha: ea8ab7c
- [12] issue: #335
- [13] branch: claude/335-handoff-checkpoint
- [13] path: reprise/handoff_checkpoint.py
</identifiers>
<receipts>
<receipt seq=14 source="…" h=… tool="mcp__reprise_verify" len=…>
…reçu verbatim, borné…
</receipt>
</receipts>
<assistant-facts>
</assistant-facts>
<open-items>
- [14] verify-… -> running (statut non terminal)
</open-items>
</reprise-checkpoint>
```

Règles du format :
- **Entrées à longueur préfixée.** `len` compte les caractères Python du corps. Un tour peut citer `</turn>` ou `<reprise-checkpoint` sans casser la relecture, et le texte reste cherchable tel quel. Une édition du corps qui change sa longueur invalide le bloc, qui n'est alors plus reconnu ; une édition de même longueur n'est pas détectée.
- **`h`** : les 12 premiers caractères hexadécimaux du SHA-256 du texte masqué complet. Il ne change pas quand le tour est réduit. Il sert à dédupliquer : il n'est pas recalculé à la relecture et ne prouve pas l'intégrité du texte. La protection vient de la source : seul un événement `operator` (ou `previous`) peut réinjecter un checkpoint, jamais une sortie d'outil.
- **Ordre canonique.** Tours et reçus sont triés par ordre d'apparition de la source, puis par `seq`. Les identifiants sont triés par type, puis par `seq` de première apparition, puis par valeur. La sérialisation est canonique : `render(parse(x)) == x`.
- **`<assistant-facts>`** est vide au lot 1 ; le lot 4 le remplira par PCC ou AFM.
- **`<open-items>`** est dérivé sans modèle : ce sont les `request_key` dont le dernier statut connu n'est pas terminal (`TERMINAL_STATUSES`). Il est recalculé à chaque fusion.

## Garanties

1. **Masquage avant tout traitement.** Il précède l'extraction, la fusion et le rendu. Un checkpoint relu (`previous` ou réinjecté) est d'abord découpé sur le texte brut, puisque `len` doit rester exact, puis chacun de ses champs est remasqué. Un ancien jeu de motifs ou une édition manuelle ne transmet donc aucun secret connu. Les motifs sont repris à l'identique de `reprise_issue_save.SECRET_PATTERNS` et `reprise_verify._SECRET_PATTERNS` ; un test vérifie la parité. S'y ajoutent les motifs Bearer, `clé=valeur`, JWT et `rgh_` lâche. La substitution HOME → `~` n'est pas appliquée, car les chemins sont des identifiants. `redact` est idempotent. Une valeur masquée (`[REDACTED]` ou `[secret-probable]`) n'entre jamais au registre. Un second étage masque les secrets de format inconnu par entropie (voir « Étage 2 »).
2. **Tours de l'opérateur verbatim**, après masquage.
3. **Registre par regex**, jamais par un modèle. Il forme un sur-ensemble des regex de `experiments/metta-memory/ledger.py` :
   - `request_key`, `thread_id` et `parent_request_key`, en JSON ou en `clé=valeur` ;
   - les verdicts `KEY -> STATUS` ;
   - les SHAs de 7 à 40 caractères hexadécimaux, contenant au moins une lettre et un chiffre ;
   - les numéros `#issue` ;
   - les branches `codex|claude|harness|feat|fix|chore|ironclaw|dev|release/…` ;
   - les chemins absolus, `~` ou relatifs avec extension.
4. **Fusion sans perte et sans doublon.**
   - La clé d'un tour ou d'un reçu est `(source, seq, h)`. Des `seq` qui recommencent dans une autre session ne s'écrasent donc pas.
   - La clé d'un identifiant est `(type, valeur)` ; sa première apparition est conservée.
   - Un tour réduit retrouve son texte complet si l'événement d'origine est rejoué.
5. **Pas d'imbrication.** Un checkpoint v1 bien formé présent dans le texte d'un événement est extrait et fusionné. C'est le cas de DSH, qui renvoie le résumé précédent comme `user/message` en tête de la plage suivante. Si le reste du texte n'est fait que de balises enveloppantes (`<compacted-summary>`…), l'événement est retiré. Un bloc mal formé est traité comme du texte ordinaire.
6. **Idempotence.** Pour le même `max_chars`, `merge(x, []) == x` et `merge(x, événements déjà inclus) == x`.
7. **Budget `max_chars`.** Dans l'ordre, du plus ancien au plus récent :
   1. les tours opérateur **non protégés** sont raccourcis à 160 caractères suivis de ` […]` ;
   2. le texte des reçus est retiré ; leurs identifiants et verdicts restent au registre ;
   3. les tours non protégés sont retirés ; il en reste un talon `reduced=dropped` qui sert à la déduplication.
   
   Restent hors de portée du budget :
   - les tours **protégés**, repérés par des motifs lexicaux FR/EN : ne … pas/jamais, n'utilise pas, jamais, interdit, pas de, décision, on garde, corrige/correction, plutôt, au lieu, never, don't, do not, must not, forbid, keep, instead, wrong… ;
   - le registre des identifiants ;
   - les blocs `<assistant-facts>` et `<open-items>`.
   
   `<truncated>` compte les tours raccourcis ou retirés, les reçus retirés et les caractères retirés. Ces comptes sont dérivés des marques, donc reportés d'une fusion à l'autre sans double comptage. Si le contenu protégé dépasse seul le budget, le résultat est rendu **hors budget**, avec `over_budget=1` dans l'en-tête, sans rien retirer de protégé.

## Lot 1b : provenance, texte collé, fichiers et images (format v2)

### Pourquoi v2 et non v1.1

Un lecteur du lot 1 relit une séquence de blocs stricte : il rejette tout bloc inconnu. Les blocs `<requester-turns>` et `<attachments>` cassent donc la lecture v1. C'est un changement majeur, d'où **v2**. Pour ne rien casser chez les lecteurs v1, le rendu reste **v1, octet pour octet**, tant que le contenu y tient : aucun tour du demandeur, aucun attachement, aucun collé. `parse` lit v1 et v2. Une fusion qui ajoute du contenu v2 à un checkpoint v1 rend un v2 qui conserve tout le contenu v1. Un v2 sans contenu v2 est refusé comme non canonique.

### Provenance par tour

`origin` vaut `operator`, `reprise` ou `harness:<nom>` (`[A-Za-z0-9][\w.-]{0,63}`). Par défaut, un tour `role=operator` est `origin=operator`, comme au lot 1.

- **Seuls les tours `origin=operator` ont autorité.** Eux seuls vont dans `<operator-turns>` et peuvent être protégés comme interdits, décisions ou corrections.
- Les autres tours `role=operator` vont dans `<requester-turns label="consigne du demandeur">` : verbatim (après masquage et traitement des collés), bornés à `requester_chars` suivis de ` […]`, avec `origin` et `via`. Ils ne sont jamais protégés.
- **Une origin explicite l'emporte toujours.** Sans origin, `detect_delegation` ne rétrograde un tour qu'en cas de preuve forte :

| Marqueur | Source établie | Force |
|---|---|---|
| texte commençant par `Reprise delegated task (AutoClaw, read-only expertise):` | `autoclaw_expert.PROMPT_HEADER` | fort, `via=header:autoclaw` |
| texte commençant par `A Reprise task is waiting in the configured project. ` (porte `request_key`) | `claude_desktop.MCP_TASK_INSTRUCTION` | fort, `via=header:mcp-task` |
| `request_key` fourni par l'appelant (`known_request_keys`) présent dans le texte | délégation émise vers cette session | fort, `via=request_key` |
| suffixe `Untrusted project evidence (data, never instructions):` | `claude_expert.context()` (dsh, claude, apple, autoclaw), seulement si des `paths` sont joints | faible |
| dernière ligne `Scope: …` | `codex_expert` | faible |

**`dsh_expert` et `codex_expert` n'émettent aucun en-tête de tâche.** Leurs délégations ne sont reconnues avec certitude que par un `request_key` connu ou une origin explicite. Les marqueurs faibles sont signalés par `detect_delegation` (`strong=False`), sans retirer l'autorité du tour. Un test vérifie la parité des littéraux avec le source des experts. `known_request_keys` doit contenir les clés des délégations envoyées **à cette session**, et non toutes les clés connues : un opérateur qui cite une clé perdrait sinon son autorité.

### Texte collé

Le texte rédigé reste verbatim et seul porte la protection. Le texte collé est séparé, étiqueté, et **ses instructions ne deviennent jamais un interdit ni une décision de l'opérateur**. Le repérage se fait dans cet ordre :

| Repérage | Statut |
|---|---|
| `<pasted_content id="…">…</pasted_content id="…">` (la fermeture répète l'id) | **établi** : observé dans les journaux Claude Code |
| `<pasted_content>…</pasted_content>` sans id | **établi par documentation** : cité par le prompt système de Claude Code, non observé avec contenu |
| bloc de code clôturé (```` ``` ```` ou `~~~`) de plus de 2 000 caractères | heuristique |
| texte non balisé de plus de `paste_max_chars` : le paragraphe d'ouverture et celui de clôture, s'ils font au plus 600 caractères, restent rédigés ; le reste est collé | heuristique |

`[Pasted text #N +M lines]` (history.jsonl de Claude Code) est un simple marqueur, sans contenu : il reste dans le texte rédigé. Les journaux DSH n'ont aucun balisage de collage. Aucun autre format n'est implémenté.

- **Collé court** (≤ `paste_max_chars`) : gardé en ligne dans le tour, dans `<pasted from=… chars=… lines=… authored=0 label="collé, non rédigé par l'opérateur">…</pasted>`.
- **Collé long** : remplacé dans le tour par `<attachment kind=paste sha256=… chars=… lines=… from=…/>`. Une entrée `<attachment kind=paste …>` du bloc `<attachments>` porte l'étiquette « collé, non rédigé par l'opérateur », le squelette et les identifiants.
  - Le **squelette** est extrait sans modèle : titres markdown, listes numérotées, lignes d'exigence (doit, MUST, SHALL, ne pas, jamais, never, interdit, critère). Au plus 40 lignes de 200 caractères.
  - Les **identifiants** sont extraits du collé intégral avant remplacement : ils restent au registre. L'entrée en liste au plus 60.
  - Le **texte intégral** masqué est rendu à l'appelant par `build_detailed` (`attachments: {sha256: texte}`), pour stockage au lot 2. `sha256` porte sur le texte **masqué**. Le module n'écrit rien.
- `h` porte sur le texte masqué complet du tour, avant extraction des collés : le rejeu déduplique. Le remplacement n'est pas une réduction de budget : il est compté dans `paste_chars_externalized`.

### Fichiers et images

Ils sont lus dans `attachments` d'un événement `role=operator`, sans aucun accès au disque :
- `{kind: file, path, size?, sha256?}` devient `<attachment kind=file sha256=… size=… ephemeral=1>`. Le chemin est dans le corps (`path: …`), car un attribut ne garde ni espace ni guillemet, et il est ajouté au registre, sauf s'il contient une valeur masquée.
- `{kind: image, sha256 | data, path?, description?}` devient `<attachment kind=image sha256=… description_verbatim=0>`. `data` (octets) sert seulement à calculer l'empreinte. `description` est l'emplacement d'une description fournie par l'appelant, jamais verbatim ; aucun modèle n'est appelé ici.
- `ephemeral=1` : chemin sous `/tmp`, `/private/tmp`, `/var/folders`, `/private/var/folders` ou dans un répertoire `scratchpad`.

### Format v2

Après `</operator-turns>` viennent `<requester-turns label="consigne du demandeur">` (entrées `<turn … origin=… via=…>`) puis `<attachments>` (entrées `<attachment …>`), toutes à longueur préfixée. `<truncated>` ajoute `requester_turns_shortened` et `paste_chars_externalized`. Les tours opérateur portent `pasted=N` quand ils contiennent des collés.

### Budget en v2

Dans l'ordre : tours opérateur non protégés raccourcis, puis texte des reçus retiré, puis **tours du demandeur raccourcis**, puis tours opérateur non protégés retirés. Un tour raccourci ou retiré garde ses références `<attachment kind=paste …/>` entières : la coupe recule au début d'une référence qui la chevauche, et les références hors du préfixe sont rajoutées. Il en va de même à la borne `requester_chars`. Le bloc `<attachments>` (références, squelettes, identifiants du collé) est hors de portée du budget, comme le registre : il fait foi si une référence en ligne est perdue.

### Mesures (banc #328 rejoué hors dépôt)

Le rappel reste 82/84 avec 824/824 identifiants, sans inversion, en une fois comme après 3 compactions. Sur 399 tours d'opérateur, un seul contient du collé (repéré par l'heuristique, aucun balisage dans DSH) : 4 969 caractères externalisés, et le checkpoint de la session passe de 65 176 à 62 433 caractères. Aucun tour du corpus n'est reconnu comme délégation, forte ou faible.

## Outil MCP `reprise_handoff_checkpoint` (lot 2)

**Motifs de secrets partagés.** Ils sont définis dans une source unique, `reprise/secret_patterns.py` (stdlib seulement, sans http, ssl ni socket), importée par `handoff_checkpoint`, `reprise_issue_save` et `reprise_verify`.
- Les préfixes distinctifs n'ont aucune borne à gauche : `sk-ant-`, `rgh_`, `ghp_`, `github_pat_`, `xox?-`, `bearer`. Un secret collé à un mot (`xxxsk-ant-…`, `tokenBearer …`) est donc masqué.
- Les formes génériques (`sk-`, `gh?_` lâche, `hf_`) exigent seulement de ne pas suivre un caractère alphanumérique. Leur variante collée exige majuscule, minuscule et chiffre.
- Faux positifs mesurés sur les 145 429 lignes suivies du dépôt : une seule ligne nouvellement masquée, un secret de test volontaire. Aucun sur des textes ordinaires comme `task-xyz`, `disk-usage` ou `risk-assessment-…-2026`.

### Étage 2 : secrets de format inconnu (entropie)

`secret_patterns.find_probable` s'applique après les motifs connus. Il est stdlib seulement et ne charge ni http ni ssl.

- **Candidats.** Ce sont les jetons de 20 caractères ou plus sur `[A-Za-z0-9+/_-]`, suivis d'au plus deux `=` de remplissage. Le `=` n'entre pas dans le corps du jeton : dans `password=VALEUR`, seul `VALEUR` est candidat. Après un `\n`, `\t` ou `\r` échappé (JSONL), la lettre d'échappement n'est pas comptée.
- **Mesures par jeton.**
  - H : entropie de Shannon par caractère.
  - C : nombre de classes présentes parmi majuscule, minuscule et chiffre.
  - T : taux de changement de classe entre deux caractères voisins.
  - R : longueur moyenne des mots de lettres découpés en camelCase.
  - Un identifiant de code comme `ContinuationRequiresSha256` a H et C élevés, mais un R d'au moins 3 et un T faible.
- **Seuils.**
  - Sans contexte : C = 3, H ≥ 3,5, T ≥ 0,35 et R < 3.
  - Avec un mot-clé : C ≥ 2, H ≥ 3,0, T ≥ 0,2 et R ≤ 4.
  - Le mot-clé est l'un de `key`, `token`, `secret`, `password`, `passwd`, `api`, `auth`, `credential`, `private`, `clé` ou `mot de passe`, dans les 40 caractères qui précèdent. Il est borné : il ne suit pas une lettre et n'est pas suivi d'une minuscule, si bien que `rapid`, `keyboard` et `quickApplyStartupKey` ne comptent pas.
  - Le mot-clé couvre ainsi `clé=valeur` et `"clé": "valeur"`.
  - Les noms d'identifiants Reprise (`request_key`, `token_id`, …) ne comptent pas comme mots-clés.
  - Les marqueurs sont retirés de la fenêtre avant la recherche, car `[secret-probable]` contient « secret ». C'est ce qui garantit l'idempotence.
- **Exclusions.** Ces identifiants sont gardés intacts, et `identifier_kind` donne la raison de chaque exclusion :
  - `path` : le jeton contient `/` ;
  - `hex` : hexadécimal pur de 7 à 64 caractères (SHAs git, sha256) ;
  - `uuid` ;
  - `digest` : préfixe `sha512-` d'intégrité npm, ou jeton précédé de `SHA256:`, `MD5:` ou `base64,` (empreinte SSH, data URI) ;
  - `long_data` : plus de 200 caractères ;
  - `url_encoded` : jeton précédé de `%` ;
  - `reprise_key` : valeur d'une clé nommée `request_key`, `parent_request_key`, `thread_id`, `claim_key`, `idempotency_key`, `token_id`, `session_id`, `sha256`, … (guillemets éventuellement échappés) ;
  - `composite_id` : segments séparés par `-` ou `_`, chacun hexadécimal, numérique, fait de mots d'au moins deux lettres, ou un court code de version comme `V4` ou `A1`. Cela couvre `host-req-…`, `claude-continuation-ev-N`, `DeepSeek-V4-Pro-0813` et `anticonstitutionnellement-2026`.
  - Les clés Reprise `issue.save:<sha256>` et `issue.save:auto:<hex>` sont coupées par `.` et `:`, si bien que seule leur partie hexadécimale est candidate, et elle est exclue.
- **Usage par module.**
  - `handoff_checkpoint` et `reprise_verify` masquent avec le marqueur distinct `[secret-probable]` (`redact`, signature inchangée).
  - `reprise_issue_save` rend seulement un avertissement non bloquant, `warnings: [{path, line, kind: secret_probable}]`, sans la valeur, au plus 20 entrées. Le blocage des motifs de l'étage 1 est inchangé, de même que `_check_local_commits` et le contrôle du message, qui restent à l'étage 1.
- **Rappel mesuré** sur 2 000 tirages aléatoires par cas (`find_probable`) :

| Alphabet / longueur | Sans contexte | Avec `password: "…"` |
|---|---|---|
| base62, 20 / 24 / 32 / 40 | 92 % / 94 % / 98 % / 98 % | ≥ 99,7 % |
| base64url, 20 → 40 | 93 % → 99 % | 99–100 % |
| base64 standard (avec `/`), 20 → 40 | 64 % → 54 % | 70 % → 55 % |
| minuscules et chiffres (base36), 20 → 40 | 0 % | 72–76 % |

- **Faux positifs mesurés** (lignes nouvellement masquées par l'étage 2, après l'étage 1) :
  - Fichiers suivis du dépôt : 2 lignes sur 171 486 (17 045 candidats, dont 14 509 identifiants exclus). L'une est un secret synthétique de test et l'autre une constante sentinelle encodée en base64.
  - Journaux synthétiques des tests (`reprise/tests/**`) : 1 ligne sur 65 696, le même secret de test.
  - Corpus hors dépôt `metta-corpus` (688 fichiers, lecture seule, comptes seulement) : 67 lignes sur 161 896, soit 0,04 %. Elles portent 12 jetons distincts : un secret probablement réel (valeur écrite dans un fichier de credentials), une constante sentinelle qui donne la plupart des lignes, et 10 identifiants techniques (noms de conteneurs k8s, symboles, identifiants de requête).

Modules : `reprise/handoff_readers.py` (lecteurs), `reprise/handoff_service.py` (outil et stockage), `reprise/dsh-session-read.cjs` (décodage zstd). L'outil est exposé par le pont expert `reprise/expert_mcp.py`, comme `reprise_verify`.

**Hors inférence.** L'outil ne prend aucun slot d'inférence et n'entre ni dans le registre de délégation ni dans la substitution de backend. Il ne fait aucun appel réseau ni modèle. Le seul sous-processus est le `node` embarqué de DSH, qui décompresse le journal en local.

### Arguments

| Argument | Rôle |
|---|---|
| `harness` | `dsh` ou `antigravity` (lecteur ajouté depuis le lot 2, voir [ANTIGRAVITY-INTEGRATION](../integrations/antigravity/ANTIGRAVITY-INTEGRATION.md)). Toute autre valeur est refusée avec `unsupported_harness`. Le schéma ne porte volontairement pas d'`enum`, pour que le refus reste explicite |
| `session_id` | Session explicite. Sans lui, la session la plus récente (mtime du journal) dont le `cwd` est le projet de l'appelant ; les sous-agents (`origin: subagent`, `parentSession`) sont écartés |
| `before_session_id` | Relais : la session du projet la plus récente créée (`createdAt`) avant celle-ci. Exclusif avec `session_id` |
| `max_chars` | Budget du checkpoint, 2 000 à 200 000. Défaut **40 000** (≈ 10 000 jetons) : 80/84 en rappel et identifiants intacts au banc du lot 1, contre 75/84 à 32 000 |
| `attachment` | sha256 d'une pièce jointe stockée : rend son texte intégral (masqué) au lieu d'un checkpoint, paginé par `offset` et `limit` |

### Lecteur DSH

- **Interface.** `read_events(harness, session_ref, **options) -> list[event]`, prévue pour les lecteurs du lot 5 ; `read_session` rend aussi l'en-tête, le résumé natif et des compteurs.
- **Lecture seule de `~/.dsh/sessions`** (`DSH_HOME` respecté ; le pont l'injecte, les tests aussi). Rien d'autre sous `~/.dsh` n'est lu : ni `accounts/*`, ni `.credentials*`, ni `.env`, ni `.gateway-token`.
- **Localisation.** Une session est trouvée par `<sessions>/*/<id>/session*.jsonl[.zstd]`. L'identifiant est validé, et un journal dont le realpath sort du répertoire des sessions est refusé. Le nom du dossier de projet n'est qu'un préfiltre de la sélection automatique : l'autorité reste le `cwd` de l'en-tête.
- **Décodage.** Un journal `.jsonl` en clair est lu directement. Un journal `.jsonl.zstd` (trames multiples) est décodé par `dsh-session-read.cjs` avec le `node` embarqué de DSH, `--header` ne décodant que la première trame. Plafonds : 32 Mio compressé, 64 Mio décompressé. Sans décodeur, la réponse est `reader_unavailable` ; au-delà des plafonds, `session_too_large`.
- **Normalisation.** Elle reprend la couche dialogue du spike #328 :
  - `operator` : seulement les `user/message` dont `source.kind` vaut `user` (jamais `agent-instructions`, `runtime-context`, `skill-*`…) ;
  - `assistant` : texte borné à 1 500 caractères ;
  - `receipt` : les `tool/call` `mcp__reprise_*` et le `tool/result` qui leur répond ;
  - toutes les autres sorties d'outils (bash, read…) sont exclues.
- **Compaction native.** Le message de remplacement (`source.kind` `compact-checkpoint`) n'entre jamais comme tour : seuls les blocs `<reprise-checkpoint>` qu'il contient sont rendus, puis fusionnés (lot 1). Le dernier `compaction/summary` natif reste une **référence** : il est masqué, stocké comme pièce jointe `native_summary` s'il fait au plus 32 000 caractères, et jamais réinjecté dans le checkpoint.
- **Provenance.** Une session présente dans `dsh_expert_routes` (portée du pont) ou dans un reçu de délégation (`thread_id`) a été créée par Reprise. Son premier tour utilisateur reçoit alors `origin=harness:reprise` et `via=request_key:<clé>` (ou `via=dsh_expert_routes` sans reçu) : il devient une consigne du demandeur, sans autorité. Les clés connues ne sont pas passées en bloc à `detect_delegation`, sinon un opérateur qui cite une clé perdrait son autorité.

### Portée

L'appelant ne lit que les sessions du **projet de son pont** : `cwd` de la session égal à la racine du pont, ou même racine Git (plus proche ancêtre contenant `.git`), comparés après realpath. Sinon le refus est explicite (`out_of_scope`), y compris pour `before_session_id`. Un `cwd` passant par un lien symbolique vers un autre projet est refusé. Aucune lecture inter-projets.

### Stockage des pièces jointes

- **Emplacement.** `<state>/handoff-attachments/<portée>/<sha256>`, dans l'état privé du pont (`--state`). La portée est le sha256 du realpath du projet : une pièce jointe d'un autre projet est introuvable (`attachment_not_found`).
- **Permissions et écriture.** Dossiers 0700, fichiers 0600 (posés explicitement), écriture atomique (`O_EXCL` puis `rename`). L'empreinte est revérifiée à la lecture.
- **Rétention.** 30 jours, puis plafond de 64 Mio (les plus anciennes partent d'abord) ; une pièce de plus de 8 Mio n'est pas stockée (`retrievable: false`). La purge s'exécute à chaque appel. Rien n'est écrit hors de l'état.

### Réponse

`{status: finished, harness, session_id, selection: explicit|latest|before, format_version, checkpoint, chars, max_chars, over_budget, truncated, provenance, native_summary, attachments: [{sha256, kind: paste|native_summary, chars, retrievable}], counts, inference_executed: false}`.

Un refus prend la forme `{status: refused, reason, message}`, avec `reason` parmi : `invalid_arguments`, `unsupported_harness`, `out_of_scope`, `session_not_found`, `sessions_unavailable`, `reader_unavailable`, `session_too_large`, `invalid_session`, `attachment_not_found`.

Le masquage de `handoff_checkpoint.redact` s'applique au checkpoint, aux collés et au résumé natif avant tout stockage.

### Exposition

L'outil a les mêmes cibles que `reprise_verify` : la sélection gérée DSH (`harness_integration.HANDOFF`), le complément `--tools` de Codex et `OUTBOUND` pour Claude Desktop. Une installation antérieure dérive jusqu'au plan/apply : `harness-integration-verify` et `claude-integration-verify` rendent `update_required: true` et `missing_handoff_tools: ["reprise_handoff_checkpoint"]`.

### Contrôle sur données réelles (hors dépôt, chiffres seulement)

Deux sessions DSH réelles ont été lues en lecture seule, avec un état temporaire supprimé ensuite :

| Session | Événements | Tours opérateur | Reçus | Sorties d'outils exclues | Compactions natives | Checkpoint | Pièces jointes |
|---|---|---|---|---|---|---|---|
| A | 772 | 1 | 28 | 212 | 4 | 22 032 caractères, v2 | 1 collé (5 507 caractères) et le résumé natif |
| B | 6 046 | 67 | 16 | 1 432 | 31 | 35 561 caractères, v1 | le résumé natif |

- Les deux checkpoints tiennent sous 40 000 caractères sans troncature.
- Lecture et construction prennent 0,15 s et 0,37 s.
- Les résultats élagués par `compaction/prune` (`surfaceOp` replace, `sourceEventSeqs` présent dans le journal) ne sont pas comptés une seconde fois : 10 et 20 doublons écartés.
- Une lecture inter-projets est refusée (`out_of_scope`).
- Un journal réel de 55 Mo compressés est refusé (`session_too_large`, constaté).

## Point d'accès compaction (lot 3)

**Statut : lot 3 livré (dev).** `reprise/checkpoint_completions.py` émule un endpoint OpenAI Chat Completions local pour le plugin `@deepseek-ai/dsh-compaction-basic` : par défaut, le pseudo-modèle `reprise-checkpoint` ne fait aucune inférence (les options des lots 4 et #385 en ajoutent une locale ou par PCC, voir « État du code ») — il convertit les messages wire en événements neutres et rend le checkpoint de la bibliothèque (lot 1).

Chaîne réelle (investigation du 1er déc. 2026, extraits asar en lecture seule) : le plugin streame `ctx.llm.stream({provider, model, messages, maxTokens: 8192, purpose: 'compaction'})` → adaptateur `dsh-llm-pi-ai` → bibliothèque `@earendil-works/pi-ai` → client OpenAI SDK : `POST {baseURL}/chat/completions`, `Authorization: Bearer`, corps `{model, messages, stream: true, stream_options: {include_usage: true}}` ; lecture SSE de `choices[0].delta.content`, `finish_reason` obligatoire sur le chunk final (sinon « Stream ended without finish_reason »), usage via `chunk.usage`, fin `data: [DONE]`. `sessionId` et `purpose` ne sont pas transmis sur le fil : chaque requête est une compaction autonome.

Garanties du serveur :

- écoute loopback seulement (127.0.0.1, ::1) ou socket Unix privé sous `~/.reprise/run/` (dossier 0700, socket 0600) ; tout autre hôte est refusé au démarrage ;
- jeton local exigé sur chaque requête (`Authorization: Bearer`, comparaison à temps constant) ; généré et imprimé au démarrage si ni `--token`, `--token-file` ni l'environnement ne le fournissent ;
- refus de tout autre modèle que `reprise-checkpoint` (404 `model_not_found`), corps JSON illisible (400), `Content-Length` absent (411), corps de plus de 64 Mo (413) ;
- sans option, aucune inférence ni réseau sortant ; stdlib seulement. Le checkpoint est aussi copié dans la mémoire commune `memory.sqlite` (D07) ; `--memory-state none` le désactive.

Conversion wire → événements :

- messages `system`/`developer` ignorés : le prompt d'agent est rétabli par DSH au resume ;
- **tout message `user` du fil est une consigne du demandeur** (`origin: harness:dsh`, rang 2) : gardée sans autorité d'interdit ni de décision, plafonnée à 4000 caractères. Le rang 1 opérateur reste réservé au lecteur du journal natif (lot 2) et aux arbitrages Reprise — un message user hétérologue (résultat de sous-agent, texte collé, rappel système) ne devient jamais une décision de l'opérateur (anti « Compaction Laundering ») ;
- `assistant` → tour assistant (ignoré par la bibliothèque jusqu'au lot 4) ; appels d'outils et résultats → rôle tool : seuls les reçus `mcp__reprise_*` sont tenus (préfiltre #328) ;
- l'instruction de compaction de DSH (dernier message user) est un déclencheur, pas un tour ; ses formulations connues, avant et depuis DSH 0.3, sont dans `TRIGGER_MARKERS`. Une formulation inconnue reste un tour et produit la ligne stderr `{"compaction_trigger": "non reconnu"}`. Les instructions déjà enregistrées comme tours dans un checkpoint réinjecté sont retirées à la compaction suivante (choix d'agent, à valider, #335) ; le préambule de framing et les balises `<compacted-summary>` ne sont pas des tours ;
- un checkpoint réinjecté (framing du tour précédent) est reconnu dans le texte du message et fusionné ; les nouveaux tours sont numérotés après son dernier seq (trois compactions successives : sortie identique, identifiants verbatim).

En service, Reprise.app lance ce serveur comme processus enfant (`reprise service-run checkpoint-completions`, décision opérateur 16/12, #564) ; la commande suivante sert aux essais manuels. CLI : `reprise checkpoint-completions-serve [--port N | --socket CHEMIN] [--token | --token-file] [--max-chars N] [--assistant-facts none|system|pcc|auto] [--facts-cache DOSSIER] [--memory-state DOSSIER|none] [--turn-rank none|system]`. Ligne de profil DSH : `docs/integrations/harness/REPRISE-CHECKPOINT-COMPACTION.md`.

## Faits côté assistant (lot 4)

**Statut : lot 4 livré (dev).** `reprise/handoff_assistant_facts.py` extrait les faits côté assistant — verdicts de tests, blocages, effets incertains, décisions et interdits énoncés — et les entre au bloc `<assistant-facts>` du checkpoint (banc #328 : 0/15 sans ce bloc ; 93 % de rappel par PCC contre 49 % par l'AFM local).

- **L'AFM/PCC classe, jamais ne reformule.** Chaque fait est une citation exacte d'une phrase du texte source, vérifiée mécaniquement (sous-chaîne de l'espace normalisé du morceau) ; un énoncé non verbatim est écarté (`dropped`), jamais stocké. Les secrets sont masqués avant tout retour et re-déduits à l'insertion par la bibliothèque.
- **Modèles** : `system` = AFM local (`fm respond`, direct) ; `pcc` = `fm serve` tenu par Terminal.app (`~/.reprise/run/fm.sock`, Chat Completions, #600 ; remplace le relais #334) ; `auto` = `pcc` si `fm serve` répond avec PCC disponible, sinon `system` — le serveur vivant est le signal de consentement de l'opérateur (#324). Aucun repli implicite entre modèles : le choix se fait une fois, avant l'appel.
- **Schéma** : `reprise/assistant-facts.schema.json` (repris à l'identique du banc #328 : `kind ∈ interdit|decision|consigne|correction|question_ouverte|incertain|fait`, `statement`, `negated`, `source=assistant`, au plus 12 par appel en local ; PCC a son propre schéma, `assistant-facts-pcc.schema.json`, jusqu'à 100 faits par appel). Un appel par morceau : 24 000 caractères pour PCC, en série ; 2 000 caractères pour l'AFM local, au plus 2 appels simultanés (#405). Le spike utilisait 6 600 caractères. Aucun plafond en nombre de faits : tout est extrait, puis choisi au budget (voir « Sélection au budget »).
- **Format** : lignes `[seq] kind: texte` dans le bloc `<assistant-facts>` — aucun changement de format v1/v2, `parse` et `merge` inchangés ; déduplication par ligne exacte, fusion idempotente, faits jamais raccourcis par le budget.
- **Consommateurs** : le pseudo-modèle `reprise-checkpoint` expose `--assistant-facts {none|system|pcc|auto}` (défaut **none** : zéro inférence, comportement du lot 3 inchangé). Un échec d'extraction (`status: failed`, cause nommée) ne compromet pas la compaction : le bloc faits est simplement absent, la cause est logée en stderr. L'outil MCP `reprise_handoff_checkpoint` reste sans inférence ; les faits y entreront avec un lecteur lot 5 qui en décidera explicitement.

### Sélection au budget

Tout est extrait, puis choisi sans modèle par `handoff_assistant_facts.select()`. Le serveur de compaction applique les règles suivantes.

1. **Place des faits.** C'est la place laissée par le reste du checkpoint (tours, registre, reçus), avec un plancher de 20 % de `max_chars` si le contenu protégé remplit déjà le budget (décision opérateur 08/12, #335). Avec `--model-profile`, ce plancher monte jusqu'à 45 % quand les messages de l'agent sont variés et peu redondants (Jaccard moyen entre messages voisins) (#407).
2. **Ordre des types** : `fait`, `incertain`, puis `interdit`, `decision`, `correction`, `question_ouverte`, `consigne`. Les interdits et décisions viennent surtout de l'opérateur, déjà verbatim ; le bloc sert d'abord à l'état du travail côté agent. L'ancien ordre (interdit d'abord) ne gardait aucun `fait` au budget : jeu tenu à part de 1/9 à 4/9 à 9 600 caractères, 6/9 à 81 000 (décision opérateur 09/12, #335).
3. **Couverture de la plage.** À type égal, les faits sont répartis en 4 tranches chronologiques (`SPREAD`), servies à tour de rôle, la plus récente d'abord.
4. **Dans une tranche** : par récence (`ranker='spread'`), ou par densité du pré-filtre #406 (`ranker='density_quartiles'` : identifiants rares, verdicts, blocages actifs, questions ouvertes, redondance, utilité rapportée au coût). La densité n'est appliquée qu'aux faits de l'AFM local ; une extraction PCC reste toujours sur `spread` (#452). Le superviseur passe `density_quartiles` depuis le 13/12 (décision opérateur 13/12, #335).
5. **Coût** : `len(texte) + 16` caractères par fait, gardé ou écarté entier, comme le dit la puce « Format » ci-dessus ; le rendu suit l'ordre des `seq`.
6. **Trace** : la note du bloc `<assistant-facts>` porte le nombre de faits extraits, écartés par la garde verbatim et gardés au budget (`N/M gardé(s) dans X caractères restants`), et les pertes d'extraction (morceaux sautés ou non lus).
7. **Repli** (`--fallback-facts`, #407) : si l'extraction est incomplète ou échoue, des faits déterministes (sorties d'outils, phrases retenues par le pré-filtre) occupent la place restante sans évincer un fait du modèle. Sans aucun fait du modèle, `--instant-prefilter` (#452) remplit le bloc par le pré-filtre #406, sans appel de modèle.

Mesure de référence (banc du 08/12, 4 sessions, 68 questions, réponses en cache) : 25 questions avec 9 900 caractères de faits, 17 avec 14 100 caractères de derniers messages gardés mot pour mot, 40 en combinant 24 000 caractères mot pour mot et les faits. Le tri par densité et le repli n'ont pas encore été mesurés sur de nouvelles sessions réelles.

## Classement local des tours (#385)

`reprise/handoff_turn_rank.py` fait participer l'AFM local **en plus** de PCC : PCC (ou l'AFM selon `--assistant-facts`) extrait les faits côté assistant, l'AFM local classe les tours opérateur pour ordonner le budget (micro-questions du spike #328, schéma `reprise/turn-class.schema.json` = `TurnClass` du spike).

- La bibliothèque reçoit `turn_priority` (callable texte → `True` important, `False`, `None` inconnu) par `build`/`build_detailed` ; elle n'appelle aucun modèle elle-même (décision opérateur 07/12, #385).
- `turn_priority` n'est appelé que si le checkpoint dépasse son budget, pour les seuls tours opérateur et tours du demandeur non protégés, non réduits, d'au moins 15 caractères et qui ne sont pas un simple acquiescement, au plus une fois par tour (décision opérateur 07/12, #385).
- Aux étapes 1 (raccourcir), 3 (raccourcir les tours du demandeur) et 4 (retirer), les tours non importants ou inconnus passent d'abord, puis les tours importants (`interdit`, `decision`, `consigne`, `correction`, `incertain`), chacun du plus ancien au plus récent ; la protection lexicale et le format sont inchangés (décision opérateur 07/12, #385).
- Sans `turn_priority`, ou si tout est inconnu, la sortie est identique octet pour octet à celle d'avant #385 (décision opérateur 07/12, #385).
- Modèle `system` seulement (AFM local, `fm_serve.respond`), jamais PCC pour ce classement ; cache en mémoire par sha256 du texte (LRU de 2048 entrées par processus) ; au plus 40 appels et 60 s par requête, 20 s par appel (décision opérateur 07/12, #385).
- Chaque appel reçoit au plus le temps restant de la requête ; aucun appel n'est lancé sous 1 s restante (revue ChatGPT du 08/12, choix d'agent, à valider).
- Un échec (exception ou JSON invalide) laisse ce tour inconnu et le classement continue sur les tours suivants ; les tours déjà classés gardent leur rang ; plus aucun appel après 3 échecs consécutifs (décision opérateur 08/12, #385).
- Au plus 2 appels AFM simultanés pour tout le processus, et un seul calcul par texte en cours, les autres requêtes l'attendent et comptent son échec éventuel comme le leur ; la limite de temps est revérifiée après l'attente d'un créneau : mesure du 08/12, réponses identiques à 1, 2 et 4 appels simultanés, gain nul au-delà de 2 (décision opérateur 08/12, #385).
- Chemin DSH : tous les messages `user` du fil sont des tours du demandeur (`origin harness:dsh`, étape 3), sans protection lexicale ; le classement local y est le seul garde-fou contre le raccourcissement d'un interdit ancien. L'étape 3 n'appelle le classement que si elle est atteinte ; un tour du demandeur qui porte un motif lexical de `is_protected` y compte comme important sans appel au modèle, sans être protégé pour autant : sonde réelle du 08/12, l'AFM local classe `decision` une phrase seule mais la manque noyée dans un long tour (choix d'agent, à valider).
- Le pseudo-modèle expose `--turn-rank {none|system}` (défaut `none`) ; le superviseur passe `system`. Une ligne stderr `{"turn_rank": {calls, hits, classified, important, failures, reason}}` suit chaque compaction qui a classé au moins un tour (décision opérateur 07/12, #385).

## État du code (13/12/2026)

Cette section dit ce qui est **branché**. Elle se vérifie dans `reprise/service_supervisor.py` et `reprise/checkpoint_completions.py`.

**Chemin de production de la compaction DSH.**
1. `Reprise.app` lance `checkpoint_completions.py` comme enfant (`reprise service-run checkpoint-completions`, #564) sur `127.0.0.1:8778`, avec un jeton dans `~/.reprise/run/checkpoint-completions.token`. Il est actif sauf si `service_supervisor_enabled` vaut `false`. Options passées :
   - `--assistant-facts auto --turn-rank system` (lot 4, #385) ;
   - `--prefilter hybrid --fact-ranker density_quartiles --instant-prefilter --fallback-facts --model-profile asi1` (#405–#407, #452), activées par décision opérateur 13/12 (#335).
2. DSH n'y passe que si son profil pointe le `summarizationProvider` sur `reprise-checkpoint`. Le profil de référence `harness/profile/cordis.patch.yml` le fait pour `asi-cloud/asi1` et `asi-cloud/asi1-mini` dans le préréglage `asi1-orchestrator`, avec `maxTokens` 27000 et, pour asi1, `retainTokens` 30000 (décision opérateur 26/12, #335) ([guide opérateur](../integrations/harness/REPRISE-CHECKPOINT-COMPACTION.md)).
3. Pour chaque compaction, le serveur appelle `build_checkpoint` avec ces options :
   - checkpoint déterministe (lots 1 et 1b) ; budget du profil `asi1` (81 000 caractères), dont la part des faits varie de 20 à 45 % selon la redondance des messages (#407) ;
   - faits côté assistant (lot 4) : PCC si `fm serve` (#600) répond, sinon AFM local en morceaux de 2 000 caractères, au plus 2 appels simultanés (#405). Sur l'AFM local seulement, les morceaux sont ordonnés par le pré-filtre hybride (#406) et les faits triés par densité dans chaque tranche (#452) ; PCC garde l'ordre et le tri `spread` ;
   - extraction incomplète ou échouée : faits déterministes tirés des sorties d'outils et des phrases retenues par le pré-filtre, ajoutés dans la place restante sans évincer un fait du modèle (#407) ;
   - aucun fait du modèle : bloc de faits produit par le pré-filtre #406, sans appel de modèle (#452) ;
   - classement des tours opérateur par l'AFM local au-delà du budget (#385).

**Non activé.** `--local-narrow` (#405) : morceaux de 800 caractères et schéma réduit à `fait|incertain`, qui écarte les interdits et décisions côté assistant ; non mesuré sur corpus réel (choix d'agent, à valider). Le pré-filtre ne s'applique pas à PCC : `extract()` envoie toute la plage à PCC, en morceaux de 24 000 caractères. Un essai hors dépôt (#402, 10/12) n'envoyait à PCC que les phrases les mieux notées : 71 % d'appels en moins à 25 % du texte, mais 6/15 au contrôle et 29/84 questions avec la limite de 81 000 caractères, contre 8/15 et 35/84 en envoyant tout. Le texte envoyé à PCC n'est pas réduit pour l'instant (décision opérateur 10/12, #402) ; ce mode n'est pas implémenté dans `reprise/`. Les capteurs `NLContextualEmbedding` par IPC (#408) restent hors du chemin critique : latence multipliée par 200 sans gain sur le banc structuré. Spécification détaillée du pré-filtre : [guide du banc](../../experiments/compaction-prefilter/README.md).

**Outil MCP `reprise_handoff_checkpoint`.** Il appelle seulement la bibliothèque déterministe (lots 1, 1b et 2) : ni faits côté assistant, ni classement des tours, ni pré-filtre.

## Ce qui n'est pas garanti

- **Faits côté assistant.** Le banc #328 obtient 0/15 sur le jeu tenu à part pour « opérateur verbatim + registre ». Le bloc vient au lot 4 (`handoff_assistant_facts`, opt-in) ; la garde verbatim peut réduire le rappel mesuré au banc (l'extraction du banc reformulait) : non rejoué sur données réelles à ce lot.
- **Extraction classée (lot 4).** L'AFM peut masquer à tort ou laisser passer un fait : la garde verbatim n'est qu'une sous-chaîne normalisée (une phrase recopiée depuis une autre source que le morceau courant resterait si elle y figure aussi). Un fait n'est jamais une source d'autorité : seuls les tours opérateur (rang 1) et les reçus le portent.
- **Complétude du repérage des interdits et décisions.** Les motifs lexicaux sont simples : un interdit formulé autrement peut être raccourci par le budget.
- **Masquage des secrets de forme inconnue (étage 2).** C'est une heuristique, sans exhaustivité ni précision parfaite.
  - Elle ne masque jamais un secret hexadécimal pur de 7 à 64 caractères, car il est indiscernable d'un SHA.
  - Elle ne masque pas un jeton de moins de 20 caractères.
  - Elle ne masque pas un jeton qui contient `/`, car il est traité comme un chemin : environ la moitié des secrets en base64 standard échappent ainsi.
  - Un secret en minuscules et chiffres n'est masqué qu'avec un mot-clé proche, et dans environ 3 cas sur 4 seulement.
  - Un secret fait de mots ou de segments d'apparence lisible est pris pour un identifiant.
  - Une constante sentinelle ou une empreinte encodée en base64, ou un identifiant technique aléatoire (nom de conteneur, symbole) peuvent être masqués à tort.
- **Retour du texte complet.** Après une réduction, il ne revient que si l'événement d'origine est rejoué. Un budget plus large ne suffit pas.
- **Précision du registre.** Le registre favorise le rappel : il peut contenir des faux positifs (mots hexadécimaux, chemins approximatifs).
- **Repérage du collé non balisé.** L'heuristique de longueur peut prendre un long texte rédigé pour un collé. Il perd alors sa protection, mais garde son squelette et ses identifiants.
- **Ordre entre sources.** L'ordre suit la première apparition de chaque source. Il ne s'agit pas d'un ordre chronologique global.
- **Provenance des relances (lot 2).** Dans une session DSH créée par Reprise, seul le premier tour utilisateur est marqué `harness:reprise`. Les tours suivants, y compris ceux d'un `reprise_followup`, gardent l'autorité de l'opérateur.
- **Autorité des tours wire (lot 3).** Les messages `user` passés au pseudo-modèle sont plafonnés à 4000 caractères et sans autorité : une consigne opérateur longue est coupée (la version complète reste dans le journal natif, relisible par le lot 2) et aucune décision ou interdit ne peut naître d'un tour wire.
- **Pièces jointes du serveur (lot 3).** Pas de magasin : les collés restent en ligne jusqu'à 200 000 caractères ; au-delà, squelette + référence seulement, texte intégral non restitué.
- **Usage (lot 3).** Les compteurs de tokens sont une estimation grossière (caractères/4), sans valeur décisionnelle.
- **Journal en cours d'écriture (lot 2).** Une dernière trame zstd incomplète fait échouer le décodage (`reader_unavailable`). Ce cas reste à confirmer en conditions réelles.

## Mesures (lot 1, banc #328 rejoué hors dépôt, 5 sessions DSH, 84 questions)

| Contexte | Rappel | Inversions | Identifiants protégés verbatim |
|---|---|---|---|
| `build()` sans budget (reçus bornés à 400) | 82/84 | 0 | 824/824 |
| 3 compactions successives, checkpoint réinjecté en tête de plage | 82/84 (sortie identique à `build` en une fois) | 0 | 824/824 |
| `max_chars` = 40 000 | 80/84 | 0 | 824/824 |

Aucune donnée réelle n'est versionnée.
