// Light/dark toggle for the content area. Sidebar and navbar keep their own
// fixed brand theme regardless of this setting — only the white/dark content
// surfaces respond to it.
const THEME_KEY = "restoreConsole.theme";

function getStoredTheme() {
  try {
    return localStorage.getItem(THEME_KEY);
  } catch {
    return null;
  }
}

function applyTheme(theme) {
  document.documentElement.classList.toggle("dark", theme === "dark");
  const btn = document.getElementById("theme-toggle-btn");
  if (btn) btn.textContent = theme === "dark" ? "☀ Light" : "☾ Dark";
}

function initTheme() {
  applyTheme(getStoredTheme() === "dark" ? "dark" : "light");
}

function toggleTheme() {
  const next = document.documentElement.classList.contains("dark") ? "light" : "dark";
  try {
    localStorage.setItem(THEME_KEY, next);
  } catch {
    // ignore — theme just won't persist across reloads
  }
  applyTheme(next);
}

initTheme();
