// The site's only script. Everything works without it; it adds:
//   every page: "/" jumps to the search in the header;
//   the list: search, filters and sorting as you type (the cards are already in the page; this shows, hides and
//     orders them with the data of index.json);
//   a mod's page: tabs, the screenshot strip and viewer, copy buttons, the install steps of the reader's device,
//     and on a phone the download bar.
// It never writes text into the page as HTML.
(function () {
  "use strict";
  var $ = function (s, el) { return (el || document).querySelector(s); };
  var $$ = function (s, el) { return Array.prototype.slice.call((el || document).querySelectorAll(s)); };

  // ---- "/" jumps to the search ----
  var q = $("#q");
  document.addEventListener("keydown", function (e) {
    if (e.key === "/" && q && document.activeElement !== q && !/INPUT|TEXTAREA|SELECT/.test(document.activeElement.tagName)) {
      e.preventDefault();
      q.focus();
    }
  });

  // ---- a short message at the bottom ----
  var toast;
  function say(text) {
    if (!toast) {
      toast = document.createElement("div");
      toast.className = "toast";
      toast.setAttribute("role", "status");
      document.body.appendChild(toast);
    }
    toast.textContent = text;
    toast.classList.add("show");
    clearTimeout(say.t);
    say.t = setTimeout(function () { toast.classList.remove("show"); }, 1600);
  }

  // ---- copy buttons (data-copy) ----
  $$(".copy[data-copy]").forEach(function (b) {
    b.addEventListener("click", function () {
      var text = b.getAttribute("data-copy");
      (navigator.clipboard ? navigator.clipboard.writeText(text) : Promise.reject()).then(function () {
        b.classList.add("done");
        setTimeout(function () { b.classList.remove("done"); }, 1400);
        say("Copied");
      }, function () { say("Could not copy"); });
    });
  });

  // ---- a mod's page ----
  // tabs: one panel at a time (without JavaScript they are all shown, one under the other)
  var tabs = $$(".tabs .tab"), page = $(".modpage");
  if (tabs.length && page) {
    page.classList.add("js-tabs");
    var open = function (id, push) {
      var known = tabs.some(function (t) { return t.getAttribute("href") === "#" + id; });
      if (!known) id = tabs[0].getAttribute("href").slice(1);
      tabs.forEach(function (t) {
        var on = t.getAttribute("href") === "#" + id;
        t.classList.toggle("on", on);
        t.setAttribute("aria-selected", on ? "true" : "false");
      });
      $$(".panel", page).forEach(function (p) { p.classList.toggle("on", p.id === id); });
      if (push) history.replaceState(null, "", "#" + id);
    };
    tabs.forEach(function (t) {
      t.addEventListener("click", function (e) { e.preventDefault(); open(t.getAttribute("href").slice(1), true); });
    });
    open(location.hash.slice(1), false);
    // "Install" from elsewhere on the page opens its tab
    window.addEventListener("hashchange", function () { open(location.hash.slice(1), false); });
  }
  // the install steps of the reader's device stand out (Android or a PC)
  var mine = /Android/i.test(navigator.userAgent) ? "android" : "pc";
  $$(".how[data-platform]").forEach(function (d) { d.classList.toggle("mine", d.getAttribute("data-platform") === mine); });
  // on a phone the download bar comes up once the big button has scrolled away
  var bar = $(".dl-bar"), big = $(".dossier .btn-primary");
  if (bar && big && window.IntersectionObserver) {
    new IntersectionObserver(function (seen) {
      bar.classList.toggle("show", !seen[0].isIntersecting && seen[0].boundingClientRect.top < 0);
    }).observe(big);
  }
  // screenshots: the strip changes the big picture; the big picture opens the viewer
  var stage = $(".gallery .stage"), strip = $$(".gallery .strip .shot");
  var pictures = strip.length ? strip : (stage ? [stage] : []);
  var at = 0;
  if (stage) {
    var stageImg = stage.querySelector("img");
    var choose = function (i) {
      at = i;
      stageImg.src = pictures[i].getAttribute("href");
      stageImg.alt = pictures[i].querySelector("img").alt;
      stage.setAttribute("href", pictures[i].getAttribute("href"));
      strip.forEach(function (s, k) { s.classList.toggle("on", k === i); });
    };
    strip.forEach(function (s, i) {
      s.addEventListener("click", function (e) { e.preventDefault(); choose(i); });
    });
  }
  if (stage && window.HTMLDialogElement) {
    var viewer = document.createElement("dialog");
    viewer.className = "viewer";
    viewer.setAttribute("aria-label", "Screenshots");
    var img = document.createElement("img");
    var n = document.createElement("p");
    n.className = "n";
    viewer.appendChild(img);
    viewer.appendChild(n);
    var button = function (cls, label, path) {
      var b = document.createElement("button");
      b.type = "button";
      b.className = cls;
      b.setAttribute("aria-label", label);
      var svg = document.createElementNS("http://www.w3.org/2000/svg", "svg");
      svg.setAttribute("viewBox", "0 0 24 24");
      svg.setAttribute("width", "22");
      svg.setAttribute("height", "22");
      var p = document.createElementNS("http://www.w3.org/2000/svg", "path");
      p.setAttribute("d", path);
      p.setAttribute("fill", "none");
      p.setAttribute("stroke", "currentColor");
      p.setAttribute("stroke-width", "2");
      p.setAttribute("stroke-linecap", "round");
      p.setAttribute("stroke-linejoin", "round");
      svg.appendChild(p);
      b.appendChild(svg);
      viewer.appendChild(b);
      return b;
    };
    var close = button("close", "Close", "M6 6l12 12M18 6 6 18");
    var many = pictures.length > 1;
    var prev = many ? button("prev", "Previous picture", "M15 5l-7 7 7 7") : null;
    var next = many ? button("next", "Next picture", "M9 5l7 7-7 7") : null;
    document.body.appendChild(viewer);
    var show = function (i) {
      at = (i + pictures.length) % pictures.length;
      img.src = pictures[at].getAttribute("href");
      img.alt = pictures[at].querySelector("img").alt;
      n.textContent = many ? (at + 1) + " / " + pictures.length : "";
    };
    stage.addEventListener("click", function (e) { e.preventDefault(); show(at); viewer.showModal(); });
    close.addEventListener("click", function () { viewer.close(); });
    if (prev) prev.addEventListener("click", function () { show(at - 1); });
    if (next) next.addEventListener("click", function () { show(at + 1); });
    viewer.addEventListener("click", function (e) { if (e.target === viewer) viewer.close(); });
    viewer.addEventListener("keydown", function (e) {
      if (e.key === "ArrowLeft") show(at - 1);
      if (e.key === "ArrowRight") show(at + 1);
    });
    var x0 = null;
    viewer.addEventListener("touchstart", function (e) { x0 = e.touches[0].clientX; }, { passive: true });
    viewer.addEventListener("touchend", function (e) {
      if (x0 === null) return;
      var dx = e.changedTouches[0].clientX - x0;
      if (Math.abs(dx) > 50 && many) show(at + (dx < 0 ? 1 : -1));
      x0 = null;
    });
  }

  // ---- the list ----
  var grid = $("#grid");
  var form = $("#filters");
  if (!grid || !form || !window.fetch) return;
  var cards = {};
  $$(".card", grid).forEach(function (card) { cards[card.getAttribute("data-id")] = card; });
  var names = ["q", "game", "tag", "ver", "sort"].filter(function (k) { return form.elements[k]; });
  var count = $("#count");
  var none = $("#none");
  var mods = [];
  var loaded = false;

  function value(k) { return form.elements[k] ? form.elements[k].value : ""; }

  // game versions like 2.4.1, compared part by part
  function compare(a, b) {
    var x = String(a).split("."), y = String(b).split(".");
    for (var i = 0; i < Math.max(x.length, y.length); i++) {
      var d = (parseInt(x[i], 10) || 0) - (parseInt(y[i], 10) || 0);
      if (d) return d;
    }
    return 0;
  }

  function apply() {
    if (!loaded) return;   // (the choices made before index.json came are applied when it comes)
    var words = value("q").toLowerCase().split(/\s+/).filter(Boolean);
    var game = value("game"), tag = value("tag"), ver = value("ver"), key = value("sort");
    var shown = mods.filter(function (m) {
      if (game && m.games.indexOf(game) < 0) return false;
      if (tag && m.tags.indexOf(tag) < 0) return false;
      if (ver && compare(m.versions[0].min_game_version, ver) > 0) return false;
      return words.every(function (w) { return m.text.indexOf(w) >= 0; });
    });
    var featured = $(".card-wide", grid);
    var plain = !words.length && !game && !tag && !ver && key === "new";
    shown.sort(function (a, b) {
      if (plain && featured) {   // the featured mod leads the list until you filter or sort
        if (cards[a.id] === featured) return -1;
        if (cards[b.id] === featured) return 1;
      }
      var byName = a.name.localeCompare(b.name);
      if (key === "name") return byName;
      if (key === "downloads") return (b.downloads || 0) - (a.downloads || 0) || byName;
      return (a.updated < b.updated ? 1 : a.updated > b.updated ? -1 : 0) || byName;
    });
    if (featured) featured.classList.toggle("card-wide", plain);
    Object.keys(cards).forEach(function (id) { cards[id].hidden = true; });
    shown.forEach(function (m, i) {
      var c = cards[m.id];
      c.hidden = false;
      c.style.setProperty("--i", Math.min(i, 12));
      grid.appendChild(c);
    });
    count.textContent = shown.length + (shown.length === 1 ? " mod" : " mods");
    none.hidden = shown.length > 0;
    var params = new URLSearchParams();
    names.forEach(function (k) {
      if (value(k) && !(k === "sort" && value(k) === "new")) params.set(k, value(k));
    });
    var query = params.toString();
    history.replaceState(null, "", query ? "?" + query : location.pathname);
  }

  // a value from the address only when the form has it (a choice that exists)
  function restore(k, v) {
    var field = form.elements[k];
    if (!field) return;
    if (k === "q") { field.value = v; return; }
    var known = field.tagName === "SELECT"
      ? field.querySelector('option[value="' + CSS.escape(v) + '"]')
      : form.querySelector('input[name="' + k + '"][value="' + CSS.escape(v) + '"]');
    if (known) field.value = v;
  }

  // asked fresh each time: a copy the browser kept (Pages lets it keep one 10 minutes) would hide a mod just added
  fetch("index.json", { cache: "no-cache" }).then(function (r) { return r.json(); }).then(function (data) {
    mods = data.mods.filter(function (m) { return cards[m.id]; });
    mods.forEach(function (m) {
      m.text = [m.name, m.author, m.owner, m.id, m.summary, m.description, m.tags.join(" ")].join(" ").toLowerCase();
    });
    if (!mods.some(function (m) { return m.downloads !== null; })) {
      form.elements.sort.querySelector('option[value="downloads"]').remove();
    }
    new URLSearchParams(location.search).forEach(function (v, k) { restore(k, v); });
    loaded = true;
    apply();
  }).catch(function () { /* no index.json (opened from disk): the full list stays */ });

  form.addEventListener("input", apply);
  form.addEventListener("change", apply);
  // a field of the form placed elsewhere (the header's search, form="filters"): its events bubble up through the
  // header, never through the form
  Array.prototype.forEach.call(form.elements, function (field) {
    if (!form.contains(field)) {
      field.addEventListener("input", apply);
      field.addEventListener("change", apply);
    }
  });
  form.addEventListener("submit", function (e) { e.preventDefault(); });
  $("#clear").addEventListener("click", function () {
    form.reset();
    apply();
  });
})();
