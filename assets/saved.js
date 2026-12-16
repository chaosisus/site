(() => {
  const KEY = 'saved-records-v1';
  const list = document.getElementById('bands');
  let entries = [];
  const profiles = new Map();
  let rendering = false;
  let readError = '';
  let notice = '';
  let noticeTimer = 0;
  const valid = (value) => value.filter((r) => r && typeof r.key === 'string' && typeof r.slug === 'string' && typeof r.title === 'string');
  function read() {
    try {
      const value = JSON.parse(localStorage.getItem(KEY) || '[]');
      if (!Array.isArray(value)) throw new Error();
      entries = valid(value);
    } catch (e) { readError = "saved records couldn't be read in this browser."; }
  }
  read();
  let keys = new Set();
  let slugs = new Set();
  function index() {
    keys = new Set(entries.map((r) => r.key));
    slugs = new Set(entries.map((r) => r.slug));
  }
  index();
  const has = (key) => keys.has(key);
  window.savedRecords = { has, hasBand: (slug) => slugs.has(slug) };
  const bar = element('div', 'saved-bar');
  const status = element('p', 'saved-status');
  status.setAttribute('role', 'status');
  const tools = element('span', 'saved-tools');
  const exportButton = element('button', 'saved-tool', 'export');
  const importButton = element('button', 'saved-tool', 'import');
  const file = document.createElement('input');
  exportButton.type = importButton.type = 'button';
  exportButton.title = 'download saved records as a file';
  importButton.title = 'add saved records from an exported file';
  file.type = 'file';
  file.accept = '.json,.txt,application/json,text/plain';
  file.hidden = true;
  tools.append(exportButton, importButton, file);
  bar.append(tools, status);
  bar.hidden = true;
  if (list) list.before(bar);
  function message(text, button) {
    status.textContent = text;
    bar.hidden = false;
    if (!bar.isConnected && button) button.after(bar);
  }
  function announce(text) {
    notice = text;
    message(text);
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => { notice = ''; render(); }, 6000);
  }
  function store(next) {
    localStorage.setItem(KEY, JSON.stringify(next));
    entries = next;
    index();
    syncButtons();
    document.dispatchEvent(new Event('saved:change'));
  }
  exportButton.addEventListener('click', () => {
    const link = document.createElement('a');
    link.href = URL.createObjectURL(new Blob([JSON.stringify(entries, null, 2) + '\n'], { type: 'application/json' }));
    link.download = `chaos-is-us-saved-${new Date().toISOString().slice(0, 10)}.json`;
    link.click();
    setTimeout(() => URL.revokeObjectURL(link.href), 10000);
  });
  importButton.addEventListener('click', () => file.click());
  file.addEventListener('change', () => {
    const chosen = file.files[0];
    file.value = '';
    if (!chosen) return;
    chosen.text().then((text) => {
      let value;
      try { value = JSON.parse(text); } catch (e) { value = null; }
      if (!Array.isArray(value)) { announce("that file isn't a saved records export."); return; }
      if (readError) { message(readError); return; }
      const added = valid(value).filter((r, i, all) => !has(r.key) && all.findIndex((o) => o.key === r.key) === i);
      try { store([...entries, ...added]); }
      catch (e) { announce("couldn't save here. browser storage may be off or full."); return; }
      announce(added.length ? `imported ${added.length} record${added.length === 1 ? '' : 's'}.` : 'nothing new to import.');
    }, () => announce("couldn't read that file."));
  });
  function syncButtons() {
    document.querySelectorAll('[data-save-record]').forEach((button) => {
      const record = JSON.parse(button.dataset.saveRecord);
      const saved = has(record.key);
      const remove = button.classList.contains('saved-remove');
      if (!button.querySelector('svg')) button.innerHTML = remove
        ? '<svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true"><path d="M4 7h16M9 7V4h6v3M6 7l1 14h10l1-14M10 10v7M14 10v7"/></svg>'
        : '<svg viewBox="0 0 24 24" width="15" height="15" aria-hidden="true"><path d="m12 3 2.8 5.7 6.3.9-4.6 4.5 1.1 6.3-5.6-3-5.6 3 1.1-6.3L2.9 9.6l6.3-.9Z"/></svg>';
      if (remove) button.removeAttribute('aria-pressed');
      else button.setAttribute('aria-pressed', String(saved));
      button.setAttribute('aria-label', `${saved ? 'remove saved' : 'save'} ${record.title}`);
      button.title = `${saved ? 'remove from saved' : 'save for later'}: ${record.title}`;
    });
  }
  const RETRY = 10000;
  function profileCards(url) {
    const known = profiles.get(url);
    if (!known || (known.error && Date.now() - known.error > RETRY)) {
      const result = { cards: null, error: 0 };
      profiles.set(url, result);
      // The catalogue's page cache, so a band opened in the panel isn't fetched twice.
      Promise.resolve().then(() => window.catalogue.page(url)).then((page) => {
        result.cards = new Map([...page.profile.querySelectorAll('.rec')].map((card) => {
          const button = card.querySelector('[data-save-record]');
          return [JSON.parse(button.dataset.saveRecord).key, card];
        }));
      }).catch(() => { result.error = Date.now(); }).finally(() => {
        if (!rendering) {
          rendering = true;
          requestAnimationFrame(() => { rendering = false; render(); });
        }
      });
    }
    return profiles.get(url);
  }
  function element(tag, className, text) {
    const node = document.createElement(tag);
    node.className = className;
    if (text) node.textContent = text;
    return node;
  }
  function render() {
    if (!list) return;
    list.querySelectorAll('.saved-albums').forEach((el) => el.remove());
    const savedView = document.documentElement.dataset.view === 'saved';
    tools.hidden = !savedView;
    document.documentElement.toggleAttribute('data-saved-empty', savedView && !entries.length);
    exportButton.disabled = !entries.length;
    if (!savedView) {
      bar.hidden = !readError;
      if (readError) status.textContent = readError;
      return;
    }
    status.textContent = readError || notice || (entries.length ? '' : 'nothing saved yet, star an album to save it here');
    bar.hidden = false;
    for (const card of list.querySelectorAll('a.band:not([hidden])')) {
      const slug = card.pathname.replace(/\/$/, '').split('/').pop();
      const row = element('ul', 'saved-albums rels');
      row.setAttribute('aria-label', `saved records by ${card.dataset.names.split('|')[0]}`);
      const profile = profileCards(card.href);
      if (!profile.cards) {
        row.append(element('li', 'unk', profile.error ? "couldn't load these records." : 'loading…'));
      } else for (const record of entries.filter((r) => r.slug === slug && (!window.catalogue || window.catalogue.showsRecord(slug, r.key)))) {
        const original = profile.cards.get(record.key);
        if (!original) {
          const missing = element('li', 'rec');
          missing.append(element('span', 'rtitle', record.title), element('span', 'unk', 'no longer listed.'));
          const remove = element('button', 'record-save saved-remove');
          remove.type = 'button'; remove.dataset.saveRecord = JSON.stringify(record);
          missing.append(remove); row.append(missing);
          continue;
        }
        const tile = document.importNode(original, true);
        const remove = tile.querySelector('[data-save-record]');
        remove.classList.add('saved-remove');
        const title = tile.querySelector('.rtitle');
        title.title = title.textContent;
        row.append(tile);
      }
      card.after(row);
    }
    syncButtons();
  }
  document.addEventListener('click', (event) => {
    const button = event.target.closest('[data-save-record]');
    if (!button) return;
    const record = JSON.parse(button.dataset.saveRecord);
    notice = '';
    const next = has(record.key) ? entries.filter((r) => r.key !== record.key) : [...entries, record];
    if (readError) { message(readError, button); return; }
    try { store(next); }
    catch (e) { message("couldn't save here. browser storage may be off or full.", button); }
  });
  window.addEventListener('storage', (event) => {
    if (event.key !== KEY && event.key !== null) return;
    readError = ''; entries = []; read(); index(); syncButtons();
    document.dispatchEvent(new Event('saved:change'));
  });
  let syncing = false;
  new MutationObserver((records) => {
    if (syncing) return;
    const added = records.some((r) => [...r.addedNodes].some((n) => n.nodeType === 1 && (n.matches('[data-save-record]') || n.querySelector('[data-save-record]'))));
    if (!added) return;
    syncing = true;
    requestAnimationFrame(() => { syncing = false; syncButtons(); });
  }).observe(document.body, { childList: true, subtree: true });
  if (list) list.addEventListener('filtered', render);
  const savedCount = document.querySelector('.site-nav [data-page="saved"] .saved-n');
  const countSaved = () => {
    if (!savedCount) return;
    savedCount.textContent = String(entries.length);
    savedCount.hidden = !entries.length;
  };
  document.addEventListener('saved:change', countSaved);
  syncButtons();
  document.dispatchEvent(new Event('saved:change'));
})();
