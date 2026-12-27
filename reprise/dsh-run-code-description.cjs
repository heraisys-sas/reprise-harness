'use strict';

// ASI1 oublie souvent `description`, un simple libellé que DSH exige pour
// `run_code` : l'appel échoue alors avec « missing required property » sans que
// le programme soit lancé, et le modèle recommence. Ce plugin remplit le
// libellé absent ou vide ; il ne touche ni au code ni aux autres arguments.
const LIMIT = 80;

function label(code) {
  const line = code.split('\n').map(text => text.trim()).find(text => text.length > 0);
  if (line === undefined) return 'Run program';
  return line.length > LIMIT ? line.slice(0, LIMIT - 1) + '…' : line;
}

function apply(ctx) {
  let warned = false;
  ctx.on('tools/execute', (exec, next) => {
    try {
      const args = exec?.arguments;
      if (exec?.name === 'run_code' && args !== null && typeof args === 'object' && typeof args.code === 'string'
          && (args.description === undefined || args.description === null
            || (typeof args.description === 'string' && args.description.trim() === ''))) {
        // `arguments` est figé, mais la propriété de l'exécution reste remplaçable (DSH 0.4).
        exec.arguments = { ...args, description: label(args.code) };
      }
    } catch (error) {
      // Hôte DSH qui interdit ce remplacement : comportement d'origine, signalé une fois.
      if (!warned) console.warn('dsh-run-code-description: description not filled:', error?.message);
      warned = true;
    }
    return next();
  });
}

module.exports = { name: 'dsh-run-code-description', apply };
