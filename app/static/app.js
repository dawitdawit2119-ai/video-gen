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
    currentProjectId: null,
};

const SNAP_WINDOW = 0.08;   // seconds; marker drag snaps to onsets within this
const MIN_GAP = 0.15;       // minimum spacing between cut markers

const $ = (id) => document.getElementById(id);
const icon = (name) =>
    `<svg class="icon" viewBox="0 0 24 24"><use href="#i-${name}"/></svg>`;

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
    initAuth();
    loadGallery();
    loadProjects();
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
// Slicing presets: analysis mode + optional fixed minimum interval.
const CUT_PRESETS = {
    auto: { mode: 'auto' },
    every_beat: { mode: 'every_beat' },
    every_bar: { mode: 'every_bar' },
    drops: { mode: 'drops' },
    fast: { mode: 'auto', interval: 1.0 },
    fixed_2s: { mode: 'auto', interval: 2.0 },
    fixed_3s: { mode: 'auto', interval: 3.0 },
};

function selectCutPreset(presetKey) {
    document.querySelectorAll('.seg-btn[data-preset]').forEach((btn) =>
        btn.classList.toggle('active', btn.dataset.preset === presetKey));
    $('beatPreset').value = presetKey;
    const preset = CUT_PRESETS[presetKey] || CUT_PRESETS.auto;
    if (preset.interval) {
        $('minInterval').value = preset.interval;
        updateMinIntervalVal(preset.interval);
    }
}

function updateMinIntervalVal(val) {
    $('minIntervalVal').innerText = `${val}s`;
}

