export function diagnostic(severity, code, message, context = {}) {
  return { severity, code, message, ...context };
}

export function pushError(diagnostics, code, message, context = {}) {
  diagnostics.push(diagnostic("error", code, message, context));
}

export function pushWarning(diagnostics, code, message, context = {}) {
  diagnostics.push(diagnostic("warning", code, message, context));
}