package sentinelstream.correlator.topology;

import static org.assertj.core.api.Assertions.assertThat;

import java.time.Duration;
import java.util.List;
import org.junit.jupiter.api.Test;
import sentinelstream.correlator.TestKit;
import sentinelstream.correlator.TestKit.Rig;
import tools.jackson.databind.JsonNode;

/** Sessions through the whole topology, with the wall clock and event time driven by hand. */
class SessionProcessorTest {
  private static final String SRC = "198.18.1.1";
  private static final String HOST = "192.168.1.1";

  private static void ssh(Rig rig, String seed, long wallSeconds, long tsSeconds, String src) {
    String id = TestKit.id(seed);
    rig.send(
        Duration.ofSeconds(wallSeconds),
        TestKit.flow(id, Duration.ofSeconds(tsSeconds), "SSH-Patator", src, HOST),
        src);
  }

  private static String reasons(List<JsonNode> out) {
    return out.stream().map(n -> n.get("emit_reason").asString()).toList().toString();
  }

  @Test
  void aQuietSessionClosesAfterTheGapAndTheGrace() {
    try (Rig rig = new Rig(TestKit.props())) {
      for (int i = 0; i < 3; i++) {
        ssh(rig, "gap" + i, i, i, SRC);
      }
      rig.advanceTo(Duration.ofSeconds(300));
      assertThat(rig.drainIncidents()).isEmpty();
      rig.advanceTo(Duration.ofSeconds(500));
      List<JsonNode> out = rig.drainIncidents();
      assertThat(out).hasSize(1);
      assertThat(out.getFirst().get("emit_reason").asString()).isEqualTo("window_closed");
      assertThat(out.getFirst().get("alert_count").asInt()).isEqualTo(3);
    }
  }

  @Test
  void anAlertInsideTheGraceStillJoinsButAMuchLaterOneIsDropped() {
    try (Rig rig = new Rig(TestKit.props())) {
      for (int i = 0; i < 3; i++) {
        ssh(rig, "g" + i, i, i, SRC);
      }
      // 330 s later the gap has run out but the 60 s grace has not: a late alert with an old
      // event time still joins the open session.
      ssh(rig, "late-in-grace", 330, 100, SRC);
      rig.advanceTo(Duration.ofSeconds(800));
      assertThat(rig.drainIncidents().getFirst().get("alert_count").asInt()).isEqualTo(4);

      // The session is closed. Another source moves stream time far ahead, then an old alert for
      // the closed session arrives: it is too late and is dropped.
      ssh(rig, "other", 900, 900, "198.18.2.2");
      ssh(rig, "too-late", 901, 50, SRC);
      assertThat(rig.count("correlator.late.alerts", "path", "src_ip")).isEqualTo(1);
    }
  }

  @Test
  void aSessionOlderThanTheMaximumDurationIsSplit() {
    try (Rig rig = new Rig(TestKit.props())) {
      for (int i = 0; i < 96; i++) {
        ssh(rig, "long" + i, i * 20L, i * 20L, SRC); // every 20 s: the input never goes idle
      }
      rig.advanceTo(Duration.ofSeconds(96 * 20 + 500));
      List<JsonNode> out = rig.drainIncidents();
      assertThat(reasons(out)).contains("max_duration");
      JsonNode first =
          out.stream()
              .filter(n -> n.get("emit_reason").asString().equals("max_duration"))
              .findFirst()
              .orElseThrow();
      assertThat(first.get("alert_count").asInt()).isEqualTo(91); // 0..1800 s inclusive, every 20 s
      assertThat(out.stream().map(n -> n.get("incident_id").asString()).distinct()).hasSize(2);
    }
  }

  @Test
  void aSessionIsClosedWhenItHoldsTheMaximumNumberOfAlerts() {
    try (Rig rig = new Rig(TestKit.propsWithMaxAlerts(10))) {
      for (int i = 0; i < 10; i++) {
        ssh(rig, "cap" + i, i, i, SRC);
      }
      ssh(rig, "cap-next", 11, 11, SRC);
      rig.advanceTo(Duration.ofSeconds(60));
      List<JsonNode> out = rig.drainIncidents();
      assertThat(out).hasSize(1);
      assertThat(out.getFirst().get("emit_reason").asString()).isEqualTo("max_alerts");
      assertThat(out.getFirst().get("alert_count").asInt()).isEqualTo(10);
      assertThat(rig.count("correlator.sessions.closed", "path", "src_ip", "reason", "max_alerts"))
          .isEqualTo(1);
    }
  }

