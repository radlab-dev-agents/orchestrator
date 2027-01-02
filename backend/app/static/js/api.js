// API + WebSocket client. No dependencies — just fetch and WebSocket.
const TOKEN_KEY = 'orch_token';

export function token() { return localStorage.getItem(TOKEN_KEY) || ''; }
export function setToken(value) {
  if (value) localStorage.setItem(TOKEN_KEY, value);
  else localStorage.removeItem(TOKEN_KEY);
}

export class ApiError extends Error {
  constructor(message, status, detail = null) { super(message); this.status = status; this.detail = detail; }
}

async function request(method, path, body) {
  const headers = { 'Content-Type': 'application/json' };
  const t = token();
  if (t) headers['X-App-Token'] = t;
  const res = await fetch(path, {
    method,
    headers,
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (res.status === 401) {
    throw new ApiError(
      'Unauthorized — set the API token in Settings (value: APP_TOKEN in .env).', 401);
  }
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { raw: text }; }
  if (!res.ok) {
    const detail = (data && (data.detail || data.message)) || res.statusText;
    throw new ApiError(typeof detail === 'string' ? detail : detail.message || JSON.stringify(detail), res.status, detail);
  }
  return data;
}

export const api = {
  get: (path) => request('GET', path),
  post: (path, body = {}) => request('POST', path, body),
  patch: (path, body = {}) => request('PATCH', path, body),
  put: (path, body = {}) => request('PUT', path, body),
  del: (path) => request('DELETE', path),
};

/** Multipart upload (attachments) — the JSON request() cannot carry a File. */
export async function upload(path, file, fields = {}) {
  const fd = new FormData();
  fd.append('file', file);
  for (const [name, value] of Object.entries(fields)) fd.append(name, value);
  const headers = {};
  const t = token();
  if (t) headers['X-App-Token'] = t;
  let res;
  try {
    res = await fetch(path, { method: 'POST', headers, body: fd });
  } catch (err) {
    console.error('[upload] Network request failed', { path: path.split('?')[0] });
    throw err;
  }
  const text = await res.text();
  let data = null;
  try { data = text ? JSON.parse(text) : null; } catch { data = { raw: text }; }
  if (!res.ok) {
    const type = res.headers.get('content-type') || '';
    console.error('[upload] HTTP request failed', {
      path: path.split('?')[0], status: res.status, contentType: type,
    });
    const plain = type.toLowerCase().startsWith('text/plain') && data?.raw
      ? data.raw.trim().slice(0, 300) : '';
    const detail = (data && (data.detail || data.message)) || plain || res.statusText
      || `HTTP ${res.status}`;
    throw new ApiError(typeof detail === 'string' ? detail : JSON.stringify(detail), res.status);
  }
  return data;
}

export function wsUrl(path) {
  const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
  const t = token();
  const sep = path.includes('?') ? '&' : '?';
  return `${proto}//${location.host}${path}${t ? `${sep}token=${encodeURIComponent(t)}` : ''}`;
}

// --- WebSocket connection registry ----------------------------------------
// Switching views must close the sockets of the previous view; otherwise late
// messages can overwrite a freshly rendered page.
const liveSockets = new Set();

export function openSocket(path) {
  const socket = new WebSocket(wsUrl(path));
  console.debug('[ws] open', path);
  liveSockets.add(socket);
  socket.addEventListener('close', (event) => {
    console.debug('[ws] close', path, event.code, event.reason);
    liveSockets.delete(socket);
  });
  return socket;
}

export function closeAllSockets() {
  for (const socket of liveSockets) {
    try { socket.close(); } catch { /* we ignore it */ }
  }
  liveSockets.clear();
}

/** POST + server-sent events (provider chats): calls onDelta(text) per
 * delta, resolves with the `done` event payload, throws ApiError with the
 * provider's own message on an `error` event. `signal` aborts the fetch
 * (the Stop button). Any other kind of event goes to `onEvent`. */
export async function streamChat(path, body, { onDelta, onThinking, onEvent, signal } = {}) {
  const headers = { 'Content-Type': 'application/json' };
  const t = token();
  if (t) headers['X-App-Token'] = t;
  const res = await fetch(path, {
    method: 'POST', headers, body: JSON.stringify(body), signal,
  });
  if (res.status === 401) {
    throw new ApiError(
      'Unauthorized — set the API token in Settings (value: APP_TOKEN in .env).', 401);
  }
  if (!res.ok || !res.body) {
    const text = await res.text().catch(() => '');
    let detail = text;
    try { detail = JSON.parse(text).detail || text; } catch { /* keep the raw text */ }
    throw new ApiError(
      typeof detail === 'string' && detail ? detail : res.statusText, res.status);
  }
  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buf = '';
  let done = null;
  const handle = (line) => {
    if (!line.startsWith('data:')) return;
    let obj = null;
    try { obj = JSON.parse(line.slice(5).trim()); } catch { return; }
    if (obj.type === 'delta') onDelta?.(obj.text || '');
    else if (obj.type === 'thinking') onThinking?.(obj.text || '');
    else if (obj.type === 'done') done = obj;
    else if (obj.type === 'error') {
      throw new ApiError(obj.message || 'the provider failed', 502);
    } else onEvent?.(obj);
  };
  for (;;) {
    const { value, done: eof } = await reader.read();
    if (eof) break;
    buf += decoder.decode(value, { stream: true });
    let nl;
    while ((nl = buf.indexOf('\n')) >= 0) {
      handle(buf.slice(0, nl).trim());
      buf = buf.slice(nl + 1);
    }
  }
  if (buf.trim()) handle(buf.trim());
  return done;
}

let engines = null;

/**
 * The installed engines. The server probes every command line tool to answer, which takes
 * a second or more — so the answer is shared for half a minute. `fresh` asks again.
 */
export function getEngines({ fresh = false } = {}) {
  if (fresh || !engines || Date.now() - engines.at > 30000) {
    const mine = { at: Date.now(), answer: api.get('/api/system/engines') };
    engines = mine;
    mine.answer.catch(() => { if (engines === mine) engines = null; });
  }
  return engines.answer;
}
