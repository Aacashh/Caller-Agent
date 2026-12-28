"""Local headless Chrome check. Measures non-silent AudioWorklet output on a synthetic turn."""
import asyncio
import os
import sys
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

import uvicorn
from fastapi.responses import FileResponse, HTMLResponse
from app.config import Settings
from app.main import create_app

PAGE = """
<script type="module">
const send = data => ws.send(JSON.stringify(data));
const ctx = new AudioContext({latencyHint:"interactive"});
await ctx.audioWorklet.addModule("/processor.js");
await ctx.audioWorklet.addModule("/meter.js");
const player = new AudioWorkletNode(ctx,"pcm-duplex-processor");
const meter = new AudioWorkletNode(ctx,"meter");
player.connect(meter).connect(ctx.destination);
await ctx.resume();
const ws = new WebSocket("ws://"+location.host+"/ws/call");
ws.binaryType="arraybuffer";
let start, speech, reply, requested, pcm, lead, sampleRateKHz=16, finished=false;
let trial=0;
function begin(){
  start=performance.now(); speech=reply=requested=pcm=lead=undefined; finished=false;
  meter.port.postMessage("reset");
  send({type:"turn.text",text:trial===2 ? "What details should I share to start this demo?" : "Hello. Who are you? What can you help with?"});
}
function check(){
  if (speech && reply && finished) {
    finished=false;
    fetch("/result",{method:"POST", headers:{"Content-Type":"application/json"},
      body:JSON.stringify({requested,pcm,lead,speech,reply})}).then(()=>{
        if(++trial<3) setTimeout(begin,500);
        else send({type:"session.end", reason:"hangup"});
      });
  }
}
player.port.onmessage=({data})=>{
  if(data.type!=="playback-ack") return;
  if(data.firstRendered || data.isComplete)
    send({type:"playback.ack",playback_generation:data.playbackGeneration,
      rendered_sample_offset:data.renderedSampleOffset,total_rendered_samples:data.totalRenderedSamples,
      first_rendered:data.firstRendered,is_complete:data.isComplete});
  if(data.isComplete){finished=true;check();}
};
meter.port.onmessage=()=>{ speech=Math.round(performance.now()-start); check(); };
ws.onopen=()=>send({type:"session.start",providers:{llm:"qwen3:0.6b",tts:"local-kokoro",simulation_acknowledged:true}});
ws.onmessage=({data})=>{
  if(typeof data !== "string"){
    pcm ??= Math.round(performance.now()-start);
    const header=new DataView(data), pcmBuffer=data.slice(24);
    if(lead===undefined){
      const index=new Int16Array(pcmBuffer).findIndex(v=>Math.abs(v)>327);
      if(index>=0) lead=Math.round((Number(header.getBigUint64(16,true))+index)/sampleRateKHz);
    }
    player.port.postMessage({type:"enqueue", generation:header.getUint32(12,true),
      sampleOffset:Number(header.getBigUint64(16,true)), isFinal:!!(header.getUint16(6,true)&1),pcmBuffer},[pcmBuffer]);
    return;
  }
  const event=JSON.parse(data);
  if(event.type==="session.started"){
    sampleRateKHz = (event.payload?.audio?.sample_rate_hz || 16000) / 1000;
    begin();
  }
  if(event.type==="tts.requested" && !requested) requested=Math.round(performance.now()-start);
  if(event.type==="llm.reply_text") reply=Math.round(performance.now()-start);
  if(event.type==="llm.reply_text") check();
};
</script>
"""
METER = """
registerProcessor("meter",class extends AudioWorkletProcessor {
  constructor(){super(); this.port.onmessage=()=>{this.sent=false;};}
  process(inputs) {
    if (!this.sent && inputs[0]?.[0]?.some(v=>Math.abs(v)>0.01)){
      this.sent=true; this.port.postMessage(true);
    }
    return true;
  }
});
"""


async def run():
    from fastapi import Response
    import httpx
    tts = sys.argv[1] if len(sys.argv) > 1 else "local-kokoro"
    if tts not in {"local-kokoro", "local-piper", "local-pocket-indian-english", "local-dhvaani"}:
        raise ValueError("Choose a supported local voice engine.")
    os.environ["LOCAL_TTS_PRELOAD"] = tts
    chrome = shutil.which("chrome") or r"C:\Program Files\Google\Chrome\Application\chrome.exe"
    os.environ["LOCAL_OLLAMA_PRELOAD"] = "qwen3:0.6b"
    config = uvicorn.Config("app.main:app", host="127.0.0.1", port=0, log_level="warning")
    sock = config.bind_socket()
    origin = f"http://127.0.0.1:{sock.getsockname()[1]}"
    app = create_app(settings=Settings(allowed_origins=(origin,)), preload_models=True)
    config.app = app
    results = asyncio.Queue()

    @app.get("/")
    async def page():
        return HTMLResponse(PAGE.replace("local-kokoro", tts))

    @app.get("/processor.js")
    async def processor():
        return FileResponse(Path(__file__).resolve().parents[1] / "frontend/public/pcm-worklet-processor.js",
                            media_type="text/javascript")

    @app.get("/meter.js")
    async def meter():
        return Response(METER, media_type="text/javascript")

    @app.post("/result")
    async def result(timings: dict[str, int]):
        results.put_nowait({k: timings[k] for k in ("requested", "pcm", "lead", "speech", "reply")})

    server = uvicorn.Server(config)
    start = time.perf_counter()
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        async with asyncio.timeout(600):
            while not server.started:
                if task.done():
                    raise RuntimeError("Test server failed to start")
                await asyncio.sleep(.1)
            async with httpx.AsyncClient(trust_env=False) as client:
                while True:
                    status = (await client.get(origin + "/api/health")).json()["model_warmup"]
                    if "warming" not in status.values():
                        break
                    await asyncio.sleep(2)
        print("Startup seconds", round(time.perf_counter() - start, 2), status, flush=True)
        assert status[tts] == status["qwen3:0.6b"] == "ready"
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as profile:
            browser = subprocess.Popen([chrome, "--headless", "--mute-audio", "--no-first-run",
                "--autoplay-policy=no-user-gesture-required", "--user-data-dir=" + profile, origin],
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            try:
                for index in range(3):
                    print("Browser milliseconds", index, await asyncio.wait_for(results.get(), 90), flush=True)
            finally:
                browser.terminate()
                browser.wait(timeout=15)
    finally:
        server.should_exit = True
        await task


if __name__ == "__main__":
    asyncio.run(run())
