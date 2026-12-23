package sentinelstream.correlator.serde;

import com.networknt.schema.Error;
import com.networknt.schema.Schema;
import com.networknt.schema.SchemaLocation;
import com.networknt.schema.SchemaRegistry;
import com.networknt.schema.SpecificationVersion;
import java.io.IOException;
import java.io.InputStream;
import java.nio.charset.StandardCharsets;
import java.util.HashMap;
import java.util.List;
import java.util.Map;
import tools.jackson.databind.JsonNode;

/**
 * The repository's JSON Schema contracts, read from the classpath (they are copied into the jar at
 * build time from contracts/), addressable by their urn:sentinelstream:contracts:* ids.
 */
public final class Contracts {
  private static final List<String> NAMES =
      List.of(
          "common",
          "envelope",
          "raw.flows",
          "raw.logs",
          "alerts.scored",
          "incidents.open",
          "actions.requested");
  private static final String URN = "urn:sentinelstream:contracts:";
  private static final Contracts INSTANCE = new Contracts();

  private final SchemaRegistry registry;
  private final Map<String, Schema> cache = new HashMap<>();

  private Contracts() {
    Map<String, String> byId = new HashMap<>();
    for (String name : NAMES) {
      byId.put(URN + name, read("contracts/" + name + ".schema.json"));
    }
    this.registry =
        SchemaRegistry.withDefaultDialect(SpecificationVersion.DRAFT_2020_12, b -> b.schemas(byId));
  }

  public static Contracts get() {
    return INSTANCE;
  }

  /** Violations of the topic's contract; empty when the message is valid. */
  public synchronized List<Error> validate(String topic, JsonNode message) {
    Schema schema =
        cache.computeIfAbsent(topic, t -> registry.getSchema(SchemaLocation.of(URN + t)));
    return schema.validate(message);
  }

  private static String read(String path) {
    try (InputStream in = Contracts.class.getClassLoader().getResourceAsStream(path)) {
      if (in == null) {
        throw new IllegalStateException("contract not on the classpath: " + path);
      }
      return new String(in.readAllBytes(), StandardCharsets.UTF_8);
    } catch (IOException e) {
      throw new IllegalStateException("cannot read " + path, e);
    }
  }
}
