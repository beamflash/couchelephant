// Shared page behavior: theme switch, header, panels, sync button.
// Loaded by base.html after ce.js, sources.js and smartfilter.js.
// Theme switch. The document already carries the right theme from the head
// script; this only handles the click and remembers the answer.
(function () {
  var btn = document.getElementById('themebtn');
  if (!btn) return;
  var root = document.documentElement, meta = document.getElementById('themecolor');
  // Keep the browser chrome in step with the page. Read the value from the
  // stylesheet rather than repeating the hex here, so there is one source.
  function paintChrome() {
    if (meta) meta.setAttribute('content',
      getComputedStyle(root).getPropertyValue('--bg').trim() || '#040c15');
  }
  var txt = document.getElementById('themelabel');
  function label() {
    var to = root.getAttribute('data-theme') === 'light' ? 'dark' : 'light';
    btn.title = 'Switch to ' + to + ' theme';
    btn.setAttribute('aria-label', btn.title);
    if (txt) txt.textContent = to === 'light' ? 'Light mode' : 'Dark mode';
  }
  paintChrome(); label();
  btn.addEventListener('click', function () {
    var next = root.getAttribute('data-theme') === 'light' ? 'dark' : 'light';
    root.setAttribute('data-theme', next);
    try { localStorage.setItem('ce-theme', next); } catch (e) {}
    paintChrome(); label();
    // Signed in, the choice belongs to the account, so it follows the person
    // to another browser. Signed out there is nobody to attach it to and the
    // local copy above is the whole story.
    try {
      fetch('/api/theme', {method: 'POST', body: new URLSearchParams({theme: next})});
    } catch (e) {}
  });
  // Follow the system only while the user has expressed no preference.
  try {
    window.matchMedia('(prefers-color-scheme: light)').addEventListener('change', function (e) {
      if (root.getAttribute('data-theme-from') === 'account') return;
      if (localStorage.getItem('ce-theme')) return;
      root.setAttribute('data-theme', e.matches ? 'light' : 'dark');
      paintChrome(); label();
    });
  } catch (e) {}
})();

// Tab bar. Ludodex slides the underline and bursts sparks on click, inside a
// single-page app. These pages are server rendered, so the click ends in a
// page load and the slide would never be seen. Instead the bar remembers the
// tab you came from: on load it puts the line back there, then moves it to the
// tab you are on. The slide plays after the page is up, so it costs nothing.
// Adapted from CodeFronts "Particle Burst" CSS tabs (MIT), see THIRD_PARTY.md.
(function () {
  var nav = document.getElementById('ptnav'), line = document.getElementById('ptline');
  if (!nav || !line) return;
  var tabs = nav.querySelectorAll('.pt-tab');
  var here = nav.dataset.tab || '';
  var active = nav.querySelector('.pt-tab.active') || tabs[0];
  if (!active) return;

  function sit(el, animate) {
    line.classList.toggle('move', !!animate);
    line.style.left = el.offsetLeft + 'px';
    line.style.width = el.offsetWidth + 'px';
  }

  // The spark palette follows the theme, so the burst stays visible on paper
  // as well as on the dark ground.
  function colours() {
    var cs = getComputedStyle(document.documentElement);
    return ['--accent', '--live-dot', '--ok', '--info-fg', '--bad']
      .map(function (n) { return cs.getPropertyValue(n).trim() || '#2bb5a8'; });
  }

  function burst(el) {
    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
    var r = el.getBoundingClientRect(), nr = nav.getBoundingClientRect();
    var cx = r.left - nr.left + nav.scrollLeft + r.width / 2;
    var cy = r.top - nr.top + r.height / 2;
    var pal = colours();
    for (var i = 0; i < 8; i++) {
      var sp = document.createElement('span');
      sp.className = 'pt-spark';
      sp.style.left = cx + 'px';
      sp.style.top = cy + 'px';
      sp.style.background = pal[i % pal.length];
      var angle = (i / 8) * Math.PI * 2, dist = 32 + Math.random() * 18;
      sp.style.setProperty('--dx', Math.cos(angle) * dist + 'px');
      sp.style.setProperty('--dy', Math.sin(angle) * dist + 'px');
      nav.appendChild(sp);
      (function (el2) { setTimeout(function () { el2.remove(); }, 700); })(sp);
    }
  }

  var from = null;
  try { from = sessionStorage.getItem('ce-tab'); } catch (e) {}
  var prev = from && from !== here
    ? nav.querySelector('.pt-tab[data-t="' + from + '"]') : null;

  // Start under the tab that was left, with no transition, then move.
  sit(prev || active, false);
  if (prev) {
    requestAnimationFrame(function () {
      requestAnimationFrame(function () { sit(active, true); burst(active); });
    });
  }
  try { sessionStorage.setItem('ce-tab', here); } catch (e) {}

  // A tab already under the pointer still bursts, so a click always answers.
  tabs.forEach(function (t) {
    t.addEventListener('click', function () {
      if (t === active) burst(t);
    });
  });

  window.addEventListener('resize', function () { sit(active, false); });
})();

