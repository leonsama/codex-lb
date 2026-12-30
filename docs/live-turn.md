# Native Live relay pilot

The [Live capability](../openspec/specs/live-turn/spec.md) has an optional relay-only mode. This pilot targets **one Linux worker**. The app owns one coturn subprocess per reservation so revocation closes all its allocations without sharing a management password or running a privileged control socket. Desktop and the upstream peer remain the WebRTC endpoints.

**Client integration is required.** Installing this image alone does not add a TURN setting to a signed Desktop build. Enabling this mode rejects unmodified clients' Live calls. The normal HTTP and WebSocket proxy continues to work. The feature is off unless `CODEX_LB_LIVE_TURN_CONFIG` names a configuration file. Do not roll back to an unguarded Live endpoint where direct media is forbidden. Block the Live routes during rollback.

## Isolated setup

1. Download the Actions artifact for a verified commit, run `sha256sum -c SHA256SUMS`, then `docker load -i codex-lb-linux-amd64.tar.gz`. The tag is `codex-lb-live:<full git SHA>`. Use a separate database and keys. Never mount production state in the test instance.
2. Give the container a static bridge IPv4 address and publish the full UDP range one-to-one. Map the TCP API to loopback behind HTTPS. Only expose TURN to approved clients and media peers. Keep the TURN config on a read-only mount. The runtime needs a writable private /dev/shm. Do not run multiple workers or replicas.
3. Set `CODEX_LB_LIVE_TURN_CONFIG=/run/live/turn.json`. Example with documentation addresses, which must be replaced before validation:

```json
{"bind_ip":"172.30.0.10","public_ip":"192.0.2.10","first_port":41000,"last_port":41099,"peers":["203.0.113.10"]}
```

Use only operator-approved public upstream media IPv4 addresses in `peers`. The example peer is deliberately invalid. Never substitute a wildcard. Peer changes require revalidation. UDP ports are independent of the dashboard HTTPS path. Each call reserves a ten-port block including its listener. Provision the range for the measured load. The host load and available memory guard can refuse new reservations before ports run out. Calibrate on the target host. This release does not implement TURN over TCP/TLS, external multi-worker coordination or IPv6 media.

## Host contract

Import `startNativeLive` from [native-peer.mjs](../deploy/live-relay/native-peer.mjs) into a client build you control. Supply:

- `post(path, init)`, a trusted authenticated host request returning a Fetch Response, restricted to the two relative Live endpoints and the configured proxy. Keep authorization in the host. Do not log the response, lease, SDP or authentication fields.
- `configure(peer)`, the existing native audio tracks, output handling and `oai-events` data channel setup. Keep the client's original WebRTC certificate options in `options`. Never replace the relay-only policy.
- `encodeOffer(sdp)`, the normal multipart FormData containing exactly one `sdp` field plus the client's existing session data. The host must not set a multipart boundary manually.
- `threadId` and `rpc(method, params)` on the corresponding Codex app-server instance. The adapter uses experimental `thread/realtime/start` with `transport.type=existingCall`. Use the same registered proxy key for the control connection. Call `stop()` on hangup and `close()` on a remote stop. Release microphone tracks in the owning client. Disable retry to the ordinary direct-media flow.

The host reserves via `POST /backend-api/codex/realtime/relay`. A no-store response contains an opaque lease and a per-process ICE configuration. Within 45 seconds submit the gathered relay-only offer to `POST /backend-api/codex/realtime/calls` with `X-Live-Lease`. The handle can be claimed once by that key and is stripped before forwarding. The successful call must attach its sideband within 30 seconds. In-memory credentials cease to work when the subprocess stops. Require fresh reservations on restart. SDP checks complement a trusted client and cannot enforce arbitrary client networking by themselves.

## Acceptance and limits

- Prove the same account owns the call and sideband. Confirm both directions carry audio and the event channel works for 15 minutes. Check selected candidate pairs, network changes, UDP denial and IPv4/IPv6 fallback. Any direct media path blocks rollout.
- Use the most recent 300- and 10080-minute samples from existing usage refresh. Samples older than 90 seconds, missing windows and expired resets block new calls. Above 10% remaining in both windows is required in addition to ordinary account policies. Never rewrite account settings.
- At or below 5% remaining in either valid window, stop all Live sessions for that account. After a refresh failure stop accepting new calls for that account. Allow existing calls up to 120 seconds of uncertainty. Recovery requires fresh evidence. Detection depends on the upstream reporting cadence and local polling. Test concurrent accounts, 119/120 second boundaries, upstream reporting lag, and actual media cutoff.
- Stop the relay, confirm no direct fallback, and replay the expired reservation in an isolated test to verify rejection. Check overload refusal, memory, loss, jitter and ordinary request latency before allowing traffic. Restore the prior image and configuration if needed, with Live still blocked.
