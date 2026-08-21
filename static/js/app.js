(() => {
  const $ = (id) => document.getElementById(id);
  const GAUGE_CIRC = 333.5;

  // ------------------------------------------------------------------
  // Generic helpers
  // ------------------------------------------------------------------
  async function postJSON(url, body) {
    const res = await fetch(url, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(body || {}),
    });
    let data;
    try { data = await res.json(); }
    catch (e) { data = { ok: false, error: `Bad response (HTTP ${res.status})` }; }
    if (!res.ok && data.ok === undefined) data.ok = false;
    return data;
  }
  async function getJSON(url) {
    const res = await fetch(url);
    try { return await res.json(); } catch (e) { return { ok: false, error: 'Bad response' }; }
  }
  function msg(elId, text, kind) {
    const el = $(elId);
    if (!el) return;
    el.textContent = text || '';
    el.className = 'inline-msg' + (kind ? ' ' + kind : '');
  }
  function escapeHtml(s) {
    return String(s ?? '').replace(/[&<>"']/g, c => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
    }[c]));
  }
  function toast(text, kind) {
    const host = $('toastHost');
    const el = document.createElement('div');
    el.className = 'toast-item' + (kind ? ' ' + kind : '');
    el.textContent = text;
    host.appendChild(el);
    setTimeout(() => el.remove(), 5000);
  }
  function setStatus(kind, text) {
    $('globalStatus').innerHTML = `<span class="dot dot-${kind}"></span>${text}`;
  }

  // ------------------------------------------------------------------
  // Nav / view switching
  // ------------------------------------------------------------------
  const VIEW_META = {
    rotation: { title: 'Auto-Rotation', subtitle: 'Classify page orientation & rotate upright' },
    crop: { title: 'Auto-Crop', subtitle: 'Batch black-border removal' },
    autofill: { title: 'Auto-Fill', subtitle: 'Fill black damage patches with white' },
    errors: { title: 'Error Recovery', subtitle: 'Real-time database error detection & manual recovery' },
    settings: { title: 'Automation & Settings', subtitle: 'Pipeline statuses, scheduler, models, Ollama fallback' },
    reports: { title: 'Reports & Analytics', subtitle: 'Every run persisted to disk, error rates & system health analytics' },
  };
  function showView(name) {
    document.querySelectorAll('.nav-btn').forEach(b => b.classList.toggle('active', b.dataset.view === name));
    document.querySelectorAll('.view').forEach(v => v.classList.toggle('hidden', v.id !== `view-${name}`));
    if (VIEW_META[name]) {
      $('topbarTitle').textContent = VIEW_META[name].title;
      $('topbarSubtitle').textContent = VIEW_META[name].subtitle;
    }
    if (name === 'reports') {
      fetchAnalytics();
    }
    if (name === 'errors') {
      initErrorRecoveryView();
    }
  }
  document.querySelectorAll('.nav-btn').forEach(btn => {
    btn.addEventListener('click', () => showView(btn.dataset.view));
  });

  const KIND_TO_PREFIX = { rotation: 'rot', crop: 'crop', autofill: 'fill' };
  const PREFIX_TO_VIEW = { rot: 'rotation', crop: 'crop', fill: 'autofill' };
  const NAV_BADGE = { rot: 'navRotBadge', crop: 'navCropBadge', fill: 'navFillBadge' };

  // ------------------------------------------------------------------
  // Per-stage controller factory
  // ------------------------------------------------------------------
  function createStage(kind, prefix) {
    const id = (name) => `${prefix}-${name}`;
    const state = { source: 'database', batches: [], dbCreds: null, dbDatabase: null, jobId: null, pollTimer: null };

    // ---- source toggle ----
    document.querySelectorAll(`.source-toggle[data-scope="${prefix}"] .toggle-btn`).forEach(btn => {
      btn.addEventListener('click', () => {
        document.querySelectorAll(`.source-toggle[data-scope="${prefix}"] .toggle-btn`).forEach(b => b.classList.remove('active'));
        btn.classList.add('active');
        state.source = btn.dataset.source;
        $(id('source-database')).classList.toggle('hidden', state.source !== 'database');
        $(id('source-folder')).classList.toggle('hidden', state.source !== 'folder');
        $(id('updateStatusRow')).classList.toggle('hidden', state.source !== 'database');
      });
    });

    // ---- database source ----
    $(id('btnDbConnect')).addEventListener('click', async () => {
      const server = $(id('dbServer')).value.trim();
      const driver = $(id('dbDriver')).value.trim();
      const uid = $(id('dbUser')).value.trim();
      const pwd = $(id('dbPass')).value;
      if (!server || !driver || !uid) { msg(id('dbConnectMsg'), 'Server, driver and username are required.', 'err'); return; }

      msg(id('dbConnectMsg'), 'Connecting...', '');
      setStatus('busy', 'Connecting');
      const data = await postJSON('/api/db/test', { server, driver, uid, pwd, stage: kind });
      if (!data.ok) { msg(id('dbConnectMsg'), data.error || 'Connection failed.', 'err'); setStatus('err', 'Connection failed'); return; }

      state.dbCreds = { server, driver, uid, pwd };
      const sel = $(id('dbDatabase'));
      sel.innerHTML = '';
      data.databases.forEach(name => {
        const opt = document.createElement('option'); opt.value = name; opt.textContent = name; sel.appendChild(opt);
      });
      $(id('dbDatabaseRow')).classList.remove('hidden');
      msg(id('dbConnectMsg'), `Connected -- ${data.databases.length} database(s) found.`, 'ok');
      setStatus('ok', 'Connected');
      refreshDbPill();
    });

    // ---- status column and filter ----
    $(id('btnDbListBatches')).addEventListener('click', async () => {
      let creds = state.dbCreds;
      if (!creds || !creds.server || !creds.pwd) {
        const server = $(id('dbServer')).value.trim();
        const driver = $(id('dbDriver')).value.trim();
        const uid = $(id('dbUser')).value.trim();
        const pwd = $(id('dbPass')).value;
        if (server && driver && uid) {
          creds = { server, driver, uid, pwd };
          state.dbCreds = creds;
        }
      }
      if (!creds || !creds.server) {
        msg(id('dbBatchesMsg'), 'Please click Connect or enter server credentials.', 'err');
        return;
      }
      const database = $(id('dbDatabase')).value || state.dbDatabase || '';
      if (!database) {
        msg(id('dbBatchesMsg'), 'Please click Connect to select a database.', 'err');
        return;
      }
      const status_column = $(id('dbStatusCol')).value;
      const status_filter = $(id('dbStatusFilter')).value.trim();
      const batch_id = ($(id('dbBatchId')) && $(id('dbBatchId')).value.trim()) || '';
      const batch_id_min = ($(id('dbBatchIdMin')) && $(id('dbBatchIdMin')).value.trim()) || '';
      const batch_id_max = ($(id('dbBatchIdMax')) && $(id('dbBatchIdMax')).value.trim()) || '';
      const batch_name = ($(id('dbBatchName')) && $(id('dbBatchName')).value.trim()) || '';
      state.dbDatabase = database;

      // Refresh the status autocomplete -- always unfiltered by other criteria.
      const distinct = await postJSON('/api/db/distinct', { ...creds, database, status_column });
      if (distinct.ok) {
        const dl = $(id('statusList'));
        if (dl) {
          dl.innerHTML = '';
          distinct.values.forEach(v => {
            const opt = document.createElement('option');
            opt.value = v;
            dl.appendChild(opt);
          });
        }
      }

      msg(id('dbBatchesMsg'), 'Querying batchtable...', '');
      setStatus('busy', 'Listing batches');
      const data = await postJSON('/api/db/batches', {
        ...creds,
        database,
        status_filter,
        status_column,
        batch_id,
        batch_id_min,
        batch_id_max,
        batch_name,
        stage: kind,   // lets the backend remember THIS stage's connection separately
      });
      if (!data.ok) { msg(id('dbBatchesMsg'), data.error || 'Query failed.', 'err'); setStatus('err', 'Query failed'); return; }

      loadBatches(data.batches);
      msg(id('dbBatchesMsg'), `${data.batches.length} batch(es) found.`, 'ok');
      setStatus('ok', `${data.batches.length} batch(es) loaded`);
      refreshDbPill();
      pollScheduler();
    });

    // ---- folder source ----
    $(id('btnFolderDiscover')).addEventListener('click', async () => {
      const parent_folder = $(id('folderPath')).value.trim();
      if (!parent_folder) { msg(id('folderDiscoverMsg'), 'Enter a parent folder path.', 'err'); return; }
      msg(id('folderDiscoverMsg'), 'Scanning folder...', '');
      setStatus('busy', 'Scanning folder');
      const data = await postJSON('/api/folder/discover', { parent_folder });
      if (!data.ok) { msg(id('folderDiscoverMsg'), data.error || 'Discovery failed.', 'err'); setStatus('err', 'Discovery failed'); return; }

      loadBatches(data.batches);
      msg(id('folderDiscoverMsg'), `${data.batches.length} batch folder(s) found.`, 'ok');
      setStatus('busy', 'Preparing QCCBackups folders');
      if (data.batches.length) {
        const prep = await postJSON('/api/folder/prepare', { batches: data.batches });
        if (prep.ok) applyPrepareResults(prep.results);
      }
      setStatus('ok', `${data.batches.length} batch(es) loaded`);
    });

    // ---- batch board ----
    function loadBatches(batches) {
      state.batches = batches.map(b => ({ ...b, _selected: true, _tag: '' }));
      renderBoard();
      $(id('panel-batches')).classList.remove('hidden');
      $(id('panel-actions')).classList.remove('hidden');
      $(id('panel-preview')).classList.add('hidden');
      $(id('panel-run')).classList.add('hidden');
      const badgeId = NAV_BADGE[prefix];
      if (badgeId && $(badgeId)) $(badgeId).textContent = batches.length;
      if (kind === 'rotation' && batches.length && $('rot-selectiveBatchDir')) {
        $('rot-selectiveBatchDir').value = batches[0].BatchDirectory || '';
      }
    }

    function renderBoard() {
      const board = $(id('batchBoard'));
      board.innerHTML = '';
      if (!state.batches.length) { board.innerHTML = '<div class="board-empty">No batches found.</div>'; return; }
      state.batches.forEach((b, idx) => {
        const row = document.createElement('div');
        row.className = 'board-row';
        const typeTag = b.DocumentType ? `<span class="src-tag">${escapeHtml(b.DocumentType)}</span>` : '';
        const idTag = b.BatchID ? `<span class="board-id" style="font-family:var(--mono);font-size:11px;color:var(--text-dim);margin-right:6px;">[ID ${b.BatchID}]</span>` : '';
        row.innerHTML = `
          <input type="checkbox" data-idx="${idx}" ${b._selected ? 'checked' : ''}>
          <div>
            <span class="board-name">${idTag}${escapeHtml(b.BatchName)} ${typeTag}</span>
            <span class="board-dir">${escapeHtml(b.BatchDirectory || '')}</span>
          </div>
          <span class="board-count">${b.ImageCount ?? '?'} img</span>
          <span class="board-tag">${escapeHtml(b._tag || '')}</span>
        `;
        row.querySelector('input').addEventListener('change', (e) => { state.batches[idx]._selected = e.target.checked; });
        board.appendChild(row);
      });
    }

    function applyPrepareResults(results) {
      results.forEach(r => {
        const b = state.batches.find(x => x.BatchName === r.batch_name);
        if (b) b._tag = 'backup: ' + r.status.replace('skipped ', '').replace(/[()]/g, '');
      });
      renderBoard();
    }

    $(id('btnSelectAll')).addEventListener('click', () => { state.batches.forEach(b => b._selected = true); renderBoard(); });
    $(id('btnSelectNone')).addEventListener('click', () => { state.batches.forEach(b => b._selected = false); renderBoard(); });

    function selectBatchRange(rangeStr) {
      if (!rangeStr || !state.batches.length) return;
      const str = rangeStr.trim();
      
      let targetIds = new Set();
      let isRange = false;
      let startVal = 0, endVal = 0;

      if (str.includes(',')) {
        str.split(',').forEach(item => {
          item = item.trim();
          if (item.includes('-')) {
            const [s, e] = item.split('-').map(x => parseInt(x.trim(), 10));
            if (!isNaN(s) && !isNaN(e)) {
              for (let i = Math.min(s, e); i <= Math.max(s, e); i++) targetIds.add(i);
            }
          } else if (!isNaN(parseInt(item, 10))) {
            targetIds.add(parseInt(item, 10));
          }
        });
      } else if (str.includes('-')) {
        isRange = true;
        const parts = str.split('-').map(s => parseInt(s.trim(), 10)).filter(n => !isNaN(n));
        if (parts.length >= 2) {
          startVal = Math.min(parts[0], parts[1]);
          endVal = Math.max(parts[0], parts[1]);
        } else if (parts.length === 1) {
          startVal = endVal = parts[0];
        }
      } else if (!isNaN(parseInt(str, 10))) {
        targetIds.add(parseInt(str, 10));
      }

      const minBatchId = Math.min(...state.batches.map(b => parseInt(b.BatchID, 10) || 0).filter(id => id > 0));
      const checkVal = targetIds.size > 0 ? Math.min(...targetIds) : startVal;
      const isBatchIdRange = checkVal >= 100 || (minBatchId && checkVal >= minBatchId / 2);

      let countSelected = 0;
      state.batches.forEach((b, idx) => {
        const rowNum = idx + 1;
        const bId = parseInt(b.BatchID, 10) || rowNum;
        const val = isBatchIdRange ? bId : rowNum;

        let isMatch = false;
        if (targetIds.size > 0) {
          isMatch = targetIds.has(val);
        } else if (isRange) {
          isMatch = (val >= startVal && val <= endVal);
        }

        b._selected = isMatch;
        if (isMatch) countSelected++;
      });

      renderBoard();
      const msgElem = $(id('rangeMsg'));
      if (msgElem) msg(id('rangeMsg'), `Selected ${countSelected} batch(es) matching '${rangeStr}' (${isBatchIdRange ? 'BatchID' : 'Row Index'})`, 'ok');
    }

    if ($(id('btnApplyRange'))) {
      $(id('btnApplyRange')).addEventListener('click', () => {
        const val = ($(id('rangeInput')) ? $(id('rangeInput')).value : '').trim();
        selectBatchRange(val);
      });
    }

    ['1', '2', '3'].forEach(num => {
      const btn = $(id(`btnPreset${num}`));
      if (btn) {
        btn.addEventListener('click', () => {
          const text = btn.textContent.trim();
          if ($(id('rangeInput'))) $(id('rangeInput')).value = text;
          selectBatchRange(text);
        });
      }
    });

    $(id('btnPrepareBackups')).addEventListener('click', async () => {
      const selected = getSelectedBatches();
      if (!selected.length) { msg(id('prepareMsg'), 'Select at least one batch.', 'err'); return; }
      msg(id('prepareMsg'), 'Creating QCCBackups folders...', '');
      const data = await postJSON('/api/folder/prepare', { batches: selected });
      if (!data.ok) { msg(id('prepareMsg'), data.error || 'Failed.', 'err'); return; }
      applyPrepareResults(data.results);
      msg(id('prepareMsg'), `Done -- ${data.results.length} batch(es) processed.`, 'ok');
    });

    function getSelectedBatches() { return state.batches.filter(b => b._selected); }

    // ---- extra params for each kind ----
    function extraParams() {
      if (kind === 'crop') {
        const threshold = parseInt($(id('threshold')).value, 10) || 150;
        const pipelineSel = $('crop-pipelineSelect') ? $('crop-pipelineSelect').value : 'none';
        const pipeline = pipelineSel === 'autofill' ? ['crop', 'autofill'] : null;
        return { threshold, ...(pipeline ? { pipeline } : {}) };
      }
      if (kind === 'autofill') return { threshold: parseInt($(id('threshold')).value, 10) || 50 };
      if (kind === 'rotation') {
        const deskew = $(id('deskew')).checked;
        const pipelineSel = $('rot-pipelineSelect') ? $('rot-pipelineSelect').value : 'default';
        let pipeline = null;
        if (pipelineSel === 'full') {
          pipeline = ['rotation', 'crop', 'autofill'];
        } else if (pipelineSel === 'crop') {
          pipeline = ['rotation', 'crop'];
        } else if (pipelineSel === 'autofill') {
          pipeline = ['rotation', 'autofill'];
        } else if (pipelineSel === 'none') {
          pipeline = ['rotation'];
        }
        return { deskew, ...(pipeline ? { pipeline } : {}) };
      }
      return {};
    }

    // ---- preview ----
    $(id('btnPreview')).addEventListener('click', async () => {
      const selected = getSelectedBatches();
      if (!selected.length) { toast('Select at least one batch first.', 'err'); return; }

      const sample_size = parseInt($(id('sampleSize')).value, 10) || 6;
      $(id('panel-preview')).classList.remove('hidden');
      const grid = $(id('previewGrid'));
      grid.innerHTML = '';
      msg(id('previewMeta'), 'Generating preview -- nothing is written to disk...', '');
      setStatus('busy', 'Generating preview');

      for (const b of selected) {
        const payload = { kind, batch_directory: b.BatchDirectory, sample_size, ...extraParams() };
        if (kind === 'rotation') {
          payload.document_type = $(id('docTypeOverride')).value.trim() || b.DocumentType || '';
          payload.deskew = $(id('deskew')).checked;
        }

        const data = await postJSON('/api/preview', payload);
        if (!data.ok) {
          const err = document.createElement('div');
          err.className = 'inline-msg err';
          err.style.gridColumn = '1 / -1';
          err.textContent = `${b.BatchName}: ${data.error}`;
          grid.appendChild(err);
          continue;
        }
        const header = document.createElement('div');
        header.style.gridColumn = '1 / -1';
        const profileNote = data.model_profile ? ` &mdash; model profile: <code>${escapeHtml(data.model_profile)}</code>` : '';
        header.innerHTML = `<strong style="font-family:var(--mono);font-size:12px;color:var(--txt)">${escapeHtml(b.BatchName)}</strong> <span class="inline-msg">-- ${data.sample_count} of ${data.total_images} image(s) sampled${profileNote}</span>`;
        grid.appendChild(header);
        data.previews.forEach(p => grid.appendChild(previewCard(p)));
      }

      msg(id('previewMeta'), `Preview complete for ${selected.length} batch(es).`, '');
      setStatus('ok', 'Preview ready');
    });

    // ---- preview card ----
    function previewCard(p) {
      const card = document.createElement('div');
      card.className = 'preview-card';
      if (p.status === 'error') {
        // Show error message
        card.innerHTML = `
          <div class="preview-meta">
            <span>${escapeHtml(p.filename)}</span>
            <span class="status-pill status-error">error</span>
          </div>
          <div style="padding:6px 11px; font-size:11px; color:var(--err); background:var(--s1); border-top:1px solid var(--brd);">
            ${escapeHtml(p.error || 'unknown error')}
          </div>
        `;
        return card;
      }
      const pillClass = (p.status === 'cropped' || p.status === 'rotated' || p.status === 'filled') ? 'status-cropped' : 'status-unchanged';
      let extra = '';
      if (kind === 'rotation') {
        extra = `<span>${p.angle}&deg; &middot; conf ${p.confidence} ${p.source === 'ollama' ? '<span class="src-tag">ollama</span>' : ''}</span>`;
      }
      card.innerHTML = `
        <div class="preview-imgs">
          <figure><img src="data:image/jpeg;base64,${p.before}"><figcaption>BEFORE</figcaption></figure>
          <figure><img src="data:image/jpeg;base64,${p.after}"><figcaption>AFTER</figcaption></figure>
        </div>
        <div class="preview-meta">
          <span>${escapeHtml(p.filename)}</span>
          ${extra}
          <span class="status-pill ${pillClass}">${p.status}</span>
        </div>`;
      return card;
    }

    // ---- run ----
    $(id('btnRun')).addEventListener('click', () => {
      const selected = getSelectedBatches();
      if (!selected.length) { toast('Select at least one batch first.', 'err'); return; }
      $('confirmCount').textContent = selected.length;
      const titleMap = {
        rotation: 'Confirm rotation run',
        crop: 'Confirm crop run',
        autofill: 'Confirm auto-fill run'
      };
      $('confirmTitle').textContent = titleMap[kind] || 'Confirm run';
      $('confirmModal').classList.remove('hidden');
      $('confirmModal').dataset.forStage = prefix;
    });

    async function startRun(trigger) {
      const selected = getSelectedBatches();
      const update_status = $(id('updateStatus')).checked && state.source === 'database';
      const payload = {
        kind,
        batches: selected.map(b => ({ BatchID: b.BatchID, BatchName: b.BatchName, BatchDirectory: b.BatchDirectory, DocumentType: b.DocumentType, _server_creds: b._server_creds })),
        update_status,
        ...extraParams(),
      };
      if (update_status && state.dbCreds && state.dbDatabase) payload.db_creds = { ...state.dbCreds, database: state.dbDatabase };

      $(id('panel-run')).classList.remove('hidden');
      $(id('resultsWrap')).classList.add('hidden');
      $(id('resultsBody')).innerHTML = '';
      $(id('logPanel')).innerHTML = '';
      $(id('btnRun')).disabled = true;
      setStatus('busy', 'Running');

      const data = await postJSON('/api/run/start', payload);
      if (!data.ok) {
        toast('Failed to start job: ' + (data.error || 'unknown error'), 'err');
        $(id('btnRun')).disabled = false;
        setStatus('err', 'Failed to start');
        return;
      }
      state.jobId = data.job_id;
      if (state.pollTimer) clearInterval(state.pollTimer);
      state.pollTimer = setInterval(pollJob, 900);
      pollJob();
    }

    $(id('btnCancelJob')).addEventListener('click', async () => {
      if (!state.jobId) return;
      await postJSON(`/api/run/cancel/${state.jobId}`, {});
    });

    if ($(id('btnPauseJob'))) {
      $(id('btnPauseJob')).addEventListener('click', async () => {
        if (!state.jobId) return;
        await postJSON(`/api/run/pause/${state.jobId}`, {});
      });
    }

    if ($(id('btnResumeJob'))) {
      $(id('btnResumeJob')).addEventListener('click', async () => {
        if (!state.jobId) return;
        await postJSON(`/api/run/resume/${state.jobId}`, {});
      });
    }

    // CSV download
    $(id('btnDownloadCSV')).addEventListener('click', () => {
      if (state.jobId) {
        window.open(`/api/run/csv/${state.jobId}`, '_blank');
      }
    });

    async function pollJob() {
      if (!state.jobId) return;
      const data = await getJSON(`/api/run/status/${state.jobId}`);
      if (!data.ok) return;

      const pctFiles = data.files_total_current ? data.files_done_current / data.files_total_current : 0;
      const overall = data.batches_total
        ? Math.min(1, (data.batches_done + (data.status === 'running' ? pctFiles : 0)) / data.batches_total) : 0;

      const offset = GAUGE_CIRC * (1 - overall);
      $(id('gaugeFill')).style.strokeDashoffset = offset.toFixed(1);
      $(id('gaugePct')).textContent = Math.round(overall * 100) + '%';
      $(id('gaugeSub')).textContent = `batch ${data.batches_done} / ${data.batches_total}`;

      $(id('runCurrentBatch')).textContent = data.current_batch || '\u2014';
      $(id('runCurrentFile')).textContent = data.current_file || '\u2014';
      $(id('runFilesProgress')).textContent = data.files_total_current ? `${data.files_done_current} / ${data.files_total_current}` : '\u2014';
      $(id('runTrigger')).textContent = data.trigger || '\u2014';
      $(id('runStatus')).textContent = data.status === 'paused' ? 'paused' : data.status;

      // Update Pause/Resume button toggles
      if ($(id('btnPauseJob')) && $(id('btnResumeJob'))) {
        if (data.status === 'paused' || data.pause_requested) {
          $(id('btnPauseJob')).style.display = 'none';
          $(id('btnResumeJob')).style.display = 'inline-block';
        } else if (data.status === 'running') {
          $(id('btnPauseJob')).style.display = 'inline-block';
          $(id('btnResumeJob')).style.display = 'none';
        } else {
          $(id('btnPauseJob')).style.display = 'none';
          $(id('btnResumeJob')).style.display = 'none';
        }
      }

      const logPanel = $(id('logPanel'));
      logPanel.innerHTML = data.log.map(l => `<div class="${l.includes('ERROR') || l.includes('FAILED') ? 'err' : ''}">${escapeHtml(l)}</div>`).join('');
      logPanel.scrollTop = logPanel.scrollHeight;

      renderResultsTable(data.results, data.trigger || '');

      if (data.status !== 'running' && data.status !== 'paused') {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
        $(id('btnRun')).disabled = false;
        setStatus(data.status === 'done' ? 'ok' : (data.status === 'error' ? 'err' : 'idle'), data.status === 'done' ? 'Run complete' : data.status);
        if (data.status === 'done') {
          $(id('btnDownloadCSV')).style.display = 'inline-block';
        }
      }
    }

    function renderResultsTable(results, jobTrigger) {
      if (!results || !results.length) return;
      $(id('resultsWrap')).classList.remove('hidden');
      const body = $(id('resultsBody'));
      body.innerHTML = '';
      results.forEach(r => {
        const tr = document.createElement('tr');
        // When a stage runs as part of a chain, skip_backup=True means no
        // backup accounting was done (the first stage in the chain already
        // moved originals).  Detect this by checking both counters are 0
        // and the trigger label contains "chained".
        const isChained = (jobTrigger || '').includes('chained');
        const backupCell = (r.moved_to_backup === 0 && r.already_backed_up === 0 && isChained)
          ? '<span style="color:var(--muted)" title="Backup was done by the first stage in this chain">\u2014 (prior stage)</span>'
          : `${r.moved_to_backup} new / ${r.already_backed_up} existing`;
        if (r.status === 'error') {
          tr.innerHTML = `<td>${escapeHtml(r.batch_name)}</td><td colspan="6" style="color:var(--err)">${escapeHtml(r.error)}</td>`;
        } else if (kind === 'crop') {
          tr.innerHTML = `
            <td>${escapeHtml(r.batch_name)}</td><td>${r.total_images}</td>
            <td style="color:var(--ok)">${r.cropped_success}</td><td>${r.cropped_unchanged}</td>
            <td style="color:${r.cropped_failed ? 'var(--err)' : 'inherit'}">${r.cropped_failed}</td>
            <td>${backupCell}</td>
            <td>${r.elapsed_seconds != null ? r.elapsed_seconds + 's' : '\u2014'}</td>`;
        } else if (kind === 'autofill') {
          tr.innerHTML = `
            <td>${escapeHtml(r.batch_name)}</td><td>${r.total_images}</td>
            <td style="color:var(--ok)">${r.filled_success}</td><td>${r.filled_unchanged}</td>
            <td style="color:${r.filled_failed ? 'var(--err)' : 'inherit'}">${r.filled_failed}</td>
            <td>${backupCell}</td>
            <td>${r.elapsed_seconds != null ? r.elapsed_seconds + 's' : '\u2014'}</td>`;
        } else {
          tr.innerHTML = `
            <td>${escapeHtml(r.batch_name)}</td><td>${r.total_images}</td>
            <td style="color:var(--ok)">${r.rotated_success}</td><td>${r.rotated_unchanged}</td>
            <td style="color:${r.rotated_failed ? 'var(--err)' : 'inherit'}">${r.rotated_failed}</td>
            <td>${r.ollama_assisted || 0}</td>
            <td>${backupCell}</td>
            <td>${r.elapsed_seconds != null ? r.elapsed_seconds + 's' : '\u2014'}</td>`;
        }
        body.appendChild(tr);
      });
    }

    function attachJob(jobId) {
      if (state.jobId === jobId && state.pollTimer) return;
      state.jobId = jobId;
      // Reset gauge and info rows so stale data from a previous job isn't shown
      const fill = $(id('gaugeFill'));
      if (fill) fill.style.strokeDashoffset = GAUGE_CIRC.toFixed(1);
      const pct = $(id('gaugePct'));
      if (pct) pct.textContent = '0%';
      const sub = $(id('gaugeSub'));
      if (sub) sub.textContent = 'batch 0 / 0';
      $(id('runCurrentBatch')).textContent = '\u2014';
      $(id('runCurrentFile')).textContent = '\u2014';
      $(id('runFilesProgress')).textContent = '\u2014';
      $(id('runTrigger')).textContent = '\u2014';
      $(id('runStatus')).textContent = 'running';
      $(id('panel-run')).classList.remove('hidden');
      $(id('btnRun')).disabled = true;
      $(id('btnDownloadCSV')).style.display = 'none';
      setStatus('busy', 'Running');
      if (state.pollTimer) clearInterval(state.pollTimer);
      state.pollTimer = setInterval(pollJob, 900);
      pollJob();
    }

    return { state, startRun, attachJob, loadBatches, prefix };
  }

  const rotStage = createStage('rotation', 'rot');
  const cropStage = createStage('crop', 'crop');
  const fillStage = createStage('autofill', 'fill');
  const STAGES = { rot: rotStage, crop: cropStage, fill: fillStage };

  // shared confirm modal
  $('btnConfirmCancel').addEventListener('click', () => $('confirmModal').classList.add('hidden'));
  $('btnConfirmRun').addEventListener('click', () => {
    const p = $('confirmModal').dataset.forStage;
    $('confirmModal').classList.add('hidden');
    if (STAGES[p]) STAGES[p].startRun('manual');
  });

  // ------------------------------------------------------------------
  // Theme toggle
  // ------------------------------------------------------------------
  let currentTheme = 'dark';
  async function toggleTheme() {
    const newTheme = currentTheme === 'dark' ? 'light' : 'dark';
    const data = await postJSON('/api/theme', { theme: newTheme });
    if (data.ok) {
      currentTheme = newTheme;
      document.getElementById('appShell').classList.toggle('light-theme', newTheme === 'light');
      $('themeToggle').textContent = newTheme === 'dark' ? '🌓' : '☀️';
    }
  }
  $('themeToggle').addEventListener('click', toggleTheme);

  // ------------------------------------------------------------------
  // Settings / Automation view
  // ------------------------------------------------------------------
  async function loadSettings() {
    const data = await getJSON('/api/settings');
    if (!data.ok) { toast('Failed to load settings.', 'err'); return; }
    const s = data.settings;

    // Pipeline
    $('set-rot-in').value = s.pipeline.rotation.in_status;
    $('set-rot-out').value = s.pipeline.rotation.out_status;
    $('set-rot-code').value = s.pipeline.rotation.out_code;
    $('set-rot-status-col').value = s.pipeline.rotation.status_column || 'StatusText';

    $('set-crop-in').value = s.pipeline.crop.in_status;
    $('set-crop-out').value = s.pipeline.crop.out_status;
    $('set-crop-code').value = s.pipeline.crop.out_code;
    $('set-crop-status-col').value = s.pipeline.crop.status_column || 'StatusText';

    $('set-fill-in').value = s.pipeline.autofill.in_status;
    $('set-fill-out').value = s.pipeline.autofill.out_status;
    $('set-fill-code').value = s.pipeline.autofill.out_code;
    $('set-fill-status-col').value = s.pipeline.autofill.status_column || 'StatusText';

    $('set-rotation-next').value = s.scheduler.rotation_next || 'none';

    // Scheduler
    $('set-rot-sched-enabled').checked = !!s.scheduler.rotation.enabled;
    $('set-rot-interval').value = s.scheduler.rotation.interval_minutes;
    $('set-rot-count').value = s.scheduler.rotation.batch_count_trigger;

    $('set-crop-sched-enabled').checked = !!s.scheduler.crop.enabled;
    $('set-crop-interval').value = s.scheduler.crop.interval_minutes;
    $('set-crop-count').value = s.scheduler.crop.batch_count_trigger;

    $('set-fill-sched-enabled').checked = !!s.scheduler.autofill.enabled;
    $('set-fill-interval').value = s.scheduler.autofill.interval_minutes;
    $('set-fill-count').value = s.scheduler.autofill.batch_count_trigger;

    // Reflect enabled state visually for all three stages
    _applySchedState('rotation', !!s.scheduler.rotation.enabled);
    _applySchedState('crop',     !!s.scheduler.crop.enabled);
    _applySchedState('autofill', !!s.scheduler.autofill.enabled);

    // Ollama
    $('set-ollama-enabled').checked = !!s.ollama.enabled;
    $('set-ollama-url').value = s.ollama.base_url;
    $('set-ollama-model').value = s.ollama.model;
    $('set-ollama-trigger').value = s.ollama.trigger;
    $('set-ollama-threshold').value = s.ollama.confidence_threshold;
    $('set-ollama-timeout').value = s.ollama.timeout_seconds;

    // Selective/prompt-driven Ollama rotation (independent toggle)
    $('set-ollama-selective-enabled').checked = !!s.ollama.selective_enabled;
    $('set-ollama-selective-model').value = s.ollama.selective_model || 'qwen2.5vl';

    // prefill status filters
    $('rot-dbStatusFilter').value = s.pipeline.rotation.in_status;
    $('rot-dbStatusCol').value = s.pipeline.rotation.status_column || 'StatusText';
    $('crop-dbStatusFilter').value = s.pipeline.crop.in_status;
    $('crop-dbStatusCol').value = s.pipeline.crop.status_column || 'StatusText';
    $('fill-dbStatusFilter').value = s.pipeline.autofill.in_status;
    $('fill-dbStatusCol').value = s.pipeline.autofill.status_column || 'StatusText';

    // Theme
    if (s.theme === 'light') {
      currentTheme = 'light';
      document.getElementById('appShell').classList.add('light-theme');
      $('themeToggle').textContent = '☀️';
    } else {
      currentTheme = 'dark';
      document.getElementById('appShell').classList.remove('light-theme');
      $('themeToggle').textContent = '🌓';
    }

    renderProfiles(s.orientation_models || []);
    renderDbConnections(s.db_connections || { rotation: [], crop: [], autofill: [] });
  }

  // ---- database connections management ----
  let dbConnsData = { rotation: [], crop: [], autofill: [] };

  function renderDbConnections(conns) {
    dbConnsData = {
      rotation: [...(conns.rotation || [])],
      crop: [...(conns.crop || [])],
      autofill: [...(conns.autofill || [])],
    };
    const host = $('dbConnRows');
    if (!host) return;
    host.innerHTML = '';

    const allList = [];
    ['rotation', 'crop', 'autofill'].forEach(stage => {
      (dbConnsData[stage] || []).forEach((c, idx) => {
        allList.push({ ...c, stage, origStage: stage, origIdx: idx });
      });
    });

    if (!allList.length) {
      host.innerHTML = '<p class="inline-msg" style="margin:8px 0;">No saved database connections yet. Click <strong>+ Add database connection</strong> below to add one.</p>';
      return;
    }

    allList.forEach((item, listIdx) => {
      const row = document.createElement('div');
      row.className = 'db-conn-row';
      row.style.cssText = 'background:var(--bg);border:1px solid var(--border);border-radius:6px;padding:10px;margin-bottom:8px;display:grid;grid-template-columns:110px 1fr 1fr 1fr 100px 100px auto auto;gap:8px;align-items:center;';
      row.innerHTML = `
        <label style="font-size:11px;">Stage
          <select data-f="stage">
            <option value="rotation" ${item.stage === 'rotation' ? 'selected' : ''}>Rotation</option>
            <option value="crop" ${item.stage === 'crop' ? 'selected' : ''}>Crop</option>
            <option value="autofill" ${item.stage === 'autofill' ? 'selected' : ''}>Auto-Fill</option>
          </select>
        </label>
        <label style="font-size:11px;">Server<input type="text" data-f="server" value="${escapeHtml(item.server || '')}" placeholder="192.168.1.12"></label>
        <label style="font-size:11px;">Driver<input type="text" data-f="driver" value="${escapeHtml(item.driver || 'ODBC Driver 17 for SQL Server')}"></label>
        <label style="font-size:11px;">Database<input type="text" data-f="database" value="${escapeHtml(item.database || '')}" placeholder="SF_DOCUMENTS"></label>
        <label style="font-size:11px;">Username<input type="text" data-f="uid" value="${escapeHtml(item.uid || 'sa')}"></label>
        <label style="font-size:11px;">Password<input type="password" data-f="pwd" value="${escapeHtml(item.pwd || '')}" placeholder="&#8226;&#8226;&#8226;&#8226;&#8226;&#8226;"></label>
        <button class="btn btn-ghost btn-sm btn-test-conn" type="button" style="margin-top:14px;">Test</button>
        <button class="btn btn-danger btn-sm btn-remove-conn" type="button" style="margin-top:14px;">Remove</button>
      `;

      row.querySelectorAll('input, select').forEach(inp => {
        inp.addEventListener('input', () => {
          item[inp.dataset.f] = inp.value;
        });
        inp.addEventListener('change', () => {
          item[inp.dataset.f] = inp.value;
        });
      });

      row.querySelector('.btn-test-conn').addEventListener('click', async () => {
        toast(`Testing connection to ${item.server || 'server'}...`, '');
        const res = await postJSON('/api/db/test', {
          server: item.server,
          driver: item.driver || 'ODBC Driver 17 for SQL Server',
          uid: item.uid,
          pwd: item.pwd || ''
        });
        if (res.ok) {
          toast(`Connected successfully to ${item.server}!`, 'ok');
        } else {
          toast(`Connection failed: ${res.error}`, 'err');
        }
      });

      row.querySelector('.btn-remove-conn').addEventListener('click', () => {
        allList.splice(listIdx, 1);
        _syncDbConnsData(allList);
        renderDbConnections(dbConnsData);
      });

      host.appendChild(row);
    });
  }

  function _syncDbConnsData(allList) {
    dbConnsData = { rotation: [], crop: [], autofill: [] };
    allList.forEach(item => {
      const stage = item.stage || 'rotation';
      dbConnsData[stage].push({
        server: item.server || '',
        driver: item.driver || 'ODBC Driver 17 for SQL Server',
        database: item.database || '',
        uid: item.uid || '',
        pwd: item.pwd || ''
      });
    });
  }

  if ($('btnAddDbConn')) {
    $('btnAddDbConn').addEventListener('click', () => {
      dbConnsData.rotation.push({
        server: '',
        driver: 'ODBC Driver 17 for SQL Server',
        database: '',
        uid: 'sa',
        pwd: ''
      });
      renderDbConnections(dbConnsData);
    });
  }

  if ($('btnSaveDbConns')) {
    $('btnSaveDbConns').addEventListener('click', async () => {
      // Gather current input values
      const rows = document.querySelectorAll('.db-conn-row');
      const updatedList = [];
      rows.forEach(r => {
        const stage = r.querySelector('[data-f="stage"]').value;
        const server = r.querySelector('[data-f="server"]').value.trim();
        const driver = r.querySelector('[data-f="driver"]').value.trim();
        const database = r.querySelector('[data-f="database"]').value.trim();
        const uid = r.querySelector('[data-f="uid"]').value.trim();
        const pwd = r.querySelector('[data-f="pwd"]').value;
        updatedList.push({ stage, server, driver, database, uid, pwd });
      });
      _syncDbConnsData(updatedList);

      const data = await postJSON('/api/settings', { db_connections: dbConnsData });
      if (!data.ok) {
        msg('dbConnsSaveMsg', data.error || 'Failed to save.', 'err');
        toast(data.error || 'Failed to save database connections.', 'err');
        return;
      }

      // Sync stage passwords to memory so the scheduler thread can authenticate
      for (const kind of ['rotation', 'crop', 'autofill']) {
        const conns = dbConnsData[kind] || [];
        const pwdWithVal = conns.find(c => c.pwd);
        if (pwdWithVal && pwdWithVal.pwd) {
          await postJSON('/api/scheduler/pwd', { kind: kind, pwd: pwdWithVal.pwd });
        }
      }

      msg('dbConnsSaveMsg', 'Saved & Connected.', 'ok');
      toast('Saved database connections for scheduler.', 'ok');
      pollScheduler();
    });
  }

  // ---- pipeline save ----
  $('btnSavePipeline').addEventListener('click', async () => {
    const patch = {
      pipeline: {
        rotation: {
          in_status: $('set-rot-in').value.trim(),
          out_status: $('set-rot-out').value.trim(),
          out_code: parseInt($('set-rot-code').value, 10) || 0,
          status_column: $('set-rot-status-col').value,
        },
        crop: {
          in_status: $('set-crop-in').value.trim(),
          out_status: $('set-crop-out').value.trim(),
          out_code: parseInt($('set-crop-code').value, 10) || 0,
          status_column: $('set-crop-status-col').value,
        },
        autofill: {
          in_status: $('set-fill-in').value.trim(),
          out_status: $('set-fill-out').value.trim(),
          out_code: parseInt($('set-fill-code').value, 10) || 0,
          status_column: $('set-fill-status-col').value,
        }
      },
      scheduler: {
        rotation_next: $('set-rotation-next').value,
      },
    };
    const data = await postJSON('/api/settings', patch);
    if (!data.ok) { msg('pipelineSaveMsg', data.error || 'Failed to save.', 'err'); return; }
    msg('pipelineSaveMsg', 'Saved.', 'ok');
    // refresh filter fields
    $('rot-dbStatusFilter').value = data.settings.pipeline.rotation.in_status;
    $('rot-dbStatusCol').value = data.settings.pipeline.rotation.status_column || 'StatusText';
    $('crop-dbStatusFilter').value = data.settings.pipeline.crop.in_status;
    $('crop-dbStatusCol').value = data.settings.pipeline.crop.status_column || 'StatusText';
    $('fill-dbStatusFilter').value = data.settings.pipeline.autofill.in_status;
    $('fill-dbStatusCol').value = data.settings.pipeline.autofill.status_column || 'StatusText';
    toast('Pipeline settings saved.', 'ok');
  });

  // ---------------------------------------------------------------------------
  // Scheduler helpers
  // ---------------------------------------------------------------------------

  // Update badge + dim state for one stage block to reflect current enabled value.
  function _applySchedState(kind, enabled) {
    const kindToCheckbox = { rotation: 'set-rot-sched-enabled', crop: 'set-crop-sched-enabled', autofill: 'set-fill-sched-enabled' };
    const block  = $(`schedBlock-${kind}`);
    const badge  = $(`schedBadge-${kind}`);
    const chk    = $(kindToCheckbox[kind]);
    if (!block || !badge) return;
    if (enabled) {
      block.classList.remove('sched-off');
      badge.textContent = 'AUTO';
      badge.className = 'sched-badge on';
    } else {
      block.classList.add('sched-off');
      badge.textContent = 'OFF';
      badge.className = 'sched-badge off';
    }
    if (chk) chk.checked = enabled;
  }

  // ---- scheduler save ----
  $('btnSaveScheduler').addEventListener('click', async () => {
    const patch = {
      scheduler: {
        rotation: {
          enabled: $('set-rot-sched-enabled').checked,
          interval_minutes: parseInt($('set-rot-interval').value, 10) || 0,
          batch_count_trigger: parseInt($('set-rot-count').value, 10) || 0,
        },
        crop: {
          enabled: $('set-crop-sched-enabled').checked,
          interval_minutes: parseInt($('set-crop-interval').value, 10) || 0,
          batch_count_trigger: parseInt($('set-crop-count').value, 10) || 0,
        },
        autofill: {
          enabled: $('set-fill-sched-enabled').checked,
          interval_minutes: parseInt($('set-fill-interval').value, 10) || 0,
          batch_count_trigger: parseInt($('set-fill-count').value, 10) || 0,
        }
      }
    };
    const data = await postJSON('/api/settings', patch);
    if (!data.ok) { msg('schedSaveMsg', data.error || 'Failed to save.', 'err'); return; }
    // Refresh visual state to match what was just saved
    _applySchedState('rotation', patch.scheduler.rotation.enabled);
    _applySchedState('crop',     patch.scheduler.crop.enabled);
    _applySchedState('autofill', patch.scheduler.autofill.enabled);
    msg('schedSaveMsg', 'Saved.', 'ok');
    toast('Scheduler settings saved.', 'ok');
  });

  let pendingSchedKind = null;
  let pendingSchedCheckbox = null;

  function _wireSchedToggle(checkboxId, kind) {
    const chk = $(checkboxId);
    if (!chk) return;
    chk.addEventListener('change', async () => {
      const willEnable = chk.checked;
      if (willEnable) {
        // Revert checkbox state until confirmed by user modal
        chk.checked = false;
        pendingSchedKind = kind;
        pendingSchedCheckbox = chk;
        const confirmModal = $('confirmSchedModal');
        if (confirmModal) {
          $('confirmSchedTitle').textContent = `Enable Scheduler for ${kind.toUpperCase()}`;
          $('confirmSchedText').textContent = `Are you sure you want to allow the background scheduler to start automatic monitoring for ${kind.toUpperCase()}? It will watch for batches and ask you to approve each run before it executes.`;
          confirmModal.classList.remove('hidden');
        }
      } else {
        // Disabling scheduler directly
        _applySchedState(kind, false);
        const data = await postJSON(`/api/scheduler/toggle/${kind}`, { enabled: false });
        if (!data.ok) {
          chk.checked = true;
          _applySchedState(kind, true);
          toast(`Failed to disable ${kind} scheduler: ${data.error || 'unknown error'}`, 'err');
        } else {
          toast(`${kind.charAt(0).toUpperCase() + kind.slice(1)} scheduler disabled.`, '');
          pollScheduler();
        }
      }
    });
  }

  if ($('btnConfirmSchedOk')) {
    $('btnConfirmSchedOk').addEventListener('click', async () => {
      if (pendingSchedKind && pendingSchedCheckbox) {
        pendingSchedCheckbox.checked = true;
        _applySchedState(pendingSchedKind, true);
        const data = await postJSON(`/api/scheduler/toggle/${pendingSchedKind}`, { enabled: true });
        if (data.ok) {
          toast(`${pendingSchedKind.charAt(0).toUpperCase() + pendingSchedKind.slice(1)} scheduler enabled.`, 'ok');
          pollScheduler();
        } else {
          pendingSchedCheckbox.checked = false;
          _applySchedState(pendingSchedKind, false);
          toast(`Failed to enable scheduler: ${data.error}`, 'err');
        }
      }
      $('confirmSchedModal').classList.add('hidden');
    });
  }

  if ($('btnConfirmSchedCancel')) {
    $('btnConfirmSchedCancel').addEventListener('click', () => {
      if (pendingSchedCheckbox) pendingSchedCheckbox.checked = false;
      $('confirmSchedModal').classList.add('hidden');
    });
  }

  _wireSchedToggle('set-rot-sched-enabled',  'rotation');
  _wireSchedToggle('set-crop-sched-enabled', 'crop');
  _wireSchedToggle('set-fill-sched-enabled', 'autofill');

  if ($('btnPauseAllSchedulers')) {
    $('btnPauseAllSchedulers').addEventListener('click', async () => {
      const data = await postJSON('/api/scheduler/stop_all', {});
      if (data.ok) {
        ['rotation', 'crop', 'autofill'].forEach(k => {
          _applySchedState(k, false);
          const prefix = k === 'rotation' ? 'rot' : (k === 'crop' ? 'crop' : 'fill');
          if ($(`set-${prefix}-sched-enabled`)) $(`set-${prefix}-sched-enabled`).checked = false;
        });
        msg('schedStatusMsg', 'All background schedulers disconnected.', 'ok');
        toast('All background schedulers disconnected and stopped.', 'ok');
        pollScheduler();
      } else {
        toast(`Error: ${data.error}`, 'err');
      }
    });
  }

  if ($('btnEnableAllSchedulers')) {
    $('btnEnableAllSchedulers').addEventListener('click', async () => {
      const data = await postJSON('/api/scheduler/enable_all', {});
      if (data.ok) {
        ['rotation', 'crop', 'autofill'].forEach(k => {
          _applySchedState(k, true);
          const prefix = k === 'rotation' ? 'rot' : (k === 'crop' ? 'crop' : 'fill');
          if ($(`set-${prefix}-sched-enabled`)) $(`set-${prefix}-sched-enabled`).checked = true;
        });
        msg('schedStatusMsg', 'All background schedulers re-connected.', 'ok');
        toast('All background schedulers re-connected and enabled.', 'ok');
        pollScheduler();
      } else {
        toast(`Error: ${data.error}`, 'err');
      }
    });
  }

  // ---- manual check buttons ----
  $('btnCheckRotNow').addEventListener('click', () => checkNow('rotation'));
  $('btnCheckCropNow').addEventListener('click', () => checkNow('crop'));
  $('btnCheckFillNow').addEventListener('click', () => checkNow('autofill'));

  async function checkNow(kind) {
    msg('schedStatusMsg', `Checking ${kind} batches...`, '');
    const data = await postJSON(`/api/scheduler/check/${kind}`, {});
    if (!data.ok) { msg('schedStatusMsg', data.error || 'Check failed.', 'err'); toast(data.error || 'Check failed.', 'err'); return; }
    if (!data.job_id) { msg('schedStatusMsg', data.message || 'Nothing to process.', ''); return; }
    msg('schedStatusMsg', `Started ${kind} run on ${data.found} batch(es).`, 'ok');
    toast(`Started ${kind} run on ${data.found} batch(es).`, 'ok');
    const prefix = KIND_TO_PREFIX[kind];
    const stage = STAGES[prefix];
    if (stage) {
      showView(PREFIX_TO_VIEW[prefix]);
      // Clear the log and results panels before attaching
      const lp = document.getElementById(`${prefix}-logPanel`);
      if (lp) lp.innerHTML = '';
      const rw = document.getElementById(`${prefix}-resultsWrap`);
      if (rw) rw.classList.add('hidden');
      const rb = document.getElementById(`${prefix}-resultsBody`);
      if (rb) rb.innerHTML = '';
      stage.attachJob(data.job_id);
    }
  }

  // ---- orientation model profiles ----
  let profileRowsData = [];

  function populateDocTypeOverride(profiles) {
    const sel = $('rot-docTypeOverride');
    if (!sel) return;
    const current = sel.value;
    sel.innerHTML = '<option value="">Use batch\'s own DocumentType / default profile</option>';
    profiles.forEach(p => {
      if (!p.name && !p.match) return;
      const opt = document.createElement('option');
      opt.value = p.match || p.name;
      opt.textContent = p.match ? `${p.name} (${p.match})` : p.name;
      sel.appendChild(opt);
    });
    if ([...sel.options].some(o => o.value === current)) sel.value = current;
  }

  function renderProfiles(profiles) {
    profileRowsData = profiles.map(p => ({ ...p, model_paths: (p.model_paths || []) }));
    const host = $('profileRows');
    host.innerHTML = '';
    profileRowsData.forEach((p, idx) => host.appendChild(profileRow(p, idx)));
    populateDocTypeOverride(profileRowsData);
  }

  function profileRow(p, idx) {
    const row = document.createElement('div');
    row.className = 'profile-row';
    row.innerHTML = `
      <label>Profile name<input type="text" data-f="name" value="${escapeHtml(p.name || '')}"></label>
      <label>Match (blank = default)<input type="text" data-f="match" value="${escapeHtml(p.match || '')}"></label>
      <label>Checkpoint path(s), comma-separated<input type="text" data-f="model_paths" value="${escapeHtml((p.model_paths || []).join(', '))}"></label>
      <button class="btn btn-danger btn-sm" type="button">Remove</button>
    `;
    row.querySelectorAll('input').forEach(inp => {
      inp.addEventListener('input', () => {
        const f = inp.dataset.f;
        if (f === 'model_paths') profileRowsData[idx][f] = inp.value.split(',').map(s => s.trim()).filter(Boolean);
        else profileRowsData[idx][f] = inp.value;
      });
    });
    row.querySelector('button').addEventListener('click', () => {
      profileRowsData.splice(idx, 1);
      renderProfiles(profileRowsData);
    });
    return row;
  }
  if ($('btnAddProfile')) {
    $('btnAddProfile').addEventListener('click', () => {
      profileRowsData.push({ name: '', match: '', model_paths: [] });
      renderProfiles(profileRowsData);
    });
  }
  if ($('btnSaveProfiles')) {
    $('btnSaveProfiles').addEventListener('click', async () => {
      const data = await postJSON('/api/settings', { orientation_models: profileRowsData });
      if (!data.ok) { msg('profilesSaveMsg', data.error || 'Failed to save.', 'err'); return; }
      msg('profilesSaveMsg', 'Saved.', 'ok');
      toast('Orientation model profiles saved.', 'ok');
    });
  }

  if ($('btnScanModelFolder')) {
    $('btnScanModelFolder').addEventListener('click', async () => {
      const folder = $('scanModelFolder') ? $('scanModelFolder').value.trim() : '';
      const resEl = $('scanModelResults');
      if (!resEl) return;
      resEl.innerHTML = '<p class="inline-msg">Scanning directory...</p>';
      const data = await postJSON('/api/models/discover', { directory: folder });
      if (!data.ok || !data.files) {
        resEl.innerHTML = `<p class="inline-msg err">Scan failed: ${data.error || 'Unknown error'}</p>`;
        return;
      }
      if (!data.files.length) {
        resEl.innerHTML = `<p class="inline-msg">No .pth / .pt model checkpoint files found in <code>${escapeHtml(data.directory)}</code></p>`;
        return;
      }
      resEl.innerHTML = `
        <div style="font-size:12px;margin-bottom:6px;">Discovered ${data.files.length} model file(s) in <code>${escapeHtml(data.directory)}</code>:</div>
        ` + data.files.map(f => `
          <div style="display:flex;align-items:center;justify-content:space-between;background:var(--bg);padding:4px 8px;border-radius:4px;margin-bottom:4px;border:1px solid var(--border);">
            <span style="font-family:var(--mono);font-size:11.5px;">${escapeHtml(f.filename)} (${f.size_mb} MB) &mdash; <small style="color:var(--txt-muted);">${escapeHtml(f.path)}</small></span>
            <button class="btn btn-ghost btn-sm" type="button" onclick="addDiscoveredModelPath('${escapeHtml(f.path).replace(/\\/g, '\\\\').replace(/'/g, "\\'")}')">+ Add to Profile</button>
          </div>
        `).join('');
    });
  }

  window.addDiscoveredModelPath = function(path) {
    if (!profileRowsData.length) {
      profileRowsData.push({ name: 'Default Profile', match: '', model_paths: [path] });
    } else {
      const last = profileRowsData[profileRowsData.length - 1];
      if (!last.model_paths.includes(path)) {
        last.model_paths.push(path);
      }
    }
    renderProfiles(profileRowsData);
    toast(`Added model path to profile.`, 'ok');
  };

  // ---- Ollama ----
  if ($('btnSaveOllama')) {
    $('btnSaveOllama').addEventListener('click', async () => {
      const patch = {
        ollama: {
          enabled: $('set-ollama-enabled') ? $('set-ollama-enabled').checked : false,
          base_url: $('set-ollama-url') ? ($('set-ollama-url').value.trim() || 'http://localhost:11434') : 'http://localhost:11434',
          model: $('set-ollama-model') ? ($('set-ollama-model').value.trim() || 'llava') : 'llava',
          trigger: $('set-ollama-trigger') ? $('set-ollama-trigger').value : 'low_confidence',
          confidence_threshold: $('set-ollama-threshold') ? (parseFloat($('set-ollama-threshold').value) || 0.55) : 0.55,
          timeout_seconds: $('set-ollama-timeout') ? (parseInt($('set-ollama-timeout').value, 10) || 45) : 45,
        },
      };
      const data = await postJSON('/api/settings', patch);
      if (!data.ok) { msg('ollamaMsg', data.error || 'Failed to save.', 'err'); return; }
      msg('ollamaMsg', 'Saved.', 'ok');
      toast('Ollama settings saved.', 'ok');
    });
  }
  if ($('btnTestOllama')) {
    $('btnTestOllama').addEventListener('click', async () => {
      msg('ollamaMsg', 'Testing connection...', '');
      const url = $('set-ollama-url') ? $('set-ollama-url').value.trim() : '';
      const m = $('set-ollama-model') ? $('set-ollama-model').value.trim() : '';
      const data = await postJSON('/api/ollama/test', { base_url: url, model: m });
      if (!data.ok) { msg('ollamaMsg', data.error || 'Unreachable.', 'err'); return; }
      msg('ollamaMsg', data.has_model ? 'Reachable -- model found.' : `Reachable, but model not in list (${data.models.join(', ') || 'none pulled'}).`, data.has_model ? 'ok' : 'err');
    });
  }

  // ------------------------------------------------------------------
  // Sidebar status
  // ------------------------------------------------------------------
  function refreshDbPill() {
    const connected = rotStage.state.dbCreds || cropStage.state.dbCreds || fillStage.state.dbCreds;
    $('dbPill').innerHTML = connected
      ? `<span class="dot dot-ok"></span>DB session active`
      : `<span class="dot dot-idle"></span>No DB connection`;
  }

  async function pollScheduler() {
    const data = await getJSON('/api/scheduler/status');
    if (!data.ok) return;
    const activeJobs = data.active_jobs || {};
    const anyBusy = activeJobs.rotation || activeJobs.crop || activeJobs.autofill;

    // Build a concise sidebar pill label
    let pillClass = 'dot-idle';
    let pillText  = 'Scheduler idle';
    if (anyBusy) {
      pillClass = 'dot-busy';
      pillText  = 'Scheduler running a job';
    } else if (data.running) {
      pillClass = 'dot-ok';
      const secs = Math.ceil(data.next_tick_in_seconds || 0);
      const nextIn = secs > 0 ? ` (next check in ${secs}s)` : ' (checking...)';
      pillText = `Scheduler watching${nextIn}`;
    }
    $('schedPill').innerHTML = `<span class="dot ${pillClass}"></span>${pillText}`;

    // Sync enabled toggle states per stage
    if (data.enabled) {
      ['rotation', 'crop', 'autofill'].forEach(kind => {
        _applySchedState(kind, !!data.enabled[kind]);
      });
    }

    // Per-stage DB status
    if (data.has_db_creds) {
      if ($('schedDbStatusRot'))  $('schedDbStatusRot').textContent  = data.has_db_creds.rotation  ? 'connected' : 'not connected';
      if ($('schedDbStatusCrop')) $('schedDbStatusCrop').textContent = data.has_db_creds.crop      ? 'connected' : 'not connected';
      if ($('schedDbStatusFill')) $('schedDbStatusFill').textContent = data.has_db_creds.autofill  ? 'connected' : 'not connected';
    }

    // Show per-stage auto-run errors & pending confirmation banners
    const errors = data.last_check_error || {};
    const checkInfo = data.last_check_info || {};
    let pendingStage = null;

    ['rotation', 'crop', 'autofill'].forEach(kind => {
      const errEl = $(`schedErr-${kind}`);
      if (errEl) errEl.textContent = errors[kind] ? `\u26a0 ${errors[kind]}` : '';
      const diagEl = $(`schedDiag-${kind}`);
      if (diagEl) {
        const info = checkInfo[kind];
        if (info && info.message) {
          diagEl.textContent = info.message;
          diagEl.style.color = (info.status === 'error' || info.status === 'no_creds') ? 'var(--err)' : (info.status === 'executing' ? 'var(--ok)' : (info.status === 'pending_confirmation' ? 'var(--acc2)' : 'var(--txt-muted)'));
        }
        if (info && info.status === 'pending_confirmation') {
          pendingStage = kind;
        }
      }
    });

    const pendingBanner = $('schedPendingBanner');
    if (pendingBanner) {
      if (pendingStage) {
        pendingBanner.classList.remove('hidden');
        const info = checkInfo[pendingStage];
        if ($('schedPendingTitle')) $('schedPendingTitle').textContent = `Scheduler Auto-Run Confirmation Required (${pendingStage.toUpperCase()})`;
        
        let subText = info ? info.message : `Found batches ready for ${pendingStage}`;
        if (info && info.remaining_seconds !== undefined) {
          const rem = Math.max(0, info.remaining_seconds);
          const mins = String(Math.floor(rem / 60)).padStart(2, '0');
          const secs = String(rem % 60).padStart(2, '0');
          subText = info.message;
        }
        if ($('schedPendingSub')) $('schedPendingSub').textContent = subText;

        if ($('btnSchedPendingApprove')) {
          $('btnSchedPendingApprove').onclick = async () => {
            const res = await postJSON(`/api/scheduler/confirm/${pendingStage}`, {});
            if (res.ok) {
              toast(`Confirmed! Started ${pendingStage} run.`, 'ok');
              pollScheduler();
            } else {
              toast(`Error: ${res.error || res.message}`, 'err');
            }
          };
        }

        if ($('btnSchedPendingDismiss')) {
          $('btnSchedPendingDismiss').onclick = async () => {
            const res = await postJSON(`/api/scheduler/dismiss/${pendingStage}`, {});
            if (res.ok) {
              toast(`Dismissed scheduler auto-run.`, '');
              pollScheduler();
            }
          };
        }
      } else {
        pendingBanner.classList.add('hidden');
      }
    }

    // Auto-attach & Update top Active Job Banner for any active background/scheduler jobs
    let runningJobFound = false;
    for (const [kind, jobId] of Object.entries(activeJobs)) {
      if (!jobId) continue;
      runningJobFound = true;
      const prefix = KIND_TO_PREFIX[kind];
      const stage = STAGES[prefix];

      // Fetch live status for banner
      const jobData = await getJSON(`/api/run/status/${jobId}`);
      if (jobData && jobData.ok) {
        const banner = $('activeJobBanner');
        if (banner) {
          banner.classList.remove('hidden');
          const title = $('bannerJobTitle');
          const badge = $('bannerJobBadge');
          const sub = $('bannerJobSub');
          const btnPause = $('btnBannerPause');
          const btnResume = $('btnBannerResume');
          const btnStop = $('btnBannerStop');
          const btnView = $('btnBannerViewLive');

          const isPaused = jobData.status === 'paused' || jobData.pause_requested;
          if (title) title.textContent = isPaused ? `Active Job (PAUSED)` : `Active Job Running (${jobData.trigger || 'manual'})`;
          if (badge) badge.textContent = kind.toUpperCase();
          
          const pctFiles = jobData.files_total_current ? jobData.files_done_current / jobData.files_total_current : 0;
          const overall = jobData.batches_total ? Math.round(Math.min(1, (jobData.batches_done + (jobData.status === 'running' ? pctFiles : 0)) / jobData.batches_total) * 100) : 0;
          if (sub) sub.textContent = `Batch ${jobData.batches_done + 1}/${jobData.batches_total} (${jobData.current_batch || 'initializing'}) \u2022 ${overall}% complete`;

          if (btnPause && btnResume) {
            btnPause.style.display = isPaused ? 'none' : 'inline-block';
            btnResume.style.display = isPaused ? 'inline-block' : 'none';

            btnPause.onclick = async () => { await postJSON(`/api/run/pause/${jobId}`, {}); pollScheduler(); };
            btnResume.onclick = async () => { await postJSON(`/api/run/resume/${jobId}`, {}); pollScheduler(); };
          }
          if (btnStop) {
            btnStop.onclick = async () => { await postJSON(`/api/run/cancel/${jobId}`, {}); pollScheduler(); };
          }
          if (btnView && prefix) {
            btnView.onclick = () => {
              showView(PREFIX_TO_VIEW[prefix]);
              if (stage) stage.attachJob(jobId);
            };
          }
        }
      }

      if (stage && stage.state.jobId !== jobId) {
        showView(PREFIX_TO_VIEW[prefix]);
        stage.attachJob(jobId);
        toast(`Auto-attached to ${kind} job started in the background.`, 'ok');
      }
    }

    if (!runningJobFound && $('activeJobBanner')) {
      $('activeJobBanner').classList.add('hidden');
    }
  }

  // ------------------------------------------------------------------
  // Scheduler Password & Model Discovery Handlers
  // ------------------------------------------------------------------
  if ($('btnSetRotPwd'))  $('btnSetRotPwd').addEventListener('click',  () => setSchedPwd('rotation',  $('set-rot-sched-pwd').value));
  if ($('btnSetCropPwd')) $('btnSetCropPwd').addEventListener('click', () => setSchedPwd('crop',      $('set-crop-sched-pwd').value));
  if ($('btnSetFillPwd')) $('btnSetFillPwd').addEventListener('click', () => setSchedPwd('autofill',  $('set-fill-sched-pwd').value));

  async function setSchedPwd(kind, pwd) {
    const data = await postJSON('/api/scheduler/pwd', { kind, pwd });
    if (data.ok) {
      toast(`Scheduler DB password saved for ${kind}.`, 'ok');
      pollScheduler();
    } else {
      toast(`Failed to set password: ${data.error}`, 'err');
    }
  }

  async function discoverModels() {
    const data = await getJSON('/api/models/discover');
    if (!data.ok || !data.files) return;
    const modelSel = $('rot-modelSelect');
    if (modelSel) {
      const cur = modelSel.value;
      modelSel.innerHTML = '<option value="">Use profile default checkpoint</option>';
      data.files.forEach(m => {
        const opt = document.createElement('option');
        opt.value = m.path;
        opt.textContent = `${m.filename} (${m.size_mb} MB)`;
        modelSel.appendChild(opt);
      });
      if ([...modelSel.options].some(o => o.value === cur)) modelSel.value = cur;
    }
  }

  // ------------------------------------------------------------------
  // Multi-Database Connections Management
  // ------------------------------------------------------------------
  async function refreshDatabaseLists() {
    const data = await getJSON('/api/databases/list');
    if (!data.ok || !data.db_connections) return;
    ['rotation', 'crop', 'autofill'].forEach(stage => {
      const listEl = $(`dbsList-${stage}`);
      if (!listEl) return;
      const items = data.db_connections[stage] || [];
      if (!items.length) {
        listEl.innerHTML = '<p class="inline-msg" style="margin:4px 0;">No databases saved for this stage yet.</p>';
        return;
      }
      listEl.innerHTML = items.map(c => `
        <div class="db-conn-item" style="display:flex;align-items:center;justify-content:space-between;background:var(--bg-card);padding:6px 10px;border-radius:4px;margin-bottom:6px;border:1px solid var(--border);">
          <div style="font-size:12px;font-family:var(--mono);">
            <strong>${escapeHtml(c.database)}</strong> on ${escapeHtml(c.server)} (${escapeHtml(c.uid)})
            <span class="sched-badge ${c.has_pwd ? 'on' : 'off'}" style="font-size:9px;margin-left:6px;">${c.has_pwd ? 'PASS SAVED' : 'NO PASS'}</span>
          </div>
          <button class="btn btn-danger btn-sm" type="button" onclick="removeDbConn('${stage}', '${escapeHtml(c.server)}', '${escapeHtml(c.database)}')">Remove</button>
        </div>
      `).join('');
    });
  }

  window.removeDbConn = async function(stage, server, database) {
    const data = await postJSON('/api/databases/remove', { stage, server, database });
    if (data.ok) {
      toast(`Removed database ${database} from ${stage}.`, 'ok');
      refreshDatabaseLists();
      pollScheduler();
    } else {
      toast(`Failed to remove: ${data.error}`, 'err');
    }
  };

  if ($('btnAddDb-rotation')) $('btnAddDb-rotation').addEventListener('click', () => addDbConn('rotation'));
  if ($('btnAddDb-crop'))     $('btnAddDb-crop').addEventListener('click',     () => addDbConn('crop'));
  if ($('btnAddDb-autofill')) $('btnAddDb-autofill').addEventListener('click', () => addDbConn('autofill'));

  async function addDbConn(stage) {
    const prefix = stage === 'rotation' ? 'rot' : (stage === 'crop' ? 'crop' : 'fill');
    const server = $(`addDb-${prefix}-server`).value.trim();
    const database = $(`addDb-${prefix}-database`).value.trim();
    const uid = $(`addDb-${prefix}-uid`).value.trim();
    const pwd = $(`addDb-${prefix}-pwd`).value;
    if (!server || !database) {
      msg(`addDbMsg-${stage}`, 'Server and Database required.', 'err');
      return;
    }
    const data = await postJSON('/api/databases/add', { stage, server, database, uid, pwd });
    if (data.ok) {
      msg(`addDbMsg-${stage}`, 'Database connection added & saved!', 'ok');
      toast(`Saved DB connection for ${stage}.`, 'ok');
      $(`addDb-${prefix}-server`).value = '';
      $(`addDb-${prefix}-database`).value = '';
      $(`addDb-${prefix}-pwd`).value = '';
      refreshDatabaseLists();
      pollScheduler();
    } else {
      msg(`addDbMsg-${stage}`, data.error || 'Failed to add database.', 'err');
    }
  }

  // ------------------------------------------------------------------
  // Selective/prompt-driven Ollama rotation
  // ------------------------------------------------------------------
  if ($('btnSaveOllamaSelective')) {
    $('btnSaveOllamaSelective').addEventListener('click', async () => {
      const patch = {
        ollama: {
          selective_enabled: $('set-ollama-selective-enabled') ? $('set-ollama-selective-enabled').checked : false,
          selective_model: $('set-ollama-selective-model') ? ($('set-ollama-selective-model').value.trim() || 'qwen2.5vl') : 'qwen2.5vl',
        },
      };
      const data = await postJSON('/api/settings', patch);
      if (!data.ok) { msg('ollamaSelectiveMsg', data.error || 'Failed to save.', 'err'); return; }
      msg('ollamaSelectiveMsg', 'Saved.', 'ok');
      toast('Selective rotation settings saved.', 'ok');
    });
  }

  let lastSelectiveMatches = null;

  if ($('rot-btnSelectivePreview')) {
    $('rot-btnSelectivePreview').addEventListener('click', async () => {
      const batch_directory = $('rot-selectiveBatchDir') ? $('rot-selectiveBatchDir').value.trim() : '';
      const prompt = $('rot-selectivePrompt') ? $('rot-selectivePrompt').value.trim() : '';
      if (!batch_directory) { msg('rot-selectiveMsg', 'Enter or select a batch directory first.', 'err'); return; }
      if (!prompt) { msg('rot-selectiveMsg', 'Enter a prompt, e.g. "identify all pages with a table".', 'err'); return; }

      msg('rot-selectiveMsg', 'Checking pages against the prompt (this can take a while)...', '');
      if ($('rot-btnSelectiveApply')) $('rot-btnSelectiveApply').disabled = true;
      lastSelectiveMatches = null;
      const data = await postJSON('/api/ollama/selective/preview', { batch_directory, prompt });
      if (!data.ok) { msg('rot-selectiveMsg', data.error || 'Preview failed.', 'err'); return; }

      lastSelectiveMatches = data.matched;
      msg('rot-selectiveMsg', `${data.matched.length} of ${data.total_checked} page(s) matched.`, 'ok');
      const grid = $('rot-selectiveResults');
      if (grid) {
        grid.innerHTML = '';
        data.matched.forEach(m => {
          const card = document.createElement('div');
          card.className = 'preview-card';
          card.innerHTML = `
            <div class="preview-imgs">
              <figure>${m.thumb_b64 ? `<img src="data:image/jpeg;base64,${m.thumb_b64}">` : ''}<figcaption>${escapeHtml(m.filename)}</figcaption></figure>
            </div>
            <div class="preview-meta">
              <span>rotate ${m.rotation_degrees_cw}&deg;</span>
              <span>${escapeHtml(m.reason || '')}</span>
            </div>`;
          grid.appendChild(card);
        });
      }
      if ($('rot-btnSelectiveApply')) $('rot-btnSelectiveApply').disabled = data.matched.length === 0;
    });
  }

  if ($('rot-btnSelectiveApply')) {
    $('rot-btnSelectiveApply').addEventListener('click', async () => {
      const batch_directory = $('rot-selectiveBatchDir') ? $('rot-selectiveBatchDir').value.trim() : '';
      if (!batch_directory || !lastSelectiveMatches || !lastSelectiveMatches.length) return;
      msg('rot-selectiveMsg', 'Rotating matched pages...', '');
      const data = await postJSON('/api/ollama/selective/apply', { batch_directory, matched: lastSelectiveMatches });
      if (!data.ok) { msg('rot-selectiveMsg', data.error || 'Apply failed.', 'err'); return; }
      msg('rot-selectiveMsg', `Rotated ${data.rotated} page(s), ${data.skipped_zero_rotation} needed no rotation, ${data.failed} failed.`, data.failed ? 'err' : 'ok');
      toast(`Selective rotation done -- ${data.rotated} page(s) rotated.`, 'ok');
    });
  }

  // ------------------------------------------------------------------
  // Reports tab
  // ------------------------------------------------------------------
  async function loadReports() {
    const stage = $('reportsStage') ? $('reportsStage').value : '';
    const data = await getJSON(`/api/reports${stage ? `?stage=${stage}` : ''}`);
    if ($('btnReportsCsv')) $('btnReportsCsv').href = `/api/reports/csv${stage ? `?stage=${stage}` : ''}`;
    if (!data.ok) { toast(data.error || 'Failed to load reports.', 'err'); return; }
    const tbody = $('reportsBody');
    if (tbody) {
      if (!data.rows.length) { tbody.innerHTML = '<tr><td colspan="5">No runs recorded yet.</td></tr>'; return; }
      tbody.innerHTML = data.rows.map(r => `
        <tr>
          <td>${escapeHtml(r.kind)}</td>
          <td>${escapeHtml(r.batch_name || '')}</td>
          <td>${escapeHtml(r.status || '')}</td>
          <td>${escapeHtml(r.trigger || '')}</td>
          <td>${r.recorded_at ? new Date(r.recorded_at * 1000).toLocaleString() : '\u2014'}</td>
        </tr>
      `).join('');
    }
  }
  if ($('btnReportsRefresh')) $('btnReportsRefresh').addEventListener('click', loadReports);
  if ($('reportsStage')) $('reportsStage').addEventListener('change', loadReports);
  const repNav = document.querySelector('.nav-btn[data-view="reports"]');
  if (repNav) repNav.addEventListener('click', loadReports);

  // ------------------------------------------------------------------
  // System Analytics & Error Recovery Handlers
  // ------------------------------------------------------------------
  async function fetchAnalytics() {
    const data = await getJSON('/api/analytics/errors');
    if (!data.ok || !data.analytics) return;
    const a = data.analytics;
    
    if ($('analyticsHealthScore')) $('analyticsHealthScore').textContent = `${a.overall.health_score}%`;
    if ($('analyticsHealthLabel')) $('analyticsHealthLabel').textContent = `${a.overall.health_label}`;
    
    if ($('analyticsCropError')) $('analyticsCropError').textContent = `${a.cropping.image_error_percentage}%`;
    if ($('analyticsCropSub')) $('analyticsCropSub').textContent = `${a.cropping.failed_images} failed / ${a.cropping.total_images} images (${a.cropping.error_batches} error batches)`;

    if ($('analyticsFillError')) $('analyticsFillError').textContent = `${a.autofill.image_error_percentage}%`;
    if ($('analyticsFillSub')) $('analyticsFillSub').textContent = `${a.autofill.failed_images} failed / ${a.autofill.total_images} images (${a.autofill.error_batches} error batches)`;

    if ($('analyticsOverallError')) $('analyticsOverallError').textContent = `${a.overall.error_percentage}%`;
    if ($('analyticsOverallSub')) $('analyticsOverallSub').textContent = `${a.overall.live_db_error_batches} live DB error batch(es)`;
  }

  const errorState = { batches: [] };

  function initErrorRecoveryView() {
    if (stages.rot && stages.rot.state && stages.rot.state.dbCreds) {
      const c = stages.rot.state.dbCreds;
      if ($('err-dbServer') && !$('err-dbServer').value) $('err-dbServer').value = c.server || '';
      if ($('err-dbDriver') && !$('err-dbDriver').value) $('err-dbDriver').value = c.driver || '';
      if ($('err-dbUser') && !$('err-dbUser').value) $('err-dbUser').value = c.uid || '';
      if ($('err-dbPass') && !$('err-dbPass').value) $('err-dbPass').value = c.pwd || '';
    }
  }

  if ($('err-targetStatusPreset')) {
    $('err-targetStatusPreset').addEventListener('change', (e) => {
      const val = e.target.value;
      if (val === 'custom') {
        if ($('err-customTargetRow')) $('err-customTargetRow').classList.remove('hidden');
      } else {
        if ($('err-customTargetRow')) $('err-customTargetRow').classList.add('hidden');
        const [code, text] = val.split('|');
        if ($('err-targetStatusCode')) $('err-targetStatusCode').value = code || '1000';
        if ($('err-targetStatusText')) $('err-targetStatusText').value = text || 'Ready for Quality Control';
      }
    });
  }

  if ($('err-btnFetchErrors')) {
    $('err-btnFetchErrors').addEventListener('click', async () => {
      const server = $('err-dbServer') ? $('err-dbServer').value.trim() : '';
      const driver = $('err-dbDriver') ? $('err-dbDriver').value.trim() : '';
      const uid = $('err-dbUser') ? $('err-dbUser').value.trim() : '';
      const pwd = $('err-dbPass') ? $('err-dbPass').value : '';
      const database = $('err-dbDatabase') ? $('err-dbDatabase').value.trim() : '';
      const status_filter = $('err-statusFilter') ? $('err-statusFilter').value.trim() : '';

      msg('err-fetchMsg', 'Querying database for error batches...', '');
      setStatus('busy', 'Fetching DB errors');
      const data = await postJSON('/api/errors/list', { server, driver, uid, pwd, database, status_filter });
      
      if (!data.ok) {
        msg('err-fetchMsg', data.error || 'Failed to fetch errors.', 'err');
        setStatus('err', 'Fetch failed');
        return;
      }

      errorState.batches = (data.batches || []).map(b => ({ ...b, _selected: true }));
      renderErrorBatchesTable();
      msg('err-fetchMsg', `${data.batches.length} error batch(es) found.`, 'ok');
      setStatus('ok', `${data.batches.length} error batch(es) loaded`);
      if ($('navErrBadge')) $('navErrBadge').textContent = data.batches.length;
    });
  }

  function renderErrorBatchesTable() {
    if (!$('err-batchTableBody')) return;
    if ($('err-panel-batches')) $('err-panel-batches').classList.remove('hidden');
    const tbody = $('err-batchTableBody');
    tbody.innerHTML = '';

    if (!errorState.batches.length) {
      tbody.innerHTML = '<tr><td colspan="7" style="text-align:center;padding:20px;color:var(--txt-muted);">No error batches found matching filter.</td></tr>';
      return;
    }

    errorState.batches.forEach((b, idx) => {
      const tr = document.createElement('tr');
      tr.innerHTML = `
        <td><input type="checkbox" data-err-idx="${idx}" ${b._selected ? 'checked' : ''}></td>
        <td><code>${escapeHtml(b.BatchID || '—')}</code></td>
        <td><strong>${escapeHtml(b.BatchName || '—')}</strong></td>
        <td><span class="badge" style="background:var(--err-soft);color:var(--err);">${escapeHtml(b.Status ?? '—')}</span></td>
        <td>${escapeHtml(b.StatusText || '—')}</td>
        <td style="font-size:11px;color:var(--txt-muted);max-width:200px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;" title="${escapeHtml(b.BatchDirectory || '')}">${escapeHtml(b.BatchDirectory || '—')}</td>
        <td><strong style="color:${b.BackupImageCount ? 'var(--ok)' : 'var(--warn)'}">${b.BackupImageCount || 0} image(s)</strong></td>
      `;
      tr.querySelector('input').addEventListener('change', (e) => {
        errorState.batches[idx]._selected = e.target.checked;
      });
      tbody.appendChild(tr);
    });
  }

  if ($('err-btnSelectAll')) {
    $('err-btnSelectAll').addEventListener('click', () => {
      errorState.batches.forEach(b => b._selected = true);
      renderErrorBatchesTable();
    });
  }
  if ($('err-btnSelectNone')) {
    $('err-btnSelectNone').addEventListener('click', () => {
      errorState.batches.forEach(b => b._selected = false);
      renderErrorBatchesTable();
    });
  }

  if ($('err-btnApproveRun')) {
    $('err-btnApproveRun').addEventListener('click', async () => {
      const selected = errorState.batches.filter(b => b._selected);
      if (!selected.length) {
        msg('err-runMsg', 'Select at least one error batch to recover.', 'err');
        return;
      }

      let target_status_code = $('err-targetStatusCode') ? $('err-targetStatusCode').value.trim() : '1000';
      let target_status_text = $('err-targetStatusText') ? $('err-targetStatusText').value.trim() : 'Ready for Quality Control';
      const preset = $('err-targetStatusPreset') ? $('err-targetStatusPreset').value : '';
      if (preset && preset !== 'custom') {
        const [c, t] = preset.split('|');
        target_status_code = c;
        target_status_text = t;
      }

      const dry_run = $('err-dryRun') ? $('err-dryRun').checked : false;

      const server = $('err-dbServer') ? $('err-dbServer').value.trim() : '';
      const driver = $('err-dbDriver') ? $('err-dbDriver').value.trim() : '';
      const uid = $('err-dbUser') ? $('err-dbUser').value.trim() : '';
      const pwd = $('err-dbPass') ? $('err-dbPass').value : '';
      const database = $('err-dbDatabase') ? $('err-dbDatabase').value.trim() : '';

      msg('err-runMsg', 'Executing recovery upon your approval...', '');
      if ($('err-panel-results')) $('err-panel-results').classList.remove('hidden');
      if ($('err-logPanel')) $('err-logPanel').innerHTML = '<div>Starting error recovery...</div>';

      const payload = {
        server, driver, uid, pwd, database,
        batches: selected,
        target_status_code,
        target_status_text,
        dry_run,
      };

      const data = await postJSON('/api/errors/recover', payload);

      if (!data.ok) {
        msg('err-runMsg', data.error || 'Recovery failed.', 'err');
        toast('Error recovery failed: ' + (data.error || 'unknown error'), 'err');
        return;
      }

      if ($('err-logPanel')) {
        $('err-logPanel').innerHTML = (data.logs || []).map(l => `<div>${escapeHtml(l)}</div>`).join('');
        $('err-logPanel').scrollTop = $('err-logPanel').scrollHeight;
      }

      msg('err-runMsg', `Recovery complete! Processed ${data.summary.processed} batch(es), restored ${data.summary.copied_total} image(s).`, 'ok');
      toast(`Error recovery finished! Restored ${data.summary.copied_total} image(s).`, 'ok');

      setTimeout(() => { if ($('err-btnFetchErrors')) $('err-btnFetchErrors').click(); }, 1500);
    });
  }

  // ------------------------------------------------------------------
  // Init
  // ------------------------------------------------------------------
  fetchAnalytics();
  loadSettings();
  discoverModels();
  refreshDatabaseLists();
  refreshDbPill();
  pollScheduler();
  // Poll every 2 s -- tight enough to catch chained/background job handoffs
  // within one poll cycle rather than the old 5 s gap.
  setInterval(pollScheduler, 2000);
})();