// The program panel. It lives here rather than on the guide, because the
// schedule and a pass both open the same thing.
// ---- program overlay ----
// One place to see a program and decide what to record. It lists every
// airing, not just the one clicked, because choosing the live broadcast over a
// rebroadcast is the entire point of this app.
(function () {
  var ovl = document.getElementById('ovl'), box = document.getElementById('ovlbox');
  if (!ovl || !box) return;

  var esc = CE.esc, when = CE.fmtWhen, coarse = CE.coarse;
  function close() { ovl.classList.remove('show'); box.innerHTML = ''; }

  ovl.addEventListener('click', function (e) { if (e.target === ovl) close(); });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && ovl.classList.contains('show')) close();
  });

  function pickBest(airings) {
    var usable = airings.filter(function (a) { return !a.drm; });
    if (!usable.length) return null;
    var live = usable.filter(function (a) { return a.premiere; });
    var pool = live.length ? live : usable;
    return pool.reduce(function (m, a) { return a.b < m.b ? a : m; });
  }

  function render(d) {
    var best = pickBest(d.airings);
    var h = '';
    if (d.dry_run) {
      h += '<div class="banner warn ovlnote">Preview mode is on, so nothing is ' +
           'sent to ' + (CE.plex() ? 'Plex' : 'the recorder') + '. Turn it off in <a href="/settings"><b>Settings</b></a> ' +
           'to record.</div>';
    }
    h += '<div class="ovlhead">';
    if (d.thumb) h += '<img class="ovlthumb" src="' + esc(d.thumb) + '" alt="">';
    h += '<div class="ovlmeta">';
    if (d.parent && d.parent !== d.title) h += '<div class="parent">' + esc(d.parent) + '</div>';
    h += '<h2>' + esc(d.title) + '</h2>';
    var bits = [];
    if (d.year) bits.push(d.year);
    (d.genres || []).slice(0, 3).forEach(function (g) { bits.push(esc(g)); });
    if (bits.length) h += '<div class="parent">' + bits.join(' &middot; ') + '</div>';
    if (d.summary) h += '<div class="sum">' + esc(d.summary) + '</div>';
    h += '</div><button class="ovlclose" id="ovlx" aria-label="Close">&times;</button></div>';

    // Why this is recording, before the list of airings, because it is the
    // first thing anyone opening a scheduled program wants to know.
    if (d.why) {
      h += '<div class="optbar ' + (d.why.who === 'ce' ? 'ce' : 'plex') + '">' +
           '<i class="own ' + (d.why.who === 'ce' ? 'ce' : 'plex') + '"></i>' +
           '<span>' + esc(d.why.text) + '</span></div>';
    }

    h += '<div class="ovlsec"><h3>Airings</h3>';
    d.airings.forEach(function (a) {
      var isBest = best && a.id === best.id;
      h += '<div class="air' + (isBest ? ' best' : '') + '">';
      h += a.logo ? '<img src="/logo/' + esc(a.vcn) + '" alt="">' : '<span style="width:40px"></span>';
      h += '<div><div class="when">' + when(a.b) + '</div>' +
           '<div class="ch">' + esc(a.vcn) + ' ' + esc(a.call_sign) +
           (a.premiere ? ' &middot; <b>LIVE</b>' : '') + (a.drm ? ' &middot; DRM' : '') + '</div></div>';
      h += '<div class="act">';
      if (a.ours) {
        h += '<span class="pill ok">scheduled</span> ' +
             '<button class="danger" data-cancel="' + esc(a.id) + '">Cancel</button>';
      } else if (a.drm) h += '<span class="pill bad">cannot record</span>';
      else if (d.dry_run) {
        h += '<button disabled title="Preview mode is on">Record</button>';
      } else h += '<button data-rec="' + esc(a.id) + '">Record</button>';
      h += '</div></div>';
    });
    if (best && d.airings.length > 1) {
      h += '<div class="note" style="margin-top:10px">Highlighted is the live broadcast. ' +
           'The others are repeats of the same program.</div>';
    }
    h += '</div>';

    // What Plex is actually holding for this recording. The point is to see
    // that a setting took effect, so this reads Plex's own copy rather than
    // what the pass asked for.
    if ((d.settings || []).length) {
      h += '<div class="ovlsec"><h3>Recording settings</h3><dl class="setlist">';
      d.settings.forEach(function (s) {
        h += '<dt>' + esc(s.label) + '</dt><dd>' + esc(s.value) + '</dd>';
      });
      h += '</dl><div class="note" style="margin-top:8px">As Plex has them, ' +
           'read back from the server.</div></div>';
    }

    if ((d.teams || []).length) {
      h += '<div class="ovlsec"><h3>Teams</h3><div class="row">';
      d.teams.forEach(function (t) {
        h += t.followed
          ? '<span class="pill ok">Following ' + esc(t.name) + '</span>'
          : '<button data-team="' + t.id + '">Follow ' + esc(t.name) + '</button>';
      });
      h += '</div><div class="note" style="margin-top:8px">A pass records every game this ' +
           'team plays, always from the live broadcast.</div></div>';
    }

    h += '<div class="ovlfoot"><span class="note" id="ovlmsg">';
    if (d.scheduled_by_us) h += 'CouchElephant scheduled this.';
    else if (d.scheduled) h += (CE.plex() ? 'Plex' : 'The recorder') + ' already has this: <b>' + esc(d.scheduled) + '</b>.';
    h += '</span></div>';
    box.innerHTML = h;

    document.getElementById('ovlx').addEventListener('click', close);
    box.querySelectorAll('[data-rec]').forEach(function (b) {
      b.addEventListener('click', function () { openOptions(b.dataset.rec, d); });
    });
    box.querySelectorAll('[data-cancel]').forEach(function (b) {
      b.addEventListener('click', function () {
        post('/api/record/cancel', {airing_id: b.dataset.cancel}, b, b.dataset.cancel);
      });
    });
    box.querySelectorAll('[data-team]').forEach(function (b) {
      b.addEventListener('click', function () { post('/api/pass', {team_id: b.dataset.team}, b); });
    });
  }

  function say(text, kind) {
    var msg = document.getElementById('ovlmsg');
    if (!msg) return;
    msg.className = 'note said' + (kind ? ' ' + kind : '');
    msg.textContent = text;
    if (kind === 'bad' && text) {
      msg.insertAdjacentHTML('beforeend', ' ' + CEReport.button({error: text}));
    }
    // The panel scrolls, and the reply sits at its foot. Bring it into view or
    // a failure looks the same as no response at all.
    if (msg.scrollIntoView) msg.scrollIntoView({block: 'nearest', behavior: 'smooth'});
  }

  // ---- the options step ----
  // Plex offers more than "record this". It can also follow the series or the
  // team, and each choice carries its own settings. Those come from Plex's own
  // template, so this panel shows whatever Plex offers rather than a list
  // copied here that would go stale.
  var optState = null;

  // One row per option. The little rectangle says whose feature it is, so the
  // two systems read as one list rather than two lists the user has to join up.
  // The option row and the Plex setting renderer are shared. See
  // static/js/ce.js: they existed twice and had already drifted.
  

  // Which side owns the recording. Plex settings map onto one Plex
  // subscription; CouchElephant settings do not, so CouchElephant has to keep
  // the rule and pin each airing itself. Saying which is about to happen is
  // the point of the bar at the top.
  function verdict() {
    var t = optState.templates[optState.pick];
    if (optState.who === 'couchelephant') return 'rec';
    return (optState.nets.length || optState.chans.length) && !t.one_shot ? 'ce' : 'plex';
  }

  // Only the parts that change are redrawn. Rebuilding the panel on every
  // checkbox would close the dropdown under the user's finger.
  function paintOptions() {
    optState.picker.paint();
    var v = verdict(), bar = document.getElementById('optbar');
    if (bar && v === 'rec') {
      bar.className = 'optbar ce';
      bar.innerHTML = '<i class="own ce"></i><span><b>CouchElephant records ' +
        'this.</b> You can watch it from the start while it is still recording. ' +
        (CE.plexTakes() ? 'When it has ended it goes into your Plex library.' : '') + '</span>';
    } else if (bar) {
      bar.className = 'optbar ' + v;
      bar.innerHTML = '<i class="own ' + v + '"></i>' + (v === 'ce' || !CE.plex()
        ? '<span><b>CouchElephant schedule.</b> It watches the guide and books ' +
          'each airing itself' + (CE.plex() ? ', because a Plex rule takes one channel and you ' +
          'have named more than one source.' : '.') + '</span>'
        : '<span><b>Plex schedule.</b> This becomes an ordinary Plex recording, ' +
          'and Plex takes it from here.</span>');
    }
  }

  function renderOptions(o, prog, airingId) {
    var t = optState.templates[optState.pick];
    var h = '';
    h += '<div class="ovlhead"><div class="ovlmeta">';
    h += '<div class="parent">Record</div><h2>' + esc(o.title) + '</h2>';
    h += '</div><button class="ovlclose" id="ovlx" aria-label="Close">&times;</button></div>';

    h += '<div class="optbar" id="optbar"></div>';

    h += '<div class="ovlsec"><h3>What to record</h3>';
    optState.templates.forEach(function (x, i) {
      h += '<label class="pickrow' + (i === optState.pick ? ' on' : '') + '">' +
           '<input type="radio" name="tpl" value="' + i + '"' +
           (i === optState.pick ? ' checked' : '') + '>' +
           '<span>' + esc(x.title) + '</span>' +
           '<span class="note">' + (x.one_shot ? 'this broadcast only'
             : 'keeps matching new airings') + '</span></label>';
    });
    h += '</div>';

    h += '<div class="ovlsec"><h3>Options</h3>';
    h += '<div class="ownkey"><span><i class="own ce"></i>CouchElephant</span>' +
         (CE.plex() ? '<span><i class="own plex"></i>Plex DVR</span>' : '') + '</div>';
    if (t.one_shot) {
      h += '<div class="note" style="margin-bottom:10px">CouchElephant has already set ' +
           '<b>Limit to channel</b> and <b>Limit to airing time</b> to the broadcast ' +
           'you picked.' + (CE.plex() ? ' That is what stops Plex choosing a repeat.' : '') + '</div>';
    }
    h += '<div class="optgrid">' + CE.recorderField(optState.who) + '</div>';
    // Plex settings, Filter networks, Filter channels: shared, see sources.js.
    h += optState.picker.sections(t.settings, t.one_shot,
      'A single broadcast is already one channel at one time, so there is ' +
      'nothing to narrow.');
    h += '</div>';

    h += '<div class="ovlfoot">' +
         '<button class="primary" id="optgo">Schedule</button>' +
         '<button id="optback">Back</button>' +
         '<span class="note" id="ovlmsg"></span></div>';
    box.innerHTML = h;

    document.getElementById('ovlx').addEventListener('click', close);
    document.getElementById('optback').addEventListener('click', function () {
      window.openProgram(prog.airing_id || airingId);
    });
    box.querySelectorAll('input[name=tpl]').forEach(function (r) {
      r.addEventListener('change', function () {
        optState.pick = +r.value;
        renderOptions(o, prog, airingId);
      });
    });

    optState.picker.wire();
    var recby = document.getElementById('recby');
    if (recby) {
      recby.addEventListener('change', function () {
        optState.who = recby.value;
        paintOptions();
      });
    }

    document.getElementById('optgo').addEventListener('click', function (e) {
      var vals = {};
      box.querySelectorAll('[data-set]').forEach(function (el) {
        vals[el.dataset.set] = el.dataset.bool ? (el.checked ? 'true' : 'false') : el.value;
      });
      post('/api/record', {
        airing_id: airingId, template: optState.pick,
        settings: JSON.stringify(vals),
        networks: JSON.stringify(optState.nets),
        channels: JSON.stringify(optState.chans),
        recorder: CE.recorderChoice()
      }, e.target, airingId);
    });
    paintOptions();
  }

  function openOptions(airingId, prog) {
    box.innerHTML = '<div class="empty">Asking ' + (CE.plex() ? 'Plex' : 'the guide') + ' what it can record...</div>';
    fetch('/api/record/options?airing_id=' + encodeURIComponent(airingId))
      .then(function (r) { return r.json(); })
      .then(function (o) {
        if (!o.ok) { box.innerHTML = '<div class="empty">' + esc(o.error) + '</div>'; return; }
        optState = {templates: o.templates, pick: 0, opts: o, nets: [], chans: [],
                    who: o.recorder && o.recorder.available ? o.recorder['default'] : ''};
        optState.picker = new CE.SourcePicker(optState, paintOptions);
        renderOptions(o, prog, airingId);
      })
      .catch(function (e) { box.innerHTML = '<div class="empty">' + esc(e) + '</div>'; });
  }

  function post(url, data, btn, reopen) {
    btn.disabled = true;
    var old = btn.textContent;
    btn.textContent = 'Working...';
    say('Working...', '');
    var body = new URLSearchParams(data);
    fetch(url, {method: 'POST', body: body})
      .then(function (r) {
        return r.text().then(function (t) {
          var j;
          try { j = JSON.parse(t); }
          // A proxy error page or a traceback is not JSON. Show the status
          // instead of dying in the parser, where nothing reaches the user.
          catch (e) { j = {ok: false, error: 'HTTP ' + r.status + ': ' + t.slice(0, 200)}; }
          return {ok: r.ok, j: j};
        });
      })
      .then(function (res) {
        if (res.j.ok) {
          // A recording that will not reach Plex says so now, in plain text,
          // not green: the booking worked and the folder still needs a fix.
          say((res.j.message || 'Done.') + (res.j.warning ? ' ' + res.j.warning : ''),
              res.j.warning ? '' : 'ok');
          btn.textContent = 'Done';
          // Show the program again so the airing row reflects what just
          // happened: a scheduled airing offers Cancel, a canceled one Record.
          // Keep the grid behind the overlay honest too, rather than leaving a
          // block that still looks unscheduled until the next page load.
          var blk = document.querySelector('.gprog[data-aid="' +
            String(reopen).replace(/"/g, '\\"') + '"]');
          if (blk) {
            var on = url.indexOf('cancel') === -1;
            blk.classList.toggle('sched-ce', on);
            var t = blk.querySelector('.t');
            if (t && on && !t.querySelector('.rec')) {
              t.insertAdjacentHTML('afterbegin', '<i class="rec"></i>');
            }
            if (t && !on) { var i = t.querySelector('.rec'); if (i) i.remove(); }
          }
          if (reopen) setTimeout(function () { window.openProgram(reopen); }, 650);
        } else {
          say(res.j.error || res.j.message || ('Request failed (HTTP ' + res.ok + ').'), 'bad');
          btn.disabled = false; btn.textContent = old;
        }
      })
      .catch(function (e) {
        say('Could not reach CouchElephant: ' + e, 'bad');
        btn.disabled = false; btn.textContent = old;
      });
  }

  // ---- a booking Plex refused ----
  //
  // Its own panel, because the program panel answers "what is this and when
  // is it on", and the only question here is why it did not record. Before
  // this existed a failure showed nowhere at all: the row simply never
  // appeared, and 364 refused bookings looked exactly like a quiet week.
  function renderFailure(f) {
    var h = '';
    h += '<div class="ovlhead"><div class="ovlmeta">';
    h += '<div class="parent">' + esc(f.parent || 'Not recording') + '</div>';
    h += '<h2>' + esc(f.title) + '</h2>';
    h += '</div><button class="ovlclose" id="ovlx" aria-label="Close">&times;</button></div>';

    h += '<div class="banner bad ovlnote"><b>This will not record.</b> ' +
         (CE.plex() ? 'CouchElephant asked Plex to schedule it and Plex refused' : 'CouchElephant could not book it') +
         (f.attempts > 1 ? ', ' + f.attempts + ' times' : '') + '.</div>';

    h += '<div class="ovlsec"><h3>The broadcast</h3><dl class="kv">';
    h += '<dt>When</dt><dd>' + esc(when(f.b)) + '</dd>';
    if (f.vcn) h += '<dt>Channel</dt><dd>' + esc(f.vcn) + '</dd>';
    if (f.pass_name) h += '<dt>Asked by</dt><dd>the ' + esc(f.pass_name) + ' pass</dd>';
    h += '<dt>Tried</dt><dd>' + (f.attempts || 1) + ' time' +
         ((f.attempts || 1) === 1 ? '' : 's') +
         (f.first_at ? ', first ' + esc(when(f.first_at)) : '') +
         (f.last_at ? ', last ' + esc(when(f.last_at)) : '') + '</dd>';
    h += '</dl></div>';

    // Verbatim, in a code block. Plex's message is often the only thing that
    // names what to change, and a paraphrase loses exactly that part.
    h += '<div class="ovlsec"><h3>' + (CE.plex() ? 'What Plex said' : 'What it said') + '</h3>';
    h += '<pre class="errbox">' + esc(f.error || 'No error was recorded.') + '</pre>';
    h += CEReport.button({error: (f.title || '') + ': ' + (f.error || 'No error was recorded.'),
                          screen: 'recordings'});
    if (!f.in_guide) {
      h += '<div class="note">That broadcast has left the ' + (CE.plex() ? 'Plex ' : '') + 'guide, so there ' +
           'is nothing left to book. It will come back if the guide carries it ' +
           'again.</div>';
    }
    h += '</div>';

    h += '<div class="ovlfoot">';
    h += '<button class="primary" id="failretry"' + (f.in_guide ? '' : ' disabled') +
         '>Try again</button>';
    h += '<button id="failclose">Close</button>';
    h += '<span class="note" id="ovlmsg"></span></div>';
    box.innerHTML = h;

    document.getElementById('ovlx').addEventListener('click', close);
    document.getElementById('failclose').addEventListener('click', close);
    var go = document.getElementById('failretry');
    if (f.in_guide) {
      go.addEventListener('click', function (e) {
        var btn = e.target;
        btn.disabled = true; btn.textContent = 'Working...';
        say('Asking Plex again...', '');
        fetch('/api/schedule/retry',
              {method: 'POST', body: new URLSearchParams({airing_id: f.airing_id})})
          .then(function (r) { return r.text().then(function (t) {
            var j; try { j = JSON.parse(t); }
            catch (err) { j = {ok: false, error: 'HTTP ' + r.status + ': ' + t.slice(0, 200)}; }
            return j;
          }); })
          .then(function (j) {
            if (!j.ok) {
              say(j.error || (CE.plex() ? 'Plex refused it again.' : 'It was refused again.'), 'bad');
              btn.disabled = false; btn.textContent = 'Try again';
              return;
            }
            say('Scheduled.', 'ok');
            btn.textContent = 'Scheduled';
            // Both views are redrawn, not just this row. A retry that worked
            // has to clear the red block in the calendar too, and leaving one
            // of the two stale is how a fixed thing keeps looking broken.
            setTimeout(function () { location.reload(); }, 700);
          })
          .catch(function (err) {
            say('Could not reach CouchElephant: ' + err, 'bad');
            btn.disabled = false; btn.textContent = 'Try again';
          });
      });
    }
  }

  window.openFailure = function (aid) {
    box.innerHTML = '<div class="empty">Loading...</div>';
    ovl.classList.add('show');
    fetch('/api/schedule/failure?airing_id=' + encodeURIComponent(aid))
      .then(function (r) { return r.json(); })
      .then(function (d) {
        if (!d.ok) { box.innerHTML = '<div class="empty">' + esc(d.error) + '</div>'; return; }
        renderFailure(d.failure);
      })
      .catch(function (e) { box.innerHTML = '<div class="empty">' + esc(e) + '</div>'; });
  };

  window.openProgram = function (aid) {
    box.innerHTML = '<div class="empty">Loading...</div>';
    ovl.classList.add('show');
    fetch('/api/program?airing_id=' + encodeURIComponent(aid))
      .then(function (r) { return r.json(); })
      .then(function (d) { d.error ? box.innerHTML = '<div class="empty">' + esc(d.error) + '</div>' : render(d); })
      .catch(function (e) { box.innerHTML = '<div class="empty">' + esc(e) + '</div>'; });
  };
})();

