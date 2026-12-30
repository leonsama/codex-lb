# live-turn Specification

## Purpose

Route native Live media through an optional per-call TURN service in this fork. The base realtime-api-compat capability is unchanged when disabled.

## Requirements

### Requirement: Optional native Live TURN relay
When relay mode is enabled, the service SHALL require a single-use relay allocation tied to the caller's proxy key before creating a Live call. The client MUST use only the configured relay for WebRTC. Ordinary requests and disabled installations SHALL remain unchanged.

#### Scenario: Reserve and attach
- **WHEN** a registered key reserves capacity and submits an offer for that reservation
- **THEN** accept only an eligible final owner with more than 10 percent remaining in both windows and bind the relay to that call
- **AND** reject new calls during overload or missing usage evidence

#### Scenario: Stop both paths
- **WHEN** either window has at most 5 percent left or refresh fails continuously for 120 seconds
- **THEN** terminate the affected owner's media and control connections without switching accounts or falling back to direct media

#### Scenario: Lost relay
- **WHEN** the relay exits or control attachment expires
- **THEN** release the reservation and close the call without direct fallback
