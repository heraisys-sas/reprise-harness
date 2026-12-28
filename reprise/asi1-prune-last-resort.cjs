'use strict';

// DSH élague toujours les résultats d'outils AVANT de compacter, au même seuil,
// et renonce au compactage si l'élagage suffit (compaction-basic 0.3.0-rc.4 ;
// aucun réglage n'inverse cet ordre). Pour les routes nommées, ce plugin laisse
// le compactage passer d'abord et garde l'élagage en dernier recours :
// - débordement signalé par le fournisseur ;
// - fenêtre entièrement remplie ;
// - fenêtre moins sortie réservée atteinte, et compactage précédent sans résultat.
// En cas de doute (mesure absente ou en erreur), l'élagage d'origine s'applique.
const OVERFLOW = 'CONTEXT_WINDOW_EXCEEDED';

function apply(ctx, config = {}) {
  const providers = new Set(config.providers ?? []);
  const models = new Set(config.models ?? []);
  if (providers.size === 0 || models.size === 0) {
    throw new Error('asi1-prune-last-resort: config.providers and config.models must not be empty');
  }
  const pruner = ctx.toolResultPruner;
  if (typeof pruner?.pruneSession !== 'function') {
    console.warn('asi1-prune-last-resort: pruneSession absent de cet hôte DSH, ordre natif conservé');
    return;
  }
  const overflowed = new WeakSet();
  const awaitingSummary = new WeakSet();

  function compactFirst(session) {
    try {
      const route = session.requestHeader()?.config;
      if (!route || !providers.has(route.provider) || !models.has(route.model)) return false;
      if (overflowed.has(session)) return false;
      const { contextWindow } = ctx.tokenMeter.contextPressure(session);
      if (!(contextWindow > 0)) return false;
      const total = ctx.tokenMeter.measure(session).totalTokens;
      const limit = awaitingSummary.has(session) ? contextWindow - (route.maxTokens ?? 0) : contextWindow;
      return total < limit;
    } catch {
      return false;
    }
  }

  ctx.on('session/event', (session, event) => {
    if (event.type === 'compaction/summary') awaitingSummary.delete(session);
  });

  ctx.on('agent/request-error', async ({ agent, failure }, next) => {
    if (failure?.code !== OVERFLOW || !agent?.session) return next();
    overflowed.add(agent.session);
    try {
      return await next();
    } finally {
      overflowed.delete(agent.session);
    }
  }, { prepend: true });

  ctx.effect(() => {
    const original = pruner.pruneSession;
    pruner.pruneSession = function pruneSession(session) {
      if (!compactFirst(session)) return original.call(this, session);
      awaitingSummary.add(session);
      return { pruned: [], charsRemoved: 0 };
    };
    return () => { pruner.pruneSession = original; };
  });
}

module.exports = { name: 'asi1-prune-last-resort', inject: ['toolResultPruner', 'tokenMeter'], apply };
