function renderEvidenceData(ev) {
  if (!ev.data) return '';
  return renderValue(ev.data, 0);
}

function renderValue(val, depth) {
  if (depth > 2) return '<span class="detail">…</span>';
  if (typeof val === 'number') {
    const fmt = Math.abs(val) < 0.01 && val !== 0 ? val.toExponential(3) :
      Math.abs(val) > 1000 ? val.toFixed(0) : val.toFixed(4);
    return '<span class="num">' + fmt + '</span>';
  }
  if (typeof val === 'string') return esc(val.slice(0, 40));
  if (Array.isArray(val)) {
    if (val.length === 0) return '<span class="detail">[]</span>';
    if (typeof val[0] === 'object') return renderTable(val);
    return val.slice(0, 5).map(v => renderValue(v, depth + 1)).join(', ') +
      (val.length > 5 ? ', …' + (val.length - 5) + ' more' : '');
  }
  if (typeof val === 'object' && val !== null) {
    let html = '';
    for (const [k, v] of Object.entries(val)) {
      if (typeof v === 'number') {
        html += '<div class="finding"><span class="text">' + esc(k) + ': ' + renderValue(v, depth + 1) + '</span></div>';
      } else if (Array.isArray(v) && v.length > 0 && typeof v[0] === 'object') {
        html += '<div style="margin:.4rem 0"><span style="font-weight:600;font-size:.78rem;color:var(--accent)">' + esc(k) + ' (' + v.length + ')</span>' + renderTable(v) + '</div>';
      } else if (typeof v === 'object' && v !== null) {
        html += '<details style="margin:.3rem 0"><summary style="font-size:.78rem;padding:.3rem .5rem">' + esc(k) + '</summary><div style="padding:.3rem .5rem">' + renderValue(v, depth + 1) + '</div></details>';
      } else {
        html += '<div class="finding"><span class="text">' + esc(k) + ': ' + renderValue(v, depth + 1) + '</span></div>';
      }
    }
    return html;
  }
  return esc(String(val));
}

function renderTable(arr) {
  if (!arr.length || typeof arr[0] !== 'object') return '';
  const cols = [...new Set(arr.flatMap(o => Object.keys(o)))].slice(0, 8);
  let html = '<div style="overflow-x:auto"><table style="font-size:.7rem;border-collapse:collapse;width:100%;margin:.25rem 0">';
  html += '<tr>' + cols.map(c => '<th style="text-align:left;padding:.2rem .35rem;border:1px solid var(--border);color:var(--muted);white-space:nowrap">' + esc(c) + '</th>').join('') + '</tr>';
  for (const row of arr.slice(0, 10)) {
    html += '<tr>' + cols.map(c => {
      const v = row[c];
      let cell;
      if (typeof v === 'number') cell = Math.abs(v) < 0.01 && v !== 0 ? v.toExponential(2) : Math.abs(v) > 1000 ? Math.round(v).toString() : v.toFixed(4);
      else cell = esc(String(v ?? '').slice(0, 14));
      return '<td style="padding:.12rem .35rem;border:1px solid var(--border);font-family:var(--mono);white-space:nowrap">' + cell + '</td>';
    }).join('') + '</tr>';
  }
  if (arr.length > 10) html += '<tr><td colspan="' + cols.length + '" style="padding:.15rem;text-align:center;color:var(--muted)">… ' + (arr.length - 10) + ' more rows</td></tr>';
  html += '</table></div>';
  return html;
}

function downloadEvidence() {
  const b = window._bundle;
  if (!b) return;
  const blob = new Blob([JSON.stringify(b, null, 1)], { type: 'application/json' });
  const a = document.createElement('a');
  a.href = URL.createObjectURL(blob);
  a.download = 'investigation_bundle.json';
  a.click();
}
