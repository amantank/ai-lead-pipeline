/* ═══════════════════════════════════════════════════════════
   LeadFlow AI — Dashboard Application Logic
   ═══════════════════════════════════════════════════════════ */

const API = window.location.origin;

/* ── Utility helpers ─────────────────────────────────────── */
const $ = (sel, ctx = document) => ctx.querySelector(sel);
const $$ = (sel, ctx = document) => [...ctx.querySelectorAll(sel)];
const sleep = ms => new Promise(r => setTimeout(r, ms));

function relativeTime(dateStr) {
  const diff = (Date.now() - new Date(dateStr).getTime()) / 1000;
  if (diff < 60) return 'just now';
  if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
  return `${Math.floor(diff / 86400)}d ago`;
}

function scoreClass(score) {
  if (score <= 30) return 'low';
  if (score <= 60) return 'mid';
  return 'high';
}

const platformIcons = {
  reddit:   `<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M12 0A12 12 0 0 0 0 12a12 12 0 0 0 12 12 12 12 0 0 0 12-12A12 12 0 0 0 12 0zm5.01 13.38c.15.36.23.75.23 1.14 0 2.72-3.13 4.93-7 4.93s-7-2.21-7-4.93c0-.39.08-.78.23-1.14a1.49 1.49 0 0 1-.66-1.23c0-.83.67-1.5 1.5-1.5.39 0 .74.15 1.01.39a9.78 9.78 0 0 1 4.42-1.36l.88-4.14a.3.3 0 0 1 .36-.24l2.94.62a1.05 1.05 0 0 1 1.97.37c0 .58-.47 1.05-1.05 1.05-.56 0-1.02-.44-1.05-1l-2.63-.56-.79 3.7a9.84 9.84 0 0 1 4.3 1.35c.27-.25.63-.39 1.01-.39.83 0 1.5.67 1.5 1.5 0 .48-.23.93-.59 1.23zM8.51 13.1c-.83 0-1.5.67-1.5 1.5s.67 1.5 1.5 1.5 1.5-.67 1.5-1.5-.67-1.5-1.5-1.5zm6.98 0c-.83 0-1.5.67-1.5 1.5s.67 1.5 1.5 1.5 1.5-.67 1.5-1.5-.67-1.5-1.5-1.5zm-6.43 4.43c-.15-.15-.15-.39 0-.54.15-.15.39-.15.54 0 .7.7 1.77 1.07 2.9 1.07s2.2-.37 2.9-1.07a.38.38 0 0 1 .54 0c.15.15.15.39 0 .54-.85.85-2.09 1.3-3.44 1.3s-2.59-.45-3.44-1.3z"/></svg>`,
  twitter:  `<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M18.244 2.25h3.308l-7.227 8.26 8.502 11.24H16.17l-5.214-6.817L4.99 21.75H1.68l7.73-8.835L1.254 2.25H8.08l4.713 6.231zm-1.161 17.52h1.833L7.084 4.126H5.117z"/></svg>`,
  discord:  `<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M20.317 4.37a19.79 19.79 0 0 0-4.885-1.515.074.074 0 0 0-.079.037c-.21.375-.444.864-.608 1.25a18.27 18.27 0 0 0-5.487 0 12.64 12.64 0 0 0-.617-1.25.077.077 0 0 0-.079-.037A19.74 19.74 0 0 0 3.677 4.37a.07.07 0 0 0-.032.027C.533 9.046-.32 13.58.099 18.057a.082.082 0 0 0 .031.057 19.9 19.9 0 0 0 5.993 3.03.078.078 0 0 0 .084-.028c.462-.63.874-1.295 1.226-1.994a.076.076 0 0 0-.041-.106 13.1 13.1 0 0 1-1.872-.892.077.077 0 0 1-.008-.128 10.2 10.2 0 0 0 .372-.292.074.074 0 0 1 .077-.01c3.928 1.793 8.18 1.793 12.062 0a.074.074 0 0 1 .078.01c.12.098.246.198.373.292a.077.077 0 0 1-.006.127 12.3 12.3 0 0 1-1.873.892.077.077 0 0 0-.041.107c.36.698.772 1.362 1.225 1.993a.076.076 0 0 0 .084.028 19.84 19.84 0 0 0 6.002-3.03.077.077 0 0 0 .032-.054c.5-5.177-.838-9.674-3.549-13.66a.06.06 0 0 0-.031-.03zM8.02 15.33c-1.183 0-2.157-1.085-2.157-2.419 0-1.333.956-2.419 2.157-2.419 1.21 0 2.176 1.096 2.157 2.42 0 1.333-.956 2.418-2.157 2.418zm7.975 0c-1.183 0-2.157-1.085-2.157-2.419 0-1.333.955-2.419 2.157-2.419 1.21 0 2.176 1.096 2.157 2.42 0 1.333-.946 2.418-2.157 2.418z"/></svg>`,
  linkedin: `<svg width="16" height="16" viewBox="0 0 24 24" fill="currentColor"><path d="M20.447 20.452h-3.554v-5.569c0-1.328-.027-3.037-1.852-3.037-1.853 0-2.136 1.445-2.136 2.939v5.667H9.351V9h3.414v1.561h.046c.477-.9 1.637-1.85 3.37-1.85 3.601 0 4.267 2.37 4.267 5.455v6.286zM5.337 7.433a2.062 2.062 0 0 1-2.063-2.065 2.064 2.064 0 1 1 2.063 2.065zm1.782 13.019H3.555V9h3.564v11.452zM22.225 0H1.771C.792 0 0 .774 0 1.729v20.542C0 23.227.792 24 1.771 24h20.451C23.2 24 24 23.227 24 22.271V1.729C24 .774 23.2 0 22.222 0h.003z"/></svg>`,
  email:    `<svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="2" y="4" width="20" height="16" rx="2"/><path d="m22 7-8.97 5.7a1.94 1.94 0 0 1-2.06 0L2 7"/></svg>`,
};

