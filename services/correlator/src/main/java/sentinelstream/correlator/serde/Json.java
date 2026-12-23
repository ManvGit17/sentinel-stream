package sentinelstream.correlator.serde;

import tools.jackson.databind.json.JsonMapper;

/** The one shared mapper. No default typing: only the declared types are ever read. */
public final class Json {
  public static final JsonMapper MAPPER = JsonMapper.builder().build();

  private Json() {}
}
