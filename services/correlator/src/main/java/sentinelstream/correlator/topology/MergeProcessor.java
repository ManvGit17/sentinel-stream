package sentinelstream.correlator.topology;

import java.nio.charset.StandardCharsets;
import java.security.MessageDigest;
import java.security.NoSuchAlgorithmException;
import java.time.Instant;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.Comparator;
import java.util.HashSet;
import java.util.HexFormat;
import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.TreeMap;
import java.util.function.LongSupplier;
import org.apache.kafka.streams.processor.PunctuationType;
import org.apache.kafka.streams.processor.api.Processor;
import org.apache.kafka.streams.processor.api.ProcessorContext;
import org.apache.kafka.streams.processor.api.Record;
import org.apache.kafka.streams.state.KeyValueIterator;
import org.apache.kafka.streams.state.KeyValueStore;
import sentinelstream.correlator.attack.AttackMap;
import sentinelstream.correlator.config.CorrelatorProperties;
import sentinelstream.correlator.model.AlertRef;
import sentinelstream.correlator.model.Candidate;
import sentinelstream.correlator.model.Incident;
import sentinelstream.correlator.model.Redirect;
import sentinelstream.correlator.model.Session;
import sentinelstream.correlator.ops.CorrelatorMetrics;
import sentinelstream.correlator.serde.Json;
import sentinelstream.correlator.severity.SeverityPolicy;
import tools.jackson.databind.JsonNode;
import tools.jackson.databind.node.ArrayNode;
import tools.jackson.databind.node.ObjectNode;

/**
 * Merges candidates that share alerts into one incident, holds closing incidents briefly so
 * overlapping ones can merge first, and emits an incident only when its content changed (ADR 0019).
 * It runs on one partition because it must see every candidate. Its state is bounded by count as
 * well as by time: an incident stops taking in others at maxIncidentAlerts, and above
 * maxRetainedAlerts the longest-idle incidents are dropped.
 */
public final class MergeProcessor implements Processor<String, Candidate, String, JsonNode> {
  public static final String INCIDENTS = "incidents";
  public static final String ALERT_INDEX = "alert-index";
  public static final String REDIRECTS = "redirects";
  public static final String SOURCE = "correlator";
  public static final String SCHEMA_VERSION = "1.1";

  private static final DateTimeFormatter TS =
      DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'").withZone(ZoneOffset.UTC);

  private final CorrelatorProperties props;
  private final SeverityPolicy severity;
  private final CorrelatorMetrics metrics;
  private final LongSupplier clock;

  private ProcessorContext<String, JsonNode> context;
  private KeyValueStore<String, Incident> incidents;
  private KeyValueStore<String, String> alertIndex;
  private KeyValueStore<String, Redirect> redirects;

  public MergeProcessor(
      CorrelatorProperties props,
      AttackMap attackMap,
      CorrelatorMetrics metrics,
      LongSupplier clock) {
    this.props = props;
    this.severity = new SeverityPolicy(attackMap, label -> {});
    this.metrics = metrics;
    this.clock = clock;
  }

  @Override
  public void init(ProcessorContext<String, JsonNode> context) {
    this.context = context;
    this.incidents = context.getStateStore(INCIDENTS);
    this.alertIndex = context.getStateStore(ALERT_INDEX);
    this.redirects = context.getStateStore(REDIRECTS);
    context.schedule(props.mergePunctuateEvery(), PunctuationType.WALL_CLOCK_TIME, this::punctuate);
  }

  @Override
  public void process(Record<String, Candidate> record) {
    Candidate candidate = record.value();
    Session session = candidate.session();
    long now = clock.getAsLong();
    String target = resolve(session.incidentId);

    // 1. Which stored incidents does this candidate overlap with?
    Set<String> overlap = new LinkedHashSet<>();
    for (AlertRef a : session.alerts) {
      String existing = alertIndex.get(a.eventId());
      if (existing != null) {
        overlap.add(resolve(existing));
      }
    }
    if (incidents.get(target) != null) {
      overlap.add(target);
    }

    // 2. Fold the candidate into its own incident, creating it when it is new.
    Incident own = incidents.get(target);
    if (own == null) {
      own = new Incident();
      own.incidentId = target;
      own.keyType = session.type;
      own.keyValue = session.value;
      own.firstSeen = session.firstSeen;
      own.lastSeen = session.lastSeen;
    }
    union(own, session.alerts);
    own.firstSeen = Math.min(own.firstSeen, session.firstSeen);
    own.lastSeen = Math.max(own.lastSeen, session.lastSeen);
    if (session.incidentId.equals(target) && own.keyType.equals(session.type)) {
      own.keyValue = session.value;
    }

    // 3. Merge every other overlapping incident into the survivor.
    Map<String, Incident> parts = new LinkedHashMap<>();
    parts.put(own.incidentId, own);
    for (String id : overlap) {
      if (!parts.containsKey(id)) {
        Incident other = incidents.get(id);
        if (other != null) {
          parts.put(id, other);
        }
      }
    }
    List<Incident> changed =
        parts.size() > 1 ? merge(own, parts.values().stream().toList(), now) : List.of(own);

    // 4. Emit now for an early emit; hold a closing incident so overlapping ones can join it.
    for (Incident incident : changed) {
      incident.updatedAt = now;
      if (candidate.emitReason().equals("severity_threshold")) {
        emit(incident, candidate.emitReason(), now);
      } else {
        if (incident.pendingSince == 0) {
          incident.pendingSince = now;
        }
        incident.pendingReason = candidate.emitReason();
      }
      incidents.put(incident.incidentId, incident);
      indexAlerts(incident);
    }
  }