// The settings window. One file renders it, so the gear can show it over the
// page you are on while /settings still serves the same thing whole.
window.wireSettings = function (root) {
  var nav = root.querySelector('#setnav'), tabs = root.querySelector('#settabs'),
      content = root.querySelector('#setcontent'), q = root.querySelector('#setq'),
      none = root.querySelector('#setnone'),
      advBox = root.querySelector('#showadvsettings');
  if (!nav || !tabs || !content) return;
  var secs = Array.prototype.slice.call(content.querySelectorAll('section'));

  function advOn() { return !!(advBox && advBox.checked); }

  function applyAdvanced(on) {
    nav.querySelectorAll('.nav-item[data-advanced="1"]').forEach(function (b) {
      b.hidden = !on;
    });
    content.querySelectorAll('[data-advanced="1"]').forEach(function (el) {
      if (el.tagName !== 'SECTION') el.hidden = !on;
    });
    if (!on) {
      var activeNav = nav.querySelector('.nav-item.sel');
      if (activeNav && activeNav.dataset.sec === 'ai') show('live');
    }
  }

  function show(sec, tab) {
    nav.querySelectorAll('.nav-item').forEach(function (b) {
      b.classList.toggle('sel', b.dataset.sec === sec);
    });
    var mine = secs.filter(function (s) { return s.dataset.sec === sec; });
    if (!mine.length) return;
    tab = tab || mine[0].dataset.tab;
    // A section with one tab shows no tab strip. A single tab is not a choice.
    tabs.innerHTML = mine.length > 1 ? mine.map(function (s) {
      // While searching, each tab says how many matches it holds.
      var n = s.querySelectorAll('.sethit').length;
      return '<button type="button" class="tab' + (s.dataset.tab === tab ? ' sel' : '') +
             '" data-tab="' + s.dataset.tab + '">' + s.dataset.tabLabel +
             (n ? ' <span class="hits">' + n + '</span>' : '') + '</button>';
    }).join('') : '';
    tabs.querySelectorAll('.tab').forEach(function (b) {
      b.addEventListener('click', function () { show(sec, b.dataset.tab); });
    });
    secs.forEach(function (s) {
      s.hidden = !(s.dataset.sec === sec && s.dataset.tab === tab);
    });
    content.scrollTop = 0;
    // Bring the chosen tab into view when the strip is scrolled.
    var cur = tabs.querySelector('.tab.sel');
    if (cur) {
      if (cur.offsetLeft < tabs.scrollLeft) tabs.scrollLeft = cur.offsetLeft;
      else if (cur.offsetLeft + cur.offsetWidth > tabs.scrollLeft + tabs.clientWidth)
        tabs.scrollLeft = cur.offsetLeft + cur.offsetWidth - tabs.clientWidth;
    }
    tabFade();
  }

  // Fade whichever edge of the tab strip has more tabs past it.
  var tabbar = root.querySelector('#settabbar');
  function tabFade() {
    if (!tabbar) return;
    var more = tabs.scrollWidth - tabs.clientWidth - tabs.scrollLeft;
    tabbar.classList.toggle('fade-l', tabs.scrollLeft > 1);
    tabbar.classList.toggle('fade-r', more > 1);
  }
  tabs.addEventListener('scroll', tabFade, {passive: true});
  function onResize() {
    if (!document.contains(tabs)) { window.removeEventListener('resize', onResize); return; }
    tabFade();
  }
  window.addEventListener('resize', onResize);
  // A plain mouse wheel scrolls the strip sideways when it overflows.
  tabs.addEventListener('wheel', function (e) {
    if (tabs.scrollWidth <= tabs.clientWidth || Math.abs(e.deltaX) > Math.abs(e.deltaY)) return;
    tabs.scrollLeft += e.deltaY;
    e.preventDefault();
  }, {passive: false});

  // A search result goes to the setting itself: the tab that holds it,
  // scrolled into view. Enter in the search box steps to the next match.
  var hitAt = -1;
  function goToHit(hit) {
    var sec = hit.closest('section[data-sec]');
    if (!sec) return;
    show(sec.dataset.sec, sec.dataset.tab);
    requestAnimationFrame(function () {
      hit.scrollIntoView({block: 'center', behavior: 'smooth'});
    });
  }
  function hitsIn(secName) {
    return Array.prototype.filter.call(root.querySelectorAll('.sethit'), function (h) {
      var sec = h.closest('section[data-sec]');
      return sec && (!secName || sec.dataset.sec === secName);
    });
  }
  nav.querySelectorAll('.nav-item').forEach(function (b) {
    b.addEventListener('click', function () {
      var mine = q && q.value.trim() ? hitsIn(b.dataset.sec) : [];
      if (mine.length) { hitAt = hitsIn().indexOf(mine[0]); goToHit(mine[0]); }
      else show(b.dataset.sec);
    });
  });

  if (advBox) {
    advBox.addEventListener('change', function () {
      var on = advBox.checked;
      applyAdvanced(on);
      if (q && q.value.trim()) search();
      fetch('/settings/ai-advanced', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({show_advanced_settings: on ? '1' : '0'}),
      }).catch(function () {});
    });
  }

  // Search across every section, not just the one on screen, and say where
  // each match lives so the answer is one click away.
  function search() {
    var term = (q.value || '').trim().toLowerCase();
    root.querySelectorAll('.sethit').forEach(function (e) { e.classList.remove('sethit'); });
    if (!term) {
      nav.querySelectorAll('.nav-item').forEach(function (b) {
        b.hidden = (b.dataset.advanced === '1' && !advOn());
        var h = b.querySelector('.hits'); if (h) h.remove();
      });
      if (none) none.hidden = true;
      return;
    }
    var any = false;
    nav.querySelectorAll('.nav-item').forEach(function (b) {
      if (b.dataset.advanced === '1' && !advOn()) {
        b.hidden = true;
        var h0 = b.querySelector('.hits'); if (h0) h0.remove();
        return;
      }
      var hits = 0;
      secs.filter(function (s) {
        return s.dataset.sec === b.dataset.sec && !(s.dataset.advanced === '1' && !advOn());
      }).forEach(function (s) {
        s.querySelectorAll('[data-find]').forEach(function (f) {
          if (!advOn() && f.closest('[data-advanced="1"]')) return;
          var hay = (f.dataset.find + ' ' + f.textContent).toLowerCase();
          if (hay.indexOf(term) !== -1) { hits++; f.classList.add('sethit'); }
        });
      });
      b.hidden = hits === 0;
      if (hits) any = true;
      var h = b.querySelector('.hits');
      if (hits) {
        if (!h) { h = document.createElement('span'); h.className = 'hits'; b.appendChild(h); }
        h.textContent = hits;
      } else if (h) h.remove();
    });
    if (none) none.hidden = any;
    // Go straight to the first match, so a search answers itself.
    var all = hitsIn();
    hitAt = all.length ? 0 : -1;
    if (all.length) goToHit(all[0]);
    else {
      var first = nav.querySelector('.nav-item:not([hidden])');
      if (first) show(first.dataset.sec);
    }
  }
  if (q) {
    q.addEventListener('input', search);
    q.addEventListener('keydown', function (e) {
      if (e.key !== 'Enter') return;
      e.preventDefault();
      var all = hitsIn();
      if (!all.length) return;
      hitAt = (hitAt + 1) % all.length;
      goToHit(all[hitAt]);
    });
  }

  // Saving stays in the window. The endpoints redirect back to the settings
  // page, which a fetch follows and reads as success.
  // A check reports a verdict rather than a saved marker: a tick or a cross,
  // and the sentence that says what to do about it.
  function runCheck(f) {
    var out = f.parentElement.querySelector('.verdict');
    var btn = f.querySelector('button'), old = btn ? btn.textContent : '';
    if (out) {
      out.hidden = false;
      out.className = 'verdict busy';
      out.querySelector('.vtext').textContent = 'Checking...';
    }
    if (btn) { btn.disabled = true; btn.textContent = 'Checking...'; }
    fetch(f.action, {method: 'POST', headers: {Accept: 'application/json'},
                     body: new URLSearchParams(new FormData(f))})
      .then(function (r) { return r.json(); })
      .then(function (j) {
        if (out) {
          out.className = 'verdict ' + (j.ok ? 'ok' : 'bad');
          out.querySelector('.vtext').textContent = j.detail || (j.ok ? 'Fine.' : 'Failed.');
        }
      })
      .catch(function (err) {
        if (out) {
          out.className = 'verdict bad';
          out.querySelector('.vtext').textContent =
            'Could not reach CouchElephant itself: ' + err;
        }
      })
      .then(function () { if (btn) { btn.disabled = false; btn.textContent = old; } });
  }

  // The longest wait only means something while the early start is on.
  (function () {
    var on = root.querySelector('#livestartearly'), row = root.querySelector('#livestartwaitrow');
    if (!on || !row) return;
    function show() { row.style.display = on.checked ? '' : 'none'; }
    on.addEventListener('change', show);
    show();
  })();

  // The alerts list is drawn by the server: a saved destination, a test's
  // answer and a found chat all come back on the page the save redirects to.
  // Put that section in place of this one, so you see what happened.
  function freshAlerts(html) {
    var sel = 'section[data-sec="notify"][data-tab="dests"]';
    var fresh = new DOMParser().parseFromString(html, 'text/html').querySelector(sel);
    var old = root.querySelector(sel);
    if (!fresh || !old) return;
    fresh = document.importNode(fresh, true);
    fresh.hidden = old.hidden;
    old.replaceWith(fresh);
    secs[secs.indexOf(old)] = fresh;
    fresh.querySelectorAll('form.setform').forEach(wireForm);
  }

  root.querySelectorAll('form.setform').forEach(wireForm);
  function wireForm(f) {
    f.addEventListener('submit', function (e) {
      e.preventDefault();
      if (f.dataset.verdict) { runCheck(f); return; }
      // A Save button can sit in another section and belong to this form by its
      // form attribute, so the button that was pressed is the one to read.
      var btn = e.submitter || f.querySelector('button'),
          tell = (btn && btn.parentElement && btn.parentElement.querySelector('.saved')) ||
        f.querySelector('.saved') || (f.parentElement && f.parentElement.querySelector('.saved'));
      var old = btn ? btn.textContent : '';
      if (btn) { btn.disabled = true; btn.textContent = 'Working...'; }
      fetch(f.action, {method: 'POST', body: new URLSearchParams(new FormData(f))})
        .then(function (r) {
          if (r.ok && f.action.indexOf('/settings/notify/') !== -1) {
            return r.text().then(freshAlerts);
          }
          if (tell) {
            tell.className = 'saved on' + (r.ok ? '' : ' bad');
            tell.textContent = r.ok ? 'Saved' : 'Failed';
            setTimeout(function () { tell.className = 'saved'; }, 2400);
          }
          if (btn) { btn.disabled = false; btn.textContent = old; }
          // Removing a user changes what the window lists, so that one reloads
          // rather than leaving a row that no longer exists on screen.
          if (f.action.indexOf('/delete') !== -1) location.reload();
        })
        .catch(function () {
          if (tell) { tell.className = 'saved on bad'; tell.textContent = 'Failed'; }
          if (btn) { btn.disabled = false; btn.textContent = old; }
        });
    });
  }

  // ---- Notifications: each type shows only its own fields --------------
  root.querySelectorAll('select.destkind').forEach(function (sel) {
    var form = sel.form;
    function apply() {
      var k = sel.value;
      form.querySelectorAll('[data-kinds]').forEach(function (f) {
        var on = f.dataset.kinds.split(' ').indexOf(k) !== -1;
        f.hidden = !on;
        if (!on) return;
        var labels = JSON.parse(f.dataset.labels || '{}'), helps = JSON.parse(f.dataset.helps || '{}');
        var lab = f.querySelector('label'), help = f.querySelector('.help');
        if (lab && labels[k]) lab.textContent = labels[k];
        if (help) help.textContent = helps[k] || '';
        var wh = f.querySelector('input[name="webhook"]');
        if (wh) {
          wh.type = k === 'webhook' ? 'text' : 'password';
          wh.placeholder = k === 'webhook' ? 'http://192.168.1.10:8791/notify'
                                           : 'https://discord.com/api/webhooks/...';
        }
      });
    }
    sel.addEventListener('change', apply);
    apply();
  });

  // ---- Storage: where recordings go -----------------------------------
  // Its own scope: this function's other panels use the same short names.
  (function () {
  var storage = root.querySelector('#storage');
  if (!storage) return;
  {
    var q$ = function (id) { return root.querySelector('#' + id); };
    var gb = CE.gb;
    var say = function (el, ok, text) { el.className = 'note' + (ok ? ' ok' : ' bad'); el.textContent = text; };
    var post = function (url, data) {
      return fetch(url, {method: 'POST', body: new URLSearchParams(data)}).then(CE.readJson);
    };
    var fill = function (d) {
      q$('recfolder').value = d.folder;
      q$('recspace').textContent = d.free == null ? 'Free space is not known for this folder.'
        : gb(d.free) + ' free of ' + gb(d.total) + '.' +
          (d.low ? ' That is low: a long game in HD takes about 20 GB.' : '');
      q$('recspace').className = 'help' + (d.low ? ' bad' : '');
      q$('recproblem').hidden = !d.problem; q$('recproblem').textContent = d.problem || '';
      q$('recolder').hidden = !d.older.length;
      q$('recolder').textContent = d.older.length
        ? 'Older recordings stay where they were recorded and still play: ' + d.older.join(', ') : '';
      q$('recdockernote').hidden = !d.docker;
      q$('recdefault').hidden = d.is_default;
      q$('libfolder').value = d.library_setting;
      q$('libnow').textContent = d.library;
    };
    var load = function () {
      fetch('/api/storage').then(CE.readJson).then(function (d) { if (d.ok) fill(d); });
    };
    var saveRec = function (folder) {
      var msg = q$('recmsg');
      post('/api/storage/recordings', {folder: folder}).then(function (d) {
        if (!d.ok) { say(msg, false, d.error); return; }
        fill(d); say(msg, true, 'Saved. New recordings go here.');
      }).catch(function () { say(msg, false, 'That did not work.'); });
    };
    q$('recsave').addEventListener('click', function () { saveRec(q$('recfolder').value); });
    q$('recdefault').addEventListener('click', function () { saveRec(''); });
    q$('libsave').addEventListener('click', function () {
      var msg = q$('libmsg');
      post('/api/library-folder', {folder: q$('libfolder').value}).then(function (d) {
        if (!d.ok) { say(msg, false, d.error); return; }
        if (!d.writable) { say(msg, false, d.why); return; }
        say(msg, true, 'Saved.'); load();
      }).catch(function () { say(msg, false, 'That did not work.'); });
    });
    // A plain list of folders: click one to go in, "Use this folder" to pick it.
    var picker = q$('recpicker');
    var browse = function (path) {
      fetch('/api/storage/browse?path=' + encodeURIComponent(path || '')).then(CE.readJson)
        .then(function (d) {
          if (!d.ok) { picker.innerHTML = '<div class="help bad">' + CE.esc(d.error) + '</div>'; return; }
          var h = '<div class="row"><b>' + CE.esc(d.path || 'This computer') + '</b>' +
            (d.free != null ? ' <span class="help">' + gb(d.free) + ' free</span>' : '') + '</div>';
          if (d.up != null) h += '<button type="button" class="tiny" data-go="' + CE.esc(d.up) + '">Up one level</button> ';
          if (d.path) h += '<button type="button" class="tiny primary" data-use="' + CE.esc(d.path) + '">Use this folder</button>';
          h += '<ul>' + d.folders.map(function (f) {
            return '<li><button type="button" class="linkish" data-go="' + CE.esc(f) + '">' +
              CE.esc(f.split(/[\\/]/).filter(Boolean).pop() || f) + '</button></li>';
          }).join('') + '</ul>';
          if (!d.folders.length) h += '<div class="help">No folders inside.</div>';
          picker.innerHTML = h;
        });
    };
    picker.addEventListener('click', function (e) {
      var b = e.target.closest('button'); if (!b) return;
      if (b.dataset.go != null) browse(b.dataset.go);
      if (b.dataset.use != null) { q$('recfolder').value = b.dataset.use; picker.hidden = true; }
    });
    q$('recbrowse').addEventListener('click', function () {
      picker.hidden = !picker.hidden;
      if (!picker.hidden) browse(q$('recfolder').value);
    });

    // The header bar's switch saves the moment it is flipped.
    var barOn = q$('storagebar');
    barOn.addEventListener('change', function () {
      var msg = q$('storagebarmsg');
      post('/settings/recorder', {storage_bar: barOn.checked ? '1' : '0'}).then(function () {
        say(msg, true, 'Saved.');
        if (CE.refreshStorageBar) CE.refreshStorageBar();
      }).catch(function () {
        barOn.checked = !barOn.checked;
        say(msg, false, 'That did not work.');
      });
    });

    // The biggest recordings, with a two-step delete that stays on this list.
    var bigList = q$('bigrecs'), bigSure = null, bigItems = [], bigBusy = false;
    var drawBig = function () {
      if (!bigItems.length) { bigList.innerHTML = '<li class="help">No finished recordings yet.</li>'; return; }
      bigList.innerHTML = bigItems.map(function (it) {
        var sure = bigSure === it.id;
        return '<li class="bigrow" data-id="' + it.id + '"><span class="bigsize">' + CE.gb(it.bytes) +
          '</span><span class="bigname"><b>' + CE.esc(it.title) + '</b>' +
          (it.subtitle ? ' <span class="dim">' + CE.esc(it.subtitle) + '</span>' : '') + '</span>' +
          (sure
            ? '<button type="button" class="tiny danger sure" data-bigdel="1">Yes, delete the recording and its file</button>' +
              '<button type="button" class="tiny" data-bigkeep="1">Keep it</button>' +
              // The server's words, the same the Recordings tab's delete says.
              '<span class="dim tiny bigsay" role="alert">' + CE.esc(it.delete_confirm || '') + '</span>'
            : '<button type="button" class="tiny danger" data-bigdel="1">Delete</button>') + '</li>';
      }).join('');
    };
    var loadBig = function () {
      fetch('/api/storage/biggest').then(CE.readJson).then(function (d) {
        if (!d.items) throw new Error('no list');
        bigItems = d.items; bigSure = null; drawBig();
      }).catch(function () {
        say(q$('bigmsg'), false, 'Could not load the biggest recordings. Try again in a moment.');
      });
    };
    bigList.addEventListener('click', function (e) {
      var row = e.target.closest('.bigrow'); if (!row) return;
      var id = +row.dataset.id;
      if (e.target.closest('[data-bigkeep]')) { bigSure = null; drawBig(); return; }
      if (!e.target.closest('[data-bigdel]')) return;
      if (bigSure !== id) {
        bigSure = id; drawBig();
        var yes = bigList.querySelector('[data-id="' + id + '"] [data-bigdel]');
        if (yes) yes.focus();
        return;
      }
      // One delete at a time: a second press while it runs does nothing.
      if (bigBusy) return;
      bigBusy = true;
      bigSure = null;
      fetch('/api/tv/recordings/' + id + '/delete', {method: 'POST',
        headers: {'Content-Type': 'application/x-www-form-urlencoded'}, body: ''})
        .then(CE.readJson).then(function (j) {
          var msg = q$('bigmsg');
          if (j.ok) {
            // Gone from the list at once; the refetch then fills in the next biggest.
            bigItems = bigItems.filter(function (x) { return x.id !== id; });
            say(msg, true, 'Deleted.');
            drawBig(); loadBig(); load();
            if (CE.refreshStorageBar) CE.refreshStorageBar();
          } else {
            say(msg, false, j.error || 'Could not delete it.');
            drawBig();
          }
        }).catch(function () { say(q$('bigmsg'), false, 'That did not work.'); drawBig(); })
        .then(function () { bigBusy = false; });
    });
    loadBig();
    load();
  }
  })();

  // ---- Devices: the address the apps use -------------------------------
  var appAddr = root.querySelector('#appaddrsave');
  if (appAddr) {
    appAddr.addEventListener('click', function () {
      var msg = root.querySelector('#appaddrmsg');
      fetch('/settings/app-address', {method: 'POST',
        body: new URLSearchParams({address: root.querySelector('#appaddr').value})})
        .then(CE.readJson).then(function (d) {
          msg.className = 'note' + (d.ok ? ' ok' : ' bad');
          msg.textContent = d.ok ? 'Saved.' : d.error;
          if (d.ok) {
            // The QR code is drawn from the address, so draw it again.
            var qr = root.querySelector('#connectqr');
            if (qr) { qr.style.display = ''; qr.src = '/api/connect.svg?t=' + Date.now(); }
          }
        });
    });
  }

  // ---- Remote access: Cloudflare fields only when it is picked ---------
  var am = root.querySelector('#am'), cfbox = root.querySelector('#cfbox');
  if (am && cfbox) am.addEventListener('change', function () { cfbox.hidden = am.value !== 'cloudflare'; });

  // ---- Guide: time zone from this browser ------------------------------
  var tzb = root.querySelector('#tzbrowser'),
      tzsel = root.querySelector('select[name="timezone"]');
  if (tzb && tzsel) {
    var here = '';
    try { here = Intl.DateTimeFormat().resolvedOptions().timeZone || ''; } catch (e) {}
    var offered = here && Array.prototype.some.call(tzsel.options, function (o) { return o.value === here; });
    if (offered && tzsel.value !== here) {
      tzb.hidden = false;
      tzb.textContent = 'Use this browser\'s time zone (' + here + ')';
      tzb.addEventListener('click', function () { tzsel.value = here; tzb.hidden = true; });
    }
  }

  // ---- Help and about: updates and the log ---------------------------
  var upd = root.querySelector('#updcheck');
  if (upd) {
    upd.addEventListener('click', function () {
      var say = root.querySelector('#updsay');
      upd.disabled = true; say.className = 'note'; say.textContent = 'Checking...';
      fetch('/api/update/check', {method: 'POST'}).then(CE.readJson).then(function (d) {
        upd.disabled = false;
        if (!d.ok) { say.className = 'note bad'; say.textContent = d.error || 'Could not check.'; return; }
        say.className = 'note ok';
        say.textContent = d.latest && d.latest !== d.current
          ? 'Version ' + d.latest + ' is available.' : 'You have the latest version.';
      }).catch(function () { upd.disabled = false; say.className = 'note bad'; say.textContent = 'Could not check.'; });
    });
  }
  var logshow = root.querySelector('#logshow');
  if (logshow) {
    logshow.addEventListener('click', function () {
      var box = root.querySelector('#logtext');
      fetch('/api/server-log?lines=300').then(CE.readJson).then(function (d) {
        box.hidden = false;
        box.textContent = (d.ok && d.text) ? d.text : 'Nothing logged in the last week.';
        box.scrollTop = box.scrollHeight;
      });
    });
    root.querySelector('#logdl').addEventListener('click', function () {
      location.href = '/api/server-log?download=1&lines=5000';
    });
  }

  // ---- Users: edit a password or access in place ------------------------
  var plist = root.querySelector('#peoplelist');
  if (plist) {
    plist.addEventListener('click', function (e) {
      var b = e.target.closest('.useredit-open'); if (!b) return;
      var row = plist.querySelector('.useredit-row[data-uid="' + b.dataset.uid + '"]');
      if (row) row.hidden = !row.hidden;
    });
    plist.addEventListener('submit', function (e) {
      var f = e.target.closest('form.useredit'); if (!f) return;
      e.preventDefault();
      var say = f.querySelector('.note');
      fetch(f.action, {method: 'POST', body: new URLSearchParams(new FormData(f))})
        .then(CE.readJson).then(function (d) {
          say.className = 'note' + (d.ok ? ' ok' : ' bad');
          say.textContent = d.ok ? 'Saved.' : d.error;
          if (d.ok) {
            f.querySelector('[name="password"]').value = '';
            var cell = f.closest('tr').previousElementSibling.querySelector('.userrole');
            if (cell) cell.textContent = d.role === 'admin' ? 'Administrator' : 'Standard';
          }
        });
    });
  }

  // ---- People: add a person -------------------------------------------
  //
  // Answers in place: the new row joins the list, so the window stays open
  // on People whether it is the overlay or the whole page.
  var addUser = root.querySelector('#adduser');
  if (addUser) {
    addUser.addEventListener('submit', function (e) {
      e.preventDefault();
      var msg = root.querySelector('#addusermsg'),
          btn = addUser.querySelector('button.primary');
      btn.disabled = true;
      fetch(addUser.action, {method: 'POST', body: new URLSearchParams(new FormData(addUser))})
        .then(CE.readJson)
        .then(function (d) {
          btn.disabled = false;
          msg.className = 'note' + (d.ok ? ' ok' : ' bad');
          if (!d.ok) { msg.textContent = d.error || 'That did not work.'; return; }
          msg.textContent = 'Added ' + d.username + '.';
          var list = root.querySelector('#peoplelist'),
              empty = root.querySelector('#peopleempty');
          var tr = document.createElement('tr'),
              name = document.createElement('td'), role = document.createElement('td'),
              act = document.createElement('td'), b = document.createElement('b');
          b.textContent = d.username; name.appendChild(b);
          role.className = 'tiny dim userrole';
          role.textContent = d.role === 'admin' ? 'Administrator' : 'Standard';
          act.style.textAlign = 'right';
          var f = document.createElement('form');
          f.method = 'post'; f.action = '/settings/users/' + d.id + '/delete';
          f.className = 'setform'; f.style.margin = '0';
          var rm = document.createElement('button');
          rm.className = 'tiny danger'; rm.textContent = 'Remove';
          f.appendChild(rm); act.appendChild(f);
          tr.appendChild(name); tr.appendChild(role); tr.appendChild(act);
          list.appendChild(tr); list.hidden = false;
          if (empty) empty.hidden = true;
          wireForm(f);
          addUser.reset();
        })
        .catch(function () {
          btn.disabled = false;
          msg.className = 'note bad'; msg.textContent = 'That did not work.';
        });
    });
  }

  // ---- Use away from home -------------------------------------------
  //
  // The server refuses to turn it on while a way in has no password, and says
  // which fix applies. The fix is a small form here, then the switch retries.
  var away = root.querySelector('#away');
  if (away) {
    var awayon = away.querySelector('#awayon'), awaymsg = away.querySelector('#awaymsg'),
        awayfix = away.querySelector('#awayfix'), awaycheck = away.querySelector('#awaycheck'),
        awayfor = '', dbox = away.querySelector('#awaydomainbox');

    var post = function (url, data) {
      return fetch(url, {method: 'POST', body: new URLSearchParams(data)})
        .then(function (r) { return r.json(); });
    };
    var drawCheck = function () {
      fetch('/api/away/check').then(function (r) { return r.json(); }).then(function (d) {
        awaycheck.textContent = '';
        var h = document.createElement('div');
        h.className = 'help';
        h.textContent = 'What is safe, and what is not:';
        awaycheck.appendChild(h);
        d.items.forEach(function (i) {
          var row = document.createElement('div');
          row.className = 'row';
          var pill = document.createElement('span');
          pill.className = 'pill ' + (i.ok ? 'ok' : 'warn');
          pill.textContent = i.ok ? 'Safe' : 'Note';
          var t = document.createElement('span');
          t.textContent = i.name + ': ' + i.say;
          row.appendChild(pill);
          row.appendChild(t);
          awaycheck.appendChild(row);
        });
        awaycheck.hidden = false;
      });
    };
    var fixForm = function (j) {
      awayfor = j.fix;
      awaymsg.textContent = j.error;
      awaymsg.hidden = false;
      awayfix.hidden = false;
      var sel = away.querySelector('#awaysel');
      away.querySelector('#awayuserbox').hidden = j.fix !== 'make_account';
      away.querySelector('#awayselbox').hidden = j.fix !== 'set_passwords';
      sel.textContent = '';
      (j.users || []).forEach(function (u) {
        var o = document.createElement('option');
        o.value = u.id;
        o.textContent = u.username;
        sel.appendChild(o);
      });
      away.querySelector('#awayfixgo').textContent = j.fix === 'make_account'
        ? 'Turn on Local accounts and make this account' : 'Set this password';
    };
    var turnOn = function () {
      return post('/settings/away', {on: '1'}).then(function (j) {
        if (j.ok) {
          awaymsg.hidden = true;
          awayfix.hidden = true;
          awayon.checked = true;
          dbox.hidden = false;
          drawCheck();
        } else {
          awayon.checked = false;
          dbox.hidden = true;
          fixForm(j);
        }
        return j;
      });
    };
    // The domain and its real certificate. The order runs on the server; this
    // asks how it is going until it is done.
    var dsay = away.querySelector('#awaydomainsay'),
        dretry = away.querySelector('#awaydomainretry'),
        dtimer = null;
    var drawDomain = function () {
      fetch('/api/away/domain').then(function (r) { return r.json(); }).then(function (s) {
        dsay.hidden = !s.say;
        dsay.textContent = s.say;
        dsay.className = 'help' + (s.state === 'error' ? ' bad' : '');
        dretry.hidden = !(s.state === 'error' || s.state === 'waiting');
        if (s.state === 'working') {
          dtimer = setTimeout(drawDomain, 2000);
        } else {
          dtimer = null;
          drawCheck();
        }
      });
    };
    var saveDomain = function () {
      var name = away.querySelector('#awaydomain').value;
      post('/settings/away/domain', {domain: name}).then(function (j) {
        if (!j.ok) { dsay.textContent = j.error; dsay.className = 'help bad'; dsay.hidden = false; return; }
        if (!name.trim()) { dsay.hidden = true; dretry.hidden = true; drawCheck(); return; }
        dsay.textContent = 'Getting a certificate...';
        dsay.className = 'help';
        dsay.hidden = false;
        dretry.hidden = true;
        if (dtimer) clearTimeout(dtimer);
        dtimer = setTimeout(drawDomain, 1000);
      });
    };
    away.querySelector('#awaydomainform').addEventListener('submit', function (e) {
      e.preventDefault();
      saveDomain();
    });
    dretry.addEventListener('click', saveDomain);
    if (dbox && dbox.dataset.domain) drawDomain();

    var psay = away.querySelector('#awayproxiessay');
    away.querySelector('#awayproxiesform').addEventListener('submit', function (e) {
      e.preventDefault();
      post('/settings/away/proxies', {proxies: away.querySelector('#awayproxies').value})
        .then(function (j) {
          psay.hidden = false;
          psay.className = 'help' + (j.ok ? '' : ' bad');
          psay.textContent = j.ok ? 'Saved.' : j.error;
          if (j.ok && !awaycheck.hidden) drawCheck();
        });
    });

    awayon.addEventListener('change', function () {
      dbox.hidden = !awayon.checked;
      if (awayon.checked) { turnOn(); return; }
      post('/settings/away', {on: '0'}).then(function () {
        awaycheck.hidden = true;
        awaymsg.hidden = true;
        awayfix.hidden = true;
      });
    });
    awayfix.addEventListener('submit', function (e) {
      e.preventDefault();
      var pw = away.querySelector('#awaypw').value;
      var req = awayfor === 'make_account'
        ? post('/settings/away/account',
               {username: away.querySelector('#awayuser').value, password: pw})
        : post('/settings/away/password',
               {uid: away.querySelector('#awaysel').value, password: pw});
      req.then(function (j) {
        if (!j.ok) { awaymsg.textContent = j.error; awaymsg.hidden = false; return; }
        away.querySelector('#awaypw').value = '';
        return turnOn();
      });
    });
    if (away.dataset.on === '1') drawCheck();
  }

  // ---- Backup and restore -------------------------------------------
  //
  // Three panels over one idea: get your decisions out of this machine and
  // back into it. Export is by hand, snapshots are on a timer, the backing
  // store is live. Each one has its own restore.

  function verdict(el, ok, text) {
    if (!el) return;
    el.hidden = false;
    el.className = 'verdict ' + (ok === null ? 'busy' : ok ? 'ok' : 'bad');
    var t = el.querySelector('.vtext');
    if (t) t.textContent = text;
  }

  var expgo = root.querySelector('#expgo');
  if (expgo) {
    expgo.addEventListener('click', function () {
      var secrets = root.querySelector('#expsecrets');
      // A plain navigation, so the browser saves it the way it saves anything.
      location.href = '/api/export' + (secrets && secrets.checked ? '?secrets=1' : '');
    });
  }

  var impfile = root.querySelector('#impfile');
  if (impfile) {
    var impgo = root.querySelector('#impgo');
    impfile.addEventListener('change', function () {
      var f = impfile.files[0];
      impgo.disabled = true;
      if (!f) return;
      var body = new FormData();
      body.append('file', f);
      verdict(root.querySelector('#impverdict'), null, 'Reading the file...');
      fetch('/api/import/inspect', {method: 'POST', body: body})
        .then(CE.readJson).then(function (d) {
          var v = root.querySelector('#impverdict');
          if (!d.ok) { verdict(v, false, d.error); return; }
          var bits = [];
          Object.keys(d.counts || {}).forEach(function (k) {
            if (d.counts[k]) bits.push(d.counts[k] + ' ' + k.replace(/_/g, ' '));
          });
          verdict(v, true, 'A CouchElephant export' +
            (d.created_at ? ' from ' + new Date(d.created_at * 1000).toLocaleString() : '') +
            (d.includes_secrets ? (CE.plex() ? ', with the Plex token' : ', with its secrets') : '') + '.');
          var what = root.querySelector('#impwhat');
          what.hidden = false;
          what.textContent = bits.length ? 'It holds ' + bits.join(', ') + '.'
                                         : 'It holds nothing.';
          impgo.disabled = false;
        })
        .catch(function (e) { verdict(root.querySelector('#impverdict'), false, String(e)); });
    });

    impgo.addEventListener('click', function () {
      var f = impfile.files[0], msg = root.querySelector('#impmsg');
      if (!f) return;
      var body = new FormData();
      body.append('file', f);
      if (root.querySelector('#impreplace').checked) body.append('replace', '1');
      body.append('secrets', '1');
      impgo.disabled = true; impgo.textContent = 'Importing...';
      fetch('/api/import', {method: 'POST', body: body})
        .then(CE.readJson).then(function (d) {
          msg.className = 'note said ' + (d.ok ? 'ok' : 'bad');
          msg.textContent = d.message || d.error || '';
          impgo.textContent = 'Import';
          impgo.disabled = !d.ok ? false : true;
          if (d.ok) setTimeout(function () { location.reload(); }, 1400);
        })
        .catch(function (e) {
          msg.className = 'note said bad'; msg.textContent = String(e);
          impgo.disabled = false; impgo.textContent = 'Import';
        });
    });
  }

  // ---- snapshot jobs ----
  // ---- Who records ---------------------------------------------------
  //
  // The form is plain. What needs asking is what this machine and Plex can
  // offer: whether the recorder can run at all, which tuner Plex records
  // from, and which folders and libraries a finished recording can go to.
  var recform = root.querySelector('#recform');
  if (recform) {
    var fill = function (sel, items, label) {
      if (!sel) return;
      var want = sel.dataset.value || '';
      var h = '<option value="">Not chosen</option>';
      var seen = false;
      items.forEach(function (it) {
        if (it.value === want) seen = true;
        h += '<option value="' + CE.esc(it.value) + '"' +
             (it.value === want ? ' selected' : '') + '>' + CE.esc(it.label) + '</option>';
      });
      // A saved choice that is not offered any more is still shown, or saving
      // the form for another reason would silently clear it.
      if (want && !seen) {
        h += '<option value="' + CE.esc(want) + '" selected>' + CE.esc(want) +
             ' (not found)</option>';
      }
      sel.innerHTML = h;
    };
    var drawPause = function (paused) {
      var box = root.querySelector('#recpausebtn');
      if (box) box.checked = !!paused;
    };
    var pausebtn = root.querySelector('#recpausebtn');
    if (pausebtn) {
      pausebtn.addEventListener('change', function () {
        fetch('/settings/recorder/pause', {method: 'POST',
          headers: {'Content-Type': 'application/x-www-form-urlencoded'},
          body: 'on=' + (pausebtn.checked ? '1' : '0')})
          .then(CE.readJson).then(function (d) { if (d.ok) drawPause(d.paused); });
      });
    }
    // The box list: one card per HDHomeRun, one line per tuner.
    function drawTuners() {
      var list = root.querySelector('#tunerlist');
      if (!list) return;
      fetch('/api/tv/tuners').then(CE.readJson).then(function (d) {
        if (!d.ok || !root.querySelector('#tunerlist')) return;
        var say = root.querySelector('#tunersay');
        say.textContent = !d.boxes.length
          ? 'No tuner found yet. Add one by address.'
          : d.free + ' of ' + d.total + ' tuners free.';
        var feeds = root.querySelector('#tunerfeeds');
        feeds.hidden = !d.feeds;
        feeds.textContent = d.feeds
          ? 'This server can feed ' + d.feeds + ' live channels at once.' : '';
        root.querySelector('#tunerbridge').hidden = d.can_find_on_network;
        var h = '';
        d.boxes.forEach(function (b) {
          if (b.kind === 'm3u') {
            h += '<div class="tbox' + (b.enabled ? '' : ' off') + '" data-id="' + b.id + '">' +
              '<div class="tbhead"><b>' + CE.esc(b.name) + '</b> <span class="dim">Playlist</span></div>' +
              '<div class="dim tbmeta">Change it in Settings, Channel sources, IPTV playlists.' +
              (b.enabled ? '' : ' / turned off') + '</div>' +
              b.tuners.map(function (t, i) {
                return '<div class="tline ' + t.state + '">Stream ' + (i + 1) + ': ' +
                  CE.esc(t.label) + '</div>';
              }).join('') + '</div>';
            return;
          }
          h += '<div class="tbox' + (b.enabled ? '' : ' off') + '" data-id="' + b.id + '">' +
            '<div class="tbhead"><b>' + CE.esc(b.name) + '</b> <span class="dim">' +
            CE.esc(b.model) + '</span><span class="tbact">' +
            '<button type="button" class="tiny" data-act="toggle" data-on="' +
            (b.enabled ? 0 : 1) + '">' + (b.enabled ? 'Turn off' : 'Turn on') + '</button>' +
            (b.found_by === 'typed'
              ? '<button type="button" class="tiny danger" data-act="remove">Remove</button>' : '') +
            '</span></div><div class="dim tbmeta">' + CE.esc(b.address) + ' / ' +
            (b.found_by === 'typed' ? 'added by you' : b.found_by === 'plex'
              ? (CE.plex() ? 'found from Plex' : 'found automatically') : 'found on your network') +
            (b.enabled ? '' : ' / turned off') + '</div>' +
            '<div class="tbmeta"><label class="dim tiny">Live buffer <select class="tbuf" data-act="buf">' +
            CE.bufOptions(b.live_buffer_seconds || 0) + '</select></label></div>' +
            (b.error ? '<div class="help bad">' + CE.esc(b.error) + '</div>' : '') +
            b.tuners.map(function (t, i) {
              return '<div class="tline ' + t.state + '">Tuner ' + (i + 1) + ': ' +
                CE.esc(t.label) + '</div>';
            }).join('') + '</div>';
        });
        list.innerHTML = h;
      });
    }
    function tunerCall(url, opts) {
      return fetch(url, opts).then(CE.readJson).then(function (d) {
        root.querySelector('#tunererr').textContent = d.ok ? '' : (d.error || 'Did not work.');
        drawTuners();
        return d;
      });
    }
    var tl = root.querySelector('#tunerlist');
    if (tl) {
      tl.addEventListener('click', function (e) {
        var btn = e.target.closest('button[data-act]');
        if (!btn) return;
        var id = btn.closest('.tbox').dataset.id;
        if (btn.dataset.act === 'remove') tunerCall('/api/tv/tuners/' + id, {method: 'DELETE'});
        else tunerCall('/api/tv/tuners/' + id, {method: 'POST',
          headers: {'Content-Type': 'application/x-www-form-urlencoded'},
          body: 'enabled=' + btn.dataset.on});
      });
      tl.addEventListener('change', function (e) {
        var sel = e.target.closest('select[data-act="buf"]');
        if (!sel) return;
        var id = sel.closest('.tbox').dataset.id;
        tunerCall('/api/tv/tuners/' + id, {method: 'POST',
          headers: {'Content-Type': 'application/x-www-form-urlencoded'},
          body: 'live_buffer_seconds=' + encodeURIComponent(sel.value)});
      });
      root.querySelector('#tuneradd').addEventListener('click', function () {
        var inp = root.querySelector('#tuneraddr');
        var buf = root.querySelector('#tunerbuf');
        var btn = this;
        if (!inp.value.trim() || btn.disabled) return;
        // One request at a time: a second click would add the box twice.
        btn.disabled = true;
        tunerCall('/api/tv/tuners', {method: 'POST',
          headers: {'Content-Type': 'application/x-www-form-urlencoded'},
          body: 'address=' + encodeURIComponent(inp.value.trim()) +
            (buf ? '&live_buffer_seconds=' + encodeURIComponent(buf.value) : '')})
          .then(function (d) { btn.disabled = false; if (d.ok) inp.value = ''; },
                function () { btn.disabled = false; });
      });
    }
    CE.guideSources(root);
    if (CE.sdSetup) CE.sdSetup(root);
    if (CE.hdhrSetup) CE.hdhrSetup(root);
    if (CE.playlists) CE.playlists(root);
    fetch('/api/recorder/status').then(CE.readJson).then(function (d) {
      // The window can be closed again before this answers, and then there is
      // nothing left to fill in.
      if (!d.ok || !root.querySelector('#recform')) return;
      drawPause(d.paused);
      // Said only when something is wrong; a working DVR needs no notice.
      var rv = root.querySelector('#recverdict');
      if (d.available) { if (rv) rv.hidden = true; }
      else verdict(rv, false, d.why + (d.plex ? ' Until then every recording is made by Plex.' : ''));
      drawTuners();
      var enc = root.querySelector('#recencsay');
      if (enc && d.encoder) {
        enc.textContent = 'In use now: ' +
          (d.encoder === 'vaapi' ? 'the graphics chip.' : 'the processor.');
      }
      var lib = d.library || {}, hs = root.querySelector('#rechandsay');
      if (hs && d.available && !lib.mounted) {
        hs.textContent = 'There is no ' + lib.path + ' folder on this container, so ' +
          'recordings are kept here' + (d.plex || d.plex_library ? ' and not moved. Mount your Plex library there.' : '.');
      } else if (hs && (lib.error || lib.plex_error)) {
        hs.textContent = lib.error || lib.plex_error;
      }
      var folders = (lib.folders || []).map(function (f) { return {value: f, label: f}; });
      var secs = function (type) {
        return (lib.sections || []).filter(function (s) { return s.type === type; })
          .map(function (s) { return {value: s.key, label: s.title}; });
      };
      fill(root.querySelector('#recsf'), folders);
      fill(root.querySelector('#recmf'), folders);
      fill(root.querySelector('#recss'), secs('show'));
      fill(root.querySelector('#recms'), secs('movie'));
    });
    // What Plex says its libraries are. Nothing is saved until the button is pressed.
    fetch('/api/recorder/library-suggest').then(CE.readJson).then(function (d) {
      var box = root.querySelector('#recsuggest');
      if (!d.ok || !box || !(d.suggestions || []).length) return;
      var use = d.suggestions.filter(function (x) { return x.writable; });
      var h = '';
      d.suggestions.forEach(function (x) {
        h += '<li><b>' + (x.kind === 'shows' ? 'TV and sports' : 'Movies') + '</b>: ' +
             CE.esc(x.path) + ' in ' + CE.esc(x.section) +
             (x.writable ? '' : ' <span class="dim">(' + CE.esc(x.why) + ')</span>') + '</li>';
      });
      root.querySelector('#recsuglist').innerHTML = h;
      // Which user to run as, so CouchElephant can write what Plex makes.
      var adv = root.querySelector('#recsugadvice');
      if (adv) { adv.textContent = d.user_advice || ''; adv.hidden = !d.user_advice; }
      var btn = root.querySelector('#recsugbtn');
      btn.hidden = !use.length;
      box.hidden = false;
      btn.addEventListener('click', function () {
        var put = function (id, value) {
          var sel = root.querySelector(id);
          if (!Array.prototype.some.call(sel.options, function (o) { return o.value === value; })) {
            var o = document.createElement('option');
            o.value = value; o.textContent = value;
            sel.appendChild(o);
          }
          sel.value = value;
        };
        use.forEach(function (x) {
          var s = x.kind === 'shows';
          put(s ? '#recsf' : '#recmf', x.path);
          put(s ? '#recss' : '#recms', x.section_id);
        });
        (root.querySelector('#handoverform') || recform).requestSubmit();
      });
    });
  }

  // ---- Televisions ---------------------------------------------------
  var tvlist = root.querySelector('#tvlist');
  if (tvlist) {
    var tvmsg = root.querySelector('#tvmsg');
    var drawTvs = function () {
      fetch('/api/tv/devices').then(CE.readJson).then(function (d) {
        var rows = (d.devices || []);
        if (!rows.length) {
          tvlist.innerHTML = '<div class="empty tiny">No devices yet.</div>';
          return;
        }
        var h = '<table class="stack"><tr><th>Device</th><th>Status</th><th></th></tr>';
        rows.forEach(function (r) {
          h += '<tr><td><b>' + CE.esc(r.name || 'Device') + '</b></td>' +
               '<td class="tiny dim">' + (r.approved_at
                 ? (r.last_seen ? 'last seen ' + CE.fmtDay(r.last_seen) + ' ' +
                    CE.fmtTime(r.last_seen) : 'approved, not connected yet')
                 : 'waiting for approval, code ' + CE.esc(r.code || '')) + '</td>' +
               '<td style="text-align:right;white-space:nowrap">' +
               (r.approved_at ? '<button type="button" class="tiny" data-tvset="' + r.id +
                                '">Settings</button> ' : '') +
               '<button type="button" class="tiny danger" ' +
               'data-tvdel="' + r.id + '">Remove</button></td></tr>';
          // What this one television may do. Closed until its button is pressed.
          if (r.approved_at) {
            h += '<tr class="tvsetrow" data-tvsetfor="' + r.id + '" hidden><td colspan="3">' +
                 '<label class="row"><input type="checkbox" data-tvallow="' + r.id + '"' +
                 (r.allow_delete ? ' checked' : '') + '>' +
                 '<span>Can delete recordings' + (CE.plexTakes() ? ' (also in Plex)' : '') + '</span></label>' +
                 (tvlist.dataset.auth && tvlist.dataset.auth !== 'none'
                   ? '<label class="row"><input type="checkbox" data-tvallowset="' + r.id + '"' +
                     (r.allow_settings ? ' checked' : '') + '>' +
                     '<span>Can change settings (not sign-in, users, devices, backups or keys)</span></label>'
                   : '') + '</td></tr>';
          }
        });
        tvlist.innerHTML = h + '</table>';
      });
    };
    tvlist.addEventListener('click', function (e) {
      var s = e.target.closest('[data-tvset]');
      if (s) {
        var row = tvlist.querySelector('[data-tvsetfor="' + s.dataset.tvset + '"]');
        if (row) row.hidden = !row.hidden;
        return;
      }
      var b = e.target.closest('[data-tvdel]');
      if (!b) return;
      fetch('/api/tv/devices/' + b.dataset.tvdel + '/delete', {method: 'POST'})
        .then(drawTvs);
    });
    tvlist.addEventListener('change', function (e) {
      var box = e.target.closest('[data-tvallow]');
      var set = e.target.closest('[data-tvallowset]');
      if (!box && !set) return;
      var form = box ? {allow_delete: box.checked ? '1' : '0'}
                     : {allow_settings: set.checked ? '1' : '0'};
      box = box || set;
      fetch('/api/tv/devices/' + (box.dataset.tvallow || box.dataset.tvallowset) + '/settings',
            {method: 'POST', body: new URLSearchParams(form)})
        .then(CE.readJson).then(function (j) { if (!j.ok) box.checked = !box.checked; });
    });
    var approve = root.querySelector('#tvapprove');
    if (approve) approve.addEventListener('click', function () {
      var code = root.querySelector('#tvcode');
      fetch('/api/tv/devices/approve',
            {method: 'POST', body: new URLSearchParams({code: code.value})})
        .then(CE.readJson).then(function (j) {
          tvmsg.className = 'note said ' + (j.ok ? 'ok' : 'bad');
          tvmsg.textContent = j.ok ? j.name + ' is approved.' : j.error;
          if (j.ok) { code.value = ''; drawTvs(); }
        });
    });
    drawTvs();
  }

  var bkjobs = root.querySelector('#bkjobs');
  if (bkjobs) {
    function jobRow(j) {
      var id = j ? j.id : '';
      var h = '<div class="setblock bkjob" data-id="' + id + '">';
      h += '<div class="field"><label>Name</label>' +
           '<input data-f="name" value="' + CE.esc(j ? j.name : 'Nightly') + '"></div>';
      h += '<div class="field"><label>Folder</label>' +
           '<input data-f="dest_path" placeholder="/data/backups" value="' +
           CE.esc(j ? (j.dest_path || '') : '') + '">' +
           '<span class="help">A path this container can see. Mount it if it is ' +
           'somewhere else.</span></div>';
      h += '<div class="field"><label>Every</label>' +
           '<input type="number" min="0" data-f="every_hours" style="max-width:120px" ' +
           'value="' + (j ? j.every_hours : 24) + '">' +
           '<span class="help">Hours. 0 runs only when you press the button.</span></div>';
      h += '<div class="field"><label>Keep</label>' +
           '<input type="number" min="0" data-f="retention" style="max-width:120px" ' +
           'value="' + (j ? j.retention : 7) + '">' +
           '<span class="help">Archives. The oldest go first, and only this ' +
           'job\'s.</span></div>';
      h += '<div class="field"><label>Passphrase</label>' +
           '<input type="password" data-f="passphrase" placeholder="' +
           (j && j.encrypted ? 'set, leave blank to keep' : 'none') + '">' +
           '<span class="help">Optional. AES-256, which 7-Zip, Keka and WinRAR ' +
           'can open. Type <b>off</b> to remove one.</span></div>';
      h += '<label class="chk"><input type="checkbox" data-f="enabled"' +
           (!j || j.enabled ? ' checked' : '') + '><span>On</span></label>';
      h += '<label class="chk"><input type="checkbox" data-f="raw_db"' +
           (!j || j.raw_db ? ' checked' : '') +
           '><span>Include the database files as well as the export</span></label>';
      h += '<label class="chk"><input type="checkbox" data-f="with_secrets"' +
           (j && j.with_secrets ? ' checked' : '') +
           '><span>' + (CE.plex() ? 'Include the Plex token' : 'Include the secrets') + '</span></label>' +
           '<span class="help">Left off, the database files are blanked of logins, ' +
           'tokens and stream links too.</span>';
      if (j && j.last_run) {
        h += '<div class="note ' + (j.last_ok ? '' : 'said bad') + '">Last run ' +
             new Date(j.last_run * 1000).toLocaleString() + ': ' +
             (j.last_ok ? CE.esc(j.last_file || '') + ' (' +
               Math.round((j.last_size || 0) / 1024) + ' KB)'
                        : CE.esc(j.last_error || 'failed')) + '</div>';
      }
      h += '<div class="row" style="margin-top:10px">' +
           '<button type="button" class="primary" data-act="save">Save</button>' +
           (j ? '<button type="button" data-act="run">Back up now</button>' +
                '<button type="button" class="danger" data-act="del">Remove</button>' : '') +
           '<span class="note bksay"></span></div>';
      return h + '</div>';
    }

    function paintJobs(jobs) {
      bkjobs.innerHTML = jobs.length
        ? jobs.map(function (j) { return jobRow(j); }).join('')
        : '<div class="empty tiny">No backup jobs yet.</div>';
    }

    function loadJobs() {
      fetch('/api/backups/jobs').then(CE.readJson).then(function (d) {
        if (d.ok) paintJobs(d.jobs);
      });
    }

    root.querySelector('#bkadd').addEventListener('click', function () {
      bkjobs.insertAdjacentHTML('beforeend', jobRow(null));
    });

    bkjobs.addEventListener('click', function (e) {
      var btn = e.target.closest('[data-act]');
      if (!btn) return;
      var card = btn.closest('.bkjob'), id = card.dataset.id;
      function after(d) {
        // Repaint FIRST. Writing the message and then redrawing the list threw
        // the message away in the same tick, which read as "nothing happened".
        var newId = d.id || id;
        if (d.jobs) paintJobs(d.jobs);
        var row = bkjobs.querySelector('.bkjob[data-id="' + newId + '"]') || card;
        var say = row.querySelector('.bksay');
        if (!say) return;
        say.className = 'note bksay said ' + (d.ok ? 'ok' : 'bad');
        say.textContent = d.ok ? (d.file ? 'Wrote ' + d.file : 'Saved')
                               : (d.error || 'Failed');
      }
      if (btn.dataset.act === 'save') {
        var body = new URLSearchParams();
        if (id) body.append('job_id', id);
        card.querySelectorAll('[data-f]').forEach(function (el) {
          body.append(el.dataset.f, el.type === 'checkbox' ? (el.checked ? '1' : '') : el.value);
        });
        fetch('/api/backups/jobs', {method: 'POST', body: body}).then(CE.readJson).then(after);
      } else if (btn.dataset.act === 'run') {
        btn.disabled = true; btn.textContent = 'Working...';
        fetch('/api/backups/jobs/' + id + '/run', {method: 'POST'})
          .then(CE.readJson).then(function (d) {
            btn.disabled = false; btn.textContent = 'Back up now'; after(d);
          });
      } else if (btn.dataset.act === 'del') {
        fetch('/api/backups/jobs/' + id + '/delete', {method: 'POST'})
          .then(CE.readJson).then(after);
      }
    });

    root.querySelector('#bklist').addEventListener('click', function () {
      var dest = root.querySelector('#bkdest').value.trim();
      var out = root.querySelector('#bkarch');
      out.innerHTML = '<div class="fempty">Reading...</div>';
      fetch('/api/backups/archives?dest=' + encodeURIComponent(dest))
        .then(CE.readJson).then(function (d) {
          if (!d.archives.length) {
            out.innerHTML = '<div class="fempty">Nothing in that folder.</div>';
            return;
          }
          out.innerHTML = d.archives.map(function (a) {
            return '<button type="button" class="rrow" data-arch="' + CE.esc(a.name) +
              '"><span class="rt">' + CE.esc(a.name) + '</span><span class="rn">' +
              new Date(a.at * 1000).toLocaleString() + ' &middot; ' +
              Math.round(a.size / 1024) + ' KB</span></button>';
          }).join('');
          out.querySelectorAll('[data-arch]').forEach(function (b) {
            b.addEventListener('click', function () {
              var name = b.dataset.arch;
              // Restoring replaces what is here. It is worth one question.
              if (!confirm('Restore ' + name + '? A copy of what is here now is ' +
                           'kept first.')) return;
              var pass = prompt('Passphrase, if that archive has one:', '') || '';
              var body = new URLSearchParams({dest: dest, name: name,
                                              passphrase: pass, replace: '1'});
              b.disabled = true;
              fetch('/api/backups/restore', {method: 'POST', body: body})
                .then(CE.readJson).then(function (d2) {
                  b.disabled = false;
                  if (d2.ok) {
                    // A backup made without keys cannot bring these back.
                    if ((d2.missing_links || []).length) {
                      alert('Restored. This backup was made without passwords and keys, ' +
                            'so type the link or sign-in again in Settings for: ' +
                            d2.missing_links.join(', ') + '.');
                    }
                    location.reload();
                    return;
                  }
                  alert(d2.error || 'That did not work.');
                });
            });
          });
        });
    });

    loadJobs();
  }

  // ---- the backing store ----
  var bsbackend = root.querySelector('#bsbackend');
  if (bsbackend) {
    var META = null;

    function paintFields() {
      var wrap = root.querySelector('#bsfields');
      var chosen = bsbackend.value;
      var b = (META.backends || []).filter(function (x) { return x.name === chosen; })[0];
      if (!b) { wrap.innerHTML = ''; return; }
      wrap.innerHTML = b.fields.map(function (f) {
        return '<div class="field"><label for="bs_' + f.key + '">' + CE.esc(f.label) +
          '</label><input id="bs_' + f.key + '" data-k="' + f.key + '" type="' +
          (f.kind === 'secret' ? 'password' : 'text') + '" value="' +
          CE.esc(META.config[f.key] || '') + '"></div>';
      }).join('');
    }

    function paintStatus() {
      var el = root.querySelector('#bsstatus'), st = META.status || {};
      if (!st.at) { el.textContent = 'It has not run yet.'; return; }
      el.className = 'note said ' + (st.ok ? 'ok' : 'bad');
      el.textContent = new Date(st.at * 1000).toLocaleString() + ': ' + (st.detail || '');
    }

    fetch('/api/backingstore/config').then(CE.readJson).then(function (d) {
      if (!d.ok) return;
      META = d;
      bsbackend.innerHTML = '<option value="">Not set up</option>' +
        d.backends.map(function (b) {
          return '<option value="' + b.name + '"' +
            (d.config.backingstore_backend === b.name ? ' selected' : '') + '>' +
            CE.esc(b.label) + '</option>';
        }).join('');
      root.querySelector('#bsauto').value = d.config.backingstore_auto_minutes || 0;
      paintFields();
      paintStatus();
    });

    bsbackend.addEventListener('change', paintFields);

    function saveStore() {
      var body = new URLSearchParams();
      body.append('backingstore_backend', bsbackend.value);
      body.append('backingstore_auto_minutes', root.querySelector('#bsauto').value || '0');
      root.querySelectorAll('#bsfields [data-k]').forEach(function (el) {
        body.append(el.dataset.k, el.value);
      });
      return fetch('/api/backingstore/config', {method: 'POST', body: body})
        .then(CE.readJson);
    }

    root.querySelector('#bssave').addEventListener('click', function () {
      saveStore().then(function () {
        verdict(root.querySelector('#bsverdict'), true, 'Saved.');
      });
    });

    root.querySelector('#bstest').addEventListener('click', function () {
      var v = root.querySelector('#bsverdict');
      verdict(v, null, 'Checking...');
      // Saved first, so the test checks what is on screen rather than what
      // was last stored.
      saveStore().then(function () {
        return fetch('/api/backingstore/test', {method: 'POST'}).then(CE.readJson);
      }).then(function (d) { verdict(v, !!d.ok, d.detail || d.error || ''); })
        .catch(function (e) { verdict(v, false, String(e)); });
    });

    function run(url, body, label) {
      var el = root.querySelector('#bsstatus');
      el.className = 'note'; el.textContent = 'Working...';
      fetch(url, {method: 'POST', body: body}).then(CE.readJson).then(function (d) {
        el.className = 'note said ' + (d.ok ? 'ok' : 'bad');
        if (!d.ok) { el.textContent = d.error || 'That did not work.'; return; }
        el.textContent = d.dry_run
          ? label + ' would send ' + d.pushed + ', receive ' + d.pulled +
            ' and remove ' + d.removed + '.'
          : (d.restored != null
              ? 'Restored ' + d.restored + ' record(s).'
              : 'Sent ' + d.pushed + ', received ' + d.pulled +
                ', removed ' + d.removed + '.');
      });
    }

    root.querySelector('#bsrun').addEventListener('click', function () {
      run('/api/backingstore/run', new URLSearchParams(), 'That');
    });
    root.querySelector('#bsdry').addEventListener('click', function () {
      run('/api/backingstore/run', new URLSearchParams({dry_run: '1'}), 'That');
    });
    root.querySelector('#bsrestore').addEventListener('click', function () {
      if (!confirm('Pull everything down from the backing store? Nothing is ' +
                   'written back to it.')) return;
      run('/api/backingstore/restore', new URLSearchParams(), 'That');
    });
  }

  // Channel artwork: upload one of your own, or drop back to the guide's.
  var chlist = root.querySelector('#chlist');
  if (chlist) {
    var chq = root.querySelector('#chq');
    if (chq) chq.addEventListener('input', function () {
      var t = chq.value.trim().toLowerCase();
      chlist.querySelectorAll('.chrow').forEach(function (r) {
        r.hidden = !!t && (r.dataset.find || '').toLowerCase().indexOf(t) === -1;
      });
    });

    function tell(rowEl, text, kind) {
      var s2 = rowEl.querySelector('.chsay');
      s2.className = 'chsay' + (kind ? ' ' + kind : '');
      s2.textContent = text || '';
    }

    function afterChange(rowEl, j, custom) {
      // Bust the cache with the version the server just handed back, or the
      // browser keeps showing the logo that was replaced.
      var img = rowEl.querySelector('.chart');
      img.src = '/logo/' + encodeURIComponent(rowEl.dataset.vcn) + '?v=' + (j.v || Date.now());
      var pill = rowEl.querySelector('.chsrc');
      pill.textContent = custom ? 'yours' : 'guide';
      pill.classList.toggle('ce', custom);
      rowEl.querySelector('.chreset').hidden = !custom;
      rowEl.querySelector('.btnlike').textContent = 'Replace';
      tell(rowEl, j.message || '', 'ok');
    }

    chlist.querySelectorAll('.chrow').forEach(function (rowEl) {
      var file = rowEl.querySelector('input[type=file]');
      file.addEventListener('change', function () {
        if (!file.files || !file.files[0]) return;
        var fd = new FormData();
        fd.append('logo', file.files[0]);
        tell(rowEl, 'Uploading...', '');
        fetch('/settings/channels/' + encodeURIComponent(rowEl.dataset.vcn) + '/logo',
              {method: 'POST', body: fd})
          .then(function (r) { return r.json(); })
          .then(function (j) {
            if (j.ok) afterChange(rowEl, j, true);
            else tell(rowEl, j.error || 'That did not work.', 'bad');
          })
          .catch(function (err) { tell(rowEl, String(err), 'bad'); })
          .then(function () { file.value = ''; });
      });
      rowEl.querySelector('.chreset').addEventListener('click', function () {
        tell(rowEl, 'Resetting...', '');
        fetch('/settings/channels/' + encodeURIComponent(rowEl.dataset.vcn) + '/logo/reset',
              {method: 'POST'})
          .then(function (r) { return r.json(); })
          .then(function (j) {
            if (j.ok) afterChange(rowEl, j, false);
            else tell(rowEl, j.error || 'That did not work.', 'bad');
          })
          .catch(function (err) { tell(rowEl, String(err), 'bad'); });
      });
    });
  }

  // Channel numbers and guide links: each change is saved at once.
  var cnlist = root.querySelector('#cnlist');
  if (cnlist) {
    var langs = {};
    try { langs = JSON.parse(cnlist.dataset.langs || '{}'); } catch (e) {}
    var cnq = cnlist.parentNode.querySelector('#cnq');
    var cnerr = cnlist.parentNode.querySelector('#cnerr');
    var cnpost = function (vcn, o) {
      var body = Object.keys(o).map(function (k) {
        return encodeURIComponent(k) + '=' + encodeURIComponent(o[k]);
      }).join('&');
      return fetch('/api/channels/' + encodeURIComponent(vcn), {method: 'POST',
        headers: {'Content-Type': 'application/x-www-form-urlencoded'}, body: body})
        .then(CE.readJson);
    };
    var cnseq = 0;
    var cndraw = function (note) {
      var q = cnq ? cnq.value.trim() : '';
      var seq = ++cnseq;
      return fetch('/api/channels?q=' + encodeURIComponent(q)).then(CE.readJson).then(function (d) {
        if (!d.ok || seq !== cnseq) return;
        cnlist.innerHTML = d.channels.map(function (c) {
          var link = c.guide_name ? c.guide_name + ' (' + (c.guide_stale ? 'no longer in the guide' : c.guide_source) + ')' :
            (c.guide_link_by === 'user' ? 'No guide' : 'Automatic');
          var v = CE.esc(c.vcn);
          var det = c.language_detected && langs[c.language_detected] ? langs[c.language_detected][1] : '';
          var lang = '<select class="cnlang" aria-label="Language of ' + v + '">' +
            '<option value="">' + (det ? 'Detected: ' + CE.esc(det) : 'Preferred language') + '</option>' +
            Object.keys(langs).map(function (code) {
              return '<option value="' + code + '"' + (code === c.language_override ? ' selected' : '') +
                '>' + CE.esc(langs[code][0]) + '</option>';
            }).join('') + '</select>';
          var stale = c.guide_stale && c.guide_channel_id ? ' data-stale-id="' + CE.esc(c.guide_channel_id) +
            '" data-stale-name="' + CE.esc(c.guide_name || '') + '"' : '';
          return '<div class="chrow cnrow" data-vcn="' + v + '"' + stale + '>' +
            '<img class="chart" alt="" src="/logo/' + encodeURIComponent(c.vcn) + '?v=' + CE.esc(c.logo_v) + '">' +
            '<div class="chmeta"><b>' + CE.esc(c.vcn + ' ' + c.call_sign) + '</b> ' +
            '<span class="dim tiny">' + CE.esc(c.network) + '</span> ' +
            '<span class="dim tiny cnlink">' + CE.esc(link) + '</span>' +
            (c.iptv ? ' <span class="pill">playlist</span>' : '') +
            (c.clash ? ' <span class="pill bad" title="Another channel already had this number, so this one got the next free one.">number was taken</span>' : '') +
            (c.custom_logo ? ' <span class="pill ce">custom logo</span>' : '') + '</div>' +
            '<div class="chacts">' +
            '<input class="cnnum" aria-label="Number of ' + v + '" value="' +
            CE.esc(c.user_number) + '" placeholder="' + v + '" style="width:76px">' +
            lang +
            '<label class="tiny"><input type="checkbox" class="cnhide"' +
            (c.hidden ? ' checked' : '') + '> Hide</label>' +
            '<label class="chup tiny"><input type="file" accept="image/*" hidden>' +
            '<span class="btnlike">' + (c.has_logo ? 'Change logo' : 'Add logo') + '</span></label>' +
            (c.custom_logo ? '<button type="button" class="tiny chreset">Reset logo</button>' : '') +
            '<button type="button" class="tiny cnpick">Guide listing</button>' +
            '</div><span class="cnpicker"></span><span class="chsay"></span></div>';
        }).join('') || '<span class="help">No channels yet.</span>';
        // Put the status note back on the redrawn row so "Saved" does not flash away.
        if (note && note.vcn) {
          var rows = cnlist.querySelectorAll('.cnrow');
          for (var i = 0; i < rows.length; i++) {
            if (rows[i].dataset.vcn === note.vcn) {
              var s = rows[i].querySelector('.chsay');
              if (s) {
                s.textContent = note.text;
                s.className = 'chsay' + (note.kind ? ' ' + note.kind : '');
              }
              break;
            }
          }
        }
      });
    };
    if (cnq) cnq.addEventListener('input', function () {
      clearTimeout(cnq._t);
      cnq._t = setTimeout(function () { cndraw(); }, 250);
    });
    cnlist.addEventListener('change', function (e) {
      var row = e.target.closest('.cnrow');
      if (!row) return;
      var say = row.querySelector('.chsay'), vcn = row.dataset.vcn, o = null;
      if (e.target.type === 'file') {
        var f = e.target;
        if (!f.files || !f.files[0]) return;
        var fd = new FormData(); fd.append('logo', f.files[0]);
        say.className = 'chsay'; say.textContent = 'Uploading...';
        fetch('/settings/channels/' + encodeURIComponent(vcn) + '/logo', {method: 'POST', body: fd})
          .then(CE.readJson).then(function (j) {
            if (j.ok) cndraw({vcn: vcn, text: 'Saved', kind: 'ok'});
            else { say.className = 'chsay bad'; say.textContent = j.error || 'That did not work.'; }
          });
        return;
      }
      if (e.target.classList.contains('cnlang')) {
        fetch('/settings/channels/' + encodeURIComponent(vcn) + '/language',
              {method: 'POST', body: new URLSearchParams({language_override: e.target.value})})
          .then(CE.readJson).then(function (j) {
            say.className = 'chsay ' + (j.ok ? 'ok' : 'bad');
            say.textContent = j.ok ? 'Saved' : (j.error || 'That did not work.');
          });
        return;
      }
      if (e.target.classList.contains('cnnum')) o = {number: e.target.value};
      else if (e.target.classList.contains('cnhide')) o = {hidden: e.target.checked ? '1' : '0'};
      else if (e.target.classList.contains('cnsel')) o = {guide_channel_id: e.target.value};
      if (!o) return;
      cnpost(vcn, o).then(function (d) {
        var msg = d.ok ? 'Saved' : (d.error || 'Did not work.');
        var kind = d.ok ? '' : 'bad';
        if (d.ok && (o.guide_channel_id !== undefined || o.number !== undefined)) {
          cndraw({vcn: vcn, text: msg, kind: kind});
        } else {
          say.textContent = msg;
          say.className = 'chsay' + (kind ? ' ' + kind : '');
        }
      });
    });
    cnlist.addEventListener('click', function (e) {
      var rs = e.target.closest('.chreset');
      if (rs) {
        var rvcn = rs.closest('.cnrow').dataset.vcn;
        fetch('/settings/channels/' + encodeURIComponent(rvcn) + '/logo/reset', {method: 'POST'})
          .then(CE.readJson).then(function (j) {
            cndraw({vcn: rvcn, text: j.ok ? 'Saved' : (j.error || 'That did not work.'), kind: j.ok ? 'ok' : 'bad'});
          });
        return;
      }
      var btn = e.target.closest('.cnpick');
      if (!btn) return;
      var prow = btn.closest('.cnrow');
      var host = prow.querySelector('.cnpicker');
      fetch('/api/guide-channels?limit=200').then(CE.readJson).then(function (d) {
        // A hand-set link to a dropped row is not in the list: it is shown
        // first, picked, so the choice is not lost by opening the picker.
        var kept = prow.dataset.staleId ? '<option value="' + CE.esc(prow.dataset.staleId) + '" selected>' +
          CE.esc(prow.dataset.staleName + ' (no longer in the guide)') + '</option>' : '';
        host.innerHTML = '<select class="cnsel" aria-label="Guide listing">' + kept +
          '<option value="">Automatic</option>' +
          '<option value="none">No guide</option>' + (d.channels || []).map(function (g) {
            return '<option value="' + g.id + '">' + CE.esc(g.name + ' (' + g.source + ')') + '</option>';
          }).join('') + '</select>';
        host.querySelector('select').focus();
      });
    });
    // A playlist changed what is on: the list is read again.
    root.addEventListener('ce:channels', function () { cndraw(); });
    cndraw();
  }

  // Channel languages: a pick is saved at once, and "use detected" clears it.
  var lglist = root.querySelector('#lglist');
  if (lglist) {
    var lgq = root.querySelector('#lgq');
    if (lgq) lgq.addEventListener('input', function () {
      var t = lgq.value.trim().toLowerCase();
      lglist.querySelectorAll('.lgrow').forEach(function (r) {
        r.hidden = !!t && (r.dataset.find || '').toLowerCase().indexOf(t) === -1;
      });
    });
    lglist.querySelectorAll('.lgrow').forEach(function (rowEl) {
      var sel = rowEl.querySelector('.lgsel'), say = rowEl.querySelector('.chsay');
      sel.addEventListener('change', function () {
        say.className = 'chsay'; say.textContent = 'Saving...';
        fetch('/settings/channels/' + encodeURIComponent(rowEl.dataset.vcn) + '/language',
              {method: 'POST', body: new URLSearchParams({language_override: sel.value})})
          .then(function (r) { return r.json(); })
          .then(function (j) {
            say.className = 'chsay ' + (j.ok ? 'ok' : 'bad');
            say.textContent = j.ok ? 'Saved' : (j.error || 'That did not work.');
          })
          .catch(function (err) { say.className = 'chsay bad'; say.textContent = String(err); });
      });
    });
  }

  // ---- Also send recordings to Plex ----------------------------------
  var plexlib = root.querySelector('#plexlib');
  if (plexlib) {
    var libOn = plexlib.querySelector('#plexlibon'), libBox = plexlib.querySelector('#plexlibbox'),
        libSay = plexlib.querySelector('#plexlibverdict'), libForm = plexlib.querySelector('#plexlibform');
    var connected = libOn.checked;
    var libVerdict = function (kind, text) {
      libSay.hidden = !text;
      libSay.className = 'verdict ' + kind;
      libSay.querySelector('.vtext').textContent = text || '';
    };
    // Back on this tab after the page reloads, so the folders are the next thing.
    var again = function () {
      location.href = '/settings#recording/plex';
      if (location.pathname === '/settings') location.reload();
    };
    var libPost = function (data) {
      return fetch('/settings/plex-library', {method: 'POST', body: new URLSearchParams(data)})
        .then(function (r) { return r.json(); });
    };
    libOn.addEventListener('change', function () {
      if (libOn.checked) { libBox.hidden = false; return; }
      if (!connected) { libBox.hidden = true; libVerdict('', ''); return; }
      libOn.disabled = true;
      libPost({on: '0'}).then(function (j) {
        libOn.disabled = false;
        if (j.ok) return again();
        libOn.checked = true;
        libVerdict('bad', j.detail || 'That did not work.');
      }, function () { libOn.disabled = false; libOn.checked = true; libVerdict('bad', 'Could not reach CouchElephant itself.'); });
    });
    if (libForm) {
      libForm.addEventListener('submit', function (e) {
        e.preventDefault();
        var btn = libForm.querySelector('button');
        btn.disabled = true;
        libVerdict('busy', 'Checking the server...');
        libPost({on: '1', plex_url: libForm.plex_url.value, plex_token: libForm.plex_token.value})
          .then(function (j) {
            btn.disabled = false;
            if (!j.ok) { libVerdict('bad', j.detail || 'That did not work.'); return; }
            libVerdict('ok', j.detail + ' Saved.');
            setTimeout(again, 900);
          }, function () { btn.disabled = false; libVerdict('bad', 'Could not reach CouchElephant itself.'); });
      });
    }
  }

  // ---- Ad recon ------------------------------------------------------
  var adreconBox = root.querySelector('#adreconbox');
  if (adreconBox) {
    var arEnabled = root.querySelector('#adrecon-enabled');
    var arShare = root.querySelector('#adrecon-share');
    var arStats = root.querySelector('#adrecon-stats');
    var arSave = root.querySelector('#adrecon-save');
    var arSync = root.querySelector('#adrecon-sync');
    var arClear = root.querySelector('#adrecon-clear');
    var arMsg = root.querySelector('#adrecon-msg');
    var arButtons = [arSave, arSync, arClear].filter(Boolean);

    function arPaintStats(st) {
      if (!arStats) return;
      var s = st || {};
      arStats.textContent = (s.ad_signatures || 0) + ' commercials known, ' +
        (s.feedback || 0) + ' skips checked, ' +
        (s.outbox || 0) + ' waiting to share';
    }
    function arSetMsg(text, kind) {
      if (!arMsg) return;
      arMsg.className = 'tiny aisvc-msg' + (kind ? ' ' + kind : '');
      arMsg.textContent = text || '';
    }
    function arSetBusy(busy) {
      arButtons.forEach(function (b) { b.disabled = !!busy; });
    }

    fetch('/api/adrecon/status').then(CE.readJson).then(function (d) {
      if (!d || !d.ok || !root.querySelector('#adreconbox')) return;
      if (arEnabled) arEnabled.checked = !!d.adrecon_enabled;
      if (arShare) arShare.checked = !!d.adrecon_share;
      arPaintStats(d.stats);
    }).catch(function () {
      if (arStats) arStats.textContent = 'Recon status unavailable.';
    });

    if (arSave) {
      arSave.addEventListener('click', function () {
        arSetBusy(true);
        arSetMsg('Saving...', '');
        fetch('/settings/adrecon', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({
            adrecon_enabled: arEnabled && arEnabled.checked ? '1' : '0',
            adrecon_share: arShare && arShare.checked ? '1' : '0'
          })
        }).then(CE.readJson).then(function (d) {
          arSetBusy(false);
          if (!d || !d.ok) {
            arSetMsg((d && d.error) || 'Could not save.', 'bad');
            return;
          }
          arPaintStats(d.stats);
          arSetMsg('Saved.', 'ok');
        }).catch(function () {
          arSetBusy(false);
          arSetMsg('Could not save.', 'bad');
        });
      });
    }

    if (arSync) {
      arSync.addEventListener('click', function () {
        arSetBusy(true);
        arSetMsg('Syncing...', '');
        fetch('/settings/adrecon/sync', {method: 'POST'})
          .then(CE.readJson).then(function (d) {
            arSetBusy(false);
            if (!d) { arSetMsg('Sync failed.', 'bad'); return; }
            if (d.stats) arPaintStats(d.stats);
            if (d.ok) {
              arSetMsg('Synced (pulled ' + (d.pulled || 0) +
                ', pushed ' + (d.pushed || 0) + ').', 'ok');
            } else {
              arSetMsg(d.note || d.error || 'Sync failed.', 'bad');
            }
          }).catch(function () {
            arSetBusy(false);
            arSetMsg('Sync failed.', 'bad');
          });
      });
    }

    if (arClear) {
      arClear.addEventListener('click', function () {
        arSetBusy(true);
        arSetMsg('Clearing...', '');
        fetch('/settings/adrecon/clear', {method: 'POST'})
          .then(CE.readJson).then(function (d) {
            arSetBusy(false);
            if (!d || !d.ok) {
              arSetMsg((d && d.error) || 'Could not clear.', 'bad');
              return;
            }
            arPaintStats(d.stats);
            arSetMsg('Cleared ' + (d.cleared || 0) + ' local signatures.', 'ok');
          }).catch(function () {
            arSetBusy(false);
            arSetMsg('Could not clear.', 'bad');
          });
      });
    }
  }

  if (window.wirePlexSignin) window.wirePlexSignin(root);
  if (window.wireAISettings) window.wireAISettings(root, {show: show});
  applyAdvanced(advOn());
  // /settings#recording/recorder opens that tab, so a reload lands where it left.
  var want = /^#([a-z]+)\/([a-z-]+)$/.exec(location.hash || '');
  // Saved links to tabs that were merged or renamed still land in the right place.
  var MOVED = {'recording/plex-recordings': 'recording/plex',
               'guide/language': 'guide/numbers', 'guide/art': 'guide/numbers', 'guide/logos': 'guide/numbers'};
  if (want && MOVED[want[1] + '/' + want[2]]) want = [null].concat(MOVED[want[1] + '/' + want[2]].split('/'));
  if (want && secs.some(function (x) {
    return x.dataset.sec === want[1] && x.dataset.tab === want[2] &&
      !(x.dataset.advanced === '1' && !advOn());
  })) {
    show(want[1], want[2]);
  } else {
    show('live');
  }
};

