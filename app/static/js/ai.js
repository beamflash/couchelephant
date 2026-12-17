/* AI Services (Beta) cards, xterm.js tools modal, and Recording AI ad-detection controls. */
(function (w) {
  'use strict';

  var esc = w.CE && w.CE.esc ? w.CE.esc : function (t) {
    return String(t == null ? '' : t).replace(/[&<>"']/g, function (c) {
      return {'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c];
    });
  };
  var readJson = w.CE && w.CE.readJson ? w.CE.readJson : function (r) { return r.json(); };

  var CLI_PRESETS = {
    cli_claude: {
      short: 'claude',
      install: 'curl -fsSL https://claude.ai/install.sh | bash',
      update: 'claude update'
    },
    cli_codex: {
      short: 'codex',
      install: 'npm install -g @openai/codex',
      update: 'npm install -g @openai/codex@latest'
    },
    cli_agy: {
      short: 'agy',
      install: 'curl -fsSL https://antigravity.google/cli/install.sh | bash',
      update: 'agy update'
    },
    cli_opencode: {
      short: 'opencode',
      install: 'npm install -g opencode-ai',
      update: 'npm install -g opencode-ai@latest'
    }
  };

  function postJson(url, body) {
    return fetch(url, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body || {})
    }).then(readJson);
  }

  function statusBadge(p) {
    if (p.limit_reached) return ['warn', 'Limit reached'];
    if (p.auth_state === 'expired' || p.paused_reason === 'auth_expired') return ['bad', 'Expired'];
    if (p.auth_state === 'update_needed' || p.paused_reason === 'update_needed') return ['warn', 'Update needed'];
    if (p.auth_state === 'expiring') return ['warn', 'Expiring soon'];
    if (p.kind === 'cli' && !p.installed) return ['', 'Not installed'];
    if (p.auth_state === 'error' || p.paused_reason) return ['bad', 'Needs attention'];
    if (p.auth_state === 'ready') return ['ok', 'Ready'];
    if (p.configured) return ['ok', 'Configured'];
    return ['', 'Not configured'];
  }

  function cssToken(name) {
    return getComputedStyle(document.documentElement).getPropertyValue(name).trim() || undefined;
  }

  function renderCard(p) {
    var badge = statusBadge(p);
    var cls = badge[0] ? 'pill ' + badge[0] : 'pill';
    // A short list: one line per service with its state. Its fields open
    // only when asked, or by themselves when the service needs attention.
    var inUse = p.configured || (p.kind === 'cli' && p.installed);
    var open = badge[0] === 'bad' || badge[0] === 'warn';
    var h = '<div class="aisvc-card" data-provider="' + esc(p.id) + '">';
    h += '<div class="aisvc-head"><h3>' + esc(p.label) + '</h3>';
    h += '<div class="aisvc-badges">';
    if (p.cli_version) h += '<span class="pill">' + esc(p.cli_version) + '</span>';
    h += '<span class="' + cls + '">' + esc(badge[1]) + '</span>';
    h += '<button type="button" class="tiny" data-ai-toggle aria-expanded="' + (open ? 'true' : 'false') + '">' +
         (inUse ? 'Edit' : 'Set up') + '</button>';
    h += '</div></div>';
    h += '<div class="aisvc-body"' + (open ? '' : ' hidden') + '>';

    if (p.kind === 'api') {
      if (p.id === 'openai_compat') {
        h += '<div class="field"><label>Base URL</label>' +
             '<input name="base_url" value="' + esc(p.base_url) + '" placeholder="http://127.0.0.1:11434/v1">' +
             '<span class="help">OpenAI-compatible or Ollama endpoint.</span></div>';
      }
      h += '<div class="field"><label>API key' + (p.id === 'openai_compat' ? ' (optional)' : '') + '</label>' +
           '<input name="api_key" type="password" value="' + (p.has_api_key ? '••••••••••••' : '') + '" ' +
           'placeholder="Paste API key" autocomplete="off">' +
           '<span class="help">Leave the dots to keep the saved key.</span></div>';
    } else {
      h += '<div class="field"><label>CLI binary path (optional)</label>' +
           '<input name="cli_path" value="' + esc(p.cli_path) + '" ' +
           'placeholder="' + esc(p.detected_cli_path || 'Auto-detect from PATH') + '">' +
           (p.detected_cli_path ? '<span class="help">Found: <code>' + esc(p.detected_cli_path) + '</code></span>'
                                : '<span class="help">Leave empty to find it, or use Open terminal to install it.</span>') +
           '</div>';
      if (p.id === 'cli_opencode') {
        h += '<div class="aisvc-limits">';
        h += '<div class="field"><label>Extra CLI flags</label>' +
             '<input name="extra_args" value="' + esc(p.extra_args) + '" placeholder="--agent vision"></div>';
        h += '<div class="field"><label>Prompt prefix</label>' +
             '<input name="prompt_prefix" value="' + esc(p.prompt_prefix) + '" placeholder="Optional instruction prefix"></div>';
        h += '</div>';
      }
    }

    h += '<div class="aisvc-limits">';
    h += '<div class="field"><label>Daily input token limit</label>' +
         '<input name="daily_tokens_in_limit" type="number" min="0" value="' + esc(p.daily_tokens_in_limit) + '">' +
         '<span class="help">0 means unlimited.</span></div>';
    h += '<div class="field"><label>Daily output token limit</label>' +
         '<input name="daily_tokens_out_limit" type="number" min="0" value="' + esc(p.daily_tokens_out_limit) + '">' +
         '<span class="help">0 means unlimited.</span></div>';
    h += '</div>';

    var u = p.today_usage || {};
    h += '<div class="aisvc-usage">' +
         '<span>Today: In <b>' + esc(u.tokens_in || 0) + '</b> / Out <b>' + esc(u.tokens_out || 0) +
         '</b> / Calls <b>' + esc(u.calls || 0) + '</b></span>' +
         '<button type="button" class="tiny" data-ai-reset>Reset today</button>' +
         '</div>';

    h += '<div class="aisvc-actions">';
    h += '<button type="button" class="tiny primary" data-ai-save>Save</button>';
    h += '<button type="button" class="tiny" data-ai-test>Test</button>';
    h += '<button type="button" class="tiny" data-ai-models>Refresh models' +
         (p.models_count ? ' (' + p.models_count + ')' : '') + '</button>';
    if (p.kind === 'cli') {
      h += '<button type="button" class="tiny" data-ai-terminal>Open terminal</button>';
    }
    if (inUse) h += '<button type="button" class="tiny danger" data-ai-disconnect>Disconnect</button>';
    h += '<span class="aisvc-msg"></span>';
    h += '</div></div></div>';
    return h;
  }

  function fillModelSelect(sel, customInput, provider, currentVal) {
    if (!sel) return;
    var grouped = (provider && provider.models_grouped) || {};
    var isOpenCode = provider && provider.id === 'cli_opencode';
    var autoFastLabel = 'Auto: Fast / lower cost' +
      (grouped.auto_fast ? ' (' + grouped.auto_fast + ')' : (isOpenCode ? ' (OpenCode default)' : ''));
    var autoBalLabel = 'Auto: Recommended mid-tier' +
      (grouped.auto_balanced ? ' (' + grouped.auto_balanced + ')' : (isOpenCode ? ' (OpenCode default)' : ''));

    var known = {'auto:fast': true, 'auto:balanced': true};
    function optList(items) {
      return (items || []).map(function (m) {
        known[m.id] = true;
        var label = m.label && m.label !== m.id ? (m.label + ' (' + m.id + ')') : m.id;
        return '<option value="' + esc(m.id) + '">' + esc(label) + '</option>';
      }).join('');
    }

    var h = '';
    h += '<optgroup label="Auto (tracks updates)">' +
         '<option value="auto:fast">' + esc(autoFastLabel) + '</option>' +
         '<option value="auto:balanced">' + esc(autoBalLabel) + '</option>' +
         '</optgroup>';
    h += '<optgroup label="Recommended">' +
         (optList(grouped.balanced) || '<option value="" disabled>None detected yet</option>') +
         '</optgroup>';
    h += '<optgroup label="Fast / lower cost">' +
         (optList(grouped.fast) || '<option value="" disabled>None detected yet</option>') +
         '</optgroup>';
    h += '<optgroup label="Flagship (higher cost)">' +
         (optList(grouped.flagship) || '<option value="" disabled>None detected yet</option>') +
         '</optgroup>';
    if (grouped.other && grouped.other.length) {
      h += '<optgroup label="Other">' + optList(grouped.other) + '</optgroup>';
    }
    h += '<option value="__custom__">Custom model ID...</option>';
    sel.innerHTML = h;

    var chosen = currentVal || 'auto:fast';
    if (known[chosen]) {
      sel.value = chosen;
      if (customInput) { customInput.hidden = true; customInput.value = ''; }
    } else if (chosen) {
      sel.value = '__custom__';
      if (customInput) { customInput.hidden = false; customInput.value = chosen; }
    } else {
      sel.value = 'auto:fast';
      if (customInput) { customInput.hidden = true; customInput.value = ''; }
    }
  }

  function readModelValue(sel, customInput) {
    if (!sel) return 'auto:fast';
    if (sel.value === '__custom__') {
      var raw = customInput ? customInput.value.trim() : '';
      return raw || 'auto:fast';
    }
    return sel.value || 'auto:fast';
  }

  w.wireAISettings = function (root, helpers) {
    var listEl = root.querySelector('#aisvc-list');
    var modal = root.querySelector('#aiterm-modal');
    var stage = root.querySelector('#aiterm-stage');
    var presetsEl = root.querySelector('#aiterm-presets');
    var termTitle = root.querySelector('#aiterm-title');
    if (!listEl && !root.querySelector('#aiadsbox')) return;

    var state = {providers: [], adskip: {}, terminal_available: true};
    var cardMessages = {};
    var activeWs = null;
    var closingWs = null;
    var activeTerm = null;
    var resizeObs = null;
    var termGen = 0;
    var pendingCloseTimer = null;

    function byId(pid) {
      return state.providers.filter(function (p) { return p.id === pid; })[0] || null;
    }

    function clearPendingTimer() {
      if (pendingCloseTimer) {
        clearTimeout(pendingCloseTimer);
        pendingCloseTimer = null;
      }
    }

    function disposeTermView() {
      if (resizeObs) { resizeObs.disconnect(); resizeObs = null; }
      if (activeTerm) {
        try { activeTerm.dispose(); } catch (e) {}
        activeTerm = null;
      }
      if (stage) stage.innerHTML = '';
    }

    function closeExistingWs(ws) {
      if (!ws) return;
      if (ws.readyState === 0 || ws.readyState === 1) {
        closingWs = ws;
        ws.addEventListener('close', function () {
          if (closingWs === ws) closingWs = null;
        }, {once: true});
        try { ws.close(); } catch (e) {
          if (closingWs === ws) closingWs = null;
        }
      } else if (ws.readyState === 2) {
        closingWs = ws;
      }
    }

    function closeTerminal(refreshAfter) {
      termGen++;
      clearPendingTimer();
      disposeTermView();
      if (activeWs) {
        var ws = activeWs;
        activeWs = null;
        closeExistingWs(ws);
      }
      if (modal) modal.hidden = true;
      if (refreshAfter) loadStatus();
    }

    function connectTerminal(pid, preset) {
      if (!modal || !stage) return;
      var gen = ++termGen;
      clearPendingTimer();
      disposeTermView();

      var p = byId(pid);
      var spec = CLI_PRESETS[pid] || {short: 'shell', install: '', update: ''};
      if (termTitle) termTitle.textContent = (p ? p.label : 'AI Tools') + ' Terminal';

      if (!state.terminal_available || !w.Terminal) {
        if (activeWs) {
          var prev = activeWs;
          activeWs = null;
          closeExistingWs(prev);
        }
        stage.innerHTML = '<div class="aiterm-manual">' +
          '<p>Interactive web terminal is unavailable on this host OS. Run these commands in your local terminal:</p>' +
          '<pre>' + esc(spec.install || '') + '</pre>' +
          '</div>';
        if (presetsEl) presetsEl.innerHTML = '';
        modal.hidden = false;
        return;
      }

      if (presetsEl) {
        presetsEl.innerHTML =
          '<button type="button" class="tiny" data-preset="status_' + esc(spec.short) + '">Check</button>' +
          '<button type="button" class="tiny" data-cmd="install">Install</button>' +
          '<button type="button" class="tiny" data-preset="login_' + esc(spec.short) + '">Sign in</button>' +
          '<button type="button" class="tiny" data-cmd="update">Update</button>' +
          '<button type="button" class="tiny" data-preset="shell">Shell</button>';
      }

      modal.hidden = false;

      function openSocket() {
        if (gen !== termGen || !modal || modal.hidden) return;
        disposeTermView();

        var term = new w.Terminal({
          cursorBlink: true,
          fontSize: 13,
          theme: {
            background: cssToken('--bg'),
            foreground: cssToken('--text'),
            cursor: cssToken('--accent')
          }
        });
        var fit = w.FitAddon && w.FitAddon.FitAddon ? new w.FitAddon.FitAddon() : null;
        if (fit) term.loadAddon(fit);
        term.open(stage);
        if (fit) fit.fit();
        activeTerm = term;

        var proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
        var wsUrl = proto + '//' + location.host + '/ws/settings/ai-terminal?preset=' + encodeURIComponent(preset || 'shell');
        var ws = new WebSocket(wsUrl);
        ws.binaryType = 'arraybuffer';
        activeWs = ws;

        function sendResize() {
          if (fit) fit.fit();
          if (ws.readyState === 1) {
            ws.send(JSON.stringify({type: 'resize', cols: term.cols, rows: term.rows}));
          }
        }

        ws.onopen = function () {
          if (gen !== termGen) {
            try { ws.close(); } catch (e) {}
            return;
          }
          sendResize();
          term.focus();
        };
        ws.onmessage = function (ev) {
          if (gen !== termGen) return;
          if (ev.data instanceof ArrayBuffer) {
            term.write(new Uint8Array(ev.data));
          } else if (typeof ev.data === 'string') {
            term.write(ev.data);
          }
        };
        ws.onclose = function (ev) {
          if (activeWs === ws) activeWs = null;
          if (closingWs === ws) closingWs = null;
          if (gen === termGen && ev && ev.reason && activeTerm === term) {
            term.write('\r\n[' + ev.reason + ']\r\n');
          }
        };
        term.onData(function (data) {
          if (ws.readyState === 1) {
            ws.send(JSON.stringify({type: 'input', data: data}));
          }
        });
        if (w.ResizeObserver) {
          resizeObs = new w.ResizeObserver(function () { sendResize(); });
          resizeObs.observe(stage);
        }

        if (presetsEl) {
          presetsEl.onclick = function (e) {
            var btn = e.target.closest('button');
            if (!btn) return;
            if (btn.dataset.preset) {
              connectTerminal(pid, btn.dataset.preset);
            } else if (btn.dataset.cmd && ws.readyState === 1) {
              var cmd = btn.dataset.cmd === 'install' ? spec.install : spec.update;
              if (cmd) ws.send(JSON.stringify({type: 'input', data: cmd + '\n'}));
              term.focus();
            }
          };
        }
      }

      var waitWs = (activeWs && activeWs.readyState !== 3) ? activeWs :
                   (closingWs && closingWs.readyState !== 3) ? closingWs : null;
      if (waitWs) {
        activeWs = null;
        closingWs = waitWs;
        var started = false;
        function proceed() {
          if (started) return;
          started = true;
          clearPendingTimer();
          if (closingWs === waitWs) closingWs = null;
          if (gen === termGen) openSocket();
        }
        waitWs.addEventListener('close', proceed, {once: true});
        pendingCloseTimer = setTimeout(proceed, 1500);
        if (waitWs.readyState === 0 || waitWs.readyState === 1) {
          try { waitWs.close(); } catch (e) { proceed(); }
        }
      } else {
        activeWs = null;
        closingWs = null;
        openSocket();
      }
    }

    function onModalKey(e) {
      if (e.key === 'Escape' && modal && !modal.hidden) {
        e.preventDefault();
        e.stopPropagation();
        closeTerminal(true);
      }
    }
    if (modal) {
      modal.addEventListener('click', function (e) {
        if (e.target === modal || e.target.closest('[data-aiterm-close]')) {
          closeTerminal(true);
        }
      });
      document.addEventListener('keydown', onModalKey, true);
    }

    function renderAll() {
      if (listEl) {
        listEl.innerHTML = state.providers.map(renderCard).join('');
        Object.keys(cardMessages).forEach(function (pid) {
          var info = cardMessages[pid];
          if (!info || !info.text) return;
          var el = listEl.querySelector('.aisvc-card[data-provider="' + pid + '"] .aisvc-msg');
          if (el) {
            el.textContent = info.text;
            el.className = 'aisvc-msg' + (info.kind ? ' ' + info.kind : '');
          }
        });
      }
      renderAdControls();
    }

    function renderAdControls() {
      var box = root.querySelector('#aiadsbox');
      if (!box) return;
      var ad = state.adskip || {};
      var enabledBox = box.querySelector('#aiads-enabled');
      var body = box.querySelector('#aiads-body');
      var noSvc = box.querySelector('#aiads-no-svc');
      var onboard = box.querySelector('#aiads-onboard');
      var onboardText = box.querySelector('#aiads-onboard-text');
      var onboardGo = box.querySelector('#aiads-onboard-go');
      var recProvSel = box.querySelector('#aiads-rec-prov');
      var recModelSel = box.querySelector('#aiads-rec-model');
      var recCustom = box.querySelector('#aiads-rec-custom');
      var liveBox = box.querySelector('#aiads-live');
      var liveFields = box.querySelector('#aiads-live-fields');
      var liveProvSel = box.querySelector('#aiads-live-prov');
      var liveModelSel = box.querySelector('#aiads-live-model');
      var liveCustom = box.querySelector('#aiads-live-custom');
      var autoBf = box.querySelector('#aiads-auto-backfill');
      var bfFailed = box.querySelector('#aiads-bf-failed');
      var bfExisting = box.querySelector('#aiads-bf-existing');

      if (enabledBox) enabledBox.checked = !!ad.adskip_ai_enabled;
      if (body) body.hidden = !(enabledBox && enabledBox.checked);
      if (liveBox) liveBox.checked = !!ad.adskip_ai_live;
      if (liveFields) liveFields.hidden = !(liveBox && liveBox.checked);
      if (autoBf) autoBf.checked = ad.adskip_ai_auto_backfill_failed !== false;
      var lanesSel = box.querySelector('#aiads-lanes');
      if (lanesSel && ad.adskip_ai_recorded_lanes) lanesSel.value = String(ad.adskip_ai_recorded_lanes);

      var connected = state.providers.filter(function (p) { return p.connected; });
      if (noSvc) noSvc.hidden = connected.length > 0;
      // One line on how the checks did today: OK, check settings, or failing.
      var statusEl = box.querySelector('#aiads-status');
      if (statusEl) {
        var sm = ad.summary || {};
        statusEl.hidden = !(enabledBox && enabledBox.checked) || !ad.summary_line;
        statusEl.textContent = ad.summary_line || '';
        statusEl.className = 'banner' + (sm.verdict === 'failing' ? ' bad' : sm.verdict === 'tune' ? ' warn' : sm.verdict === 'ok' ? ' ok' : '');
      }

      var counts = ad.backfill_counts || {};
      var existingN = counts.existing || 0;
      var failedN = counts.failed || 0;

      if (onboard) {
        // Offered only once a service can do the work.
        var showOnboard = !!(enabledBox && enabledBox.checked && !ad.adskip_ai_onboarded &&
                             existingN > 0 && connected.length > 0);
        onboard.hidden = !showOnboard;
        if (showOnboard) {
          if (onboardText) {
            onboardText.textContent = 'Check your ' + existingN + ' finished recording' +
              (existingN === 1 ? '' : 's') + ' for commercials too?';
          }
          if (onboardGo) onboardGo.textContent = 'Check ' + existingN + ' recording' + (existingN === 1 ? '' : 's');
        }
      }

      if (bfFailed) {
        bfFailed.hidden = failedN === 0 || !connected.length;
        bfFailed.textContent = 'Check ' + failedN + ' failed recording' + (failedN === 1 ? '' : 's') + ' again';
      }
      if (bfExisting) {
        bfExisting.hidden = existingN === 0 || !connected.length;
        bfExisting.textContent = 'Check ' + existingN + ' finished recording' + (existingN === 1 ? '' : 's');
      }

      var curRecProv = ad.adskip_ai_recorded_provider || (connected[0] ? connected[0].id : '');
      if (recProvSel) {
        var opts = connected.map(function (p) {
          return '<option value="' + esc(p.id) + '">' + esc(p.label) + '</option>';
        });
        if (curRecProv && !connected.some(function (p) { return p.id === curRecProv; })) {
          var savedRec = byId(curRecProv);
          if (savedRec) {
            opts.unshift('<option value="' + esc(savedRec.id) + '">' + esc(savedRec.label) + ' (needs attention)</option>');
          }
        }
        if (!opts.length) opts.push('<option value="">None set up</option>');
        recProvSel.innerHTML = opts.join('');
        if (curRecProv && byId(curRecProv)) recProvSel.value = curRecProv;
      }

      var curLiveProv = ad.adskip_ai_live_provider || 'same';
      if (liveProvSel) {
        var lopts = ['<option value="same">Same as finished recordings</option>'].concat(
          connected.map(function (p) {
            return '<option value="' + esc(p.id) + '">' + esc(p.label) + '</option>';
          })
        );
        if (curLiveProv && curLiveProv !== 'same' && !connected.some(function (p) { return p.id === curLiveProv; })) {
          var savedLive = byId(curLiveProv);
          if (savedLive) {
            lopts.push('<option value="' + esc(savedLive.id) + '">' + esc(savedLive.label) + ' (needs attention)</option>');
          }
        }
        liveProvSel.innerHTML = lopts.join('');
        liveProvSel.value = curLiveProv;
      }

      var recProvObj = byId(recProvSel ? recProvSel.value : curRecProv);
      fillModelSelect(recModelSel, recCustom, recProvObj, ad.adskip_ai_recorded_model || 'auto:fast');

      var effLivePid = (liveProvSel && liveProvSel.value && liveProvSel.value !== 'same')
        ? liveProvSel.value
        : (recProvSel ? recProvSel.value : curRecProv);
      fillModelSelect(liveModelSel, liveCustom, byId(effLivePid), ad.adskip_ai_live_model || 'auto:fast');
    }

    function loadStatus() {
      return fetch('/api/ai/status').then(readJson).then(function (d) {
        if (!d || !d.ok) return;
        state.providers = d.providers || [];
        state.adskip = d.adskip || {};
        state.terminal_available = d.terminal_available !== false;
        renderAll();
      }).catch(function () {});
    }

    if (listEl) {
      listEl.addEventListener('click', function (e) {
        var tog = e.target.closest('[data-ai-toggle]');
        if (tog) {
          var body = tog.closest('.aisvc-card').querySelector('.aisvc-body');
          body.hidden = !body.hidden;
          tog.setAttribute('aria-expanded', body.hidden ? 'false' : 'true');
          return;
        }
        var card = e.target.closest('.aisvc-card');
        if (!card) return;
        var pid = card.dataset.provider;
        var msg = card.querySelector('.aisvc-msg');
        function say(text, kind) {
          cardMessages[pid] = {text: text, kind: kind || ''};
          if (!msg) return;
          msg.textContent = text;
          msg.className = 'aisvc-msg' + (kind ? ' ' + kind : '');
        }
        function runCardAction(btn, url, payload, onOk, errLabel) {
          if (btn) btn.disabled = true;
          postJson(url, payload).then(function (j) {
            if (btn) btn.disabled = false;
            if (j && j.ok) {
              onOk(j);
            } else {
              say((j && j.error) || errLabel, 'bad');
            }
            loadStatus();
          }).catch(function () {
            if (btn) btn.disabled = false;
            say('Could not reach CouchElephant.', 'bad');
          });
        }

        if (e.target.closest('[data-ai-terminal]')) {
          var p = byId(pid);
          var spec = CLI_PRESETS[pid];
          var preset = (p && p.installed && spec) ? ('status_' + spec.short) : 'shell';
          connectTerminal(pid, preset);
          return;
        }
        var saveBtn = e.target.closest('[data-ai-save]');
        if (saveBtn) {
          var payload = {};
          card.querySelectorAll('input').forEach(function (inp) {
            if (inp.name) payload[inp.name] = inp.value;
          });
          say('Saving...', '');
          runCardAction(saveBtn, '/settings/ai-services/' + encodeURIComponent(pid), payload, function () {
            say('Saved.', 'ok');
          }, 'Could not save.');
          return;
        }
        var testBtn = e.target.closest('[data-ai-test]');
        if (testBtn) {
          say('Testing...', '');
          runCardAction(testBtn, '/settings/ai-services/' + encodeURIComponent(pid) + '/test', {}, function (j) {
            say('Passed' + (j.backfilled ? ' (' + j.backfilled + ' queued)' : '') + '.', 'ok');
          }, 'Test failed.');
          return;
        }
        var modBtn = e.target.closest('[data-ai-models]');
        if (modBtn) {
          say('Refreshing models...', '');
          runCardAction(modBtn, '/settings/ai-services/' + encodeURIComponent(pid) + '/models', {}, function (j) {
            say((j.models_count || 0) + ' models loaded.', 'ok');
          }, 'Could not refresh models.');
          return;
        }
        var resetBtn = e.target.closest('[data-ai-reset]');
        if (resetBtn) {
          runCardAction(resetBtn, '/settings/ai-services/' + encodeURIComponent(pid) + '/reset-usage', {}, function () {
            say('Usage reset.', 'ok');
          }, 'Could not reset usage.');
          return;
        }
        var discBtn = e.target.closest('[data-ai-disconnect]');
        if (discBtn) {
          runCardAction(discBtn, '/settings/ai-services/' + encodeURIComponent(pid), {action: 'disconnect'}, function () {
            say('Disconnected.', 'ok');
          }, 'Could not disconnect.');
        }
      });
    }

    var adBox = root.querySelector('#aiadsbox');
    if (adBox) {
      var enabledBox = adBox.querySelector('#aiads-enabled');
      var body = adBox.querySelector('#aiads-body');
      var liveBox = adBox.querySelector('#aiads-live');
      var liveFields = adBox.querySelector('#aiads-live-fields');
      var recProvSel = adBox.querySelector('#aiads-rec-prov');
      var recModelSel = adBox.querySelector('#aiads-rec-model');
      var recCustom = adBox.querySelector('#aiads-rec-custom');
      var liveProvSel = adBox.querySelector('#aiads-live-prov');
      var liveModelSel = adBox.querySelector('#aiads-live-model');
      var liveCustom = adBox.querySelector('#aiads-live-custom');
      var autoBf = adBox.querySelector('#aiads-auto-backfill');
      var msgEl = adBox.querySelector('#aiads-msg');
      var bfMsgEl = adBox.querySelector('#aiads-bf-msg');

      function saveAdSettings(showSaved) {
        var payload = {
          adskip_ai_enabled: enabledBox && enabledBox.checked ? '1' : '0',
          adskip_ai_recorded_provider: recProvSel ? recProvSel.value : '',
          adskip_ai_recorded_model: readModelValue(recModelSel, recCustom),
          adskip_ai_live: liveBox && liveBox.checked ? '1' : '0',
          adskip_ai_live_provider: liveProvSel ? (liveProvSel.value || 'same') : 'same',
          adskip_ai_live_model: readModelValue(liveModelSel, liveCustom),
          adskip_ai_auto_backfill_failed: autoBf && autoBf.checked ? '1' : '0',
          adskip_ai_recorded_lanes: (adBox.querySelector('#aiads-lanes') || {}).value || '1'
        };
        postJson('/settings/ai-ads', payload).then(function (j) {
          if (j && j.ok) {
            state.adskip = j.adskip || state.adskip;
            if (showSaved && msgEl) { msgEl.textContent = 'Saved.'; msgEl.className = 'aisvc-msg ok'; }
            renderAdControls();
          } else if (msgEl) {
            msgEl.textContent = (j && j.error) || 'Could not save.';
            msgEl.className = 'aisvc-msg bad';
          }
        }).catch(function () {
          if (msgEl) {
            msgEl.textContent = 'Could not reach CouchElephant.';
            msgEl.className = 'aisvc-msg bad';
          }
        });
      }

      if (enabledBox) {
        enabledBox.addEventListener('change', function () {
          if (body) body.hidden = !enabledBox.checked;
          if (state.adskip) state.adskip.adskip_ai_enabled = enabledBox.checked;
          renderAdControls();
          saveAdSettings(false);
        });
      }
      if (liveBox) {
        liveBox.addEventListener('change', function () {
          if (liveFields) liveFields.hidden = !liveBox.checked;
        });
      }
      if (recProvSel) {
        recProvSel.addEventListener('change', function () {
          fillModelSelect(recModelSel, recCustom, byId(recProvSel.value), 'auto:fast');
          if (liveProvSel && liveProvSel.value === 'same') {
            fillModelSelect(liveModelSel, liveCustom, byId(recProvSel.value), readModelValue(liveModelSel, liveCustom));
          }
        });
      }
      if (liveProvSel) {
        liveProvSel.addEventListener('change', function () {
          var pid = liveProvSel.value === 'same' ? (recProvSel ? recProvSel.value : '') : liveProvSel.value;
          fillModelSelect(liveModelSel, liveCustom, byId(pid), 'auto:fast');
        });
      }
      if (recModelSel && recCustom) {
        recModelSel.addEventListener('change', function () {
          recCustom.hidden = recModelSel.value !== '__custom__';
        });
      }
      if (liveModelSel && liveCustom) {
        liveModelSel.addEventListener('change', function () {
          liveCustom.hidden = liveModelSel.value !== '__custom__';
        });
      }

      adBox.addEventListener('click', function (e) {
        if (e.target.closest('[data-open-ai-services]')) {
          if (helpers && helpers.show) {
            helpers.show('ai');
          } else {
            var navBtn = root.querySelector('#setnav .nav-item[data-sec="ai"]');
            if (navBtn) navBtn.click();
          }
          return;
        }
        if (e.target.closest('#aiads-save')) {
          saveAdSettings(true);
          return;
        }
        function runBackfill(scope) {
          postJson('/settings/ai-ads/backfill', {scope: scope}).then(function (j) {
            if (j && j.ok) {
              if (bfMsgEl && scope !== 'dismiss_onboard') {
                bfMsgEl.textContent = 'Queued ' + (j.queued || 0) + ' recording(s).';
                bfMsgEl.className = 'aisvc-msg ok';
              }
            } else if (bfMsgEl) {
              bfMsgEl.textContent = (j && j.error) || 'The check could not start.';
              bfMsgEl.className = 'aisvc-msg bad';
            }
            loadStatus();
          }).catch(function () {
            if (bfMsgEl) {
              bfMsgEl.textContent = 'Could not reach CouchElephant.';
              bfMsgEl.className = 'aisvc-msg bad';
            }
          });
        }
        if (e.target.closest('#aiads-onboard-go')) { runBackfill('existing'); return; }
        if (e.target.closest('#aiads-onboard-skip')) { runBackfill('dismiss_onboard'); return; }
        if (e.target.closest('#aiads-bf-failed')) { runBackfill('failed'); return; }
        if (e.target.closest('#aiads-bf-existing')) { runBackfill('existing'); }
      });
    }

    root._aiCleanup = function () {
      if (modal) document.removeEventListener('keydown', onModalKey, true);
      closeTerminal(false);
    };
    loadStatus();
  };

  w.stopAISettings = function (root) {
    if (root && typeof root._aiCleanup === 'function') {
      root._aiCleanup();
    }
  };
})(window);
