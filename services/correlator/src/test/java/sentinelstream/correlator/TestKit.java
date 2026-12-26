package sentinelstream.correlator;

import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import java.nio.charset.StandardCharsets;
import java.time.Duration;
import java.time.Instant;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.ArrayList;
import java.util.List;
import java.util.Properties;
import java.util.UUID;
import java.util.function.LongSupplier;
import org.apache.kafka.common.serialization.ByteArrayDeserializer;
import org.apache.kafka.common.serialization.ByteArraySerializer;
import org.apache.kafka.common.serialization.Serdes;
import org.apache.kafka.streams.StreamsConfig;
import org.apache.kafka.streams.TestInputTopic;
import org.apache.kafka.streams.TestOutputTopic;
import org.apache.kafka.streams.TopologyTestDriver;
import org.apache.kafka.streams.errors.LogAndContinueExceptionHandler;
import org.apache.kafka.streams.errors.LogAndContinueProcessingExceptionHandler;
import sentinelstream.correlator.attack.AttackMap;
import sentinelstream.correlator.config.CorrelatorProperties;
import sentinelstream.correlator.ops.CorrelatorMetrics;
import sentinelstream.correlator.serde.JsonSerde;
import sentinelstream.correlator.topology.CorrelatorTopology;
import tools.jackson.databind.JsonNode;

/** Test helpers: a topology driver whose wall clock and event time are driven explicitly. */
public final class TestKit {
  public static final Instant T0 = Instant.parse("2026-12-21T10:00:00Z");
  private static final DateTimeFormatter TS =
      DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'").withZone(ZoneOffset.UTC);

  private TestKit() {}

  /** A clock the test moves by hand. */
  public static final class Clock implements LongSupplier {
    private long now = T0.toEpochMilli();

    @Override
    public long getAsLong() {
      return now;
    }

    public void set(long millis) {
      now = millis;
    }
  }

  public static Properties streamsProperties() {
    Properties p = new Properties();
    p.put(StreamsConfig.APPLICATION_ID_CONFIG, "correlator");
    p.put(StreamsConfig.BOOTSTRAP_SERVERS_CONFIG, "dummy:9092");
    p.put(StreamsConfig.PROCESSING_GUARANTEE_CONFIG, StreamsConfig.EXACTLY_ONCE_V2);
    p.put(StreamsConfig.ERRORS_DEAD_LETTER_QUEUE_TOPIC_NAME_CONFIG, "alerts.scored.dlq");
    p.put(
        StreamsConfig.DESERIALIZATION_EXCEPTION_HANDLER_CLASS_CONFIG,
        LogAndContinueExceptionHandler.class);
    p.put(
        StreamsConfig.PROCESSING_EXCEPTION_HANDLER_CLASS_CONFIG,
        LogAndContinueProcessingExceptionHandler.class);
    p.put(StreamsConfig.TOPOLOGY_OPTIMIZATION_CONFIG, StreamsConfig.OPTIMIZE);
    return p;
  }

  /** A driver plus its topics. Call {@link #advanceTo} to move both clocks. */
  public static final class Rig implements AutoCloseable {
    public final Clock clock = new Clock();
    public final CorrelatorMetrics metrics;
    public final SimpleMeterRegistry registry = new SimpleMeterRegistry();
    public final TopologyTestDriver driver;
    public final TestInputTopic<byte[], byte[]> input;
    public final TestOutputTopic<String, JsonNode> incidents;
    public final TestOutputTopic<byte[], byte[]> dlq;
    private long wall = T0.toEpochMilli();

    public Rig(CorrelatorProperties props) {
      this.metrics = new CorrelatorMetrics(registry);
      Properties streams = streamsProperties();
      var topology = CorrelatorTopology.build(props, AttackMap.load(), metrics, clock, streams);
      this.driver = new TopologyTestDriver(topology, streams, T0);
      this.input =
          driver.createInputTopic(
              CorrelatorTopology.ALERTS, new ByteArraySerializer(), new ByteArraySerializer());
      this.incidents =
          driver.createOutputTopic(
              CorrelatorTopology.INCIDENTS,
              Serdes.String().deserializer(),
              new JsonSerde<>(JsonNode.class).deserializer());
      this.dlq =
          driver.createOutputTopic(
              "alerts.scored.dlq", new ByteArrayDeserializer(), new ByteArrayDeserializer());
    }

