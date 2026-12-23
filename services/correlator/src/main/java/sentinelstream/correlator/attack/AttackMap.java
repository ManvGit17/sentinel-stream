package sentinelstream.correlator.attack;

import java.io.IOException;
import java.io.InputStream;
import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import sentinelstream.correlator.serde.Json;
import tools.jackson.databind.JsonNode;

/** The label to ATT&CK technique and base severity map, loaded from attack-map.json. */
public final class AttackMap {
  public record Entry(List<String> techniques, List<String> tactics, String severity, String why) {}

  public static final Entry UNMAPPED = new Entry(List.of(), List.of(), "low", "unmapped label");

  private final Map<String, Entry> entries;

  private AttackMap(Map<String, Entry> entries) {
    this.entries = entries;
  }

  public static AttackMap load() {
    try (InputStream in = AttackMap.class.getClassLoader().getResourceAsStream("attack-map.json")) {
      if (in == null) {
        throw new IllegalStateException("attack-map.json is not on the classpath");
      }
      return parse(Json.MAPPER.readTree(in));
    } catch (IOException e) {
      throw new IllegalStateException("cannot read attack-map.json", e);
    }
  }

  static AttackMap parse(JsonNode root) {
    Map<String, Entry> entries = new LinkedHashMap<>();
    for (Map.Entry<String, JsonNode> field : root.properties()) {
      JsonNode n = field.getValue();
      entries.put(
          field.getKey(),
          new Entry(
              strings(n.path("techniques")),
              strings(n.path("tactics")),
              n.path("severity").asString(),
              n.path("why").asString()));
    }
    return new AttackMap(entries);
  }

  private static List<String> strings(JsonNode array) {
    List<String> out = new ArrayList<>();
    for (JsonNode item : array) {
      out.add(item.asString());
    }
    return List.copyOf(out);
  }

  public static String key(String kind, String label) {
    return kind + ":" + label;
  }

  /** The entry for an alert, or null when the label is not mapped. */
  public Entry find(String kind, String label) {
    return entries.get(key(kind, label));
  }

  public Entry get(String kind, String label) {
    Entry e = find(kind, label);
    return e == null ? UNMAPPED : e;
  }

  public Map<String, Entry> entries() {
    return entries;
  }
}
