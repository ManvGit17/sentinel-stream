package sentinelstream.correlator.serde;

import static org.assertj.core.api.Assertions.assertThat;
import static org.assertj.core.api.Assertions.assertThatThrownBy;

import java.io.IOException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.util.List;
import java.util.stream.Stream;
import org.apache.kafka.common.errors.SerializationException;
import org.junit.jupiter.api.Test;
import sentinelstream.correlator.model.Alert;

class AlertDeserializerTest {
  private static final Path EXAMPLES = Path.of("../../contracts/examples/alerts.scored");
  private final AlertDeserializer deserializer = new AlertDeserializer();

  private static List<Path> examples(String prefix) throws IOException {
    try (Stream<Path> files = Files.list(EXAMPLES)) {
      return files.filter(p -> p.getFileName().toString().startsWith(prefix)).sorted().toList();
    }
  }

  @Test
  void validContractExamplesParse() throws IOException {
    List<Path> valid = examples("valid-");
    assertThat(valid).hasSizeGreaterThanOrEqualTo(2);
    for (Path path : valid) {
      Alert alert = deserializer.deserialize("alerts.scored", Files.readAllBytes(path));
      assertThat(alert.eventId()).isNotBlank();
      assertThat(alert.ts()).isPositive();
    }
  }

  @Test
  void aLogAlertHasOnlyADestinationKey() throws IOException {
    Path path = EXAMPLES.resolve("valid-log-alert-host-only.json");
    Alert alert = deserializer.deserialize("alerts.scored", Files.readAllBytes(path));
    assertThat(alert.srcKey()).isNull();
    assertThat(alert.dstKey()).isEqualTo("R02-M1-N0-C:J12-U11");
  }

  @Test
  void invalidContractExamplesThrow() throws IOException {
    List<Path> invalid = examples("invalid-");
    assertThat(invalid).hasSizeGreaterThanOrEqualTo(2);
    for (Path path : invalid) {
      byte[] bytes = Files.readAllBytes(path);
      assertThatThrownBy(() -> deserializer.deserialize("alerts.scored", bytes))
          .as(path.getFileName().toString())
          .isInstanceOf(SerializationException.class);
    }
  }

  @Test
  void textThatIsNotJsonThrows() {
    assertThatThrownBy(() -> deserializer.deserialize("alerts.scored", "{nope".getBytes()))
        .isInstanceOf(SerializationException.class);
  }

  @Test
  void aTombstoneIsSkipped() {
    assertThat(deserializer.deserialize("alerts.scored", null)).isNull();
  }
}
