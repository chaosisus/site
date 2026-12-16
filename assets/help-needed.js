(() => {
  const page = document.querySelector('.needs');
  if (!page) return;
  let loading = false;
  async function show() {
    if (loading) return;
    if (page.dataset.content) {
      loading = true;
      try {
        const response = await fetch(page.dataset.content);
        if (!response.ok) throw new Error();
        const html = await response.text();
        const template = document.createElement('template');
        template.innerHTML = html;
        if (!template.content.querySelector('#help-form')) throw new Error();
        page.replaceChildren(template.content);
        delete page.dataset.content;
        initHelpNeeded(page);
        if (document.documentElement.dataset.view === 'help-needed') page.querySelector('h1').focus({ preventScroll: true });
      } catch {
        page.innerHTML = '<p>Could not load help needed. <button class="add-link">try again</button></p>';
        page.querySelector('button').onclick = show;
        return;
      } finally {
        loading = false;
      }
    }
    page.dispatchEvent(new Event('refresh'));
  }
  if (!page.dataset.content) initHelpNeeded(page);
  page.addEventListener('show', show);
  if (document.documentElement.dataset.view === 'help-needed') show();
})();

function initHelpNeeded(page) {
  const views = page.querySelectorAll('.view button');
  const categories = page.querySelectorAll('.needs-tools a');
  const missing = page.querySelector('#missing-info');
  const reset = page.querySelector('.reset');
  function selectCategory() {
    const active = location.hash === '#needs-releases' ? categories[1] : categories[0];
    missing.parentElement.hidden = active !== categories[0];
    for (const link of categories) {
      link.setAttribute('aria-current', String(link === active));
      document.querySelector(link.hash).hidden = link !== active;
    }
  }

  page.addEventListener('refresh', selectCategory);
  selectCategory();
  views.forEach(button => button.addEventListener('click', () => {
    page.classList.toggle('is-list', button === views[1]);
    for (const view of views) view.setAttribute('aria-pressed', String(view === button));
  }));

  const search = document.querySelector('#q');
  const fold = text => text.normalize('NFD').replace(/\p{M}/gu, '').toLowerCase();
  const groups = Array.from(categories, link => ({
    bands: link.hash === '#needs-bands',
    empty: page.querySelector(link.hash + ' .empty'),
    count: link.querySelector('span'),
    rows: Array.from(document.querySelectorAll(link.hash + ' li'), row => ({
      needs: Array.from(row.querySelectorAll('[data-need]'), button => button.dataset.need),
      row, text: fold([row.dataset.name, row.dataset.place, row.dataset.record].join(' '))
    }))
  }));
  function filter() {
    if (document.documentElement.dataset.view !== "help-needed") return;
    if (!history.state?.panel) {
      const url = new URL(location.href);
      if (search.value) url.searchParams.set('q', search.value);
      else url.searchParams.delete('q');
      history.replaceState(history.state, '', url);
    }
    const terms = fold(search.value).trim().split(/\s+/);
    reset.hidden = !search.value && !missing.value;
    for (const { bands, empty, count, rows } of groups) {
      let matches = 0;
      for (const { row, text, needs } of rows) {
        row.hidden = (bands && missing.value && !needs.includes(missing.value)) || !terms.every(term => text.includes(term));
        if (!row.hidden) matches++;
      }
      empty.hidden = matches > 0;
      count.textContent = matches;
    }
  }
  missing.addEventListener('change', filter);
  reset.addEventListener('click', () => {
    search.value = missing.value = '';
    filter();
    search.focus();
  });
  search.addEventListener('input', filter);
  window.addEventListener('pageshow', filter);
  page.addEventListener('refresh', filter);

  const prompts = {
    members: ['members', 'Member names, instruments and a source if available'],
    roles: ['members', 'Who played what? Include a source if available.'],
    location: ['facts', 'City, region and country'],
    photo: ['photo', 'Photo link and photographer credit'],
    stream: ['records', 'Full release link on Bandcamp, YouTube or archive.org']
  };
  const dialog = page.querySelector('dialog');
  const form = dialog.querySelector('form');
  const status = form.querySelector('[role=status]');
  const submit = form.querySelector('[type=submit]');
  let target;
  page.addEventListener('click', event => {
    const button = event.target.closest('[data-need]');
    if (!button) return;
    const { slug, name, record } = button.closest('li').dataset;
    const [kind, prompt] = prompts[button.dataset.need];
    target = { action: 'issue', slug, name, record, kind, _website: '' };
    form.querySelector('h2').textContent = [name, record].filter(Boolean).join(' - ');
    const roles = button.closest('li').querySelector('.needs-roles');
    form.querySelector('label').textContent = button.dataset.need === 'roles' ? roles.textContent + '. ' + prompt : prompt;
    form.reset();
    status.textContent = '';
    submit.disabled = false;
    dialog.showModal();
    form.note.focus();
  });
  form.querySelector('[type=button]').onclick = () => dialog.close();
  form.addEventListener('submit', async event => {
    event.preventDefault();
    const note = form.note.value.trim();
    if (!note || submit.disabled) return;
    const current = target;
    submit.disabled = true;
    status.textContent = 'sending…';
    try {
      await window.bandSubmissions.send({ ...current, note });
      if (target === current) status.textContent = 'thanks, submitted for review.';
    } catch (error) {
      if (target !== current) return;
      status.textContent = error.message;
      submit.disabled = false;
    }
  });
}
