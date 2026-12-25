FROM golang:1.27-alpine@sha256:8a75a689dd0c842764e6df05ff6d8a06fd2c2824f3668352f747bef28e6b39fa AS builder

RUN apk add --no-cache git ca-certificates
RUN git clone --depth 1 --branch v1.0.1 https://github.com/stripe/smokescreen.git /tmp/smokescreen \
    && cd /tmp/smokescreen \
    && rm -rf vendor \
    && go get golang.org/x/net@v0.65.0 \
    && go mod tidy \
    && CGO_ENABLED=0 go build -o /go/bin/smokescreen .

WORKDIR /src
COPY go.mod main.go ./
RUN CGO_ENABLED=0 go build -o /go/bin/smokescreen-guard .

FROM alpine:3.25@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e

RUN apk upgrade --no-cache \
    && apk add --no-cache ca-certificates \
    && addgroup -S smokescreen \
    && adduser -S -G smokescreen -u 10002 smokescreen

COPY --from=builder /go/bin/smokescreen /usr/local/bin/smokescreen-bin
COPY --from=builder /go/bin/smokescreen-guard /usr/local/bin/smokescreen-guard

USER smokescreen
EXPOSE 4750

ENTRYPOINT ["/usr/local/bin/smokescreen-guard"]
