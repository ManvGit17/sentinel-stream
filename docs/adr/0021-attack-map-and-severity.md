# ADR 0021: ATT&CK map and severity

- Status: accepted
- Date: 2026-12-21

## Context

An incident should say what the attacker is probably doing, in MITRE ATT&CK terms, and how serious
it is. The models only output a label, so this is a guess from a map, not a finding.

## Decision

- **A label-to-technique map** (`attack-map.json`, one `why` per entry), keyed by `kind:label`:

  | Key | Technique | Tactic | Base severity |
  |---|---|---|---|
  | `flow:PortScan` | T1046 Network Service Discovery | TA0007 Discovery | low |
  | `flow:FTP-Patator`, `flow:SSH-Patator` | T1110.001 Password Guessing | TA0006 Credential Access | medium |
  | `flow:DoS Hulk`, `GoldenEye`, `Slowloris`, `Slowhttptest` | T1499.002 Service Exhaustion Flood | TA0040 Impact | high |
  | `flow:DDoS` | T1498.001 Direct Network Flood | TA0040 Impact | high |
  | `flow:WebAttack` | T1190 Exploit Public-Facing Application | TA0001 Initial Access | high |
  | `flow:Botnet` | T1071.001 Web Protocols | TA0011 Command and Control | high |
  | `flow:anomaly` | none | none | low |
  | `log:anomaly` | none | none | low |

- **BGL anomalies are system faults, not attacks.** They are correlated by host (so a failing node
  shows up as one incident) but never mapped to a technique. The autoencoder-only `flow:anomaly`
  means "unusual", not a class, so it maps to nothing as well.
- **A scan is Discovery (TA0007) with T1046**, not Reconnaissance. T1595 Active Scanning is the
  pre-compromise alternative; T1046 describes probing services. The earlier contract example
  listed `TA0043` next to `T1046`, which is wrong (T1046 belongs to TA0007); the example is fixed.
- **An unknown label** maps to no technique, base severity low, and is counted in
  `correlator_unmapped_labels_total{label}`, so a new class is noticed rather than hidden.
- **Severity** is a pure function of the session's alerts: start at the highest base severity; add
  one level if the alerts span at least two tactics (a chain, such as discovery then credential
  access); add one level if there are at least 100 alerts; cap at critical. A scan (low) followed
  by a brute force (medium) is therefore high, which is what triggers the early emit.

## Alternatives considered

- **Classes straight from the models' probabilities**: severity from a calibrated score would mix
  "how sure" with "how bad".
- **Learning the map**: there is no labelled incident data.
- **Mapping BGL anomalies to a technique**: it would present hardware faults as attacks.

## Consequences

- The map is a file, reviewed like code; a new label needs one line and a test passes only when
  every class the flow model can output is mapped.
- Severity is a rule of thumb. It is transparent and testable, and it is not a risk score.
