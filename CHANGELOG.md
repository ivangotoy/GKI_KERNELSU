# Changelog

This changelog starts in December 2026; earlier changes are recorded only in the Git log.

## Unreleased

### Changed
- `build-gki-5.10.sh`, `build-gki-6.6.sh`, `tools/run-gki-5.10-sandbox.sh` and `tools/run-gki-6.6-sandbox.sh` accept `--help` (or `-h`), which prints the usage and exits 0. Any other unknown argument now prints the usage to stderr and exits 2 before any check, download or build step; previously it was ignored and a full build started. `--source-only NEW_DISK_DIRECTORY` and running without arguments are unchanged.
