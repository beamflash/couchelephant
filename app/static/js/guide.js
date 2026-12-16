/* Guide controller: adaptive Source/Category/Favorites filter bar, 2D sliding
   window, channel Jump popover, split Channels/Programs search, and lazy
   secondary facets. */
(function () {
  'use strict';

  var STORAGE_KEY = 'ce.guide.filter.v1';
  var CH_PAGE = 60;
  var MAX_CHANNELS = 180;
  var CHUNK = 6 * 3600;
  var MAX_CHUNKS = 2;
  var SLOT = 30 * 60;
  var esc = CE.esc;

  var OVERLAY = document.body.classList.contains('guideoverlay');
  var wrap = document.getElementById('gw');
  var filterBar = document.getElementById('g-filterbar');
  if (!filterBar && !wrap) return;

  // Live TV overlay: wire parent CE.Player and Escape handling.
  if (OVERLAY && window.parent !== window && window.parent.CE && window.parent.CE.Player) {
    CE.Player = window.parent.CE.Player;
  }

  // ---- Filter state & persistence ----
  function defaultFilter() {
    return {source: 'all', category: 'all', categoryKind: '', favorites: false};
  }

  function cloneFilter(f) {
    return {
      source: (f && f.source) || 'all',
      category: (f && f.category) || 'all',
      categoryKind: (f && f.categoryKind) || '',
      favorites: !!(f && f.favorites)
    };
  }

  function loadStoredFilter() {
    try {
      var raw = localStorage.getItem(STORAGE_KEY);
      if (!raw) return defaultFilter();
      var parsed = JSON.parse(raw);
      return cloneFilter(parsed);
    } catch (e) {
      return defaultFilter();
    }
  }

  function saveFilter(f) {
    if (OVERLAY) return;
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify({
        source: f.source || 'all',
        category: f.category || 'all',
        categoryKind: f.categoryKind || '',
        favorites: !!f.favorites
      }));
    } catch (e) { /* private mode */ }
  }

  var urlParams = new URLSearchParams(window.location.search);
  var urlTab = (urlParams.get('tab') || '').trim().toLowerCase();
  var hasUrlOverride = ['tab', 'source', 'category', 'category_kind', 'favorites'].some(function (k) {
    return urlParams.has(k) && urlParams.get(k) !== '';
  });

  function initialFilter() {
    var base = loadStoredFilter();
    if (!hasUrlOverride) return base;
    var f = defaultFilter();
    if (urlTab === 'favorites') f.favorites = true;
    else if (urlTab === 'news') { f.category = 'News'; f.categoryKind = 'genre'; }
    else if (urlTab === 'sports') { f.category = 'Sports'; f.categoryKind = 'genre'; }
    if (urlParams.get('source')) f.source = urlParams.get('source').trim();
    if (urlParams.get('category')) {
      f.category = urlParams.get('category').trim();
      f.categoryKind = (urlParams.get('category_kind') || '').trim();
    }
    if (urlParams.has('favorites')) {
      var fv = urlParams.get('favorites');
      f.favorites = (fv === '1' || fv === 'true');
    }
    return f;
  }

  var savedFilter = initialFilter();
  var activeFilter = cloneFilter(savedFilter);
  var filterTemporarilyCleared = false;
  var metaData = null;
  var metaEpoch = 0;
  var metaAbort = null;
  var groupSearchAbort = null;
  var groupSearchTimer = null;

  // ---- Filter bar DOM references ----
  var sourceSel = document.getElementById('g-source');
  var catWrap = document.getElementById('g-catwrap');
  var catBtn = document.getElementById('g-category');
  var catMenu = document.getElementById('g-catmenu');
  var catSearch = document.getElementById('g-category-search');
  var catList = document.getElementById('g-catlist');
  var favBtn = document.getElementById('g-favorites');
  var jumpWrap = document.getElementById('g-jumpwrap');
  var jumpBtn = document.getElementById('g-jump');
  var jumpPop = document.getElementById('g-jump-pop');
  var jumpForm = document.getElementById('g-jump-form');
  var jumpInput = document.getElementById('g-jump-input');
  var jumpCancel = document.getElementById('g-jump-cancel');
  var jumpErr = document.getElementById('g-jump-err');
  var restorePill = document.getElementById('g-restore-pill');
  var restoreText = document.getElementById('g-restore-text');
  var restoreBtn = document.getElementById('g-restore-btn');
  var cornerBtn = document.getElementById('g-corner');
  var sbForm = document.getElementById('sb');
  var sbBox = document.getElementById('sbox');
  var sbToggle = document.getElementById('sbtoggle');
  var sbInput = document.getElementById('sbinput');
  var sbClear = document.getElementById('sbclear');
  var incEl = document.getElementById('f_inc');
  var excEl = document.getElementById('f_exc');
  var fwrap = document.getElementById('fwrap');
  var fbtn = document.getElementById('fbtn');
  var fmenu = document.getElementById('fmenu');
  var fgrid = document.getElementById('fgrid');
  var fq = document.getElementById('fq');
  var fapplied = document.getElementById('fapplied');
  var fclear = document.getElementById('fclear');
  var fclose = document.getElementById('fclose');
  var incFacets = new Set((incEl && incEl.value || '').split(',').filter(Boolean));
  var excFacets = new Set((excEl && excEl.value || '').split(',').filter(Boolean));
  var facetSections = null, facetOpenSecs = {}, facetNames = {};

  function categoryDisplayName(cat) {
    if (!cat || cat === 'all') return 'All';
    if (cat === '__ungrouped__') return 'Ungrouped';
    return cat;
  }

  function filterLabel(f) {
    var parts = [];
    if (f.source && f.source !== 'all') {
      var srcName = f.source;
      if (metaData && metaData.sources) {
        metaData.sources.forEach(function (s) {
          if (s.id === f.source) srcName = s.name;
        });
      }
      parts.push(srcName);
    }
    if (f.category && f.category !== 'all') {
      parts.push(categoryDisplayName(f.category));
    }
    if (f.favorites) parts.push('Favorites');
    return parts.length ? parts.join(' / ') : 'All';
  }

  function filterQueryParams(f) {
    var p = new URLSearchParams();
    p.set('source', f.source || 'all');
    p.set('category', f.category || 'all');
    if (f.categoryKind) p.set('category_kind', f.categoryKind);
    p.set('favorites', f.favorites ? '1' : '0');
    return p;
  }

  function activeFilterCount() {
    return (activeFilter.source && activeFilter.source !== 'all' ? 1 : 0) +
      (activeFilter.category && activeFilter.category !== 'all' ? 1 : 0) +
      incFacets.size + excFacets.size;
  }

  function updateFilterBadge() {
    var n = activeFilterCount();
    if (fbtn) {
      fbtn.classList.toggle('on', n > 0);
      fbtn.innerHTML = '<svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor"' +
        ' stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
        '<path d="M22 3H2l8 9.46V19l4 2v-8.54L22 3z"/></svg> Filters' + (n ? ' (' + n + ')' : '');
    }
  }

  function updateFilterControls() {
    if (sourceSel && sourceSel.querySelector('option[value="' + CSS.escape(activeFilter.source) + '"]')) {
      sourceSel.value = activeFilter.source;
    }
    if (catBtn) {
      catBtn.textContent = 'Category: ' + categoryDisplayName(activeFilter.category);
      catBtn.classList.toggle('on', activeFilter.category !== 'all');
    }
    if (favBtn) {
      favBtn.classList.toggle('on', !!activeFilter.favorites);
      favBtn.setAttribute('aria-pressed', activeFilter.favorites ? 'true' : 'false');
    }
    updateFilterBadge();
  }

  function showRestorePill(reason) {
    if (!restorePill) return;
    if (restoreText) restoreText.textContent = reason || 'Showing all channels';
    if (restoreBtn) restoreBtn.textContent = 'Restore ' + filterLabel(savedFilter);
    restorePill.hidden = false;
    fitGridSoon();
  }

  function hideRestorePill() {
    if (!restorePill) return;
    restorePill.hidden = true;
    fitGridSoon();
  }

  function closeCategoryMenu() {
    if (!catMenu || !catBtn) return;
    catMenu.classList.remove('open');
    catMenu.hidden = true;
    catBtn.setAttribute('aria-expanded', 'false');
  }

  function closeFilterMenu() {
    closeCategoryMenu();
    if (fmenu) fmenu.classList.remove('open');
    if (fbtn) fbtn.setAttribute('aria-expanded', 'false');
  }

  function openCategoryMenu() {
    if (!catMenu || !catBtn) return;
    closeJumpPop();
    renderCategoryList(null);
    catMenu.hidden = false;
    catMenu.classList.add('open');
    catBtn.setAttribute('aria-expanded', 'true');
    if (catSearch && !catSearch.hidden && !CE.coarse()) {
      catSearch.focus();
    }
  }

  function closeJumpPop() {
    if (!jumpPop || !jumpBtn) return;
    jumpPop.classList.remove('open');
    jumpPop.hidden = true;
    jumpBtn.setAttribute('aria-expanded', 'false');
    if (jumpErr) { jumpErr.hidden = true; jumpErr.textContent = ''; }
  }

  function openJumpPop(opts) {
    if (!jumpPop || !jumpBtn) return;
    closeFilterMenu();
    jumpPop.hidden = false;
    jumpPop.classList.add('open');
    jumpBtn.setAttribute('aria-expanded', 'true');
    if (jumpErr) { jumpErr.hidden = true; jumpErr.textContent = ''; }
    if (opts && opts.focusQuick) {
      var topBtn = document.getElementById('g-jump-top');
      if (topBtn) { topBtn.focus(); return; }
    }
    if (jumpInput) {
      jumpInput.focus();
      jumpInput.select();
    }
  }

  function closeAnyGuidePopover() {
    if (catMenu && catMenu.classList.contains('open')) { closeCategoryMenu(); return true; }
    if (fmenu && fmenu.classList.contains('open')) { closeFilterMenu(); return true; }
    if (jumpPop && jumpPop.classList.contains('open')) { closeJumpPop(); return true; }
    return false;
  }

  if (OVERLAY && window.parent !== window && window.parent.CE && window.parent.CE.Player) {
    document.addEventListener('keydown', function (e) {
      if (e.key !== 'Escape' || document.querySelector('.ovl.show')) return;
      if (closeAnyGuidePopover()) {
        e.stopImmediatePropagation();
        e.preventDefault();
        return;
      }
      CE.Player.closeGuide();
    }, true);
  }

  // ---- Adaptive Category rendering ----
  function renderCategoryList(groupsOverride) {
    if (!catList) return;
    var groups = groupsOverride != null ? groupsOverride : (metaData ? (metaData.groups || []) : []);
    var genres = metaData ? (metaData.curated_genres || []) : [];
    var src = activeFilter.source || 'all';
    var q = catSearch && !catSearch.hidden ? (catSearch.value || '').trim().toLowerCase() : '';
    var truncated = !!(metaData && metaData.groups_truncated);

    var useGenresOnly = src === 'antenna' || (src.indexOf('m3u:') === 0 && (metaData && (metaData.groups || []).length === 0));
    var showSearchBox = !useGenresOnly && (((metaData && (metaData.groups || []).length > 15)) || truncated);
    if (catSearch) catSearch.hidden = !showSearchBox;

    var html = '';
    function optBtn(id, name, kind, count) {
      var active = activeFilter.category === id &&
        (!kind || !activeFilter.categoryKind || activeFilter.categoryKind === kind);
      return '<button type="button" class="g-catopt' + (active ? ' on' : '') + '"' +
        ' role="option" aria-selected="' + (active ? 'true' : 'false') + '"' +
        ' data-cat="' + esc(id) + '" data-kind="' + esc(kind) + '">' +
        '<span>' + esc(name) + '</span>' +
        (count != null ? '<span class="c">' + count + '</span>' : '') +
        '</button>';
    }

    if (!q) {
      html += optBtn('all', 'All', '', null);
    }

    if (useGenresOnly) {
      genres.forEach(function (g) {
        if (g.id === 'all') return;
        if (q && g.name.toLowerCase().indexOf(q) === -1) return;
        html += optBtn(g.id, g.name, 'genre', null);
      });
    } else if (src.indexOf('m3u:') === 0) {
      var list = truncated && groupsOverride != null ? groups : groups.filter(function (g) {
        return !q || g.name.toLowerCase().indexOf(q) >= 0;
      });
      list.forEach(function (g) {
        html += optBtn(g.id, g.name, 'group', g.count);
      });
    } else {
      // Source === 'all': Genres section + IPTV Groups section
      var matchedGenres = genres.filter(function (g) {
        return g.id !== 'all' && (!q || g.name.toLowerCase().indexOf(q) >= 0);
      });
      if (matchedGenres.length) {
        html += '<div class="g-catsec">Genres</div>';
        matchedGenres.forEach(function (g) {
          html += optBtn(g.id, g.name, 'genre', null);
        });
      }
      var matchedGroups = truncated && groupsOverride != null ? groups : groups.filter(function (g) {
        return !q || g.name.toLowerCase().indexOf(q) >= 0;
      });
      if (matchedGroups.length) {
        html += '<div class="g-catsec">IPTV Groups</div>';
        matchedGroups.forEach(function (g) {
          html += optBtn(g.id, g.name, 'group', g.count);
        });
      }
    }

    if (!html) {
      html = '<div class="g-catempty">No matching categories.</div>';
    }
    catList.innerHTML = html;
  }

  function renderSourceSelect() {
    if (!sourceSel || !metaData) return;
    var sources = metaData.sources || [];
    sourceSel.innerHTML = sources.map(function (s) {
      return '<option value="' + esc(s.id) + '">' + esc(s.name) + ' (' + s.count + ')</option>';
    }).join('');
    if (sourceSel.querySelector('option[value="' + CSS.escape(activeFilter.source) + '"]')) {
      sourceSel.value = activeFilter.source;
    } else {
      sourceSel.value = 'all';
    }
  }

  function loadMeta(source) {
    metaEpoch += 1;
    var myMetaEpoch = metaEpoch;
    if (metaAbort) metaAbort.abort();
    metaAbort = new AbortController();
    return fetch('/api/tv/guide/meta?source=' + encodeURIComponent(source || 'all'), {
      signal: metaAbort.signal
    })
      .then(CE.readJson)
      .then(function (d) {
        if (myMetaEpoch !== metaEpoch || !d || !d.ok) return d;
        metaData = d;
        renderSourceSelect();
        renderCategoryList(null);
        updateFilterControls();
        if (catMenu && catMenu.classList.contains('open') && catSearch && !catSearch.hidden && !CE.coarse()) {
          catSearch.focus();
        }
        return d;
      })
      .catch(function (err) {
        if (err && err.name === 'AbortError') return null;
        return null;
      });
  }

  // ---- Filter bar event wiring ----
  if (sourceSel) {
    sourceSel.addEventListener('change', function () {
      var nextSource = sourceSel.value || 'all';
      activeFilter = {
        source: nextSource,
        category: 'all',
        categoryKind: '',
        favorites: activeFilter.favorites
      };
      savedFilter = cloneFilter(activeFilter);
      filterTemporarilyCleared = false;
      hideRestorePill();
      saveFilter(savedFilter);
      if (catSearch) catSearch.value = '';
      updateFilterControls();
      loadMeta(nextSource);
      if (wrap) {
        if (searchState.active) runSearch(searchState.q, 'filtered');
        else reloadGrid();
      } else {
        window.location.href = '/guide';
      }
    });
  }

  if (catBtn) {
    catBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      if (catMenu && catMenu.classList.contains('open')) closeCategoryMenu();
      else openCategoryMenu();
    });
  }

  if (catList) {
    catList.addEventListener('click', function (e) {
      var btn = e.target.closest('.g-catopt');
      if (!btn) return;
      activeFilter.category = btn.dataset.cat || 'all';
      activeFilter.categoryKind = btn.dataset.kind || '';
      savedFilter = cloneFilter(activeFilter);
      filterTemporarilyCleared = false;
      hideRestorePill();
      saveFilter(savedFilter);
      closeCategoryMenu();
      renderCategoryList(null);
      updateFilterControls();
      if (wrap) {
        if (searchState.active) runSearch(searchState.q, 'filtered');
        else reloadGrid();
      } else {
        window.location.href = '/guide';
      }
    });
  }

  if (catSearch) {
    catSearch.addEventListener('input', function () {
      var q = (catSearch.value || '').trim();
      clearTimeout(groupSearchTimer);
      if (!metaData || !metaData.groups_truncated) {
        renderCategoryList(null);
        return;
      }
      if (!q) {
        if (groupSearchAbort) groupSearchAbort.abort();
        renderCategoryList(null);
        return;
      }
      groupSearchTimer = setTimeout(function () {
        if (groupSearchAbort) groupSearchAbort.abort();
        groupSearchAbort = new AbortController();
        var src = activeFilter.source || 'all';
        fetch('/api/tv/guide/groups?source=' + encodeURIComponent(src) +
              '&q=' + encodeURIComponent(q) + '&limit=100', {
          signal: groupSearchAbort.signal
        })
          .then(CE.readJson)
          .then(function (d) {
            if (!d || !d.ok) return;
            renderCategoryList(d.groups || []);
          })
          .catch(function () {});
      }, 180);
    });
  }

  if (favBtn) {
    favBtn.addEventListener('click', function () {
      activeFilter.favorites = !activeFilter.favorites;
      savedFilter = cloneFilter(activeFilter);
      filterTemporarilyCleared = false;
      hideRestorePill();
      saveFilter(savedFilter);
      updateFilterControls();
      if (wrap) {
        if (searchState.active) runSearch(searchState.q, 'filtered');
        else reloadGrid();
      } else {
        window.location.href = '/guide';
      }
    });
  }

  if (jumpBtn) {
    jumpBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      if (jumpPop && jumpPop.classList.contains('open')) closeJumpPop();
      else openJumpPop();
    });
  }

  if (jumpCancel) {
    jumpCancel.addEventListener('click', function () { closeJumpPop(); });
  }

  if (jumpPop) {
    jumpPop.addEventListener('click', function (e) {
      var qbtn = e.target.closest('[data-pos]');
      if (!qbtn) return;
      if (searchState.active) {
        showGridView();
        if (sbInput) sbInput.value = '';
        closeSearchBox();
      }
      if (wrap) {
        jumpToPosition(qbtn.dataset.pos);
      } else {
        window.location.href = '/guide';
      }
    });
  }

  if (jumpForm) {
    jumpForm.addEventListener('submit', function (e) {
      e.preventDefault();
      var vcn = (jumpInput && jumpInput.value || '').trim();
      if (!vcn) {
        if (jumpErr) { jumpErr.textContent = 'Enter a channel number.'; jumpErr.hidden = false; }
        if (jumpInput) jumpInput.focus();
        return;
      }
      if (searchState.active) {
        showGridView();
        if (sbInput) sbInput.value = '';
        closeSearchBox();
      }
      if (wrap) {
        jumpToChannel(vcn);
      } else {
        window.location.href = '/guide?channel=' + encodeURIComponent(vcn);
      }
    });
  }

  if (cornerBtn) {
    cornerBtn.addEventListener('click', function (e) {
      e.stopPropagation();
      if (jumpPop && jumpPop.classList.contains('open')) closeJumpPop();
      else openJumpPop({focusQuick: true});
    });
    cornerBtn.addEventListener('keydown', function (e) {
      if (e.key === 'Enter' || e.key === ' ') {
        e.preventDefault();
        e.stopPropagation();
        openJumpPop({focusQuick: true});
      }
    });
  }

  if (restoreBtn) {
    restoreBtn.addEventListener('click', function () {
      activeFilter = cloneFilter(savedFilter);
      filterTemporarilyCleared = false;
      hideRestorePill();
      updateFilterControls();
      loadMeta(activeFilter.source);
      if (wrap) reloadGrid();
    });
  }

  document.addEventListener('click', function (e) {
    if (e.target && e.target.isConnected) {
      if (catWrap && !catWrap.contains(e.target)) closeCategoryMenu();
      if (fwrap && !fwrap.contains(e.target)) closeFilterMenu();
      if (jumpWrap && !jumpWrap.contains(e.target)) closeJumpPop();
    }
  });

  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') {
      if (!document.querySelector('.ovl.show')) closeAnyGuidePopover();
      return;
    }
    var tag = e.target && e.target.tagName;
    var typing = tag === 'INPUT' || tag === 'SELECT' || tag === 'TEXTAREA' ||
      (e.target && e.target.isContentEditable);
    if (typing || e.ctrlKey || e.metaKey || e.altKey) return;
    if (document.querySelector('.ovl.show')) return;
    if (wrap && (e.key === '#' || e.key === 'g')) {
      e.preventDefault();
      openJumpPop();
    }
  });

  // ---- Search box & Split Search (Channels | Programs) ----
  var searchPanel = document.getElementById('g-search-panel');
  var legendEl = document.getElementById('g-legend');
  var statusEl = document.getElementById('gstatus');
  var emptyEl = document.getElementById('nofavorites');

  var searchState = {
    active: false,
    q: '',
    scope: 'filtered',
    tab: 'channels',
    data: null,
    ctrl: null,
    timer: null
  };

  function openSearchBox() {
    if (!sbBox || !sbInput) return;
    sbBox.classList.add('open');
    sbInput.focus();
  }

  function closeSearchBox() {
    if (!sbBox) return;
    sbBox.classList.remove('open');
  }

  function showGridView() {
    searchState.active = false;
    searchState.q = '';
    searchState.data = null;
    if (searchState.ctrl) { searchState.ctrl.abort(); searchState.ctrl = null; }
    if (searchPanel) { searchPanel.hidden = true; searchPanel.innerHTML = ''; }
    if (sbClear) sbClear.hidden = true;
    if (legendEl) legendEl.hidden = false;
    if (wrap) wrap.hidden = false;
    updateGridStatus();
    fitGridSoon();
    scheduleNudge();
  }

  function hasActiveFilter(f) {
    return (f.source && f.source !== 'all') ||
      (f.category && f.category !== 'all') ||
      !!f.favorites;
  }

  function renderSplitSearch() {
    if (!searchPanel || !searchState.data) return;
    var d = searchState.data;
    var progTotal = d.programs_total != null ? d.programs_total :
      ((d.programs_count || 0) + (d.recordings_count || 0));
    var chCount = d.channels_count || 0;
    var showScopeBar = searchState.scope === 'filtered' && hasActiveFilter(activeFilter);

    var h = '';
    if (showScopeBar) {
      h += '<div id="g-search-scope" class="g-search-scope">' +
        '<span>Searching in <b>' + esc(filterLabel(activeFilter)) + '</b></span>' +
        '<button type="button" id="search-all-btn" class="tiny">Search all channels</button>' +
        '</div>';
    }

    h += '<div class="subtabs" role="tablist">' +
      '<button type="button" id="search-tab-channels" class="subtab' +
        (searchState.tab === 'channels' ? ' on' : '') + '" role="tab" aria-selected="' +
        (searchState.tab === 'channels' ? 'true' : 'false') + '">Channels <span class="n">(' +
        chCount + (d.channels_has_more ? '+' : '') + ')</span></button>' +
      '<button type="button" id="search-tab-programs" class="subtab' +
        (searchState.tab === 'programs' ? ' on' : '') + '" role="tab" aria-selected="' +
        (searchState.tab === 'programs' ? 'true' : 'false') + '">Programs <span class="n">(' +
        progTotal + (d.programs_has_more ? '+' : '') + ')</span></button>' +
      '</div>';

    h += '<div id="grid" class="g-search-results">';

    // Channels tab content
    h += '<div id="g-search-channels"' + (searchState.tab === 'channels' ? '' : ' hidden') + '>';
    var chans = d.channels || [];
    if (chans.length) {
      h += '<div class="card" style="padding:0"><div class="g-chlist">';
      chans.forEach(function (item) {
        var ch = item.channel || {};
        var vcn = ch.number || '';
        var badgeParts = [];
        if (ch.source_name) badgeParts.push(ch.source_name);
        if (ch.group_title) badgeParts.push(ch.group_title);
        h += '<div class="g-chitem" data-vcn="' + esc(vcn) + '">';
        if (ch.logo) {
          h += '<img src="/logo/' + encodeURIComponent(vcn) + '" alt="" loading="lazy">';
        }
        h += '<div class="g-chmeta">' +
          '<div class="g-chhead"><b>' + esc(vcn) + ' ' + esc(ch.name || '') + '</b>' +
          (badgeParts.length ? '<span class="pill">' + esc(badgeParts.join(' - ')) + '</span>' : '') +
          '</div>';
        if (item.on_now && item.on_now.title) {
          h += '<div class="tiny dim">On now: ' + esc(item.on_now.title) +
            (item.on_now.subtitle ? ' (' + esc(item.on_now.subtitle) + ')' : '') + '</div>';
        } else if (item.no_guide) {
          h += '<div class="tiny dim">No guide data</div>';
        }
        h += '</div>';
        h += '<div class="g-chacts">';
        h += '<button type="button" class="g-sstar' + (item.favorite ? ' on' : '') + '"' +
          ' data-star-vcn="' + esc(vcn) + '"' +
          ' title="' + (item.favorite ? 'Remove from favorites' : 'Add to favorites') + '">' +
          (item.favorite ? '\u2605' : '\u2606') + '</button>';
        if (CE.Player && item.watchable) {
          h += '<button type="button" class="tiny primary" data-watch-vcn="' + esc(vcn) + '">Watch live</button>';
        }
        h += '<button type="button" class="tiny" data-guide-vcn="' + esc(vcn) + '">Show in guide</button>';
        h += '</div></div>';
      });
      h += '</div></div>';
    } else {
      h += '<div class="card empty">No matching channels for "' + esc(d.q || searchState.q) + '".</div>';
    }
    h += '</div>';

    // Programs tab content
    h += '<div id="g-search-programs"' + (searchState.tab === 'programs' ? '' : ' hidden') + '>';
    var airings = d.airings || [];
    if (airings.length) {
      h += '<div class="card" style="padding:0"><table><thead><tr>' +
        '<th>When</th><th>Ch</th><th>Program</th><th></th></tr></thead><tbody>';
      airings.forEach(function (a) {
        var ch = a.channel || {};
        var vcn = ch.number || '';
        h += '<tr class="g-prog-row" data-aid="' + esc(a.id) + '">' +
          '<td class="dim" style="white-space:nowrap">' + esc(CE.fmtWhen(a.begins_at)) + '</td>' +
          '<td class="chcell">' +
            (ch.logo ? '<img src="/logo/' + encodeURIComponent(vcn) + '" alt="" class="chlogo" loading="lazy">' : '') +
            '<span class="chtext">' + esc(vcn) + '<br><span class="tiny">' + esc(ch.name || '') + '</span></span>' +
          '</td>' +
          '<td><b>' + esc(a.title || '') + '</b>' +
            (a.subtitle ? '<div class="tiny dim">' + esc(a.subtitle) + '</div>' : '') +
          '</td>' +
          '<td style="white-space:nowrap">' +
            (a.live ? '<span class="pill live">LIVE</span> ' : '') +
            (a.recording === 'couchelephant' ? '<span class="pill ce">Will record</span>' :
              a.recording === 'plex' ? '<span class="pill ce">Will record (Plex)</span>' : '') +
          '</td></tr>';
      });
      h += '</tbody></table></div>';
    } else {
      h += '<div class="card empty">No upcoming airings match "' + esc(d.q || searchState.q) + '".</div>';
    }

    var recs = d.recordings || [];
    if (recs.length) {
      h += '<h2 class="recheading" id="recresults">Recordings</h2>' +
        '<div class="card" style="padding:0"><table><tbody>';
      recs.forEach(function (r) {
        var rch = r.channel || {};
        h += '<tr><td class="dim" style="white-space:nowrap">' + esc(CE.fmtWhen(r.begins_at)) + '</td>' +
          '<td><a href="/recordings?rec=' + esc(r.id) + '"><b>' + esc(r.title || '') + '</b></a>' +
          (r.subtitle ? '<div class="tiny dim">' + esc(r.subtitle) + '</div>' : '') + '</td>' +
          '<td class="tiny dim">' + esc(rch.number || '') + '</td></tr>';
      });
      h += '</tbody></table></div>';
    }
    h += '</div>';

    h += '</div>';
    searchPanel.innerHTML = h;
  }

  function runSearch(q, scope) {
    var trimmed = (q || '').trim();
    if (!trimmed) { showGridView(); return; }
    if (!wrap || !searchPanel) {
      if (sbForm) sbForm.submit();
      return;
    }
    if (searchState.ctrl) searchState.ctrl.abort();
    searchState.ctrl = new AbortController();
    searchState.active = true;
    searchState.q = trimmed;
    searchState.scope = scope || 'filtered';

    if (sbClear) sbClear.hidden = false;
    if (legendEl) legendEl.hidden = true;
    if (wrap) wrap.hidden = true;
    if (emptyEl) emptyEl.hidden = true;
    if (statusEl) statusEl.style.display = 'none';
    searchPanel.hidden = false;
    searchPanel.innerHTML = '<div class="card empty">Searching...</div>';
    sizeSearchPanel();

    var p = new URLSearchParams();
    p.set('q', trimmed);
    p.set('scope', searchState.scope);
    if (searchState.scope === 'filtered') {
      p.set('source', activeFilter.source || 'all');
      p.set('category', activeFilter.category || 'all');
      if (activeFilter.categoryKind) p.set('category_kind', activeFilter.categoryKind);
      p.set('favorites', activeFilter.favorites ? '1' : '0');
    }

    fetch('/api/tv/guide/search?' + p.toString(), {signal: searchState.ctrl.signal})
      .then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then(function (d) {
        if (!searchState.active || searchState.q !== trimmed) return;
        searchState.data = d;
        searchState.tab = (d.channels_count || 0) > 0 ? 'channels' : 'programs';
        renderSplitSearch();
      })
      .catch(function (err) {
        if (err && err.name === 'AbortError') return;
        searchPanel.innerHTML = '<div class="card empty">Search failed: ' + esc(err && err.message || err) + ' ' +
          CEReport.button({error: 'Guide search failed: ' + (err && err.message || err), screen: 'guide'}) +
          '</div>';
      });
  }

  function sizeSearchPanel() {
    if (!searchPanel || searchPanel.hidden) return;
    var top = searchPanel.getBoundingClientRect().top;
    searchPanel.style.maxHeight = Math.max(240, window.innerHeight - top - 14) + 'px';
  }

  if (searchPanel) {
    searchPanel.addEventListener('click', function (e) {
      var tabCh = e.target.closest('#search-tab-channels');
      if (tabCh) {
        searchState.tab = 'channels';
        renderSplitSearch();
        return;
      }
      var tabProg = e.target.closest('#search-tab-programs');
      if (tabProg) {
        searchState.tab = 'programs';
        renderSplitSearch();
        return;
      }
      var allBtn = e.target.closest('#search-all-btn');
      if (allBtn) {
        runSearch(searchState.q, 'all');
        return;
      }
      var watchBtn = e.target.closest('[data-watch-vcn]');
      if (watchBtn && CE.Player) {
        CE.Player.watch(watchBtn.dataset.watchVcn);
        return;
      }
      var guideBtn = e.target.closest('[data-guide-vcn]');
      if (guideBtn) {
        var vcn = guideBtn.dataset.guideVcn;
        showGridView();
        if (sbInput) sbInput.value = '';
        closeSearchBox();
        jumpToChannel(vcn);
        return;
      }
      var starBtn = e.target.closest('[data-star-vcn]');
      if (starBtn) {
        var svcn = starBtn.dataset.starVcn;
        var nextOn = !starBtn.classList.contains('on');
        fetch('/api/tv/favorites/' + (nextOn ? 'add' : 'remove'), {
          method: 'POST', body: new URLSearchParams({vcn: svcn})
        }).then(function (r) {
          if (!r.ok) throw new Error('HTTP ' + r.status);
          starBtn.classList.toggle('on', nextOn);
          starBtn.textContent = nextOn ? '\u2605' : '\u2606';
          if (searchState.data && searchState.data.channels) {
            searchState.data.channels.forEach(function (item) {
              if (item.channel && item.channel.number === svcn) item.favorite = nextOn;
            });
          }
          if (rowByVcn[svcn]) {
            var gstar = rowByVcn[svcn].row.querySelector('.gstar');
            if (gstar) {
              gstar.classList.toggle('on', nextOn);
              gstar.textContent = nextOn ? '\u2605' : '\u2606';
            }
          }
        }).catch(function () {});
        return;
      }
      var progRow = e.target.closest('.g-prog-row');
      if (progRow && progRow.dataset.aid && window.openProgram) {
        window.openProgram(progRow.dataset.aid);
      }
    });
  }

  if (sbForm && sbBox && sbToggle && sbInput) {
    sbToggle.addEventListener('click', function () {
      if (!sbBox.classList.contains('open')) { openSearchBox(); return; }
      if (sbInput.value.trim()) {
        clearTimeout(searchState.timer);
        runSearch(sbInput.value, 'filtered');
        return;
      }
      closeSearchBox();
    });

    sbInput.addEventListener('keydown', function (e) {
      if (e.key === 'Enter') {
        e.preventDefault();
        clearTimeout(searchState.timer);
        if (sbInput.value.trim()) runSearch(sbInput.value, 'filtered');
      } else if (e.key === 'Escape') {
        clearTimeout(searchState.timer);
        sbInput.value = '';
        closeSearchBox();
        sbInput.blur();
        if (searchState.active) showGridView();
      }
    });

    if (wrap) {
      sbInput.addEventListener('input', function () {
        clearTimeout(searchState.timer);
        var val = sbInput.value.trim();
        if (!val) {
          if (searchState.active) showGridView();
          return;
        }
        if (val.length < 2) return;
        searchState.timer = setTimeout(function () {
          runSearch(val, 'filtered');
        }, 280);
      });
    }

    if (sbClear) {
      sbClear.addEventListener('click', function (e) {
        if (!wrap) return;
        e.preventDefault();
        clearTimeout(searchState.timer);
        sbInput.value = '';
        closeSearchBox();
        showGridView();
      });
    }

    document.addEventListener('keydown', function (e) {
      var t = e.target && e.target.tagName;
      if (e.key === '/' && t !== 'INPUT' && t !== 'SELECT' && t !== 'TEXTAREA' &&
          !(e.target && e.target.isContentEditable)) {
        e.preventDefault();
        openSearchBox();
      }
    });
  }

  // ---- Flat list paging when server-rendered ?q=... ----
  (function () {
    var body = document.getElementById('gridbody'),
        sentinel = document.getElementById('sentinel'),
        spinner = document.getElementById('loadmore'),
        done = document.getElementById('allloaded');
    if (!body || !sentinel) return;
    var offset = body.querySelectorAll('tr').length, busy = false, finished = false,
        params = new URLSearchParams(window.location.search);
    function load() {
      if (busy || finished) return;
      busy = true; spinner.style.display = 'block';
      params.set('offset', offset);
      fetch('/partial/airings?' + params.toString())
        .then(function (r) {
          if (!r.ok) throw new Error('the guide answered HTTP ' + r.status);
          return r.text();
        })
        .then(function (html) {
          var t = html.trim();
          if (!t) { finished = true; done.style.display = 'block'; }
          else {
            body.insertAdjacentHTML('beforeend', t);
            CE.localizeTimes(body);
            offset = body.querySelectorAll('tr').length;
          }
        })
        .catch(function (err) {
          finished = true;
          done.style.display = 'block';
          done.innerHTML = 'Could not load more results. ' + CEReport.button({
            error: 'Loading more guide results failed: ' + (err && err.message || err),
            screen: 'guide'
          });
        })
        .finally(function () { busy = false; spinner.style.display = 'none'; });
    }
    new IntersectionObserver(function (e) { if (e[0].isIntersecting) load(); },
      {rootMargin: '600px'}).observe(sentinel);
  })();

  // ---- Unified Filters popover (#fwrap) - lazy loads airing facets ONLY on click ----
  function renderFacetMenu() {
    if (!facetSections || !fgrid || !fapplied) return;
    var q = fq ? (fq.value || '').trim().toLowerCase() : '';
    var html = '<div class="fgh">Name</div>' +
      '<div class="fgh c" title="Include: keep only airings that match. Several includes narrow further.">Incl</div>' +
      '<div class="fgh c" title="Exclude: hide airings that match, whatever else they matched. Exclude wins.">Excl</div>';
    var any = false;
    facetSections.forEach(function (sec) {
      var rows = q ? sec.rows.filter(function (r) {
        return r.name.toLowerCase().indexOf(q) >= 0;
      }) : sec.rows;
      if (!rows.length) return;
      any = true;
      var open = q ? true : !!facetOpenSecs[sec.title];
      html += '<button type="button" class="fsec" data-sec="' + esc(sec.title) + '">' +
        '<span class="chev' + (open ? ' open' : '') + '">&#9656;</span>' +
        '<span>' + esc(sec.title) + '</span><span class="n">' + rows.length + '</span></button>';
      if (!open) return;
      rows.forEach(function (r) {
        var isI = incFacets.has(r.id), isE = excFacets.has(r.id);
        html += '<div class="frow-name">' +
          (r.logo ? '<img src="/logo/' + esc(r.id.split(':')[1]) + '" alt="">' : '') +
          '<span class="t">' + esc(r.name) + '</span>' +
          '<span class="c">' + r.count + '</span></div>' +
          '<div class="fcell"><span class="fbox' + (isI ? ' on' : '') +
            '" data-id="' + esc(r.id) + '" data-k="inc"></span></div>' +
          '<div class="fcell"><span class="fbox ex' + (isE ? ' on' : '') +
            '" data-id="' + esc(r.id) + '" data-k="exc"></span></div>';
      });
    });
    fgrid.innerHTML = any ? html : html + '<div class="fempty" style="grid-column:1/-1">No filters match.</div>';
    fgrid.querySelectorAll('[data-sec]').forEach(function (b) {
      b.addEventListener('click', function () {
        facetOpenSecs[b.dataset.sec] = !facetOpenSecs[b.dataset.sec];
        renderFacetMenu();
      });
    });
    fgrid.querySelectorAll('.fbox').forEach(function (b) {
      b.addEventListener('click', function () {
        var id = b.dataset.id, k = b.dataset.k;
        var cur = incFacets.has(id) ? 'inc' : excFacets.has(id) ? 'exc' : null;
        setFacetState(id, cur === k ? null : k);
        applyFacets();
      });
    });
    renderAppliedFacets();
  }

  function renderAppliedFacets() {
    if (!fapplied) return;
    var all = [];
    incFacets.forEach(function (id) { all.push({id: id, s: 'incl'}); });
    excFacets.forEach(function (id) { all.push({id: id, s: 'excl'}); });
    fapplied.innerHTML = all.length ? all.map(function (a) {
      return '<button type="button" class="fchip ' + a.s + '" data-clear="' + esc(a.id) + '">' +
        '<span class="tag">' + (a.s === 'incl' ? 'Incl' : 'Excl') + '</span>' +
        '<span>' + esc(facetNames[a.id] || a.id) + '</span><span class="xx">&times;</span></button>';
    }).join('') : '';
    fapplied.querySelectorAll('[data-clear]').forEach(function (b) {
      b.addEventListener('click', function () {
        setFacetState(b.dataset.clear, null);
        applyFacets();
      });
    });
  }

  function setFacetState(id, state) {
    incFacets.delete(id);
    excFacets.delete(id);
    if (state === 'inc') incFacets.add(id);
    if (state === 'exc') excFacets.add(id);
    renderFacetMenu();
  }

  function applyFacets() {
    if (incEl) incEl.value = Array.from(incFacets).join(',');
    if (excEl) excEl.value = Array.from(excFacets).join(',');
    updateFilterBadge();
    if (wrap && !searchState.active) reloadGrid();
    else if (sbForm) sbForm.submit();
  }

  function loadFacets() {
    if (facetSections) return Promise.resolve();
    return fetch('/api/facets').then(function (r) { return r.json(); })
      .then(function (d) {
        facetSections = d;
        d.forEach(function (sec) {
          sec.rows.forEach(function (r) { facetNames[r.id] = r.name; });
        });
        d.forEach(function (sec) {
          if (sec.rows.some(function (r) { return incFacets.has(r.id) || excFacets.has(r.id); })) {
            facetOpenSecs[sec.title] = true;
          }
        });
        if (!Object.keys(facetOpenSecs).length && d.length) facetOpenSecs[d[0].title] = true;
        renderFacetMenu();
      });
  }

  if (fwrap) {
    if (fbtn) {
      fbtn.addEventListener('click', function (e) {
        e.stopPropagation();
        closeJumpPop();
        var open = fmenu.classList.toggle('open');
        fbtn.setAttribute('aria-expanded', open ? 'true' : 'false');
        if (open) {
          loadFacets();
        } else {
          closeCategoryMenu();
        }
      });
    }
    if (fq) fq.addEventListener('input', renderFacetMenu);
    if (fclear) {
      fclear.addEventListener('click', function () {
        activeFilter = {
          source: 'all',
          category: 'all',
          categoryKind: '',
          favorites: activeFilter.favorites
        };
        savedFilter = cloneFilter(activeFilter);
        filterTemporarilyCleared = false;
        hideRestorePill();
        saveFilter(savedFilter);
        if (catSearch) catSearch.value = '';
        closeCategoryMenu();
        incFacets.clear();
        excFacets.clear();
        if (incEl) incEl.value = '';
        if (excEl) excEl.value = '';
        renderFacetMenu();
        updateFilterControls();
        loadMeta('all');
        if (wrap) {
          if (searchState.active) runSearch(searchState.q, 'filtered');
          else reloadGrid();
        } else if (sbForm) {
          sbForm.submit();
        }
      });
    }
    if (fclose) fclose.addEventListener('click', closeFilterMenu);
  }

  // ---- 2D Sliding Grid ----
  if (!wrap) {
    loadMeta(activeFilter.source);
    return;
  }

  var loadV = document.getElementById('loadv');
  var loadH = document.getElementById('loadh');
  var timesEl = document.getElementById('gtimes');
  var rowsEl = document.getElementById('grows');
  var SYNCED = wrap.dataset.synced === '1';
  var HAS_PLEX = wrap.dataset.plex === '1';

  var css = getComputedStyle(document.documentElement);
  function cssNum(name, dflt) {
    var v = parseFloat(css.getPropertyValue(name));
    return isFinite(v) && v > 0 ? v : dflt;
  }
  var PX_PER_MIN = cssNum('--pxmin', 5);
  var ROW_H = cssNum('--rowh', 62);

  var day = wrap.dataset.day || '';
  var anchor;
  var nowTs = Math.floor(Date.now() / 1000);
  function backOne(ts) { return ts - (ts % SLOT) - SLOT; }
  if (day) {
    var p = day.split('-');
    anchor = Math.floor(new Date(+p[0], +p[1] - 1, +p[2], 0, 0, 0).getTime() / 1000);
    if (nowTs > anchor && nowTs < anchor + 86400) anchor = backOne(nowTs);
  } else {
    anchor = backOne(nowTs);
  }

  var requestEpoch = 0;
  var activeCtrl = null;
  var appendVAbort = null;
  var appendHAbort = null;

  var startTs = anchor;
  var endTs = anchor;
  var chunks = [];
  var guideStart = null;
  var guideEnd = null;
  var prevCursor = null;
  var nextCursor = null;
  var hasPrev = false;
  var hasNext = false;
  var busyDown = false;
  var busyUp = false;
  var busyRight = false;
  var busyLeft = false;
  var channels = [];
  var rowByVcn = {};
  var seenAirings = {};
  var pendingNudge = false;
  var ignoreScroll = false;

  function adjustScroll(left, top) {
    ignoreScroll = true;
    if (left != null) wrap.scrollLeft = left;
    if (top != null) wrap.scrollTop = top;
    requestAnimationFrame(function () { ignoreScroll = false; });
  }

  function fit() {
    if (!wrap || wrap.hidden) return;
    var top = wrap.getBoundingClientRect().top;
    wrap.style.height = (OVERLAY ? Math.max(120, window.innerHeight - top)
                                 : Math.max(240, window.innerHeight - top - 18)) + 'px';
  }

  function fitGridSoon() {
    fit();
    sizeSearchPanel();
  }

  function x(ts) { return ((ts - startTs) / 60) * PX_PER_MIN; }
  function blockW(b, e) { return Math.max(28, ((e - b) / 60) * PX_PER_MIN - 4); }

  function parseVcn(vcn) {
    var s = String(vcn || '').trim();
    if (!s) return [999999999, 0, s];
    var dot = s.indexOf('.');
    if (dot >= 0) {
      var a = s.slice(0, dot), b = s.slice(dot + 1);
      if (/^\d+$/.test(a) && /^\d+$/.test(b)) return [parseInt(a, 10), parseInt(b, 10), s];
      return [999999999, 0, s];
    }
    if (/^\d+$/.test(s)) return [parseInt(s, 10), 0, s];
    return [999999999, 0, s];
  }

  function formatCursor(vcn) {
    var k = parseVcn(vcn);
    return k[0] + ':' + k[1] + ':' + k[2];
  }

  function drawTicks(fromTs, toTs) {
    for (var t = Math.ceil(fromTs / SLOT) * SLOT; t < toTs; t += SLOT) {
      if (timesEl.querySelector('.gtick[data-t="' + t + '"]')) continue;
      var el = document.createElement('div');
      el.className = 'gtick';
      el.dataset.t = String(t);
      el.style.left = x(t) + 'px';
      el.textContent = CE.fmtTime(t);
      timesEl.appendChild(el);
    }
  }

  function repositionAll() {
    Array.prototype.forEach.call(timesEl.querySelectorAll('.gtick'), function (el) {
      el.style.left = x(+el.dataset.t) + 'px';
    });
    Array.prototype.forEach.call(rowsEl.querySelectorAll('.gprog'), function (el) {
      var b = +el.dataset.b, e = +el.dataset.e;
      var visB = Math.max(b, startTs);
      var lx = x(visB), w = blockW(visB, e);
      el.style.left = lx + 'px';
      el.style.width = w + 'px';
      el.dataset.x = String(lx);
      el.dataset.w = String(w);
    });
  }

  function rescale() {
    var want = cssNum('--pxmin', 5);
    if (want === PX_PER_MIN) return false;
    PX_PER_MIN = want;
    repositionAll();
    widen();
    return true;
  }

  window.addEventListener('resize', function () {
    ROW_H = cssNum('--rowh', 62);
    rescale();
    fitGridSoon();
    scheduleNudge();
  });

  function two(n) { return (n < 10 ? '0' : '') + n; }
  function stamp(d) {
    return d.getFullYear() + '-' + two(d.getMonth() + 1) + '-' + two(d.getDate()) + 'T' +
           two(d.getHours()) + ':' + two(d.getMinutes());
  }

  function noGuide(vcn, lane) {
    var box = document.createElement('div');
    box.className = 'gnoguide';
    var t = document.createElement('span');
    t.className = 'gng-t';
    t.textContent = 'No guide';
    var btn = document.createElement('button');
    btn.type = 'button';
    btn.className = 'gng-rec';
    btn.textContent = 'Record by time';
    var f = document.createElement('form');
    f.className = 'gng-form';
    f.hidden = true;
    f.innerHTML = '<input name="title" placeholder="Title" aria-label="Title" maxlength="120">' +
      '<input type="datetime-local" name="starts_at" aria-label="Starts" required>' +
      '<input type="datetime-local" name="stops_at" aria-label="Ends" required>' +
      '<button type="submit" class="primary">Record</button><span class="gng-msg"></span>';
    var now = new Date(); now.setSeconds(0, 0);
    f.starts_at.value = stamp(now);
    f.stops_at.value = stamp(new Date(now.getTime() + 3600000));
    btn.addEventListener('click', function () { f.hidden = !f.hidden; });
    f.addEventListener('submit', function (e) {
      e.preventDefault();
      var msg = f.querySelector('.gng-msg');
      var go = f.querySelector('button[type=submit]');
      if (go.disabled) return;
      var from = Math.floor(new Date(f.starts_at.value).getTime() / 1000);
      var to = Math.floor(new Date(f.stops_at.value).getTime() / 1000);
      var body = new URLSearchParams({vcn: vcn, title: f.title.value,
                                      starts_at: String(from), stops_at: String(to)});
      go.disabled = true;
      fetch('/api/record/manual', {method: 'POST', body: body})
        .then(function (r) { return r.json(); })
        .then(function (d) { msg.textContent = d.ok ? 'Booked.' : (d.error || 'Could not book that.'); })
        .catch(function () { msg.textContent = 'Could not book that.'; })
        .then(function () { go.disabled = false; });
    });
    box.appendChild(t); box.appendChild(btn); box.appendChild(f);
    lane.appendChild(box);
  }

  function buildChannelRow(item) {
    var ch = item.channel || {};
    var vcn = ch.number || '';
    var name = ch.name || '';
    var row = document.createElement('div');
    row.id = 'channel-' + vcn;
    row.dataset.vcn = vcn;
    row.className = 'growr';
    row.tabIndex = -1;

    var label = document.createElement('div');
    label.className = 'gch' + (ch.logo ? '' : ' nologo');
    label.title = vcn + (name ? ' ' + name : '');
    // Every row the same: the logo (when there is one) with the channel
    // number always under it. With no logo, the number and the short name,
    // the number said once ("38.1 KMCIDT", not "38.1 / 38.1 KMCIDT").
    var shortName = name.indexOf(vcn) === 0 ? name.slice(vcn.length).trim() : name;
    shortName = shortName.replace(/\s*\([^)]*\)\s*$/, '');
    label.innerHTML = (ch.logo ? '<img src="/logo/' + encodeURIComponent(vcn) + '" alt="' + esc(name) + '" loading="lazy">' : '') +
      '<span class="n">' + esc(vcn) + (ch.logo || !shortName ? '' : ' ' + esc(shortName)) + '</span>';

    if (CE.Player) {
      label.classList.add('watch');
      label.title += ', watch live';
      label.setAttribute('role', 'button');
      label.tabIndex = 0;
      label.addEventListener('click', function () { CE.Player.watch(vcn); });
    }
    label.addEventListener('keydown', function (e) {
      if (e.key === 'ArrowLeft') {
        e.preventDefault();
        e.stopPropagation();
        openJumpPop({focusQuick: true});
        return;
      }
      if (CE.Player && e.key === 'Enter') CE.Player.watch(vcn);
    });

    var star = document.createElement('button');
    star.type = 'button';
    star.className = 'gstar' + (item.favorite ? ' on' : '');
    star.setAttribute('aria-label', (item.favorite ? 'Remove ' : 'Add ') + vcn + ' ' +
                      name + (item.favorite ? ' from favorites' : ' to favorites'));
    star.title = item.favorite ? 'Remove from favorites' : 'Add to favorites';
    star.textContent = item.favorite ? '\u2605' : '\u2606';
    star.addEventListener('click', function (e) {
      e.stopPropagation();
      var on = !star.classList.contains('on');
      fetch('/api/tv/favorites/' + (on ? 'add' : 'remove'), {
        method: 'POST', body: new URLSearchParams({vcn: vcn})
      }).then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        item.favorite = on;
        star.classList.toggle('on', on);
        star.textContent = on ? '\u2605' : '\u2606';
        star.title = on ? 'Remove from favorites' : 'Add to favorites';
        star.setAttribute('aria-label', (on ? 'Remove ' : 'Add ') + vcn + ' ' +
                          name + (on ? ' from favorites' : ' to favorites'));
        if (!on && activeFilter.favorites) {
          reloadGrid();
        }
      }).catch(function (err) {
        if (statusEl) {
          statusEl.textContent = 'Could not save that favorite. ' + err.message;
          statusEl.style.display = 'block';
        }
      });
    });

    var jumpEdge = document.createElement('button');
    jumpEdge.type = 'button';
    jumpEdge.className = 'gjumpedge';
    jumpEdge.title = 'Quick jump: Top, 1/4, Halfway, 3/4, Bottom';
    jumpEdge.setAttribute('aria-label', 'Quick jump');
    jumpEdge.innerHTML = '<svg viewBox="0 0 12 16" width="10" height="14" fill="none" stroke="currentColor"' +
      ' stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' +
      '<path d="M6 2v12M3 5l3-3 3 3M3 11l3 3 3-3"/></svg>';
    jumpEdge.addEventListener('click', function (e) {
      e.stopPropagation();
      openJumpPop({focusQuick: true});
    });

    var lane = document.createElement('div');
    lane.className = 'glane';
    var col = document.createElement('div');
    col.className = 'gchcol';
    col.appendChild(label);
    col.appendChild(star);
    col.appendChild(jumpEdge);
    row.appendChild(col);
    row.appendChild(lane);
    if (item.no_guide) noGuide(vcn, lane);
    return {vcn: vcn, row: row, lane: lane, item: item, airingIds: []};
  }

  function appendChannel(item) {
    var vcn = item.channel && item.channel.number;
    if (!vcn || rowByVcn[vcn]) return;
    var entry = buildChannelRow(item);
    rowsEl.appendChild(entry.row);
    rowByVcn[vcn] = entry;
    channels.push(entry);
    placePrograms(item, entry);
  }

  function prependChannels(items) {
    var added = [];
    var firstExisting = rowsEl.querySelector('.growr');
    var frag = document.createDocumentFragment();
    items.forEach(function (item) {
      var vcn = item.channel && item.channel.number;
      if (!vcn || rowByVcn[vcn]) return;
      var entry = buildChannelRow(item);
      frag.appendChild(entry.row);
      rowByVcn[vcn] = entry;
      added.push(entry);
    });
    if (!added.length) return;
    if (firstExisting) rowsEl.insertBefore(frag, firstExisting);
    else rowsEl.appendChild(frag);
    channels = added.concat(channels);
    items.forEach(function (item) {
      var vcn = item.channel && item.channel.number;
      if (vcn && rowByVcn[vcn]) placePrograms(item, rowByVcn[vcn]);
    });
  }

  function placePrograms(item, entry) {
    if (!entry) return;
    var vcn = entry.vcn;
    var watchable = item.watchable !== false;
    (item.programs || []).forEach(function (p) {
      if (seenAirings[p.id]) return;
      seenAirings[p.id] = 1;
      entry.airingIds.push(p.id);
      var isDrm = p.drm != null ? !!p.drm : (!p.recordable && watchable);
      var sched = p.recording === 'couchelephant' ? 'ce' : (p.recording === 'plex' ? 'plex' : '');
      var visB = Math.max(p.begins_at, startTs);
      var lx = x(visB);
      var w = blockW(visB, p.ends_at);
      var el = document.createElement('div');
      el.className = 'gprog' + (p.live ? ' live' : '') + (isDrm ? ' drm' : '') +
        // One look for every show that will be recorded, whoever records it
        // (the legend says "Will record"); the details say when Plex does.
        (sched ? ' sched-ce' : '') + (sched === 'plex' ? ' by-plex' : '') +
        (p.matches_category === false ? ' catdim' : '');
      el.style.left = lx + 'px';
      el.style.width = w + 'px';
      el.title = (p.title || '') + (p.subtitle ? ' - ' + p.subtitle : '') +
        '\n' + CE.fmtTime(p.begins_at);
      el.dataset.aid = p.id;
      el.dataset.vcn = vcn;
      el.dataset.b = String(p.begins_at);
      el.dataset.e = String(p.ends_at);
      el.dataset.x = String(lx);
      el.dataset.w = String(w);
      el.innerHTML = '<div class="gpin">' +
        '<div class="t">' + (sched ? '<i class="rec"></i>' : '') + esc(p.title) + '</div>' +
        '<div class="m">' + esc(p.subtitle || '') +
        (p.live ? ' &middot; LIVE' : '') + (isDrm ? ' &middot; DRM' : '') + '</div></div>';
      entry.lane.appendChild(el);
    });
  }

  function dropEntry(entry) {
    if (!entry) return;
    if (entry.row && entry.row.parentNode) entry.row.parentNode.removeChild(entry.row);
    delete rowByVcn[entry.vcn];
    (entry.airingIds || []).forEach(function (aid) {
      delete seenAirings[aid];
    });
  }

  function widen() {
    var w = Math.max(200, x(endTs));
    timesEl.style.width = w + 'px';
    Array.prototype.forEach.call(rowsEl.querySelectorAll('.glane'), function (l) {
      l.style.width = w + 'px';
    });
    marker();
  }

  function marker() {
    var old = document.getElementById('nowline');
    if (old) old.remove();
    var n = Math.floor(Date.now() / 1000);
    if (n < startTs || n > endTs) return;
    var el = document.createElement('div');
    el.id = 'nowline';
    el.className = 'gnow';
    el.style.left = x(n) + 'px';
    el.title = 'Now';
    rowsEl.appendChild(el);
  }
  setInterval(marker, 60000);

  function updateGridStatus() {
    if (!statusEl) return;
    if (searchState.active) {
      statusEl.style.display = 'none';
      if (emptyEl) emptyEl.hidden = true;
      return;
    }
    if (channels.length > 0) {
      if (emptyEl) emptyEl.hidden = true;
      wrap.hidden = false;
      if (hasNext) {
        statusEl.textContent = '';
        statusEl.style.display = 'none';
      } else {
        statusEl.textContent = 'End of the channel list.';
        statusEl.style.display = 'block';
      }
      return;
    }
    // 0 channels returned
    var filtered = hasActiveFilter(activeFilter);
    if (activeFilter.favorites && !OVERLAY) {
      wrap.hidden = true;
      statusEl.style.display = 'none';
      if (emptyEl) {
        var inScope = (activeFilter.source !== 'all' || activeFilter.category !== 'all');
        emptyEl.innerHTML = inScope
          ? '<b>No favorite channels in ' + esc(filterLabel(activeFilter)) + '.</b><br>' +
            '<div class="row" style="justify-content:center;margin-top:12px">' +
            '<button type="button" id="g-empty-all-scope">Show all in ' +
              esc(filterLabel({source: activeFilter.source, category: activeFilter.category, favorites: false})) + '</button>' +
            '<button type="button" id="g-empty-clear">Clear filters</button></div>'
          : '<b>No favorite channels yet.</b><br>' +
            'Star a channel to add it here. Press the star next to a channel in the guide.';
        emptyEl.hidden = false;
      }
      return;
    }
    if (emptyEl) emptyEl.hidden = true;
    wrap.hidden = false;
    if (filtered) {
      statusEl.innerHTML = 'No channels match ' + esc(filterLabel(activeFilter)) + '. ' +
        '<button type="button" class="tiny" id="g-status-clear">Clear filters</button>';
      statusEl.style.display = 'block';
    } else {
      statusEl.textContent = SYNCED
        ? (HAS_PLEX ? 'No channels. Check that your Plex DVR has a tuner and a guide.'
                    : 'No channels. Check that a tuner and a guide source are added.')
        : (HAS_PLEX ? 'Fetching your channels and guide from Plex. This takes a minute '
                    : 'Fetching your channels and guide. This takes a minute ') +
          'the first time, and the page fills in as it arrives.';
      statusEl.style.display = 'block';
      if (!SYNCED && !OVERLAY) setTimeout(function () { location.reload(); }, 8000);
    }
  }

  if (emptyEl) {
    emptyEl.addEventListener('click', function (e) {
      if (e.target.closest('#g-empty-all-scope')) {
        activeFilter.favorites = false;
        savedFilter = cloneFilter(activeFilter);
        saveFilter(savedFilter);
        updateFilterControls();
        reloadGrid();
      } else if (e.target.closest('#g-empty-clear')) {
        activeFilter = defaultFilter();
        savedFilter = defaultFilter();
        saveFilter(savedFilter);
        updateFilterControls();
        loadMeta('all');
        reloadGrid();
      }
    });
  }

  if (statusEl) {
    statusEl.addEventListener('click', function (e) {
      if (e.target.closest('#g-status-clear')) {
        activeFilter = defaultFilter();
        savedFilter = defaultFilter();
        saveFilter(savedFilter);
        updateFilterControls();
        loadMeta('all');
        reloadGrid();
      }
    });
  }

  function buildGuideUrl(opts) {
    var p = filterQueryParams(activeFilter);
    p.set('paged', '1');
    p.set('limit', String(opts.limit || CH_PAGE));
    p.set('start', String(opts.start));
    p.set('hours', String(opts.hours));
    if (opts.direction) p.set('direction', opts.direction);
    if (opts.cursor) p.set('cursor', opts.cursor);
    if (opts.anchor) p.set('anchor', opts.anchor);
    if (opts.vcns) p.set('vcns', opts.vcns);
    if (incEl && incEl.value) p.set('f', incEl.value);
    if (excEl && excEl.value) p.set('x', excEl.value);
    return '/api/tv/guide?' + p.toString();
  }

  function clearGridDom() {
    timesEl.innerHTML = '';
    rowsEl.innerHTML = '';
    channels = [];
    rowByVcn = {};
    seenAirings = {};
    chunks = [];
    startTs = anchor;
    endTs = anchor;
    prevCursor = null;
    nextCursor = null;
    hasPrev = false;
    hasNext = false;
    busyDown = false;
    busyUp = false;
    busyRight = false;
    busyLeft = false;
  }

  function applyWindowPayload(d, highlightVcn, scrollBlock) {
    clearGridDom();
    startTs = d.start;
    endTs = d.end;
    guideStart = d.guide_start;
    guideEnd = d.guide_end;
    chunks = [];
    for (var cs = d.start; cs < d.end; cs += CHUNK) {
      chunks.push({start: cs, end: Math.min(d.end, cs + CHUNK)});
    }
    if (!chunks.length) chunks.push({start: d.start, end: d.end});
    prevCursor = d.prev_cursor || null;
    nextCursor = d.next_cursor || null;
    hasPrev = !!d.has_prev;
    hasNext = !!d.has_next;

    if (d.applied_filter && d.applied_filter.fallback_applied) {
      activeFilter = {
        source: d.applied_filter.source || 'all',
        category: d.applied_filter.category || 'all',
        categoryKind: d.applied_filter.category_kind || '',
        favorites: !!d.applied_filter.favorites
      };
      savedFilter = cloneFilter(activeFilter);
      saveFilter(savedFilter);
      updateFilterControls();
      loadMeta(activeFilter.source);
    }

    drawTicks(startTs, endTs);
    (d.channels || []).forEach(appendChannel);
    widen();
    updateGridStatus();
    fitGridSoon();
    scheduleNudge();
    pinOverlays();

    if (highlightVcn) {
      var targetRow = document.getElementById('channel-' + highlightVcn);
      if (targetRow) {
        targetRow.classList.add('ghit');
        targetRow.scrollIntoView({block: scrollBlock || 'center', inline: 'nearest'});
        targetRow.focus({preventScroll: true});
      }
    } else {
      adjustScroll(0, 0);
    }
  }

  function reloadGrid() {
    requestEpoch += 1;
    var myEpoch = requestEpoch;
    if (activeCtrl) activeCtrl.abort();
    if (appendVAbort) appendVAbort.abort();
    if (appendHAbort) appendHAbort.abort();
    activeCtrl = new AbortController();

    busyV(true);
    var url = buildGuideUrl({start: anchor, hours: 6, limit: CH_PAGE});
    return fetch(url, {signal: activeCtrl.signal})
      .then(function (r) {
        if (!r.ok) throw new Error('HTTP ' + r.status);
        return r.json();
      })
      .then(function (d) {
        if (myEpoch !== requestEpoch) return;
        applyWindowPayload(d, null);
        return fillViewport(myEpoch);
      })
      .catch(function (err) {
        if (err && err.name === 'AbortError') return;
        if (myEpoch !== requestEpoch) return;
        if (statusEl) {
          statusEl.innerHTML = 'Could not load guide. ' + CEReport.button({
            error: 'Loading guide failed: ' + (err && err.message || err),
            screen: 'guide'
          });
          statusEl.style.display = 'block';
        }
      })
      .finally(function () {
        if (myEpoch === requestEpoch) busyV(false);
      });
  }

  function jumpToPosition(pos) {
    var normPos = String(pos || '').trim().toLowerCase();
    if (!normPos) return Promise.resolve(false);
    var p = filterQueryParams(activeFilter);
    p.set('position', normPos);
    p.set('start', String(anchor));
    p.set('hours', '6');
    p.set('limit', String(CH_PAGE));
    if (incEl && incEl.value) p.set('f', incEl.value);
    if (excEl && excEl.value) p.set('x', excEl.value);

    var jumpCtrl = new AbortController();
    var startEpoch = requestEpoch;
    return fetch('/api/tv/guide/jump?' + p.toString(), {signal: jumpCtrl.signal})
      .then(function (r) {
        return r.json().then(function (d) { return {status: r.status, d: d}; });
      })
      .then(function (res) {
        if (startEpoch !== requestEpoch) return false;
        if (res.status !== 200 || !res.d || !res.d.ok) {
          if (jumpErr) {
            jumpErr.textContent = (res.d && res.d.error) || 'Could not jump to that position.';
            jumpErr.hidden = false;
          }
          return false;
        }
        requestEpoch += 1;
        var myEpoch = requestEpoch;
        if (activeCtrl) activeCtrl.abort();
        if (appendVAbort) appendVAbort.abort();
        if (appendHAbort) appendHAbort.abort();

        closeJumpPop();
        var block = normPos === 'top' ? 'start' : normPos === 'bottom' ? 'end' : 'center';
        applyWindowPayload(res.d.window, res.d.target_vcn, block);
        fillViewport(myEpoch);
        return true;
      })
      .catch(function (err) {
        if (err && err.name === 'AbortError') return false;
        if (jumpErr) {
          jumpErr.textContent = 'Jump failed: ' + (err && err.message || err);
          jumpErr.hidden = false;
        }
        return false;
      });
  }

  function jumpToChannel(vcn, opts) {
    var quiet = opts && opts.quiet;
    var p = filterQueryParams(activeFilter);
    p.set('vcn', vcn);
    p.set('start', String(anchor));
    p.set('hours', '6');
    p.set('limit', String(CH_PAGE));
    if (incEl && incEl.value) p.set('f', incEl.value);
    if (excEl && excEl.value) p.set('x', excEl.value);

    var jumpCtrl = new AbortController();
    var startEpoch = requestEpoch;
    return fetch('/api/tv/guide/jump?' + p.toString(), {signal: jumpCtrl.signal})
      .then(function (r) {
        return r.json().then(function (d) { return {status: r.status, d: d}; });
      })
      .then(function (res) {
        if (startEpoch !== requestEpoch) return false;
        if (res.status !== 200 || !res.d || !res.d.ok) {
          if (!quiet && jumpErr) {
            jumpErr.textContent = (res.d && res.d.error) || ('Channel ' + vcn + ' is not in the guide.');
            jumpErr.hidden = false;
            if (jumpInput) { jumpInput.focus(); jumpInput.select(); }
          }
          return false;
        }
        requestEpoch += 1;
        var myEpoch = requestEpoch;
        if (activeCtrl) activeCtrl.abort();
        if (appendVAbort) appendVAbort.abort();
        if (appendHAbort) appendHAbort.abort();

        closeJumpPop();
        if (res.d.filter_cleared) {
          activeFilter = defaultFilter();
          filterTemporarilyCleared = true;
          updateFilterControls();
          loadMeta('all');
          showRestorePill(res.d.cleared_reason || ('Showing all channels to reach ' + res.d.target_vcn));
        } else if (filterTemporarilyCleared && hasActiveFilter(savedFilter)) {
          showRestorePill(res.d.cleared_reason || ('Showing all channels to reach ' + res.d.target_vcn));
        } else {
          filterTemporarilyCleared = false;
          hideRestorePill();
        }
        applyWindowPayload(res.d.window, res.d.target_vcn);
        fillViewport(myEpoch);
        return true;
      })
      .catch(function (err) {
        if (err && err.name === 'AbortError') return false;
        if (!quiet && jumpErr) {
          jumpErr.textContent = 'Jump failed: ' + (err && err.message || err);
          jumpErr.hidden = false;
        }
        return false;
      });
  }

  function activeWindowHours() {
    return Math.max(1, Math.min(24, Math.round((endTs - startTs) / 3600) || 4));
  }

  function loadNextChannels(myEpoch) {
    if (myEpoch == null) myEpoch = requestEpoch;
    if (myEpoch !== requestEpoch || busyDown || !hasNext || !nextCursor) return Promise.resolve();
    busyDown = true;
    busyV(true);
    if (appendVAbort) appendVAbort.abort();
    appendVAbort = new AbortController();

    var url = buildGuideUrl({
      start: startTs,
      hours: activeWindowHours(),
      limit: CH_PAGE,
      direction: 'after',
      cursor: nextCursor
    });
    return fetch(url, {signal: appendVAbort.signal})
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (myEpoch !== requestEpoch || !d || !d.ok) return;
        (d.channels || []).forEach(appendChannel);
        nextCursor = d.next_cursor || nextCursor;
        hasNext = !!d.has_next;

        if (channels.length > MAX_CHANNELS) {
          var dropCount = channels.length - MAX_CHANNELS;
          var beforeH = rowsEl.scrollHeight;
          var dropped = channels.splice(0, dropCount);
          dropped.forEach(dropEntry);
          var afterH = rowsEl.scrollHeight;
          var delta = beforeH - afterH;
          if (delta > 0) adjustScroll(null, Math.max(0, wrap.scrollTop - delta));
          if (channels.length) {
            prevCursor = formatCursor(channels[0].vcn);
            hasPrev = true;
          }
        }
        widen();
        updateGridStatus();
        scheduleNudge();
        pinOverlays();
      })
      .catch(function (err) {
        if (err && err.name === 'AbortError') return;
      })
      .finally(function () {
        if (myEpoch === requestEpoch) {
          busyDown = false;
          busyV(false);
        }
      });
  }

  function loadPrevChannels(myEpoch) {
    if (myEpoch == null) myEpoch = requestEpoch;
    if (myEpoch !== requestEpoch || busyUp || !hasPrev || !prevCursor) return Promise.resolve();
    busyUp = true;
    busyV(true);
    if (appendVAbort) appendVAbort.abort();
    appendVAbort = new AbortController();

    var url = buildGuideUrl({
      start: startTs,
      hours: activeWindowHours(),
      limit: CH_PAGE,
      direction: 'before',
      cursor: prevCursor
    });
    return fetch(url, {signal: appendVAbort.signal})
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (myEpoch !== requestEpoch || !d || !d.ok) return;
        var items = d.channels || [];
        if (items.length) {
          var beforeH = rowsEl.scrollHeight;
          prependChannels(items);
          var afterH = rowsEl.scrollHeight;
          var addedH = afterH - beforeH;
          if (addedH > 0) adjustScroll(null, wrap.scrollTop + addedH);
        }
        prevCursor = d.prev_cursor || prevCursor;
        hasPrev = !!d.has_prev;

        if (channels.length > MAX_CHANNELS) {
          var dropCount = channels.length - MAX_CHANNELS;
          var dropped = channels.splice(channels.length - dropCount, dropCount);
          dropped.forEach(dropEntry);
          if (channels.length) {
            nextCursor = formatCursor(channels[channels.length - 1].vcn);
            hasNext = true;
          }
        }
        widen();
        updateGridStatus();
        scheduleNudge();
        pinOverlays();
      })
      .catch(function (err) {
        if (err && err.name === 'AbortError') return;
      })
      .finally(function () {
        if (myEpoch === requestEpoch) {
          busyUp = false;
          busyV(false);
        }
      });
  }

  function fetchTimeChunkBatches(fromTs, hours, signal) {
    var batches = [];
    for (var i = 0; i < channels.length; i += CH_PAGE) {
      batches.push(channels.slice(i, i + CH_PAGE).map(function (c) { return c.vcn; }).join(','));
    }
    return Promise.all(batches.map(function (vcnCsv) {
      var p = new URLSearchParams();
      p.set('paged', '1');
      p.set('vcns', vcnCsv);
      p.set('start', String(fromTs));
      p.set('hours', String(hours));
      if (activeFilter.categoryKind === 'genre' && activeFilter.category !== 'all') {
        p.set('category', activeFilter.category);
        p.set('category_kind', 'genre');
      }
      if (incEl && incEl.value) p.set('f', incEl.value);
      if (excEl && excEl.value) p.set('x', excEl.value);
      return fetch('/api/tv/guide?' + p.toString(), {signal: signal})
        .then(function (r) { return r.json(); });
    }));
  }

  function evictTimeEdge(keepNewStart, isRight) {
    if (isRight) {
      chunks.shift();
      var newStart = chunks[0].start;
      var removedPx = ((newStart - keepNewStart) / 60) * PX_PER_MIN;
      Array.prototype.forEach.call(timesEl.querySelectorAll('.gtick'), function (el) {
        if (+el.dataset.t < newStart) el.remove();
      });
      Array.prototype.forEach.call(rowsEl.querySelectorAll('.gprog'), function (el) {
        if (+el.dataset.e <= newStart) {
          delete seenAirings[el.dataset.aid];
          el.remove();
        }
      });
      startTs = newStart;
      repositionAll();
      adjustScroll(Math.max(0, wrap.scrollLeft - removedPx), null);
    } else {
      chunks.pop();
      var newEnd = chunks[chunks.length - 1].end;
      Array.prototype.forEach.call(timesEl.querySelectorAll('.gtick'), function (el) {
        if (+el.dataset.t >= newEnd) el.remove();
      });
      Array.prototype.forEach.call(rowsEl.querySelectorAll('.gprog'), function (el) {
        if (+el.dataset.b >= newEnd) {
          delete seenAirings[el.dataset.aid];
          el.remove();
        }
      });
      endTs = newEnd;
    }
  }

  function loadNextTime(myEpoch) {
    if (myEpoch == null) myEpoch = requestEpoch;
    if (myEpoch !== requestEpoch || busyRight || !channels.length) return Promise.resolve();
    if (guideEnd && endTs >= guideEnd) return Promise.resolve();
    busyRight = true;
    busyH(true);
    if (appendHAbort) appendHAbort.abort();
    appendHAbort = new AbortController();

    var from = endTs, to = endTs + CHUNK;
    return fetchTimeChunkBatches(from, 6, appendHAbort.signal)
      .then(function (results) {
        if (myEpoch !== requestEpoch) return;
        endTs = to;
        chunks.push({start: from, end: to});
        drawTicks(from, to);
        results.forEach(function (d) {
          if (!d || !d.ok) return;
          if (d.guide_end) guideEnd = d.guide_end;
          (d.channels || []).forEach(function (item) {
            var vcn = item.channel && item.channel.number;
            if (vcn && rowByVcn[vcn]) placePrograms(item, rowByVcn[vcn]);
          });
        });
        if (chunks.length > MAX_CHUNKS) {
          evictTimeEdge(chunks[0].start, true);
        }
        widen();
        scheduleNudge();
        pinOverlays();
      })
      .catch(function (err) {
        if (err && err.name === 'AbortError') return;
      })
      .finally(function () {
        if (myEpoch === requestEpoch) {
          busyRight = false;
          busyH(false);
        }
      });
  }

  function loadPrevTime(myEpoch) {
    if (myEpoch == null) myEpoch = requestEpoch;
    var minStart = anchor;
    if (myEpoch !== requestEpoch || busyLeft || !channels.length || startTs <= minStart) {
      return Promise.resolve();
    }
    busyLeft = true;
    busyH(true);
    if (appendHAbort) appendHAbort.abort();
    appendHAbort = new AbortController();

    var from = startTs - CHUNK, to = startTs;
    return fetchTimeChunkBatches(from, 6, appendHAbort.signal)
      .then(function (results) {
        if (myEpoch !== requestEpoch) return;
        var addedPx = ((to - from) / 60) * PX_PER_MIN;
        startTs = from;
        chunks.unshift({start: from, end: to});
        repositionAll();
        drawTicks(from, to);
        results.forEach(function (d) {
          if (!d || !d.ok) return;
          (d.channels || []).forEach(function (item) {
            var vcn = item.channel && item.channel.number;
            if (vcn && rowByVcn[vcn]) placePrograms(item, rowByVcn[vcn]);
          });
        });
        adjustScroll(wrap.scrollLeft + addedPx, null);
        if (chunks.length > MAX_CHUNKS) {
          evictTimeEdge(startTs, false);
        }
        widen();
        scheduleNudge();
        pinOverlays();
      })
      .catch(function (err) {
        if (err && err.name === 'AbortError') return;
      })
      .finally(function () {
        if (myEpoch === requestEpoch) {
          busyLeft = false;
          busyH(false);
        }
      });
  }

  function fillViewport(myEpoch) {
    var guard = 0;
    function step() {
      if (myEpoch !== requestEpoch || guard++ > 6) return Promise.resolve();
      if (wrap.scrollWidth <= wrap.clientWidth + 200 && (!guideEnd || endTs < guideEnd) && channels.length) {
        return loadNextTime(myEpoch).then(step);
      }
      if (wrap.scrollHeight <= wrap.clientHeight + 40 && hasNext) {
        return loadNextChannels(myEpoch).then(step);
      }
      return Promise.resolve();
    }
    return step();
  }

  rowsEl.addEventListener('click', function (e) {
    var blk = e.target.closest('.gprog');
    if (!blk || !blk.dataset.aid) return;
    if (OVERLAY && CE.Player && +blk.dataset.b <= Date.now() / 1000 &&
        !blk.classList.contains('drm')) {
      CE.Player.watch(blk.dataset.vcn);
      return;
    }
    if (window.openProgram) window.openProgram(blk.dataset.aid);
  });

  function pinOverlays() {
    if (!loadV || !loadH) return;
    loadV.style.transform = 'translate(' + wrap.scrollLeft + 'px,' + wrap.scrollTop + 'px)';
    loadV.style.width = wrap.clientWidth + 'px';
    loadV.style.bottom = 'auto';
    loadV.style.top = (wrap.clientHeight - 96) + 'px';
    loadH.style.transform = 'translate(' + wrap.scrollLeft + 'px,' + wrap.scrollTop + 'px)';
    loadH.style.height = wrap.clientHeight + 'px';
    loadH.style.right = 'auto';
    loadH.style.left = (wrap.clientWidth - 150) + 'px';
  }

  function busyV(on) { if (loadV) { loadV.classList.toggle('on', on); if (on) pinOverlays(); } }
  function busyH(on) { if (loadH) { loadH.classList.toggle('on', on); if (on) pinOverlays(); } }

  function nudge() {
    pendingNudge = false;
    pinOverlays();
    var sl = wrap.scrollLeft, vis = sl + wrap.clientWidth, edge = sl + 10;
    var blocks = rowsEl.querySelectorAll('.gprog');
    for (var i = 0; i < blocks.length; i++) {
      var el = blocks[i], bx = +el.dataset.x, bw = +el.dataset.w;
      if (bx + bw < sl || bx > vis) continue;
      var pin = el.firstChild;
      if (!pin) continue;
      var want = edge - bx;
      if (want < 0) want = 0;
      if (bx + bw < sl + 46) want = 0;
      var max = bw - 46;
      if (max < 0) max = 0;
      if (want > max) want = max;
      var cur = +(el.dataset.off || -1);
      if (Math.abs(cur - want) > 0.5) {
        pin.style.transform = 'translateX(' + want + 'px)';
        pin.style.width = (bw - want) + 'px';
        el.dataset.off = String(want);
      }
    }
  }

  function scheduleNudge() {
    if (pendingNudge) return;
    pendingNudge = true;
    requestAnimationFrame(nudge);
  }

  wrap.addEventListener('scroll', function () {
    scheduleNudge();
    if (ignoreScroll) return;
    if (wrap.scrollTop + wrap.clientHeight > wrap.scrollHeight - ROW_H * 6) loadNextChannels();
    if (wrap.scrollTop < ROW_H * 4 && hasPrev) loadPrevChannels();
    if (wrap.scrollLeft + wrap.clientWidth > wrap.scrollWidth - 400) loadNextTime();
    if (wrap.scrollLeft < 150) loadPrevTime();
  });

  // ---- Boot ----
  updateFilterControls();
  loadMeta(activeFilter.source);
  var initialChannel = (wrap.dataset.channel || '').trim();
  if (!initialChannel && OVERLAY && window.parent !== window) {
    try {
      var pnum = window.parent.document.getElementById('tvpnum');
      if (pnum && pnum.textContent) initialChannel = pnum.textContent.trim();
    } catch (e) {}
  }
  if (initialChannel) {
    jumpToChannel(initialChannel, {quiet: true}).then(function (ok) {
      if (!ok) reloadGrid();
    });
  } else {
    reloadGrid();
  }
})();
