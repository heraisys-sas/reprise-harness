# Demandes confiées à l'app AutoClaw

Contrat du backend `autoclaw-app` (demande opérateur 27/12, #779 ; conception : choix d'agent, à valider). Il utilise le crédit de l'app AutoClaw. Le backend `autoclaw` est différent : il utilise un forfait GLM Coding Plan, application fermée ([canaux](DELEGATION-CHANNELS.md)).

## Principe

L'app n'a pas d'accès entrant documenté, mais elle accepte des outils MCP et des tâches planifiées. C'est donc elle qui vient chercher le travail :

1. `reprise_delegate` avec `backend: autoclaw-app` met la demande en attente et rend `admitted`.
2. La tâche planifiée de l'app appelle `reprise_next_request`, répond, puis appelle `reprise_submit_answer`.
3. `wait_result` ou `reprise_requests`, avec la même `request_key`, rend la réponse.

## Brancher

```sh
reprise autoclaw-app setup     # affiche l'outil et la tâche planifiée à ajouter dans l'app
reprise autoclaw-app status    # demandes en attente et dernier passage
```

Reprise n'écrit rien dans la configuration de l'app. Le backend devient disponible après un premier passage de l'app : avant, une demande ne serait jamais lue. Pour débrancher, désactiver la tâche planifiée puis retirer l'outil dans l'app.

## Garanties

- **Appel nommé seulement.** Jamais choisi par défaut ni en repli.
- **Accès limité.** L'app reçoit la question, le contenu de `paths` et le diff d'une `issue`. Le serveur n'a que deux outils ; il ne donne accès ni au projet, ni à GitHub, ni aux autres routes.
- **Une demande prise n'est jamais redonnée**, comme pour les autres files ([persistance](DELEGATION-PERSISTENCE.md)). Une réponse enregistrée n'est pas remplacée.
- **Aucun accès interne.** Reprise n'appelle ni le service de l'app, ni ses ports locaux, et ne lit aucun jeton.

## Limites

- Chaque passage utilise du crédit, même sans demande en attente. La fréquence se règle dans l'app.
- L'app peut demander un accord pour un outil et arrêter le passage sans réponse. Elle doit être ouverte pour que sa tâche s'exécute.
- La réponse attend le prochain passage. `wait_result` rend `timeout` avec `last_visit` et `task_status` (`pending` : en attente ; `dispatched` : prise, pas encore de réponse).
- Pas de suite de conversation.
- Le crédit restant et le modèle employé ne sont pas connus de Reprise ; la facturation est `unknown`.
