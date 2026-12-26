package sentinelstream.correlator;

import static org.assertj.core.api.Assertions.assertThat;

import io.micrometer.core.instrument.simple.SimpleMeterRegistry;
import java.nio.file.Path;
import java.time.Duration;
import java.time.Instant;
import java.util.ArrayList;
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Properties;
import java.util.Set;
import org.apache.kafka.clients.admin.AdminClient;
import org.apache.kafka.clients.admin.NewTopic;
import org.apache.kafka.clients.consumer.ConsumerConfig;
import org.apache.kafka.clients.consumer.ConsumerRecord;
import org.apache.kafka.clients.consumer.KafkaConsumer;
import org.apache.kafka.clients.producer.KafkaProducer;
import org.apache.kafka.clients.producer.ProducerConfig;
import org.apache.kafka.clients.producer.ProducerRecord;
import org.apache.kafka.common.header.Header;
import org.apache.kafka.common.serialization.StringDeserializer;
import org.apache.kafka.common.serialization.StringSerializer;
import org.apache.kafka.streams.KafkaStreams;
import org.apache.kafka.streams.StreamsConfig;
import org.junit.jupiter.api.Tag;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.testcontainers.junit.jupiter.Container;
import org.testcontainers.junit.jupiter.Testcontainers;
import org.testcontainers.kafka.KafkaContainer;
import sentinelstream.correlator.attack.AttackMap;
import sentinelstream.correlator.config.CorrelatorProperties;
import sentinelstream.correlator.ops.CorrelatorMetrics;
import sentinelstream.correlator.serde.Json;
import sentinelstream.correlator.topology.CorrelatorTopology;
import tools.jackson.databind.JsonNode;

/**
 * A real broker and a real KafkaStreams client with exactly-once v2. The instance is stopped half
 * way through the scenario and a new one with the same application.id takes over: the open session
 * must come back from its changelog topic, and the poison record must reach the dead-letter topic.
 */
@Tag("integration")
@Testcontainers
class CorrelatorIntegrationTest {
  @Container static final KafkaContainer KAFKA = new KafkaContainer("apache/kafka:4.4.0");

  private static final String A = "198.18.200.7";
  private static final String H1 = "192.168.50.10";

  private static CorrelatorProperties fastProps() {
    return new CorrelatorProperties(
        Duration.ofSeconds(25), // the gap has to outlast the restart
        Duration.ofSeconds(5),
        Duration.ofMinutes(30),
        500,
        3,
        3,
        Duration.ofSeconds(2),
        Duration.ofSeconds(1),
        Duration.ofSeconds(3),
        Duration.ofHours(2),
        Duration.ofSeconds(1),
        2_000,
        50_000);
  }

  private KafkaStreams start(Path stateDir) {
    Properties p = new Properties();
    p.put(StreamsConfig.APPLICATION_ID_CONFIG, "correlator");
    p.put(StreamsConfig.BOOTSTRAP_SERVERS_CONFIG, KAFKA.getBootstrapServers());
    p.put(StreamsConfig.PROCESSING_GUARANTEE_CONFIG, StreamsConfig.EXACTLY_ONCE_V2);
    p.put(StreamsConfig.REPLICATION_FACTOR_CONFIG, 1);
    p.put(StreamsConfig.NUM_STREAM_THREADS_CONFIG, 1);
    p.put(StreamsConfig.STATE_DIR_CONFIG, stateDir.toString());
    p.put(StreamsConfig.TOPOLOGY_OPTIMIZATION_CONFIG, StreamsConfig.OPTIMIZE);
    p.put(StreamsConfig.consumerPrefix(ConsumerConfig.SESSION_TIMEOUT_MS_CONFIG), 10_000);
    p.put(StreamsConfig.consumerPrefix(ConsumerConfig.HEARTBEAT_INTERVAL_MS_CONFIG), 3_000);
    p.put(StreamsConfig.ERRORS_DEAD_LETTER_QUEUE_TOPIC_NAME_CONFIG, "alerts.scored.dlq");
    p.put(
        StreamsConfig.DESERIALIZATION_EXCEPTION_HANDLER_CLASS_CONFIG,
        org.apache.kafka.streams.errors.LogAndContinueExceptionHandler.class);
    var topology =
        CorrelatorTopology.build(
            fastProps(),
            AttackMap.load(),
            new CorrelatorMetrics(new SimpleMeterRegistry()),
            System::currentTimeMillis,
            p);
    KafkaStreams streams = new KafkaStreams(topology, p);
    streams.start();
    return streams;
  }

  private static void awaitRunning(KafkaStreams streams) throws InterruptedException {
    long deadline = System.currentTimeMillis() + 60_000;
    while (streams.state() != KafkaStreams.State.RUNNING) {
      assertThat(System.currentTimeMillis())
          .as("streams did not reach RUNNING")
          .isLessThan(deadline);
      Thread.sleep(200);
    }
  }

  private static void send(KafkaProducer<String, String> producer, String key, String json)
      throws Exception {
    producer.send(new ProducerRecord<>("alerts.scored", key, json)).get();
  }

