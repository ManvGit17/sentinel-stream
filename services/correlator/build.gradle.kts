plugins {
    java
    id("org.springframework.boot") version "4.2.1"
    id("com.diffplug.spotless") version "8.12.0"
}

group = "sentinelstream"
version = "0.1.0"

java {
    toolchain {
        languageVersion = JavaLanguageVersion.of(25)
    }
}

repositories {
    mavenCentral()
}

dependencies {
    // Spring Boot's BOM manages every version below; none is overridden except the schema validator.
    implementation(platform("org.springframework.boot:spring-boot-dependencies:4.2.1"))
    testImplementation(platform("org.springframework.boot:spring-boot-dependencies:4.2.1"))

    implementation("org.springframework.boot:spring-boot-starter")
    implementation("org.springframework.boot:spring-boot-starter-actuator")
    implementation("org.springframework.boot:spring-boot-starter-web")
    implementation("org.springframework.kafka:spring-kafka")
    implementation("org.apache.kafka:kafka-streams")
    implementation("io.micrometer:micrometer-registry-prometheus")
    implementation("com.networknt:json-schema-validator:3.0.9")

    testImplementation("org.springframework.boot:spring-boot-starter-test")
    testImplementation("org.apache.kafka:kafka-streams-test-utils")
    testImplementation("org.testcontainers:testcontainers-kafka")
    testImplementation("org.testcontainers:testcontainers-junit-jupiter")
    testRuntimeOnly("org.junit.platform:junit-platform-launcher")
}

// The repository's contracts stay the single source: they are copied into the jar at build time.
tasks.processResources {
    from("../../contracts") {
        include("*.schema.json")
        into("contracts")
    }
}

tasks.test {
    useJUnitPlatform {
        excludeTags("integration")
    }
}

tasks.register<Test>("integrationTest") {
    description = "Tests that need Docker (Testcontainers Kafka)."
    group = "verification"
    testClassesDirs = sourceSets.test.get().output.classesDirs
    classpath = sourceSets.test.get().runtimeClasspath
    useJUnitPlatform {
        includeTags("integration")
    }
    shouldRunAfter(tasks.test)
}

tasks.withType<Test> {
    testLogging {
        events("passed", "skipped", "failed")
        showStandardStreams = false
    }
}

spotless {
    java {
        googleJavaFormat("2.0.0")
        target("src/**/*.java")
    }
}
