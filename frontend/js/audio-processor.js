class AudioProcessor extends AudioWorkletProcessor {
    constructor() {
        super();
    }
    
    static get parameterDescriptors() {
        return [];
    }
    
    process(inputs, outputs) {
        const input = inputs[0][0];
        if (input) {
            const pcmData = new Int16Array(input.length);
            for (let i = 0; i < input.length; i++) {
                pcmData[i] = input[i] * 0x7fff;
            }
            this.port.postMessage(pcmData.buffer, [pcmData.buffer]);
        }
        return true;
    }
}

registerProcessor('audio-processor', AudioProcessor);
