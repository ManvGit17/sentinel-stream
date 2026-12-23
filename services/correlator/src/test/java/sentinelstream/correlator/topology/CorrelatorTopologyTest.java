package sentinelstream.correlator.topology;

import static org.assertj.core.api.Assertions.assertThat;

import java.time.Duration;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import org.junit.jupiter.api.Test;
import sentinelstream.correlator.TestKit;
import sentinelstream.correlator.TestKit.Rig;
import tools.jackson.databind.JsonNode;

class CorrelatorTopologyTest {
  private static final String A = "198.18.7.7";
  private static final String H1 = "192.168.50.10";

  /** PortScan then SSH brute force from one source against one host. */
  private static List<String> scenarioOne(Rig rig) {
    java.util.ArrayList<String> ids = new java.util.ArrayList<>();
    for (int i = 0; i < 40; i++) {
      String id = TestKit.id("s1-scan-" + i);
      ids.add(id);
      rig.send(
          Duration.ofMillis(i * 1_500L),
          TestKit.flow(id, Duration.ofMillis(i * 1_500L), "PortScan", A, H1),
          A);
    }
    for (int i = 0; i < 30; i++) {
      Duration at = Duration.ofSeconds(150).plusMillis(i * 2_000L);
      String id = TestKit.id("s1-ssh-" + i);
      ids.add(id);
      rig.send(at, TestKit.flow(id, at, "SSH-Patator", A, H1), A);
    }
    return ids;
  }

  @Test
  void scanThenBruteForceIsOneIncidentWithBothAlertTypes() {
    try (Rig rig = new Rig(TestKit.props())) {
      List<String> ids = scenarioOne(rig);
      rig.advanceTo(Duration.ofMinutes(12));

      List<JsonNode> out = rig.drainIncidents();
      assertThat(out.stream().map(n -> n.get("incident_id").asString()).distinct()).hasSize(1);
      assertThat(out).hasSize(2);

      JsonNode early = out.get(0);
      assertThat(early.get("emit_reason").asString()).isEqualTo("severity_threshold");
      assertThat(early.get("revision").asInt()).isEqualTo(1);

      JsonNode last = out.get(1);
      assertThat(last.get("emit_reason").asString()).isEqualTo("window_closed");
      assertThat(last.get("revision").asInt()).isEqualTo(2);
      assertThat(last.get("correlation_key").get("type").asString()).isEqualTo("src_ip");
      assertThat(last.get("correlation_key").get("value").asString()).isEqualTo(A);
      assertThat(last.get("alert_count").asInt()).isEqualTo(70);
      assertThat(last.get("counts_by_label").get("PortScan").asInt()).isEqualTo(40);
      assertThat(last.get("counts_by_label").get("SSH-Patator").asInt()).isEqualTo(30);
      assertThat(last.get("severity").asString()).isEqualTo("high");
      assertThat(strings(last.get("tactics"))).containsExactlyInAnyOrder("TA0006", "TA0007");
      assertThat(strings(last.get("techniques"))).containsExactlyInAnyOrder("T1046", "T1110.001");
      assertThat(strings(last.get("alert_ids"))).containsExactlyInAnyOrderElementsOf(ids);
    }
  }

  @Test
  void duplicateAlertsDoNotChangeTheIncident() {
    try (Rig rig = new Rig(TestKit.props())) {
      List<String> ids = scenarioOne(rig);
      for (int i = 0; i < 5; i++) {
        Duration at = Duration.ofSeconds(215);
        rig.send(at, TestKit.flow(ids.get(i), Duration.ofMillis(i * 1_500L), "PortScan", A, H1), A);
      }
      rig.advanceTo(Duration.ofMinutes(12));
      JsonNode last = rig.drainIncidents().getLast();
      assertThat(last.get("alert_count").asInt()).isEqualTo(70);
      assertThat(rig.count("correlator.duplicate.alerts", "path", "src_ip")).isEqualTo(5);
    }
  }

  @Test
  void sixSourcesAgainstOneHostAreOneDestinationIncident() {
    try (Rig rig = new Rig(TestKit.props())) {
      String h2 = "192.168.50.20";
      Set<String> ids = new HashSet<>();
      for (int round = 0; round < 4; round++) {
        for (int b = 1; b <= 6; b++) {
          Duration at = Duration.ofSeconds(round * 40L + b * 2L);
          String id = TestKit.id("s2-" + round + "-" + b);
          ids.add(id);
          String src = "198.18.9." + b;
          rig.send(at, TestKit.flow(id, at, "SSH-Patator", src, h2), src);
        }
      }
      rig.advanceTo(Duration.ofMinutes(12));

      List<JsonNode> out = rig.drainIncidents();
      assertThat(out.stream().map(n -> n.get("incident_id").asString()).distinct()).hasSize(1);
      JsonNode last = out.getLast();
      assertThat(last.get("correlation_key").get("type").asString()).isEqualTo("dst_host");
      assertThat(last.get("correlation_key").get("value").asString()).isEqualTo(h2);
      assertThat(last.get("alert_count").asInt()).isEqualTo(24);
      assertThat(strings(last.get("alert_ids"))).containsExactlyInAnyOrderElementsOf(ids);
      assertThat(last.get("merged_from")).hasSize(6);
    }
  }

  @Test
  void aPoisonRecordIsSkippedAndProcessingContinues() {
    try (Rig rig = new Rig(TestKit.props())) {
      String bad =
          TestKit.flow(TestKit.id("bad"), Duration.ZERO, "PortScan", A, H1).replace("0.9", "2.0");
      rig.send(Duration.ZERO, bad, A);
      rig.send(Duration.ofSeconds(1), "{not json", A);
      // TopologyTestDriver 4.4.0 logs and skips the record but does not surface KIP-1034
      // dead-letter
      // records; the dead-letter record itself is checked against a real broker in the integration
      // test.

      for (int i = 0; i < 4; i++) {
        Duration at = Duration.ofSeconds(2 + i);
        rig.send(at, TestKit.flow(TestKit.id("ok-" + i), at, "SSH-Patator", A, H1), A);
      }
      rig.advanceTo(Duration.ofMinutes(10));
      assertThat(rig.drainIncidents()).isNotEmpty();
      assertThat(rig.count("correlator.rejected.alerts", "reason", "contract")).isEqualTo(1);
      assertThat(rig.count("correlator.rejected.alerts", "reason", "not_json")).isEqualTo(1);
    }
  }

  private static List<String> strings(JsonNode array) {
    return array.valueStream().map(JsonNode::asString).toList();
  }
}
