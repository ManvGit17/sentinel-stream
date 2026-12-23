package sentinelstream.correlator.topology;

import java.util.ArrayList;
import java.util.List;
import java.util.function.LongSupplier;
import org.apache.kafka.streams.processor.PunctuationType;
import org.apache.kafka.streams.processor.api.Processor;
import org.apache.kafka.streams.processor.api.ProcessorContext;
import org.apache.kafka.streams.processor.api.Record;
import org.apache.kafka.streams.state.KeyValueIterator;
import org.apache.kafka.streams.state.KeyValueStore;
import sentinelstream.correlator.attack.AttackMap;
import sentinelstream.correlator.config.CorrelatorProperties;
import sentinelstream.correlator.model.Alert;
import sentinelstream.correlator.model.AlertRef;
import sentinelstream.correlator.model.Candidate;
import sentinelstream.correlator.model.Session;
import sentinelstream.correlator.ops.CorrelatorMetrics;
import sentinelstream.correlator.severity.SeverityPolicy;

/**
 * Bounded sessions for one correlation key type (ADR 0018). Event time comes from the alert's ts. A
 * session ends when it has been quiet for the gap plus the grace, when it is older than the maximum
 * duration, or when it holds the maximum number of alerts. A session that reaches high severity is
 * also forwarded early and stays open.
 */
public final class SessionProcessor implements Processor<String, Alert, String, Candidate> {
  public static final String SRC_IP = "src_ip";
  public static final String DST_HOST = "dst_host";

  private final String type;
  private final String storeName;
  private final CorrelatorProperties props;
  private final SeverityPolicy severity;
  private final AttackMap attackMap;
  private final CorrelatorMetrics metrics;
  private final LongSupplier clock;

  private ProcessorContext<String, Candidate> context;
  private KeyValueStore<String, Session> store;
  private long streamTime = Long.MIN_VALUE;
  private long lastArrival = Long.MIN_VALUE;

  public SessionProcessor(
      String type,
      String storeName,
      CorrelatorProperties props,
      AttackMap attackMap,
      CorrelatorMetrics metrics,
      LongSupplier clock) {
    this.type = type;
    this.storeName = storeName;
    this.props = props;
    this.attackMap = attackMap;
    this.metrics = metrics;
    this.clock = clock;
    this.severity = new SeverityPolicy(attackMap, label -> {});
  }

  @Override
  public void init(ProcessorContext<String, Candidate> context) {
    this.context = context;
    this.store = context.getStateStore(storeName);
    context.schedule(props.punctuateEvery(), PunctuationType.WALL_CLOCK_TIME, this::punctuate);
  }

  @Override
  public void process(Record<String, Alert> record) {
    Alert alert = record.value();
    String key = type.equals(SRC_IP) ? alert.srcKey() : alert.dstKey();
    metrics.alert(type);
    // An alert reaches both paths; count an unmapped label once, on the source path (or the
    // destination path when the alert has no source).
    boolean countsOnThisPath = type.equals(SRC_IP) || alert.srcKey() == null;
    if (countsOnThisPath && attackMap.find(alert.kind(), alert.label()) == null) {
      metrics.unmappedLabel(alert.label());
    }
    streamTime = Math.max(streamTime, alert.ts());
    lastArrival = clock.getAsLong();
    long closeTime = closeTime();

    Session session = store.get(key);
    if (session != null && session.contains(alert.eventId())) {
      metrics.duplicateAlert(type);
      return;
    }
    long window = props.sessionGap().toMillis();
    if (session == null && alert.ts() + window + props.grace().toMillis() < closeTime) {
      metrics.lateAlert(type);
      return;
    }
    if (session != null) {
      if (alert.ts() < session.firstSeen - window) {
        // Older than the session by more than the gap: it belongs to an earlier, closed session.
        metrics.lateAlert(type);
        return;
      }
      if (alert.ts() > session.lastSeen + window) {
        close(key, session, "window_closed");
        session = null;
      } else if (alert.ts() - session.firstSeen > props.maxDuration().toMillis()) {
        close(key, session, "max_duration");
        session = null;
      }
    }

    AlertRef ref = AlertRef.of(alert);
    if (session == null) {
      session = Session.start(Ids.incident(type, key, alert.eventId()), type, key, ref);
    } else {
      session.add(ref);
    }

    if (session.alerts.size() >= props.maxAlerts()) {
      close(key, session, "max_alerts");
      metrics.setOpenSessions(type, (int) store.approximateNumEntries());
      return;
    }

    SeverityPolicy.Assessment now = severity.assess(session.alerts);
    if (SeverityPolicy.rank(now.severity()) >= SeverityPolicy.rank("high")
        && SeverityPolicy.rank(now.severity()) > SeverityPolicy.rank(session.emittedSeverity)
        && qualifies(session, now)) {
      session.emittedSeverity = now.severity();
      forward(session, "severity_threshold");
    }
    store.put(key, session);
    metrics.setOpenSessions(type, (int) store.approximateNumEntries());
  }

