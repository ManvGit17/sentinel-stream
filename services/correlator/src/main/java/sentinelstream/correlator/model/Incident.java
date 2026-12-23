package sentinelstream.correlator.model;

import java.util.ArrayList;
import java.util.List;

/** The merge stage's working state for one incident. Serialised as JSON in a state store. */
public class Incident {
  public String incidentId;
  public String keyType;
  public String keyValue;
  public long firstSeen;
  public long lastSeen;
  public List<AlertRef> alerts = new ArrayList<>();
  public List<String> mergedFrom = new ArrayList<>();
  public int revision;
  public String lastEmittedHash;

  /** Wall-clock millis since which the incident waits for the merge hold; 0 when not pending. */
  public long pendingSince;

  public String pendingReason;

  /** Wall-clock millis of the last update, for expiry. */
  public long updatedAt;

  public Incident() {}
}
