/* Playlists in Settings: add, refresh, turn off, edit, pick groups and
   channels, remove through the red confirm. The address, the header values
   and the stream links are never sent to the page, so the edit boxes start
   empty and blank keeps what is there. */
(function (w) {
  'use strict';
  var CE = w.CE;

  function when(t) { return t ? new Date(t * 1000).toLocaleString() : ''; }
  function form(o) {
    return Object.keys(o).map(function (k) {
      return encodeURIComponent(k) + '=' + encodeURIComponent(o[k]);
    }).join('&');
  }
  function send(method, url, o) {
    return fetch(url, {method: method,
      headers: {'Content-Type': 'application/x-www-form-urlencoded'},
      body: form(o || {})}).then(CE.readJson);
  }

  function playlists(root) {
    // Which tuner kind goes first: saved at once.
    var pk = root.querySelector('#preferkind');
    if (pk) pk.addEventListener('change', function () {
      var say = root.querySelector('#preferkindsay');
      send('POST', '/api/prefer-kind', {kind: pk.value}).then(function (d) {
        say.textContent = d.ok ? 'Saved' : (d.error || 'Did not work.');
      });
    });

    var list = root.querySelector('#plstlist');
    if (!list) return;
    var say = root.querySelector('#plsterr');
    function result(p) {
      if (p.last_error) return 'Last result: failed, ' + p.last_error;
      if (p.last_ok_at) return 'Last result: fine, ' + when(p.last_ok_at);
      return 'Last result: not run yet';
    }
    function card(p) {
      return '<div class="tbox' + (p.enabled ? '' : ' off') + '" data-id="' + p.id +
        '" data-name="' + CE.esc(p.name) + '" data-start="' + (p.number_start || '') +
        '" data-ignore="' + (p.ignore_tvg_chno ? 1 : 0) + '" data-fromname="' +
        (p.number_from_name ? 1 : 0) + '"><div class="tbhead"><b>' + CE.esc(p.name) +
        '</b> <span class="dim">' + p.channels + ' of ' + p.total + ' channels on</span>' +
        (p.enabled ? '' : '<span class="pill">off</span>') + '<span class="tbact">' +
        (p.enabled ? '<button type="button" class="tiny" data-act="pl-refresh">Refresh now</button>' : '') +
        '<button type="button" class="tiny" data-act="pl-toggle">' +
        (p.enabled ? 'Turn off' : 'Turn on') + '</button>' +
        '<button type="button" class="tiny danger" data-act="pl-remove">Remove</button></span></div>' +
        '<div class="help">' + CE.esc(result(p)) + '</div>' +
        '<div class="help">Every ' + p.hours + ' hours, ' + p.max_streams + ' at once' +
        (p.live_buffer_seconds > 0 ? ', ' + p.live_buffer_seconds + 's buffer' : '') + '</div>' +
        '<details class="plgroups"><summary>Groups and channels</summary>' +
        '<div class="plgl help">Loading...</div></details>' +
        '<details class="gsedit"><summary>Edit</summary>' +
        '<label>Name <input class="pname" value="' + CE.esc(p.name) + '"></label> ' +
        '<label>New address <input class="ploc" type="password" autocomplete="off" ' +
        'placeholder="Leave empty to keep it"></label> ' +
        '<label>Refresh hours <input class="phours" type="number" min="1" max="168" value="' + p.hours +
        '" style="width:76px"></label> ' +
        '<label>Streams at once <input class="pstreams" type="number" min="1" max="16" value="' +
        p.max_streams + '" style="width:76px"></label> ' +
        '<label>Live buffer <select class="pbuf">' +
        CE.bufOptions(p.live_buffer_seconds != null ? p.live_buffer_seconds : 10) +
        '</select></label> ' +
        '<label>User agent <input class="pua" value="' + CE.esc(p.user_agent) + '"></label> ' +
        '<label>Headers <textarea class="phead" rows="2" placeholder="Name: value, one per line' +
        (p.header_names.length ? '. Now set: ' + CE.esc(p.header_names.join(', ')) +
          '. Empty keeps them' : '') + '"></textarea></label> ' +
        '<label>First number <input class="pstart" type="number" min="1" max="99999" value="' +
        (p.number_start || '') + '" placeholder="automatic" style="width:100px"></label> ' +
        '<label><input type="checkbox" class="pignore"' + (p.ignore_tvg_chno ? ' checked' : '') +
        '> Ignore playlist numbers, start at the first number</label> ' +
        '<label><input type="checkbox" class="pname-num"' + (p.number_from_name ? ' checked' : '') +
        '> Take a number from the channel name</label> ' +
        '<div class="help plrenum" hidden>Saving gives this playlist\'s channels new numbers.</div>' +
        '<button type="button" class="tiny primary" data-act="pl-save">Save</button></details></div>';
    }
    function draw() {
      // Keep any panel the person has open while the list is redrawn.
      var open = {};
      list.querySelectorAll('.tbox').forEach(function (b) {
        open[b.dataset.id] = b.querySelector('.plgroups').open;
      });
      fetch('/api/playlists').then(CE.readJson).then(function (d) {
        if (!d.ok || !root.querySelector('#plstlist')) return;
        list.innerHTML = d.playlists.length ? d.playlists.map(card).join('') :
          '<span class="help">No playlist yet.</span>';
        list.querySelectorAll('.tbox').forEach(function (b) {
          var g = b.querySelector('.plgroups');
          g.addEventListener('toggle', function () { if (g.open) groups(b); });
          if (open[b.dataset.id]) { g.open = true; }
        });
      });
    }
    // Anything that changes the channels tells the Channels page.
    function fail(d) {
      say.textContent = d.ok ? '' : (d.error || 'Did not work.');
      if (d.ok) root.dispatchEvent(new Event('ce:channels'));
      return d;
    }

    // The group list; a group opens to its channels.
    function groups(box) {
      var id = box.dataset.id, host = box.querySelector('.plgl');
      fetch('/api/playlists/' + id + '/groups').then(CE.readJson).then(function (d) {
        if (!d.ok) { host.textContent = d.error || 'Did not work.'; return; }
        host.className = 'plgl';
        host.innerHTML = d.groups.map(function (g, i) {
          return '<div class="plgrow" data-group="' + CE.esc(g.group) + '">' +
            '<label><input type="checkbox" class="plgon"' + (g.on === g.total ? ' checked' : '') +
            ' data-partial="' + (g.on > 0 && g.on < g.total ? 1 : 0) + '"> ' +
            CE.esc(g.group || 'No group') + '</label> <span class="dim tiny">' + g.on + ' of ' +
            g.total + '</span> <button type="button" class="tiny" data-act="pl-open">Channels</button>' +
            '<div class="plchans"></div></div>';
        }).join('') || '<span class="help">No channels.</span>';
        host.querySelectorAll('.plgon').forEach(function (c) {
          c.indeterminate = c.dataset.partial === '1';
        });
      });
    }
    function channels(row, box) {
      var host = row.querySelector('.plchans');
      fetch('/api/playlists/' + box.dataset.id + '/groups?group=' +
            encodeURIComponent(row.dataset.group)).then(CE.readJson).then(function (d) {
        if (!d.ok) { host.textContent = d.error || 'Did not work.'; return; }
        host.innerHTML = d.channels.map(function (c) {
          return '<div class="plchan" data-entry="' + c.id + '"><label><input type="checkbox" ' +
            'class="plcon"' + (c.enabled ? ' checked' : '') + '> ' + CE.esc(c.name) + '</label> ' +
            '<span class="dim tiny">' + CE.esc(c.number) + '</span>' +
            (c.clash ? ' <span class="pill bad">number was taken</span>' : '') + '</div>';
        }).join('') + (d.more ? '<span class="help">Only the first 200 are shown.</span>' : '');
      });
    }

    // A new first number or numbering rule renumbers the channels: said before Save.
    function renumberNote(e) {
      var box = e.target.closest('.tbox');
      if (!box || !e.target.matches('.pstart, .pignore, .pname-num')) return;
      var d = box.dataset;
      box.querySelector('.plrenum').hidden =
        box.querySelector('.pstart').value.trim() === d.start &&
        (box.querySelector('.pignore').checked ? '1' : '0') === d.ignore &&
        (box.querySelector('.pname-num').checked ? '1' : '0') === d.fromname;
    }
    list.addEventListener('input', renumberNote);

    list.addEventListener('change', function (e) {
      renumberNote(e);
      var box = e.target.closest('.tbox');
      if (!box) return;
      var o = null;
      if (e.target.classList.contains('plgon'))
        o = {group: e.target.closest('.plgrow').dataset.group, enabled: e.target.checked ? '1' : '0'};
      else if (e.target.classList.contains('plcon'))
        o = {entry: e.target.closest('.plchan').dataset.entry, enabled: e.target.checked ? '1' : '0'};
      if (!o) return;
      say.textContent = '';
      var row = e.target.closest('.plgrow');
      var wasOpen = row && row.querySelector('.plchans').childNodes.length;
      send('POST', '/api/playlists/' + box.dataset.id + '/groups', o).then(fail).then(function (d) {
        if (!d.ok) return;
        var open = row && row.dataset.group, plc = box.querySelector('.plgl');
        groups(box);
        // Reopen the group the person was in.
        if (wasOpen || e.target.classList.contains('plcon')) {
          setTimeout(function () {
            plc.querySelectorAll('.plgrow').forEach(function (r) {
              if (r.dataset.group === open) channels(r, box);
            });
          }, 150);
        }
        box.querySelector('.tbhead .dim').textContent = d.playlist.channels + ' of ' +
          d.playlist.total + ' channels on';
      });
    });

    list.addEventListener('click', function (e) {
      var btn = e.target.closest('button[data-act]');
      if (!btn) return;
      var box = btn.closest('.tbox'), id = box.dataset.id, act = btn.dataset.act;
      say.textContent = '';
      if (act === 'pl-open') {
        channels(btn.closest('.plgrow'), box);
      } else if (act === 'pl-refresh') {
        btn.disabled = true; btn.textContent = 'Refreshing...';
        send('POST', '/api/playlists/' + id + '/refresh').then(fail).then(draw, function () {
          say.textContent = 'Did not work.'; draw();
        });
      } else if (act === 'pl-toggle') {
        send('POST', '/api/playlists/' + id, {enabled: box.classList.contains('off') ? '1' : '0'})
          .then(fail).then(draw);
      } else if (act === 'pl-save') {
        var o = {name: box.querySelector('.pname').value, hours: box.querySelector('.phours').value,
          max_streams: box.querySelector('.pstreams').value, user_agent: box.querySelector('.pua').value,
          headers: box.querySelector('.phead').value, location: box.querySelector('.ploc').value,
          number_start: box.querySelector('.pstart').value,
          number_from_name: box.querySelector('.pname-num').checked ? '1' : '0',
          ignore_tvg_chno: box.querySelector('.pignore').checked ? '1' : '0',
          live_buffer_seconds: box.querySelector('.pbuf').value};
        btn.disabled = true;
        send('POST', '/api/playlists/' + id, o).then(fail).then(function (d) {
          btn.disabled = false;
          if (d.ok) draw();
        }, function () { btn.disabled = false; say.textContent = 'Did not work.'; });
      } else if (act === 'pl-remove') {
        fetch('/api/playlists/' + id + '/remove-preview').then(CE.readJson).then(function (p) {
          if (!p.ok) { say.textContent = p.error || 'Did not work.'; return; }
          CE.confirmRemove({
            title: 'Remove ' + box.dataset.name + '?', text: p.text,
            run: function () { return send('DELETE', '/api/playlists/' + id, {confirm: '1'}); },
            done: function () { draw(); root.dispatchEvent(new Event('ce:channels')); }
          });
        });
      }
    });

    var add = root.querySelector('#plstadd');
    if (add) add.addEventListener('click', function () {
      var loc = root.querySelector('#plstloc');
      if (!loc.value.trim() || add.disabled) return;
      add.disabled = true; add.textContent = 'Reading...'; say.textContent = '';
      var bufEl = root.querySelector('#plstbuf');
      var ignEl = root.querySelector('#plstignore');
      send('POST', '/api/playlists', {name: root.querySelector('#plstname').value,
        location: loc.value, max_streams: root.querySelector('#plststreams').value,
        hours: root.querySelector('#plsthours').value,
        ignore_tvg_chno: ignEl && ignEl.checked ? '1' : '0',
        number_start: ignEl && ignEl.checked ? root.querySelector('#plstfirst').value : '',
        live_buffer_seconds: bufEl ? bufEl.value : '10'}).then(fail).then(function (d) {
        add.disabled = false; add.textContent = 'Add';
        if (d.ok) {
          loc.value = ''; root.querySelector('#plstname').value = '';
          if (d.big) say.textContent = 'That is a long playlist, so every channel starts off. ' +
            'Open Groups and channels and turn on the ones you want.';
          draw();
        }
      }, function () { add.disabled = false; add.textContent = 'Add'; say.textContent = 'Did not work.'; });
    });
    draw();
  }

  CE.playlists = playlists;
})(window);
