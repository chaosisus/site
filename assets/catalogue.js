(() => {
  const root = document.documentElement;
  const list = document.getElementById("bands");
  if (!list) return;

  const search = document.getElementById("q");
  const main = document.getElementById("catalogue");
  const shows = document.getElementById("shows");
  const about = document.getElementById("about-page");
  const help = document.querySelector("main.needs");
  const bar = document.querySelector(".bar");
  const filters = document.getElementById("filters");
  const toggle = document.querySelector(".filters-toggle");
  const summary = document.querySelector(".filters-summary");
  const resets = main.querySelectorAll(".reset");
  const topReset = filters && filters.querySelector(".reset");
  const empty = document.getElementById("empty");
  const count = document.getElementById("result-count");
  const pills = [...document.querySelectorAll(".pill[data-filter]")];
  const sorts = [...document.querySelectorAll(".pill[data-sort]")];
  const head = list.querySelector(".list-head");
  const groups = ["country", "formed", "status"];
  const values = (band, g) => [g === "country" && !band[g] ? "none" : band[g]];
  const countryRow = document.getElementById("country-row");
  const more = countryRow && countryRow.querySelector(".more");
  const moreN = more && more.querySelector(".more-n");
  const cmore = document.getElementById("country-more");
  const cq = document.getElementById("country-q");
  const countryPills = pills.filter((p) => p.dataset.filter === "country" && p.dataset.value);
  const regionOf = {};
  const regionTable = {
    "europe": "AD AL AT BA BE BG BY CH CY CZ DE DK EE ES FI FO FR GB GR HR HU IE IS IT LI LT LU LV MC MD ME MK MT NL NO PL PT RO RS RU SE SI SK SM UA XK",
    "north america": "US CA",
    "latin america": "AR BO BR BZ CL CO CR CU DO EC GT HN HT JM MX NI PA PE PR PY SV TT UY VE",
    "asia": "AF AM AZ BD BN BT CN GE HK ID IN JP KG KH KR KZ LA LK MM MN MO MY NP PH PK SG TH TJ TM TW UZ VN",
    "oceania": "AU FJ NC NZ PG",
    "africa / middle east": "AE AO BF BH BI BJ BW CD CF CG CI CM CV DJ DZ EG ER ET GA GH GM GN GQ GW IL IQ IR JO KE KM KW LB LR LS LY MA MG ML MR MU MW MZ NA NE NG OM PS QA RE RW SA SC SD SL SN SO SS SY SZ TG TN TR TZ UG YE ZA ZM ZW",
  };
  for (const [region, codes] of Object.entries(regionTable)) for (const code of codes.split(" ")) regionOf[code] = region;

  const folded = { "ø": "o", "æ": "ae", "œ": "oe", "ß": "ss", "ł": "l", "đ": "d", "þ": "th", "&": "and" };
  const fold = (text) => text
    .normalize("NFKD")
    .replace(/[̀-ͯ]/g, "")
    .toLowerCase()
    .replace(/[øæœßłđþ&]/g, (c) => folded[c])
    .replace(/^the\s+/, "")
    .replace(/[^a-z0-9]+/g, "");

  const bands = [...list.querySelectorAll(".band")].map((el) => ({
    el,
    keys: el.dataset.names.split("|").map(fold),
    country: el.dataset.country,
    formed: el.dataset.formed,
    status: el.dataset.status,
    added: el.dataset.added || "",
    rank: Number(el.dataset.rank) || Infinity,
    year: Number(el.dataset.year) || null,
    photoless: el.hasAttribute("data-nophoto") ? 1 : 0,
  }));
  const collate = new Intl.Collator("en", { sensitivity: "base", numeric: true });
  const sortKey = (name) => name.normalize("NFKD").replace(/[̀-ͯ]/g, "").replace(/^[^\p{L}\p{N}]+/u, "").replace(/^the\s+/i, "");
  [...bands]
    .sort((a, b) => collate.compare(sortKey(a.el.dataset.names.split("|")[0]), sortKey(b.el.dataset.names.split("|")[0])))
    .forEach((band, i) => { band.order = i; });

  const keys = ["q", ...groups, "sort", "dir"];
  const state = { q: "", country: "", formed: "", status: "", sort: "", dir: "" };
  const params = new URLSearchParams(location.search);
  const pageQueries = new Map([["help-needed", ""], ["shows", ""]]);
  if (!pageQueries.has(root.dataset.view)) {
    for (const key of keys) state[key] = params.get(key) || "";
  }
  if (state.sort === "newest") { state.sort = "formed"; state.dir = "desc"; }
  if (!["az", "formed", "added"].includes(state.sort)) state.sort = "";
  if (!["asc", "desc"].includes(state.dir)) state.dir = "";
  const descending = () => state.dir ? state.dir === "desc" : !state.sort || state.sort === "added";
  const sortLabels = new Map(sorts.map((button) => [button, button.querySelector(".l").textContent]));

  const bySlug = new Map();
  for (const band of bands) {
    band.slug = band.el.pathname.replace(/\/$/, "").split("/").pop();
    band.tier = 0;
    bySlug.set(band.slug, band);
  }
  let index = null;
  let indexing = null;
  let custom = null;
  const fetchIndex = (url) => fetch(url, { cache: "no-cache" }).then((response) => {
    if (!response.ok) throw new Error(response.status);
    return response.json();
  });

  function loadIndex() {
    if (indexing || !list.dataset.index) return;
    const url = new URL(list.dataset.index, location.href).href;
    const ready = document.readyState === "loading"
      ? new Promise((resolve) => document.addEventListener("DOMContentLoaded", resolve, { once: true }))
      : Promise.resolve();
    indexing = ready
      .then(() => (window.screamoPlayer && window.screamoPlayer.index ? window.screamoPlayer.index(url) : fetchIndex(url)))
      .then((records) => {
        for (const r of records) {
          const band = bySlug.get(r.slug);
          if (!band) continue;
          const place = [r.city, r.region, r.country].filter(Boolean);
          const releases = (r.releases || []).filter((rel) => rel && rel.key);
          band.text = {
            place: place.map(fold),
            placeLabel: place.join(", "),
            records: releases.map((rel) => ({
              key: rel.key,
              title: rel.title || "",
              keys: [fold(rel.title || ""), ...(rel.with || []).map(fold)],
            })),
            partners: releases.flatMap((rel) => (rel.with || []).map((w) => [fold(w), w])),
            members: (r.members || []).map((m) => [fold(m), m]),
            desc: r.description ? fold(r.description) : "",
          };
        }
        index = true;
        if (fold(state.q).length >= 3) apply();
      })
      .catch(() => { indexing = null; });
  }
  const savedHits = new Map();

  function match(band, q) {
    if (!q) return [0, ""];
    if (band.keys.some((key) => key === q)) return [0, ""];
    if (band.keys.some((key) => key.includes(q))) return [1, ""];
    const t = q.length >= 3 && band.text;
    if (!t) return null;
    if (t.place.some((p) => p.includes(q))) return [1, `from ${t.placeLabel}`];
    if (root.dataset.view === "saved") {
      const hits = t.records.filter((r) => window.savedRecords?.has(r.key) && r.keys.some((k) => k.includes(q)));
      if (hits.length) {
        savedHits.set(band.slug, new Set(hits.map((r) => r.key)));
        return [1, ""];
      }
    } else {
      const record = t.records.find((r) => r.keys[0].includes(q));
      if (record) return [1, `record: ${record.title}`];
      const partner = t.partners.find(([f]) => f.includes(q));
      if (partner) return [1, `split with ${partner[1]}`];
    }
    const member = t.members.find(([f]) => f.includes(q));
    if (member) return [1, `member: ${member[1]}`];
    if (t.desc.includes(q) && root.dataset.view !== "saved") return [1, "in description"];
    return null;
  }

  const RESULT_CAP = 120;
  let showAll = false;
  let fittedFor = null;
  const moreResults = document.createElement("button");
  moreResults.type = "button";
  moreResults.className = "more-results";
  moreResults.hidden = true;
  list.after(moreResults);
  moreResults.addEventListener("click", () => { showAll = true; apply(); });
  let lastOrder = [];
  let arranged = null;
  const byYear = (a, b) => {
    if (a.year === b.year) return 0;
    if (a.year === null || b.year === null) return a.year === null ? 1 : -1;
    return descending() ? b.year - a.year : a.year - b.year;
  };
  const byAdded = (a, b) => {
    if (a.added === b.added) return a.rank === b.rank ? 0 : a.rank < b.rank ? -1 : 1;
    return (a.added < b.added) === descending() ? 1 : -1;
  };
  const byCustom = (a, b) => {
    const x = custom.get(a.slug) ?? Infinity, y = custom.get(b.slug) ?? Infinity;
    return x === y ? 0 : x < y ? -1 : 1;
  };
  const byPopularity = (a, b) => {
    const order = a.rank === b.rank ? a.order - b.order : a.rank < b.rank ? -1 : 1;
    return descending() ? order : -order;
  };
  function arrange() {
    const ranked = fold(state.q).length > 0;
    const ordered = [...bands].sort((a, b) => (ranked ? a.tier - b.tier : 0)
      || (!ranked && !state.sort && !custom ? a.photoless - b.photoless : 0)
      || (custom ? byCustom(a, b) : state.sort === "az" ? (descending() ? b.order - a.order : a.order - b.order) : state.sort === "added" ? byAdded(a, b) : state.sort ? byYear(a, b) : byPopularity(a, b))
      || a.order - b.order);
    if (ranked) {
      const front = ordered.filter((b) => b.visible).slice(0, showAll || root.dataset.view === "map" ? Infinity : RESULT_CAP);
      const current = [...list.children].filter((el) => el.matches('a.band')).slice(0, front.length);
      if (front.some((b, i) => b.el !== current[i])) {
        if (head) head.after(...front.map((b) => b.el));
        else list.prepend(...front.map((b) => b.el));
      }
      lastOrder = ordered;
      arranged = "search";
    } else if (arranged !== state.sort || ordered.length !== lastOrder.length || ordered.some((b, i) => b !== lastOrder[i])) {
      list.replaceChildren(...(head ? [head] : []), ...ordered.map((b) => b.el));
      lastOrder = ordered;
      arranged = state.sort;
    }
    sorts.forEach((button) => {
      const selected = button.dataset.sort === state.sort && !custom;
      button.setAttribute("aria-pressed", selected);
      button.querySelector(".l").textContent = sortLabels.get(button) + (selected ? (descending() ? " ↓" : " ↑") : "");
      button.title = selected ? `${descending() ? "descending" : "ascending"}, click to reverse` : "click to sort";
    });
  }
  search.value = params.get("q") || "";

  const picks = [];
  if (cmore) {
    const byRegion = new Map([...Object.keys(regionTable), "other"].map((r) => [r, []]));
    for (const pill of countryPills) byRegion.get(regionOf[pill.dataset.code] || "other").push(pill);
    const regions = cmore.querySelector(".regions");
    for (const [region, members] of byRegion) {
      if (!members.length) continue;
      const section = document.createElement("section");
      section.className = "region";
      const h = document.createElement("h3");
      h.textContent = region;
      const ul = document.createElement("ul");
      members.sort((a, b) => a.dataset.value.localeCompare(b.dataset.value));
      for (const pill of members) {
        const li = document.createElement("li");
        const pick = document.createElement("button");
        pick.type = "button";
        pick.className = "cpick";
        pick.dataset.value = pill.dataset.value;
        pick.innerHTML = '<span class="l"></span><span class="n"></span>';
        pick.firstChild.textContent = pill.querySelector(".l").textContent;
        li.append(pick);
        ul.append(li);
        picks.push(pick);
      }
      section.append(h, ul);
      regions.append(section);
    }
    const none = document.createElement("p");
    none.className = "none";
    none.textContent = "no country matches.";
    none.hidden = true;
    regions.append(none);

    cq.addEventListener("input", () => {
      const q = fold(cq.value);
      for (const pick of picks) pick.parentElement.hidden = q && !fold(pick.textContent).includes(q);
      let any = false;
      for (const section of regions.querySelectorAll(".region")) {
        const hit = [...section.querySelectorAll("li")].some((li) => !li.hidden);
        section.hidden = !hit;
        any = any || hit;
      }
      none.hidden = any;
    });
    regions.addEventListener("click", (event) => {
      const pick = event.target.closest(".cpick");
      if (!pick) return;
      state.country = state.country === pick.dataset.value ? "" : pick.dataset.value;
      setMore(false);
      apply();
      const chosen = countryPills.find((p) => p.dataset.value === state.country);
      (chosen || pills[0]).focus();
    });
    cmore.querySelector(".cmore-close").addEventListener("click", () => { setMore(false); more.focus(); });
    cmore.addEventListener("keydown", (event) => {
      if (event.key !== "Escape") return;
      event.preventDefault();
      event.stopPropagation();
      setMore(false);
      more.focus();
    });
    more.addEventListener("click", () => setMore(cmore.hidden));
  }

  function setMore(open) {
    if (!cmore) return;
    cmore.hidden = !open;
    more.setAttribute("aria-expanded", open);
    if (open) {
      cq.value = "";
      cq.dispatchEvent(new Event("input"));
      cq.focus();
    }
  }
  const MAIN_COUNTRY = 10;
  const COUNTRY_ROWS = 2;
  function fitCountries() {
    if (!countryRow || !countryRow.clientWidth) return;
    const picked = countryPills.find((p) => p.dataset.value === state.country);
    const shown = [];
    countryPills.forEach((p) => {
      p.classList.toggle("picked", p === picked);
      p.hidden = p !== picked && Number(p.dataset.count) < MAIN_COUNTRY;
      if (!p.hidden && p !== picked) shown.push(p);
    });
    const rows = () => new Set([...countryRow.children].filter((el) => !el.hidden).map((el) => el.offsetTop)).size;
    more.hidden = false;
    while (rows() > COUNTRY_ROWS && shown.length) shown.pop().hidden = true;
    const hidden = countryPills.filter((p) => p.hidden).length;
    more.hidden = hidden === 0;
    moreN.textContent = hidden;
  }

  if (countryRow && "ResizeObserver" in window) {
    let last = 0;
    new ResizeObserver(() => {
      if (countryRow.clientWidth !== last) { last = countryRow.clientWidth; fitCountries(); }
    }).observe(countryRow);
  }

  function apply() {
    const q = fold(state.q);
    if (q.length >= 3 && !index) loadIndex();
    const counts = { country: {}, formed: {}, status: {} };
    const totals = { country: 0, formed: 0, status: 0 };
    const bump = (group, band) => {
      for (const value of values(band, group)) counts[group][value] = (counts[group][value] || 0) + 1;
      totals[group]++;
    };
    let shown = 0;
    savedHits.clear();

    for (const band of bands) {
      const hit = match(band, q);
      const named = !!hit;
      band.tier = hit ? hit[0] : 9;
      const hint = hit ? hit[1] : "";
      if (hint || band.hint) {
        if (!band.hint) {
          band.hint = document.createElement("span");
          band.hint.className = "hint";
          band.el.append(band.hint);
        }
        if (band.hint.textContent !== hint) band.hint.textContent = hint;
        if (band.hint.hidden !== !hint) {
          band.hint.hidden = !hint;
          band.el.classList.toggle("hinted", !!hint);
        }
      }
      const misses = groups.filter((g) => state[g] && !values(band, g).includes(state[g]));
      const listed = root.dataset.view !== 'saved' || window.savedRecords?.hasBand(band.slug);
      const visible = named && misses.length === 0 && listed;
      band.visible = visible;
      if (visible) shown++;
      if (!named) continue;
      if (misses.length === 0 && listed) groups.forEach((g) => bump(g, band));
      else if (listed && misses.length === 1) bump(misses[0], band);
    }

    for (const pick of picks) {
      const n = counts.country[pick.dataset.value] || 0;
      const pressed = state.country === pick.dataset.value;
      pick.setAttribute("aria-pressed", pressed);
      pick.disabled = n === 0 && !pressed;
      pick.querySelector(".n").textContent = n;
    }

    for (const pill of pills) {
      const { filter, value } = pill.dataset;
      const pressed = state[filter] === value;
      const n = value ? counts[filter][value] || 0 : totals[filter];
      const label = pill.querySelector(".n");
      pill.setAttribute("aria-pressed", pressed);
      pill.disabled = n === 0 && !pressed;
      if (label) label.textContent = n;
    }

    const chosen = pills.filter((p) => p.dataset.value && p.getAttribute("aria-pressed") === "true");
    if (topReset) topReset.hidden = !state.q && chosen.length === 0 && !state.sort && !state.dir;
    const sorted = sorts.filter((p) => (p.dataset.sort || state.dir) && p.dataset.sort === state.sort);
    if (summary) summary.textContent = [...chosen, ...sorted].map((p) => p.querySelector(".l").textContent).join(" · ");
    if (empty) empty.hidden = shown > 0;
    arrange();
    const cap = q && !showAll && root.dataset.view !== "map" ? RESULT_CAP : Infinity;
    let placed = 0;
    for (const band of lastOrder) {
      const show = band.visible && placed < cap;
      if (band.visible) placed++;
      if (band.el.hidden !== !show) band.el.hidden = !show;
    }
    moreResults.hidden = !(placed > cap);
    moreResults.textContent = `show all ${placed} matches`;
    if (fittedFor !== state.country) { fittedFor = state.country; fitCountries(); }
    count.textContent = shown === 1 ? "1 band" : `${shown} bands`;
    const next = new URLSearchParams(location.search);
    for (const key of keys) {
      if (state[key]) next.set(key, state[key]);
      else next.delete(key);
    }
    const query = next.toString();
    if (!pageQueries.has(root.dataset.view) && !history.state?.panel) {
      history.replaceState(history.state, "", location.pathname + (query ? `?${query}` : "") + location.hash);
    }
    list.dispatchEvent(new Event("filtered"));
  }

  for (const pill of pills) {
    pill.addEventListener("click", () => {
      const { filter, value } = pill.dataset;
      state[filter] = value && state[filter] !== value ? value : "";
      apply();
    });
  }

  for (const button of sorts) {
    button.addEventListener("click", () => {
      custom = null;
      if (state.sort === button.dataset.sort) {
        state.dir = descending() ? "asc" : "desc";
      } else {
        state.sort = button.dataset.sort;
        state.dir = "";
      }
      apply();
    });
  }

  for (const button of resets) {
    button.addEventListener("click", () => {
      for (const g of groups) state[g] = "";
      state.q = search.value = "";
      state.sort = "";
      state.dir = "";
      apply();
      (button.closest("#empty") ? search : pills[0] || search).focus();
    });
  }

  search.form.addEventListener("submit", (event) => {
    event.preventDefault();
    if (pageQueries.has(root.dataset.view)) return;
    if (root.dataset.view === "about") setView("grid", true);
    apply();
  });
  let typing = 0;
  search.addEventListener("input", () => {
    if (pageQueries.has(root.dataset.view)) return;
    if (root.dataset.view === "about") setView("grid", true);
    state.q = search.value;
    showAll = false;
    if (topReset) topReset.hidden = !state.q && !groups.some((g) => state[g]) && !state.sort && !state.dir;
    clearTimeout(typing);
    typing = setTimeout(apply, fold(state.q).length < 3 ? 60 : 90);
  });
  search.addEventListener("focus", () => {
    if (!pageQueries.has(root.dataset.view)) loadIndex();
  });

  if (toggle) {
    toggle.addEventListener("click", () => {
      const open = toggle.getAttribute("aria-expanded") !== "true";
      toggle.setAttribute("aria-expanded", open);
      filters.classList.toggle("open", open);
    });
  }

  const viewButtons = main.querySelectorAll(".view button[data-view]");
  const navigation = document.querySelectorAll(".site-nav a");
  const cataloguePlaceholder = search.placeholder;
  let indexView = "grid";
  const indexTitle = main.dataset.title || document.title;
  function pageTitle(view) {
    const page = { about, shows, "help-needed": help }[view];
    return page?.dataset.title || indexTitle;
  }
  async function androidRelease(link) {
    try {
      const repo = new URL(link.href).pathname.split("/releases/")[0];
      const response = await fetch(`https://api.github.com/repos${repo}/releases/latest`, {
        credentials: "omit", referrerPolicy: "no-referrer"
      });
      if (!response.ok) return;
      const { tag_name: tag, assets } = await response.json();
      const apks = assets.filter(asset => asset.name.endsWith(".apk"));
      if (apks.length !== 1) return;
      const url = new URL(apks[0].browser_download_url);
      if (url.origin !== "https://github.com" || !url.pathname.startsWith(`${repo}/releases/download/`)) return;
      link.href = url.href;
      link.textContent = `Download the APK (${tag})`;
    } catch {
      // The latest release page remains available if GitHub's API is unreachable.
    }
  }
  const androidDownload = about?.querySelector("#android-download");
  let checkedRelease = false;
  function setView(view, push = false) {
    const previous = root.dataset.view;
    if (previous !== view) {
      if (pageQueries.has(previous)) pageQueries.set(previous, search.value);
      search.value = pageQueries.get(view) ?? state.q;
    }
    search.placeholder = view === "shows" ? "search bands, places, venues" : cataloguePlaceholder;
    root.dataset.view = view;
    if (view === "about" && androidDownload && !checkedRelease) {
      checkedRelease = true;
      androidRelease(androidDownload);
    }
    if (view === "shows") shows?.dispatchEvent(new Event("show"));
    const page = ["saved", "about", "help-needed", "shows"].includes(view) ? view : "index";
    if (page === "index") indexView = view;
    navigation.forEach(link => {
      if (link.dataset.page === page) link.setAttribute("aria-current", "page");
      else link.removeAttribute("aria-current");
    });
    viewButtons.forEach((b) => b.setAttribute("aria-pressed", b.dataset.view === view));
    document.title = pageTitle(view);
    if (push && about) {
      const url = new URL(view === "about" ? about.dataset.url : main.dataset.url, location.href);
      url.search = location.search;
      if (url.pathname !== location.pathname) {
        history.replaceState({ ...history.state, view: previous }, "", location.href);
        history.pushState({ view }, "", url);
        window.scrollTo(0, 0);
      } else {
        if (!/^#(?:grid|list|map|saved|about)$/.test(location.hash)) url.hash = location.hash;
        history.replaceState({ ...history.state, view }, "", url);
      }
    }
  }
  viewButtons.forEach((button) => button.addEventListener("click", () => {
    setView(button.dataset.view, true);
    apply();
    if (button.dataset.view !== "about") {
      try { localStorage.setItem("view", button.dataset.view); } catch (e) {}
    }
  }));
  setView(["list", "map", "saved", "about", "help-needed", "shows"].includes(root.dataset.view) ? root.dataset.view : "grid");
  document.addEventListener('saved:change', apply);

  const panel = document.getElementById("panel");
  const scrim = document.getElementById("scrim");
  const panelBody = panel.querySelector(".panel-body");
  const closeButton = panel.querySelector(".close");
  const prevButton = panel.querySelector(".prev");
  const nextButton = panel.querySelector(".next");
  let currentUrl = "";
  let wanted = "";
  const pages = new Map();
  const forms = new Map();

  let opener = null;

  function load(url) {
    if (!pages.has(url)) {
      const page = fetch(url)
        .then((response) => {
          if (!response.ok) throw new Error(response.status);
          return response.text();
        })
        .then((html) => {
          const doc = new DOMParser().parseFromString(html, "text/html");
          const profile = doc.querySelector(".profile");
          if (!profile) throw new Error("no profile");
          return { profile, title: doc.title };
        });
      page.catch(() => pages.delete(url));
      pages.set(url, page);
    }
    return pages.get(url);
  }

  async function open(url, push) {
    wanted = url;
    let page;
    try {
      page = forms.has(url) ? forms.get(url)() : await load(url);
    } catch (e) {
      // ?sheet keeps the band page from redirecting straight back here.
      if (wanted === url) location.href = url + "?sheet";
      return;
    }
    if (wanted !== url) return;
    panelBody.replaceChildren(forms.has(url) ? page.profile : document.importNode(page.profile, true));
    document.title = page.title;
    if (push) history.pushState({ panel: url, depth: ((history.state && history.state.depth) || 0) + 1 }, "", url);
    currentUrl = url;
    const current = bands.find((b) => b.el.href === url);
    bands.forEach((b) => b.el.classList.toggle("is-open", b === current));
    if (["help-needed", "shows"].includes(root.dataset.view)) {
      if (opener?.href !== url) opener = visible().find(link => link.href === url) || opener;
    } else if (current) opener = current.el;
    panel.hidden = scrim.hidden = false;
    bar.inert = main.inert = true;
    if (help) help.inert = main.inert;
    if (shows) shows.inert = main.inert;
    if (about) about.inert = true;
    root.classList.add("panel-open");
    panel.scrollTop = 0;
    syncNav();
    const heading = panel.querySelector("#profile-name");
    (heading || closeButton).focus({ preventScroll: true });
  }

  function visible() {
    if (["help-needed", "shows"].includes(root.dataset.view)) {
      // A band can appear in several releases or shows.
      const links = root.dataset.view === "shows"
        ? shows.querySelectorAll("article:not([hidden]) a.band")
        : help.querySelectorAll("section:not([hidden]) li:not([hidden]) a");
      const seen = new Set();
      return [...links].filter(link => {
        if (seen.has(link.href)) return false;
        seen.add(link.href);
        return true;
      });
    }
    return [...list.querySelectorAll("a.band:not([hidden])")];
  }

  function syncNav() {
    const rows = visible();
    const i = rows.findIndex((el) => el.href === currentUrl);
    prevButton.disabled = i <= 0;
    nextButton.disabled = i < 0 || i >= rows.length - 1;
  }

  function step(d) {
    const rows = visible();
    const target = rows[rows.findIndex((el) => el.href === (wanted || currentUrl)) + d];
    if (!target) return;
    opener = target;
    open(target.href, true);
  }

  panelBody.addEventListener("click", (event) => {
    const link = event.target.closest("a.partner");
    if (!link || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    open(link.href, true);
  });
  const randomButton = document.querySelector("#results-row .random");
  if (randomButton) randomButton.addEventListener("click", async () => {
    const rows = visible();
    if (!rows.length) return;
    opener = rows[Math.floor(Math.random() * rows.length)];
    const slug = new URL(opener.href).pathname.split("/").filter(Boolean).pop();
    await open(opener.href, true);
    if (window.screamoPlayer) window.screamoPlayer.play(slug);
  });
  prevButton.addEventListener("click", () => step(-1));
  nextButton.addEventListener("click", () => step(1));
  panel.addEventListener("keydown", (event) => {
    if (event.metaKey || event.ctrlKey || event.altKey || event.target.closest("input, textarea, select")) return;
    if (event.key === "j") { event.preventDefault(); step(1); }
    else if (event.key === "k") { event.preventDefault(); step(-1); }
  });

  function close() {
    wanted = "";
    if (panel.hidden) return;
    panel.hidden = scrim.hidden = true;
    bar.inert = main.inert = false;
    if (help) help.inert = main.inert;
    if (shows) shows.inert = main.inert;
    if (about) about.inert = false;
    root.classList.remove("panel-open");
    document.title = pageTitle(root.dataset.view);
    if (opener) {
      opener.classList.remove("is-open");
      // Browsers can reset focus after popstate restores the previous document state.
      const link = opener;
      requestAnimationFrame(() => {
        if (panel.hidden && link.isConnected) link.focus({ preventScroll: true });
      });
    }
  }

  function dismiss() {
    const depth = (history.state && history.state.panel && history.state.depth) || 0;
    if (depth > 0) history.go(-depth);
    else close();
  }
  window.catalogue = {
    open(link) { opener = link; open(link.href, true); },
    page: load,
    fold,
    show(url, build) { forms.set(url, build); open(url, true); },
    showsRecord(slug, key) { const hits = savedHits.get(slug); return !hits || hits.has(key); },
    order(positions) { custom = positions || null; apply(); },
  };
  list.addEventListener("click", (event) => {
    const link = event.target.closest("a.band, a.partner");
    if (!link || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    event.preventDefault();
    opener = link;
    open(link.href, true);
  });

  const prefetch = (event) => {
    const link = event.target.closest("a.band");
    if (link) load(link.href).catch(() => {});
  };
  list.addEventListener("pointerover", prefetch);
  list.addEventListener("focusin", prefetch);

  closeButton.addEventListener("click", dismiss);
  scrim.addEventListener("click", dismiss);

  window.addEventListener("popstate", (event) => {
    if (event.state && event.state.panel) open(event.state.panel, false);
    else {
      const closingPanel = !panel.hidden;
      close();
      if (location.pathname === help?.dataset.url) {
        setView("help-needed");
        search.value = new URLSearchParams(location.search).get("q") || "";
        help.dispatchEvent(new Event("show"));
      } else if (location.pathname === shows?.dataset.url) {
        setView("shows");
        search.value = new URLSearchParams(location.search).get("q") || "";
        shows.dispatchEvent(new Event("refresh"));
      } else if (about) {
        setView(location.pathname === about.dataset.url ? "about" : event.state?.view || "grid");
      }
      apply();
      if (!closingPanel && location.hash) document.getElementById(location.hash.slice(1))?.scrollIntoView();
    }
  });
  // Site links use the current document so the player's media keeps running.
  document.addEventListener("click", (event) => {
    const link = event.target.closest("a");
    if (!about || !link || event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey || link.hasAttribute("download") || (link.target && link.target !== "_self")) return;
    const url = new URL(link.href);
    if (url.origin !== location.origin) return;
    if (link.closest(".needs li, #shows .band") && url.pathname.startsWith(main.dataset.url + "bands/")) {
      event.preventDefault();
      window.catalogue.open(link);
      return;
    }
    const toShows = url.pathname === shows?.dataset.url;
    const toHelp = url.pathname === help?.dataset.url;
    if (toHelp && link.closest(".needs-tools")) return;
    const toAbout = url.pathname === about.dataset.url;
    const fromAbout = link.closest(".about, .site-nav") && url.pathname === main.dataset.url;
    if (!toShows && !toHelp && !toAbout && !fromAbout) return;
    event.preventDefault();
    close();
    const view = toShows ? "shows" : toHelp ? "help-needed" : link.dataset.page === "index" ? indexView : toAbout ? "about" : ["grid", "list", "map", "saved"].includes(url.hash.slice(1)) ? url.hash.slice(1) : "grid";
    history.replaceState({ ...history.state, view: root.dataset.view }, "", location.href);
    setView(view);
    if (link.dataset.page === "index") url.hash = view;
    if (toShows && search.value) url.searchParams.set("q", search.value);
    if (!toHelp && !toShows && location.pathname !== help?.dataset.url && location.pathname !== shows?.dataset.url) url.search = location.search;
    history.pushState({ view }, "", url);
    apply();
    if (toHelp) help.dispatchEvent(new Event("show"));
    const heading = (toShows ? shows : toHelp ? help : toAbout ? about : null)?.querySelector("h1");
    heading?.focus({ preventScroll: true });
    if (toAbout && url.hash) document.getElementById(url.hash.slice(1))?.scrollIntoView();
    else window.scrollTo(0, 0);
  });
  const arrival = params.get("open");
  const target = arrival && /^\/bands\/[\w%.\-]+\/$/.test(arrival) ? new URL(arrival, location.origin) : null;
  if (target && target.origin === location.origin) {
    history.replaceState(null, "", location.pathname);
    open(target.href, true);
  }
  const wordmark = document.querySelector(".wordmark");
  if (wordmark) {
    wordmark.addEventListener("click", (event) => {
      if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
      event.preventDefault();
      if (!panel.hidden) close();
      for (const g of groups) state[g] = "";
      state.q = search.value = "";
      state.sort = "";
      state.dir = "";
      setView("grid", true);
      history.replaceState(null, "", location.pathname);
      apply();
      window.scrollTo({ top: 0 });
    });
  }

  document.addEventListener("keydown", (event) => {
    if (event.key === "Escape" && !panel.hidden) {
      event.preventDefault();
      dismiss();
    } else if (event.key === "/" && !document.querySelector("dialog[open]") && panel.hidden && !event.target.closest("input, textarea, select, [contenteditable]")) {
      event.preventDefault();
      search.focus();
      search.select();
    }
  });

  apply();
})();
