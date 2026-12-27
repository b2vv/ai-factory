# Digest-pinned OCI image for the Factory storage server (M7 / PLAN v4 §9.1).
#
# Unlike deploy/dev/Dockerfile (a convenience image pinned only by tag), this is the packaging
# artifact: the BUILDER base is pinned by registry DIGEST so the build is reproducible and does
# not drift with the floating tag, and the RUNTIME base is `scratch` (empty - nothing to pin;
# the image contains only the statically linked binary). The build downloads the modules that
# go.mod names from the Go module proxy; go.sum fixes their content.
#
# Offline acquisition: build once, `docker save` to a tar, transfer, `docker load` - no implicit
# registry pull of the application image. deploy/oci/build-and-verify.sh builds without network.
#
# The builder digest below is recorded in deploy/oci/manifest.json and must be kept in sync
# with it. It is an index with linux/amd64 and linux/arm64; the target follows --platform.
# The builder runs natively and cross-compiles, so no emulation is needed.

FROM --platform=$BUILDPLATFORM golang@sha256:205c7636d74e0ffbe3d007162df7d74f859f5a8c8322dfb9f907977686c126cf AS build
# Set by BuildKit from --platform.
ARG TARGETARCH
WORKDIR /src
COPY . .
# GOFLAGS=-mod=readonly: fail the build if go.mod/go.sum are not already consistent (no silent
# dependency drift during packaging).
RUN CGO_ENABLED=0 GOOS=linux GOARCH=$TARGETARCH GOFLAGS=-mod=readonly \
    go build -trimpath -ldflags="-s -w" -o /factory ./cmd/factory

FROM scratch
COPY --from=build /factory /factory
# No baked flags: the loopback-only default and auth contract are unchanged; all flags
# (-state, -operator-token, -listen, and the explicit -dev-allow-nonloopback) are supplied at
# run time by the operator or the compose command.
ENTRYPOINT ["/factory"]
