const State = {
  view: "overview",
  user: null,
  filters: {},
  chatHistory: [],
  lastSql: "",
};

function renderMarkdown(md) {
  const safe = esc(String(md || ""));
  const lines = safe.split("\n");
  let html = "";
  let inList = false;
  const fmt = (s) => s
    .replace(/\*\*(.+?)\*\*/g, "<strong>$1</strong>")
    .replace(/\*(.+?)\*/g, "<em>$1</em>")
    .replace(/`(.+?)`/g, "<code>$1</code>");
  for (const raw of lines) {
    const line = raw.trim();
    if (!line) {
      if (inList) { html += "</ul>"; inList = false; }
      continue;
    }
    if (line.startsWith("### ")) {
      if (inList) { html += "</ul>"; inList = false; }
      html += `<h4>${fmt(line.slice(4))}</h4>`;
    } else if (line.startsWith("- ")) {
      if (!inList) { html += "<ul>"; inList = true; }
      html += `<li>${fmt(line.slice(2))}</li>`;
    } else {
      if (inList) { html += "</ul>"; inList = false; }
      html += `<p style="margin:6px 0;">${fmt(line)}</p>`;
    }
  }
  if (inList) html += "</ul>";
  return html;
}

const VIEW_TITLES = {
  "overview": "Overview",
  "data-sources": "Data Sources",
  "data-quality": "Data Quality & Profiling",
  "kpi-dashboard": "KPI Dashboard",
  "ai-analyst": "AI Business Analyst",
  "sql-workspace": "SQL Intelligence Workspace",
  "trends-anomalies": "Trends & Anomalies",
  "root-cause": "Root Cause Analysis",
  "forecasting": "Predictive Analytics & Forecasting",
  "recommendations": "Recommendations & Action Tracker",
  "reports": "Automated Business Reports",
  "settings": "Workspace Settings & Audit Log",
};

function esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function fmtKpi(k) {
  if (k.actual_value === null || k.actual_value === undefined) return "—";
  if (k.unit === "currency") return "$" + Number(k.actual_value).toLocaleString(undefined, { maximumFractionDigits: 2 });
  if (k.unit === "percent") return Number(k.actual_value).toFixed(2) + "%";
  if (k.unit === "hours") return Number(k.actual_value).toFixed(2) + " hrs";
  return Number(k.actual_value).toLocaleString(undefined, { maximumFractionDigits: 2 });
}

function statusBadge(status) {
  const map = {
    on_track: "badge-success",
    warning: "badge-warning",
    critical: "badge-danger",
    neutral: "badge-info",
    Critical: "badge-danger",
    High: "badge-warning",
    Medium: "badge-info",
    Low: "badge-success",
  };
  return `<span class="badge ${map[status] || "badge-info"}">${esc(status).replace("_", " ").toUpperCase()}</span>`;
}

function openModal(title, html) {
  document.getElementById("modal-title").textContent = title;
  document.getElementById("modal-body").innerHTML = html;
  document.getElementById("modal-backdrop").classList.add("open");
}

function closeModal() {
  document.getElementById("modal-backdrop").classList.remove("open");
}

function renderDataTable(columns, rows) {
  if (!columns || !columns.length) return `<div class="empty-state">No columns to display</div>`;
  if (!rows || !rows.length) return `<div class="empty-state">0 matching rows</div>`;
  return `<div class="table-wrap"><table>
    <thead><tr>${columns.map(c => `<th>${esc(c)}</th>`).join("")}</tr></thead>
    <tbody>${rows.map(r => `<tr>${columns.map(c => `<td>${esc(r[c] ?? "")}</td>`).join("")}</tr>`).join("")}</tbody>
  </table></div>`;
}

async function navigate(view) {
  State.view = view;
  document.querySelectorAll(".nav-item").forEach(b => b.classList.toggle("active", b.dataset.view === view));
  document.getElementById("view-title").textContent = VIEW_TITLES[view] || view;
  document.getElementById("sidebar").classList.remove("open");
  const main = document.getElementById("main-content");
  main.innerHTML = `<div class="empty-state">Loading ${esc(VIEW_TITLES[view] || view)}...</div>`;
  try {
    await Views[view](main);
  } catch (err) {
    main.innerHTML = `<div class="card"><div class="badge badge-danger">Error</div><p style="margin-top:8px;">${esc(err.message)}</p></div>`;
  }
}

