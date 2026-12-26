package sentinelstream.correlator.config;

import java.time.Duration;
import org.springframework.boot.context.properties.ConfigurationProperties;
import org.springframework.boot.context.properties.bind.DefaultValue;

/** Tuning for sessions and merging (ADR 0018, ADR 0019). Env vars: CORRELATOR_SESSION_GAP etc. */
@ConfigurationProperties("correlator")
public record CorrelatorProperties(
    @DefaultValue("PT5M") Duration sessionGap,
    @DefaultValue("PT60S") Duration grace,
    @DefaultValue("PT30M") Duration maxDuration,
    @DefaultValue("500") int maxAlerts,
    @DefaultValue("3") int minAlerts,
    @DefaultValue("3") int dstMinSources,
    @DefaultValue("PT30S") Duration idleAfter,
    @DefaultValue("PT10S") Duration punctuateEvery,
    @DefaultValue("PT30S") Duration mergeHold,
    @DefaultValue("PT2H") Duration retention,
    @DefaultValue("PT5S") Duration mergePunctuateEvery,
    // The merge stage's bounds (ADR 0019): an incident this large takes in no further incidents,
    // and above the retained cap the longest-idle incidents are dropped.
    @DefaultValue("2000") int maxIncidentAlerts,
    @DefaultValue("50000") int maxRetainedAlerts) {

  public static CorrelatorProperties defaults() {
    return new CorrelatorProperties(
        Duration.ofMinutes(5),
        Duration.ofSeconds(60),
        Duration.ofMinutes(30),
        500,
        3,
        3,
        Duration.ofSeconds(30),
        Duration.ofSeconds(10),
        Duration.ofSeconds(30),
        Duration.ofHours(2),
        Duration.ofSeconds(5),
        2_000,
        50_000);
  }
}
