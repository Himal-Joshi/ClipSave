FROM golang:1.26-alpine AS builder

RUN apk add --no-cache git ca-certificates
RUN CGO_ENABLED=0 go install github.com/stripe/smokescreen@v1.0.1

FROM alpine:3.21

RUN apk add --no-cache ca-certificates \
    && addgroup -S smokescreen \
    && adduser -S -G smokescreen -u 10002 smokescreen

COPY --from=builder /go/bin/smokescreen /usr/local/bin/smokescreen

USER smokescreen
EXPOSE 4750

ENTRYPOINT ["/usr/local/bin/smokescreen"]
CMD ["--listen-ip=0.0.0.0", "--listen-port=4750"]
