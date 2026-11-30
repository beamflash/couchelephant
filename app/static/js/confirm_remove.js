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

  /* The guide source list in Settings, one Remove button on each source
     that can be removed. */
  function guideSources(root) {
    var list = root.querySelector('#gsrclist');
    if (!list) return;
    var say = root.querySelector('#gsrcerr');
    function draw() {
      fetch('/api/guide-sources').then(CE.readJson).then(function (d) {
        if (!d.ok || !root.querySelector('#gsrclist')) return;
        list.innerHTML = d.sources.length ? d.sources.map(function (s) {
          return '<div class="tbox" data-id="' + s.id + '" data-name="' + CE.esc(s.name) +
            '"><div class="tbhead"><b>' + CE.esc(s.name) + '</b> <span class="dim">' +
            CE.esc(s.kind) + '</span>' +
            '<span class="tbact">' + (s.removable
              ? '<button type="button" class="tiny danger" data-act="gsrc-remove">Remove</button>'
              : '<button type="button" class="tiny danger" disabled ' +
                'title="Remove Plex in Settings, Plex">Remove</button>') + '</span></div>' +
            (s.removable ? '' : '<div class="help">Remove Plex in Settings, Plex.</div>') +
            '</div>';
        }).join('') : '<span class="help">No guide source yet.</span>';
      });
    }
    list.addEventListener('click', function (e) {
      var btn = e.target.closest('button[data-act="gsrc-remove"]');
      if (!btn) return;
      var box = btn.closest('.tbox'), id = box.dataset.id;
      say.textContent = '';
      fetch('/api/guide-sources/' + id + '/remove-preview').then(CE.readJson).then(function (p) {
        if (!p.ok) { say.textContent = p.error || 'Did not work.'; return; }
        confirmRemove({
          title: 'Remove ' + box.dataset.name + '?', text: p.text,
          run: function () {
            return fetch('/api/guide-sources/' + id, {method: 'DELETE',
              headers: {'Content-Type': 'application/x-www-form-urlencoded'},
              body: 'confirm=1'}).then(CE.readJson);
          },
          done: draw
        });
      });
    });
    draw();
  }

  CE.confirmRemove = confirmRemove;
  CE.guideSources = guideSources;
})(window);
