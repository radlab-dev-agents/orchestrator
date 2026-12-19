// The timeline of one agent turn: the events (`seq`) folded into blocks.
//
// An agent does not speak in three separate channels — it thinks, writes a piece of the
// answer, calls a tool, thinks again. The events arrive in that order, so the message is
// rendered in that order too, instead of "all the thinking / all the text / all the tools".
//
// Rules worth knowing:
//  * consecutive deltas build ONE text block — anything else closes it,
//  * Claude Code sends the answer twice (token by token and once as a whole message);
//    when the deltas are there, the whole-message events are dropped, or the text repeats,
//  * a tool result fills the card of its own call in place — only an orphan result, with
//    no call behind it, becomes a card of its own,
//  * a run of tools stays one stack (that is how the CLI reports a batch of calls).
//
// A block is one of:
//   { kind: 'text',   text }
//   { kind: 'think',  text }
//   { kind: 'tools',  cards: [{ tool, input, result, isError }] }
//   { kind: 'notice', tone: 'err' | 'warn', message }

export function turnBlocks(events) {
  const blocks = [];
  const byCall = {};        // call_id -> the card of a tool that is still running
  let buffer = '';          // the piece of the answer being written right now
  let writing = false;

  const flushText = () => {
    if (writing && buffer.trim()) blocks.push({ kind: 'text', text: buffer });
    buffer = '';
    writing = false;
  };
  const addText = (chunk) => { buffer += chunk; writing = true; };
  const addBlock = (block) => { flushText(); blocks.push(block); };
  // A run of tools stays one stack — the CLI reports a batch of calls at once.
  const addTool = (card) => {
    flushText();
    const last = blocks[blocks.length - 1];
    if (last && last.kind === 'tools') last.cards.push(card);
    else blocks.push({ kind: 'tools', cards: [card] });
  };

  // The CLI streams text in deltas, but sends the whole assistant message as well —
  // the deltas win, so the answer is not shown twice.
  const streamed = events.some((e) => e.type === 'message.delta');

  for (const event of events) {
    const payload = event.payload || {};
    if (event.type === 'message.delta') {
      addText(payload.text || '');
    } else if (event.type === 'message') {
      if (!streamed) addText(payload.text || '');
    } else if (event.type === 'reasoning') {
      const thought = (payload.text || '').trim();
      if (thought) addBlock({ kind: 'think', text: thought });
    } else if (event.type === 'tool.call') {
      const card = { tool: payload.tool || 'tool', input: payload.input, result: null, isError: false };
      if (payload.call_id) byCall[payload.call_id] = card;
      addTool(card);
    } else if (event.type === 'tool.result') {
      const card = payload.call_id ? byCall[payload.call_id] : null;
      if (card) {
        card.result = payload.text;
        card.isError = !!payload.is_error;
      } else {
        addTool({ tool: 'result', input: null, result: payload.text,
                  isError: !!payload.is_error });
      }
    } else if (event.type === 'error') {
      addBlock({ kind: 'notice', tone: 'err', message: payload.message || payload.subtype || 'error' });
    } else if (event.type === 'turn.failed') {
      addBlock({ kind: 'notice', tone: 'err', message: payload.message || 'the turn failed' });
    } else if (event.type === 'info' && payload.level === 'warning') {
      addBlock({ kind: 'notice', tone: 'warn', message: payload.message });
    }
    // everything else (session.init, turn.started, plan.update, turn.completed,
    // file.change) carries no place on the timeline
  }
  flushText();
  return blocks;
}
