# syntax=docker/dockerfile:1

FROM golang:1.27.4-bookworm AS build

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /src

COPY go.mod go.sum ./
RUN --mount=type=cache,target=/go/pkg/mod \
    go mod download

COPY . .
RUN --mount=type=cache,target=/go/pkg/mod \
    --mount=type=cache,target=/root/.cache/go-build \
    CGO_ENABLED=0 go build -ldflags "-s -w" -o /out/chipper ./cmd/chipper

FROM alpine:3.20

RUN apk add --no-cache ca-certificates dbus

WORKDIR /app

COPY --from=build /out/chipper /app/chipper
COPY epod /app/epod

EXPOSE 8084
EXPOSE 8080

CMD ["/app/chipper"]
