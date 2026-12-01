# HANDOFF-CHECKPOINT-CONTRACT — checkpoint de compaction et de passage (#335)

Statut : **lot 1 livré (dev)** : bibliothèque `reprise/handoff_checkpoint.py`. Les lots 2 à 5 restent à faire : outil MCP `reprise_handoff_checkpoint`, pseudo-modèle `reprise-checkpoint`, faits côté assistant par PCC ou AFM, lecteurs Codex, Claude Code et AutoClaw.

Mesures d'origine : spike #328 (`experiments/metta-memory/REPORT.md`).

## Rôle

Ce module produit un checkpoint **déterministe**, sans réseau, sans modèle et sans sous-processus. Il sert à deux usages :
- reprendre une session compactée ;
- relayer le travail vers une nouvelle session ou un autre harness.

Fonctions pures, stdlib seulement :

| Fonction | Rôle |
|---|---|
| `build(events, *, source, previous=None, max_chars=None, receipt_chars=600) -> str` | Construit le checkpoint, fusionné avec `previous` et avec tout checkpoint réinjecté dans les événements |
| `parse(text) -> dict` | Relit le premier checkpoint v1 bien formé du texte (`CheckpointError` sinon) |
| `merge(previous_text, new_events, *, max_chars=None, receipt_chars=600) -> str` | Fusion idempotente : `merge(x, []) == x` |
| `redact(text)`, `extract_identifiers(text)`, `is_protected(text)`, `find_checkpoints(text)`, `render(state)` | Briques exposées pour les lots suivants et les tests |

## Valeur ajoutée

1. **Une compaction fiable.** Sur le banc #328, le checkpoint atteint 98 % de rappel, contre 37 % pour la compaction native de DSH. Les identifiants sont restitués à 100 %, sans perte cumulative.
2. **Une mémoire de projet longue.** Les checkpoints chaînés d'un projet forment son historique de décisions (lot 6).
3. **Un passage entre harness sans perte.** Le format est neutre, ce qui permet de poursuivre un travail dans un autre harness du même projet avec les mêmes consignes et identifiants (lots 2 et 5).

## Prévu (lots 1b et 6, voir #335)

- **Provenance par tour** : `operator`, `harness:<nom>` ou `reprise`. Seul `operator` a autorité.
- **Texte collé** : séparé du texte rédigé. Au-delà d'un seuil, il est remplacé par une référence (empreinte), un squelette structurel et les identifiants, avec le texte intégral récupérable.
- **Fichiers et images** : référence et empreinte ; la description d'une image est marquée comme non verbatim.
- **Registre de projet** des checkpoints chaînés.

## Entrée

Une liste d'événements normalisés `{seq, role, text, tool?, ts?}`, neutre vis-à-vis du harness. `role` vaut `operator`, `assistant`, `tool` ou `receipt` ; `seq` est un entier. Les lecteurs de journaux (lots 2 et 5) produisent ce format.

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
- **Entrées à longueur préfixée.** `len` compte les caractères Python du corps. Un tour peut citer `</turn>` ou `<reprise-checkpoint` sans casser la relecture, et le texte reste cherchable tel quel. Toute édition du corps invalide le bloc, qui n'est alors plus reconnu.
- **`h`** : les 12 premiers caractères hexadécimaux du SHA-256 du texte masqué complet. Il ne change pas quand le tour est réduit.
- **Ordre canonique.** Tours et reçus sont triés par ordre d'apparition de la source, puis par `seq`. Les identifiants sont triés par type, puis par `seq` de première apparition, puis par valeur. La sérialisation est canonique : `render(parse(x)) == x`.
- **`<assistant-facts>`** est vide au lot 1 ; le lot 4 le remplira par PCC ou AFM.
- **`<open-items>`** est dérivé sans modèle : ce sont les `request_key` dont le dernier statut connu n'est pas terminal (`TERMINAL_STATUSES`). Il est recalculé à chaque fusion.

## Garanties

1. **Masquage avant tout traitement.** Il précède l'extraction, la fusion et le rendu. Un checkpoint relu (`previous` ou réinjecté) est d'abord découpé sur le texte brut, puisque `len` doit rester exact, puis chacun de ses champs est remasqué. Un ancien jeu de motifs ou une édition manuelle ne transmet donc aucun secret connu. Les motifs sont repris à l'identique de `reprise_issue_save.SECRET_PATTERNS` et `reprise_verify._SECRET_PATTERNS` ; un test vérifie la parité. S'y ajoutent les motifs Bearer, `clé=valeur`, JWT et `rgh_` lâche. La substitution HOME → `~` n'est pas appliquée, car les chemins sont des identifiants. `redact` est idempotent. Une valeur masquée n'entre jamais au registre.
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

## Ce qui n'est pas garanti

- **Faits côté assistant.** Le banc #328 obtient 0/15 sur le jeu tenu à part pour « opérateur verbatim + registre ». Ce bloc vient au lot 4.
- **Complétude du repérage des interdits et décisions.** Les motifs lexicaux sont simples : un interdit formulé autrement peut être raccourci par le budget.
- **Masquage des secrets de forme inconnue.** Seuls les motifs connus sont masqués.
- **Retour du texte complet.** Après une réduction, il ne revient que si l'événement d'origine est rejoué. Un budget plus large ne suffit pas.
- **Précision du registre.** Le registre favorise le rappel : il peut contenir des faux positifs (mots hexadécimaux, chemins approximatifs).
- **Ordre entre sources.** L'ordre suit la première apparition de chaque source. Il ne s'agit pas d'un ordre chronologique global.

## Mesures (lot 1, banc #328 rejoué hors dépôt, 5 sessions DSH, 84 questions)

| Contexte | Rappel | Inversions | Identifiants protégés verbatim |
|---|---|---|---|
| `build()` sans budget (reçus bornés à 400) | 82/84 | 0 | 824/824 |
| 3 compactions successives, checkpoint réinjecté en tête de plage | 82/84 (sortie identique à `build` en une fois) | 0 | 824/824 |
| `max_chars` = 40 000 | 80/84 | 0 | 824/824 |

Aucune donnée réelle n'est versionnée.
