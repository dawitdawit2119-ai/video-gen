// BeatSync Studio frontend
// State ---------------------------------------------------------------------
const state = {
    audio: null,            // {filename, original_name}
    videos: [],             // [{filename, original_name}]
    beats: [],              // editable cut timestamps (seconds)
    detectedBeats: [],      // last auto-detected result (for reset)
    candidates: [],         // [[time, strength], ...] onset snap targets
    bpm: 0,
    duration: 0,
    segmentClips: [],       // per-cut clip index or null (= auto)
    audioBuffer: null,      // decoded waveform data
    taskId: null,
    eventSource: null,
    pollTimer: null,
    dragIndex: null,
    clickTimer: null,
};

const SNAP_WINDOW = 0.08;   // seconds; marker drag snaps to onsets within this
const MIN_GAP = 0.15;       // minimum spacing between cut markers

const $ = (id) => document.getElementById(id);

// Init ----------------------------------------------------------------------
document.addEventListener('DOMContentLoaded', () => {
    setupDragAndDrop();
    setupWaveformInteractions();
    $('audioFileInput').addEventListener('change', (e) => {
        if (e.target.files[0]) handleAudioFile(e.target.files[0]);
    });
    $('videosFileInput').addEventListener('change', (e) => {
        const files = Array.from(e.target.files);
        if (files.length) uploadVideoFiles(files);
    });
    $('audioPreview').addEventListener('timeupdate', updatePlayhead);
    window.addEventListener('resize', () => drawWaveform());
    loadGallery();
});

function setupDragAndDrop() {
    const zones = [
        [$('audioDropZone'), (files) => handleAudioFile(files[0])],
        [$('videosDropZone'), (files) => uploadVideoFiles(files)],
    ];
    for (const [zone, onDrop] of zones) {
        ['dragenter', 'dragover', 'dragleave', 'drop'].forEach((name) => {
            zone.addEventListener(name, (e) => { e.preventDefault(); e.stopPropagation(); });
        });
        ['dragenter', 'dragover'].forEach((name) =>
            zone.addEventListener(name, () => zone.classList.add('dragover')));
        ['dragleave', 'drop'].forEach((name) =>
            zone.addEventListener(name, () => zone.classList.remove('dragover')));
        zone.addEventListener('drop', (e) => {
            const files = Array.from(e.dataTransfer.files);
            if (files.length) onDrop(files);
        });
    }
}

// Small control handlers ----------------------------------------------------
function selectCutPreset(presetKey) {
    document.querySelectorAll('.preset-btn').forEach((btn) =>
        btn.classList.toggle('active', btn.dataset.preset === presetKey));
    $('beatPreset').value = presetKey;
    const interval = { fixed_2s: 2.0, fixed_3s: 3.0, fast: 1.0 }[presetKey];
    if (interval) {
        $('minInterval').value = interval;
        updateMinIntervalVal(interval);
    }
}

function updateMinIntervalVal(val) {
    $('minIntervalVal').innerText = `${val}s`;
}

function selectTransition(transKey) {
    document.querySelectorAll('.trans-btn').forEach((btn) =>
        btn.classList.toggle('active', btn.dataset.trans === transKey));
    $('transitionType').value = transKey;
}

function rollSeed() {
    $('seedInput').value = Math.floor(Math.random() * 2 ** 31);
}

// Uploads -------------------------------------------------------------------
async function handleAudioFile(file) {
    const statusEl = $('audioStatus');
    statusEl.innerText = `Uploading and processing ${file.name}...`;
    const formData = new FormData();
    formData.append('audio', file);
    try {
        const res = await fetch('/api/upload', { method: 'POST', body: formData });
        const data = await res.json();
        if (res.ok && data.audio) {
            setActiveAudio(data.audio);
        } else {
            statusEl.innerText = data.detail || 'Upload failed.';
        }
    } catch (err) {
        console.error('Audio upload error:', err);
        statusEl.innerText = 'Upload error.';
    }
}

function setActiveAudio(audio) {
    state.audio = audio;
    state.audioBuffer = null;
    $('audioStatus').innerText = `✓ ${audio.original_name}`;
    const preview = $('audioPreview');
    preview.src = `/uploads/${audio.filename}`;
    preview.style.display = 'block';
    checkReadyToAnalyze();
}

