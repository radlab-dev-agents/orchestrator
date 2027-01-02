// The Dashboard as data: which tiles there are, the ones a new user gets, and what
// arranging them means. No DOM and no requests, so it is checked on its own
// (`backend/tests/test_home_js.py`).

export const SIZES = { 1: 'Small', 2: 'Medium', 3: 'Large' };
export const COLUMNS = 3;
export const MAX_TILES = 40;

/** `size` is the width a new tile gets; `many`: more than one makes sense; `set`: it has options. */
export const TILES = {
  needs: { label: 'Needs you', hint: 'approvals and questions', icon: 'approval', size: 2 },
  running: { label: 'Running now', hint: 'flows and chats, step by step', icon: 'runs', size: 2 },
  upcoming: { label: 'Up next', hint: 'what starts by itself', icon: 'clock', size: 1 },
  cost: { label: 'Cost this month', hint: 'against your limit', icon: 'coin', size: 1 },
  start: { label: 'Start with one click', hint: 'flows you pick', icon: 'play', size: 1, many: true, set: true },
  box: { label: 'What do you want to do?', hint: 'the box from Home', icon: 'sparkles', size: 3 },
  flow: { label: 'One flow', hint: 'its last runs and Run', icon: 'flow', size: 1, many: true, set: true },
  runs: { label: 'Recent runs', hint: 'how the last ones ended', icon: 'flow', size: 1 },
  chats: { label: 'Recent chats', hint: 'of all agents or one', icon: 'chat', size: 1, many: true, set: true },
  agents: { label: 'Agents', hint: 'a new chat in one click', icon: 'agent', size: 1 },
  pinned: { label: 'Pinned', hint: 'what you pinned anywhere', icon: 'pin', size: 1 },
  activity: { label: 'Activity per day', hint: 'answers, tokens or cost', icon: 'columns', size: 2, many: true, set: true },
  success: { label: 'Flow runs, 30 days', hint: 'how many ended well', icon: 'check', size: 1 },
  by_agent: { label: 'Cost by agent', hint: 'who used the most in 30 days', icon: 'coin', size: 1 },
  machines: { label: 'Machines', hint: 'which are on and free', icon: 'machine', size: 1 },
  note: { label: 'Note', hint: 'your own text and links', icon: 'note', size: 1, many: true, set: true },
};

const DEFAULT = [['needs', 2], ['cost', 1], ['running', 2], ['upcoming', 1], ['start', 1], ['runs', 1],
  ['machines', 1], ['activity', 2], ['success', 1]];

export const defaultTiles = () => DEFAULT.map(([type, size]) => ({ id: type, type, size, options: {} }));

const width = (size) => Math.min(COLUMNS, Math.max(1, Math.round(Number(size) || 1)));

/** What was saved, without what this version does not know; nothing saved = the default ones. */
export function cleanTiles(saved) {
  if (!Array.isArray(saved)) return defaultTiles();
  const seen = new Set();
  return saved.filter((tile) => {
    const kind = TILES[tile?.type];
    if (!kind || !tile.id || seen.has(tile.id)) return false;
    if (!kind.many && seen.has(`type:${tile.type}`)) return false;
    seen.add(tile.id).add(`type:${tile.type}`);
    return true;
  }).slice(0, MAX_TILES).map((tile) => ({ id: String(tile.id), type: tile.type, size: width(tile.size),
    options: tile.options && typeof tile.options === 'object' ? tile.options : {} }));
}

/** The kinds that can still be added. */
export const addable = (tiles) => (tiles.length >= MAX_TILES ? [] : Object.keys(TILES)
  .filter((type) => TILES[type].many || !tiles.some((tile) => tile.type === type)));

/** A new tile in front of `before` (an id), or at the end. */
export function addTile(tiles, type, before = null, id = null) {
  if (!addable(tiles).includes(type)) return tiles;
  const tile = { id: id || `${type}-${Math.random().toString(36).slice(2, 8)}`, type, size: TILES[type].size, options: {} };
  const at = tiles.findIndex((t) => t.id === before);
  const next = [...tiles];
  next.splice(at < 0 ? next.length : at, 0, tile);
  return next;
}

export const removeTile = (tiles, id) => tiles.filter((tile) => tile.id !== id);

/** Put a tile in front of another one; without `before` it goes last. */
export function moveTile(tiles, id, before = null) {
  const tile = tiles.find((t) => t.id === id);
  if (!tile || id === before) return tiles;
  const rest = removeTile(tiles, id);
  const at = rest.findIndex((t) => t.id === before);
  rest.splice(at < 0 ? rest.length : at, 0, tile);
  return rest;
}

/** One place towards the front (-1) or the end (1). */
export function nudgeTile(tiles, id, step) {
  const from = tiles.findIndex((t) => t.id === id);
  const to = from + step;
  if (from < 0 || to < 0 || to >= tiles.length) return tiles;
  const next = [...tiles];
  next.splice(to, 0, ...next.splice(from, 1));
  return next;
}

export const changeTile = (tiles, id, changes) => tiles.map((tile) => (tile.id !== id ? tile
  : { ...tile, ...changes, size: width(changes.size ?? tile.size) }));
