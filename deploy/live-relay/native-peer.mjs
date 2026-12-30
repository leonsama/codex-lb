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