(function () {
  var gear = document.getElementById('gearbtn');
  var ovl = document.getElementById('ovl'), box = document.getElementById('ovlbox');
  var here = document.getElementById('setwin');
  if (here) { window.wireSettings(here); return; }   // already the whole page
  if (!gear || !ovl || !box) return;
  gear.addEventListener('click', function (e) {
    // A plain click opens it here. Anything modified keeps the link honest.
    if (e.metaKey || e.ctrlKey || e.shiftKey || e.button !== 0) return;
    e.preventDefault();
    box.innerHTML = '<div class="empty">Loading...</div>';
    ovl.classList.add('show', 'settings');
    fetch('/partial/settings').then(function (r) { return r.text(); })
      .then(function (html) {
        box.innerHTML = html;
        window.wireSettings(box);
        var x = box.querySelector('#setclose');
        if (x) x.addEventListener('click', shut);
      })
      .catch(function (err) { box.innerHTML = '<div class="empty">' + err + '</div>'; });
  });
  function shut() {
    if (window.stopPlexSignin) window.stopPlexSignin(box);
    if (window.stopAISettings) window.stopAISettings(box);
    ovl.classList.remove('show', 'settings'); box.innerHTML = '';
  }
  ovl.addEventListener('click', function (e) { if (e.target === ovl) shut(); });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape' && ovl.classList.contains('settings')) {
      var termModal = box.querySelector('#aiterm-modal');
      if (termModal && !termModal.hidden) return;
      shut();
    }
  });
})();

