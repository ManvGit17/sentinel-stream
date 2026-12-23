package sentinelstream.correlator.attack;

import static org.assertj.core.api.Assertions.assertThat;

import java.time.Duration;
import java.util.List;
import org.junit.jupiter.api.Test;
import sentinelstream.correlator.TestKit;
import sentinelstream.correlator.TestKit.Rig;

class AttackMapTest {
  /** The attack classes of the flow model (classes.json minus BENIGN), plus the autoencoder's. */
  private static final List<String> FLOW_LABELS =
      List.of(
          "FTP-Patator",
          "SSH-Patator",
          "DoS Hulk",
          "DoS GoldenEye",
          "DoS Slowloris",
          "DoS Slowhttptest",
          "DDoS",
          "PortScan",
          "WebAttack",
          "Botnet",
          "anomaly");

  private final AttackMap map = AttackMap.load();

  @Test
  void everyFlowLabelAndBothAnomalyKindsAreMapped() {
    for (String label : FLOW_LABELS) {
      assertThat(map.find("flow", label)).as("flow:" + label).isNotNull();
    }
    assertThat(map.find("log", "anomaly")).isNotNull();
  }

  @Test
  void idsMatchTheContractPatterns() {
    for (var entry : map.entries().entrySet()) {
      entry.getValue().tactics().forEach(t -> assertThat(t).matches("^TA[0-9]{4}$"));
      entry
          .getValue()
          .techniques()
          .forEach(t -> assertThat(t).matches("^T[0-9]{4}(\\.[0-9]{3})?$"));
      assertThat(entry.getValue().why()).as(entry.getKey()).isNotBlank();
    }
  }

  @Test
  void portScanIsDiscoveryNotReconnaissance() {
    assertThat(map.get("flow", "PortScan").tactics()).containsExactly("TA0007");
    assertThat(map.get("flow", "PortScan").techniques()).containsExactly("T1046");
  }

  @Test
  void anomaliesMapToNoTechnique() {
    assertThat(map.get("flow", "anomaly").techniques()).isEmpty();
    assertThat(map.get("log", "anomaly").techniques()).isEmpty();
    assertThat(map.get("log", "anomaly").severity()).isEqualTo("low");
  }

  @Test
  void anUnknownLabelMapsToNothingAndIsCounted() {
    assertThat(map.find("flow", "Heartbleed")).isNull();
    assertThat(map.get("flow", "Heartbleed")).isSameAs(AttackMap.UNMAPPED);

    try (Rig rig = new Rig(TestKit.props())) {
      rig.send(
          Duration.ZERO,
          TestKit.flow(TestKit.id("u1"), Duration.ZERO, "Heartbleed", "198.18.1.1", "192.168.1.1"),
          "198.18.1.1");
      assertThat(rig.count("correlator.unmapped.labels", "label", "Heartbleed")).isEqualTo(1);
    }
  }
}
