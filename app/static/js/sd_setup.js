/* Schedules Direct setup, in first-run and in Settings: sign in, find a
   lineup by country and postal code, add it, and see it read. The password
   is sent once and cleared from the box at once; the page never holds it. */
(function (w) {
  'use strict';
  var CE = w.CE;

  function form(o) {
    return Object.keys(o).map(function (k) {
      return encodeURIComponent(k) + '=' + encodeURIComponent(o[k]);
    }).join('&');
  }
  function call(method, url, o) {
    var opt = {method: method};
    if (o) {
      opt.headers = {'Content-Type': 'application/x-www-form-urlencoded'};
      opt.body = form(o);
    }
    return fetch(url, opt).then(CE.readJson);
  }

  // SiliconDust's own guide: one press, nothing to type.
  function hdhrSetup(root) {
    var box = root.querySelector('#hdhrchoice');
    if (!box || box.dataset.wired) return;
    box.dataset.wired = '1';
    var v = box.querySelector('#hdhrverdict');
    function say(kind, text) {
      v.hidden = false;
      v.className = 'verdict ' + kind;
      v.querySelector('.vtext').textContent = text;
    }
    box.querySelector('#hdhradd').addEventListener('click', function () {
      var b = this;
      b.disabled = true;
      say('busy', 'Asking your tuner...');
      call('POST', '/api/guide-sources', {kind: 'hdhomerun'}).then(function (d) {
        b.disabled = false;
        if (!d.ok) { say('bad', d.error || 'Did not work.'); return; }
        say('ok', 'Added. The guide loads in a few minutes.');
        box.dispatchEvent(new CustomEvent('hdhr-added', {bubbles: true}));
      }, function () { b.disabled = false; say('bad', 'Did not work.'); });
    });
  }

  function sdSetup(root) {
    var box = root.querySelector('#sdchoice');
    if (!box || box.dataset.wired) return;
    box.dataset.wired = '1';
    var $ = function (id) { return box.querySelector('#' + id); };
    var sourceId = null;

    function say(kind, text) {
      var v = $('sdverdict');
      v.hidden = !text;
      v.className = 'verdict ' + kind;
      v.querySelector('.vtext').textContent = text || '';
    }
    function changed() {
      box.dispatchEvent(new CustomEvent('sd-changed', {bubbles: true}));
    }
    function slots(s) {
      $('sdslots').textContent = s.used + ' of ' + s.max + ' lineups used. ' +
        s.adds_left_today + (s.adds_left_today === 1 ? ' add' : ' adds') + ' left today.';
      $('sddone').hidden = !s.used;
    }
    function showFind() {
      $('sdlogin').hidden = true;
      $('sdfind').hidden = false;
      mine();
    }
    function showLogin() {
      $('sdlogin').hidden = false;
      $('sdfind').hidden = true;
      sourceId = null;
    }
    function mine() {
      return call('GET', '/api/sd/lineups').then(function (d) {
        if (!d.ok) { say('bad', d.error || 'That did not work.'); return; }
        slots(d.lineups);
        var list = $('sdmine');
        list.textContent = '';
        (d.named || d.ids.map(function (id) { return {id: id, name: id}; })).forEach(function (ln) {
          var row = document.createElement('div');
          row.className = 'tbox';
          row.dataset.id = ln.id;
          // The name people know it by; the ID is only on hover.
          var name = document.createElement('b');
          name.textContent = ln.name;
          name.title = ln.id;
          var rm = document.createElement('button');
          rm.type = 'button'; rm.className = 'tiny danger';
          rm.dataset.act = 'sd-remove'; rm.textContent = 'Remove';
          row.appendChild(name); row.appendChild(rm);
          list.appendChild(row);
        });
      });
    }
    function reset() {
      box.querySelector('#sdbody').hidden = true;
      showLogin();
      say('', '');
    }

    $('sdopen').addEventListener('click', function () {
      var body = $('sdbody');
      body.hidden = !body.hidden;
      if (body.hidden) return;
      call('GET', '/api/guide-sources').then(function (d) {
        var sd = d.ok && d.sources.filter(function (s) { return s.kind === 'sd'; })[0];
        if (sd) { sourceId = sd.id; showFind(); } else showLogin();
      });
    });

    $('sdsignin').addEventListener('click', function () {
      var b = this, user = $('sduser'), pass = $('sdpass');
      if (!user.value.trim() || !pass.value || b.disabled) return;
      b.disabled = true;
      say('busy', 'Signing in...');
      var sent = {kind: 'sd', username: user.value, password: pass.value};
      pass.value = '';
      call('POST', '/api/guide-sources', sent).then(function (d) {
        b.disabled = false;
        if (!d.ok) { say('bad', d.error || 'That login did not work.'); return; }
        user.value = '';
        sourceId = d.source.id;
        say('ok', 'Signed in.');
        showFind();
        changed();
      }, function () { b.disabled = false; say('bad', 'Did not work.'); });
    });

    $('sdsearch').addEventListener('click', function () {
      var country = $('sdcountry').value.trim(), postal = $('sdpostal').value.trim();
      if (!country || !postal) { say('bad', 'Enter a country code and a postal code.'); return; }
      say('busy', 'Looking...');
      call('POST', '/api/sd/headends', {country: country, postal: postal}).then(function (d) {
        var list = $('sdresults');
        list.textContent = '';
        if (!d.ok) { say('bad', d.error || 'That did not work.'); return; }
        say('', '');
        if (!d.lineups.length) { say('bad', 'No lineups found there.'); return; }
        d.lineups.forEach(function (ln) {
          var row = document.createElement('div');
          row.className = 'tbox';
          row.dataset.id = ln.id;
          var name = document.createElement('b');
          name.textContent = ln.name;
          var dim = document.createElement('span');
          dim.className = 'dim';
          dim.textContent = ' ' + [ln.location, ln.transport].filter(Boolean).join(', ');
          var add = document.createElement('button');
          add.type = 'button'; add.className = 'tiny primary';
          add.dataset.act = 'sd-add'; add.textContent = 'Add';
          row.appendChild(name); row.appendChild(dim); row.appendChild(add);
          list.appendChild(row);
        });
      });
    });

    $('sdresults').addEventListener('click', function (e) {
      var btn = e.target.closest('button[data-act="sd-add"]');
      if (!btn || btn.disabled) return;
      var id = btn.closest('.tbox').dataset.id;
      btn.disabled = true;
      say('busy', 'Adding...');
      call('PUT', '/api/sd/lineups/' + encodeURIComponent(id)).then(function (d) {
        if (!d.ok) { btn.disabled = false; say('bad', d.error || 'That did not work.'); return; }
        slots(d.lineups);
        mine();
        changed();
        say('busy', 'Reading the guide...');
        return call('POST', '/api/guide-sources/' + sourceId + '/refresh').then(function (r) {
          say(r.ok ? 'ok' : 'bad',
              r.ok ? 'Added. ' + (r.detail || '') : (r.error || 'Added. The guide could not be read yet.'));
          changed();
        });
      }, function () { btn.disabled = false; say('bad', 'Did not work.'); });
    });

    $('sdmine').addEventListener('click', function (e) {
      var btn = e.target.closest('button[data-act="sd-remove"]');
      if (!btn || btn.disabled) return;
      btn.disabled = true;
      call('DELETE', '/api/sd/lineups/' + encodeURIComponent(btn.closest('.tbox').dataset.id))
        .then(function (d) {
          if (!d.ok) { btn.disabled = false; say('bad', d.error || 'That did not work.'); return; }
          say('', '');
          mine();
          changed();
        }, function () { btn.disabled = false; say('bad', 'Did not work.'); });
    });

    $('sddone').addEventListener('click', function () {
      box.dispatchEvent(new CustomEvent('sd-done', {bubbles: true}));
      $('sdbody').hidden = true;
    });
    // The source was removed from the list: start over from the login.
    root.addEventListener('sd-gone', reset);
  }

  CE.sdSetup = sdSetup;
  CE.hdhrSetup = hdhrSetup;
  document.addEventListener('DOMContentLoaded', function () { sdSetup(document); hdhrSetup(document); });
})(window);
