package sentinelstream.correlator.model;

import java.time.Instant;
import tools.jackson.databind.JsonNode;

/** An alerts.scored message. The contract has already been validated when this is built. */
public record Alert(
    String eventId,
    long ts,
    String source,
    String kind,
    String srcIp,
    String dstIp,
    String host,
    double score,
    String label) {

  public Alert {
    if (eventId == null || eventId.isBlank()) {
      throw new IllegalArgumentException("alert without event_id");
    }
    if (label == null || label.isBlank()) {
      throw new IllegalArgumentException("alert without label");
    }
    if (!"flow".equals(kind) && !"log".equals(kind)) {
      throw new IllegalArgumentException("unknown alert kind: " + kind);
    }
    if (srcIp == null && host == null) {
      throw new IllegalArgumentException("alert needs src_ip or host");
    }
  }

  public static Alert fromJson(JsonNode node) {
    return new Alert(
        text(node, "event_id"),
        Instant.parse(text(node, "ts")).toEpochMilli(),
        text(node, "source"),
        text(node, "kind"),
        text(node, "src_ip"),
        text(node, "dst_ip"),
        text(node, "host"),
        node.path("score").asDouble(),
        text(node, "label"));
  }

  private static String text(JsonNode node, String field) {
    JsonNode value = node.get(field);
    return value == null || value.isNull() ? null : value.asString();
  }

  /**
   * The destination-side key: the target IP for flows, the host for logs. A log alert describes
   * something that happened to that host, so it only joins the destination path.
   */
  public String dstKey() {
    return "log".equals(kind) ? host : dstIp;
  }

  /** The source-side key: the source IP. Log alerts have none. */
  public String srcKey() {
    return srcIp;
  }
}
