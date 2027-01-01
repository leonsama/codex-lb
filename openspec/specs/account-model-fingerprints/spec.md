# account-model-fingerprints Specification

## Purpose
Help dashboard operators compare observed model behavior with the requested model for individual accounts and batches. Results indicate similarity and cannot establish model identity or reasoning quality.

## Requirements

### Requirement: Account-pinned fingerprint checks

Operators MUST be able to run the same single-model Responses check for one or all accounts, remembering model and effort, initially the strongest supported reference and one step above low. Checks MUST respect usage limits and configured routes and MUST NOT change routing on a mismatch.

#### Scenario: Uncertain first sample

- **WHEN** one valid sample is inconclusive
- **THEN** collect two more independent samples on the same account and settings and report the joint decision or insufficient evidence

#### Scenario: Batch selection

- **WHEN** the operator starts a batch
- **THEN** omit paused accounts unless explicitly included, report skips and failures independently, and never substitute another account

### Requirement: Local attribution and history

The dashboard MUST score locally with bundled ModelTrace data, retain the latest result plus 30 days of history per account, and support manual online data updates.

#### Scenario: Incompatible bank

- **WHEN** a downloaded bank fails validation
- **THEN** continue scoring with the prior bank
