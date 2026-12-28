/**
 * AudioWorkletProcessor handling duplex PCM16LE capture and buffered playback.
 *
 * - Resamples smoothly between the browser AudioContext native sampleRate (e.g. 48 kHz / 44.1 kHz)
 *   and the negotiated WebSocket stream rate (e.g. 16 kHz).
 * - Reports exact rendered playback positions (generation-local & session-cumulative samples)
 *   so the server/UI measure audible output accurately rather than packet arrival time.
 * - Drops late chunks belonging to any playback_generation < minValidGeneration immediately.
 */

class PcmDuplexProcessor extends AudioWorkletProcessor {
  constructor(options) {
    super();
    const opts = (options && options.processorOptions) || {};
    this.targetSampleRate = opts.targetSampleRate || 16000;
    this.frameSamples = opts.frameSamples || 320; // 20 ms at 16 kHz
    this.ackIntervalSamples = opts.ackIntervalSamples || Math.max(160, Math.round(this.targetSampleRate * 0.08));

    // Capture state (AudioContext rate -> targetSampleRate)
    this.capturing = false;
    this.capturePhase = 0;
    this.captureSum = 0;
    this.captureCount = 0;
    this.captureFrame = new Int16Array(this.frameSamples);
    this.captureFrameLen = 0;
    this.captureSampleOffset = 0;

    // Playback state (targetSampleRate -> AudioContext rate)
    this.queue = []; // Array of { samples: Float32Array, generation: number, sampleOffset: number, isFinal: boolean, turnId: string | null }
    this.activeChunk = null;
    this.activePos = 0;
    this.currentOutputSample = 0;
    this.playbackPhase = 0;
    this.minValidGeneration = 1;
    this.currentGeneration = 0;
    this.currentTurnId = null;
    this.genRenderedSamples = 0;
    this.totalRenderedSamples = 0;
    this.firstRenderedSentForGen = new Set();
    this.samplesSinceLastAck = 0;
    this.lastCompletedGen = 0;
    this.captureMuted = false;

    // Live RMS amplitude metering (~40ms cadence at AudioContext sample rate)
    this.levelReportIntervalSamples = Math.max(256, Math.round(sampleRate * 0.04));
    this.levelSamplesAccumulated = 0;
    this.inputSqSum = 0;
    this.outputSqSum = 0;
    this.inputLevelCount = 0;
    this.outputLevelCount = 0;
    this.wasAudioActive = false;

    this.port.onmessage = (event) => this.handleMessage(event.data);
  }

  handleMessage(msg) {
    if (!msg || !msg.type) return;

    if (msg.type === "configure") {
      this.targetSampleRate = msg.targetSampleRate || this.targetSampleRate;
      this.frameSamples = msg.frameSamples || this.frameSamples;
      this.ackIntervalSamples = Math.max(160, Math.round(this.targetSampleRate * 0.08));
      this.captureFrame = new Int16Array(this.frameSamples);
      this.captureFrameLen = 0;
      return;
    }

    if (msg.type === "set-capturing") {
      this.capturing = Boolean(msg.capturing);
      if (!this.capturing) {
        this.captureFrameLen = 0;
        this.capturePhase = 0;
        this.captureSum = 0;
        this.captureCount = 0;
      }
      return;
    }

    if (msg.type === "set-muted") {
      this.captureMuted = Boolean(msg.muted);
      return;
    }

    if (msg.type === "enqueue") {
      const generation = msg.generation || 0;
      if (generation < this.minValidGeneration) {
        // Drop late audio from a cancelled/superseded generation.
        return;
      }
      if (generation > this.currentGeneration) {
        // Starting a newer reply generation supersedes any older buffered audio.
        this.queue = this.queue.filter((item) => item.generation >= generation);
        if (this.activeChunk && this.activeChunk.generation < generation) {
          this.activeChunk = null;
          this.activePos = 0;
        }
        this.currentGeneration = generation;
        this.currentTurnId = msg.turnId || null;
        this.genRenderedSamples = 0;
        this.samplesSinceLastAck = 0;
      }
      if (msg.turnId && !this.currentTurnId) {
        this.currentTurnId = msg.turnId;
      }
      const int16 = new Int16Array(msg.pcmBuffer);
      const float32 = new Float32Array(int16.length);
      for (let i = 0; i < int16.length; i += 1) {
        float32[i] = int16[i] / 32768;
      }
      this.queue.push({
        samples: float32,
        generation,
        sampleOffset: msg.sampleOffset || 0,
        isFinal: Boolean(msg.isFinal),
        turnId: msg.turnId || this.currentTurnId,
      });
      return;
    }

    if (msg.type === "flush") {
      if (typeof msg.minValidGeneration === "number") {
        this.minValidGeneration = Math.max(this.minValidGeneration, msg.minValidGeneration);
      } else {
        this.minValidGeneration = Math.max(this.minValidGeneration, this.currentGeneration + 1);
      }
      this.queue = [];
      this.activeChunk = null;
      this.activePos = 0;
      this.currentOutputSample = 0;
      this.playbackPhase = 0;
      this.samplesSinceLastAck = 0;
      this.port.postMessage({
        type: "flushed",
        minValidGeneration: this.minValidGeneration,
        totalRenderedSamples: this.totalRenderedSamples,
      });
      return;
    }

    if (msg.type === "reset-session") {
      this.capturing = false;
      this.captureFrameLen = 0;
      this.capturePhase = 0;
      this.captureSum = 0;
      this.captureCount = 0;
      this.captureSampleOffset = 0;
      this.queue = [];
      this.activeChunk = null;
      this.activePos = 0;
      this.currentOutputSample = 0;
      this.playbackPhase = 0;
      this.minValidGeneration = 1;
      this.currentGeneration = 0;
      this.currentTurnId = null;
      this.genRenderedSamples = 0;
      this.totalRenderedSamples = 0;
      this.firstRenderedSentForGen.clear();
      this.samplesSinceLastAck = 0;
      this.lastCompletedGen = 0;
      this.levelSamplesAccumulated = 0;
      this.inputSqSum = 0;
      this.outputSqSum = 0;
      this.inputLevelCount = 0;
      this.outputLevelCount = 0;
      this.wasAudioActive = false;
    }
  }

