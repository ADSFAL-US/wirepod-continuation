FROM golang:1.27.4-bookworm AS build

RUN apt-get update \
    && apt-get install -y --no-install-recommends git \
    && rm -rf /var/lib/apt/lists/*

WORKDIR /src

COPY go.mod go.sum ./
RUN go mod download

COPY . .
RUN CGO_ENABLED=0 go build -ldflags "-s -w" -o /out/chipper ./cmd/chipper \
    && rm -rf /root/.cache/go-build

FROM alpine:3.20

RUN apk add --no-cache ca-certificates dbus

WORKDIR /app

COPY --from=build /out/chipper /app/chipper
COPY epod /app/epod

EXPOSE 8084
EXPOSE 8080

CMD ["/app/chipper"]
