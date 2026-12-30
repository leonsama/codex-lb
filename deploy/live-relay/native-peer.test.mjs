import { test } from "node:test";
import assert from "node:assert/strict";
import { createRelayPeer, startNativeLive } from "./native-peer.mjs";

const reserve = async () => ({
  lease: "test", iceServers: [{ urls: ["turn:192.0.2.8:41000?transport=udp"] }],
  iceTransportPolicy: "relay"
});
globalThis.RTCPeerConnection = class {
  constructor(opts) { this.opts = opts; this.iceGatheringState = "complete"; }
  getConfiguration() { return this.opts; }
  addEventListener() {}
  async createOffer() { return {}; }
  async setLocalDescription() { this.localDescription = {sdp: this.sdp}; }
  async setRemoteDescription(answer) { this.answer = answer; }
  close() { this.closed = true; }
};
test("only final, gathered relay candidates reach the host", async () => {
  const { peer, offer } = await createRelayPeer(reserve, { iceTransportPolicy: "all" });
  assert.equal(peer.opts.iceTransportPolicy, "relay");
  peer.sdp = "a=candidate:1 1 udp 5 192.0.2.8 41001 typ relay\r\n";
  await offer(async (sdp, headers) => {
    assert.equal(sdp, peer.sdp);
    assert.equal(headers["X-Live-Lease"], "test");
  });
  await assert.rejects(offer(assert.fail));
});
test("missing or direct media is refused and closed", async () => {
  for (const sdp of ["", "a=candidate:1 1 udp 5 192.0.2.8 41001 typ host"]) {
    const { peer, offer } = await createRelayPeer(reserve);
    peer.sdp = sdp;
    await assert.rejects(offer(assert.fail), /relay-only/);
    assert.equal(peer.closed, true);
  }
  await assert.rejects(createRelayPeer(async () => ({})));
});
test("bind negotiated call to existing thread and stop exactly once", async () => {
  const rpcs = [];
  const call = await startNativeLive({
    threadId:"test-thread",
    async post(path,options) {
      if (path.endsWith("/relay")) return Response.json(await reserve());
      assert.equal(options.headers["X-Live-Lease"],"test");
      assert.ok(options.body.get("sdp").includes("typ relay"));
      return new Response("test-answer",{headers:{Location:"/v1/realtime/calls/rtc_test?ignored=1"}});
    },
    configure(peer) {peer.sdp="a=candidate:1 1 udp 5 192.0.2.8 41001 typ relay\r\n";},
    encodeOffer(sdp) {const f=new FormData();f.append("sdp",sdp);return f;},
    rpc(method,params) {rpcs.push({method,params});},
  });
  assert.deepEqual(call.peer.answer,{type:"answer",sdp:"test-answer"});
  assert.deepEqual(rpcs[0].params.transport,{type:"existingCall",callId:"rtc_test"});
  await Promise.all([call.stop(),call.stop()]);
  assert.equal(rpcs.length,2);
  assert.equal(rpcs[1].method,"thread/realtime/stop");
});
