let dashboardState = null;
let activeTab = 'actionable';
let pendingUploadPeriod = '';
let selectedTeamIbo = '';

const PERIOD_ORDER = [
  '202608',
  '202609',
  '202610',
  '202611',
  '202612',
  '202701',
  '202702',
];

const QUAL_SHORT = [
  { code: '202611', letter: 'N', title: 'Nov 2026' },
  { code: '202612', letter: 'D', title: 'Dec 2026' },
  { code: '202701', letter: 'J', title: 'Jan 2027' },
  { code: '202702', letter: 'F', title: 'Feb 2027' },
];

function escapeHtml(val) {
  if (val === null || val === undefined) return '';
  return String(val)
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;');
}

function fmtPv(num) {
  const n = Number(num || 0);
  return n.toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

function formatLocalDate(ms) {
  const d = new Date(ms || Date.now());
  const y = d.getFullYear();
  const m = String(d.getMonth() + 1).padStart(2, '0');
  const day = String(d.getDate()).padStart(2, '0');
  return `${y}-${m}-${day}`;
}

function formatPrettyDate(isoDate) {
  const s = String(isoDate || '').trim();
  const m = s.match(/^(\d{4})-(\d{2})-(\d{2})$/);
  if (!m) return s;
  const d = new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
  if (Number.isNaN(d.getTime())) return s;
  return d.toLocaleDateString('en-US', { month: 'short', day: 'numeric', year: 'numeric' });
}

function getEffectivePeriodDate(p) {
  if (!p) return '';
  const dates = [p.created_date, p.modified_date, p.as_of].filter((d) => /^\d{4}-\d{2}-\d{2}$/.test(String(d || '')));
  if (dates.length > 0) return dates.sort()[dates.length - 1];
  return p.created_date || p.as_of || '';
}

function buildPeriodTooltipText(p) {
  if (!p || !p.loaded) {
    return `${p ? p.label : ''}\nNo CSV uploaded yet`;
  }
  const effectiveDt = getEffectivePeriodDate(p);
  const hasNewerMod = Boolean(p.modified_date && p.created_date && p.modified_date > p.created_date);
  const primaryLabel = hasNewerMod ? 'Updated' : 'Created';
  const prettyPrimary = effectiveDt ? formatPrettyDate(effectiveDt) : 'Unknown';
  const status = p.mode === 'final' ? 'Month-End Summary' : 'In-Progress Report';
  const lines = [
    p.label,
    `${primaryLabel}: ${prettyPrimary}${effectiveDt && prettyPrimary !== effectiveDt ? ` (${effectiveDt})` : ''}`,
  ];
  if (hasNewerMod) {
    lines.push(`First uploaded: ${formatPrettyDate(p.created_date)}`);
  }
  lines.push(`Status: ${status}`);
  if (p.filename) lines.push(`File: ${p.filename}`);
  return lines.join('\n');
}

async function fetchDashboard() {
  const res = await fetch('/api/dashboard');
  dashboardState = await res.json();
  renderAll();
}

function renderAll() {
  if (!dashboardState) return;
  const cfg = dashboardState.config;
  const sum = dashboardState.summary;

  // Update focus labels
  document.querySelectorAll('.focus-month-lbl').forEach((el) => {
    el.textContent = cfg.focus_short;
  });

  const orgCounts = cfg.org_exclusion_counts || {};
  document.getElementById('chkExcludeGarcia').checked = !!cfg.exclude_enabled;
  document.getElementById('excludedCountLabel').textContent = orgCounts.garcia ?? cfg.excluded_ibo_count ?? 0;
  const chkJJ = document.getElementById('chkExcludeJohnJenny');
  if (chkJJ) chkJJ.checked = !!cfg.exclude_john_jenny;
  const lblJJ = document.getElementById('excludedJohnJennyCountLabel');
  if (lblJJ) lblJJ.textContent = orgCounts.john_jenny ?? 0;
  const chkAbdiel = document.getElementById('chkExcludeAbdiel');
  if (chkAbdiel) chkAbdiel.checked = !!cfg.exclude_abdiel;
  const lblAbdiel = document.getElementById('excludedAbdielCountLabel');
  if (lblAbdiel) lblAbdiel.textContent = orgCounts.abdiel ?? 0;
  document.getElementById('hdrUpliftCount').textContent = dashboardState.uplifts.length;

  const syncLbl = document.getElementById('driveSyncStatus');
  if (syncLbl) {
    const folderTitle = cfg.drive_folder_name || 'Amway Personal / Data';
    if (cfg.drive_sync && Array.isArray(cfg.drive_sync.matched_periods) && cfg.drive_sync.matched_periods.length > 0) {
      const shorts = cfg.drive_sync.matched_periods
        .map((p) => (dashboardState.periods[p] ? dashboardState.periods[p].short : p))
        .join(', ');
      syncLbl.textContent = `Drive: ${folderTitle} (${shorts})`;
      syncLbl.title = `Last synced: ${cfg.drive_sync.synced_at || ''}`;
    } else {
      syncLbl.textContent = `Drive: ${folderTitle}`;
    }
  }

  // KPI values
  document.getElementById('kpiQualified').textContent = sum.focus_qualified_count;
  document.getElementById('kpiQualifiedSub').textContent = cfg.focus_loaded
    ? (cfg.focus_mode === 'final' ? 'Final month qualifiers' : `On track in ${cfg.focus_short} (60%+ VCS)`)
    : `Upload ${cfg.focus_label} CSV to evaluate`;

  document.getElementById('kpiClose').textContent = sum.focus_close_count;
  document.getElementById('kpiVcsShort').textContent = sum.focus_vcs_short_count;
  document.getElementById('kpiOctNew').textContent = sum.oct_new_ibos;
  document.getElementById('kpiCoreSub').textContent = `${sum.core_run_ibos} Post-Nov 1 Core Run`;
  document.getElementById('kpiWinners').textContent = sum.overall_3of4_winners;
  document.getElementById('kpiTotalTracked').textContent = `Across ${sum.total_tracked_ibos} tracked IBOs (${sum.active_ibos} active)`;

  // Table Heading & Mode Badge
  document.getElementById('tableFocusHeading').textContent = cfg.focus_label;
  const modeBadge = document.getElementById('tableModeBadge');
  const focusDate = cfg.focus_as_of || cfg.focus_created_date;
  if (!cfg.focus_loaded) {
    modeBadge.className = 'badge badge-muted';
    modeBadge.textContent = 'Awaiting CSV Upload';
  } else if (cfg.focus_mode === 'final') {
    modeBadge.className = 'badge badge-green';
    modeBadge.textContent = `Month-End Summary${focusDate ? ' • ' + focusDate : ''}`;
  } else {
    modeBadge.className = 'badge badge-amber';
    modeBadge.textContent = `In-Progress Report${focusDate ? ' • ' + focusDate : ''}`;
  }

  renderBanner();
  renderPeriodSlots();
  ['202608', '202609', '202610'].forEach((code) => {
    const th = document.getElementById(`thPeriod${code}`);
    const p = dashboardState.periods[code];
    if (th && p) {
      th.title = buildPeriodTooltipText(p);
      th.classList.toggle('th-has-tip', !!p.loaded);
    }
  });
  const focusInfo = dashboardState.periods[cfg.focus_period];
  ['thPeriodFocusPpv', 'thPeriodFocusVcs'].forEach((id) => {
    const th = document.getElementById(id);
    if (th && focusInfo) {
      th.title = buildPeriodTooltipText(focusInfo);
      th.classList.toggle('th-has-tip', !!focusInfo.loaded);
    }
  });
  populateTeamFilter();
  renderScopedKpis();
  updateActiveTeamUi();
  renderUpliftModalList();
  renderMainTable();
}

function renderBanner() {
  const banner = document.getElementById('statusBanner');
  const missingBase = dashboardState.baseline_status.missing_periods.map(
    (p) => dashboardState.periods[p].label
  );
  const focusLoaded = dashboardState.config.focus_loaded;
  const todayLocal = formatLocalDate(Date.now());
  const msgs = [];

  if (missingBase.length > 0) {
    msgs.push(
      `<strong>Baseline incomplete:</strong> Missing <strong>${missingBase.join(', ')}</strong>. Baselines currently reflect loaded month(s) only until all 3 baseline CSVs (Aug, Sep, Oct) are uploaded.`
    );
  }
  const staleProgress = PERIOD_ORDER.filter((code) => {
    const p = dashboardState.periods[code];
    return p && p.loaded && p.mode === 'progress' && p.month_end && p.month_end < todayLocal;
  }).map((code) => {
    const p = dashboardState.periods[code];
    return `${p.short} (created ${p.created_date || p.as_of || 'in-month'})`;
  });
  if (staleProgress.length > 0) {
    msgs.push(
      `<strong>In-progress report detected for completed month(s):</strong> ${staleProgress.join(', ')} was created on or before month-end, so it is marked <strong>Progress</strong> until a post-month-end summary CSV is uploaded.`
    );
  }
  if (!focusLoaded) {
    msgs.push(
      `<strong>${dashboardState.config.focus_label} CSV not uploaded yet:</strong> Upload your current month progress CSV (e.g. as of Nov 29) to see live qualification &amp; exact PV/VCS gaps.`
    );
  }

  if (msgs.length === 0) {
    banner.style.display = 'none';
  } else {
    banner.style.display = 'flex';
    banner.innerHTML = `
      <div>${msgs.join('<br/>')}</div>
      <button class="btn btn-primary btn-sm" onclick="document.getElementById('multiFileInput').click()">Upload CSV Files</button>
    `;
  }
}

function renderPeriodSlots() {
  const grid = document.getElementById('periodGrid');
  const focus = dashboardState.config.focus_period;

  grid.innerHTML = PERIOD_ORDER.map((code) => {
    const p = dashboardState.periods[code];
    const isQual = p.role === 'qualifying';
    const isFocus = code === focus;
    const classes = [
      'period-slot',
      p.loaded ? 'loaded' : '',
      isFocus ? 'active-focus' : '',
    ]
      .filter(Boolean)
      .join(' ');

    const statusLine = p.loaded
      ? `<span class="badge badge-green">${p.row_count} IBOs</span>`
      : `<span class="badge badge-muted">Missing</span>`;

    const effectiveDt = getEffectivePeriodDate(p);
    const hasNewerMod = Boolean(p.modified_date && p.created_date && p.modified_date > p.created_date);
    const primaryLabel = hasNewerMod ? 'Updated' : 'Created';
    const prettyPrimary = effectiveDt ? formatPrettyDate(effectiveDt) : 'Unknown';
    const statusText = p.mode === 'final' ? 'Month-End Summary' : 'In-Progress Report';
    const tipText = buildPeriodTooltipText(p);
    const hoverPopover = p.loaded
      ? `<div class="period-tooltip" onclick="event.stopPropagation()">
          <div style="font-weight:700; margin-bottom:0.2rem;">${escapeHtml(p.label)}</div>
          <div>${primaryLabel}: <strong>${escapeHtml(prettyPrimary)}</strong>${effectiveDt && prettyPrimary !== effectiveDt ? ` <span class="mono">(${escapeHtml(effectiveDt)})</span>` : ''}</div>
          ${hasNewerMod ? `<div style="opacity:0.85;">First uploaded: ${escapeHtml(formatPrettyDate(p.created_date))}</div>` : ''}
          <div>Type: <strong>${escapeHtml(statusText)}</strong></div>
          ${p.filename ? `<div style="opacity:0.85; word-break:break-word; margin-top:0.15rem;">File: ${escapeHtml(p.filename)}</div>` : ''}
        </div>`
      : '';

    const modeControl =
      isQual && p.loaded
        ? `<select class="mode-select" onchange="changePeriodMode('${code}', this.value)" onclick="event.stopPropagation()">
            <option value="progress" ${p.mode === 'progress' ? 'selected' : ''}>Progress</option>
            <option value="final" ${p.mode === 'final' ? 'selected' : ''}>Summary (Final)</option>
          </select>`
        : p.loaded && p.mode === 'progress'
        ? `<span class="badge badge-amber" title="${primaryLabel} on ${escapeHtml(effectiveDt)}">Progress${effectiveDt ? ' • ' + escapeHtml(effectiveDt) : ''}</span>`
        : `<span class="slot-meta">${p.loaded && effectiveDt ? escapeHtml(effectiveDt) : (isQual ? 'Drop CSV' : 'Baseline')}</span>`;

    return `
      <div
        class="${classes}"
        title="${escapeHtml(tipText)}"
        onclick="${isQual ? `selectFocusPeriod('${code}')` : `triggerSlotUpload('${code}')`}"
        ondragover="event.preventDefault(); this.classList.add('drag-over');"
        ondragleave="this.classList.remove('drag-over');"
        ondrop="handleSlotDrop(event, '${code}')"
        style="cursor:pointer;"
      >
        ${hoverPopover}
        <div>
          <div class="slot-top">
            <span class="slot-role ${isQual ? 'qualifying' : ''}">${isQual ? (isFocus ? '★ Viewing' : 'Qualifying') : 'Baseline'}</span>
            ${statusLine}
          </div>
          <div class="slot-name">${escapeHtml(p.label)}</div>
          ${code === '202609' && p.loaded ? `<div class="slot-meta">${dashboardState.summary.uplift_count} uplift adj.</div>` : ''}
        </div>
        <div class="slot-controls" onclick="event.stopPropagation()">
          ${modeControl}
          <button class="btn btn-outline btn-sm" onclick="triggerSlotUpload('${code}')">
            ${p.loaded ? 'Replace' : 'Upload'}
          </button>
        </div>
      </div>
    `;
  }).join('');
}

function getSelectedTeamLeader() {
  if (!selectedTeamIbo || !dashboardState) return null;
  return (dashboardState.team_leaders || []).find((l) => l.ibo_number === selectedTeamIbo) || null;
}

function populateTeamFilter() {
  const sel = document.getElementById('legFilter');
  const leaders = dashboardState.team_leaders || [];
  if (selectedTeamIbo && !leaders.some((l) => l.ibo_number === selectedTeamIbo)) {
    selectedTeamIbo = '';
  }

  const totalCount = (dashboardState.ibos || []).length + (dashboardState.core_run || []).length;
  sel.innerHTML =
    `<option value="">All Teams (${totalCount} IBOs)</option>` +
    leaders
      .map((l) => {
        const pad = '\u00A0\u00A0'.repeat(l.depth || 0);
        const arrow = (l.depth || 0) > 0 ? '↳ ' : '';
        return `<option value="${escapeHtml(l.ibo_number)}">${pad}${arrow}${escapeHtml(l.name)} (${l.team_size})</option>`;
      })
      .join('');
  sel.value = selectedTeamIbo;
}

function updateActiveTeamUi() {
  const chip = document.getElementById('activeTeamChip');
  const exportBtn = document.getElementById('btnExportCsv');
  const leader = getSelectedTeamLeader();
  if (chip) {
    if (leader) {
      chip.style.display = 'inline-flex';
      chip.innerHTML = `Team: ${escapeHtml(leader.name)} (${leader.team_size}) <button type="button" onclick="selectTeamFilter('')" title="Return to full organization">&times; Full Org</button>`;
    } else {
      chip.style.display = 'none';
      chip.innerHTML = '';
    }
  }
  if (exportBtn) {
    exportBtn.href = selectedTeamIbo
      ? `/api/export.csv?team_ibo=${encodeURIComponent(selectedTeamIbo)}`
      : '/api/export.csv';
  }
}

function renderScopedKpis() {
  if (!dashboardState) return;
  const cfg = dashboardState.config;
  const matchTeam = (r) => !selectedTeamIbo || (r.upline_ibos || []).includes(selectedTeamIbo);
  const ibos = (dashboardState.ibos || []).filter(matchTeam);
  const coreRun = (dashboardState.core_run || []).filter(matchTeam);

  const qualCount = ibos.filter((r) => r.focus.qualified).length;
  const closeCount = ibos.filter((r) => r.focus.is_close).length;
  const vcsShortCount = ibos.filter((r) => !r.focus.qualified && r.focus.pv_met).length;
  const octCount = ibos.filter((r) => r.category === 'oct_new').length;
  const winnersCount = ibos.filter((r) => r.months_qualified >= 3).length;
  const activeCount = ibos.filter((r) => r.focus.ppv > 0 || r.raw_3mo_avg > 0).length;
  const leader = getSelectedTeamLeader();

  document.getElementById('kpiQualified').textContent = qualCount;
  document.getElementById('kpiQualifiedSub').textContent = cfg.focus_loaded
    ? (cfg.focus_mode === 'final' ? 'Final month qualifiers' : `On track in ${cfg.focus_short} (60%+ VCS)`)
    : `Upload ${cfg.focus_label} CSV to evaluate`;

  document.getElementById('kpiClose').textContent = closeCount;
  document.getElementById('kpiVcsShort').textContent = vcsShortCount;
  document.getElementById('kpiOctNew').textContent = octCount;
  document.getElementById('kpiCoreSub').textContent = `${coreRun.length} Post-Nov 1 Core Run`;
  document.getElementById('kpiWinners').textContent = winnersCount;
  document.getElementById('kpiTotalTracked').textContent = leader
    ? `${ibos.length} tracked in ${leader.name}'s team (${activeCount} active)`
    : `Across ${ibos.length} tracked IBOs (${activeCount} active)`;
}

function selectTeamFilter(iboNum) {
  selectedTeamIbo = iboNum || '';
  const sel = document.getElementById('legFilter');
  if (sel) sel.value = selectedTeamIbo;
  renderScopedKpis();
  updateActiveTeamUi();
  renderMainTable();
}

function setTab(tab) {
  activeTab = tab;
  document.querySelectorAll('.seg-btn').forEach((btn) => {
    btn.classList.toggle('active', btn.dataset.tab === tab);
  });
  renderMainTable();
}

function renderMainTable() {
  if (!dashboardState) return;
  const tbody = document.getElementById('trackerTableBody');
  const query = (document.getElementById('searchInput').value || '').trim().toLowerCase();

  let rows = activeTab === 'core_run' ? dashboardState.core_run : dashboardState.ibos;

  rows = rows.filter((r) => {
    if (selectedTeamIbo && !(r.upline_ibos || []).includes(selectedTeamIbo)) return false;
    if (query) {
      const hay = `${r.name} ${r.ibo_number} ${r.leg_leader}`.toLowerCase();
      if (!hay.includes(query)) return false;
    }

    if (activeTab === 'core_run') return true;
    if (activeTab === 'qualified') return r.focus.qualified;
    if (activeTab === 'close') return r.focus.is_close;
    if (activeTab === 'vcs_short') return !r.focus.qualified && r.focus.pv_met;
    if (activeTab === 'oct_new') return r.category === 'oct_new';
    if (activeTab === 'actionable') {
      return (
        r.focus.qualified ||
        r.focus.is_close ||
        r.focus.ppv > 0 ||
        r.raw_3mo_avg >= 50 ||
        r.category === 'oct_new' ||
        r.months_qualified > 0
      );
    }
    return true;
  });

  if (rows.length === 0) {
    tbody.innerHTML = `
      <tr>
        <td colspan="11" style="text-align:center; padding:2.2rem; color:var(--text-muted);">
          No IBOs match this view yet. Try switching tabs or uploading the monthly Amway CSV files.
        </td>
      </tr>
    `;
    return;
  }

  tbody.innerHTML = rows
    .map((r) => {
      const f = r.focus;
      const rowClass = f.qualified ? 'row-qualified' : f.is_close ? 'row-close' : '';

      // Rule badge
      let tierBadge = `<span class="badge badge-muted">All IBOs (+100)</span>`;
      if (r.category === 'oct_new') {
        tierBadge = `<span class="badge badge-blue">Oct New (150 PV)</span>`;
      } else if (r.category === 'core_run') {
        tierBadge = `<span class="badge badge-gold">Post-Nov 1 Core Run</span>`;
      }

      // Sep cell showing uplift adjustment if applied
      const sepCell =
        r.sep_uplift_deducted > 0
          ? `<div class="mono">${fmtPv(r.sep_adj_pv)}</div>
             <div class="ibo-sub mono" title="Raw Sep PV ${fmtPv(r.sep_raw_pv)} minus ${fmtPv(r.sep_uplift_deducted)} uplift">raw ${fmtPv(r.sep_raw_pv)} (-${fmtPv(r.sep_uplift_deducted)})</div>`
          : `<span class="mono">${fmtPv(r.sep_adj_pv)}</span>`;

      // Baseline cell
      let baselineCell = `<span class="mono">—</span>`;
      if (r.category === 'all_ibos') {
        baselineCell = `
          <div class="mono" style="font-weight:600;">${fmtPv(r.effective_baseline)}</div>
          <div class="ibo-sub mono">${r.min_floor_applied ? `avg ${fmtPv(r.raw_3mo_avg)} → 150 min` : `3-mo avg`}</div>
        `;
      } else if (r.category === 'oct_new') {
        baselineCell = `<span class="ibo-sub">Oct Reg (${escapeHtml(r.entry_date_raw)})</span>`;
      } else {
        baselineCell = `<span class="ibo-sub">Joined ${escapeHtml(r.entry_date_raw)}</span>`;
      }

      // Progress bar toward target PV
      const pct = Math.min(100, Math.round((f.ppv / Math.max(1, r.target_pv)) * 100));
      const fillClass = f.qualified ? 'done' : f.is_close ? 'near' : '';

      // VCS cell
      const vcsBadgeClass = f.vcs_met ? 'badge-green' : f.ppv > 0 ? 'badge-red' : 'badge-muted';

      // Actionable "What They Need" / Closed-Month Outcome column
      const isFinalMonth = dashboardState.config.focus_mode === 'final';
      let needHtml = '';
      if (!dashboardState.config.focus_loaded) {
        needHtml = `<span class="ibo-sub">Target: <strong>${fmtPv(r.target_pv)} PV</strong> (${fmtPv(r.target_pv * 0.6)}+ VCS PV)</span>`;
      } else if (r.category === 'core_run') {
        needHtml = `<span class="badge badge-gold">Track Platinum's Core Run</span>`;
      } else if (f.qualified) {
        needHtml = `<span class="badge badge-green">✓ Qualified (+${fmtPv(f.ppv - r.target_pv)} PV buffer)</span>`;
      } else if (isFinalMonth) {
        if (f.pv_met && !f.vcs_met) {
          needHtml = `
            <div class="action-note">
              <span class="badge badge-red">Missed • VCS Short</span>
              <div class="ibo-sub" style="margin-top:0.2rem;">Finished at ${f.vcs_pct.toFixed(0)}% VCS (needed 60%)</div>
            </div>`;
        } else if (f.ppv <= 0) {
          needHtml = `<span class="badge badge-muted">Missed • No Volume</span>`;
        } else {
          needHtml = `
            <div class="action-note">
              <span class="badge badge-red">Missed (-${fmtPv(f.pv_gap)} PV short)</span>
              <div class="ibo-sub" style="margin-top:0.2rem;">${fmtPv(f.ppv)} / ${fmtPv(r.target_pv)} PV (${f.vcs_pct.toFixed(0)}% VCS)</div>
            </div>`;
        }
      } else if (f.pv_met && !f.vcs_met) {
        needHtml = `
          <div class="action-note">
            <span class="badge badge-blue">PV Met • VCS Short</span>
            <div style="margin-top:0.22rem;">Add <strong>+${fmtPv(f.vcs_pv_needed)} VCS PV</strong> to reach 60%</div>
          </div>`;
      } else if (f.pv_gap > 0 && f.vcs_pv_needed > f.pv_gap + 0.01) {
        needHtml = `
          <div class="action-note">
            <div>PV gap: <strong>+${fmtPv(f.pv_gap)} PV</strong></div>
            <div class="ibo-sub">Needs <strong>+${fmtPv(f.vcs_pv_needed)} VCS PV</strong> to lift ${f.vcs_pct.toFixed(0)}% &rarr; 60% VCS</div>
          </div>`;
      } else {
        const parts = [];
        if (f.vcs_pv_needed > 0) {
          parts.push(`<strong>${fmtPv(f.vcs_pv_needed)} VCS PV</strong>`);
        }
        if (f.any_pv_needed > 0) {
          parts.push(`${fmtPv(f.any_pv_needed)} any PV`);
        }
        needHtml = `
          <div class="action-note">
            <div>Needs <strong>+${fmtPv(f.total_orders_needed_pv)} PV</strong> total</div>
            <div class="ibo-sub">(${parts.join(' + ')})</div>
          </div>`;
      }

      // 4-Month Pips (Nov, Dec, Jan, Feb)
      const pips = QUAL_SHORT.map((q) => {
        const m = r.qual_months[q.code];
        let cls = 'mpip';
        let tip = `${q.title}: Not uploaded`;
        if (m && m.loaded) {
          if (m.qualified) {
            cls += ' win';
            tip = `${q.title}: QUALIFIED (${fmtPv(m.ppv)} PV, ${m.vcs_pct}% VCS)`;
          } else if (m.is_close) {
            cls += ' close';
            tip = `${q.title}: Close (${fmtPv(m.ppv)} / ${fmtPv(r.target_pv)} PV, ${m.vcs_pct}% VCS)`;
          } else {
            cls += ' miss';
            tip = `${q.title}: ${fmtPv(m.ppv)} PV (${m.vcs_pct}% VCS)`;
          }
        }
        return `<span class="${cls}" title="${escapeHtml(tip)}">${q.letter}</span>`;
      }).join('');

      return `
        <tr class="${rowClass}">
          <td>
            <div class="ibo-name">${escapeHtml(r.name)}</div>
            <div class="ibo-sub">
              <span class="mono">#${escapeHtml(r.ibo_number)}</span> &bull; ${escapeHtml(r.leg_leader)}
              ${
                (r.team_size || 1) > 1 && r.level > 1
                  ? `<button type="button" class="team-pill-btn" onclick="selectTeamFilter('${escapeHtml(r.ibo_number)}')" title="View ${escapeHtml(r.name)}'s full ${r.team_size}-IBO team">Team (${r.team_size})</button>`
                  : ''
              }
            </div>
          </td>
          <td>${tierBadge}</td>
          <td class="num mono">${fmtPv(r.aug_pv)}</td>
          <td class="num">${sepCell}</td>
          <td class="num mono">${fmtPv(r.oct_pv)}</td>
          <td class="num">${baselineCell}</td>
          <td class="num">
            <div class="mono" style="font-weight:700;">${r.category === 'core_run' ? 'Core Run' : fmtPv(r.target_pv)}</div>
            ${r.category !== 'core_run' ? `<div class="ibo-sub mono">≥${fmtPv(r.target_pv * 0.6)} VCS</div>` : ''}
          </td>
          <td class="num">
            <div class="mono" style="font-weight:700;">${fmtPv(f.ppv)}</div>
            ${r.category !== 'core_run' ? `<div class="prog-track"><div class="prog-fill ${fillClass}" style="width:${pct}%"></div></div>` : ''}
          </td>
          <td class="num">
            <span class="badge ${vcsBadgeClass} mono">${f.vcs_pct.toFixed(0)}%</span>
            <div class="ibo-sub mono">${fmtPv(f.vcs_pv)} PV</div>
          </td>
          <td>${needHtml}</td>
          <td class="center">
            <div class="month-pips">${pips}</div>
            <div class="ibo-sub">${r.months_qualified}/3 mos</div>
          </td>
        </tr>
      `;
    })
    .join('');
}

/* Upload & Sync Handlers */
function triggerSlotUpload(periodCode) {
  pendingUploadPeriod = periodCode;
  const input = document.getElementById('singleSlotInput');
  input.value = '';
  input.click();
}

async function handleSlotFileSelected(inputEl) {
  if (!inputEl.files || inputEl.files.length === 0) return;
  await uploadSingleFile(inputEl.files[0], pendingUploadPeriod);
  pendingUploadPeriod = '';
}

async function handleSlotDrop(ev, periodCode) {
  ev.preventDefault();
  ev.currentTarget.classList.remove('drag-over');
  if (!ev.dataTransfer.files || ev.dataTransfer.files.length === 0) return;
  await uploadSingleFile(ev.dataTransfer.files[0], periodCode);
}

async function handleBatchUpload(fileList) {
  if (!fileList || fileList.length === 0) return;
  for (const file of fileList) {
    await uploadSingleFile(file, '');
  }
  document.getElementById('multiFileInput').value = '';
}

async function uploadSingleFile(file, periodOverride) {
  const fd = new FormData();
  fd.append('file', file);
  if (periodOverride) fd.append('period_override', periodOverride);
  if (file.lastModified) fd.append('created_date', formatLocalDate(file.lastModified));
  fd.append('mode', 'auto');

  try {
    const res = await fetch('/api/upload-csv', { method: 'POST', body: fd });
    const data = await res.json();
    if (!res.ok) {
      alert(data.detail || 'Upload failed');
      return;
    }
    dashboardState = data.dashboard;
    renderAll();
  } catch (err) {
    alert('Error uploading CSV: ' + err.message);
  }
}

async function syncFromDrive() {
  const btn = document.getElementById('btnSyncDrive');
  const orig = btn.textContent;
  btn.textContent = 'Syncing Drive...';
  btn.disabled = true;
  try {
    const res = await fetch('/api/sync-drive', { method: 'POST' });
    const data = await res.json();
    if (!res.ok) {
      alert(data.detail || 'Google Drive sync failed');
    } else {
      dashboardState = data.dashboard;
      renderAll();
      const count = (data.imported || []).length;
      const folderLabel = (dashboardState.config && dashboardState.config.drive_folder_name) || 'Amway Personal / Data';
      const shorts = (data.matched_periods || [])
        .map((p) => (dashboardState.periods[p] ? dashboardState.periods[p].short : p))
        .join(', ');
      alert(
        count > 0
          ? `Synced ${count} new/updated CSV(s) from ${folderLabel} (${shorts || 'Drive'}).`
          : shorts
          ? `Up to date with ${folderLabel} (${shorts} loaded).`
          : `No matching Aug 2026 – Feb 2027 CSV files found in ${folderLabel}.`
      );
    }
  } catch (err) {
    alert('Drive sync error: ' + err.message);
  } finally {
    btn.textContent = orig;
    btn.disabled = false;
  }
}

async function selectFocusPeriod(periodCode) {
  const res = await fetch('/api/settings', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ focus_period: periodCode }),
  });
  const data = await res.json();
  if (res.ok) {
    dashboardState = data.dashboard;
    renderAll();
  }
}

