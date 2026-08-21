const titles = {
  home: ['Dashboard', 'Overview of pipeline activity.'],
  rotation: ['Auto-Rotation', 'Reports for the rotation stage.'],
  crop: ['Auto-Crop', 'Reports for the crop stage.'],
  autofill: ['Auto-Fill', 'Reports for the autofill stage.'],
  errors: ['Error Recovery & Management', 'Inspect, approve, and recover error batches from database.'],
};

const navLinks = document.querySelectorAll('.nav-link');
const panels = document.querySelectorAll('.view-panel');
const pageTitle = document.getElementById('pageTitle');
const pageSubtitle = document.getElementById('pageSubtitle');

navLinks.forEach(btn => {
  btn.addEventListener('click', () => {
    const view = btn.dataset.view;

    navLinks.forEach(b => b.classList.remove('active', 'bg-white/10', 'text-white'));
    btn.classList.add('active', 'bg-white/10', 'text-white');

    panels.forEach(p => p.classList.toggle('hidden', p.dataset.panel !== view));

    const [t, s] = titles[view] || titles.home;
    pageTitle.textContent = t;
    pageSubtitle.textContent = s;
  });
});

// ---------------------------------------------------------------------
// Per-stage panels: KPI tiles -> detail strip -> batch table -> download.
// Data is pulled live from the reports API (no limit -> full data set).
// ---------------------------------------------------------------------
const API_BASE = '';
const PAGE_SIZE = 10;

const STAGE_LABELS = {
  rotation: 'Auto-Rotation',
  crop: 'Auto-Crop',
  autofill: 'Auto-Fill',
};

const STAGE_DATA = {
  rotation: { label: STAGE_LABELS.rotation, batches: [], _page: 1 },
  crop: { label: STAGE_LABELS.crop, batches: [], _page: 1 },
  autofill: { label: STAGE_LABELS.autofill, batches: [], _page: 1 },
};

const STAGE_FIELD_MAP = {
  rotation: { success: 'rotated_success', failed: 'rotated_failed' },
  crop: { success: 'cropped_success', failed: 'cropped_failed' },
  autofill: { success: 'filled_success', failed: 'filled_failed' },
};

function formatDuration(totalSeconds) {
  if (totalSeconds == null) return { text: '—', minutes: 0 };
  const totalMinutes = Math.round(totalSeconds / 60);
  const h = Math.floor(totalMinutes / 60);
  const m = totalMinutes % 60;
  return { text: `${h}h ${m}m`, minutes: totalMinutes };
}

function formatDate(unixSeconds) {
  if (!unixSeconds) return '—';
  return new Date(unixSeconds * 1000).toISOString().slice(0, 10);
}