async function uploadVideoFiles(files) {
    const statusEl = $('videosStatus');
    statusEl.innerText = `Uploading ${files.length} video clips...`;
    const formData = new FormData();
    files.forEach((f) => formData.append('videos', f));
    try {
        const res = await fetch('/api/upload', { method: 'POST', body: formData });
        const data = await res.json();
        if (res.ok && data.videos) {
            state.videos.push(...data.videos);
            statusEl.innerText = `✓ ${state.videos.length} clips uploaded`;
            renderClipsGrid();
            renderTimeline();
            checkReadyToAnalyze();
        } else {
            statusEl.innerText = data.detail || 'Upload failed.';
        }
    } catch (err) {
        console.error('Videos upload error:', err);
        statusEl.innerText = 'Upload error.';
    }
}

function renderClipsGrid() {
    const grid = $('clipsGrid');
    $('clipsCount').innerText = state.videos.length;
    grid.innerHTML = '';
    state.videos.forEach((v, index) => {
        const chip = document.createElement('div');
        chip.className = 'clip-card-chip';
        chip.innerHTML = `
            <div style="display: flex; align-items: center; gap: 6px; overflow: hidden;">
                <span class="clip-index-badge">${index + 1}</span>
                <span class="clip-name">${escapeHtml(v.original_name)}</span>
            </div>
            <div style="display: flex; align-items: center; gap: 4px;">
                <button class="btn btn-secondary btn-tiny" title="Extract Audio Track">🎵 Use Audio</button>
                <button class="btn btn-secondary btn-tiny remove-btn" title="Remove Clip">✕</button>
            </div>`;
        chip.querySelector('[title="Extract Audio Track"]')
            .addEventListener('click', () => extractAudioFromClip(v.filename));
        chip.querySelector('.remove-btn')
            .addEventListener('click', () => removeVideoClip(index));
        grid.appendChild(chip);
    });
    $('uploadedClipsList').style.display = state.videos.length ? 'block' : 'none';
}

function escapeHtml(text) {
    const div = document.createElement('div');
    div.innerText = text ?? '';
    return div.innerHTML;
}

function removeVideoClip(index) {
    state.videos.splice(index, 1);
    // Per-cut assignments referencing removed/renumbered clips reset to auto.
    state.segmentClips = state.segmentClips.map((c) =>
        (c === null || c >= state.videos.length) ? null : c);
    $('videosStatus').innerText = `✓ ${state.videos.length} clips loaded`;
    renderClipsGrid();
    renderTimeline();
    checkReadyToAnalyze();
}

async function extractAudioFromClip(videoFilename) {
    const statusEl = $('audioStatus');
    statusEl.innerText = 'Extracting audio track from video...';
    const formData = new FormData();
    formData.append('video_filename', videoFilename);
    try {
        const res = await fetch('/api/extract-audio', { method: 'POST', body: formData });
        const data = await res.json();
        if (res.ok && data.audio) {
            setActiveAudio({ ...data.audio, original_name: data.audio.original_name });
            analyzeAudioBeats();
        } else {
            alert(data.detail || 'Failed to extract audio from video clip.');
            statusEl.innerText = 'Extraction failed.';
        }
    } catch (err) {
        console.error('Audio extraction error:', err);
        alert('Could not extract audio track.');
    }
}

function checkReadyToAnalyze() {
    $('analyzeBtn').disabled = !(state.audio && state.videos.length > 0);
}

function checkReadyToRender() {
    const ready = state.audio && state.videos.length > 0 && state.beats.length >= 2;
    $('renderBtn').disabled = !ready;
    $('previewRenderBtn').disabled = !ready;
}

// Beat analysis -------------------------------------------------------------
async function analyzeAudioBeats() {
    if (!state.audio) return;
    const btn = $('analyzeBtn');
    btn.disabled = true;
    btn.innerText = '⏳ Analyzing Onset Beats & Rhythm...';

    const formData = new FormData();
    formData.append('audio_filename', state.audio.filename);
    formData.append('min_interval', parseFloat($('minInterval').value));

    try {
        const res = await fetch('/api/analyze-audio', { method: 'POST', body: formData });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Analysis failed');

        state.beats = data.beat_times || [];
        state.detectedBeats = [...state.beats];
        state.candidates = data.candidates || [];
        state.bpm = data.bpm || 120;
        state.duration = data.duration || 30;
        state.segmentClips = new Array(Math.max(0, state.beats.length - 1)).fill(null);

        $('bpmVal').innerText = state.bpm;
        $('durationVal').innerText = `${state.duration}s`;
        $('beatResults').style.display = 'flex';

        await loadWaveform();
        refreshBeatUI();
        checkReadyToRender();
    } catch (err) {
        console.error('Beat analysis error:', err);
        alert('Beat analysis failed. Try again.');
    } finally {
        btn.disabled = false;
        btn.innerText = '🔍 Re-Detect Onset & Beat Timestamps';
    }
}