/* ═══════════════════════════════════════════════════════════
   APP STATE
   ═══════════════════════════════════════════════════════════ */
const app = {
  pipelineRunning: false,
  leads: [],
  keywords: [],
  config: {},
  stats: {},
  ws: null,
  refreshTimer: null,

  /* ── Initialise ───────────────────────────────────────── */
  async init() {
    this.initTabs();
    this.initToneSelector();
    await Promise.allSettled([
      this.loadLeads(),
      this.loadStats(),
      this.loadKeywords(),
      this.loadConfig(),
    ]);
    this.connectWebSocket();
    this.startAutoRefresh();
  },

  /* ── Tab Navigation ───────────────────────────────────── */
  initTabs() {
    $$('.tab-btn').forEach(btn => {
      btn.addEventListener('click', () => {
        $$('.tab-btn').forEach(b => b.classList.remove('active'));
        $$('.tab-panel').forEach(p => p.classList.remove('active'));
        btn.classList.add('active');
        $(`#panel-${btn.dataset.tab}`).classList.add('active');
        // Redraw charts when analytics tab opens
        if (btn.dataset.tab === 'analytics') this.renderCharts();
      });
    });
  },

  /* ── Tone Selector ────────────────────────────────────── */
  initToneSelector() {
    $$('.tone-pill').forEach(pill => {
      pill.addEventListener('click', () => {
        $$('.tone-pill').forEach(p => p.classList.remove('active'));
        pill.classList.add('active');
        pill.querySelector('input').checked = true;
      });
    });
  },

  /* ═══════════════════════════════════════════════════════
     API CALLS
     ═══════════════════════════════════════════════════════ */

  async apiFetch(path, opts = {}) {
    try {
      const res = await fetch(`${API}${path}`, {
        headers: { 'Content-Type': 'application/json', ...opts.headers },
        ...opts,
      });
      if (!res.ok) throw new Error(`HTTP ${res.status}`);
      return await res.json();
    } catch (err) {
      console.warn(`API ${path}:`, err);
      return null;
    }
  },

  /* ── Leads ────────────────────────────────────────────── */
  async loadLeads() {
    const data = await this.apiFetch('/api/leads');
    if (data) {
      this.leads = Array.isArray(data) ? data : (data.leads || []);
    }
    if (this.leads.length === 0) this.loadDemoLeads();
    this.renderLeads();
  },

  loadDemoLeads() {
    this.leads = [
      { id: 1, platform: 'reddit', author: 'u/startup_pete', content: 'We\'ve been looking for an affordable CRM that integrates with Slack and handles automated follow-ups. Any recommendations? Our team is ~15 people and we\'re scaling fast.', keywords: ['CRM', 'automated follow-ups', 'scaling'], score: 87, status: 'drafted', timestamp: new Date(Date.now() - 120000).toISOString(), drafted_message: 'Hey! I saw your post about CRM solutions. We built LeadFlow specifically for growing teams like yours — it plugs right into Slack and handles automated outreach sequences. Happy to set up a quick demo if you\'re interested!' },
      { id: 2, platform: 'twitter', author: '@devtools_sarah', content: 'Frustrated with our current lead gen tool. It misses so many relevant conversations and the scoring is basically random. Need something smarter.', keywords: ['lead gen', 'scoring'], score: 72, status: 'qualified', timestamp: new Date(Date.now() - 300000).toISOString(), drafted_message: '' },
      { id: 3, platform: 'discord', author: 'MarketingMike#4521', content: 'Does anyone know a good social listening tool that can monitor Reddit AND Discord simultaneously? Tired of switching between tabs.', keywords: ['social listening', 'monitor Reddit'], score: 93, status: 'new', timestamp: new Date(Date.now() - 60000).toISOString(), drafted_message: '' },
      { id: 4, platform: 'linkedin', author: 'Jennifer Walsh', content: 'Looking to automate our outbound prospecting. We\'re spending 4+ hours daily on manual research. There has to be a better way.', keywords: ['automate', 'outbound prospecting'], score: 81, status: 'drafted', timestamp: new Date(Date.now() - 540000).toISOString(), drafted_message: 'Hi Jennifer, I completely understand the pain of manual prospecting — we used to do the same. Our platform automates social listening + qualification so your team can focus on closing. Would love to show you how it works!' },
      { id: 5, platform: 'reddit', author: 'u/saas_founder_23', content: 'Just venting — our outreach response rate dropped to 2%. Cold emails are dead. Need to find warmer channels.', keywords: ['outreach', 'response rate', 'cold emails'], score: 45, status: 'qualified', timestamp: new Date(Date.now() - 900000).toISOString(), drafted_message: '' },
      { id: 6, platform: 'twitter', author: '@b2b_growth_hacker', content: 'Researching AI-powered sales tools for 2025. What are people using for intent signal detection?', keywords: ['AI-powered sales', 'intent signal'], score: 68, status: 'new', timestamp: new Date(Date.now() - 180000).toISOString(), drafted_message: '' },
      { id: 7, platform: 'email', author: 'mark@techcorp.io', content: 'Inbound inquiry: Interested in your social listening capabilities. Can it integrate with our existing HubSpot pipeline?', keywords: ['social listening', 'HubSpot', 'integrate'], score: 95, status: 'approved', timestamp: new Date(Date.now() - 30000).toISOString(), drafted_message: 'Hi Mark, absolutely! LeadFlow integrates natively with HubSpot — all qualified leads sync directly into your pipeline with full context. I\'ll send you our integration guide and set up a call this week.' },
      { id: 8, platform: 'discord', author: 'GrowthGuru#0088', content: 'Anyone tried using AI to qualify inbound leads? We get 200+ a day and most are junk. Manual review is killing us.', keywords: ['AI', 'qualify', 'inbound leads'], score: 78, status: 'drafted', timestamp: new Date(Date.now() - 420000).toISOString(), drafted_message: 'Totally feel that pain! We use NLP-based scoring to auto-qualify leads based on your ICP — cuts manual review by ~90%. Check out our approach if you\'re curious, happy to walk you through it.' },
    ];
  },

  renderLeads() {
    const grid = $('#feedGrid');
    const filtered = this.getFilteredLeads();

    if (filtered.length === 0) {
      grid.innerHTML = `
        <div class="empty-state">
          <div class="empty-state-icon">📡</div>
          <div class="empty-state-text">No leads match your filters</div>
          <div class="empty-state-sub">Adjust filters or wait for new leads</div>
        </div>`;
      return;
    }

    grid.innerHTML = filtered.map((lead, i) => this.leadCardHTML(lead, i)).join('');
  },

  leadCardHTML(lead, i) {
    const icon = platformIcons[lead.platform] || platformIcons.email;
    const sc = scoreClass(lead.score);
    const hasDraft = lead.drafted_message && lead.drafted_message.length > 0;
    return `
      <div class="lead-card glass animate-in" style="animation-delay:${i * 40}ms"
           data-id="${lead.id}" onclick="app.toggleLead(this)">
        <div class="lead-header">
          <div class="lead-platform-icon ${lead.platform}">${icon}</div>
          <div>
            <div class="lead-author">${this.decodeAndEscapeHtml(lead.author)}</div>
            <div style="font-size:var(--fs-xs);color:var(--text-tertiary)">
              ${lead.platform}
              ${lead.source_url ? ` • <a href="${lead.source_url}" target="_blank" onclick="event.stopPropagation()" style="color:var(--accent-primary);text-decoration:none;">View Original ↗</a>` : ''}
            </div>
          </div>
          <span class="lead-timestamp">${relativeTime(lead.created_at || lead.timestamp || new Date().toISOString())}</span>
        </div>
        <div class="lead-content">${this.decodeAndEscapeHtml(lead.content)}</div>
        <div class="lead-keywords">
          ${(lead.keywords || []).map(k => `<span class="keyword-badge">${this.escHtml(k)}</span>`).join('')}
        </div>
        <div class="lead-footer">
          <div class="score-bar-wrap">
            <div class="score-label"><span>Score</span><span>${lead.score}</span></div>
            <div class="score-bar"><div class="score-fill ${sc}" style="width:${lead.score}%"></div></div>
          </div>
          <span class="status-badge ${lead.status}">${lead.status}</span>
        </div>
        ${hasDraft ? `
        <div class="lead-detail">
          <div class="drafted-message-label">📝 Drafted Message</div>
          <div class="drafted-message">${this.escHtml(lead.drafted_message)}</div>
          <div class="lead-actions">
            <button class="btn btn-success" onclick="event.stopPropagation();app.approveLead(${lead.id})">✓ Approve</button>
            <button class="btn btn-danger" onclick="event.stopPropagation();app.rejectLead(${lead.id})">✕ Reject</button>
          </div>
        </div>` : `
        <div class="lead-detail">
          <div style="color:var(--text-tertiary);font-size:var(--fs-sm);font-style:italic">No drafted message yet — awaiting AI generation.</div>
        </div>`}
      </div>`;
  },

  toggleLead(el) {
    el.classList.toggle('expanded');
  },

  getFilteredLeads() {
    const plat = $('#filterPlatform').value;
    const stat = $('#filterStatus').value;
    const minS = parseInt($('#filterScoreMin').value) || 0;
    const maxS = parseInt($('#filterScoreMax').value) || 100;
    return this.leads.filter(l =>
      (plat === 'all' || l.platform === plat) &&
      (stat === 'all' || l.status === stat) &&
      l.score >= minS && l.score <= maxS
    );
  },

  applyFilters() {
    this.renderLeads();
  },

  async approveLead(id) {
    await this.apiFetch(`/api/leads/${id}/approve`, { method: 'POST' });
    const lead = this.leads.find(l => l.id === id);
    if (lead) lead.status = 'approved';
    this.renderLeads();
    toast('Message approved ✓', 'success');
  },

  async rejectLead(id) {
    await this.apiFetch(`/api/leads/${id}/reject`, { method: 'POST' });
    const lead = this.leads.find(l => l.id === id);
    if (lead) { lead.status = 'new'; lead.drafted_message = ''; }
    this.renderLeads();
    toast('Draft rejected', 'info');
  },

  /* ── Stats ────────────────────────────────────────────── */
  async loadStats() {
    const data = await this.apiFetch('/api/stats');
    if (data) {
      this.stats = data;
    } else {
      // Demo data
      this.stats = {
        total_leads: 1284,
        qualified_rate: 38.5,
        response_rate: 12.4,
        avg_score: 62,
        leads_today: 47,
        qualified_today: 18,
        messages_sent: 31,
        leads_change: 12.3,
        qualified_change: 5.1,
        response_change: 2.8,
        score_change: 3.2,
        leads_over_time: [
          { date: '05/18', count: 34 }, { date: '05/19', count: 52 },
          { date: '05/20', count: 41 }, { date: '05/21', count: 67 },
          { date: '05/22', count: 58 }, { date: '05/23', count: 73 },
          { date: '05/24', count: 47 },
        ],
        platform_breakdown: { reddit: 42, twitter: 28, discord: 15, linkedin: 10, email: 5 },
        intent_distribution: { buying: 18, researching: 52, venting: 30 },
        credentials: {
          reddit: true, twitter: false, discord: true, linkedin: false, email: true,
        },
      };
    }
    this.updateQuickStats();
    this.updateStatCards();
    this.updateCredentials();
  },

  updateQuickStats() {
    const s = this.stats;
    $('#qsLeadsToday').textContent = s.leads_today ?? '—';
    $('#qsQualified').textContent = s.qualified_today ?? '—';
    $('#qsMessages').textContent = s.messages_sent ?? '—';
  },

  updateStatCards() {
    const s = this.stats;
    animateNumber($('#statTotalLeads'), s.total_leads);
    $('#statQualifiedRate').textContent = `${s.qualified_rate ?? '—'}%`;
    $('#statResponseRate').textContent = `${s.response_rate ?? '—'}%`;
    animateNumber($('#statAvgScore'), s.avg_score);

    setChange('#statLeadsChange', s.leads_change);
    setChange('#statQualChange', s.qualified_change);
    setChange('#statRespChange', s.response_change);
    setChange('#statScoreChange', s.score_change);
  },

  updateCredentials() {
    const creds = this.stats.credentials;
    if (!creds) return;
    const items = $$('.credential-item');
    const platforms = ['reddit', 'twitter', 'discord', 'linkedin', 'email'];
    items.forEach((item, i) => {
      const connected = creds[platforms[i]];
      const dot = item.querySelector('.credential-dot');
      const status = item.querySelector('.credential-status');
      dot.className = `credential-dot ${connected ? 'connected' : 'disconnected'}`;
      status.textContent = connected ? 'Connected' : 'Not connected';
    });
  },

  /* ── Keywords ─────────────────────────────────────────── */
  async loadKeywords() {
    const data = await this.apiFetch('/api/keywords');
    if (data) {
      this.keywords = Array.isArray(data) ? data : (data.keywords || []);
    }
    if (this.keywords.length === 0) {
      this.keywords = [
        { id: 1, keyword: 'looking for CRM', platform: 'all', date_added: '2026-05-20', matches: 34 },
        { id: 2, keyword: 'lead generation tool', platform: 'reddit', date_added: '2026-05-18', matches: 21 },
        { id: 3, keyword: 'outreach automation', platform: 'twitter', date_added: '2026-05-19', matches: 18 },
        { id: 4, keyword: 'social listening', platform: 'all', date_added: '2026-05-15', matches: 56 },
        { id: 5, keyword: 'cold email alternative', platform: 'reddit', date_added: '2026-05-21', matches: 12 },
        { id: 6, keyword: 'sales prospecting tool', platform: 'linkedin', date_added: '2026-05-22', matches: 8 },
      ];
    }
    this.renderKeywords();
  },

  renderKeywords() {
    const tbody = $('#kwTableBody');
    if (this.keywords.length === 0) {
      tbody.innerHTML = `<tr><td colspan="5" class="empty-state" style="padding:var(--sp-10)">
        <div class="empty-state-icon">🔑</div>
        <div class="empty-state-text">No keywords yet</div>
        <div class="empty-state-sub">Add keywords above to start monitoring</div>
      </td></tr>`;
      return;
    }
    tbody.innerHTML = this.keywords.map(kw => `
      <tr>
        <td class="kw-word">${this.escHtml(kw.keyword)}</td>
        <td><span class="kw-platform">${platformIcons[kw.platform] || '🌐'} ${kw.platform}</span></td>
        <td>${kw.created_at || kw.date_added || 'N/A'}</td>
        <td>${kw.matches ?? '—'}</td>
        <td>
          <button class="btn-icon danger" onclick="app.deleteKeyword('${kw.id}')" title="Delete">
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2"><path d="M3 6h18M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>
          </button>
        </td>
      </tr>`).join('');
  },

  async addKeyword() {
    const input = $('#kwInput');
    const platform = $('#kwPlatform').value;
    const keyword = input.value.trim();
    if (!keyword) { toast('Enter a keyword', 'error'); return; }

    const newKw = {
      id: Date.now(),
      keyword,
      platform,
      date_added: new Date().toISOString().split('T')[0],
      matches: 0,
    };

    // Try API
    await this.apiFetch('/api/keywords', {
      method: 'POST',
      body: JSON.stringify({ keyword, platform }),
    });

    this.keywords.unshift(newKw);
    this.renderKeywords();
    input.value = '';
    toast(`Keyword "${keyword}" added`, 'success');
  },

  async deleteKeyword(id) {
    await this.apiFetch(`/api/keywords/${id}`, { method: 'DELETE' });
    this.keywords = this.keywords.filter(k => k.id !== id);
    this.renderKeywords();
    toast('Keyword removed', 'info');
  },

  /* ── Config ───────────────────────────────────────────── */
  async loadConfig() {
    const data = await this.apiFetch('/api/config');
    if (data) this.config = data;
    else {
      this.config = {
        icp: '',
        service: '',
        tone: 'casual',
        threshold: 50,
        rate_hour: 10,
        rate_day: 50,
        cooldown: 30,
      };
    }
    // Populate UI
    $('#cfgICP').value = this.config.icp || '';
    $('#cfgService').value = this.config.service || '';
    $('#cfgThreshold').value = this.config.threshold ?? 50;
    $('#thresholdValue').textContent = this.config.threshold ?? 50;
    $('#cfgRateHour').value = this.config.rate_hour ?? 10;
    $('#cfgRateDay').value = this.config.rate_day ?? 50;
    $('#cfgCooldown').value = this.config.cooldown ?? 30;
    // Tone
    const tone = this.config.tone || 'casual';
    $$('.tone-pill').forEach(p => {
      p.classList.toggle('active', p.dataset.tone === tone);
      p.querySelector('input').checked = p.dataset.tone === tone;
    });
  },

  async saveConfig() {
    const activeTone = $('.tone-pill.active');
    this.config = {
      icp: $('#cfgICP').value,
      service: $('#cfgService').value,
      tone: activeTone ? activeTone.dataset.tone : 'casual',
      threshold: parseInt($('#cfgThreshold').value),
      rate_hour: parseInt($('#cfgRateHour').value),
      rate_day: parseInt($('#cfgRateDay').value),
      cooldown: parseInt($('#cfgCooldown').value),
    };
    await this.apiFetch('/api/config', {
      method: 'PUT',
      body: JSON.stringify(this.config),
    });
    toast('Settings saved ✓', 'success');
  },

  /* ── Pipeline Toggle ──────────────────────────────────── */
  async togglePipeline() {
    this.pipelineRunning = !this.pipelineRunning;
    const btn = $('#pipelineToggle');
    const dot = $('#statusDot');
    const txt = $('#statusText');

    if (this.pipelineRunning) {
      btn.className = 'pipeline-toggle stop';
      btn.textContent = '■ Stop Pipeline';
      dot.classList.add('running');
      txt.textContent = 'Running';
      await this.apiFetch('/api/pipeline/start', { method: 'POST' });
      toast('Pipeline started', 'success');
    } else {
      btn.className = 'pipeline-toggle start';
      btn.textContent = '▶ Start Pipeline';
      dot.classList.remove('running');
      txt.textContent = 'Stopped';
      await this.apiFetch('/api/pipeline/stop', { method: 'POST' });
      toast('Pipeline stopped', 'info');
    }
  },

  /* ── WebSocket ────────────────────────────────────────── */
  connectWebSocket() {
    try {
      const wsProto = location.protocol === 'https:' ? 'wss' : 'ws';
      this.ws = new WebSocket(`${wsProto}://${location.host}/ws/leads`);

      this.ws.onmessage = (event) => {
        try {
          const payload = JSON.parse(event.data);
          let lead = null;
          if (payload.type === 'new_lead') {
            lead = payload.lead;
          } else if (payload.id) {
            // Fallback if the server sends the lead object directly
            lead = payload;
          }
          if (!lead) return;
          
          this.leads.unshift(lead);
          // Prepend card with animation
          const grid = $('#feedGrid');
          const tmp = document.createElement('div');
          tmp.innerHTML = this.leadCardHTML(lead, 0);
          const card = tmp.firstElementChild;
          card.classList.add('new-lead');
          grid.prepend(card);
          // Update quick stats
          const v = parseInt($('#qsLeadsToday').textContent) || 0;
          $('#qsLeadsToday').textContent = v + 1;
          toast(`New lead from ${lead.platform}`, 'info');
        } catch (e) { console.warn('WS parse error', e); }
      };

      this.ws.onclose = () => {
        console.log('WebSocket closed, reconnecting in 5s…');
        setTimeout(() => this.connectWebSocket(), 5000);
      };

      this.ws.onerror = () => { /* silently retry via onclose */ };
    } catch (e) {
      console.warn('WebSocket unavailable', e);
    }
  },

  /* ── Auto Refresh ─────────────────────────────────────── */
  startAutoRefresh() {
    this.refreshTimer = setInterval(() => {
      this.loadStats();
    }, 30000);
  },

  /* ── Charts ───────────────────────────────────────────── */
  renderCharts() {
    this.drawLeadsOverTime();
    this.drawPlatformDonut();
    this.drawIntentBars();
  },

  drawLeadsOverTime() {
    const canvas = $('#chartLeadsOverTime');
    const data = this.stats.leads_over_time;
    if (!canvas || !data || data.length === 0) return;
    const ctx = canvas.getContext('2d');
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.parentElement.getBoundingClientRect();
    canvas.width = rect.width * dpr;
    canvas.height = rect.height * dpr;
    canvas.style.width = rect.width + 'px';
    canvas.style.height = rect.height + 'px';
    ctx.scale(dpr, dpr);

    const W = rect.width, H = rect.height;
    const pad = { top: 20, right: 20, bottom: 40, left: 50 };
    const plotW = W - pad.left - pad.right;
    const plotH = H - pad.top - pad.bottom;

    const values = data.map(d => d.count);
    const maxVal = Math.max(...values) * 1.15;

    ctx.clearRect(0, 0, W, H);

    // Grid lines
    ctx.strokeStyle = 'rgba(255,255,255,.05)';
    ctx.lineWidth = 1;
    for (let i = 0; i <= 4; i++) {
      const y = pad.top + (plotH / 4) * i;
      ctx.beginPath(); ctx.moveTo(pad.left, y); ctx.lineTo(W - pad.right, y); ctx.stroke();
      ctx.fillStyle = 'rgba(148,163,184,.5)';
      ctx.font = '11px Inter';
      ctx.textAlign = 'right';
      ctx.fillText(Math.round(maxVal - (maxVal / 4) * i), pad.left - 10, y + 4);
    }

    // Points
    const pts = data.map((d, i) => ({
      x: pad.left + (plotW / (data.length - 1)) * i,
      y: pad.top + plotH - (d.count / maxVal) * plotH,
    }));

    // Gradient fill
    const grad = ctx.createLinearGradient(0, pad.top, 0, H - pad.bottom);
    grad.addColorStop(0, 'rgba(59,130,246,.25)');
    grad.addColorStop(1, 'rgba(59,130,246,.0)');
    ctx.beginPath();
    ctx.moveTo(pts[0].x, H - pad.bottom);
    pts.forEach(p => ctx.lineTo(p.x, p.y));
    ctx.lineTo(pts[pts.length - 1].x, H - pad.bottom);
    ctx.closePath();
    ctx.fillStyle = grad;
    ctx.fill();

    // Line
    const lineGrad = ctx.createLinearGradient(pad.left, 0, W - pad.right, 0);
    lineGrad.addColorStop(0, '#3b82f6');
    lineGrad.addColorStop(1, '#8b5cf6');
    ctx.beginPath();
    ctx.moveTo(pts[0].x, pts[0].y);
    // Smooth curve
    for (let i = 0; i < pts.length - 1; i++) {
      const xc = (pts[i].x + pts[i + 1].x) / 2;
      const yc = (pts[i].y + pts[i + 1].y) / 2;
      ctx.quadraticCurveTo(pts[i].x, pts[i].y, xc, yc);
    }
    ctx.quadraticCurveTo(pts[pts.length - 1].x, pts[pts.length - 1].y, pts[pts.length - 1].x, pts[pts.length - 1].y);
    ctx.strokeStyle = lineGrad;
    ctx.lineWidth = 2.5;
    ctx.stroke();

    // Dots
    pts.forEach((p, i) => {
      ctx.beginPath();
      ctx.arc(p.x, p.y, 4, 0, Math.PI * 2);
      ctx.fillStyle = '#fff';
      ctx.fill();
      ctx.beginPath();
      ctx.arc(p.x, p.y, 2.5, 0, Math.PI * 2);
      ctx.fillStyle = i === pts.length - 1 ? '#8b5cf6' : '#3b82f6';
      ctx.fill();
      // Labels
      ctx.fillStyle = 'rgba(148,163,184,.7)';
      ctx.font = '10px Inter';
      ctx.textAlign = 'center';
      ctx.fillText(data[i].date, p.x, H - pad.bottom + 20);
    });
  },

  drawPlatformDonut() {
    const canvas = $('#chartPlatform');
    const breakdown = this.stats.platform_breakdown;
    if (!canvas || !breakdown) return;
    const ctx = canvas.getContext('2d');
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.parentElement.getBoundingClientRect();
    const size = Math.min(rect.width, rect.height);
    canvas.width = size * dpr;
    canvas.height = size * dpr;
    canvas.style.width = size + 'px';
    canvas.style.height = size + 'px';
    ctx.scale(dpr, dpr);

    const cx = size / 2, cy = size / 2, r = size * 0.38, inner = size * 0.24;
    const colors = ['#3b82f6', '#8b5cf6', '#22d3ee', '#f59e0b', '#22c55e'];
    const labels = Object.keys(breakdown);
    const vals = Object.values(breakdown);
    const total = vals.reduce((a, b) => a + b, 0);

    ctx.clearRect(0, 0, size, size);

    let angle = -Math.PI / 2;
    vals.forEach((v, i) => {
      const slice = (v / total) * Math.PI * 2;
      ctx.beginPath();
      ctx.arc(cx, cy, r, angle, angle + slice);
      ctx.arc(cx, cy, inner, angle + slice, angle, true);
      ctx.closePath();
      ctx.fillStyle = colors[i % colors.length];
      ctx.fill();
      // subtle gap
      ctx.strokeStyle = 'rgba(6,10,20,.8)';
      ctx.lineWidth = 2;
      ctx.stroke();
      angle += slice;
    });

    $('#donutTotal').textContent = total;

    // Legend
    const legendEl = $('#platformLegend');
    legendEl.innerHTML = labels.map((l, i) =>
      `<div class="legend-item"><span class="legend-dot" style="background:${colors[i]}"></span>${l} (${vals[i]}%)</div>`
    ).join('');
  },

  drawIntentBars() {
    const canvas = $('#chartIntent');
    const dist = this.stats.intent_distribution;
    if (!canvas || !dist) return;
    const ctx = canvas.getContext('2d');
    const dpr = window.devicePixelRatio || 1;
    const rect = canvas.parentElement.getBoundingClientRect();
    canvas.width = rect.width * dpr;
    canvas.height = rect.height * dpr;
    canvas.style.width = rect.width + 'px';
    canvas.style.height = rect.height + 'px';
    ctx.scale(dpr, dpr);

    const W = rect.width, H = rect.height;
    const pad = { top: 20, right: 20, bottom: 50, left: 20 };
    const labels = Object.keys(dist);
    const values = Object.values(dist);
    const max = Math.max(...values) * 1.2;
    const barW = Math.min(80, (W - pad.left - pad.right) / labels.length - 20);
    const colors = ['#22c55e', '#3b82f6', '#ef4444'];
    const emojis = ['💰', '🔍', '😤'];

    ctx.clearRect(0, 0, W, H);

    labels.forEach((label, i) => {
      const x = pad.left + ((W - pad.left - pad.right) / labels.length) * i + ((W - pad.left - pad.right) / labels.length - barW) / 2;
      const barH = (values[i] / max) * (H - pad.top - pad.bottom);
      const y = H - pad.bottom - barH;

      // Bar with gradient
      const grad = ctx.createLinearGradient(0, y, 0, H - pad.bottom);
      grad.addColorStop(0, colors[i]);
      grad.addColorStop(1, colors[i] + '33');
      ctx.fillStyle = grad;
      roundedRect(ctx, x, y, barW, barH, 6);
      ctx.fill();

      // Glow
      ctx.shadowColor = colors[i];
      ctx.shadowBlur = 12;
      ctx.fillStyle = colors[i] + '22';
      roundedRect(ctx, x, y, barW, barH, 6);
      ctx.fill();
      ctx.shadowBlur = 0;

      // Value
      ctx.fillStyle = '#f1f5f9';
      ctx.font = '600 13px Inter';
      ctx.textAlign = 'center';
      ctx.fillText(`${values[i]}%`, x + barW / 2, y - 10);

      // Label
      ctx.fillStyle = 'rgba(148,163,184,.7)';
      ctx.font = '11px Inter';
      ctx.fillText(`${emojis[i]} ${label}`, x + barW / 2, H - pad.bottom + 25);
    });
  },

  /* ── Helpers ──────────────────────────────────────────── */
  escHtml(str) {
    if (!str) return '';
    const div = document.createElement('div');
    div.textContent = str;
    return div.innerHTML;
  },

  decodeAndEscapeHtml(str) {
    if (!str) return '';
    // Decode HTML entities (like &#x27;) provided by APIs
    const parser = new DOMParser();
    const doc = parser.parseFromString(str, 'text/html');
    const text = doc.documentElement.textContent;
    // Then safely escape it for our own rendering
    const div = document.createElement('div');
    div.textContent = text;
    return div.innerHTML;
  },
};