  private String resolve(String id) {
    String current = id;
    for (int hops = 0; hops < 16; hops++) {
      Redirect r = redirects.get(current);
      if (r == null) {
        return current;
      }
      current = r.to();
    }
    return current;
  }

  private static void union(Incident into, List<AlertRef> alerts) {
    Set<String> known = new LinkedHashSet<>();
    for (AlertRef a : into.alerts) {
      known.add(a.eventId());
    }
    for (AlertRef a : alerts) {
      if (known.add(a.eventId())) {
        into.alerts.add(a);
      }
    }
  }

  /**
   * The survivor has the most alerts; ties go to the earliest start, then dst_host, then the id. It
   * takes in the others, largest first, as long as it stays within maxIncidentAlerts; the rest stay
   * incidents of their own.
   *
   * @return the incidents to write, the candidate's own last so that a shared alert points to it
   */
  private List<Incident> merge(Incident own, List<Incident> parts, long now) {
    Comparator<Incident> order =
        Comparator.<Incident>comparingInt(i -> -i.alerts.size())
            .thenComparingLong(i -> i.firstSeen)
            .thenComparingInt(i -> i.keyType.equals(SessionProcessor.DST_HOST) ? 0 : 1)
            .thenComparing(i -> i.incidentId);
    List<Incident> sorted = new ArrayList<>(parts);
    sorted.sort(order);
    Incident survivor = sorted.getFirst();
    Set<String> held = new HashSet<>();
    survivor.alerts.forEach(a -> held.add(a.eventId()));
    boolean absorbed = false;
    boolean ownAbsorbed = false;
    for (Incident loser : sorted.subList(1, sorted.size())) {
      long added = loser.alerts.stream().filter(a -> !held.contains(a.eventId())).count();
      // One that brings no new alert is a duplicate and is merged whatever the size.
      if (added > 0 && held.size() + added > props.maxIncidentAlerts()) {
        continue;
      }
      absorbed = true;
      ownAbsorbed |= loser == own;
      loser.alerts.forEach(a -> held.add(a.eventId()));
      union(survivor, loser.alerts);
      survivor.firstSeen = Math.min(survivor.firstSeen, loser.firstSeen);
      survivor.lastSeen = Math.max(survivor.lastSeen, loser.lastSeen);
      Set<String> merged = new LinkedHashSet<>(survivor.mergedFrom);
      merged.add(loser.incidentId);
      merged.addAll(loser.mergedFrom);
      survivor.mergedFrom = new ArrayList<>(merged);
      redirects.put(loser.incidentId, new Redirect(survivor.incidentId, now));
      for (String older : loser.mergedFrom) {
        redirects.put(older, new Redirect(survivor.incidentId, now));
      }
      incidents.delete(loser.incidentId);
      if (loser.pendingSince != 0 && survivor.pendingSince == 0) {
        survivor.pendingSince = loser.pendingSince;
        survivor.pendingReason = loser.pendingReason;
      }
      metrics.merge();
    }
    if (survivor == own || ownAbsorbed) {
      return List.of(survivor);
    }
    return absorbed ? List.of(survivor, own) : List.of(own);
  }

  private void indexAlerts(Incident incident) {
    for (AlertRef a : incident.alerts) {
      alertIndex.put(a.eventId(), incident.incidentId);
    }
  }

  private void punctuate(long ignored) {
    long now = clock.getAsLong();
    List<Incident> due = new ArrayList<>();
    List<Incident> expired = new ArrayList<>();
    try (KeyValueIterator<String, Incident> all = incidents.all()) {
      while (all.hasNext()) {
        Incident i = all.next().value;
        if (i.pendingSince != 0 && now - i.pendingSince >= props.mergeHold().toMillis()) {
          due.add(i);
        } else if (now - i.updatedAt >= props.retention().toMillis()) {
          expired.add(i);
        }
      }
    }
    for (Incident i : due) {
      emit(i, i.pendingReason, now);
      i.updatedAt = now;
      incidents.put(i.incidentId, i);
    }
    expired.forEach(this::remove);
    evictAboveCap();
    List<String> oldRedirects = new ArrayList<>();
    try (KeyValueIterator<String, Redirect> all = redirects.all()) {
      while (all.hasNext()) {
        var entry = all.next();
        if (now - entry.value.at() >= props.retention().toMillis()) {
          oldRedirects.add(entry.key);
        }
      }
    }
    oldRedirects.forEach(redirects::delete);
  }

