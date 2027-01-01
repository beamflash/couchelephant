/* The red confirm for removing a guide source (and, later, a playlist).
   CE.confirmRemove({title, text, run}) shows the sentence; the red button
   calls run(), which answers a promise of {ok, error}. */
(function (w) {
  'use strict';
  var CE = w.CE;

  function confirmRemove(o) {
    var box = document.getElementById('confirmremove');
    if (!box) return;
    var go = box.querySelector('#crgo'), no = box.querySelector('#crcancel');
    var err = box.querySelector('#crerr');
    var back = document.activeElement;
    box.querySelector('#crtitle').textContent = o.title || 'Remove';
    box.querySelector('#crtext').textContent = o.text;
    err.textContent = '';
    go.disabled = false;
    box.hidden = false;
    no.focus();
    function close() {
      box.hidden = true;
      go.onclick = no.onclick = null;
      document.removeEventListener('keydown', onkey);
      if (back && back.focus) back.focus();
    }
    function onkey(e) {
      if (e.key === 'Escape') { close(); return; }
      if (e.key !== 'Tab') return;
      // Keep Tab inside the dialog while it is open.
      var btns = [no, go].filter(function (b) { return !b.disabled; });
      var i = btns.indexOf(document.activeElement);
      var next = e.shiftKey ? (i <= 0 ? btns.length - 1 : i - 1)
                            : (i < 0 || i === btns.length - 1 ? 0 : i + 1);
      e.preventDefault();
      btns[next].focus();
    }
    document.addEventListener('keydown', onkey);
    no.onclick = close;
    go.onclick = function () {
      if (go.disabled) return;
      go.disabled = true;
      o.run().then(function (d) {
        if (d.ok) { close(); if (o.done) o.done(d); return; }
        err.textContent = d.error || 'Did not work.';
        go.disabled = false;
      }, function () { err.textContent = 'Did not work.'; go.disabled = false; });
    };
  }

  function when(t) {
    return t ? new Date(t * 1000).toLocaleString() : '';
  }
  function form(o) {
    return Object.keys(o).map(function (k) {
      return encodeURIComponent(k) + '=' + encodeURIComponent(o[k]);
    }).join('&');
  }
  function post(url, o) {
    return fetch(url, {method: 'POST',
      headers: {'Content-Type': 'application/x-www-form-urlencoded'},
      body: form(o || {})}).then(CE.readJson);
  }

  /* The guide source list in Settings: what each source last did, and the
     buttons to refresh, turn off, edit or remove it. The location is never
     sent to the page, so the edit box starts empty and blank keeps it. */
  function guideSources(root) {
    var list = root.querySelector('#gsrclist');
    if (!list) return;
    var say = root.querySelector('#gsrcerr');
    function result(s) {
      if (s.last_error) return 'Last result: failed, ' + s.last_error;
      if (s.last_ok_at) return 'Last result: fine, ' + when(s.last_ok_at);
      return 'Last result: not run yet';
    }
    function draw() {
      fetch('/api/guide-sources').then(CE.readJson).then(function (d) {
        if (!d.ok || !root.querySelector('#gsrclist')) return;
        list.innerHTML = d.sources.length ? d.sources.map(function (s) {
          var xml = s.kind === 'xmltv';
          return '<div class="tbox' + (s.enabled ? '' : ' off') + '" data-id="' + s.id +
            '" data-name="' + CE.esc(s.name) + '"><div class="tbhead"><b>' + CE.esc(s.name) +
            '</b> <span class="dim">' + CE.esc(s.kind === 'hdhomerun' ? 'from SiliconDust' : s.kind) + '</span>' +
            (s.enabled ? '' : '<span class="pill">off</span>') +
            '<span class="tbact">' +
            (s.enabled ? '<button type="button" class="tiny" data-act="gsrc-refresh">Refresh now</button>' : '') +
            (xml || s.kind === 'hdhomerun' ? '<button type="button" class="tiny" data-act="gsrc-toggle">' +
              (s.enabled ? 'Turn off' : 'Turn on') + '</button>' : '') +
            (s.removable
              ? '<button type="button" class="tiny danger" data-act="gsrc-remove">Remove</button>'
              : '<button type="button" class="tiny danger" disabled ' +
                'title="' + (CE.plex() ? 'Remove Plex in Settings, Channel sources, Plex server' : 'This one cannot be removed here') + '">Remove</button>') + '</span></div>' +
            '<div class="help gsres">' + CE.esc(result(s)) + '</div>' +
            (s.lineups ? '<div class="help">' + s.lineups.used + ' of ' + s.lineups.max +
              ' lineups used. ' + s.lineups.adds_left_today +
              (s.lineups.adds_left_today === 1 ? ' add' : ' adds') + ' left today.</div>' : '') +
            '<div class="help">' + (s.kind === 'hdhomerun' ? 'Once a day, at a random time'
              : 'Every ' + s.interval_hours + ' hours') +
            (s.next_run_at ? ', next ' + CE.esc(when(s.next_run_at)) : '') + '</div>' +
            (s.removable || !CE.plex() ? '' : '<div class="help">Remove Plex in Settings, Channel sources, Plex server.</div>') +
            (xml ? '<details class="gsedit"><summary>Edit</summary>' +
              '<label>Name <input class="gname" value="' + CE.esc(s.name) + '"></label> ' +
              '<label>New location <input class="gloc" type="password" autocomplete="off" ' +
              'placeholder="Leave empty to keep it"></label> ' +
              '<label>Refresh hours <input class="ghours" type="number" min="1" max="168" ' +
              'value="' + s.interval_hours + '" style="width:76px"></label> ' +
              '<label>Time fix (hours) <input class="goff" type="number" min="-24" max="24" ' +
              'value="' + s.offset_hours + '" style="width:76px"></label> ' +
              '<button type="button" class="tiny primary" data-act="gsrc-save">Save</button></details>' : '') +
            (s.kind === 'sd' ? '<details class="gsedit"><summary>Sign in again</summary>' +
              '<label>Username <input class="sduser2" autocomplete="off"></label> ' +
              '<label>Password <input class="sdpass2" type="password" autocomplete="off"></label> ' +
              '<button type="button" class="tiny primary" data-act="sd-resignin">Sign in</button></details>' : '') +
            '</div>';
        }).join('') : '<span class="help">No guide source yet.</span>';
      });
    }
    function fail(d) { say.textContent = d.ok ? '' : (d.error || 'Did not work.'); return d; }
    list.addEventListener('click', function (e) {
      var btn = e.target.closest('button[data-act]');
      if (!btn) return;
      var box = btn.closest('.tbox'), id = box.dataset.id, act = btn.dataset.act;
      say.textContent = '';
      if (act === 'gsrc-refresh') {
        btn.disabled = true; btn.textContent = 'Refreshing...';
        post('/api/guide-sources/' + id + '/refresh').then(fail).then(draw, function () {
          say.textContent = 'Did not work.'; draw();
        });
      } else if (act === 'gsrc-toggle') {
        post('/api/guide-sources/' + id, {enabled: box.classList.contains('off') ? '1' : '0'})
          .then(fail).then(draw);
      } else if (act === 'gsrc-save') {
        var o = {name: box.querySelector('.gname').value, hours: box.querySelector('.ghours').value,
          offset_hours: box.querySelector('.goff').value, location: box.querySelector('.gloc').value};
        post('/api/guide-sources/' + id, o).then(fail).then(function (d) { if (d.ok) draw(); });
      } else if (act === 'sd-resignin') {
        var u = box.querySelector('.sduser2'), pw = box.querySelector('.sdpass2');
        if (!u.value.trim() || !pw.value) { say.textContent = 'Enter your username and password.'; return; }
        var sent = {username: u.value, password: pw.value};
        pw.value = '';
        btn.disabled = true;
        post('/api/sd/signin', sent).then(fail).then(function () { btn.disabled = false; draw(); },
          function () { btn.disabled = false; say.textContent = 'Did not work.'; });
      } else if (act === 'gsrc-remove') {
        fetch('/api/guide-sources/' + id + '/remove-preview').then(CE.readJson).then(function (p) {
          if (!p.ok) { say.textContent = p.error || 'Did not work.'; return; }
          confirmRemove({
            title: 'Remove ' + box.dataset.name + '?', text: p.text,
            run: function () {
              return fetch('/api/guide-sources/' + id, {method: 'DELETE',
                headers: {'Content-Type': 'application/x-www-form-urlencoded'},
                body: 'confirm=1'}).then(CE.readJson);
            },
            done: function () { draw(); root.dispatchEvent(new CustomEvent('sd-gone')); }
          });
        });
      }
    });
    var add = root.querySelector('#gsrcadd');
    if (add) add.addEventListener('click', function () {
      var loc = root.querySelector('#gsrcloc');
      if (!loc.value.trim() || add.disabled) return;
      add.disabled = true; say.textContent = '';
      post('/api/guide-sources', {kind: 'xmltv', name: root.querySelector('#gsrcname').value,
        location: loc.value, hours: root.querySelector('#gsrchours').value,
        offset_hours: root.querySelector('#gsrcoff').value}).then(fail).then(function (d) {
        add.disabled = false;
        if (d.ok) { loc.value = ''; root.querySelector('#gsrcname').value = ''; draw(); }
      }, function () { add.disabled = false; say.textContent = 'Did not work.'; });
    });
    root.addEventListener('sd-changed', draw);
    root.addEventListener('hdhr-added', draw);
    draw();
  }

  CE.confirmRemove = confirmRemove;
  CE.guideSources = guideSources;
})(window);
