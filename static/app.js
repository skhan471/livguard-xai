/* LivGuard XAI — Single-Screen Forensic Investigation Workbench Logic */
(function () {
  const state = {
    claims: [],
    activeTwists: [],
    auditLog: [],
    twistDiffs: {}, // claim_id -> DecisionDiff
    selectedCohort: 'all',
    selectedClaimId: 'CLM-001',
    currentInvestigation: null,
    allTracesExpanded: false,
    benchmarkData: null,
    benchmarkFilter: 'all',
  };

  function escapeHtml(val) {
    return String(val ?? '')
      .replace(/&/g, '&amp;')
      .replace(/</g, '&lt;')
      .replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;')
      .replace(/'/g, '&#39;');
  }

  function fmtPkr(amount) {
    return `Rs ${Number(amount || 0).toLocaleString('en-PK', { maximumFractionDigits: 0 })}`;
  }

  function verdictBadgeMeta(verdict) {
    switch (verdict) {
      case 'REJECT_FREEZE_RING':
        return { label: 'REJECT & FREEZE RING', cls: 'bg-rose-500/20 text-rose-200 border-rose-500/50', dot: 'bg-rose-400' };
      case 'REJECT_POLICY_VIOLATION':
        return { label: 'REJECT (POLICY INVALID)', cls: 'bg-rose-500/20 text-rose-200 border-rose-500/50', dot: 'bg-rose-400' };
      case 'ESCALATE_MERCHANT_AUDIT':
        return { label: 'ESCALATE TO AUDIT', cls: 'bg-amber-500/20 text-amber-200 border-amber-500/50', dot: 'bg-amber-400' };
      case 'APPROVE_PAYOUT':
        return { label: 'APPROVE PAYOUT', cls: 'bg-emerald-500/20 text-emerald-200 border-emerald-500/50', dot: 'bg-emerald-400' };
      default:
        return { label: verdict || 'PENDING', cls: 'bg-slate-800 text-slate-300 border-slate-700', dot: 'bg-slate-400' };
    }
  }

  function cohortLabel(cohort) {
    switch (cohort) {
      case 'fraud_ring': return { text: 'Fraud Ring', cls: 'bg-rose-500/15 text-rose-300 border-rose-500/30' };
      case 'honest_family': return { text: 'Honest Family', cls: 'bg-emerald-500/15 text-emerald-300 border-emerald-500/30' };
      case 'conflict': return { text: 'Conflict', cls: 'bg-amber-500/15 text-amber-300 border-amber-500/30' };
      default: return { text: 'Clean', cls: 'bg-sky-500/15 text-sky-300 border-sky-500/30' };
    }
  }

  function showToast(message, tone = 'info') {
    const container = document.getElementById('toast-container');
    if (!container) return;
    const tones = {
      info: 'bg-slate-900 border-sky-500/50 text-sky-100',
      success: 'bg-emerald-950/95 border-emerald-500/50 text-emerald-100',
      warning: 'bg-amber-950/95 border-amber-500/50 text-amber-100',
      danger: 'bg-rose-950/95 border-rose-500/50 text-rose-100',
    };
    const el = document.createElement('div');
    el.className = `pointer-events-auto px-3.5 py-2.5 rounded-xl border shadow-xl text-xs font-medium max-w-sm transition-all duration-300 ${tones[tone] || tones.info}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => {
      el.style.opacity = '0';
      el.style.transform = 'translateY(8px)';
      setTimeout(() => el.remove(), 300);
    }, 3200);
  }

  // -------------------------------------------------------------------------
  // Runtime badge & cohort filter pills
  // -------------------------------------------------------------------------
  function renderRuntimeBadge(health) {
    const badge = document.getElementById('runtime-badge');
    if (!badge) return;
    if (health.agent_mode === 'vertex_ai') {
      badge.className = 'flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-semibold bg-emerald-500/15 text-emerald-300 border border-emerald-500/40 whitespace-nowrap';
      badge.innerHTML = `<span class="w-2 h-2 rounded-full bg-emerald-400 pulse-dot"></span><span>Vertex AI Live (${escapeHtml(health.gemini_model || 'ADC')})</span>`;
    } else {
      badge.className = 'flex items-center gap-1.5 px-2.5 py-1 rounded-full text-[11px] font-semibold bg-amber-500/10 text-amber-300 border border-amber-500/30 whitespace-nowrap';
      badge.innerHTML = `<span class="w-2 h-2 rounded-full bg-amber-400"></span><span>Local Deterministic</span>`;
    }
  }

  function updateCohortPillStyles() {
    document.querySelectorAll('.cohort-pill, .cohort-pill-sm').forEach((btn) => {
      const active = btn.dataset.cohort === state.selectedCohort;
      btn.className = btn.classList.contains('cohort-pill')
        ? `cohort-pill px-2.5 py-1 rounded-lg text-xs font-medium transition ${active ? 'bg-sky-500/20 text-sky-200 border border-sky-400/40' : 'text-slate-400 hover:text-slate-200 border border-transparent'}`
        : `cohort-pill-sm px-2.5 py-1 rounded-lg text-xs font-medium shrink-0 transition ${active ? 'bg-sky-500/20 text-sky-200 border border-sky-400/40' : 'bg-slate-900 text-slate-400 border border-slate-800'}`;
    });
  }

  // -------------------------------------------------------------------------
  // Left Column: Claim Queue
  // -------------------------------------------------------------------------
  function renderClaimQueue() {
    const queue = document.getElementById('claim-queue');
    const countEl = document.getElementById('queue-count');
    if (!queue) return;

    const filtered = state.selectedCohort === 'all'
      ? state.claims
      : state.claims.filter((c) => c.cohort === state.selectedCohort);
    if (countEl) countEl.textContent = `${filtered.length} / ${state.claims.length}`;

    queue.innerHTML = filtered.map((c) => {
      const selected = c.claim_id === state.selectedClaimId;
      const vb = verdictBadgeMeta(c.current_verdict);
      const ch = cohortLabel(c.cohort);
      const hasTwist = (c.active_twists_on_claim || []).length > 0;
      const decided = c.latest_decision ? c.latest_decision.decision : null;
      return `
        <button data-claim-id="${escapeHtml(c.claim_id)}" class="claim-item w-full text-left px-2.5 py-2 rounded-xl border transition ${
          selected
            ? 'bg-sky-500/15 border-sky-400/60 shadow-sm shadow-sky-500/10'
            : 'bg-slate-900/60 hover:bg-slate-800/70 border-slate-800/80'
        }">
          <div class="flex items-center justify-between gap-2">
            <div class="flex items-center gap-1.5 min-w-0">
              <span class="w-2 h-2 rounded-full shrink-0 ${vb.dot}" title="${escapeHtml(vb.label)}"></span>
              <span class="font-mono text-xs font-bold text-white">${escapeHtml(c.claim_id)}</span>
              ${c.high_value_review ? '<span class="text-[9px] font-bold px-1.5 py-0.5 rounded bg-amber-500/20 text-amber-300 border border-amber-500/40">HIGH VALUE</span>' : ''}
              ${hasTwist ? '<span class="text-[9px] font-bold px-1.5 py-0.5 rounded bg-violet-500/25 text-violet-200 border border-violet-400/40">TWIST</span>' : ''}
            </div>
            <span class="font-mono text-[11px] font-semibold text-slate-200 tabular-nums shrink-0">${escapeHtml(fmtPkr(c.bill_amount_pkr))}</span>
          </div>
          <div class="flex items-center justify-between gap-2 mt-1">
            <span class="text-[11px] text-slate-400 truncate">${escapeHtml(c.merchant_name)}</span>
            <span class="text-[9.5px] font-semibold px-1.5 py-0.5 rounded border shrink-0 ${ch.cls}">${escapeHtml(ch.text)}</span>
          </div>
          ${decided ? `<div class="mt-1 text-[9.5px] font-mono text-sky-300">✓ Signed: ${escapeHtml(decided)}</div>` : ''}
        </button>
      `;
    }).join('');

    queue.querySelectorAll('.claim-item').forEach((btn) => {
      btn.addEventListener('click', () => {
        investigateClaim(btn.dataset.claimId);
      });
    });
  }

  // -------------------------------------------------------------------------
  // Center Column: SHAP-Style Horizontal Additive Risk Waterfall
  // -------------------------------------------------------------------------
  function renderWaterfall(inv) {
    const container = document.getElementById('waterfall-chart');
    const finalEl = document.getElementById('waterfall-final-risk');
    if (!container) return;

    const factors = inv.attributions || [];
    const finalRisk = Number(inv.risk_score || 0);
    if (finalEl) {
      finalEl.textContent = finalRisk.toFixed(2);
      finalEl.className = `text-sm font-mono font-bold ${
        finalRisk >= 0.60 ? 'text-rose-400' : finalRisk <= 0.15 ? 'text-emerald-400' : 'text-amber-300'
      }`;
    }

    // Build cumulative waterfall bars
    let running = 0;
    const rows = factors.map((f) => {
      const start = f.category === 'baseline' ? 0 : running;
      const end = f.category === 'baseline' ? f.delta : running + f.delta;
      running = end;
      return {
        label: f.label,
        delta: f.delta,
        category: f.category,
        start,
        end,
        condition: f.condition_triggered,
      };
    });
    rows.push({
      label: 'Final Clamped Score [0–1]',
      delta: finalRisk,
      category: 'final',
      start: 0,
      end: finalRisk,
      condition: `Raw additive sum = ${Number(inv.risk_score_raw).toFixed(2)}, clamped to [0.00, 1.00].`,
    });

    const maxDomain = Math.max(1.0, ...rows.map((r) => Math.max(Math.abs(r.start), Math.abs(r.end))));
    const minDomain = Math.min(0, ...rows.map((r) => Math.min(r.start, r.end)));
    const span = maxDomain - minDomain || 1;
    const toPct = (v) => ((v - minDomain) / span) * 100;
    const threshPct = toPct(0.60);
    const zeroPct = toPct(0);

    container.innerHTML = `
      <div class="flex flex-col gap-1.5 min-w-[420px]">
        ${rows.map((r) => {
          const left = toPct(Math.min(r.start, r.end));
          const right = toPct(Math.max(r.start, r.end));
          const barW = Math.max(right - left, 0.8);
          let barCls = 'bg-slate-400';
          let deltaCls = 'text-slate-300';
          let deltaTxt = `${r.delta >= 0 ? '+' : ''}${r.delta.toFixed(2)}`;
          if (r.category === 'risk_increase') {
            barCls = 'bg-rose-500';
            deltaCls = 'text-rose-300';
          } else if (r.category === 'risk_decrease') {
            barCls = 'bg-emerald-500';
            deltaCls = 'text-emerald-300';
          } else if (r.category === 'baseline') {
            barCls = 'bg-sky-500';
            deltaCls = 'text-sky-300';
          } else if (r.category === 'final') {
            barCls = finalRisk >= 0.60 ? 'bg-rose-500' : 'bg-emerald-500';
            deltaCls = finalRisk >= 0.60 ? 'text-rose-200 font-bold' : 'text-emerald-200 font-bold';
            deltaTxt = finalRisk.toFixed(2);
          }
          return `
            <div class="grid grid-cols-12 items-center gap-2 text-[11px] ${r.category === 'final' ? 'pt-1.5 mt-0.5 border-t border-slate-800' : ''}" title="${escapeHtml(r.condition)}">
              <div class="col-span-5 truncate text-slate-300 ${r.category === 'final' ? 'font-bold text-white' : ''}">${escapeHtml(r.label)}</div>
              <div class="col-span-5 relative h-4 rounded bg-slate-900/90 border border-slate-800/80">
                <div class="absolute top-0 bottom-0 border-l border-slate-700" style="left: ${zeroPct.toFixed(1)}%"></div>
                <div class="absolute top-0 bottom-0 border-l border-dashed border-rose-400/80" style="left: ${threshPct.toFixed(1)}%" title="0.60 Rejection Threshold"></div>
                <div class="absolute top-0.5 bottom-0.5 rounded-sm ${barCls} transition-all duration-300" style="left: ${left.toFixed(1)}%; width: ${barW.toFixed(1)}%"></div>
              </div>
              <div class="col-span-2 text-right font-mono tabular-nums ${deltaCls}">${escapeHtml(deltaTxt)}</div>
            </div>
          `;
        }).join('')}
        <div class="grid grid-cols-12 text-[9.5px] font-mono text-slate-500 mt-0.5">
          <div class="col-span-5"></div>
          <div class="col-span-5 relative h-3.5">
            <span class="absolute left-0">${minDomain.toFixed(2)}</span>
            <span class="absolute text-rose-300/90 font-semibold -translate-x-1/2 whitespace-nowrap" style="left: ${threshPct.toFixed(1)}%">0.60 ▲</span>
            <span class="absolute right-0">${maxDomain.toFixed(2)}</span>
          </div>
          <div class="col-span-2"></div>
        </div>
      </div>
    `;
  }

  // -------------------------------------------------------------------------
  // Center Column: Decision Diff Banner
  // -------------------------------------------------------------------------
  function renderDecisionDiffBanner(claimId) {
    const el = document.getElementById('decision-diff-banner');
    if (!el) return;
    const diff = state.twistDiffs[claimId];
    if (!diff) {
      el.classList.add('hidden');
      el.innerHTML = '';
      return;
    }
    const beforeBadge = verdictBadgeMeta(diff.before.verdict);
    const afterBadge = verdictBadgeMeta(diff.after.verdict);
    const rDelta = `${diff.risk_delta >= 0 ? '+' : ''}${Number(diff.risk_delta).toFixed(2)}`;
    const cDelta = `${diff.confidence_delta >= 0 ? '+' : ''}${Number(diff.confidence_delta).toFixed(2)}`;

    el.classList.remove('hidden');
    el.innerHTML = `
      <div class="flex flex-wrap items-center justify-between gap-2 mb-2">
        <div class="flex items-center gap-2">
          <span class="text-[10px] font-bold uppercase tracking-wider px-2 py-0.5 rounded-full bg-violet-500/25 text-violet-100 border border-violet-400/50">Before vs. After Decision Diff</span>
          <span class="text-xs font-semibold text-white">${escapeHtml(diff.twist_label)}</span>
        </div>
        <span class="text-[11px] font-mono font-bold ${diff.verdict_changed ? 'text-amber-300' : 'text-slate-300'}">
          ${diff.verdict_changed ? 'VERDICT FLIPPED' : 'SCORE UPDATED'}
        </span>
      </div>
      <p class="text-[11px] text-slate-300 mb-2.5">${escapeHtml(diff.description)}</p>
      <div class="grid grid-cols-1 md:grid-cols-2 gap-2 mb-2.5">
        <div class="rounded-xl bg-slate-950/70 border border-slate-800 p-2.5">
          <div class="text-[10px] font-bold uppercase text-slate-400 mb-1">Before Twist</div>
          <span class="inline-block px-2 py-0.5 rounded-lg text-[10.5px] font-bold border ${beforeBadge.cls}">${escapeHtml(beforeBadge.label)}</span>
          <div class="font-mono text-[11px] text-slate-300 mt-1 tabular-nums">Risk ${Number(diff.before.risk_score).toFixed(2)} • Conf ${Number(diff.before.confidence_score).toFixed(2)}</div>
        </div>
        <div class="rounded-xl bg-slate-950/70 border border-violet-500/40 p-2.5">
          <div class="text-[10px] font-bold uppercase text-violet-300 mb-1">After Twist</div>
          <span class="inline-block px-2 py-0.5 rounded-lg text-[10.5px] font-bold border ${afterBadge.cls}">${escapeHtml(afterBadge.label)}</span>
          <div class="font-mono text-[11px] text-white mt-1 tabular-nums">
            Risk ${Number(diff.after.risk_score).toFixed(2)} (<span class="${diff.risk_delta > 0 ? 'text-rose-300' : 'text-emerald-300'}">${escapeHtml(rDelta)}</span>) •
            Conf ${Number(diff.after.confidence_score).toFixed(2)} (<span class="${diff.confidence_delta < 0 ? 'text-amber-300' : 'text-emerald-300'}">${escapeHtml(cDelta)}</span>)
          </div>
        </div>
      </div>
      <div class="flex flex-wrap gap-1.5">
        ${(diff.changed_factors || []).map((cf) => `
          <span class="text-[10px] font-mono px-2 py-0.5 rounded-lg bg-slate-950/80 border border-violet-500/35 text-violet-100">${escapeHtml(cf)}</span>
        `).join('')}
      </div>
    `;
  }

  // -------------------------------------------------------------------------
  // Right Column: Twist Status, Trace Steps, HITL Gate & Audit Log
  // -------------------------------------------------------------------------
  function renderTwistStatus() {
    const aActive = state.activeTwists.includes('twist_a_invalidation');
    const bActive = state.activeTwists.includes('twist_b_exoneration');
    const sa = document.getElementById('status-twist-a');
    const sb = document.getElementById('status-twist-b');
    if (sa) {
      sa.textContent = aActive ? 'ACTIVE' : 'READY';
      sa.className = aActive
        ? 'text-[10px] font-mono px-1.5 py-0.5 rounded bg-rose-500/25 text-rose-200 border border-rose-400/50'
        : 'text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-900/80 text-slate-400';
    }
    if (sb) {
      sb.textContent = bActive ? 'ACTIVE' : 'READY';
      sb.className = bActive
        ? 'text-[10px] font-mono px-1.5 py-0.5 rounded bg-emerald-500/25 text-emerald-200 border border-emerald-400/50'
        : 'text-[10px] font-mono px-1.5 py-0.5 rounded bg-slate-900/80 text-slate-400';
    }
  }

  function renderTraces(inv) {
    const wrap = document.getElementById('trace-steps');
    if (!wrap) return;
    wrap.innerHTML = (inv.trace || []).map((step, idx) => {
      const hasConflicts = (step.conflicts_detected || []).length > 0;
      const openAttr = state.allTracesExpanded || idx === 4 ? 'open' : '';
      return `
        <details ${openAttr} class="group rounded-xl bg-slate-900/75 border ${hasConflicts ? 'border-rose-500/35' : 'border-slate-800/90'} overflow-hidden">
          <summary class="px-2.5 py-2 cursor-pointer list-none flex items-center justify-between gap-2 hover:bg-slate-800/60 transition">
            <div class="flex items-center gap-2 min-w-0">
              <span class="w-5 h-5 rounded-md bg-slate-800 border border-slate-700 flex items-center justify-center text-[10px] font-mono font-bold text-sky-300 shrink-0">${step.step_index}</span>
              <span class="font-mono text-[11px] font-semibold text-white truncate">${escapeHtml(step.tool_name)}</span>
            </div>
            <div class="flex items-center gap-1.5 shrink-0">
              ${hasConflicts ? `<span class="text-[9px] font-bold px-1.5 py-0.5 rounded bg-rose-500/20 text-rose-300">${step.conflicts_detected.length} FLAG</span>` : ''}
              <span class="text-[10px] font-mono text-slate-500 tabular-nums">${Number(step.latency_ms).toFixed(1)}ms</span>
            </div>
          </summary>
          <div class="px-2.5 pb-2.5 pt-1 border-t border-slate-800/80 text-[11px] flex flex-col gap-1.5">
            <p class="text-slate-300">${escapeHtml(step.summary)}</p>
            ${hasConflicts ? `
              <div class="rounded-lg bg-rose-950/50 border border-rose-500/30 p-2 text-[10.5px] text-rose-200 space-y-0.5">
                ${step.conflicts_detected.map((m) => `<div>• ${escapeHtml(m)}</div>`).join('')}
              </div>
            ` : ''}
            <details class="rounded-lg bg-slate-950/80 border border-slate-800">
              <summary class="px-2 py-1 text-[10px] font-mono text-slate-400 cursor-pointer hover:text-slate-200">Raw Evidence JSON</summary>
              <pre class="p-2 text-[9.5px] font-mono text-slate-400 overflow-x-auto max-h-40">${escapeHtml(JSON.stringify(step.output, null, 2))}</pre>
            </details>
          </div>
        </details>
      `;
    }).join('');
  }

  function renderHitlWarning(inv) {
    const warn = document.getElementById('hitl-warning');
    if (!warn) return;
    const msgs = [];
    let tone = 'bg-slate-900/70 border-slate-700 text-slate-300';
    if (inv.account_freeze_recommended) {
      msgs.push('Human authorization required before freezing linked collusion ring accounts.');
      tone = 'bg-rose-500/15 border-rose-500/40 text-rose-200';
    }
    if (inv.verdict === 'ESCALATE_MERCHANT_AUDIT') {
      msgs.push(`Low confidence (${Number(inv.confidence_score).toFixed(2)} < 0.65): agent refused to auto-decide — merchant audit sign-off required.`);
      tone = 'bg-amber-500/15 border-amber-500/40 text-amber-200';
    }
    if (inv.high_value_review) {
      msgs.push(inv.high_value_reason || `High-value claim (${fmtPkr(inv.bill_amount_pkr)} >= Rs 5,000) requires mandatory human sign-off.`);
      if (!inv.account_freeze_recommended) {
        tone = 'bg-amber-500/15 border-amber-500/40 text-amber-200';
      }
    }
    if (msgs.length === 0) {
      warn.className = 'hidden';
      warn.textContent = '';
      return;
    }
    warn.className = `rounded-xl px-2.5 py-2 text-[11px] border leading-snug ${tone}`;
    warn.innerHTML = msgs.map((m) => `<div>⚠ ${escapeHtml(m)}</div>`).join('');
  }

  function renderAuditLog() {
    const list = document.getElementById('audit-log');
    const count = document.getElementById('audit-count');
    if (!list) return;
    if (count) count.textContent = `${state.auditLog.length} ${state.auditLog.length === 1 ? 'entry' : 'entries'}`;
    if (state.auditLog.length === 0) {
      list.innerHTML = '<p class="text-slate-500 italic text-[11px]">No human authorizations recorded yet.</p>';
      return;
    }
    list.innerHTML = state.auditLog.map((e) => {
      const ts = new Date(e.timestamp).toLocaleTimeString('en-PK', { hour12: true, hour: '2-digit', minute: '2-digit', second: '2-digit' });
      const vb = verdictBadgeMeta(e.decision);
      return `
        <div class="rounded-lg bg-slate-950/75 border border-slate-800 px-2.5 py-1.5">
          <div class="flex items-center justify-between gap-2">
            <span class="font-mono font-bold text-white text-[10.5px]">${escapeHtml(e.entry_id)} • ${escapeHtml(e.claim_id)}</span>
            <span class="font-mono text-[9.5px] text-slate-500">${escapeHtml(ts)}</span>
          </div>
          <div class="mt-0.5 flex items-center gap-1.5">
            <span class="text-[9.5px] font-bold px-1.5 py-0.5 rounded border ${vb.cls}">${escapeHtml(e.decision)}</span>
          </div>
          <p class="text-[10.5px] text-slate-400 mt-0.5">${escapeHtml(e.rationale)}</p>
        </div>
      `;
    }).join('');
  }

  // -------------------------------------------------------------------------
  // Render Full Investigation View
  // -------------------------------------------------------------------------
  function renderInvestigation(inv) {
    state.currentInvestigation = inv;
    state.selectedClaimId = inv.claim_id;

    // Header
    const vb = verdictBadgeMeta(inv.verdict);
    const ch = cohortLabel(inv.cohort);
    document.getElementById('hdr-claim-id').textContent = inv.claim_id;
    const hdrCohort = document.getElementById('hdr-cohort');
    hdrCohort.textContent = ch.text;
    hdrCohort.className = `text-[10px] font-semibold uppercase tracking-wider px-2 py-0.5 rounded-full border ${ch.cls}`;
    document.getElementById('hdr-hv').classList.toggle('hidden', !inv.high_value_review);
    document.getElementById('hdr-freeze').classList.toggle('hidden', !inv.account_freeze_recommended);
    document.getElementById('hdr-twist').classList.toggle('hidden', !state.twistDiffs[inv.claim_id]);
    document.getElementById('hdr-meta').textContent = `${inv.merchant_name} • ${fmtPkr(inv.bill_amount_pkr)} • Cluster: ${inv.graph.cluster_classification.replace(/_/g, ' ')}`;
    document.getElementById('hdr-scores').textContent = `${Number(inv.risk_score).toFixed(2)} / ${Number(inv.confidence_score).toFixed(2)}`;
    const hdrVerdict = document.getElementById('hdr-verdict');
    hdrVerdict.textContent = vb.label;
    hdrVerdict.className = `px-3 py-1.5 rounded-xl text-[11px] font-bold tracking-wide border whitespace-nowrap ${vb.cls}`;

    // Graph
    const cb = document.getElementById('cluster-badge');
    const cClass = inv.graph.cluster_classification;
    cb.textContent = cClass.replace(/_/g, ' ');
    cb.className = `text-[10px] font-semibold uppercase px-2 py-0.5 rounded-full border ${
      cClass === 'collusion_ring'
        ? 'bg-rose-500/20 text-rose-200 border-rose-500/40'
        : cClass === 'verified_household'
        ? 'bg-emerald-500/20 text-emerald-200 border-emerald-500/40'
        : cClass === 'pending_household'
        ? 'bg-amber-500/20 text-amber-200 border-amber-500/40'
        : 'bg-slate-800 text-slate-300 border-slate-700'
    }`;
    document.getElementById('graph-subtitle').textContent =
      `Accounts: ${inv.graph.cluster_account_ids.join(', ')} • Claims in 60m: ${inv.graph.claims_in_window_60m} • Unique cards: ${inv.graph.unique_payment_last4_count}`;
    window.renderEntityGraph('#entity-graph', '#graph-tooltip', inv.graph);

    // Decision Diff banner
    renderDecisionDiffBanner(inv.claim_id);

    // Waterfall
    renderWaterfall(inv);

    // Confidence Gauge
    const conf = Number(inv.confidence_score || 0);
    const confBar = document.getElementById('conf-bar');
    confBar.style.width = `${Math.round(conf * 100)}%`;
    confBar.className = `h-full rounded-full transition-all duration-500 ${
      conf < 0.65 ? 'bg-amber-400' : 'bg-emerald-500'
    }`;
    const confReadout = document.getElementById('conf-readout');
    confReadout.textContent = `${conf.toFixed(2)} ${conf < 0.65 ? '(BELOW 0.65 — ESCALATE)' : '(VERIFIED)'}`;
    confReadout.className = `text-xs font-mono font-bold tabular-nums ${conf < 0.65 ? 'text-amber-300' : 'text-emerald-300'}`;

    const dedWrap = document.getElementById('conf-deductions');
    const deds = inv.confidence_deductions || [];
    dedWrap.innerHTML = deds.length
      ? deds.map((d) => `
          <span class="text-[10.5px] font-mono px-2 py-0.5 rounded-lg bg-amber-500/15 border border-amber-500/35 text-amber-200" title="${escapeHtml(d.condition_triggered)}">
            ${escapeHtml(d.label)}: ${Number(d.delta).toFixed(2)}
          </span>
        `).join('')
      : '<span class="text-[10.5px] font-mono px-2 py-0.5 rounded-lg bg-emerald-500/10 border border-emerald-500/30 text-emerald-300">No confidence deductions applied (Base 0.95 intact)</span>';

    // Citations
    const citList = document.getElementById('citations-list');
    const citations = inv.citations || [];
    document.getElementById('citation-count').textContent = `${citations.length} verbatim citations`;
    citList.innerHTML = citations.map((c) => `
      <div class="rounded-lg bg-slate-950/70 border border-slate-800/90 px-2.5 py-2 text-[11px]">
        <div class="flex items-center justify-between gap-2 mb-0.5">
          <span class="font-mono font-bold text-sky-300 text-[10.5px]">${escapeHtml(c.record_id)}</span>
          <span class="text-[9.5px] uppercase tracking-wider px-1.5 py-0.5 rounded bg-slate-800 text-slate-400">${escapeHtml(c.source_type)}</span>
        </div>
        <p class="text-slate-300 leading-snug">“${escapeHtml(c.quote)}”</p>
      </div>
    `).join('');

    // Outcomes
    document.getElementById('customer-outcome').textContent = inv.customer_outcome;
    document.getElementById('merchant-outcome').textContent = inv.merchant_outcome;

    // Right column: summary, conflicts, trace, HITL
    const modelLabel = inv.model_name ? ` (${inv.model_name})` : '';
    const fbLabel = inv.fallback_reason ? ' • FALLBACK' : '';
    document.getElementById('trace-mode-tag').textContent = `${inv.mode}${modelLabel}${fbLabel}`;
    document.getElementById('executive-summary').textContent = inv.executive_summary;

    const cBox = document.getElementById('conflicts-box');
    const cList = document.getElementById('conflicts-list');
    if ((inv.conflicts || []).length > 0) {
      cBox.classList.remove('hidden');
      cList.innerHTML = inv.conflicts.map((m) => `<li>${escapeHtml(m)}</li>`).join('');
    } else {
      cBox.classList.add('hidden');
      cList.innerHTML = '';
    }

    renderTraces(inv);
    renderHitlWarning(inv);
    renderClaimQueue();
    renderTwistStatus();
  }

  // -------------------------------------------------------------------------
  // Benchmark Modal
  // -------------------------------------------------------------------------
  function renderBenchmarkModal() {
    const body = document.getElementById('benchmark-body');
    const data = state.benchmarkData;
    if (!body || !data) return;

    const rows = state.benchmarkFilter === 'all'
      ? data.results
      : data.results.filter((r) => r.cohort === state.benchmarkFilter);

    body.innerHTML = `
      <div class="grid grid-cols-2 lg:grid-cols-4 gap-3">
        <div class="rounded-xl bg-slate-900/90 border border-slate-800 p-3">
          <div class="text-[10px] font-bold uppercase text-slate-400">Overall Accuracy</div>
          <div class="text-xl font-mono font-bold text-white mt-0.5 tabular-nums">${data.passed_claims}/${data.total_claims} (${data.overall_accuracy_pct}%)</div>
        </div>
        <div class="rounded-xl bg-rose-950/40 border border-rose-500/35 p-3">
          <div class="text-[10px] font-bold uppercase text-rose-300">Fraud Ring Recall</div>
          <div class="text-xl font-mono font-bold text-rose-200 mt-0.5 tabular-nums">${data.fraud_ring_rejected}/${data.fraud_ring_total} (${data.fraud_ring_recall_pct}%)</div>
        </div>
        <div class="rounded-xl bg-emerald-950/40 border border-emerald-500/35 p-3">
          <div class="text-[10px] font-bold uppercase text-emerald-300">Honest Family FPR</div>
          <div class="text-xl font-mono font-bold text-emerald-200 mt-0.5 tabular-nums">${data.honest_family_fpr_pct}% (${data.honest_family_false_positives} FP)</div>
          <div class="text-[10px] text-emerald-300/80">${data.honest_family_approved} Approved, ${data.honest_family_escalated} Escalated</div>
        </div>
        <div class="rounded-xl bg-amber-950/40 border border-amber-500/35 p-3">
          <div class="text-[10px] font-bold uppercase text-amber-300">Conflict Escalation</div>
          <div class="text-xl font-mono font-bold text-amber-200 mt-0.5 tabular-nums">${data.conflict_escalated}/${data.conflict_total} (${data.escalation_accuracy_pct}%)</div>
          <div class="text-[10px] text-amber-300/80">HV Flags: ${escapeHtml((data.high_value_flagged_claim_ids || []).join(', '))}</div>
        </div>
      </div>

      <div class="flex flex-wrap items-center gap-1.5">
        ${[
          ['all', `All (${data.total_claims})`],
          ['fraud_ring', `Fraud Ring (${data.fraud_ring_total})`],
          ['honest_family', `Honest Family (${data.honest_family_total})`],
          ['conflict', `Conflicts (${data.conflict_total})`],
          ['clean_baseline', `Clean (${data.clean_baseline_total})`],
        ].map(([k, lbl]) => `
          <button data-bm-filter="${k}" class="bm-filter-btn px-2.5 py-1 rounded-lg text-xs font-medium border transition ${
            state.benchmarkFilter === k
              ? 'bg-sky-500/20 text-sky-200 border-sky-400/50'
              : 'bg-slate-900 text-slate-400 border-slate-800 hover:text-slate-200'
          }">${lbl}</button>
        `).join('')}
      </div>

      <div class="rounded-xl border border-slate-800 overflow-x-auto">
        <table class="w-full text-left border-collapse text-xs">
          <thead class="bg-slate-900/95 text-[10px] uppercase tracking-wider text-slate-400">
            <tr>
              <th class="px-3 py-2">Claim</th>
              <th class="px-3 py-2">Cohort</th>
              <th class="px-3 py-2">Expected</th>
              <th class="px-3 py-2">Actual Verdict</th>
              <th class="px-3 py-2 text-right">Risk</th>
              <th class="px-3 py-2 text-right">Conf</th>
              <th class="px-3 py-2">Flags</th>
              <th class="px-3 py-2 text-center">Pass</th>
            </tr>
          </thead>
          <tbody class="divide-y divide-slate-800/80">
            ${rows.map((r) => {
              const vb = verdictBadgeMeta(r.actual_verdict);
              const ch = cohortLabel(r.cohort);
              return `
                <tr data-bm-claim="${escapeHtml(r.claim_id)}" class="bm-row hover:bg-slate-800/60 cursor-pointer transition">
                  <td class="px-3 py-2 font-mono font-bold text-sky-300">${escapeHtml(r.claim_id)}</td>
                  <td class="px-3 py-2"><span class="text-[10px] px-1.5 py-0.5 rounded border ${ch.cls}">${escapeHtml(ch.text)}</span></td>
                  <td class="px-3 py-2 font-mono text-slate-300">${escapeHtml(r.expected_category)}</td>
                  <td class="px-3 py-2"><span class="text-[10px] font-bold px-2 py-0.5 rounded border ${vb.cls}">${escapeHtml(r.actual_verdict)}</span></td>
                  <td class="px-3 py-2 font-mono text-right tabular-nums">${Number(r.risk_score).toFixed(2)}</td>
                  <td class="px-3 py-2 font-mono text-right tabular-nums">${Number(r.confidence_score).toFixed(2)}</td>
                  <td class="px-3 py-2 text-[10px] text-amber-300">${r.high_value_review ? 'HIGH VALUE' : escapeHtml(r.notes || '—')}</td>
                  <td class="px-3 py-2 text-center font-bold ${r.passed ? 'text-emerald-400' : 'text-rose-400'}">${r.passed ? '✓' : '✗'}</td>
                </tr>
              `;
            }).join('')}
          </tbody>
        </table>
      </div>
    `;

    body.querySelectorAll('.bm-filter-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.benchmarkFilter = btn.dataset.bmFilter;
        renderBenchmarkModal();
      });
    });

    body.querySelectorAll('.bm-row').forEach((tr) => {
      tr.addEventListener('click', () => {
        document.getElementById('benchmark-modal').classList.add('hidden');
        investigateClaim(tr.dataset.bmClaim);
      });
    });
  }

  // -------------------------------------------------------------------------
  // API Actions
  // -------------------------------------------------------------------------
  async function loadHealth() {
    const res = await fetch('/health');
    if (!res.ok) throw new Error('Health check failed');
    const data = await res.json();
    renderRuntimeBadge(data);
    return data;
  }

  async function loadClaims() {
    const res = await fetch('/api/claims');
    if (!res.ok) throw new Error('Failed to load claims');
    const data = await res.json();
    state.claims = data.claims || [];
    state.activeTwists = data.active_twists || [];
    state.auditLog = data.audit_log || [];
    renderClaimQueue();
    renderTwistStatus();
    renderAuditLog();
  }

  async function investigateClaim(claimId) {
    try {
      const res = await fetch(`/api/investigate/${encodeURIComponent(claimId)}`, { method: 'POST' });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        throw new Error(err.detail || 'Investigation failed');
      }
      const inv = await res.json();
      renderInvestigation(inv);
    } catch (err) {
      showToast(`Error investigating ${claimId}: ${err.message}`, 'danger');
    }
  }

  async function triggerTwist(twistId) {
    try {
      const res = await fetch(`/api/twist/${encodeURIComponent(twistId)}`, { method: 'POST' });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        throw new Error(err.detail || 'Twist injection failed');
      }
      const payload = await res.json();
      state.activeTwists = payload.active_twists || [];
      state.twistDiffs[payload.diff.claim_id] = payload.diff;
      state.selectedCohort = 'all';
      updateCohortPillStyles();
      await loadClaims();
      renderInvestigation(payload.investigation);
      const flipMsg = payload.diff.verdict_changed
        ? `${payload.diff.claim_id} flipped: ${payload.diff.before.verdict_category} → ${payload.diff.after.verdict_category}`
        : `${payload.diff.claim_id} updated`;
      showToast(`Twist injected! ${flipMsg}`, twistId === 'twist_a_invalidation' ? 'warning' : 'success');
    } catch (err) {
      showToast(`Twist error: ${err.message}`, 'danger');
    }
  }

  async function submitDecision(decision) {
    const claimId = state.selectedClaimId;
    const rationaleInput = document.getElementById('hitl-rationale');
    const rationale = rationaleInput ? rationaleInput.value.trim() : '';
    try {
      const res = await fetch(`/api/decision/${encodeURIComponent(claimId)}`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ decision, rationale }),
      });
      if (!res.ok) {
        const err = await res.json().catch(() => ({ detail: res.statusText }));
        throw new Error(err.detail || 'Decision save failed');
      }
      const entry = await res.json();
      if (rationaleInput) rationaleInput.value = '';
      await loadClaims();
      showToast(`Recorded ${entry.entry_id}: ${decision} for ${claimId}`, 'success');
    } catch (err) {
      showToast(`Audit error: ${err.message}`, 'danger');
    }
  }

  async function openBenchmarkModal() {
    const modal = document.getElementById('benchmark-modal');
    const body = document.getElementById('benchmark-body');
    modal.classList.remove('hidden');
    body.innerHTML = '<div class="text-center py-10 text-slate-400 text-sm">Executing deterministic 30-claim benchmark…</div>';
    try {
      const res = await fetch('/api/benchmark', { method: 'POST' });
      if (!res.ok) throw new Error('Benchmark request failed');
      state.benchmarkData = await res.json();
      state.benchmarkFilter = 'all';
      renderBenchmarkModal();
    } catch (err) {
      body.innerHTML = `<div class="text-center py-10 text-rose-400 text-sm">Benchmark failed: ${escapeHtml(err.message)}</div>`;
    }
  }

  async function resetDemo() {
    try {
      const res = await fetch('/api/reset', { method: 'POST' });
      if (!res.ok) throw new Error('Reset failed');
      state.twistDiffs = {};
      state.selectedCohort = 'all';
      updateCohortPillStyles();
      await loadHealth();
      await loadClaims();
      await investigateClaim(state.selectedClaimId || 'CLM-001');
      showToast('Demo state reset cleanly (twists & audit log cleared).', 'info');
    } catch (err) {
      showToast(`Reset error: ${err.message}`, 'danger');
    }
  }

  // -------------------------------------------------------------------------
  // Wire Events & Boot
  // -------------------------------------------------------------------------
  function bindEvents() {
    document.querySelectorAll('.cohort-pill, .cohort-pill-sm').forEach((btn) => {
      btn.addEventListener('click', () => {
        state.selectedCohort = btn.dataset.cohort;
        updateCohortPillStyles();
        renderClaimQueue();
      });
    });

    document.querySelectorAll('.preset-btn').forEach((btn) => {
      btn.addEventListener('click', () => {
        const cid = btn.dataset.preset;
        state.selectedCohort = 'all';
        updateCohortPillStyles();
        investigateClaim(cid);
      });
    });

    document.getElementById('btn-twist-a').addEventListener('click', () => triggerTwist('twist_a_invalidation'));
    document.getElementById('btn-twist-b').addEventListener('click', () => triggerTwist('twist_b_exoneration'));
    document.getElementById('btn-benchmark').addEventListener('click', openBenchmarkModal);
    document.getElementById('btn-close-benchmark').addEventListener('click', () => {
      document.getElementById('benchmark-modal').classList.add('hidden');
    });
    document.getElementById('benchmark-modal').addEventListener('click', (e) => {
      if (e.target.id === 'benchmark-modal') e.target.classList.add('hidden');
    });
    document.getElementById('btn-reset').addEventListener('click', resetDemo);
    document.getElementById('btn-reset-zoom').addEventListener('click', () => window.resetEntityGraphZoom());

    document.getElementById('btn-toggle-all-traces').addEventListener('click', (e) => {
      state.allTracesExpanded = !state.allTracesExpanded;
      e.target.textContent = state.allTracesExpanded ? 'Collapse All' : 'Expand All';
      document.querySelectorAll('#trace-steps > details').forEach((d, idx) => {
        d.open = state.allTracesExpanded || idx === 4;
      });
    });

    document.querySelectorAll('.hitl-btn').forEach((btn) => {
      btn.addEventListener('click', () => submitDecision(btn.dataset.decision));
    });

    window.addEventListener('resize', () => {
      if (state.currentInvestigation?.graph) {
        window.renderEntityGraph('#entity-graph', '#graph-tooltip', state.currentInvestigation.graph);
      }
    });
  }

  async function init() {
    updateCohortPillStyles();
    bindEvents();
    try {
      await loadHealth();
      await loadClaims();
      await investigateClaim('CLM-001');
    } catch (err) {
      showToast(`Startup error: ${err.message}`, 'danger');
    }
  }

  document.addEventListener('DOMContentLoaded', init);
})();
