let uploadedAudio = null;
let uploadedVideos = [];
let detectedBeats = [];
let currentBpm = 0;
let trackDuration = 0;
let activeTaskId = null;
let pollInterval = null;

// Initialize Drag & Drop and Event Listeners
document.addEventListener('DOMContentLoaded', () => {
    setupDragAndDrop();
    document.getElementById('audioFileInput').addEventListener('change', handleAudioSelect);
    document.getElementById('videosFileInput').addEventListener('change', handleVideosSelect);
});

function setupDragAndDrop() {
    const audioZone = document.getElementById('audioDropZone');
    const videosZone = document.getElementById('videosDropZone');

    ['dragenter', 'dragover', 'dragleave', 'drop'].forEach(eventName => {
        audioZone.addEventListener(eventName, preventDefaults, false);
        videosZone.addEventListener(eventName, preventDefaults, false);
    });

    ['dragenter', 'dragover'].forEach(eventName => {
        audioZone.addEventListener(eventName, () => audioZone.classList.add('dragover'), false);
        videosZone.addEventListener(eventName, () => videosZone.classList.add('dragover'), false);
    });

    ['dragleave', 'drop'].forEach(eventName => {
        audioZone.addEventListener(eventName, () => audioZone.classList.remove('dragover'), false);
        videosZone.addEventListener(eventName, () => videosZone.classList.remove('dragover'), false);
    });

    audioZone.addEventListener('drop', (e) => {
        const files = e.dataTransfer.files;
        if (files.length > 0) {
            handleAudioFile(files[0]);
        }
    });

    videosZone.addEventListener('drop', (e) => {
        const files = Array.from(e.dataTransfer.files);
        if (files.length > 0) {
            uploadVideosFiles(files);
        }
    });
}

function preventDefaults(e) {
    e.preventDefault();
    e.stopPropagation();
}

function selectCutPreset(presetKey) {
    document.querySelectorAll('.preset-btn').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.preset === presetKey);
    });
    document.getElementById('beatPreset').value = presetKey;

    const intervalInput = document.getElementById('minInterval');
    if (presetKey === 'fixed_2s') {
        intervalInput.value = 2.0;
    } else if (presetKey === 'fixed_3s') {
        intervalInput.value = 3.0;
    } else if (presetKey === 'fast') {
        intervalInput.value = 1.0;
    }
    updateMinIntervalVal(intervalInput.value);
}

function updateMinIntervalVal(val) {
    document.getElementById('minIntervalVal').innerText = `${val}s`;
}

function selectTransition(transKey) {
    document.querySelectorAll('.trans-btn').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.trans === transKey);
    });
    document.getElementById('transitionType').value = transKey;
}

async function handleAudioSelect(e) {
    const file = e.target.files[0];
    if (file) handleAudioFile(file);
}

async function handleAudioFile(file) {
    const statusEl = document.getElementById('audioStatus');
    statusEl.innerText = `Uploading and processing ${file.name}...`;

    const formData = new FormData();
    formData.append('audio', file);

    try {
        const res = await fetch('/api/upload', {
            method: 'POST',
            body: formData
        });
        const data = await res.json();
        
        if (data.status === 'success' && data.audio) {
            uploadedAudio = data.audio;
            statusEl.innerText = `✓ ${data.audio.original_name}`;
            
            const preview = document.getElementById('audioPreview');
            preview.src = `/uploads/${data.audio.filename}`;
            preview.style.display = 'block';

            checkReadyToAnalyze();
        } else {
            statusEl.innerText = 'Upload failed.';
        }
    } catch (err) {
        console.error('Audio upload error:', err);
        statusEl.innerText = 'Upload error.';
    }
}

async function handleVideosSelect(e) {
    const files = Array.from(e.target.files);
    if (files.length > 0) uploadVideosFiles(files);
}