  /** Drop an incident and the index entries that still point to it (an alert can be in two). */
  private void remove(Incident incident) {
    for (AlertRef a : incident.alerts) {
      if (incident.incidentId.equals(alertIndex.get(a.eventId()))) {
        alertIndex.delete(a.eventId());
      }
    }
    incidents.delete(incident.incidentId);
  }

  /**
   * Above maxRetainedAlerts, drop the longest-idle incidents that are not waiting to be emitted.
   */
  private void evictAboveCap() {
    if (alertIndex.approximateNumEntries() <= props.maxRetainedAlerts()) {
      return; // the in-memory store counts exactly
    }
    record Idle(String id, long updatedAt) {}
    List<Idle> idle = new ArrayList<>();
    try (KeyValueIterator<String, Incident> all = incidents.all()) {
      while (all.hasNext()) {
        Incident i = all.next().value;
        if (i.pendingSince == 0) {
          idle.add(new Idle(i.incidentId, i.updatedAt));
        }
      }
    }
    idle.sort(Comparator.comparingLong(Idle::updatedAt).thenComparing(Idle::id));
    for (Idle oldest : idle) {
      if (alertIndex.approximateNumEntries() <= props.maxRetainedAlerts()) {
        return;
      }
      remove(incidents.get(oldest.id()));
      metrics.evictedIncident();
    }
  }

  /** Emit the incident unless nothing changed since the last emit. */
  private void emit(Incident incident, String reason, long now) {
    incident.pendingSince = 0;
    incident.pendingReason = null;
    SeverityPolicy.Assessment assessment = severity.assess(incident.alerts);
    List<AlertRef> ordered = new ArrayList<>(incident.alerts);
    ordered.sort(Comparator.comparingLong(AlertRef::ts).thenComparing(AlertRef::eventId));
    List<AlertRef> kept = ordered.subList(0, Math.min(ordered.size(), props.maxAlerts()));
    Map<String, Integer> counts = new TreeMap<>();
    for (AlertRef a : incident.alerts) {
      counts.merge(a.label(), 1, Integer::sum);
    }

    ObjectNode body = Json.MAPPER.createObjectNode();
    ObjectNode key = body.putObject("correlation_key");
    key.put("type", incident.keyType);
    key.put("value", incident.keyValue);
    body.put("first_seen", TS.format(Instant.ofEpochMilli(incident.firstSeen)));
    body.put("last_seen", TS.format(Instant.ofEpochMilli(incident.lastSeen)));
    body.put("alert_count", incident.alerts.size());
    ArrayNode ids = body.putArray("alert_ids");
    kept.stream().map(AlertRef::eventId).sorted().forEach(ids::add);
    ObjectNode byLabel = body.putObject("counts_by_label");
    counts.forEach(byLabel::put);
    body.put("severity", assessment.severity());
    ArrayNode tactics = body.putArray("tactics");
    assessment.tactics().forEach(tactics::add);
    ArrayNode techniques = body.putArray("techniques");
    assessment.techniques().forEach(techniques::add);
    ArrayNode merged = body.putArray("merged_from");
    incident.mergedFrom.stream().sorted().forEach(merged::add);

    String hash = hash(body);
    if (hash.equals(incident.lastEmittedHash)) {
      metrics.suppressed();
      return;
    }
    incident.lastEmittedHash = hash;
    incident.revision += 1;

    ObjectNode message = Json.MAPPER.createObjectNode();
    message.put("event_id", Ids.event(incident.incidentId, incident.revision));
    message.put("ts", TS.format(Instant.ofEpochMilli(incident.lastSeen)));
    message.put("source", SOURCE);
    message.put("schema_version", SCHEMA_VERSION);
    message.put("incident_id", incident.incidentId);
    message.put("revision", incident.revision);
    body.properties().forEach(f -> message.set(f.getKey(), f.getValue()));
    message.put("emit_reason", reason);
    metrics.incidentEmitted(reason, assessment.severity());
    context.forward(new Record<>(incident.incidentId, message, now));
  }

  /** sha256 of the canonical content, so an unchanged incident is not emitted twice. */
  static String hash(ObjectNode content) {
    try {
      String canonical = Json.MAPPER.writeValueAsString(sortKeys(content));
      byte[] digest =
          MessageDigest.getInstance("SHA-256").digest(canonical.getBytes(StandardCharsets.UTF_8));
      return HexFormat.of().formatHex(digest);
    } catch (NoSuchAlgorithmException e) {
      throw new IllegalStateException(e);
    }
  }

  private static JsonNode sortKeys(JsonNode node) {
    if (node.isObject()) {
      ObjectNode sorted = Json.MAPPER.createObjectNode();
      node.properties().stream()
          .sorted(Map.Entry.comparingByKey())
          .forEach(f -> sorted.set(f.getKey(), sortKeys(f.getValue())));
      return sorted;
    }
    return node;
  }
}
