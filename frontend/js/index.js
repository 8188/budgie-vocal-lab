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
        lastTalkbackError: null,
        remoteTalkbackActive: false,
        activeTab: 'console',
        quietNow: false,
        quietWindow: '20:00–04:00',
        quietInitialized: false,
    };

    const TALK_RATE = 16000;
    const TALK_CHUNK_SAMPLES = 512;
    const talk = {
        active: false,
        starting: false,
        ws: null,
        ctx: null,
        stream: null,
        source: null,
        processor: null,
        silentGain: null,
        txBuf: new Int16Array(TALK_CHUNK_SAMPLES),
        txLen: 0,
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
        const talking = Boolean(talk.active || state.remoteTalkbackActive);
        chipSpeaker.classList.toggle('on', Boolean(playingId || browserClipId || talking));
        if (browserClipId) {
            $('speakerState').textContent = '本机播放录音';
        } else if (playingId) {
            $('speakerState').textContent = `播放中 ${playingId}`;
        } else if (talking) {
            $('speakerState').textContent = '语音对讲中';
        } else {
            $('speakerState').textContent = '空闲';
        }
    }

    function applyPlayerStatus(data) {
        state.playingId = data && data.playing && data.sound_id ? data.sound_id : null;
        state.remoteTalkbackActive = Boolean(data && data.talkback && data.talkback.active);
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
        const talkError = data && data.talkback && data.talkback.error ? data.talkback.error : null;
        if (talkError && talkError !== state.lastTalkbackError) {
            state.lastTalkbackError = talkError;
            toast(`对讲错误：${talkError}`, 'error');
        } else if (!talkError) {
            state.lastTalkbackError = null;
        }
    }

    async function requestPlay(soundId, loop) {
        if (state.busy) return;
        if (talk.active) {
            toast('正在语音对讲，请先结束对讲再播放', 'error');
            return;
        }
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
        if (talk.active) {
            toast('正在语音对讲，请先结束对讲再播放录音', 'error');
            return;
        }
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

    function applyQuietState(quietNow) {
        if (!state.quietInitialized) {
            state.quietNow = quietNow;
            state.quietInitialized = true;
            if (quietNow && monitor.active && !monitor.manual) stopMonitor();
            return;
        }
        const prev = state.quietNow;
        if (quietNow === prev) return;
        state.quietNow = quietNow;
        if (quietNow) {
            if (monitor.active && !monitor.manual) {
                stopMonitor();
                toast(`已进入夜间静默时段（${state.quietWindow}），自动暂停监听`, 'info');
            } else if (!monitor.active) {
                setMonitorUI(false);
            }
        } else {
            if (!monitor.active && !monitor.connecting) {
                startMonitor({ manual: false });
            } else {
                setMonitorUI(monitor.active);
            }
            toast('已离开夜间静默时段，恢复自动监听', 'info');
        }
    }

    async function pollStatus(initial = false) {
        try {
            const data = await api('/api/status');
            setServerChip(true);
            applyPlayerStatus(data);
            if (data && data.quiet) {
                if (data.quiet.window) state.quietWindow = data.quiet.window;
                applyQuietState(Boolean(data.quiet.quiet_now));
            }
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

    function renderAnalysis(result, sourceLabel) {
        const body = $('analysisBody');
        body.textContent = '';
        $('analysisSub').textContent = `${sourceLabel} · ${result.duration_s.toFixed(2)} s · ${result.n_segments} 个片段`;
        body.appendChild(renderSummary(result.summary));
        const ref = result.reference;
        if (ref && Array.isArray(ref.matches) && ref.matches.length) {
            const best = ref.matches[0];
            if (Number(best.similarity) >= 0.45) {
                const chip = el('div', 'window-row');
                chip.appendChild(el('span', 'window-chip',
                    `参考相似度：${best.kind_label} ${Math.round(Number(best.similarity) * 100)}%（${best.source}）`));
                body.appendChild(chip);
            }
        }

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

    async function analyzeSource(cacheKey, label, url) {
        const body = $('analysisBody');
        if (state.analysisCache.has(cacheKey)) {
            renderAnalysis(state.analysisCache.get(cacheKey), label);
            activateTab('analysis');
            return;
        }
        $('analysisSub').textContent = `${label} · 分析中…`;
        body.textContent = '';
        body.appendChild(el('p', 'empty-hint', '正在分析，请稍候…'));
        activateTab('analysis');
        try {
            const data = await api(url);
            state.analysisCache.set(cacheKey, data);
            renderAnalysis(data, label);
        } catch (err) {
            $('analysisSub').textContent = label;
            body.textContent = '';
            body.appendChild(el('p', 'empty-hint', `分析失败：${err.message}`));
            toast(err.message || '分析失败', 'error');
        }
    }

    function analyzeSound(soundId) {
        return analyzeSource(
            `sound:${soundId}`,
            `样本 ${soundId}`,
            `/api/analyze?sound_id=${encodeURIComponent(soundId)}`,
        );
    }

    function analyzeClip(clip) {
        return analyzeSource(
            `clip:${clip.id}`,
            `录音 ${fmtClipTime(clip.ts)}`,
            `/api/analyze?clip_id=${encodeURIComponent(clip.id)}`,
        );
    }

    // ---------- 麦克风监听：树莓派 → 浏览器 ----------

    const SCOPE_COLS = 110;

    const monitor = {
        active: false,
        connecting: false,
        wantActive: false,
        manual: false,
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
        const quiet = !active && state.quietNow;
        if (!active) {
            hint.style.display = '';
            hint.textContent = quiet
                ? `夜间静默时段（${state.quietWindow}）默认不监听；点击「开始监听」可临时手动打开`
                : '点击「开始监听」实时接收树莓派麦克风声音';
        } else if (monitor.audioBlocked) {
            hint.style.display = '';
            hint.textContent = '浏览器拦截了自动播放，点击页面任意处开启监听声音';
        } else {
            hint.style.display = 'none';
        }
        const chipMic = $('chipMic');
        chipMic.classList.toggle('on', active);
        chipMic.classList.toggle('quiet', quiet);
        $('micState').textContent = active ? '监听中' : (quiet ? '夜间静默' : '未监听');
        const panel = $('monitorPanel');
        if (panel) panel.classList.toggle('active', active);
        $('feedMeta').textContent = active
            ? ($('liveAnalyzeToggle').checked ? '监听中' : '识别已关闭')
            : (quiet ? '夜间静默' : '等待开启');
    }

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
        const effective = raw / 100;
        if (monitor.gain) monitor.gain.gain.value = effective;
        const label = $('volumeValue');
        if (label) label.textContent = raw <= 0 ? '静音' : `${Math.round(raw)}%`;
        return effective;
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
            if (msg.quiet) {
                if (msg.quiet.window) state.quietWindow = msg.quiet.window;
                state.quietNow = Boolean(msg.quiet.quiet_now);
                state.quietInitialized = true;
                if (state.quietNow && !monitor.manual) {
                    toast(`夜间静默时段（${state.quietWindow}）默认不监听`, 'info');
                    stopMonitor();
                    return;
                }
            }
        } else if (msg.kind === 'error') {
            toast(`麦克风不可用：${msg.message}`, 'error');
            stopMonitor();
        } else if (msg.kind === 'detection') {
            if ($('liveAnalyzeToggle').checked) appendLiveEvent(msg);
        }
    }

    function stopMonitor(opts = {}) {
        const { keepWanted = false } = opts;
        if (!keepWanted) {
            monitor.wantActive = false;
            monitor.manual = false;
        }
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

    async function startMonitor(opts = {}) {
        if (typeof opts.manual === 'boolean') monitor.manual = opts.manual;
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
            const manualQuery = monitor.manual ? '&manual=1' : '';
            const ws = new WebSocket(`${proto}//${location.host}/ws/mic?analyze=1${manualQuery}`);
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
        else startMonitor({ manual: true });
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

    // ---------- 实时对讲：浏览器麦克风 → 树莓派扬声器 ----------

    function talkSupported() {
        return Boolean(window.isSecureContext && navigator.mediaDevices && navigator.mediaDevices.getUserMedia);
    }

    function updateTalkUI() {
        const btn = $('talkBtn');
        const hint = $('talkHint');
        if (!btn || !hint) return;
        const supported = talkSupported();
        btn.disabled = talk.starting;
        btn.classList.toggle('talking', talk.active);
        btn.setAttribute('aria-pressed', talk.active ? 'true' : 'false');
        const text = btn.querySelector('.btn-text');
        if (text) text.textContent = talk.active ? '结束对讲' : (talk.starting ? '连接中…' : '开始对讲');
        hint.classList.toggle('warn', !supported);
        hint.classList.toggle('talking', supported && talk.active);
        if (!supported) {
            hint.textContent = '当前页面不是 HTTPS 或 localhost，浏览器不允许使用麦克风；请通过 HTTPS 或本机 localhost 访问后再使用实时对讲。';
        } else if (talk.active) {
            hint.textContent = '对讲中：浏览器麦克风 → 树莓派扬声器；树莓派麦克风监听继续送到浏览器，后台识别、统计与录音暂停，避免把对讲声算成鸟叫。外放时建议调低监听音量或戴耳机，减少回声。';
        } else {
            hint.textContent = '实时对讲会把浏览器麦克风声音送到树莓派扬声器；对讲期间浏览器监听保持开启，后台识别、统计和录音暂停，结束后短暂等待回声衰减再恢复。';
        }
    }

    function downsampleTalk(input, inRate, outRate) {
        if (!input || !input.length) return new Int16Array(0);
        if (inRate <= outRate) {
            const out = new Int16Array(input.length);
            for (let i = 0; i < input.length; i++) {
                const v = Math.max(-1, Math.min(1, input[i]));
                out[i] = Math.max(-32768, Math.min(32767, Math.round(v * 32767)));
            }
            return out;
        }
        const ratio = inRate / outRate;
        const outLen = Math.max(1, Math.floor(input.length / ratio));
        const out = new Int16Array(outLen);
        for (let i = 0; i < outLen; i++) {
            const from = Math.floor(i * ratio);
            const to = Math.max(from + 1, Math.min(input.length, Math.floor((i + 1) * ratio)));
            let sum = 0;
            for (let j = from; j < to; j++) sum += input[j];
            const v = sum / Math.max(1, to - from);
            out[i] = Math.max(-32768, Math.min(32767, Math.round(v * 32767)));
        }
        return out;
    }

    function enqueueTalkSamples(samples) {
        const ws = talk.ws;
        if (!ws || ws.readyState !== WebSocket.OPEN || !samples.length) return;
        let offset = 0;
        while (offset < samples.length) {
            const room = TALK_CHUNK_SAMPLES - talk.txLen;
            const take = Math.min(room, samples.length - offset);
            talk.txBuf.set(samples.subarray(offset, offset + take), talk.txLen);
            talk.txLen += take;
            offset += take;
            if (talk.txLen === TALK_CHUNK_SAMPLES) {
                if (ws.bufferedAmount < 32000) {
                    try {
                        ws.send(talk.txBuf.slice(0, TALK_CHUNK_SAMPLES).buffer);
                    } catch (_) {}
                }
                talk.txLen = 0;
            }
        }
    }

    function cleanupTalk() {
        const old = {
            ws: talk.ws,
            ctx: talk.ctx,
            stream: talk.stream,
            source: talk.source,
            processor: talk.processor,
            silentGain: talk.silentGain,
        };
        talk.active = false;
        talk.starting = false;
        talk.ws = null;
        talk.ctx = null;
        talk.stream = null;
        talk.source = null;
        talk.processor = null;
        talk.silentGain = null;
        talk.txLen = 0;
        if (old.processor) {
            old.processor.onaudioprocess = null;
            try { old.processor.disconnect(); } catch (_) {}
        }
        if (old.source) {
            try { old.source.disconnect(); } catch (_) {}
        }
        if (old.silentGain) {
            try { old.silentGain.disconnect(); } catch (_) {}
        }
        if (old.stream) {
            old.stream.getTracks().forEach((track) => {
                try { track.stop(); } catch (_) {}
            });
        }
        if (old.ctx) {
            try { old.ctx.close().catch(() => {}); } catch (_) {}
        }
        if (old.ws) {
            old.ws.onopen = null;
            old.ws.onmessage = null;
            old.ws.onerror = null;
            old.ws.onclose = null;
            try { old.ws.close(); } catch (_) {}
        }
        state.remoteTalkbackActive = false;
        monitor.nextTime = 0;
        applyMonitorVolume();
        syncPlayerUI();
        updateTalkUI();
    }

    async function getTalkMicStream() {
        const base = {
            echoCancellation: true,
            noiseSuppression: true,
            autoGainControl: true,
        };
        try {
            return await navigator.mediaDevices.getUserMedia({
                audio: { ...base, channelCount: 1 },
                video: false,
            });
        } catch (err) {
            if (!err || (err.name !== 'OverconstrainedError' && err.name !== 'TypeError')) throw err;
        }
        try {
            return await navigator.mediaDevices.getUserMedia({ audio: base, video: false });
        } catch (err) {
            if (!err || (err.name !== 'OverconstrainedError' && err.name !== 'TypeError')) throw err;
        }
        return navigator.mediaDevices.getUserMedia({ audio: true, video: false });
    }

    async function startTalk() {
        if (talk.active || talk.starting) return;
        if (!talkSupported()) {
            updateTalkUI();
            toast('当前页面不是 HTTPS 或 localhost，浏览器不允许使用麦克风', 'error');
            return;
        }
        talk.starting = true;
        updateTalkUI();
        let ctx = null;
        let mediaStream = null;
        let ws = null;
        try {
            const AudioCtx = window.AudioContext || window.webkitAudioContext;
            if (!AudioCtx) throw new Error('当前浏览器不支持 Web Audio');
            try {
                ctx = new AudioCtx({ sampleRate: TALK_RATE, latencyHint: 'interactive' });
            } catch (_) {
                ctx = new AudioCtx();
            }
            ctx.resume().catch(() => {});
            if (state.playingId) {
                try {
                    applyPlayerStatus(await api('/api/stop', { method: 'POST' }));
                } catch (_) {}
            }
            stopBrowserClip();
            mediaStream = await getTalkMicStream();
            const proto = location.protocol === 'https:' ? 'wss:' : 'ws:';
            ws = new WebSocket(`${proto}//${location.host}/ws/talk`);
            ws.binaryType = 'arraybuffer';
            await new Promise((resolve, reject) => {
                const timer = setTimeout(() => reject(new Error('连接对讲服务超时')), 6000);
                ws.onopen = () => {};
                ws.onerror = () => {
                    clearTimeout(timer);
                    reject(new Error('无法连接对讲服务'));
                };
                ws.onclose = () => {
                    clearTimeout(timer);
                    reject(new Error('对讲服务已关闭'));
                };
                ws.onmessage = (event) => {
                    if (typeof event.data !== 'string') return;
                    let msg;
                    try {
                        msg = JSON.parse(event.data);
                    } catch (_) {
                        return;
                    }
                    if (msg.kind === 'hello') {
                        clearTimeout(timer);
                        resolve();
                    } else if (msg.kind === 'error') {
                        clearTimeout(timer);
                        reject(new Error(msg.message || '无法启动对讲'));
                    }
                };
            });
            if (ctx.state === 'suspended') {
                try { await ctx.resume(); } catch (_) {}
            }
            const source = ctx.createMediaStreamSource(mediaStream);
            const processor = ctx.createScriptProcessor(1024, 1, 1);
            const silent = ctx.createGain();
            silent.gain.value = 0;
            source.connect(processor);
            processor.connect(silent);
            silent.connect(ctx.destination);
            talk.ws = ws;
            talk.ctx = ctx;
            talk.stream = mediaStream;
            talk.source = source;
            talk.processor = processor;
            talk.silentGain = silent;
            talk.txLen = 0;
            talk.active = true;
            talk.starting = false;
            const liveWs = ws;
            ws.onmessage = (event) => {
                if (talk.ws !== liveWs || typeof event.data !== 'string') return;
                let msg;
                try {
                    msg = JSON.parse(event.data);
                } catch (_) {
                    return;
                }
                if (msg.kind === 'error') {
                    toast(msg.message || '对讲出错', 'error');
                    cleanupTalk();
                }
            };
            ws.onerror = () => {};
            ws.onclose = () => {
                if (talk.ws !== liveWs) return;
                const wasActive = talk.active;
                cleanupTalk();
                if (wasActive) toast('对讲连接已断开', 'error');
            };
            processor.onaudioprocess = (event) => {
                if (!talk.active || talk.ws !== liveWs) return;
                const input = event.inputBuffer.getChannelData(0);
                if (!input || !input.length) return;
                enqueueTalkSamples(downsampleTalk(input, ctx.sampleRate, TALK_RATE));
            };
            applyMonitorVolume();
            syncPlayerUI();
            updateTalkUI();
            toast('已开始对讲，浏览器监听保持开启，后台识别与录音已暂停', 'info');
        } catch (err) {
            if (ws) {
                ws.onopen = null;
                ws.onmessage = null;
                ws.onerror = null;
                ws.onclose = null;
                try { ws.close(); } catch (_) {}
            }
            if (mediaStream) {
                mediaStream.getTracks().forEach((track) => {
                    try { track.stop(); } catch (_) {}
                });
            }
            if (ctx) {
                try { ctx.close().catch(() => {}); } catch (_) {}
            }
            cleanupTalk();
            let msg = err && err.message ? err.message : '无法开始对讲';
            if (err && err.name === 'NotAllowedError') msg = '浏览器麦克风权限被拒绝，请在地址栏允许麦克风后重试';
            else if (err && err.name === 'NotFoundError') msg = '没有找到可用的浏览器麦克风';
            toast(msg, 'error');
        }
    }

    function stopTalk() {
        if (!talk.active && !talk.starting) return;
        const wasActive = talk.active;
        cleanupTalk();
        if (wasActive) toast('已结束对讲，后台识别与录音即将恢复', 'info');
    }

    $('talkBtn').addEventListener('click', () => {
        if (talk.active) stopTalk();
        else startTalk();
    });

    window.addEventListener('beforeunload', () => {
        if (talk.active || talk.starting) cleanupTalk();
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

    function updateClipMarkUI(card, label, source = null) {
        const value = normalizeClipLabel(label);
        const auto = !!value && source === 'prelabel';
        card.classList.toggle('marked-budgie', value === 'budgie');
        card.classList.toggle('marked-other-bird', value === 'other_bird');
        card.classList.toggle('marked-not-bird', value === 'not_bird');
        card.classList.toggle('auto-labeled', auto);
        card.querySelectorAll('.mark-btn').forEach((btn) => {
            const actionValue = value === 'other_bird' ? 'other-bird' : value === 'not_bird' ? 'not-bird' : value;
            const active = btn.dataset.action === `mark-${actionValue}`;
            btn.classList.toggle('active', active);
            btn.setAttribute('aria-pressed', active ? 'true' : 'false');
            const baseTitle = btn.dataset.baseTitle || '';
            btn.title = active && auto
                ? `${clipLabelText(value)}为自动预标注，尚未人工确认；点击确认为人工标记（不会清除）`
                : baseTitle;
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
        const data = state.clipData || { clips: [], count: 0, today_count: 0, total_bytes: 0, library_bytes: 0, total_audio_bytes: 0 };
        const clips = Array.isArray(data.clips) ? data.clips : [];
        const todayCount = Number(data.today_count) || 0;
        const totalCount = Number(data.count) || 0;
        $('clipsTabBadge').textContent = String(todayCount);
        $('clipsTabBadge').title = `今日新增 ${todayCount} 段（累计 ${totalCount} 段）`;
        $('clipsTabBadge').setAttribute('aria-label', `今日新增 ${todayCount} 段，累计 ${totalCount} 段`);
        $('clipsStorage').textContent = `叫声录音 ${fmtBytes(data.total_bytes)} · 累计 ${totalCount} 段`;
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
            const analyzeBtn = el('button', 'clip-mini-btn clip-analyze-btn', '分析');
            analyzeBtn.type = 'button';
            analyzeBtn.dataset.action = 'analyze-clip';
            analyzeBtn.title = '在「参考分析」面板查看这段录音';
            analyzeBtn.setAttribute('aria-label', `分析录音 ${fmtClipTime(clip.ts)}`);
            top.appendChild(analyzeBtn);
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
            budgieBtn.dataset.baseTitle = '标记为虎皮鹦鹉（再次点击取消标记；自动预标注首次点击为确认）';
            const otherBirdBtn = el('button', 'mark-btn');
            otherBirdBtn.type = 'button';
            otherBirdBtn.dataset.action = 'mark-other-bird';
            otherBirdBtn.textContent = '其他鸟';
            otherBirdBtn.dataset.baseTitle = '标记为其他鸟叫（单列统计，不计入虎皮叫声；再次点击取消标记）';
            const notBirdBtn = el('button', 'mark-btn');
            notBirdBtn.type = 'button';
            notBirdBtn.dataset.action = 'mark-not-bird';
            notBirdBtn.textContent = '非鸟叫';
            notBirdBtn.dataset.baseTitle = '标记为非鸟叫（从统计中剔除；再次点击取消标记）';
            markGroup.appendChild(budgieBtn);
            markGroup.appendChild(otherBirdBtn);
            markGroup.appendChild(notBirdBtn);
            card.appendChild(markGroup);
            updateClipMarkUI(card, label, clip.manual_label_source);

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
        const currentSource = clip.manual_label_source || null;
        const target = action === 'mark-budgie' ? 'budgie'
            : action === 'mark-other-bird' ? 'other_bird'
                : 'not_bird';
        const next = current === target && currentSource !== 'prelabel' ? null : target;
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
                updateClipMarkUI(card, label, source);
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
        if (editor) {
            editor.dataset.closed = '1';
            editor.remove();
        }
        card.classList.remove('editing');
    }

    async function saveClipNote(card, editor) {
        const clipId = card.dataset.id;
        if (!clipId || !editor || editor.dataset.saving === '1' || editor.dataset.closed === '1') return;
        const clip = state.clips.find((c) => c.id === clipId);
        if (!clip) return;
        const area = editor.querySelector('.clip-note-input');
        if (!area) return;
        const raw = area.value.trim();
        const current = typeof clip.note === 'string' ? clip.note : '';
        if (raw === current) {
            closeClipNoteEditor(card, editor);
            return;
        }
        editor.dataset.saving = '1';
        area.readOnly = true;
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
        } catch (err) {
            delete editor.dataset.saving;
            area.readOnly = false;
            if (editor.isConnected) area.focus();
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
        actions.appendChild(el('span', 'clip-note-hint', '点击其他位置自动保存 · Ctrl+Enter 立即保存 · Esc 取消'));
        editor.appendChild(area);
        editor.appendChild(actions);
        card.appendChild(editor);
        area.addEventListener('keydown', (event) => {
            if (event.key === 'Escape') {
                event.preventDefault();
                closeClipNoteEditor(card, editor);
            } else if ((event.ctrlKey || event.metaKey) && event.key === 'Enter') {
                event.preventDefault();
                saveClipNote(card, editor);
            }
        });
        editor.addEventListener('focusout', (event) => {
            if (event.relatedTarget && editor.contains(event.relatedTarget)) return;
            saveClipNote(card, editor);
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
        } else if (action === 'analyze-clip') {
            const clip = state.clips.find((c) => c.id === card.dataset.id);
            if (clip) analyzeClip(clip);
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
    const statsUi = {
        tab: 'overview',
        data: null,
        dataError: null,
        weather: null,
        weatherAt: 0,
        weatherLoading: false,
        weatherError: null,
        system: null,
        systemAt: 0,
        systemLoading: false,
        systemError: null,
    };
    const WEATHER_TTL_MS = 10 * 60 * 1000;
    const WEATHER_CACHE_KEY = 'budgie.weather.jingyang';
    const WEATHER_URL = 'https://api.open-meteo.com/v1/forecast?latitude=31.14&longitude=104.40&current=temperature_2m,relative_humidity_2m,apparent_temperature,precipitation,weather_code,wind_speed_10m,wind_direction_10m&daily=temperature_2m_max,temperature_2m_min,precipitation_probability_max&wind_speed_unit=ms&timezone=Asia%2FShanghai&forecast_days=1';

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

    function appendRangeNote(body, data, extra) {
        const p = data.power || {};
        const price = Number(p.price_per_kwh || 0);
        const parts = [
            `统计范围 ${data.start} 至 ${data.end}（${data.range_days} 天）`,
            `电价 ${price.toFixed(2)} 元/kWh`,
        ];
        if (extra) parts.push(extra);
        body.appendChild(el('div', 'stats-range-note', parts.join(' · ')));
    }

    function svgEl(tag, attrs) {
        const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
        if (attrs) {
            Object.entries(attrs).forEach(([key, value]) => {
                if (value !== undefined && value !== null) node.setAttribute(key, String(value));
            });
        }
        return node;
    }

    function numOrNull(value) {
        if (value === null || value === undefined || value === '') return null;
        const n = Number(value);
        return Number.isFinite(n) ? n : null;
    }

    function fmtNum(value, digits = 1) {
        const n = Number(value);
        if (!Number.isFinite(n)) return '—';
        return n.toFixed(digits);
    }

    function fmtSize(bytes) {
        const n = Number(bytes);
        if (!Number.isFinite(n) || n <= 0) return '0 B';
        if (n >= 1024 ** 4) return `${(n / 1024 ** 4).toFixed(2)} TB`;
        if (n >= 1024 ** 3) return `${(n / 1024 ** 3).toFixed(2)} GB`;
        if (n >= 1024 ** 2) return `${(n / 1024 ** 2).toFixed(1)} MB`;
        if (n >= 1024) return `${(n / 1024).toFixed(1)} KB`;
        return `${Math.round(n)} B`;
    }

    function formatMetric(value, decimals = 0) {
        const n = Number(value);
        if (!Number.isFinite(n)) return '0';
        if (!decimals) return String(Math.round(n));
        return n.toFixed(decimals);
    }

    function formatClock(ms) {
        const n = Number(ms);
        if (!Number.isFinite(n)) return '—';
        return new Date(n).toLocaleTimeString('zh-CN', {
            hour12: false,
            hour: '2-digit',
            minute: '2-digit',
            second: '2-digit',
        });
    }

    function fmtUptime(seconds) {
        const n = Number(seconds);
        if (!Number.isFinite(n) || n < 0) return '—';
        if (n < 60) return `${Math.round(n)} 秒`;
        const days = Math.floor(n / 86400);
        const hours = Math.floor((n % 86400) / 3600);
        const mins = Math.floor((n % 3600) / 60);
        if (days > 0) return `${days} 天 ${hours} 小时`;
        if (hours > 0) return `${hours} 小时 ${mins} 分`;
        return `${mins} 分钟`;
    }

    function renderHourlyBlock(data) {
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
        return hourWrap;
    }

    function renderRecentBlock(data) {
        const recentWrap = el('div', 'stats-block');
        recentWrap.appendChild(el('h3', 'stats-block-title', '最近记录'));
        if (!Array.isArray(data.recent) || !data.recent.length) {
            recentWrap.appendChild(el('p', 'empty-hint', '所选时间段内还没有记录。'));
            return recentWrap;
        }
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
        return recentWrap;
    }

    function renderOverviewTab(body, data) {
        appendRangeNote(body, data, '只统计鸟叫');

        const p = data.power || {};
        const price = Number(p.price_per_kwh || 0);
        const cost = Number(p.cost_cny || 0);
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
        cols.appendChild(renderHourlyBlock(data));
        cols.appendChild(renderRecentBlock(data));
        body.appendChild(cols);

        const notes = el('div', 'stats-notes');
        if (p.note) notes.appendChild(el('p', 'stats-note', p.note));
        if (p.cost_note) notes.appendChild(el('p', 'stats-note', p.cost_note));
        if (p.price_reference) notes.appendChild(el('p', 'stats-note stats-note-reference', p.price_reference));
        notes.appendChild(el('p', 'stats-note', '「虎皮鹦鹉叫」只统计鸟叫（惊叫/乞食/联络/鸣叫），未标记的自动识别默认计入虎皮；标记为「其他鸟」的录音单列为其他鸟叫，不计入虎皮次数；标记为「非鸟叫」或删除后从统计中剔除；扑翅声单独记录，不计数也不计入叫声次数；安静片段与环境噪声归为其他声音，不计数也不保存录音。'));
        notes.appendChild(el('p', 'stats-note', '统计由树莓派麦克风常驻监听自动累计；只有在树莓派扬声器播放教说/样本或语音对讲期间暂停计数，浏览器回放录音不会暂停后台监听。'));
        body.appendChild(notes);
    }

    const TREND_METRICS = [
        { key: 'calls', title: '虎皮鹦鹉叫', unit: '次', color: '#2dd4bf', decimals: 0 },
        { key: 'other_bird_count', title: '其他鸟叫', unit: '次', color: '#fbbf24', decimals: 0 },
        { key: 'flap_count', title: '扑翅声', unit: '次', color: '#a78bfa', decimals: 0 },
        { key: 'other_count', title: '其他声音', unit: '次', color: '#94a3b8', decimals: 0 },
        { key: 'energy_wh', title: '估算耗电', unit: 'Wh', color: '#38bdf8', decimals: 2 },
        { key: 'total_bird_duration_s', title: '鸟叫总时长', unit: 's', color: '#34d399', decimals: 1 },
    ];

    function renderTrendCard(metric, daily) {
        const values = daily.map((d) => Number(d[metric.key]) || 0);
        const total = values.reduce((a, b) => a + b, 0);
        const maxValue = Math.max(...values, 0);
        const card = el('div', 'trend-card');
        const head = el('div', 'trend-card-head');
        head.appendChild(el('span', 'trend-title', metric.title));
        head.appendChild(el('span', 'trend-total', `合计 ${formatMetric(total, metric.decimals)} ${metric.unit}`));
        card.appendChild(head);

        const W = 360;
        const H = 150;
        const left = 34;
        const right = 12;
        const top = 12;
        const bottom = 24;
        const plotW = W - left - right;
        const plotH = H - top - bottom;
        const yMax = maxValue > 0 ? maxValue : 1;
        const xOf = (i) => values.length === 1 ? left + plotW / 2 : left + (i / (values.length - 1)) * plotW;
        const yOf = (v) => top + plotH - (Math.max(0, v) / yMax) * plotH;
        const svg = svgEl('svg', {
            viewBox: `0 0 ${W} ${H}`,
            class: 'trend-svg',
            role: 'img',
            'aria-label': `${metric.title}每日走势`,
        });

        [0, 0.5, 1].forEach((ratio) => {
            const y = top + plotH - ratio * plotH;
            svg.appendChild(svgEl('line', {
                x1: left,
                y1: y,
                x2: W - right,
                y2: y,
                stroke: 'rgba(148,163,184,0.14)',
                'stroke-width': 1,
                'stroke-dasharray': ratio === 0 ? '' : '3 4',
            }));
            const label = svgEl('text', {
                x: left - 6,
                y: y + 3.5,
                'text-anchor': 'end',
                class: 'trend-axis-text',
            });
            label.textContent = formatMetric(yMax * ratio, metric.decimals);
            svg.appendChild(label);
        });

        if (maxValue <= 0) {
            const empty = svgEl('text', {
                x: left + plotW / 2,
                y: top + plotH / 2,
                'text-anchor': 'middle',
                class: 'trend-empty-text',
            });
            empty.textContent = '暂无记录';
            svg.appendChild(empty);
        } else {
            const points = values.map((v, i) => `${xOf(i).toFixed(1)},${yOf(v).toFixed(1)}`).join(' ');
            const areaPath = `M ${xOf(0).toFixed(1)} ${top + plotH} L ${values.map((v, i) => `${xOf(i).toFixed(1)} ${yOf(v).toFixed(1)}`).join(' L ')} L ${xOf(values.length - 1).toFixed(1)} ${top + plotH} Z`;
            svg.appendChild(svgEl('path', {
                d: areaPath,
                fill: metric.color,
                'fill-opacity': 0.12,
                stroke: 'none',
            }));
            svg.appendChild(svgEl('polyline', {
                points,
                fill: 'none',
                stroke: metric.color,
                'stroke-width': 2,
                'stroke-linejoin': 'round',
                'stroke-linecap': 'round',
                'vector-effect': 'non-scaling-stroke',
            }));
            if (values.length <= 45) {
                values.forEach((v, i) => {
                    const dot = svgEl('circle', {
                        cx: xOf(i).toFixed(1),
                        cy: yOf(v).toFixed(1),
                        r: values.length > 20 ? 2 : 2.7,
                        fill: metric.color,
                        stroke: 'rgba(6,12,24,0.9)',
                        'stroke-width': 1,
                    });
                    const tip = svgEl('title');
                    tip.textContent = `${daily[i].date}：${formatMetric(v, metric.decimals)} ${metric.unit}`;
                    dot.appendChild(tip);
                    svg.appendChild(dot);
                });
            }
        }

        const indices = values.length === 1
            ? [0]
            : values.length === 2
                ? [0, 1]
                : [0, Math.floor((values.length - 1) / 2), values.length - 1];
        indices.forEach((idx) => {
            const rawDate = daily[idx].date || '';
            const anchor = values.length === 1
                ? 'middle'
                : idx === 0
                    ? 'start'
                    : idx === values.length - 1
                        ? 'end'
                        : 'middle';
            const text = svgEl('text', {
                x: xOf(idx).toFixed(1),
                y: H - 6,
                'text-anchor': anchor,
                class: 'trend-axis-text',
            });
            text.textContent = rawDate.slice(5) || rawDate;
            svg.appendChild(text);
        });
        card.appendChild(svg);
        return card;
    }

    function renderTrendsTab(body, data) {
        appendRangeNote(body, data, '只统计鸟叫 · 按自然日聚合');
        const daily = Array.isArray(data.daily) ? data.daily : [];
        if (!daily.length) {
            body.appendChild(el('p', 'empty-hint', '暂无每日走势数据。'));
            return;
        }
        const grid = el('div', 'trend-grid');
        TREND_METRICS.forEach((metric) => grid.appendChild(renderTrendCard(metric, daily)));
        body.appendChild(grid);
        const notes = el('div', 'stats-notes');
        notes.appendChild(el('p', 'stats-note', '每日走势包含虎皮鹦鹉叫、其他鸟叫、扑翅声、其他声音次数、估算耗电和鸟叫总时长；未产生记录的日期按 0 显示，电费按当前输入电价估算。'));
        notes.appendChild(el('p', 'stats-note', '切换上方日期范围可查看近 7 天、近 30 天或自定义区间；悬停数据点可查看当天具体数值。'));
        body.appendChild(notes);
    }

    function stateColor(state) {
        if (state === 'alarm') return '#f87171';
        if (state === 'begging') return '#fbbf24';
        if (state === 'contact') return '#38bdf8';
        if (state === 'chatter') return '#34d399';
        if (state === 'flap') return '#a78bfa';
        if (state === 'calm') return '#94a3b8';
        if (state === 'other') return '#64748b';
        return '#94a3b8';
    }

    function buildRoseChart(activeStates, total) {
        const maxCount = Math.max(...activeStates.map((s) => Number(s.count) || 0), 1);
        const n = activeStates.length;
        const cx = 200;
        const cy = 160;
        const maxR = 88;
        const svg = svgEl('svg', {
            viewBox: '0 0 400 320',
            class: 'rose-svg',
            role: 'img',
            'aria-label': '鸟叫状态分布玫瑰图',
        });
        [0.33, 0.66, 1].forEach((ratio) => {
            svg.appendChild(svgEl('circle', {
                cx,
                cy,
                r: maxR * ratio,
                fill: 'none',
                stroke: 'rgba(148,163,184,0.16)',
                'stroke-width': 1,
                'stroke-dasharray': ratio === 1 ? '' : '3 4',
            }));
        });
        const step = Math.PI * 2 / n;
        const startBase = -Math.PI / 2 - step / 2;
        const gap = n === 1 ? 0 : 0.05;
        activeStates.forEach((state, i) => {
            const count = Number(state.count) || 0;
            const r = Math.max(10, maxR * Math.sqrt(count / maxCount));
            const color = stateColor(state.state);
            let shape;
            if (n === 1) {
                shape = svgEl('circle', {
                    cx,
                    cy,
                    r,
                    fill: color,
                    'fill-opacity': 0.82,
                    stroke: 'rgba(5,9,18,0.85)',
                    'stroke-width': 1.5,
                });
            } else {
                const a0 = startBase + i * step + gap / 2;
                const a1 = startBase + (i + 1) * step - gap / 2;
                const x0 = cx + r * Math.cos(a0);
                const y0 = cy + r * Math.sin(a0);
                const x1 = cx + r * Math.cos(a1);
                const y1 = cy + r * Math.sin(a1);
                const large = a1 - a0 > Math.PI ? 1 : 0;
                const d = `M ${cx} ${cy} L ${x0.toFixed(1)} ${y0.toFixed(1)} A ${r.toFixed(1)} ${r.toFixed(1)} 0 ${large} 1 ${x1.toFixed(1)} ${y1.toFixed(1)} Z`;
                shape = svgEl('path', {
                    d,
                    fill: color,
                    'fill-opacity': 0.82,
                    stroke: 'rgba(5,9,18,0.85)',
                    'stroke-width': 1.5,
                    'stroke-linejoin': 'round',
                });
            }
            const title = svgEl('title');
            const pct = total ? ((count / total) * 100).toFixed(1) : '0.0';
            title.textContent = `${state.label || state.state}：${count} 次（${pct}%）`;
            shape.appendChild(title);
            svg.appendChild(shape);

            const mid = n === 1 ? -Math.PI / 2 : startBase + (i + 0.5) * step;
            const labelRadius = maxR + 24;
            const lx = cx + labelRadius * Math.cos(mid);
            const ly = cy + labelRadius * Math.sin(mid);
            const cos = Math.cos(mid);
            const label = svgEl('text', {
                x: lx.toFixed(1),
                y: (ly + 4).toFixed(1),
                'text-anchor': cos > 0.25 ? 'start' : cos < -0.25 ? 'end' : 'middle',
                fill: color,
                'font-size': 11,
                'font-weight': 600,
            });
            label.textContent = state.label || state.state;
            svg.appendChild(label);
        });
        return svg;
    }

    function renderStatesTab(body, data) {
        appendRangeNote(body, data, '只统计鸟叫（不含扑翅声与其他声音）');
        const breakdown = Array.isArray(data.state_breakdown) ? data.state_breakdown : [];
        const activeStates = breakdown.filter((s) => Number(s.count) > 0);
        const block = el('div', 'stats-block rose-block');
        block.appendChild(el('h3', 'stats-block-title', '状态分布 · 玫瑰图'));
        if (!activeStates.length) {
            block.appendChild(el('p', 'empty-hint', '所选时间段内还没有记录到鸟叫。'));
        } else {
            const total = activeStates.reduce((sum, s) => sum + (Number(s.count) || 0), 0);
            block.appendChild(el('p', 'panel-sub stats-sub', '花瓣半径按鸟叫次数开方缩放，面积与次数成比例；百分比为该状态占全部鸟叫的比例。'));
            const wrap = el('div', 'rose-wrap');
            wrap.appendChild(buildRoseChart(activeStates, total));
            const legend = el('div', 'rose-legend');
            activeStates.forEach((s) => {
                const row = el('div', 'rose-legend-row');
                const dot = el('span', 'rose-dot');
                dot.style.background = stateColor(s.state);
                row.appendChild(dot);
                row.appendChild(el('span', 'rose-legend-label', s.label || s.state));
                row.appendChild(el('span', 'rose-legend-count', `${s.count} 次`));
                row.appendChild(el('span', 'rose-legend-pct', `${((Number(s.count) / total) * 100).toFixed(1)}%`));
                legend.appendChild(row);
            });
            wrap.appendChild(legend);
            block.appendChild(wrap);
        }
        body.appendChild(block);

        if (Array.isArray(data.type_breakdown) && data.type_breakdown.length) {
            const typeBlock = el('div', 'stats-block');
            typeBlock.appendChild(el('h3', 'stats-block-title', '音节类型分布'));
            const chips = el('div', 'type-chips');
            data.type_breakdown.forEach((t) => {
                chips.appendChild(el('span', `type-badge ${t.type}`, `${t.label} ×${t.count}`));
            });
            typeBlock.appendChild(chips);
            body.appendChild(typeBlock);
        }
        const notes = el('div', 'stats-notes');
        notes.appendChild(el('p', 'stats-note', '状态分布只统计鸟叫（惊叫/乞食/联络/鸣叫），不含扑翅声和其他声音；花瓣为各状态相对次数占比，悬停花瓣或查看右侧图例可读具体次数与百分比。'));
        body.appendChild(notes);
    }

    function weatherCodeInfo(code) {
        const c = Number(code);
        if (!Number.isFinite(c)) return { label: '未知', icon: 'cloud' };
        if (c === 0) return { label: '晴', icon: 'sun' };
        if (c === 1) return { label: '大致晴朗', icon: 'sun' };
        if (c === 2) return { label: '局部多云', icon: 'partly' };
        if (c === 3) return { label: '阴', icon: 'cloud' };
        if (c === 45 || c === 48) return { label: '雾', icon: 'fog' };
        if (c >= 51 && c <= 57) return { label: '毛毛雨', icon: 'rain' };
        if (c >= 61 && c <= 67) return { label: '雨', icon: 'rain' };
        if (c >= 71 && c <= 77) return { label: '雪', icon: 'snow' };
        if (c >= 80 && c <= 82) return { label: '阵雨', icon: 'rain' };
        if (c === 85 || c === 86) return { label: '阵雪', icon: 'snow' };
        if (c >= 95 && c <= 99) return { label: '雷雨', icon: 'thunder' };
        return { label: '其他', icon: 'cloud' };
    }

    function weatherIconSvg(icon) {
        const sun = '<circle cx="24" cy="24" r="8" fill="#fbbf24"/><g stroke="#fbbf24" stroke-width="2.4" stroke-linecap="round"><path d="M24 7v5M24 36v5M7 24h5M36 24h5M12 12l3.5 3.5M32.5 32.5L36 36M36 12l-3.5 3.5M15.5 32.5L12 36"/></g>';
        const cloud = '<path d="M15 34h20a7 7 0 0 0 1.2-13.9A10.5 10.5 0 0 0 15.4 17 7 7 0 0 0 15 34z" fill="#e2e8f0"/>';
        let inner;
        if (icon === 'sun') inner = sun;
        else if (icon === 'partly') inner = `<g transform="translate(8 -5) scale(0.8)">${sun}</g>${cloud}`;
        else if (icon === 'rain') inner = `${cloud}<g stroke="#38bdf8" stroke-width="2.4" stroke-linecap="round"><path d="M18 37l-2 5M26 37l-2 5M34 37l-2 5"/></g>`;
        else if (icon === 'snow') inner = `${cloud}<g fill="#7dd3fc"><circle cx="17" cy="40" r="2"/><circle cx="25" cy="42" r="2"/><circle cx="33" cy="40" r="2"/></g>`;
        else if (icon === 'thunder') inner = `${cloud}<path d="M26 35l-5 8h5l-2 6 7-9h-5z" fill="#fbbf24"/>`;
        else if (icon === 'fog') inner = `${cloud}<g stroke="#94a3b8" stroke-width="2.2" stroke-linecap="round"><path d="M12 38h24M15 43h18"/></g>`;
        else inner = cloud;
        return `<svg viewBox="0 0 48 48" aria-hidden="true">${inner}</svg>`;
    }

    function windDirText(deg) {
        const dirs = ['北', '东北', '东', '东南', '南', '西南', '西', '西北'];
        const n = Number(deg);
        if (!Number.isFinite(n)) return '—';
        const idx = Math.round(((n % 360 + 360) % 360) / 45) % 8;
        return `${dirs[idx]}风`;
    }

    function formatWeatherTime(iso) {
        const s = String(iso || '');
        const date = s.slice(5, 10);
        const time = s.slice(11, 16);
        if (date && time) return `${date} ${time}`;
        return time || date || '—';
    }

    function readWeatherCache() {
        try {
            const raw = JSON.parse(localStorage.getItem(WEATHER_CACHE_KEY) || 'null');
            if (raw && raw.data && typeof raw.savedAt === 'number') return raw;
        } catch (_) {}
        return null;
    }

    function saveWeatherCache(data) {
        try {
            localStorage.setItem(WEATHER_CACHE_KEY, JSON.stringify({ savedAt: data.fetchedAt, data }));
        } catch (_) {}
    }

    function normalizeWeather(raw, fetchedAt) {
        const cur = (raw && raw.current) || {};
        const day = (raw && raw.daily) || {};
        const first = (value) => Array.isArray(value) && value.length ? value[0] : null;
        return {
            fetchedAt,
            time: cur.time || '',
            temperature: numOrNull(cur.temperature_2m),
            apparent: numOrNull(cur.apparent_temperature),
            humidity: numOrNull(cur.relative_humidity_2m),
            precipitation: numOrNull(cur.precipitation),
            weatherCode: numOrNull(cur.weather_code),
            windSpeed: numOrNull(cur.wind_speed_10m),
            windDirection: numOrNull(cur.wind_direction_10m),
            tempMax: numOrNull(first(day.temperature_2m_max)),
            tempMin: numOrNull(first(day.temperature_2m_min)),
            precipProb: numOrNull(first(day.precipitation_probability_max)),
        };
    }

    async function loadWeather(force = false) {
        const now = Date.now();
        if (!statsUi.weather) {
            const cached = readWeatherCache();
            if (cached && cached.data) {
                statsUi.weather = cached.data;
                statsUi.weatherAt = cached.savedAt || 0;
            }
        }
        if (!force && statsUi.weather && now - statsUi.weatherAt < WEATHER_TTL_MS) {
            if (statsUi.tab === 'weather') renderStatsPanel();
            return;
        }
        if (statsUi.weatherLoading) return;
        statsUi.weatherLoading = true;
        statsUi.weatherError = null;
        if (statsUi.tab === 'weather') renderStatsPanel();
        try {
            const resp = await fetch(WEATHER_URL, { cache: 'no-store' });
            if (!resp.ok) throw new Error(`天气接口返回 ${resp.status}`);
            const raw = await resp.json();
            const data = normalizeWeather(raw, Date.now());
            if (data.temperature == null) throw new Error('天气数据格式异常');
            statsUi.weather = data;
            statsUi.weatherAt = data.fetchedAt;
            saveWeatherCache(data);
        } catch (err) {
            statsUi.weatherError = err && err.message ? err.message : '天气获取失败';
        } finally {
            statsUi.weatherLoading = false;
            if (statsUi.tab === 'weather') renderStatsPanel();
        }
    }

    function weatherMetric(label, value, sub) {
        const tile = el('div', 'weather-metric');
        tile.appendChild(el('div', 'weather-metric-label', label));
        tile.appendChild(el('div', 'weather-metric-value', value));
        if (sub) tile.appendChild(el('div', 'weather-metric-sub', sub));
        return tile;
    }

    function renderWeatherTab(body) {
        body.appendChild(el('div', 'stats-range-note', '四川德阳 · 旌阳区（约 31.14°N, 104.40°E） · 数据来自 Open-Meteo，由浏览器直接获取'));
        const w = statsUi.weather;
        if (!w && (statsUi.weatherLoading || !statsUi.weatherError)) {
            body.appendChild(el('p', 'empty-hint', '正在获取旌阳区天气…'));
            return;
        }
        if (!w) {
            const box = el('div', 'weather-state');
            box.appendChild(el('p', 'empty-hint', `天气获取失败：${statsUi.weatherError || '无法连接天气服务'}`));
            const retry = el('button', 'btn ghost small', '重新获取');
            retry.type = 'button';
            retry.addEventListener('click', () => loadWeather(true));
            box.appendChild(retry);
            body.appendChild(box);
            return;
        }
        const info = weatherCodeInfo(w.weatherCode);
        const card = el('div', 'weather-card');
        const head = el('div', 'weather-head');
        const place = el('div', 'weather-place');
        place.appendChild(el('div', 'weather-place-name', '四川德阳 · 旌阳区'));
        place.appendChild(el('div', 'weather-place-sub',
            `天气时间 ${formatWeatherTime(w.time)} · 获取于 ${formatClock(w.fetchedAt)}`));
        head.appendChild(place);
        const refresh = el('button', 'btn ghost small', statsUi.weatherLoading ? '更新中…' : '刷新天气');
        refresh.type = 'button';
        refresh.disabled = statsUi.weatherLoading;
        refresh.addEventListener('click', () => loadWeather(true));
        head.appendChild(refresh);
        card.appendChild(head);
        if (statsUi.weatherError) {
            card.appendChild(el('p', 'weather-warning', `刷新失败，显示上次缓存：${statsUi.weatherError}`));
        }

        const main = el('div', 'weather-main');
        const icon = el('div', 'weather-icon');
        icon.innerHTML = weatherIconSvg(info.icon);
        main.appendChild(icon);
        const tempWrap = el('div', 'weather-temp-wrap');
        tempWrap.appendChild(el('div', 'weather-temp', w.temperature != null ? `${fmtNum(w.temperature, 1)}°C` : '—'));
        tempWrap.appendChild(el('div', 'weather-cond',
            `${info.label}${w.apparent != null ? ` · 体感 ${fmtNum(w.apparent, 1)}°C` : ''}`));
        main.appendChild(tempWrap);
        if (w.tempMax != null || w.tempMin != null) {
            const hilo = el('div', 'weather-hilo');
            hilo.appendChild(el('span', 'weather-hilo-item', `最高 ${fmtNum(w.tempMax, 1)}°`));
            hilo.appendChild(el('span', 'weather-hilo-item', `最低 ${fmtNum(w.tempMin, 1)}°`));
            main.appendChild(hilo);
        }
        card.appendChild(main);

        const metrics = el('div', 'weather-metrics');
        metrics.appendChild(weatherMetric('相对湿度', w.humidity != null ? `${Math.round(w.humidity)}%` : '—', 'Open-Meteo 当前值'));
        metrics.appendChild(weatherMetric(
            '风速',
            w.windSpeed != null ? `${fmtNum(w.windSpeed, 1)} m/s` : '—',
            w.windDirection != null ? `${windDirText(w.windDirection)} · ${Math.round(w.windDirection)}°` : '10 米高度风速',
        ));
        metrics.appendChild(weatherMetric('降水概率', w.precipProb != null ? `${Math.round(w.precipProb)}%` : '—', '今日最大概率'));
        metrics.appendChild(weatherMetric('降水量', w.precipitation != null ? `${fmtNum(w.precipitation, 1)} mm` : '—', '当前时段'));
        metrics.appendChild(weatherMetric('体感温度', w.apparent != null ? `${fmtNum(w.apparent, 1)}°C` : '—', '综合温度、湿度与风'));
        metrics.appendChild(weatherMetric(
            '今日温度',
            (w.tempMax != null || w.tempMin != null) ? `${fmtNum(w.tempMax, 1)}° / ${fmtNum(w.tempMin, 1)}°` : '—',
            '最高 / 最低',
        ));
        card.appendChild(metrics);
        body.appendChild(card);
        body.appendChild(el('p', 'stats-note', '天气由浏览器直接向 Open-Meteo 请求，不经过树莓派；数据缓存 10 分钟，点击「刷新天气」可立即重新获取。'));
    }

    async function loadSystem() {
        if (statsUi.systemLoading) return;
        statsUi.systemLoading = true;
        statsUi.systemError = null;
        if (!statsUi.system && statsUi.tab === 'system') renderStatsPanel();
        try {
            const data = await api('/api/system');
            statsUi.system = data;
            statsUi.systemAt = Date.now();
        } catch (err) {
            statsUi.systemError = err && err.message ? err.message : '读取系统状态失败';
        } finally {
            statsUi.systemLoading = false;
            if (statsUi.tab === 'system') renderStatsPanel();
        }
    }

    function sysCard(label, value, sub, pct, color) {
        const card = el('div', 'sys-card');
        card.appendChild(el('div', 'sys-label', label));
        card.appendChild(el('div', 'sys-value', value));
        if (pct !== null && pct !== undefined && Number.isFinite(Number(pct))) {
            const track = el('div', 'sys-bar-track');
            const fill = el('div', 'sys-bar-fill');
            fill.style.width = `${Math.max(0, Math.min(100, Number(pct)))}%`;
            if (color) fill.style.background = color;
            track.appendChild(fill);
            card.appendChild(track);
        }
        card.appendChild(el('div', 'sys-sub', sub));
        return card;
    }

    function levelColor(pct) {
        if (pct >= 90) return '#f87171';
        if (pct >= 70) return '#fbbf24';
        return '#2dd4bf';
    }

    function renderSystemTab(body) {
        body.appendChild(el('div', 'stats-range-note', '树莓派系统状态 · 采样数据直接读取 procfs/statvfs，供电状态读取 vcgencmd get_throttled，均服务端缓存 2 秒；仅在本标签打开时刷新'));
        const s = statsUi.system;
        if (!s && (statsUi.systemLoading || !statsUi.systemError)) {
            body.appendChild(el('p', 'empty-hint', '正在读取树莓派系统状态…'));
            return;
        }
        if (!s) {
            const box = el('div', 'weather-state');
            box.appendChild(el('p', 'empty-hint', `读取系统状态失败：${statsUi.systemError || '无法连接树莓派'}`));
            const retry = el('button', 'btn ghost small', '重新读取');
            retry.type = 'button';
            retry.addEventListener('click', () => loadSystem());
            box.appendChild(retry);
            body.appendChild(box);
            return;
        }
        const cpu = s.cpu || {};
        const mem = s.memory || {};
        const disk = s.disk || {};
        const cpuPct = cpu.percent != null ? Number(cpu.percent) : null;
        const memPct = Number(mem.percent) || 0;
        const diskUsedPct = Number(disk.percent) || 0;
        const temp = cpu.temp_c != null ? Number(cpu.temp_c) : null;
        const tempPct = temp != null ? Math.max(0, Math.min(100, (temp / 85) * 100)) : null;
        const grid = el('div', 'sys-grid');
        grid.appendChild(sysCard(
            'CPU 使用率',
            cpuPct != null ? `${cpuPct.toFixed(1)}%` : '—',
            `${cpu.cores || '—'} 核 · ${cpu.percent == null ? '等待采样' : '两次采样增量'}`,
            cpuPct,
            cpuPct != null ? levelColor(cpuPct) : null,
        ));
        grid.appendChild(sysCard(
            '内存使用',
            `${memPct.toFixed(1)}%`,
            `已用 ${fmtSize(mem.used_bytes)} / 总计 ${fmtSize(mem.total_bytes)} · 可用 ${fmtSize(mem.available_bytes)}`,
            memPct,
            levelColor(memPct),
        ));
        grid.appendChild(sysCard(
            '硬盘剩余',
            disk.total_bytes ? fmtSize(disk.free_bytes) : '—',
            disk.total_bytes ? `总计 ${fmtSize(disk.total_bytes)} · 已用 ${fmtSize(disk.used_bytes)}（${diskUsedPct.toFixed(1)}%）` : 'statvfs 不可用',
            disk.total_bytes ? diskUsedPct : null,
            levelColor(diskUsedPct),
        ));
        grid.appendChild(sysCard(
            'CPU 温度',
            temp != null ? `${temp.toFixed(1)}°C` : '—',
            temp != null ? '树莓派热区温度' : '未读取到温度传感器',
            tempPct,
            temp != null ? (temp >= 75 ? '#f87171' : temp >= 60 ? '#fbbf24' : '#2dd4bf') : null,
        ));
        grid.appendChild(sysCard(
            '服务器在线时间',
            fmtUptime(s.uptime_s),
            `系统自上次启动 · 服务进程已运行 ${fmtUptime(s.service_uptime_s)}`,
            null,
            null,
        ));
        const health = s.server_health || {};
        const disconnectCount = Number(health.disconnect_count) || 0;
        let lastDisconnect = '尚未发生';
        if (health.last_disconnect_at) {
            const dt = new Date(health.last_disconnect_at);
            if (!Number.isNaN(dt.getTime())) {
                lastDisconnect = dt.toLocaleString('zh-CN', {
                    hour12: false,
                    month: '2-digit',
                    day: '2-digit',
                    hour: '2-digit',
                    minute: '2-digit',
                    second: '2-digit',
                });
            }
        }
        grid.appendChild(sysCard(
            '断线次数',
            `${disconnectCount} 次`,
            `在线时间清零时累计（服务重启或树莓派重启 +1） · 最近：${lastDisconnect}`,
            null,
            null,
        ));
        const th = s.throttled || {};
        const activeFlags = [];
        if (th.under_voltage_now) activeFlags.push('当前欠压');
        if (th.freq_capped_now) activeFlags.push('频率受限');
        if (th.throttled_now) activeFlags.push('降频中');
        if (th.soft_temp_limit_now) activeFlags.push('软温度限频');
        const currentMask = th.available && Number.isFinite(Number(th.value))
            ? (Number(th.value) & 0xf)
            : null;
        const maskText = currentMask != null ? `0x${currentMask.toString(16)}` : '—';
        let thValue = '—';
        let thColor = null;
        let thSub = th.error || 'vcgencmd 不可用';
        if (th.available) {
            if (activeFlags.length) {
                thValue = '供电/降频异常';
                thColor = '#f87171';
                thSub = `当前掩码 ${maskText} · ${activeFlags.join('、')}`;
            } else {
                thValue = '正常';
                thColor = '#2dd4bf';
                thSub = `当前掩码 ${maskText} · 无欠压、频率受限或降频`;
            }
        }
        const thCard = sysCard('供电/降频状态', thValue, thSub, null, null);
        if (thColor) {
            const valueEl = thCard.querySelector('.sys-value');
            if (valueEl) valueEl.style.color = thColor;
        }
        grid.appendChild(thCard);
        body.appendChild(grid);

        const load = Array.isArray(cpu.load) && cpu.load.length
            ? cpu.load.map((v) => Number(v).toFixed(2)).join(' / ')
            : '—';
        const meta = el('div', 'sys-meta');
        meta.appendChild(el('span', 'sys-meta-item', `负载（1/5/15 分钟）：${load}`));
        meta.appendChild(el('span', 'sys-meta-item', `更新于：${formatClock((Number(s.updated) || 0) * 1000)}`));
        body.appendChild(meta);
        if (statsUi.systemError) {
            body.appendChild(el('p', 'weather-warning', `刷新失败，显示上次结果：${statsUi.systemError}`));
        }
        if (th.available && activeFlags.length) {
            body.appendChild(el('p', 'weather-warning', `检测到当前供电不足或降频（${activeFlags.join('、')}，当前掩码 ${maskText}）。请检查 5V 电源与 USB-C 线缆是否虚标或压降过大；持续欠压会影响树莓派稳定性。`));
        }
        body.appendChild(el('p', 'stats-note', '采样数据来自 /proc/stat、/proc/meminfo、/proc/uptime、/sys/class/thermal 与 os.statvfs；供电/降频状态来自 vcgencmd get_throttled，只展示当前状态位（当前欠压、频率受限、降频中、软温度限频），不显示历史位。CPU 使用率为两次采样之间的增量，服务端缓存 2 秒，前端仅在本标签打开时每 5 秒请求一次，读取本身几乎不占资源。服务器在线时间包含系统启动时长与服务进程运行时长；断线次数由服务端按服务启动次数统计并持久化（在线时间清零，即服务重启或树莓派重启时 +1），浏览器不再额外轮询检测。'));
    }

    function isDataStatsTab() {
        return statsUi.tab === 'overview' || statsUi.tab === 'trends' || statsUi.tab === 'states';
    }

    function renderStatsPanel() {
        const body = $('statsBody');
        if (!body) return;
        body.textContent = '';
        if (statsUi.tab === 'weather') {
            renderWeatherTab(body);
            return;
        }
        if (statsUi.tab === 'system') {
            renderSystemTab(body);
            return;
        }
        if (!statsUi.data) {
            body.appendChild(el('p', 'empty-hint',
                statsUi.dataError ? `读取统计失败：${statsUi.dataError}` : '正在读取统计…'));
            return;
        }
        if (statsUi.tab === 'trends') renderTrendsTab(body, statsUi.data);
        else if (statsUi.tab === 'states') renderStatesTab(body, statsUi.data);
        else renderOverviewTab(body, statsUi.data);
    }

    function activateStatsTab(tabName) {
        const allowed = ['overview', 'trends', 'states', 'weather', 'system'];
        if (!allowed.includes(tabName)) return;
        statsUi.tab = tabName;
        document.querySelectorAll('.stats-tab').forEach((btn) => {
            const on = btn.dataset.statsTab === tabName;
            btn.classList.toggle('active', on);
            btn.setAttribute('aria-selected', on ? 'true' : 'false');
        });
        if (tabName === 'weather') {
            if (!statsUi.weather) {
                const cached = readWeatherCache();
                if (cached && cached.data) {
                    statsUi.weather = cached.data;
                    statsUi.weatherAt = cached.savedAt || 0;
                }
            }
            renderStatsPanel();
            loadWeather();
        } else if (tabName === 'system') {
            renderStatsPanel();
            loadSystem();
        } else if (!statsUi.data) {
            renderStatsPanel();
            loadStats();
        } else {
            renderStatsPanel();
        }
    }

    const statsTabButtons = Array.from(document.querySelectorAll('.stats-tab'));
    statsTabButtons.forEach((btn, idx) => {
        btn.addEventListener('click', () => activateStatsTab(btn.dataset.statsTab));
        btn.addEventListener('keydown', (event) => {
            if (event.key !== 'ArrowRight' && event.key !== 'ArrowLeft') return;
            event.preventDefault();
            const step = event.key === 'ArrowRight' ? 1 : -1;
            const next = statsTabButtons[(idx + step + statsTabButtons.length) % statsTabButtons.length];
            activateStatsTab(next.dataset.statsTab);
            next.focus();
        });
    });

    async function loadStats() {
        try {
            const params = new URLSearchParams();
            if (statsState.start) params.set('start', statsState.start);
            if (statsState.end) params.set('end', statsState.end);
            params.set('price', String(statsState.price));
            const data = await api(`/api/stats?${params.toString()}`);
            statsUi.data = data;
            statsUi.dataError = null;
            statsState.today = data.today || statsState.today;
            if (!statsState.start || !statsState.end) {
                statsState.start = data.start;
                statsState.end = data.end;
            }
            $('statsStart').value = data.start;
            $('statsEnd').value = data.end;
            if (data.power && data.power.price_reference) {
                $('priceInput').title = data.power.price_reference;
            }
            setPresetActive(data.start, data.end, statsState.today);
            if (isDataStatsTab()) renderStatsPanel();
        } catch (err) {
            statsUi.dataError = err.message || '读取统计失败';
            if (!statsUi.data && isDataStatsTab()) renderStatsPanel();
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
        if (statsUi.tab === 'weather') {
            loadWeather(true);
            return;
        }
        if (statsUi.tab === 'system') {
            loadSystem();
            return;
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
            if (statsUi.tab === 'weather') loadWeather();
            else if (statsUi.tab === 'system') loadSystem();
            else loadStats();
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
    (function initStatsRange() {
        const today = localToday();
        statsState.today = today;
        statsState.end = today;
        statsState.start = shiftDay(today, -6);
        $('statsStart').value = statsState.start;
        $('statsEnd').value = statsState.end;
        setPresetActive(statsState.start, statsState.end, today);
    })();
    setMonitorUI(false);
    applyMonitorVolume();
    updateTalkUI();
    resizeCanvas();
    loadSounds();
    loadClips();
    pollStatus(true).then(() => {
        setMonitorUI(monitor.active);
        if (!state.quietNow) startMonitor({ manual: false });
    });
    loadStats();
    setInterval(() => {
        if (state.activeTab === 'stats' && isDataStatsTab()) loadStats();
        loadClips();
    }, 15000);
    setInterval(() => {
        if (state.activeTab !== 'stats') return;
        if (statsUi.tab === 'system') {
            loadSystem();
        } else if (statsUi.tab === 'weather') {
            const stale = statsUi.weatherAt ? Date.now() - statsUi.weatherAt > WEATHER_TTL_MS : !statsUi.weather;
            if (stale) loadWeather();
        }
    }, 5000);
})();
