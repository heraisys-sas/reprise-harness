# `reprise/tools`

Outils d'instrumentation et de patch local pour Quick Entry (`QTi`) de Claude Desktop (#124, #130, #323).

## Contenu
- `claude_quickentry_patch.py` : patche `app.asar` d'une **copie** de `Claude.app` pour injecter le client relais vers `~/.reprise/run/quick-entry.sock` (dry-run par défaut ; `--apply` requis pour écrire ; Python stdlib uniquement).
- `reprise_qe_inject.js` : script JavaScript injecté relayant l'événement `quickEntrySubmitted`.

## Concepts clés
- Contrat : [`../../docs/contracts/QUICK-ENTRY-CONTRACT.md`](../../docs/contracts/QUICK-ENTRY-CONTRACT.md) et [`../../docs/contracts/APP-CLONES-CONTRACT.md`](../../docs/contracts/APP-CLONES-CONTRACT.md).
- Ne modifie jamais `Claude.app` d'origine sans copie dédiée ni option explicite `--apply`.
