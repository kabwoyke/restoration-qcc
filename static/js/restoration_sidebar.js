// Shared sidebar markup for the Restore UI module. Colors come from the
// tailwind.config theme tokens declared in each page's <head>.
const RESTORE_UI_NAV = [
  { href: "/restoration/home", key: "restoration", label: "Restoration",
    icon: '<path d="M3 10l9-7 9 7v9a2 2 0 0 1-2 2h-4a1 1 0 0 1-1-1v-5H9v5a1 1 0 0 1-1 1H4a2 2 0 0 1-2-2v-9z"/>' },
  { href: "/restoration/settings", key: "settings", label: "Settings",
    icon: '<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1z"/>' },
];

function renderSidebar(activeKey) {
  const mount = document.getElementById("sidebar-mount");
  if (!mount) return;

  const items = RESTORE_UI_NAV.map((item) => {
    const isActive = item.key === activeKey;
    const cls = isActive
      ? "flex items-center gap-3 rounded-lg bg-sidebar-active px-3 py-2.5 text-sm font-semibold text-white border border-primary/40"
      : "flex items-center gap-3 rounded-lg px-3 py-2.5 text-sm font-medium text-white/60 border border-transparent transition hover:bg-white/5 hover:text-white";
    return `
      <a href="${item.href}" class="${cls}">
        <svg xmlns="http://www.w3.org/2000/svg" width="18" height="18" viewBox="0 0 24 24" fill="none"
             stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">${item.icon}</svg>
        ${item.label}
      </a>`;
  }).join("");

  mount.innerHTML = `
    <aside class="fixed inset-y-0 left-0 z-20 flex w-60 flex-col border-r border-sidebar-border bg-sidebar">
      <div class="flex items-center gap-2.5 border-b border-sidebar-border px-5 py-4">
        <span class="h-3 w-3 rounded-full bg-primary shadow-[0_0_8px_theme(colors.primary)]"></span>
        <span class="text-[15px] font-semibold text-white">Restore Console</span>
      </div>
      <nav class="flex flex-1 flex-col gap-1 px-3 py-4">
        ${items}
      </nav>
      <div class="border-t border-sidebar-border px-4 py-3 text-[11px] text-white/40">
        Blank Page Detector &middot; Restore module
      </div>
    </aside>`;
}