async function fetchStageData(stageKey) {
  const fields = STAGE_FIELD_MAP[stageKey];
  // No 'limit' param -> backend returns ALL matching rows for this stage.
  const res = await fetch(`${API_BASE}/reports/json/api?stage=${stageKey}`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const data = await res.json();
  const rows = data.results || [];

  const doneRows = rows.filter(r => r.kind === stageKey && r.status === 'done');

  // Dedupe by batch_name: keep only the most recent record per batch.
  const byBatchName = new Map();
  for (const r of doneRows) {
    const existing = byBatchName.get(r.batch_name);
    if (!existing || (r.recorded_at ?? 0) > (existing.recorded_at ?? 0)) {
      byBatchName.set(r.batch_name, r);
    }
  }
  const uniqueDoneRows = Array.from(byBatchName.values());

  const batches = uniqueDoneRows.map(r => {
    const { text: duration, minutes } = formatDuration(r.elapsed_seconds);
    return {
      kind: stageKey,
      batch: r.batch_name ?? r.job_id ?? '—',
      date: formatDate(r.recorded_at),
      recordedAt: r.recorded_at ?? 0,
      documents: r.total_images ?? 0,
      duration,
      minutes,
      success: r[fields.success] ?? 0,
      failed: r[fields.failed] ?? 0,
    };
  });

  return { label: STAGE_LABELS[stageKey], batches };
}

const KPI_DEFS = [
  { key: 'processed', label: 'Documents Processed', icon: 'M9 12h6M9 16h6M9 8h6M5 21h14a1 1 0 0 0 1-1V5a1 1 0 0 0-1-1H8L4 8v12a1 1 0 0 0 1 1z' },
  { key: 'time', label: 'Time Taken', icon: 'M12 8v4l3 3M21 12a9 9 0 1 1-18 0 9 9 0 0 1 18 0z' },
  { key: 'success', label: 'Success Rate', icon: 'M22 11.08V12a10 10 0 1 1-5.93-9.14M22 4 12 14.01l-3-3' },
  { key: 'errors', label: 'Errors', icon: 'M12 8v4m0 4h.01M10.29 3.86 1.82 18a2 2 0 0 0 1.71 3h16.94a2 2 0 0 0 1.71-3L13.71 3.86a2 2 0 0 0-3.42 0z' },
];

function computeKpis(stage) {
  const rows = stage.batches;
  if (!rows.length) {
    return {
      processed: { value: '0', hint: 'no batches yet' },
      time: { value: '0h 0m', hint: 'no batches yet' },
      success: { value: '0.0%', hint: 'no documents' },
      errors: { value: 0, hint: 'no failures' },
    };
  }
  const totalDocs = rows.reduce((s, r) => s + r.documents, 0);
  const totalMin = rows.reduce((s, r) => s + r.minutes, 0);
  const totalSuccess = rows.reduce((s, r) => s + r.success, 0);
  const totalFailed = rows.reduce((s, r) => s + r.failed, 0);
  const rate = totalDocs ? ((totalSuccess / totalDocs) * 100).toFixed(1) : '0.0';
  const h = Math.floor(totalMin / 60), m = totalMin % 60;
  return {
    processed: { value: totalDocs.toLocaleString(), hint: `across ${rows.length} batch${rows.length === 1 ? '' : 'es'}` },
    time: { value: `${h}h ${m}m`, hint: `avg ${(totalMin / rows.length).toFixed(0)}m / batch` },
    success: { value: `${rate}%`, hint: `${totalSuccess} of ${totalDocs} documents` },
    errors: { value: totalFailed, hint: totalFailed ? 'documents need review' : 'no failures' },
  };
}

function kpiDetailRows(kpiKey, stage) {
  const rows = stage.batches;
  if (!rows.length) return [{ label: 'No batches in this window', value: '—' }];
  if (kpiKey === 'processed') {
    return rows.map(r => ({ label: `${r.date} &middot; ${r.batch}`, value: `${r.documents} docs` }));
  }
  if (kpiKey === 'time') {
    const slowest = rows.reduce((a, b) => (b.minutes > a.minutes ? b : a));
    const fastest = rows.reduce((a, b) => (b.minutes < a.minutes ? b : a));
    return [
      { label: 'Slowest batch', value: `${slowest.batch} &middot; ${slowest.duration}` },
      { label: 'Fastest batch', value: `${fastest.batch} &middot; ${fastest.duration}` },
      ...rows.map(r => ({ label: r.batch, value: r.duration })),
    ];
  }
  if (kpiKey === 'success') {
    return rows.map(r => ({ label: r.batch, value: `${r.documents ? ((r.success / r.documents) * 100).toFixed(1) : '0.0'}%` }));
  }
  const withErrors = rows.filter(r => r.failed > 0);
  if (!withErrors.length) return [{ label: 'No failed documents in this window', value: '&mdash;' }];
  return withErrors.map(r => ({ label: r.batch, value: `${r.failed} failed` }));
}

function openKpiModal(stageKey, kpiKey) {
  const stage = STAGE_DATA[stageKey];
  const kpis = computeKpis(stage);
  const def = KPI_DEFS.find(d => d.key === kpiKey);

  document.getElementById('kpiModalStage').textContent = stage.label;
  document.getElementById('kpiModalTitle').textContent = def.label;

  const rows = kpiDetailRows(kpiKey, stage);
  const rowsHtml = rows.map(r => `
    <div class="flex items-center justify-between py-2.5 border-b border-brand-900/8 last:border-0">
      <span class="text-sm text-brand-900/60">${r.label}</span>
      <span class="text-sm font-semibold text-brand-900">${r.value}</span>
    </div>`).join('');

  document.getElementById('kpiModalBody').innerHTML = `
    <div class="mb-4 pb-4 border-b border-brand-900/10">
      <div class="text-3xl font-bold text-brand-900">${kpis[kpiKey].value}</div>
      <div class="text-xs text-brand-900/50 mt-1">${kpis[kpiKey].hint}</div>
    </div>
    <div class="flex flex-col">${rowsHtml}</div>`;

  document.getElementById('kpiModal').classList.remove('hidden');
}

function closeKpiModal() {
  document.getElementById('kpiModal').classList.add('hidden');
}

document.getElementById('kpiModalClose').addEventListener('click', closeKpiModal);
document.getElementById('kpiModalBackdrop').addEventListener('click', closeKpiModal);
document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape') closeKpiModal();
});

function highlightCol(kpiKey) {
  return { processed: 'documents', time: 'duration', success: 'success', errors: 'failed' }[kpiKey];
}

