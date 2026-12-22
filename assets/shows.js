(() => {
  const page = document.getElementById("shows");
  if (!page) return;
  const search = document.getElementById("q");
  search.addEventListener("input", () => {
    if (document.documentElement.dataset.view !== "shows") return;
    const url = new URL(location.href);
    if (search.value) url.searchParams.set("q", search.value);
    else url.searchParams.delete("q");
    history.replaceState(history.state, "", url);
    page.dispatchEvent(new Event("refresh"));
  });

  async function load() {
    try {
      if (page.dataset.content) {
        const response = await fetch(page.dataset.content);
        if (!response.ok) throw new Error();
        const template = document.createElement("template");
        template.innerHTML = await response.text();
        if (!template.content.querySelector("#show-query")) throw new Error();
        page.replaceChildren(template.content);
      }
    } catch {
      page.innerHTML = '<p>Could not load shows. <button class="reset">try again</button></p>';
      page.querySelector("button").onclick = load;
      return;
    }
    init();
  }

  if (document.documentElement.dataset.view === "shows") load();
  else page.addEventListener("show", load, { once: true });

  function distance(a, b) {
    const rad = Math.PI / 180;
    const lat = Math.sin((b.lat - a.lat) * rad / 2);
    const lon = Math.sin((b.lon - a.lon) * rad / 2);
    const h = lat * lat + Math.cos(a.lat * rad) * Math.cos(b.lat * rad) * lon * lon;
    return 12742 * Math.asin(Math.min(1, Math.sqrt(h)));
  }

  function init() {
    const field = page.querySelector("#show-query");
    const picker = page.querySelector(".show-picker");
    const options = page.querySelector(".show-options");
    const radius = page.querySelector(".show-radius");
    const minimum = Number(radius.querySelector("button").dataset.radius);
    const geo = page.querySelector(".show-geo");
    const empty = page.querySelector(".show-empty");
    const zoom = page.querySelector(".show-zoom");
    const shows = [...page.querySelectorAll(".show")];
    const fields = new Map();
    const countries = new Map();
    const names = { US: "United States", UK: "United Kingdom" };
    const fold = window.catalogue.fold;
    const preference = "shows-area";
    let selected = null;
    let range = minimum;
    let request = 0;
    let active = 0;

    // Refresh on local midnight and on return from a suspended tab.
    let today;
    let midnight;
    function refreshDates() {
      const now = new Date();
      const day = now.toLocaleDateString("sv-SE");
      if (day === today) return;
      today = day;
      countries.clear();
      for (const show of shows) {
        const { date, endDate, city, country, lat, lon } = show.dataset;
        if ((endDate || date) < today) {
          show.hidden = true;
          fields.delete(show);
          continue;
        }
        if (!countries.has(country)) {
          countries.set(country, { name: names[country] || country, country, cities: new Map(), count: 0 });
        }
        const group = countries.get(country);
        const key = fold(city);
        group.count++;
        if (!group.cities.has(key)) {
          group.cities.set(key, { name: city, country, lat: Number(lat), lon: Number(lon), count: 0 });
        }
        group.cities.get(key).count++;
        const bands = [...show.querySelectorAll(".band")].flatMap(band => band.dataset.names.split("|"));
        fields.set(show, [city, country, group.name, show.querySelector("strong").textContent, ...bands].map(fold));
      }
      if (selected?.country) selected = placeFor(selected.country, selected.cities ? null : selected.name) || selected;
      if (!options.hidden) suggest();
      clearTimeout(midnight);
      midnight = setTimeout(filter, now.setHours(24, 0, 0, 0) - Date.now() + 50);
    }

    function placeFor(country, city) {
      const group = countries.get(country);
      return city ? group?.cities.get(fold(city)) : group;
    }

    function saveArea() {
      try {
        if (!selected) return localStorage.removeItem(preference);
        const area = { range, country: selected.country };
        if (selected.current) {
          // Keep the approximate area, without storing the precise browser fix.
          area.point = { name: selected.name, lat: +selected.lat.toFixed(2), lon: +selected.lon.toFixed(2) };
        } else if (!selected.cities) {
          area.city = selected.name;
        }
        localStorage.setItem(preference, JSON.stringify(area));
      } catch {
        // Filtering still works with browser storage disabled.
      }
    }

    function restoreArea() {
      try {
        const saved = JSON.parse(localStorage.getItem(preference));
        if (!saved) return;
        const point = saved.point;
        if (point && typeof point.name === "string" && Number.isFinite(point.lat) && Number.isFinite(point.lon)
            && Math.abs(point.lat) <= 90 && Math.abs(point.lon) <= 180) {
          selected = { ...point, current: true };
        } else {
          selected = placeFor(saved.country, saved.city);
        }
        if (!selected) return;
        if ([...radius.querySelectorAll("button")].some(b => Number(b.dataset.radius) === saved.range)) {
          range = saved.range;
        }
        closePicker();
      } catch {
        // Ignore inaccessible or outdated preferences.
      }
    }

    function filter() {
      refreshDates();
      const terms = search.value.trim().replace(/^the\s+/i, "").split(/\s+/).map(fold).filter(Boolean);
      const nearby = selected && !selected.cities;
      radius.hidden = !nearby;
      for (const button of radius.querySelectorAll("button")) {
        button.setAttribute("aria-pressed", Number(button.dataset.radius) === range);
      }
      let month = "";
      for (const show of shows) {
        if (!fields.has(show)) continue;
        const { date, country } = show.dataset;
        const outside = nearby ? distance(selected, show.dataset) > range : selected && country !== selected.country;
        show.hidden = outside || !terms.every(term => fields.get(show).some(field => field.includes(term)));
        if (show.hidden) continue;
        const key = date.slice(0, 7);
        show.querySelector("h2").hidden = key === month;
        month = key;
      }
      empty.hidden = !!month;
      empty.textContent = terms.length ? "No matching shows." : nearby ? `No shows within ${range} km.` : "No upcoming shows.";
    }

    function cancelLocation() {
      request++;
      geo.disabled = false;
    }

    function closePicker() {
      options.hidden = true;
      field.value = selected?.name || "";
    }

    function select(place) {
      cancelLocation();
      selected = place;
      if (!place) range = minimum;
      saveArea();
      closePicker();
      filter();
    }

    radius.addEventListener("click", event => {
      const button = event.target.closest("[data-radius]");
      if (!button) return;
      range = Number(button.dataset.radius);
      saveArea();
      filter();
    });

    function option(place) {
      const item = document.createElement("li");
      const button = document.createElement("button");
      button.className = "cpick";
      button.textContent = place.name;
      const count = document.createElement("span");
      count.className = "n";
      count.textContent = place.count;
      button.append(count);
      button.setAttribute("aria-pressed", place === selected);
      button.onclick = () => {
        select(place);
        field.blur();
      };
      item.append(button);
      return item;
    }

    function highlight() {
      const buttons = options.querySelectorAll("button");
      buttons.forEach((button, index) => button.classList.toggle("current", index === active));
      buttons[active]?.scrollIntoView({ block: "nearest" });
    }

    const alphabetical = (a, b) => a.name.localeCompare(b.name);
    function suggest() {
      const query = selected?.current && field.value === selected.name ? "" : fold(field.value);
      options.replaceChildren();
      active = 0;
      const groups = [];
      for (const country of countries.values()) {
        const aliases = [country.name, country.country];
        if (country.country === "US") aliases.push("USA");
        if (country.country === "UK") aliases.push("GB");
        const match = aliases.some(name => fold(name).includes(query));
        const cities = [...country.cities.values()].filter(city => match || fold(city.name).includes(query));
        if (!cities.length) continue;
        const exact = aliases.some(name => fold(name) === query);
        groups.push({ country, cities, match, exact });
      }
      groups.sort((a, b) => Number(b.exact) - Number(a.exact) || alphabetical(a.country, b.country));
      for (const { country, cities, match } of groups) {
        if (!options.childElementCount && !match) active = 1;
        const group = option(country);
        const list = document.createElement("ul");
        for (const city of cities.sort(alphabetical)) list.append(option(city));
        group.append(list);
        options.append(group);
      }
      options.hidden = !options.childElementCount;
      highlight();
    }

    field.addEventListener("focus", () => {
      field.select();
      suggest();
    });
    field.addEventListener("click", () => { if (options.hidden) suggest(); });
    field.addEventListener("input", () => {
      cancelLocation();
      if (field.value) suggest();
      else select(null);
    });
    picker.querySelector(".show-clear").onclick = () => select(null);
    options.addEventListener("mousedown", event => event.preventDefault());
    picker.addEventListener("focusout", event => {
      if (!picker.contains(event.relatedTarget)) closePicker();
    });
    picker.addEventListener("keydown", event => {
      if (event.key === "Escape") {
        event.preventDefault();
        closePicker();
        field.blur();
      }
      if (options.hidden || event.target !== field) return;
      const buttons = options.querySelectorAll("button");
      if (event.key === "Enter") buttons[active]?.click();
      if (event.key === "ArrowDown" || event.key === "ArrowUp") {
        event.preventDefault();
        active = Math.max(0, Math.min(buttons.length - 1, active + (event.key === "ArrowDown" ? 1 : -1)));
        highlight();
      }
    });

    let lastFix;
    let placeIndex;
    function loadPlaces() {
      if (!placeIndex) {
        placeIndex = fetch(geo.dataset.places)
          .then(response => {
            if (!response.ok) throw new Error();
            return response.json();
          })
          .catch(() => { placeIndex = null; });
      }
      return placeIndex;
    }

    async function browserLocation({ coords, timestamp }) {
      const point = {
        lat: coords.latitude,
        lon: coords.longitude,
        name: coords.latitude.toFixed(2) + ", " + coords.longitude.toFixed(2),
        current: true,
        timestamp,
      };
      lastFix = point;
      cancelLocation();
      selected = point;
      saveArea();
      closePicker();
      filter();

      try {
        const index = await loadPlaces();
        if (!index || selected !== point) return;
        const { regions } = index;
        // A coarse network fix can cover several towns. Avoid naming one as the user's location.
        const regional = coords.accuracy > 10000;
        let nearest = 25;
        let label;
        const countries = new Intl.DisplayNames(["en"], { type: "region" });
        for (const [code, region, towns] of regions) {
          for (const [lat, lon, name] of towns) {
            if (Math.abs(lat - point.lat) > 0.25) continue;
            const km = distance(point, { lat, lon });
            if (km >= nearest) continue;
            nearest = km;
            const parts = [region, countries.of(code)];
            if (!regional) parts.unshift(name);
            label = [...new Set(parts.filter(Boolean))].join(", ");
          }
        }
        if (!label) return;
        point.name = regional || (nearest < 2 && coords.accuracy <= 1000) ? label : "near " + label;
        saveArea();
        if (document.activeElement !== field) field.value = point.name;
      } catch {
        // The coordinates and filtering remain usable if the place index is unavailable.
      }
    }

    geo.onclick = () => {
      const recent = lastFix && Date.now() - lastFix.timestamp < 60000;
      if (recent) select(lastFix);
      const id = ++request;
      geo.disabled = !recent;
      function fail(error) {
        if (id !== request) return;
        cancelLocation();
        if (recent && error.code !== 1) return;
        if (error.code === 1) {
          lastFix = null;
          if (selected?.current) select(null);
        }
        if (document.documentElement.dataset.view === "shows") {
          field.value = "";
          field.focus();
        }
      }
      if (!navigator.geolocation) return fail({ code: 2 });
      loadPlaces();
      // Firefox may spend tens of seconds waiting for the OS before its network fallback succeeds.
      try {
        navigator.geolocation.getCurrentPosition(position => {
          if (id !== request) return;
          browserLocation(position);
        }, fail, { timeout: 90000, maximumAge: recent ? 0 : 60000 });
      } catch {
        fail({ code: 2 });
      }
    };

    page.addEventListener("click", event => {
      const flyer = event.target.closest(".show-flyer");
      if (!flyer) return;
      zoom.querySelector("img").src = flyer.querySelector("img").src;
      zoom.showModal();
    });
    zoom.onclick = () => zoom.close();
    page.addEventListener("error", event => {
      event.target.closest(".show-flyer")?.remove();
    }, true);
    document.addEventListener("visibilitychange", () => { if (!document.hidden) filter(); });
    page.addEventListener("show", filter);
    page.addEventListener("refresh", filter);
    refreshDates();
    restoreArea();
    filter();
  }
})();
