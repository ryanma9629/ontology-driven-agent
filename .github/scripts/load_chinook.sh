#!/usr/bin/env bash
set -euo pipefail

# CI reuses the public Chinook example bootstrap so local demo data and
# integration-test data stay pinned to the same upstream release/checksum.
bash examples/chinook/bootstrap.sh --skip-docker --skip-oda-checks
