/* Replace song source (desktop).
 *
 * Candidate search uses the same yt-dlp search as Download. Audio previews
 * pause main playback, then the Python side downloads to a temp file, swaps
 * the audio under the existing filename, preserves the old ID3 tag and
 * updates only Songs.downloaded_link.
 */
(function () {
  'use strict';

  var state = {
    song: null,
    candidates: [],
    selected: null,
    query: '',
    busy: false,
    replacing: false,
    previewIndex: null,
    audio: null,
  };

  function bridge() {
    return (window.pywebview && window.pywebview.api) ? window.pywebview.api : null;
  }

  function esc(value) {
    return String(value == null ? '' : value).replace(/[&<>"']/g, function (ch) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[ch];
    });
  }

  function fmt(sec) {
    var s = Math.max(0, Math.floor(Number(sec) || 0));
    return Math.floor(s / 60) + ':' + String(s % 60).padStart(2, '0');
  }

  function ensureModal() {
    var modal = document.getElementById('replaceSongModal');
    if (modal) return modal;
    var wrap = document.createElement('div');
    wrap.id = 'replaceSongModal';
    wrap.className = 'fixed inset-0 z-[70] hidden items-center justify-center bg-black/55 p-4 backdrop-blur-sm';
    wrap.innerHTML = '' +
      '<div class="relative w-full max-w-2xl max-h-[92vh] overflow-hidden rounded-2xl border border-white/10 bg-zinc-900/95 shadow-2xl shadow-black/70">' +
      '<div class="flex items-start justify-between gap-4 border-b border-white/10 px-5 py-4">' +
      '<div><h2 class="text-xl font-semibold text-zinc-100">Replace song source</h2>' +
      '<p class="mt-1 text-xs text-zinc-500">Audio and YouTube link change. Title, artist, album, year, genre, cover, lyrics, playlists, history and download date stay.</p></div>' +
      '<button id="replace-close" type="button" class="rounded-lg px-2 py-1 text-zinc-500 hover:bg-white/5 hover:text-white cursor-pointer" aria-label="Close">&times;</button>' +
      '</div>' +
      '<div class="max-h-[calc(92vh-8rem)] overflow-y-auto px-5 py-4">' +
      '<div id="replace-current" class="mb-4 flex items-center gap-3 rounded-xl border border-white/10 bg-white/[0.03] p-3"></div>' +
      '<div class="flex flex-col gap-2 sm:flex-row">' +
      '<input id="replace-query" type="text" spellcheck="false" autocomplete="off" placeholder="YouTube search or direct URL" class="min-w-0 flex-1 rounded-xl border border-white/10 bg-white/[0.05] px-3 py-2.5 text-sm text-zinc-100 placeholder-zinc-500 outline-none focus:border-orange-500" />' +
      '<button id="replace-search" type="button" class="rounded-xl bg-orange-500 px-4 py-2.5 text-sm font-semibold text-white hover:bg-orange-600 cursor-pointer">Search YouTube</button>' +
      '</div>' +
      '<div id="replace-message" class="mt-3 text-xs text-zinc-500" role="status" aria-live="polite"></div>' +
      '<div id="replace-results" class="mt-4 flex flex-col gap-2"></div>' +
      '<div id="replace-progress-wrap" class="mt-4 hidden">' +
      '<div class="h-2 w-full overflow-hidden rounded-full bg-white/10"><div id="replace-progress" class="h-2 w-0 rounded-full bg-gradient-to-r from-orange-400 to-orange-500 transition-all"></div></div>' +
      '<div id="replace-progress-text" class="mt-1 text-xs text-zinc-500"></div>' +
      '</div>' +
      '</div>' +
      '<div class="flex items-center justify-end gap-2 border-t border-white/10 px-5 py-3">' +
      '<button id="replace-cancel" type="button" class="rounded-lg border border-white/10 bg-white/[0.06] px-4 py-2 text-sm text-zinc-300 hover:bg-white/[0.12] cursor-pointer">Close</button>' +
      '<button id="replace-confirm" type="button" disabled class="rounded-lg bg-orange-500 px-4 py-2 text-sm font-semibold text-white hover:bg-orange-600 disabled:cursor-default disabled:opacity-50 cursor-pointer">Replace selected</button>' +
      '</div></div>';
    document.body.appendChild(wrap);
    wrap.addEventListener('click', function (e) {
      if (e.target === wrap && !state.replacing) close();
    });
    document.getElementById('replace-close').addEventListener('click', function () {
      if (!state.replacing) close();
    });
    document.getElementById('replace-cancel').addEventListener('click', function () {
      if (!state.replacing) close();
    });
    document.getElementById('replace-search').addEventListener('click', function () {
      search();
    });
    document.getElementById('replace-query').addEventListener('keydown', function (e) {
      if (e.key === 'Enter') { e.preventDefault(); search(); }
    });
    document.getElementById('replace-confirm').addEventListener('click', replaceSelected);
    return wrap;
  }

  function currentSongHtml(song) {
    var cover = song && song.CoverArt
      ? '<img src="' + esc(song.CoverArt) + '" alt="" class="h-12 w-12 rounded-lg object-cover">'
      : '<div class="flex h-12 w-12 items-center justify-center rounded-lg bg-white/5 text-zinc-600">♪</div>';
    return cover +
      '<div class="min-w-0"><div class="truncate text-sm font-semibold text-zinc-100">' +
      esc(song && (song.Title || song.File || '')) + '</div>' +
      '<div class="truncate text-xs text-zinc-500">' +
      esc(song && (song.Artist || 'Unknown')) + '</div></div>';
  }

  function setMessage(text) {
    var el = document.getElementById('replace-message');
    if (el) el.textContent = text || '';
  }

  function renderResults() {
    var box = document.getElementById('replace-results');
    if (!box) return;
    if (!state.candidates.length) {
      box.innerHTML = state.busy
        ? '<div class="py-6 text-center text-sm text-zinc-500">Searching YouTube...</div>'
        : '<div class="py-6 text-center text-sm text-zinc-500">No candidates yet.</div>';
      return;
    }
    box.innerHTML = state.candidates.map(function (item, index) {
      var selected = state.selected && state.selected.id === item.id;
      var thumb = item.thumbnail
        ? '<img src="' + esc(item.thumbnail) + '" alt="" class="h-14 w-24 rounded-lg object-cover" loading="lazy">'
        : '<div class="flex h-14 w-24 items-center justify-center rounded-lg bg-white/5 text-zinc-600">♪</div>';
      return '<div data-replace-index="' + index + '" class="flex items-center gap-3 rounded-xl border ' +
        (selected ? 'border-orange-500/70 bg-orange-500/[0.06]' : 'border-white/10 bg-white/[0.03] hover:bg-white/[0.06]') +
        ' p-2.5 transition-colors">' + thumb +
        '<div class="min-w-0 flex-1"><div class="truncate text-sm font-medium text-zinc-100">' + esc(item.title || '') +
        '</div><div class="truncate text-xs text-zinc-500">' + esc(item.uploader || '') +
        (item.duration ? ' · ' + fmt(item.duration) : '') + '</div></div>' +
        '<button type="button" data-replace-preview="' + index + '" class="rounded-full px-2.5 py-2 text-xs font-semibold text-orange-400 hover:bg-orange-500/10 cursor-pointer" title="Preview candidate">' +
        (state.previewIndex === index ? 'Stop' : 'Preview') + '</button>' +
        '<button type="button" data-replace-select="' + index + '" class="rounded-lg px-3 py-2 text-xs font-semibold ' +
        (selected ? 'bg-orange-500 text-white' : 'bg-white/[0.08] text-zinc-200 hover:bg-white/[0.14]') +
        ' cursor-pointer">' + (selected ? 'Selected' : 'Select') + '</button></div>';
    }).join('');

    box.querySelectorAll('[data-replace-select]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var i = Number(btn.getAttribute('data-replace-select'));
        state.selected = state.candidates[i] || null;
        renderResults();
        updateConfirm();
      });
    });
    box.querySelectorAll('[data-replace-preview]').forEach(function (btn) {
      btn.addEventListener('click', function () {
        var i = Number(btn.getAttribute('data-replace-preview'));
        togglePreview(i);
      });
    });
    box.querySelectorAll('[data-replace-index]').forEach(function (row) {
      row.addEventListener('click', function (e) {
        if (e.target.closest('button')) return;
        var i = Number(row.getAttribute('data-replace-index'));
        state.selected = state.candidates[i] || null;
        renderResults();
        updateConfirm();
      });
    });
  }

  function updateConfirm() {
    var btn = document.getElementById('replace-confirm');
    if (btn) btn.disabled = !state.selected || state.busy;
  }

  function setBusy(busy) {
    state.busy = !!busy;
    var progress = document.getElementById('replace-progress-wrap');
    if (progress) progress.classList.toggle('hidden', !busy);
    updateConfirm();
  }

  function stopPreview() {
    state.previewIndex = null;
    if (state.audio) {
      try {
        state.audio.pause();
        state.audio.removeAttribute('src');
        state.audio.load();
      } catch (e) { /* ignore */ }
    }
    renderResults();
  }

  async function togglePreview(index) {
    var item = state.candidates[index];
    if (!item) return;
    if (state.previewIndex === index) {
      stopPreview();
      return;
    }
    var api = bridge();
    if (!api || !api.replace_preview) return;
    stopPreview();
    state.previewIndex = index;
    renderResults();
    setMessage('Resolving preview...');
    try {
      var resolved = await api.replace_preview(item.id || '', item.url || '');
      if (!resolved || !resolved.ok || !resolved.audioUrl) {
        throw new Error((resolved && resolved.message) || 'Preview unavailable.');
      }
      try { await api.pause_for_preview(); } catch (e) { /* best effort */ }
      if (!state.audio) {
        state.audio = new Audio();
        state.audio.addEventListener('ended', stopPreview);
        state.audio.addEventListener('error', function () {
          setMessage('Preview failed.');
          stopPreview();
        });
      }
      state.audio.src = resolved.audioUrl;
      await state.audio.play();
      setMessage('Previewing candidate.');
    } catch (e) {
      setMessage(e.message || 'Preview failed.');
      stopPreview();
    }
  }

  async function search() {
    var api = bridge();
    if (!api || !api.replace_search) return;
    var input = document.getElementById('replace-query');
    var query = input ? input.value.trim() : '';
    if (!query) { setMessage('Type a search or URL first.'); return; }
    stopPreview();
    state.busy = true;
    state.candidates = [];
    state.selected = null;
    setMessage('');
    setBusy(true);
    renderResults();
    updateConfirm();
    try {
      var hits = await api.replace_search(query);
      state.candidates = Array.isArray(hits) ? hits : [];
      setMessage(state.candidates.length ? '' : 'No YouTube results.');
    } catch (e) {
      setMessage('Search failed: ' + (e.message || e));
    } finally {
      state.busy = false;
      setBusy(false);
      renderResults();
      updateConfirm();
    }
  }

  async function replaceSelected() {
    var api = bridge();
    if (!api || !api.replace_song || !state.song || !state.selected || state.busy) return;
    var song = state.song;
    var candidate = state.selected;
    var confirmed = true;
    if (typeof Swal !== 'undefined') {
      var choice = await Swal.fire({
        title: 'Replace audio?',
        html: 'Replace the audio of <b>' + esc(song.Title || song.File) + '</b> with <b>' +
          esc(candidate.title || '') + '</b>?<br><br>Metadata, cover, lyrics, playlists and history stay. The YouTube link and audio bytes change.',
        icon: 'warning',
        showCancelButton: true,
        confirmButtonText: 'Replace',
        cancelButtonText: 'Cancel',
      });
      confirmed = !!choice.isConfirmed;
    }
    if (!confirmed) return;
    stopPreview();
    state.replacing = true;
    setBusy(true);
    setMessage('Downloading replacement...');
    if (typeof window.ReplaceSong.onProgress === 'function') {
      window.ReplaceSong.onProgress(0, 'Starting...');
    }
    try {
      var result = await api.replace_song(song, candidate);
      if (!result || !result.ok) {
        throw new Error((result && result.message) || 'Replacement failed.');
      }
      state.replacing = false;
      setMessage(result.message || 'Replaced.');
      setBusy(false);
      if (typeof notyf !== 'undefined') {
        notyf.success(result.message || 'Song replaced.');
      }
      if (typeof Swal !== 'undefined') {
        await Swal.fire({ title: 'Replaced', text: result.message || 'Audio replaced.', icon: 'success' });
      }
      close();
    } catch (e) {
      state.replacing = false;
      setMessage(e.message || 'Replacement failed.');
      setBusy(false);
      if (typeof Swal !== 'undefined') {
        Swal.fire({ title: 'Replace failed', text: e.message || String(e), icon: 'error' });
      }
    }
  }

  function close() {
    stopPreview();
    var modal = document.getElementById('replaceSongModal');
    if (modal) {
      modal.classList.add('hidden');
      modal.classList.remove('flex');
    }
    state.song = null;
    state.candidates = [];
    state.selected = null;
    state.busy = false;
    state.replacing = false;
    var input = document.getElementById('replace-query');
    if (input) input.value = '';
    setMessage('');
    var results = document.getElementById('replace-results');
    if (results) results.innerHTML = '';
    var progress = document.getElementById('replace-progress-wrap');
    if (progress) progress.classList.add('hidden');
  }

  window.openReplaceModal = async function (song) {
    if (!song || !song.File) return;
    var api = bridge();
    if (!api || !api.replace_search) {
      if (typeof Swal !== 'undefined') Swal.fire({ title: 'Replace unavailable', text: 'The app bridge is not ready.', icon: 'error' });
      return;
    }
    var modal = ensureModal();
    state.song = song;
    state.candidates = [];
    state.selected = null;
    state.busy = false;
    state.replacing = false;
    state.previewIndex = null;
    var current = document.getElementById('replace-current');
    if (current) current.innerHTML = currentSongHtml(song);
    var input = document.getElementById('replace-query');
    var q = [song.Title || '', song.Artist && song.Artist !== 'Unknown' ? song.Artist : ''].join(' ').trim();
    if (input) input.value = q || song.File || '';
    modal.classList.remove('hidden');
    modal.classList.add('flex');
    setMessage('Search YouTube or paste a URL.');
    updateConfirm();
    search();
  };

  window.ReplaceSong = {
    onProgress: function (percent, text) {
      var bar = document.getElementById('replace-progress');
      var label = document.getElementById('replace-progress-text');
      var wrap = document.getElementById('replace-progress-wrap');
      if (wrap) wrap.classList.remove('hidden');
      if (bar) bar.style.width = Math.max(0, Math.min(100, Number(percent) || 0)) + '%';
      if (label) label.textContent = text || '';
    },
    close: close,
    stopPreview: stopPreview,
  };
})();
