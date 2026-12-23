package sentinelstream.correlator.topology;

import java.util.Properties;
import java.util.function.LongSupplier;
import org.apache.kafka.common.serialization.Serdes;
import org.apache.kafka.streams.StreamsBuilder;
import org.apache.kafka.streams.Topology;
import org.apache.kafka.streams.kstream.Consumed;
import org.apache.kafka.streams.kstream.KStream;
import org.apache.kafka.streams.kstream.Named;
import org.apache.kafka.streams.kstream.Produced;
import org.apache.kafka.streams.kstream.Repartitioned;
import org.apache.kafka.streams.state.Stores;
import sentinelstream.correlator.attack.AttackMap;
import sentinelstream.correlator.config.CorrelatorProperties;
import sentinelstream.correlator.model.Alert;
import sentinelstream.correlator.model.Candidate;
import sentinelstream.correlator.model.Incident;
import sentinelstream.correlator.model.Redirect;
import sentinelstream.correlator.model.Session;
import sentinelstream.correlator.ops.CorrelatorMetrics;
import sentinelstream.correlator.serde.AlertDeserializer;
import sentinelstream.correlator.serde.JsonSerde;
import tools.jackson.databind.JsonNode;

/**
 * The correlator topology (ADR 0017). It has no Spring dependency, so TopologyTestDriver tests
 * build it without a context.
 *
 * <pre>
 * alerts.scored ── src_ip path ─────────────── SessionProcessor(src_ip) ─┐
 *               └─ dst key ── by-dst ───────── SessionProcessor(dst_host) ┴─ candidates ─ MergeProcessor ─ incidents.open
 * </pre>
 */
public final class CorrelatorTopology {
  public static final String ALERTS = "alerts.scored";
  public static final String INCIDENTS = "incidents.open";
  public static final String SRC_STORE = "src-sessions";
  public static final String DST_STORE = "dst-sessions";

  private CorrelatorTopology() {}

  public static Topology build(
      CorrelatorProperties props,
      AttackMap attackMap,
      CorrelatorMetrics metrics,
      LongSupplier clock,
      Properties streamsProperties) {
    StreamsBuilder builder = new StreamsBuilder();
    define(builder, props, attackMap, metrics, clock);
    return builder.build(streamsProperties);
  }

  public static void define(
      StreamsBuilder builder,
      CorrelatorProperties props,
      AttackMap attackMap,
      CorrelatorMetrics metrics,
      LongSupplier clock) {
    var strings = Serdes.String();
    var sessions = new JsonSerde<>(Session.class);
    var alerts = new JsonSerde<>(Alert.class);
    var candidates = new JsonSerde<>(Candidate.class);

    // In-memory stores with changelog topics: small, bounded state that survives a restart.
    builder.addStateStore(
        Stores.keyValueStoreBuilder(Stores.inMemoryKeyValueStore(SRC_STORE), strings, sessions));
    builder.addStateStore(
        Stores.keyValueStoreBuilder(Stores.inMemoryKeyValueStore(DST_STORE), strings, sessions));
    builder.addStateStore(
        Stores.keyValueStoreBuilder(
            Stores.inMemoryKeyValueStore(MergeProcessor.INCIDENTS),
            strings,
            new JsonSerde<>(Incident.class)));
    builder.addStateStore(
        Stores.keyValueStoreBuilder(
            Stores.inMemoryKeyValueStore(MergeProcessor.ALERT_INDEX), strings, strings));
    builder.addStateStore(
        Stores.keyValueStoreBuilder(
            Stores.inMemoryKeyValueStore(MergeProcessor.REDIRECTS),
            strings,
            new JsonSerde<>(Redirect.class)));

    KStream<String, Alert> source =
        builder.stream(
            ALERTS,
            Consumed.with(strings, AlertDeserializer.serde(metrics::rejectedAlert))
                .withName("alerts"));

    // src_ip path: the scorers key alerts by src_ip, so this is already co-partitioned.
    KStream<String, Candidate> bySource =
        source
            .filter((k, a) -> a.srcKey() != null, Named.as("has-src-ip"))
            .process(
                () ->
                    new SessionProcessor(
                        SessionProcessor.SRC_IP, SRC_STORE, props, attackMap, metrics, clock),
                Named.as("src-sessions-processor"),
                SRC_STORE);

    // dst_host path: re-key by the destination, which needs a repartition topic.
    KStream<String, Candidate> byDestination =
        source
            .filter((k, a) -> a.dstKey() != null, Named.as("has-dst-key"))
            .selectKey((k, a) -> a.dstKey(), Named.as("key-by-dst"))
            .repartition(
                Repartitioned.<String, Alert>as("by-dst")
                    .withKeySerde(strings)
                    .withValueSerde(alerts)
                    .withNumberOfPartitions(6))
            .process(
                () ->
                    new SessionProcessor(
                        SessionProcessor.DST_HOST, DST_STORE, props, attackMap, metrics, clock),
                Named.as("dst-sessions-processor"),
                DST_STORE);

    // One partition: the merge stage must see every candidate to find shared alerts (ADR 0019).
    bySource
        .merge(byDestination, Named.as("candidates-merge"))
        .selectKey((k, c) -> "all", Named.as("key-all"))
        .repartition(
            Repartitioned.<String, Candidate>as("candidates")
                .withKeySerde(strings)
                .withValueSerde(candidates)
                .withNumberOfPartitions(1))
        .<String, JsonNode>process(
            () -> new MergeProcessor(props, attackMap, metrics, clock),
            Named.as("merge-processor"),
            MergeProcessor.INCIDENTS,
            MergeProcessor.ALERT_INDEX,
            MergeProcessor.REDIRECTS)
        .to(
            INCIDENTS,
            Produced.with(strings, new JsonSerde<>(JsonNode.class)).withName("incidents-sink"));
  }
}
