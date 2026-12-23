package sentinelstream.correlator.ops;

import ch.qos.logback.classic.spi.ILoggingEvent;
import ch.qos.logback.classic.spi.IThrowableProxy;
import java.time.Instant;
import java.time.ZoneOffset;
import java.time.format.DateTimeFormatter;
import java.util.Map;
import org.springframework.boot.logging.structured.StructuredLogFormatter;
import sentinelstream.correlator.serde.Json;
import tools.jackson.databind.node.ObjectNode;

/**
 * One JSON object per log line: ts, level, service, msg, plus incident_id when it is in the MDC and
 * the exception class when there is one.
 */
public class JsonLineFormatter implements StructuredLogFormatter<ILoggingEvent> {
  private static final DateTimeFormatter TS =
      DateTimeFormatter.ofPattern("yyyy-MM-dd'T'HH:mm:ss.SSS'Z'").withZone(ZoneOffset.UTC);

  @Override
  public String format(ILoggingEvent event) {
    ObjectNode line = Json.MAPPER.createObjectNode();
    line.put("ts", TS.format(Instant.ofEpochMilli(event.getTimeStamp())));
    line.put("level", event.getLevel().toString());
    line.put("service", "correlator");
    line.put("msg", event.getFormattedMessage());
    Map<String, String> mdc = event.getMDCPropertyMap();
    String incident = mdc == null ? null : mdc.get("incident_id");
    if (incident != null) {
      line.put("incident_id", incident);
    }
    IThrowableProxy error = event.getThrowableProxy();
    if (error != null) {
      line.put("error", error.getClassName() + ": " + error.getMessage());
    }
    return Json.MAPPER.writeValueAsString(line) + "\n";
  }
}
