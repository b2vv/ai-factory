# Storage provenance and licenses

The first-party archive server, operators, deployment files and tests shipped as
the storage component of AI Factory through 0.9.0. Version 0.13.0 keeps the same
module and internal paths. The package manifest records the storage acceptance
history and limits.

Version 0.13.0 adds first-party schema preparation, record times from first capture
and migration budget caching with regression tests.

Version 0.12.0 adds the first-party conversation_time query and regression
fixtures. It reuses the source and intake indexes and the existing archive
metadata. The optional search client ships with the core kit.

See the [third-party notices](runtime/storage/THIRD-PARTY/THIRD-PARTY-NOTICES.md)
and accompanying license files for dependencies and base images.
