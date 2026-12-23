package sentinelstream.correlator.model;

import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

/** An open session for one correlation value. Serialised as JSON in a state store. */
public class Session {
  public String incidentId;
  public String type;
  public String value;
  public long firstSeen;
  public long lastSeen;
  public List<AlertRef> alerts = new ArrayList<>();
  public List<String> sources = new ArrayList<>();
  public String emittedSeverity;

  public Session() {}

  public static Session start(String incidentId, String type, String value, AlertRef first) {
    Session s = new Session();
    s.incidentId = incidentId;
    s.type = type;
    s.value = value;
    s.firstSeen = first.ts();
    s.lastSeen = first.ts();
    s.add(first);
    return s;
  }

  public boolean contains(String eventId) {
    for (AlertRef a : alerts) {
      if (a.eventId().equals(eventId)) {
        return true;
      }
    }
    return false;
  }

  public void add(AlertRef ref) {
    alerts.add(ref);
    firstSeen = Math.min(firstSeen, ref.ts());
    lastSeen = Math.max(lastSeen, ref.ts());
    if (ref.srcIp() != null && !sources.contains(ref.srcIp())) {
      sources.add(ref.srcIp());
    }
  }

  public boolean hasLogAlert() {
    return alerts.stream().anyMatch(a -> "log".equals(a.kind()));
  }

  public Set<String> distinctSources() {
    return new LinkedHashSet<>(sources);
  }
}
