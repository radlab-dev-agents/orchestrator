// The map of the app: five sections, each with its pages. The sidebar shows the
// sections, the tabs under the top bar show the pages, and Ctrl+K lists them all.
// Routes never moved — an old link or bookmark still opens the same page.
export const NAV = [
  {
    key: 'home', label: 'Home', icon: 'home', pages: [
      { route: 'home', label: 'Home' },
      { route: 'dashboard', label: 'Dashboard' },
      { route: 'pinned', label: 'Pinned' },
      { route: 'archive', label: 'Archive' },
    ],
  },
  { key: 'chats', label: 'Chats', icon: 'chat', pages: [{ route: 'sessions', label: 'Chats' }] },
  {
    key: 'flows', label: 'Flows', icon: 'flow', pages: [
      { route: 'flows', label: 'Flows' },
      { route: 'runs', label: 'Runs' },
      { route: 'planned', label: 'Schedule' },
      { route: 'gallery', label: 'Ready-made' },
    ],
  },
  {
    key: 'library', label: 'Library', icon: 'library', pages: [
      { route: 'agents', label: 'Agents' },
      { route: 'prompts', label: 'Prompts' },
      { route: 'commands', label: 'Commands' },
      { route: 'groups', label: 'Groups' },
    ],
  },
  {
    key: 'settings', label: 'Settings', icon: 'settings', pages: [
      { route: 'settings', label: 'General' },
      { route: 'projects', label: 'Projects' },
      { route: 'machines', label: 'Machines' },
      { route: 'envs', label: 'Environments' },
      { route: 'providers', label: 'Providers' },
      { route: 'definitions', label: 'Tags' },
      { route: 'backup', label: 'Backup' },
      { route: 'stats', label: 'Analytics' },
    ],
  },
];

const ALIASES = { chat: 'sessions' };      // old links keep working

export function sectionOf(route) {
  const name = ALIASES[route] || route;
  return NAV.find((section) => section.pages.some((page) => page.route === name)) || null;
}
