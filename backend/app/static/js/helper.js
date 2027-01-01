// The helper: one bare model (Settings → Helper model) helping while you work —
// composer rewrites, explanations, summaries, node prompts, flow drafts.
// The settings are fetched once at a view mount and cached here; views ask
// `helperOn()` before offering any helper button, so with nothing picked
// the UI is exactly as it was. Saving in Settings invalidates the cache.
import { api, streamChat } from './api.js';

let cached = null;

/** Fetch (and cache) the helper settings; null when unreachable. */
export async function loadHelper() {
  try {
    cached = await api.get('/api/helper/settings');
  } catch {
    cached = null;
  }
  return cached;
}

export function helperSettings() {
  return cached;
}

/** A provider and a model are both chosen — helper buttons may appear. */
export function helperOn() {
  return !!(cached && cached.provider_id && cached.model);
}

/** One helper feature is usable: configured, and its own Settings toggle
 * not switched off (absent keys in older saved settings count as on). */
export function helperFeature(key) {
  return !!(cached && cached.provider_id && cached.model && cached[key] !== false);
}

export function helperInvalidate() {
  cached = null;
}

/** Stream one helper reply; resolves with the full accumulated text.
 * `onThinking` gets the model's reasoning deltas (reasoning models spend
 * most of the wait there) so the busy state can show the stream is alive. */
export async function helperStream(kind, data, onDelta, onThinking) {
  let acc = '';
  await streamChat('/api/helper/stream', { kind, ...data }, {
    onDelta: (delta) => {
      acc += delta;
      onDelta?.(delta);
    },
    onThinking,
  });
  return acc;
}

/** One collected helper reply, shaped per kind ({title}, {items}, …). */
export async function helperComplete(kind, data) {
  return api.post('/api/helper/complete', { kind, ...data });
}
