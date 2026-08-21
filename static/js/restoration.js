(function () {
  "use strict";

  const PAGE_SIZE = 12;

  const state = {
    batch: null,   // { id, name, directory, docCountDb, status, statusText }
    all: [],       // restorable image records for the currently loaded batch
    filtered: [],
    page: 1,
    selected: new Set(),
  };

  const el = {
    grid: document.getElementById("grid"),
    emptyState: document.getElementById("empty-state"),
    pendingCount: document.getElementById("pending-count"),
    batchNameInput: document.getElementById("batch-name-input"),
    loadBatchBtn: document.getElementById("load-batch-btn"),
    searchInput: document.getElementById("search-input"),
    prevBtn: document.getElementById("prev-btn"),
    nextBtn: document.getElementById("next-btn"),
    pageLabel: document.getElementById("page-label"),
    refreshBtn: document.getElementById("refresh-btn"),
    restoreSelectedBtn: document.getElementById("restore-selected-btn"),
    selectedCount: document.getElementById("selected-count"),
    toast: document.getElementById("toast"),
    lightbox: document.getElementById("lightbox"),
    lightboxImg: document.getElementById("lightbox-img"),
    lightboxClose: document.getElementById("lightbox-close"),
    cardTemplate: document.getElementById("card-template"),
  };

  function showToast(message, kind) {
    el.toast.textContent = message;
    el.toast.className =
      "fixed bottom-6 left-1/2 z-50 -translate-x-1/2 rounded-lg border px-4.5 py-2.5 text-sm shadow-lg " +
      "bg-white text-slate-800 dark:bg-slate-800 dark:text-slate-100 " +
      (kind === "success" ? "border-primary" : kind === "error" ? "border-rose-400" : "border-slate-200 dark:border-slate-700");
    el.toast.classList.remove("hidden");
    clearTimeout(showToast._t);
    showToast._t = setTimeout(() => el.toast.classList.add("hidden"), 3200);
  }

  async function fetchBatch(batchName) {
    const res = await fetch(`/restoration/fetch_batches?batch_name=${encodeURIComponent(batchName)}`);
    const json = await res.json();
    if (!json.success) throw new Error(json.error || "Failed to load batch");
    return json;
  }

  async function loadBatch(batchName) {
    if (!batchName) {
      showToast("Enter a batch name first.", "error");
      return;
    }
    el.loadBatchBtn.disabled = true;
    el.loadBatchBtn.textContent = "Loading...";
    try {
      const json = await fetchBatch(batchName);

      state.batch = {
        id: json.batch_id,
        name: json.batch_name,
        directory: json.batch_directory,
        docCountDb: json.doc_count_db,
        status: json.status,
        statusText: json.status_text,
      };

      state.all = (json.restorable_images || []).map((img) => ({
        id: img.original_filename,
        backup_filename: img.backup_filename,
        original_filename: img.original_filename,
        batch_id: json.batch_id,
        batch_name: json.batch_name,
        batch_directory: json.batch_directory,
      }));

      state.selected.clear();
      applyFilters();
      showToast(`Loaded "${json.batch_name}" — ${state.all.length} image(s) awaiting restore.`, "success");
    } catch (err) {
      state.batch = null;
      state.all = [];
      applyFilters();
      showToast(err.message || "Failed to load batch", "error");
    } finally {
      el.loadBatchBtn.disabled = false;
      el.loadBatchBtn.textContent = "Load Batch";
    }
  }

  function applyFilters() {
    const q = el.searchInput.value.trim().toLowerCase();
    state.filtered = state.all.filter((r) => {
      if (!q) return true;
      return r.original_filename.toLowerCase().includes(q);
    });
    state.page = 1;
    render();
  }

  function buildCard(row) {
    const node = el.cardTemplate.content.firstElementChild.cloneNode(true);
    node.dataset.id = row.id;

    const preview = node.querySelector(".card-preview");
    const img = node.querySelector(".preview-img");
    const checkbox = node.querySelector(".select-checkbox");
    const badge = node.querySelector(".confidence-badge");
    const title = node.querySelector(".card-title");
    const meta = node.querySelector(".card-meta");
    const restoreBtn = node.querySelector(".restore-btn");

    const previewUrl = `/api/preview_file?batch_dir=${encodeURIComponent(row.batch_directory)}&filename=${encodeURIComponent(row.original_filename)}`;
    img.src = previewUrl;
    img.alt = `Backup preview for ${row.original_filename}`;
    img.addEventListener("click", () => openLightbox(img.src));
    img.addEventListener("error", () => {
      preview.innerHTML =
        '<div class="flex h-full items-center justify-center px-2 text-center text-xs text-slate-400 dark:text-slate-500">Preview unavailable<br>(backup file missing)</div>';
    });

    checkbox.checked = state.selected.has(row.id);
    checkbox.addEventListener("click", (e) => e.stopPropagation());
    checkbox.addEventListener("change", () => {
      if (checkbox.checked) state.selected.add(row.id);
      else state.selected.delete(row.id);
      updateSelectedUI();
    });

    badge.remove(); // no confidence concept for this flow
    title.textContent = row.original_filename;
    title.title = row.original_filename;
    meta.innerHTML = `Backup: ${row.backup_filename}<br>Batch: ${row.batch_name}`;

    restoreBtn.addEventListener("click", () => restoreOne(row, restoreBtn, node));

    return node;
  }

  async function restoreOne(row, btn, card) {
    btn.disabled = true;
    const originalLabel = btn.textContent;
    btn.textContent = "Restoring...";
    try {
      const res = await fetch("/db/restore_file", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ batch_dir: row.batch_directory, filename: row.original_filename }),
      });
      const json = await res.json();
      if (!json.success) throw new Error(json.error || "Restore failed");

      btn.textContent = "Restored";
      btn.className = "restore-btn w-full rounded-lg border border-primary bg-primary/10 px-3 py-2 text-sm font-semibold text-primary-dark dark:text-primary-light";
      showToast(`"${row.original_filename}" restored to its original location.`, "success");

      state.all = state.all.filter((r) => r.id !== row.id);
      state.selected.delete(row.id);
      setTimeout(() => {
        card.remove();
        updatePendingCount();
        if (el.grid.children.length === 0) applyFilters();
      }, 500);
    } catch (err) {
      btn.disabled = false;
      btn.textContent = originalLabel;
      btn.className = "restore-btn w-full rounded-lg border border-rose-400 bg-rose-50 px-3 py-2 text-sm font-semibold text-rose-600 dark:bg-transparent dark:text-rose-400";
      showToast(err.message || "Failed to restore image", "error");
    }
  }

  async function restoreSelected() {
    const ids = [...state.selected];
    if (ids.length === 0) return;
    el.restoreSelectedBtn.disabled = true;
    el.restoreSelectedBtn.textContent = "Restoring...";

    const rows = state.all.filter((r) => ids.includes(r.id));
    const results = await Promise.allSettled(
      rows.map((row) =>
        fetch("/db/restore_file", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ batch_dir: row.batch_directory, filename: row.original_filename }),
        }).then((res) => res.json().then((json) => ({ row, json })))
      )
    );

    const succeeded = [];
    const failed = [];
    results.forEach((r, i) => {
      if (r.status === "fulfilled" && r.value.json.success) succeeded.push(rows[i].id);
      else failed.push(rows[i]);
    });

    state.all = state.all.filter((r) => !succeeded.includes(r.id));
    succeeded.forEach((id) => state.selected.delete(id));

    if (failed.length) {
      showToast(`Restored ${succeeded.length}, ${failed.length} failed.`, "error");
    } else {
      showToast(`Restored ${succeeded.length} image(s).`, "success");
    }

    applyFilters();
    updateSelectedUI();
    el.restoreSelectedBtn.textContent = "Restore Selected (0)";
  }

  function updateSelectedUI() {
    const n = state.selected.size;
    el.selectedCount.textContent = n;
    el.restoreSelectedBtn.disabled = n === 0;
    el.restoreSelectedBtn.innerHTML = `Restore Selected (<span id="selected-count">${n}</span>)`;
  }

  function updatePendingCount() {
    el.pendingCount.textContent = `${state.all.length} pending`;
  }

  function render() {
    el.grid.innerHTML = "";
    updatePendingCount();

    if (state.filtered.length === 0) {
      el.emptyState.classList.remove("hidden");
      el.emptyState.querySelector("p") && (el.emptyState.querySelector("p").textContent =
        state.batch ? "No images awaiting restore in this batch." : "Load a batch to see restorable images.");
      el.pageLabel.textContent = "Page 0";
      el.prevBtn.disabled = true;
      el.nextBtn.disabled = true;
      return;
    }
    el.emptyState.classList.add("hidden");

    const totalPages = Math.max(1, Math.ceil(state.filtered.length / PAGE_SIZE));
    state.page = Math.min(state.page, totalPages);
    const start = (state.page - 1) * PAGE_SIZE;
    const pageItems = state.filtered.slice(start, start + PAGE_SIZE);

    pageItems.forEach((row) => el.grid.appendChild(buildCard(row)));

    el.pageLabel.textContent = `Page ${state.page} of ${totalPages}`;
    el.prevBtn.disabled = state.page <= 1;
    el.nextBtn.disabled = state.page >= totalPages;
    updateSelectedUI();
  }

  function openLightbox(src) {
    el.lightboxImg.src = src;
    el.lightbox.classList.remove("hidden");
  }

  function closeLightbox() {
    el.lightbox.classList.add("hidden");
    el.lightboxImg.src = "";
  }

  el.loadBatchBtn.addEventListener("click", () => loadBatch(el.batchNameInput.value.trim()));
  el.batchNameInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") loadBatch(el.batchNameInput.value.trim());
  });
  el.searchInput.addEventListener("input", applyFilters);
  el.prevBtn.addEventListener("click", () => {
    if (state.page > 1) { state.page -= 1; render(); }
  });
  el.nextBtn.addEventListener("click", () => {
    state.page += 1; render();
  });
  el.refreshBtn.addEventListener("click", () => {
    if (state.batch) loadBatch(state.batch.name);
  });
  el.restoreSelectedBtn.addEventListener("click", restoreSelected);
  el.lightboxClose.addEventListener("click", closeLightbox);
  el.lightbox.addEventListener("click", (e) => {
    if (e.target === el.lightbox) closeLightbox();
  });

  render(); // initial empty state
})();