function resetBeatsToDetected() {
    state.beats = [...state.detectedBeats];
    state.segmentClips = new Array(Math.max(0, state.beats.length - 1)).fill(null);
    refreshBeatUI();
}

function refreshBeatUI() {
    $('cutsCount').innerText = `${Math.max(0, state.beats.length - 1)}`;
    drawWaveform();
    renderBeatMarkers();
    renderTimeline();
    checkReadyToRender();
}

// Waveform ------------------------------------------------------------------
async function loadWaveform() {
    if (!state.audio) return;
    try {
        const res = await fetch(`/uploads/${state.audio.filename}`);
        if (!res.ok) throw new Error(`HTTP ${res.status}`);
        const bytes = await res.arrayBuffer();
        const ctx = new (window.AudioContext || window.webkitAudioContext)();
        state.audioBuffer = await ctx.decodeAudioData(bytes);
        ctx.close();
    } catch (err) {
        console.warn('Waveform decode unavailable:', err);
        state.audioBuffer = null;
    }
}

function drawWaveform() {
    const canvas = $('waveformCanvas');
    const wrap = $('waveformWrap');
    if (!canvas || wrap.offsetWidth === 0) return;

    const dpr = window.devicePixelRatio || 1;
    const width = wrap.offsetWidth;
    const height = wrap.offsetHeight;
    canvas.width = width * dpr;
    canvas.height = height * dpr;
    const ctx = canvas.getContext('2d');
    ctx.scale(dpr, dpr);
    ctx.clearRect(0, 0, width, height);

    if (!state.audioBuffer) {
        ctx.fillStyle = 'rgba(139, 92, 246, 0.25)';
        ctx.fillRect(0, height * 0.45, width, height * 0.1);
        return;
    }

    const samples = state.audioBuffer.getChannelData(0);
    const step = Math.max(1, Math.floor(samples.length / width));
    const mid = height / 2;
    const gradient = ctx.createLinearGradient(0, 0, 0, height);
    gradient.addColorStop(0, 'rgba(139, 92, 246, 0.9)');
    gradient.addColorStop(0.5, 'rgba(236, 72, 153, 0.8)');
    gradient.addColorStop(1, 'rgba(139, 92, 246, 0.9)');
    ctx.fillStyle = gradient;

    for (let x = 0; x < width; x++) {
        let min = 1.0, max = -1.0;
        const start = x * step;
        for (let i = 0; i < step && start + i < samples.length; i += 8) {
            const v = samples[start + i];
            if (v < min) min = v;
            if (v > max) max = v;
        }
        const y1 = mid + min * mid * 0.9;
        const y2 = mid + max * mid * 0.9;
        ctx.fillRect(x, Math.min(y1, y2), 1, Math.max(1, Math.abs(y2 - y1)));
    }
}

function updatePlayhead() {
    const audio = $('audioPreview');
    const playhead = $('playhead');
    if (!state.duration || !audio.duration) return;
    playhead.style.left = `${(audio.currentTime / state.duration) * 100}%`;
}

// Beat marker editing -------------------------------------------------------
function renderBeatMarkers() {
    const overlay = $('waveformOverlay');
    overlay.innerHTML = '';
    if (!state.duration) return;
    const last = state.beats.length - 1;
    state.beats.forEach((t, i) => {
        const marker = document.createElement('div');
        const isEndpoint = i === 0 || i === last;
        marker.className = 'beat-handle' + (isEndpoint ? ' fixed' : '');
        marker.style.left = `${(t / state.duration) * 100}%`;
        marker.dataset.index = i;
        marker.title = isEndpoint ? `${t.toFixed(2)}s (start/end)` : `Cut at ${t.toFixed(2)}s`;
        overlay.appendChild(marker);
    });
}

