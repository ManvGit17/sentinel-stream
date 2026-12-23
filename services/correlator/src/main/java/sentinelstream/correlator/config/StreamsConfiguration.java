package sentinelstream.correlator.config;

import io.micrometer.core.instrument.MeterRegistry;
import java.util.HashMap;
import java.util.Map;
import org.apache.kafka.clients.consumer.ConsumerConfig;
import org.apache.kafka.streams.StreamsBuilder;
import org.apache.kafka.streams.StreamsConfig;
import org.apache.kafka.streams.errors.LogAndContinueExceptionHandler;
import org.apache.kafka.streams.errors.LogAndContinueProcessingExceptionHandler;
import org.apache.kafka.streams.errors.StreamsUncaughtExceptionHandler.StreamThreadExceptionResponse;
import org.springframework.beans.factory.annotation.Value;
import org.springframework.context.annotation.Bean;
import org.springframework.context.annotation.Configuration;
import org.springframework.kafka.annotation.EnableKafkaStreams;
import org.springframework.kafka.annotation.KafkaStreamsDefaultConfiguration;
import org.springframework.kafka.config.KafkaStreamsConfiguration;
import org.springframework.kafka.config.KafkaStreamsInfrastructureCustomizer;
import org.springframework.kafka.config.StreamsBuilderFactoryBeanConfigurer;
import org.springframework.kafka.streams.KafkaStreamsMicrometerListener;
import sentinelstream.correlator.attack.AttackMap;
import sentinelstream.correlator.ops.CorrelatorMetrics;
import sentinelstream.correlator.topology.CorrelatorTopology;

/** Streams configuration: exactly-once v2, a dead-letter topic, and the topology (ADR 0017). */
@Configuration
@EnableKafkaStreams
public class StreamsConfiguration {

  @Bean(name = KafkaStreamsDefaultConfiguration.DEFAULT_STREAMS_CONFIG_BEAN_NAME)
  KafkaStreamsConfiguration streamsConfiguration(
      @Value("${KAFKA_BOOTSTRAP:kafka:9092}") String bootstrap,
      @Value("${correlator.state-dir:/var/lib/correlator}") String stateDir) {
    Map<String, Object> c = new HashMap<>();
    c.put(StreamsConfig.APPLICATION_ID_CONFIG, "correlator");
    c.put(StreamsConfig.BOOTSTRAP_SERVERS_CONFIG, bootstrap);
    c.put(StreamsConfig.PROCESSING_GUARANTEE_CONFIG, StreamsConfig.EXACTLY_ONCE_V2);
    c.put(StreamsConfig.REPLICATION_FACTOR_CONFIG, 1);
    c.put(StreamsConfig.NUM_STREAM_THREADS_CONFIG, 1);
    c.put(StreamsConfig.STATE_DIR_CONFIG, stateDir);
    c.put(StreamsConfig.TOPOLOGY_OPTIMIZATION_CONFIG, StreamsConfig.OPTIMIZE);
    // Kafka Streams does not leave its group on close, so a restarted instance waits for the old
    // member's session to time out. The default is 45 s; 10 s keeps a restart well inside the
    // session gap (ADR 0017).
    c.put(StreamsConfig.consumerPrefix(ConsumerConfig.SESSION_TIMEOUT_MS_CONFIG), 10_000);
    c.put(StreamsConfig.consumerPrefix(ConsumerConfig.HEARTBEAT_INTERVAL_MS_CONFIG), 3_000);
    c.put(StreamsConfig.ERRORS_DEAD_LETTER_QUEUE_TOPIC_NAME_CONFIG, "alerts.scored.dlq");
    c.put(
        StreamsConfig.DESERIALIZATION_EXCEPTION_HANDLER_CLASS_CONFIG,
        LogAndContinueExceptionHandler.class);
    c.put(
        StreamsConfig.PROCESSING_EXCEPTION_HANDLER_CLASS_CONFIG,
        LogAndContinueProcessingExceptionHandler.class);
    return new KafkaStreamsConfiguration(c);
  }

  @Bean
  AttackMap attackMap() {
    return AttackMap.load();
  }

  @Bean
  CorrelatorMetrics correlatorMetrics(MeterRegistry registry) {
    return new CorrelatorMetrics(registry);
  }

  /** Builds the topology on Spring's builder, adds the Streams client metrics, and fails loudly. */
  @Bean
  StreamsBuilderFactoryBeanConfigurer streamsConfigurer(
      CorrelatorProperties props,
      AttackMap attackMap,
      CorrelatorMetrics metrics,
      MeterRegistry registry) {
    return factory -> {
      factory.setInfrastructureCustomizer(
          new KafkaStreamsInfrastructureCustomizer() {
            @Override
            public void configureBuilder(StreamsBuilder builder) {
              CorrelatorTopology.define(
                  builder, props, attackMap, metrics, System::currentTimeMillis);
            }
          });
      factory.addListener(new KafkaStreamsMicrometerListener(registry));
      // A fatal error stops the client, so /healthz turns DOWN and Compose shows it unhealthy.
      factory.setStreamsUncaughtExceptionHandler(
          e -> StreamThreadExceptionResponse.SHUTDOWN_CLIENT);
      factory.setCloseTimeout(30);
    };
  }
}
