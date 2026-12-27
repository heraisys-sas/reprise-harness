# Spécification : photos Git et ménage des dossiers d'issue

> **Statut** : lot 1 codé, à relire. Origine : demandes de l'opérateur du 26/12 (garder l'historique des dossiers `issues/<n>`, ne pas accumuler les dossiers inutiles).
> **Suivi** : [#299](https://github.com/heraisys-sas/reprise-harness/issues/299).

Sauf mention contraire, les choix ci-dessous sont des choix d'agent, à valider.

**Couleurs du schéma** : vert = déjà en place, orange = lot 1, gris = plus tard.

## 1. En bref

Le dossier d'issue devient remplaçable, et Git garde son contenu. Reprise prend une **photo** avant et après chaque tour d'agent. Un autre agent peut repartir de cette photo, et un dossier inutile peut être retiré sans perdre de travail.

```mermaid
flowchart TB
    T["Prise de l'issue<br/>dossier issues/n"] --> D["Photo de début"]
    D --> A["Tour de l'agent"]
    A --> F["Photo de fin<br/>citée dans le reçu"]
    A -.->|"agent tué"| D2["État repris par la<br/>photo de début suivante"]
    D --> S[("Magasin de photos<br/>dépôt Git privé,<br/>sans remote")]
    F --> S
    D2 --> S
    S --> R["work restore<br/>un autre agent reprend"]
    F --> M{"Dossier créé par Reprise,<br/>inactif, photo complète ?"}
    M -->|"oui"| X["Dossier retiré"]
    M -->|"non"| K["Dossier gardé<br/>et signalé"]
    S --> E["Photos expirées<br/>après 30 ou 90 jours"]
    S -.-> V["Revue d'une photo<br/>verdict lié à son arbre"]
    S -.-> C["Alerte de conflit<br/>entre deux issues"]

    classDef ok fill:#dcfce7,stroke:#16a34a,color:#052e16,stroke-width:2px
    classDef ajout fill:#ffedd5,stroke:#ea580c,color:#431407,stroke-width:2px
    classDef tard fill:#f3f4f6,stroke:#6b7280,color:#111827,stroke-dasharray:4 3
    class T,A ok
    class D,F,D2,S,R,M,X,K,E ajout
    class V,C tard
```

## 2. Ce qui existait

| Brique | Rôle | Ce qui manque |
|---|---|---|
| `reprise_verify` (#431) | Copie APFS du dossier pour tester un état figé | Supprimée après le verdict : ni historique, ni reprise |
| `reprise_issue_save` (#299) | Commit et push contrôlés | Ne garde pas le travail d'un agent interrompu |
| `reprise work gc` (#299) | Retire le dossier d'une PR fusionnée | Lancé à la main ; bloqué au moindre changement |

## 3. La photo

- **Contenu** : fichiers suivis, modifiés et non suivis. C'est un commit dont le parent est le `HEAD` de l'agent : ses commits non poussés sont donc gardés aussi.
- **Aucun effet sur l'agent** : index et objets temporaires ; ni sa branche, ni son index, ni ses fichiers ne changent.
- **Où** : un dépôt nu par projet, `issue-photos/<owner>__<repo>.git`, à côté de `gh-state.sqlite`, droits `0700`. Chaque agent a son propre clone : un magasin commun permet à Claude de reprendre le travail de Codex.
- **Jamais poussée** : ce dépôt n'a pas de remote et les clones ne contiennent aucune référence `refs/reprise/*`. Même un `git push --mirror` ne peut pas publier une photo.
- **Exclus, mais nommés dans la photo** : fichiers sensibles par leur nom (`.env`, clés), fichiers de plus de 20 Mio, dépôts imbriqués. Les fichiers ignorés par Git n'y sont pas. Un secret écrit dans un fichier au nom ordinaire y reste, sur ce Mac ; `reprise_issue_save` le bloque toujours avant GitHub.
- **Un filet, pas un verrou** : une photo impossible donne un avertissement dans le reçu ; la délégation continue (approche douce, décision opérateur 22/12).

## 4. Reprendre

`reprise work restore --issue <n>` fusionne la photo avec la branche actuelle du dossier. Les changements y restent non commités et la branche ne bouge pas : `reprise_issue_save` garde ses contrôles. Ce que `dev` a reçu depuis est conservé. En cas de conflit, d'écrasement d'un fichier local ou d'agent au travail, la commande refuse et ne modifie rien.

## 5. Ménage

Reprise passe une fois par heure ; `reprise work sweep` montre à blanc ce qui serait fait.

| Situation | Effet |
|---|---|
| Dossier préexistant (sans `reprise-created.json`) | Jamais touché (décision opérateur 26/12) |
| Agent au travail ou bail en cours | Rien |
| PR fusionnée par Reprise, ou dossier de revue resté intact | Photo, puis retrait après 1 jour |
| Agent sans réponse, dossier créé pour ce tour et resté vide | Retrait immédiat, après la photo de fin (#740) |
| Aucune activité depuis 14 jours | Photo, puis retrait |
| Photo impossible ou incomplète, fichier ignoré par Git, sensible ou non (#746) | Gardé et signalé |

- **Fichiers ignorés par Git (#746)** : `__pycache__`, `.pytest_cache`, `.DS_Store` et les dossiers vides ne gardent pas un dossier, car ils se régénèrent (décision opérateur 27/12, #746). La vérification est refaite juste avant le retrait. Elle vaut aussi pour le retrait après un tour sans réponse (#740) et pour `reprise work gc`. Un dossier de revue repris par un agent, ou mis à jour, bascule sur place et garde ces fichiers ; s'il fallait en écraser un, Reprise refuse.
- **Photos** : 30 jours ; 90 jours pour la dernière de chaque issue. Un retrait prend toujours une photo neuve. Passé ce délai, un travail jamais commité est perdu.
- **Copies de tests (#431)** : après un plantage, elles attendaient le prochain lancement de tests, et les dossiers `rv-*` et `rv-base-*` restaient. Le passage horaire les retire quand leur processus est mort.
- **Limites** : lectures locales seulement. Une PR fusionnée sur GitHub sans Reprise, ou une issue simplement fermée, attend donc les 14 jours. Les branches locales restent.

## 6. Et APFS ?

| | Clone APFS d'un dossier | Snapshot APFS | Photo Git |
|---|---|---|---|
| Portée | Un dossier | Tout le volume | Un dossier |
| Fichiers ignorés (dépendances) | Oui | Oui | Non |
| Historique, comparaison, fusion | Non | Non | Oui |

Git porte l'historique. Le clone APFS reste utile pour figer un état à tester, et pourrait plus tard éviter de réinstaller les dépendances à la reprise. À noter : Apple [déconseille fortement](https://keith.github.io/xcode-man-pages/clonefile.2.html) `clonefile(2)` sur un dossier et recommande `copyfile(3)` ; or `reprise_verify` l'utilise. À revoir à part.

## 7. Revues et fusions

Aujourd'hui, une revue par `issue: <n>` lit déjà tout le dossier, changements non commités compris, mais son reçu ne note que `head` et l'empreinte du diff. Le verdict de fusion, lui, porte sur le `head_sha` exact de la PR : il ne se transmet pas.

Étape suivante : la revue porte sur une photo et note son arbre Git. Un verdict pourrait alors valoir pour le commit poussé **si l'arbre et la base sont identiques** et si rien n'a été omis de la revue. Cela touche au contrôle de fusion : accord de l'opérateur requis.

## 8. Lots

1. **Photos, reprise, ménage** (cette PR) : tours `claude-code`, commandes `work photo|photos|restore|sweep`.
2. **Autres agents** : photos autour de chaque délégation avec dossier d'issue, reprise proposée par MCP.
3. **Revue d'une photo** (section 7).
4. **Alerte de conflit** : `git merge-tree` entre les dernières photos de deux issues ouvertes, sans toucher aux fichiers.
5. **Comparer deux agents** sur la même issue, à la demande : cela double le quota consommé.

## 9. À confirmer sur le Mac

Premier tour réel photographié, durée d'une photo, passage horaire. Les tests automatiques utilisent de vrais dépôts Git, mais un faux agent.
