// Run two real Chrome peers against coturn in an internal Docker network.
// The temporary HTTP server listens only on the runner's loopback interface.
import { spawn } from "node:child_process";
import { readFileSync, mkdtempSync, rmSync } from "node:fs";
import { createServer } from "node:http";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { once } from "node:events";
import { createInterface } from "node:readline";

const root = mkdtempSync(join(tmpdir(), "live-browser-"));
const turn = spawn("docker", ["run","--rm","-i","--network","relay-test",
  "codex-lb-live:"+process.env.GITHUB_SHA,"python","-u","-c", `
import asyncio, socket, secrets, json, sys
from ipaddress import IPv4Address
from app.modules.proxy.live_turn import TurnConfig, launch
async def run():
    local=IPv4Address(socket.gethostbyname(socket.gethostname()))
    assert local.is_private and not local.is_loopback
    cfg=TurnConfig.model_construct(bind_ip=local,public_ip=local,peers=[local],first_port=41100,last_port=41109)
    password=secrets.token_hex(15)
    relay=await launch(cfg,41100,"test",password)
    try:
        print(json.dumps(dict(lease="test",iceTransportPolicy="relay",iceServers=[
            dict(urls=[f"turn:{local}:41100?transport=udp"],username="test",credential=password)])))
        await asyncio.to_thread(sys.stdin.readline)
    finally:
        await relay.stop()
asyncio.run(run())`], {stdio:["pipe","pipe","inherit"]});

async function scenario() {
  const {createRelayPeer} = await import("/native-peer.mjs");
  const reserve = async () => (await fetch("/config")).json();
  const a = await createRelayPeer(reserve);
  const b = await createRelayPeer(reserve);
  const ctx = new AudioContext();
  await ctx.resume();
  for (const pc of [a.peer,b.peer]) {
    const osc = ctx.createOscillator();
    const dest = ctx.createMediaStreamDestination();
    osc.connect(dest);
    osc.start();
    pc.addTrack(dest.stream.getAudioTracks()[0],dest.stream);
  }
  const channel = a.peer.createDataChannel("oai-events");
  const echo = new Promise(resolve => {
    b.peer.ondatachannel = ({channel:c}) => { c.onmessage = m => c.send(m.data); };
    channel.onopen = () => channel.send("synthetic");
    channel.onmessage = m => { if (m.data === "synthetic") resolve(); };
  });
  await a.offer(async sdp => {
    await b.peer.setRemoteDescription({type:"offer",sdp});
    await b.peer.setLocalDescription(await b.peer.createAnswer());
    while (b.peer.iceGatheringState !== "complete") await new Promise(r => setTimeout(r,50));
    await a.peer.setRemoteDescription(b.peer.localDescription);
  });
  await echo;
  for (const pc of [a.peer,b.peer]) {
    let valid = false;
    for (let i=0; i<50; i++) {
      const stats = await pc.getStats();
      const rows = Array.from(stats.values());
      const pair = stats.get(rows.find(r=>r.type==="transport")?.selectedCandidatePairId);
      if (pair && stats.get(pair.localCandidateId)?.candidateType==="relay"
          && rows.some(r=>r.type==="inbound-rtp" && r.kind==="audio" && r.packetsReceived>4)) {
        valid = true;
        break;
      }
      await new Promise(r=>setTimeout(r,100));
    }
    if (!valid) throw Error("No relayed audio");
  }
  await fetch("/drop",{method:"POST"});
  await new Promise(r=>setTimeout(r,800));
  const inbound = async pc => Array.from((await pc.getStats()).values())
      .find(r=>r.type==="inbound-rtp" && r.kind==="audio")?.packetsReceived ?? 0;
  const peers=[a.peer,b.peer];
  const before=await Promise.all(peers.map(inbound));
  await new Promise(r=>setTimeout(r,1800));
  const after=await Promise.all(peers.map(inbound));
  if(after.some((n,i)=>n>before[i])) throw Error("Audio continued after relay stopped");
  a.close(); b.close(); await ctx.close();
}

let chrome,server;
const watchdog=setTimeout(()=>{ console.error("WebRTC timeout"); turn.stdin.end(); chrome?.kill(); process.exit(1); },45000);
try {
  const [line] = await once(createInterface({input:turn.stdout}),"line");
  const config = JSON.parse(line);
  const finished = {};
  finished.promise = new Promise((resolve,reject)=>Object.assign(finished,{resolve,reject}));
  server=createServer((req,res)=>{
    res.setHeader("Cache-Control","no-store");
    if(req.url==="/config") return res.end(JSON.stringify(config));
    if(req.url==="/native-peer.mjs") {
      res.setHeader("Content-Type","text/javascript");
      return res.end(readFileSync(new URL("./native-peer.mjs",import.meta.url)));
    }
    if(req.method==="POST" && req.url==="/drop") {
      turn.stdin.end();
      return turn.once("exit",code=>{if(code!==0) finished.reject(Error("TURN exit")); res.end();});
    }
    if(req.method==="POST") {
      res.end();
      if(req.url==="/ok") finished.resolve();
      else finished.reject(Error("WebRTC test failed: "+req.url.slice(0,80)));
      return;
    }
    if(req.url!=="/") {res.writeHead(404);res.end();return;}
    res.setHeader("Content-Type","text/html");
    res.end(`<script type="module">(${scenario.toString()})().then(()=>fetch("/ok",{method:"POST"}),e=>fetch("/fail/"+e.name,{method:"POST"}))</script>`);
  });
  server.listen(0,"127.0.0.1");
  await once(server,"listening");
  chrome=spawn("google-chrome",["--headless","--disable-gpu","--no-first-run","--disable-background-networking",
    "--autoplay-policy=no-user-gesture-required","--user-data-dir="+root,"http://127.0.0.1:"+server.address().port+"/"],
    {stdio:"ignore"});
  chrome.on("error",e=>finished.reject(e));
  chrome.on("exit",code=>finished.reject(Error("Chrome exited "+code)));
  await finished.promise;
  console.log("Chrome: two relay candidates, bidirectional audio, data echo and media cutoff verified");
} finally {
  clearTimeout(watchdog);
  turn.stdin.end();
  server?.close();
  if(chrome?.exitCode===null) {chrome.kill(); await once(chrome,"exit");}
  // Chrome's crash handler can outlive the parent and briefly update Default/.
  await new Promise(r=>setTimeout(r,1500));
  rmSync(root,{recursive:true,force:true,maxRetries:10,retryDelay:300});
}
