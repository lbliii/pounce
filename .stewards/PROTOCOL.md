# Steward review protocol

On-demand guidance for an explicit review or steward-network change. Ordinary
work uses the root map plus the scoped map on the path being edited.

## Review flow

1. Read the root map and only the scoped maps for paths you will change.
2. Match the change to an invariant before widening the search.
3. Keep dissent. The implementing agent owns the synthesis.
4. Human review approves. Stewards advise.

## Finding format

```text
Steward:
Area:
Severity: P0/P1/P2/P3
Invariant:
Evidence:
User Impact:
Required Fix:
Required Proof:
Collateral:
Confidence:
Verification Status: machine-verified / manual-confirmation-needed / not-machine-verifiable
```

Two stewards flagging the same accepted issue promotes it to P0 for synthesis.
Public behavior still follows `docs/design/core-contract.md`.

When an escaped bug shows that a map was missing a real constraint, add the
smallest guardrail or invariant that would have caught it. When a line only
repeats the root gotchas, delete it.
