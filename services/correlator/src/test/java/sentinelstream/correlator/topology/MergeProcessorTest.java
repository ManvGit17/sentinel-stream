package sentinelstream.correlator.topology;

import static org.assertj.core.api.Assertions.assertThat;

import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import org.apache.kafka.common.serialization.Serdes;
import org.apache.kafka.streams.StreamsBuilder;
import org.apache.kafka.streams.TestInputTopic;
import org.apache.kafka.streams.TestOutputTopic;
import org.apache.kafka.streams.TopologyTestDriver;
import org.apache.kafka.streams.kstream.Consumed;
import org.apache.kafka.streams.kstream.Produced;
import org.apache.kafka.streams.state.KeyValueStore;
import org.apache.kafka.streams.state.Stores;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import sentinelstream.correlator.TestKit;
import sentinelstream.correlator.attack.AttackMap;
import sentinelstream.correlator.config.CorrelatorProperties;
import sentinelstream.correlator.model.AlertRef;
import sentinelstream.correlator.model.Candidate;
import sentinelstream.correlator.model.Incident;
import sentinelstream.correlator.model.Redirect;
import sentinelstream.correlator.model.Session;
import sentinelstream.correlator.ops.CorrelatorMetrics;
import sentinelstream.correlator.serde.JsonSerde;
import tools.jackson.databind.JsonNode;

/** The merge stage on its own: candidates go in, incidents.open messages come out. */
class MergeProcessorTest {
  private TestKit.Clock clock;
  private SimpleMeterRegistry registry;
  private TopologyTestDriver driver;
  private TestInputTopic<String, Candidate> input;
  private TestOutputTopic<String, JsonNode> output;
  private long wall;

  @BeforeEach
  void setUp() {
    clock = new TestKit.Clock();
    registry = new SimpleMeterRegistry();
    wall = TestKit.T0.toEpochMilli();
    var strings = Serdes.String();
    StreamsBuilder builder = new StreamsBuilder();
    builder.addStateStore(
        Stores.keyValueStoreBuilder(
            Stores.inMemoryKeyValueStore(MergeProcessor.INCIDENTS),
            strings,
            new JsonSerde<>(Incident.class)));
    builder.addStateStore(
        Stores.keyValueStoreBuilder(
            Stores.inMemoryKeyValueStore(MergeProcessor.ALERT_INDEX), strings, strings));
    builder.addStateStore(
        Stores.keyValueStoreBuilder(
            Stores.inMemoryKeyValueStore(MergeProcessor.REDIRECTS),
            strings,
            new JsonSerde<>(Redirect.class)));
    CorrelatorProperties props = TestKit.props();
    builder.stream("candidates", Consumed.with(strings, new JsonSerde<>(Candidate.class)))
        .<String, JsonNode>process(
            () ->
                new MergeProcessor(props, AttackMap.load(), new CorrelatorMetrics(registry), clock),
            MergeProcessor.INCIDENTS,
            MergeProcessor.ALERT_INDEX,
            MergeProcessor.REDIRECTS)
        .to("out", Produced.with(strings, new JsonSerde<>(JsonNode.class)));
    driver = new TopologyTestDriver(builder.build(), TestKit.streamsProperties(), TestKit.T0);
    input =
        driver.createInputTopic(
            "candidates", strings.serializer(), new JsonSerde<>(Candidate.class).serializer());
    output =
        driver.createOutputTopic(
            "out", strings.deserializer(), new JsonSerde<>(JsonNode.class).deserializer());
  }

  @AfterEach
  void tearDown() {
    driver.close();
  }

  private void advance(Duration by) {
    long target = wall + by.toMillis();
    while (wall < target) {
      long step = Math.min(1_000, target - wall);
      wall += step;
      clock.set(wall);
      driver.advanceWallClockTime(Duration.ofMillis(step));
    }
  }

  private static List<AlertRef> alerts(String prefix, int from, int to, String label) {
    List<AlertRef> out = new ArrayList<>();
    for (int i = from; i < to; i++) {
      out.add(
          new AlertRef(
              TestKit.id(prefix + i),
              i * 1000L,
              "flow",
              label,
              "198.18.0.1",
              "192.168.0.1",
              null,
              0.9));
    }
    return out;
  }

