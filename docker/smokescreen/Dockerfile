FROM golang:1.26-alpine@sha256:4d2cf55d41880773be5cf6ad35fbdd53d3555d44e476a7892594482eac973bbe AS builder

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