function renderStagePanel(stageKey) {
  const container = document.getElementById(`stage-body-${stageKey}`);
  if (!container) return;

  const stage = STAGE_DATA[stageKey];
  const kpis = computeKpis(stage);
  const activeKpi = stage._activeKpi || 'processed';
  const hlCol = highlightCol(activeKpi);

  const tilesHtml = KPI_DEFS.map(d => `
    <button type="button" data-kpi="${d.key}" data-stage="${stageKey}"
            class="kpi-tile text-left bg-white rounded-2xl p-5 ring-1 transition ${d.key === activeKpi ? 'ring-2 ring-brand-600' : 'ring-brand-900/10 hover:ring-brand-600/40'}">
      <div class="flex items-center justify-between mb-2">
        <span class="text-xs font-semibold uppercase tracking-wide text-brand-700/70">${d.label}</span>
        <svg class="w-4 h-4 text-brand-600/60" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8"><path d="${d.icon}"/></svg>
      </div>
      <div class="text-2xl font-bold text-brand-900">${kpis[d.key].value}</div>
      <div class="text-xs text-brand-900/50 mt-1">${kpis[d.key].hint}</div>
    </button>`).join('');

  const totalRows = stage.batches.length;
  const totalPages = Math.max(1, Math.ceil(totalRows / PAGE_SIZE));
  if (stage._page > totalPages) stage._page = totalPages;
  if (stage._page < 1) stage._page = 1;
  const currentPage = stage._page;
  const startIdx = (currentPage - 1) * PAGE_SIZE;
  const pageRows = stage.batches.slice(startIdx, startIdx + PAGE_SIZE);

  const rowsHtml = pageRows.length
    ? pageRows.map(r => `
      <tr class="border-t border-brand-900/8">
        <td class="px-4 py-2.5 text-sm text-brand-900">${r.batch}</td>
        <td class="px-4 py-2.5 text-sm text-brand-900/70">${r.date}</td>
        <td class="px-4 py-2.5 text-sm text-brand-900/70 ${hlCol === 'documents' ? 'font-semibold bg-brand-100/70' : ''}">${r.documents}</td>
        <td class="px-4 py-2.5 text-sm text-brand-900/70 ${hlCol === 'duration' ? 'font-semibold bg-brand-100/70' : ''}">${r.duration}</td>
        <td class="px-4 py-2.5 text-sm text-brand-900/70 ${hlCol === 'success' ? 'font-semibold bg-brand-100/70' : ''}">${r.success}</td>
        <td class="px-4 py-2.5 text-sm ${r.failed ? 'text-red-600' : 'text-brand-900/70'} ${hlCol === 'failed' ? 'font-semibold bg-brand-100/70' : ''}">${r.failed}</td>
        <td class="px-4 py-2.5 text-sm"><span class="px-2 py-0.5 rounded-full text-xs font-medium ${r.failed ? 'bg-gold/20 text-brand-900' : 'bg-brand-400/20 text-brand-700'}">${r.failed ? 'Completed w/ issues' : 'Completed'}</span></td>
      </tr>`).join('')
    : `<tr><td colspan="7" class="px-4 py-6 text-center text-sm text-brand-900/40">No completed batches yet.</td></tr>`;

  const rangeStart = totalRows === 0 ? 0 : startIdx + 1;
  const rangeEnd = Math.min(startIdx + PAGE_SIZE, totalRows);

  const paginationHtml = `
    <div class="flex items-center justify-between px-5 py-3 border-t border-brand-900/8">
      <div class="text-xs text-brand-900/50">
        Showing ${rangeStart}&ndash;${rangeEnd} of ${totalRows}
      </div>
      <div class="flex items-center gap-1">
        <button type="button" data-page="prev" data-stage="${stageKey}"
                class="px-2.5 py-1.5 rounded-lg text-xs font-semibold ring-1 ring-brand-900/10 text-brand-900/70 hover:bg-brand-900/5 disabled:opacity-40 disabled:pointer-events-none"
                ${currentPage <= 1 ? 'disabled' : ''}>
          Prev
        </button>
        <span class="px-2 text-xs text-brand-900/60">Page ${currentPage} of ${totalPages}</span>
        <button type="button" data-page="next" data-stage="${stageKey}"
                class="px-2.5 py-1.5 rounded-lg text-xs font-semibold ring-1 ring-brand-900/10 text-brand-900/70 hover:bg-brand-900/5 disabled:opacity-40 disabled:pointer-events-none"
                ${currentPage >= totalPages ? 'disabled' : ''}>
          Next
        </button>
      </div>
    </div>`;

  const logKey = `qcc_download_log_${stageKey}`;
  const log = JSON.parse(localStorage.getItem(logKey) || '[]');
  const logHtml = log.length
    ? log.slice(0, 5).map(e => `<div class="flex items-center justify-between text-xs text-brand-900/60 py-1.5 border-t border-brand-900/8"><span>${e.report}</span><span>${e.when}</span></div>`).join('')
    : `<div class="text-xs text-brand-900/45 py-1.5">No downloads yet.</div>`;

  container.innerHTML = `
    <div class="flex flex-col gap-6">
      <div class="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-5">${tilesHtml}</div>

      <div class="bg-white rounded-2xl ring-1 ring-brand-900/10 overflow-hidden">
        <div class="flex items-center justify-between px-5 pt-5">
          <h3 class="text-sm font-semibold text-brand-900">Batch details</h3>
          <button type="button" data-download="${stageKey}"
                  class="flex items-center gap-2 px-3.5 py-2 rounded-lg bg-brand-600 hover:bg-brand-700 text-white text-xs font-semibold transition">
            <svg class="w-4 h-4" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M12 3v12m0 0-4-4m4 4 4-4"/><path d="M4 17v3a1 1 0 0 0 1 1h14a1 1 0 0 0 1-1v-3"/></svg>
            Download report
          </button>
        </div>

        <div class="overflow-x-auto px-5 pb-2 pt-3">
          <table class="w-full min-w-[640px] border-collapse">
            <thead>
              <tr class="text-left text-xs font-semibold uppercase tracking-wide text-brand-900/50">
                <th class="px-4 py-2">Batch</th><th class="px-4 py-2">Date</th><th class="px-4 py-2">Documents</th>
                <th class="px-4 py-2">Duration</th><th class="px-4 py-2">Success</th><th class="px-4 py-2">Failed</th><th class="px-4 py-2">Status</th>
              </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
          </table>
        </div>

        ${paginationHtml}

        <div class="px-5 pb-5 pt-3 border-t border-brand-900/8">
          <div class="text-xs font-semibold uppercase tracking-wide text-brand-900/50 mb-1">Download log</div>
          <div id="download-log-${stageKey}">${logHtml}</div>
        </div>
      </div>
    </div>`;
}

