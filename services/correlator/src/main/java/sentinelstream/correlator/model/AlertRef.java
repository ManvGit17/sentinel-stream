package sentinelstream.correlator.model;

/** What a session keeps per alert: enough to count labels, merge by shared alerts and rank. */
public record AlertRef(
    String eventId,
    long ts,
    String kind,
    String label,
    String srcIp,
    String dstIp,
    String host,
    double score) {

  public static AlertRef of(Alert alert) {
    return new AlertRef(
        alert.eventId(),
        alert.ts(),
        alert.kind(),
        alert.label(),
        alert.srcIp(),
        alert.dstIp(),
        alert.host(),
        alert.score());
  }
}
