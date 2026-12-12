# RCA: <incident id>: <one-line title>

## Summary
<3 lines: what broke, why, how it was mitigated>

## Impact
- Who: <customers / merchants / internal services affected>
- How many: <counts, with the query or source>
- How long: <start - end, duration>

## Timeline
| time (UTC) | event | evidence |
|---|---|---|
| | | |

## Detection
- How found: <alert / customer report / ...>
- Time to detect: <start of impact -> alert>

## Trigger vs root cause
- Trigger: <the change or event that exposed the problem>
- Root cause: <the underlying defect>

## Root cause
<mechanism, with file:line and release>

Chain of whys:
1. Why ...? Because ...
2. Why ...? Because ...
3. Why ...? Because ... (ends at a process gap, never a person)

## Contributing factors
- <factor>

## Hypotheses considered
| id | hypothesis | prediction | test | result | evidence |
|---|---|---|---|---|---|
| H1 | | | | supported / rejected / unproven | |

## What went well / badly
- Went well: <...>
- Went badly: <...>

## Action items
| type (prevent/detect/mitigate) | action | owner team | due |
|---|---|---|---|
| mitigate | | | |

## Confidence and open questions
- Confidence: <high = reproduced | medium = log evidence only | low = otherwise>, because <...>
- Open questions: <...>
