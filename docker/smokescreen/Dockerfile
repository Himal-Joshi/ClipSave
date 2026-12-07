FROM golang:1.27-alpine@sha256:70bd7ddea8b6cbe5d6943cde279d6b67feb10cc924fb9100d1d8757c1575b280 AS builder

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
