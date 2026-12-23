(function () {
  "use strict";
  if (window.screamoPlayer) return;

  var script = document.currentScript;
  var SRC = new URL((script && script.getAttribute("data-bands")) || "/search.json", location.href).href;
  var PROFILES = new URL((script && script.getAttribute("data-profiles")) || "bands/", new URL(".", SRC)).href;
  var KEY = "screamo-player";
  var KEY_OPEN = "screamo-player-open";
  var YT_FAIL = { 2: 1, 5: 1, 100: 1, 101: 1, 150: 1, 153: 1 };
  var KIND = { session: "session", full_set: "full set", live_song: "live song" };
  var ID = /^[\w-]{6,64}$/;
  var root = document.documentElement;

  var bySlug = null;
  var loading = null;
  var legacy = false;
  var band = null;
  var queue = [];
  var pos = -1;
  var ui = null;
  var yt = null;
  var ytOk = false;
  var ytApi = null;
  var seq = 0;
  var expanded = read(KEY_OPEN) === "1";
  var basePad = null;
  var baseInline = "";
  var observer = null;
  var ticker = null;
  var dragging = false;
  var trackBase = 0;   // a video with a timed list: the slider and the clock follow the playing track, not the whole video
  var trackSpan = 0;

  var ICON = {
    prev: '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M3 2h2v12H3zM14 2v12L6 8z"/></svg>',
    next: '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M11 2h2v12h-2zM2 2v12l8-6z"/></svg>',
    play: '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M4 2v12l10-6z"/></svg>',
    pause: '<svg viewBox="0 0 16 16" aria-hidden="true" focusable="false"><path d="M3 2h4v12H3zM9 2h4v12H9z"/></svg>'
  };

  function read(k) {
    try { return window.localStorage.getItem(k); } catch (e) { return null; }
  }
  function write(k, v) {
    try {
      if (v == null) window.localStorage.removeItem(k);
      else window.localStorage.setItem(k, v);
    } catch (e) {}
  }
  var files = {};
  function index(url, fresh) {
    if (fresh) delete files[url];
    if (!files[url]) {
      // "no-cache": ask the server whether the list changed, so a copy the browser kept is never played from after new bands were added.
      files[url] = fetch(url, { credentials: "same-origin", cache: fresh ? "reload" : "no-cache" }).then(function (r) {
        if (!r.ok) throw new Error("bands " + r.status);
        return r.json();
      });
      files[url].catch(function () { delete files[url]; });
    }
    return files[url];
  }

  var readBands = index;   // play() has a parameter called index

  function load() {
    if (loading) return loading;
    loading = index(SRC)
      .then(function (data) {
        var list = Array.isArray(data) ? data : (data && data.bands) || [];
        var map = new Map();
        var anyEmbed = false;
        list.forEach(function (b) {
          if (!b || !b.slug) return;
          map.set(String(b.slug), b);
          (b.releases || []).forEach(function (r) {
            if (r && r.listen && r.listen.embed) anyEmbed = true;
          });
        });
        legacy = !anyEmbed;
        bySlug = map;
        return map;
      });
    loading.catch(function () { loading = null; });
    return loading;
  }

  function fromUrl(u) {
    try {
      var x = new URL(u);
      var h = x.hostname.replace(/^(www|m|music)\./, "");
      if (h === "youtu.be") {
        var id = x.pathname.slice(1).split("/")[0];
        return ID.test(id) ? { type: "youtube", video: id } : null;
      }
      if (h !== "youtube.com" && h !== "youtube-nocookie.com") return null;
      var v = x.searchParams.get("v");
      var list = x.searchParams.get("list");
      if (v && ID.test(v)) return { type: "youtube", video: v };
      if (list && ID.test(list)) return { type: "youtube", playlist: list };
      var m = x.pathname.match(/^\/embed\/([\w-]+)/);
      if (m && ID.test(m[1])) return { type: "youtube", video: m[1] };
    } catch (e) {}
    return null;
  }

  function embedOf(r) {
    var l = r && r.listen;
    if (!l || !l.url) return null;
    var e = l.embed;
    if (e && e.type === "archive" && /^[a-zA-Z0-9][\w.-]{0,99}$/.test(e.item) && Array.isArray(e.files) && e.files.length && e.files.length <= 500) {
      var valid = e.files.every(function (f) {
        return typeof f === "string" && /\.(mp3|ogg|flac|m4a)$/i.test(f) && !f.split("/").some(function (part) { return part === "." || part === ".."; });
      });
      if (valid) return { type: "archive", item: e.item, files: e.files.slice() };
    }
    if (e && e.type === "bandcamp" && /^\d+$/.test(String(e.album))) return { type: "bandcamp", album: String(e.album), track: String(e.track || "") };
    if (e && e.type === "bandcamp" && !e.album && /^\d+$/.test(String(e.track))) return { type: "bandcamp", album: "", track: String(e.track) };   // a single: the track alone
    if (e && e.type === "youtube" && Array.isArray(e.videos)) {
      var ids = e.videos.filter(function (v) { return ID.test(v); });
      if (ids.length > 1) return { type: "youtube", video: ids[0], videos: ids };
    }
    if (e && e.type === "youtube" && e.video && ID.test(e.video)) return { type: "youtube", video: e.video };
    if (e && e.type === "youtube" && e.playlist && ID.test(e.playlist)) return { type: "youtube", playlist: e.playlist };
    if (!e && legacy && l.platform === "youtube") return fromUrl(l.url);
    return null;
  }
  function liveFor(b) {
    var q = [];
    (b.live || []).forEach(function (v, i) {
      var e = v && v.url && v.embed;
      if (!e || e.type !== "youtube" || !ID.test(e.video)) return;
      var r = { title: v.title || "live video", year: v.year, type: KIND[v.kind] || "", listen: { url: v.url } };
      q.push({ i: i, live: true, r: r, e: { type: "youtube", video: e.video } });
    });
    return q;
  }

  function queueFor(b, live) {
    if (live) return liveFor(b);
    var q = [];
    (b.releases || []).forEach(function (r, i) {
      var e = embedOf(r);
      if (e) q.push({ i: i, r: r, e: e });
    });
    return q;
  }

  function locate(slug, index, live) {
    var b = bySlug && bySlug.get(String(slug));
    if (!b) return null;
    var q = queueFor(b, live);
    if (!q.length) return null;
    var p = 0;
    if (index != null && index !== "") {
      var n = Number(index);
      p = -1;
      for (var k = 0; k < q.length; k++) if (q[k].i === n) p = k;
    }
    return p < 0 ? null : { band: b, queue: q, pos: p };
  }

  function outUrl(slug, index, live) {
    var b = bySlug && bySlug.get(String(slug));
    if (!b) return null;
    if (live) {
      var v = (b.live || [])[Number(index)];
      return v && v.url ? v.url : null;
    }
    var rels = b.releases || [];
    if (index != null && index !== "") {
      var r = rels[Number(index)];
      return r && r.listen && r.listen.url ? r.listen.url : null;
    }
    for (var i = 0; i < rels.length; i++) if (rels[i] && rels[i].listen && rels[i].listen.url) return rels[i].listen.url;
    return null;
  }
  function profileUrl(slug) {
    return PROFILES + encodeURIComponent(slug) + "/";
  }

  function openProfile(event) {
    if (event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    var link = window.catalogue && band && document.querySelector('a.band[href$="/bands/' + band.slug + '/"]');
    if (!link) return;
    event.preventDefault();
    window.catalogue.open(link);
  }

  function openOut(slug, index, live) {
    var u = outUrl(slug, index, live);
    if (u) window.open(u, "_blank", "noopener");
  }

  function el(tag, cls, html) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    if (html != null) n.innerHTML = html;
    return n;
  }

  function btn(cls, label, html) {
    var b = el("button", "sxp-btn " + cls, html);
    b.type = "button";
    if (label) b.setAttribute("aria-label", label);
    return b;
  }

  function build() {
    if (ui) return ui;
    var bar = el("section", "sxp");
    bar.setAttribute("aria-label", "player");
    bar.hidden = true;
    var embed = el("div", "sxp-embed");
    embed.id = "sxp-embed";
    var frame = el("div", "sxp-frame");
    embed.appendChild(frame);

    var main = el("div", "sxp-main");
    var bc = el("div", "sxp-bcslot");
    var meta = el("div", "sxp-meta");
    var line = el("p", "sxp-line");
    line.setAttribute("aria-live", "polite");
    line.setAttribute("aria-atomic", "true");
    var title = el("span", "sxp-title");
    var name = el("a", "sxp-band");
    name.addEventListener("click", openProfile);
    line.appendChild(title);
    line.appendChild(document.createTextNode(" "));
    line.appendChild(name);
    var msg = el("p", "sxp-msg");
    msg.hidden = true;
    meta.appendChild(line);
    meta.appendChild(msg);

    var seek = el("div", "sxp-seek");
    var toggle = btn("sxp-toggle", "play", ICON.play);
    var range = el("input", "sxp-range");
    range.type = "range";
    range.min = "0";
    range.max = "0";
    range.step = "1";
    range.value = "0";
    range.disabled = true;
    range.setAttribute("aria-label", "seek");
    var times = el("span", "sxp-times");
    var cur = el("span", "sxp-time sxp-cur", "0:00");
    var dur = el("span", "sxp-time sxp-dur", "0:00");
    times.appendChild(cur);
    times.appendChild(document.createTextNode(" / "));
    times.appendChild(dur);
    var track = el("span", "sxp-track");
    var tprev = btn("sxp-tprev", "previous track", ICON.prev);
    var tnext = btn("sxp-tnext", "next track", ICON.next);
    [toggle, range, times, track, tprev, tnext].forEach(function (n) { seek.appendChild(n); });
    main.appendChild(bc);
    main.appendChild(meta);
    main.appendChild(seek);
    var list = el("ol", "sxp-list");
    list.hidden = true;
    list.addEventListener("click", function (ev) {
      var n = ev.target && ev.target.closest ? ev.target.closest("[data-row]") : null;
      if (n) rowGo(Number(n.getAttribute("data-row")));
    });
    main.appendChild(list);

    var side = el("div", "sxp-side");
    var sub = el("p", "sxp-sub");
    var info = el("span", "sxp-info");
    var hint = el("span", "sxp-hint");
    var out = el("a", "sxp-out");
    out.target = "_blank";
    out.rel = "noopener";
    var side2 = el("a", "sxp-band-side");
    side2.addEventListener("click", openProfile);
    var subline = el("span", "sxp-subline");
    subline.appendChild(info);
    subline.appendChild(out);
    subline.appendChild(hint);
    sub.appendChild(side2);
    sub.appendChild(subline);
    var ctrl = el("div", "sxp-ctrl");
    var prev = btn("sxp-prev", "previous release", ICON.prev);
    var next = btn("sxp-next", "next release", ICON.next);
    var more = btn("sxp-more", null, "");
    more.setAttribute("aria-controls", embed.id);
    var close = btn("sxp-close", "close player", "\u00d7");
    [prev, next, more, close].forEach(function (b) { ctrl.appendChild(b); });
    side.appendChild(sub);
    side.appendChild(ctrl);

    bar.appendChild(embed);
    bar.appendChild(main);
    bar.appendChild(side);

    var resume = el("div", "sxp-resume");
    resume.hidden = true;
    var rplay = btn("sxp-rplay", null, "");
    var rx = btn("sxp-rx", "dismiss", "\u00d7");
    resume.appendChild(rplay);
    resume.appendChild(rx);

    prev.addEventListener("click", function () { if (prev.getAttribute("aria-disabled") !== "true") api.prev(); });
    next.addEventListener("click", function () { if (next.getAttribute("aria-disabled") !== "true") api.next(); });
    toggle.addEventListener("click", togglePlay);
    more.addEventListener("click", function () { setExpanded(!expanded); });
    close.addEventListener("click", function () { api.close(); });
    rplay.addEventListener("click", function () {
      var s = saved();
      if (!s) return hideResume();
      play(s.slug, s.index, s.live).then(function (ok) { if (!ok) { write(KEY, null); hideResume(); } }, hideResume);
    });
    rx.addEventListener("click", function () { write(KEY, null); hideResume(); });
    range.addEventListener("input", function () {
      dragging = true;
      showTime(Number(range.value), Number(range.max));
    });
    range.addEventListener("change", function () {
      dragging = false;
      seekSlider(Number(range.value));
    });
    range.addEventListener("blur", function () { dragging = false; });
    range.addEventListener("keydown", function (ev) {
      var step = { ArrowLeft: -5, ArrowDown: -5, ArrowRight: 5, ArrowUp: 5, PageDown: -30, PageUp: 30 }[ev.key];
      var d = Number(range.max);
      var t = Number(range.value);
      if (step) t += step;
      else if (ev.key === "Home") t = 0;
      else if (ev.key === "End") t = d;
      else return;
      ev.preventDefault();
      seekSlider(t);
    });
    tprev.addEventListener("click", function () { trackStep(-1); });
    tnext.addEventListener("click", function () { trackStep(1); });

    document.body.appendChild(bar);
    document.body.appendChild(resume);

    if (window.ResizeObserver) {
      var ro = new ResizeObserver(pad);
      ro.observe(bar);
      ro.observe(resume);
    }
    window.addEventListener("resize", pad);

    ui = { bar: bar, embed: embed, frame: frame, bc: bc, msg: msg, name: name, title: title, info: info, hint: hint, out: out,
      prev: prev, name2: side2, toggle: toggle, next: next, more: more, close: close, resume: resume, rplay: rplay,
      seek: seek, list: list, rows: [], range: range, cur: cur, dur: dur, track: track, tprev: tprev, tnext: tnext };
    return ui;
  }

  function pad() {
    var b = document.body;
    if (!b || !ui) return;
    var shown = !ui.bar.hidden ? ui.bar : !ui.resume.hidden ? ui.resume : null;
    var h = 0;
    if (shown) h = Math.ceil(shown.offsetHeight + (parseFloat(getComputedStyle(shown).bottom) || 0));
    if (h > 0) {
      if (basePad === null) {
        baseInline = b.style.paddingBottom;
        b.style.paddingBottom = "";
        basePad = parseFloat(getComputedStyle(b).paddingBottom) || 0;
      }
      b.style.paddingBottom = basePad + h + "px";
      root.classList.add("player-open");
      root.style.setProperty("--player-offset", h + "px");
    } else if (basePad !== null) {
      b.style.paddingBottom = baseInline;
      basePad = null;
      root.classList.remove("player-open");
      root.style.removeProperty("--player-offset");
    }
  }

  function hex(prop, fallback) {
    var t = document.createElement("span");
    t.style.color = "var(" + prop + ")";
    t.style.display = "none";
    ui.bar.appendChild(t);
    var c = getComputedStyle(t).color;
    t.remove();
    var m = c && c.match(/rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)/);
    if (!m) return fallback;
    return [m[1], m[2], m[3]].map(function (v) { return ("0" + Number(v).toString(16)).slice(-2); }).join("");
  }

  function setExpanded(v, quiet) {
    expanded = !!v;
    if (!quiet) write(KEY_OPEN, expanded ? "1" : null);
    if (!ui) return;
    ui.bar.classList.toggle("sxp-open", expanded);
    if (expanded && queue[pos] && queue[pos].cue) revealCue();
    ui.more.setAttribute("aria-expanded", String(expanded));
    labelMore();
    pad();
  }

  function revealCue() {
    var active = ui.list.querySelector(".sxp-on");
    if (active) ui.list.scrollTop = Math.max(0, active.offsetTop - 34);
  }

  function labelMore() {
    ui.more.textContent = expanded ? "collapse" : "expand";
    ui.more.setAttribute("aria-label", expanded ? "Collapse player" : "Expand player");
  }

  function setState(s) {
    ui.bar.setAttribute("data-sxp-state", s);
    var playing = s === "playing" || s === "buffering";
    ui.toggle.innerHTML = playing ? ICON.pause : ICON.play;
    ui.toggle.setAttribute("aria-label", playing ? "pause" : "play");
    ui.toggle.setAttribute("aria-disabled", String(s === "error" || s === "loading"));
    document.querySelectorAll("[data-play-band][data-playing]").forEach(function (n) { n.setAttribute("data-playing", s); });
  }

  function showSource(item, loading) {
    var a = el("a", null, "open on " + item.e.type + " \u2197");
    a.href = item.cue ? cueUrl(item.cue) : item.r.listen.url;
    a.target = "_blank";
    a.rel = "noopener";
    ui.msg.textContent = loading ? "loading track... " : "can't play here \u2014 ";
    ui.msg.appendChild(a);
    ui.msg.hidden = false;
  }

  function showMsg(item) {
    showSource(item, false);
    setState("error");
  }

  function clock(t) {
    t = Math.max(0, Math.floor(t || 0));
    var h = Math.floor(t / 3600);
    var m = Math.floor((t % 3600) / 60);
    var s = ("0" + (t % 60)).slice(-2);
    return h ? h + ":" + ("0" + m).slice(-2) + ":" + s : m + ":" + s;
  }

  function showTime(t, d) {
    ui.cur.textContent = clock(t);
    ui.dur.textContent = clock(d);
    ui.range.style.setProperty("--sxp-p", (d > 0 ? Math.min(100, (t / d) * 100) : 0) + "%");
    ui.range.setAttribute("aria-valuetext", clock(t) + " of " + clock(d));
  }

  function resetSeek() {
    dragging = false;
    trackBase = trackSpan = 0;
    ui.range.max = "0";
    ui.range.value = "0";
    ui.range.disabled = true;
    ui.track.textContent = "";
    ui.tprev.hidden = ui.tnext.hidden = true;
    showTime(0, 0);
  }

  // Absolute time in the video (a row, the saved position).
  function seekTo(t) {
    if (!yt || !ytOk) return;
    var d = 0;
    try { d = yt.getDuration() || 0; } catch (e) {}
    t = Math.max(0, d ? Math.min(d, t) : t);
    try { yt.seekTo(t, true); } catch (e) { return; }
    if (trackSpan) {
      ui.range.value = String(Math.max(0, Math.min(trackSpan, t - trackBase)));
      showTime(Number(ui.range.value), trackSpan);
    } else {
      ui.range.value = String(t);
      showTime(t, Number(ui.range.max) || 0);
    }
  }

  // A position on the slider: inside the playing track when the video has a timed list, else in the video.
  function seekSlider(t) {
    var max = Number(ui.range.max) || 0;
    t = Math.max(0, Math.min(max, t));
    seekTo(trackSpan ? trackBase + t : t);
  }

  function cueUrl(row) {
    return "https://www.youtube.com/watch?v=" + encodeURIComponent(row.v) + "&t=" + Number(row.s) + "s";
  }

  // A timed split can have several videos, each with its own clock starting at zero.
  function rowsOf(item) {
    var l = item && (item.e.type === "youtube" || item.e.type === "archive") && item.r.listen;
    var t = l && l.tracks;
    if (!t || t.length < 2) return null;
    // Keep external cues visible in the list, but skip them in transport controls.
    if (!item.e.videos || !t[0].v) return t;
    if (!l.rows) l.rows = t.filter(function (r) {
      return item.e.videos.indexOf(r.v) !== -1;
    });
    return l.rows.length ? l.rows : null;
  }

  function byTime(rows) {
    return rows[0].s != null;
  }

  function rowAt(rows, t) {
    if (!byTime(rows)) {
      var i = -1;
      try { i = yt.getPlaylistIndex(); } catch (e) {}
      return i > -1 && i < rows.length ? i : 0;
    }
    var at = 0;
    for (var k = 0; k < rows.length; k++) {
      if (rows[k].v && rows[k].v !== queue[pos].video) continue;
      if (rows[k].s <= t + 0.5) at = k;
    }
    return at;
  }

  function rowSpan(rows, i, total) {
    var r = rows[i];
    if (r.v || !byTime(rows)) return r.n || 0;
    var end = rows[i + 1] ? rows[i + 1].s : total;
    return end > r.s ? end - r.s : 0;
  }

  // The list under the controls, as Bandcamp lists a record: number, title, length; the playing row shows 0:17 / 0:42.
  function renderList(item) {
    var rows = rowsOf(item);
    ui.list.textContent = "";
    ui.rows = [];
    ui.bar.classList.toggle("sxp-rows", !!rows);
    ui.list.hidden = !rows;
    markedRow = "";
    if (!rows) return;
    var all = item.r.listen.tracks;
    var heads = all.filter(function (r, i) { return r.d && (i === 0 || all[i - 1].d !== r.d); }).length;
    ui.bar.style.setProperty("--sxp-list-h", (112 + all.length * 35 + heads * 28) + "px");
    var side = "";
    all.forEach(function (r, i) {
      if (r.d && r.d !== side) {
        side = r.d;
        ui.list.appendChild(el("li", "sxp-sideh", side.length === 1 ? "side " + side : side));
      }
      var li = el("li", "sxp-row");
      var external = r.v && item.e.videos && item.e.videos.indexOf(r.v) === -1;
      var b = el(external ? "a" : "button", "sxp-rowbtn");
      if (external) {
        b.href = cueUrl(r);
        b.target = "_blank";
        b.rel = "noopener";
      } else {
        b.type = "button";
        b.setAttribute("data-row", String(ui.rows.length));
      }
      var no = el("span", "sxp-no", (i + 1) + ".");
      var nm = el("span", "sxp-nm", r.t + (external ? " (YouTube)" : ""));
      var tm = el("span", "sxp-rt", byTime(rows) && !r.v ? "" : clock(r.n));
      [no, nm, tm].forEach(function (n) { b.appendChild(n); });
      li.appendChild(b);
      ui.list.appendChild(li);
      if (!external) ui.rows.push({ li: li, time: tm });
    });
    filled = false;
  }

  var markedRow = "";
  var filled = false;

  function fillLengths(rows, total) {
    if (filled || !total || !byTime(rows)) return;
    filled = true;
    rows.forEach(function (r, i) { ui.rows[i].time.textContent = clock(rowSpan(rows, i, total)); ui.rows[i].len = rowSpan(rows, i, total); });
  }

  function markRow(item, rows, i, within, span) {
    ui.rows.forEach(function (r, k) {
      var on = k === i;
      if (r.li.classList.contains("sxp-on") !== on) r.li.classList.toggle("sxp-on", on);
      if (!on && r.shown) { r.time.textContent = r.rest || ""; r.shown = false; }
    });
    var cur = ui.rows[i];
    if (cur) {
      if (cur.rest === undefined) cur.rest = cur.time.textContent;
      cur.time.textContent = clock(within) + " / " + clock(span);
      cur.shown = true;
    }
    var key = band.slug + ":" + item.i + ":" + i;
    if (key === markedRow) return;
    if (rows[i].v) {
      item.cue = rows[i];
      if (ui.bar.getAttribute("data-sxp-state") === "playing") ui.msg.hidden = true;
      if (expanded) revealCue();
    }
    markedRow = key;
    document.querySelectorAll("[data-play-band][data-start], [data-play-band][data-track]").forEach(function (n) {
      var same = n.getAttribute("data-play-band") === band.slug && Number(n.getAttribute("data-play-release")) === item.i;
      var on = same && (n.hasAttribute("data-start") ? Number(n.getAttribute("data-start")) === rows[i].s : Number(n.getAttribute("data-track")) === i);
      if (on) n.setAttribute("aria-current", "true"); else n.removeAttribute("aria-current");
    });
  }

  function rowGo(i) {
    var item = queue[pos];
    var rows = rowsOf(item);
    if (!rows || !rows[i]) return;
    if (rows[i].v) {
      item.cue = rows[i];
      showSource(item, true);
      if (rows[i].v !== item.video || !ytOk || ui.bar.getAttribute("data-sxp-state") === "error") {
        startRow = i;
        resetSeek();
        setState("loading");
        mountYouTube(item);
        return;
      }
    }
    if (!yt || !ytOk) { wantRow = i; return; }
    try {
      if (byTime(rows)) { seekTo(rows[i].s); yt.playVideo(); }
      else yt.playVideoAt(i);
    } catch (e) {}
  }

  var wantRow = null;   // a row picked before the player was ready

  function trackStep(dir) {
    var btnEl = dir < 0 ? ui.tprev : ui.tnext;
    if (!yt || !ytOk || btnEl.getAttribute("aria-disabled") === "true") return;
    var rows = rowsOf(queue[pos]);
    if (rows) {
      var now = 0;
      try { now = yt.getCurrentTime() || 0; } catch (e) {}
      var i = rowAt(rows, now);
      var within = byTime(rows) ? now - rows[i].s : now;
      if (dir < 0) {
        if (within > 3 || i === 0) { if (byTime(rows)) { seekTo(rows[i].s); } else { try { yt.seekTo(0, true); } catch (e) {} } try { yt.playVideo(); } catch (e) {} }
        else rowGo(i - 1);
      } else if (i < rows.length - 1) rowGo(i + 1);
      return;
    }
    try { if (dir < 0) yt.previousVideo(); else yt.nextVideo(); } catch (e) {}
  }

  function tick() {
    var item = queue[pos];
    if (!yt || !ytOk || !item || (item.e.type !== "youtube" && item.e.type !== "archive") || typeof yt.getDuration !== "function") return;
    var d = 0, t = 0;
    try { d = yt.getDuration() || 0; t = yt.getCurrentTime() || 0; } catch (e) { return; }
    ui.range.disabled = !(d > 0);
    var rows0 = rowsOf(item);
    var timed0 = rows0 && byTime(rows0);
    if (timed0) fillLengths(rows0, d);
    var at0 = timed0 ? rowAt(rows0, t) : 0;
    var span0 = timed0 ? rowSpan(rows0, at0, d) : 0;
    trackBase = span0 > 0 ? rows0[at0].s : 0;
    trackSpan = span0 > 0 ? span0 : 0;
    if (!dragging) {
      if (trackSpan) {
        var rel = Math.max(0, Math.min(trackSpan, t - trackBase));
        ui.range.max = String(Math.floor(trackSpan));
        ui.range.value = String(rel);
        showTime(rel, trackSpan);
      } else {
        ui.range.max = String(Math.floor(d));
        ui.range.value = String(Math.min(t, d));
        showTime(t, d);
      }
    }
    var rows = rowsOf(item);
    if (rows) {
      var at = rowAt(rows, t);
      var timed = byTime(rows);
      fillLengths(rows, d);
      var within = timed ? t - rows[at].s : t;
      var span = timed ? rowSpan(rows, at, d) : (rows[at].n || d);
      var all = item.r.listen.tracks;
      var number = rows[at].v ? all.indexOf(rows[at]) : at;
      ui.track.textContent = (number + 1) + "/" + all.length + " " + rows[at].t;
      ui.track.title = rows[at].t;
      ui.tprev.hidden = ui.tnext.hidden = false;
      ui.tprev.setAttribute("aria-disabled", String(!(within > 1 || at > 0)));
      ui.tnext.setAttribute("aria-disabled", String(at >= rows.length - 1));
      markRow(item, rows, at, within, span);
    } else if (item.e.playlist || item.e.videos) {
      var list = null, i = -1;
      try { list = yt.getPlaylist(); i = yt.getPlaylistIndex(); } catch (e) {}
      var n = list ? list.length : 0;
      ui.track.textContent = n && i > -1 ? "track " + (i + 1) + "/" + n : "";
      ui.tprev.hidden = ui.tnext.hidden = !n;
      ui.tprev.setAttribute("aria-disabled", String(!(i > 0)));
      ui.tnext.setAttribute("aria-disabled", String(!(n && i < n - 1)));
    }
  }

  function ticking(on) {
    if (on && !ticker) ticker = setInterval(tick, 250);
    else if (!on && ticker) { clearInterval(ticker); ticker = null; }
  }

  function api_yt() {
    if (window.YT && window.YT.Player) return Promise.resolve(window.YT);
    if (ytApi) return ytApi;
    ytApi = new Promise(function (resolve, reject) {
      var prior = window.onYouTubeIframeAPIReady;
      window.onYouTubeIframeAPIReady = function () {
        if (typeof prior === "function") { try { prior(); } catch (e) {} }
        resolve(window.YT);
      };
      var s = document.createElement("script");
      s.src = "https://www.youtube.com/iframe_api";
      s.async = true;
      s.onerror = function () { ytApi = null; reject(new Error("yt api")); };
      document.head.appendChild(s);
      setTimeout(function () {
        if (!(window.YT && window.YT.Player)) { ytApi = null; reject(new Error("yt api timeout")); }
      }, 15000);
    });
    return ytApi;
  }

  function destroyYT() {
    seq++;
    if (yt) { try { yt.destroy(); } catch (e) {} }
    yt = null;
    ytOk = false;
  }

  var startAt = 0;   // seconds into the video the next play starts at (a track picked from a tracklist)
  var startRow = null;   // the row of a list the next play starts at

  function mountYouTube(item) {
    var e = item.e;
    var from = startAt;
    var row = startRow;
    var rows = rowsOf(item);
    startAt = 0;
    startRow = null;
    if (row != null && rows && byTime(rows)) from = rows[row].s;
    if (row == null && wantRow != null) { row = wantRow; if (rows && byTime(rows)) from = rows[row].s; }
    wantRow = null;
    var listRow = row != null && rows && !byTime(rows) ? row : null;
    var grouped = e.videos && rows && rows[0].v;
    if (grouped) {
      item.cue = rows[row || 0];
      item.video = item.cue.v;
    }
    if (!grouped && yt && ytOk && typeof yt.loadVideoById === "function") {
      seq++;
      try {
        if (e.videos) yt.loadPlaylist(e.videos, listRow != null ? listRow : 0);
        else if (e.video) yt.loadVideoById(from ? { videoId: e.video, startSeconds: from } : e.video);
        else yt.loadPlaylist({ list: e.playlist, listType: "playlist", index: listRow != null ? listRow : 0 });
        return;
      } catch (err) {}
    }
    destroyYT();
    var token = seq;
    ui.frame.textContent = "";
    ui.bc.textContent = "";
    var host = el("div", "sxp-yt");
    ui.frame.appendChild(host);
    var vars = { autoplay: 1, playsinline: 1, rel: 0, iv_load_policy: 3 };
    if (from) vars.start = Math.floor(from);
    if (location.origin && location.origin !== "null") vars.origin = location.origin;
    if (e.playlist) { vars.listType = "playlist"; vars.list = e.playlist; }
    else if (e.videos && !grouped) vars.playlist = e.videos.slice(1).join(",");
    api_yt().then(function (YT) {
      if (token !== seq || queue[pos] !== item) return;
      var opts = {
        host: "https://www.youtube-nocookie.com",
        width: "100%",
        height: "100%",
        playerVars: vars,
        events: {
          onReady: function (ev) {
            if (token !== seq) return;
            ytOk = true;
            var f = ev.target.getIframe && ev.target.getIframe();
            if (f) f.setAttribute("title", "youtube player");
            try { ev.target.playVideo(); } catch (err) {}
            if (listRow != null) { try { ev.target.playVideoAt(listRow); } catch (err) {} }
          },
          onStateChange: function (ev) {
            if (!ev.target || ev.target === yt) onYTState(ev);
          },
          onError: function (ev) {
            if ((!ev.target || ev.target === yt) && YT_FAIL[ev.data] && queue[pos]) showMsg(queue[pos]);
          }
        }
      };
      if (e.video) opts.videoId = grouped ? item.video : e.video;
      try { yt = new YT.Player(host, opts); } catch (err) { showMsg(item); }
    }, function () {
      if (token === seq && queue[pos] === item) showMsg(item);
    });
  }

  // Native Archive audio implements the transport used by the shared seek and track controls.
  function mountArchive(item) {
    destroyYT();
    var token = seq;
    var e = item.e;
    var index = startRow != null ? startRow : wantRow != null ? wantRow : 0;
    var from = startAt;
    startAt = 0; startRow = null; wantRow = null;
    index = Math.max(0, Math.min(e.files.length - 1, index));
    ui.frame.textContent = "";
    ui.bc.textContent = "";
    var cover = item.r.cover && item.r.cover.url;
    if (cover && /^https:\/\//.test(cover)) {
      var img = el("img", "sxp-cover");
      img.alt = ""; img.src = cover; ui.frame.appendChild(img);
    }
    var audio = document.createElement("audio");
    audio.preload = "metadata";
    audio.hidden = true;
    ui.frame.appendChild(audio);
    function current() { return token === seq && queue[pos] === item; }
    function playAudio() {
      var result = audio.play();
      if (result) result.catch(function (error) {
        if (!current() || error.name === "AbortError") return;
        if (audio.error) showMsg(item);
        else if (error.name === "NotAllowedError" && ui.bar.getAttribute("data-sxp-state") !== "error") setState("paused");
        else showMsg(item);
      });
    }
    function select(n) {
      if (!current() || n < 0 || n >= e.files.length) return;
      index = n;
      resetSeek();
      setState("loading");
      audio.src = "https://archive.org/download/" + encodeURIComponent(e.item) + "/" + e.files[n].split("/").map(encodeURIComponent).join("/");
      playAudio();
    }
    yt = {
      getDuration: function () { return isFinite(audio.duration) ? audio.duration : 0; },
      getCurrentTime: function () { return audio.currentTime; },
      getPlaylistIndex: function () { return index; },
      getPlaylist: function () { return e.files; },
      getPlayerState: function () { return audio.paused ? 2 : audio.readyState < 3 ? 3 : 1; },
      playVideo: playAudio,
      pauseVideo: function () { audio.pause(); },
      playVideoAt: select,
      nextVideo: function () { select(index + 1); },
      previousVideo: function () { select(index - 1); },
      seekTo: function (time) { audio.currentTime = Math.max(0, Math.min(audio.duration || 0, time)); },
      destroy: function () { audio.pause(); audio.removeAttribute("src"); audio.load(); audio.remove(); }
    };
    ytOk = true;
    audio.addEventListener("loadedmetadata", function () {
      if (!current()) return;
      if (from) { audio.currentTime = from; from = 0; }
      tick();
    });
    audio.addEventListener("playing", function () { if (current()) setState("playing"); });
    audio.addEventListener("pause", function () { if (current() && !audio.ended && !audio.error && ui.bar.getAttribute("data-sxp-state") !== "error") setState("paused"); });
    audio.addEventListener("waiting", function () { if (current() && !audio.error) setState("buffering"); });
    audio.addEventListener("timeupdate", function () { if (current()) tick(); });
    audio.addEventListener("error", function () { if (current() && audio.error) showMsg(item); });
    audio.addEventListener("ended", function () {
      if (!current()) return;
      if (index < e.files.length - 1) select(index + 1);
      else { setState("ended"); if (pos < queue.length - 1) api.next(); }
    });
    select(index);
  }

  function onYTState(ev) {
    var s = ev.data;
    var cur = queue[pos];
    if (!cur || cur.e.type !== "youtube") return;
    if (ui.bar.getAttribute("data-sxp-state") === "error" && s !== 1) return;
    if (s === 1) { ui.msg.hidden = true; setState("playing"); }
    else if (s === 2) setState("paused");
    else if (s === 3) {
      if (cur.cue) showSource(cur, true);
      setState("buffering");
    }
    else if (s === 5 || s === -1) setState("ready");
    else if (s === 0) {
      if (cur.video) {
        var next = cur.e.videos[cur.e.videos.indexOf(cur.video) + 1];
        var index = rowsOf(cur).findIndex(function (r) { return r.v === next; });
        if (index >= 0) { rowGo(index); return; }
      } else if (cur.e.playlist || cur.e.videos) {
        try {
          var list = yt.getPlaylist();
          var i = yt.getPlaylistIndex();
          if (list && i > -1 && i < list.length - 1) return;
        } catch (e) {}
      }
      setState("ended");
      if (pos < queue.length - 1) api.next();
    }
  }
  function activated() {
    var u = navigator.userActivation;
    return !u || u.hasBeenActive;
  }
  function bandcampSrc(item, auto) {
    var parts = [item.e.album ? "album=" + item.e.album : "track=" + item.e.track, "size=large", "artwork=none", "tracklist=true",
      "bgcol=" + hex("--player-bg", "121211"), "linkcol=" + hex("--player-panel-fg", "ede9e0")];
    if (item.e.album && /^\d+$/.test(String(item.e.track))) parts.push("track=" + item.e.track);
    if (auto) parts.push("facebook.com=true");
    return "https://bandcamp.com/EmbeddedPlayer/" + parts.join("/") + "/";
  }

  function mountBandcamp(item) {
    var auto = activated();
    var token = ++seq;
    ui.frame.textContent = "";
    ui.bc.textContent = "";
    var c = item.r.cover && item.r.cover.url;
    if (c && /^https:\/\//.test(c)) {
      var img = el("img", "sxp-cover");
      img.alt = "";
      img.decoding = "async";
      img.src = c.replace(/^(https:\/\/f\d\.bcbits\.com\/img\/a?\d+)_\d+\.jpg$/, "$1_2.jpg");
      ui.frame.appendChild(img);
    }
    var f = el("iframe", "sxp-bc");
    f.setAttribute("title", "bandcamp player: " + item.r.title);
    f.setAttribute("allow", "autoplay; encrypted-media");
    var done = function () {
      if (token !== seq || queue[pos] !== item) return;
      if (ui.bar.getAttribute("data-sxp-state") === "loading") setState(auto ? "playing" : "ready");
    };
    f.addEventListener("load", function () { setTimeout(done, 400); });
    f.src = bandcampSrc(item, auto);
    ui.bc.appendChild(f);
    return auto;
  }

  window.addEventListener("message", function (ev) {
    if (ev.origin !== "https://bandcamp.com" || ev.data !== "playerinited" || !ui) return;
    var f = ui.bc.querySelector("iframe.sxp-bc");
    if (f && ev.source === f.contentWindow && ui.bar.getAttribute("data-sxp-state") === "loading") {
      setState(f.src.indexOf("facebook.com=true") > -1 ? "playing" : "ready");
    }
  });

  function describe(r) {
    var bits = [];
    if (r.year) bits.push(r.year);
    if (r.type) bits.push(r.type);
    if (queue.length > 1) bits.push(pos + 1 + "/" + queue.length);
    return bits.join(" \u00b7 ");
  }

  function start() {
    build();
    hideResume(true);
    var item = queue[pos];
    var r = item.r;
    var bc = item.e.type === "bandcamp";
    var platform = bc ? "bandcamp" : item.e.type === "archive" ? "Archive.org" : "youtube";
    ui.bar.setAttribute("data-sxp-platform", item.e.type);
    ui.bar.classList.toggle("sxp-open", expanded);
    ui.more.setAttribute("aria-expanded", String(expanded));
    ui.msg.hidden = true;
    ui.name.textContent = band.name;
    ui.name.href = profileUrl(band.slug);
    ui.name.title = "open " + band.name;
    ui.name2.textContent = band.name;
    ui.name2.href = ui.name.href;
    ui.name2.title = ui.name.title;
    var t = r.title || "";
    if (r.type === "split" && r.with && r.with.length) t += " w/ " + r.with.join(", ");
    ui.title.textContent = t;
    ui.info.textContent = describe(r);
    ui.out.href = r.listen.url;
    ui.out.textContent = platform + " \u2197";
    ui.out.setAttribute("aria-label", "open on " + platform + " (new tab)");
    ui.toggle.hidden = bc;
    ui.prev.hidden = ui.next.hidden = item.e.type === "archive" && queue.length < 2;
    ui.prev.setAttribute("aria-label", item.live ? "previous video" : "previous release");
    ui.next.setAttribute("aria-label", item.live ? "next video" : "next release");
    ui.prev.setAttribute("aria-disabled", String(pos <= 0));
    ui.next.setAttribute("aria-disabled", String(pos >= queue.length - 1));
    renderList(item);
    labelMore();
    setState("loading");
    resetSeek();
    ticking(!bc);
    var auto = true;
    if (bc) {
      destroyYT();
      auto = mountBandcamp(item);
    } else if (item.e.type === "archive") {
      mountArchive(item);
    } else {
      mountYouTube(item);
    }
    ui.hint.textContent = auto ? "" : "press play in the bandcamp player";
    ui.hint.hidden = auto;
    ui.bar.hidden = false;
    pad();
    write(KEY, JSON.stringify({ slug: band.slug, index: item.i, live: !!item.live, band: band.name, title: r.title }));
    mark();
    watch(true);
    emit();
  }

  function mark() {
    var cur = queue[pos];
    var slug = cur ? String(band.slug) : null;
    var state = (ui && ui.bar.getAttribute("data-sxp-state")) || "true";
    document.querySelectorAll("[data-play-band]").forEach(function (n) {
      var rel = n.getAttribute("data-play-release");
      var lv = n.getAttribute("data-play-live");
      var on = slug !== null && n.getAttribute("data-play-band") === slug && (lv !== null && lv !== ""
        ? !!cur.live && Number(lv) === cur.i
        : rel === null || rel === "" || (!cur.live && Number(rel) === cur.i));
      if (on) { if (!n.hasAttribute("data-playing")) n.setAttribute("data-playing", state); }
      else if (n.hasAttribute("data-playing")) n.removeAttribute("data-playing");
    });
  }

  function watch(on) {
    if (!window.MutationObserver) return;
    if (on && !observer) {
      var pending = false;
      var adds = function (records) {
        return records.some(function (r) {
          for (var i = 0; i < r.addedNodes.length; i++) {
            var n = r.addedNodes[i];
            if (n.nodeType === 1 && (n.matches("[data-play-band]") || n.querySelector("[data-play-band]"))) return true;
          }
          return false;
        });
      };
      observer = new MutationObserver(function (records) {
        if (pending || !adds(records)) return;
        pending = true;
        requestAnimationFrame(function () { pending = false; mark(); });
      });
      observer.observe(document.body, { childList: true, subtree: true });
    } else if (!on && observer) {
      observer.disconnect();
      observer = null;
    }
  }

  function emit() {
    var cur = queue[pos];
    document.dispatchEvent(new CustomEvent("player:change", {
      detail: cur
        ? { slug: band.slug, index: cur.i, live: !!cur.live, band: band.name, title: cur.r.title, platform: cur.e.type }
        : { slug: null, index: null }
    }));
  }

  function togglePlay() {
    if (!yt || !ytOk || ui.toggle.getAttribute("aria-disabled") === "true") return;
    try {
      var s = yt.getPlayerState();
      if (s === 1 || s === 3) yt.pauseVideo();
      else yt.playVideo();
    } catch (e) {}
  }

  function saved() {
    try {
      var s = JSON.parse(read(KEY));
      return s && s.slug ? s : null;
    } catch (e) { return null; }
  }

  function showResume() {
    var s = saved();
    if (!s || (ui && !ui.bar.hidden)) return;
    build();
    ui.rplay.innerHTML = ICON.play + '<span class="sxp-rlabel">resume</span> <span class="sxp-rwhat"></span>';
    ui.rplay.querySelector(".sxp-rwhat").textContent = [s.band, s.title].filter(Boolean).join(" \u2014 ");
    ui.rplay.setAttribute("aria-label", "resume " + [s.band, s.title].filter(Boolean).join(", "));
    ui.resume.hidden = false;
    pad();
  }

  function hideResume(silent) {
    if (!ui) return;
    ui.resume.hidden = true;
    if (silent !== true) pad();
  }

  function play(slug, index, live, at, row) {
    return load().then(function () {
      var hit = locate(slug, index, live);
      if (hit) return hit;
      // Not in the list: it may be a band added since the list was read. Read it again once.
      loading = null;
      bySlug = null;
      return readBands(SRC, true).then(function () { return load(); }).then(function () { return locate(slug, index, live); });
    }).then(function (hit) {
      if (!hit) return false;
      var same = band && band.slug === hit.band.slug && queue[pos] && hit.queue[hit.pos] && queue[pos].i === hit.queue[hit.pos].i && !!queue[pos].live === !!live;
      if (same && (at != null || row != null) && yt && ytOk && (queue[pos].e.type === "youtube" || queue[pos].e.type === "archive")) {
        if (row != null) rowGo(Number(row));
        else { seekTo(at); try { yt.playVideo(); } catch (e) {} }
        return true;
      }
      startAt = at != null ? Number(at) : 0;
      startRow = row != null ? Number(row) : null;
      band = hit.band;
      queue = hit.queue;
      pos = hit.pos;
      start();
      return true;
    });
  }

  var api = {
    refresh: function () {
      loading = null;
      bySlug = null;
      return readBands(SRC, true).then(function () { return load(); });
    },
    expand: function (on) {
      if (ui) setExpanded(on, true);   // for a page that wants the larger player now, without changing what the visitor chose
    },
    play: function (slug, index, live, at, row) {
      return play(slug, index, live, at, row).catch(function () { return false; });
    },
    next: function () {
      if (pos < 0 || pos >= queue.length - 1) return false;
      pos++;
      start();
      return true;
    },
    prev: function () {
      if (pos <= 0) return false;
      pos--;
      start();
      return true;
    },
    close: function () {
      if (!ui || ui.bar.hidden) return;
      destroyYT();
      ticking(false);
      ui.frame.textContent = "";
      ui.bc.textContent = "";
      ui.bar.hidden = true;
      ui.bar.removeAttribute("data-sxp-state");
      queue = [];
      pos = -1;
      band = null;
      mark();
      watch(false);
      pad();
      emit();
    }
  };
  Object.defineProperty(api, "current", {
    get: function () {
      var cur = queue[pos];
      return cur ? { slug: band.slug, index: cur.i, live: !!cur.live, platform: cur.e.type, state: ui.bar.getAttribute("data-sxp-state") } : null;
    }
  });
  api.index = index;
  window.screamoPlayer = api;

  function follow(n) {
    var t = n.getAttribute("target");
    if (t && t !== "_self") window.open(n.href, t, "noopener");
    else location.assign(n.href);
  }

  function isLink(n) {
    return n.tagName === "A" && n.hasAttribute("href");
  }

  document.addEventListener("click", function (ev) {
    var n = ev.target && ev.target.closest ? ev.target.closest("[data-play-band]") : null;
    if (!n) return;
    var link = isLink(n);
    if (link && (ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey)) return;
    var slug = n.getAttribute("data-play-band");
    var lv = n.getAttribute("data-play-live");
    var live = lv !== null && lv !== "";
    var rel = live ? lv : n.getAttribute("data-play-release");
    var index = rel === null || rel === "" ? null : Number(rel);
    var begin = n.getAttribute("data-start");
    var at = begin === null || begin === "" ? null : Number(begin);
    var track = n.getAttribute("data-track");
    var row = track === null || track === "" ? null : Number(track);
    if (bySlug) {
      if (locate(slug, index, live)) {
        ev.preventDefault();
        play(slug, index, live, at, row);
      } else if (!link) {
        ev.preventDefault();
        openOut(slug, index, live);
      }
      return;
    }
    ev.preventDefault();
    play(slug, index, live, at, row).then(function (ok) {
      if (ok) return;
      if (link) follow(n);
      else openOut(slug, index, live);
    }, function () {
      if (link) follow(n);
    });
  });

  function warm(ev) {
    if (bySlug || loading) return;
    var t = ev.target;
    if (t && t.closest && t.closest("[data-play-band]")) load().catch(function () {});
  }
  document.addEventListener("pointerover", warm, { passive: true });
  document.addEventListener("focusin", warm);

  function init() {
    showResume();
    var idle = window.requestIdleCallback || function (f) { return setTimeout(f, 1200); };
    idle(function () {
      if (!bySlug && document.querySelector("[data-play-band]")) load().catch(function () {});
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
