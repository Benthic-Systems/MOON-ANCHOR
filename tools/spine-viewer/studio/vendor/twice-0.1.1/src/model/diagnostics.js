const STATUS_RANK = { supported: 0, unsupported: 1, unresolved: 2 };

export function createDiagnostics() {
  const entries = [];
  const fields = new Map();
  const onceKeys = new Set();
  return {
    entries,
    add(severity, code, message, context = {}) {
      entries.push({ severity, code, message, ...context });
    },
    error(code, message, context = {}) {
      this.add("error", code, message, context);
    },
    warning(code, message, context = {}) {
      this.add("warning", code, message, context);
    },
    once(severity, code, message, context = {}, key = code) {
      if (onceKeys.has(key)) return false;
      onceKeys.add(key);
      this.add(severity, code, message, context);
      return true;
    },
    field(scope, key, status, context = {}) {
      const id = `${scope}\u0000${key}`;
      const existing = fields.get(id);
      if (existing) {
        existing.count += 1;
        if (STATUS_RANK[status] > STATUS_RANK[existing.status]) existing.status = status;
      } else {
        fields.set(id, { scope, key, status, count: 1 });
      }
      if (status !== "supported") {
        this.once(
          "warning",
          status === "unsupported" ? "SKELETON_FIELD_UNSUPPORTED" : "SKELETON_FIELD_UNKNOWN",
          `${scope}.${key} is ${status}.`,
          { scope, field: key, ...context },
          `${scope}.${key}`,
        );
      }
    },
    fieldReport() {
      return [...fields.values()].sort((a, b) => a.scope.localeCompare(b.scope) || a.key.localeCompare(b.key));
    },
    counts() {
      const out = { error: 0, warning: 0 };
      for (const entry of entries) out[entry.severity] = (out[entry.severity] || 0) + 1;
      return out;
    },
    hasErrors() {
      return entries.some((entry) => entry.severity === "error");
    },
  };
}