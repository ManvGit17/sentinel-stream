package sentinelstream.correlator.ops;

import io.micrometer.core.instrument.Counter;
import io.micrometer.core.instrument.Gauge;
import io.micrometer.core.instrument.MeterRegistry;
import java.util.Map;
import java.util.concurrent.ConcurrentHashMap;
import java.util.concurrent.atomic.AtomicInteger;

/** The correlator's Prometheus metrics (names get a _total suffix for counters). */
public class CorrelatorMetrics {
  private final MeterRegistry registry;
  private final Map<String, AtomicInteger> openSessions = new ConcurrentHashMap<>();

  public CorrelatorMetrics(MeterRegistry registry) {
    this.registry = registry;
  }

  private void count(String name, String... tags) {
    Counter.builder(name).tags(tags).register(registry).increment();
  }

  public void alert(String path) {
    count("correlator.alerts", "path", path);
  }

  public void duplicateAlert(String path) {
    count("correlator.duplicate.alerts", "path", path);
  }

  public void lateAlert(String path) {
    count("correlator.late.alerts", "path", path);
  }

  public void sessionClosed(String path, String reason) {
    count("correlator.sessions.closed", "path", path, "reason", reason);
  }

  public void sessionDropped(String path, String reason) {
    count("correlator.sessions.dropped", "path", path, "reason", reason);
  }

  /** An alert the contract check rejected; it goes to alerts.scored.dlq. */
  public void rejectedAlert(String reason) {
    count("correlator.rejected.alerts", "reason", reason);
  }

  public void candidate() {
    count("correlator.candidates");
  }

  public void merge() {
    count("correlator.merges");
  }

  /** An incident dropped from state because too many alerts were retained. */
  public void evictedIncident() {
    count("correlator.evicted.incidents");
  }

  public void suppressed() {
    count("correlator.suppressed");
  }

  public void incidentEmitted(String emitReason, String severity) {
    count("correlator.incidents.emitted", "emit_reason", emitReason, "severity", severity);
  }

  public void unmappedLabel(String label) {
    count("correlator.unmapped.labels", "label", label);
  }

  public void setOpenSessions(String path, int value) {
    openSessions
        .computeIfAbsent(
            path,
            p -> {
              AtomicInteger holder = new AtomicInteger();
              Gauge.builder("correlator.open.sessions", holder, AtomicInteger::get)
                  .tag("path", p)
                  .register(registry);
              return holder;
            })
        .set(value);
  }
}
