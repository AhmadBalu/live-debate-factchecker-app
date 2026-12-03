/* Direct browser capture for secure contexts. Audio is transcribed by the room server. */
class ClipMic extends EventTarget {
  constructor(onClip, onHint, onLevel) {
    super();
    this.onClip = onClip;
    this.onHint = onHint;
    this.onLevel = onLevel;
    this.closed = false;
    this.stopping = false;
  }
  async start() {
    try {
      // Request an audio context during the tap gesture for mobile Safari.
      try {
        const Audio = window.AudioContext || window.webkitAudioContext;
        if(Audio){this.audio=new Audio();this.audio.resume().catch(()=>{});}
      } catch { /* Recording can work without a level meter. */ }
      this.onHint('Allow microphone access, then speak.');
      this.stream = await navigator.mediaDevices.getUserMedia({
        audio: {echoCancellation:true, noiseSuppression:true, channelCount:1}
      });
      if (this.closed || this.stopping) { this.finish(); return; }
      const type = ['audio/webm;codecs=opus','audio/mp4','audio/webm'].find(t=>MediaRecorder.isTypeSupported(t));
      this.recorder = new MediaRecorder(this.stream, type ? {mimeType:type} : undefined);
      const chunks = [];
      this.recorder.ondataavailable = e=>{if(e.data.size)chunks.push(e.data);};
      this.recorder.onstop = async ()=>{
        this.clearTracks();
        if (!this.closed && chunks.length) {
          try { await this.onClip(new Blob(chunks,{type:this.recorder.mimeType})); }
          catch(err) {if(!this.closed)this.onHint(err.message);}
        }
        if(!this.closed && !chunks.length)this.onHint('No audio arrived. Check microphone access and record again.');
        this.finish();
      };
      this.recorder.onerror = ()=>{this.onHint('Microphone capture failed. Try Record or choose a clip.');this.abort();};
      this.recorder.start();
      this.startMeter();
      this.onHint('Recording · English');
      this.deadline = setTimeout(()=>this.stop(), 15000);
    } catch(err) {
      if (!this.closed) this.onHint(err.name === 'NotAllowedError' ?
        'Microphone access was denied. Allow it in site settings, or use a recording.' :
        'Could not open the microphone. Use a recording or check the selected input.');
      this.finish();
    }
  }
  startMeter(){
    try{
      if(!this.audio || !this.onLevel)return;
      const analyser=this.audio.createAnalyser();
      analyser.fftSize=512;
      this.audio.createMediaStreamSource(this.stream).connect(analyser);
      const signal=new Float32Array(analyser.fftSize);
      this.meterTimer=setInterval(()=>{
        analyser.getFloatTimeDomainData(signal);
        let energy=0;
        for(const sample of signal)energy+=sample*sample;
        this.onLevel(Math.min(1,Math.sqrt(energy/signal.length)*5));
      },100);
    }catch{ /* Some browsers provide recording without Web Audio metering. */ }
  }
  clearTracks(){
    this.stream?.getTracks().forEach(t=>t.stop());
    clearTimeout(this.deadline);clearInterval(this.meterTimer);
    if(this.audio){this.audio.close().catch(()=>{});this.audio=null;}
    this.onLevel?.(null);
  }
  stop(){
    this.stopping=true;
    if(this.recorder?.state==='recording')this.recorder.stop();
  }
  abort(){
    this.closed=true; this.stop(); this.clearTracks(); this.finish();
  }
  finish(){
    this.clearTracks();
    if(this.finished)return;
    this.finished=true; this.onend?.(); this.dispatchEvent(new Event('end'));
  }
}