// The account menu.
(function () {
  var wrap = document.getElementById('pwrap'), btn = document.getElementById('pbtn'),
      menu = document.getElementById('pmenu');
  if (!wrap || !btn || !menu) return;
  function shut() {
    menu.classList.remove('open');
    btn.classList.remove('open');
    btn.setAttribute('aria-expanded', 'false');
  }
  btn.addEventListener('click', function (e) {
    e.stopPropagation();
    var open = menu.classList.toggle('open');
    btn.classList.toggle('open', open);
    btn.setAttribute('aria-expanded', open ? 'true' : 'false');
  });
  // The theme button lives inside, and closing on its click would hide the
  // label that just changed.
  menu.addEventListener('click', function (e) { e.stopPropagation(); });
  document.addEventListener('click', shut);
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') shut(); });
})();

// Spin the sync icon while the request is in flight. A full page reload
// follows, so this only has to survive until the server answers.
//
// The icon that spins is always the one in the bar, which is not always the
// button that was pressed: with a problem open, the sync lives in the panel.
(function () {
  var f = document.querySelector('form[action="/sync"]');
  if (!f) return;
  f.addEventListener('submit', function () {
    var icon = document.getElementById('syncbtn');
    if (icon) icon.classList.add('spinning');
    var b = f.querySelector('button');
    if (!b) return;
    b.disabled = true;
    // A text button cannot spin, so it says so instead.
    if (b.dataset.busy) b.textContent = b.dataset.busy;
  });
})();

