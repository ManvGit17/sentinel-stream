package sentinelstream.correlator.topology;

import static org.assertj.core.api.Assertions.assertThat;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.List;
import org.junit.jupiter.api.Test;
import sentinelstream.correlator.TestKit;
import sentinelstream.correlator.TestKit.Rig;
import sentinelstream.correlator.serde.Contracts;
import sentinelstream.correlator.serde.Json;
import tools.jackson.databind.JsonNode;

/** Every incident the topology emits validates against incidents.open 1.1. */
class IncidentContractTest {
  private static final Path EXAMPLES = Path.of("../../contracts/examples/incidents.open");

  @Test
  void theContractExamplesBehaveAsLabelled() throws IOException {
    JsonNode valid =
        Json.MAPPER.readTree(
            Files.readAllBytes(EXAMPLES.resolve("valid-scan-then-bruteforce.json")));
    JsonNode invalid =
        Json.MAPPER.readTree(Files.readAllBytes(EXAMPLES.resolve("invalid-revision-zero.json")));
    assertThat(Contracts.get().validate("incidents.open", valid)).isEmpty();
    assertThat(Contracts.get().validate("incidents.open", invalid)).isNotEmpty();
  }

  @Test
  void everyEmittedIncidentIsContractValid() {
    try (Rig rig = new Rig(TestKit.props())) {
      for (int i = 0; i < 6; i++) {
        Duration at = Duration.ofSeconds(i * 10L);
        rig.send(
            at,
            TestKit.flow(TestKit.id("p" + i), at, "PortScan", "198.18.0.7", "192.168.0.7"),
            "198.18.0.7");
      }
      for (int i = 0; i < 6; i++) {
        Duration at = Duration.ofSeconds(100 + i * 10L);
        rig.send(
            at,
            TestKit.flow(TestKit.id("q" + i), at, "SSH-Patator", "198.18.0.7", "192.168.0.7"),
            "198.18.0.7");
      }
      for (int i = 0; i < 3; i++) {
        Duration at = Duration.ofSeconds(i);
        rig.send(
            at,
            TestKit.alert(TestKit.id("l" + i), at, "log", "anomaly", null, null, "R02-M1-N0"),
            "R02-M1-N0");
      }
      rig.advanceTo(Duration.ofMinutes(12));
      List<JsonNode> out = rig.drainIncidents();
      assertThat(out).hasSizeGreaterThanOrEqualTo(3);
      for (JsonNode incident : out) {
        assertThat(Contracts.get().validate("incidents.open", incident))
            .as(incident.toString())
            .isEmpty();
        assertThat(incident.get("schema_version").asString()).isEqualTo("1.1");
        assertThat(incident.get("source").asString()).isEqualTo("correlator");
      }
    }
  }
}
