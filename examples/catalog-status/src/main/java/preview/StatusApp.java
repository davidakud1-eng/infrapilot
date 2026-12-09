package preview;

import com.sun.net.httpserver.HttpServer;
import java.io.IOException;
import java.net.InetSocketAddress;
import java.nio.charset.StandardCharsets;

public final class StatusApp {
    public static void main(String[] args) throws IOException {
        start(8090);
    }

    static HttpServer start(int port) throws IOException {
        HttpServer server = HttpServer.create(new InetSocketAddress(port), 0);
        server.createContext("/", exchange -> {
            String path = exchange.getRequestURI().getPath();
            String body = switch (path) {
                case "/" -> "InfraPilot Status";
                case "/healthz" -> "{\"status\":\"UP\"}";
                default -> "Not found";
            };
            int status = path.equals("/") || path.equals("/healthz") ? 200 : 404;
            exchange.getResponseHeaders().set("Content-Type",
                path.equals("/healthz") ? "application/json" : "text/plain; charset=utf-8");
            byte[] bytes = body.getBytes(StandardCharsets.UTF_8);
            exchange.sendResponseHeaders(status, bytes.length);
            try (var response = exchange.getResponseBody()) {
                response.write(bytes);
            }
        });
        server.start();
        return server;
    }
}
