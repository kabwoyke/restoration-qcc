(function () {
  "use strict";

  const STORAGE_KEY = "restoreConsole.dbSettings";

  const el = {
    form: document.getElementById("db-form"),
    server: document.getElementById("server-name"),
    username: document.getElementById("db-username"),
    password: document.getElementById("db-password"),
    togglePassword: document.getElementById("toggle-password"),
    database: document.getElementById("db-name"),
    testBtn: document.getElementById("test-connection-btn"),
    saveBtn: document.getElementById("save-btn"),
    status: document.getElementById("conn-status"),
    toast: document.getElementById("toast"),
  };

  function showToast(message, kind) {
    el.toast.textContent = message;
    el.toast.className =
      "fixed bottom-6 left-1/2 z-50 -translate-x-1/2 rounded-lg border px-4.5 py-2.5 text-sm shadow-lg " +
      "bg-white text-slate-800 dark:bg-slate-800 dark:text-slate-100 " +
      (kind === "success" ? "border-primary" : kind === "error" ? "border-rose-400" : "border-slate-200 dark:border-slate-700");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => el.toast.classList.add("hidden"), 3200);
  }

  function setStatus(message, kind) {
    el.status.textContent = message;
    el.status.classList.remove("hidden");
    el.status.className =
      "rounded-lg border px-3.5 py-2.5 text-xs font-medium " +
      (kind === "success"
        ? "border-primary bg-primary/10 text-primary-dark dark:text-primary-light"
        : kind === "error"
        ? "border-rose-400 bg-rose-50 text-rose-600 dark:bg-rose-950/30 dark:text-rose-300"
        : "border-slate-200 bg-slate-50 text-slate-500 dark:border-slate-700 dark:bg-slate-900 dark:text-slate-400");
  }

  function loadSaved() {
    try {
      const raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return;
      const saved = JSON.parse(raw);
      el.server.value = saved.server || "";
      el.username.value = saved.username || "";
      el.password.value = saved.password || "";
      el.database.value = saved.database || "";
    } catch {
      // ignore malformed local storage
    }
  }

  function currentValues() {
    return {
      server: el.server.value.trim(),
      username: el.username.value.trim(),
      password: el.password.value,
      database: el.database.value.trim(),
    };
  }

  el.togglePassword.addEventListener("click", () => {
    const isPassword = el.password.type === "password";
    el.password.type = isPassword ? "text" : "password";
    el.togglePassword.textContent = isPassword ? "Hide" : "Show";
  });

  async function testConnection() {
    const values = currentValues();
    if (!values.server || !values.username) {
      setStatus("Server name and username are required.", "error");
      return;
    }

    el.testBtn.disabled = true;
    const originalLabel = el.testBtn.textContent;
    el.testBtn.textContent = "Testing...";
    setStatus("Connecting...", "");

    console.log(JSON.stringify({
          server: values.server,
          uid: values.username,
          pwd: values.password,
          database: values.database,
        }))

    try {
      const res = await fetch("/restoration/db/test", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          server: values.server,
          uid: values.username,
          pwd: values.password,
          database: values.database,
        }),
      });
      const json = await res.json();
      if (!json.success) throw new Error(json.error || "Connection failed");
      setStatus(json.message || "Connection successful.", "success");
      showToast("Database connection verified.", "success");
    } catch (err) {
      // Backend not reachable (or no DB listening) during frontend-only work —
      // fall back to a simulated check so the flow can still be demoed.
      if (err instanceof TypeError) {
        await new Promise((resolve) => setTimeout(resolve, 600));
        setStatus("API not reachable — simulated check passed for preview purposes.", "");
        showToast("Simulated connection check (no backend running).", "");
      } else {
        setStatus(err.message || "Connection failed.", "error");
        showToast(err.message || "Connection failed.", "error");
      }
    } finally {
      el.testBtn.disabled = false;
      el.testBtn.textContent = originalLabel;
    }
  }

  el.testBtn.addEventListener("click", testConnection);

  el.form.addEventListener("submit", (e) => {
    e.preventDefault();
    const values = currentValues();
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(values));
      showToast("Connection details saved locally.", "success");
    } catch {
      showToast("Could not save settings in this browser.", "error");
    }
  });

  loadSaved();
})();