    /** Move the wall clock forward to T0 + offset, firing wall-clock punctuators on the way. */
    public void advanceTo(Duration offset) {
      long target = T0.toEpochMilli() + offset.toMillis();
      while (wall < target) {
        long step = Math.min(1_000, target - wall);
        wall += step;
        clock.set(wall);
        driver.advanceWallClockTime(Duration.ofMillis(step));
      }
    }

    /** Send an alert at event time T0 + offset, moving the wall clock there first. */
    public void send(Duration offset, String json, String key) {
      advanceTo(offset);
      input.pipeInput(
          key.getBytes(StandardCharsets.UTF_8),
          json.getBytes(StandardCharsets.UTF_8),
          T0.plus(offset));
    }

    public List<JsonNode> drainIncidents() {
      List<JsonNode> out = new ArrayList<>();
      incidents.readValuesToList().forEach(out::add);
      return out;
    }

    public double count(String name, String... tags) {
      var counter = registry.find(name).tags(tags).counter();
      return counter == null ? 0 : counter.count();
    }

    @Override
    public void close() {
      driver.close();
    }
  }

  public static String id(String seed) {
    return UUID.nameUUIDFromBytes(seed.getBytes(StandardCharsets.UTF_8)).toString();
  }

  /** A contract-valid alerts.scored message. */
  public static String alert(
      String eventId,
      Duration offset,
      String kind,
      String label,
      String srcIp,
      String dstIp,
      String host) {
    return alertAt(eventId, T0.plus(offset), kind, label, srcIp, dstIp, host);
  }

  public static String alertAt(
      String eventId,
      Instant ts,
      String kind,
      String label,
      String srcIp,
      String dstIp,
      String host) {
    return "{\"event_id\":\"%s\",\"ts\":\"%s\",\"source\":\"test\",\"schema_version\":\"1.0\","
            .formatted(eventId, TS.format(ts))
        + "\"source_event_id\":\"%s\",\"kind\":\"%s\",\"src_ip\":%s,\"dst_ip\":%s,\"host\":%s,"
            .formatted(id("raw-" + eventId), kind, quote(srcIp), quote(dstIp), quote(host))
        + "\"score\":0.9,\"anomaly_score\":null,\"label\":\"%s\",".formatted(label)
        + "\"model_version\":\"flow-clf@1\",\"top_features\":[]}";
  }

  public static String flow(String eventId, Duration offset, String label, String src, String dst) {
    return alert(eventId, offset, "flow", label, src, dst, null);
  }

  private static String quote(String s) {
    return s == null ? "null" : "\"" + s + "\"";
  }

  public static CorrelatorProperties props() {
    return CorrelatorProperties.defaults();
  }

  /** The defaults with a different alert cap, for the max_alerts tests. */
  public static CorrelatorProperties propsWithMaxAlerts(int maxAlerts) {
    CorrelatorProperties d = CorrelatorProperties.defaults();
    return new CorrelatorProperties(
        d.sessionGap(),
        d.grace(),
        d.maxDuration(),
        maxAlerts,
        d.minAlerts(),
        d.dstMinSources(),
        d.idleAfter(),
        d.punctuateEvery(),
        d.mergeHold(),
        d.retention(),
        d.mergePunctuateEvery(),
        d.maxIncidentAlerts(),
        d.maxRetainedAlerts());
  }

  /** The defaults with smaller bounds on the merge stage's state. */
  public static CorrelatorProperties propsWithStateLimits(int incidentAlerts, int retainedAlerts) {
    CorrelatorProperties d = CorrelatorProperties.defaults();
    return new CorrelatorProperties(
        d.sessionGap(),
        d.grace(),
        d.maxDuration(),
        d.maxAlerts(),
        d.minAlerts(),
        d.dstMinSources(),
        d.idleAfter(),
        d.punctuateEvery(),
        d.mergeHold(),
        d.retention(),
        d.mergePunctuateEvery(),
        incidentAlerts,
        retainedAlerts);
  }
}