function setupWaveformInteractions() {
    const wrap = $('waveformWrap');
    const overlay = $('waveformOverlay');

    const xToTime = (clientX) => {
        const rect = wrap.getBoundingClientRect();
        const frac = Math.min(1, Math.max(0, (clientX - rect.left) / rect.width));
        return frac * state.duration;
    };

    overlay.addEventListener('pointerdown', (e) => {
        const marker = e.target.closest('.beat-handle');
        if (!marker || marker.classList.contains('fixed')) return;
        state.dragIndex = parseInt(marker.dataset.index, 10);
        overlay.setPointerCapture(e.pointerId);
        e.preventDefault();
    });

    overlay.addEventListener('pointermove', (e) => {
        if (state.dragIndex === null) return;
        const i = state.dragIndex;
        let t = xToTime(e.clientX);
        // Snap to the nearest detected onset within the snap window.
        for (const [ct] of state.candidates) {
            if (Math.abs(ct - t) <= SNAP_WINDOW) { t = ct; break; }
        }
        t = Math.min(state.beats[i + 1] - MIN_GAP,
            Math.max(state.beats[i - 1] + MIN_GAP, t));
        state.beats[i] = Math.round(t * 100) / 100;
        const marker = overlay.querySelector(`[data-index="${i}"]`);
        if (marker) marker.style.left = `${(state.beats[i] / state.duration) * 100}%`;
        renderTimeline();
    });

    const endDrag = () => {
        if (state.dragIndex !== null) {
            state.dragIndex = null;
            refreshBeatUI();
        }
    };
    overlay.addEventListener('pointerup', endDrag);
    overlay.addEventListener('pointercancel', endDrag);

    overlay.addEventListener('dblclick', (e) => {
        clearTimeout(state.clickTimer);
        const marker = e.target.closest('.beat-handle');
        if (marker && !marker.classList.contains('fixed')) {
            deleteBeat(parseInt(marker.dataset.index, 10));
        } else if (!marker) {
            addBeat(xToTime(e.clientX));
        }
    });

    overlay.addEventListener('click', (e) => {
        if (e.target.closest('.beat-handle')) return;
        const t = xToTime(e.clientX);
        clearTimeout(state.clickTimer);
        state.clickTimer = setTimeout(() => {
            const audio = $('audioPreview');
            if (audio.src) {
                audio.currentTime = t;
                updatePlayhead();
            }
        }, 220);
    });
}

function addBeat(t) {
    if (!state.duration || state.beats.length < 2) return;
    t = Math.round(t * 100) / 100;
    const beats = state.beats;
    for (const b of beats) {
        if (Math.abs(b - t) < MIN_GAP) return;
    }
    let insertAt = beats.findIndex((b) => b > t);
    if (insertAt <= 0) return; // before start or after end
    beats.splice(insertAt, 0, t);
    // The segment at insertAt-1 split in two; the new one inherits auto.
    state.segmentClips.splice(insertAt - 1, 0, null);
    refreshBeatUI();
}

function deleteBeat(index) {
    if (index <= 0 || index >= state.beats.length - 1) return;
    state.beats.splice(index, 1);
    state.segmentClips.splice(index - 1, 1);
    refreshBeatUI();
}

// Timeline cut blocks -------------------------------------------------------
const CUT_COLORS = [
    'linear-gradient(135deg, rgba(139, 92, 246, 0.8), rgba(99, 102, 241, 0.8))',
    'linear-gradient(135deg, rgba(56, 189, 248, 0.8), rgba(59, 130, 246, 0.8))',
    'linear-gradient(135deg, rgba(236, 72, 153, 0.8), rgba(244, 63, 94, 0.8))',
    'linear-gradient(135deg, rgba(16, 185, 129, 0.8), rgba(5, 150, 105, 0.8))',
];

