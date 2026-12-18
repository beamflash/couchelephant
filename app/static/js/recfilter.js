/* The Recordings filter: the Guide's Filters button, Source, Category picker
   and Favorites toggle (same classes and words), working on the loaded list.
   One category at a time: a genre or an M3U group. */
(function () {
  'use strict';
  var KEY = 'ce-rec-filter', OLD_KEY = 'ce-rec-cat', UNGROUPED = '__ungrouped__';
  var GENRES = ['Sports', 'News', 'Movies', 'Kids', 'Comedy', 'Drama', 'Documentary',
                'Reality', 'Sci-Fi', 'Music', 'Talk'];
  var esc = CE.esc;

  function blank() { return {source: 'all', category: 'all', kind: '', favorites: false}; }
  function read(k) { try { return localStorage.getItem(k); } catch (e) { return null; } }
  function write(k, v) { try { localStorage.setItem(k, v); } catch (e) {} }
  function drop(k) { try { localStorage.removeItem(k); } catch (e) {} }

  // What was saved. The old All / Sports / TV / Movies row carries over: sports
  // and movies become that genre, tv and all become no filter.
  function load() {
    var f = blank();
    try {
      var p = JSON.parse(read(KEY));
      if (p && typeof p === 'object') {
        f.source = typeof p.source === 'string' && p.source ? p.source : 'all';
        f.category = typeof p.category === 'string' && p.category ? p.category : 'all';
        f.kind = f.category === 'all' ? '' : (p.kind === 'group' ? 'group' : 'genre');
        f.favorites = p.favorites === true;
        return f;
      }
    } catch (e) {}
    var old = read(OLD_KEY);
    if (old === 'sports' || old === 'movies') {
      f.category = old === 'sports' ? 'Sports' : 'Movies';
      f.kind = 'genre';
      write(KEY, JSON.stringify(f));
    }
    drop(OLD_KEY);
    return f;
  }

  // ids: {btn, menu, clear, close, source, srcrow, cat, catmenu, catsearch, catlist, fav}
  function create(ids, onChange) {
    var el = {};
    Object.keys(ids).forEach(function (k) { el[k] = document.getElementById(ids[k]); });
    var f = load(), rows = [], names = {};   // names: source id -> playlist name

    function save() { write(KEY, JSON.stringify(f)); }
    function count() { return (f.source !== 'all' ? 1 : 0) + (f.category !== 'all' ? 1 : 0); }
    function any() { return count() > 0 || f.favorites; }
    function catName(c) { return c === UNGROUPED ? 'Ungrouped' : c; }
    function srcName(id) { return id === 'antenna' ? 'Antenna' : (names[id] || id); }

    function label() {
      var p = [];
      if (f.source !== 'all') p.push(srcName(f.source));
      if (f.category !== 'all') p.push(catName(f.category));
      if (f.favorites) p.push('Favorites');
      return p.length ? p.join(' / ') : 'All';
    }

    function matches(r) {
      if (f.source !== 'all' && r.source !== f.source) return false;
      if (f.favorites && !r.favorite) return false;
      if (f.category === 'all') return true;
      if (f.kind === 'group') {
        if (f.category === UNGROUPED) return !!r.source && r.source.indexOf('m3u:') === 0 && !r.channel_group;
        return r.channel_group === f.category;
      }
      return (r.genres || []).indexOf(f.category) >= 0;
    }

    // What the loaded recordings offer, and how many of each.
    function offers() {
      var src = {}, grp = {}, gen = {}, ungrouped = 0;
      rows.forEach(function (r) {
        if (r.source) src[r.source] = (src[r.source] || 0) + 1;
        (r.genres || []).forEach(function (g) { gen[g] = 1; });
        if (r.source && r.source.indexOf('m3u:') === 0) {
          if (r.channel_group) grp[r.channel_group] = (grp[r.channel_group] || 0) + 1; else ungrouped++;
        }
      });
      return {src: src, grp: grp, gen: gen, ungrouped: ungrouped};
    }

    function opt(id, name, kind, n) {
      var on = f.category === id && (!kind || f.kind === kind || id === 'all');
      return '<button type="button" class="g-catopt' + (on ? ' on' : '') + '" role="option"' +
        ' aria-selected="' + on + '" data-cat="' + esc(id) + '" data-kind="' + esc(kind) + '"><span>' +
        esc(name) + '</span>' + (n != null ? '<span class="c">' + n + '</span>' : '') + '</button>';
    }

    function drawList() {
      var o = offers(), q = (!el.catsearch.hidden && el.catsearch.value || '').trim().toLowerCase();
      var inM3u = f.source.indexOf('m3u:') === 0, genresOnly = f.source === 'antenna';
      var groups = Object.keys(o.grp).sort(function (a, b) { return a.toLowerCase() < b.toLowerCase() ? -1 : 1; });
      if (inM3u) {
        // Only that playlist's groups.
        var mine = {}, bare = 0;
        rows.forEach(function (r) {
          if (r.source !== f.source) return;
          if (r.channel_group) mine[r.channel_group] = (mine[r.channel_group] || 0) + 1; else bare++;
        });
        groups = Object.keys(mine).sort(function (a, b) { return a.toLowerCase() < b.toLowerCase() ? -1 : 1; });
        o.grp = mine; o.ungrouped = bare;
      }
      var genres = GENRES.filter(function (g) { return o.gen[g]; });
      var showGroups = !genresOnly && (groups.length || o.ungrouped);
      var useGenres = !inM3u || !showGroups;
      el.catsearch.hidden = !(showGroups && groups.length > 15);
      var hit = function (n) { return !q || n.toLowerCase().indexOf(q) >= 0; };
      var h = q ? '' : opt('all', 'All', '', null);
      var gs = genres.filter(hit), grs = groups.filter(hit);
      if (useGenres && gs.length) {
        if (!inM3u && showGroups) h += '<div class="g-catsec">Genres</div>';
        gs.forEach(function (g) { h += opt(g, g, 'genre', null); });
      }
      if (showGroups && (grs.length || (o.ungrouped && hit('Ungrouped')))) {
        if (!inM3u) h += '<div class="g-catsec">IPTV Groups</div>';
        grs.forEach(function (g) { h += opt(g, g, 'group', o.grp[g]); });
        if (o.ungrouped && hit('Ungrouped')) h += opt(UNGROUPED, 'Ungrouped', 'group', o.ungrouped);
      }
      el.catlist.innerHTML = h || '<div class="g-catempty">No matching categories.</div>';
    }

    function drawSource() {
      var o = offers(), ids = Object.keys(o.src);
      // One source (or none) means nothing to choose.
      el.srcrow.hidden = ids.length < 2;
      var order = ['antenna'].concat(Object.keys(names));
      ids.sort(function (a, b) { return order.indexOf(a) - order.indexOf(b); });
      el.source.innerHTML = '<option value="all">All (' + rows.filter(function (r) { return r.source; }).length +
        ')</option>' + ids.map(function (id) {
          return '<option value="' + esc(id) + '">' + esc(srcName(id)) + ' (' + o.src[id] + ')</option>';
        }).join('');
      if (!el.source.querySelector('option[value="' + CSS.escape(f.source) + '"]')) {
        el.source.insertAdjacentHTML('beforeend', '<option value="' + esc(f.source) + '">' +
          esc(srcName(f.source)) + ' (0)</option>');
      }
      el.source.value = f.source;
    }

    function paint() {
      var n = count();
      el.btn.classList.toggle('on', n > 0);
      el.btn.innerHTML = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor"' +
        ' stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
        '<path d="M22 3H2l8 9.46V19l4 2v-8.54L22 3z"/></svg> Filters' + (n ? ' (' + n + ')' : '');
      el.cat.textContent = 'Category: ' + catName(f.category === 'all' ? 'All' : f.category);
      el.cat.classList.toggle('on', f.category !== 'all');
      el.fav.classList.toggle('on', f.favorites);
      el.fav.setAttribute('aria-pressed', f.favorites ? 'true' : 'false');
      drawSource();
      drawList();
    }

    function shut() {
      el.catmenu.hidden = true; el.catmenu.classList.remove('open');
      el.cat.setAttribute('aria-expanded', 'false');
    }
    function shutAll() {
      shut(); el.menu.classList.remove('open'); el.btn.setAttribute('aria-expanded', 'false');
    }
    function changed() { save(); paint(); onChange(); }

    el.btn.addEventListener('click', function (e) {
      e.stopPropagation();
      var open = el.menu.classList.toggle('open');
      el.btn.setAttribute('aria-expanded', open ? 'true' : 'false');
      if (!open) shut();
    });
    el.close.addEventListener('click', shutAll);
    el.cat.addEventListener('click', function (e) {
      e.stopPropagation();
      if (el.catmenu.classList.contains('open')) { shut(); return; }
      drawList();
      el.catmenu.hidden = false; el.catmenu.classList.add('open');
      el.cat.setAttribute('aria-expanded', 'true');
      if (!el.catsearch.hidden && !CE.coarse()) el.catsearch.focus();
    });
    el.catsearch.addEventListener('input', drawList);
    el.catlist.addEventListener('click', function (e) {
      var b = e.target.closest('.g-catopt');
      if (!b) return;
      f.category = b.dataset.cat || 'all';
      f.kind = f.category === 'all' ? '' : b.dataset.kind;
      el.catsearch.value = '';
      shut();
      changed();
    });
    // A new source drops the category, like the Guide.
    el.source.addEventListener('change', function () {
      f.source = el.source.value || 'all'; f.category = 'all'; f.kind = '';
      changed();
    });
    el.fav.addEventListener('click', function () { f.favorites = !f.favorites; changed(); });
    // Clear in the menu keeps Favorites, like the Guide's Clear.
    el.clear.addEventListener('click', function () {
      var fav = f.favorites;
      f = blank(); f.favorites = fav; el.catsearch.value = ''; shutAll(); changed();
    });
    // A click anywhere else puts the menu away.
    document.addEventListener('click', function (e) {
      // The path is read now: a clicked choice is already gone from the page.
      var path = e.composedPath();
      if (el.menu.classList.contains('open') && path.indexOf(el.menu) < 0 && path.indexOf(el.btn) < 0) shutAll();
    });

    var api = {
      matches: matches, any: any, label: label,
      setRows: function (list, sources) {
        rows = list;
        names = {};
        (sources || []).forEach(function (s) { if (s.id !== 'antenna') names[s.id] = s.name; });
        // A saved source no recording has now (a playlist turned off) goes back to All.
        if (f.source !== 'all' && rows.length && !rows.some(function (r) { return r.source === f.source; })) {
          f.source = 'all';
          if (f.kind === 'group') { f.category = 'all'; f.kind = ''; }
          save();
        }
        paint();
      },
      // Back to no filter, saved, and the list told.
      clear: function () {
        f = blank(); el.catsearch.value = ''; shutAll(); changed();
      },
      // Back to no filter without telling the list (it is about to draw).
      quietClear: function () { f = blank(); drop(OLD_KEY); save(); paint(); }
    };
    paint();
    return api;
  }

  CE.RecFilter = {create: create};
})();
