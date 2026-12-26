(() => {
    'use strict';

    const $ = (id) => document.getElementById(id);

    const ICON_PLAY = '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M8 5.5v13a1 1 0 0 0 1.52.85l10.4-6.5a1 1 0 0 0 0-1.7L9.52 4.65A1 1 0 0 0 8 5.5z" fill="currentColor"/></svg>';
    const ICON_STOP = '<svg viewBox="0 0 24 24" aria-hidden="true"><rect x="6" y="6" width="12" height="12" rx="2.5" fill="currentColor"/></svg>';
    const ICON_CHART = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round"><path d="M5 19v-6M10 19V6M15 19v-9M20 19v-4"/></svg>';

    const state = {
        sounds: [],
        clips: [],
        clipData: null,
        clipSig: '',
        clipUnlabeledOnly: false,
        selectedClipIds: new Set(),
        playingId: null,
        browserClipId: null,
        clipAudio: null,
        busy: false,
        analysisCache: new Map(),
        lastPlayerError: null,
        activeTab: 'console',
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
        let lastKind = null;
        state.sounds.forEach((sound, i) => {
            const kind = sound.kind || 'sample';
            if (kind !== lastKind) {
                list.appendChild(el('div', 'sound-group-title', kind === 'teach' ? '教说话音频' : '叫声样本'));
                lastKind = kind;
            }
            const card = el('article', 'sound-card');
            card.dataset.id = sound.id;

            card.appendChild(el('div', 'sound-index', String(i + 1).padStart(2, '0')));

            const main = el('div', 'sound-main');
            const row = el('div', 'sound-title-row');
            const name = el('span', 'sound-name');
            if (kind === 'teach') {
                name.appendChild(el('span', 'sound-kind-tag', '教说'));
                name.appendChild(document.createTextNode(sound.title || sound.id));
            } else {
                name.appendChild(document.createTextNode('样本 '));
                name.appendChild(el('span', 'mono', sound.id));
            }
            row.appendChild(name);
            if (typeof sound.duration_s === 'number') {
                row.appendChild(el('span', 'sound-dur', `${sound.duration_s.toFixed(2)} s`));
            }
            main.appendChild(row);
            if (sound.note) {
                const note = el('div', 'sound-note', sound.note);
                if (sound.source) note.title = `来源：${sound.source}`;
                main.appendChild(note);
            }
            const progress = el('div', 'sound-progress');
            progress.appendChild(el('div', 'sound-progress-fill'));
            main.appendChild(progress);
            card.appendChild(main);

            const actions = el('div', 'sound-actions');
            const playBtn = el('button', 'btn play-btn');
            playBtn.type = 'button';
            playBtn.dataset.action = 'play';
            playBtn.setAttribute('aria-label', `在树莓派扬声器播放 ${sound.title || sound.id}`);
            playBtn.innerHTML = `<span class="btn-icon">${ICON_PLAY}</span><span class="btn-text">播放</span>`;
            actions.appendChild(playBtn);

            if (kind !== 'teach') {
                const analyzeBtn = el('button', 'btn ghost analyze-btn');
                analyzeBtn.type = 'button';
                analyzeBtn.dataset.action = 'analyze';
                analyzeBtn.setAttribute('aria-label', `分析样本 ${sound.id}`);
                analyzeBtn.innerHTML = `<span class="btn-icon">${ICON_CHART}</span><span class="btn-text">分析</span>`;
                actions.appendChild(analyzeBtn);
            }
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
        const browserClipId = state.browserClipId;
        const cards = document.querySelectorAll('.sound-card');
        cards.forEach((card) => {
            const active = card.dataset.id === playingId;
            card.classList.toggle('playing', active);
            setPlayButton(card, active);
            const fill = card.querySelector('.sound-progress-fill');
            if (fill && !active) fill.style.width = '0%';
        });
        const clipCards = document.querySelectorAll('.clip-card');
        clipCards.forEach((card) => {
            const active = card.dataset.id === browserClipId;
            card.classList.toggle('playing', active);
            setPlayButton(card, active);
        });
        const chipSpeaker = $('chipSpeaker');
        chipSpeaker.classList.toggle('on', Boolean(playingId || browserClipId));
        if (browserClipId) {
            $('speakerState').textContent = '本机播放录音';
        } else if (playingId) {
            $('speakerState').textContent = `播放中 ${playingId}`;
        } else {
            $('speakerState').textContent = '空闲';
        }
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
        stopBrowserClip();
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

    function stopBrowserClip() {
        const audio = state.clipAudio;
        state.clipAudio = null;
        state.browserClipId = null;
        if (audio) {
            audio.onended = null;
            audio.onerror = null;
            try {
                audio.pause();
            } catch (_) {}
        }
        syncPlayerUI();
    }

    async function playClip(clip) {
        if (state.browserClipId === clip.id) {
            stopBrowserClip();
            return;
        }
        stopBrowserClip();
        if (state.playingId) {
            try {
                applyPlayerStatus(await api('/api/stop', { method: 'POST' }));
            } catch (_) {}
        }
        // 浏览器回放只在当前电脑出声，不暂停树莓派后台监听
        const audio = new Audio(`/api/clips/audio?clip_id=${encodeURIComponent(clip.id)}`);
        state.clipAudio = audio;
        state.browserClipId = clip.id;
        syncPlayerUI();
        audio.onended = () => {
            if (state.clipAudio === audio) stopBrowserClip();
        };
        audio.onerror = () => {
            if (state.clipAudio === audio) {
                stopBrowserClip();
                toast('浏览器无法播放这段录音', 'error');
            }
        };
        try {
            await audio.play();
        } catch (err) {
            if (state.clipAudio === audio) {
                stopBrowserClip();
                toast('浏览器拦截了播放，请再点一次播放', 'error');
            }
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
            activateTab('analysis');
            return;
        }
        $('analysisSub').textContent = `样本 ${soundId} · 分析中…`;
        body.textContent = '';
        body.appendChild(el('p', 'empty-hint', '正在分析，请稍候…'));
        activateTab('analysis');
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
        connecting: false,
        wantActive: false,
        audioBlocked: false,
        ws: null,
        ctx: null,
        gain: null,
        streamRate: 44100,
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
        if (!ctx || ctx.state !== 'running' || !monitor.gain) return;
        if (monitor.gain.gain.value <= 0.0001) return;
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
        const hint = $('scopeHint');
        if (!active) {
            hint.style.display = '';
            hint.textContent = '点击「开始监听」实时接收树莓派麦克风声音';
        } else if (monitor.audioBlocked) {
            hint.style.display = '';
            hint.textContent = '浏览器拦截了自动播放，点击页面任意处开启监听声音';
        } else {
            hint.style.display = 'none';
        }
        const chipMic = $('chipMic');
        chipMic.classList.toggle('on', active);
        $('micState').textContent = active ? '监听中' : '未监听';
        $('feedMeta').textContent = active
            ? ($('liveAnalyzeToggle').checked ? '监听中' : '识别已关闭')
            : '等待开启';    }

    function markAudioRunning(ctx) {
        if (monitor.ctx !== ctx || ctx.state !== 'running') return;
        monitor.nextTime = 0;
        monitor.audioBlocked = false;
        if (monitor.active) setMonitorUI(true);
    }

    function resumeMonitorAudio() {
        const ctx = monitor.ctx;
        if (!ctx) return;
        if (ctx.state === 'running') {
            markAudioRunning(ctx);
            return;
        }
        ctx.resume().then(() => markAudioRunning(ctx)).catch(() => {});
    }

    document.addEventListener('pointerdown', resumeMonitorAudio);
    document.addEventListener('keydown', resumeMonitorAudio);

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

    function applyMonitorVolume() {
        const slider = $('volumeSlider');
        const raw = Math.max(0, Math.min(200, Number(slider.value) || 0));
        if (monitor.gain) monitor.gain.gain.value = raw / 100;
        const label = $('volumeValue');
        if (label) label.textContent = raw <= 0 ? '静音' : `${Math.round(raw)}%`;
        return raw / 100;
    }

    function resetLiveFeed() {
        monitor.liveCount = 0;
        const feed = $('liveFeed');
        feed.textContent = '';
        feed.appendChild(el('p', 'empty-hint', '打开「实时识别」后，检测到的叫声会显示在这里；鸟叫也会在后台自动保存为短录音。'));
    }

    function handleMicMessage(raw) {
        let msg;
        try {
            msg = JSON.parse(raw);
        } catch (_) {
            return;
        }
        if (msg.kind === 'hello') {
            monitor.streamRate = msg.sample_rate || 44100;
            $('micRate').textContent = `${(monitor.streamRate / 1000).toFixed(1)} kHz`;
        } else if (msg.kind === 'error') {
            toast(`麦克风不可用：${msg.message}`, 'error');
            stopMonitor();
        } else if (msg.kind === 'detection') {
            if ($('liveAnalyzeToggle').checked) appendLiveEvent(msg);
        }
    }

    function stopMonitor(opts = {}) {
        const { keepWanted = false } = opts;
        if (!keepWanted) monitor.wantActive = false;
        monitor.active = false;
        monitor.connecting = false;
        monitor.audioBlocked = false;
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

    function scheduleMonitorReconnect() {
        if (!monitor.wantActive) return;
        setTimeout(() => {
            if (monitor.wantActive && !monitor.active && !monitor.connecting) startMonitor();
        }, 3000);
    }

    async function startMonitor() {
        if (monitor.active || monitor.connecting) return;
        monitor.wantActive = true;
        monitor.connecting = true;
        const btn = $('monitorBtn');
        btn.disabled = true;
        try {
            const AudioCtx = window.AudioContext || window.webkitAudioContext;
            if (!AudioCtx) throw new Error('当前浏览器不支持 Web Audio');
            let ctx;
            try {
                ctx = new AudioCtx({ sampleRate: 44100, latencyHint: 'interactive' });
            } catch (_) {
                ctx = new AudioCtx();
            }
            const gain = ctx.createGain();
            gain.connect(ctx.destination);
            monitor.ctx = ctx;
            monitor.gain = gain;
            applyMonitorVolume();
            monitor.nextTime = 0;
            monitor.audioBlocked = ctx.state !== 'running';
            if (monitor.audioBlocked) {
                ctx.resume().then(() => markAudioRunning(ctx)).catch(() => {});
            }
            monitor.cols.fill(0);
            resetLiveFeed();

            const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
            const ws = new WebSocket(`${proto}//${location.host}/ws/mic?analyze=1`);
            ws.binaryType = 'arraybuffer';
            monitor.ws = ws;

            ws.onopen = () => {
                if (monitor.ws !== ws) return;
                monitor.connecting = false;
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
                const shouldRetry = monitor.wantActive;
                stopMonitor({ keepWanted: true });
                if (wasActive) toast('麦克风连接已断开，正在重连…', 'error');
                else if (!shouldRetry) toast('无法连接麦克风服务', 'error');
                scheduleMonitorReconnect();
            };
        } catch (err) {
            monitor.connecting = false;
            monitor.wantActive = false;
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

    $('volumeSlider').addEventListener('input', applyMonitorVolume);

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

    // ---------- 叫声录音 ----------

    function fmtBytes(bytes) {
        const n = Number(bytes) || 0;
        if (n < 1024) return `${n} B`;
        if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
        return `${(n / 1024 / 1024).toFixed(2)} MB`;
    }

    function fmtClipTime(ts) {
        if (!ts || typeof ts !== 'string') return '--:--:--';
        const day = ts.slice(5, 10);
        const time = ts.slice(11, 19);
        return day ? `${day} ${time}` : time;
    }

    function normalizeClipLabel(label) {
        if (label === 'bird' || label === 'budgie') return 'budgie';
        if (label === 'other_bird' || label === 'not_bird') return label;
        return null;
    }

    function clipLabelText(label) {
        if (label === 'budgie') return '虎皮';
        if (label === 'other_bird') return '其他鸟';
        if (label === 'not_bird') return '非鸟叫';
        return '未标注';
    }

    function isUnlabeledClip(clip) {
        return !normalizeClipLabel(clip.manual_label);
    }

    function visibleClips() {
        const clips = state.clips || [];
        return state.clipUnlabeledOnly ? clips.filter(isUnlabeledClip) : clips;
    }

    function updateClipFilterUI() {
        const btn = $('clipsFilterUnlabeled');
        if (!btn) return;
        const count = (state.clips || []).filter(isUnlabeledClip).length;
        btn.textContent = `只看未标注 (${count})`;
        btn.classList.toggle('active', state.clipUnlabeledOnly);
        btn.setAttribute('aria-pressed', state.clipUnlabeledOnly ? 'true' : 'false');
        btn.title = state.clipUnlabeledOnly
            ? '当前只显示未标注录音，点击显示全部'
            : `只显示还没有标记的 ${count} 段录音`;
    }

    async function copyText(text) {
        if (navigator.clipboard && window.isSecureContext) {
            try {
                await navigator.clipboard.writeText(text);
                return true;
            } catch (_) {}
        }
        let area = null;
        try {
            area = document.createElement('textarea');
            area.value = text;
            area.setAttribute('readonly', '');
            area.style.position = 'fixed';
            area.style.opacity = '0';
            area.style.pointerEvents = 'none';
            document.body.appendChild(area);
            area.select();
            area.setSelectionRange(0, text.length);
            return document.execCommand('copy');
        } catch (_) {
            return false;
        } finally {
            if (area) area.remove();
        }
    }

    function updateClipMarkUI(card, label) {
        const value = normalizeClipLabel(label);
        card.classList.toggle('marked-budgie', value === 'budgie');
        card.classList.toggle('marked-other-bird', value === 'other_bird');
        card.classList.toggle('marked-not-bird', value === 'not_bird');
        card.querySelectorAll('.mark-btn').forEach((btn) => {
            const actionValue = value === 'other_bird' ? 'other-bird' : value === 'not_bird' ? 'not-bird' : value;
            const active = btn.dataset.action === `mark-${actionValue}`;
            btn.classList.toggle('active', active);
            btn.setAttribute('aria-pressed', active ? 'true' : 'false');
        });
    }

    function updateClipSelectionUI() {
        updateClipFilterUI();
        const clips = visibleClips();
        const available = new Set(clips.map((c) => c.id));
        Array.from(state.selectedClipIds).forEach((id) => {
            if (!available.has(id)) state.selectedClipIds.delete(id);
        });
        const selected = state.selectedClipIds.size;
        const total = clips.length;
        const notBird = clips.filter((c) => normalizeClipLabel(c.manual_label) === 'not_bird').length;
        const selectAll = $('clipsSelectAll');
        selectAll.disabled = total === 0;
        selectAll.checked = total > 0 && selected === total;
        selectAll.indeterminate = selected > 0 && selected < total;
        $('clipsSelectedCount').textContent = `已选 ${selected} 段`;
        const notBirdBtn = $('clipsSelectNotBird');
        notBirdBtn.disabled = notBird === 0;
        notBirdBtn.textContent = notBird ? `选中非鸟叫 (${notBird})` : '选中非鸟叫';
        notBirdBtn.title = notBird ? `把标记为“非鸟叫”的 ${notBird} 段全部勾选` : '还没有标记为非鸟叫的录音';
        const deleteBtn = $('clipsDeleteSelected');
        deleteBtn.disabled = selected === 0;
        deleteBtn.textContent = selected ? `删除选中 (${selected})` : '删除选中';
    }

    function renderClips() {
        const list = $('clipsList');
        const oldGrid = list.querySelector('.clips-grid');
        const scrollTop = oldGrid ? oldGrid.scrollTop : 0;
        list.textContent = '';
        const data = state.clipData || { clips: [], count: 0, total_bytes: 0, library_bytes: 0, total_audio_bytes: 0 };
        const clips = Array.isArray(data.clips) ? data.clips : [];
        $('clipsTabBadge').textContent = String(data.count || 0);
        $('clipsStorage').textContent = `叫声录音 ${fmtBytes(data.total_bytes)} · ${data.count || 0} 段`;
        $('audioStorage').textContent = `全部音频 ${fmtBytes(data.total_audio_bytes)}（音频库 ${fmtBytes(data.library_bytes)}）`;
        updateClipFilterUI();

        if (!clips.length) {
            list.appendChild(el('p', 'empty-hint', '还没有保存到鸟叫片段。后台检测到鸟叫后会自动保存 1–3 秒短录音。'));
            syncPlayerUI();
            updateClipSelectionUI();
            return;
        }
        const shown = state.clipUnlabeledOnly ? clips.filter(isUnlabeledClip) : clips;
        if (!shown.length) {
            list.appendChild(el('p', 'empty-hint', '没有未标注的录音了，点击「只看未标注」可显示全部。'));
            syncPlayerUI();
            updateClipSelectionUI();
            return;
        }
        const grid = el('div', 'clips-grid');
        shown.forEach((clip) => {
            const label = normalizeClipLabel(clip.manual_label);
            const card = el('article', 'clip-card');
            card.dataset.id = clip.id;
            card.classList.toggle('selected', state.selectedClipIds.has(clip.id));
            card.classList.toggle('marked-budgie', label === 'budgie');
            card.classList.toggle('marked-other-bird', label === 'other_bird');
            card.classList.toggle('marked-not-bird', label === 'not_bird');

            const top = el('div', 'clip-card-top');
            const checkWrap = el('label', 'clip-check');
            checkWrap.title = '选择这段录音';
            const box = el('input', 'clip-select');
            box.type = 'checkbox';
            box.dataset.action = 'select-clip';
            box.checked = state.selectedClipIds.has(clip.id);
            box.setAttribute('aria-label', `选择录音 ${fmtClipTime(clip.ts)}`);
            checkWrap.appendChild(box);
            top.appendChild(checkWrap);
            top.appendChild(el('span', 'clip-time', fmtClipTime(clip.ts)));
            const copyBtn = el('button', 'clip-mini-btn clip-copy-btn', '复制');
            copyBtn.type = 'button';
            copyBtn.dataset.action = 'copy-time';
            copyBtn.title = `复制时间 ${fmtClipTime(clip.ts)}`;
            copyBtn.setAttribute('aria-label', `复制时间 ${fmtClipTime(clip.ts)}`);
            top.appendChild(copyBtn);
            top.appendChild(el('span', `state-badge ${clip.state}`, clip.state_label || clip.state));
            card.appendChild(top);

            const meta = el('div', 'clip-meta');
            meta.appendChild(el('span', 'clip-duration', `${Number(clip.duration_s || 0).toFixed(2)} s`));
            meta.appendChild(el('span', 'clip-size', fmtBytes(clip.size_bytes)));
            card.appendChild(meta);

            const btn = el('button', 'btn play-btn clip-play-btn');
            btn.type = 'button';
            btn.dataset.action = 'play-clip';
            btn.setAttribute('aria-label', `播放录音 ${fmtClipTime(clip.ts)}`);
            btn.innerHTML = `<span class="btn-icon">${ICON_PLAY}</span><span class="btn-text">播放</span>`;
            card.appendChild(btn);

            const markGroup = el('div', 'clip-mark-group');
            const budgieBtn = el('button', 'mark-btn');
            budgieBtn.type = 'button';
            budgieBtn.dataset.action = 'mark-budgie';
            budgieBtn.textContent = '虎皮';
            budgieBtn.title = '标记为虎皮鹦鹉（再次点击取消标记）';
            const otherBirdBtn = el('button', 'mark-btn');
            otherBirdBtn.type = 'button';
            otherBirdBtn.dataset.action = 'mark-other-bird';
            otherBirdBtn.textContent = '其他鸟';
            otherBirdBtn.title = '标记为其他鸟叫（单列统计，不计入虎皮叫声；再次点击取消标记）';
            const notBirdBtn = el('button', 'mark-btn');
            notBirdBtn.type = 'button';
            notBirdBtn.dataset.action = 'mark-not-bird';
            notBirdBtn.textContent = '非鸟叫';
            notBirdBtn.title = '标记为非鸟叫（从统计中剔除；再次点击取消标记）';
            markGroup.appendChild(budgieBtn);
            markGroup.appendChild(otherBirdBtn);
            markGroup.appendChild(notBirdBtn);
            card.appendChild(markGroup);
            updateClipMarkUI(card, label);

            if (clip.prelabel_note) {
                const pre = el('div', 'clip-prelabel', clip.prelabel_note);
                if (clip.prelabel_uncertain) pre.classList.add('uncertain');
                if (clip.manual_label_source === 'prelabel') pre.classList.add('auto');
                if (typeof clip.prelabel_confidence === 'number') {
                    pre.title = `预标注置信度 ${Math.round(clip.prelabel_confidence * 100)}%`;
                }
                card.appendChild(pre);
            }

            const noteRow = el('div', 'clip-note-row');
            const noteBtn = el('button', 'clip-mini-btn clip-note-btn');
            noteBtn.type = 'button';
            noteBtn.dataset.action = 'edit-note';
            noteBtn.textContent = clip.note ? '编辑注释' : '添加注释';
            noteBtn.title = '为这段录音添加或修改注释';
            const notePreview = el('span', 'clip-note-preview');
            if (clip.note) notePreview.textContent = `注释：${clip.note}`;
            else notePreview.hidden = true;
            noteRow.appendChild(noteBtn);
            noteRow.appendChild(notePreview);
            card.appendChild(noteRow);

            grid.appendChild(card);
        });
        list.appendChild(grid);
        grid.scrollTop = scrollTop;
        syncPlayerUI();
        updateClipSelectionUI();
    }

    async function loadClips(force = false) {
        try {
            const data = await api('/api/clips');
            const sig = JSON.stringify(data);
            if (!force && sig === state.clipSig) return;
            state.clipSig = sig;
            state.clipData = data;
            state.clips = data.clips || [];
            renderClips();
        } catch (err) {
            if (force && state.clipData) toast(`刷新录音列表失败：${err.message}`, 'error');
            if (!state.clipData) {
                const list = $('clipsList');
                list.textContent = '';
                list.appendChild(el('p', 'empty-hint', `读取叫声录音失败：${err.message}`));
            }
        }
    }

    async function markClip(card, action) {
        const clipId = card.dataset.id;
        if (!clipId || card.dataset.busy === '1') return;
        const clip = state.clips.find((c) => c.id === clipId);
        if (!clip) return;
        const current = normalizeClipLabel(clip.manual_label);
        const target = action === 'mark-budgie' ? 'budgie'
            : action === 'mark-other-bird' ? 'other_bird'
                : 'not_bird';
        const next = current === target ? null : target;
        card.dataset.busy = '1';
        card.classList.add('busy');
        try {
            const data = await api('/api/clips/mark', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ clip_id: clipId, label: next }),
            });
            const saved = data && data.clip ? data.clip : null;
            const label = saved ? normalizeClipLabel(saved.manual_label) : null;
            const source = saved ? (saved.manual_label_source || null) : (label ? 'user' : null);
            clip.manual_label = label;
            clip.manual_label_source = source;
            if (state.clipData && Array.isArray(state.clipData.clips)) {
                state.clipData.clips.forEach((item) => {
                    if (item.id === clipId) {
                        item.manual_label = label;
                        item.manual_label_source = source;
                    }
                });
                state.clipSig = JSON.stringify(state.clipData);
            }
            if (state.clipUnlabeledOnly && label) {
                renderClips();
                toast(`已标为${clipLabelText(label)}，已从“只看未标注”中隐藏`, 'info');
            } else {
                updateClipMarkUI(card, label);
                updateClipSelectionUI();
            }
        } catch (err) {
            toast(`标记失败：${err.message}`, 'error');
        } finally {
            delete card.dataset.busy;
            card.classList.remove('busy');
        }
    }

    function closeClipNoteEditor(card, editor) {
        if (editor) editor.remove();
        card.classList.remove('editing');
    }

    async function saveClipNote(card, editor) {
        const clipId = card.dataset.id;
        if (!clipId) return;
        const clip = state.clips.find((c) => c.id === clipId);
        if (!clip) return;
        const area = editor.querySelector('.clip-note-input');
        const saveBtn = editor.querySelector('[data-note-action="save"]');
        const cancelBtn = editor.querySelector('[data-note-action="cancel"]');
        if (!area || !saveBtn) return;
        if (saveBtn.disabled) return;
        const raw = area.value.trim();
        saveBtn.disabled = true;
        if (cancelBtn) cancelBtn.disabled = true;
        try {
            const data = await api('/api/clips/note', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ clip_id: clipId, note: raw }),
            });
            const saved = data && data.clip ? data.clip : null;
            const nextNote = saved && typeof saved.note === 'string' ? saved.note : (raw || null);
            clip.note = nextNote;
            if (state.clipData && Array.isArray(state.clipData.clips)) {
                state.clipData.clips.forEach((item) => {
                    if (item.id === clipId) item.note = nextNote;
                });
                state.clipSig = JSON.stringify(state.clipData);
            }
            closeClipNoteEditor(card, editor);
            const noteBtn = card.querySelector('.clip-note-btn');
            const preview = card.querySelector('.clip-note-preview');
            if (noteBtn) {
                noteBtn.textContent = nextNote ? '编辑注释' : '添加注释';
                noteBtn.title = nextNote ? '修改这段录音的注释' : '为这段录音添加注释';
            }
            if (preview) {
                preview.textContent = nextNote ? `注释：${nextNote}` : '';
                preview.hidden = !nextNote;
            }
            toast(nextNote ? '注释已保存' : '注释已清空', 'info');
        } catch (err) {
            saveBtn.disabled = false;
            if (cancelBtn) cancelBtn.disabled = false;
            toast(`保存注释失败：${err.message}`, 'error');
        }
    }

    function openClipNoteEditor(card) {
        const clipId = card.dataset.id;
        const clip = state.clips.find((c) => c.id === clipId);
        if (!clip) return;
        const existing = card.querySelector('.clip-note-editor');
        if (existing) {
            const existingArea = existing.querySelector('.clip-note-input');
            if (existingArea) existingArea.focus();
            return;
        }
        card.classList.add('editing');
        const editor = el('div', 'clip-note-editor');
        const area = el('textarea', 'clip-note-input');
        area.rows = 2;
        area.maxLength = 500;
        area.placeholder = '记录这段声音的备注（最多 500 字）';
        area.value = clip.note || '';
        area.setAttribute('aria-label', `录音 ${fmtClipTime(clip.ts)} 的注释`);
        const actions = el('div', 'clip-note-actions');
        actions.appendChild(el('span', 'clip-note-hint', 'Ctrl+Enter 保存 · Esc 取消'));
        const cancelBtn = el('button', 'btn ghost small');
        cancelBtn.type = 'button';
        cancelBtn.dataset.noteAction = 'cancel';
        cancelBtn.textContent = '取消';
        const saveBtn = el('button', 'btn small');
        saveBtn.type = 'button';
        saveBtn.dataset.noteAction = 'save';
        saveBtn.textContent = '保存注释';
        actions.appendChild(cancelBtn);
        actions.appendChild(saveBtn);
        editor.appendChild(area);
        editor.appendChild(actions);
        card.appendChild(editor);
        saveBtn.addEventListener('click', () => saveClipNote(card, editor));
        cancelBtn.addEventListener('click', () => closeClipNoteEditor(card, editor));
        area.addEventListener('keydown', (event) => {
            if (event.key === 'Escape') {
                event.preventDefault();
                closeClipNoteEditor(card, editor);
            } else if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
                event.preventDefault();
                saveClipNote(card, editor);
            }
        });
        area.focus();
        area.setSelectionRange(area.value.length, area.value.length);
    }

    async function deleteSelectedClips() {
        const ids = Array.from(state.selectedClipIds);
        if (!ids.length) return;
        if (!window.confirm(`确定删除选中的 ${ids.length} 段录音？删除后无法恢复。`)) return;
        if (state.browserClipId && ids.includes(state.browserClipId)) stopBrowserClip();
        const btn = $('clipsDeleteSelected');
        btn.disabled = true;
        try {
            const data = await api('/api/clips/delete', {
                method: 'POST',
                headers: { 'Content-Type': 'application/json' },
                body: JSON.stringify({ ids }),
            });
            const deletedCount = data && Array.isArray(data.deleted) ? data.deleted.length : 0;
            state.selectedClipIds.clear();
            state.clipSig = '';
            toast(deletedCount ? `已删除 ${deletedCount} 段录音` : '选中的录音已不存在');
            await loadClips(true);
        } catch (err) {
            toast(`删除失败：${err.message}`, 'error');
            updateClipSelectionUI();
        }
    }

    $('clipsList').addEventListener('click', (event) => {
        const btn = event.target.closest('button[data-action]');
        if (!btn) return;
        const card = btn.closest('.clip-card');
        if (!card) return;
        const action = btn.dataset.action;
        if (action === 'play-clip') {
            const clip = state.clips.find((c) => c.id === card.dataset.id);
            if (clip) playClip(clip);
        } else if (action === 'copy-time') {
            const clip = state.clips.find((c) => c.id === card.dataset.id);
            if (!clip) return;
            const timeText = fmtClipTime(clip.ts);
            copyText(timeText).then((ok) => {
                toast(ok ? `已复制时间 ${timeText}` : `复制失败，请手动复制 ${timeText}`, ok ? 'info' : 'error');
            });
        } else if (action === 'edit-note') {
            openClipNoteEditor(card);
        } else if (action === 'mark-budgie' || action === 'mark-other-bird' || action === 'mark-not-bird') {
            markClip(card, action);
        }
    });

    $('clipsList').addEventListener('change', (event) => {
        const box = event.target.closest('input[data-action="select-clip"]');
        if (!box) return;
        const card = box.closest('.clip-card');
        if (!card) return;
        const id = card.dataset.id;
        if (box.checked) state.selectedClipIds.add(id);
        else state.selectedClipIds.delete(id);
        card.classList.toggle('selected', box.checked);
        updateClipSelectionUI();
    });

    $('clipsSelectAll').addEventListener('change', (event) => {
        if (event.target.checked) {
            visibleClips().forEach((c) => state.selectedClipIds.add(c.id));
        } else {
            state.selectedClipIds.clear();
        }
        renderClips();
    });

    $('clipsSelectNotBird').addEventListener('click', () => {
        const ids = visibleClips()
            .filter((c) => normalizeClipLabel(c.manual_label) === 'not_bird')
            .map((c) => c.id);
        if (!ids.length) return;
        ids.forEach((id) => state.selectedClipIds.add(id));
        renderClips();
    });

    $('clipsFilterUnlabeled').addEventListener('click', () => {
        state.clipUnlabeledOnly = !state.clipUnlabeledOnly;
        state.selectedClipIds.clear();
        renderClips();
    });

    $('clipsDeleteSelected').addEventListener('click', deleteSelectedClips);

    $('clipsRefresh').addEventListener('click', () => {
        loadClips(true);
    });

    // ---------- 统计与电费 ----------

    const statsState = { start: '', end: '', today: '', price: 0.6 };

    function loadSavedPrice() {
        try {
            const raw = localStorage.getItem('budgie.price');
            const value = raw == null ? NaN : parseFloat(raw);
            if (Number.isFinite(value) && value >= 0 && value <= 20) return value;
        } catch (_) {}
        return 0.6;
    }

    function savePrice(value) {
        try {
            localStorage.setItem('budgie.price', String(value));
        } catch (_) {}
    }

    function shiftDay(dayStr, delta) {
        const [y, m, d] = dayStr.split('-').map(Number);
        const dt = new Date(Date.UTC(y, m - 1, d + delta));
        return dt.toISOString().slice(0, 10);
    }

    function localToday() {
        const now = new Date();
        const pad = (n) => String(n).padStart(2, '0');
        return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
    }

    function setPresetActive(start, end, today) {
        let active = '';
        if (today) {
            if (start === today && end === today) active = 'today';
            else if (end === today && start === shiftDay(today, -6)) active = '7';
            else if (end === today && start === shiftDay(today, -29)) active = '30';
        }
        document.querySelectorAll('.preset-btn').forEach((btn) => {
            btn.classList.toggle('active', btn.dataset.preset === active);
        });
    }

    function statTile(label, value, unit, sub) {
        const tile = el('div', 'stat-tile');
        tile.appendChild(el('div', 'stat-tile-label', label));
        const val = el('div', 'stat-tile-value');
        val.appendChild(document.createTextNode(value));
        if (unit) val.appendChild(el('span', 'stat-tile-unit', unit));
        tile.appendChild(val);
        if (sub) tile.appendChild(el('div', 'stat-tile-sub', sub));
        return tile;
    }

    function renderStats(data) {
        const body = $('statsBody');
        body.textContent = '';

        const p = data.power || {};
        const price = Number(p.price_per_kwh || 0);
        const cost = Number(p.cost_cny || 0);
        const rangeNote = el('div', 'stats-range-note',
            `统计范围 ${data.start} 至 ${data.end}（${data.range_days} 天） · 电价 ${price.toFixed(2)} 元/kWh · 只统计鸟叫`);
        body.appendChild(rangeNote);

        const tiles = el('div', 'stat-tiles');
        tiles.appendChild(statTile(
            '虎皮鹦鹉叫',
            String(data.calls),
            '次',
            `其他鸟叫 ${data.other_bird_count ?? 0} 次 · 扑翅声 ${data.flap_count ?? 0} 次 · 其他声音 ${data.other_count} 次`,
        ));
        tiles.appendChild(statTile(
            '平均时长',
            data.avg_duration_s != null ? data.avg_duration_s.toFixed(2) : '—',
            data.avg_duration_s != null ? 's' : '',
            `鸟叫累计 ${data.total_bird_duration_s.toFixed(1)} s`,
        ));
        tiles.appendChild(statTile(
            '估算耗电',
            (p.energy_wh || 0).toFixed(2),
            'Wh',
            `约 ${(p.kwh || 0).toFixed(4)} kWh`,
        ));
        let costStr = '0';
        if (cost > 0) costStr = cost < 0.0001 ? '<0.0001' : cost < 1 ? cost.toFixed(4) : cost.toFixed(2);
        tiles.appendChild(statTile(
            '估算电费',
            costStr,
            '元',
            `按 ${price.toFixed(2)} 元/kWh 估算`,
        ));
        tiles.appendChild(statTile(
            '当前功率',
            (p.current_w || 0).toFixed(1),
            'W',
            '估算值（含 HAT）',
        ));
        body.appendChild(tiles);

        const cols = el('div', 'stats-cols');

        const stateWrap = el('div', 'stats-block');
        stateWrap.appendChild(el('h3', 'stats-block-title', '状态分布'));
        const activeStates = (data.state_breakdown || []).filter((s) => s.count > 0);
        if (!activeStates.length) {
            stateWrap.appendChild(el('p', 'empty-hint', '所选时间段内还没有记录到鸟叫。'));
        } else {
            const maxCount = Math.max(...activeStates.map((s) => s.count), 1);
            activeStates.forEach((s) => {
                const row = el('div', 'state-bar-row');
                row.appendChild(el('span', 'state-bar-label', s.label));
                const track = el('div', 'stat-bar-track');
                const fill = el('div', `stat-bar-fill state-fill-${s.state}`);
                fill.style.width = `${Math.max((s.count / maxCount) * 100, 4)}%`;
                track.appendChild(fill);
                row.appendChild(track);
                row.appendChild(el('span', 'state-bar-count', String(s.count)));
                stateWrap.appendChild(row);
            });
        }
        if (Array.isArray(data.type_breakdown) && data.type_breakdown.length) {
            stateWrap.appendChild(el('h3', 'stats-block-title', '音节类型'));
            const chips = el('div', 'type-chips');
            data.type_breakdown.forEach((t) => {
                chips.appendChild(el('span', `type-badge ${t.type}`, `${t.label} ×${t.count}`));
            });
            stateWrap.appendChild(chips);
        }
        cols.appendChild(stateWrap);

        const hourWrap = el('div', 'stats-block');
        hourWrap.appendChild(el('h3', 'stats-block-title', '分时叫声（0–23 时）'));
        const hourly = Array.isArray(data.hourly) ? data.hourly : new Array(24).fill(0);
        const maxHour = Math.max(...hourly, 1);
        const chart = el('div', 'hourly-chart');
        hourly.forEach((count, hour) => {
            const col = el('div', 'hour-col');
            col.title = `${String(hour).padStart(2, '0')}:00 · ${count} 次`;
            const bar = el('div', 'hour-bar');
            bar.style.height = `${count ? Math.max((count / maxHour) * 100, 6) : 2}%`;
            if (!count) bar.classList.add('empty');
            col.appendChild(bar);
            if (hour % 6 === 0 || hour === 23) {
                col.appendChild(el('span', 'hour-label', String(hour).padStart(2, '0')));
            }
            chart.appendChild(col);
        });
        hourWrap.appendChild(chart);
        cols.appendChild(hourWrap);
        body.appendChild(cols);

        if (Array.isArray(data.recent) && data.recent.length) {
            const recentWrap = el('div', 'stats-block');
            recentWrap.appendChild(el('h3', 'stats-block-title', '最近记录'));
            const list = el('div', 'stats-recent');
            const multiDay = Number(data.range_days || 1) > 1;
            data.recent.slice(0, 12).forEach((ev) => {
                const ts = ev.ts || '';
                const row = el('div', 'stats-recent-row');
                row.appendChild(el('span', 'stats-recent-time',
                    multiDay ? `${ts.slice(5, 10)} ${ts.slice(11, 19)}`.trim() : (ts.slice(11, 19) || '--:--:--')));
                row.appendChild(el('span', `state-badge ${ev.state}`, ev.state_label || ev.state));
                if (typeof ev.duration_s === 'number') {
                    row.appendChild(el('span', 'stats-recent-meta', `${ev.duration_s.toFixed(1)} s`));
                }
                if (typeof ev.confidence === 'number') {
                    row.appendChild(el('span', 'stats-recent-meta', `${Math.round(ev.confidence * 100)}%`));
                }
                list.appendChild(row);
            });
            recentWrap.appendChild(list);
            body.appendChild(recentWrap);
        }

        const notes = el('div', 'stats-notes');
        if (p.note) notes.appendChild(el('p', 'stats-note', p.note));
        if (p.cost_note) notes.appendChild(el('p', 'stats-note', p.cost_note));
        notes.appendChild(el('p', 'stats-note', '「虎皮鹦鹉叫」只统计鸟叫（惊叫/乞食/联络/鸣叫），未标记的自动识别默认计入虎皮；标记为「其他鸟」的录音单列为其他鸟叫，不计入虎皮次数；标记为「非鸟叫」或删除后从统计中剔除；扑翅声单独记录，不计数也不计入叫声次数；安静片段与环境噪声归为其他声音，不计数也不保存录音。'));
        notes.appendChild(el('p', 'stats-note', '统计由树莓派麦克风常驻监听自动累计；只有在树莓派扬声器播放教说/样本期间暂停计数，浏览器回放录音不会暂停后台监听。'));
        body.appendChild(notes);
    }

    async function loadStats() {
        const body = $('statsBody');
        try {
            const params = new URLSearchParams();
            if (statsState.start) params.set('start', statsState.start);
            if (statsState.end) params.set('end', statsState.end);
            params.set('price', String(statsState.price));
            const data = await api(`/api/stats?${params.toString()}`);
            statsState.today = data.today || statsState.today;
            if (!statsState.start || !statsState.end) {
                statsState.start = data.start;
                statsState.end = data.end;
            }
            $('statsStart').value = data.start;
            $('statsEnd').value = data.end;
            setPresetActive(data.start, data.end, statsState.today);
            renderStats(data);
        } catch (err) {
            if (!body.children.length) {
                body.textContent = '';
                body.appendChild(el('p', 'empty-hint', `读取统计失败：${err.message}`));
            }
            toast(err.message || '读取统计失败', 'error');
        }
    }

    document.querySelectorAll('.preset-btn').forEach((btn) => {
        btn.addEventListener('click', () => {
            const today = statsState.today || localToday();
            let start = today;
            if (btn.dataset.preset === '7') start = shiftDay(today, -6);
            else if (btn.dataset.preset === '30') start = shiftDay(today, -29);
            statsState.start = start;
            statsState.end = today;
            $('statsStart').value = start;
            $('statsEnd').value = today;
            loadStats();
        });
    });

    function onStatsDateChange() {
        const start = $('statsStart').value;
        const end = $('statsEnd').value;
        if (!start || !end) return;
        if (start > end) {
            toast('开始日期不能晚于结束日期', 'error');
            $('statsStart').value = statsState.start;
            $('statsEnd').value = statsState.end;
            return;
        }
        statsState.start = start;
        statsState.end = end;
        loadStats();
    }

    $('statsStart').addEventListener('change', onStatsDateChange);
    $('statsEnd').addEventListener('change', onStatsDateChange);

    $('priceInput').addEventListener('change', () => {
        const value = parseFloat($('priceInput').value);
        if (!Number.isFinite(value) || value < 0 || value > 20) {
            toast('电价应在 0~20 元/千瓦时之间', 'error');
            $('priceInput').value = statsState.price.toFixed(2);
            return;
        }
        statsState.price = value;
        savePrice(value);
        loadStats();
    });

    $('statsRefresh').addEventListener('click', () => {
        const value = parseFloat($('priceInput').value);
        if (Number.isFinite(value) && value >= 0 && value <= 20) {
            statsState.price = value;
            savePrice(value);
        }
        loadStats();
    });

    // ---------- 标签页与初始化 ----------

    const tabButtons = Array.from(document.querySelectorAll('.tab'));
    const tabPanels = Array.from(document.querySelectorAll('[data-tab-panel]'));

    function activateTab(name, opts = {}) {
        const tab = tabButtons.find((t) => t.dataset.tab === name);
        if (!tab) return;
        state.activeTab = name;
        tabButtons.forEach((t) => {
            const on = t === tab;
            t.classList.toggle('active', on);
            t.setAttribute('aria-selected', on ? 'true' : 'false');
            t.tabIndex = on ? 0 : -1;
            if (on && opts.focus) t.focus();
        });
        tabPanels.forEach((panel) => {
            panel.hidden = panel.dataset.tabPanel !== name;
        });
        if (name === 'console') {
            requestAnimationFrame(() => resizeCanvas());
        } else if (name === 'clips') {
            loadClips();
        } else if (name === 'stats') {
            loadStats();
        }
    }

    tabButtons.forEach((tab, idx) => {
        tab.addEventListener('click', () => activateTab(tab.dataset.tab));
        tab.addEventListener('keydown', (event) => {
            if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') return;
            event.preventDefault();
            const step = event.key === 'ArrowRight' ? 1 : -1;
            const next = tabButtons[(idx + step + tabButtons.length) % tabButtons.length];
            activateTab(next.dataset.tab, { focus: true });
        });
    });

    window.addEventListener('resize', resizeCanvas);
    statsState.price = loadSavedPrice();
    $('priceInput').value = statsState.price.toFixed(2);
    setMonitorUI(false);
    applyMonitorVolume();
    resizeCanvas();
    loadSounds();
    loadClips();
    pollStatus();
    loadStats();
    startMonitor();
    setInterval(() => {
        loadStats();
        loadClips();
    }, 15000);
})();
