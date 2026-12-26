# The correlator: Spring Boot + Kafka Streams on Java 25 (LTS). Build from the repo root:
#   docker compose --profile app build
# The repository's contracts/ are read by the Gradle build (processResources), so the context is the root.
FROM eclipse-temurin:25.0.5_8-jdk-noble AS build
WORKDIR /build/services/correlator

# Dependency layer first: it only changes when the build files change.
COPY services/correlator/gradlew services/correlator/gradlew.bat services/correlator/settings.gradle.kts services/correlator/build.gradle.kts services/correlator/gradle.properties ./
COPY services/correlator/gradle gradle
RUN sed -i 's/\r$//' gradlew && chmod +x gradlew && ./gradlew --no-daemon dependencies > /dev/null

COPY contracts/*.schema.json /build/contracts/
COPY services/correlator/src src
RUN ./gradlew --no-daemon bootJar -x test && cp build/libs/correlator-*.jar /correlator.jar

FROM eclipse-temurin:25.0.5_8-jre-noble
RUN groupadd --gid 10002 correlator \
 && useradd --uid 10002 --gid correlator --no-create-home --shell /usr/sbin/nologin correlator \
 && mkdir -p /app /var/lib/correlator \
 && chown correlator:correlator /var/lib/correlator
COPY --from=build /correlator.jar /app/correlator.jar
USER correlator
# A fixed heap from the measured live data, not a share of the container limit (ADR 0017,
# eval/correlation/memory.md).
ENV JAVA_TOOL_OPTIONS="-Xmx256m -XX:+ExitOnOutOfMemoryError"
EXPOSE 9104
ENTRYPOINT ["java", "-jar", "/app/correlator.jar"]