  private void send(
      String incidentId, String type, String value, List<AlertRef> alerts, String reason) {
    Session s = new Session();
    s.incidentId = incidentId;
    s.type = type;
    s.value = value;
    s.firstSeen = alerts.stream().mapToLong(AlertRef::ts).min().orElseThrow();
    s.lastSeen = alerts.stream().mapToLong(AlertRef::ts).max().orElseThrow();
    s.alerts = new ArrayList<>(alerts);
    input.pipeInput(incidentId, new Candidate(s, reason));
  }

  private static List<AlertRef> concat(List<AlertRef> a, List<AlertRef> b) {
    List<AlertRef> out = new ArrayList<>(a);
    out.addAll(b);
    return out;
  }

  private double count(String name) {
    var c = registry.find(name).counter();
    return c == null ? 0 : c.count();
  }

  private static final String SRC = TestKit.id("incident-src");
  private static final String DST = TestKit.id("incident-dst");

  @Test
  void theIncidentWithTheMostAlertsSurvives() {
    List<AlertRef> shared = alerts("a", 0, 5, "SSH-Patator");
    send(SRC, "src_ip", "198.18.0.1", shared, "window_closed");
    advance(Duration.ofSeconds(5));
    send(
        DST,
        "dst_host",
        "192.168.0.1",
        concat(shared, alerts("b", 0, 3, "SSH-Patator")),
        "window_closed");
    advance(Duration.ofSeconds(60));

    List<JsonNode> out = output.readValuesToList();
    assertThat(out).hasSize(1);
    JsonNode incident = out.getFirst();
    assertThat(incident.get("incident_id").asString()).isEqualTo(DST);
    assertThat(incident.get("alert_count").asInt()).isEqualTo(8);
    assertThat(incident.get("merged_from").valueStream().map(JsonNode::asString))
        .containsExactly(SRC);
    assertThat(count("correlator.merges")).isEqualTo(1);
  }

  @Test
  void aTieGoesToTheEarliestStartThenToTheDestinationKey() {
    List<AlertRef> shared = alerts("t", 0, 4, "SSH-Patator");
    send(SRC, "src_ip", "198.18.0.1", shared, "window_closed");
    send(DST, "dst_host", "192.168.0.1", shared, "window_closed");
    advance(Duration.ofSeconds(60));
    JsonNode incident = output.readValuesToList().getFirst();
    assertThat(incident.get("incident_id").asString()).isEqualTo(DST);
  }

  @Test
  void theUnionIsCappedInTheMessageButTheCountIsTrue() {
    List<AlertRef> first = alerts("u", 0, 400, "SSH-Patator");
    List<AlertRef> second = alerts("u", 300, 600, "SSH-Patator"); // 100 shared
    send(SRC, "src_ip", "198.18.0.1", first, "window_closed");
    send(DST, "dst_host", "192.168.0.1", second, "window_closed");
    advance(Duration.ofSeconds(60));
    JsonNode incident = output.readValuesToList().getFirst();
    assertThat(incident.get("alert_count").asInt()).isEqualTo(600);
    assertThat(incident.get("alert_ids")).hasSize(500);
    assertThat(incident.get("counts_by_label").get("SSH-Patator").asInt()).isEqualTo(600);
  }

  @Test
  void mergedFromKeepsTheChain() {
    String third = TestKit.id("incident-third");
    List<AlertRef> a = alerts("c", 0, 3, "SSH-Patator");
    List<AlertRef> b = concat(a, alerts("d", 0, 3, "SSH-Patator"));
    send(SRC, "src_ip", "198.18.0.1", a, "window_closed");
    send(DST, "dst_host", "192.168.0.1", b, "window_closed");
    advance(Duration.ofSeconds(40));
    output.readValuesToList();

    // A larger incident that overlaps the merged one takes it over, with the whole chain.
    send(
        third,
        "dst_host",
        "192.168.0.9",
        concat(b, alerts("e", 0, 10, "SSH-Patator")),
        "window_closed");
    advance(Duration.ofSeconds(40));
    JsonNode incident = output.readValuesToList().getLast();
    assertThat(incident.get("incident_id").asString()).isEqualTo(third);
    assertThat(incident.get("merged_from").valueStream().map(JsonNode::asString))
        .containsExactlyInAnyOrder(SRC, DST);
  }

