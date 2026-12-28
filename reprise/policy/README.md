# `reprise/policy`

Règles Datalog de la politique de routage exécutée en mode ombre (#325).

## Contenu
- `routing.dl` : base de règles chargée par `reprise/policy_engine.py`.

## Concepts clés
- Contrat : [`../../docs/contracts/POLICY-ENGINE-CONTRACT.md`](../../docs/contracts/POLICY-ENGINE-CONTRACT.md).
- Dans le bundle empaqueté (`reprise/package_helpers.py`), `policy/routing.dl` est aplati en `routing.dl` ; `policy_engine.policy_path()` gère les deux emplacements.
- Ce moteur tourne en mode ombre (journalise sans décider ni bloquer de route).
