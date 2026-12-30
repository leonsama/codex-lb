// For a trusted Desktop host. The host owns authentication and the original
// signaling path. Never expose a long-lived proxy key to a renderer.
export async function createRelayPeer(reserve, options = {}) {
  const { lease, iceServers, iceTransportPolicy } = await reserve();
  if (!lease || iceTransportPolicy !== "relay" || !Array.isArray(iceServers)
      || iceServers.length !== 1 || !iceServers[0].urls?.[0]?.startsWith("turn:")) {
    throw new Error("Live relay unavailable");
  }
  const peer = new RTCPeerConnection({
    ...options, iceServers, iceTransportPolicy: "relay", iceCandidatePoolSize: 0,
  });
  let used = false;

  async function offer(submit) {
    if (used) throw new Error("A new relay reservation is required");
    used = true;
    let timer, complete;
    try {
      await peer.setLocalDescription(await peer.createOffer());
      if (peer.iceGatheringState !== "complete") {
        await new Promise((resolve, reject) => {
          complete = () => {
            if (peer.iceGatheringState === "complete") resolve();
          };
          timer = setTimeout(() => reject(new Error("TURN gathering timeout")), 10000);
          peer.addEventListener("icegatheringstatechange", complete);
          complete();
        });
      }
      const sdp = peer.localDescription?.sdp ?? "";
      const candidates = sdp.split(/\r?\n/).filter(line => /^a=candidate:/i.test(line));
      if (!candidates.length || candidates.some(line => !/\styp relay(?:\s|$)/.test(line))
          || peer.getConfiguration().iceTransportPolicy !== "relay") {
        throw new Error("Expected relay-only media");
      }
      return await submit(sdp, { "X-Live-Lease": lease });
    } catch (error) {
      peer.close();
      throw error;
    } finally {
      clearTimeout(timer);
      if (complete) peer.removeEventListener("icegatheringstatechange", complete);
    }
  }

  peer.addEventListener("connectionstatechange", () => {
    if (peer.connectionState === "failed") peer.close();
  });
  return { peer, offer, close: () => peer.close() };
}

// The trusted host owns its microphone, original multipart fields and auth.
// post(path, init) returns a Response, and rpc(method, params) dispatches to
// the same authenticated app-server instance that owns threadId.
export async function startNativeLive({post, rpc, threadId, configure, encodeOffer,
                                       options, startParams = {}}) {
  const base = "/backend-api/codex/realtime/";
  if (!threadId) throw new Error("Missing thread");
  const session = await createRelayPeer(async () => {
    const response = await post(base+"relay", {method:"POST", cache:"no-store", redirect:"error"});
    if (!response.ok) throw new Error("Live relay reservation rejected");
    return response.json();
  }, options);
  try {
    await configure(session.peer);
    const result = await session.offer(async (sdp, headers) => {
      const response = await post(base+"calls", {
        method:"POST", headers, body:encodeOffer(sdp), redirect:"error", cache:"no-store",
      });
      if (!response.ok) throw new Error("Live call rejected");
      const location = response.headers.get("Location")?.split("?")[0] ?? "";
      const match = /^(?:https?:\/\/[^/]+)?\/v1\/realtime\/calls\/(rtc_[\w.~-]{1,252}|[\da-fA-F]{8}-(?:[\da-fA-F]{4}-){3}[\da-fA-F]{12})$/.exec(location);
      if (!match) throw new Error("Live call ID unavailable");
      await session.peer.setRemoteDescription({type:"answer",sdp:await response.text()});
      return rpc("thread/realtime/start", {
        ...startParams, threadId, outputModality:"audio",
        transport:{type:"existingCall",callId:match[1]},
      });
    });
    let stopping;
    const stop = () => {
      session.close();
      return stopping ??= Promise.resolve().then(()=>rpc("thread/realtime/stop",{threadId}));
    };
    return {peer:session.peer, result, stop, close:session.close};
  } catch (error) {
    session.close();
    throw error;
  }
}
