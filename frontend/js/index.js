const HOST = window.location.hostname;
const BASE_URL = `http://${HOST}:8888`;
const WS_URL = `ws://${HOST}:8888`;

let currentUtterance = null;
let currentAudio = null;
const loopCheckbox = document.getElementById('loopCheckbox');
const textToSpeechInput = document.getElementById('textToSpeechInput');

function stopCurrentAudio() {
    if (currentAudio) {
        currentAudio.pause();
        currentAudio.currentTime = 0;
    }
}

async function playSound(soundId) {
    try {
        stopCurrentAudio();
        const audio = new Audio(`${BASE_URL}/sound/${soundId}`);
        audio.loop = loopCheckbox.checked;
        currentAudio = audio;
        await audio.play();
    } catch (error) {
        console.error('Error playing sound:', error);
        alert('播放声音时出错');
    }
}

function textToSpeech() {
    if (!textToSpeechInput.value.trim()) return;

    if (currentUtterance) {
        speechSynthesis.cancel();
    }

    const voices = speechSynthesis.getVoices();
    const utterance = new SpeechSynthesisUtterance(textToSpeechInput.value);
    utterance.lang = 'zh-CN';
    utterance.volume = 1;
    utterance.rate = 1;
    utterance.pitch = 1;

    const chineseVoice = voices.find(voice => voice.lang === 'zh-CN');
    if (chineseVoice) {
        utterance.voice = chineseVoice;
    }

    if (loopCheckbox.checked) {
        utterance.onend = () => speechSynthesis.speak(utterance);
    }

    currentUtterance = utterance;
    speechSynthesis.speak(utterance);
}

loopCheckbox.addEventListener('change', function() {
    if (!this.checked) {
        if (currentUtterance) {
            speechSynthesis.cancel();
        }
        stopCurrentAudio();
    }

    if (currentAudio) {
        currentAudio.loop = this.checked;
    }
});

let ws = null;
let audioContext = null;
let scriptNode = null;
let mediaStream = null;
let isCallActive = false;

async function getCompatibleUserMedia(constraints) {
    // 检查是否支持新版 API
    if (navigator.mediaDevices && navigator.mediaDevices.getUserMedia) {
        return navigator.mediaDevices.getUserMedia(constraints);
    }

    // 检查旧版 API
    const oldGetUserMedia = navigator.getUserMedia || 
                           navigator.webkitGetUserMedia ||
                           navigator.mozGetUserMedia ||
                           navigator.msGetUserMedia;

    if (!oldGetUserMedia) {
        throw new Error('您的浏览器不支持录音功能，请使用更现代的浏览器');
    }

    // 将旧版 API 转换为 Promise
    return new Promise((resolve, reject) => {
        oldGetUserMedia.call(navigator, constraints, resolve, reject);
    });
}

