/* HKSRT · Minimal Pub/Sub Event Bus for Strictly Acyclic ES Modules */

const listeners = new Map();

export function on(event, handler) {
  if (!listeners.has(event)) {
    listeners.set(event, new Set());
  }
  listeners.get(event).add(handler);
  return () => off(event, handler);
}

export function off(event, handler) {
  const set = listeners.get(event);
  if (set) {
    set.delete(handler);
    if (set.size === 0) listeners.delete(event);
  }
}

export function once(event, handler) {
  const wrapped = (payload) => {
    off(event, wrapped);
    handler(payload);
  };
  return on(event, wrapped);
}

export function emit(event, payload) {
  const set = listeners.get(event);
  if (!set || set.size === 0) return;
  for (const handler of Array.from(set)) {
    handler(payload);
  }
}