  /** Stream time while alerts are flowing; the wall clock once the input has been quiet. */
  long closeTime() {
    long wall = clock.getAsLong();
    boolean flowing =
        lastArrival != Long.MIN_VALUE && wall - lastArrival <= props.idleAfter().toMillis();
    if (flowing) {
      return streamTime;
    }
    return streamTime == Long.MIN_VALUE ? wall : Math.max(streamTime, wall);
  }

  private void punctuate(long ignored) {
    long closeTime = closeTime();
    long quiet = props.sessionGap().toMillis() + props.grace().toMillis();
    List<String> expired = new ArrayList<>();
    List<String> tooOld = new ArrayList<>();
    try (KeyValueIterator<String, Session> all = store.all()) {
      while (all.hasNext()) {
        var entry = all.next();
        Session s = entry.value;
        if (s.lastSeen + quiet <= closeTime) {
          expired.add(entry.key);
        } else if (closeTime - s.firstSeen >= props.maxDuration().toMillis()) {
          tooOld.add(entry.key);
        }
      }
    }
    for (String key : expired) {
      close(key, store.get(key), "window_closed");
    }
    for (String key : tooOld) {
      close(key, store.get(key), "max_duration");
    }
    metrics.setOpenSessions(type, (int) store.approximateNumEntries());
  }

  /** Delete a session, forwarding it as a candidate when it qualifies. */
  private void close(String key, Session session, String reason) {
    store.delete(key);
    metrics.sessionClosed(type, reason);
    SeverityPolicy.Assessment assessment = severity.assess(session.alerts);
    boolean everEmitted = session.emittedSeverity != null;
    if (everEmitted || qualifies(session, assessment)) {
      forward(session, reason);
    } else {
      boolean enoughSources = session.distinctSources().size() >= props.dstMinSources();
      boolean strong = isStrong(session, assessment);
      metrics.sessionDropped(
          type,
          type.equals(DST_HOST) && strong && !enoughSources ? "single_source" : "below_threshold");
    }
  }

  private boolean isStrong(Session session, SeverityPolicy.Assessment assessment) {
    return SeverityPolicy.rank(assessment.severity()) >= SeverityPolicy.rank("medium")
        || session.alerts.size() >= props.minAlerts();
  }

  /** The qualification rule (ADR 0018): strong enough, and for a host, from enough sources. */
  boolean qualifies(Session session, SeverityPolicy.Assessment assessment) {
    if (!isStrong(session, assessment)) {
      return false;
    }
    if (type.equals(SRC_IP)) {
      return true;
    }
    return session.distinctSources().size() >= props.dstMinSources() || session.hasLogAlert();
  }

  private void forward(Session session, String reason) {
    metrics.candidate();
    Session copy = copy(session);
    context.forward(
        new Record<>(session.incidentId, new Candidate(copy, reason), clock.getAsLong()));
  }

  private static Session copy(Session s) {
    Session c = new Session();
    c.incidentId = s.incidentId;
    c.type = s.type;
    c.value = s.value;
    c.firstSeen = s.firstSeen;
    c.lastSeen = s.lastSeen;
    c.alerts = new ArrayList<>(s.alerts);
    c.sources = new ArrayList<>(s.sources);
    c.emittedSeverity = s.emittedSeverity;
    return c;
  }
}
