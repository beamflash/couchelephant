/* The player, shared by every page that plays something.

   One video element for the whole page, made the first time it is needed, so
   leaving it always stops the stream and gives the tuner back. Home plays
   recordings and channels, Recordings plays recordings, and the guide tunes a
   channel, all through the three calls at the bottom. */
(function () {
  var el = null, video = null, msg = null, banner = null, hls = null, now = null, beat = null;
  var onNow = null, beat_n = 0, pausedAt = null, scrub = null, scrubAsked = 0, liveTune = false, lastVolume = 1;
  // What-is-on asks are numbered: an older answer that comes late is dropped.
  var nowAsked = 0, nowApplied = 0;
  var breaks = [], breaksTimer = null, playingCut = false;
  var guideBox = null, guideLoadedAt = 0;
  var pendingSwitch = null, recoveredEpoch = -1, bannerShownEpoch = -1, pendingSeek = null;
  var bannerTimer = null, bannerFadeTimer = null, wantedCc = false;
  // Our row is the player's controls, live or recorded.
  var ownRow = false;
  // A seek on its way: the bar stays on it until the video is there.
  var seekTo = null, seekSince = 0, lastSkipAt = 0, lastSkipTarget = 0, skipSeekPending = false;
  // The small pictures along the recording, and the track being dragged.
  var previews = null, previewsAt = 0, dragF = null;
  var CC_KEY = 'ce.captions', CC_SIZE_KEY = 'ce.captionSize';
  // The five caption sizes, the same steps and names on every app. Default
  // is the size captions always had; the others are a share of it.
  var CC_SIZES = [['smallest', 'Smallest', 60], ['small', 'Small', 80], ['default', 'Default', 100],
                  ['large', 'Large', 125], ['largest', 'Largest', 150]];
  // Clear captions: each line it took off and the end of the run of cues
  // that carry it, so a stuck line the source keeps sending stays off.
  var ccCleared = null;
  // Idle hiding, small mode and the automatic ad skip.
  var idleTimer = null, idle = false, midOn = false, mini = false;
  var autoSkip = false, autoSkipped = {}, skipMsgTimer = null;
  // The source stopped (sourceNote, from the server) or the video failed
  // here (failedHere). Either way the player never gives up: it says so and
  // loads the stream again by itself, sooner each time the server says the
  // source is back.
  var sourceNote = null, failedHere = false, retryTimer = null, retryStep = 0;
  var RETRY_SECONDS = [2, 4, 8, 15, 30];
  var LIVE_NOTE = 'The channel stopped sending. CouchElephant keeps trying and plays it again as soon as it comes back.';
  var REC_NOTE = 'This recording stopped loading. Trying again.';

  // Captions on or off is kept in this browser, so the next video starts the
  // way the last one was left. Storage can be missing; then they start off.
  function captionsWanted() {
    try { return localStorage.getItem(CC_KEY) === 'on'; } catch (e) { return false; }
  }
  function keepCaptions(on) {
    try { localStorage.setItem(CC_KEY, on ? 'on' : 'off'); } catch (e) {}
  }
  function captionTracks() {
    return Array.prototype.filter.call(video.textTracks, function (t) {
      return t.kind === 'captions' || t.kind === 'subtitles';
    });
  }
  function showCaptions(on) {
    // Each video adds its own track and the old ones stay on the element, so
    // only the newest is the one with captions in it.
    var all = captionTracks();
    all.forEach(function (t, i) { t.mode = on && i === all.length - 1 ? 'showing' : 'hidden'; });
    el.querySelector('#tvpcc').classList.toggle('ccon', on);
    el.querySelector('#tvccbox').hidden = !captionTracks().length;
    if (el.querySelector('#tvccbox').hidden) closeCcMenu(false);
    else drawCcMenu();
    var t = all[all.length - 1];
    if (on && t) watchCleared(t);
  }
  function captionsShown() {
    return el.querySelector('#tvpcc').classList.contains('ccon');
  }

  // The caption size is kept in this browser, like captions on or off.
  function captionSize() {
    var v = null;
    try { v = localStorage.getItem(CC_SIZE_KEY); } catch (e) {}
    return CC_SIZES.some(function (z) { return z[0] === v; }) ? v : 'default';
  }
  function setCaptionSize(v) {
    try { localStorage.setItem(CC_SIZE_KEY, v); } catch (e) {}
    applyCaptionSize();
    drawCcMenu();
  }
  // The style sheet sizes the browser's own caption lines by this.
  function applyCaptionSize() {
    var v = captionSize();
    if (v === 'default') video.removeAttribute('data-ccsize');
    else video.setAttribute('data-ccsize', v);
  }

  // Takes the lines on screen now off, and starts captions fresh from here.
  // A stuck line comes back cue after cue, so cues with the same words that
  // follow on without a gap go too. A new line shows as usual.
  function clearCaptions() {
    var all = captionTracks(), t = all[all.length - 1];
    if (!t || !t.cues) return;
    var at = video.currentTime;
    ccCleared = {};
    Array.prototype.forEach.call(t.cues, function (c) {
      if (c.startTime <= at && c.endTime > at) ccCleared[c.text] = c.endTime;
    });
    watchCleared(t);
    sweepCleared(t);
  }
  function watchCleared(t) {
    if (t.ceWatched) return;
    t.ceWatched = true;
    t.addEventListener('cuechange', function () { sweepCleared(t); });
  }
  function sweepCleared(t) {
    if (!ccCleared || !t.cues) return;
    var at = video.currentTime, gone = [];
    // The list is in start order, so a run grows as it is walked.
    Array.prototype.forEach.call(t.cues, function (c) {
      var until = ccCleared[c.text];
      if (until === undefined || c.endTime < at - 0.5 || c.startTime > until + 0.5) return;
      gone.push(c);
      ccCleared[c.text] = Math.max(until, c.endTime);
    });
    gone.forEach(function (c) { try { t.removeCue(c); } catch (e) {} });
  }

  // The captions menu: on or off, the size, and Clear captions.
  function drawCcMenu() {
    var menu = el.querySelector('#tvccmenu');
    var on = captionsShown(), size = captionSize();
    var html = '<div role="group" aria-label="Subtitles"><div class="tvcmhead" aria-hidden="true">Subtitles</div>' +
      '<button type="button" role="menuitemradio" data-cc="off" aria-checked="' + !on + '">Off</button>' +
      '<button type="button" role="menuitemradio" data-cc="on" aria-checked="' + on + '">CC</button></div>' +
      '<div role="group" aria-label="Caption size"><div class="tvcmhead" aria-hidden="true">Caption size</div>';
    CC_SIZES.forEach(function (z) {
      html += '<button type="button" role="menuitemradio" data-size="' + z[0] + '" aria-checked="' +
        (z[0] === size) + '">' + z[1] + '</button>';
    });
    html += '</div>';
    if (on) html += '<button type="button" role="menuitem" data-clear="1" class="tvcmclear">Clear captions</button>';
    if (menu.getAttribute('data-html') === html) return;
    var had = document.activeElement && menu.contains(document.activeElement) ? document.activeElement : null;
    var key = had && (had.getAttribute('data-cc') || had.getAttribute('data-size') || had.getAttribute('data-clear'));
    menu.innerHTML = html;
    menu.setAttribute('data-html', html);
    if (key) {
      var back = menu.querySelector('[data-cc="' + key + '"],[data-size="' + key + '"],[data-clear="' + key + '"]');
      if (back) back.focus();
    }
  }
  function setCaptionsOn(on) {
    wantedCc = on;
    keepCaptions(on);
    showCaptions(on);
  }
  function openCcMenu() {
    closeAudioMenu(false);
    drawCcMenu();
    var menu = el.querySelector('#tvccmenu');
    menu.hidden = false;
    el.querySelector('#tvpcc').setAttribute('aria-expanded', 'true');
    var on = menu.querySelector('[data-cc][aria-checked="true"]') || menu.querySelector('button');
    if (on) on.focus();
  }
  function closeCcMenu(refocus) {
    if (!el) return;
    var menu = el.querySelector('#tvccmenu');
    if (menu.hidden) return;
    menu.hidden = true;
    el.querySelector('#tvpcc').setAttribute('aria-expanded', 'false');
    if (refocus) el.querySelector('#tvpcc').focus();
  }

  // The row's buttons are icons, as in other players; the words stay in
  // aria-label and the tooltip.
  function svg(body, fill) {
    return '<svg class="tvicon" viewBox="0 0 24 24" aria-hidden="true" focusable="false"' +
      (fill ? ' fill="currentColor" stroke="none"' :
              ' fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"') +
      '>' + body + '</svg>';
  }
  var ICON = {
    play: svg('<path d="M7 4.5v15a1 1 0 0 0 1.5.86l12-7.5a1 1 0 0 0 0-1.72l-12-7.5A1 1 0 0 0 7 4.5z"/>', true),
    pause: svg('<rect x="6" y="4.5" width="4" height="15" rx="1"/><rect x="14" y="4.5" width="4" height="15" rx="1"/>', true),
    sound: svg('<path d="M11 5 6 9H3v6h3l5 4V5z"/><path d="M15.5 8.5a5 5 0 0 1 0 7"/><path d="M18.5 5.5a9 9 0 0 1 0 13"/>'),
    muted: svg('<path d="M11 5 6 9H3v6h3l5 4V5z"/><path d="m16 9 6 6"/><path d="m22 9-6 6"/>'),
    full: svg('<path d="M4 9V4h5"/><path d="M20 9V4h-5"/><path d="M4 15v5h5"/><path d="M20 15v5h-5"/>'),
    unfull: svg('<path d="M9 4v5H4"/><path d="M15 4v5h5"/><path d="M9 20v-5H4"/><path d="M15 20v-5h5"/>'),
    back: svg('<path d="M3.5 12a8.5 8.5 0 1 0 2.6-6.1"/><path d="M3.5 4v5h5"/>' +
              '<text x="12" y="16" text-anchor="middle" font-size="9" font-weight="700" ' +
              'fill="currentColor" stroke="none">5</text>'),
    fwd: svg('<path d="M20.5 12a8.5 8.5 0 1 1-2.6-6.1"/><path d="M20.5 4v5h-5"/>' +
              '<text x="12" y="16" text-anchor="middle" font-size="8" font-weight="700" ' +
              'fill="currentColor" stroke="none">10</text>'),
    mini: svg('<rect x="2.5" y="4.5" width="19" height="15" rx="2"/>' +
              '<rect x="12" y="11.5" width="7" height="5" rx="1" fill="currentColor"/>'),
    expand: svg('<path d="M14 4h6v6"/><path d="M10 20H4v-6"/><path d="m20 4-7 7"/><path d="m4 20 7-7"/>'),
    close: svg('<path d="m6 6 12 12"/><path d="m18 6-12 12"/>'),
    cc: svg('<rect x="2.5" y="5" width="19" height="14" rx="2.5"/>' +
            '<path d="M10.5 10.2a2.2 2.2 0 1 0 0 3.6"/><path d="M17 10.2a2.2 2.2 0 1 0 0 3.6"/>')
  };

  function build() {
    if (el) return;
    el = document.createElement('div');
    el.className = 'tvplayer';
    el.id = 'tvplayer';
    el.hidden = true;
    el.innerHTML =
      '<div class="tvpbar">' +
        '<img class="tvplogo" id="tvplogo" alt="" hidden>' +
        '<span class="tvpnum" id="tvpnum"></span>' +
        '<div class="tvptitle"><b id="tvpt"></b></div>' +
        '<button type="button" id="tvpinfo" class="tvpinfo" aria-label="About this program"' +
          ' aria-expanded="false">i</button>' +
        // Captions: a menu with on or off, the size and Clear captions. C
        // turns them on and off without it.
        '<span class="tvcaudiobox" id="tvccbox" hidden>' +
          '<button type="button" id="tvpcc" class="tvic" aria-haspopup="true" aria-expanded="false"' +
            ' aria-label="Captions" title="Captions (C)">' + ICON.cc + '</button>' +
          '<div class="tvcmenu" id="tvccmenu" role="menu" aria-label="Captions" hidden></div>' +
        '</span>' +
        '<button type="button" id="tvpguide" hidden aria-expanded="false"' +
          ' title="The guide over the picture (down arrow)">Guide</button>' +
        '<button type="button" id="tvpstart">From the start</button>' +
        '<button type="button" id="tvplive" class="tvlivebtn">Live</button>' +
        '<button type="button" id="tvpmini" class="tvic" aria-label="Small player"' +
          ' title="Small player">' + ICON.mini + '</button>' +
        '<button type="button" id="tvpclose" aria-label="Close the player">Close</button>' +
      '</div>' +
      '<div class="tvpabout" id="tvpabout" hidden>' +
        '<div class="tvpsub dim" id="tvps"></div><p id="tvpdesc"></p>' +
      '</div>' +
      '<div class="tvpic" id="tvpic">' +
        '<video id="tvvideo" controls playsinline></video>' +
        // The one row of controls, in place of the browser's own.
        '<div class="tvscrub" id="tvscrub" role="group" aria-label="Player controls" hidden>' +
          '<button type="button" id="tvcplay" class="tvic" aria-label="Play"' +
            ' title="Play (Space)">' + ICON.play + '</button>' +
          '<button type="button" id="tvcback" class="tvic" aria-label="Back 5 seconds"' +
            ' title="Back 5 seconds (Left arrow)">' + ICON.back + '</button>' +
          '<button type="button" id="tvcfwd" class="tvic" aria-label="Forward 10 seconds"' +
            ' title="Forward 10 seconds (Right arrow)">' + ICON.fwd + '</button>' +
          '<div class="tvscrubwrap">' +
            // The picture and time over the place the pointer is on the bar.
            '<div class="tvprev" id="tvprev" aria-hidden="true" hidden>' +
              '<img id="tvprevimg" alt="" hidden><span id="tvprevt"></span>' +
            '</div>' +
            '<span class="tvscrubt" id="tvscrubl"></span>' +
            '<div class="tvscrubtrack" id="tvscrubtrack" role="slider" tabindex="0"' +
              ' aria-label="Program bar"></div>' +
            '<span class="tvscrubt" id="tvscrubr"></span>' +
          '</div>' +
          '<button type="button" id="tvcmute" class="tvic" aria-label="Mute" aria-pressed="false"' +
            ' title="Mute (M)">' + ICON.sound + '</button>' +
          '<input type="range" id="tvcvol" min="0" max="1" step="0.05" value="1"' +
            ' aria-label="Volume">' +
          '<span id="tvcslot"></span>' +
          '<span class="tvcaudiobox" id="tvcaudiobox" hidden>' +
            '<button type="button" id="tvcaudio" aria-haspopup="true" aria-expanded="false">' +
              'Audio</button>' +
            '<div class="tvcmenu" id="tvcmenu" role="menu" aria-label="Audio track" hidden></div>' +
          '</span>' +
          '<button type="button" id="tvcfull" class="tvic" aria-label="Full screen" aria-pressed="false"' +
            ' title="Full screen (F)">' + ICON.full + '</button>' +
        '</div>' +
        // Big buttons on the picture while the pointer moves over it. The row
        // has the same ones for keyboard and screen readers, so these are
        // for the pointer only.
        '<div class="tvpmid" id="tvpmid" aria-hidden="true">' +
          '<button type="button" id="tvmback" class="tvbig" tabindex="-1"' +
            ' title="Back 5 seconds">' + ICON.back + '</button>' +
          '<button type="button" id="tvmplay" class="tvbig tvbigmain" tabindex="-1"' +
            ' title="Play (Space)">' + ICON.play + '</button>' +
          '<button type="button" id="tvmfwd" class="tvbig" tabindex="-1"' +
            ' title="Forward 10 seconds">' + ICON.fwd + '</button>' +
        '</div>' +
        // The small player's own bar.
        '<div class="tvpminibar" id="tvpminibar">' +
          '<button type="button" id="tvxexpand" class="tvic" aria-label="Expand the player"' +
            ' title="Expand">' + ICON.expand + '</button>' +
          '<button type="button" id="tvxplay" class="tvic" aria-label="Play"' +
            ' title="Play">' + ICON.play + '</button>' +
          '<span class="tvxtitle" id="tvxtitle"></span>' +
          '<button type="button" id="tvxclose" class="tvic" aria-label="Close the player"' +
            ' title="Close">' + ICON.close + '</button>' +
        '</div>' +
        '<div class="tvpmsg" id="tvpmsg" hidden></div>' +
        '<button type="button" class="tvpretry" id="tvpretry" hidden>Try now</button>' +
        '<button type="button" class="tvpskip" id="tvpskip" hidden>Skip ad</button>' +
        '<div class="tvpguidebox" id="tvpguidebox" hidden></div>' +
      '</div>';
    document.body.appendChild(el);
    video = el.querySelector('#tvvideo');
    msg = el.querySelector('#tvpmsg');
    el.querySelector('#tvpretry').addEventListener('click', function () { reloadNow(); });
    banner = document.getElementById('tvpbanner');
    if (!banner) {
      banner = document.createElement('div');
      banner.className = 'tvpbanner';
      banner.id = 'tvpbanner';
      banner.setAttribute('role', 'status');
      banner.setAttribute('aria-live', 'polite');
      banner.hidden = true;
      el.querySelector('#tvpic').appendChild(banner);
    }
    el.querySelector('#tvpclose').addEventListener('click', close);
    guideBox = el.querySelector('#tvpguidebox');
    el.querySelector('#tvpguide').addEventListener('click', function () {
      if (guideBox.hidden) openGuide(); else closeGuide();
    });
    el.querySelector('#tvpcc').addEventListener('click', function () {
      if (el.querySelector('#tvccmenu').hidden) openCcMenu(); else closeCcMenu(false);
    });
    el.querySelector('#tvccmenu').addEventListener('click', function (e) {
      var b = e.target.closest && e.target.closest('button');
      if (!b) return;
      if (b.hasAttribute('data-cc')) setCaptionsOn(b.getAttribute('data-cc') === 'on');
      else if (b.hasAttribute('data-size')) setCaptionSize(b.getAttribute('data-size'));
      else if (b.hasAttribute('data-clear')) clearCaptions();
      closeCcMenu(true);
    });
    applyCaptionSize();
    el.querySelector('#tvpinfo').addEventListener('click', function () {
      var box = el.querySelector('#tvpabout');
      box.hidden = !box.hidden;
      this.setAttribute('aria-expanded', box.hidden ? 'false' : 'true');
      if (!box.hidden) whatIsOn();
    });
    // A track appears once the player has found captions in the video. It is
    // set the way this browser last left captions.
    video.textTracks.addEventListener('addtrack', function () {
      setTimeout(function () { showCaptions(wantedCc); }, 0);
    });
    // A second video on the same page reuses the track it already has, which
    // adds nothing, so the setting is laid on again once it plays.
    video.addEventListener('playing', function () {
      showCaptions(wantedCc);
      if (failedHere) recovered();
    });
    // Back and ready to play (a paused player never sends 'playing').
    video.addEventListener('canplay', function () { if (failedHere) recovered(); });
    el.querySelector('#tvpstart').addEventListener('click', function () {
      holdSeek(0); video.play().catch(function () {});
    });
    el.querySelector('#tvplive').addEventListener('click', function () {
      holdSeek(liveEdge()); video.play().catch(function () {});
    });
    document.addEventListener('keydown', function (e) {
      if (el.hidden) return;
      // The small player leaves the page's keys alone unless it has the focus.
      if (mini && !el.contains(e.target)) return;
      poke();
      var typing = e.target && /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName);
      var inMenu = e.target && e.target.closest && e.target.closest('#tvcmenu, #tvccmenu');
      if (inMenu && /^Arrow(Up|Down)$/.test(e.key)) {
        // Up and Down walk the audio or captions menu; nothing else hears them.
        e.preventDefault();
        var items = Array.prototype.slice.call(inMenu.querySelectorAll('button'));
        var at = items.indexOf(e.target) + (e.key === 'ArrowDown' ? 1 : -1);
        items[(at + items.length) % items.length].focus();
      } else if (inMenu && /^Arrow(Left|Right)$|^Home$|^End$/.test(e.key)) {
        e.preventDefault();
      } else if (e.key === 'Escape') {
        if (!el.querySelector('#tvcmenu').hidden) closeAudioMenu(true);
        else if (!el.querySelector('#tvccmenu').hidden) closeCcMenu(true);
        else if (!guideBox.hidden) closeGuide(); else close();
      } else if (e.key === 'ArrowDown' && !typing && onAir() && guideBox.hidden) {
        // Down opens the guide over live TV, as on the television.
        e.preventDefault();
        openGuide();
      } else if (e.key === 'ArrowUp' && !typing && !guideBox.hidden) {
        e.preventDefault();
        closeGuide();
      } else if (ownRow && !e.ctrlKey && !e.metaKey && !e.altKey) {
        rowKey(e);
      }
    });
    window.addEventListener('pagehide', function () {
      // Leaving the page closes the player: live TV gives its tuner back now.
      if (now && now.kind === 'live') navigator.sendBeacon('/api/tv/live/' + now.id + '/stop');
      else report();
    });
    // Inside an ad break the Skip button shows. Nothing skips on its own.
    video.addEventListener('seeked', function () {
      pendingSeek = null;
      // Landed: the video's own time is the truth again.
      if (seekTo != null) { seekTo = null; drawScrub(); }
      if (skipSeekPending) { skipSeekPending = false; return; }
      if (lastSkipAt && (Date.now() - lastSkipAt) <= 15000) {
        var cur = video.currentTime || 0;
        if (Math.abs(cur - lastSkipTarget) > 1.0 || (Date.now() - lastSkipAt) >= 1500) {
          postPosition(cur);
        }
      }
    });
    video.addEventListener('timeupdate', function () {
      if (pendingSeek != null && video.currentTime >= 0.5) pendingSeek = null;
      drawScrub();
      showSkip();
      autoSkipCheck();
    });
    el.querySelector('#tvpskip').addEventListener('click', function () {
      var b = breakAt(video.currentTime);
      if (b) skipBreak(b);
      showSkip();
    });
    video.addEventListener('pause', function () { pausedAt = Date.now(); drawRow(); });
    ['play', 'playing', 'emptied', 'ended', 'volumechange'].forEach(function (n) {
      video.addEventListener(n, drawRow);
    });
    var track = el.querySelector('#tvscrubtrack');
    // Hover shows the preview; a press drags the playhead with it and the
    // release seeks there. A touch that is canceled seeks nowhere.
    track.addEventListener('pointermove', function (e) {
      var f = fractionAt(e);
      if (dragF != null) { dragF = f; drawScrub(); }
      showPreview(f);
    });
    track.addEventListener('pointerleave', function () { if (dragF == null) hidePreview(); });
    track.addEventListener('pointerdown', function (e) {
      if (e.button !== 0) return;
      dragF = fractionAt(e);
      try { track.setPointerCapture(e.pointerId); } catch (x) {}
      showPreview(dragF);
      drawScrub();
    });
    track.addEventListener('pointerup', function (e) {
      if (dragF == null) return;
      var f = fractionAt(e);
      dragF = null;
      hidePreview();
      seekFraction(f);
    });
    track.addEventListener('pointercancel', function () { dragF = null; hidePreview(); drawScrub(); });
    el.querySelector('#tvcplay').addEventListener('click', togglePlay);
    ['#tvcback', '#tvmback'].forEach(function (q) {
      el.querySelector(q).addEventListener('click', function () { skipBy(-5); });
    });
    ['#tvcfwd', '#tvmfwd'].forEach(function (q) {
      el.querySelector(q).addEventListener('click', function () { skipBy(10); });
    });
    el.querySelector('#tvmplay').addEventListener('click', togglePlay);
    el.querySelector('#tvxplay').addEventListener('click', togglePlay);
    el.querySelector('#tvpmini').addEventListener('click', function () { setMini(true); });
    el.querySelector('#tvxexpand').addEventListener('click', function () { setMini(false); });
    el.querySelector('#tvxclose').addEventListener('click', close);
    // Any movement or key brings the bars back; idle hides them again.
    el.addEventListener('pointermove', function (e) {
      if (e.target.closest && e.target.closest('#tvpic')) midOn = true;
      poke();
    });
    el.addEventListener('pointerdown', poke);
    video.addEventListener('play', poke);
    video.addEventListener('pause', poke);
    el.querySelector('#tvcmute').addEventListener('click', toggleMute);
    el.querySelector('#tvcvol').addEventListener('input', function () {
      video.volume = Number(this.value);
      if (video.volume > 0) lastVolume = video.volume;
      video.muted = video.volume === 0;
    });
    el.querySelector('#tvcfull').addEventListener('click', toggleFull);
    document.addEventListener('fullscreenchange', drawRow);
    // Safari before 16.4 says it only with its prefix.
    document.addEventListener('webkitfullscreenchange', drawRow);
    // A click anywhere but a menu and its button closes that menu.
    document.addEventListener('click', function (e) {
      if (!el || el.hidden) return;
      if (!(e.target.closest && e.target.closest('#tvcaudiobox'))) closeAudioMenu(false);
      if (!(e.target.closest && e.target.closest('#tvccbox'))) closeCcMenu(false);
    });
    el.querySelector('#tvcaudio').addEventListener('click', function () {
      var menu = el.querySelector('#tvcmenu');
      if (menu.hidden) { closeCcMenu(false); openAudioMenu(); } else closeAudioMenu(false);
    });
    el.querySelector('#tvcmenu').addEventListener('click', function (e) {
      var b = e.target.closest && e.target.closest('button[data-i]');
      if (!b) return;
      setAudio(Number(b.getAttribute('data-i')));
      closeAudioMenu(true);
    });
    video.addEventListener('play', function () {
      var wasPaused = pausedAt !== null;
      pausedAt = null;
      if (now && now.end_note && msg && msg.textContent === now.end_note) say('');
      if (pendingSwitch) {
        var sw = pendingSwitch;
        pendingSwitch = null;
        applySwitch(sw);
      } else if (wasPaused && now && now.recorded_by === 'plex' && !playingCut && now.kind !== 'live') {
        report();
      }
    });
    video.addEventListener('ended', function () {
      if (now && now.end_note) say(now.end_note);
    });
    video.addEventListener('error', function () {
      if (!now || hls || !video.getAttribute('src')) return;
      if (now.recorded_by === 'plex' && !playingCut) {
        recoverFrom404(true, 'playback error');
        return;
      }
      failed();
    });
  }

  function breakAt(t) {
    for (var i = 0; i < breaks.length; i++) {
      // Not in the last second of a break: by then the press would come late.
      if (t >= breaks[i].start && t < breaks[i].end - 1) return breaks[i];
    }
    return null;
  }
  function skipBreak(b) {
    holdSeek(b.end);
    skipSeekPending = true;
    lastSkipAt = Date.now();
    lastSkipTarget = b.end;
    postPosition(b.end, 'skip');
  }
  // With the server's go-ahead, a break is skipped as playback enters it. A
  // break skipped is left alone for 30 s, in case the viewer seeks back.
  function autoSkipCheck() {
    if (!autoSkip || !now || video.seeking) return;
    var b = breakAt(video.currentTime);
    if (!b) return;
    var key = b.start + '-' + b.end, at = autoSkipped[key];
    if (at && Date.now() - at < 30000) return;
    autoSkipped[key] = Date.now();
    skipBreak(b);
    say('Skipped an ad break');
    clearTimeout(skipMsgTimer);
    skipMsgTimer = setTimeout(function () {
      if (msg && msg.textContent === 'Skipped an ad break') say('');
    }, 3000);
    showSkip();
  }
  function showSkip() { el.querySelector('#tvpskip').hidden = !breakAt(video.currentTime); }

  // Where the ads are. Asked again while the recording or the channel is
  // still coming in, and until a finished one has its final breaks, because
  // breaks are added as they are found.
  function loadBreaks() {
    clearTimeout(breaksTimer); breaksTimer = null;
    if (!now || !now.id) return;
    var asked = now;
    fetch('/api/tv/recordings/' + asked.id + '/breaks').then(CE.readJson).then(function (d) {
      if (now !== asked || !d.ok) return;
      breaks = d.breaks || [];
      autoSkip = d.auto === true;
      showSkip();
      autoSkipCheck();
      if (d.growing || !d.final) breaksTimer = setTimeout(loadBreaks, d.growing ? 30000 : 60000);
    }).catch(function () {});
  }

  // The guide over live TV: the guide page itself, in a frame over the lower
  // part of the picture. The channel plays on above and behind it. Made again
  // after a few minutes, so its "now" is not left behind.
  // Still on the air: live TV, or a recording still being made (watching a
  // channel that is recording plays that recording). The guide opens over either.
  function onAir() { return !!now && (now.kind === 'live' || !now.complete); }

  function openGuide() {
    if (!onAir()) return;
    var frame = guideBox.querySelector('iframe');
    if (!frame || Date.now() - guideLoadedAt > 5 * 60000) {
      guideBox.innerHTML = '<iframe title="Guide" src="/guide?overlay=1"></iframe>';
      frame = guideBox.querySelector('iframe');
      guideLoadedAt = Date.now();
    }
    guideBox.hidden = false;
    el.querySelector('#tvpguide').setAttribute('aria-expanded', 'true');
    frame.focus();
  }
  function closeGuide() {
    if (!guideBox || guideBox.hidden) return;
    guideBox.hidden = true;
    el.querySelector('#tvpguide').setAttribute('aria-expanded', 'false');
    video.focus();
  }

  function say(text) { msg.hidden = !text; msg.textContent = text || ''; }

  function hideBanner() {
    clearTimeout(bannerTimer); bannerTimer = null;
    clearTimeout(bannerFadeTimer); bannerFadeTimer = null;
    if (!banner) return;
    banner.classList.remove('fading');
    banner.hidden = true;
    banner.textContent = '';
  }

  function showBanner(text) {
    if (!banner) return;
    clearTimeout(bannerTimer); bannerTimer = null;
    clearTimeout(bannerFadeTimer); bannerFadeTimer = null;
    if (!text) { hideBanner(); return; }
    banner.classList.remove('fading');
    banner.textContent = text;
    banner.hidden = false;
    bannerTimer = setTimeout(function () {
      banner.classList.add('fading');
      bannerFadeTimer = setTimeout(hideBanner, 500);
    }, 6000);
  }

  function sameOriginHttps(url) {
    if (!url || typeof url !== 'string') return url;
    if (window.location && window.location.protocol === 'https:') {
      var prefix = 'http://' + window.location.host + '/';
      if (url.indexOf(prefix) === 0) {
        return 'https://' + window.location.host + '/' + url.slice(prefix.length);
      }
    }
    return url;
  }

  function withEpoch(url, epoch) {
    if (!url || epoch == null) return url;
    try {
      var u = new URL(url, window.location.href);
      u.searchParams.set('e', String(epoch));
      return u.toString();
    } catch (e) {
      var clean = url.replace(/([?&])e=[^&]*(&|$)/, '$1').replace(/[?&]$/, '');
      return clean + (clean.indexOf('?') === -1 ? '?' : '&') + 'e=' + encodeURIComponent(epoch);
    }
  }

  function isLoadError(data) {
    if (!data || !window.Hls) return false;
    var d = data.details;
    return d === Hls.ErrorDetails.MANIFEST_LOAD_ERROR ||
           d === Hls.ErrorDetails.LEVEL_LOAD_ERROR ||
           d === Hls.ErrorDetails.FRAG_LOAD_ERROR;
  }

  function isLoad404(data) {
    return isLoadError(data) && !!(data.response && data.response.code === 404);
  }

  function currentPrefs() {
    var ccBox = el && el.querySelector('#tvccbox');
    var cc = ccBox && !ccBox.hidden ? captionsShown() : wantedCc;
    var hlsAudio = -1, hlsAudioLang = null, hlsAudioName = null;
    if (hls && hls.audioTracks && hls.audioTrack >= 0 && hls.audioTracks[hls.audioTrack]) {
      hlsAudio = hls.audioTrack;
      hlsAudioLang = hls.audioTracks[hlsAudio].lang || null;
      hlsAudioName = hls.audioTracks[hlsAudio].name || null;
    }
    var nativeAudio = -1, nativeAudioLang = null, nativeAudioLabel = null;
    if (video && video.audioTracks) {
      for (var i = 0; i < video.audioTracks.length; i++) {
        if (video.audioTracks[i].enabled) {
          nativeAudio = i;
          nativeAudioLang = video.audioTracks[i].language || null;
          nativeAudioLabel = video.audioTracks[i].label || null;
          break;
        }
      }
    }
    wantedCc = cc;
    return {
      cc: cc,
      hlsAudio: hlsAudio,
      hlsAudioLang: hlsAudioLang,
      hlsAudioName: hlsAudioName,
      hlsSub: hls ? hls.subtitleTrack : -1,
      nativeAudio: nativeAudio,
      nativeAudioLang: nativeAudioLang,
      nativeAudioLabel: nativeAudioLabel
    };
  }

  function loadStream(src, from, prefs) {
    src = sameOriginHttps(src);
    pendingSeek = from > 0 ? from : null;
    if (hls) { hls.destroy(); hls = null; }
    if (video.getAttribute('src')) {
      video.pause();
      video.removeAttribute('src');
      video.load();
    }
    if (window.Hls && Hls.isSupported()) {
      hls = new Hls({startPosition: from, liveDurationInfinity: false});
      if (prefs) {
        var restoreAudio = function () {
          if (!hls || !hls.audioTracks || !hls.audioTracks.length || prefs.hlsAudio < 0) return;
          var match = -1;
          for (var i = 0; i < hls.audioTracks.length; i++) {
            var tr = hls.audioTracks[i];
            if ((prefs.hlsAudioLang && tr.lang === prefs.hlsAudioLang &&
                 (!prefs.hlsAudioName || tr.name === prefs.hlsAudioName)) ||
                (!prefs.hlsAudioLang && prefs.hlsAudioName && tr.name === prefs.hlsAudioName)) {
              match = i; break;
            }
          }
          if (match < 0 && prefs.hlsAudio < hls.audioTracks.length) match = prefs.hlsAudio;
          if (match >= 0) hls.audioTrack = match;
        };
        hls.on(Hls.Events.AUDIO_TRACKS_UPDATED, restoreAudio);
        hls.on(Hls.Events.MANIFEST_PARSED, function () {
          restoreAudio();
          if (prefs.hlsSub >= 0 && hls.subtitleTracks && prefs.hlsSub < hls.subtitleTracks.length) {
            hls.subtitleTrack = prefs.hlsSub;
          }
        });
      }
      hls.on(Hls.Events.AUDIO_TRACKS_UPDATED, drawAudio);
      hls.on(Hls.Events.AUDIO_TRACK_SWITCHED, drawAudio);
      hls.on(Hls.Events.ERROR, function (e, data) {
        if (now && now.recorded_by === 'plex' && !playingCut &&
            (isLoad404(data) || (data.fatal && isLoadError(data)))) {
          if (recoverFrom404(data.fatal, data.details)) return;
        }
        if (data.fatal) failed();
      });
      hls.loadSource(src);            // hls.js is told where to start above
      hls.attachMedia(video);
    } else if (video.canPlayType('application/vnd.apple.mpegurl')) {
      // Safari plays it itself, and like the Apple TV it opens a growing
      // playlist at its live end unless the playlist says otherwise.
      var q = src.indexOf('?') === -1 ? '?' : '&';
      video.src = src + (from === 0 ? q + 'start=0' : '');
      video.addEventListener('loadedmetadata', function once() {
        video.removeEventListener('loadedmetadata', once);
        if (from > 0) video.currentTime = from;
        drawAudio();
        if (prefs && prefs.nativeAudio >= 0 && video.audioTracks && video.audioTracks.length) {
          var idx = -1;
          for (var i = 0; i < video.audioTracks.length; i++) {
            var t = video.audioTracks[i];
            if ((prefs.nativeAudioLang && t.language === prefs.nativeAudioLang) ||
                (prefs.nativeAudioLabel && t.label === prefs.nativeAudioLabel)) {
              idx = i; break;
            }
          }
          if (idx < 0 && prefs.nativeAudio < video.audioTracks.length) idx = prefs.nativeAudio;
          if (idx >= 0) {
            for (var j = 0; j < video.audioTracks.length; j++) {
              video.audioTracks[j].enabled = (j === idx);
            }
          }
        }
      });
    } else {
      say('This browser cannot play the video. Use Safari, Chrome, Edge or Firefox.');
      return false;
    }
    video.play().catch(function () {});
    if (prefs && captionTracks().length) showCaptions(prefs.cc);
    return true;
  }

  function applySwitch(sw) {
    if (!now || !sw) return;
    var nextEp = Number(sw.epoch);
    if (nextEp <= Number(now.epoch || 0)) {
      if (sw.banner && bannerShownEpoch !== nextEp) {
        bannerShownEpoch = nextEp;
        showBanner(sw.banner);
      }
      return;
    }
    var prefs = currentPrefs();
    now.epoch = nextEp;
    now.playlist = sameOriginHttps(withEpoch(now.playlist, nextEp));
    now.complete = true;
    el.querySelector('#tvplive').hidden = true;
    el.querySelector('#tvpguide').hidden = !onAir();
    say('');
    loadStream(now.playlist, sw.position || 0, prefs);
    loadBreaks();
    bannerShownEpoch = nextEp;
    showBanner(sw.banner);
  }

  function recoverFrom404(fatal, details) {
    if (!now || now.recorded_by !== 'plex' || playingCut || !now.id) return false;
    var asked = now;
    var ep = Number(now.epoch || 0);
    if (recoveredEpoch === ep) return false;
    recoveredEpoch = ep;
    fetch('/api/tv/recordings/' + asked.id).then(CE.readJson).then(function (d) {
      if (now !== asked || Number(now.epoch || 0) !== ep) return;
      if (!d || !d.ok || !d.recording) {
        if (fatal) gone(d && d.error);
        return;
      }
      var rec = d.recording;
      var nextEp = Number(rec.epoch || 0);
      if (nextEp > ep || (rec.playlist && rec.playlist !== now.playlist)) {
        pendingSwitch = null;
        var prefs = currentPrefs();
        now.epoch = nextEp;
        now.playlist = sameOriginHttps(rec.playlist);
        now.complete = rec.complete;
        now.end_note = rec.end_note;
        el.querySelector('#tvplive').hidden = !!now.complete;
        el.querySelector('#tvpguide').hidden = !onAir();
        say('');
        loadStream(now.playlist, rec.position || 0, prefs);
        loadBreaks();
      } else if (fatal) {
        failed();
      }
    }).catch(function () {
      if (now === asked && fatal) failed();
    });
    return true;
  }

  // The stream failed here. The picture stays black with a note, and the
  // stream is loaded again after 2, 4, 8, 15, then every 30 seconds, for as
  // long as the player is open.
  function failed() {
    if (!now) return;
    failedHere = true;
    say(onAir() ? (sourceNote || LIVE_NOTE) : REC_NOTE);
    el.querySelector('#tvpretry').hidden = false;
    clearTimeout(retryTimer);
    var wait = RETRY_SECONDS[Math.min(retryStep, RETRY_SECONDS.length - 1)];
    retryStep++;
    retryTimer = setTimeout(reloadNow, wait * 1000);
  }

  function reloadNow() {
    clearTimeout(retryTimer); retryTimer = null;
    if (!now) return;
    var asked = now;
    // First ask whether it is still there: a session the server ended or a
    // recording someone deleted says why and stops, it is never retried.
    // A server that does not answer is retried, it may be coming back.
    // A live session asks its keepalive, which says why the server ended it.
    var check = asked.kind === 'live'
      ? fetch('/api/tv/live/' + asked.id + '/keepalive',
              {method: 'POST', body: new URLSearchParams({paused: '0'})})
      : fetch('/api/tv/recordings/' + asked.id);
    check.then(CE.readJson).then(function (d) {
      if (now !== asked) return;
      if (!d || !d.ok) { gone(d && d.error); return; }
      if (d.recording && d.recording.state === 'failed') { gone(d.recording.error); return; }
      load();
    }).catch(function () { if (now === asked) load(); });

    function load() {
      // Live picks up at the live end; a recording where it was.
      var at = liveTune ? -1 : (video.currentTime || pendingSeek || now.position || 0);
      var src = sameOriginHttps(playingCut ? now.cut_playlist : now.playlist);
      if (loadStream(src, at, currentPrefs()) && failedHere) {
        // Still failed until it plays: the next failure waits a little longer.
        retryTimer = setTimeout(function () { if (failedHere) failed(); }, 20000);
      }
    }
  }

  // The server ended it or it is gone: its words, and no more tries.
  function gone(text) {
    failedHere = false; retryStep = 0; sourceNote = null;
    clearTimeout(retryTimer); retryTimer = null;
    el.querySelector('#tvpretry').hidden = true;
    say(text || 'This video is no longer available.');
  }

  function recovered() {
    failedHere = false; retryStep = 0;
    clearTimeout(retryTimer); retryTimer = null;
    el.querySelector('#tvpretry').hidden = true;
    say(sourceNote || '');
  }

  // What the server says about the channel's source, from every poll.
  function noteSource(d) {
    if (!d || !d.ok || !now) return;
    var was = sourceNote;
    sourceNote = d.source_wait > 0 ? (d.source_note || LIVE_NOTE) : null;
    if (sourceNote) {
      say(sourceNote);
    } else if (was) {
      if (failedHere) reloadNow();          // back: no need to wait for the next try
      else say('');
    }
  }

  // The channel, its logo and the program on screen. A live channel moves on
  // to the next program while it plays, so this is asked again now and then.
  function header(channel, title) {
    var logo = el.querySelector('#tvplogo');
    logo.hidden = !channel || !channel.logo;
    if (channel && channel.logo) logo.src = sameOriginHttps(channel.logo);
    el.querySelector('#tvpnum').textContent = channel ? channel.number : '';
    el.querySelector('#tvpt').textContent = title || '';
    el.querySelector('#tvxtitle').textContent = title || '';
  }

  function whatIsOn() {
    if (!now || !now.id) return;
    var asked = now.id, mine = ++nowAsked;
    scrubAsked = Date.now();
    fetch('/api/tv/recordings/' + asked + '/now?seconds=' + (video.currentTime || 0) + (liveTune ? '&live=1' : ''))
      .then(CE.readJson).then(function (d) {
        if (!d.ok || !now || now.id !== asked || mine < nowApplied) return;
        nowApplied = mine;
        noteSource(d);
        // A recording's bar is its own length, never a program window.
        scrub = liveTune ? d.scrub || null : null;
        drawScrub();
        onNow = d.program;
        header(onNow.channel, onNow.title);
        el.querySelector('#tvps').textContent = onNow.subtitle || '';
        el.querySelector('#tvpdesc').textContent =
          onNow.summary || 'The guide has no description for this program.';
      }).catch(function () {});
  }

  // The one control row of live TV: the program's own window, the playhead
  // where the player is in it, and blue only where the live copy holds the
  // picture. It replaces the browser's own bar, which cannot show a program.
  function clock(epoch) {
    return new Date(epoch * 1000).toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
  }
  function elapsed(s) {
    s = Math.max(0, Math.round(s));
    return Math.floor(s / 60) + ':' + ('0' + (s % 60)).slice(-2);
  }
  // Player time to program time, by the unbroken run it falls in (a hole
  // the tuner left is not in player time, so one offset is not enough).
  function programPosition(t) {
    if (t == null) t = video.currentTime || 0;
    if (!scrub) return t;
    var pc = scrub.player_captured || [], best = -1, dist = Infinity;
    for (var i = 0; i < pc.length; i++) {
      var d = t < pc[i][0] ? pc[i][0] - t : t > pc[i][1] ? t - pc[i][1] : 0;
      if (d < dist) { dist = d; best = i; }
    }
    if (best < 0) return t + scrub.player_offset;
    return scrub.captured[best][0] + (t - pc[best][0]);
  }
  // With no scrub in the answer the bar spans what the player can seek to.
  function seekSpan() {
    var n = video.seekable.length;
    var a = n ? video.seekable.start(0) : 0, b = n ? video.seekable.end(n - 1) : 0;
    return isFinite(a) && isFinite(b) ? [a, b] : [0, 0];
  }
  // The video's time as the bar draws it: the place a seek was sent to
  // until the video is there (or 8 s have passed), so the playhead never
  // flashes back to where it was.
  function shownTime() {
    if (seekTo != null) {
      if ((!video.seeking && Math.abs((video.currentTime || 0) - seekTo) < 1.5) ||
          Date.now() - seekSince > 8000) seekTo = null;
      else return seekTo;
    }
    return video.currentTime || 0;
  }
  function holdSeek(t) {
    pendingSeek = null;
    skipSeekPending = false;
    seekTo = t; seekSince = Date.now();
    video.currentTime = t;
    drawScrub();
  }
  // h:mm:ss, the length of a recording and a place in it.
  function stamp(s) {
    s = Math.max(0, Math.round(s));
    var h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60);
    return (h ? h + ':' + ('0' + m).slice(-2) : m) + ':' + ('0' + (s % 60)).slice(-2);
  }
  // What the bar spans now, in its own units: program seconds on live TV
  // with a window, else the video's seekable time.
  function barSpan() {
    if (scrub && scrub.duration > 0) return [0, scrub.duration];
    return seekSpan();
  }
  function drawScrub() {
    var bar = el.querySelector('#tvscrub');
    bar.hidden = !ownRow;
    if (!ownRow) return;
    var track = el.querySelector('#tvscrubtrack');
    var min = 0, max, pos, held, left = '', right = '', text;
    if (scrub && scrub.duration > 0) {
      pos = programPosition(shownTime());
      // Past the program's end the next one is asked for, once.
      if ((pos > scrub.duration + 2 || pos < -2) && Date.now() - scrubAsked > 3000) whatIsOn();
      max = scrub.duration;
      held = scrub.captured;
      left = scrub.fallback ? elapsed(0) : clock(scrub.begins_at);
      right = scrub.fallback ? elapsed(scrub.duration) : clock(scrub.ends_at);
      var got = 0;
      scrub.captured.forEach(function (r) { got += r[1] - r[0]; });
      var mins = Math.floor(got / 60);
      var said = mins < 1 ? 'under a minute recorded'
        : mins + (mins === 1 ? ' minute' : ' minutes') + ' recorded';
      text = (scrub.fallback ? elapsed(pos) + ' on the channel' : clock(scrub.begins_at + pos)) +
        ', ' + said;
    } else {
      var sp = seekSpan();
      min = sp[0]; max = sp[1]; pos = shownTime();
      held = max > min ? [[min, max]] : [];
      text = elapsed(pos);
      if (!liveTune) {
        // A recording: its length, and what has been watched filled.
        left = stamp(0); right = stamp(max);
        held = max > 0 ? [[0, Math.min(max, pos)]] : [];
        text = stamp(pos) + ' of ' + stamp(max);
      }
    }
    // Being dragged: the playhead follows the pointer.
    if (dragF != null) pos = min + (max - min) * dragF;
    var span = Math.max(1, max - min);
    var pct = function (x) { return Math.max(0, Math.min(100, 100 * (x - min) / span)); };
    var html = '';
    held.forEach(function (r) {
      html += '<i class="tvscrubheld" style="left:' + pct(r[0]) + '%;width:' +
              Math.max(0.3, pct(r[1]) - pct(r[0])) + '%"></i>';
    });
    html += '<b class="tvscrubhead" style="left:' + pct(pos) + '%"></b>';
    track.innerHTML = html;
    track.setAttribute('aria-valuemin', String(Math.round(min)));
    track.setAttribute('aria-valuemax', String(Math.round(max)));
    track.setAttribute('aria-valuenow', String(Math.round(Math.max(min, Math.min(max, pos)))));
    track.setAttribute('aria-valuetext', text);
    bar.setAttribute('data-fallback', scrub && scrub.fallback ? '1' : '0');
    el.querySelector('#tvscrubl').textContent = left;
    el.querySelector('#tvscrubr').textContent = right;
  }
  // The buttons of the row follow the video: play or pause, mute, full screen.
  function drawRow() {
    if (!el || !ownRow) return;
    var play = el.querySelector('#tvcplay');
    var label = video.paused ? 'Play' : 'Pause';
    var big = video.paused ? ICON.play : ICON.pause;
    [['#tvmplay', ' (Space)'], ['#tvxplay', '']].forEach(function (q) {
      var b = el.querySelector(q[0]);
      if (b.getAttribute('data-l') !== label) {
        b.innerHTML = big; b.setAttribute('data-l', label); b.title = label + q[1];
        if (q[0] === '#tvxplay') b.setAttribute('aria-label', label);
      }
    });
    // Icons are swapped only on a change, so a hover never flickers.
    if (play.getAttribute('aria-label') !== label || !play.firstChild) {
      play.innerHTML = video.paused ? ICON.play : ICON.pause;
      play.setAttribute('aria-label', label);
      play.title = label + ' (Space)';
    }
    var mute = el.querySelector('#tvcmute');
    var silent = video.muted || video.volume === 0;
    if (mute.getAttribute('data-silent') !== String(silent)) {
      mute.innerHTML = silent ? ICON.muted : ICON.sound;
      mute.setAttribute('data-silent', String(silent));
      mute.title = (silent ? 'Unmute' : 'Mute') + ' (M)';
    }
    mute.setAttribute('aria-pressed', video.muted ? 'true' : 'false');
    var vol = el.querySelector('#tvcvol');
    vol.value = video.muted ? 0 : video.volume;
    var full = el.querySelector('#tvcfull');
    var isFull = fullElement() === el;
    if (full.getAttribute('aria-pressed') !== String(isFull)) {
      full.innerHTML = isFull ? ICON.unfull : ICON.full;
      full.title = (isFull ? 'Leave full screen' : 'Full screen') + ' (F)';
    }
    full.setAttribute('aria-pressed', isFull ? 'true' : 'false');
  }
  // Unmuting from a volume dragged to 0 would still be silent, so it restores one.
  function toggleMute() {
    if (video.muted || video.volume === 0) {
      video.muted = false;
      if (video.volume === 0) video.volume = lastVolume;
    } else {
      video.muted = true;
    }
  }
  // One step back or forward, kept inside what can be seeked.
  function skipBy(step) {
    if (scrub && scrub.duration > 0) seekRow(programPosition() + step);
    else seekRow((video.currentTime || 0) + step);
  }

  // Hide the bars after a quiet spell, so the picture fills the player. They
  // stay while the pointer is on one, a menu is open, or the video is paused.
  function idleMs() { return window.CE_IDLE_MS > 0 ? window.CE_IDLE_MS : 3000; }
  function poke() {
    if (!el) return;
    if (idle) { idle = false; el.classList.remove('idle'); }
    el.classList.toggle('mid', midOn && ownRow);
    clearTimeout(idleTimer);
    idleTimer = setTimeout(tryIdle, idleMs());
  }
  function tryIdle() {
    if (!el || el.hidden) return;
    var busy = !ownRow || mini || video.paused ||
      !el.querySelector('#tvcmenu').hidden || !el.querySelector('#tvccmenu').hidden || !guideBox.hidden ||
      !el.querySelector('#tvpabout').hidden ||
      el.querySelector('.tvpbar:hover, #tvscrub:hover, .tvpmid button:hover, .tvpminibar:hover');
    if (busy) { idleTimer = setTimeout(tryIdle, idleMs()); return; }
    idle = true; midOn = false;
    el.classList.add('idle');
    el.classList.remove('mid');
  }
  function setMini(on) {
    if (!el || mini === on) return;
    mini = on;
    if (on) leaveFull();
    idle = false;
    el.classList.remove('idle');
    el.classList.toggle('mini', on);
    if (on) { el.classList.remove('mid'); closeGuide(); closeAudioMenu(false); closeCcMenu(false); }
    else poke();
    drawRow();
  }
  function togglePlay() {
    if (video.paused) video.play().catch(function () {}); else video.pause();
  }
  function fullElement() { return document.fullscreenElement || document.webkitFullscreenElement || null; }
  // The whole player goes full screen: the header (From the start, Live,
  // Guide) and the row stay with the picture and can be clicked.
  function toggleFull() {
    if (fullElement()) {
      if (document.exitFullscreen) document.exitFullscreen().catch(function () {});
      else if (document.webkitExitFullscreen) document.webkitExitFullscreen();
    } else if (el.requestFullscreen) {
      el.requestFullscreen().catch(function () {});
    } else if (el.webkitRequestFullscreen) {
      el.webkitRequestFullscreen();
    } else if (video.webkitEnterFullscreen) {
      // iPhone Safari has no element fullscreen; the video alone goes (the row stays behind).
      video.webkitEnterFullscreen();
    }
  }
  function leaveFull() {
    if (document.fullscreenElement && document.exitFullscreen) {
      document.exitFullscreen().catch(function () {});
    } else if (document.webkitFullscreenElement && document.webkitExitFullscreen) {
      document.webkitExitFullscreen();
    }
  }
  // Captions live in the header on a recording and in the row on live TV.
  function placeCc(inRow) {
    var cc = el.querySelector('#tvccbox');
    var home = inRow ? el.querySelector('#tvcslot') : el.querySelector('.tvpbar');
    if (cc.parentNode === home) return;
    if (inRow) home.appendChild(cc);
    else home.insertBefore(cc, el.querySelector('#tvpguide'));
  }
  // The audio tracks the player lists, from hls.js or from the browser itself.
  function audioList() {
    if (hls && hls.audioTracks && hls.audioTracks.length) {
      return {tracks: hls.audioTracks.map(function (t, i) { return {name: t.name || t.lang || 'Track ' + (i + 1)}; }),
              on: hls.audioTrack};
    }
    var out = [], on = -1;
    if (video && video.audioTracks) {
      for (var i = 0; i < video.audioTracks.length; i++) {
        var t = video.audioTracks[i];
        out.push({name: t.label || t.language || 'Track ' + (i + 1)});
        if (t.enabled) on = i;
      }
    }
    return {tracks: out, on: on};
  }
  function drawAudio() {
    if (!el) return;
    var box = el.querySelector('#tvcaudiobox');
    var a = audioList();
    box.hidden = !ownRow || a.tracks.length < 2;
    if (box.hidden) { closeAudioMenu(false); return; }
    var html = '';
    a.tracks.forEach(function (t, i) {
      html += '<button type="button" role="menuitemradio" data-i="' + i + '" aria-checked="' +
        (i === a.on ? 'true' : 'false') + '"></button>';
    });
    var menu = el.querySelector('#tvcmenu');
    menu.innerHTML = html;
    a.tracks.forEach(function (t, i) { menu.children[i].textContent = t.name; });
  }
  function setAudio(i) {
    if (hls && hls.audioTracks && hls.audioTracks.length) {
      hls.audioTrack = i;
    } else if (video.audioTracks) {
      for (var j = 0; j < video.audioTracks.length; j++) video.audioTracks[j].enabled = j === i;
    }
    drawAudio();
  }
  function openAudioMenu() {
    var menu = el.querySelector('#tvcmenu');
    menu.hidden = false;
    el.querySelector('#tvcaudio').setAttribute('aria-expanded', 'true');
    var on = menu.querySelector('[aria-checked="true"]') || menu.querySelector('button');
    if (on) on.focus();
  }
  function closeAudioMenu(refocus) {
    if (!el) return;
    var menu = el.querySelector('#tvcmenu');
    if (menu.hidden) return;
    menu.hidden = true;
    el.querySelector('#tvcaudio').setAttribute('aria-expanded', 'false');
    if (refocus) el.querySelector('#tvcaudio').focus();
  }
  // Only what the copy holds can be played: a place outside it goes to the
  // nearest captured edge.
  // The video's time for a program second: the nearest held place.
  function playerTimeFor(p) {
    if (!scrub || !scrub.captured.length) return null;
    var best = null, dist = Infinity, pc = scrub.player_captured || [];
    scrub.captured.forEach(function (r, i) {
      var d = p < r[0] ? r[0] - p : p > r[1] ? p - r[1] : 0;
      if (d < dist) {
        dist = d;
        var at = Math.max(r[0], Math.min(r[1], p));
        best = pc[i] ? pc[i][0] + (at - r[0]) : at - scrub.player_offset;
      }
    });
    return Math.max(0, best);
  }
  function seekProgram(p) {
    var t = playerTimeFor(p);
    if (t != null) holdSeek(t);
  }
  function seekRow(p) {
    if (scrub && scrub.duration > 0) { seekProgram(p); return; }
    var sp = seekSpan();
    holdSeek(Math.max(sp[0], Math.min(sp[1], p)));
  }
  function fractionAt(e) {
    var box = el.querySelector('#tvscrubtrack').getBoundingClientRect();
    return box.width ? Math.max(0, Math.min(1, (e.clientX - box.left) / box.width)) : 0;
  }
  function seekFraction(f) {
    var sp = barSpan();
    seekRow(sp[0] + (sp[1] - sp[0]) * f);
  }

  // ---------- the preview over the bar ----------

  // Asked when a video opens and again while the recording grows.
  function loadPreviews() {
    if (!now || !now.id || playingCut) return;
    var asked = now;
    previewsAt = Date.now();
    fetch('/api/tv/recordings/' + asked.id + '/previews').then(CE.readJson).then(function (d) {
      if (now !== asked || !d || !d.ok) return;
      previews = d;
      // A drag or hover waiting on a newer list draws again with it.
      if (dragF != null) showPreview(dragF);
    }).catch(function () {});
  }
  function pictureUrl(n) {
    return previews && n >= 0 && n < previews.count ? previews.url.replace('{n}', String(n)) : null;
  }
  // The pictures either side are fetched ahead, so a drag along the bar
  // finds them already here.
  var fetched = {};
  function prefetch(n) {
    for (var i = n - 3; i <= n + 3; i++) {
      var u = pictureUrl(i);
      if (u && !fetched[u]) { fetched[u] = 1; new Image().src = u; }
    }
  }
  function showPreview(f) {
    var box = el.querySelector('#tvprev');
    var sp = barSpan();
    if (!(sp[1] > sp[0])) { hidePreview(); return; }
    var x = sp[0] + (sp[1] - sp[0]) * f, t, said;
    if (scrub && scrub.duration > 0) {
      t = playerTimeFor(x);
      said = scrub.fallback ? elapsed(x) : clock(scrub.begins_at + x);
    } else {
      t = x;
      said = liveTune ? elapsed(x) : stamp(x);
    }
    if (previews && !previews.done && Date.now() - previewsAt > 20000) loadPreviews();
    var n = t == null || !previews ? -1 : Math.round(t / previews.every);
    // Past the end of the list: it may have grown since it was read.
    if (previews && !previews.done && n >= previews.count && Date.now() - previewsAt > 3000) loadPreviews();
    var url = pictureUrl(n), img = el.querySelector('#tvprevimg');
    if (url) {
      if (img.getAttribute('src') !== url) {
        img.onerror = function () { img.hidden = true; };
        img.onload = function () { img.hidden = false; };
        img.setAttribute('src', url);
      }
      // A picture already in hand shows at once; one on its way keeps the
      // last one up rather than a blank.
      if (img.complete && img.naturalWidth) img.hidden = false;
      prefetch(n);
    } else {
      img.hidden = true;
      img.removeAttribute('src');
    }
    el.querySelector('#tvprevt').textContent = said;
    box.setAttribute('data-t', String(Math.round(t == null ? x : t)));
    box.hidden = false;
    // Centered over the place, kept inside the row.
    var track = el.querySelector('#tvscrubtrack'), wrap = box.parentNode;
    var half = box.offsetWidth / 2, at = track.offsetLeft + track.offsetWidth * f;
    box.style.left = Math.max(half, Math.min(wrap.clientWidth - half, at)) + 'px';
  }
  function hidePreview() {
    var box = el && el.querySelector('#tvprev');
    if (box) box.hidden = true;
  }
  // The keys of the row, while it is the player on screen and no text is
  // being typed. Left and Right on the volume slider stay the slider's own.
  function rowKey(e) {
    var t = e.target || {};
    var field = /^(TEXTAREA|SELECT)$/.test(t.tagName) || t.isContentEditable ||
      (t.tagName === 'INPUT' && t.type !== 'range');
    if (field || (t.tagName === 'INPUT' && /^(Arrow|Home|End| )/.test(e.key))) return;
    var k = e.key.length === 1 ? e.key.toLowerCase() : e.key;
    var step = k === 'ArrowLeft' ? -5 : k === 'ArrowRight' ? 10 : 0;
    if (step) {
      e.preventDefault();
      skipBy(step);
    } else if (k === 'Home') {
      e.preventDefault();
      if (scrub && scrub.captured.length) seekRow(scrub.captured[0][0]);
      else seekRow(seekSpan()[0]);
    } else if (k === 'End') {
      e.preventDefault();
      holdSeek(liveEdge());
    } else if (k === 'k' || (k === ' ' && t.tagName !== 'BUTTON')) {
      e.preventDefault();
      togglePlay();
    } else if (k === 'm') {
      toggleMute();
    } else if (k === 'f') {
      toggleFull();
    } else if (k === 'c') {
      if (!el.querySelector('#tvccbox').hidden) setCaptionsOn(!captionsShown());
    }
  }

  function liveEdge() {
    if (hls && hls.liveSyncPosition) return hls.liveSyncPosition;
    if (video.seekable.length) return Math.max(0, video.seekable.end(video.seekable.length - 1) - 8);
    return 0;
  }

  function postPosition(pos, eventName) {
    if (!now || !now.id || now.kind === 'live' || now.isLive || playingCut) return;
    var asked = now;
    var body = {seconds: pos};
    if (now.epoch != null) body.epoch = now.epoch;
    if (eventName) body.event = eventName;
    fetch('/api/tv/recordings/' + now.id + '/position',
          {method: 'POST', body: new URLSearchParams(body)})
      .then(CE.readJson).then(function (d) {
        if (!d || !d.ok || now !== asked || !d.switch) return;
        if (video.paused) {
          pendingSwitch = d.switch;
        } else {
          pendingSwitch = null;
          applySwitch(d.switch);
        }
      }).catch(function () {});
  }

  function report() {
    if (!now) return;
    // A live session is kept alive; a recording is told where the player is,
    // which is also what holds it back from being moved while it is watched.
    if (now.kind === 'live') {
      // Paused by the person holds the channel for the pause limit; playing
      // and then gone (a crashed tab, a lost connection) frees it in a minute.
      var asked = now;
      fetch('/api/tv/live/' + now.id + '/keepalive',
            {method: 'POST', body: new URLSearchParams({paused: video.paused ? '1' : '0'})})
        .then(CE.readJson).then(function (d) {
          if (now !== asked) return;
          if (d && d.ok === false && d.error) gone(d.error);   // the server ended it
          else noteSource(d);
        })
        .catch(function () {});
    } else if (!playingCut) {
      var pos = pendingSeek != null && (video.currentTime || 0) < 0.5 ? pendingSeek : (video.currentTime || 0);
      postPosition(pos);
    }
  }

  // Bumped by every new wait and by close, so an older wait loop stops.
  var waitToken = 0;
  function wait(title, text) {
    waitToken++;
    build();
    header(null, title);
    el.querySelector('#tvps').textContent = '';
    el.querySelector('#tvpdesc').textContent = '';
    el.querySelector('#tvplive').hidden = true;
    el.querySelector('#tvpstart').hidden = true;
    el.querySelector('#tvpguide').hidden = true;
    el.hidden = false;
    say(text);
  }

  /* `at` is 'start', 'resume', 'live', or 'cut'. */
  function open(r, at) {
    build();
    now = r;
    // A Plex recording in progress has no live copy of ours to scrub.
    liveTune = r.kind === 'live' || (at === 'live' && !r.complete && r.recorded_by !== 'plex');
    scrub = null;
    // Every video gets our row and no native controls: one bar, the same
    // on live TV and on a recording, with the preview over it.
    ownRow = true;
    seekTo = null; dragF = null; previews = null; fetched = {};
    hidePreview();
    video.controls = false;
    el.querySelector('#tvpic').classList.toggle('live', liveTune);
    el.querySelector('#tvpic').classList.add('ownrow');
    placeCc(true);
    drawScrub();
    drawRow();
    poke();
    playingCut = at === 'cut' && !!r.cut_playlist;
    var src = sameOriginHttps(playingCut ? r.cut_playlist : r.playlist);
    header(r.channel, r.title);
    el.querySelector('#tvps').textContent = r.subtitle || '';
    el.querySelector('#tvpdesc').textContent = '';
    el.querySelector('#tvccbox').hidden = true;
    closeCcMenu(false);
    ccCleared = null;
    el.querySelector('#tvplive').hidden = !!r.complete;
    el.querySelector('#tvpstart').hidden = r.kind === 'live';
    el.querySelector('#tvpguide').hidden = !onAir();
    el.hidden = false;
    say('');
    hideBanner();
    pendingSwitch = null;
    recoveredEpoch = -1;
    bannerShownEpoch = -1;
    wantedCc = captionsWanted();
    var from = at === 'resume' ? r.position : at === 'live' ? -1 : 0;
    if (!loadStream(src, from, null)) return;
    drawAudio();
    report();
    whatIsOn();
    if (!playingCut) loadBreaks();
    loadPreviews();
    beat = setInterval(function () {
      report();
      // Live TV paused longer than the limit set on the server plays on from
      // where it stopped. The channel is held only that long.
      if (now && now.kind === 'live' && pausedAt && now.pause_limit &&
          Date.now() - pausedAt >= now.pause_limit * 1000) {
        pausedAt = null;
        video.play().catch(function () {});
      }
      // Once a minute, and every beat on live TV so the blue keeps growing.
      // A recording still being made is asked every beat too, so a stalled
      // source is said at once.
      if (!(beat_n = (beat_n + 1) % 6) || liveTune || onAir()) whatIsOn();
      // New pictures as a recording or a channel grows.
      if (beat_n % 3 === 0 && (!previews || !previews.done)) loadPreviews();
    }, 10000);
  }

  // Ends what is playing: live TV gives its tuner back.
  function stop() {
    if (now && now.kind === 'live') {
      fetch('/api/tv/live/' + now.id + '/stop', {method: 'POST'});
    } else {
      report();
    }
    clearInterval(beat); beat = null;
    clearTimeout(retryTimer); retryTimer = null;
    sourceNote = null; failedHere = false; retryStep = 0;
    el.querySelector('#tvpretry').hidden = true;
    clearTimeout(breaksTimer); breaksTimer = null; breaks = []; autoSkip = false; autoSkipped = {};
    pendingSwitch = null;
    recoveredEpoch = -1;
    bannerShownEpoch = -1;
    pendingSeek = null;
    hideBanner();
    el.querySelector('#tvpskip').hidden = true;
    if (hls) { hls.destroy(); hls = null; }
    video.pause(); video.removeAttribute('src'); video.load();
    now = null; playingCut = false; scrub = null; liveTune = false;
    ownRow = false; seekTo = null; dragF = null; previews = null;
    lastSkipAt = 0; lastSkipTarget = 0; skipSeekPending = false;
    hidePreview();
    video.controls = true;
    el.querySelector('#tvpic').classList.remove('live');
    el.querySelector('#tvpic').classList.remove('ownrow');
    placeCc(false);
    leaveFull();
    closeAudioMenu(false);
    closeCcMenu(false);
    el.querySelector('#tvscrub').hidden = true;
  }

  function close() {
    waitToken++;
    setMini(false);
    clearTimeout(idleTimer); idle = false; midOn = false;
    el.classList.remove('idle', 'mid');
    stop();
    closeGuide();
    el.hidden = true;
    el.querySelector('#tvpabout').hidden = true;
    el.querySelector('#tvpinfo').setAttribute('aria-expanded', 'false');
    now = null; onNow = null;
    if (CE.Player.onClose) CE.Player.onClose();
  }

  // A recording whose copy was tidied away is made again when it is asked
  // for, and a channel takes a few seconds to tune, or longer when the server
  // is set to wait for the whole live buffer. The wait lasts as long as the
  // server reports the session healthy: it ends when the video can play, when
  // the session failed or is gone, or when the player is closed. The count is
  // only a ceiling (10 minutes) for a server that never answers.
  var WAIT_TRIES = 400;
  function whenPlayable(id, at, tries, tok) {
    if (el.hidden || tok !== waitToken) return;     // closed, or a newer wait began
    function again() { setTimeout(function () { whenPlayable(id, at, tries - 1, tok); }, 1500); }
    fetch('/api/tv/recordings/' + id).then(CE.readJson).then(function (d) {
      if (el.hidden || tok !== waitToken) return;
      if (!d.ok) { say(d.error); return; }
      if (d.recording.state === 'failed') {
        say(d.recording.error || 'The video did not start. Try again in a moment.');
        return;
      }
      if (d.recording.playable && d.recording.seconds > 0) { open(d.recording, at); return; }
      if (tries <= 0) { say('The video did not start. Try again in a moment.'); return; }
      again();
    }, function () {
      if (tries <= 0) { say('The video did not start. Try again in a moment.'); return; }
      again();
    });
  }

  /* A fresh name for one live start. randomUUID needs a secure page;
     plain http on the LAN falls back to the same random bytes. */
  function startToken() {
    if (window.crypto && crypto.randomUUID) {
      try { return crypto.randomUUID(); } catch (e) { /* not a secure page */ }
    }
    var b = new Uint8Array(16);
    crypto.getRandomValues(b);
    return Array.prototype.map.call(b, function (x) {
      return (x + 256).toString(16).slice(1);
    }).join('');
  }

  CE.Player = {
    /* Play a recording the page already holds. */
    play: function (r, at) {
      build(); setMini(false);
      if (r.seconds > 0) { open(r, at); return; }
      wait(r.title, 'Getting the video ready...');
      whenPlayable(r.id, at, WAIT_TRIES, waitToken);
    },
    /* Watch a channel live. Live TV already playing gives its tuner back
       first, the way a television changes channel. */
    watch: function (vcn) {
      if (el) setMini(false);
      if (el && !el.hidden && onAir() && now.channel &&
          now.channel.number === vcn) { closeGuide(); return; }
      if (el) { closeGuide(); stop(); }
      wait('Channel ' + vcn, 'Tuning...');
      var tok = waitToken;
      // Names this start, so a close takes back only a session it made,
      // never one another viewer joined.
      var start = new FormData();
      start.append('token', startToken());
      fetch('/api/tv/live/' + encodeURIComponent(vcn), {method: 'POST', body: start})
        .then(CE.readJson).then(function (d) {
          if (tok !== waitToken) {            // another channel or a close came first
            if (d.ok && d.recording) fetch('/api/tv/live/cancel', {method: 'POST', body: start});
            return;
          }
          if (!d.ok) { say(d.error); return; }
          now = d.recording;       // so Close gives the tuner back even now
          whenPlayable(d.recording.id, 'live', WAIT_TRIES, tok);
        });
    },
    isOpen: function () { return !!el && !el.hidden; },
    closeGuide: function () { closeGuide(); },
    onClose: null
  };
})();