// The health notices, hung off the sync button.
//
// Two controls open this panel: the badge, and the sync icon under it. Once
// Plex has a problem the icon stops syncing and reads the problem instead,
// because syncing is the reflex and it only re-reads a guide that has not
// moved. Neither control is inside the sync form, so opening the panel cannot
// start a minute of work nobody asked for. The sync itself is in the panel.
(function () {
  var menu = document.getElementById('noticemenu');
  if (!menu) return;
  var triggers = [].slice.call(document.querySelectorAll('[data-notice-toggle]'));
  if (!triggers.length) return;
  function set(open) {
    menu.classList.toggle('open', open);
    for (var i = 0; i < triggers.length; i++) {
      triggers[i].setAttribute('aria-expanded', open ? 'true' : 'false');
    }
  }
  function shut() { set(false); }
  triggers.forEach(function (t) {
    t.addEventListener('click', function (e) {
      e.preventDefault();
      e.stopPropagation();
      set(!menu.classList.contains('open'));
    });
  });
  // The sync form lives inside. Closing on its click would take the panel away
  // before the click became a submit.
  menu.addEventListener('click', function (e) { e.stopPropagation(); });
  document.addEventListener('click', shut);
  document.addEventListener('keydown', function (e) { if (e.key === 'Escape') shut(); });
})();

