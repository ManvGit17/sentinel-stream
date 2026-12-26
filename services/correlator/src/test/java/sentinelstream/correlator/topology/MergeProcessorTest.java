package sentinelstream.correlator.topology;

import static org.assertj.core.api.Assertions.assertThat;

import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import java.time.Duration;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.stream.IntStream;
import org.apache.kafka.common.serialization.Serdes;
import org.apache.kafka.streams.StreamsBuilder;
import org.apache.kafka.streams.TestInputTopic;
import org.apache.kafka.streams.TestOutputTopic;
import org.apache.kafka.streams.TopologyTestDriver;
import org.apache.kafka.streams.kstream.Consumed;
import org.apache.kafka.streams.kstream.Produced;
import org.apache.kafka.streams.state.KeyValueIterator;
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
import sentinelstream.correlator.serde.Contracts;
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
    start(TestKit.props());
  }

  private void start(CorrelatorProperties props) {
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

  /** Alert {@code i} of a long attack: four sources take turns against one host. */
  private static AlertRef attack(int i) {
    return new AlertRef(
        TestKit.id("chain" + i),
        i * 100L,
        "flow",
        "SSH-Patator",
        "198.18.0." + (1 + i % 4),
        "192.168.0.1",
        null,
        0.9);
  }

  /**
   * A long attack: host sessions of 500 alerts, and one session per source that covers 2,000 of the
   * host's alerts and so overlaps four of them. Every session shares alerts with the one before.
   */
  @Test
  void aChainOfOverlappingSessionsStaysBounded() {
    int total = 10_000;
    Set<String> sent = new HashSet<>();
    List<JsonNode> out = new ArrayList<>();
    for (int end = 500; end <= total; end += 500) {
      List<AlertRef> host = IntStream.range(end - 500, end).mapToObj(i -> attack(i)).toList();
      send(TestKit.id("chain-dst" + end), "dst_host", "192.168.0.1", host, "window_closed");
      int source = (end / 500) % 4;
      List<AlertRef> own =
          IntStream.range(Math.max(0, end - 2000), end)
              .filter(i -> i % 4 == source)
              .mapToObj(i -> attack(i))
              .toList();
      send(
          TestKit.id("chain-src" + end),
          "src_ip",
          "198.18.0." + (1 + source),
          own,
          "window_closed");
      host.forEach(a -> sent.add(a.eventId()));
      advance(Duration.ofSeconds(40));
      out.addAll(output.readValuesToList());
    }

    assertThat(out).isNotEmpty();
    for (JsonNode incident : out) {
      assertThat(Contracts.get().validate("incidents.open", incident)).isEmpty();
      assertThat(incident.get("alert_count").asInt()).isLessThanOrEqualTo(2_000);
    }
    Set<String> kept = new HashSet<>();
    KeyValueStore<String, Incident> incidents = driver.getKeyValueStore(MergeProcessor.INCIDENTS);
    try (KeyValueIterator<String, Incident> all = incidents.all()) {
      while (all.hasNext()) {
        Incident incident = all.next().value;
        assertThat(incident.alerts).hasSizeLessThanOrEqualTo(2_000);
        incident.alerts.forEach(a -> kept.add(a.eventId()));
      }
    }
    assertThat(kept).containsExactlyInAnyOrderElementsOf(sent);
    for (JsonNode incident : out) {
      incident.get("alert_ids").forEach(id -> assertThat(kept).contains(id.asString()));
    }
  }

  /** A test that needs other properties replaces the driver built for the defaults. */
  private void restart(CorrelatorProperties props) {
    driver.close();
    start(props);
  }

  @Test
  void aboveTheRetainedAlertCapTheLongestIdleIncidentsGoFirstAndPendingOnesStay() {
    restart(TestKit.propsWithStateLimits(2_000, 12));
    String oldest = TestKit.id("cap-oldest");
    String older = TestKit.id("cap-older");
    String recent = TestKit.id("cap-recent");
    String pending = TestKit.id("cap-pending");
    for (String id : List.of(oldest, older, recent)) {
      send(id, "src_ip", id, alerts(id, 0, 5, "SSH-Patator"), "window_closed");
      advance(Duration.ofSeconds(40));
    }
    // 15 alerts are held and 12 may be: the oldest goes.
    KeyValueStore<String, Incident> incidents = driver.getKeyValueStore(MergeProcessor.INCIDENTS);
    KeyValueStore<String, String> index = driver.getKeyValueStore(MergeProcessor.ALERT_INDEX);
    assertThat(incidents.get(oldest)).isNull();
    assertThat(incidents.get(older)).isNotNull();
    assertThat(incidents.get(recent)).isNotNull();
    assertThat(index.approximateNumEntries()).isEqualTo(10);
    assertThat(count("correlator.evicted.incidents")).isEqualTo(1);

    // A pending incident is spared, however many alerts it holds.
    send(pending, "src_ip", pending, alerts(pending, 0, 30, "SSH-Patator"), "window_closed");
    advance(Duration.ofSeconds(10));
    assertThat(incidents.get(pending)).isNotNull();
    assertThat(incidents.get(older)).isNull();
    assertThat(incidents.get(recent)).isNull();
    assertThat(count("correlator.evicted.incidents")).isEqualTo(3);
  }

  @Test
  void aSharedIndexEntrySurvivesTheOtherIncidentsRemoval() {
    restart(TestKit.propsWithStateLimits(10, 12));
    String first = TestKit.id("shared-first");
    String second = TestKit.id("shared-second");
    List<AlertRef> a = alerts("sh", 0, 9, "SSH-Patator");
    send(first, "src_ip", "198.18.0.1", a, "window_closed");
    advance(Duration.ofSeconds(40));
    // One shared alert and five new ones: 14 would pass the cap of 10, so it stays apart.
    List<AlertRef> b =
        concat(alerts("sh", 8, 9, "SSH-Patator"), alerts("sh2", 0, 5, "SSH-Patator"));
    send(second, "dst_host", "192.168.0.1", b, "window_closed");
    advance(Duration.ofSeconds(40));

    // 14 indexed alerts and 12 may be kept, so the first (idle longer) has been dropped.
    KeyValueStore<String, Incident> incidents = driver.getKeyValueStore(MergeProcessor.INCIDENTS);
    KeyValueStore<String, String> index = driver.getKeyValueStore(MergeProcessor.ALERT_INDEX);
    assertThat(incidents.get(first)).isNull();
    assertThat(incidents.get(second)).isNotNull();
    assertThat(index.get(TestKit.id("sh8"))).isEqualTo(second);
    assertThat(index.get(TestKit.id("sh0"))).isNull();
    assertThat(index.approximateNumEntries()).isEqualTo(6);
  }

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
