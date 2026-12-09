package preview;

import static org.junit.jupiter.api.Assertions.assertEquals;

import java.net.URI;
import java.net.http.HttpClient;
import java.net.http.HttpRequest;
import java.net.http.HttpResponse;
import org.junit.jupiter.api.Test;

class StatusAppTest {
    @Test
    void servesHomeAndHealthAndRejectsUnknownPaths() throws Exception {
        var server = StatusApp.start(0);
        try {
            var client = HttpClient.newHttpClient();
            String root = "http://127.0.0.1:" + server.getAddress().getPort();
            var home = get(client, root + "/");
            assertEquals(200, home.statusCode());
            assertEquals("InfraPilot Status", home.body());
            var health = get(client, root + "/healthz");
            assertEquals(200, health.statusCode());
            assertEquals("{\"status\":\"UP\"}", health.body());
            assertEquals(404, get(client, root + "/unknown").statusCode());
        } finally {
            server.stop(0);
        }
    }

    private HttpResponse<String> get(HttpClient client, String url) throws Exception {
        return client.send(HttpRequest.newBuilder(URI.create(url)).build(), HttpResponse.BodyHandlers.ofString());
    }
}
