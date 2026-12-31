// Post microphone audio in 20 ms chunks. The output stays silent.
class QwenPawMicTap extends AudioWorkletProcessor {
  constructor() {
    super();
    this.chunk = new Float32Array(Math.round(sampleRate / 50));
    this.used = 0;
    this.stopped = false;
    this.port.onmessage = () => {
      this.stopped = true;
    };
  }

  process([[samples = []] = []]) {
    if (this.stopped) return false; // lets the browser release the node
    for (const sample of samples) {
      this.chunk[this.used++] = sample;
      if (this.used === this.chunk.length) {
        this.port.postMessage(this.chunk);
        this.used = 0;
      }
    }
    return true;
  }
}
registerProcessor("qwenpaw-mic-tap", QwenPawMicTap);
