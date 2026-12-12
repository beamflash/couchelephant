// The launch intro. The head script in base.html decided whether it plays
// (once per browser session, not when turned off, never for automated
// browsers) and put ce-intro-on on <html>. This starts it, in step with the
// sound, and takes it away on a click, a key, or when it ends. The page under
// it loads and works the whole time.
(function () {
  var box = document.getElementById('ce-intro');
  var root = document.documentElement;

  // The switch in Settings, "This browser". Works with or without the overlay.
  document.addEventListener('change', function (e) {
    if (!e.target || e.target.id !== 'intropref') return;
    try { localStorage.setItem('ce-intro', e.target.checked ? 'on' : 'off'); } catch (x) {}
  });
  function paintPref() {
    var c = document.getElementById('intropref');
    if (!c || c.dataset.painted) return;
    c.dataset.painted = '1';
    try { c.checked = localStorage.getItem('ce-intro') !== 'off'; } catch (x) {}
  }
  paintPref();
  document.addEventListener('DOMContentLoaded', paintPref);
  // Settings opens in an overlay that is added later.
  new MutationObserver(paintPref).observe(document.documentElement, {childList: true, subtree: true});

  if (!box || !root.classList.contains('ce-intro-on')) return;
  var reduced = window.matchMedia && matchMedia('(prefers-reduced-motion: reduce)').matches;
  var ms = reduced ? 1600 : 2800;
  var over = false, audio = null;

  function end() {
    if (over) return;
    over = true;
    root.classList.remove('ce-intro-on');
    document.removeEventListener('keydown', end, true);
    if (audio) { try { audio.pause(); } catch (e) {} }
    box.parentNode && box.parentNode.removeChild(box);
  }

  function go() {
    if (box.classList.contains('go')) return;
    box.classList.add('go');
    setTimeout(end, ms);
  }

  box.addEventListener('click', end);
  document.addEventListener('keydown', end, true);

  // Sound only where the browser allows it. Blocked, it plays silently and
  // says nothing. The picture starts when the sound does, or at once if not.
  if (reduced) { go(); return; }
  try {
    audio = new Audio('/static/intro.m4a');
    audio.volume = 0.8;
    audio.addEventListener('playing', go, {once: true});
    var p = audio.play();
    if (p && p.catch) p.catch(function () { audio = null; go(); });
    setTimeout(go, 400);
  } catch (e) { go(); }
})();