function downloadStageReport(stageKey) {
  const stage = STAGE_DATA[stageKey];
  const header = ['Batch', 'Date', 'Documents', 'Duration', 'Success', 'Failed'];
  const rows = stage.batches.map(r => [r.batch, r.date, r.documents, r.duration, r.success, r.failed]);
  const csv = [header, ...rows].map(row => row.join(',')).join('\n');

  const blob = new Blob([csv], { type: 'text/csv' });
  const url = URL.createObjectURL(blob);
  const a = document.createElement('a');
  a.href = url;
  a.download = `${stageKey}-report-${new Date().toISOString().slice(0, 10)}.csv`;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(url);

  const logKey = `qcc_download_log_${stageKey}`;
  const log = JSON.parse(localStorage.getItem(logKey) || '[]');
  log.unshift({ report: `${STAGE_DATA[stageKey].label} report`, when: new Date().toLocaleString() });
  localStorage.setItem(logKey, JSON.stringify(log.slice(0, 20)));

  renderStagePanel(stageKey);
}

// ---------------------------------------------------------------------
// Home dashboard tiles — animated batch count + total images
// ---------------------------------------------------------------------
function animateCount(el, target, { duration = 900, formatter = (n) => n.toLocaleString() } = {}) {
  if (!el) return;
  const start = 0;
  const startTime = performance.now();
  const ease = (t) => 1 - Math.pow(1 - t, 3);

  function tick(now) {
    const elapsed = now - startTime;
    const progress = Math.min(elapsed / duration, 1);
    const eased = ease(progress);
    const value = Math.round(start + (target - start) * eased);
    el.textContent = formatter(value);
    if (progress < 1) {
      requestAnimationFrame(tick);
    } else {
      el.textContent = formatter(target);
    }
  }

  requestAnimationFrame(tick);
}

function updateHomeTile(stageKey) {
  const stage = STAGE_DATA[stageKey];
  const countEl = document.getElementById(`home-count-${stageKey}`);
  const hintEl = document.getElementById(`home-hint-${stageKey}`);
  if (!countEl) return;

  const batchCount = stage.batches.length;
  const totalDocs = stage.batches.reduce((s, r) => s + r.documents, 0);

  if (batchCount === 0) {
    countEl.textContent = '—';
    if (hintEl) hintEl.textContent = 'No reports yet';
    return;
  }

  animateCount(countEl, batchCount, {
    formatter: (n) => `${n.toLocaleString()} batch${n === 1 ? '' : 'es'}`,
  });

  if (hintEl) {
    animateCount(hintEl, totalDocs, {
      formatter: (n) => `${n.toLocaleString()} images total`,
    });
  }
}

// ---------------------------------------------------------------------
// Home dashboard chart (Chart.js)
// ---------------------------------------------------------------------
let homeChartInstance = null;