const Views = {
  async overview(root) {
    const [dsRes, dashRes, taRes, recRes] = await Promise.all([
      API.get("/api/datasets"),
      API.get("/api/dashboard"),
      API.get("/api/analytics/trends-anomalies"),
      API.get("/api/recommendations"),
    ]);

    const dsCount = dsRes.datasets.length;
    const tblCount = dsRes.tables.length;
    const avgQuality = dsCount ? (dsRes.datasets.reduce((s, d) => s + d.quality_score, 0) / dsCount).toFixed(1) : "—";
    const kpis = (dashRes.kpis || []).slice(0, 4);

    if (!dsCount) {
      root.innerHTML = `<div class="card empty-state">
        <h2 style="margin-bottom:8px;">Welcome to AI Business Analyst</h2>
        <p style="margin-bottom:16px;">Upload an Excel (.xlsx, .xls) or CSV dataset to automatically generate KPIs, dashboards, SQL analysis, anomaly detection, forecasts, and executive recommendations.</p>
        <button class="btn btn-primary" onclick="navigate('data-sources')">Upload Your First Dataset</button>
      </div>`;
      return;
    }

    root.innerHTML = `
      <div class="grid grid-4" style="margin-bottom:18px;">
        <div class="card"><div class="kpi-label">Datasets / Tables</div><div class="kpi-value">${dsCount} / ${tblCount}</div><div class="kpi-meta"><span>Active workspace</span></div></div>
        <div class="card"><div class="kpi-label">Avg Data Quality</div><div class="kpi-value">${avgQuality}/100</div><div class="kpi-meta"><span>Automated profiling</span></div></div>
        <div class="card"><div class="kpi-label">Detected Anomalies</div><div class="kpi-value">${(taRes.anomalies || []).length}</div><div class="kpi-meta"><span>Seasonal-adjusted</span></div></div>
        <div class="card"><div class="kpi-label">Actionable Insights</div><div class="kpi-value">${(recRes.recommendations || []).length}</div><div class="kpi-meta"><span>Evidence-backed</span></div></div>
      </div>

      <div class="grid grid-4" style="margin-bottom:18px;">
        ${kpis.map((k, idx) => `
          <div class="card kpi-card" onclick="showKpiDrilldown(${idx})">
            <div class="kpi-label">${esc(k.name)}</div>
            <div class="kpi-value">${fmtKpi(k)}</div>
            <div class="kpi-meta">
              <span>${k.pct_change !== null && k.pct_change !== undefined ? (k.pct_change >= 0 ? "+" : "") + k.pct_change + "% MoM" : esc(k.period_label)}</span>
              ${statusBadge(k.status)}
            </div>
          </div>
        `).join("")}
      </div>

      <div class="grid grid-2">
        <div class="card">
          <div class="card-header"><span class="card-title">Primary Performance Trend</span></div>
          <div id="ov-line-chart" class="chart-container"></div>
        </div>
        <div class="card">
          <div class="card-header"><span class="card-title">Priority Recommendations</span><button class="btn btn-sm" onclick="navigate('recommendations')">View All</button></div>
          <div style="display:flex;flex-direction:column;gap:10px;">
            ${(recRes.recommendations || []).slice(0, 4).map(r => `
              <div style="padding:10px;border:1px solid var(--border-color);border-radius:8px;">
                <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:4px;">
                  <strong style="font-size:13px;">${esc(r.title)}</strong>
                  ${statusBadge(r.priority)}
                </div>
                <div style="font-size:12px;color:var(--text-secondary);">${esc(r.recommended_action)}</div>
              </div>
            `).join("") || `<div class="empty-state">No critical recommendations</div>`}
          </div>
        </div>
      </div>`;

    window._latestKpis = dashRes.kpis || [];
    const ts = dashRes.charts?.time_series;
    if (ts) Charts.renderLineChart(document.getElementById("ov-line-chart"), ts.labels, ts.values);
  },

  async "data-sources"(root) {
    const data = await API.get("/api/datasets");
    root.innerHTML = `
      <div class="card" style="margin-bottom:18px;">
        <div class="card-header">
          <div><div class="card-title">Upload Excel (.xlsx, .xls) or CSV Files</div><div class="card-sub">Supports multiple files & multi-sheet workbooks. Original files are preserved untouched.</div></div>
        </div>
        <div style="display:flex;gap:12px;align-items:center;flex-wrap:wrap;">
          <input id="file-upload-input" type="file" multiple accept=".csv,.xlsx,.xls" class="input" style="max-width:420px;" />
          <button id="upload-submit-btn" class="btn btn-primary">Upload & Profile Datasets</button>
          <span id="upload-status" style="font-size:12.5px;color:var(--text-secondary);"></span>
        </div>
      </div>

      <div class="card" style="margin-bottom:18px;">
        <div class="card-header"><span class="card-title">Workspace Tables (${data.tables.length})</span></div>
        ${data.tables.length ? `
          <div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>table_name</th><th>original_filename</th><th>sheet_name</th>
                  <th>row_count</th><th>col_count</th><th>quality_score</th><th>action</th>
                </tr>
              </thead>
              <tbody>
                ${data.tables.map(t => `
                  <tr>
                    <td><strong>${esc(t.table_name)}</strong></td>
                    <td>${esc(t.original_filename)}</td>
                    <td>${esc(t.sheet_name || "")}</td>
                    <td>${t.row_count}</td>
                    <td>${t.col_count}</td>
                    <td>${t.quality_score ?? ""}</td>
                    <td><button class="btn btn-sm" style="background:#dc2626;color:#fff;border:none;" onclick="dropDatasetTable('${esc(t.table_name)}')">Drop</button></td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>` : `<div class="empty-state">No tables uploaded yet.</div>`}
      </div>

      <div class="card">
        <div class="card-header" style="flex-wrap:wrap;">
          <span class="card-title">Record Preview & Validation</span>
          <div style="display:flex;gap:8px;align-items:center;">
            <select id="preview-tbl-select" class="select" style="width:200px;">
              ${data.tables.map(t => `<option value="${esc(t.table_name)}">${esc(t.table_name)}</option>`).join("")}
            </select>
            <input id="preview-search" class="input" placeholder="Filter records..." style="width:200px;" />
            <button id="preview-go-btn" class="btn btn-sm btn-primary">Filter</button>
          </div>
        </div>
        <div id="preview-table-wrap"></div>
      </div>`;

    document.getElementById("upload-submit-btn").onclick = async () => {
      const inp = document.getElementById("file-upload-input");
      const st = document.getElementById("upload-status");
      if (!inp.files.length) { st.textContent = "Please select one or more files."; return; }
      const fd = new FormData();
      for (const f of inp.files) fd.append("files", f);
      st.textContent = "Uploading & profiling...";
      try {
        const res = await API.upload("/api/datasets/upload", fd);
        st.textContent = `Uploaded ${res.uploaded.length} file(s) successfully!`;
        await Views["data-sources"](root);
      } catch (e) {
        st.textContent = "Error: " + e.message;
      }
    };


    window.dropDatasetTable = async (tbl) => {
      if (!confirm(`Drop dataset table "${tbl}"? This removes it from the workspace.`)) return;
      try {
        await API.del(`/api/datasets/table/${encodeURIComponent(tbl)}`);
        await Views["data-sources"](root);
      } catch (e) {
        alert("Failed to drop table: " + e.message);
      }
    };

    const loadPreview = async () => {
      const sel = document.getElementById("preview-tbl-select");
      if (!sel || !sel.value) return;
      const q = document.getElementById("preview-search").value;
      const res = await API.get(`/api/datasets/table/${encodeURIComponent(sel.value)}/preview?limit=100&search=${encodeURIComponent(q)}`);
      document.getElementById("preview-table-wrap").innerHTML = renderDataTable(res.columns, res.rows);
    };

    if (data.tables.length) {
      document.getElementById("preview-go-btn").onclick = loadPreview;
      document.getElementById("preview-tbl-select").onchange = loadPreview;
      await loadPreview();
    }
  },

  async "data-quality"(root) {
    const data = await API.get("/api/datasets");
    if (!data.datasets.length) {
      root.innerHTML = `<div class="card empty-state">Upload a dataset first to inspect the Data Profiling Report.</div>`;
      return;
    }

    const relHtml = data.relationships.length
      ? data.relationships.map(r => `<div class="badge badge-info" style="margin:4px;">${esc(r.from_table)}.${esc(r.join_column)} ↔ ${esc(r.to_table)}.${esc(r.join_column)}</div>`).join("")
      : `<span style="color:var(--text-muted);font-size:12.5px;">No cross-table key relationships detected yet.</span>`;

    root.innerHTML = `
      <div class="card" style="margin-bottom:18px;">
        <div class="card-header"><span class="card-title">Detected Dataset Relationships</span></div>
        <div>${relHtml}</div>
      </div>
      ${data.datasets.map(ds => `
        <div class="card" style="margin-bottom:18px;">
          <div class="card-header">
            <div>
              <div class="card-title">${esc(ds.original_filename)} (${esc(ds.file_type.toUpperCase())})</div>
              <div class="card-sub">Records: ${ds.profiling.total_records} | Columns: ${ds.profiling.total_columns} | Missing: ${ds.profiling.missing_values} | Duplicates: ${ds.profiling.duplicate_records}</div>
            </div>
            <div class="badge ${ds.quality_score >= 85 ? "badge-success" : ds.quality_score >= 70 ? "badge-warning" : "badge-danger"}" style="font-size:13px;padding:6px 12px;">
              Quality Score: ${ds.quality_score}/100
            </div>
          </div>
          ${(ds.profiling.sheets || []).map(sh => `
            <div style="margin-top:14px;padding-top:14px;border-top:1px solid var(--border-color);">
              <h4 style="font-size:13.5px;margin-bottom:8px;">Sheet: ${esc(sh.sheet_name)} → Table <code>${esc(sh.table_name)}</code> (Null %: ${sh.null_percentage}%, Outliers: ${sh.outlier_count})</h4>
              ${sh.warnings.length ? `<div style="margin-bottom:10px;">${sh.warnings.map(w => `<div class="badge badge-warning" style="margin:2px;">⚠ ${esc(w)}</div>`).join("")}</div>` : ""}
              ${renderDataTable(["name", "original_name", "type", "null_count", "null_pct", "unique_count", "outlier_count", "is_primary_key"], sh.columns)}
            </div>
          `).join("")}
        </div>
      `).join("")}`;
  },

  async "kpi-dashboard"(root) {
    const params = new URLSearchParams();
    Object.entries(State.filters).forEach(([k, v]) => { if (v && v !== "All") params.set(k, v); });
    const data = await API.get(`/api/dashboard?${params.toString()}`);
    window._latestKpis = data.kpis || [];
    const opts = data.filter_options || {};

    if (!data.tables || !data.tables.length) {
      root.innerHTML = `<div class="card empty-state">Upload a dataset to generate your interactive KPI dashboard.</div>`;
      return;
    }

    const filterKeys = ["region", "category", "product", "status", "business_unit", "customer_segment"].filter(k => opts[k]);

    root.innerHTML = `
      <div class="filter-bar">
        <div class="filter-group"><label>Date From</label><input id="f-date-from" type="date" class="input" value="${esc(State.filters.date_from || opts.date_min || "")}" /></div>
        <div class="filter-group"><label>Date To</label><input id="f-date-to" type="date" class="input" value="${esc(State.filters.date_to || opts.date_max || "")}" /></div>
        ${filterKeys.map(k => `
          <div class="filter-group">
            <label>${esc(k.replace("_", " "))}</label>
            <select id="f-${k}" class="select">
              <option value="All">All</option>
              ${opts[k].map(v => `<option value="${esc(v)}" ${State.filters[k] === v ? "selected" : ""}>${esc(v)}</option>`).join("")}
            </select>
          </div>
        `).join("")}
        <button id="apply-filters-btn" class="btn btn-primary">Apply Filters</button>
        <button id="reset-filters-btn" class="btn">Reset</button>
        <button id="custom-kpi-btn" class="btn">+ Custom KPI</button>
      </div>

      <div class="grid grid-4" style="margin-bottom:18px;">
        ${data.kpis.map((k, idx) => `
          <div class="card kpi-card" onclick="showKpiDrilldown(${idx})">
            <div style="display:flex;justify-content:space-between;align-items:center;">
              <span class="kpi-label">${esc(k.name)}</span>
              <span style="font-size:11px;color:var(--text-muted);">${esc(k.category)}</span>
            </div>
            <div class="kpi-value">${fmtKpi(k)}</div>
            <div class="kpi-meta">
              <span>${k.pct_change !== null && k.pct_change !== undefined ? (k.pct_change >= 0 ? "▲ +" : "▼ ") + k.pct_change + "%" : esc(k.period_label)}</span>
              ${statusBadge(k.status)}
            </div>
          </div>
        `).join("")}
      </div>

      <div class="grid grid-2" style="margin-bottom:18px;">
        <div class="card"><div class="card-header"><span class="card-title">${esc(data.charts.time_series?.title || "Time Series")}</span></div><div id="dash-ts" class="chart-container"></div></div>
        <div class="card"><div class="card-header"><span class="card-title">${esc(data.charts.by_region?.title || "Regional Breakdown")}</span></div><div id="dash-reg" class="chart-container"></div></div>
        <div class="card"><div class="card-header"><span class="card-title">${esc(data.charts.by_category?.title || "Category Share")}</span></div><div id="dash-cat" class="chart-container"></div></div>
        <div class="card"><div class="card-header"><span class="card-title">${esc(data.charts.by_product?.title || "Product Performance")}</span></div><div id="dash-prod" class="chart-container"></div></div>
      </div>

      ${data.charts.heatmap ? `<div class="card" style="margin-bottom:18px;"><div class="card-header"><span class="card-title">${esc(data.charts.heatmap.title)}</span></div><div id="dash-heat"></div></div>` : ""}

      <div class="card">
        <div class="card-header"><span class="card-title">Filtered Dataset Records (${data.total_filtered_rows} rows)</span></div>
        ${renderDataTable(data.columns, data.preview_rows)}
      </div>`;

    document.getElementById("apply-filters-btn").onclick = () => {
      State.filters = {
        date_from: document.getElementById("f-date-from").value,
        date_to: document.getElementById("f-date-to").value,
      };
      filterKeys.forEach(k => { State.filters[k] = document.getElementById(`f-${k}`).value; });
      Views["kpi-dashboard"](root);
    };
    document.getElementById("reset-filters-btn").onclick = () => {
      State.filters = {};
      Views["kpi-dashboard"](root);
    };
    document.getElementById("custom-kpi-btn").onclick = () => {
      openModal("Create Custom KPI", `
        <div style="display:flex;flex-direction:column;gap:12px;">
          <div><label>KPI Name</label><input id="ck-name" class="input" placeholder="e.g. Revenue per Unit" /></div>
          <div><label>Business Definition</label><input id="ck-def" class="input" placeholder="Total revenue divided by total units sold" /></div>
          <div><label>Target Table</label><select id="ck-tbl" class="select">${data.tables.map(t => `<option value="${esc(t)}">${esc(t)}</option>`).join("")}</select></div>
          <div><label>SQL Aggregation Formula</label><input id="ck-formula" class="input" placeholder="SUM(revenue) / SUM(quantity)" /></div>
          <div><label>Unit</label><select id="ck-unit" class="select"><option value="number">Number</option><option value="currency">Currency ($)</option><option value="percent">Percent (%)</option></select></div>
          <button id="ck-save-btn" class="btn btn-primary">Validate & Save KPI</button>
          <div id="ck-err" style="color:var(--danger);font-size:12px;"></div>
        </div>
      `);
      document.getElementById("ck-save-btn").onclick = async () => {
        try {
          await API.post("/api/kpis/custom", {
            name: document.getElementById("ck-name").value,
            definition: document.getElementById("ck-def").value,
            table_name: document.getElementById("ck-tbl").value,
            formula_expression: document.getElementById("ck-formula").value,
            unit: document.getElementById("ck-unit").value,
          });
          closeModal();
          Views["kpi-dashboard"](root);
        } catch (e) { document.getElementById("ck-err").textContent = e.message; }
      };
    };

    if (data.charts.time_series) Charts.renderLineChart(document.getElementById("dash-ts"), data.charts.time_series.labels, data.charts.time_series.values);
    if (data.charts.by_region) Charts.renderBarChart(document.getElementById("dash-reg"), data.charts.by_region.labels, data.charts.by_region.values);
    if (data.charts.by_category) Charts.renderDonutChart(document.getElementById("dash-cat"), data.charts.by_category.labels, data.charts.by_category.values);
    if (data.charts.by_product) Charts.renderBarChart(document.getElementById("dash-prod"), data.charts.by_product.labels, data.charts.by_product.values);
    if (data.charts.heatmap) Charts.renderHeatmap(document.getElementById("dash-heat"), data.charts.heatmap.rows, data.charts.heatmap.cols, data.charts.heatmap.matrix);
  },

  async "ai-analyst"(root) {
    const prompts = [
      "Why did revenue decline this month?",
      "Which region is underperforming?",
      "Which products contribute the highest revenue?",
      "What caused the increase in operational backlog?",
      "Which customers are at risk of churn?",
      "What is likely to happen next month?",
      "What actions should management take?",
    ];

    root.innerHTML = `
      <div class="chat-box">
        <div style="display:flex;gap:6px;flex-wrap:wrap;">
          ${prompts.map(p => `<button class="btn btn-sm" onclick="askAnalystPrompt('${esc(p)}')">${esc(p)}</button>`).join("")}
        </div>
        <div id="chat-messages" class="chat-messages card">
          ${State.chatHistory.length ? "" : `<div class="empty-state">Ask any analytical question about your uploaded datasets. Every answer is grounded in executed SQL and statistical verification.</div>`}
        </div>
        <div style="display:flex;gap:10px;">
          <input id="chat-input" class="input" placeholder="Ask your AI Business Analyst (e.g., Why did revenue decline this month?)..." />
          <button id="chat-send-btn" class="btn btn-primary">Analyze</button>
        </div>
      </div>`;

    const msgBox = document.getElementById("chat-messages");
    const renderMsgs = () => {
      if (!State.chatHistory.length) return;
      msgBox.innerHTML = State.chatHistory.map((m, idx) => {
        if (m.role === "user") return `<div class="msg msg-user">${esc(m.text)}</div>`;
        return `<div class="msg msg-ai">
          <div class="ai-formatted" style="font-size:13.5px;margin-bottom:10px;line-height:1.6;">${renderMarkdown(m.data.answer)}</div>
          ${m.data.sql ? `<details><summary style="cursor:pointer;font-size:12px;color:var(--accent);">Inspect Generated SQL & Logic</summary><div class="sql-code">${esc(m.data.sql)}</div><div style="font-size:12px;color:var(--text-secondary);">${esc(m.data.sql_explanation || "")}</div></details>` : ""}
          ${m.data.chart ? `<div id="chat-chart-${idx}" class="chart-container" style="margin-top:12px;"></div>` : ""}
          ${m.data.table?.rows?.length ? `<div style="margin-top:12px;">${renderDataTable(m.data.table.columns, m.data.table.rows)}</div>` : ""}
        </div>`;
      }).join("");
      State.chatHistory.forEach((m, idx) => {
        if (m.role === "ai" && m.data.chart) {
          const el = document.getElementById(`chat-chart-${idx}`);
          if (m.data.chart.type === "line") Charts.renderLineChart(el, m.data.chart.labels, m.data.chart.values);
          else Charts.renderBarChart(el, m.data.chart.labels, m.data.chart.values);
        }
      });
      msgBox.scrollTop = msgBox.scrollHeight;
    };
    renderMsgs();

    window.askAnalystPrompt = async (q) => {
      document.getElementById("chat-input").value = q;
      document.getElementById("chat-send-btn").click();
    };

    const send = async () => {
      const inp = document.getElementById("chat-input");
      const q = inp.value.trim();
      if (!q) return;
      inp.value = "";
      State.chatHistory.push({ role: "user", text: q });
      renderMsgs();
      const res = await API.post("/api/analyst/chat", { question: q });
      State.chatHistory.push({ role: "ai", data: res });
      renderMsgs();
    };
    document.getElementById("chat-send-btn").onclick = send;
    document.getElementById("chat-input").onkeydown = e => { if (e.key === "Enter") send(); };
  },

  async "sql-workspace"(root) {
    const [dsRes, histRes] = await Promise.all([API.get("/api/datasets"), API.get("/api/sql/history")]);
    const firstTbl = dsRes.tables[0]?.table_name || "sales_data";
    const defaultSql = State.lastSql || `SELECT * FROM ${firstTbl} LIMIT 25`;

    root.innerHTML = `
      <div class="grid grid-2" style="margin-bottom:18px;">
        <div class="card">
          <div class="card-header"><span class="card-title">Natural Language → SQL Generator</span></div>
          <div style="display:flex;gap:8px;margin-bottom:10px;">
            <input id="nl-sql-input" class="input" placeholder="e.g., Monthly revenue and profit by region..." />
            <button id="nl-sql-btn" class="btn btn-primary">Generate SQL</button>
          </div>
          <div id="sql-explain-box" style="font-size:12.5px;color:var(--text-secondary);min-height:24px;"></div>
        </div>
        <div class="card">
          <div class="card-header"><span class="card-title">Available Tables & Keys</span></div>
          <div style="max-height:110px;overflow-y:auto;font-size:12px;">
            ${dsRes.tables.map(t => `<div style="margin-bottom:4px;"><code>${esc(t.table_name)}</code> (${t.row_count} rows): ${t.columns.map(c => esc(c.name)).join(", ")}</div>`).join("") || "No tables uploaded"}
          </div>
        </div>
      </div>

      <div class="card" style="margin-bottom:18px;">
        <div class="card-header">
          <span class="card-title">Read-Only SQL Query Editor</span>
          <div style="display:flex;gap:8px;">
            <button id="sql-explain-btn" class="btn btn-sm">Explain Logic</button>
            <button id="sql-save-btn" class="btn btn-sm">Save Query</button>
            <button id="sql-run-btn" class="btn btn-primary btn-sm">▶ Run Query</button>
          </div>
        </div>
        <textarea id="sql-editor" class="textarea">${esc(defaultSql)}</textarea>
        <div id="sql-meta" style="margin-top:8px;font-size:12px;color:var(--text-secondary);"></div>
        <div id="sql-results" style="margin-top:12px;"></div>
      </div>

      <div class="grid grid-2">
        <div class="card">
          <div class="card-header"><span class="card-title">Saved Queries</span></div>
          <div style="display:flex;flex-direction:column;gap:8px;">
            ${histRes.saved_queries.map(sq => `<div style="padding:8px;border:1px solid var(--border-color);border-radius:8px;cursor:pointer;" onclick="document.getElementById('sql-editor').value=this.dataset.sql" data-sql="${esc(sq.sql_text)}"><strong>${esc(sq.title)}</strong><div style="font-size:11px;color:var(--text-muted);">${esc(sq.sql_text)}</div></div>`).join("") || `<div class="empty-state">No saved queries</div>`}
          </div>
        </div>
        <div class="card">
          <div class="card-header"><span class="card-title">Recent Execution History</span></div>
          ${renderDataTable(["status", "execution_ms", "row_count", "sql_text"], histRes.history.slice(0, 10))}
        </div>
      </div>`;

    document.getElementById("nl-sql-btn").onclick = async () => {
      const q = document.getElementById("nl-sql-input").value.trim();
      if (!q) return;
      const res = await API.post("/api/sql/nl-to-sql", { question: q });
      if (res.ok) {
        document.getElementById("sql-editor").value = res.sql;
        document.getElementById("sql-explain-box").textContent = res.explanation;
      }
    };

    document.getElementById("sql-explain-btn").onclick = async () => {
      const res = await API.post("/api/sql/explain", { sql: document.getElementById("sql-editor").value });
      document.getElementById("sql-explain-box").textContent = res.explanation;
    };

    document.getElementById("sql-run-btn").onclick = async () => {
      const sql = document.getElementById("sql-editor").value;
      State.lastSql = sql;
      const res = await API.post("/api/sql/execute", { sql });
      const meta = document.getElementById("sql-meta");
      const out = document.getElementById("sql-results");
      if (!res.ok) {
        meta.innerHTML = `<span class="badge badge-danger">Blocked / Error</span> ${esc(res.error)}`;
        out.innerHTML = "";
      } else {
        meta.innerHTML = `<span class="badge badge-success">Success</span> ${res.row_count} rows returned in ${res.execution_ms} ms`;
        out.innerHTML = renderDataTable(res.columns, res.rows);
      }
    };

    document.getElementById("sql-save-btn").onclick = async () => {
      const title = prompt("Query title:");
      if (!title) return;
      await API.post("/api/sql/save", { title, sql_text: document.getElementById("sql-editor").value });
      Views["sql-workspace"](root);
    };
  },

  async "trends-anomalies"(root) {
    const data = await API.get("/api/analytics/trends-anomalies");
    if (data.limitation) {
      root.innerHTML = `<div class="card empty-state">${esc(data.limitation)}</div>`;
      return;
    }
    root.innerHTML = `
      <div class="card" style="margin-bottom:18px;">
        <div class="card-header">
          <div><div class="card-title">Detected Anomalies (${data.anomalies.length})</div><div class="card-sub">Thresholds: Z-score ≥ ${data.thresholds.z_score}, IQR × ${data.thresholds.iqr_multiplier} (Seasonal-adjusted)</div></div>
        </div>
        ${data.anomalies.length ? renderDataTable(["severity", "metric", "period", "actual_value", "expected_baseline", "deviation_pct", "methods", "supporting_evidence"], data.anomalies) : `<div class="empty-state">No statistical anomalies detected beyond configured thresholds.</div>`}
      </div>

      ${data.seasonality.length ? `<div class="card" style="margin-bottom:18px;"><div class="card-header"><span class="card-title">Seasonality Patterns</span></div>${renderDataTable(["metric", "peak_month", "trough_month", "seasonal_amplitude_pct", "note"], data.seasonality)}</div>` : ""}

      <div class="card">
        <div class="card-header"><span class="card-title">Observed Trends (MoM / QoQ / YoY)</span></div>
        ${renderDataTable(["granularity", "metric", "period", "current_value", "previous_value", "pct_change", "direction", "business_interpretation"], data.trends)}
      </div>`;
  },

  async "root-cause"(root) {
    const data = await API.get("/api/analytics/root-cause");
    if (!data.ok) {
      root.innerHTML = `<div class="card empty-state">${esc(data.error)}</div>`;
      return;
    }
    root.innerHTML = `
      <div class="grid grid-4" style="margin-bottom:18px;">
        <div class="card"><div class="kpi-label">Target Metric</div><div class="kpi-value" style="font-size:20px;">${esc(data.metric)}</div><div class="kpi-meta"><span>${esc(data.table_name)}</span></div></div>
        <div class="card"><div class="kpi-label">Previous (${esc(data.previous_period)})</div><div class="kpi-value">${Number(data.previous_total).toLocaleString()}</div></div>
        <div class="card"><div class="kpi-label">Current (${esc(data.current_period)})</div><div class="kpi-value">${Number(data.current_total).toLocaleString()}</div></div>
        <div class="card"><div class="kpi-label">Period Variance</div><div class="kpi-value" style="color:${data.total_delta < 0 ? "var(--danger)" : "var(--success)"};">${data.pct_delta >= 0 ? "+" : ""}${data.pct_delta}%</div></div>
      </div>

      <div class="grid grid-2" style="margin-bottom:18px;">
        <div class="card">
          <div class="card-header"><span class="card-title">Directly Observed Contributors</span></div>
          <ul style="padding-left:18px;font-size:13px;display:flex;flex-direction:column;gap:8px;">
            ${data.observed_contributors.map(c => `<li>${esc(c.statement)}</li>`).join("")}
          </ul>
          ${data.volume_aov_decomposition ? `
            <div style="margin-top:14px;padding:12px;border-radius:8px;background:var(--bg-card-alt);font-size:12.5px;">
              <strong>Volume vs. Average Value Decomposition:</strong><br/>
              Volume Effect: <b>${data.volume_aov_decomposition.volume_effect}</b> (${data.volume_aov_decomposition.volume_share_pct}%) |
              Avg Value Effect: <b>${data.volume_aov_decomposition.avg_value_effect}</b> (${data.volume_aov_decomposition.avg_value_share_pct}%)
            </div>` : ""}
        </div>
        <div class="card">
          <div class="card-header"><span class="card-title">Top Dimension Variance Chart</span></div>
          <div id="rca-chart" class="chart-container"></div>
        </div>
      </div>

      <div class="grid grid-2">
        <div class="card">
          <div class="card-header"><span class="card-title">Statistical Associations (Non-Causal)</span></div>
          ${data.statistical_associations.length ? renderDataTable(["variable", "pearson_r", "p_value", "direction", "note"], data.statistical_associations) : `<div class="empty-state">No strong linear associations (|r| ≥ 0.25) found.</div>`}
        </div>
        <div class="card">
          <div class="card-header"><span class="card-title">Hypotheses Requiring Validation</span></div>
          <ul style="padding-left:18px;font-size:13px;display:flex;flex-direction:column;gap:8px;">
            ${data.hypotheses_to_validate.map(h => `<li>${esc(h)}</li>`).join("")}
          </ul>
        </div>
      </div>`;

    if (data.dimension_breakdowns.length) {
      const segs = data.dimension_breakdowns[0].segments;
      Charts.renderBarChart(document.getElementById("rca-chart"), segs.map(s => s.segment), segs.map(s => s.delta));
    }
  },

  async forecasting(root) {
    const data = await API.get("/api/analytics/forecast?horizon=3");
    if (!data.ok) {
      root.innerHTML = `<div class="card empty-state">${esc(data.error)}</div>`;
      return;
    }
    const nm = data.next_month_summary;
    const nq = data.next_quarter_summary;

    root.innerHTML = `
      <div class="grid grid-4" style="margin-bottom:18px;">
        <div class="card"><div class="kpi-label">Selected Model</div><div class="kpi-value" style="font-size:16px;">${esc(data.selected_model)}</div><div class="kpi-meta"><span>${esc(data.training_period)}</span></div></div>
        <div class="card"><div class="kpi-label">Next Month (${esc(nm.period)})</div><div class="kpi-value">${Number(nm.expected).toLocaleString()}</div><div class="kpi-meta"><span>Range: ${Number(nm.worst_case).toLocaleString()} – ${Number(nm.best_case).toLocaleString()}</span></div></div>
        <div class="card"><div class="kpi-label">Next Quarter Expected</div><div class="kpi-value">${Number(nq.expected).toLocaleString()}</div><div class="kpi-meta"><span>Worst: ${Number(nq.worst_case).toLocaleString()} | Best: ${Number(nq.best_case).toLocaleString()}</span></div></div>
        <div class="card"><div class="kpi-label">Backtest MAPE</div><div class="kpi-value">${data.model_comparison[0].mape}%</div><div class="kpi-meta"><span>RMSE: ${data.model_comparison[0].rmse}</span></div></div>
      </div>

      <div class="card" style="margin-bottom:18px;">
        <div class="card-header"><span class="card-title">Historical vs. Forecast (${esc(data.metric)})</span></div>
        <div id="fc-chart" class="chart-container"></div>
      </div>

      <div class="grid grid-2">
        <div class="card">
          <div class="card-header"><span class="card-title">Scenario Forecast Table</span></div>
          ${renderDataTable(["period", "worst_case", "expected", "best_case", "confidence_interval"], data.forecast)}
        </div>
        <div class="card">
          <div class="card-header"><span class="card-title">Model Backtesting Comparison</span></div>
          ${renderDataTable(["model", "mae", "rmse", "mape"], data.model_comparison)}
        </div>
      </div>`;

    Charts.renderForecastChart(document.getElementById("fc-chart"), data.historical, data.forecast);
  },

  async recommendations(root) {
    const data = await API.get("/api/recommendations");
    root.innerHTML = `
      <div class="card" style="margin-bottom:18px;">
        <div class="card-header"><span class="card-title">AI Business Recommendations (${data.recommendations.length})</span></div>
        <div class="grid grid-2">
          ${data.recommendations.map((r, i) => `
            <div style="padding:14px;border:1px solid var(--border-color);border-radius:10px;">
              <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:6px;">
                <strong style="font-size:14px;">${esc(r.title)}</strong>
                ${statusBadge(r.priority)}
              </div>
              <p style="font-size:12.5px;color:var(--text-secondary);margin-bottom:6px;"><b>Problem:</b> ${esc(r.problem)}</p>
              <p style="font-size:12.5px;color:var(--text-secondary);margin-bottom:6px;"><b>Evidence:</b> ${esc(r.evidence)}</p>
              <p style="font-size:12.5px;margin-bottom:8px;"><b>Action:</b> ${esc(r.recommended_action)} (Owner: ${esc(r.owner)})</p>
              <button class="btn btn-primary btn-sm" onclick="acceptRecommendation(${i})">Accept to Action Tracker</button>
            </div>
          `).join("") || `<div class="empty-state">No recommendations at this time.</div>`}
        </div>
      </div>

      <div class="card">
        <div class="card-header"><span class="card-title">Management Action Tracker (${data.actions.length})</span></div>
        ${data.actions.length ? `<div class="table-wrap"><table>
          <thead><tr><th>Title</th><th>Priority</th><th>Owner</th><th>Deadline</th><th>Status</th><th>Outcome Notes</th><th>Update</th></tr></thead>
          <tbody>
            ${data.actions.map(a => `
              <tr>
                <td><strong>${esc(a.title)}</strong></td>
                <td>${statusBadge(a.priority)}</td>
                <td><input id="act-owner-${a.id}" class="input" style="width:130px;" value="${esc(a.owner)}" /></td>
                <td><input id="act-dl-${a.id}" type="date" class="input" style="width:135px;" value="${esc(a.deadline || "")}" /></td>
                <td>
                  <select id="act-st-${a.id}" class="select" style="width:125px;">
                    ${["Proposed", "Accepted", "In Progress", "Completed", "Deferred"].map(s => `<option ${a.status === s ? "selected" : ""}>${s}</option>`).join("")}
                  </select>
                </td>
                <td><input id="act-notes-${a.id}" class="input" style="width:170px;" value="${esc(a.outcome_notes || "")}" /></td>
                <td><button class="btn btn-sm btn-primary" onclick="saveActionRow(${a.id})">Save</button></td>
              </tr>
            `).join("")}
          </tbody>
        </table></div>` : `<div class="empty-state">Accept a recommendation above to start tracking execution.</div>`}
      </div>`;

    window._latestRecs = data.recommendations;
    window.acceptRecommendation = async (idx) => {
      const r = window._latestRecs[idx];
      await API.post("/api/actions", { ...r, status: "Accepted" });
      Views.recommendations(root);
    };
    window.saveActionRow = async (id) => {
      await API.patch(`/api/actions/${id}`, {
        owner: document.getElementById(`act-owner-${id}`).value,
        deadline: document.getElementById(`act-dl-${id}`).value || null,
        status: document.getElementById(`act-st-${id}`).value,
        outcome_notes: document.getElementById(`act-notes-${id}`).value,
      });
      Views.recommendations(root);
    };
  },

  async reports(root) {
    const meta = await API.get("/api/reports/types");
    root.innerHTML = `
      <div class="card" style="max-width:680px;">
        <div class="card-header"><span class="card-title">Generate Downloadable Business Report</span></div>
        <div style="display:flex;flex-direction:column;gap:14px;">
          <div>
            <label style="font-size:12px;color:var(--text-secondary);">Report Type</label>
            <select id="rep-type" class="select">
              ${meta.report_types.map(rt => `<option value="${esc(rt)}">${esc(rt)}</option>`).join("")}
            </select>
          </div>
          <div>
            <label style="font-size:12px;color:var(--text-secondary);">Export Format</label>
            <select id="rep-fmt" class="select">
              <option value="pdf">PDF Document (.pdf)</option>
              <option value="xlsx">Microsoft Excel (.xlsx)</option>
              <option value="pptx">PowerPoint Presentation (.pptx)</option>
              <option value="csv">CSV Summary (.csv)</option>
            </select>
          </div>
          <button id="rep-gen-btn" class="btn btn-primary">Generate & Download Report</button>
          <div id="rep-result" style="font-size:13px;"></div>
        </div>
      </div>`;

    document.getElementById("rep-gen-btn").onclick = async () => {
      const out = document.getElementById("rep-result");
      out.textContent = "Generating report with charts and verified metrics...";
      try {
        const res = await API.post("/api/reports/generate", {
          report_type: document.getElementById("rep-type").value,
          export_format: document.getElementById("rep-fmt").value,
        });
        out.innerHTML = `<span class="badge badge-success">Ready</span> <a href="${esc(res.download_url)}" target="_blank" style="color:var(--accent);font-weight:600;margin-left:8px;">Download ${esc(res.filename)}</a>`;
      } catch (e) { out.textContent = "Error: " + e.message; }
    };
  },

  async settings(root) {
    const data = await API.get("/api/settings");
    const st = data.settings || {};
    root.innerHTML = `
      <div class="grid grid-2">
        <div class="card">
          <div class="card-header"><span class="card-title">Anomaly Detection & Display Settings</span></div>
          <div style="display:flex;flex-direction:column;gap:12px;">
            <div><label>Z-Score Alert Threshold</label><input id="set-z" type="number" step="0.1" class="input" value="${st.z_score_threshold || 2.5}" /></div>
            <div><label>IQR Multiplier</label><input id="set-iqr" type="number" step="0.1" class="input" value="${st.iqr_multiplier || 1.5}" /></div>
            <button id="set-save-btn" class="btn btn-primary">Save Settings</button>
            <div id="set-msg" style="font-size:12px;color:var(--success);"></div>
          </div>
        </div>
        <div class="card">
          <div class="card-header"><span class="card-title">Security & Audit Log</span></div>
          ${renderDataTable(["created_at", "action", "details"], data.audit_logs || [])}
        </div>
      </div>`;

    document.getElementById("set-save-btn").onclick = async () => {
      await API.patch("/api/settings", {
        z_score_threshold: parseFloat(document.getElementById("set-z").value),
        iqr_multiplier: parseFloat(document.getElementById("set-iqr").value),
      });
      document.getElementById("set-msg").textContent = "Settings saved.";
    };
  },
};

window.showKpiDrilldown = (idx) => {
  const k = (window._latestKpis || [])[idx];
  if (!k) return;
  openModal(`KPI Drill-Down: ${k.name}`, `
    <div style="display:flex;flex-direction:column;gap:10px;font-size:13.5px;">
      <div><b>Category:</b> ${esc(k.category)} ${statusBadge(k.status)}</div>
      <div><b>Actual Value:</b> ${fmtKpi(k)}</div>
      <div><b>Previous Period:</b> ${k.previous_value ?? "N/A"} (${k.pct_change !== null && k.pct_change !== undefined ? k.pct_change + "%" : "—"})</div>
      <div><b>Business Definition:</b> ${esc(k.definition)}</div>
      <div><b>Calculation Formula:</b> <code>${esc(k.formula)}</code></div>
      <div><b>Source Traceability:</b> Table <code>${esc(k.source_table)}</code> | Columns: <code>${esc((k.source_columns || []).join(", ") || "All")}</code></div>
    </div>
  `);
};

// Bootstrap
document.addEventListener("DOMContentLoaded", async () => {
  document.querySelectorAll(".nav-item").forEach(btn => {
    btn.onclick = () => navigate(btn.dataset.view);
  });
  document.getElementById("modal-close-btn").onclick = closeModal;
  document.getElementById("quick-upload-btn").onclick = () => navigate("data-sources");
  document.getElementById("mobile-menu-btn").onclick = () => document.getElementById("sidebar").classList.toggle("open");

  const themeBtn = document.getElementById("theme-toggle-btn");
  themeBtn.onclick = () => {
    document.body.classList.toggle("light-theme");
    themeBtn.textContent = document.body.classList.contains("light-theme") ? "🌙 Dark" : "☀️ Light";
  };

  const authOverlay = document.getElementById("auth-overlay");
  const completeAuth = async () => {
    try {
      const me = await API.get("/api/auth/me");
      State.user = me;
      document.getElementById("user-badge").textContent = me.username;
      authOverlay.style.display = "none";
      navigate("overview");
    } catch {
      authOverlay.style.display = "flex";
    }
  };

  document.getElementById("auth-login-btn").onclick = async () => {
    const errEl = document.getElementById("auth-error");
    errEl.style.display = "none";
    try {
      const res = await API.post("/api/auth/login", {
        username: document.getElementById("auth-username").value,
        password: document.getElementById("auth-password").value,
      });
      API.setToken(res.token);
      await completeAuth();
    } catch (e) {
      errEl.textContent = e.message;
      errEl.style.display = "block";
    }
  };

  document.getElementById("auth-register-btn").onclick = async () => {
    const errEl = document.getElementById("auth-error");
    errEl.style.display = "none";
    try {
      const res = await API.post("/api/auth/register", {
        username: document.getElementById("auth-username").value,
        password: document.getElementById("auth-password").value,
      });
      API.setToken(res.token);
      await completeAuth();
    } catch (e) {
      errEl.textContent = e.message;
      errEl.style.display = "block";
    }
  };

  document.getElementById("logout-btn").onclick = () => {
    API.setToken("");
    authOverlay.style.display = "flex";
  };

  if (API.token) await completeAuth();
});


// Mobile Bottom Nav & PWA Registration
document.addEventListener("DOMContentLoaded", () => {
  document.querySelectorAll(".mb-nav-item[data-view]").forEach(btn => {
    btn.onclick = () => {
      document.querySelectorAll(".mb-nav-item").forEach(b => b.classList.remove("active"));
      btn.classList.add("active");
      navigate(btn.dataset.view);
    };
  });
  const moreBtn = document.getElementById("mb-more-btn");
  if (moreBtn) {
    moreBtn.onclick = () => document.getElementById("sidebar").classList.toggle("open");
  }

  if ("serviceWorker" in navigator) {
    navigator.serviceWorker.register("/static/sw.js").catch(() => {});
  }

  let deferredPrompt = null;
  const installBtn = document.getElementById("install-pwa-btn");
  window.addEventListener("beforeinstallprompt", (e) => {
    e.preventDefault();
    deferredPrompt = e;
    if (installBtn) installBtn.style.display = "inline-flex";
  });
  if (installBtn) {
    installBtn.onclick = async () => {
      if (!deferredPrompt) return;
      deferredPrompt.prompt();
      await deferredPrompt.userChoice;
      deferredPrompt = null;
      installBtn.style.display = "none";
    };
  }
});