async function uploadVideosFiles(files) {
    const statusEl = document.getElementById('videosStatus');
    statusEl.innerText = `Uploading ${files.length} video clips...`;

    const formData = new FormData();
    files.forEach(f => formData.append('videos', f));

    try {
        const res = await fetch('/api/upload', {
            method: 'POST',
            body: formData
        });
        const data = await res.json();

        if (data.status === 'success' && data.videos) {
            uploadedVideos.push(...data.videos);
            statusEl.innerText = `✓ ${uploadedVideos.length} clips uploaded`;
            renderClipsGrid();
            checkReadyToAnalyze();
        }
    } catch (err) {
        console.error('Videos upload error:', err);
        statusEl.innerText = 'Upload error.';
    }
}

function renderClipsGrid() {
    const grid = document.getElementById('clipsGrid');
    const container = document.getElementById('uploadedClipsList');
    document.getElementById('clipsCount').innerText = uploadedVideos.length;
    
    grid.innerHTML = '';
    uploadedVideos.forEach((v, index) => {
        const chip = document.createElement('div');
        chip.className = 'clip-card-chip';

        chip.innerHTML = `
            <div style="display: flex; align-items: center; gap: 6px; overflow: hidden;">
                <span>🎬</span>
                <span style="font-size: 12px; font-weight: 600; color: #ffffff; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; max-width: 120px;">
                    ${v.original_name}
                </span>
            </div>
            <div style="display: flex; align-items: center; gap: 4px;">
                <button class="btn btn-secondary" style="font-size: 10px; padding: 4px 8px;" title="Extract Audio Track" onclick="extractAudioFromClip('${v.filename}')">
                    🎵 Use Audio
                </button>
                <button class="btn btn-secondary" style="font-size: 10px; padding: 4px 8px; color: #ef4444;" title="Remove Clip" onclick="removeVideoClip(${index})">
                    ✕
                </button>
            </div>
        `;
        grid.appendChild(chip);
    });
    
    container.style.display = uploadedVideos.length > 0 ? 'block' : 'none';
}

function removeVideoClip(index) {
    uploadedVideos.splice(index, 1);
    document.getElementById('videosStatus').innerText = `✓ ${uploadedVideos.length} clips loaded`;
    renderClipsGrid();
    checkReadyToAnalyze();
}

async function extractAudioFromClip(videoFilename) {
    const statusEl = document.getElementById('audioStatus');
    statusEl.innerText = `Extracting audio track from video...`;

    const formData = new FormData();
    formData.append('video_filename', videoFilename);

    try {
        const res = await fetch('/api/extract-audio', {
            method: 'POST',
            body: formData
        });
        const data = await res.json();

        if (data.status === 'success' && data.audio) {
            uploadedAudio = data.audio;
            statusEl.innerText = `✓ Extracted from ${videoFilename}`;
            
            const preview = document.getElementById('audioPreview');
            preview.src = `/uploads/${data.audio.filename}`;
            preview.style.display = 'block';

            checkReadyToAnalyze();
            analyzeAudioBeats();
        } else {
            alert('Failed to extract audio from video clip.');
        }
    } catch (err) {
        console.error('Audio extraction error:', err);
        alert('Could not extract audio track.');
    }
}

function checkReadyToAnalyze() {
    const btn = document.getElementById('analyzeBtn');
    if (uploadedAudio && uploadedVideos.length > 0) {
        btn.disabled = false;
    }
}

async function analyzeAudioBeats() {
    if (!uploadedAudio) return;

    const btn = document.getElementById('analyzeBtn');
    btn.disabled = true;
    btn.innerText = '⏳ Analyzing Onset Beats & Rhythm...';

    const minInterval = parseFloat(document.getElementById('minInterval').value);

    const formData = new FormData();
    formData.append('audio_filename', uploadedAudio.filename);
    formData.append('min_interval', minInterval);

    try {
        const res = await fetch('/api/analyze-audio', {
            method: 'POST',
            body: formData
        });
        const data = await res.json();

        detectedBeats = data.beat_times || [];
        currentBpm = data.bpm || 120;
        trackDuration = data.duration || 30;

        document.getElementById('bpmVal').innerText = currentBpm;
        document.getElementById('durationVal').innerText = `${trackDuration}s`;
        document.getElementById('cutsCount').innerText = `${Math.max(0, detectedBeats.length - 1)} cuts`;
        
        renderTimelineVisualizer();
        renderSegmentsManager();

        document.getElementById('beatResults').style.display = 'flex';
        document.getElementById('renderBtn').disabled = false;

    } catch (err) {
        console.error('Beat analysis error:', err);
        alert('Beat analysis failed. Try again.');
    } finally {
        btn.disabled = false;
        btn.innerText = '🔍 Re-Detect Onset & Beat Timestamps';
    }
}