function renderHomeChart() {
  const canvas = document.getElementById('home-chart-canvas');
  if (!canvas || typeof Chart === 'undefined') return;

  const stageKeys = Object.keys(STAGE_DATA);
  const labels = stageKeys.map(key => STAGE_LABELS[key]);
  const batchCounts = stageKeys.map(key => STAGE_DATA[key].batches.length);
  const docCounts = stageKeys.map(key => STAGE_DATA[key].batches.reduce((s, r) => s + r.documents, 0));

  if (homeChartInstance) {
    homeChartInstance.destroy();
  }

  homeChartInstance = new Chart(canvas, {
    type: 'bar',
    data: {
      labels,
      datasets: [
        {
          label: 'Batches',
          data: batchCounts,
          backgroundColor: '#537921',
          borderRadius: 6,
          maxBarThickness: 64,
        },
      ],
    },
    options: {
      responsive: true,
      maintainAspectRatio: false,
      plugins: {
        legend: { display: false },
        tooltip: {
          callbacks: {
            label: (ctx) => `${ctx.parsed.y.toLocaleString()} batches`,
            afterLabel: (ctx) => `${docCounts[ctx.dataIndex].toLocaleString()} images total`,
          },
        },
      },
      scales: {
        y: { beginAtZero: true, ticks: { precision: 0 } },
        x: { grid: { display: false } },
      },
    },
  });
}

// ---------------------------------------------------------------------
// Home: combined, filterable, paginated table across all stages
// ---------------------------------------------------------------------
const homeTableState = { filter: 'all', page: 1 };

function getAllBatchesFlat() {
  return Object.keys(STAGE_DATA).flatMap(key =>
    STAGE_DATA[key].batches.map(b => ({ ...b, kind: b.kind || key }))
  );
}

function renderHomeTable() {
  const tbody = document.getElementById('home-table-body');
  const paginationEl = document.getElementById('home-table-pagination');
  if (!tbody || !paginationEl) return;

  const all = getAllBatchesFlat();
  const filtered = homeTableState.filter === 'all'
    ? all
    : all.filter(b => b.kind === homeTableState.filter);

  // most-recent-first
  filtered.sort((a, b) => (b.recordedAt ?? 0) - (a.recordedAt ?? 0));

  const totalRows = filtered.length;
  const totalPages = Math.max(1, Math.ceil(totalRows / PAGE_SIZE));
  if (homeTableState.page > totalPages) homeTableState.page = totalPages;
  if (homeTableState.page < 1) homeTableState.page = 1;
  const startIdx = (homeTableState.page - 1) * PAGE_SIZE;
  const pageRows = filtered.slice(startIdx, startIdx + PAGE_SIZE);

  tbody.innerHTML = pageRows.length
    ? pageRows.map(r => `
      <tr class="border-t border-brand-900/8">
        <td class="px-4 py-2.5 text-sm">
          <span class="px-2 py-0.5 rounded-full text-xs font-medium bg-brand-100 text-brand-700">${STAGE_LABELS[r.kind] ?? r.kind}</span>
        </td>
        <td class="px-4 py-2.5 text-sm text-brand-900">${r.batch}</td>
        <td class="px-4 py-2.5 text-sm text-brand-900/70">${r.date}</td>
        <td class="px-4 py-2.5 text-sm text-brand-900/70">${r.documents}</td>
        <td class="px-4 py-2.5 text-sm text-brand-900/70">${r.duration}</td>
        <td class="px-4 py-2.5 text-sm text-brand-900/70">${r.success}</td>
        <td class="px-4 py-2.5 text-sm ${r.failed ? 'text-red-600' : 'text-brand-900/70'}">${r.failed}</td>
      </tr>`).join('')
    : `<tr><td colspan="7" class="px-4 py-8 text-center text-sm text-brand-900/40">No batches found${homeTableState.filter !== 'all' ? ` for ${STAGE_LABELS[homeTableState.filter]}` : ''}.</td></tr>`;

  const rangeStart = totalRows === 0 ? 0 : startIdx + 1;
  const rangeEnd = Math.min(startIdx + PAGE_SIZE, totalRows);

  paginationEl.innerHTML = `
    <div class="flex items-center justify-between pt-3 border-t border-brand-900/8">
      <div class="text-xs text-brand-900/50">Showing ${rangeStart}&ndash;${rangeEnd} of ${totalRows}</div>
      <div class="flex items-center gap-1">
        <button type="button" data-home-page="prev"
                class="px-2.5 py-1.5 rounded-lg text-xs font-semibold ring-1 ring-brand-900/10 text-brand-900/70 hover:bg-brand-900/5 disabled:opacity-40 disabled:pointer-events-none"
                ${homeTableState.page <= 1 ? 'disabled' : ''}>
          Prev
        </button>
        <span class="px-2 text-xs text-brand-900/60">Page ${homeTableState.page} of ${totalPages}</span>
        <button type="button" data-home-page="next"
                class="px-2.5 py-1.5 rounded-lg text-xs font-semibold ring-1 ring-brand-900/10 text-brand-900/70 hover:bg-brand-900/5 disabled:opacity-40 disabled:pointer-events-none"
                ${homeTableState.page >= totalPages ? 'disabled' : ''}>
          Next
        </button>
      </div>
    </div>`;
}