async function setupAudioContext() {
    try {
        const context = new AudioContext({
            sampleRate: 48000,
            latencyHint: 'interactive'
        });
        
        const stream = await getCompatibleUserMedia({
            audio: {
                channelCount: 1,
                sampleRate: 48000,
                echoCancellation: true,
                noiseSuppression: true,
                autoGainControl: false,  // 关闭自动增益控制以减少突然的音量变化
                latency: 0,
                googEchoCancellation: true,
                googNoiseSuppression: true,
                googHighpassFilter: true,
                googEchoCancellation2: true,
                googAutoGainControl: false // 关闭Chrome特定的自动增益控制
            }
        });
        
        mediaStream = stream;
        const source = context.createMediaStreamSource(stream);
        
        // 调整压缩器设置，提高灵敏度
        const compressor = context.createDynamicsCompressor();
        compressor.threshold.value = -50;   // 降低阈值，使更容易触发
        compressor.knee.value = 30;         // 更平滑的过渡
        compressor.ratio.value = 8;         // 降低压缩比，保持更自然的声音
        compressor.attack.value = 0.003;    // 快速响应
        compressor.release.value = 0.15;    // 适中的释放时间

        // 调整噪声门限设置
        const noiseGate = {
            threshold: -65,  // 大幅降低噪声门限阈值，提高灵敏度
            holdTime: 30,    // 减少保持时间，更快响应
            lastAudioTime: 0
        };
        
        const processor = context.createScriptProcessor(1024, 1, 1);
        
        processor.onaudioprocess = (audioProcessingEvent) => {
            const inputBuffer = audioProcessingEvent.inputBuffer;
            const inputData = inputBuffer.getChannelData(0);
            
            // 计算RMS和峰值电平
            let rms = 0;
            let peak = 0;
            for (let i = 0; i < inputData.length; i++) {
                rms += inputData[i] * inputData[i];
                peak = Math.max(peak, Math.abs(inputData[i]));
            }
            rms = Math.sqrt(rms / inputData.length);
            const db = 20 * Math.log10(rms);
            
            const now = Date.now();
            // 噪声门限和保持时间处理
            if (db < noiseGate.threshold && 
                (now - noiseGate.lastAudioTime) > noiseGate.holdTime) {
                return;  // 完全跳过发送
            }
            
            if (db >= noiseGate.threshold) {
                noiseGate.lastAudioTime = now;
            }
            
            // 更严格的音频处理
            const pcmData = new Int16Array(inputData.length);
            for (let i = 0; i < inputData.length; i++) {
                // 更严格的限幅和非线性压缩
                const sample = inputData[i];
                const compressed = Math.sign(sample) * Math.pow(Math.abs(sample), 1.5);
                const limited = Math.max(-0.8, Math.min(0.8, compressed));
                pcmData[i] = limited * 0x7fff;
            }
            
            if (ws && ws.readyState === WebSocket.OPEN) {
                ws.send(pcmData.buffer);
            }
        };
        
        // 音频处理链
        source.connect(compressor);
        compressor.connect(processor);
        processor.connect(context.destination);
        
        // 降低输出音量
        context.destination.channelCount = 1;
        context.destination.channelInterpretation = 'speakers';
        
        scriptNode = processor;
        return context;
    } catch (error) {
        console.error('获取麦克风失败:', error);
        throw new Error('无法访问麦克风，请确保已授予麦克风权限');
    }
}

function updateCallButton(isActive) {
    const callButton = document.getElementById('callButton');
    callButton.textContent = isActive ? '结束发送' : '开始通话';
    callButton.style.backgroundColor = isActive ? 
        'rgba(244, 67, 54, 0.5)' : 'rgba(76, 175, 80, 0.5)';
}

function cleanupResources() {
    if (ws) {
        ws.close();
        ws = null;
    }
    if (scriptNode) {
        scriptNode.disconnect();
        scriptNode = null;
    }
    if (audioContext) {
        audioContext.close();
        audioContext = null;
    }
    if (mediaStream) {
        mediaStream.getTracks().forEach(track => track.stop());
        mediaStream = null;
    }
    isCallActive = false;
    updateCallButton(false);
}

async function startCall() {
    try {
        ws = new WebSocket(`${WS_URL}/ws`);
        
        ws.onopen = async () => {
            try {
                audioContext = await setupAudioContext();
                
                ws.onmessage = (event) => {
                    console.log('收到服务器回复');
                };

                isCallActive = true;
                updateCallButton(true);
            } catch (error) {
                console.error('Error setting up audio:', error);
                cleanupResources();
                alert('设置音频失败');
            }
        };

        ws.onerror = (error) => {
            console.error('WebSocket error:', error);
            cleanupResources();
            alert('连接服务器失败');
        };

    } catch (error) {
        console.error('Error starting call:', error);
        cleanupResources();
        alert('启动失败');
    }
}

async function toggleCall() {
    if (!isCallActive) {
        await startCall();
    } else {
        cleanupResources();
    }
}

document.getElementById('callButton').addEventListener('click', toggleCall);
