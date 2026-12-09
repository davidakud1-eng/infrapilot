FROM gcr.io/distroless/java21-debian13:nonroot
WORKDIR /app
COPY --chown=nonroot:nonroot target/catalog-status.jar /app/app.jar
USER nonroot:nonroot
ENTRYPOINT ["java", "-jar", "/app/app.jar"]
