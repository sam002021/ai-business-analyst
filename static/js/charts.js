const Charts = {
  palette: ["#3b82f6", "#06b6d4", "#10b981", "#f59e0b", "#8b5cf6", "#ec4899", "#ef4444", "#14b8a6"],

  fmtNum(v) {
    if (v === null || v === undefined || Number.isNaN(v)) return "0";
    const abs = Math.abs(v);
    if (abs >= 1e6) return (v / 1e6).toFixed(2) + "M";
    if (abs >= 1e3) return (v / 1e3).toFixed(1) + "K";
    return Number(v).toLocaleString(undefined, { maximumFractionDigits: 2 });
  },

  esc(s) {
    return String(s).replace(/[&<>"']/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
  },

  renderLineChart(el, labels, values, opts = {}) {
    if (!el || !labels || !labels.length) {
      if (el) el.innerHTML = `<div class="empty-state">No time-series data available</div>`;
      return;
    }
    const w = 640, h = 240, padL = 54, padR = 18, padT = 18, padB = 36;
    const minV = Math.min(...values, 0);
    const maxV = Math.max(...values, 1);
    const span = maxV - minV || 1;
    const xStep = labels.length > 1 ? (w - padL - padR) / (labels.length - 1) : 0;

    const pts = values.map((v, i) => {
      const x = padL + i * xStep;
      const y = h - padB - ((v - minV) / span) * (h - padT - padB);
      return { x, y, v, label: labels[i] };
    });

    const pathD = pts.map((p, i) => `${i === 0 ? "M" : "L"}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");
    const areaD = pathD + ` L${pts[pts.length - 1].x.toFixed(1)},${h - padB} L${pts[0].x.toFixed(1)},${h - padB} Z`;

    const gridLines = [0, 0.25, 0.5, 0.75, 1].map(t => {
      const y = h - padB - t * (h - padT - padB);
      const val = minV + t * span;
      return `<line x1="${padL}" y1="${y}" x2="${w - padR}" y2="${y}" stroke="var(--border-color)" stroke-dasharray="3,3"/>
              <text x="${padL - 8}" y="${y + 4}" text-anchor="end" font-size="10" fill="var(--text-muted)">${this.fmtNum(val)}</text>`;
    }).join("");

    const labelStep = Math.max(1, Math.ceil(labels.length / 7));
    const xLabels = pts.filter((_, i) => i % labelStep === 0 || i === pts.length - 1).map(p =>
      `<text x="${p.x}" y="${h - 12}" text-anchor="middle" font-size="10" fill="var(--text-muted)">${this.esc(p.label)}</text>`
    ).join("");

    const dots = pts.map(p =>
      `<circle cx="${p.x}" cy="${p.y}" r="3.8" fill="#3b82f6" stroke="#fff" stroke-width="1.2">
         <title>${this.esc(p.label)}: ${this.fmtNum(p.v)}</title>
       </circle>`
    ).join("");

    el.innerHTML = `<svg viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;display:block;">
      ${gridLines}
      <path d="${areaD}" fill="rgba(59,130,246,0.14)" />
      <path d="${pathD}" fill="none" stroke="#3b82f6" stroke-width="2.5" stroke-linejoin="round" />
      ${dots}
      ${xLabels}
    </svg>`;
  },

  renderBarChart(el, labels, values, opts = {}) {
    if (!el || !labels || !labels.length) {
      if (el) el.innerHTML = `<div class="empty-state">No categorical data available</div>`;
      return;
    }
    const w = 640, h = 240, padL = 54, padR = 16, padT = 18, padB = 42;
    const minV = Math.min(...values, 0);
    const maxV = Math.max(...values, 0);
    const span = (maxV - minV) || 1;
    const zeroY = h - padB - ((0 - minV) / span) * (h - padT - padB);
    const slotW = (w - padL - padR) / labels.length;
    const barW = Math.min(44, slotW * 0.64);

    const bars = values.map((v, i) => {
      const x = padL + i * slotW + (slotW - barW) / 2;
      const valY = h - padB - ((v - minV) / span) * (h - padT - padB);
      const y = Math.min(zeroY, valY);
      const bh = Math.max(2, Math.abs(zeroY - valY));
      const color = v < 0 ? "#ef4444" : (opts.color || this.palette[i % this.palette.length]);
      const shortLbl = String(labels[i]).length > 12 ? String(labels[i]).slice(0, 11) + "…" : String(labels[i]);
      return `<rect x="${x}" y="${y}" width="${barW}" height="${bh}" rx="4" fill="${color}">
                <title>${this.esc(labels[i])}: ${this.fmtNum(v)}</title>
              </rect>
              <text x="${x + barW / 2}" y="${h - 14}" text-anchor="middle" font-size="10" fill="var(--text-muted)">${this.esc(shortLbl)}</text>`;
    }).join("");

    el.innerHTML = `<svg viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;display:block;">
      <line x1="${padL}" y1="${zeroY}" x2="${w - padR}" y2="${zeroY}" stroke="var(--border-color)" />
      <text x="${padL - 8}" y="${padT + 8}" text-anchor="end" font-size="10" fill="var(--text-muted)">${this.fmtNum(maxV)}</text>
      <text x="${padL - 8}" y="${zeroY + 4}" text-anchor="end" font-size="10" fill="var(--text-muted)">0</text>
      ${bars}
    </svg>`;
  },

  renderDonutChart(el, labels, values) {
    if (!el || !labels || !labels.length) {
      if (el) el.innerHTML = `<div class="empty-state">No breakdown data available</div>`;
      return;
    }
    const total = values.reduce((a, b) => a + Math.max(0, b), 0) || 1;
    let cum = 0;
    const r = 74, cx = 105, cy = 110, strokeW = 28;
    const circ = 2 * Math.PI * r;

    const slices = values.map((v, i) => {
      const frac = Math.max(0, v) / total;
      const dash = frac * circ;
      const offset = -cum * circ;
      cum += frac;
      const color = this.palette[i % this.palette.length];
      return `<circle cx="${cx}" cy="${cy}" r="${r}" fill="none" stroke="${color}" stroke-width="${strokeW}"
                stroke-dasharray="${dash.toFixed(2)} ${circ.toFixed(2)}" stroke-dashoffset="${offset.toFixed(2)}"
                transform="rotate(-90 ${cx} ${cy})">
                <title>${this.esc(labels[i])}: ${this.fmtNum(v)} (${(frac * 100).toFixed(1)}%)</title>
              </circle>`;
    }).join("");

    const legend = labels.map((l, i) => {
      const pct = ((Math.max(0, values[i]) / total) * 100).toFixed(1);
      return `<div style="display:flex;align-items:center;gap:8px;font-size:12px;margin-bottom:6px;">
        <span style="width:10px;height:10px;border-radius:3px;background:${this.palette[i % this.palette.length]};flex-shrink:0;"></span>
        <span style="flex:1;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;">${this.esc(l)}</span>
        <span style="font-weight:600;">${pct}%</span>
      </div>`;
    }).join("");

    el.innerHTML = `<div style="display:flex;align-items:center;gap:16px;flex-wrap:wrap;">
      <svg viewBox="0 0 210 220" style="width:190px;height:200px;flex-shrink:0;">
        ${slices}
        <text x="${cx}" y="${cy + 4}" text-anchor="middle" font-size="13" font-weight="700" fill="var(--text-primary)">${this.fmtNum(total)}</text>
      </svg>
      <div style="flex:1;min-width:140px;">${legend}</div>
    </div>`;
  },

  renderHeatmap(el, rows, cols, matrix) {
    if (!el || !rows || !rows.length || !cols || !cols.length) {
      if (el) el.innerHTML = `<div class="empty-state">No matrix data available</div>`;
      return;
    }
    const flat = matrix.flat();
    const maxV = Math.max(...flat, 1);
    let html = `<div class="table-wrap"><table><thead><tr><th></th>${cols.map(c => `<th>${this.esc(c)}</th>`).join("")}</tr></thead><tbody>`;
    rows.forEach((r, ri) => {
      html += `<tr><td style="font-weight:600;">${this.esc(r)}</td>`;
      cols.forEach((_, ci) => {
        const val = matrix[ri][ci] || 0;
        const alpha = Math.min(0.85, Math.max(0.08, (val / maxV) * 0.82));
        html += `<td style="background:rgba(59,130,246,${alpha.toFixed(2)});font-weight:600;">${this.fmtNum(val)}</td>`;
      });
      html += `</tr>`;
    });
    html += `</tbody></table></div>`;
    el.innerHTML = html;
  },

  renderForecastChart(el, historical, forecast) {
    if (!el || !historical || !historical.length) return;
    const allLabels = [...historical.map(h => h.period), ...forecast.map(f => f.period)];
    const allVals = [
      ...historical.map(h => h.value),
      ...forecast.map(f => f.best_case),
      ...forecast.map(f => f.worst_case),
    ];
    const w = 720, h = 260, padL = 58, padR = 20, padT = 20, padB = 36;
    const minV = Math.min(...allVals, 0);
    const maxV = Math.max(...allVals, 1);
    const span = maxV - minV || 1;
    const xStep = (w - padL - padR) / Math.max(1, allLabels.length - 1);

    const toPt = (idx, v) => ({
      x: padL + idx * xStep,
      y: h - padB - ((v - minV) / span) * (h - padT - padB),
    });

    const histPts = historical.map((d, i) => toPt(i, d.value));
    const histD = histPts.map((p, i) => `${i === 0 ? "M" : "L"}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");

    const startIdx = historical.length - 1;
    const expPts = [histPts[histPts.length - 1], ...forecast.map((f, i) => toPt(startIdx + 1 + i, f.expected))];
    const expD = expPts.map((p, i) => `${i === 0 ? "M" : "L"}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ");

    const upperPts = [histPts[histPts.length - 1], ...forecast.map((f, i) => toPt(startIdx + 1 + i, f.best_case))];
    const lowerPts = [histPts[histPts.length - 1], ...forecast.map((f, i) => toPt(startIdx + 1 + i, f.worst_case))].reverse();
    const fanD = [...upperPts, ...lowerPts].map((p, i) => `${i === 0 ? "M" : "L"}${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(" ") + " Z";

    const labelStep = Math.max(1, Math.ceil(allLabels.length / 8));
    const xLbls = allLabels.map((l, i) => (i % labelStep === 0 || i === allLabels.length - 1)
      ? `<text x="${padL + i * xStep}" y="${h - 12}" text-anchor="middle" font-size="10" fill="var(--text-muted)">${this.esc(l)}</text>`
      : ""
    ).join("");

    el.innerHTML = `<svg viewBox="0 0 ${w} ${h}" style="width:100%;height:auto;display:block;">
      <text x="${padL - 8}" y="${padT + 8}" text-anchor="end" font-size="10" fill="var(--text-muted)">${this.fmtNum(maxV)}</text>
      <text x="${padL - 8}" y="${h - padB}" text-anchor="end" font-size="10" fill="var(--text-muted)">${this.fmtNum(minV)}</text>
      <path d="${fanD}" fill="rgba(16,185,129,0.18)" />
      <path d="${histD}" fill="none" stroke="#3b82f6" stroke-width="2.5" />
      <path d="${expD}" fill="none" stroke="#10b981" stroke-width="2.5" stroke-dasharray="6,4" />
      ${xLbls}
    </svg>
    <div style="display:flex;gap:16px;font-size:12px;color:var(--text-secondary);margin-top:6px;">
      <span><b style="color:#3b82f6;">━━</b> Historical</span>
      <span><b style="color:#10b981;">┄┄</b> Expected Forecast</span>
      <span><b style="color:#10b981;">■</b> 80% Best/Worst Case Band</span>
    </div>`;
  },
};