  emitAck(generation, turnId, firstRendered, isComplete) {
    this.port.postMessage({
      type: "playback-ack",
      playbackGeneration: generation,
      turnId,
      renderedSampleOffset: this.genRenderedSamples,
      totalRenderedSamples: this.totalRenderedSamples,
      firstRendered,
      isComplete,
    });
  }

  processCapture(inputChannel) {
    if (!this.capturing || !inputChannel || inputChannel.length === 0) return;

    const ratio = sampleRate / this.targetSampleRate;
    for (let i = 0; i < inputChannel.length; i += 1) {
      const sample = this.captureMuted ? 0 : inputChannel[i];
      this.inputSqSum += sample * sample;
      this.inputLevelCount += 1;
      this.captureSum += sample;
      this.captureCount += 1;
      this.capturePhase += 1;

      if (this.capturePhase >= ratio) {
        this.capturePhase -= ratio;
        const avg = this.captureCount > 0 ? this.captureSum / this.captureCount : sample;
        this.captureSum = 0;
        this.captureCount = 0;
        const clamped = Math.max(-1, Math.min(1, avg));
        this.captureFrame[this.captureFrameLen] = Math.round(clamped * 32767);
        this.captureFrameLen += 1;

        if (this.captureFrameLen >= this.frameSamples) {
          const out = new Int16Array(this.captureFrame);
          const offset = this.captureSampleOffset;
          this.captureSampleOffset += this.frameSamples;
          this.captureFrameLen = 0;
          this.port.postMessage(
            {
              type: "capture-frame",
              sampleOffset: offset,
              pcmBuffer: out.buffer,
            },
            [out.buffer],
          );
        }
      }
    }
  }

  nextPlaybackSample() {
    while (!this.activeChunk || this.activePos >= this.activeChunk.samples.length) {
      if (this.activeChunk && this.activeChunk.isFinal) {
        const gen = this.activeChunk.generation;
        if (gen >= this.minValidGeneration && gen !== this.lastCompletedGen) {
          this.lastCompletedGen = gen;
          this.emitAck(gen, this.activeChunk.turnId || this.currentTurnId, false, true);
          this.samplesSinceLastAck = 0;
        }
      }
      if (this.queue.length === 0) {
        this.activeChunk = null;
        this.activePos = 0;
        return null;
      }
      const candidate = this.queue.shift();
      if (candidate.generation < this.minValidGeneration) {
        continue;
      }
      this.activeChunk = candidate;
      this.activePos = 0;
    }

    const sample = this.activeChunk.samples[this.activePos];
    const gen = this.activeChunk.generation;
    const turnId = this.activeChunk.turnId || this.currentTurnId;
    this.activePos += 1;
    this.genRenderedSamples += 1;
    this.totalRenderedSamples += 1;
    this.samplesSinceLastAck += 1;

    if (!this.firstRenderedSentForGen.has(gen)) {
      this.firstRenderedSentForGen.add(gen);
      this.emitAck(gen, turnId, true, false);
      this.samplesSinceLastAck = 0;
    } else if (this.samplesSinceLastAck >= this.ackIntervalSamples) {
      this.emitAck(gen, turnId, false, false);
      this.samplesSinceLastAck = 0;
    }

    return sample;
  }

