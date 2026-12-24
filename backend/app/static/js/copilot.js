// The copilot: one bare model (Settings → Copilot) helping while you work —
// composer rewrites, explanations, summaries, node prompts, flow drafts.
// The settings are fetched once at a view mount and cached here; views ask
// `copilotOn()` before offering any copilot button, so with nothing picked
// the UI is exactly as it was. Saving in Settings invalidates the cache.
import { api, streamChat } from './api.js';

let cached = null;

/** Fetch (and cache) the copilot settings; null when unreachable. */
export async function loadCopilot() {
  try {
    cached = await api.get('/api/copilot/settings');
  } catch {
    cached = null;
  }
  return cached;
}

export function copilotSettings() {
  return cached;
}

/** A provider and a model are both chosen — copilot buttons may appear. */
export function copilotOn() {
  return !!(cached && cached.provider_id && cached.model);
}

/** One copilot feature is usable: configured, and its own Settings toggle
 * not switched off (absent keys in older saved settings count as on). */
export function copilotFeature(key) {
  return !!(cached && cached.provider_id && cached.model && cached[key] !== false);
}

export function copilotInvalidate() {
  cached = null;
}

/** Stream one copilot reply; resolves with the full accumulated text. */
export async function copilotStream(kind, data, onDelta) {
  let acc = '';
  await streamChat('/api/copilot/stream', { kind, ...data }, {
    onDelta: (delta) => {
      acc += delta;
      onDelta?.(delta);
    },
  });
  return acc;
}

/** One collected copilot reply, shaped per kind ({title}, {items}, …). */
export async function copilotComplete(kind, data) {
  return api.post('/api/copilot/complete', { kind, ...data });
}
