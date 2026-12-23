package sentinelstream.correlator.serde;

import com.networknt.schema.Error;
import java.util.List;
import java.util.function.Consumer;
import org.apache.kafka.common.errors.SerializationException;
import org.apache.kafka.common.serialization.Deserializer;
import org.apache.kafka.common.serialization.Serde;
import org.apache.kafka.common.serialization.Serdes;
import org.apache.kafka.common.serialization.Serializer;
import sentinelstream.correlator.model.Alert;
import tools.jackson.databind.JsonNode;

/**
 * Reads an alerts.scored message and checks it against the contract. A message that is not JSON, or
 * breaks the contract, throws: Kafka Streams then sends it to the dead-letter topic.
 */
public final class AlertDeserializer implements Deserializer<Alert> {
  public static final String TOPIC = "alerts.scored";

  private final Consumer<String> onReject;

  public AlertDeserializer() {
    this(reason -> {});
  }

  /**
   * @param onReject told why a message was rejected: not_json, contract or unreadable
   */
  public AlertDeserializer(Consumer<String> onReject) {
    this.onReject = onReject;
  }

  @Override
  public Alert deserialize(String topic, byte[] bytes) {
    if (bytes == null) {
      return null;
    }
    JsonNode node;
    try {
      node = Json.MAPPER.readTree(bytes);
    } catch (RuntimeException e) {
      onReject.accept("not_json");
      throw new SerializationException("alert is not JSON", e);
    }
    List<Error> errors = Contracts.get().validate(TOPIC, node);
    if (!errors.isEmpty()) {
      onReject.accept("contract");
      throw new SerializationException("alert breaks the contract: " + errors.getFirst());
    }
    try {
      return Alert.fromJson(node);
    } catch (RuntimeException e) {
      onReject.accept("unreadable");
      throw new SerializationException("alert cannot be read: " + e.getMessage(), e);
    }
  }

  public static Serde<Alert> serde(Consumer<String> onReject) {
    Serializer<Alert> unsupported =
        (topic, alert) -> {
          throw new UnsupportedOperationException("alerts are only read here");
        };
    return Serdes.serdeFrom(unsupported, new AlertDeserializer(onReject));
  }
}
