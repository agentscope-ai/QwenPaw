class PagePCM extends AudioWorkletProcessor {
  phase = 0;
  total = 0;
  count = 0;
  used = 0;
  pcm = new Int16Array(1600);

  process([[mono] = []]) {
    if (!mono) return true;
    for (let i = 0; i < mono.length; ++i) {
      this.total += mono[i];
      this.count++;
      this.phase += 16000;
      if (this.phase < sampleRate) continue;
      const sample = Math.max(-1, Math.min(1, this.total / this.count));
      this.pcm[this.used++] = sample * 32767;
      this.phase -= sampleRate;
      this.total = this.count = 0;
      if (this.used === this.pcm.length) {
        const ms = (currentFrame + i + 1) * 1000 / sampleRate;
        this.port.postMessage({ ms, pcm: this.pcm.buffer }, [this.pcm.buffer]);
        this.pcm = new Int16Array(1600);
        this.used = 0;
      }
    }
    return true;
  }
}

registerProcessor("arena-page-pcm", PagePCM);
