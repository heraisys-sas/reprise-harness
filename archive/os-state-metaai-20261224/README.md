# Archive — « État système », idée d'origine

**Texte d'origine, non normatif.** Issu d'un échange de l'opérateur avec MetaAI (24/12/2026), archivé à sa demande. **Remplacé par** [la spécification](../../docs/specs/ETAT-SYSTEME.md) (#711). Ses « doit », « jamais » et « interdit » n'engagent pas Reprise, et rien ici n'est exécuté par l'application.

| Fichier | Contenu |
|---|---|
| [reprise-os-state-spec.md](reprise-os-state-spec.md) | L'idée et ses règles |
| [reprise-os-state.schema.json](reprise-os-state.schema.json) | Schéma de l'état |
| [reprise-os-event-mapping.json](reprise-os-event-mapping.json) | Registre de 61 événements macOS |
| [reprise-os-state.example.json](reprise-os-state.example.json) | Exemple inventé |
| [reprise-os-state-validate.py](reprise-os-state-validate.py) | Validateur, avec les [défauts](#défauts-relevés) ci-dessous |

- **Aucun passage retiré** : relus avant publication, ces cinq fichiers ne contiennent ni donnée personnelle, ni chiffre d'usage, ni détail de compte.
- **Non repris** : les textes OpenTelemetry et JEPA du même envoi. Leur sujet est déjà traité par [la spécification du prédicteur](../../docs/specs/OPENTELEMETRY.md) (#700).

## Défauts relevés

À corriger si l'idée revient.

| Défaut | Vérification |
|---|---|
| Le registre se dit « source unique » mais couvre 61 des 116 événements de macOS 27.2. Manquent par exemple `remote_thread_create`, `setuid`, `kextload`, `xpc_connect` | Comparé à `eslogger --list-events` |
| Les nouveautés d'Apple ne seraient pas repérées : `eslogger` n'envoie que les événements demandés par leur nom. Comparer les deux listes suffit, sans droit particulier | Manuel et comparaison |
| Le validateur ne lit pas le schéma : seul, il accepte un chemin dans un champ inconnu, un texte à la place d'un nombre et `NaN`. Le schéma refuserait les deux premiers, mais la prédiction et son score n'ont pas de schéma | Exemples modifiés |
| Une cible non observable n'a pas d'écriture définie. Mise à `null`, elle est comptée comme fausse ; retirée, elle passe | Exemples modifiés |
