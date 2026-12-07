FROM golang:1.26-alpine@sha256:ecb67f987aa1a57794c91d19ade7ae0209f2f0f5496aaef9e6ae85ddf92d02ab AS builder

RUN apk add --no-cache git ca-certificates
RUN CGO_ENABLED=0 go install github.com/stripe/smokescreen@v1.0.1

WORKDIR /src
COPY go.mod main.go ./
RUN CGO_ENABLED=0 go build -o /go/bin/smokescreen-guard .

FROM alpine:3.21@sha256:bc21487101ae47172509130ee1092cc273a831968d64b617776d1f69c81e42ab

RUN apk upgrade --no-cache \
    && apk add --no-cache ca-certificates \
    && addgroup -S smokescreen \
    && adduser -S -G smokescreen -u 10002 smokescreen

COPY --from=builder /go/bin/smokescreen /usr/local/bin/smokescreen-bin
COPY --from=builder /go/bin/smokescreen-guard /usr/local/bin/smokescreen-guard

USER smokescreen
EXPOSE 4750

ENTRYPOINT ["/usr/local/bin/smokescreen-guard"]