function renderTimelineVisualizer() {
    const audioTrack = document.getElementById('audioTimelineTrack');
    const videoTrack = document.getElementById('videoTimelineTrack');

    audioTrack.innerHTML = '';
    videoTrack.innerHTML = '';

    if (!trackDuration || trackDuration <= 0) return;

    detectedBeats.forEach(t => {
        const pct = (t / trackDuration) * 100;
        const marker = document.createElement('div');
        marker.className = 'beat-marker';
        marker.style.left = `${pct}%`;
        marker.title = `Cut at ${t}s`;
        audioTrack.appendChild(marker);
    });

    const colors = [
        'linear-gradient(135deg, rgba(139, 92, 246, 0.8), rgba(99, 102, 241, 0.8))',
        'linear-gradient(135deg, rgba(56, 189, 248, 0.8), rgba(59, 130, 246, 0.8))',
        'linear-gradient(135deg, rgba(236, 72, 153, 0.8), rgba(244, 63, 94, 0.8))',
        'linear-gradient(135deg, rgba(16, 185, 129, 0.8), rgba(5, 150, 105, 0.8))'
    ];

    for (let i = 0; i < detectedBeats.length - 1; i++) {
        const t1 = detectedBeats[i];
        const t2 = detectedBeats[i + 1];
        const startPct = (t1 / trackDuration) * 100;
        const widthPct = ((t2 - t1) / trackDuration) * 100;

        const clipBlock = document.createElement('div');
        clipBlock.className = 'timeline-clip-block';
        clipBlock.style.left = `${startPct}%`;
        clipBlock.style.width = `${widthPct}%`;
        clipBlock.style.background = colors[i % colors.length];
        clipBlock.innerText = `Cut #${i + 1}`;

        videoTrack.appendChild(clipBlock);
    }
}

function renderSegmentsManager() {
    const grid = document.getElementById('segmentsManagerGrid');
    if (!grid || detectedBeats.length < 2) return;

    grid.innerHTML = '';
    for (let i = 0; i < detectedBeats.length - 1; i++) {
        const chip = document.createElement('div');
        chip.className = 'segment-edit-chip';

        let optionsHtml = '';
        uploadedVideos.forEach((v, vIdx) => {
            const isSelected = (i % uploadedVideos.length) === vIdx;
            optionsHtml += `<option value="${vIdx}" ${isSelected ? 'selected' : ''}>${v.original_name}</option>`;
        });

        chip.innerHTML = `
            <span class="segment-chip-title">Cut #${i + 1} (${detectedBeats[i]}s - ${detectedBeats[i+1]}s)</span>
            <select class="form-select segment-select" data-segindex="${i}">
                ${optionsHtml}
            </select>
        `;
        grid.appendChild(chip);
    }
}

async function startRender() {
    if (!uploadedAudio || uploadedVideos.length === 0 || detectedBeats.length < 2) {
        alert('Please ensure audio, video clips, and beat analysis are complete.');
        return;
    }

    const renderBtn = document.getElementById('renderBtn');
    renderBtn.disabled = true;

    const progressArea = document.getElementById('progressArea');
    progressArea.style.display = 'flex';
    updateProgressBar(0, 'Initializing video engine...');

    document.getElementById('previewArea').style.display = 'none';

    const reqData = {
        audio_filename: uploadedAudio.filename,
        video_filenames: uploadedVideos.map(v => v.filename),
        beat_times: detectedBeats,
        transition_type: document.getElementById('transitionType').value,
        transition_duration: parseFloat(document.getElementById('transitionDuration').value),
        aspect_ratio: document.getElementById('aspectRatioSelect').value,
        color_filter: document.getElementById('colorFilterSelect').value,
        randomize_clips: true
    };

    try {
        const res = await fetch('/api/render', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(reqData)
        });
        const data = await res.json();

        if (data.status === 'started' || data.status === 'queued') {
            activeTaskId = data.task_id;
            pollStatus();
        } else {
            alert('Failed to start render task.');
            renderBtn.disabled = false;
        }
    } catch (err) {
        console.error('Start render error:', err);
        alert('Could not launch video rendering.');
        renderBtn.disabled = false;
    }
}

