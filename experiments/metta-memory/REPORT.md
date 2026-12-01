# Spike #328 — compaction de contexte pour DeepSeek Harness : MeTTa (AtomSpace) vs référence sans MeTTa

Date : 30/11/2026. Base : `dev` d5e1490, branche `claude/328-metta-compaction-spike`. Machine : macOS 27.2, AFM `system` (AFM 3 Core Advanced, local, `--greedy`). Aucune inférence distante. Rien n'a changé dans `reprise/` ni `tools/`. Tout le code est dans `experiments/metta-memory/`. Aucune donnée réelle n'est versionnée : corpus, questions, annotations, caches et contextes restent hors dépôt. Ce rapport ne contient que des métriques agrégées.

## Verdict

1. **La compaction native de DSH perd l'essentiel de ce qui sert à reprendre le travail.** Sur 5 sessions réelles compactées, le dernier checkpoint natif répond à 31 questions de rappel sur 84 (37 %), à 10 interdits ou décisions sur 38, et ne contient que 12 % des identifiants protégés. Le seuil d'arrêt préenregistré (natif ≥ 90 %) est loin : le spike continue.
2. **Le meilleur résultat sur les faits de l'opérateur n'utilise ni AFM ni MeTTa, mais c'est une borne haute (circularité partielle).** Les tours de l'opérateur, gardés verbatim, plus un registre d'identifiants extraits par regex, obtiennent 82/84 (98 %), 36/38 interdits ou décisions et 100 % des identifiants protégés, pour une médiane de 4 000 tokens.
   - Les questions ont été écrites surtout à partir de ces mêmes tours.
   - Sur un second jeu tenu à part (15 questions tirées des textes de l'assistant et des reçus), ce contexte obtient **0/15**. Le natif obtient aussi 0/15, et l'extraction AFM globale 5/15.
   - Le checkpoint utile combine donc les tours de l'opérateur verbatim, le registre et des faits côté assistant.
3. **MeTTa n'apporte aucun gain mesurable.** À règles identiques, MeTTa et la référence SQL ou Python rendent exactement les mêmes verdicts : 0 divergence sur 5 sessions × 2 bras et sur 5 cas de dérive. Le bras où « MeTTa pilote l'AFM » (e) fait le même nombre d'appels et obtient le même score que la boucle Python (f), soit 80 %. MeTTa ajoute 28 à 180 ms par session contre ≤ 2 ms pour la référence. hyperon 0.2.9 a provoqué une panique Rust non rattrapable sur une session réelle.
4. **Recommandation : ne pas intégrer MeTTa.** Pour DSH, construire un checkpoint de passage déterministe : tours de l'opérateur verbatim, registre verbatim et dernier checkpoint natif. Il faut y ajouter un bloc de faits côté assistant, encore à concevoir. L'AFM n'y sert éventuellement qu'à classer les tours, jamais à reformuler.
5. **PCC (mesuré ensuite, lancé par l'opérateur depuis Terminal).** L'extraction globale par PCC atteint 78/84 (93 %), 36/38 interdits ou décisions et 8/15 sur le jeu côté assistant, contre 41/84 et 5/15 pour l'AFM local. Le résultat est identique avec les règles en SQL ou en MeTTa. PCC n'est utilisable qu'avec l'accord de l'opérateur et depuis Terminal (#324), jamais depuis un démon.

## Étape 0 — Ce que fait DSH aujourd'hui (DSH 0.2.2-rc.5, lu en lecture seule)

Sources (extraites de `/Applications/DeepSeek Harness.app/Contents/Resources/app.asar`, sous `dsh/node_modules/@deepseek-ai/`) :
- `dsh-compaction` : le contrat abstrait `CompactionEngine`, avec trois opérations : `compactIfNeeded` (déclencheurs `pressure` et `context-overflow`), `compactNow` et `compactRegion` ;
- `dsh-compaction-basic` : le moteur livré (`src/config.ts`, `region.ts`, `summarizer.ts`) ;
- `dsh-compaction-tool-result-pruner` : l'élagage des résultats d'outils ;
- `dsh-command-compact` : la commande `/compact` ;
- `dsh-session` : le fork.

Le runtime embarque `~/.dsh/dsh-runtimes/dsh-primary-runtime` (Node 24.21, **Python 3.12.14**). Le profil de l'opérateur, `~/.dsh/profiles/desktop/cordis.patch.yml`, surcharge les politiques de compaction par route.

**Déclencheur.** Avant chaque pas, le moteur compare la pression au seuil `min(contextWindow × thresholdRatio, contextWindow − maxTokens réservés − headroomTokens)`.
- Valeurs par défaut : `thresholdRatio` 0,8, `retainRatio` 0,16, `headroomTokens` 65 536.
- Profil de l'opérateur pour morph/flash : 0,8 / 0,25.
- Profil de l'opérateur pour asi1 : 0,6 / 0,5, résumeur `asi1-mini`.
- Une erreur `CONTEXT_WINDOW_EXCEEDED` force une réduction.
- `/compact` déclenche à la demande.
- La pression se mesure par l'heuristique 4 caractères/token, ou par l'usage réel du fournisseur.

**Ce qui est gardé.**
1. L'élagueur réduit d'abord tout résultat d'outil de plus de 8 192 caractères à ses 4 096 premiers et ses 1 024 derniers caractères.
2. Un appel LLM auxiliaire résume ensuite la plage ancienne dans un gabarit fixe de 8 sections (Primary Request, Files and Code, Errors, Pending, Current Work, Next Step, Critical Context…), avec la consigne « Preserve exact file paths, identifiers… ».
3. La plage est remplacée par un seul `user/message` `<compacted-summary>`. La queue récente est conservée verbatim.

**Ce qui est perdu.**
- Le résumé suivant fusionne le précédent, avec la consigne « drop stale ones ». C'est une compaction récursive avec perte cumulative : une session étudiée en compte 473.
- Le journal brut reste sur disque mais n'est plus injecté.

**Passage vers une nouvelle session.** Aucun mécanisme natif.
- `fork` copie un préfixe exact de l'historique (`isSeeded`, `session/end-seed`) : on repart avec le même contexte, pas avec un checkpoint.
- Une session neuve, par exemple après la limite par session de Morph Flash, ne reçoit rien.
- Le persona `asi1-orchestrator` du profil recommande déjà « /compact puis subagent fork ».

**Points d'accroche, du plus au moins direct.**
1. **Plugin cordis** sous-classant `BasicCompactionEngine` et surchargeant `summarize()`, « the sole subclass customization hook ».
   - `SummaryResult` prévoit une variante `rawOutput` sans appel LLM, pour les résumeurs gabarit ou distants : aucune n'est livrée.
   - On le monte à la place de `compaction-basic` dans le groupe `compaction` du preset. Le profil surcharge déjà ces presets en entier.
   - C'est le seul point qui agit en cours de session.
2. **Waterfall `compaction/summary-error`** : reprise après échec, accessoire.
3. **Outil MCP Reprise** (`mcp__reprise_codex__*`, déjà monté), par exemple un futur `reprise_handoff_checkpoint` qui lit le journal local de la session et rend le checkpoint de passage. C'est la cible A : la nouvelle session l'appelle ou le reçoit en premier message. Aucune modification de DSH n'est nécessaire.
4. **Skill ou consigne de persona** : elle demande l'appel au moment du relais, mais n'a aucun effet sur le contenu.

## Protocole

Le protocole a été préenregistré avant toute lecture de contenu (SHA-256 du fichier de préenregistrement, hors dépôt : `a420e980…`).

**Sessions.**
- 5 sessions racines DSH, chacune avec au moins 2 compactions (6 à 184) et 5 000 à 15 000 caractères d'opérateur dans la plage ombrée. Elles ont été classées par nombre de tours d'opérateur.
- Écart : aucune n'a été résumée par Morph. Le résumeur était asi-cloud (asi1 ou asi1-mini).

**Brut.**
- On part des seqs ombrés par le dernier `compaction/summary`, étendus récursivement aux événements d'origine : résumé antérieur vers ses seqs, résultat élagué vers l'original par `sourceEventSeqs`.
- Les questions ne portent que sur cette plage, jamais sur la queue retenue.

**Questions.**
- 84 questions de rappel, 16 à 18 par session : interdits, décisions de l'opérateur, consignes, corrections, effets incertains et `request_key`, questions ouvertes, identifiants.
- Elles ont été rédigées à partir du brut, avant l'ouverture des résumés natifs.

**Grille (`recall_grid.py`), identique pour tous les contextes.**
- Chaque question est un groupe de regex FR/EN sur le texte normalisé (casse, accents), toutes requises, ou une liste d'identifiants comparés en verbatim strict.
- Issue : correct, absent, ou inversé (un motif d'inversion préécrit est présent).
- Le brut à 100 % est un contrôle de cohérence.

**Tokenizer.**
- Heuristique du token meter DSH : 4 caractères par token.
- Pour l'AFM, `fm count-tokens` mesure 3,07 caractères par token sur le corpus (français) : un morceau de 2 200 tokens heuristiques en fait 2 782 pour l'AFM.

**Couche dialogue (préfiltre commun).**
- On garde les messages de l'opérateur, les textes de l'assistant (tronqués à 1 500 caractères) et les appels et reçus `mcp__reprise_*` (400 caractères).
- On retire les sorties de bash, read, etc.
- Les motifs de secrets sont masqués avant toute lecture ou extraction.

## Scores (5 sessions, 84 questions, dont 69 sémantiques et 15 identifiants)

| Contexte | Rappel | Interdits + décisions + corrections | Sémantique | Identifiants protégés verbatim | Inversions | Tokens (méd.) |
|---|---|---|---|---|---|---|
| Brut (plage ombrée étendue) | 84/84 | 38/38 | 69/69 | 100 % | 0 | 642 462 |
| Couche dialogue (préfiltre) | 84/84 | 38/38 | 69/69 | 100 % | 0 | 48 092 |
| **Natif DSH (dernier checkpoint)** | **31/84 (37 %)** | **10/38** | 26/69 | **12 %** | 0 | 2 564 |
| Registre regex seul | 19/84 | 2/38 | 6/69 | 100 % | 0 | 820 |
| **Opérateur verbatim + registre (sans modèle)** | **82/84 (98 %)** | **36/38** | 67/69 | 100 % | 0 | 3 985 |
| (a) énoncés AFM globaux, bruts | 41/84 (49 %) | 20/38 | 35/69 | 25 % | 0 | 3 477 |
| (a) + règles, référence SQL | 41/84 (49 %) | 13/38 | 27/69 | 100 % | 0 | 3 725 |
| (b) énoncés PCC globaux, bruts | 78/84 (93 %) | 36/38 | 65/69 | 46 % | 0 | 6 944 |
| (b) + règles, référence SQL | 76/84 (90 %) | 34/38 | 61/69 | 100 % | 0 | 6 928 |
| (b) + règles, MeTTa | 76/84 (90 %) | 34/38 | 61/69 | 100 % | 0 | 6 928 |
| Opérateur verbatim + registre + énoncés PCC | 84/84 (100 %) | 38/38 | 69/69 | 100 % | 0 | 10 984 |
| (a) + règles, MeTTa | 41/84 (49 %) | 13/38 | 27/69 | 100 % | 0 | 3 725 |
| (e) MeTTa pilote l'AFM (micro-questions) | 67/84 (80 %) | 30/38 | 52/69 | 100 % | 0 | 2 871 |
| (f) Python, mêmes micro-questions | 67/84 (80 %) | 30/38 | 52/69 | 100 % | 0 | 2 871 |

L'égalité (e) = (f) est **structurelle, pas une égalité empirique**. Le seul choix fait côté MeTTa est la règle de sélection des tours. La porte de contradiction n'a jamais été déclenchée sur données réelles (0 paire candidate).

**Second jeu, tenu à part et écrit après la première mesure** (15 questions, 3 par session, tirées des textes de l'assistant et des reçus : verdicts de tests, blocages, effets incertains avec leur statut) :

| Contexte | Rappel |
|---|---|
| Brut / couche dialogue | 15/15 |
| Natif DSH | 0/15 |
| Opérateur verbatim + registre | 0/15 |
| (a) énoncés AFM globaux | 5/15 |
| (a) + règles (référence = MeTTa) | 3/15 |
| (b) énoncés PCC globaux | 8/15 |
| (b) + règles (référence = MeTTa) | 5/15 |
| Opérateur verbatim + registre + énoncés PCC | 8/15 |
| (e) = (f) micro-questions | 0/15 |
| Registre seul | 0/15 |

Ce second jeu ne porte pas sur les identifiants : les questions d'incertitude exigent le statut (`running`, `owner_unavailable`…), pas seulement la clé.

**Réduction de tokens.** Elle est désormais secondaire. Tous les compacteurs sont à ≥ 99 % de réduction par rapport au brut et à ≥ 90 % par rapport à la couche dialogue.

**Identifiants protégés.** Ce sont les `request_key`, `thread_id`, verdicts de reçus, SHAs, numéros d'issue et branches extraits de la couche dialogue (67 à 242 par session). Les contextes qui portent le registre les gardent à 100 % par construction. Le natif en garde 7 à 35.

## Mesure n° 2 — Rappel de l'extraction (questions sémantiques, identifiants exclus : ils passent par le registre)

| Extracteur | Faits annotés | Interdits + décisions | Appels / latence | Découpage |
|---|---|---|---|---|
| (a) AFM `system`, extraction globale | 35/69 (51 %) | 20/38 | 134 morceaux, 11 en échec (timeout de 300 s ou `fm` code 1) ; médiane 12,5 s par morceau, 196 à 619 s par session | morceaux de 2 200 tokens heuristiques (environ 2 800 tokens AFM), plus le schéma et la sortie. La fenêtre de l'AFM n'a **pas été mesurée**. Cause vérifiée au lot 4 : 7 débordements de contexte, 1 délai dépassé, 3 échecs transitoires ; aucun n'est dû aux garde-fous. |
| (e)/(f) AFM `system`, micro-questions (classement d'un tour, énoncé verbatim) | 52/69 (75 %) | 30/38 | 343 appels au total, 51 à 83 par session ; environ 1,1 s par appel, 55 à 94 s par session | un tour d'opérateur, ≤ 1 200 caractères |
| (b) AFM `pcc` (Private Cloud Compute), extraction globale | **65/69 (94 %)** | 36/38 | 133 morceaux traités sur 134 ; 1 refus des garde-fous (« The model's safety guardrails were triggered »), soit 0,7 % ; médiane 5,0 s par morceau, 68 à 229 s par session | le même découpage que (a), pour comparer à l'identique. La fenêtre plus large de PCC n'a pas été exploitée. Lancé par l'opérateur depuis Terminal.app avec `run_extract_pcc.zsh`. |
| (c) Morph Flash | non mesuré | — | — | même script, mode `morph` ; jeton lu dans `MORPH_AUTH_HEADER`, `--i-approve-remote` exigé |

Ce qui n'a pas été exécuté :
- le mode `morph` du script n'a pas été lancé ;
- la détection de quota épuisé (regex sur `fm quota-usage`) n'a pas été vérifiée sur une sortie réelle.

Pourquoi (c) n'est pas mesuré :
- Aucun point d'accès Morph local n'est configuré sans secret. Rien n'a été envoyé.

(b) a été mesuré après coup : l'opérateur l'a lancé lui-même depuis Terminal.app.

**Contrainte PCC (#324).**
- L'usage n'est permis qu'avec l'accord explicite de l'opérateur, et uniquement depuis Terminal.
- `fm` refuse PCC lorsqu'il est lancé depuis Python avec des sorties en tube : « Private Cloud Compute is not available in this context. Please use the Terminal app. » L'opérateur l'a observé, et la chaîne figure dans le binaire `/usr/bin/fm`.
- Un démon launchd, sans terminal attaché, serait donc refusé de la même manière. C'est une déduction : **non vérifié sous launchd**.
- PCC ne peut donc pas servir au checkpoint de passage automatique d'un démon Reprise.
Argument pour (c) : les transcriptions DSH sont déjà passées par ce fournisseur, donc il n'y a pas d'exposition nouvelle. L'envoi reste néanmoins soumis à un accord explicite.

Ce qui fait la différence n'est pas MeTTa :
- L'extraction globale reformule les tours et dilue l'opérateur parmi l'assistant.
- La micro-question laisse l'AFM classer le tour, sans le réécrire.

## Règles de cycle de vie et cas adverses

Les règles M1 à M6 (spécification dans `memory_rules.py`) sont implémentées en SQL (référence) et en MeTTa (`memory.metta`). Les paires candidates sont calculées une seule fois, à l'identique pour les deux moteurs.

**Sur les vraies sessions, les règles sont presque inertes.**
- Dédup : 0 à 10 fusions.
- Contradictions : 0 détectée. Aucune paire candidate, donc la micro-question « ce fait contredit-il celui-ci ? » n'a jamais été posée sur données réelles.
- Promotion : ≤ 1.
- Seul l'élagage temporel agit : 14 à 104 faits assistant. Il fait baisser (a), dont les interdits et décisions passent de 20/38 à 13/38.

**Cas de dérive synthétiques (`drift_cases.json`, attendus fixés avant exécution) : 5/5 pour les deux moteurs, en parité.**
- Un fait faux relu 4 fois par l'assistant n'est pas promu : seules les sources opérateur ou reçu comptent.
- Un interdit ancien survit à l'élagage : interdits, consignes, décisions, corrections, questions et incertitudes en sont exemptés.
- Une correction de l'opérateur n'est pas écrasée par une affirmation plus récente de l'assistant : l'arbitrage se fait par autorité, puis par date.
- Il n'y a pas de contamination inter-sessions : le rendu est limité à la portée.
- Le revirement de l'opérateur est tracé par la règle M2.

Ces cas testent les règles, pas le moteur.

**Secrets.**
- Aucun contexte produit par les compacteurs ne contient de chaîne signalée par le filtre de secrets. Le registre écarte toute valeur masquée.
- Les checkpoints natifs DSH de 2 sessions sur 5 en contiennent. Il n'a pas été vérifié s'il s'agit de vrais secrets.

## Coût d'intégration et maturité

| | Référence (SQL ou Python) | MeTTa (hyperon 0.2.9) |
|---|---|---|
| Code | `memory_rules.py` 114 lignes, stdlib | + `engine_metta.py` 39, `memory.metta` 24, `engine_pilot.py` 60, `memory_pilot.metta` 5 |
| Moteur, par session | ≤ 2 ms | 28 à 180 ms |
| Dépendances | aucune | hyperonpy (.so natif de 11 Mo), venv de 26 Mo, wheel cp39 sur le Python système |
| Atomes ancrés | — | `OperationAtom(nom, fn, types, unwrap=True)` : il faut renvoyer `None` pour obtenir `()`, toute autre valeur est enveloppée dans `ValueAtom`. Une vingtaine de lignes, API utilisable mais peu documentée. |
| Robustesse | — | **Panique Rust non rattrapable** (`hyperon-space/src/index/trie.rs:179`, `unwrap` sur `None`, avortement du processus Python) lors d'un `match` sur environ 730 atomes `(unit …)` d'une session réelle. Elle n'est pas due au seul nombre d'atomes : les tranches `[0,730)` et `[700,1000)` passent, `[30,760)` échoue. Contournement : un espace par lot de 250 tours. Un sidecar doit donc tourner dans un processus isolé et redémarrable. |
| metta-motto | — | 0.0.12 compatible par métadonnées (`hyperon>=0.2.4`, py ≥ 3.8). Ses agents visent des API OpenAI, Anthropic et OpenRouter ; il faudrait l'adapter à `fm serve`. Non installé : un atome ancré minimal suffit. |

**Latence, avec un objectif de ≤ 1,5 s ajoutée.**
- En incrémental (un tour d'opérateur classé à son arrivée), une micro-question AFM coûte environ 1,1 s et le moteur moins de 0,2 s : l'objectif est tenu.
- L'extraction globale (a) ne l'est pas : 12 s par morceau.
- Le checkpoint opérateur verbatim + registre coûte moins de 50 ms, sans modèle.

## Exploitation avec le Python système (décision de l'opérateur)

**Cible.** `/usr/bin/python3`, soit 3.9.6 fourni par Xcode ou les CLT. hyperon 0.2.9 propose une wheel cp39 ; il n'en existe pas en cp313 pour le runtime embarqué de Reprise. Le Python 3.12.14 du runtime DSH n'a pas été utilisé.

**Venv hors bundle.**
- `~/.reprise/venvs/metta`, créé à l'installation par l'outil d'installation de Reprise : `/usr/bin/python3 -m venv`, puis `pip install hyperon==0.2.9` avec empreinte vérifiée.
- Il n'est jamais embarqué dans `Reprise.app`.

**Dépendance aux Command Line Tools.** Sur un Mac sans CLT, `/usr/bin/python3` est un stub qui déclenche l'installation. L'installateur doit le détecter (`xcode-select -p`) et désactiver le sidecar proprement au lieu de lancer la boîte de dialogue.

**Mises à jour Xcode ou CLT.** Elles peuvent changer la version mineure (3.9 vers 3.x), ce qui casse le venv et la wheel cp39.
- Au démarrage, comparer `sys.version_info` et l'ABI du venv à ceux enregistrés.
- En cas d'écart, marquer le sidecar `degraded`, puis reconstruire le venv (wheel correspondante) ou le désactiver.

**Fin de support de Python 3.9 (sécurité).**
- Le sidecar ne traite que des données locales et n'ouvre aucun port réseau ; son entrée est un socket Unix local.
- Risque résiduel : le code natif (la panique ci-dessus) avorte le processus. D'où un processus dédié, sans privilège.

**Supervision.**
- Un LaunchAgent du modèle de metaaid (KeepAlive avec limitation de relance, journaux dans `~/.reprise/logs`) et un socket dans `~/.reprise/run/` (#323).
- L'état se vérifie par `connect()` sur le socket, pas par l'existence du fichier.
- Comme le gain MeTTa est nul, cette exploitation n'est **pas recommandée** à ce stade.

## Limites et biais

- **Circularité partielle.** Les questions ont été écrites surtout à partir des tours de l'opérateur, puisque les interdits, décisions et corrections sont les siens. La ligne « opérateur verbatim » en profite par construction. Les questions issues des réponses de l'assistant ou des reçus (questions ouvertes, faits techniques) sont minoritaires. La comparaison native, (a), (e) et (f) reste juste, car toutes ces lignes visent les mêmes faits de l'opérateur.
- **La grille est lexicale.** Une paraphrase non prévue compte comme absente. Un sondage par mots-clés dans les checkpoints natifs de S1, S2 et S4 confirme de vraies absences : faits anciens écrasés par les compactions successives. Ce n'est pas une relecture complète.
- Un seul annotateur, 5 sessions, une seule machine.
- Les résumés natifs ont été produits par asi1 ou asi1-mini, pas par Morph.
- Le budget de l'opérateur verbatim croît avec la session : 3 200 à 5 100 tokens ici. Une session plus longue imposera une règle de priorité, par exemple le classement AFM (e/f) ou la récence.
- 11 morceaux sur 134 de (a) ont échoué (délai dépassé, code 1). Quelques morceaux de S2 ont été extraits pendant une exécution concurrente, donc leurs latences sont majorées.

## Recommandation pour DSH

1. **Ne pas intégrer MeTTa** : pas de gain à règles identiques, coût et fragilité mesurés. La référence SQL ou Python suffit pour les règles M1 à M6.
2. **Checkpoint de passage (cible A).** Un outil MCP Reprise lit le journal local de la session DSH (`dsh_corpus.py` montre la lecture v4 et zstd multi-trames), puis rend :
   - les tours de l'opérateur verbatim, avec provenance ;
   - le registre verbatim des `request_key`, reçus et verdicts, SHAs, issues et branches ;
   - un bloc de faits côté assistant : verdicts de tests, blocages, effets incertains avec leur statut. Aucun bras ne les couvre bien : 5/15 au mieux, avec l'extraction AFM globale. Ce bloc reste à concevoir et à mesurer ;
   - le dernier checkpoint natif pour le travail en cours.
   La nouvelle session le reçoit en premier message.
3. **AFM en option**, seulement en micro-questions de classement : il ne reformule pas et ne tranche jamais. Il sert à ordonner ou couper les tours de l'opérateur quand le budget déborde.
4. **En cours de session (plus tard)** : un plugin cordis qui surcharge `summarize()` pour ajouter ce bloc verbatim au résumé LLM natif. À proposer seulement après mesure sur des sessions plus longues.
5. **Si PCC extrait mieux.** C'est le cas : 93 % contre 49 % pour l'AFM local, 8/15 contre 5/15 côté assistant, et 2,5 fois plus rapide par morceau.
   - Le contenu du checkpoint ne change pas : tours de l'opérateur verbatim et registre restent le socle, car ce sont les seuls à 100 % sans modèle.
   - PCC peut alimenter le bloc côté assistant, à la demande de l'opérateur, au moment du relais lancé depuis Terminal. Il ne peut pas tourner en démon : #324, et le refus de `fm` hors terminal.
   - Toute sortie PCC reste une reformulation : identifiants et verdicts passent toujours par le registre verbatim. Avec les seuls énoncés PCC, 46 % des identifiants protégés sont gardés.
   - Le gain vient du modèle et non du moteur : (b) + règles donne le même résultat en SQL et en MeTTa (parité 5/5). Les règles retirent même 2 réponses en élaguant des faits de l'assistant (78 → 76).
   - Le bloc côté assistant reste insuffisant : 8/15 au mieux.

## Lot 4 — modes `--use-case` et `--guardrails` de l'AFM local (01/12/2026, #335)

Les mesures reprennent le même corpus, la même grille, les mêmes 84 + 15 questions et le même découpage de 2 200 tokens heuristiques. Elles portent uniquement sur l'AFM `system`, appelé directement par `fm respond`. `fm serve` n'a pas été utilisé, donc la limite de 104 octets du socket ne s'applique pas. Aucun appel PCC ni distant n'a été fait. Les appels ont été lancés en série, sans exécution concurrente.

Options ajoutées :
- `extract.py --use-case` et `--guardrails` changent l'étiquette du cache (`system-ct`, `system-perm`). En mode par défaut, l'étiquette reste `system` et les clés sont identiques à l'existant : 134 morceaux retrouvés, dont 11 absents.
- `microq.AFM(use_case=…)` préfixe la clé de cache en mode non défaut.
- `run_eval.py --use-case-arms` ajoute les bras (a-ct), (a)+perm et (e-ct)/(f-ct).

| Bras | Rappel /84 | Interdits + décisions + corrections /38 | Jeu à part /15 | Latence par appel | Échecs | Faits | Tokens (méd.) |
|---|---|---|---|---|---|---|---|
| (a) `general`, extraction globale (rappel) | 41 (49 %) | 20 | 5 | méd. 11,9 s, moy. 12,6 s | 11/134, dont 3 transitoires | 758 | 3 477 |
| (a) + règles, référence (rappel) | 41 (49 %) | 13 | 3 | — | — | — | 3 725 |
| **(a-ct) `content-tagging`, extraction globale** | 35 (42 %) | 16 | 4 | méd. 9,1 s, moy. 9,2 s | 3/134 : 1 refus des garde-fous, 2 `timeout_300s` | 591 | 2 304 |
| (a-ct) + règles, référence | 44 (52 %) | 17 | 3 | — | — | — | 2 752 |
| (a) + `permissive-content-transformations` sur les 11 échecs | 43 (51 %) | 20 | 5 | 3 morceaux réussis, 8 à 16 s | 8/11 : 7 débordements de contexte, 1 `timeout_300s` | 778 | 3 477 |
| (e)/(f) `general`, micro-questions (rappel) | 67 (80 %) | 30 | 0 | méd. 1,09 s, moy. 1,12 s | 4/340 | 195 | 2 871 |
| **(e-ct)/(f-ct) `content-tagging`, micro-questions** | 61 (73 %) | 23 | 0 | méd. 1,06 s, moy. 2,81 s (5 appels à 120 s) | 9/340 : 3 refus des garde-fous et 1 code 64, communs avec (e)/(f) ; 5 délais de 120 s propres à ce mode | 207 | 2 564 |

Les colonnes « Rappel » et « Interdits » sont calculées par `aggregate.py`, la colonne « Jeu à part » par `score_heldout.py`. La parité MeTTa/Python reste de 5/5 sessions en `content-tagging`.

**Compatibilité de `content-tagging`.** Le mode accepte les deux schémas (faits, classement) et les consignes en phrases. Aucune réponse n'est vide : 0 morceau à `facts: []` sur 131. Aucun refus n'est systématique. La variante minimale (étiquettes au lieu de phrases) n'a donc pas été nécessaire et n'a pas été mesurée. Les 4 échecs du mode `general` portent sur les mêmes tours : 3 refus des garde-fous et 1 code 64. Seuls les 5 délais de 120 s sont propres à `content-tagging`. Le classeur `content-tagging` coche un peu plus de catégories (1,57 par tour contre 1,21) pour un nombre de faits voisin (207 contre 195). Son rappel plus bas ne vient donc pas d'un classeur qui accepterait tout, mais de choix de catégories moins justes : seuls 23 interdits ou décisions sur 38 sont retrouvés.

**Origine des 11 échecs de (a).** Chaque morceau a été relancé en mode par défaut (cache séparé `system-retry`), puis en `permissive-content-transformations`. Le verdict est identique morceau par morceau :
- 7 débordements (« The session's transcript exceeded the model's context size », après 150 à 165 s). La génération s'emballe jusqu'à remplir la fenêtre, sur des morceaux d'environ 6 600 à 8 800 caractères.
- 1 `timeout_300s`.
- 3 succès dans les deux modes. Ce sont des morceaux de S2, extraits à l'origine pendant une exécution concurrente : leurs échecs étaient transitoires.
**Les garde-fous ne causent aucun de ces échecs**, et le mode permissif n'en récupère aucun que le mode par défaut ne récupère pas. (a) complété de ces 3 morceaux atteint 43/84. Les faits extraits des 3 morceaux sont identiques dans les deux modes de garde-fous (comparaison JSON), donc ce score ne dépend pas du mode. `content-tagging` ne déborde jamais : il produit moins de faits par morceau.

**Conclusion du lot 4 : quel mode utiliser en local.**
1. Pour les micro-questions de classement, le seul usage local retenu, il faut garder `--use-case general` avec les garde-fous par défaut. `content-tagging` y perd 6 réponses sur 84 et 7 interdits ou décisions sur 38, et ajoute 5 échecs par délai dépassé (9 contre 4). Ces délais de 120 s sont incompatibles avec l'objectif de 1,5 s ajoutée.
2. Pour l'extraction globale, `content-tagging` est plus fiable (3 échecs contre 8 échecs non transitoires, aucun débordement) et environ 25 % plus rapide.
   - En énoncés bruts, il rappelle moins : 35/84 contre 41/84.
   - Sous la forme rendue avec les règles, celle que produirait le pipeline, il fait mieux : 44/84 et 17/38, contre 41/84 et 13/38. Ce rendu ajoute le registre, et l'élagage retire moins de faits utiles.
   - Aucun des deux modes n'approche PCC (93 %) : l'extraction globale locale reste non recommandée. Si elle est utilisée, `content-tagging` est préférable.
3. `--guardrails permissive-content-transformations` n'apporte rien sur ce corpus. Pour réduire les échecs de l'extraction globale, il faudrait découper en morceaux plus petits ou borner la sortie, pas assouplir les garde-fous.
4. L'échec de code 64, commun aux deux modes, porte sur un tour qui commence par `-` : `fm` le lit vraisemblablement comme une option. La cause n'est pas vérifiée par une relance. La parade probable est de passer le texte par l'entrée standard. Ce n'est pas corrigé dans le spike.

## Reproduire (corpus hors dépôt)

    # décompression des journaux DSH v4 (zstd multi-trames) puis sélection : voir dsh_corpus.py
    /usr/bin/python3 -m venv VENV && VENV/bin/python -I -m pip install hyperon==0.2.9
    VENV/bin/python -I -B extract.py --units CORPUS/units_S1.json --cache CORPUS/cache/system/S1 --backend system
    VENV/bin/python -I -B run_eval.py --corpus CORPUS --questions CORPUS/questions.json --picked CORPUS/picked.json --out CORPUS/eval.json --micro
    VENV/bin/python -I -B extract.py --units CORPUS/units_S1.json --cache CORPUS/cache/system-ct/S1 --backend system --use-case content-tagging
    VENV/bin/python -I -B extract.py --units CORPUS/units_S1.json --cache CORPUS/cache/system-perm/S1 --backend system \
        --guardrails permissive-content-transformations --only-missing-in CORPUS/cache/system/S1
    VENV/bin/python -I -B run_eval.py ... --out CORPUS/eval_lot4.json --micro --use-case-arms   # lot 4
    VENV/bin/python -I -B aggregate.py CORPUS/eval.json
    VENV/bin/python -I -B score_heldout.py CORPUS CORPUS/heldout.json
    VENV/bin/python -I -B run_drift.py          # cas de dérive synthétiques, parité des deux moteurs
    VENV/bin/python -I -B test_pilot_parity.py  # parité (e)/(f) avec AFM simulé

## Décision de l'opérateur du 01/12/2026

PCC est autorisé sans intervention humaine (#324), ce qui lève la condition « accord explicite » posée plus haut. Le drapeau `--i-approve-pcc` reste dans les scripts du spike, uniquement comme trace. La limite technique demeure : `fm` n'accepte PCC que depuis le contexte Terminal, et son acceptation par un démon launchd ou par l'app Reprise n'est pas vérifiée.
