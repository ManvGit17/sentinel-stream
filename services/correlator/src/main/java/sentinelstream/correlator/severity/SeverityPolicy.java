package sentinelstream.correlator.severity;

import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.function.Consumer;
import sentinelstream.correlator.attack.AttackMap;
import sentinelstream.correlator.model.AlertRef;

/** Severity of a group of alerts: a pure function of the alerts and the ATT&CK map. */
public final class SeverityPolicy {
  public static final List<String> LEVELS = List.of("low", "medium", "high", "critical");

  private final AttackMap map;
  private final Consumer<String> onUnmapped;

  public SeverityPolicy(AttackMap map, Consumer<String> onUnmapped) {
    this.map = map;
    this.onUnmapped = onUnmapped;
  }

  /** What the alerts add up to. */
  public record Assessment(String severity, List<String> tactics, List<String> techniques) {}

  public static int rank(String severity) {
    return severity == null ? -1 : LEVELS.indexOf(severity);
  }

  public Assessment assess(List<AlertRef> alerts) {
    int level = 0;
    Set<String> tactics = new HashSet<>();
    Set<String> techniques = new HashSet<>();
    for (AlertRef a : alerts) {
      AttackMap.Entry e = map.find(a.kind(), a.label());
      if (e == null) {
        onUnmapped.accept(a.label());
        e = AttackMap.UNMAPPED;
      }
      level = Math.max(level, rank(e.severity()));
      tactics.addAll(e.tactics());
      techniques.addAll(e.techniques());
    }
    if (tactics.size() >= 2) {
      level++;
    }
    if (alerts.size() >= 100) {
      level++;
    }
    level = Math.min(level, LEVELS.size() - 1);
    return new Assessment(
        LEVELS.get(level),
        tactics.stream().sorted().toList(),
        techniques.stream().sorted().toList());
  }
}