// The plans: what a pass is waiting for that the guide has not reached yet.
//
// Fetched rather than rendered server side, because /recordings is a shell:
// the schedule and the rules on that page arrive the same way. The dates are
// already formatted by the server, because `precision` decides the format and
// a client left to guess would put a time on the screen nobody published.
(function () {
  var card = document.getElementById('plancard'),
      list = document.getElementById('planlist');
  if (!card || !list) return;
  fetch('/api/expectations')
    .then(function (r) { return r.json(); })
    .then(function (body) {
      var rows = (body && body.rows) || [];
      if (!rows.length) return;
      // A season at a time now, not one premiere. A followed team hands this
      // card its whole published season, seventeen games for an NFL side, and
      // several passes would turn the top of the page into a wall. So it opens
      // showing the next few and expands on request.
      // The DATA is not capped anywhere: every row is rendered, everything is
      // stored, everything is promoted, and the calendar draws the lot month
      // by month. This is a fold, not a limit.
      var SHOWN = 3;
      var extra = rows.length - SHOWN;
      rows.forEach(function (e, i) {
        var el = document.createElement('div');
        el.className = 'plan' + (i >= SHOWN ? ' plan-extra' : '');
        // Hidden rather than never rendered, so expanding is instant and needs
        // no second request. `hidden` and not a class, so a screen reader and
        // find-in-page agree with what is on screen.
        if (i >= SHOWN) el.hidden = true;
        el.setAttribute('data-expectation', e.source_id);
        var parts = ['<span class="plan-title"></span>'];
        if (e.subtitle) parts.push('<span class="plan-sub"></span>');
        parts.push('<span class="plan-when"></span>',
                   '<span class="plan-src"></span>');
        if (e.missed_at) {
          parts.push('<span class="pill warn">not in the guide</span>');
        }
        el.innerHTML = parts.join('');
        // textContent, never innerHTML, for anything a third party sent us.
        el.querySelector('.plan-title').textContent = e.title;
        if (e.subtitle) el.querySelector('.plan-sub').textContent = e.subtitle;
        el.querySelector('.plan-when').textContent = e.when;
        el.querySelector('.plan-src').textContent = e.source;
        list.appendChild(el);
      });
      if (extra > 0) {
        var more = document.createElement('button');
        more.type = 'button';
        more.className = 'plan-more';
        more.id = 'planmore';
        var open = false;
        function paint() {
          more.textContent = open
            ? 'Show fewer'
            : 'Show all ' + rows.length + ' (' + extra + ' more)';
          more.setAttribute('aria-expanded', open ? 'true' : 'false');
          list.querySelectorAll('.plan-extra').forEach(function (row) {
            row.hidden = !open;
          });
        }
        more.addEventListener('click', function () { open = !open; paint(); });
        list.appendChild(more);
        paint();
      }
      card.hidden = false;
    })
    .catch(function () { /* the page is still useful without this card */ });
})();

