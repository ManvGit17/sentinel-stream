package sentinelstream.correlator.ops;

import org.apache.kafka.streams.KafkaStreams;
import org.springframework.boot.health.contributor.Health;
import org.springframework.boot.health.contributor.HealthIndicator;
import org.springframework.kafka.config.StreamsBuilderFactoryBean;
import org.springframework.stereotype.Component;

/** UP while Kafka Streams is running or rebalancing; DOWN in every other state. */
@Component("streams")
public class StreamsHealthIndicator implements HealthIndicator {
  private final StreamsBuilderFactoryBean factory;

  public StreamsHealthIndicator(StreamsBuilderFactoryBean factory) {
    this.factory = factory;
  }

  @Override
  public Health health() {
    KafkaStreams streams = factory.getKafkaStreams();
    if (streams == null) {
      return Health.down().withDetail("state", "NOT_STARTED").build();
    }
    KafkaStreams.State state = streams.state();
    boolean up = state == KafkaStreams.State.RUNNING || state == KafkaStreams.State.REBALANCING;
    return (up ? Health.up() : Health.down()).withDetail("state", state.name()).build();
  }
}
