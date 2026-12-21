(() => {
    'use strict';

    const $ = (id) => document.getElementById(id);

    const ICON_PLAY = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5v13a1 1 0 0 0 1.52.85l10.4-6.5a1 1 0 0 0 0-1.7L9.52 4.65A1 1 0 0 0 8 5.5z" fill="currentColor"/></svg>';
    const ICON_STOP = '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2.5" fill="currentColor"/></svg>';
    const ICON_CHART = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M5 19v-6M10 19V6M15 19v-9M20 19v-4"/></svg>';

    const state = {
        sounds: [],
        playingId: null,
        busy: false,
        analysisCache: new Map(),
        lastPlayerError: null,
    };

    function el(tag, className, text) {
        const node = document.createElement(tag);
        if (className) node.className = className;
        if (text !== undefined) node.textContent = text;
        return node;
    }

    async function api(path, options) {
        const resp = await fetch(path, options);
        let data = null;
        try {
            data = await resp.json();
        } catch (_) {
            data = null;
        }
        if (!resp.ok) {
            throw new Error((data && data.error) || `请求失败（${resp.status}）`);
        }
        return data;
    }

    let toastTimer = null;
    function toast(message, kind = 'info') {
        const node = $('toast');
        node.textContent = message;
        node.className = `toast show ${kind}`;
        clearTimeout(toastTimer);
        toastTimer = setTimeout(() => {
            node.className = 'toast';
        }, 3200);
    }

    // ---------- 声板：树莓派扬声器播放 ----------

    async function loadSounds() {
        const list = $('soundList');
        try {
            const data = await api('/api/sounds');
            state.sounds = data.sounds || [];
            renderSounds();
        } catch (err) {
            list.textContent = '';
            list.appendChild(el('p', 'empty-hint', `读取声音列表失败：${err.message}`));
            toast('读取声音列表失败', 'error');
        }
    }

    function renderSounds() {
        const list = $('soundList');
        list.textContent = '';
        if (!state.sounds.length) {
            list.appendChild(el('p', 'empty-hint', 'resources/sounds 下没有可用样本。'));
            return;
        }
        state.sounds.forEach((sound, i) => {
            const card = el('article', 'sound-card');
            card.dataset.id = sound.id;

            card.appendChild(el('div', 'sound-index', String(i + 1).padStart(2, '0')));

            const main = el('div', 'sound-main');
            const row = el('div', 'sound-title-row');
            const name = el('span', 'sound-name');
            name.appendChild(document.createTextNode('样本 '));
            name.appendChild(el('span', 'mono', sound.id));
            row.appendChild(name);
            if (typeof sound.duration_s === 'number') {
                row.appendChild(el('span', 'sound-dur', `${sound.duration_s.toFixed(2)} s`));
            }
            main.appendChild(row);
            const progress = el('div', 'sound-progress');
            progress.appendChild(el('div', 'sound-progress-fill'));
            main.appendChild(progress);
            card.appendChild(main);

            const actions = el('div', 'sound-actions');
            const playBtn = el('button', 'btn play-btn');
            playBtn.type = 'button';
            playBtn.dataset.action = 'play';
            playBtn.setAttribute('aria-label', `在树莓派扬声器播放样本 ${sound.id}`);
            playBtn.innerHTML = `<span class="btn-icon">${ICON_PLAY}</span><span class="btn-text">播放</span>`;

            const analyzeBtn = el('button', 'btn ghost analyze-btn');
            analyzeBtn.type = 'button';
            analyzeBtn.dataset.action = 'analyze';
            analyzeBtn.setAttribute('aria-label', `分析样本 ${sound.id}`);
            analyzeBtn.innerHTML = `<span class="btn-icon">${ICON_CHART}</span><span class="btn-text">分析</span>`;

            actions.appendChild(playBtn);
            actions.appendChild(analyzeBtn);
            card.appendChild(actions);
            list.appendChild(card);
        });
        syncPlayerUI();
    }

    function setPlayButton(card, isPlaying) {
        const btn = card.querySelector('.play-btn');
        if (!btn) return;
        const wantStop = isPlaying;
        if (btn.classList.contains('stop') === wantStop) return;
        btn.classList.toggle('stop', wantStop);
        btn.innerHTML = wantStop
            ? `<span class="btn-icon">${ICON_STOP}</span><span class="btn-text">停止</span>`
            : `<span class="btn-icon">${ICON_PLAY}</span><span class="btn-text">播放</span>`;
    }

    function syncPlayerUI() {
        const playingId = state.playingId;
        const cards = document.querySelectorAll('.sound-card');
        cards.forEach((card) => {
            const active = card.dataset.id === playingId;
            card.classList.toggle('playing', active);
            setPlayButton(card, active);
            const fill = card.querySelector('.sound-progress-fill');
            if (fill && !active) fill.style.width = '0%';
        });
        const chipSpeaker = $('chipSpeaker');
        chipSpeaker.classList.toggle('on', Boolean(playingId));
        $('speakerState').textContent = playingId ? `播放中 ${playingId}` : '空闲';
    }

    function applyPlayerStatus(data) {
        state.playingId = data && data.playing && data.sound_id ? data.sound_id : null;
        if (state.playingId) {
            $('loopToggle').checked = Boolean(data.loop);
        }
        syncPlayerUI();
        if (state.playingId) {
            const dur = typeof data.duration_s === 'number' && data.duration_s > 0 ? data.duration_s : 0;
            const pos = typeof data.position_s === 'number' ? data.position_s : 0;
            const pct = dur ? Math.min(100, (pos / dur) * 100) : 0;
            const card = document.querySelector(`.sound-card[data-id="${CSS.escape(state.playingId)}"]`);
            const fill = card && card.querySelector('.sound-progress-fill');
            if (fill) fill.style.width = `${pct}%`;
        }
        if (data && data.error && data.error !== state.lastPlayerError) {
            state.lastPlayerError = data.error;
            toast(`扬声器错误：${data.error}`, 'error');
        } else if (data && !data.error) {
            state.lastPlayerError = null;
        }
    }

    async function requestPlay(soundId, loop) {
        if (state.busy) return;
        state.busy = true;
        try {
            const data = await api('/api/play', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ sound_id: soundId, loop }),
            });
            applyPlayerStatus(data);
        } catch (err) {
            toast(err.message || '播放失败', 'error');
        } finally {
            state.busy = false;
        }
    }

    async function stopPlayback() {
        if (state.busy) return;
        state.busy = true;
        try {
            const data = await api('/api/stop', { method: 'POST' });
            applyPlayerStatus(data);
        } catch (err) {
            toast(err.message || '停止失败', 'error');
        } finally {
            state.busy = false;
        }
    }

    $('soundList').addEventListener('click', (event) => {
        const btn = event.target.closest('button[data-action]');
        if (!btn) return;
        const card = btn.closest('.sound-card');
        if (!card) return;
        const soundId = card.dataset.id;
        if (btn.dataset.action === 'play') {
            if (state.playingId === soundId) stopPlayback();
            else requestPlay(soundId, $('loopToggle').checked);
        } else if (btn.dataset.action === 'analyze') {
            analyzeSound(soundId);
        }
    });

    $('loopToggle').addEventListener('change', (event) => {
        if (state.playingId) {
            requestPlay(state.playingId, event.target.checked);
        }
    });

    // ---------- 状态轮询 ----------

    let pollTimer = null;

    function setServerChip(online) {
        $('chipServer').classList.toggle('offline', !online);
        $('chipServer').classList.toggle('on', online);
        $('serverState').textContent = online ? '在线' : '离线';
    }

    async function pollStatus() {
        try {
            const data = await api('/api/status');
            setServerChip(true);
            applyPlayerStatus(data);
        } catch (_) {
            setServerChip(false);
        }
        clearTimeout(pollTimer);
        pollTimer = setTimeout(pollStatus, state.playingId ? 400 : 2000);
    }

    // ---------- 参考分析 ----------

    function renderSegmentItem(seg, offsetMs = 0) {
        const item = el('div', 'segment-item');
        const head = el('div', 'segment-head');
        const f = seg.features;
        const startMs = seg.start_ms + offsetMs;
        const endMs = seg.end_ms + offsetMs;
        head.appendChild(el('span', 'segment-time', `${(startMs / 1000).toFixed(2)}–${(endMs / 1000).toFixed(2)}s`));
        head.appendChild(el('span', `type-badge ${seg.type}`, seg.type_label));
        head.appendChild(el('span', 'segment-meta',
            `${Math.round(seg.duration_ms)}ms · 置信 ${seg.type_confidence.toFixed(2)} · 主频 ${(f.dominant_hz / 1000).toFixed(1)}kHz`));
        item.appendChild(head);
        item.appendChild(el('div', 'segment-reason', seg.type_reason));
        return item;
    }

    function renderSummary(summary) {
        const wrap = el('div', 'analysis-summary');
        const main = el('div', 'summary-main');
        main.appendChild(el('span', `state-badge ${summary.state}`, summary.state_label));

        const conf = el('div', 'confidence-wrap');
        const pct = Math.round(summary.state_confidence * 100);
        conf.appendChild(el('span', 'confidence-text', `参考置信度 ${pct}%`));
        const track = el('div', 'confidence-track');
        const fill = el('div', 'confidence-fill');
        fill.style.width = `${pct}%`;
        track.appendChild(fill);
        conf.appendChild(track);
        main.appendChild(conf);

        wrap.appendChild(main);
        wrap.appendChild(el('p', 'summary-desc', summary.state_desc));
        wrap.appendChild(el('p', 'summary-explain', summary.explanation));
        return wrap;
    }

    function renderTimeline(segments, durationS) {
        const bar = el('div', 'timeline');
        const total = Math.max(durationS, 0.01) * 1000;
        segments.forEach((seg) => {
            const node = el('div', `timeline-seg ${seg.type}`);
            node.style.left = `${(seg.start_ms / total) * 100}%`;
            node.style.width = `${Math.max(((seg.end_ms - seg.start_ms) / total) * 100, 0.4)}%`;
            node.title = `${(seg.start_ms / 1000).toFixed(2)}–${(seg.end_ms / 1000).toFixed(2)}s ${seg.type_label}`;
            bar.appendChild(node);
        });
        return bar;
    }

    function renderAnalysis(result, soundId) {
        const body = $('analysisBody');
        body.textContent = '';
        $('analysisSub').textContent = `样本 ${soundId} · ${result.duration_s.toFixed(2)} s · ${result.n_segments} 个片段`;
        body.appendChild(renderSummary(result.summary));

        if (result.windows.length > 1) {
            const row = el('div', 'window-row');
            result.windows.forEach((w) => {
                row.appendChild(el('span', 'window-chip',
                    `${(w.start_ms / 1000).toFixed(1)}–${(w.end_ms / 1000).toFixed(1)}s ${w.state_label} ${Math.round(w.confidence * 100)}%`));
            });
            body.appendChild(row);
        }

        body.appendChild(renderTimeline(result.segments, result.duration_s));

        const list = el('div', 'segment-list');
        if (!result.segments.length) {
            list.appendChild(el('p', 'empty-hint', '未检测到明显的叫声片段。'));
        } else {
            result.segments.forEach((seg) => list.appendChild(renderSegmentItem(seg)));
        }
        body.appendChild(list);
        body.appendChild(el('p', 'disclaimer', result.disclaimer));
    }

    async function analyzeSound(soundId) {
        const body = $('analysisBody');
        if (state.analysisCache.has(soundId)) {
            renderAnalysis(state.analysisCache.get(soundId), soundId);
            $('analysisPanel').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
            return;
        }
        $('analysisSub').textContent = `样本 ${soundId} · 分析中…`;
        body.textContent = '';
        body.appendChild(el('p', 'empty-hint', '正在分析，请稍候…'));
        $('analysisPanel').scrollIntoView({ behavior: 'smooth', block: 'nearest' });
        try {
            const data = await api(`/api/analyze?sound_id=${encodeURIComponent(soundId)}`);
            state.analysisCache.set(soundId, data);
            renderAnalysis(data, soundId);
        } catch (err) {
            $('analysisSub').textContent = `样本 ${soundId}`;
            body.textContent = '';
            body.appendChild(el('p', 'empty-hint', `分析失败：${err.message}`));
            toast(err.message || '分析失败', 'error');
        }
    }

    // ---------- 麦克风监听：树莓派 → 浏览器 ----------

    const SCOPE_COLS = 110;

    const monitor = {
        active: false,
        ws: null,
        ctx: null,
        gain: null,
        streamRate: 48000,
        nextTime: 0,
        cols: new Float32Array(SCOPE_COLS),
        rafId: 0,
        liveCount: 0,
    };

    function resizeCanvas() {
        const canvas = $('scopeCanvas');
        const rect = canvas.getBoundingClientRect();
        const dpr = window.devicePixelRatio || 1;
        const w = Math.max(1, Math.round(rect.width * dpr));
        const h = Math.max(1, Math.round(rect.height * dpr));
        if (canvas.width !== w || canvas.height !== h) {
            canvas.width = w;
            canvas.height = h;
        }
        if (!monitor.rafId) drawScope();
    }

    function drawScope() {
        monitor.rafId = 0;
        const canvas = $('scopeCanvas');
        const ctx2d = canvas.getContext('2d');
        if (!ctx2d) return;
        const dpr = window.devicePixelRatio || 1;
        const w = canvas.width / dpr;
        const h = canvas.height / dpr;
        ctx2d.setTransform(dpr, 0, 0, dpr, 0, 0);
        ctx2d.clearRect(0, 0, w, h);

        const mid = h / 2;
        ctx2d.strokeStyle = 'rgba(125, 211, 252, 0.14)';
        ctx2d.lineWidth = 1;
        ctx2d.beginPath();
        ctx2d.moveTo(0, mid + 0.5);
        ctx2d.lineTo(w, mid + 0.5);
        ctx2d.stroke();

        const cols = monitor.cols;
        const n = cols.length;
        const barW = w / n;
        let anyVisible = false;

        if (!monitor.active) {
            for (let i = 0; i < n; i++) {
                cols[i] *= 0.88;
                if (cols[i] < 0.0015) cols[i] = 0;
            }
        }

        for (let i = 0; i < n; i++) {
            const amp = cols[i];
            if (amp <= 0.0015) continue;
            anyVisible = true;
            const x = i * barW + barW / 2;
            const half = Math.max(1.5, amp * h * 0.46);
            const alpha = 0.3 + Math.min(0.7, amp * 2.2);
            ctx2d.strokeStyle = `rgba(45, 212, 191, ${alpha.toFixed(3)})`;
            ctx2d.lineWidth = Math.max(1.6, barW * 0.46);
            ctx2d.lineCap = 'round';
            ctx2d.beginPath();
            ctx2d.moveTo(x, mid - half);
            ctx2d.lineTo(x, mid + half);
            ctx2d.stroke();
        }

        if (monitor.active || anyVisible) {
            monitor.rafId = requestAnimationFrame(drawScope);
        }
    }

    function updateScopeFromChunk(pcm) {
        let peak = 0;
        let sum = 0;
        for (let i = 0; i < pcm.length; i++) {
            const v = pcm[i] / 32768;
            const a = Math.abs(v);
            if (a > peak) peak = a;
            sum += v * v;
        }
        const rms = Math.sqrt(sum / pcm.length);
        const cols = monitor.cols;
        cols.copyWithin(0, 1);
        cols[cols.length - 1] = peak;

        const db = rms > 1e-6 ? 20 * Math.log10(rms) : -100;
        const pct = Math.max(0, Math.min(1, (db + 60) / 60));
        const fill = $('levelFill');
        fill.style.width = `${(pct * 100).toFixed(1)}%`;
        fill.style.background = pct > 0.85 ? '#f87171' : pct > 0.65 ? '#fbbf24' : '#2dd4bf';
        $('levelValue').textContent = db <= -60 ? '-∞ dB' : `${db.toFixed(1)} dB`;
    }

    function schedulePcm(pcm) {
        const ctx = monitor.ctx;
        if (!ctx || ctx.state !== 'running') return;
        const now = ctx.currentTime;
        if (monitor.nextTime < now + 0.02) {
            monitor.nextTime = now + 0.06;
        }
        if (monitor.nextTime - now > 0.8) {
            return;
        }
        const buffer = ctx.createBuffer(1, pcm.length, monitor.streamRate);
        const channel = buffer.getChannelData(0);
        for (let i = 0; i < pcm.length; i++) channel[i] = pcm[i] / 32768;
        const source = ctx.createBufferSource();
        source.buffer = buffer;
        source.connect(monitor.gain);
        source.start(monitor.nextTime);
        monitor.nextTime += buffer.duration;
    }

    function setMonitorUI(active) {
        const btn = $('monitorBtn');
        btn.classList.toggle('active', active);
        btn.querySelector('.btn-text').textContent = active ? '停止监听' : '开始监听';
        $('scopeHint').style.display = active ? 'none' : '';
        const chipMic = $('chipMic');
        chipMic.classList.toggle('on', active);
        $('micState').textContent = active ? '监听中' : '未监听';
        $('feedMeta').textContent = active
            ? ($('liveAnalyzeToggle').checked ? '监听中' : '识别已关闭')
            : '等待开启';
    }

    function clearLevelDisplay() {
        $('levelFill').style.width = '0%';
        $('levelValue').textContent = '-∞ dB';
    }

    function cleanupMonitorAudio() {
        if (monitor.ctx) {
            monitor.ctx.close().catch(() => {});
            monitor.ctx = null;
            monitor.gain = null;
        }
        clearLevelDisplay();
    }

    function resetLiveFeed() {
        monitor.liveCount = 0;
        const feed = $('liveFeed');
        feed.textContent = '';
        feed.appendChild(el('p', 'empty-hint', '开启监听和「实时识别」后，检测到的叫声会显示在这里。'));
    }

    function handleMicMessage(raw) {
        let msg;
        try {
            msg = JSON.parse(raw);
        } catch (_) {
            return;
        }
        if (msg.kind === 'hello') {
            monitor.streamRate = msg.sample_rate || 48000;
            $('micRate').textContent = `${(monitor.streamRate / 1000).toFixed(0)} kHz`;
        } else if (msg.kind === 'error') {
            toast(`麦克风不可用：${msg.message}`, 'error');
            stopMonitor();
        } else if (msg.kind === 'detection') {
            if ($('liveAnalyzeToggle').checked) appendLiveEvent(msg);
        }
    }

    function stopMonitor() {
        monitor.active = false;
        const ws = monitor.ws;
        monitor.ws = null;
        if (ws) {
            ws.onopen = null;
            ws.onmessage = null;
            ws.onerror = null;
            ws.onclose = null;
            try {
                ws.close();
            } catch (_) {}
        }
        cleanupMonitorAudio();
        setMonitorUI(false);
        $('liveAnalyzeToggle').disabled = false;
        cancelAnimationFrame(monitor.rafId);
        monitor.rafId = requestAnimationFrame(drawScope);
    }

    async function startMonitor() {
        if (monitor.active) return;
        const btn = $('monitorBtn');
        btn.disabled = true;
        try {
            const AudioCtx = window.AudioContext || window.webkitAudioContext;
            if (!AudioCtx) throw new Error('当前浏览器不支持 Web Audio');
            let ctx;
            try {
                ctx = new AudioCtx({ sampleRate: 48000, latencyHint: 'interactive' });
            } catch (_) {
                ctx = new AudioCtx();
            }
            await ctx.resume();
            const gain = ctx.createGain();
            gain.gain.value = Number($('volumeSlider').value) / 100;
            gain.connect(ctx.destination);
            monitor.ctx = ctx;
            monitor.gain = gain;
            monitor.nextTime = 0;
            monitor.cols.fill(0);
            resetLiveFeed();

            const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
            const ws = new WebSocket(`${proto}//${location.host}/ws/mic?analyze=1`);
            ws.binaryType = 'arraybuffer';
            monitor.ws = ws;

            ws.onopen = () => {
                if (monitor.ws !== ws) return;
                monitor.active = true;
                setMonitorUI(true);
                cancelAnimationFrame(monitor.rafId);
                monitor.rafId = requestAnimationFrame(drawScope);
            };
            ws.onmessage = (event) => {
                if (monitor.ws !== ws) return;
                if (typeof event.data === 'string') {
                    handleMicMessage(event.data);
                } else {
                    const pcm = new Int16Array(event.data);
                    schedulePcm(pcm);
                    updateScopeFromChunk(pcm);
                }
            };
            ws.onerror = () => {};
            ws.onclose = () => {
                if (monitor.ws !== ws) return;
                const wasActive = monitor.active;
                stopMonitor();
                toast(wasActive ? '麦克风连接已断开' : '无法连接麦克风服务', 'error');
            };
        } catch (err) {
            cleanupMonitorAudio();
            toast(err.message || '无法开始监听', 'error');
        } finally {
            btn.disabled = false;
        }
    }

    $('monitorBtn').addEventListener('click', () => {
        if (monitor.active) stopMonitor();
        else startMonitor();
    });

    $('volumeSlider').addEventListener('input', (event) => {
        if (monitor.gain) {
            monitor.gain.gain.value = Number(event.target.value) / 100;
        }
    });

    $('liveAnalyzeToggle').addEventListener('change', (event) => {
        if (monitor.active && monitor.ws && monitor.ws.readyState === WebSocket.OPEN) {
            try {
                monitor.ws.send('reset');
            } catch (_) {}
        }
        if (monitor.active) {
            $('feedMeta').textContent = event.target.checked ? '监听中' : '识别已关闭';
        }
    });

    function appendLiveEvent(event) {
        const feed = $('liveFeed');
        const placeholder = feed.querySelector('.empty-hint');
        if (placeholder) placeholder.remove();
        monitor.liveCount += 1;

        const res = event.result;
        const card = el('div', 'live-card');
        const head = el('div', 'live-card-head');
        head.appendChild(el('span', 'live-index', `#${monitor.liveCount}`));
        head.appendChild(el('span', 'live-time',
            `${event.utterance_start_s.toFixed(1)}–${event.utterance_end_s.toFixed(1)}s`));
        head.appendChild(el('span', `state-badge ${res.summary.state}`, res.summary.state_label));
        head.appendChild(el('span', 'confidence-text', `${Math.round(res.summary.state_confidence * 100)}%`));
        card.appendChild(head);

        const list = el('div', 'segment-list');
        res.segments.forEach((seg) => list.appendChild(renderSegmentItem({
            ...seg,
            start_ms: seg.start_ms + event.utterance_start_s * 1000,
            end_ms: seg.end_ms + event.utterance_start_s * 1000,
        })));
        card.appendChild(list);

        feed.prepend(card);
        while (feed.children.length > 6) feed.removeChild(feed.lastChild);
        $('feedMeta').textContent = `已识别 ${monitor.liveCount} 段`;
    }

    // ---------- 初始化 ----------

    window.addEventListener('resize', resizeCanvas);
    setMonitorUI(false);
    resizeCanvas();
    loadSounds();
    pollStatus();
})();