function renderTimeline() {
    const track = $('videoTimelineTrack');
    track.innerHTML = '';
    if (!state.duration || state.beats.length < 2) return;

    for (let i = 0; i < state.beats.length - 1; i++) {
        const t1 = state.beats[i];
        const t2 = state.beats[i + 1];
        const block = document.createElement('div');
        block.className = 'timeline-clip-block clickable';
        block.style.left = `${(t1 / state.duration) * 100}%`;
        block.style.width = `${((t2 - t1) / state.duration) * 100}%`;
        block.style.background = CUT_COLORS[i % CUT_COLORS.length];
        const assigned = state.segmentClips[i];
        block.innerText = assigned === null || assigned === undefined
            ? `${i + 1}` : `${i + 1}·📹${assigned + 1}`;
        block.title = assigned === null || assigned === undefined
            ? `Cut #${i + 1}: AUTO (click to pick a clip)`
            : `Cut #${i + 1}: clip ${assigned + 1} (click to change)`;
        block.addEventListener('click', () => cycleSegmentClip(i));
        track.appendChild(block);
    }
}

function cycleSegmentClip(i) {
    if (!state.videos.length) return;
    const current = state.segmentClips[i];
    if (current === null || current === undefined) {
        state.segmentClips[i] = 0;
    } else if (current + 1 >= state.videos.length) {
        state.segmentClips[i] = null;
    } else {
        state.segmentClips[i] = current + 1;
    }
    renderTimeline();
}

// Rendering -----------------------------------------------------------------
function buildRenderRequest(kind) {
    const seedRaw = $('seedInput').value;
    const hasAssignments = state.segmentClips.some((c) => c !== null && c !== undefined);
    return {
        audio_filename: state.audio.filename,
        video_filenames: state.videos.map((v) => v.filename),
        beat_times: state.beats,
        transition_type: $('transitionType').value,
        transition_duration: parseFloat($('transitionDuration').value),
        aspect_ratio: $('aspectRatioSelect').value,
        color_filter: $('colorFilterSelect').value,
        quality: kind === 'preview' ? 'preview' : $('qualitySelect').value,
        randomize_clips: true,
        seed: seedRaw === '' ? null : parseInt(seedRaw, 10),
        segment_clips: hasAssignments ? state.segmentClips : null,
    };
}

async function startRender(kind) {
    if (!state.audio || !state.videos.length || state.beats.length < 2) {
        alert('Please ensure audio, video clips, and beat analysis are complete.');
        return;
    }
    setRenderButtonsDisabled(true);
    $('progressArea').style.display = 'flex';
    $('previewArea').style.display = 'none';
    updateProgressBar(0, kind === 'preview'
        ? 'Starting quick preview render...' : 'Starting final render...');

    try {
        const res = await fetch('/api/render', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(buildRenderRequest(kind)),
        });
        const data = await res.json();
        if (res.ok && data.task_id) {
            state.taskId = data.task_id;
            $('seedInput').value = data.seed; // lock in for reproducible re-renders
            subscribeToProgress(data.task_id);
        } else {
            const detail = Array.isArray(data.detail)
                ? data.detail.map((d) => d.msg).join('; ') : data.detail;
            alert(detail || 'Failed to start render task.');
            setRenderButtonsDisabled(false);
        }
    } catch (err) {
        console.error('Start render error:', err);
        alert('Could not launch video rendering.');
        setRenderButtonsDisabled(false);
    }
}

function setRenderButtonsDisabled(disabled) {
    $('renderBtn').disabled = disabled;
    $('previewRenderBtn').disabled = disabled;
    if (!disabled) checkReadyToRender();
}

function subscribeToProgress(taskId) {
    stopProgressListeners();
    // Live progress over SSE, with plain polling as a fallback.
    try {
        const es = new EventSource(`/api/status/${taskId}/stream`);
        state.eventSource = es;
        es.onmessage = (e) => handleStatusUpdate(JSON.parse(e.data));
        es.onerror = () => {
            es.close();
            state.eventSource = null;
            startPolling(taskId);
        };
    } catch (err) {
        startPolling(taskId);
    }
}

function startPolling(taskId) {
    if (state.pollTimer) return;
    state.pollTimer = setInterval(async () => {
        try {
            const res = await fetch(`/api/status/${taskId}`);
            if (res.ok) handleStatusUpdate(await res.json());
        } catch (err) {
            console.error('Status poll error:', err);
        }
    }, 1200);
}

function stopProgressListeners() {
    if (state.eventSource) {
        state.eventSource.close();
        state.eventSource = null;
    }
    if (state.pollTimer) {
        clearInterval(state.pollTimer);
        state.pollTimer = null;
    }
}

