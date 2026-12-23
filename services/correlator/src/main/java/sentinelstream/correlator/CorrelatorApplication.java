package sentinelstream.correlator;

import org.springframework.boot.SpringApplication;
import org.springframework.boot.autoconfigure.SpringBootApplication;
import org.springframework.boot.context.properties.ConfigurationPropertiesScan;

@SpringBootApplication
@ConfigurationPropertiesScan
public class CorrelatorApplication {
  public static void main(String[] args) {
    SpringApplication.run(CorrelatorApplication.class, args);
  }
}
