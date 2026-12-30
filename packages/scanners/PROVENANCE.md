# Provenance and licenses

The Go runner, launcher, Compose template, two direct-eval rules, tests and synthetic
fixtures are first-party work for private owner-directed use. The original rules carry
no public redistribution grant. The package contains source and pins. See
[inputs.json](runtime/factory-scan/inputs.json) for engine digests, the Semgrep revision,
542 external YAML hashes and the LICENSE hash. The owner accepted Semgrep Rules License
v1.0 on 2026-12-16 for internal use. Git fetches the selection into the private store.

Semgrep CE runs with --oss-only. Its image includes mixed components. Three notice samples
and public CLI documentation leave image-wide source and rights questions open. Trivy
source uses Apache-2.0. The owner accepted the compiled DB for private local use and the
residual image risk for private offline use. Redistribution requires separate review.

The former kit component became a standalone package at 1.0.0. Earlier synthetic Docker
acceptance covered classification, Yarn coverage, isolation and DB updates on a macOS
host with linux/amd64 containers. Version 2.1.0 still needs independent runtime acceptance
on each target. The builder uses the dashboard setup image pin. Go builds with the standard
library and module downloads disabled.

## OSV-Scanner

[OSV-Scanner 2.8.1](https://github.com/google/osv-scanner/tree/v2.8.1) uses the Apache-2.0 license.
Docker pulls the following images from the Google project on GHCR.

- `linux/amd64` uses `ghcr.io/google/osv-scanner:v2.8.1@sha256:1084f5dbd0581d266834c9aa2dcb0c02b7908f12e2c2d7c5e0fde52308c2aa82`
- `linux/arm64` uses `ghcr.io/google/osv-scanner:v2.8.1@sha256:d54c8b417adc0332f8e4c56ce5022c334ff2a977b91390f8d3e8af3caeb162bf`

The host downloads the public [OSV data](https://osv.dev/) from
`https://osv-vulnerabilities.storage.googleapis.com/<ecosystem>/all.zip`.
Each advisory retains its source license. The package distributes the pins and client code.
