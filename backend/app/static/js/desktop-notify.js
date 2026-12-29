// Browser notifications: when something starts to wait for you while the app is not in
// front of you. Chosen per browser; the phone has its own way (Settings → Notifications).
const KEY = 'orch_desktop_notify';
let seen = null;                    // ids already told about; null = nothing looked at yet

export function desktopNotifySupported() {
  return 'Notification' in window && window.isSecureContext;
}

export function desktopNotifyOn() {
  try {
    return desktopNotifySupported() && Notification.permission === 'granted'
      && localStorage.getItem(KEY) === '1';
  } catch { return false; }
}

/** Turn it on or off; resolves to whether it is on (the browser may refuse). */
export async function setDesktopNotify(on) {
  const granted = on && desktopNotifySupported()
    && (Notification.permission === 'granted' || await Notification.requestPermission() === 'granted');
  try { localStorage.setItem(KEY, granted ? '1' : '0'); } catch { return false; }
  return granted;
}

/** Tell about the items that were not there before. What waited already when the page
 *  opened is on the page, so the first look only remembers it. */
export function tellAbout(items) {
  const known = seen;
  seen = new Set(items.map((item) => item.id));
  if (!known || document.hasFocus()) return;
  for (const item of items.filter((i) => !known.has(i.id)).slice(0, 3)) {
    const gate = item.kind === 'gate';
    const title = item.kind === 'budget' ? 'A cost limit is used up' : gate ? `${item.flow_name || 'Flow'}: ${item.label}` : `Allow ${item.tool_name || 'a tool'}?`;
    // The tag makes several open tabs show one notification, not one each.
    const note = new Notification(title, {
      body: item.kind === 'budget' ? 'Allow more, or leave it waiting?' : (gate ? item.message : item.note) || item.session_title || 'Waiting for your decision', tag: item.id });
    note.onclick = () => {
      window.focus();
      location.hash = item.run_id ? `#/runs/${item.run_id}` : item.session_id ? `#/sessions/${item.session_id}` : '#/home';
      note.close();
    };
  }
}