  private KafkaConsumer<String, String> consumer(String topic, String group) {
    Properties c = new Properties();
    c.put(ConsumerConfig.BOOTSTRAP_SERVERS_CONFIG, KAFKA.getBootstrapServers());
    c.put(ConsumerConfig.GROUP_ID_CONFIG, group);
    c.put(ConsumerConfig.AUTO_OFFSET_RESET_CONFIG, "earliest");
    c.put(ConsumerConfig.ISOLATION_LEVEL_CONFIG, "read_committed");
    c.put(ConsumerConfig.KEY_DESERIALIZER_CLASS_CONFIG, StringDeserializer.class);
    c.put(ConsumerConfig.VALUE_DESERIALIZER_CLASS_CONFIG, StringDeserializer.class);
    KafkaConsumer<String, String> consumer = new KafkaConsumer<>(c);
    consumer.subscribe(List.of(topic));
    return consumer;
  }

  @Test
  void anOpenSessionSurvivesARestartAndAPoisonRecordIsDeadLettered(@TempDir Path tmp)
      throws Exception {
    try (AdminClient admin =
        AdminClient.create(Map.of("bootstrap.servers", KAFKA.getBootstrapServers()))) {
      admin
          .createTopics(
              List.of(
                  new NewTopic("alerts.scored", 6, (short) 1),
                  new NewTopic("incidents.open", 3, (short) 1),
                  new NewTopic("alerts.scored.dlq", 1, (short) 1),
                  new NewTopic("incidents.open.dlq", 1, (short) 1)))
          .all()
          .get();
    }

    Properties pp = new Properties();
    pp.put(ProducerConfig.BOOTSTRAP_SERVERS_CONFIG, KAFKA.getBootstrapServers());
    pp.put(ProducerConfig.KEY_SERIALIZER_CLASS_CONFIG, StringSerializer.class);
    pp.put(ProducerConfig.VALUE_SERIALIZER_CLASS_CONFIG, StringSerializer.class);
    Set<String> ids = new HashSet<>();

    KafkaStreams first = start(tmp.resolve("one"));
    try (KafkaProducer<String, String> producer = new KafkaProducer<>(pp)) {
      awaitRunning(first);
      // Poison first: a contract violation (score above 1).
      send(
          producer,
          A,
          TestKit.alertAt(TestKit.id("poison"), Instant.now(), "flow", "PortScan", A, H1, null)
              .replace("0.9", "2.0"));
      for (int i = 0; i < 12; i++) {
        String id = TestKit.id("it-scan-" + i);
        ids.add(id);
        send(producer, A, TestKit.alertAt(id, Instant.now(), "flow", "PortScan", A, H1, null));
        Thread.sleep(100);
      }
      Thread.sleep(2_500); // let the transaction commit and the session reach its changelog
      first.close(Duration.ofSeconds(30));

      KafkaStreams second = start(tmp.resolve("two"));
      try {
        awaitRunning(second);
        for (int i = 0; i < 8; i++) {
          String id = TestKit.id("it-ssh-" + i);
          ids.add(id);
          send(producer, A, TestKit.alertAt(id, Instant.now(), "flow", "SSH-Patator", A, H1, null));
          Thread.sleep(100);
        }

        // Read committed incidents until the session has closed (25 s gap + 5 s grace + hold).
        List<JsonNode> incidents = new ArrayList<>();
        try (KafkaConsumer<String, String> reader = consumer("incidents.open", "it-reader")) {
          long deadline = System.currentTimeMillis() + 120_000;
          while (System.currentTimeMillis() < deadline) {
            for (ConsumerRecord<String, String> r : reader.poll(Duration.ofMillis(500))) {
              incidents.add(Json.MAPPER.readTree(r.value()));
            }
            if (incidents.stream()
                .anyMatch(n -> n.get("emit_reason").asString().equals("window_closed"))) {
              break;
            }
          }
        }
        assertThat(incidents).isNotEmpty();
        assertThat(incidents.stream().map(n -> n.get("incident_id").asString()).distinct())
            .as("one incident across the restart")
            .hasSize(1);
        JsonNode last = incidents.getLast();
        assertThat(last.get("emit_reason").asString()).isEqualTo("window_closed");
        assertThat(last.get("alert_count").asInt()).isEqualTo(20);
        Set<String> got = new HashSet<>();
        last.get("alert_ids").forEach(n -> got.add(n.asString()));
        assertThat(got).isEqualTo(ids);
        assertThat(last.get("counts_by_label").get("PortScan").asInt()).isEqualTo(12);
        assertThat(last.get("counts_by_label").get("SSH-Patator").asInt()).isEqualTo(8);

        // The poison record reached the dead-letter topic with the KIP-1034 headers.
        try (KafkaConsumer<String, String> dlq = consumer("alerts.scored.dlq", "it-dlq")) {
          List<ConsumerRecord<String, String>> records = new ArrayList<>();
          long deadline = System.currentTimeMillis() + 30_000;
          while (records.isEmpty() && System.currentTimeMillis() < deadline) {
            dlq.poll(Duration.ofMillis(500)).forEach(records::add);
          }
          assertThat(records).isNotEmpty();
          List<String> names = new ArrayList<>();
          for (Header h : records.getFirst().headers()) {
            names.add(h.key());
          }
          System.out.println("DLQ_HEADERS=" + names);
          assertThat(names).anyMatch(n -> n.startsWith("__streams.errors."));
        }
      } finally {
        second.close(Duration.ofSeconds(30));
      }
    }
  }
}
