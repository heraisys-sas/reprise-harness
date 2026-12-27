# `reprise/relay`

Sondes locales liées au contexte d'exécution de Private Cloud Compute (PCC, #334).

## Contenu
- `pcc-probe.swift` : programme Swift vérifiant la disponibilité de PCC et ses réponses dans un contexte Terminal vs app LaunchServices.
- `probe-pcc-contexts.zsh` : script shell compilant et exécutant `pcc-probe.swift` dans les deux contextes.

## Concepts clés
- Le relais Terminal (#334) lui-même est archivé dans [`../../archive/terminal-relay/`](../../archive/terminal-relay/README.md).
- Documentation courante sur PCC pour Reprise : [`../../docs/runbooks/FM-SERVE.md`](../../docs/runbooks/FM-SERVE.md).