  @Test
  void outOfOrderAlertsExtendTheStartOfTheSession() {
    try (Rig rig = new Rig(TestKit.props())) {
      ssh(rig, "o1", 1, 100, SRC);
      ssh(rig, "o2", 2, 90, SRC);
      ssh(rig, "o3", 3, 95, SRC);
      rig.advanceTo(Duration.ofSeconds(600));
      JsonNode incident = rig.drainIncidents().getFirst();
      assertThat(incident.get("first_seen").asString()).isEqualTo("2026-12-21T10:01:30.000Z");
      assertThat(incident.get("last_seen").asString()).isEqualTo("2026-12-21T10:01:40.000Z");
    }
  }

  @Test
  void sessionsFollowStreamTimeWhileAlertsFlowAndTheWallClockOnceIdle() {
    try (Rig rig = new Rig(TestKit.props())) {
      // A backlog: wall time is an hour ahead of the alerts' event time.
      rig.advanceTo(Duration.ofHours(1));
      long wall = 3600;
      for (int i = 0; i < 12; i++) {
        ssh(rig, "backlog" + i, wall + i * 5L, i * 5L, SRC);
      }
      rig.advanceTo(Duration.ofSeconds(wall + 60));
      assertThat(rig.drainIncidents()).as("no premature close during a backlog").isEmpty();

      // The input goes quiet: after idle-after the wall clock takes over and closes the session.
      rig.advanceTo(Duration.ofSeconds(wall + 60 + 30 + 10 + 40));
      assertThat(reasons(rig.drainIncidents())).isEqualTo("[window_closed]");
    }
  }

  @Test
  void aWeakSessionIsDroppedAndAStrongOneIsKept() {
    try (Rig rig = new Rig(TestKit.props())) {
      // Two low-severity alerts: below the threshold.
      for (int i = 0; i < 2; i++) {
        rig.send(
            Duration.ofSeconds(i),
            TestKit.flow(TestKit.id("w" + i), Duration.ofSeconds(i), "PortScan", SRC, HOST),
            SRC);
      }
      // One medium-severity alert is enough.
      ssh(rig, "strong", 3, 3, "198.18.3.3");
      rig.advanceTo(Duration.ofSeconds(600));
      List<JsonNode> out = rig.drainIncidents();
      assertThat(out).hasSize(1);
      assertThat(out.getFirst().get("correlation_key").get("value").asString())
          .isEqualTo("198.18.3.3");
      assertThat(
              rig.count(
                  "correlator.sessions.dropped", "path", "src_ip", "reason", "below_threshold"))
          .isEqualTo(1);
    }
  }

  @Test
  void aHostNeedsEnoughDistinctSources() {
    try (Rig rig = new Rig(TestKit.props())) {
      // Four low alerts from two sources to one host: the host session is dropped.
      for (int i = 0; i < 4; i++) {
        String src = "198.18.4." + (i % 2);
        rig.send(
            Duration.ofSeconds(i),
            TestKit.flow(TestKit.id("two" + i), Duration.ofSeconds(i), "PortScan", src, HOST),
            src);
      }
      rig.advanceTo(Duration.ofSeconds(600));
      assertThat(rig.drainIncidents()).isEmpty();
      assertThat(
              rig.count(
                  "correlator.sessions.dropped", "path", "dst_host", "reason", "single_source"))
          .isEqualTo(1);

      // Three sources reach the threshold.
      String host2 = "192.168.1.2";
      for (int i = 0; i < 6; i++) {
        String src = "198.18.5." + (i % 3);
        Duration at = Duration.ofSeconds(700 + i);
        rig.send(at, TestKit.flow(TestKit.id("three" + i), at, "PortScan", src, host2), src);
      }
      rig.advanceTo(Duration.ofSeconds(1500));
      List<JsonNode> out = rig.drainIncidents();
      assertThat(out).hasSize(1);
      assertThat(out.getFirst().get("correlation_key").get("type").asString())
          .isEqualTo("dst_host");
    }
  }

  @Test
  void logAlertsCorrelateByHostWithoutAnySource() {
    try (Rig rig = new Rig(TestKit.props())) {
      for (int i = 0; i < 3; i++) {
        Duration at = Duration.ofSeconds(i);
        rig.send(
            at,
            TestKit.alert(TestKit.id("log" + i), at, "log", "anomaly", null, null, "R02-M1-N0"),
            "R02-M1-N0");
      }
      rig.advanceTo(Duration.ofSeconds(600));
      List<JsonNode> out = rig.drainIncidents();
      assertThat(out).hasSize(1);
      assertThat(out.getFirst().get("correlation_key").get("type").asString())
          .isEqualTo("dst_host");
      assertThat(out.getFirst().get("correlation_key").get("value").asString())
          .isEqualTo("R02-M1-N0");
      assertThat(out.getFirst().get("severity").asString()).isEqualTo("low");
      assertThat(out.getFirst().get("techniques")).isEmpty();
    }
  }
}