function handleStatusUpdate(data) {
    updateProgressBar(data.progress || 0, data.status_message || 'Processing video...');
    if (!['completed', 'failed', 'canceled'].includes(data.status)) return;

    stopProgressListeners();
    setRenderButtonsDisabled(false);
    state.taskId = null;

    if (data.status === 'completed' && data.result && data.result.filename) {
        showResult(data);
        loadGallery();
    } else if (data.status === 'failed') {
        alert(`Render failed: ${data.error || 'unknown error'}`);
        $('progressArea').style.display = 'none';
    } else {
        $('progressArea').style.display = 'none';
    }
}

async function cancelRender() {
    if (!state.taskId) return;
    try {
        await fetch(`/api/tasks/${state.taskId}/cancel`, { method: 'POST' });
        updateProgressBar(0, 'Canceling render...');
    } catch (err) {
        console.error('Cancel error:', err);
    }
}

function updateProgressBar(pct, msg) {
    $('progressBar').style.width = `${pct}%`;
    $('progressPct').innerText = `${Math.round(pct)}%`;
    $('progressText').innerText = msg;
}

// Result & gallery ----------------------------------------------------------
async function playExport(filename) {
    const player = $('outputVideoPlayer');
    let url = `/api/preview/${filename}`;
    try {
        const res = await fetch(`/api/media-url/${filename}`);
        if (res.ok) url = (await res.json()).url;
    } catch (err) { /* fall back to the API stream */ }
    player.src = url;
    $('downloadBtn').href = `/api/download/${filename}`;
    $('previewArea').style.display = 'flex';
    player.play().catch(() => {});
}

function showResult(data) {
    const isPreview = data.kind === 'preview';
    $('previewTitle').innerText = isPreview
        ? '⚡ Quick Preview (480p) — happy with it? Render the final!'
        : '✨ Finished Video Preview';
    $('resultMeta').innerText =
        `Quality: ${data.quality} · Seed: ${data.seed} · Rendered ${new Date().toLocaleTimeString()}`;
    playExport(data.result.filename);
}

async function loadGallery() {
    try {
        const res = await fetch('/api/renders?limit=12');
        if (!res.ok) return;
        const data = await res.json();
        const renders = (data.renders || []).filter((r) => r.status !== 'queued');
        $('galleryEmpty').style.display = renders.length ? 'none' : 'block';
        const grid = $('galleryGrid');
        grid.innerHTML = '';
        renders.forEach((r) => grid.appendChild(galleryCard(r)));
    } catch (err) {
        console.error('Gallery load error:', err);
    }
}

function galleryCard(render) {
    const card = document.createElement('div');
    card.className = 'gallery-card';
    const statusClass = { completed: 'ok', failed: 'err', canceled: 'warn' }[render.status] || 'warn';
    const when = render.created_at
        ? new Date(render.created_at).toLocaleString() : '';
    card.innerHTML = `
        <div class="gallery-card-top">
            <span class="status-chip ${statusClass}">${render.status}</span>
            <span class="gallery-kind">${render.kind === 'preview' ? '⚡ preview' : '🎬 ' + (render.quality || 'final')}</span>
        </div>
        <div class="gallery-meta">${escapeHtml(when)}${render.seed != null ? ` · seed ${render.seed}` : ''}</div>
        <div class="gallery-actions"></div>`;
    const actions = card.querySelector('.gallery-actions');
    if (render.status === 'completed' && render.result && render.result.filename) {
        const playBtn = document.createElement('button');
        playBtn.className = 'btn btn-secondary btn-tiny';
        playBtn.innerText = '▶ Play';
        playBtn.addEventListener('click', () => {
            playExport(render.result.filename);
            $('previewArea').scrollIntoView({ behavior: 'smooth' });
        });
        const dlLink = document.createElement('a');
        dlLink.className = 'btn btn-secondary btn-tiny';
        dlLink.innerText = '⬇ Download';
        dlLink.href = `/api/download/${render.result.filename}`;
        dlLink.setAttribute('download', '');
        actions.append(playBtn, dlLink);
    } else if (render.status === 'failed' && render.error) {
        const err = document.createElement('div');
        err.className = 'gallery-error';
        err.innerText = render.error.slice(0, 120);
        actions.appendChild(err);
    }
    return card;
}