async function applyFinetuneAndRender() {
    if (!uploadedAudio || uploadedVideos.length === 0 || detectedBeats.length < 2) return;

    const applyBtn = document.getElementById('applyFinetuneBtn');
    applyBtn.disabled = true;

    const progressArea = document.getElementById('progressArea');
    progressArea.style.display = 'flex';
    updateProgressBar(0, 'Applying finetuned edits & overlays...');

    const segmentSelects = document.querySelectorAll('.segment-select');
    const segmentClips = Array.from(segmentSelects).map(sel => parseInt(sel.value, 10));

    const overlayText = document.getElementById('overlayTextInput').value.trim();
    const textOverlay = overlayText ? {
        text: overlayText,
        position: document.getElementById('overlayPositionSelect').value,
        color: document.getElementById('overlayColorSelect').value,
        font_size: parseInt(document.getElementById('overlayFontSize').value, 10)
    } : null;

    const reqData = {
        audio_filename: uploadedAudio.filename,
        video_filenames: uploadedVideos.map(v => v.filename),
        beat_times: detectedBeats,
        transition_type: document.getElementById('transitionType').value,
        transition_duration: parseFloat(document.getElementById('transitionDuration').value),
        aspect_ratio: document.getElementById('aspectRatioSelect').value,
        color_filter: document.getElementById('colorFilterSelect').value,
        randomize_clips: false,
        segment_clips: segmentClips,
        text_overlay: textOverlay,
        audio_volume: parseFloat(document.getElementById('audioVolume').value),
        audio_fade_in: parseFloat(document.getElementById('audioFadeIn').value),
        audio_fade_out: 0.8
    };

    try {
        const res = await fetch('/api/render', {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify(reqData)
        });
        const data = await res.json();

        if (data.status === 'started' || data.status === 'queued') {
            activeTaskId = data.task_id;
            pollStatus();
        } else {
            alert('Failed to launch re-render task.');
            applyBtn.disabled = false;
        }
    } catch (err) {
        console.error('Finetune render error:', err);
        alert('Could not process finetune render.');
        applyBtn.disabled = false;
    }
}

function pollStatus() {
    if (!activeTaskId) return;

    pollInterval = setInterval(async () => {
        try {
            const res = await fetch(`/api/status/${activeTaskId}`);
            const data = await res.json();

            updateProgressBar(data.progress || 0, data.status_message || 'Processing video...');

            if (data.status === 'completed') {
                clearInterval(pollInterval);
                document.getElementById('renderBtn').disabled = false;
                document.getElementById('applyFinetuneBtn').disabled = false;
                
                if (data.result && data.result.filename) {
                    showPreview(data.result.filename);
                }
            } else if (data.status === 'failed') {
                clearInterval(pollInterval);
                document.getElementById('renderBtn').disabled = false;
                document.getElementById('applyFinetuneBtn').disabled = false;
                alert(`Render failed: ${data.error}`);
            }
        } catch (err) {
            console.error('Status poll error:', err);
        }
    }, 1000);
}

function updateProgressBar(pct, msg) {
    document.getElementById('progressBar').style.width = `${pct}%`;
    document.getElementById('progressPct').innerText = `${Math.round(pct)}%`;
    document.getElementById('progressText').innerText = msg;
}

function showPreview(filename) {
    const previewArea = document.getElementById('previewArea');
    const player = document.getElementById('outputVideoPlayer');
    const downloadBtn = document.getElementById('downloadBtn');

    player.src = `/api/preview/${filename}`;
    downloadBtn.href = `/api/download/${filename}`;
    
    previewArea.style.display = 'flex';
    document.getElementById('finetuneCard').style.display = 'flex';
    player.play().catch(() => {});
}
