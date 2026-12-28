FROM golang:1.24.8-bookworm AS builder
RUN CGO_ENABLED=0 GOBIN=/out go install -p 4 github.com/minio/minio@RELEASE.2025-10-15T17-29-55Z
FROM debian:bookworm-slim
COPY --from=builder /out/minio /usr/local/bin/minio
COPY --from=builder /etc/ssl/certs/ca-certificates.crt /etc/ssl/certs/ca-certificates.crt
EXPOSE 9000
ENTRYPOINT ["minio"]
CMD ["server", "/data"]