function setHomeFilter(filterKey) {
  homeTableState.filter = filterKey;
  homeTableState.page = 1;

  document.querySelectorAll('.home-filter-btn').forEach(btn => {
    const active = btn.dataset.homeFilter === filterKey;
    btn.classList.toggle('bg-brand-600', active);
    btn.classList.toggle('text-white', active);
    btn.classList.toggle('text-brand-900/60', !active);
  });

  renderHomeTable();
}

// ---------------------------------------------------------------------
// Home: error batches (Auto Cropping Error / Autofill Error) from live DB
// ---------------------------------------------------------------------
const ERROR_PAGE_SIZE = 10;
const errorTableState = { rows: [], page: 1 };
const ERROR_COLUMNS = [
  { key: 'BatchName', label: 'Batch Name' },
  { key: 'StatusText', label: 'Status Text' },
  { key: 'Status', label: 'Status' },
  { key: 'BatchDirectory', label: 'Batch Directory' },
];

async function fetchErrorBatches() {
  const res = await fetch(`${API_BASE}/reports/status/api`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  const data = await res.json();
  if (data.status !== 'success') throw new Error(data.message || 'Unknown error');
  return data.data || [];
}

function renderErrorStats() {
  const statsEl = document.getElementById('error-stats');
  if (!statsEl) return;

  const rows = errorTableState.rows;

  if (!rows.length) {
    statsEl.innerHTML = '';
    return;
  }

  // Count rows by StatusText, e.g. "Auto Cropping Error" -> 30
  const counts = new Map();
  for (const row of rows) {
    const label = row.StatusText ?? row.Status ?? 'Unknown';
    counts.set(label, (counts.get(label) ?? 0) + 1);
  }

  // Sort descending by count so the biggest problem shows first
  const sorted = Array.from(counts.entries()).sort((a, b) => b[1] - a[1]);

  statsEl.innerHTML = sorted.map(([label, count]) => `
    <div class="bg-red-50 rounded-xl p-4 ring-1 ring-red-100">
      <div class="text-xs font-semibold uppercase tracking-wide text-red-700/70 mb-1">${label}</div>
      <div class="text-2xl font-bold text-red-700">${count.toLocaleString()}</div>
    </div>`).join('');
}

function renderErrorTable() {
  const wrap = document.getElementById('error-table-wrap');
  if (!wrap) return;

  const rows = errorTableState.rows;

  if (!rows.length) {
    wrap.innerHTML = `<div class="text-sm text-brand-900/40 text-center py-8">No batches currently need attention.</div>`;
    return;
  }

  const totalRows = rows.length;
  const totalPages = Math.max(1, Math.ceil(totalRows / ERROR_PAGE_SIZE));
  if (errorTableState.page > totalPages) errorTableState.page = totalPages;
  if (errorTableState.page < 1) errorTableState.page = 1;
  const startIdx = (errorTableState.page - 1) * ERROR_PAGE_SIZE;
  const pageRows = rows.slice(startIdx, startIdx + ERROR_PAGE_SIZE);

  const headHtml = ERROR_COLUMNS.map(c => `<th class="px-4 py-2 whitespace-nowrap">${c.label}</th>`).join('');

  const bodyHtml = pageRows.map(row => {
    const cells = ERROR_COLUMNS.map(c => {
      const val = row[c.key];
      const display = val === null || val === undefined || val === '' ? '—' : String(val);
      if (c.key === 'StatusText' || c.key === 'Status') {
        return `<td class="px-4 py-2.5 text-sm whitespace-nowrap"><span class="px-2 py-0.5 rounded-full text-xs font-medium bg-red-100 text-red-700">${display}</span></td>`;
      }
      if (c.key === 'BatchDirectory') {
        return `<td class="px-4 py-2.5 text-sm text-brand-900/60 max-w-xs truncate" title="${display}">${display}</td>`;
      }
      return `<td class="px-4 py-2.5 text-sm text-brand-900/70 whitespace-nowrap">${display}</td>`;
    }).join('');
    return `<tr class="border-t border-brand-900/8">${cells}</tr>`;
  }).join('');

  const rangeStart = totalRows === 0 ? 0 : startIdx + 1;
  const rangeEnd = Math.min(startIdx + ERROR_PAGE_SIZE, totalRows);

  wrap.innerHTML = `
    <table class="w-full min-w-[800px] border-collapse">
      <thead>
        <tr class="text-left text-xs font-semibold uppercase tracking-wide text-brand-900/50">${headHtml}</tr>
      </thead>
      <tbody>${bodyHtml}</tbody>
    </table>
    <div class="flex items-center justify-between pt-3">
      <div class="text-xs text-brand-900/50">Showing ${rangeStart}&ndash;${rangeEnd} of ${totalRows}</div>
      <div class="flex items-center gap-1">
        <button type="button" data-error-page="prev"
                class="px-2.5 py-1.5 rounded-lg text-xs font-semibold ring-1 ring-brand-900/10 text-brand-900/70 hover:bg-brand-900/5 disabled:opacity-40 disabled:pointer-events-none"
                ${errorTableState.page <= 1 ? 'disabled' : ''}>
          Prev
        </button>
        <span class="px-2 text-xs text-brand-900/60">Page ${errorTableState.page} of ${totalPages}</span>
        <button type="button" data-error-page="next"
                class="px-2.5 py-1.5 rounded-lg text-xs font-semibold ring-1 ring-brand-900/10 text-brand-900/70 hover:bg-brand-900/5 disabled:opacity-40 disabled:pointer-events-none"
                ${errorTableState.page >= totalPages ? 'disabled' : ''}>
          Next
        </button>
      </div>
    </div>`;
}

async function loadErrorBatches() {
  const wrap = document.getElementById('error-table-wrap');
  const statsEl = document.getElementById('error-stats');
  if (wrap) wrap.innerHTML = `<div class="text-sm text-brand-900/40 text-center py-8">Loading…</div>`;
  if (statsEl) statsEl.innerHTML = '';
  try {
    errorTableState.rows = await fetchErrorBatches();
    errorTableState.page = 1;
    renderErrorStats();
    renderErrorTable();
  } catch (err) {
    console.error('Failed to load error batches:', err);
    if (wrap) wrap.innerHTML = `<div class="text-sm text-red-600 text-center py-8">Failed to load error batches.</div>`;
  }
}

// ---------------------------------------------------------------------
// Init + single set of event listeners (no duplicates)
// ---------------------------------------------------------------------
let stagesLoaded = 0;
const TOTAL_STAGES = Object.keys(STAGE_DATA).length;

async function initStagePanel(stageKey) {
  const container = document.getElementById(`stage-body-${stageKey}`);
  if (container) {
    container.innerHTML = `<div class="text-sm text-brand-900/40 px-5 py-10 text-center">Loading report data…</div>`;
  }
  try {
    const { label, batches } = await fetchStageData(stageKey);
    STAGE_DATA[stageKey].label = label;
    STAGE_DATA[stageKey].batches = batches;
    STAGE_DATA[stageKey]._page = 1;
  } catch (err) {
    console.error(`Failed to load ${stageKey} report:`, err);
    if (container) {
      container.innerHTML = `<div class="text-sm text-red-600 px-5 py-10 text-center">Failed to load report data.</div>`;
    }
    stagesLoaded += 1;
    if (stagesLoaded === TOTAL_STAGES) { renderHomeChart(); renderHomeTable(); }
    return;
  }
  renderStagePanel(stageKey);
  updateHomeTile(stageKey);

  stagesLoaded += 1;
  if (stagesLoaded === TOTAL_STAGES) { renderHomeChart(); renderHomeTable(); }
}

document.querySelectorAll('main').forEach(main => {
  main.addEventListener('click', (e) => {
    const tile = e.target.closest('.kpi-tile');
    if (tile) {
      STAGE_DATA[tile.dataset.stage]._activeKpi = tile.dataset.kpi;
      renderStagePanel(tile.dataset.stage);
      openKpiModal(tile.dataset.stage, tile.dataset.kpi);
      return;
    }
    const dlBtn = e.target.closest('[data-download]');
    if (dlBtn) {
      downloadStageReport(dlBtn.dataset.download);
      return;
    }
    const pageBtn = e.target.closest('[data-page]');
    if (pageBtn) {
      const stage = STAGE_DATA[pageBtn.dataset.stage];
      if (pageBtn.dataset.page === 'prev') stage._page -= 1;
      if (pageBtn.dataset.page === 'next') stage._page += 1;
      renderStagePanel(pageBtn.dataset.stage);
      return;
    }

    const filterBtn = e.target.closest('[data-home-filter]');
    if (filterBtn) {
      setHomeFilter(filterBtn.dataset.homeFilter);
      return;
    }

    const homePageBtn = e.target.closest('[data-home-page]');
    if (homePageBtn) {
      if (homePageBtn.dataset.homePage === 'prev') homeTableState.page -= 1;
      if (homePageBtn.dataset.homePage === 'next') homeTableState.page += 1;
      renderHomeTable();
      return;
    }

    const errorPageBtn = e.target.closest('[data-error-page]');
    if (errorPageBtn) {
      if (errorPageBtn.dataset.errorPage === 'prev') errorTableState.page -= 1;
      if (errorPageBtn.dataset.errorPage === 'next') errorTableState.page += 1;
      renderErrorTable();
    }
  });
});

async function fetchAnalyticsData() {
  try {
    const res = await fetch(`${API_BASE}/api/analytics/errors`);
    if (!res.ok) return;
    const data = await res.json();
    if (!data.ok || !data.analytics) return;
    const a = data.analytics;

    const hs = document.getElementById('analytics-health-score');
    const hl = document.getElementById('analytics-health-label');
    const ce = document.getElementById('analytics-crop-error');
    const cs = document.getElementById('analytics-crop-sub');
    const fe = document.getElementById('analytics-fill-error');
    const fs = document.getElementById('analytics-fill-sub');
    const oe = document.getElementById('analytics-overall-error');
    const os = document.getElementById('analytics-overall-sub');

    if (hs) hs.textContent = `${a.overall.health_score}%`;
    if (hl) hl.textContent = a.overall.health_label;

    if (ce) ce.textContent = `${a.cropping.image_error_percentage}%`;
    if (cs) cs.textContent = `${a.cropping.failed_images} failed / ${a.cropping.total_images} images (${a.cropping.error_batches} error batches)`;

    if (fe) fe.textContent = `${a.autofill.image_error_percentage}%`;
    if (fs) fs.textContent = `${a.autofill.failed_images} failed / ${a.autofill.total_images} images (${a.autofill.error_batches} error batches)`;

    if (oe) oe.textContent = `${a.overall.error_percentage}%`;
    if (os) os.textContent = `${a.overall.live_db_error_batches} live DB error batch(es)`;
  } catch (e) {
    console.warn('Could not fetch analytics:', e);
  }
}

async function renderReportsErrorRecoveryPanel() {
  const wrap = document.getElementById('reports-err-table-wrap');
  if (!wrap) return;

  const rows = errorTableState.rows;
  if (!rows.length) {
    wrap.innerHTML = `<div class="text-sm text-brand-900/40 text-center py-6">No error batches found. System is running cleanly!</div>`;
    return;
  }

  const tableRows = rows.map((r, i) => {
    const dir = r.BatchDirectory || r.Directory || '—';
    return `
    <tr class="border-t border-brand-900/8 hover:bg-brand-900/[0.02] transition">
      <td class="px-4 py-3 text-sm font-mono text-brand-900 font-semibold">${escapeHtml(r.BatchID ?? '—')}</td>
      <td class="px-4 py-3 text-sm font-bold text-brand-900">${escapeHtml(r.BatchName ?? '—')}</td>
      <td class="px-4 py-3 text-sm">
        <span class="inline-flex items-center gap-1 px-2.5 py-1 rounded-full text-xs font-semibold bg-red-100 text-red-700">
          Status ${escapeHtml(r.Status ?? '')} &bull; ${escapeHtml(r.StatusText ?? 'Error')}
        </span>
      </td>
      <td class="px-4 py-3 text-sm text-brand-900">
        <div class="flex items-center gap-2 bg-brand-900/5 px-3 py-1.5 rounded-lg border border-brand-900/10 max-w-lg">
          <svg class="w-4 h-4 text-brand-700 shrink-0" fill="none" stroke="currentColor" stroke-width="2" viewBox="0 0 24 24">
            <path d="M3 7v10a2 2 0 002 2h14a2 2 0 002-2V9a2 2 0 00-2-2h-6l-2-2H5a2 2 0 00-2 2z"></path>
          </svg>
          <span class="font-mono text-xs text-brand-900 truncate" title="${escapeHtml(dir)}">${escapeHtml(dir)}</span>
        </div>
      </td>
    </tr>
  `;
  }).join('');

  wrap.innerHTML = `
    <table class="w-full min-w-[750px] border-collapse">
      <thead>
        <tr class="text-left text-xs font-semibold uppercase tracking-wide text-brand-900/50 border-b border-brand-900/10">
          <th class="px-4 py-2.5">Batch ID</th>
          <th class="px-4 py-2.5">Batch Name</th>
          <th class="px-4 py-2.5">Flagged Error Status</th>
          <th class="px-4 py-2.5">Subfolder Directory Location</th>
        </tr>
      </thead>
      <tbody>${tableRows}</tbody>
    </table>
  `;
}

document.getElementById('reports-err-refresh')?.addEventListener('click', () => {
  loadErrorBatches().then(renderReportsErrorRecoveryPanel);
  fetchAnalyticsData();
});

document.getElementById('error-refresh-btn')?.addEventListener('click', () => {
  loadErrorBatches().then(renderReportsErrorRecoveryPanel);
  fetchAnalyticsData();
});

Object.keys(STAGE_DATA).forEach(initStagePanel);
loadErrorBatches().then(renderReportsErrorRecoveryPanel);
fetchAnalyticsData();