  peekNextPlaybackSample() {
    if (this.activeChunk && this.activePos < this.activeChunk.samples.length) {
      return this.activeChunk.samples[this.activePos];
    }
    for (let q = 0; q < this.queue.length; q += 1) {
      const item = this.queue[q];
      if (
        item.generation >= this.minValidGeneration &&
        item.generation === this.currentGeneration &&
        item.samples.length > 0
      ) {
        return item.samples[0];
      }
    }
    return this.currentOutputSample;
  }

  processPlayback(outputChannel) {
    if (!outputChannel || outputChannel.length === 0) return;
    const step = this.targetSampleRate / sampleRate;

    for (let i = 0; i < outputChannel.length; i += 1) {
      if (!this.activeChunk && this.queue.length === 0) {
        outputChannel[i] = 0;
        this.currentOutputSample = 0;
        this.playbackPhase = 0;
        continue;
      }

      if (!this.activeChunk) {
        const first = this.nextPlaybackSample();
        if (first === null) {
          outputChannel[i] = 0;
          this.currentOutputSample = 0;
          this.playbackPhase = 0;
          continue;
        }
        this.currentOutputSample = first;
        this.playbackPhase = 0;
      }

      const nextSample = step < 1 ? this.peekNextPlaybackSample() : this.currentOutputSample;
      const interpolated =
        this.currentOutputSample + (nextSample - this.currentOutputSample) * this.playbackPhase;
      outputChannel[i] = interpolated;
      this.outputSqSum += interpolated * interpolated;
      this.outputLevelCount += 1;
      this.playbackPhase += step;
      while (this.playbackPhase >= 1) {
        this.playbackPhase -= 1;
        const next = this.nextPlaybackSample();
        if (next === null) {
          this.currentOutputSample = 0;
          this.playbackPhase = 0;
          break;
        }
        this.currentOutputSample = next;
      }
    }
  }

  process(inputs, outputs) {
    const inputChannel = inputs[0] && inputs[0][0] ? inputs[0][0] : null;
    const outputChannel = outputs[0] && outputs[0][0] ? outputs[0][0] : null;
    this.processCapture(inputChannel);
    this.processPlayback(outputChannel);

    const blockLen =
      (outputChannel && outputChannel.length) || (inputChannel && inputChannel.length) || 0;
    const isActive =
      this.capturing || this.activeChunk !== null || this.queue.length > 0;
    if (isActive && blockLen > 0) {
      this.levelSamplesAccumulated += blockLen;
      if (this.levelSamplesAccumulated >= this.levelReportIntervalSamples) {
        const inputRms =
          this.inputLevelCount > 0 ? Math.sqrt(this.inputSqSum / this.inputLevelCount) : 0;
        const outputRms =
          this.outputLevelCount > 0 ? Math.sqrt(this.outputSqSum / this.outputLevelCount) : 0;
        this.port.postMessage({
          type: "audio-level",
          inputRms: Math.min(1, Number(inputRms.toFixed(4))),
          outputRms: Math.min(1, Number(outputRms.toFixed(4))),
        });
        this.levelSamplesAccumulated = 0;
        this.inputSqSum = 0;
        this.outputSqSum = 0;
        this.inputLevelCount = 0;
        this.outputLevelCount = 0;
      }
      this.wasAudioActive = true;
    } else if (this.wasAudioActive) {
      this.port.postMessage({
        type: "audio-level",
        inputRms: 0,
        outputRms: 0,
      });
      this.levelSamplesAccumulated = 0;
      this.inputSqSum = 0;
      this.outputSqSum = 0;
      this.inputLevelCount = 0;
      this.outputLevelCount = 0;
      this.wasAudioActive = false;
    }

    return true;
  }
}

registerProcessor("pcm-duplex-processor", PcmDuplexProcessor);
