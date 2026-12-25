export function parseLog(text) {
  function entry(raw, line) {
    const match = raw.match(/^\[([^\]]+)\] \[([^\]]+)\] \[([^\]]+)\] \[([\s\S]*)\]$/);
    const [, kind = 'text', origin = '', timestamp = '', message = raw] = match || [];
    let data, json = false;
    try { data = JSON.parse(message); json = true; } catch { data = message; }
    return { raw, line, kind, origin, timestamp, message, data, json };
  }
  if (!text.trim()) return [];
  // A complete JSON document is one entry; JSONL and Silicon logs are one per line.
  try { JSON.parse(text); return [entry(text, 1)]; } catch { /* Read line by line. */ }
  return text.split(/\r?\n/).flatMap((raw, index) => raw.trim() ? [entry(raw, index + 1)] : []);
}

export function preview(entry) {
  const data = entry.data;
  if (!entry.json || data === null || typeof data !== 'object') return String(data);
  for (const key of ['text', 'message', 'result', 'tool', 'state', 'type']) {
    if (typeof data[key] === 'string' && data[key]) return data[key];
  }
  return JSON.stringify(data);
}

export function nestedJson(value) {
  if (typeof value !== 'string' || !/^[\s]*[\[{]/.test(value)) return null;
  try { const parsed = JSON.parse(value); return parsed && typeof parsed === 'object' ? parsed : null; }
  catch { return null; }
}

if (typeof document !== 'undefined') {
  const $ = id => document.getElementById(id);
  const el = (tag, text, className) => {
    const node = document.createElement(tag);
    if (text !== undefined) node.textContent = text;
    if (className) node.className = className;
    return node;
  };
  let entries = [], selected = null, currentFile = null, lastText = null, limit = 200, loading = false, generation = 0;

  function tree(value, key = '', depth = 0) {
    const decoded = nestedJson(value);
    if (decoded) return tree(decoded, `${key} (JSON string)`, depth);
    if (value !== null && typeof value === 'object') {
      const pairs = Object.entries(value);
      const node = el('details');
      const summary = el('summary');
      summary.append(el('span', key ? key + ' ' : '', 'key'), el('span', `${Array.isArray(value) ? '[' : '{'} ${pairs.length} ${Array.isArray(value) ? 'items ]' : 'keys }'}`, 'hint'));
      const children = el('div', undefined, 'children');
      node.append(summary, children);
      const populate = () => {
        if (!children.hasChildNodes()) {
          for (const [name, child] of pairs) children.append(tree(child, name, depth + 1));
        }
      };
      node.addEventListener('toggle', () => { if (node.open) populate(); });
      node.populate = populate;
      if (depth === 0) { populate(); node.open = true; }
      return node;
    }
    // Strings remain selectable and preserve actual newlines, including tool output.
    const node = el('div', undefined, 'leaf');
    node.append(el('span', key ? key + ':' : '', 'key'), el('span', value === null ? 'null' : value === '' ? '""' : String(value), `value ${value === null ? 'null' : typeof value}`));
    return node;
  }

  function showEntry(entry) {
    selected = entry;
    for (const button of $('entries').querySelectorAll('.entry')) button.setAttribute('aria-pressed', String(Number(button.dataset.line) === entry.line));
    const detail = $('detail');
    detail.replaceChildren(el('h2', `${entry.kind} ${entry.origin ? '· ' + entry.origin : ''}`));
    const meta = el('div', `Line ${entry.line}${entry.timestamp ? ' · ' + entry.timestamp : ''} · ${entry.json ? 'JSON' : 'Text'}`);
    meta.id = 'meta'; detail.append(meta);
    const actions = el('div', undefined, 'actions');
    const content = el('div'); content.id = 'tree';
    const raw = el('pre', entry.json ? JSON.stringify(entry.data, null, 2) : entry.message);
    if (entry.json) {
      content.append(tree(entry.data));
      raw.hidden = true;
      const expand = el('button', 'Expand all'), collapse = el('button', 'Collapse all'), toggle = el('button', 'Raw JSON');
      expand.onclick = () => {
        function open(node) { if (node.tagName === 'DETAILS') { node.populate(); node.open = true; } for (const child of node.children) open(child); }
        open(content);
      };
      collapse.onclick = () => content.querySelectorAll('details').forEach(node => { node.open = false; });
      toggle.onclick = () => { content.hidden = !content.hidden; raw.hidden = !raw.hidden; toggle.textContent = content.hidden ? 'JSON tree' : 'Raw JSON'; expand.disabled = collapse.disabled = content.hidden; };
      actions.append(expand, collapse, toggle);
    }
    const copy = el('button', 'Copy');
    copy.onclick = async () => {
      try { await navigator.clipboard.writeText(raw.textContent); copy.textContent = 'Copied'; }
      catch { copy.textContent = 'Copy unavailable'; }
      setTimeout(() => { copy.textContent = 'Copy'; }, 1500);
    };
    const original = el('details'); original.append(el('summary', 'Original log entry'), el('pre', entry.raw));
    original.style.marginTop = '24px';
    actions.append(copy); detail.append(actions, content, raw, original);
    detail.scrollTop = 0;
  }

  function render() {
    const query = $('search').value.toLowerCase();
    const filtered = entries.filter(entry => (!$('kind').value || entry.kind === $('kind').value) && (!$('origin').value || entry.origin === $('origin').value) && (!query || entry.raw.toLowerCase().includes(query)));
    if ($('order').value === 'newest') filtered.reverse();
    const visible = filtered.slice(0, limit);
    $('status').textContent = `${filtered.length.toLocaleString()} of ${entries.length.toLocaleString()} entries${filtered.length > limit ? ` · showing ${limit}` : ''} · drop a file anywhere`;
    const list = $('entries'); list.replaceChildren();
    for (const entry of visible) {
      const button = el('button', undefined, `entry ${entry.kind === 'error' ? 'error' : ''}`);
      button.dataset.line = entry.line;
      button.setAttribute('aria-pressed', String(selected?.line === entry.line));
      const meta = el('span', undefined, 'entry-meta');
      const time = el('time', entry.timestamp ? entry.timestamp.slice(11, 23) : `#${entry.line}`);
      time.title = entry.timestamp; meta.append(el('span', entry.kind, 'badge'), el('span', entry.origin), time);
      button.append(meta, el('span', preview(entry).slice(0, 250), 'preview'));
      button.onclick = () => showEntry(entry);
      list.append(button);
    }
    if (!filtered.length) {
      list.append(el('div', entries.length ? 'No entries match your filters.' : 'This file is empty.', 'empty'));
      selected = null; $('detail').replaceChildren(el('div', 'No entry selected.', 'empty'));
    } else if (!selected || !filtered.some(entry => entry.line === selected.line)) showEntry(filtered[0]);
    if (filtered.length > limit) { const more = el('button', 'Show 200 more'); more.onclick = () => { limit += 200; render(); }; list.append(more); }
  }

  function load(text, name, reset = true) {
    if (!reset && text === lastText) return;
    const previous = selected;
    // ponytail: whole-file parsing; stream chunks if logs outgrow browser memory.
    entries = parseLog(text); lastText = text;
    $('filename').textContent = name; $('filename').title = name;
    if (reset) { selected = null; limit = 200; $('search').value = ''; }
    for (const [id, label] of [['kind', 'All types'], ['origin', 'All sources']]) {
      const value = reset ? '' : $(id).value;
      $(id).replaceChildren(new Option(label, ''));
      [...new Set(entries.map(entry => entry[id]))].filter(Boolean).sort().forEach(value => $(id).add(new Option(value, value)));
      $(id).value = [...$(id).options].some(option => option.value === value) ? value : '';
    }
    render();
    if (!reset && previous && selected?.line === previous.line) {
      const updated = entries.find(entry => entry.line === previous.line);
      if (updated && updated.raw !== previous.raw) showEntry(updated);
    }
  }

  async function reload(reset = false) {
    if (loading) return;
    loading = true; const requestGeneration = generation;
    try {
      const response = await fetch('/log', { cache: 'no-store' });
      if (!response.ok) throw new Error(await response.text());
      const { text, name, hasLog } = await response.json();
      if (requestGeneration !== generation) return;
      load(text, name, reset); $('reload').disabled = $('live').disabled = !hasLog;
    } catch (error) { if (requestGeneration === generation) { $('status').textContent = error.message; $('live').checked = false; } }
    finally { loading = false; }
  }
  async function openFile(file) {
    if (!file) return;
    const requestGeneration = ++generation;
    currentFile = file; $('live').checked = false; $('live').disabled = true;
    try { const text = await file.text(); if (requestGeneration === generation) { load(text, file.name); $('reload').disabled = true; } }
    catch (error) { $('status').textContent = `Could not read file: ${error.message}`; }
  }
  $('open').onclick = () => $('file').click();
  $('file').onchange = () => { openFile($('file').files[0]); $('file').value = ''; };
  $('reload').onclick = () => reload();
  for (const id of ['search', 'kind', 'origin', 'order']) $(id).addEventListener('input', () => { limit = 200; render(); });
  document.addEventListener('dragover', event => { event.preventDefault(); document.body.classList.add('dragging'); });
  document.addEventListener('dragleave', event => { if (!event.relatedTarget) document.body.classList.remove('dragging'); });
  document.addEventListener('drop', event => { event.preventDefault(); document.body.classList.remove('dragging'); openFile(event.dataTransfer.files[0]); });
  setInterval(() => { if ($('live').checked && !currentFile) reload(); }, 2000);
  reload(true);
}