function selectTransition(transKey) {
    document.querySelectorAll('.seg-btn[data-trans]').forEach((btn) =>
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
            // A video dropped in the audio slot comes back as a clip too, and
            // stays lip-synced to its own soundtrack in renders.
            if (data.videos && data.videos.length) {
                state.videos.push(...data.videos);
                $('videosStatus').innerText = `✓ ${state.videos.length} clips loaded`;
            }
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
    renderClipsGrid();
    checkReadyToAnalyze();
}

async function uploadVideoFiles(files) {
    const statusEl = $('videosStatus');
    const total = files.length;
    statusEl.innerText = `Uploading ${total} video clips...`;

    const BATCH_SIZE = 5;
    for (let i = 0; i < total; i += BATCH_SIZE) {
        const batch = files.slice(i, i + BATCH_SIZE);
        const formData = new FormData();
        batch.forEach((f) => formData.append('videos', f));

        try {
            const res = await fetch('/api/upload', { method: 'POST', body: formData });
            const data = await res.json();
            if (res.ok && data.videos && data.videos.length) {
                state.videos.push(...data.videos);
                statusEl.innerText = `Uploading clips (${Math.min(i + BATCH_SIZE, total)}/${total})...`;
                renderClipsGrid();
                renderTimeline();
                checkReadyToAnalyze();
            } else if (data.detail) {
                console.warn('Upload notice:', data.detail);
            }
        } catch (err) {
            console.error('Videos batch upload error:', err);
        }
    }

    statusEl.innerText = `✓ ${state.videos.length} clips uploaded`;
}

function renderClipsGrid() {
    const grid = $('clipsGrid');
    $('clipsCount').innerText = state.videos.length;
    grid.innerHTML = '';
    state.videos.forEach((v, index) => {
        const chip = document.createElement('div');
        chip.className = 'clip-chip';
        chip.setAttribute('draggable', 'true');
        chip.dataset.index = index;

        const isSyncMaster = state.audio && state.audio.source_video === v.filename;
        const syncTag = isSyncMaster
            ? '<span class="sync-tag" title="The soundtrack comes from this clip — its cuts stay lip-synced with the audio">SYNC</span>'
            : '';

        const thumbSrc = v.thumbnail || `/uploads/${v.filename}.jpg`;
        const thumbHtml = `
            <div class="clip-thumb-container">
                <img src="${thumbSrc}" class="clip-thumb" onerror="this.style.display='none';this.nextElementSibling.style.display='flex';" alt="Thumbnail">
                <div class="clip-thumb-fallback" style="display:none;">${icon('film')}</div>
            </div>`;

        chip.innerHTML = `
            <div class="clip-drag-handle" title="Drag to reorder clip">⋮⋮</div>
            ${thumbHtml}
            <div class="clip-chip-left">
                <span class="clip-num">#${index + 1}</span>
                <span class="clip-label">${escapeHtml(v.original_name)}</span>
                ${syncTag}
            </div>
            <div class="clip-chip-actions">
                <button class="icon-btn move-up" title="Move Up in Sequence" ${index === 0 ? 'disabled style="opacity:0.3;"' : ''}>▲</button>
                <button class="icon-btn move-down" title="Move Down in Sequence" ${index === state.videos.length - 1 ? 'disabled style="opacity:0.3;"' : ''}>▼</button>
                <button class="icon-btn use-audio" title="Use soundtrack from this video">${icon('music')}</button>
                <button class="icon-btn danger remove-btn" title="Remove clip">${icon('x')}</button>
            </div>`;

        // HTML5 Drag & Drop event handlers
        chip.addEventListener('dragstart', (e) => {
            state.draggedClipIndex = index;
            chip.classList.add('dragging');
            e.dataTransfer.effectAllowed = 'move';
            e.dataTransfer.setData('text/plain', index);
        });

        chip.addEventListener('dragover', (e) => {
            e.preventDefault();
            e.dataTransfer.dropEffect = 'move';
            chip.classList.add('drag-target');
        });

        chip.addEventListener('dragleave', () => {
            chip.classList.remove('drag-target');
        });

        chip.addEventListener('drop', (e) => {
            e.preventDefault();
            chip.classList.remove('drag-target');
            const fromIndex = state.draggedClipIndex;
            const toIndex = index;
            if (fromIndex !== undefined && fromIndex !== null && fromIndex !== toIndex) {
                const item = state.videos.splice(fromIndex, 1)[0];
                state.videos.splice(toIndex, 0, item);
                renderClipsGrid();
                renderTimeline();
            }
        });

        chip.addEventListener('dragend', () => {
            chip.classList.remove('dragging');
            document.querySelectorAll('.clip-chip').forEach(c => c.classList.remove('drag-target'));
        });

        chip.querySelector('.move-up')?.addEventListener('click', () => moveVideoClip(index, -1));
        chip.querySelector('.move-down')?.addEventListener('click', () => moveVideoClip(index, 1));
        chip.querySelector('.use-audio').addEventListener('click', () => extractAudioFromClip(v.filename));
        chip.querySelector('.remove-btn').addEventListener('click', () => removeVideoClip(index));

        grid.appendChild(chip);
    });
    $('uploadedClipsList').style.display = state.videos.length ? 'block' : 'none';
}

function moveVideoClip(index, direction) {
    const target = index + direction;
    if (target < 0 || target >= state.videos.length) return;
    const temp = state.videos[index];
    state.videos[index] = state.videos[target];
    state.videos[target] = temp;
    renderClipsGrid();
    renderTimeline();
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
    btn.innerHTML = `${icon('search')} Analyzing rhythm…`;

    const preset = CUT_PRESETS[$('beatPreset').value] || CUT_PRESETS.auto;
    const formData = new FormData();
    formData.append('audio_filename', state.audio.filename);
    formData.append('min_interval', parseFloat($('minInterval').value));
    formData.append('mode', preset.mode);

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
        btn.innerHTML = `${icon('search')} Re-detect beats`;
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
function renderTimeline() {
    const track = $('videoTimelineTrack');
    track.innerHTML = '';
    if (!state.duration || state.beats.length < 2) return;

    for (let i = 0; i < state.beats.length - 1; i++) {
        const t1 = state.beats[i];
        const t2 = state.beats[i + 1];
        const assigned = state.segmentClips[i];
        const isAuto = assigned === null || assigned === undefined;
        const block = document.createElement('div');
        block.className = 'cut-block'
            + (i % 2 ? ' alt' : '')
            + (isAuto ? '' : ' assigned');
        block.style.left = `${(t1 / state.duration) * 100}%`;
        block.style.width = `${((t2 - t1) / state.duration) * 100}%`;
        block.innerText = isAuto ? `${i + 1}` : `${i + 1}·C${assigned + 1}`;
        block.title = isAuto
            ? `Cut #${i + 1}: auto (click to pin a clip)`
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
    const shuffleChecked = $('shuffleClipsCheck') ? $('shuffleClipsCheck').checked : false;
    return {
        audio_filename: state.audio.filename,
        video_filenames: state.videos.map((v) => v.filename),
        beat_times: state.beats,
        transition_type: $('transitionType').value,
        transition_duration: parseFloat($('transitionDuration').value),
        aspect_ratio: $('aspectRatioSelect').value,
        color_filter: $('colorFilterSelect').value,
        quality: kind === 'preview' ? 'preview' : $('qualitySelect').value,
        beat_effect: $('beatEffectSelect').value,
        speed_ramp: $('speedRampCheck').checked,
        smart_selection: $('smartSelectCheck').checked,
        master_weight: $('masterWeightSelect') ? parseFloat($('masterWeightSelect').value) : 0.6,
        unique_broll: $('uniqueBrollCheck') ? $('uniqueBrollCheck').checked : true,
        clip_order: state.videos.map((_, i) => i),
        randomize_clips: shuffleChecked,
        seed: seedRaw === '' ? null : parseInt(seedRaw, 10),
        segment_clips: hasAssignments ? state.segmentClips : null,
        bg_mode: $('bgModeSelect') ? $('bgModeSelect').value : 'none',
        bg_color: $('bgColorInput') ? $('bgColorInput').value : '#0f172a',
        chroma_color: '#00FF00',
        bg_target: $('bgTargetSelect') ? $('bgTargetSelect').value : 'master_only',
        bg_image_filename: $('bgImageFilename') ? ($('bgImageFilename').value || null) : null,
    };
}

async function uploadBgImage(input) {
    if (!input.files || !input.files[0]) return;
    const file = input.files[0];
    const formData = new FormData();
    formData.append('file', file);
    try {
        const res = await fetch('/api/upload-bg-image', {
            method: 'POST',
            body: formData,
        });
        const data = await res.json();
        if (res.ok && data.filename) {
            $('bgImageFilename').value = data.filename;
            $('bgImageStatus').style.display = 'block';
            $('bgImageStatus').textContent = `✓ Loaded: ${data.original_name}`;
        } else {
            alert(data.detail || 'Background image upload failed.');
        }
    } catch (err) {
        console.error('Upload bg image error:', err);
        alert('Could not upload background image.');
    }
}

async function startRender(kind) {
    if (!state.audio || !state.videos.length || state.beats.length < 2) {
        alert('Please ensure audio, video clips, and beat analysis are complete.');
        return;
    }
    setRenderButtonsDisabled(true);
    $('outputEmpty').style.display = 'none';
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
            const shuffleChecked = $('shuffleClipsCheck') ? $('shuffleClipsCheck').checked : false;
            if (shuffleChecked && data.seed !== undefined) {
                $('seedInput').value = data.seed;
            }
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
        $('progressArea').style.display = 'none';
        showResult(data);
        loadGallery();
        return;
    }
    if (data.status === 'failed') {
        alert(`Render failed: ${data.error || 'unknown error'}`);
    }
    $('progressArea').style.display = 'none';
    if ($('previewArea').style.display === 'none') {
        $('outputEmpty').style.display = 'flex';
    }
    loadGallery();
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
    const cacheBuster = `t=${Date.now()}`;
    player.src = url.includes('?') ? `${url}&${cacheBuster}` : `${url}?${cacheBuster}`;
    player.load();
    $('downloadBtn').href = `/api/download/${filename}`;
    $('outputEmpty').style.display = 'none';
    $('previewArea').style.display = 'flex';
    if ($('finetuneArea')) $('finetuneArea').style.display = 'block';
    player.play().catch(() => {});
}

async function applyFinetuneAndRender() {
    const overlayText = ($('overlayTextInput') ? $('overlayTextInput').value : '').trim();
    const textOverlay = overlayText ? {
        text: overlayText,
        position: $('overlayPositionSelect').value,
        color: $('overlayColorSelect').value,
        font_size: parseInt($('overlayFontSize').value, 10)
    } : null;

    const payload = buildRenderPayload('final');
    payload.text_overlay = textOverlay;
    payload.audio_volume = $('audioVolume') ? parseFloat($('audioVolume').value) : 1.0;
    payload.audio_fade_in = $('audioFadeIn') ? parseFloat($('audioFadeIn').value) : 0.0;
    payload.audio_fade_out = 0.8;

    startRenderWithPayload(payload);
}

function showResult(data) {
    const isPreview = data.kind === 'preview';
    $('previewTitle').innerText = isPreview
        ? 'Quick preview (480p) — happy with it? Render the final.'
        : 'Finished video';
    $('resultMeta').innerText =
        `quality ${data.quality} · seed ${data.seed} · rendered ${new Date().toLocaleTimeString()}`;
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
    const row = document.createElement('div');
    row.className = 'history-row';
    const dotClass = {
        completed: 'ok', failed: 'err', canceled: 'warn', processing: 'run',
    }[render.status] || 'warn';
    const when = render.created_at
        ? new Date(render.created_at).toLocaleString() : '';
    const kindLabel = render.kind === 'preview'
        ? 'preview' : (render.quality || 'final');
    row.innerHTML = `
        <span class="h-dot ${dotClass}" title="${escapeHtml(render.status)}"></span>
        <div class="h-main">
            <span class="h-kind">${escapeHtml(kindLabel)}</span>
            <span class="h-meta">${escapeHtml(when)}${render.seed != null ? ` · seed ${render.seed}` : ''}</span>
        </div>
        <div class="h-actions"></div>`;
    const actions = row.querySelector('.h-actions');
    if (render.status === 'completed' && render.result && render.result.filename) {
        const playBtn = document.createElement('button');
        playBtn.className = 'icon-btn';
        playBtn.title = 'Play in output monitor';
        playBtn.innerHTML = icon('play');
        playBtn.addEventListener('click', () => {
            playExport(render.result.filename);
            $('previewArea').scrollIntoView({ behavior: 'smooth', block: 'center' });
        });
        const dlLink = document.createElement('a');
        dlLink.className = 'icon-btn';
        dlLink.title = 'Download MP4';
        dlLink.innerHTML = icon('download');
        dlLink.href = `/api/download/${render.result.filename}`;
        dlLink.setAttribute('download', '');
        actions.append(playBtn, dlLink);
    } else if (render.status === 'failed' && render.error) {
        const err = document.createElement('span');
        err.className = 'h-error';
        err.title = render.error;
        err.innerText = render.error;
        actions.appendChild(err);
    }
    return row;
}

// Auth ----------------------------------------------------------------------
let authMode = 'login';   // 'login' | 'register'
let currentUser = null;

async function initAuth() {
    try {
        const res = await fetch('/api/auth/me');
        if (res.ok) currentUser = (await res.json()).email;
    } catch (err) { /* anonymous */ }
    renderAuthArea();
}

function renderAuthArea() {
    const area = $('authArea');
    area.innerHTML = '';
    if (currentUser) {
        const chip = document.createElement('span');
        chip.className = 'user-chip';
        chip.innerHTML = `${icon('user')} ${escapeHtml(currentUser)}`;
        const outBtn = document.createElement('button');
        outBtn.className = 'btn btn-ghost btn-sm';
        outBtn.innerHTML = `${icon('logout')} Sign out`;
        outBtn.addEventListener('click', signOut);
        area.append(chip, outBtn);
    } else {
        const inBtn = document.createElement('button');
        inBtn.className = 'btn btn-soft btn-sm';
        inBtn.innerHTML = `${icon('user')} Sign in`;
        inBtn.addEventListener('click', openAuthModal);
        area.appendChild(inBtn);
    }
}

function openAuthModal() {
    authMode = 'login';
    updateAuthModalMode();
    $('authError').style.display = 'none';
    $('authModal').style.display = 'flex';
    $('authEmail').focus();
}

function closeAuthModal() {
    $('authModal').style.display = 'none';
}

function toggleAuthMode() {
    authMode = authMode === 'login' ? 'register' : 'login';
    updateAuthModalMode();
}

function updateAuthModalMode() {
    const login = authMode === 'login';
    $('authModalTitle').innerText = login ? 'Sign in' : 'Create account';
    $('authSubmitBtn').innerText = login ? 'Sign in' : 'Create account';
    $('authSwitchBtn').innerText = login
        ? 'New here? Create an account' : 'Have an account? Sign in';
}

async function submitAuth() {
    const errEl = $('authError');
    errEl.style.display = 'none';
    try {
        const res = await fetch(`/api/auth/${authMode}`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({
                email: $('authEmail').value.trim(),
                password: $('authPassword').value,
            }),
        });
        const data = await res.json();
        if (!res.ok) {
            const detail = Array.isArray(data.detail)
                ? data.detail.map((d) => d.msg).join('; ') : data.detail;
            throw new Error(detail || 'Authentication failed.');
        }
        currentUser = data.email;
        $('authPassword').value = '';
        closeAuthModal();
        renderAuthArea();
        loadGallery();
        loadProjects();
    } catch (err) {
        errEl.innerText = err.message;
        errEl.style.display = 'block';
    }
}

async function signOut() {
    try {
        await fetch('/api/auth/logout', { method: 'POST' });
    } catch (err) { /* cookie clear is best-effort */ }
    currentUser = null;
    state.currentProjectId = null;
    renderAuthArea();
    loadGallery();
    loadProjects();
}

// Projects ------------------------------------------------------------------
function captureProjectState() {
    return {
        audio: state.audio,
        videos: state.videos,
        beats: state.beats,
        detectedBeats: state.detectedBeats,
        candidates: state.candidates,
        bpm: state.bpm,
        duration: state.duration,
        segmentClips: state.segmentClips,
        settings: {
            preset: $('beatPreset').value,
            minInterval: $('minInterval').value,
            transitionType: $('transitionType').value,
            transitionDuration: $('transitionDuration').value,
            aspectRatio: $('aspectRatioSelect').value,
            colorFilter: $('colorFilterSelect').value,
            beatEffect: $('beatEffectSelect').value,
            speedRamp: $('speedRampCheck').checked,
            smartSelection: $('smartSelectCheck').checked,
            quality: $('qualitySelect').value,
            seed: $('seedInput').value,
        },
    };
}

function applyProjectState(saved) {
    state.audio = saved.audio || null;
    state.videos = saved.videos || [];
    state.beats = saved.beats || [];
    state.detectedBeats = saved.detectedBeats || [];
    state.candidates = saved.candidates || [];
    state.bpm = saved.bpm || 0;
    state.duration = saved.duration || 0;
    state.segmentClips = saved.segmentClips
        || new Array(Math.max(0, state.beats.length - 1)).fill(null);

    const s = saved.settings || {};
    if (s.preset) selectCutPreset(s.preset);
    if (s.minInterval) {
        $('minInterval').value = s.minInterval;
        updateMinIntervalVal(s.minInterval);
    }
    if (s.transitionType) selectTransition(s.transitionType);
    if (s.transitionDuration) {
        $('transitionDuration').value = s.transitionDuration;
        $('transDurVal').innerText = `${s.transitionDuration}s`;
    }
    if (s.aspectRatio) $('aspectRatioSelect').value = s.aspectRatio;
    if (s.colorFilter) $('colorFilterSelect').value = s.colorFilter;
    if (s.beatEffect) $('beatEffectSelect').value = s.beatEffect;
    $('speedRampCheck').checked = !!s.speedRamp;
    $('smartSelectCheck').checked = s.smartSelection !== false;
    if (s.quality) $('qualitySelect').value = s.quality;
    $('seedInput').value = s.seed || '';

    if (state.audio) {
        $('audioStatus').innerText = `✓ ${state.audio.original_name}`;
        const preview = $('audioPreview');
        preview.src = `/uploads/${state.audio.filename}`;
        preview.style.display = 'block';
    }
    $('videosStatus').innerText = `✓ ${state.videos.length} clips loaded`;
    renderClipsGrid();
    checkReadyToAnalyze();

    if (state.beats.length >= 2) {
        $('bpmVal').innerText = state.bpm;
        $('durationVal').innerText = `${state.duration}s`;
        $('beatResults').style.display = 'flex';
        loadWaveform().then(() => refreshBeatUI());
    }
    checkReadyToRender();
}

async function saveProject() {
    const nameInput = $('projectNameInput');
    const name = nameInput.value.trim() || 'Untitled project';
    nameInput.value = name;
    const body = JSON.stringify({ name, state: captureProjectState() });
    const headers = { 'Content-Type': 'application/json' };
    try {
        const url = state.currentProjectId
            ? `/api/projects/${state.currentProjectId}` : '/api/projects';
        const res = await fetch(url, {
            method: state.currentProjectId ? 'PUT' : 'POST', headers, body,
        });
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Save failed.');
        state.currentProjectId = data.id;
        loadProjects();
    } catch (err) {
        alert(`Could not save project: ${err.message}`);
    }
}

async function loadProjects() {
    try {
        const res = await fetch('/api/projects');
        if (!res.ok) return;
        const data = await res.json();
        const projects = data.projects || [];
        $('projectsEmpty').style.display = projects.length ? 'none' : 'block';
        const list = $('projectsList');
        list.innerHTML = '';
        projects.forEach((p) => list.appendChild(projectRow(p)));
    } catch (err) {
        console.error('Projects load error:', err);
    }
}

function projectRow(project) {
    const row = document.createElement('div');
    row.className = 'history-row';
    const when = project.updated_at
        ? new Date(project.updated_at).toLocaleString() : '';
    row.innerHTML = `
        <span class="h-dot ${project.id === state.currentProjectId ? 'run' : 'ok'}"></span>
        <div class="h-main">
            <span class="h-kind">${escapeHtml(project.name)}</span>
            <span class="h-meta">${escapeHtml(when)}</span>
        </div>
        <div class="h-actions"></div>`;
    const actions = row.querySelector('.h-actions');

    const openBtn = document.createElement('button');
    openBtn.className = 'icon-btn';
    openBtn.title = 'Open project';
    openBtn.innerHTML = icon('folder');
    openBtn.addEventListener('click', () => openProject(project.id));

    const delBtn = document.createElement('button');
    delBtn.className = 'icon-btn danger';
    delBtn.title = 'Delete project';
    delBtn.innerHTML = icon('trash');
    delBtn.addEventListener('click', async () => {
        if (!confirm(`Delete project "${project.name}"?`)) return;
        await fetch(`/api/projects/${project.id}`, { method: 'DELETE' });
        if (state.currentProjectId === project.id) state.currentProjectId = null;
        loadProjects();
    });

    actions.append(openBtn, delBtn);
    return row;
}

async function openProject(projectId) {
    try {
        const res = await fetch(`/api/projects/${projectId}`);
        const data = await res.json();
        if (!res.ok) throw new Error(data.detail || 'Load failed.');
        state.currentProjectId = data.id;
        $('projectNameInput').value = data.name;
        applyProjectState(data.state || {});
        loadProjects();
    } catch (err) {
        alert(`Could not open project: ${err.message}`);
    }
}
