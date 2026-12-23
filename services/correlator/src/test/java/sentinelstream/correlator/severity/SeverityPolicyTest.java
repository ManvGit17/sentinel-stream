package sentinelstream.correlator.severity;

import static org.assertj.core.api.Assertions.assertThat;

import java.util.ArrayList;
import java.util.List;
import org.junit.jupiter.api.Test;
import sentinelstream.correlator.attack.AttackMap;
import sentinelstream.correlator.model.AlertRef;

class SeverityPolicyTest {
  private final SeverityPolicy policy = new SeverityPolicy(AttackMap.load(), l -> {});

  private static List<AlertRef> alerts(String label, int n) {
    List<AlertRef> out = new ArrayList<>();
    for (int i = 0; i < n; i++) {
      out.add(new AlertRef(label + i, i, "flow", label, "198.18.0.1", "192.168.0.1", null, 0.9));
    }
    return out;
  }

  @Test
  void startsFromTheHighestBaseSeverity() {
    assertThat(policy.assess(alerts("PortScan", 1)).severity()).isEqualTo("low");
    assertThat(policy.assess(alerts("SSH-Patator", 1)).severity()).isEqualTo("medium");
    assertThat(policy.assess(alerts("DDoS", 1)).severity()).isEqualTo("high");
  }

  @Test
  void twoTacticsRaiseItOneLevel() {
    List<AlertRef> mixed = new ArrayList<>(alerts("PortScan", 2));
    mixed.addAll(alerts("SSH-Patator", 2));
    var assessment = policy.assess(mixed);
    assertThat(assessment.severity()).isEqualTo("high"); // the scenario example
    assertThat(assessment.tactics()).containsExactly("TA0006", "TA0007");
    assertThat(assessment.techniques()).containsExactly("T1046", "T1110.001");
  }

  @Test
  void aHundredAlertsRaiseItOneLevel() {
    assertThat(policy.assess(alerts("SSH-Patator", 99)).severity()).isEqualTo("medium");
    assertThat(policy.assess(alerts("SSH-Patator", 100)).severity()).isEqualTo("high");
  }

  @Test
  void itNeverExceedsCritical() {
    List<AlertRef> all = new ArrayList<>(alerts("DDoS", 100));
    all.addAll(alerts("WebAttack", 50));
    all.addAll(alerts("Botnet", 50));
    assertThat(policy.assess(all).severity()).isEqualTo("critical");
    List<AlertRef> more = new ArrayList<>(all);
    more.addAll(alerts("SSH-Patator", 50));
    assertThat(policy.assess(more).severity()).isEqualTo("critical");
  }

  @Test
  void anomaliesStayLow() {
    List<AlertRef> mixed = new ArrayList<>(alerts("anomaly", 3));
    assertThat(policy.assess(mixed).severity()).isEqualTo("low");
    assertThat(policy.assess(mixed).tactics()).isEmpty();
  }
}
