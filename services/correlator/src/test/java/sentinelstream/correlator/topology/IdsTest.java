package sentinelstream.correlator.topology;

import static org.assertj.core.api.Assertions.assertThat;

import java.util.UUID;
import org.junit.jupiter.api.Test;

class IdsTest {
  @Test
  void incidentIdsAreDeterministic() {
    String a = Ids.incident("src_ip", "198.18.0.1", "3e8f5c2b-7a4d-4f6e-8dab-5c4a9f1b2d32");
    assertThat(Ids.incident("src_ip", "198.18.0.1", "3e8f5c2b-7a4d-4f6e-8dab-5c4a9f1b2d32"))
        .isEqualTo(a);
    assertThat(Ids.incident("dst_host", "198.18.0.1", "3e8f5c2b-7a4d-4f6e-8dab-5c4a9f1b2d32"))
        .isNotEqualTo(a);
  }

  @Test
  void idsAreVersion5Uuids() {
    UUID id = UUID.fromString(Ids.incident("src_ip", "x", "y"));
    assertThat(id.version()).isEqualTo(5);
    assertThat(id.variant()).isEqualTo(2);
  }

  @Test
  void eventIdsDifferByRevision() {
    assertThat(Ids.event("i", 1)).isNotEqualTo(Ids.event("i", 2)).isEqualTo(Ids.event("i", 1));
  }

  @Test
  void matchesTheKnownRfcVector() {
    // RFC 4122 style check: UUIDv5(DNS namespace, "python.org") is a published value.
    UUID dns = UUID.fromString("6ba7b810-9dad-11d1-80b4-00c04fd430c8");
    assertThat(Ids.v5(dns, "python.org").toString())
        .isEqualTo("886313e1-3b8a-5372-9b90-0c9aee199e5d");
  }
}
