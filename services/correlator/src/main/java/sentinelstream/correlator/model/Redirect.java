package sentinelstream.correlator.model;

/** A merged-away incident id and the incident that took it over. */
public record Redirect(String to, long at) {}