async function changePeriodMode(periodCode, modeVal) {
  const res = await fetch('/api/settings', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ period_mode: { [periodCode]: modeVal } }),
  });
  const data = await res.json();
  if (res.ok) {
    dashboardState = data.dashboard;
    renderAll();
  }
}

async function toggleOrgExclusion(key, enabled) {
  const res = await fetch('/api/settings', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ [key]: !!enabled }),
  });
  const data = await res.json();
  if (res.ok) {
    dashboardState = data.dashboard;
    renderAll();
  }
}

function toggleGarciaExclusion(enabled) {
  return toggleOrgExclusion('exclude_enabled', enabled);
}

/* September Uplift Modal Logic */
function openModal(id) {
  document.getElementById(id).classList.add('open');
}

function closeModal(id) {
  document.getElementById(id).classList.remove('open');
}

function renderUpliftModalList() {
  const container = document.getElementById('upliftListContainer');
  const uplifts = dashboardState.uplifts || [];
  document.getElementById('modalUpliftCount').textContent = uplifts.length;

  if (uplifts.length === 0) {
    container.innerHTML = `<div style="padding:0.9rem; text-align:center; color:var(--text-muted); font-size:0.83rem;">No September uplift adjustments loaded.</div>`;
    return;
  }

  container.innerHTML = uplifts
    .map(
      (u) => {
        const metaParts = [u.invoice ? `Inv ${u.invoice}` : '', u.date || ''].filter(Boolean);
        return `
      <div class="uplift-row">
        <div>
          <strong>${escapeHtml(u.matched_name || u.name || u.query)}</strong>
          ${
            u.matched
              ? `<span class="badge badge-green mono" style="margin-left:0.4rem;">#${escapeHtml(u.ibo_number)}</span>`
              : `<span class="badge badge-amber" style="margin-left:0.4rem;">#${escapeHtml(u.ibo_number || u.query)} (pending CSV)</span>`
          }
          ${metaParts.length ? `<div class="ibo-sub mono">${escapeHtml(metaParts.join(' • '))}</div>` : ''}
        </div>
        <div style="display:flex; align-items:center; gap:0.5rem;">
          <span class="mono" style="font-weight:600; color:var(--red-600);">-${fmtPv(u.amount)} PV</span>
        </div>
      </div>
    `;
      }
    )
    .join('');
}

/* Google Drive Folder Picker */
const drivePickerState = {
  currentId: '',
  currentName: '',
  source: 'gdrive_cli',
  history: [],
  parentId: null,
  isSearch: false,
};

function openDrivePicker() {
  openModal('drivePickerModal');
  drivePickerState.history = [];
  const cfg = (dashboardState && dashboardState.config) || {};
  const startId = cfg.drive_local_dir || cfg.drive_folder_id || '';
  const startName = cfg.drive_folder_name || 'Amway Personal / Data';
  loadDriveFolder(startId, startName, '', true);
}

async function loadDriveFolder(folderId, folderName, query, skipHistory) {
  const listEl = document.getElementById('driveFolderList');
  const prevEl = document.getElementById('driveCsvPreview');
  const authEl = document.getElementById('driveAuthBox');
  const crumbEl = document.getElementById('driveBreadcrumb');
  const btnSelect = document.getElementById('btnSelectDriveFolder');

  if (!skipHistory && drivePickerState.currentId && !query && folderId !== drivePickerState.currentId) {
    drivePickerState.history.push({ id: drivePickerState.currentId, name: drivePickerState.currentName });
  }

  listEl.innerHTML = `<div style="padding:1rem; text-align:center; color:var(--text-muted); font-size:0.83rem;">Loading Google Drive...</div>`;
  prevEl.textContent = '';
  authEl.style.display = 'none';

  const params = new URLSearchParams();
  if (folderId) params.set('folder_id', folderId);
  if (folderName) params.set('folder_name', folderName);
  if (query) params.set('q', query);

  try {
    const res = await fetch('/api/drive/folders?' + params.toString());
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Failed to load Drive folders');

    if (!data.connected) {
      crumbEl.textContent = 'Google Drive Disconnected';
      listEl.innerHTML = '';
      prevEl.textContent = 'Sign in or mount Google Drive to browse folders.';
      authEl.style.display = 'block';
      document.getElementById('driveAuthMsg').textContent = data.error || 'Google Drive sign-in required.';
      document.getElementById('btnStartDriveAuth').style.display = data.can_start_auth ? 'inline-flex' : 'none';
      btnSelect.disabled = true;
      return;
    }

    drivePickerState.currentId = data.current_id || 'root';
    drivePickerState.currentName = data.current_name || 'My Drive';
    drivePickerState.source = data.source || 'gdrive_cli';
    drivePickerState.parentId = data.parent_id !== undefined ? data.parent_id : null;
    drivePickerState.isSearch = !!query;

    crumbEl.textContent = drivePickerState.currentName;
    document.getElementById('btnDriveUp').disabled =
      !query && drivePickerState.currentId === 'root';
    document.getElementById('driveSelectedHint').textContent =
      `Current saved: ${data.selected_folder_name || data.selected_folder_id || 'Amway Personal / Data'}`;

    const csvs = data.matching_csvs || [];
    if (query) {
      prevEl.innerHTML = 'Open a folder below from search results to preview matching CSVs.';
    } else if (csvs.length > 0) {
      prevEl.innerHTML = `<strong>Matched BGGI CSVs in this folder (${csvs.length}):</strong> ` +
        csvs.map((c) => `<span class="badge badge-green" style="margin:0.12rem 0.2rem 0.12rem 0;">${escapeHtml(c.short)}: ${escapeHtml(c.name)}</span>`).join('');
    } else {
      prevEl.innerHTML = 'No Aug 2026 – Feb 2027 Amway CSVs directly in this folder (check subfolders below).';
    }

    const canSelect = !query && (drivePickerState.currentId !== 'root' || drivePickerState.source === 'local_drive');
    btnSelect.disabled = !canSelect;

    const folders = data.folders || [];
    if (folders.length === 0) {
      listEl.innerHTML = `<div style="padding:1rem; text-align:center; color:var(--text-muted); font-size:0.83rem;">No subfolders found here.</div>`;
    } else {
      listEl.innerHTML = folders
        .map(
          (f) => `
          <div class="drive-folder-row" onclick="loadDriveFolder('${escapeHtml(f.id).replace(/'/g, "\\'")}', '${escapeHtml(f.name).replace(/'/g, "\\'")}', '')">
            <span style="font-weight:600;">&#128193; ${escapeHtml(f.name)}</span>
            <span style="font-size:0.75rem; color:var(--text-muted);">Open &rarr;</span>
          </div>`
        )
        .join('');
    }
  } catch (err) {
    crumbEl.textContent = 'Error';
    listEl.innerHTML = `<div style="padding:1rem; color:var(--red-600); font-size:0.83rem;">${escapeHtml(err.message)}</div>`;
    btnSelect.disabled = true;
  }
}

function driveGoUp() {
  if (drivePickerState.isSearch) {
    driveGoSaved();
    return;
  }
  if (drivePickerState.history.length > 0) {
    const prev = drivePickerState.history.pop();
    loadDriveFolder(prev.id, prev.name, '', true);
    return;
  }
  if (drivePickerState.parentId !== null) {
    loadDriveFolder(drivePickerState.parentId || 'root', drivePickerState.parentId || 'My Drive', '', true);
    return;
  }
  loadDriveFolder('root', 'My Drive', '', true);
}

function driveGoSaved() {
  const cfg = (dashboardState && dashboardState.config) || {};
  drivePickerState.history = [];
  loadDriveFolder(cfg.drive_local_dir || cfg.drive_folder_id || '', cfg.drive_folder_name || 'Amway Personal / Data', '', true);
}

function driveSearchFolders() {
  const q = (document.getElementById('driveSearchInput').value || '').trim();
  if (!q) return;
  loadDriveFolder('', '', q, true);
}

function driveOpenByUrl() {
  const raw = (document.getElementById('driveUrlInput').value || '').trim();
  if (!raw) return;
  loadDriveFolder(raw, '', '');
}

async function startDriveAuth() {
  const btn = document.getElementById('btnStartDriveAuth');
  const msg = document.getElementById('driveAuthMsg');
  btn.disabled = true;
  btn.textContent = 'Starting Sign-In...';
  try {
    const res = await fetch('/api/drive/auth/start', { method: 'POST' });
    const data = await res.json();
    if (data.ok && data.auth_url) {
      window.open(data.auth_url, '_blank', 'noopener');
      msg.innerHTML = `Sign-in opened in a new tab (<a href="${escapeHtml(data.auth_url)}" target="_blank" rel="noopener">open link again</a>). Finish signing in, then click <strong>Refresh Folders</strong>.`;
    } else {
      msg.textContent = data.error || 'Could not start Google Drive sign-in.';
    }
  } catch (err) {
    msg.textContent = 'Error starting sign-in: ' + err.message;
  } finally {
    btn.disabled = false;
    btn.textContent = 'Sign in with Google Drive';
  }
}

async function confirmSelectDriveFolder() {
  const btn = document.getElementById('btnSelectDriveFolder');
  const orig = btn.textContent;
  btn.disabled = true;
  btn.textContent = 'Matching Folder...';
  try {
    const res = await fetch('/api/drive/select-folder', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        folder_id: drivePickerState.currentId,
        folder_name: drivePickerState.currentName,
        source: drivePickerState.source,
      }),
    });
    const data = await res.json();
    if (!res.ok) throw new Error(data.detail || 'Failed to select folder');
    dashboardState = data.dashboard;
    renderAll();
    closeModal('drivePickerModal');
    const shorts = (data.matched_periods || [])
      .map((p) => (dashboardState.periods[p] ? dashboardState.periods[p].short : p))
      .join(', ');
    alert(
      shorts
        ? `Connected "${data.drive_folder_name}" — matched ${shorts}.`
        : `Connected "${data.drive_folder_name}". No Aug 2026 – Feb 2027 CSVs matched yet.`
    );
  } catch (err) {
    alert(err.message);
  } finally {
    btn.disabled = false;
    btn.textContent = orig;
  }
}

document.addEventListener('DOMContentLoaded', fetchDashboard);
