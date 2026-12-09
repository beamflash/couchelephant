/* The player, shared by every page that plays something.

   One video element for the whole page, made the first time it is needed, so
   leaving it always stops the stream and gives the tuner back. Home plays
   recordings and channels, Recordings plays recordings, and the guide tunes a
   channel, all through the three calls at the bottom. */
(function () {
  var el = null, video = null, msg = null, banner = null, hls = null, now = null, beat = null;
  var onNow = null, beat_n = 0, pausedAt = null, scrub = null, scrubAsked = 0, liveTune = false;
  var breaks = [], breaksTimer = null, playingCut = false;
  var guideBox = null, guideLoadedAt = 0;
  var pendingSwitch = null, recoveredEpoch = -1, bannerShownEpoch = -1, pendingSeek = null;
  var bannerTimer = null, bannerFadeTimer = null, wantedCc = false;
  var CC_KEY = 'ce.captions';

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
    var b = el.querySelector('#tvpcc');
    b.setAttribute('aria-pressed', on ? 'true' : 'false');
    b.hidden = !captionTracks().length;
  }

  function build() {
    if (el) return;
    el = document.createElement('div');
    el.className = 'tvplayer';
    el.hidden = true;
    el.innerHTML =
      '<div class="tvpbar">' +
        '<img class="tvplogo" id="tvplogo" alt="" hidden>' +
        '<span class="tvpnum" id="tvpnum"></span>' +
        '<div class="tvptitle"><b id="tvpt"></b></div>' +
        '<button type="button" id="tvpinfo" class="tvpinfo" aria-label="About this program"' +
          ' aria-expanded="false">i</button>' +
        '<button type="button" id="tvpcc" aria-pressed="false" hidden' +
          ' aria-label="Captions">CC</button>' +
        '<button type="button" id="tvpguide" hidden aria-expanded="false"' +
          ' title="The guide over the picture (down arrow)">Guide</button>' +
        '<button type="button" id="tvpstart">From the start</button>' +
        '<button type="button" id="tvplive" class="tvlivebtn">Live</button>' +
        '<button type="button" id="tvpclose" aria-label="Close the player">Close</button>' +
      '</div>' +
      '<div class="tvpabout" id="tvpabout" hidden>' +
        '<div class="tvpsub dim" id="tvps"></div><p id="tvpdesc"></p>' +
      '</div>' +
      '<video id="tvvideo" controls playsinline></video>' +
      '<div class="tvscrub" id="tvscrub" hidden>' +
        '<span class="tvscrubt" id="tvscrubl"></span>' +
        '<div class="tvscrubtrack" id="tvscrubtrack" role="slider" tabindex="0"' +
          ' aria-label="Where you are in this program"></div>' +
        '<span class="tvscrubt" id="tvscrubr"></span>' +
      '</div>' +
      '<div class="tvpmsg" id="tvpmsg" hidden></div>' +
      '<button type="button" class="tvpskip" id="tvpskip" hidden>Skip ad</button>' +
      '<div class="tvpguidebox" id="tvpguidebox" hidden></div>';
    document.body.appendChild(el);
    video = el.querySelector('#tvvideo');
    msg = el.querySelector('#tvpmsg');
    banner = document.getElementById('tvpbanner');
    if (!banner) {
      banner = document.createElement('div');
      banner.className = 'tvpbanner';
      banner.id = 'tvpbanner';
      banner.setAttribute('role', 'status');
      banner.setAttribute('aria-live', 'polite');
      banner.hidden = true;
      el.appendChild(banner);
    }
    el.querySelector('#tvpclose').addEventListener('click', close);
    guideBox = el.querySelector('#tvpguidebox');
    el.querySelector('#tvpguide').addEventListener('click', function () {
      if (guideBox.hidden) openGuide(); else closeGuide();
    });
    el.querySelector('#tvpcc').addEventListener('click', function () {
      var on = this.getAttribute('aria-pressed') !== 'true';
      wantedCc = on;
      keepCaptions(on);
      showCaptions(on);
    });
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
    video.addEventListener('playing', function () { showCaptions(wantedCc); });
    el.querySelector('#tvpstart').addEventListener('click', function () {
      pendingSeek = null;
      video.currentTime = 0; video.play().catch(function () {});
    });
    el.querySelector('#tvplive').addEventListener('click', function () {
      pendingSeek = null;
      video.currentTime = liveEdge(); video.play().catch(function () {});
    });
    document.addEventListener('keydown', function (e) {
      if (el.hidden) return;
      var typing = e.target && /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName);
      if (e.key === 'Escape') {
        if (!guideBox.hidden) closeGuide(); else close();
      } else if (e.key === 'ArrowDown' && !typing && onAir() && guideBox.hidden) {
        // Down opens the guide over live TV, as on the television.
        e.preventDefault();
        openGuide();
      } else if (e.key === 'ArrowUp' && !typing && !guideBox.hidden) {
        e.preventDefault();
        closeGuide();
      }
    });
    window.addEventListener('pagehide', function () {
      // Leaving the page closes the player: live TV gives its tuner back now.
      if (now && now.kind === 'live') navigator.sendBeacon('/api/tv/live/' + now.id + '/stop');
      else report();
    });
    // Inside an ad break the Skip button shows. Nothing skips on its own.
    video.addEventListener('seeked', function () { pendingSeek = null; });
    el.querySelector('#tvscrubtrack').addEventListener('click', scrubSeek);
    el.querySelector('#tvscrubtrack').addEventListener('keydown', function (e) {
      var step = e.key === 'ArrowLeft' ? -10 : e.key === 'ArrowRight' ? 10 : 0;
      if (!step || !scrub) return;
      e.preventDefault();
      seekProgram(programPosition() + step);
    });
    video.addEventListener('timeupdate', function () {
      if (pendingSeek != null && video.currentTime >= 0.5) pendingSeek = null;
      drawScrub();
      showSkip();
    });
    el.querySelector('#tvpskip').addEventListener('click', function () {
      var b = breakAt(video.currentTime);
      if (b) video.currentTime = b.end;
      showSkip();
    });
    video.addEventListener('pause', function () { pausedAt = Date.now(); });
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
      if (!now || now.recorded_by !== 'plex' || playingCut || hls) return;
      if (!video.getAttribute('src')) return;
      recoverFrom404(true, 'playback error');
    });
  }

  function breakAt(t) {
    for (var i = 0; i < breaks.length; i++) {
      // Not in the last second of a break: by then the press would come late.
      if (t >= breaks[i].start && t < breaks[i].end - 1) return breaks[i];
    }
    return null;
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
      showSkip();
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
    var ccBtn = el && el.querySelector('#tvpcc');
    var cc = ccBtn && !ccBtn.hidden ? ccBtn.getAttribute('aria-pressed') === 'true' : wantedCc;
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
      hls.on(Hls.Events.ERROR, function (e, data) {
        if (now && now.recorded_by === 'plex' && !playingCut &&
            (isLoad404(data) || (data.fatal && isLoadError(data)))) {
          if (recoverFrom404(data.fatal, data.details)) return;
        }
        if (data.fatal) say('The video stopped: ' + data.details + '.');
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
        if (fatal) say((d && d.error) || 'The video stopped: ' + (details || 'error') + '.');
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
        say('The video stopped: ' + (details || 'error') + '.');
      }
    }).catch(function () {
      if (now === asked && fatal) say('The video stopped: ' + (details || 'error') + '.');
    });
    return true;
  }

  // The channel, its logo and the program on screen. A live channel moves on
  // to the next program while it plays, so this is asked again now and then.
  function header(channel, title) {
    var logo = el.querySelector('#tvplogo');
    logo.hidden = !channel || !channel.logo;
    if (channel && channel.logo) logo.src = sameOriginHttps(channel.logo);
    el.querySelector('#tvpnum').textContent = channel ? channel.number : '';
    el.querySelector('#tvpt').textContent = title || '';
  }

  function whatIsOn() {
    if (!now || !now.id) return;
    var asked = now.id;
    scrubAsked = Date.now();
    fetch('/api/tv/recordings/' + asked + '/now?seconds=' + (video.currentTime || 0) + (liveTune ? '&live=1' : ''))
      .then(CE.readJson).then(function (d) {
        if (!d.ok || !now || now.id !== asked) return;
        scrub = d.scrub || null;
        drawScrub();
        onNow = d.program;
        header(onNow.channel, onNow.title);
        el.querySelector('#tvps').textContent = onNow.subtitle || '';
        el.querySelector('#tvpdesc').textContent =
          onNow.summary || 'The guide has no description for this program.';
      }).catch(function () {});
  }

  // The bottom bar of live TV: the program's own window, the playhead where
  // the player is in it, and blue only where the live copy holds the picture.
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
  function drawScrub() {
    var bar = el.querySelector('#tvscrub');
    var on = !!scrub && !!now && liveTune && scrub.duration > 0;
    bar.hidden = !on;
    if (!on) return;
    var pos = programPosition();
    // Past the program's end the next one is asked for, once.
    if ((pos > scrub.duration + 2 || pos < -2) && Date.now() - scrubAsked > 3000) whatIsOn();
    var track = el.querySelector('#tvscrubtrack');
    var pct = function (x) { return Math.max(0, Math.min(100, 100 * x / scrub.duration)); };
    var html = '';
    scrub.captured.forEach(function (r) {
      html += '<i class="tvscrubheld" style="left:' + pct(r[0]) + '%;width:' +
              Math.max(0.3, pct(r[1]) - pct(r[0])) + '%"></i>';
    });
    html += '<b class="tvscrubhead" style="left:' + pct(pos) + '%"></b>';
    track.innerHTML = html;
    track.setAttribute('aria-valuemin', '0');
    track.setAttribute('aria-valuemax', String(Math.round(scrub.duration)));
    track.setAttribute('aria-valuenow', String(Math.round(Math.max(0, Math.min(scrub.duration, pos)))));
    bar.setAttribute('data-fallback', scrub.fallback ? '1' : '0');
    el.querySelector('#tvscrubl').textContent = scrub.fallback ? elapsed(0) : clock(scrub.begins_at);
    el.querySelector('#tvscrubr').textContent = scrub.fallback
      ? elapsed(scrub.duration) : clock(scrub.ends_at);
  }
  // Only what the copy holds can be played: a place outside it goes to the
  // nearest captured edge.
  function seekProgram(p) {
    if (!scrub || !scrub.captured.length) return;
    var best = null, dist = Infinity, pc = scrub.player_captured || [];
    scrub.captured.forEach(function (r, i) {
      var d = p < r[0] ? r[0] - p : p > r[1] ? p - r[1] : 0;
      if (d < dist) {
        dist = d;
        var at = Math.max(r[0], Math.min(r[1], p));
        best = pc[i] ? pc[i][0] + (at - r[0]) : at - scrub.player_offset;
      }
    });
    pendingSeek = null;
    video.currentTime = Math.max(0, best);
    drawScrub();
  }
  function scrubSeek(e) {
    if (!scrub) return;
    var box = el.querySelector('#tvscrubtrack').getBoundingClientRect();
    if (!box.width) return;
    seekProgram(scrub.duration * Math.max(0, Math.min(1, (e.clientX - box.left) / box.width)));
  }

  function liveEdge() {
    if (hls && hls.liveSyncPosition) return hls.liveSyncPosition;
    if (video.seekable.length) return Math.max(0, video.seekable.end(video.seekable.length - 1) - 8);
    return 0;
  }

  function report() {
    if (!now) return;
    // A live session is kept alive; a recording is told where the player is,
    // which is also what holds it back from being moved while it is watched.
    if (now.kind === 'live') {
      // Paused by the person holds the channel for the pause limit; playing
      // and then gone (a crashed tab, a lost connection) frees it in a minute.
      fetch('/api/tv/live/' + now.id + '/keepalive',
            {method: 'POST', body: new URLSearchParams({paused: video.paused ? '1' : '0'})});
    } else if (!playingCut) {
      var asked = now;
      var pos = pendingSeek != null && (video.currentTime || 0) < 0.5 ? pendingSeek : (video.currentTime || 0);
      var body = {seconds: pos};
      if (now.epoch != null) body.epoch = now.epoch;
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
    playingCut = at === 'cut' && !!r.cut_playlist;
    var src = sameOriginHttps(playingCut ? r.cut_playlist : r.playlist);
    header(r.channel, r.title);
    el.querySelector('#tvps').textContent = r.subtitle || '';
    el.querySelector('#tvpdesc').textContent = '';
    el.querySelector('#tvpcc').hidden = true;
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
    report();
    whatIsOn();
    if (!playingCut) loadBreaks();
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
      if (!(beat_n = (beat_n + 1) % 6) || liveTune) whatIsOn();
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
    clearTimeout(breaksTimer); breaksTimer = null; breaks = [];
    pendingSwitch = null;
    recoveredEpoch = -1;
    bannerShownEpoch = -1;
    pendingSeek = null;
    hideBanner();
    el.querySelector('#tvpskip').hidden = true;
    if (hls) { hls.destroy(); hls = null; }
    video.pause(); video.removeAttribute('src'); video.load();
    now = null; playingCut = false; scrub = null; liveTune = false;
    el.querySelector('#tvscrub').hidden = true;
  }

  function close() {
    waitToken++;
    stop();
    closeGuide();
    el.hidden = true;
    el.querySelector('#tvpabout').hidden = true;
    el.querySelector('#tvpinfo').setAttribute('aria-expanded', 'false');
    now = null; onNow = null; scrub = null;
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
      if (r.seconds > 0) { open(r, at); return; }
      wait(r.title, 'Getting the video ready...');
      whenPlayable(r.id, at, WAIT_TRIES, waitToken);
    },
    /* Watch a channel live. Live TV already playing gives its tuner back
       first, the way a television changes channel. */
    watch: function (vcn) {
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
