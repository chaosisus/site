(() => {
  const FORMZERO = document.currentScript.dataset.formzeroEndpoint || "";
  const list = document.getElementById("bands");
  const body = document.querySelector("#panel .panel-body") || document.querySelector('.sheet');

  async function send(payload) {
    if (!FORMZERO) throw new Error("sending is unavailable right now.");
    const stop = new AbortController();
    const timer = setTimeout(() => stop.abort(), 20000);
    let response;
    try {
      response = await fetch(FORMZERO, {
        method: "POST",
        headers: { "Content-Type": "application/json", "Accept": "application/json" },
        body: JSON.stringify(payload),
        signal: stop.signal,
      });
    } catch (e) {
      throw new Error(stop.signal.aborted ? "no answer from the server. try again." : "couldn't send. check the connection and try again.");
    } finally {
      clearTimeout(timer);
    }
    if (response.status === 429) throw new Error("too many submissions. wait a minute and try again.");
    const result = response.ok ? await response.json().catch(() => null) : null;
    if (!result || result.success !== true) throw new Error("couldn't send. try again.");
  }
  if (!body && !document.getElementById("queue-profile")) return;

  const KINDS = [
    ["description", "title/description", ""],
    ["photo", "photo", ""],
    ["facts", "facts (place, year, status)", ""],
    ["records", "records (duplicate, missing, stream)", "records"],
    ["live", "live video (wrong, missing)", "live"],
    ["members", "members (wrong, missing, roles)", "members"],
    ["deletion", "propose deletion", ""],
    ["other", "other (same band twice, anything else)", ""],
  ];
  const DRAFT = "add-band-draft";
  const FIELDS = [
    ["name", "band name", "input", "required"],
    ["bandcamp", "bandcamp", "input", "https://…bandcamp.com"],
    ["site", "official site", "input", "https://"],
    ["photo", "link of a photo", "input", "a picture of the band or its members: https://"],
    ["links", "other links", "textarea", "Discogs, MusicBrainz, YouTube, Last.fm, socials, one per line"],
    ["location", "location", "input", "city, region or country"],
    ["formed", "formed", "input", "year"],
    ["status", "status", "select", ""],
    ["members", "members", "textarea", "one per line: name, what they play, other bands"],
    ["releases", "releases", "textarea", "titles and years, or links to listen"],
    ["extra", "extra", "textarea", "anything else that helps: notes, links"],
  ];

  const readDraft = () => { try { return JSON.parse(localStorage.getItem(DRAFT) || "{}"); } catch (e) { return {}; } };
  const writeDraft = (d) => { try { localStorage.setItem(DRAFT, JSON.stringify(d)); } catch (e) {} };

  function addForm(localSubmit) {
    const draft = readDraft();
    const root = document.createElement("section");
    root.className = "addband";
    root.innerHTML = `
      <h2 id="profile-name">add a band</h2>
      <p class="addband-note">please submit <a href="/about/#add-a-band"><strong>screamo</strong></a> bands with releases and playable streams.</p>
      <p class="addband-success" role="status" tabindex="-1" hidden></p>
      <form>
        <div hidden aria-hidden="true"><label for="add-website">website</label><input id="add-website" name="_website" type="text" tabindex="-1" autocomplete="off"></div>
        ${FIELDS.map(([name, label, kind, hint]) => `
        ${name === "formed" ? '<div class="addband-row">' : ""}
        <div class="addband-field">
          <label for="add-${name}">${label}</label>
          ${kind === "select"
            ? `<select id="add-${name}" name="${name}"><option value="">don't know</option><option value="active">active</option><option value="inactive">inactive</option></select>`
            : kind === "textarea"
              ? `<textarea id="add-${name}" name="${name}" rows="${name === "extra" ? 6 : 3}" placeholder="${hint}"></textarea>`
              : `<input id="add-${name}" name="${name}" type="text" autocomplete="off" placeholder="${hint}"${name === "name" ? " required" : ""}>`}
          ${name === "name" ? '<p class="addband-dup" role="status" hidden></p>' : ""}
        </div>
        ${name === "status" ? "</div>" : ""}`).join("")}
        <div class="form-row">
          <button type="submit">add band</button>
          <span class="form-out" role="status"></span>
        </div>
      </form>`;
    const form = root.querySelector("form");
    const dup = root.querySelector(".addband-dup");
    const out = root.querySelector(".form-out");
    const success = root.querySelector(".addband-success");
    for (const [k, v] of Object.entries(draft)) if (form.elements[k]) form.elements[k].value = v;
    const known = () => {
      const key = window.catalogue.fold(form.elements.name.value);
      if (!key) return null;
      return [...list.querySelectorAll("a.band")].find((el) => el.dataset.names.split("|").some((n) => window.catalogue.fold(n) === key));
    };
    form.addEventListener("input", () => {
      success.hidden = true;
      writeDraft(Object.fromEntries(new FormData(form)));
      const hit = known();
      dup.hidden = !hit;
      if (hit) {
        dup.replaceChildren("already in the index: ");
        const a = document.createElement("a");
        a.href = hit.href;
        a.className = "partner";
        a.textContent = hit.dataset.names.split("|")[0];
        dup.append(a);
      }
    });
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const band = Object.fromEntries(new FormData(form));
      if (FORMZERO) {
        const button = form.querySelector('button[type="submit"]');
        if (button.disabled) return;
        button.disabled = true;
        out.textContent = "sending…";
        try {
          await send({ ...band, action: "add_band" });
          writeDraft({});
          form.reset();
          dup.hidden = true;
          out.textContent = "";
          success.replaceChildren(document.createTextNode("thanks, your submitted band will be manually reviewed "));
          const note = document.createElement("em");
          note.append("(if you don't see it later, please ");
          const policy = document.createElement("a");
          policy.href = "/about/#add-a-band";
          policy.textContent = "read here";
          note.append(policy, ")");
          success.append(note);
          success.hidden = false;
          body.closest('.panel').scrollTop = 0;
          success.focus({ preventScroll: true });
        } catch (error) {
          out.textContent = `${error.message || "couldn't send."} your draft is kept in this browser.`;
        } finally {
          button.disabled = false;
        }
        return;
      }
      if (!localSubmit) {
        out.textContent = "sending isn't available right now. your draft is kept in this browser.";
        return;
      }
      delete band._website;
      await localSubmit(band, out);
      writeDraft({});
      form.reset();
      dup.hidden = true;
      form.elements.name.focus();
    });
    return { profile: root, title: "chaos is: add a band" };
  }

  function issueForm(profile, localSubmit) {
    const slug = profile.dataset.slug;
    const name = profile.querySelector('#profile-name')?.textContent || slug;
    const key = `issue-draft:${slug}`;
    const details = document.createElement('details');
    details.className = 'submission-report';
    details.open = Boolean(localSubmit);
    details.innerHTML = `<summary>submit an issue</summary>
      <div class="form-box"><form class="issue-form">
        <div hidden aria-hidden="true"><input name="_website" type="text" tabindex="-1" autocomplete="off" aria-label="website"></div>
        <div class="form-row"><select name="kind" aria-label="issue type">${KINDS.map(([v,l]) => `<option value="${v}">${l}</option>`).join('')}</select>
        <select name="record" aria-label="affected item"></select></div>
        <textarea name="note" rows="2" placeholder="what's wrong (optional)" aria-label="issue details"></textarea>
        <button type="submit">submit issue</button><span class="form-out" role="status"></span>
      </form></div>`;
    const form = details.querySelector('form');
    const out = details.querySelector('.form-out');
    const texts = (selector) => [...new Set([...profile.querySelectorAll(selector)].map((el) => el.textContent.trim()).filter(Boolean))];
    const records = () => {
      const labels = [...profile.querySelectorAll('.rec')].map((el) => {
        const title = el.querySelector('.rtitle')?.textContent.trim();
        const partners = [...el.querySelectorAll('.rwith')].map((w) => w.textContent.replace(/^\s*with\s+/, '').trim()).join(', ');
        return { title, label: title && partners ? `${title} (${partners})` : title, year: el.querySelector('.rmeta')?.textContent.split('·')[0].trim() };
      }).filter((x) => x.title);
      const seen = {};
      labels.forEach((x) => { seen[x.label] = (seen[x.label] || 0) + 1; });
      return labels.map((x) => (seen[x.label] > 1 && /^\d{4}$/.test(x.year) ? `${x.label}, ${x.year}` : x.label));
    };
    const parts = { records: [...new Set(records())], live: texts('.vid .rtitle'), members: texts('.member .mname') };
    const fill = () => {
      const part = KINDS.find(([v]) => v === form.kind.value)?.[2];
      const items = parts[part] || [];
      form.record.replaceChildren(new Option('whole band', ''), ...items.map((x) => new Option(x, x)));
      form.record.hidden = !items.length;
    };
    let draft = {};
    try { draft = JSON.parse(localStorage.getItem(key) || '{}'); } catch (e) {}
    if (draft.kind) form.kind.value = draft.kind === 'stream' ? 'records' : draft.kind === 'not_screamo' ? 'deletion' : draft.kind;
    if (!form.kind.value) form.kind.selectedIndex = 0;
    fill();
    if (draft.record) form.record.value = draft.record;
    form.note.value = draft.note || '';
    form.kind.addEventListener('change', fill);
    const keep = () => { try { localStorage.setItem(key, JSON.stringify(Object.fromEntries(new FormData(form)))); } catch (e) {} };
    form.addEventListener('input', keep);
    form.addEventListener('change', keep);
    form.addEventListener('submit', async (event) => {
      event.preventDefault();
      const button = form.querySelector('button');
      if (button.disabled) return;
      button.disabled = true;
      const row = { ...Object.fromEntries(new FormData(form)), action: 'issue', slug, name };
      out.textContent = 'sending…';
      try {
        if (localSubmit) {
          delete row._website;
          await localSubmit(row, out);
        } else if (FORMZERO) {
          await send(row);
          out.textContent = 'thanks, the issue was submitted.';
        } else {
          throw new Error("sending isn't available right now.");
        }
        form.reset();
        fill();
        try { localStorage.removeItem(key); } catch (e) {}
      } catch (error) {
        out.textContent = `${error.message || "couldn't send."} your draft is kept in this browser.`;
      } finally { button.disabled = false; }
    });
    return details;
  }

  window.bandSubmissions = { addForm, issueForm, send };
  if (document.currentScript.dataset.decorate === 'false') return;
  const decorate = () => {
    const profile = body.querySelector('.profile');
    if (profile && !profile.querySelector('.submission-report')) {
      const report = issueForm(profile);
      const heading = profile.querySelector('.ehead');
      if (heading) heading.after(report);
      else profile.prepend(report);
    }
  };
  new MutationObserver(decorate).observe(body, { childList: true });
  decorate();
  if (!list) return;
  const button = document.createElement('button');
  button.type = 'button';
  button.className = 'add-link';
  button.textContent = 'add band';
  button.addEventListener('click', () => window.catalogue.show(new URL('#add-band', location.href).href, () => addForm()));
  const acts = document.querySelector('#results-row .results-acts');
  if (acts) { acts.append(button); return; }
  const row = document.createElement('div');
  row.className = 'add-row';
  row.append(button);
  list.before(row);
})();