// Waving off a dismissible notice (tips or an out-of-season team pass).
// Only dismissible notices get a button, and the server refuses anything else
// even if one appeared here by mistake.
//
// Bound in the CAPTURE phase. The notice panel stops propagation on its own
// clicks, so it keeps the panel open while you read it. A delegated listener
// on the bubble phase therefore never fires for a button inside that panel.
// Capture runs on the way down, before the panel can stop anything.
(function () {
  document.addEventListener('click', function (e) {
    var btn = e.target.closest && e.target.closest('[data-dismiss]');
    if (!btn) return;
    e.preventDefault();
    e.stopPropagation();
    btn.disabled = true;
    fetch('/api/notices/' + encodeURIComponent(btn.dataset.dismiss) + '/dismiss',
          {method: 'POST'})
      .then(function (r) {
        if (r.ok) { location.reload(); } else { btn.disabled = false; }
      })
      .catch(function () { btn.disabled = false; });
  }, true);
})();

// The storage bar in the header: asks once when a page loads, and again when
// Settings flips the switch or a delete frees room. No polling.
(function () {
  var bar = document.getElementById('storebar');
  if (!bar) return;
  function refresh() {
    fetch('/api/tv/storage').then(CE.readJson).then(function (d) {
      if (!d || !d.show) { bar.hidden = true; return; }
      var text = d.used_percent + '% full, ' + CE.gb(d.free) + ' free';
      bar.querySelector('.sb-fill').style.width = Math.max(0, Math.min(100, d.used_percent)) + '%';
      bar.querySelector('.sb-pct').textContent = d.used_percent + '%';
      bar.title = text;
      bar.setAttribute('aria-label', text);
      bar.classList.toggle('low', !!d.low);
      bar.hidden = false;
    }).catch(function () {});
  }
  CE.refreshStorageBar = refresh;
  refresh();
})();
