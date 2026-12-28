# Changelog

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project uses [Semantic Versioning](https://semver.org/).

## [Unreleased]

### Added

- Read-only adapter for UniFi OS and self-hosted controllers.
- Certificate pinning for self-signed certificates.
- Guard against unintended and repeated writes.
- Select entities that show and change the profile of each selected port. Changes are
  based on fresh data, sent once and verified.
- Changes made in UniFi appear without waiting for the next poll.
- Diagnostics without names, addresses or credentials.
- Setup, options, reauthentication and reconfiguration in English and German.
- Rules that protect uplinks, management ports and ports with network equipment.
- Simulated controller, tests and CI.
- Instructions and a workflow that prepares releases as drafts.
