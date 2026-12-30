## Why
Live call ownership currently covers signaling only. Operators need an opt-in, revocable TURN path.

## What Changes
Add a private reservation route, relay-only client adapter, quota admission and shutdown controls.

## Impact
- Affected specs: realtime-api-compat
- Affected code: Live call creation, sideband and usage refresh