  @Test
  void aLaterCandidateOfAMergedAwayIncidentFoldsIntoTheSurvivor() {
    List<AlertRef> shared = alerts("r", 0, 4, "SSH-Patator");
    send(SRC, "src_ip", "198.18.0.1", shared, "window_closed");
    send(
        DST,
        "dst_host",
        "192.168.0.1",
        concat(shared, alerts("s", 0, 4, "SSH-Patator")),
        "window_closed");
    advance(Duration.ofSeconds(40));
    output.readValuesToList();

    // The source session closes again with one more alert, under its old id.
    send(
        SRC,
        "src_ip",
        "198.18.0.1",
        concat(shared, alerts("late", 0, 1, "SSH-Patator")),
        "window_closed");
    advance(Duration.ofSeconds(40));
    List<JsonNode> out = output.readValuesToList();
    assertThat(out).hasSize(1);
    assertThat(out.getFirst().get("incident_id").asString()).isEqualTo(DST);
    assertThat(out.getFirst().get("revision").asInt()).isEqualTo(2);
    assertThat(out.getFirst().get("alert_count").asInt()).isEqualTo(9);
  }

  @Test
  void overlappingCandidatesInsideTheHoldAreOneEmitAndLaterOnesAreANewRevision() {
    List<AlertRef> shared = alerts("h", 0, 4, "SSH-Patator");
    send(SRC, "src_ip", "198.18.0.1", shared, "window_closed");
    advance(Duration.ofSeconds(10));
    send(
        DST,
        "dst_host",
        "192.168.0.1",
        concat(shared, alerts("h2", 0, 3, "SSH-Patator")),
        "window_closed");
    advance(Duration.ofSeconds(60));
    assertThat(output.readValuesToList()).hasSize(1);

    // Much later, a bigger overlapping candidate: the survivor is emitted again as revision 2.
    send(
        DST,
        "dst_host",
        "192.168.0.1",
        concat(shared, alerts("h3", 0, 9, "SSH-Patator")),
        "window_closed");
    advance(Duration.ofSeconds(60));
    List<JsonNode> later = output.readValuesToList();
    assertThat(later).hasSize(1);
    assertThat(later.getFirst().get("revision").asInt()).isEqualTo(2);
  }

  @Test
  void identicalContentIsSuppressed() {
    List<AlertRef> alerts = alerts("i", 0, 5, "SSH-Patator");
    send(SRC, "src_ip", "198.18.0.1", alerts, "window_closed");
    advance(Duration.ofSeconds(40));
    assertThat(output.readValuesToList()).hasSize(1);

    send(SRC, "src_ip", "198.18.0.1", alerts, "window_closed");
    advance(Duration.ofSeconds(40));
    assertThat(output.readValuesToList()).isEmpty();
    assertThat(count("correlator.suppressed")).isEqualTo(1);
  }

  @Test
  void anEarlyEmitGoesOutAtOnce() {
    send(SRC, "src_ip", "198.18.0.1", alerts("e", 0, 3, "DDoS"), "severity_threshold");
    List<JsonNode> out = output.readValuesToList();
    assertThat(out).hasSize(1);
    assertThat(out.getFirst().get("emit_reason").asString()).isEqualTo("severity_threshold");
    assertThat(out.getFirst().get("severity").asString()).isEqualTo("high");
  }

  @Test
  void stateIsDeletedAfterTheRetention() {
    send(SRC, "src_ip", "198.18.0.1", alerts("x", 0, 5, "SSH-Patator"), "window_closed");
    advance(Duration.ofSeconds(40));
    output.readValuesToList();
    KeyValueStore<String, Incident> incidents = driver.getKeyValueStore(MergeProcessor.INCIDENTS);
    KeyValueStore<String, String> index = driver.getKeyValueStore(MergeProcessor.ALERT_INDEX);
    assertThat(incidents.approximateNumEntries()).isEqualTo(1);
    assertThat(index.approximateNumEntries()).isEqualTo(5);

    advance(Duration.ofHours(2).plusSeconds(30));
    assertThat(incidents.approximateNumEntries()).isZero();
    assertThat(index.approximateNumEntries()).isZero();
  }
}
