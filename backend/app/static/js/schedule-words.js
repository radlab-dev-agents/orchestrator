// What starts by itself, in plain words: "Every day at 02:00", "in 5 h". No DOM and no
// imports, so it is checked on its own (`backend/tests/test_home_js.py`).
const DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
const NUMBER = /^\d+$/;
const two = (n) => String(n).padStart(2, '0');

/** A cron expression as a person would say it; an unusual one stays as it was typed. */
export function cronWords(schedule, timezone = '') {
  const raw = String(schedule || '').trim();
  const parts = raw.split(/\s+/);
  const zone = timezone ? ` (${timezone})` : '';
  const asTyped = `Schedule ${raw}${zone}`;
  if (parts.length !== 5) return asTyped;
  const [minute, hour, day, month, weekday] = parts;
  if (month !== '*') return asTyped;
  const everyDay = day === '*' && weekday === '*';
  const step = /^\*\/(\d+)$/.exec(minute);
  if (everyDay && hour === '*') {
    if (minute === '*') return 'Every minute';
    // "*/7" starts over at every full hour, so only what divides the hour is "every".
    if (step && 60 % Number(step[1]) === 0) return Number(step[1]) === 1 ? 'Every minute' : `Every ${step[1]} minutes`;
    return NUMBER.test(minute) ? (Number(minute) ? `Every hour at :${two(minute)}` : 'Every hour') : asTyped;
  }
  if (!NUMBER.test(minute) || !NUMBER.test(hour)) return asTyped;
  const at = ` at ${two(hour)}:${two(minute)}${zone}`;
  if (everyDay) return `Every day${at}`;
  if (day === '*') {
    if (weekday === '1-5') return `Monday to Friday${at}`;
    if (/^[0-7](,[0-7])*$/.test(weekday)) return `Every ${weekday.split(',').map((d) => DAYS[d % 7]).join(', ')}${at}`;
  } else if (weekday === '*' && NUMBER.test(day)) return `On day ${Number(day)} of the month${at}`;
  return asTyped;
}

/** How long until a moment: minutes and hours, then the day and the time. */
export function untilWords(iso, now = Date.now()) {
  const at = new Date(iso);
  const minutes = Math.ceil((at.getTime() - now) / 60000);
  if (Number.isNaN(minutes)) return '';
  if (minutes <= 1) return 'in a minute';
  if (minutes < 60) return `in ${minutes} min`;
  if (minutes < 12 * 60) return `in ${Math.round(minutes / 60)} h`;
  const time = `${two(at.getHours())}:${two(at.getMinutes())}`;
  if (minutes < 6 * 24 * 60) return `${DAYS[at.getDay()].slice(0, 3)} ${time}`;
  return `${at.toLocaleDateString('en-US', { month: 'short', day: 'numeric' })} ${time}`;
}

/** What starts an entry of `/api/upcoming`. */
export function startWords(item) {
  if (item.kind === 'cron') return cronWords(item.schedule, item.timezone);
  if (item.kind === 'webhook') return 'When its webhook is called';
  const how = { succeeded: 'ends well', failed: 'fails' }[item.source_outcome] || 'ends';
  return `When ${item.source_flow_name || 'another flow'} ${how}`;
}