/* ── Rounded rect helper ──────────────────────────────── */
function roundedRect(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.moveTo(x + r, y);
  ctx.lineTo(x + w - r, y);
  ctx.quadraticCurveTo(x + w, y, x + w, y + r);
  ctx.lineTo(x + w, y + h - r);
  ctx.quadraticCurveTo(x + w, y + h, x + w - r, y + h);
  ctx.lineTo(x + r, y + h);
  ctx.quadraticCurveTo(x, y + h, x, y + h - r);
  ctx.lineTo(x, y + r);
  ctx.quadraticCurveTo(x, y, x + r, y);
  ctx.closePath();
}

/* ── Number animation ─────────────────────────────────── */
function animateNumber(el, target, duration = 800) {
  if (!el || target == null) return;
  const start = parseInt(el.textContent) || 0;
  const diff = target - start;
  if (diff === 0) { el.textContent = target; return; }
  const startTime = performance.now();
  function tick(now) {
    const t = Math.min((now - startTime) / duration, 1);
    const eased = 1 - Math.pow(1 - t, 3); // ease-out cubic
    el.textContent = Math.round(start + diff * eased);
    if (t < 1) requestAnimationFrame(tick);
  }
  requestAnimationFrame(tick);
}

/* ── Change indicator ─────────────────────────────────── */
function setChange(sel, val) {
  const el = $(sel);
  if (!el || val == null) return;
  const up = val >= 0;
  el.className = `stat-change ${up ? 'up' : 'down'}`;
  el.textContent = `${up ? '↑' : '↓'} ${Math.abs(val)}%`;
}

/* ── Toast Notifications ──────────────────────────────── */
function toast(message, type = 'info') {
  const container = $('#toastContainer');
  const el = document.createElement('div');
  el.className = `toast ${type}`;
  const icons = { success: '✓', error: '✕', info: 'ℹ' };
  el.innerHTML = `<span>${icons[type] || 'ℹ'}</span> ${message}`;
  container.appendChild(el);
  setTimeout(() => {
    el.classList.add('exiting');
    setTimeout(() => el.remove(), 300);
  }, 3500);
}

/* ── Boot ─────────────────────────────────────────────── */
document.addEventListener('DOMContentLoaded', () => app.init());

/* ── Resize debounce for charts ───────────────────────── */
let resizeTimer;
window.addEventListener('resize', () => {
  clearTimeout(resizeTimer);
  resizeTimer = setTimeout(() => {
    if ($('#panel-analytics').classList.contains('active')) app.renderCharts();
  }, 200);
});
