package sentinelstream.correlator.model;

/** A session that is ready to become, or update, an incident. */
public record Candidate(Session session, String emitReason) {}
